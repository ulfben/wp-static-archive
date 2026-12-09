#!/usr/bin/env python3
"""
Run by wp-static-archive on a freshly mirrored archive (before link repair), or
by hand on an existing one. It only edits the archive, never the install:

  lib/modernize.py --site ARCHIVE_ROOT --sub /2014 --url https://host/2014/ --reports DIR

Makes the archived pages work without the services and plugins they were
built around, with as little JavaScript as possible:

  * Photo links open in one small native viewer (lib/viewer.js, saved in the
    archive as archive-lightbox.js; a <dialog>)
    instead of WP jQuery Lightbox or NextGEN's SimpleLightbox.
  * Scripts that cannot work or do nothing without WordPress are removed:
    NextGEN's paging and helpers, Flash players, comment-reply, the WordPress
    media editor that some themes loaded on every page, page preloaders.
  * Social widgets (Twitter, Facebook, Instagram) become the plain links and
    quotes they fall back to; dead embeds (a closed poll, a radio player that
    refuses framing) become links; a Google map (JS API with a key, or an old http:// frame) becomes an
    OpenStreetMap embed and a link.
  * jQuery-driven slideshows and carousels become a CSS crossfade, a jQuery
    video background a native <video>, jQuery drop-down menus and tooltips CSS
    ones, a jQuery toggle a <details>, script-drawn scrollbars native scrolling.
  * Google Fonts are copied into the archive (archive-fonts/), so pages do not
    depend on Google and old http:// links are not blocked as mixed content.
    A variable font's rule repeated for every weight becomes one rule with a
    weight range.
  * Small theme fixes for what modern WordPress styles did to old themes
    (themes/<theme>.css, added to pages that use that theme).
  * Theme and page-builder scripts that only did what HTML and CSS do now
    (Eventum's Bootstrap, countdown and counters; Visual Composer's full-width
    rows and sliders) are replaced by a few lines without jQuery.
  * jQuery itself is dropped from every page where nothing left uses it.

Every change is listed in REPORTS/modernize.txt. Running it twice changes
nothing the second time.

Each of these is a named rule (RULES at the end). A site's fix list can turn
one off, everywhere or for some files, when it breaks something there:

  why: the gallery's own script still needs jQuery
  skip: jquery
  files: gallery/**
"""

import argparse
import fnmatch
import hashlib
import html
import os
import posixpath
import re
import shutil
import sys
import urllib.parse
import urllib.request

# lib/ itself, which `python3 -I` leaves off the path: common.py is next to this.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import common  # noqa: E402

VIEWER = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'viewer.js')


def rel(run, f):
    return os.path.relpath(f, run.root).replace(os.sep, '/')


def ref_from(page, target):
    """Relative address of file `target` as written in `page`."""
    return os.path.relpath(target, os.path.dirname(page)).replace(os.sep, '/')


def local_path(run, page, ref):
    """The archive file an address in `page` points at, or None if it is elsewhere."""
    ref = html.unescape(ref).split('#')[0]
    u = urllib.parse.urlsplit(ref)
    if u.scheme or ref.startswith('//'):
        if common.host_key(u.netloc) != run.host or not (u.path + '/').startswith(
            run.sub + '/'
        ):
            return None
        path = os.path.join(run.root, u.path[len(run.sub) :].lstrip('/'))
    elif ref.startswith('/'):
        if not (u.path + '/').startswith(run.sub + '/'):
            return None
        path = os.path.join(run.root, u.path[len(run.sub) :].lstrip('/'))
    else:
        path = os.path.join(os.path.dirname(page), urllib.parse.unquote(u.path))
    path = os.path.normpath(path)
    for p in (path, path + '@' + u.query if u.query else None):
        if p and os.path.isfile(p):
            return p
    return None


def root_relative(run, url):
    """https://host/2021/x.mp4 -> /2021/x.mp4 (works on any copy of the archive)."""
    u = urllib.parse.urlsplit(html.unescape(url))
    if common.host_key(u.netloc) == run.host:
        return u.path + ('?' + u.query if u.query else '')
    return url


# ------------------------------------------------------------------ what goes
# Scripts by address. (pattern, why)
DROP_SRC = [
    (r'/wp-jquery-lightbox/', 'WP jQuery Lightbox (replaced by archive-lightbox.js)'),
    (
        r'/nextgen-gallery/static/',
        'NextGEN scripts (lightbox replaced; paging and helpers need WordPress)',
    ),
    (
        r'/simple-flash-video/|/flv-embed/',
        'Flash video players (videos are native now)',
    ),
    (r'wp-includes/js/comment-reply', 'comment reply (the archive takes no comments)'),
    (
        r'platform\.twitter\.com/widgets\.js',
        'Twitter widgets (the plain links and quotes stay)',
    ),
    (r'instagram\.com/embed\.js', 'Instagram embed script'),
    (r'connect\.facebook\.net', 'Facebook SDK'),
    (r'iframeresizer', 'iframe resizer of a dead poll service'),
    (r'cloud\.github\.com/', 'a script from cloud.github.com, which no longer exists'),
    (
        r'maps\.googleapis\.com/maps/api/js|otter-blocks/build/blocks/maps\.js',
        'Google Maps API (map replaced)',
    ),
    (
        r'zeebizzcard/includes/js/(doubletaptogo|jquery\.cycle\.all|jquery\.slidemenu|jquery\.easing|jquery-ui-[\d.]+\.custom)',
        'theme menu/slideshow scripts (CSS now)',
    ),
    (
        r'internet-archive-wayback-machine-link-fixer/',
        'Internet Archive link fixer (needs WordPress and its REST API)',
    ),
    (r'video-background/js/vidbg', 'jQuery video background (native <video> now)'),
    (
        r'eventum/js/queryloader2',
        'page preloader (hid the page until every image had loaded)',
    ),
    # web_studio: its own jQuery 1.4 (loaded after WordPress's, so it took over
    # $), jQuery UI and plugins for a fake scrollbar, a custom scrollbar, a
    # carousel, tooltips and an AJAX contact form posting to PHP.
    (
        r'themes/web_studio[\w.-]*/(js/(jquery-1\.4|jquery-ui-[\d.]+\.custom|jquery\.mousewheel|jScrollPane'
        r'|tagTooltip|slider|loopedslider|custom)(\.min)?\.js|library/tfuse_framework/js/sendmail\.js)',
        'theme scripts: jQuery 1.4, scrollers, carousel, tooltips, contact form (native scrolling and CSS now)',
    ),
]
# The WordPress media editor (upload, Backbone views) that some themes loaded on
# every public page. Only when a page has it: these names mean nothing elsewhere.
MEDIA_EDITOR_SIGN = 'wp-includes/js/media-views'
MEDIA_EDITOR_SRC = (
    r'wp-includes/js/(utils|underscore|backbone|wp-util|wp-backbone|shortcode|clipboard|api-request'
    r'|media-[\w-]+|plupload/[\w.-]+|mediaelement/[\w.-]+|jquery/ui/(core|mouse|sortable)'
    r'|dist/(dom-ready|hooks|i18n|a11y))(\.min)?\.js'
)
MEDIA_EDITOR_INLINE = (
    r'\b(_wpUtilSettings|_wpMediaModelsL10n|pluploadL10n|mejsL10n|_wpmejsSettings|wpApiSettings'
    r'|_wpMediaViewsL10n|userSettings)\b|wp\.i18n\.setLocaleData'
)
MEDIA_EDITOR_CSS = r'wp-includes/(js/mediaelement/|css/media-views|js/imgareaselect/)'
# Inline scripts by content.
DROP_INLINE = [
    (r'\bJQLBSettings\b', 'WP jQuery Lightbox settings'),
    (
        r'\b(photocrati_ajax|nggLastTimeoutVal|ngg_tiktok_gallery_settings|ngg_video_gallery_settings)\b'
        r'|var galleries = \{\}',
        'NextGEN settings',
    ),
    (r'\bShadowbox\.', 'Shadowbox (Flash video pop-up) set-up'),
    (r'twitter-wjs', 'Twitter widget loader'),
    (r'facebook-jssdk', 'Facebook SDK loader'),
    (r'\biFrameResize\(', 'iframe resizer call'),
    (r'\biawmlfArchivedLinks\b', 'Internet Archive link fixer settings'),
    (r'themeisleGoogleMaps', 'Google map set-up (map replaced)'),
    (r'\.vidbg\(', 'video background set-up (native <video> now)'),
    (
        r"\$\('#nav ul'\)\.css\(\{display: 'none'\}\)|doubleTapToGo\(",
        'jQuery menu animation (CSS menu)',
    ),
    (r"\.slideshow'\)\.cycle\(", 'jQuery Cycle slideshow (CSS crossfade now)'),
    (r'new QueryLoader2', 'page preloader set-up'),
    (r'\.jScrollPane\(', 'custom scrollbar set-up (native scrolling now)'),
    (r'\.loopedSlider\(', 'carousel set-up (CSS crossfade now)'),
    (r"\('\.filter-arrow'\)\.click\(", 'filter toggle (<details> now)'),
]
DROP_CSS = [
    (r'/wp-jquery-lightbox/', 'WP jQuery Lightbox styles'),
    (r'nextgen-gallery/static/Lightbox/', 'NextGEN lightbox styles'),
    (
        r'themes/web_studio[\w.-]*/css/jScrollPane\.css',
        'custom scrollbar styles (native scrolling now)',
    ),
]


