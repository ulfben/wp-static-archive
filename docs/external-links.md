# Links to other sites

An old site links to studios, schools, events and people, and many of those
sites have since closed, moved or changed hands. The build checks every such
link and can point readers at what the link meant when the page was written:
the [Wayback Machine](https://web.archive.org/)'s snapshot from that time.

No script can tell which old links are still the same thing. A school's domain
that now redirects to the university that absorbed it, and a department blog
that moved to a new address but lives on, look the same to a checker. So the
tool collects the evidence, groups it by host, and leaves the judgement to you:
one decision per host, not per link.

## The report

Every build writes `.archive/external.txt`. Hosts that need a decision come
first, marked `DECIDE`:

```
www.example.edu  12 links on 6 pages  ->  annotate (mode)   DECIDE
  addresses now:  moved 9
  http://www.example.edu/about/
      moved (now example-university.se) "Campus – Example University"; snapshot 20110604; on contact/index.html (2011)
```

For each address: what it does today (`ok`, `moved` to another site,
`parked`, `dead`, `blocked`, `error`), the live page's title, the Wayback
snapshot closest to the page's publication date, what the build did with the
link, and the page it is on.

A host is marked `DECIDE` when it has no rule and some of its links moved,
look parked or fail (dead links too in `keep` mode).

## The setting

`EXTERNAL_LINKS` in `~/.config/wp-static-archive/config` (or the environment):

| Value | What happens |
|---|---|
| `keep` | Nothing. Only the report, and no Wayback lookups, so it costs about a minute. The default. |
| `annotate` | A small archived-copy icon (a clock with a turning-back arrow) after each text link, to the snapshot from when the page was written. Links that are dead beyond doubt (the host no longer exists, 404, 410) point at the snapshot instead. Image links are left alone. |
| `wayback` | Every link points at its snapshot. Faithful to what the page meant, but every outbound link then depends on the Wayback Machine. |
| `off` | No checks, no report, no network. |

"When the page was written" is the post's or page's publication date. Pages
without one use the end of the period a date listing covers (`2018/12/`,
`?m=201812`), or else the newest blog post's date: when the site was last
current. Pages such as galleries are left out of that, since they are often
added years later.

A link without a usable snapshot (none at all, or only one taken more than two
years after the page) is always left as it was, and listed in the report.

## Per-host decisions

`~/.config/wp-static-archive/link-hosts.txt` (or `LINK_HOSTS`), one host per
line, overrides the setting for that host's links:

```
# host               action                          # why
*.example.edu        wayback                         # the school closed in 2013
blog.example.edu     https://blog.example.org        # the same blog, new address
www.studio.example   keep                            # still the same studio
partner.example      annotate
```

- `keep`, `annotate`, `wayback`: as the setting, for this host only.
- A URL: the link keeps its path and query but moves to this site and scheme
  (`http://blog.example.edu/2010/x/` becomes `https://blog.example.org/2010/x/`).
  Check a few in the report: the new site must use the same paths.
- `*.example.edu` matches `example.edu` and every host under it. The most
  specific rule wins, so `blog.example.edu` above is not sent to the Wayback
  Machine. `www.` is ignored.

The file is shared by every site you archive, since the same hosts turn up
across them.

## What the build changes in the page

- An archived-copy link right after the link, with no space between:
  `<a class="archive-snapshot" href="https://web.archive.org/web/<time>/<url>" title="Archived copy from June 2011, in the Internet Archive">(archived)</a>`.
  The page's CSS shows it as a small icon in the link colour; the text is
  hidden but still read by screen readers, and the title gives the date on
  hover. `wp-static-archive verify` ignores these when it compares text.
  Links that are an image or a WordPress button get none: next to a button
  it would land in the row of buttons and break it. A dead one is still
  pointed at its snapshot.
- A link that was changed keeps its original address in `data-archive-was`,
  so nothing is lost and a later build or a person can undo it.

## Time

Checking whether links still work is quick: many at once, about a minute for
a site with a few hundred outbound links. Wayback Machine lookups are slow (a
few seconds each, and archive.org limits how many run at once), so:

- `keep` mode does no lookups at all. Trying the tool out stays fast.
- `annotate`, `wayback` and host rules that use them look up snapshots, but a
  build spends at most `LINK_LOOKUP_MINUTES` on it (default 5; `0` for no
  limit). Dead links go first. Links still waiting are left as they were and
  counted in the report; the next build continues where this one stopped.
- Everything is cached in `~/.cache/wp-static-archive/links` (live checks for
  a week, snapshots for good), so a rebuild only looks up what is new. A
  lookup that fails is retried on the next build.

### Looking them up without waiting

`wp-static-archive links SITE` does a build's lookups with no time limit and
changes no page: it reads the archive's links, asks the Wayback Machine for
every snapshot the next build will want, and keeps the answers in the cache.
The next build or `deploy` then only applies them. It needs no sudo, takes no
lock and needs the site's WordPress install (for the pages' dates), so it
can run in the background while you read a build's reports:

```sh
wp-static-archive build 2015            # "note: 23 Wayback lookups did not fit in 5 minutes"
nohup wp-static-archive links 2015 > ~/links-2015.log 2>&1 &
# ...read the reports, check the pages...
wp-static-archive deploy 2015           # finds every snapshot in the cache
```

A build running at the same time keeps its answers too: each run merges what
the other saved. With no SITE it fills the cache for every live site, which
prepares a batch of rebuilds; to prepare them for a switch to `annotate`, run
it as `EXTERNAL_LINKS=annotate wp-static-archive links`. The
report a build would write goes to
`~/.local/state/wp-static-archive/links/<host>_<path>.txt`, so you can make
your host decisions before the real rebuilds.
