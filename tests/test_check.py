"""lib/check.py: what a browser sees on an archive's pages. The tests that run
a browser need Playwright with its Chromium, and nginx; they are skipped
without them, except where WP_STATIC_ARCHIVE_TEST_BROWSER=1 says they must run.
"""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.test_links import ROOT
from tests.test_serve import nginx_here, write_archive

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import check  # noqa: E402

SITE = 'https://example.org/2010/'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=')


def browser_here():
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return nginx_here()


NEED_BROWSER = os.environ.get('WP_STATIC_ARCHIVE_TEST_BROWSER') == '1'


class Pieces(unittest.TestCase):
    def test_names(self):
        self.assertEqual(check.report_name(SITE), 'example.org_2010')
        self.assertEqual(check.report_name('https://example.org/', '.candidate'), 'example.org.candidate')
        self.assertEqual(check.page_slug(SITE, SITE), 'front')
        self.assertEqual(check.page_slug(SITE + '?page_id=5', SITE), 'page_id=5')
        self.assertEqual(check.page_slug(SITE + 'a/b/', SITE), 'a_b')

    def test_a_private_target_keeps_to_the_archive(self):
        t = check.Target(SITE, 'http://127.0.0.1:9/2010/', True)
        self.assertEqual(t.kind('http://127.0.0.1:9/2010/x.css'), 'own')
        self.assertEqual(t.kind(SITE + 'y/'), 'site')                       # answered privately
        self.assertEqual(t.kind('https://example.org/2011/'), 'outside')     # another site on the host
        self.assertEqual(t.kind('http://127.0.0.1:9/2011/'), 'outside')
        self.assertEqual(t.kind('https://cdn.example.com/a.js'), 'outside')
        self.assertEqual(t.address('?page_id=5'), 'http://127.0.0.1:9/2010/?page_id=5')
        self.assertEqual(t.address(SITE + 'a/'), 'http://127.0.0.1:9/2010/a/')
        self.assertEqual(t.public('http://127.0.0.1:9/2010/z.css'), SITE + 'z.css')

    def test_a_public_target_is_the_site(self):
        t = check.Target(SITE, SITE, False)
        self.assertEqual(t.kind(SITE + 'x/'), 'own')
        self.assertEqual(t.kind('https://example.org/2011/'), 'outside')

    def test_findings_sort_what_is_broken_from_what_is_for_review(self):
        seen = {'width': 'desktop', 'status': 200, 'timed_out': True, 'seconds': 45,
                'console': [{'text': 'uncaught ReferenceError: jQuery is not defined', 'where': ''}],
                'failed': [{'url': SITE + 'a.css', 'kind': 'own', 'why': 'HTTP 404'},
                           {'url': 'https://cdn.example.com/x.js', 'kind': 'outside', 'why': 'HTTP 503'}],
                'images': [SITE + 'b.jpg'], 'mixed': ['http://img.example.net/c.jpg'],
                'outside': [{'url': 'https://cdn.example.com/x.js', 'host': 'cdn.example.com',
                             'type': 'script', 'sent': False}]}
        errors, warnings, notes = check.findings(seen)
        self.assertEqual(len(errors), 3)
        self.assertIn('jQuery', errors[0])
        self.assertEqual(len(warnings), 3)          # outside failure, timeout, mixed content
        self.assertEqual(notes, ['outside request, not sent: https://cdn.example.com/x.js (script)'])

    def test_nothing_else_needs_a_browser(self):
        lib = Path(ROOT) / 'lib'
        users = [p.name for p in sorted(lib.iterdir()) + [Path(ROOT) / 'wp-static-archive']
                 if p.is_file() and p.name != 'check.py'
                 and 'playwright' in p.read_text(encoding='utf-8', errors='replace').lower()]
        self.assertEqual(users, [], 'only lib/check.py may need Playwright')

    def test_without_playwright_it_says_how_to_install_it(self):
        err = io.StringIO()
        with patch.dict(sys.modules, {'playwright': None, 'playwright.sync_api': None}), \
                contextlib.redirect_stderr(err):
            self.assertEqual(check.main(['--public', SITE]), 2)
        self.assertIn('pip install playwright', err.getvalue())


