/* OrdoNota – Reiter „Kompetenzen“ (seit 2.11, PLANUNG.md AI 8–11): Person × Kompetenz aus allen Tests mit Kompetenzen
 * (seit 2.38 mit aufklappbaren Teilen, PLANUNG AU-2),
 * Kurszeile (Verteilung je Kompetenz) und Verlauf je Person im Dialog (seit 2.12).
 * Nur Anzeige; die Rechnung steht rein in NM.competencies.evaluate, gespeichert wird nichts. */
(function (NM) {
  'use strict';
  const { h, icon, fmtScore, fmtDate, modal } = NM.util;
  const G = NM.grades;
  const M = NM.model;
  const UI = NM.ui;
  const C = NM.competencies;

  /** Gewählter Zeitraum: ein Halbjahr oder 'Jahr' (Schuljahr, nur bei zwei Halbjahren). */
  function currentPeriod(course) {
    const halves = G.halvesFor(course);
    if (halves.length === 2 && NM.app.state.ui.half[course.id] === 'Jahr') return 'Jahr';
    return NM.app.currentHalf(course);
  }

  const periodLabel = (p) => (p === 'Jahr' ? 'Schuljahr' : p);

  function periodSwitch(course, cur) {
    const halves = G.halvesFor(course);
    const opts = halves.map((x) => ({ id: x, label: x }));
    if (halves.length === 2) opts.push({ id: 'Jahr', label: 'Schuljahr', title: 'Beide Halbjahre zusammen' });
    return UI.segSwitch('Zeitraum', opts, cur, (id) => NM.app.setHalf(course, id), { 'data-comp-period': '' });
  }

  const testsWord = (n) => (n === 1 ? '1 Test' : n + ' Tests');

  function render(view, { course, db }) {
    const cat = C.forCourse(db, course);
    const period = currentPeriod(course);
    const head = h('div', { class: 'view-head' }, h('h1', null, 'Kompetenzen'), periodSwitch(course, period), h('div', { class: 'spacer' }), cat ? h('span', { class: 'muted small' }, 'Katalog: ' + cat.name) : null);
    view.append(head);
    if (!cat) {
      view.appendChild(UI.emptyState('Kein Kompetenzkatalog', 'Wählen Sie unter „Kurs & Schüler“ einen Kompetenzkatalog für den Kurs.', null, 'list-check'));
      return;
    }
    const halves = period === 'Jahr' ? G.halvesFor(course) : [period];
    const students = M.activeStudents(course);
    const ev = C.evaluate(cat, course, halves, students.map((s) => s.id));
    if (!ev.tests || !ev.cols.length) {
      view.appendChild(
        UI.emptyState(
          'Noch keine Kompetenzen im ' + periodLabel(period),
          'Kompetenzen kommen aus den Aufgaben der Tests: im Reiter „Tests“ in der Karte „Kompetenzen“ Haken setzen oder beim Moodle-Import die Begleitdatei mitgeben.',
          null,
          'list-check'
        )
      );
      return;
    }
    head.appendChild(
      UI.printButton('Drucken: Kompetenzen ' + periodLabel(period), [
        { id: 'comp-sheet', icon: 'list-check', label: 'Kompetenzbogen je Person', group: 'students', tip: 'Je Person eine Seite: „Das kannst du schon“ und „Daran arbeitest du weiter“ mit ✓ ◐ ✗, ohne Prozent und Punkte. Zeitraum wie oben gewählt.', run: () => sheetPrint(course, cat, halves, period, students) },
      ])
    );
    view.appendChild(gridCard(course, cat, ev, students, period));
  }

  /** Dialog: Kompetenzbogen für alle oder eine Person (nur Personen mit Punkten im Zeitraum). */
  async function sheetPrint(course, cat, halves, period, students) {
    const withData = students.filter((s) => C.history(cat, course, halves, s.id).length);
    if (!withData.length) return NM.util.toast('Noch keine Punkte zum Drucken.', 'error');
    const who = h('select', { class: 'input', 'data-comp-sheet-who': '' }, h('option', { value: '' }, `Alle (${withData.length}, je eine Seite)`), withData.map((s) => h('option', { value: s.id }, M.studentName(s))));
    // 2.24 (PLANUNG AR 8): Erklärtexte aus dem Katalog, standardmäßig an
    const texts = h('input', { type: 'checkbox', checked: true, 'data-comp-sheet-texts': '' });
    // 2.28 (PLANUNG AT-3): kleines Netz mit dem Zeitraum und dem Zeitraum davor, standardmäßig aus
    const net = h('input', { type: 'checkbox', 'data-comp-sheet-net': '' });
    const v = await modal({
      title: 'Kompetenzbogen drucken',
      body: h(
        'div',
        null,
        h('label', { class: 'field' }, h('span', null, 'Wer'), who),
        h('label', { class: 'check' }, texts, ' Erklärtexte (Darum geht es, So kommst du weiter, Aufgaben im letzten Test)'),
        h('label', { class: 'check' }, net, ' mit Netzdiagramm (Stand jetzt und davor, ab drei Kompetenzen)'),
        h('p', { class: 'muted small' }, 'Zeitraum: ' + periodLabel(period) + '. Nur ✓ sicher, ◐ teilweise und ✗ noch nicht, ohne Prozent und Punkte. Die Erklärtexte stehen im Katalog (Einstellungen → Kompetenzkataloge).')
      ),
      buttons: [
        { label: 'Abbrechen', value: null },
        { label: [icon('printer'), ' Drucken'], value: 'ok', kind: 'primary' },
      ],
    });
    if (v !== 'ok') return;
    NM.print.competencySheet(course, cat, halves, { sid: who.value || null, half: period === 'Jahr' ? null : period, texts: texts.checked, net: net.checked });
  }

  /** Aufgeklappte Kompetenzen im Raster (Katalog|Kennung), nur bis zum Neuladen (seit 2.38, PLANUNG AU-2). */
  const teilOpen = new Set();

  /**
   * Zustand „Teile aufgeklappt“ für Heatmap im Verlauf und im Personenregister (seit 2.39, PLANUNG AU-3), geteilt mit dem
   * Raster. toggle(entry, btn) schaltet um, ruft rerender und setzt den Fokus auf den neu gezeichneten Knopf.
   */
  function teilState(cat, rerender) {
    const key = (e) => `${cat.id}|${e.id}`;
    return {
      isOpen: (e) => teilOpen.has(key(e)),
      toggle: (e, btn) => {
        if (teilOpen.has(key(e))) teilOpen.delete(key(e));
        else teilOpen.add(key(e));
        const root = (btn && btn.closest('dialog, [data-people-comp-cat]')) || document;
        rerender();
        const again = root.querySelector(`[data-hist-expand="${e.id}"]`) || document.querySelector(`[data-hist-expand="${e.id}"]`);
        if (again) again.focus();
      },
    };
  }

  function gridCard(course, cat, ev, students, period) {
    const openKey = (kid) => `${cat.id}|${kid}`;
    const teileOf = (e) => ev.teile.get(e.id) || [];
    const isOpen = (e) => teileOf(e).length > 0 && teilOpen.has(openKey(e.id));
    // Spalten: jede Kompetenz, aufgeklappt mit ihren Teilen rechts daneben (nur Teile mit Aufgaben im Zeitraum)
    const cols = ev.cols.flatMap((e) => (isOpen(e) ? [e, ...teileOf(e)] : [e]));
    const bereiche = cat.bereiche.map((b) => ({ b, cols: cols.filter((e) => e.bereich === b.id) })).filter((x) => x.cols.length);
    // Sortieren auch nach zugeklappten Teilen, damit die Wahl beim Zuklappen nicht verloren geht
    const sortable = ev.cols.flatMap((e) => [e, ...teileOf(e)]);
    const sort = UI.sorter('comp', Object.fromEntries(sortable.map((e) => ['k:' + e.id, { get: (s) => (ev.cell(s.id, e.id) || {}).pct, first: 'asc' }])));
    const focusSid = UI.focusId();
    const focusS = focusSid ? students.find((x) => x.id === focusSid) || null : null;
    const rows = sort.rows(focusS ? [focusS] : focusSid ? [] : students);
    const first = new Set(bereiche.map((x) => x.cols[0].id));
    const lastTeil = new Set(ev.cols.filter(isOpen).map((e) => teileOf(e).at(-1).id));
    const colClass = (e) =>
      'comp-col' +
      (first.has(e.id) ? ' comp-first' : '') +
      (e.hidden ? ' comp-hidden' : '') +
      (e.level === 'teil' ? ' comp-teil' : '') +
      (lastTeil.has(e.id) ? ' comp-teil-last' : '') +
      (e.level === 'komp' && isOpen(e) ? ' comp-open' : '');
    const label = (e) => `${e.id} ${e.name}${e.level === 'teil' ? ' (Teil von ' + e.parent + ')' : ''}`;
    const fewText = (e) => (e.level === 'teil' ? 'wenig Daten (unter 2 Aufgaben oder unter 3 möglichen Punkten)' : 'wenig Daten (unter 3 möglichen Punkten)');

    /** Knopf zum Auf- und Zuklappen der Teile (wie in der Testkarte, AU-1). */
    const expandBtn = (e) => {
      const n = teileOf(e).length;
      const open = isOpen(e);
      return h(
        'button',
        {
          type: 'button',
          class: 'comp-expand',
          'aria-expanded': String(open),
          'aria-label': `${e.id} ${e.name}: ${n} ${n === 1 ? 'Teil' : 'Teile'} ${open ? 'zuklappen' : 'aufklappen'}`,
          title: `${n === 1 ? 'Teil' : 'Teile'} ${open ? 'zuklappen' : 'zeigen'}`,
          'data-comp-expand': e.id,
          'data-focus-key': `comp-grid-expand-${e.id}`,
          onclick: () => {
            if (open) teilOpen.delete(openKey(e.id));
            else teilOpen.add(openKey(e.id));
            NM.app.rerender();
          },
        },
        icon(open ? 'chevron-down' : 'chevron-right'),
        h('span', { class: 'comp-expand-n' }, String(n))
      );
    };
    const headOf = (e) => {
      const btn = sort.head('k:' + e.id, C.short(e.id), `${label(e)} – sortieren`);
      return teileOf(e).length ? h('span', { class: 'comp-head-pair' }, btn, expandBtn(e)) : btn;
    };

    const head1 = h(
      'tr',
      { class: 'group-row' },
      sort.nameHeads({ rowspan: 2 }),
      bereiche.map((x) => h('th', { class: 'group comp-first', colspan: x.cols.length, scope: 'colgroup' }, x.b.name))
    );
    const head2 = h(
      'tr',
      null,
      cols.map((e) => h('th', { class: colClass(e), scope: 'col', title: `${label(e)}${e.hidden ? ' (ausgeblendet)' : ''}`, 'data-comp-col': e.id }, headOf(e)))
    );

    const cell = (s, e) => {
      const c = ev.cell(s.id, e.id);
      if (!c) return h('td', { class: colClass(e) + ' comp-cell comp-empty', title: `${e.id}: keine Punkte im Zeitraum`, 'data-comp-cell': e.id }, h('span', { class: 'muted' }, '–'));
      const tip = `${label(e)}: ${fmtScore(c.got)} von ${fmtScore(c.max)} Punkten aus ${testsWord(c.tests)} · ${UI.STUFE_LABEL[c.stufe]}` + (c.few ? ' · ' + fewText(e) : '');
      return h(
        'td',
        { class: colClass(e) + ' comp-cell st-' + c.stufe + (c.few ? ' comp-few-data' : ''), title: tip, 'data-comp-cell': e.id, 'data-stufe': c.stufe },
        h('span', { class: 'comp-val' }, UI.stufeMark(c.stufe), h('span', { class: 'comp-pct' }, String(c.pct)), c.few ? h('span', { class: 'comp-few-dot', 'aria-hidden': 'true' }) : null),
        h('span', { class: 'sd-visually-hidden' }, ` %, ${UI.STUFE_LABEL[c.stufe]}${c.few ? ', wenig Daten' : ''}`)
      );
    };

    // Name zeigt nur diese Person (wie in den anderen Reitern); der Verlauf (Dialog mit ‹ › in der Reihenfolge der Tabelle)
    // öffnet über das kleine Symbol hinter dem Vornamen
    const nameCells = (s, ri) => {
      const [last, first] = UI.nameCells(s, ri + 1, { course, focus: true });
      const open = () => historyDialog(course, cat, period, rows, ri);
      const btn = h(
        'button',
        { type: 'button', class: 'comp-history-btn', 'data-comp-person': s.id, 'aria-label': 'Verlauf von ' + M.studentName(s) + ' zeigen', title: 'Verlauf von ' + M.studentName(s) + ' zeigen', onclick: open },
        icon('chart-bar')
      );
      first.querySelector('.name-clip').appendChild(btn);
      return [last, first];
    };
    const body = rows.map((s, ri) => h('tr', { 'data-student': s.id }, nameCells(s, ri), cols.map((e) => cell(s, e))));
    // Kurszeile: Verteilung je Kompetenz, nur Personen mit Punkten (ohne Namen)
    const distCell = (e) => {
      const d = ev.dist(e.id);
      if (!d.n) return h('td', { class: colClass(e) + ' comp-dist', 'data-comp-dist': e.id }, h('span', { class: 'muted' }, '–'));
      const pc = (k) => Math.round((d[k] / d.n) * 100);
      const text = `${d.sicher} sicher, ${d.teilweise} teilweise, ${d.noch} noch nicht (von ${d.n})`;
      const seg = (k) => (d[k] ? h('span', { class: 'comp-dist-seg st-' + k, style: `flex-grow: ${d[k]}` }) : null);
      return h(
        'td',
        { class: colClass(e) + ' comp-dist', title: `${e.id}: ${text} · ${pc('sicher')} % / ${pc('teilweise')} % / ${pc('noch')} %`, 'data-comp-dist': e.id },
        h('span', { class: 'comp-dist-bar', 'aria-hidden': 'true' }, seg('sicher'), seg('teilweise'), seg('noch')),
        h('span', { class: 'comp-dist-num', 'aria-hidden': 'true' }, h('span', { class: 'st-sicher' }, d.sicher), h('span', { class: 'st-teilweise' }, d.teilweise), h('span', { class: 'st-noch' }, d.noch)),
        h('span', { class: 'sd-visually-hidden' }, text)
      );
    };
    const foot = h('tr', { class: 'comp-dist-row', 'data-comp-dist-row': '' }, h('th', { class: 'sticky-col name-cell', colspan: 2, scope: 'row', title: 'Personen je Stufe: sicher, teilweise, noch nicht' }, 'Kurs'), cols.map(distCell));
    const st = Object.assign({}, C.STUFEN, cat.stufen || {});
    const legendItem = (stufe, text) => h('span', { class: 'comp-legend-item st-' + stufe }, UI.stufeMark(stufe), ' ' + text);

    return h(
      'div',
      { class: 'card', 'data-comp-grid': '' },
      h('div', { class: 'card-head' }, h('h2', null, periodLabel(period)), h('span', { class: 'muted small' }, `Punkte aus ${testsWord(ev.tests)} mit Kompetenzen, Prozent = erreicht ÷ möglich`)),
      focusSid && !rows.length
        ? UI.focusEmpty(course.students.find((x) => x.id === focusSid))
        : students.length === 0
        ? h('p', { class: 'muted' }, 'Bitte zuerst im Reiter „Kurs & Schüler“ Namen eintragen.')
        : h('div', { class: 'table-wrap', 'data-scroll-key': 'comp-' + period }, h('table', { class: 'table grid-table comp-grid' }, h('thead', null, head1, head2), h('tbody', null, body), focusSid ? null : h('tfoot', null, foot))),
      h(
        'p',
        { class: 'comp-legend small' },
        legendItem('sicher', `sicher ab ${st.sicher} %`),
        legendItem('teilweise', `teilweise ab ${st.teilweise} %`),
        legendItem('noch', `noch nicht unter ${st.teilweise} %`),
        h('span', { class: 'comp-legend-item' }, h('span', { class: 'comp-few-dot', 'aria-hidden': 'true' }), ev.teile.size ? ' wenig Daten (unter 3 möglichen Punkten, bei Teilen auch unter 2 Aufgaben)' : ' wenig Daten (unter 3 möglichen Punkten)'),
        h('span', { class: 'comp-legend-item muted' }, '– keine Punkte im Zeitraum'),
        h('span', { class: 'comp-legend-item muted' }, 'Name anklicken: nur diese Person zeigen · ', icon('chart-bar'), ' Verlauf'),
        ev.teile.size ? h('span', { class: 'comp-legend-item muted' }, icon('chevron-right'), ' Teile einer Kompetenz zeigen') : null
      ),
      ev.missing.length
        ? h('p', { class: 'muted small', 'data-comp-missing': '' }, 'Noch in keinem Test: ', ev.missing.map((e, i) => [i ? ', ' : '', h('abbr', { title: e.name }, e.id)]))
        : null,
      h('p', { class: 'muted small' }, 'Gezählt werden alle Tests mit Kompetenzen, auch nicht gewertete. Bei einem Nachschreibtermin zählen dessen Punkte; „fehlt“ und Täuschung zählen nicht. ' + (focusSid ? '' : 'Die Zeile „Kurs“ zählt je Kompetenz, wie viele Personen sicher, teilweise oder noch nicht sind. ') + 'Stufengrenzen: Einstellungen → Kompetenzkataloge.')
    );
  }

  // ---------- Verlauf je Person (seit 2.12) ----------

  /** Gewählte Ansicht des Verlaufs („line“ | „heat“ seit 2.26 | „net“ seit 2.27); gilt für Dialog und Personenregister, nur auf dem Gerät. */
  const histView = () => (['heat', 'net'].includes(NM.app.state.ui.compHistView) ? NM.app.state.ui.compHistView : 'line');

  /** Umschalter „Linien | Heatmap | Netz“; onPick nach dem Merken der Wahl. */
  function viewSwitch(onPick) {
    const sw = UI.segSwitch(
      'Ansicht des Verlaufs',
      [
        { id: 'line', label: 'Linien', title: 'Je Kompetenz eine Linie mit Prozent je Test' },
        { id: 'heat', label: 'Heatmap', title: 'Je Kompetenz und Test eine Zelle mit Zeichen und Prozent' },
        { id: 'net', label: 'Netz', title: 'Je Kompetenz eine Achse, je Halbjahr der Stand (höchstens drei Halbjahre)' },
      ],
      histView(),
      (id) => {
        NM.app.state.ui.compHistView = id;
        NM.app.saveUi();
        for (const b of sw.querySelectorAll('.seg')) (b.classList.toggle('active', b.dataset.seg === id), b.setAttribute('aria-pressed', String(b.dataset.seg === id)));
        onPick(id);
      },
      { 'data-hist-views': '' }
    );
    return sw;
  }

  /**
   * Tabelle „Kompetenz | Verlauf | Stand“ (auch im Personenregister, dort mit stand = Zellen je Schuljahr).
   * Alle Zeilen teilen eine Zeitachse; die Daten stehen einmal im Kopf. view „heat“: Heatmap (UI.compHeat).
   */
  function historyTable(cat, rows, standHeads, { courseLabel = null, stand = null, yearOrder = null, view = 'line', onTeile = null } = {}) {
    const slots = UI.compSlots(rows, yearOrder);
    const standOf = (r) => (stand ? stand(r) : standCell(r.total, 'data-hist-total'));
    if (view === 'heat') return UI.compHeat(cat, rows, { slots, standHeads, stand: standOf, courseLabel, teile: onTeile ? teilState(cat, onTeile) : null });
    const body = rows.map((r) =>
      h(
        'tr',
        { 'data-hist-komp': r.entry.id },
        h('td', { class: 'comp-hist-name' }, h('span', { class: 'comp-hist-id' }, r.entry.id), ' ', r.entry.name),
        h('td', { class: 'comp-hist-line' }, UI.compLine(cat, r.points, { slots, courseLabel })),
        standOf(r)
      )
    );
    return h(
      'div',
      { class: 'table-wrap' },
      h(
        'table',
        { class: 'table compact comp-hist' },
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Kompetenz'), h('th', { scope: 'col', class: 'comp-hist-axis' }, h('span', null, 'Prozent je Test'), UI.compAxis(slots)), standHeads)),
        h('tbody', null, body)
      )
    );
  }

  /** Zelle mit Stand: Zeichen, Prozent, Anzahl Tests (wie im Raster); ohne Punkte „–“. */
  function standCell(c, attr, { tests = true } = {}) {
    if (!c) return h('td', { class: 'comp-hist-stand', [attr]: '' }, h('span', { class: 'muted' }, '–'));
    return h(
      'td',
      { class: 'comp-hist-stand st-' + c.stufe + (c.few ? ' comp-few-data' : ''), [attr]: c.stufe, title: `${fmtScore(c.got)} von ${fmtScore(c.max)} Punkten · ${UI.STUFE_LABEL[c.stufe]}${c.few ? ' · wenig Daten' : ''}` },
      h('span', { class: 'comp-val' }, UI.stufeMark(c.stufe), h('span', { class: 'comp-pct' }, c.pct + ' %'), c.few ? h('span', { class: 'comp-few-dot', 'aria-hidden': 'true' }) : null),
      h('span', { class: 'sd-visually-hidden' }, ', ' + UI.STUFE_LABEL[c.stufe] + (c.few ? ', wenig Daten' : '')),
      tests && c.tests ? h('span', { class: 'muted small' }, ' · ' + testsWord(c.tests)) : null
    );
  }

  /** Halbjahre des Kurses bis zum gewählten Zeitraum (für das Netz): HJ1 → [HJ1], HJ2 und Schuljahr → [HJ1, HJ2]. */
  function halvesUpTo(course, period) {
    const all = G.halvesFor(course);
    const k = period === 'Jahr' ? all.length - 1 : all.indexOf(period);
    return all.slice(0, k < 0 ? all.length : k + 1);
  }

  function historyBody(course, cat, period, s, onTeile = null) {
    if (histView() === 'net') {
      const data = C.radarSeries(cat, course, s.id, halvesUpTo(course, period));
      if (!data.series.length) return h('p', { class: 'muted', 'data-hist-empty': '' }, 'Noch keine Punkte im ' + periodLabel(period) + '.');
      return UI.compRadar(cat, data);
    }
    const halves = period === 'Jahr' ? G.halvesFor(course) : [period];
    const rows = C.history(cat, course, halves, s.id);
    if (!rows.length) return h('p', { class: 'muted', 'data-hist-empty': '' }, 'Noch keine Punkte im ' + periodLabel(period) + '.');
    return historyTable(cat, rows, h('th', { scope: 'col' }, 'Stand ' + periodLabel(period)), { view: histView(), onTeile });
  }

  /** Dialog „Verlauf: Name“ mit ‹ › (und Pfeiltasten) durch die Personen in der Reihenfolge der Tabelle. */
  function historyDialog(course, cat, period, students, start) {
    let i = start;
    const pos = h('span', { class: 'muted small comp-hist-pos', 'aria-live': 'polite' });
    const prev = h('button', { type: 'button', class: 'btn btn-sm', 'data-hist-prev': '', 'aria-label': 'Vorige Person' }, icon('chevron-left'));
    const next = h('button', { type: 'button', class: 'btn btn-sm', 'data-hist-next': '', 'aria-label': 'Nächste Person' }, icon('chevron-right'));
    const content = h('div', { class: 'comp-hist-content' });
    let dlgEl = null;
    const views = h('div', { class: 'comp-hist-views' }, viewSwitch(() => show()));
    const body = h('div', { class: 'comp-hist-wrap', 'data-comp-hist': '' }, h('div', { class: 'comp-hist-nav' }, prev, pos, next, views), content);
    let titleEl = null;
    const show = () => {
      const s = students[i];
      if (titleEl) titleEl.textContent = 'Verlauf: ' + M.studentName(s);
      pos.textContent = `${i + 1} / ${students.length}`;
      prev.disabled = i === 0;
      next.disabled = i === students.length - 1;
      content.replaceChildren(historyBody(course, cat, period, s, show));
      if (dlgEl) dlgEl.classList.toggle('comp-hist-heat', histView() === 'heat');
    };
    const go = (d) => {
      const j = i + d;
      if (j < 0 || j >= students.length) return;
      i = j;
      show();
    };
    prev.onclick = () => go(-1);
    next.onclick = () => go(1);
    show();
    const before = teilOpen.size + [...teilOpen].join();
    const res = modal({
      title: 'Verlauf: ' + M.studentName(students[i]),
      wide: true,
      body,
      buttons: [{ label: 'Schließen', value: true, kind: 'primary' }],
      onOpen: (dlg) => {
        titleEl = dlg.querySelector('h2');
        dlgEl = dlg;
        dlg.classList.add('comp-hist-dialog');
        dlg.classList.toggle('comp-hist-heat', histView() === 'heat');
        dlg.addEventListener('keydown', (e) => {
          if (e.target.closest('input, select, textarea')) return;
          if (e.key === 'ArrowLeft') (e.preventDefault(), go(-1));
          if (e.key === 'ArrowRight') (e.preventDefault(), go(1));
        });
      },
    });
    // Beim Schließen das Raster mit dem Zustand der Teile angleichen
    return res.then((v) => {
      if (before !== teilOpen.size + [...teilOpen].join()) NM.app.rerender();
      return v;
    });
  }

  NM.views = NM.views || {};
  NM.views.competencies = { render, currentPeriod, historyTable, standCell, viewSwitch, histView, teilState };
})(window.NM = window.NM || {});
