"""wp-static-archive submit: which addresses it would send, and how it sends
them to a fake Save Page Now on this machine (never to archive.org).

The archive in tests/fixtures/submit/static/2010 is in a list of sites of its
own, and served by the nginx block in static-archive-site.example.conf.in,
which has the same shape as the ones wp-static-archive writes (its login is
one of the places protected pages are found). Settings, keys and state are
kept in a temporary home, so the person's own never take part.
"""

import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, 'tests', 'fixtures', 'submit')
TOOL = os.path.join(ROOT, 'wp-static-archive')
BASE = 'https://site.example/2010/'

PAGES = {BASE, BASE + 'news/', BASE + '?p=12'}
FILES = {
    BASE + 'wp-content/uploads/photo.jpg',
    BASE + 'wp-content/uploads/talk.pdf',
    BASE + 'wp-content/uploads/my%20slides.pdf',
}


def slurp(f):
    with open(f, encoding='utf-8') as fh:
        return fh.read()


class Home(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='wsa-submit-')
        snippets = os.path.join(self.home, 'nginx', 'snippets')
        os.makedirs(snippets)
        conf = slurp(os.path.join(FIX, 'static-archive-site.example.conf.in'))
        conf = conf.replace(
            '@STATIC@', os.path.join(FIX, 'static').replace(os.sep, '/')
        )
        with open(
            os.path.join(snippets, 'static-archive-site.example.conf'),
            'w',
            encoding='utf-8',
        ) as fh:
            fh.write(conf)
        self.state = os.path.join(
            self.home, 'state', 'wp-static-archive', 'submitted.json'
        )
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(('WAYBACK_', 'XDG_', 'WP_STATIC'))
        }
        self.env.update(
            HOME=self.home,
            USERPROFILE=self.home,
            NGINX_DIR=os.path.join(self.home, 'nginx'),
            XDG_STATE_HOME=os.path.join(self.home, 'state'),
            WP_STATIC_ARCHIVE_CONFIG=os.path.join(self.home, 'config'),
            PYTHONIOENCODING='utf-8',
        )
        self.add_site('https://site.example/2010/')

    def add_site(self, url, archive=os.path.join(FIX, 'static', '2010')):
        os.makedirs(os.path.join(self.home, 'config'), exist_ok=True)
        with open(
            os.path.join(self.home, 'config', 'sites'), 'a', encoding='utf-8'
        ) as fh:
            fh.write(f'{url}\t/srv/wp/2010\t{archive}\tlive\n')

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_submit(self, *args):
        return subprocess.run(
            [sys.executable, TOOL, 'submit', *args],
            capture_output=True,
            text=True,
            encoding='utf-8',
            env=self.env,
            timeout=60,
        )


