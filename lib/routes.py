#!/usr/bin/env python3
"""lib/routes.py: what a web server must do for one archive beyond serving its
files, kept in one file that does not depend on the server.

  lib/routes.py write --out ROUTES.json --path /2015/ [--plain-permalinks]
                [--query-loop-pages] [--flash-to-mp4] [--redirection TSV]
                [--moved TSV] [--protect PATH ...]
  lib/routes.py nginx --routes ROUTES.json --htpasswd FILE
  lib/routes.py apache --routes ROUTES.json [--htpasswd FILE]
  lib/routes.py block --archive DIR --root ROOT --htpasswd FILE [--from WP]
                [--kept BLOCKFILE]
  lib/routes.py protected-count --routes ROUTES.json
                print how many paths are behind the archive's login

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
one piece per rule that a rebuild merges into a kept block.

`apache` turns the same file into an `.htaccess` for the archive's folder. It
needs Apache 2.4 with AllowOverride All, and the modules mod_rewrite,
mod_alias, mod_auth_basic, mod_authn_file and mod_authz_user. The output is
the whole file, byte for byte the same for the same routes.json. It uses only
what Apache's shared hosting usually allows; a rule it cannot express is
reported on stderr, and losing a required one exits non-zero.

`block` prints the whole nginx block for an archive, from the archive alone
(DIR/.archive/routes.json, and the install named in its report.json unless
--from gives it), so publishing a build needs neither WordPress nor the run
that made it. ROOT is the block's `root`: the folder DIR is in, with the
URL path below it. With --kept, BLOCKFILE is the block nginx has now (hand
edits and all): it is printed as it is, serving ROOT, with the rules it
lacks added before its closing brace; exit 2 if it would serve a protected
page without the login, or has no root of its own to change.

The file is written to .archive/routes.json in the archive. No timestamps:
an unchanged site gives the same file on every build.
"""

import argparse
import datetime
import json
import os
import re
import sys

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402
import report  # noqa: E402

ODD = re.compile(r'[\s;{}"]')  # would break out of an nginx directive


def read_tsv(path, fields):
    if not path:
        return []
    rows = []
    for line in open(path, encoding='utf-8', errors='surrogateescape'):
        cols = line.rstrip('\n').split('\t')
        if not cols[0]:
            continue  # blank line from wp db query
        rows.append((cols + [''] * fields)[:fields])
    return rows


def write(a):
    redirects = []
    for frm, to, code in read_tsv(a.redirection, 3):
        if not frm.startswith(a.path) or ODD.search(frm) or ODD.search(to):
            print(
                f"warning: skipped redirect '{frm}' -> '{to}' (outside {a.path} or odd characters)",
                file=sys.stderr,
            )
            continue
        redirects.append(
            {
                'from': frm,
                'to': to,
                'code': int(code) if re.fullmatch(r'30[1278]', code) else 301,
                'source': 'redirection',
            }
        )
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
        query = (
            f'\n    # Plain permalinks: /path/?page_id=5 was saved as index.html@page_id=5.html'
            f'\n    location = {path} {{'
            f'\n        try_files {path}index.html@$args.html {path}index.html =404;'
            f'\n    }}'
        )
    redirection = ''.join(
        f'\n    location = {x["from"]} {{ return {x["code"]} {x["to"]}; }}'
        for x in r['redirects']
        if x['source'] == 'redirection'
    )
    if redirection:
        redirection = (
            '\n    # Redirects carried over from the Redirection plugin' + redirection
        )
    extra = []
    if r['query_loop_pagination']:
        extra.append(
            '    # Query Loop pagination: /news/?query-15-page=2 was saved as '
            'news/index.html@query-15-page=2.html\n'
            '    if ($args ~ "^query-[0-9]+-page=[0-9]+$") '
            '{ rewrite ^(.*/)$ $1index.html@$args.html last; }'
        )
    extra += [
        f'    location = {x["from"]} {{ return 301 {x["to"]}; }}    # WordPress redirected this old address'
        for x in r['redirects']
        if x['source'] == 'moved'
    ]
    if r['flash_to_mp4']:
        extra.append(
            '    location ~* \\.(flv|f4v)$ {                # Flash video became .mp4\n'
            '        if (!-f $request_filename) { rewrite ^(.*)\\.[^./]+$ $1.mp4 permanent; }\n'
            '    }'
        )
    extra += [
        f'    location ^~ {p} {{                       # behind the archive login\n'
        f'        auth_basic "Archive";\n'
        f'        auth_basic_user_file {htpasswd};\n'
        f'    }}'
        for p in r['protected']
    ]
    return query, redirection, extra


