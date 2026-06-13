// Chat panel + floating result overlays.
//
// The chat card (input + conversation/summary) and each result artifact (the
// table, every chart) are independent cards floating over a full-bleed map.
// Cards drag by their header and close via their ×. Running a new query
// replaces the previous query's result cards. The map highlight tracks the
// regions behind the latest answer.
//
// Runs after index.html's inline script, sharing its global lexical scope:
// `map` (the MapLibre instance) and `window.highlightRegions` are available.
(function () {
  const log = document.getElementById('chat-log');
  const form = document.getElementById('chat-form');
  const input = document.getElementById('chat-input');
  const sendBtn = document.getElementById('chat-send');
  const chatEl = document.getElementById('chat');
  const overlays = document.getElementById('overlays');

  // Conversation so far, replayed each turn so follow-ups keep context.
  const transcript = [];
  // Result cards (table + charts) from the latest query — cleared on the next.
  let artifactCards = [];
  let cascade = 0;      // staggers card spawn positions
  let zTop = 10;        // running z-index so the last-touched card sits on top

  // ---- open / close --------------------------------------------------------
  function setOpen(open) {
    document.body.classList.toggle('chat-open', open);
    if (open) { bringFront(chatEl); input.focus(); }
  }
  document.getElementById('chat-toggle').onclick = () => setOpen(true);
  document.getElementById('chat-close').onclick = () => setOpen(false);

  // ---- floating-card plumbing ---------------------------------------------
  function bringFront(card) { card.style.zIndex = ++zTop; }

  // Drag a card by `handle`; first drag converts right/bottom anchoring to
  // absolute left/top so chat (bottom-right anchored) and result cards behave
  // the same.
  function makeDraggable(card, handle) {
    handle.addEventListener('mousedown', e => {
      if (e.target.classList.contains('x')) return;   // let the close button work
      e.preventDefault();
      const r = card.getBoundingClientRect();
      card.style.left = r.left + 'px';
      card.style.top = r.top + 'px';
      card.style.right = 'auto';
      card.style.bottom = 'auto';
      bringFront(card);
      const dx = e.clientX - r.left, dy = e.clientY - r.top;
      const move = ev => {
        const nx = Math.max(0, Math.min(window.innerWidth - 40, ev.clientX - dx));
        const ny = Math.max(0, Math.min(window.innerHeight - 30, ev.clientY - dy));
        card.style.left = nx + 'px';
        card.style.top = ny + 'px';
      };
      const up = () => {
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
      };
      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
    });
    card.addEventListener('mousedown', () => bringFront(card));
  }

  // A dedicated bottom-right resize grip. Native CSS `resize` gets covered by the
  // scrollable card body once a table overflows, so we drive size manually.
  function makeResizable(card) {
    const grip = document.createElement('div');
    grip.className = 'ov-resize';
    card.appendChild(grip);
    grip.addEventListener('mousedown', e => {
      e.preventDefault(); e.stopPropagation();
      const r = card.getBoundingClientRect();
      const sx = e.clientX, sy = e.clientY, sw = r.width, sh = r.height;
      bringFront(card);
      const move = ev => {
        card.style.width = Math.max(240, Math.min(window.innerWidth * 0.92, sw + ev.clientX - sx)) + 'px';
        card.style.height = Math.max(160, Math.min(window.innerHeight * 0.88, sh + ev.clientY - sy)) + 'px';
      };
      const up = () => {
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
      };
      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
    });
  }

  // Create a closeable, draggable result overlay; returns its body element.
  function makeCard(title) {
    const card = document.createElement('div');
    card.className = 'ov-card';
    card.style.left = (200 + cascade * 28) + 'px';
    card.style.top = (90 + cascade * 28) + 'px';
    cascade++;
    card.innerHTML =
      `<div class="card-head"><span class="title">${esc(title)}</span><span class="x">×</span></div>` +
      `<div class="card-body"></div>`;
    const head = card.querySelector('.card-head');
    head.querySelector('.x').onclick = () => {
      card.remove();
      artifactCards = artifactCards.filter(c => c !== card);
    };
    makeDraggable(card, head);
    makeResizable(card);
    // Reflow any Plotly chart in the card when the user resizes it.
    new ResizeObserver(() => {
      card.querySelectorAll('.js-plotly-plot').forEach(p => {
        try { Plotly.Plots.resize(p); } catch (e) { /* not yet drawn */ }
      });
    }).observe(card);
    overlays.appendChild(card);
    bringFront(card);
    artifactCards.push(card);
    return card.querySelector('.card-body');
  }

  function clearArtifacts() {
    artifactCards.forEach(c => c.remove());
    artifactCards = [];
    cascade = 0;
  }

  // ---- rendering helpers ---------------------------------------------------
  const esc = s => String(s).replace(/[&<>"]/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  function addUser(text) {
    const el = document.createElement('div');
    el.className = 'msg user';
    el.innerHTML = `<span class="bubble">${esc(text)}</span>`;
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
  }

  // A geoid's level by length, then zoom the map to it (reuse the map's hook).
  const levelOf = g => ({ 2: 'state', 5: 'county', 7: 'place', 11: 'tract' })[String(g).length];
  function zoomTo(geoid) {
    const lvl = levelOf(geoid);
    if (lvl && window.highlightRegions) window.highlightRegions(lvl, [geoid]).catch(() => {});
  }

  function tableHTML(table) {
    const cols = table.columns || [];
    const head = cols.map(c => `<th>${esc(c)}</th>`).join('');
    const gids = table.row_geoids || [];
    // Year columns are plain integers — no thousands separators ("2012", not "2,012").
    const isYearCol = ci => /\byear\b/i.test(cols[ci] || '');
    const body = (table.rows || []).map((r, i) => {
      const g = gids[i];
      const attr = g ? ` class="clickable" data-geoid="${esc(g)}"` : '';
      return `<tr${attr}>` + r.map((cell, ci) => {
        if (cell === null || cell === undefined) return '<td>—</td>';
        if (typeof cell === 'number')
          return `<td class="num">${isYearCol(ci) ? String(cell) : cell.toLocaleString('en-US')}</td>`;
        return `<td>${esc(cell)}</td>`;
      }).join('') + '</tr>';
    }).join('');
    return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
  }

  // Map our generic chart spec -> Plotly traces + layout.
  function drawChart(div, spec) {
    const cd = spec.point_geoids || undefined;   // geoid per x-point, for click-to-zoom
    const traces = (spec.series || []).map(s => {
      if (spec.type === 'scatter') {
        return {
          type: 'scatter', mode: 'markers', name: s.name,
          x: spec.x, y: s.y, text: spec.point_labels || undefined, customdata: cd,
          hovertemplate: '%{text}<br>%{x}, %{y}<extra></extra>',
          marker: { size: 9, color: '#3182bd' },
        };
      }
      if (spec.type === 'line') {
        return { type: 'scatter', mode: 'lines+markers', name: s.name, x: spec.x, y: s.y, customdata: cd };
      }
      return { type: 'bar', name: s.name, x: spec.x, y: s.y, customdata: cd };   // bar / grouped_bar
    });
    const layout = {
      margin: { t: 8, r: 10, b: 40, l: 50 },
      barmode: spec.type === 'grouped_bar' ? 'group' : undefined,
      xaxis: { title: { text: spec.x_label || '', font: { size: 11 } }, tickfont: { size: 10 } },
      yaxis: { title: { text: spec.y_label || '', font: { size: 11 } }, tickfont: { size: 10 } },
      showlegend: traces.length > 1,
      legend: { font: { size: 10 }, orientation: 'h' },
      font: { family: 'system-ui, sans-serif' },
    };
    Plotly.newPlot(div, traces, layout, { displayModeBar: false, responsive: true });
    if (spec.point_geoids) {       // click a point -> zoom the map to that region
      div.on('plotly_click', ev => {
        const g = ev.points && ev.points[0] && ev.points[0].customdata;
        if (g) zoomTo(g);
      });
    }
  }

  function addBot(answer) {
    // Summary stays in the chat thread.
    const el = document.createElement('div');
    el.className = 'msg bot';
    const summaryHtml = answer.summary
      ? (window.marked ? marked.parse(answer.summary) : esc(answer.summary))
      : '';
    el.innerHTML = `<div class="summary">${summaryHtml}</div>`;
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;

    // Replace previous result overlays with this query's table + charts.
    clearArtifacts();
    if (answer.table && answer.table.columns) {
      const body = makeCard(answer.table.title || 'Results');
      body.innerHTML = tableHTML(answer.table);
      body.querySelectorAll('tr.clickable').forEach(tr =>
        { tr.onclick = () => zoomTo(tr.dataset.geoid); });
    }
    (answer.charts || []).forEach(spec => {
      const body = makeCard(spec.title || 'Chart');
      const div = document.createElement('div');
      div.className = 'chart';
      body.appendChild(div);
      try { drawChart(div, spec); } catch (e) { div.textContent = 'chart error: ' + e.message; }
    });

    if (answer.map_highlight && window.highlightRegions) {
      window.highlightRegions(answer.map_highlight.level, answer.map_highlight.geoids)
        .catch(() => { /* highlight is best-effort */ });
    }

    // "Show me Katrina's track" → animate that storm on the map automatically.
    if (answer.storm_focus && window.showStormTrack) {
      const sf = answer.storm_focus;
      window.showStormTrack(sf.year, sf.storm_id || sf.name).catch(() => {});
    }
  }

  function addError(msg) {
    const el = document.createElement('div');
    el.className = 'msg err';
    el.textContent = msg;
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
  }

  // ---- send ----------------------------------------------------------------
  async function send(text) {
    addUser(text);
    transcript.push({ role: 'user', content: text });

    const typing = document.createElement('div');
    typing.className = 'typing';
    typing.textContent = 'thinking…';
    log.appendChild(typing);
    log.scrollTop = log.scrollHeight;
    sendBtn.disabled = true;

    try {
      const resp = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        // Include the region currently drilled into so the model can default
        // to it when the question names no location.
        body: JSON.stringify({
          messages: transcript,
          context: window.currentContext ? window.currentContext() : null,
        }),
      });
      typing.remove();
      if (!resp.ok) {
        const detail = await resp.json().catch(() => ({}));
        addError(detail.detail || `Request failed (${resp.status})`);
        return;
      }
      const answer = await resp.json();
      addBot(answer);
      transcript.push({ role: 'assistant', content: answer.summary || '(answered)' });
    } catch (e) {
      typing.remove();
      addError('Network error: ' + e.message);
    } finally {
      sendBtn.disabled = false;
    }
  }

  form.addEventListener('submit', e => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    send(text);
  });
  // Enter sends, Shift+Enter newlines.
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  // The chat card itself drags by its header.
  makeDraggable(chatEl, document.getElementById('chat-head'));
})();
