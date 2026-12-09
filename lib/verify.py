"""Check every static archive against the WordPress install it was made from.

    wp-static-archive verify                 # every live site
    wp-static-archive verify 2015 gga09 ...  # named: built or live
    wp-static-archive verify 2015 --candidate [--dir DIR]
                                             # its candidate, before deploying

Read-only: needs no sudo and changes nothing. It finds the sites in the list
of sites (lib/sites.py) and, for each one, checks that:

  pages   every published post and page, and every category and tag with
          posts, has a saved page in the archive
  text    every line of each post's content (as WordPress renders it), its
          title and its approved comments appear in the saved page
  files   every file a post's content refers to on the same site exists in the
          archive (Flash video as .mp4, letter case and image extension as the
          build repaired them); files on the same host's other sites answer
  disk    every file the build was meant to copy from the install (everything
          but code, logs and WordPress itself) is in the archive with the same
          size: nothing left behind, nothing truncated

Text that exists only in the archive (restored trailer buttons, un-paged
galleries) is expected and not reported. Theme parts outside the post content
(menus, sidebars, widgets) are not compared; the build's link check covers
their links.

Reports go to ~/.local/state/wp-static-archive/verify/<host>_<path>.txt
(<host>_<path>.candidate.txt for a candidate), the same counts and the
problem lines as <host>_<path>.json for scripts and agents, and the summary
to stdout. Exit status 1 if anything was lost.
"""

import fnmatch
import html
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

HELPER = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'wp-helper.php')
REPORTS = os.path.join(
    os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state'),
    'wp-static-archive',
    'verify',
)
UA = 'wp-static-archive-verify'
# The same list wp-static-archive gives rsync (step 3c): what the build never copies.
EXCLUDES = [
    '/wp-admin/',
    '/wp-includes/',
    '/wp-content/plugins/',
    '/wp-content/themes/',
    '/wp-content/mu-plugins/',
    '/wp-content/languages/',
    '/wp-content/upgrade*/',
    '/wp-content/cache/',
    '/wp-content/backup*/',
    '/wp-content/ngg/',
    '/wp-content/uploads/redux/',
    '/readme.html',
    '/license.txt',
    '/wp-config-sample.php',
    '*.php',
    '*.phtml',
    '*.phar',
    '.*',
    '*.sql',
    '*.sql.*',
    '*.log',
    '*.bak',
]
PAGE_EXT = {'', 'html', 'htm', 'php', 'asp', 'aspx', 'shtml'}
TEXT_EXT = {'html', 'htm', 'css', 'js', 'xml', 'txt', 'json', 'svg'}
IMG_EXT = ['jpg', 'jpeg', 'png', 'gif', 'JPG', 'JPEG', 'PNG', 'GIF']


# ------------------------------------------------------------------ discovery

# ------------------------------------------------------------------ text

BLOCK = set(
    'p div br li ul ol td th tr table thead tbody h1 h2 h3 h4 h5 h6 blockquote pre '
    'dt dd dl section article header footer nav aside figure figcaption hr form '
    'option select label caption center'.split()
)
SKIP = {
    'script',
    'style',
    'noscript',
    'template',
    'textarea',
    'object',
    'video',
    'audio',
    'iframe',
    'title',
}


