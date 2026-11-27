/* Video players: HTML5, embedded and HLS (hls.js, served locally). */
(function () {
  'use strict';
  var v = document.getElementById('player');
  if (!v) return;
  var movie = v.getAttribute('data-movie');
  function ev(type, detail) {
    if (window.fhEvent) return window.fhEvent(type, detail);
    try {
      var d = { type: type, movie: movie }; for (var k in (detail || {})) d[k] = detail[k];
      navigator.sendBeacon('/api/event', new Blob([JSON.stringify(d)], { type: 'text/plain' }));
    } catch (e) { /* ignore */ }
  }
  var src = v.getAttribute('data-hls');
  if (src) {
    if (window.Hls && window.Hls.isSupported()) {
      var h = new window.Hls({ maxBufferLength: 20 });
      h.loadSource(src); h.attachMedia(v);
      h.on(window.Hls.Events.ERROR, function (e, d) { if (d.fatal) ev('video_error', { hls: true, detail: d.details }); });
    } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
      v.src = src;
    } else {
      ev('video_error', { hls: true, detail: 'hls not supported by browser' });
    }
  }
  v.addEventListener('play', function () { ev('video_play', { hls: !!src }); }, { once: true });
  v.addEventListener('error', function () { ev('video_error', { code: v.error && v.error.code }); }, true);
  var lastSeek = 0;
  v.addEventListener('seeked', function () {
    if (Date.now() - lastSeek > 2000) { lastSeek = Date.now(); ev('video_seek', { t: Math.round(v.currentTime) }); }
  });
})();
