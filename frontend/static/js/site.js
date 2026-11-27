/* FilmHub client behaviour: JS-generated links, popups, lazy loading, AJAX lists, event beacons. */
(function () {
  'use strict';
  var C = {};
  try { var cfgEl = document.getElementById('fh-cfg'); if (cfgEl) C = JSON.parse(cfgEl.textContent) || {}; } catch (e) { C = {}; }

  function ev(type, detail) {
    try {
      var d = { type: type, movie: C.m || null };
      for (var k in (detail || {})) d[k] = detail[k];
      var body = JSON.stringify(d);
      if (navigator.sendBeacon) navigator.sendBeacon('/api/event', new Blob([body], { type: 'text/plain' }));
      else fetch('/api/event', { method: 'POST', body: body, keepalive: true });
    } catch (e) { /* ignore */ }
  }
  window.fhEvent = ev;

  function dec(x) { return atob(x).split('').reverse().join(''); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function $all(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }

  /* mobile navigation */
  var toggle = document.querySelector('.nav-toggle'), nav = document.querySelector('.mainnav');
  if (toggle && nav) toggle.addEventListener('click', function () {
    var open = nav.classList.toggle('open'); toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  });

  /* download links whose href is only created by JavaScript */
  $all('a.js-link[data-x]').forEach(function (a) {
    a.href = dec(a.getAttribute('data-x'));
    a.removeAttribute('data-x');
    ev('link_generated', { mirror: a.getAttribute('data-mirror') });
  });
  /* buttons that open the mirror with window.open() */
  $all('[data-open]').forEach(function (b) {
    b.addEventListener('click', function () {
      var u = dec(b.getAttribute('data-open'));
      ev('mirror_click', { mirror: b.getAttribute('data-mirror'), style: 'window_open' });
      var w = window.open(u, '_blank');
      if (!w) window.location.href = u;
    });
  });
  $all('a.btn-dl, .dl-form button').forEach(function (a) {
    a.addEventListener('click', function () { ev('mirror_click', { mirror: a.getAttribute('data-mirror') }); });
  });
  $all('[data-fake]').forEach(function (a) {
    a.addEventListener('click', function () { ev('fake_download_click', { href: a.href }); });
  });

  /* lazy-loaded posters */
  function loadImg(img) { img.src = img.getAttribute('data-src'); img.removeAttribute('data-src'); img.classList.remove('lazy'); }
  function lazyScan(root) {
    var imgs = Array.prototype.slice.call((root || document).querySelectorAll('img.lazy[data-src]'));
    if (!('IntersectionObserver' in window)) { imgs.forEach(loadImg); return; }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) { if (e.isIntersecting) { loadImg(e.target); io.unobserve(e.target); } });
    }, { rootMargin: '200px' });
    imgs.forEach(function (i) { io.observe(i); });
  }
  lazyScan();

  /* dynamically generated iframes (ads, embedded players) */
  $all('[data-frame-src]').forEach(function (d) {
    setTimeout(function () {
      var f = document.createElement('iframe');
      f.src = d.getAttribute('data-frame-src');
      f.width = d.getAttribute('data-w') || 300; f.height = d.getAttribute('data-h') || 250;
      f.setAttribute('scrolling', 'no'); f.title = 'Advertisement';
      d.appendChild(f);
    }, 800);
  });
  var holder = document.getElementById('embed-holder');
  if (holder) {
    var f = document.createElement('iframe');
    f.src = holder.getAttribute('data-embed');
    f.setAttribute('allow', 'autoplay; fullscreen'); f.allowFullscreen = true; f.title = 'Video player';
    holder.appendChild(f);
  }

  /* card rendering for AJAX content */
  function card(m) {
    return '<article class="card"><a class="card-link" href="' + esc(m.url) + '" title="' + esc(m.title) + '">' +
      '<div class="poster"><img class="lazy" src="/static/images/blank.svg" data-src="' + esc(m.poster) + '" alt="' + esc(m.title) + ' poster" width="320" height="480">' +
      '<span class="badge">' + esc(m.quality) + '</span></div><h3 class="card-title">' + esc(m.title) + '</h3>' +
      '<p class="card-meta">' + esc(m.year || 'Unknown') + ' &middot; ' + esc(m.runtime) + '</p></a></article>';
  }
  function getJSON(url) { return fetch(url, { credentials: 'same-origin' }).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); }); }
  function fill(el, items, append) {
    var html = items.map(card).join('');
    if (append) el.insertAdjacentHTML('beforeend', html); else el.innerHTML = html;
    lazyScan(el);
  }

  /* delayed content rendering */
  $all('[data-delayed-src]').forEach(function (el) {
    setTimeout(function () {
      getJSON(el.getAttribute('data-delayed-src')).then(function (d) { fill(el, d.items); ev('delayed_render', { section: el.id }); })
        .catch(function () { el.innerHTML = '<p class="loading">Could not load.</p>'; });
    }, parseInt(el.getAttribute('data-delay') || '1000', 10));
  });
  $all('[data-ajax-src]').forEach(function (el) {
    getJSON(el.getAttribute('data-ajax-src')).then(function (d) { fill(el, d.items); });
  });

  /* infinite scrolling */
  var inf = document.getElementById('infinite'), sentinel = document.getElementById('infinite-sentinel');
  if (inf && sentinel) {
    var page = 0, pages = 1, busy = false;
    var more = function () {
      if (busy || page >= pages) return;
      busy = true;
      getJSON(inf.getAttribute('data-src') + '&page=' + (page + 1)).then(function (d) {
        page = d.page; pages = d.pages; fill(inf, d.items, true); busy = false;
        ev('infinite_scroll', { page: page });
        if (page >= pages) sentinel.textContent = 'You reached the end.';
        else if (sentinel.getBoundingClientRect().top < window.innerHeight + 200) more();
      }).catch(function () { busy = false; });
    };
    if ('IntersectionObserver' in window) new IntersectionObserver(function (e) { if (e[0].isIntersecting) more(); }, { rootMargin: '300px' }).observe(sentinel);
    more();
  }

  /* AJAX pagination */
  var list = document.getElementById('ajax-list'), pager = document.getElementById('ajax-pager');
  if (list && pager) {
    var show = function (n, push) {
      getJSON(list.getAttribute('data-src') + '&page=' + n).then(function (d) {
        fill(list, d.items);
        var h = '';
        for (var i = 1; i <= d.pages; i++) h += i === d.page ? '<span class="current">' + i + '</span>' : '<a href="?page=' + i + '" data-page="' + i + '">' + i + '</a>';
        pager.innerHTML = h;
        if (push) history.pushState({ page: n }, '', '?page=' + n);
        ev('ajax_page', { page: n });
      });
    };
    pager.addEventListener('click', function (e) {
      var a = e.target.closest('a[data-page]');
      if (!a) return;
      e.preventDefault(); show(parseInt(a.getAttribute('data-page'), 10), true); window.scrollTo(0, 0);
    });
    window.addEventListener('popstate', function (e) { show((e.state && e.state.page) || 1, false); });
    show(parseInt(new URLSearchParams(location.search).get('page') || '1', 10), false);
  }

  /* popups and pop-unders */
  if (C.pu && C.pu.u && C.pu.u.length) {
    var p = C.pu;
    if (p.t === 'overlay_target_blank') {
      var o = document.getElementById('fh-overlay');
      if (o) o.addEventListener('click', function () {
        ev('overlay_click'); ev('popup_attempt', { kind: 'target_blank', url: o.href });
        setTimeout(function () { o.parentNode && o.parentNode.removeChild(o); }, 50);
      });
    } else {
      var fired = false;
      var handler = function () {
        if (fired) return;
        fired = true;
        document.removeEventListener('click', handler, true);
        p.u.forEach(function (u, i) {
          ev('popup_attempt', { kind: p.t, n: i + 1, url: u });
          var w = window.open(u, '_blank');
          if (!w) { ev('popup_blocked', { kind: p.t, n: i + 1 }); return; }
          ev('popup_opened', { kind: p.t, n: i + 1 });
          if (p.t === 'popunder') { try { w.blur(); } catch (e) { /* noop */ } window.focus(); }
        });
      };
      document.addEventListener('click', handler, true);
    }
  }
})();
