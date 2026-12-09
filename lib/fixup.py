#!/usr/bin/env python3
"""lib/fixup.py: repair and check every link in a static WordPress archive.

Called by wp-static-archive after the mirror. It can also run on its own, e.g. to
test a fix list against an existing build:

  lib/fixup.py --site DIR --sub /2011 --url https://host/2011/ --wp INSTALL \
                   [--idmap FILE] [--fixes FILE] --reports DIR

1. Site fixes: applies the per-site fix list (find/replace rules a person wrote,
   with the reason), so one-off content mistakes are corrected on every rebuild.
2. General fixes, for every href/src in HTML and url() in CSS:
   - e-mail addresses without mailto:            -> mailto:
   - other sites written without http://         -> http://
   - absolute links back into this archive        -> relative, so they work offline
     (also catches URLs wget could not follow because of entities like &auml;)
   - ?p=N / ?page_id=N short links                -> the real page
   - wrong letter case (Folks-Bold.ttf vs folks-bold.ttf on disk) -> the real name
   - files that exist in the install but were not mirrored -> copied in
3. Check: what is still missing, and links to PHP scripts that cannot run here.
4. Photos uploaded before 2020 with an EXIF rotation flag over upright pixels:
   the flag is cleared, as browsers of the time ignored it.

Reports go to --reports: missing.txt, php-links.txt, fixes.txt, sitefixes.txt,
rotation.txt.
The last lines on stdout are KEY=VALUE counts for the calling script.
"""

import argparse
import fnmatch
import html
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import urllib.parse

# lib/ itself, which `python3 -I` leaves off the path: common.py and ownsite.py
# are next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402
from ownsite import open_url  # noqa: E402

EMAIL = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)*\.[a-z]{2,}$', re.I)
BARE_TLDS = 'se|com|org|net|nu|eu|uk|de|fi|no|dk|is|io|tv|me|info|biz|edu|gov|int|jp|fr|nl|ca|us|au'
BARE_DOMAIN = re.compile(
    r'^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.(' + BARE_TLDS + r')(/|$|\?|#)', re.I
)
SCHEME = re.compile(r'^[a-z][a-z0-9+.-]*:', re.I)
CODE = ('.php', '.phtml', '.phar')
IMG_EXT = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp')
FONT_EXT = ('.eot', '.ttf', '.otf', '.woff', '.woff2')


def site_rest(url, host, sub):
    """The part of URL below this archive's path, or None if URL is elsewhere.

    An http(s) or scheme-relative link on HOST; the archive's path SUB is
    matched without regard to case, as WordPress does. Both are passed in so
    the helper does not depend on a run's module state."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ('', 'http', 'https') or not u.netloc:
        return None
    if common.host_key(u.netloc) != host:
        return None
    path = u.path.lower()
    if not (path == sub.lower() or path.startswith(sub.lower() + '/')):
        return None
    rest = u.path[len(sub) :].lstrip('/')
    if u.query:
        rest += '?' + u.query
    if u.fragment:
        rest += '#' + u.fragment
    return rest


def rel_to_site(run, p):
    return os.path.relpath(p, run.root).replace(os.sep, '/')


# ------------------------------------------------------------------ 1. site fixes
def parse_fixes(path):
    rules, cur = [], {}
    for n, line in enumerate(common.read_text(path, errors='strict').splitlines(), 1):
        line = line.rstrip('\n')
        if line.startswith('#'):
            continue
        if not line.strip():
            if cur:
                rules.append(cur)
                cur = {}
            continue
        m = re.match(
            r'^(why|files|find|replace|regex|remove|allow|protect|restore|from|skip):\s?(.*)$',
            line,
        )
        if not m:
            raise common.UsageError(
                f'{path}:{n}: expected why:, files:, find:, replace:, regex:, remove:, allow:, protect:, restore:, from: or skip:, got: {line}'
            )
        cur.setdefault('line', n)
        cur[m.group(1)] = m.group(2)
    if cur:
        rules.append(cur)
    for r in rules:
        if not r.get('why'):
            raise common.UsageError(f'{path}:{r["line"]}: every rule needs a why:')
        if not (
            'remove' in r
            or 'allow' in r
            or 'protect' in r
            or 'skip' in r
            or ('restore' in r and 'from' in r)
            or ('find' in r and 'replace' in r)
        ):
            raise common.UsageError(
                f'{path}:{r["line"]}: a rule needs remove:, allow:, protect:, skip:, restore: plus from:, or find: plus replace:'
            )
    return rules


def apply_text_rules(run, f):
    """Apply the fix list's find/replace rules to one file. Also used for files
    the link repair copies in from the install later (e.g. an unfetched stylesheet)."""
    rp = rel_to_site(run, f)
    text = new = None
    for r in run.text_rules:
        pat = r.get('files', '**/*.html')
        if not (
            fnmatch.fnmatch(rp, pat) or fnmatch.fnmatch(rp, pat.replace('**/', ''))
        ):
            continue
        if text is None:
            text = new = common.read_text(f, errors='surrogateescape')
        if r.get('regex', '').lower() in ('yes', 'true', '1'):
            new, n = re.subn(r['find'], r['replace'], new)
        else:
            n = new.count(r['find'])
            new = new.replace(r['find'], r['replace'])
        r['total'] += n
    if text is not None and new != text:
        common.write_text(f, new)


def copy_in(run, src, dest):
    """Bring a file from the install into the archive, with the fix list applied."""
    shutil.copy2(src, dest)
    if dest.lower().endswith(('.html', '.css', '.js')):
        apply_text_rules(run, dest)


def file_for(run, local, query):
    """The archive file a site path refers to, following wget's naming, or None."""
    if not query and local in run.moved:
        return run.moved[local]
    cands = []
    if query:
        base = (
            local.rstrip('/') + '/index.html'
            if local.endswith('/') or os.path.isdir(local)
            else local
        )
        # wget -E adds .html to a page and .css to a stylesheet
        # (style.php?ver=1 saved as style.php@ver=1.css)
        cands += [base + '@' + query + ext for ext in ('.html', '.css', '')]
    if os.path.isdir(local):
        cands.append(os.path.join(local, 'index.html'))
    cands += [local, local + '.html']
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def ci_dir(root, rel):
    """The existing folder root/rel, matching each part's letter case loosely
    (gallery/gamerider finds gallery/GameRider), or None."""
    cur = root
    for part in [p for p in rel.replace(os.sep, '/').split('/') if p and p != '.']:
        exact = os.path.join(cur, part)
        if os.path.isdir(exact):
            cur = exact
            continue
        try:
            hits = [
                f
                for f in os.listdir(cur)
                if f.lower() == part.lower() and os.path.isdir(os.path.join(cur, f))
            ]
        except OSError:
            return None
        if len(hits) != 1:
            return None
        cur = os.path.join(cur, hits[0])
    return cur


