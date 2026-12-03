// Static archive: plays video links in a pop-up, as the old Flash player did.
// Without JavaScript the link simply opens the video.
(function () {
  var css = document.createElement('style');
  css.textContent = 'dialog.archive-video-dialog{padding:0;border:0;background:#000;max-width:92vw;max-height:92vh}'
    + 'dialog.archive-video-dialog::backdrop{background:rgba(0,0,0,.8)}'
    + 'dialog.archive-video-dialog video{display:block;max-width:92vw;max-height:92vh}';
  document.head.appendChild(css);
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a.archive-video');
    if (!a || e.button || e.ctrlKey || e.metaKey || e.shiftKey) return;
    var d = document.createElement('dialog');
    if (!d.showModal) return;
    e.preventDefault();
    d.className = 'archive-video-dialog';
    d.setAttribute('aria-label', a.title || 'Video');
    var v = document.createElement('video');
    v.src = a.href; v.controls = true; v.autoplay = true; v.playsInline = true;
    d.appendChild(v);
    d.addEventListener('click', function (ev) { if (ev.target === d) d.close(); });
    d.addEventListener('close', function () { v.pause(); v.removeAttribute('src'); v.load(); d.remove(); });
    document.body.appendChild(d);
    d.showModal();
  });
})();
