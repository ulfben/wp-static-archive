# Roadmap

Where the tool is going, and why. It started from an outside review of the
repository (structure, docs and code; no runs) and from what archiving the
first 18 sites taught us. Check items off as they land on `main`.

## Positioning

This is a toolkit for **retiring** WordPress installs, not a general
WordPress-to-static converter. It aims at permanent, verifiable, reproducible
archives of sites nobody edits any more. It does not aim at continuous
publishing of sites that are still maintained.

Every old site has its own quirks, and that is expected. What matters is what
a new quirk costs. In order of preference:

1. a per-site fix list rule,
2. theme CSS,
3. a general rule in the code, with a regression test,
4. never: hand edits to the output, or a rewrite of the tool.

The knowledge piled up in fix lists, theme CSS and modernize rules is the
project's real value. We don't promise to support every plugin. We do make the
next site cheap to adapt.

## What the review got right

- **Root installs are refused.** The URL check, the document-root logic and the
  rule that the output dir ends in the URL path all assume a sub-path
  (`/2015/`). Only nginx's path mapping needs that last one; archiving
  doesn't.
- **Step 3c copies by exclusion.** Every non-code file of the install is
  copied except a fixed list of paths and extensions. On an install you don't
  know, a stray backup archive, office document or key file would be
  published.
- **Protected pages are unlocked without asking**, and in a build-only run the
  plaintext sits in a folder with no basic auth around it.
- **Modernize ran as one fixed pipeline.** Turning off one step for one site
  meant editing Python.
- **Going live was the default**, the wrong way round for a new user.
- **The README overclaimed** what verify proves.

## Where we differ from the review

- **Hosting adapters aren't needed.** What is specific to nginx is small:
  redirects (`?p=N`, plain permalinks, the Redirection plugin), basic-auth
  paths and Query Loop pagination. Write them to a neutral file and generate
  the nginx block from it. Other servers then get a small generator when
  someone actually needs one.
- **No strict file allowlist.** Galleries and files reached only through Flash,
  JavaScript or direct links are why step 3c exists. Keep the copy broad, but
  make it visible and stop on anything suspicious.
- **Other people's sites aren't needed for "unrelated" tests.** WordPress's own
  Theme Unit Test data in a current block theme, at the domain root, gives a
  foreign site we can rebuild at will.
- **The review missed the most important step: a regression baseline on real
  data.** Root support, the file inventory and the new defaults touch every
  site. Rebuilding the whole real archive set and diffing it against the
  previous output makes those changes safe.
- **Non-technical users aren't the audience.** No GUI and no WordPress plugin.
  Safe defaults, clear pre-flight errors and good reports matter more.

## Plan

### Phase 0: Safety net

- [x] **Regression script.** `tests/regress/regress`: finds every live
  archive in the nginx snippets (no site names in the repo), takes a
  hard-linked snapshot, rebuilds each site with `--deploy`, and compares
  the result with the snapshot, ignoring version and date stamps.
- [x] **Compare before deploying.** `--candidate` rebuilds an archived path
  into a folder next to the live one. For the mirror, the path's nginx block
  gets a temporary route to WordPress that only requests with the run's
  token take; everyone else keeps the archive, and the block is put back
  exactly. Deploy rebuilds use the same route, so the public no longer sees
  the old WordPress while a path is rebuilt. `regress candidates` and
  `regress compare --candidates` do it for every archive.
- [x] **Baseline.** A snapshot of every live archive, taken before the
  changes since the first public version were deployed.

### Phase 1: Safe defaults

- [x] **Build by default, deploy on request.** `--deploy` runs the nginx steps;
  without it nothing outside the output folder changes. `--build-only` is
  still accepted.
- [x] **Safe output folder.** The output and the install are compared with
  symlinks and `..` resolved; the output can't be inside the install or hold
  it, and a non-empty folder without `.archive/` is never replaced.
- [x] **Build without nginx.** A build needs no matching nginx config and
  can write anywhere (`/tmp/out`); only `--deploy` needs the install and the
  output to follow nginx's `<root>/<path>` layout.
- [x] **Safer regression restore.** `restore` stages the snapshot before
  swapping folders (swapping back on failure) and puts the path's nginx
  block back as it was. `compare --strict` fails on a missing snapshot, a
  lost file or a report list that grew.
- [x] **Protected content is opt-in.** `PROTECTED_CONTENT=skip|archive`,
  default `skip`: the page keeps a note in place of the password box and the
  passwords are never read. `archive` unlocks the content and puts it behind
  basic auth, as before. Verify knows the difference. The files such a page
  links to (uploads) are as public as they were on the live site.
