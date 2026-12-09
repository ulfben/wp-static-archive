"""lib/inventory.py: which files an archive publishes and which need a decision."""

import os
import subprocess
import sys
import tempfile
import unittest

from tests.archive_fixture import ROOT

TOOL = os.path.join(ROOT, 'lib', 'inventory.py')


def write(path, text=''):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = os.path.join(tmp.name, 'site')
        self.reports = os.path.join(tmp.name, 'reports')
        self.fixes = os.path.join(tmp.name, 'fixes.txt')
        files = {
            'index.html': '<a href="downloads/presskit.zip">Press kit</a> <img src="/2015/wp-content/uploads/a.jpg">'
            '<a href="private-dinner/">Dinner</a>',
            'private-dinner/index.html': 'A page with a word in its address',
            'style.css': 'body { background: url("img/bg.png") }',
            'img/bg.png': '',
            'wp-content/uploads/a.jpg': '',
            'wp-content/uploads/b.jpg': '',
            'downloads/presskit.zip': '',
            'downloads/attendees.csv': '',
            'old/site-backup.pdf': '',
            'wp-content/uploads/db.sql.gz': '',
            'wp-content/uploads/Thumbs.db': '',
            'keynote/opening.key': '',
            '.archive/report.json': '{}',
            'wp-content/gallery/x/01.jpg_backup': '',
            'sitemap.xml.gz': '',
        }
        for rel, text in files.items():
            write(os.path.join(self.site, *rel.split('/')), text)

    def run_tool(self, *args):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                TOOL,
                '--site',
                self.site,
                '--reports',
                self.reports,
                '--fixes',
                self.fixes,
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return dict(line.split('=', 1) for line in p.stdout.split())

    def lines(self, name):
        with open(os.path.join(self.reports, name), encoding='utf-8') as fh:
            return fh.read().splitlines()

    def test_classes(self):
        out = self.run_tool()
        self.assertEqual('2', out['INV_EXCLUDED'])  # the dump and Thumbs.db
        self.assertFalse(
            os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz'))
        )
        self.assertEqual(
            [
                'downloads/attendees.csv',
                'downloads/presskit.zip',
                'keynote/opening.key',
                'old/site-backup.pdf',
            ],
            sorted(self.lines('inventory-pending.txt')),
        )
        self.assertEqual('4', out['INV_PENDING'])
        self.assertTrue(
            os.path.exists(os.path.join(self.site, '.archive/report.json'))
        )  # never inventoried
        text = '\n'.join(self.lines('inventory.txt'))
        self.assertIn(
            'allow: downloads/presskit.zip', text
        )  # linked: suggest keeping it
        self.assertIn(
            'remove: downloads/attendees.csv', text
        )  # linked from nowhere: suggest removing
        self.assertIn('  wp-content/uploads/b.jpg', text)  # unreferenced, ordinary
        self.assertNotIn(
            '  wp-content/uploads/a.jpg', text
        )  # linked by its absolute address
        self.assertNotIn('  img/bg.png', text)  # linked from the stylesheet
        self.assertNotIn('private-dinner', text)  # a page, whatever its name

    def test_fix_list_decides(self):
        write(
            self.fixes,
            'why: public press kit\nallow: downloads/presskit.zip\n\n'
            'why: the dump was an old export, published on purpose\nallow: wp-content/uploads/db.sql.gz\n',
        )
        out = self.run_tool()
        self.assertEqual('3', out['INV_PENDING'])
        self.assertEqual('2', out['INV_ALLOWED'])
        self.assertEqual('1', out['INV_EXCLUDED'])
        self.assertTrue(
            os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz'))
        )
        self.assertIn(
            '  ALLOWED  downloads/presskit.zip   (fix list line 1)',
            self.lines('inventory.txt'),
        )

    def test_report_only_changes_nothing(self):
        out = self.run_tool('--report-only')
        self.assertEqual('2', out['INV_EXCLUDED'])
        self.assertTrue(
            os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz'))
        )
        self.assertIn('sensitive, would be left out: 2', self.lines('inventory.txt'))


if __name__ == '__main__':
    unittest.main()


class Links(unittest.TestCase):
    """--links-from: no symbolic link stays in the archive; a link to an ordinary
    file the archive has becomes a copy, every other one is left out."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = os.path.join(tmp.name, 'www', '2015')
        self.site = os.path.join(tmp.name, 'site')
        self.reports = os.path.join(tmp.name, 'reports')
        write(os.path.join(tmp.name, 'www', 'outside.txt'), 'outside')
        for rel, text in {
            'wp-config.php': 'DB_PASSWORD',
            'uploads/red.png': 'red',
            'uploads/secrets.key': 'k',
            'gallery/a.jpg': 'a',
        }.items():
            write(os.path.join(self.install, *rel.split('/')), text)
        links = {
            'uploads/notes.txt': '../wp-config.php',
            'uploads/pic.png': 'red.png',
            'uploads/photo.jpg': 'secrets.key',
            'uploads/escape.txt': '../../outside.txt',
            'uploads/album': '../gallery',
            'uploads/gone.png': 'missing.png',
        }
        try:
            for rel, target in links.items():
                os.symlink(target, os.path.join(self.install, *rel.split('/')))
        except (OSError, NotImplementedError) as e:
            self.skipTest(f'no symbolic links here ({e})')
        # What the file copy (rsync -a without *.php) leaves: the same tree, links kept.
        subprocess.run(['cp', '-a', self.install, self.site], check=True)
        os.remove(os.path.join(self.site, 'wp-config.php'))

    def test_only_copies_of_ordinary_files_remain(self):
        p = subprocess.run(
            [
                sys.executable,
                '-I',
                TOOL,
                '--site',
                self.site,
                '--reports',
                self.reports,
                '--links-from',
                self.install,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        counts = dict(line.split('=', 1) for line in p.stdout.split())
        self.assertEqual(
            (counts['INV_LINKS_COPIED'], counts['INV_LINKS_LEFT_OUT']), ('1', '5')
        )
        for d, dirs, names in os.walk(self.site):
            for n in dirs + names:
                self.assertFalse(os.path.islink(os.path.join(d, n)), os.path.join(d, n))
        up = os.path.join(self.site, 'uploads')
        with open(os.path.join(up, 'pic.png'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'red')
        for gone in ('notes.txt', 'photo.jpg', 'escape.txt', 'album', 'gone.png'):
            self.assertFalse(os.path.lexists(os.path.join(up, gone)), gone)
        with open(os.path.join(self.reports, 'links.txt'), encoding='utf-8') as fh:
            report = fh.read()
        self.assertIn(
            'uploads/notes.txt\tleft out: points at wp-config.php, which the archive leaves out',
            report,
        )
        self.assertIn(
            'uploads/photo.jpg\tleft out: points at uploads/secrets.key, which is',
            report,
        )
        self.assertIn(
            'uploads/escape.txt\tleft out: points outside the install', report
        )
        self.assertIn('uploads/pic.png\tcopy of uploads/red.png', report)