# Stylesheets WordPress and plugins load on every page, dropped from a page
# where nothing uses them: (stylesheet, what on the page needs it, report).
# NextGEN loads Font Awesome, its slider's styles and its video and trigger
# button styles wherever a gallery is; the archive's slideshows are a CSS
# crossfade and its videos plain <video>. What a page needs is looked for in
# class attributes (and script addresses), never in the stylesheet's own link.
def CLASS_IN(rx):
    return r'class=["\'][^"\']*(?<![\w-])(?:' + rx + ')'


def SCRIPT_SRC(rx):
    return r'<script\b[^>]*\bsrc=["\'][^"\']*(?:' + rx + ')'


UNUSED_CSS = [
    (
        r'wp-includes/css/dashicons(\.min)?\.css',
        CLASS_IN(r'dashicons\b'),
        'Dashicons (no icon on the page uses them)',
    ),
    (
        r'wp-includes/css/buttons(\.min)?\.css',
        CLASS_IN(r'wp-core-ui'),
        'WordPress admin button styles',
    ),
    (
        r'nextgen-gallery/static/FontAwesome/css/(all|v4-shims)(\.min)?\.css',
        CLASS_IN(r'fa[srlbd]?(?![\w-])|fa-'),
        'Font Awesome (no icon on the page uses it)',
    ),
    (
        r'nextgen-gallery/static/Slideshow/slick/slick(-theme)?\.css',
        CLASS_IN(r'slick-') + '|' + SCRIPT_SRC('slick'),
        'NextGEN slider styles (the slideshow is a CSS crossfade)',
    ),
    (
        r'nextgen-gallery/static/GalleryDisplay/trigger_buttons\.css',
        CLASS_IN(r'ngg-trigger'),
        'NextGEN trigger button styles',
    ),
    (
        r'nextgen-gallery/static/GalleryDisplay/video_play_overlay\.css',
        CLASS_IN(r'ngg-video'),
        'NextGEN video overlay styles',
    ),
    (
        r'simple-flash-video/shadowbox\.css',
        CLASS_IN(r'sb-|shadowbox') + '|' + SCRIPT_SRC('shadowbox'),
        'Shadowbox styles (the Flash videos are <video> now)',
    ),
]
NOT_JS = re.compile(
    r'\btype\s*=\s*["\']?(application/(ld\+)?json|importmap|speculationrules|module|text/(template|html|x-))',
    re.I,
)
SCRIPT = re.compile(r'[ \t]*<script\b([^>]*)>(.*?)</script>[ \t]*\n?', re.I | re.S)
LINK = re.compile(r'[ \t]*<link\b[^>]*>[ \t]*\n?', re.I)


