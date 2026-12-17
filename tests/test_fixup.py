"""Offline fixup fixtures. Regenerate expected files after a deliberate change
with UPDATE_EXPECTED=1 python3 -m unittest tests.test_fixup, then review the diff.
"""

import contextlib
import importlib.util
import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import common  # noqa: E402

from tests.archive_fixture import (
    CASE_SENSITIVE,
    NOT_CASE_SENSITIVE,
    ROOT,
    ArchiveFixture,
    slurp,
)


class Fixup(ArchiveFixture):
    tool = 'fixup'

    def setUp(self):
        super().setUp()
        self.install = self.work / 'install'
        shutil.copytree(self.fixture / 'install', self.install)
        self.fixes = self.work / 'fixes.txt'
        shutil.copyfile(self.fixture / 'fixes.txt', self.fixes)

    def fixup(self, *args, **stubs):
        return self.run_tool(
            '--wp',
            self.install,
            '--idmap',
            self.fixture / 'idmap.tsv',
            '--fixes',
            self.fixes,
            *args,
            **stubs,
        )

    @unittest.skipUnless(CASE_SENSITIVE, NOT_CASE_SENSITIVE)  # Photo.jpg vs photo.JPG
    def test_link_repairs(self):
        out = self.fixup()
        self.assert_expected('links/index.html', 'styles/main.css', 'styles/copied.css')
        self.assertEqual('0', out['MISSING'])

    def test_one_host_rule_for_own_links(self):
        page = self.site / 'own-host/index.html'
        page.parent.mkdir()
        page.write_text(
            '<a href="https://WWW.Example.ORG.:443/2010/links/index.html">own</a>'
            '<a href="https://example.org:8080/2010/links/index.html">elsewhere</a>'
            '<a href="ftp://example.org/2010/links/index.html">not the web site</a>',
            encoding='utf-8',
        )
        self.fixup(url='https://WWW.Example.ORG.:443/2010/')
        text = page.read_text(encoding='utf-8')
        self.assertIn('href="../links/index.html"', text)
        self.assertIn('href="https://example.org:8080/2010/links/index.html"', text)
        self.assertIn('href="ftp://example.org/2010/links/index.html"', text)

    def test_a_moved_page_keeps_its_relative_urls_without_a_fix(self):
        # wget saved a page under an old address; the move puts it at the real
        # one at the same depth, so its url() still resolves and rewriting it
        # would give the very same text. That is not a fix, and is not logged.
        (self.reports / 'wget.log').write_text(
            '--2026-01-01 00:00:00--  https://example.org/2010/people/jane-doe/\n'
            ' URL:https://example.org/2010/speaker/jane-doe/ [followed] -> '
            '"2010/people/jane-doe/index.html" [200]\n',
            encoding='utf-8',
        )
        page = (
            '<!DOCTYPE html><html><head><style>'
            'body{background:url("../../wp-content/themes/t/images/guest.png")}'
            '</style></head><body>Jane</body></html>'
        )
        saved = self.site / 'people/jane-doe/index.html'
        saved.parent.mkdir(parents=True)
        saved.write_text(page, encoding='utf-8')
        out = self.fixup()
        self.assertEqual('0', out['MISSING'])
        moved_page = self.site / 'speaker/jane-doe/index.html'
        self.assertEqual(page, moved_page.read_text(encoding='utf-8'))
        fixes = slurp(self.reports / 'fixes.txt')
        self.assertIn(
            'people/jane-doe/index.html -> speaker/jane-doe/index.html '
            '(moved to its real address)',
            fixes,
        )
        self.assertNotIn('speaker/jane-doe/index.html:', fixes)

    def test_a_trackback_link_is_a_redirect_not_a_missing_page(self):
        # WordPress answers a post's trackback address with a redirect to the
        # post. The mirror rejects the address (it also takes a POST), so the
        # link has no file; it must become a redirect, not a broken link.
        page = self.site / 'trackback-links/index.html'
        page.parent.mkdir()
        page.write_text(
            '<a href="../post/trackback/">trackbacks</a> '
            '<a href="../post/trackback">trackbacks, no slash</a>',
            encoding='utf-8',
        )
        out = self.fixup()
        self.assertEqual('0', out['MISSING'])
        redirects = slurp(self.reports / 'redirects.tsv')
        self.assertIn('/2010/post/trackback/\t/2010/post/', redirects)
        self.assertIn('/2010/post/trackback\t/2010/post/', redirects)
        # The link stays as it was: the server's redirect answers it.
        self.assertIn('href="../post/trackback/"', page.read_text(encoding='utf-8'))

    @unittest.skipUnless(CASE_SENSITIVE, NOT_CASE_SENSITIVE)  # Photo.jpg vs photo.JPG
    def test_each_repair_kind_and_the_order_between_them(self):
        # One page, one reference per kind, plus the cases where two kinds
        # could both match: the resolver order must pick the same one as the
        # rules always did.
        order = self.site / 'order'
        order.mkdir()
        (order / 'index.html@p=123.html').write_text(
            'the query page wget saved', encoding='utf-8'
        )  # the short link must win over this file
        (order / 'photo.png.html').write_text(
            'a real page, not a soft 404', encoding='utf-8'
        )  # the soft-404 rule must not strip a file that exists
        (order / 'old.html').write_text('old page', encoding='utf-8')
        (self.site / 'sub').mkdir()
        (self.site / 'sub/index.html').write_text('sub page', encoding='utf-8')
        (self.site / 'sub/editor@example.org').write_text(
            'a page, not an address', encoding='utf-8'
        )  # an existing file must win over the e-mail rule
        (self.site / 'post/trackback').mkdir()
        (self.site / 'post/trackback/index.html').write_text(
            'a page really named trackback', encoding='utf-8'
        )  # a real page must win over the trackback redirect
        (self.site / 'missing-post').mkdir()
        (self.site / 'missing-post/index.html').write_text(
            'the parent of a trackback address', encoding='utf-8'
        )
        (self.site / 'new/old-topic').mkdir(parents=True)
        (self.site / 'new/old-topic/index.html').write_text(
            'the page under its real address', encoding='utf-8'
        )
        (self.install / 'assets').mkdir(exist_ok=True)
        shutil.copyfile(
            self.site / 'assets/Photo.jpg', self.install / 'assets/photo.JPG'
        )  # exact name in the install: the archive's letter case must win
        page = order / 'index.html'
        page.write_text(
            '<!doctype html>\n'
            '<a id="email" href="editor@example.org">e-mail</a>\n'
            '<a id="email-page" href="../editor@example.org.html">mirrored e-mail</a>\n'
            '<a id="email-file" href="../sub/editor@example.org">an address page</a>\n'
            '<a id="short-link" href="?p=123">short link</a>\n'
            '<a id="soft-404" href="../wp-content/uploads/2011/04/camera.jpeg.html">soft 404</a>\n'
            '<a id="soft-404-present" href="photo.png.html">a real page</a>\n'
            '<a id="case" href="../assets/photo.JPG">letter case</a>\n'
            '<a id="install" href="../styles/copied.css">only in the install</a>\n'
            '<a id="query-variant" href="old@color=dark.html">query variant</a>\n'
            '<a id="php" href="../missing.php">PHP</a>\n'
            '<a id="flash" href="../flash/clip.flv">Flash</a>\n'
            '<a id="root-relative" href="wp-content/themes/t/images/guest.png">from the root</a>\n'
            '<a id="moved" href="../old-topic/">moved page</a>\n'
            '<a id="trackback-page" href="../post/trackback/">a real trackback page</a>\n'
            '<a id="trackback" href="../missing-post/trackback/">a trackback redirect</a>\n'
            '<a id="bare-domain" href="example.net/news?x=1&amp;y=2">bare domain</a>\n'
            '<a id="absolute" href="https://example.org/2010/sub/">absolute</a>\n'
            '<a id="external" href="https://example.net/">another site</a>\n',
            encoding='utf-8',
        )
        out = self.fixup()
        self.assertEqual('0', out['MISSING'])
        text = page.read_text(encoding='utf-8')
        expected = {
            'email': 'mailto:editor@example.org',
            'email-page': 'mailto:editor@example.org',
            'email-file': '../sub/editor@example.org',
            'short-link': '../post/index.html',
            'soft-404': '../wp-content/uploads/2011/04/camera.jpeg',
            'soft-404-present': 'photo.png.html',
            'case': '../assets/Photo.jpg',
            'install': '../styles/copied.css',
            'query-variant': 'old.html',
            'php': '../missing.php',
            'flash': '../flash/clip.mp4',
            'root-relative': '../wp-content/themes/t/images/guest.png',
            'moved': '../new/old-topic/index.html',
            'trackback-page': '../post/trackback/',
            'trackback': '../missing-post/trackback/',
            'bare-domain': 'http://example.net/news?x=1&amp;y=2',
            'absolute': '../sub/index.html',
            'external': 'https://example.net/',
        }
        for anchor, href in expected.items():
            with self.subTest(anchor=anchor):
                self.assertIn(f'id="{anchor}" href="{href}"', text)
        # The overlaps kept their rule's original winner.
        self.assertFalse((self.site / 'assets/photo.JPG').exists())
        fixes = slurp(self.reports / 'fixes.txt')
        self.assertIn('../assets/photo.JPG -> assets/Photo.jpg (letter case)', fixes)
        self.assertTrue((order / 'index.html@p=123.html').is_file())
        redirects = slurp(self.reports / 'redirects.tsv')
        self.assertIn('/2010/missing-post/trackback/	/2010/missing-post/', redirects)
        self.assertNotIn('/2010/post/trackback/', redirects)
        self.assertIn('missing.php', slurp(self.reports / 'php-links.txt'))

    def test_a_generated_stylesheet_linked_with_its_query(self):
        # wget saved style.php?ver=1.2 as style.php@ver=1.2.css and converted the
        # links it rewrote; a page it did not convert still has the original.
        out = self.fixup()
        page = slurp(self.site / 'protected-page/index.html')
        self.assertIn("href='../wp-content/themes/t/style.php@ver=1.2.css'", page)
        self.assertEqual('0', out['MISSING'])
        self.assertNotIn('style.php', slurp(self.reports / 'php-links.txt'))

    def test_relative_link_meant_from_the_site_root(self):
        # A sidebar wrote src="wp-content/..." for every page: right on the front
        # page, broken on a paged gallery deeper down (on the live site too).
        out = self.fixup()
        page = slurp(self.site / 'gallery/page/2/index.html')
        self.assertIn('src="../../../wp-content/themes/t/images/guest.png"', page)
        self.assertIn(
            'src="../../../wp-content/themes/t/images/host.png"', page
        )  # from the install
        self.assertTrue((self.site / 'wp-content/themes/t/images/host.png').is_file())
        self.assertFalse((self.site / 'gallery/page/2/wp-content').exists())
        self.assertEqual('0', out['MISSING'])

    def test_background_links(self):
        out = self.fixup()
        page = slurp(self.site / 'gallery/page/2/background.html')
        self.assertIn(
            'id="root-relative" '
            'background="../../../wp-content/themes/t/images/guest.png"',
            page,
        )
        self.assertIn(
            'id="already-resolves" '
            'background="../../../wp-content/themes/t/images/guest.png"',
            page,
        )
        self.assertIn(
            'id="absolute" background="https://cdn.example.net/banners/guest.png"',
            page,
        )
        self.assertIn(
            'id="css-in-style" '
            'style="background: url(../../../wp-content/themes/t/images/guest.png)"',
            page,
        )
        self.assertEqual('0', out['MISSING'])
        fixes = slurp(self.reports / 'fixes.txt')
        self.assertIn(
            'gallery/page/2/background.html: '
            'wp-content/themes/t/images/guest.png -> '
            'wp-content/themes/t/images/guest.png '
            '(relative link meant from the site root)',
            fixes,
        )
        self.assertEqual('0', self.fixup()['FIXES'])
        self.assert_expected('gallery/page/2/background.html')

    def test_urls_in_the_pages_own_css(self):
        # A gallery's paginated page: its <style> points one level too deep at
        # the not-found page wget saved for the image (left out as a soft 404).
        out = self.fixup()
        self.assert_expected('gallery/page/2/styled.html')
        self.assertEqual('0', out['MISSING'])
        fixes = slurp(self.reports / 'fixes.txt')
        self.assertIn(
            'gallery/page/2/styled.html: '
            '../wp-content/themes/t/images/guest.png.html -> '
            'wp-content/themes/t/images/guest.png '
            '(relative link meant from the site root)',
            fixes,
        )
        self.assertEqual('0', self.fixup()['FIXES'])

    def test_skip_rules_counted_from_modernize(self):
        with open(self.fixes, 'a', encoding='utf-8') as fh:
            fh.write(
                '\nwhy: the gallery still needs jQuery\nskip: jquery\nfiles: gallery/**\n'
                '\nwhy: matched nothing in modernize\nskip: fonts\n'
            )
        lines = self.fixes.read_text(encoding='utf-8').splitlines()
        jquery, fonts = (
            lines.index(w) + 1
            for w in (
                'why: the gallery still needs jQuery',
                'why: matched nothing in modernize',
            )
        )
        (self.reports / 'modernize-skips.tsv').write_text(
            f'{jquery}\t3\n{fonts}\t0\n', encoding='utf-8'
        )
        out = self.fixup()
        self.assertEqual('1', out['SITE_UNUSED'])
        report = slurp(self.reports / 'sitefixes.txt')
        self.assertIn(f'   3x  line {jquery}: the gallery still needs jQuery', report)
        self.assertIn(
            f'   0x  line {fonts}: matched nothing in modernize   <-- NO MATCH', report
        )

    def test_fix_list_rerun(self):
        first = self.fixup()
        self.assertEqual('0', first['SITE_UNUSED'])
        self.assertFalse((self.site / 'unused.txt').exists())
        self.assert_expected('rules.html', 'styles/copied.css')
        self.assertEqual('0', self.fixup()['FIXES'])
        self.assert_expected('rules.html', 'styles/copied.css')
        # Simulate fresh content arriving between runs. The new occurrence
        # should be fixed while the already-fixed text stays as it was.
        rules_page = self.site / 'rules.html'
        prior = slurp(rules_page)
        with rules_page.open('a', encoding='utf-8') as stream:
            stream.write('<p>Old label</p>\n')
        self.fixup()
        self.assertEqual(prior + '<p>New label</p>\n', slurp(rules_page))

    def test_flash_players(self):
        # The shell pipeline runs ffmpeg before fixup. These bytes stand in for
        # its output, and run_tool rejects any subprocess, including ffmpeg.
        self.assertEqual('7', self.fixup()['FLASH'])
        self.assert_expected('flash/index.html', 'archive-video.js', 'video-hook.html')
        self.assertEqual(
            (self.fixture / 'site/flash/clip.mp4').read_bytes(),
            (self.site / 'flash/clip.mp4').read_bytes(),
        )

    def test_photo_rotation(self):
        # Photos uploaded before 2020 with an EXIF rotation flag looked upright
        # then (browsers ignored the flag) and sideways now: the flag is cleared.
        def orientation(rel):
            d = (self.site / rel).read_bytes()
            i = d.index(b'' if b'II*' in d else b'')
            return int.from_bytes(d[i + 8 : i + 10], 'little' if b'II*' in d else 'big')

        out = self.fixup()
        self.assertEqual('2', out['ROTATED'])
        uploads = 'wp-content/uploads/'
        self.assertEqual(
            1, orientation(uploads + '2011/04/portrait.jpg')
        )  # was 8, little-endian
        self.assertEqual(
            1, orientation(uploads + '2011/04/camera.jpeg')
        )  # was 6, big-endian
        self.assertEqual(
            6, orientation(uploads + '2021/05/phone.jpg')
        )  # browsers obeyed it by 2021
        for rel in ('2011/04/upright.jpg', '2021/05/phone.jpg'):
            self.assertEqual(
                (self.fixture / 'site' / uploads / rel).read_bytes(),
                (self.site / uploads / rel).read_bytes(),
                rel,
            )
        changed = [
            (self.fixture / 'site' / uploads / r).read_bytes()
            != (self.site / uploads / r).read_bytes()
            for r in ('2011/04/portrait.jpg', '2011/04/camera.jpeg')
        ]
        self.assertEqual([True, True], changed)
        self.assertIn(
            '2011/04/portrait.jpg: rotation flag 8 cleared',
            slurp(self.reports / 'rotation.txt'),
        )
        self.assertEqual('0', self.fixup()['ROTATED'])  # a rebuild finds nothing more

    @unittest.skipUnless(CASE_SENSITIVE, NOT_CASE_SENSITIVE)  # Photo.jpg vs photo.JPG
    def test_archive_writes_use_common_and_leave_hard_links_intact(self):
        # The files the run changes. How many times each is written is the
        # code's business; what matters is that every write goes through the
        # common writers and no original is touched.
        changes = {
            'rules.html',
            'flash/index.html',
            'lowsrc.html',
            'styles/variable.css',
            'variable.html',
            'archive-video.js',
            'video-hook.html',
            'links/index.html',
            'styles/main.css',
            'styles/copied.css',
            'gallery/page/2/index.html',
            'gallery/page/2/background.html',
            'gallery/page/2/styled.html',
            'protected-page/index.html',
            'restore/post/index.html',
            'restore/category/index.html',
            'wp-content/uploads/2011/04/portrait.jpg',
            'wp-content/uploads/2011/04/camera.jpeg',
        }
        originals = {}
        original_dir = self.work / 'originals'
        for name in changes - {'styles/copied.css'}:
            original = original_dir / name
            original.parent.mkdir(parents=True, exist_ok=True)
            os.link(self.site / name, original)
            originals[name] = original.read_bytes()

        written = set()
        real_open = open

        def guarded_open(file, mode='r', *args, **kwargs):
            path = Path(file)
            if set(mode) & set('wax+') and path.is_relative_to(self.site):
                name = path.relative_to(self.site).as_posix()
                caller = inspect.currentframe().f_back
                # Copying a missing file from the install creates a new file.
                if caller.f_globals['__name__'] != 'shutil' or path.exists():
                    self.assertIn(
                        caller.f_code.co_name, ('write_bytes', 'write_text'), name
                    )
                    self.assertEqual(
                        str(Path(ROOT) / 'lib/common.py'), caller.f_code.co_filename
                    )
                    if path.exists():
                        self.assertEqual(1, path.stat().st_nlink, name)
                    written.add(name)
            return real_open(file, mode, *args, **kwargs)

        urls = {
            f'https://example.org/2010/restore/{page}/': self.fixture
            / 'raw'
            / (page + '.html')
            for page in ('post', 'category')
        }
        item = {
            'url': next(iter(urls)),
            'without': '<div class="ngg-navigation">Paged gallery</div>',
            'with': '<div class="gallery">All photos</div>',
            'what': 'all images in the gallery',
        }

        def fake_wp(cmd, *, cwd, capture_output, text):
            self.assertEqual(
                [
                    'wp',
                    'eval-file',
                    str(Path(ROOT) / 'lib/wp-helper.php'),
                    'legacy-shortcodes',
                ],
                cmd,
            )
            self.assertEqual(self.install, Path(cwd))
            return subprocess.CompletedProcess(cmd, 0, json.dumps(item) + '\n', '')

        def fake_fetch(request, *, timeout):
            return io.BytesIO(urls[request.full_url].read_bytes())

        with patch('builtins.open', new=guarded_open):
            restored = self.fixup('--stage', 'restore', wp=fake_wp, fetch=fake_fetch)
            self.assertEqual({'RESTORED': '2', 'RESTORE_FAILED': '0'}, restored)
            self.fixup()

        self.assertEqual(changes, written)
        self.assert_expected(
            'restore/post/index.html',
            'restore/category/index.html',
            'lowsrc.html',
            'styles/variable.css',
            'variable.html',
        )
        for name, before in originals.items():
            with self.subTest(path=name):
                self.assertEqual(before, (original_dir / name).read_bytes())
                self.assertNotEqual(before, (self.site / name).read_bytes())
        self.assertEqual(
            (self.fixture / 'install/styles/copied.css').read_bytes(),
            (self.install / 'styles/copied.css').read_bytes(),
        )

    def test_restore_copies_unless_copy_mode_is_hardlink(self):
        source = self.work / 'elsewhere' / 'lost.mp4'
        source.parent.mkdir()
        source.write_bytes(b'video')
        with open(self.fixes, 'a', encoding='utf-8') as fh:
            fh.write(
                f'\nwhy: the page links to a video the server lost\n'
                f'restore: wp-content/movie/lost.mp4\nfrom: {source}\n'
            )
        restored = self.site / 'wp-content/movie/lost.mp4'

        def no_shortcodes(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, '', '')

        for mode, links in (('copy', 1), ('hardlink', 2)):
            with self.subTest(mode=mode), patch.dict(os.environ, {'COPY_MODE': mode}):
                restored.unlink(missing_ok=True)
                self.fixup('--stage', 'restore', wp=no_shortcodes)
                self.assertEqual(b'video', restored.read_bytes())
                self.assertEqual(links, source.stat().st_nlink)