class TextOf(HTMLParser):
    """Visible text, one line per block element."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip, self.title = [], 0, []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == 'title':
            self.in_title = True
        if tag in SKIP:
            self.skip += 1
        elif tag in BLOCK:
            self.parts.append('\n')

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if not self.skip:
            self.parts.append(data)


QUOTES = str.maketrans(
    {
        '‘': "'",
        '’': "'",
        '‚': "'",
        '′': "'",
        '“': '"',
        '”': '"',
        '„': '"',
        '″': '"',
        '–': '-',
        '—': '-',
        '−': '-',
        ' ': ' ',
        '­': None,
        '​': None,
    }
)


def norm(s):
    s = unicodedata.normalize('NFKC', html.unescape(s)).translate(QUOTES).lower()
    return re.sub(r'\s+', ' ', s).strip()


SHORTCODE = re.compile(r'\[/?[a-z][\w-]*(?:\s[^\]]*)?\]')


def text_lines(markup):
    p = TextOf()
    p.feed(markup)
    p.close()
    lines = [norm(l) for l in ''.join(p.parts).split('\n')]
    return [l for l in lines if len(l) >= 8 and len(l.split()) >= 2], norm(
        ''.join(p.title)
    )


SNAPSHOT_LINK = re.compile(r'\s?<a class="archive-snapshot"[^>]*>.*?</a>', re.S)


def page_text(markup):
    """All visible text of a saved page as one line, and its <title>. The
    "(archived)" links lib/links.py adds after outbound links are left out."""
    markup = SNAPSHOT_LINK.sub('', markup)
    p = TextOf()
    p.feed(markup)
    p.close()
    every = [norm(l) for l in ''.join(p.parts).split('\n')]
    return ' '.join(l for l in every if l), norm(''.join(p.title))


# ------------------------------------------------------------------ files


def find_file(root, rel):
    """The file a reference names, as the build may have repaired it: Flash video
    as .mp4, loose letter case, another image extension. (path, how) or (None, None)."""
    rel = rel.lstrip('/')
    if not rel or '..' in rel.split('/'):
        return None, None
    cands = [(rel, '')]
    base, ext = os.path.splitext(rel)
    if ext.lower() in ('.flv', '.f4v'):
        cands.append((base + '.mp4', 'Flash video as .mp4'))
    for c, how in cands:
        if os.path.isfile(os.path.join(root, c)):
            return os.path.join(root, c), how
    for c, how in cands:
        p = ci_path(root, c)
        if p:
            return p, how or 'letter case'
    if ext.lstrip('.') in IMG_EXT:
        for e in IMG_EXT:
            p = ci_path(root, base + '.' + e)
            if p:
                return p, 'image extension'
    return None, None


def ci_path(root, rel):
    """rel under root with any letter case, trying every folder that matches
    (an old site can have both Media/ and media/)."""
    parts = [p for p in rel.split('/') if p]

    def walk(cur, i):
        if i == len(parts):
            return cur if os.path.isfile(cur) else None
        try:
            names = os.listdir(cur)
        except OSError:
            return None
        exact = [parts[i]] if parts[i] in names else []
        for n in exact + [
            n for n in names if n.lower() == parts[i].lower() and n != parts[i]
        ]:
            hit = walk(os.path.join(cur, n), i + 1)
            if hit:
                return hit
        return None

    return walk(root, 0)


REF_ATTR = re.compile(
    r"""\b(?:src|href|poster|data|value|lowsrc)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I
)
SRCSET = re.compile(r"""\bsrcset\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
ABS_URL = re.compile(r"""(?:https?:)?//[^\s"'<>()\\]+""", re.I)


def refs(markup):
    """Every URL in the content: attributes, srcset, and absolute URLs anywhere
    (Flash players carry the video in a script or a query string)."""
    out = set()
    for m in REF_ATTR.finditer(markup):
        out.add(html.unescape(m.group(1) if m.group(1) is not None else m.group(2)))
    for m in SRCSET.finditer(markup):
        for part in html.unescape(m.group(1) or m.group(2) or '').split(','):
            if part.strip():
                out.add(part.strip().split()[0])
    # Attributes preserve the complete URL (including spaces). Scanning them
    # again would also report the substring ending at the first space. Scan
    # non-URL attribute values separately for embeds such as flashvars.
    embedded = [r for r in out if not re.match(r'^\s*(?:https?:)?//', r, re.I)]
    text = SRCSET.sub(' ', REF_ATTR.sub(' ', markup)) + '\n' + '\n'.join(embedded)
    for _ in range(3):  # player.php?file=https%3A%2F%2F...
        for m in ABS_URL.finditer(text):
            out.add(html.unescape(m.group(0)).rstrip('.,;'))
        # Decode URLs that have not yet been extracted. Decoding an already
        # extracted URL would turn %20 into a delimiter on the next pass.
        unmatched = ABS_URL.sub(' ', text)
        new = urllib.parse.unquote(unmatched)
        if new == unmatched:
            break
        text = new
    for r in list(out):  # a video inside a player's query string
        q = urllib.parse.urlsplit(r).query
        for _, v in urllib.parse.parse_qsl(q):
            if re.match(r'(?:https?:)?//', v):
                out.add(v)
    return {r.strip() for r in out if r.strip()}


# Match the bare references repaired by lib/fixup.py. Explicit relative paths
# (./example.org, uploads/example.org) are still checked as local files.
BARE_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}', re.I)
BARE_DOMAIN = re.compile(
    r'(?:[a-z0-9-]+\.)+(?:se|com|org|net|nu|eu|uk|de|fi|no|dk|is|io|tv|me|info|biz|edu|gov|int|jp|fr|nl|ca|us|au)'
    r'(?=[/?#]|$)',
    re.I,
)