- [x] **File inventory.** `lib/inventory.py` after link repair: every file
  by its name, wherever it is and whether a page links to it: dumps, keys
  and credentials are left out; archives, office documents, CSV and names
  like "backup" are held for review; the rest is listed, unreferenced files
  counted. Permissive while building, conservative when publishing: the
  build completes, `--deploy` and the Wayback submission refuse until the
  fix list says `allow:` or `remove:` for each, verify reports them, and
  `regress compare` counts them. `regress inventory` runs it read-only over
  every live archive, for a one-time review with suggested fix-list lines.
- [x] **Copy mode.** `COPY_MODE=hardlink|copy`, defaulting to `copy`, for
  the uploads, converted videos and fix-list restores. Hard links save the
  disk on large archive sets, but they make "the install is never modified"
  depend on every later tool replacing files rather than writing through
  them. Large archive sets set `hardlink` in their config.
- [x] **Reports stay private.** `routes.json` lists `deny: dotfiles, php`;
  the build and the README say not to publish `.archive/` (local paths,
  the fix list) with any other server.

### Phase 2: Reach

- [x] **Neutral routes file.** Write redirects, basic-auth paths and pagination
  rules to `.archive/routes.json`; generate the nginx block from it.
- [x] **Build WordPress at the domain root.** An empty URL path: the mirror
  in a folder of its own, the output next to the install
  (`static-<folder>`), the fix list as `<host>/_root.txt`. Refused when
  other WordPress installs live below it or the host has other archives.
- [x] **A second e2e site.** WordPress at the root of `root.example.org` on
  a block theme, with generated content: blocks, nested and unlinked pages,
  a category, a tag and a comment. Built twice and compared. (Not the Theme
  Unit Test data: the e2e network has no internet access, so it would have
  to be stored in the repository along with its importer plugin.)
- [ ] **Deploy WordPress at the domain root.** The archive's `location ^~ /`
  clashes with the site's own `location /`, which has to go first. But
  WordPress must still answer while the build mirrors it, and a rollback
  must leave the site served. Likely: route `/` to WordPress with a
  temporary token-gated route (as rebuilds already do), and treat that, not
  the bare site config, as the rollback state.
- [ ] **Root installs with others below them.** Exclude the other installs'
  paths, and archives of other paths on the host, from the crawl, the file
  copy and link repair, so their links count as links to another site.

### Phase 3: Maintainability

- [x] **Named modernize rules.** Each step in `lib/modernize.py` is an entry
  in `RULES`. A fix list turns one off with `skip: <name>`, optionally for
  some `files:`; the skipped files are counted in `sitefixes.txt`.
- [x] **Machine-readable report.** `.archive/report.json`: the summary's
  counts under stable names, the lists a build is judged by, and a status
  (`built`, `refused`, `live`).
- [x] **Same files from an unchanged site.** NextGEN's random slideshow
  ids and caching plugins' timestamps are removed (`render-noise`).
  Random-order shortcodes can't be undone after the mirror, so each build
  lists them in `random-order.txt` with the address to edit, to fix at
  the source.
- [x] **Schema versions and a deploy verdict.** `schema_version` in
  `report.json` and `routes.json`; `report.json` `deploy` says whether
  `--deploy` would publish the build (`errors`), what to look at first
  (`warnings`) and what needs a person's decision (`review`). `routes.json`
  documents which rules are required and which only keep old links working.
- [x] **README wording and positioning.** A toolkit for retiring WordPress;
  verify "catches missing pages, text, comments and files" rather than
  proving nothing was lost.
- [x] **Verify writes JSON too.** The same idea as `report.json` for
  `wp-static-archive-verify`: `<host>_<path>.json` next to its text report.

### Phase 4: Browser checks

- [ ] **`wp-static-archive-check`**, optional, using Playwright. Per page:
  console errors, failed requests, requests to other hosts, missing images,
  desktop and mobile screenshots. Optionally compare with the live
  WordPress site before the first deploy. This turns the manual browser pass
  from finding defects into reviewing a list of them.

### Later, only on demand

- Generators for other servers (Apache, Caddy, static hosts) from the routes
  file.
- Archiving installs the tool can't reach on the filesystem (no wp-cli).

## Not planned

- A GUI or a WordPress admin plugin.
- A plugin API for modernize rules. Named rules and fix-list switches cover
  the need.
- A rewrite. The code is small enough to change step by step under the tests.
