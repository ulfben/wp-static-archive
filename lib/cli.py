"""wp-static-archive: the command line. Every call starts with a command."""

import argparse
import contextlib
import difflib
import getpass
import io
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, NamedTuple

import archives
import common
import report
import sites as sitelist
import submit

LIB = os.path.dirname(os.path.realpath(__file__))
VERSION = common.read_text(os.path.join(LIB, '..', 'VERSION'), errors='strict').strip()


class Command(NamedTuple):
    """One command: what argparse shows, how its options are added, and its
    exact lines in OVERVIEW. The first line of each overview block is its
    usage, the rest the description; OVERVIEW is rendered from these."""

    name: str
    summary: str
    add: Callable[[argparse.ArgumentParser], None]
    overview: tuple[tuple[str, ...], ...]
    detail: str = ''
    own_help: bool = True
    exit_code: int | None = None


def pages_value(value):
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


def which_archive(c):
    c.add_argument('sites', metavar='SITE', nargs='*')
    c.add_argument(
        '--candidate',
        action='store_true',
        help="each site's candidate (<archive>.candidate) instead of its archive",
    )
    c.add_argument(
        '--dir',
        metavar='DIR',
        help='with --candidate: the folder candidate --dir built into',
    )


def _add_build(c):
    c.add_argument('site', metavar='SITE')
    c.add_argument(
        '--install',
        metavar='DIR',
        help='the WordPress install (a new site, or to change it)',
    )
    c.add_argument('--output', metavar='DIR', help='where to build')


def _add_deploy(c):
    c.add_argument('sites', metavar='SITE', nargs='*')
    c.add_argument('--all', action='store_true', help='every live site')
    c.add_argument(
        '--install', metavar='DIR', help='for one new SITE: the WordPress install'
    )
    c.add_argument(
        '--output', metavar='DIR', help='for one site not live yet: where to put it'
    )
    c.add_argument(
        '--candidate',
        action='store_true',
        help="publish each site's candidate as it is",
    )
    c.add_argument(
        '--dir',
        metavar='DIR',
        help='with --candidate: the folder candidate --dir built into',
    )


def _add_candidate(c):
    c.add_argument('sites', metavar='SITE', nargs='*')
    c.add_argument('--all', action='store_true', help='every live site')
    c.add_argument(
        '--dir',
        metavar='DIR',
        help='build into DIR/<host>/<path> instead of <archive>.candidate',
    )


def _add_compare(c):
    which = c.add_mutually_exclusive_group(required=True)
    which.add_argument(
        '--candidates',
        action='store_true',
        help='the candidates (what a deploy would change)',
    )
    which.add_argument(
        '--snapshot', metavar='DIR', help='a snapshot (what a deploy changed)'
    )
    c.add_argument(
        '--dir', metavar='DIR', help='with --candidates: where candidate --dir put them'
    )
    c.add_argument(
        '--strict',
        action='store_true',
        help='exit 1 if a site lost a file, a report list grew, or there was nothing to compare',
    )
    c.add_argument('sites', metavar='SITE', nargs='*')


def _add_snapshot(c):
    c.add_argument('dir', metavar='DIR')
    c.add_argument('sites', metavar='SITE', nargs='*')


def _add_restore(c):
    c.add_argument('site', metavar='SITE')
    c.add_argument('--snapshot', metavar='DIR', required=True)


def _add_check(c):
    which_archive(c)
    c.add_argument(
        '--pages',
        type=pages_value,
        default=12,
        metavar='N|all',
        help='pages at both widths with screenshots (default 12); all: every page',
    )
    c.add_argument(
        '--against',
        choices=('live', 'wordpress', 'none'),
        default=None,
        help='the second source to compare the sample with (default with --candidate: live)',
    )
    c.add_argument(
        '--public',
        action='store_true',
        help="load each site's public address, not a private server",
    )
    c.add_argument(
        '--server',
        choices=('nginx', 'apache'),
        default='nginx',
        help='the private server to check through (default nginx)',
    )
    c.add_argument(
        '--page',
        action='append',
        default=[],
        metavar='PATH',
        help='check only this page (a path or address under the site)',
    )
    c.add_argument(
        '--jobs',
        type=int,
        default=None,
        metavar='N',
        help='pages at a time (default 3)',
    )
    c.add_argument(
        '--out',
        metavar='DIR',
        default=None,
        help='where the reports go (default ~/.local/state/wp-static-archive/check)',
    )


