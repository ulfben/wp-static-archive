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

The plan below is the scope of 1.0. Until it ships, the scope only shrinks.

- **New work needs a reason from this list:** a demonstrated defect (seen in
  a build, a regression run, a test or the code, not imagined), a safety
  issue (something private could be published, the install or the live
  archive could be damaged, the public could see WordPress), or something
  that blocks an acceptance criterion already in this plan ("Done when", the
  release checklist).
- **Everything else waits.** A desirable enhancement that serves none of
  those goes under "Later, only on demand", however small or tempting. That
  includes features a review suggests and ideas met while implementing.
- **Implementation and regression results decide the details.** The plan
  says what and why; when building it or a `compare` across the real
  archives shows a better way, or that a planned item isn't needed, change
  the plan to match, in the same PR as the code. No more planning rounds
  ahead of the code.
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
  publish. One deploy verdict (`lib/report.py`). Each published build has a
  folder of its own and the nginx reload is the switch, so new files never
  meet old rules; builds nginx may still read are never moved or removed.
  The login rules for protected pages are enforced in hand-edited blocks;
  the live check asks nginx which build it serves. One lock, private
  candidates, no symbolic links in archives, no public WordPress during a
  rebuild, `restore` as one transaction.

## Plan

### Phase 5: Browser checks

**Why.** `verify` checks that the content survived: pages, text, comments, files.
It can't see what a browser sees. The defects that took the most time on the
sites archived so far were all visual or behavioural: a sidebar that rendered blank,
a gallery that lost its centring, a slider that stopped advancing, a map that
was a blank box because the browser blocked an http frame, a script error
after jQuery was dropped. Today they are found by a person (or an agent)
opening pages one by one, at two widths, with the console open. That is the
slowest and least repeatable step of archiving a site.

**Where this ends.** One more command:

```
wp-static-archive check [SITE...] [--candidate] [--pages N|all] [--against live|wordpress]
```

The archive to check is chosen as `verify` and `inventory` choose it
(`archives_for` in `lib/cli.py`): SITE's archive, or with `--candidate` the
candidate next to it (`--dir DIR` for one elsewhere); `--against` names only the second
source to compare with. Three kinds of check, by cost:

- **Every page:** console errors, failed requests, requests to other hosts,
  images that didn't load, mixed content. Cheap enough to run on all.
- **A sample, with screenshots:** at a desktop and a phone width; with
  `--against`, the same pages from the second source side by side, and what
  differs in layout (the position and size of images, headings, links and
  paragraphs).
- **What the tool added:** the lightbox, slideshows, video players and
  galleries that modernize puts in are ours, so their behaviour can be
  tested where they appear: a click opens the image, next advances, the
  video plays.

The manual browser pass becomes a review of a list of findings and a folder
of screenshot pairs.

Decisions:

- **The one command with a dependency.** The tool is standard library only,
  and stays so: the build and every other command never import or need a
  browser. `check` uses Playwright (Python) with its Chromium, and says how
  to install them when they're missing. A server without them can run
  `check` from another machine against the public URLs.
- **Read-only.** It loads pages over HTTP, like a visitor; it writes only
  its own reports, under `~/.local/state/wp-static-archive/check/`
  (`<host>_<path>.json` and `.txt`, the screenshots in a folder next to them).
- **Which pages get screenshots.** A sample, the same rules
  docs/workflow.md gives a person: the front page, one of each template
  (post, page, category, tag, archive), the pages a build report names
  (fixes, modernize changes, protected), and a few more chosen by a stable
  hash of the URL, not at random, so two runs compare the same pages.
  `--pages N|all` sets the size of this sample only; the cheap checks
  always cover every page.
- **Bounded.** Old sites have stalled requests, endless animations and
  scripts that never settle, so "the network went quiet" (`networkidle`)
  isn't a finish line. Every page gets a navigation timeout and a time
  budget, after which what was seen so far is reported and the page marked
  as timed out; pages run a few at a time, never unbounded.
- **Isolated.** A fresh browser context per run, never a profile with
  anyone's logins in it. For a candidate or a built archive (content that
  isn't public yet), requests to other hosts are recorded but not sent: the
  report still lists them, but old scripts can't send private pages
  anywhere. Screenshots of protected pages are as private as the pages, so
  the check folder is the user's own (`0700`).
- **Served as nginx would.** A candidate, or a built archive nginx doesn't
  serve, is served for the run by a private nginx: no root, a loopback
  port, the path's own block. Plain permalinks, pagination, redirects,
  basic auth and the `.archive/` denial then behave as they will in
  production, which a plain static server can't do.
