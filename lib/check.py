#!/usr/bin/env python3
"""lib/check.py: what a browser sees on an archive's pages.

  lib/check.py ARCHIVE [--public] [--page PATH ...] [--jobs N] [--kept BLOCKFILE]
               [--out DIR] [--tag TAG]

`verify` checks that the content survived; this checks what it can't see.
Every page of the archive (every .html file outside .archive/) is loaded at
desktop width, in a fresh browser context (no profile, nobody's logins, no
service workers), and what the browser met is recorded:

  console    errors and uncaught exceptions
  requests   requests that failed or answered 4xx/5xx; requests to other
             hosts (and to the site's host outside the archive's path);
             mixed content (http:// on a site served over https)
  images     <img> elements that didn't load (lazy ones are made eager)

The front page is also loaded at a phone width, with a screenshot at both
(the whole page, up to MAX_HEIGHT pixels). --page PATH (a path or address
under the site) checks only the pages given, each at both widths with
screenshots.

The archive is served by a private nginx (lib/serve.py): it may be a
candidate or a built archive, content that isn't public yet, so requests to
other hosts are recorded but not sent, and an old script can't send private
pages anywhere. Requests for the site's own public address (an absolute link,
a redirect) are answered by the private server, so the check never leaves
the archive. --public loads the same pages from the site's public address
(report.json's url) as visitors get them, outside requests included.

Bounded: every page has a navigation timeout and a time budget, after which
what was seen so far is reported and the page marked as timed out; JOBS
pages (default 3) are checked at a time.

Writes only its own reports, in DIR (default
~/.local/state/wp-static-archive/check/, 0700): NAME.json, NAME.txt and the
screenshots in NAME/, where NAME is the site's host and path (example.org_2010)
plus TAG (.candidate). A new run of the same NAME replaces them.

Errors are what is broken in the archive itself: a script error, a page or
local file that doesn't load (exit 1). Warnings: an outside service that
didn't answer, a timeout, mixed content. Outside requests are sorted as
docs/workflow.md asks a person to sort them: embedded content the visitor came
to see (frames: a video, a map) is information; anything else the page loads
from elsewhere (scripts, styles, fonts, images, data) is for review, since
the page may need it to work or look right. Exit 2 if the check can't run
(no Playwright, no nginx, an archive that can't be served); stopped (Ctrl-C,
SIGTERM, SIGHUP), it cleans up and exits 130.

Needs Playwright (Python) with its Chromium, which nothing else in the tool
does; run this with the Python they are installed for.
"""

import argparse, asyncio, datetime, json, os, re, shutil, signal, sys, time, urllib.parse

sys.path.insert(
    0, os.path.dirname(os.path.realpath(__file__))
)  # run with python3 -I too
import report  # noqa: E402
import serve  # noqa: E402

SCHEMA_VERSION = 1
WIDTHS = {  # name: (viewport width, height, a phone?)
    'desktop': (1366, 900, False),
    'phone': (390, 844, True),
}
NAV_TIMEOUT = 30  # seconds for the page itself to arrive
PAGE_BUDGET = 45  # seconds for everything on one page and width
SETTLE = 1.5  # seconds after load for late scripts and images
MAX_HEIGHT = 12000  # pixels of a full-page screenshot
JOBS = 3  # pages at a time
EMBEDS = (
    'document',
)  # request types that are content the visitor came to see (frames)
INSTALL = (
    'Playwright is not installed for this Python ({python}). `check` is the one command '
    'that needs it:\n'
    '  python3 -m venv ~/.local/share/wp-static-archive/venv\n'
    '  ~/.local/share/wp-static-archive/venv/bin/pip install playwright\n'
    '  ~/.local/share/wp-static-archive/venv/bin/playwright install chromium\n'
    'and run the check with ~/.local/share/wp-static-archive/venv/bin/python. If Chromium '
    "won't start, it lacks system libraries: sudo ~/.local/share/wp-static-archive/venv/bin/"
    'playwright install-deps chromium'
)


def state_dir():
    return os.path.join(
        os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'),
        'wp-static-archive',
        'check',
    )


def report_name(site_url, tag=''):
    """example.org_2010 for https://example.org/2010/ (example.org for a root site)."""
    u = urllib.parse.urlsplit(site_url)
    path = u.path.strip('/').replace('/', '_')
    return re.sub(r'[^\w.@-]', '_', u.netloc + ('_' + path if path else '')) + tag


