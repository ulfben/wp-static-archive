# Per-site fix lists

One file per archived site: `<host>/<path>.txt` in `FIXES_DIR` (default `~/.config/wp-static-archive/fixes/`), e.g. `example.org/2015.txt` for `https://example.org/2015/`. A path with several parts uses dashes: `example.org/events-2015.txt` for `https://example.org/events/2015/`. A site at the root (`https://example.org/`) uses `example.org/_root.txt`. `wp-static-archive` applies the list on every build, before its general link repair. A rebuild therefore never loses a fix, and the file records what was changed in the archive and why.

These lists are for one-off content mistakes that need a person's judgement. Mechanical problems that recur (missing `http://`, wrong letter case, absolute self links, short links, theme query switches) are fixed automatically by `lib/fixup.py`.

## Format

Rules are separated by blank lines. Lines starting with `#` are comments.

```
why: the registration page was never published, and registration is long over
find: <p>Want to take part? <a href="https://example.org/2015/registration/">Register now!</a></p>
replace:

why: old copy of the theme, not used by any page
remove: theme-backup-old

why: the press kit was a public download
allow: downloads/presskit.zip

why: the voting page was only hidden by its address
protect: secret-voting-page/

why: the gallery's own script still needs jQuery
skip: jquery
files: gallery/**
```

| Key | Meaning |
|---|---|
| `why:` | Required. Shown in the build report. |
| `find:` / `replace:` | Literal text, one line each. An empty `replace:` deletes the text. Match against the HTML as wget saved it, before the general repair, so links are still absolute `https://…` URLs. |
| `regex: yes` | Treat `find:` as a Python regular expression (and `replace:` may use `\1`). |
| `files:` | Glob of files to apply to, relative to the archive root. Default `**/*.html` (for `skip:`, every file). |
| `remove:` | Glob of files or folders to leave out of the archive. |
| `allow:` | A file the inventory holds for review (an archive, an office document, a name with "backup" in it; see `.archive/inventory.txt`) that may be published. Also overrides the inventory leaving out a file that looks like a dump or key. Name the file: a glob like `**/*.zip` would also allow a backup someone zips up later. |
| `skip:` | A modernize rule (below) not to run, on every page or on the pages `files:` names. The report counts the files it was skipped on. |
| `protect:` | A page folder (e.g. `secret-voting-page/`) to put behind the archive's basic-auth login, like pages that were password-protected in WordPress. The script adds the nginx rule. |
| `restore:` / `from:` | Put a file the site links to but the server lost back into the archive. `restore:` is the path the page links to, relative to the archive root. `from:` is an absolute path on the server where a copy survives (another site's install or uploads). The file is copied (hard-linked with `COPY_MODE=hardlink`, so it costs no disk). An `.flv`/`.f4v` is converted to `.mp4` like the rest. |

Example:

```
why: trailer on the Winners page; the file survives in the blog's uploads
restore: wp-content/movies/trailer[720p].MP4
from: /srv/blog/public_html/wp-content/uploads/2010/trailer720p.MP4
```

## Modernize rules

`lib/modernize.py` changes pages in these steps, in this order. When one
breaks something on a site, `skip:` turns it off there; `.archive/modernize.txt`
shows which step changed what on each page.

| Name | What it does |
|---|---|
| `slideshows` | jQuery slideshows and carousels (NextGEN and others) become a CSS crossfade |
| `theme-widgets` | Script-driven theme parts become CSS or HTML: tooltips, a filter toggle (`<details>`), a sideways-scrolling post strip |
| `eventum` | The Eventum theme's Bootstrap, countdown, counters, masonry and one-page nav scripts go; the mobile menu's collapse toggles and the sticky header become a few lines without jQuery; the countdown block (all zeros by now) is removed |
| `visual-composer` | Visual Composer's front-end script goes: full-width rows get a few lines without jQuery, its flexslider galleries become a strip that scrolls and swipes with the theme's arrows, parallax rows scroll normally; pages with tabs, accordions, charts or grids are left alone |
| `video-background` | A jQuery video background becomes a native `<video>` |
| `widgets` | Social widgets, share buttons, dead embeds and Google Maps become plain links, quotes or an OpenStreetMap embed |
| `https-embeds` | An `http://` YouTube frame, which an https page blocks as mixed content, loads over `https://` |
| `scripts` | Removes scripts that cannot work without WordPress (comment-reply, media editor, Flash players, preloaders, NextGEN helpers, the Internet Archive link fixer), and stylesheets nothing on the page uses: Dashicons, admin buttons, and the Font Awesome, slider, trigger button, video overlay and Shadowbox styles NextGEN and Flash video plugins loaded everywhere |
| `fonts` | Copies Google Fonts into the archive (pages and stylesheets), and merges the per-weight rules of a variable font into one rule with a weight range |
| `jquery` | Drops jQuery from pages where nothing left uses it |
| `lightbox` | Photo links open in the archive's own `<dialog>` viewer |
| `styles` | Adds the theme's CSS fixes from `themes/<slug>.css` |
| `render-noise` | Removes what changes on every page view without the content changing: NextGEN's random slideshow ids become `-1`, `-2`, …; caching plugins' `Cached:` timestamps, TablePress's `from cache` notes and the Internet Archive link fixer's hidden per-page link data go |

## Reports

The build report lists how often each rule matched. A rule that matches nothing is flagged, because it usually means the page changed or the rule has a typo.
