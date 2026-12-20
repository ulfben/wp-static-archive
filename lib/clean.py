#!/usr/bin/env python3
"""lib/clean.py: the rewrites and HTML clean-up build.sh used to do in Perl.

Called by wp-static-archive after the mirror, in the order the old edits ran:
soft-404 image links (3c2), asset names (3d), head links and scripts (3e),
search forms (3e1), links into the site's own feeds, API and login (3e2). Later
canonical links get the page's public address back (3e6), the generator meta
is replaced by the archive note (3f), and a password-protected page's form by
a note (3b2).

The patterns are the Perl ones, with Perl's meaning kept: the scripts ran
without /u, so case folding, \\b and \\s are ASCII, and the dot-all rules use
re.S. One difference in the text: quote characters are written as ["'] here
instead of Perl's \\x27, and the site's host and path are escaped with
re.escape instead of quotemeta (the same set for these strings).

The reports and the archive's settings are passed in, never read from the
environment; the CLI's last line is KEY=VALUE for the calling script.
"""

import argparse
import html
import os
import posixpath
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

# Perl ran these without /u: ignore case and read \b, \s as ASCII only.
ASCII = re.ASCII | re.IGNORECASE
SLURP = re.S | ASCII

# 3c2. A missing image the live site answered with an HTML page was saved as
# photo.jpg.html; the link must point at the real (missing) file name again.
IMAGE_LINK = re.compile(
    r'\.(jpe?g|png|gif|bmp|webp|svg|ico|mp4|mov|flv|swf|pdf|zip)\.html([#"\'])',
    ASCII,
)

# 3d. Asset names like style.css@ver=6.9.12 -> style.css: the file itself, and
# the reference in HTML and CSS.
ASSET_FILE = re.compile(
    r'\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|otf|map)@',
    ASCII,
)
ASSET_REF = re.compile(
    r'\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|otf|map)'
    r'@[^"\'\s)>]*',
    ASCII,
)

# 3e. <link> and <script> elements for WordPress's own services.
EDIT_URI = re.compile(
    r'<link\b[^>]*\brel=["\'](?:EditURI|https://api\.w\.org/|shortlink|pingback|wlwmanifest)["\'][^>]*>\s*',
    ASCII,
)
ALTERNATE_FEED = re.compile(
    r'<link\b[^>]*\brel=["\']alternate["\'][^>]*\btype=["\']'
    r'(?:application|text)/(?:rss\+xml|atom\+xml|json|json\+oembed|xml\+oembed)["\'][^>]*>\s*',
    ASCII,
)
EMOJI_SCRIPT = re.compile(
    r'<script\b(?:(?!</script>).)*?emoji(?:(?!</script>).)*</script>\s*', SLURP
)
# Media-library templates (<script type="text/html" id="tmpl-...">).
TMPL_SCRIPT = re.compile(
    r'<script\b(?=[^>]*\bid=["\']tmpl-)[^>]*>.*?</script>\s*', SLURP
)
# A hidden iframe of one of the site's own posts (/<post>/embed/).
EMBED_IFRAME = re.compile(
    r'<iframe\b(?=[^>]*\bclass=["\'][^"\']*\bwp-embedded-content\b)[^>]*>\s*</iframe>\s*',
    SLURP,
)

# 3e1. Search needs WordPress; a static copy just reloads the page.
SEARCH_FORM = re.compile(
    r'<form\b(?:(?!</form>).)*?\bname=["\']s["\'](?:(?!</form>).)*</form>\s*',
    SLURP,
)
WIDGET_SEARCH = re.compile(
    r'<(div|aside|section)\b[^>]*\bwidget_search\b[^>]*>'
    r'(?:(?!<(?:div|aside|section|form)\b).)*?</\1>\s*',
    SLURP,
)
SEARCH_TOGGLE_WRAPPER = re.compile(
    r'<div class="toggle-wrapper search-toggle-wrapper">\s*'
    r'<button\b(?:(?!</button>).)*</button><!-- \.search-toggle -->\s*</div>\s*',
    SLURP,
)
SEARCH_TOGGLE = re.compile(
    r'<button class="toggle search-toggle\b(?:(?!</button>).)*</button>'
    r'<!-- \.search-toggle -->\s*',
    SLURP,
)
SEARCH_MODAL = re.compile(
    r'<div class="search-modal\b(?:(?!<!-- \.search-modal-inner -->).)*'
    r'<!-- \.search-modal-inner -->\s*</div><!-- \.menu-modal -->\s*',
    SLURP,
)
# What the old build counted before removing the forms: files with the field.
SEARCH_FIELD = re.compile(r'name=["\']s["\']')

