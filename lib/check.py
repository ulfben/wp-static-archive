#!/usr/bin/env python3
"""lib/check.py: what a browser sees on an archive's pages.

  lib/check.py ARCHIVE [--page PATH ...] [--kept BLOCKFILE] [--out DIR] [--tag TAG]
  lib/check.py --public URL [--page PATH ...] [--out DIR] [--tag TAG]

`verify` checks that the content survived; this checks what it can't see.
Each page is loaded at a desktop and a phone width, each width in a fresh
browser context (no profile, nobody's logins, no service workers), and what
the browser met is recorded:

  console    errors and uncaught exceptions
  requests   requests that failed or answered 4xx/5xx; requests to other
             hosts (and to the site's host outside the archive's path);
             mixed content (http:// on a site served over https)
  images     <img> elements that didn't load (lazy ones are made eager)
  screenshot one per width, the whole page up to MAX_HEIGHT pixels

ARCHIVE (content that isn't public yet: a candidate, a built archive) is
served by a private nginx (lib/serve.py), and requests to other hosts are
recorded but not sent, so an old script can't send private pages anywhere.
Requests for the site's own public address (an absolute link, a redirect)
are answered by the private server, so the check never leaves the archive.
--public URL checks pages as the public gets them (a live archive); outside
requests are then sent.

Bounded: every page has a navigation timeout and a time budget, after which
what was seen so far is reported and the page marked as timed out.

Writes only its own reports, in DIR (default
~/.local/state/wp-static-archive/check/, 0700): NAME.json, NAME.txt and the
screenshots in NAME/, where NAME is the site's host and path (example.org_2010)
plus TAG (.candidate). A new run of the same NAME replaces them.

Errors are what is broken in the archive itself: a script error, a page or
local file that doesn't load. Outside requests and outside failures are
information and warnings, for review. Exit 1 if there are errors, 2 if the
check can't run (no Playwright, no nginx, an archive that can't be served).

Needs Playwright (Python) with its Chromium, which nothing else in the tool
does; run this with the Python they are installed for.
"""
import argparse, datetime, json, os, re, shutil, sys, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))     # run with python3 -I too
import report  # noqa: E402
import serve  # noqa: E402

SCHEMA_VERSION = 1
WIDTHS = {                      # name: (viewport width, height, a phone?)
    'desktop': (1366, 900, False),
    'phone': (390, 844, True),
}
NAV_TIMEOUT = 30                # seconds for the page itself to arrive
PAGE_BUDGET = 45                # seconds for everything on one page and width
SETTLE = 1.5                    # seconds after load for late scripts and images
MAX_HEIGHT = 12000              # pixels of a full-page screenshot
INSTALL = ('Playwright is not installed for this Python ({python}). `check` is the one command '
           'that needs it:\n'
           '  python3 -m venv ~/.local/share/wp-static-archive/venv\n'
           '  ~/.local/share/wp-static-archive/venv/bin/pip install playwright\n'
           '  ~/.local/share/wp-static-archive/venv/bin/playwright install chromium\n'
           'and run the check with ~/.local/share/wp-static-archive/venv/bin/python. If Chromium '
           "won't start, it lacks system libraries: sudo ~/.local/share/wp-static-archive/venv/bin/"
           'playwright install-deps chromium')


def state_dir():
    return os.path.join(os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'),
                        'wp-static-archive', 'check')


def report_name(site_url, tag=''):
    """example.org_2010 for https://example.org/2010/ (example.org for a root site)."""
    u = urllib.parse.urlsplit(site_url)
    path = u.path.strip('/').replace('/', '_')
    return re.sub(r'[^\w.@-]', '_', u.netloc + ('_' + path if path else '')) + tag


def page_slug(url, site):
    """A file name for a page (its address below the site's, query included),
    'front' for the site's own."""
    rest = url[len(site):] if url.startswith(site) else urllib.parse.urlsplit(url).path.lstrip('/')
    rest = re.sub(r'[^\w.@=-]+', '_', urllib.parse.unquote(rest)).strip('_')
    return rest[:120] or 'front'


class Target:
    """Where pages are loaded from. site: the public address (https://example.org/2010/).
    base: where the browser gets them (the same, or the private server's).
    private: content that isn't public: outside requests are not sent."""

    def __init__(self, site, base, private, login=None, source=''):
        self.site, self.base, self.private, self.login, self.source = site, base, private, login, source
        s, b = urllib.parse.urlsplit(site), urllib.parse.urlsplit(base)
        self.site_origin, self.site_path = f'{s.scheme}://{s.netloc}', s.path
        self.base_origin = f'{b.scheme}://{b.netloc}'
        self.https = s.scheme == 'https'

    def address(self, page):
        """Where the browser loads PAGE (a path under the site, or a site URL)."""
        page = urllib.parse.urljoin(self.site, page)
        return self.base + page[len(self.site):] if page.startswith(self.site) else page

    def public(self, url):
        """URL as the public would see it: the private server's address back as the site's."""
        return self.site + url[len(self.base):] if url.startswith(self.base) else url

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


