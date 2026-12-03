# Archiving a site, step by step

This is the loop that turns a WordPress site into an archive you can trust. It
is written for a person, and is precise enough for an AI agent to follow (see
[Working with an AI agent](#working-with-an-ai-agent)).

The tool does the mechanical work. What it cannot do is look at the result
and judge it: a sidebar that renders blank, a gallery that lost its centring, a
link to a page that never existed. Plan on two or three build-only rounds per
site before you put it live.

## 1. Build a test copy

```sh
wp-static-archive --build-only https://example.org/2015/ /srv/example.org/public_html/2015 /tmp/archive-test/2015
```

`--build-only` mirrors and repairs the site but touches neither nginx nor the
live site, and needs no sudo. Give it an output folder of its own, so a test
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

Every build writes its reports to `.archive/` inside the archive (nginx refuses
to serve that folder):

| File | What to look for |
|---|---|
| `unpublished.txt` | Published posts and pages the copy lacks. Must be empty before going live; the tool refuses otherwise. |
| `missing.txt` | Links to files or pages that do not exist in the archive. Each one is either lost (restore it), a typo (fix list), or dead on the live site too (decide: fix or leave). |
| `php-links.txt` | Links to PHP scripts, which cannot run in a static copy (forms, search, old download counters). |
| `sitefixes.txt` | How often each fix-list rule matched. A rule that matched nothing usually means a typo or a changed page. |
| `fixes.txt` | Every automatic link repair. Skim it for repairs that look wrong. |
| `modernize.txt` | Every script that was removed or replaced, per page. |
| `videos.txt` | Flash video conversions; look for `FAILED`. |
| `protected.txt` | Pages that were password-protected and will sit behind basic auth. |
| `soft404.txt`, `offsite.txt` | Files and pages dropped because the live site answered them with an error page or a redirect elsewhere. |
| `redirects.tsv` | Old addresses that need an nginx redirect to the page's real address. |
| `wget.log` | The raw mirror log, for when something above makes no sense. |

## 3. Look at the pages

Reports catch broken links, not broken layouts. Serve the test copy and open
it in a browser:

```sh
cd /tmp/archive-test && python3 -m http.server 8800 --bind 127.0.0.1
# on your own machine:  ssh -L 8800:127.0.0.1:8800 <server>
# then open http://127.0.0.1:8800/2015/
```

Check at least the front page, a long post, a page with a gallery, the menus,
and any page the reports mention. For each one:

- Does it look like the live WordPress page? Compare side by side.
- Is the browser console free of errors?
- Do photos open in the viewer, and do slideshows, videos and menus work?
- Does the page load anything from other sites that it should not need?

## 4. Fix what you find

Every defect is one of three kinds. Never edit the files in the output folder
by hand: the next build would throw the edit away.

| Kind | Example | Where the fix goes |
|---|---|---|
| A content mistake on this one site | a link to a page that was never published, a misspelled file name, a stray backup folder | the site's fix list, with a `why:` ([fix-lists.md](fix-lists.md)) |
| Modern WordPress styles breaking an old theme | a blank sidebar, galleries pushed to the left | `themes/<theme-slug>.css` |
| Something any site could have | a plugin's script that needs WordPress, a kind of broken link the repair misses | the tool itself (`lib/`); see [AGENTS.md](../AGENTS.md) |

Then build again (step 1) and check that the fix worked and nothing else
changed. Repeat until the reports are clean or every remaining entry is
understood.

## 5. Go live

Run without `--build-only`, as a user who can sudo:

```sh
wp-static-archive https://example.org/2015/ /srv/example.org/public_html/2015
```

It builds the copy again, writes the nginx block, tests and reloads nginx, and
checks that the live address serves the archive. Any failure puts the previous
nginx files back. If the site had password-protected pages, create the
basic-auth password file first (the tool tells you the command).

Then verify the live archive against the install:

```sh
wp-static-archive-verify example.org/2015
```

It should report 0 problems. Keep the WordPress install until it does, and
for a while after: rolling back is removing the nginx block.

## 6. Rebuilding later

Rebuilding is safe and repeatable: the fix list is applied again, hand edits to
the nginx block are kept, and converted videos and copied fonts come from the
cache. Rebuild after changing a fix list, a theme CSS file or the tool. Every
page names the tool version that built it:

```sh
curl -s https://example.org/2015/ | grep generator
```

## Working with an AI agent

A coding agent with shell access (Claude Code, Codex, Cursor and others) is
well suited to steps 1 to 4: building, reading long reports, comparing pages
in a browser, sorting defects into the three kinds above and writing the fix.
It is the tedious part, and the part where things get missed.

Some ground rules work well:

- **The agent builds and inspects; you approve going live.** Let it run
  `--build-only` freely. Step 5 needs sudo, rewrites nginx config and changes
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
> /tmp/archive-test, read every report, check the main pages in a browser, and
> fix what you find. Don't go live; tell me when it's ready and what you
> changed.
