#!/usr/bin/env python3
"""Submit live static archives to the Internet Archive's Wayback Machine.

    wp-static-archive submit --dry-run          # what would be submitted
    wp-static-archive submit                    # every page of every live site
    wp-static-archive submit 2015 gga09 ...     # some sites only
    wp-static-archive submit --files            # also linked photos, video, PDFs

Uses Save Page Now (https://web.archive.org/save) with your archive.org API
keys, which allow more captures than anonymous use. Each page is captured
with what it embeds (images, stylesheets, scripts). With --files, the files
pages only link to are submitted too: full-size gallery photos, videos,
documents.

Pages behind the archive's login (password-protected in WordPress) are never
submitted: they are found in each archive's .archive/protected.txt and
routes.json, and in the nginx block's auth_basic locations, if the site has
one: a capture can't be taken back, so a login added to the block by hand
counts too. An archive whose build left files awaiting
review (report.json deploy.review, see lib/inventory.py) is not submitted at
all, and neither is one without a report.json this version can read
(lib/report.py): a capture can't be taken back.

It finds the sites in the list of sites (lib/sites.py): every live one, or
the ones named. It keeps a record in
~/.local/state/wp-static-archive/submitted.json, so it can be stopped and run
again: what was captured is skipped, and Save Page Now itself skips anything
captured within --within (default 30 days). It stops cleanly when the
account reaches a daily limit (captures, or bandwidth: --files sends large
photos and videos); run it again the next day. Every archive's pages are
submitted before any linked file, so the pages are saved first.

archive.org refuses connections from an address that sends too many requests,
so all requests keep to one pace (10 a minute). When archive.org does not
answer, the tool waits and tries the same request again, longer each time, and
stops after about an hour without an answer; nothing is marked failed for it.

Keys: WAYBACK_ACCESS_KEY and WAYBACK_SECRET_KEY, from the environment, from
~/.config/wp-static-archive/wayback-keys (two NAME=value lines; keep it
private: chmod 600), or from the internetarchive tool's ia.ini. Get them at
https://archive.org/account/s3.php. They are never printed.
"""

import argparse
import configparser
import html
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import common
import report as reports
import sites as sitelist

CONFIG = os.environ.get('WP_STATIC_ARCHIVE_CONFIG') or os.path.join(
    os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'),
    'wp-static-archive',
)
STATE = os.path.join(
    os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'),
    'wp-static-archive',
    'submitted.json',
)
UA = 'wp-static-archive-submit'
SAVE = (
    os.environ.get('WAYBACK_SAVE_URL') or 'https://web.archive.org/save'
)  # tests use a fake
FILE_EXT = re.compile(
    r'\.(jpe?g|png|gif|webp|svg|mp4|webm|mp3|ogg|pdf|zip|pptx?|docx?|xlsx?|odt|txt)$',
    re.I,
)


def config_value(name, default):
    if os.environ.get(name):
        return os.environ[name]
    try:
        for line in open(os.path.join(CONFIG, 'config'), encoding='utf-8'):
            m = re.match(r'\s*(?:export\s+)?' + name + r"""=(['"]?)(.*)\1\s*$""", line)
            if m:
                return os.path.expanduser(m.group(2))
    except OSError:
        pass
    return default


NGINX_DIR = '/etc/nginx'


# ------------------------------------------------------------------ what to submit
def nginx_locked(host, path):
    """URL prefixes behind auth_basic in the site's nginx block, if it has one."""
    conf = os.path.join(NGINX_DIR, 'snippets', f'static-archive-{host}.conf')
    try:
        text = open(conf, encoding='utf-8').read()
    except OSError:
        return []
    m = re.search(
        rf'# BEGIN static-archive {re.escape(path)}\n(.*?)# END static-archive',
        text,
        re.S,
    )
    if not m:
        return []
    return [
        f'https://{host}{p}'
        for p, inner in re.findall(
            r'location\s+(?:\^~\s+)?(\S+)\s*\{([^{}]*)\}', m.group(1)
        )
        if re.search(r'^\s*auth_basic\s+(?!off)', inner, re.M)
    ]


