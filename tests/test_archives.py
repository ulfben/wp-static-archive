"""lib/archives.py: compare --strict, candidates and restore, on made-up archives
and a made-up nginx dir (for restore's block)."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import archives as regress  # noqa: E402
import common  # noqa: E402
import report  # noqa: E402
import routes  # noqa: E402
import sites as sitelist  # noqa: E402
from sites import Site  # noqa: E402


def block(path, root, note=''):
    return (
        f'# BEGIN static-archive {path}\n'
        f'# Static archive made by wp-static-archive on 2026-12-04 from /srv/wp{path.rstrip("/")}.\n'
        f'location ^~ {path} {{\n    root {root};{note}\n}}\n'
        f'# END static-archive {path}\n'
    )


def routes_json(path, protected=()):
    return json.dumps(
        {
            'schema_version': 1,
            'path': path,
            'deny': ['dotfiles', 'php'],
            'plain_permalinks': False,
            'query_loop_pagination': False,
            'flash_to_mp4': False,
            'redirects': [],
            'protected': list(protected),
        }
    )


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


class Regress(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.nginx = os.path.join(self.tmp, 'nginx')
        self.static = os.path.join(self.tmp, 'static')
        self.snippet = os.path.join(
            self.nginx, 'snippets', 'static-archive-example.org.conf'
        )
        write(self.snippet, block('/2015/', self.static) + block('/2016/', self.static))
        for year in ('2015', '2016'):
            write(os.path.join(self.static, year, 'index.html'), f'<p>{year}</p>')
            write(os.path.join(self.static, year, 'about', 'index.html'), 'about')
            write(os.path.join(self.static, year, '.archive', 'missing.txt'), '')
            write(
                os.path.join(self.static, year, '.archive', 'routes.json'),
                routes_json(f'/{year}/'),
            )
        old, regress.NGINX_DIR = regress.NGINX_DIR, self.nginx
        self.addCleanup(setattr, regress, 'NGINX_DIR', old)
        self.base = os.path.join(self.tmp, 'snap')
        self.sites = {
            y: Site(
                f'https://example.org/{y}/',
                f'/srv/wp/{y}',
                os.path.join(self.static, y),
                'live',
            )
            for y in ('2015', '2016')
        }

    def snapshot(self):
        for year in ('2015', '2016'):
            shutil.copytree(
                os.path.join(self.static, year),
                os.path.join(self.base, 'example.org', year),
            )
        shutil.copy(self.snippet, self.base)

    def compare(self, strict=False, candidates=False):
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return regress.compare(
                list(self.sites.values()),
                snapshots=None if candidates else self.base,
                candidates=self.base if candidates else None,
                strict=strict,
            )

    def test_snapshot_explains_hard_links_across_filesystems(self):
        """`cp -al` fails with a traceback when DIR is another mount; say why,
        and leave no half-made snapshot of that site behind."""
        run = patch.object(regress.subprocess, 'run')
        self.addCleanup(run.stop)
        run = run.start()
        run.return_value = Mock(
            returncode=1,
            stderr=(
                "cp: cannot create hard link 'dest/index.html' to "
                "'static/index.html': Invalid cross-device link\n"
            ),
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = regress.snapshot(self.base, [self.sites['2015']])
        self.assertEqual(code, 1)
        self.assertIn('Invalid cross-device link', err.getvalue())
        self.assertIn('same filesystem', err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.base, 'example.org', '2015')))

    def test_snapshot_into_a_non_empty_folder_is_a_usage_error(self):
        write(os.path.join(self.base, 'keep.txt'), 'x')
        with self.assertRaises(common.UsageError) as e:
            regress.snapshot(self.base, [self.sites['2015']])
        self.assertIn('is not empty', str(e.exception))

    def test_saved_block_is_one_path_even_without_a_final_newline(self):
        text = block('/2015/', '/s') + block('/2016/', '/s').rstrip('\n')
        self.assertEqual(regress.saved_block(text, '/2015/'), block('/2015/', '/s'))
        self.assertIn('/2016/ {', regress.saved_block(text, '/2016/'))
        self.assertIsNone(regress.saved_block(text, '/2017/'))

    def test_strict_passes_on_changed_pages_only(self):
        self.snapshot()
        write(
            os.path.join(self.static, '2015', 'index.html'),
            '<p>2015, gallery in a new order</p>',
        )
        self.compare(strict=True)

    def test_strict_fails_on_a_lost_page(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.static, '2015', 'about'))
        self.compare()  # reports only
        self.assertEqual(self.compare(strict=True), 1)

    def test_strict_fails_on_a_report_that_grew(self):
        self.snapshot()
        write(
            os.path.join(self.static, '2016', '.archive', 'missing.txt'), 'gone.png\n'
        )
        self.assertEqual(self.compare(strict=True), 1)

    def test_strict_fails_without_a_snapshot(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.base, 'example.org', '2016'))
        self.compare()
        self.assertEqual(self.compare(strict=True), 1)

    def test_candidates_are_compared_with_the_live_archive(self):
        self.snapshot()  # the candidates: same as live
        shutil.rmtree(os.path.join(self.static, '2015', 'about'))
        self.compare(strict=True, candidates=True)  # a page only the candidate has
        with open(
            os.path.join(self.base, 'compare', 'example.org_2015.txt'), encoding='utf-8'
        ) as fh:
            text = fh.read()
        self.assertIn(
            'candidate ' + os.path.join(self.base, 'example.org', '2015'), text
        )
        self.assertIn('## ADDED (1)\nabout/index.html', text)

    def test_strict_fails_on_a_page_the_candidate_lost(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.base, 'example.org', '2015', 'about'))
        self.assertEqual(self.compare(strict=True, candidates=True), 1)

    def test_candidates_next_to_the_live_archives_by_default(self):
        for year in ('2015', '2016'):
            shutil.copytree(
                os.path.join(self.static, year),
                os.path.join(self.static, year + '.candidate'),
            )
        shutil.rmtree(os.path.join(self.static, '2016.candidate', 'about'))
        os.environ['XDG_STATE_HOME'], env = self.tmp, os.environ.get('XDG_STATE_HOME')
        self.addCleanup(
            lambda: (
                os.environ.pop('XDG_STATE_HOME')
                if env is None
                else os.environ.__setitem__('XDG_STATE_HOME', env)
            )
        )
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(
                regress.compare(list(self.sites.values()), candidates='', strict=True),
                1,
            )
        with open(
            os.path.join(
                self.tmp, 'wp-static-archive', 'compare', 'example.org_2016.txt'
            ),
            encoding='utf-8',
        ) as fh:
            self.assertIn('## REMOVED (1)\nabout/index.html', fh.read())

    def test_several_builds_ask_for_sudo_once_and_log_each(self):
        calls = []

        class Done:
            returncode = 0

        def run(cmd, **kw):
            calls.append(cmd)
            return Done()

        old, regress.subprocess.run = regress.subprocess.run, run
        self.addCleanup(setattr, regress.subprocess, 'run', old)
        os.environ['XDG_STATE_HOME'], env = self.tmp, os.environ.get('XDG_STATE_HOME')
        self.addCleanup(
            lambda: (
                os.environ.pop('XDG_STATE_HOME')
                if env is None
                else os.environ.__setitem__('XDG_STATE_HOME', env)
            )
        )
        jobs = [(s, ['--candidate', s.url, s.install]) for s in self.sites.values()]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(regress.run_builds(jobs, 'candidate'), 0)
        self.assertEqual(calls[0], ['sudo', '-v'])
        self.assertEqual(
            calls[1],
            [regress.BUILD, '--candidate', 'https://example.org/2015/', '/srv/wp/2015'],
        )
        self.assertEqual(len(calls), 3)
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    self.tmp,
                    'wp-static-archive',
                    'logs',
                    'example.org_2016.candidate.log',
                )
            )
        )

    def restore_with(self, test, reload, change_block=True):
        """Restore 2015 after its folder (and, by default, its block) changed
        since the snapshot, with nginx -t and the reload answering as given."""
        self.snapshot()
        live = os.path.join(self.static, '2015')
        write(os.path.join(live, 'index.html'), 'regressed')
        changed = block(
            '/2015/', self.static, '\n    # changed by a later deploy'
        ) + block('/2016/', self.static)
        if change_block:
            write(self.snippet, changed)
        with open(self.snippet, encoding='utf-8') as fh:
            before = fh.read()
        env = {
            'SUDO': '',
            'NGINX_TEST': test,
            'NGINX_RELOAD': reload,
            'WP_STATIC_ARCHIVE_CONFIG': os.path.join(self.tmp, 'config'),
        }
        with (
            patch.dict(os.environ, env),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            ok = regress.restore(self.base, self.sites['2015']) in (None, 0)
        with open(self.snippet, encoding='utf-8') as sn:
            snippet = sn.read()
        return ok, snippet, before, sorted(os.listdir(self.static))

    def served(self, snippet):
        """The folder the 2015 block serves, and its front page."""
        root = re.search(r'location \^~ /2015/ \{\n    root ([^;]+);', snippet).group(1)
        with open(os.path.join(root, '2015', 'index.html'), encoding='utf-8') as fh:
            return root, fh.read()

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_serves_the_snapshot_from_a_folder_of_its_own(self):
        ok, snippet, _, folders = self.restore_with('true', 'true')
        self.assertTrue(ok)
        root, page = self.served(snippet)
        self.assertEqual(page, '<p>2015</p>')
        self.assertTrue(
            root.startswith(os.path.join(self.static, '2015.builds') + os.sep), root
        )
        # the block saved with the snapshot, switched to that folder; 2016 untouched
        self.assertEqual(
            snippet,
            routes.with_root(block('/2015/', root), root)
            + block('/2016/', self.static),
        )
        # the folder served before stays where it is: old workers may still read it
        self.assertEqual(folders, ['2015', '2015.builds', '2016'])
        with open(
            os.path.join(self.static, '2015', 'index.html'), encoding='utf-8'
        ) as fh:
            self.assertEqual(fh.read(), 'regressed')
        with open(os.path.join(self.tmp, 'config', 'sites'), encoding='utf-8') as fh:
            self.assertIn('\t' + os.path.join(root, '2015') + '\tlive\n', fh.read())

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_from_a_folder_of_its_own_again(self):
        ok, snippet, _, _ = self.restore_with('true', 'true', change_block=False)
        self.assertTrue(ok)
        root, _ = self.served(snippet)
        restored = os.path.join(root, '2015')
        self.sites['2015'] = self.sites['2015']._replace(archive=restored)
        self.assertEqual(self.sites['2015'].base, os.path.join(self.static, '2015'))
        os.remove(
            os.path.join(restored, 'index.html')
        )  # a hard link to the snapshot: never write through it
        write(os.path.join(restored, 'index.html'), 'regressed again')
        env = {
            'SUDO': '',
            'NGINX_TEST': 'true',
            'NGINX_RELOAD': 'true',
            'WP_STATIC_ARCHIVE_CONFIG': os.path.join(self.tmp, 'config'),
        }
        time.sleep(1.1)  # a new folder name
        with patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            regress.restore(self.base, self.sites['2015'])
        with open(self.snippet, encoding='utf-8') as sn:
            root2, page = self.served(sn.read())
        self.assertNotEqual(root, root2)
        self.assertEqual(page, '<p>2015</p>')
        self.assertTrue(os.path.exists(restored))  # the folder served before stays

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_whose_block_fails_nginx_t_changes_nothing(self):
        ok, snippet, before, folders = self.restore_with('false', 'true')
        self.assertFalse(ok)
        self.assertEqual(snippet, before)
        self.assertEqual(folders, ['2015', '2016'])

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_that_cannot_reload_puts_the_block_back(self):
        ok, snippet, before, folders = self.restore_with('true', 'false')
        self.assertFalse(ok)
        self.assertEqual(snippet, before)
        # nginx may have taken the new block in part, so the staged folder stays
        self.assertEqual(folders, ['2015', '2015.builds', '2016'])

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_never_serves_a_protected_page_open(self):
        self.snapshot()
        write(
            os.path.join(self.base, 'example.org', '2015', '.archive', 'routes.json'),
            routes_json('/2015/', ['/2015/members/']),
        )
        write(os.path.join(self.nginx, 'htpasswd-example.org'), 'user:x\n')
        with open(
            os.path.join(self.base, os.path.basename(self.snippet)),
            'w',
            encoding='utf-8',
        ) as fh:
            fh.write(
                block(
                    '/2015/',
                    self.static,
                    '\n    location ^~ /2015/members/ { expires 1d; }',
                )
                + block('/2016/', self.static)
            )
        with open(self.snippet, encoding='utf-8') as fh:
            before = fh.read()
        env = {
            'SUDO': '',
            'NGINX_TEST': 'true',
            'NGINX_RELOAD': 'true',
            'WP_STATIC_ARCHIVE_CONFIG': os.path.join(self.tmp, 'config'),
        }
        with patch.dict(os.environ, env), self.assertRaises(report.Unusable) as e:
            regress.restore(self.base, self.sites['2015'])
        self.assertIn("without the archive's login", str(e.exception))
        with open(self.snippet, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_puts_in_the_login_the_snapshot_needs(self):
        """No block saved with the snapshot: the current one has no rule for a
        page the snapshot protects (a later build made it public). The block
        that serves the snapshot gets the login for it."""
        self.snapshot()
        write(
            os.path.join(self.base, 'example.org', '2015', '.archive', 'routes.json'),
            routes_json('/2015/', ['/2015/members/']),
        )
        os.remove(os.path.join(self.base, os.path.basename(self.snippet)))
        env = {
            'SUDO': '',
            'NGINX_TEST': 'true',
            'NGINX_RELOAD': 'true',
            'WP_STATIC_ARCHIVE_CONFIG': os.path.join(self.tmp, 'config'),
        }
        with (
            patch.dict(os.environ, env),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(report.Unusable) as e:  # no password file: refused
                regress.restore(self.base, self.sites['2015'])
            self.assertIn('htpasswd-example.org', str(e.exception))
            self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])
            write(os.path.join(self.nginx, 'htpasswd-example.org'), 'user:x\n')
            regress.restore(self.base, self.sites['2015'])
        with open(self.snippet, encoding='utf-8') as fh:
            snippet = fh.read()
        self.assertEqual(
            [],
            routes.exposed(regress.saved_block(snippet, '/2015/'), ['/2015/members/']),
        )
        self.assertIn('    location ^~ /2015/members/ {', snippet)
        self.assertIn(
            'auth_basic_user_file ' + os.path.join(self.nginx, 'htpasswd-example.org'),
            snippet,
        )

    def test_restore_without_the_snapshots_routes_changes_nothing(self):
        self.snapshot()
        for text in (
            None,
            '{"schema_version": 1, "path": "/2015/", ',
            '{"schema_version": 7}',
        ):
            f = os.path.join(
                self.base, 'example.org', '2015', '.archive', 'routes.json'
            )
            if text is None:
                os.remove(f)
            else:
                write(f, text)
            with open(self.snippet, encoding='utf-8') as fh:
                before = fh.read()
            env = {'SUDO': '', 'NGINX_TEST': 'true', 'NGINX_RELOAD': 'true'}
            with patch.dict(os.environ, env), self.assertRaises(report.Unusable) as e:
                regress.restore(self.base, self.sites['2015'])
            self.assertIn("snapshot's routes", str(e.exception))
            with open(self.snippet, encoding='utf-8') as fh:
                self.assertEqual(fh.read(), before)
            self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])

    def test_restore_waits_a_second_when_that_generation_exists(self):
        self.snapshot()
        write(
            os.path.join(self.static, '2015.builds', '20260101-120000', 'keep.txt'),
            'x',
        )
        with open(self.snippet, encoding='utf-8') as fh:
            before = fh.read()
        err = io.StringIO()
        env = {'SUDO': '', 'NGINX_TEST': 'true', 'NGINX_RELOAD': 'true'}
        with (
            patch.dict(os.environ, env),
            patch.object(regress.time, 'strftime', return_value='20260101-120000'),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(1, regress.restore(self.base, self.sites['2015']))
        self.assertIn('exists already; restore again in a second', err.getvalue())
        with open(self.snippet, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(
            sorted(os.listdir(self.static)), ['2015', '2015.builds', '2016']
        )
        self.assertTrue(
            os.path.isfile(
                os.path.join(self.static, '2015.builds', '20260101-120000', 'keep.txt')
            )
        )

    def test_restore_that_cannot_stage_changes_nothing(self):
        self.snapshot()
        with open(self.snippet, encoding='utf-8') as fh:
            before = fh.read()
        err = io.StringIO()
        env = {'SUDO': '', 'NGINX_TEST': 'true', 'NGINX_RELOAD': 'true'}

        def cannot_run(cmd, **kw):
            raise subprocess.CalledProcessError(1, cmd)

        with (
            patch.dict(os.environ, env),
            patch.object(regress.subprocess, 'run', side_effect=cannot_run),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(1, regress.restore(self.base, self.sites['2015']))
        self.assertIn('could not stage the snapshot', err.getvalue())
        with open(self.snippet, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])

    @unittest.skipUnless(
        shutil.which('cp') and shutil.which('tee') and shutil.which('false'),
        'no POSIX tools',
    )
    def test_restore_that_cannot_record_says_what_to_do(self):
        self.snapshot()
        err = io.StringIO()
        env = {'SUDO': '', 'NGINX_TEST': 'true', 'NGINX_RELOAD': 'true'}
        with (
            patch.dict(os.environ, env),
            patch.object(sitelist, 'record', side_effect=OSError('disk full')),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(1, regress.restore(self.base, self.sites['2015']))
        with open(self.snippet, encoding='utf-8') as fh:
            root, page = self.served(fh.read())
        self.assertEqual('<p>2015</p>', page)
        self.assertIn('Record it by hand', err.getvalue())
        self.assertIn('sites.py record', err.getvalue())
        self.assertIn(os.path.join(root, '2015'), err.getvalue())

    def test_restore_without_a_snapshot_changes_nothing(self):
        with self.assertRaises(common.UsageError):
            regress.restore(self.base, self.sites['2015'])
        self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])


if __name__ == '__main__':
    unittest.main()