def page_slug(url, site):
    """A file name for a page (its address below the site's, query included),
    'front' for the site's own."""
    rest = (
        url[len(site) :]
        if url.startswith(site)
        else urllib.parse.urlsplit(url).path.lstrip('/')
    )
    rest = re.sub(r'[^\w.@=-]+', '_', urllib.parse.unquote(rest)).strip('_')
    return rest[:120] or 'front'


def pages_of(archive):
    """Every page of an archive, as addresses relative to the site's: x/ for
    x/index.html, ?page_id=5 for the plain permalink saved as
    index.html@page_id=5.html, x/?query-1-page=2 for Query Loop pagination,
    and any other .html file by its own name (as the archive's links name it).
    Sorted, the front page first; .archive/ and other dotfiles left out."""
    out = []
    for d, dirs, files in os.walk(archive):
        dirs[:] = [x for x in dirs if not x.startswith('.')]
        rel = os.path.relpath(d, archive).replace(os.sep, '/')
        rel = '' if rel == '.' else urllib.parse.quote(rel) + '/'
        for f in files:
            if f.startswith('.') or not f.endswith('.html'):
                continue
            if f == 'index.html':
                out.append(rel)
            elif f.startswith('index.html@'):
                out.append(rel + '?' + f[len('index.html@') : -len('.html')])
            else:
                out.append(rel + urllib.parse.quote(f))
    return sorted(set(out), key=lambda p: (p != '', p))


class Target:
    """Where pages are loaded from. site: the public address (https://example.org/2010/).
    base: where the browser gets them (the same, or the private server's).
    private: content that isn't public: outside requests are not sent."""

    def __init__(self, site, base, private, login=None, source=''):
        self.site, self.base, self.private, self.login, self.source = (
            site,
            base,
            private,
            login,
            source,
        )
        s, b = urllib.parse.urlsplit(site), urllib.parse.urlsplit(base)
        self.site_origin, self.site_path = f'{s.scheme}://{s.netloc}', s.path
        self.base_origin = f'{b.scheme}://{b.netloc}'
        self.https = s.scheme == 'https'

    def address(self, page):
        """Where the browser loads PAGE (a path under the site, or a site URL)."""
        page = urllib.parse.urljoin(self.site, page)
        return (
            self.base + page[len(self.site) :] if page.startswith(self.site) else page
        )

    def public(self, url):
        """URL as the public would see it: the private server's address back as
        the site's (another path on it, such as another archive, as that path
        on the site's host)."""
        if url.startswith(self.base):
            return self.site + url[len(self.base) :]
        if url.startswith(self.base_origin + '/'):
            return self.site_origin + url[len(self.base_origin) :]
        return url

    def kind(self, url):
        """'own' (the archive), 'site' (the site's public address of an archive
        page, answered privately), or 'outside' (other hosts, and the site's
        host outside the archive's path: another site)."""
        if url.startswith(self.base):
            return 'own'
        if self.private and url.startswith(self.site):
            return 'site'
        return 'outside'


def first_line(e):
    return str(e).splitlines()[0] if str(e) else type(e).__name__


def timeout(e):
    return 'Timeout' in type(e).__name__ or 'timeout' in str(e).lower()


