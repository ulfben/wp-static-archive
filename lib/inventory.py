#!/usr/bin/env python3
"""lib/inventory.py: what files an archive publishes, and which need a person's
decision before it goes live.

  lib/inventory.py --site DIR --reports DIR [--fixes FILE] [--report-only]
  lib/inventory.py --site DIR --reports DIR --links-from INSTALL

Run by wp-static-archive after link repair, or by hand (or by
wp-static-archive inventory) on an existing archive with --report-only,
which changes nothing.

Every file in the archive (not .archive/) is put in one of three classes, by
its name, wherever it is and whether a page links to it or not: a database
dump in the uploads is as bad as one at the top, and a page linking to a
confidential document doesn't make it public.

  sensitive  database dumps, private keys, credentials, .env files:
             removed from the archive (unless the fix list allows the path)
  review     archives, office documents and spreadsheets, CSV, Keynote, and
             any name with backup, dump, export, private, secret, password,
             confidential or internal in it: kept, but deploy and the
             Wayback submission refuse the archive until the fix list
             allows or removes each one
  ordinary   everything else (pages, images, video, PDFs): kept; the
             unreferenced ones (no page or stylesheet links to them) are
             counted and listed, for information

The fix list decides, one rule per decision:

  why: the press kit was a public download
  allow: downloads/presskit.zip

  why: board minutes were never meant to be public
  remove: documents/board-minutes.docx

allow: is a glob like remove:, but name the file: "**/*.zip" would also
allow a database backup someone zips up later.

Symbolic links: the file copy (rsync -a, step 3c) keeps them as links, and
nginx would follow one wherever it points: notes.txt -> ../wp-config.php
would publish the configuration under a harmless name. --links-from runs
right after the copy and leaves no link in the archive. A link to a file
inside the install becomes a copy of that file, but only if the archive has
that file under its own name and it is an ordinary one (so not
wp-config.php, and not secrets.key behind photo.jpg); every other link is
left out, with the reason, in REPORTS/links.txt and links-left-out.txt, and
in inventory.txt.

Writes REPORTS/inventory.txt (everything, with suggested fix-list entries for
what still needs a decision), REPORTS/inventory-pending.txt and
REPORTS/inventory-excluded.txt (one path per line, for report.json and the
regression comparison), and prints INV_*=N lines for the calling script.
"""

import argparse
import fnmatch
import html
import os
import re
import shutil
import sys
import urllib.parse

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

SENSITIVE_NAME = re.compile(
    r'(^\.env(\..*)?$'  # .env, .env.production
    r'|\.(sql|sqlite3?|db|mdb|accdb|dump|bak)(\.(gz|bz2|xz|zip|7z))?$'
    r'|\.(pem|p12|pfx|jks|keystore|ppk|kdbx|ovpn|gpg|asc)$'
    r'|^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$'
    r'|^\.?htpasswd$|^wp-config|^credentials?\b|^secrets?\.(json|ya?ml|txt|ini)$)',
    re.I,
)
REVIEW_EXT = re.compile(
    r'\.(zip|rar|7z|tar|gz|tgz|bz2|xz|doc|docx|docm|xls|xlsx|xlsm|ppt|pptx|pps|ppsx'
    r'|odt|ods|odp|csv|rtf|key|numbers|pages|eml|msg|pst|vcf)$',
    re.I,
)
REVIEW_WORD = re.compile(
    r'backup|dump|export|private|secret|passw|confidential|intern(al)?\b', re.I
)
TEXT = ('.html', '.htm', '.css')
# Pages, styles, scripts and media: a word in their name says nothing.
PLAIN = re.compile(
    r'\.(html?|css|js|jpe?g|png|gif|webp|svg|ico|bmp|tiff?|mp4|m4v|webm|mov|ogv|mp3|m4a|ogg|wav'
    r'|woff2?|ttf|otf|eot)$|\.html@',
    re.I,
)
REF = re.compile(
    r"""(?:\b(?:href|src|data-src|data-full|poster|data|content|action)\s*=\s*(["'])(.*?)\1"""
    r"""|\bsrcset\s*=\s*(["'])(.*?)\3|url\(\s*(["']?)([^)"']*)\5\s*\))""",
    re.I | re.S,
)


# Known harmless despite the name: NextGEN Gallery keeps each photo's original
# as photo.jpg_backup, and sitemap plugins gzip their sitemaps.
HARMLESS = re.compile(
    r'\.(jpe?g|png|gif|webp|bmp)_backup$|^sitemap[^/]*\.xml\.gz$', re.I
)


