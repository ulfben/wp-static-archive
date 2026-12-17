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
  `list`, `compare`, `snapshot`, `inventory`, `verify` and `links` only read (a snapshot writes
  hard links into a new folder; `links` writes only the link cache and its report).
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
  through `common.write_text()` (lib/common.py), which unlinks a linked file
  first. Shell steps use tools that replace the file (`sed -i`, `mv`), never
  `>` onto an existing archive file.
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
| `lib/archives.py` | Commands on many sites: runs `lib/build.sh` for each (one sudo prompt, a log each), snapshot, compare, inventory, restore (which publishes a snapshot the way a deploy does). |
| `lib/build.sh` | The build (bash): settings, pre-flight, mirror, copy, cleanup, calls the Python steps, stamps pages, then publishes: the build into a folder of its own (`<archive>.builds/<time>/<path>`), its block into the snippet, nginx -t, the reload, the live check (`publish`), removing builds nginx no longer reads (`prune_retired`), and the list of sites. Its flags (`--deploy`, `--candidate`, `--promote`, which publishes a candidate as it is) are internal; `lib/cli.py` calls it. The numbered comments (3a, 3b, ...) are the pipeline. |
| `VERSION` | The tool's version. |
| `lib/fixup.py` | `--stage restore`: re-renders content whose plugin is gone (via `lib/wp-helper.php`). Default stage: the fix list, then general link repair and the link check; writes most reports. |
| `lib/modernize.py` | Removes scripts that need WordPress or outside services and replaces them with native HTML/CSS; copies Google Fonts in; adds the photo viewer; adds theme CSS. Runs before link repair. Each transformation is a named rule in `RULES`, which a fix list can turn off (`skip:`). |
| `lib/clean.py` | The clean-up after the mirror, in named and tested rules: soft-404 image links, `@version` asset names and references, WordPress-only head tags and scripts, search forms, links into the site's own endpoints, the archive note, and the protected-page note. `build.sh` calls it for each rule. |
| `lib/mirror.py` | Checks on the finished mirror, returning counts and lists: pages that redirected to another site, links into this site's own endpoints, and published pages missing from the copy. |
| `lib/media.py` | `moov_first()`: whether an MP4's index (`moov`) comes before its data (`mdat`), for the Flash-video fast-start check. |
| `lib/viewer.js` | The `<dialog>` photo viewer, saved in each archive as `archive-lightbox.js`. No dependencies. |
| `lib/links.py` | Checks links to other sites, looks up Wayback Machine snapshots, and keeps, annotates or rewrites the links per `EXTERNAL_LINKS` and the per-host rules. Runs after link repair; writes `external.txt`. |
| `lib/report.py` | `.archive/report.json`, and the one deploy verdict: `report.py check` decides whether an archive may be published, for `deploy` (before anything is replaced) and `submit`. A missing or unknown report is never a pass. |
| `lib/ownsite.py` | Fetches the site's own pages with a rebuild's token, which a redirect to another host never carries. |
| `lib/inventory.py` | Classifies every archived file by name (left out: dumps, keys, credentials; held for review: archives, documents, "backup" names); `allow:`/`remove:` in the fix list decide. `deploy` and submit refuse while anything awaits review. |
| `lib/routes.py` | Writes `.archive/routes.json` (redirects, basic-auth paths, plain-permalink and pagination mapping, Flash links), which does not depend on the server, and generates the path's nginx block from an archive's `routes.json` (`block`; with `--kept`, the hand-edited block with the new root and the rules it lacks), so publishing needs only the archive. Each block answers `<path>.wp-static-archive-generation` with its build folder's name, for the live check. `exposed()` refuses a block that could serve a protected page without the login; it accepts only what it can tell is safe, and is not to grow into an nginx parser. |
| `lib/wp-helper.php` | Run with `wp eval-file`: public URLs, legacy shortcode renders, data for verify. Read-only. |
| `lib/wp.py` | WordPress's own output (`wp-cli` JSON) turned into the files `build.sh` reads: the random-order report and the protected pages' TSV. |
| `themes/<slug>.css` | CSS added to every page that loads `themes/<slug>/`. For what modern WordPress styles break in old themes. |
| `lib/serve.py` | Serves an archive (a candidate, a built one) with a private nginx: no root, a loopback port, the block a deploy would publish (`--kept` merges the hand-edited one), protected pages behind a login made for the run, everything it writes in a temporary folder removed afterwards. Read-only. For `check` (phase 5), and for a person: `lib/serve.py ARCHIVE` prints the address and serves until interrupted. |
| `lib/check.py` | What a browser sees (phase 5, becoming `check`): every page at desktop width (the front page, or the `--page`s given, also at phone width with screenshots), a few at a time, each in a fresh context; console errors, failed and outside requests, mixed content, images that didn't load, a screenshot. An archive is served with `lib/serve.py`, requests for the site's own address are answered by it, and outside requests are recorded but not sent; `--public` loads the pages from the public address instead. Outside requests are sorted: frames (embeds) are information, the rest for review. Reports in `~/.local/state/wp-static-archive/check/` (0700). The one script that needs Playwright: nothing else may import it. Read-only. |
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
  pipefail`, `die`) and puts the previous nginx files back. A build nginx may
  have served (the reload ran) stays where it is. Keep it that way.
- **One deploy verdict.** Whether an archive may be published is decided in
  `lib/report.py` only; never a second copy of the rules.
- **A narrow route to WordPress.** While a live site is rebuilt, the
  token-gated route lets only the crawl through: GET, HEAD and the one POST
  that unlocks protected pages (`wp-login.php?action=postpass`). Never widen
  it (no `wp-admin/`, `xmlrpc.php`, `wp-json/`).
- **Bump `VERSION`** (the `VERSION` file, date-based `YYYY.MM.DD`, with `.N` for a second
  release on the same day)
  whenever the output changes. Every archived page names the version that
  built it.

## Testing a change

Four layers, cheapest first. A bug fix comes with a test or fixture that
fails without it.

1. **Unit tests:** `python3 -m unittest discover -s tests -t .` (offline,
   standard library only, under a minute; GitHub Actions runs them on every
   push and pull request). Small fixture sites in `tests/fixtures/`, expected
   output in `tests/expected/`. `tests/test_promote.py` runs `lib/build.sh
   --promote` against stand-ins for nginx, `pgrep` and `curl` (POSIX only).
   When a change alters the output on purpose, regenerate the expected files
   and review the diff:

   ```sh
   UPDATE_EXPECTED=1 python3 -m unittest tests.test_fixup tests.test_modernize tests.test_links tests.test_routes
   ```

2. **End to end:** `tests/e2e/run.sh` with Docker Compose (the end-to-end
   workflow runs it on pull requests). Real WordPress, PHP-FPM, MariaDB and
   nginx in an isolated network: builds, deploys, candidates, promotes,
   protected pages, rollbacks and rebuilds, as `tests/e2e/scenarios.sh`
   describes. Needed for changes to the pipeline or to publishing.

3. **Real archives, safely**, for a changed step:
   1. Make a throwaway copy of a built archive with hard links (`cp -al
      archive /tmp/test`). The guarded writes keep the original intact.
   2. Run the changed step on the copy, e.g.
      `lib/modernize.py --site /tmp/test/2015 --sub /2015 --url https://example.org/2015/ --reports /tmp/test-reports`.
   3. Diff against the original, serve the copy as nginx will
      (`lib/serve.py /tmp/test/2015`; needs nginx, not root) and check the
      pages in a browser, console included.
   4. Run the step again: it must report no changes.
   5. For changes to the build: `bash -n lib/build.sh`, then a full
      `wp-static-archive build` into a new folder (`--output`) and a read of
      the summary and `.archive/report.json`.

4. **Every live site**, for changes that alter the output of real sites, on
   the server: `snapshot`, `candidate --all` (sudo for the temporary route;
   nothing public changes), `compare --candidates` (what a deploy would
   change, per site, with diffs; `--strict` exits 1 when a site lost a file
   or a report list grew), `verify --candidate`. Publishing them
   (`deploy --all --candidate`) and `restore` from the snapshot are the
   person's to run.
