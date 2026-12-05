# Roadmap

Where the tool is going, and why. It started from an outside review of the
repository (structure, docs and code; no runs) and from what archiving the
first 18 sites taught us. A second review, after phase 4, led to phase 4.5.
Check items off as they land on `main`.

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

## The second review

A second outside review read `main` after phase 4 (code only, no runs). Its
main point: the candidate isn't yet a first-class artifact. You can build and
compare one, but you can't verify it, check it in a browser or publish it.
`deploy` builds again, so what goes live isn't what was reviewed. We checked
each claim against the code.

Right, and in phase 4.5:

- **The publication checks run after the swap.** On a rebuild the path's
  block still serves the archive folder, so the new build is public from the
  moment it is moved in until a check refuses it and the old one is moved
  back. The old block also lacks basic auth for pages that became protected,
  so newly unlocked pages are served without a password in that window.
  Seconds, but real.
- **A rebuild without a PHP backend falls back to public WordPress.**
  `candidate` refuses in the same case; `deploy` takes the block out.
- **Symlinks are copied as symlinks** (`rsync -a`) and nginx follows them. A
  `notes.txt` pointing at `wp-config.php` would get past the `*.php` exclude.
- **Restore swaps the folders before it knows the saved block passes
  `nginx -t`.** If it fails, the old block stays with the restored files.
- **No lock.** Two runs can both rewrite the same snippet or the list of
  sites; atomic writes prevent torn files, not lost updates.
- **`verify` and `inventory` take only live sites**, so neither helps before
  the first deploy or on a candidate.
- **The output check accepts any folder with `.archive/`**, not only this
  site's.

Where we differ:

- **No routing reimplementation for previews.** A Python server that
  interprets `routes.json` would be a second copy of nginx's behaviour,
  bound to drift from it. A private nginx (no root, a high loopback port,
  the build's own block) is faithful by construction. A plain Python server
  can come later for machines without nginx.
- **HTTP first, permissions second.** What matters most is whether a
  candidate folder can be reached over HTTP; test that. (We first rejected
  restrictive permissions outright. The review's reply was fair: `0700` on
  the candidate's top folder alone is cheap, leaves the files inside and
  their hard links alone, and keeps other local users out of unlocked pages
  and files pending review. It is in phase 4.5.)
- **No review per file in suspicious folders.** Flagging every image under
  `private/` or `export/` brings back the false positives the inventory was
  tuned to avoid. If anything, one decision per folder.
- **The token on redirects: limit what it opens, not where it goes.** Drop
  it on a host change in `fixup.py`; wget's side can wait. (We first called
  a leak harmless because the old WordPress "was public before". The review
  pointed out that an install withdrawn years ago may be withdrawn for a
  reason, and that the route reaches every PHP endpoint, not only pages.
  So the route itself gets narrower in phase 4.5: what a crawl needs, no
  more.)
- **No `export` command.** An archive with `routes.json` is already
  self-contained; export is little more than `rsync --exclude=.archive`
  plus checksums. A documented checklist for retiring WordPress is worth
  more (before the first stable release).

The same reviewer then read this plan and approved it, with details now in
phases 4.5 and 5: promotion must never serve new files under old access
rules; one implementation of the deploy verdict; what hard links mean for a
candidate's isolation; bounded, isolated browser runs with a CI job that
really runs them; and the retirement checklist before the release, since
retiring WordPress is what the tool is for.

## Plan

### Phase 0: Safety net

- [x] **Regression script.** `tests/regress/regress` (now the commands of
  `wp-static-archive`, phase 4): finds every live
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

Two items moved to "Later, only on demand" under the rule above (deploying
a root install, root installs with others below them): root builds work,
and both are refused with a clear message today.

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

### Phase 4: One command, one list of sites

**Why.** The tool grew two front doors. `wp-static-archive [--deploy |
--candidate] <url> <install> [output]` handles one site;
`tests/regress/regress` handles every archived site at once and has become
the everyday way to deploy (`regress rebuild`), not a test. It is hidden under
`tests/`, its name describes what it was first written for, and it finds the
sites by reading nginx's config, so even read-only commands (`list`,
`compare`, `inventory`) need nginx. The tool has no record of its own of
which sites it archived, or from which install. There are no outside users
yet, so this is the moment to change the interface without aliases.

**Where this ends.** One command, `wp-static-archive <command>`, where the
first word is always a command, never a guessed site address:

```
wp-static-archive build https://example.org/2015/ --install /srv/example.org/public_html/2015
wp-static-archive build 2015 --output /tmp/out     # a known site: by its short name
wp-static-archive deploy 2015                       # build and serve (first time or again)
wp-static-archive deploy --all
wp-static-archive candidate 2019 --dir ~/cands      # build next to the live one, compare first
wp-static-archive compare --candidates --dir ~/cands
wp-static-archive snapshot ~/snaps/2026-12-06
wp-static-archive compare --snapshot ~/snaps/2026-12-06 [--strict]
wp-static-archive restore 2018 --snapshot ~/snaps/2026-12-06
wp-static-archive list | inventory [SITE ...]
wp-static-archive import-nginx                      # once: archives deployed before the list existed
wp-static-archive help [command]                    # and --version
```

Decisions:

- **A list of sites.** `CONFIG_DIR/sites`: one tab-separated line per site
  (URL, install, archive folder, `built` or `live`), written by every
  successful build and deploy. Plain text: read it, or delete a line to
  forget a site. `report.json` also records the install. Commands that only
  read files need no web server; only `deploy`, `candidate` and `restore`
  touch nginx.
- **Short names.** A SITE is its URL, `host/path`, or just the path (`2018`,
  `gga09`), or the host for a root install, if exactly one site matches.
  Ambiguous or unknown names are refused with the candidates listed.
- **Options, not positions.** Only SITE is positional; the install, the
  output and the folders are named options. A SITE that isn't in the list
  yet needs `--install`.
- **Read-only commands default to every site; commands that change
  something** (`deploy`, `candidate`) need SITEs or `--all`; `restore` takes
  exactly one.
- **One parser.** `wp-static-archive` becomes a small Python program
  (argparse: subcommands, `help`, "did you mean"). The bash build moves to
  `lib/build.sh` unchanged in what it does; its flags are internal now.
  `VERSION` moves to its own file so both can read it.
- **No aliases.** The old form and `tests/regress/regress` are removed in the
  same change. Snapshot folders on a server keep whatever names they have.

Steps (PR A unless noted):

- [x] The list of sites (`lib/sites.py`): read, write, resolve names;
  `import-nginx`; recorded by `lib/build.sh` on success.
- [x] `lib/build.sh` and the `VERSION` file; `wp-static-archive` is the CLI
  (`lib/cli.py`) with `build`, `deploy`, `candidate`.
- [x] The former regress commands as commands of the CLI (`lib/archives.py`):
  `list`, `snapshot`, `compare`, `inventory`, `restore`, finding sites
  through the list.
- [x] `help`, `help <command>`, `--version`; a test that every command is in
  the help.
- [x] Tests moved (unit tests for names, the list, the CLI; e2e scenarios on
  the new commands); README, workflow.md, AGENTS.md and CONTRIBUTING.md
  rewritten around the two kinds of command: first contact (`build URL
  --install`) and sites the tool knows (everything else).
- [x] On the server after merge: `import-nginx` found all 18 archives;
  `list`, a candidate and compare of one site (no changes), and a deploy of
  it with the new commands.
- [x] PR B: `wp-static-archive-verify` and `wp-static-archive-submit` become
  `verify` and `submit`, finding sites through the same list. `verify` over
  all 18 sites: 0 problems.

Done when: one executable, every server task from `help`, nothing under
`tests/` that a person runs to operate a server, and nginx read only by the
commands that change it (and once by `import-nginx`). `submit` also reads a
site's nginx block, if there is one, for logins added by hand: a capture
can't be taken back, so it stays on the safe side.

### Phase 4.5: The candidate is what gets published

**Why.** `deploy` builds the site again rather than publishing the candidate
that was compared. Galleries in random order, caching plugins, outside links
and files that changed on disk mean the two can differ, and phase 5 will put
more time into reviewing a candidate. Deploy also moves the new build into
the served folder before it checks it (see "The second review"). Both are
fixed by one change: every deploy builds a candidate, checks it, and only then
promotes it. The checks then run before anything is public by construction,
not by keeping lines in the right order.

**Where this ends.**

```
wp-static-archive deploy 2019                 # candidate, checks, promote: as today, but safe
wp-static-archive candidate 2019              # build next to the live archive
wp-static-archive verify 2019 --candidate     # the candidate against WordPress
wp-static-archive deploy 2019 --candidate     # publish that candidate as it is, no rebuild
```

