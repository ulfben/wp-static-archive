"""Offline regression checks for references in WordPress-rendered content."""

from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock


VERIFY = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'lib' / 'verify.py'))


class VerifyReferences(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.wp = Path(directory.name) / 'wp'
        self.archive = Path(directory.name) / 'archive'
        self.wp.mkdir()
        self.archive.mkdir()
        self.site = VERIFY['Site'](
            'example.org',
            '/2015/',
            self.wp,
            self.archive,
            [('example.org', '/2015/', self.wp, self.archive)],
        )
        self.base = 'https://example.org/2015/'

    def check_references(self, markup):
        cross = {}
        for ref in VERIFY['refs'](markup):
            self.site.check_ref(ref, self.base, 'fixture page', cross)
        self.assertEqual(cross, {})

    def test_nothing_to_check_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(VERIFY['main'].__globals__, {'REPORTS': tmp}):
                with self.assertRaises(Exception) as e:
                    VERIFY['main']([], [])
        self.assertEqual('UsageError', type(e.exception).__name__)
        self.assertEqual('no archives matched', str(e.exception))

    def test_bare_email_is_not_a_file(self):
        self.check_references('<a href="contact@example.org">E-mail the team</a>')
        self.assertEqual(self.site.counts, {})

    def test_bare_domain_is_not_a_file(self):
        self.check_references('<a href="example.net">Visit our other site</a>')
        self.assertEqual(self.site.counts, {})

    def test_own_host_forms_resolve_to_this_site(self):
        for url in (
            'https://example.org/2015/about/',
            'https://EXAMPLE.ORG/2015/about/',
            'https://www.example.org/2015/about/',
            'https://example.org./2015/about/',
            'https://example.org:80/2015/about/',
            'https://example.org:443/2015/about/',
            'https://WWW.Example.ORG.:443/2015/about/',
        ):
            with self.subTest(url=url):
                self.assertEqual(('about/', ''), self.site.rel_of(url))
        self.assertIsNone(self.site.rel_of('https://example.org:8080/2015/about/'))

    def test_existing_domain_like_file_is_still_checked(self):
        (self.wp / 'example.net').touch()
        self.check_references('<a href="example.net">Download</a>')
        self.assertEqual(self.site.counts.get('files lost'), 1)

    def test_json_report_lists_problems(self):
        self.assertTrue(self.site.as_json()['ok'])
        (self.wp / 'example.net').touch()
        self.check_references('<a href="example.net">Download</a>')
        r = self.site.as_json()
        self.assertFalse(r['ok'])
        self.assertEqual(1, r['problems'])
        self.assertEqual(1, r['counts']['files_lost'])
        self.assertEqual(self.site.problem_lines, r['problem_lines'])
        self.assertEqual(1, len(r['problem_lines']))

    def test_url_with_spaces_does_not_add_a_truncated_reference(self):
        # The truncated path exists in WordPress, so the bogus reference
        # would report FILE LOST even though the linked PDF survived.
        (self.wp / 'talk.v1').touch()
        (self.archive / 'talk.v1 slides.pdf').touch()
        for name in ('talk.v1 slides.pdf', 'talk.v1%20slides.pdf'):
            with self.subTest(name=name):
                self.site.counts.clear()
                self.check_references(f'<a href="{self.base}{name}">Slides</a>')
                self.assertEqual(self.site.counts, {'files referenced': 1})

    def test_embedded_flash_reference_is_still_checked(self):
        (self.wp / 'talk.flv').touch()
        self.check_references(
            '<param name="flashvars" value="file=https%3A%2F%2Fexample.org%2F2015%2Ftalk.flv">'
        )
        self.assertEqual(self.site.counts.get('files lost'), 1)

    def test_a_google_map_link_replaced_by_the_map_figure_is_not_lost(self):
        content = (
            '<p>Find us here.</p><p><iframe src="http://maps.google.com/maps?ll=57.6,18.3&amp;output=embed">'
            '</iframe><br /><small><a href="http://maps.google.com/maps?ll=57.6,18.3">View larger map</a>'
            '</small></p>'
        )
        post = {
            'id': 5,
            'type': 'page',
            'url': self.base + 'about/',
            'title': 'About',
            'content': content,
            'comments': [],
        }
        (self.archive / 'about').mkdir()
        page = self.archive / 'about' / 'index.html'
        for figure, lost in (
            ('<figure class="archive-map"><iframe></iframe></figure>', 0),
            ('', 1),
        ):
            with self.subTest(figure=bool(figure)):
                page.write_text(
                    f'<html><body><h1>About</h1><p>Find us here.</p>{figure}</body></html>',
                    encoding='utf-8',
                )
                self.site.counts.clear()
                self.site.check_posts([post])
                self.assertEqual(self.site.counts.get('text missing', 0), lost)