class Submit(Home):
    def listed(self, *args):
        p = self.run_submit('--dry-run', '--list', *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return {
            line.strip()
            for line in p.stdout.splitlines()
            if line.startswith('  https://')
        }

    def test_every_archives_pages_before_any_file(self):
        # A second archive (the same files under another host): its pages come
        # before the first archive's files, since a day's bandwidth may run out.
        conf = slurp(
            os.path.join(
                self.home, 'nginx', 'snippets', 'static-archive-site.example.conf'
            )
        )
        with open(
            os.path.join(
                self.home, 'nginx', 'snippets', 'static-archive-other.example.conf'
            ),
            'w',
            encoding='utf-8',
        ) as fh:
            fh.write(conf)
        self.add_site('https://other.example/2010/')
        p = self.run_submit('--dry-run', '--list', '--files')
        self.assertEqual(p.returncode, 0, p.stderr)
        order = [
            line.strip()
            for line in p.stdout.splitlines()
            if line.startswith('  https://')
        ]
        files = [n for n, u in enumerate(order) if '/wp-content/uploads/' in u]
        self.assertEqual(2 * len(FILES), len(files))
        self.assertEqual(list(range(len(order) - len(files), len(order))), files, order)

    def test_pages_at_their_public_addresses(self):
        # index.html -> its folder, index.html@p=12.html -> ?p=12; leftovers and .archive/ are not pages
        self.assertEqual(self.listed(), PAGES)

    def test_protected_pages_never_submitted(self):
        # .archive/protected.txt (WordPress passwords) and auth_basic locations, not the commented example
        got = self.listed('--files')
        self.assertFalse([u for u in got if 'jury' in u], got)
        self.assertIn(BASE + 'news/', got)

    def test_linked_files(self):
        # only files in this archive that exist; query and fragment dropped; names quoted
        self.assertEqual(self.listed('--files'), PAGES | FILES)

    def test_one_archive_by_name(self):
        self.assertEqual(self.listed('site.example/2010'), PAGES)
        p = self.run_submit('--dry-run', 'site.example/2011')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('site.example/2011', p.stderr)

    def test_archive_without_a_usable_report_is_skipped(self):
        # No report.json, or one this version can't read: nothing says what awaits
        # review, so nothing is submitted (a capture can't be taken back).
        for name, report in (
            ('none', None),
            (
                'malformed',
                json.dumps(
                    {
                        'tool': 'wp-static-archive',
                        'schema_version': 1,
                        'counts': {},
                        'deploy': {'review': [42]},
                    }
                ),
            ),
            ('newer', '{"tool": "wp-static-archive", "schema_version": 99}'),
        ):
            with self.subTest(name):
                copy = os.path.join(self.home, name, '2010')
                shutil.copytree(os.path.join(FIX, 'static', '2010'), copy)
                os.remove(os.path.join(copy, '.archive', 'report.json'))
                if report:
                    with open(
                        os.path.join(copy, '.archive', 'report.json'),
                        'w',
                        encoding='utf-8',
                    ) as fh:
                        fh.write(report)
                self.add_site(f'https://{name}.example/2010/', copy)
                p = self.run_submit('--dry-run', '--list', f'{name}.example/2010')
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f'{name}.example/2010: skipped', p.stdout)
                self.assertNotIn(f'https://{name}.example/', p.stdout)

    def test_resumes_from_state(self):
        os.makedirs(os.path.dirname(self.state))
        with open(self.state, 'w', encoding='utf-8') as fh:
            json.dump(
                {BASE: {'status': 'success'}, BASE + 'news/': {'status': 'error'}}, fh
            )
        self.assertEqual(self.listed(), PAGES - {BASE})  # failed ones are tried again

    def test_no_keys_no_requests(self):
        p = self.run_submit()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('no archive.org keys', p.stderr)
        self.assertNotIn('account:', p.stdout)

    def test_keys_never_printed(self):
        os.makedirs(os.path.join(self.home, 'config'), exist_ok=True)
        keys = os.path.join(self.home, 'config', 'wayback-keys')
        with open(keys, 'w', encoding='utf-8') as fh:
            fh.write(
                'WAYBACK_ACCESS_KEY=ACCESS-SENTINEL\nWAYBACK_SECRET_KEY=SECRET-SENTINEL\n'
            )
        os.chmod(keys, 0o600)
        p = self.run_submit('--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn('SENTINEL', p.stdout + p.stderr)


class Importable(unittest.TestCase):
    def test_import_parses_nothing_and_does_no_work(self):
        result = subprocess.run(
            [
                sys.executable,
                '-c',
                f'import sys; sys.path.insert(0, {os.path.join(ROOT, "lib")!r}); '
                'import submit',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        self.assertEqual('', result.stdout)
        self.assertEqual('', result.stderr)
        self.assertEqual(0, result.returncode)


class FakeSavePageNow:
    """Save Page Now on 127.0.0.1. `hang_up` requests are answered by closing the
    connection, as archive.org does to an address it has blocked; `fails` are
    addresses it cannot capture; `busy` submissions get Save Page Now's 429 for
    too many captures running; `today` addresses were already captured today;
    after `bandwidth` captures the account's daily bandwidth is used up."""

    def __init__(self, hang_up=0, fails=(), busy=0, today=(), bandwidth=None):
        self.requests, self.hang_up, self.fails, self.jobs = [], hang_up, set(fails), {}
        self.busy, self.today, self.bandwidth = busy, set(today), bandwidth
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self, body, code=200):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def hung_up(self):
                fake.requests.append(self.command + ' ' + self.path)
                if fake.hang_up:
                    fake.hang_up -= 1
                    self.close_connection = True
                    return True
                return False

            def do_GET(self):
                if self.hung_up():
                    return
                if self.path == '/save/status/user':
                    self.answer(
                        {
                            'available': 2,
                            'daily_captures': 5,
                            'daily_captures_limit': 100,
                        }
                    )
                else:
                    u = fake.jobs[self.path.rsplit('/', 1)[1]]
                    self.answer(
                        {'status': 'error', 'status_ext': 'error:not-found'}
                        if u in fake.fails
                        else {'status': 'success', 'timestamp': '20261203000000'}
                    )

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length'])).decode()
                if self.hung_up():
                    return
                if fake.busy and fake.jobs:  # the second submission onwards
                    fake.busy -= 1
                    return self.answer(
                        {
                            'status': 'error',
                            'status_ext': 'error:user-session-limit',
                            'message': 'You have already reached the limit of active Save Page '
                            'Now sessions. Please wait for a minute and then try again.',
                        },
                        429,
                    )
                url = dict(urllib.parse.parse_qsl(body))['url']
                if fake.bandwidth is not None and len(fake.jobs) >= fake.bandwidth:
                    return self.answer(
                        {
                            'status': 'error',
                            'status_ext': 'error:max-daily-bandwidth',
                            'message': 'You have reached your daily bandwidth limit.',
                        }
                    )
                if url in fake.today:  # the reply archive.org really sends
                    return self.answer(
                        {
                            'status': 'error',
                            'status_ext': 'error:too-many-daily-captures',
                            'message': 'This URL has been already captured 1 times today, which '
                            'is a daily limit we have set for that Resource type. '
                            'Please try again tomorrow.',
                        }
                    )
                job = f'job{len(fake.jobs)}'
                fake.jobs[job] = url
                self.answer({'job_id': job})

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}/save'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Sending(Home):
    """The submission loop, with the clock run 1000 times faster."""

    def submit(self, url):
        self.env.update(
            WAYBACK_SAVE_URL=url,
            WSA_SUBMIT_TIME_SCALE='0.001',
            WAYBACK_ACCESS_KEY='access',
            WAYBACK_SECRET_KEY='secret',
        )
        return self.run_submit()

    def saved(self):
        with open(self.state, encoding='utf-8') as fh:
            return {u: s['status'] for u, s in json.load(fh).items()}

    def fake(self, **kw):
        fake = FakeSavePageNow(**kw)
        self.addCleanup(fake.close)
        return fake

    def test_captures_every_page(self):
        fake = self.fake(fails={BASE + 'news/'})
        p = self.submit(fake.url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(
            {u: 'error' if u == BASE + 'news/' else 'success' for u in PAGES},
            self.saved(),
        )
        self.assertIn(
            'done: 2 captured, 0 skipped (captured within 30d), 1 failed, 0 not submitted yet',
            p.stdout,
        )
        self.assertIn('failed: ' + BASE + 'news/ (error:not-found)', p.stdout)
        # one look at the account, not one before every submission
        self.assertEqual(1, fake.requests.count('GET /save/status/user'))

    def test_hang_ups_are_waited_out_not_failures(self):
        # archive.org blocking us: the first requests get no answer at all
        fake = self.fake(hang_up=3)
        p = self.submit(fake.url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual({u: 'success' for u in PAGES}, self.saved())
        self.assertIn('archive.org did not answer', p.stdout)
        self.assertNotIn('failed:', p.stdout)
        self.assertEqual(
            3, p.stdout.count('archive.org did not answer')
        )  # one wait per hang-up

    def test_address_captured_today_is_skipped_not_the_end(self):
        # same status_ext as the account's daily limit, but only this address
        fake = self.fake(today={BASE})
        p = self.submit(fake.url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(
            {u: 'recent' if u == BASE else 'success' for u in PAGES}, self.saved()
        )
        self.assertIn('done: 2 captured, 1 skipped', p.stdout)
        self.assertNotIn('daily capture limit', p.stdout)

    def test_daily_bandwidth_ends_the_day_by_its_name(self):
        fake = self.fake(bandwidth=1)
        p = self.submit(fake.url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(
            '1 captured, 0 skipped (captured within 30d), 0 failed, 2 not submitted yet '
            '(the account reached its daily bandwidth limit',
            p.stdout,
        )
        self.assertEqual(
            1, len(self.saved())
        )  # the rest is left for tomorrow, not failed

    def test_too_many_running_waits_for_one_to_finish(self):
        # archive.org answered, so no "did not answer" and no minutes of backoff
        fake = self.fake(busy=2)
        p = self.submit(fake.url)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual({u: 'success' for u in PAGES}, self.saved())
        self.assertNotIn('did not answer', p.stdout)
        self.assertNotIn('failed:', p.stdout)
        self.assertEqual(
            2, p.stdout.count('captures already running; waiting for one to finish')
        )
        self.assertIn(
            'archive.org said 2 times that 2 captures were already running', p.stdout
        )

    def test_gives_up_when_archive_org_never_answers(self):
        with socket.socket() as s:  # a port nothing listens on
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        p = self.submit(f'http://127.0.0.1:{port}/save')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('stopped answering', p.stderr)
        self.assertFalse(os.path.exists(self.state))  # nothing marked failed

    def test_second_run_sends_nothing(self):
        fake = self.fake()
        self.assertEqual(self.submit(fake.url).returncode, 0)
        sent = len(fake.requests)
        again = self.run_submit()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('0 to submit (3 already captured', again.stdout)
        self.assertEqual(sent, len(fake.requests))


if __name__ == '__main__':
    unittest.main()
