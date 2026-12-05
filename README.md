# wp-static-archive

[![tests](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml)
[![end-to-end](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml)

A toolkit for retiring old WordPress installs without losing their sites. It
builds a reproducible, verifiable static archive of each one, repairs what
years of plugin churn broke, replaces obsolete web technology (Flash, jQuery
plugins, outside widgets) with self-contained HTML and CSS, and can serve the
result with nginx in WordPress's place, at the same addresses.

It is made for permanent preservation, not for publishing a site you still
edit in WordPress. Every old site has its own quirks: adapting the build to
them is expected, and is done in per-site fix lists and theme CSS that are
re-applied on every rebuild.

> Early days: the docs are being written as the tool is used. What comes next,
> and why: [docs/roadmap.md](docs/roadmap.md).

## What it does

- Mirrors every published page, post, category and tag (wget, plus wp-cli for
  pages no menu links to) and copies the uploads, or hard-links them with
  `COPY_MODE=hardlink`, so the archive costs almost no disk.
- Takes inventory of the files: database dumps, keys and credentials stay
  out; archives, documents and "backup" files wait for a decision in the fix
  list before anything is published.
- Repairs links: absolute self links, `?p=N` short links, wrong letter case,
  links without `http://`, files that exist but were not mirrored.
- Removes what cannot work without WordPress or outside services: Flash video
  becomes `.mp4` with `<video>`, jQuery lightboxes become one small native
  `<dialog>` viewer, social widgets become links, Google Fonts are copied in,
  jQuery is dropped where nothing uses it. Each of these is a named rule a
  fix list can turn off for a site (`skip: jquery`).
- Checks every link to another site and, if you want, points dead ones at
  the Wayback Machine snapshot from when the page was written, or adds an
  small archived-copy icon next to them. You decide per host
  ([docs/external-links.md](docs/external-links.md)).
- Applies per-site fix lists for one-off content mistakes
  ([docs/fix-lists.md](docs/fix-lists.md)), re-applied on every rebuild.
- Writes a summary of every build, and the same as `.archive/report.json` for
  scripts and agents.
- With `--deploy`: writes the nginx block, tests and reloads nginx, and checks
  the live site. With `--candidate`: builds a new copy of an archived path next
  to the live one, to compare before deploying. Password-protected pages are left out, with a note in their
  place; with `PROTECTED_CONTENT=archive` they keep their content behind
  basic auth instead.
- `wp-static-archive-verify` compares each archive with its install to catch
  missing pages, text, comments and files.
- `wp-static-archive-submit` asks the Wayback Machine to capture every live
  archive, so a copy survives your server
  ([docs/wayback.md](docs/wayback.md)).

## Requirements

- Linux, on the server that runs the WordPress install, with nginx serving it
- bash, wget, rsync, curl, perl, python3 (3.10 or newer, standard library only)
- [wp-cli](https://wp-cli.org/), the `wp` command
- ffmpeg, only for sites with Flash video (`.flv`, `.f4v`)
- WordPress in a sub-path of the site (`https://example.org/2015/`) to build and
  deploy; WordPress at the root of a site (`https://example.org/`) to build only,
  when no other WordPress installs live below it

The script checks for these when it starts and names any that are missing.

## Install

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
ln -s ~/wp-static-archive/wp-static-archive ~/wp-static-archive/wp-static-archive-verify \n      ~/wp-static-archive/wp-static-archive-submit ~/bin/
```

Update with `git -C ~/wp-static-archive pull`.

## Usage

```sh
wp-static-archive https://example.org/2015/ /srv/example.org/public_html/2015 /tmp/out
wp-static-archive --deploy https://example.org/2015/ /srv/example.org/public_html/2015
wp-static-archive-verify
wp-static-archive-submit --dry-run
```

Without `--deploy` the tool only builds: no sudo, and nothing outside the
output folder changes. A build needs no nginx config and can write anywhere;
an output folder that ends in the URL path (`.../2015`) also gets the nginx
block printed. The output folder is replaced, so the tool refuses one that
is inside or around the install, or not empty and not an earlier archive.
Once a path is served from an archive, a plain build refuses it, because
WordPress no longer answers there. `--candidate` builds a new copy next to
the live one (`<archive>.candidate`): for the length of the mirror, nginx
lets WordPress answer requests that carry a token only this run has, so the
public keeps the archive, and nginx ends as it was. It needs sudo for that
route. A rebuild with `--deploy` uses the same route.

Archive one site at a time and build a few times before you deploy: [docs/workflow.md](docs/workflow.md) walks through reading the
reports, checking the pages and fixing what you find.

To serve an archive with something other than nginx, follow
`.archive/routes.json` (see `lib/routes.py`), and never publish `.archive/`
itself: it holds the build reports, with local paths and the fix list.
Copy the archive without it: `rsync -a --exclude=.archive archive/ dest/`.

## Using it with an AI agent

Running the tool is the easy part. The real work is the loop around it: read
long reports, compare archived pages with the live ones, notice the blank
sidebar or the gallery that lost its centring, and decide whether the fix
belongs in a fix list, a theme CSS file or the tool itself. A coding agent with
shell and browser access is good at exactly that.

Point it at [docs/workflow.md](docs/workflow.md) (how to archive a site) and
[AGENTS.md](AGENTS.md) (safety rules, layout, how to change the tool). Agents
that look for `AGENTS.md` or `CLAUDE.md` pick it up automatically. Let the
agent build and inspect, and keep `--deploy` (sudo, nginx) and deleting old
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
| `LINK_LOOKUP_MINUTES` | `5` | Time per build for Wayback Machine lookups; `0` for no limit. The next build continues the rest. |
| `PROTECTED_CONTENT` | `skip` | Password-protected pages: `skip` (a note in place of the password box; the passwords are never read) or `archive` (unlocked with their WordPress passwords and kept behind basic auth; only serve such an archive with `--deploy` or a server set up for `routes.json`'s `protected` paths) |
| `COPY_MODE` | `copy` | `copy`: the archive's files are its own. `hardlink`: uploads, converted videos and fix-list restores are hard links into the install or cache (no extra disk; nothing may write through them) |
| `NGINX_DIR` | `/etc/nginx` | Where nginx blocks are written |

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

Offline, standard library only. They run on every push and pull request.

## License

MIT, see [LICENSE](LICENSE).
