"""The addresses wget must not follow (--reject-regex in wp-static-archive).

wget matches the pattern as a POSIX extended regex against the whole URL;
RealWget checks that with wget itself, where installed. The pattern is read
from the script, so the test follows any change to it.
"""

import http.server
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def slurp(f):
    with open(f, encoding='utf-8') as fh:
        return fh.read()


SCRIPT = slurp(os.path.join(ROOT, 'lib', 'build.sh'))
PATTERN = re.search(r'--reject-regex "(.*)"', SCRIPT).group(1).replace('\\$', '$')
QUERIES = dict(
    plain=re.search(
        r"if \[\[ -z \$PERMA \]\]; then\s+REJECT_QUERY='([^']*)'", SCRIPT
    ).group(1),
    pretty=re.search(r"else\s+REJECT_QUERY='([^']*)'", SCRIPT).group(1),
)


def rejected(url, permalinks='pretty'):
    return (
        re.search(PATTERN.replace('$REJECT_QUERY', QUERIES[permalinks]), url)
        is not None
    )


class Mirror(unittest.TestCase):
    def test_mirror_takes_no_cookies(self):
        # A theme's style switcher set a cookie on ?color=..., so pages crawled
        # after it were saved in that style, others in the default (2026-12-03).
        mirror = re.search(
            r'wget --mirror\b.*?-i "\$WORK/urls\.txt"', SCRIPT, re.S
        ).group(0)
        self.assertIn('--no-cookies', mirror)


class Reject(unittest.TestCase):
    def test_email_without_mailto_is_not_a_folder(self):
        # A bare e-mail address in an href resolved to /2008/info@example.org/,
        # and each copy linked one level deeper: an endless crawl (2026-12-03).
        for u in (
            'https://example.org/2008/info@example.org/',
            'https://example.org/2008/info@example.org/info@example.org/',
            'https://example.org/2008/news/jury@example.org/?p=3',
        ):
            self.assertTrue(rejected(u, 'plain'), u)

    def test_email_without_slash(self):
        # WordPress redirects name@example.org to name@example.org/, and wget
        # does not check redirect targets: ~20 junk pages in one archive.
        for u in (
            'https://example.org/2008/hakan@example.se',
            'https://example.org/2008/GGA@EXAMPLE.SE',
            'https://example.org/2008/wp-content/gallery/x/photo.jpg/info@mail.example.org',
        ):
            self.assertTrue(rejected(u), u)

    def test_at_sign_in_a_file_name_is_kept(self):
        for u in (
            'https://example.org/2015/wp-content/uploads/logo@2x.png',
            'https://example.org/2015/wp-content/uploads/logo@3x.jpg',
            'https://example.org/2015/wp-content/themes/x/img/icon@2x.svg?ver=2',
        ):
            self.assertFalse(rejected(u), u)

    def test_web_address_without_scheme_is_not_a_page(self):
        # href="www.example.se/film" resolved under the page, and WordPress
        # redirected it to an unrelated page, saved under that path.
        for u in (
            'https://example.org/2011/jury/someone/www.example.se/film',
            'https://example.org/2011/www.example.com',
            'https://example.org/2011/www.example.com/',
        ):
            self.assertTrue(rejected(u), u)
        for u in (
            'https://www.example.org/2011/',
            'http://www.example.org/2011/jury/',
            'https://example.org/2011/www-archive/',
            'https://example.org/2011/wp-content/www.png',
        ):
            self.assertFalse(rejected(u), u)

    def test_style_switch_links(self):
        # ?color=light-green is the same page in another style
        for permalinks in QUERIES:
            self.assertTrue(
                rejected('https://example.org/2011/info/?color=light-green', permalinks)
            )
            self.assertTrue(
                rejected('https://example.org/2011/?page_id=4&color=dark', permalinks)
            )
        self.assertFalse(rejected('https://example.org/2011/colors-of-play/'))

    def test_wordpress_machinery(self):
        for u in (
            'https://example.org/2015/wp-json/wp/v2/posts',
            'https://example.org/2015/xmlrpc.php',
            'https://example.org/2015/feed/',
            'https://example.org/2015/news/feed',
            'https://example.org/2015/wp-login.php?action=lostpassword',
            'https://example.org/2015/wp-admin/',
            'https://example.org/2015/news/trackback/',
            'https://example.org/2015/news/embed/',
            'https://example.org/2015/%7B%7Burl%7D%7D',
            'https://example.org/2015/{{url}}',
        ):
            self.assertTrue(rejected(u), u)

    def test_rest_api_without_pretty_permalinks(self):
        # With plain permalinks the oEmbed <link> in every page's head points at
        # ?rest_route=/oembed/..., not /wp-json/: 56 API responses in one archive.
        for permalinks in QUERIES:
            for u in (
                'https://example.org/2008/index.php?rest_route=%2Foembed%2F1.0%2Fembed'
                '&url=https%3A%2F%2Fexample.org%2F2008%2F%3Fp%3D12',
                'https://example.org/2008/?rest_route=/oembed/1.0/embed&url=x&format=xml',
                'https://example.org/2008/?p=3&rest_route=/wp/v2/posts',
            ):
                self.assertTrue(rejected(u, permalinks), u)
        self.assertFalse(
            rejected('https://example.org/2008/rest_route=notes/', 'plain')
        )

    def test_short_links_only_with_pretty_permalinks(self):
        # With plain permalinks ?p= and ?page_id= are the real page addresses.
        for q in ('?p=12', '?page_id=5', '?attachment_id=40'):
            self.assertTrue(rejected('https://example.org/2015/' + q, 'pretty'), q)
            self.assertFalse(rejected('https://example.org/2015/' + q, 'plain'), q)
        for permalinks in QUERIES:
            self.assertTrue(
                rejected('https://example.org/2015/news/?replytocom=7', permalinks)
            )

    def test_pages_are_kept(self):
        for u in (
            'https://example.org/2015/',
            'https://example.org/2015/news/winners/',
            'https://example.org/2015/2015/05/feedback-session/',
            'https://example.org/2015/embedded-systems/',
            'https://example.org/2015/wp-content/uploads/2015/05/talk.pdf',
        ):
            self.assertFalse(rejected(u), u)


