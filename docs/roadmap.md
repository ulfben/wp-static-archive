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

- [ ] **Regression script.** Rebuild every archived site without `--deploy`
  into a scratch tree, run `tests/e2e/compare-archives.py` against the live
  archives, and summarise the differences per site. Lives outside the repo,
  or in it with no site names (it reads a list of `url install` pairs).
- [ ] **Baseline.** Record the current output before Phase 1 changes land, so
  every later change can be diffed against it.

### Phase 1: Safe defaults

- [x] **Build by default, deploy on request.** `--deploy` runs the nginx steps;
  without it nothing outside the output folder changes. `--build-only` is
  still accepted.
- [ ] **Protected content is opt-in.** A setting such as
  `PROTECTED=archive|skip`. In a build without `--deploy`, unlocked pages go
  under a clearly marked folder, with a warning that the output must not be
  served by a server that isn't set up for it.
- [ ] **File inventory.** After step 3c, list every copied file that is neither
  an upload nor referenced by a page. Flag suspicious types and names
  (archives, office documents, `.env`, `*key*`, `*backup*`, database dumps)
  and stop until a fix list accepts or removes each one (`allow: path` /
  `remove: path`).
- [ ] **Copy mode.** `COPY_MODE=hardlink|copy`, defaulting to `copy`.
  Hard links save the disk on large archive sets, but they make "the install
  is never modified" depend on every later tool replacing files rather than
  writing through them. Large archive sets set `hardlink` in their config.

### Phase 2: Reach

- [x] **Neutral routes file.** Write redirects, basic-auth paths and pagination
  rules to `.archive/routes.json`; generate the nginx block from it.
- [ ] **WordPress at the domain root.** An empty URL path: document root and
  output-dir logic, the crawl's `--no-parent`, the snippet markers, the
  verify paths.
- [ ] **A second e2e site.** A current block theme with the Theme Unit Test
  data, at the domain root, built and verified next to the existing
  sub-path site.

### Phase 3: Maintainability

- [x] **Named modernize rules.** Each step in `lib/modernize.py` is an entry
  in `RULES`. A fix list turns one off with `skip: <name>`, optionally for
  some `files:`; the skipped files are counted in `sitefixes.txt`.
- [x] **Machine-readable report.** `.archive/report.json`: the summary's
  counts under stable names, the lists a build is judged by, and a status
  (`built`, `refused`, `live`).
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
