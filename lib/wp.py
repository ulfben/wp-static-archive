#!/usr/bin/env python3
"""lib/wp.py: WordPress's own output (wp-cli JSON) turned into build files.

  wp.py random-order --out FILE   one JSON object per line on stdin: the
                                  shortcodes that order their items at random,
                                  formatted for .archive/random-order.txt;
                                  prints how many it wrote
  wp.py protected-tsv             a JSON array of posts on stdin: URL and
                                  password field, TAB-separated, for the
                                  password-protected pages stage

Both read what lib/wp-helper.php and `wp post list --format=json` print, so
build.sh carries no inline program for them.
"""

import argparse
import json
import sys
import urllib.parse


def random_order(lines, out):
    """Write the formatted report and return the 'edit:' line count."""
    count = 0
    with open(out, 'w', encoding='utf-8') as fh:
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            text = (
                '%(where)s  %(url)s\n    edit: %(edit)s\n    %(shortcode)s\n' % record
            )
            fh.write(text)
            count += sum(
                1 for item in text.splitlines() if item.startswith('    edit: ')
            )
    return count


def protected_tsv(source, out):
    """Write one URL and password per line, as the protected pages stage reads."""
    for post in json.load(source) or []:
        if 'post_password' in post:
            password = urllib.parse.urlencode({'post_password': post['post_password']})
        else:
            password = '-'
        print(post['url'] + '\t' + password, file=out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='command', required=True)
    r = sub.add_parser('random-order')
    r.add_argument('--out', required=True, help='the random-order report to write')
    sub.add_parser('protected-tsv')
    args = ap.parse_args(argv)
    if args.command == 'random-order':
        print(random_order(sys.stdin, args.out))
    else:
        protected_tsv(sys.stdin, sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
