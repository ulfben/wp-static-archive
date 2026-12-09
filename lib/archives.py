"""The commands that work on archived sites, many at a time: build or deploy
them one after another, snapshot them, compare them, take an inventory, restore
one. Sites come from the list of sites (lib/sites.py); only deploy, candidate
and restore touch nginx. Called by wp-static-archive (lib/cli.py).

compare ignores what every rebuild changes: the version and date in each page's
archive note, and .archive/wget.log. Files that are the same inode in both (the
hard-linked uploads) are equal without being read. Without --strict it only
reports: every rebuild changes some pages (random gallery order, plugin ids),
so changed pages never fail it. --strict is for a script or agent that must
stop when a rebuild lost something.

Snapshots and restored archives are hard links into the live archive, like the
archive is into the install: correct only while nothing writes through a file
in place (AGENTS.md). The tool replaces files, so this holds for its own builds.
"""

import contextlib
import difflib
import glob
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import common
import report

LIB = os.path.dirname(os.path.realpath(__file__))
BUILD = os.path.join(LIB, 'build.sh')
NGINX_DIR = os.environ.get('NGINX_DIR', '/etc/nginx')
TEXT = {'.html', '.htm', '.css', '.js', '.txt', '.json', '.xml', '.tsv', '.svg'}
IGNORED = {'.archive/wget.log'}
STAMPS = [
    (
        re.compile(rb'wp-static-archive \d{4}\.\d{2}\.\d{2}(?:\.\d+)?'),
        rb'wp-static-archive VERSION',
    ),
    (re.compile(rb'(Archived(?: by [^\n<]+?)? on )\d{4}-\d{2}-\d{2}'), rb'\1DATE'),
    (re.compile(rb'(wp-static-archive VERSION, )\d{4}-\d{2}-\d{2}'), rb'\1DATE'),
    (
        re.compile(
            rb'(# Static archive made by wp-static-archive on )\d{4}-\d{2}-\d{2}'
        ),
        rb'\1DATE',
    ),
]
# Report files whose line count says something about the build's quality.
REPORTS = [
    'unpublished.txt',
    'missing.txt',
    'php-links.txt',
    'soft404.txt',
    'offsite.txt',
    'unmarked.txt',
    'fixes.txt',
    'modernize.txt',
    'videos.txt',
    'protected.txt',
    'redirects.tsv',
    'inventory-pending.txt',
    'inventory-excluded.txt',
]


def in_dir(base, site):
    """Where a site goes in a snapshot or candidate folder: DIR/<host>/<path>."""
    return os.path.join(base, site.host, site.sub)


def state_dir(*parts):
    d = os.path.join(
        os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'),
        'wp-static-archive',
        *parts,
    )
    os.makedirs(d, exist_ok=True)
    return d


# ------------------------------------------------------------------ build, deploy, candidate


def run_builds(jobs, done):
    """lib/build.sh for each (site, args), one after another. One job runs in
    the terminal; several write a log each and print a line per site."""
    if len(jobs) == 1:
        site, args = jobs[0]
        return subprocess.run([BUILD, *args]).returncode
    if any({'--deploy', '--candidate', '--promote'} & set(args) for _, args in jobs):
        subprocess.run(['sudo', '-v'], check=True)  # ask once, up front
    stop = threading.Event()

    def keep_sudo():
        while not stop.wait(60):
            subprocess.run(['sudo', '-n', '-v'], capture_output=True)

    threading.Thread(target=keep_sudo, daemon=True).start()
    logs = state_dir('logs')
    results = []
    try:
        for site, args in jobs:
            log = os.path.join(logs, site.name.replace('/', '_') + f'.{done}.log')
            print(f'=== {site.name} ({log})', flush=True)
            start = time.time()
            with open(log, 'w', encoding='utf-8') as fh:
                p = subprocess.run([BUILD, *args], stdout=fh, stderr=subprocess.STDOUT)
            took = f'{time.time() - start:.0f}s'
            results.append((site.name, p.returncode))
            print(
                f'    {"ok" if p.returncode == 0 else "FAILED (exit %d)" % p.returncode}, {took}'
            )
            if p.returncode:
                tail = common.read_text(log, errors='replace').splitlines()[-3:]
                print('    ' + '\n    '.join(tail))
    finally:
        stop.set()
    failed = [n for n, rc in results if rc]
    print(
        f'\n{len(results) - len(failed)} {done}, {len(failed)} failed'
        + (': ' + ', '.join(failed) if failed else '')
    )
    return 1 if failed else 0


# ------------------------------------------------------------------ snapshot


