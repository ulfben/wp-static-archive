"""wp-static-archive's command line: help, names, and what each command hands to
lib/build.sh. No builds run: run_builds is replaced by a recorder."""
import contextlib, io, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import archives  # noqa: E402
import cli  # noqa: E402
import sites  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        old = os.environ.get('WP_STATIC_ARCHIVE_CONFIG')
        os.environ['WP_STATIC_ARCHIVE_CONFIG'] = self.tmp
        self.addCleanup(lambda: os.environ.pop('WP_STATIC_ARCHIVE_CONFIG') if old is None
                        else os.environ.__setitem__('WP_STATIC_ARCHIVE_CONFIG', old))
        sites.record('https://example.org/2015/', '/srv/wp/2015', '/srv/static/2015', 'live')
        sites.record('https://example.org/2016/', '/srv/wp/2016', '/tmp/out', 'built')
        self.jobs = []
        old_run = archives.run_builds
        archives.run_builds = lambda jobs, done: self.jobs.extend(a for _, a in jobs) or 0
        self.addCleanup(setattr, archives, 'run_builds', old_run)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_help_names_every_command(self):
        code, out, _ = self.run_cli('help')
        self.assertEqual(code, 0)
        for name in cli.commands():
            self.assertRegex(out, rf'\n  {name}\b', f'{name} is not in the overview')
        self.assertEqual(out, self.run_cli()[1])                 # no command: the same overview
        code, out, _ = self.run_cli('help', 'candidate')
        self.assertIn('--dir DIR', out)

    def test_an_unknown_command_is_named_not_taken_for_a_site(self):
        code, _, _ = self.run_cli('rebiuld', '2015')
        self.assertIn("unknown command 'rebiuld'; did you mean build?", code)
        code, _, _ = self.run_cli('https://example.org/2017/', '/srv/wp/2017')
        self.assertIn('unknown command', code)

    def test_a_new_site_needs_its_url_and_install(self):
        code, _, _ = self.run_cli('build', 'https://example.org/2017/')
        self.assertIn('--install DIR', code)
        self.run_cli('build', 'https://example.org/2017/', '--install', '/srv/wp/2017')
        self.assertEqual(self.jobs[-1], ['https://example.org/2017/', os.path.abspath('/srv/wp/2017')])

    def test_a_known_site_by_its_short_name(self):
        self.run_cli('build', '2016')                     # built before: into the same folder again
        self.assertEqual(self.jobs[-1], ['https://example.org/2016/', '/srv/wp/2016', '/tmp/out'])
        self.run_cli('deploy', '2015')                    # live: rebuilt where it is served
        self.assertEqual(self.jobs[-1], ['--deploy', 'https://example.org/2015/', '/srv/wp/2015', '/srv/static/2015'])
        self.run_cli('deploy', '2016')                    # built only: the default place, not /tmp/out
        self.assertEqual(self.jobs[-1], ['--deploy', 'https://example.org/2016/', '/srv/wp/2016'])

    def test_changing_commands_need_sites_or_all(self):
        for cmd in ('deploy', 'candidate'):
            code, _, _ = self.run_cli(cmd)
            self.assertIn('--all', code)
        self.run_cli('deploy', '--all')                   # every live site, not the built one
        self.assertEqual(self.jobs, [['--deploy', 'https://example.org/2015/', '/srv/wp/2015', '/srv/static/2015']])

    def test_candidates_go_next_to_the_archive_or_into_a_folder(self):
        self.run_cli('candidate', '2015')
        self.assertEqual(self.jobs[-1], ['--candidate', 'https://example.org/2015/', '/srv/wp/2015'])
        self.run_cli('candidate', '--all', '--dir', os.path.join(self.tmp, 'c'))
        self.assertEqual(self.jobs[-1][-1], os.path.join(self.tmp, 'c', 'example.org', '2015'))

    def test_read_only_commands_refuse_a_site_that_is_not_live(self):
        code, _, _ = self.run_cli('compare', '--snapshot', self.tmp, '2016')
        self.assertIn('not live', code)

    def test_the_executable_runs(self):
        p = subprocess.run([sys.executable, os.path.join(ROOT, 'wp-static-archive'), '--version'],
                           capture_output=True, text=True)
        version = open(os.path.join(ROOT, 'VERSION'), encoding='utf-8').read().strip()
        self.assertEqual(p.stdout.strip(), f'wp-static-archive {version}')


if __name__ == '__main__':
    unittest.main()
