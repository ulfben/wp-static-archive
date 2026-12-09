"""The mirror checks: redirects, leftover endpoints and missing pages."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))

import mirror  # noqa: E402


def line(url, saved, status=200):
    return f'2026-01-01 00:00:00 URL:{url} [followed] -> "{saved}" [{status}]'


class Offsite(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.site = self.root / 'mirror'
        self.site.mkdir()
        for name in (
            '2010/local.html',
            '2010/off.html',
            '2010/sub/www.html',
            '2010/www.html',
            '2011/other.html',
        ):
            p = self.site / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(name, encoding='utf-8')
        self.log = self.root / 'wget.log'
        self.log.write_text(
            '\n'.join(
                [
                    line('https://example.org/2010/good/', '2010/local.html'),
                    line('https://www.example.org/2010/thing/', '2010/www.html'),
                    line('https://other.example/x', '2010/off.html'),
                    line('https://sub.example.org/2010/x', '2010/sub/www.html'),
                    line('https://other.example/y', '2011/other.html'),
                    line('https://other.example/z', '2010/missing.html'),
                    'not a redirect line',
                ]
            ),
            encoding='utf-8',
        )

    def test_offsite_pages_below_the_archive(self):
        self.assertEqual(
            ['2010/off.html', '2010/sub/www.html'],
            mirror.offsite(self.site, self.log, 'example.org', '/2010/', '/2010'),
        )

    def test_root_site_keeps_every_subtree(self):
        self.assertEqual(
            ['2010/off.html', '2010/sub/www.html', '2011/other.html'],
            mirror.offsite(self.site, self.log, 'example.org', '/', ''),
        )

    def test_a_www_host_is_the_same_host(self):
        self.assertEqual(
            ['2010/off.html', '2010/sub/www.html'],
            mirror.offsite(self.site, self.log, 'www.example.org', '/2010/', '/2010'),
        )

    def test_cli_prints_one_page_per_line(self):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'mirror.py'),
                'offsite',
                '--mirror',
                str(self.site),
                '--log',
                str(self.log),
                '--host',
                'example.org',
                '--path',
                '/2010/',
                '--sub',
                '/2010',
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual('2010/off.html\n2010/sub/www.html\n', p.stdout)


class EndpointsLeft(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.site = self.root / 'site'
        self.site.mkdir()
        pages = {
            'own.html': '<a href="/2010/wp-json/">api</a>',
            'own-protocol-relative.html': '<a href="//example.org/2010/wp-login.php">',
            'own-host-variants.html': (
                '<img src="https://WWW.Example.ORG.:443/2010/xmlrpc.php">'
            ),
            'own-embed.html': '<a href="/2010/post/embed/">',
            'outside-host.html': '<a href="https://other.example/2010/feed/">',
            'outside-path.html': '<a href="/2011/feed/">',
            'plain-link.html': '<a href="/2010/about/">',
            'fragment.html': '<a href="#wp-json">',
            'mail.html': '<a href="mailto:someone@example.org/2010/feed/">',
            'mixed-case.html': '<a HREF = "/2010/feed/">',
        }
        for name, text in pages.items():
            (self.site / name).write_text(text, encoding='utf-8')
        (self.site / '.archive').mkdir()
        (self.site / '.archive' / 'report.html').write_text(
            '<a href="/2010/feed/">', encoding='utf-8'
        )

    def test_only_this_sites_own_endpoints_count(self):
        self.assertEqual(
            4,
            mirror.endpoints_left(self.site, 'example.org', '/2010/'),
        )

    def test_a_root_site_counts_every_path(self):
        self.assertEqual(
            5,
            mirror.endpoints_left(self.site, 'example.org', '/'),
        )

    def test_a_www_host_is_the_same_host(self):
        self.assertEqual(
            4,
            mirror.endpoints_left(self.site, 'www.example.org', '/2010/'),
        )

    def test_cli_prints_the_count(self):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'mirror.py'),
                'endpoints-left',
                '--site',
                str(self.site),
                '--host',
                'example.org',
                '--path',
                '/2010/',
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual('4\n', p.stdout)


class Unpublished(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mirror = self.root / 'mirror'
        self.mirror.mkdir()
        for name in (
            '2010/index.html',
            '2010/plain.html',
            '2010/post/index.html@x=1.html',
            '2010/a b/index.html',
        ):
            path = self.mirror / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding='utf-8')
        self.urls = self.root / 'urls.txt'
        self.urls.write_text(
            '\n'.join(
                [
                    'https://example.org/2010/',
                    'https://example.org/2010',
                    'https://example.org/2010/plain',
                    'https://example.org/2010/post/?x=1',
                    'https://example.org/2010/a%20b/',
                    'https://example.org/2010/missing/',
                    'https://example.org/2011/missing/',
                    'https://example.org/2010/missing/',
                ]
            ),
            encoding='utf-8',
        )

    def test_missing_pages_in_url_order_and_with_repeats(self):
        self.assertEqual(
            [
                'https://example.org/2010/missing/',
                'https://example.org/2011/missing/',
                'https://example.org/2010/missing/',
            ],
            mirror.unpublished(self.urls, self.mirror),
        )

    def test_cli_prints_one_missing_url_per_line(self):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'mirror.py'),
                'unpublished',
                '--urls',
                str(self.urls),
                '--mirror',
                str(self.mirror),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            'https://example.org/2010/missing/\n'
            'https://example.org/2011/missing/\n'
            'https://example.org/2010/missing/\n',
            p.stdout,
        )


if __name__ == '__main__':
    unittest.main()