def snapshot(base, sites):
    if os.path.exists(base) and os.listdir(base):
        raise common.UsageError(
            f'{base} is not empty; take each snapshot into a new folder'
        )
    for s in sites:
        dest = in_dir(base, s)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        done = subprocess.run(
            ['cp', '-al', s.archive, dest], capture_output=True, text=True
        )
        if done.returncode:
            shutil.rmtree(dest, ignore_errors=True)
            with contextlib.suppress(OSError):
                os.rmdir(os.path.dirname(dest))
            errors = (done.stderr or '').strip().splitlines()
            why = errors[-1] if errors else f'cp exited {done.returncode}'
            hint = ''
            if 'cross-device' in (done.stderr or ''):
                hint = (
                    '\nA snapshot is made of hard links, so DIR must be on the '
                    'same filesystem as the archives.'
                )
            print(
                f'{s.name}: cannot snapshot into {dest}: {why}{hint}', file=sys.stderr
            )
            return 1
        print(f'{s.name}: {s.archive} -> {dest}')
    # The nginx blocks as they were, so restore can put a path's block back.
    for conf in glob.glob(os.path.join(NGINX_DIR, 'snippets', 'static-archive-*.conf')):
        shutil.copy(conf, base)


# ------------------------------------------------------------------ compare


def files(root):
    out = {}
    for d, dirs, names in os.walk(root):
        for f in names:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace(os.sep, '/')
            if rel not in IGNORED:
                out[rel] = p
    return out


def normalized(p):
    data = open(p, 'rb').read()
    if os.path.splitext(p)[1].lower() in TEXT:
        for rx, sub in STAMPS:
            data = rx.sub(sub, data)
    return data


def same(a, b):
    sa, sb = os.stat(a), os.stat(b)
    if (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino):
        return True
    if os.path.splitext(a)[1].lower() not in TEXT and sa.st_size != sb.st_size:
        return False
    return normalized(a) == normalized(b)


def lines(p):
    return (
        len(common.read_text(p, errors='replace').splitlines())
        if os.path.isfile(p)
        else None
    )


def compare_files(old_dir, new_dir):
    """The files on both sides, and what was added, removed and changed."""
    old, new = files(old_dir), files(new_dir)
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(f for f in old.keys() & new.keys() if not same(old[f], new[f]))
    return old, new, added, removed, changed


def compare_reports(old_dir, new_dir):
    """Report line counts that differ, and the ones that grew."""
    deltas, grew = [], []
    for r in REPORTS:
        a, b = (
            lines(os.path.join(old_dir, '.archive', r)),
            lines(os.path.join(new_dir, '.archive', r)),
        )
        if a != b:
            deltas.append(
                f'{r} {a if a is not None else "-"}->{b if b is not None else "-"}'
            )
            if (b or 0) > (a or 0):
                grew.append(f'.archive/{r} grew from {a or 0} to {b} lines')
    return deltas, grew


def compare_one(s, base, snapshots, what, outdir):
    """One site against its snapshot or candidate: (row, problems), with a row
    of None and the problem when the other side is missing."""
    other = in_dir(base, s) if base else s.base + '.candidate'
    if not os.path.isdir(other):
        print(f'{s.name}: no {what} in {other}, skipped', file=sys.stderr)
        return None, [f'{s.name}: no {what}']
    if snapshots:
        olds, news, old_dir, new_dir = 'snapshot', 'live', other, s.archive
    else:
        olds, news, old_dir, new_dir = 'live', 'candidate', s.archive, other
    old, new, added, removed, changed = compare_files(old_dir, new_dir)
    deltas, grew = compare_reports(old_dir, new_dir)
    problems = [f'{s.name}: {p}' for p in grew]

    def pages(fs):
        return [
            f
            for f in fs
            if not f.startswith('.archive/') and f.endswith(('.html', '.htm'))
        ]

    def rest(fs):
        return [
            f
            for f in fs
            if not f.startswith('.archive/') and not f.endswith(('.html', '.htm'))
        ]

    lost = [f for f in removed if not f.startswith('.archive/')]
    if lost:
        problems.append(f'{s.name}: {len(lost)} files gone, e.g. {lost[0]}')
    detail = os.path.join(outdir, s.name.replace('/', '_') + '.txt')
    with open(detail, 'w', encoding='utf-8') as fh:
        fh.write(f'# {s.name}: {news} {new_dir} vs {olds} {old_dir}\n')
        for title, fs in (
            ('ADDED', added),
            ('REMOVED', removed),
            ('CHANGED', changed),
        ):
            fh.write(f'\n## {title} ({len(fs)})\n' + ''.join(f'{f}\n' for f in fs))
        fh.write('\n## REPORT LINE COUNTS\n' + ''.join(f'{d}\n' for d in deltas))
        fh.write('\n## DIFFS (changed text files, first 60 lines each)\n')
        for f in changed:
            if os.path.splitext(f)[1].lower() not in TEXT or f in IGNORED:
                continue
            a = normalized(old[f]).decode('utf-8', 'replace').splitlines()
            b = normalized(new[f]).decode('utf-8', 'replace').splitlines()
            diff = list(
                difflib.unified_diff(
                    a, b, f'{olds}/{f}', f'{news}/{f}', lineterm='', n=1
                )
            )
            fh.write('\n'.join(diff[:60]) + ('\n...\n' if len(diff) > 60 else '\n'))
    return (
        s.name,
        len(pages(changed)),
        len(pages(added)),
        len(pages(removed)),
        len(rest(changed)) + len(rest(added)) + len(rest(removed)),
        deltas,
    ), problems


