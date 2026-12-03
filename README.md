# wp-static-archive

[![tests](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/tests.yml)
[![end-to-end](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml/badge.svg?branch=main)](https://github.com/ulfben/wp-static-archive/actions/workflows/e2e.yml)

Turn a WordPress site you no longer edit into a static HTML archive that keeps
working for years, and serve it with nginx in WordPress's place.

> Early days: the docs are being written as the tool is used.

## What it does

- Mirrors every published page, post, category and tag (wget, plus wp-cli for
  pages no menu links to) and hard-links the uploads, so the archive costs
  almost no disk.
- Repairs links: absolute self links, `?p=N` short links, wrong letter case,
  links without `http://`, files that exist but were not mirrored.
- Removes what cannot work without WordPress or outside services: Flash video
  becomes `.mp4` with `<video>`, jQuery lightboxes become one small native
  `<dialog>` viewer, social widgets become links, Google Fonts are copied in,
  jQuery is dropped where nothing uses it.
- Checks every link to another site and, if you want, points dead ones at
  the Wayback Machine snapshot from when the page was written, or adds an
  "(archived)" link next to them. You decide per host
  ([docs/external-links.md](docs/external-links.md)).
- Applies per-site fix lists for one-off content mistakes
  ([docs/fix-lists.md](docs/fix-lists.md)), re-applied on every rebuild.
- Writes the nginx block, tests and reloads nginx, and checks the live site.
  Password-protected pages go behind basic auth.
- `wp-static-archive-verify` checks every archive against its install: no
  page, text or file lost.
- `wp-static-archive-submit` asks the Wayback Machine to capture every live
  archive, so a copy survives your server
  ([docs/wayback.md](docs/wayback.md)).

## Requirements

- Linux, on the server that runs the WordPress install, with nginx serving it
- bash, wget, rsync, curl, perl, python3 (3.10 or newer, standard library only)
- [wp-cli](https://wp-cli.org/), the `wp` command
- ffmpeg, only for sites with Flash video (`.flv`, `.f4v`)
- WordPress in a sub-path of the site (`https://example.org/2015/`), not at the root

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
wp-static-archive https://example.org/2015/ /srv/example.org/public_html/2015
wp-static-archive --build-only https://example.org/2015/ /srv/example.org/public_html/2015 /tmp/out
wp-static-archive-verify
wp-static-archive-submit --dry-run
```

Archive one site at a time, and build-only first: [docs/workflow.md](docs/workflow.md)
walks through reading the reports, checking the pages and fixing what you find.

## Using it with an AI agent

Running the tool is the easy part. The real work is the loop around it: read
long reports, compare archived pages with the live ones, notice the blank
sidebar or the gallery that lost its centring, and decide whether the fix
belongs in a fix list, a theme CSS file or the tool itself. A coding agent with
shell and browser access is good at exactly that.

Point it at [docs/workflow.md](docs/workflow.md) (how to archive a site) and
[AGENTS.md](AGENTS.md) (safety rules, layout, how to change the tool). Agents
that look for `AGENTS.md` or `CLAUDE.md` pick it up automatically. Let the
agent build and inspect with `--build-only`, and keep going live (sudo,
nginx) and deleting old installs for yourself.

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
| `NGINX_DIR` | `/etc/nginx` | Where nginx blocks are written |

## Tests

```sh
python3 -m unittest discover -s tests -t .
```

Offline, standard library only. They run on every push and pull request.

## License

MIT, see [LICENSE](LICENSE).
