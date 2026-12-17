# wp-static-archive

[![tests](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml)
[![end-to-end](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml)

A command-line tool for retiring old WordPress installs without losing their
sites. It turns each one into a folder of plain HTML files that any web server
can serve, repairs what years of plugin churn broke, and replaces obsolete web
technology (Flash, jQuery plugins, outside widgets) with self-contained HTML
and CSS. It can then swap the archive in for WordPress at the same addresses,
so no link breaks.

It is made for permanent preservation, not for publishing a site you still
edit in WordPress. Every old site has its own quirks; adapting the build to
them is expected, and is done in per-site fix lists and theme CSS that are
re-applied every time you rebuild that site.

You will need shell access to the server that runs WordPress, and to be
comfortable on the Linux command line, or have an agent help you. There is no GUI.

> Early days: the docs are being written as the tool is used. What comes next,
> and why: [docs/roadmap.md](docs/roadmap.md).

## How it fits together

The tool has two halves:

1. **Building** an archive works with any web server. The result is a folder
   of static files, plus a small `routes.json` listing the few things plain
   files can't do on their own (redirects, password-protected pages, old
   query-string addresses).
2. **Deploying** it, the automated swap from WordPress to the archive, is
   implemented for nginx. For Apache, the tool writes an `.htaccess` with
   every rule from `routes.json`, and `check --server apache` tests the
   archive under a private Apache; you put the files in place yourself
   ([docs/workflow.md](docs/workflow.md#serving-an-archive-with-apache)).
   For other servers, see [Serving it with another web server](#serving-it-with-another-web-server).

## What it does

- **Copies the whole site**: every published page, post, category and tag,
  and the uploads. With `COPY_MODE=hardlink` the uploads cost no extra disk.
- **Sorts out what doesn't belong**: over the years, files that aren't part
  of the site end up in a WordPress folder: an old database dump, a zip of
  the uploads, a `backup` folder, a spreadsheet of attendees. Dumps, keys and
  `.env` files are left out of the archive. Archives, documents,
  spreadsheets and names like "backup" or "private" are listed for you, and
  nothing is published until you've said keep or leave for each one. It goes
  by file name and place, not by what is inside: a password in `notes.txt`
  or a dump renamed `photos.dat` gets through.
- **Repairs links**: absolute self links, `?p=N` short links, wrong letter
  case, missing `http://`, files that exist but were not copied.
- **Replaces what needs WordPress or outside services**: Flash video becomes
  `.mp4`, jQuery lightboxes become a small built-in image viewer, social
  widgets become plain links, Google Fonts are copied in. Each is a named rule
  you can turn off per site.
- **Rescues dead outside links**, if you want, by pointing them at the Wayback
  Machine copy from when the page was written
  ([docs/external-links.md](docs/external-links.md)).
- **Applies per-site fix lists** for one-off content problems
  ([docs/fix-lists.md](docs/fix-lists.md)).
- **Reports and verifies**: a summary of every build (also as
  `.archive/report.json` for scripts and agents), and `verify` compares each
  archive with its install to catch missing pages, text, comments and files.
- **Handles password-protected pages**: left out with a note by default, or
  kept behind a login with `PROTECTED_CONTENT=archive`.
- **Deploys safely**: serves the archive in WordPress's place, checks the live
  site, and puts everything back if anything fails.
- **Manages many sites**: remembers every site it archived, so later commands
  take a short name, and can snapshot, compare, rebuild and restore many at
  once.
- **Submits to the Wayback Machine**, if you choose to, so a copy of each
  archive outlives your server ([docs/wayback.md](docs/wayback.md)).

## Requirements

- Linux, on the server that runs the WordPress install
- bash, wget, rsync, curl, python3 (3.10 or newer, standard library only)
- [wp-cli](https://wp-cli.org/), the `wp` command
- ffmpeg, only for sites with Flash video (`.flv`, `.f4v`)
- To deploy: nginx serving the site, and sudo
- To serve with Apache instead: Apache 2.4 with `mod_rewrite`, `mod_alias`
  and the basic-auth modules, and `AllowOverride All` for the archive's folder
- For `check` only: [Playwright](https://playwright.dev/python/) for Python,
  with its Chromium (no other command needs them)

WordPress in a sub-path (`https://example.org/2015/`) can be built and
deployed. WordPress at the root of a site (`https://example.org/`) can be
built, as long as no other WordPress installs live below it, but not deployed.

The tool checks for what it needs when it starts and names anything missing.

## Install

The install steps are the first section of
[docs/workflow.md](docs/workflow.md#0-install).

## Usage

`wp-static-archive help` lists every command; `wp-static-archive help <command>`
explains one. The full walkthrough, from first build to going live, is
[docs/workflow.md](docs/workflow.md): how to read the reports, check the pages
and fix what you find. Archive one site at a time, and build a few times
before you deploy.

Every command exits with status 0 when it succeeded, 1 when it failed or
found a problem, and 2 when it was used wrongly or the archive can't be
served (a missing folder, a broken sites list, an unreadable report).

### First build

Give the site's address, its WordPress folder, and somewhere to write:

```sh
wp-static-archive build https://example.org/2015/ --install /srv/example.org/public_html/2015 --output /tmp/out
```

`build` only builds: it needs no sudo and changes nothing outside the output
folder. That folder is replaced on every build, so the tool refuses one that
is inside or around the install, or that holds anything other than an earlier
archive.

The site is now remembered, so from here on a short name is enough: the URL,
`example.org/2015`, or just `2015` when no other site has that path.

```sh
wp-static-archive build 2015                 # again, after a fix
wp-static-archive verify 2015                # compare the archive with the install
wp-static-archive check 2015 --against wordpress   # what a browser sees, next to WordPress
wp-static-archive deploy 2015                # serve it in WordPress's place (sudo)
wp-static-archive list                       # every site, built or live
```

`check` loads every page in a headless browser and a sample at desktop and
phone width with screenshots; it is the only command that needs Playwright
with its Chromium, and says how to install them when they are missing.

### Rebuilding a live site

Once a site is deployed, WordPress no longer answers at its address, so
`build` refuses it. Instead, build a **candidate**: a new copy next to the
live archive that you can inspect before it replaces anything.

```sh
wp-static-archive snapshot ~/snapshots/2026-12-06       # optional: a way back
wp-static-archive candidate 2015                        # build a new copy beside the live one
wp-static-archive compare --candidates 2015             # what would change
wp-static-archive verify 2015 --candidate               # check it against the install
wp-static-archive check 2015 --candidate                # ...and with a browser, next to the live archive
wp-static-archive deploy 2015 --candidate               # publish exactly that copy
```

While a candidate is built, visitors keep seeing the live archive; only the
tool's own requests reach WordPress. That needs sudo, and the site's PHP
settings in its nginx config. Without them the tool refuses, rather than hand
the address back to WordPress for everyone (`PUBLIC_REBUILD=1` allows that).

`deploy --candidate` publishes the copy you reviewed, unchanged. Plain
`deploy` builds a fresh copy and publishes it the same way. Give several
names, or `--all`, to do many sites in one go. Afterwards,
`compare --snapshot DIR` shows what a deploy changed, and `restore` puts a
site's snapshot back, as a new build (the content and rules are the
snapshot's; the build folder and generation stamp are new).

### What a deploy promises

- **Nothing is published that fails its checks.** Missing posts, files
  awaiting your review, or a protected page that would lose its login: the
  deploy is refused, the live site is untouched, and the new build is kept as
  a candidate for you to look at.
- **The switch is atomic.** Each published build gets a folder of its own,
  and reloading the web server is the switch, so no visitor sees a
  half-updated site or a newly protected page without its login. Old builds
  are cleaned up by a later deploy, once the server no longer uses them.
- **Failures roll back.** If anything fails, the web server config and the
  live archive go back to how they were.
- **Your hand edits survive.** Changes you make to the generated server
  config are kept on rebuilds. The tool refuses common edits that would expose
  a protected page, but it can't vouch for everything you add by hand.
- **One at a time.** Only one command that changes things runs on a server at
  once, and no build ever writes into another site's archive.

The details are in [docs/workflow.md](docs/workflow.md#6-rebuilding-later).

### Serving it with another web server

The archive is plain files; `.archive/routes.json` lists what the server must
do on top of serving them (redirects, login-protected paths, query-string
addresses). `lib/routes.py` turns it into an nginx block, or an Apache
`.htaccess` with `lib/routes.py apache` ([docs/workflow.md](docs/workflow.md#serving-an-archive-with-apache));
generators for other servers are a welcome contribution. (An output folder
whose name ends in the URL path, such as `.../2015`, also gets its nginx
block printed by `build`.)

Never publish the `.archive/` folder itself: it holds the build reports, with
local paths and your fix list. Copy the archive without it:

```sh
rsync -a --exclude=.archive archive/ dest/
```

## Using it with an AI agent

Running the tool is the easy part. The real work is the loop around it: read
long reports, compare archived pages with the live ones, notice the blank
sidebar or the gallery that lost its centring, and decide whether the fix
belongs in a fix list, a theme CSS file or the tool itself. A coding agent with
shell and browser access is good at exactly that.

Point it at [docs/workflow.md](docs/workflow.md) (how to archive a site) and
[AGENTS.md](AGENTS.md) (safety rules, layout, how to change the tool). Agents
that look for `AGENTS.md` or `CLAUDE.md` pick it up automatically. Let the
agent build and inspect, and keep `deploy` (which needs sudo) and deleting old
installs for yourself.

## Settings

`~/.config/wp-static-archive/config` (shell `NAME=value` lines; the environment wins):

| Name | Default | Meaning |
|---|---|---|
| `ARCHIVED_BY` | empty | Name in each page's archive note |
| `TOOL_URL` | empty | Link to this tool in the note |
| `FIXES_DIR` | `~/.config/wp-static-archive/fixes` | Per-site fix lists |
| `CACHE_DIR` | `~/.cache/wp-static-archive` | Converted videos, fonts and link checks |
| `EXTERNAL_LINKS` | `keep` | Links to other sites: `keep` (report only), `annotate`, `wayback` or `off`; see [docs/external-links.md](docs/external-links.md) |
| `LINK_HOSTS` | `~/.config/wp-static-archive/link-hosts.txt` | Per-host decisions for those links |
| `LINK_LOOKUP_MINUTES` | `5` | Time per build for Wayback Machine lookups; `0` for no limit. The next build continues the rest, or `wp-static-archive links SITE` finishes them first, with no time limit. |
| `PROTECTED_CONTENT` | `skip` | Password-protected pages: `skip` (a note in place of the password box; the passwords are never read) or `archive` (unlocked with their WordPress passwords and kept behind basic auth; only serve such an archive with `deploy` or a server set up for `routes.json`'s `protected` paths) |
| `COPY_MODE` | `copy` | `copy`: the archive's files are its own. `hardlink`: uploads, converted videos and fix-list restores are hard links into the install or cache (no extra disk; nothing may write through them, and a candidate or snapshot shares those files with the install, so it isn't isolated from it) |
| `NGINX_DIR` | `/etc/nginx` | Where `deploy` writes nginx blocks |

The list of sites is `~/.config/wp-static-archive/sites`, one tab-separated
line per site (URL, install, archive folder, `built` or `live`). `build`,
`deploy` and `restore` keep it up to date (a live archive's folder is the
build that was published last, `<archive>.builds/<time>/<path>`); delete a
line to forget a site. Archives deployed with nginx before the list existed
are added with `wp-static-archive import-nginx`.

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

Offline, standard library only. They run on every push and pull request.

## License

MIT, see [LICENSE](LICENSE).