def ATTR(name):
    return re.compile(
        r'\b' + name + r"""\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I
    )


SRC, HREF, REL_ = ATTR('src'), ATTR('href'), ATTR('rel')


def attr(rx, tag):
    m = rx.search(tag)
    return html.unescape(next(g for g in m.groups() if g is not None)) if m else None


def strip_scripts(run, page, t, done):
    media = MEDIA_EDITOR_SIGN in t

    def script(m):
        attrs, body = m.group(1), m.group(2)
        src = attr(SRC, attrs)
        if src:
            for rx, why in DROP_SRC:
                if re.search(rx, src, re.I):
                    done.add(why)
                    return ''
            if media and re.search(MEDIA_EDITOR_SRC, src, re.I):
                done.add(
                    'WordPress media editor scripts (admin only, loaded on every page by the theme)'
                )
                return ''
            return m.group(0)
        if NOT_JS.search(attrs):
            return m.group(0)
        for rx, why in DROP_INLINE:
            if re.search(rx, body):
                done.add(why)
                return ''
        if media and re.search(MEDIA_EDITOR_INLINE, body):
            done.add('WordPress media editor settings')
            return ''
        return m.group(0)

    t = SCRIPT.sub(script, t)

    def link(m):
        tag = m.group(0)
        href = attr(HREF, tag) or ''
        if 'stylesheet' in (attr(REL_, tag) or '').lower():
            for rx, why in DROP_CSS:
                if re.search(rx, href, re.I):
                    done.add(why)
                    return ''
            if media and re.search(MEDIA_EDITOR_CSS, href, re.I):
                done.add('WordPress media editor styles')
                return ''
            for rx, needed, why in UNUSED_CSS:
                if re.search(rx, href, re.I) and not re.search(needed, t):
                    done.add(why)
                    return ''
        if re.search(
            r'preconnect|dns-prefetch', attr(REL_, tag) or '', re.I
        ) and re.search(
            r'fonts\.(googleapis|gstatic)\.com|maps\.googleapis\.com', href
        ):
            return ''
        return tag

    t = LINK.sub(link, t)
    # QueryLoader2's colour fields are only read by its set-up script
    # and its white overlay is in the page itself; the loader used to remove it
    if 'new QueryLoader2' not in t:
        t = re.sub(
            r'[ \t]*<input type="hidden" id="hidden_(id|pre)"[^>]*>\s*\n?', '', t
        )
        t = re.sub(r'[ \t]*<div id="qLoverlay"></div>[ \t]*\n?', '', t)
    return t


# ------------------------------------------------------------------ widgets
FB_DIV = re.compile(
    r'<div class="fb-(follow|like|page|like-box)"([^>]*)>\s*</div>', re.I
)
FB_ROOT = re.compile(r'\s*<div id="fb-root"></div>', re.I)
INSTAGRAM = re.compile(
    r'<blockquote class="instagram-media"(.*?)</blockquote>', re.I | re.S
)
SR_FRAME = re.compile(
    r'<iframe\b[^>]*\bsrc="https?://(?:www\.)?sverigesradio\.se/embed/publication/(\d+)[^"]*"[^>]*>\s*</iframe>',
    re.I,
)
POLL_FRAME = re.compile(
    r'<iframe\b[^>]*\bsrc=[\'"]https?://poll\.fbapp\.io/[^>]*>\s*</iframe>', re.I
)
OTTER_MAP = re.compile(
    r'<div style="height:([^"]*)" class="wp-block-themeisle-blocks-google-map" id="([\w-]+)"></div>'
)
# The embed code Google Maps gave out until ~2013: an iframe of maps.google.com
# with the map in its query (ll= centre, z= zoom, q= the place searched for).
# Old copies use http://, which browsers block on an https page. The code came
# with a "View larger map" link below the frame, which the caption replaces;
# a paragraph holding only those two becomes the figure.
GOOGLE_MAP_FRAME = re.compile(
    r"""(<p>\s*)?<iframe\b[^>]*\bsrc=["'](?:https?:)?//maps\.google\.[a-z.]+/maps\?"""
    r"""((?=[^"']*output=embed)[^"']*)["'][^>]*>\s*</iframe>"""
    r"""(?:\s*<br\s*/?>\s*(?:<small>)?<a\b[^>]*\bhref=["'](?:https?:)?//maps\.google\.[^>]*>"""
    r"""\s*View larger map\s*</a>(?:</small>)?)?(\s*</p>)?""",
    re.I,
)


def osm_figure(lat, lon, zoom, style, place='', marker=True):
    """An OpenStreetMap embed of lat/lon at a Google zoom level, with a caption link."""
    d = 360 / 2**zoom * 1.2
    bbox = f'{lon - d:.5f},{lat - d / 2:.5f},{lon + d:.5f},{lat + d / 2:.5f}'
    pin = f'&amp;marker={lat},{lon}' if marker else ''
    view = f'#map={zoom}/{lat}/{lon}'
    if marker:
        link = f'https://www.openstreetmap.org/?mlat={lat}&amp;mlon={lon}{view}'
    elif place:
        link = (
            'https://www.openstreetmap.org/search?query='
            + html.escape(urllib.parse.quote(place))
            + view
        )
    else:
        link = 'https://www.openstreetmap.org/' + view
    place = html.escape(place)
    title = f'Map: {place}' if place else 'Map'
    return (
        f'<figure class="archive-map"><iframe title="{title}" loading="lazy" style="{style}" '
        f'src="https://www.openstreetmap.org/export/embed.html?bbox={bbox}&amp;layer=mapnik{pin}">'
        f'</iframe><figcaption><a href="{link}">{place or "Open the map in OpenStreetMap"}</a></figcaption></figure>'
    )


# "Share this" buttons: links that ask a social network to post the current
# page. In an archive they share nothing worth sharing and lead to dead or
# login-only dialogs. Links to profiles and posts are not matched.
SHARE_HREF = re.compile(
    r'^\s*(?:https?:)?//(?:[\w-]+\.)*(?:'
    r'facebook\.com/(?:sharer(?:/sharer)?\.php|share\.php|dialog/(?:share|feed))'
    r'|(?:twitter|x)\.com/(?:share\b|intent/(?:tweet|post)\b)'
    r'|linkedin\.com/(?:shareArticle|sharing/share-offsite|cws/share)'
    r'|plus\.google\.com/share'
    r'|pinterest\.[a-z.]+/pin/create'
    r'|reddit\.com/submit|tumblr\.com/(?:share|widgets/share)|getpocket\.com/(?:save|edit)'
    r')|^\s*javascript:.*\bpinmarklet\b',
    re.I | re.S,
)
A_TAG = re.compile(r'<a\b([^>]*)>(.*?)</a>', re.I | re.S)
HREF_ATTR = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I | re.S)
GONE = '\x00share\x00'
EMPTIED = re.compile(
    r'<(li|ul|ol|p|span|div)\b[^>]*>(?:\s|&nbsp;)*(?:'
    + GONE
    + r'(?:\s|&nbsp;)*)+</\1>',
    re.I,
)


def tags_text(s):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', s))).strip()


def share_buttons(t, done):
    def one(m):
        h = HREF_ATTR.search(m.group(1))
        if not h or not SHARE_HREF.search(
            html.unescape(h.group(1) if h.group(1) is not None else h.group(2))
        ):
            return m.group(0)
        done.add('"share this" buttons removed')
        text = tags_text(m.group(2))
        tag = re.fullmatch(r'(?:tweet|share|post)\s+(#\w+)', text, re.I)
        if tag:  # "Tweet #ExampleConf13": the hashtag is the content
            return tag.group(1)
        return html.escape(text, quote=False) if text else GONE

    t2 = A_TAG.sub(one, t)
    if t2 == t:
        return t
    while True:  # lists and boxes that held nothing but share buttons
        t3 = EMPTIED.sub(GONE, t2)
        if t3 == t2:
            break
        t2 = t3
    return re.sub(r'[ \t]*' + GONE + r'[ \t]*\n?', '', t2)


