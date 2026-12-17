"""lib/routes.py: routes.json from what the build found, and the nginx rules
and block made from it. tests/expected/routes/nginx.txt is the text the build wrote into
nginx blocks before routes.json existed, so existing snippets do not change.
Regenerate after a deliberate change with
UPDATE_EXPECTED=1 python3 -m unittest tests.test_routes, then review the diff.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.archive_fixture import ROOT

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import common  # noqa: E402
import report  # noqa: E402
import routes  # noqa: E402

ROUTES = Path(ROOT) / 'lib' / 'routes.py'
FIXTURE = Path(ROOT) / 'tests' / 'fixtures' / 'routes'
EXPECTED = Path(ROOT) / 'tests' / 'expected' / 'routes'
DIVIDER = '\n----- next piece -----\n'


def run(*args):
    return subprocess.run(
        [sys.executable, '-I', str(ROUTES), *map(str, args)],
        capture_output=True,
        check=True,
    )


class Exceptions(unittest.TestCase):
    def test_bad_input_and_an_unservable_archive_raise(self):
        with self.assertRaises(common.UsageError):
            routes.apache_rules({'path': '2015', 'deny': ['dotfiles', 'php']}, '/h')
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(report.Unusable):
                routes.load(tmp)


class Routes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.routes = Path(temporary.name) / 'routes.json'

    def write(self, *flags, protect=()):
        p = run(
            'write',
            '--out',
            self.routes,
            '--path',
            '/2015/',
            *flags,
            '--redirection',
            FIXTURE / 'redirection.tsv',
            '--moved',
            FIXTURE / 'moved.tsv',
            '--protect',
            *protect,
        )
        return p.stdout.decode().split(), p.stderr.decode()

    def nginx(self):
        out = run(
            'nginx',
            '--routes',
            self.routes,
            '--htpasswd',
            '/etc/nginx/htpasswd-example.org',
        ).stdout
        self.assertTrue(out.endswith(b'\0'))
        return out.decode().split('\0')[:-1]

    def apache(self, *args):
        return run(
            'apache',
            '--routes',
            self.routes,
            '--htpasswd',
            '/etc/apache2/.htpasswd',
            *args,
        ).stdout.decode()

    def test_routes_json(self):
        counts, warnings = self.write(
            '--plain-permalinks', '--flash-to-mp4', protect=['/2015/protected/']
        )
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
        self.assertIn(
            {
                'from': '/2015/odd-code/',
                'to': '/2015/',
                'code': 301,
                'source': 'redirection',
            },
            r['redirects'],
        )  # a code nginx cannot redirect with becomes 301
        self.assertIn(
            {
                'from': '/2015/old-gallery/',
                'to': '/2015/gallery/',
                'code': 302,
                'source': 'redirection',
            },
            r['redirects'],
        )
        self.assertNotIn('/2015/a"b', [x['from'] for x in r['redirects']])

    def test_nginx_rules_unchanged(self):
        self.write(
            '--plain-permalinks',
            '--query-loop-pages',
            '--flash-to-mp4',
            protect=['/2015/protected/', '/2015/secret/'],
        )
        actual = DIVIDER.join(self.nginx())
        expected = EXPECTED / 'nginx.txt'
        if os.environ.get('UPDATE_EXPECTED'):
            expected.write_bytes(actual.encode())
        self.assertEqual(expected.read_bytes().decode(), actual)

    def test_nothing_to_route(self):
        self.write()
        pieces = self.nginx()
        self.assertEqual('', pieces[0])  # pretty permalinks: no query rule
        self.assertTrue(pieces[1].startswith('\n    # Redirects carried over'))
        self.assertEqual(
            2, sum('WordPress redirected this old address' in p for p in pieces[2:])
        )
        self.assertEqual(4, len(pieces))

    def test_apache_rules_unchanged(self):
        self.write(
            '--plain-permalinks',
            '--query-loop-pages',
            '--flash-to-mp4',
            protect=['/2015/protected/', '/2015/secret/'],
        )
        actual = self.apache()
        expected = EXPECTED / 'apache.txt'
        if os.environ.get('UPDATE_EXPECTED'):
            expected.write_bytes(actual.encode())
        self.assertEqual(expected.read_bytes().decode(), actual)

    def test_apache_covers_every_rule(self):
        self.write(
            '--plain-permalinks',
            '--query-loop-pages',
            '--flash-to-mp4',
            protect=['/2015/protected/', '/2015/secret/'],
        )
        a = self.apache()
        for rule in (
            'Options -Indexes',
            'RewriteRule (^|/)\\.(?!well-known/) - [F,L]',
            'RewriteRule \\.php$ - [R=404,L]',
            'RewriteCond %{QUERY_STRING} ^([A-Za-z0-9_.%=&+-]+)$',
            'RewriteCond %{QUERY_STRING} ^(query-[0-9]+-page=[0-9]+)$',
            'RewriteRule ^(.*/)?$ $1index.html@%1.html [L]',
            'RewriteRule ^(.+)\\.(flv|f4v)$ /2015/$1.mp4 [R=301,L]',
            'RedirectMatch 301 ^/2015/old\\-about/$ /2015/about/',
            'RewriteCond %{QUERY_STRING} ^p=3$',
            'RewriteRule ^$ /2015/news/ [R=301,QSD,L]',
            '<If "%{REQUEST_URI} =~ m#^/2015/protected/#">',
            '<If "%{REQUEST_URI} =~ m#^/2015/secret/#">',
            'AuthUserFile /etc/apache2/.htpasswd',
        ):
            self.assertIn(rule, a)
        self.assertEqual(1, a.count('# BEGIN static-archive /2015/'))
        self.assertEqual(1, a.count('# END static-archive /2015/'))

    def test_apache_uses_the_default_htpasswd(self):
        self.write(protect=['/2015/protected/'])
        p = run('apache', '--routes', self.routes)
        self.assertIn(b'AuthUserFile /etc/apache2/.htpasswd', p.stdout)

    def test_apache_same_file_every_run(self):
        self.write('--plain-permalinks', '--query-loop-pages')
        first = self.apache()
        self.assertEqual(first, self.apache())

    def test_apache_lost_required_rule_exits_nonzero(self):
        self.write('--plain-permalinks')
        r = json.loads(self.routes.read_text(encoding='utf-8'))
        r['deny'].append('cgi')
        self.routes.write_text(json.dumps(r), encoding='utf-8')
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'apache',
                '--routes',
                str(self.routes),
            ],
            capture_output=True,
        )
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(b'', p.stdout)
        self.assertIn(b'cgi', p.stderr)

    def test_apache_requires_both_deny_rules(self):
        self.write()
        r = json.loads(self.routes.read_text(encoding='utf-8'))
        r['deny'] = ['dotfiles']
        self.routes.write_text(json.dumps(r), encoding='utf-8')
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'apache',
                '--routes',
                str(self.routes),
            ],
            capture_output=True,
        )
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(b'', p.stdout)
        self.assertIn(b'php', p.stderr)

    def test_apache_refuses_a_routes_file_it_cannot_read(self):
        missing = self.routes.parent / 'missing.json'
        for path, why in ((missing, b'cannot read'), (self.routes, b'cannot read')):
            if path == self.routes:
                self.routes.write_text('{not json', encoding='utf-8')
            p = subprocess.run(
                [
                    sys.executable,
                    '-I',
                    str(ROUTES),
                    'apache',
                    '--routes',
                    str(path),
                ],
                capture_output=True,
            )
            self.assertEqual(2, p.returncode)
            self.assertEqual(b'', p.stdout)
            self.assertIn(why, p.stderr)

    def test_apache_skips_an_optional_rule_it_cannot_express(self):
        self.write()
        r = json.loads(self.routes.read_text(encoding='utf-8'))
        r['redirects'].append(
            {'from': '/2015/x/', 'to': '/2015/y/', 'code': 399, 'source': 'moved'}
        )
        self.routes.write_text(json.dumps(r), encoding='utf-8')
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'apache',
                '--routes',
                str(self.routes),
            ],
            capture_output=True,
        )
        self.assertEqual(0, p.returncode)
        self.assertNotIn(b'x/', p.stdout)
        self.assertIn(b'399', p.stderr)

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
        run(
            'write',
            '--out',
            self.archive / '.archive' / 'routes.json',
            '--path',
            '/2015/',
            '--query-loop-pages',
            '--moved',
            FIXTURE / 'moved.tsv',
            '--protect',
            '/2015/protected/',
        )
        (self.archive / '.archive' / 'report.json').write_text(
            json.dumps({'install': '/var/www/example.org/public_html/2015'}),
            encoding='utf-8',
        )

    def block(self, *args):
        return run(
            'block',
            '--archive',
            self.archive,
            '--root',
            '/var/www/example.org/static',
            '--htpasswd',
            '/etc/nginx/htpasswd-example.org',
            *args,
        ).stdout.decode()

    def test_whole_block_unchanged(self):
        """Every kind of rule, in one whole block. tests/expected/routes/block.txt
        is what build.sh's own new_block printed before this moved here, so the
        blocks on servers stay as they are (the date is DATE), and the line
        saying which build the block serves."""
        run(
            'write',
            '--out',
            self.archive / '.archive' / 'routes.json',
            '--path',
            '/2015/',
            '--plain-permalinks',
            '--query-loop-pages',
            '--flash-to-mp4',
            '--redirection',
            FIXTURE / 'redirection.tsv',
            '--moved',
            FIXTURE / 'moved.tsv',
            '--protect',
            '/2015/protected/',
            '/2015/secret/',
        )
        actual = re.sub(
            r'(made by wp-static-archive on )\d{4}-\d{2}-\d{2}', r'\1DATE', self.block()
        )
        expected = EXPECTED / 'block.txt'
        if os.environ.get('UPDATE_EXPECTED'):
            expected.write_bytes(actual.encode())
        self.assertEqual(expected.read_bytes().decode(), actual)

    def test_new_block(self):
        b = self.block()
        self.assertTrue(b.startswith('# BEGIN static-archive /2015/\n'))
        self.assertTrue(b.endswith('}\n# END static-archive /2015/\n'))
        self.assertIn(
            'from /var/www/example.org/public_html/2015.\n', b
        )  # the install, from report.json
        self.assertIn('    root /var/www/example.org/static;\n', b)
        self.assertIn('    location ~ /\\.    { deny all; }', b)
        self.assertIn('    location ^~ /2015/protected/ {', b)
        self.assertIn('query-[0-9]+-page', b)
        self.assertIn('from /elsewhere.', self.block('--from', '/elsewhere'))

    def test_kept_block_gets_what_it_lacks(self):
        kept = self.block()
        # a hand edit, a reworded comment, and the protected page's rule gone
        kept = kept.replace(
            '    index index.html;\n',
            '    index index.html;\n    expires 1d;   # by hand\n',
        )
        kept = kept.replace('# WordPress redirected this old address', '# moved')
        start = kept.index('    location ^~ /2015/protected/ {')
        kept = kept[:start] + kept[kept.index('    }\n', start) + 6 :]
        self.assertNotIn('/2015/protected/ {', kept)
        path = self.archive.parent / 'kept'
        path.write_text(kept, encoding='utf-8', newline='\n')
        merged = self.block('--kept', path)
        self.assertIn('    expires 1d;   # by hand\n', merged)
        self.assertEqual(1, merged.count('location ^~ /2015/protected/ {'))
        self.assertEqual(
            0, merged.count('# WordPress redirected this old address')
        )  # not added twice
        self.assertTrue(merged.endswith('    }\n}\n# END static-archive /2015/\n'))
        path.write_text(merged, encoding='utf-8', newline='\n')
        self.assertEqual(merged, self.block('--kept', path))  # nothing more to add

    def test_unknown_routes_is_no_block(self):
        routes = self.archive / '.archive' / 'routes.json'
        r = json.loads(routes.read_text(encoding='utf-8'))
        r['schema_version'] = 2
        routes.write_text(json.dumps(r), encoding='utf-8')
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'block',
                '--archive',
                str(self.archive),
                '--root',
                '/x',
                '--htpasswd',
                '/y',
            ],
            capture_output=True,
        )
        self.assertNotEqual(0, p.returncode)
        self.assertEqual(b'', p.stdout)
        self.assertIn(b'schema_version 2', p.stderr)

    def kept(self, edit):
        """routes.py block --kept on this archive's own block after EDIT, as a process."""
        path = self.archive.parent / 'kept'
        path.write_text(edit(self.block()), encoding='utf-8', newline='\n')
        return subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'block',
                '--archive',
                str(self.archive),
                '--root',
                '/var/www/example.org/static/2015.builds/20261206-101500',
                '--htpasswd',
                '/etc/nginx/htpasswd-example.org',
                '--kept',
                str(path),
            ],
            capture_output=True,
        )

    def test_kept_block_serves_the_new_folder(self):
        old = self.block()
        p = self.kept(lambda b: b)
        self.assertEqual(0, p.returncode, p.stderr)
        new = p.stdout.decode()
        changed = [(a, b) for a, b in zip(old.split('\n'), new.split('\n')) if a != b]
        self.assertEqual(
            [
                (
                    '    root /var/www/example.org/static;',
                    '    root /var/www/example.org/static/2015.builds/20261206-101500;',
                ),
                (
                    '    location = /2015/.wp-static-archive-generation { default_type text/plain; '
                    'return 200 "static"; }    # the build this block serves',
                    '    location = /2015/.wp-static-archive-generation { default_type text/plain; '
                    'return 200 "20261206-101500"; }    # the build this block serves',
                ),
            ],
            changed,
        )
        # a block from before the line: it gets one, after the root's own lines
        older = old.replace(changed[1][0] + '\n', '')
        p = self.kept(lambda b: older)
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(new, p.stdout.decode())
        # a root in a location inside it is not the block's own
        inner = old.replace('    root /var/www/example.org/static;\n', '').replace(
            '    index index.html;\n',
            '    index index.html;\n    location /2015/x/ {\n        root /x;\n    }\n',
        )
        p = self.kept(lambda b: inner)
        self.assertEqual(2, p.returncode)
        self.assertIn(b'no root of its own', p.stderr)

    def test_kept_block_never_serves_a_protected_page_open(self):
        def hand(body):
            return lambda b: b.replace(
                '    index index.html;\n', '    index index.html;\n' + body
            )

        # A location of its own for the protected page, by hand, without the login:
        # the merge used to count the page as protected. nginx -t passes it.
        for body in (
            '    location ^~ /2015/protected/ {   # by hand\n        expires 1d;\n    }\n',
            '    location /2015/protected/old/ { try_files $uri =404; }\n',
            '    location ^~ /2015/protected/ {\n        auth_basic off;\n    }\n',
            '    location ^~ /2015/protected/ {\n        auth_basic "off";\n    }\n',
            "    location ^~ /2015/protected/ {\n        auth_basic 'off';\n    }\n",
        ):
            p = self.kept(
                lambda b: hand(body)(
                    b.replace(
                        '    location ^~ /2015/protected/ {                       # behind the archive login\n'
                        '        auth_basic "Archive";\n'
                        '        auth_basic_user_file /etc/nginx/htpasswd-example.org;\n'
                        '    }\n',
                        '',
                    )
                )
            )
            self.assertEqual(2, p.returncode, body)
            self.assertEqual(b'', p.stdout)
            self.assertIn(b"without the archive's login: location", p.stderr)
        # With its own login, a redirect, or the whole archive behind one: fine.
        for body in (
            '    location ^~ /2015/protected/x/ {\n        auth_basic "Mine";\n'
            '        auth_basic_user_file /etc/nginx/other;\n    }\n',
            '    location = /2015/protected/old/ { return 301 /2015/protected/; }\n',
        ):
            self.assertEqual(0, self.kept(hand(body)).returncode, body)

        def whole(b):
            return hand(
                '    auth_basic "All";\n    auth_basic_user_file /etc/nginx/x;\n'
                '    location ^~ /2015/protected/y/ { expires 1d; }\n'
            )(b)

        self.assertEqual(0, self.kept(whole).returncode)

    def test_kept_block_with_a_login_only_in_part_of_a_location_is_refused(self):
        """Not an nginx parser, so what it can't tell is safe is refused: a
        return only under a condition, a login only in a location inside it or
        only for some methods, a location a regular expression can take."""
        ours = (
            '    location ^~ /2015/protected/ {                       # behind the archive login\n'
            '        auth_basic "Archive";\n'
            '        auth_basic_user_file /etc/nginx/htpasswd-example.org;\n'
            '    }\n'
        )
        refused = {
            'a conditional return': (
                ours,
                '    location ^~ /2015/protected/ {\n'
                '        if ($request_method = POST) {\n            return 405;\n        }\n'
                '        try_files $uri $uri/ =404;\n    }\n',
            ),
            'a login only inside': (
                ours,
                '    location ^~ /2015/protected/ {\n'
                '        location ^~ /2015/protected/x/ {\n'
                '            auth_basic "Archive";\n            auth_basic_user_file /y;\n'
                '        }\n    }\n',
            ),
            'a login only for POST': (
                ours,
                '    location ^~ /2015/protected/ {\n'
                '        limit_except GET { auth_basic "Archive"; auth_basic_user_file /y; }\n'
                '    }\n',
            ),
            'no ^~': (
                ours,
                '    location /2015/protected/ {\n        auth_basic "Archive";\n'
                '        auth_basic_user_file /y;\n    }\n',
            ),
            'a shorter location around it': (
                '',
                '    location ^~ /2015/prot {\n        expires 1d;\n    }\n',
            ),
        }
        for name, (old, new) in refused.items():
            p = self.kept(
                lambda b: (
                    b.replace(ours, new)
                    if old
                    else b.replace(
                        '    index index.html;\n', '    index index.html;\n' + new
                    )
                )
            )
            self.assertEqual(2, p.returncode, name)
            self.assertEqual(b'', p.stdout, name)
            self.assertIn(b"without the archive's login", p.stderr, name)
        for name, add in {
            'a regular expression turning it off': '    location ~ \\.pdf$ { auth_basic off; }\n',
            'a regular expression turning it "off"': '    location ~ \\.pdf$ { auth_basic "off"; }\n',
            'satisfy any': '    satisfy any;\n    allow all;\n',
            'a folder of its own': '    location ^~ /2015/open/ { alias /var/www/example.org/static/2015/protected/; }\n',
            'try_files into it': '    location ^~ /2015/open/ { try_files /2015/protected$uri =404; }\n',
            'rewrite ... break': '    location ^~ /2015/open/ { rewrite ^/2015/open/(.*)$ /2015/protected/$1 break; }\n',
        }.items():
            p = self.kept(
                lambda b: b.replace(
                    '    index index.html;\n', '    index index.html;\n' + add
                )
            )
            self.assertEqual(2, p.returncode, name)
            self.assertIn(b"without the archive's login", p.stderr, name)
        # the archive's own block, and one with ordinary hand edits: fine
        self.assertEqual(0, self.kept(lambda b: b).returncode)
        p = self.kept(
            lambda b: b.replace(
                '    index index.html;\n',
                '    index index.html;\n    expires 1d;\n'
                '    location ^~ /2015/old/ { return 301 /2015/; }\n',
            )
        )
        self.assertEqual(0, p.returncode, p.stderr)

    def test_exposed_knows_a_protected_path_with_no_rule(self):
        """The check, on its own: a block with no rule at all for a protected
        path (restore falls back to the block nginx has now) is exposed."""
        import importlib.util

        spec = importlib.util.spec_from_file_location('routes', ROUTES)
        routes = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(routes)
        b = self.block()
        self.assertEqual([], routes.exposed(b, ['/2015/protected/']))
        self.assertEqual(
            ['no ^~ location with the login for /2015/members/'],
            routes.exposed(b, ['/2015/protected/', '/2015/members/']),
        )


class ProtectedCount(unittest.TestCase):
    def test_counts_the_paths_behind_the_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes_file = Path(tmp) / 'routes.json'
            routes_file.write_text(
                json.dumps({'protected': ['/a/', '/b/']}), encoding='utf-8'
            )
            p = run('protected-count', '--routes', routes_file)
            self.assertEqual([b'2'], p.stdout.splitlines())

    def test_an_empty_list_is_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes_file = Path(tmp) / 'routes.json'
            routes_file.write_text(json.dumps({'protected': []}), encoding='utf-8')
            p = run('protected-count', '--routes', routes_file)
            self.assertEqual([b'0'], p.stdout.splitlines())

    def test_a_missing_file_fails(self):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                str(ROUTES),
                'protected-count',
                '--routes',
                os.path.join(ROOT, 'tests', 'no-such-routes.json'),
            ],
            capture_output=True,
        )
        self.assertNotEqual(0, p.returncode)
