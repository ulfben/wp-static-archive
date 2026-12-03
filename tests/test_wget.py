"""The addresses wget must not follow (--reject-regex in wp-static-archive).

wget matches the pattern as a POSIX extended regex against the whole URL. The
pattern is read from the script, so the test follows any change to it.
"""
import os, re, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def slurp(f):
    with open(f, encoding='utf-8') as fh:
        return fh.read()


SCRIPT = slurp(os.path.join(ROOT, 'wp-static-archive'))
PATTERN = re.search(r'--reject-regex "(.*)"', SCRIPT).group(1).replace('\\$', '$')
QUERIES = dict(plain=re.search(r"if \[\[ -z \$PERMA \]\]; then\s+REJECT_QUERY='([^']*)'", SCRIPT).group(1),
               pretty=re.search(r"else\s+REJECT_QUERY='([^']*)'", SCRIPT).group(1))


def rejected(url, permalinks='pretty'):
    return re.search(PATTERN.replace('$REJECT_QUERY', QUERIES[permalinks]), url) is not None


class Mirror(unittest.TestCase):
    def test_mirror_takes_no_cookies(self):
        # A theme's style switcher set a cookie on ?color=..., so pages crawled
        # after it were saved in that style, others in the default (2026-12-03).
        mirror = re.search(r'wget --mirror\b.*?-i urls\.txt', SCRIPT, re.S).group(0)
        self.assertIn('--no-cookies', mirror)


class Reject(unittest.TestCase):
    def test_email_without_mailto_is_not_a_folder(self):
        # A bare e-mail address in an href resolved to /2008/info@example.org/,
        # and each copy linked one level deeper: an endless crawl (2026-12-03).
        for u in ('https://example.org/2008/info@example.org/',
                  'https://example.org/2008/info@example.org/info@example.org/',
                  'https://example.org/2008/news/jury@example.org/?p=3'):
            self.assertTrue(rejected(u, 'plain'), u)

    def test_at_sign_in_a_file_name_is_kept(self):
        for u in ('https://example.org/2015/wp-content/uploads/logo@2x.png',
                  'https://example.org/2015/wp-content/themes/x/img/icon@2x.svg?ver=2'):
            self.assertFalse(rejected(u), u)

    def test_wordpress_machinery(self):
        for u in ('https://example.org/2015/wp-json/wp/v2/posts', 'https://example.org/2015/xmlrpc.php',
                  'https://example.org/2015/feed/', 'https://example.org/2015/news/feed',
                  'https://example.org/2015/wp-login.php?action=lostpassword', 'https://example.org/2015/wp-admin/',
                  'https://example.org/2015/news/trackback/', 'https://example.org/2015/news/embed/',
                  'https://example.org/2015/%7B%7Burl%7D%7D', 'https://example.org/2015/{{url}}'):
            self.assertTrue(rejected(u), u)

    def test_short_links_only_with_pretty_permalinks(self):
        # With plain permalinks ?p= and ?page_id= are the real page addresses.
        for q in ('?p=12', '?page_id=5', '?attachment_id=40'):
            self.assertTrue(rejected('https://example.org/2015/' + q, 'pretty'), q)
            self.assertFalse(rejected('https://example.org/2015/' + q, 'plain'), q)
        for permalinks in QUERIES:
            self.assertTrue(rejected('https://example.org/2015/news/?replytocom=7', permalinks))

    def test_pages_are_kept(self):
        for u in ('https://example.org/2015/', 'https://example.org/2015/news/winners/',
                  'https://example.org/2015/2015/05/feedback-session/', 'https://example.org/2015/embedded-systems/',
                  'https://example.org/2015/wp-content/uploads/2015/05/talk.pdf'):
            self.assertFalse(rejected(u), u)


if __name__ == '__main__':
    unittest.main()
