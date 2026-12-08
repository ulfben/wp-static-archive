# Archiving a site, step by step

This is the loop that turns a WordPress site into an archive you can trust. It
is written for a person, and is precise enough for an AI agent to follow (see
[Working with an AI agent](#working-with-an-ai-agent)).

The tool does the mechanical work. What it cannot do is look at the result
and judge it: a sidebar that renders blank, a gallery that lost its centring, a
link to a page that never existed. Plan on two or three builds per
site before you put it live.

## 0. Install

What the tool needs is listed under
[Requirements](../README.md#requirements) in the README.

On Debian or Ubuntu, the tools (most servers have the first few already):

```sh
sudo apt install git wget rsync curl perl python3 ffmpeg
```

wp-cli, if `wp --info` doesn't work yet ([other ways](https://make.wordpress.org/cli/handbook/guides/installing/)):

```sh
curl -fsSLO https://raw.githubusercontent.com/wp-cli/builds/gh-pages/phar/wp-cli.phar
php wp-cli.phar --info && chmod +x wp-cli.phar && sudo mv wp-cli.phar /usr/local/bin/wp
```

The tool itself, as the user who will run it (not root). `~/bin` is on the
`PATH` of most distributions once it exists; log in again after creating it.

```sh
git clone https://github.com/ulfben/wp-static-archive.git ~/wp-static-archive
mkdir -p ~/bin ~/.config/wp-static-archive/fixes
ln -s ~/wp-static-archive/wp-static-archive ~/bin/
```

Update with `git -C ~/wp-static-archive pull`.

### Playwright, for `check`

`check` is the one command that needs a browser. Install Playwright and its
Chromium in a Python environment of their own, as the same user (on Debian or
Ubuntu, `sudo apt install python3-venv` first):

```sh
python3 -m venv ~/.local/share/wp-static-archive/venv
~/.local/share/wp-static-archive/venv/bin/pip install playwright
~/.local/share/wp-static-archive/venv/bin/playwright install chromium
sudo ~/.local/share/wp-static-archive/venv/bin/playwright install-deps chromium
```

The last line installs the system libraries Chromium needs. Then run `check`
with that environment's Python:

```sh
~/.local/share/wp-static-archive/venv/bin/python ~/bin/wp-static-archive check 2015
```

A server without them can run `check --public` from another machine instead.

## 1. Build a test copy

```sh
wp-static-archive build https://example.org/2015/ --install /srv/example.org/public_html/2015 \
    --output /tmp/archive-test/2015
```

The first build adds the site to the list of sites, so from then on its name
is enough: `wp-static-archive build 2015` builds it again into the same
folder (or `example.org/2015`, when another site also has a `/2015/`).

`build` mirrors and repairs the site but touches neither nginx nor the live
site, and needs no sudo. Give it an output folder of its own, so a test
never lands where a live archive is served. The WordPress install is only read,
never changed.

The run ends with a summary like:

```
  published but missing: 0
  broken local links:   3   (list: /tmp/archive-test/2015/.archive/missing.txt)
  links to PHP scripts: 1
  links repaired:       214
  scripts modernized:   38 files
  site fix rules:       2 (0 matched nothing)
  ...
  pages without the static-archive marker: 0
```

## 2. Read the reports

Every build writes its reports to `.archive/` inside the archive (the nginx
block refuses to serve it; any other server must too, or leave it out, since
it holds local paths and the fix list). `report.json` sums them up, and its
`deploy` part says whether `deploy` would publish the build and what to
look at first:

| File | What to look for |
|---|---|
| `unpublished.txt` | Published posts and pages the copy lacks. Must be empty before going live; the tool refuses otherwise. |
| `missing.txt` | Links to files or pages that do not exist in the archive. Each one is either lost (restore it), a typo (fix list), or dead on the live site too (decide: fix or leave). |
| `php-links.txt` | Links to PHP scripts, which cannot run in a static copy (forms, search, old download counters). |
| `sitefixes.txt` | How often each fix-list rule matched. A rule that matched nothing usually means a typo or a changed page. |
| `fixes.txt` | Every automatic link repair. Skim it for repairs that look wrong. |
| `modernize.txt` | Every script that was removed or replaced, per page. If one of these changes breaks a page, turn that rule off for it in the fix list (`skip:`, [fix-lists.md](fix-lists.md)). |
| `videos.txt` | Flash video conversions; look for `FAILED`. |
| `inventory.txt` | Every file the archive publishes, by class. Database dumps, keys and credentials are left out. Archives, office documents, CSV and names with "backup", "private" and the like are kept but held for review: `deploy` and the Wayback submission refuse the archive until the fix list says `allow:` or `remove:` for each. The file ends with suggested fix-list lines. Until then, keep the build to yourself (`python3 -m http.server --bind 127.0.0.1`). |
| `random-order.txt` | Shortcodes that show their items in a new random order on every page view (`[gallery orderby="rand"]`, sliders), with the post and the wp-admin address to edit each. Each build catches a different order, so rebuilds differ. Fix them at the source: remove `orderby="rand"`. |
| `protected.txt` | Pages that were password-protected in WordPress: left out with a note (`PROTECTED_CONTENT=skip`, the default) or kept behind basic auth (`archive`), plus pages a fix list protects. |
| `links.txt` | Symbolic links in the install. None is kept (a web server follows them anywhere): a link to an ordinary file the archive has becomes a copy of it; one to a folder, outside the install, or to a file the archive leaves out or holds back (`notes.txt` → `wp-config.php`) is left out. If a page needs one, copy the file into place under that name. |
| `soft404.txt`, `offsite.txt` | Files and pages dropped because the live site answered them with an error page or a redirect elsewhere. |
| `redirects.tsv` | Old addresses that need an nginx redirect to the page's real address. |
| `routes.json` | Everything the web server must do beyond serving files: redirects (from the Redirection plugin and from `redirects.tsv`), basic-auth paths, plain-permalink and pagination mapping, Flash links to the `.mp4`. The nginx block is generated from it; another server's configuration could be too. |
| `external.txt` | Links to other sites, grouped by host: what each does today and its Wayback snapshot. Hosts marked `DECIDE` need a rule ([external-links.md](external-links.md)). |
| `wget.log` | The raw mirror log, for when something above makes no sense. |
| `report.json` | The summary's counts under stable names, plus the lists above that decide whether a build is ready (`unpublished`, `missing`, `php_links`, `unused_fix_rules`) and `status`: `built`, `refused` (deploy stopped, see the error) or `live`. For scripts and agents. |

## 3. Look at the pages

Reports catch broken links, not broken layouts. Serve the test copy and open
it in a browser:

```sh
cd /tmp/archive-test && python3 -m http.server 8800 --bind 127.0.0.1
# on your own machine:  ssh -L 8800:127.0.0.1:8800 <server>
# then open http://127.0.0.1:8800/2015/
```

Until you go live, the real site is still served by WordPress, so you can
compare each archived page with the original side by side. (On a rebuild, the
live site is the previous archive; compare with that.)

`check` does the dull part of that pass for you: every page for console
errors, failed requests, outside hosts, broken images and mixed content, and
a stable sample at desktop and phone width with screenshots. It is the one
command that needs Playwright with its Chromium; no other command does, and
if they are missing it prints the commands that install both (as in
[0. Install](#0-install)).

```sh
wp-static-archive check 2015 --against wordpress  # a first build, before it goes live
wp-static-archive check 2015 --candidate          # a rebuild: the candidate, against the live archive
wp-static-archive check 2015 --candidate --against none  # the candidate alone
```

`--against wordpress` reads the WordPress install while it still answers the
public, so only before the first deploy; `--against live` (the default for
`--candidate`) serves the site's live archive privately, from the sites list.
Only the sample is loaded from the second source. Both write a text and JSON
report, screenshots at a desktop and a phone width, and
`<report>.pairs.html`: the two sources side by side, with the elements whose
position or size differs (images, headings, links, paragraphs) under each
pair. Layout differences are for you to judge; the check does not pass or
fail on how a page looks. `--pages N|all` sets the sample's size, and
`--page PATH` checks only the pages you name.

The archive is served by a private nginx as you, with the block a deploy
would publish (hand edits included), so it needs no sudo and shows the pages
as production will. On a machine that cannot do that, `wp-static-archive
check 2015 --public` loads the site's public address instead, outside
requests included; it cannot be combined with `--against`. Exit status is 0
when clean, 1 for errors in any archive checked, and 2 for a usage error or
an archive that cannot be served.

It cannot judge how a page looks: still open the sample, the screenshot pairs
and every page it flagged, and read "What to check" below against them.

To rebuild a site that is already live, build a candidate:

```sh
wp-static-archive candidate 2015
wp-static-archive compare --candidates 2015
```

It goes next to the live archive (`<archive>.candidate`), whose folder and
nginx block stay as they are. While it mirrors, a temporary nginx route lets
WordPress answer only requests with this run's token, so it needs sudo, but the
public never sees WordPress. The route lets through what the crawl needs and
nothing else: no admin, login, XML-RPC or REST API. `compare` lists what
changed, with diffs. When it looks right, publish that candidate as it is:

```sh
wp-static-archive deploy 2015 --candidate
```

That needs no WordPress: the candidate's `report.json` must be ready to deploy
(by today's rules), for this site and built from its install, and the nginx
block comes from its `routes.json`. A plain `deploy 2015` builds again and
publishes the same way. A deploy that is refused (see `report.json`'s
`deploy` verdict) never touches the live archive: a new build is kept as
`<archive>.candidate` to look at. For every live site at once, `candidate --all`,
`compare --candidates` and `deploy --all --candidate`.

Publishing never replaces the folder nginx serves. Each published build has a
folder of its own, `<archive>.builds/<time>/2015`; the path's block is switched
to it, hand edits kept, and the nginx reload is the switch. So no request gets
the new files under the old block's rules: a page that the new build protects
is never served without the login, not even for a moment. A hand-edited block
that could serve a protected page without the login is refused rather than
published, naming the location: one of its own for the page without
`auth_basic` (or with it only inside an `if`, `limit_except` or a location
within), one without `^~`, `satisfy any`, a `root` or `alias` of its own, and
the like. The check accepts only what it can tell is safe, but it isn't an
nginx parser: the login rules the tool writes are enforced and the common
conflicting hand edits are refused, while the security of other directives
you add by hand stays yours. The previous folder stays, since nginx's old
workers may still read it; a later publish removes it once none is left and
nginx answers with the build its configuration names. A candidate is looked at again just before it
is published: a symbolic link, or a file the inventory would now leave out or
hold for review (by today's fix list), refuses it.

`verify 2015 --candidate` and `inventory 2015 --candidate` check a candidate
the way they check an archive (add `--dir DIR` for one `candidate --dir` built),
and both take a site that is only built, too. Until it is published a
candidate is private: its top folder is `0700`, so only you (and root) can read
it, and no web address reaches it. Look at it with a server of your own, as for
a build (`python3 -m http.server --bind 127.0.0.1`, run as you).

With `COPY_MODE=hardlink`, a candidate is not frozen: its uploads, converted
videos and restored files are the same files as the install's (and the
cache's), so a change written through one shows in the other, and in the live
archive too. What you looked at stays what gets published only as long as
nothing writes to those files. For a candidate that nothing else can change,
build with `copy`, the default.

### Which pages

You cannot look at every page, and you do not need to: pages built from the
same template break the same way. Pick a sample that covers:

- **Every template.** One of each kind of page the site has: the front page,
  a normal page, a post, a category or tag listing, a listing's second page,
  and any custom types (events, speakers, products). The `class` of each
  page's `<body>` names its template (`home`, `page-template-...`,
  `single-post`, `category`, `paged`, ...); grouping the saved pages by it
  is a quick way to find one of each.
- **Every kind of content.** A page with a gallery, a slideshow, a video, an
  embed (YouTube, a map, slides, a social post), a form, a download, a table,
  and the longest post.
- **Every page a report names** (`missing.txt`, `php-links.txt`, the pages
  in `modernize.txt`), and the pages behind basic auth.
- **Both widths.** Check the sample at desktop width and at phone width;
  menus and sidebars often fail only at one of them.

### What to check

On each page:

- **It looks like the original.** Same content, images, fonts and layout. Look
  for blank or collapsed areas, huge empty gaps, missing images, text in a
  fallback font, things pushed to the wrong side, and parts that moved when
  scripts were removed. Small differences in the original's own bugs are fine.
- **The console is clean.** No JavaScript errors, and no failed requests
  (404s, blocked mixed content). Every failed request is a file the archive
  lacks or a script that no longer has what it needs.
- **Nothing it needs comes from elsewhere.** List every request to another
  host. Embedded content the visitor came to see (a YouTube video, a map) is
  fine. Anything the page needs to work or look right (scripts, fonts,
  stylesheets, tracking that blocks rendering) should be in the archive or
  gone.
- **Everything that moved, still moves.** Menus and drop-downs (also with the
  keyboard), the photo viewer (open, next, close), slideshows, video and audio
  playback, tabs and accordions.
- **Embeds embed.** Every iframe shows its content, or was replaced by a link
  that says where the content went. A blank box, a "refused to connect" or an
  "update your browser" message is a defect.
- **No WordPress leftovers.** Shortcodes shown as text (`[gallery ids=...]`),
  forms or search boxes that post to PHP, login links, "Leave a reply" forms,
  admin bars, preloaders that never finish.
- **The text survived.** Accented letters and symbols display correctly (no
  `Ã¥` for `å`), and nothing is cut off.

You do not need to validate the HTML or CSS. Old themes rarely pass a
validator and never did; a validator warning is a defect only if it shows on
the page.

A script can do the dull part for every page, not just the sample: load each
page in a headless browser (Playwright, Puppeteer) and list console errors,
failed requests and requests to other hosts. Then look at the sample, and at
every page the script flagged, with your own eyes.

## 4. Fix what you find

Every defect is one of three kinds. Never edit the files in the output folder
by hand: the next build would throw the edit away.

| Kind | Example | Where the fix goes |
|---|---|---|
| A content mistake on this one site | a link to a page that was never published, a misspelled file name, a stray backup folder | the site's fix list, with a `why:` ([fix-lists.md](fix-lists.md)) |
| Modern WordPress styles breaking an old theme | a blank sidebar, galleries pushed to the left | `themes/<theme-slug>.css` |
| A link to another site that closed or moved | a school that merged into a university, a blog at a new address | one line per host in `link-hosts.txt` ([external-links.md](external-links.md)) |
| Something any site could have | a plugin's script that needs WordPress, a kind of broken link the repair misses | the tool itself (`lib/`); see [AGENTS.md](../AGENTS.md) |

Then build again (step 1) and check that the fix worked and nothing else
changed. Repeat until the reports are clean or every remaining entry is
understood.

## 5. Go live

As a user who can sudo:

```sh
wp-static-archive deploy 2015
```

It builds the copy again, writes the nginx block, tests and reloads nginx, and
checks that the live address serves the archive. Any failure puts the previous
nginx files back. If the archive has pages behind basic auth
(`PROTECTED_CONTENT=archive` or `protect:` in a fix list), create the
basic-auth password file first (the tool tells you the command).

Then verify the live archive against the install:

```sh
wp-static-archive verify 2015
```

It should report 0 problems. The details are in
`~/.local/state/wp-static-archive/verify/example.org_2015.txt` (problem lines
in capitals), and the same as `.json` for scripts and agents. Keep the
WordPress install until it reports 0 problems, and
for a while after: rolling back is removing the nginx block.

## 6. Rebuilding later

Rebuilding is safe and repeatable: the fix list is applied again, hand edits to
the nginx block are kept, and converted videos and copied fonts come from the
cache. Rebuild after changing a fix list, a theme CSS file or the tool:

```sh
wp-static-archive snapshot ~/snapshots/2026-12-06    # every live site, hard-linked
wp-static-archive candidate --all                    # or a few names
wp-static-archive compare --candidates               # what each deploy would change
wp-static-archive deploy 2015 2016 --candidate       # publish the ones that look right
```

After a deploy, `compare --snapshot ~/snapshots/2026-12-06` shows what it
changed, and `restore 2015 --snapshot ~/snapshots/2026-12-06` puts a site's
content and nginx rules back as they were. Like a deploy, it publishes them as
a new build, so the build folder and the generation stamp are new; the
archive served until then stays in its own build folder. A snapshot is hard links into the live archives (and, with
`COPY_MODE=hardlink`, into the installs): a cheap way back that costs no disk,
not a backup. A file changed in place changes in the snapshot too, and a disk
that fails takes both. Hard links can't cross file systems, so the snapshot
folder must be on the same one as the archives; if your home folder is a
separate mount, use a folder under the web root instead. Keep backups of your own. Every page names the tool version that built it:

```sh
curl -s https://example.org/2015/ | grep generator
```

## 7. Retire WordPress

Once the archive has been live for a while and nothing needs WordPress any
more, the install and its database can go. That is the one step that cannot
be undone, and the tool doesn't do it: this section is what to check first.
Steps 1 to 6 change nothing except writing a backup, so an agent can do them
and report. Step 7, the removal, is the owner's.

Afterwards nothing can be rebuilt or verified against WordPress (`build`,
`candidate`, `verify`, `deploy` without `--candidate`). The archive stays the
tool's: `check`, `snapshot`, `compare --snapshot` and `restore` work on it
alone (`restore` publishes a new build, as a deploy does). Keep the site in
the list of sites.

The examples retire `https://example.org/2015/`, installed in
`/srv/example.org/public_html/2015`. Run `wp` in the install's folder; if it
fails on the theme or a plugin, add `--skip-plugins --skip-themes`.

**1. Check the archive a last time.** `verify` compares it with the install,
which is possible only until step 7.

```sh
wp-static-archive verify 2015    # must report 0 problems
wp-static-archive check 2015     # the live archive, as visitors get it: no errors
```

If either fails, fix it and deploy again before going on. A comparison with
WordPress in a browser (`check --against wordpress`) is no longer possible:
WordPress stopped answering the site's address when the archive went live.
That comparison belongs to section 3, before going live.

**2. Old links still in use.** Links from other sites may use addresses that
neither WordPress nor the crawl knows (`?p=123`, an old permalink, a renamed
slug). The web server's access logs show them. Read the logs where they are;
copy out only paths and counts, never addresses. With nginx's default log
format, the paths under the site that answered 404 since the archive went
live:

```sh
sudo zcat -f /var/log/nginx/access.log* \
  | awk '$9 == 404 && $6 == "\"GET" {print $7}' | grep '^/2015/' \
  | sort | uniq -c | sort -rn | head -50
```

An empty list proves nothing unless the logs have requests for the site at
all. Check that first; if this prints 0, the site logs somewhere else (its
server block's `access_log`) or the logs don't reach back far enough:

```sh
sudo zcat -f /var/log/nginx/access.log* | grep -c ' /2015/'
```

Ignore what scanners ask for (`wp-login.php`, `xmlrpc.php`, `.env`). For each
path a real visitor would follow, find the page it meant and add a redirect:
in the Redirection plugin, then `deploy` again (it becomes part of
`routes.json`), or by hand in the site's nginx block (hand edits are kept).

**3. What else uses the install.** Search for its path in the other sites'
fix lists (a `restore:` or `from:` rule copying a file from it), in the
server's configuration and in the cron tables, and look for installs nested
inside it:

```sh
grep -rn /srv/example.org/public_html/2015 ~/.config/wp-static-archive/fixes/
sudo grep -rln /srv/example.org/public_html/2015 /etc/nginx /etc/apache2 /etc/php /etc/cron* /var/spool/cron 2>/dev/null
find /srv/example.org/public_html/2015 -mindepth 2 -name wp-config.php
```

`grep` exits 1 when nothing matches, and 2 when one of the folders doesn't
exist on this server; neither is a problem. The archive's nginx block names
the install in a comment; the site's own server block may reach it only
through `root`. What matters is a rule that reads files from the install or
runs its PHP; anything like that is for the owner to judge before step 7. A fix-list rule copying from it stops
working once it is gone: copy the file into the other site's own install
first.

**4. Which tables are this install's alone.** Installs often share a
database, each with its own table prefix. Never remove the database; remove
this install's tables.

```sh
wp config get DB_NAME
wp config get table_prefix
wp db tables --all-tables-with-prefix          # this install's tables
wp db query 'SHOW TABLES' --skip-column-names  # everything in the database
```

If the database holds other tables, find the installs they belong to: every
`wp-config.php` with the same `DB_NAME` and `DB_HOST` uses the same database.
List them all with their database and prefix (search where this server keeps
its sites):

```sh
for c in $(sudo find /srv /var/www -name wp-config.php 2>/dev/null); do
  d=$(dirname "$c"); o='--skip-plugins --skip-themes'
  echo "$d $(wp --path="$d" $o config get DB_HOST) $(wp --path="$d" $o config get DB_NAME) $(wp --path="$d" $o config get table_prefix)"
done
```

If another install's
prefix begins with this one's (`wp_` and `wp_old_`), its tables are in the
first list too: remove the tables by name, not by prefix, and leave its out.

**5. Back up.** The install, this install's tables, and the archive's
checksums, somewhere off the install's disk:

```sh
mkdir -p ~/retired
wp db export ~/retired/example.org_2015.sql --tables="$(wp db tables --all-tables-with-prefix --format=csv)"
tail -1 ~/retired/example.org_2015.sql                      # "-- Dump completed ..."
tar -C /srv/example.org/public_html -czf ~/retired/example.org_2015-install.tar.gz 2015
tar -tzf ~/retired/example.org_2015-install.tar.gz | grep -vc '/$'   # the install's number of files
```

The archive's folder is the live one in `wp-static-archive list`; its
`.archive/` holds `routes.json`, everything a web server must do besides
serving files. Record its checksums, so it can later be shown unchanged
(`sha256sum -c`):

```sh
cd <the archive's folder> && find . -type f -print0 | sort -z \
  | xargs -0 sha256sum > ~/retired/example.org_2015-archive.sha256
```

The archive's files are its own (with `COPY_MODE=hardlink`, hard links to the
install's: removing the install leaves them intact). Keep the archive in the
server's own backups from now on: it is the only copy of the site.

**6. Report.** For an agent, this is where it stops. Report the results of
steps 1 to 5: the old links found and the redirects added, everything that
still names the install, the exact tables and folder step 7 removes, and the
backup files with their sizes. The tool's own records name the install too:
the site's line in `~/.config/wp-static-archive/sites`, the archive's
`.archive/report.json`, and reports under `~/.local/state/wp-static-archive/`.
Leave them: they are records, not dependencies.

**7. Remove WordPress.** The owner, with the report from step 6. The tables
first (`wp` needs the install's `wp-config.php`), then the folder. If step 4
found no other install whose prefix begins with this one's, the prefix list
is exactly this install's tables:

```sh
cd /srv/example.org/public_html/2015
tables=$(wp db tables --all-tables-with-prefix --format=csv | sed 's/[^,]*/`&`/g')
echo "$tables"                                   # the tables step 4 listed
wp db query "DROP TABLE $tables"
wp db query "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()
  AND table_name LIKE 'wp\_%'" --skip-column-names    # 0: the prefix, each _ as \_
cd .. && rm -rf 2015
```

Otherwise write the `DROP TABLE` with the names from step 4 yourself, leaving
out the other install's.

If the install had a database user of its own, that can go too. Then check
that the archive still answers and that the tool still has it:

```sh
curl -sI https://example.org/2015/ | head -1     # 200
wp-static-archive check 2015
```

## Working with an AI agent

A coding agent with shell access (Claude Code, Codex, Cursor and others) is
well suited to steps 1 to 4: building, reading long reports, comparing pages
in a browser, sorting defects into the three kinds above and writing the fix.
It is the tedious part, and the part where things get missed.

Some ground rules work well:

- **The agent builds and inspects; you approve going live.** Let it build
  freely, but not `deploy`. Step 5 needs sudo, rewrites nginx config and changes
  what the public sees, so run it yourself or approve it explicitly.
- **Never let it delete the WordPress install or the database.** That is the
  only step that cannot be undone, and it is yours.
- **Ask for the evidence.** A good report back names the pages it checked, the
  defects it found, which kind each one was, and what it changed.
- **Point it at this file and [AGENTS.md](../AGENTS.md).** This file is the
  workflow; AGENTS.md has the rules for changing the tool itself.

A prompt that works:

> Archive https://example.org/2015/ (install: /srv/example.org/public_html/2015)
> with wp-static-archive, following docs/workflow.md. Build-only into
> /tmp/archive-test and read every report. Then check the pages as section 3
> describes: pick a sample that covers every template and kind of content,
> compare each with the live site at desktop and phone width, and sweep every
> page for console errors, failed requests and requests to other hosts. Fix
> each defect where section 4 says it belongs, rebuild, and check again. Don't
> go live. When it's ready, tell me which pages you checked, what you found,
> what you changed and where, and anything you left alone and why.
