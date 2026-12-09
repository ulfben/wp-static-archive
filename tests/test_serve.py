"""lib/serve.py: an archive served by a private nginx behaves as the published
one will. The tests that start nginx are skipped where there is none, except
where WP_STATIC_ARCHIVE_TEST_NGINX=1 (GitHub Actions) or the browser job's
WP_STATIC_ARCHIVE_REQUIRE_BROWSER=1 says it must be there, and fail if it is not.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from tests.test_links import ROOT

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import serve  # noqa: E402

KEPT_AUTH = '/etc/nginx/htpasswd-example.org'


def nginx_here():
    try:
        serve.find_nginx()
        return os.name == 'posix'
    except serve.Unservable:
        return False


NEED_NGINX = (
    os.environ.get('WP_STATIC_ARCHIVE_TEST_NGINX') == '1'
    or os.environ.get('WP_STATIC_ARCHIVE_REQUIRE_BROWSER') == '1'
)


def apache_here():
    try:
        serve.find_apache()
        return os.name == 'posix'
    except serve.Unservable:
        return False


NEED_APACHE = os.environ.get('WP_STATIC_ARCHIVE_TEST_APACHE') == '1'


class Pieces(unittest.TestCase):
    def test_htpasswd_line_is_salted_sha1(self):
        user, rest = serve.htpasswd_line('check', 'secret').rstrip('\n').split(':', 1)
        self.assertEqual(user, 'check')
        self.assertTrue(rest.startswith('{SSHA}'))
        raw = base64.b64decode(rest[len('{SSHA}') :])
        digest, salt = raw[:20], raw[20:]
        self.assertEqual(hashlib.sha1(b'secret' + salt).digest(), digest)
        self.assertNotEqual(
            serve.htpasswd_line('check', 'secret'),
            serve.htpasswd_line('check', 'secret'),
        )

    def test_apache_htpasswd_line_is_sha1(self):
        user, rest = (
            serve.apache_htpasswd_line('check', 'secret').rstrip('\n').split(':', 1)
        )
        self.assertEqual(user, 'check')
        self.assertTrue(rest.startswith('{SHA}'))
        self.assertEqual(
            base64.b64decode(rest[len('{SHA}') :]), hashlib.sha1(b'secret').digest()
        )

    def test_own_logins_points_every_login_at_the_runs_file(self):
        block = (
            'location ^~ /2010/a/ {\n'
            f'    auth_basic_user_file {KEPT_AUTH};   # the real one\n'
            f'    # auth_basic_user_file {KEPT_AUTH};\n'
            '}'
        )
        out = serve.own_logins(block, '/run/htpasswd')
        self.assertIn('    auth_basic_user_file /run/htpasswd;   # the real one', out)
        self.assertIn(f'    # auth_basic_user_file {KEPT_AUTH};', out)

    def test_config_listens_on_loopback_and_writes_only_in_its_folder(self):
        conf = serve.config('/run/x', 8123, 'location ^~ /2010/ {\n}\n', None)
        self.assertIn('listen 127.0.0.1:8123;', conf)
        self.assertIn('        location ^~ /2010/ {', conf)
        for directive in ('pid', 'error_log', 'access_log', 'client_body_temp_path'):
            line = next(
                l for l in conf.split('\n') if l.strip().startswith(directive + ' ')
            )
            self.assertIn('"/run/x', line)
        self.assertNotIn('user ', conf)

    def test_apache_config_listens_on_loopback_and_writes_only_in_its_folder(self):
        conf = serve.apache_config(
            '/run/x',
            8123,
            ['LoadModule rewrite_module /usr/lib/apache2/modules/mod_rewrite.so'],
            '/etc/mime.types',
        )
        self.assertIn('Listen 127.0.0.1:8123', conf)
        self.assertIn('LoadModule rewrite_module', conf)
        self.assertIn(f'User #{os.getuid()}', conf)
        self.assertIn(f'Group #{os.getgid()}', conf)
        for directive in ('ServerRoot', 'PidFile', 'ErrorLog', 'DocumentRoot'):
            line = next(l for l in conf.split('\n') if l.startswith(directive + ' '))
            self.assertIn('"/run/x', line)


def write_archive(dest, path='/2010/', protected=('/2010/secret/',)):
    files = {
        'index.html': 'front page',
        'index.html@page_id=5.html': 'page five',
        'sub/index.html': 'sub page',
        'secret/index.html': 'protected page',
        'new/index.html': 'new page',
        'style.css': 'body {}',
        'x.php': '<?php echo 1;',
        '.archive/report.json': json.dumps({'install': '/var/www/example.org/2010'}),
        '.archive/routes.json': json.dumps(
            {
                'schema_version': 1,
                'path': path,
                'deny': ['dotfiles', 'php'],
                'plain_permalinks': True,
                'query_loop_pagination': False,
                'flash_to_mp4': False,
                'redirects': [
                    {
                        'from': path + 'old/',
                        'to': 'https://example.org' + path + 'new/',
                        'code': 301,
                        'source': 'moved',
                    }
                ],
                'protected': list(protected),
            }
        ),
    }
    for name, text in files.items():
        p = Path(dest) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8')


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def get(url, login=None):
    """(status, body, Location) without following redirects."""
    req = urllib.request.Request(url)
    if login:
        req.add_header(
            'Authorization',
            'Basic ' + base64.b64encode(':'.join(login).encode()).decode(),
        )
    try:
        with urllib.request.build_opener(NoRedirects).open(req, timeout=10) as r:
            return (
                r.status,
                r.read().decode(),
                r.headers.get('Location'),
                r.headers.get('Content-Type'),
            )
    except urllib.error.HTTPError as e:
        with e:
            return e.code, '', e.headers.get('Location'), e.headers.get('Content-Type')


@unittest.skipUnless(nginx_here() or NEED_NGINX, 'needs nginx (POSIX)')
class Served(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # A candidate's folder isn't named after its path: the run's link makes it /2010/.
        self.archive = Path(temporary.name) / '2010.candidate'
        write_archive(self.archive)

    def test_serves_as_the_published_block_would(self):
        with serve.serve(self.archive) as s:
            base = s.url
            self.assertRegex(base, r'^http://127\.0\.0\.1:\d+/2010/$')
            self.assertEqual(get(base)[:2], (200, 'front page'))
            self.assertEqual(get(base + '?page_id=5')[:2], (200, 'page five'))
            self.assertEqual(get(base + 'sub/')[:2], (200, 'sub page'))
            status, _, location, _ = get(base + 'sub')
            self.assertEqual(status, 301)
            self.assertTrue(location.endswith('/2010/sub/'), location)
            self.assertEqual(get(base + 'style.css')[3], 'text/css')
            self.assertEqual(get(base + '.archive/report.json')[0], 403)
            self.assertEqual(get(base + 'x.php')[0], 404)
            self.assertEqual(get(base + 'missing/')[0], 404)
            self.assertEqual(get(base.replace('/2010/', '/other/'))[0], 404)
            self.assertEqual(
                get(base + 'old/')[:3:2], (301, 'https://example.org/2010/new/')
            )
            self.assertEqual(get(base + 'secret/')[0], 401)
            self.assertEqual(get(base + 'secret/', ('check', 'wrong'))[0], 401)
            self.assertEqual(
                get(base + 'secret/', (s.user, s.password))[:2], (200, 'protected page')
            )
            work, process = s.work, s.process
        self.assertIsNotNone(process.poll(), 'nginx still running')
        self.assertFalse(os.path.exists(work))
        self.assertTrue(
            (self.archive / 'index.html').exists(), 'the archive was touched'
        )

    def test_the_kept_block_with_hand_edits_and_the_runs_login(self):
        kept = (
            '# BEGIN static-archive /2010/\n'
            'location ^~ /2010/ {\n'
            '    root /var/www/example.org/static.builds/20260101-000000;\n'
            '    index index.html;\n'
            '    try_files $uri $uri/ =404;\n'
            '    location ~ /\\.    { deny all; }\n'
            '    location = /2010/gone/ { return 410; }    # a hand edit\n'
            '    location ^~ /2010/secret/ {\n'
            '        auth_basic "Archive";\n'
            f'        auth_basic_user_file {KEPT_AUTH};\n'
            '    }\n'
            '}\n'
            '# END static-archive /2010/\n'
        )
        with serve.serve(self.archive, kept=kept) as s:
            self.assertEqual(get(s.url + 'gone/')[0], 410)
            self.assertEqual(get(s.url + 'secret/')[0], 401)
            self.assertEqual(
                get(s.url + 'secret/', (s.user, s.password))[:2],
                (200, 'protected page'),
            )
            self.assertEqual(
                get(s.url + 'old/')[0], 301, 'the rules the kept block lacks are added'
            )

    def test_a_root_archive(self):
        root = self.archive.parent / 'root'
        write_archive(root, path='/', protected=())
        with serve.serve(root) as s:
            self.assertRegex(s.url, r'^http://127\.0\.0\.1:\d+/$')
            self.assertEqual(get(s.url)[:2], (200, 'front page'))
            self.assertEqual(get(s.url + '?page_id=5')[:2], (200, 'page five'))

    def test_refusals(self):
        (self.archive / '.archive' / 'routes.json').write_text(
            '{"schema_version": 2}', encoding='utf-8'
        )
        with self.assertRaisesRegex(serve.Unservable, 'schema_version'):
            with serve.serve(self.archive):
                pass
        bad = self.archive.parent / 'bad'
        write_archive(bad, path='/../etc/')
        with self.assertRaisesRegex(serve.Unservable, 'path nginx would not serve'):
            with serve.serve(bad):
                pass
        with self.assertRaisesRegex(serve.Unservable, 'not an nginx'):
            with serve.serve(self.archive, nginx=str(self.archive / 'nope')):
                pass

    def test_a_kept_block_that_exposes_a_protected_page_is_refused(self):
        import routes

        kept_open = (
            'location ^~ /2010/ {\n    root /x;\n    location ^~ /2010/secret/ { }\n}\n'
        )
        with self.assertRaisesRegex(routes.KeptBlock, "without the archive's login"):
            with serve.serve(self.archive, kept=kept_open):
                pass

    def script(self):
        """lib/serve.py run as a person runs it: (process, url, run folder, nginx's pid)."""
        p = subprocess.Popen(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'serve.py'),
                str(self.archive),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.addCleanup(lambda: p.poll() is None and p.kill())
        lines = {}
        reader = threading.Thread(
            target=lambda: lines.update(
                (k, p.stdout.readline().strip()) for k in ('url', 'login', 'logs')
            ),
            daemon=True,
        )
        reader.start()
        reader.join(
            serve.STARTUP + 10
        )  # never wait for ever on a line that doesn't come
        self.assertEqual(len(lines), 3, f'lib/serve.py printed only {lines}')
        url, work = lines['url'], lines['logs'].split('nginx logs: ', 1)[1]
        pid = int(Path(work, 'nginx.pid').read_text())
        self.assertEqual(get(url)[:2], (200, 'front page'))
        return p, url, work, pid

    def gone(self, pid, seconds=10):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_the_script_cleans_up_when_stopped(self):
        p, url, work, pid = self.script()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=20), 0)
        p.stdout.close()

        self.assertTrue(self.gone(pid), 'nginx outlived the run')
        self.assertFalse(os.path.exists(work))

    @unittest.skipUnless(
        sys.platform == 'linux', 'the parent-death signal is Linux only'
    )
    def test_nginx_does_not_outlive_a_killed_run(self):
        p, url, work, pid = self.script()
        p.kill()
        p.wait()
        p.stdout.close()

        self.addCleanup(shutil.rmtree, work, True)  # nothing could remove it
        self.assertTrue(self.gone(pid), 'nginx outlived the run')