def widgets(run, page, t, done):
    def fb(m):
        url = attr(ATTR('data-href'), m.group(2))
        if not url:
            return m.group(0)
        done.add('Facebook button -> link')
        return f'<a class="archive-social" href="{html.escape(url)}">Follow us on Facebook</a>'

    t = FB_DIV.sub(fb, t)
    if 'class="fb-' not in t:
        t = FB_ROOT.sub('', t)

    def insta(m):
        link = attr(ATTR('data-instgrm-permalink'), m.group(1)) or ''
        paras = [
            tags_text(p) for p in re.findall(r'<p\b[^>]*>(.*?)</p>', m.group(1), re.S)
        ]
        paras = [
            p for p in paras if p and p.lower() not in ('view this post on instagram',)
        ]
        done.add('Instagram embed -> quote and link')
        body = ''.join(f'<p>{html.escape(p)}</p>' for p in paras)
        return (
            f'<blockquote class="archive-embed">{body}'
            f'<p><a href="{html.escape(link.split("?")[0])}">View this post on Instagram</a></p></blockquote>'
        )

    t = INSTAGRAM.sub(insta, t)

    def sr(m):
        done.add('Sveriges Radio player (no longer allowed in other sites) -> link')
        return f'<a href="https://sverigesradio.se/artikel/{m.group(1)}">Listen on Sveriges Radio</a>'

    t = SR_FRAME.sub(sr, t)
    if POLL_FRAME.search(t):
        done.add('closed Facebook poll embed removed')
        t = POLL_FRAME.sub('', t)

    def osm(m):
        height, cid = m.group(1), m.group(2)
        cfg = re.search(r'container:\s*"' + re.escape(cid) + r'".*?\}\s*\)', t, re.S)
        if not cfg:
            return m.group(0)

        def get(k):
            m2 = re.search(
                r'"' + k + r'":(?:"((?:[^"\\]|\\.)*)"|([^,}]*))', cfg.group(0)
            )
            return (
                None
                if not m2
                else (m2.group(1) if m2.group(1) is not None else m2.group(2))
            )

        lat, lon, place, zoom = (
            get('latitude'),
            get('longitude'),
            get('location') or '',
            int(get('zoom') or 15),
        )
        if not (lat and lon):
            return m.group(0)
        done.add('Google map (API key, JS) -> OpenStreetMap embed and link')
        return osm_figure(
            float(lat),
            float(lon),
            zoom,
            f'height:{height}',
            html.unescape(place).strip(),
        )

    t = OTTER_MAP.sub(osm, t)

    def old_map(m):
        q = urllib.parse.parse_qs(html.unescape(m.group(2)))

        def one(k):
            return (q.get(k) or [''])[0]

        ll = re.fullmatch(
            r'\s*(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)\s*', one('ll') or one('center')
        )
        if not ll:
            return m.group(0)
        zoom = int(one('z')) if one('z').isdigit() else 15
        frame = re.search(r'<iframe\b[^>]*>', m.group(0)).group(0)
        size = [
            f'{k}:{v}px'
            for k, v in (
                ('height', attr(ATTR('height'), frame)),
                ('max-width', attr(ATTR('width'), frame)),
            )
            if v and v.isdigit()
        ]
        done.add(
            'Google Maps frame (http://, blocked on https pages) -> OpenStreetMap embed and link'
        )
        # the frame's centre is not where its pin was (Google moved the map
        # to fit the pin's bubble), so the map has no pin; the place is named
        fig = osm_figure(
            float(ll.group(1)),
            float(ll.group(2)),
            zoom,
            ';'.join(size) or 'height:300px',
            one('q').strip(),
            marker=False,
        )
        if m.group(1) and m.group(3):  # the paragraph held only the map
            return fig
        return (m.group(1) or '') + fig + (m.group(3) or '')

    t = GOOGLE_MAP_FRAME.sub(old_map, t)
    t = share_buttons(t, done)
    return t


# An old http:// YouTube frame is blocked as mixed content on an https page, so
# the visitor sees an empty box (in WordPress too). YouTube serves the same
# player over https, so only the scheme changes. Other hosts stay as they are:
# not every host that answered http:// then answers https:// now.
HTTP_YOUTUBE_FRAME = re.compile(
    r"""(<iframe\b[^>]*?\bsrc\s*=\s*["'])http://"""
    r"""((?:www\.)?youtube(?:-nocookie)?\.com/embed/)""",
    re.I,
)


def https_embeds(run, page, t, done):
    t, n = HTTP_YOUTUBE_FRAME.subn(r'\1https://\2', t)
    if n:
        done.add('YouTube frame (http://, blocked on https pages) -> https://')
    return t


# ------------------------------------------------------------------ slideshows, video
def fade_css(n, slot=5, fade=1):
    total = slot * n

    def p(s):
        return f'{100 * s / total:.3f}%'

    c = f'archive-fade-{n}'
    css = [
        f'@keyframes {c}{{0%{{opacity:0}}{p(fade)}{{opacity:1}}{p(slot)}{{opacity:1}}{p(slot + fade)}{{opacity:0}}100%{{opacity:0}}}}',
        f'.{c}>*{{animation:{c} {total}s linear infinite}}',
    ]
    css += [
        f'.{c}>:nth-child({k}){{animation-delay:{slot * (k - 1) - fade}s}}'
        for k in range(1, n + 1)
    ]
    return ''.join(css)


FADE_BASE = (
    '.archive-fade{position:relative;overflow:hidden}.archive-fade>*{display:block!important;opacity:0}'
    '.archive-fade>*+*{position:absolute;top:0;left:0}.archive-fade:hover>*{animation-play-state:paused}'
    '@media (prefers-reduced-motion:reduce){.archive-fade>*{animation:none!important}'
    '.archive-fade>:first-child{opacity:1}}'
)


def slideshows(run, page, t, done):
    # zeebizzcard: <div class="slideshow"> of <img>s, run by jQuery Cycle
    if ".slideshow').cycle(" in t:

        def cyc(m):
            inner = re.sub(r'<br\s*/?>', '', m.group(2))
            n = len(re.findall(r'<img\b', inner))
            if n < 2:
                return m.group(0)
            done.add('jQuery Cycle slideshow -> CSS crossfade')
            return (
                m.group(1).replace(
                    'class="slideshow"',
                    f'class="slideshow archive-fade archive-fade-{n}"',
                )
                + inner
                + '</div>'
            )

        t = re.sub(r'(<div class="slideshow">)(.*?)</div>', cyc, t, flags=re.S)

    # NextGEN slideshow: hidden until its script showed it
    def ngg(m):
        n = len(re.findall(r'<a\b', m.group(2)))
        opening = re.sub(r'display:\s*none;?', '', m.group(1))
        if n < 2:
            return opening + m.group(2) + '</div>'
        done.add('NextGEN slideshow -> CSS crossfade')
        opening = opening.replace(
            'class="ngg-galleryoverview ngg-slideshow"',
            f'class="ngg-galleryoverview ngg-slideshow archive-fade archive-fade-{n}"',
        )
        return opening + m.group(2) + '</div>'

    t = re.sub(
        r'(<div class="ngg-galleryoverview ngg-slideshow"[^>]*>)((?:(?!<div\b).)*?)</div>',
        ngg,
        t,
        flags=re.S,
    )
    # web_studio: loopedSlider carousel, slides hidden until its script showed them
    if '.loopedSlider(' in t:

        def looped(m):
            n = len(re.findall(r'<div class="slide-image\b', m.group(1)))
            if n < 2:
                return m.group(0)
            done.add('jQuery carousel -> CSS crossfade')
            return f'<div class="slides archive-fade archive-fade-{n}">' + m.group(1)

        t = re.sub(
            r'<div class="slides">((?:\s*<div class="slide-image\b[^>]*>(?:(?!<div\b).)*?</div>)+)',
            looped,
            t,
            flags=re.S,
        )
    return t