def protected_count(a):
    with open(a.routes, encoding='utf-8') as fh:
        print(len(json.load(fh)['protected']))


def out(text):
    # bytes, so no platform turns the newlines into anything else
    sys.stdout.buffer.write(text.encode('utf-8', 'surrogateescape'))


def nginx(a):
    query, redirection, extra = rules(
        json.load(open(a.routes, encoding='utf-8')), a.htpasswd
    )
    out(''.join(piece + '\0' for piece in [query, redirection] + extra))


APACHE_HTPASSWD = '/etc/apache2/.htpasswd'  # where Debian and Ubuntu keep it


def apache_regex(path):
    """PATH as a PCRE for an Apache <If> or RedirectMatch, not a regex metacharacter."""
    return re.escape(path).replace('#', r'\#')


def apache_target(url):
    """URL as a RedirectMatch replacement: a literal $ is not a back-reference."""
    return url.replace('\\', '\\\\').replace('$', r'\$')


def apache_check(r):
    """Validate what the .htaccess cannot leave out; return the path, the
    protected paths and the redirects Apache can express."""
    path = r.get('path', '')
    if not isinstance(path, str) or not (path.startswith('/') and path.endswith('/')):
        raise common.UsageError(
            f'no .htaccess: path must start and end with /, not {path!r}'
        )
    deny = r.get('deny', [])
    if not isinstance(deny, list):
        raise common.UsageError('no .htaccess: deny must be a list')
    lost = [d for d in deny if d not in ('dotfiles', 'php')]
    missing = [d for d in ('dotfiles', 'php') if d not in deny]
    if lost:
        raise common.UsageError(
            'no .htaccess: cannot express required deny rule(s) '
            + ', '.join(map(str, lost))
        )
    if missing:
        raise common.UsageError(
            'no .htaccess: routes.json must deny ' + ' and '.join(missing) + ' too'
        )
    protected = r.get('protected', [])
    if not isinstance(protected, list):
        raise common.UsageError('no .htaccess: protected must be a list')
    for p in protected:
        if not isinstance(p, str) or not p.startswith(path) or '#' in p or '\\' in p:
            raise common.UsageError(
                f'no .htaccess: cannot express the required protected path {p!r}'
            )
    redirects, query_redirects = apache_redirects(r.get('redirects', []), path)
    return path, protected, redirects, query_redirects


def apache_redirects(items, path):
    """The redirects Apache can express, as (redirects, query_redirects); the
    rest are warned about and left out."""
    redirects = []
    query_redirects = []
    for x in items:
        try:
            frm, to, code = x['from'], x['to'], int(x['code'])
        except (KeyError, TypeError, ValueError):
            print(
                f'warning: skipped redirect {x!r} (missing from, to or code)',
                file=sys.stderr,
            )
            continue
        if code not in (301, 302, 307, 308):
            print(
                f'warning: skipped redirect {frm!r} -> {to!r} (Apache cannot redirect with {code})',
                file=sys.stderr,
            )
            continue
        if (
            not isinstance(frm, str)
            or not frm.startswith('/')
            or not isinstance(to, str)
        ):
            print(
                f'warning: skipped redirect {frm!r} -> {to!r} (not an absolute path)',
                file=sys.stderr,
            )
            continue
        if '?' in frm:
            target, query = frm.split('?', 1)
            if not target.startswith(path) or not query:
                print(
                    f'warning: skipped redirect {frm!r} -> {to!r} '
                    '(query outside the archive or empty)',
                    file=sys.stderr,
                )
                continue
            query_redirects.append((target[len(path) :], query, to, code))
        else:
            redirects.append((frm, to, code))
    return redirects, query_redirects