def check_width(browser, target, page_url, width, shots):
    """One page at one width, in a context of its own. A dict of what was seen."""
    w, h, phone = WIDTHS[width]
    started = time.monotonic()
    context = browser.new_context(
        viewport={'width': w, 'height': h}, is_mobile=phone, has_touch=phone,
        device_scale_factor=1, service_workers='block', accept_downloads=False,
        http_credentials={'username': target.login[0], 'password': target.login[1]} if target.login else None)
    context.set_default_timeout(NAV_TIMEOUT * 1000)
    seen = {'width': width, 'status': None, 'final_url': None, 'timed_out': False, 'seconds': None,
            'console': [], 'failed': [], 'outside': [], 'mixed': [], 'images': [], 'screenshot': None}
    blocked = set()

    def outside(url, resource):
        host = urllib.parse.urlsplit(url).netloc
        entry = {'url': url, 'host': host, 'type': resource, 'sent': not target.private}
        if entry not in seen['outside']:
            seen['outside'].append(entry)

    def route(r):
        req = r.request
        url = req.url
        if not url.startswith(('http://', 'https://')):
            return r.continue_()
        if target.https and url.startswith('http://') and not url.startswith(target.base_origin + '/'):
            if url not in seen['mixed']:
                seen['mixed'].append(url)
        k = target.kind(url)
        if k == 'own':
            return r.continue_()
        if k == 'site':         # the site's own address: the private server answers it
            try:
                resp = r.fetch(url=target.address(url), max_redirects=0)
            except Exception as e:                      # noqa: BLE001 (Playwright's own errors)
                seen['failed'].append({'url': url, 'kind': 'own', 'why': first_line(e)})
                return r.abort()
            return r.fulfill(response=resp)
        outside(url, req.resource_type)
        if target.private:
            blocked.add(url)
            return r.abort('blockedbyclient')
        return r.continue_()

    context.route('**/*', route)
    page = context.new_page()

    def console(msg):
        if msg.type != 'error' or msg.text.startswith('Failed to load resource'):
            return                  # failed loads are listed from the requests themselves
        loc = msg.location or {}
        where = target.public(loc.get('url') or '')
        seen['console'].append({'text': msg.text, 'where': f"{where}:{loc.get('lineNumber', 0) + 1}" if where else ''})

    def pageerror(err):
        seen['console'].append({'text': f'uncaught {err.name}: {err.message}'.strip(), 'where': ''})

    def failed(req):
        if req.url in blocked or not req.url.startswith(('http://', 'https://')):
            return
        k = 'outside' if target.kind(req.url) == 'outside' else 'own'
        seen['failed'].append({'url': target.public(req.url), 'kind': k, 'why': req.failure or 'failed'})

    def response(resp):
        if resp.status >= 400 and resp.request.url not in blocked:
            k = 'outside' if target.kind(resp.url) == 'outside' else 'own'
            entry = {'url': target.public(resp.url), 'kind': k, 'why': f'HTTP {resp.status}'}
            if entry not in seen['failed']:
                seen['failed'].append(entry)

    page.on('console', console)
    page.on('pageerror', pageerror)
    page.on('requestfailed', failed)
    page.on('response', response)

    def left():
        return max(0.1, PAGE_BUDGET - (time.monotonic() - started))

    try:
        try:
            resp = page.goto(target.address(page_url), wait_until='domcontentloaded',
                             timeout=min(NAV_TIMEOUT, left()) * 1000)
            seen['status'] = resp.status if resp else None
            page.wait_for_load_state('load', timeout=left() * 1000)
        except Exception as e:                          # noqa: BLE001
            if 'Timeout' not in type(e).__name__ and 'timeout' not in str(e).lower():
                seen['failed'].append({'url': page_url, 'kind': 'own', 'why': first_line(e)})
                return seen
            seen['timed_out'] = True
        def ask(expr):
            # page.evaluate has no timeout: a script that never yields would hang
            # the run. wait_for_function's timeout is kept outside the page.
            return page.wait_for_function(f'() => [{expr}]', timeout=left() * 1000).json_value()[0]

        try:
            # Lazy images load only when scrolled to; a check wants all of them.
            ask("document.querySelectorAll('img[loading=lazy]').forEach(i => i.loading = 'eager')")
            page.wait_for_timeout(min(SETTLE, left()) * 1000)
            # The archive's own images only: an outside one is listed with the
            # outside requests (and, when sent and it failed, as a warning).
            seen['images'] = [target.public(u) for u in ask(
                "[...document.images].filter(i => i.complete && i.naturalWidth === 0"
                " && (i.currentSrc || i.getAttribute('src'))).map(i => i.currentSrc || i.src)")
                if target.kind(u) != 'outside']
            height = ask('Math.max(document.documentElement.scrollHeight, document.body ? '
                         'document.body.scrollHeight : 0)')
            shot = os.path.join(shots, f'{page_slug(urllib.parse.urljoin(target.site, page_url), target.site)}'
                                       f'.{width}.png')
            page.screenshot(path=shot, full_page=True, animations='disabled', timeout=left() * 1000,
                            clip={'x': 0, 'y': 0, 'width': w, 'height': max(h, min(height, MAX_HEIGHT))})
            seen['screenshot'] = os.path.basename(shot)
        except Exception as e:                          # noqa: BLE001
            if 'Timeout' in type(e).__name__ or 'timeout' in str(e).lower():
                seen['timed_out'] = True
            else:               # the page closed itself, navigated away for good, ...
                seen['failed'].append({'url': page_url, 'kind': 'own', 'why': first_line(e)})
        seen['final_url'] = target.public(page.url)
    finally:
        seen['seconds'] = round(time.monotonic() - started, 1)
        context.close()
    return seen


