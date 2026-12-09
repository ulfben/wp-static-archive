#!/usr/bin/env python3
"""lib/report.py: a build's .archive/report.json, and the one verdict on
whether an archive may be published.

  report.py write ARCHIVE    lib/build.sh, with the counts and settings in the
                             environment (C_<name>=<count>, STATUS, URL, ...)
  report.py check ARCHIVE [--url URL] [--install DIR]
                             exit 0 if ARCHIVE may be published (as an archive
                             of URL, built from DIR); 1 if not, and why; 2 if
                             it has no report this version can read
  report.py status ARCHIVE STATUS
                             set the status in its report (live, when a
                             promote publishes it); the rest stays
  report.py owner ARCHIVE URL
                             exit 0 if ARCHIVE is an archive of URL (so a build
                             of URL may replace it); 1 if not, saying whose

ARCHIVE is an archive folder (the one holding .archive/). Every command that
publishes asks `check` (or verdict()/load() from Python), so no second copy of
the rules can say "ready" where a deploy would refuse. A missing, unreadable or
unknown report is never a pass.
"""

import argparse
import json
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import TypedDict, cast

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

SCHEMA = 1  # bump when a field changes meaning or goes away; adding one is fine
TOOL = 'wp-static-archive'

# Counts worth a look before publishing, but no reason to refuse.
WARN = (
    ('missing', 'broken local links (missing.txt)'),
    ('php_links', 'links to PHP scripts (php-links.txt)'),
    ('wordpress_links_left', 'pages still naming wp-json, xmlrpc or feed'),
    ('unmarked_pages', 'HTML files without the archive note (unmarked.txt)'),
    ('protected_not_unlocked', 'protected pages not unlocked (protected.txt)'),
    ('flash_videos_failed', 'Flash videos not converted (videos.txt)'),
    ('shortcodes_failed', 'lost shortcodes not restored'),
    ('external_undecided', 'link hosts without a decision (external.txt)'),
    ('links_left_out', 'symbolic links in the install left out (links.txt)'),
    (
        'random_order',
        'shortcodes in random order, so rebuilds differ (random-order.txt)',
    ),
)


class Unusable(Exception):
    """No report this version can judge: missing, unreadable or unknown."""


class _StoredVerdict(TypedDict):
    review: list[str]


class Verdict(_StoredVerdict):
    ready: bool
    errors: list[str]
    warnings: list[str]


class _RequiredReportFields(TypedDict):
    tool: str
    schema_version: int
    counts: dict[str, int]
    deploy: _StoredVerdict


class ArchiveReport(_RequiredReportFields, total=False):
    url: str
    install: str
    status: str
    unused_fix_rules: list[str] | None


def verdict(
    counts: Mapping[str, int],
    unused_fix_rules: Sequence[str],
    pending_review: Iterable[str],
    allow_missing: bool = False,
) -> Verdict:
    """Whether a build may be published. errors: it is refused; review: a
    person must decide first (refused too); warnings: worth a look first."""
    errors, warnings = [], []
    unpublished = counts.get('unpublished', 0)
    if unpublished and not allow_missing:
        errors.append(f'{unpublished} published posts/pages missing (unpublished.txt)')
    for key, what in WARN:
        found = counts.get(key, 0)
        if found:
            warnings.append(f'{found} {what}')
    if unused_fix_rules:
        warnings.append(
            f'{len(unused_fix_rules)} fix rules matched nothing (sitefixes.txt)'
        )
    excluded = counts.get('files_excluded', 0)
    if excluded:
        warnings.append(
            f'{excluded} files left out as dumps, keys or credentials (inventory.txt)'
        )
    review = [
        f'{p}: allow: or remove: in the fix list (inventory.txt)'
        for p in pending_review
    ]
    return {
        'ready': not errors and not review,
        'errors': errors,
        'warnings': warnings,
        'review': review,
    }


def _string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def load(archive: str | os.PathLike[str]) -> ArchiveReport:
    """An archive's report.json, or Unusable saying why it can't be judged."""
    path = os.path.join(archive, '.archive', 'report.json')
    try:
        with open(path, encoding='utf-8') as fh:
            r = json.load(fh)
    except FileNotFoundError:
        raise Unusable(f'no report in {path}: build it again')
    except (OSError, ValueError) as e:
        raise Unusable(f'{path} cannot be read ({e})')
    if not isinstance(r, dict) or r.get('tool') != TOOL:
        raise Unusable(f'{path} is not a {TOOL} report')
    version = r.get('schema_version')
    if type(version) is not int or version != SCHEMA:
        raise Unusable(
            f'{path} has schema_version {r.get("schema_version")!r}; this version reads {SCHEMA}: '
            'build it again'
        )
    counts, deploy = r.get('counts'), r.get('deploy')
    if not isinstance(counts, dict) or not isinstance(deploy, dict):
        raise Unusable(f'{path} lacks its counts or deploy verdict')
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise Unusable(f'{path}: counts must contain non-negative integers')
    if not _string_list(deploy.get('review')):
        raise Unusable(f'{path}: deploy.review must be a list of strings')
    unused = r.get('unused_fix_rules')
    if unused is not None and not _string_list(unused):
        raise Unusable(f'{path}: unused_fix_rules must be a list of strings')
    for key in ('url', 'install', 'status'):
        if key in r and not isinstance(r[key], str):
            raise Unusable(f'{path}: {key} must be a string')
    # Preserve fields outside the publish check when set_status writes the report.
    return cast(ArchiveReport, r)


