"""lib/links.py on a small site, with the network answers taken from a fixture.

The live checks and Wayback lookups are pre-seeded in the cache, so the run
makes no requests. The archived pages are compared with tests/expected/links/;
after a deliberate change to the output, regenerate them with
UPDATE_EXPECTED=1 python3 -m unittest tests.test_links
and review the diff.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest

from tests.archive_fixture import ROOT, slurp

FIX = os.path.join(ROOT, 'tests', 'fixtures', 'links')
EXPECTED = os.path.join(ROOT, 'tests', 'expected', 'links')
LINKS = os.path.join(ROOT, 'lib', 'links.py')


class Run:
    """A copy of the fixture site, a seeded cache and a links.py run on them."""

    def __init__(self, mode, hosts=True):
        self.tmp = tempfile.mkdtemp(prefix='wsa-links-')
        self.site = os.path.join(self.tmp, 'site')
        shutil.copytree(os.path.join(FIX, 'site'), self.site)
        self.cache = os.path.join(self.tmp, 'cache')
        os.makedirs(self.cache)
        seed = json.loads(slurp(os.path.join(FIX, 'cache.json')))
        now = time.time()
        for name, key in (('live.json', 'live'), ('wayback.json', 'wayback')):
            data = {k: dict(v, t=now) for k, v in seed[key].items()}
            with open(os.path.join(self.cache, name), 'w', encoding='utf-8') as fh:
                json.dump(data, fh)
        self.reports = os.path.join(self.tmp, 'reports')
        os.makedirs(self.reports)
        self.mode, self.hosts = mode, hosts

    def argv(self, *extra):
        cmd = [
            '--site',
            self.site,
            '--sub',
            '/2010',
            '--url',
            'https://site.example/2010/',
            '--reports',
            self.reports,
            '--dates',
            os.path.join(FIX, 'dates.csv'),
            '--mode',
            self.mode,
            '--cache',
            self.cache,
            '--budget',
            '0',
            *extra,
        ]
        if self.hosts:
            cmd += ['--hosts', os.path.join(FIX, 'link-hosts.txt')]
        return cmd

    def run(self, *extra):
        p = subprocess.run(
            [sys.executable, LINKS, *self.argv(*extra)],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        if p.returncode:
            raise AssertionError(f'links.py failed:\n{p.stderr}')
        if re.search(r'^(checking|looking up) ', p.stderr, re.M):
            raise AssertionError(
                f'links.py went to the network; the fixture cache is incomplete:\n{p.stderr}'
            )
        return dict(line.split('=', 1) for line in p.stdout.split())

    def page(self, rel):
        return slurp(os.path.join(self.site, rel))

    def report(self):
        return slurp(os.path.join(self.reports, 'external.txt'))

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class Annotate(unittest.TestCase):
    """EXTERNAL_LINKS=annotate with this project's own host rules."""

    @classmethod
    def setUpClass(cls):
        cls.r = Run('annotate')
        cls.out = cls.r.run()
        cls.index = cls.r.page('index.html')
        cls.news = cls.r.page('news/index.html')

    @classmethod
    def tearDownClass(cls):
        cls.r.close()

    def test_matches_expected(self):
        for rel in ('index.html', 'news/index.html'):
            want = os.path.join(EXPECTED, rel)
            got = self.r.page(rel)
            if os.environ.get('UPDATE_EXPECTED'):
                os.makedirs(os.path.dirname(want), exist_ok=True)
                with open(want, 'w', encoding='utf-8', newline='\n') as fh:
                    fh.write(got)
            self.assertEqual(slurp(want), got, rel)

    def test_exact_rule_beats_wildcard_and_keeps_path(self):
        # game.college.example has its own rule, so *.college.example (wayback) does not apply
        self.assertIn(
            'href="https://games.university.example/blog/2010/05/winners/?x=1#top"',
            self.index,
        )
        self.assertIn("href='https://games.university.example/'", self.news)

    def test_rewritten_link_keeps_original(self):
        self.assertIn(
            'data-archive-was="http://game.college.example/blog/2010/05/winners/?x=1#top"',
            self.index,
        )

    def test_wildcard_rule_points_at_snapshot(self):
        self.assertIn(
            'href="https://web.archive.org/web/20100612083000/http://www.college.example/programmes/"',
            self.index,
        )

    def test_live_link_gets_archived_copy(self):
        self.assertRegex(
            self.index,
            r'<a href="http://studio\.example/">Studio</a><a class="archive-snapshot" '
            r'href="https://web\.archive\.org/web/20100420101010/http://studio\.example/"'
            r' title="Archived copy from April 2010, in the Internet Archive">\(archived\)</a>',
        )
        self.assertIn('<style id="archive-links">', self.index)

    def test_dead_link_points_at_snapshot(self):
        # the host no longer exists: annotate replaces the link instead
        self.assertIn(
            'href="https://web.archive.org/web/20100301000000/http://gone.example/games/"',
            self.index,
        )
        self.assertIn('data-archive-was="http://gone.example/games/"', self.index)

    def test_late_snapshot_not_used(self):
        self.assertIn('<a href="http://late.example/">Late Ltd</a>,', self.index)
        self.assertNotIn('20150101000000', self.index)

    def test_image_link_not_annotated(self):
        self.assertIn('<img src="logo.png" alt=""></a>,', self.index)

    def test_button_not_annotated(self):
        # an "(archived)" after a button would break the row of buttons
        self.assertIn(
            '<a class="wp-block-button__link wp-element-button" href="http://studio.example/">'
            'Visit the studio</a></div>',
            self.index,
        )
        self.assertIn(
            '<a class="wp-element-button" href="http://studio.example/">Again</a></div>',
            self.index,
        )
        self.assertIn('left as it was (button)', self.r.report())

    def test_script_and_comment_untouched(self):
        self.assertIn(
            """document.write('<a href="http://studio.example/">in a script</a>');""",
            self.index,
        )
        self.assertIn(
            '<!-- <a href="http://studio.example/">in a comment</a> -->', self.index
        )

    def test_own_site_untouched(self):
        self.assertIn(
            '<a href="https://site.example/2010/news/">News</a> <a href="news/">News again</a>',
            self.index,
        )

    def test_counts(self):
        self.assertEqual(self.out['EXT_REWRITTEN'], '2')
        self.assertEqual(
            self.out['EXT_WAYBACK'], '2'
        )  # www.college.example by rule, gone.example as dead
        self.assertEqual(self.out['EXT_PENDING'], '0')

    def test_report_asks_about_moved_host(self):
        rep = self.r.report()
        self.assertRegex(rep, r'(?m)^moved\.example .*DECIDE')
        self.assertNotRegex(rep, r'(?m)^(studio|late)\.example .*DECIDE')
        self.assertIn('only a later snapshot', rep)