def through_link(root, path):
    """Whether path, below root, is or goes through a symbolic link."""
    rel = os.path.relpath(path, root)
    if rel == os.curdir or rel.startswith(os.pardir):
        return True
    p = root
    for part in rel.split(os.sep):
        p = os.path.join(p, part)
        if os.path.islink(p):
            return True
    return False


def case_or_install(run, local):
    """Find a file that is missing only because of letter case (in its name or its
    folders), only because it was never mirrored, or only because of a wrong image
    extension, and bring it into the archive. Returns the archive path."""
    d, base = os.path.split(local)
    if not base or base.lower().endswith(CODE):
        return None
    rel_d = os.path.relpath(d, run.root)
    if rel_d.startswith('..'):
        return None
    stem, ext = os.path.splitext(base)

    def match(folder):
        if not folder:
            return None
        files = [
            f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))
        ]
        hits = [f for f in files if f.lower() == base.lower()]
        if not hits and ext.lower() in IMG_EXT:  # photo.png for photo.jpg
            hits = [
                f
                for f in files
                if os.path.splitext(f)[0].lower() == stem.lower()
                and os.path.splitext(f)[1].lower() in IMG_EXT
            ]
        return hits[0] if len(hits) == 1 else None

    ad = ci_dir(run.root, rel_d)  # in the archive
    hit = match(ad)
    if hit:
        return os.path.join(ad, hit)
    sd = ci_dir(run.args.wp, rel_d)  # in the install: copy it in
    hit = match(sd)
    # Never through a symbolic link: the file copy left those out on purpose
    # (lib/inventory.py --links-from), and a page linking to one changes nothing.
    if hit and through_link(run.args.wp, os.path.join(sd, hit)):
        hit = None
    if hit:
        dest_dir = os.path.join(run.root, os.path.relpath(sd, run.args.wp))
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, hit)
        if not os.path.exists(dest):
            copy_in(run, os.path.join(sd, hit), dest)
        return dest
    return None


def make_ref(target, refdir, frag):
    r = os.path.relpath(target, refdir).replace(os.sep, '/')
    r = urllib.parse.quote(r, safe='/@=&+,;:~!$()*-._')
    return r + ('#' + frag if frag else '')


_LEAVE = object()


class Ref:
    """One reference and the state the resolvers build up while it is being
    resolved. The resolvers are tried in order, so one can add a field another
    reads later without a dozen arguments passing between them."""

    def __init__(self, run, raw, refdir, src, outdir):
        self.run = run
        self.raw = raw
        self.r = html.unescape(raw).strip()
        self.refdir = refdir
        self.src = src
        self.outdir = outdir or refdir
        self.rest = None
        self.changed = False
        self.base_dir = refdir
        self.path = ''
        self.query = ''
        self.frag = ''
        self.local = ''
        self.file = None


def skip_ref(r):
    """A reference that is not a link to repair at all."""
    return (
        not r
        or r.startswith('#')
        or re.match(r'^(mailto|tel|javascript|data|about|sms):', r, re.I)
    )


def repair_email(ref):
    """An e-mail address without mailto:, possibly already turned into a page
    name by wget (../name@example.se.html) after the server redirected it."""
    last = ref.r.rsplit('/', 1)[-1]
    addr = (
        last
        if EMAIL.match(last) and not last.lower().endswith('.html')
        else last[:-5]
        if last.lower().endswith('.html') and EMAIL.match(last[:-5])
        else None
    )
    if addr and (
        ref.r == last
        or not os.path.exists(os.path.normpath(os.path.join(ref.refdir, ref.r)))
    ):
        ref.run.log.append(
            f'{ref.src}: {ref.raw} -> mailto:{addr} (e-mail without mailto:)'
        )
        return 'mailto:' + addr
    return None


def locate_ref(ref):
    """Where the reference points: into the archive (an absolute or root-relative
    link) or below the page's own folder. Sets path, query, fragment, base_dir and
    changed. _LEAVE means another site or another part of the domain."""
    ref.rest = site_rest(ref.r, ref.run.host, ref.run.sub)
    if ref.rest is not None:  # absolute link into this archive
        site_path, ref.changed, ref.base_dir = ref.rest, True, ref.run.root
    elif SCHEME.match(ref.r) or ref.r.startswith('//'):
        return _LEAVE  # another site
    elif ref.r.startswith('/'):
        if not (
            ref.r == ref.run.sub
            or ref.r.startswith(ref.run.sub + '/')
            or ref.r.startswith(ref.run.sub + '?')
        ):
            return _LEAVE  # another part of the domain (e.g. another year)
        site_path, ref.changed, ref.base_dir = (
            ref.r[len(ref.run.sub) :].lstrip('/'),
            True,
            ref.run.root,
        )
    else:
        site_path, ref.changed, ref.base_dir = (
            ref.r,
            ref.raw != ref.r or ref.outdir != ref.refdir,
            ref.refdir,
        )
    parts = urllib.parse.urlsplit(site_path)
    ref.path = urllib.parse.unquote(parts.path)
    ref.query, ref.frag = parts.query, parts.fragment
    return None


def repair_short_link(ref):
    """?p=N / ?page_id=N -> the page the install's id map points at."""
    q = dict(urllib.parse.parse_qsl(ref.query))
    pid = q.get('p') or q.get('page_id')
    if not pid or pid not in ref.run.idmap:
        return None
    trest = site_rest(ref.run.idmap[pid], ref.run.host, ref.run.sub)
    if trest is None:
        return None
    tparts = urllib.parse.urlsplit(trest)
    t = file_for(
        ref.run,
        os.path.normpath(os.path.join(ref.run.root, urllib.parse.unquote(tparts.path))),
        tparts.query,
    )
    if not t:
        return None
    ref.run.log.append(
        f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} (short link)'
    )
    return make_ref(t, ref.outdir, ref.frag)


def soft_404_path(ref):
    """wget saved the server's "not found" page for a missing image as
    image.png.html, and the build left those pages out (soft404.txt): look for
    the image itself."""
    if (
        ref.path.lower().endswith('.html')
        and ref.path[:-5].lower().endswith(IMG_EXT)
        and not os.path.isfile(os.path.normpath(os.path.join(ref.base_dir, ref.path)))
    ):
        ref.path, ref.changed = ref.path[:-5], True
    return None