- **What to compare against.** `live`: the archive as served (the default
  for `--candidate`, to see what a deploy would change visually, next to
  `compare`'s file diff). `wordpress`: before the first deploy, the same
  pages from WordPress (the only time it still answers the public).
- **Not every outside request is a problem.** Sorted as docs/workflow.md
  asks a person to sort them: embedded content the visitor came to see (a
  frame: a video, a map) is information; anything else from elsewhere
  (scripts, styles, fonts, images, data) is for review, since the page may
  need it; an outside service that doesn't answer is a warning. (The
  external-links decisions are about links people follow, not about what a
  page loads, so there is nothing there to sort by.) Errors are what is
  broken in the archive itself: a missing local file, a script exception (exit 1, like `verify`).
- **No pass/fail on looks.** Layout differences are listed for a person to
  judge, since some are the point (a dead countdown removed, a widget
  turned into a link). Layout metrics only stay if they find things worth
  finding; screenshot pairs and errors come first.

Steps:

In this order, so every later step runs against a faithful server:

- [x] The private nginx for `--candidate` and built archives: `lib/serve.py`
  (`serve()` for `check`; run as a script, it serves an archive for a person
  until interrupted). nginx as the user, on a free loopback port, everything
  it writes in a `0700` temporary folder that goes with the run; the block a
  deploy would publish (the kept, hand-edited one merged when given), with
  protected pages behind a login made for the run. On Linux nginx dies with
  the run however it ends. Checked on every published archive with its kept
  block: the same status codes and front pages as production.
- [x] `lib/check.py`: one site, one page, both widths, in an isolated
  context: console, requests, images, screenshot; the JSON and text report.
  Pages given with `--page` (the front page by default); an archive is
  served privately, `--public URL` checks a live site. Requests for the
  site's own public address (absolute links, redirects) are answered by the
  private server, so a check never leaves the archive. An outside image
  that wasn't sent isn't a broken image. Script calls into the page are
  bounded too (a page that never yields times out). A test checks that no
  other script mentions Playwright. On the published archives' front pages,
  served privately: no errors once that last fix was in, the outside embeds
  and images listed as notes, 5–10 s a site.
