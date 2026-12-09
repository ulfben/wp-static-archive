#!/usr/bin/env python3
"""lib/mirror.py: read wget's log and the files it saved for build.sh's checks.

`offsite` names the saved files whose redirect started on another site: wget
follows a redirect anywhere, so a broken link is saved under this site's name
with another site's page in it. The build drops those files and lets the link
repair point at the real thing or report it missing.

`endpoints_left` counts the pages that still link into this site's own
WordPress endpoints. `unpublished` lists the posts and pages WordPress says it
published that the mirror does not have.
"""

import argparse
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

# ` URL:<where it started> [<anything>] -> "<saved file>" [<status>]`
REDIRECT = re.compile(r' URL:(\S+) \[[^\]]*\] -> "(.*)" \[\d+\]$')

# The old grep's quick filter: lowercase attribute and no quote before the
# endpoint name. It only selects the pages the detailed parse then reads.
ENDPOINT_HINT = re.compile(
    r'(?:href|src|action)=["\'][^"\']*'
    r'(?:wp-json|xmlrpc\.php|/feed/|wp-login\.php|wp-admin/)'
)
ATTR = re.compile(r'(?:href|src|action)\s*=\s*["\']([^"\']*)["\']', re.I)
ENDPOINT = re.compile(
    r'(?:^|/)(?:feed|wp-json|wp-login\.php|wp-admin|xmlrpc\.php)(?:/|$)', re.I
)


def offsite(mirror, log, host, path, sub):
    """Saved files below MIRROR whose redirected URL is not on HOST + PATH.

    HOST's leading www. is optional in the URL, as the old sed + Perl match
    had it. With SUB, only files below that path (the archive's own subtree of
    the mirror) count. A file that is no longer there is left out, as the old
    shell filter did; the list keeps the log's order and any repeats."""
    pattern = re.compile(
        r'^https?://(www\.)?' + re.escape(host.removeprefix('www.')) + re.escape(path)
    )
    subdir = sub.lstrip('/')
    saved = []
    for line in common.read_text(log, errors='surrogateescape').splitlines():
        match = REDIRECT.search(line)
        if not match:
            continue
        url, name = match.groups()
        if pattern.search(url):
            continue
        if subdir and not name.startswith(subdir + '/'):
            continue
        if os.path.isfile(os.path.join(mirror, name)):
            saved.append(name)
    return saved


def _own_endpoint(url, host, base):
    """Is URL a link into one of this site's own WordPress endpoints?"""
    url = url.strip()
    if url.startswith('#'):
        return False
    parts = urllib.parse.urlsplit('http:' + url if url.startswith('//') else url)
    if parts.scheme and parts.scheme.lower() not in ('http', 'https'):
        return False
    if parts.netloc and common.host_key(parts.netloc) != host:
        return False
    path = parts.path if parts.path.startswith('/') else '/' + parts.path
    return path.startswith(base) and bool(ENDPOINT.search(path[len(base) :]))


def endpoints_left(site, host, path):
    """How many .html files in SITE link to this site's own endpoints.

    Only links and sources count, and only when the host is the site's own
    with common.host_key's meaning: a link to another site whose address
    happens to contain /feed/ is an outside link. Each page counts once."""
    key = common.host_key(host)
    left = 0
    for name in common.walk_files(site, '.html', skip_archive=False):
        try:
            text = common.read_text(name, errors='surrogateescape')
        except OSError:
            continue
        if not ENDPOINT_HINT.search(text):
            continue
        if any(_own_endpoint(url, key, path) for url in ATTR.findall(text)):
            left += 1
    return left


def unpublished(urls_file, mirror):
    """The URLs in URLS_FILE whose post or page is not in MIRROR, in order.

    WordPress lists each published post and page; the copy must have the file
    the URL would have been saved as: the path itself, an .html suffix, a
    folder's index.html, or the query variant wget saves as PATH@QUERY."""
    missing = []
    for url in common.read_text(urls_file, errors='surrogateescape').split():
        parts = urllib.parse.urlsplit(url)
        page = urllib.parse.unquote(parts.path).lstrip('/')
        base = page + 'index.html' if page == '' or page.endswith('/') else page
        if parts.query:
            candidates = [base + '@' + parts.query + '.html', base + '@' + parts.query]
        else:
            candidates = [base, base + '.html', page.rstrip('/') + '/index.html']
        if not any(os.path.isfile(os.path.join(mirror, c)) for c in candidates):
            missing.append(url)
    return missing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('command', choices=('endpoints-left', 'offsite', 'unpublished'))
    ap.add_argument('--site', help='archive root')
    ap.add_argument('--mirror', help="wget's output folder")
    ap.add_argument('--log', help="wget's log")
    ap.add_argument('--urls', help='the URLs WordPress published')
    ap.add_argument('--host', default='', help="the site's host")
    ap.add_argument('--path', default='', help="the site's path, e.g. /2015/")
    ap.add_argument('--sub', default='', help="the site's path without its slash")
    args = ap.parse_args(argv)
    try:
        if args.command == 'offsite':
            if not args.mirror or not args.log:
                raise common.UsageError('offsite needs --mirror and --log')
            for name in offsite(args.mirror, args.log, args.host, args.path, args.sub):
                print(name)
        elif args.command == 'endpoints-left':
            if not args.site:
                raise common.UsageError('endpoints-left needs --site')
            print(endpoints_left(args.site, args.host, args.path))
        else:
            if not args.urls or not args.mirror:
                raise common.UsageError('unpublished needs --urls and --mirror')
            for url in unpublished(args.urls, args.mirror):
                print(url)
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    except OSError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
