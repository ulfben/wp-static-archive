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
| `keep` | Nothing. Only the report. The default. |
| `annotate` | A small "(archived)" link after each text link, to the snapshot from when the page was written. Links that are dead beyond doubt (the host no longer exists, 404, 410) point at the snapshot instead. Image links are left alone. |
| `wayback` | Every link points at its snapshot. Faithful to what the page meant, but every outbound link then depends on the Wayback Machine. |
| `off` | No checks, no report, no network. |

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

- An archived-copy link: `<a class="archive-snapshot" href="https://web.archive.org/web/<time>/<url>" title="Archived copy from June 2011, in the Internet Archive">(archived)</a>`,
  styled small. `wp-static-archive-verify` ignores these when it compares text.
- A link that was changed keeps its original address in `data-archive-was`,
  so nothing is lost and a later build or a person can undo it.

## Cost

Live checks and snapshot lookups are cached in
`~/.cache/wp-static-archive/links` (live checks for a week, snapshots for
good). The Wayback Machine limits how fast it answers, so the first build of a
site with a few hundred outbound links can take several minutes; rebuilds
take seconds. A lookup that fails is retried on the next build.