def apache_base(path):
    return [
        f'# BEGIN static-archive {path}',
        f'# Apache 2.4 rules for the archive served at {path}, made by wp-static-archive',
        '# from .archive/routes.json. Put this .htaccess in the archive folder.',
        '# Needs AllowOverride All and mod_rewrite, mod_alias, mod_auth_basic,',
        '# mod_authn_file and mod_authz_user.',
        '# A rebuild replaces everything between BEGIN and END.',
        '',
        'Options -Indexes',
        'DirectoryIndex index.html',
        '',
        'RewriteEngine On',
        '',
        '# Never serve dotfiles: .archive/ holds the build reports.',
        r'RewriteRule (^|/)\.(?!well-known/) - [F,L]',
        '',
        '# Nothing in an archive executes.',
        r'RewriteRule \.php$ - [R=404,L]',
    ]


def apache_query_redirects(query_redirects):
    lines = ['', '# Old addresses with a query, kept working.']
    for relative, query, to, code in query_redirects:
        lines += [
            f'RewriteCond %{{QUERY_STRING}} ^{re.escape(query)}$',
            f'RewriteRule ^{re.escape(relative)}$ {to} [R={code},QSD,L]',
        ]
    return lines


def apache_plain_permalinks(path):
    return [
        '',
        f'# Plain permalinks: {path}?page_id=5 was saved as index.html@page_id=5.html.',
        '# A query that matches no saved page falls through to index.html.',
        'RewriteCond %{QUERY_STRING} ^([A-Za-z0-9_.%=&+-]+)$',
        'RewriteCond %{REQUEST_FILENAME}/index.html@%1.html -f',
        'RewriteRule ^$ index.html@%1.html [L]',
    ]


def apache_loop_pagination():
    return [
        '',
        '# Query Loop pagination: news/?query-15-page=2 was saved as',
        '# news/index.html@query-15-page=2.html.',
        'RewriteCond %{QUERY_STRING} ^(query-[0-9]+-page=[0-9]+)$',
        'RewriteCond %{REQUEST_FILENAME}/index.html@%1.html -f',
        'RewriteRule ^(.*/)?$ $1index.html@%1.html [L]',
    ]


def apache_flash(path):
    return [
        '',
        '# Flash video became .mp4.',
        'RewriteCond %{REQUEST_FILENAME} !-f',
        rf'RewriteRule ^(.+)\.(flv|f4v)$ {path}$1.mp4 [R=301,L]',
    ]


def apache_moved_redirects(redirects):
    lines = ['', '# Old addresses, kept working.']
    lines += [
        f'RedirectMatch {code} ^{apache_regex(frm)}$ {apache_target(to)}'
        for frm, to, code in redirects
    ]
    return lines


def apache_login(protected, htpasswd):
    lines = [
        '',
        '# Protected pages: basic auth. Make the login with',
        f'# htpasswd -c {htpasswd} <user>',
    ]
    for p in protected:
        lines += [
            f'<If "%{{REQUEST_URI}} =~ m#^{apache_regex(p)}#">',
            '    AuthType Basic',
            '    AuthName "Archive"',
            '    AuthBasicProvider file',
            f'    AuthUserFile {htpasswd}',
            '    Require valid-user',
            '</If>',
        ]
    return lines


def apache_rules(r, htpasswd):
    """The whole .htaccess for routes r, or UsageError when a required rule is
    lost. Only what this file can express is written; optional rules that
    cannot be expressed are reported on stderr and left out."""
    path, protected, redirects, query_redirects = apache_check(r)
    lines = apache_base(path)
    if query_redirects:
        lines += apache_query_redirects(query_redirects)
    if r.get('plain_permalinks'):
        lines += apache_plain_permalinks(path)
    if r.get('query_loop_pagination'):
        lines += apache_loop_pagination()
    if r.get('flash_to_mp4'):
        lines += apache_flash(path)
    if redirects:
        lines += apache_moved_redirects(redirects)
    if protected:
        lines += apache_login(protected, htpasswd)
    lines += ['', f'# END static-archive {path}', '']
    return '\n'.join(lines)