def local_ref(ref):
    """The file or folder the path names in the archive. _LEAVE when it points
    above the archive."""
    ref.local = os.path.normpath(os.path.join(ref.base_dir, ref.path))
    return _LEAVE if rel_to_site(ref.run, ref.local).startswith('..') else None


def archive_file_ref(ref):
    """The reference already names a file in the archive. Rewrite it when the
    reference changed form (absolute to relative, soft 404) or the page moved;
    otherwise leave it exactly as it was."""
    ref.file = file_for(ref.run, ref.local, ref.query)
    if not ref.file:
        return None
    if ref.changed or (not ref.query and ref.local in ref.run.moved):
        new = make_ref(ref.file, ref.outdir, ref.frag)
        # A page that moved to another address at the same depth keeps its
        # relative references unchanged: rewriting them would give the same
        # text, so there is nothing to log.
        if new != ref.raw:
            ref.run.log.append(
                f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, ref.file)} (made relative)'
            )
        return new
    return _LEAVE


def trackback_ref(ref):
    """WordPress answers a post's trackback address with a redirect to the post:
    a GET of /post/trackback/ answers 302 /post/. The address is rejected from
    the mirror on purpose (it also takes a POST, and some versions answer a
    GET with trackback XML), so a link to it has no file here. Give it the
    redirect the live site sends, like the other old addresses, rather than
    reporting it missing. A page that really is named /trackback/ found above
    wins."""
    tb = re.fullmatch(r'(.*?)/trackback/?', ref.path, re.I) if not ref.query else None
    if not tb:
        return None
    parent = os.path.normpath(os.path.join(ref.base_dir, tb.group(1)))
    target = file_for(ref.run, parent, '')
    if not (target and target.endswith('.html')):
        return None
    old = rel_to_site(ref.run, ref.local) + ('/' if ref.path.endswith('/') else '')
    new = rel_to_site(ref.run, target)
    if new.endswith('index.html'):
        new = new[: -len('index.html')]
    elif new.endswith('.html'):
        new = new[: -len('.html')] + '/'
    pair = (ref.run.sub + '/' + old, ref.run.sub + '/' + new)
    if pair not in ref.run.redirects:
        ref.run.redirects.append(pair)
    return _LEAVE


def bare_domain_ref(ref):
    """example.net/news written without http://."""
    if ref.rest is None and not ref.r.startswith('/') and BARE_DOMAIN.match(ref.r):
        ref.run.log.append(
            f'{ref.src}: {ref.raw} -> http://{ref.r} (link without http://)'
        )
        return 'http://' + ref.r
    return None


def glued_domain_ref(ref):
    """A domain written without http:// that wget already glued onto the page
    URL: .../people/jane-doe/www.example.com."""
    dm = re.search(
        r'(?:^|/)((?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:'
        + BARE_TLDS
        + r'))(/.*)?$',
        ref.path,
        re.I,
    )
    if not (dm and not os.path.exists(ref.local)):
        return None
    new = (
        'http://'
        + dm.group(1)
        + (dm.group(2) or '')
        + ('?' + ref.query if ref.query else '')
    )
    ref.run.log.append(f'{ref.src}: {ref.raw} -> {new} (link without http://)')
    return new


def query_variant_ref(ref):
    """Query-variant copies (page@color=dark-green.html) are deleted on sites
    with pretty permalinks; point their links at the page itself."""
    base = os.path.basename(ref.local)
    if '@' not in base:
        return None
    t = file_for(
        ref.run, os.path.join(os.path.dirname(ref.local), base.split('@')[0]), ''
    )
    if not t:
        return None
    ref.run.log.append(
        f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} (query variant -> page)'
    )
    return make_ref(t, ref.outdir, ref.frag)


def php_ref(ref):
    """A link to a PHP script that cannot run here: record it and leave it."""
    if ref.path.lower().endswith(CODE) or re.search(
        r'\.ph(p|tml|ar)(/|@|$)', ref.path, re.I
    ):
        ref.run.php.add(re.split(r'[?@]', rel_to_site(ref.run, ref.local))[0])
        return _LEAVE
    return None


def flash_video_ref(ref):
    """Flash video converted to .mp4 by the build (and the .flv/.f4v left out,
    so it must not be copied back in from the install)."""
    if os.path.splitext(ref.local)[1].lower() not in ('.flv', '.f4v'):
        return None
    vd = ci_dir(ref.run.root, os.path.relpath(os.path.dirname(ref.local), ref.run.root))
    if not vd:
        return None
    stem = os.path.splitext(os.path.basename(ref.local))[0].lower()
    hits = [f for f in os.listdir(vd) if f.lower() == stem + '.mp4']
    if len(hits) != 1:
        return None
    t = os.path.join(vd, hits[0])
    ref.run.log.append(
        f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} (Flash video converted to MP4)'
    )
    return make_ref(t, ref.outdir, ref.frag)


def static_file(local):
    """A static file ignores its query, so it may also come from the install."""
    return os.path.splitext(local)[1].lower() in IMG_EXT + FONT_EXT + (
        '.css',
        '.js',
        '.svg',
    )


def case_or_install_ref(ref):
    """A file missing only by letter case, extension, or because it was never
    mirrored: point at the archive copy, or copy it in from the install."""
    static = static_file(ref.local)
    t = case_or_install(ref.run, ref.local) if not ref.query or static else None
    if not t:
        return None
    tb, lb = os.path.basename(t), os.path.basename(ref.local)
    why = (
        'wrong extension'
        if os.path.splitext(tb)[1].lower() != os.path.splitext(lb)[1].lower()
        else 'letter case'
        if t.lower() == ref.local.lower() and t != ref.local
        else 'copied from install'
    )
    ref.run.log.append(f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} ({why})')
    return make_ref(t, ref.outdir, ref.frag)


def root_relative_ref(ref):
    """A relative link written as if every page sat at the site root
    (src="wp-content/themes/x/images/a.png" in a sidebar): right on the front
    page, broken on deeper ones such as a paged gallery. That was broken on the
    live site too; point it where the front page found it. The same for
    ../wp-content/... written for a page one level up (a gallery's first page,
    copied onto its paginated ones)."""
    from_root = re.sub(r'^(?:\.\.?/)+', '', ref.path)
    if not (
        ref.base_dir == ref.refdir
        and ref.refdir != ref.run.root
        and from_root
        and not from_root.startswith('/')
    ):
        return None
    root = os.path.normpath(os.path.join(ref.run.root, from_root))
    t = file_for(ref.run, root, ref.query) or (
        case_or_install(ref.run, root)
        if not ref.query or static_file(ref.local)
        else None
    )
    if not t:
        return None
    ref.run.log.append(
        f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} '
        '(relative link meant from the site root)'
    )
    return make_ref(t, ref.outdir, ref.frag)