def compare(sites, snapshots=None, candidates=None, strict=False):
    """The live archives against a snapshot (old) in `snapshots`, or against
    their candidates (new): in `candidates`, or next to each live archive
    (<archive>.candidate) when candidates is ''."""
    problems, rows = [], []
    base = snapshots or candidates
    outdir = os.path.join(base, 'compare') if base else state_dir('compare')
    os.makedirs(outdir, exist_ok=True)
    what = 'snapshot' if snapshots else 'candidate'
    for s in sites:
        row, found = compare_one(s, base, snapshots, what, outdir)
        problems += found
        if row is not None:
            rows.append(row)
    if not rows:
        print('nothing compared', file=sys.stderr)
        return 1
    w = max(len(r[0]) for r in rows)
    print(f'{"site":<{w}}  pages changed  added  removed  other files  report lines')
    for n, ch, ad, rm, ot, deltas in rows:
        print(
            f'{n:<{w}}  {ch:>13}  {ad:>5}  {rm:>7}  {ot:>11}  {", ".join(deltas) or "-"}'
        )
    print(f'\nDetails and diffs: {outdir}/<host>_<path>.txt')
    if strict and problems:
        print('\nstrict: failed\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    if not rows:
        print('nothing compared', file=sys.stderr)
        return 1
    w = max(len(r[0]) for r in rows)
    print(f'{"site":<{w}}  pages changed  added  removed  other files  report lines')
    for n, ch, ad, rm, ot, deltas in rows:
        print(
            f'{n:<{w}}  {ch:>13}  {ad:>5}  {rm:>7}  {ot:>11}  {", ".join(deltas) or "-"}'
        )
    print(f'\nDetails and diffs: {outdir}/<host>_<path>.txt')
    if strict and problems:
        print('\nstrict: failed\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1


# ------------------------------------------------------------------ inventory


def fixes_dir(config):
    found = os.environ.get('FIXES_DIR')
    if not found and os.path.isfile(os.path.join(config, 'config')):
        for line in common.read_text(
            os.path.join(config, 'config'), errors='strict'
        ).splitlines():
            m = re.match(r'\s*FIXES_DIR=(["\']?)(.*)\1\s*$', line)
            if m:
                found = os.path.expanduser(m.group(2))
    return found or os.path.join(config, 'fixes')


def inventory(sites, config, label=''):
    """Each archive's inventory, read-only; label follows each site's name (' (candidate)')."""
    tool = os.path.join(LIB, 'inventory.py')
    fdir = fixes_dir(config)
    total = {'files': 0, 'excluded': 0, 'pending': 0}
    out = []
    for s in sites:
        fixes = os.path.join(
            fdir, s.host, (s.sub.replace('/', '-') if s.sub else '_root') + '.txt'
        )
        with tempfile.TemporaryDirectory() as reports:
            p = subprocess.run(
                [
                    sys.executable,
                    '-I',
                    tool,
                    '--site',
                    s.archive,
                    '--reports',
                    reports,
                    '--fixes',
                    fixes,
                    '--report-only',
                ],
                capture_output=True,
                text=True,
            )
            if p.returncode:
                print(
                    f'{s.name}{label}: inventory failed: {p.stderr.strip()[:300]}',
                    file=sys.stderr,
                )
                continue
            c = dict(line.split('=', 1) for line in p.stdout.split())
            text = common.read_text(
                os.path.join(reports, 'inventory.txt'), errors='strict'
            )
        total['files'] += int(c['INV_FILES'])
        total['excluded'] += int(c['INV_EXCLUDED'])
        total['pending'] += int(c['INV_PENDING'])
        print(
            f'{s.name}{label}: {c["INV_FILES"]} files, {c["INV_UNREFERENCED"]} linked from no page, '
            f'{c["INV_EXCLUDED"]} would be left out, {c["INV_ALLOWED"]} allowed, {c["INV_PENDING"]} awaiting review'
        )
        if int(c['INV_EXCLUDED']) or int(c['INV_PENDING']):
            body = text.split('\nlinked from no page or stylesheet')[0]
            out.append(f'=== {s.name}{label}   (fix list: {fixes})\n{body}')
    print(
        f'\nall: {total["files"]} files, {total["excluded"]} would be left out, '
        f'{total["pending"]} awaiting review'
    )
    if out:
        print('\n' + '\n\n'.join(out))


# ------------------------------------------------------------------ restore

BLOCK = r'# BEGIN static-archive {path}\n.*?# END static-archive {path}(?:\n|\Z)'


def saved_block(text, path):
    m = re.search(BLOCK.format(path=re.escape(path)), text, re.S)
    return m.group(0) if m else None


def kept_block(site):
    """The hand-edited block nginx has now for SITE's path (build.sh's
    extract_block), or None if there is none. The CLI's check merges it the
    way a deploy does, so the private server serves the site's own rules."""
    snippet = os.path.join(NGINX_DIR, 'snippets', f'static-archive-{site.host}.conf')
    try:
        return saved_block(
            common.read_text(snippet, errors='surrogateescape'), site.path
        )
    except FileNotFoundError:
        return None


def nginx_commands():
    """How restore writes, tests and reloads nginx: the same settings as
    lib/build.sh (SUDO, NGINX_TEST, NGINX_RELOAD), read when called."""
    sudo = shlex.split(os.environ.get('SUDO', 'sudo'))
    test = shlex.split(
        os.environ.get('NGINX_TEST') or ' '.join(sudo + ['nginx', '-t', '-q'])
    )
    reload = shlex.split(
        os.environ.get('NGINX_RELOAD')
        or ' '.join(sudo + ['systemctl', 'reload', 'nginx'])
    )
    return sudo, test, reload


class _Restore:
    """One restore attempt: the block and folder it will switch to, and the
    undo steps that are still available. restore() makes one and runs the
    steps in order; nothing here is carried between attempts."""

    def __init__(self, base, site):
        self.site = site
        self.n, self.live, self.path, self.name = (
            site.name,
            site.archive,
            site.path,
            site.base,
        )
        self.snap = in_dir(base, site)
        self.snippet = os.path.join(
            NGINX_DIR, 'snippets', f'static-archive-{site.host}.conf'
        )
        self.saved = os.path.join(base, os.path.basename(self.snippet))
        self.builds = f'{self.name}.builds'
        self.gen_root = ''
        self.staged = ''
        self.old_block = None
        self.current = ''
        self.block = ''
        self.sudo = self.nginx_test = self.nginx_reload = []

    def prepare(self):
        """Check what the restore needs and build the block; write nothing."""
        import routes

        if not os.path.isdir(self.snap):
            raise common.UsageError(f'no snapshot in {self.snap}')
        self.old_block = (
            saved_block(common.read_text(self.saved, errors='strict'), self.path)
            if os.path.isfile(self.saved)
            else None
        )
        if self.old_block is None:
            print(
                f'{self.n}: no saved nginx block in {self.saved}; the current one is kept',
                file=sys.stderr,
            )
        stamp = time.strftime('%Y%m%d-%H%M%S')
        self.gen_root = os.path.join(self.builds, stamp)
        self.staged = os.path.join(self.gen_root, *self.site.sub.split('/'))
        self.sudo, self.nginx_test, self.nginx_reload = nginx_commands()

        # 1. The block that will serve the snapshot, before anything is written.
        self.current = (
            common.read_text(self.snippet, errors='strict')
            if os.path.isfile(self.snippet)
            else ''
        )
        now = saved_block(self.current, self.path)
        if now is None:
            raise report.Unusable(
                f'{self.n}: {self.snippet} has no block for {self.path} now; nothing changed'
            )
        try:
            r = routes.load(self.snap)
        except report.Unusable as e:
            raise report.Unusable(
                f"{self.n}: cannot restore without the snapshot's routes ({e}); nothing changed"
            ) from e
        htpasswd = os.path.join(NGINX_DIR, f'htpasswd-{self.site.host}')
        if (
            r['protected']
            and subprocess.run(self.sudo + ['test', '-s', htpasswd]).returncode != 0
        ):
            raise report.Unusable(
                f'{self.n}: the snapshot protects {len(r["protected"])} pages and needs {htpasswd}, '
                'which does not exist; nothing changed'
            )
        try:
            self.block = routes.merged_block(
                r,
                self.old_block if self.old_block is not None else now,
                htpasswd,
                self.gen_root,
            )
        except routes.KeptBlock as e:
            raise report.Unusable(
                f'{self.n}: the nginx block for {self.path} cannot serve the snapshot ({e}); nothing changed'
            ) from e
        if os.path.exists(self.gen_root):
            print(
                f'{self.n}: {self.gen_root} exists already; restore again in a second',
                file=sys.stderr,
            )
            return False
        return True

    def write(self, text):
        subprocess.run(
            self.sudo + ['tee', self.snippet],
            input=text.encode(),
            stdout=subprocess.DEVNULL,
            check=True,
        )

    def drop_empty(self, folder):
        while folder.startswith(self.builds + os.sep):
            try:
                os.rmdir(folder)
            except OSError:
                break
            folder = os.path.dirname(folder)
        with contextlib.suppress(OSError):
            os.rmdir(self.builds)

    def give_up(self, msg):
        shutil.rmtree(self.gen_root, ignore_errors=True)
        self.drop_empty(self.gen_root)
        print(f'{self.n}: {msg}; nothing changed', file=sys.stderr)
        return 1

    def stage(self):
        """2. Stage the snapshot in its own folder; nothing serves it yet."""
        try:
            os.makedirs(os.path.dirname(self.staged), exist_ok=True)
            subprocess.run(['cp', '-al', self.snap, self.staged], check=True)
        except (subprocess.CalledProcessError, OSError) as e:
            return self.give_up(f'could not stage the snapshot ({e})')
        return None

    def switch(self):
        """3. The block, written and tested, not yet reloaded: nginx still
        serves what it did."""
        new = re.sub(
            BLOCK.format(path=re.escape(self.path)),
            lambda m: self.block,
            self.current,
            count=1,
            flags=re.S,
        )
        self.write(new)
        if subprocess.run(self.nginx_test).returncode != 0:
            self.write(self.current)
            return self.give_up(
                f'the block for the snapshot fails nginx -t, so the current one was put back; compare '
                f'{self.saved} with {self.snippet} by hand'
            )
        return None

    def reload(self):
        """4. The reload is the switch. The folder that was served stays where
        it is: old workers may still read it. If the reload failed, nginx may
        still have taken it in part, so the staged folder stays too."""
        if subprocess.run(self.nginx_reload).returncode != 0:
            self.write(self.current)
            print(
                f'{self.n}: nginx did not reload, so the current block was put back (reload nginx by hand); '
                f'the snapshot stays in {self.staged}',
                file=sys.stderr,
            )
            return False
        return True

    def record(self):
        """Record the restored folder, or say how to record it by hand."""
        import sites as sitelist

        try:
            sitelist.record(self.site.url, self.site.install, self.staged, 'live')
        except OSError as e:
            print(
                f'{self.n}: nginx serves the snapshot from {self.staged} now, but the list of sites could not be '
                f'updated ({e}). Record it by hand: python3 {LIB}/sites.py record {self.site.url} '
                f'{self.site.install} {self.staged} live',
                file=sys.stderr,
            )
            return False
        return True

    def finish(self):
        print(
            f'{self.n}: snapshot put back in {self.staged}'
            + (
                f'; the folder served before stays in {self.live}'
                if self.live and os.path.isdir(self.live)
                else ''
            )
        )
        print(
            f'{self.n}: nginx block '
            + (
                f'put back as it was in {self.saved}, '
                if self.old_block is not None
                else 'kept, '
            )
            + 'serving the restored folder; nginx reloaded'
        )


def restore(base, site):
    """Put a site's snapshot back, and its nginx block as it was, as one
    change: both, or neither. Like a deploy, it never replaces the folder nginx
    serves. The snapshot goes into a folder of its own,
    <archive name>.builds/<time><path>; the block saved with it (or the current
    one, if none was saved) is switched to that folder and passes nginx -t; and
    the reload is the switch, so the snapshot's files only ever meet the
    snapshot's rules. The block is merged with the snapshot's routes.json like
    a deploy's, so it has the login for every page the snapshot protects; a
    snapshot without a readable routes.json, or a block that could serve a
    protected page open, is refused. If a step fails, what was done is undone:
    the folder and block nginx serves end as they were. The folder that was
    served stays where it is (nginx's old workers may still read it; a later
    deploy removes it once nginx is done with it), and the list of sites
    records the restored one."""
    r = _Restore(base, site)
    if not r.prepare():
        return 1
    for step in (r.stage, r.switch):
        code = step()
        if code is not None:
            return code
    if not r.reload() or not r.record():
        return 1
    r.finish()