def apache(a):
    try:
        r = json.loads(common.read_text(a.routes, errors='strict'))
    except (OSError, ValueError) as e:
        raise common.UsageError(
            f'no .htaccess: cannot read the routes file {a.routes} ({e})'
        ) from None
    out(apache_rules(r, a.htpasswd))


def new_block(r, root, htpasswd, wp):
    path = r['path']
    query, redirection, extra = rules(r, htpasswd)
    extra = ''.join('\n' + e for e in extra)
    return with_root(
        f"""# BEGIN static-archive {path}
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
""",
        root,
    )


def uncommented(text):
    return '\n'.join(line for line in text.split('\n') if not re.match(r'\s*#', line))


def code(line):
    """A line of nginx configuration without its comment (a # outside quotes)."""
    quote, i = None, 0
    while i < len(line):
        ch = line[i]
        if ch == '\\':
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = None
        elif ch in '"\'':
            quote = ch
        elif ch == '#':
            return line[:i]
        i += 1
    return line


class KeptBlock(Exception):
    """A kept block that can't be published as it is."""


LOCATION = re.compile(r'\s*location\s+(=|\^~|~\*?)?\s*([^\s{]+)\s*\{')

# Which build a block serves, for the live check: an exact location answering
# with the build folder's name (nginx's own answer, from the configuration
# that took the request; the archive's files are not touched). Its path is a
# dotfile, so it is never one of the archive's pages.
GENERATION = '.wp-static-archive-generation'


def generation_line(path, root):
    gen = os.path.basename(root.rstrip('/\\'))
    return (
        f'    location = {path}{GENERATION} {{ default_type text/plain; return 200 "{gen}"; }}'
        f'    # the build this block serves'
    )


def depths(lines):
    """For each line (comments removed), the brace depth before it."""
    before, depth = [], 0
    for c in lines:
        before.append(depth)
        depth += c.count('{') - c.count('}')
    return before + [depth]


def with_root(block, root):
    """The block with its own `root` (the first one in the archive's location,
    not in a location inside it) naming ROOT, and the line that says which
    build it serves naming ROOT's folder; the rest as it is."""
    lines = block.split('\n')
    codes = [code(line) for line in lines]
    before = depths(codes)
    top = next(
        (
            m
            for i, c in enumerate(codes)
            if before[i] == 0
            for m in [LOCATION.match(c)]
            if m
        ),
        None,
    )
    if not top:
        raise KeptBlock('it has no location of its own')
    keep = [
        i
        for i, c in enumerate(codes)
        if not (before[i] == 1 and GENERATION in c and LOCATION.match(c))
    ]
    lines = [lines[i] for i in keep]
    codes = [codes[i] for i in keep]
    before = depths(codes)
    for i, c in enumerate(codes):
        m = re.match(r'(\s*root\s+)[^;]+;', c)
        if m and before[i] == 1:
            lines[i] = m.group(1) + root + ';' + lines[i][m.end() :]
            at = i + 1
            while (
                at < len(lines)
                and before[at] == 1
                and re.match(r'\s*(index|try_files)\s', codes[at])
            ):
                at += 1
            lines.insert(at, generation_line(top.group(2), root))
            return '\n'.join(lines)
    raise KeptBlock('it has no root of its own, so which folder it serves is unclear')


def locations(block):
    """Each location in a block, outermost first: dict with line (its first
    line, without comments), mod (None, '=', '^~', '~', '~*'), path, own (its
    body without the blocks inside it: what applies to it unconditionally) and
    parent (the index of the location it is in, or None)."""
    codes = [code(line) for line in block.split('\n')]
    text = '\n'.join(codes)
    offsets, at = [], 0
    for c in codes:
        offsets.append(at)
        at += len(c) + 1
    found, open_ = [], []
    for i, c in enumerate(codes):
        m = LOCATION.match(c)
        if not m or m.group(2).startswith('@'):
            continue
        start = offsets[i] + c.index('{', m.start(2))
        depth, j = 0, start
        while j < len(text):
            depth += {'{': 1, '}': -1}.get(text[j], 0)
            if depth == 0:
                break
            j += 1
        body = text[start + 1 : j]
        own = body
        while True:
            flat = re.sub(r'\{[^{}]*\}', ';', own)
            if flat == own:
                break
            own = flat
        while open_ and found[open_[-1]]['end'] < start:
            open_.pop()
        found.append(
            {
                'line': c.strip(),
                'mod': m.group(1),
                'path': m.group(2),
                'own': own,
                'body': body,
                'end': j,
                'parent': open_[-1] if open_ else None,
            }
        )
        open_.append(len(found) - 1)
    return found