def moved_page_ref(ref):
    """A page linked under an old address (/topic/ for a page now at
    /about/topic/), which WordPress used to redirect by guessing from the slug:
    link it if exactly one saved page has that slug."""
    slug = os.path.basename(
        ref.local[: -len('/index.html')]
        if ref.local.endswith('/index.html')
        else ref.local
    )
    if not ref.query and slug and '.' not in slug:
        hits = ref.run.page_dirs().get(slug.lower(), [])
        if len(hits) == 1:
            t = os.path.join(hits[0], 'index.html')
            ref.run.log.append(
                f'{ref.src}: {ref.raw} -> {rel_to_site(ref.run, t)} (page moved, same slug)'
            )
            return make_ref(t, ref.outdir, ref.frag)
    return None


# The order is behaviour: a short link is not a file, a file in the archive is
# not a missing page, and a case repair is not an install copy. Change the
# tuple only with tests for the order of the two kinds involved.
REF_RESOLVERS = (
    repair_email,
    locate_ref,
    repair_short_link,
    soft_404_path,
    local_ref,
    archive_file_ref,
    trackback_ref,
    bare_domain_ref,
    glued_domain_ref,
    query_variant_ref,
    php_ref,
    flash_video_ref,
    case_or_install_ref,
    root_relative_ref,
    moved_page_ref,
)


def fix_ref(run, raw, refdir, src, outdir=None):
    """Return the replacement for one reference, or None to leave it as is.
    Relative references resolve against refdir; new ones are written for outdir
    (which differs only for a page that was moved, see `moved`).

    Every kind of repair is one resolver in REF_RESOLVERS; they run in order
    and the first match wins. A resolver returns the replacement, _LEAVE to
    keep the reference unchanged, or None to let the next one try."""
    ref = Ref(run, raw, refdir, src, outdir)
    if skip_ref(ref.r):
        return None
    for resolve in REF_RESOLVERS:
        new = resolve(ref)
        if new is _LEAVE:
            return None
        if new is not None:
            return new
    run.missing.add(
        rel_to_site(run, ref.local) + ('?' + ref.query if ref.query else '')
    )
    return None


ATTR = re.compile(
    r'(\b(?:href|src|poster|background)\s*=\s*)(["\'])(.*?)\2', re.I | re.S
)
CSSURL = re.compile(r'(url\(\s*)(["\']?)([^"\')]+?)\2(\s*\))', re.I)
STYLE_BLOCK = re.compile(r'(<style\b[^>]*>)(.*?)(</style>)', re.I | re.S)
STYLE_ATTR = re.compile(r'(\bstyle\s*=\s*)(["\'])(.*?)\2', re.I | re.S)
CSSVAR_BEFORE = re.compile(r'--[\w-]+\s*:\s*$')


def note_use(run, ref, refdir):
    r = html.unescape(ref).split('#')[0].split('?')[0]
    if r and not SCHEME.match(r) and not r.startswith(('/', '//')):
        run.used.add(os.path.normpath(os.path.join(refdir, urllib.parse.unquote(r))))


def process(run, f):
    outdir, src = os.path.dirname(f), rel_to_site(run, f)
    # where wget wrote its links for
    refdir = os.path.dirname(run.moved_from.get(f, f))
    text = common.read_text(f, errors='surrogateescape')

    def sub_css(mo):
        if CSSVAR_BEFORE.search(mo.string, max(0, mo.start() - 200), mo.start()):
            return mo.group(0)  # a CSS variable's url(): see CSSVAR_URL below
        new = fix_ref(run, mo.group(3), refdir, src, outdir)
        note_use(run, new, outdir) if new is not None else note_use(
            run, mo.group(3), refdir
        )
        return (
            mo.group(0)
            if new is None
            else mo.group(1) + mo.group(2) + new + mo.group(2) + mo.group(4)
        )

    def css(t):
        # url() inside /* comments */ loads nothing, so leave comments alone
        parts = re.split(r'(/\*.*?\*/)', t, flags=re.S)
        return ''.join(
            p if p.startswith('/*') else CSSURL.sub(sub_css, p) for p in parts
        )

    if f.lower().endswith('.html'):

        def sub_attr(mo):
            new = fix_ref(run, mo.group(3), refdir, src, outdir)
            note_use(run, new, outdir) if new is not None else note_use(
                run, mo.group(3), refdir
            )
            if new is None:
                return mo.group(0)
            return (
                mo.group(1) + mo.group(2) + html.escape(new, quote=True) + mo.group(2)
            )

        new_text = ATTR.sub(sub_attr, text)
        # url() in the page's own CSS: <style> blocks and style= attributes
        new_text = STYLE_BLOCK.sub(
            lambda m: m.group(1) + css(m.group(2)) + m.group(3), new_text
        )
        # (an attribute with entities, url(&quot;...&quot;), is left as it is)
        new_text = STYLE_ATTR.sub(
            lambda m: (
                m.group(0)
                if '&' in m.group(3)
                else m.group(1) + m.group(2) + css(m.group(3)) + m.group(2)
            ),
            new_text,
        )
    else:
        new_text = css(text)
    if new_text != text:
        common.write_text(f, new_text)


# ------------------------------------------------------------------ 1b. Flash
# Flash players are gone from every browser. Replace them with native HTML before
# link repair, which then points the new links at the converted .mp4 files.
VIDEO_EXT = ('.flv', '.f4v', '.mp4', '.m4v', '.mov')


def decoded(v):
    for _ in range(3):  # some old links were URL-encoded twice
        if '%' not in v:
            break
        v = urllib.parse.unquote(v)
    return v


def video_in_query(href):
    """The video a Flash player link (player.php?file=x.flv, wget-saved as
    player.php@file=x.flv) would have played, or None."""
    h = html.unescape(href)
    m = re.match(r'^([^?#]*?\.(?:php|swf))[?@]([^#]*)', h, re.I)
    if not m:
        return None
    for _, val in urllib.parse.parse_qsl(m.group(2), keep_blank_values=True):
        val = decoded(val).strip()
        if urllib.parse.urlsplit(val).path.lower().endswith(VIDEO_EXT):
            return val
    return None


def attr(tag, name):
    m = re.search(r'\b' + name + r'\s*=\s*(["\'])(.*?)\1', tag, re.I | re.S)
    return html.unescape(m.group(2)) if m else None


