<?php
/*
 * Run by lib/fixup.py as `wp eval-file lib/wp-helper.php legacy-shortcodes`.
 *
 * Shortcodes whose plugin is gone render as nothing on the live site, so the
 * mirrored page has no trace of them. For each published post that uses one,
 * print one JSON line: the post's URL, its content as the live site renders it
 * ("without"), and the same content with a static stand-in for the shortcode
 * ("with"). lib/fixup.py swaps one for the other in the saved page.
 *
 * Known legacy shortcodes:
 *   [video filename=URL title=T vid_image=IMG /]   (an old plugin's Flash video
 *   pop-up; core's [video] ignores these attributes and outputs nothing)
 *
 * Paged NextGEN galleries are handled the same way, one JSON line per gallery:
 * their page links (?nggpage=2, /nggallery/page/2) need WordPress, and on some sites
 * they redirected away even on the live site, so all but the first 20 images
 * were unreachable. The static copy shows the whole gallery on one page. Only
 * this render's settings change; nothing is written to the install.
 */

$mode = $args[0] ?? '';
if (!in_array($mode, ['legacy-shortcodes', 'verify-dump', 'public-urls', 'random-order'], true)) {
    WP_CLI::error('usage: wp eval-file wp-helper.php legacy-shortcodes|verify-dump|public-urls|random-order');
}

/*
 * public-urls (used by wp-static-archive): the address of every published post
 * of every public post type, not just posts and pages: an event plugin's
 * schedule days (its own post type) were never linked, so the mirror missed them.
 */
function archive_public_posts() {
    return get_posts(['post_type' => array_values(array_diff(get_post_types(['public' => true]), ['attachment'])),
                      'post_status' => 'publish', 'numberposts' => -1, 'orderby' => 'ID', 'order' => 'ASC']);
}
if ($mode === 'public-urls') {
    foreach (archive_public_posts() as $post) {
        echo get_permalink($post), "\n";
    }
    return;
}

/*
 * random-order (used by wp-static-archive): shortcodes that show things in a
 * new random order on every page view ([gallery orderby="rand"], a page
 * builder's slider with orderby="rand", NextGEN's order_by="rand"), in
 * published content and in widgets. Each build of the archive then catches a
 * different order. One JSON line each: where it is, and the address to edit
 * it. Reads only.
 */
if ($mode === 'random-order') {
    $rx = '/\[[a-z_][\w-]*\b[^\]]*?\b(?:orderby|order_by|order|sort)\s*=\s*["\']?(?:rand|random)\b[^\]]*\]/i';
    foreach (archive_public_posts() as $post) {
        if (preg_match_all($rx, $post->post_content, $m)) {
            foreach (array_unique($m[0]) as $sc) {
                echo wp_json_encode(['where' => $post->post_type . ' ' . $post->ID, 'url' => get_permalink($post),
                                     'edit' => admin_url('post.php?post=' . $post->ID . '&action=edit'),
                                     'shortcode' => $sc]), "\n";
            }
        }
    }
    global $wpdb;
    foreach ($wpdb->get_col("SELECT option_name FROM $wpdb->options WHERE option_name LIKE 'widget\\_%'") as $name) {
        if (preg_match_all($rx, (string) wp_json_encode(get_option($name)), $m)) {
            foreach (array_unique($m[0]) as $sc) {
                echo wp_json_encode(['where' => 'widget ' . substr($name, 7), 'url' => home_url('/'),
                                     'edit' => admin_url('widgets.php'), 'shortcode' => stripslashes($sc)]), "\n";
            }
        }
    }
    return;
}

/*
 * verify-dump (used by wp-static-archive-verify): one JSON line per published post or
 * page (its URL, title, content as the live site rendered it, approved comments)
 * and per category/tag with posts. Password-protected content is rendered
 * unlocked, as the archive keeps it behind its login. Reads only.
 */
