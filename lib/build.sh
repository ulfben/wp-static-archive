#!/usr/bin/env bash
# lib/build.sh: turn one WordPress install into a static HTML copy and, with
# --deploy, serve it with nginx in WordPress's place.
#
# Not run by hand: `wp-static-archive build|deploy|candidate` call it, and keep
# the list of sites. Its flags are internal.
#
# usage: lib/build.sh [--deploy | --candidate] <site-url/> <wp-install-dir> [output-dir]
#   e.g. lib/build.sh https://example.org/2015/ /srv/example.org/public_html/2015
#   output-dir defaults to <site-dir>/static/<path>, here /srv/example.org/static/2015
#   WordPress in a sub-path of the site (/2015/, next to its siblings) can be built
#   and deployed. WordPress at the root of a site (https://example.org/, e.g. in
#   /var/www/blog) can be built; output-dir then defaults to /var/www/static-blog.
#   Deploying a root install is not supported yet: the build prints the nginx
#   block and writes .archive/routes.json, so it can be served by hand.
#
# Default: step 3 only, no sudo. Builds the copy, touches nothing outside the output
# folder, and prints the nginx block instead of installing it. A build needs no
# nginx config, and its
# output dir can be anywhere (e.g. /tmp/out); only an output dir that ends in the
# URL path gets an nginx block printed. The output dir is replaced, so it must be
# empty or an earlier archive (it has .archive/), and outside the install.
#
# --deploy: all five steps. Run it yourself in an SSH session; it asks for your sudo
# password once.
#   1. Pre-flight: refuses if the site config has rules that would override the archive.
#   2. Rebuild: if the path is already served from a static archive, swaps its nginx
#      block for a temporary one that routes the path to WordPress (with the site's
#      own PHP backend), so the mirror sees WordPress again even after the site
#      config's WordPress rules for the path were removed. The static block's text
#      is kept and put back afterwards, so hand edits (e.g. basic auth) survive.
#      Before mirroring, checks that WordPress really answers the path.
#   3. Builds the copy: mirrors every published post and page, copies uploads, strips
#      WordPress-only tags, marks every page as a static archive, checks local links.
#   4. Adds the block to /etc/nginx/snippets/static-archive-<host>.conf, includes that
#      snippet in the site config if it isn't yet, runs nginx -t, reloads.
#   5. Checks the live URL serves the marked copy.
#   Any failure in steps 2-5 puts the previous nginx files and the previous archive
#   folder back and reloads; a failed build is kept as <output-dir>.failed-<time>.
#   The WordPress install is never touched, so rollback is removing the block.
#
# Settings, from the environment or from ~/.config/wp-static-archive/config (a
# shell file of NAME=value lines; the environment wins):
#   ARCHIVED_BY   name in each page's archive note (left out while empty)
#   TOOL_URL      link to this tool in the note (left out while empty)
#   FIXES_DIR     per-site fix lists, <dir>/<host>/<path>.txt (docs/fix-lists.md)
#   CACHE_DIR     converted videos, copied web fonts and link checks, kept between rebuilds
#   EXTERNAL_LINKS  links to other sites: keep (report only, default), annotate,
#                 wayback or off (docs/external-links.md)
#   LINK_HOSTS    per-host decisions for those links (default CONFIG_DIR/link-hosts.txt)
#   LINK_LOOKUP_MINUTES  time per build for Wayback Machine lookups (default 5,
#                 0 for no limit); the next build continues where this one stopped
#   PROTECTED_CONTENT  skip (default): password-protected pages stay out of the
#                 archive, a note in place of the password box; archive: unlock
#                 each with its WordPress password and keep its content behind
#                 the archive's basic-auth login (needs --deploy or a server set
#                 up for routes.json's "protected" paths before it is served)
#   COPY_MODE     copy (default): the archive's files are its own; hardlink: files
#                 from the install, the video cache and fix-list restores are hard
#                 links (no extra disk, but nothing may write through them)
#   PUBLIC_REBUILD=1  a deploy of an already-static path whose PHP backend can't
#                 be found takes the archive's block out while it builds, so
#                 WordPress is public there meanwhile (refused without it)
#   ALLOW_MISSING=1   deploy even with published posts missing from the copy
#   NGINX_DIR, SUDO, NGINX_TEST, NGINX_RELOAD, SKIP_LIVE_CHECK (tests)
set -euo pipefail

# This script's folder (lib/), and the tool's version from the VERSION file next
# to lib/ (everything in this repository): every archived page names it.
HERE=$(dirname "$(readlink -f "$0")")
VERSION=$(tr -d '[:space:]' < "$HERE/../VERSION")

CONFIG_DIR=${WP_STATIC_ARCHIVE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/wp-static-archive}
if [[ -f $CONFIG_DIR/config ]]; then
  ENV_BEFORE=$(declare -p ARCHIVED_BY TOOL_URL FIXES_DIR CACHE_DIR NGINX_DIR SUDO EXTERNAL_LINKS LINK_HOSTS LINK_LOOKUP_MINUTES COPY_MODE PROTECTED_CONTENT 2> /dev/null || true)
  # This is the operator's local configuration file.
  # shellcheck source=/dev/null
  . "$CONFIG_DIR/config"
  eval "$ENV_BEFORE" # the environment wins
fi
ARCHIVED_BY=${ARCHIVED_BY:-}
TOOL_URL=${TOOL_URL:-}
FIXES_DIR=${FIXES_DIR:-$CONFIG_DIR/fixes}
CACHE_DIR=${CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/wp-static-archive}
EXTERNAL_LINKS=${EXTERNAL_LINKS:-keep}
LINK_HOSTS=${LINK_HOSTS:-$CONFIG_DIR/link-hosts.txt}
LINK_LOOKUP_MINUTES=${LINK_LOOKUP_MINUTES:-5}
COPY_MODE=${COPY_MODE:-copy}
PROTECTED_CONTENT=${PROTECTED_CONTENT:-skip}
export COPY_MODE                               # also used by lib/fixup.py
export USER_AGENT="wp-static-archive/$VERSION" # also used by lib/fixup.py

die() {
  echo "error: $*" >&2; exit 1
}
log() { echo "[$(date +%H:%M:%S)] $*"; }
usage="usage: lib/build.sh [--deploy | --candidate | --promote BUILD] <site-url/> <wp-install-dir> [output-dir] (use wp-static-archive)"

# Build (the default), --deploy (build, then serve it), or --candidate: build a
# new copy of a path that is already static next to the live one (by default
# <archive>.candidate), to compare before deploying. A candidate never touches
# the live archive, and nginx ends as it was. --promote BUILD: serve a build
# that is already made (a candidate) as it is, without WordPress.
# A deploy or promote never replaces the folder nginx serves: each published
# build gets a folder of its own, <output-dir>.builds/<time><path>, its block
# names that folder, and the reload is the switch (step 4).
BUILD_ONLY=1
CANDIDATE=0
PROMOTE=0
FROM=""
while [[ ${1:-} == --* ]]; do
  case $1 in
    --deploy) BUILD_ONLY=0 ;;
    --candidate) CANDIDATE=1 ;;
    --promote)
      BUILD_ONLY=0
      PROMOTE=1
      FROM=${2:-}
      [[ -n $FROM ]] || die "--promote needs the build to publish; $usage"; shift
      ;;
    *) die "unknown option $1; $usage" ;;
  esac
  shift