- [x] Every page for the cheap checks, with timeouts, a time budget per page
  and a few pages at a time; outside requests sorted (see "Not every
  outside request" above). Every `.html` file outside `.archive/`, by the
  address the archive's links use, at desktop width; the front page also at
  phone width, with screenshots (the sample replaces it in the next step);
  `--page` checks only the pages given. Three at a time (`--jobs`), with
  asyncio; about 2.6 s a page and width with a screenshot. Stopped, it
  cleans up and writes no report.
- [x] The stable sample for screenshots: the front page, one page of each
  template the saved `<body>` classes name (post, page, category, tag,
  archive, a custom post type, a page template), the pages `fixes.txt`,
  `modernize.txt` and `protected.txt` name, then pages by SHA-256 of their
  URL; `--pages N|all` sets its size (default 12) and the cheap checks still
  cover every page. A theme that prints no body classes falls back to the
  permalink shape. Run twice on archives of different sizes, the sample was
  identical each time; an archive smaller than the sample is checked whole,
  and one of a few dozen pages takes a minute or two.
- [x] `--against`: the second source, and the layout comparison. `live`
  serves the registered live archive privately; `wordpress` reads the install
  the build's report names, and loads it as a visitor does, outside requests
  included (blocked, WordPress loses its outside fonts, which on one site made two
  thirds of the differences; sent, what was left were the archived-link
  markers and what moves with them). Each sample
  page is shown next to the same page from the second source (screenshots,
  both sides' errors) in `NAME.pairs.html`, with the images, headings, links
  and paragraphs whose box moved or resized; 2 px is rounding. A rewritten
  link or image address does not break a pair, and added or removed elements
  are listed before moved ones when a page has more differences than the
  listing limit. Measured: an archive against an unchanged live copy shows no
  differences; a site against its WordPress differs on every pair, mostly
  the archived-link marker, header navigation geometry and rows pushed down
  by what sits above them, and the pairs showed no page broken. A run takes
  one to a few minutes. Layout
  is information for a person to judge, and the second source's errors never
  change the exit status.
- [x] Behaviour tests for what modernize adds (lightbox, slideshow, video).
  After the screenshot, and only at the sample's widths, a page with the
  tool's own markers gets the smallest interaction that proves each still
  works: a photo link opens the viewer, next and previous step through its
  group and close closes it; a CSS crossfade has its N children and N
  `archive-fade-N` animations running, with their images loaded, without
  waiting out a 5 s slide; a native `<video>` reports loaded metadata; and a
  video link opens its dialog instead of navigating to the file. The second
  source of `--against` is never tested: WordPress has none of these
  components. A failure is one error with the page and the component, not a
  second one for a request already reported. About 0.5–2 s added per sample
  page and width.
- [x] `check` in the CLI and `help`; docs/workflow.md's "Look at the pages"
  uses it; a test on a fixture archive, skipped where Playwright isn't
  installed, and a GitHub Actions job of its own that installs Playwright
  and runs it, so it is skipped nowhere that matters. The CLI picks the
  archive as `verify` does (SITE's, `--candidate`, `--dir`), reads the
  site's kept nginx block and merges it into both private servers,
  defaults `--candidate` to `--against live` (`--against none` skips it),
  and exits 0 clean, 1 for errors, 2 for usage or an archive it cannot
  serve; `--public` remains for a machine without nginx. The browser job
  installs nginx, Playwright and Chromium, caches the browser, and makes
  a skipped browser test a failure (`WP_STATIC_ARCHIVE_REQUIRE_BROWSER=1`),
  so it is skipped nowhere that matters.

Done when, met: `check` on a freshly built site finds, without a person
opening a page, the kinds of defects listed under "Why", and nothing else in
the tool depends on a browser.

### Then: a first stable release

After phase 5, no new features until this is done:

- [x] Open bugs fixed.
- [x] **Retiring WordPress, documented.** The README's first line promises
  it, so it couldn't wait for demand. docs/retiring.md, no new code,
  written for an agent to follow up to the removal, which stays the owner's:
  a last verify and check, what else names the install, which tables are
  the install's alone (databases are often shared: never drop the
  database), a backup of the install and its
  tables with the archive's checksums, a report, and only then removing
  WordPress. Followed once on a copy of a production server, where a shared
  database held every other year's tables: one site retired, the others
  untouched, then put back from the backup alone. The tool deletes nothing
  itself.
- [x] **The inventory, described as what it is:** a screen by file name and
  place, not a search for secrets in file contents. A password in
  `notes.txt` or a dump renamed `photos.dat` gets through. The README says
  so.
- [x] **One whole cycle on a real site,** as the acceptance test:
  candidate, verify, check, promote, restore. Run on a copy of a production
  server, where restore put the site back as it was; then candidate,
  verify and promote on every site of the production server itself.
- [ ] **The code cleaned up** ([#115](https://github.com/ulfben/wp-static-archive/issues/115)).
  Shared helpers in `lib/common.py` instead of copies, modules that can be
  imported and tested, library code that raises instead of exiting, shorter
  functions, consistent style, and a `build.sh` that runs the steps while
  Python does the HTML work. Every step is one PR that changes no
  behaviour: CI, and real sites built before and after with byte-identical
  output. Two steps change behaviour on purpose, each in its own PR with a
  release-note line: one rule for "the same host" in every stage, and exit
  status 2 for every usage error. The steps and their order are in the
  issue.
- [ ] **Someone new.** Someone who has never seen the tool archives a site of
  their own from the README and docs/workflow.md alone, with us watching
  where they get stuck. Both test sites so far were made by people who know
  how the tool works.

### Later, only on demand

Each needs a real site that wants it, and after 1.0.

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
- Generators for other servers from the routes file. Apache is done:
  `lib/routes.py apache` writes an `.htaccess`, and `check --server apache`
  serves it with a private Apache. Caddy and static hosts are not planned.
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

- A GUI or a WordPress admin plugin. The audience is whoever runs the
  server; safe defaults, clear refusals and good reports matter more.
- A plugin API for modernize rules. Named rules and fix-list switches cover
  the need.
- A rewrite. The code is small enough to change step by step under the tests.
- A strict file allowlist. Galleries and files reached only through Flash,
  JavaScript or direct links are why the copy is broad; the inventory makes
  it visible and stops on anything suspicious.
- A review per file in folders with suspicious names (`private/`,
  `export/`): it brings back the false positives the inventory was tuned to
  avoid. If anything, one decision per folder.
- A Python server that reimplements nginx's routing for previews. It would
  drift from nginx; phase 5 serves candidates with a private nginx instead.
- An `export` command. An archive with `routes.json` is self-contained, and
  the retirement checklist covers the rest.
