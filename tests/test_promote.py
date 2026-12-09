"""lib/build.sh --promote (deploy --candidate) on made-up archives, with a
made-up nginx: what happens to the builds nginx served, when the live check or
putting nginx back fails, when the list of sites can't be written, and to a
candidate whose files changed after it was built.

nginx, pgrep and curl are stand-ins (scripts on PATH): the test is of what
build.sh does with their answers. The real thing is in the end-to-end tests."""

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, 'lib', 'build.sh')
ROUTES = os.path.join(ROOT, 'lib', 'routes.py')
URL = 'http://example.org/2015/'

# curl as nginx would answer: the build the configuration it last loaded
# (FAKE_LOADED) names, or the one in FAKE_BUILD; 200 for the front page;
# FAKE_CURL_DOWN: no answer.
CURL = r"""#!/bin/sh
[ -n "$FAKE_CURL_DOWN" ] && exit 7
for a in "$@"; do last=$a; done
case "$*" in *%{http_code}*) printf 200; exit 0;; esac
case "$last" in *.wp-static-archive-generation*)
  if [ -n "$FAKE_BUILD" ]; then printf %s "$FAKE_BUILD"
  else sed -n 's/.*wp-static-archive-generation.*return 200 "\([^"]*\)".*/\1/p' "$FAKE_LOADED"; fi;;
esac
"""
# pgrep: an nginx master always; old workers when FAKE_SHUTTING_DOWN is set.
PGREP = """#!/bin/sh
case "$*" in *"shutting down"*) [ -n "$FAKE_SHUTTING_DOWN" ];; *master*) exit 0;; *) exit 1;; esac
"""
# the reload: nginx loads the snippet on disk (FAKE_LOADED is what it runs),
# except from call number FAKE_RELOAD_FAILS_FROM on, when it fails.
RELOAD = """#!/bin/sh
n=$(( $(cat "$FAKE_COUNT" 2>/dev/null || echo 0) + 1 )); echo $n > "$FAKE_COUNT"
[ -z "$FAKE_RELOAD_FAILS_FROM" ] || [ $n -lt "$FAKE_RELOAD_FAILS_FROM" ] || exit 1
cp "$FAKE_SNIPPET" "$FAKE_LOADED"
"""


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)