def theme_widgets(run, page, t, done):
    """web_studio: jQuery tooltips and a jQuery filter toggle, as HTML and CSS
    (themes/web_studio_3.1.css)."""
    # Tooltips: the script added the top and bottom of the bubble around each
    # one and positioned it on hover. The markup now has them; CSS shows it.
    if '/tagTooltip.js' in t and 'class="tipTop"' not in t:
        new = re.sub(
            r'(<div class="tipCont">)(\s*<div class="tipMiddle">.*?</div>)(\s*</div>)',
            r'\1<div class="tipTop"></div>\2<div class="tipBot"></div>\3',
            t,
            flags=re.S,
        )
        new = re.sub(r'(<div class="tooltip">\s*<span)>', r'\1 tabindex="0">', new)
        if new != t:
            done.add('jQuery tooltip -> CSS tooltip')
            t = new
    # Filter: an arrow link whose click slid the filter bar open. A <details>
    # opens and closes it without script, from the keyboard too.
    if "('.filter-arrow').click(" in t:

        def filt(m):
            done.add('jQuery filter toggle -> <details>')
            title = m.group(1) or ''
            return (
                f'<details class="archive-filter"><summary class="slider-filter-wrapper"{title}>'
                f'<span class="filter-arrow"></span><span class="arrowup"></span></summary>'
                f'{m.group(2)}</details>'
            )

        t = re.sub(
            r'<div class="slider-filter-wrapper">\s*<a href="javascript:void\(0\)" class="filter-arrow"'
            r'( title="[^"]*")?>(?:&nbsp;|\s)*</a>\s*</div>\s*(<div class="filter-content">.*?</div>)',
            filt,
            t,
            flags=re.S,
        )
    # The strip of posts scrolls natively now (touch, trackpad, scrollbar), but
    # the site is built around the mouse wheel moving it sideways, which the
    # browser does not do by itself. A few lines, no jQuery.
    if (
        'themes/web_studio' in t
        and 'id="content-scroll"' in t
        and 'id="archive-wheel"' not in t
        and '</body>' in t
    ):
        done.add('mouse wheel scrolls the post strip sideways (small script)')
        t = t.replace('</body>', WHEEL_SCRIPT + '\n</body>', 1)
    return t


WHEEL_SCRIPT = (
    '<script id="archive-wheel">'
    "document.querySelectorAll('#content-scroll').forEach(function(s){"
    "s.addEventListener('wheel',function(e){"
    'if(e.ctrlKey||Math.abs(e.deltaX)>=Math.abs(e.deltaY)||s.scrollWidth<=s.clientWidth)return;'
    'var d=e.deltaY*(e.deltaMode===1?40:e.deltaMode===2?s.clientWidth:1);'
    'e.preventDefault();'
    "s.scrollBy({left:d*2,behavior:Math.abs(d)>=50?'smooth':'auto'});"
    '},{passive:false});});</script>'
)


# ------------------------------------------------------------------ eventum
# Themeum's Eventum (2019): Bootstrap, a countdown, counters, masonry and a
# one-page nav on every page, all on jQuery. What the pages still need, the
# mobile menu's collapse toggles and the header that sticks after scrolling,
# is a few lines without jQuery; the rest did nothing in an archive.
EVENTUM_JS = re.compile(
    r'[ \t]*<script\b[^>]*\bsrc=["\'][^"\']*themes/eventum/js/'
    r'(?:bootstrap|jquery\.countdown|jquery\.counterup|masonry\.pkgd|loopcounter|jquery\.nav'
    r'|main-onepage|main|waypoints)(?:\.min)?\.js[^"\']*["\'][^>]*>\s*</script>[ \t]*\n?',
    re.I,
)
# The countdown to the event: digits a script filled in, zeros since the day.
# The event's name and dates below it stay.
COUNTDOWN = re.compile(
    r'<div class="counter-class"[^>]*><div id="countdown-timer">'
    r'(?:<div class="countdown-section">(?:(?!</div>).)*</div>)+</div></div>',
    re.S,
)
# A style rule the theme added to <head> with jQuery, as a plain <style>.
HEAD_STYLE = re.compile(
    r'<script>\s*jQuery\("head"\)\.append\("(<style>[^"<]*</style>)"\);\s*</script>'
)
EVENTUM_SCRIPT = (
    '<script id="archive-eventum">'
    # Bootstrap's collapse: the menu button and the submenu toggles
    "document.addEventListener('click',function(e){var b=e.target.closest('[data-toggle=\"collapse\"]');"
    'if(!b)return;e.preventDefault();var o=false;'
    "document.querySelectorAll(b.getAttribute('data-target')).forEach(function(x){o=x.classList.toggle('in')});"
    "b.classList.toggle('collapsed',!o);b.setAttribute('aria-expanded',o)});"
    # the header sticks to the top after the first 60 pixels
    '(function(h){if(!h)return;function f(){var s=scrollY>60;'
    "['animated','fadeInDown','sticky'].forEach(function(c){h.classList.toggle(c,s)})}"
    "addEventListener('scroll',f,{passive:true});f()})(document.getElementById('masthead'));"
    '</script>'
)


def eventum(run, page, t, done):
    if 'themes/eventum/' not in t:
        return t
    new = EVENTUM_JS.sub('', t)
    if new != t:
        done.add(
            'theme scripts: Bootstrap, countdown, counters, masonry, one-page nav '
            '(menu toggles and sticky header: a small script)'
        )
        t = new
    new = COUNTDOWN.sub('', t)
    if new != t:
        done.add('countdown to the event removed (it showed zeros)')
        t = new
    new = HEAD_STYLE.sub(r'\1', t)
    if new != t:
        done.add('style added by jQuery -> <style>')
        t = new
    if (
        'data-toggle="collapse"' in t
        and 'id="archive-eventum"' not in t
        and '</body>' in t
    ):
        t = t.replace('</body>', EVENTUM_SCRIPT + '\n</body>', 1)
    return t


# ------------------------------------------------------------------ visual composer
# WPBakery's Visual Composer: its front-end script stretches rows to the window
# width and runs the flexslider galleries and parallax rows, on jQuery. A full
# width row is a few lines without it; a gallery becomes a strip of slides that
# scrolls and swipes natively, with the theme's arrows; parallax rows just
# scroll. Pages with anything else of its script (tabs, accordions, charts,
# grids, animations) are left as they are.
VC_NEEDS_SCRIPT = re.compile(
    r'class=["\'][^"\']*\b(?:vc_tta|wpb_tabs|wpb_accordion|wpb_tour|vc_pie|vc_progress_bar'
    r'|wpb_animate_when_almost_visible|vc_toggle|vc_images_carousel|vc_grid|vc_masonry'
    r'|wpb_gmaps|vc_parallax-inner)\b|data-vc-parallax-image'
)
VC_JS = re.compile(
    r'[ \t]*<script\b[^>]*\bsrc=["\'][^"\']*js_composer/assets/(?:js/dist/js_composer_front'
    r'|lib/bower/flexslider/jquery\.flexslider|lib/bower/skrollr/dist/skrollr)[\w.-]*\.js[^"\']*'
    r'["\'][^>]*>\s*</script>[ \t]*\n?',
    re.I,
)
VC_IE9 = re.compile(r'<!--\[if lte IE 9\]><link[^>]*vc_lte_ie9[^>]*><!\[endif\]-->')
VC_GALLERY = re.compile(
    r'<div class="(wpb_gallery_slides wpb_flexslider [^"]*)"([^>]*)><ul class="slides">(.*?)</ul>',
    re.S,
)
VC_SCRIPT = (
    '<script id="archive-vc">(function(){'
    # full-width rows: as wide as the window, content where it was
    "var r=document.querySelectorAll('[data-vc-full-width]');"
    'function f(){var w=document.documentElement.clientWidth;r.forEach(function(e){var s=e.style;'
    "s.left=s.width=s.paddingLeft=s.paddingRight='';var b=e.getBoundingClientRect();"
    "s.position='relative';s.boxSizing='border-box';s.left=-b.left+'px';s.width=w+'px';"
    "if(!e.hasAttribute('data-vc-stretch-content')){s.paddingLeft=b.left+'px';s.paddingRight=w-b.right+'px'}})}"
    "if(r.length){f();addEventListener('resize',f);addEventListener('load',f)}"
    # gallery arrows: a slide back or on, round at the ends; a click during
    # the scroll counts from where the last one is going (_x), until the
    # strip gets there or is swiped
    "document.addEventListener('click',function(e){"
    "var a=e.target.closest('.archive-strip .flex-prev,.archive-strip .flex-next');"
    "if(!a)return;e.preventDefault();var s=a.closest('.archive-strip').querySelector('.slides'),w=s.clientWidth,"
    "x=Math.round((s._x!=null?s._x:s.scrollLeft)/w)*w+(a.classList.contains('flex-next')?w:-w);"
    'if(x>s.scrollWidth-w+1)x=0;else if(x<-1)x=s.scrollWidth-w;s._x=x;s.scrollTo({left:x})});'
    "document.addEventListener('scroll',function(e){var s=e.target;"
    'if(s._x!=null&&Math.abs(s.scrollLeft-s._x)<2)s._x=null},true);'
    "['pointerdown','wheel'].forEach(function(n){document.addEventListener(n,function(e){"
    "var s=e.target.closest&&e.target.closest('.archive-strip .slides');if(s)s._x=null},{capture:true,passive:true})})"
    '})();</script>'
)
VC_ARROWS = (
    '<ul class="flex-direction-nav"><li><a class="flex-prev" href="#" role="button">Previous</a></li>'
    '<li><a class="flex-next" href="#" role="button">Next</a></li></ul>'
)