def location_auth(locs, k):
    """Whether location k has the archive login, inheriting it when the
    location has no auth_basic of its own."""
    values = [
        v.strip().strip('"\'')
        for v in re.findall(r'\bauth_basic\s+([^;]+);', locs[k]['own'])
    ]
    if values:
        return values[-1] != 'off'
    return locs[k]['parent'] is not None and location_auth(locs, locs[k]['parent'])


def location_guarded(locs, k):
    return location_auth(locs, k) or bool(
        re.search(r'(^|[;\s])(return\s|deny\s+all\s*;)', locs[k]['own'])
    )


def overlaps_path(path, protected):
    return any(path.startswith(p) or p.startswith(path) for p in protected)


def exposed_locations(locs, protected, whole):
    """Why the block's locations could serve a protected path open."""
    why = []
    for k, loc in enumerate(locs[1:], 1):
        if loc['mod'] in ('~', '~*'):
            if re.search(r"""\bauth_basic\s+(off|"off"|'off')\s*;""", loc['own']):
                why.append(f'{loc["line"]} (turns the login off)')
            continue
        if not overlaps_path(loc['path'], protected):
            continue
        if not location_guarded(locs, k):
            why.append(
                f'{loc["line"]} (no login of its own or to inherit, and no unconditional return or deny all)'
            )
        elif loc['mod'] is None and not whole:
            why.append(
                f'{loc["line"]} (needs ^~, or a regular-expression location can take its requests)'
            )
    if not whole:
        for p in protected:
            if not any(
                loc['parent'] == 0
                and loc['mod'] == '^~'
                and p.startswith(loc['path'])
                and location_guarded(locs, k)
                for k, loc in enumerate(locs)
            ):
                why.append(f'no ^~ location with the login for {p}')
    return why


def exposed_text(block, locs, protected):
    """Why the block's own rules could serve a protected path open."""
    why = []
    text = '\n'.join(code(line) for line in block.split('\n'))
    if re.search(r'\bsatisfy\s+any\s*;', text):
        why.append('satisfy any (an allow rule would skip the login)')
    for loc in locs[1:]:
        if re.search(r'(^|[;\s])(root|alias)\s', loc['own']):
            why.append(f'{loc["line"]} (serves from a folder of its own)')
        for t in re.findall(r'\btry_files\s+([^;]+);', loc['own']):
            if any(p.rstrip('/') in arg for arg in t.split()[:-1] for p in protected):
                why.append(f'{loc["line"]} (its try_files serves a protected path)')
    if re.search(r'\brewrite\s[^;]*\sbreak\s*;', text):
        why.append('rewrite ... break (serves another path from the same location)')
    return why


def exposed(block, protected):
    """Why the block could serve a protected path (or a page under it) without
    the archive's login: [] when it can't. Not an nginx parser, so it accepts
    only what it can tell is safe and refuses the rest, naming the location:

      - the archive's location is `^~ PATH`, so no other location of the site
        (a PHP regular expression, say) takes its requests;
      - unless the archive's location has a login of its own, each protected
        path is under a `^~` location in it that has the login;
      - every literal location for, inside or around a protected path has a
        login (its own, not one in a location inside it, nor in limit_except,
        nor turned off), or answers with an unconditional `return` or
        `deny all`; and has ^~ or =, so no regular expression takes its
        requests (unless the archive's location has the login, which they
        inherit);
      - no location turns the login off with a regular expression, no
        `satisfy any` (an allow rule would skip the login), no location of
        its own serves from another folder (root, alias), no try_files names
        a protected path, and no `rewrite ... break` serves another path."""
    if not protected:
        return []
    locs = locations(block)
    if not locs or locs[0]['parent'] is not None:
        return ['no location for the archive']
    why = []
    top = locs[0]
    if top['mod'] != '^~':
        why.append(
            f"{top['line']} (needs ^~, or the site's other locations can take its requests)"
        )
    whole = location_auth(locs, 0)
    why += exposed_locations(locs, protected, whole)
    why += exposed_text(block, locs, protected)
    return why


