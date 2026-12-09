#!/usr/bin/env python3
"""lib/serve.py: serve an archive the way nginx or Apache will publish it,
privately, for as long as a check needs it.

  lib/serve.py ARCHIVE [--kept BLOCKFILE] [--nginx PATH]
  lib/serve.py ARCHIVE --apache [--apache-path PATH]


A candidate, or a built archive nginx doesn't serve, can't be looked at in a
browser as the public would see it: a plain static server gets plain
permalinks (/2015/?page_id=5), Query Loop pagination, redirects, the login on
protected pages and the denial of .archive/ wrong. So it is served by an nginx
of its own: started as the user who runs it (no root, no sudo), listening on
a free loopback port, with the same block a deploy would publish (lib/routes.py
block, made from the archive's .archive/routes.json; with --kept, the
hand-edited block nginx has now, merged as a deploy merges it). Nothing outside
a private temporary folder (0700) is written, and the archive is only read.

The temporary folder holds the configuration, the logs, nginx's temporary
files, and the block's root: a folder in which the archive's URL path
(/2015/) is a link to the archive, so the block serves the archive's own files
under the same path as in production. Protected pages are behind a login made
for the run (a random password, in an htpasswd of the run's own); a kept
block's auth_basic_user_file lines point at it too, since the real one is
the server's.

serve_apache() is the same for Apache: it reads the archive's routes.json and
serves a temporary stand-in folder holding the archive's entries as links and
the .htaccess lib/routes.py makes from those routes, so the archive is only
read. It needs Apache 2.4 with mod_rewrite, mod_alias, mod_auth_basic,
mod_authn_file and mod_authz_user (the mpm is picked from the build).

Run as a script, it prints the address and the run's login and serves until
interrupted, for a person to look at the pages; `check` will use serve() for
the same thing. Needs nginx (any version since 1.19.5, for -e); exit 2 if it
isn't there.
"""

import argparse
import base64
import contextlib
import hashlib
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(
    0, os.path.dirname(os.path.realpath(__file__))
)  # run with python3 -I too
import common  # noqa: E402
import report  # noqa: E402
import routes  # noqa: E402

USER = 'check'  # the login made for one run
SERVED = 'served'  # the block's root, inside the run's folder
STARTUP = 10  # seconds nginx has to start answering


class Unservable(Exception):
    """The archive can't be served (no nginx, no routes.json, a block nginx refuses)."""


def find_nginx(given=None):
    for c in (
        [given]
        if given
        else [shutil.which('nginx'), '/usr/sbin/nginx', '/usr/local/sbin/nginx']
    ):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise Unservable(
        f'{given} is not an nginx that can be run'
        if given
        else 'nginx is not installed (on Debian or Ubuntu: sudo apt install nginx; '
        'the service need not be running)'
    )


def find_apache(given=None):
    for c in (
        [given]
        if given
        else [
            shutil.which('apache2'),
            '/usr/sbin/apache2',
            shutil.which('httpd'),
            '/usr/sbin/httpd',
            '/usr/local/apache2/bin/httpd',
        ]
    ):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise Unservable(
        f'{given} is not an Apache that can be run'
        if given
        else 'Apache is not installed (on Debian or Ubuntu: sudo apt install apache2; '
        'the service need not be running)'
    )


APACHE_MODULES = (
    'authn_core',
    'authz_core',
    'authz_user',
    'auth_basic',
    'authn_file',
    'rewrite',
    'alias',
    'dir',
    'mime',
    'unixd',
)


def apache_module_dir(apache):
    """Where Apache keeps its loadable modules, found from its compile-time
    root and the usual places; None if none has mod_rewrite.so."""
    roots = []
    try:
        p = subprocess.run(
            [apache, '-V', '-f', os.devnull],
            capture_output=True,
            text=True,
            timeout=10,
        )
        v = p.stdout + p.stderr
    except (OSError, subprocess.SubprocessError):
        v = ''
    m = re.search(r'-D HTTPD_ROOT="([^"]+)"', v)
    if m:
        roots.append(os.path.join(m.group(1), 'modules'))
    bindir = os.path.dirname(os.path.realpath(apache))
    for base in (bindir, os.path.dirname(bindir)):
        roots += [
            os.path.join(base, 'modules'),
            os.path.join(base, 'lib', 'apache2', 'modules'),
        ]
    roots += [
        '/usr/lib/apache2/modules',
        '/usr/lib64/httpd/modules',
        '/usr/lib/httpd/modules',
        '/usr/local/apache2/modules',
    ]
    for d in roots:
        if os.path.isfile(os.path.join(d, 'mod_rewrite.so')):
            return d
    return None


