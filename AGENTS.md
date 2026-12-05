# Notes for AI agents

This file is for agents (and people) working **on** this tool or **with** it.
To archive a site, follow [docs/workflow.md](docs/workflow.md). It covers the
build, the reports, how to inspect pages and where each kind of fix belongs.
This file adds the rules for changing the tool itself.

## Safety rules

- **Never `deploy` unless told to.** `wp-static-archive build` only builds:
  it needs no sudo and changes nothing outside the output folder (and the list
  of sites). `deploy` rewrites nginx config and changes what the public sees:
  leave it to the person, or ask first. So is `restore`. `candidate` (a
  rebuild of a live site into a folder next to it) changes nothing the public
  sees, but it needs sudo for a temporary nginx route: ask first too.
  `list`, `compare`, `snapshot`, `inventory` and `verify` only read (a snapshot writes
  hard links into a new folder).
- **Never move, replace or edit a folder nginx serves.** A live archive is in
  `<archive>.builds/<time>/<path>`, the folder its block's `root` names (the
  list of sites records it). Publishing goes through a new folder and the
  reload (lib/build.sh `publish`), so new files never meet old rules; a folder
  swapped in under a running block serves them with the old block until the
  reload, protected pages included. Nor remove one nginx may still read: a
  retired build goes only when no worker is finishing under an older
  configuration (`prune_retired`).
- **"another wp-static-archive command is changing things on this host"**
  means someone (or a scheduled run) is building or deploying: wait for it.
  Never delete the lock file or point `WP_STATIC_ARCHIVE_LOCK` elsewhere to get
  past it.
- **Never delete or modify the WordPress install or its database.** The tool
  only reads them. The install is the rollback.
- **Never write through a hard link.** With `COPY_MODE=hardlink` the archive
  hard-links most files to the install (rsync `--link-dest`, step 3c), so writing to an archive file in
  place changes WordPress's copy too. Python code writes archive files only
  through `put()` (lib/fixup.py) or `save()` (lib/modernize.py), which unlink
  a linked file first. Shell steps use tools that replace the file (`sed -i`,
  `perl -pi`, `mv`), never `>` onto an existing archive file.
- **Never edit the output by hand.** The next build throws it away. A fix goes
  in a fix list, a theme CSS file or the code (see below).
- **Keep secrets out.** Password-protected pages are left out by default
  and archived behind basic auth only with `PROTECTED_CONTENT=archive`;
  never put a password in a fix list, a report or a commit.
- **Submitting to the Wayback Machine is publishing.** Run
  `wp-static-archive submit --dry-run` freely; a real run sends the person's
  pages to a public archive under their account: ask first. Never read,
  print or copy their archive.org keys.

## Layout

| Path | Role |
|---|---|
| `wp-static-archive` | The command (Python, a few lines): runs `lib/cli.py`. |
| `lib/cli.py` | The commands and their help (argparse). The overview in `OVERVIEW` is the man page: keep it in step with the commands (a test checks every command is in it). |
| `lib/sites.py` | The list of sites (`~/.config/wp-static-archive/sites`): read, write, short names, and `import-nginx`. |
| `lib/archives.py` | Commands on many sites: runs `lib/build.sh` for each (one sudo prompt, a log each), snapshot, compare, inventory, restore. |
| `lib/build.sh` | The build (bash): settings, pre-flight, mirror, copy, cleanup, calls the Python steps, stamps pages, writes nginx, live check, records the site in the list. Its flags (`--deploy`, `--candidate`) are internal; `lib/cli.py` calls it. The numbered comments (3a, 3b, ...) are the pipeline. |
| `VERSION` | The tool's version. |
| `lib/fixup.py` | `--stage restore`: re-renders content whose plugin is gone (via `lib/wp-helper.php`). Default stage: the fix list, then general link repair and the link check; writes most reports. |
| `lib/modernize.py` | Removes scripts that need WordPress or outside services and replaces them with native HTML/CSS; copies Google Fonts in; adds the photo viewer; adds theme CSS. Runs before link repair. Each transformation is a named rule in `RULES`, which a fix list can turn off (`skip:`). |
| `lib/viewer.js` | The `<dialog>` photo viewer, saved in each archive as `archive-lightbox.js`. No dependencies. |
| `lib/links.py` | Checks links to other sites, looks up Wayback Machine snapshots, and keeps, annotates or rewrites the links per `EXTERNAL_LINKS` and the per-host rules. Runs after link repair; writes `external.txt`. |
| `lib/report.py` | `.archive/report.json`, and the one deploy verdict: `report.py check` decides whether an archive may be published, for `deploy` (before anything is replaced) and `submit`. A missing or unknown report is never a pass. |
| `lib/ownsite.py` | Fetches the site's own pages with a rebuild's token, which a redirect to another host never carries. |
| `lib/inventory.py` | Classifies every archived file by name (left out: dumps, keys, credentials; held for review: archives, documents, "backup" names); `allow:`/`remove:` in the fix list decide. `deploy` and submit refuse while anything awaits review. |
| `lib/routes.py` | Writes `.archive/routes.json` (redirects, basic-auth paths, plain-permalink and pagination mapping, Flash links), which does not depend on the server, and generates the path's nginx block from an archive's `routes.json` (`block`; with `--kept`, the rules a kept block lacks), so publishing needs only the archive. |
| `lib/wp-helper.php` | Run with `wp eval-file`: public URLs, legacy shortcode renders, data for verify. Read-only. |
| `themes/<slug>.css` | CSS added to every page that loads `themes/<slug>/`. For what modern WordPress styles break in old themes. |
| `lib/verify.py` | `verify`: compares each archive (or with `--candidate`, its candidate) with its install: pages, text, files, disk. Read-only. |
| `lib/submit.py` | `submit`: submits live archives to the Wayback Machine's Save Page Now with the user's archive.org keys. Only `--dry-run` is read-only. Parses its own options; `lib/cli.py` hands them over. |
| `docs/` | `workflow.md` (how to archive a site), `fix-lists.md` (fix list format), `external-links.md`, `wayback.md`, `roadmap.md` (planned work; check items off as they land). |