# 3f. WordPress's generator meta, and the first <head> of each page.
GENERATOR = re.compile(r'<meta\s+name=["\']generator["\'][^>]*>\s*', ASCII)
HEAD_TAG = re.compile(r'(<head\b[^>]*>)', ASCII)

# 3e6. <link rel="canonical">, whichever attribute comes first.
CANONICAL = re.compile(
    r'(<link\b(?=[^>]*\brel=["\']?canonical["\'\s/>])[^>]*?\bhref=)(["\'])([^"\']*)\2',
    ASCII,
)
ABSOLUTE = re.compile(r'^(?:[a-z][a-z0-9+.-]*:|//)', ASCII)

# 3b2. The password box of a page that stays out of the archive.
PROTECTED_FORM = re.compile(
    r'<form\b[^>]*action=["\'][^"\']*action=postpass[^"\']*["\'][^>]*>.*?</form>',
    re.S | re.I,
)
PROTECTED_NOTE = (
    '<p class="static-archive-protected">This page was password-protected on the '
    'original site and is not part of this archive.</p>'
)


def head_tags(text):
    """Drop links and scripts that only work with WordPress running."""
    text = EDIT_URI.sub('', text)
    text = ALTERNATE_FEED.sub('', text)
    text = EMOJI_SCRIPT.sub('', text)
    text = TMPL_SCRIPT.sub('', text)
    return EMBED_IFRAME.sub('', text)


def canonical_url(href, page, base):
    """The public address a canonical HREF on PAGE (a path below the archive
    root) means, or None to leave it. wget's --convert-links turns the link
    into a path to the saved file (index.html), which search engines read as
    a different address from the page's own (/2015/ against /2015/index.html).
    An absolute address is kept as WordPress wrote it, and so is a path that
    leaves the archive or carries a query."""
    href = html.unescape(href).split('#', 1)[0]
    if not href or ABSOLUTE.match(href) or '?' in href:
        return None
    if href.startswith('/'):
        parts = urllib.parse.urlsplit(base)
        return f'{parts.scheme}://{parts.netloc}{href}'
    target = posixpath.normpath(
        posixpath.join(posixpath.dirname(page), urllib.parse.unquote(href))
    )
    if target == '..' or target.startswith('../'):
        return None
    if href.endswith('/') or target == '.':
        target = posixpath.normpath(target + '/index.html')
    return common.page_url(base, target)


def canonical(text, page, base):
    """Make each canonical link on PAGE absolute; return the text and a list
    of (old, new) hrefs."""
    changed = []

    def sub(m):
        url = canonical_url(m.group(3), page, base)
        if url is None:
            return m.group(0)
        new = html.escape(url, quote=True)
        if new == m.group(3):
            return m.group(0)
        changed.append((m.group(3), new))
        return m.group(1) + m.group(2) + new + m.group(2)

    return CANONICAL.sub(sub, text), changed


def image_links(text):
    """Point links at photo.jpg again, not the soft 404 page photo.jpg.html."""
    return IMAGE_LINK.sub(r'.\1\2', text)


def asset_refs(text):
    """Drop the @version suffix from references to assets."""
    return ASSET_REF.sub(r'.\1', text)


def search_forms(text):
    """Drop WordPress search forms, their widgets and the theme's search UI."""
    text = SEARCH_FORM.sub('', text)
    text = WIDGET_SEARCH.sub('', text)
    text = SEARCH_TOGGLE_WRAPPER.sub('', text)
    text = SEARCH_TOGGLE.sub('', text)
    return SEARCH_MODAL.sub('', text)


def site_links(text, host, path):
    """Drop hrefs into this site's own feeds, API and login; keep the element."""
    pattern = re.compile(
        r'\shref=(["\'])(?:https?://'
        + re.escape(host)
        + r')?'
        + re.escape(path)
        + r'(?:[^"\']*/)?(?:feed/?|wp-json/[^"\']*|xmlrpc\.php[^"\']*|'
        r'wp-login\.php[^"\']*|wp-admin/[^"\']*)\1',
        SLURP,
    )
    return pattern.sub('', text)


def clean_html(text, host, path):
    """The three 3e rules, in the order the build has always applied them."""
    return site_links(search_forms(head_tags(text)), host, path)