def classify(rel):
    name = rel.rsplit('/', 1)[-1]
    if HARMLESS.search(name):
        return 'ordinary', ''
    if SENSITIVE_NAME.search(name):
        return 'sensitive', 'database dump, key or credentials by its name'
    if REVIEW_EXT.search(name):
        return 'review', 'archive or document: ' + name.rsplit('.', 1)[-1].lower()
    m = None if PLAIN.search(name) else REVIEW_WORD.search(rel)
    if m:
        return 'review', f'"{m.group(0).lower()}" in its path'
    return 'ordinary', ''


def parse_rules(path):
    """allow: and remove: globs from a fix list, with the line each rule starts on."""
    rules, cur = [], {}
    if not path or not os.path.isfile(path):
        return rules
    for n, line in enumerate(common.read_text(path, errors='replace').splitlines(), 1):
        if not line.strip():
            cur = {}
            continue
        cur.setdefault('line', n)
        m = re.match(r'^(allow|remove):\s?(.*)$', line)
        if m:
            rules.append(
                {
                    'kind': m.group(1),
                    'glob': m.group(2).strip().strip('/'),
                    'line': cur['line'],
                }
            )
    return rules


def matches(rel, pat):
    return (
        fnmatch.fnmatch(rel, pat)
        or fnmatch.fnmatch(rel, pat.replace('**/', ''))
        or rel.startswith(pat + '/')
    )


def files(site):
    out = []
    for d, dirs, names in os.walk(site):
        dirs[:] = sorted(x for x in dirs if not (d == site and x == '.archive'))
        for n in sorted(names):
            out.append(os.path.relpath(os.path.join(d, n), site).replace(os.sep, '/'))
    return out


def referenced(site, all_files):
    """Paths some page or stylesheet links to (relative or absolute to the site)."""
    present = set(all_files)
    found = set()
    for rel in all_files:
        if not rel.lower().endswith(TEXT) and '.html@' not in rel:
            continue
        text = common.read_text(os.path.join(site, rel), errors='replace')
        base = posix_dir(rel)
        for m in REF.finditer(text):
            vals = [m.group(2) or m.group(6) or '']
            if m.group(4):
                vals = [
                    v.strip().split()[0] for v in m.group(4).split(',') if v.strip()
                ]
            for v in vals:
                v = html.unescape(v).split('#')[0].split('?')[0].strip()
                if not v or re.match(r'[a-z][\w+.-]*:', v, re.I) or v.startswith('//'):
                    continue
                v = urllib.parse.unquote(v)
                cands = [os.path.normpath(os.path.join(base, v)).replace(os.sep, '/')]
                if v.startswith('/'):
                    # /2015/wp-content/x.jpg: try each tail, the site's path is unknown here
                    parts = v.strip('/').split('/')
                    cands += ['/'.join(parts[i:]) for i in range(len(parts))]
                for c in cands:
                    c = c.lstrip('./')
                    if c in present:
                        found.add(c)
                    elif (
                        c + 'index.html' in present
                        or c.rstrip('/') + '/index.html' in present
                    ):
                        found.add(c.rstrip('/') + '/index.html')
    return found


def resolve_links(site, wp, reports, hardlink=False):
    """Replace every symbolic link in the archive by a copy of its target, or
    leave it out (see the module's docstring). Returns (copied, left out)."""
    wp_real = os.path.realpath(wp)
    links = []
    for d, dirs, names in os.walk(site):  # never into linked folders
        links += [
            os.path.join(d, n)
            for n in dirs + names
            if os.path.islink(os.path.join(d, n))
        ]
    copied, left = [], []
    for p in sorted(links):
        rel = os.path.relpath(p, site).replace(os.sep, '/')
        target = os.path.realpath(os.path.join(wp, rel))
        trel = os.path.relpath(target, wp_real).replace(os.sep, '/')
        copy_of = os.path.join(site, trel)
        if os.path.commonpath([target, wp_real]) != wp_real:
            why = 'points outside the install'
        elif os.path.isdir(target):
            why = f'a link to the folder {trel}, which is archived under its own name'
        elif not os.path.isfile(copy_of) or os.path.islink(copy_of):
            why = f'points at {trel}, which the archive leaves out'
        elif classify(trel)[0] != 'ordinary':
            why = (
                f'points at {trel}, which is {classify(trel)[0]} ({classify(trel)[1]})'
            )
        else:
            why = None
        os.unlink(p)
        if why:
            left.append((rel, why))
            continue
        if hardlink:
            try:
                os.link(copy_of, p)
            except OSError:
                shutil.copy2(copy_of, p)
        else:
            shutil.copy2(copy_of, p)
        copied.append((rel, trel))
    os.makedirs(reports, exist_ok=True)
    with open(os.path.join(reports, 'links.txt'), 'w', encoding='utf-8') as fh:
        fh.writelines(f'{rel}\tcopy of {trel}\n' for rel, trel in copied)
        fh.writelines(f'{rel}\tleft out: {why}\n' for rel, why in left)
    with open(os.path.join(reports, 'links-left-out.txt'), 'w', encoding='utf-8') as fh:
        fh.writelines(f'{rel}\n' for rel, _ in left)
    return copied, left


