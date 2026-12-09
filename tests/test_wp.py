"""lib/wp.py: wp-cli JSON into the random-order report and protected.tsv."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))

import wp  # noqa: E402

SCRIPT = os.path.join(ROOT, 'lib', 'wp.py')

RECORD = {
    'where': 'Page A',
    'url': 'https://example.org/a/',
    'edit': 'https://example.org/wp-admin/post.php?post=1',
    'shortcode': '[gallery orderby="rand"]',
}


class RandomOrder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_formats_the_records_and_skips_a_bad_line(self):
        out = self.root / 'random-order.txt'
        lines = [json.dumps(RECORD), 'not json', json.dumps(RECORD)]
        self.assertEqual(2, wp.random_order(lines, out))
        self.assertEqual(
            'Page A  https://example.org/a/\n'
            '    edit: https://example.org/wp-admin/post.php?post=1\n'
            '    [gallery orderby="rand"]\n' * 2,
            out.read_text(encoding='utf-8'),
        )

    def test_the_count_is_edit_lines_like_grep(self):
        out = self.root / 'random-order.txt'
        record = dict(RECORD, edit='e\n    edit: an extra line')
        self.assertEqual(2, wp.random_order([json.dumps(record)], out))

    def test_cli_writes_the_file_and_prints_the_count(self):
        out = self.root / 'random-order.txt'
        p = subprocess.run(
            [sys.executable, '-I', SCRIPT, 'random-order', '--out', str(out)],
            input=json.dumps(RECORD) + '\n',
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual('1\n', p.stdout)
        self.assertIn('Page A  https://example.org/a/', out.read_text())


class ProtectedTsv(unittest.TestCase):
    def test_urls_and_passwords(self):
        out = io.StringIO()
        posts = [
            {'url': 'https://example.org/a/', 'post_password': 'a b&c'},
            {'url': 'https://example.org/b/'},
        ]
        wp.protected_tsv(io.StringIO(json.dumps(posts)), out)
        self.assertEqual(
            'https://example.org/a/\tpost_password=a+b%26c\n'
            'https://example.org/b/\t-\n',
            out.getvalue(),
        )

    def test_an_empty_answer_writes_nothing(self):
        out = io.StringIO()
        wp.protected_tsv(io.StringIO('null'), out)
        self.assertEqual('', out.getvalue())

    def test_cli_writes_the_tsv(self):
        posts = [{'url': 'https://example.org/a/', 'post_password': 'x'}]
        p = subprocess.run(
            [sys.executable, '-I', SCRIPT, 'protected-tsv'],
            input=json.dumps(posts),
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual('https://example.org/a/\tpost_password=x\n', p.stdout)


if __name__ == '__main__':
    unittest.main()
