"""wp-static-archive-submit: which addresses it would send, without sending any.

The archive in tests/fixtures/submit/static/2010 is served by the nginx block
in static-archive-site.example.conf.in, which has the same shape as the ones
wp-static-archive writes. Settings, keys and state are kept in a temporary
home, so the person's own never take part.
"""
import json, os, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, 'tests', 'fixtures', 'submit')
SUBMIT = os.path.join(ROOT, 'wp-static-archive-submit')
BASE = 'https://site.example/2010/'

PAGES = {BASE, BASE + 'news/', BASE + '?p=12'}
FILES = {BASE + 'wp-content/uploads/photo.jpg', BASE + 'wp-content/uploads/talk.pdf',
         BASE + 'wp-content/uploads/my%20slides.pdf'}


def slurp(f):
    with open(f, encoding='utf-8') as fh:
        return fh.read()


class Submit(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='wsa-submit-')
        snippets = os.path.join(self.home, 'nginx', 'snippets')
        os.makedirs(snippets)
        conf = slurp(os.path.join(FIX, 'static-archive-site.example.conf.in'))
        conf = conf.replace('@STATIC@', os.path.join(FIX, 'static').replace(os.sep, '/'))
        with open(os.path.join(snippets, 'static-archive-site.example.conf'), 'w', encoding='utf-8') as fh:
            fh.write(conf)
        self.state = os.path.join(self.home, 'state', 'wp-static-archive', 'submitted.json')
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('WAYBACK_', 'XDG_', 'WP_STATIC'))}
        self.env.update(HOME=self.home, USERPROFILE=self.home, NGINX_DIR=os.path.join(self.home, 'nginx'),
                        XDG_STATE_HOME=os.path.join(self.home, 'state'),
                        WP_STATIC_ARCHIVE_CONFIG=os.path.join(self.home, 'config'), PYTHONIOENCODING='utf-8')

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_submit(self, *args):
        return subprocess.run([sys.executable, SUBMIT, *args], capture_output=True, text=True,
                              encoding='utf-8', env=self.env, timeout=60)

    def listed(self, *args):
        p = self.run_submit('--dry-run', '--list', *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return {l.strip() for l in p.stdout.splitlines() if l.startswith('  https://')}

    def test_pages_at_their_public_addresses(self):
        # index.html -> its folder, index.html@p=12.html -> ?p=12; leftovers and .archive/ are not pages
        self.assertEqual(self.listed(), PAGES)

    def test_protected_pages_never_submitted(self):
        # .archive/protected.txt (WordPress passwords) and auth_basic locations, not the commented example
        got = self.listed('--files')
        self.assertFalse([u for u in got if 'jury' in u], got)
        self.assertIn(BASE + 'news/', got)

    def test_linked_files(self):
        # only files in this archive that exist; query and fragment dropped; names quoted
        self.assertEqual(self.listed('--files'), PAGES | FILES)

    def test_one_archive_by_name(self):
        self.assertEqual(self.listed('site.example/2010'), PAGES)
        p = self.run_submit('--dry-run', 'site.example/2011')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('site.example/2011', p.stderr)

    def test_resumes_from_state(self):
        os.makedirs(os.path.dirname(self.state))
        with open(self.state, 'w', encoding='utf-8') as fh:
            json.dump({BASE: {'status': 'success'}, BASE + 'news/': {'status': 'error'}}, fh)
        self.assertEqual(self.listed(), PAGES - {BASE})        # failed ones are tried again

    def test_no_keys_no_requests(self):
        p = self.run_submit()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('no archive.org keys', p.stderr)
        self.assertNotIn('account:', p.stdout)

    def test_keys_never_printed(self):
        os.makedirs(os.path.join(self.home, 'config'))
        keys = os.path.join(self.home, 'config', 'wayback-keys')
        with open(keys, 'w', encoding='utf-8') as fh:
            fh.write('WAYBACK_ACCESS_KEY=ACCESS-SENTINEL\nWAYBACK_SECRET_KEY=SECRET-SENTINEL\n')
        os.chmod(keys, 0o600)
        p = self.run_submit('--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn('SENTINEL', p.stdout + p.stderr)


if __name__ == '__main__':
    unittest.main()