async def check_width(browser, target, page_url, width, shots):
    """One page at one width, in a context of its own; a screenshot into the
    folder SHOTS unless it is None. A dict of what was seen."""
    w, h, phone = WIDTHS[width]
    started = time.monotonic()
    context = await browser.new_context(
        viewport={'width': w, 'height': h},
        is_mobile=phone,
        has_touch=phone,
        device_scale_factor=1,
        service_workers='block',
        accept_downloads=False,
        http_credentials={'username': target.login[0], 'password': target.login[1]}
        if target.login
        else None,
    )
    context.set_default_timeout(NAV_TIMEOUT * 1000)
    seen = {
        'width': width,
        'status': None,
        'final_url': None,
        'timed_out': False,
        'seconds': None,
        'console': [],
        'failed': [],
        'outside': [],
        'mixed': [],
        'images': [],
        'screenshot': None,
    }
    blocked = set()

    def outside(url, resource):
        url = target.public(
            url
        )  # another path on the private server: as on the site's host
        entry = {
            'url': url,
            'host': urllib.parse.urlsplit(url).netloc,
            'type': resource,
            'sent': not target.private,
        }
        if entry not in seen['outside']:
            seen['outside'].append(entry)

    async def route(r):
        req = r.request
        url = req.url
        if not url.startswith(('http://', 'https://')):
            return await r.continue_()
        if (
            target.https
            and url.startswith('http://')
            and not url.startswith(target.base_origin + '/')
        ):
            if url not in seen['mixed']:
                seen['mixed'].append(url)
        k = target.kind(url)
        if k == 'own':
            return await r.continue_()
        if k == 'site':  # the site's own address: the private server answers it
            try:
                resp = await r.fetch(url=target.address(url), max_redirects=0)
            except Exception as e:  # noqa: BLE001 (Playwright's own errors)
                seen['failed'].append({'url': url, 'kind': 'own', 'why': first_line(e)})
                return await r.abort()
            return await r.fulfill(response=resp)
        outside(url, req.resource_type)
        if target.private:
            blocked.add(url)
            return await r.abort('blockedbyclient')
        return await r.continue_()

    def console(msg):
        if msg.type != 'error' or msg.text.startswith('Failed to load resource'):
            return  # failed loads are listed from the requests themselves
        loc = msg.location or {}
        where = target.public(loc.get('url') or '')
        seen['console'].append(
            {
                'text': msg.text,
                'where': f'{where}:{loc.get("lineNumber", 0) + 1}' if where else '',
            }
        )

    def pageerror(err):
        seen['console'].append(
            {'text': f'uncaught {err.name}: {err.message}'.strip(), 'where': ''}
        )

    def failed(req):
        if req.url in blocked or not req.url.startswith(('http://', 'https://')):
            return
        k = 'outside' if target.kind(req.url) == 'outside' else 'own'
        seen['failed'].append(
            {'url': target.public(req.url), 'kind': k, 'why': req.failure or 'failed'}
        )

    def response(resp):
        if resp.status >= 400 and resp.request.url not in blocked:
            k = 'outside' if target.kind(resp.url) == 'outside' else 'own'
            entry = {
                'url': target.public(resp.url),
                'kind': k,
                'why': f'HTTP {resp.status}',
            }
            if entry not in seen['failed']:
                seen['failed'].append(entry)

    def left():
        return max(0.1, PAGE_BUDGET - (time.monotonic() - started))

    async def ask(expr):
        # page.evaluate has no timeout: a script that never yields would hang
        # the run. wait_for_function's timeout is kept outside the page.
        handle = await page.wait_for_function(f'() => [{expr}]', timeout=left() * 1000)
        return (await handle.json_value())[0]

    try:
        await context.route('**/*', route)
        page = await context.new_page()
        page.on('console', console)
        page.on('pageerror', pageerror)
        page.on('requestfailed', failed)
        page.on('response', response)
        try:
            resp = await page.goto(
                target.address(page_url),
                wait_until='domcontentloaded',
                timeout=min(NAV_TIMEOUT, left()) * 1000,
            )
            seen['status'] = resp.status if resp else None
            await page.wait_for_load_state('load', timeout=left() * 1000)
        except Exception as e:  # noqa: BLE001
            if not timeout(e):
                seen['failed'].append(
                    {
                        'url': target.public(target.address(page_url)),
                        'kind': 'own',
                        'why': first_line(e),
                    }
                )
                return seen
            seen['timed_out'] = True
        try:
            # Lazy images load only when scrolled to; a check wants all of them.
            await ask(
                "document.querySelectorAll('img[loading=lazy]').forEach(i => i.loading = 'eager')"
            )
            await page.wait_for_timeout(min(SETTLE, left()) * 1000)
            # The archive's own images only: an outside one is listed with the
            # outside requests (and, when sent and it failed, as a warning).
            seen['images'] = [
                target.public(u)
                for u in await ask(
                    '[...document.images].filter(i => i.complete && i.naturalWidth === 0'
                    " && (i.currentSrc || i.getAttribute('src'))).map(i => i.currentSrc || i.src)"
                )
                if target.kind(u) != 'outside'
            ]
            if shots:
                height = await ask(
                    'Math.max(document.documentElement.scrollHeight, document.body ? '
                    'document.body.scrollHeight : 0)'
                )
                shot = os.path.join(
                    shots,
                    f'{page_slug(urllib.parse.urljoin(target.site, page_url), target.site)}'
                    f'.{width}.png',
                )
                await page.screenshot(
                    path=shot,
                    full_page=True,
                    animations='disabled',
                    timeout=left() * 1000,
                    clip={
                        'x': 0,
                        'y': 0,
                        'width': w,
                        'height': max(h, min(height, MAX_HEIGHT)),
                    },
                )
                seen['screenshot'] = os.path.basename(shot)
        except Exception as e:  # noqa: BLE001
            if timeout(e):
                seen['timed_out'] = True
            else:  # the page closed itself, navigated away for good, ...
                seen['failed'].append(
                    {
                        'url': target.public(target.address(page_url)),
                        'kind': 'own',
                        'why': first_line(e),
                    }
                )
        seen['final_url'] = target.public(page.url)
    finally:
        seen['seconds'] = round(time.monotonic() - started, 1)
        await context.close()
    return seen