# ------------------------------------------------------------------ one archive


class Site:
    def __init__(self, host, path, wp, root, others):
        self.host, self.path, self.wp, self.root, self.others = (
            host,
            path,
            wp,
            root,
            others,
        )
        self.ours = {common.host_key(h) for h, *_ in others}
        self.name = host + path.rstrip('/')
        self.url = f'https://{host}{path}'
        self.lines, self.problems, self.counts = [], 0, {}
        self.problem_lines = []
        fl = os.path.join(root, '.archive', 'fix-list.txt')
        self.fixlist = (
            open(fl, encoding='utf-8', errors='replace').read()
            if os.path.isfile(fl)
            else ''
        )
        self.fixnorm = norm(re.sub(r'<[^>]+>', ' ', self.fixlist))
        # the text of each "find:", to recognise lines a fix-list rule changed
        self.finds = [
            f
            for f in (
                norm(re.sub(r'<[^>]+>', ' ', m))
                for m in re.findall(r'^find:\s*(.+?)\s*$', self.fixlist, re.M)
            )
            if len(f) >= 5
        ]
        self.removes = re.findall(r'^remove:\s*(.+?)\s*$', self.fixlist, re.M)
        # Built with PROTECTED_CONTENT=skip: password-protected pages hold a note,
        # not their content. Archives from before the setting kept the content.
        rj = os.path.join(root, '.archive', 'report.json')
        try:
            report = json.load(open(rj, encoding='utf-8'))
        except (OSError, ValueError):
            report = {}
        self.protected_skipped = report.get('protected_content') == 'skip'
        # Files the build's inventory left for a person to decide on.
        self.unreviewed = (report.get('deploy') or {}).get('review') or []
        ie = os.path.join(root, '.archive', 'inventory-excluded.txt')
        self.excluded = (
            set(open(ie, encoding='utf-8').read().split('\n')) - {''}
            if os.path.isfile(ie)
            else set()
        )
        self.pagecache = {}

    def count(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n

    def say(self, line, problem=False):
        self.lines.append(line)
        if problem:
            self.problems += 1
            self.problem_lines.append(line)

    def as_json(self):
        """The report for scripts and agents: the counts under stable names
        (spaces become underscores) and every problem line. No timestamp, so
        verifying an unchanged archive twice writes the same file."""
        return {
            'tool': 'wp-static-archive-verify',
            'archive': self.name,
            'url': self.url,
            'root': str(self.root),
            'install': str(self.wp),
            'ok': not self.problems,
            'problems': self.problems,
            'counts': {k.replace(' ', '_'): v for k, v in sorted(self.counts.items())},
            'problem_lines': self.problem_lines,
        }

    # -- where a WordPress URL lives in the archive
    def rel_of(self, url):
        """(path inside this site, query) for a URL on this site, else None."""
        s = urllib.parse.urlsplit(url)
        if common.host_key(s.netloc) != common.host_key(self.host):
            return None
        if not (s.path + '/').startswith(self.path) and s.path != self.path.rstrip('/'):
            return None
        return s.path[len(self.path) :] if s.path.startswith(self.path) else '', s.query

    def page_file(self, url):
        r = self.rel_of(url)
        if r is None:
            return None
        rel, query = r
        for raw in dict.fromkeys([urllib.parse.unquote(rel), rel]):
            folder = os.path.join(self.root, raw)
            if query:
                c = os.path.join(folder, 'index.html@' + query + '.html')
            else:
                c = os.path.join(folder, 'index.html')
            if os.path.isfile(c):
                return c
            if (
                not query
                and raw.strip('/')
                and os.path.isfile(folder.rstrip('/') + '.html')
            ):
                return folder.rstrip('/') + '.html'
        return None

    def page(self, f):
        """Text of a saved page plus its continuation pages (a post split with
        <!--nextpage-->: the-awards/2/, or index.html@page_id=5&page=2.html)."""
        if f not in self.pagecache:
            text, title = page_text(open(f, encoding='utf-8', errors='replace').read())
            folder, name = os.path.split(f)
            for n in range(2, 50):
                if name == 'index.html':
                    nxt = os.path.join(folder, str(n), 'index.html')
                elif name.startswith('index.html@'):
                    nxt = os.path.join(
                        folder, name[: -len('.html')] + f'&page={n}.html'
                    )
                else:
                    break
                if not os.path.isfile(nxt):
                    break
                text += (
                    ' '
                    + page_text(open(nxt, encoding='utf-8', errors='replace').read())[0]
                )
            self.pagecache[f] = text, title
        return self.pagecache[f]

    # -- the checks
    def run(self):
        items = []
        for extra in ([], ['--skip-themes']):  # some old themes crash under wp-cli
            out = subprocess.run(
                ['wp', 'eval-file', HELPER, 'verify-dump'] + extra,
                cwd=self.wp,
                capture_output=True,
                text=True,
            )
            for l in out.stdout.splitlines():
                try:
                    items.append(json.loads(l))
                except ValueError:
                    pass
            if any(i.get('kind') == 'site' for i in items):
                if extra:
                    self.say(
                        '  rendered without the theme (it fails under wp-cli); theme shortcodes '
                        'show up as unrendered'
                    )
                break
            items = []
        if not any(i.get('kind') == 'site' for i in items):
            self.say(f'!! wp-cli gave nothing usable: {out.stderr.strip()[:300]}', True)
            return self
        for r in self.unreviewed:
            self.say(f'UNREVIEWED FILE  {r}', True)
            self.count('files awaiting review')
        posts = [i for i in items if i['kind'] == 'post']
        terms = [i for i in items if i['kind'] == 'term']
        self.check_posts(posts)
        self.check_terms(terms)
        self.check_disk()
        return self

    def check_posts(self, posts):
        self.say('## Posts and pages')
        cross = {}
        for p in posts:
            self.count('pages')
            f = self.page_file(p['url'])
            label = f'{p["type"]} {p["id"]} {p["url"]}'
            if not f:
                self.say(f'MISSING PAGE  {label}', True)
                self.count('pages missing')
                continue
            text, title = self.page(f)
            want_title = norm(re.sub(r'<[^>]+>', '', p['title']))
            if want_title and want_title not in text and want_title not in title:
                if self.rel_of(p['url']) == ('', ''):
                    self.say(
                        f'  front page title not shown by the theme  {label}: {want_title!r}'
                    )
                else:
                    self.say(f'TITLE MISSING  {label}: {want_title!r}', True)
                    self.count('titles missing')
            if p.get('protected') and self.protected_skipped:
                self.say(
                    f'  password-protected, left out (PROTECTED_CONTENT=skip)  {label}'
                )
                self.count('pages protected and left out')
                continue
            lines, _ = text_lines(p['content'])
            pings, said = set(), set()
            for c in p['comments']:
                cl = text_lines(c['text'])[0]
                lines += cl
                if c['type'] != 'comment':
                    pings.update(cl)
                else:
                    said.update(cl)
            # Some themes never print comments (an old single.php without
            # comments_template()): if none of them is on the page, the live
            # site didn't show them either. Only some missing is a loss.
            if said and not any(l in text for l in said):
                self.say(
                    f'  {len(p["comments"])} comments not shown by the theme  {label}'
                )
                self.count('comments not shown by the theme', len(p['comments']))
                lines = [l for l in lines if l not in said]
            for line in dict.fromkeys(lines):
                self.count('text lines')
                if line in text:
                    continue
                # A page builder's layout code that wp-cli left unrendered
                # (WPBakery's [vc_row ...]): the live page rendered it, so check
                # only the text between the tags.
                if SHORTCODE.search(line):
                    self.count('text unrendered shortcodes')
                    gone = [
                        s
                        for s in map(norm, SHORTCODE.split(line))
                        if len(s) >= 8 and s not in text
                    ]
                    if not gone:
                        continue
                    line = ' … '.join(gone)
                if line in pings:
                    self.say(
                        f'  pingback not shown by the theme  {label}: {line[:120]!r}'
                    )
                    self.count('text pingbacks not shown')
                elif line in self.fixnorm or any(f in line for f in self.finds):
                    self.say(f'  text changed by the fix list  {label}: {line[:120]!r}')
                    self.count('text by fix list')
                elif re.search(
                    r'flash player|adobe flash|macromedia|javascript (is )?(disabled|enabled)',
                    line,
                ):
                    self.say(f'  Flash notice dropped  {label}: {line[:120]!r}')
                    self.count('text Flash notices')
                elif (
                    line == 'view larger map'
                    and 'class="archive-map"'
                    in open(f, encoding='utf-8', errors='replace').read()
                ):
                    # An old Google Maps frame's caption link: the modernizer's
                    # OpenStreetMap figure has a link of its own in its place.
                    self.say(
                        f'  map link replaced by the OpenStreetMap figure  {label}'
                    )
                    self.count('text map links replaced')
                else:
                    self.say(f'TEXT MISSING  {label}: {line[:160]!r}', True)
                    self.count('text missing')
            for r in sorted(refs(p['content'])):
                self.check_ref(r, p['url'], label, cross)
        self.check_cross(cross)

    def check_ref(self, ref, base, label, cross):
        if ref.lower().startswith(
            ('mailto:', 'javascript:', 'data:', 'tel:', '#')
        ) or BARE_EMAIL.fullmatch(ref):
            return
        url = urllib.parse.urljoin(base, ref)
        s = urllib.parse.urlsplit(url)
        if s.scheme not in ('http', 'https'):
            return
        ext = os.path.splitext(urllib.parse.unquote(s.path))[1].lstrip('.').lower()
        if ext in PAGE_EXT:
            return  # pages: the build's link check covers them
        r = self.rel_of(url)
        if r is None:
            if BARE_DOMAIN.match(ref):
                return
            host = common.host_key(s.netloc)
            if host in self.ours:
                cross.setdefault(
                    urllib.parse.urlunsplit(('https', s.netloc, s.path, s.query, '')),
                    label,
                )
            return
        rel = urllib.parse.unquote(r[0])
        # A domain-like name can also be a local file. Keep verifying it if
        # either tree contains it, so a dropped file still reports FILE LOST.
        if BARE_DOMAIN.match(ref) and not any(
            find_file(root, rel)[0] for root in (self.root, self.wp)
        ):
            return
        if ext == 'swf' and rel.startswith('wp-content/plugins/'):
            self.count(
                'Flash players replaced'
            )  # a plugin's player; the archive uses <video>
            return
        self.count('files referenced')
        path, how = find_file(self.root, rel)
        if path:
            if how:
                self.count('files found repaired')
            return
        if r[1] and find_file(self.root, rel + '@' + r[1])[0]:
            return
        if find_file(self.wp, rel)[0]:
            self.say(
                f'FILE LOST  {rel}  (in the install, not in the archive; {label})', True
            )
            self.count('files lost')
        else:
            self.say(f'  file missing on the live site too  {rel}  ({label})')
            self.count('files broken before')

    def check_cross(self, cross):
        for url, label in sorted(cross.items()):
            self.count('cross-site files')
            code = head(url)
            if code in (200, 401):
                continue
            if code == 404 and not self.in_other_install(url):
                self.say(
                    f'  cross-site file missing on the live site too  {url}  ({label})'
                )
                self.count('files broken before')
                continue
            self.say(f'CROSS-SITE FILE {code}  {url}  ({label})', True)
            self.count('cross-site broken')

    def in_other_install(self, url):
        """Whether the archived site a URL points into has the file in its install
        (so the archive lost it) rather than never having had it."""
        s = urllib.parse.urlsplit(url)
        host = common.host_key(s.netloc)
        for h, path, wp, _ in self.others:
            if common.host_key(h) == host and s.path.startswith(path):
                return bool(find_file(wp, urllib.parse.unquote(s.path[len(path) :]))[0])
        return True  # not an archived site: cannot tell, so report it

    def check_terms(self, terms):
        self.say('## Categories and tags')
        for t in terms:
            self.count('terms')
            if not self.page_file(t['url']):
                self.say(
                    f'MISSING TERM PAGE  {t["taxonomy"]} {t["name"]!r} ({t["count"]} posts) {t["url"]}',
                    True,
                )
                self.count('terms missing')

    def check_disk(self):
        self.say('## Files on disk (install -> archive)')
        ex = os.path.join(REPORTS, '.exclude')
        with open(ex, 'w') as fh:
            fh.write('\n'.join(EXCLUDES) + '\n')
        out = subprocess.run(
            [
                'rsync',
                '-rn',
                '--size-only',
                '--exclude-from',
                ex,
                '--out-format',
                '%n',
                self.wp + '/',
                self.root + '/',
            ],
            capture_output=True,
            text=True,
            errors='surrogateescape',
        )
        for err in out.stderr.splitlines():
            self.say(f'  rsync: {err}')
        for rel in out.stdout.splitlines():
            if not rel or rel.endswith('/'):
                continue
            self.count('disk files differing')
            ext = os.path.splitext(rel)[1].lstrip('.').lower()
            here = os.path.join(self.root, rel)
            if ext in ('flv', 'f4v') and os.path.isfile(
                os.path.splitext(here)[0] + '.mp4'
            ):
                self.count('disk Flash converted')
            elif any(
                fnmatch.fnmatch(rel, g.strip('/'))
                or rel.startswith(g.strip('/').rstrip('*') + '/')
                or fnmatch.fnmatch(rel, g.strip('/') + '/*')
                for g in self.removes
            ):
                self.say(f'  left out by the fix list  {rel}')
                self.count('disk removed by fix list')
            elif rel in self.excluded:
                self.say(f'  left out as a dump, key or credentials  {rel}')
                self.count('disk left out by the inventory')
            elif os.path.isfile(here):
                if ext in TEXT_EXT:
                    self.count('disk text rewritten')
                else:
                    self.say(
                        f'DIFFERENT SIZE  {rel}  ({os.path.getsize(os.path.join(self.wp, rel))} '
                        f'in the install, {os.path.getsize(here)} in the archive)',
                        True,
                    )
                    self.count('disk changed')
            elif ci_path(self.root, rel):
                self.count('disk letter case')
            else:
                self.say(f'LEFT BEHIND  {rel}', True)
                self.count('disk left behind')


_heads = {}


def head(url):
    if url not in _heads:
        s = urllib.parse.urlsplit(url)
        safe = urllib.parse.urlunsplit(
            (
                s.scheme,
                s.netloc,
                urllib.parse.quote(s.path, safe="/%:@!$&'()*+,;="),
                urllib.parse.quote(s.query, safe='=&%/:+,;@'),
                '',
            )
        )
        req = urllib.request.Request(safe, method='HEAD', headers={'User-Agent': UA})
        try:
            _heads[url] = urllib.request.urlopen(req, timeout=30).status
        except urllib.error.HTTPError as e:
            _heads[url] = e.code
        except Exception as e:
            _heads[url] = type(e).__name__
    return _heads[url]


# ------------------------------------------------------------------ main

COLS = [
    ('pages', 'pages'),
    ('pages missing', 'pg miss'),
    ('text lines', 'lines'),
    ('text missing', 'txt miss'),
    ('files referenced', 'files'),
    ('files lost', 'lost'),
    ('files broken before', 'broken before'),
    ('cross-site broken', 'x-site'),
    ('terms missing', 'term miss'),
    ('disk left behind', 'left behind'),
    ('disk changed', 'size diff'),
]


def main(chosen, live, tag=''):
    """Check the chosen sites (lib/sites.py Site, whose archive is the folder
    to check); `live` are all live sites, for links from one archive to another
    on the same host. tag goes into the report names (.candidate), so a
    candidate's reports never replace the archive's."""
    found = [(s.host, s.path, s.install, s.archive) for s in live]
    os.makedirs(REPORTS, exist_ok=True)
    sites = []
    for c in chosen:
        name, host, path, wp, root = c.name, c.host, c.path, c.install, c.archive
        if not os.path.isdir(wp) or not os.path.isdir(root):
            print(
                f'{name}: skipped, {wp if not os.path.isdir(wp) else root} is gone',
                file=sys.stderr,
            )
            continue
        print(f'checking {name} ...', file=sys.stderr, flush=True)
        s = Site(host, path, wp, root, found).run()
        rep = os.path.join(REPORTS, name.replace('/', '_') + tag + '.txt')
        with open(rep, 'w', encoding='utf-8', errors='surrogateescape') as fh:
            fh.write(f'# {name}: archive {root} vs install {wp}\n')
            fh.write(
                '# '
                + ', '.join(f'{k}: {v}' for k, v in sorted(s.counts.items()))
                + '\n\n'
            )
            fh.write('\n'.join(s.lines) + '\n')
        with open(
            rep[:-4] + '.json', 'w', encoding='utf-8', errors='surrogateescape'
        ) as fh:
            json.dump(s.as_json(), fh, indent=2, ensure_ascii=False)
            fh.write('\n')
        sites.append(s)
    if not sites:
        sys.exit('no archives matched')
    w = max(len(s.name) for s in sites)
    print(f'{"archive":<{w}}  ' + '  '.join(h for _, h in COLS) + '  problems')
    for s in sites:
        print(
            f'{s.name:<{w}}  '
            + '  '.join(f'{s.counts.get(k, 0):>{len(h)}}' for k, h in COLS)
            + f'  {s.problems:>8}'
        )
    print(f'\nDetails: {REPORTS}/<host>_<path>.txt (lines in CAPITALS are problems).')
    return 1 if any(s.problems for s in sites) else 0
