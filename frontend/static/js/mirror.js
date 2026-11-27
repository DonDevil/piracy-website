/* Mirror download pages: countdown timer and button-triggered link generation. */
(function () {
  'use strict';
  var ev = window.fhEvent || function () {};
  var box = document.getElementById('countdown-box');
  if (box) {
    var secs = parseInt(box.getAttribute('data-seconds') || '10', 10);
    var out = document.getElementById('countdown'), btn = document.getElementById('download-now');
    var done = function () {
      btn.href = btn.getAttribute('data-href');
      btn.classList.remove('disabled');
      btn.setAttribute('aria-disabled', 'false');
      box.querySelector('.wait-text').textContent = 'Your download is ready.';
      ev('countdown_complete', { seconds: parseInt(box.getAttribute('data-seconds'), 10) });
    };
    if (secs <= 0) done();
    else {
      var t = setInterval(function () {
        secs -= 1; out.textContent = secs;
        if (secs <= 0) { clearInterval(t); done(); }
      }, 1000);
    }
    btn.addEventListener('click', function () { ev('download_click', { kind: 'countdown' }); });
  }

  var create = document.getElementById('create-link');
  if (create) {
    create.addEventListener('click', function () {
      var status = document.getElementById('create-status');
      create.disabled = true; status.textContent = 'Generating your link...';
      ev('download_click', { kind: 'button' });
      fetch(create.getAttribute('data-endpoint'), {
        method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ movie: create.getAttribute('data-movie') })
      }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (x) {
          if (x.ok && x.d.url) { window.location.href = x.d.url; }
          else { status.textContent = (x.d && x.d.error) || 'Could not create link.'; create.disabled = false; }
        }).catch(function () { status.textContent = 'Network error, try again.'; create.disabled = false; });
    });
  }
  var link = document.getElementById('download-link');
  if (link) link.addEventListener('click', function () { ev('download_click', { kind: 'link' }); });
})();