class Importable(unittest.TestCase):
    @staticmethod
    def fixup_module():
        spec = importlib.util.spec_from_file_location(
            'fixup_under_test', str(Path(ROOT) / 'lib' / 'fixup.py')
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_parse_fixes_raises_a_usage_error_with_the_line(self):
        module = self.fixup_module()
        with tempfile.TemporaryDirectory() as tmp:
            fixes = Path(tmp) / 'fixes.txt'
            fixes.write_text(
                'why: a rule\nfiles: x.html\nnot-a-rule: y\n', encoding='utf-8'
            )
            with self.assertRaises(common.UsageError) as e:
                module.parse_fixes(fixes)
            self.assertIn('fixes.txt:3: expected why:', str(e.exception))
            fixes.write_text('files: x.html\nremove: y\n', encoding='utf-8')
            with self.assertRaises(common.UsageError) as e:
                module.parse_fixes(fixes)
            self.assertIn('every rule needs a why', str(e.exception))

    def test_site_rest_takes_its_host_and_path(self):
        rest = self.fixup_module().site_rest
        self.assertEqual(
            'Page', rest('https://example.org/2010/Page', 'example.org', '/2010')
        )
        self.assertEqual('', rest('https://example.org/2010', 'example.org', '/2010'))
        self.assertEqual(
            'a/B?q=1#top',
            rest('https://example.org/2010/a/B?q=1#top', 'example.org', '/2010'),
        )
        # The archive path is matched without regard to case, as WordPress
        # does; the part below it keeps the case it was written in.
        self.assertEqual(
            'Page', rest('https://example.org/archive/Page', 'example.org', '/Archive')
        )
        self.assertIsNone(rest('https://example.org/2011/Page', 'example.org', '/2010'))
        self.assertIsNone(rest('ftp://example.org/2010/Page', 'example.org', '/2010'))
        self.assertIsNone(
            rest('https://other.example/2010/Page', 'example.org', '/2010')
        )

    def test_import_parses_nothing_and_does_no_work(self):
        result = subprocess.run(
            [
                sys.executable,
                '-c',
                f'import sys; sys.path.insert(0, {str(Path(ROOT) / "lib")!r}); '
                'import fixup',
            ],
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        self.assertEqual('', result.stdout)
        self.assertEqual('', result.stderr)
        self.assertEqual(0, result.returncode)

    def test_main_twice_starts_clean(self):
        module = self.fixup_module()
        fixture = Fixup(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        argv = [
            '--site',
            str(fixture.site),
            '--sub',
            '/2010',
            '--url',
            'https://example.org/2010/',
            '--wp',
            str(fixture.install),
            '--idmap',
            str(fixture.fixture / 'idmap.tsv'),
            '--fixes',
            str(fixture.fixes),
            '--reports',
            str(fixture.reports),
        ]

        def build():
            out, err = io.StringIO(), io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                self.assertEqual(0, module.main(argv))
            self.assertEqual('', err.getvalue())
            return dict(line.split('=', 1) for line in out.getvalue().splitlines())

        first = build()
        self.assertNotEqual('0', first['FIXES'])
        second = build()
        self.assertEqual('0', second['FIXES'])
        # The run's state lives in one object, so a second run starts from
        # nothing: no module attribute carried the first run's lists.
        self.assertFalse(hasattr(module, 'fixes_log'))
        self.assertFalse(hasattr(module, 'missing'))
        self.assertFalse(hasattr(module, 'php'))
