"""Every script at least parses: bash, Python and PHP."""
import glob, os, py_compile, shutil, subprocess, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = [os.path.join(ROOT, f) for f in ('wp-static-archive-verify', 'wp-static-archive-submit',
                                         os.path.join('tests', 'regress', 'regress'))] + \
    glob.glob(os.path.join(ROOT, 'lib', '*.py'))


class Syntax(unittest.TestCase):
    def test_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            for f in PYTHON:
                py_compile.compile(f, cfile=os.path.join(tmp, 'x.pyc'), doraise=True)

    @unittest.skipUnless(shutil.which('bash'), 'no bash')
    def test_bash(self):
        p = subprocess.run(['bash', '-n', os.path.join(ROOT, 'wp-static-archive')], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    @unittest.skipUnless(shutil.which('php'), 'no php')
    def test_php(self):
        p = subprocess.run(['php', '-l', os.path.join(ROOT, 'lib', 'wp-helper.php')], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == '__main__':
    unittest.main()
