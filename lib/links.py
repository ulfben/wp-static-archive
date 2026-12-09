#!/usr/bin/env python3
"""
lib/links.py: check the links an archive makes to other sites, and optionally
point them at the Internet Archive's Wayback Machine.

Run by wp-static-archive after link repair, or by hand on an existing archive:

  lib/links.py --site ARCHIVE_ROOT --sub /2015 --url https://example.org/2015/ \\
               --reports DIR [--dates FILE] [--mode keep|annotate|wayback|off] \\
               [--hosts FILE] [--cache DIR] [--budget MINUTES] [--report-only]

Every link to another site (<a href="http...">) is checked: does it still
answer, did it move to another site, does it look like a parked domain. Where
a link will use one, the Wayback Machine snapshot from around when the page
was published is looked up. The results go to REPORTS/external.txt, grouped by
host, so a person can decide per host what should happen to its links. See
docs/external-links.md.

What happens to the links (--mode, EXTERNAL_LINKS in the config):
  keep      nothing; only the report, and no snapshot lookups (the default)
  annotate  a small archived-copy icon after each text link, to the snapshot
            closest to the page's publication date; links that are dead
            beyond doubt (no such host, 404/410) point at the snapshot instead
  wayback   the link itself points to that snapshot
  off       no checks, no report, no network

Per-host decisions in the hosts file override the mode, one per line:

  www.example.edu    wayback                    # the school closed
  *.example.edu      annotate
  blog.example.edu   https://blog.example.org   # same site, new address
  shop.example.com   keep

The most specific host wins. A URL as the action replaces the scheme and host
and keeps the path and query.

The Wayback Machine answers slowly (seconds per lookup), so one run spends at
most --budget minutes (default 5; 0 for no limit) on lookups, dead links
first. Links still waiting are left as they were and the next run continues.
Live checks are cached for a week and snapshots for good (--cache), so
rebuilds are fast and polite to other sites. --report-only fills the cache and
writes the report without changing any page: run it on a hard-link copy of a
live archive, with no budget, to prepare a rebuild of many sites. Running it
twice changes nothing the second time.
"""

import argparse, calendar, concurrent.futures, csv, datetime, html, json, os, re, socket, ssl, sys, time
import urllib.error, urllib.parse, urllib.request

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

UA = 'Mozilla/5.0 (compatible; %s; link check)' % os.environ.get(
    'USER_AGENT', 'wp-static-archive'
)
LIVE_TTL = 7 * 86400
MISS_TTL = 30 * 86400
LATE = 2 * 365 * 86400  # a snapshot this long after the page may show something else
WAYBACK_HOSTS = (
    'web.archive.org',
    'archive.org',
    'www.archive.org',
    'wayback.archive.org',
)
ACTIONS = ('keep', 'annotate', 'wayback')


