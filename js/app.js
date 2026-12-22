/* OrdoNota – Anwendungskern: Anmeldung, Speichern, Sperren, Layout, Navigation. */
(function (NM) {
  'use strict';
  const { h, icon, clear, toast, modal, confirmDialog, fmtTime } = NM.util;
  const { Vault } = NM.crypto;
  const S = NM.storage;
  const M = NM.model;

  const DEMO = new URLSearchParams(location.search).has('demo');
  // Der Demo-Modus merkt sich seine Ansicht getrennt, damit er die Ansicht der echten Datenbank nicht überschreibt
  const UI_KEY = DEMO ? 'nm.ui.demo' : 'nm.ui';

  const state = {
    store: null,
    vault: null,
    db: null,
    dirty: false,
    saving: false,
    lastSaved: null,
    saveError: null,
    since: null,
    server: false, // über das Startprogramm gestartet
    ui: loadUi(),
  };

  const TABS = [
    { id: 'course', label: 'Kurs & Schüler' },
    { id: 'tests', label: 'Tests' },
    { id: 'epo', label: 'Mitarbeit/EPO' },
    { id: 'pres', label: 'Präsentationen' },
    { id: 'draw', label: 'Ziehen' },
    { id: 'random', label: 'Tools' }, // bis 1.35 „Zufall“; id bleibt wegen gespeicherter Auswahl
    { id: 'groups', label: 'Gruppen' },
    { id: 'overview', label: 'Notenübersicht' },
    { id: 'competencies', label: 'Kompetenzen' }, // 2.11: nur mit Kompetenzkatalog am Kurs
    { id: 'seating', label: 'Sitzplan' },
    { id: 'settings', label: 'Einstellungen' },
  ];
  // Reiter, die sich ausschalten lassen (Kurs & Schüler und Einstellungen bleiben immer)
  const OPTIONAL_TABS = M.OPTIONAL_TABS;

  /**
   * Ist der Reiter im Kurs eingeschaltet? Eigene Einstellung des Kurses (course.tabs) vor dem Standard (settings.tabs).
   * „Kompetenzen“ erscheint nur mit Kompetenzkatalog am Kurs; setting = true fragt nur die Einstellung ab (Haken).
   */
  function tabOn(course, id, setting = false) {
    if (!OPTIONAL_TABS.includes(id)) return true;
    if (id === 'competencies' && !setting && !(course && state.db && NM.competencies.forCourse(state.db, course))) return false;
    const own = course && course.tabs;
    if (own && typeof own[id] === 'boolean') return own[id];
    const def = (state.db && state.db.settings.tabs) || {};
    return def[id] !== false;
  }

  /** Modul ohne Reiter (Moodle-Import, OrdoScripto) eingeschaltet? Gilt für alle Kurse (seit 2.34). */
  function moduleOn(id) {
    return !state.db || M.featureOn(state.db.settings, id);
  }

  /** Alle Reiter in der eingestellten Reihenfolge (settings.tabOrder, gilt für alle Kurse). */
  function orderedTabs() {
    const order = M.orderTabs(TABS.map((t) => t.id), (state.db && state.db.settings.tabOrder) || []);
    return order.map((id) => TABS.find((t) => t.id === id));
  }

  /** Neue Reihenfolge speichern; entspricht sie dem Standard, wird sie geleert. */
  function setTabOrder(order) {
    const def = TABS.map((t) => t.id);
    state.db.settings.tabOrder = order.join() === def.join() ? [] : order.slice();
    commit({ render: false });
    renderShell();
  }

  /** Angezeigter Reiter: der gewählte, sonst (ausgeschaltet) die Notenübersicht bzw. „Kurs & Schüler“. */
  function shownTab(course) {
    const t = state.ui.tab;
    if (tabOn(course, t)) return t;
    return tabOn(course, 'overview') ? 'overview' : 'course';
  }

  function loadUi() {
    try {
      return Object.assign({ tab: 'overview', courseId: null, yearId: null, half: {}, testId: {}, epoId: {}, presId: {}, seatingId: {}, sort: {}, theme: 'auto', lightTheme: 'standard', darkTheme: 'standard' }, JSON.parse(localStorage.getItem(UI_KEY) || '{}'));
    } catch (e) {
      return { tab: 'overview', courseId: null, yearId: null, half: {}, testId: {}, epoId: {}, presId: {}, seatingId: {}, sort: {}, theme: 'auto', lightTheme: 'standard', darkTheme: 'standard' };
    }
  }
  /** Demo-Modus in einem neuen Fenster öffnen (gleiche Seite mit ?demo); die eigene Datenbank bleibt offen. */
  function openDemo() {
    const u = new URL(location.href);
    u.search = '?demo';
    u.hash = '';
    window.open(u.href, '_blank');
  }

  function saveUi() {
    try { localStorage.setItem(UI_KEY, JSON.stringify(state.ui)); } catch (e) { /* egal */ }
  }

  const root = () => document.getElementById('app');

  // =====================================================================
  // Start / Anmeldung
  // =====================================================================

  async function boot() {
    applyTheme();
    if (DEMO) {
      state.store = new S.MemoryStore();
      // Demo ohne echte Verschlüsselung (nichts wird gespeichert)
      state.vault = { header: {}, seal: async (d) => d, open: async (d) => d, wipe() {}, setPassword: async () => {}, setRecoveryKey: async () => {}, verifyPassword: async () => true };
      state.db = M.demoDb();
      // Demo: Reiter/Kurs per #tab=…&course=… vorwählbar (für Bildschirmfotos)
      const hp = new URLSearchParams(location.hash.slice(1));
      if (hp.get('tab')) state.ui.tab = hp.get('tab');
      state.ui.courseId = null;
      if (hp.get('course')) state.ui.courseId = state.db.courses[Number(hp.get('course'))].id;
      if (hp.get('theme')) state.ui.theme = hp.get('theme');
      applyTheme();
      startSession();
      return;
    }
    // Über das Startprogramm (launcher/) gestartet: Dateien schreibt das Programm, keine Rückfrage des Browsers
    if (await S.detectServer()) {
      state.server = true;
      try {
        state.store = await S.ServerStore.remembered();
      } catch (e) {
        state.store = null;
        renderStart('Startprogramm antwortet nicht: ' + e.message);
        return;
      }
      renderStart();
      return;
    }
    if (!S.supported()) {
      renderUnsupported();
      return;
    }
    state.store = await S.FolderStore.remembered();
    renderStart();
  }

  function renderUnsupported() {
    clear(root()).appendChild(
      authCard(
        'Browser wird nicht unterstützt',
        h('p', null, 'OrdoNota speichert die Datenbank direkt in Ihrem Synology-Drive-Ordner. Das ist nur in Chromium-Browsern möglich (Google Chrome, Microsoft Edge, Brave, Thorium).'),
        h('p', { class: 'muted' }, 'Bitte öffnen Sie index.html in einem dieser Browser oder starten Sie OrdoNota über das Startprogramm (OrdoNota, OrdoNota.exe bzw. OrdoNota.app), das mit jedem Browser funktioniert.')
      )
    );
  }

  function authCard(title, ...content) {
    return h(
      'main',
      { class: 'auth' },
      h('div', { class: 'auth-card' }, h('div', { class: 'auth-logo', html: NM.logo.full(44) }), h('h1', null, title), content, h('p', { class: 'auth-version' }, 'Version ' + M.APP_VERSION))
    );
  }


  function renderStart(message) {
    const r = clear(root());
    if (!state.store) {
      r.appendChild(
        authCard(
          'Willkommen',
          message ? h('p', { class: 'notice' }, message) : null,
          h('p', null, 'Wählen Sie den Ordner, in dem die Datenbank liegen soll – am besten einen Ordner, den der Synology Drive Client synchronisiert.'),
          h('p', { class: 'muted' }, 'Liegt dort schon eine Datenbank, wird sie geöffnet. Sonst legen Sie eine neue an.'),
          h('button', { class: 'btn btn-primary btn-block', onclick: pickFolder }, 'Datenordner wählen …'),
          h('div', { class: 'auth-links' }, demoLink())
        )
      );
      return;
    }
    const pw = h('input', { type: 'password', class: 'input', autocomplete: 'current-password', placeholder: 'Passwort' });
    const err = h('p', { class: 'error', hidden: true });
    const btn = h('button', { type: 'submit', class: 'btn btn-primary btn-block' }, 'Entsperren');
    const form = h(
      'form',
      {
        onsubmit: async (e) => {
          e.preventDefault();
          err.hidden = true;
          btn.disabled = true;
          btn.textContent = 'Wird entschlüsselt …';
          try {
            await unlock(pw.value);
          } catch (ex) {
            err.textContent = ex.message || String(ex);
            err.hidden = false;
            btn.disabled = false;
            btn.textContent = 'Entsperren';
            pw.select();
          }
        },
      },
      h('label', { class: 'field' }, h('span', null, 'Passwort'), pw),
      err,
      btn
    );
    r.appendChild(
      authCard(
        'Datenbank entsperren',
        message ? h('p', { class: 'notice' }, message) : null,
        h('p', { class: 'muted' }, 'Ordner: ', h('strong', null, state.store.name)),
        form,
        h(
          'div',
          { class: 'auth-links' },
          h('button', { class: 'link', onclick: pickFolder }, 'Anderen Ordner wählen'),
          h('button', { class: 'link', onclick: recoverFlow }, 'Passwort vergessen?'),
          demoLink()
        )
      )
    );
    pw.focus();
  }

  function demoLink() {
    return h('button', { class: 'link', onclick: openDemo, title: 'Beispieldaten in einem neuen Fenster, es wird nichts gespeichert' }, 'Demo ansehen');
  }

  async function pickFolder() {
    try {
      state.store = await (state.server ? S.ServerStore.pick() : S.FolderStore.pick());
    } catch (e) {
      if (e.name !== 'AbortError') toast('Ordner konnte nicht geöffnet werden: ' + e.message, 'error');
      return;
    }
    if (await state.store.exists()) renderStart();
    else renderCreate();
  }

  function renderCreate() {
    const pw1 = h('input', { type: 'password', class: 'input', autocomplete: 'new-password' });
    const pw2 = h('input', { type: 'password', class: 'input', autocomplete: 'new-password' });
    const dev = h('input', { type: 'text', class: 'input', value: S.deviceName() === 'Dieses Gerät' ? '' : S.deviceName(), placeholder: 'z. B. Laptop Schule' });
    const err = h('p', { class: 'error', hidden: true });
    const btn = h('button', { type: 'submit', class: 'btn btn-primary btn-block' }, 'Datenbank anlegen');
    const form = h(
      'form',
      {
        onsubmit: async (e) => {
          e.preventDefault();
          err.hidden = true;
          if (pw1.value.length < 8) return showErr('Das Passwort muss mindestens 8 Zeichen lang sein.');
          if (pw1.value !== pw2.value) return showErr('Die Passwörter stimmen nicht überein.');
          btn.disabled = true;
          btn.textContent = 'Wird angelegt …';
          try {
            if (!(await state.store.ensurePermission())) throw new Error('Kein Schreibzugriff auf den Ordner.');
            if (dev.value.trim()) S.setDeviceName(dev.value.trim());
            const { vault, recoveryKey } = await Vault.create(pw1.value);
            await showRecoveryKey(recoveryKey, true);
            state.vault = vault;
            state.db = M.newDb();
            state.store.knownModified = null;
            await saveNow(true);
            renderModules();
          } catch (ex) {
            showErr(ex.message || String(ex));
            btn.disabled = false;
            btn.textContent = 'Datenbank anlegen';
          }
          function showErr(m) {
            err.textContent = m;
            err.hidden = false;
          }
        },
      },
      h('label', { class: 'field' }, h('span', null, 'Passwort (mind. 8 Zeichen)'), pw1),
      h('label', { class: 'field' }, h('span', null, 'Passwort wiederholen'), pw2),
      h('label', { class: 'field' }, h('span', null, 'Name dieses Geräts'), dev),
      err,
      btn
    );
    clear(root()).appendChild(
      authCard(
        'Neue Datenbank anlegen',
        h('p', { class: 'muted' }, 'Ordner: ', h('strong', null, state.store.name)),
        h('p', null, 'Die Daten werden mit diesem Passwort verschlüsselt. Ohne Passwort oder Wiederherstellungsschlüssel sind sie nicht mehr lesbar.'),
        form,
        h(
          'div',
          { class: 'auth-links' },
          h('button', { class: 'link', onclick: importFromFile, title: 'z. B. eine „Verschlüsselte Kopie“ oder Sicherung (.nmdb)' }, 'Vorhandene Datenbank aus Datei übernehmen …'),
          h('button', { class: 'link', onclick: pickFolder }, 'Anderen Ordner wählen'),
          demoLink()
        )
      )
    );
    pw1.focus();
  }

  /** Nach dem Anlegen (2.34, PLANUNG.md AY): Vorlage und Module wählen, dann los. Alles bleibt in den Einstellungen änderbar. */
  function renderModules() {
    const settings = state.db.settings;
    if (!M.presetOf(settings)) M.applyPreset(settings, 'alles');
    const box = h('div', { class: 'setup-modules' });
    const draw = () => box.replaceChildren(NM.ui.moduleChooser(settings, draw));
    draw();
    const btn = h('button', { class: 'btn btn-primary btn-block', 'data-setup-done': '' }, 'Los geht’s');
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await saveNow(true);
      } catch (ex) {
        toast('Speichern fehlgeschlagen: ' + (ex.message || ex), 'error');
      }
      startSession();
    };
    clear(root()).appendChild(
      authCard(
        'Was möchten Sie nutzen?',
        h('p', null, 'Wählen Sie eine Vorlage und passen Sie sie bei Bedarf an. Ausgeschaltetes verschwindet aus der Oberfläche.'),
        h('p', { class: 'muted small' }, 'Alles lässt sich später unter Einstellungen → Module und Reiter ändern.'),
        box,
        btn
      )
    );
    document.querySelector('.auth-card').classList.add('auth-card-wide');
    btn.focus();
  }

  /** Leerer Ordner: eine vorhandene Datenbank-Datei hineinkopieren und mit ihrem Passwort entsperren. */
  async function importFromFile() {
    if (!(await state.store.ensurePermission())) return toast('Kein Schreibzugriff auf den Ordner.', 'error');
    const file = await NM.util.pickFile('.nmdb,application/json');
    if (!file) return;
    let fileObj;
    try {
      fileObj = JSON.parse(await file.text());
    } catch (e) {
      fileObj = null;
    }
    if (!fileObj || fileObj.format !== 'notenmanager-db') return toast(`„${file.name}“ ist keine OrdoNota-Datenbank.`, 'error', 6000);
    const pw = await NM.util.promptDialog('Datenbank übernehmen', `Passwort von „${file.name}“:`, '', { type: 'password' });
    if (pw === null) return;
    try {
      const vault = await Vault.unlock(fileObj, pw);
      const db = migrateOpened(await vault.open(fileObj));
      if (await state.store.exists()) throw new Error('Im Ordner liegt inzwischen schon eine Datenbank.');
      state.vault = vault;
      state.db = db;
      state.store.knownModified = null;
      await saveNow(true);
      toast(`„${file.name}“ übernommen. Passwort und Wiederherstellungsschlüssel sind die dieser Datei.`, 'success', 6000);
      startSession();
    } catch (e) {
      state.vault = null;
      state.db = null;
      toast(e.message || String(e), 'error', 6000);
    }
  }

  /** Auf einen anderen Datenordner umstellen: sperren und dort entsperren lassen. */
  async function switchStore(store, message) {
    await lockApp();
    if (state.vault) return; // nicht gesperrt, weil noch etwas ungespeichert ist
    state.store = store;
    renderStart(message);
  }

  /** Wiederherstellungsschlüssel anzeigen; bei `mandatory` muss das Notieren bestätigt werden. */
  async function showRecoveryKey(key, mandatory) {
    const cb = h('input', { type: 'checkbox' });
    const printKey = () => {
      const w = window.open('', '_blank', 'width=600,height=400');
      if (!w) return toast('Pop-up wurde blockiert.', 'error');
      w.document.write(
        `<!doctype html><meta charset="utf-8"><title>Wiederherstellungsschlüssel</title><body style="font-family:sans-serif;padding:40px"><h2>OrdoNota – Wiederherstellungsschlüssel</h2><p>Erstellt am ${new Date().toLocaleString('de-DE')}</p><p style="font:600 22px monospace;letter-spacing:2px;border:2px solid #000;padding:16px;display:inline-block">${key}</p><p>Sicher aufbewahren. Mit diesem Schlüssel kann ein neues Passwort gesetzt werden.</p></body>`
      );
      w.document.close();
      w.print();
    };
    await modal({
      title: 'Wiederherstellungsschlüssel',
      body: h(
        'div',
        null,
        h('p', null, 'Mit diesem Schlüssel können Sie ein neues Passwort setzen, falls Sie Ihres vergessen. Drucken Sie ihn aus oder notieren Sie ihn und bewahren Sie ihn sicher auf – getrennt vom Rechner.'),
        h('div', { class: 'recovery-key' }, key),
        h('p', null, h('button', { type: 'button', class: 'btn', onclick: printKey }, 'Drucken …'), ' ', h('button', { type: 'button', class: 'btn', onclick: () => navigator.clipboard.writeText(key).then(() => toast('Kopiert.')) }, 'Kopieren')),
        mandatory ? h('label', { class: 'check' }, cb, ' Ich habe den Schlüssel sicher notiert bzw. ausgedruckt.') : null
      ),
      buttons: [
        {
          label: 'Weiter',
          value: true,
          kind: 'primary',
          validate: () => {
            if (mandatory && !cb.checked) {
              toast('Bitte bestätigen Sie, dass Sie den Schlüssel notiert haben.', 'error');
              return false;
            }
            return true;
          },
        },
      ],
    });
  }

  async function unlock(password) {
    if (!(await state.store.ensurePermission())) throw new Error('Kein Zugriff auf den Ordner. Bitte Zugriff erlauben.');
    if (!(await state.store.exists())) {
      renderCreate();
      return;
    }
    const fileObj = await state.store.read();
    const vault = await Vault.unlock(fileObj, password);
    const db = migrateOpened(await vault.open(fileObj));
    if (!(await checkLockAndConflicts())) {
      vault.wipe();
      return;
    }
    state.vault = vault;
    state.db = db;
    startSession();
    // Nach dem Öffnen (z. B. nach einem Update) den Aufbau prüfen; Probleme nur melden, nichts ändern
    const probs = M.check(db).filter((p) => p.level === 'fehler').length;
    if (probs) toast(`Die Datenbank-Prüfung meldet ${probs} Problem(e). Details: Einstellungen → Speicherort & Sicherungen → „Datenbank prüfen …“.`, 'error', 10000);
  }

  async function checkLockAndConflicts() {
    const lock = await state.store.foreignLock();
    if (lock) {
      const ok = await confirmDialog(
        'Datenbank ist woanders geöffnet',
        `Die Datenbank ist möglicherweise noch auf „${lock.device}“ geöffnet (seit ${new Date(lock.since).toLocaleString('de-DE')}, zuletzt aktiv ${new Date(lock.heartbeat).toLocaleString('de-DE')}). Wenn Sie auf zwei Geräten gleichzeitig arbeiten, gehen Änderungen verloren. Trotzdem öffnen?`,
        { okLabel: 'Trotzdem öffnen', danger: true }
      );
      if (!ok) return false;
    }
    const conflicts = await state.store.findConflicts();
    if (conflicts.length) {
      await modal({
        title: 'Konfliktkopie gefunden',
        body: h(
          'div',
          null,
          h('p', null, 'Synology Drive hat Konfliktkopien angelegt. Das passiert, wenn auf zwei Geräten gleichzeitig gespeichert wurde:'),
          h('ul', null, conflicts.map((c) => h('li', null, h('code', null, c)))),
          h('p', null, 'Die App öffnet die Hauptdatei. Prüfen Sie, ob in der Konfliktkopie Änderungen fehlen. Sie können sie unter Einstellungen → Sicherungen einsehen, wenn Sie sie in den Ordner „Sicherungen“ verschieben. Löschen Sie die Konfliktkopie danach, damit dieser Hinweis verschwindet.')
        ),
      });
    }
    return true;
  }

  async function recoverFlow() {
    const keyInput = h('input', { class: 'input mono', placeholder: 'XXXX-XXXX-…' });
    const pw1 = h('input', { type: 'password', class: 'input' });
    const pw2 = h('input', { type: 'password', class: 'input' });
    const v = await modal({
      title: 'Passwort zurücksetzen',
      body: h(
        'div',
        null,
        h('p', null, 'Geben Sie Ihren Wiederherstellungsschlüssel und ein neues Passwort ein.'),
        h('label', { class: 'field' }, h('span', null, 'Wiederherstellungsschlüssel'), keyInput),
        h('label', { class: 'field' }, h('span', null, 'Neues Passwort (mind. 8 Zeichen)'), pw1),
        h('label', { class: 'field' }, h('span', null, 'Neues Passwort wiederholen'), pw2)
      ),
      buttons: [
        { label: 'Abbrechen', value: null },
        {
          label: 'Passwort setzen',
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
    try {
      if (!(await state.store.ensurePermission())) throw new Error('Kein Zugriff auf den Ordner.');
      const fileObj = await state.store.read();
      const vault = await Vault.unlockWithRecovery(fileObj, keyInput.value);
      const db = migrateOpened(await vault.open(fileObj));
      await vault.setPassword(pw1.value);
      if (!(await checkLockAndConflicts())) return;
      state.vault = vault;
      state.db = db;
      await saveNow(true);
      toast('Neues Passwort gesetzt.', 'success');
      startSession();
    } catch (e) {
      toast(e.message || String(e), 'error', 6000);
    }
  }

  // =====================================================================
  // Sitzung
  // =====================================================================

  let heartbeatTimer = null;
  let idleTimer = null;
  let lastActivity = Date.now();
  /** Zeitpunkt der letzten Sperrprüfung; eine große Lücke bis zur nächsten heißt: Das Gerät hat geschlafen. */
  let lastTick = Date.now();
  const IDLE_CHECK_MS = 20000;
  /**
   * Lücke, ab der die App einen Ruhezustand annimmt. Nicht kleiner als 2 Minuten: Browser drosseln
   * Zeitgeber in Hintergrund-Tabs auf einmal pro Minute, das darf noch nicht sperren.
   */
  const SLEEP_GAP_MS = 2 * 60000;

  /**
   * Rein: Grund für eine automatische Sperre oder null.
   * Ruhezustand (Lücke seit der letzten Prüfung) sperrt immer, auch bei autoLockMin = 0.
   */
  function lockReason({ now, lastTick, lastActivity, autoLockMin }) {
    if (now - lastTick > SLEEP_GAP_MS) return 'Automatisch gesperrt nach dem Ruhezustand.';
    const min = Number(autoLockMin) || 0;
    if (min > 0 && now - lastActivity > min * 60000) return 'Automatisch gesperrt nach ' + min + ' Minuten ohne Aktivität.';
    return null;
  }

  /** Prüft, ob gesperrt werden muss, und sperrt (nicht im Demo-Modus). Gibt den Grund zurück. */
  function checkLock(now = Date.now()) {
    if (!state.vault || !state.db) return null;
    const reason = lockReason({ now, lastTick, lastActivity, autoLockMin: state.db.settings.autoLockMin });
    lastTick = now;
    if (reason && !DEMO) lockApp(reason);
    return reason;
  }

  function startSession() {
    state.since = new Date().toISOString();
    state.store.writeLock(state.since).catch(() => {});
    clearInterval(heartbeatTimer);
    heartbeatTimer = setInterval(() => state.store && state.store.writeLock(state.since).catch(() => {}), 3 * 60000);
    lastActivity = lastTick = Date.now();
    clearInterval(idleTimer);
    idleTimer = setInterval(() => checkLock(), IDLE_CHECK_MS);
    ensureSelection();
    renderShell();
  }

  for (const ev of ['mousemove', 'keydown', 'mousedown', 'wheel', 'touchstart']) {
    window.addEventListener(ev, () => (lastActivity = Date.now()), { passive: true });
  }
  // Nach dem Aufwachen sofort prüfen, nicht erst beim nächsten Zeitgeber, damit nichts sichtbar bleibt
  document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && checkLock());
  window.addEventListener('focus', () => checkLock());
  window.addEventListener('pageshow', () => checkLock());

  let locking = false;

  async function lockApp(message) {
    // Zeitgeber, Aufwachen und Knopf können fast gleichzeitig sperren wollen: nur einmal
    if (!state.vault || locking) return;
    locking = true;
    try {
      await lockNow(message);
    } finally {
      locking = false;
    }
  }

  async function lockNow(message) {
    if (state.dirty) {
      try {
        await saveAll();
      } catch (e) {
        // Speichern fehlgeschlagen: nicht sperren, sonst gehen Änderungen verloren
        toast('Sperren abgebrochen: Speichern fehlgeschlagen.', 'error');
        return;
      }
      if (state.dirty) {
        // z. B. „Später“ im Konfliktdialog
        toast('Sperren abgebrochen: Es gibt noch ungespeicherte Änderungen.', 'error', 8000);
        return;
      }
    }
    clearInterval(heartbeatTimer);
    clearInterval(idleTimer);
    await state.store.releaseLock().catch(() => {});
    state.vault.wipe();
    state.vault = null;
    state.db = null;
    state.dirty = false;
    if (DEMO) {
      location.reload();
      return;
    }
    renderStart(message);
  }

  window.addEventListener('beforeunload', (e) => {
    if (state.dirty) {
      e.preventDefault();
      e.returnValue = '';
    } else if (state.vault && state.store) {
      state.store.releaseLock();
    }
  });

  // =====================================================================
  // Speichern
  // =====================================================================

  let saveTimer = null;
  let lastChangeAt = 0;
  /** Wird fertig, sobald das laufende Schreiben endet (auch bei einem Fehler). */
  let writing = Promise.resolve();
  /** Offener Konfliktdialog: Weitere Speicherversuche warten auf dieselbe Antwort. */
  let conflict = null;

  /** Nach jeder Änderung aufrufen: markiert ungespeichert, speichert verzögert, zeichnet neu. */
  /**
   * Geöffnete Datenbank auf den aktuellen Stand bringen. Wurde dabei das Schema erhöht (z. B. 4 → 5,
   * Personenregister), sichert die nächste Speicherung die bisherige Datei auf jeden Fall.
   */
  function migrateOpened(raw) {
    const before = Number(raw && raw.schema) || 0;
    const db = M.migrate(raw);
    if (before < M.SCHEMA && state.store && 'lastBackup' in state.store) state.store.lastBackup = 0;
    return db;
  }

  function commit({ render = true } = {}) {
    // Nachschreibtermine folgen der Original-Arbeit (Halbjahr, Bereich, Gewicht, Wertung)
    for (const c of (state.db && state.db.courses) || []) NM.model.syncMakeups(c);
    // Personenregister: neue Kurseinträge bekommen eine Person, „seit … in keinem Kurs“ (Schema 5)
    if (state.db) NM.people.ensure(state.db);
    state.dirty = true;
    lastChangeAt = Date.now();
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => saveNow().catch(() => {}), 1200);
    updateSaveStatus();
    if (render) rerender();
  }

  async function saveNow(force = false) {
    if (!state.vault || !state.db) return;
    if (state.saving) {
      // Nach dem laufenden Speichern erneut versuchen
      clearTimeout(saveTimer);
      saveTimer = setTimeout(() => saveNow(force).catch(() => {}), 800);
      return;
    }
    state.saving = true;
    let written;
    writing = new Promise((r) => (written = r));
    let isConflict = false;
    updateSaveStatus();
    const wasDirtyAt = Date.now();
    try {
      state.db.savedAt = new Date().toISOString();
      state.db.savedWith = M.APP_VERSION;
      const obj = await state.vault.seal(state.db, { savedAt: state.db.savedAt, device: S.deviceName(), app: M.APP_VERSION });
      await state.store.write(obj, { force, keepBackups: state.db.settings.keepBackups, backupEveryMin: state.db.settings.backupEveryMin });
      state.lastSaved = new Date();
      state.saveError = null;
      if (lastChangeAt <= wasDirtyAt) state.dirty = false;
    } catch (e) {
      state.saveError = e;
      isConflict = e instanceof S.ConflictError && !force;
      if (!isConflict) {
        toast('Speichern fehlgeschlagen: ' + (e.message || e), 'error', 8000);
        throw e;
      }
    } finally {
      state.saving = false;
      written();
      updateSaveStatus();
    }
    if (isConflict) {
      if (!conflict) conflict = handleConflict().finally(() => (conflict = null));
      await conflict;
    }
  }

  /**
   * Vor dem Sperren: laufendes Speichern abwarten und den Rest speichern. Bleibt state.dirty danach
   * gesetzt (Konflikt nicht entschieden), darf nicht gesperrt werden.
   */
  async function saveAll() {
    for (let i = 0; i < 5 && state.vault && state.dirty; i++) {
      if (state.saving) await writing;
      else {
        await saveNow();
        if (state.saveError) return;
      }
    }
  }

  async function handleConflict() {
    const v = await modal({
      title: 'Datenbank wurde extern geändert',
      body: h(
        'div',
        null,
        h('p', null, 'Die Datenbankdatei wurde geändert, seit Sie sie geöffnet haben – vermutlich von einem anderen Gerät über Synology Drive.'),
        h('p', null, h('strong', null, 'Neu laden'), ' übernimmt die Version vom anderen Gerät. Ihre ungespeicherten Änderungen auf diesem Gerät gehen dabei verloren.'),
        h('p', null, h('strong', null, 'Überschreiben'), ' speichert Ihre Version. Die Änderungen des anderen Geräts gehen verloren (vorher wird automatisch eine Sicherung angelegt).')
      ),
      buttons: [
        { label: 'Später', value: null },
        { label: 'Neu laden', value: 'reload' },
        { label: 'Überschreiben', value: 'force', kind: 'danger' },
      ],
    });
    if (v === 'reload') {
      try {
        const fileObj = await state.store.read();
        state.db = migrateOpened(await state.vault.open(fileObj));
        state.dirty = false;
        ensureSelection();
        renderShell();
        toast('Neu geladen.', 'success');
      } catch (e) {
        toast('Neu laden fehlgeschlagen: ' + e.message, 'error');
      }
    } else if (v === 'force') {
      await state.store.backupNow(await state.store.read(), state.db.settings.keepBackups).catch(() => {});
      await saveNow(true);
    }
  }

  function updateSaveStatus() {
    const el = document.getElementById('save-status');
    if (!el) return;
    let text;
    let cls = 'save-status';
    if (DEMO) {
      text = 'Demo – wird nicht gespeichert';
      cls += ' warn';
    } else if (state.saving) text = 'Speichert …';
    else if (state.saveError) {
      text = 'Nicht gespeichert!';
      cls += ' error';
    } else if (state.dirty) text = 'Ungespeicherte Änderungen';
    else if (state.lastSaved) text = 'Gespeichert ' + fmtTime(state.lastSaved);
    else text = 'Geöffnet';
    el.className = cls;
    el.textContent = text;
    el.title = state.store ? 'Ordner: ' + state.store.name : '';
  }

  // =====================================================================
  // Auswahl / Layout
  // =====================================================================

  function db() {
    return state.db;
  }

  function currentYear() {
    return state.db.years.find((y) => y.id === state.ui.yearId) || state.db.years[state.db.years.length - 1];
  }

  function coursesOfYear() {
    const y = currentYear();
    return state.db.courses.filter((c) => c.yearId === (y && y.id));
  }

  function currentCourse() {
    return state.db.courses.find((c) => c.id === state.ui.courseId && c.yearId === (currentYear() || {}).id) || null;
  }

  function ensureSelection() {
    if (!currentYear()) {
      state.db.years.push({ id: NM.util.uid(), name: '2026/27' });
    }
    state.ui.yearId = currentYear().id;
    if (!currentCourse()) {
      const list = coursesOfYear();
      state.ui.courseId = list.length ? list[0].id : null;
    }
    if (state.ui.tab !== 'people' && !TABS.some((t) => t.id === state.ui.tab)) state.ui.tab = 'overview';
    saveUi();
  }

  /** Aktuelles Halbjahr des Kurses (pro Kurs gemerkt). */
  function currentHalf(course, allowYear = false) {
    const halves = NM.grades.halvesFor(course);
    let h = state.ui.half[course.id];
    if (h === 'Jahr' && allowYear && NM.grades.hasYearGrade(course)) return h;
    if (!halves.includes(h)) h = guessHalf(halves);
    return h;
  }
  function guessHalf(halves) {
    if (halves.length < 2) return halves[0];
    const m = new Date().getMonth(); // Feb–Jul → zweites Halbjahr
    return m >= 1 && m <= 6 ? halves[1] : halves[0];
  }
  function setHalf(course, half) {
    state.ui.half[course.id] = half;
    saveUi();
    rerender();
  }

  function select(patch) {
    if (focusState && ('courseId' in patch || 'yearId' in patch) && patch.courseId !== focusState.courseId) focusState = null;
    Object.assign(state.ui, patch);
    saveUi();
    keepTabFocus = focusedTab(); // renderShell baut auch die Reiter neu
    renderShell();
    keepTabFocus = null;
  }

  let keepTabFocus = null;
  /** Kennung des Reiters, auf dem der Tastaturfokus steht (sonst null). */
  function focusedTab() {
    const el = document.activeElement;
    return el && el.classList && el.classList.contains('tab') ? el.dataset.tab : null;
  }

  /** Designs je Modus (Tokens in css/app.css, Selektor [data-theme][data-variant]); das erste ist der Standard. */
  const THEMES = {
    light: [['standard', 'Standard'], ['salbei', 'Salbei'], ['lavendel', 'Lavendel']],
    dark: [['standard', 'Standard'], ['nord', 'Nord'], ['aubergine', 'Aubergine']],
  };
  const systemDark = window.matchMedia ? matchMedia('(prefers-color-scheme: dark)') : null;

  /** Gewähltes Design eines Modus (unbekannte Werte → Standard). */
  function themeVariant(mode) {
    const v = state.ui[mode + 'Theme'];
    return THEMES[mode].some(([id]) => id === v) ? v : 'standard';
  }

  /** Angezeigter Modus: „Wie das System“ wird hier aufgelöst, damit auch das Design des Systemmodus greift. */
  function themeMode() {
    const t = state.ui.theme;
    if (t === 'light' || t === 'dark') return t;
    return systemDark && systemDark.matches ? 'dark' : 'light';
  }

  function applyTheme() {
    const mode = themeMode();
    document.documentElement.setAttribute('data-theme', mode);
    document.documentElement.setAttribute('data-variant', themeVariant(mode));
    const chosen = state.ui.theme === 'light' || state.ui.theme === 'dark' ? state.ui.theme : 'auto';
    for (const b of document.querySelectorAll('[data-theme-mode]')) b.setAttribute('aria-pressed', String(b.dataset.themeMode === chosen));
  }
  if (systemDark) systemDark.addEventListener('change', () => (state.ui.theme || 'auto') === 'auto' && applyTheme());

  /** Schalter in der Kopfzeile: hell, dunkel oder wie das System, jeweils im gewählten Design. */
  function setThemeMode(mode) {
    state.ui.theme = mode;
    saveUi();
    applyTheme();
  }

  function renderShell() {
    const r = clear(root());
    document.body.classList.toggle('no-grade-colors', !state.db.settings.gradeColors);
    document.body.classList.toggle('zebra-rows', !state.ui.zebraOff);
    const yearSel = h(
      'select',
      {
        class: 'input input-sm',
        'aria-label': 'Schuljahr',
        onchange: (e) => {
          if (e.target.value === '__new') return addYear();
          select({ yearId: e.target.value, courseId: null });
          ensureSelection();
          renderShell();
        },
      },
      state.db.years.map((y) => h('option', { value: y.id, selected: y.id === currentYear().id }, 'Schuljahr ' + y.name)),
      h('option', { value: '__new' }, '+ Neues Schuljahr …')
    );
    const chosenMode = state.ui.theme === 'light' || state.ui.theme === 'dark' ? state.ui.theme : 'auto';
    const modeBtn = (mode, label, sym) => h('button', { type: 'button', 'data-theme-mode': mode, 'aria-pressed': String(mode === chosenMode), 'aria-label': label, title: label, onclick: () => setThemeMode(mode) }, icon(sym));
    const top = h(
      'header',
      { class: 'topbar sd-header' },
      h('div', { class: 'brand' }, h('span', { class: 'brand-full', html: NM.logo.full(32) }), h('span', { class: 'brand-mark', html: NM.logo.mark(28) })),
      yearSel,
      NM.pomodoro.widget(),
      h('div', { class: 'spacer' }),
      h('span', { id: 'save-status', class: 'save-status' }),
      // Große Schrift schaltet js/solagio-design.js (data-sd-size); danach die Reiterleiste neu vermessen
      h(
        'button',
        { type: 'button', class: 'sd-icon-btn', 'data-sd-size': true, 'aria-pressed': String(document.documentElement.getAttribute('data-size') === 'large'), 'aria-label': 'Große Schrift', title: 'Große Schrift (für Beamer und Tafel)', onclick: () => setTimeout(renderMain, 0) },
        icon('text-size')
      ),
      // Sieht aus wie der Modus-Schalter des gemeinsamen Designs, schaltet aber über applyTheme() (ohne data-sd-theme)
      h('div', { class: 'sd-theme', role: 'group', 'aria-label': 'Farbschema' }, modeBtn('light', 'Hell', 'sun'), modeBtn('dark', 'Dunkel', 'moon'), modeBtn('auto', 'Wie das System', 'device-desktop')),
      h('button', { class: 'btn btn-sm', onclick: () => lockApp('Gesperrt.'), title: 'Datenbank sperren', 'aria-label': 'Sperren' }, icon('lock'), h('span', { class: 'btn-label' }, 'Sperren'))
    );
    const side = h('aside', { class: 'sidebar' + (state.ui.sideCollapsed ? ' collapsed' : '') }, renderCourseList());
    const main = h('main', { class: 'main', id: 'main' });
    r.append(top, h('div', { class: 'layout' }, side, main));
    updateSaveStatus();
    renderMain();
  }

  /** Kursauswahl ein-/ausklappen (wird auf diesem Gerät gemerkt). */
  function toggleSidebar() {
    state.ui.sideCollapsed = !state.ui.sideCollapsed;
    saveUi();
    const side = document.querySelector('.sidebar');
    // Breite gleitet per CSS-Übergang; während dessen kein Zeilenumbruch, der neue Inhalt blendet ein
    side.classList.add('sliding');
    side.classList.toggle('collapsed', state.ui.sideCollapsed);
    const nav = renderCourseList();
    nav.classList.add('nav-anim');
    clear(side).appendChild(nav);
    side.querySelector('.side-toggle').focus();
    const done = () => side.classList.remove('sliding');
    side.addEventListener('transitionend', done, { once: true });
    setTimeout(done, 400);
  }

  function renderCourseList() {
    const list = coursesOfYear().slice().sort((a, b) => Number(a.jahrgang) - Number(b.jahrgang) || M.courseTitle(a).localeCompare(M.courseTitle(b), 'de'));
    const cur = currentCourse();
    const collapsed = !!state.ui.sideCollapsed;
    const toggle = h(
      'button',
      { class: 'icon-btn side-toggle', title: collapsed ? 'Kursauswahl ausklappen' : 'Kursauswahl einklappen', 'aria-label': collapsed ? 'Kursauswahl ausklappen' : 'Kursauswahl einklappen', 'aria-expanded': String(!collapsed), onclick: toggleSidebar },
      icon(collapsed ? 'chevron-right' : 'chevron-left')
    );
    if (collapsed) {
      // Schmale Leiste: Kürzel je Kurs (Klasse und Fach), voller Name als Tooltip
      const short = (s, n) => String(s || '').replace(/\s+/g, '').slice(0, n);
      return h(
        'nav',
        { class: 'course-nav', 'aria-label': 'Kurse' },
        toggle,
        list.map((c) =>
          h(
            'button',
            {
              class: 'course-chip' + (cur && cur.id === c.id ? ' active' : ''),
              title: M.courseTitle(c),
              'aria-label': M.courseTitle(c),
              onclick: () => select({ courseId: c.id, tab: courseTab() }),
            },
            h('span', { class: 'course-name' }, short(c.klasse || M.courseTitle(c), 5)),
            c.klasse && c.fach ? h('span', { class: 'course-meta' }, short(c.fach, 4)) : null
          )
        ),
        peopleLink(true)
      );
    }
    return h(
      'nav',
      { class: 'course-nav', 'aria-label': 'Kurse' },
      h('div', { class: 'nav-head' }, h('div', { class: 'nav-title' }, 'Kurse'), toggle),
      list.length === 0 ? h('p', { class: 'muted small' }, 'Noch keine Kurse in diesem Schuljahr.') : null,
      list.map((c) =>
        h(
          'button',
          {
            class: 'course-item' + (cur && cur.id === c.id ? ' active' : ''),
            onclick: () => select({ courseId: c.id, tab: courseTab() }),
          },
          h('span', { class: 'course-name' }, M.courseTitle(c)),
          h('span', { class: 'course-meta' }, NM.grades.courseLevel(c) === 'mss' ? 'MSS' : 'Sek I', ' · ', M.activeStudents(c).length, ' SuS')
        )
      ),
      h('button', { class: 'btn btn-ghost btn-block add-course', onclick: addCourse }, '+ Kurs anlegen'),
      peopleLink(false)
    );
  }

  /** Reiter beim Wechsel des Kurses: von Einstellungen und Personen zur Notenübersicht. */
  function courseTab() {
    return state.ui.tab === 'settings' || state.ui.tab === 'people' ? 'overview' : state.ui.tab;
  }

  /** Eintrag „Personen“ unter den Kursen (eigene Seite ohne Kursreiter, Personenregister). */
  function peopleLink(collapsed) {
    const on = state.ui.tab === 'people';
    return h(
      'button',
      {
        class: (collapsed ? 'course-chip' : 'course-item') + ' people-link' + (on ? ' active' : ''),
        'aria-current': on ? 'page' : null,
        title: collapsed ? 'Personen' : 'Personenregister: alle Personen über Kurse und Schuljahre',
        'aria-label': collapsed ? 'Personen' : null,
        'data-people-link': '',
        onclick: () => select({ tab: 'people' }),
      },
      icon('users'),
      collapsed ? null : h('span', { class: 'course-name' }, 'Personen')
    );
  }

  async function addYear() {
    const name = await NM.util.promptDialog('Neues Schuljahr', 'Bezeichnung', suggestNextYear());
    if (!name) return renderShell();
    const y = { id: NM.util.uid(), name: name.trim() };
    state.db.years.push(y);
    state.ui.yearId = y.id;
    state.ui.courseId = null;
    commit({ render: false });
    renderShell();
  }
  function suggestNextYear() {
    const last = state.db.years[state.db.years.length - 1];
    const m = last && /^(\d{4})/.exec(last.name);
    if (!m) return '';
    const y = Number(m[1]) + 1;
    return `${y}/${String(y + 1).slice(2)}`;
  }

  function addCourse() {
    const c = M.newCourse(currentYear().id, { jahrgang: 5 });
    state.db.courses.push(c);
    state.ui.courseId = c.id;
    state.ui.tab = 'course';
    saveUi();
    commit({ render: false });
    renderShell();
    setTimeout(() => {
      const el = document.querySelector('[data-focus-key="course-klasse"]');
      if (el) el.focus();
    }, 0);
  }

  // Weiche Übergänge nur beim Wechsel von Reiter, Kurs oder Halbjahr – nicht beim Neuzeichnen nach Eingaben
  let lastViewKey = null;
  let lastTab = null;
  let lastInk = null;

  function renderMain() {
    const main = document.getElementById('main');
    if (!main) return;
    if (state.ui.tab === 'people') return renderPeople(main);
    // Tastatur: Wer einen Reiter per Eingabetaste wählt, behält den Fokus auf dem Reiter
    const focusTab = keepTabFocus || focusedTab();
    clear(main);
    const course = currentCourse();
    const tab = shownTab(course);
    const viewKey = [tab, course ? course.id : '', course ? currentHalf(course, true) : ''].join('|');
    const viewChanged = lastViewKey !== null && viewKey !== lastViewKey;
    const tabChanged = lastTab !== null && lastTab !== tab;
    lastViewKey = viewKey;
    lastTab = tab;
    const tabs = h(
      'div',
      { class: 'tabs sd-tabs', role: 'tablist', 'aria-label': 'Ansichten', onkeydown: tabKey },
      orderedTabs()
        .filter((t) => tabOn(course, t.id))
        .map((t) =>
          h(
            'button',
            {
              role: 'tab',
              id: 'tab-' + t.id,
              class: 'tab' + (tab === t.id ? ' active' : ''),
              'aria-selected': tab === t.id ? 'true' : 'false',
              'aria-controls': 'view',
              tabindex: tab === t.id ? '0' : '-1',
              disabled: !course && t.id !== 'settings',
              draggable: 'true',
              'data-tab': t.id,
              title: 'Zum Umsortieren ziehen',
              onclick: () => select({ tab: t.id }),
              ondragstart: (e) => {
                e.dataTransfer.setData('text/x-ordonota-tab', t.id);
                e.dataTransfer.effectAllowed = 'move';
                e.currentTarget.classList.add('dragging');
              },
              ondragend: (e) => e.currentTarget.classList.remove('dragging'),
              ondragover: (e) => {
                if (!e.dataTransfer.types.includes('text/x-ordonota-tab')) return;
                e.preventDefault();
                const r = e.currentTarget.getBoundingClientRect();
                e.currentTarget.classList.toggle('drop-before', e.clientX < r.left + r.width / 2);
                e.currentTarget.classList.toggle('drop-after', e.clientX >= r.left + r.width / 2);
              },
              ondragleave: (e) => e.currentTarget.classList.remove('drop-before', 'drop-after'),
              ondrop: (e) => {
                const from = e.dataTransfer.getData('text/x-ordonota-tab');
                e.preventDefault();
                e.currentTarget.classList.remove('drop-before', 'drop-after');
                if (!from || from === t.id) return;
                const r = e.currentTarget.getBoundingClientRect();
                const after = e.clientX >= r.left + r.width / 2;
                // Auf die volle Liste (auch ausgeschaltete Reiter) übertragen
                const order = orderedTabs().map((x) => x.id).filter((id) => id !== from);
                order.splice(order.indexOf(t.id) + (after ? 1 : 0), 0, from);
                setTabOrder(order);
              },
            },
            t.label
          )
        )
    );
    main.appendChild(tabs);
    placeTabInk(tabs, tabChanged);
    if (focusTab) {
      const again = tabs.querySelector(`.tab[data-tab="${focusTab}"]`);
      if (again) again.focus({ preventScroll: true });
    }
    const focusBar = focusStrip(course, tab);
    if (focusBar) main.appendChild(focusBar);
    const view = h('section', { class: 'view view-' + tab + (viewChanged ? ' view-enter' : ''), id: 'view', role: 'tabpanel', 'aria-labelledby': 'tab-' + tab });
    main.appendChild(view);
    if (!course && tab !== 'settings') {
      view.appendChild(
        NM.ui.emptyState(
          'Noch kein Kurs ausgewählt',
          'Legen Sie links einen Kurs an (Klasse + Fach), fügen Sie die Schülerliste ein und los geht’s.',
          h('button', { class: 'btn btn-primary', onclick: addCourse }, '+ Kurs anlegen'),
          'users'
        )
      );
      return;
    }
    const v = NM.views[tab];
    if (v) v.render(view, { course, db: state.db });
    tableSemantics(view);
  }

  // ---------- Nur eine Person zeigen (Notengespräch) ----------
  // Nur im Speicher der Seite (nicht in db, nicht in ui). Gilt in den Reitern FOCUS_TABS des Kurses, bis „Alle zeigen“;
  // Kurswechsel und Neuladen heben sie auf.
  const FOCUS_TABS = ['tests', 'epo', 'pres', 'overview', 'competencies'];
  let focusState = null; // { courseId, sid }

  /** Kennung der ausgewählten Person im aktuellen Kurs oder null. */
  function focusPerson() {
    if (!focusState) return null;
    if (focusState.courseId !== state.ui.courseId) {
      focusState = null;
      return null;
    }
    return focusState.sid;
  }

  /** Person auswählen (sid) oder aufheben (null). */
  function setFocusPerson(sid, { refocus = false } = {}) {
    const before = focusPerson();
    focusState = sid ? { courseId: state.ui.courseId, sid } : null;
    rerender();
    const target = sid || (refocus ? before : null);
    if (target) {
      setTimeout(() => {
        const el = document.querySelector(`[data-focus-name="${CSS.escape(target)}"]`);
        if (el) el.focus({ preventScroll: true });
      }, 60);
    }
  }

  /** Streifen unter der Reiterleiste, solange eine Person gewählt ist. */
  function focusStrip(course, tab) {
    const sid = focusPerson();
    if (!sid || !course || !FOCUS_TABS.includes(tab)) return null;
    const s = course.students.find((x) => x.id === sid);
    if (!s) {
      focusState = null;
      return null;
    }
    return h(
      'div',
      { class: 'notice focus-strip', role: 'status', 'data-focus-strip': '' },
      h('span', null, 'Nur ', h('strong', null, M.studentName(s)), ' sichtbar'),
      h('button', { type: 'button', class: 'btn btn-sm', title: 'Alle zeigen (Esc)', 'data-focus-clear': '', onclick: () => setFocusPerson(null, { refocus: true }) }, 'Alle zeigen')
    );
  }

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || e.defaultPrevented || !focusState) return;
    if (document.querySelector('dialog[open], .beamer') || document.fullscreenElement) return;
    if (!FOCUS_TABS.includes(shownTab(currentCourse()))) return;
    e.preventDefault();
    setFocusPerson(null, { refocus: true });
  });

  /** Seite „Personen“: ohne Kursreiter, geht auch ohne Kurs. */
  function renderPeople(main) {
    clear(main);
    const viewChanged = lastTab !== null && lastTab !== 'people';
    lastTab = 'people';
    lastViewKey = 'people';
    const view = h('section', { class: 'view view-people' + (viewChanged ? ' view-enter' : ''), id: 'view', 'aria-label': 'Personen' });
    main.appendChild(view);
    NM.views.people.render(view, { db: state.db });
  }

  /** Pfeiltasten, Pos1 und Ende bewegen den Fokus in der Reiterleiste; Eingabe- oder Leertaste wählt. */
  function tabKey(e) {
    const step = { ArrowRight: 1, ArrowLeft: -1, Home: 'first', End: 'last' }[e.key];
    if (!step || e.altKey || e.ctrlKey || e.metaKey) return;
    const list = [...e.currentTarget.querySelectorAll('.tab:not(:disabled)')];
    const at = list.indexOf(document.activeElement);
    if (at < 0) return;
    e.preventDefault();
    const to = step === 'first' ? 0 : step === 'last' ? list.length - 1 : (at + step + list.length) % list.length;
    list[to].focus();
  }

  /** Tabellenköpfe für Vorleseprogramme: Spaltenbezug und Sortierrichtung. */
  function tableSemantics(root) {
    for (const th of root.querySelectorAll('thead th')) {
      if (!th.hasAttribute('scope')) th.setAttribute('scope', th.colSpan > 1 ? 'colgroup' : 'col');
      if (!th.querySelector('.sort-btn')) continue;
      const act = th.querySelector('.sort-btn.active');
      th.setAttribute('aria-sort', act ? (act.dataset.sortDir === 'desc' ? 'descending' : 'ascending') : 'none');
    }
  }

  /** Unterstrich des aktiven Reiters; gleitet beim Reiterwechsel von der alten zur neuen Position. */
  function placeTabInk(tabs, animate) {
    const act = tabs.querySelector('.tab.active');
    if (!act) return;
    const ink = h('span', { class: 'tab-ink sd-tabs-ink', 'aria-hidden': 'true' });
    tabs.appendChild(ink);
    const to = { left: act.offsetLeft, width: act.offsetWidth };
    const put = (p) => {
      ink.style.width = p.width + 'px';
      ink.style.transform = `translateX(${p.left}px)`;
    };
    if (animate && lastInk) {
      put(lastInk);
      ink.getBoundingClientRect(); // Startposition übernehmen, bevor der Übergang beginnt
      ink.classList.add('moving');
    }
    put(to);
    lastInk = to;
  }

  // ---------- Neuzeichnen mit Fokus-Erhalt ----------

  let rerenderQueued = false;
  // Wird ein Knopf gedrückt, während ein Eingabefeld beim Verlassen speichert (change → commit), würde das
  // Neuzeichnen den Knopf zwischen Maus-runter und Maus-hoch ersetzen und der Klick ginge verloren.
  // Deshalb wird dann erst nach dem Klick neu gezeichnet.
  let pressing = false;
  let renderAfterPress = false;
  let pressTimer = null;
  const endPress = () => {
    clearTimeout(pressTimer);
    setTimeout(() => {
      pressing = false;
      if (renderAfterPress) {
        renderAfterPress = false;
        rerender();
      }
    }, 0);
  };
  document.addEventListener('pointerdown', (e) => {
    if (!e.target.closest || !e.target.closest('button, a, label, summary, [role="button"], [role="tab"], select, input[type="checkbox"], input[type="radio"]')) return;
    pressing = true;
    clearTimeout(pressTimer);
    pressTimer = setTimeout(endPress, 3000); // Sicherheitsnetz, falls kein pointerup kommt
  }, true);
  document.addEventListener('pointerup', () => pressing && endPress(), true);
  document.addEventListener('pointercancel', () => pressing && endPress(), true);

  function rerender() {
    if (rerenderQueued) return;
    rerenderQueued = true;
    setTimeout(() => {
      rerenderQueued = false;
      if (pressing) {
        renderAfterPress = true;
        return;
      }
      const active = document.activeElement;
      const key = active && active.dataset ? active.dataset.focusKey : null;
      let sel = null;
      try {
        sel = active && typeof active.selectionStart === 'number' ? [active.selectionStart, active.selectionEnd] : null;
      } catch (e) { sel = null; }
      const scrollers = [...document.querySelectorAll('[data-scroll-key]')].map((el) => [el.dataset.scrollKey, el.scrollLeft, el.scrollTop]);
      const mainScroll = document.getElementById('main') ? document.getElementById('main').scrollTop : 0;
      // Seitenleiste mit aktualisieren (Schülerzahlen, Kursnamen)
      const side = document.querySelector('.sidebar');
      if (side) {
        clear(side).appendChild(renderCourseList());
      }
      renderMain();
      const main = document.getElementById('main');
      if (main) main.scrollTop = mainScroll;
      for (const [k, l, t] of scrollers) {
        const el = document.querySelector(`[data-scroll-key="${k}"]`);
        if (el) {
          el.scrollLeft = l;
          el.scrollTop = t;
        }
      }
      if (key) {
        const el = document.querySelector(`[data-focus-key="${CSS.escape(key)}"]`);
        if (el) {
          el.focus({ preventScroll: true });
          if (sel && el.setSelectionRange && active.dataset.selectAll !== undefined) el.select();
          else if (sel && el.setSelectionRange) {
            try { el.setSelectionRange(sel[0], sel[1]); } catch (e) { /* egal */ }
          }
        }
      }
    }, 0);
  }

  // ---------- Tabellen-Navigation: Enter/Pfeile in Notenzellen ----------

  document.addEventListener('keydown', (e) => {
    const t = e.target;
    if (!t || !t.dataset || t.dataset.row === undefined) return;
    let dr = 0;
    let dc = 0;
    if (e.key === 'Enter') dr = e.shiftKey ? -1 : 1;
    else if (e.key === 'ArrowDown') dr = 1;
    else if (e.key === 'ArrowUp') dr = -1;
    else if (e.key === 'ArrowRight' && t.selectionStart === t.value.length && t.selectionEnd === t.value.length) dc = 1;
    else if (e.key === 'ArrowLeft' && t.selectionStart === 0 && t.selectionEnd === 0) dc = -1;
    else return;
    const grid = t.dataset.grid;
    const row = Number(t.dataset.row) + dr;
    const col = Number(t.dataset.col) + dc;
    const next = document.querySelector(`[data-grid="${grid}"][data-row="${row}"][data-col="${col}"]`);
    if (next) {
      e.preventDefault();
      // Änderung übernehmen, dann wandert der Fokus
      t.dispatchEvent(new Event('change', { bubbles: true }));
      next.focus();
      next.select && next.select();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      t.dispatchEvent(new Event('change', { bubbles: true }));
    }
  });

  NM.app = {
    state,
    DEMO,
    boot,
    commit,
    saveNow,
    rerender,
    renderShell,
    db,
    currentCourse,
    TABS,
    OPTIONAL_TABS,
    orderedTabs,
    setTabOrder,
    tabOn,
    moduleOn,
    shownTab,
    currentHalf,
    setHalf,
    migrateOpened,
    select,
    lockApp,
    lockReason,
    checkLock,
    switchStore,
    showRecoveryKey,
    saveUi,
    focusPerson,
    setFocusPerson,
    openDemo,
    applyTheme,
    THEMES,
    themeMode,
    themeVariant,
    coursesOfYear,
    currentYear,
  };
  NM.views = NM.views || {};

  document.addEventListener('DOMContentLoaded', boot);
})((globalThis.NM = globalThis.NM || {}));
