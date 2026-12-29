// MeetingMind Build Notes page script. Each tab lives in tabs/*.html so a story close-out
// edits only the files it changes; they are fetched first, then folding, tabs, charts and links run.
// RELEASES mirrors .colaberry/plan.json releases[].story_ids (STORY-000 and 900 come before r0).
(function () {
  // Up to 3 tries per tab, 0.5 s then 1 s apart; after that the tab says so instead of staying blank.
  function fetchText(src, attempt) {
    return fetch(src, { cache: 'no-cache' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.text(); })
      .catch(function (err) {
        if (attempt >= 3) throw err;
        console.warn('Build Notes: retrying ' + src + ' (' + err.message + ')');
        return new Promise(function (ok) { setTimeout(ok, 500 * attempt); })
          .then(function () { return fetchText(src, attempt + 1); });
      });
  }
  function loadTab(panel) {
    var src = panel.dataset.src;
    return fetchText(src, 1)
      .then(function (html) { panel.innerHTML = html; })
      .catch(function (err) {
        console.error('Build Notes: could not load ' + src, err);
        panel.innerHTML = '<p class="tab-loading">This tab could not load (' + src + '). Reload the page to try again.</p>';
      });
  }
  var panels = Array.prototype.slice.call(document.querySelectorAll('.tabpanel[data-src]'));
  Promise.all(panels.map(loadTab)).then(start);

  function start() {
    var tabs = Array.prototype.slice.call(document.querySelectorAll('.tab-btn'));
    var panels = Array.prototype.slice.call(document.querySelectorAll('.tabpanel'));

    function activate(id) {
      tabs.forEach(function (btn) {
        var isActive = btn.dataset.tab === id;
        btn.classList.toggle('active', isActive);
        btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
      });
      panels.forEach(function (panel) {
        panel.hidden = panel.id !== 'panel-' + id;
      });
    }

    function idFromHash() {
      var id = window.location.hash.replace('#', '');
      var known = tabs.some(function (t) { return t.dataset.tab === id; });
      if (known) return id;
      var target = id && document.getElementById(id);
      var panel = target && target.closest('.tabpanel');
      return panel ? panel.id.replace('panel-', '') : 'business';
    }

    tabs.forEach(function (btn) {
      btn.addEventListener('click', function () {
        window.location.hash = btn.dataset.tab;
      });
    });

    document.addEventListener('click', function (e) {
      var btn = e.target.closest && e.target.closest('.jump');
      if (!btn) return;
      var el = document.getElementById(btn.dataset.target);
      if (!el) return;
      for (var d = el.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });

    // The header's story tiles and each tab's stories fold by release and by story; the long
    // top sections, the "Newest" banner and the footer's commit list fold too. Every release
    // and story has a link (#how-r1, #how-s006). Without JavaScript the page keeps its flat layout.
    var RELEASES = [
      { id: 'cc', name: 'Before the releases · Command Center and demo', stories: ['000', '900'] },
      { id: 'r0', name: 'R0 · Initial Setup and Detection', stories: ['001', '002', '003', '004', '005', '059'] },
      { id: 'r1', name: 'R1 · Real-Time Transcription', stories: ['006', '007', '008', 'L01', '009', 'L03', 'L04', 'L02', 'L05', 'L06', '010', 'L08'] },
      { id: 'r2', name: 'R2 · Audio Management and Enhancement', stories: ['011', '012', '013', '014', '015', '016', '017'] },
      { id: 'r3', name: 'R3 · Dashboard and Meeting History', stories: ['018', '019', '020', '021', '022', '060'] },
      { id: 'r4', name: 'R4 · AI-Powered Summaries', stories: ['023', '024', '025', '026', '027', '028', '029'] },
      { id: 'r5', name: 'R5 · Advanced Transcription Features', stories: ['030', '031', '032', '033', '034', '035', '036', '037'] },
      { id: 'r6', name: 'R6 · Meeting Intelligence and Organization', stories: ['038', '039', '040', '041', '042', '043', '044', '045'] },
      { id: 'r7', name: 'R7 · AI Assistant and Search', stories: ['046', '047', '048', '049', '050'] },
      { id: 'r8', name: 'R8 · Integration and Automation', stories: ['051', '052', '053', '054', '055', '056'] },
      { id: 'r9', name: 'R9 · Privacy and Security Enhancements', stories: ['057', '058'] },
      { id: 'sup', name: 'Supporting · not a story', stories: ['sup'] }
    ];
    var OTHER = { id: 'sup', name: 'Other', stories: [] };
    function releaseOf(key) {
      return RELEASES.filter(function (r) { return r.stories.indexOf(key) >= 0; })[0] || OTHER;
    }
    var newest = (document.querySelector('.jumpbar .jump.new') || {}).dataset;
    var newestKey = newest && newest.target ? newest.target.split('-s').pop() : '';
    function el(tag, cls, text) {
      var e = document.createElement(tag);
      if (cls) e.className = cls;
      if (text) e.textContent = text;
      return e;
    }
    function relGroup(rel, id, keys, extra) {
      var d = el('details', 'rel-group'); d.dataset.release = rel.id; d.id = id;
      var sm = el('summary');
      sm.appendChild(el('span', 'rel-name', rel.name));
      var built = keys.filter(function (k) { return k !== 'sup'; });
      if (rel.stories.length && rel.id !== 'sup') {
        var bar = el('span', 'rel-bar'); bar.title = built.length + ' of ' + rel.stories.length + ' stories built';
        var fill = el('span'); fill.style.width = Math.round(100 * built.length / rel.stories.length) + '%';
        bar.appendChild(fill); sm.appendChild(bar);
        sm.appendChild(el('span', 'rel-meta', built.length + ' of ' + rel.stories.length + ' built' +
          (built.length ? ' · ' + built.join(' · ') : '') + (extra ? ' · ' + extra : '')));
      }
      if (keys.indexOf(newestKey) >= 0) sm.appendChild(el('span', 'rel-new', 'newest: STORY-' + newestKey));
      var link = el('a', 'rel-link', '#'); link.href = '#' + id; link.title = 'Link to this section';
      sm.appendChild(link);
      d.appendChild(sm);
      return d;
    }
    function relTools(label) {
      var t = el('div', 'rel-tools');
      t.innerHTML = '<span class="jb-label">' + label + '</span>' +
        '<button type="button" class="jump" data-rel-all="open">Expand all</button>' +
        '<button type="button" class="jump" data-rel-all="close">Collapse all</button>';
      return t;
    }

    (function groupHero() {
      var hero = document.querySelector('.hero-stats');
      if (!hero) return;
      var byRel = {};
      Array.prototype.slice.call(hero.querySelectorAll('.stat-tile')).forEach(function (tile) {
        var m = /STORY-(\d{3})/.exec(tile.textContent);
        if (!m) return;
        var rel = releaseOf(m[1]);
        var g = byRel[rel.id] = byRel[rel.id] || { tiles: [], keys: [] };
        g.tiles.push(tile); g.keys.push(m[1]);
      });
      var wrap = el('div', 'rel-groups');
      RELEASES.forEach(function (rel) {
        if (rel.id === 'sup') return;
        var g = byRel[rel.id] || { tiles: [], keys: [] };
        var done = 0, all = 0, verified = 0;
        g.tiles.forEach(function (t) {
          var v = /(\d+)\s*\/\s*(\d+)/.exec(t.querySelector('.stat-value').textContent);
          if (v) { done += +v[1]; all += +v[2]; }
          if (/verified/i.test(t.textContent) && !/repo claim/i.test(t.textContent)) verified++;
        });
        var extra = g.tiles.length ? done + '/' + all + ' criteria · ' + verified + ' verified' : 'not started';
        var d = relGroup(rel, 'rel-' + rel.id, g.keys, extra);
        if (g.tiles.length) {
          var grid = el('div', 'hero-stats');
          g.tiles.forEach(function (t) { grid.appendChild(t); });
          d.appendChild(grid);
        } else {
          d.appendChild(el('p', 'rel-empty', 'No story in this release is built yet: ' +
            rel.stories.map(function (k) { return 'STORY-' + k; }).join(', ') + '.'));
        }
        wrap.appendChild(d);
      });
      hero.parentNode.insertBefore(wrap, hero.nextSibling);
      hero.parentNode.insertBefore(relTools('Stories by release:'), wrap);
      hero.classList.add('hero-top');
    })();

    document.querySelectorAll('.tabpanel').forEach(function (panel) {
      var tab = panel.id.replace('panel-', '');
      var heads = Array.prototype.slice.call(panel.children).filter(function (e) { return e.classList.contains('group-head'); });
      if (!heads.length) return;
      var byRel = {};
      heads.forEach(function (h) {
        var tail = h.id.split('-').pop();
        var key = tail === 'sup' ? 'sup' : tail.replace(/^s/, '');
        var rel = releaseOf(key);
        var g = byRel[rel.id] = byRel[rel.id] || { folds: [], keys: [] };
        g.keys.push(key);
        var fold = el('details', 'story-fold'), sm = el('summary'), body = el('div');
        var next = h.nextElementSibling;
        sm.appendChild(h);
        while (next && !next.classList.contains('group-head')) { var after = next.nextElementSibling; body.appendChild(next); next = after; }
        fold.appendChild(sm); fold.appendChild(body);
        g.folds.push(fold);
      });
      var wrap = el('div', 'rel-groups');
      RELEASES.forEach(function (rel) {
        var g = byRel[rel.id];
        if (!g) return;
        var d = relGroup(rel, tab + '-' + rel.id, g.keys);
        var body = el('div', 'rel-body');
        g.folds.forEach(function (f) { body.appendChild(f); });
        d.appendChild(body);
        wrap.appendChild(d);
      });
      panel.appendChild(relTools('Releases:'));
      panel.appendChild(wrap);
    });

    // The long sections above the stories fold too, under their own heading.
    function foldTop(node, title) {
      if (!node) return;
      var d = el('details', 'top-fold'), sm = el('summary'), body = el('div', 'tf-body');
      sm.appendChild(el('span', 'rel-name', title));
      d.appendChild(sm);
      node.parentNode.insertBefore(d, node);
      body.appendChild(node); d.appendChild(body);
    }
    var mission = document.querySelector('#panel-business > .mission');
    foldTop(mission, (mission && mission.querySelector('h3') || {}).textContent || 'Why this exists');
    var flow = document.querySelector('#panel-business > .biz-workflow');
    foldTop(flow, 'The whole workflow, start to end');
    foldTop(document.querySelector('#panel-business > .glance'), 'Every piece at a glance');
    var suite = document.querySelector('#panel-how > .proof');
    foldTop(suite, (suite && suite.querySelector('h4') || {}).textContent || 'The whole test suite');

    // Inline "more" toggles: the banner keeps its newest entry, the footer its newest commit.
    function foldInline(host, rest, label) {
      var more = el('button', 'fold-more', label); more.type = 'button';
      more.setAttribute('aria-expanded', 'false');
      rest.className = 'fold-rest'; rest.hidden = true;
      more.addEventListener('click', function () {
        rest.hidden = !rest.hidden;
        more.textContent = rest.hidden ? label : 'Show less';
        more.setAttribute('aria-expanded', rest.hidden ? 'false' : 'true');
      });
      host.appendChild(rest); host.appendChild(more);
    }
    (function foldBanner() {
      var span = document.querySelector('.live-note > span');
      if (!span) return;
      var strongs = span.querySelectorAll(':scope > strong');
      if (strongs.length < 2) return;
      var rest = el('span'), node = strongs[1], count = strongs.length - 1;
      while (node) { var nx = node.nextSibling; rest.appendChild(node); node = nx; }
      foldInline(span, rest, 'Earlier updates (' + count + ')');
    })();
    (function foldFooter() {
      var a = document.querySelector('footer a');
      if (!a) return;
      var text = a.textContent, cut = text.indexOf(', before it');
      if (cut < 0) return;
      var tail = text.slice(cut);
      a.textContent = text.slice(0, cut);
      var rest = el('span'); rest.textContent = tail;
      var holder = el('span'); a.parentNode.insertBefore(holder, a.nextSibling);
      foldInline(holder, rest, 'All commits');
    })();

    document.addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('[data-rel-all]');
      if (!b) return;
      var open = b.dataset.relAll === 'open';
      b.parentElement.nextElementSibling.querySelectorAll('details').forEach(function (d) { d.open = open; });
    });
    document.addEventListener('click', function (e) {
      var a = e.target.closest && e.target.closest('.rel-link');
      if (!a) return;
      e.preventDefault();  // a link inside a summary must not also fold it
      var id = a.getAttribute('href').slice(1);
      if (window.location.hash === '#' + id) reveal(id); else window.location.hash = id;
    });

    // Open every fold around an element (and the element itself), then scroll to it.
    function reveal(id) {
      var target = id && document.getElementById(id);
      if (!target || target.closest('.tabpanel[hidden]')) return;
      for (var d = target.closest('details'); d; d = d.parentElement.closest('details')) d.open = true;
      if (target.tagName === 'DETAILS') target.open = true;
      target.scrollIntoView({ block: 'start' });
    }

    var toTop = el('button', 'to-top', '↑ Top'); toTop.type = 'button'; toTop.hidden = true;
    toTop.addEventListener('click', function () { window.scrollTo({ top: 0, behavior: 'smooth' }); });
    document.body.appendChild(toTop);
    window.addEventListener('scroll', function () { toTop.hidden = window.scrollY < 700; }, { passive: true });

    // Charts: Mermaid by default; the hand-drawn SVG stays in the page and is
    // one click away (and the automatic fallback if Mermaid can't load or render).
    var chartMode = 'mermaid';
    try { chartMode = localStorage.getItem('buildnotes-charts') || 'mermaid'; } catch (e) { /* storage blocked: use the default */ }
    var rendered = false;
    function setCharts(mode, why) {
      chartMode = mode;
      document.body.setAttribute('data-charts', mode);
      document.querySelectorAll('.chart-toggle .jump').forEach(function (b) {
        b.setAttribute('aria-pressed', b.dataset.charts === mode ? 'true' : 'false');
      });
      document.querySelectorAll('.ct-note').forEach(function (n) { n.textContent = why || ''; });
      renderCharts();
    }
    function renderCharts() {
      if (chartMode !== 'mermaid') return;
      // Mermaid measures text, so render only the charts on screen: the visible tab,
      // inside an open release (opening one calls this again).
      var panel = document.querySelector('.tabpanel:not([hidden])');
      if (!panel) return;
      var nodes = Array.prototype.filter.call(panel.querySelectorAll('pre.mermaid-chart:not([data-bn-queued])'),
        function (pre) { return pre.checkVisibility ? pre.checkVisibility() : pre.getClientRects().length > 0; });
      if (!nodes.length) return;
      if (!window.mermaid) { setCharts('svg', 'Mermaid could not load; showing the hand-drawn charts.'); return; }
      nodes.forEach(function (pre) { pre.setAttribute('data-bn-queued', ''); });
      if (!rendered) { rendered = true; window.mermaid.initialize({
        startOnLoad: false, theme: 'base', securityLevel: 'strict',
        flowchart: { htmlLabels: true, curve: 'basis', wrappingWidth: 220 },
        themeVariables: { fontFamily: '"IBM Plex Mono", ui-monospace, Menlo, monospace', fontSize: '12.5px',
          primaryColor: '#FFFFFF', primaryBorderColor: '#8991A0', primaryTextColor: '#14181E',
          lineColor: '#565F6D', tertiaryColor: '#FBFBFC', edgeLabelBackground: '#FFFFFF' }
      }); }
      window.mermaid.run({ nodes: nodes }).catch(function () {
        nodes.forEach(function (pre) { pre.removeAttribute('data-bn-queued'); });
        setCharts('svg', 'A Mermaid chart failed to render; showing the hand-drawn charts.');
      });
    }
    document.addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('.chart-toggle .jump');
      if (!b) return;
      try { localStorage.setItem('buildnotes-charts', b.dataset.charts); } catch (err) { /* not remembered; still switches */ }
      setCharts(b.dataset.charts);
    });
    setCharts(chartMode);

    // Charts and screenshots start compact; Expand shows the full-size image.
    document.querySelectorAll('.diagram-card, .shot-card, .screenshot-card').forEach(function (fig) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'fig-toggle'; b.textContent = 'Expand';
      b.setAttribute('aria-expanded', 'false');
      fig.insertBefore(b, fig.firstChild);
    });
    document.addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('.fig-toggle');
      if (!b) return;
      var open = b.parentElement.classList.toggle('is-open');
      b.textContent = open ? 'Collapse' : 'Expand';
      b.setAttribute('aria-expanded', open ? 'true' : 'false');
    });

    window.addEventListener('hashchange', function () { activate(idFromHash()); });
    window.addEventListener('hashchange', renderCharts);
    document.addEventListener('toggle', function (e) { if (e.target.open) renderCharts(); }, true);
    activate(idFromHash());
    renderCharts();
    window.addEventListener('hashchange', function () { reveal(window.location.hash.slice(1)); });
    reveal(window.location.hash.slice(1));
  }
})();
