#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

cd /src
fixture=/src/tests/e2e
url=http://example.org/2015/
install=/srv/www/2015
out=/srv/archive/2015 # the archive's name: each deploy publishes into $out.builds/<time>/2015
config=/etc/nginx/sites-enabled/example.org
snippet=/etc/nginx/snippets/static-archive-example.org.conf
wp() { command wp --path="$install" "$@"; }
fail() {
  echo "FAIL: $*" >&2
  # nginx has twice stopped accepting connections right after a reload, with
  # nothing in the error log at its default level. Leave evidence next time.
  {
    echo '--- processes: pid state name (Z = exited, not reaped) ---'
    for s in /proc/[0-9]*/stat; do read -r pid comm state _ < "$s" && echo "$pid $state $comm"; done 2> /dev/null
    echo '--- listening TCP ports ---'
    while read -r _ local _ st _; do
      [[ $st == 0A ]] && echo $((16#${local#*:}))
    done < <(tail -n +2 /proc/net/tcp /proc/net/tcp6 2> /dev/null | grep -v '^==>')
    echo '--- nginx error.log ---'
    tail -n 40 /var/log/nginx/error.log
  } >&2 || true
  exit 1
}
status() { curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$1"; }
await_page() {
  local page attempt
  for ((attempt = 0; attempt < 30; attempt++)); do
    page=$(curl -fsS --max-time 5 "$1" 2> /dev/null) || page=
    [[ $page == *"$2"* ]] && return
    sleep 1
  done
  fail "expected '$2' at $1"
}
build() {
  PROTECTED_CONTENT=archive timeout --kill-after=5s 90s ./wp-static-archive deploy "$url" --install "$install" --output "$1"
}
# The live archive: the folder the last publish put it in, as the list of sites has it.
live() { awk -F'\t' -v u="$url" '$1 == u { print $3 }' "$WP_STATIC_ARCHIVE_CONFIG/sites"; }
# The build nginx says the archive's block serves (lib/routes.py).
generation() { curl -fsS --max-time 5 "${url}.wp-static-archive-generation?$RANDOM" 2> /dev/null || true; }
# Wait until no nginx worker is finishing under an older configuration.
quiet_nginx() {
  local i
  for i in $(seq 50); do
    pgrep -f 'nginx: worker process is shutting down' > /dev/null || return 0
    sleep 0.2
  done
  fail 'nginx workers from an older configuration did not finish'
}

mkdir -p "$install"
cp -a /usr/src/wordpress/. "$install/"
wp config create --dbname=wordpress --dbhost=db --dbuser=root --dbpass='' --skip-check
wp core install --url="$url" --title='Example Archive' --admin_user=fixture \
  --admin_email=fixture@example.org --skip-email > /dev/null
wp rewrite structure '/%postname%/'
wp post delete 1 2 --force
about=$(wp post create --import_id=5 --post_type=page --post_status=publish --post_title='About' \
  --post_content='Original page content.' --porcelain)
[[ $about == 5 ]] || fail 'expected the About fixture to be page 5'
# WP-CLI invokes the client with --no-defaults for its SQL mode probe.
# The isolated fixture database uses a self-signed certificate.
cat > /usr/local/bin/mariadb << 'CLIENT'
#!/bin/sh
if [ "$1" = --no-defaults ]; then shift; fi
exec /usr/bin/mariadb --no-defaults --skip-ssl-verify-server-cert "$@"
CLIENT
chmod +x /usr/local/bin/mariadb
ln -s mariadb /usr/local/bin/mysql

# Seed the Redirection table fields read by the archive builder. The plugin
# itself is unnecessary because the redirects are exercised after cutover.
prefix=$(wp db prefix)
wp db query "
CREATE TABLE ${prefix}redirection_items (
  url TEXT, action_data TEXT, action_code INT, status VARCHAR(10),
  regex INT, action_type VARCHAR(10), match_type VARCHAR(10)
);
INSERT INTO ${prefix}redirection_items VALUES
  ('/2015/old-about/', '/2015/about/', 301, 'enabled', 0, 'url', 'url'),
  ('/2015/old-gallery/', '/2015/gallery/', 302, 'enabled', 0, 'url', 'url');
"
# Distinct dates: posts created in the same second have the same post_date,
# and MariaDB may list ties in either order, so a rebuild's listings differed.
first_post=$(wp post create --post_status=publish --post_title='First Post' \
  --post_date='2015-05-01 10:00:00' --post_content='The first archive post.' --porcelain)
wp post create --post_status=publish --post_title='Second Post' \
  --post_date='2015-05-02 10:00:00' --post_content='The second archive post.'
# A post linking its own trackback address. WordPress redirects a GET of it to
# the post; the mirror rejects the address (it also takes a POST), so the
# archive must carry the redirect instead of a broken link.
wp post create --post_status=publish --post_title='Trackback Post' \
  --post_name='trackback-post' --post_date='2015-05-03 10:00:00' \
  --post_content='The trackback post. <a href="/2015/trackback-post/trackback/">Trackbacks</a>.'

# Generate two local images so the gallery exercises actual media files.
# The dollar-prefixed names below are PHP variables.
# shellcheck disable=SC2016
php -r '
foreach (["red" => [255, 0, 0], "blue" => [0, 0, 255]] as $name => $rgb) {
    $image = imagecreatetruecolor(200, 150);
    imagefill($image, 0, 0, imagecolorallocate($image, ...$rgb));
    imagepng($image, "/tmp/$name.png");
}'
red=$(wp media import /tmp/red.png --porcelain)
blue=$(wp media import /tmp/blue.png --porcelain)
wp post create --post_type=page --post_status=publish --post_title='Gallery' \
  --post_content="[gallery ids=\"$red,$blue\" link=\"file\"]"
# Random order, with one image so that every build is still the same. Linked to
# the file: WordPress 6.4+ redirects attachment pages to the file, which wget
# saves under the page address (red/index.html) and points every red.png link at.
wp post create --post_type=page --post_status=publish --post_title='Shuffled' \
  --post_content="[gallery ids=\"$red\" orderby=\"rand\" link=\"file\"]"

password=$(php -r 'echo bin2hex(random_bytes(16));')
protected=$(wp post create --post_type=page --post_status=publish --post_title='Protected' \
  --post_content='Protected archive text.' --post_password="$password" --porcelain)
printf '%s\n' "$password" | htpasswd -ci /etc/nginx/htpasswd-example.org fixture
unset password
chgrp www-data /etc/nginx/htpasswd-example.org
chmod 640 /etc/nginx/htpasswd-example.org

# Avoid one worker per host CPU on shared runners.
sed -i 's/^worker_processes auto;/worker_processes 2;/' /etc/nginx/nginx.conf
# Log reloads and worker exits too, for the evidence fail() prints.
sed -i -e '/^\s*error_log /d' -e '1i error_log /var/log/nginx/error.log notice;' /etc/nginx/nginx.conf
rm /etc/nginx/sites-enabled/default
cp "$fixture/nginx.conf" "$config"
php-fpm --daemonize
nginx
await_page "${url}about/" 'Original page content.'
[[ $(status "${url}protected/") == 200 ]] || fail 'WordPress fixture did not serve the protected page'
locked_page=$(curl -fsS "${url}protected/")
if [[ $locked_page == *'Protected archive text.'* ]]; then
  fail 'WordPress fixture served protected text without a password'
fi

echo '=== Build anywhere, without nginx config, and refuse unsafe output dirs ==='
only_build() { timeout --kill-after=5s 90s ./wp-static-archive build "$url" --install "$install" --output "$1"; }
# An HTML file a plugin uploaded: no <head> to stamp and not a post or page, but
# it is copied to the archive and must be named in unmarked.txt.
printf '<p>An uploaded file, not a WordPress page.</p>\n' \
  > "$install/wp-content/uploads/plugin-upload.html"
# A build reads WordPress over HTTP: no matching nginx config, and an output dir
# that does not end in the URL path (the README's first example).
# A '#' in the output path used to corrupt the relative paths in unmarked.txt.
anywhere_out='/tmp/out#archive'
mkdir -p /tmp/no-nginx
NGINX_DIR=/tmp/no-nginx only_build "$anywhere_out" > /tmp/anywhere.log 2>&1 ||
  {
    cat /tmp/anywhere.log
    fail "a build without nginx config into $anywhere_out failed"
  }
grep -Fq 'Original page content.' "$anywhere_out/about/index.html" || fail "$anywhere_out lacks the About page"
if ! grep -Fq 'routes.json says what a server must do' /tmp/anywhere.log ||
  grep -Fq 'location ^~' /tmp/anywhere.log; then
  cat /tmp/anywhere.log
  fail "a build into $anywhere_out printed an nginx block"
fi
python3 -c 'import json, sys; r = json.load(open(sys.argv[1]))
assert r["status"] == "built" and r["protected_content"] == "skip", r
assert r["counts"]["protected_skipped"] == 1 and r["counts"]["protected_paths"] == 0, r["counts"]
assert r["counts"]["random_order"] == 1, r["counts"]' \
  "$anywhere_out/.archive/report.json" || fail "$anywhere_out report.json is wrong"
grep -Fxq 'wp-content/uploads/plugin-upload.html' "$anywhere_out/.archive/unmarked.txt" ||
  {
    cat "$anywhere_out/.archive/unmarked.txt"
    fail 'unmarked.txt does not name the uploaded HTML file'
  }
grep -Fq 'HTML files without the static-archive marker: 1' /tmp/anywhere.log ||
  fail 'the summary does not count the unmarked HTML file'
# The list is a warning, not a refusal: a deploy of this build would go ahead.
python3 -c 'import json, sys; r = json.load(open(sys.argv[1]))
assert r["counts"]["unmarked_pages"] == 1, r["counts"]
assert r["deploy"]["ready"] and not r["deploy"]["errors"], r["deploy"]
assert any("unmarked.txt" in w for w in r["deploy"]["warnings"]), r["deploy"]' \
  "$anywhere_out/.archive/report.json" || fail 'report.json does not warn about the unmarked file'
rm -f "$install/wp-content/uploads/plugin-upload.html"
if ! grep -Fq "[gallery ids=\"$red\" orderby=\"rand\" link=\"file\"]" "$anywhere_out/.archive/random-order.txt" ||
  ! grep -Fq 'wp-admin/post.php?post=' "$anywhere_out/.archive/random-order.txt"; then
  cat "$anywhere_out/.archive/random-order.txt"
  fail 'random-order.txt does not list the shuffled gallery'
fi
# Protected content is opt-in: by default the page keeps a note, not its text.
! grep -Fq 'Protected archive text.' "$anywhere_out/protected/index.html" ||
  fail 'a default build archived the protected text'
if ! grep -Fq 'not part of this archive' "$anywhere_out/protected/index.html" ||
  grep -Fq 'action=postpass' "$anywhere_out/protected/index.html"; then
  fail 'the protected page did not get the note in place of the password box'
fi
# Refused before anything is written: inside the install (by a relative path
# with ..), around it, and a folder that is not an archive.
mkdir -p /tmp/precious && echo keep > /tmp/precious/notes.txt
for bad in "$install/../2015/wp-content/x" "$(dirname "$install")" /tmp/precious; do
  if only_build "$bad" > /tmp/refused.log 2>&1; then fail "built into $bad"; fi
  grep -Eq 'inside it|holds the install|is not an archive' /tmp/refused.log ||
    {
      cat /tmp/refused.log
      fail "$bad refused for another reason"
    }
done
[[ $(cat /tmp/precious/notes.txt) == keep && ! -e $install/wp-content/x ]] ||
  fail 'a refused build changed something'
ln -s "$install" /tmp/install-link
if only_build /tmp/install-link/out > /tmp/refused.log 2>&1; then fail 'built through a symlink into the install'; fi
grep -Fq 'inside it' /tmp/refused.log || {
  cat /tmp/refused.log
  fail 'symlinked output refused for another reason'
}
# A second build replaces its own earlier archive.
NGINX_DIR=/tmp/no-nginx only_build "$anywhere_out" > /tmp/anywhere.log 2>&1 ||
  {
    cat /tmp/anywhere.log
    fail "rebuilding $anywhere_out failed"
  }
[[ -f $anywhere_out/.archive/unmarked.txt && ! -s $anywhere_out/.archive/unmarked.txt ]] ||
  fail 'the rebuilt archive should have an empty unmarked.txt'
rm -rf "$anywhere_out" /tmp/precious /tmp/install-link

echo '=== Symbolic links in the install: copies or left out, never followed ==='
# nginx follows a link wherever it points: notes.txt -> wp-config.php would serve
# the database password. A link to an ordinary archived file becomes a copy.
red_file=$(find "$install/wp-content/uploads" -name red.png -print -quit)
red_rel=${red_file#"$install/"}
pic_rel=${red_rel%red.png}pic.png
ln -s red.png "$install/$pic_rel"
ln -s wp-config.php "$install/notes.txt"
ln -s /etc/passwd "$install/wp-content/uploads/users.txt"
NGINX_DIR=/tmp/no-nginx only_build /tmp/links-out > /tmp/links.log 2>&1 ||
  {
    cat /tmp/links.log
    fail 'a build with symbolic links in the install failed'
  }
[[ -z $(find /tmp/links-out -type l -print -quit) ]] ||
  {
    find /tmp/links-out -type l
    fail 'the archive holds symbolic links'
  }
[[ ! -e /tmp/links-out/notes.txt && ! -e /tmp/links-out/wp-content/uploads/users.txt ]] ||
  fail 'a link to wp-config.php or outside the install was archived'
[[ -f /tmp/links-out/$pic_rel ]] || fail 'the link to red.png did not become a regular file'
cmp -s "/tmp/links-out/$pic_rel" "/tmp/links-out/$red_rel" ||
  fail 'the link to red.png did not become a copy of it'
for line in "$pic_rel	copy of $red_rel" \
  'notes.txt	left out: points at wp-config.php, which the archive leaves out' \
  'wp-content/uploads/users.txt	left out: points outside the install'; do
  grep -Fxq "$line" /tmp/links-out/.archive/links.txt ||
    {
      cat /tmp/links-out/.archive/links.txt
      fail "links.txt lacks: $line"
    }
done
grep -Fq '2 symbolic links in the install were left out' /tmp/links.log ||
  {
    cat /tmp/links.log
    fail 'the build did not warn about the links it left out'
  }
python3 -c 'import json, sys; r = json.load(open(sys.argv[1]))
assert r["counts"]["links_copied"] == 1 and r["counts"]["links_left_out"] == 2, r["counts"]
assert any("symbolic links" in w for w in r["deploy"]["warnings"]), r["deploy"]' \
  /tmp/links-out/.archive/report.json || fail 'report.json does not count the links'
rm -f "$install/$pic_rel" "$install/notes.txt" "$install/wp-content/uploads/users.txt"

echo '=== An archive belongs to its site: never replaced by, or mixed with, another ==='
other=http://example.org/2016/
build_other() {
  NGINX_DIR=/tmp/no-nginx timeout --kill-after=5s 60s ./wp-static-archive build "$other" \
    --install "$install" --output "$1" > /tmp/identity.log 2>&1
}
if build_other /tmp/links-out; then fail "built $other over the archive of $url"; fi
grep -Fq "is the archive of $url, not $other" /tmp/identity.log ||
  {
    cat /tmp/identity.log
    fail 'a build over another archive was refused for another reason'
  }
if build_other /tmp/links-out/inside; then fail "built $other inside the archive of $url"; fi
grep -Fq 'overlaps the archive of example.org/2015' /tmp/identity.log ||
  {
    cat /tmp/identity.log
    fail 'a build inside another archive was refused for another reason'
  }
python3 -c 'import json, sys; assert json.load(open(sys.argv[1]))["url"] == sys.argv[2]' \
  /tmp/links-out/.archive/report.json "$url" || fail 'a refused build changed the other archive owner'
[[ ! -e /tmp/links-out/inside ]] || fail 'a refused build wrote inside the other archive'
if ./wp-static-archive list | grep -q 'example.org/2016'; then fail 'a refused build listed its site'; fi
rm -rf /tmp/links-out

echo '=== File inventory: dumps left out, documents held for review ==='
printf 'name,email\n' > "$install/wp-content/uploads/attendees.csv"
printf 'SQLite format 3' > "$install/wp-content/uploads/old-site.sqlite"
if build "$out" > /tmp/review.log 2>&1; then fail 'deployed with a file awaiting review'; fi
grep -Fq 'files need a decision before this is published' /tmp/review.log ||
  {
    cat /tmp/review.log
    fail 'deploy refused for another reason'
  }
[[ ! -f $snippet ]] || fail 'a refused deploy touched nginx'
grep -Fq "this build is in $out.candidate" /tmp/review.log ||
  {
    cat /tmp/review.log
    fail 'a refused first deploy does not say its build is a candidate'
  }
[[ ! -e $out/wp-content/uploads/old-site.sqlite ]] || fail 'the database file was archived'
[[ ! -e $out.candidate/wp-content/uploads/old-site.sqlite ]] || fail 'the database file was archived'
[[ -f $out.candidate/wp-content/uploads/attendees.csv ]] || fail 'the CSV awaiting review was dropped'
grep -Fxq 'remove: wp-content/uploads/attendees.csv' "$out.candidate/.archive/inventory.txt" ||
  fail 'inventory.txt does not suggest a fix-list line for the CSV'
python3 -c 'import json, sys; r = json.load(open(sys.argv[1]))
d = r["deploy"]
assert r["status"] == "refused" and not d["ready"], r
assert len(d["review"]) == 1 and d["review"][0].startswith("wp-content/uploads/attendees.csv"), d
assert r["counts"]["files_excluded"] == 1, r["counts"]' \
  "$out.candidate/.archive/report.json" || fail 'report.json does not hold the CSV for review'
rm -rf "$out.candidate"
mkdir -p /tmp/archive-config/fixes/example.org
printf 'why: an attendee list, never meant to be public\nremove: wp-content/uploads/attendees.csv\n' \
  > /tmp/archive-config/fixes/example.org/2015.txt

echo '=== Go live, protect the page, and verify ==='
build "$out" || {
  tail -n 25 /var/log/nginx/access.log
  cat /var/log/nginx/error.log
  grep -m 1 -F 'Static archive of' "$(live)/index.html" || true
  fail 'initial archive build failed'
}
await_page "$url" 'Static archive of'
# Published into a folder of its own, which the block names; 0755 once published.
[[ $(live) == "$out".builds/*/2015 && ! -e $out ]] ||
  fail "the deploy published $(live), not a folder of its own in $out.builds"
grep -Fxq "    root $(dirname "$(live)");" "$snippet" || fail 'the block does not name the published folder'
[[ $(stat -c %a "$(live)") == 755 ]] || fail "the published folder is $(stat -c %a "$(live)"), not 755"
await_page "${url}about/" 'Original page content.'
./wp-static-archive list 2015 | grep -Eq '^example.org/2015 +live +http://example.org/2015/$' ||
  {
    ./wp-static-archive list
    fail 'the deploy did not put the site in the list as live'
  }
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); assert r["install"]==sys.argv[2], r["install"]' \
  "$(live)/.archive/report.json" "$install" || fail 'report.json does not name the install'
gallery=$(curl -fsS "${url}gallery/")
for color in red blue; do
  [[ $gallery == *"$color.png"* ]] || fail "archived gallery lost $color.png"
  [[ -n $(find "$(live)/wp-content/uploads" -name "$color.png" -print -quit) ]] ||
    fail "archive did not retain the $color image"
done
grep -Fq 'Protected archive text.' "$(live)/protected/index.html" ||
  fail 'archive did not keep the protected page text'
[[ $(status "${url}protected/") == 401 ]] || fail 'archive did not require authentication'
python3 - "$(live)/.archive/report.json" << 'PY' || fail 'report.json does not describe the live build'
import json, sys
r = json.load(open(sys.argv[1]))
assert r['status'] == 'live', r['status']
assert r['schema_version'] == 1 and r['copy_mode'] == 'copy', r
assert r['deploy']['ready'] and not r['deploy']['errors'], r['deploy']
assert r['counts']['pages'] > 0 and r['counts']['unpublished'] == 0, r['counts']
assert r['counts']['protected_paths'] == 1, r['counts']
assert 'modernize.txt' in r['reports'], r['reports']
PY
[[ $(status "${url}.archive/report.json") == 403 ]] || fail 'nginx served .archive/'
python3 - "$(live)/.archive/routes.json" << 'PY' || fail 'routes.json does not list the protected page and redirects'
import json, sys
r = json.load(open(sys.argv[1]))
assert r['schema_version'] == 1 and r['deny'] == ['dotfiles', 'php'], r
assert r['path'] == '/2015/' and r['protected'] == ['/2015/protected/'], r
assert {x['from'] for x in r['redirects'] if x['source'] == 'redirection'} >= \
    {'/2015/old-about/', '/2015/old-gallery/'}, r['redirects']
assert [x for x in r['redirects'] if x['from'] == '/2015/trackback-post/trackback/'] == \
    [{'from': '/2015/trackback-post/trackback/', 'to': '/2015/trackback-post/',
      'code': 301, 'source': 'moved'}], r['redirects']
PY
./wp-static-archive verify 2015 | tee /tmp/verify.log || {
  cat "${XDG_STATE_HOME:-$HOME/.local/state}/wp-static-archive/verify/example.org_2015.txt" || true
  fail 'verify found problems'
}
awk '$1 == "example.org/2015" && $NF == 0 { found=1 } END { exit !found }' /tmp/verify.log ||
  fail 'verify did not report zero problems for example.org/2015'

echo '=== A refused rebuild never serves what it was refused for ==='
# A new document awaiting review: the rebuild is refused, and at no moment while
# it runs does nginx serve the document (the archive it would replace is live).
printf 'draft minutes\n' > "$install/wp-content/uploads/minutes.docx"
cp "$snippet" /tmp/before-refused.conf
build "$out" > /tmp/refused-rebuild.log 2>&1 &
pid=$!
served=0
polls=0
while kill -0 "$pid" 2> /dev/null; do
  [[ $(status "${url}wp-content/uploads/minutes.docx") == 200 ]] && served=1
  polls=$((polls + 1))
  sleep 0.1
done
if wait "$pid"; then
  cat /tmp/refused-rebuild.log
  fail 'deployed with a new file awaiting review'
fi
grep -Fq 'files need a decision before this is published' /tmp/refused-rebuild.log ||
  {
    cat /tmp/refused-rebuild.log
    fail 'the rebuild was refused for another reason'
  }
((polls > 10)) || fail "the refused rebuild ended before it could be watched ($polls polls)"
((served == 0)) || fail 'the document awaiting review was served during the refused rebuild'
cmp /tmp/before-refused.conf "$snippet" || fail 'a refused rebuild left the nginx snippet changed'
[[ ! -e $(live)/wp-content/uploads/minutes.docx ]] || fail 'the refused build reached the live archive'
[[ -f $out.candidate/wp-content/uploads/minutes.docx ]] || fail 'the refused build was not kept next to the live one'
grep -Fq "$(live) is as it was; this build is in $out.candidate" /tmp/refused-rebuild.log ||
  {
    cat /tmp/refused-rebuild.log
    fail 'the refusal does not say where the build is'
  }
python3 -c 'import json, sys; r = json.load(open(sys.argv[1]))
assert r["status"] == "refused" and not r["deploy"]["ready"], r["status"]' \
  "$out.candidate/.archive/report.json" || fail 'the kept build is not reported as refused'
[[ $(stat -c %a "$out.candidate") == 700 && $(stat -c %a "$(live)") == 755 ]] ||
  fail "the kept build is $(stat -c %a "$out.candidate"), the live archive $(stat -c %a "$(live)"); expected 700 and 755"
# What a deploy refused for: the same inventory, read from the kept build.
./wp-static-archive inventory 2015 --candidate > /tmp/inventory-candidate.log 2>&1 ||
  {
    cat /tmp/inventory-candidate.log
    fail 'inventory --candidate failed'
  }
if ! grep -Eq '^example\.org/2015 \(candidate\): .* 1 awaiting review$' /tmp/inventory-candidate.log ||
  ! grep -Fq 'wp-content/uploads/minutes.docx' /tmp/inventory-candidate.log; then
  cat /tmp/inventory-candidate.log
  fail 'inventory --candidate does not hold the document for review'
fi
[[ $(status "${url}wp-content/uploads/minutes.docx") == 404 ]] || fail 'the document is served after the refusal'
await_page "${url}about/" 'Original page content.'
rm -f "$install/wp-content/uploads/minutes.docx"
rm -rf "$out.candidate"

echo '=== Serve redirects imported from Redirection ==='
check_redirect() {
  local headers
  headers=$(curl -sS --max-time 5 -D - -o /dev/null "${url}$1" | tr -d '\r')
  [[ $headers == "HTTP/1.1 $2 "* ]] || fail "expected HTTP $2 for $1"
  grep -Eiq "^Location: (http://example[.]org)?/2015/$3$" <<< "$headers" ||
    fail "expected $1 to redirect to /2015/$3"
}
check_redirect old-about/ 301 about/
check_redirect old-gallery/ 302 gallery/
# A trackback address is rejected from the mirror, so it has no file; the
# redirect WordPress sends is in routes.json, and the link is not broken.
check_redirect trackback-post/trackback/ 301 trackback-post/
grep -Fxq 'trackback-post/trackback' "$(live)/.archive/missing.txt" &&
  fail 'the trackback link is still reported as a broken link'
[[ ! -e "$(live)/trackback-post/trackback/index.html" ]] ||
  fail 'the archive gained a page for the trackback address'
[[ $(curl -fsSL --max-time 5 "${url}trackback-post/trackback/") == *'The trackback post.'* ]] ||
  fail 'following the trackback link did not reach the post'

echo '=== Rebuild the same archive and preserve a hand-edited nginx rule ==='
sed -i '/    index index.html;/a\    location = /2015/hand-edited/ { return 204; }' "$snippet"
cp "$snippet" /tmp/hand-edited.conf
nginx -s reload
previous=$(live)
cp -a "$previous" /tmp/first-archive
build "$out"
# A folder of its own again. The previous one stays: nginx's old workers may
# still read it (a later publish removes it once they are gone).
[[ $(live) != "$previous" && $(live) == "$out".builds/*/2015 ]] || fail "the rebuild published $(live)"
[[ -f $previous/index.html ]] || fail "the previous archive went from $previous while nginx may still read it"
[[ $(generation) == "$(basename "$(dirname "$(live)")")" ]] ||
  fail "nginx says it serves build $(generation), not $(dirname "$(live)")"
python3 "$fixture/compare-archives.py" /tmp/first-archive "$(live)"
awk '/^# BEGIN static-archive /,/^# END static-archive /' /tmp/hand-edited.conf > /tmp/first-block
awk '/^# BEGIN static-archive /,/^# END static-archive /' "$snippet" > /tmp/rebuilt-block
# The hand edit stays; only the root changes, to the new folder (and the line
# that says which build it serves).
cmp <(grep -v -e '^    root ' -e 'wp-static-archive-generation' /tmp/first-block) \
  <(grep -v -e '^    root ' -e 'wp-static-archive-generation' /tmp/rebuilt-block) ||
  fail 'rebuild changed the hand-edited nginx block'
grep -Fxq "    root $(dirname "$(live)");" /tmp/rebuilt-block || fail 'the kept block does not serve the new folder'
[[ $(status "${url}hand-edited/") == 204 ]] || fail 'nginx did not serve the hand-edited rule'

echo '=== Build a candidate next to the live archive ==='
# Only a candidate or a deploy may rebuild a path that is already static.
if ./wp-static-archive build 2015 --output /tmp/plain > /tmp/plain.log 2>&1; then
  fail 'a plain build rebuilt a static path'
fi
grep -Fq 'wp-static-archive candidate example.org/2015' /tmp/plain.log || {
  cat /tmp/plain.log
  fail 'plain build refused for another reason'
}
# The command never asks for this; the build itself must refuse it too.
if ./lib/build.sh --candidate "$url" "$install" "$out" > /tmp/into-live.log 2>&1; then
  fail 'a candidate was built into the live archive'
fi
grep -Fq 'is the live archive' /tmp/into-live.log || {
  cat /tmp/into-live.log
  fail 'refused for another reason'
}
wp post update "$about" --post_content='Candidate page content.'
cp "$snippet" /tmp/before-candidate.conf
PROTECTED_CONTENT=archive timeout --kill-after=5s 90s ./wp-static-archive candidate 2015 \
  > /tmp/candidate.log 2>&1 &
pid=$!
# While it builds, WordPress answers only the tool (with its token); the public
# keeps the archive.
gated=0
leaked=0
routed=0
token_of() {
  # Match the literal nginx variable in the snippet.
  # shellcheck disable=SC2016
  sed -n 's/.*\$http_x_wp_static_archive = "\([0-9a-f]*\)".*/\1/p' "$snippet"
}
while kill -0 "$pid" 2> /dev/null; do
  grep -q 'requests with this run' "$snippet" && gated=1
  # With the token, WordPress answers: pages, and addresses that are neither a
  # file nor end in / or .php (a slash-less page here, which WordPress
  # redirects; NextGEN's nggallery/page/2). But only what a crawl needs: not the
  # admin, the login page, XML-RPC or the REST API, and no POST but the
  # password form's; those get the archive, as without the token.
  token=$(token_of)
  if [[ -n $token && $routed == 0 ]]; then
    th=(-H "X-WP-Static-Archive: $token")
    tpage=$(curl -fsS --max-time 5 "${th[@]}" "${url}about/" 2> /dev/null) || tpage=
    tbare=$(curl -sS --max-time 5 -o /dev/null -D - "${th[@]}" "${url}about" 2> /dev/null | tr -d '\r') || tbare=
    # Right after the snippet is written nginx may not have reloaded yet, so a
    # static answer only means "not yet" (the tool retries the same way, step
    # 3a2); after the loop, routed=0 fails. Once pages come from WordPress,
    # the rest must answer as the route says.
    if [[ $(token_of) == "$token" && $tpage == *'Candidate page content.'* && $tpage != *'Static archive of'* ]]; then
      grep -qi '^X-Redirect-By: WordPress' <<< "$tbare" ||
        fail "with the token, ${url}about did not reach WordPress: $tbare"
      for denied in wp-json wp-json/wp/v2/users 'wp-admin/' wp-login.php xmlrpc.php '?rest_route=/wp/v2/users'; do
        tbody=$(curl -sS --max-time 5 "${th[@]}" "${url}$denied" 2> /dev/null) || tbody=
        tcode=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "${th[@]}" "${url}$denied" 2> /dev/null) || tcode=
        [[ $tcode != 200 || $tbody == *'Static archive of'* ]] ||
          fail "with the token, ${url}$denied reached WordPress ($tcode)"
      done
      tpost=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "${th[@]}" -d 'x=1' "${url}about/" 2> /dev/null) || tpost=
      [[ $tpost != 200 ]] || fail "with the token, a POST to ${url}about/ reached WordPress"
      routed=1
    fi
  fi
  page=$(curl -fsS --max-time 5 "${url}about/" 2> /dev/null) || page=
  [[ -z $page || $page == *'Static archive of'* ]] || leaked=1
  sleep 0.2
done
wait "$pid" || {
  cat /tmp/candidate.log
  fail 'candidate build failed'
}
grep -Fq 'wp-static-archive compare --candidates example.org/2015 shows' /tmp/candidate.log ||
  {
    tail -n 5 /tmp/candidate.log
    fail 'the candidate does not name the site in its closing hint'
  }
((leaked == 0)) || fail 'the public got WordPress while a candidate was built'
((gated == 1)) || fail 'never saw the temporary route for the candidate'
((routed == 1)) || fail 'never got WordPress through the temporary route'
cmp /tmp/before-candidate.conf "$snippet" || fail 'a candidate left the nginx snippet changed'
grep -Fq 'Candidate page content.' "$out.candidate/about/index.html" || fail 'the candidate lacks the new content'
grep -Fq 'Protected archive text.' "$out.candidate/protected/index.html" ||
  fail 'the candidate could not unlock the protected page through the token route'
grep -Fq 'Original page content.' "$(live)/about/index.html" || fail 'a candidate changed the live archive'
await_page "${url}about/" 'Original page content.'
python3 - "$out.candidate/.archive/report.json" << 'PY' || fail 'report.json does not describe a candidate'
import json, sys
r = json.load(open(sys.argv[1]))
assert r['status'] == 'candidate' and r['deploy']['ready'], (r['status'], r['deploy'])
# The password form's POST still gets through the narrowed route.
assert r['counts']['protected_in_wordpress'] == 1 and r['counts']['protected_not_unlocked'] == 0, r['counts']
PY
# Private until published: 0700 at the top, and no address reaches it (nginx's
# workers couldn't read it anyway; this checks no route even tries).
[[ $(stat -c %a "$out.candidate") == 700 ]] || fail "the candidate is $(stat -c %a "$out.candidate"), not 700"
for path in 2015.candidate/about/ 2015/../2015.candidate/about/ 2015/..%2F2015.candidate/about/ \
  2015.candidate/.archive/report.json; do
  page=$(curl -sS --path-as-is --max-time 5 "http://example.org/$path" 2>&1) || true
  [[ $page != *'Candidate page content.'* && $page != *'"status": "candidate"'* ]] ||
    fail "the candidate is served at /$path"
done
# Checked before it is published, the same way as an archive.
./wp-static-archive verify 2015 --candidate > /tmp/verify-candidate.log 2>&1 || {
  cat /tmp/verify-candidate.log
  cat "$XDG_STATE_HOME/wp-static-archive/verify/example.org_2015.candidate.txt" || true
  fail 'verify --candidate found problems'
}
[[ -f $XDG_STATE_HOME/wp-static-archive/verify/example.org_2015.candidate.json ]] ||
  fail 'verify --candidate did not write its own report'
grep -Fq "archive $out.candidate vs install" "$XDG_STATE_HOME/wp-static-archive/verify/example.org_2015.candidate.txt" ||
  fail 'verify --candidate checked something other than the candidate'
wp post update "$about" --post_content='Original page content.'
rm -rf "$out.candidate"

echo '=== Publish a candidate as it is; a page it protects is never served open ==='
# Members is public in the live archive. In the candidate it has new text,
# password-protected in WordPress, so behind the archive's login. Requests in a
# loop across the promote never get the new text without the login: not
# before (it isn't published), during (no block ever serves the new folder
# with the old rules) or after.
members=$(wp post create --post_type=page --post_status=publish --post_title='Members' \
  --post_content='Members page, open.' --porcelain)
build "$out" > /tmp/members.log 2>&1 || {
  cat /tmp/members.log
  fail 'deploy with the open members page failed'
}
await_page "${url}members/" 'Members page, open.'
wp post update "$members" --post_content='Members page, new and closed.' \
  --post_password="$(php -r 'echo bin2hex(random_bytes(8));')"
if ./wp-static-archive deploy 2015 --candidate > /tmp/no-candidate.log 2>&1; then
  fail 'deploy --candidate published without a candidate'
fi
grep -Fq "has no candidate in $out.candidate" /tmp/no-candidate.log ||
  {
    cat /tmp/no-candidate.log
    fail 'deploy --candidate without one was refused for another reason'
  }
PROTECTED_CONTENT=archive timeout --kill-after=5s 90s ./wp-static-archive candidate 2015 > /tmp/members-candidate.log 2>&1 ||
  {
    cat /tmp/members-candidate.log
    fail 'the members candidate failed'
  }
grep -Fq 'Members page, new and closed.' "$out.candidate/members/index.html" ||
  fail 'the candidate did not unlock the members page'
# A hand-written location that would serve the page open is refused: nginx -t
# would pass it.
cp "$snippet" /tmp/before-promote.conf
sed -i '/    index index.html;/a\    location ^~ /2015/members/ { expires 1d; }' "$snippet"
nginx -t -q && nginx -s reload
cp "$snippet" /tmp/open-members.conf
if ./wp-static-archive deploy 2015 --candidate > /tmp/open-promote.log 2>&1; then
  fail 'published a candidate whose kept block serves its protected page open'
fi
grep -Fq "without the archive's login: location ^~ /2015/members/ {" /tmp/open-promote.log ||
  {
    cat /tmp/open-promote.log
    fail 'the open members page was refused for another reason'
  }
cmp /tmp/open-members.conf "$snippet" || fail 'a refused promote changed the snippet'
[[ -d $out.candidate/.archive ]] || fail 'a refused promote moved the candidate'
cp /tmp/before-promote.conf "$snippet"
nginx -s reload
await_page "${url}members/" 'Members page, open.'
previous=$(live)
./wp-static-archive deploy 2015 --candidate > /tmp/promote.log 2>&1 &
pid=$!
leaked=0
polls=0
while kill -0 "$pid" 2> /dev/null; do
  page=$(curl -sS --max-time 5 "${url}members/" 2> /dev/null) || page=
  [[ $page == *'new and closed'* ]] && leaked=1
  polls=$((polls + 1))
done
wait "$pid" || {
  cat /tmp/promote.log
  fail 'deploy --candidate failed'
}
# And after it, a while longer.
for ((i = 0; i < 20; i++)); do
  page=$(curl -sS --max-time 5 "${url}members/" 2> /dev/null) || page=
  [[ $page == *'new and closed'* ]] && leaked=1
done
((leaked == 0)) || fail 'the page the candidate protects was served without the login'
((polls > 5)) || fail "the promote ended before it could be watched ($polls polls)"
[[ $(status "${url}members/") == 401 ]] || fail 'the promoted archive does not ask for the login'
grep -Fq 'published http://example.org/2015/ as it was built' /tmp/promote.log ||
  {
    cat /tmp/promote.log
    fail 'deploy --candidate does not say what it published'
  }
# The candidate itself, as it was, in a folder of its own; the previous one stays.
[[ $(live) == "$out".builds/*/2015 && $(live) != "$previous" && -d $previous && ! -e $out.candidate ]] ||
  fail "after the promote the archive is $(live) (was $previous)"
grep -Fq 'Members page, new and closed.' "$(live)/members/index.html" || fail 'the promoted folder is not the candidate'
[[ $(stat -c %a "$(live)") == 755 ]] || fail "the promoted folder is $(stat -c %a "$(live)"), not 755"
python3 -c 'import json, sys; r = json.load(open(sys.argv[1])); assert r["status"] == "live", r["status"]' \
  "$(live)/.archive/report.json" || fail 'the promoted report is not marked live'
await_page "${url}about/" 'Original page content.'

echo '=== A candidate is looked at again before it is published; old builds go when nginx is done ==='
# A copy of the live archive: the same front page, time and size (so the same
# ETag). A file added after it was built needs a decision first.
previous=$(live)
cp -a "$previous" "$out.candidate"
echo 'DROP TABLE wp_users;' > "$out.candidate/wp-content/uploads/dump.sql"
if ./wp-static-archive deploy 2015 --candidate > /tmp/dump-promote.log 2>&1; then
  fail 'published a candidate with a database dump added after it was built'
fi
grep -Fq 'need a decision now' /tmp/dump-promote.log ||
  {
    cat /tmp/dump-promote.log
    fail 'the added dump was refused for another reason'
  }
[[ $(live) == "$previous" ]] || fail 'a refused promote changed the live archive'
rm "$out.candidate/wp-content/uploads/dump.sql"
quiet_nginx
./wp-static-archive deploy 2015 --candidate > /tmp/same-promote.log 2>&1 ||
  {
    cat /tmp/same-promote.log
    fail 'the identical candidate was not published'
  }
[[ $(live) != "$previous" && $(generation) == "$(basename "$(dirname "$(live)")")" ]] ||
  fail "the live check passed, but nginx serves build $(generation), not $(dirname "$(live)")"
# Before its reload no nginx worker served an older configuration, so the
# builds before the previous one are gone; the previous one stays.
builds=("$out".builds/*)
[[ ${#builds[@]} == 2 && -d $previous ]] || fail "after the promote the builds are: ${builds[*]}"
[[ $(status "${url}members/") == 401 ]] || fail 'the copied archive does not ask for the login'

echo '=== Verify detects a missing page and missing text ==='
verify_problem() {
  local result=0
  ./wp-static-archive verify 2015 > /tmp/verify-broken.log || result=$?
  ((result == 1)) || fail "expected verify to exit 1 for $1, got $result"
  local report="$XDG_STATE_HOME/wp-static-archive/verify/example.org_2015.txt"
  grep -F "$1  page $about $url"'about/' "$report" ||
    fail "verify did not report $1 for About"
  python3 - "${report%.txt}.json" "$1" << 'PY' || fail "verify's JSON report does not list $1"
import json, sys
r = json.load(open(sys.argv[1]))
assert not r['ok'] and r['problems'] >= 1, r
assert any(l.startswith(sys.argv[2]) for l in r['problem_lines']), r['problem_lines']
PY
}
mv "$(live)/about/index.html" /tmp/about.html
verify_problem 'MISSING PAGE'
cp /tmp/about.html "$(live)/about/index.html"
sed -i 's/Original page content[.]//' "$(live)/about/index.html"
verify_problem 'TEXT MISSING'
mv /tmp/about.html "$(live)/about/index.html"

echo '=== Refuse to make WordPress public; stop before mirroring when it is not routed ==='
cp "$config" /tmp/live.conf
cp "$snippet" /tmp/live-snippet.conf
# Keep the static include, but with no PHP backend available for a rebuild.
cat > "$config" << 'NGINX'
server {
    listen 80;
    server_name example.org;
    root /srv/www;
    include snippets/static-archive-example.org.conf;
    location = / { return 200 "Unrelated root site"; }
    location / { return 302 /; }
}
NGINX
nginx -s reload
# No PHP backend to route this run's requests to: the only way to rebuild is to
# give the path back to WordPress for everyone. Refused, before anything changes.
if build "$out" > /tmp/nobackend.log 2>&1; then
  fail 'a rebuild without a PHP backend was deployed'
fi
if ! grep -Fq 'needs WordPress to answer for it without the public seeing it' /tmp/nobackend.log ||
  ! grep -Fq 'PUBLIC_REBUILD=1' /tmp/nobackend.log; then
  cat /tmp/nobackend.log
  fail 'the rebuild without a PHP backend was refused for another reason'
fi
! grep -Fq 'mirroring' /tmp/nobackend.log || fail 'wget started without a PHP backend'
cmp /tmp/live-snippet.conf "$snippet" || fail 'the refused rebuild changed the nginx snippet'
# PUBLIC_REBUILD=1 takes the block out; with WordPress not routed at all, the
# probe stops the build before wget runs.
if PUBLIC_REBUILD=1 build "$out" > /tmp/probe.log 2>&1; then
  fail 'build succeeded with WordPress routing absent'
fi
cat /tmp/probe.log
grep -Fq 'not a WordPress page' /tmp/probe.log || fail 'missing the pre-mirror WordPress diagnostic'
if grep -Fq 'mirroring' /tmp/probe.log; then
  fail 'wget started despite the wrong route'
fi
cmp /tmp/live-snippet.conf "$snippet" || fail 'routing probe changed the nginx snippet'
await_page "${url}about/" 'Original page content.'

echo '=== A publish that fails leaves the live archive and nginx as they were ==='
cp /tmp/live.conf "$config"
nginx -s reload
wp post update "$about" --post_content='Rebuilt page content.'
previous=$(live)
if NGINX_TEST="$fixture/fail-after-swap.sh" SNIPPET="$snippet" \
  build "$out" > /tmp/rollback.log 2>&1; then
  fail 'build succeeded despite the injected nginx failure'
fi
cat /tmp/rollback.log
grep -Fq 'Injected nginx test failure with the new build in the block.' /tmp/rollback.log ||
  fail 'build failed, but not at the injected nginx test'
[[ $(live) == "$previous" ]] || fail "a failed publish changed the list of sites to $(live)"
grep -Fq 'Original page content.' "$previous/about/index.html" || fail 'the live archive was changed'
failed=("$out".failed-????????-??????)
[[ ${#failed[@]} == 1 ]] || fail 'expected one retained failed build'
grep -Fq 'Rebuilt page content.' "${failed[0]}/about/index.html" ||
  fail 'retained failed build lacks the rebuilt content'
[[ $(stat -c %a "${failed[0]}") == 700 ]] || fail 'the failed build is not private'
# nginx never served it (nginx -t failed before the reload), so it left the builds.
! grep -rlqF 'Rebuilt page content.' "$out".builds || fail 'a failed publish left its build in the builds'
cmp /tmp/live-snippet.conf "$snippet" || fail 'rollback did not restore the nginx snippet'
await_page "${url}about/" 'Original page content.'

echo '=== Bound the bare e-mail crawl on plain permalinks ==='
wp post update "$protected" --post_status=draft
wp post update "$members" --post_status=draft
wp option update permalink_structure ''
wp rewrite flush
wp post update "$first_post" --post_content='Contact <a href="contact@example.org">the archive team</a>.'
cp "$fixture/nginx.conf" "$config"
rm "$snippet"
# Plain permalinks serve the front page for these paths. Give the first
# relative link a trailing slash so wget resolves the next one beneath it.
# nginx expands $uri when serving the redirect.
# shellcheck disable=SC2016
sed -i '/    location \/ {/i\    location ~ /contact@example\\.org$ { return 301 $uri/; }\n' "$config"
nginx -t -q
nginx -s reload
await_page "${url}contact@example.org/contact@example.org/" 'href="contact@example.org"'
# Exclude the fixture check above from the access log for the crawl assertion.
: > /var/log/nginx/access.log
plain=/srv/plain/2015
plain_status=0
build "$plain" || plain_status=$?
if grep -Fq '/contact@example.org/contact@example.org' /var/log/nginx/access.log; then
  fail 'wget followed the bare e-mail into nested paths'
fi
((plain_status == 0)) || fail "plain-permalink build exited with status $plain_status"
# Not even the first step: the address without a slash is rejected too, so
# WordPress's redirect to the slashed form never happens.
if grep -Fq '"GET /2015/contact@example.org' /var/log/nginx/access.log; then
  fail 'wget requested the bare e-mail address'
fi
# The fixture was crawled: the post with the address is in the archive, and
# fixup.py made the address a mailto: link.
grep -rlqF 'href="mailto:contact@example.org"' "$(live)" --include='*.html' ||
  fail 'the bare e-mail fixture did not end up as a mailto: link'
await_page "$url" 'Static archive of'
curl -fsS --max-time 5 "${url}?page_id=5" -o /tmp/plain-about.html
[[ $(live) == "$plain".builds/*/2015 ]] || fail "the plain-permalink deploy published $(live)"
cmp "$(live)/index.html@page_id=5.html" /tmp/plain-about.html ||
  fail 'nginx did not serve index.html@page_id=5.html for ?page_id=5'
await_page "$url?p=$first_post" 'the archive team'

echo '=== Build WordPress at the root of a site, with a block theme ==='
root_url=http://root.example.org/
root_install=/srv/root
root_out=/srv/root-archive
rwp() { command wp --path="$root_install" "$@"; }
root_build() { timeout --kill-after=5s 120s ./wp-static-archive "$@"; }
root_args=("$root_url" --install "$root_install" --output "$root_out")
mkdir -p "$root_install"
cp -a /usr/src/wordpress/. "$root_install/"
rwp config create --dbname=wordpress --dbprefix=root_ --dbhost=db --dbuser=root --dbpass='' --skip-check
rwp core install --url="$root_url" --title='Root Blog' --admin_user=fixture \
  --admin_email=fixture@example.org --skip-email > /dev/null
rwp theme activate twentytwentyfive
[[ $(rwp eval 'echo wp_is_block_theme() ? "block" : "classic";') == block ]] ||
  fail 'the root fixture does not use a block theme'
rwp rewrite structure '/%year%/%postname%/'
# The default "Hello world!" post keeps its approved comment.
rwp post create --post_status=publish --post_title='Block Post' --post_date='2024-03-01 10:00:00' \
  --post_content='<!-- wp:columns --><div class="wp-block-columns"><!-- wp:column --><div class="wp-block-column"><!-- wp:paragraph --><p>Left column text.</p><!-- /wp:paragraph --></div><!-- /wp:column --><!-- wp:column --><div class="wp-block-column"><!-- wp:quote --><blockquote class="wp-block-quote"><!-- wp:paragraph --><p>A quoted line.</p><!-- /wp:paragraph --></blockquote><!-- /wp:quote --></div><!-- /wp:column --></div><!-- /wp:columns --><!-- wp:paragraph --><p>Root fixture marker.</p><!-- /wp:paragraph --><!-- wp:paragraph --><p>A <a href="https://web.archive.org/web/2017/http://example.org/feed/">snapshot of an old feed</a>.</p><!-- /wp:paragraph -->' \
  --post_category="$(rwp term create category Events --porcelain)" --tags_input=archive > /dev/null
parent=$(rwp post create --post_type=page --post_status=publish --post_title='Projects' \
  --post_content='<!-- wp:paragraph --><p>All the projects.</p><!-- /wp:paragraph -->' --porcelain)
rwp post create --post_type=page --post_status=publish --post_title='Old Project' --post_parent="$parent" \
  --post_content='<!-- wp:paragraph --><p>A project page no menu links to.</p><!-- /wp:paragraph -->' > /dev/null
mkdir -p /tmp/archive-config/fixes/root.example.org
printf 'why: the root fix list is found under _root.txt\nfind: Root fixture marker.\nreplace: Fixed by the root fix list.\n' \
  > /tmp/archive-config/fixes/root.example.org/_root.txt
cp "$fixture/nginx-root.conf" /etc/nginx/sites-enabled/root.example.org
nginx -t -q
nginx -s reload
await_page "${root_url}projects/old-project/" 'A project page no menu links to.'

if root_build deploy "${root_args[@]}" > /tmp/root-deploy.log 2>&1; then
  fail 'a root install was deployed'
fi
grep -Fq 'not supported yet' /tmp/root-deploy.log || {
  cat /tmp/root-deploy.log
  fail 'root deploy refused for another reason'
}
mkdir "$root_install/blog" && touch "$root_install/blog/wp-config.php"
if root_build build "${root_args[@]}" > /tmp/root-nested.log 2>&1; then
  fail 'a root install with another install below it was built'
fi
grep -Fq "other WordPress installs live below $root_install" /tmp/root-nested.log ||
  {
    cat /tmp/root-nested.log
    fail 'nested install refused for another reason'
  }
rm -r "$root_install/blog"
[[ ! -e $root_out ]] || fail 'a refused root build left an output folder'

root_build build "${root_args[@]}" | tee /tmp/root-build.log ||
  fail 'root build failed'
if ! grep -Fq 'location ^~ / {' /tmp/root-build.log || ! grep -Fq "root $root_out;" /tmp/root-build.log; then
  fail 'root build did not print a block for /'
fi
[[ ! -e /etc/nginx/snippets/static-archive-root.example.org.conf ]] || fail 'root build touched nginx'
grep -Fq 'Static archive of' "$root_out/index.html" || fail 'root archive front page is not marked'
grep -Fq 'A project page no menu links to.' "$root_out/projects/old-project/index.html" ||
  fail 'root archive lacks the unlinked child page'
block_post=$(find "$root_out/2024" -path '*block-post/index.html' -print -quit)
[[ -n $block_post ]] || fail 'root archive lacks the block post'
if ! grep -Fq 'Left column text.' "$block_post" || ! grep -Fq 'A quoted line.' "$block_post"; then
  fail 'root archive lost block content'
fi
grep -Fq 'Fixed by the root fix list.' "$block_post" || fail 'root fix list (_root.txt) was not applied'
grep -rqF 'Hi, this is a comment.' "$root_out" --include='*.html' || fail 'root archive lost the comment'
[[ -f $root_out/category/events/index.html && -f $root_out/tag/archive/index.html ]] ||
  fail 'root archive lacks the category or tag page'
for leaked in urls.txt wget.log idmap.tsv mirror exclude.txt; do
  [[ ! -e $root_out/$leaked ]] || fail "build file $leaked ended up in the root archive"
done
[[ -z $(find "$root_out" -name '*.php' -print -quit) ]] || fail 'root archive contains PHP files'
python3 - "$root_out/.archive/report.json" "$root_out/.archive/routes.json" << 'PY' ||
import json, sys
r = json.load(open(sys.argv[1]))
assert r['status'] == 'built', r['status']
assert r['counts']['unpublished'] == 0 and r['counts']['missing'] == 0, r['counts']
assert r['counts']['unmarked_pages'] == 0, r['counts']
assert r['counts']['wordpress_links_left'] == 0, r['counts']  # an outside link is not a leftover endpoint
assert json.load(open(sys.argv[2]))['path'] == '/', 'routes.json path'
PY
  fail 'root report.json or routes.json is wrong'
# A second build gives the same archive.
cp -a "$root_out" /tmp/first-root-archive
root_build build root.example.org > /tmp/root-rebuild.log || fail 'root rebuild failed'
python3 "$fixture/compare-archives.py" /tmp/first-root-archive "$root_out"

echo '=== No run leaves its nginx backups behind ==='
# Every build above, deploys, candidates and refusals included, had a backup
# folder (mktemp -d); each goes with its run, unless restoring from it failed.
left=()
for d in /tmp/tmp.*; do
  if [[ -e $d/files || -e $d/snippet.new ]]; then
    left+=("$d")
  fi
done
if ((${#left[@]})); then
  ls -la -- "${left[@]}"
  fail "backup folders left behind: ${#left[@]}"
fi

echo 'All end-to-end scenarios passed.'
