"""lib/routes.py: routes.json from what the build found, and the nginx rules
made from it. tests/expected/routes/nginx.txt is the text the build wrote into
nginx blocks before routes.json existed, so existing snippets do not change.
Regenerate after a deliberate change with
UPDATE_EXPECTED=1 python3 -m unittest tests.test_routes, then review the diff.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.test_links import ROOT

ROUTES = Path(ROOT) / 'lib' / 'routes.py'
FIXTURE = Path(ROOT) / 'tests' / 'fixtures' / 'routes'
EXPECTED = Path(ROOT) / 'tests' / 'expected' / 'routes'
DIVIDER = '\n----- next piece -----\n'


def run(*args):
    return subprocess.run([sys.executable, '-I', str(ROUTES), *map(str, args)],
                          capture_output=True, check=True)


class Routes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.routes = Path(temporary.name) / 'routes.json'

    def write(self, *flags, protect=()):
        p = run('write', '--out', self.routes, '--path', '/2015/', *flags,
                '--redirection', FIXTURE / 'redirection.tsv', '--moved', FIXTURE / 'moved.tsv',
                '--protect', *protect)
        return p.stdout.decode().split(), p.stderr.decode()

    def nginx(self):
        out = run('nginx', '--routes', self.routes, '--htpasswd', '/etc/nginx/htpasswd-example.org').stdout
        self.assertTrue(out.endswith(b'\0'))
        return out.decode().split('\0')[:-1]

    def test_routes_json(self):
        counts, warnings = self.write('--plain-permalinks', '--flash-to-mp4', protect=['/2015/protected/'])
        self.assertEqual(['REDIRECTS=3', 'MOVED_REDIRECTS=2'], counts)
        # outside the archive's path, or a space that would end the nginx directive
        self.assertIn("skipped redirect '/elsewhere/'", warnings)
        self.assertIn("skipped redirect '/2015/bad path/'", warnings)
        r = json.loads(self.routes.read_text(encoding='utf-8'))
        self.assertEqual('/2015/', r['path'])
        self.assertTrue(r['plain_permalinks'])
        self.assertFalse(r['query_loop_pagination'])
        self.assertTrue(r['flash_to_mp4'])
        self.assertEqual(['/2015/protected/'], r['protected'])
        self.assertIn({'from': '/2015/odd-code/', 'to': '/2015/', 'code': 301, 'source': 'redirection'},
                      r['redirects'])          # a code nginx cannot redirect with becomes 301
        self.assertIn({'from': '/2015/old-gallery/', 'to': '/2015/gallery/', 'code': 302,
                       'source': 'redirection'}, r['redirects'])
        self.assertNotIn('/2015/a"b', [x['from'] for x in r['redirects']])

    def test_nginx_rules_unchanged(self):
        self.write('--plain-permalinks', '--query-loop-pages', '--flash-to-mp4',
                   protect=['/2015/protected/', '/2015/secret/'])
        actual = DIVIDER.join(self.nginx())
        expected = EXPECTED / 'nginx.txt'
        if os.environ.get('UPDATE_EXPECTED'):
            expected.write_bytes(actual.encode())
        self.assertEqual(expected.read_bytes().decode(), actual)

    def test_nothing_to_route(self):
        self.write()
        pieces = self.nginx()
        self.assertEqual('', pieces[0])                      # pretty permalinks: no query rule
        self.assertTrue(pieces[1].startswith('\n    # Redirects carried over'))
        self.assertEqual(2, sum('WordPress redirected this old address' in p for p in pieces[2:]))
        self.assertEqual(4, len(pieces))

    def test_same_file_every_build(self):
        self.write('--plain-permalinks')
        first = self.routes.read_bytes()
        self.write('--plain-permalinks')
        self.assertEqual(first, self.routes.read_bytes())
