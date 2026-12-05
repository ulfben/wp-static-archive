# Saving the archives in the Wayback Machine

Once an archive is live, `wp-static-archive submit` asks the Internet Archive's
[Wayback Machine](https://web.archive.org/) to capture it, so a copy survives
even if your server doesn't. It uses Save Page Now, the same thing as the
"Save Page" box on web.archive.org, with your archive.org account's keys.

```sh
wp-static-archive submit --dry-run          # what would be submitted; no keys needed
wp-static-archive submit                    # every page of every live site
wp-static-archive submit 2015               # one site (its name from the list of sites)
wp-static-archive submit --files            # also the photos, video and documents pages link to
```

## What it submits

- Every page of every live site in the list of sites
  (`~/.config/wp-static-archive/sites`), at its public address. Each capture includes what the page embeds: images, stylesheets,
  scripts.
- With `--files`: the files pages only *link* to, such as full-size gallery
  photos, videos and PDFs. These are not captured with the page, so without
  `--files` a gallery's thumbnails are saved but not the photos they open.
- Never the password-protected pages: they are skipped using each archive's
  `.archive/protected.txt` and `routes.json`, and the basic-auth locations
  in the site's nginx block, if it has one (so a login added by hand counts
  too).
- Never an archive with files awaiting review (`deploy.review` in its
  `.archive/report.json`): a capture can't be taken back.

## Keys

Get them at <https://archive.org/account/s3.php> (log in first). Then create
`~/.config/wp-static-archive/wayback-keys`, readable only by you:

```sh
install -m 600 /dev/null ~/.config/wp-static-archive/wayback-keys
nano ~/.config/wp-static-archive/wayback-keys
```

```sh
WAYBACK_ACCESS_KEY=your-access-key
WAYBACK_SECRET_KEY=your-secret-key
```

The same names in the environment work too, as does the `[s3]` section of the
`internetarchive` tool's `ia.ini`. The tool never prints them.

## Time and limits

Save Page Now runs a few captures at a time per account, each taking from
seconds to a minute or two, so a few thousand addresses take most of a day.
Run it in `screen` or `tmux`. It prints progress once a minute, with an
estimate of the time left, and stops cleanly at the account's daily limit;
run it again the next day.

The limit that usually ends a day with `--files` is bandwidth, not the
number of captures: full-size photos and videos are large. In one run, about
1,500 addresses used up a day's bandwidth. So every archive's pages are
submitted first, and the linked files after them.

archive.org refuses connections from an address that sends it too many
requests: for a few minutes at first, longer if it goes on. So every request,
submissions and status checks alike, keeps to one pace of 10 a minute. If
archive.org stops answering anyway, the tool says so, waits and tries the same
request again (1, 2, 5, 10, 15, then 30 minutes), and gives up after that with
a non-zero exit. Addresses are only marked failed when Save Page Now itself
reports that it could not capture them.

archive.org keeps counting a capture as running for a little while after it
reports it finished, so it sometimes answers a submission with "already
reached the limit of active Save Page Now sessions". That is not network
trouble: the tool waits for one of its captures to finish, and from then on
leaves 20 seconds after each finished capture before submitting the next.

The `account:` line counts the captures made today with your keys by
anything, not only this tool.

It keeps a record in `~/.local/state/wp-static-archive/submitted.json`, so it
can be stopped with Ctrl-C and started again: what was captured is skipped.
Save Page Now also skips anything captured within `--within` (default `30d`),
so running it again after a rebuild only costs what changed or is new. Failed
captures are listed as they happen and tried again on the next run.

New captures show up in the Wayback Machine within about a day.