def findings(seen):
    """(errors, warnings, notes) for one page at one width, as lines of text."""
    errors, warnings, notes = [], [], []
    for c in seen['console']:
        errors.append(f"script: {c['text']}" + (f" ({c['where']})" if c['where'] else ''))
    for f in seen['failed']:
        (errors if f['kind'] == 'own' else warnings).append(
            f"{'did not load' if f['kind'] == 'own' else 'outside service did not answer'}: {f['url']} ({f['why']})")
    for u in seen['images']:
        errors.append(f'image did not load: {u}')
    if seen['timed_out']:
        warnings.append(f"timed out after {seen['seconds']} s; what was seen so far is listed")
    for u in seen['mixed']:
        warnings.append(f'mixed content (http on an https site): {u}')
    for o in seen['outside']:
        notes.append(f"outside request{'' if o['sent'] else ', not sent'}: {o['url']} ({o['type']})")
    return errors, warnings, notes


def run(target, pages, out, name):
    from playwright.sync_api import sync_playwright
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)        # screenshots of protected pages are as private as the pages
    shots = os.path.join(out, name)
    if os.path.isdir(shots):
        shutil.rmtree(shots)
    os.mkdir(shots, 0o700)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for page_url in pages:
                results.append({'url': target.public(urllib.parse.urljoin(target.site, page_url)),
                                'widths': [check_width(browser, target, page_url, w, shots) for w in WIDTHS]})
        finally:
            browser.close()
    data = {'schema_version': SCHEMA_VERSION, 'tool': report.TOOL, 'site': target.site,
            'source': target.source, 'private': target.private,
            'checked': datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
            'screenshots': name, 'pages': results}
    counts = {'errors': 0, 'warnings': 0}
    lines = []
    for pg in results:
        for seen in pg['widths']:
            e, w, n = findings(seen)
            counts['errors'] += len(e)
            counts['warnings'] += len(w)
            lines.append(f"{pg['url']}  {seen['width']}  HTTP {seen['status']}  {seen['seconds']} s"
                         + ('  TIMED OUT' if seen['timed_out'] else ''))
            lines += [f'  error    {x}' for x in e] + [f'  warning  {x}' for x in w] + [f'  note     {x}' for x in n]
    data.update(counts)
    head = [f"check of {target.site} ({target.source}), {data['checked']}",
            f"{counts['errors']} errors, {counts['warnings']} warnings; screenshots in {shots}", '']
    with open(os.path.join(out, name + '.json'), 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    with open(os.path.join(out, name + '.txt'), 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(head + lines) + '\n')
    return data, '\n'.join(head + lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='What a browser sees on an archive\'s pages.')
    ap.add_argument('archive', nargs='?', help='an archive to serve privately (the folder holding .archive/)')
    ap.add_argument('--public', metavar='URL', help='check the pages as the public gets them, from URL')
    ap.add_argument('--page', action='append', default=[], metavar='PATH',
                    help="a page to check: a path or address under the site (default: its front page)")
    ap.add_argument('--kept', metavar='BLOCKFILE', help="with ARCHIVE: the block nginx has now for its path")
    ap.add_argument('--out', default=None, help=f'where the reports go (default: {state_dir()})')
    ap.add_argument('--tag', default='', help='added to the report name, e.g. .candidate')
    a = ap.parse_args(argv)
    if bool(a.archive) == bool(a.public):
        ap.error('give ARCHIVE or --public URL')
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        print(INSTALL.format(python=sys.executable), file=sys.stderr)
        return 2
    out = a.out or state_dir()
    pages = a.page or ['']
    if a.public:
        site = a.public if a.public.endswith('/') else a.public + '/'
        data, text = run(Target(site, site, False, source='as the public gets it'), pages, out,
                         report_name(site, a.tag))
    else:
        try:
            site = report.owner(a.archive)
        except report.Unusable as e:
            print(f'{a.archive} is not an archive this tool can read: {e}', file=sys.stderr)
            return 2
        kept = open(a.kept, encoding='utf-8', errors='surrogateescape').read() if a.kept else None
        try:
            with serve.serve(a.archive, kept=kept) as s:
                target = Target(site, s.url, True, (s.user, s.password),
                                source=f'{os.path.abspath(a.archive)}, served privately')
                data, text = run(target, pages, out, report_name(site, a.tag))
        except serve.Unservable as e:
            print(e, file=sys.stderr)
            return 2
    print(text)
    return 1 if data['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
