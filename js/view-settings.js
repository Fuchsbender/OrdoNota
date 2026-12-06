/* OrdoNota – Reiter „Einstellungen“. */
(function (NM) {
  'use strict';
  const { h, icon, toast, modal, confirmDialog, parseNum, promptDialog, pickFile, download, clear } = NM.util;
  const S = NM.storage;

  function render(view, { db }) {
    view.append(
      h('div', { class: 'view-head' }, h('h1', null, 'Einstellungen')),
      h('div', { class: 'masonry' }, securityCard(db), defaultsCard(db), epoCard(db), competencyCard(db), printCard(db), storageCard(db), yearsCard(db), tabsCard(db), displayCard(db), pomodoroCard(db), infoCard())
    );
  }

  /** Ergebnis von NM.model.check als Dialog; ändert nichts an der Datenbank. */
  function checkDialog(db) {
    const res = NM.model.check(db);
    const err = res.filter((p) => p.level === 'fehler');
    const info = res.filter((p) => p.level !== 'fehler');
    const list = (items) => h('ul', { class: 'check-list' }, items.map((p) => h('li', null, h('strong', null, p.where), ': ', p.text)));
    return modal({
      title: 'Datenbank prüfen',
      wide: res.length > 0,
      body: h(
        'div',
        null,
        h('p', null, `Datenbank gespeichert mit Version ${db.savedWith || '?'}, geöffnet mit Version ${NM.model.APP_VERSION} (Datenformat ${NM.model.SCHEMA}).`),
        err.length
          ? [h('p', { class: 'error' }, `${err.length} Problem(e), die Rechnung oder Anzeige stören können:`), list(err)]
          : h('p', { class: 'notice' }, '✓ Keine Probleme gefunden. Alle Kurse, Leistungen und Noten sind lesbar.'),
        info.length ? [h('p', { class: 'muted' }, `${info.length} Hinweis(e) zu übrig gebliebenen Einträgen (stören nicht, z. B. Punkte gelöschter Personen):`), list(info)] : null,
        err.length ? h('p', { class: 'muted small' }, 'Die Prüfung ändert nichts. Bei Problemen hilft oft eine Sicherung von vor dem Update (Sicherung wiederherstellen).') : null
      ),
    });
  }

  function numField(label, value, onSet, { min, max, step = 1, hint } = {}) {
    return h(
      'label',
      { class: 'field' },
      h('span', null, label),
      h('input', {
        class: 'input',
        type: 'number',
        min,
        max,
        step,
        value,
        onchange: (e) => {
          const v = parseNum(e.target.value);
          if (v === null || v === undefined || (min !== undefined && v < min) || (max !== undefined && v > max)) {
            return toast(`Bitte einen Wert zwischen ${min} und ${max} eingeben.`, 'error');
          }
          onSet(v);
          NM.app.commit();
        },
      }),
      hint ? h('small', { class: 'muted' }, hint) : null
    );
  }

  function securityCard(db) {
    const st = NM.app.state;
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Sicherheit'),
      h(
        'div',
        { class: 'inline wrap' },
        h('button', { class: 'btn', onclick: changePassword }, 'Passwort ändern …'),
        h(
          'button',
          {
            class: 'btn',
            onclick: async () => {
              if (!(await confirmDialog('Neuer Wiederherstellungsschlüssel', 'Der bisherige Wiederherstellungsschlüssel wird ungültig. Fortfahren?', { okLabel: 'Neu erzeugen' }))) return;
              const key = NM.crypto.makeRecoveryKey();
              await st.vault.setRecoveryKey(key);
              await NM.app.saveNow();
              await NM.app.showRecoveryKey(key, true);
            },
          },
          'Neuen Wiederherstellungsschlüssel erzeugen …'
        )
      ),
      h(
        'div',
        { class: 'form-grid' },
        numField('Automatisch sperren nach (Minuten ohne Aktivität, 0 = nie)', db.settings.autoLockMin, (v) => (db.settings.autoLockMin = v), { min: 0, max: 240 })
      ),
      h('p', { class: 'muted small' }, 'Nach dem Ruhezustand (z. B. Notebook zugeklappt) sperrt die App immer, auch bei 0.'),
      h('p', { class: 'muted small' }, 'Verschlüsselung: AES-256-GCM, Schlüssel aus dem Passwort per PBKDF2-SHA256 (600 000 Runden). Ohne Passwort oder Wiederherstellungsschlüssel lassen sich die Daten nicht entschlüsseln – auch nicht von Synology.')
    );
  }

  async function changePassword() {
    const st = NM.app.state;
    const old = h('input', { type: 'password', class: 'input', autocomplete: 'current-password' });
    const pw1 = h('input', { type: 'password', class: 'input', autocomplete: 'new-password' });
    const pw2 = h('input', { type: 'password', class: 'input', autocomplete: 'new-password' });
    const v = await modal({
      title: 'Passwort ändern',
      body: h(
        'div',
        null,
        h('label', { class: 'field' }, h('span', null, 'Aktuelles Passwort'), old),
        h('label', { class: 'field' }, h('span', null, 'Neues Passwort (mind. 8 Zeichen)'), pw1),
        h('label', { class: 'field' }, h('span', null, 'Neues Passwort wiederholen'), pw2)
      ),
      buttons: [
        { label: 'Abbrechen', value: null },
        {
          label: 'Ändern',
          value: 'ok',
          kind: 'primary',
          validate: () => {
            if (pw1.value.length < 8) return toast('Das Passwort muss mindestens 8 Zeichen lang sein.', 'error'), false;
            if (pw1.value !== pw2.value) return toast('Die Passwörter stimmen nicht überein.', 'error'), false;
            return true;
          },
        },
      ],
    });
    if (v !== 'ok') return;
    if (!(await st.vault.verifyPassword(st.vault.header, old.value))) return toast('Das aktuelle Passwort ist falsch.', 'error');
    await st.vault.setPassword(pw1.value);
    await NM.app.saveNow();
    toast('Passwort geändert.', 'success');
  }

  function defaultsCard(db) {
    const s = db.settings;
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Standardwerte für neue Tests'),
      h(
        'div',
        { class: 'form-grid' },
        numField('LIMIT Sek I: 4- ab … %', s.limitSek1, (v) => (s.limitSek1 = v), { min: 20, max: 80, hint: 'Gleichmäßige Abstände bis zur 1; 5- bei der Hälfte' }),
        numField('LIMIT MSS: 04 Punkte ab … %', s.limitMss, (v) => (s.limitMss = v), { min: 20, max: 80, hint: 'Wie Excel-Vorlage; 01 Punkt bei der Hälfte' }),
        h(
          'label',
          { class: 'field' },
          h('span', null, 'Punkte-Genauigkeit'),
          h(
            'select',
            {
              class: 'input',
              onchange: (e) => {
                s.precision = Number(e.target.value);
                NM.app.commit();
              },
            },
            [
              [1, 'Ganze Punkte'],
              [0.5, 'Halbe Punkte'],
              [0.1, 'Zehntel'],
            ].map(([v, l]) => h('option', { value: v, selected: Number(s.precision) === v }, l))
          )
        ),
        h(
          'label',
          { class: 'field' },
          h('span', null, 'Bereich'),
          h(
            'select',
            {
              class: 'input',
              onchange: (e) => {
                s.testCat = e.target.value === 'ka' ? 'ka' : 'other';
                NM.app.commit();
              },
            },
            h('option', { value: 'other', selected: s.testCat !== 'ka' }, 'Sonstige (z. B. HÜ)'),
            h('option', { value: 'ka', selected: s.testCat === 'ka' }, 'Klassen-/Kursarbeit')
          )
        )
      ),
      h('p', { class: 'muted small' }, 'Bestehende Tests behalten ihre Werte; jeder Test lässt sich einzeln anpassen.')
    );
  }

  // ---------- EPO-Umrechnung (seit 2.8) ----------

  const LEVEL_NAME = { sek1: 'Sek I', mss: 'MSS' };

  function epoCard(db) {
    const s = db.settings;
    const G = NM.grades;
    const pick = (level) =>
      h(
        'label',
        { class: 'field' },
        h('span', null, `Neue Blöcke ${LEVEL_NAME[level]}`),
        h(
          'select',
          {
            class: 'input',
            'data-epo-default': level,
            onchange: (e) => {
              s.epoDefault[level] = e.target.value;
              NM.app.commit();
            },
          },
          G.epoPresetList(s, level, level === 'mss' ? s.limitMss : s.limitSek1).map((x) => h('option', { value: x.id, selected: x.id === G.epoStandardPreset(s, level, 50).id }, x.own ? `${x.name} (eigene)` : x.name))
        )
      );
    const rename = async (x) => {
      const name = ((await promptDialog('Vorlage umbenennen', 'Neuer Name:', x.name)) || '').trim();
      if (!name) return;
      x.name = name;
      NM.app.commit();
    };
    const remove = async (x) => {
      if (!(await confirmDialog('Vorlage löschen', `„${x.name}“ löschen? EPO-Blöcke, die danach rechnen, behalten ihre Werte und zeigen dann „angepasst“.`, { okLabel: 'Löschen', danger: true }))) return;
      s.epoPresets = s.epoPresets.filter((y) => y !== x);
      for (const lvl of ['sek1', 'mss']) if (s.epoDefault[lvl] === x.id) s.epoDefault[lvl] = G.EPO_STANDARD_PRESET;
      NM.app.commit();
    };
    const own = s.epoPresets;
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'EPO-Umrechnung'),
      h('p', { class: 'muted small' }, 'Vorlage für neue EPO-Blöcke. „0 = befriedigend“: Wer immer 0 hat, bekommt eine 3 (08 Punkte), immer + eine 2, immer - eine 4.'),
      h('div', { class: 'form-grid' }, pick('sek1'), pick('mss')),
      h('h3', null, 'Eigene Vorlagen'),
      own.length
        ? h(
            'ul',
            { class: 'epo-preset-list' },
            own.map((x) =>
              h(
                'li',
                { 'data-epo-own': x.id },
                h('span', { class: 'grow' }, x.name),
                h('span', { class: 'muted small' }, LEVEL_NAME[x.level]),
                h('button', { class: 'icon-btn', 'aria-label': 'Umbenennen: ' + x.name, title: 'Umbenennen', onclick: () => rename(x) }, icon('pencil')),
                h('button', { class: 'icon-btn', 'aria-label': 'Löschen: ' + x.name, title: 'Löschen', onclick: () => remove(x) }, icon('trash'))
              )
            )
          )
        : h('p', { class: 'muted small' }, 'Noch keine. Eine eigene Vorlage entsteht im EPO-Block unter „Einstellungen dieses EPO-Blocks“ mit „Als Vorlage speichern“.'),
      h('p', { class: 'muted small' }, 'Bestehende Blöcke behalten ihre Werte; jeder Block lässt sich einzeln umstellen.')
    );
  }

  // ---------- Kompetenzkataloge (seit 2.9, PLANUNG.md AI) ----------

  function competencyCard(db) {
    const C = NM.competencies;
    const cats = C.catalogs(db);
    const count = (cat) => C.entries(cat).filter((e) => e.level === 'komp' && !e.hidden).length;
    const fromTemplate = h(
      'select',
      {
        class: 'input input-sm',
        'aria-label': 'Katalog aus Vorlage anlegen',
        'data-comp-template': '',
        onchange: (e) => {
          const key = e.target.value;
          if (!key) return;
          const cat = C.addFromTemplate(db, key);
          NM.app.commit();
          toast(`Katalog „${cat.name}“ angelegt. Wählen Sie ihn in den Kursdaten eines Kurses.`, 'success', 5000);
        },
      },
      h('option', { value: '', selected: true }, 'Aus Vorlage …'),
      C.TEMPLATES.map((t) => h('option', { value: t.key }, t.label))
    );
    const importFile = async () => {
      const file = await pickFile('.json,application/json');
      if (!file) return;
      let cat;
      try {
        cat = C.parseImport(await file.text());
      } catch (e) {
        return toast(e.message, 'error', 8000);
      }
      let mode = 'new';
      const old = C.byId(db, cat.id);
      if (old) {
        const v = await modal({
          title: 'Katalog importieren',
          body: h('p', null, `Den Katalog „${old.name}“ (Kennung ${old.id}, Version ${old.version}) gibt es schon. Die Datei hat Version ${cat.version}.`),
          buttons: [
            { label: 'Abbrechen', value: null },
            { label: 'Als neuen Katalog', value: 'new' },
            { label: 'Ersetzen', value: 'replace', kind: 'primary' },
          ],
        });
        if (!v) return;
        mode = v;
      }
      const res = C.applyImport(db, cat, mode);
      if (res.missing.length) return toast(`Nicht ersetzt: In der Datei fehlen Kennungen, die an Aufgaben vergeben sind (${res.missing.join(', ')}). Importieren Sie die Datei als neuen Katalog.`, 'error', 10000);
      NM.app.commit();
      toast(mode === 'replace' ? `Katalog „${res.cat.name}“ ersetzt.` : `Katalog „${res.cat.name}“ importiert.`, 'success');
    };
    const remove = async (cat) => {
      const used = C.coursesUsing(db, cat.id);
      if (used.length) return toast(`„${cat.name}“ wird noch verwendet: ${used.map((c) => NM.model.courseTitle(c)).join(', ')}. Wählen Sie dort zuerst einen anderen Katalog.`, 'error', 8000);
      if (!(await confirmDialog('Katalog löschen', `„${cat.name}“ löschen? Exportieren Sie ihn vorher, wenn Sie ihn noch brauchen.`, { okLabel: 'Löschen', danger: true }))) return;
      C.removeCatalog(db, cat.id);
      NM.app.commit();
    };
    return h(
      'div',
      { class: 'card', 'data-comp-catalogs': '' },
      h('h2', null, 'Kompetenzkataloge'),
      h('p', { class: 'muted small' }, 'Aus dem Katalog eines Kurses wählen Sie in den Tests die Kompetenzen je Aufgabe. Den Katalog legen Sie in den Kursdaten fest.'),
      // 2.21 (PLANUNG.md AQ-1): kurze Erklärung, wie Katalog, Aufgaben und Auswertung zusammenhängen
      h(
        'details',
        { class: 'comp-howto', 'data-comp-howto': '' },
        h('summary', null, 'So hängt es zusammen'),
        h(
          'ol',
          { class: 'small' },
          h('li', null, 'Ein Katalog hier enthält die Kompetenzen eines Fachs, z. B. die Bildungsstandards Mathematik.'),
          h('li', null, 'In den Kursdaten wählen Sie den Katalog des Kurses. Erst dann erscheinen der Reiter „Kompetenzen“ und in jedem Test die Karte „Kompetenzen“.'),
          h('li', null, 'In der Karte „Kompetenzen“ eines Tests haken Sie je Aufgabe an, welche Kompetenzen sie prüft. Der Moodle-Import kann das aus der Begleitdatei übernehmen.'),
          h('li', null, 'Der Reiter „Kompetenzen“ rechnet aus den Punkten je Person und Kompetenz eine Stufe aus: sicher, teilweise oder noch nicht. Ein Klick auf den Namen zeigt den Verlauf.'),
          h('li', null, 'Ein Test mit dem Haken „nicht gewertet“ und Kompetenzen ist ein Kompetenztest: Er zählt nicht zur Note, aber zur Auswertung.'),
          h('li', null, 'Kompetenzbögen je Person druckt der Reiter „Kompetenzen“ über die Druckauswahl.')
        )
      ),
      cats.length
        ? h(
            'ul',
            { class: 'epo-preset-list' },
            cats.map((cat) =>
              h(
                'li',
                { 'data-comp-catalog': cat.id },
                h('span', { class: 'grow' }, cat.name),
                h('span', { class: 'muted small' }, [cat.fach, `${count(cat)} Kompetenzen`].filter(Boolean).join(' · ')),
                h('button', { class: 'icon-btn', 'aria-label': 'Bearbeiten: ' + cat.name, title: 'Bearbeiten', onclick: () => catalogDialog(db, cat) }, icon('pencil')),
                h('button', { class: 'icon-btn', 'aria-label': 'Exportieren: ' + cat.name, title: 'Als Datei exportieren (z. B. für das Bauskript der Moodle-Fragen)', onclick: () => download(C.exportName(cat), C.exportJson(cat), 'application/json;charset=utf-8') }, icon('download')),
                h('button', { class: 'icon-btn', 'aria-label': 'Löschen: ' + cat.name, title: 'Löschen', onclick: () => remove(cat) }, icon('trash'))
              )
            )
          )
        : h('p', { class: 'muted small' }, 'Noch keiner. Am schnellsten geht es mit „Aus Vorlage …“, danach können Sie den Katalog anpassen.'),
      h(
        'div',
        { class: 'inline comp-actions' },
        fromTemplate,
        h('button', { class: 'btn btn-sm', onclick: importFile }, icon('upload'), ' Importieren'),
        h(
          'button',
          {
            class: 'btn btn-sm btn-ghost',
            onclick: () => {
              const cat = C.addEmpty(db);
              NM.app.commit();
              catalogDialog(db, cat);
            },
          },
          '+ Neuer Katalog'
        )
      )
    );
  }

  /** Dialog „Katalog bearbeiten“: Name, Fach, Stufen, Baum Bereich → Kompetenz → Teilkompetenz. Speichert jede Änderung sofort. */
  // 2.24 (PLANUNG AR): Erklärtexte je Kompetenz für den Kompetenzbogen
  const TEXT_FIELDS = [
    ['worum', 'Darum geht es', 'z. B. Du übersetzt eine Situation aus dem Alltag in eine Rechnung oder Gleichung.'],
    ['noch', '✗ noch nicht', 'z. B. Lies die Aufgabe zweimal und schreibe auf, was gegeben und was gesucht ist.'],
    ['teilweise', '◐ teilweise', 'z. B. Den Ansatz findest du schon. Übe, dein Ergebnis am Ende mit der Situation zu vergleichen.'],
    ['sicher', '✓ sicher', 'z. B. Ich kann … Probiere als Nächstes …'],
  ];

  function catalogDialog(db, cat) {
    const C = NM.competencies;
    const box = h('div', { class: 'comp-edit' });
    const openTexts = new Set(); // aufgeklappte Texte bleiben beim Neuzeichnen offen
    const changed = () => {
      C.bump(cat);
      NM.app.commit();
    };
    const textField = (label, value, onSet, attrs = {}) =>
      h(
        'label',
        { class: 'field' },
        h('span', null, label),
        h('input', Object.assign({ class: 'input', value, onchange: (e) => onSet(e.target.value.trim(), e.target) }, attrs))
      );
    const pctField = (label, key) =>
      h(
        'label',
        { class: 'field' },
        h('span', null, label),
        h('input', {
          class: 'input',
          type: 'number',
          min: 1,
          max: 100,
          step: 1,
          value: cat.stufen[key],
          'data-comp-stufe': key,
          onchange: (e) => {
            const v = parseNum(e.target.value);
            const other = key === 'teilweise' ? cat.stufen.sicher : cat.stufen.teilweise;
            const okay = v > 0 && v <= 100 && (key === 'teilweise' ? v < other : v > other);
            if (!okay) {
              e.target.value = cat.stufen[key];
              return toast('„teilweise ab“ muss kleiner sein als „sicher ab“ (1–100 %).', 'error');
            }
            cat.stufen[key] = v;
            changed();
          },
        })
      );
    // Kennung: änderbar, solange unbenutzt; sonst fest mit Hinweis
    const idCell = (e) => {
      if (C.useCount(db, cat.id, e.id))
        return h('span', { class: 'comp-id fixed', title: 'An Aufgaben vergeben – die Kennung bleibt fest.' }, e.id);
      return h('input', {
        class: 'input input-sm comp-id',
        value: e.id,
        'aria-label': 'Kennung',
        spellcheck: false,
        onchange: (ev) => {
          const err = C.renameId(db, cat, e.id, ev.target.value);
          if (err) {
            ev.target.value = e.id;
            return toast(err, 'error', 6000);
          }
          NM.app.commit();
          draw();
        },
      });
    };
    const countLabel = (id) => {
      const n = C.textCount(cat, id);
      return n ? `${n} von ${C.TEXT_KEYS.length}` : 'noch keine';
    };
    // Eingeklappte Zeile unter der Kompetenz: vier Felder, gespeichert beim Verlassen des Feldes
    const textsRow = (e) => {
      const count = h('span', { class: 'comp-texts-count muted small', 'data-comp-texts-count': '' }, countLabel(e.id));
      const tx = C.texteOf(cat, e.id);
      const field = ([key, label, ph]) => {
        const counter = h('span', { class: 'comp-texts-len muted small', id: `comp-len-${e.id}-${key}` });
        const showLen = (v) => {
          counter.textContent = `${v.length} / ${C.TEXT_MAX}`;
        };
        const ta = h('textarea', {
          class: 'input',
          rows: 4,
          maxlength: C.TEXT_MAX,
          placeholder: ph,
          'data-comp-text': key,
          'aria-describedby': `comp-len-${e.id}-${key}`,
          oninput: (ev) => showLen(ev.target.value),
          onchange: (ev) => {
            ev.target.value = C.setText(cat, e.id, key, ev.target.value);
            showLen(ev.target.value);
            count.textContent = countLabel(e.id);
            changed();
          },
        });
        ta.value = tx[key] || '';
        showLen(ta.value);
        return h('label', { class: 'field comp-texts-field' }, h('span', { class: 'comp-texts-label' }, h('span', null, label), counter), ta);
      };
      const det = h(
        'details',
        { class: 'comp-texts', 'data-comp-texts': e.id, open: openTexts.has(e.id) },
        h('summary', null, 'Texte für den Kompetenzbogen', ' ', count),
        h('div', { class: 'comp-texts-body' }, TEXT_FIELDS.map(field))
      );
      det.addEventListener('toggle', () => (det.open ? openTexts.add(e.id) : openTexts.delete(e.id)));
      return h('li', { class: 'comp-texts-row' }, det);
    };
    const entryRow = (e) => [entryLine(e), e.level === 'komp' ? textsRow(e) : null];
    const entryLine = (e) => {
      const loc = C.locate(cat, e.id);
      const used = C.inUse(db, cat, e.id);
      const own = loc.obj;
      return h(
        'li',
        { class: 'comp-row' + (e.level === 'teil' ? ' teil' : '') + (own.ausgeblendet ? ' is-hidden' : ''), 'data-comp-entry': e.id },
        idCell(e),
        h('input', {
          class: 'input input-sm grow',
          value: own.name,
          'aria-label': `Bezeichnung ${e.id}`,
          onchange: (ev) => {
            own.name = ev.target.value.trim() || e.id;
            ev.target.value = own.name;
            changed();
          },
        }),
        e.level === 'komp'
          ? h('button', { class: 'btn btn-sm btn-ghost', title: 'Teilkompetenz anlegen', onclick: () => { C.addTeil(cat, e.id); NM.app.commit(); draw(); } }, '+ Teil')
          : null,
        used
          ? h(
              'button',
              {
                class: 'icon-btn',
                'aria-pressed': own.ausgeblendet ? 'true' : 'false',
                'aria-label': (own.ausgeblendet ? 'Einblenden: ' : 'Ausblenden: ') + e.id,
                title: own.ausgeblendet ? 'Wieder einblenden' : 'Ausblenden: für neue Aufgaben nicht mehr wählbar, alte Tests bleiben auswertbar',
                onclick: () => { C.setHidden(cat, e.id, !own.ausgeblendet); NM.app.commit(); draw(); },
              },
              icon(own.ausgeblendet ? 'eye-off' : 'eye')
            )
          : h(
              'button',
              {
                class: 'icon-btn',
                'aria-label': 'Löschen: ' + e.id,
                title: 'Löschen (noch an keiner Aufgabe vergeben)',
                onclick: () => { C.removeEntry(db, cat, e.id); NM.app.commit(); draw(); },
              },
              icon('trash')
            )
      );
    };
    const bereichBlock = (b) => {
      const list = C.entries({ bereiche: [b] });
      return h(
        'section',
        { class: 'comp-bereich', 'data-comp-bereich': b.id },
        h(
          'div',
          { class: 'comp-bereich-head' },
          h('input', {
            class: 'input input-sm grow comp-bereich-name',
            value: b.name,
            'aria-label': 'Name des Bereichs',
            onchange: (ev) => {
              b.name = ev.target.value.trim() || b.id;
              ev.target.value = b.name;
              changed();
            },
          }),
          h('button', { class: 'btn btn-sm btn-ghost', 'data-comp-add': b.id, onclick: () => { C.addKompetenz(cat, b.id); NM.app.commit(); draw(); } }, '+ Kompetenz'),
          h(
            'button',
            {
              class: 'icon-btn',
              'aria-label': 'Bereich löschen: ' + b.name,
              title: 'Bereich löschen (nur, wenn keine seiner Kompetenzen an Aufgaben vergeben ist)',
              onclick: () => {
                if (!C.removeBereich(db, cat, b.id)) return toast('Kompetenzen dieses Bereichs sind an Aufgaben vergeben. Blenden Sie sie stattdessen aus.', 'error', 6000);
                NM.app.commit();
                draw();
              },
            },
            icon('trash')
          )
        ),
        list.length ? h('ul', { class: 'comp-list' }, list.map(entryRow)) : h('p', { class: 'muted small' }, 'Noch keine Kompetenzen.')
      );
    };
    function draw() {
      clear(box).append(
        h(
          'div',
          { class: 'form-grid' },
          textField('Name', cat.name, (v, el) => { cat.name = v || cat.id; el.value = cat.name; changed(); }, { 'data-comp-name': '' }),
          textField('Fach', cat.fach, (v) => { cat.fach = v; changed(); }, { placeholder: 'z. B. Mathematik' }),
          // 2.22: Stufe, damit Kurse der Sek I und der MSS den passenden Katalog vorgeschlagen bekommen
          h(
            'label',
            { class: 'field' },
            h('span', null, 'Für Kurse'),
            h(
              'select',
              {
                class: 'input',
                'data-comp-stufe': '',
                onchange: (e) => {
                  if (e.target.value) cat.stufe = e.target.value;
                  else delete cat.stufe;
                  changed();
                },
              },
              [['', 'Sek I und MSS'], ['sek1', 'nur Sek I'], ['mss', 'nur MSS']].map(([v, l]) => h('option', { value: v, selected: (cat.stufe || '') === v }, l))
            )
          ),
          pctField('„teilweise“ ab (%)', 'teilweise'),
          pctField('„sicher“ ab (%)', 'sicher')
        ),
        h('p', { class: 'muted small' }, `Kennung des Katalogs: ${cat.id} · Version ${cat.version}. Kennungen an Aufgaben bleiben fest; was schon vergeben ist, lässt sich nur ausblenden.`),
        h('p', { class: 'muted small' }, 'Die Texte für den Kompetenzbogen lesen die Schüler. Schreiben Sie sie kurz, in einfacher Sprache und mit „du“. Je Stufe ein Text, der sagt, was als Nächstes hilft.'),
        ...cat.bereiche.map(bereichBlock),
        h('button', { class: 'btn btn-sm btn-ghost', onclick: () => { C.addBereich(cat); NM.app.commit(); draw(); } }, '+ Bereich')
      );
    }
    draw();
    return modal({ title: 'Katalog bearbeiten', wide: true, body: box, buttons: [{ label: 'Fertig', value: true, kind: 'primary' }] });
  }

  // ---------- Ausdrucke (Druckkopf, seit 1.47) ----------

  const LOGO_PX = 600;
  const LOGO_SVG_MAX = 300 * 1024;

  /** Logo-Datei als Data-URL: Rasterbilder auf höchstens 600 px (längste Seite) verkleinert, SVG unverändert. */
  function readLogo(file) {
    return new Promise((resolve, reject) => {
      if (!file || !/^image\/(png|jpeg|gif|webp|svg\+xml)$/.test(file.type)) return reject(new Error('Bitte ein Bild wählen (PNG, JPEG, GIF, WebP oder SVG).'));
      if (file.type === 'image/svg+xml' && file.size > LOGO_SVG_MAX) return reject(new Error('Das SVG ist zu groß (höchstens 300 KB).'));
      const fr = new FileReader();
      fr.onerror = () => reject(new Error('Die Datei konnte nicht gelesen werden.'));
      fr.onload = () => {
        const url = String(fr.result);
        if (file.type === 'image/svg+xml') return resolve(url);
        const img = new Image();
        img.onload = () => {
          const w = img.naturalWidth, hgt = img.naturalHeight;
          const f = Math.min(1, LOGO_PX / Math.max(w, hgt, 1));
          const c = document.createElement('canvas');
          c.width = Math.max(1, Math.round(w * f));
          c.height = Math.max(1, Math.round(hgt * f));
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
          // JPEG bleibt JPEG (kleiner), alles andere PNG (Transparenz)
          resolve(file.type === 'image/jpeg' ? c.toDataURL('image/jpeg', 0.9) : c.toDataURL('image/png'));
        };
        img.onerror = () => reject(new Error('Das Bild konnte nicht gelesen werden.'));
        img.src = url;
      };
      fr.readAsDataURL(file);
    });
  }

  function printCard(db) {
    const p = (db.settings.print = NM.model.cleanPrint(db.settings.print));
    const text = (label, key, placeholder) =>
      h(
        'label',
        { class: 'field' },
        h('span', null, label),
        h('input', {
          class: 'input',
          value: p[key],
          placeholder,
          maxlength: 200,
          'data-print-field': key,
          onchange: (e) => {
            p[key] = e.target.value.trim();
            NM.app.commit();
          },
        })
      );
    const file = h('input', {
      type: 'file',
      accept: 'image/png,image/jpeg,image/gif,image/webp,image/svg+xml',
      hidden: true,
      'data-print-logo-file': '',
      onchange: async (e) => {
        const f = e.target.files && e.target.files[0];
        e.target.value = '';
        if (!f) return;
        try {
          p.logo = await readLogo(f);
          NM.app.commit();
          toast('Schullogo gespeichert.', 'success');
        } catch (err) {
          toast(err.message, 'error');
        }
      },
    });
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Ausdrucke'),
      h('p', { class: 'muted small' }, 'Kopf für alle Ausdrucke: links Logo und Schulname, rechts Kurs, Schuljahr, Lehrkraft und Datum. Leere Angaben fallen weg. Gespeichert in der verschlüsselten Datenbank, also auf allen Geräten gleich.'),
      h(
        'div',
        { class: 'form-grid' },
        text('Schulname', 'schoolName', 'z. B. Musterschule Neustadt'),
        text('Lehrkraft', 'teacher', 'z. B. M. Muster')
      ),
      h(
        'div',
        { class: 'field' },
        h('span', null, 'Schullogo'),
        h(
          'div',
          { class: 'print-logo-row' },
          p.logo ? h('img', { class: 'print-logo-prev', src: p.logo, alt: 'Schullogo', 'data-print-logo': '' }) : h('span', { class: 'muted small' }, 'Kein Logo'),
          h('button', { class: 'btn', type: 'button', 'data-print-logo-pick': '', onclick: () => file.click() }, p.logo ? 'Ändern …' : 'Logo wählen …'),
          p.logo
            ? h(
                'button',
                {
                  class: 'btn',
                  type: 'button',
                  'data-print-logo-remove': '',
                  onclick: () => {
                    p.logo = '';
                    NM.app.commit();
                  },
                },
                'Entfernen'
              )
            : null,
          file
        ),
        h('small', { class: 'muted' }, 'PNG, JPEG, GIF, WebP oder SVG; Bilder werden auf höchstens 600 px verkleinert.')
      )
    );
  }

  function storageCard(db) {
    const st = NM.app.state;
    const s = db.settings;
    const listHost = h('div', { class: 'backup-list' }, h('p', { class: 'muted small' }, 'Wird geladen …'));
    st.store.listBackups().then((names) => {
      NM.util.clear(listHost);
      if (!names.length) return listHost.appendChild(h('p', { class: 'muted small' }, 'Noch keine Sicherungen.'));
      listHost.appendChild(
        h(
          'ul',
          { class: 'plain' },
          names.map((n) =>
            h(
              'li',
              null,
              h('code', null, n.replace(/^notenmanager_/, '').replace(/\.nmdb$/, '').replace('_', ' ')),
              h('button', { class: 'link', onclick: () => restoreBackup(n) }, 'Wiederherstellen')
            )
          )
        )
      );
    });
    const dev = h('input', {
      class: 'input',
      value: S.deviceName(),
      onchange: (e) => {
        S.setDeviceName(e.target.value.trim() || 'Dieses Gerät');
        st.store.writeLock(st.since).catch(() => {});
        toast('Gerätename gespeichert.', 'success');
      },
    });
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Speicherort & Sicherungen'),
      h('p', null, 'Datenordner: ', h('strong', { title: st.store.path || '' }, st.store.name), ' · Datei ', h('code', null, S.DB_FILE)),
      !st.server ? null : h('p', { class: 'muted small' }, 'Gestartet über das Startprogramm: ', h('code', null, st.store.path)),
      h('p', { class: 'muted small' }, 'Der Synology Drive Client spiegelt diesen Ordner auf die DiskStation. Bitte die App immer nur auf einem Gerät gleichzeitig öffnen.'),
      h(
        'div',
        { class: 'form-grid' },
        h('label', { class: 'field' }, h('span', null, 'Name dieses Geräts'), dev),
        numField('Anzahl aufbewahrter Sicherungen', s.keepBackups, (v) => (s.keepBackups = v), { min: 1, max: 100 }),
        numField('Sicherung höchstens alle … Minuten', s.backupEveryMin, (v) => (s.backupEveryMin = v), { min: 1, max: 1440 })
      ),
      h(
        'div',
        { class: 'inline wrap' },
        h(
          'button',
          {
            class: 'btn',
            onclick: async () => {
              try {
                await NM.app.saveNow();
                const obj = await st.vault.seal(db, { savedAt: new Date().toISOString(), device: S.deviceName() });
                await st.store.backupNow(obj, s.keepBackups);
                toast('Sicherung angelegt.', 'success');
                NM.app.rerender();
              } catch (e) {
                toast('Sicherung fehlgeschlagen: ' + e.message, 'error');
              }
            },
          },
          'Jetzt sichern'
        ),
        h(
          'button',
          {
            class: 'btn',
            onclick: async () => {
              const obj = await st.vault.seal(db, { savedAt: new Date().toISOString(), device: S.deviceName() });
              NM.util.download(`ordonota_export_${new Date().toISOString().slice(0, 10)}.nmdb`, JSON.stringify(obj), 'application/octet-stream');
            },
          },
          'Verschlüsselte Kopie herunterladen'
        ),
        NM.app.DEMO ? null : h('button', { class: 'btn', onclick: restoreFromFile, title: 'Eine heruntergeladene Kopie oder Sicherung (.nmdb) einspielen' }, 'Aus Datei wiederherstellen …'),
        NM.app.DEMO ? null : h('button', { class: 'btn', onclick: changeFolder, title: 'Datenbank in einen anderen Ordner kopieren und ab dann dort speichern' }, 'Datenordner wechseln …'),
        h('button', { class: 'btn', onclick: () => checkDialog(db), title: 'Aufbau der Datenbank prüfen (z. B. nach einem Update); ändert nichts' }, 'Datenbank prüfen …')
      ),
      h('h3', null, 'Sicherungen im Ordner „', S.BACKUP_DIR, '“'),
      listHost
    );
  }

  async function restoreBackup(name) {
    const st = NM.app.state;
    if (!(await confirmDialog('Sicherung wiederherstellen?', `Der aktuelle Stand wird durch die Sicherung „${name}“ ersetzt. Der aktuelle Stand wird vorher selbst gesichert.`, { okLabel: 'Wiederherstellen', danger: true }))) return;
    try {
      await restoreFrom(await st.store.readBackup(name), 'Sicherung wiederhergestellt.');
    } catch (e) {
      toast('Wiederherstellen fehlgeschlagen: ' + e.message, 'error');
    }
  }

  /** Eine Datenbank-Datei (z. B. „Verschlüsselte Kopie herunterladen“) einspielen. */
  async function restoreFromFile() {
    const file = await NM.util.pickFile('.nmdb,application/json');
    if (!file) return;
    let fileObj;
    try {
      fileObj = JSON.parse(await file.text());
    } catch (e) {
      fileObj = null;
    }
    if (!fileObj || fileObj.format !== 'notenmanager-db') return toast(`„${file.name}“ ist keine OrdoNota-Datenbank.`, 'error', 6000);
    if (!(await confirmDialog('Aus Datei wiederherstellen?', `Der aktuelle Stand wird durch „${file.name}“ ersetzt und vorher selbst gesichert. Ihr Passwort bleibt gleich, auch wenn die Datei ein anderes hat.`, { okLabel: 'Wiederherstellen', danger: true }))) return;
    try {
      await restoreFrom(fileObj, `„${file.name}“ wiederhergestellt.`);
    } catch (e) {
      toast('Wiederherstellen fehlgeschlagen: ' + e.message, 'error');
    }
  }

  /** Stand übernehmen; mit dem aktuellen Schlüssel neu verschlüsselt (das Passwort bleibt). */
  async function restoreFrom(fileObj, doneText) {
    const st = NM.app.state;
    let data;
    try {
      data = await st.vault.open(fileObj);
    } catch (e) {
      // Sicherung mit anderem Schlüssel (z. B. alte Datenbank): mit Passwort versuchen
      const pw = await promptDialog('Passwort der Sicherung', 'Diese Datei wurde mit einem anderen Schlüssel verschlüsselt. Passwort dieser Datei:', '', { type: 'password' });
      if (pw === null) return;
      const v = await NM.crypto.Vault.unlock(fileObj, pw);
      data = await v.open(fileObj);
      v.wipe();
    }
    const cur = await st.vault.seal(st.db, { savedAt: new Date().toISOString(), device: S.deviceName() });
    await st.store.backupNow(cur, st.db.settings.keepBackups + 1);
    st.db = NM.model.migrate(data);
    await NM.app.saveNow();
    NM.app.renderShell();
    toast(doneText, 'success');
  }

  /** Datenordner wechseln: Datenbank (und auf Wunsch Sicherungen) kopieren; der alte Ordner bleibt unverändert. */
  async function changeFolder() {
    const st = NM.app.state;
    let t;
    try {
      t = await st.store.pickTarget();
    } catch (e) {
      if (e.name !== 'AbortError') toast('Ordner konnte nicht geöffnet werden: ' + e.message, 'error');
      return;
    }
    if (t.same) return toast('Das ist bereits der aktuelle Datenordner.');
    await NM.app.saveNow();
    if (st.dirty || st.saveError) return toast('Wechsel abgebrochen: Der aktuelle Stand ist nicht gespeichert.', 'error');
    if (t.hasDb) {
      const ok = await confirmDialog(
        'Dort liegt schon eine Datenbank',
        `Im Ordner „${t.name}“ liegt bereits eine OrdoNota-Datenbank. Sie wird nicht überschrieben. Soll die App stattdessen diese Datenbank öffnen? Die aktuelle ist gespeichert und bleibt im bisherigen Ordner.`,
        { okLabel: 'Diese Datenbank öffnen' }
      );
      if (ok) await NM.app.switchStore(await st.store.constructor.useTarget(t), `Ordner „${t.name}“: Bitte mit dem Passwort dieser Datenbank entsperren.`);
      return;
    }
    const nBackups = (await st.store.listBackups()).length;
    const v = await modal({
      title: 'Datenordner wechseln',
      body: h(
        'div',
        null,
        h('p', null, 'Die Datenbank wird nach „', h('strong', null, t.name), '“ kopiert und ab jetzt dort gespeichert. Der bisherige Ordner „', st.store.name, '“ bleibt unverändert; Sie können ihn danach löschen.'),
        nBackups ? h('p', null, `Im bisherigen Ordner liegen ${nBackups} Sicherungen. Sollen sie mitkopiert werden?`) : null
      ),
      buttons: nBackups
        ? [
            { label: 'Abbrechen', value: null },
            { label: 'Nur Datenbank', value: 'db' },
            { label: 'Mit Sicherungen', value: 'all', kind: 'primary' },
          ]
        : [
            { label: 'Abbrechen', value: null },
            { label: 'Wechseln', value: 'db', kind: 'primary' },
          ],
    });
    if (!v) return;
    try {
      await st.store.releaseLock().catch(() => {});
      await st.store.moveTo(t, { backups: v === 'all' });
      await st.store.writeLock(st.since).catch(() => {});
      toast(`Datenordner gewechselt: „${t.name}“. Der bisherige Ordner ist unverändert.`, 'success', 6000);
      NM.app.rerender();
    } catch (e) {
      await st.store.writeLock(st.since).catch(() => {});
      toast('Wechsel fehlgeschlagen: ' + e.message, 'error', 8000);
    }
  }

  function yearsCard(db) {
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Schuljahre'),
      h(
        'ul',
        { class: 'plain' },
        db.years.map((y) => {
          const n = db.courses.filter((c) => c.yearId === y.id).length;
          return h(
            'li',
            null,
            h('strong', null, y.name),
            h('span', { class: 'muted small' }, ` · ${n} Kurs${n === 1 ? '' : 'e'}`),
            h(
              'button',
              {
                class: 'link',
                onclick: async () => {
                  const name = await promptDialog('Schuljahr umbenennen', 'Bezeichnung', y.name);
                  if (!name) return;
                  y.name = name.trim();
                  NM.app.commit({ render: false });
                  NM.app.renderShell();
                },
              },
              'Umbenennen'
            ),
            n === 0 && db.years.length > 1
              ? h(
                  'button',
                  {
                    class: 'link danger',
                    onclick: () => {
                      db.years = db.years.filter((x) => x.id !== y.id);
                      NM.app.commit({ render: false });
                      NM.app.renderShell();
                    },
                  },
                  'Löschen'
                )
              : null
          );
        })
      ),
      h('p', { class: 'muted small' }, 'Neue Schuljahre legen Sie oben über die Schuljahr-Auswahl an. Kurse lassen sich unter „Kurs & Schüler“ ins neue Schuljahr kopieren.')
    );
  }

  function pomodoroCard(db) {
    if (!db.settings.pomodoro) db.settings.pomodoro = NM.pomodoro.config(db.settings);
    const p = db.settings.pomodoro;
    return h(
      'div',
      { class: 'card' },
      h('h2', null, '🍅 Pomodoro-Timer'),
      h(
        'label',
        { class: 'check' },
        h('input', {
          type: 'checkbox',
          checked: p.enabled,
          onchange: (e) => {
            p.enabled = e.target.checked;
            if (!p.enabled) NM.pomodoro.reset();
            NM.app.commit({ render: false });
            NM.app.renderShell();
          },
        }),
        ' Pomodoro-Timer in der Kopfzeile anzeigen'
      ),
      h('p', { class: 'muted small' }, 'Arbeitsphasen (rot) und Pausen (grün) im Wechsel; pausiert ist der Timer gelb. Bedienung in der Kopfzeile neben dem Schuljahr: Start, Pause, Zurücksetzen und Einstellungen. Der Timer läuft auch weiter, wenn die App gesperrt wird.'),
      p.enabled ? NM.pomodoro.settingsForm(db.settings) : null
    );
  }

  /** Karte „Module und Reiter“ (seit 2.34 mit Vorlagen und Modulen ohne Reiter, PLANUNG.md AY). */
  function tabsCard(db) {
    const own = db.courses.filter((c) => c.tabs && Object.keys(c.tabs).length).length;
    const changed = () => {
      NM.app.commit({ render: false });
      NM.app.renderShell();
    };
    return h(
      'div',
      { class: 'card', 'data-modules-card': '' },
      h('h2', null, 'Module und Reiter'),
      h('p', { class: 'muted small' }, 'Standard für alle Kurse: Ausgeschaltete Reiter verschwinden aus der Reiterleiste, bei Moodle-Import und OrdoScripto die Knöpfe zum Einstieg. Vorhandene Daten bleiben gespeichert und Noten zählen weiter. „Kurs & Schüler“ und „Einstellungen“ sind immer da.'),
      NM.ui.moduleChooser(db.settings, changed),
      h('p', { class: 'muted small' }, own ? `${own} ${own === 1 ? 'Kurs weicht' : 'Kurse weichen'} bei den Reitern davon ab (einstellbar im Reiter „Kurs & Schüler“).` : 'Bei den Reitern können einzelne Kurse abweichen (Reiter „Kurs & Schüler“).'),
      tabOrderList(db)
    );
  }

  /** Reihenfolge der Reiter mit Pfeilen (alternativ in der Reiterleiste ziehen); gilt für alle Kurse. */
  function tabOrderList(db) {
    const tabs = NM.app.orderedTabs();
    const ids = tabs.map((t) => t.id);
    const move = (id, d) => NM.app.setTabOrder(NM.model.moveTab(ids, id, d));
    return h(
      'div',
      { class: 'tab-order' },
      h('h3', null, 'Reihenfolge'),
      h('p', { class: 'muted small' }, 'Gilt für alle Kurse. Reiter lassen sich auch direkt in der Reiterleiste ziehen.'),
      h(
        'ol',
        { class: 'tab-order-list' },
        tabs.map((t, i) =>
          h(
            'li',
            { 'data-tab-order': t.id },
            h('span', null, t.label),
            h('button', { class: 'icon-btn', disabled: i === 0, 'aria-label': 'Nach vorn: ' + t.label, title: 'Nach vorn', onclick: () => move(t.id, -1) }, icon('chevron-up')),
            h('button', { class: 'icon-btn', disabled: i === tabs.length - 1, 'aria-label': 'Nach hinten: ' + t.label, title: 'Nach hinten', onclick: () => move(t.id, 1) }, icon('chevron-down'))
          )
        )
      ),
      db.settings.tabOrder && db.settings.tabOrder.length ? h('button', { class: 'btn', onclick: () => NM.app.setTabOrder(NM.app.TABS.map((t) => t.id)) }, 'Standardreihenfolge') : null
    );
  }

  function displayCard(db) {
    const ui = NM.app.state.ui;
    return h(
      'div',
      { class: 'card' },
      h('h2', null, 'Darstellung'),
      h(
        'label',
        { class: 'check' },
        h('input', {
          type: 'checkbox',
          checked: db.settings.gradeColors,
          onchange: (e) => {
            db.settings.gradeColors = e.target.checked;
            NM.app.commit({ render: false });
            NM.app.renderShell();
          },
        }),
        ' Noten farbig hinterlegen (grün → rot)'
      ),
      // 2.36: Zeilen abwechselnd tönen, nur auf diesem Gerät
      h(
        'label',
        { class: 'check', title: 'In Notenübersicht, Ergebnissen, Mitarbeit, Anwesenheit und Kompetenzen jede zweite Zeile leicht tönen. Gilt nur auf diesem Gerät.' },
        h('input', {
          type: 'checkbox',
          checked: !ui.zebraOff,
          'data-zebra': '',
          onchange: (e) => {
            if (e.target.checked) delete ui.zebraOff;
            else ui.zebraOff = true;
            NM.app.saveUi();
            document.body.classList.toggle('zebra-rows', !ui.zebraOff);
          },
        }),
        ' Jede zweite Zeile tönen'
      ),
      h(
        'label',
        { class: 'field' },
        h('span', null, 'Farbschema'),
        h(
          'select',
          {
            class: 'input',
            onchange: (e) => {
              ui.theme = e.target.value;
              NM.app.saveUi();
              NM.app.applyTheme();
            },
          },
          [
            ['auto', 'Wie das System'],
            ['light', 'Hell'],
            ['dark', 'Dunkel'],
          ].map(([v, l]) => h('option', { value: v, selected: (ui.theme || 'auto') === v }, l))
        )
      ),
      themeTiles('light', 'Helles Design'),
      themeTiles('dark', 'Dunkles Design')
    );
  }

  /**
   * Vorschaukacheln der Designs eines Modus. Jede Kachel trägt data-theme/data-variant und zeigt so ihre eigenen Farben.
   * Ein Klick wählt das Design; ist der Modus fest eingestellt, wechselt er mit, damit die Wahl sofort sichtbar ist.
   */
  function themeTiles(mode, label) {
    const ui = NM.app.state.ui;
    const cur = NM.app.themeVariant(mode);
    return h(
      'div',
      { class: 'field' },
      h('span', null, label),
      h(
        'div',
        { class: 'theme-tiles', role: 'group', 'aria-label': label },
        NM.app.THEMES[mode].map(([id, name]) =>
          h(
            'button',
            {
              type: 'button',
              class: 'theme-tile',
              'data-theme': mode,
              'data-variant': id,
              'data-theme-pick': mode + ':' + id,
              'aria-pressed': String(id === cur),
              title: `${label}: ${name}`,
              onclick: () => {
                ui[mode + 'Theme'] = id;
                if (ui.theme === 'light' || ui.theme === 'dark') ui.theme = mode;
                NM.app.saveUi();
                NM.app.applyTheme();
                NM.app.rerender();
              },
            },
            h(
              'span',
              { class: 'theme-prev', 'aria-hidden': 'true' },
              h('span', { class: 'theme-prev-line' }),
              h('span', { class: 'theme-prev-line muted' }),
              h(
                'span',
                { class: 'theme-prev-row' },
                h('span', { class: 'theme-prev-accent' }),
                [125, 62, 0].map((hue) => h('span', { class: 'theme-prev-grade', style: `--g-hue:${hue}` }))
              )
            ),
            h('span', { class: 'theme-name' }, name)
          )
        )
      )
    );
  }

  function infoCard() {
    return h(
      'div',
      { class: 'card card-subtle' },
      h('h2', null, 'Hinweise'),
      h('p', { class: 'muted small' }, `OrdoNota Version ${NM.model.APP_VERSION} · Datenformat ${NM.model.SCHEMA}`),
      NM.app.DEMO
        ? h('p', { class: 'muted small' }, 'Dies ist der Demo-Modus mit Beispieldaten. Es wird nichts gespeichert.')
        : h(
            'p',
            null,
            h('button', { class: 'btn', onclick: NM.app.openDemo, title: 'Beispieldaten in einem neuen Fenster; Ihre Datenbank bleibt offen und unverändert' }, icon('player-play'), ' Demo ansehen'),
            ' ',
            h('span', { class: 'muted small' }, 'Öffnet die Beispieldaten in einem neuen Fenster. Dort wird nichts gespeichert.')
          ),
      h(
        'ul',
        null,
        h('li', null, 'Datenschutz: In Rheinland-Pfalz ist für die Verarbeitung von Schülerdaten auf privaten Geräten in der Regel eine Genehmigung der Schulleitung nötig.'),
        h('li', null, 'Sek I: Noten 1 bis 6 mit Tendenz, ohne 1+. Intern als Punkte gespeichert (1 = 14, 1- = 13, … 6 = 0).'),
        h('li', null, 'MSS: Punkte 00–15 (15 = 1+, 00 = 6).'),
        h('li', null, 'Tastatur: In Tabellen springt Enter bzw. ↓ zur nächsten Person, Tab zur nächsten Spalte.')
      )
    );
  }

  NM.views.settings = { render, checkDialog, readLogo };
})((globalThis.NM = globalThis.NM || {}));