def visual_composer(run, page, t, done):
    if 'js_composer' not in t or VC_NEEDS_SCRIPT.search(t):
        return t

    def gallery(m):
        if len(re.findall(r'<li\b', m.group(3))) < 2:
            return m.group(0)
        done.add(
            'Visual Composer slider -> a strip that scrolls and swipes, with arrows'
        )
        return (
            f'<div class="archive-strip {m.group(1)}"{m.group(2)}><ul class="slides" tabindex="0">'
            f'{m.group(3)}</ul>{VC_ARROWS}'
        )

    t = VC_GALLERY.sub(gallery, t)
    new = VC_JS.sub('', t)
    if new != t:
        done.add(
            'Visual Composer scripts (full-width rows: a small script; parallax rows scroll normally)'
        )
        t = new
    new = VC_IE9.sub('', t)
    if new != t:
        done.add('Visual Composer styles for Internet Explorer 9')
        t = new
    if (
        ('data-vc-full-width' in t or 'archive-strip' in t)
        and 'id="archive-vc"' not in t
        and '</body>' in t
    ):
        t = t.replace('</body>', VC_SCRIPT + '\n</body>', 1)
    return t


def video_background(run, page, t, done):
    m = re.search(r"\$\(\s*'([.#])([\w-]+)'\s*\)\.vidbg\(\s*\{(.*?)\}", t, re.S)
    if not m or 'archive-vidbg' in t:
        return t
    kind, name, cfg = m.groups()
    opt = dict(re.findall(r"(\w+)\s*:\s*'([^']*)'", cfg))
    opt.update(re.findall(r'(\w+)\s*:\s*(true|false)\b', cfg))
    attr_rx = (
        (r'\bclass="(?=(?:[^"]*\s)?' + re.escape(name) + r'[\s"])[^"]*"')
        if kind == '.'
        else (r'\bid="' + re.escape(name) + '"')
    )
    host = re.search(r'<(\w+)\b[^>]*' + attr_rx + r'[^>]*>', t)
    if not host:
        return t
    sources = ''.join(
        f'<source src="{html.escape(root_relative(run, opt[k]))}" type="video/{k}">'
        for k in ('webm', 'mp4')
        if opt.get(k)
    )
    poster = (
        f' poster="{html.escape(root_relative(run, opt["poster"]))}"'
        if opt.get('poster')
        else ''
    )
    loop = ' loop' if opt.get('repeat') == 'true' else ''
    video = f'<video class="archive-vidbg" autoplay muted playsinline{loop}{poster} aria-hidden="true">{sources}</video>'
    tag = host.group(0)
    new_tag = (
        re.sub(r'\bclass="', 'class="archive-vidbg-host ', tag, count=1)
        if 'class="' in tag
        else tag[:-1] + ' class="archive-vidbg-host">'
    )
    done.add('jQuery video background -> native <video>')
    return t[: host.start()] + new_tag + video + t[host.end() :]


# ------------------------------------------------------------------ fonts
FONT_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'


