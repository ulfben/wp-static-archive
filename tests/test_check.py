"""lib/check.py: what a browser sees on an archive's pages. The tests that run
a browser need Playwright with its Chromium, and nginx; they are skipped
without them, except where WP_STATIC_ARCHIVE_TEST_BROWSER=1 (or the CI job's
WP_STATIC_ARCHIVE_REQUIRE_BROWSER=1) says they must run, and fail if they cannot.
"""

import asyncio
import base64
import contextlib
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.archive_fixture import ROOT, nginx_here, write_archive

sys.path.insert(0, os.path.join(ROOT, 'lib'))
import archives  # noqa: E402
import check  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402
import sites  # noqa: E402

SITE = 'https://example.org/2010/'
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII='
)


def browser_here():
    try:
        import playwright.async_api  # noqa: F401
    except ImportError:
        return False
    return nginx_here()


REQUIRE_BROWSER = os.environ.get('WP_STATIC_ARCHIVE_REQUIRE_BROWSER') == '1'
NEED_BROWSER = (
    REQUIRE_BROWSER or os.environ.get('WP_STATIC_ARCHIVE_TEST_BROWSER') == '1'
)


def seen(**kw):
    s = {
        'width': 'desktop',
        'status': 200,
        'timed_out': False,
        'seconds': 1,
        'console': [],
        'failed': [],
        'images': [],
        'mixed': [],
        'outside': [],
        'screenshot': None,
        'layout': [],
        'layout_error': None,
    }
    s.update(kw)
    return s


def layout_item(
    kind='p', label='text', key=None, x=0.0, y=0.0, width=10.0, height=10.0
):
    return {
        'kind': kind,
        'key': key or f'{kind}|{label}#1',
        'label': label,
        'x': x,
        'y': y,
        'width': width,
        'height': height,
    }


