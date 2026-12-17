"""lib/sites.py: the list of sites, short names, and the one-time import from nginx."""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import common  # noqa: E402
import sites  # noqa: E402
from sites import Site  # noqa: E402

from tests.archive_fixture import NO_UNIX_MODES  # noqa: E402


def site(url, status='live'):
    return Site(url, '/srv/wp', '/srv/static', status)


KNOWN = [
    site('https://conf.example/2015/'),
    site('https://conf.example/2016/'),
    site('https://awards.example/gga09/'),
    site('https://other.example/2015/'),
    site('https://blog.example/'),
]


class Names(unittest.TestCase):
    def test_a_site_by_url_name_path_or_host(self):
        self.assertEqual(
            sites.find(KNOWN, 'https://conf.example/2016').name, 'conf.example/2016'
        )
        self.assertEqual(
            sites.find(KNOWN, 'conf.example/2016/').name, 'conf.example/2016'
        )
        self.assertEqual(sites.find(KNOWN, '2016').name, 'conf.example/2016')
        self.assertEqual(sites.find(KNOWN, 'gga09').name, 'awards.example/gga09')
        self.assertEqual(
            sites.find(KNOWN, 'blog.example').name, 'blog.example'
        )  # a root install

    def test_a_path_two_hosts_share_is_refused(self):
        with self.assertRaises(sites.Unknown) as e:
            sites.find(KNOWN, '2015')
        self.assertIn('conf.example/2015', str(e.exception))
        self.assertIn('other.example/2015', str(e.exception))
        self.assertEqual(sites.find(KNOWN, 'other.example/2015').host, 'other.example')

    def test_an_unknown_name_suggests_close_ones(self):
        with self.assertRaises(sites.Unknown) as e:
            sites.find(KNOWN, 'gga90')
        self.assertIn('did you mean gga09', str(e.exception))

    def test_host_and_path_of_a_root_install(self):
        root = site('https://blog.example/')
        self.assertEqual(
            (root.host, root.path, root.sub, root.name),
            ('blog.example', '/', '', 'blog.example'),
        )


class List(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = tmp.name

    def test_record_adds_then_updates_one_line(self):
        sites.record(
            'https://conf.example/2015',
            '/srv/wp/2015',
            '/tmp/out',
            'built',
            self.config,
        )
        sites.record(
            'https://conf.example/2014/',
            '/srv/wp/2014',
            '/srv/static/2014',
            'live',
            self.config,
        )
        sites.record(
            'https://conf.example/2015/',
            '/srv/wp/2015',
            '/srv/static/2015',
            'live',
            self.config,
        )
        found = sites.load(self.config)
        self.assertEqual(
            [s.name for s in found], ['conf.example/2014', 'conf.example/2015']
        )
        self.assertEqual(
            found[1],
            Site(
                'https://conf.example/2015/', '/srv/wp/2015', '/srv/static/2015', 'live'
            ),
        )
        path = os.path.join(self.config, 'sites')
        text = open(path, encoding='utf-8').read()
        self.assertTrue(text.startswith('# Sites archived by wp-static-archive'))
        if not NO_UNIX_MODES:
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(
            [n for n in os.listdir(self.config) if n.startswith('.sites.')], []
        )

    def test_a_hand_edited_list_is_read_and_a_broken_line_named(self):
        path = os.path.join(self.config, 'sites')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(
                '# mine\n\nhttps://conf.example/2015/\t/srv/wp\t/srv/static/2015\tlive\n'
            )
        self.assertEqual(len(sites.load(self.config)), 1)
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write('https://conf.example/2016/ /srv/wp /srv/static/2016 live\n')
        with self.assertRaises(common.UsageError) as e:
            sites.load(self.config)
        self.assertIn('sites:4', str(e.exception))

    def test_a_bad_site_url_is_refused_at_the_row(self):
        path = os.path.join(self.config, 'sites')
        for url in ('conf.example/2015/', 'https:///2015/', 'ftp://conf.example/2015/'):
            with self.subTest(url=url):
                with open(path, 'w', encoding='utf-8') as fh:
                    fh.write(f'# mine\n\n{url}\t/srv/wp\t/srv/static\tlive\n')
                with self.assertRaises(common.UsageError) as exc:
                    sites.load(self.config)
                self.assertIn(f'{path}:3: not a site URL', str(exc.exception))

    def test_a_hand_edited_url_without_a_trailing_slash_is_normalized(self):
        path = os.path.join(self.config, 'sites')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('http://conf.example:8080\t/srv/wp\t/srv/static\tlive\n')
            fh.write(
                'https://conf.example/2015\t/srv/wp/2015\t/srv/static/2015\tlive\n'
            )
        root, subsite = sites.load(self.config)
        self.assertEqual(root.url, 'http://conf.example:8080/')
        self.assertEqual((root.host, root.path), ('conf.example:8080', '/'))
        self.assertEqual(subsite.url, 'https://conf.example/2015/')
        self.assertEqual(subsite.name, 'conf.example/2015')

    def test_import_from_the_blocks_this_tool_wrote(self):
        nginx = os.path.join(self.config, 'nginx')
        os.makedirs(os.path.join(nginx, 'snippets'))
        with open(
            os.path.join(nginx, 'snippets', 'static-archive-conf.example.conf'),
            'w',
            encoding='utf-8',
        ) as fh:
            for year in ('2015', '2016'):
                fh.write(
                    f'# BEGIN static-archive /{year}/\n'
                    f'# Static archive made by wp-static-archive on 2026-12-04 from /srv/wp/{year}.\n'
                    f'location ^~ /{year}/ {{\n    root /srv/static;\n}}\n# END static-archive /{year}/\n'
                )
        with open(
            os.path.join(nginx, 'snippets', 'static-archive-.conf'),
            'w',
            encoding='utf-8',
        ):
            pass
        found = sites.from_nginx(nginx)
        self.assertEqual(
            found[0],
            Site(
                'https://conf.example/2015/',
                '/srv/wp/2015',
                os.path.join('/srv/static', '2015'),
                'live',
            ),
        )
        self.assertEqual(len(found), 2)


class Overlap(unittest.TestCase):
    def test_another_sites_folder_around_or_inside_is_named(self):
        known = [
            Site(
                'https://example.org/2015/', '/srv/wp/2015', '/srv/static/2015', 'live'
            ),
            Site(
                'https://example.org/2016/', '/srv/wp/2016', '/srv/static/2016', 'live'
            ),
            Site('https://new.example/', '/srv/new', '', 'built'),
        ]

        def names(url, folder):
            return [s.name for s in sites.overlapping(known, url, folder)]

        self.assertEqual(
            names('https://example.org/2015/', '/srv/static/2015'), []
        )  # its own
        self.assertEqual(
            names('https://example.org/2017/', '/srv/static/2015'), ['example.org/2015']
        )
        self.assertEqual(
            names('https://example.org/2017/', '/srv/static'),
            ['example.org/2015', 'example.org/2016'],
        )
        self.assertEqual(
            names('https://example.org/2017/', '/srv/static/2015/x'),
            ['example.org/2015'],
        )
        self.assertEqual(names('https://example.org/2017/', '/srv/static/2015x'), [])
        self.assertEqual(names('https://example.org/2017/', '/srv/static/2017'), [])


if __name__ == '__main__':
    unittest.main()
