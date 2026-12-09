"""The mirror checks: files whose redirect started on another site."""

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


if __name__ == '__main__':
    unittest.main()