class Rerun(unittest.TestCase):
    def test_second_build_changes_nothing(self):
        r = Run('annotate')
        try:
            r.run()
            first = (r.page('index.html'), r.page('news/index.html'))
            r.run()
            self.assertEqual(first, (r.page('index.html'), r.page('news/index.html')))
        finally:
            r.close()


class HardLinks(unittest.TestCase):
    def test_install_copy_untouched(self):
        # archives are hard-linked to the WordPress install: a write must not reach it
        r = Run('annotate')
        try:
            install = os.path.join(r.tmp, 'install.html')
            os.link(os.path.join(r.site, 'index.html'), install)
            before = slurp(install)
            r.run()
            self.assertEqual(before, slurp(install))
            self.assertNotEqual(before, r.page('index.html'))
        finally:
            r.close()


class OtherModes(unittest.TestCase):
    def test_keep_changes_no_page_but_applies_rules(self):
        r = Run('keep', hosts=False)
        try:
            out = r.run()
            for rel in ('index.html', 'news/index.html'):
                self.assertEqual(slurp(os.path.join(FIX, 'site', rel)), r.page(rel))
            self.assertEqual(out['EXT_ANNOTATED'], '0')
            self.assertRegex(
                r.report(), r'(?m)^gone\.example .*DECIDE'
            )  # dead links need a decision in keep
        finally:
            r.close()

    def test_report_only_changes_no_page(self):
        r = Run('annotate')
        try:
            r.run('--report-only')
            for rel in ('index.html', 'news/index.html'):
                self.assertEqual(slurp(os.path.join(FIX, 'site', rel)), r.page(rel))
            self.assertIn('DECIDE', r.report())
        finally:
            r.close()