if ($mode === 'verify-dump') {
    add_filter('post_password_required', '__return_false');
    echo wp_json_encode(['kind' => 'site', 'home' => home_url('/')]), "\n";
    add_filter('protected_title_format', function () { return '%s'; });
    foreach (archive_public_posts() as $post) {
        $GLOBALS['post'] = $post;
        setup_postdata($post);
        // What the theme was given to show: comments_array is where plugins such
        // as disable-comments hide them.
        $comments = [];
        $shown = apply_filters('comments_array', get_comments(['post_id' => $post->ID, 'status' => 'approve',
                                                               'order' => 'ASC']), $post->ID);
        foreach ($shown as $c) {
            $comments[] = ['type' => $c->comment_type ?: 'comment',
                           'text' => apply_filters('comment_text', $c->comment_content, $c, [])];
        }
        echo wp_json_encode([
            'kind'     => 'post',
            'id'       => $post->ID,
            'type'     => $post->post_type,
            'protected' => $post->post_password !== '',
            'url'      => get_permalink($post),
            'title'    => get_the_title($post),
            'content'  => apply_filters('the_content', $post->post_content),
            'comments' => $comments,
        ]), "\n";
        wp_reset_postdata();
    }
    foreach (get_terms(['taxonomy' => ['category', 'post_tag'], 'hide_empty' => true]) as $t) {
        echo wp_json_encode(['kind' => 'term', 'taxonomy' => $t->taxonomy, 'name' => $t->name,
                             'url' => get_term_link($t), 'count' => $t->count]), "\n";
    }
    return;
}

function archive_legacy_video($atts, $content = '', $tag = 'video') {
    if (!is_array($atts) || empty($atts['filename'])) {
        return wp_video_shortcode($atts, $content);   // a normal [video], untouched
    }
    $file  = $atts['filename'];
    $title = rawurldecode($atts['title'] ?? '');
    $img   = $atts['vid_image'] ?? '';
    $label = $title !== '' ? 'Play video: ' . $title : 'Play video';
    $inner = $img !== ''
        ? '<img src="' . esc_attr($img) . '" alt="' . esc_attr($label) . '" />'
        : esc_html($label);
    return '<a class="archive-video" href="' . esc_attr($file) . '" title="' . esc_attr($title) . '">'
         . $inner . '</a>';
}

$posts = get_posts([
    'post_type'   => 'any',
    'post_status' => 'publish',
    'numberposts' => -1,
]);
// The same NextGEN gallery with paging off: [gallery=5] and [nggallery id=5 ...]
// become [nggallery id=5 ... images=0]; [ngg ...] gets images_per_page="0".
function archive_unpaged_gallery($sc) {
    if (preg_match('/^\[gallery=(\d+)\]$/i', $sc, $m)) {
        return '[nggallery id=' . $m[1] . ' images=0]';
    }
    if (preg_match('/^\[nggallery\s/i', $sc)) {
        return preg_replace('/\]$/', ' images=0]', preg_replace('/\s+images=\S+/i', '', $sc));
    }
    return preg_replace('/\]$/', ' images_per_page="0"]', preg_replace('/\s+images_per_page=("[^"]*"|\S+)/i', '', $sc));
}

function archive_emit($post, $without, $with, $what) {
    if (trim($with) === '' || trim($with) === trim($without)) {
        return;
    }
    echo wp_json_encode([
        'id'      => $post->ID,
        'url'     => get_permalink($post),
        'without' => $without,
        'with'    => $with,
        'what'    => $what,
    ]), "\n";
}

foreach ($posts as $post) {
    $content = $post->post_content;
    $video = preg_match('/\[video\s[^\]]*\bfilename=/i', $content);
    preg_match_all('/\[(?:gallery=\d+|nggallery\s[^\]]*|ngg\s[^\]]*|ngg_images\s[^\]]*)\]/i', $content, $galleries);
    if (!$video && !$galleries[0]) {
        continue;
    }
    $GLOBALS['post'] = $post;
    setup_postdata($post);
    if ($video) {
        $without = apply_filters('the_content', $content);
        add_shortcode('video', 'archive_legacy_video');
        $with = apply_filters('the_content', $content);
        add_shortcode('video', 'wp_video_shortcode');
        archive_emit($post, $without, $with, 'video buttons of a lost plugin');
    }
    foreach (array_unique($galleries[0]) as $sc) {
        $without = trim(apply_filters('the_content', $sc));
        if (strpos($without, 'ngg-navigation') === false) {
            continue;   // fits on one page already
        }
        $with = trim(apply_filters('the_content', archive_unpaged_gallery($sc)));
        if (strpos($with, 'ngg-navigation') !== false) {
            continue;
        }
        archive_emit($post, $without, $with, 'all images of paged gallery ' . $sc);
    }
    wp_reset_postdata();
}
