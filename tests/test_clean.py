"""The HTML clean-up rules, one before/after fixture per rule and their order."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))

import clean  # noqa: E402


class HeadTags(unittest.TestCase):
    def test_wordpress_links_and_scripts(self):
        page = (
            '<html><head>'
            '<link rel="EditURI" type="application/rsd+xml" href="https://example.org/xmlrpc.php?rsd">\n'
            '<link rel="alternate" type="application/rss+xml" title="Feed" href="/2010/feed/">\n'
            '<link rel="alternate" type="text/html" href="/2010/other/">\n'
            '<link rel="stylesheet" href="style.css">'
            '</head><body>'
            '<script>window._wpemojiSettings = {};</script>\n'
            '<script>var keep = "plain";</script>'
            '<script type="text/html" id="tmpl-media-frame"><b>{{ data.url }}</b></script>\n'
            '<iframe class="wp-embedded-content" src="/2010/post/embed/" sandbox></iframe>\n'
            '<script src="keep.js"></script>'
            '</body></html>'
        )
        cleaned = clean.head_tags(page)
        self.assertNotIn('EditURI', cleaned)
        self.assertNotIn('rss+xml', cleaned)
        self.assertNotIn('_wpemojiSettings', cleaned)
        self.assertNotIn('tmpl-media-frame', cleaned)
        self.assertNotIn('wp-embedded-content', cleaned)
        self.assertIn(
            '<link rel="alternate" type="text/html" href="/2010/other/">', cleaned
        )
        self.assertIn('<link rel="stylesheet" href="style.css">', cleaned)
        self.assertIn('var keep = "plain"', cleaned)
        self.assertIn('<script src="keep.js"></script>', cleaned)


class ImageLinks(unittest.TestCase):
    def test_soft_404_pages_point_at_the_real_name(self):
        page = (
            '<img src="photo.JPG.html#top">'
            '<a href="movie.mp4.html">a film</a>'
            '<a href="page.html">a page</a>'
            '<img src="archive.zip.html">'
        )
        cleaned = clean.image_links(page)
        self.assertIn('src="photo.JPG#top"', cleaned)
        self.assertIn('href="movie.mp4"', cleaned)
        self.assertIn('href="page.html"', cleaned)
        self.assertIn('src="archive.zip"', cleaned)
        self.assertNotIn('.html#top', cleaned)


class AssetNames(unittest.TestCase):
    def test_version_suffix_files_are_renamed(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'style.css@v=1').write_text('body{}', encoding='utf-8')
            (site / 'PHOTO.PNG@2x').write_text('x', encoding='utf-8')
            clean.asset_names_site(str(site))
            self.assertTrue((site / 'style.css').is_file())
            self.assertTrue((site / 'PHOTO.PNG').is_file())
            self.assertFalse((site / 'style.css@v=1').exists())
            self.assertFalse((site / 'PHOTO.PNG@2x').exists())

    def test_an_existing_target_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'style.css').write_text('the real file', encoding='utf-8')
            (site / 'style.css@v=2').write_text('the copy', encoding='utf-8')
            clean.asset_names_site(str(site))
            self.assertEqual('the real file', (site / 'style.css').read_text())
            self.assertFalse((site / 'style.css@v=2').exists())

    def test_a_file_without_the_pattern_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'notes.txt@draft').write_text('keep', encoding='utf-8')
            clean.asset_names_site(str(site))
            self.assertTrue((site / 'notes.txt@draft').is_file())


class AssetRefs(unittest.TestCase):
    def test_version_suffix_leaves_the_reference(self):
        page = (
            '<link rel="stylesheet" href="style.css@ver=6.9.12">'
            '<script src="app.js@1"></script>'
            '<a href="photo.jpg@2x.png">a photo</a>'
            '<link href="font.woff2@x">'
            '<a href="page.html@v">a page, not an asset</a>'
        )
        cleaned = clean.asset_refs(page)
        self.assertIn('href="style.css"', cleaned)
        self.assertIn('src="app.js"', cleaned)
        self.assertIn('href="photo.jpg"', cleaned)
        self.assertIn('href="font.woff2"', cleaned)
        self.assertIn('href="page.html@v"', cleaned)


class SearchForms(unittest.TestCase):
    def test_forms_widgets_and_themes(self):
        page = (
            '<body>'
            '<form action="/2010/" method="get"><input name="s" type="search"></form>\n'
            '<form action="/2010/"><input name="search" type="text"></form>'
            '<div class="widget widget_search"><h2>Search</h2>'
            '<form action="/2010/"><input name="s"></form></div>\n'
            '<div class="toggle-wrapper search-toggle-wrapper">\n'
            '<button aria-label="Search"></button><!-- .search-toggle -->\n</div>\n'
            '<button class="toggle search-toggle" aria-label="Search"></button><!-- .search-toggle -->\n'
            '<div class="search-modal is-visible">\n'
            '<div class="search-modal-inner">form</div><!-- .search-modal-inner -->\n'
            '</div><!-- .menu-modal -->\n'
            '<p>kept</p>'
            '</body>'
        )
        cleaned = clean.search_forms(page)
        self.assertNotIn('name="s"', cleaned)
        self.assertNotIn('widget_search', cleaned)
        self.assertNotIn('search-toggle-wrapper', cleaned)
        self.assertNotIn('toggle search-toggle', cleaned)
        self.assertNotIn('search-modal', cleaned)
        self.assertIn('<form action="/2010/"><input name="search"', cleaned)
        self.assertIn('<p>kept</p>', cleaned)


class SiteLinks(unittest.TestCase):
    def test_own_endpoints_only(self):
        page = (
            '<body>'
            '<a href="https://EXAMPLE.ORG/2010/feed/">own feed</a>'
            '<a href="/2010/feed">own feed, no slash</a>'
            '<a href="https://example.org/2010/news/wp-login.php?action=login">login</a>'
            '<a href="https://example.org/2010/wp-json/wp/v2/posts">api</a>'
            '<a href="https://example.org/2010/wp-admin/">admin</a>'
            '<a href="https://other.example/2010/feed/">another site</a>'
            '<a href="https://example.org/2011/feed/">another path</a>'
            '<a href="https://example.org/2010/news/">a page</a>'
            '<img src="/2010/feed/icon.png">'
            '</body>'
        )
        cleaned = clean.site_links(page, 'example.org', '/2010/')
        for gone in (
            'https://EXAMPLE.ORG/2010/feed/',
            'href="/2010/feed"',
            '/2010/news/wp-login.php?action=login',
            '/2010/wp-json/wp/v2/posts',
            '/2010/wp-admin/',
        ):
            self.assertNotIn(gone, cleaned)
        self.assertIn('https://other.example/2010/feed/', cleaned)
        self.assertIn('https://example.org/2011/feed/', cleaned)
        self.assertIn('https://example.org/2010/news/', cleaned)
        self.assertIn('<img src="/2010/feed/icon.png">', cleaned)
        self.assertEqual(8, cleaned.count('<a'))


class Mark(unittest.TestCase):
    def test_generator_and_note(self):
        page = (
            '<html><head>\n'
            '<meta name="generator" content="WordPress 6.9">\n'
            '<meta name="generator" content="other">\n'
            '<link rel="stylesheet" href="style.css"></head><body></body></html>'
        )
        mark = (
            '<!-- archive $1 \\ literal -->\n<meta name="generator" content="archive">'
        )
        marked = clean.mark_page(page, mark)
        self.assertNotIn('WordPress 6.9', marked)
        self.assertNotIn('content="other"', marked)
        self.assertEqual(1, marked.count(mark))
        self.assertTrue(marked.startswith('<html><head>\n' + mark + '\n<link'))
        self.assertNotIn('<header>', marked)  # only the head element

    def test_only_the_first_head(self):
        page = '<head><head><script></script></head>'
        mark = 'MARK'
        marked = clean.mark_page(page, mark)
        self.assertEqual(1, marked.count(mark))


class ProtectedNote(unittest.TestCase):
    def test_password_form_becomes_a_note(self):
        page = (
            '<p>Before</p><form action="https://example.org/2010/wp-login.php?action=postpass" method="post">'
            '<input name="post_password"></form><p>After</p>'
        )
        cleaned = clean.protected_note(page)
        self.assertNotIn('postpass', cleaned)
        self.assertEqual(1, cleaned.count(clean.PROTECTED_NOTE))
        self.assertIn('<p>Before</p>', cleaned)
        self.assertIn('<p>After</p>', cleaned)


class Order(unittest.TestCase):
    def test_search_form_before_links_and_mark_last(self):
        page = (
            '<html><head><meta name="generator" content="WordPress">'
            '<link rel="alternate" type="application/rss+xml" href="https://example.org/2010/feed/">'
            '</head><body>'
            '<form action="/2010/"><input name="s">'
            '<a href="https://example.org/2010/feed/">inside the form</a></form>'
            '<a href="https://example.org/2010/feed/">outside the form</a>'
            '<a href="https://other.example/2010/feed/">elsewhere</a>'
            '</body></html>'
        )
        mark = '<!-- archive -->\n<meta name="generator" content="archive">'
        cleaned = clean.mark_page(clean.clean_html(page, 'example.org', '/2010/'), mark)
        self.assertNotIn('name="s"', cleaned)
        self.assertNotIn('inside the form', cleaned)
        self.assertNotIn('href="https://example.org/2010/feed/"', cleaned)
        self.assertIn('outside the form', cleaned)
        self.assertIn('https://other.example/2010/feed/', cleaned)
        self.assertNotIn('content="WordPress"', cleaned)
        self.assertTrue(cleaned.startswith('<html><head>\n' + mark))


class Cli(unittest.TestCase):
    def test_html_mark_and_protected_note_write_the_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / 'sub').mkdir()
            (site / 'index.html').write_text(
                '<html><head><meta name="generator" content="WordPress">'
                '<link rel="alternate" type="application/rss+xml" href="/2010/feed/"></head>'
                '<body><form><input name="s"></form></body></html>',
                encoding='utf-8',
            )
            (site / 'sub/index.html').write_text(
                '<html><head></head><body>no search</body></html>', encoding='utf-8'
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(
                    0,
                    clean.main(
                        [
                            'html',
                            '--site',
                            str(site),
                            '--host',
                            'example.org',
                            '--path',
                            '/2010/',
                        ]
                    ),
                )
            self.assertIn('SEARCH=1', out.getvalue())
            page = (site / 'index.html').read_text(encoding='utf-8')
            self.assertNotIn('name="s"', page)
            self.assertNotIn('rss+xml', page)
            self.assertEqual(
                0,
                clean.main(['mark', '--site', str(site), '--mark', '<!-- archive -->']),
            )
            self.assertIn(
                '<!-- archive -->',
                (site / 'sub/index.html').read_text(encoding='utf-8'),
            )
            protected = site / 'protected.html'
            protected.write_text(
                '<form action="/2010/wp-login.php?action=postpass"><input name="post_password"></form>',
                encoding='utf-8',
            )
            self.assertEqual(0, clean.main(['protected-note', str(protected)]))
            self.assertIn(clean.PROTECTED_NOTE, protected.read_text(encoding='utf-8'))

    def test_image_links_and_asset_refs_write_pages_and_stylesheets(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            page = site / 'index.html'
            page.write_text(
                '<img src="photo.png.html"><link href="style.css@v=1">',
                encoding='utf-8',
            )
            sheet = site / 'style.css'
            sheet.write_text('body{background:url("photo.png.html")}', encoding='utf-8')
            self.assertEqual(0, clean.main(['image-links', '--site', str(site)]))
            self.assertEqual(
                '<img src="photo.png"><link href="style.css@v=1">',
                page.read_text(encoding='utf-8'),
            )
            self.assertEqual(0, clean.main(['asset-refs', '--site', str(site)]))
            self.assertIn('href="style.css"', page.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()


class Canonical(unittest.TestCase):
    BASE = 'https://example.org/2015/'

    def url(self, href, page='index.html'):
        return clean.canonical_url(href, page, self.BASE)

    def test_saved_file_becomes_the_public_address(self):
        self.assertEqual(self.url('index.html'), 'https://example.org/2015/')
        self.assertEqual(
            self.url('index.html', 'news/old-post/index.html'),
            'https://example.org/2015/news/old-post/',
        )
        self.assertEqual(
            self.url('../index.html', 'news/page/2/index.html'),
            'https://example.org/2015/news/page/',
        )
        self.assertEqual(
            self.url('./', 'about/index.html'), 'https://example.org/2015/about/'
        )

    def test_plain_permalinks_get_their_query_back(self):
        self.assertEqual(
            self.url('index.html@p=12.html'), 'https://example.org/2015/?p=12'
        )
        self.assertEqual(
            self.url('index.html@page_id=5&amp;lang=sv.html'),
            'https://example.org/2015/?page_id=5&lang=sv',
        )

    def test_escaped_names_are_quoted_once(self):
        self.assertEqual(
            self.url('caf%C3%A9/index.html'), 'https://example.org/2015/caf%C3%A9/'
        )

    def test_root_relative_gets_the_origin(self):
        self.assertEqual(self.url('/2015/about/'), 'https://example.org/2015/about/')

    def test_left_alone(self):
        for href in (
            'https://example.org/2015/',
            'http://example.org/2015/',
            '//example.org/2015/',
            '',
            '../index.html',
            'index.html?x=1',
        ):
            with self.subTest(href=href):
                self.assertIsNone(self.url(href))

    def test_page_rewrite_is_idempotent_and_keeps_other_links(self):
        page = (
            '<head><link rel="stylesheet" href="style.css">\n'
            '<link href="index.html@p=3&amp;cat=1.html" rel=\'canonical\' />\n'
            '<link rel="canonical-ish" href="index.html">\n'
            '<a rel="canonical" href="index.html">not a link tag</a></head>'
        )
        fixed, changed = clean.canonical(page, 'index.html', self.BASE)
        self.assertIn(
            '<link href="https://example.org/2015/?p=3&amp;cat=1" rel=\'canonical\' />',
            fixed,
        )
        self.assertIn('<link rel="stylesheet" href="style.css">', fixed)
        self.assertIn('<link rel="canonical-ish" href="index.html">', fixed)
        self.assertIn('<a rel="canonical" href="index.html">', fixed)
        self.assertEqual(len(changed), 1)
        again, changed = clean.canonical(fixed, 'index.html', self.BASE)
        self.assertEqual(again, fixed)
        self.assertEqual(changed, [])

    def test_site_writes_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp, 'site')
            (site / 'about').mkdir(parents=True)
            (site / 'index.html').write_text(
                '<link rel="canonical" href="index.html" />', encoding='utf-8'
            )
            (site / 'about' / 'index.html').write_text(
                '<link rel="canonical" href="https://example.org/2015/about/" />',
                encoding='utf-8',
            )
            report = Path(tmp, 'canonical.txt')
            with contextlib.redirect_stdout(io.StringIO()) as out:
                status = clean.main(
                    [
                        'canonical',
                        '--site',
                        str(site),
                        '--url',
                        self.BASE,
                        '--report',
                        str(report),
                    ]
                )
            self.assertEqual(status, 0)
            self.assertEqual(out.getvalue().strip(), 'CANONICAL=1')
            self.assertEqual(
                report.read_text(encoding='utf-8'),
                'index.html: index.html -> https://example.org/2015/\n',
            )
            self.assertIn(
                'href="https://example.org/2015/"',
                (site / 'index.html').read_text(encoding='utf-8'),
            )