def posix_dir(rel):
    return rel.rsplit('/', 1)[0] if '/' in rel else '.'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--site', required=True)
    ap.add_argument('--reports', required=True)
    ap.add_argument('--fixes')
    ap.add_argument(
        '--report-only',
        action='store_true',
        help='remove nothing (for existing archives)',
    )
    ap.add_argument(
        '--links-from',
        metavar='INSTALL',
        help='only replace or leave out the symbolic links the file copy kept',
    )
    a = ap.parse_args()
    site = os.path.abspath(a.site)
    if a.links_from:
        copied, left = resolve_links(
            site, a.links_from, a.reports, os.environ.get('COPY_MODE') == 'hardlink'
        )
        print(f'INV_LINKS_COPIED={len(copied)}')
        print(f'INV_LINKS_LEFT_OUT={len(left)}')
        return
    rules = parse_rules(a.fixes)
    allows = [r for r in rules if r['kind'] == 'allow']

    all_files = files(site)
    refs = referenced(site, all_files)
    rows = {'sensitive': [], 'review': [], 'ordinary': []}
    for rel in all_files:
        cls, why = classify(rel)
        rule = next((r for r in allows if matches(rel, r['glob'])), None)
        rows[cls].append((rel, why, rule, rel in refs))

    excluded = [r for r in rows['sensitive'] if not r[2]]
    if not a.report_only:
        for rel, *_ in excluded:
            os.remove(os.path.join(site, rel))
    pending = [r for r in rows['review'] if not r[2]]
    allowed = [r for r in rows['review'] + rows['sensitive'] if r[2]]
    unref = [
        r
        for r in rows['ordinary']
        if not r[3]
        and not r[0].lower().endswith(('.html', '.htm'))
        and '.html@' not in r[0]
    ]

    os.makedirs(a.reports, exist_ok=True)
    common.write_text(
        os.path.join(a.reports, 'inventory-pending.txt'),
        ''.join(f'{rel}\n' for rel, *_ in pending),
        errors='strict',
    )
    common.write_text(
        os.path.join(a.reports, 'inventory-excluded.txt'),
        ''.join(f'{rel}\n' for rel, *_ in excluded),
        errors='strict',
    )
    w = []
    w.append(
        f'files: {len(all_files)}, linked from no page or stylesheet: {len(unref)}'
    )
    w.append(
        f'sensitive, {"would be " if a.report_only else ""}left out: {len(excluded)}'
    )
    w += [
        f'  {rel}   ({why}{", linked from a page" if ref else ""})'
        for rel, why, _, ref in excluded
    ]
    w.append(
        f'need review: {len(rows["review"])} ({len(rows["review"]) - len(pending)} allowed by the fix list, '
        f'{len(pending)} awaiting a decision)'
    )
    w += [
        f'  ALLOWED  {rel}   (fix list line {rule["line"]})'
        for rel, _, rule, _ in allowed
    ]
    w += [
        f'  PENDING  {rel}   ({why}{", linked from a page" if ref else ", linked from no page"})'
        for rel, why, _, ref in pending
    ]
    if pending:
        w.append('')
        w.append('Suggested fix-list entries (one decision each; fill in why:):')
        for rel, why, _, ref in pending:
            w.append('')
            w.append(f'why: TODO ({why})')
            w.append(f'allow: {rel}' if ref else f'remove: {rel}')
    lp = os.path.join(a.reports, 'links.txt')
    links = (
        [
            line.split('\t', 1)
            for line in common.read_text(lp, errors='strict').splitlines()
        ]
        if os.path.isfile(lp)
        else []
    )
    links_left = [x for x in links if len(x) == 2 and x[1].startswith('left out')]
    if links:
        w.append('')
        w.append(
            f'symbolic links in the install: {len(links)}, {len(links_left)} left out'
        )
        w += [f'  {rel}   ({what})' for rel, what in links]
    w.append('')
    w.append(f'linked from no page or stylesheet ({len(unref)}):')
    w += [f'  {rel}' for rel, *_ in unref]
    common.write_text(
        os.path.join(a.reports, 'inventory.txt'), '\n'.join(w) + '\n', errors='strict'
    )

    print(f'INV_FILES={len(all_files)}')
    print(f'INV_UNREFERENCED={len(unref)}')
    print(f'INV_EXCLUDED={len(excluded)}')
    print(f'INV_ALLOWED={len(allowed)}')
    print(f'INV_PENDING={len(pending)}')
    print(f'INV_LINKS_LEFT_OUT={len(links_left)}')


if __name__ == '__main__':
    main()
