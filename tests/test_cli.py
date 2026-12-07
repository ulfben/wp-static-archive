"""wp-static-archive's command line: help, names, and what each command hands to
lib/build.sh. No builds run: run_builds is replaced by a recorder."""

import contextlib, io, json, os, subprocess, sys, tempfile, unittest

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
        self.addCleanup(
            lambda: (
                os.environ.pop('WP_STATIC_ARCHIVE_CONFIG')
                if old is None
                else os.environ.__setitem__('WP_STATIC_ARCHIVE_CONFIG', old)
            )
        )
        old_lock = os.environ.get('WP_STATIC_ARCHIVE_LOCK')
        os.environ['WP_STATIC_ARCHIVE_LOCK'] = os.path.join(self.tmp, 'lock')
        self.addCleanup(
            lambda: (
                os.environ.pop('WP_STATIC_ARCHIVE_LOCK')
                if old_lock is None
                else os.environ.__setitem__('WP_STATIC_ARCHIVE_LOCK', old_lock)
            )
        )
        self.addCleanup(self.let_go)
        sites.record(
            'https://example.org/2015/', '/srv/wp/2015', '/srv/static/2015', 'live'
        )
        sites.record('https://example.org/2016/', '/srv/wp/2016', '/tmp/out', 'built')
        self.jobs = []
        old_run = archives.run_builds
        archives.run_builds = lambda jobs, done: (
            self.jobs.extend(a for _, a in jobs) or 0
        )
        self.addCleanup(setattr, archives, 'run_builds', old_run)

    def let_go(self):
        if cli._held:
            os.close(cli._held[1])
            cli._held = None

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
        self.assertEqual(out, self.run_cli()[1])  # no command: the same overview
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
        self.assertEqual(
            self.jobs[-1],
            ['https://example.org/2017/', os.path.abspath('/srv/wp/2017')],
        )

    def test_a_known_site_by_its_short_name(self):
        self.run_cli('build', '2016')  # built before: into the same folder again
        self.assertEqual(
            self.jobs[-1], ['https://example.org/2016/', '/srv/wp/2016', '/tmp/out']
        )
        self.run_cli('deploy', '2015')  # live: rebuilt where it is served
        self.assertEqual(
            self.jobs[-1],
            [
                '--deploy',
                'https://example.org/2015/',
                '/srv/wp/2015',
                '/srv/static/2015',
            ],
        )
        self.run_cli('deploy', '2016')  # built only: the default place, not /tmp/out
        self.assertEqual(
            self.jobs[-1], ['--deploy', 'https://example.org/2016/', '/srv/wp/2016']
        )

    def test_changing_commands_need_sites_or_all(self):
        for cmd in ('deploy', 'candidate'):
            code, _, _ = self.run_cli(cmd)
            self.assertIn('--all', code)
        self.run_cli('deploy', '--all')  # every live site, not the built one
        self.assertEqual(
            self.jobs,
            [
                [
                    '--deploy',
                    'https://example.org/2015/',
                    '/srv/wp/2015',
                    '/srv/static/2015',
                ]
            ],
        )

    def test_candidates_go_next_to_the_archive_or_into_a_folder(self):
        self.run_cli('candidate', '2015')
        self.assertEqual(
            self.jobs[-1], ['--candidate', 'https://example.org/2015/', '/srv/wp/2015']
        )
        self.run_cli('candidate', '--all', '--dir', os.path.join(self.tmp, 'c'))
        self.assertEqual(
            self.jobs[-1][-1], os.path.join(self.tmp, 'c', 'example.org', '2015')
        )

    def test_read_only_commands_refuse_a_site_that_is_not_live(self):
        code, _, _ = self.run_cli('compare', '--snapshot', self.tmp, '2016')
        self.assertIn('not live', code)

    def archive_with_report(self, folder, url):
        os.makedirs(os.path.join(folder, '.archive'))
        with open(
            os.path.join(folder, '.archive', 'report.json'), 'w', encoding='utf-8'
        ) as fh:
            json.dump(
                {'tool': 'wp-static-archive', 'schema_version': 1, 'url': url}, fh
            )

    def pick(self, *argv):
        """The archives verify and inventory would read, or the error."""
        a = cli.parser()[0].parse_args(['verify', *argv])
        try:
            return [s.archive for s in cli.archives_for(sites.load(), a)]
        except SystemExit as e:
            return str(e.code)

    def test_verify_and_inventory_pick_archives_one_way(self):
        live = os.path.join(self.tmp, 'static', '2017')
        sites.record('https://example.org/2017/', '/srv/wp/2017', live, 'live')
        self.assertEqual(
            self.pick(), ['/srv/static/2015', live]
        )  # none named: every live site
        self.assertEqual(self.pick('2016'), ['/tmp/out'])  # named: built is fine
        self.assertIn('no candidate in', self.pick('2017', '--candidate'))
        self.archive_with_report(live + '.candidate', 'https://example.org/2017/')
        self.assertEqual(self.pick('2017', '--candidate'), [live + '.candidate'])
        elsewhere = os.path.join(self.tmp, 'c')
        self.archive_with_report(
            os.path.join(elsewhere, 'example.org', '2015'), 'https://example.org/2016/'
        )
        self.assertIn(
            'is the archive of https://example.org/2016/, not of https://example.org/2015/',
            self.pick('2015', '--candidate', '--dir', elsewhere),
        )
        self.assertIn(
            '--dir goes with --candidate', self.pick('2015', '--dir', elsewhere)
        )
        os.makedirs(os.path.join(elsewhere, 'example.org', '2016'))
        self.assertIn(
            'not a candidate this tool can read',
            self.pick('2016', '--candidate', '--dir', elsewhere),
        )

    @unittest.skipIf(os.name != 'posix', 'flock is POSIX only')
    def test_one_changing_command_at_a_time(self):
        lock = os.environ['WP_STATIC_ARCHIVE_LOCK']
        holder = subprocess.Popen(
            [
                sys.executable,
                '-c',
                'import fcntl, os, sys\n'
                'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)\n'
                'fcntl.flock(fd, fcntl.LOCK_EX)\n'
                'os.write(fd, b"pid 1, someone: deploy 2015")\n'
                'print("held", flush=True)\n'
                'sys.stdin.read()\n',
                lock,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(lambda: holder.stdin.closed or holder.stdin.close())
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        code, _, _ = self.run_cli('build', '2016')
        self.assertIn('another wp-static-archive command', str(code))
        self.assertIn('someone: deploy 2015', str(code))
        self.assertEqual(self.jobs, [])
        self.assertEqual(self.run_cli('list')[0], 0)  # reading needs no lock
        holder.stdin.close()
        holder.wait()
        self.assertEqual(self.run_cli('build', '2016')[0], 0)  # free again
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(
            self.run_cli('deploy', '2015')[0], 0
        )  # this process holds it: no conflict
        self.assertEqual(len(self.jobs), 2)

    def test_the_executable_runs(self):
        p = subprocess.run(
            [sys.executable, os.path.join(ROOT, 'wp-static-archive'), '--version'],
            capture_output=True,
            text=True,
        )
        version = open(os.path.join(ROOT, 'VERSION'), encoding='utf-8').read().strip()
        self.assertEqual(p.stdout.strip(), f'wp-static-archive {version}')


if __name__ == '__main__':
    unittest.main()
