"""lib/ownsite.py: fetch a page of the site being archived, with the run's
token (lib/build.sh, step 2) if there is one, and never send that token to
another host: a redirect that leaves the host drops it.

While a static path is rebuilt, WordPress answers only requests with the token
(it opens the old install, so it must not leak). wget can't be told this;
the Python steps use open_url().
"""

import os
import urllib.parse
import urllib.request

HEADER = 'X-WP-Static-Archive'


class _TokenStaysHome(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _host(newurl) != _host(req.full_url):
            for k in [k for k in new.headers if k.lower() == HEADER.lower()]:
                del new.headers[k]
            for k in [k for k in new.unredirected_hdrs if k.lower() == HEADER.lower()]:
                del new.unredirected_hdrs[k]
        return new


def _host(url):
    return urllib.parse.urlsplit(url).netloc.lower()


def open_url(url, timeout=60, token=None, user_agent=None):
    """urlopen() for the site's own pages: the token (default: ARCHIVE_TOKEN)
    goes only to the host it was first sent to."""
    token = os.environ.get('ARCHIVE_TOKEN') if token is None else token
    headers = {
        'User-Agent': user_agent or os.environ.get('USER_AGENT', 'wp-static-archive')
    }
    if token:
        headers[HEADER] = token
    opener = urllib.request.build_opener(_TokenStaysHome)
    return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