@unittest.skipUnless(apache_here() or NEED_APACHE, 'needs Apache (POSIX)')
class ServedByApache(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.archive = Path(temporary.name) / '2010.candidate'
        write_archive(self.archive)

    def test_serves_as_the_published_rules_would(self):
        with serve.serve_apache(self.archive) as s:
            base = s.url
            self.assertRegex(base, r'^http://127\.0\.0\.1:\d+/2010/$')
            self.assertEqual(get(base)[:2], (200, 'front page'))
            self.assertEqual(get(base + '?page_id=5')[:2], (200, 'page five'))
            self.assertEqual(get(base + 'sub/')[:2], (200, 'sub page'))
            status, _, location, _ = get(base + 'sub')
            self.assertEqual(status, 301)
            self.assertTrue(location.endswith('/2010/sub/'), location)
            self.assertEqual(get(base + 'style.css')[3], 'text/css')
            self.assertEqual(get(base + '.archive/report.json')[0], 403)
            self.assertEqual(get(base + 'x.php')[0], 404)
            self.assertEqual(get(base + 'missing/')[0], 404)
            self.assertEqual(
                get(base + 'old/')[:3:2], (301, 'https://example.org/2010/new/')
            )
            self.assertEqual(get(base + 'secret/')[0], 401)
            self.assertEqual(get(base + 'secret/', ('check', 'wrong'))[0], 401)
            self.assertEqual(
                get(base + 'secret/', (s.user, s.password))[:2], (200, 'protected page')
            )
            work, process = s.work, s.process
        self.assertIsNotNone(process.poll(), 'Apache still running')
        self.assertFalse(os.path.exists(work))
        self.assertTrue(
            (self.archive / 'index.html').exists(), 'the archive was touched'
        )

    def test_query_loop_and_flash(self):
        routes = self.archive / '.archive' / 'routes.json'
        r = json.loads(routes.read_text(encoding='utf-8'))
        r['query_loop_pagination'] = True
        r['flash_to_mp4'] = True
        routes.write_text(json.dumps(r), encoding='utf-8')
        (self.archive / 'news').mkdir()
        (self.archive / 'news' / 'index.html@query-15-page=2.html').write_text(
            'page two', encoding='utf-8'
        )
        (self.archive / 'movie.mp4').write_text('mp4', encoding='utf-8')
        with serve.serve_apache(self.archive) as s:
            self.assertEqual(
                get(s.url + 'news/?query-15-page=2')[:2], (200, 'page two')
            )
            status, _, location, _ = get(s.url + 'movie.flv')
            self.assertEqual(status, 301)
            self.assertTrue(location.endswith('/2010/movie.mp4'), location)

    def test_a_root_archive(self):
        root = self.archive.parent / 'root'
        write_archive(root, path='/', protected=())
        with serve.serve_apache(root) as s:
            self.assertRegex(s.url, r'^http://127\.0\.0\.1:\d+/$')
            self.assertEqual(get(s.url)[:2], (200, 'front page'))
            self.assertEqual(get(s.url + '?page_id=5')[:2], (200, 'page five'))

    def test_refusals(self):
        (self.archive / '.archive' / 'routes.json').write_text(
            '{"schema_version": 2}', encoding='utf-8'
        )
        with self.assertRaisesRegex(serve.Unservable, 'schema_version'):
            with serve.serve_apache(self.archive):
                pass
        bad = self.archive.parent / 'bad'
        write_archive(bad, path='/../etc/')
        with self.assertRaisesRegex(serve.Unservable, 'path Apache would not serve'):
            with serve.serve_apache(bad):
                pass
        with self.assertRaisesRegex(serve.Unservable, 'not an Apache'):
            with serve.serve_apache(self.archive, apache=str(self.archive / 'nope')):
                pass


if __name__ == '__main__':
    unittest.main()