def findings(seen):
    """(errors, warnings) for one page at one width, as lines of text."""
    errors, warnings = [], []
    for c in seen['console']:
        errors.append(
            f'script: {c["text"]}' + (f' ({c["where"]})' if c['where'] else '')
        )
    for f in seen['failed']:
        (errors if f['kind'] == 'own' else warnings).append(
            f'{"did not load" if f["kind"] == "own" else "outside service did not answer"}: {f["url"]} ({f["why"]})'
        )
    for u in seen['images']:
        errors.append(f'image did not load: {u}')
    if seen['timed_out']:
        warnings.append(
            f'timed out after {seen["seconds"]} s; what was seen so far is listed'
        )
    for u in seen['mixed']:
        warnings.append(f'mixed content (http on an https site): {u}')
    return errors, warnings


def outside_hosts(results):
    """The outside requests of every page, by host: {host: {'review': bool,
    'types': {type: n}, 'pages': n, 'example': url, 'sent': bool}}. A host is
    for review if any of its requests is something other than an embed."""
    hosts = {}
    for pg in results:
        for_page = set()
        for seen in pg['widths']:
            for o in seen['outside']:
                h = hosts.setdefault(
                    o['host'],
                    {
                        'review': False,
                        'types': {},
                        'pages': 0,
                        'example': o['url'],
                        'sent': o['sent'],
                    },
                )
                h['types'][o['type']] = h['types'].get(o['type'], 0) + 1
                h['review'] = h['review'] or o['type'] not in EMBEDS
                for_page.add(o['host'])
        for host in for_page:
            hosts[host]['pages'] += 1
    return hosts


async def check_all(target, pages, full, shots, jobs, progress):
    """Every page in PAGES at desktop width, and those in FULL at every width
    with screenshots; JOBS at a time. A list of {'url', 'widths'} in PAGES' order."""
    from playwright.async_api import async_playwright

    gate = asyncio.Semaphore(jobs)
    done = 0

    async def one(browser, page_url):
        nonlocal done
        widths = list(WIDTHS) if page_url in full else ['desktop']
        seen = []
        for w in widths:
            async with gate:
                seen.append(
                    await check_width(
                        browser,
                        target,
                        page_url,
                        w,
                        shots if page_url in full else None,
                    )
                )
        done += 1
        progress(done, len(pages))
        return {
            'url': target.public(
                urllib.parse.urljoin(target.site, target.address(page_url))
            ),
            'widths': seen,
        }

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            return await asyncio.gather(*(one(browser, pg) for pg in pages))
        finally:
            await browser.close()


