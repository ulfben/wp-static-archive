#!/usr/bin/env python3
"""lib/routes.py: what a web server must do for one archive beyond serving its
files, kept in one file that does not depend on the server.

  lib/routes.py write --out ROUTES.json --path /2015/ [--plain-permalinks]
                [--query-loop-pages] [--flash-to-mp4] [--redirection TSV]
                [--moved TSV] [--protect PATH ...]
  lib/routes.py nginx --routes ROUTES.json --htpasswd FILE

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

The file is written to .archive/routes.json in the archive. No timestamps:
an unchanged site gives the same file on every build.
"""
import argparse, json, re, sys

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


def nginx(a):
    r = json.load(open(a.routes, encoding='utf-8'))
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
              f'        auth_basic_user_file {a.htpasswd};\n'
              f'    }}' for p in r['protected']]
    # bytes, so no platform turns the newlines into anything else
    sys.stdout.buffer.write(''.join(piece + '\0' for piece in [query, redirection] + extra)
                            .encode('utf-8', 'surrogateescape'))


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
a = ap.parse_args()
write(a) if a.cmd == 'write' else nginx(a)
