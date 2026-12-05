"""lib/routes.py: routes.json from what the build found, and the nginx rules
and block made from it. tests/expected/routes/nginx.txt is the text the build wrote into
nginx blocks before routes.json existed, so existing snippets do not change.
Regenerate after a deliberate change with
UPDATE_EXPECTED=1 python3 -m unittest tests.test_routes, then review the diff.
"""
import json
import os
import re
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


class Block(unittest.TestCase):
    """routes.py block: the whole nginx block, from the archive folder alone."""
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.archive = Path(temporary.name) / '2015'
        (self.archive / '.archive').mkdir(parents=True)
        run('write', '--out', self.archive / '.archive' / 'routes.json', '--path', '/2015/',
            '--query-loop-pages', '--moved', FIXTURE / 'moved.tsv', '--protect', '/2015/protected/')
        (self.archive / '.archive' / 'report.json').write_text(
            json.dumps({'install': '/var/www/example.org/public_html/2015'}), encoding='utf-8')

    def block(self, *args):
        return run('block', '--archive', self.archive, '--root', '/var/www/example.org/static',
                   '--htpasswd', '/etc/nginx/htpasswd-example.org', *args).stdout.decode()

    def test_whole_block_unchanged(self):
        """Every kind of rule, in one whole block. tests/expected/routes/block.txt
        is what build.sh's own new_block printed before this moved here, so the
        blocks on servers stay as they are (the date is DATE)."""
        run('write', '--out', self.archive / '.archive' / 'routes.json', '--path', '/2015/',
            '--plain-permalinks', '--query-loop-pages', '--flash-to-mp4',
            '--redirection', FIXTURE / 'redirection.tsv', '--moved', FIXTURE / 'moved.tsv',
            '--protect', '/2015/protected/', '/2015/secret/')
        actual = re.sub(r'(made by wp-static-archive on )\d{4}-\d{2}-\d{2}', r'\1DATE', self.block())
        expected = EXPECTED / 'block.txt'
        if os.environ.get('UPDATE_EXPECTED'):
            expected.write_bytes(actual.encode())
        self.assertEqual(expected.read_bytes().decode(), actual)

    def test_new_block(self):
        b = self.block()
        self.assertTrue(b.startswith('# BEGIN static-archive /2015/\n'))
        self.assertTrue(b.endswith('}\n# END static-archive /2015/\n'))
        self.assertIn('from /var/www/example.org/public_html/2015.\n', b)    # the install, from report.json
        self.assertIn('    root /var/www/example.org/static;\n', b)
        self.assertIn('    location ~ /\\.    { deny all; }', b)
        self.assertIn('    location ^~ /2015/protected/ {', b)
        self.assertIn('query-[0-9]+-page', b)
        self.assertIn('from /elsewhere.', self.block('--from', '/elsewhere'))

    def test_kept_block_gets_what_it_lacks(self):
        kept = self.block()
        # a hand edit, a reworded comment, and the protected page's rule gone
        kept = kept.replace('    index index.html;\n', '    index index.html;\n    expires 1d;   # by hand\n')
        kept = kept.replace('# WordPress redirected this old address', '# moved')
        start = kept.index('    location ^~ /2015/protected/ {')
        kept = kept[:start] + kept[kept.index('    }\n', start) + 6:]
        self.assertNotIn('/2015/protected/ {', kept)
        path = self.archive.parent / 'kept'
        path.write_text(kept, encoding='utf-8', newline='\n')
        merged = self.block('--kept', path)
        self.assertIn('    expires 1d;   # by hand\n', merged)
        self.assertEqual(1, merged.count('location ^~ /2015/protected/ {'))
        self.assertEqual(0, merged.count('# WordPress redirected this old address'))   # not added twice
        self.assertTrue(merged.endswith('    }\n}\n# END static-archive /2015/\n'))
        path.write_text(merged, encoding='utf-8', newline='\n')
        self.assertEqual(merged, self.block('--kept', path))                     # nothing more to add

    def test_unknown_routes_is_no_block(self):
        routes = self.archive / '.archive' / 'routes.json'
        r = json.loads(routes.read_text(encoding='utf-8'))
        r['schema_version'] = 2
        routes.write_text(json.dumps(r), encoding='utf-8')
        p = subprocess.run([sys.executable, '-I', str(ROUTES), 'block', '--archive', str(self.archive),
                            '--root', '/x', '--htpasswd', '/y'], capture_output=True)
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(b'', p.stdout)
        self.assertIn(b'schema_version 2', p.stderr)