@unittest.skipUnless(browser_here() or NEED_BROWSER, 'needs Playwright with Chromium, and nginx (POSIX)')
class Browser(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.archive = self.work / '2010.candidate'
        self.out = self.work / 'check'
        write_archive(self.archive)
        report = json.loads((self.archive / '.archive' / 'report.json').read_text(encoding='utf-8'))
        report.update(tool='wp-static-archive', url=SITE)
        self.put('.archive/report.json', json.dumps(report))
        self.put('ok.png', PNG)
        self.put('index.html', '''<!DOCTYPE html><html><head><title>front</title>
<link rel="stylesheet" href="https://example.org/2010/style.css">
<script src="https://cdn.example.com/lib.js"></script>
</head><body><h1>front page</h1>
<img src="ok.png" alt=""><img src="missing.jpg" alt="">
<img src="http://img.example.net/a.jpg" alt="">
<img src="https://example.org/2010/ok.png" loading="lazy" alt="" style="margin-top:3000px">
<script>undefinedFunction();</script>
</body></html>''')
        self.put('sub/index.html', '<!DOCTYPE html><title>sub</title><p>a clean page</p><img src="../ok.png" alt="">')
        self.put('busy/index.html', '<!DOCTYPE html><title>busy</title><p>never yields</p>'
                                    '<script>while (true) {}</script>')

    def put(self, name, content):
        p = self.archive / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding='utf-8')

    def run_check(self, *pages):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = check.main([str(self.archive), '--out', str(self.out), '--tag', '.candidate',
                               *[x for p in pages for x in ('--page', p)]])
        data = json.loads((self.out / 'example.org_2010.candidate.json').read_text(encoding='utf-8'))
        return code, data, out.getvalue()

    def test_a_broken_front_page(self):
        code, data, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertTrue(data['private'])
        [page] = data['pages']
        self.assertEqual(page['url'], SITE)
        self.assertEqual([w['width'] for w in page['widths']], ['desktop', 'phone'])
        for seen in page['widths']:
            with self.subTest(width=seen['width']):
                self.assertEqual(seen['status'], 200)
                self.assertFalse(seen['timed_out'])
                self.assertTrue(any('undefinedFunction' in c['text'] for c in seen['console']), seen['console'])
                self.assertIn({'url': SITE + 'missing.jpg', 'kind': 'own', 'why': 'HTTP 404'}, seen['failed'])
                self.assertEqual(seen['images'], [SITE + 'missing.jpg'], 'an image not sent is not broken')
                self.assertNotIn(SITE + 'ok.png', seen['images'], 'the lazy image was loaded')
                self.assertFalse([f for f in seen['failed'] if 'style.css' in f['url']],
                                 "the site's own address is answered by the private server")
                hosts = {o['host']: o['sent'] for o in seen['outside']}
                self.assertEqual(hosts, {'cdn.example.com': False, 'img.example.net': False})
                self.assertEqual(seen['mixed'], ['http://img.example.net/a.jpg'])
                self.assertTrue((self.out / 'example.org_2010.candidate' / seen['screenshot']).stat().st_size > 0)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertIn('error    script: ', text)
        self.assertIn('note     outside request, not sent: https://cdn.example.com/lib.js (script)', text)
        self.assertEqual((self.out / 'example.org_2010.candidate.txt').read_text(encoding='utf-8').strip(),
                         text.strip())

    def test_a_clean_page_and_a_protected_one(self):
        code, data, _ = self.run_check('sub/', '/2010/secret/', '?page_id=5')
        self.assertEqual(code, 0, json.dumps(data, indent=1))
        self.assertEqual(data['errors'], 0)
        self.assertEqual([p['url'] for p in data['pages']], [SITE + 'sub/', SITE + 'secret/', SITE + '?page_id=5'])
        self.assertEqual({w['status'] for p in data['pages'] for w in p['widths']}, {200})
        self.assertEqual(sorted(os.listdir(self.out / 'example.org_2010.candidate')),
                         ['page_id=5.desktop.png', 'page_id=5.phone.png', 'secret.desktop.png',
                          'secret.phone.png', 'sub.desktop.png', 'sub.phone.png'])

    def test_a_page_that_never_yields_is_bounded(self):
        with patch.object(check, 'NAV_TIMEOUT', 3), patch.object(check, 'PAGE_BUDGET', 6):
            code, data, _ = self.run_check('busy/')
        for seen in data['pages'][0]['widths']:
            self.assertTrue(seen['timed_out'])
            self.assertLess(seen['seconds'], 15)
        self.assertIn(code, (0, 1))


if __name__ == '__main__':
    unittest.main()