def merged_block(r, kept, htpasswd, root):
    """The kept block, serving ROOT, with the rules it lacks (basic auth for
    protected pages, moved redirects, pagination, Flash links) added before
    its closing brace. A rule counts as there if its first real line, without
    its comment, is: rewording a comment never makes the same location appear
    twice (nginx -t would fail). But a protected page must be behind the login,
    not only named: a block that could serve it open (see exposed) is refused
    (KeptBlock), since nginx -t passes it."""
    kept = with_root(kept, root)
    have = uncommented(kept)
    add = ''
    for rule in rules(r, htpasswd)[2]:
        key = re.sub(r'\s*#[^"]*$', '', uncommented(rule).split('\n')[0]).lstrip()
        if key not in have:
            add += rule + '\n'
    lines = kept.split('\n')
    i = max(n for n, line in enumerate(lines) if line.strip() == '}')
    merged = '\n'.join(lines[:i]) + '\n' + add + '\n'.join(lines[i:])
    why = exposed(merged, r['protected'])
    if why:
        raise KeptBlock(
            "it could serve a password-protected page without the archive's login: "
            + '; '.join(why)
            + '. Change the block by hand (the login on that location, '
            'or remove it), then publish again'
        )
    return merged


def load(archive):
    """An archive's routes.json, or Unusable saying why there is no block."""
    arch = os.path.join(archive, '.archive')
    try:
        with open(os.path.join(arch, 'routes.json'), encoding='utf-8') as fh:
            r = json.load(fh)
    except (OSError, ValueError) as e:
        raise report.Unusable(
            f'no nginx block: {arch}/routes.json cannot be read ({e})'
        ) from e
    if not isinstance(r, dict) or r.get('schema_version') != 1:
        raise report.Unusable(
            f'no nginx block: {arch}/routes.json has schema_version '
            f'{r.get("schema_version") if isinstance(r, dict) else None!r}; this version reads 1'
        )
    return r


def block(a):
    r = load(a.archive)
    if a.kept:
        kept = open(a.kept, encoding='utf-8', errors='surrogateescape').read()
        if not kept.endswith('\n'):
            kept += '\n'
        try:
            out(merged_block(r, kept, a.htpasswd, a.root))
        except KeptBlock as e:
            raise KeptBlock(
                f"the nginx block for {r['path']} can't be kept as it is: {e}"
            ) from e
        return
    wp = a.wp
    if not wp:
        try:
            wp = json.loads(
                common.read_text(
                    os.path.join(a.archive, '.archive', 'report.json'),
                    errors='strict',
                )
            )['install']
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise report.Unusable(
                f'no nginx block: {a.archive}/.archive/report.json does not name the install ({e})'
            ) from e
    out(new_block(r, a.root, a.htpasswd, wp))


def main(argv=None):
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
    p = sub.add_parser('apache')
    p.add_argument('--routes', required=True)
    p.add_argument('--htpasswd', default=APACHE_HTPASSWD)
    b = sub.add_parser('block')
    b.add_argument(
        '--archive',
        required=True,
        help='the archive folder (the one holding .archive/)',
    )
    b.add_argument(
        '--root', required=True, help="the block's root: the folder the URL path is in"
    )
    b.add_argument('--htpasswd', required=True)
    b.add_argument(
        '--from',
        dest='wp',
        help='the install, for the comment (default: from report.json)',
    )
    b.add_argument(
        '--kept',
        metavar='BLOCKFILE',
        help='the block nginx has now: kept, with the root and missing rules put in',
    )
    pc = sub.add_parser('protected-count')
    pc.add_argument('--routes', required=True)
    a = ap.parse_args(argv)
    try:
        {
            'write': write,
            'nginx': nginx,
            'apache': apache,
            'block': block,
            'protected-count': protected_count,
        }[a.cmd](a)
    except (common.UsageError, report.Unusable, KeptBlock) as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
