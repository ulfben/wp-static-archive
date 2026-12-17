#!/usr/bin/env python3
"""lib/check.py: what a browser sees on an archive's pages.

  lib/check.py ARCHIVE [--public | --against live|wordpress] [--page PATH ...]
               [--pages N|all] [--jobs N] [--server nginx|apache]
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

--against names a second source for the sample: live, the site's live archive
from the sites list, served by a private nginx of its own; or wordpress, the
WordPress install while it still answers, read-only, loaded as a visitor
loads it (its pages are public, so outside requests are sent: blocking its
fonts and scripts would make it look different for reasons of the check's
own).
Each page is shown next to the same page from the second source, with the
errors on both sides and the elements whose position or size differs
(images, headings, links and paragraphs; 2 px is rounding). The differences
are for a person to judge: the check does not pass or fail on how a page
looks, and the second source's errors never change the exit status.

The archive is served by a private nginx (lib/serve.py): it may be a
candidate or a built archive, content that isn't public yet, so requests to
other hosts are recorded but not sent, and an old script can't send private
pages anywhere. --server apache serves it with a private Apache instead, as
the .htaccess lib/routes.py makes from routes.json will publish it; --kept
is an nginx block and applies only to the default server. Requests for the site's own public address (an absolute link,
a redirect) are answered by the private server, so the check never leaves
the archive. --public loads the same pages from the site's public address
(report.json's url) as visitors get them, outside requests included; it
cannot be combined with --against, which always serves the archive itself.

Bounded: every page has a navigation timeout and a time budget, after which
what was seen so far is reported and the page marked as timed out; JOBS
pages (default 3) are checked at a time.

Writes only its own reports, in DIR (default
~/.local/state/wp-static-archive/check/, 0700): NAME.json, NAME.txt and the
screenshots in NAME/, where NAME is the site's host and path (example.org_2010)
plus TAG (.candidate); with --against, also NAME.pairs.html, an index of the
two sides side by side, and the screenshots are PAGE.WIDTH.candidate.png and
PAGE.WIDTH.live.png (or .wordpress.png). A new run of the same NAME replaces
them.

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
does. Run without it, the check starts again with the Python of
~/.local/share/wp-static-archive/venv when that is there (docs/workflow.md).
"""

import argparse
import asyncio
import datetime
import hashlib
import html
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
import common  # noqa: E402
import report  # noqa: E402
import serve  # noqa: E402
import sites  # noqa: E402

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
AGAINST = ('live', 'wordpress')  # the second source to compare the sample with
LAYOUT_TOLERANCE = 2.0  # pixels; less than this is rounding, not a move
LAYOUT_LIMIT = 12  # layout differences listed per page and width
LAYOUT_PER_KIND = 400  # elements of one kind measured on a page
EMBEDS = (
    'document',
)  # request types that are content the visitor came to see (frames)
INSTALL = (
    'Playwright is not installed for this Python ({python}). `check` is the one command '
    'that needs it:\n'
    '  python3 -m venv ~/.local/share/wp-static-archive/venv\n'
    '  ~/.local/share/wp-static-archive/venv/bin/pip install playwright\n'
    '  ~/.local/share/wp-static-archive/venv/bin/playwright install chromium\n'
    'and run the check again: it uses that Python when it is there. If Chromium '
    "won't start, it lacks system libraries: sudo ~/.local/share/wp-static-archive/venv/bin/"
    'playwright install-deps chromium'
)
VENV = '~/.local/share/wp-static-archive/venv/bin/python'  # where INSTALL puts it
VENV_MARK = 'WP_STATIC_ARCHIVE_VENV'  # set on the restart, so it happens once
BODY = re.compile(r'<body\b[^>]*>', re.IGNORECASE | re.DOTALL)
BODY_CLASS = re.compile(r'\bclass\s*=\s*["\']([^"\']*)', re.IGNORECASE | re.DOTALL)


def run_in_venv():
    """Without Playwright: start this command again with VENV's Python, so
    `wp-static-archive check` works without naming it. Only for this tool's
    own scripts, once, and only if that Python is there and isn't this one.
    Returns if it can't; on success it doesn't return."""
    python = os.path.expanduser(VENV)
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    script = os.path.realpath(sys.argv[0]) if sys.argv and sys.argv[0] else ''
    if (
        os.environ.get(VENV_MARK)
        or script
        not in (os.path.join(root, 'wp-static-archive'), os.path.realpath(__file__))
        or os.path.abspath(sys.executable) == python
        or not os.access(python, os.X_OK)
    ):
        return
    flags = ['-I'] if sys.flags.isolated else []
    os.environ[VENV_MARK] = '1'
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(python, [python, *flags, script, *sys.argv[1:]])
    except OSError:
        del os.environ[VENV_MARK]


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


def install_of(archive):
    """The WordPress install an archive's report names, or report.Unusable."""
    path = os.path.join(archive, '.archive', 'report.json')
    try:
        r = json.loads(common.read_text(path, errors='strict'))
    except (OSError, ValueError) as e:
        raise report.Unusable(f'{path} cannot be read ({e})') from None
    install = r.get('install') if isinstance(r, dict) else None
    if not isinstance(install, str) or not install:
        raise report.Unusable(f'{path} does not name the WordPress install')
    return install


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
    for path in common.walk_pages(archive):
        rel = os.path.relpath(path, archive).replace(os.sep, '/')
        parts = rel.split('/')
        if any(part.startswith('.') for part in parts):
            continue
        folder = '/'.join(parts[:-1])
        prefix = '' if not folder else urllib.parse.quote(folder) + '/'
        name = parts[-1]
        if name == 'index.html':
            out.append(prefix)
        elif name.startswith('index.html@'):
            out.append(prefix + '?' + name[len('index.html@') : -len('.html')])
        else:
            out.append(prefix + urllib.parse.quote(name))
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
        head = common.read_text(page_file(archive, page), errors='replace')[
            : 256 * 1024
        ]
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
            text = common.read_text(path, errors='replace')
        except OSError:
            continue
        for line in text.splitlines():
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
    private: content that isn't public: outside requests are not sent.
    block_outside: record requests to other hosts but never send them (the
    default for a private target: content that isn't public must not reach
    anyone else).
    whole_host: another path on the site's host is still the site (WordPress
    core and uploads, not another install)."""

    def __init__(
        self,
        site,
        base,
        private,
        login=None,
        source='',
        block_outside=None,
        whole_host=False,
    ):
        self.site, self.base, self.private, self.login, self.source = (
            site,
            base,
            private,
            login,
            source,
        )
        self.block_outside = private if block_outside is None else block_outside
        self.whole_host = whole_host
        s, b = urllib.parse.urlsplit(site), urllib.parse.urlsplit(base)
        self.site_origin, self.site_path = f'{s.scheme}://{s.netloc}', s.path
        self.site_host = s.netloc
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
        if self.whole_host and urllib.parse.urlsplit(url).netloc == self.site_host:
            return 'own'
        if self.private and url.startswith(self.site):
            return 'site'
        return 'outside'


def first_line(e):
    return str(e).splitlines()[0] if str(e) else type(e).__name__


def timeout(e):
    return 'Timeout' in type(e).__name__ or 'timeout' in str(e).lower()


async def page_operation(operation, failure):
    """Await OPERATION, a call to the page. When the page fails it, return
    FAILURE(exception): the caller records the failure or supplies the value
    to carry on with. A page that navigates or closes under a call is a
    finding, not a crash."""
    try:
        return await operation()
    except Exception as e:
        return failure(e)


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


def one_failure_per_url(failed):
    """FAILED without the browser's own failure for a URL the server answered
    with an HTTP error: Chromium cancels the request after a 404, and that is
    the same missing file, not a second one."""
    answered = {f['url'] for f in failed if f['why'].startswith('HTTP ')}
    return [
        f for f in failed if f['why'].startswith('HTTP ') or f['url'] not in answered
    ]


LAYOUT_JS = (
    r"""
