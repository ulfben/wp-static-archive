"""lib/common.py: archive-safe reads and writes, and the page walk."""

import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import common  # noqa: E402


class Common(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def file(self, name, data=b''):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_surrogateescape_round_trip(self):
        path = self.file('page.html', b'caf\xe9')
        text = common.read_text(path, errors='surrogateescape')
        self.assertIn('\udce9', text)
        common.write_text(path, text)
        self.assertEqual(path.read_bytes(), b'caf\xe9')

    def test_read_text_takes_an_explicit_error_handler(self):
        path = self.file('log.txt', b'caf\xe9')
        self.assertEqual(common.read_text(path, errors='replace'), 'caf\ufffd')

    def test_text_write_replaces_a_hard_link(self):
        original = self.file('install.html', b'install')
        linked = self.root / 'archive.html'
        os.link(original, linked)
        common.write_text(linked, 'archive')
        self.assertEqual(original.read_bytes(), b'install')
        self.assertEqual(linked.read_text(encoding='utf-8'), 'archive')
        self.assertEqual(linked.stat().st_nlink, 1)

    def test_bytes_write_replaces_a_hard_link(self):
        original = self.file('font.woff2', b'install')
        linked = self.root / 'archive.woff2'
        os.link(original, linked)
        common.write_bytes(linked, b'archive')
        self.assertEqual(original.read_bytes(), b'install')
        self.assertEqual(linked.read_bytes(), b'archive')
        self.assertEqual(linked.stat().st_nlink, 1)

    def test_atomic_write_keeps_the_mode_and_leaves_no_temp_file(self):
        path = self.file('report.json', b'old')
        os.chmod(path, 0o640)
        common.write_atomic(path, 'new')
        self.assertEqual(path.read_text(encoding='utf-8'), 'new')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['report.json'])

    def test_atomic_write_does_not_write_through_a_hard_link(self):
        original = self.file('install.json', b'install')
        linked = self.root / 'archive.json'
        os.link(original, linked)
        common.write_atomic(linked, b'archive')
        self.assertEqual(original.read_bytes(), b'install')
        self.assertEqual(linked.read_bytes(), b'archive')

    def test_atomic_write_takes_bytes_and_text(self):
        path = self.root / 'bytes.bin'
        common.write_atomic(path, b'\x00\xff')
        self.assertEqual(path.read_bytes(), b'\x00\xff')
        common.write_atomic(path, 'caf\udce9')
        self.assertEqual(path.read_bytes(), b'caf\xe9')

    def test_atomic_write_does_not_change_the_umask(self):
        before = os.umask(0)
        os.umask(before)
        common.write_atomic(self.root / 'new.txt', 'new')
        after = os.umask(0)
        os.umask(after)
        self.assertEqual(before, after)

    def test_page_walk_skips_archive_folders(self):
        page = self.file('one/index.html')
        self.file('.archive/report.html')
        self.file('two/page.htm')
        self.assertEqual(list(common.walk_pages(self.root)), [str(page)])

    def test_file_walk_can_ignore_suffix_case(self):
        upper = self.file('PAGE.HTML')
        lower = self.file('page.html')
        self.assertEqual(list(common.walk_files(self.root, '.html')), [str(lower)])
        self.assertEqual(
            set(common.walk_files(self.root, '.html', casefold=True)),
            {str(upper), str(lower)},
        )

    def test_site_fields(self):
        site = common.Site('/archive', 'https://example.org/2015/', '/2015')
        self.assertEqual(
            (site.root, site.url, site.sub),
            ('/archive', 'https://example.org/2015/', '/2015'),
        )
        self.assertEqual('example.org', site.host)

    def test_host_key_table(self):
        table = {
            'example.org': 'example.org',
            'EXAMPLE.ORG': 'example.org',
            'www.example.org': 'example.org',
            'WWW.Example.ORG': 'example.org',
            'example.org.': 'example.org',
            'example.org:80': 'example.org',
            'example.org:443': 'example.org',
            'example.org:8080': 'example.org:8080',
            'WWW.Example.ORG.:443': 'example.org',
            'www.example.org:8080': 'example.org:8080',
            'user@example.org': 'example.org',
            'user:secret@WWW.example.org:443': 'example.org',
        }
        for host, want in table.items():
            with self.subTest(host=host):
                self.assertEqual(want, common.host_key(host))

    def test_builds_embedded_host_key_matches(self):
        text = (Path(ROOT) / 'lib' / 'build.sh').read_text(encoding='utf-8')
        m = re.search(r'^def norm\(h\):\n(?:.*\n)*?(?=^host, base =)', text, re.M)
        self.assertIsNotNone(m, 'def norm is gone from lib/build.sh')
        namespace = {}
        exec(m.group(0), namespace)
        for host in (
            'example.org',
            'EXAMPLE.ORG',
            'www.example.org',
            'WWW.Example.ORG',
            'example.org.',
            'example.org:80',
            'example.org:443',
            'example.org:8080',
            'WWW.Example.ORG.:443',
            'www.example.org:8080',
        ):
            with self.subTest(host=host):
                self.assertEqual(common.host_key(host), namespace['norm'](host))
