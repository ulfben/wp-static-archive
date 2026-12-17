"""Run an archive script against a disposable fixture with external I/O blocked."""

import contextlib
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import unittest
import urllib.request
import warnings
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _case_sensitive():
    """Whether files can differ only by letter case (not on Windows or, by
    default, macOS). Tests of letter-case repairs need it."""
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, 'a'), 'w').close()
        return not os.path.exists(os.path.join(d, 'A'))


CASE_SENSITIVE = _case_sensitive()
NOT_CASE_SENSITIVE = 'needs a file system where names can differ only by letter case'
NO_UNIX_MODES = os.name != 'posix'  # Windows has no Unix permission bits


def slurp(f):
    with open(f, encoding='utf-8') as fh:
        return fh.read()


def nginx_here():
    sys.path.insert(0, os.path.join(ROOT, 'lib'))
    import serve

    try:
        serve.find_nginx()
        return os.name == 'posix'
    except serve.Unservable:
        return False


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


class ArchiveFixture(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, 'lib'))
        import ownsite  # lib/fixup.py fetches the site's pages through it

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.site = self.work / '2010'
        self.reports = self.work / 'reports'
        self.reports.mkdir()
        self.fixture = Path(ROOT) / 'tests' / 'fixtures' / self.tool
        shutil.copytree(self.fixture / 'site', self.site)
        self.expected = Path(ROOT) / 'tests' / 'expected' / self.tool
        self.ownsite = ownsite

    def run_tool(self, *args, wp=None, fetch=None, url='https://example.org/2010/'):
        def unexpected(*args, **kwargs):
            self.fail(f'unexpected external call: {args!r}')

        script = Path(ROOT) / 'lib' / (self.tool + '.py')
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = [
            str(script),
            '--site',
            str(self.site),
            '--sub',
            '/2010',
            '--url',
            url,
            '--reports',
            str(self.reports),
            *map(str, args),
        ]
        with (
            patch('sys.argv', argv),
            patch('subprocess.run', side_effect=wp or unexpected),
            patch('urllib.request.urlopen', side_effect=fetch or unexpected),
            patch.object(
                self.ownsite,
                'open_url',
                side_effect=lambda url, timeout=60, **kw: (fetch or unexpected)(
                    urllib.request.Request(url), timeout=timeout
                ),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            warnings.catch_warnings(),
        ):
            # modernize still reads its fix list with a one-shot open().
            warnings.simplefilter('ignore', ResourceWarning)
            try:
                runpy.run_path(str(script), run_name='__main__')
            except SystemExit as exc:
                if exc.code != 0:
                    raise
        self.assertEqual(stderr.getvalue(), '')
        return dict(line.split('=', 1) for line in stdout.getvalue().splitlines())

    def assert_expected(self, *paths):
        for path in paths:
            with self.subTest(path=path):
                actual = slurp(self.site / path)
                expected = self.expected / path
                if os.environ.get('UPDATE_EXPECTED'):
                    expected.parent.mkdir(parents=True, exist_ok=True)
                    expected.write_text(actual, encoding='utf-8', newline='\n')
                self.assertEqual(slurp(expected), actual)