def apache_modules(apache):
    """The LoadModule lines the private Apache needs, skipping modules its
    build already contains. Unservable if one is missing."""
    try:
        compiled = subprocess.run(
            [apache, '-l'], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise Unservable(f'{apache} cannot list its modules: {e}') from None
    builtin = set(re.findall(r'mod_([a-z0-9_]+)\.c', compiled))
    moddir = apache_module_dir(apache)
    if not moddir:
        raise Unservable(f'{apache} has no modules folder with mod_rewrite.so')
    lines = []
    for name in ('mpm_event', 'mpm_prefork', 'mpm_worker'):
        if name in builtin:
            break
        path = os.path.join(moddir, f'mod_{name}.so')
        if os.path.isfile(path):
            lines.append(f'LoadModule {name}_module {path}')
            break
    else:
        raise Unservable(f'{apache} has no mpm module in {moddir}')
    for name in APACHE_MODULES:
        if name in builtin:
            continue
        path = os.path.join(moddir, f'mod_{name}.so')
        if not os.path.isfile(path) and name == 'unixd':
            continue  # only a build that keeps it out of the core needs it
        if not os.path.isfile(path):
            raise Unservable(
                f'{apache} needs mod_{name}.so, and {moddir} has none '
                '(on Debian or Ubuntu: sudo apt install apache2)'
            )
        lines.append(f'LoadModule {name}_module {path}')
    return lines


def mime_types(nginx):
    """The mime.types next to the nginx's own configuration, so files get the
    types they get in production; None if there is none."""
    try:
        v = subprocess.run(
            [nginx, '-V'], capture_output=True, text=True, timeout=10
        ).stderr
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'--conf-path=(\S+)', v)
    for d in ([os.path.dirname(m.group(1))] if m else []) + [
        '/etc/nginx',
        '/usr/local/etc/nginx',
    ]:
        if os.path.isfile(os.path.join(d, 'mime.types')):
            return os.path.join(d, 'mime.types')
    return None


def htpasswd_line(user, password):
    """An htpasswd line nginx reads ({SSHA}), from the standard library alone."""
    salt = secrets.token_bytes(8)
    digest = hashlib.sha1(password.encode() + salt).digest()
    return f'{user}:{{SSHA}}{base64.b64encode(digest + salt).decode()}\n'


def apache_htpasswd_line(user, password):
    """An htpasswd line Apache's mod_authn_file reads ({SHA}), from the
    standard library alone. Unsalted, but the login lives only for one run."""
    digest = hashlib.sha1(password.encode()).digest()
    return f'{user}:{{SHA}}{base64.b64encode(digest).decode()}\n'


AUTH_FILE = re.compile(r'(\s*auth_basic_user_file\s+)[^;]+;')


def own_logins(block, htpasswd):
    """The block with every auth_basic_user_file naming the run's htpasswd:
    the login stays where it is, with a password the run knows."""
    out = []
    for line in block.split('\n'):
        c = routes.code(line)
        m = AUTH_FILE.match(c)
        out.append(m.group(1) + htpasswd + ';' + line[m.end() :] if m else line)
    return '\n'.join(out)


