# Roadmap

Where the tool is going, and why. Check items off as they land on `main`; the
history of finished work is in git and the merged pull requests.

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

## Until 1.0

The tool is feature complete for 1.0; what is left is under "1.0" below.
Until it ships, the scope only shrinks.

- **New work needs a reason from this list:** a demonstrated defect (seen in
  a build, a regression run, a test or the code, not imagined), a safety
  issue (something private could be published, the install or the live
  archive could be damaged, the public could see WordPress), or something
  that blocks the release.
- **Everything else waits.** A desirable enhancement that serves none of
  those goes under "Later, only on demand", however small or tempting. That
  includes features a review suggests and ideas met while implementing.
- **1.0 doesn't mean every WordPress.** It means the sites archived so far
  and the e2e sites go through the whole cycle, and an install the tool
  can't handle is refused with a clear message or handled with a fix list.
  A quirk on a site someone is archiving is a defect; a plugin, theme or
  layout nobody has brought is not.

## Done

What the tool does now, phase by phase.

- **Phase 0, safety net.** A hard-linked `snapshot` of every live archive,
  `candidate` builds next to the live ones (the public keeps the archive
  while WordPress is crawled through a token-gated route), and `compare`
  against either.
- **Phase 1, safe defaults.** `build` only builds; publishing is `deploy`.
  The output folder can't overlap the install, and a folder that isn't this
  site's archive is never replaced. Protected pages are left out unless
  `PROTECTED_CONTENT=archive`. The file inventory leaves out dumps and keys
  and holds archives and documents for review. `COPY_MODE=hardlink|copy`.
  `.archive/` is never served.
- **Phase 2, reach.** `routes.json` describes what the server must do, and
  the nginx block is generated from it. WordPress at a domain root can be
  built (not deployed). A second e2e site on a block theme.
- **Phase 3, maintainability.** Named modernize rules a fix list can turn
  off; `report.json` and verify's JSON with schema versions; the same files
  from an unchanged site.
- **Phase 4, one command, one list of sites.** `wp-static-archive
  <command>` for everything, with `help`; the list of sites
  (`~/.config/wp-static-archive/sites`) instead of reading nginx; short
  names; `verify` and `submit` as commands.
- **Phase 4.5, the candidate is what gets published.** `deploy --candidate`
  publishes a checked candidate as it is, and `deploy` is build + the same
  publish. One deploy verdict. Each published build has a folder of its own
  and the nginx reload is the switch, so new files never meet old rules;
  builds nginx may still read are never moved or removed. The login rules
  for protected pages are enforced in hand-edited blocks; the live check
  asks nginx which build it serves. One lock, private candidates, no
  symbolic links in archives, no public WordPress during a rebuild,
  `restore` as one transaction.
- **Phase 5, browser checks.** `verify` checks that the content survived;
  `check` looks at the pages as a browser does, because the defects that
  cost the most time were visual or behavioural: a blank sidebar, a gallery
  off centre, a slider that stopped, a map blocked as mixed content, a
  script error after jQuery was dropped. Every page gets the cheap checks
  (console errors, failed and outside requests, broken images); a stable
  sample gets screenshots at desktop and phone width; the lightbox,
  slideshows and video players modernize adds are clicked through. With
  `--against live|wordpress` each sample page is shown next to the other
  source with what moved. Decisions that hold:
  - `check` is the only command with a dependency (Playwright and its
    Chromium). The build and every other command stay standard library
    only, and a test makes sure no other module mentions Playwright.
  - It is read-only, bounded (timeouts and a time budget per page, a few
    pages at a time; `networkidle` is never the finish line) and isolated
    (a fresh browser context; for unpublished content, outside requests are
    recorded but not sent; reports are `0700`).
  - A candidate or unpublished archive is served by a private nginx running
    the block a deploy would publish, so routing, auth and the `.archive/`
    denial behave as in production. A Python server that imitated nginx
    would drift from it.
  - Outside requests are sorted as docs/workflow.md asks a person to: an
    embed the visitor came for is information, other outside resources are
    for review, local breakage is an error (exit 1, like `verify`).
  - Layout differences are never pass/fail: some are the point (a dead
    countdown removed, a widget turned into a link). A person judges them.
