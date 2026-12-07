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

import argparse, difflib, glob, os, re, sys, tempfile
from collections import namedtuple

STATUSES = ('built', 'live')
HEADER = (
    '# Sites archived by wp-static-archive: URL, WordPress install, archive folder,\n'
    "# status (built: a copy only; live: served in WordPress's place). Written by\n"
    '# build and deploy; delete a line to forget a site (its files stay).\n'
)


class Site(namedtuple('Site', 'url install archive status')):
    @property
    def host(self):
        return re.match(r'https?://([^/]+)', self.url).group(1)

    @property
    def path(self):
        """The URL path, /2015/ (or / at the root)."""
        return '/' + self.url.split('://', 1)[1].split('/', 1)[1]

    @property
    def name(self):
        return self.host + self.path.rstrip('/')

    @property
    def sub(self):
        return self.path.strip('/')

    @property
    def base(self):
        """The archive's name: its folder without the .builds/<time> part a
        published build is in. Candidates go next to it."""
        return base_of(self.archive)


BUILDS = re.compile(
    r'(.+)\.builds[/\\][^/\\]+([/\\].+)'
)  # either separator: tests run on Windows too


def base_of(archive):
    """An archive folder's name: <name> for <name>.builds/<time>/<path>, where
    <name> ends in <path>; any other folder is its own name."""
    m = BUILDS.fullmatch(archive or '')
    same = m and m.group(1).replace('\\', '/').endswith(m.group(2).replace('\\', '/'))
    return m.group(1) if same else archive


def config_dir():
    return os.environ.get('WP_STATIC_ARCHIVE_CONFIG') or os.path.join(
        os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'),
        'wp-static-archive',
    )


def list_file(config=None):
    return os.path.join(config or config_dir(), 'sites')


def normal_url(url):
    if not re.match(r'https?://[^/]+', url):
        raise ValueError(f'not a site URL: {url}')
    return url if url.endswith('/') else url + '/'


def load(config=None):
    path = list_file(config)
    if not os.path.isfile(path):
        return []
    sites = []
    for n, line in enumerate(open(path, encoding='utf-8'), 1):
        line = line.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = line.split('\t')
        if len(parts) != 4 or parts[3] not in STATUSES:
            sys.exit(
                f'{path}:{n}: expected URL, install, archive folder and built|live, separated by tabs'
            )
        sites.append(Site(*parts))
    return sites


def save(sites, config=None):
    path = list_file(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.sites.')
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(HEADER)
        for s in sorted(sites, key=lambda s: s.name):
            fh.write('\t'.join(s) + '\n')
    os.replace(tmp, path)


def record(url, install, archive, status, config=None):
    """Add the site, or update its line."""
    url = normal_url(url)
    if status not in STATUSES:
        raise ValueError(f'status must be built or live, not {status}')
    sites = [s for s in load(config) if s.url != url]
    sites.append(Site(url, install, archive, status))
    save(sites, config)


def overlapping(sites, url, folder):
    """Other sites whose archive folder is the folder, holds it or is inside it:
    a build into it would replace or mix with their archive."""
    url = normal_url(url)
    real = os.path.realpath(folder)

    def within(a, b):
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


def matches(sites, word):
    """The sites a word names: its URL, its name, its path or its host."""
    if '://' in word:
        url = normal_url(word)
        return [s for s in sites if s.url == url]
    w = word.strip('/')
    for test in (
        lambda s: s.name == w,
        lambda s: s.sub == w and s.sub,
        lambda s: s.host == w,
    ):
        found = [s for s in sites if test(s)]
        if found:
            return found
    return []


class Unknown(Exception):
    pass


def find(sites, word):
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


def from_nginx(nginx_dir, scheme='https'):
    """The archives nginx serves, from the blocks this tool wrote: for a list of
    sites made after the archives were (import-nginx)."""
    found = []
    for conf in sorted(
        glob.glob(os.path.join(nginx_dir, 'snippets', 'static-archive-*.conf'))
    ):
        host = re.search(r'static-archive-(.+)\.conf$', conf).group(1)
        text = open(conf, encoding='utf-8').read()
        for m in re.finditer(
            r'# BEGIN static-archive (\S+)\n(.*?)# END static-archive', text, re.S
        ):
            path, body = m.group(1), m.group(2)
            wp = re.search(r' from (/\S+?)\.?$', body, re.M)
            root = re.search(r'^\s*root\s+(\S+);', body, re.M)
            if wp and root:
                found.append(
                    Site(
                        f'{scheme}://{host}{path}',
                        wp.group(1),
                        os.path.join(root.group(1), path.strip('/')).rstrip('/'),
                        'live',
                    )
                )
    return found


def main():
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
    a = p.parse_args()
    if a.cmd == 'overlap':
        others = overlapping(load(a.config), a.url, a.folder)
        for s in others:
            print(f'{a.folder} overlaps the archive of {s.name} ({s.archive})')
        sys.exit(1 if others else 0)
    record(a.url, a.install, a.archive, a.status, a.config)


if __name__ == '__main__':
    main()
