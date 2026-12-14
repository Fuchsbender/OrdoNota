/* OrdoNota – wiederverwendbare Bausteine für die Ansichten. */
(function (NM) {
  'use strict';
  const { h, icon, toast, modal, gradeStyle, parseNum, fmtDate } = NM.util;
  const G = NM.grades;

  /** Halbjahres-Umschalter. allowYear: zusätzlich "Jahr". */
  function halfSwitch(course, allowYear) {
    const halves = G.halvesFor(course).slice();
    if (allowYear && G.hasYearGrade(course)) halves.push('Jahr');
    const cur = NM.app.currentHalf(course, allowYear);
    return h(
      'div',
      { class: 'segmented', role: 'group', 'aria-label': 'Halbjahr' },
      halves.map((x) =>
        h(
          'button',
          {
            class: 'seg' + (x === cur ? ' active' : ''),
            'aria-pressed': x === cur ? 'true' : 'false',
            onclick: () => NM.app.setHalf(course, x),
          },
          x === 'Jahr' ? 'Jahresnote' : x
        )
      )
    );
  }

  /** Allgemeiner Umschalter (wie halfSwitch): options = [{ id, label, title? }], onPick(id). */
  function segSwitch(ariaLabel, options, cur, onPick, attrs = {}) {
    return h(
      'div',
      Object.assign({ class: 'segmented', role: 'group', 'aria-label': ariaLabel }, attrs),
      options.map((o) =>
        h('button', { type: 'button', class: 'seg' + (o.id === cur ? ' active' : ''), 'aria-pressed': o.id === cur ? 'true' : 'false', title: o.title || null, 'data-seg': o.id, onclick: () => onPick(o.id) }, o.label)
      )
    );
  }

  // Zeichen der Kompetenzstufen (seit 2.11): eigene SVGs im Strich der Tabler-Symbole, Farbe über currentColor
  const STUFE_PATHS = {
    sicher: '<path d="M5 12l5 5l10 -10"/>',
    teilweise: '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/>',
    noch: '<path d="M17 7l-10 10"/><path d="M7 7l10 10"/>',
  };
  const STUFE_LABEL = { sicher: 'sicher', teilweise: 'teilweise', noch: 'noch nicht' };
  function stufeMark(stufe) {
    return h('span', { class: 'stufe-mark stufe-' + stufe, 'aria-hidden': 'true', html: `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.25" stroke-linecap="round" stroke-linejoin="round">${STUFE_PATHS[stufe]}</svg>` });
  }

  // ---------- Verlaufslinie der Kompetenzen (seit 2.12) ----------
  // Gemeinsame Zeitachse: alle Zeilen einer Tabelle nutzen dieselben Plätze (ein Platz je Test), damit
  // derselbe Test in jeder Zeile an derselben Stelle steht. Die Daten stehen einmal im Kopf (compAxis).

  const SVG_NS = 'http://www.w3.org/2000/svg';
  function svgEl(tag, attrs, ...kids) {
    const e = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v !== null && v !== undefined) e.setAttribute(k, v);
    for (const k of kids) if (k) e.appendChild(typeof k === 'string' ? document.createTextNode(k) : k);
    return e;
  }
  const slotKey = (p) => (p.course ? p.course.id + ':' : '') + p.testId;

  /** Plätze der Achse aus allen Punkten der Zeilen: [{ key, date, name, yearId }], nach Schuljahr, Datum, Name. */
  function compSlots(rows, yearOrder = null) {
    const seen = new Map();
    const order = [];
    for (const r of rows) for (const p of r.points) if (!seen.has(slotKey(p))) (seen.set(slotKey(p), p), order.push(p));
    // zuerst Schuljahr (yearOrder, alt → neu), dann Datum, dann Name
    const years = yearOrder || [...new Set(order.map((p) => p.yearId))];
    return order
      .slice()
      .sort((x, y) => years.indexOf(x.yearId) - years.indexOf(y.yearId) || String(x.date || '9999').localeCompare(String(y.date || '9999')) || String(x.name).localeCompare(String(y.name), 'de'))
      .map((p) => ({ key: slotKey(p), date: p.date, name: p.name, yearId: p.yearId || null, course: p.course || null }));
  }

  function lineGeom(n) {
    const pad = 14;
    const step = n > 1 ? Math.max(16, Math.min(60, 360 / (n - 1))) : 0;
    const W = Math.max(88, pad * 2 + step * (n - 1));
    return { W, x: (i) => (n > 1 ? pad + i * step : W / 2), step };
  }

  function yearBreaks(svg, slots, g, y1, y2) {
    for (let i = 1; i < slots.length; i++) {
      if (slots[i].yearId && slots[i - 1].yearId && slots[i].yearId !== slots[i - 1].yearId) {
        const bx = (g.x(i - 1) + g.x(i)) / 2;
        svg.appendChild(svgEl('line', { class: 'comp-line-year', x1: bx, x2: bx, y1, y2 }));
      }
    }
  }

  /** Datumszeile über den Linien (gleiche Breite wie compLine); bei engen Plätzen nur jedes k-te Datum. */
  function compAxis(slots) {
    const g = lineGeom(slots.length);
    const H = 14;
    const svg = svgEl('svg', { class: 'comp-axis', viewBox: `0 0 ${g.W} ${H}`, width: g.W, height: H, 'aria-hidden': 'true' });
    const every = Math.max(1, Math.ceil(34 / Math.max(g.step, 1)));
    yearBreaks(svg, slots, g, 0, H);
    slots.forEach((sl, i) => {
      if (i % every) return;
      svg.appendChild(svgEl('text', { class: 'comp-axis-date', x: g.x(i), y: 10, 'text-anchor': 'middle' }, sl.date ? fmtDate(sl.date).slice(0, 6) : '–'));
    });
    return svg;
  }

  /**
   * Kleine Verlaufslinie: ein Punkt je Test auf seinem Platz der Achse, Höhe = Prozent in diesem Test,
   * gestrichelt die Stufengrenzen, jeder Punkt mit Stufenzeichen (Farbe nie allein) und Tooltip.
   * points: [{ testId, name, date, got, max, pct, stufe, makeup?, course?, yearId? }]
   */
  function compLine(cat, points, { slots = null, courseLabel = null } = {}) {
    slots = slots || compSlots([{ points }]);
    const pos = new Map(slots.map((s, i) => [s.key, i]));
    const st = Object.assign({}, NM.competencies.STUFEN, (cat && cat.stufen) || {});
    const g = lineGeom(slots.length);
    const top = 15;
    const H = 50;
    const plot = H - top - 7;
    const y = (pct) => top + ((100 - Math.max(0, Math.min(100, pct))) / 100) * plot;
    const tip = (p) =>
      [p.name || 'Test', p.date ? fmtDate(p.date) : null, courseLabel && p.course ? courseLabel(p.course) : null, p.makeup ? 'Nachschreibtermin' : null].filter(Boolean).join(' · ') +
      `\n${NM.util.fmtScore(p.got)} von ${NM.util.fmtScore(p.max)} Punkten · ${p.pct} % · ${STUFE_LABEL[p.stufe]}`;
    const label = 'Verlauf: ' + points.map((p) => `${p.date ? fmtDate(p.date) + ' ' : ''}${p.pct} % (${STUFE_LABEL[p.stufe]})`).join(', ');
    const svg = svgEl('svg', { class: 'comp-line', viewBox: `0 0 ${g.W} ${H}`, width: g.W, height: H, role: 'img', 'aria-label': label });
    for (const v of [st.teilweise, st.sicher]) svg.appendChild(svgEl('line', { class: 'comp-line-grid', x1: 2, x2: g.W - 2, y1: y(v), y2: y(v) }));
    yearBreaks(svg, slots, g, 2, H - 2);
    const xy = points.map((p) => [g.x(pos.get(slotKey(p)) ?? 0), y(p.pct)]);
    if (points.length > 1) svg.appendChild(svgEl('polyline', { class: 'comp-line-path', points: xy.map((c) => c.join(',')).join(' ') }));
    const showPct = g.step >= 24 || slots.length === 1;
    points.forEach((p, i) => {
      const [cx, cy] = xy[i];
      const grp = svgEl('g', { class: 'comp-line-pt st-' + p.stufe, 'data-comp-pt': p.stufe }, svgEl('title', null, tip(p)));
      grp.appendChild(svgEl('circle', { class: 'comp-line-dot', cx, cy, r: 6.5 }));
      const mark = svgEl('g', { transform: `translate(${cx - 5} ${cy - 5}) scale(${10 / 24})`, fill: 'none', stroke: 'currentColor', 'stroke-width': 3, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
      mark.innerHTML = STUFE_PATHS[p.stufe];
      grp.appendChild(mark);
      if (showPct) grp.appendChild(svgEl('text', { class: 'comp-line-pct', x: cx, y: Math.max(9, cy - 9), 'text-anchor': 'middle' }, String(p.pct)));
      svg.appendChild(grp);
    });
    return svg;
  }

  /**
   * Heatmap (seit 2.26, PLANUNG AT-1): Zeilen = Kompetenzen, Spalten = Tests aus slots (wie compLine),
   * jede Zelle mit Zeichen und Prozent in der Stufenfarbe; ohne Aufgabe zur Kompetenz leer und grau.
   * stand(r) liefert die Zelle(n) rechts, standHeads deren Kopf. Liefert die Tabelle in .table-wrap.
   * teile (seit 2.39, PLANUNG AU-3): { isOpen(entry), toggle(entry) }; Zeilen mit r.teile bekommen einen Knopf, aufgeklappt
   * stehen die Teile (gleiche Zeilenform) unter der Leitidee.
   */
  function compHeat(cat, rows, { slots = null, standHeads = null, stand = null, courseLabel = null, teile = null } = {}) {
    slots = slots || compSlots(rows);
    const fmtShort = NM.util.fmtDateShort;
    const ybreak = (i) => i > 0 && slots[i].yearId && slots[i - 1].yearId && slots[i].yearId !== slots[i - 1].yearId;
    const slotTitle = (sl) => [sl.name || 'Test', sl.date ? fmtDate(sl.date) : null, courseLabel && sl.course ? courseLabel(sl.course) : null].filter(Boolean).join(' · ');
    const head = slots.map((sl, i) =>
      h(
        'th',
        { scope: 'col', class: 'comp-heat-col' + (ybreak(i) ? ' comp-heat-ybreak' : ''), title: slotTitle(sl), 'data-heat-slot': sl.key },
        h('span', { class: 'comp-heat-date' }, sl.date ? fmtShort(sl.date) : '–'),
        h('span', { class: 'comp-heat-name' }, sl.name || 'Test')
      )
    );
    const cell = (p, i) => {
      const cls = 'comp-heat-cell' + (ybreak(i) ? ' comp-heat-ybreak' : '');
      if (!p) return h('td', { class: cls + ' comp-heat-empty', 'data-heat-cell': '' }, h('span', { class: 'sd-visually-hidden' }, 'keine Aufgabe'));
      const tip =
        [p.name || 'Test', p.date ? fmtDate(p.date) : null, courseLabel && p.course ? courseLabel(p.course) : null, p.makeup ? 'Nachschreibtermin' : null].filter(Boolean).join(' · ') +
        `\n${NM.util.fmtScore(p.got)} von ${NM.util.fmtScore(p.max)} Punkten · ${p.pct} % · ${STUFE_LABEL[p.stufe]}`;
      return h(
        'td',
        { class: cls + ' st-' + p.stufe + (p.makeup ? ' makeup-cell' : ''), 'data-heat-cell': p.stufe, title: tip },
        h('span', { class: 'comp-val' }, stufeMark(p.stufe), h('span', { class: 'comp-pct' }, String(p.pct))),
        h('span', { class: 'sd-visually-hidden' }, ' %, ' + STUFE_LABEL[p.stufe] + (p.makeup ? ', Nachschreibtermin' : ''))
      );
    };
    const shortId = (id) => NM.competencies.short(id);
    const rowOf = (r, { teil = false, last = false, expand = null } = {}) => {
      const at = new Map(r.points.map((p) => [slotKey(p), p]));
      const name = teil
        ? h('th', { scope: 'row', class: 'comp-hist-name sticky-col comp-hist-teil', title: `${r.entry.id} ${r.entry.name}` }, h('span', { class: 'comp-hist-id' }, shortId(r.entry.id)), ' ', r.entry.name)
        : h('th', { scope: 'row', class: 'comp-hist-name sticky-col' }, h('span', { class: 'comp-hist-id' }, r.entry.id), ' ', r.entry.name, expand);
      return h('tr', { 'data-hist-komp': r.entry.id, class: teil ? 'comp-hist-teil-row' + (last ? ' comp-hist-teil-last' : '') : null }, name, slots.map((sl, i) => cell(at.get(sl.key) || null, i)), stand ? stand(r) : null);
    };
    const expandBtn = (r) => {
      const n = r.teile.length;
      const open = teile.isOpen(r.entry);
      return h(
        'button',
        {
          type: 'button',
          class: 'comp-expand',
          'aria-expanded': String(open),
          'aria-label': `${r.entry.id} ${r.entry.name}: ${n} ${n === 1 ? 'Teil' : 'Teile'} ${open ? 'zuklappen' : 'aufklappen'}`,
          title: `${n === 1 ? 'Teil' : 'Teile'} ${open ? 'zuklappen' : 'zeigen'}`,
          'data-hist-expand': r.entry.id,
          'data-focus-key': `comp-hist-expand-${r.entry.id}`,
          onclick: () => teile.toggle(r.entry),
        },
        icon(open ? 'chevron-down' : 'chevron-right'),
        h('span', { class: 'comp-expand-n' }, String(n))
      );
    };
    const body = rows.flatMap((r) => {
      const has = teile && r.teile && r.teile.length;
      const out = [rowOf(r, { expand: has ? expandBtn(r) : null })];
      if (has && teile.isOpen(r.entry)) r.teile.forEach((t, i) => out.push(rowOf(t, { teil: true, last: i === r.teile.length - 1 })));
      return out;
    });
    return h(
      'div',
      { class: 'table-wrap' },
      h(
        'table',
        { class: 'table compact comp-hist comp-heat', 'data-comp-heat': '' },
        h('thead', null, h('tr', null, h('th', { scope: 'col', class: 'sticky-col' }, 'Kompetenz'), head, standHeads)),
        h('tbody', null, body)
      )
    );
  }

  // ---------- Netzdiagramm (seit 2.27, PLANUNG AT-2) ----------

  const RADAR_DASH = ['', '7 4', '2 3']; // aktuell, eins davor, zwei davor (Linienart, nicht nur Farbe)
  const RADAR_MIN = 3;
  const cut = (s, n) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

  /**
   * Netzdiagramm: je Kompetenz eine Achse (nach Bereich gruppiert, Bogen mit Bereichsname außen), Ringe an den
   * Stufengrenzen und bei 100 %, je Halbjahr ein Polygon (das aktuelle als Fläche, ältere als Linien mit eigenen
   * Strichen). Fehlt ein Wert, läuft das Polygon durch die Mitte; ohne Wert im aktuellen Halbjahr ist die Achse
   * gestrichelt. Punkte fokussierbar mit Tooltip, darunter Legende und „Werte als Tabelle“.
   * data = { axes, series: [{ cells }] } (alt → neu), label(series) → Text. Unter drei Kompetenzen mit Punkten im
   * aktuellen Halbjahr nur der Hinweis und die Tabelle.
   * print (seit 2.28, Kompetenzbogen): Schwarz-Weiß über Linienarten, Ringe mit „teilweise“/„sicher“ statt Prozent,
   * keine Tooltips und keine Tabelle; unter drei Kompetenzen null.
   */
  function compRadar(cat, data, { label = (s) => s.half || '', print = false } = {}) {
    const { axes, series } = data;
    const cur = series[series.length - 1];
    const st = Object.assign({}, NM.competencies.STUFEN, (cat && cat.stufen) || {});
    const wrap = h('div', { class: 'comp-radar' + (print ? ' comp-radar-print' : ''), 'data-comp-radar': '' });
    const enough = cur && axes.filter((e) => cur.cells[e.id]).length >= RADAR_MIN;
    if (print && !enough) return null;
    const table = print ? null : radarTable(axes, series, label);
    if (!enough) {
      wrap.append(h('p', { class: 'muted', 'data-radar-few': '' }, 'Für das Netz braucht es mindestens drei Kompetenzen mit Punkten.'), table);
      return wrap;
    }
    const W = 720;
    const H = 450;
    const cx = W / 2;
    const cy = H / 2;
    const R = 140;
    const n = axes.length;
    const ang = (i) => -Math.PI / 2 + (2 * Math.PI * i) / n;
    const at = (i, r) => [cx + r * Math.cos(ang(i)), cy + r * Math.sin(ang(i))];
    const r = (pct) => (Math.max(0, Math.min(100, pct)) / 100) * R;
    const fx = (v) => Math.round(v * 10) / 10;
    const pts = (list) => list.map(([x, y]) => fx(x) + ',' + fx(y)).join(' ');
    const names = new Map(((cat && cat.bereiche) || []).map((b) => [b.id, b.name || '']));
    const svg = svgEl('svg', {
      class: 'comp-radar-svg',
      viewBox: `0 0 ${W} ${H}`,
      role: 'group',
      'aria-label': 'Netzdiagramm: Stand je Kompetenz für ' + series.map(label).join(', ') + '. Die Werte stehen auch in der Tabelle darunter.',
    });
    // Ringe: Stufengrenzen und 100 %
    // Beschriftung der Ringe zwischen den ersten beiden Achsen, damit sie keinen Punkt verdeckt
    for (const v of [st.teilweise, st.sicher, 100]) {
      svg.appendChild(svgEl('polygon', { class: 'comp-radar-ring' + (v === 100 ? ' comp-radar-ring-full' : ''), points: pts(axes.map((_, i) => at(i, r(v)))), 'data-radar-ring': v }));
      const [lx, ly] = at(0.5, r(v) * Math.cos(Math.PI / n));
      const ring = print ? (v === st.sicher ? 'sicher' : v === st.teilweise ? 'teilweise' : '') : v + ' %';
      if (ring) svg.appendChild(svgEl('text', { class: 'comp-radar-ringlabel', x: fx(lx), y: fx(ly + 3), 'text-anchor': 'middle' }, ring));
    }
    // Achsen mit Kennung (ohne Wert im aktuellen Halbjahr gestrichelt und grau)
    axes.forEach((e, i) => {
      const miss = !cur.cells[e.id];
      const [x2, y2] = at(i, R);
      svg.appendChild(svgEl('line', { class: 'comp-radar-axis' + (miss ? ' comp-radar-axis-missing' : ''), x1: cx, y1: cy, x2: fx(x2), y2: fx(y2), 'data-radar-axis': e.id }));
      const [tx, ty] = at(i, R + (print ? 28 : 22)); // außerhalb des Bereichsbogens
      const c = Math.cos(ang(i));
      const anchor = Math.abs(c) < 0.2 ? 'middle' : c > 0 ? 'start' : 'end';
      svg.appendChild(svgEl('text', { class: 'comp-radar-id' + (miss ? ' comp-radar-id-missing' : ''), x: fx(tx), y: fx(ty + (print ? 6 : 4)), 'text-anchor': anchor }, svgEl('title', null, e.name + (miss ? ' (keine Punkte im ' + label(cur) + ')' : '')), e.id));
    });
    // Bereiche: Bogen außen und Name in der Mitte des Bogens
    const step = (2 * Math.PI) / n;
    let i0 = 0;
    while (i0 < n) {
      let i1 = i0;
      while (i1 + 1 < n && axes[i1 + 1].bereich === axes[i0].bereich) i1++;
      if (n > 1 && (i0 > 0 || i1 < n - 1)) {
        const RA = R + 8; // Bogen dicht am äußeren Ring, die Kennungen stehen außerhalb
        const a0 = ang(i0) - step / 2 + 0.06;
        const a1 = ang(i1) + step / 2 - 0.06;
        const p0 = [cx + RA * Math.cos(a0), cy + RA * Math.sin(a0)];
        const p1 = [cx + RA * Math.cos(a1), cy + RA * Math.sin(a1)];
        const large = a1 - a0 > Math.PI ? 1 : 0;
        svg.appendChild(svgEl('path', { class: 'comp-radar-arc', d: `M${fx(p0[0])} ${fx(p0[1])} A${RA} ${RA} 0 ${large} 1 ${fx(p1[0])} ${fx(p1[1])}`, 'data-radar-bereich': axes[i0].bereich }));
        // Name außerhalb der Kennungen, waagerecht
        const am = (a0 + a1) / 2;
        const c = Math.cos(am);
        const RN = R + (print ? 86 : 58); // außerhalb der Kennungen; im Druck größere Schrift, daher weiter außen
        const full = names.get(axes[i0].bereich) || '';
        svg.appendChild(
          svgEl(
            'text',
            { class: 'comp-radar-bereich', x: fx(cx + RN * c), y: fx(cy + RN * Math.sin(am) + 4), 'text-anchor': Math.abs(c) < 0.2 ? 'middle' : c > 0 ? 'start' : 'end' },
            svgEl('title', null, full),
            cut(full, print ? 20 : 24)
          )
        );
      }
      i0 = i1 + 1;
    }
    // Polygone: ältere zuerst (darunter), das aktuelle zuletzt
    const tip = h('div', { class: 'comp-radar-tip', role: 'status', 'data-radar-tip': '', hidden: true });
    const showTip = (g, text) => {
      tip.textContent = text;
      tip.hidden = false;
      const b = g.getBoundingClientRect();
      const w = wrap.getBoundingClientRect();
      tip.style.left = Math.round(b.left - w.left + b.width / 2) + 'px';
      tip.style.top = Math.round(b.top - w.top) + 'px';
    };
    const hideTip = () => (tip.hidden = true);
    series.forEach((s, si) => {
      const age = series.length - 1 - si; // 0 = aktuell
      const poly = axes.map((e, i) => at(i, s.cells[e.id] ? r(s.cells[e.id].pct) : 0));
      svg.appendChild(svgEl('polygon', { class: 'comp-radar-poly comp-radar-age' + age, points: pts(poly), 'stroke-dasharray': RADAR_DASH[age] || null, 'data-radar-poly': age }));
    });
    series.forEach((s, si) => {
      const age = series.length - 1 - si;
      axes.forEach((e, i) => {
        const c = s.cells[e.id];
        if (!c) return;
        const [x, y] = at(i, r(c.pct));
        if (print) {
          svg.appendChild(svgEl('circle', { class: 'comp-radar-dot comp-radar-age' + age, cx: fx(x), cy: fx(y), r: age ? 3.5 : 4.5 }));
          return;
        }
        const text = `${e.id} · ${label(s)} · ${c.pct} % ${STUFE_SIGN[c.stufe]}`;
        const g = svgEl('g', { class: 'comp-radar-pt comp-radar-age' + age, tabindex: '0', role: 'img', 'aria-label': `${e.id} ${e.name}, ${label(s)}: ${c.pct} %, ${STUFE_LABEL[c.stufe]}`, 'data-radar-pt': e.id, 'data-radar-age': age });
        g.appendChild(svgEl('circle', { cx: fx(x), cy: fx(y), r: age ? 3.5 : 4.5 }));
        // größere, unsichtbare Fläche für die Maus
        g.appendChild(svgEl('circle', { class: 'comp-radar-hit', cx: fx(x), cy: fx(y), r: 9 }));
        g.addEventListener('mouseenter', () => showTip(g, text));
        g.addEventListener('focus', () => showTip(g, text));
        g.addEventListener('mouseleave', hideTip);
        g.addEventListener('blur', hideTip);
        svg.appendChild(g);
      });
    });
    const legend = h(
      'ul',
      { class: 'comp-radar-legend', 'data-radar-legend': '' },
      series
        .map((s, si) => {
          const age = series.length - 1 - si;
          const sw = svgEl('svg', { class: 'comp-radar-swatch', viewBox: '0 0 28 10', width: 28, height: 10, 'aria-hidden': 'true' });
          sw.appendChild(svgEl('line', { class: 'comp-radar-poly comp-radar-age' + age, x1: 1, y1: 5, x2: 27, y2: 5, 'stroke-dasharray': RADAR_DASH[age] || null }));
          return h('li', { class: age ? '' : 'current' }, sw, ' ', label(s), age ? null : h('span', { class: 'muted' }, print ? ' (jetzt)' : ' (aktuell)'));
        })
        .reverse()
    );
    wrap.append(...[h('div', { class: 'comp-radar-chart' }, svg, print ? null : tip), legend, table].filter(Boolean));
    return wrap;
  }

  const STUFE_SIGN = { sicher: '✓', teilweise: '◐', noch: '✗' };

  /** „Werte als Tabelle“ zum Netz: Kompetenzen × Halbjahre (neu zuerst), Zeichen und Prozent. */
  function radarTable(axes, series, label) {
    const cols = series.slice().reverse();
    return h(
      'details',
      { class: 'comp-radar-table', 'data-radar-table': '' },
      h('summary', null, 'Werte als Tabelle'),
      h(
        'div',
        { class: 'table-wrap' },
        h(
          'table',
          { class: 'table compact' },
          h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Kompetenz'), cols.map((s) => h('th', { scope: 'col', class: 'num' }, label(s))))),
          h(
            'tbody',
            null,
            axes.map((e) =>
              h(
                'tr',
                { 'data-radar-row': e.id },
                h('th', { scope: 'row', class: 'comp-hist-name' }, h('span', { class: 'comp-hist-id' }, e.id), ' ', e.name),
                cols.map((s) => {
                  const c = s.cells[e.id];
                  if (!c) return h('td', { class: 'num muted', 'data-radar-val': '' }, '–');
                  return h('td', { class: 'num st-' + c.stufe, 'data-radar-val': c.pct }, h('span', { class: 'comp-val' }, stufeMark(c.stufe), h('span', { class: 'comp-pct' }, c.pct + ' %')), h('span', { class: 'sd-visually-hidden' }, ', ' + STUFE_LABEL[c.stufe]));
                })
              )
            )
          )
        )
      )
    );
  }

  /** Anzeige-Badge einer Note. */
  function gradeBadge(p, level, extra) {
    if (p === null || p === undefined) return h('span', { class: 'grade-badge empty' }, '–');
    return h('span', { class: 'grade-badge' + (extra ? ' ' + extra : ''), style: gradeStyle(p) }, G.label(p, level));
  }

  /** Dezimalwert eines Rechenwerts anzeigen (Sek I: Dezimalnote, MSS: Punkte). */
  function valueText(v, level) {
    if (v === null || v === undefined) return '–';
    return NM.util.fmtNum(v, 2);
  }

  /**
   * Eingabezelle für eine Note.
   * onSet(p|null) wird bei gültiger Eingabe aufgerufen.
   */
  function gradeInput({ p, level, grid, row, col, key, onSet, placeholder, title, label }) {
    const el = h('input', {
      class: 'cell-input grade-input',
      value: p === null || p === undefined ? '' : G.label(p, level),
      style: gradeStyle(p),
      'data-grid': grid,
      'data-row': row,
      'data-col': col,
      'data-focus-key': key,
      'data-select-all': '',
      placeholder: placeholder || '',
      'aria-label': label || null,
      title: title || (level === 'mss' ? 'Punkte 00–15' : 'Note 1 bis 6 mit + oder -, z. B. 2-'),
      inputmode: level === 'mss' ? 'numeric' : 'text',
      autocomplete: 'off',
      spellcheck: 'false',
      onfocus: (e) => e.target.select(),
      onchange: (e) => {
        const v = G.parse(e.target.value, level);
        if (v === undefined) {
          e.target.classList.add('invalid');
          toast(level === 'mss' ? 'Ungültig – bitte Punkte von 0 bis 15 eingeben.' : 'Ungültig – bitte z. B. 1, 1-, 2+, 2, … 5-, 6 eingeben (kein 1+ in der Sek I).', 'error');
          return;
        }
        if (v === p) return;
        onSet(v);
      },
    });
    return el;
  }

  /** Zahleneingabe (Punkte in Tests). */
  function numberInput({ value, grid, row, col, key, onSet, max, cls, label }) {
    return h('input', {
      class: 'cell-input num-input' + (cls ? ' ' + cls : ''),
      value: value === null || value === undefined ? '' : NM.util.fmtScore(value),
      'data-grid': grid,
      'data-row': row,
      'data-col': col,
      'data-focus-key': key,
      'data-select-all': '',
      'aria-label': label || null,
      inputmode: 'decimal',
      autocomplete: 'off',
      onfocus: (e) => e.target.select(),
      onchange: (e) => {
        const v = parseNum(e.target.value);
        if (v === undefined || (v !== null && v < 0)) {
          e.target.classList.add('invalid');
          toast('Bitte eine Zahl eingeben.', 'error');
          return;
        }
        if (v !== null && max !== undefined && v > max) toast(`Hinweis: mehr als die Höchstpunktzahl (${NM.util.fmtScore(max)}).`, 'warn');
        onSet(v);
      },
    });
  }

  const STATUS = [
    { v: '', label: '' },
    { v: 'fehlt', label: 'fehlt (entschuldigt)' },
    { v: 'nachschreiben', label: 'Nachschreiben' },
    { v: 'taeuschung', label: 'Täuschung/Verweigerung' },
    { v: 'ungewertet', label: 'nicht gewertet' },
  ];
  const STATUS_SHORT = { fehlt: 'fehlt', nachschreiben: 'NS', taeuschung: 'T/V', ungewertet: 'n. gew.' };

  function statusSelect(value, onSet, key) {
    return h(
      'select',
      { class: 'cell-select', 'data-focus-key': key, title: 'Status', onchange: (e) => onSet(e.target.value) },
      STATUS.map((s) => h('option', { value: s.v, selected: (value || '') === s.v }, s.label || '—'))
    );
  }

  /** Dialog zum Bearbeiten der Eckdaten einer Leistung (Name, Datum, Bereich, Gewicht, Halbjahr). */
  async function editAssessmentMeta(course, a, { allowDelete = true } = {}) {
    const name = h('input', { class: 'input', value: a.name || '' });
    const date = h('input', { class: 'input', type: 'date', value: a.date || '' });
    const weight = h('input', { class: 'input', type: 'number', step: '0.5', min: '0', value: a.weight });
    const cat = h(
      'select',
      { class: 'input' },
      h('option', { value: 'ka', selected: a.cat === 'ka' }, 'Klassenarbeit / Kursarbeit'),
      h('option', { value: 'other', selected: a.cat === 'other' }, 'Sonstige Leistungen')
    );
    const half = h(
      'select',
      { class: 'input' },
      G.halvesFor(course).map((x) => h('option', { value: x, selected: a.half === x }, x))
    );
    const buttons = [{ label: 'Abbrechen', value: null }];
    if (allowDelete) buttons.push({ label: 'Löschen', value: 'delete', kind: 'danger' });
    buttons.push({ label: 'Übernehmen', value: 'ok', kind: 'primary' });
    const v = await modal({
      title: NM.model.kindLabel(a) + ' bearbeiten',
      body: h(
        'div',
        { class: 'form-grid' },
        h('label', { class: 'field span2' }, h('span', null, 'Bezeichnung'), name),
        h('label', { class: 'field' }, h('span', null, 'Datum'), date),
        h('label', { class: 'field' }, h('span', null, 'Gewicht'), weight),
        h('label', { class: 'field' }, h('span', null, 'Bereich'), cat),
        h('label', { class: 'field' }, h('span', null, 'Halbjahr'), half)
      ),
      buttons,
    });
    if (v === 'delete') {
      const ok = await NM.util.confirmDialog('Leistung löschen?', `„${a.name}“ und alle zugehörigen Noten werden gelöscht.`, { okLabel: 'Löschen', danger: true });
      if (!ok) return false;
      course.assessments = course.assessments.filter((x) => x.id !== a.id);
      NM.app.commit();
      return 'deleted';
    }
    if (v !== 'ok') return false;
    const w = parseNum(weight.value);
    a.name = name.value.trim() || a.name;
    a.date = date.value;
    a.weight = w === undefined || w === null ? 1 : Math.max(0, w);
    a.cat = cat.value;
    a.half = half.value;
    NM.app.commit();
    return true;
  }

  /** Spaltenkopf einer Leistung; sub ersetzt die Unterzeile (z. B. Zeitraum eines Ziehen-Pools). */
  function assessmentHeader(a, sub = null) {
    return h(
      'span',
      { class: 'col-head' },
      h('span', { class: 'col-name' }, a.name),
      h('span', { class: 'col-sub' }, sub || [a.date ? NM.util.fmtDateShort(a.date) : null, Number(a.weight) !== 1 ? '×' + NM.util.fmtScore(a.weight) : null, a.ungraded ? 'nicht gewertet' : null].filter(Boolean).join(' · '))
    );
  }

  /**
   * Zwei feste Namensspalten (Nachname, Vorname mit Markierung „I“); nr = laufende Nummer vor dem Nachnamen.
   * photo: Foto (oder Personensymbol als Platzhalter) vor dem Nachnamen – die Tabelle braucht dann die Klasse „with-photos“.
   * course: nur dann erscheinen Kürzel für Nachteilsausgleiche (Gesundheitsdaten) – also nie in Ansichten,
   * die gezeigt werden (Ziehen, Vollbild) und nie im Ausdruck.
   */
  function nameCells(s, nr, { photo = false, course = null, focus = false } = {}) {
    const title = NM.model.studentName(s);
    const pic = !photo
      ? null
      : s.photo
        ? h('img', { class: 'name-photo', src: s.photo, alt: '' })
        : h('img', { class: 'name-photo name-photo-empty', src: NM.model.PERSON_ICON, alt: '', title: 'Kein Foto – Fotos fügen Sie im Reiter „Sitzplan“ hinzu' });
    // Nur eine Person zeigen (2.41): Name als Knopf; ist eine Person gewählt, entfallen die Kürzel (Nachteilsausgleich, I-Status)
    const chosen = focus ? NM.app.focusPerson() : null;
    const active = !!chosen && chosen === s.id;
    const nameText = h('span', { class: 'name-text' }, nr ? h('span', { class: 'row-nr' }, nr) : null, s.last || '');
    const lastInner = !focus
      ? nameText
      : h('button', { type: 'button', class: 'comp-person name-pick' + (active ? ' is-picked' : ''), 'data-focus-name': s.id, 'aria-pressed': String(active), title: active ? 'Wieder alle zeigen' : 'Nur diese Person zeigen', onclick: () => pickPerson(s.id) }, nameText);
    const first = h('td', { class: 'sticky-col name-cell name-first' + (focus ? ' comp-person-cell' : ''), title }, h('span', { class: 'name-clip' }, h('span', { class: 'name-text' }, s.first || ''), s.iStatus && !chosen ? h('span', { class: 'i-mark', title: 'I-Status' }, 'I') : null, course && !chosen ? ausgleichMarks(s, course) : null));
    if (focus) first.onclick = (e) => (e.target.closest('button') ? null : pickPerson(s.id));
    return [h('td', { class: 'sticky-col name-cell name-last', title }, h('span', { class: 'name-clip' }, pic, lastInner)), first];
  }

  /** Klick auf einen Namen: Person auswählen, derselbe Name noch einmal hebt die Auswahl auf. */
  function pickPerson(sid) {
    const A = NM.app;
    A.setFocusPerson(A.focusPerson() === sid ? null : sid);
  }

  /** Kurzer Text „Für Name gibt es hier keine Einträge.“ für Tabellen, in denen die gewählte Person fehlt. */
  function focusEmpty(s) {
    return h('p', { class: 'muted focus-empty', 'data-focus-empty': '' }, `Für ${NM.model.studentName(s)} gibt es hier keine Einträge.`);
  }

  /** Kennung der gewählten Person (oder null) – für Ansichten, die Klassenwerte ausblenden. */
  const focusId = () => (NM.app && NM.app.focusPerson ? NM.app.focusPerson() : null);

  /** Kürzel der gültigen Nachteilsausgleiche (LRS, DK …) eines Kurseintrags, Maßnahme im Hinweis. */
  function ausgleichMarks(s, course) {
    const P = NM.people;
    return P.ausgleicheFuer(NM.app.db(), s, course).map((a) =>
      h('span', { class: 'na-mark', title: 'Nachteilsausgleich: ' + P.ausgleichName(a) + (a.massnahmen ? ' – ' + a.massnahmen : '') }, P.ausgleichKurz(a))
    );
  }

  // ---------- Sortierbare Tabellen ----------
  // Zustand je Tabellenart in ui.sort[table] = { key, dir } (nur auf diesem Gerät gespeichert).
  // Spalten: { key: { get(s) → Zahl | Text | null, first: 'asc' | 'desc' } }; first = Richtung beim ersten Klick.
  // Leere Werte stehen immer unten, bei Gleichstand bleibt die alphabetische Reihenfolge.

  const NAME_COLS = {
    last: { get: (s) => s.last || '', first: 'asc' },
    first: { get: (s) => s.first || '', first: 'asc' },
  };
  const SORT_DEFAULT = { key: 'last', dir: 'asc' };

  function sorter(table, cols) {
    cols = Object.assign({}, NAME_COLS, cols);
    const ui = NM.app.state.ui;
    ui.sort = ui.sort || {};
    const saved = ui.sort[table];
    // Unbekannte Spalte (z. B. Aufgabe eines anderen Tests) → Standard
    const st = saved && cols[saved.key] ? saved : SORT_DEFAULT;
    const set = (key) => {
      ui.sort[table] = st.key === key ? { key, dir: st.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: cols[key].first };
      NM.app.saveUi();
      NM.app.rerender();
    };
    const ind = (key) => (st.key === key ? (st.dir === 'asc' ? icon('arrow-up') : icon('arrow-down')) : '');
    const empty = (v) => v === null || v === undefined || v === '';

    /** Schülerliste (bereits alphabetisch) nach der gewählten Spalte ordnen. */
    function rows(students) {
      if (st.key === SORT_DEFAULT.key && st.dir === SORT_DEFAULT.dir) return students;
      const vals = new Map(students.map((s) => [s.id, cols[st.key].get(s)]));
      const sign = st.dir === 'desc' ? -1 : 1;
      return students.slice().sort((a, b) => {
        const x = vals.get(a.id);
        const y = vals.get(b.id);
        if (empty(x) || empty(y)) return empty(x) - empty(y);
        return sign * (typeof x === 'string' ? x.localeCompare(y, 'de') : x - y);
      });
    }

    /** Ganzer Spaltenkopf als Sortier-Schaltfläche. */
    function head(key, content, title) {
      return h('button', { class: 'sort-btn' + (st.key === key ? ' active' : ''), title: title || 'Sortieren', 'data-sort-dir': st.key === key ? st.dir : null, onclick: () => set(key) }, content, h('span', { class: 'sort-ind' }, ind(key)));
    }

    /** Kleine Sortier-Schaltfläche für Köpfe, die schon eigene Schaltflächen haben. */
    function toggle(key) {
      return h('button', { class: 'sort-btn sort-toggle' + (st.key === key ? ' active' : ''), title: 'Nach dieser Spalte sortieren', 'aria-label': 'Sortieren', 'data-sort-dir': st.key === key ? st.dir : null, onclick: () => set(key) }, ind(key) || icon('arrows-sort'));
    }

    /** Köpfe der beiden Namensspalten (passend zu nameCells); attrs z. B. { rowspan: 2 }. */
    function nameHeads(attrs) {
      return [
        h('th', Object.assign({ class: 'sticky-col name-last' }, attrs), head('last', 'Name', 'Nach Nachname sortieren')),
        h('th', Object.assign({ class: 'sticky-col name-first' }, attrs), head('first', 'Vorname', 'Nach Vorname sortieren')),
      ];
    }

    return { rows, head, toggle, nameHeads, key: st.key };
  }

  /** Liste von Leistungen eines Typs als auswählbare Karten. */
  function pickerList({ items, currentId, onPick, onAdd, addLabel, sub, extra }) {
    return h(
      'div',
      { class: 'picker' },
      items.map((a) =>
        h(
          'button',
          { class: 'picker-item' + (a.id === currentId ? ' active' : ''), onclick: () => onPick(a.id) },
          h('span', { class: 'picker-name' }, a.name),
          h('span', { class: 'picker-sub' }, sub(a))
        )
      ),
      h('button', { class: 'picker-item picker-add', onclick: onAdd }, addLabel),
      extra || null
    );
  }

  /** Leerer Zustand (Baustein sd-empty): Ring mit Symbol, Überschrift, Text, optional ein Knopf. */
  function emptyState(title, text, button, iconName) {
    return h(
      'div',
      { class: 'empty sd-empty' },
      h('span', { class: 'sd-ring' }, icon(iconName || 'inbox')),
      h('h2', null, title),
      text ? h('p', null, text) : null,
      button || null
    );
  }

  /**
   * Fläche zum Hochladen (Baustein sd-dropzone) um ein vorhandenes Dateifeld. Das Feld bleibt unverändert
   * (Auswahl und Ablegen gehen direkt an den Browser), die App liest die Datei weiter wie bisher.
   */
  function dropzone(input, title, hint) {
    const id = 'dz-' + Math.random().toString(36).slice(2, 8);
    input.setAttribute('aria-labelledby', id);
    const wrap = h(
      'div',
      { class: 'dropzone-wrap' },
      h(
        'div',
        { class: 'sd-dropzone', 'data-sd-dropzone': '' },
        h('span', { class: 'sd-ring' }, icon('upload')),
        h('span', { class: 'sd-dropzone-title', id }, title, ' oder ', h('u', null, 'auswählen')),
        hint ? h('span', { class: 'sd-dropzone-hint' }, hint) : null,
        h('span', { class: 'sd-dropzone-file', 'data-sd-dropzone-file': '', 'aria-live': 'polite' }),
        input
      )
    );
    if (window.SolagioDesign) window.SolagioDesign.einrichten(wrap);
    return wrap;
  }

  const PRINT_GROUPS = [
    ['teacher', 'Für die Lehrkraft'],
    ['students', 'Zum Austeilen'],
  ];

  /**
   * Ein Knopf „Drucken …“ statt vieler Druckknöpfe: öffnet eine Auswahl aller Druckarten.
   * options: [{ id, icon, label, tip, group: 'teacher' | 'students', run }]; null-Einträge werden übersprungen.
   */
  function printButton(title, options) {
    return h('button', { class: 'btn', title: 'Druckart wählen', 'aria-haspopup': 'dialog', 'data-print-menu': '', onclick: () => printMenu(title, options) }, icon('printer'), ' Drucken …');
  }

  async function printMenu(title, options) {
    const list = options.filter(Boolean);
    let close = null;
    const body = h(
      'div',
      { class: 'print-menu' },
      PRINT_GROUPS.map(([group, label]) => {
        const items = list.filter((o) => o.group === group);
        return items.length
          ? h(
              'section',
              null,
              h('h3', null, label),
              items.map((o) =>
                h(
                  'button',
                  { type: 'button', class: 'print-option', title: o.tip, 'data-print': o.id, onclick: () => close(o) },
                  h('span', { class: 'print-option-icon', 'aria-hidden': 'true' }, icon(o.icon)),
                  h('span', null, o.label)
                )
              )
            )
          : null;
      })
    );
    const choice = await modal({
      title,
      body,
      buttons: [{ label: 'Abbrechen', value: null }],
      onOpen: (dlg, done) => {
        close = done;
        const first = dlg.querySelector('.print-option');
        if (first) first.focus();
      },
    });
    if (choice) choice.run();
  }

  function catLabel(cat) {
    return cat === 'ka' ? 'Klassen-/Kursarbeit' : 'Sonstige';
  }

  /** Haken je abschaltbarem Reiter (Einstellungen und „Kurs & Schüler“). isOn(id) → bool, onSet(id, an). */
  // ---------- Module und Vorlagen (seit 2.34, PLANUNG.md AY) ----------

  /** Gruppen und Erklärungen der Module für Anlegen und Einstellungen; Reiter-Namen aus NM.app.TABS. */
  const MODULE_GROUPS = [
    { name: 'Noten', items: [
      ['tests', 'Klassenarbeiten und Tests mit Aufgaben, Punkten und Notenschlüssel'],
      ['epo', 'Mitarbeit, mündliche und sonstige Noten'],
      ['pres', 'Präsentationen nach Kriterien bewerten'],
      ['overview', 'alle Noten eines Kurses, Halbjahres- und Zeugnisnoten'],
      ['competencies', 'Kompetenzen je Aufgabe auswerten, mit Kompetenzbogen'],
    ] },
    { name: 'Unterricht', items: [
      ['draw', 'Personen zufällig aufrufen'],
      ['random', 'Zufall, Timer und weitere Werkzeuge'],
      ['groups', 'Gruppen bilden, auch leistungsgemischt'],
      ['seating', 'Sitzpläne mit Beameransicht'],
    ] },
    { name: 'Anbindungen', items: [
      ['moodle', 'Ergebnisse von Moodle-Tests übernehmen', 'Moodle-Import'],
      ['scripto', 'Trennblätter und Import für die KI-Korrektur mit OrdoScripto', 'OrdoScripto'],
    ] },
  ];

  /**
   * Vorlagen als Kacheln und Haken je Modul (Standard für alle Kurse). onChange zeichnet neu.
   * Schreibt direkt in settings.tabs/settings.modules; Speichern macht der Aufrufer.
   */
  function moduleChooser(settings, onChange) {
    const M = NM.model;
    const cur = M.presetOf(settings);
    const label = (id, own) => own || (NM.app.TABS.find((t) => t.id === id) || {}).label || id;
    return h(
      'div',
      { class: 'module-chooser' },
      h(
        'div',
        { class: 'preset-tiles', role: 'radiogroup', 'aria-label': 'Vorlage' },
        M.PRESETS.map((p) =>
          h(
            'button',
            {
              type: 'button',
              class: 'preset-tile' + (cur === p.id ? ' active' : ''),
              role: 'radio',
              'aria-checked': String(cur === p.id),
              'data-preset': p.id,
              'data-focus-key': 'preset-' + p.id,
              onclick: () => {
                M.applyPreset(settings, p.id);
                onChange();
              },
            },
            h('strong', null, p.name),
            h('span', null, p.text)
          )
        ),
        cur ? null : h('div', { class: 'preset-tile active own', 'data-preset-own': '' }, h('strong', null, 'Eigene Auswahl'), h('span', null, 'angepasst mit den Haken unten'))
      ),
      h(
        'div',
        { class: 'module-groups' },
        MODULE_GROUPS.map((g) =>
          h(
            'fieldset',
            { class: 'module-group' },
            h('legend', null, g.name),
            g.items.map(([id, text, own]) =>
              h(
                'label',
                { class: 'check module-check' },
                h('input', {
                  type: 'checkbox',
                  checked: M.featureOn(settings, id),
                  'data-module': id,
                  'data-focus-key': 'module-' + id,
                  onchange: (e) => {
                    M.setFeature(settings, id, e.target.checked);
                    onChange();
                  },
                }),
                h('span', null, h('strong', null, label(id, own)), h('span', { class: 'muted small' }, text))
              )
            )
          )
        )
      )
    );
  }

  function tabChecks(isOn, onSet, mark = () => null) {
    return h(
      'div',
      { class: 'tab-checks' },
      NM.app.orderedTabs().filter((t) => NM.app.OPTIONAL_TABS.includes(t.id)).map((t) =>
        h(
          'label',
          { class: 'check' },
          h('input', { type: 'checkbox', checked: isOn(t.id), 'data-tab-check': t.id, onchange: (e) => onSet(t.id, e.target.checked) }),
          ' ' + t.label,
          mark(t.id)
        )
      )
    );
  }

  NM.ui = {
    moduleChooser,
    tabChecks,
    halfSwitch,
    segSwitch,
    stufeMark,
    STUFE_LABEL,
    compLine,
    compHeat,
    compRadar,
    compSlots,
    compAxis,
    gradeBadge,
    valueText,
    gradeInput,
    nameCells,
    focusEmpty,
    focusId,
    ausgleichMarks,
    numberInput,
    statusSelect,
    STATUS,
    STATUS_SHORT,
    editAssessmentMeta,
    assessmentHeader,
    sorter,
    pickerList,
    emptyState,
    dropzone,
    catLabel,
    fmtDate,
    printButton,
  };
})((globalThis.NM = globalThis.NM || {}));