Decisions:

- **Promote, don't rebuild.** `deploy --candidate` checks the candidate's
  `report.json` (its site, its deploy verdict, built from the same install),
  writes the path's block from its `routes.json`, and switches nginx to it.
  The nginx block is generated from the archive, not by the build that made
  it, so a promote needs no WordPress. A missing `report.json`, one that
  doesn't parse, or one with a `schema_version` the tool doesn't know is a
  refusal, never a pass.
- **New files never meet old rules.** The rule: no request gets the new
  build's content under looser access rules than the new build needs. A
  folder swap followed by a reload breaks it: between the two, old workers
  serve the new files with the old block, so a page that just became
  protected is served without a password. So a promote doesn't swap folders
  under a running block. Each published build keeps a folder of its own,
  the new block names that folder, and the reload is the switch: old
  workers finish on old files with old rules, new workers start on new
  files with new rules. The previous folder stays until no old worker is
  left, which also makes going back one deploy a reload. (This changes
  where a live archive lives on disk; the list of sites records it.)
- **One deploy verdict.** One function decides whether a build may be
  published, and everything asks it: the build's `report.json`, `deploy`,
  promote, `submit`. No second copy of the rules that could drift and say
  "ready" where deploy would refuse.
- **A refused deploy publishes nothing.** It leaves the build as a candidate
  to look at, and the live archive and nginx as they were.
- **Candidates are private.** A candidate's top folder is `0700` until it is
  promoted (the files inside, and their hard links, are left alone), so
  other local users can't read unlocked pages or files pending review. It
  is opened for nginx only when the block that serves it is written. And
  no HTTP route reaches it: tested.
- **No public WordPress.** A rebuild whose PHP backend can't be found is
  refused, as a candidate already is. The old behaviour (take the block out
  for the build) only with an explicit setting, for a site that has no other
  way to be rebuilt.
- **A narrow token route.** The temporary route lets the crawl through and
  nothing else: GET and HEAD, plus the one POST the crawl makes
  (`wp-login.php?action=postpass`, to unlock protected pages with
  `PROTECTED_CONTENT=archive`); no `wp-admin/`, `xmlrpc.php` or `wp-json/`.
- **One lock.** Every command that changes something (`build`, `deploy`,
  `candidate`, `restore`, `snapshot`, `import-nginx`) takes one host-wide
  `flock` on `/run/lock/wp-static-archive.lock`, not under a user's config
  folder, so two users or two configs on one server can't each get a lock
  of their own. (A read-only file descriptor is enough for `flock`, so the
  file needs no shared write access.) A second command waits or is refused.
  No parallel deploys.
- **Same choice of archive everywhere.** SITE means its archive from the list
  of sites, whether built or live; `--candidate` means the candidate next to
  it, and `--candidate --dir DIR` one that `candidate --dir DIR` made.
  `verify`, `inventory`, promote and phase 5's `check` all resolve it the
  same way.
- **"As it is" assumes copies.** With `COPY_MODE=hardlink`, a candidate's
  uploads share their inodes with the install, so a change written through
  one shows in the other: no rebuild, but not frozen either. The same holds
  for hard-linked snapshots, which are a cheap way back, not a backup. The
  docs say so; whoever needs a candidate that nothing else can change uses
  `copy`, the default.

Steps:

- [x] The deploy verdict as one function, out of `build.sh`'s inline
  Python; the build's report and every publishing command use it, and it
  refuses on a missing, unreadable or unknown-schema report. (`lib/report.py`;
  `submit` skips an archive without a usable report, where it used to take a
  missing one as nothing to review.)
- [x] Checks before the swap: the verdict is computed in the work folder,
  before step 3h. An e2e scenario: a rebuild refused for a file pending
  review never serves that file, not even for a moment. (A stopgap until
  promote lands; keep the test after.)
- [x] Refuse a rebuild without a PHP backend, unless set explicitly
  (`PUBLIC_REBUILD=1`).
- [x] On the server: which of the 18 sites would be refused. None: both site
  configs have the archive's document root and a `fastcgi_pass`, and every
  install still has its `wp-config.php` (checked 2026-12-05).
- [x] The token route narrowed to GET, HEAD and the postpass POST; an e2e
  check that `wp-admin/`, `xmlrpc.php` and `wp-json/` are refused with the
  token.