def routes_locked(host, root):
    """The paths routes.json puts behind the archive's login."""
    try:
        routes = json.load(
            open(os.path.join(root, '.archive', 'routes.json'), encoding='utf-8')
        )
    except (OSError, ValueError):
        return []
    return [f'https://{host}{p}' for p in routes.get('protected') or []]


def archives(sites):
    """(name, host, url path, archive dir, protected url prefixes) for each site."""
    for s in sites:
        root = os.path.normpath(s.archive)
        yield (
            s.name,
            s.host,
            s.path,
            root,
            nginx_locked(s.host, s.path) + routes_locked(s.host, root),
        )


def page_url(base, rel):
    """news/index.html -> base + news/ ; index.html@p=12.html -> base + ?p=12"""
    m = re.match(r'(.*?)index\.html(?:@(.*)\.html)?$', rel)
    if not m:
        return base + rel
    return (
        base + urllib.parse.quote(m.group(1)) + ('?' + m.group(2) if m.group(2) else '')
    )


HREF = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*(["'])(.*?)\1""", re.I | re.S)


def targets(args, host, path, root, locked):
    base = f'https://{host}{path}'
    try:
        locked = locked + [
            line.split()[0]
            for line in open(
                os.path.join(root, '.archive', 'protected.txt'), encoding='utf-8'
            )
            if line.strip()
        ]
    except OSError:
        pass

    def is_locked(u):
        return any(u.startswith(p) for p in locked)

    pages, files = [], set()
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith('.'))
        for n in sorted(names):
            if not n.endswith('.html'):
                continue
            f = os.path.join(d, n)
            rel = os.path.relpath(f, root).replace(os.sep, '/')
            if not re.search(r'(^|/)index\.html(@.*\.html)?$', rel):
                continue  # not a page of its own (wget's leftovers)
            u = page_url(base, rel)
            if is_locked(u):
                continue
            pages.append(u)
            if args.files:
                folder = os.path.dirname(f)
                for m in HREF.finditer(
                    open(f, encoding='utf-8', errors='replace').read()
                ):
                    h = html.unescape(m.group(2)).split('#')[0].split('?')[0]
                    if (
                        not h
                        or re.match(r'[a-z][\w+.-]*:', h, re.I)
                        or not FILE_EXT.search(h)
                    ):
                        continue
                    h = urllib.parse.unquote(h)
                    if h.startswith('/'):
                        if not h.startswith(path):
                            continue  # another archive or the live site
                        target = os.path.join(root, h[len(path) :])
                    else:
                        target = os.path.join(folder, h)
                    target = os.path.normpath(target)
                    if target.startswith(root + os.sep) and os.path.isfile(target):
                        fu = base + urllib.parse.quote(
                            os.path.relpath(target, root).replace(os.sep, '/')
                        )
                        if not is_locked(fu):
                            files.add(fu)
    return pages, sorted(files)


def keys():
    acc = os.environ.get('WAYBACK_ACCESS_KEY')
    sec = os.environ.get('WAYBACK_SECRET_KEY')
    f = os.path.join(CONFIG, 'wayback-keys')
    if not (acc and sec) and os.path.isfile(f):
        if os.stat(f).st_mode & 0o077:
            print(
                f'warning: {f} can be read by other users; chmod 600 it',
                file=sys.stderr,
            )
        for line in open(f, encoding='utf-8'):
            m = re.match(
                r'\s*(WAYBACK_ACCESS_KEY|WAYBACK_SECRET_KEY)\s*=\s*([\'"]?)(\S+?)\2\s*$',
                line,
            )
            if m:
                acc, sec = (
                    (m.group(3), sec)
                    if m.group(1).endswith('ACCESS_KEY')
                    else (acc, m.group(3))
                )
    if not (acc and sec):
        ini = configparser.ConfigParser()
        ini.read(
            [
                os.path.expanduser('~/.config/internetarchive/ia.ini'),
                os.path.expanduser('~/.config/ia.ini'),
                os.path.expanduser('~/.ia'),
            ]
        )
        if ini.has_section('s3'):
            acc, sec = (
                ini.get('s3', 'access', fallback=None),
                ini.get('s3', 'secret', fallback=None),
            )
    if not (acc and sec):
        print(
            'no archive.org keys: set WAYBACK_ACCESS_KEY and WAYBACK_SECRET_KEY in\n'
            f'  {f} (chmod 600), or in the environment.\n'
            '  Get them at https://archive.org/account/s3.php',
            file=sys.stderr,
        )
        return None
    return f'LOW {acc}:{sec}'