@unittest.skipUnless(
    os.name == 'posix' and shutil.which('bash') and shutil.which('python3'),
    'build.sh needs bash, GNU tools and python3',
)
class Promote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = self.t = tmp.name
        self.www, self.nginx, self.bin = f'{t}/www', f'{t}/nginx', f'{t}/bin'
        self.archive, self.config = f'{t}/archive/2015', f'{t}/config'
        self.snippet = f'{self.nginx}/snippets/static-archive-example.org.conf'
        os.makedirs(f'{self.www}/2015')
        write(
            f'{self.nginx}/sites-enabled/site',
            f'server {{\n    root {self.www};\n    include snippets/static-archive-example.org.conf;\n}}\n',
        )
        write(f'{self.nginx}/htpasswd-example.org', 'user:x\n')
        for name, text in (('curl', CURL), ('pgrep', PGREP), ('reload', RELOAD)):
            write(f'{self.bin}/{name}', text, 0o755)
        # the build nginx serves now, in a folder of its own
        first = f'{self.archive}.builds/20260101-000000'
        self.build(f'{first}/2015', 'first')
        block = subprocess.run(
            [
                'python3',
                '-I',
                ROUTES,
                'block',
                '--archive',
                f'{first}/2015',
                '--root',
                first,
                '--htpasswd',
                f'{self.nginx}/htpasswd-example.org',
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        write(self.snippet, '# Static archives\n' + block)
        shutil.copy(self.snippet, f'{self.t}/loaded.conf')  # what nginx runs
        self.first = first

    def build(self, folder, page, url=URL):
        write(f'{folder}/index.html', f'<p>{page}</p>')
        write(
            f'{folder}/.archive/report.json',
            json.dumps(
                {
                    'schema_version': 1,
                    'tool': 'wp-static-archive',
                    'version': 'x',
                    'status': 'candidate',
                    'url': url,
                    'install': f'{self.www}/2015',
                    'output': folder,
                    'counts': {},
                    'deploy': {
                        'ready': True,
                        'errors': [],
                        'warnings': [],
                        'review': [],
                    },
                }
            ),
        )
        write(
            f'{folder}/.archive/routes.json',
            json.dumps(
                {
                    'schema_version': 1,
                    'path': '/2015/',
                    'deny': ['dotfiles', 'php'],
                    'plain_permalinks': False,
                    'query_loop_pagination': False,
                    'flash_to_mp4': False,
                    'redirects': [],
                    'protected': [],
                }
            ),
        )

    def promote(self, page='new', **env):
        """A candidate with PAGE as its front page, promoted. The build
        folder's name is the time, to the second: one a second."""
        time.sleep(1.1)
        cand = f'{self.archive}.candidate'
        if not os.path.exists(cand):
            self.build(cand, page)
        e = dict(
            os.environ,
            PATH=f'{self.bin}:{os.environ["PATH"]}',
            NGINX_DIR=self.nginx,
            WP_STATIC_ARCHIVE_CONFIG=self.config,
            SUDO='',
            NGINX_TEST='true',
            NGINX_RELOAD=f'{self.bin}/reload',
            FAKE_SNIPPET=self.snippet,
            FAKE_COUNT=f'{self.t}/reloads',
            FAKE_LOADED=f'{self.t}/loaded.conf',
        )
        e.update(env)
        with open(f'{self.t}/reloads', 'w') as fh:
            fh.write('0')
        return subprocess.run(
            ['bash', BUILD, '--promote', cand, URL, f'{self.www}/2015', self.archive],
            capture_output=True,
            text=True,
            env=e,
        )

    def served(self):
        with open(self.snippet, encoding='utf-8') as fh:
            return re.search(
                r'location \^~ /2015/ \{\n    root ([^;]+);', fh.read()
            ).group(1)

    def builds(self):
        return sorted(os.listdir(f'{self.archive}.builds'))

    def listed(self):
        with open(f'{self.config}/sites', encoding='utf-8') as fh:
            return re.search(r'\t([^\t]+)\tlive\n', fh.read()).group(1)

    def test_previous_builds_stay_until_nginx_is_done_with_them(self):
        p = self.promote('second')
        self.assertEqual(0, p.returncode, p.stderr)
        second = self.served()
        self.assertNotEqual(second, self.first)
        self.assertEqual(self.listed(), f'{second}/2015')
        self.assertTrue(os.path.isdir(self.first))  # old workers may still read it
        self.assertFalse(os.path.exists(f'{self.archive}.candidate'))
        # not someone else's folder, ever
        self.build(
            f'{self.archive}.builds/20250101-000000/2015',
            'other',
            url='http://example.org/2016/',
        )
        p = self.promote(
            'third', FAKE_SHUTTING_DOWN='1'
        )  # old workers still busy: all stay
        self.assertEqual(0, p.returncode, p.stderr)
        third = self.served()
        self.assertEqual(4, len(self.builds()))
        p = self.promote('fourth')  # nginx done with them: they go
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertEqual(
            self.builds(),
            sorted(
                [
                    '20250101-000000',
                    os.path.basename(third),
                    os.path.basename(self.served()),
                ]
            ),
        )
        self.assertIn('stays (no archive of', p.stderr)

    def test_the_live_check_wants_the_new_build_even_if_its_front_page_is_the_same(
        self,
    ):
        shutil.copytree(
            f'{self.first}/2015',
            f'{self.archive}.candidate',
            copy_function=shutil.copy2,
        )
        p = self.promote()  # same front page, time and size
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertIn('serves build ' + os.path.basename(self.served()), p.stdout)
        # nginx still answering with the build before: not published
        before = self.served()
        p = self.promote(FAKE_BUILD=os.path.basename(before))
        self.assertNotEqual(0, p.returncode)
        self.assertIn('does not serve build', p.stderr)
        self.assertEqual(self.served(), before)

    def test_a_failed_live_check_and_a_failed_rollback_keep_both_builds(self):
        p = self.promote(FAKE_CURL_DOWN='1', FAKE_RELOAD_FAILS_FROM='2')
        self.assertNotEqual(0, p.returncode)
        self.assertIn('nginx did not reload the restored files', p.stderr)
        self.assertIn('since nginx may have served it', p.stderr)
        self.assertEqual(self.served(), self.first)  # the files are put back...
        self.assertEqual(2, len(self.builds()))  # ...and nginx may serve either build
        self.assertTrue(os.path.isfile(f'{self.first}/2015/index.html'))
        # The next publish: the files name the first build, but nginx still
        # runs the configuration that serves the failed one, and no worker is
        # shutting down. Neither goes.
        failed = [b for b in self.builds() if b != os.path.basename(self.first)][0]
        self.assertIn(
            f'return 200 "{failed}"',
            open(f'{self.t}/loaded.conf', encoding='utf-8').read(),
        )
        p = self.promote('next')
        self.assertEqual(0, p.returncode, p.stderr)
        self.assertIn(f'nginx answers with build {failed}', p.stdout + p.stderr)
        self.assertEqual(3, len(self.builds()))
        self.assertIn(failed, self.builds())

    def test_a_failed_nginx_file_restore_keeps_backups_without_reloading(self):
        sudo = f'{self.bin}/sudo'
        write(
            sudo,
            """#!/bin/sh
if [ "$1" = tee ] && [ "$2" = "$FAKE_SNIPPET" ] && [ "$(cat "$FAKE_COUNT")" = 1 ]; then
    exit 1
fi
exec "$@"
""",
            0o755,
        )
        tmpdir = f'{self.t}/tmp'
        os.mkdir(tmpdir)
        p = self.promote(SUDO=sudo, FAKE_CURL_DOWN='1', TMPDIR=tmpdir)

        self.assertNotEqual(0, p.returncode)
        with open(f'{self.t}/reloads', encoding='utf-8') as fh:
            self.assertEqual('1', fh.read().strip())
        self.assertIn(f'could not restore {self.snippet}', p.stderr)
        self.assertIn('restore failed: check', p.stderr)
        self.assertNotEqual(self.first, self.served())
        with open(f'{self.t}/loaded.conf', encoding='utf-8') as fh:
            self.assertIn(f'return 200 "{os.path.basename(self.served())}"', fh.read())
        self.assertEqual(2, len(self.builds()))
        backups = [f'{tmpdir}/{name}' for name in os.listdir(tmpdir)]
        self.assertTrue(any(os.path.isfile(f'{folder}/files') for folder in backups))

    @unittest.skipIf(
        hasattr(os, 'geteuid') and os.geteuid() == 0, 'root writes anywhere'
    )
    def test_a_list_of_sites_that_cannot_be_written_fails_the_publish(self):
        os.makedirs(self.config)
        os.chmod(self.config, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, self.config, stat.S_IRWXU)
        p = self.promote()
        self.assertNotEqual(0, p.returncode)
        self.assertIn('Record it by hand', p.stderr)
        self.assertNotEqual(self.served(), self.first)  # published...
        self.assertTrue(os.path.isdir(self.first))  # ...and nothing removed

    def test_a_candidate_whose_files_changed_is_not_published(self):
        cand = f'{self.archive}.candidate'
        self.build(cand, 'new')
        write(f'{cand}/wp-content/uploads/backup.sql', 'DROP TABLE')
        p = self.promote()
        self.assertNotEqual(0, p.returncode)
        self.assertIn('need a decision now', p.stderr)
        os.remove(f'{cand}/wp-content/uploads/backup.sql')
        os.symlink('/etc/passwd', f'{cand}/notes.txt')
        p = self.promote()
        self.assertNotEqual(0, p.returncode)
        self.assertIn('symbolic links', p.stderr)
        self.assertEqual(self.served(), self.first)
        self.assertEqual(self.builds(), [os.path.basename(self.first)])
        self.assertTrue(os.path.isdir(cand))


if __name__ == '__main__':
    unittest.main()
