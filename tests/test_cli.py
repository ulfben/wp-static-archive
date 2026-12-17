"""wp-static-archive's command line: help, names, and what each command hands to
lib/build.sh. No builds run: run_builds is replaced by a recorder."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'lib'))
import archives  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402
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

    def test_the_command_table_and_the_overview_agree(self):
        names = [c.name for c in cli.COMMANDS]
        self.assertEqual(names, cli.commands())
        _, sub = cli.parser()
        self.assertEqual(names, list(sub.choices))
        referenced = [name for name, _ in cli._overview_commands()]
        self.assertEqual(sorted(set(referenced)), sorted(names))
        for command in cli.COMMANDS:
            self.assertIn(
                command.name, referenced, f'{command.name} has no overview line'
            )
            if command.own_help:
                self.assertEqual(
                    sub.choices[command.name].description,
                    command.summary
                    + ('\n\n' + command.detail if command.detail else ''),
                )
            for name, block in cli._overview_commands():
                if name != command.name:
                    continue
                lines = command.overview[block]
                self.assertTrue(
                    lines[0].startswith(f'  {command.name} '),
                    f'{command.name} overview starts with {lines[0]!r}',
                )
                self.assertIn('\n'.join(lines), cli.OVERVIEW)
        self.assertEqual(cli.OVERVIEW, cli._render_overview())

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

    def test_a_broken_list_of_sites_is_a_usage_error(self):
        path = os.path.join(self.tmp, 'sites')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('not a site line\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(['list']), 2)
        self.assertIn('expected URL, install, archive folder', err.getvalue())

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
        except common.UsageError as e:
            return str(e)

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


class Links(unittest.TestCase):
    """links: the build's lib/links.py on each archive, report only and with
    no time limit, with the pages' dates from WordPress. No network: links.main
    is replaced by a recorder."""

    setUp = Cli.setUp
    let_go = Cli.let_go
    run_cli = Cli.run_cli

    def env(self, **values):
        for name, value in values.items():
            old = os.environ.get(name)
            os.environ[name] = value
            self.addCleanup(
                lambda n=name, o=old: (
                    os.environ.pop(n) if o is None else os.environ.__setitem__(n, o)
                )
            )

    def links_run(
        self, *argv, dates='2017-06-01 10:00:00,post,https://example.org/2017/a/\n'
    ):
        import links

        calls = []

        def fake_main(args):
            a = dict(zip(args[::2], args[1::2]))
            with open(a['--dates'], encoding='utf-8') as fh:
                calls.append((args, fh.read()))
            with open(
                os.path.join(a['--reports'], 'external.txt'), 'w', encoding='utf-8'
            ) as fh:
                fh.write('# Links to other sites\n')
            print('EXT_LINKS=7')
            print('EXT_UNDECIDED=1')
            print('EXT_PENDING=0')
            return 0

        with (
            patch.object(links, 'main', fake_main),
            patch.object(cli, 'page_dates', lambda install: dates),
        ):
            code, out, err = self.run_cli('links', *argv)
        return code, out, err, calls

    def setup_site(self):
        self.install = os.path.join(self.tmp, 'wp', '2017')
        self.archive = os.path.join(self.tmp, 'static', '2017')
        os.makedirs(self.install)
        os.makedirs(self.archive)
        sites.record('https://example.org/2017/', self.install, self.archive, 'built')
        self.env(
            XDG_STATE_HOME=os.path.join(self.tmp, 'state'),
            EXTERNAL_LINKS='annotate',
            CACHE_DIR=os.path.join(self.tmp, 'cache'),
        )

    def test_the_build_lookups_with_no_time_limit_and_no_page_changed(self):
        self.setup_site()
        code, out, err, calls = self.links_run('2017')
        self.assertEqual(0, code, err)
        self.assertEqual(1, len(calls))
        args, dates = calls[0]
        a = dict(zip(args[::2], args[1::2]))
        self.assertEqual(self.archive, a['--site'])
        self.assertEqual('/2017', a['--sub'])
        self.assertEqual('https://example.org/2017/', a['--url'])
        self.assertEqual('annotate', a['--mode'])
        self.assertEqual('0', a['--budget'])
        self.assertEqual(os.path.join(self.tmp, 'cache', 'links'), a['--cache'])
        self.assertEqual(os.path.join(self.tmp, 'link-hosts.txt'), a['--hosts'])
        self.assertIn('--report-only', args)
        self.assertIn('https://example.org/2017/a/', dates)
        report = os.path.join(
            self.tmp, 'state', 'wp-static-archive', 'links', 'example.org_2017.txt'
        )
        self.assertTrue(os.path.isfile(report))
        self.assertIn('example.org/2017: 7 links to other sites checked, 1 hosts', out)

    def test_without_wordpress_there_are_no_dates_to_look_up_for(self):
        self.setup_site()
        code, _, err, calls = self.links_run('2017', dates=None)
        self.assertEqual(1, code)
        self.assertEqual([], calls)
        self.assertIn('did not list its pages', err)

    def test_off_means_nothing_to_look_up(self):
        self.setup_site()
        self.env(EXTERNAL_LINKS='off')
        code, out, _, calls = self.links_run('2017')
        self.assertEqual(0, code)
        self.assertEqual([], calls)
        self.assertIn('nothing to look up', out)

    def test_it_runs_beside_a_build(self):
        self.assertNotIn('links', cli.CHANGES)  # no lock: the cache merges instead


class Check(unittest.TestCase):
    """check in the CLI: which archive each site's check reads, the kept block
    it serves both sides with, and the exit status. No browser runs here;
    tests/test_check.py runs one on a fixture archive."""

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
        self.nginx = os.path.join(self.tmp, 'nginx')
        os.makedirs(os.path.join(self.nginx, 'snippets'))
        nginx = patch.object(archives, 'NGINX_DIR', self.nginx)
        nginx.start()
        self.addCleanup(nginx.stop)
        self.calls = []

    def archive(self, url, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(path, '.archive'))
        with open(
            os.path.join(path, '.archive', 'report.json'), 'w', encoding='utf-8'
        ) as fh:
            json.dump({'tool': 'wp-static-archive', 'url': url}, fh)
        return path

    def site(self, url, archive, status='live'):
        sites.record(url, os.path.join(self.tmp, 'wp'), archive, status)

    def snippet(self, host, path, block='# hand edit: deny all\n'):
        with open(
            os.path.join(self.nginx, 'snippets', f'static-archive-{host}.conf'),
            'w',
            encoding='utf-8',
        ) as fh:
            fh.write(
                f'# BEGIN static-archive {path}\n{block}# END static-archive {path}\n'
            )

    def fake_check(self, *codes):
        module = types.ModuleType('check')

        def check_archive(archive, **options):
            self.calls.append((archive, options))
            return codes[min(len(self.calls), len(codes)) - 1]

        module.check_archive = check_archive
        return patch.dict(sys.modules, {'check': module})

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_the_kept_block_is_merged_and_candidate_compares_with_live(self):
        live = self.archive('https://example.org/2015/', '2015')
        candidate = self.archive('https://example.org/2015/', '2015.candidate')
        self.site('https://example.org/2015/', live)
        self.snippet('example.org', '/2015/')
        with self.fake_check(0):
            code, _, _ = self.run_cli(
                'check', '2015', '--candidate', '--pages', 'all', '--out', '/tmp/o'
            )
        self.assertEqual(code, 0)
        [(archive, options)] = self.calls
        self.assertEqual(archive, candidate)
        self.assertEqual(options['against'], 'live')  # the default for --candidate
        self.assertEqual(options['pages'], None)  # all
        self.assertEqual(options['tag'], '.candidate')
        self.assertEqual(options['out'], '/tmp/o')
        self.assertIn('# hand edit: deny all', options['kept'])
        self.assertIn('# BEGIN static-archive /2015/', options['kept'])

    def test_a_site_without_a_block_is_checked_without_one(self):
        live = self.archive('https://example.org/2015/', '2015')
        self.site('https://example.org/2015/', live)
        with self.fake_check(0):
            code, _, _ = self.run_cli('check', '2015')
        self.assertEqual(code, 0)
        [(_, options)] = self.calls
        self.assertIsNone(options['kept'])
        self.assertIsNone(options['against'])
        self.assertEqual(options['pages'], 12)  # the default sample, not every page

    def test_against_none_skips_the_default_comparison(self):
        live = self.archive('https://example.org/2015/', '2015')
        self.archive('https://example.org/2015/', '2015.candidate')
        self.site('https://example.org/2015/', live)
        with self.fake_check(0):
            code, _, _ = self.run_cli(
                'check', '2015', '--candidate', '--against', 'none'
            )
        self.assertEqual(code, 0)
        [(_, options)] = self.calls
        self.assertIsNone(options['against'])

    def test_one_report_per_site_and_the_worst_status(self):
        one = self.archive('https://example.org/2015/', '2015')
        two = self.archive('https://example.org/2016/', '2016')
        self.site('https://example.org/2015/', one)
        self.site('https://example.org/2016/', two)
        with self.fake_check(1, 0):
            self.assertEqual(self.run_cli('check', '2015', '2016')[0], 1)
        self.assertEqual([a for a, _ in self.calls], [one, two])
        self.calls.clear()
        with self.fake_check(0, 2):
            self.assertEqual(self.run_cli('check', '2015', '2016')[0], 2)

    def test_usage_and_an_archive_that_cannot_be_served_are_2(self):
        live = self.archive('https://example.org/2015/', '2015')
        self.site('https://example.org/2015/', live)
        code, _, err = self.run_cli('check', '2015', '--dir', self.tmp)
        self.assertEqual(code, 2)
        self.assertIn('--dir goes with --candidate', err)
        code, _, err = self.run_cli('check', '2015', '--public', '--against', 'live')
        self.assertEqual(code, 2)
        self.assertIn('cannot be combined with --against', err)
        code, _, err = self.run_cli('check', '2015', '--candidate', '--public')
        self.assertEqual(code, 2)  # the public address serves the live archive
        self.assertIn('not the candidate', err)
        code, _, _ = self.run_cli('check', '2015', '--pages', '0')
        self.assertEqual(code, 2)  # argparse on check exits 2
        code, _, err = self.run_cli('check', '2015', '--candidate')
        self.assertEqual(code, 2)  # no candidate next to it
        self.assertIn('has no candidate', err)
        code, _, err = self.run_cli('check', '2015', '--jobs', '0')
        self.assertEqual(code, 2)
        self.assertIn('--jobs must be at least 1', err)
        with self.fake_check(2):
            code, _, _ = self.run_cli('check', '2015')
        self.assertEqual(code, 2)

    def test_the_way_verify_and_inventory_pick_an_archive_usage_errors_are_2(self):
        live = self.archive('https://example.org/2017/', '2017')
        self.site('https://example.org/2017/', live)
        self.site(
            'https://example.org/2015/',
            self.archive('https://example.org/2015/', '2015'),
        )
        self.site(
            'https://example.org/2016/',
            self.archive('https://example.org/2016/', '2016'),
        )
        elsewhere = os.path.join(self.tmp, 'c')
        self.archive(
            'https://example.org/2016/', os.path.join('c', 'example.org', '2015')
        )
        code, _, err = self.run_cli('verify', '2017', '--candidate')
        self.assertEqual(code, 2)  # no candidate next to it
        self.assertIn('has no candidate', err)
        code, _, err = self.run_cli(
            'inventory', '2015', '--candidate', '--dir', elsewhere
        )
        self.assertEqual(code, 2)  # that folder is another site's archive
        self.assertIn('is the archive of https://example.org/2016/', err)
        os.makedirs(os.path.join(elsewhere, 'example.org', '2016'))
        code, _, err = self.run_cli('verify', '2016', '--candidate', '--dir', elsewhere)
        self.assertEqual(code, 2)  # the folder holds no report this tool can read
        self.assertIn('not a candidate this tool can read', err)
        code, _, err = self.run_cli('verify', '2015', '--dir', elsewhere)
        self.assertEqual(code, 2)
        self.assertIn('--dir goes with --candidate', err)

    def test_public_loads_the_site_not_the_private_server(self):
        live = self.archive('https://example.org/2015/', '2015')
        self.site('https://example.org/2015/', live)
        with self.fake_check(0):
            code, _, _ = self.run_cli('check', '2015', '--public')
        self.assertEqual(code, 0)
        [(_, options)] = self.calls
        self.assertTrue(options['public'])
        self.assertIsNone(options['kept'])


if __name__ == '__main__':
    unittest.main()