class Pieces(unittest.TestCase):
    def test_names(self):
        self.assertEqual(check.report_name(SITE), 'example.org_2010')
        self.assertEqual(
            check.report_name('https://example.org/', '.candidate'),
            'example.org.candidate',
        )
        self.assertEqual(check.page_slug(SITE, SITE), 'front')
        self.assertEqual(check.page_slug(SITE + '?page_id=5', SITE), 'page_id=5')
        self.assertEqual(check.page_slug(SITE + 'a/b/', SITE), 'a_b')

    def test_every_page_of_an_archive_by_the_address_it_has(self):
        with tempfile.TemporaryDirectory() as d:
            for f in (
                'index.html',
                'index.html@page_id=5.html',
                'news/index.html',
                'news/index.html@query-15-page=2.html',
                'gallery/page/1@page_id=8.html',
                'två ord/index.html',
                'style.css',
                '.archive/report.html',
                '.hidden.html',
            ):
                p = Path(d, f)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('x', encoding='utf-8')
            self.assertEqual(
                check.pages_of(d),
                [
                    '',
                    '?page_id=5',
                    'gallery/page/1%40page_id%3D8.html',
                    'news/',
                    'news/?query-15-page=2',
                    'tv%C3%A5%20ord/',
                ],
            )

    def test_a_private_target_keeps_to_the_archive(self):
        t = check.Target(SITE, 'http://127.0.0.1:9/2010/', True)
        self.assertEqual(t.kind('http://127.0.0.1:9/2010/x.css'), 'own')
        self.assertEqual(t.kind(SITE + 'y/'), 'site')  # answered privately
        self.assertEqual(
            t.kind('https://example.org/2011/'), 'outside'
        )  # another site on the host
        self.assertEqual(t.kind('http://127.0.0.1:9/2011/'), 'outside')
        self.assertEqual(t.kind('https://cdn.example.com/a.js'), 'outside')
        self.assertEqual(t.address('?page_id=5'), 'http://127.0.0.1:9/2010/?page_id=5')
        self.assertEqual(t.address(SITE + 'a/'), 'http://127.0.0.1:9/2010/a/')
        self.assertEqual(t.public('http://127.0.0.1:9/2010/z.css'), SITE + 'z.css')
        self.assertEqual(
            t.public('http://127.0.0.1:9/2011/a.jpg'),
            'https://example.org/2011/a.jpg',
            "another archive on the host, by its own address, not the run's port",
        )

    def test_a_public_target_is_the_site(self):
        t = check.Target(SITE, SITE, False)
        self.assertEqual(t.kind(SITE + 'x/'), 'own')
        self.assertEqual(t.kind('https://example.org/2011/'), 'outside')

    def test_a_wordpress_target_is_the_host_and_loads_as_a_visitor_does(self):
        # Its pages are public: blocking its outside fonts and scripts made
        # most of the layout differences against an archive that has them.
        t = check.Target(SITE, SITE, False, source='WordPress', whole_host=True)
        self.assertFalse(t.private)
        self.assertFalse(t.block_outside)
        self.assertEqual(t.kind(SITE + 'x/'), 'own')
        self.assertEqual(
            t.kind('https://example.org/wp-includes/js/jquery/jquery.js'), 'own'
        )
        self.assertEqual(t.kind('https://example.org/wp-content/a.jpg'), 'own')
        self.assertEqual(t.kind('https://cdn.example.com/lib.js'), 'outside')
        self.assertTrue(check.Target(SITE, SITE, True).block_outside)
        self.assertFalse(check.Target(SITE, SITE, False).block_outside)

    def test_the_second_source_loads_only_the_sample(self):
        pages = ['', 'a/', 'b/', 'c/']
        calls = []

        async def fake_check_all(target, pages, full, *args, **kwargs):
            calls.append((target.source, list(pages)))
            return [{'url': SITE + p, 'widths': []} for p in pages]

        first = check.Target(SITE, 'http://127.0.0.1:9/2010/', True, source='archive')
        second = check.Target(SITE, SITE, False, source='wordpress')
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(check, 'check_all', fake_check_all),
        ):
            check.run(first, pages, ['b/', ''], d, 'x', against=('wordpress', second))
        self.assertEqual(calls, [('archive', pages), ('wordpress', ['', 'b/'])])

    def test_layout_differences_ignore_rounding_and_report_the_rest(self):
        same = [layout_item()]
        self.assertEqual(check.layout_differences(same, same)['different'], 0)
        self.assertEqual(
            check.layout_differences(same, [layout_item(x=2.0)])['different'],
            0,
            'two pixels is rounding',
        )
        diff = check.layout_differences(same, [layout_item(x=2.5)])
        self.assertEqual(diff['different'], 1)
        self.assertEqual(diff['items'][0]['change'], 'moved')
        self.assertEqual(
            diff['counted'],
            {
                'added': 0,
                'removed': 0,
                'moved': 1,
                'resized': 0,
                'moved and resized': 0,
            },
        )
        diff = check.layout_differences(same, [layout_item(width=12.5)])
        self.assertEqual(diff['items'][0]['change'], 'resized')
        diff = check.layout_differences(same, [layout_item(x=3.0, width=12.5)])
        self.assertEqual(diff['items'][0]['change'], 'moved and resized')
        self.assertEqual(
            diff['counted'],
            {
                'added': 0,
                'removed': 0,
                'moved': 0,
                'resized': 0,
                'moved and resized': 1,
            },
        )

    def test_layout_differences_find_added_and_removed_elements(self):
        first = [layout_item(label='kept'), layout_item(label='gone')]
        second = [layout_item(label='kept'), layout_item(label='new')]
        diff = check.layout_differences(first, second)
        self.assertEqual(
            {(x['change'], x['label']) for x in diff['items']},
            {('removed', 'gone'), ('added', 'new')},
        )
        self.assertEqual(
            diff['counted'],
            {
                'added': 1,
                'removed': 1,
                'moved': 0,
                'resized': 0,
                'moved and resized': 0,
            },
        )
        self.assertEqual(diff['compared'], 3, 'kept, gone and new, each once')

    def test_layout_differences_pair_elements_whose_key_is_the_same(self):
        first = [layout_item(kind='a', label='News', key='a|News#1', x=10)]
        second = [layout_item(kind='a', label='News', key='a|News#1', x=20)]
        diff = check.layout_differences(first, second)
        self.assertEqual(diff['different'], 1)
        self.assertEqual(diff['items'][0]['change'], 'moved')
        self.assertEqual(diff['compared'], 1)

    def test_layout_differences_are_listed_up_to_a_limit_but_all_counted(self):
        first = [layout_item(label=f'x{i}') for i in range(20)]
        second = [layout_item(label=f'x{i}', x=10) for i in range(20)]
        diff = check.layout_differences(first, second, limit=3)
        self.assertEqual(len(diff['items']), 3)
        self.assertEqual(diff['different'], 20)
        self.assertEqual(diff['more'], 17)
        first += [layout_item(label='gone')]
        second += [layout_item(label='new')]
        diff = check.layout_differences(first, second, limit=3)
        self.assertEqual(
            [x['change'] for x in diff['items']], ['removed', 'added', 'moved']
        )
        self.assertEqual(diff['more'], 19)

    def test_a_layout_difference_reads_as_a_line(self):
        self.assertEqual(
            check.layout_text(
                {
                    'change': 'removed',
                    'kind': 'img',
                    'label': 'x',
                    'from': [1, 2, 3, 4],
                },
                'WordPress',
            ),
            'img "x" only in the archive (1,2 3x4)',
        )
        self.assertEqual(
            check.layout_text(
                {'change': 'added', 'kind': 'h1', 'label': 'y', 'to': [0, 0, 5, 6]},
                'WordPress',
            ),
            'h1 "y" only in WordPress (0,0 5x6)',
        )
        self.assertEqual(
            check.layout_text(
                {
                    'change': 'moved',
                    'kind': 'p',
                    'label': 'z',
                    'from': [0, 0, 10, 10],
                    'to': [3, 0, 10, 10],
                },
                'the live archive',
            ),
            'p "z" moved (0,0 10x10 -> 3,0 10x10)',
        )
        self.assertEqual(
            check.layout_summary(
                {
                    'counted': {
                        'added': 0,
                        'removed': 0,
                        'moved': 2,
                        'resized': 0,
                        'moved and resized': 0,
                    }
                }
            ),
            '2 moved',
        )
        self.assertEqual(
            check.layout_summary(
                {
                    'counted': {
                        'added': 1,
                        'removed': 0,
                        'moved': 0,
                        'resized': 1,
                        'moved and resized': 2,
                    }
                }
            ),
            '1 added, 1 resized, 2 moved and resized',
        )
        self.assertEqual(
            check.layout_summary(
                {
                    'counted': {
                        'added': 0,
                        'removed': 0,
                        'moved': 0,
                        'resized': 0,
                        'moved and resized': 0,
                    }
                }
            ),
            'no changes',
        )

    def test_findings_sort_what_is_broken_from_what_is_for_review(self):
        errors, warnings = check.findings(
            seen(
                timed_out=True,
                seconds=45,
                console=[
                    {
                        'text': 'uncaught ReferenceError: jQuery is not defined',
                        'where': '',
                    }
                ],
                failed=[
                    {'url': SITE + 'a.css', 'kind': 'own', 'why': 'HTTP 404'},
                    {
                        'url': 'https://cdn.example.com/x.js',
                        'kind': 'outside',
                        'why': 'HTTP 503',
                    },
                ],
                images=[SITE + 'b.jpg'],
                mixed=['http://img.example.net/c.jpg'],
            )
        )
        self.assertEqual(len(errors), 3)
        self.assertIn('jQuery', errors[0])
        self.assertEqual(len(warnings), 3)  # outside failure, timeout, mixed content

    def test_a_media_request_the_browser_aborts_and_retries_is_not_a_failure(self):
        self.assertTrue(
            check.media_abort(
                SimpleNamespace(resource_type='media', failure='net::ERR_ABORTED')
            )
        )
        self.assertFalse(
            check.media_abort(
                SimpleNamespace(resource_type='script', failure='net::ERR_ABORTED')
            ),
            'an aborted script is still broken',
        )
        self.assertFalse(
            check.media_abort(
                SimpleNamespace(resource_type='media', failure='HTTP 404')
            ),
            'a video that is missing is still broken',
        )

    def test_an_aborted_video_the_server_never_answered_is_still_a_failure(self):
        v, w = 'https://example.org/v.mp4', 'https://example.org/w.mp4'
        self.assertEqual(check.media_failures([v, v], {v}), [], 'answered: fine')
        self.assertEqual(
            check.media_failures([v, w, w], {v}), [w], 'never answered: once'
        )

    def test_a_404_the_browser_then_cancels_is_one_failure(self):
        css, js = 'https://example.org/2010/gone.css', 'https://example.org/2010/a.js'

        def f(url, why):
            return {'url': url, 'kind': 'own', 'why': why}

        failed = [
            f(css, 'net::ERR_ABORTED'),  # either order
            f(css, 'HTTP 404'),
            f(js, 'net::ERR_CONNECTION_RESET'),  # no answer: still a failure
        ]
        self.assertEqual(
            check.one_failure_per_url(failed),
            [f(css, 'HTTP 404'), f(js, 'net::ERR_CONNECTION_RESET')],
        )

    def test_outside_hosts_embeds_are_information_the_rest_for_review(self):
        def o(url, t):
            return {'url': url, 'host': url.split('/')[2], 'type': t, 'sent': False}

        results = [
            {
                'url': SITE,
                'widths': [
                    seen(
                        outside=[
                            o('https://video.example.com/embed/1', 'document'),
                            o('https://cdn.example.com/a.js', 'script'),
                        ]
                    ),
                    seen(
                        width='phone',
                        outside=[o('https://cdn.example.com/a.js', 'script')],
                    ),
                ],
            },
            {
                'url': SITE + 'b/',
                'widths': [
                    seen(
                        outside=[
                            o('https://video.example.com/embed/2', 'document'),
                            o('https://fonts.example.net/f.woff', 'font'),
                        ]
                    )
                ],
            },
        ]
        hosts = check.outside_hosts(results)
        self.assertEqual(
            {h: (v['review'], v['pages']) for h, v in hosts.items()},
            {
                'video.example.com': (False, 2),
                'cdn.example.com': (True, 1),
                'fonts.example.net': (True, 1),
            },
        )
        self.assertEqual(hosts['cdn.example.com']['types'], {'script': 2})

    def test_nothing_else_needs_a_browser(self):
        lib = Path(ROOT) / 'lib'
        users = [
            p.name
            for p in sorted(lib.iterdir()) + [Path(ROOT) / 'wp-static-archive']
            if p.is_file()
            and p.name != 'check.py'
            and 'playwright' in p.read_text(encoding='utf-8', errors='replace').lower()
        ]
        self.assertEqual(users, [], 'only lib/check.py may need Playwright')

    def test_without_playwright_it_says_how_to_install_it(self):
        err = io.StringIO()
        with (
            patch.dict(sys.modules, {'playwright': None, 'playwright.async_api': None}),
            patch.object(check, 'VENV', '/nowhere/venv/bin/python'),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(check.main(['/nowhere']), 2)
        self.assertIn('pip install playwright', err.getvalue())

    def without_playwright(self, script, env=None):
        """Run check.main as SCRIPT would, with no Playwright and a venv
        Python in place; the os.execv calls it made, and stderr."""
        with tempfile.TemporaryDirectory() as tmp:
            python = os.path.join(tmp, 'python')
            Path(python).write_text('')
            os.chmod(python, 0o755)
            err = io.StringIO()
            with (
                patch.dict(
                    sys.modules, {'playwright': None, 'playwright.async_api': None}
                ),
                patch.dict(os.environ),
                patch.object(check, 'VENV', python),
                patch.object(sys, 'argv', [script, 'check', '/nowhere']),
                patch.object(check.os, 'execv') as execv,
                contextlib.redirect_stderr(err),
            ):
                os.environ.pop(check.VENV_MARK, None)
                os.environ.update(env or {})
                code = check.main(['/nowhere'])
                marked = os.environ.get(check.VENV_MARK)
            return python, execv, code, marked, err.getvalue()

    def test_without_playwright_it_starts_again_with_the_venv_python(self):
        script = os.path.join(ROOT, 'wp-static-archive')
        python, execv, _, marked, _ = self.without_playwright(script)
        execv.assert_called_once_with(python, [python, script, 'check', '/nowhere'])
        self.assertEqual(marked, '1')

    def test_it_starts_again_only_once(self):
        script = os.path.join(ROOT, 'wp-static-archive')
        _, execv, code, _, err = self.without_playwright(script, {check.VENV_MARK: '1'})
        execv.assert_not_called()
        self.assertEqual(code, 2)
        self.assertIn('pip install playwright', err)

    def test_it_starts_again_only_as_its_own_scripts(self):
        _, execv, code, _, _ = self.without_playwright(
            os.path.join(ROOT, 'tests', 'test_check.py')
        )
        execv.assert_not_called()
        self.assertEqual(code, 2)

    def test_a_usage_error_maps_to_status_2_with_the_usual_message(self):
        err = io.StringIO()
        with (
            patch.object(
                check, 'check_archive', side_effect=common.UsageError('bad list')
            ),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(check.main(['/nowhere']), 2)
        self.assertEqual(err.getvalue(), 'error: bad list\n')

    def test_a_failed_page_operation_is_recorded(self):
        tests = []

        class Gone:
            async def query_selector_all(self, selector):
                raise RuntimeError('the page went away')

        asyncio.run(check.behaviour_videos(Gone(), None, tests, lambda: 1000))
        self.assertEqual(
            tests,
            [{'component': 'video', 'ok': False, 'why': 'the page went away'}],
        )

    def test_a_known_result_reads_as_the_same_report(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        out = Path(temporary.name)
        target = check.Target(
            SITE,
            'http://127.0.0.1:1/',
            True,
            source='example.org_2010, served privately',
        )
        second = check.Target(
            SITE,
            'http://127.0.0.1:2/',
            True,
            source='example.org_2010, served privately',
        )
        results = [
            {
                'url': SITE + 'index.html',
                'page': 'index.html',
                'reasons': ['front page'],
                'widths': [
                    seen(
                        final_url=SITE,
                        seconds=1.2,
                        screenshot='index.desktop.candidate.png',
                        console=[
                            {
                                'text': 'undefinedFunction is not defined',
                                'where': SITE + 'index.html:7',
                            }
                        ],
                        failed=[
                            {
                                'url': SITE + 'missing.jpg',
                                'kind': 'own',
                                'why': 'HTTP 404',
                            }
                        ],
                        mixed=['http://img.example.net/a.jpg'],
                        outside=[
                            {
                                'url': 'https://cdn.example.com/lib.js',
                                'host': 'cdn.example.com',
                                'type': 'script',
                                'sent': False,
                            }
                        ],
                        behaviour={
                            'seconds': 0.4,
                            'tests': [{'component': 'lightbox', 'ok': True}],
                        },
                    )
                ],
            },
            {
                'url': SITE + 'sub/index.html',
                'page': 'sub/index.html',
                'reasons': ['one of each template'],
                'widths': [
                    seen(
                        width='phone',
                        final_url=SITE,
                        seconds=2.0,
                        screenshot='sub.desktop.candidate.png',
                        timed_out=True,
                    )
                ],
            },
        ]
        against = {
            'kind': 'live',
            'target': second,
            'results': [
                {
                    'url': SITE + 'index.html',
                    'page': 'index.html',
                    'reasons': ['front page'],
                    'widths': [
                        seen(
                            final_url=SITE,
                            seconds=1.5,
                            screenshot='index.desktop.live.png',
                            layout=[layout_item(x=2.0)],
                        )
                    ],
                }
            ],
        }

        class Fixed:
            def astimezone(self):
                return self

            def isoformat(self, timespec):
                return '2026-12-09T12:00:00+00:00'

        class FixedDatetime:
            @staticmethod
            def now():
                return Fixed()

        with (
            patch.object(check.time, 'monotonic', return_value=100.0),
            patch.object(check.datetime, 'datetime', FixedDatetime),
        ):
            data, text = check.write_reports(
                target,
                results,
                str(out),
                'example.org_2010',
                95.0,
                [{'page': 'index.html', 'reasons': ['front page']}],
                against,
            )

        self.assertEqual(
            text,
            f"""\
check of https://example.org/2010/ (example.org_2010, served privately), 2026-12-09T12:00:00+00:00
2 pages in 5 s: 2 errors, 2 warnings, 1 timed out; 1 outside hosts for review, 0 embedded; screenshots in {out / 'example.org_2010'}

Sample for screenshots (desktop and phone):
  https://example.org/2010/index.html  front page
https://example.org/2010/index.html  desktop  HTTP 200  1.2 s  index.desktop.candidate.png | index.desktop.live.png
  error    script: undefinedFunction is not defined (https://example.org/2010/index.html:7)
  error    did not load: https://example.org/2010/missing.jpg (HTTP 404)
  warning  mixed content (http on an https site): http://img.example.net/a.jpg
  behaviour  lightbox ok  0.4 s
https://example.org/2010/sub/index.html  phone  HTTP 200  2.0 s  sub.desktop.candidate.png
  warning  timed out after 2.0 s; what was seen so far is listed

Layout against the live archive (for a person to judge; not a pass or fail):
  screenshot pairs: {out / 'example.org_2010.pairs.html'}
  1 of 1 pairs have layout differences; 1 elements compared, 1 differences
  https://example.org/2010/index.html  desktop  index.desktop.candidate.png | index.desktop.live.png
    layout  1 of 1 elements differ (1 added)
    layout  p "text" only in the live archive (2,0 10x10)

Outside requests for review (the page may need them to work or look right: in the archive, or gone?), not sent:
  cdn.example.com  script 1  on 1 pages  e.g. https://cdn.example.com/lib.js
""",
        )
        self.assertEqual(data['errors'], 2)
        self.assertEqual(data['warnings'], 2)
        self.assertEqual(data['against']['elements_different'], 1)
        self.assertEqual(data['sample'][0]['reasons'], ['front page'])
        pairs = (out / 'example.org_2010.pairs.html').read_text(encoding='utf-8')
        first = '<h1>Screenshot pairs: https://example.org/2010/ against the live archive</h1>'
        section = '<h2>https://example.org/2010/index.html <small>desktop</small></h2>'
        self.assertIn(first, pairs)
        self.assertIn(section, pairs)
        self.assertLess(pairs.index(first), pairs.index(section))
        self.assertIn('1 of 1 elements differ (1 added)', pairs)


class Sample(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.archive = Path(temporary.name) / '2010'
        files = {
            'index.html': '<body class="home blog"><h1>front</h1></body>',
            'about/index.html': '<body class="page-template-default page">about</body>',
            'news/hello/index.html': '<body class="single single-post">post</body>',
            'category/news/index.html': '<body class="archive category category-news">category</body>',
            'tag/fun/index.html': '<body class="archive tag tag-fun">tag</body>',
            'blog/index.html': '<body class="blog paged paged-2">blog</body>',
            'sessions/talk/index.html': '<body class="single single-sessions">session</body>',
            'program/index.html': '<body class="page-template page-template-special">program</body>',
            'report-fix/index.html': '<body class="page">fix</body>',
            'report-modernize/index.html': '<body class="page">modernize</body>',
            'report-protected/index.html': '<body class="page">protected</body>',
            'report-moved/index.html': '<body class="page">moved</body>',
            'plain/1/index.html': '<body>plain one</body>',
            'plain/2/index.html': '<body>plain two</body>',
            '2009/06/02/post/index.html': '<body>date post</body>',
            '2009/06/index.html': '<body>date archive</body>',
            'category/other/index.html': '<body>category without classes</body>',
            'index.html@page_id=5.html': '<body>plain permalink</body>',
        }
        for name, text in files.items():
            p = self.archive / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding='utf-8')
        reports = self.archive / '.archive'
        reports.mkdir()
        (reports / 'fixes.txt').write_text(
            'report-fix/index.html: https://example.org/2010/x -> index.html (made relative)\n'
            'old.html -> report-moved/index.html (moved to its real address)\n',
            encoding='utf-8',
        )
        (reports / 'modernize.txt').write_text(
            'report-modernize/index.html: jQuery\n', encoding='utf-8'
        )
        (reports / 'protected.txt').write_text(
            'https://example.org/2010/report-protected/ (fix list)\n',
            encoding='utf-8',
        )

    def test_one_of_each_template_and_every_report_page(self):
        pages = check.pages_of(self.archive)
        chosen = check.sample(self.archive, SITE, None, pages)
        self.assertEqual(len(chosen), len(pages))
        self.assertEqual(chosen[0]['page'], '')
        self.assertEqual(chosen[0]['reasons'], ['front'])
        reasons = {item['page']: item['reasons'] for item in chosen}
        every_reason = {reason for item in chosen for reason in item['reasons']}
        for reason in (
            'template:page',
            'template:post',
            'template:category',
            'template:tag',
            'template:archive',
            'template:custom:sessions',
            'template:page-template:special',
        ):
            with self.subTest(reason=reason):
                self.assertIn(reason, every_reason)
        for page, reason in {
            'report-fix/': 'report:fixes',
            'report-moved/': 'report:fixes',
            'report-modernize/': 'report:modernize',
            'report-protected/': 'report:protected',
        }.items():
            with self.subTest(page=page):
                self.assertIn(reason, reasons[page])
        self.assertNotIn('old/', reasons, 'the old address is not a page')
        self.assertEqual(check.page_template(self.archive, '2009/06/02/post/'), 'post')
        self.assertEqual(check.page_template(self.archive, '2009/06/'), 'archive')
        self.assertEqual(
            check.page_template(self.archive, 'category/other/'), 'category'
        )
        self.assertEqual(check.page_template(self.archive, '?page_id=5'), 'page')

    def test_samples_of_a_size_are_a_prefix_of_the_whole_sample(self):
        whole = check.sample(self.archive, SITE, None)
        for size in (1, 3, 8):
            with self.subTest(size=size):
                self.assertEqual(check.sample(self.archive, SITE, size), whole[:size])

    def test_the_same_archive_gives_the_same_sample_under_any_hash_seed(self):
        first = check.sample(self.archive, SITE, 6)
        self.assertEqual(check.sample(self.archive, SITE, 6), first)
        script = (
            'import json,sys;'
            f'sys.path.insert(0, {os.path.join(ROOT, "lib")!r});'
            'import check;'
            'print(json.dumps(check.sample(sys.argv[1], sys.argv[2], 6)))'
        )
        outputs = []
        for seed in ('1', '2', 'random'):
            with self.subTest(seed=seed):
                env = dict(os.environ, PYTHONHASHSEED=seed)
                outputs.append(
                    subprocess.check_output(
                        [sys.executable, '-c', script, str(self.archive), SITE],
                        env=env,
                        text=True,
                    )
                )
        self.assertEqual(len(set(outputs)), 1, outputs)


@unittest.skipUnless(
    browser_here() or NEED_BROWSER, 'needs Playwright with Chromium, and nginx (POSIX)'
)
class Browser(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.archive = self.work / '2010.candidate'
        self.out = self.work / 'check'
        write_archive(self.archive)
        report = json.loads(
            (self.archive / '.archive' / 'report.json').read_text(encoding='utf-8')
        )
        report.update(tool='wp-static-archive', url=SITE)
        self.put('.archive/report.json', json.dumps(report))
        self.put('ok.png', PNG)
        self.put('one.jpg', PNG)
        self.put('two.jpg', PNG)
        self.put(
            'clip.mp4',
            (Path(ROOT) / 'tests' / 'fixtures' / 'check' / 'clip.mp4').read_bytes(),
        )
        self.put('bad.mp4', 'not a video')
        self.put(
            'archive-lightbox.js',
            (Path(ROOT) / 'lib' / 'viewer.js').read_text(encoding='utf-8'),
        )
        self.put(
            'archive-video.js',
            (
                Path(ROOT) / 'tests' / 'expected' / 'fixup' / 'archive-video.js'
            ).read_text(encoding='utf-8'),
        )
        self.put(
            'index.html',
            """<!DOCTYPE html><html><head><title>front</title>
<link rel="stylesheet" href="https://example.org/2010/style.css">
<script src="https://cdn.example.com/lib.js"></script>
</head><body><h1>front page</h1>
<img src="ok.png" alt=""><img src="missing.jpg" alt="">
<img src="http://img.example.net/a.jpg" alt="">
<img src="https://example.org/2010/ok.png" loading="lazy" alt="" style="margin-top:3000px">
<script>undefinedFunction();</script>
</body></html>""",
        )
        self.put(
            'sub/index.html',
            '<!DOCTYPE html><title>sub</title><p>a clean page</p><img src="../ok.png" alt="">'
            '<iframe src="https://video.example.com/embed/1"></iframe>',
        )

    def put(self, name, content):
        p = self.archive / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding='utf-8')

    def run_check(self, *pages, args=()):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = check.main(
                [
                    str(self.archive),
                    '--out',
                    str(self.out),
                    '--tag',
                    '.candidate',
                    *args,
                    *[x for p in pages for x in ('--page', p)],
                ]
            )
        data = json.loads(
            (self.out / 'example.org_2010.candidate.json').read_text(encoding='utf-8')
        )
        return code, data, out.getvalue()

    def test_behaviour_of_the_lightbox_slideshow_and_video(self):
        self.put(
            'photos/index.html',
            '<!doctype html><title>photos</title>'
            '<script src="../archive-lightbox.js" defer></script>'
            '<body><a href="../one.jpg" rel="lightbox[g]">'
            '<img src="../ok.png" width="100" height="100" alt="one" '
            'style="display:block"></a>'
            '<a href="../two.jpg" rel="lightbox[g]">'
            '<img src="../ok.png" width="100" height="100" alt="two" '
            'style="display:block"></a>',
        )
        self.put(
            'slides/index.html',
            '<!doctype html><title>slides</title>'
            '<style id="archive-modernize">'
            '@keyframes archive-fade-2{0%{opacity:0}10%{opacity:1}'
            '50%{opacity:1}60%{opacity:0}100%{opacity:0}}'
            '.archive-fade-2>*{animation:archive-fade-2 5s linear infinite}'
            '</style><body><div class="archive-fade archive-fade-2">'
            '<img src="../ok.png" alt="one"><img src="../ok.png" alt="two"></div>',
        )
        self.put(
            'video/index.html',
            '<!doctype html><title>video</title>'
            '<script src="../archive-video.js" defer></script>'
            '<body><a class="archive-video" href="../clip.mp4">'
            '<img src="../ok.png" width="100" height="20" alt="Play" '
            'style="display:block"></a>'
            '<video class="archive-vidbg" src="../clip.mp4" autoplay muted '
            'playsinline></video>',
        )
        code, data, text = self.run_check('photos/', 'slides/', 'video/')
        self.assertEqual(code, 0, json.dumps(data, indent=1))
        tests = {
            (page['url'], width['width']): width['behaviour']['tests']
            for page in data['pages']
            for width in page['widths']
        }
        for key in tests:
            with self.subTest(page=key):
                self.assertTrue(tests[key], key)
                self.assertTrue(all(test['ok'] for test in tests[key]), tests[key])
        components = {test['component'] for tests in tests.values() for test in tests}
        self.assertEqual(components, {'lightbox', 'slideshow', 'video', 'video dialog'})
        self.assertIn('behaviour  lightbox ok', text)
        self.assertIn('behaviour  slideshow ok', text)
        self.assertIn('behaviour  video ok', text)

    def test_behaviour_on_the_shapes_real_archives_have(self):
        # Three cases the first runs on real archives found: a theme that
        # scrolls smoothly, a photo link only in a slide the crossfade has
        # hidden, and a Flash player fixup made native (no class to name it).
        self.put(
            'smooth/index.html',
            '<!doctype html><title>smooth</title>'
            '<style>html{scroll-behavior:smooth}</style>'
            '<script src="../archive-lightbox.js" defer></script>'
            '<body><div style="height:3000px">tall</div>'
            '<a href="../one.jpg" rel="lightbox[g]">'
            '<img src="../ok.png" width="100" height="100" alt="one" '
            'style="display:block"></a>',
        )
        self.put(
            'hidden-slide/index.html',
            '<!doctype html><title>hidden slide</title>'
            '<script src="../archive-lightbox.js" defer></script>'
            '<style id="archive-modernize">'
            '.archive-fade{position:relative;overflow:hidden}'
            '.archive-fade>*{display:block!important;opacity:0}'
            '.archive-fade>*+*{position:absolute;top:0;left:0}'
            '@keyframes archive-fade-2{0%{opacity:0}10%{opacity:1}'
            '50%{opacity:1}60%{opacity:0}100%{opacity:0}}'
            '.archive-fade-2>*{animation:archive-fade-2 10s linear infinite}'
            '.archive-fade-2>:nth-child(1){animation-delay:-1s}'
            '.archive-fade-2>:nth-child(2){animation-delay:4s}'
            '</style><body><div class="archive-fade archive-fade-2">'
            '<img src="../ok.png" width="100" height="100" alt="first">'
            '<a href="../one.jpg" rel="lightbox[g]">'
            '<img src="../ok.png" width="100" height="100" alt="second"></a>'
            '</div>',
        )
        self.put(
            'flash/index.html',
            '<!doctype html><title>flash</title>'
            '<body><video controls preload="none" width="320" height="240" '
            'src="../clip.mp4"></video>',
        )
        code, data, text = self.run_check('smooth/', 'hidden-slide/', 'flash/')
        self.assertEqual(code, 0, json.dumps(data, indent=1))
        by_page = {
            page['url'].removeprefix(SITE): [
                test for width in page['widths'] for test in width['behaviour']['tests']
            ]
            for page in data['pages']
        }
        for page, tests in by_page.items():
            with self.subTest(page=page):
                self.assertTrue(tests, page)
                self.assertTrue(all(test['ok'] for test in tests), tests)
        self.assertEqual(
            {test['component'] for test in by_page['smooth/']}, {'lightbox'}
        )
        self.assertEqual(
            {test['component'] for test in by_page['hidden-slide/']},
            {'lightbox', 'slideshow'},
        )
        self.assertEqual({test['component'] for test in by_page['flash/']}, {'video'})

    def test_a_converted_flash_player_that_cannot_play_is_an_error(self):
        self.put(
            'flash-broken/index.html',
            '<!doctype html><title>flash</title>'
            '<body><video controls preload="none" src="../bad.mp4"></video>',
        )
        code, data, text = self.run_check('flash-broken/')
        self.assertEqual(code, 1)
        [page] = data['pages']
        for width in page['widths']:
            [test] = width['behaviour']['tests']
            self.assertEqual(test['component'], 'video')
            self.assertFalse(test['ok'])
            self.assertIn('media error', test['why'])
        lines = [line for line in text.splitlines() if 'bad.mp4' in line]
        self.assertEqual(len(lines), len(page['widths']), text)  # once a width

    def test_a_broken_component_is_an_error_with_the_page(self):
        self.put(
            'lightbox-broken/index.html',
            '<!doctype html><title>photos</title>'
            '<script src="archive-lightbox.js" defer></script>'
            '<body><a href="../one.jpg" rel="lightbox[g]">'
            '<img src="../ok.png" width="100" height="100" alt="one"></a>',
        )
        self.put(
            'lightbox-broken/archive-lightbox.js',
            '/* the viewer was not copied into this archive */',
        )
        self.put(
            'slides-broken/index.html',
            '<!doctype html><title>slides</title>'
            '<style id="archive-modernize">.archive-fade-2>*{opacity:1}</style>'
            '<body><div class="archive-fade archive-fade-2">'
            '<img src="../ok.png" alt="one"><img src="../ok.png" alt="two"></div>',
        )
        self.put(
            'video-navigates/index.html',
            '<!doctype html><title>video</title>'
            '<script src="archive-video.js" defer></script>'
            '<body><a class="archive-video" href="../clip.mp4">Play</a>',
        )
        self.put(
            'video-navigates/archive-video.js',
            '/* the dialog was lost: the link navigates to the file */',
        )
        self.put(
            'video-unplayable/index.html',
            '<!doctype html><title>video</title>'
            '<script src="archive-video.js" defer></script>'
            '<body><a class="archive-video" href="../bad.mp4">Play</a>',
        )
        self.put(
            'video-unplayable/archive-video.js',
            (
                Path(ROOT) / 'tests' / 'expected' / 'fixup' / 'archive-video.js'
            ).read_text(encoding='utf-8'),
        )
        code, data, text = self.run_check(
            'lightbox-broken/',
            'slides-broken/',
            'video-navigates/',
            'video-unplayable/',
        )
        self.assertEqual(code, 1)
        by_page = {
            page['url'].removeprefix(SITE): page['widths'][0]['behaviour']['tests']
            for page in data['pages']
        }
        self.assertFalse(by_page['lightbox-broken/'][0]['ok'])
        self.assertIn('navigated away', by_page['lightbox-broken/'][0]['why'])
        self.assertFalse(by_page['slides-broken/'][0]['ok'])
        self.assertIn('keyframes', by_page['slides-broken/'][0]['why'])
        self.assertFalse(by_page['video-navigates/'][0]['ok'])
        self.assertIn('navigated away', by_page['video-navigates/'][0]['why'])
        self.assertFalse(by_page['video-unplayable/'][0]['ok'])
        self.assertIn('media error', by_page['video-unplayable/'][0]['why'])
        for line in (
            'lightbox: the click navigated away',
            'slideshow: archive-fade-2 has no keyframes',
            'video dialog: the click navigated away',
            'video dialog: media error',
        ):
            self.assertIn(line, text)

    def test_a_video_that_did_not_load_is_an_error_once(self):
        self.put(
            'video-missing/index.html',
            '<!doctype html><title>video</title>'
            '<script src="../archive-video.js" defer></script>'
            '<body><a class="archive-video" href="../missing.mp4">Play</a>'
            '<video class="archive-vidbg" src="../missing.mp4" autoplay muted '
            'playsinline></video>',
        )
        code, data, text = self.run_check('video-missing/')
        self.assertEqual(code, 1)
        [page] = data['pages']
        for width in page['widths']:
            tests = width['behaviour']['tests']
            self.assertTrue(tests)
            self.assertTrue(all(not test['ok'] for test in tests), tests)
        # The request failed, so the behaviour test doesn't repeat it: one
        # error for each width, naming the file.
        lines = [line for line in text.splitlines() if 'missing.mp4' in line]
        self.assertEqual(len(lines), len(page['widths']), text)
        for line in lines:
            self.assertIn('did not load: ', line)
            self.assertIn('HTTP 404', line)

    def test_a_page_without_the_components_has_no_behaviour_tests(self):
        code, data, _ = self.run_check('sub/')
        self.assertEqual(code, 0)
        [page] = data['pages']
        for seen in page['widths']:
            self.assertEqual(seen['behaviour'], {'seconds': 0.0, 'tests': []})

    def test_a_broken_front_page(self):
        code, data, text = self.run_check('')
        self.assertEqual(code, 1)
        self.assertTrue(data['private'])
        [page] = data['pages']
        self.assertEqual(page['url'], SITE)
        self.assertEqual([w['width'] for w in page['widths']], ['desktop', 'phone'])
        for seen in page['widths']:
            with self.subTest(width=seen['width']):
                self.assertEqual(seen['status'], 200)
                self.assertFalse(seen['timed_out'])
                self.assertTrue(
                    any('undefinedFunction' in c['text'] for c in seen['console']),
                    seen['console'],
                )
                self.assertIn(
                    {'url': SITE + 'missing.jpg', 'kind': 'own', 'why': 'HTTP 404'},
                    seen['failed'],
                )
                self.assertEqual(
                    seen['images'],
                    [SITE + 'missing.jpg'],
                    'an image not sent is not broken',
                )
                self.assertFalse(
                    [f for f in seen['failed'] if 'style.css' in f['url']],
                    "the site's own address is answered by the private server",
                )
                hosts = {o['host']: o['sent'] for o in seen['outside']}
                self.assertEqual(
                    hosts, {'cdn.example.com': False, 'img.example.net': False}
                )
                self.assertEqual(seen['mixed'], ['http://img.example.net/a.jpg'])
                self.assertTrue(
                    (self.out / 'example.org_2010.candidate' / seen['screenshot'])
                    .stat()
                    .st_size
                    > 0
                )
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        self.assertIn('  error    script: ', text)
        self.assertIn('Outside requests for review', text)
        self.assertIn(
            '  cdn.example.com  script 2  on 1 pages  e.g. https://cdn.example.com/lib.js',
            text,
        )
        self.assertEqual(
            (self.out / 'example.org_2010.candidate.txt').read_text(encoding='utf-8'),
            text,
        )

    def test_given_pages_only_a_clean_one_and_a_protected_one(self):
        code, data, _ = self.run_check('sub/', '/2010/secret/', '?page_id=5')
        self.assertEqual(code, 0, json.dumps(data, indent=1))
        self.assertEqual(data['errors'], 0)
        self.assertEqual(
            [p['url'] for p in data['pages']],
            [SITE + 'sub/', SITE + 'secret/', SITE + '?page_id=5'],
        )
        self.assertEqual(
            {w['status'] for p in data['pages'] for w in p['widths']}, {200}
        )
        self.assertEqual(
            sorted(os.listdir(self.out / 'example.org_2010.candidate')),
            [
                'page_id=5.desktop.png',
                'page_id=5.phone.png',
                'secret.desktop.png',
                'secret.phone.png',
                'sub.desktop.png',
                'sub.phone.png',
            ],
        )
        self.assertEqual(
            {h: v['review'] for h, v in data['outside'].items()},
            {'video.example.com': False},
        )

    def test_every_page_at_desktop_the_sample_at_both_widths(self):
        code, data, text = self.run_check()
        self.assertEqual(code, 1)
        widths = {p['url']: [w['width'] for w in p['widths']] for p in data['pages']}
        self.assertEqual(
            widths,
            {
                SITE: ['desktop', 'phone'],
                SITE + '?page_id=5': ['desktop', 'phone'],
                SITE + 'new/': ['desktop', 'phone'],
                SITE + 'secret/': ['desktop', 'phone'],
                SITE + 'sub/': ['desktop', 'phone'],
            },
        )
        self.assertEqual(
            sorted(os.listdir(self.out / 'example.org_2010.candidate')),
            [
                'front.desktop.png',
                'front.phone.png',
                'new.desktop.png',
                'new.phone.png',
                'page_id=5.desktop.png',
                'page_id=5.phone.png',
                'secret.desktop.png',
                'secret.phone.png',
                'sub.desktop.png',
                'sub.phone.png',
            ],
        )
        self.assertEqual(len(data['sample']), 5)
        self.assertEqual(data['sample'][0]['reasons'], ['front'])
        self.assertIn('Sample for screenshots (desktop and phone):', text)
        self.assertEqual(
            {h: v['review'] for h, v in data['outside'].items()},
            {
                'cdn.example.com': True,
                'img.example.net': True,
                'video.example.com': False,
            },
        )
        self.assertIn('5 pages in ', text.split('\n')[1])
        self.assertIn(
            'Outside embeds (content the visitor came to see; information), not sent:\n'
            '  video.example.com  document 2  on 1 pages',
            text,
        )

    def test_pages_limits_the_screenshots_not_the_cheap_checks(self):
        code, data, text = self.run_check(args=('--pages', '2'))
        self.assertEqual(code, 1)
        self.assertEqual(len(data['pages']), 5)
        self.assertEqual(
            [p['url'] for p in data['pages'] if len(p['widths']) == 2],
            [SITE, SITE + '?page_id=5'],
        )
        self.assertEqual([x['page'] for x in data['sample']], ['', '?page_id=5'])
        self.assertEqual(
            sorted(os.listdir(self.out / 'example.org_2010.candidate')),
            [
                'front.desktop.png',
                'front.phone.png',
                'page_id=5.desktop.png',
                'page_id=5.phone.png',
            ],
        )
        self.assertIn('Sample for screenshots (desktop and phone):', text)

    def test_pages_all_gives_every_page_both_widths(self):
        code, data, _ = self.run_check(args=('--pages', 'all'))
        self.assertEqual(code, 1)
        self.assertEqual(len(data['sample']), 5)
        self.assertEqual(
            {len(p['widths']) for p in data['pages']},
            {2},
        )
        self.assertEqual(len(os.listdir(self.out / 'example.org_2010.candidate')), 10)

    def test_against_live_shows_pairs_and_a_layout_difference(self):
        live = self.work / '2010'
        write_archive(live)
        (live / 'layout').mkdir()
        (live / 'layout' / 'index.html').write_text(
            '<!doctype html><title>layout</title>'
            '<body><h1 style="margin-left:40px">the heading</h1>'
            '<p>the paragraph</p></body>',
            encoding='utf-8',
        )
        self.put(
            'layout/index.html',
            '<!doctype html><title>layout</title>'
            '<body><h1>the heading</h1><p>the paragraph</p></body>',
        )
        listed = check.sites.Site(SITE, '/wp', str(live), 'live')
        with patch.object(check.sites, 'load', return_value=[listed]):
            code, data, text = self.run_check('layout/', args=('--against', 'live'))
        self.assertEqual(code, 0, json.dumps(data, indent=1))
        self.assertEqual(data['against']['kind'], 'live')
        self.assertEqual(data['against']['pairs'], 2)
        self.assertEqual(data['against']['pairs_different'], 2)
        self.assertGreater(data['against']['elements_different'], 0)
        self.assertEqual(
            sorted(os.listdir(self.out / 'example.org_2010.candidate')),
            [
                'layout.desktop.candidate.png',
                'layout.desktop.live.png',
                'layout.phone.candidate.png',
                'layout.phone.live.png',
            ],
        )
        self.assertIn('Layout against the live archive', text)
        self.assertIn('pairs have layout differences', text)
        pairs = (self.out / 'example.org_2010.candidate.pairs.html').read_text(
            encoding='utf-8'
        )
        self.assertIn('Screenshot pairs', pairs)
        self.assertIn('moved', pairs)
        for page in data['pages']:
            for width in page['widths']:
                self.assertNotIn('layout', width, 'raw metrics stay out of the JSON')
                self.assertEqual(width['against']['status'], 200)

    def test_against_needs_a_second_source_it_can_use(self):
        def failed(args, text):
            err = io.StringIO()
            with (
                patch.object(check.sites, 'load', return_value=args),
                contextlib.redirect_stderr(err),
            ):
                code = check.main(
                    [str(self.archive), '--out', str(self.out), '--page', '', *text]
                )
            return code, err.getvalue()

        self.assertEqual(
            failed([], ['--against', 'live']),
            (
                2,
                f'--against live needs the site in the list: no site called {SITE}'
                ' (the list in '
                f'{check.sites.list_file()} is empty: build a site first, or run '
                'import-nginx)\n',
            ),
        )
        same = check.sites.Site(SITE, str(self.work / 'wp'), str(self.archive), 'live')
        code, err = failed([same], ['--against', 'live'])
        self.assertEqual(code, 2)
        self.assertIn('this is the live archive itself', err)
        self.assertIn('the candidate next to it', err)
        report = json.loads(
            (self.archive / '.archive' / 'report.json').read_text(encoding='utf-8')
        )
        report['install'] = str(self.work / 'no-wordpress')
        self.put('.archive/report.json', json.dumps(report))
        code, err = failed([], ['--against', 'wordpress'])
        self.assertEqual(code, 2)
        self.assertIn('no WordPress install', err)
        install = self.work / 'wordpress'
        install.mkdir()
        report['install'] = str(install)
        self.put('.archive/report.json', json.dumps(report))
        live = check.sites.Site(SITE, str(install), str(self.work / '2010'), 'live')
        code, err = failed([live], ['--against', 'wordpress'])
        self.assertEqual(code, 2)
        self.assertIn('WordPress no longer answers', err)
        with contextlib.redirect_stderr(err := io.StringIO()):
            with self.assertRaises(SystemExit) as exited:
                check.main([str(self.archive), '--public', '--against', 'live'])
        self.assertEqual(exited.exception.code, 2)
        self.assertIn('cannot be used with --public', err.getvalue())

    def test_a_malformed_sites_list_is_a_usage_error(self):
        config = self.work / 'sites'
        config.write_text('not a site\n', encoding='utf-8')
        err = io.StringIO()
        with (
            patch.object(check.sites, 'list_file', return_value=str(config)),
            contextlib.redirect_stderr(err),
        ):
            code = check.main(
                [
                    str(self.archive),
                    '--out',
                    str(self.out),
                    '--page',
                    '',
                    '--against',
                    'live',
                ]
            )
        self.assertEqual(code, 2)
        self.assertRegex(
            err.getvalue(), r'^error: .*sites:1: expected URL, install, archive folder'
        )

    def test_a_page_that_never_yields_is_bounded(self):
        self.put(
            'busy/index.html',
            '<!DOCTYPE html><title>busy</title><p>never yields</p>'
            '<script>while (true) {}</script>',
        )
        with (
            patch.object(check, 'NAV_TIMEOUT', 3),
            patch.object(check, 'PAGE_BUDGET', 6),
        ):
            code, data, _ = self.run_check('busy/')
        for seen in data['pages'][0]['widths']:
            self.assertTrue(seen['timed_out'])
            self.assertLess(seen['seconds'], 15)
        self.assertIn(code, (0, 1))

    def test_stopped_it_cleans_up(self):
        self.put(
            'busy/index.html',
            '<!DOCTYPE html><title>busy</title><script>while (true) {}</script>',
        )
        tmp = tempfile.gettempdir()
        before = {
            p for p in os.listdir(tmp) if p.startswith('wp-static-archive-serve-')
        }
        p = subprocess.Popen(
            [
                sys.executable,
                '-I',
                os.path.join(ROOT, 'lib', 'check.py'),
                str(self.archive),
                '--page',
                'busy/',
                '--out',
                str(self.out),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(lambda: p.poll() is None and p.kill())
        deadline = time.monotonic() + 20
        while (
            time.monotonic() < deadline and not (self.out / 'example.org_2010').is_dir()
        ):
            time.sleep(0.1)
        time.sleep(1)  # the browser is on the busy page now
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 130)
        self.assertIn('stopped', p.stderr.read())
        p.stderr.close()
        after = {x for x in os.listdir(tmp) if x.startswith('wp-static-archive-serve-')}
        self.assertEqual(
            after - before, set(), "the private server's folder was left behind"
        )


@unittest.skipUnless(
    browser_here() or NEED_BROWSER, 'needs Playwright with Chromium, and nginx (POSIX)'
)
class CliBrowser(unittest.TestCase):
    """wp-static-archive check on a fixture archive: the CLI's way in, one
    report per site, and the exit status a person sees."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        work = Path(temporary.name)
        self.archive = work / '2010'
        self.out = work / 'check'
        write_archive(self.archive)
        report = json.loads(
            (self.archive / '.archive' / 'report.json').read_text(encoding='utf-8')
        )
        report.update(tool='wp-static-archive', url=SITE)
        (self.archive / '.archive' / 'report.json').write_text(
            json.dumps(report), encoding='utf-8'
        )
        # A missing image is a defect check reports, so the front page gives
        # the CLI a page that must fail; sub/ stays clean.
        (self.archive / 'index.html').write_text(
            '<!DOCTYPE html><title>front</title><p>front page</p>'
            '<img src="missing.jpg" alt="">',
            encoding='utf-8',
        )
        config = work / 'config'
        old = os.environ.get('WP_STATIC_ARCHIVE_CONFIG')
        os.environ['WP_STATIC_ARCHIVE_CONFIG'] = str(config)
        self.addCleanup(
            lambda: (
                os.environ.pop('WP_STATIC_ARCHIVE_CONFIG')
                if old is None
                else os.environ.__setitem__('WP_STATIC_ARCHIVE_CONFIG', old)
            )
        )
        sites.record(SITE, '/var/www/example.org/2010', str(self.archive), 'built')
        nginx = patch.object(archives, 'NGINX_DIR', str(work / 'nginx'))
        nginx.start()
        self.addCleanup(nginx.stop)

    def run_cli(self, *argv):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return cli.main(['check', 'example.org/2010', *argv])

    def test_one_report_per_site_and_the_exit_status_follows_its_errors(self):
        self.assertEqual(
            self.run_cli('--page', 'sub/', '--out', str(self.out), '--jobs', '1'), 0
        )
        text = (self.out / 'example.org_2010.txt').read_text(encoding='utf-8')
        self.assertIn('0 errors', text)
        self.assertEqual(
            self.run_cli('--page', '', '--out', str(self.out), '--jobs', '1'), 1
        )
        data = json.loads(
            (self.out / 'example.org_2010.json').read_text(encoding='utf-8')
        )
        self.assertGreater(data['errors'], 0)
        self.assertEqual(
            {p.name for p in self.out.iterdir() if p.suffix in ('.json', '.txt')},
            {'example.org_2010.json', 'example.org_2010.txt'},
            'one report per site, replaced by the next run',
        )


if __name__ == '__main__':
    unittest.main()