def _add_list(c):
    c.add_argument('sites', metavar='SITE', nargs='*')


def _add_import_nginx(c):
    c.add_argument('--scheme', default='https', choices=('https', 'http'))


def _add_help(c):
    c.add_argument('topic', metavar='COMMAND', nargs='?')


COMMANDS = (
    Command(
        'build',
        'Build a static copy of a site, without serving it.',
        _add_build,
        (
            (
                '  build URL --install DIR [--output DIR]',
                '                     build a static copy of the WordPress install at DIR, which',
                '                     serves URL. Builds only: no sudo, nothing outside the',
                '                     output folder changes. Adds the site to the list of sites.',
            ),
            ('  build SITE [--output DIR]      build it again',),
        ),
        detail=(
            'A new site needs its URL and --install, the WordPress folder; after that\n'
            'its name is enough. The output folder defaults to <site-dir>/static/<path>\n'
            '(next to the install), or the folder this site was last built into. It is\n'
            'replaced, so it must be empty or an earlier archive, and outside the install.\n'
            'A live site is not built this way: WordPress no longer answers there. Use\n'
            'candidate.'
        ),
    ),
    Command(
        'deploy',
        "Build and serve a site with nginx in WordPress's place.",
        _add_deploy,
        (
            (
                "  deploy SITE... | --all         build and serve with nginx in WordPress's place,",
                '                                 or rebuild what is served (sudo). --all: every',
                '                                 live site',
            ),
            (
                '  deploy SITE... | --all --candidate [--dir DIR]',
                "                                 publish each site's candidate as it is: no",
                '                                 rebuild, no WordPress needed (sudo)',
            ),
        ),
        detail=(
            'Needs sudo (asked once). Refuses to publish a copy that lacks published\n'
            'posts, or holds files no one has decided about yet (see the build report).\n'
            'A live site is rebuilt: WordPress answers only this run while it is\n'
            'mirrored, the public keeps the archive. Each published build has a folder\n'
            'of its own (<archive>.builds/<time>/<path>) and the nginx reload switches\n'
            'to it, so no request gets new files under the old rules. Any failure puts\n'
            'nginx back; the previous archive is never touched. --all: every live site,\n'
            'one after another, with a log each. --candidate: publish the candidate\n'
            'next to each site (or under --dir) instead of building again; its report\n'
            'must be ready to deploy, for this site and install.'
        ),
    ),
    Command(
        'candidate',
        'Build a new copy of a live site next to it, to compare before deploying.',
        _add_candidate,
        (
            (
                '  candidate SITE... | --all [--dir DIR]',
                '                                 build a new copy of a live site next to it',
                '                                 (<archive>.candidate, or DIR/<host>/<path>), to',
                '                                 compare before deploying. The public sees nothing',
            ),
        ),
        detail=(
            'The live archive and nginx end as they were; for the length of the mirror\n'
            'nginx lets WordPress answer requests that carry a token only this run has\n'
            '(sudo). Then: compare --candidates, and deploy what looks right.'
        ),
    ),
    Command(
        'compare',
        'Compare live archives with their candidates or with a snapshot.',
        _add_compare,
        (
            (
                '  compare --candidates [--dir DIR] [SITE...]',
                '  compare --snapshot DIR [SITE...]',
                '                                 what a deploy would change, or what one did.',
                '                                 --strict: exit 1 if a site lost a file, a report',
                '                                 list grew, or nothing was there to compare',
            ),
        ),
        detail=(
            'A table per site; details and diffs in <DIR>/compare/<host>_<path>.txt.\n'
            'Version and date stamps are ignored.'
        ),
    ),
    Command(
        'snapshot',
        'Hard-linked copy of the live archives into DIR/<host>/<path>.',
        _add_snapshot,
        (
            (
                '  snapshot DIR [SITE...]         hard-linked copy of the live archives (no extra',
                '                                 disk), taken before a deploy',
            ),
        ),
        detail='No extra disk and no sudo. Also keeps the nginx blocks, for restore.',
    ),
    Command(
        'restore',
        "Put one site's snapshot back, and its nginx block as it was.",
        _add_restore,
        (
            (
                "  restore SITE --snapshot DIR    put one site's snapshot back, and its nginx block",
            ),
        ),
        detail=(
            'The snapshot is published as a new build (<archive>.builds/<time>), like a\n'
            "deploy: the content and rules are the snapshot's, the build folder and\n"
            'generation stamp are new. The archive served until then stays in its own\n'
            'build folder. Needs sudo when the nginx block changed.'
        ),
    ),
    Command(
        'inventory',
        'What each archive would leave out or hold for review, read-only.',
        which_archive,
        (
            (
                '  inventory [SITE...] [--candidate [--dir DIR]]',
                '                                 files each archive would leave out or hold for',
                '                                 review, with the fix-list lines (changes nothing)',
            ),
        ),
        detail=(
            'With the fix-list lines to add, in one report. A site named may be built\n'
            'or live; with no SITE, every live site.'
        ),
    ),
    Command(
        'verify',
        'Compare each archive with the WordPress install it was made from.',
        which_archive,
        (
            (
                '  verify [SITE...] [--candidate [--dir DIR]]',
                '                                 compare each archive with its install: pages,',
                '                                 text, comments, files (read-only). --candidate:',
                '                                 the candidate instead of the archive',
            ),
        ),
        detail=(
            'Pages, post text and comments, files the posts refer to, and the files the\n'
            'build copies. Read-only. A site named may be built or live; with no SITE,\n'
            'every live site. Reports in ~/.local/state/wp-static-archive/verify/\n'
            '(<host>_<path>.txt and .json; .candidate.txt for a candidate). Exit\n'
            'status 1 if anything was lost.'
        ),
    ),
    Command(
        'check',
        "What a browser sees on each archive's pages, read-only.",
        _add_check,
        (
            (
                '  check [SITE...] [--candidate [--dir DIR]] [--pages N|all]',
                '        [--against live|wordpress|none] [--public] [--server nginx|apache]',
                "                                 what a browser sees on each archive's pages:",
                '                                 console errors, failed requests, outside',
                "                                 hosts, broken images, a sample's screenshots",
                '                                 at desktop and phone width. Read-only, but',
                '                                 needs a browser helper the tool does not',
                '                                 install: run it once and it says how.',
                '                                 --candidate: the candidate, against the live',
                '                                 archive unless --against none',
            ),
        ),
        detail=(
            'Loads every page at desktop width and records console errors and uncaught\n'
            'exceptions, failed requests, requests to other hosts, mixed content and\n'
            'images that did not load. A sample is also loaded at phone width, with\n'
            'screenshots at both (--pages N|all sets its size, default 12); --page PATH\n'
            'checks only the pages given. The archive is served by a private nginx\n'
            'as the user running it (no sudo), with the block a deploy would publish:\n'
            "the site's hand-edited one when there is one, merged as a deploy merges\n"
            'it. --server apache serves it with a private Apache and the .htaccess\n'
            'made from routes.json instead. --candidate checks the candidate next to\n'
            'each site; it is compared\n'
            'with the live archive by default, unless --against none. --against\n'
            'wordpress compares with the install while it still answers (a first\n'
            "build). --public loads the site's public address instead (no private\n"
            'server, outside requests included); it cannot be combined with --against.\n'
            'Reports in ~/.local/state/wp-static-archive/check/: <host>_<path>.json and\n'
            '.txt, screenshots in a folder next to them, and NAME.pairs.html with\n'
            '--against. Exit status: 0 clean, 1 errors in any archive checked, 2 usage\n'
            'or an archive that cannot be served. It needs a browser library\n'
            '(Python) with its Chromium, which no other command does; when it is\n'
            'missing, check prints the commands that install both.'
        ),
        exit_code=2,
    ),
    Command(
        'links',
        'Look up Wayback Machine snapshots for links to other sites, with no time limit.',
        which_archive,
        (
            (
                '  links [SITE...] [--candidate [--dir DIR]]',
                '                                 look up every Wayback Machine snapshot the next',
                '                                 build of each site will want, with no time',
                '                                 limit, so the build waits for none (no sudo;',
                '                                 changes no page; can run beside a build)',
            ),
        ),
        detail=(
            'Checks the links each archive makes to other sites and looks up the\n'
            'Wayback Machine snapshots that EXTERNAL_LINKS and the host rules call for,\n'
            'as a build does, but with no time limit (LINK_LOOKUP_MINUTES). The answers\n'
            "go to the build's cache (CACHE_DIR/links), so the next build or deploy\n"
            'only applies them. Pages are never changed. Run it after a build whose\n'
            'summary said lookups did not fit, while you read the reports, in the\n'
            'background if you like (nohup wp-static-archive links 2015 &): it takes\n'
            'no lock, and a build running at the same time keeps its answers too.\n'
            "Needs the site's WordPress install for the pages' dates (a snapshot is\n"
            'looked up for when the page was written). A site named may be built or\n'
            'live; with no SITE, every live site. Report, as a build would write it:\n'
            '~/.local/state/wp-static-archive/links/<host>_<path>.txt.'
        ),
    ),
    Command(
        'submit',
        'Submit live archives to the Wayback Machine.',
        lambda c: None,
        (
            (
                '  submit [SITE...] [--dry-run] [--files]',
                '                                 ask the Wayback Machine to capture the live',
                '                                 archives (docs/wayback.md); --dry-run lists them',
            ),
        ),
        own_help=False,
    ),
    Command(
        'list',
        'The list of sites: name, status, URL, install and archive folder.',
        _add_list,
        (('  list [SITE...]                 the list of sites',),),
    ),
    Command(
        'import-nginx',
        'Add the archives nginx serves to the list of sites.',
        _add_import_nginx,
        (
            (
                '  import-nginx                   add the archives nginx serves to the list (once,',
                '                                 for archives deployed before the list existed)',
            ),
        ),
        detail=(
            'Once, for archives deployed before the list existed. Reads the blocks\n'
            'this tool wrote to /etc/nginx/snippets (NGINX_DIR); existing lines for\n'
            'the same URL are replaced.'
        ),
    ),
    Command(
        'help',
        'This overview, or one command in detail.',
        _add_help,
        (('  help [COMMAND]                 this, or one command in detail',),),
    ),
)
COMMANDS_BY_NAME = {c.name: c for c in COMMANDS}