def die_with_parent():
    """In the child, before nginx starts: on Linux, nginx gets SIGTERM when the
    process that started it dies, however it dies (a kill -9 included), so no
    private nginx outlives its run. Elsewhere the with block's cleanup has to do."""
    try:
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def config(work, port, block, mime):
    """nginx.conf for a run: everything nginx writes is in WORK; one server on
    a loopback port, with the archive's block and nothing else (other paths
    are 404)."""

    def q(*p):
        return '"' + os.path.join(work, *p) + '"'

    types = (
        f'include "{mime}";'
        if mime
        else 'types { text/html html; text/css css; application/javascript js; }'
    )
    indented = '\n'.join(
        ('        ' + line) if line else line for line in block.rstrip('\n').split('\n')
    )
    return f"""# Written by wp-static-archive lib/serve.py for one run; removed after it.
worker_processes 1;
pid {q('nginx.pid')};
error_log {q('error.log')} warn;
daemon off;
events {{ worker_connections 256; }}
http {{
    {types}
    default_type application/octet-stream;
    sendfile on;
    access_log {q('access.log')};
    client_body_temp_path {q('temp', 'body')};
    proxy_temp_path {q('temp', 'proxy')};
    fastcgi_temp_path {q('temp', 'fastcgi')};
    uwsgi_temp_path {q('temp', 'uwsgi')};
    scgi_temp_path {q('temp', 'scgi')};
    server {{
        listen 127.0.0.1:{port};
        server_name localhost;
        root {q('empty')};
{indented}
    }}
}}
"""


def apache_mime_types(work):
    """A TypesConfig inside WORK: the system's mime.types when there is one,
    otherwise a small one with the types an archive needs."""
    for system in (
        '/etc/mime.types',
        '/etc/apache2/mime.types',
        '/etc/httpd/conf/mime.types',
    ):
        if os.path.isfile(system):
            return system
    path = os.path.join(work, 'mime.types')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(
            'text/html html htm\n'
            'text/css css\n'
            'application/javascript js\n'
            'application/json json\n'
            'image/png png\n'
            'image/jpeg jpg jpeg\n'
            'image/gif gif\n'
            'image/svg+xml svg\n'
            'video/mp4 mp4\n'
            'text/plain txt\n'
            'application/xml xml\n'
        )
    return path


def apache_config(work, port, modules, mime):
    """httpd.conf for a run: everything Apache writes is in WORK; one server
    on a loopback port, serving WORK/served and nothing else."""

    def q(*p):
        return '"' + os.path.join(work, *p) + '"'

    loads = '\n'.join(modules)
    return f"""# Written by wp-static-archive lib/serve.py for one run; removed after it.
ServerRoot {q()}
Mutex file:{os.path.join(work, 'lock')} default
PidFile {q('httpd.pid')}
Listen 127.0.0.1:{port}
{loads}
User #{os.getuid()}
Group #{os.getgid()}
ServerName localhost
ErrorLog {q('error.log')}
LogLevel warn
DocumentRoot {q(SERVED)}
<Directory {q(SERVED)}>
    AllowOverride All
    Options FollowSymLinks
    Require all granted
</Directory>
TypesConfig "{mime}"
"""


class Served:
    """A running private nginx: url (http://127.0.0.1:PORT/2015/), path, and
    the run's login (user, password) for protected pages.

    Those four are all `check` may use: it loads pages over HTTP and never
    depends on which server answers. process and work are nginx's, for this
    script and the tests. Serving with another server (roadmap, "Later")
    means a serve() of its own that yields the same four."""

    def __init__(self, url, path, user, password, work, process):
        self.url, self.path, self.user, self.password = url, path, user, password
        self.work, self.process = work, process

    def log(self):
        """nginx's error log so far (the run's own)."""
        return read(self.work, 'error.log')


def answers(url, expect, deadline, process):
    """Wait until nginx answers url with expect (the block's generation line),
    or it exits, or the deadline passes."""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.read().decode() == expect:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.05)
    return False


def apache_answers(url, index, deadline, process):
    """Wait until Apache answers URL with index.html's bytes, or it exits, or
    the deadline passes. The bytes prove it serves this run's archive."""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200 and (index is None or r.read() == index):
                    return True
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            pass
        time.sleep(0.05)
    return False