def flash_link(run, mo):
    """<a href="video.php@file_name=x.flv" rel="shadowbox"> -> <a href="x.flv" class="archive-video">"""
    tag = mo.group(0)
    href = attr(tag, 'href')
    vid = video_in_query(href) if href else None
    if not vid:
        return tag
    run.flash_count += 1
    new = re.sub(
        r'\shref\s*=\s*(["\']).*?\1',
        ' href="'
        + html.escape(urllib.parse.quote(vid, safe=':/?=&%#@+,;~!$()*-._'), quote=True)
        + '"',
        tag,
        count=1,
        flags=re.S,
    )
    new = re.sub(
        r'\srel\s*=\s*(["\'])[^"\']*(?:shadowbox|lightbox|thickbox)[^"\']*\1',
        '',
        new,
        flags=re.I,
    )
    if re.search(r'\sclass\s*=', new, re.I):
        new = re.sub(
            r'(\sclass\s*=\s*)(["\'])(.*?)\2',
            lambda c: (
                c.group(1) + c.group(2) + c.group(3) + ' archive-video' + c.group(2)
            ),
            new,
            count=1,
            flags=re.I | re.S,
        )
    else:
        new = new[:-1] + ' class="archive-video">'
    return new


def swfobject_player(run, mo):
    """<script> new SWFObject(player.swf, id, w, h); s.addVariable("file", x.flv) </script> -> <video>"""
    js = mo.group(1)
    var = dict(
        re.findall(r'addVariable\(\s*["\'](\w+)["\']\s*,\s*["\']([^"\']*)["\']', js)
    )
    file = var.get('file')
    if not file or not urllib.parse.urlsplit(file).path.lower().endswith(VIDEO_EXT):
        return mo.group(0)
    args = re.search(
        r'new\s+SWFObject\(\s*["\'][^"\']*["\']\s*,\s*["\'][^"\']*["\']\s*,\s*["\']?(\d+)["\']?\s*,\s*["\']?(\d+)',
        js,
    )
    w, h = (
        (args.group(1), args.group(2))
        if args
        else (var.get('width'), var.get('height'))
    )
    run.flash_count += 1
    out = '<video controls preload="none"'
    if w and h:
        out += f' width="{w}" height="{h}" style="max-width:100%;height:auto"'
    if var.get('image'):
        out += ' poster="' + html.escape(var['image'], quote=True) + '"'
    return out + ' src="' + html.escape(file, quote=True) + '"></video>'


def youtube_object(run, mo):
    """Old Flash-style YouTube embed (<object>…youtube.com/v/ID…</object>) -> iframe"""
    run.flash_count += 1
    tag = mo.group(0)
    w = attr(tag, 'width') or '480'
    h = attr(tag, 'height') or '340'
    return (
        f'<iframe width="{w}" height="{h}" src="https://www.youtube-nocookie.com/embed/{mo.group(1)}" '
        'title="YouTube video" loading="lazy" allowfullscreen style="border:0;max-width:100%"></iframe>'
    )


A_TAG = re.compile(r'<a\b[^>]*>', re.I | re.S)
SWF_SCRIPT = re.compile(
    r'<script\b[^>]*>((?:(?!</script>).)*?new\s+SWFObject\((?:(?!</script>).)*)</script>',
    re.I | re.S,
)
YT_OBJECT = re.compile(
    r'<object\b(?:(?!</object>).)*?youtube(?:-nocookie)?\.com/v/([\w-]{11})(?:(?!</object>).)*</object>',
    re.I | re.S,
)
FLASH_NAG = [  # "Get the latest Flash Player" placeholders around a replaced player
    re.compile(
        r'<p\b[^>]*>(?:(?!</p>).)*macromedia\.com/go/getflashplayer(?:(?!</p>).)*</p>\s*',
        re.I | re.S,
    ),
    re.compile(
        r'<noscript>(?:(?!</noscript>).)*Flash(?:(?!</noscript>).)*</noscript>\s*',
        re.I | re.S,
    ),
]

# lowsrc= (Netscape's low-resolution preview) is ignored by every current browser,
# but crawlers follow it, often to images that never existed.
LOWSRC = re.compile(r'\s+lowsrc\s*=\s*("[^"]*"|\'[^\']*\'|[^\s>]+)', re.I)

# A relative url() inside a CSS variable (--background:url(wp-content/...), from
# Otter Blocks) is resolved against the stylesheet that USES the variable, not the
# page, so the mirror's relative links point into the plugin's folder (a missing
# header photo). Make those root-relative: /2023/wp-content/...
CSSVAR_URL = re.compile(
    r'(--[\w-]+\s*:\s*url\(\s*)(["\']?)(?![a-z][\w+.-]*:|/|#)([^)"\']+)\2(\s*\))', re.I
)


def cssvar_url(m, sub, folder):
    path = posixpath.normpath(posixpath.join(sub + '/' + folder, m.group(3)))
    return m.group(1) + m.group(2) + path + m.group(2) + m.group(4)


# Video links (from the step above or restored shortcodes) play in a pop-up.
VIDEO_JS = """// Static archive: plays video links in a pop-up, as the old Flash player did.
// Without JavaScript the link simply opens the video.
(function () {
  var css = document.createElement('style');
  css.textContent = 'dialog.archive-video-dialog{padding:0;border:0;background:#000;max-width:92vw;max-height:92vh}'
    + 'dialog.archive-video-dialog::backdrop{background:rgba(0,0,0,.8)}'
    + 'dialog.archive-video-dialog video{display:block;max-width:92vw;max-height:92vh}';
  document.head.appendChild(css);
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a.archive-video');
    if (!a || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
    var d = document.createElement('dialog');
    if (!d.showModal) return;
    e.preventDefault();
    d.className = 'archive-video-dialog';
    d.setAttribute('aria-label', a.title || 'Video');
    var v = document.createElement('video');
    v.src = a.href; v.controls = true; v.autoplay = true; v.playsInline = true;
    d.appendChild(v);
    d.addEventListener('click', function (ev) { if (ev.target === d) d.close(); });
    d.addEventListener('close', function () { v.pause(); v.removeAttribute('src'); v.load(); d.remove(); });
    document.body.appendChild(d);
    d.showModal();
  });
})();
"""


# ------------------------------------------------------------------ 4. photo rotation
# A JPEG can carry an EXIF "rotate this" flag over pixels that are already the
# right way up. Browsers ignored the flag until 2020 (Chrome 81, Firefox 77,
# Safari 13.1), so on the site as it was, such a photo looked right; now
# browsers obey it and turn the photo sideways. For uploads from before 2020
# the flag is set to 1 ("as stored"), so the photo shows as its page showed
# it. Later uploads are left alone: their authors saw the flag obeyed.
ROTATE_BEFORE = 2020