- [x] `fixup.py` drops the token header when a redirect leaves the host.
- [x] Symlinks: the file copy doesn't keep them. A link becomes a copy of
  its target only if the target is inside the install and would be copied
  under its own name (so not `wp-config.php`); any other is left out and
  listed in the inventory as excluded. (`.archive/links.txt`; a link to an
  archived file that the inventory would hold back is left out too, and fix
  lists no longer restore through a link.)
- [x] One lock, in `/run/lock`, around every command that changes something,
  `build` and the list of sites included. (A second one is refused, naming
  the holder; `WP_STATIC_ARCHIVE_LOCK` moves it.)
- [x] `restore` as one transaction: write the saved block and test it with
  `nginx -t` before the folders are swapped; put both back if either fails.
- [x] Archive identity: a folder is replaced only if its
  `.archive/report.json` names the same site; the list of sites refuses
  archive folders that overlap.
- [x] `verify` and `inventory` on built sites and with `--candidate [--dir]`.
  (One resolver in `lib/cli.py`, `archives_for`; a candidate must be the
  site's own by its `report.json`. Verify's reports for it are
  `<host>_<path>.candidate.*`.)
- [x] Candidates `0700` at the top until promoted; an e2e check that a
  candidate folder can't be reached over HTTP. (A deploy's build too, until
  the move into place; so is the build a refused deploy keeps.)
- [x] Generating the nginx block from an archive's `routes.json`, outside the
  build. (`lib/routes.py block --archive DIR`; the build uses it too. On the
  18 live sites it gives the blocks the build wrote, and merging into each
  kept block adds nothing.)
- [x] A folder of its own for each published build, switched by the reload;
  then `deploy --candidate`, and `deploy` as candidate + promote. An e2e
  scenario: a page that is public in the live archive and protected in the
  candidate is never served without a password, before, during or after
  the promote (requests in a loop across it). Three things the block from
  `routes.py block` didn't do yet, found in the review of the generator:
  - [x] A kept block gets the new build's `root`; the hand edits stay.
  - [x] A protected path is behind the login, not just named. Not an nginx
    parser, so the check accepts only what it can tell is safe and refuses
    the rest, naming the location: each protected path under a `^~`
    location with the login of its own (not only in an `if`, `limit_except`
    or a location inside it) or an unconditional `return`/`deny all`; no
    location for, inside or around it without one; no regular-expression
    location turning the login off; no `satisfy any`, no `root`/`alias` in
    a location of its own, no `try_files` naming a protected path, no
    `rewrite ... break`. (`off` counts quoted too.) The guarantee is
    bounded: the login rules the tool writes are enforced and the common
    conflicting hand edits refused; other hand-written directives are the
    administrator's. Not to be grown into an nginx parser.
  - [x] The live check proves the new build is served: the block has an
    exact location answering with its build folder's name
    (`/2015/.wp-static-archive-generation`, nginx's own answer, from the
    configuration that took the request), and the front page answers 200.
  (`<archive>.builds/<time>/<path>`; a deploy builds into its work folder as
  before, then publishes like a promote. `restore` publishes a snapshot the
  same way. The list of sites records the folder; candidates stay at
  `<archive>.candidate`.)
- [x] Found in the review of the promote: no build nginx may still read is
  moved or removed. The previous build stays after a publish; a later
  publish removes the builds nginx no longer serves, and only when no
  worker is finishing under an older configuration and nginx answers with
  the build its configuration on disk names (after a failed rollback it may
  still run the one the files no longer name). A build nginx may have
  served (the reload ran) stays where it is if the publish fails after it.
  Putting nginx back counts as done only once its reload succeeded.
- [x] `restore` as strict as a promote: the snapshot's `routes.json` must be
  readable, and the block (saved, or the current one) is merged with it, so
  every page the snapshot protects has the login.
- [x] The list of sites is part of the publish: if it can't be written, the
  publish fails, saying how to record it (nothing was removed).
- [x] A candidate is looked at again before it is published: no symbolic
  links, and the inventory by today's fix list leaves nothing out and holds
  nothing for review.