def owner(archive: str | os.PathLike[str]) -> str:
    """The site an archive folder belongs to, by its report's url (any schema:
    only the url is read), or Unusable."""
    path = os.path.join(archive, '.archive', 'report.json')
    try:
        with open(path, encoding='utf-8') as fh:
            r = json.load(fh)
    except FileNotFoundError:
        raise Unusable(
            f'{archive} has no .archive/report.json to say whose archive it is'
        )
    except (OSError, ValueError) as e:
        raise Unusable(f'{path} cannot be read ({e})')
    if isinstance(r, dict) and r.get('tool') == TOOL:
        url = r.get('url')
        if isinstance(url, str):
            return url
    raise Unusable(f'{path} does not name the site it is an archive of')


def pending_review(report: ArchiveReport) -> list[str]:
    """The files awaiting a decision, as the report lists them."""
    return [x.split(': allow: or remove:')[0] for x in report['deploy']['review']]


def judge(
    report: ArchiveReport,
    url: str | None = None,
    allow_missing: bool = False,
    install: str | None = None,
) -> Verdict:
    """The verdict on a loaded report, by today's rules (not the ones it was
    written with), and for the site at URL, built from INSTALL, if given."""
    v = verdict(
        report['counts'],
        report.get('unused_fix_rules') or [],
        pending_review(report),
        allow_missing,
    )
    if install is not None and report.get('install') != install:
        v['errors'].insert(
            0, f'it was built from {report.get("install")}, not {install}'
        )
        v['ready'] = False
    if url is not None and report.get('url') != url:
        v['errors'].insert(0, f'it is an archive of {report.get("url")}, not {url}')
        v['ready'] = False
    return v


def set_status(archive: str | os.PathLike[str], status: str) -> None:
    r = load(archive)
    r['status'] = status
    path = os.path.join(archive, '.archive', 'report.json')
    common.write_atomic(
        path, json.dumps(r, indent=2, ensure_ascii=False) + '\n', errors='strict'
    )


def write(archive: str | os.PathLike[str]) -> None:
    e = os.environ
    arch = os.path.join(archive, '.archive')

    def lines(name: str) -> list[str]:
        p = os.path.join(arch, name)
        if not os.path.isfile(p):
            return []
        with open(p, encoding='utf-8', errors='replace') as fh:
            return fh.read().splitlines()

    counts = {
        k[2:].lower(): int(v)
        for k, v in e.items()
        if k.upper().startswith('C_') and v.isdigit()
    }
    unused = [line.strip() for line in lines('sitefixes.txt') if 'NO MATCH' in line]
    report = {
        'schema_version': SCHEMA,
        'tool': TOOL,
        'version': e['VERSION'],
        'status': e['STATUS'],
        'url': e['URL'],
        'install': e['INSTALL'],
        'output': e['OUTPUT'],
        'fix_list': e['FIXES_FILE'] if os.path.isfile(e['FIXES_FILE']) else None,
        'copy_mode': e['COPY_MODE'],
        'protected_content': e['PROTECTED_CONTENT'],
        'deploy': verdict(
            counts, unused, lines('inventory-pending.txt'), bool(e.get('ALLOW_MISSING'))
        ),
        'counts': dict(sorted(counts.items())),
        'unpublished': lines('unpublished.txt'),
        'missing': lines('missing.txt'),
        'php_links': lines('php-links.txt'),
        'unused_fix_rules': unused,
        'reports': sorted(f for f in os.listdir(arch) if f != 'report.json'),
    }
    with open(os.path.join(arch, 'report.json'), 'w', encoding='utf-8') as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False)
        fh.write('\n')


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog='report.py', description=(__doc__ or '').split('\n\n')[0]
    )
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('write').add_argument('archive')
    c = sub.add_parser('check')
    c.add_argument('archive')
    c.add_argument('--url', help='the site it must be an archive of')
    c.add_argument('--install', help='the install it must be built from')
    st = sub.add_parser('status')
    st.add_argument('archive')
    st.add_argument('status')
    o = sub.add_parser(
        'owner',
        help='exit 0 if ARCHIVE is an archive of URL; else say whose, and exit 1',
    )
    o.add_argument('archive')
    o.add_argument('url')
    a = p.parse_args(argv)
    if a.cmd == 'write':
        write(a.archive)
        return 0
    if a.cmd == 'owner':
        try:
            url = owner(a.archive)
        except Unusable as e:
            print(e)
            return 1
        if url != a.url:
            print(f'{a.archive} is the archive of {url}, not {a.url}')
            return 1
        return 0
    try:
        if a.cmd == 'status':
            set_status(a.archive, a.status)
            return 0
        r = load(a.archive)
    except Unusable as e:
        print(e, file=sys.stderr)
        return 2
    v = judge(r, a.url, bool(os.environ.get('ALLOW_MISSING')), a.install)
    for x in v['errors']:
        print(f'  {x}')
    if v['review']:
        print(f'  {len(v["review"])} files need a decision before this is published:')
        for x in v['review']:
            print(f'    {x}')
    return 0 if v['ready'] else 1


if __name__ == '__main__':
    sys.exit(main())
