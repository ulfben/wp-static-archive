"""lib/archives.py: compare --strict, candidates and restore, on made-up archives
and a made-up nginx dir (for restore's block)."""
import contextlib, io, os, shutil, sys, tempfile, unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import archives as regress  # noqa: E402
from sites import Site  # noqa: E402


def block(path, root, note=''):
    return (f'# BEGIN static-archive {path}\n'
            f'# Static archive made by wp-static-archive on 2026-12-04 from /srv/wp{path.rstrip("/")}.\n'
            f'location ^~ {path} {{\n    root {root};{note}\n}}\n'
            f'# END static-archive {path}\n')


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
        self.snippet = os.path.join(self.nginx, 'snippets', 'static-archive-example.org.conf')
        write(self.snippet, block('/2015/', self.static) + block('/2016/', self.static))
        for year in ('2015', '2016'):
            write(os.path.join(self.static, year, 'index.html'), f'<p>{year}</p>')
            write(os.path.join(self.static, year, 'about', 'index.html'), 'about')
            write(os.path.join(self.static, year, '.archive', 'missing.txt'), '')
        old, regress.NGINX_DIR = regress.NGINX_DIR, self.nginx
        self.addCleanup(setattr, regress, 'NGINX_DIR', old)
        self.base = os.path.join(self.tmp, 'snap')
        self.sites = {y: Site(f'https://example.org/{y}/', f'/srv/wp/{y}', os.path.join(self.static, y), 'live')
                      for y in ('2015', '2016')}

    def snapshot(self):
        for year in ('2015', '2016'):
            shutil.copytree(os.path.join(self.static, year), os.path.join(self.base, 'example.org', year))
        shutil.copy(self.snippet, self.base)

    def compare(self, strict=False, candidates=False):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            regress.compare(list(self.sites.values()), snapshots=None if candidates else self.base,
                            candidates=self.base if candidates else None, strict=strict)

    def test_saved_block_is_one_path_even_without_a_final_newline(self):
        text = block('/2015/', '/s') + block('/2016/', '/s').rstrip('\n')
        self.assertEqual(regress.saved_block(text, '/2015/'), block('/2015/', '/s'))
        self.assertIn('/2016/ {', regress.saved_block(text, '/2016/'))
        self.assertIsNone(regress.saved_block(text, '/2017/'))

    def test_strict_passes_on_changed_pages_only(self):
        self.snapshot()
        write(os.path.join(self.static, '2015', 'index.html'), '<p>2015, gallery in a new order</p>')
        self.compare(strict=True)

    def test_strict_fails_on_a_lost_page(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.static, '2015', 'about'))
        self.compare()                                  # reports only
        with self.assertRaises(SystemExit) as e:
            self.compare(strict=True)
        self.assertEqual(e.exception.code, 1)

    def test_strict_fails_on_a_report_that_grew(self):
        self.snapshot()
        write(os.path.join(self.static, '2016', '.archive', 'missing.txt'), 'gone.png\n')
        with self.assertRaises(SystemExit):
            self.compare(strict=True)

    def test_strict_fails_without_a_snapshot(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.base, 'example.org', '2016'))
        self.compare()
        with self.assertRaises(SystemExit):
            self.compare(strict=True)

    def test_candidates_are_compared_with_the_live_archive(self):
        self.snapshot()                                 # the candidates: same as live
        shutil.rmtree(os.path.join(self.static, '2015', 'about'))
        self.compare(strict=True, candidates=True)      # a page only the candidate has
        with open(os.path.join(self.base, 'compare', 'example.org_2015.txt'), encoding='utf-8') as fh:
            text = fh.read()
        self.assertIn('candidate ' + os.path.join(self.base, 'example.org', '2015'), text)
        self.assertIn('## ADDED (1)\nabout/index.html', text)

    def test_strict_fails_on_a_page_the_candidate_lost(self):
        self.snapshot()
        shutil.rmtree(os.path.join(self.base, 'example.org', '2015', 'about'))
        with self.assertRaises(SystemExit):
            self.compare(strict=True, candidates=True)

    def test_candidates_next_to_the_live_archives_by_default(self):
        for year in ('2015', '2016'):
            shutil.copytree(os.path.join(self.static, year), os.path.join(self.static, year + '.candidate'))
        shutil.rmtree(os.path.join(self.static, '2016.candidate', 'about'))
        os.environ['XDG_STATE_HOME'], env = self.tmp, os.environ.get('XDG_STATE_HOME')
        self.addCleanup(lambda: os.environ.pop('XDG_STATE_HOME') if env is None
                        else os.environ.__setitem__('XDG_STATE_HOME', env))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            regress.compare(list(self.sites.values()), candidates='', strict=True)
        with open(os.path.join(self.tmp, 'wp-static-archive', 'compare', 'example.org_2016.txt'),
                  encoding='utf-8') as fh:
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
        self.addCleanup(lambda: os.environ.pop('XDG_STATE_HOME') if env is None
                        else os.environ.__setitem__('XDG_STATE_HOME', env))
        jobs = [(s, ['--candidate', s.url, s.install]) for s in self.sites.values()]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(regress.run_builds(jobs, 'candidate'), 0)
        self.assertEqual(calls[0], ['sudo', '-v'])
        self.assertEqual(calls[1], [regress.BUILD, '--candidate', 'https://example.org/2015/', '/srv/wp/2015'])
        self.assertEqual(len(calls), 3)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, 'wp-static-archive', 'logs',
                                                    'example.org_2016.candidate.log')))

    @unittest.skipUnless(shutil.which('cp'), 'no cp')
    def test_restore_swaps_the_folder_and_keeps_the_rebuilt_copy(self):
        self.snapshot()
        live = os.path.join(self.static, '2015')
        write(os.path.join(live, 'index.html'), 'regressed')
        with contextlib.redirect_stdout(io.StringIO()):
            regress.restore(self.base, self.sites['2015'])
        with open(os.path.join(live, 'index.html'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), '<p>2015</p>')
        kept = [d for d in os.listdir(self.static) if d.startswith('2015.regressed-')]
        self.assertEqual(len(kept), 1)
        self.assertFalse([d for d in os.listdir(self.static) if '.restoring-' in d])

    def restore_with(self, test, reload):
        """Restore 2015 after its block and its folder changed since the snapshot,
        with nginx -t and the reload answering as given."""
        self.snapshot()
        live = os.path.join(self.static, '2015')
        write(os.path.join(live, 'index.html'), 'regressed')
        changed = block('/2015/', self.static, '\n    # changed by a later deploy') + block('/2016/', self.static)
        write(self.snippet, changed)
        env = {'SUDO': '', 'NGINX_TEST': test, 'NGINX_RELOAD': reload}
        with patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            try:
                regress.restore(self.base, self.sites['2015'])
                ok = True
            except SystemExit:
                ok = False
        with open(os.path.join(live, 'index.html'), encoding='utf-8') as fh, \
                open(self.snippet, encoding='utf-8') as sn:
            page, snippet = fh.read(), sn.read()
        return ok, page, snippet, changed, sorted(os.listdir(self.static))

    @unittest.skipUnless(shutil.which('cp') and shutil.which('tee') and shutil.which('false'), 'no POSIX tools')
    def test_restore_puts_back_the_block_with_the_folder(self):
        ok, page, snippet, changed, _ = self.restore_with('true', 'true')
        self.assertTrue(ok)
        self.assertEqual(page, '<p>2015</p>')
        self.assertEqual(snippet, block('/2015/', self.static) + block('/2016/', self.static))

    @unittest.skipUnless(shutil.which('cp') and shutil.which('tee') and shutil.which('false'), 'no POSIX tools')
    def test_restore_whose_block_fails_nginx_t_changes_nothing(self):
        ok, page, snippet, changed, folders = self.restore_with('false', 'true')
        self.assertFalse(ok)
        self.assertEqual((page, snippet), ('regressed', changed))
        self.assertEqual(folders, ['2015', '2016'])

    @unittest.skipUnless(shutil.which('cp') and shutil.which('tee') and shutil.which('false'), 'no POSIX tools')
    def test_restore_that_cannot_reload_puts_both_back(self):
        ok, page, snippet, changed, folders = self.restore_with('true', 'false')
        self.assertFalse(ok)
        self.assertEqual((page, snippet), ('regressed', changed))
        self.assertEqual(folders, ['2015', '2016'])

    def test_restore_without_a_snapshot_changes_nothing(self):
        with self.assertRaises(SystemExit):
            regress.restore(self.base, self.sites['2015'])
        self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])


if __name__ == '__main__':
    unittest.main()
