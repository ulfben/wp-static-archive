#!/usr/bin/env python3
"""lib/check.py: what a browser sees on an archive's pages.

  lib/check.py ARCHIVE [--public] [--page PATH ...] [--pages N|all] [--jobs N]
               [--kept BLOCKFILE] [--out DIR] [--tag TAG]

`verify` checks that the content survived; this checks what it can't see.
Every page of the archive (every .html file outside .archive/) is loaded at
desktop width, in a fresh browser context (no profile, nobody's logins, no
service workers), and what the browser met is recorded:

  console    errors and uncaught exceptions
  requests   requests that failed or answered 4xx/5xx; requests to other
             hosts (and to the site's host outside the archive's path);
             mixed content (http:// on a site served over https)
  images     <img> elements that didn't load (lazy ones are made eager)

A sample is also loaded at a phone width, with a screenshot at both (the
whole page, up to MAX_HEIGHT pixels): the front page, one page of each
template the archive has, the pages its build reports name (fixes.txt,
modernize.txt, protected.txt), and the rest by a stable hash of the URL.
--pages N|all sets the sample's size (default 12; all, every page); the
cheap checks still cover every page. --page PATH (a path or address under
the site) checks only the pages given, each at both widths with screenshots.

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

import argparse
import asyncio
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import time
import urllib.parse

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
DEFAULT_PAGES = 12  # pages in the sample at both widths, screenshots
REPORT_PAGES = ('fixes', 'modernize', 'protected')  # .archive/<name>.txt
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
BODY = re.compile(r'<body\b[^>]*>', re.IGNORECASE | re.DOTALL)
BODY_CLASS = re.compile(r'\bclass\s*=\s*["\']([^"\']*)', re.IGNORECASE | re.DOTALL)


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


def page_file(archive, page):
    """The file a page address from pages_of() names in ARCHIVE."""
    path, sep, query = page.partition('?')
    local = os.path.join(archive, urllib.parse.unquote(path))
    if sep:
        return os.path.join(local, 'index.html@' + query + '.html')
    return os.path.join(local, 'index.html') if path.endswith('/') else local


def address_template(page):
    """The template a page address suggests when its body has no classes:
    WordPress's permalink shapes for a post, a date archive, a category, a
    tag, or an ordinary page. Anything else is a page."""
    if page.startswith('?'):
        return 'page'  # a plain permalink: its body would have said which
    path = urllib.parse.unquote(page.partition('?')[0]).strip('/')
    if not path:
        return 'front'
    parts = path.split('/')
    if parts[0] == 'category':
        return 'category'
    if parts[0] == 'tag':
        return 'tag'
    if parts[0] in ('author', 'archives'):
        return 'archive'
    if re.fullmatch(r'\d{4}/\d{2}/\d{2}/[^/]+', path):
        return 'post'
    if re.fullmatch(r'\d{4}(/\d{2}){0,2}', path):
        return 'archive'
    if len(parts) >= 2 and parts[-2] == 'page' and parts[-1].isdigit():
        return 'archive'  # a listing's next page
    return 'page'


def page_template(archive, page):
    """The template PAGE uses: front, post, page, category, tag, archive, a
    custom post type (custom:NAME) or a page template (page-template:NAME).
    WordPress prints them as classes on <body>; where a theme prints none,
    the address says what it can."""
    if not page:
        return 'front'
    try:
        with open(page_file(archive, page), encoding='utf-8', errors='replace') as fh:
            head = fh.read(256 * 1024)
    except OSError:
        head = ''
    body = BODY.search(head)
    found = BODY_CLASS.search(body.group(0)) if body else None
    classes = set(found.group(1).split()) if found else set()
    if not classes:
        return address_template(page)
    if 'single-post' in classes:
        return 'post'
    for name in sorted(classes):
        if name.startswith('single-') and not name.startswith('single-format-'):
            return 'custom:' + name[len('single-') :]
    if 'category' in classes:
        return 'category'
    if 'tag' in classes:
        return 'tag'
    for name in sorted(classes):
        if name.startswith('page-template-') and name != 'page-template-default':
            return 'page-template:' + name[len('page-template-') :]
    if 'page' in classes or 'page-template-default' in classes:
        return 'page'
    if 'home' in classes or 'front-page' in classes:
        return 'front'
    if 'error404' in classes:
        return '404'
    if 'search' in classes:
        return 'search'
    if 'archive' in classes:
        return 'archive'
    if 'blog' in classes:
        return 'archive'
    for name in sorted(classes):
        if name.startswith('tax-'):
            return 'taxonomy:' + name[len('tax-') :]
    if 'paged' in classes:
        return 'archive'
    return None


def page_address(token, site):
    """A page address from a build report's file or URL, or None when it
    names something outside the site. index.html becomes its folder, a moved
    file its real address, and a plain permalink its query."""
    token = token.strip()
    if not token:
        return None
    split = urllib.parse.urlsplit(token)
    base = urllib.parse.urlsplit(site)
    if split.scheme or split.netloc:
        if split.netloc and split.netloc != base.netloc:
            return None
        prefix = base.path.rstrip('/') + '/'
        if prefix != '/' and not split.path.startswith(prefix):
            return None
        path = split.path[len(prefix) :] if prefix != '/' else split.path.lstrip('/')
        query = split.query
    else:
        path, _, query = token.partition('?')
        path = path.lstrip('./')
        if path.startswith('/'):
            prefix = base.path.rstrip('/') + '/'
            if prefix != '/' and path.startswith(prefix):
                path = path[len(prefix) :]
            else:
                path = path.lstrip('/')
    path = urllib.parse.unquote(path)
    if path.endswith('index.html'):
        page = path[: -len('index.html')]
    elif '.html@' in path:
        folder, _, rest = path.partition('.html@')
        folder = (
            folder[: -len('index.html')] if folder.endswith('index.html') else folder
        )
        name = rest[: -len('.html')] if rest.endswith('.html') else rest
        page = folder + '?' + name
        query = ''
    elif path.endswith('/') or not path:
        page = path
    elif path.endswith('.html'):
        page = path
    else:
        page = path + '/'
    path, _, extra = page.partition('?')
    page = urllib.parse.quote(path, safe='/')
    if extra:
        page += '?' + extra
    if query:
        page += ('&' if '?' in page else '?') + query
    return page


def report_pages(archive, site):
    """[(page, report)] from .archive/fixes.txt, modernize.txt and
    protected.txt, in the reports' order. A fix may name both the page it
    changed and the page a link moved to; both are candidates. Only pages
    that are in the archive are returned."""
    pages = set(pages_of(archive))
    out = []
    for report_name in REPORT_PAGES:
        path = os.path.join(archive, '.archive', report_name + '.txt')
        try:
            fh = open(path, encoding='utf-8', errors='replace')
        except OSError:
            continue
        with fh:
            for line in fh:
                fields = line.split() if report_name == 'protected' else []
                if fields:
                    tokens = [fields[0]]
                else:
                    left = line.partition(':')[0]
                    tokens = left.split(' -> ') if ' -> ' in left else [left]
                for token in tokens:
                    token = token.split(' (', 1)[0].strip()
                    page = page_address(token, site)
                    if page in pages:
                        out.append((page, report_name))
    return out


def sample(archive, site, limit=DEFAULT_PAGES, pages=None):
    """The stable sample for screenshots: [{'page', 'reasons'}], front first,
    then one page of each template, the pages the build reports name, and
    the rest by SHA-256 of the URL (never Python's hash()). LIMIT None takes
    every page; pages_of(archive) can be passed in when already read."""
    pages = pages_of(archive) if pages is None else pages
    reasons = {page: [] for page in pages}
    order = []
    seen = set()

    def add(page, reason):
        if page not in reasons:
            return
        if reason not in reasons[page]:
            reasons[page].append(reason)
        if page not in seen:
            seen.add(page)
            order.append(page)

    if pages:
        add(pages[0], 'front')
    templates = set()
    for page in pages:
        template = page_template(archive, page)
        if template and template not in templates:
            templates.add(template)
            if page != pages[0]:
                add(page, 'template:' + template)
    for page, report_name in report_pages(archive, site):
        add(page, 'report:' + report_name)
    ranked = sorted(
        pages,
        key=lambda page: (
            hashlib.sha256(urllib.parse.urljoin(site, page).encode()).hexdigest(),
            page,
        ),
    )
    for page in ranked:
        if page not in seen:
            add(page, 'hash')
    if limit is not None:
        order = order[:limit]
    return [{'page': page, 'reasons': reasons[page]} for page in order]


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


def media_abort(request):
    """True for an aborted media request. Chromium aborts a range request and
    retries it when it starts or seeks a video, so such an abort is held until
    the page is done (media_failures)."""
    return (
        getattr(request, 'resource_type', None) == 'media'
        and getattr(request, 'failure', None) == 'net::ERR_ABORTED'
    )


def media_failures(aborted, answered):
    """The aborted media URLs that are failures: those the server never
    answered with a success. A file it served is not broken because the
    browser dropped one of its requests."""
    return [u for u in dict.fromkeys(aborted) if u not in answered]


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
    aborted_media, answered_media = [], set()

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
        if media_abort(req):
            aborted_media.append(req.url)
            return
        k = 'outside' if target.kind(req.url) == 'outside' else 'own'
        seen['failed'].append(
            {'url': target.public(req.url), 'kind': k, 'why': req.failure or 'failed'}
        )

    def response(resp):
        if resp.request.resource_type == 'media' and resp.status < 400:
            answered_media.add(resp.request.url)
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
        for url in media_failures(aborted_media, answered_media):
            k = 'outside' if target.kind(url) == 'outside' else 'own'
            seen['failed'].append(
                {'url': target.public(url), 'kind': k, 'why': 'net::ERR_ABORTED'}
            )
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


def write_reports(target, results, out, name, started, chosen=None):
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
    if chosen is not None:
        data['sample'] = [
            {
                'url': target.public(urllib.parse.urljoin(target.site, item['page'])),
                'page': item['page'],
                'reasons': item['reasons'],
            }
            for item in chosen
        ]
    errors = warnings = 0
    body = []
    if chosen:
        body += ['', 'Sample for screenshots (desktop and phone):']
        body += [
            f'  {item["url"]}  {", ".join(item["reasons"])}' for item in data['sample']
        ]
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
        listed = sorted(
            (h for h in hosts if hosts[h]['review'] == review),
            key=lambda h: (-hosts[h]['pages'], h),
        )
        if listed:
            body += ['', title + sent + ':']
            body += [
                f'  {h}  {", ".join(f"{t} {n}" for t, n in sorted(hosts[h]["types"].items()))}  '
                f'on {hosts[h]["pages"]} pages  e.g. {hosts[h]["example"]}'
                for h in listed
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


def run(
    target,
    pages,
    full,
    out,
    name,
    jobs=JOBS,
    progress=lambda done, total: None,
    chosen=None,
):
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)  # screenshots of protected pages are as private as the pages
    shots = os.path.join(out, name)
    if os.path.isdir(shots):
        shutil.rmtree(shots)
    os.mkdir(shots, 0o700)
    started = time.monotonic()
    results = asyncio.run(check_all(target, pages, set(full), shots, jobs, progress))
    return write_reports(target, results, out, name, started, chosen)


def sample_size(value):
    """--pages: a positive whole number, or 'all' (None)."""
    if value == 'all':
        return None
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a whole number or 'all'") from None
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return number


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
        '--pages',
        type=sample_size,
        default=DEFAULT_PAGES,
        metavar='N|all',
        help=(
            'pages to see at both widths with screenshots (default '
            f'{DEFAULT_PAGES}); all checks every page'
        ),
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
    if a.page:
        pages, full, chosen = a.page, a.page, None
    else:
        pages = pages_of(a.archive)
        chosen = sample(a.archive, site, a.pages, pages)
        full = [item['page'] for item in chosen]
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
                chosen,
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
                data, text = run(
                    target, pages, full, out, name, a.jobs, progress, chosen
                )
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