def fetch(run, url):
    os.makedirs(run.args.cache, exist_ok=True)
    key = os.path.join(run.args.cache, hashlib.sha1(url.encode()).hexdigest())
    if not os.path.isfile(key):
        req = urllib.request.Request(url, headers={'User-Agent': FONT_UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            common.write_atomic(key, r.read())
    return key


def local_font_file(run, url):
    """Copy one fonts.gstatic.com file into archive-fonts/; return its path."""
    url = 'https:' + url if url.startswith('//') else re.sub(r'^http:', 'https:', url)
    if url not in run.font_files:
        name = re.sub(
            r'[^\w.-]', '_', '/'.join(urllib.parse.urlsplit(url).path.split('/')[-3:])
        )
        dest = os.path.join(run.root, 'archive-fonts', name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(fetch(run, url), dest)
        run.font_files[url] = dest
    return run.font_files[url]


GSTATIC = re.compile(
    r"""url\(\s*(['"]?)((?:https?:)?//fonts\.gstatic\.com/[^)'"]+)\1\s*\)"""
)


def local_font_css(run, url):
    """A Google Fonts stylesheet, saved in archive-fonts/ with its font files."""
    url = 'https:' + url if url.startswith('//') else re.sub(r'^http:', 'https:', url)
    name = 'fonts-' + hashlib.sha1(url.encode()).hexdigest()[:10] + '.css'
    dest = os.path.join(run.root, 'archive-fonts', name)
    if not os.path.isfile(dest):
        css = common.read_text(fetch(run, url), errors='strict')
        css = GSTATIC.sub(
            lambda m: f'url({os.path.basename(local_font_file(run, m.group(2)))})',
            css,
        )
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        common.write_text(
            dest,
            f'/* {url}\n   copied into the archive by wp-static-archive */\n' + css,
        )
    return dest


def fonts(run, f, t, done, is_css=False):
    def link(m):
        tag = m.group(0)
        href = attr(HREF, tag) or ''
        if not re.match(r'(https?:)?//fonts\.googleapis\.com/css', href):
            return tag
        try:
            dest = local_font_css(run, href)
        except Exception as e:  # offline: at least not blocked as mixed content
            print(f'warning: could not copy {href}: {e}', file=sys.stderr)
            return tag.replace('http://fonts.googleapis', 'https://fonts.googleapis')
        done.add('Google Fonts copied into the archive')
        return re.sub(
            r"""\bhref\s*=\s*(["'])[^"']*\1""",
            f'href="{ref_from(f, dest)}"',
            tag,
            count=1,
        )

    if not is_css:
        t = LINK.sub(link, t)

    def imp(m):
        try:
            dest = local_font_css(run, html.unescape(m.group(2)))
        except Exception as e:
            print(f'warning: could not copy {m.group(2)}: {e}', file=sys.stderr)
            return m.group(0)
        done.add('Google Fonts copied into the archive')
        return f'@import url({ref_from(f, dest)})'

    t = re.sub(
        r"""@import\s+(?:url\()?\s*(['"]?)((?:https?:)?//fonts\.googleapis\.com/css[^'")\s;]*)\1\s*\)?""",
        imp,
        t,
    )

    def direct(m):
        try:
            dest = local_font_file(run, html.unescape(m.group(2)))
        except Exception as e:
            print(f'warning: could not copy {m.group(2)}: {e}', file=sys.stderr)
            return m.group(0)
        done.add('Google Fonts copied into the archive')
        return f'url({ref_from(f, dest)})'

    return merge_font_weights(GSTATIC.sub(direct, t), done)


# Google serves variable fonts (Roboto, Open Sans, ...) as one file per alphabet
# and style, but its CSS repeats the rule for every weight asked for, all
# pointing at that file: the Fonts Plugin inlines 162 such rules (99 KB) into
# every page. Rules that differ only in a weight of an unbroken run of hundreds
# become one rule with that weight range, which renders those weights the same.
FONT_FACE = re.compile(r'(?:/\*[^*]*\*/\s*)?@font-face\s*\{([^{}]*)\}[ \t]*\n?')
FONT_WEIGHT = re.compile(r'font-weight:\s*(\d00)\s*;')


def merge_font_weights(t, done):
    if t.count('@font-face') < 2:
        return t
    groups = {}
    for m in FONT_FACE.finditer(t):
        w = FONT_WEIGHT.findall(m.group(1))
        if len(w) == 1:
            groups.setdefault(FONT_WEIGHT.sub('', m.group(1)), []).append(
                (m, int(w[0]))
            )
    drop, first = set(), {}
    for rules in groups.values():
        weights = sorted(w for _, w in rules)
        if len(rules) < 2 or weights != list(range(weights[0], weights[-1] + 100, 100)):
            continue
        m = rules[0][0]
        first[m.start()] = FONT_WEIGHT.sub(
            f'font-weight: {weights[0]} {weights[-1]};', m.group(0), count=1
        )
        drop.update(r.start() for r, _ in rules[1:])
    if not first:
        return t
    done.add(
        'font rules for each weight of a variable font -> one rule with a weight range'
    )
    return FONT_FACE.sub(
        lambda m: first.get(m.start(), '' if m.start() in drop else m.group(0)), t
    )


# ------------------------------------------------------------------ theme fixes
def load_theme_css(folder):
    """themes/<slug>.css -> {'themes/<slug>/': css without comments}."""
    out = {}
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if name.endswith('.css'):
                css = re.sub(
                    r'/\*.*?\*/',
                    '',
                    common.read_text(
                        os.path.join(folder, name), errors='surrogateescape'
                    ),
                    flags=re.S,
                )
                out[f'themes/{name[:-4]}/'] = re.sub(r'\s*\n\s*', '', css).strip()
    return out


ARCHIVE_CSS = {
    'archive-vidbg': (
        '.archive-vidbg-host{position:relative}'
        '.archive-vidbg{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;pointer-events:none}'
        '.archive-vidbg-host>:not(.archive-vidbg){position:relative}'
        '@media (prefers-reduced-motion:reduce){.archive-vidbg{display:none}}'
    ),
    'archive-map': '.archive-map{margin:20px 0}.archive-map iframe{display:block;width:100%;border:0}',
    'archive-embed': (
        '.archive-embed{border-left:3px solid #ccc;margin:1em 0;padding:.2em 1em}'
    ),
    'archive-strip': (
        '.archive-strip>.slides{display:flex!important;overflow-x:auto;scroll-snap-type:x mandatory;'
        'scroll-behavior:smooth;scrollbar-width:none;width:auto!important;transform:none!important}'
        '.archive-strip>.slides::-webkit-scrollbar{display:none}'
        '.archive-strip>.slides>li{display:block!important;flex:0 0 100%;min-width:0;scroll-snap-align:start;'
        'float:none!important;width:auto!important;margin:0!important}'
        '@media (prefers-reduced-motion:reduce){.archive-strip>.slides{scroll-behavior:auto}}'
    ),
}


def styles(run, page, t, done):
    css = ''.join(v for k, v in run.theme_css.items() if k in t)
    css += ''.join(
        v for k, v in ARCHIVE_CSS.items() if f'class="{k}' in t or f'class="{k} ' in t
    )
    sizes = sorted(int(n) for n in set(re.findall(r'archive-fade-(\d+)', t)))
    if sizes:
        css += FADE_BASE + ''.join(fade_css(n) for n in sizes)
    t = re.sub(r'<style id="archive-modernize">.*?</style>\n?', '', t, flags=re.S)
    if any(k in t for k in run.theme_css):
        done.add('theme style fixes')
    if css and '</head>' in t:
        t = t.replace(
            '</head>', f'<style id="archive-modernize">{css}</style>\n</head>', 1
        )
    return t


# ------------------------------------------------------------------ jQuery, lightbox
JQUERY_CORE = re.compile(r'wp-includes/js/jquery/jquery(-migrate)?(\.min)?\.js', re.I)
USES_JQ_INLINE = re.compile(r'\bjQuery\b|(?<![\w$])\$\s*[(.]')


def file_uses_jquery(run, path):
    if path not in run.uses_jq:
        run.uses_jq[path] = bool(
            re.search(r'\bjQuery\b', common.read_text(path, errors='surrogateescape'))
        )
    return run.uses_jq[path]


def drop_unused_jquery(run, page, t, done):
    if not JQUERY_CORE.search(t):
        return t
    for m in SCRIPT.finditer(t):
        attrs, body = m.group(1), m.group(2)
        src = attr(SRC, attrs)
        if src:
            # the photo viewer needs no jQuery (its comments name the plugins it replaced)
            if (
                JQUERY_CORE.search(src)
                or posixpath.basename(src.split('?')[0]) == 'archive-lightbox.js'
            ):
                continue
            path = local_path(run, page, src)
            if (path and file_uses_jquery(run, path)) or (
                not path and 'jquery' in src.lower()
            ):
                return t
        elif not NOT_JS.search(attrs) and USES_JQ_INLINE.search(body):
            return t
    done.add('jQuery (nothing on the page uses it any more)')
    return SCRIPT.sub(
        lambda m: '' if JQUERY_CORE.search(attr(SRC, m.group(1)) or '') else m.group(0),
        t,
    )


PHOTO_LINK = re.compile(
    r"""<a\b[^>]*\bhref=["'][^"'#?]+\.(?:jpe?g|png|gif|webp)["'][^>]*>\s*<img\b|rel=["']lightbox|ngg-simplelightbox""",
    re.I,
)


def lightbox(run, page, t, done):
    if not PHOTO_LINK.search(t) or 'archive-lightbox.js' in t or '</head>' not in t:
        return t
    dest = os.path.join(run.root, 'archive-lightbox.js')
    if not os.path.isfile(dest) or common.read_text(
        dest, errors='surrogateescape'
    ) != common.read_text(VIEWER, errors='surrogateescape'):
        common.write_text(dest, common.read_text(VIEWER, errors='surrogateescape'))
    done.add('photo viewer: archive-lightbox.js')
    return t.replace(
        '</head>', f'<script src="{ref_from(page, dest)}" defer></script>\n</head>', 1
    )


# ------------------------------------------------------------------ render noise
# What changes on every page view of the live site without anyone changing the
# content, so a rebuild of an unchanged site gives the same files: NextGEN's
# random slideshow ids (ngg-slideshow-<hash>-9085678650) become -1, -2, ... in
# the order they appear on the page, and caching plugins' timestamps go.
NGG_ID = re.compile(r'\b(ngg-slideshow-[0-9a-f]{32})-(\d{6,})\b')
# The link fixer leaves a hidden span of every link's last check behind; the
# dates in it change whenever the plugin's own cron runs.
IAWMLF_DATA = re.compile(
    r'<span\b[^>]*\bclass=["\'][^"\']*\b__iawmlf-post-loop-links\b[^"\']*["\'][^>]*>.*?</span>[ \t]*\n?',
    re.S,
)
STAMPS = [
    (
        re.compile(
            r'/\*\s*Cached: [A-Z][a-z]+ \d{1,2}, \d{4} at \d{1,2}:\d{2}\s*[ap]m\s*\*/[ \t]*\n?'
        ),
        'a cache timestamp',
    ),
    (
        re.compile(r'<!-- #tablepress-[\w-]+ from cache -->\n?'),
        'a TablePress cache note',
    ),
]


def render_noise(run, page, t, done):
    seen = {}

    def renumber(m):
        key = m.group(0)
        if key not in seen:
            seen[key] = f'{m.group(1)}-{len(seen) + 1}'
        return seen[key]

    t2 = NGG_ID.sub(renumber, t)
    if t2 != t:
        done.add('NextGEN slideshow ids numbered instead of random')
    t2, n = IAWMLF_DATA.subn('', t2)
    if n:
        done.add("the Internet Archive link fixer's per-page link data removed")
    for rx, what in STAMPS:
        t2, n = rx.subn('', t2)
        if n:
            done.add(f'{what} removed')
    return t2


# ------------------------------------------------------------------ run
# The rules, in the order they run. A fix list's skip: names them, so keep the
# names stable. Each takes (run, file, text, done) and returns the new text.
RULES = [
    ('slideshows', slideshows),
    ('theme-widgets', theme_widgets),
    ('eventum', eventum),
    ('visual-composer', visual_composer),
    ('video-background', video_background),
    ('widgets', widgets),
    ('https-embeds', https_embeds),
    ('scripts', strip_scripts),
    ('fonts', fonts),
    ('jquery', drop_unused_jquery),
    ('lightbox', lightbox),
    ('styles', styles),
    ('render-noise', render_noise),
]
CSS_RULES = [('fonts', lambda run, f, t, done: fonts(run, f, t, done, is_css=True))]
NAMES = [n for n, _ in RULES]


def skip_rules(path):
    """The fix list's skip: rules ("skip: jquery", optionally "files: gallery/**").
    lib/fixup.py has checked the file's format already; only the names are new here."""
    out, cur = [], {}
    if not path or not os.path.isfile(path):
        return out
    with open(path, encoding='utf-8') as fh:
        for n, line in enumerate(fh, 1):
            line = line.rstrip('\n')
            if line.startswith('#'):
                continue
            if not line.strip():
                cur = {}
                continue
            m = re.match(r'^(\w+):\s?(.*)$', line)
            if not m:
                continue
            cur.setdefault('line', n)
            cur[m.group(1)] = m.group(2).strip()
            if m.group(1) == 'skip':
                out.append(cur)
    for r in out:
        if r['skip'] not in NAMES:
            raise common.UsageError(
                f'{path}:{r["line"]}: skip: {r["skip"]} is not a modernize rule '
                f'(the rules: {", ".join(NAMES)})'
            )
        r['total'] = 0
    return out


def skipped(run, name, f):
    """Is rule `name` turned off for file f? Counts f for the skip: rule that does it."""
    rp = rel(run, f)
    for r in run.skips:
        pat = r.get('files', '**/*')
        if r['skip'] == name and (
            fnmatch.fnmatch(rp, pat) or fnmatch.fnmatch(rp, pat.replace('**/', ''))
        ):
            r['total'] += 1
            return True
    return False


def run_rules(run, f, rules):
    t = old = common.read_text(f, errors='surrogateescape')
    done = set()
    for name, rule in rules:
        if not skipped(run, name, f):
            t = rule(run, f, t, done)
    if t == old:
        return 0
    common.write_text(f, t)
    run.log.extend(f'{rel(run, f)}: {d}' for d in sorted(done))
    return 1


class Run:
    """One modernize run: its arguments, site and the caches it fills."""

    def __init__(self, site, args):
        self.args = args
        self.root = site.root
        self.sub = site.sub
        self.host = site.host
        self.theme_css = load_theme_css(args.themes)
        self.log = []
        self.font_files = {}
        self.uses_jq = {}
        self.skips = skip_rules(args.fixes)


def run(site, args):
    state = Run(site, args)
    changed = 0
    for f in sorted(common.walk_pages(state.root)):
        changed += run_rules(state, f, RULES)
    # Stylesheets that load Google Fonts themselves
    for d, dirs, files in os.walk(state.root):
        dirs[:] = [x for x in dirs if x not in ('.archive', 'archive-fonts')]
        for name in files:
            if name.endswith('.css'):
                changed += run_rules(state, os.path.join(d, name), CSS_RULES)

    os.makedirs(state.args.reports, exist_ok=True)
    with open(
        os.path.join(state.args.reports, 'modernize.txt'), 'w', encoding='utf-8'
    ) as fh:
        fh.write(''.join(line + '\n' for line in state.log))
    # For lib/fixup.py, which lists every fix-list rule with how often it applied.
    with open(
        os.path.join(state.args.reports, 'modernize-skips.tsv'),
        'w',
        encoding='utf-8',
    ) as fh:
        fh.write(''.join(f'{r["line"]}\t{r["total"]}\n' for r in state.skips))
    print(f'MODERNIZED={changed}')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument(
        '--site', required=True, help='archive root for this path, e.g. WORK/2014'
    )
    ap.add_argument(
        '--sub', required=True, help='URL path without trailing slash, e.g. /2014'
    )
    ap.add_argument('--url', required=True, help='site URL, e.g. https://host/2014/')
    ap.add_argument('--reports', required=True)
    ap.add_argument(
        '--cache',
        help='folder for copied web fonts, kept between builds',
        default=os.path.join(
            os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'),
            'wp-static-archive',
            'fonts',
        ),
    )
    ap.add_argument(
        '--themes',
        help='folder of theme fixes, <theme-slug>.css',
        default=os.path.join(
            os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'themes'
        ),
    )
    ap.add_argument(
        '--fixes', help="the site's fix list; its skip: rules turn rules off"
    )
    args = ap.parse_args(argv)
    site = common.Site(os.path.abspath(args.site), args.url, args.sub.rstrip('/'))
    try:
        run(site, args)
    except common.UsageError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
