# wp-static-archive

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
- Applies per-site fix lists for one-off content mistakes
  ([docs/fix-lists.md](docs/fix-lists.md)), re-applied on every rebuild.
- Writes the nginx block, tests and reloads nginx, and checks the live site.
  Password-protected pages go behind basic auth.
- `wp-static-archive-verify` checks every archive against its install: no
  page, text or file lost.

## Requirements

Linux with bash, nginx, wget, rsync, python3 (3.9+), perl, wp-cli, and ffmpeg
for Flash video. WordPress must live in a sub-path (`https://example.org/2015/`).

## Usage

```sh
wp-static-archive https://example.org/2015/ /srv/example.org/public_html/2015
wp-static-archive --build-only https://example.org/2015/ /srv/example.org/public_html/2015 /tmp/out
wp-static-archive-verify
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
| `CACHE_DIR` | `~/.cache/wp-static-archive` | Converted videos and fonts |
| `NGINX_DIR` | `/etc/nginx` | Where nginx blocks are written |

## License

MIT, see [LICENSE](LICENSE).