def write_reports(target, results, out, name, started):
    data = {
        'schema_version': SCHEMA_VERSION,
        'tool': report.TOOL,
        'site': target.site,
        'source': target.source,
        'private': target.private,
        'checked': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
        'seconds': round(time.monotonic() - started),
        'screenshots': name,
        'pages': results,
    }
    errors = warnings = 0
    body = []
    for pg in results:
        for seen in pg['widths']:
            e, w = findings(seen)
            errors += len(e)
            warnings += len(w)
            if e or w or seen['screenshot']:
                body.append(
                    f'{pg["url"]}  {seen["width"]}  HTTP {seen["status"]}  {seen["seconds"]} s'
                    + (f'  {seen["screenshot"]}' if seen['screenshot'] else '')
                )
                body += [f'  error    {x}' for x in e] + [f'  warning  {x}' for x in w]
    hosts = outside_hosts(results)
    data.update(errors=errors, warnings=warnings, outside=hosts)
    sent = '' if not target.private else ', not sent'
    for review, title in (
        (
            True,
            'Outside requests for review (the page may need them to work or look '
            'right: in the archive, or gone?)',
        ),
        (False, 'Outside embeds (content the visitor came to see; information)'),
    ):
        chosen = sorted(
            (h for h in hosts if hosts[h]['review'] == review),
            key=lambda h: (-hosts[h]['pages'], h),
        )
        if chosen:
            body += ['', title + sent + ':']
            body += [
                f'  {h}  {", ".join(f"{t} {n}" for t, n in sorted(hosts[h]["types"].items()))}  '
                f'on {hosts[h]["pages"]} pages  e.g. {hosts[h]["example"]}'
                for h in chosen
            ]
    timed = sum(s['timed_out'] for pg in results for s in pg['widths'])
    head = [
        f'check of {target.site} ({target.source}), {data["checked"]}',
        f'{len(results)} pages in {data["seconds"]} s: {errors} errors, {warnings} warnings'
        f'{f", {timed} timed out" if timed else ""}; '
        f'{sum(h["review"] for h in hosts.values())} outside hosts for review, '
        f'{sum(not h["review"] for h in hosts.values())} embedded; screenshots in {os.path.join(out, name)}',
    ]
    if not body:
        body = ['', 'Nothing to report.']
    text = '\n'.join(head + ([''] if body[0] else []) + body) + '\n'
    with open(os.path.join(out, name + '.json'), 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    with open(os.path.join(out, name + '.txt'), 'w', encoding='utf-8') as fh:
        fh.write(text)
    return data, text


def run(target, pages, full, out, name, jobs=JOBS, progress=lambda done, total: None):
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)  # screenshots of protected pages are as private as the pages
    shots = os.path.join(out, name)
    if os.path.isdir(shots):
        shutil.rmtree(shots)
    os.mkdir(shots, 0o700)
    started = time.monotonic()
    results = asyncio.run(check_all(target, pages, set(full), shots, jobs, progress))
    return write_reports(target, results, out, name, started)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="What a browser sees on an archive's pages."
    )
    ap.add_argument('archive', help='the archive (the folder holding .archive/)')
    ap.add_argument(
        '--public',
        action='store_true',
        help="load the pages from the site's public address, not a private server",
    )
    ap.add_argument(
        '--page',
        action='append',
        default=[],
        metavar='PATH',
        help='check only this page (a path or address under the site), at every width',
    )
    ap.add_argument(
        '--jobs', type=int, default=JOBS, help=f'pages at a time (default {JOBS})'
    )
    ap.add_argument(
        '--kept',
        metavar='BLOCKFILE',
        help="the block nginx has now for the archive's path",
    )
    ap.add_argument(
        '--out', default=None, help=f'where the reports go (default: {state_dir()})'
    )
    ap.add_argument(
        '--tag', default='', help='added to the report name, e.g. .candidate'
    )
    a = ap.parse_args(argv)
    if a.jobs < 1:
        ap.error('--jobs must be at least 1')
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        print(INSTALL.format(python=sys.executable), file=sys.stderr)
        return 2
    try:
        site = report.owner(a.archive)
    except report.Unusable as e:
        print(f'{a.archive} is not an archive this tool can read: {e}', file=sys.stderr)
        return 2
    pages, full = (a.page, a.page) if a.page else (pages_of(a.archive), [''])
    out, name = a.out or state_dir(), report_name(site, a.tag)
    tty = sys.stderr.isatty()

    def progress(done, total):
        if tty and (done == total or done % 10 == 0):
            print(
                f'\rchecked {done} of {total} pages',
                end='\n' if done == total else '',
                file=sys.stderr,
                flush=True,
            )

    def stop(signum, frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, getattr(signal, 'SIGHUP', None)):
        if sig:
            signal.signal(
                sig, stop
            )  # cleaned up as for Ctrl-C: nginx, the browser, the run folder
    try:
        if a.public:
            data, text = run(
                Target(site, site, False, source='as the public gets it'),
                pages,
                full,
                out,
                name,
                a.jobs,
                progress,
            )
        else:
            kept = (
                open(a.kept, encoding='utf-8', errors='surrogateescape').read()
                if a.kept
                else None
            )
            with serve.serve(a.archive, kept=kept) as s:
                target = Target(
                    site,
                    s.url,
                    True,
                    (s.user, s.password),
                    source=f'{os.path.abspath(a.archive)}, served privately',
                )
                data, text = run(target, pages, full, out, name, a.jobs, progress)
    except serve.Unservable as e:
        print(e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\nstopped; no report written', file=sys.stderr)
        return 130
    print(text, end='')
    return 1 if data['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
