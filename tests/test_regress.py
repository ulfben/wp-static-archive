"""tests/regress/regress: compare --strict and restore, on a made-up nginx dir."""
import contextlib, importlib.machinery, importlib.util, io, os, shutil, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, 'tests', 'regress', 'regress')
_loader = importlib.machinery.SourceFileLoader('regress', PATH)
_spec = importlib.util.spec_from_loader('regress', _loader)
regress = importlib.util.module_from_spec(_spec)
_loader.exec_module(regress)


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

    def snapshot(self):
        for year in ('2015', '2016'):
            shutil.copytree(os.path.join(self.static, year), os.path.join(self.base, 'example.org', year))
        shutil.copy(self.snippet, self.base)

    def compare(self, *wanted, strict=False):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            regress.compare(self.base, list(wanted), strict)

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

    @unittest.skipUnless(shutil.which('cp'), 'no cp')
    def test_restore_swaps_the_folder_and_keeps_the_rebuilt_copy(self):
        self.snapshot()
        live = os.path.join(self.static, '2015')
        write(os.path.join(live, 'index.html'), 'regressed')
        with contextlib.redirect_stdout(io.StringIO()):
            regress.restore(self.base, ['example.org/2015'])
        with open(os.path.join(live, 'index.html'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), '<p>2015</p>')
        kept = [d for d in os.listdir(self.static) if d.startswith('2015.regressed-')]
        self.assertEqual(len(kept), 1)
        self.assertFalse([d for d in os.listdir(self.static) if '.restoring-' in d])

    def test_restore_without_a_snapshot_changes_nothing(self):
        with self.assertRaises(SystemExit):
            regress.restore(self.base, ['example.org/2015'])
        self.assertEqual(sorted(os.listdir(self.static)), ['2015', '2016'])


if __name__ == '__main__':
    unittest.main()
