"""Run an archive script against a disposable fixture with external I/O blocked."""

import contextlib
import io
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest
from unittest.mock import patch
import warnings

import sys
import urllib.request

from tests.test_links import ROOT, slurp

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import ownsite  # noqa: E402  (lib/fixup.py fetches the site's pages through it)


class ArchiveFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.site = self.work / '2010'
        self.reports = self.work / 'reports'
        self.reports.mkdir()
        self.fixture = Path(ROOT) / 'tests' / 'fixtures' / self.tool
        shutil.copytree(self.fixture / 'site', self.site)
        self.expected = Path(ROOT) / 'tests' / 'expected' / self.tool

    def run_tool(self, *args, wp=None, fetch=None):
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
            'https://example.org/2010/',
            '--reports',
            str(self.reports),
            *map(str, args),
        ]
        with (
            patch('sys.argv', argv),
            patch('subprocess.run', side_effect=wp or unexpected),
            patch('urllib.request.urlopen', side_effect=fetch or unexpected),
            patch.object(
                ownsite,
                'open_url',
                side_effect=lambda url, timeout=60, **kw: (fetch or unexpected)(
                    urllib.request.Request(url), timeout=timeout
                ),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            warnings.catch_warnings(),
        ):
            # The scripts use one-shot open(...).read() in several places.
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