Site-specific data never goes in this repository: settings and fix lists live
in `~/.config/wp-static-archive/`, caches in `~/.cache/wp-static-archive/`.

## Where a fix belongs

1. **One site's content** (a wrong link, a stray file, a page to protect): a
   fix list rule with a `why:`. See docs/fix-lists.md.
2. **One theme's styling**: `themes/<slug>.css`, with a comment saying what
   broke and why.
3. **Anything any site could have** (a plugin's dead script, a kind of broken
   link, a WordPress quirk): the code. Prefer a general rule over a special
   case, and describe the case in a comment in general terms. Never name a
   real site, person or server in code, comments or docs; use example.org.

## Scope until 1.0

Read "Until 1.0" in [docs/roadmap.md](docs/roadmap.md) before proposing or
starting work. In short: work is added only for a demonstrated defect, a
safety issue or a blocker to an existing acceptance criterion. Anything
else, however good, goes under "Later, only on demand" rather than into a
PR. When the implementation or a regression run shows the plan is wrong,
update the plan in the same PR. 1.0 doesn't require every WordPress to work.

## Rules for code changes

- **Idempotent.** Running modernize or fixup twice on the same archive must
  change nothing the second time. Test it: run the step again and check that
  it reports 0 changes.
- **Name new modernize rules.** A new transformation in `lib/modernize.py`
  is an entry in `RULES` with a stable name (fix lists refer to it), and a
  row in the table in docs/fix-lists.md.
- **Report every change.** Each change to a page is listed in a report in
  `.archive/` (`fixes.txt`, `modernize.txt`, ...), so a person can review it.
- **No new dependencies.** Python uses the standard library only (3.10+). The
  viewer is plain JavaScript. Archived pages must not load anything from other
  sites that the original did not need for its content.
- **Fail loudly, roll back.** `lib/build.sh` stops on any error (`set -euo
  pipefail`, `die`) and puts the previous nginx files back. Keep it that way.
- **Bump `VERSION`** (the `VERSION` file, date-based `YYYY.MM.DD`, with `.N` for a second
  release on the same day)
  whenever the output changes. Every archived page names the version that
  built it.

## Testing a change

First the test suite: `python3 -m unittest discover -s tests -t .` (offline,
standard library only, a few seconds; GitHub Actions runs it on every push
and pull request). It covers small fixture sites in `tests/fixtures/`, not
whole builds. A bug fix comes with a test or fixture that fails without it.
When a change alters the output on purpose, regenerate the expected pages
(`UPDATE_EXPECTED=1`, see the test's docstring) and check the diff.

`tests.test_modernize` covers the viewer, script cleanup, CSS, fonts and
widgets using a pre-seeded font cache. `tests.test_fixup` covers link repair,
fix-list reruns, Flash markup and guarded archive writes, including shortcode
restore with stubbed WordPress output. The Flash fixture supplies the MP4 that
the shell pipeline would have converted.

Regenerate both sets of expected files and review the diff:

```sh
UPDATE_EXPECTED=1 python3 -m unittest tests.test_fixup tests.test_modernize
```

For changes to the full pipeline, run `tests/e2e/run.sh` with Docker Compose.
The separate end-to-end workflow runs the same command on pull requests. It
runs WordPress at `http://example.org/2015/` with PHP-FPM, MariaDB and nginx
inside an isolated Compose network, goes live, and runs verify. It checks
protected-page authentication, the pre-mirror routing probe, a failed
publish leaving everything as it was, a page the candidate protects never
served open across `deploy --candidate` (requests in a loop), and crawl
termination with plain permalinks. The runner
removes its containers, volumes and locally built image when it exits.

The verifier unit tests cover bare e-mail addresses, bare domains, and
literal or percent-encoded spaces in file URLs. The Docker suite also
compares two builds of the same archive, checks that verify rejects a
missing page and truncated text, and tests nginx serving plain query
permalinks, hand-edited rules carried across rebuilds, and redirects seeded
in the Redirection table. It builds a candidate of an archived path while
checking that the public only ever gets the archive.

For changes that alter the output of real sites, check them on the server
against every live site: `wp-static-archive candidate --all` builds new copies
next to the live ones (sudo for the temporary route, nothing public changes),
and `compare --candidates` lists what a deploy would change, per site, with
diffs. Deploying them is the person's to run (`deploy`), and so is `restore`
from a `snapshot`. `compare --strict` exits 1 when a site lost a file or a
report list grew, for a script that must stop there.

Then on real archives, safely:

1. Make a throwaway copy of a built archive with hard links (`cp -al archive
   /tmp/test`). The guarded writes keep the original intact.
2. Run the changed step on the copy, e.g.
   `lib/modernize.py --site /tmp/test/2015 --sub /2015 --url https://example.org/2015/ --reports /tmp/test-reports`.
3. Diff against the original, serve the copy
   (`python3 -m http.server --bind 127.0.0.1`) and check the pages in a
   browser, console included.
4. Run the step again: it must report no changes.
5. For changes to the build: `bash -n lib/build.sh`, then a full
   `wp-static-archive build` into a new folder (`--output`) and a read of the
   summary and `.archive/report.json`.