done
[[ $CANDIDATE -eq 0 || $BUILD_ONLY -eq 1 ]] || die "--candidate and --deploy are two different runs; $usage"
[[ $# -eq 2 || $# -eq 3 ]] || die "$usage"
URL=$1
WP=${2%/}
[[ $URL =~ ^https?://([^/]+)(/(.*/)?)$ ]] || die "site URL must end in /"
HOST=${BASH_REMATCH[1]}
URLPATH=${BASH_REMATCH[2]} # example.org, /2015/ (or /)
SUB=${URLPATH%/}           # /2015 (or empty at the root)
SITE_NAME=$HOST$SUB        # its name in the list of sites
[[ $PROMOTE -eq 1 || -f $WP/wp-config.php ]] || die "no wp-config.php in $WP"
[[ $EXTERNAL_LINKS =~ ^(keep|annotate|wayback|off)$ ]] ||
  die "EXTERNAL_LINKS must be keep, annotate, wayback or off (is: $EXTERNAL_LINKS)"
[[ $PROTECTED_CONTENT =~ ^(skip|archive)$ ]] ||
  die "PROTECTED_CONTENT must be skip or archive (is: $PROTECTED_CONTENT)"
[[ $COPY_MODE =~ ^(copy|hardlink)$ ]] || die "COPY_MODE must be copy or hardlink (is: $COPY_MODE)"
[[ $LINK_LOOKUP_MINUTES =~ ^[0-9]+([.][0-9]+)?$ ]] ||
  die "LINK_LOOKUP_MINUTES must be a number of minutes, 0 for no limit (is: $LINK_LOOKUP_MINUTES)"
NEEDS=(wp wget rsync curl perl python3)
[[ $PROMOTE -eq 0 ]] || NEEDS=(curl python3) # nothing is built
[[ $BUILD_ONLY -eq 1 || -n ${NGINX_TEST:-} ]] || NEEDS+=(nginx)
MISSING_TOOLS=()
for t in "${NEEDS[@]}"; do command -v "$t" > /dev/null || MISSING_TOOLS+=("$t"); done
((${#MISSING_TOOLS[@]} == 0)) || die "not installed: ${MISSING_TOOLS[*]} (see Requirements in README.md)"
{ [[ $PROMOTE -eq 1 ]] || { command -v ffmpeg && command -v ffprobe; } > /dev/null; } ||
  echo "warning: ffmpeg/ffprobe not installed; Flash video, if any, stays unplayable" >&2

# nginx locations and helpers.
SUDO=${SUDO-sudo}
NGINX_DIR=${NGINX_DIR:-/etc/nginx}
NGINX_TEST_SET=${NGINX_TEST:-}
NGINX_TEST=${NGINX_TEST:-"$SUDO nginx -t -q"}
NGINX_RELOAD=${NGINX_RELOAD:-"$SUDO systemctl reload nginx"}
SNIPNAME="static-archive-$HOST.conf"
SNIP="$NGINX_DIR/snippets/$SNIPNAME"
BEGIN="# BEGIN static-archive $URLPATH"
END="# END static-archive $URLPATH"

# Document root (what nginx has as `root`) and output dir. Only --deploy needs the
# install and the archive to follow nginx's layout (<root>/<path>); a build can
# read any install and write anywhere.
if [[ $WP == *"$SUB" ]]; then
  DOCROOT=${WP%"$SUB"}
else
  [[ $BUILD_ONLY -eq 1 ]] || die "$WP does not end in $SUB, so nginx's document root is unclear"
  [[ $# -eq 3 ]] || die "$WP does not end in $SUB: give an output dir"
  DOCROOT="" # no nginx config to look for
fi
if [[ -n $SUB ]]; then
  OUT=${3:-$(dirname "$DOCROOT")/static$SUB}
else
  # At the root, the archive is the whole document root: next to the install, not
  # in a shared static/ folder where sub-path archives of other sites live.
  OUT=${3:-$(dirname "$DOCROOT")/static-$(basename "$DOCROOT")}
fi
# An archive's name: <name> for a published build in <name>.builds/<time><path>
# (lib/sites.py base_of), where <name> ends in <path>; any other folder is its
# own name. Candidates go next to the name, <name>.candidate.
base_of() {
  if [[ $1 =~ ^(.+)\.builds/[^/]+(/.+)$ && ${BASH_REMATCH[1]} == *"${BASH_REMATCH[2]}" ]]; then
    printf '%s' "${BASH_REMATCH[1]}"
  else
    printf '%s' "$1"
  fi
}
# The folder this path's nginx block serves now, if it has one.
SERVED=""
[[ -f $SNIP ]] && SERVED=$(awk -v b="$BEGIN" -v e="$END" '$0==b{on=1} $0==e{on=0}
                            on && $1=="root" {sub(/;.*/, "", $2); print $2; exit}' "$SNIP")
# A candidate goes next to the archive it may replace: the folder this path's
# nginx block serves, or else the default one. Never into either, nor into a
# folder of a published build.
LIVE_OUTS=()
if [[ $CANDIDATE -eq 1 ]]; then
  [[ -n $SERVED ]] && LIVE_OUTS+=("$SERVED$SUB" "$(base_of "$SERVED$SUB")")
  [[ -n $DOCROOT && -n $SUB ]] && LIVE_OUTS+=("$(dirname "$DOCROOT")/static$SUB")
  [[ $# -eq 3 ]] || OUT="$(base_of "${LIVE_OUTS[0]:-$OUT}").candidate"
fi
# A deploy goes by the archive's name; its build gets a folder of its own below.
[[ $BUILD_ONLY -eq 1 ]] || OUT=$(base_of "$OUT")
# Absolute and without .. (symlinks kept: nginx serves the path as given).
OUT=$(realpath -ms -- "$OUT")
# The build replaces OUT and deletes what was there, so check what it really is:
# never the install, inside it or around it (with symlinks resolved), and never
# a folder of something else. (A promote reads no install: it may be gone.)
WP_REAL=$(realpath -m -- "$WP")
OUT_REAL=$(realpath -m -- "$OUT")
[[ $PROMOTE -eq 1 ]] || WP_REAL=$(realpath -e -- "$WP")
within() { [[ $1 == "$2" || $1 == "$2"/* || $2 == / ]]; }
within "$OUT_REAL" "$WP_REAL" && die "output dir $OUT is the install or inside it ($WP_REAL)"
within "$WP_REAL" "$OUT_REAL" && die "output dir $OUT holds the install ($WP_REAL)"
for live in "${LIVE_OUTS[@]}"; do
  live=$(realpath -m -- "$live")
  [[ $live == "$OUT_REAL" ]] || within "$OUT_REAL" "$live.builds" || continue
  die "$OUT is the live archive of $URLPATH; a candidate goes next to it
       (leave out the output dir for $(base_of "$live").candidate)"
done
if [[ -e $OUT || -L $OUT ]]; then
  [[ -d $OUT ]] || die "output dir $OUT exists and is not a folder"
  [[ -d $OUT/.archive || -z $(ls -A -- "$OUT") ]] ||
    die "output dir $OUT is not empty and is not an archive (no .archive/ in it).
       A build replaces the whole folder: move it away or pick another output dir."
  # And this site's archive, by its report: never another site's.
  if [[ -n $(ls -A -- "$OUT") ]]; then
    OWNER=$(python3 -I "$HERE/report.py" owner "$OUT" "$URL") ||
      die "$OWNER.
       A build replaces the whole folder, so it only replaces an archive of $URL:
       move it away or pick another output dir."
  fi
fi
# Nor a folder another site in the list has its archive in, around or below.
OVERLAP=$(python3 -I "$HERE/sites.py" overlap --config "$CONFIG_DIR" "$URL" "$OUT") ||
  die "$OVERLAP.
       Each site needs an archive folder of its own: pick another output dir."
# nginx serves the archive with root <dir> and location <path>, so OUT must end
# in the path. A build-only copy elsewhere is fine; routes.json describes it.
SERVABLE=1
[[ $OUT == *"$SUB" ]] || SERVABLE=0
[[ $SERVABLE -eq 1 || $BUILD_ONLY -eq 1 ]] || die "output dir must end in $SUB so nginx can serve it"
STATIC_ROOT=${OUT%"$SUB"}

# Helpers (lib/ next to this script) and the site's fix list.
LIB=$HERE
FIXUP="$LIB/fixup.py"
MODERNIZE="$LIB/modernize.py"
HELPER="$LIB/wp-helper.php"
LINKS="$LIB/links.py"
ROUTES="$LIB/routes.py"
INVENTORY="$LIB/inventory.py"
for f in "$FIXUP" "$MODERNIZE" "$HELPER" "$LINKS" "$ROUTES" "$INVENTORY" "$LIB/viewer.js"; do
  [[ -f $f ]] || die "$f not found (keep lib/ as it is in the repository)"
done
if [[ -n $SUB ]]; then
  FIXES_FILE="$FIXES_DIR/$HOST/$(echo "${SUB#/}" | tr / -).txt"
else
  FIXES_FILE="$FIXES_DIR/$HOST/_root.txt" # no path name to use
fi

# WordPress at the site root: build only, and only when it is the one site there.
# Other WordPress installs below its folder, or archives of other paths on the
# host, would be crawled and copied into it (it holds every path), and their
# links taken for its own.
if [[ -z $SUB ]]; then
  [[ $BUILD_ONLY -eq 1 ]] || die "deploying WordPress at the root of a site is not supported yet.
       Build it (wp-static-archive build); it prints the nginx block, and .archive/routes.json
       lists the redirects and protected paths, so you can serve it by hand."
  NESTED=$(find "$WP" -mindepth 2 -name wp-config.php -not -path '*/wp-content/*' -printf '  %h\n' 2> /dev/null || true)
  [[ -z $NESTED ]] || die "other WordPress installs live below $WP:
$NESTED
       Archiving a root install with others below it is not supported yet."
  if [[ -f $SNIP ]] && awk -v b="$BEGIN" '/^# BEGIN static-archive / && $0 != b { f = 1 } END { exit !f }' "$SNIP"; then
    die "$SNIP already serves archives of other paths on $HOST.
       Archiving the root with other archives on the host is not supported yet."
  fi
fi

WORK=""
BK=""
DIRTY=0
SWAPPED=0
PREV=""
GEN=""
GEN_ROOT=""
GEN_HOME=""
PUBLISHED=""
RELOADED=0
cleanup() {
  local rc=$?
  # A failure after step 3h: the new build is in $OUT and the archive that was
  # live is in $PREV. Swap them back before nginx serves $OUT again.
  if [[ $SWAPPED -eq 1 ]]; then
    local failed
    printf -v failed '%s.failed-%(%Y%m%d-%H%M%S)T' "$OUT" -1
    if mv "$OUT" "$failed" && mv "$PREV" "$OUT"; then
      echo "!! put the previous archive back in $OUT; the failed build is in $failed" >&2
    else
      echo "!! could not put $PREV back in $OUT: do it by hand" >&2
    fi
  fi
  # The nginx backups in $BK go with the run, unless restoring from them failed:
  # then they are what a person needs to put nginx back by hand.
  local keep_bk=0
  if [[ $DIRTY -eq 1 ]]; then
    echo "!! restoring previous nginx files" >&2
    restore_nginx || {
      keep_bk=1
      echo "!! restore failed: check $BK and run nginx -t by hand" >&2
    }
  fi
  # A failure while publishing (step 4): nginx serves the previous archive
  # again (above), which was never touched. A new build nginx never served
  # goes back where it came from (a promoted candidate), or next to the
  # archive to look at. Once the reload has run, nginx may have served it
  # (and may still, if putting nginx back failed): it stays where it is,
  # until a later publish finds nginx done with it.
  if [[ -n $GEN && -e $GEN && $RELOADED -eq 1 ]]; then
    echo "!! not published; the build stays in $GEN, since nginx may have served it" >&2
  elif [[ -n $GEN && -e $GEN ]]; then
    local back=${GEN_HOME:-$OUT.failed-$(date +%Y%m%d-%H%M%S)}
    chmod 700 "$GEN" || true
    if mv -- "$GEN" "$back"; then
      drop_empty "$GEN"
      echo "!! not published; the build is in $back" >&2
    else
      echo "!! could not move $GEN to $back: do it by hand" >&2
    fi
  fi
  [[ -n $WORK ]] && rm -rf "$WORK"
  [[ -n $BK && $keep_bk -eq 0 ]] && rm -rf "$BK"
  exit $rc
}
trap cleanup EXIT

write_root() { $SUDO tee "$1" > /dev/null; } # stdin -> root-owned file
# Replace a root-owned file with what a command prints, when the command reads
# that file itself. Never `cmd FILE | write_root FILE`: tee empties FILE when it
# opens it, and if that comes before cmd has read it, cmd reads nothing. (It
# did: an emptied site config passed nginx -t and took the site off port 80.)
# So the output goes to a file first, and an empty result for a file that
# wasn't empty is refused.
replace_root() {
  local f=$1 new; shift
  new=$(mktemp "$BK/new.XXXX")
  "$@" > "$new" || die "could not write the new $f"
  [[ -s $new || ! -s $f ]] || die "the new $f came out empty; left as it was"
  write_root "$f" < "$new"
}
backup() { # remember a file's current state
  local f=$1 key
  key=${f//\//_}
  [[ -e $BK/$key || -e $BK/$key.absent ]] && return 0
  if [[ -e $f ]]; then cp -p "$f" "$BK/$key"; else touch "$BK/$key.absent"; fi
  echo "$f" >> "$BK/files"
}
restore_nginx() {
  local f key failed=0
  [[ -f $BK/files ]] || return 0
  while read -r f; do
    key=${f//\//_}
    if [[ -e $BK/$key.absent ]]; then
      $SUDO rm -f "$f" && continue
    elif write_root "$f" < "$BK/$key"; then
      continue
    fi
    echo "!! could not restore $f" >&2
    failed=1
  done < "$BK/files" || return 1
  # Cleanup calls this function in an OR-list, where Bash disables errexit.
  # Try every backup and keep them if any file failed to restore.
  ((failed == 0)) || return 1
  if ! $NGINX_TEST; then
    echo "!! restored files fail nginx -t, so nginx was NOT reloaded; check by hand" >&2
    return 1
  fi
  $NGINX_RELOAD || {
    echo "!! nginx did not reload the restored files" >&2; return 1
  }
  DIRTY=0
}
apply_nginx() {
  $NGINX_TEST || die "nginx -t failed"
  $NGINX_RELOAD
}
block_present() { [[ -f $SNIP ]] && grep -qxF "$BEGIN" "$SNIP"; }
extract_block() { awk -v b="$BEGIN" -v e="$END" '$0==b{on=1} on{print} $0==e{on=0}' "$SNIP"; }
without_block() { awk -v b="$BEGIN" -v e="$END" '$0==b{on=1;next} $0==e{on=0;next} !on' "$SNIP"; }
# Site configs (real paths) whose server blocks serve DOCROOT.
site_confs() {
  local c
  [[ -n $DOCROOT ]] || return 0
  for c in "$NGINX_DIR"/sites-enabled/*; do
    [[ -f $c ]] || continue
    grep -qE "^\s*root\s+${DOCROOT//./\\.}/?\s*;" "$c" && readlink -f "$c"
  done | sort -u
}
# The path's nginx block, made from the archive in $OUT alone (lib/routes.py
# block: its .archive/routes.json), so a published build needs nothing else.
new_block() {
  python3 -I "$ROUTES" block --archive "$OUT" --root "$STATIC_ROOT" --from "$WP" \
    --htpasswd "$NGINX_DIR/htpasswd-$HOST" || die "lib/routes.py block failed"
}

# While a path that is already static is rebuilt, WordPress must answer it again,
# but only to this run: the public keeps the archive. The site config may no
# longer route the path to WordPress (its rules had to go when the archive took
# over), so the archive's block gets a private route added, using the site's own
# PHP backend: requests with this run's token in a header go to WordPress, all
# others to the archive as before. The checks run at server level, before nginx
# picks a location, so the archive's own rules (no .php, basic auth) never see
# them. It lives only until step 4, the end of a candidate or a rollback.
# The token opens only what the crawl needs: GET and HEAD, and the one POST it
# makes (the password form, PROTECTED_CONTENT=archive); never wp-admin/, the
# login page, xmlrpc.php or the REST API. (wget sends the header to wherever a
# broken link redirects too; lib/fixup.py doesn't. The token lives only for
# the length of the build.)
TOKEN=""
gated_block() {
  local v rx
  v="wpsa_$(printf '%s' "$SUB" | tr -c 'A-Za-z0-9' _)"
  # The dollar sign is one of the regex metacharacters sed must escape.
  # shellcheck disable=SC2016
  rx=$(printf '%s' "$URLPATH" | sed 's/[][\.*^$()+?{}|]/\\&/g')
  head -n -1 <<< "$KEPT_BLOCK"
  cat << EOF
# Temporary, while wp-static-archive rebuilds $URLPATH: requests with this run's
# token reach WordPress, everyone else gets the archive above.
set \$$v "";
set \$${v}_script ${URLPATH}index.php;
if (\$http_x_wp_static_archive = "$TOKEN") { set \$$v t; }
if (\$uri ~ "^$rx") { set \$$v "\${$v}u"; }
if (\$uri ~ "(\\.php|/)\$") { set \$$v "\${$v}p"; }
if (\$uri ~ "\\.php\$") { set \$${v}_script \$uri; }
# Only what the crawl needs: no admin, login, XML-RPC or REST API, and no POST
# but the password form's (PROTECTED_CONTENT=archive). The rest gets the archive.
if (\$uri ~ "^$rx(wp-admin/|wp-login\\.php|xmlrpc\\.php|wp-json(/|\$))") { set \$$v "\${$v}x"; }
if (\$args ~ "(^|&)rest_route=") { set \$$v "\${$v}x"; }
if (\$request_method !~ "^(GET|HEAD)\$") { set \$$v "\${$v}m"; }
if (\$request_uri = "${URLPATH}wp-login.php?action=postpass") { set \$$v "\${$v}k"; }
if (\$$v = tupxmk) { set \$$v tup; }
if (\$$v = tup) { return 419; }
if (\$$v = tu) { return 418; }
error_page 418 = @${v}_file;
error_page 419 = @${v}_php;
location @${v}_file {
    root $DOCROOT;
    try_files \$uri @${v}_php;      # not a file: a page (nggallery/page/2, index.php/x)
}
location @${v}_php {
    root $DOCROOT;
    include fastcgi_params;
    fastcgi_param SCRIPT_FILENAME \$document_root\$${v}_script;
    fastcgi_param SCRIPT_NAME \$${v}_script;
    fastcgi_pass $PHP_PASS;
}
$END
EOF
}

# ---------------------------------------------------------------- publishing
# A deploy and a promote publish the same way. Nothing nginx serves is ever
# replaced: the build gets a folder of its own, $OUT.builds/<time><path>
# (nginx serves root + URL path), and the path's block names that folder. The
# reload is the switch: old workers finish on the old folder with the old
# rules, new ones start on the new folder with its own, so no request gets
# new files under old rules (a page that just became protected included).
# The previous folder stays until the new build is checked live; a failure
# before that is undone by putting nginx back alone.

# Before anything moves: the build's folder, the password file its protected
# pages need, and its block from its routes.json: a new one, or the block
# nginx has now with its hand edits, switched to the new folder (a kept block
# that would serve a protected page without the login is refused). Returns 1,
# with the reason in $BK/why, if it can't be published.
prepare_publish() {
  local arch=$1 n
  GEN_ROOT="$OUT.builds/$(date +%Y%m%d-%H%M%S)"
  GEN="$GEN_ROOT$SUB"
  if [[ -e $GEN_ROOT ]]; then
    echo "$GEN_ROOT exists already; publish again in a second" > "$BK/why"
    GEN=""; return 1
  fi
  n=$(python3 -I -c 'import json, sys; print(len(json.load(open(sys.argv[1], encoding="utf-8"))["protected"]))' \
    "$arch/.archive/routes.json" 2> "$BK/why") || {
      GEN=""; return 1
    }
  if ((n)) && ! $SUDO test -s "$NGINX_DIR/htpasswd-$HOST"; then
    cat > "$BK/why" << EOF
$n pages were password-protected in WordPress and need
       $NGINX_DIR/htpasswd-$HOST, which does not exist. Create it once with
         sudo htpasswd -c $NGINX_DIR/htpasswd-$HOST <user>
       then deploy again.
EOF
    GEN=""; return 1
  fi
  local kept=()
  if [[ -n $KEPT_BLOCK ]]; then
    printf '%s\n' "$KEPT_BLOCK" > "$BK/kept-block"
    kept=(--kept "$BK/kept-block")
  fi
  python3 -I "$ROUTES" block --archive "$arch" --root "$GEN_ROOT" --from "$WP" "${kept[@]}" \
    --htpasswd "$NGINX_DIR/htpasswd-$HOST" > "$BK/block.new" 2> "$BK/why" || {
      GEN=""; return 1
    }
}

# The empty folders a build folder leaves when it goes, up to $OUT.builds.
drop_empty() {
  local dir
  dir=$(dirname -- "$1")
  while [[ $dir == "$OUT.builds/"* ]]; do
    rmdir -- "$dir" 2> /dev/null || break
    dir=$(dirname -- "$dir")
  done
  rmdir -- "$OUT.builds" 2> /dev/null || true
}

# The build in $GEN (still 0700): its block into the snippet, nginx -t, the
# folder opened to nginx, the reload, the live check. The previous archive
# stays: nginx's old workers may still be reading it (prune_retired removes it
# at a later publish). Sets PUBLISHED.
publish() {
  log "publishing $URLPATH from $GEN"
  backup "$SNIP"
  DIRTY=1
  {
    [[ -f $SNIP ]] && without_block
    cat "$BK/block.new"
  } > "$BK/snippet.new"
  if [[ ! -f $SNIP ]]; then
    {
      echo "# Static archives for $HOST, managed by wp-static-archive."
      echo "# Each block is one archived path; the WordPress install is kept for rollback."
      echo
      cat "$BK/snippet.new"
    } > "$BK/snippet.tmp"
    mv "$BK/snippet.tmp" "$BK/snippet.new"
  fi
  write_root "$SNIP" < "$BK/snippet.new"
  local c
  for c in "${CONFS[@]}"; do
    grep -qF "include snippets/$SNIPNAME;" "$c" && continue
    log "including $SNIPNAME in $c"
    backup "$c"
    replace_root "$c" sed -E "\#^\s*root\s+${DOCROOT//./\\.}/?\s*;#a\    include snippets/$SNIPNAME;" "$c"
  done
  $NGINX_TEST || die "nginx -t failed"
  chmod 755 "$GEN"
  prune_retired
  RELOADED=1
  $NGINX_RELOAD
  live_check
  DIRTY=0
  PUBLISHED=$GEN
  GEN=""
}

# The new build is what $URL serves: the block names its build folder at
# $URL.wp-static-archive-generation (lib/routes.py: nginx's own answer, from
# the configuration that took the request), and the front page answers 200.
# The query keeps a cache out of it. Retried while nginx's old workers finish
# after the reload.
live_check() {
  [[ -z ${SKIP_LIVE_CHECK:-} ]] || return 0
  local want mark code got="" i rand
  want=$(basename -- "$GEN_ROOT")
  log "checking that $URL serves build $want"
  rand=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')
  for i in 1 2 3 4 5; do
    sleep 1
    mark=$(curl -fsS --max-time 10 "${URL}.wp-static-archive-generation?wp-static-archive-check=$rand$i" 2> /dev/null | head -c 64) || mark=""
    code=$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "${URL}?wp-static-archive-check=$rand$i" 2> /dev/null) || code=""
    [[ $mark == "$want" && $code == 200 ]] && return 0
    got="build ${mark:-unknown}, front page HTTP ${code:-none}"
  done
  die "$URL does not serve build $want after the reload (it answers: $got)"
}

# The list of sites (lib/sites.py): how the other commands find this one again.
record_site() {
  python3 -I "$LIB/sites.py" record --config "$CONFIG_DIR" "$URL" "$(realpath -ms -- "$WP")" "$OUT" "$1" && return 0
  echo "warning: could not add $SITE_NAME to the list of sites in $CONFIG_DIR/sites" >&2
  return 1
}
# A publish isn't done until the list of sites names the new folder: the other
# commands find the live archive there. Nothing was removed, so it can be
# finished by hand.
commit_site() {
  record_site live || die "$URL serves $OUT now, but the list of sites still names the folder before it.
       Record it by hand:
         python3 $LIB/sites.py record --config $CONFIG_DIR $URL $(realpath -ms -- "$WP") $OUT live"
}

# Builds nginx no longer serves: the folders in $OUT.builds other than the one
# the block names now and the new one, and an archive from before builds had
# folders of their own, at $OUT. Removed only when nginx is seen to serve the
# build the configuration on disk names, and nothing else:
#   - nginx itself answers $URL.wp-static-archive-generation (lib/routes.py)
#     with that build's folder name. The files on disk aren't what nginx runs
#     when putting nginx back failed (its reload did): then it may still serve
#     the build the files no longer name, and it says so here;
#   - no nginx worker is still finishing requests under an older configuration
#     ("worker process is shutting down").
# When either can't be told (no pgrep, no nginx master to be seen, an archive
# from before builds had folders of their own), they stay. Only archives of
# this site, by their report.
prune_retired() {
  command -v pgrep > /dev/null && pgrep -f 'nginx: master' > /dev/null || return 0
  if pgrep -f 'nginx: worker process is shutting down' > /dev/null; then
    log "previous builds stay: nginx workers are still finishing under an older configuration"
    return 0
  fi
  [[ -n $SERVED && $(realpath -m -- "$(dirname -- "$SERVED")") == "$(realpath -m -- "$OUT.builds")" ]] || return 0
  local want got
  want=$(basename -- "$SERVED")
  got=$(curl -fsS --max-time 10 "${URL}.wp-static-archive-generation?wp-static-archive-check=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" 2> /dev/null | head -c 64) || got=""
  if [[ $got != "$want" ]]; then
    log "previous builds stay: nginx answers with build ${got:-unknown}, but its configuration names $want"
    return 0
  fi
  local live="" old arch
  live=$(realpath -m -- "$SERVED$SUB")
  for old in "$OUT.builds"/* "$OUT"; do
    [[ -d $old && $old != "$GEN_ROOT" ]] || continue
    arch=$old
    [[ $old == "$OUT" ]] || arch=$old$SUB
    [[ $(realpath -m -- "$arch") != "$live" ]] || continue
    if ! python3 -I "$LIB/report.py" owner "$arch" "$URL" > /dev/null 2>&1; then
      echo "note: $old stays (no archive of $URL in it by its report); remove it by hand" >&2
      continue
    fi
    log "removing $old (nginx no longer serves it)"
    rm -rf -- "$old" || echo "warning: could not remove $old" >&2
  done
}

# ---------------------------------------------------------------- 1. pre-flight
mapfile -t CONFS < <(site_confs)
# Only --deploy needs them; a build reads WordPress over HTTP however it is served.
[[ ${#CONFS[@]} -gt 0 || $BUILD_ONLY -eq 1 ]] || die "no enabled nginx site has 'root $DOCROOT;'"
for c in "${CONFS[@]}"; do
  # 'location = /x/' wins over the archive's block; 'location /x/' or '^~ /x/'
  # is a duplicate of it and fails nginx -t.
  if grep -nE "^\s*location\s*(=|\^~)?\s*${URLPATH}\s*\{" "$c"; then
    msg="$c has its own 'location' for $URLPATH (above). It would override or
       clash with the archive's block. Remove the rules for $URLPATH first."
    [[ $BUILD_ONLY -eq 1 ]] || die "$msg"
    echo "warning: $msg" >&2
  fi
done
WAS_STATIC=0
block_present && WAS_STATIC=1

# --promote: publish a build as it is. No WordPress, no crawl: its report must
# be ready to deploy (today's rules), for this site and built from this install.
if [[ $PROMOTE -eq 1 ]]; then
  [[ -n $SUB ]] || die "deploying WordPress at the root of a site is not supported yet"
  FROM=$(realpath -ms -- "$FROM")
  [[ -d $FROM/.archive ]] || die "$FROM is not a build (no .archive/ in it)"
  [[ -z $SERVED || $(realpath -m -- "$SERVED$SUB") != "$(realpath -m -- "$FROM")" ]] ||
    die "$FROM is what $URLPATH serves already"
  VERDICT=$(python3 -I "$LIB/report.py" check "$FROM" --url "$URL" --install "$(realpath -ms -- "$WP")" 2>&1) ||
    die "not published:
$VERDICT
       $FROM and nginx are as they were."
  # The report counts what the build found; the files may have changed since.
  # Look again, by today's fix list: no symbolic link (nginx follows one
  # wherever it points), nothing left out as a dump or key, nothing awaiting
  # review.
  LINKS=$(find "$FROM" -type l | head -n 5)
  [[ -z $LINKS ]] || die "not published: $FROM has symbolic links, which nginx would follow:
$LINKS
       $FROM and nginx are as they were."
  BK=$(mktemp -d)
  INVOUT=$(python3 -I "$INVENTORY" --site "$FROM" --reports "$BK/inventory" --fixes "$FIXES_FILE" --report-only) ||
    die "lib/inventory.py failed on $FROM (see above)"
  eval "$(grep -E '^INV_(EXCLUDED|PENDING)=[0-9]+$' <<< "$INVOUT")"
  ((INV_EXCLUDED + INV_PENDING == 0)) || die "not published: $FROM has files that need a decision now:
       $INV_EXCLUDED look like database dumps, keys or credentials, $INV_PENDING await review
       (wp-static-archive inventory --candidate; the fix list is $FIXES_FILE).
       $FROM and nginx are as they were."
  $SUDO true || die "needs sudo for nginx"
  KEPT_BLOCK=""
  [[ $WAS_STATIC -eq 1 ]] && KEPT_BLOCK=$(extract_block)
  prepare_publish "$FROM" || die "not published: $(cat "$BK/why")
       $FROM and nginx are as they were."
  mkdir -p -- "$(dirname -- "$GEN")"
  GEN_HOME=$FROM
  mv -- "$FROM" "$GEN"
  publish
  python3 -I "$LIB/report.py" status "$PUBLISHED" live ||
    echo "warning: could not mark $PUBLISHED/.archive/report.json live" >&2
  OUT=$PUBLISHED
  commit_site
  echo
  echo "published $URL as it was built, from $FROM"
  echo "  archive:              $PUBLISHED"
  echo "  live:                 yes (nginx block in $SNIP)"
  exit 0
fi
# The site's PHP backend (a socket or host:port), for the rebuild block above.
PHP_PASS=""
((${#CONFS[@]})) &&
  PHP_PASS=$(grep -hoE '^\s*fastcgi_pass\s+[^;]+' "${CONFS[@]}" | awk '{print $2}' | head -n1 || true)
# Rebuilding a path that is already static (a candidate, or a deploy again):
# WordPress answers this run only, through the site's PHP backend, while the
# public keeps the archive. Without a backend to route to, the only way is to
# give the path back to WordPress for everyone while it builds: refused, unless
# PUBLIC_REBUILD=1 says that is acceptable for this site (never for a candidate).
if [[ $WAS_STATIC -eq 1 && ($CANDIDATE -eq 1 || $BUILD_ONLY -eq 0) && (-z $PHP_PASS || -z $DOCROOT) ]]; then
  WHAT="a deploy"
  [[ $CANDIDATE -eq 1 ]] && WHAT="a candidate"
  [[ $CANDIDATE -eq 0 && -n ${PUBLIC_REBUILD:-} ]] ||
    die "$WHAT of $URLPATH needs WordPress to answer for it without the public seeing it,
       through the site's PHP backend (fastcgi_pass in the server block with 'root $DOCROOT;').
       None found${DOCROOT:+ in ${CONFS[*]:-the enabled sites}}.$([[ $CANDIDATE -eq 0 ]] && printf '%s' "
       PUBLIC_REBUILD=1 deploys anyway, with WordPress public at $URLPATH while it builds.")"
fi
if [[ $CANDIDATE -eq 1 && $WAS_STATIC -eq 1 ]]; then
  [[ -n ${NGINX_TEST_SET:-} ]] || command -v nginx > /dev/null || die "not installed: nginx"
fi

# Plain permalinks (/path/?page_id=5) are the site's real page addresses, so they
# must be mirrored, and nginx must map the query back to the saved file. With
# pretty permalinks the same query forms are only short links and are skipped.
PERMA=$(cd "$WP" && wp option get permalink_structure --skip-plugins --skip-themes 2> /dev/null) || true
if [[ -z $PERMA ]]; then
  REJECT_QUERY='[?&](replytocom|share|color)='
else
  REJECT_QUERY='[?&](p|page_id|attachment_id|replytocom|share|color)='
fi

# Redirects from the Redirection plugin stop working without WordPress, so plain
# (non-regex) URL redirects under this path become rules in the block (routes,
# step 3e4). Read now, while the database is certain to be there.
REDIRECTION_TSV=""
PFX=$(cd "$WP" && wp db prefix --skip-plugins --skip-themes 2> /dev/null) || true
if [[ -n $PFX ]] && (cd "$WP" && wp db query "SELECT 1 FROM ${PFX}redirection_items LIMIT 1" \
  --skip-plugins --skip-themes > /dev/null 2>&1); then
  REDIRECTION_TSV=$(cd "$WP" && wp db query "SELECT url, action_data, action_code FROM ${PFX}redirection_items
             WHERE status='enabled' AND regex=0 AND action_type='url' AND match_type='url'" \
    --skip-column-names --skip-plugins --skip-themes 2> /dev/null) || true
fi
if [[ $BUILD_ONLY -eq 0 ]]; then
  $SUDO true || die "needs sudo for the nginx step (or use wp-static-archive build to only build)"
elif [[ $CANDIDATE -eq 1 && $WAS_STATIC -eq 1 ]]; then
  $SUDO true || die "needs sudo to let WordPress answer this run while the candidate is built"
elif [[ $WAS_STATIC -eq 1 ]]; then
  die "$URLPATH is served from a static archive already. Build a new copy next to it
       with wp-static-archive candidate $SITE_NAME (the live archive stays as it is), or
       rebuild and publish it with wp-static-archive deploy $SITE_NAME"
fi
BK=$(mktemp -d)
mkdir -p "$(dirname "$OUT")"
WORK=$(mktemp -d "$OUT.work.XXXX")
# The mirror gets a folder of its own: at the site root the archive is all of
# it, and the build's own files (logs, lists) must not end up in the archive.
MIRROR="$WORK/mirror"
mkdir "$MIRROR"
SITE="$MIRROR$SUB" # where wget puts the pages

# ---------------------------------------------------------------- 2. rebuild: take block out
KEPT_BLOCK=""
if [[ $WAS_STATIC -eq 1 ]]; then
  KEPT_BLOCK=$(extract_block)
  backup "$SNIP"
  DIRTY=1
  if [[ -n $PHP_PASS && -n $DOCROOT ]]; then
    log "already static: WordPress answers $URLPATH to this run only while it is rebuilt"
    TOKEN=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
    with_gated_block() {
      without_block
      gated_block
    }
    replace_root "$SNIP" with_gated_block
  else # PUBLIC_REBUILD=1, checked above
    log "already static: PUBLIC_REBUILD=1, so $URLPATH leaves $SNIPNAME and WordPress answers everyone while it is rebuilt"
    replace_root "$SNIP" without_block
  fi
  apply_nginx
fi

# Own-site requests carry the token (step 2), if there is one.
TOKEN_CURL=()
TOKEN_WGET=()
if [[ -n $TOKEN ]]; then
  TOKEN_CURL=(-H "X-WP-Static-Archive: $TOKEN")
  TOKEN_WGET=("--header=X-WP-Static-Archive: $TOKEN")
  export ARCHIVE_TOKEN=$TOKEN # lib/fixup.py
fi

# ---------------------------------------------------------------- 3. build the copy
# 3a. Every published post and page, linked or not (catches hidden pages).
log "listing published content"
#     Category and tag pages too: wget only finds them if some page links to them.
{
  echo "$URL"
  # every public post type, not just posts and pages (a plugin's event pages that
  # no menu links to). Themes can register post types, so try with the theme
  # first; some old themes crash wp-cli, so fall back to --skip-themes. Never
  # fatal: wget still crawls.
  { (cd "$WP" && wp eval-file "$HELPER" public-urls 2> /dev/null) ||
    (cd "$WP" && wp eval-file "$HELPER" public-urls --skip-themes 2> /dev/null); } |
    grep -E '^https?://' || true
  for tax in category post_tag; do
    (cd "$WP" && wp term list "$tax" --fields=count,url --format=csv --skip-themes 2> /dev/null) |
      tail -n +2 | awk -F, '$1 > 0 { print $2 }'
  done
} | sort -u > "$WORK/urls.txt"
log "$(wc -l < "$WORK/urls.txt") start URLs"

# 3a2. WordPress must answer for this path itself. If nginx hands the path to
#      something else (another site's index.php, a redirect, an old static
#      copy), wget would save that under every address. Check the front page
#      and a few pages before mirroring. Retry while nginx's old workers finish
#      after a reload.
answers() { # prints "CODE REDIRECT-URL"
  local r
  r=$(curl -s -o "$WORK/probe.html" -w '%{http_code} %{redirect_url}' --max-time 60 \
    --user-agent "$USER_AGENT" "${TOKEN_CURL[@]}" "$1") || r="000 "
  echo "$r"
}
for i in 1 2 3 4 5; do
  read -r code where < <(answers "$URL")
  [[ $code == 200 ]] && ! grep -q 'Static archive of' "$WORK/probe.html" && break
  sleep 1
done
[[ $code == 200 ]] || die "$URL answers $code${where:+ (redirect to $where)}, not a WordPress page.
       nginx does not route $URLPATH to this WordPress install. Check the site config."
grep -q 'Static archive of' "$WORK/probe.html" &&
  die "$URL serves a static archive, not WordPress. Something other than
       $SNIPNAME serves $URLPATH statically."
while read -r u; do
  read -r code where < <(answers "$u")
  if [[ $code == 3* && $where != "$URL"* ]]; then
    die "$u redirects to $where, outside $URL.
       WordPress does not answer this path; check how nginx routes $URLPATH."
  fi
done < <(grep -vxF "$URL" "$WORK/urls.txt" | head -n 5)
rm -f "$WORK/probe.html"
# Post ID -> URL, so leftover ?p=N / ?page_id=N links can point at the real page.
(cd "$WP" && wp post list --post_type=any --post_status=publish --fields=ID,url --format=csv --skip-themes 2> /dev/null) | tail -n +2 | sed 's/,/	/' > "$WORK/idmap.tsv"
# Publication date per page, so links to other sites can be matched with a
# Wayback Machine snapshot from when the page was written (step 3e4).
(cd "$WP" && wp post list --post_type=any --post_status=publish --fields=post_date,post_type,url --format=csv --skip-themes 2> /dev/null) | tail -n +2 > "$WORK/dates.csv"

# 3b. Mirror. wget exits 8 when some URL 404s; that is fine, we report later.
#     Short links (?p=11) are rejected: if fetched, --convert-links points the
#     menus at those copies instead of the real pages. So are JavaScript
#     template placeholders ({{ data.url }}, ``) that wget mistakes for links:
#     one theme's pages asked WordPress for ~450 of them, one slow 404 each.
#     And e-mail addresses linked without mailto: (href="name@example.edu"):
#     wget takes them for relative paths, and a site that answers any path
#     with a page (plain permalinks do) repeats the same link one level
#     deeper each time, without end. A real file never has a folder under an
#     "@" segment, so reject those. The address without a slash goes too:
#     WordPress redirects it to the slashed one, and wget does not check
#     redirect targets against the pattern. It is told from retina images
#     (logo@2x.png) by the letter after the "@". fixup.py turns the addresses
#     into mailto: links after the mirror.
#     Likewise web addresses linked without http:// (href="www.example.se/x"):
#     a path segment starting with "www." is never a page of the site, and
#     WordPress redirected one to an unrelated page, saved under that path.
#     fixup.py adds the missing http:// after the mirror.
#     Trackback addresses (/(post)/trackback/) are rejected too: they also take
#     a POST, and a GET can answer trackback XML instead of the post. WordPress
#     redirects a linked GET to the post, so fixup.py records that redirect;
#     without it the link would be reported missing.
#     No cookies: every page is saved as a first-time visitor saw it. With
#     wget's default cookie jar, a theme's style switcher (?color=light sets
#     a cookie that styles every later page) gave each page whichever style
#     the crawl last passed through. The ?color= links themselves are
#     rejected: each is the same page in another style, and the archive
#     keeps one. Password-protected pages are fetched below with their own
#     cookie jar.
log "mirroring"
rc=0
(cd "$MIRROR" && wget --mirror --no-parent --page-requisites --convert-links \
  --adjust-extension --restrict-file-names=windows -e robots=off -nH \
  --no-cookies --no-verbose --user-agent="$USER_AGENT" "${TOKEN_WGET[@]}" \
  --reject-regex "(/wp-json|[?&]rest_route=|xmlrpc\.php|/feed/|/feed\$|wp-login\.php|/wp-admin|$REJECT_QUERY|/trackback/?\$|/embed/?\$|\{\{|%7[Bb]%7[Bb]|%60%60|@[^/?]*/|@[A-Za-z][-A-Za-z0-9.]*\.[A-Za-z]{2,}\$|[^/:]/www\.[^/?]+\.[A-Za-z]{2,}(/|\$))" \
  -o "$WORK/wget.log" -i "$WORK/urls.txt") || rc=$?
[[ $rc -eq 0 || $rc -eq 8 ]] || die "wget failed with exit $rc (see $WORK/wget.log)"
[[ -f $SITE/index.html ]] || die "mirror has no index.html"
if grep -q 'Static archive of' "$SITE/index.html"; then
  die "the mirror fetched a static archive, not WordPress. Something other than
       $SNIPNAME serves $URLPATH statically."
fi

# 3b1. Random order: shortcodes that show their items in a new order on every
#      page view ([gallery orderby="rand"], sliders). The mirror caught one
#      order; every rebuild catches another. Listed in .archive/random-order.txt
#      with the address to edit each, so it can be fixed at the source.
{ (cd "$WP" && wp eval-file "$HELPER" random-order 2> /dev/null) ||
  (cd "$WP" && wp eval-file "$HELPER" random-order --skip-themes 2> /dev/null) || true; } |
  python3 -I -c 'import json, sys
for l in sys.stdin:
    try:
        r = json.loads(l)
    except ValueError:
        continue
    print("%(where)s  %(url)s\n    edit: %(edit)s\n    %(shortcode)s" % r)' > "$WORK/random-order.txt"
RANDOM_ORDER=$(grep -c '^    edit: ' "$WORK/random-order.txt" || true)
((RANDOM_ORDER)) && echo "warning: $RANDOM_ORDER shortcodes show things in random order, so each build differs (see .archive/random-order.txt)" >&2

# 3b2. Password-protected pages. The mirror only got WordPress's password box,
#      which can't work statically.
#      PROTECTED_CONTENT=skip: the page stays, with a note in place of the box;
#      its content is never fetched (and the passwords never read).
#      PROTECTED_CONTENT=archive: unlock each page with its own WordPress
#      password and save the real content; nginx then guards the path with basic
#      auth instead (step 4). The password goes through a private file, never argv.
#      Either way, files the page links to (uploads) are as public as before.
PFIELDS=url
[[ $PROTECTED_CONTENT == archive ]] && PFIELDS=url,post_password
(cd "$WP" && wp post list --post_type=any --post_status=publish --has_password=1 \
  --fields="$PFIELDS" --format=json --skip-themes 2> /dev/null) |
  python3 -c 'import json, sys, urllib.parse
for p in json.load(sys.stdin) or []:
    pw = urllib.parse.urlencode({"post_password": p["post_password"]}) if "post_password" in p else "-"
    print(p["url"] + "\t" + pw)' \
    > "$WORK/protected.tsv" 2> /dev/null || : > "$WORK/protected.tsv"
PROTECTED=0
PROTECT_FAILED=0
PROTECT_SKIPPED=0
PROTECT_PATHS=()
while IFS=$'\t' read -r purl pdata; do
  [[ -z $purl ]] && continue
  PROTECTED=$((PROTECTED + 1))
  ppath=/${purl#*://*/} # /2015/members-only/
  if [[ $PROTECTED_CONTENT == skip ]]; then
    PROTECT_SKIPPED=$((PROTECT_SKIPPED + 1))
    pfile="$MIRROR${ppath}index.html"
    [[ -f $pfile ]] && python3 -I - "$pfile" << 'PY'
import os, re, sys
f = sys.argv[1]
t = open(f, encoding='utf-8', errors='surrogateescape').read()
note = ('<p class="static-archive-protected">This page was password-protected on the '
        'original site and is not part of this archive.</p>')
t = re.sub(r'<form\b[^>]*action=["\'][^"\']*action=postpass[^"\']*["\'][^>]*>.*?</form>',
           note, t, flags=re.S | re.I)
with open(f + '.tmp', 'w', encoding='utf-8', errors='surrogateescape') as fh:
    fh.write(t)
os.replace(f + '.tmp', f)                  # a new file, never written through
PY
    continue
  fi
  (
    umask 077
    printf '%s' "$pdata" > "$WORK/postpass"
  )
  rm -f "$WORK/pp.cookies"
  (cd "$WORK" && wget -q --save-cookies pp.cookies --keep-session-cookies --max-redirect=0 \
    --user-agent="$USER_AGENT" "${TOKEN_WGET[@]}" --post-file=postpass -O /dev/null \
    "${URL}wp-login.php?action=postpass") || true
  rm -f "$WORK/postpass"
  (cd "$MIRROR" && wget -N --load-cookies "$WORK/pp.cookies" --page-requisites --adjust-extension \
    --restrict-file-names=windows -e robots=off -nH -x --no-verbose \
    --user-agent="$USER_AGENT" "${TOKEN_WGET[@]}" -a "$WORK/wget.log" "$purl") || true
  rm -f "$WORK/pp.cookies"
  pfile="$MIRROR${ppath}index.html"
  if [[ -f $pfile ]] && ! grep -q 'action=postpass' "$pfile"; then
    PROTECT_PATHS+=("$ppath")
  else
    PROTECT_FAILED=$((PROTECT_FAILED + 1))
    echo "warning: could not unlock $purl; it stays a password box" >&2
  fi
done < "$WORK/protected.tsv"
cut -f1 "$WORK/protected.tsv" > "$WORK/protected.txt"
rm -f "$WORK/protected.tsv"
# Pages the fix list puts behind the same login (public in WordPress, but not
# meant to be), e.g. "protect: supersecretvotingpage/".
if [[ -f $FIXES_FILE ]]; then
  while read -r rel; do
    rel=${rel#/}
    rel=${rel%/}
    [[ -z $rel || $rel == *..* ]] && continue
    if [[ -f $SITE/$rel/index.html ]]; then
      PROTECT_PATHS+=("$URLPATH$rel/")
      echo "${URL}$rel/ (fix list)" >> "$WORK/protected.txt"
    else
      echo "warning: fix list protects $rel/, which is not in the archive" >&2
    fi
  done < <(sed -n 's/^protect:[[:space:]]*//p' "$FIXES_FILE")
fi

# 3b3. Put back what the live site lost: content of shortcodes whose plugin is
#      gone (re-rendered with lib/wp-helper.php) and files the fix list
#      restores ("restore:"/"from:"). Before the clean-up steps, so restored pages
#      get the same treatment as the rest.
RESTOUT=$(python3 -I "$FIXUP" --stage restore --site "$SITE" --sub "$SUB" --url "$URL" --wp "$WP" --fixes "$FIXES_FILE" --reports "$WORK") || die "lib/fixup.py --stage restore failed"
eval "$(grep -E '^RESTORE[A-Z_]*=[0-9]+$' <<< "$RESTOUT")"
((${RESTORED:-0})) && log "restored lost shortcode content on $RESTORED pages"

# 3c. Every non-code file of the install: uploads, but also NextGEN galleries,
#     video folders, press kits and other files people dropped in by hand that
#     pages reach only through Flash, JavaScript or direct links. Real copies by
#     default; with COPY_MODE=hardlink, hard links, so gigabytes of video cost no
#     extra disk and still survive deleting the install.
#     Code, backups, logs, dotfiles and WordPress internals stay out.
log "copying site files (COPY_MODE=$COPY_MODE)"
printf '%s
' /wp-admin/ /wp-includes/ /wp-content/plugins/ /wp-content/themes/ /wp-content/mu-plugins/ /wp-content/languages/ '/wp-content/upgrade*/' /wp-content/cache/ '/wp-content/backup*/' /wp-content/ngg/ /wp-content/uploads/redux/ /readme.html /license.txt /wp-config-sample.php '*.php' '*.phtml' '*.phar' '.*' '*.sql' '*.sql.*' '*.log' '*.bak' > "$WORK/exclude.txt"
if [[ $COPY_MODE == hardlink ]]; then
  rsync -a --link-dest="$WP" --exclude-from="$WORK/exclude.txt" "$WP/" "$SITE/" 2> "$WORK/rsync.err" || true
else
  rsync -a --exclude-from="$WORK/exclude.txt" "$WP/" "$SITE/"
fi
# Hard links to files owned by someone else (www-data uploads) are refused by
# the kernel; rsync then reports them, so copy those few for real.
if [[ -s $WORK/rsync.err ]]; then
  log "$(grep -c . "$WORK/rsync.err") files could not be hard-linked, copying them"
  rsync -a --exclude-from="$WORK/exclude.txt" --ignore-existing "$WP/" "$SITE/"
fi
# 3c1. Symbolic links: rsync kept them as links, and nginx would follow one
#      wherever it points (notes.txt -> wp-config.php). None stays: a link to an
#      ordinary file the archive has becomes a copy of it, the rest are left out
#      (lib/inventory.py --links-from; .archive/links.txt says which and why).
LINKSOUT=$(python3 -I "$INVENTORY" --site "$SITE" --reports "$WORK" --links-from "$WP") ||
  die "lib/inventory.py --links-from failed (see above)"
eval "$(grep -E '^INV_LINKS_[A-Z_]+=[0-9]+$' <<< "$LINKSOUT")"
((INV_LINKS_LEFT_OUT)) &&
  echo "warning: $INV_LINKS_LEFT_OUT symbolic links in the install were left out (see .archive/links.txt)" >&2
# 3c2. Soft 404s: a missing image that the live site answered with an HTML page
#      (status 200) was saved as photo.jpg.html. Drop those pages and point the
#      links back at the real (missing) file name, so they show up as missing.
IMG='jpe?g|png|gif|bmp|webp|svg|ico|mp4|mov|flv|swf|pdf|zip'
find "$SITE" -type f -regextype posix-extended -iregex ".*\.($IMG)\.html" > "$WORK/soft404.txt"
if [[ -s $WORK/soft404.txt ]]; then
  log "$(grep -c . "$WORK/soft404.txt") soft-404 pages (missing files the live site answered with HTML)"
  tr '\n' '\0' < "$WORK/soft404.txt" | xargs -0 rm -f
  sed -i "s#^$SITE/##" "$WORK/soft404.txt"
  find "$SITE" -type f -name '*.html' -print0 |
    xargs -0 -r perl -pi -e "s/\.($IMG)\.html([#\"'])/.\$1\$2/gi"
fi
# 3c3. Pages from other sites. wget follows redirects anywhere, so a broken link
#      that the live server redirects (an e-mail address without mailto:, a dead
#      gallery page) was saved under this site's name with another site's page in
#      it. Drop them; their links then show up as broken and get repaired or listed.
HOSTRE=$(sed 's/^www\.//; s/\./\\./g' <<< "$HOST")
perl -ne 'print "$2\n" if m{ URL:(\S+) \[[^\]]*\] -> "(.*)" \[\d+\]$} &&
          $1 !~ m{^https?://(www\.)?'"$HOSTRE"'\Q'"$URLPATH"'\E}' "$WORK/wget.log" |
  # only files inside this archive that are still there: soft 404s are already
  # gone, and requisites from other paths on the host never move into the archive
  (cd "$MIRROR" && while IFS= read -r f; do [[ (-z $SUB || $f == "${SUB#/}/"*) && -f $f ]] && echo "$f"; done) \
    > "$WORK/offsite.txt" || true
OFFSITE=$(grep -c . "$WORK/offsite.txt" || true)
if ((OFFSITE)); then
  log "$OFFSITE pages that redirected to another site"
  (cd "$MIRROR" && tr '\n' '\0' < "$WORK/offsite.txt" | xargs -0 rm -f)
fi

# 3c4. Flash video (.flv, .f4v) -> .mp4 that browsers play natively. lib/fixup.py
#      then points links at the .mp4 and replaces the Flash players.
#      - .f4v that is already H.264/AAC with its index first is just renamed (it is
#        an MP4 inside; the archive's hard link gets the new name, no extra disk);
#      - other H.264 is remuxed, anything else (VP6 in old .flv) re-encoded.
#      Remuxed and encoded files are kept in a cache (CACHE_DIR/video) and copied
#      in (hard-linked with COPY_MODE=hardlink), so a rebuild doesn't encode again. The .flv/.f4v leave the archive.
VIDEOS=0
VIDEO_FAILED=0
: > "$WORK/videos.txt"
mapfile -d '' FLASHVIDS < <(find "$SITE" -type f \( -iname '*.flv' -o -iname '*.f4v' \) -print0)
if ((${#FLASHVIDS[@]})) && ! command -v ffmpeg > /dev/null; then
  echo "warning: ${#FLASHVIDS[@]} Flash videos (.flv/.f4v) but no ffmpeg; they stay unplayable (sudo apt install ffmpeg)" >&2
  FLASHVIDS=()
fi
CACHE_ROOT="$CACHE_DIR/video/$HOST$SUB"
moov_first() { # true if the MP4/F4V index (moov) comes before the data (mdat)
  python3 - "$1" << 'PY'
import struct, sys
with open(sys.argv[1], 'rb') as f:
    while True:
        h = f.read(8)
        if len(h) < 8: sys.exit(1)
        size, kind = struct.unpack('>I4s', h)
        if kind == b'moov': sys.exit(0)
        if kind == b'mdat': sys.exit(1)
        if size == 1: size = struct.unpack('>Q', f.read(8))[0] - 8
        if size < 8: sys.exit(1)
        f.seek(size - 8, 1)
PY
}
((${#FLASHVIDS[@]})) && log "converting ${#FLASHVIDS[@]} Flash videos (.flv/.f4v) to .mp4"
for src in "${FLASHVIDS[@]}"; do
  rel=${src#"$SITE"/}
  out="${src%.*}.mp4"
  if [[ -e $out ]]; then
    rm -f "$src"
    echo "$rel: an .mp4 of it exists already" >> "$WORK/videos.txt"; continue
  fi
  codecs=$(ffprobe -v error -show_entries stream=codec_type,codec_name -of csv=p=0 "$src" 2> /dev/null || true)
  v=$(sed -n 's/^\([^,]*\),video$/\1/p' <<< "$codecs" | head -n1)
  au=$(sed -n 's/^\([^,]*\),audio$/\1/p' <<< "$codecs" | head -n1)
  if [[ ${src,,} == *.f4v && $v == h264 && (-z $au || $au == aac) ]] && moov_first "$src"; then
    mv "$src" "$out"
    echo "$rel: renamed (already H.264/AAC)" >> "$WORK/videos.txt"
    VIDEOS=$((VIDEOS + 1)); continue
  fi
  if [[ $v == h264 ]]; then
    how="remuxed"
    venc=(-c:v copy)
  else
    how="re-encoded from ${v:-unknown}"
    venc=(-c:v libx264 -preset medium -crf 23 -pix_fmt yuv420p -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2")
  fi
  if [[ $au == aac ]]; then aenc=(-c:a copy); else aenc=(-c:a aac -b:a 128k); fi
  cached="$CACHE_ROOT/${rel%.*}.mp4"
  stamp="$(stat -c '%s %Y' "$src")"
  if [[ ! -f $cached || $(cat "$cached.src" 2> /dev/null) != "$stamp" ]]; then
    mkdir -p "$(dirname "$cached")"
    log "  $how: $rel"
    if ! nice -n 10 ffmpeg -nostdin -loglevel error -y -i "$src" -map 0:v:0 -map '0:a:0?' \
      "${venc[@]}" "${aenc[@]}" -movflags +faststart "$cached.tmp.mp4"; then
      rm -f "$cached.tmp.mp4"
      VIDEO_FAILED=$((VIDEO_FAILED + 1))
      echo "warning: could not convert $rel; it stays as it is" >&2
      echo "$rel: FAILED" >> "$WORK/videos.txt"; continue
    fi
    mv "$cached.tmp.mp4" "$cached"
    echo "$stamp" > "$cached.src"
  else
    how="$how (cached)"
  fi
  if [[ $COPY_MODE == hardlink ]]; then
    ln "$cached" "$out" 2> /dev/null || cp "$cached" "$out"
  else cp "$cached" "$out"; fi
  rm -f "$src"
  echo "$rel: $how" >> "$WORK/videos.txt"
  VIDEOS=$((VIDEOS + 1))
done

# 3d. Asset names like style.css@ver=6.9.12 -> style.css
log "cleaning up"
EXT='css|js|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|otf|map'
find "$SITE" -type f -regextype posix-extended -iregex ".*\.($EXT)@.*" -print0 |
  while IFS= read -r -d '' f; do
    t=${f%%@*}
    if [[ -e $t ]]; then rm -f "$f"; else mv "$f" "$t"; fi
  done
find "$SITE" -type f \( -name '*.html' -o -name '*.css' \) -print0 |
  xargs -0 -r perl -pi -e "s/\.($EXT)\@[^\"'\s)>]*/.\$1/gi"
# 3e. Head tags and scripts that only make sense with WordPress running.
find "$SITE" -type f -name '*.html' -print0 | xargs -0 -r perl -0pi -e '
  s{<link\b[^>]*\brel=["\x27](?:EditURI|https://api\.w\.org/|shortlink|pingback|wlwmanifest)["\x27][^>]*>\s*}{}gi;
  s{<link\b[^>]*\brel=["\x27]alternate["\x27][^>]*\btype=["\x27](?:application|text)/(?:rss\+xml|atom\+xml|json|json\+oembed|xml\+oembed)["\x27][^>]*>\s*}{}gi;
  s{<script\b(?:(?!</script>).)*?emoji(?:(?!</script>).)*</script>\s*}{}gis;
  # Media-library templates (<script type="text/html" id="tmpl-…">) that themes
  # pull onto public pages: 50 KB of admin UI per page, full of {{ data.url }}.
  s{<script\b(?=[^>]*\bid=["\x27]tmpl-)[^>]*>.*?</script>\s*}{}gis;
  # WordPress embeds of its own posts: a hidden iframe of /<post>/embed/ that
  # wp-embed.js reveals. Without it the plain link beside it (the blockquote) shows.
  s{<iframe\b(?=[^>]*\bclass=["\x27][^"\x27]*\bwp-embedded-content\b)[^>]*>\s*</iframe>\s*}{}gis;
'
# 3e1. Search needs WordPress (a static copy just reloads the page), so search
#      forms go: any form with WordPress's search field (name="s"), the empty
#      search widget around it, and Twenty Twenty's search buttons and dialog.
SEARCH=$( (grep -rlE "name=[\"']s[\"']" --include='*.html' "$SITE" || true) | wc -l)
find "$SITE" -type f -name '*.html' -print0 | xargs -0 -r perl -0pi -e '
  s{<form\b(?:(?!</form>).)*?\bname=["\x27]s["\x27](?:(?!</form>).)*</form>\s*}{}gis;
  s{<(div|aside|section)\b[^>]*\bwidget_search\b[^>]*>(?:(?!<(?:div|aside|section|form)\b).)*?</\1>\s*}{}gis;
  s{<div class="toggle-wrapper search-toggle-wrapper">\s*<button\b(?:(?!</button>).)*</button><!-- \.search-toggle -->\s*</div>\s*}{}gis;
  s{<button class="toggle search-toggle\b(?:(?!</button>).)*</button><!-- \.search-toggle -->\s*}{}gis;
  s{<div class="search-modal\b(?:(?!<!-- \.search-modal-inner -->).)*<!-- \.search-modal-inner -->\s*</div><!-- \.menu-modal -->\s*}{}gis;
'
# 3e2. Links into the site's own feeds, API and login (a theme's RSS icon in every
#      footer, a "Log in" widget) would 404: drop the href, so the element stays
#      but stops being a link.
export ARCH_HOST=$HOST ARCH_PATH=$URLPATH
# Perl expands its own variables using the exported settings.
# shellcheck disable=SC2016
find "$SITE" -type f -name '*.html' -print0 | xargs -0 -r perl -0pi -e '
  BEGIN { $h = quotemeta $ENV{ARCH_HOST}; $p = quotemeta $ENV{ARCH_PATH} }
  s{\shref=(["\x27])(?:https?://$h)?$p(?:[^"\x27]*/)?(?:feed/?|wp-json/[^"\x27]*|xmlrpc\.php[^"\x27]*|wp-login\.php[^"\x27]*|wp-admin/[^"\x27]*)\1}{}gi;
'
# 3e2b. With pretty permalinks, page@query.html files are copies of a page made
#       by theme switches like ?color=dark-green. Drop them; lib/fixup.py points
#       their links at the page itself. (Plain-permalink sites keep them: there
#       ?page_id=5 is the page.) Query Loop block pages (/news/?query-15-page=2)
#       are real content and stay; nginx maps the query to the file (step 4).
VARIANTS=0
PAGED=$(find "$SITE" -type f -name '*.html@query-*-page=*' | wc -l)
if [[ -n $PERMA ]]; then
  VARIANTS=$(find "$SITE" -type f -name '*.html@*' ! -name '*.html@query-*-page=*' | wc -l)
  find "$SITE" -type f -name '*.html@*' ! -name '*.html@query-*-page=*' -delete
  [[ $VARIANTS -gt 0 ]] && log "$VARIANTS query-variant page copies dropped"
fi
# 3e2c. Scripts (lib/modernize.py): one native photo viewer instead of the
#      jQuery lightboxes, no scripts that need WordPress or a dead service, social
#      widgets as plain links, Google Fonts copied in, CSS for slideshows, menus
#      and video backgrounds, jQuery dropped where nothing uses it. Before the
#      link repair, so the new files are checked too. See .archive/modernize.txt.
log "modernizing scripts"
MODOUT=$(python3 -I "$MODERNIZE" --site "$SITE" --sub "$SUB" --url "$URL" --reports "$WORK" \
  --cache "$CACHE_DIR/fonts" --themes "$HERE/../themes" --fixes "$FIXES_FILE") ||
  die "lib/modernize.py failed (see above)"
eval "$(grep -E '^MODERNIZED=[0-9]+$' <<< "$MODOUT")"

# 3e3. Site fixes and general link repair (lib/fixup.py): the per-site fix
#      list from FIXES_DIR/<host>/<path>.txt, then mailto/http:// mistakes,
#      absolute and entity-encoded self links, short links, letter case and files
#      that exist in the install but were never mirrored. Also checks every link.
log "repairing and checking links"
FIXOUT=$(python3 -I "$FIXUP" --site "$SITE" --sub "$SUB" --url "$URL" --wp "$WP" --idmap "$WORK/idmap.tsv" --fixes "$FIXES_FILE" --reports "$WORK") ||
  die "lib/fixup.py failed (see above)"
eval "$(grep -E '^[A-Z_]+=[0-9]+$' <<< "$FIXOUT")"
# 3e4. Routes (lib/routes.py): what the server must do beyond serving files, in
#      .archive/routes.json, which does not depend on the server: plain
#      permalinks, Query Loop pagination, Flash links to the .mp4, redirects,
#      basic-auth paths. The nginx block is generated from it (lib/routes.py block,
#      prepare_publish and new_block), from the archive alone.
printf '%s\n' "$REDIRECTION_TSV" > "$WORK/redirection.tsv"
ROUTE_FLAGS=()
[[ -z $PERMA ]] && ROUTE_FLAGS+=(--plain-permalinks)
((PAGED)) && ROUTE_FLAGS+=(--query-loop-pages)
((VIDEOS)) && ROUTE_FLAGS+=(--flash-to-mp4) # old links still name the Flash files
ROUTEOUT=$(python3 -I "$ROUTES" write --out "$WORK/routes.json" --path "$URLPATH" "${ROUTE_FLAGS[@]}" \
  --redirection "$WORK/redirection.tsv" --moved "$WORK/redirects.tsv" \
  --protect "${PROTECT_PATHS[@]}") || die "lib/routes.py write failed"
eval "$(grep -E '^[A-Z_]+=[0-9]+$' <<< "$ROUTEOUT")"
[[ $SITE_UNUSED -gt 0 ]] && echo "warning: $SITE_UNUSED site-fix rules matched nothing (see .archive/sitefixes.txt)" >&2

# 3e4. Links to other sites (lib/links.py): check each one, look up Wayback
#      Machine snapshots from when the page was written, and act per
#      EXTERNAL_LINKS and the per-host decisions in LINK_HOSTS. Report in
#      .archive/external.txt. Network failures here never stop the build.
EXT_LINKS=0
if [[ $EXTERNAL_LINKS != off ]]; then
  log "checking links to other sites ($EXTERNAL_LINKS)"
  LINKOUT=$(python3 -I "$LINKS" --site "$SITE" --sub "$SUB" --url "$URL" --reports "$WORK" \
    --dates "$WORK/dates.csv" --mode "$EXTERNAL_LINKS" --hosts "$LINK_HOSTS" \
    --cache "$CACHE_DIR/links" --budget "$LINK_LOOKUP_MINUTES") || die "lib/links.py failed (see above)"
  eval "$(grep -E '^EXT_[A-Z_]+=[0-9]+$' <<< "$LINKOUT")"
  ((${EXT_UNDECIDED:-0})) &&
    echo "warning: $EXT_UNDECIDED hosts have dead, parked or moved links and no decision (see .archive/external.txt)" >&2
  ((${EXT_PENDING:-0})) &&
    echo "note: $EXT_PENDING Wayback lookups did not fit in $LINK_LOOKUP_MINUTES minutes; the next build continues them" >&2
fi
# 3e5. File inventory (lib/inventory.py): database dumps, keys and credentials
#      leave the archive; archives, office documents and names like "backup"
#      stay but need a decision in the fix list (allow: or remove:) before
#      --deploy publishes the archive. See .archive/inventory.txt.
log "taking inventory of the files"
INVOUT=$(python3 -I "$INVENTORY" --site "$SITE" --reports "$WORK" --fixes "$FIXES_FILE") ||
  die "lib/inventory.py failed (see above)"
eval "$(grep -E '^INV_[A-Z_]+=[0-9]+$' <<< "$INVOUT")"
((INV_EXCLUDED)) && echo "warning: $INV_EXCLUDED files look like database dumps, keys or credentials and were left out (see .archive/inventory.txt)" >&2
((INV_PENDING)) && echo "warning: $INV_PENDING files need a decision before deploy publishes this (allow: or remove: in the fix list; .archive/inventory.txt suggests the lines)" >&2

# 3f. Mark every page: an HTML comment plus a generator meta tag that replaces
#     WordPress's own. Check with: curl -s <url> | grep generator
STAMP=$(date +%Y-%m-%d)
WPVER=$(sed -n "s/^\$wp_version = '\(.*\)';/\1/p" "$WP/wp-includes/version.php")
TOOL="wp-static-archive $VERSION${TOOL_URL:+ ($TOOL_URL)}"
export MARK="<!-- Static archive of $URL
     Archived${ARCHIVED_BY:+ by $ARCHIVED_BY} on $STAMP
     from WordPress $WPVER using $TOOL.
     Not served by WordPress. -->
<meta name=\"generator\" content=\"static archive (wp-static-archive $VERSION, $STAMP; was WordPress $WPVER)\" />"
# Perl reads the marker from its environment.
# shellcheck disable=SC2016
find "$SITE" -type f -name '*.html' -print0 | xargs -0 -r perl -0pi -e '
  s{<meta\s+name=["\x27]generator["\x27][^>]*>\s*}{}gi;
  s{(<head\b[^>]*>)}{$1\n$ENV{MARK}}i;
'

# 3g. Verify: leftover WordPress endpoints, unmarked pages, broken local links.
log "verifying"
HTML=$(find "$SITE" -name '*.html' | wc -l)
# Only links and sources count; inline JSON settings that mention rest_url is
# inert. And only a link into this site's own endpoints is a leftover: a link
# to another site whose address happens to contain /feed/ is just an outside
# link, and so is a Wayback snapshot of one.
LEFT=$(
  grep -rlE '(href|src|action)=["'"'"'][^"'"'"']*(wp-json|xmlrpc\.php|/feed/|wp-login\.php|wp-admin/)' "$SITE" --include='*.html' |
    python3 -I -c '
import re, sys
from urllib.parse import urlsplit

def norm(h):
    h = h.lower().rpartition("@")[2]
    name, sep, port = h.rpartition(":")
    if not sep or not (port == "" or port.isdigit()):
        name, port = h, ""
    if name.endswith("."):
        name = name[:-1]
    if name.startswith("www."):
        name = name[4:]
    if port in ("80", "443"):
        port = ""
    return name + (":" + port if port else "")

host, base = norm(sys.argv[1]), sys.argv[2]
attr = re.compile(r"""(?:href|src|action)\s*=\s*["\x27]([^"\x27]*)["\x27]""", re.I)
endpoint = re.compile(r"(?:^|/)(?:feed|wp-json|wp-login\.php|wp-admin|xmlrpc\.php)(?:/|$)", re.I)
left = 0
for name in sys.stdin:
    name = name.rstrip("\n")
    try:
        text = open(name, encoding="utf-8", errors="surrogateescape").read()
    except OSError:
        continue
    for url in attr.findall(text):
        u = url.strip()
        if u.startswith("#"):
            continue
        parts = urlsplit("http:" + u if u.startswith("//") else u)
        if parts.scheme and parts.scheme.lower() not in ("http", "https"):
            continue
        if parts.netloc and norm(parts.netloc) != host:
            continue
        path = parts.path if parts.path.startswith("/") else "/" + parts.path
        if path.startswith(base) and endpoint.search(path[len(base):]):
            left += 1
            break
print(left)
' "$HOST" "$URLPATH"
) || LEFT=0
# Any *.html file can lack the note: not only posts and pages, but whatever a
# plugin uploaded under wp-content/ (it has no <head> to stamp, or is not a page
# at all). Name them, relative to the archive root and sorted, as unmarked.txt.
(
  cd -- "$SITE" || exit
  grep -rL --include='*.html' 'Static archive of' . || [[ $? -eq 1 ]]
) | sed 's#^\./##' | LC_ALL=C sort > "$WORK/unmarked.txt"
UNMARKED=$(wc -l < "$WORK/unmarked.txt")
# Every post and page WordPress lists as published must exist in the copy,
# whatever the theme's menus, pagination or archives happen to link to.
python3 -I - "$WORK/urls.txt" "$MIRROR" > "$WORK/unpublished.txt" << 'PY'
import os, sys, urllib.parse
urls, work = sys.argv[1:3]
for u in open(urls).read().split():
    s = urllib.parse.urlsplit(u)
    p = urllib.parse.unquote(s.path).lstrip('/')
    base = p + 'index.html' if p == '' or p.endswith('/') else p
    if s.query:
        cands = [base + '@' + s.query + '.html', base + '@' + s.query]
    else:
        cands = [base, base + '.html', p.rstrip('/') + '/index.html']
    if not any(os.path.isfile(os.path.join(work, c)) for c in cands):
        print(u)
PY
UNPUBLISHED=$(grep -c . "$WORK/unpublished.txt" || true)
SOFT404=$(grep -c . "$WORK/soft404.txt" 2> /dev/null || true)
NOTFOUND=$(grep -c ' ERROR 404' "$WORK/wget.log" || true)

# The summary below, as .archive/report.json for scripts and agents: the same
# counts under stable names, the report files they come from, the lists a build
# is judged by, and the deploy verdict (lib/report.py). status: built,
# candidate (built next to the live archive, which is unchanged), refused (not
# deployed, see the error) or live.
# No timestamp: a rebuild of an unchanged site must give the same files (e2e).
# report_json STATUS [ARCHIVE]: ARCHIVE defaults to $OUT.
report_json() {
  STATUS=$1 VERSION=$VERSION URL=$URL OUTPUT=$OUT INSTALL=$(realpath -ms -- "$WP") FIXES_FILE=$FIXES_FILE ALLOW_MISSING=${ALLOW_MISSING:-} \
    PROTECTED_CONTENT=$PROTECTED_CONTENT \
    C_pages=$HTML C_unpublished=$UNPUBLISHED C_wget_404=$NOTFOUND C_missing=$MISSING \
    C_php_links=$PHPLINKS C_soft_404=$SOFT404 C_offsite=$OFFSITE C_links_repaired=$FIXES \
    C_rotation_fixed=${ROTATED:-0} C_modernized=${MODERNIZED:-0} \
    C_external_links=${EXT_LINKS:-0} C_external_hosts=${EXT_HOSTS:-0} C_external_bad=${EXT_BAD:-0} \
    C_external_undecided=${EXT_UNDECIDED:-0} C_external_annotated=${EXT_ANNOTATED:-0} \
    C_external_wayback=${EXT_WAYBACK:-0} C_external_rewritten=${EXT_REWRITTEN:-0} \
    C_external_pending=${EXT_PENDING:-0} C_query_variants_dropped=$VARIANTS C_query_loop_pages=$PAGED \
    C_moved_redirects=$MOVED_REDIRECTS C_fix_rules=$SITE_RULES C_fix_rules_unused=$SITE_UNUSED \
    C_redirects_kept=$REDIRECTS C_protected_paths=${#PROTECT_PATHS[@]} C_protected_in_wordpress=$PROTECTED \
    C_protected_not_unlocked=$PROTECT_FAILED C_protected_skipped=$PROTECT_SKIPPED C_search_forms_removed=$SEARCH C_flash_videos=$VIDEOS \
    C_flash_videos_failed=$VIDEO_FAILED C_flash_players=${FLASH:-0} C_shortcodes_restored=${RESTORED:-0} \
    C_shortcodes_failed=${RESTORE_FAILED:-0} C_wordpress_links_left=$LEFT C_unmarked_pages=$UNMARKED \
    C_files=$INV_FILES C_files_unreferenced=$INV_UNREFERENCED C_files_excluded=$INV_EXCLUDED \
    C_files_allowed=$INV_ALLOWED C_files_pending_review=$INV_PENDING C_random_order=$RANDOM_ORDER \
    C_links_copied=${INV_LINKS_COPIED:-0} C_links_left_out=${INV_LINKS_LEFT_OUT:-0} \
    python3 -I "$LIB/report.py" write "${2:-$OUT}" || die "lib/report.py could not write the report"
}

report() {
  report_json "$1"
  echo
  echo "archived $URL -> $OUT"
  echo "  pages:                $HTML"
  echo "  published but missing: $UNPUBLISHED   (posts/pages WordPress lists that the copy lacks; .archive/unpublished.txt)"
  echo "  size:                 $(du -sh "$OUT" | cut -f1)"
  echo "  wget 404s:            $NOTFOUND"
  echo "  broken local links:   $MISSING   (list: $OUT/.archive/missing.txt)"
  echo "  links to PHP scripts: $PHPLINKS   (dead in a static copy; $OUT/.archive/php-links.txt)"
  echo "  soft 404s dropped:    $SOFT404   (files missing on the live site; .archive/soft404.txt)"
  echo "  off-site pages dropped: $OFFSITE   (broken links the live site redirected elsewhere; .archive/offsite.txt)"
  echo "  links repaired:       $FIXES   (.archive/fixes.txt)"
  echo "  photo rotation fixed: ${ROTATED:-0}   (EXIF flag browsers ignored before 2020; .archive/rotation.txt)"
  echo "  scripts modernized:   ${MODERNIZED:-0} files   (.archive/modernize.txt)"
  [[ $EXTERNAL_LINKS == off ]] ||
    echo "  links to other sites: ${EXT_LINKS:-0} to ${EXT_HOSTS:-0} hosts, ${EXT_BAD:-0} dead/parked/moved, ${EXT_UNDECIDED:-0} hosts undecided; ${EXT_ANNOTATED:-0} archived copies added, ${EXT_WAYBACK:-0} pointed at the Wayback Machine, ${EXT_REWRITTEN:-0} moved to a new address, ${EXT_PENDING:-0} snapshot lookups pending   (.archive/external.txt)"
  echo "  query-variant copies dropped: $VARIANTS   (Query Loop pages kept: $PAGED)"
  echo "  pages moved to their real address: $MOVED_REDIRECTS needing an nginx redirect   (.archive/redirects.tsv)"
  echo "  site fix rules:       $SITE_RULES ($SITE_UNUSED matched nothing)   (from ${FIXES_FILE/#$HOME/\~}; .archive/sitefixes.txt)"
  echo "  redirects kept:       $REDIRECTS"
  if [[ $PROTECTED_CONTENT == skip ]]; then
    echo "  password-protected:   $PROTECT_SKIPPED pages left out, a note in their place (PROTECTED_CONTENT=skip; .archive/protected.txt)"
  else
    echo "  password-protected:   $PROTECTED pages unlocked and archived, $PROTECT_FAILED of them failed (PROTECTED_CONTENT=archive)"
  fi
  echo "  behind basic auth:    ${#PROTECT_PATHS[@]} pages   (.archive/protected.txt)"
  echo "  search forms removed: $SEARCH pages"
  echo "  Flash videos -> .mp4: $VIDEOS ($VIDEO_FAILED failed)   (.archive/videos.txt)"
  echo "  Flash players replaced: ${FLASH:-0}, lost shortcodes restored on ${RESTORED:-0} pages (${RESTORE_FAILED:-0} failed)"
  echo "  files:                $INV_FILES ($INV_UNREFERENCED linked from no page; $INV_EXCLUDED left out as dumps/keys; $INV_ALLOWED allowed, $INV_PENDING awaiting review)   (.archive/inventory.txt)"
  echo "  symbolic links:       ${INV_LINKS_COPIED:-0} copied as files, ${INV_LINKS_LEFT_OUT:-0} left out   (.archive/links.txt)"
  echo "  random order:         $RANDOM_ORDER shortcodes   (a new order on every build; .archive/random-order.txt says where to edit)"
  echo "  pages still naming wp-json/xmlrpc/feed: $LEFT"
  echo "  HTML files without the static-archive marker: $UNMARKED   (any .html file, not only pages; .archive/unmarked.txt)"
}

# A deploy refused at step 3h: the build never goes where nginx serves. It is
# kept to look at, next to the archive as a candidate ($OUT.candidate, which
# compare --candidates and deploy --candidate know), and nginx and the live
# archive end as they were.
refuse() {
  local keep="$OUT.candidate" was
  was=${SERVED:+$SERVED$SUB}
  was=${was:-$OUT}
  if [[ -e $keep && ! -d $keep/.archive && -n $(ls -A -- "$keep" 2> /dev/null) ]]; then
    keep="$OUT.refused-$(date +%Y%m%d-%H%M%S)" # not an archive: never replaced
  fi
  rm -rf -- "$keep"
  mv "$SITE" "$keep"
  OUT=$keep
  report refused
  echo
  echo "$was is as it was; this build is in $keep" >&2
  die "$1"
}

# 3h. The archive's reports and the verdict on publishing it, still in the work
#     folder: a deploy that is refused never reaches $OUT, which nginx may be
#     serving (a rebuild), so nothing it holds is public even for a moment.
mkdir -p "$SITE/.archive"
cp "$WORK"/{wget.log,missing.txt,php-links.txt,soft404.txt,offsite.txt,protected.txt,redirects.tsv,routes.json,videos.txt,restored.txt,fixes.txt,sitefixes.txt,rotation.txt,modernize.txt,external.txt,unpublished.txt,urls.txt,random-order.txt,unmarked.txt,inventory.txt,inventory-pending.txt,inventory-excluded.txt,links.txt,links-left-out.txt} "$SITE/.archive/" 2> /dev/null || true
[[ -f $FIXES_FILE ]] && cp "$FIXES_FILE" "$SITE/.archive/fix-list.txt"
# Hard-linked files share permissions with the live install, so leave those alone.
find "$SITE" -type d -exec chmod u=rwx,g=rx,o=rx {} +
find "$SITE" -type f -links 1 -exec chmod u=rw,g=r,o=r {} +
# Not public yet, so private: a candidate's top folder (and a deploy's, until
# it is moved into place) is 0700, so other local users can't read unlocked
# pages or files awaiting review. The files inside, and their hard links, are
# left alone. A refused deploy keeps it that way.
if [[ $CANDIDATE -eq 1 || $BUILD_ONLY -eq 0 ]]; then chmod 700 "$SITE"; fi
report_json built "$SITE"
if [[ $BUILD_ONLY -eq 0 ]]; then
  # The one verdict (lib/report.py), the same report.json and submit use.
  VERDICT=$(python3 -I "$LIB/report.py" check "$SITE" --url "$URL" 2>&1) || refuse "not published:
$VERDICT
       Missing posts and pages: see .archive/unpublished.txt (ALLOW_MISSING=1 publishes anyway).
       Files for review: allow: or remove: for each in $FIXES_FILE (.archive/inventory.txt
       suggests the lines). Then deploy again. nginx was not changed."
  # Its folder, the password file for protected pages (without it nginx would
  # answer them with 500), and its block, which a kept block must allow.
  prepare_publish "$SITE" || refuse "not published: $(cat "$BK/why")
       nginx was not changed."
fi

# 3i. Move into place. A deploy's build goes into a folder of its own, still
#     private: nothing serves it until step 4 names it. A build or candidate
#     replaces its own folder (nothing serves those), keeping the previous
#     copy until the new one is there.
if [[ $BUILD_ONLY -eq 0 ]]; then
  mkdir -p -- "$(dirname -- "$GEN")"
  mv "$SITE" "$GEN"
else
  if [[ -e $OUT ]]; then
    PREV="$OUT.prev-$(date +%Y%m%d-%H%M%S)"
    mv "$OUT" "$PREV"
    SWAPPED=1
  fi
  mv "$SITE" "$OUT"
fi

if [[ $CANDIDATE -eq 1 ]]; then
  if [[ $DIRTY -eq 1 ]]; then
    log "putting the nginx block for $URLPATH back as it was"
    restore_nginx
  fi
  SWAPPED=0
  [[ -n $PREV ]] && rm -rf "$PREV"
  report candidate
  echo
  if [[ $WAS_STATIC -eq 1 ]]; then
    echo "candidate only: the live archive${SERVED:+ in $SERVED$SUB} and nginx are as they were."
  else
    echo "candidate only: $URLPATH is not static yet, so this is a plain build; nginx untouched."
  fi
  echo "Compare it with the live archive, and check the deploy verdict in .archive/report.json."
  echo "wp-static-archive compare --candidates $SITE_NAME shows what a deploy would change;"
  echo "wp-static-archive deploy $SITE_NAME publishes a new build."
  exit 0
fi

if [[ $BUILD_ONLY -eq 1 ]]; then
  report built
  echo
  SERVERS=${CONFS[*]:-the server block for $HOST}
  if [[ $SERVABLE -eq 0 ]]; then
    echo "built only: nginx untouched. $OUT does not end in $SUB, so there is no"
    echo "nginx block to print; .archive/routes.json says what a server must do to"
    echo "serve it at $URLPATH. Build into a folder ending in $SUB for an nginx block."
  elif [[ -n $SUB ]]; then
    echo "built only: nginx untouched. To serve it: wp-static-archive deploy $SITE_NAME,"
    echo "or add this to $SNIP and include that snippet in: $SERVERS"
  else
    echo "built only: nginx untouched. deploy does not handle a root install yet."
    echo "To serve it, replace the site's own 'location / { ... }' in $SERVERS"
    echo "with this block (nginx refuses both at once). The WordPress install stays"
    echo "as it is, so putting the old location back undoes it."
  fi
  echo "Serving it with something else: .archive/ holds the build reports, with local"
  echo "paths and the fix list. The nginx block denies it; another server must too,"
  echo "or copy the archive without it (rsync -a --exclude=.archive $OUT/ ...)."
  echo
  [[ $SERVABLE -eq 0 ]] || new_block
  # Nothing is served from a build-only copy, so the previous one isn't needed.
  SWAPPED=0
  [[ -n $PREV ]] && rm -rf "$PREV"
  record_site built || true
  exit 0
fi

# ---------------------------------------------------------------- 4. serve it
# The block that names the build's folder, the reload, and the live check
# (publish, above). From here a failure puts nginx back as it was.
publish
OUT=$PUBLISHED
report live
commit_site
echo "  live:                 yes (nginx block in $SNIP)"