(() => {
  const kinds = ['img', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'a', 'p'];
  const cap = %d;
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, 100);
  const filename = (u) => {
    try {
      const x = new URL(u, document.baseURI);
      const name = x.pathname.split('/').filter(Boolean).pop() || x.pathname;
      try {
        return decodeURIComponent(name);
      } catch (e) {
        return name;
      }
    } catch (e) {
      return String(u || '').split(/[/?#]/).pop().slice(0, 60);
    }
  };
  const out = [];
  const seen = Object.create(null);
  const per = Object.create(null);
  for (const el of document.body ? document.body.querySelectorAll(kinds.join(',')) : []) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    const kind = el.tagName.toLowerCase();
    let label = '';
    if (kind === 'img') {
      const src = el.getAttribute('src') || el.currentSrc || '';
      label = clean(el.getAttribute('alt') || el.getAttribute('title') || filename(src));
    } else if (kind === 'a') {
      const img = el.querySelector('img');
      label = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || (img && img.alt) || filename(el.getAttribute('href') || ''));
    } else {
      label = clean(el.innerText || el.textContent || '');
    }
    if (!label) label = '(no text)';
    const key = kind + '|' + label;
    seen[key] = (seen[key] || 0) + 1;
    per[kind] = (per[kind] || 0) + 1;
    if (per[kind] > cap) continue;
    out.push({
      kind: kind,
      key: key + '#' + seen[key],
      label: label,
      x: Math.round((r.left + window.scrollX) * 10) / 10,
      y: Math.round((r.top + window.scrollY) * 10) / 10,
      width: Math.round(r.width * 10) / 10,
      height: Math.round(r.height * 10) / 10,
    });
  }
  return out;
})()
"""
    % LAYOUT_PER_KIND
)


def layout_differences(first, second, tolerance=LAYOUT_TOLERANCE, limit=LAYOUT_LIMIT):
    """What differs between two pages' measured elements, for a person to
    judge: [{'kind', 'label', 'x', 'y', 'width', 'height'}] from each. Elements
    are paired by kind, text (or an image's alt text or file name) and their
    occurrence, so a rewritten link or image address does not break the pair;
    a box off by TOLERANCE pixels or less is rounding. A list of differences,
    each with 'change', 'kind', 'label' and either 'from'/'to' or only
    'from'/'to', plus a count not cut by LIMIT. 'compared' is every element of
    either page, and each of those is counted once."""
    other = {item['key']: item for item in second}
    items = []
    counted = {
        'added': 0,
        'removed': 0,
        'moved': 0,
        'resized': 0,
        'moved and resized': 0,
    }
    matched = 0

    def box(item):
        return [item[key] for key in ('x', 'y', 'width', 'height')]

    for item in first:
        match = other.pop(item['key'], None)
        if match is None:
            counted['removed'] += 1
            items.append(
                {
                    'change': 'removed',
                    'kind': item['kind'],
                    'label': item['label'],
                    'from': box(item),
                }
            )
            continue
        matched += 1
        delta = [round(b - a, 1) for a, b in zip(box(item), box(match))]
        moved = abs(delta[0]) > tolerance or abs(delta[1]) > tolerance
        resized = abs(delta[2]) > tolerance or abs(delta[3]) > tolerance
        if not moved and not resized:
            continue
        change = (
            'moved and resized'
            if moved and resized
            else ('moved' if moved else 'resized')
        )
        counted[change] += 1
        items.append(
            {
                'change': change,
                'kind': item['kind'],
                'label': item['label'],
                'from': box(item),
                'to': box(match),
            }
        )
    for item in other.values():
        counted['added'] += 1
        items.append(
            {
                'change': 'added',
                'kind': item['kind'],
                'label': item['label'],
                'to': box(item),
            }
        )
    priority = {'removed': 0, 'added': 1, 'moved': 2, 'resized': 3}
    ordered = [
        item
        for _, item in sorted(
            enumerate(items),
            key=lambda pair: (priority.get(pair[1]['change'], 4), pair[0]),
        )
    ]
    return {
        'compared': matched + counted['removed'] + counted['added'],
        'different': len(items),
        'counted': counted,
        'items': ordered[:limit],
        'more': max(0, len(items) - limit),
    }


BEHAVIOUR_TIMEOUT = 5  # seconds for one interaction, also inside PAGE_BUDGET

# A click that the component handles calls preventDefault on document. A click
# it doesn't handle (a missing script, a link that was never wired up) reaches
# this listener at window, which stops the navigation so the rest of the page's
# checks can run, and records that it would have navigated away.
NAVIGATION_GUARD = """
() => {
  window.__archiveBehaviourNavigated = false;
  if (window.__archiveBehaviourGuard) {
    window.removeEventListener('click', window.__archiveBehaviourGuard);
  }
  window.__archiveBehaviourGuard = (e) => {
    if (e.defaultPrevented) return;
    e.preventDefault();
    window.__archiveBehaviourNavigated = true;
  };
  window.addEventListener('click', window.__archiveBehaviourGuard);
}
"""

LIGHTBOX_LINK = """
() => {
  const photo = (a) => {
    const href = a.getAttribute('href') || '';
    if (!/\\.(jpe?g|png|gif|webp|avif|bmp|svg)([?#].*)?$/i.test(href)) return false;
    return /lightbox/i.test(a.rel) || a.classList.contains('ngg-simplelightbox')
      || !!a.querySelector('img');
  };
  const scripts = [...document.scripts].map((s) => {
    const src = (s.getAttribute('src') || '').split(/[?#]/)[0];
    return src === 'archive-lightbox.js' || src.endsWith('/archive-lightbox.js');
  });
  if (!scripts.some(Boolean)) return null;
  const links = [...document.querySelectorAll('a[href]')].filter(photo);
  if (!links.length) return {href: null};
  const group = (a) => {
    const m = /lightbox\\[([^\\]]+)\\]/i.exec(a.rel);
    if (m) return 'rel:' + m[1];
    if (a.classList.contains('ngg-simplelightbox') && a.rel) return 'ngg:' + a.rel;
    if (/lightbox/i.test(a.rel)) return null;
    return a.closest('.gallery, .wp-block-gallery, .blocks-gallery-grid, '
      + '.ngg-galleryoverview, .tiled-gallery');
  };
  const groups = new Map();
  for (const a of links) {
    const g = group(a);
    if (g) groups.set(g, (groups.get(g) || []).concat(a));
  }
  const grouped = [...groups.values()].find((xs) => xs.length > 1);
  const ordered = grouped
    ? grouped.concat(links.filter((a) => !grouped.includes(a)))
    : links;
  const shown = (el) => {
    let e = el;
    while (e && e !== document.documentElement) {
      const cs = getComputedStyle(e);
      if (cs.visibility === 'hidden' || cs.display === 'none') return false;
      if (Number(cs.opacity) === 0) return false;
      e = e.parentElement;
    }
    return true;
  };
  const hitTest = (el) => {
    if (!el.getClientRects().length) return false;
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const x = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit));
  };
  // The link itself may have no box (a block image inside an inline anchor),
  // so click whatever part of it the mouse would actually reach.
  const target = (a) => {
    for (const el of [a, ...a.querySelectorAll('img, span, svg')]) {
      if (shown(el) && hitTest(el)) return el;
    }
    return null;
  };
  let chosen = null, click = null;
  for (const a of ordered) {
    const t = target(a);
    if (t) { chosen = a; click = t; break; }
  }
  if (!chosen) {  // between two slides of a crossfade: try the hidden ones
    for (const a of ordered) {
      for (const el of [a, ...a.querySelectorAll('img, span, svg')]) {
        if (hitTest(el)) { chosen = a; click = el; break; }
      }
      if (chosen) break;
    }
  }
  if (!chosen) return {href: null, why: 'no photo link could be clicked'};
  document.querySelectorAll('[data-archive-check]')
    .forEach((e) => e.removeAttribute('data-archive-check'));
  click.setAttribute('data-archive-check', 'lightbox');
  return {href: chosen.href};
}
"""

SLIDESHOWS = """
() => {
  const style = document.getElementById('archive-modernize');
  const css = style ? style.textContent : '';
  const out = [];
  for (const el of document.querySelectorAll('[class]')) {
    const cls = [...el.classList].find((c) => /^archive-fade-\\d+$/.test(c));
    if (!cls) continue;
    const n = Number(cls.slice('archive-fade-'.length));
    const children = [...el.children];
    const images = children.flatMap((child) => [...child.querySelectorAll('img')]);
    const animations = el.getAnimations({subtree: true})
      .filter((a) => (a.animationName || '') === cls);
    out.push({
      cls: cls,
      n: n,
      children: children.length,
      keyframes: css.includes('@keyframes ' + cls),
      animations: animations.length,
      running: animations.filter((a) => a.playState === 'running').length,
      paused: animations.filter((a) => a.playState === 'paused').length,
      images: images.length,
      missing: images.filter((i) => !(i.complete && i.naturalWidth > 0))
        .map((i) => i.currentSrc || i.src),
      hovered: el.matches(':hover'),
    });
  }
  return out;
}
"""

VIDEO_LINK = """
() => {
  const script = [...document.scripts].some((s) => {
    const src = (s.getAttribute('src') || '').split(/[?#]/)[0];
    return src === 'archive-video.js' || src.endsWith('/archive-video.js');
  });
  const links = [...document.querySelectorAll('a.archive-video')];
  if (!links.length) return null;
  const shown = (el) => {
    let e = el;
    while (e && e !== document.documentElement) {
      const cs = getComputedStyle(e);
      if (cs.visibility === 'hidden' || cs.display === 'none') return false;
      if (Number(cs.opacity) === 0) return false;
      e = e.parentElement;
    }
    return true;
  };
  const hitTest = (el) => {
    if (!el.getClientRects().length) return false;
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    const x = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit));
  };
  // The link may have no box of its own (a block image inside an inline
  // anchor), and an old theme may wrap it in a stack: click what is reached.
  const target = (a) => {
    for (const el of [a, ...a.querySelectorAll('img, span, svg')]) {
      if (shown(el) && hitTest(el)) return el;
    }
    return null;
  };
  let chosen = null, click = null;
  for (const a of links) {
    const t = target(a);
    if (t) { chosen = a; click = t; break; }
  }
  if (!chosen) {  // between two slides of a crossfade: try the hidden ones
    for (const a of links) {
      for (const el of [a, ...a.querySelectorAll('img, span, svg')]) {
        if (hitTest(el)) { chosen = a; click = el; break; }
      }
      if (chosen) break;
    }
  }
  if (!chosen) {
    return {href: null, why: 'no video link could be clicked', script: script};
  }
  document.querySelectorAll('[data-archive-check]')
    .forEach((e) => e.removeAttribute('data-archive-check'));
  click.setAttribute('data-archive-check', 'video');
  return {href: chosen.href, script: script};
}
"""

# The tool's own <video>: a background (archive-vidbg), a Flash player
# turned native by fixup (controls + preload=none, with no class to name it),
# or one the video dialog makes when a link is clicked.
VIDEO_SELECTOR = (
    'video.archive-vidbg, video.archive-video, video[controls][preload="none"]'
)

VIDEO_METADATA = """
async (video, timeout) => {
  if (!video || !video.isConnected) {
    return {ok: false, why: 'the video element disappeared'};
  }
  const src = () => video.currentSrc || video.src
    || ((video.querySelector('source') || {}).src || '');
  if (video.error) {
    return {ok: false, src: src(), why: 'media error ' + video.error.code};
  }
  if (video.readyState >= 1) return {ok: true, src: src()};
  return await new Promise((resolve) => {
    let done = false;
    const finish = (ok, why) => {
      if (done) return;
      done = true;
      video.removeEventListener('loadedmetadata', loaded);
      video.removeEventListener('error', failed);
      resolve({ok: ok, src: src(), why: why});
    };
    const loaded = () => finish(true, '');
    const failed = () => finish(false, 'media error '
      + (video.error ? video.error.code : 'unknown'));
    video.addEventListener('loadedmetadata', loaded);
    video.addEventListener('error', failed);
    setTimeout(() => finish(false, 'metadata did not load'), timeout);
    try {
      video.preload = 'metadata';
      video.load();
    } catch (e) {
      finish(false, String(e));
    }
  });
}
"""


async def move_mouse_off_fades(page):
    """Keep a hovered crossfade from pausing: a lightbox click may have left
    the mouse over one."""
    size = await page.evaluate('() => [innerWidth, innerHeight]')
    width, height = size
    points = [
        (1, 1),
        (width - 2, 2),
        (1, height - 2),
        (width - 2, height - 2),
        (width // 2, height - 2),
    ]
    for x, y in points:
        await page.mouse.move(x, y)
        hovered = await page.evaluate(
            "() => [...document.querySelectorAll('.archive-fade')]"
            '.some((e) => e.matches(":hover"))'
        )
        if not hovered:
            return


async def behaviour_navigated(page):
    return await page_operation(
        lambda: page.evaluate('() => !!window.__archiveBehaviourNavigated'),
        lambda _e: True,
    )


async def behaviour_lightbox(page, tests, wait_ms):
    async def image_shown(timeout):
        await page.wait_for_function(
            """() => {
              const d = document.querySelector('dialog.alb[open]');
              if (!d) return false;
              const img = d.querySelector('img');
              return img && img.complete && img.naturalWidth > 0;
            }""",
            timeout=timeout,
        )

    # The photo viewer: a photo link opens the dialog, the image loads, next
    # and previous move through its group, and close closes it.
    found = await page_operation(
        lambda: page.evaluate(LIGHTBOX_LINK),
        lambda e: tests.append(
            {'component': 'lightbox', 'ok': False, 'why': first_line(e)}
        ),
    )
    if found is not None:
        if not found['href']:
            tests.append(
                {
                    'component': 'lightbox',
                    'ok': False,
                    'why': found.get('why')
                    or 'archive-lightbox.js is loaded but the page has no photo link',
                }
            )
        else:
            timeout = await wait_ms()
            try:
                await page.evaluate(NAVIGATION_GUARD)
                await page.locator('[data-archive-check="lightbox"]').click(
                    timeout=timeout
                )
                await page.wait_for_selector(
                    'dialog.alb[open]', state='attached', timeout=timeout
                )
                await image_shown(timeout)
                current = await page.evaluate(
                    """() => {
                      const d = document.querySelector('dialog.alb[open]');
                      const i = d && d.querySelector('img');
                      return i ? i.src : '';
                    }"""
                )
                if current != found['href']:
                    raise AssertionError('the dialog shows another image')
                single = await page.evaluate(
                    """() => {
                      const d = document.querySelector('dialog.alb[open]');
                      return !d || d.classList.contains('alb-single');
                    }"""
                )
                if not single:
                    await page.locator('dialog.alb[open] .alb-next').click(
                        timeout=timeout
                    )
                    await page.wait_for_function(
                        """(previous) => {
                          const d = document.querySelector('dialog.alb[open]');
                          const i = d && d.querySelector('img');
                          return i && i.src !== previous && i.complete
                            && i.naturalWidth > 0;
                        }""",
                        arg=current,
                        timeout=timeout,
                    )
                    await page.locator('dialog.alb[open] .alb-prev').click(
                        timeout=timeout
                    )
                    await page.wait_for_function(
                        """(previous) => {
                          const d = document.querySelector('dialog.alb[open]');
                          const i = d && d.querySelector('img');
                          return i && i.src === previous && i.complete;
                        }""",
                        arg=current,
                        timeout=timeout,
                    )
                await page.locator('dialog.alb[open] .alb-close').click(timeout=timeout)
                await page.wait_for_function(
                    "() => !document.querySelector('dialog.alb[open]')",
                    timeout=timeout,
                )
                tests.append({'component': 'lightbox', 'ok': True})
            except Exception as e:
                away = await behaviour_navigated(page)
                why = first_line(e)
                if away:
                    why = 'the click navigated away instead of opening the viewer'
                tests.append({'component': 'lightbox', 'ok': False, 'why': why})


async def behaviour_slideshow(page, target, seen, tests):
    # A CSS crossfade is running before its interval is waited out: its N
    # children each have the archive-fade-N animation, and their images load.
    slides = await page_operation(
        lambda: page.evaluate(SLIDESHOWS),
        lambda e: (
            tests.append({'component': 'slideshow', 'ok': False, 'why': first_line(e)})
            or []
        ),
    )
    if slides:
        await move_mouse_off_fades(page)
        slides = await page_operation(
            lambda: page.evaluate(SLIDESHOWS), lambda _e: slides
        )
        for slide in slides:
            why = ''
            if not slide['keyframes']:
                why = f'{slide["cls"]} has no keyframes in archive-modernize'
            elif slide['children'] != slide['n']:
                why = (
                    f'{slide["cls"]} has {slide["children"]} children, not {slide["n"]}'
                )
            elif slide['animations'] != slide['n'] or slide['running'] != slide['n']:
                why = (
                    f'{slide["cls"]}: {slide["running"]} of {slide["n"]} '
                    'animations are running'
                )
            elif slide['missing']:
                urls = [target.public(u) for u in slide['missing']]
                new = [u for u in urls if u not in seen['images']]
                if new:
                    why = 'slideshow image did not load: ' + ', '.join(new)
            tests.append(
                {
                    'component': 'slideshow',
                    'ok': not why,
                    'why': why or None,
                    'slides': slide['cls'],
                }
            )


async def behaviour_videos(page, target, tests, wait_ms):
    # Native <video> elements the tool added: their metadata loads. Element
    # handles, not an index: asking for the metadata sets `preload`, which
    # would change what the selector matches.
    videos = await page_operation(
        lambda: page.query_selector_all(VIDEO_SELECTOR),
        lambda e: (
            tests.append({'component': 'video', 'ok': False, 'why': first_line(e)})
            or []
        ),
    )
    for video in videos:
        timeout = await wait_ms()
        result = await page_operation(
            lambda: video.evaluate(VIDEO_METADATA, timeout),
            lambda e: {'ok': False, 'why': first_line(e)},
        )
        tests.append(
            {
                'component': 'video',
                'ok': bool(result['ok']),
                'why': result.get('why') or None,
                'url': target.public(result.get('src') or ''),
            }
        )


async def behaviour_video_dialog(page, target, tests, wait_ms):
    # The video link makes a dialog with a <video>; a link that navigates to
    # the file is the usual breakage (the script did not run).
    link = await page_operation(
        lambda: page.evaluate(VIDEO_LINK),
        lambda e: tests.append(
            {'component': 'video dialog', 'ok': False, 'why': first_line(e)}
        ),
    )
    if link is not None:
        if not link['href']:
            tests.append(
                {
                    'component': 'video dialog',
                    'ok': False,
                    'why': link.get('why') or 'no video link could be clicked',
                }
            )
        elif not link['script']:
            tests.append(
                {
                    'component': 'video dialog',
                    'ok': False,
                    'why': 'archive-video link without archive-video.js',
                    'url': target.public(link['href']),
                }
            )
        else:
            timeout = await wait_ms()
            try:
                await page.evaluate(NAVIGATION_GUARD)
                await page.locator('[data-archive-check="video"]').click(
                    timeout=timeout
                )
                await page.wait_for_selector(
                    'dialog.archive-video-dialog[open] video',
                    state='attached',
                    timeout=timeout,
                )
                video = await page.query_selector('dialog.archive-video-dialog video')
                if video is None:
                    raise AssertionError('the dialog has no video')
                result = await video.evaluate(VIDEO_METADATA, timeout)
                tests.append(
                    {
                        'component': 'video dialog',
                        'ok': bool(result['ok']),
                        'why': result.get('why') or None,
                        'url': target.public(result.get('src') or link['href']),
                    }
                )
                await page.keyboard.press('Escape')
                await page.wait_for_function(
                    "() => !document.querySelector('dialog.archive-video-dialog[open]')",
                    timeout=timeout,
                )
            except Exception as e:
                away = await behaviour_navigated(page)
                why = first_line(e)
                if away:
                    why = 'the click navigated away instead of opening the dialog'
                tests.append(
                    {
                        'component': 'video dialog',
                        'ok': False,
                        'why': why,
                        'url': target.public(link['href']),
                    }
                )


async def run_behaviour(page, target, seen, left):
    """The interactions that prove what modernize adds still works: the photo
    viewer, the CSS crossfades and native video. Only where their own markers
    are on the page, after the screenshot and the layout measurement. A
    failure is an error with the component, and is deduplicated against a
    request that already failed."""
    started = time.monotonic()
    tests = []

    async def wait_ms(seconds=BEHAVIOUR_TIMEOUT):
        return int(max(250, min(seconds * 1000, (left() - 0.2) * 1000)))

    if seen.get('timed_out') or left() < 1:
        seen['behaviour'] = {'seconds': 0.0, 'tests': tests}
        return

    await behaviour_lightbox(page, tests, wait_ms)
    await behaviour_slideshow(page, target, seen, tests)
    await behaviour_videos(page, target, tests, wait_ms)
    await behaviour_video_dialog(page, target, tests, wait_ms)

    seen['behaviour'] = {
        'seconds': round(time.monotonic() - started, 1),
        'tests': tests,
    }


async def new_width_context(browser, target, width):
    """A fresh browser context for one page at one width, with the target's
    login when it has one."""
    w, h, phone = WIDTHS[width]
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
    return context


def new_seen(width):
    """The empty record for one page at one width."""
    return {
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
        'layout': [],
        'layout_error': None,
        'behaviour': {'seconds': 0.0, 'tests': []},
    }


def record_outside(target, seen, url, resource):
    url = target.public(
        url
    )  # another path on the private server: as on the site's host
    entry = {
        'url': url,
        'host': urllib.parse.urlsplit(url).netloc,
        'type': resource,
        'sent': not target.block_outside,
    }
    if entry not in seen['outside']:
        seen['outside'].append(entry)


def route_requests(target, seen, blocked):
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
            resp = await page_operation(
                lambda: r.fetch(url=target.address(url), max_redirects=0),
                lambda e: seen['failed'].append(
                    {'url': url, 'kind': 'own', 'why': first_line(e)}
                ),
            )
            if resp is None:
                return await r.abort()
            return await r.fulfill(response=resp)
        record_outside(target, seen, url, req.resource_type)
        if target.block_outside:
            blocked.add(url)
            return await r.abort('blockedbyclient')
        return await r.continue_()

    return route


def read_console(target, seen):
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

    return console


def read_pageerror(seen):
    def pageerror(err):
        seen['console'].append(
            {'text': f'uncaught {err.name}: {err.message}'.strip(), 'where': ''}
        )

    return pageerror


def read_failed(target, seen, blocked, aborted_media):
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

    return failed


def read_response(target, seen, blocked, answered_media):
    def response(resp):
        if resp.request.resource_type == 'media':
            # Any answer, including a 404: that is reported as its own error,
            # so an abort of the same URL afterwards is not a second one.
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

    return response


def page_ask(page, left):
    async def ask(expr):
        # page.evaluate has no timeout: a script that never yields would hang
        # the run. wait_for_function's timeout is kept outside the page.
        handle = await page.wait_for_function(f'() => [{expr}]', timeout=left() * 1000)
        return (await handle.json_value())[0]

    return ask


async def check_width(
    browser,
    target,
    page_url,
    width,
    shots,
    suffix='',
    layout=False,
    behaviour=False,
):
    """One page at one width, in a context of its own; a screenshot into the
    folder SHOTS unless it is None, its name ending in SUFFIX; LAYOUT measures
    the elements a layout comparison needs. A dict of what was seen."""
    w, h, phone = WIDTHS[width]
    started = time.monotonic()
    context = await new_width_context(browser, target, width)
    seen = new_seen(width)
    blocked = set()
    aborted_media, answered_media = [], set()

    def left():
        return max(0.1, PAGE_BUDGET - (time.monotonic() - started))

    try:
        await context.route('**/*', route_requests(target, seen, blocked))
        page = await context.new_page()
        page.on('console', read_console(target, seen))
        page.on('pageerror', read_pageerror(seen))
        page.on('requestfailed', read_failed(target, seen, blocked, aborted_media))
        page.on('response', read_response(target, seen, blocked, answered_media))
        ask = page_ask(page, left)
        try:
            resp = await page.goto(
                target.address(page_url),
                wait_until='domcontentloaded',
                timeout=min(NAV_TIMEOUT, left()) * 1000,
            )
            seen['status'] = resp.status if resp else None
            await page.wait_for_load_state('load', timeout=left() * 1000)
        except Exception as e:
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
            if layout:
                try:
                    seen['layout'] = await ask(LAYOUT_JS)
                except Exception as e:
                    if timeout(e):
                        seen['timed_out'] = True
                    else:  # don't lose the screenshot over a measurement
                        seen['layout_error'] = first_line(e)
            if shots:
                height = await ask(
                    'Math.max(document.documentElement.scrollHeight, document.body ? '
                    'document.body.scrollHeight : 0)'
                )
                shot = os.path.join(
                    shots,
                    f'{page_slug(urllib.parse.urljoin(target.site, page_url), target.site)}'
                    f'.{width}{suffix}.png',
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
            if behaviour:
                await run_behaviour(page, target, seen, left)
        except Exception as e:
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
        seen['failed'] = one_failure_per_url(seen['failed'])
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
    failed_urls = {f['url'] for f in seen['failed']}
    for test in seen.get('behaviour', {}).get('tests', []):
        if test['ok']:
            continue
        if test.get('url') and test['url'] in failed_urls:
            continue  # the request failure is already an error, once
        where = f' ({test["url"]})' if test.get('url') else ''
        errors.append(f'{test["component"]}: {test["why"]}{where}')
    if seen['timed_out']:
        warnings.append(
            f'timed out after {seen["seconds"]} s; what was seen so far is listed'
        )
    if seen.get('layout_error'):
        warnings.append(f'layout was not measured: {seen["layout_error"]}')
    for u in seen['mixed']:
        warnings.append(f'mixed content (http on an https site): {u}')
    return errors, warnings


def behaviour_summary(tests):
    """The interactions tried on one page, for the text report."""
    return ', '.join(
        f'{test["component"]} {"ok" if test["ok"] else "failed"}' for test in tests
    )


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


async def check_all(
    target, pages, full, shots, jobs, progress, suffix='', layout=False, behaviour=False
):
    """Every page in PAGES at desktop width, and those in FULL at every width
    with screenshots and, when LAYOUT, the elements to compare; JOBS at a
    time. Screenshot names end in SUFFIX. A list of {'url', 'widths'} in
    PAGES' order."""
    from playwright.async_api import async_playwright

    gate = asyncio.Semaphore(jobs)
    done = 0

    async def one(browser, page_url):
        nonlocal done
        shown = page_url in full
        widths = list(WIDTHS) if shown else ['desktop']
        seen = []
        for w in widths:
            async with gate:
                seen.append(
                    await check_width(
                        browser,
                        target,
                        page_url,
                        w,
                        shots if shown else None,
                        suffix,
                        layout and shown,
                        behaviour and shown,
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


def against_name(kind):
    """How the second source is called in a report."""
    return 'the live archive' if kind == 'live' else 'WordPress'


def box_text(box):
    """A measured element's box for a person: x,y widthxheight."""
    return f'{box[0]:g},{box[1]:g} {box[2]:g}x{box[3]:g}'


def layout_text(item, second_name):
    """One layout difference as a line for a person."""
    head = f'{item["kind"]} "{item["label"]}"'
    if item['change'] == 'removed':
        return f'{head} only in the archive ({box_text(item["from"])})'
    if item['change'] == 'added':
        return f'{head} only in {second_name} ({box_text(item["to"])})'
    return (
        f'{head} {item["change"]} ({box_text(item["from"])} -> {box_text(item["to"])})'
    )


def layout_summary(diff):
    """What kinds of layout difference DIFF has, as a short phrase."""
    parts = [f'{n} {kind}' for kind, n in diff['counted'].items() if n]
    return ', '.join(parts) if parts else 'no changes'


def pair_issues(where, errors, warnings):
    if not errors and not warnings:
        return ''
    items = ''.join(f'<li>error: {html.escape(x)}</li>' for x in errors)
    items += ''.join(f'<li>warning: {html.escape(x)}</li>' for x in warnings)
    return (
        f'<details><summary>{html.escape(where)}: {len(errors)} errors, '
        f'{len(warnings)} warnings</summary><ul>{items}</ul></details>'
    )


def pair_figure(name, title, filename, status, seconds):
    if filename:
        src = html.escape(f'{name}/{filename}', quote=True)
        picture = f'<a href="{src}"><img src="{src}" alt=""></a>'
    else:
        picture = '<div class="missing">no screenshot</div>'
    when = 'no response' if status is None else f'HTTP {status}'
    return (
        f'<figure>{picture}<figcaption>{html.escape(title)}: {when}, '
        f'{seconds} s</figcaption></figure>'
    )


def pair_section(pair, second, name):
    diff = pair['layout']
    if diff['different']:
        items = ''.join(
            f'<li>{html.escape(layout_text(x, second))}</li>' for x in diff['items']
        )
        if diff['more']:
            items += f'<li>and {diff["more"]} more</li>'
        layout = (
            f'<p>{diff["different"]} of {diff["compared"]} elements differ '
            f'({html.escape(layout_summary(diff))}).</p>'
            f'<ul class="diff">{items}</ul>'
        )
    else:
        layout = (
            f'<p class="none">No layout differences among '
            f'{diff["compared"]} elements.</p>'
        )
    return (
        '<section class="pair">'
        f'<h2>{html.escape(pair["url"])} <small>{html.escape(pair["width"])}</small></h2>'
        '<div class="shots">'
        + pair_figure(
            name, 'archive', pair['screenshot'], pair['status'], pair['seconds']
        )
        + pair_figure(
            name,
            second,
            pair['against_screenshot'],
            pair['against_status'],
            pair['against_seconds'],
        )
        + '</div>'
        + pair_issues('archive', pair['errors'], pair['warnings'])
        + pair_issues(second, pair['against_errors'], pair['against_warnings'])
        + layout
        + '</section>'
    )


def write_pairs(out, name, pairs, kind, site):
    """An index of the screenshot pairs, side by side, with the layout
    differences under each. Returns its file name, or None with no pairs."""
    if not pairs:
        return None
    filename = name + '.pairs.html'
    second = against_name(kind)
    rows = ''.join(pair_section(pair, second, name) for pair in pairs)
    document = f"""<!doctype html>
<html lang="en"><meta charset="utf-8">
<title>Screenshot pairs: {html.escape(site)}</title>
<style>
body {{ font: 14px/1.5 system-ui, sans-serif; margin: 1rem auto; max-width: 90rem;
       padding: 0 1rem; background: #fafafa; color: #222; }}
h1 {{ font-size: 1.25rem; }} h2 {{ font-size: 1rem; margin: 1.5rem 0 .4rem; }}
h2 small {{ color: #666; font-weight: normal; }}
.pair {{ border-top: 1px solid #ddd; }}
.shots {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }}
figure {{ margin: 0; }} img {{ max-width: 100%; border: 1px solid #ccc; background: #fff; }}
figcaption {{ color: #555; font-size: .85rem; margin-top: .25rem; }}
.missing {{ border: 1px dashed #aaa; padding: 2rem; text-align: center; color: #777; }}
.none {{ color: #555; }} .diff {{ margin: .4rem 0; }}
details {{ margin: .4rem 0; }} summary {{ cursor: pointer; }}
@media (max-width: 800px) {{ .shots {{ grid-template-columns: 1fr; }} }}
</style>
<h1>Screenshot pairs: {html.escape(site)} against {html.escape(second)}</h1>
<p>Layout differences are information for a person to judge; the check does
not pass or fail on how a page looks. <a href="{html.escape(name + '.txt')}">Text
report</a> · <a href="{html.escape(name + '.json')}">JSON</a></p>
{rows}
</html>
"""
    common.write_text(os.path.join(out, filename), document, errors='strict')
    return filename


def report_data(target, results, name, started):
    return {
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


def against_pairs(results, against):
    """The report's pairs against the second source, already marked on each
    seen width, and the summary that goes under `against`."""
    pairs = []
    second_results = against['results']
    second_target = against['target']
    kind = against['kind']
    by_url = {pg['url']: pg for pg in second_results}
    second_errors = second_warnings = 0
    elements = elements_different = pairs_different = 0
    for pg in results:
        match = by_url.get(pg['url'])
        if match is None:
            continue
        second_widths = {w['width']: w for w in match['widths']}
        for seen in pg['widths']:
            other = second_widths.get(seen['width'])
            if other is None:
                continue
            if not (
                seen.get('screenshot')
                or seen.get('layout')
                or other.get('screenshot')
                or other.get('layout')
            ):
                continue
            archive_errors, archive_warnings = findings(seen)
            other_errors, other_warnings = findings(other)
            diff = layout_differences(
                seen.get('layout') or [], other.get('layout') or []
            )
            seen['against'] = {
                'status': other['status'],
                'final_url': other['final_url'],
                'timed_out': other['timed_out'],
                'seconds': other['seconds'],
                'screenshot': other['screenshot'],
                'errors': other_errors,
                'warnings': other_warnings,
                'layout': diff,
            }
            pairs.append(
                {
                    'url': pg['url'],
                    'width': seen['width'],
                    'status': seen['status'],
                    'seconds': seen['seconds'],
                    'screenshot': seen['screenshot'],
                    'errors': archive_errors,
                    'warnings': archive_warnings,
                    'against_status': other['status'],
                    'against_seconds': other['seconds'],
                    'against_screenshot': other['screenshot'],
                    'against_errors': other_errors,
                    'against_warnings': other_warnings,
                    'layout': diff,
                }
            )
            second_errors += len(other_errors)
            second_warnings += len(other_warnings)
            elements += diff['compared']
            elements_different += diff['different']
            pairs_different += bool(diff['different'])
    return pairs, {
        'kind': kind,
        'site': second_target.site,
        'source': second_target.source,
        'private': second_target.private,
        'blocked_outside': second_target.block_outside,
        'errors': second_errors,
        'warnings': second_warnings,
        'pairs': len(pairs),
        'pairs_different': pairs_different,
        'elements_compared': elements,
        'elements_different': elements_different,
    }


def page_lines(results):
    """The per-page part of the text report, and its error and warning counts."""
    errors = warnings = 0
    body = []
    for pg in results:
        for seen in pg['widths']:
            e, w = findings(seen)
            errors += len(e)
            warnings += len(w)
            both = [seen['screenshot']] if seen['screenshot'] else []
            if seen.get('against') and seen['against']['screenshot']:
                both.append(seen['against']['screenshot'])
            if e or w or both:
                body.append(
                    f'{pg["url"]}  {seen["width"]}  HTTP {seen["status"]}  {seen["seconds"]} s'
                    + (f'  {" | ".join(both)}' if both else '')
                )
                body += [f'  error    {x}' for x in e] + [f'  warning  {x}' for x in w]
                tests = seen.get('behaviour', {}).get('tests') or []
                if tests:
                    body.append(
                        f'  behaviour  {behaviour_summary(tests)}  '
                        f'{seen["behaviour"]["seconds"]} s'
                    )
    return body, errors, warnings


def layout_lines(against, pairs, summary, out):
    second = against_name(against['kind'])
    body = [
        '',
        f'Layout against {second} (for a person to judge; not a pass or fail):',
    ]
    if summary.get('pairs_file'):
        body.append(f'  screenshot pairs: {os.path.join(out, summary["pairs_file"])}')
    if pairs:
        body.append(
            f'  {summary["pairs_different"]} of {len(pairs)} pairs have layout differences; '
            f'{summary["elements_compared"]} elements compared, '
            f'{summary["elements_different"]} differences'
        )
    else:
        body.append('  no page was loaded at both widths to compare')
    for pair in pairs:
        if not (
            pair['layout']['different']
            or pair['against_errors']
            or pair['against_warnings']
        ):
            continue
        body.append(
            f'  {pair["url"]}  {pair["width"]}  '
            f'{pair["screenshot"] or "no screenshot"} | '
            f'{pair["against_screenshot"] or "no screenshot"}'
        )
        diff = pair['layout']
        if diff['different']:
            body.append(
                f'    layout  {diff["different"]} of {diff["compared"]} elements '
                f'differ ({layout_summary(diff)})'
            )
            body += [f'    layout  {layout_text(x, second)}' for x in diff['items']]
            if diff['more']:
                body.append(f'    layout  and {diff["more"]} more')
        body += [f'    {against["kind"]} error  {x}' for x in pair['against_errors']]
        body += [
            f'    {against["kind"]} warning  {x}' for x in pair['against_warnings']
        ]
    if (
        pairs
        and not summary['pairs_different']
        and not summary['errors']
        and not summary['warnings']
    ):
        body.append(f'  no layout differences in {len(pairs)} pairs')
    return body


def outside_lines(target, results):
    hosts = outside_hosts(results)
    sent = '' if not target.block_outside else ', not sent'
    body = []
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
    return body, hosts


def report_head(target, results, data, errors, warnings, hosts, out, name):
    timed = sum(s['timed_out'] for pg in results for s in pg['widths'])
    return [
        f'check of {target.site} ({target.source}), {data["checked"]}',
        f'{len(results)} pages in {data["seconds"]} s: {errors} errors, {warnings} warnings'
        f'{f", {timed} timed out" if timed else ""}; '
        f'{sum(h["review"] for h in hosts.values())} outside hosts for review, '
        f'{sum(not h["review"] for h in hosts.values())} embedded; screenshots in {os.path.join(out, name)}',
    ]


def write_reports(target, results, out, name, started, chosen=None, against=None):
    data = report_data(target, results, name, started)
    if chosen is not None:
        data['sample'] = [
            {
                'url': target.public(urllib.parse.urljoin(target.site, item['page'])),
                'page': item['page'],
                'reasons': item['reasons'],
            }
            for item in chosen
        ]
    pairs = []
    if against is not None:
        pairs, summary = against_pairs(results, against)
        pairs_file = write_pairs(out, name, pairs, against['kind'], target.site)
        if pairs_file:
            summary['pairs_file'] = pairs_file
        data['against'] = summary
    for pg in results:
        for seen in pg['widths']:
            seen.pop('layout', None)
    if against is not None:
        for pg in against['results']:
            for seen in pg['widths']:
                seen.pop('layout', None)
    body = []
    if chosen:
        body += ['', 'Sample for screenshots (desktop and phone):']
        body += [
            f'  {item["url"]}  {", ".join(item["reasons"])}' for item in data['sample']
        ]
    page_body, errors, warnings = page_lines(results)
    body += page_body
    if against is not None:
        body += layout_lines(against, pairs, data['against'], out)
    outside, hosts = outside_lines(target, results)
    body += outside
    data.update(errors=errors, warnings=warnings, outside=hosts)
    head = report_head(target, results, data, errors, warnings, hosts, out, name)
    if not body:
        body = ['', 'Nothing to report.']
    text = '\n'.join(head + ([''] if body[0] else []) + body) + '\n'
    common.write_text(
        os.path.join(out, name + '.json'),
        json.dumps(data, indent=2, ensure_ascii=False) + '\n',
        errors='strict',
    )
    common.write_text(os.path.join(out, name + '.txt'), text, errors='strict')
    return data, text


def run_sources(target, pages, full, shots, jobs, count, against):
    """Check TARGET's pages and, when AGAINST is given, the sample from the
    second source. Returns the first results and the second source's report
    dict, or None."""
    results = asyncio.run(
        check_all(
            target,
            pages,
            set(full),
            shots,
            jobs,
            count,
            '.candidate' if against else '',
            against is not None,
            True,
        )
    )
    if against is None:
        return results, None
    kind, second_target = against
    paired = [p for p in pages if p in set(full)]
    second = {
        'kind': kind,
        'target': second_target,
        'results': asyncio.run(
            check_all(
                second_target,
                paired,
                set(full),
                shots,
                jobs,
                count,
                f'.{kind}',
                True,
                False,
            )
        ),
    }
    return results, second


def run(
    target,
    pages,
    full,
    out,
    name,
    jobs=JOBS,
    progress=lambda done, total: None,
    chosen=None,
    against=None,
):
    """Check TARGET's pages; with AGAINST=(kind, target) also the same pages
    from the second source, into the same screenshots folder (the target's
    under .candidate, the second source's under its kind) and compared pair by
    pair. AGAINST's findings are information, not part of the exit status."""
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)  # screenshots of protected pages are as private as the pages
    shots = os.path.join(out, name)
    if os.path.isdir(shots):
        shutil.rmtree(shots)
    os.mkdir(shots, 0o700)
    started = time.monotonic()
    # Only the sample is compared, so only the sample is loaded from the
    # second source (and nothing more is asked of a WordPress that answers).
    total = len(pages) + (len([p for p in pages if p in set(full)]) if against else 0)
    done = 0

    def count(_done, _total):
        nonlocal done
        done += 1
        progress(done, total)

    results, second = run_sources(target, pages, full, shots, jobs, count, against)
    return write_reports(target, results, out, name, started, chosen, second)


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


def select_pages(archive, site, size, page):
    """The pages to check, the sample loaded from the second source, and the
    sample's reasons; PAGE (when given) is checked whole."""
    if page:
        return list(page), list(page), None
    pages = pages_of(archive)
    chosen = sample(archive, site, size, pages)
    return pages, [item['page'] for item in chosen], chosen


def live_listing(site, archive):
    """The site's listed live archive to compare with, or None with the
    reason printed."""
    try:
        listed = sites.find(sites.load(), site)
    except sites.Unknown as e:
        print(
            f'--against live needs the site in the list: {e}',
            file=sys.stderr,
        )
        return None
    if not listed.archive or not os.path.isdir(listed.archive):
        print(
            '--against live: there is no archive to compare with at '
            + (listed.archive or '(none)'),
            file=sys.stderr,
        )
        return None
    if os.path.realpath(listed.archive) == os.path.realpath(archive):
        print(
            '--against live: this is the live archive itself; '
            'check the candidate next to it',
            file=sys.stderr,
        )
        return None
    return listed


def wordpress_install(site, archive):
    """The WordPress install to compare with, or None with the reason
    printed."""
    try:
        install = install_of(archive)
    except report.Unusable as e:
        print(f'--against wordpress: {e}', file=sys.stderr)
        return None
    if not os.path.isdir(install):
        print(
            '--against wordpress: there is no WordPress install to compare '
            f'with at {install}',
            file=sys.stderr,
        )
        return None
    try:
        served = sites.find(sites.load(), site)
    except sites.Unknown:
        served = None
    if served is not None and served.status == 'live':
        print(
            f'--against wordpress: {site} is served by its archive now, so '
            'WordPress no longer answers it there; use --against live',
            file=sys.stderr,
        )
        return None
    return install


def page_progress(tty):
    """Progress on stderr: every tenth page, and the last one."""

    def progress(done, total):
        if tty and (done == total or done % 10 == 0):
            print(
                f'\rchecked {done} of {total} pages',
                end='\n' if done == total else '',
                file=sys.stderr,
                flush=True,
            )

    return progress


def check_archive(
    archive,
    *,
    public=False,
    against=None,
    pages=DEFAULT_PAGES,
    jobs=JOBS,
    kept=None,
    out=None,
    tag='',
    page=(),
    server='nginx',
):
    """Check ARCHIVE; see main() for the options. lib/cli.py calls this with
    the site's kept nginx block, so both sides are served as a deploy would
    serve them. SERVER is the private server to use: nginx (the default,
    with KEPT) or apache (from routes.json; KEPT is an nginx block and is
    not used). Returns 0 clean, 1 errors, 2 if it can't run."""
    if public and against:
        print(
            '--against serves the archive privately to compare the two; '
            'it cannot be used with --public',
            file=sys.stderr,
        )
        return 2
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        run_in_venv()
        print(INSTALL.format(python=sys.executable), file=sys.stderr)
        return 2
    try:
        site = report.owner(archive)
    except report.Unusable as e:
        print(f'{archive} is not an archive this tool can read: {e}', file=sys.stderr)
        return 2
    pages, full, chosen = select_pages(archive, site, pages, page)
    out, name = out or state_dir(), report_name(site, tag)
    listed = install = None
    if against == 'live':
        listed = live_listing(site, archive)
        if listed is None:
            return 2
    elif against == 'wordpress':
        install = wordpress_install(site, archive)
        if install is None:
            return 2
    progress = page_progress(sys.stderr.isatty())

    def stop(signum, frame):
        raise KeyboardInterrupt

    for sig in (signal.SIGTERM, getattr(signal, 'SIGHUP', None)):
        if sig:
            signal.signal(
                sig, stop
            )  # cleaned up as for Ctrl-C: nginx, the browser, the run folder
    try:
        if public:
            data, text = run(
                Target(site, site, False, source='as the public gets it'),
                pages,
                full,
                out,
                name,
                jobs,
                progress,
                chosen,
            )
        else:
            serve_archive = serve.serve_apache if server == 'apache' else serve.serve
            serve_args = {} if server == 'apache' else {'kept': kept}
            with serve_archive(archive, **serve_args) as s:
                target = Target(
                    site,
                    s.url,
                    True,
                    (s.user, s.password),
                    source=f'{os.path.abspath(archive)}, served privately by {server}',
                )
                if against == 'live':
                    with serve_archive(listed.archive, **serve_args) as live:
                        second = Target(
                            listed.url,
                            live.url,
                            True,
                            (live.user, live.password),
                            source=f'{os.path.abspath(listed.archive)}, served privately',
                        )
                        data, text = run(
                            target,
                            pages,
                            full,
                            out,
                            name,
                            jobs,
                            progress,
                            chosen,
                            ('live', second),
                        )
                else:
                    second = None
                    if against == 'wordpress':
                        second = Target(
                            site,
                            site,
                            False,
                            source=f'{os.path.abspath(install)}, WordPress',
                            whole_host=True,
                        )
                    data, text = run(
                        target,
                        pages,
                        full,
                        out,
                        name,
                        jobs,
                        progress,
                        chosen,
                        ('wordpress', second) if second is not None else None,
                    )
    except serve.Unservable as e:
        print(e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('\nstopped; no report written', file=sys.stderr)
        return 130
    print(text, end='')
    return 1 if data['errors'] else 0


def parser():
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
        '--against',
        choices=AGAINST,
        help=(
            'compare the sample with the same pages from the live archive (live) '
            'or from WordPress (wordpress); the archive is always served privately'
        ),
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
        '--server',
        choices=('nginx', 'apache'),
        default='nginx',
        help='the private server to check through (default nginx)',
    )
    ap.add_argument(
        '--out', default=None, help=f'where the reports go (default: {state_dir()})'
    )
    ap.add_argument(
        '--tag', default='', help='added to the report name, e.g. .candidate'
    )
    return ap


def main(argv=None):
    ap = parser()
    a = ap.parse_args(argv)
    if a.jobs < 1:
        ap.error('--jobs must be at least 1')
    if a.public and a.against:
        ap.error(
            '--against serves the archive privately to compare the two; '
            'it cannot be used with --public'
        )
    if a.kept and a.server == 'apache':
        ap.error('--kept is an nginx block; Apache is served from .archive/routes.json')
    kept = common.read_text(a.kept, errors='surrogateescape') if a.kept else None
    try:
        return check_archive(
            a.archive,
            public=a.public,
            against=a.against,
            pages=a.pages,
            jobs=a.jobs,
            kept=kept,
            out=a.out,
            tag=a.tag,
            page=a.page,
            server=a.server,
        )
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