def mark_page(text, mark):
    """Replace WordPress's generator tag and put the archive note after <head>."""
    text = GENERATOR.sub('', text)
    return HEAD_TAG.sub(lambda m: m.group(1) + '\n' + mark, text, count=1)


def protected_note(text):
    """Replace the password form of a page that is not unlocked with a note."""
    return PROTECTED_FORM.sub(PROTECTED_NOTE, text)


def clean_site(site, host, path):
    """Apply clean_html to every page; return how many had a search field."""
    search = 0
    for name in common.walk_pages(site):
        text = common.read_text(name, errors='surrogateescape')
        if SEARCH_FIELD.search(text):
            search += 1
        cleaned = clean_html(text, host, path)
        if cleaned != text:
            common.write_text(name, cleaned)
    return search


def canonical_site(site, base, report):
    """Apply canonical to every page; write REPORT (one line per change) and
    return how many pages changed."""
    lines = []
    for name in common.walk_pages(site):
        page = os.path.relpath(name, site).replace(os.sep, '/')
        text = common.read_text(name, errors='surrogateescape')
        fixed, changed = canonical(text, page, base)
        if fixed != text:
            common.write_text(name, fixed)
            lines += [f'{page}: {old} -> {new}' for old, new in changed]
    with open(report, 'w', encoding='utf-8', errors='surrogateescape') as fh:
        fh.writelines(line + '\n' for line in lines)
    return len({line.split(': ', 1)[0] for line in lines})


def image_links_site(site):
    """Apply image_links to every page."""
    for name in common.walk_pages(site):
        text = common.read_text(name, errors='surrogateescape')
        cleaned = image_links(text)
        if cleaned != text:
            common.write_text(name, cleaned)


def asset_names_site(site):
    """Rename every file with an @version suffix to the name its links use."""
    for name in list(common.walk_files(site)):
        if os.path.islink(name) or not ASSET_FILE.search(name):
            continue
        target = name.split('@', 1)[0]
        if os.path.exists(target):
            os.unlink(name)
        else:
            os.replace(name, target)


def asset_refs_site(site):
    """Apply asset_refs to every page and stylesheet."""
    for name in common.walk_files(site, ('.html', '.css')):
        text = common.read_text(name, errors='surrogateescape')
        cleaned = asset_refs(text)
        if cleaned != text:
            common.write_text(name, cleaned)


def mark_site(site, mark):
    """Apply mark_page to every page."""
    for name in common.walk_pages(site):
        text = common.read_text(name, errors='surrogateescape')
        marked = mark_page(text, mark)
        if marked != text:
            common.write_text(name, marked)


def protected_note_file(name):
    """Apply protected_note to one page, written as a new file, never through."""
    text = common.read_text(name, errors='surrogateescape')
    note = protected_note(text)
    if note != text:
        common.write_text(name, note)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        'command',
        choices=(
            'asset-names',
            'asset-refs',
            'canonical',
            'html',
            'image-links',
            'mark',
            'protected-note',
        ),
    )
    ap.add_argument('--site', help='archive root')
    ap.add_argument('--host', default='', help="the site's host, as in its URL")
    ap.add_argument('--path', default='', help="the site's path, e.g. /2015/")
    ap.add_argument('--mark', default='', help='the archive note and meta tag')
    ap.add_argument('--url', default='', help="the site's URL, for canonical")
    ap.add_argument('--report', help='where canonical lists its changes')
    ap.add_argument('file', nargs='?', help='one page, for protected-note')
    args = ap.parse_args(argv)
    try:
        if args.command == 'protected-note':
            if not args.file:
                raise common.UsageError('protected-note needs a page')
            protected_note_file(args.file)
        elif args.command in ('asset-names', 'asset-refs', 'image-links'):
            if not args.site:
                raise common.UsageError(f'{args.command} needs --site')
            if args.command == 'asset-names':
                asset_names_site(args.site)
            elif args.command == 'asset-refs':
                asset_refs_site(args.site)
            else:
                image_links_site(args.site)
        elif args.command == 'canonical':
            if not args.site or not args.url or not args.report:
                raise common.UsageError('canonical needs --site, --url and --report')
            print(f'CANONICAL={canonical_site(args.site, args.url, args.report)}')
        elif args.command == 'mark':
            if not args.site or not args.mark:
                raise common.UsageError('mark needs --site and --mark')
            mark_site(args.site, args.mark)
        else:
            if not args.site:
                raise common.UsageError('html needs --site')
            print(f'SEARCH={clean_site(args.site, args.host, args.path)}')
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
