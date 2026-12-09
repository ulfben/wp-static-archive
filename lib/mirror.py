#!/usr/bin/env python3
"""lib/mirror.py: read wget's log and the mirror for the checks build.sh makes.

`offsite` names the saved files whose redirect started on another site: wget
follows a redirect anywhere, so a broken link is saved under this site's name
with another site's page in it. The build drops those files and lets the link
repair point at the real thing or report it missing.
"""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

# ` URL:<where it started> [<anything>] -> "<saved file>" [<status>]`
REDIRECT = re.compile(r' URL:(\S+) \[[^\]]*\] -> "(.*)" \[\d+\]$')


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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('command', choices=('offsite',))
    ap.add_argument('--mirror', required=True, help="wget's output folder")
    ap.add_argument('--log', required=True, help="wget's log")
    ap.add_argument('--host', required=True, help="the site's host")
    ap.add_argument('--path', required=True, help="the site's path, e.g. /2015/")
    ap.add_argument('--sub', default='', help="the site's path without its slash")
    args = ap.parse_args(argv)
    try:
        for name in offsite(args.mirror, args.log, args.host, args.path, args.sub):
            print(name)
    except OSError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