def orientation_at(d):
    """(offset of the Orientation value, value, byte order) in JPEG bytes d, or None."""
    i = 2
    while i + 4 <= len(d) and d[i] == 0xFF:
        marker, size = d[i + 1], int.from_bytes(d[i + 2 : i + 4], 'big')
        if marker == 0xDA:  # image data: no more headers
            return None
        if marker == 0xE1 and d[i + 4 : i + 10] == b'Exif\0\0':
            t = i + 10  # TIFF header
            order = {b'II': 'little', b'MM': 'big'}.get(d[t : t + 2])
            if not order:
                return None

            def num(o, n):
                return int.from_bytes(d[o : o + n], order)

            ifd = t + num(t + 4, 4)
            for k in range(num(ifd, 2) if ifd + 2 <= len(d) else 0):
                e = ifd + 2 + 12 * k
                if e + 12 <= len(d) and num(e, 2) == 0x0112:
                    return e + 8, num(e + 8, 2), order
            return None
        i += 2 + size
    return None


class Run:
    """One fixup run: its arguments, the site, and the state every stage fills."""

    def __init__(self, site, args):
        self.args = args
        self.root = site.root
        self.host = site.host
        self.sub = site.sub
        self.log = []  # fixes.txt
        self.missing = set()
        self.php = set()
        self.rules = []
        self.modernize_skips = {}
        self.text_rules = []
        self.idmap = {}
        self.moved = {}
        self.redirects = []
        self.work = (
            self.root[: len(self.root) - len(self.sub)] if self.sub else self.root
        )  # wget wrote paths relative to this
        self._page_dirs = None
        self.used = set()
        self.moved_from = {}
        self.flash_count = 0
        self.restored = []
        self.restore_failed = []

    def all_files(self, exts):
        return common.walk_files(self.root, exts, casefold=True)

    # Files the fix list puts back where pages expect them
    # ("restore: wp-content/movie/x.mp4" "from: .../wp-content/uploads/2010/x.mp4"):
    # copied, or hard-linked with COPY_MODE=hardlink, so the archive keeps them
    # whatever happens to the source.
    def restore_target(self, r):
        return os.path.join(self.root, r['restore'].lstrip('/'))

    def page_dirs(self):
        """slug -> folders holding a saved page with that slug (wp-* folders excluded)."""
        if self._page_dirs is None:
            self._page_dirs = {}
            for path in common.walk_files(self.root, 'index.html'):
                d = os.path.dirname(path)
                parts = os.path.relpath(d, self.root).split(os.sep)
                if d == self.root or any(p.startswith(('wp-', '.')) for p in parts):
                    continue
                self._page_dirs.setdefault(os.path.basename(d).lower(), []).append(d)
        return self._page_dirs

    def write(self, name, lines):
        common.write_text(
            os.path.join(self.args.reports, name),
            ''.join(line + '\n' for line in lines),
        )

    # ------------------------------------------------------------------ 0. lost shortcodes
    # Shortcodes whose plugin is gone render as nothing, so the saved page has no
    # trace of them (a page of 44 trailer buttons). lib/wp-helper.php renders the
    # content both ways; swap them in the page as the server sends it (before wget
    # rewrote its links), and save that over wget's copy. Link repair runs later.
    def restore_shortcodes(self):
        helper = os.path.join(
            os.path.dirname(os.path.realpath(__file__)), 'wp-helper.php'
        )
        if not (
            self.args.stage == 'restore' and self.args.wp and os.path.isfile(helper)
        ):
            return
        for extra in ([], ['--skip-themes']):  # some old themes crash under wp-cli
            wp_run = subprocess.run(
                ['wp', 'eval-file', helper, 'legacy-shortcodes'] + extra,
                cwd=self.args.wp,
                capture_output=True,
                text=True,
            )
            out = wp_run.stdout
            if wp_run.returncode == 0:
                break
        # One page can need several swaps (three paged galleries on one page): group
        # them, so each page is fetched once and saved with all of them.
        swaps = {}
        for line in out.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            swaps.setdefault(item['url'], []).append(item)

        def fetch_raw(url):  # with the run's token, never sent off the host
            return open_url(url, timeout=60).read().decode('utf-8', 'surrogateescape')

        written = set()
        for url, items in swaps.items():
            rest = site_rest(url, self.host, self.sub)
            if rest is None:
                continue
            parts = urllib.parse.urlsplit(rest)
            folder = os.path.join(self.root, urllib.parse.unquote(parts.path))
            page = os.path.join(
                folder,
                'index.html' + ('@' + parts.query + '.html' if parts.query else ''),
            )
            if (
                not parts.query
                and not os.path.isfile(page)
                and os.path.isfile(folder.rstrip('/') + '.html')
            ):
                page = (
                    folder.rstrip('/') + '.html'
                )  # reached via a slash-less link; moved later
            try:
                raw = fetch_raw(url)
            except Exception as e:
                self.restore_failed.append(f'{url}: could not fetch ({e})')
                continue
            if not os.path.isfile(page):
                self.restore_failed.append(f'{url}: not in the copy')
                continue
            done = []
            for item in items:
                without = item['without'].strip()
                if raw.count(without) != 1:
                    self.restore_failed.append(
                        f'{url}: the page does not contain the rendered {item.get("what", "content")} exactly once'
                    )
                    continue
                raw = raw.replace(without, item['with'].strip())
                done.append(item.get('what', 'lost shortcodes'))
            if not done:
                continue
            common.write_text(page, raw)
            written.add(os.path.abspath(page))
            self.restored.append(url)
            self.log.append(f'{rel_to_site(self, page)}: restored {", ".join(done)}')

        # A paged gallery also shows up on pages other than its own: the front page and
        # category lists that show the whole post, or a copy saved under a short link
        # (index.html@p=8.html). Fetch every other saved page that still has NextGEN
        # paging and apply each gallery swap it contains. The paging pages themselves
        # (…/nggallery/page/2/, ?nggpage=2) stay, so old links to them still work.
        galleries = [
            i
            for items in swaps.values()
            for i in items
            if i.get('what', '').startswith('all images')
        ]
        for dirpath, _, files in os.walk(self.root) if galleries else ():
            for f in files:
                path = os.path.abspath(os.path.join(dirpath, f))
                rel = os.path.relpath(path, self.root).replace(os.sep, '/')
                if (
                    path in written
                    or not (f == 'index.html' or f.startswith('index.html@'))
                    or '/nggallery/' in '/' + rel
                    or 'nggpage' in f
                ):
                    continue
                if 'ngg-navigation' not in common.read_text(path, errors='replace'):
                    continue
                folder = os.path.dirname(rel)
                query = (
                    f[len('index.html@') : -len('.html')]
                    if f.startswith('index.html@')
                    else ''
                )
                url = (
                    self.args.url.rstrip('/')
                    + '/'
                    + (folder + '/' if folder else '')
                    + ('?' + query if query else '')
                )
                try:
                    raw = fetch_raw(url)
                except Exception as e:
                    self.restore_failed.append(f'{url}: could not fetch ({e})')
                    continue
                done = []
                for item in galleries:
                    without = item['without'].strip()
                    if raw.count(without) == 1:
                        raw = raw.replace(without, item['with'].strip())
                        done.append(item['what'])
                if not done:
                    self.restore_failed.append(
                        f'{url}: still has a paged gallery the helper did not render'
                    )
                    continue
                common.write_text(path, raw)
                self.restored.append(url)
                self.log.append(f'{rel}: restored {", ".join(done)}')

    def read_fix_list(self):
        self.rules = (
            parse_fixes(self.args.fixes)
            if self.args.fixes and os.path.isfile(self.args.fixes)
            else []
        )

    def restore_files(self):
        for r in self.rules:
            if 'restore' not in r:
                continue
            src, dest = r['from'], self.restore_target(r)
            if '..' in r['restore'] or not os.path.isfile(src):
                print(
                    f'warning: fix list line {r["line"]}: cannot restore {r["restore"]} from {src}',
                    file=sys.stderr,
                )
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if not os.path.exists(dest):
                try:
                    if os.environ.get('COPY_MODE') != 'hardlink':
                        raise OSError('copy mode')
                    os.link(src, dest)
                except OSError:
                    shutil.copy2(src, dest)

    def finish_restore(self):
        print(f'RESTORED={len(self.restored)}')
        print(f'RESTORE_FAILED={len(self.restore_failed)}')
        for f in self.restore_failed:
            print('warning: shortcode restore: ' + f, file=sys.stderr)
        os.makedirs(self.args.reports, exist_ok=True)
        common.write_text(
            os.path.join(self.args.reports, 'restored.txt'),
            ''.join(u + chr(10) for u in self.restored),
        )

    def count_fix_list(self):
        for r in self.rules:
            r['total'] = 0
        self.modernize_skips = {}
        skips = os.path.join(self.args.reports, 'modernize-skips.tsv')
        if os.path.isfile(skips):
            for line in common.read_text(skips, errors='strict').splitlines():
                n, total = line.split()
                self.modernize_skips[int(n)] = int(total)
        self.text_rules = [r for r in self.rules if 'find' in r]

        for r in self.rules:
            if 'restore' in r:  # done in the restore stage; count what arrived
                t = self.restore_target(r)
                r['total'] = int(
                    os.path.isfile(t) or os.path.isfile(os.path.splitext(t)[0] + '.mp4')
                )
            if 'skip' in r:  # applied by lib/modernize.py, which counted the files
                r['total'] = self.modernize_skips.get(r['line'], 0)
            if 'protect' in r:  # basic auth; the shell script adds the nginx rule
                r['total'] = int(
                    os.path.isfile(
                        os.path.join(self.root, r['protect'].strip('/'), 'index.html')
                    )
                )
            if 'allow' in r:  # lib/inventory.py reads it; count what it names
                pat = r['allow'].strip().strip('/')
                r['total'] = sum(
                    1
                    for d, _, fs in os.walk(self.root)
                    for n in fs
                    if fnmatch.fnmatch(rel_to_site(self, os.path.join(d, n)), pat)
                    or rel_to_site(self, os.path.join(d, n)).startswith(pat + '/')
                )
            if 'remove' in r:  # drop junk files/folders from the archive
                pat = r['remove'].rstrip('/')
                for d, dirs, files in os.walk(self.root, topdown=True):
                    for name in list(dirs) + files:
                        full = os.path.join(d, name)
                        if fnmatch.fnmatch(rel_to_site(self, full), pat):
                            if os.path.isdir(full):
                                shutil.rmtree(full)
                                dirs.remove(name)
                            else:
                                os.remove(full)
                            r['total'] += 1
        for f in list(self.all_files(('.html', '.css', '.js'))):
            apply_text_rules(self, f)

    # ------------------------------------------------------------------ 2+3. links
    def read_id_map(self):
        if self.args.idmap and os.path.isfile(self.args.idmap):
            for line in common.read_text(self.args.idmap, errors='strict').splitlines():
                parts = line.rstrip('\n').split('\t')
                if len(parts) == 2 and parts[0].isdigit():
                    self.idmap[parts[0]] = parts[1]

    def move_pages(self):
        # A page wget reached through a redirect is saved under the address it asked for,
        # not the one it got: entries/game (no slash) became entries/game.html, and an
        # old link to /people/jane-doe/ that WordPress redirected to
        # /speaker/jane-doe/ was saved as people/jane-doe/index.html. The real
        # address would 404, so move the page there. Old addresses that differ by more
        # than a trailing slash are listed in redirects.tsv for nginx.
        self.moved, self.redirects = {}, []
        wget_log = os.path.join(self.args.reports, 'wget.log')
        if os.path.isfile(wget_log):
            for line in common.read_text(wget_log, errors='replace').splitlines():
                lm = re.search(r' URL:(\S+) \[[^\]]*\] -> "(.*)" \[\d+\]$', line)
                if not lm:
                    continue
                final, saved = (
                    lm.group(1),
                    os.path.normpath(os.path.join(self.work, lm.group(2))),
                )
                rest = site_rest(final, self.host, self.sub)
                if (
                    rest is None
                    or '?' in final
                    or not final.endswith('/')
                    or not saved.endswith('.html')
                ):
                    continue
                p = urllib.parse.unquote(urllib.parse.urlsplit(rest).path).strip('/')
                want = (
                    os.path.join(self.root, p, 'index.html')
                    if p
                    else os.path.join(self.root, 'index.html')
                )
                if (
                    saved == want
                    or not os.path.isfile(saved)
                    or os.path.exists(want)
                    or rel_to_site(self, saved).startswith('..')
                ):
                    continue
                os.makedirs(os.path.dirname(want), exist_ok=True)
                os.rename(saved, want)
                self.moved[saved] = want
                old = rel_to_site(self, saved)
                old = (
                    old[: -len('index.html')]
                    if old.endswith('index.html')
                    else old[: -len('.html')] + '/'
                )
                if old.strip('/') != p:
                    self.redirects.append(
                        (self.sub + '/' + old, self.sub + '/' + (p + '/' if p else ''))
                    )
                self.log.append(
                    f'{rel_to_site(self, saved)} -> {rel_to_site(self, want)} (moved to its real address)'
                )

        self._page_dirs = None
        self.used = set()  # files pages (and stylesheets) actually load
        self.moved_from = {v: k for k, v in self.moved.items()}
        self.flash_count = 0

    def replace_flash_players(self):
        for f in list(self.all_files(('.html',))):
            text = common.read_text(f, errors='surrogateescape')
            new = A_TAG.sub(lambda mo: flash_link(self, mo), text)
            new = SWF_SCRIPT.sub(lambda mo: swfobject_player(self, mo), new)
            new = YT_OBJECT.sub(lambda mo: youtube_object(self, mo), new)
            if new != text:
                for nag in FLASH_NAG:
                    new = nag.sub('', new)
                common.write_text(f, new)
                self.log.append(
                    f'{rel_to_site(self, f)}: Flash video players replaced with native HTML'
                )

    def drop_lowsrc(self):
        for f in list(self.all_files(('.html',))):
            text = common.read_text(f, errors='surrogateescape')
            new = LOWSRC.sub('', text)
            if new != text:
                common.write_text(f, new)
                self.log.append(
                    f'{rel_to_site(self, f)}: dropped obsolete lowsrc= attributes'
                )

    def root_css_variables(self):
        for f in list(self.all_files(('.html', '.css'))):
            text = common.read_text(f, errors='surrogateescape')
            folder = posixpath.dirname(rel_to_site(self, f))
            new = CSSVAR_URL.sub(lambda m: cssvar_url(m, self.sub, folder), text)
            if new != text:
                common.write_text(f, new)
                self.log.append(
                    f'{rel_to_site(self, f)}: CSS-variable image addresses made root-relative'
                )

    def add_video_viewer(self):
        video_pages = [
            f
            for f in self.all_files(('.html',))
            if 'archive-video' in common.read_text(f, errors='surrogateescape')
        ]
        if not video_pages:
            return
        js_path = os.path.join(self.root, 'archive-video.js')
        common.write_text(js_path, VIDEO_JS)
        for f in video_pages:
            text = common.read_text(f, errors='surrogateescape')
            if 'archive-video.js' in text or '</head>' not in text:
                continue
            ref = os.path.relpath(js_path, os.path.dirname(f)).replace(os.sep, '/')
            text = text.replace(
                '</head>', f'<script src="{ref}" defer></script>\n</head>', 1
            )
            common.write_text(f, text)

    def repair_links(self):
        for f in list(self.all_files(('.html',))):
            process(self, f)

        # Stylesheets: only those a page (or another used stylesheet, via @import) loads.
        # Unused leftovers such as an old theme backup are not checked.
        done_css = set()
        while True:
            todo = [
                c
                for c in self.used
                if c.lower().endswith('.css')
                and c not in done_css
                and os.path.isfile(c)
            ]
            if not todo:
                break
            for c in todo:
                done_css.add(c)
                process(self, c)

    def rotate_photos(self):
        self.rotation_log = []
        for f in sorted(self.all_files(('.jpg', '.jpeg'))):
            m = re.search(
                r'(?:^|/)wp-content/uploads/((?:19|20)\d\d)/', rel_to_site(self, f)
            )
            if not m or int(m.group(1)) >= ROTATE_BEFORE:
                continue
            with open(f, 'rb') as fh:
                d = fh.read()
            found = orientation_at(d) if d[:2] == b'\xff\xd8' else None
            if not found or found[1] in (0, 1):
                continue
            at, value, order = found
            common.write_bytes(f, d[:at] + (1).to_bytes(2, order) + d[at + 2 :])
            self.rotation_log.append(
                f'{rel_to_site(self, f)}: rotation flag {value} cleared (uploaded {m.group(1)}, '
                f'when browsers did not obey it)'
            )

    def write_reports(self):
        os.makedirs(self.args.reports, exist_ok=True)

        self.write('missing.txt', sorted(self.missing))
        self.write('php-links.txt', sorted(self.php))
        self.write('fixes.txt', self.log)
        self.write('redirects.tsv', [f + chr(9) + t for f, t in self.redirects])
        site_lines = [
            f'{r["total"]:4d}x  line {r["line"]}: {r["why"]}'
            + ('' if r['total'] else '   <-- NO MATCH')
            for r in self.rules
        ]
        site_unused = sum(1 for r in self.rules if not r['total'])
        self.write('sitefixes.txt', site_lines)
        self.write('rotation.txt', self.rotation_log)
        print(f'FIXES={len(self.log)}')
        print(f'MISSING={len(self.missing)}')
        print(f'PHPLINKS={len(self.php)}')
        print(f'SITE_RULES={len(site_lines)}')
        print(f'SITE_UNUSED={site_unused}')
        print(f'FLASH={self.flash_count}')
        print(f'ROTATED={len(self.rotation_log)}')


