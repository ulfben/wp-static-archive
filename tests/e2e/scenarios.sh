#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

cd /src
fixture=/src/tests/e2e
url=http://example.org/2015/
install=/srv/www/2015
out=/srv/archive/2015
config=/etc/nginx/sites-enabled/example.org
snippet=/etc/nginx/snippets/static-archive-example.org.conf
wp() { command wp --path="$install" "$@"; }
fail() { echo "FAIL: $*" >&2; exit 1; }
status() { curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$1"; }
await_page() {
  local page attempt
  for (( attempt=0; attempt<30; attempt++ )); do
    page=$(curl -fsS --max-time 5 "$1" 2>/dev/null) || page=
    [[ $page == *"$2"* ]] && return
    sleep 1
  done
  fail "expected '$2' at $1"
}
build() {
  timeout --kill-after=5s 90s ./wp-static-archive "$url" "$install" "$1"
}

mkdir -p "$install"
cp -a /usr/src/wordpress/. "$install/"
wp config create --dbname=wordpress --dbhost=db --dbuser=root --dbpass='' --skip-check
wp core install --url="$url" --title='Example Archive' --admin_user=fixture \
  --admin_email=fixture@example.org --skip-email >/dev/null
wp rewrite structure '/%postname%/'
wp post delete 1 2 --force
first_post=$(wp post create --post_status=publish --post_title='First Post' \
  --post_content='The first archive post.' --porcelain)
wp post create --post_status=publish --post_title='Second Post' --post_content='The second archive post.'
about=$(wp post create --post_type=page --post_status=publish --post_title='About' \
  --post_content='Original page content.' --porcelain)

# Generate two local images so the gallery exercises actual media files.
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

password=$(php -r 'echo bin2hex(random_bytes(16));')
protected=$(wp post create --post_type=page --post_status=publish --post_title='Protected' \
  --post_content='Protected archive text.' --post_password="$password" --porcelain)
printf '%s\n' "$password" | htpasswd -ci /etc/nginx/htpasswd-example.org fixture
unset password
chgrp www-data /etc/nginx/htpasswd-example.org
chmod 640 /etc/nginx/htpasswd-example.org

# Avoid one worker per host CPU on shared runners.
sed -i 's/^worker_processes auto;/worker_processes 2;/' /etc/nginx/nginx.conf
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

echo '=== Go live, protect the page, and verify ==='
build "$out" || {
  tail -n 25 /var/log/nginx/access.log
  cat /var/log/nginx/error.log
  grep -m 1 -F 'Static archive of' "$out/index.html" || true
  fail 'initial archive build failed'
}
await_page "$url" 'Static archive of'
await_page "${url}about/" 'Original page content.'
gallery=$(curl -fsS "${url}gallery/")
for color in red blue; do
  [[ $gallery == *"$color.png"* ]] || fail "archived gallery lost $color.png"
  [[ -n $(find "$out/wp-content/uploads" -name "$color.png" -print -quit) ]] ||
    fail "archive did not retain the $color image"
done
grep -Fq 'Protected archive text.' "$out/protected/index.html" ||
  fail 'archive did not keep the protected page text'
[[ $(status "${url}protected/") == 401 ]] || fail 'archive did not require authentication'
./wp-static-archive-verify example.org/2015 | tee /tmp/verify.log || {
  cat "${XDG_STATE_HOME:-$HOME/.local/state}/wp-static-archive/verify/example.org_2015.txt" || true
  fail 'verify found problems'
}
awk '$1 == "example.org/2015" && $NF == 0 { found=1 } END { exit !found }' /tmp/verify.log ||
  fail 'verify did not report zero problems for example.org/2015'

echo '=== Stop before mirroring when WordPress routing is absent ==='
cp "$config" /tmp/live.conf
cp "$snippet" /tmp/live-snippet.conf
# Keep the static include, but with no PHP backend available for a rebuild.
cat > "$config" <<'NGINX'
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
if build "$out" >/tmp/probe.log 2>&1; then
  fail 'build succeeded with WordPress routing absent'
fi
cat /tmp/probe.log
grep -Fq 'not a WordPress page' /tmp/probe.log || fail 'missing the pre-mirror WordPress diagnostic'
if grep -Fq 'mirroring' /tmp/probe.log; then
  fail 'wget started despite the wrong route'
fi
cmp /tmp/live-snippet.conf "$snippet" || fail 'routing probe changed the nginx snippet'
await_page "${url}about/" 'Original page content.'

echo '=== Restore the previous archive after a post-swap failure ==='
cp /tmp/live.conf "$config"
nginx -s reload
wp post update "$about" --post_content='Rebuilt page content.'
if NGINX_TEST="$fixture/fail-after-swap.sh" SNIPPET="$snippet" OUT="$out" \
    build "$out" >/tmp/rollback.log 2>&1; then
  fail 'build succeeded despite the injected nginx failure'
fi
cat /tmp/rollback.log
grep -Fq 'Injected nginx test failure after the swap.' /tmp/rollback.log ||
  fail 'build failed, but not at the injected nginx test'
grep -Fq 'Original page content.' "$out/about/index.html" || fail 'previous archive was not restored'
failed=("$out".failed-????????-??????)
[[ ${#failed[@]} == 1 ]] || fail 'expected one retained failed build'
grep -Fq 'Rebuilt page content.' "${failed[0]}/about/index.html" ||
  fail 'retained failed build lacks the rebuilt content'
cmp /tmp/live-snippet.conf "$snippet" || fail 'rollback did not restore the nginx snippet'
await_page "${url}about/" 'Original page content.'

echo '=== Bound the bare e-mail crawl on plain permalinks ==='
wp post update "$protected" --post_status=draft
wp option update permalink_structure ''
wp rewrite flush
wp post update "$first_post" --post_content='Contact <a href="contact@example.org">the archive team</a>.'
cp "$fixture/nginx.conf" "$config"
rm "$snippet"
# Plain permalinks serve the front page for these paths. Give the first
# relative link a trailing slash so wget resolves the next one beneath it.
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
(( plain_status == 0 )) || fail "plain-permalink build exited with status $plain_status"
grep -Fq '"GET /2015/contact@example.org HTTP/' /var/log/nginx/access.log ||
  fail 'wget did not reach the bare e-mail fixture'
await_page "$url" 'Static archive of'
await_page "$url?p=$first_post" 'the archive team'
echo 'All end-to-end scenarios passed.'
