"""Offline modernize fixtures. Regenerate expected files after a deliberate change
with UPDATE_EXPECTED=1 python3 -m unittest tests.test_modernize, then review the diff.
"""

import contextlib
import hashlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
from pathlib import Path

from tests.archive_fixture import ROOT, ArchiveFixture, slurp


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
            shutil.copyfile(
                self.fixture / 'cache' / name,
                self.cache / hashlib.sha1(url.encode()).hexdigest(),
            )

    def modernize(self, themes=None):
        return self.run_tool(
            '--cache', self.cache, '--themes', themes or self.fixture / 'themes'
        )

    def test_lightboxes_and_jquery(self):
        self.modernize()
        self.assert_expected(
            'lightbox-single.html',
            'lightbox-group.html',
            'gallery/lightbox-nextgen.html',
            'lightbox-image.html',
            'jquery-inline.html',
            'jquery-external.html',
            'jquery-data.html',
        )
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
        self.assertEqual(
            ['archive-lightbox.js'], re.findall(r'<script src="([^"]*)"', page)
        )
        self.assertNotIn('jquery', page.lower())
        self.assertEqual(1, page.count('<script id="archive-wheel">'))

    def test_fonts(self):
        self.modernize()
        self.assert_expected(
            'fonts/page.html', 'fonts/page.css', 'archive-fonts/fonts-14162c5e5f.css'
        )
        self.assertEqual(
            (self.fixture / 'cache' / 'font.woff2').read_bytes(),
            (self.site / 'archive-fonts' / 's_fixture_font.woff2').read_bytes(),
        )

    def test_widgets(self):
        self.modernize()
        self.assert_expected('widgets.html')

    def test_share_buttons(self):
        self.modernize()
        self.assert_expected('share.html')
        page = (self.site / 'share.html').read_text(encoding='utf-8')
        for gone in (
            'sharer.php',
            'twitter.com/share',
            'plus.google.com/share',
            'shareArticle',
            'pinmarklet',
            'intent/',
            'social-button',
            'fa-twitter',
        ):
            self.assertNotIn(gone, page)
        for kept in (
            'Follow @ExampleGame',
            '#ExConf13',
            '(#ExConf19)',
            'Post about us',
            'https://twitter.com/ExampleGame/status/123',
            'https://www.linkedin.com/in/someone/',
            '<ul class="menu"></ul>',
        ):  # an empty list that held no share buttons stays
            self.assertIn(kept, page)
        self.assertNotIn('Tweet #ExConf13', page)

    def test_theme_scope(self):
        self.modernize()
        self.assert_expected('theme-match.html', 'theme-other.html')

    def test_preloader_and_media_editor(self):
        self.modernize()
        self.assert_expected('public-editor.html', 'no-editor.html')

    def test_eventum_and_visual_composer(self):
        self.modernize()
        self.assert_expected('eventum.html', 'vc-tabs.html')
        page = slurp(self.site / 'eventum.html')
        self.assertEqual([], re.findall(r'<script[^>]*\bsrc=', page))
        for gone in (
            'jquery',
            'bootstrap',
            'loopcounter',
            'main.js',
            'js_composer_front.min.js',
            'flexslider-min',
            'id="countdown-timer"',
            'dashicons',
            'buttons.min',
            'vc_lte_ie9',
        ):
            self.assertNotIn(gone, page)
        for kept in (
            'js_composer.min.css',
            '<h2 class="countdown-timer-title">The Conference</h2>',
            '<style>.site-header.sticky{background:#222}</style>',
            'class="flex-next"',
            '<div class="archive-strip wpb_gallery_slides',
            '.archive-strip>.slides{',
        ):
            self.assertIn(kept, page)
        self.assertEqual(1, page.count('<script id="archive-eventum">'))
        self.assertEqual(1, page.count('<script id="archive-vc">'))
        # tabs need Visual Composer's own script, and an icon keeps Dashicons
        tabs = slurp(self.site / 'vc-tabs.html')
        self.assertIn('js_composer_front.min.js', tabs)
        self.assertIn('jquery.min.js', tabs)
        self.assertIn('dashicons.min.css', tabs)
        self.assertNotIn('archive-vc', tabs)

    def test_unused_nextgen_styles(self):
        self.modernize()
        self.assert_expected('nextgen-css.html', 'nextgen-icons.html')
        page = slurp(self.site / 'nextgen-css.html')
        for gone in (
            'shadowbox.css',
            'trigger_buttons.css',
            'video_play_overlay.css',
            'FontAwesome',
            'slick',
        ):
            self.assertNotIn(gone, page)
        for kept in ('ngg_basic_slideshow.css', 'nextgen_basic_thumbnails.css'):
            self.assertIn(kept, page)
        # a page that uses an icon, a trigger button or the slider keeps their styles
        icons = slurp(self.site / 'nextgen-icons.html')
        for kept in ('trigger_buttons.css', 'FontAwesome/css/all.min.css', 'slick.css'):
            self.assertIn(kept, icons)

    def test_fix_list_skips_rules(self):
        fixes = self.work / 'fixes.txt'
        fixes.write_text(
            '# turned off for one page\n'
            'why: the page still needs jQuery\n'
            'skip: jquery\n'
            'files: jquery-data.html\n'
            '\n'
            'why: no photo viewer on this site\n'
            'skip: lightbox\n'
            '\n'
            'why: matches no file\n'
            'skip: fonts\n'
            'files: nowhere/**\n',
            encoding='utf-8',
        )
        self.run_tool(
            '--cache', self.cache, '--themes', self.fixture / 'themes', '--fixes', fixes
        )
        self.assertIn('jquery.min', slurp(self.site / 'jquery-data.html'))
        self.assertFalse((self.site / 'archive-lightbox.js').exists())
        counts = dict(
            line.split('\t')
            for line in slurp(self.reports / 'modernize-skips.tsv').splitlines()
        )
        self.assertEqual({'2', '6', '9'}, set(counts))  # each rule by its first line
        self.assertEqual('1', counts['2'])
        self.assertGreater(int(counts['6']), 1)
        self.assertEqual('0', counts['9'])

    def test_fix_list_names_an_unknown_rule(self):
        fixes = self.work / 'fixes.txt'
        fixes.write_text('why: typo\nskip: jqeury\n', encoding='utf-8')
        spec = importlib.util.spec_from_file_location(
            'modernize_under_test', Path(ROOT) / 'lib' / 'modernize.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        argv = [
            '--site',
            str(self.site),
            '--sub',
            '/2010',
            '--url',
            'https://example.org/2010/',
            '--reports',
            str(self.reports),
            '--cache',
            str(self.cache),
            '--themes',
            str(self.fixture / 'themes'),
            '--fixes',
            str(fixes),
        ]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, module.main(argv))
        self.assertIn('skip: jqeury is not a modernize rule', err.getvalue())

    def test_second_run_reports_no_changes(self):
        self.assertGreater(int(self.modernize()['MODERNIZED']), 0)
        self.assertEqual('0', self.modernize()['MODERNIZED'])

    def test_render_noise(self):
        page = self.site / 'noise' / 'index.html'
        page.parent.mkdir()
        a, b = (
            '664d7754ee82c164f817ac45beb6af8e-21444724200',
            '664d7754ee82c164f817ac45beb6af8e-9239096270',
        )
        page.write_text(
            '<html><head><style>\n\t\t/* Cached: December 4, 2026 at 1:36pm */\n\t\tp{}\n</style></head>'
            f'<body><div id="ngg-slideshow-{a}"></div><div id="ngg-slideshow-{b}"></div>'
            f'<a href="#ngg-slideshow-{a}">again</a>\n'
            '<!-- #tablepress-symposium_participants from cache -->\n<table></table>'
            '<script id="iawm-link-fixer-front-link-checker-js-extra">'
            'var iawmlfArchivedLinks = {"links":"[]","linkCheckNonce":"017df6516a",'
            '"restUrl":"https://example.org/wp-json/iawmlf/v1/link-check"};</script>'
            '<script id="iawm-link-fixer-front-link-checker-js" '
            'src="/wp-content/plugins/internet-archive-wayback-machine-link-fixer/'
            'assets/js/build/front_link_checker.js"></script>'
            '<span hidden class="__iawmlf-post-loop-links" data-iawmlf-links="[{&quot;id&quot;:1,'
            '&quot;last_checked&quot;:{&quot;date&quot;:&quot;2026-12-05T19:36:37+00:00&quot;}}]"></span>'
            '<span class="kept" data-x="1">kept</span></body></html>',
            encoding='utf-8',
        )
        self.modernize()
        text = slurp(page)
        self.assertIn('id="ngg-slideshow-664d7754ee82c164f817ac45beb6af8e-1"', text)
        self.assertIn('id="ngg-slideshow-664d7754ee82c164f817ac45beb6af8e-2"', text)
        self.assertIn(
            'href="#ngg-slideshow-664d7754ee82c164f817ac45beb6af8e-1"', text
        )  # same id, same number
        self.assertNotIn('Cached:', text)
        self.assertNotIn('from cache', text)
        self.assertIn('<table></table>', text)
        self.assertNotIn('iawmlf', text.lower())
        self.assertNotIn('front_link_checker', text)
        self.assertNotIn('data-iawmlf-links', text)
        self.assertIn('<span class="kept" data-x="1">kept</span>', text)
        self.assertIn(
            "the Internet Archive link fixer's per-page link data removed",
            slurp(self.reports / 'modernize.txt'),
        )

    def test_http_youtube_frames_load_over_https(self):
        self.modernize()
        self.assert_expected('youtube-http.html')
        page = slurp(self.site / 'youtube-http.html')
        self.assertIn('src="https://www.youtube.com/embed/abcDEF12345"', page)
        self.assertIn("src='https://youtube-nocookie.com/embed/xyz98765432", page)
        # another host's frame and a link to YouTube stay as they were
        self.assertIn('src="http://player.example.org/embed/12345"', page)
        self.assertIn('href="http://www.youtube.com/watch?v=abcDEF12345"', page)
        self.assertIn(
            'youtube-http.html: YouTube frame (http://, blocked on https pages) -> https://',
            slurp(self.reports / 'modernize.txt'),
        )

    def test_old_google_maps_frame(self):
        self.modernize()
        self.assert_expected('google-map-frame.html')
        page = slurp(self.site / 'google-map-frame.html')
        self.assertNotIn('<iframe src="http://maps.google', page)
        self.assertNotIn('View larger map', page)  # the caption links to the map now
        # the paragraph that held only the map and its link is the figure now
        self.assertIn('<h2>Venue</h2>\n<figure class="archive-map">', page)
        self.assertIn(
            'bbox=18.26235,57.62712,18.31508,57.65349&amp;layer=mapnik"', page
        )  # z=14 around ll=, no pin
        self.assertIn('style="height:217px;max-width:512px"', page)
        self.assertIn(
            '<a href="https://www.openstreetmap.org/search?query=Wisby%20Strand%2C%20Strandv%C3%A4gen%204'
            '%2CVisby%2C%20Sweden#map=14/57.640302/18.288717">Wisby Strand, Strandvägen 4,Visby, Sweden</a>',
            page,
        )
        self.assertIn(
            'Find us here: <figure class="archive-map">', page
        )  # maps.google.se, no place: a map link
        self.assertIn(
            '<a href="https://www.openstreetmap.org/#map=12/57.6/18.3">Open the map in OpenStreetMap</a>',
            page,
        )
        self.assertIn(
            'https://maps.google.com/maps?q=Somewhere&amp;output=embed', page
        )  # no centre: left alone
        self.assertIn(
            '<p><a href="http://maps.google.com/maps?q=Wisby+Strand">Wisby Strand</a></p>',
            page,
        )  # a link works

    def test_font_weights_of_a_variable_font_merge(self):
        def face(family, style, weight, file, rng='U+0000-00FF'):
            return (
                f"/* latin */\n@font-face {{\n  font-family: '{family}';\n  font-style: {style};\n"
                f"  font-weight: {weight};\n  src: url(archive-fonts/{file}.woff2) format('woff2');\n"
                f'  unicode-range: {rng};\n}}\n'
            )

        css = ''.join(
            face('Roboto', s, w, f'r-{s}')
            for s in ('normal', 'italic')
            for w in range(100, 1000, 100)
        )
        css += face('Roboto', 'normal', 400, 'r-normal', 'U+0100-024F')  # alone: stays
        css += face('Lato', 'normal', 400, 'lato') + face(
            'Lato', 'normal', 700, 'lato'
        )  # a gap: stays
        css += face('Oswald', 'normal', 400, 'o-400') + face(
            'Oswald', 'normal', 500, 'o-500'
        )  # two files
        page = self.site / 'faces.html'
        page.write_text(
            f'<html><head><style>\n{css}</style></head><body><p>x</p></body></html>',
            encoding='utf-8',
        )
        self.modernize()
        text = slurp(page)
        self.assertEqual(2 + 1 + 2 + 2, text.count('@font-face'))
        for style in ('normal', 'italic'):
            self.assertIn(
                f'font-style: {style};\n  font-weight: 100 900;\n  src: url(archive-fonts/r-{style}.woff2)',
                text,
            )
        self.assertEqual(2, text.count('font-weight: 100 900;'))
        self.assertEqual(
            text.count('/* latin */'), text.count('@font-face')
        )  # each kept rule keeps its comment
        for kept in ('lato.woff2', 'o-400.woff2', 'o-500.woff2', 'font-weight: 700;'):
            self.assertIn(kept, text)
        self.modernize()
        self.assertEqual(text, slurp(page))

    def test_import_leaves_the_arguments_alone(self):
        result = subprocess.run(
            [
                sys.executable,
                '-c',
                f'import sys; sys.path.insert(0, {str(Path(ROOT) / "lib")!r}); '
                'import modernize',
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual('', result.stdout)
        self.assertEqual('', result.stderr)
        self.assertEqual(0, result.returncode)

    def test_main_twice_starts_clean(self):
        spec = importlib.util.spec_from_file_location(
            'modernize_under_test', Path(ROOT) / 'lib' / 'modernize.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        argv = [
            '--site',
            str(self.site),
            '--sub',
            '/2010',
            '--url',
            'https://example.org/2010/',
            '--reports',
            str(self.reports),
            '--cache',
            str(self.cache),
            '--themes',
            str(self.fixture / 'themes'),
        ]
        first = io.StringIO()
        with contextlib.redirect_stdout(first):
            self.assertEqual(0, module.main(argv))
        self.assertNotEqual('MODERNIZED=0', first.getvalue().strip())
        second = io.StringIO()
        with contextlib.redirect_stdout(second):
            self.assertEqual(0, module.main(argv))
        self.assertEqual('MODERNIZED=0', second.getvalue().strip())
        self.assertEqual('', slurp(self.reports / 'modernize.txt'))