# ------------------------------------------------------------------ settings
def load_rules(path):
    rules = {}
    if not path or not os.path.isfile(path):
        return rules
    with open(path, encoding='utf-8') as fh:
        lines = fh.readlines()
    for n, line in enumerate(lines, 1):
        line = re.split(r'\s#', ' ' + line, maxsplit=1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or not (
            parts[1] in ACTIONS or re.match(r'https?://[^/\s]+', parts[1])
        ):
            print(
                f'warning: {path}:{n}: expected "host action", ignored: {line}',
                file=sys.stderr,
            )
            continue
        rules[parts[0].lower()] = parts[1]
    return rules


def rule_for(host):
    """(pattern, action) of the most specific rule for host, or (None, None)."""
    h = host.lower()
    best = (None, None, -1)
    for pat, act in RULES.items():
        if pat.startswith('*.'):
            base = pat[2:]
            if h == base or h.endswith('.' + base):
                score = len(base)
            else:
                continue
        elif common.host_key(h) == common.host_key(pat):
            score = 1000 + len(pat)  # an exact host beats any wildcard
        else:
            continue
        if score > best[2]:
            best = (pat, act, score)
    return best[0], best[1]


# ------------------------------------------------------------------ page dates
def page_key(f):
    """Archive file -> its address relative to the site: 'news/x/', '?p=12'."""
    rel = os.path.relpath(f, SITE).replace(os.sep, '/')
    m = re.match(r'(.*?)index\.html(?:@(.*)\.html)?$', rel)
    if not m:
        return rel
    return m.group(1) + ('?' + m.group(2) if m.group(2) else '')


DATE_LISTING = re.compile(
    r'^(?:\?m=)?((?:19|20)\d\d)(?:/?(0[1-9]|1[0-2])(?:/?(0[1-9]|[12]\d|3[01]))?)?(?:/|$|&)'
)


def date_of(f):
    key = page_key(f)
    if key in DATES:
        return DATES[key]
    m = DATE_LISTING.match(
        key
    )  # 2018/12/, 2018/12/page/2/, ?m=201812: the end of that period
    if m:
        y, mo = int(m.group(1)), int(m.group(2) or 12)
        day = int(m.group(3)) if m.group(3) else calendar.monthrange(y, mo)[1]
        return f'{y}{mo:02}{day:02}'
    return DEFAULT_DATE


def epoch(ts):
    try:
        return (
            datetime.datetime.strptime(ts[:8], '%Y%m%d')
            .replace(tzinfo=datetime.timezone.utc)
            .timestamp()
        )
    except ValueError:
        return 0


# ------------------------------------------------------------------ find links
A_TAG = re.compile(r'<a\b([^>]*)>(.*?)</a>', re.I | re.S)
HREF = re.compile(r"""(\bhref\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
SNAP_CLASS = 'archive-snapshot'
WAS = 'data-archive-was'  # on links this step changed: the original address
SNAP_LINK = re.compile(r'\s?<a class="' + SNAP_CLASS + r'"[^>]*>.*?</a>', re.S)
SCRIPT = re.compile(r'<script\b.*?</script>|<!--.*?-->', re.I | re.S)


def external(href):
    """The href as an outbound http(s) URL, or None."""
    u = html.unescape(href).strip()
    if not re.match(r'https?://', u, re.I):
        return None
    try:
        s = urllib.parse.urlsplit(u)
        host = (s.hostname or '').lower()
    except ValueError:
        return None
    if not host or common.host_key(s.netloc) == HOST or host in WAYBACK_HOSTS:
        return None
    return u


def load_cache(name):
    try:
        return json.loads(
            common.read_text(os.path.join(a.cache, name), errors='strict')
        )
    except (OSError, ValueError):
        return {}


def save_cache(name, data):
    common.write_atomic(os.path.join(a.cache, name), json.dumps(data), errors='strict')


PARKED = re.compile(
    r'domain (?:name )?(?:is |may be )?for sale|buy this domain|this domain (?:has expired|is parked)|'
    r'parked (?:free|domain)|domain parking|hugedomains|sedoparking|sedo\.com|dan\.com|afternic|'
    r'related searches|is available for purchase|domain has been registered',
    re.I,
)
TITLE = re.compile(r'<title[^>]*>(.*?)</title>', re.I | re.S)


def ascii_url(url):
    """The address as a request can send it: an IDNA host, and percent-encoded
    path and query where the page wrote them as plain text (“quotes”, å, spaces)."""
    p = urllib.parse.urlsplit(url)
    host = p.hostname or ''
    try:
        host = host.encode('idna').decode('ascii')
    except UnicodeError:
        pass
    netloc = host + (f':{p.port}' if p.port else '')
    if p.username:
        netloc = p.username + (':' + p.password if p.password else '') + '@' + netloc
    safe = "/:@!$&'()*+,;=~%?"
    return urllib.parse.urlunsplit(
        (
            p.scheme,
            netloc,
            urllib.parse.quote(p.path, safe=safe),
            urllib.parse.quote(p.query, safe=safe),
            '',
        )
    )


def fetch(url, verify=True):
    ctx = None if verify else ssl._create_unverified_context()
    req = urllib.request.Request(
        ascii_url(url), headers={'User-Agent': UA, 'Accept': 'text/html,*/*'}
    )
    with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
        body = r.read(65536).decode('utf-8', 'replace')
        return r.status, r.geturl(), body


def check_live(url):
    res = {'t': time.time()}
    try:
        try:
            code, final, body = fetch(url)
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                code, final, body = fetch(url, verify=False)
                res['note'] = 'bad certificate'
            else:
                raise
        res.update(code=code, final=final)
        m = TITLE.search(body)
        res['title'] = (
            re.sub(r'\s+', ' ', html.unescape(m.group(1))).strip()[:120] if m else ''
        )
        res['parked'] = bool(PARKED.search(body))
    except urllib.error.HTTPError as e:
        res.update(code=e.code)
    except urllib.error.URLError as e:
        r = e.reason
        res['error'] = (
            'dns'
            if isinstance(r, socket.gaierror)
            else 'timeout'
            if isinstance(r, (socket.timeout, TimeoutError))
            else 'refused'
            if isinstance(r, ConnectionRefusedError)
            else str(r)[:60]
        )
    except (socket.timeout, TimeoutError):
        res['error'] = 'timeout'
    except Exception as e:
        res['error'] = type(e).__name__
    return url, res


def state(url):
    """ok, moved, parked, blocked, dead or error, and a few words of evidence."""
    r = LIVE.get(url, {})
    if r.get('error'):
        return 'dead', r['error']
    code = r.get('code') or 0
    if code in (404, 410):
        return 'dead', str(code)
    if code in (401, 403, 429):
        return 'blocked', str(code)
    if code >= 500 or not code:
        return 'error', str(code)
    if r.get('parked'):
        return 'parked', 'looks parked: ' + (r.get('title') or '?')
    fh = common.host_key(urllib.parse.urlsplit(r.get('final') or url).hostname)
    if fh != common.host_key(urllib.parse.urlsplit(url).hostname):
        return 'moved', 'now ' + fh
    return 'ok', r.get('note', '')


def gone_for_good(url):
    """Dead beyond doubt: the name or the page is gone, or nothing listens.
    A timeout or a server error may be temporary, so they do not count."""
    r = LIVE.get(url, {})
    return r.get('error') in ('dns', 'refused') or r.get('code') in (404, 410)


def stale(r, ttl):
    return time.time() - r.get('t', 0) > ttl


def snap_key(url, ts):
    return url + ' ' + ts[:6]


def lookup(url, ts):
    """Closest Wayback capture of url to ts that answered 200: {'ts': ...} or {}."""
    q = urllib.parse.urlencode(
        {
            'url': url,
            'closest': ts,
            'sort': 'closest',
            'limit': '1',
            'filter': 'statuscode:200',
            'fl': 'timestamp',
        }
    )
    for wait in (0, 5, 15, 45):
        if DEADLINE and time.time() + wait > DEADLINE:
            PENDING.add(snap_key(url, ts))
            return snap_key(url, ts), None
        time.sleep(wait)
        try:
            req = urllib.request.Request(
                'https://web.archive.org/cdx/search/cdx?' + q,
                headers={'User-Agent': UA},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                line = (
                    r.read().decode('utf-8', 'replace').strip().split('\n')[0].strip()
                )
            return snap_key(url, ts), (
                {'ts': line, 't': time.time()}
                if re.fullmatch(r'\d{14}', line)
                else {'t': time.time()}
            )
        except urllib.error.HTTPError as e:
            if e.code not in (429, 502, 503, 504):
                return snap_key(url, ts), {'t': time.time()}
        except Exception:
            pass
    return snap_key(url, ts), None  # not cached: try again next build


# Which actions each link gets, and which snapshots that needs.
def action_for(url):
    pat, act = rule_for(urllib.parse.urlsplit(url).hostname)
    return pat, act or a.mode


def snapshot(url, ts):
    """(wayback URL, capture ts, why not) for url as of ts."""
    s = SNAPS.get(snap_key(url, ts))
    if s is None:
        return (
            None,
            None,
            'lookup pending' if snap_key(url, ts) in PENDING else 'lookup failed',
        )
    if 'ts' not in s:
        return None, None, 'no snapshot'
    if epoch(s['ts']) - epoch(ts) > LATE:
        return None, s['ts'], 'only a later snapshot'
    return f'https://web.archive.org/web/{s["ts"]}/{url}', s['ts'], ''


def snapshot_note(url, ts, did=''):
    """What the report says about this link's Wayback snapshot: the snapshot
    date, why there is none, or that it was not looked up. did is what happened
    to the link itself, which decides between two reasons for no snapshot."""
    key = snap_key(url, ts)
    if key in SNAPS:
        snap, sts, why = snapshot(url, ts)
        if sts and snap:
            return f'snapshot {sts[:8]}'
        if did.startswith('left as it was (') and not snap:
            return 'no usable snapshot'
        return why + (f' ({sts[:8]})' if sts else '')
    if key in PENDING:
        return 'snapshot lookup pending (time budget; next build continues)'
    if (url, ts) in need:
        return 'snapshot lookup failed (tried again next build)'
    return 'no snapshot looked up (keep)'


def rewritten(url, base):
    p = urllib.parse.urlsplit(url)
    return (
        base.rstrip('/')
        + (p.path or '/')
        + ('?' + p.query if p.query else '')
        + ('#' + p.fragment if p.fragment else '')
    )


# a small "earlier version" icon in the link colour; the text stays for screen readers,
# and the padding makes the tap area about twice the icon
ICON = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
    "stroke='black' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'%3E"
    "%3Cpath d='M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5'/%3E%3Cpath d='M3.5 3.5v5h5'/%3E"
    "%3Cpath d='M12 7.5V12l3 2'/%3E%3C/svg%3E"
)
CSS = (
    '.archive-snapshot{display:inline-block;box-sizing:content-box;width:.9em;height:.9em;'
    'padding:.4em .35em;margin:-.4em -.35em -.4em -.15em;vertical-align:-.1em;'
    'overflow:hidden;text-indent:200%;white-space:nowrap;'
    'background:currentColor content-box;opacity:.7;'
    '-webkit-mask:url("'
    + ICON
    + '") center/.9em no-repeat;mask:url("'
    + ICON
    + '") center/.9em no-repeat}'
    '.archive-snapshot:hover,.archive-snapshot:focus-visible{opacity:1}'
)
STYLE = re.compile(r'<style id="archive-links">.*?</style>\n?', re.S)


ATTENTION = ('dead', 'parked', 'moved', 'error')


def host_summary(items):
    states = {}
    for _, u in items:
        states.setdefault(state(u)[0], set()).add(u)
    return states


def run(site, args):
    global a, SITE, URL, HOST, RULES, DATES, DEFAULT_DATE, JUDGE
    global LIVE, SNAPS, PENDING, DEADLINE, need, done_by_link, counts, links
    a, SITE = args, site.root
    URL = site.url if site.url.endswith('/') else site.url + '/'
    HOST = site.host
    RULES = load_rules(a.hosts)

    DATES = {}
    POST_DATES = []  # blog posts only: pages (galleries, archives) are often added years later
    if a.dates and os.path.isfile(a.dates):
        with open(a.dates, encoding='utf-8', errors='replace', newline='') as fh:
            rows = list(csv.reader(fh))
        base = re.sub(r'^https?://[^/]+', '', URL)
        for row in rows:
            # post_date,post_type,url (older files: post_date,url)
            if len(row) == 2:
                row = [row[0], '', row[1]]
            if len(row) < 3:
                continue
            d, kind, u = row[:3]
            m = re.match(r'(\d{4})-(\d\d)-(\d\d)', d)
            s = re.sub(r'^https?://[^/]+', '', u)
            if m and s.startswith(base):
                DATES[s[len(base) :]] = m.group(1) + m.group(2) + m.group(3)
                if kind == 'post':
                    POST_DATES.append(DATES[s[len(base) :]])
    # Pages WordPress has no date for (front page, category listings): the newest
    # blog post, i.e. when the site was last current.
    DEFAULT_DATE = max(POST_DATES or DATES.values() or [time.strftime('%Y%m%d')])

    links = []  # (file, url, is_text)
    for f in sorted(common.walk_pages(SITE)):
        t = SCRIPT.sub('', common.read_text(f, errors='surrogateescape'))
        for m in A_TAG.finditer(t):
            if SNAP_CLASS in m.group(1) or WAS in m.group(1):
                continue
            h = HREF.search(m.group(1))
            u = external(h.group(3)) if h else None
            if u:
                links.append((f, u, bool(re.sub(r'<[^>]*>|&nbsp;|\s', '', m.group(2)))))

    # ------------------------------------------------------------------ checks
    os.makedirs(a.cache, exist_ok=True)

    LIVE = load_cache('live.json')
    SNAPS = load_cache('wayback.json')

    urls = sorted({u for _, u, _ in links})
    OUR_ERRORS = (
        'UnicodeEncodeError',
        'UnicodeError',
        'InvalidURL',
        'ValueError',
    )  # the check failed, not the site
    todo = [
        u
        for u in urls
        if u not in LIVE
        or stale(LIVE[u], LIVE_TTL)
        or LIVE[u].get('error') in OUR_ERRORS
    ]
    if todo:
        print(
            f'checking {len(todo)} outbound links ({len(urls) - len(todo)} cached)',
            file=sys.stderr,
        )
        with concurrent.futures.ThreadPoolExecutor(16) as pool:
            for u, res in pool.map(check_live, todo):
                LIVE[u] = res
        save_cache('live.json', LIVE)

    DEADLINE = time.time() + a.budget * 60 if a.budget > 0 else None
    PENDING = set()  # lookups the time budget left for the next build

    # Snapshots are looked up only for links whose action uses them (annotate or
    # wayback, from the mode or a host rule): keep mode stays fast. Dead links
    # first, since annotate replaces those; then by how often a link appears.
    need = set()
    for f, u, _ in links:
        _, act = action_for(u)
        if act in ('annotate', 'wayback'):
            need.add((u, date_of(f)))
    uses = {}
    for _, u, _ in links:
        uses[u] = uses.get(u, 0) + 1
    todo = sorted(
        (
            (u, ts)
            for u, ts in need
            if snap_key(u, ts) not in SNAPS
            or (
                'ts' not in SNAPS[snap_key(u, ts)]
                and stale(SNAPS[snap_key(u, ts)], MISS_TTL)
            )
        ),
        key=lambda x: (not gone_for_good(x[0]), -uses[x[0]], x),
    )
    if todo:
        budget = f', at most {a.budget:g} minutes' if DEADLINE else ''
        print(
            f'looking up {len(todo)} Wayback Machine snapshots{budget}', file=sys.stderr
        )
        done = 0
        with concurrent.futures.ThreadPoolExecutor(
            2
        ) as pool:  # archive.org limits the rate
            for k, res in pool.map(lambda x: lookup(*x), todo):
                if res is not None:
                    SNAPS[k] = res
                done += 1
                if done % 50 == 0:
                    save_cache('wayback.json', SNAPS)
        save_cache('wayback.json', SNAPS)

    # ------------------------------------------------------------------ apply
    done_by_link = {}  # (file, url) -> what was done
    counts = dict(annotated=0, wayback=0, rewritten=0)

    for f in sorted({f for f, _, _ in links}):
        t = old = common.read_text(f, errors='surrogateescape')
        ts = date_of(f)
        masked = {}

        def hide(m):
            masked[f'\0{len(masked)}\0'] = m.group(0)
            return f'\0{len(masked) - 1}\0'

        t = SCRIPT.sub(hide, t)

        def apply(m):
            attrs, inner = m.group(1), m.group(2)
            if SNAP_CLASS in attrs or WAS in attrs:
                return m.group(0)
            h = HREF.search(attrs)
            u = external(h.group(3)) if h else None
            if not u:
                return m.group(0)
            _, act = action_for(u)
            is_text = bool(re.sub(r'<[^>]*>|&nbsp;|\s', '', inner))
            if act.startswith('http'):
                new = rewritten(u, act)
                done_by_link[f, u] = 'address changed to ' + new
                counts['rewritten'] += 1
                attrs = (
                    attrs[: h.start(3)]
                    + html.escape(new, quote=True)
                    + attrs[h.end(3) :]
                )
                return f'<a{attrs} {WAS}="{html.escape(u, quote=True)}">{inner}</a>'
            if act == 'keep':
                return m.group(0)
            if act == 'annotate' and gone_for_good(u):
                act = 'wayback'  # an "(archived)" next to a dead link helps less than fixing it
            snap, sts, why = snapshot(u, ts)
            if not snap:
                done_by_link[f, u] = (
                    'left as it was (' + why + (f' {sts[:8]}' if sts else '') + ')'
                )
                return m.group(0)
            if act == 'wayback':
                done_by_link[f, u] = 'pointed at the Wayback Machine'
                counts['wayback'] += 1
                attrs = (
                    attrs[: h.start(3)]
                    + html.escape(snap, quote=True)
                    + attrs[h.end(3) :]
                )
                return f'<a{attrs} {WAS}="{html.escape(u, quote=True)}">{inner}</a>'
            if not is_text:
                done_by_link[f, u] = 'left as it was (image link)'
                return m.group(0)
            done_by_link[f, u] = 'archived copy added'
            counts['annotated'] += 1
            when = datetime.datetime.strptime(sts[:8], '%Y%m%d').strftime('%B %Y')
            # no space between: the icon never wraps onto a line of its own
            return (
                m.group(0)
                + f'<a class="{SNAP_CLASS}" href="{html.escape(snap, quote=True)}"'
                f' title="Archived copy from {when}, in the Internet Archive">(archived)</a>'
            )

        t = SNAP_LINK.sub('', t)  # a second run starts from the original links
        t = A_TAG.sub(apply, t)
        for k, v in masked.items():
            t = t.replace(k, v)
        t = STYLE.sub('', t)
        if SNAP_CLASS in t and '</head>' in t:
            t = t.replace(
                '</head>', f'<style id="archive-links">{CSS}</style>\n</head>', 1
            )
        if t != old and not a.report_only:
            common.write_text(f, t)

    # ------------------------------------------------------------------ report
    by_host = {}
    for f, u, is_text in links:
        by_host.setdefault(
            common.host_key(urllib.parse.urlsplit(u).hostname), []
        ).append((f, u))

    # What a person has to judge: a host that moved or looks parked may or may not
    # still be the same thing. Dead links need a decision only while nothing
    # handles them (keep mode); annotate and wayback point them at a snapshot.
    JUDGE = ('parked', 'moved', 'error') + (('dead',) if a.mode == 'keep' else ())

    rows = []
    for host, items in by_host.items():
        states = host_summary(items)
        pat, act = action_for(items[0][1])
        bad = sum(len(v) for k, v in states.items() if k in ATTENTION)
        judge = any(k in JUDGE for k in states)
        rows.append(
            (pat is None and judge, bad, len(items), host, items, states, pat, act)
        )
    rows.sort(key=lambda r: (not r[0], -r[1], -r[2], r[3]))

    dead_links = sum(1 for _, u, _ in links if state(u)[0] in ATTENTION)
    undecided = sum(1 for r in rows if r[0])
    rel = lambda f: os.path.relpath(f, SITE).replace(os.sep, '/')

    out = [
        f'# Links to other sites: {len(links)} links to {len(by_host)} hosts on '
        f'{len({f for f, _, _ in links})} pages. Mode: {a.mode}.',
        f'# Per-host decisions: {a.hosts or "(none)"} ({len(RULES)} rules). See docs/external-links.md.',
        *(
            [
                '# Report only: no page was changed; "done" below is what a build would do.'
            ]
            if a.report_only
            else []
        ),
        *(
            [
                f'# {len(PENDING)} snapshot lookups did not fit in the {a.budget:g}-minute budget; links that need'
                f' them were left as they were. The next build continues (cached lookups are free).'
            ]
            if PENDING
            else []
        ),
        *(
            [
                '# keep mode: links are checked but no Wayback snapshots are looked up. Set EXTERNAL_LINKS=annotate'
                ' or wayback (or add host rules) to use them.'
            ]
            if a.mode == 'keep'
            else []
        ),
        f'# {undecided} hosts need a decision (marked DECIDE, listed first): links that moved to another site,'
        f' look parked, fail{", or are dead" if a.mode == "keep" else ""}, and no rule for the host yet.',
        '',
    ]

    for flag, bad, n, host, items, states, pat, act in rows:
        pages_n = len({f for f, _ in items})
        decision = f'{act} (rule {pat})' if pat else f'{act} (mode)'
        out.append(
            f'{host}  {n} links on {pages_n} pages  ->  {decision}'
            + ('   DECIDE' if flag else '')
        )
        now = ', '.join(
            f'{k} {len(v)}'
            for k, v in sorted(states.items(), key=lambda kv: -len(kv[1]))
        )
        out.append(f'  addresses now:  {now}')
        seen = set()
        for f, u in sorted(items, key=lambda x: x[1]):
            if u in seen:
                continue
            seen.add(u)
            st, ev = state(u)
            r = LIVE.get(u, {})
            did = done_by_link.get((f, u), '')
            then = snapshot_note(u, date_of(f), did)
            title = (
                f' "{r["title"]}"'
                if r.get('title') and st in ('ok', 'moved', 'parked')
                else ''
            )
            out.append(f'  {u}')
            out.append(
                f'      {st}{" (" + ev + ")" if ev else ""}{title}; {then or "snapshot not looked up"}'
                f'{"; " + did if did else ""}; on {rel(f)} ({date_of(f)[:4]})'
            )
        out.append('')

    common.write_text(
        os.path.join(a.reports, 'external.txt'), '\n'.join(out), errors='strict'
    )

    print(f'EXT_LINKS={len(links)}')
    print(f'EXT_HOSTS={len(by_host)}')
    print(f'EXT_BAD={dead_links}')
    print(f'EXT_UNDECIDED={undecided}')
    print(f'EXT_ANNOTATED={counts["annotated"]}')
    print(f'EXT_WAYBACK={counts["wayback"]}')
    print(f'EXT_REWRITTEN={counts["rewritten"]}')
    print(f'EXT_PENDING={len(PENDING)}')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument(
        '--site', required=True, help='archive root for this path, e.g. WORK/2015'
    )
    ap.add_argument(
        '--sub', required=True, help='URL path without trailing slash, e.g. /2015'
    )
    ap.add_argument(
        '--url', required=True, help='site URL, e.g. https://example.org/2015/'
    )
    ap.add_argument('--reports', required=True)
    ap.add_argument(
        '--dates',
        help='CSV of post_date,post_type,url (wp post list), for snapshot dates',
    )
    ap.add_argument(
        '--mode', default='keep', choices=['keep', 'annotate', 'wayback', 'off']
    )
    ap.add_argument('--hosts', help='per-host decisions (see above)')
    ap.add_argument(
        '--budget',
        type=float,
        default=5,
        help='minutes to spend on Wayback lookups this run (0: no limit); the rest wait for the next run',
    )
    ap.add_argument(
        '--report-only',
        action='store_true',
        help='write the report and fill the cache, but change no page',
    )
    ap.add_argument(
        '--cache',
        default=os.path.join(
            os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'),
            'wp-static-archive',
            'links',
        ),
    )
    args = ap.parse_args(argv)
    if args.mode == 'off':
        print('EXT_LINKS=0')
        return 0
    site = common.Site(os.path.abspath(args.site), args.url, args.sub.rstrip('/'))
    run(site, args)
    return 0


if __name__ == '__main__':
    sys.exit(main())