@contextlib.contextmanager
def serve(archive, kept=None, nginx=None):
    """Serve ARCHIVE with a private nginx for the length of the with block;
    yields a Served. KEPT: the text of the hand-edited block nginx has now
    for the archive's path, merged as a deploy would (routes.KeptBlock if it
    can't be). Unservable if nginx is missing or refuses the configuration."""
    nginx = find_nginx(nginx)
    archive = os.path.abspath(archive)
    try:
        r = routes.load(archive)
    except report.Unusable as e:
        raise Unservable(str(e)) from None
    path = r['path']
    if not re.fullmatch(r'/([^/]+/)*', path) or '/../' in path or '/./' in path:
        raise Unservable(
            f'{archive}/.archive/routes.json has a path nginx would not serve: {path!r}'
        )
    work = tempfile.mkdtemp(prefix='wp-static-archive-serve-')  # 0700
    process = None
    try:
        for d in ('empty', 'temp', SERVED):
            os.mkdir(os.path.join(work, d))
        root = os.path.join(work, SERVED)
        if path == '/':
            os.rmdir(root)
            os.symlink(archive, root)
        else:
            link = os.path.join(root, *path.strip('/').split('/'))
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(archive, link)
        password = secrets.token_urlsafe(18)
        htpasswd = os.path.join(work, 'htpasswd')
        with open(htpasswd, 'w', encoding='utf-8') as fh:
            fh.write(htpasswd_line(USER, password))
        if kept is None:
            block = routes.new_block(r, root, htpasswd, archive)
        else:
            block = own_logins(
                routes.merged_block(
                    r, kept if kept.endswith('\n') else kept + '\n', htpasswd, root
                ),
                htpasswd,
            )
        conf = os.path.join(work, 'nginx.conf')
        args = ['-p', work + '/', '-c', conf, '-e', os.path.join(work, 'error.log')]
        mime = mime_types(nginx)
        failed = ''
        for _ in range(5):  # another program may take the free port first
            port = free_port()
            with open(conf, 'w', encoding='utf-8') as fh:
                fh.write(config(work, port, block, mime))
            t = subprocess.run(
                [nginx, '-t', '-q', *args], capture_output=True, text=True
            )
            if t.returncode:
                raise Unservable(
                    'nginx refuses the configuration for the archive:\n'
                    + (t.stderr or t.stdout).strip()
                )
            with open(os.path.join(work, 'stderr.log'), 'ab') as err:
                process = subprocess.Popen(
                    [nginx, *args],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err,
                    preexec_fn=die_with_parent if sys.platform == 'linux' else None,
                )
            url = f'http://127.0.0.1:{port}{path}'
            if answers(
                url + routes.GENERATION, SERVED, time.monotonic() + STARTUP, process
            ):
                break
            stop(process)
            process = None
            failed = read(work, 'stderr.log') + read(work, 'error.log')
            if 'in use' not in failed:
                break
        else:
            failed = failed or 'no free port'
        if not process:
            raise Unservable(
                'the private nginx did not start: ' + (failed.strip() or 'no answer')
            )
        yield Served(url, path, USER, password, work, process)
    finally:
        if process:
            stop(process)
        shutil.rmtree(work, ignore_errors=True)