# archive.org blocks an address that sends it too many requests, for a few
# minutes at first and longer if it goes on: new connections are refused. So
# every request (submissions and status checks alike) keeps to one pace, well
# under the limit of about 15 a minute, and a refused connection or a timeout
# means "wait and try the same request again", never "this page failed".
SCALE = float(
    os.environ.get('WSA_SUBMIT_TIME_SCALE') or 1
)  # tests run the clock faster
PACE = 6 * SCALE  # seconds between requests: 10 a minute
POLL = 30 * SCALE  # how often to ask about one running capture
BACKOFF = [60, 120, 300, 600, 900, 1800]  # waits after archive.org stops answering
REPORT = 60 * SCALE  # seconds between progress lines
last_request = 0.0


def call(url, data=None):
    """One request. (HTTP status, JSON body); status 0 when no answer came."""
    global last_request
    time.sleep(max(0.0, last_request + PACE - time.monotonic()))
    last_request = time.monotonic()
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(data).encode() if data else None,
        headers={'Authorization': AUTH, 'Accept': 'application/json', 'User-Agent': UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode('utf-8', 'replace') or '{}')
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode('utf-8', 'replace') or '{}')
        except ValueError:
            body = {}
        return e.code, body
    except urllib.error.URLError as e:
        return 0, {'message': str(e.reason)}
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
    ) as e:  # reset, cut off, not JSON
        return 0, {'message': str(e) or type(e).__name__}


def session_limit(body):
    """Save Page Now's "the account already has its most captures running"."""
    return (
        'session-limit' in body.get('status_ext', '')
        or re.search(
            r'limit of active Save Page Now sessions', body.get('message', ''), re.I
        )
        is not None
    )


def call_patiently(url, data=None):
    """call(), repeated after a wait while archive.org does not answer, is
    overloaded (5xx) or asks us to slow down (429). None if it never recovers.
    A 429 for too many running captures is returned: the caller waits for one."""
    for wait in BACKOFF + [None]:
        code, body = call(url, data)
        if code and (code < 500 and code != 429 or session_limit(body)):
            return code, body
        if wait is None:
            return None
        why = body.get('message') or f'HTTP {code}'
        print(
            f'[{time.strftime("%H:%M:%S")}] archive.org did not answer ({why}); '
            f'waiting {wait // 60} min, then trying again',
            flush=True,
        )
        time.sleep(wait * SCALE)


def save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    common.write_atomic(STATE, json.dumps(state, indent=0), errors='strict')


GAVE_UP = (
    'archive.org stopped answering for over an hour; run the same command again later'
)


