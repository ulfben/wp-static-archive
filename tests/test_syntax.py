"""Every script at least parses: bash, Python and PHP."""

import glob, os, py_compile, re, shutil, subprocess, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYTHON = [os.path.join(ROOT, 'wp-static-archive')] + glob.glob(
    os.path.join(ROOT, 'lib', '*.py')
)


class Syntax(unittest.TestCase):
    def test_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            for f in PYTHON:
                py_compile.compile(f, cfile=os.path.join(tmp, 'x.pyc'), doraise=True)

    @unittest.skipUnless(shutil.which('bash'), 'no bash')
    def test_bash(self):
        p = subprocess.run(
            ['bash', '-n', os.path.join(ROOT, 'lib', 'build.sh')],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_nothing_pipes_into_write_root(self):
        # `cmd FILE | write_root FILE` races: tee can empty FILE before cmd reads
        # it (an emptied nginx site config, in CI). replace_root is the way.
        lines = (
            open(os.path.join(ROOT, 'lib', 'build.sh'), encoding='utf-8')
            .read()
            .splitlines()
        )
        bad = [
            f'build.sh:{n}: {l.strip()}'
            for n, l in enumerate(lines, 1)
            if re.search(r'\|\s*(write_root|(\$SUDO\s+|sudo\s+)?tee)\b', l)
            and not l.lstrip().startswith('#')
        ]
        self.assertEqual(bad, [])

    @unittest.skipUnless(shutil.which('php'), 'no php')
    def test_php(self):
        p = subprocess.run(
            ['php', '-l', os.path.join(ROOT, 'lib', 'wp-helper.php')],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == '__main__':
    unittest.main()
