/* OrdoNota – Datenmodell: Erzeugen und Abfragen von Schuljahren, Kursen, Leistungen. */
(function (NM) {
  'use strict';
  const { uid, todayISO } = NM.util;
  const G = NM.grades;

  // SCHEMA erhöhen, sobald sich das Datenmodell so ändert, dass ältere App-Versionen
  // die Daten falsch verstehen würden. Ältere Versionen öffnen solche Datenbanken dann nicht.
  // 2 (1.18): Arbeiten in Teilen – getrennt benotete Teile würden ältere Versionen falsch rechnen.
  // 3 (1.20): Präsentationen (kind "pres") – ältere Versionen kennen diese Leistungsart nicht.
  // 4 (1.23): Gruppenpräsentationen – ältere Versionen würden Gruppenwerte ignorieren und falsche Noten zeigen.
  // 5 (2.4): Personenregister (db.people, students[].personId) – ältere Versionen würden neue Kurseinträge
  //    ohne Person anlegen und Personen beim Löschen nicht aufräumen.
  // 6 (2.37): Höchstpunktzahl von Hand (test.maxScore, parts[].maxScore) – ältere Versionen würden mit der Summe
  //    der Aufgaben rechnen und andere Noten zeigen.
  const SCHEMA = 6;
  const APP_VERSION = '2.38.0';

  class NewerSchemaError extends Error {}

  // Pomodoro-Timer (Einstellungen, siehe js/pomodoro.js); Längen in Minuten, Lautstärke 0–100
  const POMODORO_DEFAULTS = { enabled: false, count: 4, work: 25, short: 5, long: 15, tick: 'off', alarm: 'bell', volume: 60 };

  function currentSchoolYearName() {
    const d = new Date();
    const y = d.getMonth() >= 7 ? d.getFullYear() : d.getFullYear() - 1; // ab August neues Schuljahr
    return `${y}/${String(y + 1).slice(2)}`;
  }

  // Startbestand des Kriterienpools für Präsentationen (je Kriterium 0–3 Punkte mit Beschreibung je Stufe)
  const PRES_POOL = [
    ['Inhalt', 'Fachliche Richtigkeit', ['viele fachliche Fehler', 'einige Fehler', 'wenige kleine Fehler', 'fehlerfrei und präzise']],
    ['Inhalt', 'Vollständigkeit', ['wesentliche Aspekte fehlen', 'einige Aspekte fehlen', 'weitgehend vollständig', 'alle wesentlichen Aspekte']],
    ['Inhalt', 'Tiefe der Auseinandersetzung', ['bloße Aufzählung', 'oberflächlich', 'Zusammenhänge erklärt', 'eigenständig vertieft']],
    ['Inhalt', 'Beispiele und Veranschaulichung', ['keine Beispiele', 'wenige oder unpassende', 'passende Beispiele', 'treffend und anschaulich']],
    ['Inhalt', 'Lösungsweg erklären', ['kein Lösungsweg', 'lückenhaft oder nur vorgelesen', 'nachvollziehbar erklärt', 'schrittweise und begründet']],
    ['Inhalt', 'Quellenangaben', ['keine Quellen', 'unvollständig', 'vollständig', 'vollständig, seriöse Quellen']],
    ['Aufbau', 'Einleitung', ['fehlt', 'knapp, ohne Überblick', 'führt ins Thema ein', 'weckt Interesse und gibt Überblick']],
    ['Aufbau', 'Gliederung', ['nicht erkennbar', 'sprunghaft', 'erkennbar', 'klar und nachvollziehbar']],
    ['Aufbau', 'Übergänge und roter Faden', ['keine Übergänge', 'abrupte Wechsel', 'meist verbunden', 'flüssig, durchgehender roter Faden']],
    ['Aufbau', 'Schluss und Fazit', ['fehlt', 'endet abrupt', 'fasst zusammen', 'Fazit mit Ausblick oder eigener Bewertung']],
    ['Vortrag', 'Freies Sprechen', ['abgelesen', 'überwiegend abgelesen', 'weitgehend frei', 'frei mit Stichwortzettel']],
    ['Vortrag', 'Lautstärke', ['kaum zu hören', 'teils zu leise', 'gut hörbar', 'gut hörbar und bewusst eingesetzt']],
    ['Vortrag', 'Sprechtempo und Pausen', ['viel zu schnell oder zu langsam', 'ungleichmäßig', 'angemessen', 'angemessen mit gezielten Pausen']],
    ['Vortrag', 'Betonung', ['monoton', 'wenig Betonung', 'betont', 'lebendig, hebt Wichtiges hervor']],
    ['Vortrag', 'Blickkontakt', ['kein Blickkontakt', 'selten', 'meist vorhanden', 'mit dem ganzen Publikum']],
    ['Vortrag', 'Körpersprache', ['unruhig oder abgewandt', 'verkrampft', 'offen und ruhig', 'sicher, unterstützt die Aussagen']],
    ['Vortrag', 'Zeitrahmen', ['deutlich über- oder unterschritten', 'merklich abweichend', 'knapp eingehalten', 'genau eingehalten']],
    ['Medien', 'Übersichtlichkeit', ['überladen und unstrukturiert', 'teils überladen', 'übersichtlich', 'klar strukturiert, wenig Text je Folie']],
    ['Medien', 'Lesbarkeit', ['kaum lesbar', 'teils zu klein oder kontrastarm', 'gut lesbar', 'gut lesbar, einheitliche Schrift']],
    ['Medien', 'Ansprechende Gestaltung', ['lieblos', 'uneinheitlich', 'ansprechend', 'ansprechend und durchdacht']],
    ['Medien', 'Bilder und Grafiken', ['keine oder unpassend', 'rein dekorativ', 'passend', 'erklären die Inhalte']],
    ['Medien', 'Rechtschreibung', ['viele Fehler', 'einige Fehler', 'vereinzelte Fehler', 'fehlerfrei']],
    ['Medien', 'Zusammenspiel von Medium und Vortrag', ['Folien werden vorgelesen', 'teilweise abgestimmt', 'passt zum Vortrag', 'ergänzt den Vortrag gezielt']],
    ['Medien', 'Darstellung der Lösung', ['unleserlich und ungeordnet', 'teils unübersichtlich', 'sauber und geordnet', 'übersichtlich, Wichtiges hervorgehoben']],
    ['Medien', 'Handout', ['fehlt', 'lückenhaft', 'vollständig', 'vollständig, übersichtlich und hilfreich']],
    ['Sprache', 'Fachsprache', ['keine Fachbegriffe', 'Fachbegriffe teils falsch', 'Fachbegriffe richtig', 'sicher und erklärt']],
    ['Sprache', 'Verständlichkeit', ['schwer verständlich', 'teilweise verständlich', 'verständlich', 'anschaulich erklärt']],
    ['Sprache', 'Ausdruck und Satzbau', ['umgangssprachlich, unvollständig', 'holprig', 'angemessen', 'treffend und abwechslungsreich']],
    ['Austausch', 'Fragen beantworten', ['keine Antworten', 'unsicher', 'meist sicher', 'sicher und fundiert']],
    ['Austausch', 'Umgang mit Fehlern', ['Fehler übergangen', 'nach Hinweis korrigiert', 'selbst erkannt und korrigiert', 'erkannt, erklärt und verbessert']],
    ['Austausch', 'Einbindung des Publikums', ['kein Bezug zum Publikum', 'wenig Bezug', 'Publikum angesprochen', 'Publikum aktiv eingebunden']],
  ];

  function defaultCriteriaPool() {
    return PRES_POOL.map(([group, name, d]) => ({ id: uid(), group, name, desc: { 0: d[0], 1: d[1], 2: d[2], 3: d[3] } }));
  }

  /** Kriterien des Startbestands, die im Pool fehlen (Vergleich über die Bezeichnung). */
  function missingDefaultCriteria(pool) {
    const have = new Set((pool || []).map((c) => (c.name || '').trim().toLowerCase()));
    return defaultCriteriaPool().filter((c) => !have.has(c.name.toLowerCase()));
  }

  // Standardvorlagen: [Name, [[Kriterium, Gewicht], …]] – Kriterien aus dem Startbestand
  const PRES_TEMPLATES = [
    ['Kurzvortrag (ohne Handout)', [['Fachliche Richtigkeit', 2], ['Vollständigkeit', 1], ['Gliederung', 1], ['Freies Sprechen', 1], ['Blickkontakt', 1], ['Verständlichkeit', 1], ['Zeitrahmen', 1]]],
    ['Vortrag', [['Fachliche Richtigkeit', 2], ['Tiefe der Auseinandersetzung', 1], ['Quellenangaben', 1], ['Einleitung', 1], ['Gliederung', 1], ['Schluss und Fazit', 1], ['Freies Sprechen', 1], ['Blickkontakt', 1], ['Sprechtempo und Pausen', 1], ['Übersichtlichkeit', 1], ['Zusammenspiel von Medium und Vortrag', 1], ['Handout', 1], ['Fachsprache', 1], ['Fragen beantworten', 1]]],
    ['Hausaufgaben vorstellen', [['Fachliche Richtigkeit', 2], ['Vollständigkeit', 1], ['Lösungsweg erklären', 2], ['Darstellung der Lösung', 1], ['Fachsprache', 1], ['Fragen beantworten', 1], ['Umgang mit Fehlern', 1]]],
  ];

  /** Standardvorlagen; Kriterien kommen aus dem Pool (gleiche Bezeichnung), sonst aus dem Startbestand. */
  function defaultPresTemplates(pool) {
    const byName = (list, n) => (list || []).find((c) => (c.name || '').trim().toLowerCase() === n.toLowerCase());
    const defaults = defaultCriteriaPool();
    return PRES_TEMPLATES.map(([name, crit]) =>
      newPresTemplate(name, crit.map(([n, weight]) => Object.assign({}, byName(pool, n) || byName(defaults, n), { weight })))
    );
  }

  /** Standardvorlagen, deren Name unter den Vorlagen fehlt. */
  function missingDefaultTemplates(templates, pool) {
    const have = new Set((templates || []).map((t) => (t.name || '').trim().toLowerCase()));
    return defaultPresTemplates(pool).filter((t) => !have.has(t.name.toLowerCase()));
  }

  /** Standardwerte des Druckkopfs (settings.print, seit 1.47). */
  function printDefaults() {
    return { schoolName: '', teacher: '', logo: '' };
  }

  /** Druckkopf bereinigen: nur Texte; das Logo nur als Bild-Data-URL (PNG, JPEG, GIF, WebP, SVG). */
  function cleanPrint(p) {
    const o = p && typeof p === 'object' && !Array.isArray(p) ? p : {};
    const str = (v) => (typeof v === 'string' ? v.trim().slice(0, 200) : '');
    return Object.assign(o, {
      schoolName: str(o.schoolName),
      teacher: str(o.teacher),
      logo: typeof o.logo === 'string' && LOGO_URL.test(o.logo) ? o.logo : '',
    });
  }
  const LOGO_URL = /^data:image\/(png|jpeg|gif|webp|svg\+xml)[;,]/;

  function newDb() {
    const pool = defaultCriteriaPool();
    const year = { id: uid(), name: currentSchoolYearName() };
    return {
      schema: SCHEMA,
      created: new Date().toISOString(),
      settings: {
        autoLockMin: 15,
        limitSek1: 50,
        limitMss: 45,
        precision: 1,
        testCat: 'other', // Bereich neuer Tests: 'ka' | 'other' (seit 1.30)
        keepBackups: 10,
        backupEveryMin: 10,
        gradeColors: true,
        tabs: {}, // ausgeschaltete Reiter als Standard für alle Kurse: { "<Reiter>": false }; course.tabs weicht je Kurs ab
        modules: {}, // 2.34: ausgeschaltete Module ohne Reiter: { moodle?: false, scripto?: false }
        tabOrder: [], // seit 1.34: Reihenfolge der Reiter (leer = Standardreihenfolge)
        pomodoro: Object.assign({}, POMODORO_DEFAULTS),
        scriptoSeq: 0, // seit 1.41: zuletzt vergebene laufende Nummer der OrdoScripto-Test-IDs (T-<Jahr>-NNNN)
        print: printDefaults(), // seit 1.47: Druckkopf (Schulname, Lehrkraft, Logo als Data-URL)
        epoPresets: [], // seit 2.8: eigene EPO-Vorlagen [{ id, name, level: 'sek1'|'mss', strict, mins: [16 Zahlen], points }]
        epoDefault: { sek1: 'bef', mss: 'bef' }, // seit 2.8: Vorlage für neue EPO-Blöcke je Stufe (id einer eingebauten oder eigenen Vorlage)
        competencyCatalogs: [], // seit 2.9: Kompetenzkataloge (js/competencies.js); course.catalogId, task.competencies
      },
      criteriaPool: pool,
      presTemplates: defaultPresTemplates(pool),
      years: [year],
      courses: [],
      people: [], // seit Schema 5: Personenregister (js/people.js)
    };
  }

  /** Eigene EPO-Vorlagen: nur Einträge mit id, Name, Stufe und 16 Schwellen; Punkte als Zahlen. */
  function cleanEpoPresets(list) {
    if (!Array.isArray(list)) return [];
    const out = [];
    for (const x of list) {
      if (!x || typeof x !== 'object' || !x.id || !['sek1', 'mss'].includes(x.level) || !Array.isArray(x.mins) || x.mins.length < 16) continue;
      if (!x.mins.every((m) => Number.isFinite(Number(m)))) continue;
      const points = {};
      for (const [k, v] of Object.entries(x.points && typeof x.points === 'object' ? x.points : {})) if (k in G.EPO_DEFAULT_POINTS && Number.isFinite(Number(v))) points[k] = Number(v);
      out.push(Object.assign({}, x, { id: String(x.id), name: String(x.name || 'Vorlage'), strict: !!x.strict, mins: x.mins.map(Number), points }));
    }
    return out;
  }

  /** Ältere Datenbanken auf den aktuellen Stand bringen. */
  function migrate(db) {
    if (!db || typeof db !== 'object') throw new Error('Die Datenbank ist beschädigt (kein gültiger Inhalt).');
    if (Number(db.schema) > SCHEMA) {
      throw new NewerSchemaError(
        `Diese Datenbank wurde mit einer neueren Version von OrdoNota gespeichert` +
          (db.savedWith ? ` (${db.savedWith})` : '') +
          `. Diese App ist Version ${APP_VERSION}. Bitte aktualisieren Sie die Programmdateien auf diesem Gerät, bevor Sie die Datenbank öffnen – sonst könnten Daten verloren gehen.`
      );
    }
    db.settings = Object.assign(newDb().settings, db.settings || {});
    // 1.30: Bereich neuer Tests (Standard „Sonstige“)
    if (db.settings.testCat !== 'ka') db.settings.testCat = 'other';
    // 1.17: Pomodoro-Timer
    db.settings.pomodoro = Object.assign({}, POMODORO_DEFAULTS, db.settings.pomodoro || {});
    // 1.25: Reiter ein-/ausschalten (Standard für alle Kurse; course.tabs optional je Kurs)
    if (!db.settings.tabs || typeof db.settings.tabs !== 'object') db.settings.tabs = {};
    // 2.34: Module ohne Reiter (Moodle-Import, OrdoScripto); nur false wird gespeichert, fehlt = an
    const mods = db.settings.modules && typeof db.settings.modules === 'object' ? db.settings.modules : {};
    db.settings.modules = Object.fromEntries(MODULES.filter((id) => mods[id] === false).map((id) => [id, false]));
    // 1.34: Reihenfolge der Reiter
    if (!Array.isArray(db.settings.tabOrder)) db.settings.tabOrder = [];
    // 1.47: Druckkopf
    db.settings.print = cleanPrint(db.settings.print);
    // 2.8: EPO-Vorlagen
    db.settings.epoPresets = cleanEpoPresets(db.settings.epoPresets);
    db.settings.epoDefault = Object.assign({ sek1: 'bef', mss: 'bef' }, db.settings.epoDefault && typeof db.settings.epoDefault === 'object' ? db.settings.epoDefault : {});
    // 2.9: Kompetenzkataloge
    db.settings.competencyCatalogs = NM.competencies.cleanList(db.settings.competencyCatalogs);
    NM.competencies.fillTemplateStufe(db); // 2.22: Kopien älterer Vorlagen bekommen die Stufe der Vorlage
    NM.competencies.fillTemplateTexte(db); // 2.25: Erklärtexte der Vorlage in leere Felder der Kopien
    NM.competencies.fillTemplateTeile(db); // 2.30: Teile der Leitideen in Kopien von mathe-sek1
    // 1.20: Kriterienpool für Präsentationen (Startbestand nur, wenn es noch keinen gibt)
    if (!Array.isArray(db.criteriaPool)) db.criteriaPool = defaultCriteriaPool();
    // 1.21: Vorlagen für Präsentationen (benannte Kriteriensätze); 1.22: mit Standardvorlagen
    if (!Array.isArray(db.presTemplates)) db.presTemplates = defaultPresTemplates(db.criteriaPool);
    db.years = db.years || [];
    db.courses = db.courses || [];
    for (const c of db.courses) {
      c.students = c.students || [];
      c.assessments = c.assessments || [];
      // 1.24: Gruppeneinteilungen und Regeln (Reiter „Gruppen“)
      c.groupSets = Array.isArray(c.groupSets) ? c.groupSets : [];
      c.groupRules = Object.assign({ apart: [], together: [] }, c.groupRules || {});
      // 1.29: eigene Karten im Reiter „Zufall“ (je Eintrag eine Karte)
      c.randomCards = Array.isArray(c.randomCards) ? c.randomCards : [];
      // 2.20: Werkzeug „Begriffe in Gruppen“ (fehlt = noch nicht benutzt): Liste, Vorgabe, letztes Ergebnis
      if (c.termTool !== undefined) c.termTool = cleanTermTool(c.termTool);
      // 1.39: Werkzeuge im Reiter „Tools“ je Kurs aus-/umsortieren (leer = alle an, Standardreihenfolge)
      c.tools = Object.assign({}, c.tools && typeof c.tools === 'object' ? c.tools : {});
      for (const k of ['off', 'order']) c.tools[k] = Array.isArray(c.tools[k]) ? c.tools[k].filter((x) => typeof x === 'string') : [];
      // 1.41: Einstufung des Kurses; 1.42: undifferenziert (Standard), G, E, E1, E2 und Abweichung je Person; 1.43.1: GK, LK (MSS)
      c.einstufung = courseEinstufung(c);
      for (const s of c.students) if (s.einstufung !== undefined && (!EINSTUFUNG_IDS.includes(s.einstufung) || s.einstufung === c.einstufung)) delete s.einstufung;
      // 2.9: Kompetenzkatalog des Kurses (fehlt = keiner) und Kompetenzen je Aufgabe (fehlt = keine)
      if (typeof c.catalogId !== 'string' || !c.catalogId) delete c.catalogId;
      // 2.21: „Nicht jetzt“ beim Katalogangebot im Reiter „Tests“ (fehlt = Angebot zeigen)
      if (c.catalogHintOff !== true || c.catalogId) delete c.catalogHintOff;
      for (const a of c.assessments) {
        if (a.kind !== 'test' || !a.test || !Array.isArray(a.test.tasks)) continue;
        // 2.32: Summen je Aufgabe abgeschaltet (fehlt = an)
        if (a.test.noTaskSums !== true) delete a.test.noTaskSums;
        // 2.35: Schwelle der Nachübung in % (fehlt = 60)
        if (a.test.followPct !== undefined && !(Number(a.test.followPct) > 0 && Number(a.test.followPct) <= 100)) delete a.test.followPct;
        // 2.37: Höchstpunktzahl von Hand für den Test und je Teil (fehlt = Summe der Aufgaben)
        if (a.test.maxScore !== undefined && G.fixedMax(a.test.maxScore) === null) delete a.test.maxScore;
        for (const part of Array.isArray(a.test.parts) ? a.test.parts : []) if (part && part.maxScore !== undefined && G.fixedMax(part.maxScore) === null) delete part.maxScore;
        for (const t of a.test.tasks) {
          if (!t || t.competencies === undefined) continue;
          const ids = NM.competencies.cleanTaskIds(t.competencies);
          if (ids.length) t.competencies = ids;
          else delete t.competencies;
        }
      }
      // 2.18: einzeln abgeschaltete Noten (EPO, eigene Spalten); fehlt = keine, nur echte Haken bleiben
      for (const a of c.assessments) {
        if (a.off === undefined) continue;
        const ids = a.off && typeof a.off === 'object' && (a.kind === 'manual' || a.kind === 'epo') ? Object.keys(a.off).filter((sid) => a.off[sid] === true) : [];
        if (ids.length) a.off = Object.fromEntries(ids.map((sid) => [sid, true]));
        else delete a.off;
      }
      // 1.40: Nachschreibtermine übernehmen Halbjahr, Bereich, Gewicht und Wertung der Original-Arbeit
      syncMakeups(c);
      c.overrides = c.overrides || {};
      c.comments = c.comments || {};
      if (c.wHalf1 === undefined) c.wHalf1 = 1;
      if (c.wHalf2 === undefined) c.wHalf2 = 2;
      // 1.11: Ziehen (Pool und bisherige Ziehungen)
      c.draw = c.draw || { out: {}, history: [] };
      // 1.37: benannte Pools mit Sammelspalte (der klassische Pool bleibt in out/history)
      if (!Array.isArray(c.draw.pools)) c.draw.pools = [];
      // 1.12.1: MSS-Kursart bei Jahrgang ≤ 10 (nur die Kursart gewählt) rechnete mit der Sek-I-Notenskala
      if ((c.type === 'lk' || c.type === 'gk') && Number(c.jahrgang) <= 10) setJahrgang(c, mssJahrgang(c), db.settings);
      // 1.3: ein Sitzplan pro Kurs → mehrere Räume
      if (c.seating && !c.seatingPlans) {
        c.seatingPlans = [Object.assign({ id: uid(), name: 'Raum 1', cols: 8, rows: 5, desk: 'top' }, c.seating, { pos: c.seating.pos || {} })];
        delete c.seating;
      }
      // 1.45: Fehlzeiten je Kurs; k aus EPO-Stunden gelten als „abwesend“ an dem Datum
      if (NM.attendance) {
        NM.attendance.clean(c, G.halvesFor(c));
        NM.attendance.fromEpo(c);
      }
    }
    // Schema 5: Personenregister – jeder Kurseintrag bekommt eine Person (eigene, nichts wird zusammengeführt)
    NM.people.ensure(db, { created: typeof db.created === 'string' && db.created ? db.created.slice(0, 10) : undefined });
    // 2.5: Nachteilsausgleiche an der Person (fehlt = keiner); kaputte Einträge fallen weg
    for (const p of db.people) {
      if (!Array.isArray(p.ausgleiche)) p.ausgleiche = [];
      p.ausgleiche = p.ausgleiche.filter((a) => a && typeof a === 'object' && a.id);
      for (const a of p.ausgleiche) if (!Array.isArray(a.faecher)) a.faecher = [];
      // 2.6: Notizverlauf (fehlt = keine Notizen)
      if (!Array.isArray(p.notizen)) p.notizen = [];
      p.notizen = p.notizen.filter((n) => n && typeof n === 'object' && n.id && typeof n.text === 'string');
      // 2.7: Förderplan-Fassungen (fehlt = kein Plan)
      if (!Array.isArray(p.foerderplaene)) p.foerderplaene = [];
      p.foerderplaene = p.foerderplaene.filter((f) => f && typeof f === 'object' && f.id);
      for (const f of p.foerderplaene) if (!Array.isArray(f.schwerpunkte)) f.schwerpunkte = [];
    }
    db.schema = SCHEMA;
    db.savedWith = APP_VERSION;
    return db;
  }

  /**
   * Strukturprüfung nach dem Öffnen (ändert nichts). Findet, was eine Rechnung oder Anzeige stören
   * würde, z. B. nach einem Update oder einer von Hand bearbeiteten Datei.
   * @returns [{ level: 'fehler' | 'hinweis', where, text }]
   *   fehler: etwas kann nicht (richtig) gerechnet oder angezeigt werden;
   *   hinweis: verwaiste Einträge (z. B. Punkte einer gelöschten Person), die nicht stören.
   */
  function check(db) {
    const out = [];
    const add = (level, where, text) => out.push({ level, where, text });
    if (!db || typeof db !== 'object') return [{ level: 'fehler', where: 'Datenbank', text: 'kein gültiger Inhalt' }];
    const isObj = (x) => x && typeof x === 'object' && !Array.isArray(x);
    if (!Array.isArray(db.years)) add('fehler', 'Datenbank', 'keine Liste der Schuljahre');
    if (!Array.isArray(db.courses)) return out.concat([{ level: 'fehler', where: 'Datenbank', text: 'keine Liste der Kurse' }]);
    const years = new Set((db.years || []).map((y) => y.id));
    const dup = (list, what, where) => {
      const seen = new Set();
      for (const x of list) {
        if (!x || !x.id) add('fehler', where, `${what} ohne id`);
        else if (seen.has(x.id)) add('fehler', where, `${what} „${x.name || x.last || x.id}“ doppelt (id ${x.id})`);
        else seen.add(x.id);
      }
      return seen;
    };
    dup(db.courses, 'Kurs', 'Datenbank');
    // Schema 5: Personenregister
    const people = Array.isArray(db.people) ? db.people : null;
    if (Number(db.schema) >= 5 && !people) add('fehler', 'Personenregister', 'fehlt');
    const pids = people ? dup(people, 'Person', 'Personenregister') : new Set();
    if (people) {
      const used = new Set();
      for (const c of db.courses) {
        const where = `${c.klasse || '?'} ${c.fach || ''}`.trim();
        const inCourse = new Set();
        for (const s of Array.isArray(c.students) ? c.students : []) {
          if (!s.personId || !pids.has(s.personId)) add('fehler', where, `${[s.first, s.last].filter(Boolean).join(' ') || 'Eintrag'} hat keine Person im Register`);
          else if (inCourse.has(s.personId)) add('fehler', where, `dieselbe Person steht zweimal im Kurs (${[s.first, s.last].filter(Boolean).join(' ')})`);
          inCourse.add(s.personId);
          used.add(s.personId);
        }
      }
      const loose = people.filter((p) => p && p.id && !used.has(p.id) && !p.orphanSince).length;
      if (loose) add('hinweis', 'Personenregister', `${loose} Person(en) in keinem Kurs ohne Datum „seit“`);
    }
    const pr = db.settings && db.settings.print;
    if (pr !== undefined && (!isObj(pr) || ['schoolName', 'teacher', 'logo'].some((k) => pr[k] !== undefined && typeof pr[k] !== 'string'))) add('fehler', 'Einstellungen', 'Druckkopf ungültig');
    else if (pr && pr.logo && !LOGO_URL.test(pr.logo)) add('fehler', 'Einstellungen', 'Schullogo ist kein Bild');
    for (const c of db.courses) {
      const where = `${c.klasse || '?'} ${c.fach || ''}`.trim();
      if (!years.has(c.yearId)) add('fehler', where, 'gehört zu keinem vorhandenen Schuljahr');
      if (!Array.isArray(c.students) || !Array.isArray(c.assessments)) {
        add('fehler', where, 'Personen oder Leistungen fehlen');
        continue;
      }
      if (!(Number(c.jahrgang) >= 5 && Number(c.jahrgang) <= 13)) add('fehler', where, `Jahrgang „${c.jahrgang}“ ungültig`);
      const sids = dup(c.students, 'Person', where);
      const halves = new Set(G.halvesFor(c));
      const orphan = (obj, what) => {
        const n = Object.keys(obj || {}).filter((k) => !sids.has(k)).length;
        if (n) add('hinweis', where, `${what}: ${n} Eintrag/Einträge zu nicht mehr vorhandenen Personen`);
      };
      dup(c.assessments, 'Leistung', where);
      for (const a of c.assessments) {
        const aw = `${where} · ${a.name || a.kind}`;
        if (!halves.has(a.half)) add('fehler', aw, `Halbjahr „${a.half}“ passt nicht zum Jahrgang`);
        if (a.cat !== 'ka' && a.cat !== 'other') add('fehler', aw, `Bereich „${a.cat}“ unbekannt`);
        if (!(Number(a.weight) >= 0)) add('fehler', aw, 'Gewicht ungültig');
        const body = a[a.kind];
        if (!['manual', 'test', 'epo', 'pres'].includes(a.kind)) { add('fehler', aw, `Art „${a.kind}“ unbekannt`); continue; }
        if (!isObj(body)) { add('fehler', aw, 'Inhalt fehlt'); continue; }
        if (a.kind === 'manual') {
          if (!isObj(body.grades)) add('fehler', aw, 'Noten fehlen');
          else {
            orphan(body.grades, aw);
            for (const g of Object.values(body.grades)) if (g && g.p !== undefined && g.p !== null && !(g.p >= 0 && g.p <= 15)) add('fehler', aw, `Note ${g.p} außerhalb 0–15`);
          }
        } else if (a.kind === 'test') {
          if (!Array.isArray(body.tasks) || !isObj(body.results)) { add('fehler', aw, 'Aufgaben oder Ergebnisse fehlen'); continue; }
          const tids = dup(body.tasks, 'Aufgabe', aw);
          const pids = new Set((body.parts || []).map((x) => x.id));
          if (body.parts) for (const t of body.tasks) if (t.partId && !pids.has(t.partId)) add('hinweis', aw, `Aufgabe ${t.name} gehört zu keinem vorhandenen Teil (zählt zum ersten Teil)`);
          orphan(body.results, aw);
          let unknown = 0;
          for (const r of Object.values(body.results)) for (const k of Object.keys((r && r.scores) || {})) if (!tids.has(k)) unknown++;
          if (unknown) add('hinweis', aw, `${unknown} Punktwert(e) zu gelöschten Aufgaben (zählen nicht)`);
          if (a.makeupOf && !G.makeupTarget(c, a)) add('hinweis', aw, 'Nachschreibtermin ohne vorhandene Original-Arbeit (zählt als eigener Test)');
          const ms = G.makeupsOf(c, a);
          if (ms.length) {
            const lvl = G.courseLevel(c);
            const both = [...sids].filter((sid) => G.testResult(body, sid, lvl).p !== null && ms.some((m) => G.hasTestEntry(m.test, sid))).length;
            if (both) add('hinweis', aw, `${both} Person(en) mit Note in der Arbeit und Eintrag im Nachschreibtermin (es zählt der Nachschreibtermin)`);
          }
        } else if (a.kind === 'epo') {
          if (!Array.isArray(body.lessons) || !isObj(body.entries)) { add('fehler', aw, 'Stunden oder Einträge fehlen'); continue; }
          orphan(body.entries, aw);
          const top = G.maxPoints(G.courseLevel(c));
          if (body.table && (!Array.isArray(body.table.mins) || body.table.mins.length <= top || !body.table.mins.slice(1, top + 1).every((m) => Number.isFinite(Number(m)))))
            add('fehler', aw, 'Umrechnung Prozent → Note unvollständig');
        } else if (a.kind === 'pres') {
          if (!Array.isArray(body.criteria) || !isObj(body.results)) { add('fehler', aw, 'Kriterien oder Ergebnisse fehlen'); continue; }
          dup(body.criteria, 'Kriterium', aw);
          orphan(body.results, aw);
          for (const g of body.groups || []) {
            const n = (g.members || []).filter((x) => !sids.has(x)).length;
            if (n) add('hinweis', aw, `Gruppe „${g.name}“: ${n} nicht mehr vorhandene Person(en)`);
          }
        }
      }
      for (const [h, ov] of Object.entries(c.overrides || {})) {
        if (h !== 'Jahr' && !halves.has(h)) add('fehler', where, `gesetzte Noten für Halbjahr „${h}“, das zum Jahrgang nicht passt`);
        orphan(ov, `gesetzte Noten ${h}`);
      }
      const aids = new Set(c.assessments.map((a) => a.id));
      const draw = c.draw || {};
      orphan(draw.out, 'Ziehen (Pool)');
      for (const e of draw.history || []) if (e.aid && !aids.has(e.aid)) add('hinweis', where, `Ziehung vom ${e.date}: Notenspalte wurde gelöscht`);
      for (const p of draw.pools || []) {
        if (!p || !p.id) { add('fehler', where, 'Ziehen: Pool ohne id'); continue; }
        if (!aids.has(p.aid)) add('hinweis', where, `Pool „${p.name}“: Notenspalte wurde gelöscht`);
        orphan(p.out, `Pool „${p.name}“`);
      }
      for (const gs of c.groupSets || []) {
        const n = (gs.groups || []).reduce((k, g) => k + (g.members || []).filter((x) => !sids.has(x)).length, 0);
        if (n) add('hinweis', where, `Gruppen „${gs.name}“: ${n} nicht mehr vorhandene Person(en)`);
      }
      for (const sp of c.seatingPlans || []) orphan(sp.pos, `Sitzplan „${sp.name}“`);
    }
    // 2.8: eigene EPO-Vorlagen
    const st = db.settings || {};
    if (st.epoPresets !== undefined) {
      if (!Array.isArray(st.epoPresets)) add('fehler', 'Einstellungen', 'EPO-Vorlagen sind keine Liste');
      else {
        dup(st.epoPresets, 'EPO-Vorlage', 'Einstellungen');
        for (const x of st.epoPresets) {
          if (!x || !['sek1', 'mss'].includes(x.level)) add('fehler', 'Einstellungen', `EPO-Vorlage „${(x && x.name) || '?'}“ ohne gültige Stufe`);
          else if (!Array.isArray(x.mins) || x.mins.length < 16 || !x.mins.every((m) => Number.isFinite(Number(m)))) add('fehler', 'Einstellungen', `EPO-Vorlage „${x.name}“: Schwellen unvollständig`);
        }
      }
    }
    // 2.9: Kompetenzkataloge, Katalog am Kurs, Kennungen an Aufgaben
    if (st.competencyCatalogs !== undefined) {
      if (!Array.isArray(st.competencyCatalogs)) add('fehler', 'Einstellungen', 'Kompetenzkataloge sind keine Liste');
      else {
        dup(st.competencyCatalogs, 'Kompetenzkatalog', 'Einstellungen');
        for (const c of db.courses) {
          if (!c.catalogId) continue;
          const where = `${c.klasse || '?'} ${c.fach || ''}`.trim();
          const cat = st.competencyCatalogs.find((x) => x && x.id === c.catalogId);
          if (!cat) { add('hinweis', where, `Kompetenzkatalog „${c.catalogId}“ gibt es nicht mehr`); continue; }
          const known = new Set(NM.competencies.entries(cat).map((e) => e.id));
          let unknown = 0;
          for (const a of c.assessments || []) if (a.kind === 'test' && a.test) for (const t of a.test.tasks || []) for (const id of t.competencies || []) if (!known.has(id)) unknown++;
          if (unknown) add('hinweis', where, `${unknown} Kompetenz-Kennung(en) an Aufgaben, die im Katalog „${cat.name}“ fehlen`);
        }
      }
    }
    for (const lvl of ['sek1', 'mss']) {
      const id = st.epoDefault && st.epoDefault[lvl];
      if (id && !G.epoPresetList(st, lvl, 50).some((x) => x.id === id)) add('hinweis', 'Einstellungen', `Standardvorlage für neue EPO-Blöcke (${lvl === 'mss' ? 'MSS' : 'Sek I'}) gibt es nicht mehr (es gilt „0 = befriedigend“)`);
    }
    return out;
  }

  /**
   * Reiter-ids in der gespeicherten Reihenfolge. Unbekannte ids in order fallen weg; Reiter, die in
   * order fehlen (z. B. neu in einer späteren Version), kommen hinter ihren Vorgänger aus der Standardreihenfolge.
   */
  // ---------- Module und Vorlagen (seit 2.34, PLANUNG.md AY) ----------

  /** Reiter, die sich ausschalten lassen („Kurs & Schüler“ und „Einstellungen“ bleiben immer). */
  const OPTIONAL_TABS = ['tests', 'epo', 'pres', 'draw', 'random', 'groups', 'overview', 'competencies', 'seating'];
  /** Module ohne eigenen Reiter: abgeschaltet verschwinden nur die Einstiege, vorhandene Daten bleiben. */
  const MODULES = ['moodle', 'scripto'];
  /** Vorlagen beim Anlegen und in den Einstellungen: on = eingeschaltete Reiter und Module. */
  const PRESETS = [
    { id: 'noten', name: 'Nur Noten', text: 'Tests, Mitarbeit/EPO und Notenübersicht', on: ['tests', 'epo', 'overview'] },
    { id: 'unterricht', name: 'Noten und Unterricht', text: 'dazu Präsentationen, Ziehen, Tools, Gruppen und Sitzplan', on: ['tests', 'epo', 'overview', 'pres', 'draw', 'random', 'groups', 'seating'] },
    { id: 'werkzeuge', name: 'Unterrichtswerkzeuge ohne Noten', text: 'Ziehen, Tools, Gruppen und Sitzplan', on: ['draw', 'random', 'groups', 'seating'] },
    { id: 'alles', name: 'Alles', text: 'alle Reiter, dazu Kompetenzen, Moodle-Import und OrdoScripto', on: OPTIONAL_TABS.concat(MODULES) },
  ];

  /** Standard für alle Kurse: Reiter oder Modul eingeschaltet? (fehlt = an) */
  function featureOn(settings, id) {
    const map = MODULES.includes(id) ? settings.modules : settings.tabs;
    return !map || map[id] !== false;
  }

  /** Reiter oder Modul als Standard ein- oder ausschalten (aus = false, an = Eintrag weg). */
  function setFeature(settings, id, on) {
    const key = MODULES.includes(id) ? 'modules' : 'tabs';
    settings[key] = settings[key] || {};
    if (on) delete settings[key][id];
    else settings[key][id] = false;
  }

  /** Vorlage anwenden: setzt alle Reiter und Module; Reihenfolge und Abweichungen je Kurs bleiben. */
  function applyPreset(settings, presetId) {
    const p = PRESETS.find((x) => x.id === presetId);
    if (!p) return false;
    for (const id of OPTIONAL_TABS.concat(MODULES)) setFeature(settings, id, p.on.includes(id));
    return true;
  }

  /** Zu welcher Vorlage passt die Auswahl? id oder null („Eigene Auswahl“). */
  function presetOf(settings) {
    const all = OPTIONAL_TABS.concat(MODULES);
    const p = PRESETS.find((x) => all.every((id) => featureOn(settings, id) === x.on.includes(id)));
    return p ? p.id : null;
  }

  function orderTabs(defaults, order) {
    const out = (order || []).filter((id, i, a) => defaults.includes(id) && a.indexOf(id) === i);
    defaults.forEach((id, i) => {
      if (out.includes(id)) return;
      let at = 0;
      for (let k = i - 1; k >= 0; k--) {
        const j = out.indexOf(defaults[k]);
        if (j >= 0) { at = j + 1; break; }
      }
      out.splice(at, 0, id);
    });
    return out;
  }

  /** Reiter id in der Liste order um delta Plätze verschieben (Ergebnis: neue Liste). */
  // Werkzeuge im Reiter „Tools“ (Standardreihenfolge)
  const TOOL_IDS = ['timer', 'number', 'people', 'dice', 'cards', 'terms'];

  /** Daten des Werkzeugs „Begriffe in Gruppen“ mit gültigen Werten (seit 2.20). */
  function cleanTermTool(t) {
    t = t && typeof t === 'object' ? t : {};
    const strs = (x) => (Array.isArray(x) ? x.filter((v) => typeof v === 'string' && v.trim()) : []);
    const n = Math.round(Number(t.n));
    const last = Array.isArray(t.last) ? t.last.filter(Array.isArray).map(strs) : null;
    return Object.assign({}, t, { terms: strs(t.terms), mode: t.mode === 'size' ? 'size' : 'count', n: n >= 1 && n <= 99 ? n : 3, last: last && last.length ? last : null });
  }

  /** Werkzeuge eines Kurses in seiner Reihenfolge: [{ id, on }]. Unbekannte ids fallen weg, neue Werkzeuge sind an. */
  function toolList(course) {
    const t = (course && course.tools) || {};
    const off = new Set(t.off || []);
    return orderTabs(TOOL_IDS, t.order || []).map((id) => ({ id, on: !off.has(id) }));
  }

  /** Setzt Reihenfolge und An/Aus aus einer Liste [{ id, on }]; Standardwerte werden als leere Listen gespeichert. */
  function setTools(course, list) {
    const order = list.map((x) => x.id);
    course.tools = Object.assign({}, course.tools, {
      order: order.join() === TOOL_IDS.join() ? [] : order,
      off: list.filter((x) => !x.on).map((x) => x.id),
    });
  }

  function moveTab(order, id, delta) {
    const out = order.slice();
    const i = out.indexOf(id);
    const j = Math.max(0, Math.min(out.length - 1, i + delta));
    if (i < 0 || i === j) return out;
    out.splice(i, 1);
    out.splice(j, 0, id);
    return out;
  }

  /** Jahrgang für einen MSS-Kurs: 11, 12 oder 13 aus „Klasse / Stufe“ (z. B. „MSS 12“), sonst 11. */
  function mssJahrgang(course) {
    const m = /(?:^|\D)(1[123])(?:\D|$)/.exec(course.klasse || '');
    return m ? Number(m[1]) : 11;
  }

  /**
   * Jahrgang setzen und Leistungen, gesetzte Noten und Ziehungen auf die neuen Halbjahre umhängen
   * (z. B. HJ1/HJ2 → 11/1, 11/2). Noten sind intern Punkte und bleiben unverändert.
   * Wechselt die Stufe (Sek I ↔ MSS), bekommen Tests/EPO-Blöcke mit Standardwerten die Standardwerte der neuen Stufe.
   */
  function setJahrgang(course, j, settings) {
    const from = G.courseLevel(course);
    const to = G.courseLevel({ jahrgang: j });
    if (from !== to && settings) adoptLevelDefaults(course, from, to, settings);
    const oldHalves = G.halvesFor(course);
    const newHalves = G.halvesFor({ jahrgang: j });
    const map = (half) => newHalves[Math.min(Math.max(0, oldHalves.indexOf(half)), newHalves.length - 1)];
    for (const a of course.assessments || []) a.half = map(a.half);
    for (const e of (course.draw && course.draw.history) || []) e.half = map(e.half);
    for (const d of Object.values(course.attendance || {})) if (d && typeof d === 'object') d.half = map(d.half);
    const old = course.overrides || {};
    const ov = {};
    oldHalves.forEach((x, i) => {
      if (old[x] && newHalves[i]) ov[newHalves[i]] = old[x];
    });
    if (old.Jahr && j <= 11) ov.Jahr = old.Jahr;
    course.overrides = ov;
    course.jahrgang = j;
  }

  /** LIMIT von Tests und EPO-Blöcken sowie die EPO-Umrechnung umstellen – nur wo noch der Standard der alten Stufe gilt. */
  function adoptLevelDefaults(course, from, to, settings) {
    const limit = (level) => Number(level === 'mss' ? settings.limitMss : settings.limitSek1);
    for (const a of course.assessments || []) {
      if (a.test && Number(a.test.limit) === limit(from)) a.test.limit = limit(to);
      if (a.epo) {
        // eingebaute Vorlage der alten Stufe → dieselbe Vorlage der neuen Stufe; eigene Tabellen bleiben
        const cur = a.epo.table ? G.epoCurrentPreset(a.epo, {}, from) : { id: 'test' };
        if (Number(a.epo.limit) === limit(from)) a.epo.limit = limit(to);
        if (cur) a.epo.table = G.epoPresetTable(cur.id, to, a.epo.limit);
      }
    }
  }

  function newCourse(yearId, { klasse = '', fach = '', jahrgang = 5, type = 'sek1' } = {}) {
    const t = G.COURSE_TYPES[type];
    return {
      id: uid(),
      yearId,
      klasse,
      fach,
      jahrgang,
      type,
      wKa: t.ka,
      wOther: t.other,
      wHalf1: 1,
      wHalf2: 2,
      students: [],
      assessments: [],
      overrides: {},
      comments: {},
      note: '',
      einstufung: { gk: 'GK', lk: 'LK' }[type] || 'U', // seit 1.42: 'U' (undifferenziert) | 'G' | 'E' | 'E1' | 'E2', seit 1.43.1 auch 'GK' | 'LK' (MSS); je Person abweichend in student.einstufung
      attendance: {}, // seit 1.45: Fehlzeiten { "<Datum>": { half, hours, abs: { "<sid>": "a" | "e" | "u" } } }
    };
  }

  // ---------- Einstufung (Leistungsdifferenzierung) ----------

  const EINSTUFUNGEN = [
    ['U', 'undifferenziert'],
    ['G', 'G-Kurs'],
    ['E', 'E-Kurs'],
    ['E1', 'E1-Kurs'],
    ['E2', 'E2-Kurs'],
    ['GK', 'Grundkurs'],
    ['LK', 'Leistungskurs'],
  ];
  const EINSTUFUNG_IDS = EINSTUFUNGEN.map(([k]) => k);
  // Auswahl je Stufe; undifferenziert gibt es in beiden
  const EINSTUFUNG_MSS = ['U', 'GK', 'LK'];

  /** Einstufungen zur Auswahl für den Kurs (Sek I: U, G, E, E1, E2; MSS: U, GK, LK); ein schon gesetzter Wert der anderen Stufe bleibt wählbar. */
  function einstufungenFor(c, current) {
    const mss = Number(c.jahrgang) >= 11;
    return EINSTUFUNGEN.filter(([k]) => k === current || (mss ? EINSTUFUNG_MSS.includes(k) : k === 'U' || !EINSTUFUNG_MSS.includes(k)));
  }

  /** Einstufung des Kurses (fehlt oder ungültig → undifferenziert). */
  function courseEinstufung(c) {
    return EINSTUFUNG_IDS.includes(c.einstufung) ? c.einstufung : 'U';
  }

  /** Einstufung einer Person: eigene Abweichung, sonst die des Kurses. */
  function studentEinstufung(c, s) {
    return EINSTUFUNG_IDS.includes(s.einstufung) ? s.einstufung : courseEinstufung(c);
  }

  /** Einstufung einer Person setzen; gleich wie der Kurs → keine Abweichung gespeichert. */
  function setStudentEinstufung(c, s, v) {
    if (!EINSTUFUNG_IDS.includes(v) || v === courseEinstufung(c)) delete s.einstufung;
    else s.einstufung = v;
  }

  /**
   * MSS-Kursart (Grund-/Leistungskurs) in die Einstufung des Kurses übernehmen, solange diese
   * undifferenziert, GK oder LK ist. Abweichungen einzelner Personen bleiben (gemeinsame GK/LK-Kurse).
   */
  function einstufungFromType(c) {
    const v = { gk: 'GK', lk: 'LK' }[c.type];
    if (v && EINSTUFUNG_MSS.includes(courseEinstufung(c))) setCourseEinstufung(c, v, { keep: true });
  }

  /** Einstufung des Kurses setzen: gilt für alle; keep = Abweichungen einzelner Personen behalten. */
  function setCourseEinstufung(c, v, { keep = false } = {}) {
    c.einstufung = EINSTUFUNG_IDS.includes(v) ? v : 'U';
    for (const s of c.students) if (!keep || s.einstufung === c.einstufung) delete s.einstufung;
  }

  function courseTitle(c) {
    return [c.klasse, c.fach].filter(Boolean).join(' ') || 'Neuer Kurs';
  }

  function sortStudents(list) {
    return list.slice().sort((a, b) => (a.last || '').localeCompare(b.last || '', 'de') || (a.first || '').localeCompare(b.first || '', 'de'));
  }

  function activeStudents(c) {
    return sortStudents(c.students.filter((s) => s.active !== false));
  }

  /** Personen, die in Statistiken zählen (Notenspiegel, Schnitte, Drittelparagraph): aktiv und ohne I-Status. */
  function statStudents(c) {
    return activeStudents(c).filter((s) => !s.iStatus);
  }

  function studentName(s) {
    return [s.last, s.first].filter(Boolean).join(', ');
  }

  /**
   * Namensliste einfügen: je Zeile "Nachname, Vorname", "Nachname<TAB>Vorname"
   * oder "Vorname Nachname".
   */
  function parseNames(text) {
    const out = [];
    for (const raw of String(text).split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      let last = '';
      let first = '';
      if (line.includes('\t')) {
        const parts = line.split('\t').map((s) => s.trim()).filter(Boolean);
        if (parts.length >= 2 && /^\d+$/.test(parts[0])) parts.shift(); // laufende Nummer
        [last, first] = [parts[0] || '', parts.slice(1).join(' ')];
      } else if (line.includes(',')) {
        const i = line.indexOf(',');
        last = line.slice(0, i).trim();
        first = line.slice(i + 1).trim();
      } else {
        const parts = line.split(/\s+/);
        if (parts.length === 1) last = parts[0];
        else {
          last = parts.pop();
          first = parts.join(' ');
        }
      }
      if (last || first) out.push({ id: uid(), last, first, active: true });
    }
    return out;
  }

  function newManual(half, cat, name) {
    return { id: uid(), kind: 'manual', half, cat, name, date: todayISO(), weight: 1, manual: { grades: {} } };
  }

  function newTest(course, half, settings) {
    const level = G.courseLevel(course);
    return {
      id: uid(),
      kind: 'test',
      half,
      cat: course.type !== 'noka' && settings && settings.testCat === 'ka' ? 'ka' : 'other',
      name: 'Neuer Test',
      date: todayISO(),
      weight: 1,
      test: {
        limit: level === 'mss' ? settings.limitMss : settings.limitSek1,
        precision: settings.precision,
        tasks: [
          { id: uid(), name: 'A1', max: 5 },
          { id: uid(), name: 'A2', max: 5 },
        ],
        custom: {},
        results: {},
        note: '',
      },
    };
  }

  /** Nachschreibtermin zu einem Test: Aufgaben, Teile und Schlüssel als Vorlage, ohne Ergebnisse und Moodle-Daten. */
  function newMakeup(course, orig) {
    const test = JSON.parse(JSON.stringify(orig.test));
    test.results = {};
    test.note = '';
    delete test.moodle;
    delete test.scripto; // IDs für OrdoScripto liest der Nachschreibtermin aus der Arbeit (NM.scripto.dataOf)
    for (const part of test.parts || []) delete part.moodle;
    const a = { id: uid(), kind: 'test', half: orig.half, cat: orig.cat, name: orig.name + ' – Nachschreibtermin', date: todayISO(), weight: orig.weight, makeupOf: orig.id, test };
    if (orig.ungraded) a.ungraded = true;
    return a;
  }

  /** Halbjahr, Bereich, Gewicht und „nicht gewertet“ der Nachschreibtermine an die Original-Arbeit angleichen. */
  function syncMakeups(course) {
    const ids = new Set((course.assessments || []).map((x) => x.id));
    for (const a of course.assessments || []) {
      if (a.makeupOf && !ids.has(a.makeupOf)) delete a.makeupOf; // Original-Arbeit gelöscht: eigener Test
      const o = G.makeupTarget(course, a);
      if (!o) continue;
      a.half = o.half;
      a.cat = o.cat;
      a.weight = o.weight;
      if (o.ungraded) a.ungraded = true;
      else delete a.ungraded;
    }
  }

  function newEpo(course, half, settings) {
    const level = G.courseLevel(course);
    const limit = level === 'mss' ? settings.limitMss : settings.limitSek1;
    return {
      id: uid(),
      kind: 'epo',
      half,
      cat: 'other',
      name: 'EPO',
      date: todayISO(),
      weight: 1,
      epo: newEpoBody(level, limit, settings),
    };
  }

  /** Inhalt eines neuen EPO-Blocks mit der Standardvorlage der Stufe. „Wie Testschlüssel“ als Standard ist bewusst gewählt: kein Hinweis. */
  function newEpoBody(level, limit, settings) {
    const epo = { limit, lessons: [], entries: {} };
    const pre = G.epoStandardPreset(settings, level, limit);
    G.epoApplyPreset(epo, pre);
    if (pre.id === 'test') epo.keepTable = true;
    return epo;
  }

  /** Neue Präsentationsbewertung; criteria: Kriterien (Kopie aus dem Pool, mit eigener id). */
  function newPres(course, half, settings, criteria = []) {
    const level = G.courseLevel(course);
    return {
      id: uid(),
      kind: 'pres',
      half,
      cat: 'other',
      name: 'Präsentation',
      date: todayISO(),
      weight: 1,
      pres: {
        limit: level === 'mss' ? settings.limitMss : settings.limitSek1,
        custom: {},
        criteria: criteria.map((c) => presCriterion(c)),
        results: {},
      },
    };
  }

  /** Kriterium für eine Bewertung aus einem Pool-Eintrag (oder einem Kriterium einer früheren Bewertung). */
  function presCriterion(c) {
    const out = { id: uid(), poolId: c.poolId || c.id, group: c.group || '', name: c.name, desc: Object.assign({}, c.desc || {}), weight: Number(c.weight) > 0 ? Number(c.weight) : 1 };
    if (c.scope === 'person') out.scope = 'person'; // bei Gruppenpräsentationen je Person bewertet
    return out;
  }

  /** Vorlage aus Kriterien (einer Bewertung oder aus dem Pool): Reihenfolge, Gewichte und Stufen werden kopiert. */
  function newPresTemplate(name, criteria) {
    return { id: uid(), name, criteria: criteria.map((c) => Object.assign({ poolId: c.poolId || c.id, group: c.group || '', name: c.name, desc: Object.assign({}, c.desc || {}), weight: Number(c.weight) > 0 ? Number(c.weight) : 1 }, c.scope === 'person' ? { scope: 'person' } : {})) };
  }

  function kindLabel(a) {
    return a.kind === 'test' ? 'Test' : a.kind === 'epo' ? 'EPO' : a.kind === 'pres' ? 'Präsentation' : 'Note';
  }

  // ---------- Demo-Daten (nur index.html?demo) ----------

  // Personensymbol (Kopf und Schultern): Platzhalter für Personen ohne Foto, in der Demo als Foto
  const PERSON_ICON =
    'data:image/svg+xml,' +
    encodeURIComponent(
      "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 160'><rect width='160' height='160' fill='#e6e9ee'/>" +
        "<circle cx='80' cy='60' r='30' fill='#2b2f36'/><path d='M20 160c0-38 27-62 60-62s60 24 60 62z' fill='#2b2f36'/></svg>"
    );

  function demoDb() {
    const db = newDb();
    // erfundene Schule ohne Logo (echte Angaben stehen nur in der verschlüsselten Datenbank)
    db.settings.print = { schoolName: 'Beispielschule', teacher: 'M. Muster', logo: '' };
    const year = db.years[0];
    const names = ['Becker, Lea', 'Demir, Can', 'Fischer, Mia', 'Hoffmann, Paul', 'Jung, Emma', 'Klein, Noah', 'Lang, Sophie', 'Meyer, Ben', 'Neumann, Lina', 'Schmitt, Finn', 'Wagner, Ella', 'Weber, Luis'];
    const c8 = newCourse(year.id, { klasse: '8b', fach: 'Mathe', jahrgang: 8, type: 'sek1' });
    c8.students = parseNames(names.join('\n'));
    const t = newTest(c8, 'HJ1', db.settings);
    t.name = 'KA 1 – Terme';
    t.cat = 'ka';
    t.test.precision = 0.5; // Demo-Daten enthalten halbe Punkte
    t.test.tasks = [
      { id: 'a1', name: 'A1a', max: 4 },
      { id: 'a2', name: 'A1b', max: 6 },
      { id: 'a3', name: 'A2', max: 10 },
      { id: 'a4', name: 'A3', max: 8 },
      { id: 'a5', name: 'Bonus', max: 3, bonus: true },
    ];
    // 2.9: Kompetenzkatalog (Vorlage Mathe Sek I) und Kompetenzen je Aufgabe
    c8.catalogId = NM.competencies.addFromTemplate(db, 'mathe-sek1').id;
    const comp = { a1: ['M-K6', 'M-L1'], a2: ['M-K6', 'M-L1'], a3: ['M-K1', 'M-L3'], a4: ['M-K4', 'M-L3'], a5: ['M-K3'] };
    for (const task of t.test.tasks) task.competencies = comp[task.id];
    c8.students.forEach((s, i) => {
      const f = 1 - i / 14;
      t.test.results[s.id] = { scores: { a1: Math.round(4 * f), a2: Math.round(6 * f * 2) / 2, a3: Math.round(10 * f), a4: Math.round(8 * (f - 0.1) * 2) / 2, a5: i % 4 === 0 ? 2 : '' } };
    });
    t.test.results[c8.students[11].id] = { status: 'nachschreiben' };
    c8.assessments.push(t);
    const ns = newMakeup(c8, t);
    ns.date = t.date;
    ns.test.results[c8.students[11].id] = { scores: { a1: 3, a2: 4, a3: 7, a4: 5, a5: '' } };
    c8.assessments.push(ns);
    // 2.11: Kompetenztest (nicht gewertet) vor der Arbeit, für den Reiter „Kompetenzen“
    const kt = newTest(c8, 'HJ1', db.settings);
    kt.name = 'Kompetenztest Terme';
    kt.date = '2026-09-03';
    kt.ungraded = true;
    kt.test.tasks = [
      // 2.38: Teile der Leitideen (L1.1 mit zwei Aufgaben, L3.1 mit einer → „wenig Daten“)
      { id: 'k1', name: 'K1', max: 2, competencies: ['M-L1.1'] },
      { id: 'k2', name: 'K2', max: 4, competencies: ['M-L1.1', 'M-K5'] },
      { id: 'k3', name: 'K3', max: 4, competencies: ['M-K2', 'M-L3.1'] },
      { id: 'k4', name: 'K4', max: 2, competencies: ['M-K1'] },
    ];
    c8.students.forEach((s, i) => {
      if (i === 5) return; // eine Person ohne Eintrag
      kt.test.results[s.id] = i === 9 ? { status: 'fehlt' } : { scores: { k1: [2, 2, 1, 2, 0, 0, 2, 1, 2, 0, 1, 2][i], k2: [4, 3, 2, 4, 1, 0, 3, 2, 4, 0, 1, 3][i], k3: [4, 2, 1, 3, 2, 0, 4, 1, 3, 0, 2, 1][i], k4: [2, 1, 0, 2, 1, 0, 1, 0, 2, 0, 1, 0][i] } };
    });
    c8.assessments.splice(c8.assessments.indexOf(t), 0, kt);
    const hue = newManual('HJ1', 'other', 'HÜ 1');
    c8.students.forEach((s, i) => (hue.manual.grades[s.id] = { p: Math.max(0, 14 - i) }));
    c8.assessments.push(hue);
    const heft = newManual('HJ1', 'other', 'Heft');
    heft.weight = 2;
    c8.students.forEach((s, i) => (heft.manual.grades[s.id] = { p: [14, 11, 12, 8, 10, 9, 13, 5, 7, 11, 6, 9][i] }));
    c8.assessments.push(heft);
    const e = newEpo(c8, 'HJ1', db.settings);
    e.name = 'EPO Sep–Okt';
    const syms = ['++', '+', '+', '0', '+', '-', '0', '++'];
    for (let l = 0; l < 6; l++) e.epo.lessons.push({ id: 'l' + l, date: `2026-09-${String(8 + l * 3).padStart(2, '0')}` });
    c8.students.forEach((s, i) => {
      e.epo.entries[s.id] = {};
      e.epo.lessons.forEach((l, j) => (e.epo.entries[s.id][l.id] = Object.assign({ r: (i * 5 + j) % 17 === 3 ? 'k' : syms[(i + j) % syms.length], hw: (i + j) % 9 === 0 ? 'h' : '' }, (i + 2 * j) % 13 === 5 ? { m: 1 } : {})));
    });
    c8.assessments.push(e);
    // Präsentationen im 2. Halbjahr (Kriterien aus dem Startbestand)
    const pr = newPres(c8, 'HJ2', db.settings, db.criteriaPool.filter((x) => ['Fachliche Richtigkeit', 'Gliederung', 'Freies Sprechen', 'Übersichtlichkeit', 'Fragen beantworten'].includes(x.name)));
    pr.name = 'Referat Statistik';
    pr.pres.criteria[0].weight = 2;
    const topics = ['Mittelwert', 'Median', 'Boxplot', 'Streuung', 'Diagramme', 'Umfragen'];
    c8.students.slice(0, 6).forEach((s, i) => {
      pr.pres.results[s.id] = { topic: topics[i], date: `2026-11-${String(10 + i).padStart(2, '0')}`, scores: Object.fromEntries(pr.pres.criteria.map((c, j) => [c.id, Math.max(0, 3 - ((i + j) % 4))])) };
    });
    c8.assessments.push(pr);
    // Präsentation aus einer Standardvorlage
    const hw = newPres(c8, 'HJ2', db.settings, db.presTemplates.find((x) => x.name === 'Hausaufgaben vorstellen').criteria);
    hw.name = 'HA vorstellen';
    c8.students.slice(4, 10).forEach((s, i) => {
      hw.pres.results[s.id] = { date: `2026-11-${String(17 + i).padStart(2, '0')}`, scores: Object.fromEntries(hw.pres.criteria.map((c, j) => [c.id, [3, 2, 3, 1, 2, 3][(i + j) % 6]])) };
    });
    c8.assessments.push(hw);
    // Gruppenpräsentation: Inhalt und Medien für die Gruppe, Vortrag je Person; eine Abweichung
    const gp = newPres(c8, 'HJ2', db.settings, db.criteriaPool.filter((x) => ['Fachliche Richtigkeit', 'Gliederung', 'Übersichtlichkeit', 'Freies Sprechen', 'Blickkontakt', 'Fragen beantworten'].includes(x.name)));
    gp.name = 'Gruppenpräsentation Zufall';
    gp.pres.groupMode = 'mixed';
    gp.pres.criteria[0].weight = 2;
    for (const c of gp.pres.criteria) if (['Freies Sprechen', 'Blickkontakt', 'Fragen beantworten'].includes(c.name)) c.scope = 'person';
    const gs = c8.students;
    gp.pres.groups = [
      { id: 'gr1', name: 'Gruppe 1', topic: 'Laplace-Experimente', members: [gs[0].id, gs[3].id, gs[6].id], scores: {} },
      { id: 'gr2', name: 'Gruppe 2', topic: 'Baumdiagramme', members: [gs[1].id, gs[4].id, gs[7].id, gs[10].id], scores: {} },
      { id: 'gr3', name: 'Gruppe 3', topic: 'Simulation', members: [gs[2].id, gs[5].id, gs[8].id], scores: {} },
    ];
    gp.pres.groups.forEach((g, gi) => {
      gp.pres.criteria.forEach((c, j) => {
        if (c.scope !== 'person') g.scores[c.id] = [3, 2, 2, 3, 1][(gi + j) % 5];
      });
      g.members.forEach((sid, mi) => {
        gp.pres.results[sid] = { scores: Object.fromEntries(gp.pres.criteria.filter((c) => c.scope === 'person').map((c, j) => [c.id, Math.max(0, 3 - ((gi + mi + j) % 4))])) };
      });
    });
    gp.pres.results[gs[4].id].scores[gp.pres.criteria[0].id] = 1; // Abweichung: fachlich schwächer als die Gruppe
    gp.pres.results[gs[4].id].note = 'Fachteil unsicher, bei Nachfragen Lücken.';
    gp.pres.results[gs[8].id] = { status: 'fehlt' };
    c8.assessments.push(gp);
    // Klassenarbeit in zwei Teilen, gemeinsam bepunktet (ein Schlüssel über alle Punkte)
    const t2 = newTest(c8, 'HJ2', db.settings);
    t2.name = 'KA 2 – Geometrie';
    t2.cat = 'ka';
    t2.test.precision = 0.5;
    t2.test.partMode = 'sum';
    t2.test.parts = [
      { id: 'pt1', name: 'Ohne Hilfsmittel', weight: 1 },
      { id: 'pt2', name: 'Mit Hilfsmitteln', weight: 1 },
    ];
    t2.test.tasks = [
      { id: 'g1', name: 'A1', max: 4, partId: 'pt1' },
      { id: 'g2', name: 'A2', max: 6, partId: 'pt1' },
      { id: 'g3', name: 'A3', max: 8, partId: 'pt2' },
      { id: 'g4', name: 'A4', max: 10, partId: 'pt2' },
      { id: 'g5', name: 'Bonus', max: 2, bonus: true, partId: 'pt2' },
    ];
    c8.students.forEach((s, i) => {
      const f = 1 - ((i * 5) % 12) / 15;
      t2.test.results[s.id] = { scores: { g1: Math.round(4 * f), g2: Math.round(6 * f * 2) / 2, g3: Math.round(8 * (f - 0.05) * 2) / 2, g4: Math.round(10 * f), g5: i % 3 === 0 ? 1 : '' } };
    });
    c8.assessments.push(t2);

    // Gruppeneinteilung mit Aufträgen und einer Regel
    const st = c8.students;
    c8.groupRules = { apart: [[st[1].id, st[7].id]], together: [] };
    c8.groupSets = [
      {
        id: 'gs1',
        name: 'Stationenlernen Prozent',
        date: '2026-10-12',
        opts: { by: 'size', n: 3, mode: 'mixed', vary: true },
        groups: [
          { id: 'gg1', name: 'Gruppe 1', task: 'Station 1: Grundwert', members: [st[0].id, st[5].id, st[10].id] },
          { id: 'gg2', name: 'Gruppe 2', task: 'Station 2: Prozentwert', members: [st[1].id, st[6].id, st[9].id] },
          { id: 'gg3', name: 'Gruppe 3', task: 'Station 3: Prozentsatz', members: [st[2].id, st[7].id, st[8].id] },
          { id: 'gg4', name: 'Gruppe 4', task: 'Station 4: Zinsen', members: [st[3].id, st[4].id, st[11].id] },
        ],
      },
    ];

    const c12 = newCourse(year.id, { klasse: 'MSS 12', fach: 'M LK', jahrgang: 12, type: 'lk' });
    c12.students = parseNames(names.slice(0, 9).join('\n'));
    const k = newTest(c12, '12/1', db.settings);
    k.name = 'Kursarbeit 1';
    k.cat = 'ka';
    k.test.tasks = [
      { id: 'b1', name: 'A1', max: 12 },
      { id: 'b2', name: 'A2', max: 18 },
      { id: 'b3', name: 'A3', max: 15 },
    ];
    c12.students.forEach((s, i) => (k.test.results[s.id] = { scores: { b1: 12 - i, b2: 18 - i * 1.5, b3: 15 - i * 2 } }));
    c12.assessments.push(k);
    // Kursarbeit in drei Teilen, getrennt benotet (Gesamtnote = gewichteter Schnitt der Teilnoten)
    const k2 = newTest(c12, '12/1', db.settings);
    k2.name = 'Kursarbeit 2 – Analysis';
    k2.cat = 'ka';
    k2.test.partMode = 'separate';
    k2.test.parts = [
      { id: 'q1', name: 'Hilfsmittelfrei', weight: 1 },
      { id: 'q2', name: 'Mit GTR', weight: 2 },
      { id: 'q3', name: 'Modellierung', weight: 1 },
    ].map((x) => Object.assign(x, { limit: k2.test.limit, precision: 1, custom: {} }));
    k2.test.tasks = [
      { id: 'c1', name: 'A1', max: 8, partId: 'q1' },
      { id: 'c2', name: 'A2', max: 7, partId: 'q1' },
      { id: 'c3', name: 'A3', max: 15, partId: 'q2' },
      { id: 'c4', name: 'A4', max: 15, partId: 'q2' },
      { id: 'c5', name: 'A5', max: 12, partId: 'q3' },
    ];
    c12.students.forEach((s, i) => {
      const f = 1 - ((i * 4) % 9) / 13;
      k2.test.results[s.id] = { scores: { c1: Math.round(8 * f), c2: Math.round(7 * (f - 0.1)), c3: Math.round(15 * f), c4: Math.round(15 * (f - 0.08)), c5: Math.round(12 * (1.05 - f / 2)) } };
    });
    // Eine Person hat den Modellierungsteil versäumt: Gesamtnote bleibt offen
    const miss = k2.test.results[c12.students[3].id];
    delete miss.scores.c5;
    miss.partStatus = { q3: 'fehlt' };
    c12.assessments.push(k2);
    // Präsentation aus der Standardvorlage „Kurzvortrag (ohne Handout)“
    const kv = newPres(c12, '12/1', db.settings, db.presTemplates.find((x) => x.name === 'Kurzvortrag (ohne Handout)').criteria);
    kv.name = 'Kurzvortrag Extremwerte';
    const kvTopics = ['Hochpunkt', 'Wendepunkt', 'Optimierung', 'Sattelpunkt', 'Randextrema'];
    c12.students.slice(0, 5).forEach((s, i) => {
      kv.pres.results[s.id] = { topic: kvTopics[i], scores: Object.fromEntries(kv.pres.criteria.map((c, j) => [c.id, Math.max(0, 3 - ((i * 2 + j) % 4))])) };
    });
    c12.assessments.push(kv);
    for (const s of [...c8.students, ...c12.students]) s.photo = PERSON_ICON;
    db.courses.push(c8, c12);
    NM.people.ensure(db);
    // Fehlzeiten (1.45): k aus den EPO-Stunden, dazu einige entschuldigte/unentschuldigte
    if (NM.attendance) {
      NM.attendance.fromEpo(c8);
      NM.attendance.dates(c8, 'HJ1').forEach((d, i) => {
        for (const sid of NM.attendance.awaySet(c8, d)) if ((i + sid.length) % 3) NM.attendance.set(c8, d, sid, (i % 2 ? 'e' : 'u'));
      });
    }
    return db;
  }

  /**
   * Note einer Person bei einer Leistung ab- bzw. wieder einschalten (seit 2.18, PLANUNG AN).
   * Tests und Präsentationen: Status „nicht gewertet“ (beim zählenden Termin, Punkte bleiben);
   * EPO-Blöcke und eigene Spalten: a.off. Gibt eine Fehlermeldung zurück oder null.
   */
  function toggleOff(course, a, sid) {
    if (a.kind === 'test' || a.kind === 'pres') {
      const src = G.countingFor(course, a, sid);
      const results = src[src.kind].results;
      const r = results[sid];
      if (r && r.status && r.status !== 'ungewertet') return `Status „${{ fehlt: 'fehlt', nachschreiben: 'nachschreiben', taeuschung: 'Täuschung/Verweigerung' }[r.status] || r.status}“ – bitte im Reiter ändern.`;
      if (r && r.status === 'ungewertet') delete r.status;
      else results[sid] = Object.assign(r || { scores: {} }, { status: 'ungewertet' });
      return null;
    }
    a.off = a.off || {};
    if (a.off[sid]) delete a.off[sid];
    else a.off[sid] = true;
    if (!Object.keys(a.off).length) delete a.off;
    return null;
  }

  NM.model = {
    OPTIONAL_TABS,
    MODULES,
    PRESETS,
    featureOn,
    setFeature,
    applyPreset,
    presetOf,
    toggleOff,
    SCHEMA,
    APP_VERSION,
    POMODORO_DEFAULTS,
    PERSON_ICON,
    NewerSchemaError,
    newDb,
    migrate,
    newCourse,
    EINSTUFUNGEN,
    einstufungenFor,
    einstufungFromType,
    courseEinstufung,
    studentEinstufung,
    setStudentEinstufung,
    setCourseEinstufung,
    setJahrgang,
    mssJahrgang,
    courseTitle,
    cleanPrint,
    sortStudents,
    activeStudents,
    statStudents,
    studentName,
    parseNames,
    newManual,
    newTest,
    newMakeup,
    syncMakeups,
    check,
    orderTabs,
    TOOL_IDS,
    cleanTermTool,
    toolList,
    setTools,
    moveTab,
    newEpo,
    newPres,
    presCriterion,
    defaultCriteriaPool,
    missingDefaultCriteria,
    defaultPresTemplates,
    missingDefaultTemplates,
    newPresTemplate,
    kindLabel,
    demoDb,
  };
})((globalThis.NM = globalThis.NM || {}));
