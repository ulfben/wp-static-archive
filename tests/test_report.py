"""lib/report.py, the one deploy verdict, and lib/ownsite.py, which keeps the
rebuild token on the site's own host."""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import ownsite  # noqa: E402
import report  # noqa: E402

from tests.archive_fixture import NO_UNIX_MODES  # noqa: E402

URL = 'https://example.org/2015/'


class Verdict(unittest.TestCase):
    def test_ready_with_warnings(self):
        v = report.verdict({'missing': 2, 'random_order': 1}, ['x'], [])
        self.assertTrue(v['ready'], v)
        self.assertEqual(len(v['warnings']), 3)

    def test_missing_posts_refuse_unless_allowed(self):
        self.assertFalse(report.verdict({'unpublished': 1}, [], [])['ready'])
        self.assertTrue(
            report.verdict({'unpublished': 1}, [], [], allow_missing=True)['ready']
        )

    def test_files_pending_review_refuse(self):
        v = report.verdict({}, [], ['wp-content/uploads/a.csv'])
        self.assertFalse(v['ready'])
        self.assertTrue(v['review'][0].startswith('wp-content/uploads/a.csv: '), v)


class Archive(unittest.TestCase):
    """An archive folder with a report written the way lib/build.sh writes it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='wsa-report-')
        os.makedirs(os.path.join(self.dir, '.archive'))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, name, text):
        with open(
            os.path.join(self.dir, '.archive', name), 'w', encoding='utf-8'
        ) as fh:
            fh.write(text)

    def env(self, **counts):
        e = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith('C_') and k != 'ALLOW_MISSING'
        }
        e.update(
            STATUS='built',
            VERSION='2026.12.05',
            URL=URL,
            INSTALL='/srv/www/2015',
            OUTPUT=self.dir,
            FIXES_FILE='/nonexistent',
            COPY_MODE='copy',
            PROTECTED_CONTENT='skip',
            **{f'C_{k}': str(v) for k, v in counts.items()},
        )
        return e

    def write(self, **counts):
        subprocess.run(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'report.py'),
                'write',
                self.dir,
            ],
            env=self.env(**counts),
            check=True,
        )

    def check(self, *args, **env):
        e = self.env()
        e.update(env)
        return subprocess.run(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'report.py'),
                'check',
                self.dir,
                *args,
            ],
            env=e,
            capture_output=True,
            text=True,
        )

    def test_written_and_judged_alike(self):
        self.write(pages=3, unpublished=0)
        r = report.load(self.dir)
        self.assertEqual(
            (r['schema_version'], r['url'], r['status']), (report.SCHEMA, URL, 'built')
        )
        self.assertTrue(r['deploy']['ready'])
        self.assertEqual(self.check('--url', URL).returncode, 0)

    def test_pending_review_refuses(self):
        self.put('inventory-pending.txt', 'wp-content/uploads/attendees.csv\n')
        self.write(pages=3)
        self.assertFalse(report.load(self.dir)['deploy']['ready'])
        p = self.check('--url', URL)
        self.assertEqual(p.returncode, 1)
        self.assertIn('files need a decision before this is published', p.stdout)
        self.assertIn('wp-content/uploads/attendees.csv', p.stdout)

    def test_missing_posts_and_allow_missing(self):
        self.write(pages=3, unpublished=2)
        self.assertEqual(self.check().returncode, 1)
        self.assertEqual(self.check(ALLOW_MISSING='1').returncode, 0)

    def test_another_sites_archive_refuses(self):
        self.write(pages=3)
        p = self.check('--url', 'https://example.org/2016/')
        self.assertEqual(p.returncode, 1)
        self.assertIn('not https://example.org/2016/', p.stdout)

    def test_unusable_reports_never_pass(self):
        cases = {
            'missing': None,
            'not JSON': '{',
            'a list': '[]',
            'another tool': json.dumps({'tool': 'x', 'schema_version': 1}),
            'unknown schema': json.dumps(
                {
                    'tool': 'wp-static-archive',
                    'schema_version': 99,
                    'counts': {},
                    'deploy': {'ready': True},
                }
            ),
            'no verdict': json.dumps(
                {'tool': 'wp-static-archive', 'schema_version': 1}
            ),
        }
        for what, text in cases.items():
            with self.subTest(what):
                path = os.path.join(self.dir, '.archive', 'report.json')
                if os.path.exists(path):
                    os.remove(path)
                if text is not None:
                    self.put('report.json', text)
                with self.assertRaises(report.Unusable):
                    report.load(self.dir)
                self.assertEqual(self.check('--url', URL).returncode, 2)

    def test_bad_publish_fields_make_the_report_unusable(self):
        self.write(pages=3)
        original = report.load(self.dir)
        cases = (
            ('deploy.review', {'deploy': {'review': [42]}}),
            ('deploy.review', {'deploy': {'review': 'attendees.csv'}}),
            ('deploy.review', {'deploy': {'ready': True}}),
            ('counts', {'counts': {'pages': 'three'}}),
            ('counts', {'counts': {'pages': -1}}),
            ('counts', {'counts': {'pages': True}}),
            ('unused_fix_rules', {'unused_fix_rules': [42]}),
            ('url', {'url': 42}),
            ('install', {'install': []}),
        )
        for field, update in cases:
            with self.subTest(update=update):
                self.put('report.json', json.dumps(original | update))
                p = self.check('--url', URL)
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertIn(field, p.stderr)
                with self.assertRaises(report.Unusable):
                    report.load(self.dir)

    def test_optional_and_extra_fields_in_a_schema_1_report(self):
        self.write(pages=3)
        path = os.path.join(self.dir, '.archive', 'report.json')
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        del data['unused_fix_rules']
        data['extra'] = {'kept': True}
        self.put('report.json', json.dumps(data))
        self.assertEqual(self.check('--url', URL).returncode, 0)
        os.chmod(path, 0o640)
        report.set_status(self.dir, 'live')
        with open(path, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh), data | {'status': 'live'})
        if not NO_UNIX_MODES:
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        self.assertEqual(
            [n for n in os.listdir(os.path.dirname(path)) if n.endswith('.tmp')], []
        )

    def test_owner_is_the_reports_site(self):
        self.write(pages=3)

        def owner(url):
            return subprocess.run(
                [
                    sys.executable,
                    '-I',
                    os.path.join(ROOT, 'lib', 'report.py'),
                    'owner',
                    self.dir,
                    url,
                ],
                capture_output=True,
                text=True,
            )

        self.assertEqual(owner(URL).returncode, 0)
        other = owner('https://example.org/2016/')
        self.assertEqual(other.returncode, 1)
        self.assertIn(
            f'is the archive of {URL}, not https://example.org/2016/', other.stdout
        )
        os.remove(os.path.join(self.dir, '.archive', 'report.json'))
        self.assertEqual(
            owner(URL).returncode, 1
        )  # no report: whose is it? not replaced

    def test_judged_by_todays_rules(self):
        # A report that says ready, from counts today's rules refuse: refused.
        self.write(pages=3, unpublished=1)
        path = os.path.join(self.dir, '.archive', 'report.json')
        with open(path, encoding='utf-8') as fh:
            r = json.load(fh)
        r['deploy'] = {'ready': True, 'errors': [], 'warnings': [], 'review': []}
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(r, fh)
        self.assertEqual(self.check().returncode, 1)


class TokenStaysHome(unittest.TestCase):
    """A redirect to another host never carries the token there."""

    def setUp(self):
        seen = self.seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(
                    (
                        self.headers.get('Host', '').split(':')[0],
                        self.path,
                        self.headers.get(ownsite.HEADER),
                    )
                )
                port = self.server.server_address[1]
                hops = {
                    '/same': f'http://127.0.0.1:{port}/end',
                    '/away': f'http://localhost:{port}/end',
                }
                if self.path in hops:
                    self.send_response(302)
                    self.send_header('Location', hops[self.path])
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ok')

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_same_host_keeps_it(self):
        ownsite.open_url(self.base + '/same', token='secret', timeout=10).read()
        self.assertEqual([t for _, _, t in self.seen], ['secret', 'secret'])

    def test_other_host_never_gets_it(self):
        ownsite.open_url(self.base + '/away', token='secret', timeout=10).read()
        self.assertEqual(
            [(h, t) for h, _, t in self.seen],
            [('127.0.0.1', 'secret'), ('localhost', None)],
        )


if __name__ == '__main__':
    unittest.main()
