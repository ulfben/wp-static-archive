#!/usr/bin/env python3
"""lib/routes.py: what a web server must do for one archive beyond serving its
files, kept in one file that does not depend on the server.

  lib/routes.py write --out ROUTES.json --path /2015/ [--plain-permalinks]
                [--query-loop-pages] [--flash-to-mp4] [--redirection TSV]
                [--moved TSV] [--protect PATH ...]
  lib/routes.py nginx --routes ROUTES.json --htpasswd FILE
  lib/routes.py block --archive DIR --root ROOT --htpasswd FILE [--from WP]
                [--kept BLOCKFILE]

`write` collects, from what wp-static-archive found:
  schema_version         1; bumped when a field changes meaning or goes away
  deny                   what must never be served: "dotfiles" (any path part
                         starting with a dot, above all .archive/ with the build
                         reports, local paths and the fix list) and "php"
  plain_permalinks       /2015/?page_id=5 is a real page address, saved as
                         index.html@page_id=5.html
  query_loop_pagination  /news/?query-15-page=2 was saved as
                         news/index.html@query-15-page=2.html
  flash_to_mp4           old links to .flv/.f4v files go to the .mp4 that
                         replaced them
  redirects              from, to, code and source: "redirection" (the
                         Redirection plugin's plain URL redirects) or "moved"
                         (old addresses WordPress itself redirected)
  protected              paths behind the archive's login (basic auth)
and prints REDIRECTS=N and MOVED_REDIRECTS=N for the calling script.

Required for a faithful and safe copy: deny, plain_permalinks (the pages have
no other address), query_loop_pagination and protected. Compatibility only:
redirects and flash_to_mp4 keep old links working; without them the archive
is complete but some old addresses give 404.

`nginx` turns that file into the rules of the nginx block, printed as
NUL-terminated pieces: the plain-permalink rule, the Redirection rules, then
one piece per rule that a rebuild merges into a kept block. Another server's
configuration could be generated from the same file.

`block` prints the whole nginx block for an archive, from the archive alone
(DIR/.archive/routes.json, and the install named in its report.json unless
--from gives it), so publishing a build needs neither WordPress nor the run
that made it. ROOT is the block's `root`: the folder DIR is in, with the
URL path below it. With --kept, BLOCKFILE is the block nginx has now (hand
edits and all): it is printed as it is, with the rules it lacks added before
its closing brace.

The file is written to .archive/routes.json in the archive. No timestamps:
an unchanged site gives the same file on every build.
"""
import argparse, datetime, json, os, re, sys

ODD = re.compile(r'[\s;{}"]')     # would break out of an nginx directive


def read_tsv(path, fields):
    if not path:
        return []
    rows = []
    for line in open(path, encoding='utf-8', errors='surrogateescape'):
        cols = line.rstrip('\n').split('\t')
        if not cols[0]:
            continue                      # blank line from wp db query
        rows.append((cols + [''] * fields)[:fields])
    return rows


def write(a):
    redirects = []
    for frm, to, code in read_tsv(a.redirection, 3):
        if not frm.startswith(a.path) or ODD.search(frm) or ODD.search(to):
            print(f"warning: skipped redirect '{frm}' -> '{to}' (outside {a.path} or odd characters)",
                  file=sys.stderr)
            continue
        redirects.append({'from': frm, 'to': to,
                          'code': int(code) if re.fullmatch(r'30[1278]', code) else 301,
                          'source': 'redirection'})
    for frm, to in read_tsv(a.moved, 2):
        if ODD.search(frm) or ODD.search(to):
            continue
        redirects.append({'from': frm, 'to': to, 'code': 301, 'source': 'moved'})
    routes = {
        'schema_version': 1,
        'path': a.path,
        'deny': ['dotfiles', 'php'],
        'plain_permalinks': a.plain_permalinks,
        'query_loop_pagination': a.query_loop_pages,
        'flash_to_mp4': a.flash_to_mp4,
        'redirects': redirects,
        'protected': a.protect,
    }
    with open(a.out, 'w', encoding='utf-8') as fh:
        json.dump(routes, fh, indent=2, ensure_ascii=False)
        fh.write('\n')
    print(f'REDIRECTS={sum(r["source"] == "redirection" for r in redirects)}')
    print(f'MOVED_REDIRECTS={sum(r["source"] == "moved" for r in redirects)}')


def rules(r, htpasswd):
    """The nginx rules for routes r: the plain-permalink rule, the Redirection
    rules, and a list of the rules a rebuild merges into a kept block."""
    path = r['path']
    query = ''
    if r['plain_permalinks']:
        query = (f'\n    # Plain permalinks: /path/?page_id=5 was saved as index.html@page_id=5.html'
                 f'\n    location = {path} {{'
                 f'\n        try_files {path}index.html@$args.html {path}index.html =404;'
                 f'\n    }}')
    redirection = ''.join(f'\n    location = {x["from"]} {{ return {x["code"]} {x["to"]}; }}'
                          for x in r['redirects'] if x['source'] == 'redirection')
    if redirection:
        redirection = '\n    # Redirects carried over from the Redirection plugin' + redirection
    extra = []
    if r['query_loop_pagination']:
        extra.append('    # Query Loop pagination: /news/?query-15-page=2 was saved as '
                     'news/index.html@query-15-page=2.html\n'
                     '    if ($args ~ "^query-[0-9]+-page=[0-9]+$") '
                     '{ rewrite ^(.*/)$ $1index.html@$args.html last; }')
    extra += [f'    location = {x["from"]} {{ return 301 {x["to"]}; }}    # WordPress redirected this old address'
              for x in r['redirects'] if x['source'] == 'moved']
    if r['flash_to_mp4']:
        extra.append('    location ~* \\.(flv|f4v)$ {                # Flash video became .mp4\n'
                     '        if (!-f $request_filename) { rewrite ^(.*)\\.[^./]+$ $1.mp4 permanent; }\n'
                     '    }')
    extra += [f'    location ^~ {p} {{                       # behind the archive login\n'
              f'        auth_basic "Archive";\n'
              f'        auth_basic_user_file {htpasswd};\n'
              f'    }}' for p in r['protected']]
    return query, redirection, extra