- [x] The docs on hard links: a hard-linked candidate or snapshot isn't
  isolated from the install. (docs/workflow.md, README's `COPY_MODE`.)
- [x] On the server after merge, all 18 sites: `snapshot`, `candidate --all`,
  `compare --candidates --strict`, `verify --candidate`, `inventory
  --candidate`, `deploy --all --candidate`, then `verify` and `compare
  --snapshot --strict`: all clean. Each site serves the build the list of
  sites names (by its generation answer) with a 200 front page, the 11
  protected pages answer 401, the hand edits in the blocks are unchanged
  apart from `root` and the generation line, and nothing was left behind
  (no `.candidate`, `.failed-` or `.refused-` folders). The archives from
  before builds had folders of their own stay until each site's next
  publish removes them.

Done when: what `deploy` publishes is exactly a folder that was built, checked
and could have been looked at first; a refused deploy changes nothing the
public can see; no request ever gets new content under old access rules; and
two commands can't change the same files at once.

**Done** (2026-12-05): all four hold, and the run above on the 18 sites
confirms it. Next is phase 5.

### Phase 5: Browser checks

**Why.** `verify` checks that the content survived: pages, text, comments, files.
It can't see what a browser sees. The defects that took the most time on the
first 18 sites were all visual or behavioural: a sidebar that rendered blank,
a gallery that lost its centring, a slider that stopped advancing, a map that
was a blank box because the browser blocked an http frame, a script error
after jQuery was dropped. Today they are found by a person (or an agent)
opening pages one by one, at two widths, with the console open. That is the
slowest and least repeatable step of archiving a site.

**Where this ends.** One more command:

```
wp-static-archive check [SITE...] [--candidate] [--pages N|all] [--against live|wordpress]
```

The archive to check is chosen as in phase 4.5: SITE's archive, or with
`--candidate` the candidate next to it; `--against` names only the second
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
- **Not every outside request is a problem.** An embed the external-links
  decisions keep (docs/external-links.md) is information; an outside
  request nobody decided on is for review; an outside service that doesn't
  answer is a warning. Errors are what is broken in the archive itself: a
  missing local file, a script exception (exit 1, like `verify`).
- **No pass/fail on looks.** Layout differences are listed for a person to
  judge, since some are the point (a dead countdown removed, a widget
  turned into a link). Layout metrics only stay if they find things worth
  finding; screenshot pairs and errors come first.

Steps:

In this order, so every later step runs against a faithful server:

- [ ] The private nginx for `--candidate` and built archives.
- [ ] `lib/check.py`: one site, one page, both widths, in an isolated
  context: console, requests, images, screenshot; the JSON and text report.
- [ ] Every page for the cheap checks, with timeouts, a time budget per page
  and a few pages at a time; outside requests sorted by the external-links
  decisions.
- [ ] The stable sample for screenshots.
- [ ] `--against`: the second source, and the layout comparison.
- [ ] Behaviour tests for what modernize adds (lightbox, slideshow, video).
- [ ] `check` in the CLI and `help`; docs/workflow.md's "Look at the pages"
  uses it; a test on a fixture archive, skipped where Playwright isn't
  installed, and a GitHub Actions job of its own that installs Playwright
  and runs it, so it is skipped nowhere that matters.

Done when: `check` on a freshly built site finds, without a person opening
a page, the kinds of defects listed under "Why", and nothing else in the tool
depends on a browser.

### Then: a first stable release

After phase 5, no new features until this is done:

- [ ] Open bugs fixed.
- [ ] **Retiring WordPress, documented.** The README's first line promises
  it, so it can't wait for demand. A section in docs/workflow.md, no new
  code: the last verify and check, a backup of the install and database,
  checksums of the archive, keeping `routes.json` with it, a test that the
  archive can be served again from the backup alone, and only then removing
  WordPress. After that, nothing can be rebuilt or verified against its
  source, but the archive's own files, routes and browser checks still can
  be. The tool deletes nothing itself.
- [ ] **The inventory, described as what it is:** a screen by file name and
  place, not a search for secrets in file contents. A password in
  `settings.txt` or a dump renamed `photos.dat` gets through. README and
  docs/workflow.md say so.
- [ ] **One whole cycle on a real site,** as the acceptance test:
  candidate, verify, check, promote, restore.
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
- Generators for other servers (Apache, Caddy, static hosts) from the routes
  file.
- Archiving installs the tool can't reach on the filesystem (no wp-cli).

## Not planned

- A GUI or a WordPress admin plugin.
- A plugin API for modernize rules. Named rules and fix-list switches cover
  the need.
- A rewrite. The code is small enough to change step by step under the tests.