- **Apache.** `routes.py apache` writes an `.htaccess` from the same routes
  file, and `check --server apache` tests it with a private Apache.
- **The code cleanup** ([#115](https://github.com/ulfben/wp-static-archive/issues/115)).
  Shared helpers in `lib/common.py`, modules with `main(argv)` that can be
  imported and tested, library code that raises, one `UsageError` mapped to
  exit status 2, long functions split into named stages, Ruff's import and
  error rules, and a `build.sh` that only runs wget, WP-CLI and the Python
  steps (no more Perl). Every step changed no behaviour, shown by CI and
  real sites built before and after with byte-identical output; the two
  deliberate behaviour changes (one rule for "the same host", exit status
  2 for every usage error) had PRs of their own.

## 1.0

- [x] Open bugs fixed.
- [x] **Retiring WordPress, documented.** docs/retiring.md, written for an
  agent to follow up to the removal, which stays the owner's: a last verify
  and check, what else names the install, which tables are the install's
  alone (databases are often shared: never drop the database), a backup of
  the install and its tables with the archive's checksums, a report, and
  only then removing WordPress. The tool deletes nothing itself. Followed on
  a copy of a production server whose shared database held every other
  year's tables: one site retired, the others untouched, then put back from
  the backup alone.
- [x] **The inventory, described as what it is:** a screen by file name and
  place, not a search for secrets in file contents. The README says so.
- [x] **One whole cycle on a real site,** as the acceptance test:
  candidate, verify, check, promote, restore, on a copy of a production
  server; then candidate, verify and promote on every site of the
  production server itself.
- [x] **The code cleaned up** (see Done).
- [ ] **Someone new.** Someone who has never seen the tool archives a site of
  their own from the README and docs/workflow.md alone, with us watching
  where they get stuck. Everyone who has used it so far knows how it works.

## Later, only on demand

Each needs a real site that wants it, and comes after 1.0.

- **Deploy WordPress at the domain root.** The archive's `location ^~ /`
  clashes with the site's own `location /`, which has to go first. But
  WordPress must still answer while the build mirrors it, and a rollback
  must leave the site served. Likely: route `/` to WordPress with a
  temporary token-gated route (as rebuilds already do), and treat that, not
  the bare site config, as the rollback state. Until then, `build` prints
  how to serve a root archive by hand.
- **Root installs with others below them.** Exclude the other installs'
  paths, and archives of other paths on the host, from the crawl, the file
  copy and link repair, so their links count as links to another site.
- Archiving installs the tool can't reach on the filesystem (no wp-cli).
- **Old links from elsewhere.** WordPress and the crawl list what the site
  knows; links from other sites may use older addresses: `?p=123`,
  `?page_id=`, a former permalink structure, a renamed slug. Two parts,
  in this order. Redirects for every post's ID and old slugs
  (`_wp_old_slug`), made from WordPress's own data, so they don't depend
  on how far back any log goes; a real site with broken `?p=` links makes
  this a defect, which can come before 1.0. Then `verify --logs FILE...`:
  read nginx or Apache access logs where they are, keep the site's paths
  from successful requests by real visitors, rank them by distinct
  visitors, and list those the archive doesn't answer, as fix-list
  redirect lines to review. It reports paths and counts only, never
  addresses or anything else from the logs.

## Not planned

Ideas that come up, and why the answer is no.

- A GUI or a WordPress admin plugin. The audience is whoever runs the
  server; safe defaults, clear refusals and good reports matter more.
- A plugin API for modernize rules. Named rules and fix-list switches cover
  the need.
- Servers other than nginx and Apache (Caddy, static hosts). `routes.json`
  is there for whoever needs one.
- A strict file allowlist. Galleries and files reached only through Flash,
  JavaScript or direct links are why the copy is broad; the inventory makes
  it visible and stops on anything suspicious.
- A review per file in folders with suspicious names (`private/`,
  `export/`): it brings back the false positives the inventory was tuned to
  avoid. If anything, one decision per folder.