def out(text):
    # bytes, so no platform turns the newlines into anything else
    sys.stdout.buffer.write(text.encode('utf-8', 'surrogateescape'))


def nginx(a):
    query, redirection, extra = rules(json.load(open(a.routes, encoding='utf-8')), a.htpasswd)
    out(''.join(piece + '\0' for piece in [query, redirection] + extra))


def new_block(r, root, htpasswd, wp):
    path = r['path']
    query, redirection, extra = rules(r, htpasswd)
    extra = ''.join('\n' + e for e in extra)
    return f'''# BEGIN static-archive {path}
# Static archive made by wp-static-archive on {datetime.date.today():%Y-%m-%d} from {wp}.
# Lines between BEGIN and END survive rebuilds, so hand edits here are kept.
location ^~ {path} {{
    root {root};
    index index.html;
    try_files $uri $uri/ =404;

    location ~ /\\.    {{ deny all; }}      # .archive/ holds the build logs
    location ~ \\.php$ {{ return 404; }}    # nothing executes in an archive
{query}{redirection}{extra}

    # To put a page behind a password: sudo htpasswd -c {htpasswd} <user>
    # location ^~ {path}some-page/ {{
    #     auth_basic "Archive";
    #     auth_basic_user_file {htpasswd};
    # }}
}}
# END static-archive {path}
'''


def uncommented(text):
    return '\n'.join(l for l in text.split('\n') if not re.match(r'\s*#', l))


def merged_block(r, kept, htpasswd):
    """The kept block with the rules it lacks (basic auth for protected pages,
    moved redirects, pagination, Flash links) added before its closing brace.
    A rule counts as there if its first real line, without its comment, is:
    rewording a comment never makes the same location appear twice (nginx -t
    would fail)."""
    have = uncommented(kept)
    add = ''
    for rule in rules(r, htpasswd)[2]:
        key = re.sub(r'\s*#[^"]*$', '', uncommented(rule).split('\n')[0]).lstrip()
        if key not in have:
            add += rule + '\n'
    lines = kept.split('\n')
    i = max(n for n, l in enumerate(lines) if l.strip() == '}')
    return '\n'.join(lines[:i]) + '\n' + add + '\n'.join(lines[i:])


def block(a):
    arch = os.path.join(a.archive, '.archive')
    try:
        r = json.load(open(os.path.join(arch, 'routes.json'), encoding='utf-8'))
    except (OSError, ValueError) as e:
        sys.exit(f'no nginx block: {arch}/routes.json cannot be read ({e})')
    if r.get('schema_version') != 1:
        sys.exit(f"no nginx block: {arch}/routes.json has schema_version {r.get('schema_version')!r}; "
                 'this version reads 1')
    if a.kept:
        kept = open(a.kept, encoding='utf-8', errors='surrogateescape').read()
        if not kept.endswith('\n'):
            kept += '\n'
        out(merged_block(r, kept, a.htpasswd))
        return
    wp = a.wp
    if not wp:
        try:
            wp = json.load(open(os.path.join(arch, 'report.json'), encoding='utf-8'))['install']
        except (OSError, ValueError, KeyError, TypeError) as e:
            sys.exit(f'no nginx block: {arch}/report.json does not name the install ({e})')
    out(new_block(r, a.root, a.htpasswd, wp))


ap = argparse.ArgumentParser()
sub = ap.add_subparsers(dest='cmd', required=True)
w = sub.add_parser('write')
w.add_argument('--out', required=True)
w.add_argument('--path', required=True, help='URL path of the archive, e.g. /2015/')
w.add_argument('--plain-permalinks', action='store_true')
w.add_argument('--query-loop-pages', action='store_true')
w.add_argument('--flash-to-mp4', action='store_true')
w.add_argument('--redirection', help='TSV: from, to, code (Redirection plugin)')
w.add_argument('--moved', help='TSV: from, to (addresses WordPress redirected)')
w.add_argument('--protect', nargs='*', default=[], help='paths behind basic auth')
n = sub.add_parser('nginx')
n.add_argument('--routes', required=True)
n.add_argument('--htpasswd', required=True)
b = sub.add_parser('block')
b.add_argument('--archive', required=True, help='the archive folder (the one holding .archive/)')
b.add_argument('--root', required=True, help="the block's root: the folder the URL path is in")
b.add_argument('--htpasswd', required=True)
b.add_argument('--from', dest='wp', help='the install, for the comment (default: from report.json)')
b.add_argument('--kept', metavar='BLOCKFILE', help='the block nginx has now, to keep with the missing rules added')
a = ap.parse_args()
{'write': write, 'nginx': nginx, 'block': block}[a.cmd](a)