# ------------------------------------------------------------------ submit
def run(args):
    global AUTH, NGINX_DIR, last_request
    NGINX_DIR = config_value('NGINX_DIR', '/etc/nginx')
    last_request = 0.0
    known = sitelist.load()
    try:
        chosen = [sitelist.find(known, w) for w in args.archives] or [
            s for s in known if s.status == 'live'
        ]
    except sitelist.Unknown as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    if not chosen:
        print(f'no live sites in {sitelist.list_file()}', file=sys.stderr)
        return 1
    work = []
    for name, host, path, root, locked in archives(chosen):
        # The deploy verdict (lib/report.py): an archive without a report it can
        # read is skipped, never taken as having nothing to review.
        try:
            review = reports.pending_review(reports.load(root))
        except reports.Unusable as e:
            print(f'{name}: skipped, {e}')
            continue
        if review:
            print(
                f'{name}: skipped, {len(review)} files await review (.archive/inventory.txt)'
            )
            continue
        pages, files = targets(args, host, path, root, locked)
        work.append((name, pages, files))
        print(
            f'{name}: {len(pages)} pages'
            + (f', {len(files)} linked files' if args.files else '')
        )
    # Every archive's pages before any linked file: the files (full-size photos,
    # video) use up most of a day's bandwidth, and the pages matter most.
    queue = [u for _, pages, _ in work for u in pages] + [
        u for _, _, files in work for u in files
    ]

    state = {}
    try:
        state = json.load(open(STATE, encoding='utf-8'))
    except (OSError, ValueError):
        pass
    done = {u for u, s in state.items() if s.get('status') in ('success', 'recent')}
    queue = [u for u in queue if u not in done]
    print(f'{len(queue)} to submit ({len(done)} already captured, per {STATE})')
    if args.max:
        queue = queue[: args.max]
    if args.dry_run:
        show = queue if args.list else queue[:20]
        for u in show:
            print('  ' + u)
        if len(queue) > len(show):
            print(f'  ... and {len(queue) - len(show)} more (--list shows all)')
        return 0
    if not queue:
        return 0
    AUTH = keys()
    if AUTH is None:
        return 1

    r = call_patiently(SAVE + '/status/user')
    if r is None:
        print(GAVE_UP, file=sys.stderr)
        return 1
    code, user = r
    if code == 401 or code == 403:
        print(
            'archive.org refused the keys (check them at https://archive.org/account/s3.php)',
            file=sys.stderr,
        )
        return 1
    slots = max(1, int(user.get('available') or 1))
    print(
        f'account: {user.get("daily_captures", "?")} of {user.get("daily_captures_limit", "?")} captures '
        f'used today (by anything using these keys); {slots} can run at a time'
    )
    print(
        f'progress is printed every {round(REPORT / 60) or 1} min; stopping and running again is safe',
        flush=True,
    )

    pending = {}  # job id -> [url, when last asked]
    counts = {'captured': 0, 'recent': 0, 'failed': 0}
    stop = None
    started = time.monotonic()
    last_report = 0.0
    i = 0
    # archive.org still counts a capture as running for a little while after it
    # reports it finished. Once it has said "too many running", the next submission
    # waits until a capture finishes (or HOLD passes, for captures this run does
    # not know about, such as a stopped run's) and then SETTLE more seconds.
    HOLD, SETTLE = 120 * SCALE, 20 * SCALE
    hold_until, waiting_for_finish, settle, last_finished = 0.0, False, 0.0, 0.0
    limit_hits = 0

    def finished_one(last_finished, waiting_for_finish, hold_until):
        last_finished = time.monotonic()
        if waiting_for_finish:
            waiting_for_finish, hold_until = False, last_finished
        return last_finished, waiting_for_finish, hold_until

    def report():
        finished = sum(counts.values())
        line = (
            f'[{time.strftime("%H:%M:%S")}] {finished} of {len(queue)} done: {counts["captured"]} captured, '
            f'{counts["recent"]} skipped (captured within {args.within}), {counts["failed"]} failed; '
            f'{len(pending)} capturing now'
        )
        if finished >= 3 and finished < len(queue):
            left = (time.monotonic() - started) / finished * (len(queue) - finished)
            line += f'; about {int(left // 3600)} h {int(left % 3600 // 60)} min left'
        print(line, flush=True)

    def fail(u, why):
        state[u] = {'status': 'error', 'why': why, 't': int(time.time())}
        counts['failed'] += 1
        print(f'  failed: {u} ({why})', flush=True)

    while (i < len(queue) and not stop) or pending:
        now = time.monotonic()
        due = [job for job, (u, asked) in pending.items() if now - asked >= POLL]
        if due:  # ask about the capture asked about longest ago
            job = min(due, key=lambda j: pending[j][1])
            r = call_patiently(f'{SAVE}/status/{job}')
            if r is None:
                stop = GAVE_UP
                break
            s = r[1]
            u = pending[job][0]
            if s.get('status') == 'pending':
                pending[job][1] = time.monotonic()
            elif s.get('status') == 'success':
                del pending[job]
                state[u] = {
                    'status': 'success',
                    'ts': s.get('timestamp'),
                    't': int(time.time()),
                }
                counts['captured'] += 1
                last_finished, waiting_for_finish, hold_until = finished_one(
                    last_finished, waiting_for_finish, hold_until
                )
            else:
                del pending[job]
                fail(u, s.get('status_ext') or s.get('message') or '?')
                last_finished, waiting_for_finish, hold_until = finished_one(
                    last_finished, waiting_for_finish, hold_until
                )
        elif (
            i < len(queue)
            and not stop
            and len(pending) < slots
            and now >= hold_until
            and now - last_finished >= settle
        ):
            u = queue[i]
            r = call_patiently(
                SAVE,
                {
                    'url': u,
                    'if_not_archived_within': args.within,
                    'skip_first_archive': '1',
                    'delay_wb_availability': '1',
                },
            )
            if r is None:
                stop = GAVE_UP
                break
            code, body = r
            ext, msg = body.get('status_ext', ''), body.get('message', '')
            # "This URL has been already captured 1 times today" comes with the same
            # status_ext as the account's daily limit, but only concerns this URL.
            if re.search(
                r'same snapshot|archived within|URL has been already captured',
                msg,
                re.I,
            ):
                state[u] = {'status': 'recent', 't': int(time.time())}
                counts['recent'] += 1
                i += 1
            elif body.get('job_id'):
                pending[body['job_id']] = [u, time.monotonic()]
                i += 1
            elif 'bandwidth' in ext or 'bandwidth' in msg:
                stop = 'the account reached its daily bandwidth limit; run the same command again tomorrow'
            elif 'daily' in ext or 'daily' in msg:
                stop = 'the account reached its daily capture limit; run the same command again tomorrow'
            elif session_limit(body):
                # archive.org counts more captures running than we do: wait for one
                # to finish, and from now on leave a little room after each one
                limit_hits += 1
                waiting_for_finish, settle = bool(pending), SETTLE
                hold_until = time.monotonic() + (HOLD * 10 if pending else HOLD)
                print(
                    f'[{time.strftime("%H:%M:%S")}] archive.org: {slots} captures already running; '
                    'waiting for one to finish',
                    flush=True,
                )
            else:
                fail(u, ext or msg or f'HTTP {code}')
                i += 1
        else:
            time.sleep(min(PACE, POLL))  # captures running, nothing to ask yet
        save_state(state)
        if time.monotonic() - last_report >= REPORT:
            last_report = time.monotonic()
            report()

    save_state(state)
    print(
        f'done: {counts["captured"]} captured, {counts["recent"]} skipped (captured within {args.within}), '
        f'{counts["failed"]} failed, {len(queue) - i + len(pending)} not submitted yet'
        + (f' ({stop})' if stop else '')
    )
    if limit_hits:
        print(
            f'archive.org said {limit_hits} times that {slots} captures were already running; '
            'the run waited for one to finish each time.'
        )
    if counts['failed']:
        print(f'Failed addresses are kept in {STATE} and tried again on the next run.')
    print('New captures show up in the Wayback Machine within about a day.')
    if stop == GAVE_UP:
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='wp-static-archive submit',
        description='Submit live sites to the Wayback Machine (Save Page Now).',
    )
    ap.add_argument(
        'archives',
        nargs='*',
        metavar='SITE',
        help='a site from the list (default: every live one)',
    )
    ap.add_argument(
        '--dry-run',
        action='store_true',
        help='list what would be submitted, submit nothing',
    )
    ap.add_argument(
        '--files',
        action='store_true',
        help='also submit linked files: photos, video, documents',
    )
    ap.add_argument(
        '--within',
        default='30d',
        help='skip what was captured this recently (Save Page Now syntax)',
    )
    ap.add_argument(
        '--list',
        action='store_true',
        help='with --dry-run: list every address, not the first 20',
    )
    ap.add_argument(
        '--max',
        type=int,
        default=0,
        help='stop after this many submissions (0: no limit)',
    )
    args = ap.parse_args(argv)
    return run(args)


if __name__ == '__main__':
    sys.exit(main())
