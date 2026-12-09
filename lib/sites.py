"""The list of sites: every site wp-static-archive has built or deployed.

CONFIG_DIR/sites, one tab-separated line per site:

  URL  WordPress install  archive folder  status

status is `built` (a copy, not served) or `live` (served in WordPress's place).
A live archive is in a folder of its own for each published build,
<name>.builds/<time>/<path> (nginx serves that folder's root with the URL
path below it, and the reload switches to the next one); <name> is where
the site's candidate goes, as <name>.candidate.
lib/build.sh adds or updates a line after every successful build and deploy;
a candidate leaves the list as it is. It is plain text: read it, or delete a
line to forget a site (its files stay where they are).

A site has a name, host + path: example.org/2015, or example.org for WordPress
at the root. Commands take the name, the URL, or just the path (2015) or the
host when that matches exactly one site.

    python3 lib/sites.py record --config DIR URL INSTALL ARCHIVE built|live
    python3 lib/sites.py overlap --config DIR URL FOLDER
                        (exit 1 if another site's archive is FOLDER, holds it
                        or is inside it)
"""

import argparse
import difflib
import glob
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from typing import Literal, NamedTuple, TypeGuard

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

Status = Literal['built', 'live']
STATUSES: tuple[Status, ...] = ('built', 'live')
HEADER = (
    '# Sites archived by wp-static-archive: URL, WordPress install, archive folder,\n'
    "# status (built: a copy only; live: served in WordPress's place). Written by\n"
    '# build and deploy; delete a line to forget a site (its files stay).\n'
)


class Site(NamedTuple):
    url: str
    install: str
    archive: str
    status: Status

    @property
    def host(self) -> str:
        return _url_parts(self.url)[0]

    @property
    def path(self) -> str:
        """The URL path, /2015/ (or / at the root)."""
        return _url_parts(self.url)[1]

    @property
    def name(self) -> str:
        return self.host + self.path.rstrip('/')

    @property
    def sub(self) -> str:
        return self.path.strip('/')

    @property
    def base(self) -> str:
        """The archive's name: its folder without the .builds/<time> part a
        published build is in. Candidates go next to it."""
        return base_of(self.archive)


BUILDS = re.compile(
    r'(.+)\.builds[/\\][^/\\]+([/\\].+)'
)  # either separator: tests run on Windows too


def base_of(archive: str) -> str:
    """An archive folder's name: <name> for <name>.builds/<time>/<path>, where
    <name> ends in <path>; any other folder is its own name."""
    m = BUILDS.fullmatch(archive or '')
    if m and m[1].replace('\\', '/').endswith(m[2].replace('\\', '/')):
        return m[1]
    return archive


def config_dir() -> str:
    return os.environ.get('WP_STATIC_ARCHIVE_CONFIG') or os.path.join(
        os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'),
        'wp-static-archive',
    )


def list_file(config: str | os.PathLike[str] | None = None) -> str:
    return os.path.join(config or config_dir(), 'sites')


def _url_parts(url: str) -> tuple[str, str]:
    host = re.match(r'https?://([^/]+)', url)
    if host is None:
        raise ValueError(
            'not a site URL: expected http:// or https:// followed by a host'
        )
    return host[1], url[host.end() :] or '/'


def normal_url(url: str) -> str:
    _url_parts(url)
    return url if url.endswith('/') else url + '/'


def _is_status(status: str) -> TypeGuard[Status]:
    return status in STATUSES


def load(config: str | os.PathLike[str] | None = None) -> list[Site]:
    path = list_file(config)
    if not os.path.isfile(path):
        return []
    sites = []
    with open(path, encoding='utf-8') as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip('\n')
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            parts = line.split('\t')
            status = parts[-1]
            if len(parts) != 4 or not _is_status(status):
                raise common.UsageError(
                    f'{path}:{n}: expected URL, install, archive folder and built|live, separated by tabs'
                )
            url, install, archive, _ = parts
            try:
                url = normal_url(url)
            except ValueError as exc:
                raise common.UsageError(f'{path}:{n}: {exc}') from exc
            sites.append(Site(url, install, archive, status))
    return sites


