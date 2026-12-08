# Retiring WordPress

Once a site's archive is live and nothing needs its WordPress any more, the
install and its database can be removed. That is the one step that can't be
undone, and wp-static-archive doesn't do it. This is what to check first.

Steps 1 to 5 change nothing except writing a backup: an agent can do them and
report. Step 6, the removal, is the owner's.

## The steps

1. **Check the archive a last time:** `verify` and `check`, both clean.
2. **Find what else uses the install:** fix lists, server configuration, cron,
   installs nested inside it.
3. **Find the install's own tables:** the database may be shared; never drop it.
4. **Back up:** the install, its tables, and the archive's checksums.
5. **Report:** what steps 1 to 4 found. An agent stops here.
6. **Remove WordPress:** the owner. The tables, then the folder.

## Before you start

- The archive has been live long enough for the old-links check in
  [workflow.md, 5. Go live](workflow.md#5-go-live) to have found what visitors
  still ask for.
- The examples retire `https://example.org/2015/`, installed in
  `/srv/example.org/public_html/2015`. Run `wp` in the install's folder.
- `wp` loads the whole site, theme and plugins included. If an old theme or
  plugin makes it stop with a PHP error, add `--skip-plugins --skip-themes`:
  these steps need only the database settings and tables, which `wp` reaches
  without them.
- Afterwards nothing can be rebuilt or verified against WordPress (`build`,
  `candidate`, `verify`, `deploy` without `--candidate`). `check`,
  `snapshot`, `compare --snapshot` and `restore` still work on the archive.
  Keep the site in the list of sites.

## 1. Check the archive a last time

```sh
wp-static-archive verify 2015    # 0 problems
wp-static-archive check 2015     # 0 errors
```

If either fails, fix it and deploy again before going on. `verify` needs the
install, so this is its last run. (`check --against wordpress` no longer
works: WordPress stopped answering the site's address when the archive went
live.)

## 2. Find what else uses the install

```sh
grep -rn /srv/example.org/public_html/2015 ~/.config/wp-static-archive/fixes/
sudo grep -rln /srv/example.org/public_html/2015 /etc/nginx /etc/apache2 /etc/php /etc/cron* /var/spool/cron 2>/dev/null
find /srv/example.org/public_html/2015 -mindepth 2 -name wp-config.php
```

- A **fix-list match** is another site restoring a file from this install
  (`restore:` or `from:`). Copy that file into the other site's own install
  first; the rule breaks when this one is gone.
- A **server configuration match** in the archive's nginx block is a comment,
  and harmless. Anything that reads files from the install or runs its PHP is
  for the owner to judge.
- A **nested `wp-config.php`** is another install inside this one. Stop and
  report it.

`grep` exits 1 when nothing matches and 2 when one of those folders doesn't
exist on this server; neither is an error.

## 3. Find the install's own tables

Installs often share a database, each with its own table prefix. Never drop
the database; drop this install's tables.

```sh
wp config get DB_NAME
wp config get table_prefix
wp db tables --all-tables-with-prefix            # this install's tables
wp db query 'SHOW TABLES' --skip-column-names    # everything in the database
```

If the database holds more tables than this install's, list every install
on the server with its database and prefix (search where this server keeps
its sites):

```sh
for c in $(sudo find /srv /var/www -name wp-config.php 2>/dev/null); do
  d=$(dirname "$c"); o='--skip-plugins --skip-themes'
  echo "$d $(wp --path="$d" $o config get DB_HOST) $(wp --path="$d" $o config get DB_NAME) $(wp --path="$d" $o config get table_prefix)"
done
```

Installs with the same `DB_HOST` and `DB_NAME` share the database. If another
one's prefix begins with this one's (`wp_` and `wp_old_`), its tables are in
the prefix list too: in step 6, drop by name and leave them out.

## 4. Back up

Somewhere off the install's disk:

```sh
mkdir -p ~/retired
wp db export ~/retired/example.org_2015.sql --tables="$(wp db tables --all-tables-with-prefix --format=csv)"
tail -1 ~/retired/example.org_2015.sql                               # "-- Dump completed ..."
tar -C /srv/example.org/public_html -czf ~/retired/example.org_2015-install.tar.gz 2015
tar -tzf ~/retired/example.org_2015-install.tar.gz | grep -vc '/$'   # the install's number of files
```

Then the archive's checksums, so it can later be shown unchanged
(`sha256sum -c`). Its folder is the one `wp-static-archive list` shows:

```sh
cd <the archive's folder> && find . -type f -print0 | sort -z \
  | xargs -0 sha256sum > ~/retired/example.org_2015-archive.sha256
```

Removing the install leaves the archive's files intact, also with
`COPY_MODE=hardlink`. From now on the archive is the only copy of the site:
keep it in the server's own backups.

## 5. Report

An agent stops here and reports:

- the results of step 1;
- everything step 2 found, and what was done about it;
- the exact tables and folder step 6 removes;
- the backup files and their sizes.

The tool's own records also name the install: the site's line in
`~/.config/wp-static-archive/sites`, the archive's `.archive/report.json`,
and reports under `~/.local/state/wp-static-archive/`. Leave them.

## 6. Remove WordPress

The owner, with the report. Tables first (`wp` needs the install's
`wp-config.php`), then the folder. If step 3 found no other install whose
prefix begins with this one's, the prefix list is exactly this install's
tables:

```sh
cd /srv/example.org/public_html/2015
tables=$(wp db tables --all-tables-with-prefix --format=csv | sed 's/[^,]*/`&`/g')
echo "$tables"                                   # the tables step 3 listed
wp db query "DROP TABLE $tables"
wp db query "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()
  AND table_name LIKE 'wp\_%'" --skip-column-names    # 0: the prefix, each _ as \_
cd .. && rm -rf 2015
```

Otherwise write the `DROP TABLE` with step 3's names yourself. A database
user only this install used can go too. Then:

```sh
curl -sI https://example.org/2015/ | head -1    # 200
wp-static-archive check 2015                    # as in step 1
```