# The overview around the commands: headings and prose are literal; each
# (name, block) is one of that command's overview blocks from COMMANDS, so a
# command cannot appear in the parser and not in the overview (or the reverse).
_OVERVIEW_PARTS = (
    'wp-static-archive: retire WordPress installs as static HTML archives.',
    '',
    'usage: wp-static-archive <command> [options]',
    '',
    "A new site (the tool doesn't know it yet):",
    ('build', 0),
    '',
    'Sites in the list (SITE: its URL, host/path, or just the path, like 2015):',
    ('build', 1),
    ('deploy', 0),
    ('deploy', 1),
    ('candidate', 0),
    ('compare', 0),
    ('snapshot', 0),
    ('restore', 0),
    ('inventory', 0),
    ('verify', 0),
    ('check', 0),
    ('links', 0),
    ('submit', 0),
    ('list', 0),
    ('import-nginx', 0),
    ('help', 0),
    '',
    'Read-only commands take every live site when no SITE is given (a site named',
    'may be built or live); deploy and candidate need SITEs or --all.',
    '',
    'Examples:',
    '  wp-static-archive build https://example.org/2015/ --install /srv/example.org/public_html/2015',
    '  wp-static-archive deploy 2015',
    '  wp-static-archive snapshot ~/snapshots/2026-12-06',
    '  wp-static-archive candidate --all && wp-static-archive compare --candidates',
    '  wp-static-archive deploy 2016 2017',
    '',
    'Settings: ~/.config/wp-static-archive/config (README.md, Settings).',
    'The list of sites: ~/.config/wp-static-archive/sites.',
)


