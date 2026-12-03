"""Offline modernize fixtures. Regenerate expected files after a deliberate change
with UPDATE_EXPECTED=1 python3 -m unittest tests.test_modernize, then review the diff.
"""
import hashlib
from pathlib import Path
import re
import shutil

from tests.archive_fixture import ArchiveFixture
from tests.test_links import ROOT, slurp


class Modernize(ArchiveFixture):
    tool = 'modernize'

    def setUp(self):
        super().setUp()
        self.cache = self.work / 'fonts'
        self.cache.mkdir()
        entries = {
            'https://fonts.googleapis.com/css2?family=Fixture': 'fixture.css',
            'https://fonts.gstatic.com/s/fixture/font.woff2': 'font.woff2',
        }
        for url, name in entries.items():
            shutil.copyfile(self.fixture / 'cache' / name,
                            self.cache / hashlib.sha1(url.encode()).hexdigest())

    def modernize(self, themes=None):
        return self.run_tool('--cache', self.cache, '--themes', themes or self.fixture / 'themes')

    def test_lightboxes_and_jquery(self):
        self.modernize()
        self.assert_expected('lightbox-single.html', 'lightbox-group.html',
                             'gallery/lightbox-nextgen.html', 'lightbox-image.html',
                             'jquery-inline.html', 'jquery-external.html', 'jquery-data.html')
        viewer_file = self.site / 'archive-lightbox.js'
        self.assertTrue(viewer_file.is_file(), 'missing archive-lightbox.js')
        viewer = slurp(viewer_file)
        self.assertEqual(slurp(Path(ROOT) / 'lib' / 'viewer.js'), viewer)
        self.assertIn("document.createElement('dialog')", viewer)
        self.assertIn('dlg.showModal()', viewer)

    def test_slideshow_and_menu(self):
        self.modernize(Path(ROOT) / 'themes')
        self.assert_expected('slideshow-menu.html')

    def test_web_studio_theme(self):
        self.modernize(Path(ROOT) / 'themes')
        self.assert_expected('web-studio.html')
        page = slurp(self.site / 'web-studio.html')
        # only the photo viewer is left, and jQuery goes even though the viewer
        # (written by an earlier page here) mentions jQuery in a comment
        self.assertTrue((self.site / 'archive-lightbox.js').is_file())
        self.assertEqual(['archive-lightbox.js'], re.findall(r'<script src="([^"]*)"', page))
        self.assertNotIn('jquery', page.lower())
        self.assertEqual(1, page.count('<script id="archive-wheel">'))

    def test_fonts(self):
        self.modernize()
        self.assert_expected('fonts/page.html', 'fonts/page.css',
                             'archive-fonts/fonts-14162c5e5f.css')
        self.assertEqual((self.fixture / 'cache' / 'font.woff2').read_bytes(),
                         (self.site / 'archive-fonts' / 's_fixture_font.woff2').read_bytes())

    def test_widgets(self):
        self.modernize()
        self.assert_expected('widgets.html')

    def test_share_buttons(self):
        self.modernize()
        self.assert_expected('share.html')
        page = (self.site / 'share.html').read_text(encoding='utf-8')
        for gone in ('sharer.php', 'twitter.com/share', 'plus.google.com/share', 'shareArticle',
                     'pinmarklet', 'intent/', 'social-button', 'fa-twitter'):
            self.assertNotIn(gone, page)
        for kept in ('Follow @ExampleGame', '#ExConf13', '(#ExConf19)', 'Post about us',
                     'https://twitter.com/ExampleGame/status/123', 'https://www.linkedin.com/in/someone/',
                     '<ul class="menu"></ul>'):     # an empty list that held no share buttons stays
            self.assertIn(kept, page)
        self.assertNotIn('Tweet #ExConf13', page)

    def test_theme_scope(self):
        self.modernize()
        self.assert_expected('theme-match.html', 'theme-other.html')

    def test_preloader_and_media_editor(self):
        self.modernize()
        self.assert_expected('public-editor.html', 'no-editor.html')

    def test_second_run_reports_no_changes(self):
        self.assertGreater(int(self.modernize()['MODERNIZED']), 0)
        self.assertEqual('0', self.modernize()['MODERNIZED'])
