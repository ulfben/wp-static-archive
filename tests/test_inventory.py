"""lib/inventory.py: which files an archive publishes and which need a decision."""
import os, subprocess, sys, tempfile, unittest

from tests.test_links import ROOT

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
            'img/bg.png': '', 'wp-content/uploads/a.jpg': '', 'wp-content/uploads/b.jpg': '',
            'downloads/presskit.zip': '', 'downloads/attendees.csv': '', 'old/site-backup.pdf': '',
            'wp-content/uploads/db.sql.gz': '', 'wp-content/uploads/Thumbs.db': '',
            'keynote/opening.key': '', '.archive/report.json': '{}',
            'wp-content/gallery/x/01.jpg_backup': '', 'sitemap.xml.gz': '',
        }
        for rel, text in files.items():
            write(os.path.join(self.site, *rel.split('/')), text)

    def run_tool(self, *args):
        p = subprocess.run([sys.executable, '-I', TOOL, '--site', self.site, '--reports', self.reports,
                            '--fixes', self.fixes, *args], capture_output=True, text=True, check=True)
        return dict(l.split('=', 1) for l in p.stdout.split())

    def lines(self, name):
        with open(os.path.join(self.reports, name), encoding='utf-8') as fh:
            return fh.read().splitlines()

    def test_classes(self):
        out = self.run_tool()
        self.assertEqual('2', out['INV_EXCLUDED'])           # the dump and Thumbs.db
        self.assertFalse(os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz')))
        self.assertEqual(['downloads/attendees.csv', 'downloads/presskit.zip', 'keynote/opening.key',
                          'old/site-backup.pdf'], sorted(self.lines('inventory-pending.txt')))
        self.assertEqual('4', out['INV_PENDING'])
        self.assertTrue(os.path.exists(os.path.join(self.site, '.archive/report.json')))   # never inventoried
        text = '\n'.join(self.lines('inventory.txt'))
        self.assertIn('allow: downloads/presskit.zip', text)  # linked: suggest keeping it
        self.assertIn('remove: downloads/attendees.csv', text)  # linked from nowhere: suggest removing
        self.assertIn('  wp-content/uploads/b.jpg', text)      # unreferenced, ordinary
        self.assertNotIn('  wp-content/uploads/a.jpg', text)   # linked by its absolute address
        self.assertNotIn('  img/bg.png', text)                 # linked from the stylesheet
        self.assertNotIn('private-dinner', text)               # a page, whatever its name

    def test_fix_list_decides(self):
        write(self.fixes, 'why: public press kit\nallow: downloads/presskit.zip\n\n'
                          'why: the dump was an old export, published on purpose\nallow: wp-content/uploads/db.sql.gz\n')
        out = self.run_tool()
        self.assertEqual('3', out['INV_PENDING'])
        self.assertEqual('2', out['INV_ALLOWED'])
        self.assertEqual('1', out['INV_EXCLUDED'])
        self.assertTrue(os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz')))
        self.assertIn('  ALLOWED  downloads/presskit.zip   (fix list line 1)', self.lines('inventory.txt'))

    def test_report_only_changes_nothing(self):
        out = self.run_tool('--report-only')
        self.assertEqual('2', out['INV_EXCLUDED'])
        self.assertTrue(os.path.exists(os.path.join(self.site, 'wp-content/uploads/db.sql.gz')))
        self.assertIn('sensitive, would be left out: 2', self.lines('inventory.txt'))


if __name__ == '__main__':
    unittest.main()