def _overview_commands():
    return [part for part in _OVERVIEW_PARTS if isinstance(part, tuple)]


def _render_overview():
    lines = []
    for part in _OVERVIEW_PARTS:
        if isinstance(part, tuple):
            name, block = part
            lines.extend(COMMANDS_BY_NAME[name].overview[block])
        else:
            lines.append(part)
    return '\n'.join(lines) + '\n'


OVERVIEW = _render_overview()


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(
            f'{self.prog}: {message}\n(wp-static-archive help for the commands)',
            file=sys.stderr,
        )
        sys.exit(getattr(self, 'exit_code', 1))


def _add_command(sub, command):
    if command.own_help:
        sp = sub.add_parser(
            command.name,
            help=command.summary,
            description=command.summary
            + ('\n\n' + command.detail if command.detail else ''),
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
    else:
        sp = sub.add_parser(command.name, help=command.summary, add_help=False)
    command.add(sp)
    if command.exit_code is not None:
        sp.exit_code = command.exit_code
    return sp


def parser():
    p = Parser(
        prog='wp-static-archive',
        add_help=False,
        usage='wp-static-archive <command> [options]',
    )
    p.add_argument('-h', '--help', action='store_true')
    p.add_argument(
        '--version', action='version', version=f'wp-static-archive {VERSION}'
    )
    sub = p.add_subparsers(dest='command', metavar='<command>', parser_class=Parser)
    for command in COMMANDS:
        _add_command(sub, command)
    return p, sub


def commands():
    return list(parser()[1].choices)


# ------------------------------------------------------------------ the lock

# Commands that change something: one at a time on the host, whoever runs them
# and with whichever config, so two can't both rewrite a site's nginx snippet,
# the list of sites or an archive folder. A second one is refused, not queued.
CHANGES = ('build', 'deploy', 'candidate', 'restore', 'snapshot', 'import-nginx')
_held = None  # (path, fd) once this process holds the lock


def lock_path():
    if os.environ.get('WP_STATIC_ARCHIVE_LOCK'):
        return os.environ['WP_STATIC_ARCHIVE_LOCK']
    d = '/run/lock' if os.path.isdir('/run/lock') else tempfile.gettempdir()
    return os.path.join(d, 'wp-static-archive.lock')


def hold_lock(command):
    """Take the host-wide lock for the rest of this process, or refuse. flock
    needs only a file descriptor, so a lock file another user made (mode 0644)
    can be locked read-only."""
    global _held
    try:
        import fcntl
    except ImportError:  # not a POSIX system: nothing to lock against
        return None
    path = lock_path()
    if _held and _held[0] == path:  # this process has it already
        return _held[1]
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            os.fchmod(fd, 0o644)  # readable by every user, whatever the umask
        except OSError:
            pass
    except PermissionError:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError as e:
            die(
                f'cannot open the lock file {path} ({e}); set WP_STATIC_ARCHIVE_LOCK to another path'
            )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        try:
            holder = os.pread(fd, 200, 0).decode('utf-8', 'replace').strip()
        except OSError:
            holder = ''
        die(
            'another wp-static-archive command is changing things on this host'
            + (f' ({holder})' if holder else '')
            + f'; run {command} again when it is done'
        )
    try:
        os.ftruncate(fd, 0)
        os.pwrite(
            fd, f'pid {os.getpid()}, {getpass.getuser()}: {command}\n'.encode(), 0
        )
    except OSError:
        pass  # another user's lock file: locked, just not labelled
    _held = (path, fd)
    return fd


# ------------------------------------------------------------------ helpers


def die(msg):
    sys.exit(f'error: {msg}')


def one(known, word):
    try:
        return sitelist.find(known, word)
    except sitelist.Unknown as e:
        die(e)


def chosen(known, words, every=False, live_only=True):
    """The sites named, or with no names (every), all live sites."""
    if words:
        return [one(known, w) for w in words]
    if not every:
        return []
    found = [s for s in known if s.status == 'live' or not live_only]
    if not found:
        die(
            f'no live sites in {sitelist.list_file()}'
            ' (deploy one, or run import-nginx for archives deployed before the list existed)'
        )
    return found


def site_or_new(known, word, install):
    """A known site (its install replaced by --install if given), or a new one
    from its URL and --install. Output folders go to lib/build.sh as given: it
    resolves them itself, and refuses unsafe ones."""
    found = sitelist.matches(known, word)
    if len(found) == 1:
        s = found[0]
        return s._replace(install=os.path.abspath(install)) if install else s
    if found or '://' not in word:
        one(known, word)  # says why
    if not install:
        die(
            f'{word} is new to the list of sites: give its WordPress folder with --install DIR'
        )
    return sitelist.Site(
        sitelist.normal_url(word), os.path.abspath(install), '', 'built'
    )


# ------------------------------------------------------------------ commands


def do_build(a, known):
    s = site_or_new(known, a.site, a.install)
    out = a.output or (s.archive if s.status == 'built' and s.archive else None)
    return archives.run_builds(
        [(s, [s.url, s.install] + ([out] if out else []))], 'built'
    )


def do_deploy(a, known):
    if a.all and a.sites:
        die('deploy takes SITEs or --all, not both')
    if not a.all and not a.sites:
        die('deploy needs SITEs, or --all for every live site')
    if (a.install or a.output) and len(a.sites) != 1:
        die('--install and --output are for deploying one site')
    if a.candidate:
        if a.install or a.output:
            die(
                '--install and --output are for a build; deploy --candidate publishes a candidate as it is'
            )
        by_url = {s.url: s for s in known}
        jobs = []
        for c in archives_for(known, a):
            s = by_url[c.url]
            jobs.append(
                (
                    s,
                    ['--promote', c.archive, s.url, s.install]
                    + ([s.base] if s.archive else []),
                )
            )
        return archives.run_builds(jobs, 'deployed')
    if a.all:
        todo = chosen(known, [], every=True)
    elif len(a.sites) == 1:
        todo = [site_or_new(known, a.sites[0], a.install)]
    else:
        todo = chosen(known, a.sites)
    jobs = []
    for s in todo:
        out = a.output or (s.base if s.status == 'live' else None)
        jobs.append((s, ['--deploy', s.url, s.install] + ([out] if out else [])))
    return archives.run_builds(jobs, 'deployed')


def do_candidate(a, known):
    if a.all == bool(a.sites):
        die('candidate needs SITEs, or --all for every live site')
    todo = chosen(known, a.sites, every=a.all)
    jobs = []
    for s in todo:
        out = [archives.in_dir(os.path.abspath(a.dir), s)] if a.dir else []
        jobs.append((s, ['--candidate', s.url, s.install] + out))
    return archives.run_builds(jobs, 'candidate')


def live(known, words):
    found = chosen(known, words, every=True)
    gone = [s.name for s in found if s.status != 'live']
    if gone:
        die('not live (only built): ' + ', '.join(gone))
    return found


def candidate_of(site, base=None):
    """Where a site's candidate is: next to its archive, or under candidate --dir's DIR."""
    return archives.in_dir(base, site) if base else site.base + '.candidate'


def archives_for(known, a):
    """The archive each chosen site's command reads, as sites whose archive is
    that folder. SITEs named may be built or live; none named, every live
    site. --candidate: the candidate next to each (or under --dir), which must
    be that site's (its report.json says so). The one way verify, inventory,
    deploy --candidate and (later) check pick an archive."""
    if a.dir and not a.candidate:
        raise common.UsageError('--dir goes with --candidate')
    out = []
    for s in chosen(known, a.sites, every=True):
        if not s.archive:
            raise common.UsageError(
                f'{s.name} has no archive folder in {sitelist.list_file()}: build it first'
            )
        if not a.candidate:
            out.append(s)
            continue
        path = candidate_of(s, os.path.abspath(a.dir) if a.dir else None)
        if not os.path.isdir(path):
            raise common.UsageError(
                f'{s.name} has no candidate in {path} (wp-static-archive candidate {s.name}'
                + (f' --dir {a.dir}' if a.dir else '')
                + ' builds one)'
            )
        try:
            owner = report.owner(path)
        except report.Unusable as e:
            raise common.UsageError(
                f'{path} is not a candidate this tool can read: {e}'
            ) from e
        if owner != s.url:
            raise common.UsageError(f'{path} is the archive of {owner}, not of {s.url}')
        out.append(s._replace(archive=path))
    return out


def do_verify(a, known):
    import verify as v

    every_live = [s for s in known if s.status == 'live']  # for links between archives
    return v.main(
        archives_for(known, a), every_live, tag='.candidate' if a.candidate else ''
    )


def do_check(a, known):
    import check

    if a.dir and not a.candidate:
        raise common.UsageError('--dir goes with --candidate')
    if a.public and a.candidate:
        raise common.UsageError(
            "--public loads the site's public address, which serves the "
            'live archive, not the candidate'
        )
    if a.public and a.against in ('live', 'wordpress'):
        raise common.UsageError(
            '--public loads the site as visitors get it; it cannot be '
            'combined with --against'
        )
    jobs = {}
    if a.jobs is not None:
        if a.jobs < 1:
            raise common.UsageError('--jobs must be at least 1')
        jobs['jobs'] = a.jobs
    against = a.against
    if against is None and a.candidate:
        against = 'live'  # the default for --candidate: what a deploy changes
    if against == 'none':
        against = None
    selected = archives_for(known, a)
    status = 0
    for s in selected:
        kept = None
        if not a.public and a.server == 'nginx':
            try:
                kept = archives.kept_block(s)
            except OSError as e:
                print(
                    f'error: {s.name}: cannot read its nginx block: {e}; '
                    'check needs it to serve the archive as a deploy would',
                    file=sys.stderr,
                )
                return 2
        code = check.check_archive(
            s.archive,
            public=a.public,
            against=against,
            pages=a.pages,
            kept=kept,
            out=a.out,
            tag='.candidate' if a.candidate else '',
            page=a.page,
            server=a.server,
            **jobs,
        )
        if code == 130:
            return code
        status = 2 if code == 2 else max(status, code)
    return status


def page_dates(install):
    """post_date,post_type,url of every published post and page, as the build
    reads them (lib/build.sh, step 3a), or None when WordPress can't say."""
    try:
        p = subprocess.run(
            [
                'wp',
                'post',
                'list',
                '--post_type=any',
                '--post_status=publish',
                '--fields=post_date,post_type,url',
                '--format=csv',
                '--skip-themes',
            ],
            cwd=install,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
        )
    except OSError:
        return None
    if p.returncode:
        return None
    return ''.join(p.stdout.splitlines(keepends=True)[1:])


def do_links(a, known):
    """Fill the link cache for each archive's next build: the build's own
    lib/links.py, report only and with no time limit."""
    os.environ['USER_AGENT'] = f'wp-static-archive/{VERSION}'  # as lib/build.sh sets it
    import links

    mode = submit.config_value('EXTERNAL_LINKS', 'keep')
    if mode == 'off':
        print(
            'EXTERNAL_LINKS is off: builds check no links, so there is nothing to look up'
        )
        return 0
    hosts = submit.config_value(
        'LINK_HOSTS', os.path.join(sitelist.config_dir(), 'link-hosts.txt')
    )
    cache = os.path.join(
        submit.config_value(
            'CACHE_DIR',
            os.path.join(
                os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'),
                'wp-static-archive',
            ),
        ),
        'links',
    )
    reports = archives.state_dir('links')
    status = 0
    for s in archives_for(known, a):
        dates = page_dates(s.install) if os.path.isdir(s.install) else None
        if dates is None:
            print(
                f'error: {s.name}: WordPress at {s.install} did not list its pages, whose'
                " dates the lookups need (wp post list); a site's WordPress must still answer",
                file=sys.stderr,
            )
            status = 1
            continue
        with tempfile.TemporaryDirectory(prefix='wsa-links-') as work:
            common.write_text(
                os.path.join(work, 'dates.csv'), dates, errors='surrogateescape'
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                links.main(
                    [
                        '--site',
                        s.archive,
                        '--sub',
                        '/' + s.sub if s.sub else '',
                        '--url',
                        s.url,
                        '--reports',
                        work,
                        '--dates',
                        os.path.join(work, 'dates.csv'),
                        '--mode',
                        mode,
                        '--hosts',
                        hosts,
                        '--cache',
                        cache,
                        '--budget',
                        '0',
                        '--report-only',
                    ]
                )
            counts = dict(
                line.split('=', 1) for line in out.getvalue().split() if '=' in line
            )
            report_file = os.path.join(
                reports, f'{s.host}_{s.sub.replace("/", "_")}'.rstrip('_') + '.txt'
            )
            shutil.copyfile(os.path.join(work, 'external.txt'), report_file)
        print(
            f'{s.name}: {counts.get("EXT_LINKS", "0")} links to other sites checked,'
            f' {counts.get("EXT_UNDECIDED", "0")} hosts need a decision; report: {report_file}'
        )
    return status


def do_inventory(a, known):
    archives.inventory(
        archives_for(known, a),
        sitelist.config_dir(),
        label=' (candidate)' if a.candidate else '',
    )


def do_compare(a, known):
    if a.dir and not a.candidates:
        die('--dir goes with --candidates; a snapshot is --snapshot DIR')
    base = os.path.abspath(a.snapshot) if a.snapshot else None
    archives.compare(
        live(known, a.sites),
        snapshots=base,
        candidates=os.path.abspath(a.dir) if a.dir else '',
        strict=a.strict,
    )


def do_list(a, known):
    found = chosen(known, a.sites, every=True, live_only=False) if a.sites else known
    if not found:
        print(f'no sites in {sitelist.list_file()}', file=sys.stderr)
        return
    w = max(len(s.name) for s in found)
    for s in found:
        print(
            f'{s.name:<{w}}  {s.status:<5}  {s.url}\n{"":<{w}}         install {s.install}\n'
            f'{"":<{w}}         archive {s.archive or "-"}'
        )


def do_import(a, known):
    nginx = archives.NGINX_DIR
    found = sitelist.from_nginx(nginx, a.scheme)
    if not found:
        die(f'no archives in {nginx}/snippets/static-archive-*.conf')
    for s in found:
        sitelist.record(s.url, s.install, s.archive, 'live')
        print(f'{s.name}: {s.url}, install {s.install}, archive {s.archive}')
    print(f'\n{len(found)} sites in {sitelist.list_file()}')


def do_submit(args):
    """lib/submit.py, which parses its own options."""
    return submit.main(args)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    p, sub = parser()
    names = list(sub.choices)
    if not argv or argv[0] in ('-h', '--help'):
        print(OVERVIEW, end='')
        return 0
    if not argv[0].startswith('-') and argv[0] not in names:
        close = difflib.get_close_matches(argv[0], names, n=1)
        die(
            f"unknown command '{argv[0]}'"
            + (f'; did you mean {close[0]}?' if close else '')
            + ' (wp-static-archive help lists them)'
        )
    if argv[0] == 'submit':
        return do_submit(argv[1:])
    a = p.parse_args(argv)
    if a.command == 'help':
        if not a.topic:
            print(OVERVIEW, end='')
        elif a.topic == 'submit':
            return do_submit(['--help'])
        elif a.topic in names:
            sub.choices[a.topic].print_help()
        else:
            die(f"no command '{a.topic}'; wp-static-archive help lists them")
        return 0
    if a.command in CHANGES:
        hold_lock(' '.join(argv))  # before the list of sites is read
    run = {
        'build': do_build,
        'deploy': do_deploy,
        'candidate': do_candidate,
        'compare': do_compare,
        'list': do_list,
        'import-nginx': do_import,
        'snapshot': lambda a, k: archives.snapshot(
            os.path.abspath(a.dir), live(k, a.sites)
        ),
        'restore': lambda a, k: archives.restore(
            os.path.abspath(a.snapshot), live(k, [a.site])[0]
        ),
        'inventory': do_inventory,
        'verify': do_verify,
        'check': do_check,
        'links': do_links,
    }
    try:
        known = sitelist.load()
        return run[a.command](a, known) or 0
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    except report.Unusable as e:
        print(e, file=sys.stderr)
        return 2
