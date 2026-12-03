// Static archive: shows linked photos in a viewer, in place of the sites' old
// jQuery lightbox plugins (WP jQuery Lightbox, NextGEN's SimpleLightbox).
// No libraries; uses the browser's own <dialog>. Without JavaScript, or with
// Ctrl/Cmd/middle click, the links simply open the image.
// Groups: rel="lightbox[42]" (WordPress), NextGEN's rel="<gallery id>", or the
// gallery block around the link. Keys: left/right arrows, Home/End, Esc.
(function () {
  'use strict';
  var IMAGE = /\.(jpe?g|png|gif|webp|avif|bmp|svg)([?#].*)?$/i;
  var FILENAME = /^[\w\-. ()]+\.(jpe?g|png|gif|webp|avif|bmp|svg)$/i;
  var CONTAINER = '.gallery, .wp-block-gallery, .blocks-gallery-grid, .ngg-galleryoverview, .tiled-gallery';

  function isPhotoLink(a) {
    if (!IMAGE.test(a.getAttribute('href') || '')) return false;
    return /lightbox/i.test(a.rel) || a.classList.contains('ngg-simplelightbox') || !!a.querySelector('img');
  }
  function groupOf(a) {
    var m = /lightbox\[([^\]]+)\]/i.exec(a.rel);
    if (m) return 'rel:' + m[1];
    if (a.classList.contains('ngg-simplelightbox') && a.rel) return 'ngg:' + a.rel;
    if (/lightbox/i.test(a.rel)) return null;              // rel="lightbox": a single photo
    return a.closest(CONTAINER) || null;
  }
  function text(s) { return (s || '').replace(/\s+/g, ' ').trim(); }
  function captionOf(a) {
    var img = a.querySelector('img');
    var fig = a.closest('figure');
    var cap = fig && fig.querySelector('figcaption');
    // NextGEN fills title/alt with the file name (without .jpg) when a photo has no caption
    var stem = (a.getAttribute('data-image-name') || '').replace(/\.[^.]+$/, '');
    var useful = function (s) { return s && !FILENAME.test(s) && s !== stem; };
    var parts = [];
    [a.title, img && img.title, a.getAttribute('data-description'), cap && cap.textContent].forEach(function (s) {
      s = text(s);
      if (useful(s) && parts.indexOf(s) < 0) parts.push(s);
    });
    if (!parts.length && img && useful(text(img.alt))) parts.push(text(img.alt));
    return parts.join(' — ');
  }

  var css = document.createElement('style');
  css.textContent =
    'dialog.alb{position:fixed;inset:0;width:100%;height:100%;max-width:none;max-height:none;margin:0;padding:0;border:0;'
    + 'background:rgba(0,0,0,.92);color:#eee;font:15px/1.4 system-ui,sans-serif;overflow:hidden}'
    + 'dialog.alb::backdrop{background:transparent}'
    + '.alb-stage{position:absolute;inset:0 0 4.5em;display:flex;align-items:center;justify-content:center;touch-action:pinch-zoom}'
    + '.alb-stage img{max-width:calc(100% - 7em);max-height:calc(100% - 2em);object-fit:contain;transition:opacity .2s;user-select:none}'
    + '.alb-stage img.alb-loading{opacity:.3}'
    + '.alb-bar{position:absolute;left:0;right:0;bottom:0;min-height:4.5em;padding:.6em 4em;box-sizing:border-box;text-align:center}'
    + '.alb-bar a{color:#ccc}'
    + '.alb-count{color:#aaa;font-size:.9em}'
    + 'dialog.alb button{position:absolute;background:none;border:0;color:#fff;cursor:pointer;opacity:.75;font:inherit}'
    + 'dialog.alb button:hover,dialog.alb button:focus-visible{opacity:1}'
    + 'dialog.alb button:focus-visible{outline:2px solid #fff}'
    + '.alb-prev,.alb-next{top:50%;transform:translateY(-50%);font-size:3.5em!important;line-height:1;padding:.2em .3em}'
    + '.alb-prev{left:0}.alb-next{right:0}'
    + '.alb-close{top:0;right:0;font-size:2.2em!important;line-height:1;padding:.3em .5em}'
    + 'dialog.alb.alb-single .alb-prev,dialog.alb.alb-single .alb-next,dialog.alb.alb-single .alb-count{display:none}';
  document.head.appendChild(css);

  var dlg, img, cap, count, full, items = [], at = 0;
  function build() {
    dlg = document.createElement('dialog');
    dlg.className = 'alb';
    dlg.setAttribute('aria-label', 'Photo viewer');
    dlg.innerHTML = '<div class="alb-stage"><img alt=""></div>'
      + '<div class="alb-bar"><div class="alb-cap"></div><div class="alb-count"></div>'
      + '<a class="alb-full" target="_blank" rel="noopener">Open full size</a></div>'
      + '<button type="button" class="alb-prev" aria-label="Previous photo">&#8249;</button>'
      + '<button type="button" class="alb-next" aria-label="Next photo">&#8250;</button>'
      + '<button type="button" class="alb-close" aria-label="Close">&#215;</button>';
    img = dlg.querySelector('img'); cap = dlg.querySelector('.alb-cap');
    count = dlg.querySelector('.alb-count'); full = dlg.querySelector('.alb-full');
    dlg.querySelector('.alb-prev').onclick = function () { show(at - 1); };
    dlg.querySelector('.alb-next').onclick = function () { show(at + 1); };
    dlg.querySelector('.alb-close').onclick = function () { dlg.close(); };
    img.onload = function () { img.classList.remove('alb-loading'); };
    img.onerror = function () { img.classList.remove('alb-loading'); cap.textContent = 'This photo is no longer available.'; };
    dlg.addEventListener('click', function (e) {          // a click beside the photo closes
      if (e.target === dlg || e.target.classList.contains('alb-stage')) dlg.close();
    });
    dlg.addEventListener('keydown', function (e) {
      var k = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: items.length - 1 }[e.key];
      if (k !== undefined) { e.preventDefault(); show(k); }
    });
    var x0 = null;                                         // swipe left/right
    dlg.addEventListener('pointerdown', function (e) { x0 = e.isPrimary ? e.clientX : null; });
    dlg.addEventListener('pointerup', function (e) {
      if (x0 === null) return;
      var dx = e.clientX - x0; x0 = null;
      if (Math.abs(dx) > 50 && e.pointerType !== 'mouse') show(at + (dx < 0 ? 1 : -1));
    });
    dlg.addEventListener('close', function () { img.removeAttribute('src'); });
    document.body.appendChild(dlg);
  }
  function show(i) {
    var n = items.length;
    at = (i + n) % n;
    var a = items[at];
    img.classList.add('alb-loading');
    img.src = a.href;
    img.alt = captionOf(a) || 'Photo';
    cap.textContent = captionOf(a);
    count.textContent = 'Photo ' + (at + 1) + ' of ' + n;
    full.href = a.href;
    [at - 1, at + 1].forEach(function (j) { if (n > 1) new Image().src = items[(j + n) % n].href; });
  }

  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href]');
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (!isPhotoLink(a)) return;
    if (!dlg) { if (!document.createElement('dialog').showModal) return; build(); }
    e.preventDefault();
    var g = groupOf(a);
    items = g === null ? [a] : Array.prototype.filter.call(document.querySelectorAll('a[href]'), function (b) {
      return isPhotoLink(b) && groupOf(b) === g;
    });
    // the same photo twice in one group (a thumbnail and a text link) counts once
    var seen = {};
    seen[a.href] = true;
    items = items.filter(function (b) {
      if (b === a) return true;
      if (seen[b.href]) return false;
      return (seen[b.href] = true);
    });
    dlg.classList.toggle('alb-single', items.length < 2);
    if (!dlg.open) dlg.showModal();
    show(items.indexOf(a));
  });
})();