@unittest.skipUnless(shutil.which('wget'), 'no wget')
class RealWget(unittest.TestCase):
    """The pattern as wget itself applies it (POSIX), with WordPress-like redirects."""

    def test_crawl(self):
        requested = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.path)
                pages = {
                    '/s/': '<a href="hakan@example.se">mail</a> <a href="www.example.se/film">film</a> '
                    '<a href="?color=light-green">light</a> <img src="logo@2x.png"> <a href="next/">next</a>',
                    '/s/next/': '<p>next</p>',
                }
                if self.path in pages:
                    body = pages[self.path].encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html')
                elif self.path == '/s/logo@2x.png':
                    body = b'png'
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                elif self.path.endswith(
                    '/'
                ):  # WordPress answers any path with some page
                    body = b'<p>a page</p>'
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html')
                else:  # ... after adding the trailing slash
                    body = b''
                    self.send_response(301)
                    self.send_header('Location', self.path + '/')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tmp = tempfile.mkdtemp(prefix='wsa-wget-')
        try:
            subprocess.run(
                [
                    'wget',
                    '--mirror',
                    '--no-parent',
                    '-nH',
                    '--no-cookies',
                    '--no-verbose',
                    '--page-requisites',
                    '-e',
                    'robots=off',
                    '--reject-regex',
                    PATTERN.replace('$REJECT_QUERY', QUERIES['pretty']),
                    f'http://127.0.0.1:{server.server_port}/s/',
                ],
                cwd=tmp,
                capture_output=True,
                timeout=60,
            )
            self.assertIn('/s/next/', requested)
            self.assertIn('/s/logo@2x.png', requested)
            self.assertFalse(
                [
                    p
                    for p in requested
                    if '@example' in p or 'www.' in p or 'color=' in p
                ],
                requested,
            )
        finally:
            server.shutdown()
            server.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