def run(site, args):
    state = Run(site, args)
    state.restore_shortcodes()
    state.read_fix_list()
    if state.args.stage == 'restore':
        state.restore_files()
        state.finish_restore()
        return
    state.count_fix_list()
    state.read_id_map()
    state.move_pages()
    state.replace_flash_players()
    state.drop_lowsrc()
    state.root_css_variables()
    state.add_video_viewer()
    state.repair_links()
    state.rotate_photos()
    state.write_reports()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument(
        '--site', required=True, help='archive root for this path, e.g. WORK/2011'
    )
    ap.add_argument(
        '--sub', required=True, help='URL path without trailing slash, e.g. /2011'
    )
    ap.add_argument('--url', required=True, help='site URL, e.g. https://host/2011/')
    ap.add_argument(
        '--wp', required=True, help='WordPress install dir (source for missing files)'
    )
    ap.add_argument('--idmap', help='TSV of post ID and URL, for ?p= / ?page_id= links')
    ap.add_argument('--fixes', help='per-site fix list')
    ap.add_argument('--reports', required=True)
    ap.add_argument(
        '--stage',
        choices=('restore', 'fix'),
        default='fix',
        help='restore: put back lost shortcode content and files (right after the mirror); fix: everything else',
    )
    args = ap.parse_args(argv)
    site = common.Site(os.path.abspath(args.site), args.url, args.sub.rstrip('/'))
    try:
        run(site, args)
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