if __name__ == '__main__':
    unittest.main()


class PageDates(unittest.TestCase):
    """Which date a page's snapshots come from: its own, its listing's, or the newest post's."""

    def test_dates(self):
        tmp = tempfile.mkdtemp(prefix='wsa-links-')
        try:
            site = os.path.join(tmp, 'site')
            pages = {  # page -> (linked host, the date its snapshot must be from)
                'index.html': (
                    'front.example',
                    '201005',
                ),  # newest post, not the 2025 gallery
                'gallery/index.html': ('gallery.example', '202507'),  # its own date
                'news/index.html': ('news.example', '201005'),
                '2009/03/index.html': ('march.example', '200903'),  # a month listing
                '2009/03/page/2/index.html': ('march2.example', '200903'),
                '2008/index.html': ('year.example', '200812'),  # a year listing
                'index.html@m=200711.html': (
                    'plain.example',
                    '200711',
                ),  # ?m=200711, plain permalinks
                'category/news/index.html': ('cat.example', '201005'),
            }
            snaps = {}
            for rel, (host, month) in pages.items():
                f = os.path.join(site, *rel.split('/'))
                os.makedirs(os.path.dirname(f), exist_ok=True)
                with open(f, 'w', encoding='utf-8') as fh:
                    fh.write(
                        f'<html><head></head><body><a href="http://{host}/">{host}</a></body></html>'
                    )
                snaps[f'http://{host}/ {month}'] = {
                    'ts': month + '15000000',
                    't': time.time(),
                }
            cache = os.path.join(tmp, 'cache')
            os.makedirs(cache)
            os.makedirs(os.path.join(tmp, 'r'))
            with open(os.path.join(cache, 'live.json'), 'w', encoding='utf-8') as fh:
                json.dump(
                    {
                        f'http://{h}/': {
                            'code': 200,
                            'final': f'http://{h}/',
                            't': time.time(),
                        }
                        for h, _ in pages.values()
                    },
                    fh,
                )
            with open(os.path.join(cache, 'wayback.json'), 'w', encoding='utf-8') as fh:
                json.dump(snaps, fh)
            dates = os.path.join(tmp, 'dates.csv')
            with open(dates, 'w', encoding='utf-8') as fh:  # as wp post list writes it
                fh.write(
                    '"2010-05-01 10:00:00",post,https://site.example/2010/news/\n'
                    '"2009-03-02 12:00:00",post,https://site.example/2010/2009/03/old-post/\n'
                    '"2025-07-01 23:02:04",page,https://site.example/2010/gallery/\n'
                )
            p = subprocess.run(
                [
                    sys.executable,
                    LINKS,
                    '--site',
                    site,
                    '--sub',
                    '/2010',
                    '--url',
                    'https://site.example/2010/',
                    '--reports',
                    os.path.join(tmp, 'r'),
                    '--dates',
                    dates,
                    '--mode',
                    'wayback',
                    '--cache',
                    cache,
                    '--budget',
                    '0',
                ],
                capture_output=True,
                text=True,
                encoding='utf-8',
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn(
                'looking up', p.stderr
            )  # every snapshot was asked for at the right month
            for rel, (host, month) in pages.items():
                with self.subTest(page=rel):
                    self.assertIn(
                        f'https://web.archive.org/web/{month}15000000/http://{host}/',
                        slurp(os.path.join(site, *rel.split('/'))),
                    )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_old_dates_file_still_read(self):
        # post_date,url without post_type, as earlier versions wrote it
        r = Run('annotate')
        try:
            r.run()
            self.assertIn('20100420101010', r.page('index.html'))
        finally:
            r.close()


class Encoding(unittest.TestCase):
    """Addresses written with plain non-ASCII characters are checked, not taken for dead."""

    def test_non_ascii_address_is_encoded(self):
        import http.server
        import threading

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write('<title>Fyrfärg</title>'.encode('utf-8'))

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tmp = tempfile.mkdtemp(prefix='wsa-links-')
        try:
            url = f'http://127.0.0.1:{server.server_port}/för/?text=Kate%20Edwards:%20“Be open”'
            site = os.path.join(tmp, 'site')
            os.makedirs(site)
            with open(os.path.join(site, 'index.html'), 'w', encoding='utf-8') as fh:
                fh.write(
                    f'<html><head></head><body><a href="{url}">a talk</a></body></html>'
                )
            os.makedirs(os.path.join(tmp, 'r'))
            cache = os.path.join(tmp, 'cache')
            os.makedirs(cache)
            with open(
                os.path.join(cache, 'live.json'), 'w', encoding='utf-8'
            ) as fh:  # an old, wrong result
                json.dump({url: {'error': 'UnicodeEncodeError', 't': time.time()}}, fh)
            p = subprocess.run(
                [
                    sys.executable,
                    LINKS,
                    '--site',
                    site,
                    '--sub',
                    '/2010',
                    '--url',
                    'https://site.example/2010/',
                    '--reports',
                    os.path.join(tmp, 'r'),
                    '--mode',
                    'keep',
                    '--cache',
                    cache,
                    '--budget',
                    '0',
                ],
                capture_output=True,
                text=True,
                encoding='utf-8',
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(
                ['/f%C3%B6r/?text=Kate%20Edwards:%20%E2%80%9CBe%20open%E2%80%9D'], seen
            )
            live = json.loads(slurp(os.path.join(cache, 'live.json')))
            self.assertEqual(200, live[url].get('code'), live[url])
            self.assertIn('ok', slurp(os.path.join(tmp, 'r', 'external.txt')))
        finally:
            server.shutdown()
            server.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


class Importable(unittest.TestCase):
    def test_import_parses_nothing_and_does_no_work(self):
        result = subprocess.run(
            [
                sys.executable,
                '-c',
                f'import sys; sys.path.insert(0, {os.path.join(ROOT, "lib")!r}); '
                'import links',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        self.assertEqual('', result.stdout)
        self.assertEqual('', result.stderr)
        self.assertEqual(0, result.returncode)

    def test_main_twice_starts_clean(self):
        run = Run('annotate')
        self.addCleanup(run.close)
        spec = importlib.util.spec_from_file_location('links_under_test', LINKS)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        def tree():
            files = {}
            for d, _, names in os.walk(run.site):
                for name in names:
                    path = os.path.join(d, name)
                    with open(path, 'rb') as fh:
                        files[os.path.relpath(path, run.site)] = hashlib.sha256(
                            fh.read()
                        ).hexdigest()
            return files

        def build():
            out, err = io.StringIO(), io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(0, module.main(run.argv()))
            self.assertEqual('', err.getvalue())
            return dict(line.split('=', 1) for line in out.getvalue().split())

        first = build()
        self.assertFalse(hasattr(module, 'links'))
        second = build()
        # The first run rewrote and annotated some links, so the second finds
        # fewer; what matters is that it does not carry the first run's list.
        self.assertLess(int(second['EXT_LINKS']), int(first['EXT_LINKS']))
        self.assertFalse(hasattr(module, 'links'))
        self.assertEqual(first['EXT_ANNOTATED'], second['EXT_ANNOTATED'])
        changed = tree()
        report = run.report()
        third = build()
        self.assertEqual(second, third)
        self.assertEqual(changed, tree())
        self.assertEqual(report, run.report())


class SnapshotNote(unittest.TestCase):
    """snapshot_note() says why a link has no snapshot, or which one it has."""

    URL = 'https://gone.example/x/'
    TS = '20100505'

    def setUp(self):
        spec = importlib.util.spec_from_file_location('links_snapshot_note', LINKS)
        self.links = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.links)

    def note(self, snapshots=None, pending=(), needed=(), did=''):
        state = types.SimpleNamespace(
            snaps=dict(snapshots or {}), pending=set(pending), need=set(needed)
        )
        return self.links.snapshot_note(state, self.URL, self.TS, did)

    def test_every_state(self):
        key = self.links.snap_key(self.URL, self.TS)
        cases = [
            (
                'a usable snapshot',
                {key: {'ts': '20100404000000'}},
                [],
                [],
                '',
                'snapshot 20100404',
            ),
            (
                'only a later snapshot',
                {key: {'ts': '20180505000000'}},
                [],
                [],
                '',
                'only a later snapshot (20180505)',
            ),
            (
                'the lookup found nothing',
                {key: {'t': 0.0}},
                [],
                [],
                '',
                'no snapshot',
            ),
            (
                'the link was left as it was',
                {key: {'t': 0.0}},
                [],
                [],
                'left as it was (image link)',
                'no usable snapshot',
            ),
            (
                'the lookup is pending',
                {},
                [key],
                [],
                '',
                'snapshot lookup pending (time budget; next build continues)',
            ),
            (
                'the lookup failed',
                {},
                [],
                [(self.URL, self.TS)],
                '',
                'snapshot lookup failed (tried again next build)',
            ),
            (
                'keep needed no lookup',
                {},
                [],
                [],
                '',
                'no snapshot looked up (keep)',
            ),
        ]
        for label, snapshots, pending, needed, did, want in cases:
            with self.subTest(label):
                self.assertEqual(want, self.note(snapshots, pending, needed, did))


class SharedCache(unittest.TestCase):
    """Two runs on one cache (a build, and `links` in the background) keep
    each other's answers: a save merges with what is on disk."""

    def module(self):
        spec = importlib.util.spec_from_file_location('links_cache_under_test', LINKS)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_save_keeps_what_another_run_saved(self):
        links = self.module()
        with tempfile.TemporaryDirectory() as cache:
            run = types.SimpleNamespace(args=types.SimpleNamespace(cache=cache))
            with open(os.path.join(cache, 'wayback.json'), 'w', encoding='utf-8') as fh:
                json.dump(
                    {
                        'other': {'ts': '20100101000000', 't': 100},
                        'both': {'ts': '20120101000000', 't': 300},
                    },
                    fh,
                )
            mine = {
                'mine': {'t': 200},
                'both': {'ts': '20110101000000', 't': 200},
            }
            links.save_cache(run, 'wayback.json', mine)
            saved = json.loads(slurp(os.path.join(cache, 'wayback.json')))
            self.assertEqual({'other', 'mine', 'both'}, set(saved))
            self.assertEqual('20120101000000', saved['both']['ts'])  # the newer answer
            self.assertEqual(saved, mine)  # this run sees the other's answers too

    def test_a_newer_answer_replaces_an_older_one(self):
        links = self.module()
        with tempfile.TemporaryDirectory() as cache:
            run = types.SimpleNamespace(args=types.SimpleNamespace(cache=cache))
            links.save_cache(run, 'live.json', {'u': {'status': 404, 't': 1}})
            links.save_cache(run, 'live.json', {'u': {'status': 200, 't': 2}})
            saved = json.loads(slurp(os.path.join(cache, 'live.json')))
            self.assertEqual({'u': {'status': 200, 't': 2}}, saved)