@contextlib.contextmanager
def serve_apache(archive, apache=None):
    """Serve ARCHIVE with a private Apache for the length of the with block;
    yields a Served. The server gets the .htaccess lib/routes.py apache makes
    from the archive's routes.json, in a temporary stand-in for the archive
    folder: the archive is only read. Unservable if Apache is missing, a
    module is missing, or it refuses the configuration."""
    apache = find_apache(apache)
    archive = os.path.abspath(archive)
    try:
        r = routes.load(archive)
    except report.Unusable as e:
        raise Unservable(str(e).replace('nginx block', 'Apache rules')) from None
    path = r['path']
    if not re.fullmatch(r'/([^/]+/)*', path) or '/../' in path or '/./' in path:
        raise Unservable(
            f'{archive}/.archive/routes.json has a path Apache would not serve: {path!r}'
        )
    modules = apache_modules(apache)
    work = tempfile.mkdtemp(prefix='wp-static-archive-apache-')  # 0700
    process = None
    try:
        os.mkdir(os.path.join(work, 'lock'))
        root = os.path.join(work, SERVED)
        folder = (
            root if path == '/' else os.path.join(root, *path.strip('/').split('/'))
        )
        os.makedirs(folder)
        for name in os.listdir(archive):
            if name != '.htaccess':  # the run writes the archive's own config
                os.symlink(os.path.join(archive, name), os.path.join(folder, name))
        password = secrets.token_urlsafe(18)
        htpasswd = os.path.join(work, 'htpasswd')
        with open(htpasswd, 'w', encoding='utf-8') as fh:
            fh.write(apache_htpasswd_line(USER, password))
        with open(os.path.join(folder, '.htaccess'), 'w', encoding='utf-8') as fh:
            fh.write(routes.apache_rules(r, htpasswd))
        conf = os.path.join(work, 'httpd.conf')
        mime = apache_mime_types(work)
        with open(os.path.join(archive, 'index.html'), 'rb') as fh:
            index = fh.read()
        failed = ''
        for _ in range(5):  # another program may take the free port first
            port = free_port()
            with open(conf, 'w', encoding='utf-8') as fh:
                fh.write(apache_config(work, port, modules, mime))
            t = subprocess.run(
                [apache, '-t', '-f', conf], capture_output=True, text=True
            )
            if t.returncode:
                raise Unservable(
                    'Apache refuses the configuration for the archive:\n'
                    + (t.stderr or t.stdout).strip()
                )
            with open(os.path.join(work, 'stderr.log'), 'ab') as err:
                process = subprocess.Popen(
                    [apache, '-f', conf, '-DFOREGROUND'],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err,
                    preexec_fn=die_with_parent if sys.platform == 'linux' else None,
                )
            url = f'http://127.0.0.1:{port}{path}'
            if apache_answers(url, index, time.monotonic() + STARTUP, process):
                break
            stop(process)
            process = None
            failed = read(work, 'stderr.log') + read(work, 'error.log')
            if 'in use' not in failed and 'Address already in use' not in failed:
                break
        else:
            failed = failed or 'no free port'
        if not process:
            raise Unservable(
                'the private Apache did not start: ' + (failed.strip() or 'no answer')
            )
        yield Served(url, path, USER, password, work, process)
    finally:
        if process:
            stop(process)
        shutil.rmtree(work, ignore_errors=True)


def read(work, name):
    try:
        return common.read_text(os.path.join(work, name), errors='replace')
    except OSError:
        return ''


def stop(process):
    """Stop nginx (fast shutdown: SIGTERM), killing it if it takes too long."""
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Serve an archive privately, as nginx or Apache will publish it.'
    )
    ap.add_argument('archive', help='the archive folder (the one holding .archive/)')
    ap.add_argument(
        '--kept',
        metavar='BLOCKFILE',
        help="the block nginx has now for the archive's path",
    )
    ap.add_argument('--nginx', help='the nginx to run (default: the one on PATH)')
    ap.add_argument(
        '--apache', action='store_true', help='serve with Apache, not nginx'
    )
    ap.add_argument(
        '--apache-path', help='the Apache to run (default: the one on PATH)'
    )
    a = ap.parse_args(argv)
    if a.apache and a.kept:
        ap.error('--kept is an nginx block; Apache is served from routes.json')
    kept = (
        open(a.kept, encoding='utf-8', errors='surrogateescape').read()
        if a.kept
        else None
    )

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    # kill, a closed terminal, or Ctrl-C: all stop nginx and remove the run's folder
    for sig in (signal.SIGTERM, getattr(signal, 'SIGHUP', None)):
        if sig:
            signal.signal(sig, interrupted)
    try:
        served = (
            serve_apache(a.archive, apache=a.apache_path)
            if a.apache
            else serve(a.archive, kept=kept, nginx=a.nginx)
        )
        with served as s:
            server = 'Apache' if a.apache else 'nginx'
            print(
                f'{s.url}\nprotected pages: user {s.user}, password {s.password}\n'
                f'{server.lower()} logs: {s.work}\nServing until interrupted (Ctrl-C).',
                flush=True,
            )
            try:
                s.process.wait()
                print(f'{server} stopped:\n' + s.log(), file=sys.stderr)
                return 1
            except KeyboardInterrupt:
                return 0
    except Unservable as e:
        print(e, file=sys.stderr)
        return 2
    except routes.KeptBlock as e:
        print(
            f"the kept block can't be served as a deploy would publish it: {e}",
            file=sys.stderr,
        )
        return 3


if __name__ == '__main__':
    sys.exit(main())