def save(sites: Iterable[Site], config: str | os.PathLike[str] | None = None) -> None:
    path = list_file(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = HEADER + ''.join(
        '\t'.join(s) + '\n' for s in sorted(sites, key=lambda s: s.name)
    )
    common.write_atomic(path, text, errors='strict', mode=0o600)


def record(
    url: str,
    install: str,
    archive: str,
    status: str,
    config: str | os.PathLike[str] | None = None,
) -> None:
    """Add the site, or update its line."""
    url = normal_url(url)
    if not _is_status(status):
        raise ValueError(f'status must be built or live, not {status}')
    sites = [s for s in load(config) if s.url != url]
    sites.append(Site(url, install, archive, status))
    save(sites, config)


def overlapping(
    sites: Iterable[Site], url: str, folder: str | os.PathLike[str]
) -> list[Site]:
    """Other sites whose archive folder is the folder, holds it or is inside it:
    a build into it would replace or mix with their archive."""
    url = normal_url(url)
    real = os.path.realpath(folder)

    def within(a: str, b: str) -> bool:
        return a == b or a.startswith(b.rstrip(os.sep) + os.sep)

    return [
        s
        for s in sites
        if s.url != url
        and s.archive
        and (
            within(real, os.path.realpath(s.archive))
            or within(os.path.realpath(s.archive), real)
        )
    ]


def matches(sites: Sequence[Site], word: str) -> list[Site]:
    """The sites a word names: its URL, its name, its path or its host."""
    if '://' in word:
        url = normal_url(word)
        return [s for s in sites if s.url == url]
    w = word.strip('/')
    checks: tuple[Callable[[Site], bool], ...] = (
        lambda s: s.name == w,
        lambda s: s.sub == w and bool(w),
        lambda s: s.host == w,
    )
    for test in checks:
        found = [s for s in sites if test(s)]
        if found:
            return found
    return []


class Unknown(Exception):
    pass


def find(sites: Sequence[Site], word: str) -> Site:
    """The one site a word names, or Unknown with a message that helps."""
    found = matches(sites, word)
    if len(found) == 1:
        return found[0]
    if found:
        raise Unknown(
            f'{word} could be ' + ', '.join(s.name for s in found) + '; give host/path'
        )
    names = [s.name for s in sites] + [s.sub for s in sites if s.sub]
    close = difflib.get_close_matches(word.strip('/'), names, n=3)
    hint = f'; did you mean {" or ".join(close)}?' if close else ''
    if not sites:
        hint = f' (the list in {list_file()} is empty: build a site first, or run import-nginx)'
    raise Unknown(f'no site called {word}{hint}')


# ------------------------------------------------------------------ nginx, once


def from_nginx(nginx_dir: str | os.PathLike[str], scheme: str = 'https') -> list[Site]:
    """The archives nginx serves, from the blocks this tool wrote: for a list of
    sites made after the archives were (import-nginx)."""
    found = []
    for conf in sorted(
        glob.glob(os.path.join(nginx_dir, 'snippets', 'static-archive-*.conf'))
    ):
        host = re.fullmatch(r'static-archive-(.+)\.conf', os.path.basename(conf))
        if host is None:
            continue
        with open(conf, encoding='utf-8') as fh:
            text = fh.read()
        for m in re.finditer(
            r'# BEGIN static-archive (\S+)\n(.*?)# END static-archive', text, re.S
        ):
            path, body = m.group(1), m.group(2)
            wp = re.search(r' from (/\S+?)\.?$', body, re.M)
            root = re.search(r'^\s*root\s+(\S+);', body, re.M)
            if wp and root:
                found.append(
                    Site(
                        f'{scheme}://{host[1]}{path}',
                        wp.group(1),
                        os.path.join(root.group(1), path.strip('/')).rstrip('/'),
                        'live',
                    )
                )
    return found


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description='Add or update a site in the list (used by lib/build.sh).'
    )
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('record')
    r.add_argument('--config')
    r.add_argument('url')
    r.add_argument('install')
    r.add_argument('archive')
    r.add_argument('status', choices=STATUSES)
    o = sub.add_parser(
        'overlap', help='exit 1, naming them, if other sites have their archive there'
    )
    o.add_argument('--config')
    o.add_argument('url')
    o.add_argument('folder')
    a = p.parse_args(argv)
    try:
        if a.cmd == 'overlap':
            others = overlapping(load(a.config), a.url, a.folder)
            for s in others:
                print(f'{a.folder} overlaps the archive of {s.name} ({s.archive})')
            return 1 if others else 0
        record(a.url, a.install, a.archive, a.status, a.config)
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
