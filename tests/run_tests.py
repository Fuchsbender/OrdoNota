#!/usr/bin/env python3
"""Führt alle automatischen Tests von OrdoNota in einem unsichtbaren Chromium-Browser aus.

Aufruf (im Programmordner):
    uv run --with websocket-client --with cryptography python tests/run_tests.py
  oder nach  pip install websocket-client cryptography :
    python3 tests/run_tests.py

Geprüft werden:
  1. Notenlogik, Datenmodell, Verschlüsselung, Speicher (die tests/*.test.html-Seiten)
  2. Start der App im Demo-Modus und alle Reiter ohne JavaScript-Fehler
  3. Das Notfallwerkzeug tools/entschluesseln.py gegen eine von der App verschlüsselte Datenbank
  4. Das Startprogramm launcher/ (Go-Tests und echter Server; übersprungen, wenn Go fehlt)

Ergebnis: Exit-Code 0, wenn alles bestanden ist.
"""
import base64
import functools
import http.server
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROWSERS = [
    "thorium-browser", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser", "brave",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

try:
    import websocket
except ImportError:
    sys.exit('Das Python-Paket "websocket-client" fehlt: pip install websocket-client')


# App fertig geladen. Nicht auf einen bestimmten Reiter warten: Die App merkt sich den
# zuletzt gewählten Reiter (localStorage), ein Warten auf .overview-table lief deshalb
# nach dem ersten Block bei jedem Neuladen in die 30-s-Grenze.
APP_READY = "!!(window.NM && NM.app && NM.app.db() && document.getElementById('view') && document.getElementById('view').children.length)"

# Gesamtzeitgrenze für einen einzelnen DevTools-Aufruf (auch für ein langes eval).
CALL_TIMEOUT = 240


def find_browser():
    for b in BROWSERS:
        p = shutil.which(b) or (b if os.path.isfile(b) else None)
        if p:
            return p
    sys.exit("Kein Chromium-Browser gefunden (Chrome, Edge, Chromium, Brave oder Thorium).")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    """Minimaler Chrome-DevTools-Treiber."""

    def __init__(self):
        self.port = free_port()
        self.profile = tempfile.mkdtemp(prefix="nm-test-")
        self.proc = subprocess.Popen(
            [find_browser(), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
             f"--remote-debugging-port={self.port}", "--remote-allow-origins=*",
             f"--user-data-dir={self.profile}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json"))
                page = next(t for t in tabs if t["type"] == "page")
                break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("Browser startet nicht.")
        self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=180, suppress_origin=True)
        self.mid = 0
        self.errors = []
        self.call("Runtime.enable")
        self.call("Page.enable")

    def call(self, method, **params):
        # Feste Gesamtzeitgrenze: Der Timeout von ws.recv allein beginnt bei jeder
        # anderen DevTools-Meldung neu und könnte so ewig warten.
        self.mid += 1
        self.ws.send(json.dumps({"id": self.mid, "method": method, "params": params}))
        deadline = time.time() + CALL_TIMEOUT
        while True:
            rest = deadline - time.time()
            if rest <= 0:
                raise TimeoutError(f"{method} ohne Antwort nach {CALL_TIMEOUT} s: {str(params.get('expression', ''))[:120]!r}")
            self.ws.settimeout(rest)
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            msg = json.loads(raw)
            if msg.get("method") == "Runtime.exceptionThrown":
                d = msg["params"]["exceptionDetails"]
                self.errors.append((d.get("exception") or {}).get("description") or d.get("text"))
            if msg.get("id") == self.mid:
                return msg

    def open(self, url):
        self.errors = []
        self.call("Page.navigate", url=url)
        time.sleep(0.5)

    def eval(self, expr):
        r = self.call("Runtime.evaluate", expression=f"eval({json.dumps(expr)})", awaitPromise=True, returnByValue=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError(res["exceptionDetails"].get("exception", {}).get("description", "JS-Fehler"))
        return res.get("result", {}).get("value")

    def wait(self, expr, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if self.eval(expr):
                    return True
            except RuntimeError:
                pass
            time.sleep(0.2)
        return False

    def close(self):
        try:
            self.ws.close()
        finally:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            shutil.rmtree(self.profile, ignore_errors=True)


def serve():
    port = free_port()
    handler = functools.partial(QuietHandler, directory=ROOT)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


results = []


def report(name, ok, detail=""):
    results.append(ok)
    print(("  OK    " if ok else "  FEHL  ") + name + (f"  → {detail}" if detail and not ok else ""))


def run_test_pages(br, base):
    print("Testseiten:")
    for page in ["grades", "model", "people", "attendance", "update", "moodle", "qr", "pomodoro", "groups", "random", "timer", "draw", "crypto", "storage", "sortis", "competencies", "kaimport", "kiprompt"]:
        br.open(f"{base}/tests/{page}.test.html")
        done = br.wait("/^(ALLE TESTS BESTANDEN|\\d+ FEHLGESCHLAGEN|FEHLER)/.test(document.getElementById('out').textContent)")
        text = br.eval("document.getElementById('out').textContent") or ""
        first = text.split("\n")[0]
        ok = done and first == "ALLE TESTS BESTANDEN" and not br.errors
        fails = [l for l in text.split("\n") if l.startswith("FAIL")]
        report(f"{page}.test.html  ({first or 'keine Ausgabe'})", ok, "; ".join(fails + br.errors)[:500])
    # 2.9: Vorlage im Repo (für moodle.py) = eingebaute Vorlage in js/competencies.js
    for key in ["mathe-sek1", "mathe-mss", "chemie-sek1"]:
        built = br.eval(f"NM.competencies.templateFile('{key}')") or "null"
        with open(os.path.join(ROOT, "vorlagen", "kompetenzen", f"{key}.json"), encoding="utf-8") as f:
            on_disk = json.load(f)
        report(f"Vorlage vorlagen/kompetenzen/{key}.json = eingebaute Vorlage", json.loads(built) == on_disk)


def run_app_smoke(br, base):
    print("App (Demo-Modus):")
    br.open(f"{base}/index.html?demo")
    report("App startet", br.wait("!!document.querySelector('.overview-table')", 30), "; ".join(br.errors))
    for tab in ["course", "tests", "epo", "pres", "draw", "random", "overview", "settings"]:
        for course in [0, 1]:
            br.eval(f"NM.app.select({{courseId: NM.app.db().courses[{course}].id, tab: '{tab}'}}); 1")
            time.sleep(0.15)
            n = br.eval("document.getElementById('view').children.length")
            stray = br.eval("[...document.getElementById('view').childNodes].some((x) => x.nodeType === 3 && /null|undefined/.test(x.textContent))")
            report(f"Reiter {tab} (Kurs {course + 1})", bool(n) and not stray and not br.errors, "; ".join(br.errors) + (" ; Text „null“ im Reiter" if stray else ""))
            br.errors = []


def run_old_db_check(br, base):
    print("Alte Datenbanken (tests/altdaten) in der App:")
    import glob, os
    files = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "altdaten", "v*.js")),
                   key=lambda f: [int(x) for x in os.path.basename(f)[1:-3].split(".")])
    for f in files:
        name = os.path.basename(f)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        br.errors = []
        res = br.eval("""(async () => {
            const wait = (ms = 120) => new Promise((r) => setTimeout(r, ms));
            globalThis.ALTDATEN = [];
            await new Promise((ok, no) => { const s = document.createElement('script'); s.src = 'tests/altdaten/%s'; s.onload = ok; s.onerror = no; document.head.appendChild(s); });
            const fx = ALTDATEN[0];
            NM.app.state.db = NM.model.migrate(JSON.parse(JSON.stringify(fx.db)));
            const db = NM.app.db(), bad = [];
            const fehler = NM.model.check(db).filter((p) => p.level === 'fehler').length;
            const entries = db.courses.flatMap((c) => c.students);
            const people = entries.length === db.people.length && entries.every((s) => db.people.some((p) => p.id === s.personId)) && new Set(entries.map((s) => s.personId)).size === entries.length;
            for (const c of db.courses) {
                for (const tab of ['course', 'tests', 'epo', 'pres', 'draw', 'random', 'groups', 'overview', 'seating', 'settings']) {
                    NM.app.select({ yearId: c.yearId, courseId: c.id, tab }); await wait();
                    const v = document.getElementById('view');
                    const stray = [...v.childNodes].some((x) => x.nodeType === 3 && /null|undefined|NaN/.test(x.textContent))
                        || /\\bNaN\\b|undefined/.test(v.textContent);
                    if (!v.children.length || stray) bad.push(c.klasse + '/' + tab);
                }
                if (NM.grades.hasYearGrade(c)) {
                    NM.app.setHalf(c, 'Jahr'); NM.app.select({ tab: 'overview' }); await wait();
                    if (!document.querySelector('#view table') || /\\bNaN\\b|undefined/.test(document.getElementById('view').textContent)) bad.push(c.klasse + '/Jahr');
                }
            }
            // Dialog „Datenbank prüfen“ öffnet und meldet keine Probleme
            NM.views.settings.checkDialog(db); await wait();
            const dlg = document.querySelector('dialog.modal');
            const dialogOk = !!dlg && dlg.textContent.includes('Keine Probleme gefunden') && dlg.textContent.includes(NM.model.APP_VERSION);
            if (dlg) dlg.querySelector('.modal-actions button').click();
            return { version: fx.version, fehler, bad, dialogOk, people }; })()""" % name)
        ok = bool(res) and res["fehler"] == 0 and not res["bad"] and res["dialogOk"] and res["people"] and not br.errors
        report(f"{name}: alle Reiter beider Kurse ohne Fehler, „Datenbank prüfen“ ohne Probleme, je Kurseintrag eine eigene Person", ok, str(res) + "; ".join(br.errors)[:500])


def run_sort_check(br, base):
    print("Sortieren nach Spaltenköpfen:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    # Schüler-IDs der Tabellenzeilen in Anzeigereihenfolge (aus dem ersten data-focus-key je Zeile)
    ids = """[...document.querySelectorAll('.grid-table tbody tr:not(.foot)')].map((tr) => {
        const k = tr.querySelector('[data-focus-key]').dataset.focusKey;
        return NM.app.currentCourse().students.find((s) => k.includes(s.id)).id; })"""
    click = "(t) => { const b = [...document.querySelectorAll('thead .sort-btn')].find((x) => x.firstChild.textContent === t); b.click(); return !!b; }"
    cases = [
        ("tests", 0, "Σ", "desc", "(c, s) => { const t = c.assessments.find((a) => a.id === NM.app.state.ui.testId[c.id]) || c.assessments.filter((a) => a.kind === 'test' && a.half === NM.app.currentHalf(c) && !NM.grades.isMakeup(c, a)).pop(); return NM.grades.testResult(t.test, s, NM.grades.courseLevel(c)).score; }"),
        ("tests", 0, "Σ", "asc", None),
        ("epo", 0, "Note", "desc", "(c, s) => { const e = c.assessments.filter((a) => a.kind === 'epo' && a.half === NM.app.currentHalf(c)).pop(); return NM.grades.epoResult(e.epo, s, NM.grades.courseLevel(c)).p; }"),
        ("overview", 0, "Gerechnet", "asc", "(c, s) => NM.grades.halfResult(c, NM.app.currentHalf(c, true), s).raw"),
        ("overview", 1, "Gerechnet", "desc", "(c, s) => NM.grades.halfResult(c, NM.app.currentHalf(c, true), s).raw"),
        ("overview", 0, "Vorname", "asc", "(c, s) => c.students.find((x) => x.id === s).first"),
    ]
    getter = None
    for tab, course, label, direction, g in cases:
        getter = g or getter
        br.errors = []
        try:
            if g:
                br.eval(f"NM.app.state.ui.sort = {{}}; NM.app.select({{courseId: NM.app.db().courses[{course}].id, tab: '{tab}'}}); 1")
                time.sleep(0.2)
            br.eval(f"({click})({json.dumps(label)})")
            time.sleep(0.2)
            ok = br.eval(f"""(() => {{ const c = NM.app.currentCourse(); const get = {getter};
                const vals = ({ids}).map((s) => {{ const v = get(c, s); return v === '' ? null : v; }});
                const cmp = (x, y) => (typeof x === 'string' ? x.localeCompare(y, 'de') : x - y);
                const v = vals.filter((x) => x !== null && x !== undefined);
                return new Set(v).size > 1 && vals.slice(v.length).every((x) => x === null || x === undefined)
                    && v.every((x, i) => !i || ('{direction}' === 'asc' ? cmp(v[i - 1], x) <= 0 : cmp(v[i - 1], x) >= 0)); }})()""")
        except RuntimeError as e:
            ok, br.errors = False, br.errors + [str(e)]
        report(f"{tab} (Kurs {course + 1}) nach „{label}“ {'auf' if direction == 'asc' else 'ab'}steigend", bool(ok) and not br.errors, "; ".join(br.errors))


def run_course_check(br, base):
    print("Kurs & Schüler (Excel-Export, Kurs löschen), EPO-Fotos:")
    import base64, io, zipfile
    import xml.etree.ElementTree as ET
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    # Excel-Datei so erzeugen wie der Knopf, aber als Base64 zurückgeben statt herunterladen
    b64 = br.eval("""(async () => {
        const c = NM.app.db().courses[0];
        c.students.push({ id: 'x1', last: 'Özdemir & <Test>', first: 'Zoë', active: false, iStatus: true });
        let blob = null;
        const origUrl = URL.createObjectURL, origClick = HTMLAnchorElement.prototype.click;
        URL.createObjectURL = (b) => { blob = b; return 'about:blank'; };
        HTMLAnchorElement.prototype.click = function () {};   // nicht wirklich herunterladen
        try { NM.app.select({ courseId: c.id, tab: 'course' }); await new Promise((r) => setTimeout(r, 100));
              [...document.querySelectorAll('button')].find((b) => b.textContent.includes('Excel')).click(); }
        finally { URL.createObjectURL = origUrl; HTMLAnchorElement.prototype.click = origClick; }
        const buf = new Uint8Array(await blob.arrayBuffer());
        let s = ''; for (const x of buf) s += String.fromCharCode(x);
        return btoa(s); })()""")
    ok, detail = False, ""
    try:
        z = zipfile.ZipFile(io.BytesIO(base64.b64decode(b64)))
        bad = z.testzip()
        for n in z.namelist():
            ET.fromstring(z.read(n))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        rows = []
        for r in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iterfind(".//m:row", ns):
            rows.append(["".join(c.itertext()) for c in r.iterfind("m:c", ns)])
        ok = (bad is None and rows[0] == ["Nr.", "Nachname", "Vorname", "I-Status", "Aktiv"]
              and rows[1][0] == "1" and rows[-1] == ["Özdemir & <Test>", "Zoë", "ja", "nein"] and len(rows) == 14)
        detail = f"{len(rows)} Zeilen, letzte: {rows[-1]}"
    except Exception as e:
        detail = repr(e)
    report("Schülerliste als .xlsx (ZIP, XML, Umlaute/Sonderzeichen, Kopfzeile)", ok and not br.errors, detail + "; ".join(br.errors))

    # Kurs löschen: nur mit „LÖSCHEN“
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 100));
        const n0 = NM.app.db().courses.length;
        const open = async () => { [...document.querySelectorAll('button')].find((b) => b.textContent === 'Kurs löschen').click(); await wait();
            return [document.querySelector('dialog .input'), document.querySelector('dialog .btn-danger')]; };
        const type = (inp, v) => { inp.value = v; inp.dispatchEvent(new Event('input')); };
        let [inp, btn] = await open();
        const out = { disabledEmpty: btn.disabled };
        type(inp, 'löschen'); out.disabledLower = btn.disabled;
        inp.form.requestSubmit(); await wait();          // Enter mit falschem Wort
        out.keptAfterWrong = NM.app.db().courses.length === n0;
        [inp, btn] = await open();
        type(inp, 'LÖSCHEN'); out.enabled = !btn.disabled;
        btn.click(); await wait(); await wait();
        out.deleted = NM.app.db().courses.length === n0 - 1;
        return out; })()""")
    report("Kurs löschen: Knopf gesperrt ohne „LÖSCHEN“", bool(res) and res["disabledEmpty"] and res["disabledLower"], str(res))
    report("Kurs löschen: falsches Wort + Enter löscht nicht", bool(res) and res["keptAfterWrong"], str(res))
    report("Kurs löschen: mit „LÖSCHEN“ gelöscht", bool(res) and res["enabled"] and res["deleted"] and not br.errors, str(res) + "; ".join(br.errors))

    # Kursart MSS-Grundkurs bei neuem Kurs (Jahrgang 5) stellt auf MSS um
    br.errors = []
    res5 = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const db = NM.app.db(); const c = NM.model.newCourse(db.years[0].id, { klasse: 'MSS 13', jahrgang: 5 });
        db.courses.push(c); NM.app.select({ courseId: c.id, tab: 'course' }); await wait();
        const sel = [...document.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'gk'));
        sel.value = 'gk'; sel.dispatchEvent(new Event('change')); await wait();
        const out = { gk: [c.type, c.jahrgang, NM.grades.courseLevel(c), Math.round(c.wKa)] };
        sel.value = 'sek1'; sel.dispatchEvent(new Event('change')); await wait();
        out.sek1 = [c.type, c.jahrgang, NM.grades.courseLevel(c)];
        db.courses = db.courses.filter((x) => x.id !== c.id);
        return out; })()""")
    report("Kursart MSS-Grundkurs stellt Jahrgang/Punkteskala um (und zurück)", bool(res5) and res5["gk"] == ["gk", 13, "mss", 33] and res5["sek1"] == ["sek1", 10, "sek1"] and not br.errors, str(res5) + "; ".join(br.errors))

    # EPO: Fotos per Umschalter (frische Demo – der Lösch-Test hat Kurs 1 entfernt)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const c = NM.app.db().courses[0];
        delete c.students[0].photo;   // Demo hat für alle ein Symbolfoto – eine Person ohne Foto
        NM.app.state.ui.epoPhotos = false; NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        const before = document.querySelectorAll('.epo-table .name-photo').length;
        [...document.querySelectorAll('.quick-toggle')].find((b) => b.textContent.includes('Fotos')).click(); await wait();
        return { before, imgs: document.querySelectorAll('.epo-table img.name-photo:not(.name-photo-empty)').length,
                 empty: document.querySelectorAll('.epo-table .name-photo-empty').length,
                 rows: document.querySelectorAll('.epo-table tbody tr').length }; })()""")
    res2 = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        NM.app.state.ui.seatHidePhotos = false; NM.app.select({ tab: 'seating' }); await wait();
        const shown = document.querySelectorAll('.seat-card img.seat-photo:not(.seat-photo-empty)').length;
        const icons = document.querySelectorAll('.seat-card img.seat-photo-empty').length;
        [...document.querySelectorAll('.quick-toggle')].find((b) => b.textContent.includes('Fotos')).click(); await wait();
        return { shown, icons, hidden: document.querySelectorAll('.seat-card img.seat-photo').length, cards: document.querySelectorAll('.seat-card').length }; })()""")
    # Druck: mit Fotos hat jeder belegte Platz ein Bild (Foto oder Symbol), ausgeblendet keiner
    res3 = br.eval("""(async () => {
        const c = NM.app.currentCourse(); const origPrint = window.print; window.print = () => {};
        try {
            c.seatingPlans[0].pos = {}; NM.views.seating.layout(c).students.forEach((s, i) => (c.seatingPlans[0].pos[s.id] = { x: i % 4, y: Math.floor(i / 4) }));
            const count = () => { NM.print.seating(c); const r = document.getElementById('print-root');
                return [r.querySelectorAll('td.p-seat:not(.empty)').length, r.querySelectorAll('td.p-seat img').length, r.querySelectorAll('img.p-seat-icon').length]; };
            NM.app.state.ui.seatHidePhotos = false; const on = count();
            NM.app.state.ui.seatHidePhotos = true; const off = count();
            return { on, off };
        } finally { window.print = origPrint; } })()""")
    report("Sitzplan-Druck: Platzhalter mit Fotos, nichts ohne Fotos", bool(res3) and res3["on"][0] > 0 and res3["on"][1] == res3["on"][0] and res3["on"][2] == 1 and res3["off"][1] == 0 and not br.errors, str(res3))
    # Raster bearbeiten: + oben verschiebt alle nach unten, − links nimmt Personen aus Spalte 1 vom Plan
    res4 = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const c = NM.app.currentCourse(); const st = c.seatingPlans[0];
        st.cols = 4; st.rows = 3; st.pos = {};
        const ids = NM.model.activeStudents(c).map((s) => s.id);
        ids.slice(0, 6).forEach((id, i) => (st.pos[id] = { x: i % 3, y: Math.floor(i / 3) }));
        NM.app.state.ui.seatEdit = true; NM.app.rerender(); await wait();
        const btn = (side, label) => document.querySelector('.seat-edge-' + side + ' button:' + (label === '+' ? 'first-child' : 'last-child'));
        const out = { edges: document.querySelectorAll('.seat-edge').length };
        btn('top', '+').click(); await wait();
        out.afterTop = [st.rows, st.pos[ids[0]].y, st.pos[ids[3]].y];
        btn('right', '+').click(); await wait();
        out.afterRight = [st.cols, st.pos[ids[0]].x];
        btn('left', '-').click(); await wait();
        document.querySelector('dialog .btn-primary, dialog .btn-danger').click(); await wait();
        out.afterLeft = [st.cols, Object.keys(st.pos).length, st.pos[ids[1]].x];
        btn('bottom', '-').click(); await wait();   // unterste Reihe ist leer → ohne Rückfrage
        out.afterBottom = [st.rows, !!document.querySelector('dialog')];
        NM.app.state.ui.seatEdit = false;
        return out; })()""")
    report("Sitzplan: Raster an allen Seiten erweitern/verkleinern", bool(res4) and res4["edges"] == 4 and res4["afterTop"] == [4, 1, 2]
           and res4["afterRight"] == [5, 0] and res4["afterLeft"] == [4, 4, 0] and res4["afterBottom"] == [3, False] and not br.errors, str(res4) + "; ".join(br.errors))
    # Tastaturweg: Eingabetaste setzt/wählt, Pfeiltasten verschieben und tauschen, Entf nimmt vom Plan; Fokus bleibt auf der Karte
    res5 = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const c = NM.app.currentCourse(); const st = c.seatingPlans[0];
        st.cols = 3; st.rows = 2; st.pos = {};
        const ids = NM.model.activeStudents(c).map((s) => s.id);
        st.pos[ids[1]] = { x: 1, y: 0 };
        NM.app.rerender(); await wait();
        const card = (id) => document.querySelector('.seat-card[data-sid="' + id + '"]');
        const key = (k) => { document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true })); return wait(); };
        const out = {};
        card(ids[0]).focus(); await key('Enter');
        out.placed = [st.pos[ids[0]].x, st.pos[ids[0]].y, document.activeElement === card(ids[0])];
        await key('ArrowRight');
        out.unselected = st.pos[ids[0]].x;            // nicht ausgewählt: Pfeiltaste verschiebt nicht
        await key('Enter');
        out.pressed = card(ids[0]).getAttribute('aria-pressed');
        await key('ArrowRight');                      // besetzter Nachbarplatz: tauschen
        out.swap = [st.pos[ids[0]].x, st.pos[ids[1]].x];
        await key('ArrowUp');                         // am Rand: bleibt
        await key('ArrowDown');
        out.down = [st.pos[ids[0]].x, st.pos[ids[0]].y, document.activeElement === card(ids[0])];
        out.label = card(ids[0]).getAttribute('aria-label').replace(/^.*, Reihe/, 'Reihe');
        await key('Delete');
        out.removed = [ids[0] in st.pos, !!card(ids[0]).closest('[data-tray]'), document.activeElement === card(ids[0])];
        return out; })()""")
    report("Sitzplan: Karten per Tastatur setzen, verschieben, tauschen, abräumen", bool(res5) and res5["placed"] == [0, 0, True] and res5["unselected"] == 0
           and res5["pressed"] == "true" and res5["swap"] == [1, 0] and res5["down"] == [1, 1, True] and res5["label"] == "Reihe 2, Platz 2"
           and res5["removed"] == [False, True, True] and not br.errors, str(res5) + "; ".join(br.errors))
    report("Sitzplan: Symbol ohne Foto, Fotos ausblenden", bool(res2) and res2["shown"] > 0 and res2["icons"] == 1 and res2["hidden"] == 0 and res2["cards"] > 0 and not br.errors, str(res2))
    report("EPO: Fotos ein-/ausblenden (Foto bzw. Platzhalter je Person)", bool(res) and res["before"] == 0 and res["empty"] == 1 and res["imgs"] == res["rows"] - 1 and not br.errors, str(res) + "; ".join(br.errors))


def run_seat_beamer_check(br, base):
    print("Sitzplan im Beamer-Vollbild (wie im Editor, Fotos, ohne Platz, Esc):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0];
        const ids = NM.model.activeStudents(c).map((s) => s.id);
        c.seatingPlans = [{ id: 'r1', name: 'Raum 204', cols: 3, rows: 2, desk: 'top', pos: {} }];
        c.seatingPlans[0].pos = { [ids[0]]: { x: 0, y: 0 }, [ids[1]]: { x: 2, y: 1 } };
        NM.app.state.ui.seatingId = { [c.id]: 'r1' };
        delete NM.app.state.ui.seatBeamer;
        NM.app.select({ courseId: c.id, tab: 'seating' }); await wait();
        const names = NM.views.seating.cardNames(NM.model.activeStudents(c));
        document.querySelector('[data-seat-beamer]').click(); await wait();
        const bm = () => document.querySelector('.seat-beamer');
        const cells = () => [...bm().querySelector('.seat-beamer-grid').children].map((el) => el.classList.contains('seat-beamer-card') ? el.textContent : '');
        const deskFirst = () => bm().querySelector('.seat-beamer-area').firstElementChild.classList.contains('seat-beamer-desk');
        const tog = (k) => bm().querySelector('[data-beamer-toggle="' + k + '"]').click();
        const out = { names: [names[ids[0]], names[ids[1]]] };
        out.open = [!!bm(), bm().textContent.includes('Raum 204'), bm().querySelectorAll('.seat-beamer-empty').length, bm().querySelectorAll('img').length,
                    bm().querySelectorAll('[draggable], .seat-photo-del, [tabindex]').length];
        out.cls = [cells(), deskFirst()];
        const free = bm().querySelector('.seat-beamer-free');
        out.free = [free.hidden, free.textContent.startsWith('Noch ohne Platz:'), free.textContent.includes(names[ids[2]])];
        out.noTeacher = !bm().querySelector('[data-beamer-toggle="teacher"]');
        c.seatingPlans[0].desk = 'bottom'; tog('photos'); await wait();
        out.bottom = [cells(), deskFirst(), bm().querySelectorAll('.seat-beamer-card img').length, NM.app.state.ui.seatBeamer.photos];
        const area = bm().querySelector('.seat-beamer-area'), grid = bm().querySelector('.seat-beamer-grid');
        out.fit = [parseFloat(grid.style.getPropertyValue('--cell')) >= 60, grid.offsetHeight <= area.clientHeight + 1, grid.offsetWidth <= area.clientWidth + 1];
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })); await wait();
        out.closed = !bm();
        // alle sitzen → keine Leiste
        c.seatingPlans[0].desk = 'top'; c.seatingPlans[0].cols = 8; c.seatingPlans[0].rows = 5;
        ids.forEach((id, i) => (c.seatingPlans[0].pos[id] = { x: i % 8, y: Math.floor(i / 8) }));
        NM.views.seating.beamer(c); await wait();
        out.allSeated = bm().querySelector('.seat-beamer-free').hidden;
        bm().querySelector('[data-beamer-close]').click(); await wait();
        out.closed2 = !bm();
        return out; })()""")
    if res:
        n0, n1 = res["names"]
        ok = (res["open"] == [True, True, 4, 0, 0]
              and res["cls"] == [[n0, "", "", "", "", n1], True]
              and res["free"] == [False, True, True]
              and res["noTeacher"]
              and res["bottom"][0] == [n0, "", "", "", "", n1] and res["bottom"][1:] == [False, 2, True]
              and res["fit"] == [True, True, True] and res["closed"] and res["allSeated"] and res["closed2"])
    else:
        ok = False
    report("Sitzplan-Beamer: wie im Editor (Pult oben/unten, nicht gedreht), Fotos aus/an, „Noch ohne Platz“, keine Bearbeitung, Esc",
           ok and not br.errors, str(res) + "; ".join(br.errors))


def run_epo_material_check(br, base):
    """EPO: Zusatz m (Material vergessen) per Eingabe und Schnellwahl, Spalte M, Punkte-Einstellung, Ausdruck."""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const G = NM.grades, M = NM.model;
        const c = NM.app.db().courses[0];
        NM.app.state.ui.epoQuick = true;
        NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        const blocks = c.assessments.filter((x) => x.kind === 'epo' && x.half === NM.app.currentHalf(c));
        const a = blocks.find((x) => x.id === (NM.app.state.ui.epoId || {})[c.id]) || blocks[blocks.length - 1];
        if (!a) return { noBlock: true };
        const lessons = a.epo.lessons.slice().sort((x, y) => (x.date || '').localeCompare(y.date || ''));
        const last = lessons[lessons.length - 1];
        const s = M.activeStudents(c)[1];
        const out = {};
        const cell = () => document.querySelector('[data-focus-key="epo-' + s.id + '-' + last.id + '"]');
        if (!cell()) return { noCell: true };
        out.head = [...document.querySelectorAll('.epo-table thead th')].some((th) => th.textContent.trim().startsWith('M'));
        out.legend = [...document.querySelectorAll('.legend .chip')].some((x) => x.textContent.startsWith('m = Material'));
        cell().value = '+hm'; cell().dispatchEvent(new Event('change')); await wait();
        out.typed = JSON.stringify(a.epo.entries[s.id][last.id]) === JSON.stringify({ r: '+', hw: 'h', m: 1 }) && cell().value === '+hm';
        cell().value = '+mm'; cell().dispatchEvent(new Event('change')); await wait();
        out.invalid = cell().classList.contains('invalid') && a.epo.entries[s.id][last.id].m === 1;
        NM.app.rerender(); await wait();
        // Schnellwahl: m aus, dann wieder an; nur m → Eintrag bleibt
        const row = cell().closest('tr');
        const mBtn = () => [...row.querySelectorAll('.quick-btn')].find((b) => b.textContent === 'm');
        out.btnActive = mBtn().classList.contains('active');
        mBtn().click(); await wait();
        out.off = !('m' in a.epo.entries[s.id][last.id]) && a.epo.entries[s.id][last.id].hw === 'h';
        [...cell().closest('tr').querySelectorAll('.quick-btn')].find((b) => b.textContent === 'm').click(); await wait();
        out.on = a.epo.entries[s.id][last.id].m === 1;
        cell().value = 'm'; cell().dispatchEvent(new Event('change')); await wait();
        out.onlyM = JSON.stringify(a.epo.entries[s.id][last.id]) === JSON.stringify({ r: '', hw: '', m: 1 });
        const r = G.epoResult(a.epo, s.id, G.courseLevel(c));
        const mCell = cell().closest('tr').querySelectorAll('td.num.muted');
        out.count = r.m >= 1 && [...mCell].some((td) => td.textContent === String(r.m));
        // Punkte für m in den Einstellungen: −1 senkt die Summe um die Anzahl
        const before = r.sum;
        a.epo.points.m = -1; NM.app.commit(); await wait();
        out.points = G.epoResult(a.epo, s.id, G.courseLevel(c)).sum === before - r.m;
        out.cfg = [...document.querySelectorAll('label.field span')].some((x) => x.textContent === 'm (Material)');
        a.epo.points.m = 0; NM.app.commit(); await wait();
        // Ausdruck: Zettel und Leistungsbogen nennen Material
        const origPrint = window.print; window.print = () => {};
        try {
            NM.print.epoSlips(c, a);
            const t = document.getElementById('print-root').textContent;
            out.slips = t.includes('m = Material vergessen') && t.includes('Material vergessen: ' + r.m);
            NM.print.epo(c, a);
            out.list = document.getElementById('print-root').textContent.includes('m = Material vergessen');
        } finally { window.print = origPrint; }
        NM.app.state.dirty = false;
        return out; })()""")
    report("EPO: Material vergessen (m) per Eingabe und Schnellwahl, Spalte M, Punkte einstellbar, Ausdrucke",
           bool(res) and all(res.get(k) for k in ["head", "legend", "typed", "invalid", "btnActive", "off", "on", "onlyM", "count", "points", "cfg", "slips", "list"])
           and not br.errors, str(res) + "; ".join(br.errors))


def run_epo_show_check(br, base):
    """2.19: EPO – nur die letzten n Stunden anzeigen, Rechnung über alle Stunden."""
    print("EPO: Anzahl der angezeigten Stunden:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 200));
        const G = NM.grades, M = NM.model;
        const c = NM.app.db().courses[0];
        NM.app.state.ui.epoShow = {};
        NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        const blocks = c.assessments.filter((x) => x.kind === 'epo' && x.half === NM.app.currentHalf(c));
        const a = blocks.find((x) => x.id === (NM.app.state.ui.epoId || {})[c.id]) || blocks[blocks.length - 1];
        if (!a) return { noBlock: true };
        // auf 8 Stunden auffüllen, damit „letzte 5“ etwas ausblendet
        while (a.epo.lessons.length < 8) a.epo.lessons.push({ id: 'zl' + a.epo.lessons.length, date: '2026-0' + (1 + (a.epo.lessons.length % 9)) + '-15' });
        NM.app.commit(); await wait();
        const s = M.activeStudents(c)[0];
        const grade = () => G.epoResult(a.epo, s.id, G.courseLevel(c)).p;
        const heads = () => document.querySelectorAll('.epo-table thead .lesson-head').length;
        const out = { n: a.epo.lessons.length, all: heads(), g0: grade(), noNote: !document.querySelector('[data-epo-hidden]') };
        document.querySelector('[data-epo-show] [data-seg="5"]').click(); await wait();
        const note = document.querySelector('[data-epo-hidden]');
        const shownDates = [...document.querySelectorAll('.epo-table thead .lesson-head button.link:first-child')].map((b) => b.textContent);
        const newest = a.epo.lessons.slice().sort((x, y) => (x.date || '').localeCompare(y.date || '')).slice(-5).map((l) => NM.util.fmtDateShort(l.date));
        out.five = [heads(), note && note.dataset.epoHidden, grade() === out.g0, JSON.stringify(shownDates) === JSON.stringify(newest), NM.app.state.ui.epoShow[c.id]];
        // Kurswechsel und zurück: Auswahl bleibt je Kurs
        NM.app.select({ courseId: NM.app.db().courses[1].id, tab: 'epo' }); await wait();
        NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        out.kept = heads();
        document.querySelector('[data-epo-hidden] button').click(); await wait();
        out.back = [heads(), !document.querySelector('[data-epo-hidden]'), NM.app.state.ui.epoShow[c.id] === undefined];
        return out; })()""")
    ok = bool(res) and not res.get("noBlock") and res["all"] == res["n"] and res["noNote"] and res["five"] == [5, str(res["n"] - 5), True, True, 5] \
        and res["kept"] == 5 and res["back"] == [res["n"], True, True]
    report("EPO: „letzte 5“ zeigt die neuesten Stunden, Hinweis mit Anzahl, Note unverändert, je Kurs gemerkt, „Alle zeigen“", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_epo_presets_check(br, base):
    """EPO-Vorlagen (2.8): Hinweis bei alter Tabelle mit „So lassen“/„Neue Vorlage anwenden“, Vorlage anwenden, als Vorlage speichern, Einstellungen."""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const G = NM.grades, M = NM.model;
        const db = NM.app.db();
        const c = db.courses[0];
        const level = G.courseLevel(c);
        NM.app.state.ui.epoCfgOpen = true;
        NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        const blocks = c.assessments.filter((x) => x.kind === 'epo' && x.half === NM.app.currentHalf(c));
        const a = blocks.find((x) => x.id === (NM.app.state.ui.epoId || {})[c.id]) || blocks[blocks.length - 1];
        if (!a) return { noBlock: true };
        const out = {};
        out.newIsBef = (G.epoCurrentPreset(a.epo, db.settings, level) || {}).id === 'bef' && !document.querySelector('.epo-review');
        const old = () => { a.epo.table = G.epoDefaultTable(level, a.epo.limit); a.epo.points = Object.assign({}, G.EPO_DEFAULT_POINTS); delete a.epo.keepTable; NM.app.commit(); };
        old(); await wait();
        const note = document.querySelector('.epo-review');
        out.notice = !!note && note.textContent.includes('immer 0') && note.textContent.includes('0 = befriedigend');
        out.status = (document.querySelector('[data-epo-current]') || {}).textContent.includes('Wie Testschlüssel');
        out.limitShown = level !== 'sek1' || !document.querySelector('[data-epo-limit]').hidden;
        document.querySelector('[data-epo-review="keep"]').click(); await wait();
        out.keep = a.epo.keepTable === true && !document.querySelector('.epo-review');
        old(); await wait();
        document.querySelector('[data-epo-review="apply"]').click(); await wait();
        out.apply = (G.epoCurrentPreset(a.epo, db.settings, level) || {}).id === 'bef' && !document.querySelector('.epo-review') && !a.epo.keepTable;
        out.limitHidden = level !== 'sek1' || document.querySelector('[data-epo-limit]').hidden;
        // Vorlage wählen und anwenden
        const sel = document.querySelector('[data-epo-preset]');
        sel.value = 'mild'; sel.dispatchEvent(new Event('change'));
        document.querySelector('[data-epo-apply]').click(); await wait();
        out.mild = (G.epoCurrentPreset(a.epo, db.settings, level) || {}).id === 'mild';
        // Anpassen → „angepasst“, negative Grenze erlaubt
        const inp = document.querySelector('[data-focus-key="epo-table-1"]');
        inp.value = '-20'; inp.dispatchEvent(new Event('change')); await wait();
        out.custom = a.epo.table.mins[1] === -20 && G.epoCurrentPreset(a.epo, db.settings, level) === null && document.querySelector('[data-epo-current]').textContent.startsWith('Angepasst');
        // Als Vorlage speichern
        document.querySelector('[data-epo-save]').click(); await wait();
        const name = document.querySelector('dialog input'); name.value = 'Testvorlage'; document.querySelector('dialog .btn-primary').click(); await wait();
        const own = db.settings.epoPresets.find((x) => x.name === 'Testvorlage');
        out.saved = !!own && own.level === level && own.mins.length === 16 && own.mins[1] === -20 && (G.epoCurrentPreset(a.epo, db.settings, level) || {}).id === own.id;
        out.inSelect = [...document.querySelectorAll('[data-epo-preset] option')].some((o) => o.value === own.id);
        // Einstellungen: Standard wählen, Vorlage umbenennen und löschen
        NM.app.select({ tab: 'settings' }); await wait();
        const def = document.querySelector('[data-epo-default="' + level + '"]');
        def.value = own.id; def.dispatchEvent(new Event('change')); await wait();
        const e2 = M.newEpo(c, NM.app.currentHalf(c), db.settings);
        out.defaultUsed = e2.epo.table.mins[1] === -20;
        out.listed = !!document.querySelector('[data-epo-own="' + own.id + '"]');
        document.querySelector('[data-epo-own="' + own.id + '"] [aria-label^="Umbenennen"]').click(); await wait();
        document.querySelector('dialog input').value = 'Neu'; document.querySelector('dialog .btn-primary').click(); await wait();
        out.renamed = own.name === 'Neu';
        document.querySelector('[data-epo-own="' + own.id + '"] [aria-label^="Löschen"]').click(); await wait();
        document.querySelector('dialog .btn-danger').click(); await wait();
        out.deleted = !db.settings.epoPresets.length && db.settings.epoDefault[level] === 'bef' && a.epo.table.mins[1] === -20;
        out.empty = document.querySelector('.card h2') && [...document.querySelectorAll('.card')].some((x) => x.textContent.includes('Noch keine. Eine eigene Vorlage'));
        out.check = !M.check(db).some((x) => x.where === 'Einstellungen');
        NM.app.state.dirty = false;
        return out; })()""")
    keys = ["newIsBef", "notice", "status", "limitShown", "keep", "apply", "limitHidden", "mild", "custom", "saved", "inSelect", "defaultUsed", "listed", "renamed", "deleted", "empty", "check"]
    report("EPO-Vorlagen: Hinweis bei alter Tabelle (So lassen / anwenden), Vorlage anwenden, angepasst, speichern, Standard, umbenennen, löschen",
           bool(res) and all(res.get(k) for k in keys) and not br.errors, str(res) + "; ".join(br.errors))


def run_attendance_check(br, base):
    """Fehlzeiten: „Heute abwesend“ wird gespeichert, EPO-k ⇄ Fehlzeit, Karte (reihum, + Tag), Notenübersicht, Ausdruck."""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const A = NM.attendance, M = NM.model, today = NM.util.todayISO();
        const c = NM.app.db().courses[0];
        const [p, q] = M.activeStudents(c);
        const out = {};
        // Ziehen: Heute abwesend → Fehlzeit von heute, in Gruppen sichtbar
        NM.app.select({ courseId: c.id, tab: 'draw' }); await wait();
        const box = [...document.querySelectorAll('.draw-table tbody tr')].find((tr) => tr.textContent.includes(p.last)).querySelector('td:last-child input[type=checkbox]');
        box.click(); await wait();
        out.drawSaved = A.get(c, today, p.id) === 'a' && NM.app.state.dirty !== false;
        NM.app.select({ tab: 'groups' }); await wait();
        out.groupsSeen = !!document.querySelector('[data-focus-key="away-' + p.id + '"]') && document.querySelector('[data-focus-key="away-' + p.id + '"]').checked;
        document.querySelector('[data-focus-key="away-' + p.id + '"]').click(); await wait();
        out.groupsOff = A.get(c, today, p.id) === '';
        // EPO: k in einer Stunde → abwesend an dem Datum
        const half = NM.app.currentHalf(c);
        const blocks = c.assessments.filter((x) => x.kind === 'epo' && x.half === half);
        const a = blocks.find((x) => x.id === (NM.app.state.ui.epoId || {})[c.id]) || blocks[blocks.length - 1];
        const l = a.epo.lessons.slice().sort((x, y) => (x.date || '').localeCompare(y.date || '')).pop();
        NM.app.select({ tab: 'epo' }); await wait();
        const cell = () => document.querySelector('[data-focus-key="epo-' + q.id + '-' + l.id + '"]');
        cell().value = 'kh'; cell().dispatchEvent(new Event('change')); await wait();
        out.epoK = A.get(c, l.date, q.id) === 'a';
        // Kurs & Schüler: Karte, reihum a → e → u → –, k folgt
        NM.app.select({ tab: 'course' }); await wait();
        out.card = !!document.querySelector('.att-card') && document.querySelectorAll('.att-table thead th.att-day').length === A.dates(c, half).length;
        const btn = () => document.querySelector('[data-att="' + q.id + '|' + l.date + '"]');
        out.cellA = btn() && btn().textContent === 'A';
        btn().click(); await wait();
        out.cellE = btn().textContent === 'E' && A.get(c, l.date, q.id) === 'e' && a.epo.entries[q.id][l.id].r === 'k';
        btn().click(); await wait(); btn().click(); await wait();
        out.cellNone = btn().textContent === '' && A.get(c, l.date, q.id) === '' && JSON.stringify(a.epo.entries[q.id][l.id]) === JSON.stringify({ r: '', hw: 'h' });
        btn().click(); await wait(); btn().click(); await wait();  // e
        out.totals = JSON.stringify(A.totals(c, half, q.id)).includes('"e":' + A.hoursOf(c.attendance[l.date]));
        // + Tag mit 2 Stunden
        document.querySelector('[data-att-add]').click(); await wait();
        const d = document.querySelector('[data-att-date]'), hrs = document.querySelector('[data-att-hours]');
        const newDay = half === NM.grades.halvesFor(c)[0] ? '2026-10-05' : '2027-03-15';
        d.value = newDay; hrs.value = '2';
        [...document.querySelectorAll('dialog button')].find((b) => b.textContent === 'Hinzufügen').click(); await wait(300);
        out.added = !!c.attendance[newDay] && c.attendance[newDay].hours === 2 && !!document.querySelector('[data-att-day="' + newDay + '"]');
        const uBefore = A.totals(c, half, p.id).u;
        document.querySelector('[data-att="' + p.id + '|' + newDay + '"]').click(); await wait();
        document.querySelector('[data-att="' + p.id + '|' + newDay + '"]').click(); await wait();
        document.querySelector('[data-att="' + p.id + '|' + newDay + '"]').click(); await wait();
        const pt = A.totals(c, half, p.id);
        out.unexcused = pt.u === uBefore + 2;
        // Notenübersicht: Spalte Fehlst., Druckauswahl mit Fehlzeiten
        NM.app.select({ tab: 'overview' }); await wait();
        out.ovCol = [...document.querySelectorAll('.overview-table th')].some((th) => th.textContent === 'Fehlst.')
          && [...document.querySelectorAll('.overview-table tbody tr')].some((tr) => tr.textContent.includes(p.last) && tr.querySelector('td.att-col').textContent === pt.hours + ' (' + pt.u + ' U)');
        document.querySelector('[data-print-menu]').click(); await wait();
        out.menu = !!document.querySelector('[data-print="attendance"]');
        document.querySelector('dialog [data-print="attendance"]') && [...document.querySelectorAll('dialog button')].find((b) => /Abbrechen|Schließen/.test(b.textContent + ' ' + (b.getAttribute('aria-label') || ''))) ? [...document.querySelectorAll('dialog button')].find((b) => /Abbrechen|Schließen/.test(b.textContent + ' ' + (b.getAttribute('aria-label') || ''))).click() : null;
        await wait();
        const origPrint = window.print; window.print = () => {};
        try {
            NM.print.attendance(c, half);
            const r = document.getElementById('print-root');
            out.print = r.querySelectorAll('table.p-att tbody tr').length === M.activeStudents(c).length && r.textContent.includes('Fehlzeiten') && r.textContent.includes('unentschuldigt');
        } finally { window.print = origPrint; }
        NM.app.state.dirty = false;
        return out; })()""")
    report("Fehlzeiten: Heute abwesend gespeichert, EPO-k ⇄ Fehlzeit, Karte reihum und + Tag, Spalte in der Notenübersicht, Ausdruck",
           bool(res) and all(res.get(k) for k in ["drawSaved", "groupsSeen", "groupsOff", "epoK", "card", "cellA", "cellE", "cellNone", "totals", "added", "unexcused", "ovCol", "menu", "print"])
           and not br.errors, str(res) + "; ".join(br.errors))


def run_epo_tiles_check(br, base):
    """EPO-Kachelansicht (Tablet): nach Sitzplan bzw. alphabetisch, Tippen bewertet, Zusätze, k → Fehlzeit, Esc, Touch-Größen."""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    br.call("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)

    def tap(selector):
        r = br.eval("(() => { const el = document.querySelector(%s); if (!el) return null; const b = el.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()" % json.dumps(selector))
        if not r:
            return False
        br.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": r[0], "y": r[1]}])
        br.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        br.eval("new Promise((r) => setTimeout(r, 250))")
        return True

    setup = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0], M = NM.model;
        const ids = M.activeStudents(c).map((s) => s.id);
        c.seatingPlans = [{ id: 'r1', name: 'Raum 1', cols: 6, rows: 3, desk: 'top', pos: {} }];
        ids.slice(0, ids.length - 1).forEach((id, i) => (c.seatingPlans[0].pos[id] = { x: i % 5, y: Math.floor(i / 5) }));
        NM.app.state.ui.seatingId = { [c.id]: 'r1' };
        NM.app.select({ courseId: c.id, tab: 'epo' }); await wait();
        document.querySelector('[data-tiles-open]').click(); await wait();
        const half = NM.app.currentHalf(c);
        const blocks = c.assessments.filter((x) => x.kind === 'epo' && x.half === half);
        const a = blocks.find((x) => x.id === (NM.app.state.ui.epoId || {})[c.id]) || blocks[blocks.length - 1];
        window.__t = { c, a, l: a.epo.lessons.slice().sort((x, y) => (x.date || '').localeCompare(y.date || '')).pop(), ids };
        const tiles = [...document.querySelectorAll('.tiles-grid [data-tile]')];
        const t0 = document.querySelector('[data-tile="' + ids[6] + '"]');
        return { overlay: !!document.querySelector('.epo-tiles'), tiles: tiles.length, free: document.querySelectorAll('.tiles-free [data-tile]').length,
                 pos: [t0.style.gridColumn, t0.style.gridRow], desk: !!document.querySelector('.tiles-desk'),
                 minH: Math.min(...tiles.map((t) => t.getBoundingClientRect().height)) }; })()""")
    sid = br.eval("window.__t.ids[2]")
    tap(f'[data-tile="{sid}"]')
    s1 = br.eval("""(() => { const sh = document.querySelector('.tiles-sheet');
        const btns = [...sh.querySelectorAll('.quick-btn')];
        return { open: !sh.hidden, n: btns.length, minBtn: Math.min(...btns.map((b) => Math.min(b.getBoundingClientRect().width, b.getBoundingClientRect().height))) }; })()""")
    tap('.tiles-sheet [data-quick="+"]')
    s2 = br.eval("""(() => { const { a, l, ids } = window.__t; const e = (a.epo.entries[ids[2]] || {})[l.id];
        return { r: e && e.r, closed: document.querySelector('.tiles-sheet').hidden, cls: document.querySelector('[data-tile="' + ids[2] + '"]').classList.contains('r-p') }; })()""")
    tap(f'[data-tile="{sid}"]')
    tap('.tiles-sheet [data-quick="m"]')
    tap('.tiles-sheet [data-quick="k"]')
    s3 = br.eval("""(() => { const { c, a, l, ids } = window.__t; const e = a.epo.entries[ids[2]][l.id];
        return { cell: NM.grades.epoCellText(e), att: NM.attendance.get(c, l.date, ids[2]), text: document.querySelector('[data-tile="' + ids[2] + '"]').textContent }; })()""")
    s4 = br.eval("""(async () => { const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const { c, ids } = window.__t;
        document.querySelector('[data-tile="' + ids[0] + '"]').click(); await wait();
        const esc = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
        esc(); await wait();
        const sheetClosed = document.querySelector('.tiles-sheet').hidden && !!document.querySelector('.epo-tiles');
        esc(); await wait();
        const gone = !document.querySelector('.epo-tiles');
        // ohne Sitzplätze: alphabetisch
        c.seatingPlans[0].pos = {};
        document.querySelector('[data-tiles-open]').click(); await wait();
        const order = [...document.querySelectorAll('.tiles-grid [data-tile]')].map((t) => t.dataset.tile);
        const alpha = JSON.stringify(order) === JSON.stringify(NM.model.sortStudents(NM.model.activeStudents(c)).map((s) => s.id)) && !document.querySelector('.tiles-desk');
        document.querySelector('[data-tiles-close]').click(); await wait();
        NM.app.state.dirty = false;
        return { sheetClosed, gone, alpha, closed: !document.querySelector('.epo-tiles') }; })()""")
    br.call("Emulation.setTouchEmulationEnabled", enabled=False)
    ok = (bool(setup) and setup["overlay"] and setup["tiles"] == 11 and setup["free"] == 1 and setup["pos"] == ["2", "3"] and setup["desk"] and setup["minH"] >= 44
          and s1["open"] and s1["n"] == 9 and s1["minBtn"] >= 44
          and s2["r"] == "+" and s2["closed"] and s2["cls"]
          and s3["cell"] == "km" and s3["att"] == "a" and "k" in s3["text"]
          and all(s4.values()))
    report("EPO-Kacheln (Touch): nach Sitzplan mit Pult und „Ohne Platz“, Tippen bewertet, m und k (Fehlzeit), Esc, alphabetisch ohne Plätze, Touch-Größen ≥ 44 px",
           ok and not br.errors, str([setup, s1, s2, s3, s4]) + "; ".join(br.errors))


def run_print_head_check(br, base):
    """Einheitlicher Druckkopf (1.47): Einstellungen mit Logo-Upload (verkleinert), Kopf in allen Druckarten, Zettel kompakt, leere Angaben fallen weg."""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const out = {}, db = NM.app.db(), P = db.settings.print;
        const origPrint = window.print; window.print = () => {};
        try {
            out.demo = [P.schoolName, P.teacher, P.logo];
            NM.app.select({ tab: 'settings' }); await wait();
            const field = (k) => document.querySelector('[data-print-field="' + k + '"]');
            out.card = [field('schoolName').value, field('teacher').value, !document.querySelector('[data-print-logo]')];
            field('teacher').value = '  T. Lehrkraft '; field('teacher').dispatchEvent(new Event('change')); await wait();
            out.teacher = P.teacher;
            // Logo 1200 × 400 hochladen → 600 × 200
            const cv = document.createElement('canvas'); cv.width = 1200; cv.height = 400;
            const g = cv.getContext('2d'); g.fillStyle = '#c00'; g.fillRect(0, 0, 1200, 400);
            const blob = await new Promise((r) => cv.toBlob(r, 'image/png'));
            const dt = new DataTransfer(); dt.items.add(new File([blob], 'logo.png', { type: 'image/png' }));
            const inp = document.querySelector('[data-print-logo-file]'); inp.files = dt.files; inp.dispatchEvent(new Event('change'));
            for (let i = 0; i < 30 && !P.logo; i++) await wait(100);
            await wait();
            const img = new Image(); img.src = P.logo; await img.decode();
            out.logo = [P.logo.slice(0, 22), img.naturalWidth, img.naturalHeight, !!document.querySelector('[data-print-logo]')];
            // kein Bild → abgelehnt, Logo bleibt
            const dt2 = new DataTransfer(); dt2.items.add(new File(['x'], 'a.txt', { type: 'text/plain' }));
            inp.files = dt2.files; inp.dispatchEvent(new Event('change')); await wait();
            out.reject = P.logo.startsWith('data:image/png');
            // Kopf in den Druckarten
            const c = db.courses[0], half = NM.app.currentHalf(c);
            const test = c.assessments.find((a) => a.kind === 'test' && a.half === half && !a.ungraded) || c.assessments.find((a) => a.kind === 'test');
            const epo = c.assessments.find((a) => a.kind === 'epo');
            const pres = c.assessments.find((a) => a.kind === 'pres');
            const root = () => document.getElementById('print-root');
            const head = (fn) => { fn(); const hs = [...root().querySelectorAll('.p-head')]; const h0 = hs[0];
                const r = h0 ? { n: hs.length, compact: h0.classList.contains('p-head-compact'), logo: !!h0.querySelector('img.p-logo'), school: h0.textContent.includes('Beispielschule'),
                    teacher: h0.textContent.includes('T. Lehrkraft'), course: h0.textContent.includes(NM.model.courseTitle(c)), old: !!root().querySelector('.p-header, .p-mr-head, .p-slip-head, .p-epo-slip-head') } : null;
                document.body.classList.remove('printing'); return r; };
            out.kinds = {
                course: head(() => NM.print.course(c, half)),
                year: head(() => NM.print.course(c, 'Jahr')),
                testList: head(() => NM.print.test(c, test, 'list')),
                testKey: head(() => NM.print.test(c, test, 'key')),
                slips: head(() => NM.print.test(c, test, 'slips')),
                epo: head(() => NM.print.epo(c, epo)),
                epoSlips: head(() => NM.print.epoSlips(c, epo)),
                presList: head(() => NM.print.pres(c, pres, 'list')),
                presBlank: head(() => NM.print.pres(c, pres, 'blank')),
                guide: head(() => NM.print.presGuide({ title: 'Plakat', course: c, criteria: pres.pres.criteria })),
                seating: head(() => NM.print.seating(c)),
                attendance: head(() => NM.print.attendance(c, half)),
            };
            NM.print.test(c, test, 'list');
            out.date = root().querySelector('.p-head .p-meta').textContent.includes('Testdatum ' + NM.util.fmtDate(test.date));
            document.body.classList.remove('printing');
            NM.print.test(c, test, 'slips');
            const ch = root().querySelector('.p-head-compact');
            out.compactRow = [!!ch.querySelector('.p-head-person'), ch.querySelector('.p-head-right').textContent.includes(test.name), !ch.textContent.includes('T. Lehrkraft')];
            document.body.classList.remove('printing');
            // leere Angaben fallen weg: wie früher Titel links
            Object.assign(P, { schoolName: '', teacher: '', logo: '' });
            NM.print.course(c, half);
            const hd = root().querySelector('.p-head');
            out.empty = [!hd.classList.contains('with-school'), !hd.querySelector('.p-school'), !hd.textContent.includes('Lehrkraft'), !!hd.querySelector('.p-head-row > .p-head-title h1')];
            document.body.classList.remove('printing');
            // Migration und Prüfung
            const d2 = { schema: NM.model.SCHEMA, settings: { print: { schoolName: 7, teacher: ' X ', logo: 'javascript:alert(1)' } }, years: [], courses: [] };
            NM.model.migrate(d2);
            out.migrate = d2.settings.print;
            const d3 = { schema: NM.model.SCHEMA, settings: { print: { logo: 'http://x/y.png' } }, years: [], courses: [] };
            out.check = NM.model.check(d3).some((x) => x.where === 'Einstellungen');
            const d4 = { schema: NM.model.SCHEMA, years: [], courses: [] }; NM.model.migrate(d4);
            out.fresh = d4.settings.print;
        } finally { window.print = origPrint; NM.app.state.dirty = false; }
        return out; })()""")
    k = (res or {}).get("kinds", {})
    full = [n for n in k if n not in ("slips", "epoSlips")]
    ok = (bool(res) and res["demo"] == ["Beispielschule", "M. Muster", ""] and res["card"] == ["Beispielschule", "M. Muster", True]
          and res["teacher"] == "T. Lehrkraft" and res["logo"] == ["data:image/png;base64,", 600, 200, True] and res["reject"]
          and all(k.get(n) and not k[n]["compact"] and k[n]["logo"] and k[n]["school"] and k[n]["teacher"] and k[n]["course"] and not k[n]["old"] for n in full)
          and all(k.get(n) and k[n]["compact"] and k[n]["logo"] and k[n]["school"] and k[n]["n"] > 1 and not k[n]["old"] for n in ("slips", "epoSlips"))
          and res["date"] and all(res["compactRow"]) and all(res["empty"])
          and res["migrate"] == {"schoolName": "", "teacher": "X", "logo": ""} and res["check"]
          and res["fresh"] == {"schoolName": "", "teacher": "", "logo": ""})
    report("Druckkopf: Schulname/Lehrkraft/Logo (verkleinert auf 600 px) in den Einstellungen, ein Kopf für alle Druckarten, Zettel kompakt, leere Angaben fallen weg, Migration/Prüfung",
           ok and not br.errors, str(res) + "; ".join(br.errors))


def run_draw_check(br, base):
    print("Ziehen (Pool, Auffüllen, Noten, Rückgängig):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = () => new Promise((r) => setTimeout(r, 150));
        const c = NM.app.db().courses[0];                     // 12 Personen
        NM.app.state.ui.drawCount = 5;
        NM.app.select({ courseId: c.id, tab: 'draw' }); await wait();
        const D = NM.views.draw, out = {};
        const click = (t) => [...document.querySelectorAll('button')].find((b) => b.textContent.includes(t)).click();
        const nA = c.assessments.length;
        click('🎲 Ziehen'); await wait();
        const h1 = c.draw.history[0];
        out.first = [h1.sids.length, D.pool(c).length, c.assessments.length - nA, new Set(h1.sids).size];
        click('🎲 Ziehen'); await wait();
        const h2 = c.draw.history[1];
        out.noRepeat = h2.sids.every((sid) => !h1.sids.includes(sid));
        // Ein Abwesender und ein Herausgenommener werden übersprungen
        const rest = D.pool(c).map((s) => s.id);           // 2 übrig
        out.restBefore = rest.length;
        click('🎲 Ziehen'); await wait();                        // 2 übrig + 3 aus neu gefülltem Pool
        const h3 = c.draw.history[2];
        out.refill = [h3.sids.length, rest.every((sid) => h3.sids.includes(sid)), new Set(h3.sids).size, D.pool(c).length];
        // Note eintragen landet in der Notenspalte
        const inp = document.querySelector('.draw-card .grade-input');
        inp.value = '2-'; inp.dispatchEvent(new Event('change')); await wait();
        const a3 = c.assessments.find((a) => a.id === h3.aid);
        out.grade = [Object.keys(a3.manual.grades).length, a3.cat, a3.kind];
        // Rückgängig: Pool wie vorher, Spalte weg
        click('Rückgängig'); await wait(); document.querySelector('dialog .btn-danger, dialog .btn-primary').click(); await wait();
        out.undo = [c.draw.history.length, D.pool(c).length, !!c.assessments.find((a) => a.id === h3.aid)];
        // Notenübersicht: Felder der Nicht-Gezogenen ausgegraut
        NM.app.select({ tab: 'overview' }); await wait();
        const h2a = c.assessments.find((a) => a.id === h2.aid);
        const cells = NM.model.activeStudents(c).map((s) => document.querySelector(`[data-focus-key="ov-${h2a.id}-${s.id}"]`).closest('td'));
        out.greyed = [cells.filter((td) => td.classList.contains('not-drawn')).length, cells.length - h2.sids.length];
        NM.app.select({ tab: 'draw' }); await wait();
        // Note in einer früheren Ziehung nachtragen (Liste zeigt die erste Ziehung)
        const hi = document.querySelector('.draw-hist-item .grade-input');
        hi.value = '3+'; hi.dispatchEvent(new Event('change')); await wait();
        const a1 = c.assessments.find((a) => a.id === h1.aid);
        out.histGrade = [Object.keys(a1.manual.grades).length, NM.grades.label(Object.values(a1.manual.grades)[0].p, 'sek1'), document.querySelectorAll('.draw-hist-item .grade-input').length];
        // 2.17: frühere Ziehung löschen – Rückfrage nennt die Note, Spalte weg, Gezogene zurück, letzte bleibt
        document.querySelector(`[data-draw-delete="${h1.id}"]`).click(); await wait();
        const dlg = document.querySelector('dialog');
        out.delAsk = !!dlg && dlg.textContent.includes('Eine eingetragene Note geht');
        dlg.querySelector('.btn-danger').click(); await wait();
        out.del = [c.draw.history.map((e) => e.id).join() === h2.id, !c.assessments.some((a) => a.id === h1.aid), D.pool(c).length, !document.querySelector('[data-draw-delete]')];
        // Haken „Im Pool“ und „heute abwesend“: bei vollem Pool alle anderen 10 ziehen, ohne dass aufgefüllt wird
        // (beim Auffüllen kämen Herausgenommene laut Doku zurück – das darf hier nicht vom Zufall der vorigen Ziehungen abhängen)
        c.draw.out = {};
        const [away, outS] = NM.model.activeStudents(c);
        c.draw.out[outS.id] = { how: 'manual', date: '2026-10-21' };
        const pick = D.drawStudents(c, 10, new Set([away.id]), () => 0);
        out.skip = [pick.sids.includes(away.id), pick.sids.includes(outS.id), !c.draw.out[away.id], pick.refilled, pick.sids.length];
        return out; })()""")
    ok = bool(res) and res["first"] == [5, 7, 1, 5] and res["noRepeat"] and res["restBefore"] == 2 \
        and res["refill"][0] == 5 and res["refill"][1] and res["refill"][2] == 5 and res["refill"][3] == 7 \
        and res["grade"] == [1, "other", "manual"] and res["undo"] == [2, 2, False] and res["histGrade"] == [1, "3+", 5] and res["greyed"][0] == res["greyed"][1] == 7 and res["skip"] == [False, False, True, False, 10] \
        and res["delAsk"] and res["del"] == [True, True, 7, True]
    report("Ziehen: ohne Wiederholung, Auffüllen, Note (auch nachträglich), Rückgängig, frühere Ziehung löschen, Abwesende/Herausgenommene", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_draw_pools_check(br, base):
    print("Ziehen: benannte Pools, Sammelspalte, Prüfung, Zusammenfassen:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0];          // 12 Personen
        NM.app.state.ui.drawCount = 5;
        NM.app.select({ courseId: c.id, tab: 'draw' }); await wait();
        const q = (sel) => document.querySelector(sel);
        const btn = (t) => [...document.querySelectorAll('button')].find((b) => b.textContent.includes(t));
        const out = {}, nA = c.assessments.length;
        // Neuer Pool
        q('[data-draw-new]').click(); await wait();
        const inp = q('dialog input'); inp.value = 'HA Runde 1'; q('dialog .btn-primary').click(); await wait();
        const pool = c.draw.pools[0], col = () => c.assessments.find((a) => a.id === pool.aid);
        out.created = [c.draw.pools.length, c.assessments.length - nA, col().name, q('.draw-pools .seg.active').textContent, NM.app.state.ui.drawPool[c.id] === pool.id];
        q('[data-draw-go]').click(); await wait();
        // Note für eine Gezogene eintragen
        const gi = q('.draw-card .grade-input'); gi.value = '2'; gi.dispatchEvent(new Event('change')); await wait();
        out.grade = [Object.keys(col().manual.grades).length, pool.history.length];
        out.check = q('.draw-check') ? q('.draw-check summary').textContent : null;
        // Notenübersicht: eine Spalte, Nicht-Gezogene blass
        NM.app.select({ tab: 'overview' }); await wait();
        const cells = NM.model.activeStudents(c).map((s) => q(`[data-focus-key="ov-${pool.aid}-${s.id}"]`).closest('td'));
        out.overview = [cells.filter((td) => td.classList.contains('not-drawn')).length, !!q('.overview-table').textContent.includes('HA Runde 1')];
        NM.app.select({ tab: 'draw' }); await wait();
        q('[data-draw-go]').click(); await wait();
        q('[data-draw-go]').click(); await wait();          // nur noch 2 übrig
        out.finished = [pool.history.length, NM.draw.finished(c, pool), !!q('.draw-done'), !q('[data-draw-go]'), c.assessments.length - nA, q('.draw-pools .seg.active').textContent.endsWith('✓')];
        // Rückgängig der letzten Ziehung: 2 wieder übrig, kein Fehler
        btn('Rückgängig').click(); await wait(); q('dialog .btn-primary, dialog .btn-danger').click(); await wait();
        out.undo = [pool.history.length, NM.draw.left(c, pool).length, !!q('[data-draw-go]')];
        // Klassisch: drei Ziehungen, dann zusammenfassen
        q('[data-draw-pool="classic"]').click(); await wait();
        NM.app.state.ui.drawCount = 3;
        for (let i = 0; i < 3; i++) { btn('🎲 Ziehen').click(); await wait(); }
        const hist = c.draw.history.slice(-3);
        const half = NM.app.currentHalf(c);
        for (const e of hist) c.assessments.find((a) => a.id === e.aid).manual.grades[e.sids[0]] = { p: 8 };
        NM.app.commit(); await wait();
        q('[data-draw-merge]').click(); await wait();
        const boxes = [...document.querySelectorAll('dialog [data-merge-aid]')];
        q('dialog [data-merge-name]').value = 'HA alt';
        q('dialog .btn-primary').click(); await wait(300);
        const merged = c.draw.pools.find((p) => p.name === 'HA alt');
        out.merge = [boxes.length >= 3, !!merged, c.draw.history.length, merged && Object.keys(c.assessments.find((a) => a.id === merged.aid).manual.grades).length,
                     hist.every((e) => !c.assessments.some((a) => a.id === e.aid)), merged && q('.draw-pools .seg.active').textContent === 'HA alt'];
        // Pool löschen: Spalte bleibt
        q('[data-draw-del]').click(); await wait(); q('dialog .btn-primary').click(); await wait();
        out.del = [c.draw.pools.some((p) => p.name === 'HA alt'), c.assessments.some((a) => a.name === 'HA alt'), q('.draw-pools .seg.active').dataset.drawPool];
        out.dbcheck = NM.model.check(NM.model.migrate(JSON.parse(JSON.stringify(db)))).filter((p) => p.level === 'fehler').length;
        return out; })()""")
    ok = bool(res) and res["created"] == [1, 1, "HA Runde 1", "HA Runde 1", True] and res["grade"] == [1, 1] and res["check"] and "4 Gezogene noch ohne Note" in res["check"] \
        and res["overview"] == [7, True] and res["finished"] == [3, True, True, True, 1, True] and res["undo"] == [2, 2, True] \
        and res["merge"] == [True, True, 0, 3, True, True] and res["del"] == [False, True, "classic"] and res["dbcheck"] == 0
    report("Ziehen-Pools: neuer Pool mit Sammelspalte, eine Runde bis fertig, Rückgängig, Prüfung, Notenübersicht, Zusammenfassen, Löschen ohne Notenverlust", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_random_check(br, base):
    print("Tools: Zufall (Zahl, Personen, Würfel, Karten):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    js = """(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0];                     // 12 Personen
        const nA = c.assessments.length, drawBefore = JSON.stringify(c.draw || {});
        NM.app.state.ui.random = { min: 1, max: 100, count: 1, noRepeat: false, die: 6, dice: 1, deck: '52' };
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(300);
        const S = NM.views.random.session(c), out = {};
        const q = (sel) => document.querySelector(sel);
        const set = (sel, v) => { const x = q(sel); if (x.type === 'checkbox') x.checked = v; else x.value = v; x.dispatchEvent(new Event('change')); };
        const go = async (k) => { const b = q(`[data-rnd-go="${k}"]`); b.click(); for (let i = 0; i < 60 && b.disabled; i++) await wait(100); };
        out.tools = document.querySelectorAll('.rnd-tool .rnd-full').length;
        // Zufallszahl (mit Animation), danach ohne Animation viele Male
        set('[data-rnd-min]', '5'); set('[data-rnd-max]', '7');
        await go('number');
        out.number = [Number(q('.rnd-number').textContent) === S.numbers[0], S.numbers[0] >= 5 && S.numbers[0] <= 7];
        out.nA = nA; out.drawBefore = drawBefore;
        return out; })()"""
    res = br.eval(js)
    br.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
    res2 = br.eval("""(async () => {
        const wait = (ms = 60) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0];
        const S = NM.views.random.session(c), out = {};
        const q = (sel) => document.querySelector(sel);
        const set = (sel, v) => { const x = q(sel); if (x.type === 'checkbox') x.checked = v; else x.value = v; x.dispatchEvent(new Event('change')); };
        const go = async (k) => { const b = q(`[data-rnd-go="${k}"]`); b.click(); for (let i = 0; i < 60 && b.disabled; i++) await wait(100); await wait(); };
        for (let i = 0; i < 30; i++) await go('number');
        out.range = [Math.min(...S.numbers), Math.max(...S.numbers), S.numbers.length];
        // Personen: keine Wiederholung, Auffüllen, Abwesende
        set('[data-rnd-count]', '5'); set('[data-rnd-norepeat]', true);
        await go('people'); const a = S.people.slice();
        await go('people'); const b = S.people.slice();
        out.people = [a.length, b.length, b.some((x) => a.includes(x)), document.querySelectorAll('.rnd-people .draw-card').length, /object/.test(q('.rnd-people').textContent)];
        const rest = NM.model.activeStudents(c).map((s) => s.id).filter((id) => !a.includes(id) && !b.includes(id));
        await go('people');
        out.refill = [rest.every((id) => S.people.includes(id)), new Set(S.people).size];
        const awayId = NM.model.activeStudents(c)[0].id; NM.views.draw.setAbsent(c, awayId, true);
        const away = NM.views.draw.absent(c);
        set('[data-rnd-norepeat]', false); set('[data-rnd-count]', '12');
        await go('people');
        out.absent = [S.people.length, S.people.includes(awayId), away.has(awayId)];
        NM.views.draw.setAbsent(c, awayId, false);
        // Würfel: 3 × W20, Ergebnis vorn
        set('[data-rnd-die]', '20'); set('[data-rnd-dice]', '3');
        await go('dice');
        const cv = [...document.querySelectorAll('.rnd-dice canvas')];
        out.dice = [cv.length, cv.map((x) => Number(x.dataset.value)).join() === S.dice.values.join(), q('.rnd-sum').textContent === S.dice.values.join(' + ') + ' = ' + S.dice.sum,
                    S.dice.rest.every((r, i) => NM.random.frontLabel(20, NM.random.qMatrix(r)) === S.dice.values[i]), S.dice.values.every((v) => v >= 1 && v <= 20)];
        // Karten: 52, Skat, eigene
        out.pile = [!!q('.rnd-pile .rnd-pile-card'), q('.rnd-pile').textContent];
        for (let i = 0; i < 3; i++) await go('card');
        const d52 = S.decks['52'];
        const img = q('.rnd-hand .rnd-card img.rnd-card-front');
        out.cards = [d52.left.length, new Set(d52.drawn.map((x) => x.id)).size, document.querySelectorAll('.rnd-mini').length, img.getAttribute('src') === `cards/${d52.last[0].suit}${d52.last[0].rank}.svg`, /49 von 52/.test(q('[data-rnd="cards"]').textContent)];
        await new Promise((r) => { if (img.complete) r(); else img.onload = img.onerror = r; });
        out.svg = img.naturalWidth > 0;
        // mehrere Karten auf einmal, auch per Klick auf den Stapel
        set('[data-rnd-ncards]', '5'); await go('card');
        out.multi = [d52.last.length, document.querySelectorAll('.rnd-hand .rnd-card').length, d52.left.length, new Set(d52.drawn.map((x) => x.id)).size, d52.drawn.slice(0, 5).map((x) => x.id).join() === d52.last.map((x) => x.id).join()];
        q('.rnd-pile').click(); await wait();
        out.pileClick = [d52.left.length, document.querySelectorAll('.rnd-hand .rnd-card').length];
        set('[data-rnd-ncards]', '50'); await go('card');
        out.rest = [d52.left.length, d52.last.length, q('.rnd-pile').classList.contains('empty'), q('[data-rnd-go="card"]').disabled, !!q('.rnd-pile')];
        set('[data-rnd-ncards]', '1');
        q('[data-rnd-shuffle]').click(); await wait();
        out.shuffle = S.decks['52'].left.length;
        set('[data-rnd-deck]', '32'); await go('card');
        out.skat = [S.decks['32'].total, S.decks['32'].left.length, ['7', '8', '9', '10', 'B', 'D', 'K', 'A'].includes(S.decks['32'].drawn[0].rank)];
        set('[data-rnd-deck]', 'custom');
        out.customHidden = q('.rnd-edit').hidden;
        set('[data-rnd-cards]', ['Thema A', '', '  Thema B ', 'Rolle C'].join(String.fromCharCode(10)));
        q('[data-rnd-cards-save]').click(); await wait(300);
        for (let i = 0; i < 4; i++) await go('card');
        const dc = S.decks.custom;
        out.custom = [JSON.stringify(c.randomCards), dc.drawn.length, dc.drawn.map((x) => x.text).sort().join('|'), q('[data-rnd-go="card"]').disabled, q('.rnd-hand .rnd-card-text').textContent.length > 0];
        // nichts in der Notenliste, Ziehen-Pool unverändert
        out.untouched = [c.assessments.length === %d, JSON.stringify(c.draw || {}) === %s];
        return out; })()""".replace('%d', str(res and res.get('nA'))).replace('%s', json.dumps(res and res.get('drawBefore'))))
    br.call("Emulation.setEmulatedMedia", features=[])
    ok = bool(res) and bool(res2) and res["tools"] == 6 and res["number"] == [True, True] \
        and res2["range"][0] >= 5 and res2["range"][1] <= 7 and res2["range"][0] < res2["range"][1] \
        and res2["people"] == [5, 5, False, 5, False] and res2["refill"] == [True, 5] and res2["absent"] == [11, False, True] \
        and res2["dice"] == [3, True, True, True, True] and res2["pile"] == [True, "52"] and res2["cards"] == [49, 3, 2, True, True] and res2["svg"] and res2["multi"] == [5, 5, 44, 8, True] \
        and res2["pileClick"] == [39, 5] and res2["rest"] == [0, 39, True, True, True] and res2["shuffle"] == 52 \
        and res2["skat"] == [32, 31, True] and res2["customHidden"] is False \
        and res2["custom"] == ['["Thema A","Thema B","Rolle C"]', 3, "Rolle C|Thema A|Thema B", True, True] and res2["untouched"] == [True, True]
    report("Zufall: Zahl im Bereich, Personen ohne Wiederholung/Abwesende, 3D-Würfel mit Summe, Karten (Bilder, Stapel, mehrere, 52/32/eigene), keine Noten", ok and not br.errors, str(res) + str(res2) + "; ".join(br.errors))


MOODLE_HEAD = 'Nachname,Vorname,E-Mail-Adresse,Status,Begonnen,Beendet,Dauer,"Bewertung/2,00"'
MOODLE_ANSWERS = "\n".join([
    MOODLE_HEAD + ",Frage 1,Antwort 1,Richtige Antwort 1,Frage 2,Antwort 2,Richtige Antwort 2",
    "Becker,Lea,lea@x.de,Beendet,1. September 2026  10:05,x,x,\"2,00\",Wie viel ist 2+2?,4,4,Hauptstadt?,Berlin,Berlin",
    "Demir,Can,can@x.de,Beendet,1. September 2026  10:05,x,x,\"1,00\",Wie viel ist 2+2?,5,4,Hauptstadt?,Berlin,Berlin",
    "Fischer,Mia,mia@x.de,In Bearbeitung,1. September 2026  10:05,-,-,-,Wie viel ist 2+2?,-,4,Hauptstadt?,-,Berlin",
])
MOODLE_GRADES = "\n".join([
    MOODLE_HEAD + ',"F 1 /1,00","F 2 /1,00"',
    "Becker,Lea,lea@x.de,Beendet,1. September 2026  10:05,x,x,\"2,00\",1,1",
    "Demir,Can,can@x.de,Beendet,1. September 2026  10:05,x,x,\"1,50\",\"0,50\",1",
    "Fischer,Mia,mia@x.de,In Bearbeitung,1. September 2026  10:05,-,-,-,-,-",
    "Gesamtdurchschnitt,,,,,,,\"1,75\",\"0,75\",1",
])


# 2.10: Begleitdatei mit Kompetenzen (erfunden; Fälle wie im echten Export: Lücke, „: “ im Text, Freitext „Bewertung notwendig“)
KOMP_HEAD = 'Nachname,Vorname,E-Mail-Adresse,Status,Begonnen,Beendet,Dauer,"Bewertung/3,00"'
KOMP_ANSWERS = "\n".join([
    KOMP_HEAD + ",Frage 1,Antwort 1,Richtige Antwort 1,Frage 2,Antwort 2,Richtige Antwort 2",
    'Muster,Max,max@example.org,Beendet,24. November 2026  12:21,x,x,"Bisher nicht bewertet","Gegeben sind Zahlen: Welche davon sind Primzahlen?: 4; 7; 9",7,7,"Beschreibe, wie viele Nullstellen eine Parabel haben kann.",-,-',
])
KOMP_GRADES = "\n".join([
    KOMP_HEAD + ',"F 1 /1,00","F 2 /2,00"',
    'Muster,Max,max@example.org,Beendet,24. November 2026  12:21,x,x,"Bisher nicht bewertet",1,"Bewertung notwendig"',
])
def komp_companion(first):
    return json.dumps({"format": "ordonota-moodle-kompetenzen", "formatVersion": 1, "katalog": {"id": "mathe-sek1", "version": 1}, "test": "Probe",
        "fragen": [{"name": "KT-05 Freitext", "textanfang": "Beschreibe, wie viele Nullstellen", "kompetenzen": ["M-K1"]},
                   {"name": "KT-02 Primzahlen", "textanfang": "Gegeben sind Zahlen: Welche davon sind Primzahlen?", "kompetenzen": first}]}, ensure_ascii=False)


# 2.40: Zufallsfragen (erfunden): F1 mit zwei Varianten (gleiche Kompetenzen), F2 mit zwei Varianten (verschiedene Kompetenzen)
KOMP_Z_ANSWERS = "\n".join([
    KOMP_HEAD + ",Frage 1,Antwort 1,Richtige Antwort 1,Frage 2,Antwort 2,Richtige Antwort 2",
    'Muster,Max,max@example.org,Beendet,24. November 2026  12:21,x,x,"3,00","Berechne die Fläche A. Rechteck",1,1,"Löse Aufgabe C. Eins",1,1',
    'Probe,Pia,pia@example.org,Beendet,24. November 2026  12:21,x,x,"3,00","Berechne die Fläche B. Kreis",1,1,"Löse Aufgabe D. Zwei",1,1',
])
KOMP_Z_GRADES = "\n".join([
    KOMP_HEAD + ',"F 1 /1,00","F 2 /2,00"',
    'Muster,Max,max@example.org,Beendet,24. November 2026  12:21,x,x,"3,00",1,2',
    'Probe,Pia,pia@example.org,Beendet,24. November 2026  12:21,x,x,"3,00",1,2',
])
KOMP_Z_COMP = json.dumps({"format": "ordonota-moodle-kompetenzen", "formatVersion": 1, "katalog": {"id": "mathe-sek1", "version": 1}, "test": "Zufall",
    "fragen": [{"name": "GW10-07a1", "textanfang": "Berechne die Fläche A.", "kompetenzen": ["M-L3", "M-K1"]},
               {"name": "GW10-07a2", "textanfang": "Berechne die Fläche B.", "kompetenzen": ["M-K1", "M-L3"]},
               {"name": "GW10-08a1", "textanfang": "Löse Aufgabe C.", "kompetenzen": ["M-L1"]},
               {"name": "GW10-08a2", "textanfang": "Löse Aufgabe D.", "kompetenzen": ["M-K2"]}]}, ensure_ascii=False)


def run_pomodoro_check(br, base):
    print("Pomodoro-Timer (Einstellung, Kopfzeile, Phasen):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const P = NM.pomodoro, st = P.state();
        P.reset();
        const out = { off: !document.querySelector('.pomo') };
        NM.app.select({ tab: 'settings' }); await wait();
        const box = [...document.querySelectorAll('label.check')].find((l) => l.textContent.includes('Pomodoro')).querySelector('input');
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        const pomo = () => document.querySelector('.pomo');
        const btn = (t) => [...pomo().querySelectorAll('button')].find((b) => b.title === t);
        out.on = [!!pomo(), pomo().className, document.querySelector('.pomo-time').textContent, ['Start', 'Pause', 'Zurücksetzen', 'Pomodoro-Einstellungen'].every((t) => !!btn(t))];
        const settings = NM.app.db().settings.pomodoro;
        settings.tick = 'off'; settings.alarm = 'off';
        btn('Start').click(); await wait();
        out.work = [pomo().className, btn('Start').disabled, btn('Pause').disabled];
        btn('Pause').click(); await wait();
        out.paused = [pomo().className, st.running];
        btn('Start').click(); await wait();
        st.endsAt = Date.now() - 10; P.tick(); await wait();           // Pomodoro vorbei → kurze Pause
        out.brk = [pomo().className, st.phase, st.index, document.querySelector('.pomo-time').textContent <= '05:00'];
        btn('Pause').click(); await wait();
        out.brkPaused = pomo().className;
        btn('Zurücksetzen').click(); await wait();
        out.reset = [pomo().className, st.phase, st.index, document.querySelector('.pomo-time').textContent];
        btn('Pomodoro-Einstellungen').click(); await wait();
        out.dialog = document.querySelectorAll('dialog input[type=number]').length;
        const work = document.querySelector('dialog input[type=number]:nth-of-type(1)');
        const f = [...document.querySelectorAll('dialog label.field')].find((l) => l.textContent.startsWith('Länge eines Pomodoros')).querySelector('input');
        f.value = '30'; f.dispatchEvent(new Event('change')); await wait();
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.len = [settings.work, document.querySelector('.pomo-time').textContent];
        box.checked = false;
        NM.app.select({ tab: 'settings' }); await wait();
        const box2 = [...document.querySelectorAll('label.check')].find((l) => l.textContent.includes('Pomodoro')).querySelector('input');
        box2.checked = false; box2.dispatchEvent(new Event('change')); await wait();
        out.offAgain = !document.querySelector('.pomo');
        return out; })()""")
    ok = bool(res) and res["off"] and res["on"] == [True, "pomo pomo-idle", "25:00", True] and res["work"] == ["pomo pomo-work", True, False] \
        and res["paused"] == ["pomo pomo-paused", False] and res["brk"] == ["pomo pomo-break", "short", 1, True] and res["brkPaused"] == "pomo pomo-paused" \
        and res["reset"] == ["pomo pomo-idle", "work", 1, "25:00"] and res["dialog"] == 4 and res["len"] == [30, "30:00"] and res["offAgain"]
    report("Pomodoro: aktivieren, Start (rot), Pause (gelb), Pausenphase (grün), Zurücksetzen, Einstellungen, deaktivieren", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_transition_check(br, base):
    print("Weiche Übergänge (Reiter, Kurs, Halbjahr):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const enter = () => document.getElementById('view').classList.contains('view-enter');
        const ink = () => { const i = document.querySelector('.tab-ink'), a = document.querySelector('.tab.active');
            return Math.abs(i.getBoundingClientRect().left - a.getBoundingClientRect().left) < 1 && Math.abs(i.offsetWidth - a.offsetWidth) < 1; };
        const c = NM.app.db().courses;
        const out = {};
        NM.app.select({ courseId: c[0].id, tab: 'tests' });
        out.tab = [enter(), document.querySelector('.tab-ink').classList.contains('moving')];
        await wait(); out.inkTab = ink();
        NM.app.commit(); await wait();
        out.input = [enter(), document.querySelector('.tab-ink').classList.contains('moving')];
        NM.app.setHalf(c[0], 'HJ2'); await wait(50);
        out.half = enter();
        NM.app.rerender(); await wait();
        out.after = enter();
        NM.app.select({ courseId: c[1].id }); await wait(50);
        out.course = [enter(), document.querySelector('.tab-ink').classList.contains('moving')];
        await wait(); out.inkCourse = ink();
        return out; })()""")
    ok = bool(res) and res["tab"] == [True, True] and res["inkTab"] and res["input"] == [False, False] and res["half"] and not res["after"] \
        and res["course"] == [True, False] and res["inkCourse"]
    report("Übergang bei Reiter/Kurs/Halbjahr, nicht beim Neuzeichnen nach Eingaben; Unterstrich am aktiven Reiter", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_sidebar_check(br, base):
    print("Kursliste ein-/ausklappen:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const side = () => document.querySelector('.sidebar');
        const out = { open: side().getBoundingClientRect().width };
        document.querySelector('.side-toggle').click(); await wait(450);     // Gleitanimation abwarten
        const chips = [...document.querySelectorAll('.course-chip:not(.people-link)')];
        out.closed = [side().classList.contains('collapsed'), side().getBoundingClientRect().width, chips.length, NM.app.state.ui.sideCollapsed];
        out.closed.push(!!document.querySelector('.course-chip.people-link'));
        chips[1].click(); await wait();
        out.switch = [NM.app.currentCourse().id === NM.app.db().courses[1].id, side().classList.contains('collapsed'), document.querySelectorAll('.course-chip.active').length];
        document.querySelector('.side-toggle').click(); await wait(450);
        out.reopen = [side().classList.contains('collapsed'), document.querySelectorAll('.course-item:not(.people-link)').length, !!document.querySelector('.course-item.people-link'), !!document.querySelector('.course-chip.people-link')];
        return out; })()""")
    ok = bool(res) and res["open"] > 200 and res["closed"][0] and res["closed"][1] < 80 and res["closed"][2] == 2 and res["closed"][3] is True and res["closed"][4] is True \
        and res["switch"] == [True, True, 1] and res["reopen"] == [False, 2, True, False]
    report("Kursliste: einklappen, Kurs über Kürzel wechseln, ausklappen", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_competency_check(br, base):
    print("Kompetenzkataloge (2.9): Einstellungen, Kursdaten, Raster im Test:")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const C = NM.competencies, db = NM.app.db(), out = {};
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded);
        // Raster im Test
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const card = document.querySelector('[data-comp-card]');
        out.grid = !!card && card.querySelectorAll('tbody tr[data-comp-task]').length === a.test.tasks.length && card.querySelectorAll('thead th.comp-col').length === 12;
        const foot = [...card.querySelectorAll('tfoot td')].map((td) => td.textContent);
        out.foot = foot[0] === '10' && foot[7] === '10' && foot[9] === '18' && foot[1] === '–';
        const box = card.querySelector('tr[data-comp-task="a1"] input[data-comp="M-K2"]');
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        out.toggle = a.test.tasks[0].competencies.join() === 'M-K6,M-L1,M-K2';
        out.chip = document.querySelector('.task .task-comp').textContent === 'K6 · L1 · K2';
        out.footAfter = [...document.querySelectorAll('[data-comp-card] tfoot td')][1].textContent === '4';
        out.fewNone = !document.querySelector('[data-comp-card] tfoot td.comp-few');
        const bonus = a.test.tasks.find((x) => x.id === 'a5'); bonus.max = 2; NM.app.rerender(); await wait();
        const few = document.querySelectorAll('[data-comp-card] tfoot td.comp-few');
        out.few = few.length === 1 && few[0].textContent === '2';
        bonus.max = 3; NM.app.rerender(); await wait();
        // Teile der Leitideen (2.30): zu, aufklappbar, benutzte bleiben sichtbar
        const ncols = () => document.querySelectorAll('[data-comp-card] thead th.comp-col').length;
        const exp = () => document.querySelector('[data-comp-card] [data-comp-expand="M-L1"]');
        out.teilClosed = !!exp() && exp().getAttribute('aria-expanded') === 'false' && exp().textContent === 'L15' && !document.querySelector('[data-comp-card] [data-comp-head="M-L1.1"]') && document.querySelectorAll('[data-comp-card] [data-comp-expand]').length === 5;
        exp().focus(); exp().click(); await wait();
        out.teilOpen = ncols() === 17 && exp().getAttribute('aria-expanded') === 'true' && document.activeElement === exp() && [...document.querySelectorAll('[data-comp-card] thead th.comp-teil')].map((th) => th.textContent).join() === 'L1.1,L1.2,L1.3,L1.4,L1.5';
        const tb = document.querySelector('tr[data-comp-task="a1"] input[data-comp="M-L1.2"]');
        tb.checked = true; tb.dispatchEvent(new Event('change')); await wait();
        exp().click(); await wait();
        out.teilUsedStays = ncols() === 13 && !!document.querySelector('[data-comp-card] [data-comp-head="M-L1.2"]') && a.test.tasks[0].competencies.includes('M-L1.2');
        C.toggleTask(a.test.tasks[0], 'M-L1.2', false); NM.app.rerender(); await wait();
        out.teilBack = ncols() === 12;
        // Ausgeblendete Kompetenz: nur sichtbar, solange sie vergeben ist; nicht neu wählbar
        const cat = C.forCourse(db, c);
        C.setHidden(cat, 'M-K5', true); C.setHidden(cat, 'M-K6', true); NM.app.rerender(); await wait();
        const heads = [...document.querySelectorAll('[data-comp-card] thead th.comp-col')].map((th) => th.textContent);
        out.hidden = !heads.includes('K5') && heads.includes('K6') && document.querySelector('tr[data-comp-task="a3"] input[data-comp="M-K6"]').disabled && !document.querySelector('tr[data-comp-task="a1"] input[data-comp="M-K6"]').disabled;
        C.setHidden(cat, 'M-K5', false); C.setHidden(cat, 'M-K6', false);
        // ohne Katalog keine Karte, keine Kürzel
        const keep = c.catalogId; delete c.catalogId; NM.app.rerender(); await wait();
        out.noCatalog = !document.querySelector('[data-comp-card]') && !document.querySelector('.task-comp');
        c.catalogId = keep;
        // Kursdaten: Auswahl und Vorbelegung über das Fach
        NM.app.select({ courseId: c.id, tab: 'course' }); await wait();
        const sel = document.querySelector('[data-course-catalog]');
        out.select = !!sel && sel.value === 'mathe-sek1';
        sel.value = ''; sel.dispatchEvent(new Event('change')); await wait();
        out.none = !c.catalogId;
        const fach = [...document.querySelectorAll('.card .field')].find((f) => f.textContent.startsWith('Fach')).querySelector('input');
        fach.value = 'Mathematik'; fach.dispatchEvent(new Event('change')); await wait();
        out.guess = c.catalogId === 'mathe-sek1';
        // Einstellungen: Liste, Vorlage, Dialog
        NM.app.select({ tab: 'settings' }); await wait();
        out.list = document.querySelectorAll('[data-comp-catalog]').length === 1;
        const tpl = document.querySelector('[data-comp-template]');
        tpl.value = 'mathe-sek1'; tpl.dispatchEvent(new Event('change')); await wait();
        out.template = C.catalogs(db).map((x) => x.id).join() === 'mathe-sek1,mathe-sek1-2' && document.querySelectorAll('[data-comp-catalog]').length === 2;
        document.querySelector('[data-comp-catalog="mathe-sek1"] .icon-btn').click(); await wait();
        const dlg = document.querySelector('dialog .comp-edit');
        out.dialog = !!dlg && dlg.querySelectorAll('[data-comp-entry]').length === 34 && dlg.querySelectorAll('[data-comp-entry].teil').length === 22;
        out.fixedId = !!dlg.querySelector('[data-comp-entry="M-K6"] .comp-id.fixed') && !!dlg.querySelector('[data-comp-entry="M-K7"] input.comp-id');
        const v0 = cat.version;
        dlg.querySelector('[data-comp-add="K"]').click(); await wait();
        out.add = !!document.querySelector('dialog [data-comp-entry="M-K8"]') && cat.version === v0 + 1;
        const idIn = document.querySelector('dialog [data-comp-entry="M-K8"] input.comp-id');
        idIn.value = 'M-K1'; idIn.dispatchEvent(new Event('change')); await wait();
        out.dupRefused = !!C.find(cat, 'M-K8') && idIn.value === 'M-K8';
        const st = document.querySelector('dialog [data-comp-stufe="teilweise"]');
        st.value = '90'; st.dispatchEvent(new Event('change')); await wait();
        out.stufeRefused = cat.stufen.teilweise === 50;
        document.querySelector('dialog [data-comp-entry="M-K8"] .icon-btn').click(); await wait();
        out.removed = !C.find(cat, 'M-K8');
        document.querySelector('dialog .modal-actions .btn-primary').click(); await wait();
        out.closed = !document.querySelector('dialog');
        // Löschen eines benutzten Katalogs wird verweigert
        document.querySelector('[data-comp-catalog="mathe-sek1"] [aria-label^="Löschen"]').click(); await wait();
        out.keepUsed = !!C.byId(db, 'mathe-sek1') && !document.querySelector('dialog');
        // Prüfung meldet nichts Neues
        out.check = !NM.model.check(db).some((p) => p.level === 'fehler');
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Kompetenzen: {k}", v is True, str(v))
    if not res:
        report("Kompetenzen: Ablauf", False, "; ".join(br.errors))
    report("Kompetenzen: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_competency_teile_check(br, base):
    print("Kompetenzen: Teile der Leitideen im Raster aufklappen (2.38):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    js = """(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses.find((x) => x.klasse === '8b');
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const g = '[data-comp-grid] ';
        const cols = () => [...document.querySelectorAll(g + 'thead th[data-comp-col]')].map((th) => th.dataset.compCol).join();
        const btn = (id) => document.querySelector(g + `[data-comp-expand="${id}"]`);
        if (FIRST_ONLY) return { closed: cols(), btn: !!btn('M-L1') && btn('M-L1').getAttribute('aria-expanded') };
        out.closed = cols();
        out.btns = [...document.querySelectorAll(g + '[data-comp-expand]')].map((b) => b.dataset.compExpand + ':' + b.getAttribute('aria-expanded') + ':' + b.querySelector('.comp-expand-n').textContent).join();
        btn('M-L1').focus(); btn('M-L1').click(); await wait();
        out.open = [cols(), btn('M-L1').getAttribute('aria-expanded'), document.activeElement === btn('M-L1'), document.querySelector(g + 'th[data-comp-col="M-L1.1"]').classList.contains('comp-teil'), document.querySelector(g + 'th[data-comp-col="M-L1.1"]').classList.contains('comp-teil-last'), document.querySelector(g + 'th[data-comp-col="M-L1"]').classList.contains('comp-open')];
        // Zelle wie evaluate, Kurszeile je Teil
        const cat = NM.competencies.forCourse(db, c), s0 = c.students[0];
        const ev = NM.competencies.evaluate(cat, c, ['HJ1'], c.students.map((s) => s.id));
        const td = document.querySelector(g + `tr[data-student="${s0.id}"] td[data-comp-cell="M-L1.1"]`);
        const e0 = ev.cell(s0.id, 'M-L1.1');
        out.cell = [td.dataset.stufe === e0.stufe, td.querySelector('.comp-pct').textContent === String(e0.pct), e0.max === 6, !td.classList.contains('comp-few-data'), td.title.includes('Teil von M-L1')];
        out.dist = !!document.querySelector(g + '[data-comp-dist="M-L1.1"] .comp-dist-bar');
        // L3.1 hat nur eine Aufgabe: wenig Daten
        btn('M-L3').click(); await wait();
        const td3 = document.querySelector(g + `tr[data-student="${s0.id}"] td[data-comp-cell="M-L3.1"]`);
        out.few = [cols(), td3.classList.contains('comp-few-data'), td3.title.includes('unter 2 Aufgaben'), document.querySelector('.comp-legend').textContent.includes('bei Teilen auch unter 2 Aufgaben')];
        // Sortieren nach einem Teil, Wahl bleibt beim Zuklappen
        document.querySelector(g + 'th[data-comp-col="M-L1.1"] .sort-btn').click(); await wait();
        const pcts = [...document.querySelectorAll(g + 'td[data-comp-cell="M-L1.1"] .comp-pct')].map((x) => Number(x.textContent));
        out.sort = [pcts.length > 2, pcts.every((v, i) => !i || pcts[i - 1] <= v)];
        btn('M-L1').click(); await wait();
        out.shut = [cols(), btn('M-L1').getAttribute('aria-expanded'), NM.app.state.ui.sort.comp.key === 'k:M-L1.1'];
        delete NM.app.state.ui.sort.comp;
        // Schuljahr: Zustand bleibt (gilt je Katalog und Leitidee)
        NM.app.setHalf(c, 'Jahr'); await wait();
        out.year = !!btn('M-L3') && cols().includes('M-L3.1');
        NM.app.setHalf(c, 'HJ1'); await wait();
        return out; })()"""
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    try:
        res = br.eval(js.replace("FIRST_ONLY", "false"))
        base_cols = "M-K1,M-K2,M-K3,M-K4,M-K5,M-K6,M-L1,M-L3"
        checks = {
            "zu Beginn zu, Knopf mit Anzahl": res["closed"] == base_cols and res["btns"] == "M-L1:false:1,M-L3:false:1",
            "aufgeklappt rechts neben der Leitidee, Fokus bleibt": res["open"] == ["M-K1,M-K2,M-K3,M-K4,M-K5,M-K6,M-L1,M-L1.1,M-L3", "true", True, True, True, True],
            "Zelle wie evaluate, Kurszeile je Teil": all(res["cell"]) and res["dist"],
            "wenig Daten bei einer Aufgabe, Legende": res["few"] == ["M-K1,M-K2,M-K3,M-K4,M-K5,M-K6,M-L1,M-L1.1,M-L3,M-L3.1", True, True, True],
            "nach Teil sortieren, Wahl bleibt beim Zuklappen": res["sort"] == [True, True] and res["shut"] == ["M-K1,M-K2,M-K3,M-K4,M-K5,M-K6,M-L1,M-L3,M-L3.1", "false", True],
            "Schuljahr behält den Zustand": res["year"],
        }
        # Neuladen: alles wieder zu
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        again = br.eval(js.replace("FIRST_ONLY", "true"))
        checks["nach dem Neuladen wieder zu"] = again == {"closed": base_cols, "btn": "false"}
        for k, v in checks.items():
            report(f"Teile im Raster: {k}", v is True, str(res))
    except Exception as e:
        report("Teile im Raster: Ablauf", False, str(e)[:300] + "; ".join(br.errors))
    report("Teile im Raster: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_competency_heat_teile_check(br, base):
    print("Kompetenzen: Teile in der Heatmap aufklappen (2.39):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.state.ui.compHistView = 'heat';
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const s0 = c.students[0];
        document.querySelector(`[data-comp-person="${s0.id}"]`).click(); await wait();
        const dlg = () => document.querySelector('dialog.comp-hist-dialog');
        const heat = () => dlg().querySelector('[data-comp-heat]');
        const ex = (id) => heat().querySelector(`[data-hist-expand="${id}"]`);
        const ids = () => [...heat().querySelectorAll('tbody tr')].map((tr) => tr.dataset.histKomp).join();
        const hist = C.history(cat, c, ['HJ1'], s0.id);
        out.start = [ex('M-L1').getAttribute('aria-expanded'), ex('M-L1').querySelector('.comp-expand-n').textContent, ex('M-L1').getAttribute('aria-label').includes('aufklappen'), !heat().querySelector('.comp-hist-teil-row'), !ex('M-K1')];
        const slotsBefore = heat().querySelectorAll('thead th[data-heat-slot]').length;
        ex('M-L1').focus(); ex('M-L1').click(); await wait(50);
        const tr = heat().querySelector('tr[data-hist-komp="M-L1.1"]');
        const r = hist.find((x) => x.entry.id === 'M-L1').teile[0];
        const tds = [...tr.querySelectorAll('td[data-heat-cell]')];
        const slots = [...heat().querySelectorAll('thead th[data-heat-slot]')].map((th) => th.dataset.heatSlot);
        const keyOf = (p) => p.testId;
        out.open = [!!dlg(), ex('M-L1').getAttribute('aria-expanded'), document.activeElement === ex('M-L1'), tr.previousElementSibling.dataset.histKomp === 'M-L1', tr.classList.contains('comp-hist-teil-last'), tr.querySelector('th').title.includes('M-L1.1'), tr.querySelector('.comp-hist-id').textContent === 'L1.1', heat().querySelectorAll('thead th[data-heat-slot]').length === slotsBefore, tds.length === slots.length];
        const filled = tds.filter((td) => td.dataset.heatCell);
        out.cells = [filled.length === r.points.length, r.points.every((p) => { const td = tds[slots.findIndex((k) => k.endsWith(p.testId))]; return td && td.dataset.heatCell === p.stufe && td.querySelector('.comp-pct').textContent === String(p.pct); }), tr.querySelector('[data-hist-total]').dataset.histTotal === r.total.stufe, ids().includes('M-L1,M-L1.1')];
        // geteilt mit dem Raster (Schlüssel Katalog|Kennung), bleibt beim Blättern
        out.shared = NM.views.competencies.teilState(cat, () => {}).isOpen({ id: 'M-L1' });
        dlg().querySelector('[data-hist-next]').click(); await wait(50);
        out.keep = [!!heat().querySelector('tr[data-hist-komp="M-L1.1"]') || !C.history(cat, c, ['HJ1'], c.students[1].id).find((x) => x.entry.id === 'M-L1'), dlg().querySelector('.comp-hist-pos').textContent === '2 / ' + c.students.length];
        dlg().querySelector('[data-hist-prev]').click(); await wait(50);
        ex('M-L1').click(); await wait(50);
        out.shut = [ids().includes('M-L1.1'), document.activeElement === ex('M-L1'), ex('M-L1').getAttribute('aria-expanded')];
        ex('M-L3').click(); await wait(50);
        // schließen: Raster zeigt den Zustand
        dlg().querySelector('.modal-actions .btn').click(); await wait();
        out.grid = [document.querySelector('[data-comp-grid] [data-comp-expand="M-L3"]').getAttribute('aria-expanded'), document.querySelector('[data-comp-grid] [data-comp-expand="M-L1"]').getAttribute('aria-expanded'), !!document.querySelector('[data-comp-grid] th[data-comp-col="M-L3.1"]')];
        // umgekehrt: im Raster L1 aufklappen, im Verlauf offen
        document.querySelector('[data-comp-grid] [data-comp-expand="M-L1"]').click(); await wait();
        document.querySelector(`[data-comp-person="${s0.id}"]`).click(); await wait();
        out.reverse = [ex('M-L1').getAttribute('aria-expanded'), !!heat().querySelector('tr[data-hist-komp="M-L1.1"]')];
        dlg().querySelector('.modal-actions .btn').click(); await wait();
        // Personenregister (Jahr)
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${s0.personId}"]`).click(); await wait();
        const sec = () => document.querySelector('[data-people-comp]');
        const pex = (id) => sec().querySelector(`[data-hist-expand="${id}"]`);
        const ph = C.personHistory(db, NM.people.entries(db, s0.personId))[0];
        out.pstart = [pex('M-L1').getAttribute('aria-expanded'), !!sec().querySelector('tr[data-hist-komp="M-L1.1"]')];
        pex('M-L3').focus(); pex('M-L3').click(); await wait(50);
        out.pshut = [pex('M-L3').getAttribute('aria-expanded'), document.activeElement === pex('M-L3'), !sec().querySelector('tr[data-hist-komp="M-L3.1"]')];
        pex('M-L3').click(); await wait(50);
        const ptr = sec().querySelector('tr[data-hist-komp="M-L3.1"]');
        const pr = ph.rows.find((x) => x.entry.id === 'M-L3').teile[0];
        out.people = [pex('M-L3').getAttribute('aria-expanded'), !!ptr, ptr && ptr.querySelector('[data-hist-year]').dataset.histYear === pr.perYear[Object.keys(pr.perYear)[0]].stufe, sec().querySelector('[data-hist-views] [data-seg="heat"]').getAttribute('aria-pressed') === 'true'];
        out.nonull = !/null|undefined|NaN/.test(sec().textContent);
        NM.app.state.ui.compHistView = 'line'; NM.app.saveUi();
        return out; })()""")
    ok = bool(res) and res["start"] == ["false", "1", True, True, True] and all(v is True or v == "true" for v in res["open"][:2]) and all(res["open"][2:]) \
        and all(res["cells"]) and res["shared"] and all(res["keep"]) and res["shut"] == [False, True, "false"] \
        and res["grid"] == ["true", "false", True] and res["reverse"] == ["true", True] and res["pstart"] == ["true", True] \
        and res["pshut"] == ["false", True, True] and res["people"][0] == "true" and all(res["people"][1:]) and res["nonull"]
    report("Teile in der Heatmap: Dialog und Register, Zustand mit dem Raster", ok, str(res))
    report("Teile in der Heatmap: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_card_fold_check(br, base):
    print("Karten „Aufgaben“ und „Kompetenzen“ einklappen (2.31):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded);
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const btn = (k) => document.querySelector(`[data-card-fold="${k}"]`);
        out.open = btn('tasks').getAttribute('aria-expanded') === 'true' && !!document.querySelector('[data-tasks-card] .task') && !!document.querySelector('[data-comp-card] table');
        btn('tasks').focus(); btn('tasks').click(); await wait();
        out.tasksFolded = btn('tasks').getAttribute('aria-expanded') === 'false' && !document.querySelector('[data-tasks-card] .task')
          && /Höchstpunktzahl/.test(document.querySelector('[data-tasks-card] .card-head').textContent) && !!document.querySelector('[data-tasks-card] [data-ka-import]')
          && document.activeElement === btn('tasks') && !!document.querySelector('[data-comp-card] table');
        btn('comp').click(); await wait();
        out.compFolded = !document.querySelector('[data-comp-card] table') && /Katalog/.test(document.querySelector('[data-comp-card]').textContent)
          && JSON.stringify(NM.app.state.ui.foldedCards[a.id].sort()) === '["comp","tasks"]';
        // anderer Test: aufgeklappt (Zustand je Test)
        const other = c.assessments.find((x) => x.kind === 'test' && x.id !== a.id && x.half === a.half);
        if (other) { NM.app.state.ui.testId[c.id] = other.id; NM.app.rerender(); await wait(); }
        out.perTest = !other || (btn('tasks').getAttribute('aria-expanded') === 'true' && !!document.querySelector('[data-tasks-card] .task'));
        if (other) { NM.app.state.ui.testId[c.id] = a.id; NM.app.rerender(); await wait(); }
        btn('tasks').click(); await wait(); btn('comp').click(); await wait();
        out.reopened = !!document.querySelector('[data-tasks-card] .task') && !!document.querySelector('[data-comp-card] table') && !NM.app.state.ui.foldedCards[a.id];
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Einklappen: {k}", v is True, str(v))
    if not res:
        report("Einklappen: Ablauf", False, "; ".join(br.errors))
    report("Einklappen: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_task_sums_check(br, base):
    print("Summen je Aufgabe und Trennstriche (2.32):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !NM.grades.hasParts(x.test));
        const t = a.test;
        const names = ['1a', '1b', '2', '3a', '3b'];
        t.tasks.forEach((x, i) => { x.name = names[i] || 'Bonus'; });
        const sid = NM.model.activeStudents(c).find((s) => !(t.results[s.id] || {}).status).id;
        const sc = (t.results[sid] = t.results[sid] || { scores: {} }).scores;
        sc[t.tasks[0].id] = 1.5; sc[t.tasks[1].id] = 2; sc[t.tasks[3].id] = 1; delete sc[t.tasks[4].id];
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const sumHeads = () => [...document.querySelectorAll('th.nr-sum')].map((th) => th.dataset.nrSum);
        out.cols = sumHeads().join() === '1,3';
        const row = [...document.querySelectorAll('tbody tr')].find((tr) => tr.querySelector(`[data-focus-key^="ts-${sid}-"]`));
        const cells = row ? [...row.querySelectorAll('td.nr-sum')].map((td) => td.textContent) : [];
        out.values = cells.join('|') === '3,5|1';
        // Strich hinter jeder Aufgabe: 1 → Σ, 2 → Aufgabenspalte, 3 → Σ; Bonus als eigene Aufgabe
        const heads = [...document.querySelectorAll('thead th.nr-end')].map((th) => th.textContent);
        out.lines = heads.length === Math.max(t.tasks.length, 5) - 2 && heads[1].startsWith('2');
        out.max = document.querySelector('th[data-nr-sum="1"]').textContent.includes(NM.util.fmtScore(NM.grades.testMaxScore({ tasks: t.tasks.slice(0, 2) })));
        // Ausdruck
        const origPrint = window.print; window.print = () => {};
        try {
          NM.print.test(c, a, 'list');
          const pr = document.getElementById('print-root');
          out.printList = [...pr.querySelectorAll('th.p-nr-sum')].map((th) => th.firstChild.textContent).join() === 'Σ 1,Σ 3' && pr.querySelectorAll('thead th.p-nr-end').length === heads.length;
          NM.print.test(c, a, 'students');
          out.printSlip = document.getElementById('print-root').textContent.includes('Σ 1');
          document.body.classList.remove('printing');
        } finally { window.print = origPrint; }
        // Schalter aus: keine Spalten, keine Striche, gespeichert am Test
        const box = document.querySelector('[data-task-sums]');
        out.switchShown = !!box && box.checked;
        box.checked = false; box.dispatchEvent(new Event('change')); await wait();
        out.off = t.noTaskSums === true && !document.querySelector('th.nr-sum') && !document.querySelector('th.nr-end');
        document.querySelector('[data-task-sums]').click(); await wait();
        out.on = !('noTaskSums' in t) && sumHeads().length === 2;
        // ohne Teilaufgaben kein Schalter
        t.tasks.forEach((x, i) => { x.name = 'A' + (i + 1); }); NM.app.rerender(); await wait();
        out.noSwitch = !document.querySelector('[data-task-sums]') && !document.querySelector('th.nr-sum');
        // migrate räumt ungültige Werte weg
        t.noTaskSums = 'ja'; NM.model.migrate(db);
        out.migrate = !('noTaskSums' in t);
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Summen je Aufgabe: {k}", v is True, str(v))
    if not res:
        report("Summen je Aufgabe: Ablauf", False, "; ".join(br.errors))
    report("Summen je Aufgabe: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_fold_zebra_check(br, base):
    print("Teilaufgaben einklappen und Zeilen tönen (2.36):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, ui = NM.app.state.ui;
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !NM.grades.hasParts(x.test));
        const t = a.test;
        const names = ['1a', '1b', '2', '3a', '3b'];
        t.tasks.forEach((x, i) => { x.name = names[i] || 'Bonus'; });
        const sid = NM.model.activeStudents(c).find((s) => !(t.results[s.id] || {}).status).id;
        t.noTaskSums = true;
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const btn = () => document.querySelector('[data-fold-runs]');
        const input = (task) => document.querySelector(`[data-focus-key="ts-${sid}-${task.id}"]`);
        out.shown = !!btn() && btn().getAttribute('aria-pressed') === 'false' && !document.querySelector('th.nr-sum');
        btn().click(); await wait();
        // eingeklappt: 1a, 1b, 3a, 3b weg, 2 bleibt Eingabe, Σ 1 und Σ 3 trotz „Summen aus“
        out.folded = ui.foldedRuns[a.id] === true && !input(t.tasks[0]) && !input(t.tasks[1]) && !input(t.tasks[3]) && !!input(t.tasks[2]);
        out.sums = [...document.querySelectorAll('th.nr-sum')].map((th) => th.dataset.nrSum).join() === '1,3';
        const span = (tr) => [...tr.children].reduce((n, td) => n + td.colSpan, 0);
        const foot = document.querySelector('.grid-table tr.foot');
        out.avgRow = span(foot) === span(foot.closest('table').querySelector('thead tr'));
        out.notSaved = t.noTaskSums === true && !('foldedRuns' in t);
        out.label = btn().textContent.includes('zeigen') && btn().getAttribute('aria-pressed') === 'true';
        // Ausdruck bleibt mit Teilaufgaben
        const origPrint = window.print; window.print = () => {};
        try {
          NM.print.test(c, a, 'list');
          out.print = document.getElementById('print-root').textContent.includes('1a');
          document.body.classList.remove('printing');
        } finally { window.print = origPrint; }
        btn().click(); await wait();
        out.unfold = !ui.foldedRuns && !!input(t.tasks[0]) && !document.querySelector('th.nr-sum');
        // ohne Teilaufgaben kein Knopf
        t.tasks.forEach((x, i) => { x.name = 'A' + (i + 1); }); NM.app.rerender(); await wait();
        out.noButton = !btn();
        // Zeilen tönen: Standard an, gerade Zeilen getönt, Haken in den Einstellungen schaltet aus
        const tr = document.querySelectorAll('.grid-table tbody tr');
        const bg = (el) => getComputedStyle(el).backgroundColor;
        out.zebraOn = document.body.classList.contains('zebra-rows') && bg(tr[1]) !== bg(tr[0]) && bg(tr[1].querySelector('td.sticky-col')) === bg(tr[1]);
        NM.app.select({ tab: 'settings' }); await wait();
        const box = document.querySelector('[data-zebra]');
        out.box = !!box && box.checked;
        box.checked = false; box.dispatchEvent(new Event('change')); await wait();
        out.zebraOff = ui.zebraOff === true && !document.body.classList.contains('zebra-rows') && !('zebraOff' in db.settings);
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        out.zebraBack = !('zebraOff' in ui) && document.body.classList.contains('zebra-rows');
        delete t.noTaskSums;
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Einklappen/Tönen: {k}", v is True, str(v))
    if not res:
        report("Einklappen/Tönen: Ablauf", False, "; ".join(br.errors))
    report("Einklappen/Tönen: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_max_score_check(br, base):
    print("Höchstpunktzahl von Hand, auch je Teil (2.37):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, G = NM.grades;
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !G.hasParts(x.test));
        const t = a.test;
        const sum = G.taskMaxSum(t.tasks);
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const field = () => document.querySelector('[data-max-score="test"]');
        out.empty = !!field() && field().value === '' && field().placeholder === NM.util.fmtScore(sum) && !document.querySelector('[data-max-reset]');
        const sid = NM.model.activeStudents(c).find((s) => G.testResult(t, s.id, 'sek1').score !== null).id;
        const before = G.testResult(t, sid, c.level || 'sek1');
        const set = async (v) => { const f = field(); f.value = v; f.dispatchEvent(new Event('change')); await wait(); };
        await set(String(sum * 2).replace('.', ','));
        out.saved = t.maxScore === sum * 2 && G.testMaxScore(t) === sum * 2;
        out.hint = !!document.querySelector('[data-max-hint="test"]') && document.querySelector('[data-max-hint="test"]').textContent.includes(NM.util.fmtScore(sum)) && field().classList.contains('fixed');
        const after = G.testResult(t, sid, c.level || 'sek1');
        out.stricter = after.score === before.score && after.p <= before.p;
        // Ausdruck: Zeile „möglich“ und Kopf mit der festgelegten Zahl
        const origPrint = window.print; window.print = () => {};
        try {
          NM.print.test(c, a, 'list');
          out.print = document.getElementById('print-root').textContent.includes('Höchstpunktzahl ' + NM.util.fmtScore(sum * 2));
          document.body.classList.remove('printing');
        } finally { window.print = origPrint; }
        // ungültig: bleibt beim alten Wert
        await set('0');
        out.invalid = t.maxScore === sum * 2;
        document.querySelector('[data-max-reset="test"]').click(); await wait();
        out.reset = !('maxScore' in t) && field().value === '' && !document.querySelector('[data-max-hint]');
        await set('7'); await set('');
        out.cleared = !('maxScore' in t);
        // Teile: Feld je Teil in der Karte „Teile“, kein Feld für den ganzen Test
        t.maxScore = 50;
        t.parts = [{ id: 'pT', name: 'Theorie', weight: 1 }, { id: 'pP', name: 'Praxis', weight: 1 }];
        t.partMode = 'separate';
        t.tasks.forEach((x, i) => { x.partId = i % 2 ? 'pP' : 'pT'; });
        NM.app.rerender(); await wait();
        out.partFields = !field() && !!document.querySelector('[data-max-score="part-pT"]') && !!document.querySelector('[data-max-score="part-pP"]') && !!document.querySelector('[data-max-parts-note]');
        const pf = document.querySelector('[data-max-score="part-pT"]');
        pf.value = '40'; pf.dispatchEvent(new Event('change')); await wait();
        out.partSaved = t.parts[0].maxScore === 40 && G.testMaxScore(t) === 40 + G.taskMaxSum(G.partTasks(t, t.parts[1])) && document.querySelector('.task-group-head').textContent.includes('40 Punkte');
        // migrate räumt ungültige Werte weg, Datenformat 6
        t.maxScore = 'x'; t.parts[1].maxScore = -1; NM.model.migrate(db);
        out.migrate = !('maxScore' in t) && !('maxScore' in t.parts[1]) && t.parts[0].maxScore === 40 && db.schema === 6;
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Höchstpunktzahl: {k}", v is True, str(v))
    if not res:
        report("Höchstpunktzahl: Ablauf", False, "; ".join(br.errors))
    report("Höchstpunktzahl: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_test_beamer_check(br, base):
    print("Beamer eines Tests: ab Pkt., Aufgaben ohne Scrollen, ausblenden (2.33):")
    br.errors = []
    out = {}
    for (w, hgt) in ((1920, 1080), (1280, 720)):
        br.call("Emulation.setDeviceMetricsOverride", width=w, height=hgt, deviceScaleFactor=1, mobile=False)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        res = br.eval("""(async () => {
            const wait = (ms = 300) => new Promise((r) => setTimeout(r, ms));
            const db = NM.app.db(), out = {};
            const c = db.courses[0];
            const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !NM.grades.hasParts(x.test));
            const t = a.test;
            // 24 Aufgaben wie in einer Kursarbeit
            const base = t.tasks.filter((x) => !x.bonus);
            t.tasks = Array.from({ length: 24 }, (_, i) => ({ id: 'bt' + i, name: (1 + Math.floor(i / 5)) + 'abcde'[i % 5], max: 2 + (i % 3) }));
            for (const s of NM.model.activeStudents(c)) { const r = (t.results[s.id] = t.results[s.id] || {}); r.scores = Object.fromEntries(t.tasks.map((x, i) => [x.id, (i + s.id.length) % (x.max + 1)])); }
            delete NM.app.state.ui.beamerTasksOff;
            NM.app.state.ui.testId[c.id] = a.id;
            NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
            [...document.querySelectorAll('.btn')].find((b) => b.textContent.trim() === 'Beamer').click(); await wait();
            const bm = document.querySelector('.beamer');
            const ths = [...bm.querySelectorAll('.table th')].map((th) => th.textContent);
            const key = NM.grades.keyForTest(t, NM.grades.courseLevel(c)).slice().sort((x, y) => y.p - x.p);
            const firstVal = bm.querySelector('.table tbody tr td.num').textContent;
            out.abPkt = ths.includes('ab Pkt.') && !ths.includes('Rohpunkte') && firstVal === NM.util.fmtScore(key[0].min);
            out.bars = bm.querySelectorAll('.task-bar').length === 24;
            out.noScroll = bm.scrollHeight <= bm.clientHeight;
            out.cols = Number(bm.querySelector('.task-bars-wrap').style.getPropertyValue('--cols')) >= 2;
            bm.querySelector('[data-beamer-tasks]').click(); await wait();
            out.hidden = bm.querySelector('.task-bars-wrap').hidden && NM.app.state.ui.beamerTasksOff === true && bm.querySelector('[data-beamer-tasks]').textContent.includes('zeigen');
            document.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' })); await wait();
            out.keyA = !bm.querySelector('.task-bars-wrap').hidden && !NM.app.state.ui.beamerTasksOff;
            bm.querySelector('[data-beamer-close]').click(); await wait();
            out.closed = !document.querySelector('.beamer');
            return out; })()""")
        for k, v in (res or {}).items():
            out[f"{w}×{hgt} {k}"] = v
        if not res:
            report(f"Beamer {w}×{hgt}: Ablauf", False, "; ".join(br.errors))
    for k, v in out.items():
        report(f"Beamer: {k}", v is True, str(v))
    report("Beamer: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_modules_check(br, base):
    print("Module und Vorlagen (2.34): Einstellungen, Einstiege, Anlegen:")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const M = NM.model, db = NM.app.db(), out = {};
        const c = db.courses[0];
        const tabs = () => [...document.querySelectorAll('.tabs .tab')].map((b) => b.dataset.tab).join();
        // reine Logik
        const s = { tabs: {}, modules: {} };
        out.presetAll = M.presetOf(s) === 'alles';
        M.applyPreset(s, 'noten');
        out.presetNoten = M.presetOf(s) === 'noten' && s.tabs.draw === false && s.modules.moodle === false && !('tests' in s.tabs);
        M.setFeature(s, 'seating', true);
        out.own = M.presetOf(s) === null && !('seating' in s.tabs);
        out.migrate = (() => { const d = M.newDb(); d.settings.modules = { moodle: false, scripto: 'x', foo: false }; M.migrate(d); return JSON.stringify(d.settings.modules) === '{"moodle":false}'; })();
        // Einstellungen: Vorlage wählen
        NM.app.select({ courseId: c.id, tab: 'settings' }); await wait();
        const card = () => document.querySelector('[data-modules-card]');
        out.card = !!card() && card().querySelectorAll('[data-preset]').length === 4 && card().querySelectorAll('[data-module]').length === 11 && card().querySelector('[data-preset="alles"]').getAttribute('aria-checked') === 'true';
        card().querySelector('[data-preset="werkzeuge"]').click(); await wait();
        out.werkzeuge = tabs() === 'course,draw,random,groups,seating,settings' && !NM.app.moduleOn('moodle') && card().querySelector('[data-preset="werkzeuge"]').classList.contains('active');
        card().querySelector('[data-preset="unterricht"]').click(); await wait();
        const mb = card().querySelector('[data-module="competencies"]'); mb.checked = true; mb.dispatchEvent(new Event('change')); await wait();
        out.ownTile = !!card().querySelector('[data-preset-own]') && !card().querySelector('.preset-tile.active[data-preset]');
        // Einstiege im Test ohne Moodle und OrdoScripto
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !NM.grades.hasParts(x.test) && !x.test.moodle && !NM.scripto.dataOf(c, x));
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ tab: 'tests' }); await wait();
        out.hidden = !document.querySelector('[data-focus-key="moodle-import"]') && !document.querySelector('[data-scripto-prepare]') && !!document.querySelector('[data-ka-import]');
        M.applyPreset(db.settings, 'alles'); NM.app.commit(); await wait();
        out.shown = !!document.querySelector('[data-focus-key="moodle-import"]') && !!document.querySelector('[data-scripto-prepare]');
        // Kompetenzen aus: kein Katalogangebot, kein Hinweis
        const mss = db.courses.find((x) => !NM.competencies.forCourse(db, x));
        M.setFeature(db.settings, 'competencies', false); NM.app.commit(); await wait();
        NM.app.select({ courseId: mss.id, tab: 'tests' }); await wait();
        out.noCompHints = !document.querySelector('[data-comp-offer]') && !document.querySelector('[data-comp-nocat]');
        M.setFeature(db.settings, 'competencies', true); NM.app.commit(); await wait();
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Module: {k}", v is True, str(v))
    if not res:
        report("Module: Ablauf", False, "; ".join(br.errors))
    report("Module: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_follow_up_check(br, base):
    print("Nachübung (2.35): Dialog, Schwelle, anonymer Export, Liste und Zettel:")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.makeupOf && !x.ungraded && !NM.grades.hasParts(x.test));
        const t = a.test;
        const names = ['1a', '1b', '2', '3a', '3b'];
        t.tasks.forEach((x, i) => { x.name = names[i] || 'Bonus'; });
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        // Download abfangen
        let file = null; const dl = NM.util.download; NM.util.download = (name, text) => { file = { name, text }; };
        document.querySelector('[data-follow-up]').click(); await wait();
        const dlg = () => document.querySelector('dialog.modal');
        const rows = () => [...dlg().querySelectorAll('[data-follow-unit]')].map((tr) => tr.dataset.followUnit);
        out.rows = rows().length >= 3 && rows().includes('1') && rows().includes('2');
        const fu = NM.grades.followUp(t, NM.model.statStudents(c).map((s) => s.id));
        out.order = rows().join() === fu.order.map((k) => fu.units.find((u) => u.key === k)).map((u) => u.nr !== null ? u.nr : u.name).join();
        const pct = dlg().querySelector('[data-follow-pct]');
        pct.value = '80'; pct.dispatchEvent(new Event('change')); await wait();
        out.pct = t.followPct === 80;
        [...dlg().querySelectorAll('.modal-actions .btn')].find((b) => b.textContent === 'Statistik speichern').click(); await wait();
        const data = file && JSON.parse(file.text);
        const names2 = NM.model.activeStudents(c).flatMap((s) => [s.last || s.lastName || '', s.first || s.firstName || '']).filter((x) => x && x.length > 2);
        out.export = !!data && data.format === 'ordonota-statistik' && data.schwelleProzent === 80 && file.name.endsWith('(Statistik).json') && data.aufgaben.length === fu.units.length && !names2.some((n) => file.text.includes(n)) && !NM.model.activeStudents(c).some((s) => file.text.includes(s.id) || (s.personId && file.text.includes(s.personId)));
        out.stillOpen = !!dlg();
        [...dlg().querySelectorAll('.modal-actions .btn')].find((b) => b.textContent === 'Schließen').click(); await wait();
        NM.util.download = dl;
        // Druckarten
        document.querySelector('[data-print-menu]').click(); await wait();
        out.menu = !!document.querySelector('dialog .print-option[data-print="follow-list"]') && !!document.querySelector('dialog .print-option[data-print="follow-slips"]');
        document.querySelector('dialog .modal-actions .btn').click(); await wait();
        const origPrint = window.print; window.print = () => {};
        try {
          const all = NM.grades.followUp(t, NM.model.activeStudents(c).map((s) => s.id));
          const n = Object.keys(all.persons).length;
          NM.print.followUp(c, a, 'list');
          const pr = document.getElementById('print-root');
          out.list = pr.querySelectorAll('.p-follow tbody tr').length === n && pr.textContent.includes('80 %');
          NM.print.followUp(c, a, 'slips');
          out.slips = document.getElementById('print-root').querySelectorAll('.p-slip').length === n;
          document.body.classList.remove('printing');
        } finally { window.print = origPrint; }
        // Schwelle zurück auf Standard: Feld weg
        delete t.followPct; NM.model.migrate(db);
        out.migrate = !('followPct' in t);
        return out; })()""")
    for k, v in (res or {}).items():
        report(f"Nachübung: {k}", v is True, str(v))
    if not res:
        report("Nachübung: Ablauf", False, "; ".join(br.errors))
    report("Nachübung: keine Browserfehler", not br.errors, "; ".join(br.errors)[:300])


def run_tests_view_check(br, base):
    print("Tests-Reiter (Breite, Unterschrift bei Klassenarbeiten):")
    br.call("Emulation.setDeviceMetricsOverride", width=2560, height=1300, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const c = NM.app.db().courses[0];
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const a = c.assessments.find((x) => x.kind === 'test' && !x.ungraded);
        const out = { wide: document.getElementById('view').getBoundingClientRect().width > 1600 };
        const boxes = () => [...document.querySelectorAll('[data-focus-key^="ts-signed-"]')];
        out.ka = [a.cat, boxes().length];
        const sid = c.students[0].id;
        const box = document.querySelector(`[data-focus-key="ts-signed-${sid}"]`);
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        out.signed = [a.test.results[sid].signed === NM.util.todayISO(), document.querySelector('.card-head .chip, .card-head .pill').textContent === 'Unterschriften 1 / 11'];
        NM.print.test(c, a, 'list'); await wait();
        out.print = document.getElementById('print-root').textContent.includes('Unterschr.');
        document.body.classList.remove('printing');
        a.cat = 'other'; NM.app.rerender(); await wait();
        out.other = boxes().length;
        a.cat = 'ka'; NM.app.rerender(); await wait();
        return out; })()""")
    br.call("Emulation.clearDeviceMetricsOverride")
    ok = bool(res) and res["wide"] and res["ka"] == ["ka", 12] and res["signed"] == [True, True] and res["print"] and res["other"] == 0
    report("Tests: volle Breite, Unterschrift abhaken/zählen/drucken, nur bei Klassenarbeiten", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_task_add_click_check(br, base):
    print("Tests: Punkte eingeben, dann „+ Aufgabe“ mit einem Klick:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    pos = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0];
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const a = c.assessments.find((x) => x.kind === 'test' && !x.ungraded);
        window.__t = a.test;
        const inp = document.querySelector('.task-max');
        inp.focus(); inp.select();
        window.__task = a.test.tasks.find((x) => inp.dataset.focusKey === 'task-max-' + x.id);
        const btn = [...document.querySelectorAll('.tasks button')].find((b) => b.textContent === '+ Aufgabe');
        btn.scrollIntoView({ block: 'center' }); await wait(50);
        const r = btn.getBoundingClientRect();
        return { x: r.left + r.width / 2, y: r.top + r.height / 2, n: a.test.tasks.length }; })()""")
    br.call("Input.insertText", text="7")
    for typ in ("mousePressed", "mouseReleased"):
        br.call("Input.dispatchMouseEvent", type=typ, x=pos["x"], y=pos["y"], button="left", clickCount=1)
        time.sleep(0.05)
    time.sleep(0.4)
    res = br.eval("({ n: __t.tasks.length, max: __task.max })")
    # Nach echtem Klick (Nutzeraktivierung) würde „Seite verlassen?“ das nächste Laden blockieren
    br.eval("(NM.app.state.dirty = false, 1)")
    ok = res["n"] == pos["n"] + 1 and res["max"] == 7
    report("Ein Klick übernimmt die Punkte und legt die Aufgabe an", ok and not br.errors, f"{pos} {res} " + "; ".join(br.errors))


def run_makeup_check(br, base):
    print("Nachschreibtermin (eine Spalte mit der Original-Arbeit):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0], G = NM.grades;
        const out = {};
        const ka = c.assessments.find((x) => x.kind === 'test' && x.name === 'KA 1 – Terme');
        const demoNs = G.makeupsOf(c, ka)[0];
        const s11 = c.students[11];
        // Übersicht: keine eigene Spalte, Note mit „N“ in der KA-Spalte
        NM.app.state.ui.half[c.id] = 'HJ1'; NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        const heads = () => [...document.querySelectorAll('.overview-table thead th.assess-head')].map((th) => th.textContent);
        out.noOwnCol = !heads().some((t) => t.includes('Nachschreibtermin')) && heads().some((t) => t.includes('KA 1'));
        out.mark = document.querySelectorAll('.overview-table td.makeup-cell').length;
        out.demoP = G.assessmentPoints(ka, s11.id, 'sek1', c) === G.testResult(demoNs.test, s11.id, 'sek1').p && G.halfResult(c, 'HJ1', s11.id).ka !== null;
        out.check = NM.model.check(db).filter((x) => /Nachschreib/.test(x.text || x.msg || JSON.stringify(x))).length;
        // Tests: „+ Nachschreibtermin“ an der KA
        NM.app.state.ui.testId[c.id] = ka.id; NM.app.select({ tab: 'tests' }); await wait();
        document.querySelector('[data-new-makeup]').click(); await wait();
        const ns = c.assessments[c.assessments.length - 1];
        ns.date = '2099-01-01';
        out.created = ns.makeupOf === ka.id && NM.app.state.ui.testId[c.id] === ns.id && ns.test.tasks.length === ka.test.tasks.length;
        out.info = !!document.querySelector('.makeup-info') && !document.querySelector('[data-new-makeup]');
        const rows = () => document.querySelectorAll('.grid-table tbody tr:not(.foot)').length;
        out.rowsMissing = rows();
        document.querySelector('[data-makeup-all]').click(); await wait();
        out.rowsAll = rows();
        document.querySelector('[data-makeup-all]').click(); await wait();
        out.rowsBack = rows();
        // Punkte im neuen (späteren) Termin → zählen statt des ersten Nachschreibtermins
        ns.test.results[s11.id] = { scores: { [ns.test.tasks[0].id]: 2, [ns.test.tasks[2].id]: 6 } };
        NM.app.commit(); await wait();
        out.s11 = G.assessmentPoints(ka, s11.id, 'sek1', c) === G.testResult(ns.test, s11.id, 'sek1').p && G.countingFor(c, ka, s11.id) === ns;
        out.half = G.halfResult(c, 'HJ1', s11.id).ka !== null;
        // Gewicht der KA ändern → Nachschreibtermin folgt
        ka.weight = 3; NM.app.commit(); await wait();
        out.sync = ns.weight === 3 && demoNs.weight === 3;
        // Verknüpfung über die Auswahl lösen → eigene Spalte
        const sel = document.querySelector('[data-makeup-of]');
        sel.value = ''; sel.dispatchEvent(new Event('change')); await wait();
        out.unlinked = ns.makeupOf === undefined;
        NM.app.select({ tab: 'overview' }); await wait();
        out.ownCol = heads().filter((t) => t.includes('Nachschreibtermin')).length;
        // wieder verknüpfen, dann Original löschen → beide werden eigene Tests
        NM.app.select({ tab: 'tests' }); await wait();
        const sel2 = document.querySelector('[data-makeup-of]');
        sel2.value = ka.id; sel2.dispatchEvent(new Event('change')); await wait();
        out.relinked = ns.makeupOf === ka.id;
        c.assessments = c.assessments.filter((x) => x !== ka); NM.app.commit(); await wait();
        out.orphan = ns.makeupOf === undefined && demoNs.makeupOf === undefined;
        NM.app.state.dirty = false;
        return out; })()""")
    report("Übersicht: Nachschreibtermin in der Spalte der Arbeit (mit „N“), Rechnung, Datenbank prüfen",
           res["noOwnCol"] and res["mark"] == 1 and res["demoP"] and res["check"] == 0, str(res))
    report("Tests: „+ Nachschreibtermin“, nur Fehlende (umschaltbar), Punkte zählen in der KA, Gewicht folgt",
           res["created"] and res["info"] and res["rowsMissing"] == 1 and res["rowsAll"] == 12 and res["rowsBack"] == 1 and res["s11"] and res["half"] and res["sync"], str(res))
    report("Verknüpfung lösen/setzen, Original löschen macht eigene Tests",
           res["unlinked"] and res["ownCol"] == 1 and res["relinked"] and res["orphan"] and not br.errors, str(res) + " " + "; ".join(br.errors))


def run_people_check(br, base):
    print("Personenregister (Kopieren, Entfernen, Kurs löschen, Sicherung bei der Umstellung):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), P = NM.people, out = {};
        const btn = (text, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
        const dialog = () => document.querySelector('dialog.modal');
        const c8 = db.courses[0];
        NM.app.select({ courseId: c8.id, tab: 'course' }); await wait();
        const n0 = db.people.length;
        // Kurs kopieren: dieselben Personen
        btn('Kurs kopieren').click(); await wait();
        btn('Kopieren', dialog()).click(); await wait(300);
        const copy = db.courses[db.courses.length - 1];
        out.copy = [copy !== c8, copy.students.length === NM.model.activeStudents(c8).length,
                    copy.students.every((s, i) => s.personId === NM.model.activeStudents(c8)[i].personId), db.people.length === n0];
        // Eintrag in der Kopie entfernen: Person steht noch im Original → kein Haken
        const rm = async (course, s) => { NM.app.select({ courseId: course.id, tab: 'course' }); await wait();
            const row = [...document.querySelectorAll('#view tr')].find((tr) => [...tr.querySelectorAll('input')].some((i) => i.value === s.last) && [...tr.querySelectorAll('input')].some((i) => i.value === s.first));
            row.querySelector('button[aria-label="Entfernen"]').click(); await wait(); return dialog(); };
        const a = copy.students[0], pa = a.personId;
        let d = await rm(copy, a);
        out.noBox = !d.querySelector('[data-remove-person]');
        btn('Entfernen', d).click(); await wait();
        out.stillThere = !!P.byId(db, pa) && !P.byId(db, pa).orphanSince && P.entries(db, pa).length === 1;
        // Letzter Eintrag, Haken aus → Person bleibt mit „seit heute“
        const a8 = c8.students.find((s) => s.personId === pa);
        d = await rm(c8, a8);
        out.box = !!d.querySelector('[data-remove-person]') && !d.querySelector('[data-remove-person]').checked;
        btn('Entfernen', d).click(); await wait();
        out.orphan = !!P.byId(db, pa) && P.byId(db, pa).orphanSince === NM.util.todayISO();
        // Letzter Eintrag, Haken an → Person gelöscht
        const b = copy.students[0], pb = b.personId;
        d = await rm(copy, b); btn('Entfernen', d).click(); await wait();
        const b8 = c8.students.find((s) => s.personId === pb);
        d = await rm(c8, b8); d.querySelector('[data-remove-person]').checked = true; btn('Entfernen', d).click(); await wait();
        out.gone = !P.byId(db, pb);
        // Kurs löschen: Kopie (alle Personen auch im Original) → kein Haken
        const del = async (course, tick) => { NM.app.select({ courseId: course.id, tab: 'course' }); await wait();
            btn('Kurs löschen').click(); await wait(); const dd = dialog();
            const box = dd.querySelector('[data-remove-people]'); const label = box ? box.closest('label').textContent : '';
            if (box && tick) box.checked = true;
            const inp = dd.querySelector('input.input'); inp.value = 'LÖSCHEN'; inp.dispatchEvent(new Event('input'));
            dd.querySelector('.btn-danger').click(); await wait(300); return { box: !!box, label }; };
        out.delCopy = (await del(copy, true)).box;
        const ids8 = c8.students.map((s) => s.personId);
        const r8 = await del(c8, true);
        out.del8 = [r8.box, r8.label.includes(ids8.length + ' Personen'), ids8.every((id) => !P.byId(db, id))];
        out.otherKept = db.courses[0].students.every((s) => !!P.byId(db, s.personId));
        out.fehler = NM.model.check(db).filter((x) => x.level === 'fehler').map((x) => x.text);
        // Sicherung bei der Umstellung: nach Schema 4 → 5 sichert die nächste Speicherung auf jeden Fall
        const real = NM.app.state.store; const fake = { lastBackup: Date.now() };
        NM.app.state.store = fake;
        NM.app.migrateOpened({ schema: 4, years: [], courses: [] }); out.reset = fake.lastBackup === 0;
        fake.lastBackup = 123; NM.app.migrateOpened({ schema: NM.model.SCHEMA, years: [], courses: [], people: [] }); out.keep = fake.lastBackup === 123;
        NM.app.state.store = real;
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Kurs kopieren: Kopie zeigt auf dieselben Personen, kein neuer Registereintrag", r.get("copy") == [True, True, True, True], str(res))
    report("Entfernen: Person in anderem Kurs → kein Haken, Person bleibt", r.get("noBox") and r.get("stillThere"), str(res))
    report("Entfernen des letzten Eintrags: Haken aus → Person bleibt „seit heute in keinem Kurs“", r.get("box") and r.get("orphan"), str(res))
    report("Entfernen des letzten Eintrags: Haken an → Person aus dem Register gelöscht", r.get("gone"), str(res))
    report("Kurs löschen: Haken nur für Personen ohne weiteren Kurs, mit Anzahl; gelöscht, Rest bleibt", r.get("delCopy") is False and r.get("del8") == [True, True, True] and r.get("otherKept") and r.get("fehler") == [], str(res))
    report("Umstellung auf Schema 5: nächste Speicherung legt sicher eine Sicherung an", r.get("reset") and r.get("keep"), str(res))
    report("Personenregister ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def run_people_page_check(br, base):
    print("Seite „Personen“ (Liste, Suche, Filter, Einfügen mit Abgleich, Namen ändern, Zusammenführen, Trennen, Löschen, schmal):")
    br.call("Emulation.setDeviceMetricsOverride", width=1400, height=900, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), P = NM.people, M = NM.model, out = {};
        const btn = (text, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
        const dialog = () => document.querySelector('dialog.modal');
        const c8 = db.courses[0];
        // Namen, die es nur einmal gibt, und einer, der in beiden Demo-Kursen steht
        const uniq = c8.students.filter((s) => P.matches(db, s.last, s.first).length === 1);
        const dup = c8.students.find((s) => P.matches(db, s.last, s.first).length === 2);
        // Seitenleiste → Seite ohne Kursreiter
        NM.app.select({ courseId: c8.id, tab: 'overview' }); await wait();
        document.querySelector('[data-people-link]').click(); await wait();
        const items = () => [...document.querySelectorAll('.people-item')];
        out.page = [NM.app.state.ui.tab === 'people', !document.querySelector('.tabs'), items().length === db.people.length,
                    !!document.querySelector('[data-people-link]').getAttribute('aria-current')];
        // Suche
        const s0 = uniq[0];
        const q = document.querySelector('[data-people-search]'); q.focus(); q.value = s0.first; q.dispatchEvent(new Event('input')); await wait();
        out.search = [items().length >= 1, items().every((b) => b.textContent.includes(s0.first)), document.activeElement === document.querySelector('[data-people-search]')];
        q.value = ''; document.querySelector('[data-people-search]').value = ''; document.querySelector('[data-people-search]').dispatchEvent(new Event('input')); await wait();
        // Person wählen: Detail mit Kurs, Zum Kurs
        items()[0].click(); await wait();
        const pid0 = NM.app.state.ui.personId, p0 = P.byId(db, pid0);
        out.detail = [!!document.querySelector('.people-card h2'), document.querySelector('.people-card h2').textContent === M.studentName(p0),
                      !!document.querySelector('[data-goto-course]'), !document.querySelector('[data-person-split]'), !document.querySelector('[data-person-remove]')];
        // Pfeiltasten in der Liste
        items()[0].focus(); items()[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
        out.arrow = document.activeElement === items()[1];
        // Neues Schuljahr mit Kurs, Namen einfügen: ein bekannter Name, ein neuer
        const y2 = { id: 'y-neu', name: '2027/28' }; db.years.push(y2);
        const cN = M.newCourse(y2.id, { jahrgang: 9 }); cN.klasse = '9x'; cN.fach = 'M'; db.courses.push(cN); NM.app.commit({ render: false });
        NM.app.select({ yearId: y2.id, courseId: cN.id, tab: 'course' }); await wait();
        const ta = document.querySelector('textarea[aria-label^="Namen einfügen"]');
        const s1 = uniq[1];
        ta.value = s0.last + ', ' + s0.first + '\\n' + dup.last + ', ' + dup.first + '\\nNeuling, Nora'; btn('Namen übernehmen').click(); await wait();
        let d = dialog();
        const pick = d && d.querySelector('[data-match-pick]');
        out.matchDlg = [!!d, d && d.querySelector('h2').textContent === 'Diese Namen gibt es schon', d && d.querySelectorAll('[data-match-same]').length === 1,
                        !!(d && d.querySelector('[data-match-same]') && d.querySelector('[data-match-same]').checked), !!pick && pick.value === '' && pick.options.length === 3];
        btn('Übernehmen', d).click(); await wait(300);
        const e0 = cN.students.find((s) => s.last === s0.last);
        const eD = cN.students.find((s) => s.last === dup.last && s.first === dup.first);
        out.linked = [cN.students.length === 3, e0 && e0.personId === s0.personId, P.entries(db, s0.personId).length === 2,
                      cN.students.find((s) => s.last === 'Neuling').personId !== s0.personId, !!eD && P.entries(db, eD.personId).length === 1];
        // „Alle als neue Personen“: zweiter Name, neue Person
        ta.value; document.querySelector('textarea[aria-label^="Namen einfügen"]').value = s1.last + ', ' + s1.first;
        btn('Namen übernehmen').click(); await wait(); d = dialog();
        btn('Alle als neue Personen', d).click(); await wait(300);
        const e1 = cN.students.find((s) => s.last === s1.last);
        out.asNew = !!e1 && e1.personId !== s1.personId && P.entries(db, e1.personId).length === 1;
        // Namen ändern bei Person in zwei Kursen: Rückfrage
        const change = async (s, k, v) => { const i = document.querySelector(`[data-focus-key="st-${s.id}-${k}"]`); i.value = v; i.dispatchEvent(new Event('change')); await wait(); return dialog(); };
        const oldFirst = P.byId(db, s0.personId).first;
        d = await change(e0, 'first', oldFirst + 'x');
        out.askName = !!d && d.querySelector('h2').textContent.startsWith('Auch im Personenregister');
        btn('Nur in diesem Kurs', d).click(); await wait(300);
        out.onlyCourse = P.byId(db, s0.personId).first === oldFirst && e0.first === oldFirst + 'x';
        d = await change(e0, 'first', oldFirst + 'y'); btn('Im Register ändern', d).click(); await wait(300);
        out.inRegister = P.byId(db, s0.personId).first === oldFirst + 'y' && s0.first === oldFirst;
        // Nur in einem Kurs: Register zieht still mit
        const eN = cN.students.find((s) => s.last === 'Neuling');
        d = await change(eN, 'first', 'Nele');
        out.silent = !d && P.byId(db, eN.personId).first === 'Nele';
        // „+ Einzeln hinzufügen“, dann Namen eintragen → Abgleich mit genau einer Person
        const s2 = uniq[2];
        btn('+ Einzeln hinzufügen').click(); await wait();
        const blank = cN.students.find((s) => !s.last && !s.first);
        await change(blank, 'last', s2.last);
        d = await change(blank, 'first', s2.first);
        out.single = !!d && d.querySelector('h2').textContent === 'Diesen Namen gibt es schon';
        const nBefore = db.people.length;
        btn('Dieselbe Person', d).click(); await wait(300);
        out.singleLinked = blank.personId === s2.personId && db.people.length === nBefore - 1;
        // Zusammenführen-Vorschläge: e1 (als neu übernommen) = s1
        NM.app.select({ tab: 'people' }); await wait();
        const sug = document.querySelector('[data-merge-suggest]');
        out.sugCount = !sug.disabled && Number(sug.querySelector('.pill').textContent) >= 1;
        sug.click(); await wait(); d = dialog();
        const boxes = [...d.querySelectorAll('[data-pair]')];
        out.notPre = boxes.length >= 1 && boxes.every((b) => !b.checked);
        const li = [...d.querySelectorAll('.merge-list li')].findIndex((x) => x.textContent.includes(s1.last) && x.textContent.includes(s1.first));
        boxes[li].checked = true; btn('Zusammenführen', d).click(); await wait(300);
        out.merged = e1.personId === s1.personId || P.entries(db, s1.personId).length === 2 || P.entries(db, e1.personId).length === 2;
        // Trennen: Person s0 hat zwei Kurseinträge
        NM.app.state.ui.personId = s0.personId; NM.app.rerender(); await wait();
        document.querySelector('[data-person-split]').click(); await wait(); d = dialog();
        const sb = [...d.querySelectorAll('[data-split-entry]')];
        sb.forEach((b) => (b.checked = true)); btn('Trennen', d).click(); await wait();
        out.splitGuard = !!dialog() && P.entries(db, s0.personId).length === 2;
        sb[1].checked = false; btn('Trennen', dialog()).click(); await wait(300);
        out.split = P.entries(db, s0.personId).length === 1 && e0.personId !== s0.personId;
        // Registername ändern (nur ein Kurs): Kursname zieht mit
        NM.app.state.ui.personId = e0.personId; NM.app.rerender(); await wait();
        const ln = document.querySelector('[data-person-name="last"]'); ln.value = 'Umbenannt'; ln.dispatchEvent(new Event('change')); await wait();
        out.regName = P.byId(db, e0.personId).last === 'Umbenannt' && e0.last === 'Umbenannt';
        // Manuell zusammenführen: e0 wieder mit s0; Kandidaten im selben Kurs gesperrt
        document.querySelector('[data-person-merge]').click(); await wait(); d = dialog();
        const ms = d.querySelector('input[type="search"]'); ms.value = s0.last; ms.dispatchEvent(new Event('input'));
        const radio = d.querySelector(`input[value="${s0.personId}"]`);
        const blockedOk = [...d.querySelectorAll('input[name="merge-target"]')].filter((r) => r.disabled).every((r) => P.shareCourse(db, r.value, e0.personId));
        radio.checked = true; radio.dispatchEvent(new Event('change')); btn('Zusammenführen', d).click(); await wait(300);
        out.manual = [blockedOk, e0.personId === s0.personId || P.entries(db, e0.personId).length === 2];
        // Filter „Ohne Kurs“ und Löschen
        const orphanP = { id: 'p-lose', last: 'Ohnekurs', first: 'Olga', created: '2026-01-01' }; db.people.push(orphanP); NM.app.commit(); await wait();
        const pf = (v) => { const el = document.querySelector('[data-people-filter]'); el.value = v; el.dispatchEvent(new Event('change')); };
        pf('orphans'); await wait();
        out.filter = items().length >= 1 && items().some((b) => b.dataset.person === 'p-lose') && items().every((b) => b.classList.contains('orphan'));
        items().find((b) => b.dataset.person === 'p-lose').click(); await wait();
        document.querySelector('[data-person-remove]').click(); await wait(); d = dialog();
        btn('Löschen', d).click(); await wait(300);
        out.removed = !P.byId(db, 'p-lose');
        pf('all'); await wait();
        // Filter nach Kurs: nur Personen dieses Kurses, Suche wirkt zusätzlich, Gruppen je Schuljahr
        const fc = db.courses.find((c) => c.yearId === NM.app.currentYear().id && c.students.length >= 2);
        const fsel = document.querySelector('[data-people-filter]');
        const groups = [...fsel.querySelectorAll('optgroup')].map((g) => g.label);
        const optTxt = fsel.querySelector(`option[value="${fc.id}"]`).textContent;
        pf(fc.id); await wait();
        const want = new Set(fc.students.map((s) => s.personId));
        const inC = items().every((b) => want.has(b.dataset.person)) && items().length === want.size;
        const sInp = document.querySelector('[data-people-search]'); sInp.value = fc.students[0].last; sInp.dispatchEvent(new Event('input')); await wait();
        const both = items().length >= 1 && items().every((b) => want.has(b.dataset.person));
        sInp.value = ''; sInp.dispatchEvent(new Event('input')); await wait();
        const kept = document.querySelector('[data-people-filter]').value === fc.id;
        out.byCourse = [inC, both, kept, groups[0] === 'Schuljahr ' + NM.app.currentYear().name, optTxt.endsWith('(' + want.size + ')')];
        // Export „Für OrdoSortis“: Knopf nur bei einem Kurs, Datei mit Kopfzeile und den aktiven Personen, Hinweis „nicht verschlüsselt“
        const sbtn = () => document.querySelector('[data-sortis-export]');
        const got = []; const origDl = NM.util.download; NM.util.download = (n, t) => got.push({ n, t });
        sbtn().click(); await wait(); NM.util.download = origDl;
        const srows = got.length ? got[0].t.split('\\n') : [];
        const act = fc.students.filter((s) => s.active !== false);
        out.sortis = [got.length === 1, got[0] && got[0].n.startsWith('ordosortis_personen_') && got[0].n.endsWith('.csv'), srows[0] === 'person_id;nachname;vorname;klasse;schuljahr;email',
                      srows.length === act.length + 2 && srows[srows.length - 1] === '', act.every((s) => got[0].t.includes(s.personId + ';')), !got[0].t.includes('\\r') && got[0].t.charCodeAt(0) !== 0xfeff,
                      [...document.querySelectorAll('.toast')].some((t) => t.textContent.includes('nicht verschlüsselt'))];
        pf('orphans'); await wait(); const noOrph = !sbtn();
        pf('all'); await wait();
        out.sortisHidden = [noOrph, !sbtn()];
        // Kurs aus der Seitenleiste: zurück zu einem Kursreiter
        document.querySelector('.course-item').click(); await wait();
        out.back = NM.app.state.ui.tab === 'overview' && !!document.querySelector('.tabs');
        out.fehler = M.check(db).filter((x) => x.level === 'fehler').map((x) => x.text);
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Personen: Seitenleiste öffnet eigene Seite ohne Kursreiter, alle Personen gelistet", r.get("page") == [True, True, True, True], str(res))
    report("Personen: Suche filtert, Fokus bleibt im Suchfeld", r.get("search") == [True, True, True], str(res))
    report("Personen: Detail mit Kursen, Pfeiltasten in der Liste", r.get("detail") == [True, True, True, True, True] and r.get("arrow"), str(res))
    report("Einfügen: Dialog „Diese Namen gibt es schon“, ein Treffer vorausgewählt, mehrere mit Auswahl (Standard neu)", r.get("matchDlg") == [True, True, True, True, True] and r.get("linked") == [True, True, True, True, True], str(res))
    report("Einfügen: „Alle als neue Personen“ verknüpft nichts", r.get("asNew"), str(res))
    report("Namen ändern: Rückfrage bei mehreren Kursen (nur Kurs / im Register), still bei einem Kurs", r.get("askName") and r.get("onlyCourse") and r.get("inRegister") and r.get("silent"), str(res))
    report("Einzeln hinzufügen: Abgleich beim ersten Eintragen des Namens", r.get("single") and r.get("singleLinked"), str(res))
    report("Zusammenführen: Vorschläge gezählt, nicht vorausgewählt, angehaktes Paar verknüpft", r.get("sugCount") and r.get("notPre") and r.get("merged"), str(res))
    report("Trennen: nicht alle Einträge, gewählter Eintrag wird neue Person", r.get("splitGuard") and r.get("split"), str(res))
    report("Registername bei einem Kurs ändert den Kursnamen mit; manuell zusammenführen, gleicher Kurs gesperrt", r.get("regName") and r.get("manual") == [True, True], str(res))
    report("Filter nach Kurs: nur dessen Personen, Suche zusätzlich, aktuelles Schuljahr zuerst, Anzahl in der Option", r.get("byCourse") == [True, True, True, True, True], str(res))
    report("Export „Für OrdoSortis“: Knopf nur bei Kursauswahl, CSV mit Kopfzeile und aktiven Personen, Hinweis nicht verschlüsselt", r.get("sortis") == [True, True, True, True, True, True, True] and r.get("sortisHidden") == [True, True], str(res))
    report("Filter „Ohne Kurs“, Aus dem Register löschen, Kurswahl führt zurück, check ohne Fehler", r.get("filter") and r.get("removed") and r.get("back") and r.get("fehler") == [], str(res))
    # Schmal: Liste oder Person, „Alle Personen“ führt zurück
    br.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
    res2 = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const vis = (sel) => { const e = document.querySelector(sel); return !!e && getComputedStyle(e).display !== 'none'; };
        NM.app.select({ tab: 'people' }); await wait();
        const out = {};
        out.list = [vis('.people-list'), !vis('.people-detail')];
        document.querySelector('.people-item').click(); await wait();
        out.detail = [!vis('.people-list'), vis('.people-detail'), vis('.people-back'), document.activeElement === document.querySelector('.people-card h2')];
        document.querySelector('.people-back').click(); await wait();
        out.back = [vis('.people-list'), !vis('.people-detail')];
        out.overflow = document.documentElement.scrollWidth <= window.innerWidth + 1;
        NM.app.state.dirty = false;
        return out; })()""")
    r2 = res2 or {}
    report("Personen schmal (390 px): Liste, dann Person mit „Alle Personen“, ohne Querrollen", r2.get("list") == [True, True] and r2.get("detail") == [True, True, True, True] and r2.get("back") == [True, True] and r2.get("overflow"), str(res2))
    br.call("Emulation.setDeviceMetricsOverride", width=1400, height=900, deviceScaleFactor=1, mobile=False)
    report("Seite „Personen“ ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def run_verbal_check(br, base):
    print("Verbalbeurteilung bei I-Status (Karte, fehlt noch, Zettel, Moodle-Bogen, Beamer):")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};   // bleibt ersetzt: NM.print ruft window.print erst nach 50 ms auf
        const G = NM.grades, out = {};
        const c = NM.app.db().courses[0], lvl = G.courseLevel(c);
        const a = c.assessments.find((x) => x.kind === 'test' && Object.values(x.test.results).some((r) => Object.keys(r.scores || {}).length));
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests', half: a.half }); await wait();
        if (NM.app.currentHalf(c) !== a.half) { NM.app.setHalf(c, a.half); await wait(); }
        out.noCard = !document.querySelector('.verbal-card');
        const graded = NM.model.activeStudents(c).map((s) => [s, G.testResult(a.test, s.id, lvl)]).filter(([, r]) => r.p !== null).sort((x, y) => x[1].p - y[1].p);
        const [low, high] = [graded[0][0], graded[graded.length - 1][0]];
        out.pLow = G.testResult(a.test, low.id, lvl).p; out.pHigh = G.testResult(a.test, high.id, lvl).p;
        low.iStatus = true; high.iStatus = true; NM.app.commit(); await wait();
        const card = () => document.querySelector('.verbal-card');
        const item = (s) => card().querySelector(`[data-verbal="${s.id}"]`);
        out.card = [!!card(), card().querySelectorAll('.verbal-item').length];
        out.count = (card().querySelector('.verbal-count') || {}).textContent || '';
        out.flagLow = !!item(low).querySelector('.verbal-flag') && item(low).textContent.includes('fehlt noch');
        out.flagHigh = !!item(high).querySelector('.verbal-flag');
        out.hints = [...document.querySelectorAll('.grid-table .verbal-hint')].map((b) => b.textContent);
        out.label = item(low).querySelector('label.verbal-name').getAttribute('for') === item(low).querySelector('textarea').id;
        out.showDisabled = item(low).querySelector('.verbal-show input').disabled;
        // Text eintragen (change), gespeichert ohne Leerzeichen am Ende
        const ta = item(low).querySelector('textarea');
        ta.value = 'Löst Grundaufgaben sicher.\\nSachrechnen mit Hilfe.  '; ta.dispatchEvent(new Event('change')); await wait();
        out.saved = a.test.results[low.id].verbal;
        out.after = [(card().querySelector('.verbal-count') || {}).textContent || '', !!item(low).querySelector('.verbal-flag'), item(low).querySelector('.verbal-show input').disabled];
        out.hintsAfter = [...document.querySelectorAll('.grid-table .verbal-hint')].map((b) => b.textContent);
        // Hinweis in der Tabelle springt zum Textfeld
        document.querySelector('.grid-table .verbal-hint').click(); await wait(50);
        out.jump = document.activeElement === item(low).querySelector('textarea');
        // Note unverändert, Statistik ohne I-Personen wie vorher
        out.pSame = G.testResult(a.test, low.id, lvl).p === out.pLow;
        // Zettel: Text statt Prozent und Note
        const slip = (s) => [...document.querySelectorAll('#print-root .p-slip')].find((x) => x.textContent.includes(NM.model.studentName(s)));
        NM.print.test(c, a, 'students');
        const sl = slip(low);
        out.slip = [!!sl.querySelector('.p-verbal'), sl.querySelector('.p-verbal-text').textContent, /Note|%/.test(sl.textContent), !!sl.querySelector('.p-slip-table')];
        out.slipOther = /Note/.test(slip(high).textContent) && !slip(high).querySelector('.p-verbal');
        // Haken „Note auf dem Zettel zeigen“
        const cb = item(low).querySelector('.verbal-show input'); cb.checked = true; cb.dispatchEvent(new Event('change')); await wait();
        out.showSaved = a.test.results[low.id].showGrade === true;
        NM.print.test(c, a, 'students');
        out.slipShow = /Note/.test(slip(low).textContent) && !slip(low).querySelector('.p-verbal');
        delete a.test.results[low.id].showGrade;
        // Moodle-Bogen mit Note: ohne Note und Prozent, mit Text; ohne Note-Option kein Text
        NM.print.moodle(c, a, { sid: low.id, withGrade: true });
        const mr = document.querySelector('#print-root .p-mr');
        out.moodle = [!!mr.querySelector('.p-verbal'), !!mr.querySelector('.p-mr-grade'), mr.textContent.includes('Prozent')];
        NM.print.moodle(c, a, { sid: low.id, withGrade: false });
        out.moodleNoGrade = !document.querySelector('#print-root .p-verbal');
        // Ohne I-Status: wieder Note auf dem Zettel, Karte weg, Text bleibt gespeichert
        delete low.iStatus; NM.app.commit(); await wait();
        NM.print.test(c, a, 'students');
        out.noI = [/Note/.test(slip(low).textContent), !slip(low).querySelector('.p-verbal'), !card() || !card().querySelector(`[data-verbal="${low.id}"]`), a.test.results[low.id].verbal.startsWith('Löst')];
        low.iStatus = true; NM.app.commit(); await wait();
        // Status ohne Note: keine Warnung
        a.test.results[high.id].status = 'fehlt'; NM.app.commit(); await wait();
        out.statusNoFlag = !item(high).querySelector('.verbal-flag') && item(high).textContent.includes('fehlt') ;
        delete a.test.results[high.id].status; NM.app.commit(); await wait();
        // Beamer: kein Text
        [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Beamer').click(); await wait();
        const bm = document.querySelector('.beamer');
        out.beamer = !!bm && !bm.textContent.includes('Grundaufgaben') && !bm.textContent.includes('Verbal');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await wait();
        if (document.querySelector('.beamer')) document.querySelector('.beamer').remove();
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Karte nur mit I-Status: ohne keine, mit zwei Personen zwei Blöcke", r.get("noCard") and r.get("card") == [True, 2], str(res))
    report("„fehlt noch“ bei Note unter 4 und leerem Text (Kopf, Block, Tabelle), nicht bei guter Note", r.get("pLow", 9) < 4 and r.get("pHigh", 0) >= 4 and r.get("count") == "1 fehlt noch" and r.get("flagLow") and not r.get("flagHigh") and r.get("hints") == ["verbal fehlt"], str(res))
    report("Textfeld mit Label; Haken ohne Text gesperrt", r.get("label") and r.get("showDisabled"), str(res))
    report("Text speichern: Warnung weg, Haken frei, Hinweis „verbal ✓“, Sprung zum Textfeld", r.get("saved") == "Löst Grundaufgaben sicher.\nSachrechnen mit Hilfe." and r.get("after") == ["", False, False] and r.get("hintsAfter") == ["verbal ✓"] and r.get("jump"), str(res))
    report("Note wird weiter berechnet (unverändert)", r.get("pSame"), str(res))
    report("Ergebniszettel: Punkte bleiben, Text statt Prozent und Note; andere mit Note", r.get("slip") == [True, "Löst Grundaufgaben sicher.\nSachrechnen mit Hilfe.", False, True] and r.get("slipOther"), str(res))
    report("„Note auf dem Zettel zeigen“ gespeichert und wirkt", r.get("showSaved") and r.get("slipShow"), str(res))
    report("Moodle-Bogen mit Note: Text statt Note und Prozent; ohne Note kein Text", r.get("moodle") == [True, False, False] and r.get("moodleNoGrade"), str(res))
    report("Ohne I-Status: Note auf dem Zettel, kein Block, Text bleibt gespeichert", r.get("noI") == [True, True, True, True], str(res))
    report("Status ohne Note: keine Warnung; Beamer ohne Verbalbeurteilung", r.get("statusNoFlag") and r.get("beamer"), str(res))
    report("Verbalbeurteilung ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def run_ausgleich_check(br, base):
    print("Nachteilsausgleich (Dialog, Kürzel, Spalte „Ausgleich“, nie in Ziehen und Ausdruck):")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db(), P = NM.people, G = NM.grades, out = {};
        const btn = (text, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
        const dialog = () => document.querySelector('dialog.modal');
        const c = db.courses[0], lvl = G.courseLevel(c);
        const a = c.assessments.find((x) => x.kind === 'test' && Object.values(x.test.results).some((r) => Object.keys(r.scores || {}).length));
        const s = NM.model.activeStudents(c).find((x) => G.testResult(a.test, x.id, lvl).p !== null);
        const other = NM.model.activeStudents(c).find((x) => x !== s);
        const pid = s.personId;
        // Dialog: anlegen mit „alle Fächer“
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${pid}"]`).click(); await wait();
        out.empty = document.querySelector('.people-card').textContent.includes('Kein Nachteilsausgleich eingetragen.');
        document.querySelector('[data-ausgleich-add]').click(); await wait();
        let d = dialog();
        out.dlg = [!!d, d.querySelector('[data-na-alle]').checked, d.querySelector('.na-faecher').hidden, d.querySelector('[data-na-text]').closest('label').hidden];
        d.querySelector('[data-na-massnahmen]').value = '25 % mehr Zeit';
        btn('Speichern', d).click(); await wait();
        const list = () => P.byId(db, pid).ausgleiche;
        out.saved = [!dialog(), list().length, list()[0].art, list()[0].faecher.length, list()[0].massnahmen];
        out.item = [document.querySelectorAll('.na-item').length, (document.querySelector('.na-item') || {}).textContent || ''];
        // Sonstiges ohne Kürzel und ohne Fach: bleibt offen
        document.querySelector('[data-ausgleich-add]').click(); await wait();
        d = dialog();
        const art = d.querySelector('[data-na-art]'); art.value = 'sonst'; art.dispatchEvent(new Event('change'));
        out.textShown = !d.querySelector('[data-na-text]').closest('label').hidden;
        btn('Speichern', d).click(); await wait();
        out.needText = !!dialog() && list().length === 1;
        d.querySelector('[data-na-text]').value = 'ADHS';
        const alle = d.querySelector('[data-na-alle]'); alle.checked = false; alle.dispatchEvent(new Event('change'));
        out.subjects = [!d.querySelector('.na-faecher').hidden, [...d.querySelectorAll('[data-na-fach]')].map((x) => x.dataset.naFach)];
        btn('Speichern', d).click(); await wait();
        out.needSubject = !!dialog() && list().length === 1;
        const fb = d.querySelector('[data-na-fach]'); if (fb) fb.checked = true;
        btn('Speichern', d).click(); await wait();
        out.saved2 = [!dialog(), list().length, list()[1].text, list()[1].faecher];
        // Kürzel in Punkteeingabe, Spalte nur für s
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests', half: a.half }); await wait();
        if (NM.app.currentHalf(c) !== a.half) { NM.app.setHalf(c, a.half); await wait(); }
        const pBefore = G.testResult(a.test, s.id, lvl).p;
        const marks = () => [...document.querySelectorAll('#view .na-mark')].map((m) => m.textContent);
        out.testMarks = marks();
        // Langer Vorname: Name wird gekürzt, Kürzel bleiben ganz in der Zelle sichtbar
        const first0 = s.first; s.first = 'Maximiliane-Charlotte'; NM.app.commit(); await wait();
        const mk = document.querySelector('#view .na-mark'), cell = mk.closest('td').getBoundingClientRect(), mr = mk.getBoundingClientRect();
        out.longName = mr.width > 0 && mr.right <= cell.right + 0.5 && mr.left >= cell.left;
        s.first = first0; NM.app.commit(); await wait();
        out.col = [!!document.querySelector('th.col-ausgleich'), document.querySelectorAll('[data-ausgleich]').length, !!document.querySelector(`[data-ausgleich="${s.id}"]`), !document.querySelector(`[data-ausgleich="${other.id}"]`)];
        const box = document.querySelector(`[data-ausgleich="${s.id}"]`); box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        out.ticked = [a.test.results[s.id].ausgleich === true, G.testResult(a.test, s.id, lvl).p === pBefore, !!document.querySelector(`[data-ausgleich="${s.id}"]`).checked];
        out.title = (document.querySelector('#view .na-mark') || {}).title || '';
        // Ausdruck: keine Kürzel
        NM.print.test(c, a, 'students');
        const pr1 = document.getElementById('print-root');
        out.printTest = [!pr1.querySelector('.na-mark'), !/LRS|ADHS|mehr Zeit/.test(pr1.textContent)];
        NM.print.course(c, a.half);
        const pr2 = document.getElementById('print-root');
        out.printCourse = [!pr2.querySelector('.na-mark'), !/LRS|ADHS|mehr Zeit/.test(pr2.textContent)];
        // Übersicht und Kursliste: Kürzel; Ziehen: keins
        NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        out.overview = marks().length >= 2;
        NM.app.select({ courseId: c.id, tab: 'course' }); await wait();
        out.courseList = marks().length >= 2;
        NM.app.select({ courseId: c.id, tab: 'draw' }); await wait();
        out.draw = marks().length === 0 && !document.querySelector('#view').textContent.includes('LRS');
        // Abgelaufen und nicht passendes Fach: keine Markierung, keine Spalte
        const yest = new Date(Date.now() - 864e5).toISOString().slice(0, 10);
        P.setAusgleich(db, pid, Object.assign({}, list()[0], { bis: yest }));
        P.setAusgleich(db, pid, Object.assign({}, list()[1], { faecher: ['Fach-das-es-nicht-gibt'] }));
        NM.app.commit();
        NM.app.select({ courseId: c.id, tab: 'tests', half: a.half }); await wait();
        out.gone = [marks().length, !!document.querySelector('th.col-ausgleich'), a.test.results[s.id].ausgleich === true];
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${pid}"]`).click(); await wait();
        out.old = [document.querySelectorAll('.na-item.na-old').length, (document.querySelector('.na-old') || {}).textContent || ''];
        // Löschen über den Dialog (mit Rückfrage)
        document.querySelector('[data-ausgleich-edit]').click(); await wait();
        btn('Löschen', dialog()).click(); await wait();
        btn('Löschen', dialog()).click(); await wait();
        out.deleted = [list().length, document.querySelectorAll('.na-item').length];
        out.fehler = NM.model.check(db).filter((x) => x.level === 'fehler').map((x) => x.text);
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Dialog: leer, „alle Fächer“ vorgewählt, Kürzel nur bei „Sonstiges“; Speichern legt LRS an", r.get("empty") and r.get("dlg") == [True, True, True, True] and r.get("saved") == [True, 1, "lrs", 0, "25 % mehr Zeit"] and r.get("item", [0])[0] == 1 and "alle Fächer" in r.get("item", [0, ""])[1], str(res))
    report("Dialog: „Sonstiges“ braucht Kürzel, ohne „alle Fächer“ mindestens ein Fach aus den Kursen", r.get("textShown") and r.get("needText") and r.get("needSubject") and r.get("subjects", [False])[0] and len(r.get("subjects", [0, []])[1]) >= 1 and r.get("saved2", [False])[0:3] == [True, 2, "ADHS"], str(res))
    report("Punkteeingabe: Kürzel, Spalte „Ausgleich“ nur in passenden Zeilen, Haken gespeichert, Note unverändert", r.get("testMarks") == ["LRS", "ADHS"] and r.get("col") == [True, 1, True, True] and r.get("ticked") == [True, True, True] and "25 % mehr Zeit" in r.get("title", ""), str(res))
    report("Langer Vorname: Kürzel bleibt sichtbar", r.get("longName"), str(res))
    report("Ausdrucke (Ergebniszettel, Kursliste) ohne Nachteilsausgleich", r.get("printTest") == [True, True] and r.get("printCourse") == [True, True], str(res))
    report("Kürzel in Übersicht und Kursliste, nicht in „Ziehen“", r.get("overview") and r.get("courseList") and r.get("draw"), str(res))
    report("Abgelaufen oder anderes Fach: keine Markierung, keine Spalte, Haken bleibt gespeichert; im Register gedämpft", r.get("gone") == [0, False, True] and r.get("old", [0])[0] == 1 and "abgelaufen" in r.get("old", [0, ""])[1], str(res))
    report("Löschen mit Rückfrage; Datenbank ohne Fehler", r.get("deleted") == [1, 1] and r.get("fehler") == [], str(res))
    report("Nachteilsausgleich ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def run_notes_check(br, base):
    print("Notizverlauf (Personen, Sitzplan mit Taste N, Notenübersicht, nie auf Beamer und Ausdruck):")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db(), P = NM.people, out = {};
        const btn = (text, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
        const dialog = () => document.querySelector('dialog.modal');
        const q = (sel) => document.querySelector(sel);
        const c = db.courses[0], s = NM.model.activeStudents(c)[2], other = NM.model.activeStudents(c)[3], pid = s.personId;
        const notes = () => P.notizenOf(P.byId(db, pid));
        NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        out.noIcon = !q('[data-overview-notes]');
        // Seite „Personen“: Eingabefeld oben, Kurs vorgewählt
        NM.app.select({ tab: 'people' }); await wait();
        q(`[data-person="${pid}"]`).click(); await wait();
        out.empty = q('.people-card').textContent.includes('Noch keine Notizen.');
        out.preset = [q('[data-note-new-kurs]').value === c.id, q('[data-note-new-datum]').value === NM.util.todayISO()];
        q('[data-note-save]').click(); await wait();
        out.needText = notes().length === 0;
        const ta = q('[data-note-new-text]'); ta.value = 'Heute sehr unruhig.\\nNach Gespräch besser.'; ta.dispatchEvent(new Event('input'));
        q('[data-note-save]').click(); await wait();
        out.saved = [notes().length, notes()[0].courseId === c.id, notes()[0].text, q('[data-note-new-text]').value];
        // zweite Notiz ohne Kurs, älteres Datum
        const d = q('[data-note-new-datum]'); d.value = '2026-09-01'; d.dispatchEvent(new Event('change'));
        const k = q('[data-note-new-kurs]'); k.value = ''; k.dispatchEvent(new Event('change'));
        const t2 = q('[data-note-new-text]'); t2.value = 'Elterngespräch'; t2.dispatchEvent(new Event('input'));
        q('[data-note-save]').click(); await wait();
        const metas = () => [...document.querySelectorAll('.note-list .note-meta')].map((m) => m.textContent);
        out.list = metas();
        const f = q('[data-note-filter]'); f.value = 'none'; f.dispatchEvent(new Event('change')); await wait();
        out.filterNone = metas();
        const f2 = q('[data-note-filter]'); f2.value = c.id; f2.dispatchEvent(new Event('change')); await wait();
        out.filterCourse = metas().length;
        const f3 = q('[data-note-filter]'); f3.value = 'all'; f3.dispatchEvent(new Event('change')); await wait();
        // Ändern an Ort und Stelle
        const first = notes().find((n) => n.text === 'Elterngespräch');
        q(`[data-note-edit="${first.id}"]`).click(); await wait();
        out.editFocus = document.activeElement === q('[data-note-edit-text]');
        q('[data-note-edit-text]').value = 'Elterngespräch mit der Mutter';
        q('[data-note-edit-save]').click(); await wait();
        out.edited = [notes().find((n) => n.id === first.id).text, !q('.note-editing')];
        // Löschen mit Rückfrage
        q(`[data-note-edit="${first.id}"]`).click(); await wait();
        q('[data-note-delete]').click(); await wait();
        btn('Löschen', dialog()).click(); await wait();
        out.deleted = notes().length;
        // Sitzplan: Knopf nur an ausgewählter/fokussierter Karte, Taste N
        NM.app.select({ courseId: c.id, tab: 'seating' }); await wait();
        const card = q(`.seat-card[data-sid="${s.id}"]`), nb = () => q(`[data-seat-note="${s.id}"]`);
        out.hidden = getComputedStyle(nb()).display === 'none';
        card.focus(); await wait(50);
        out.shownFocus = getComputedStyle(nb()).display !== 'none';
        card.dispatchEvent(new KeyboardEvent('keydown', { key: 'n', bubbles: true })); await wait();
        out.quick = [!!dialog(), document.activeElement === q('[data-note-quick-text]'), dialog() && dialog().textContent.includes(NM.model.courseTitle(c))];
        q('[data-note-quick-text]').value = 'Hat Material vergessen.';
        btn('Notiz speichern', dialog()).click(); await wait();
        out.quickSaved = [notes().length, notes().some((n) => n.text === 'Hat Material vergessen.' && n.courseId === c.id)];
        // Knopf öffnet denselben Dialog, Abbrechen ändert nichts
        nb().click(); await wait();
        out.btnDialog = !!dialog(); btn('Abbrechen', dialog()).click(); await wait();
        out.cancel = notes().length === 2;
        // Beamer-Ansicht des Sitzplans ohne Notizen
        q('[data-seat-beamer]').click(); await wait();
        out.beamer = !!q('.seat-beamer') && !q('.seat-beamer .seat-note-btn') && !q('.seat-beamer').textContent.includes('unruhig');
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await wait();
        if (q('.seat-beamer')) q('.seat-beamer').remove();
        // Notenübersicht: Symbol nur bei Notizen, Hinweis ohne Text, Dialog
        NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        const ib = q(`[data-overview-notes="${s.id}"]`);
        out.icon = [!!ib, !q(`[data-overview-notes="${other.id}"]`), ib && ib.title.startsWith('2 Notizen, letzte am'), ib && !/unruhig|Material/.test(ib.title)];
        ib.click(); await wait();
        out.dlg = [!!dialog(), dialog().querySelectorAll('.note-item').length, dialog().textContent.includes('Hat Material vergessen.')];
        q('[data-note-dlg-text]').value = 'Aus der Übersicht';
        btn('Notiz speichern', dialog()).click(); await wait();
        out.dlgSaved = notes().length === 3 && q(`[data-overview-notes="${s.id}"]`).title.startsWith('3 Notizen');
        // Sprung zur Seite „Personen“
        q(`[data-overview-notes="${s.id}"]`).click(); await wait();
        q('[data-note-all]').click(); await wait(300);
        out.jump = [NM.app.state.ui.tab === 'people', NM.app.state.ui.personId === pid, !dialog(), notes().length === 3, document.querySelectorAll('.note-list .note-item').length === 3];
        // Tastatur: Strg+Enter speichert (Feld wieder fokussiert), Esc bricht Ändern ab, Strg+Enter im Dialog
        const key = (el, k, ctrl = false) => el.dispatchEvent(new KeyboardEvent('keydown', { key: k, ctrlKey: ctrl, bubbles: true, cancelable: true }));
        const tk = q('[data-note-new-text]'); tk.value = 'Per Tastatur'; tk.dispatchEvent(new Event('input')); key(tk, 'Enter', true); await wait();
        out.kbSave = [notes().length === 4, document.activeElement === q('[data-note-new-text]'), q('[data-note-new-text]').value === ''];
        const kn = notes().find((n) => n.text === 'Per Tastatur');
        q(`[data-note-edit="${kn.id}"]`).click(); await wait();
        q('[data-note-edit-text]').value = 'verworfen'; key(q('[data-note-edit-text]'), 'Escape'); await wait();
        out.kbEsc = [!q('.note-editing'), kn.text === 'Per Tastatur', document.activeElement === q(`[data-note-edit="${kn.id}"]`)];
        NM.app.select({ courseId: c.id, tab: 'seating' }); await wait();
        q(`.seat-card[data-sid="${s.id}"]`).focus(); key(q(`.seat-card[data-sid="${s.id}"]`), 'n'); await wait();
        key(q('[data-note-quick-text]'), 'Enter', true); await wait();
        out.kbEmpty = !!dialog() && notes().length === 4;
        q('[data-note-quick-text]').value = 'Schnell per Tastatur'; key(q('[data-note-quick-text]'), 'Enter', true); await wait();
        out.kbQuick = !dialog() && notes().length === 5;
        // Ausdrucke ohne Notizen
        NM.print.course(c, NM.app.currentHalf(c));
        const pr1 = q('#print-root').textContent;
        NM.print.seating(c);
        const pr2 = q('#print-root').textContent;
        out.print = !/unruhig|Material vergessen|Aus der Übersicht/.test(pr1 + pr2);
        out.fehler = NM.model.check(db).filter((x) => x.level === 'fehler').map((x) => x.text);
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Personen: leer, Kurs und Datum vorgewählt, leerer Text wird nicht gespeichert", r.get("noIcon") and r.get("empty") and r.get("preset") == [True, True] and r.get("needText"), str(res))
    report("Personen: Notiz gespeichert (mit Kurs), Feld danach leer; Verlauf neueste oben, Filter", r.get("saved") == [1, True, "Heute sehr unruhig.\nNach Gespräch besser.", ""] and len(r.get("list", [])) == 2 and "ohne Kurs" in r.get("list", ["", ""])[1] and r.get("filterNone", [""])[0].endswith("ohne Kurs") and len(r.get("filterNone", [])) == 1 and r.get("filterCourse") == 1, str(res))
    report("Personen: Ändern an Ort und Stelle, Löschen mit Rückfrage", r.get("editFocus") and r.get("edited") == ["Elterngespräch mit der Mutter", True] and r.get("deleted") == 1, str(res))
    report("Sitzplan: Notiz-Knopf nur an gewählter/fokussierter Karte, Taste N öffnet Dialog mit Kurs, Speichern/Abbrechen", r.get("hidden") and r.get("shownFocus") and r.get("quick") == [True, True, True] and r.get("quickSaved") == [2, True] and r.get("btnDialog") and r.get("cancel"), str(res))
    report("Sitzplan-Beamer ohne Notizen", r.get("beamer"), str(res))
    report("Notenübersicht: Symbol nur mit Notizen, Hinweis ohne Text, Dialog mit Verlauf und neuer Notiz", r.get("icon") == [True, True, True, True] and r.get("dlg") == [True, 2, True] and r.get("dlgSaved"), str(res))
    report("Notenübersicht: „Alle Notizen auf der Seite Personen“ öffnet die Person", r.get("jump") == [True, True, True, True, True], str(res))
    report("Tastatur: Strg+Enter speichert (Fokus zurück, Feld leer), Esc bricht Ändern ab, Strg+Enter im Dialog mit Prüfung", r.get("kbSave") == [True, True, True] and r.get("kbEsc") == [True, True, True] and r.get("kbEmpty") and r.get("kbQuick"), str(res))
    report("Ausdrucke ohne Notizen; Datenbank ohne Fehler", r.get("print") and r.get("fehler") == [], str(res))
    report("Notizverlauf ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def run_foerder_check(br, base):
    print("Förderplan (Anlegen, Fortschreiben, Ändern, Vergleich, Hinweis in der Kursliste, nie im Ausdruck):")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db(), P = NM.people, out = {};
        const btn = (text, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(text));
        const dialog = () => document.querySelector('dialog.modal');
        const q = (sel, root = document) => root.querySelector(sel);
        const c = db.courses[0], s = NM.model.activeStudents(c).find((x) => !x.iStatus), pid = s.personId;
        const plans = () => P.foerderplaene(P.byId(db, pid));
        NM.app.select({ courseId: c.id, tab: 'course' }); await wait();
        out.noHint = !q('[data-fp-hint]');
        // Anlegen
        P.byId(db, pid) && NM.views.people.open(pid); await wait();
        out.empty = [q('.people-card').textContent.includes('Kein Förderplan eingetragen.'), !q('[data-fp-compare]')];
        q('[data-fp-new]').click(); await wait();
        let d = dialog();
        btn('Speichern', d).click(); await wait();
        out.needSp = !!dialog() && plans().length === 0;
        q('[data-fp-sp="sonst"]', d).click(); await wait(50);
        out.sonstShown = !q('[data-fp-sonst]', d).hidden;
        btn('Speichern', d).click(); await wait();
        out.needSonst = !!dialog() && plans().length === 0;
        q('[data-fp-sp="sonst"]', d).click(); q('[data-fp-sp="lernen"]', d).click();
        q('[data-fp-datum]', d).value = '2026-02-10';
        q('[data-fp-von]', d).value = '2026-02-01'; q('[data-fp-bis]', d).value = '2026-07-31';
        q('[data-fp-text="ziele"]', d).value = 'Liest kurze Texte sinnentnehmend.';
        q('[data-fp-text="massnahmen"]', d).value = 'Täglich 10 Minuten Lesetraining.';
        btn('Speichern', d).click(); await wait();
        out.saved = [!dialog(), plans().length, plans()[0] && plans()[0].schwerpunkte.join()];
        const cur = () => q('.fp-current');
        out.shown = [cur().textContent.includes('Gilt seit 10.02.2026'), cur().textContent.includes('Lernen'), cur().textContent.includes('01.02.2026 – 31.07.2026'), cur().textContent.includes('Lesetraining')];
        // Fortschreiben: vorausgefüllt, neue Fassung
        q('[data-fp-continue]').click(); await wait();
        d = dialog();
        out.prefill = [q('[data-fp-text="ziele"]', d).value === 'Liest kurze Texte sinnentnehmend.', q('[data-fp-sp="lernen"]', d).checked, q('[data-fp-datum]', d).value === NM.util.todayISO(), q('[data-fp-von]', d).value === ''];
        q('[data-fp-sp="sprache"]', d).click();
        q('[data-fp-text="ziele"]', d).value = 'Liest längere Texte sinnentnehmend.';
        q('[data-fp-text="ziele"]', d).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true })); await wait();
        out.continued = [!dialog(), plans().length, plans()[0].ziele, plans()[1].ziele === 'Liest kurze Texte sinnentnehmend.', plans()[0].schwerpunkte.join()];
        out.older = [!!q('.fp-older'), q('.fp-older summary').textContent, q('.fp-current').textContent.includes('längere')];
        // Frühere Fassung aufklappen bleibt nach Neuzeichnen offen
        q('.fp-older').open = true; q('.fp-older').dispatchEvent(new Event('toggle')); NM.app.rerender(); await wait();
        out.keepOpen = q('.fp-older').open;
        // Vergleich
        q('[data-fp-compare]').click(); await wait();
        d = dialog();
        const cols = () => [...d.querySelectorAll('.fp-col')].map((x) => x.textContent);
        out.cmp = [d.querySelectorAll('.fp-col').length, cols()[0].includes('kurze'), cols()[1].includes('längere'), cols()[1].includes('Sprache')];
        const sel = q('[data-fp-cmp="0"]', d); sel.value = plans()[0].id; sel.dispatchEvent(new Event('change')); await wait(50);
        out.cmpSwitch = cols()[0].includes('längere');
        btn('Schließen', d).click(); await wait();
        // Ändern der älteren Fassung und Löschen
        const old = plans()[1];
        q(`.fp-version[data-fp-id="${old.id}"]`).open = true; await wait(50);
        q(`[data-fp-edit="${old.id}"]`).click(); await wait();
        d = dialog();
        out.editPrefill = q('[data-fp-datum]', d).value === '2026-02-10' && q('[data-fp-von]', d).value === '2026-02-01';
        q('[data-fp-text="massnahmen"]', d).value = 'Geändert';
        btn('Speichern', d).click(); await wait();
        out.edited = [plans().length, plans()[1].massnahmen, plans()[1].id === old.id];
        // Hinweis in der Kursliste: Plan, aber kein I-Status
        NM.app.select({ courseId: c.id, tab: 'course' }); await wait();
        const hint = q(`[data-fp-hint="${s.id}"]`);
        out.hint = [!!hint, document.querySelectorAll('[data-fp-hint]').length, hint && hint.title.startsWith('Förderplan vorhanden, I-Status nicht gesetzt')];
        s.iStatus = true; NM.app.commit(); await wait();
        out.hintGone = !q(`[data-fp-hint="${s.id}"]`);
        delete s.iStatus; NM.app.commit(); await wait();
        q(`[data-fp-hint="${s.id}"]`).click(); await wait();
        out.jump = [NM.app.state.ui.tab === 'people', NM.app.state.ui.personId === pid, !!q('.fp-current')];
        // Fassung löschen
        q(`[data-fp-edit="${plans()[0].id}"]`).click(); await wait();
        btn('Fassung löschen', dialog()).click(); await wait();
        btn('Löschen', dialog()).click(); await wait();
        out.deleted = [plans().length, !q('[data-fp-compare]'), !q('.fp-older')];
        // Nie im Ausdruck, nicht in Übersicht, Punkteeingabe, Ziehen
        NM.print.course(c, NM.app.currentHalf(c));
        const pr = q('#print-root').textContent;
        out.print = !/Lesetraining|sinnentnehmend|Förderplan/.test(pr);
        const views = [];
        for (const tab of ['overview', 'tests', 'draw', 'seating']) { NM.app.select({ courseId: c.id, tab }); await wait(); views.push(!/Förderplan|sinnentnehmend/.test(q('#view').textContent)); }
        out.views = views;
        out.fehler = NM.model.check(db).filter((x) => x.level === 'fehler').map((x) => x.text);
        NM.app.state.dirty = false;
        return out; })()""")
    r = res or {}
    report("Anlegen: leer, Schwerpunkt Pflicht, „Sonstiges“ braucht Text, Speichern zeigt die geltende Fassung", r.get("noHint") and r.get("empty") == [True, True] and r.get("needSp") and r.get("sonstShown") and r.get("needSonst") and r.get("saved") == [True, 1, "lernen"] and r.get("shown") == [True, True, True, True], str(res))
    report("Fortschreiben: vorausgefüllt (Datum heute), neue Fassung mit Strg+Enter, alte bleibt, frühere eingeklappt", r.get("prefill") == [True, True, True, True] and r.get("continued") == [True, 2, "Liest längere Texte sinnentnehmend.", True, "lernen,sprache"] and r.get("older") == [True, "Frühere Fassungen (1)", True] and r.get("keepOpen"), str(res))
    report("Vergleich: zwei Spalten (vorherige links, geltende rechts), Auswahl wechselt", r.get("cmp") == [2, True, True, True] and r.get("cmpSwitch"), str(res))
    report("Ändern einer früheren Fassung, Löschen mit Rückfrage", r.get("editPrefill") and r.get("edited") == [2, "Geändert", True] and r.get("deleted") == [1, True, True], str(res))
    report("Kursliste: Hinweis nur bei Plan ohne I-Status, springt zur Person", r.get("hint") == [True, 1, True] and r.get("hintGone") and r.get("jump") == [True, True, True], str(res))
    report("Nie im Ausdruck, nicht in Übersicht, Tests, Ziehen, Sitzplan; Datenbank ohne Fehler", r.get("print") and r.get("views") == [True, True, True, True] and r.get("fehler") == [], str(res))
    report("Förderplan ohne JavaScript-Fehler", not br.errors, "; ".join(br.errors)[:500])


def qr_lesen(art, inhalt, endung):
    """QR-Codes mit zxing-cpp lesen (tests/qr_lesen.py in eigener uv-Umgebung). Liefert (Ergebnis, Fehlertext)."""
    tmp = tempfile.mkdtemp(prefix="nm-qr-")
    try:
        pfad = os.path.join(tmp, "eingabe" + endung)
        with open(pfad, "wb") as f:
            f.write(inhalt)
        skript = os.path.join(ROOT, "tests", "qr_lesen.py")
        uv = shutil.which("uv")
        cmd = ([uv, "run", "-q", "--with", "zxing-cpp", "--with", "pillow", "--with", "pypdfium2", "python", "-I", skript]
               if uv else [sys.executable, "-I", skript])
        p = subprocess.run(cmd + [art, pfad], capture_output=True, text=True, timeout=300, cwd=tmp)
        if p.returncode:
            return None, ("zxing-cpp nicht verfügbar (uv installieren oder pip install zxing-cpp pillow pypdfium2): " if not uv else "") + p.stderr[-400:]
        return json.loads(p.stdout), ""
    except Exception as e:  # noqa: BLE001
        return None, str(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_competency_tab_check(br, base):
    print("Reiter „Kompetenzen“, Umschalter in „Tests“, Kompetenztests in der Notenübersicht (2.11):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses.find((x) => x.klasse === '8b'), mss = db.courses.find((x) => x !== c);
        const tabs = () => [...document.querySelectorAll('.tabs .tab')].map((b) => b.dataset.tab);
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        out.tab = [tabs().includes('competencies'), document.querySelector('.tabs .tab.active').dataset.tab];
        const cols = () => [...document.querySelectorAll('[data-comp-grid] thead th[data-comp-col]')].map((th) => th.dataset.compCol).join();
        out.cols = cols();
        out.groups = [...document.querySelectorAll('[data-comp-grid] thead th.group')].map((th) => th.textContent).join('|');
        const rows = document.querySelectorAll('[data-comp-grid] tbody tr');
        out.rows = rows.length === c.students.filter((s) => s.active !== false).length;
        // Erste Person: KA 1 + Kompetenztest, M-L1 = (4+6) aus KA 1 + (2+4) aus dem Kompetenztest
        const s0 = c.students[0];
        const ev = NM.competencies.evaluate(NM.competencies.forCourse(db, c), c, ['HJ1'], [s0.id]).cell(s0.id, 'M-L1');
        const td = document.querySelector(`[data-comp-grid] tr[data-student="${s0.id}"] td[data-comp-cell="M-L1"]`);
        out.cell = [ev.max === 16, ev.tests === 2, td.dataset.stufe === ev.stufe, td.querySelector('.comp-pct').textContent === String(ev.pct), !!td.querySelector('.stufe-mark svg'), td.title.includes('von 16 Punkten aus 2 Tests')];
        // Person ohne Eintrag im Kompetenztest: M-K2 nur dort → „–“
        const s5 = c.students[5];
        const dash = document.querySelector(`[data-comp-grid] tr[data-student="${s5.id}"] td[data-comp-cell="M-K2"]`);
        out.dash = dash.classList.contains('comp-empty') && dash.textContent.trim() === '–';
        out.missing = document.querySelector('[data-comp-missing]').textContent;
        // Sortieren nach einer Kompetenz (aufsteigend: schwächste zuerst)
        document.querySelector('[data-comp-grid] th[data-comp-col="M-K1"] .sort-btn').click(); await wait();
        const pcts = [...document.querySelectorAll('[data-comp-grid] td[data-comp-cell="M-K1"] .comp-pct')].map((x) => Number(x.textContent));
        out.sort = pcts.every((v, i) => !i || pcts[i - 1] <= v);
        delete NM.app.state.ui.sort.comp;
        // Zeitraum: HJ2 leer, Schuljahr wie HJ1 (im HJ2 noch keine Kompetenzen)
        document.querySelector('[data-comp-period] [data-seg="HJ2"]').click(); await wait();
        out.hj2 = !document.querySelector('[data-comp-grid]') && !!document.querySelector('#view .sd-empty');
        document.querySelector('[data-comp-period] [data-seg="Jahr"]').click(); await wait();
        out.year = [cols() === out.cols, document.querySelector('[data-comp-period] .seg.active').dataset.seg, document.querySelector('[data-comp-grid] h2').textContent];
        NM.app.state.ui.half[c.id] = 'HJ1';
        // Kurs ohne Katalog: kein Reiter, Haken mit Hinweis
        NM.app.select({ courseId: mss.id, tab: 'competencies' }); await wait();
        out.mss = [tabs().includes('competencies'), document.querySelector('.tabs .tab.active').dataset.tab];
        NM.app.select({ tab: 'course' }); await wait();
        const chk = document.querySelector('[data-tab-check="competencies"]');
        out.mssCheck = [chk.checked, chk.closest('label').textContent.includes('braucht einen Kompetenzkatalog')];
        // Umschalter im Reiter „Tests“
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const items = () => [...document.querySelectorAll('.picker-item')].map((b) => b.textContent);
        const seg = (id) => document.querySelector(`[data-test-filter] [data-seg="${id}"]`);
        out.filterAll = [!!document.querySelector('[data-test-filter]'), seg('all').classList.contains('active'), items().filter((t) => !t.startsWith('+')).length];
        seg('comp').click(); await wait();
        out.filterComp = [items().filter((t) => !t.startsWith('+')).length, items()[0].startsWith('Kompetenztest Terme'), document.querySelector('.picker-item.active').textContent.startsWith('Kompetenztest Terme')];
        seg('graded').click(); await wait();
        out.filterGraded = items().filter((t) => !t.startsWith('+')).every((t) => !t.startsWith('Kompetenztest'));
        // „nicht gewertet“ abhaken → Umschalter zurück auf „Alle“
        const box = [...document.querySelectorAll('.field-check')].find((l) => l.textContent.includes('nicht gewertet')).querySelector('input');
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        out.keep = [NM.app.state.ui.testFilter[c.id] === undefined, seg('all').classList.contains('active')];
        box.checked = false; box.dispatchEvent(new Event('change')); await wait();
        // HJ2 ohne Kompetenztest: kein Umschalter
        NM.app.setHalf(c, 'HJ2'); await wait();
        out.noFilter = !document.querySelector('[data-test-filter]');
        NM.app.setHalf(c, 'HJ1'); await wait();
        // Notenübersicht: Kompetenztest keine Spalte, Schalter blendet ihn grau ein
        NM.app.select({ tab: 'overview' }); await wait();
        const heads = () => [...document.querySelectorAll('.overview-table .assess-head')].map((th) => th.textContent);
        out.ov = [heads().some((t) => t.includes('Kompetenztest')), !!document.querySelector('[data-ov-comp]')];
        const raw = () => [...document.querySelectorAll('.overview-table tbody tr')].map((tr) => tr.textContent).join('|');
        const before = raw();
        const t = document.querySelector('[data-ov-comp]'); t.checked = true; t.dispatchEvent(new Event('change')); await wait();
        const head = [...document.querySelectorAll('.overview-table .assess-head')].find((th) => th.textContent.includes('Kompetenztest'));
        out.ovOn = [!!head, !!head && head.classList.contains('ungraded'), NM.app.state.ui.ovComp[c.id] === true];
        // Ausdruck der Notenliste ohne Kompetenztest
        const origPrint = window.print; window.print = () => {};
        try { NM.print.course(c, 'HJ1'); await wait(); } finally { window.print = origPrint; }
        out.print = document.getElementById('print-root').textContent.includes('KA 1') && !document.getElementById('print-root').textContent.includes('Kompetenztest Terme');
        document.getElementById('print-root').innerHTML = '';
        const t2 = document.querySelector('[data-ov-comp]'); t2.checked = false; t2.dispatchEvent(new Event('change')); await wait();
        out.ovOff = [raw() === before, NM.app.state.ui.ovComp[c.id] === undefined];
        return out; })()""")
    ok = bool(res) and res["tab"] == [True, "competencies"] and res["cols"] == "M-K1,M-K2,M-K3,M-K4,M-K5,M-K6,M-L1,M-L3" \
        and res["groups"] == "Prozessbezogen|Inhaltlich (Leitideen)" and res["rows"] and all(res["cell"]) and res["dash"] \
        and res["missing"].startswith("Noch in keinem Test: M-K7, M-L2, M-L4, M-L5") and res["sort"] and res["hj2"] \
        and res["year"] == [True, "Jahr", "Schuljahr"] and res["mss"] == [False, "overview"] and res["mssCheck"] == [True, True] \
        and res["filterAll"] == [True, True, 3] and res["filterComp"] == [1, True, True] and res["filterGraded"] and res["keep"] == [True, True] \
        and res["noFilter"] and res["ov"] == [False, True] and res["ovOn"] == [True, True, True] and res["print"] and res["ovOff"] == [True, True]
    report("Kompetenzen: Raster Person × Kompetenz, Zeitraum, ohne Katalog kein Reiter, Umschalter in Tests, Notenübersicht/Druck ohne Kompetenztests", ok and not br.errors, str(res) + "; ".join(br.errors))



def run_comp_offer_check(br, base):
    print("Einstieg Kompetenzen: Katalogangebot im Reiter „Tests“ (2.21), Stufe der Kataloge (2.22):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {};
        const c = db.courses.find((x) => x.klasse === '8b'), other = db.courses.find((x) => x !== c);
        const tabs = () => [...document.querySelectorAll('.tabs .tab')].map((b) => b.dataset.tab);
        // Kurs mit Katalog: kein Angebot, kein Hinweis in „Aufgaben“
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        out.withCat = [!document.querySelector('[data-comp-offer]'), !document.querySelector('[data-comp-nocat]')];
        // Kurs ohne Katalog mit passendem Fach: Angebot, kein doppelter Hinweis
        other.fach = 'Mathematik'; delete other.catalogId; delete other.catalogHintOff;
        if (!other.assessments.some((a) => a.kind === 'test')) { const t = NM.model.newTest(other, NM.app.currentHalf(other), db.settings); other.assessments.push(t); }
        NM.app.select({ courseId: other.id, tab: 'tests' }); await wait();
        const offer = document.querySelector('[data-comp-offer]');
        out.offer = [!!offer, !!offer && offer.textContent.includes('Mathematik MSS'), !document.querySelector('[data-comp-nocat]'), !tabs().includes('competencies')];
        // „Nicht jetzt“: Angebot weg, Feld am Kurs, leiser Hinweis in „Aufgaben“
        document.querySelector('[data-comp-offer-off]').click(); await wait();
        out.off = [!document.querySelector('[data-comp-offer]'), other.catalogHintOff === true, !!document.querySelector('[data-comp-nocat]')];
        // migrate behält das Feld
        const copy = JSON.parse(JSON.stringify(db)); NM.model.migrate(copy);
        out.migrate = copy.courses.find((x) => x.id === other.id).catalogHintOff === true;
        // Sprung in die Kursdaten zur Katalogauswahl
        document.querySelector('[data-comp-nocat-go]').click(); await wait();
        out.jump = [NM.app.state.ui.tab, document.activeElement && document.activeElement.hasAttribute('data-course-catalog')];
        // Angebot wieder zeigen und annehmen: Reiter „Kompetenzen“ erscheint
        delete other.catalogHintOff;
        NM.app.select({ tab: 'tests' }); await wait();
        document.querySelector('[data-comp-offer-take]').click(); await wait();
        out.take = [other.catalogId === 'mathe-mss' && NM.competencies.byId(db, 'mathe-mss').stufe === 'mss', !document.querySelector('[data-comp-offer]'), tabs().includes('competencies')];
        // migrate entfernt das Feld, sobald ein Katalog gewählt ist
        other.catalogHintOff = true; const c2 = JSON.parse(JSON.stringify(db)); NM.model.migrate(c2);
        out.clean = c2.courses.find((x) => x.id === other.id).catalogHintOff === undefined;
        delete other.catalogHintOff;
        // Erklärung in den Einstellungen
        NM.app.select({ tab: 'settings' }); await wait();
        const how = document.querySelector('[data-comp-howto]');
        out.howto = !!how && how.querySelectorAll('li').length >= 5;
        // 2.22: Stufe im Dialog „Katalog bearbeiten“
        const cat = NM.competencies.byId(db, c.catalogId), v0 = cat.version;
        document.querySelector(`[data-comp-catalog="${cat.id}"] .icon-btn`).click(); await wait();
        const sel = document.querySelector('[data-comp-stufe]');
        out.stufe0 = sel && sel.value;
        sel.value = ''; sel.dispatchEvent(new Event('change')); await wait();
        out.stufe = [cat.stufe === undefined, cat.version === v0 + 1];
        cat.stufe = 'sek1';
        document.querySelector('.modal .btn-primary, dialog .btn-primary').click(); await wait();
        return out; })()""")
    ok = bool(res) and all(res["withCat"]) and all(res["offer"]) and all(res["off"]) and res["migrate"] \
        and res["jump"] == ["course", True] and all(res["take"]) and res["clean"] and res["howto"] and res["stufe0"] == "sek1" and all(res["stufe"])
    report("Kompetenzen: Angebot im Reiter Tests, „Nicht jetzt“, Hinweis und Sprung zur Katalogauswahl, Erklärung", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_competency_history_check(br, base):
    print("Kompetenzen: Kurszeile, Verlauf je Person, Personenregister (2.12):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        // Kurszeile: Anzahlen je Stufe = Rechnung, Text für Screenreader
        const sids = c.students.map((s) => s.id);
        const d = C.evaluate(cat, c, ['HJ1'], sids).dist('M-K1');
        const td = document.querySelector('[data-comp-dist-row] td[data-comp-dist="M-K1"]');
        const nums = [...td.querySelectorAll('.comp-dist-num span')].map((x) => Number(x.textContent));
        out.dist = [nums.join() === [d.sicher, d.teilweise, d.noch].join(), d.n === d.sicher + d.teilweise + d.noch, td.querySelector('.sd-visually-hidden').textContent.includes('(von ' + d.n + ')'), td.querySelectorAll('.comp-dist-seg').length > 0];
        // Kurszeile bleibt beim Sortieren unten
        document.querySelector('[data-comp-grid] th[data-comp-col="M-K1"] .sort-btn').click(); await wait();
        out.footLast = !!document.querySelector('[data-comp-grid] tfoot [data-comp-dist-row]') && document.querySelector('[data-comp-grid] tbody tr:last-child').dataset.student !== undefined;
        delete NM.app.state.ui.sort.comp; NM.app.rerender(); await wait();
        // Verlauf: Klick auf den Namen öffnet den Dialog
        const s0 = c.students[0];
        document.querySelector(`[data-comp-person="${s0.id}"]`).click(); await wait();
        const dlg = () => document.querySelector('dialog.comp-hist-dialog');
        const hist = C.history(cat, c, ['HJ1'], s0.id);
        const rowL1 = () => dlg().querySelector('tr[data-hist-komp="M-L1"]');
        out.open = [!!dlg(), dlg().querySelector('h2').textContent === 'Verlauf: ' + NM.model.studentName(s0), dlg().querySelector('.comp-hist-pos').textContent === '1 / ' + c.students.length, dlg().querySelector('[data-hist-prev]').disabled];
        out.rows = dlg().querySelectorAll('tbody tr[data-hist-komp]').length === hist.length;
        const hL1 = hist.find((r) => r.entry.id === 'M-L1');
        out.points = [rowL1().querySelectorAll('[data-comp-pt]').length === hL1.points.length, hL1.points.length === 2, rowL1().querySelector('polyline') !== null, rowL1().querySelector('[data-hist-total]').dataset.histTotal === hL1.total.stufe, rowL1().querySelector('title').textContent.includes('Kompetenztest Terme')];
        // gemeinsame Achse: derselbe Test steht in allen Zeilen an derselben Stelle
        const xOf = (tr) => [...tr.querySelectorAll('.comp-line-dot')].map((c) => c.getAttribute('cx'));
        const k2 = dlg().querySelector('tr[data-hist-komp="M-K2"]');
        out.axis = [xOf(k2)[0] === xOf(rowL1())[0], dlg().querySelectorAll('.comp-axis-date').length === 2];
        // weiter mit › und Pfeiltaste, Person mit „fehlt“ (Index 9) hat nur die KA
        dlg().querySelector('[data-hist-next]').click(); await wait(50);
        out.next = [dlg().querySelector('.comp-hist-pos').textContent === '2 / ' + c.students.length, dlg().querySelector('h2').textContent.endsWith(NM.model.studentName(c.students[1]))];
        dlg().dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })); await wait(50);
        out.key = dlg().querySelector('.comp-hist-pos').textContent === '1 / ' + c.students.length;
        for (let i = 0; i < 9; i++) dlg().querySelector('[data-hist-next]').click();
        await wait(50);
        out.fehlt = [dlg().querySelector('.comp-hist-pos').textContent === '10 / ' + c.students.length, rowL1().querySelectorAll('[data-comp-pt]').length === 1];
        for (let i = 0; i < 5; i++) dlg().querySelector('[data-hist-next]').click();
        out.last = dlg().querySelector('[data-hist-next]').disabled && dlg().querySelector('.comp-hist-pos').textContent === c.students.length + ' / ' + c.students.length;
        dlg().querySelector('.modal-actions .btn').click(); await wait();
        out.closed = !dlg();
        // Personenregister: Abschnitt „Kompetenzen“ mit Stand je Schuljahr
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${s0.personId}"]`).click(); await wait();
        const sec = document.querySelector('[data-people-comp]');
        const ph = C.personHistory(db, NM.people.entries(db, s0.personId));
        const yr = db.years[0];
        const cellY = sec && sec.querySelector('tr[data-hist-komp="M-L1"] [data-hist-year]');
        const year = C.evaluate(cat, c, NM.grades.halvesFor(c), [s0.id]).cell(s0.id, 'M-L1');
        out.people = [!!sec, sec && sec.querySelectorAll('[data-people-comp-cat]').length === ph.length, sec && sec.querySelectorAll('tbody tr').length === ph[0].rows.length, !!cellY && cellY.dataset.histYear === year.stufe && cellY.textContent.includes(year.pct + ' %'), sec && sec.querySelector('thead').textContent.includes(yr.name.slice(2))];
        // Person nur im MSS-Kurs (ohne Katalog): kein Abschnitt
        const mss = db.courses.find((x) => x !== c);
        const only = mss.students.find((s) => NM.people.entries(db, s.personId).length === 1);
        if (only) { document.querySelector(`[data-person="${only.personId}"]`).click(); await wait(); }
        out.none = !only || !document.querySelector('[data-people-comp]');
        return out; })()""")
    ok = bool(res) and all(res["dist"]) and res["footLast"] and all(res["open"]) and res["rows"] and all(res["points"]) and all(res["axis"]) \
        and all(res["next"]) and res["key"] and all(res["fehlt"]) and res["last"] and res["closed"] and all(res["people"]) and res["none"]
    report("Kompetenzen: Kurszeile, Verlauf im Dialog mit ‹ ›, gemeinsame Achse, Personenregister je Schuljahr", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_competency_heat_check(br, base):
    print("Kompetenzen: Verlauf als Heatmap (2.26):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'Jahr';
        delete NM.app.state.ui.compHistView;
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const s0 = c.students[0];
        document.querySelector(`[data-comp-person="${s0.id}"]`).click(); await wait();
        const dlg = () => document.querySelector('dialog.comp-hist-dialog');
        const seg = (v) => dlg().querySelector(`[data-hist-views] [data-seg="${v}"]`);
        // Standard Linien, Umschalter mit drei Knöpfen (Linien, Heatmap, Netz seit 2.27)
        out.start = [dlg().querySelectorAll('[data-hist-views] .seg').length === 3, seg('line').getAttribute('aria-pressed') === 'true', !dlg().querySelector('[data-comp-heat]')];
        seg('heat').focus(); seg('heat').click(); await wait(50);
        const heat = () => dlg().querySelector('[data-comp-heat]');
        out.switched = [!!dlg(), !!heat(), seg('heat').getAttribute('aria-pressed') === 'true', document.activeElement === seg('heat'), NM.app.state.ui.compHistView === 'heat', dlg().classList.contains('comp-hist-heat')];
        // Zellen gleich history: je Kompetenz und Test Zeichen/Prozent, sonst leer
        const hist = C.history(cat, c, NM.grades.halvesFor(c), s0.id);
        const slots = [...heat().querySelectorAll('thead th[data-heat-slot]')].map((th) => th.dataset.heatSlot);
        const keyOf = (p) => (p.course ? p.course.id + ':' : '') + p.testId;
        let same = true, empty = 0;
        for (const r of hist) {
          const tr = heat().querySelector(`tr[data-hist-komp="${r.entry.id}"]`);
          const tds = [...tr.querySelectorAll('td[data-heat-cell]')];
          if (tds.length !== slots.length) same = false;
          slots.forEach((k, i) => {
            const p = r.points.find((q) => keyOf(q) === k);
            const td = tds[i];
            if (!p) { if (!td.classList.contains('comp-heat-empty') || td.dataset.heatCell !== '') same = false; else empty++; }
            else if (td.dataset.heatCell !== p.stufe || td.querySelector('.comp-pct').textContent !== String(p.pct) || !td.querySelector('.stufe-mark')) same = false;
          });
          const st = tr.querySelector('[data-hist-total]');
          if (!st || st.dataset.histTotal !== r.total.stufe || tr.lastElementChild !== st) same = false;
        }
        out.cells = [heat().querySelectorAll('tbody tr').length === hist.length, same, empty > 0, slots.length === 2];
        const th0 = heat().querySelector('thead th[data-heat-slot]');
        out.head = [th0.querySelector('.comp-heat-date').textContent.length === 6, th0.title.includes(th0.querySelector('.comp-heat-name').textContent), !!heat().querySelector('tbody th.sticky-col[scope="row"]')];
        // Ansicht bleibt beim Blättern
        dlg().querySelector('[data-hist-next]').click(); await wait(50);
        out.keep = [!!heat(), seg('heat').getAttribute('aria-pressed') === 'true', dlg().querySelector('.comp-hist-pos').textContent === '2 / ' + c.students.length];
        // zurück auf Linien
        seg('line').click(); await wait(50);
        out.back = [!heat(), !!dlg().querySelector('.comp-line'), !dlg().classList.contains('comp-hist-heat')];
        seg('heat').click(); await wait(50);
        dlg().querySelector('.modal-actions .btn').click(); await wait();
        // Personenregister: Heatmap je Katalog, Stand je Schuljahr rechts
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${s0.personId}"]`).click(); await wait();
        const sec = document.querySelector('[data-people-comp]');
        const ph = C.personHistory(db, NM.people.entries(db, s0.personId));
        const t = sec.querySelector('[data-comp-heat]');
        out.people = [!!t, t && t.querySelectorAll('tbody tr').length === ph[0].rows.length, t && !!t.querySelector('tbody tr td:last-child[data-hist-year]'), sec.querySelector('[data-hist-views] [data-seg="heat"]').getAttribute('aria-pressed') === 'true'];
        sec.querySelector('[data-hist-views] [data-seg="line"]').click(); await wait(50);
        out.peopleLine = !sec.querySelector('[data-comp-heat]') && !!sec.querySelector('.comp-line');
        // Schuljahrestrennung und Nachschreibtermin (direkt erzeugt)
        const pt = (tid, y, pct, stufe, extra = {}) => Object.assign({ testId: tid, name: 'Test ' + tid, date: '2026-0' + tid + '-01', got: pct, max: 100, pct, stufe, yearId: y }, extra);
        const rows = [{ entry: { id: 'X1', name: 'Eins' }, points: [pt(1, 'a', 90, 'sicher'), pt(2, 'b', 40, 'noch', { makeup: true })] }, { entry: { id: 'X2', name: 'Zwei' }, points: [pt(2, 'b', 60, 'teilweise')] }];
        const el = NM.ui.compHeat(cat, rows, { slots: NM.ui.compSlots(rows, ['a', 'b']) });
        const cells = el.querySelectorAll('tbody tr:first-child td');
        out.direct = [el.querySelectorAll('thead .comp-heat-ybreak').length === 1, cells[1].classList.contains('comp-heat-ybreak'), cells[1].classList.contains('makeup-cell'), cells[1].title.includes('Nachschreibtermin'), el.querySelector('tbody tr:last-child td').classList.contains('comp-heat-empty')];
        sec.querySelector('[data-hist-views] [data-seg="heat"]').click(); await wait(50);
        out.nonull = !/null|undefined|NaN/.test(sec.textContent);
        NM.app.state.ui.compHistView = 'line'; NM.app.saveUi();
        return out; })()""")
    ok = bool(res) and all(res["start"]) and all(res["switched"]) and all(res["cells"]) and all(res["head"]) and all(res["keep"]) and all(res["back"]) \
        and all(res["people"]) and res["peopleLine"] and all(res["direct"]) and res["nonull"]
    report("Kompetenzen: Heatmap im Verlauf (Umschalter, Zellen = Rechnung, Blättern, Register, Schuljahrestrennung)", ok and not br.errors, str(res) + "; ".join(br.errors))
    # Schmal (390 px): nur die Tabelle scrollt, der Dialog nicht; hell und dunkel ohne Fehler
    res2 = {}
    for mode in ("light", "dark"):
        br.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        res2[mode] = br.eval("""(async () => {
            const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
            document.querySelector('[data-theme-mode="%s"]').click(); await wait(50);
            const c = NM.app.db().courses.find((x) => x.klasse === '8b');
            NM.app.state.ui.half[c.id] = 'Jahr';
            NM.app.state.ui.compHistView = 'heat';
            NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
            document.querySelector(`[data-comp-person="${c.students[0].id}"]`).click(); await wait();
            const d = document.querySelector('dialog.comp-hist-dialog');
            const w = d.querySelector('.table-wrap');
            const r = [!!d.querySelector('[data-comp-heat]'), d.scrollWidth <= d.clientWidth + 1, w.scrollWidth > w.clientWidth];
            delete NM.app.state.ui.compHistView;
            document.querySelector('[data-theme-mode="auto"]').click();
            return r; })()""" % mode)
    report("Kompetenzen: Heatmap bei 390 px hell und dunkel, nur die Tabelle scrollt", all(all(v or []) for v in res2.values()) and not br.errors, str(res2) + "; ".join(br.errors))


def run_competency_net_check(br, base):
    print("Kompetenzen: Verlauf als Netzdiagramm (2.27):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.call("Page.bringToFront")
    br.call("Emulation.setFocusEmulationEnabled", enabled=True)  # focus-Ereignisse auch ohne Fensterfokus
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'Jahr';
        delete NM.app.state.ui.compHistView;
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const s0 = c.students.find((s) => C.radarSeries(cat, c, s.id, NM.grades.halvesFor(c)).series.length) || c.students[0];
        const idx = c.students.indexOf(s0);
        document.querySelector(`[data-comp-person="${s0.id}"]`).click(); await wait();
        const dlg = () => document.querySelector('dialog.comp-hist-dialog');
        const seg = (v) => dlg().querySelector(`[data-hist-views] [data-seg="${v}"]`);
        out.three = !!seg('net') && seg('net').textContent === 'Netz';
        seg('net').click(); await wait(50);
        const radar = () => dlg().querySelector('[data-comp-radar]');
        const data = C.radarSeries(cat, c, s0.id, NM.grades.halvesFor(c));
        const cur = data.series[data.series.length - 1];
        const withVal = data.axes.filter((e) => cur.cells[e.id]).length;
        out.data = [data.series.length >= 1, withVal >= 3];
        const r = radar();
        out.net = [!!r, NM.app.state.ui.compHistView === 'net', seg('net').getAttribute('aria-pressed') === 'true',
          r.querySelectorAll('[data-radar-axis]').length === data.axes.length,
          r.querySelectorAll('polygon[data-radar-poly]').length === data.series.length,
          r.querySelectorAll('[data-radar-ring]').length === 3,
          r.querySelectorAll('.comp-radar-axis-missing').length === data.axes.length - withVal,
          r.querySelectorAll('[data-radar-legend] li').length === data.series.length,
          r.querySelectorAll('[data-radar-bereich]').length === new Set(data.axes.map((e) => e.bereich)).size];
        // Tabelle gleich den Werten (Spalten neu → alt)
        const cols = data.series.slice().reverse();
        let same = true;
        for (const e of data.axes) {
          const tds = [...r.querySelectorAll(`tr[data-radar-row="${e.id}"] td`)];
          cols.forEach((s, i) => { const v = s.cells[e.id]; if (String(tds[i].dataset.radarVal) !== (v ? String(v.pct) : '')) same = false; });
        }
        out.table = [same, r.querySelectorAll('tbody tr[data-radar-row]').length === data.axes.length];
        // Tastatur: Punkte fokussierbar, Tooltip beim Fokus
        const pts = [...r.querySelectorAll('[data-radar-pt][data-radar-age="0"]')];
        pts[0].focus(); await wait(30);
        const tip = r.querySelector('[data-radar-tip]');
        const v0 = cur.cells[pts[0].dataset.radarPt];
        out.keys = [pts.length === withVal, pts[0].getAttribute('tabindex') === '0', document.activeElement === pts[0], !tip.hidden, tip.textContent.includes(pts[0].dataset.radarPt) && tip.textContent.includes(v0.pct + ' %')];
        pts[0].blur(); await wait(30);
        out.tipHide = tip.hidden;
        // Ansicht bleibt beim Blättern, Dialog bleibt offen
        const nextBtn = dlg().querySelector(idx < c.students.length - 1 ? '[data-hist-next]' : '[data-hist-prev]');
        nextBtn.click(); await wait(50);
        out.keep = [!!dlg(), seg('net').getAttribute('aria-pressed') === 'true', !!(radar() || dlg().querySelector('[data-hist-empty]'))];
        dlg().querySelector('.modal-actions .btn').click(); await wait();
        // Hinweis unter drei Kompetenzen (direkt erzeugt)
        const cell = (pct) => ({ got: pct, max: 100, pct, stufe: C.stufeOf(cat, pct), few: false, tests: 1 });
        const axes = C.entries(cat).filter((e) => e.level === 'komp');
        const few = NM.ui.compRadar(cat, { axes, series: [{ half: 'HJ1', cells: { [axes[0].id]: cell(90), [axes[1].id]: cell(40) } }] });
        out.few = [!!few.querySelector('[data-radar-few]'), !few.querySelector('svg.comp-radar-svg'), !!few.querySelector('[data-radar-table]')];
        // Drei Halbjahre: Strichart je Alter, Polygon durch die Mitte bei fehlendem Wert
        const three = NM.ui.compRadar(cat, { axes, series: [0, 1, 2].map((k) => ({ half: 'H' + k, cells: Object.fromEntries(axes.slice(0, 4 + k).map((e) => [e.id, cell(50 + k * 10)])) })) });
        const polys = [...three.querySelectorAll('polygon[data-radar-poly]')];
        out.dash = [polys.length === 3, polys.map((p) => p.getAttribute('stroke-dasharray') || '').join('|') === '2 3|7 4|', three.querySelector('[data-radar-legend] li.current').textContent.includes('H2')];
        // Personenregister: Netz je Katalog
        NM.app.state.ui.compHistView = 'net';
        NM.app.select({ tab: 'people' }); await wait();
        document.querySelector(`[data-person="${s0.personId}"]`).click(); await wait();
        const sec = document.querySelector('[data-people-comp]');
        const pr = C.personRadar(db, NM.people.entries(db, s0.personId));
        const rr = sec.querySelector('[data-comp-radar]');
        out.people = [!!rr, rr && rr.querySelectorAll('polygon[data-radar-poly]').length === (pr[0].axes.filter((e) => pr[0].series.at(-1).cells[e.id]).length >= 3 ? pr[0].series.length : 0),
          sec.querySelector('[data-hist-views] [data-seg="net"]').getAttribute('aria-pressed') === 'true', !/null|undefined|NaN/.test(sec.textContent)];
        sec.querySelector('[data-hist-views] [data-seg="heat"]').click(); await wait(50);
        out.peopleBack = !!sec.querySelector('[data-comp-heat]') && !sec.querySelector('[data-comp-radar]');
        NM.app.state.ui.compHistView = 'line'; NM.app.saveUi();
        return out; })()""")
    ok = bool(res) and res["three"] and all(res["data"]) and all(res["net"]) and all(res["table"]) and all(res["keys"]) and res["tipHide"] \
        and all(res["keep"]) and all(res["few"]) and all(res["dash"]) and all(res["people"]) and res["peopleBack"]
    report("Kompetenzen: Netz im Verlauf (Achsen, Halbjahre, Ringe, Tabelle = Werte, Tastatur, Hinweis unter drei, Register)", ok and not br.errors, str(res) + "; ".join(br.errors))
    # Schmal (390 px) hell und dunkel: Dialog läuft nicht waagerecht über
    res2 = {}
    for mode in ("light", "dark"):
        br.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        res2[mode] = br.eval("""(async () => {
            const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
            document.querySelector('[data-theme-mode="%s"]').click(); await wait(50);
            const c = NM.app.db().courses.find((x) => x.klasse === '8b');
            NM.app.state.ui.half[c.id] = 'Jahr';
            NM.app.state.ui.compHistView = 'net';
            NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
            document.querySelector(`[data-comp-person="${c.students[0].id}"]`).click(); await wait();
            const d = document.querySelector('dialog.comp-hist-dialog');
            const svg = d.querySelector('svg.comp-radar-svg');
            const r = [!!d.querySelector('[data-comp-radar]'), d.scrollWidth <= d.clientWidth + 1, !svg || svg.getBoundingClientRect().width <= d.clientWidth];
            delete NM.app.state.ui.compHistView;
            document.querySelector('[data-theme-mode="auto"]').click();
            return r; })()""" % mode)
    report("Kompetenzen: Netz bei 390 px hell und dunkel ohne Überlauf", all(all(v or []) for v in res2.values()) and not br.errors, str(res2) + "; ".join(br.errors))


def run_competency_print_check(br, base):
    print("Kompetenzen: Kompetenzbogen, Moodle-Block, Hinweis im Förderplan (2.13):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const origPrint = window.print; window.print = () => {};
        try {
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'HJ1';
        for (const b of cat.bereiche) for (const k of b.kompetenzen) delete k.texte; // ohne Erklärtexte (Demo hat seit 2.25 die der Vorlage)
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const root = () => document.getElementById('print-root');
        const dlg = () => document.querySelector('dialog[open]');
        // Druckauswahl → Kompetenzbogen → eine Person
        document.querySelector('.view-head [data-print-menu]').click(); await wait();
        document.querySelector('[data-print="comp-sheet"]').click(); await wait();
        const s0 = c.students[0];
        const sel = dlg().querySelector('[data-comp-sheet-who]');
        out.dialog = [!!sel, sel.options.length > 1];
        sel.value = s0.id;
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        const sh = C.sheet(cat, c, ['HJ1'], s0.id);
        const page = root().querySelector('[data-p-comp-sheet]');
        const t = page ? page.textContent : '';
        out.sheet = [root().querySelectorAll('[data-p-comp-sheet]').length === 1, page && page.dataset.pCompSheet === s0.id,
          page && page.querySelectorAll('[data-p-comp-kann] tr').length === sh.kann.length, page && page.querySelectorAll('[data-p-comp-weiter] tr').length === sh.weiter.length,
          t.includes('Kompetenzbogen') && t.includes('Das kannst du schon') && t.includes('Daran arbeitest du weiter'), !t.includes('%') && !/Punkte/.test(t), t.includes('HJ1') || t.includes('1. HJ')];
        document.body.classList.remove('printing');
        // alle: eine Seite je Person mit Punkten
        const withData = c.students.filter((s) => s.active !== false && C.history(cat, c, ['HJ1'], s.id).length).length;
        NM.print.competencySheet(c, cat, ['HJ1']);
        out.all = root().querySelectorAll('[data-p-comp-sheet]').length === withData && withData > 0;
        document.body.classList.remove('printing');
        // Moodle-Rückmeldung mit Block „Kompetenzen in diesem Test“
        const a = c.assessments.find((x) => C.testHasCompetencies(x) && x.half === 'HJ1');
        const sm = c.students.find((s) => C.testCompetencies(cat, c, a, s.id).length);
        NM.print.moodle(c, a, { sid: sm.id, withComp: true });
        const blk = root().querySelector('[data-p-comp-test]');
        const tc = C.testCompetencies(cat, c, a, sm.id);
        out.moodle = [!!blk, blk && blk.querySelectorAll('tr').length === tc.length, blk && blk.textContent.includes(tc[0].entry.name) && blk.textContent.includes(`${NM.util.fmtScore(tc[0].got)} / ${NM.util.fmtScore(tc[0].max)}`)];
        document.body.classList.remove('printing');
        NM.print.moodle(c, a, { sid: sm.id });
        out.moodleOff = !root().querySelector('[data-p-comp-test]');
        document.body.classList.remove('printing');
        // Förderplan: Hinweis „noch nicht“ im Dialog, Übernehmen hängt eine Zeile an
        const y = NM.app.currentYear().id;
        const sg = c.students.find((s) => C.openGaps(db, NM.people.entries(db, s.personId), y).length);
        out.hasGap = !!sg;
        if (sg) {
          const gaps = C.openGaps(db, NM.people.entries(db, sg.personId), y);
          NM.app.select({ tab: 'people' }); await wait();
          document.querySelector(`[data-person="${sg.personId}"]`).click(); await wait();
          const btn = document.querySelector('[data-fp-new], [data-fp-continue]');
          btn.click(); await wait();
          const box = dlg().querySelector('[data-fp-gaps]');
          const ziele = dlg().querySelector('[data-fp-text="ziele"]');
          const before = ziele.value;
          const b0 = box && box.querySelector('[data-fp-gap]');
          out.gapBox = [!!box, box && box.querySelectorAll('[data-fp-gap]').length === gaps.length, box && box.querySelector('summary').textContent.includes(gaps.length + ' × noch nicht')];
          if (b0) { b0.click(); await wait(50); }
          out.take = [!!b0 && ziele.value.endsWith(gaps[0].entry.name + ' (' + gaps[0].fach + ')'), !!b0 && b0.disabled, ziele.value.startsWith(before.replace(/\\s+$/, ''))];
          dlg().querySelector('.modal-actions .btn').click(); await wait();
          out.notSaved = !NM.people.foerderplaene(db.people.find((p) => p.id === sg.personId)).some((f) => (f.ziele || '').endsWith(gaps[0].entry.name + ' (' + gaps[0].fach + ')'));
        }
        } finally { window.print = origPrint; document.body.classList.remove('printing'); }
        return out; })()""")
    ok = bool(res) and all(res["dialog"]) and all(res["sheet"]) and res["all"] and all(res["moodle"]) and res["moodleOff"] \
        and res["hasGap"] and all(res.get("gapBox", [False])) and all(res.get("take", [False])) and res.get("notSaved")
    report("Kompetenzen: Kompetenzbogen aus der Druckauswahl, Block in der Moodle-Rückmeldung, Förderplan-Hinweis zum Übernehmen", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_comp_sheet_net_check(br, base):
    print("Kompetenzen: Netz auf dem Kompetenzbogen (2.28):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const origPrint = window.print; window.print = () => {};
        try {
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'HJ1';
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        const root = () => document.getElementById('print-root');
        const dlg = () => document.querySelector('dialog[open]');
        const s0 = c.students.find((s) => { const d = C.sheetRadar(db, c, cat, ['HJ1'], s.id); return d && d.axes.filter((e) => d.series.at(-1).cells[e.id]).length >= 3; });
        const open = async () => { document.querySelector('.view-head [data-print-menu]').click(); await wait(); document.querySelector('[data-print="comp-sheet"]').click(); await wait(); };
        // Haken standardmäßig aus: kein Netz, keine Kennungen
        await open();
        const box = dlg().querySelector('[data-comp-sheet-net]');
        out.box = [!!box, box && !box.checked];
        dlg().querySelector('[data-comp-sheet-who]').value = s0.id;
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        out.off = [!!root().querySelector('[data-p-comp-sheet]'), !root().querySelector('[data-p-comp-net]'), !root().querySelector('.p-comp-id')];
        document.body.classList.remove('printing');
        // mit Haken: Netz unter dem Kopf, Ringe „teilweise“ und „sicher“, keine Prozent, Kennungen in den Zeilen
        await open();
        dlg().querySelector('[data-comp-sheet-who]').value = s0.id;
        dlg().querySelector('[data-comp-sheet-net]').checked = true;
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        const page = root().querySelector('[data-p-comp-sheet]');
        const net = page.querySelector('[data-p-comp-net]');
        const d0 = C.sheetRadar(db, c, cat, ['HJ1'], s0.id);
        const rings = [...net.querySelectorAll('.comp-radar-ringlabel')].map((t) => t.textContent);
        const sh = C.sheet(cat, c, ['HJ1'], s0.id);
        out.on = [!!net, net && net.previousElementSibling && net.previousElementSibling.matches('.p-head'),
          net.querySelectorAll('[data-radar-axis]').length === d0.axes.length, net.querySelectorAll('polygon[data-radar-poly]').length === d0.series.length,
          rings.join() === 'teilweise,sicher', !/%/.test(page.textContent), !net.querySelector('[tabindex], [data-radar-table], [data-radar-tip]'),
          page.querySelectorAll('.p-comp-id').length === sh.kann.length + sh.weiter.length, getComputedStyle(net).breakInside === 'avoid' || getComputedStyle(net).pageBreakInside === 'avoid'];
        const svg = net.querySelector('svg');
        root().style.display = 'block';
        out.size = Math.abs(svg.getBoundingClientRect().height - 7 * 96 / 2.54) < 3;
        root().style.display = '';
        document.body.classList.remove('printing');
        // zwei Zeiträume: aktueller durchgezogen und gefüllt, davor gestrichelt, Legende „(jetzt)“
        const axes = C.entries(cat).filter((e) => e.level === 'komp');
        const cell = (pct) => ({ got: pct, max: 100, pct, stufe: C.stufeOf(cat, pct), few: false, tests: 1 });
        const el = NM.ui.compRadar(cat, { axes, series: [{ label: 'HJ2 25/26', cells: Object.fromEntries(axes.slice(0, 5).map((e) => [e.id, cell(40)])) }, { label: 'HJ1 26/27', cells: Object.fromEntries(axes.map((e) => [e.id, cell(70)])) }] }, { label: (x) => x.label, print: true });
        const polys = [...el.querySelectorAll('polygon[data-radar-poly]')];
        out.two = [polys.length === 2, polys[0].getAttribute('stroke-dasharray') === '7 4', !polys[1].getAttribute('stroke-dasharray'), el.querySelector('li.current').textContent.includes('HJ1 26/27 (jetzt)'), el.querySelectorAll('circle.comp-radar-dot').length === axes.length + 5];
        out.few = NM.ui.compRadar(cat, { axes, series: [{ label: 'x', cells: { [axes[0].id]: cell(50) } }] }, { print: true }) === null;
        // alle: ein Netz je Seite (wo genug Kompetenzen)
        NM.print.competencySheet(c, cat, ['HJ1'], { net: true });
        const pages = [...root().querySelectorAll('[data-p-comp-sheet]')];
        out.all = pages.length > 1 && pages.every((p) => p.querySelectorAll('[data-p-comp-net]').length <= 1) && pages.some((p) => p.querySelector('[data-p-comp-net]'));
        out.nonull = !/null|undefined|NaN/.test(root().textContent);
        } finally { window.print = origPrint; document.body.classList.remove('printing'); }
        return out; })()""")
    ok = bool(res) and all(res["box"]) and all(res["off"]) and all(res["on"]) and res["size"] and all(res["two"]) and res["few"] and res["all"] and res["nonull"]
    report("Kompetenzen: Kompetenzbogen mit Netz (Haken aus/an, Ringe ohne Prozent, Kennungen, 7 cm, zwei Zeiträume in Schwarz-Weiß, unter drei kein Netz)", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_comp_texts_check(br, base):
    print("Kompetenzen: Erklärtexte im Katalog, auf dem Kompetenzbogen, in der Moodle-Rückmeldung und im Förderplan (2.24):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const origPrint = window.print; window.print = () => {};
        try {
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.forCourse(db, c);
        NM.app.state.ui.half[c.id] = 'HJ1';
        for (const b of cat.bereiche) for (const k of b.kompetenzen) delete k.texte; // ohne Erklärtexte (Demo hat seit 2.25 die der Vorlage)
        const root = () => document.getElementById('print-root');
        const dlg = () => document.querySelector('dialog[open]');
        // Person mit einer Kompetenz unter „sicher“ und einer Moodle-Rückmeldung
        const sw = c.students.find((s) => C.sheet(cat, c, ['HJ1'], s.id).weiter.length);
        const x = C.sheet(cat, c, ['HJ1'], sw.id).weiter[0];
        const id = x.entry.id;
        // Katalogdialog: Zeile „Texte für den Kompetenzbogen“, eingeklappt, Zähler „noch keine“
        NM.app.select({ tab: 'settings' }); await wait();
        document.querySelector(`[data-comp-catalog="${cat.id}"] .icon-btn`).click(); await wait();
        const det = () => dlg().querySelector(`[data-comp-texts="${id}"]`);
        out.rows = [dlg().querySelectorAll('[data-comp-texts]').length === C.entries(cat).length, // seit 2.42 auch an Teilen !det().open, det().querySelector('[data-comp-texts-count]').textContent === 'noch keine',
          det().querySelectorAll('textarea[data-comp-text]').length === 4];
        det().querySelector('summary').click(); await wait(50);
        const v0 = cat.version;
        const set = async (key, val) => { const ta = det().querySelector(`[data-comp-text="${key}"]`); ta.value = val; ta.dispatchEvent(new Event('input')); ta.dispatchEvent(new Event('change')); await wait(50); };
        await set('worum', 'Du erklärst, warum etwas stimmt.');
        await set(x.stufe, 'Schreibe zu jedem Schritt einen Satz mit „weil“.');
        await set('sicher', 'Ich kann meine Schritte begründen.');
        out.saved = [C.texteOf(cat, id).worum === 'Du erklärst, warum etwas stimmt.', C.texteOf(cat, id)[x.stufe].includes('„weil“'), det().querySelector('[data-comp-texts-count]').textContent === '3 von 4', cat.version > v0];
        // Neuzeichnen (+ Kompetenz) lässt die Texte offen
        dlg().querySelector('[data-comp-add]').click(); await wait();
        out.keepOpen = det() && det().open;
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        // Kompetenzbogen mit Texten über den Druckdialog
        NM.app.select({ courseId: c.id, tab: 'competencies' }); await wait();
        document.querySelector('.view-head [data-print-menu]').click(); await wait();
        document.querySelector('[data-print="comp-sheet"]').click(); await wait();
        const cb = dlg().querySelector('[data-comp-sheet-texts]');
        out.check = !!cb && cb.checked;
        dlg().querySelector('[data-comp-sheet-who]').value = sw.id;
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        const page = root().querySelector('[data-p-comp-sheet]');
        const item = page && page.querySelector(`[data-p-comp-weiter] [data-p-comp-item="${id}"]`);
        const last = C.lastTasks(cat, c, ['HJ1'], sw.id).get(id);
        out.sheet = [!!item, item && item.querySelector('[data-p-comp-worum]').textContent === 'Darum geht’s: Du erklärst, warum etwas stimmt.',
          item && item.querySelector('[data-p-comp-next]').textContent.startsWith('So kommst du weiter: Schreibe'),
          item && item.querySelector('[data-p-comp-tasks]').textContent.includes(last.tasks.join(', ')),
          page.querySelectorAll('[data-p-comp-weiter] [data-p-comp-item]').length === C.sheet(cat, c, ['HJ1'], sw.id).weiter.length,
          !page.textContent.includes('%'), !page.textContent.includes('null')];
        document.body.classList.remove('printing');
        // ohne Haken: Tabelle wie bisher
        NM.print.competencySheet(c, cat, ['HJ1'], { sid: sw.id, texts: false });
        out.off = !root().querySelector('[data-p-comp-item]') && !root().querySelector('[data-p-comp-tip]') && root().querySelectorAll('[data-p-comp-weiter] tr').length > 0;
        document.body.classList.remove('printing');
        // Moodle-Rückmeldung: Text zur erreichten Stufe unter dem Namen
        const a = c.assessments.find((t) => C.testCompetencies(cat, c, t, sw.id).some((r) => r.entry.id === id));
        if (a) {
          const r = C.testCompetencies(cat, c, a, sw.id).find((r) => r.entry.id === id);
          NM.print.moodle(c, a, { sid: sw.id, withComp: true });
          const tip = [...root().querySelectorAll('[data-p-comp-test] [data-p-comp-tip]')].map((e) => e.textContent);
          const want = C.texteOf(cat, id)[r.stufe];
          out.moodle = want ? tip.includes(want) : tip.length === 0;
          document.body.classList.remove('printing');
        } else out.moodle = true;
        // Förderplan: Zeile mit dem Text zu „noch nicht“
        const y = NM.app.currentYear().id;
        const sg = c.students.find((s) => C.openGaps(db, NM.people.entries(db, s.personId), y).length);
        if (sg) {
          const g = C.openGaps(db, NM.people.entries(db, sg.personId), y)[0];
          C.setText(g.cat, g.entry.id, 'noch', 'Fang mit den Beispielen im Heft an.');
          NM.app.select({ tab: 'people' }); await wait();
          document.querySelector(`[data-person="${sg.personId}"]`).click(); await wait();
          document.querySelector('[data-fp-new], [data-fp-continue]').click(); await wait();
          dlg().querySelector('[data-fp-gap]').click(); await wait(50);
          out.fp = dlg().querySelector('[data-fp-text="ziele"]').value.endsWith(g.entry.name + ' (' + g.fach + '): Fang mit den Beispielen im Heft an.');
          dlg().querySelector('.modal-actions .btn').click(); await wait();
        } else out.fp = false;
        } finally { window.print = origPrint; document.body.classList.remove('printing'); }
        return out; })()""")
    ok = bool(res) and all(res["rows"]) and all(res["saved"]) and res["keepOpen"] and res["check"] and all(res["sheet"]) and res["off"] and res["moodle"] and res["fp"]
    report("Kompetenzen: Erklärtexte bearbeiten, Bogen mit „Darum geht’s“, „So kommst du weiter“ und Aufgaben, ohne Haken wie bisher, Moodle-Text, Förderplan", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_comp_sheet_teile_check(br, base):
    print("Kompetenzen: Teile auf dem Kompetenzbogen und Texte der Teile im Katalogdialog (2.42):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), out = {}, C = NM.competencies;
        const origPrint = window.print; window.print = () => {};
        try {
        const c = db.courses.find((x) => x.klasse === '8b');
        const cat = C.addFromTemplate(db, 'mathe-sek1');
        c.catalogId = cat.id;
        NM.app.state.ui.half[c.id] = 'HJ2';
        const sid = c.students[0].id;
        const T = (id, max, k) => ({ id, name: id, max, competencies: [k] });
        const tasks = [T('a1', 2, 'M-L1.1'), T('a2', 2, 'M-L1.1'), T('b1', 2, 'M-L1.2'), T('b2', 2, 'M-L1.2'), T('c1', 2, 'M-L1.3'), T('c2', 2, 'M-L1.3'),
          T('d1', 2, 'M-L1.4'), T('d2', 2, 'M-L1.4'), T('g1', 6, 'M-L2.1'), T('g2', 6, 'M-L2.1'), T('g3', 6, 'M-L2.1'), T('f1', 2, 'M-L2.2'), T('f2', 2, 'M-L2.2')];
        c.assessments.push({ id: 'tt1', kind: 'test', half: 'HJ2', cat: 'other', name: 'Teiletest', date: '2027-05-01', weight: 1, ungraded: true,
          test: { tasks, results: { [sid]: { scores: { a1: 0, a2: 0, b1: 1, b2: 1, c1: 1, c2: 0, d1: 1, d2: 0, g1: 6, g2: 6, g3: 6, f1: 1, f2: 1 } } } } });
        const root = () => document.getElementById('print-root');
        const dlg = () => document.querySelector('dialog[open]');
        const sh = C.sheet(cat, c, ['HJ2'], sid);
        const ids = sh.weiter.map((x) => x.entry.id);
        out.data = [ids.join() === 'M-L1,M-L1.1,M-L1.3,M-L1.4,M-L2.2', sh.kann.map((x) => x.entry.id).join() === 'M-L2'];
        // Katalogdialog: Teile haben die Zeile „Texte für den Kompetenzbogen“ mit drei gesetzten Texten
        NM.app.select({ tab: 'settings' }); await wait();
        document.querySelector(`[data-comp-catalog="${cat.id}"] .icon-btn`).click(); await wait();
        const det = dlg().querySelector('[data-comp-texts="M-L1.1"]');
        out.editor = [!!det, det && det.querySelector('[data-comp-texts-count]').textContent === '3 von 4', det && det.querySelectorAll('textarea[data-comp-text]').length === 4,
          det && det.querySelector('[data-comp-text="worum"]').value === C.texteOf(cat, 'M-L1.1').worum];
        det.querySelector('summary').click(); await wait(50);
        const ta = det.querySelector('[data-comp-text="sicher"]'); ta.value = 'Ich kann das.'; ta.dispatchEvent(new Event('input')); ta.dispatchEvent(new Event('change')); await wait(50);
        out.editSaved = C.texteOf(cat, 'M-L1.1').sicher === 'Ich kann das.';
        [...dlg().querySelectorAll('.modal-actions .btn')].pop().click(); await wait();
        // Bogen mit Texten
        NM.print.competencySheet(c, cat, ['HJ2'], { sid, texts: true });
        const page = root().querySelector('[data-p-comp-sheet]');
        const weiter = page.querySelector('[data-p-comp-weiter]');
        const item = (id) => weiter.querySelector(`[data-p-comp-item="${id}"]`);
        out.order = [[...weiter.querySelectorAll('[data-p-comp-item]')].map((e) => e.getAttribute('data-p-comp-item')).join() === ids.join(),
          page.querySelector('[data-p-comp-kann]').textContent.includes('Größen und Messen'), !page.querySelector('[data-p-comp-kann]').textContent.includes('Umfang')];
        const t1 = item('M-L1.1'), t2 = item('M-L2.2');
        out.teil = [t1.classList.contains('p-comp-item-teil'), !t1.querySelector('[data-p-comp-worum]'), t1.querySelector('[data-p-comp-next]').textContent === 'So kommst du weiter: ' + C.texteOf(cat, 'M-L1.1').noch,
          t1.querySelector('.p-comp-item-name').textContent === 'Natürliche Zahlen und Grundrechenarten', t1.querySelector('[data-p-comp-tasks]').textContent === 'Im Test Teiletest: Aufgaben a1, a2',
          t2.querySelector('.p-comp-item-name').textContent === 'Größen und Messen – Umfang und Flächeninhalt', t2.querySelector('[data-p-comp-tasks]').textContent === 'Im Test Teiletest: Aufgaben f1, f2',
          t2.querySelector('[data-p-comp-next]').textContent.includes(C.texteOf(cat, 'M-L2.2').teilweise), !!item('M-L1').querySelector('[data-p-comp-worum]'), !item('M-L1.2'), !item('M-L2.3')];
        out.nobreak = ['breakInside', 'pageBreakInside'].some((k) => getComputedStyle(t1)[k] === 'avoid');
        out.noPct = [[...page.querySelectorAll('.p-comp-item-head')].every((e) => !e.textContent.includes('%')) && !page.querySelector('.p-mr-pts'), !/null|undefined|NaN/.test(page.textContent), page.textContent.slice(0, 0)];
        document.body.classList.remove('printing');
        // ohne Haken: Tabelle mit denselben Einträgen, ohne Text
        NM.print.competencySheet(c, cat, ['HJ2'], { sid, texts: false });
        const rows = [...root().querySelectorAll('[data-p-comp-weiter] tr')];
        out.off = [!root().querySelector('[data-p-comp-item]'), rows.length === ids.length, rows.some((r) => r.textContent.includes('Größen und Messen – Umfang und Flächeninhalt')), !root().textContent.includes('So kommst du weiter')];
        document.body.classList.remove('printing');
        // Teile ohne Text: nur Zeichen und Name (Leitidee mit Text hält den Blockaufbau)
        for (const b of cat.bereiche) for (const k of b.kompetenzen) for (const t of k.teil || []) delete t.texte;
        NM.print.competencySheet(c, cat, ['HJ2'], { sid, texts: true });
        const w2 = root().querySelector('[data-p-comp-weiter]');
        out.noText = [!!w2.querySelector('[data-p-comp-weiter] tr, [data-p-comp-item="M-L1.1"]') || !!w2.querySelector('[data-p-comp-item="M-L1.1"]') || w2.querySelectorAll('tr').length === ids.length, !w2.querySelector('[data-p-comp-item="M-L1.1"] [data-p-comp-next]'), !w2.querySelector('[data-p-comp-item="M-L1.1"] [data-p-comp-worum]')];
        document.body.classList.remove('printing');
        } finally { window.print = origPrint; document.body.classList.remove('printing'); }
        return out; })()""")
    ok = bool(res) and all(res["data"]) and all(res["editor"]) and res["editSaved"] and all(res["order"]) and all(res["teil"]) and res["nobreak"] and all(res["noPct"][:2]) and all(res["off"]) and all(res["noText"])
    report("Kompetenzen: Teile auf dem Bogen (höchstens 3, schwächste zuerst, Leitidee – Teil bei sicherer Leitidee, Stufentext ohne „Darum geht’s“, Aufgaben je Teil, ohne Haken Tabelle) und Texte der Teile im Katalogdialog", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_scripto_check(br, base):
    print("OrdoScripto (IDs, Import-CSV, Trennblätter mit QR-Code, zxing-cpp):")
    # 1. Modulmatrizen aus der App: mehrere Inhalte, Versionen 1–10, alle Masken
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    faelle = br.eval("""(() => {
        const out = [];
        const texts = ['S-7F3K9Q', 'ORDO|T-2026-01', 'ORDO|T-2026-0142|S-7F3K9Q', 'ORDO|T-2027-8999|S-ZZ2345', 'Ä ö ü ß – € UTF-8', 'x'.repeat(150)];
        for (const t of texts) for (let v = 1; v <= 10; v++) for (let m = 0; m < 8; m++) {
            if (NM.qr.byteCapacity(v) < new TextEncoder().encode(t).length) continue;
            const q = NM.qr.encode(t, { minVersion: v, mask: m });
            out.push({ t, v: q.version, m: q.mask, mod: q.modules });
        }
        return out; })()""")
    gelesen, fehler = qr_lesen("matrizen", json.dumps([f["mod"] for f in faelle]).encode(), ".json")
    falsch = [f"V{f['v']} M{f['m']} {f['t'][:20]!r} → {g!r}" for f, g in zip(faelle, gelesen or [])  if g != f["t"]]
    versionen = sorted({f["v"] for f in faelle})
    report(f"zxing-cpp liest {len(faelle)} Codes exakt (Versionen {versionen[0]}–{versionen[-1]}, alle 8 Masken, UTF-8)",
           gelesen is not None and len(gelesen) == len(faelle) and not falsch and versionen == list(range(1, 11)),
           fehler or "; ".join(falsch[:5]))

    # 2. Oberfläche: vorbereiten (Einstufung erfragen), Karte, Import-CSV, Druckauswahl
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db(), c = db.courses[0], S = NM.scripto, M = NM.model;
        const out = {};
        M.setCourseEinstufung(c, 'U');
        const ka = c.assessments.find((x) => x.kind === 'test' && x.name === 'KA 1 – Terme');
        NM.app.state.ui.half[c.id] = ka.half; NM.app.state.ui.testId[c.id] = ka.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const menuHas = async (id) => { document.querySelector('[data-print-menu]').click(); await wait();
            const has = !!document.querySelector('dialog [data-print="' + id + '"]');
            [...document.querySelectorAll('dialog button')].find((b) => b.textContent === 'Abbrechen').click(); await wait(); return has; };
        out.before = [!!document.querySelector('[data-scripto-prepare]'), !document.querySelector('[data-scripto-card]'), await menuHas('scripto')];
        // Vorbereiten ohne Rückfrage (die Einstufung geht unverändert in die CSV)
        document.querySelector('[data-scripto-prepare]').click(); await wait(300);
        out.noAsk = !document.querySelector('dialog[open]');
        const d = ka.test.scripto;
        const act = M.activeStudents(c);
        out.prepared = [out.noAsk, S.TEST_ID.test(d.testId), act.every((s) => S.STUDENT_ID.test(d.ids[s.id])), new Set(Object.values(d.ids)).size === act.length,
            !!document.querySelector('[data-scripto-card]'), !document.querySelector('[data-scripto-prepare]'), (document.querySelector('[data-scripto-id]') || {}).textContent === d.testId, await menuHas('scripto')];
        // Import-CSV
        const dl = []; const origDl = NM.util.download; NM.util.download = (n, t) => dl.push([n, t]);
        document.querySelector('[data-scripto-csv]').click(); await wait();
        NM.util.download = origDl;
        const lines = dl.length ? dl[0][1].split('\\n') : [];
        out.csv = [dl.length, dl[0] && dl[0][0] === d.testId + '_import.csv', lines[0], lines.length - 2 === act.length, lines.slice(1, -1).every((l) => l.split(';').length === 3 && l.endsWith(';U')),
            !c.students.some((s) => dl[0][1].includes(s.last) || dl[0][1].includes(s.first))];
        // Druckauswahl → Trennblätter für alle
        document.querySelector('[data-print-menu]').click(); await wait();
        document.querySelector('dialog [data-print="scripto"]').click(); await wait();
        out.whoKa = document.querySelector('dialog [data-scripto-who]').value;
        document.querySelector('dialog .btn-primary').click(); await wait(300);
        const sheets = [...document.querySelectorAll('#print-root [data-scripto-sheet]')];
        out.sheets = [sheets.length === act.length, sheets.map((x) => x.dataset.scriptoSheet).join() === act.map((s) => d.ids[s.id]).join(),
            sheets[0].textContent.includes(act[0].first + ' ' + act[0].last), sheets[0].textContent.includes(M.courseTitle(c)), sheets[0].textContent.includes(d.testId + ' · ' + d.ids[act[0].id]),
            sheets[0].textContent.includes('Trennblatt – vor die Arbeit des Schülers legen'), !!sheets[0].querySelector('.p-sc-qr svg'), document.body.classList.contains('printing')];
        out.expected = act.map((s) => S.qrText(d.testId, d.ids[s.id]));
        return out; })()""")
    report("Vorbereiten: ohne Rückfrage, Test-ID, eine ID je Person, Karte, Druckauswahl",
           res["before"] == [True, True, False] and res["prepared"] == [True, True, True, True, True, True, True, True], str({k: res[k] for k in ("before", "prepared")}))
    report("Import-CSV: Dateiname, Kopfzeile, eine Zeile je Person, drei Spalten, Einstufung U, keine Namen",
           res["csv"] == [1, True, "test_id;schueler_id;kurs", True, True, True], str(res["csv"]))
    report("Trennblätter: je Person eine Seite in Listenreihenfolge, Name, Klasse, IDs, Hinweis, QR-Code",
           res["whoKa"] == "all" and all(res["sheets"]), str(res["sheets"]) + " " + res["whoKa"])
    # Trennblätter als PDF (wie „Als PDF speichern“) mit 300 dpi rastern und mit zxing-cpp lesen
    pdf = br.call("Page.printToPDF", preferCSSPageSize=True, printBackground=True).get("result", {}).get("data")
    seiten, fehler = qr_lesen("pdf", base64.b64decode(pdf or ""), ".pdf")
    erwartet = [[t] for t in res["expected"]]
    report(f"PDF der Trennblätter: {len(res['expected'])} Seiten, jeder QR-Code liest sich exakt als ORDO|Test-ID|Schüler-ID",
           seiten == erwartet, fehler or f"{(seiten or [])[:3]} … erwartet {erwartet[:3]}")

    # 3. Nachschreibtermin, neue Person, Kursdialog
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        window.dispatchEvent(new Event('afterprint'));
        const db = NM.app.db(), c = db.courses[0], S = NM.scripto, G = NM.grades, M = NM.model;
        const out = {};
        const ka = c.assessments.find((x) => x.kind === 'test' && x.name === 'KA 1 – Terme');
        const d = ka.test.scripto, before = JSON.stringify(d.ids), seq = db.settings.scriptoSeq;
        const ns = G.makeupsOf(c, ka)[0];
        NM.app.state.ui.testId[c.id] = ns.id; NM.app.rerender(); await wait();
        out.makeupCard = [(document.querySelector('[data-scripto-id]') || {}).textContent === d.testId, !document.querySelector('[data-scripto-prepare]'), !ns.test.scripto];
        document.querySelector('[data-print-menu]').click(); await wait();
        document.querySelector('dialog [data-print="scripto"]').click(); await wait();
        out.whoNs = document.querySelector('dialog [data-scripto-who]').value;
        document.querySelector('dialog .btn-primary').click(); await wait(300);
        const want = S.makeupStudents(c, ns).map((s) => d.ids[s.id]);
        out.nsSheets = [want.length > 0, [...document.querySelectorAll('#print-root [data-scripto-sheet]')].map((x) => x.dataset.scriptoSheet).join() === want.join(),
            document.querySelector('#print-root').textContent.includes('Nachschreibtermin')];
        window.dispatchEvent(new Event('afterprint'));
        // neuer Nachschreibtermin: kopiert keine IDs, nutzt die der Arbeit
        const ns2 = M.newMakeup(c, ka);
        out.copy = ns2.test.scripto === undefined && S.dataOf(c, ns2) === d;
        // neue Person: Knopf „+ IDs“, vergebene bleiben
        c.students.push({ id: 'neu-scripto', last: 'Neumann', first: 'Nele', active: true });
        NM.app.commit(); await wait();
        const add = document.querySelector('[data-scripto-add]');
        out.addBtn = !!add && add.textContent.includes('1 neue Person');
        add.click(); await wait();
        const old = JSON.parse(before);
        out.added = [S.STUDENT_ID.test(d.ids['neu-scripto'] || ''), Object.keys(old).every((k) => old[k] === d.ids[k]), !document.querySelector('[data-scripto-add]'), db.settings.scriptoSeq === seq, d.testId === ka.test.scripto.testId];
        // anderer Test: neue Test-ID, andere Pseudonyme
        const other = c.assessments.find((x) => x.kind === 'test' && x !== ka && !G.isMakeup(c, x));
        const r = S.prepare(db, c, other);
        out.other = [r.data.testId !== d.testId, S.nextSeq(db) === seq + 2, Object.keys(r.data.ids).every((k) => r.data.ids[k] !== d.ids[k])];
        // Kurs & Schüler: Kurs auf E (keine Abweichungen → ohne Rückfrage), eine Person E1, dann Kurs E2 mit Rückfrage
        NM.app.select({ tab: 'course' }); await wait();
        const sel = () => document.querySelector('[data-einstufung]');
        out.courseField = !!sel() && sel().value === 'U' && sel().options.length === 5;
        sel().value = 'E'; sel().dispatchEvent(new Event('change')); await wait();
        out.courseSet = c.einstufung === 'E' && !document.querySelector('dialog[open]') && S.importCsv(c, ka).text.trim().split('\\n').slice(1).every((l) => l.endsWith(';E'));
        const p = M.activeStudents(c)[2];
        const ps = () => document.querySelector('[data-student-einstufung="' + p.id + '"]');
        out.studentField = ps().value === 'E' && !ps().classList.contains('level-own');
        ps().value = 'G'; ps().dispatchEvent(new Event('change')); await wait();
        const line = () => S.importCsv(c, ka).text.split('\\n').find((l) => l.includes(d.ids[p.id]));
        out.studentSet = p.einstufung === 'G' && ps().classList.contains('level-own') && line().endsWith(';G') && M.activeStudents(c).filter((x) => x.einstufung).length === 1;
        sel().value = 'E2'; sel().dispatchEvent(new Event('change')); await wait();
        out.ask = !!document.querySelector('dialog[open]') && document.querySelector('dialog[open]').textContent.includes(p.last);
        [...document.querySelectorAll('dialog button')].find((b) => b.textContent === 'Abweichungen behalten').click(); await wait();
        out.kept = c.einstufung === 'E2' && p.einstufung === 'G' && line().endsWith(';G') && S.kursFor(c, ka, M.activeStudents(c)[0]) === 'E2';
        sel().value = 'E1'; sel().dispatchEvent(new Event('change')); await wait();
        [...document.querySelectorAll('dialog button')].find((b) => b.textContent === 'Für alle setzen').click(); await wait();
        out.all = c.einstufung === 'E1' && p.einstufung === undefined && ps().value === 'E1' && line().endsWith(';E1');
        // Oberstufe: Auswahl undifferenziert, Grundkurs, Leistungskurs (der alte Wert E1 bleibt sichtbar)
        const jg = c.jahrgang; c.jahrgang = 12; NM.app.commit(); await wait();
        const opts = (el) => [...el.options].map((o) => o.value).join(',');
        out.mssOpts = [opts(sel()), opts(ps())];
        sel().value = 'LK'; sel().dispatchEvent(new Event('change')); await wait();
        ps().value = 'GK'; ps().dispatchEvent(new Event('change')); await wait();
        out.mss = c.einstufung === 'LK' && p.einstufung === 'GK' && opts(sel()) === 'U,GK,LK' && line().endsWith(';GK') && S.kursFor(c, ka, M.activeStudents(c)[0]) === 'LK';
        M.setCourseEinstufung(c, 'E1'); c.jahrgang = jg; NM.app.commit(); await wait();
        out.check = M.check(db).filter((x) => x.level === 'fehler').length;
        NM.app.state.dirty = false;
        return out; })()""")
    report("Nachschreibtermin: gleiche Test-ID und IDs, vorausgewählt „nur Nachschreibende“, keine Kopie",
           all(res["makeupCard"]) and res["whoNs"] == "makeup" and all(res["nsSheets"]) and res["copy"], str(res))
    report("Neue Person: „+ IDs“ ergänzt, vergebene IDs bleiben; anderer Test bekommt neue Test-ID und Pseudonyme",
           res["addBtn"] and all(res["added"]) and all(res["other"]), str(res))
    report("Einstufung: Kurs (5 Stufen) für alle, je Person abweichend, Rückfrage behalten/für alle; CSV mit der Einstufung je Person; MSS mit GK/LK",
           res["courseField"] and res["courseSet"] and res["studentField"] and res["studentSet"] and res["ask"] and res["kept"] and res["all"]
           and res["mssOpts"] == ["U,E1,GK,LK", "U,E1,GK,LK"] and res["mss"]
           and res["check"] == 0 and not br.errors, str(res) + " " + "; ".join(br.errors))


def run_unreachable_check(br, base):
    print("Notenschlüssel: Warnung bei zu wenig Punkten:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0];
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const half = NM.app.currentHalf(c);
        const a = NM.model.newTest(c, half, db.settings);
        a.test.tasks = [{ id: 'a1', name: 'A1', max: 18 }]; a.test.precision = 1; a.test.limit = 50;
        c.assessments.push(a); NM.app.state.ui.testId[c.id] = a.id; NM.app.commit(); await wait();
        const warn = () => document.querySelector('.key-warn');
        const btn = (t) => [...document.querySelectorAll('.key-warn button')].find((b) => b.textContent === t);
        const out = { text: warn() && warn().textContent, rows: document.querySelectorAll('.key-table tr.unreachable').length,
                      buttons: [...document.querySelectorAll('.key-warn button')].map((b) => b.textContent) };
        btn('½ Halbe Punkte').click(); await wait();
        out.half = [a.test.precision, !!warn()];
        a.test.precision = 1; NM.app.rerender(); await wait();
        btn('Nur ganze Noten').click(); await wait();
        out.whole = [!!a.test.wholeGrades, !!warn()];
        delete a.test.wholeGrades; NM.app.rerender(); await wait();
        // Punkte verteilen: Dialog mit verschobenen Stufen, Abbrechen ändert nichts, Übernehmen schreibt eigene Schwellen
        btn('Punkte verteilen').click(); await wait();
        const dlg = () => document.querySelector('[data-key-spread-dialog]');
        const dbtn = (t) => [...document.querySelectorAll('dialog[open] button')].find((b) => b.textContent === t);
        out.dialog = [!!dlg(), dlg() && dlg().textContent.includes('7 Stufen werden verschoben'), dlg() && dlg().textContent.includes('1- entfällt'),
                      dlg() && dlg().querySelectorAll('tbody tr.custom').length, dlg() && dlg().querySelectorAll('tbody tr').length];
        dbtn('Abbrechen').click(); await wait();
        out.cancel = Object.keys(a.test.custom || {}).length;
        btn('Punkte verteilen').click(); await wait();
        dbtn('Übernehmen').click(); await wait();
        const G = NM.grades, key = G.keyForTest(a.test, 'sek1');
        out.applied = [a.test.custom[14], a.test.custom[11], a.test.custom[4], G.label(G.testResult(Object.assign({}, a.test, { results: { x: { scores: { a1: 16 } } } }), 'x', 'sek1').p, 'sek1'),
                       G.unreachableSteps(key).map((x) => x.p), warn() && warn().textContent.includes('1- ist nicht erreichbar'), !btn('Punkte verteilen')];
        a.test.tasks[0].max = 40; a.test.custom = {}; NM.app.rerender(); await wait();
        out.enough = !!warn();
        return out; })()""")
    ok = bool(res) and "2 und 3- sind nicht erreichbar" in (res["text"] or "") and res["rows"] == 2 \
        and res["buttons"] == ["½ Halbe Punkte", "Nur ganze Noten", "Punkte verteilen"] and res["half"] == [0.5, False] \
        and res["whole"] == [True, False] and res["dialog"] == [True, True, True, 7, 14] and res["cancel"] == 0 \
        and res["applied"] == [18, 16, None, "2", [13], True, True] and res["enough"] is False
    report("Schlüssel: Warnung bei doppelten Schwellen, halbe Punkte/ganze Noten lösen sie, „Punkte verteilen“ mit Dialog", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_tabs_check(br, base):
    print("Reiter ein-/ausschalten (Standard und je Kurs):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), [c1, c2] = db.courses;
        const tabs = () => [...document.querySelectorAll('.tabs .tab')].map((b) => b.textContent);
        const active = () => document.querySelector('.tabs .tab.active').textContent;
        const toggle = (id, on) => { const x = document.querySelector(`[data-tab-check="${id}"]`); x.checked = on; x.dispatchEvent(new Event('change')); };
        const out = { all: tabs().length };
        // Standard: Sitzplan aus (Einstellungen)
        NM.app.select({ courseId: c1.id, tab: 'settings' }); await wait();
        { const x = document.querySelector('[data-module="seating"]'); x.checked = false; x.dispatchEvent(new Event('change')); } await wait();
        out.def = [db.settings.tabs.seating, tabs().includes('Sitzplan'), document.querySelectorAll('[data-module]').length];
        // Kurs 1: Sitzplan wieder an, Präsentationen aus (Kurs & Schüler)
        NM.app.select({ tab: 'course' }); await wait();
        toggle('seating', true); await wait();
        toggle('pres', false); await wait();
        out.own = [JSON.stringify(c1.tabs), tabs().includes('Sitzplan'), tabs().includes('Präsentationen'), document.querySelectorAll('.tab-checks .muted').length];
        // ausgeschalteter Reiter → Notenübersicht; Sprunglink „Präs. ›“ fehlt
        NM.app.select({ tab: 'pres' }); await wait();
        out.fallback = [active(), !!document.querySelector('.overview-table'), [...document.querySelectorAll('.assess-head .link.tiny')].some((b) => b.textContent === 'Präs. ›')];
        // Kurs 2 folgt dem Standard
        NM.app.select({ courseId: c2.id, tab: 'course' }); await wait();
        out.other = [tabs().includes('Sitzplan'), tabs().includes('Präsentationen')];
        // Notenübersicht aus → „Kurs & Schüler“
        toggle('overview', false); await wait();
        NM.app.select({ tab: 'overview' }); await wait();
        out.noOverview = active();
        // Wie Standard
        NM.app.select({ tab: 'course' }); await wait();
        [...document.querySelectorAll('button')].find((b) => b.textContent === 'Wie Standard').click(); await wait();
        out.reset = [c2.tabs === undefined, tabs().includes('Notenübersicht')];
        return out; })()""")
    ok = bool(res) and res["all"] == 11 and res["def"] == [False, False, 11] and res["own"] == ['{"seating":true,"pres":false}', True, False, 2] \
        and res["fallback"] == ["Notenübersicht", True, False] and res["other"] == [False, True] and res["noOverview"] == "Kurs & Schüler" and res["reset"] == [True, True]
    report("Reiter: Standard in Einstellungen, Abweichung je Kurs, Ersatzreiter, Sprunglinks, „Wie Standard“", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_tab_order_check(br, base):
    print("Reiter umsortieren:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0];
        const tabs = () => [...document.querySelectorAll('.tabs .tab')].map((b) => b.dataset.tab);
        const out = { start: tabs().join() };
        NM.app.select({ courseId: c.id, tab: 'settings' }); await wait();
        // ▲ bei „Notenübersicht“ zweimal: vor „Zufall“ ... (Standard: …, draw, random, groups, overview, …)
        const up = (id) => document.querySelector(`[data-tab-order="${id}"] button`).click();
        up('overview'); await wait(); up('overview'); await wait();
        out.up = [tabs().join(), db.settings.tabOrder.join()];
        // Haken je Kurs folgen der Reihenfolge (die Einstellungen gruppieren seit 2.34 nach Noten/Unterricht/Anbindungen)
        NM.app.select({ tab: 'course' }); await wait();
        out.checks = [...document.querySelectorAll('[data-tab-check]')].map((x) => x.dataset.tabCheck).join();
        NM.app.select({ tab: 'settings' }); await wait();
        // Ziehen in der Reiterleiste: „Sitzplan“ vor „Tests“
        const src = document.querySelector('.tabs [data-tab="seating"]'), dst = document.querySelector('.tabs [data-tab="tests"]');
        const dt = new DataTransfer();
        src.dispatchEvent(new DragEvent('dragstart', { dataTransfer: dt, bubbles: true }));
        const r = dst.getBoundingClientRect();
        dst.dispatchEvent(new DragEvent('dragover', { dataTransfer: dt, bubbles: true, cancelable: true, clientX: r.left + 2, clientY: r.top + 5 }));
        dst.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true, clientX: r.left + 2, clientY: r.top + 5 }));
        await wait();
        out.drag = tabs().join();
        // Ausgeschalteter Reiter behält seinen Platz
        db.settings.tabs.pres = false; NM.app.renderShell(); await wait();
        out.off = tabs().join();
        delete db.settings.tabs.pres; NM.app.renderShell(); await wait();
        out.on = tabs().join();
        // Standardreihenfolge
        [...document.querySelectorAll('.tab-order button')].find((b) => b.textContent === 'Standardreihenfolge').click(); await wait();
        out.reset = [tabs().join(), db.settings.tabOrder.length];
        return out; })()""")
    std = "course,tests,epo,pres,draw,random,groups,overview,competencies,seating,settings"
    up = "course,tests,epo,pres,draw,overview,random,groups,competencies,seating,settings"
    drag = "course,seating,tests,epo,pres,draw,overview,random,groups,competencies,settings"
    ok = bool(res) and res["start"] == std and res["up"] == [up, up] and res["checks"] == "tests,epo,pres,draw,overview,random,groups,competencies,seating" \
        and res["drag"] == drag and res["off"] == drag.replace("pres,", "") and res["on"] == drag and res["reset"] == [std, 0]
    report("Reiter: ▲▼ in den Einstellungen, Ziehen in der Reiterleiste, Haken in derselben Reihenfolge, Standardreihenfolge", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_overview_off_check(br, base):
    """2.18: Notenübersicht – einzelne Noten und ganze Spalten nicht werten (Modus „Noten abschalten“)."""
    print("Notenübersicht: Noten abschalten:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0], G = NM.grades;
        NM.app.state.ui.ovFold = {};
        NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        const half = NM.app.currentHalf(c, true);
        const [s1, s2] = NM.model.activeStudents(c);
        const n = NM.model.newManual(half, 'other', 'HÜ Abschalten'); n.manual.grades[s1.id] = { p: 1 }; n.manual.grades[s2.id] = { p: 13 };
        c.assessments.push(n); NM.app.commit(); await wait();
        const q = (sel) => document.querySelector(sel);
        const out = {};
        const raw = () => G.halfResult(c, half, s1.id).raw;
        const r0 = raw();
        out.noModeInput = !!q(`[data-focus-key="ov-${n.id}-${s1.id}"]`) && !q('[data-ov-off]');
        q('[data-ov-off-mode]').click(); await wait();
        out.mode = [!!q('.off-hint'), q('[data-ov-off-mode]').getAttribute('aria-pressed'), !q(`[data-focus-key="ov-${n.id}-${s1.id}"]`)];
        q(`[data-ov-off="${n.id}-${s1.id}"]`).click(); await wait();
        const cellTd = q(`[data-ov-off="${n.id}-${s1.id}"]`).closest('td');
        out.single = [n.off && n.off[s1.id] === true, raw() !== r0, cellTd.classList.contains('off-single'), q(`[data-ov-off="${n.id}-${s1.id}"]`).getAttribute('aria-pressed'), n.manual.grades[s1.id].p];
        // Test aus dem Reiter „Tests“: Status „nicht gewertet“
        const t = c.assessments.find((a) => a.kind === 'test' && a.half === half && !a.ungraded && !G.isMakeup(c, a));
        if (t) {
            const sid = Object.keys(t.test.results).find((k) => !t.test.results[k].status && NM.model.activeStudents(c).some((s) => s.id === k));
            const btn = sid && q(`[data-ov-off="${t.id}-${sid}"]`);
            if (btn) { btn.click(); await wait(); }
            out.test = !!btn && G.countingFor(c, t, sid).test.results[sid].status === 'ungewertet' && t.off === undefined;
            if (btn) { q(`[data-ov-off="${t.id}-${sid}"]`).click(); await wait(); }
            out.testBack = !!btn && !G.countingFor(c, t, sid).test.results[sid].status;
        } else { out.test = out.testBack = 'kein Test'; }
        // Ganze Spalte
        q(`[data-ov-off-col="${n.id}"]`).click(); await wait();
        out.col = [n.ungraded === true, q(`[data-ov-off="${n.id}-${s2.id}"]`).disabled, G.ungradedFor(n, s2.id, c)];
        q(`[data-ov-off-col="${n.id}"]`).click(); await wait();
        out.colBack = [n.ungraded === undefined, !G.ungradedFor(n, s2.id, c), G.ungradedFor(n, s1.id, c)];
        // Fertig: wieder Eingabefelder, abgeschaltete Note durchgestrichen
        q('[data-ov-off-mode]').click(); await wait();
        const inp = q(`[data-focus-key="ov-${n.id}-${s1.id}"]`);
        out.done = [!q('.off-hint'), !!inp, inp && inp.closest('td').classList.contains('off-single'), getComputedStyle(inp).textDecorationLine];
        out.dbcheck = NM.model.check(NM.model.migrate(JSON.parse(JSON.stringify(db)))).filter((p) => p.level === 'fehler').length;
        return out; })()""")
    ok = bool(res) and res["noModeInput"] and res["mode"] == [True, "true", True] and res["single"] == [True, True, True, "true", 1] \
        and res["test"] is True and res["testBack"] is True and res["col"] == [True, True, True] and res["colBack"] == [True, True, True] \
        and res["done"][:3] == [True, True, True] and "line-through" in res["done"][3] and res["dbcheck"] == 0
    report("Notenübersicht: Modus „Noten abschalten“, einzelne Note (eigene Spalte a.off, Test mit Status), ganze Spalte, durchgestrichen, Note bleibt", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_overview_fold_check(br, base):
    print("Notenübersicht: Gruppen einklappen, Ziehungen bündeln:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0];
        NM.app.state.ui.ovFold = {};
        NM.app.select({ courseId: c.id, tab: 'overview' }); await wait();
        const half = NM.app.currentHalf(c, true);
        // Zwei Ziehungsspalten anlegen (wie der Reiter „Ziehen“)
        const [s1, s2, s3] = c.students;
        const z1 = NM.model.newManual(half, 'other', 'HA-Kontrolle 01.10.'); z1.date = '2026-10-01'; z1.manual.grades[s1.id] = { p: 11 };
        const z2 = NM.model.newManual(half, 'other', 'HA-Kontrolle 08.10.'); z2.date = '2026-10-08'; z2.manual.grades[s2.id] = { p: 8 }; z2.manual.grades[s1.id] = { status: 'fehlt' };
        c.assessments.push(z1, z2);
        c.draw = c.draw || { out: {}, history: [] };
        c.draw.history.push({ id: 'h1', date: z1.date, half, aid: z1.id, sids: [s1.id], prevOut: {} }, { id: 'h2', date: z2.date, half, aid: z2.id, sids: [s2.id, s1.id], prevOut: {} });
        NM.app.commit(); await wait();
        const heads = () => document.querySelectorAll('.overview-table thead tr:nth-child(2) th').length;
        const raws = () => [...document.querySelectorAll('.overview-table tbody td.result .raw')].map((x) => x.textContent).join('|');
        const fold = (k) => document.querySelector(`[data-fold="${k}"]`).click();
        const cols = () => [...document.querySelectorAll('.overview-table [data-col]')].map((x) => Number(x.dataset.col));
        const out = { heads: heads(), raw: raws() };
        const kaN = c.assessments.filter((a) => a.half === half && a.cat === 'ka' && !NM.grades.isMakeup(c, a)).length;
        fold('ka'); await wait();
        out.ka = [out.heads - heads() === kaN, raws() === out.raw, document.querySelector('[data-fold="ka"]').textContent.includes('(' + kaN + ')'), NM.app.state.ui.ovFold.ka];
        fold('ka'); await wait();
        fold('other'); await wait();
        out.other = [heads() < out.heads, raws() === out.raw, !document.querySelector('.draw-bundle-btn')];
        fold('other'); await wait();
        const btn = document.querySelector('.draw-bundle-btn');
        out.btn = btn && btn.textContent;
        btn.click(); await wait();
        const bundle = [...document.querySelectorAll('.overview-table thead th.draw-bundle')];
        const row1 = [...document.querySelectorAll('.overview-table tbody tr')].find((tr) => tr.textContent.includes(s1.last));
        const cell1 = row1.querySelector('td.draw-bundle');
        const c2 = cols();
        out.bundle = [heads() === out.heads - 1, bundle.length, bundle[0] && bundle[0].textContent, cell1 && cell1.textContent, raws() === out.raw,
                      Math.max(...c2) + 1 === new Set(c2).size];
        // Ausdruck zeigt weiter alle Spalten
        NM.print.course(c, half); await wait();
        out.print = document.getElementById('print-root').textContent.includes('HA-Kontrolle 08.10.');
        document.body.classList.remove('printing');
        document.querySelector('.draw-bundle-btn').click(); await wait();
        out.back = heads() === out.heads;
        return out; })()""")
    ok = bool(res) and res["ka"] == [True, True, True, True] and res["other"] == [True, True, True] and res["btn"] == "Ziehungen bündeln (2)" \
        and res["bundle"][:3] == [True, 1, "Ziehen (2)01.10.–08.10."] and "f" in (res["bundle"][3] or "") and "2" in (res["bundle"][3] or "") \
        and res["bundle"][4] and res["bundle"][5] and res["print"] and res["back"]
    report("Notenübersicht: Gruppen ein-/ausklappen (Noten unverändert), Ziehungen bündeln mit Zeitraum, Ausdruck vollständig", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_timer_check(br, base):
    print("Tools: Timer (Countdown, Designs, Pop-up):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0], nA = c.assessments.length;
        const alarms = [];
        NM.pomodoro.alarm = (k, v) => alarms.push(k);
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(300);
        const q = (sel, d = document) => d.querySelector(sel);
        const digits = (d = document) => q('.tmr-digits', d).textContent;
        const stage = (d = document) => q('.tmr-face', d).dataset.stage;
        const out = { label: [...document.querySelectorAll('.tabs .tab')].find((b) => b.dataset.tab === 'random').textContent, head: q('#view h1').textContent };
        const inp = q('[data-tmr-input]'); inp.value = '0:03'; inp.dispatchEvent(new Event('change')); await wait();
        out.set = [digits(), stage()];
        q('[data-tmr-go]').click(); await wait(1200);
        out.run = [digits(), stage(), q('[data-tmr-go]').textContent.trim()];
        q('[data-tmr-go]').click(); const paused = digits(); await wait(1100);
        out.pause = [digits() === paused, stage(), q('.tmr-over').textContent, q('[data-tmr-go]').textContent.trim()];
        // Reiterwechsel: läuft weiter
        q('[data-tmr-go]').click(); await wait(200);
        NM.app.select({ tab: 'overview' }); await wait(2600);
        NM.app.select({ tab: 'random' }); await wait(300);
        out.done = [digits(), stage(), q('.tmr-over').textContent.startsWith('Zeit ist um!'), alarms.join()];
        // +1 Minute nach dem Ende → läuft wieder
        [...document.querySelectorAll('.tmr-buttons button')].find((b) => b.textContent === '+ 1 Min.').click(); await wait(300);
        out.plus = [digits(), stage()];
        q('[data-tmr-reset]').click(); await wait();
        out.reset = [stage(), q('[data-tmr-go]').textContent.trim()];
        // Schnellwahl
        q('[data-tmr-quick="10"]').click(); await wait();
        out.quick = [digits(), q('[data-tmr-input]').value, NM.app.state.ui.random.timerMs];
        // Designs
        out.designs = [];
        for (const d of ['digits', 'bar', 'hourglass', 'ring']) {
            const sel = q('[data-tmr-design]'); sel.value = d; sel.dispatchEvent(new Event('change')); await wait();
            out.designs.push(q('.tmr-face').dataset.tmrFace === d && !!q('.tmr-digits').textContent);
        }
        out.noGrades = c.assessments.length === nA;
        // Einstellungen aller Werkzeuge werden gespeichert (früher ging z. B. „von“ der Zufallszahl verloren)
        const mi = q('[data-rnd-min]'); mi.value = '3'; mi.dispatchEvent(new Event('change')); await wait();
        out.saved = [JSON.parse(localStorage.getItem('nm.ui.demo')).random.min, JSON.parse(localStorage.getItem('nm.ui.demo')).random.timerDesign];
        return out; })()""")
    # Pop-up: Fenster öffnen nur mit Nutzergeste (wie ein echter Klick)
    r = br.call("Runtime.evaluate", userGesture=True, awaitPromise=True, returnByValue=True, expression="""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const q = (sel, d = document) => d.querySelector(sel);
        const digits = (d = document) => q('.tmr-digits', d).textContent;
        const stage = (d = document) => q('.tmr-face', d).dataset.stage;
        q('[data-tmr-popup]').click(); await wait(800);
        const w = NM.views.random.timer.clock.popup, pd = w && w.document;
        const out = { popup: pd ? [!!q('.tmr-face', pd), digits(pd) === digits(), pd.title] : null };
        if (pd) { q('[data-tmr-go]', pd).click(); await wait(1300); out.popupRun = [stage(pd), stage(), digits(pd) === digits()]; q('[data-tmr-go]', pd).click(); w.close(); }
        q('[data-tmr-reset]').click(); await wait();
        return out; })()""")
    res2 = r.get("result", {}).get("result", {}).get("value") or {}
    if res: res.update(res2)
    ok = bool(res) and res["label"] == "Tools" and res["head"] == "Tools" and res["set"] == ["00:03", "idle"] \
        and res["run"][0] in ("00:02", "00:01") and res["run"][1] == "end" and res["run"][2] == "Pause" \
        and res["pause"] == [True, "paused", "angehalten", "Weiter"] \
        and res["done"][:3] == ["00:00", "done", True] and res["done"][3] == "gong" \
        and res["plus"][0] in ("01:00", "00:59") and res["plus"][1] in ("run", "warn") and res["reset"] == ["idle", "Start"] \
        and res["quick"] == ["10:00", "10:00", 600000] and res["designs"] == [True] * 4 \
        and res.get("popup") and res["popup"][:2] == [True, True] and res["popupRun"] == ["run", "run", True] and res["noGrades"] and res["saved"] == [3, "ring"]
    report("Timer: Zeit setzen, Start/Pause, läuft beim Reiterwechsel weiter, Ende mit Signal, ±1 Min., Schnellwahl, 4 Designs, Pop-up steuert denselben Timer", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_terms_tool_check(br, base):
    """2.20: Tools – Begriffe in Gruppen: Liste, Namen, Vorgabe, Mischen, Kopieren, gespeichert im Kurs, Vollbild bleibt."""
    print("Tools: Begriffe in Gruppen:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), c = db.courses[0];
        delete c.termTool;
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(400);
        const q = (sel) => document.querySelector(sel);
        const out = { tile: !!q('[data-rnd="terms"]'), editOpen: q('[data-rnd="terms"] details').open, copyOff: q('[data-term-copy]').disabled };
        const area = q('[data-term-list]');
        area.value = 'Bruch\\nProzent\\n\\nZinsen\\nDreisatz\\nTerme'; area.dispatchEvent(new Event('change')); await wait();
        out.saved = c.termTool.terms.join();
        const n = q('[data-term-n]'); n.value = '2'; n.dispatchEvent(new Event('change')); await wait();
        q('[data-rnd-go="terms"]').click(); await wait();
        const groups = () => [...document.querySelectorAll('[data-rnd="terms"] .term-group')].map((g) => g.querySelectorAll('li').length);
        out.count = [groups(), c.termTool.last.flat().sort().join(), !q('[data-term-copy]').disabled];
        q('[data-term-mode] [data-seg="size"]').click(); await wait();
        q('[data-rnd-go="terms"]').click(); await wait();
        out.size = [c.termTool.mode, groups(), q('[data-term-mode] [data-seg="size"]').classList.contains('active')];
        // Kopieren
        let copied = null;
        Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: (t) => { copied = t; return Promise.resolve(); } } });
        q('[data-term-copy]').click(); await wait();
        out.copy = copied;
        // Mischen zeichnet den Reiter nicht neu (sonst endete das Vollbild): dieselbe Kachel bleibt
        const tile = q('[data-rnd="terms"]');
        q('[data-rnd-go="terms"]').click(); await wait();
        out.sameTile = q('[data-rnd="terms"]') === tile;
        // Namen des Kurses einsetzen (mit Rückfrage, da Liste nicht leer)
        q('[data-term-names]').click(); await wait();
        q('dialog .btn-primary').click(); await wait();
        out.names = [c.termTool.terms.length === NM.model.activeStudents(c).length, c.termTool.last === null, area.value.split('\\n').length];
        // nach Neuladen der Ansicht noch da, anderer Kurs leer
        NM.app.select({ courseId: db.courses[1].id, tab: 'random' }); await wait(300);
        out.other = !db.courses[1].termTool || db.courses[1].termTool.terms.length === 0;
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(300);
        out.kept = q('[data-term-list]').value.split('\\n').length === NM.model.activeStudents(c).length;
        out.dbcheck = NM.model.check(NM.model.migrate(JSON.parse(JSON.stringify(db)))).filter((p) => p.level === 'fehler').length;
        return out; })()""")
    ok = bool(res) and res["tile"] and res["editOpen"] and res["copyOff"] and res["saved"] == "Bruch,Prozent,Zinsen,Dreisatz,Terme" \
        and res["count"] == [[3, 2], "Bruch,Dreisatz,Prozent,Terme,Zinsen", True] and res["size"] == ["size", [2, 2, 1], True] \
        and res["copy"] and res["copy"].startswith("Gruppe 1: ") and "\nGruppe 2: " in res["copy"] and res["sameTile"] \
        and res["names"][:2] == [True, True] and res["other"] and res["kept"] and res["dbcheck"] == 0
    report("Tools: Begriffe in Gruppen – Liste gespeichert, Anzahl/Je Gruppe, Mischen ohne Neuzeichnen, Kopieren, Namen einsetzen", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_tools_layout_check(br, base):
    print("Tools: gleich große Kacheln, Ring läuft im Uhrzeigersinn:")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 150) => new Promise((r) => setTimeout(r, ms));
        const c = NM.app.db().courses[0];
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(400);
        const sizes = [...document.querySelectorAll('.rnd-tool')].map((e) => { const r = e.getBoundingClientRect(); return Math.round(r.width) + 'x' + Math.round(r.height); });
        const q = (sel) => document.querySelector(sel);
        const sel = q('[data-tmr-design]'); sel.value = 'ring'; sel.dispatchEvent(new Event('change')); await wait();
        const inp = q('[data-tmr-input]'); inp.value = '0:08'; inp.dispatchEvent(new Event('change')); await wait();
        q('[data-tmr-go]').click(); await wait(2000);
        const prog = q('.tmr-ring-prog');
        const C = Number(prog.getAttribute('stroke-dasharray')), off = Number(prog.getAttribute('stroke-dashoffset'));
        q('[data-tmr-reset]').click(); await wait();
        return { sizes, n: new Set(sizes).size, ratio: off / C }; })()""")
    br.call("Emulation.clearDeviceMetricsOverride")
    report("Alle Werkzeug-Kacheln gleich groß", bool(res) and len(res["sizes"]) == 6 and res["n"] == 1, str(res))
    # Rest endet bei 12 Uhr: negativer Versatz (nach 2 von 8 s etwa −¼ des Umfangs)
    report("Timer-Ring läuft im Uhrzeigersinn", bool(res) and -0.4 < res["ratio"] < -0.15 and not br.errors, str(res) + "; ".join(br.errors))


def run_tools_menu_check(br, base):
    print("Tools: Werkzeuge je Kurs ein-/ausschalten und sortieren:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const db = NM.app.db(), [c, d] = db.courses;
        const tiles = () => [...document.querySelectorAll('.rnd-tool')].map((e) => e.dataset.rnd).join();
        NM.app.select({ courseId: c.id, tab: 'random' }); await wait(400);
        const out = { start: tiles() };
        document.querySelector('[data-tools-menu]').click(); await wait();
        const dlg = () => document.querySelector('dialog.modal');
        out.title = dlg().querySelector('h2').textContent;
        dlg().querySelector('[data-tool-check="dice"]').click(); await wait();
        dlg().querySelector('[data-tool-item="cards"] button').click(); await wait();   // ▲
        out.after = [tiles(), c.tools.off.join(), c.tools.order.join(), !!dlg()];
        [...dlg().querySelectorAll('button')].find((b) => b.textContent === 'Fertig').click(); await wait();
        // anderer Kurs unberührt
        NM.app.select({ courseId: d.id, tab: 'random' }); await wait(400);
        out.other = tiles();
        // alles aus → Hinweis, Standard stellt alles wieder her
        NM.model.setTools(d, NM.model.toolList(d).map((x) => ({ id: x.id, on: false }))); NM.app.commit(); await wait();
        out.empty = [tiles(), !!document.querySelector('#view .empty-state, #view .empty')];
        document.querySelector('[data-tools-menu]').click(); await wait();
        dlg().querySelector('[data-tools-reset]').click(); await wait();
        out.reset = [tiles(), d.tools.off.length, d.tools.order.length];
        [...dlg().querySelectorAll('button')].find((b) => b.textContent === 'Fertig').click(); await wait();
        return out; })()""")
    std = "timer,number,people,dice,cards,terms"
    ok = bool(res) and res["start"] == std and res["title"] == "Werkzeuge in „8b Mathe“" \
        and res["after"] == ["timer,number,people,cards,terms", "dice", "timer,number,people,cards,dice,terms", True] \
        and res["other"] == std and res["empty"] == ["", True] and res["reset"] == [std, 0, 0]
    report("Tools: Haken und ▲▼ wirken sofort, nur im Kurs, alles aus zeigt Hinweis, Standard", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_lock_save_check(br, base):
    """Sperren wartet auf laufendes Speichern und sperrt nicht, solange ein Konflikt offen ist (Demo mit Speicher-Attrappe)."""
    print("Sperren ohne Datenverlust:")

    def start(dauer):
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        br.errors = []
        # Nach dem Sperren lädt die Demo neu: window.__vorher ist dann weg, das Geschriebene steht im sessionStorage
        br.eval("""(() => { const st = NM.app.state; sessionStorage.removeItem('test.geschrieben'); window.__vorher = 1; window.__konflikt = false;
            const s = Object.create(st.store);
            s.read = async () => JSON.parse(JSON.stringify(st.db)); s.releaseLock = async () => {}; s.backupNow = async () => {};
            s.write = async (o, { force } = {}) => { const t = JSON.stringify(o); if (window.__konflikt && !force) throw new NM.storage.ConflictError('x');
                await new Promise((r) => setTimeout(r, DAUER)); sessionStorage.setItem('test.geschrieben', String(JSON.parse(t).settings.keepBackups)); };
            st.vault = { seal: async (db) => JSON.parse(JSON.stringify(db)), open: async (o) => o, wipe() {} };
            st.store = s; return 1; })()""".replace("DAUER", str(dauer)))

    def aendern(wert):
        br.eval(f"NM.app.state.db.settings.keepBackups = {wert}; NM.app.commit({{ render: false }}); 1")

    dialoge = "[...document.querySelectorAll('dialog.modal h2')].filter((x) => x.textContent.includes('extern geändert')).length"
    knopf = "[...document.querySelectorAll('dialog.modal button')].find((b) => b.textContent.trim() === '%s').click(); 1"
    geschrieben = "sessionStorage.getItem('test.geschrieben')"

    start(700)
    aendern(21)
    laeuft = br.wait("NM.app.state.saving", 5)
    aendern(22)
    br.eval("NM.app.lockApp('Gesperrt.'); 1")
    ok = br.wait("!window.__vorher", 10)
    report("Sperren während des Speicherns: letzte Änderung wird noch gespeichert", laeuft and ok and br.eval(geschrieben) == "22", str(br.eval(geschrieben)))

    start(0)
    br.eval("window.__konflikt = true; 1")
    aendern(23)
    br.wait(dialoge + " === 1", 5)
    br.eval("NM.app.lockApp('Gesperrt.'); NM.app.lockApp('Gesperrt.'); 1")
    time.sleep(0.4)
    einer = br.eval(dialoge) == 1
    br.eval(knopf % "Später")
    time.sleep(0.4)
    offen = br.eval("!!window.__vorher && NM.app.state.dirty && NM.app.state.db.settings.keepBackups === 23 && document.body.textContent.includes('Sperren abgebrochen')")
    report("Konflikt, „Später“: nur ein Dialog, nicht gesperrt, Änderung bleibt", einer and offen and not br.errors, f"{einer} {offen} " + "; ".join(br.errors))
    br.eval("NM.app.lockApp('Gesperrt.'); 1")
    br.wait(dialoge + " === 1", 5)
    br.eval(knopf % "Überschreiben")
    ok = br.wait("!window.__vorher", 10)
    report("Konflikt, „Überschreiben“: gespeichert und gesperrt", ok and br.eval(geschrieben) == "23", str(br.eval(geschrieben)))
    br.eval("sessionStorage.removeItem('test.geschrieben'); 1")


def run_sleep_lock_check(br, base):
    """2.16: Sperre nach dem Ruhezustand (Zeitsprung), auch bei autoLockMin = 0; Tabwechsel sperrt nicht."""
    print("Sperre bei Standby:")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(() => {
        const R = NM.app.lockReason, t = 1e12, MIN = 60000;
        const r = {
            normal: R({ now: t + 20000, lastTick: t, lastActivity: t, autoLockMin: 15 }),
            throttled: R({ now: t + 70000, lastTick: t, lastActivity: t, autoLockMin: 15 }),
            sleep: R({ now: t + 3 * MIN, lastTick: t, lastActivity: t, autoLockMin: 15 }),
            sleepNever: R({ now: t + 3 * MIN, lastTick: t, lastActivity: t, autoLockMin: 0 }),
            idle: R({ now: t + 16 * MIN, lastTick: t + 16 * MIN - 20000, lastActivity: t, autoLockMin: 15 }),
            idleNever: R({ now: t + 16 * MIN, lastTick: t + 16 * MIN - 20000, lastActivity: t, autoLockMin: 0 }),
        };
        // Verdrahtung: checkLock merkt sich den Zeitpunkt, ein Sprung danach meldet den Ruhezustand (Demo sperrt nicht)
        NM.app.checkLock();
        r.wiredNormal = NM.app.checkLock(Date.now() + 1000);
        r.wiredSleep = NM.app.checkLock(Date.now() + 10 * MIN);
        r.after = NM.app.checkLock(Date.now() + 10 * MIN + 1000);
        // Tabwechsel/Fokus: kein Fehler, Sitzung bleibt
        document.dispatchEvent(new Event('visibilitychange'));
        window.dispatchEvent(new Event('focus'));
        r.stillOpen = !!NM.app.state.db;
        return r; })()""")
    ok = bool(res) and res["normal"] is None and res["throttled"] is None and "Ruhezustand" in (res["sleep"] or "") \
        and "Ruhezustand" in (res["sleepNever"] or "") and "15 Minuten" in (res["idle"] or "") and res["idleNever"] is None \
        and res["wiredNormal"] is None and "Ruhezustand" in (res["wiredSleep"] or "") and res["after"] is None and res["stillOpen"]
    report("Ruhezustand sperrt (auch bei 0 = nie), gedrosselter Hintergrund-Tab und Fokuswechsel nicht, Inaktivität wie bisher", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_demo_link_check(br, base):
    print("Demo aus der App öffnen:")
    br.open(f"{base}/index.html")
    br.wait("!!document.querySelector('.auth-links')", 30)
    br.errors = []
    res = br.eval("""(async () => {
        const opened = [];
        window.open = (u, t) => { opened.push([u, t]); return null; };
        const btn = [...document.querySelectorAll('.auth-links button')].find((b) => b.textContent.trim() === 'Demo ansehen');
        if (btn) btn.click();
        return { btn: !!btn, url: opened.length ? new URL(opened[0][0]).search : null, target: opened.length ? opened[0][1] : null }; })()""")
    br.eval("localStorage.setItem('nm.ui', JSON.stringify({ tab: 'tests', marker: 'echt' }))")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    res2 = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        NM.app.select({ tab: 'settings' }); await wait();
        const note = [...document.querySelectorAll('.card p')].some((p) => p.textContent.includes('Dies ist der Demo-Modus'));
        const real = JSON.parse(localStorage.getItem('nm.ui') || '{}');
        return { note, realKept: real.marker === 'echt' && real.tab === 'tests', demoKey: !!localStorage.getItem('nm.ui.demo') }; })()""")
    br.eval("localStorage.removeItem('nm.ui'); localStorage.removeItem('nm.ui.demo')")
    ok = bool(res) and res["btn"] and res["url"] == "?demo" and res["target"] == "_blank" and bool(res2) and res2["note"] and res2["realKept"] and res2["demoKey"]
    report("Demo: Link auf dem Startbildschirm öffnet ?demo im neuen Fenster, Hinweis in den Einstellungen, eigene Ansicht bleibt unberührt", ok and not br.errors, str(res) + str(res2) + "; ".join(br.errors))


def run_settings_layout_check(br, base):
    print("Layout Einstellungen (Pomodoro aktiv) und eingeklappte Kursliste:")
    out = {}
    for width in (1570, 2560):
        br.call("Emulation.setDeviceMetricsOverride", width=width, height=1300, deviceScaleFactor=1, mobile=False)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        br.errors = []
        res = br.eval("""(async () => {
            const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
            NM.app.db().settings.pomodoro.enabled = true;
            if (!NM.app.state.ui.sideCollapsed) { document.querySelector('.side-toggle').click(); await wait(450); }
            NM.app.select({ tab: 'settings' }); await wait();
            const cards = [...document.querySelectorAll('.masonry > .card')].map((c) => c.getBoundingClientRect());
            // Größte Lücke zwischen zwei Karten derselben Spalte
            let gap = 0;
            for (const c of cards) {
                const above = cards.filter((o) => Math.abs(o.left - c.left) < 2 && o.bottom <= c.top).map((o) => c.top - o.bottom);
                if (above.length) gap = Math.max(gap, Math.min(...above));
            }
            // Auswahllisten breit genug für den längsten Eintrag (Canvas-Messung)
            const ctx = document.createElement('canvas').getContext('2d');
            const selOk = [...document.querySelectorAll('.masonry select')].every((s) => {
                ctx.font = getComputedStyle(s).font;
                const need = Math.max(...[...s.options].map((o) => ctx.measureText(o.text).width));
                return s.clientWidth >= need + 24;
            });
            const chipOk = [...document.querySelectorAll('.course-chip .course-name, .course-chip .course-meta')]
                .every((e) => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().left >= e.closest('.course-chip').getBoundingClientRect().left - 1);
            const r = { cards: cards.length, gap: Math.round(gap), selOk, chipOk };
            document.querySelector('.side-toggle').click(); await wait(450);
            return r; })()""")
        out[width] = res
    br.call("Emulation.clearDeviceMetricsOverride")
    ok = all(r and r["cards"] == 11 and r["gap"] <= 20 and r["selOk"] and r["chipOk"] for r in out.values())
    report("Einstellungen ohne Lücken bei 1570/2560 px, Auswahllisten nicht abgeschnitten, Kürzel „MSS12“ passt", ok and not br.errors, str(out) + "; ".join(br.errors))


def run_theme_check(br, base):
    print("Farbschemata: je drei helle und dunkle Designs:")
    br.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    # Kontrast (WCAG): Schrift ≥ 4.5:1 auf allen Flächen und auf den getönten Flächen der Karte, Akzent- und Statusfarben ≥ 3:1, Schrift auf den Notenfarben ≥ 4.5:1
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const probe = document.createElement('div'); document.body.append(probe);
        const rgb = (css) => { probe.style.color = ''; probe.style.color = css; return getComputedStyle(probe).color.match(/[\\d.]+/g).slice(0, 3).map(Number); };
        const lum = (c) => { const f = (v) => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; const [r, g, b] = c.map(f); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
        const cr = (a, b) => { const x = lum(rgb(a)), y = lum(rgb(b)); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
        const out = { themes: {}, bgs: [] };
        for (const mode of ['light', 'dark']) for (const [id] of NM.app.THEMES[mode]) {
            Object.assign(NM.app.state.ui, { theme: mode, [mode + 'Theme']: id }); NM.app.applyTheme(); await wait(50);
            const root = document.documentElement, low = [];
            const check = (fg, bg, min) => { const r = cr(fg, bg); if (r < min) low.push(`${fg} auf ${bg}: ${r.toFixed(2)}`); };
            for (const bg of ['var(--bg)', 'var(--bg-card)', 'var(--bg-raised)']) {
                for (const fg of ['var(--text)', 'var(--text-dim)', 'var(--text-faint)']) check(fg, bg, 4.5);
                for (const fg of ['var(--accent)', 'var(--ok)', 'var(--gold)', 'var(--bad)', 'var(--border-strong)']) check(fg, bg, 3);
            }
            check('var(--on-accent)', 'var(--accent)', 4.5);
            // getönte Flächen auf der Karte (aktiver Kurs, Bonus-Aufgabe, Meldungen): Farbe mit Alpha über --bg-card gelegt
            const tint = (soft) => { const n = soft.match(/[\\d.]+/g).map(Number), b = rgb('var(--bg-card)'); return 'rgb(' + b.map((v, k) => Math.round(n[k] * n[3] + v * (1 - n[3]))).join(', ') + ')'; };
            for (const s of ['accent', 'ok', 'bad', 'gold']) {
                const bg = tint(getComputedStyle(root).getPropertyValue(`--${s}-soft`).trim());
                check('var(--text)', bg, 4.5); check('var(--text-dim)', bg, 4.5);
                if (s !== 'accent') check(`var(--${s})`, bg, 4.5);
            }
            for (const p of [0, 5, 10, 15]) check('var(--g-text)', `hsl(${Math.round(p / 15 * 125)} var(--g-s) var(--g-l))`, 4.5);
            out.themes[mode + ':' + id] = [root.dataset.theme, root.dataset.variant, getComputedStyle(root).colorScheme, low];
            out.bgs.push(getComputedStyle(document.body).backgroundColor);
        }
        probe.remove();
        // Einstellungen: Kacheln, Wahl wirkt sofort und wechselt den fest eingestellten Modus mit
        Object.assign(NM.app.state.ui, { theme: 'light', lightTheme: 'standard', darkTheme: 'standard' }); NM.app.saveUi(); NM.app.applyTheme();
        NM.app.select({ tab: 'settings' }); await wait(300);
        const tiles = [...document.querySelectorAll('[data-theme-pick]')];
        out.tiles = tiles.map((t) => t.dataset.themePick + (t.getAttribute('aria-pressed') === 'true' ? '*' : ''));
        // jede Kachel zeigt ihre eigenen Farben
        out.tileBgs = new Set(tiles.map((t) => getComputedStyle(t).backgroundColor)).size;
        document.querySelector('[data-theme-pick="light:lavendel"]').click(); await wait(300);
        out.pickLight = [document.documentElement.dataset.theme, document.documentElement.dataset.variant];
        document.querySelector('[data-theme-pick="dark:nord"]').click(); await wait(300);
        out.pickDark = [document.documentElement.dataset.theme, document.documentElement.dataset.variant, document.querySelector('[data-theme-pick="dark:nord"]').getAttribute('aria-pressed')];
        const saved = JSON.parse(localStorage.getItem('nm.ui.demo'));
        out.saved = [saved.theme, saved.lightTheme, saved.darkTheme];
        return out; })()""")
    # Neu laden: Wahl bleibt (je Gerät im Browser-Speicher)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    res2 = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const at = () => [document.documentElement.dataset.theme, document.documentElement.dataset.variant];
        const out = { reload: at() };
        // Schalter in der Kopfzeile: hell, dunkel, wie das System – das gewählte Design bleibt
        const mode = (m) => document.querySelector('.topbar .sd-theme [data-theme-mode="' + m + '"]');
        const pressed = () => [...document.querySelectorAll('.topbar .sd-theme [aria-pressed="true"]')].map((b) => b.dataset.themeMode).join();
        const from = at()[0], other = from === 'dark' ? 'light' : 'dark';
        mode(other).click(); await wait(); out.moon1 = at(); out.pressed1 = pressed() === other;
        mode(from).click(); await wait(); out.moon2 = at(); out.pressed2 = pressed() === from;
        // „Wie das System“
        NM.app.select({ tab: 'settings' }); await wait(300);
        const sel = [...document.querySelectorAll('select')].find((s) => [...s.options].some((o) => o.value === 'auto' && o.text === 'Wie das System'));
        sel.value = 'auto'; sel.dispatchEvent(new Event('change')); await wait();
        out.auto = at();
        return out; })()""")
    br.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}])
    time.sleep(0.3)
    res3 = br.eval("[document.documentElement.dataset.theme, document.documentElement.dataset.variant]")
    # Timer-Fenster übernimmt das Design (Fenster nur mit Nutzergeste)
    r = br.call("Runtime.evaluate", userGesture=True, awaitPromise=True, returnByValue=True, expression="""(async () => {
        const wait = (ms = 300) => new Promise((r) => setTimeout(r, ms));
        NM.app.select({ tab: 'random' }); await wait();
        document.querySelector('[data-tmr-popup]').click(); await wait(800);
        const w = NM.views.random.timer.clock.popup, pd = w && w.document;
        const out = pd ? [pd.documentElement.dataset.theme, pd.documentElement.dataset.variant, getComputedStyle(pd.body).backgroundColor === getComputedStyle(document.body).backgroundColor] : null;
        if (w) w.close();
        return out; })()""")
    popup = r.get("result", {}).get("result", {}).get("value")
    # Aufräumen: Standard für die übrigen Tests
    br.eval("""(() => { Object.assign(NM.app.state.ui, { theme: 'auto', lightTheme: 'standard', darkTheme: 'standard' }); NM.app.saveUi(); NM.app.applyTheme(); NM.app.select({ tab: 'overview' }); return 1; })()""")
    br.call("Emulation.setEmulatedMedia", features=[])
    themes = (res or {}).get("themes", {})
    ok_c = len(themes) == 6 and all(v[3] == [] and v[0] == k.split(":")[0] and v[1] == k.split(":")[1] and v[2] == ("dark" if v[0] == "dark" else "light") for k, v in themes.items()) \
        and len(set(res["bgs"])) == 6
    report("Sechs Designs: Attribute, color-scheme, eigener Hintergrund, Kontrast (Schrift ≥ 4.5:1, auch auf getönten Flächen, Akzent/Status ≥ 3:1, Notenfarben)", ok_c and not br.errors, str(themes) + "; ".join(br.errors))
    ok_s = bool(res) and res["tiles"] == ["light:standard*", "light:salbei", "light:lavendel", "dark:standard*", "dark:nord", "dark:aubergine"] \
        and res["tileBgs"] == 6 and res["pickLight"] == ["light", "lavendel"] and res["pickDark"] == ["dark", "nord", "true"] \
        and res["saved"] == ["dark", "lavendel", "nord"]
    report("Einstellungen: Vorschaukacheln je Modus, Wahl wirkt sofort und wird gespeichert", ok_s and not br.errors, str(res and {k: res[k] for k in ("tiles", "tileBgs", "pickLight", "pickDark", "saved")}))
    ok_r = bool(res2) and res2["reload"] == ["dark", "nord"] and res2["moon1"] == ["light", "lavendel"] and res2["moon2"] == ["dark", "nord"] and res2["pressed1"] and res2["pressed2"] \
        and res2["auto"] == ["light", "lavendel"] and res3 == ["dark", "nord"] and popup == ["dark", "nord", True]
    report("Design bleibt nach dem Neuladen, Mond-Symbol schaltet nur hell/dunkel, „Wie das System“ folgt dem System, Timer-Fenster übernimmt das Design", ok_r and not br.errors, str(res2) + str(res3) + str(popup) + "; ".join(br.errors))


def run_parts_check(br, base):
    print("Arbeit in Teilen (Theorie/Praxis):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const c = NM.app.db().courses[0];
        const a = c.assessments.find((x) => x.kind === 'test' && !x.ungraded);
        const t = a.test;
        NM.app.state.ui.testId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const before = Object.fromEntries(c.students.map((s) => [s.id, NM.grades.testResult(t, s.id, 'sek1').p]));
        const box = document.querySelector('[data-focus-key="test-parts"]');
        box.checked = true; box.dispatchEvent(new Event('change')); await wait();
        const out = {};
        out.on = [t.parts.map((x) => x.name).join(), t.partMode, t.tasks.every((x) => x.partId === t.parts[0].id), document.querySelectorAll('.parts-table tbody tr').length, document.querySelectorAll('.task-group').length];
        out.same = c.students.every((s) => NM.grades.testResult(t, s.id, 'sek1').p === before[s.id]);
        // Aufgabe im Teil Praxis anlegen und Punkte eintragen
        [...document.querySelectorAll('.task-group')][1].querySelector('.btn-ghost').click(); await wait();
        const prax = t.tasks.find((x) => x.partId === t.parts[1].id);
        const sid = c.students[0].id;
        const cell = document.querySelector(`[data-focus-key="ts-${sid}-${prax.id}"]`);
        cell.value = '4'; cell.dispatchEvent(new Event('change')); await wait();
        out.partCols = document.querySelectorAll('thead th.part-col').length;
        out.partSum = NM.grades.testResult(t, sid, 'sek1').parts[1].score;
        // Teil in der Ergebnistabelle ausblenden: Aufgabenspalten weg, Σ des Teils bleibt
        const th1 = t.tasks.find((x) => x.partId === t.parts[0].id);
        document.querySelector(`[data-focus-key="part-toggle-${t.parts[0].id}"]`).click(); await wait();
        out.hide = [!document.querySelector(`[data-focus-key="ts-${sid}-${th1.id}"]`), !!document.querySelector(`[data-focus-key="ts-${sid}-${prax.id}"]`), document.querySelectorAll('thead th.part-col').length, NM.app.state.ui.hiddenParts[a.id].length];
        document.querySelector(`[data-focus-key="part-toggle-${t.parts[0].id}"]`).click(); await wait();
        out.show = !!document.querySelector(`[data-focus-key="ts-${sid}-${th1.id}"]`);
        // getrennt benoten
        const mode = document.querySelector('[data-focus-key="part-mode"]');
        mode.value = 'separate'; mode.dispatchEvent(new Event('change')); await wait();
        out.sep = [t.partMode, t.parts.every((x) => x.limit === t.limit && x.custom), document.querySelectorAll('thead th.part-col').length, document.querySelectorAll('.key-parts .seg').length];
        const r0 = NM.grades.testResult(t, sid, 'sek1');
        out.grade = r0.p !== null && r0.parts.every((x) => x.p !== null);
        // Person ohne Praxis-Punkte: Gesamtnote leer, Status für den Teil setzbar
        const sid2 = c.students[1].id;
        out.missing = NM.grades.testResult(t, sid2, 'sek1').p;
        const ps = document.querySelector(`[data-focus-key="ts-pstatus-${sid2}-${t.parts[1].id}"]`);
        ps.value = 'nachschreiben'; ps.dispatchEvent(new Event('change')); await wait();
        out.pstatus = t.results[sid2].partStatus[t.parts[1].id];
        // Schlüssel des zweiten Teils
        [...document.querySelectorAll('.key-parts .seg')][1].click(); await wait();
        out.keyPart = document.querySelector('.key-parts .seg.active').textContent;
        // dritter Teil, Ausdrucke, Beamer
        [...document.querySelectorAll('.btn-ghost')].find((b) => b.textContent === '+ Teil').click(); await wait();
        out.three = [t.parts.length, t.parts[2].limit === t.limit];
        const printed = (mode) => { NM.print.test(c, a, mode); const txt = document.getElementById('print-root').textContent; document.body.classList.remove('printing'); return txt; };
        out.print = ['parts', 'list', 'students', 'key'].map((m) => { const x = printed(m); return x.includes('Theorie') && x.includes('Praxis'); });
        out.printParts = printed('parts').includes('Ergebnisse nach Teilen');
        document.querySelector('[data-print-menu]').click(); await wait();
        out.btn = !!document.querySelector('dialog .print-option[data-print="parts"]');
        document.querySelector('dialog .modal-actions .btn').click(); await wait();
        [...document.querySelectorAll('.btn')].find((b) => b.textContent.trim() === 'Beamer').click(); await wait();
        out.beamer = document.querySelectorAll('.beamer h2').length;
        document.querySelector('.beamer [data-beamer-close]').click(); await wait();
        // Teile aufheben: Aufgaben bleiben, Teilfelder weg
        const nTasks = t.tasks.length;
        const box2 = document.querySelector('[data-focus-key="test-parts"]');
        box2.checked = false; box2.dispatchEvent(new Event('change')); await wait();
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.off = [!t.parts, !t.partMode, t.tasks.length === nTasks, t.tasks.every((x) => !x.partId), !t.results[sid2].partStatus, document.querySelectorAll('.parts-table').length];
        return out; })()""")
    ok = bool(res) and res["on"] == ["Theorie,Praxis", "sum", True, 2, 2] and res["same"] and res["partCols"] == 2 and res["partSum"] == 4 and res["hide"] == [True, True, 2, 1] and res["show"] \
        and res["sep"] == ["separate", True, 4, 2] and res["grade"] and res["missing"] is None and res["pstatus"] == "nachschreiben" \
        and res["keyPart"] == "Praxis" and res["three"] == [3, True] and res["print"] == [True] * 4 and res["printParts"] and res["btn"] \
        and res["beamer"] >= 5 and res["off"] == [True, True, True, True, True, 0]
    report("Teile: einschalten, Aufgabe/Punkte je Teil, Teil ausblenden, getrennt benoten, Status je Teil, Schlüssel je Teil, Ausdrucke, Beamer, aufheben", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_print_menu_check(br, base):
    print("Druckauswahl (Tests, EPO, Notenübersicht):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const c = NM.app.db().courses[0];
        const out = {};
        // Menü öffnen, Optionen lesen, eine Druckart wählen → Dokumenttitel der Druckansicht
        const pick = async (id) => {
            const btns = document.querySelectorAll('[data-print-menu]');
            btns[0].click(); await wait();
            const opts = [...document.querySelectorAll('dialog .print-option')];
            const info = { n: opts.length, ids: opts.map((o) => o.dataset.print), tips: opts.every((o) => o.title.length > 20), groups: [...document.querySelectorAll('dialog .print-menu h3')].map((x) => x.textContent), menus: btns.length };
            document.querySelector(`dialog .print-option[data-print="${id}"]`).click(); await wait();
            info.open = !!document.querySelector('dialog');
            info.title = document.title;
            document.body.classList.remove('printing');
            return info;
        };
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        out.oldButtons = [...document.querySelectorAll('.btn')].filter((b) => b.textContent.trim().startsWith('Drucken') && !b.hasAttribute('data-print-menu')).length;
        out.tests = await pick('list');
        NM.app.select({ tab: 'epo' }); await wait();
        out.epo = await pick('slips');
        NM.app.select({ tab: 'overview' }); await wait();
        out.overview = await pick('course');
        // Abbrechen druckt nichts
        document.querySelector('[data-print-menu]').click(); await wait();
        document.querySelector('dialog .modal-actions .btn').click(); await wait();
        out.cancel = [!document.querySelector('dialog'), !document.body.classList.contains('printing')];
        return out; })()""")
    t, e, o = (res or {}).get("tests", {}), (res or {}).get("epo", {}), (res or {}).get("overview", {})
    ok = bool(res) and res["oldButtons"] == 0 and t.get("ids", [])[:1] == ["list"] and "key" in t.get("ids", []) and "students" in t.get("ids", []) and t.get("tips") \
        and t.get("groups") == ["Für die Lehrkraft", "Zum Austeilen"] and t.get("menus") == 1 and not t.get("open") and t.get("title", "").endswith("– Ergebnisliste") \
        and e.get("ids") == ["list", "slips"] and e.get("title", "").endswith("– Mitarbeitszettel") \
        and o.get("ids") == ["course", "attendance", "sheets"] and o.get("tips") and res["cancel"] == [True, True]
    report("Druckauswahl: ein Knopf je Reiter, Druckarten mit Tooltip nach Lehrkraft/Austeilen, Auswahl druckt, Abbrechen nicht", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_pres_check(br, base):
    print("Präsentationen (Kriterienpool, Bewerten, Ausdrucke):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db();
        const c = db.courses[0];
        NM.app.state.ui.half[c.id] = 'HJ2';
        const a = c.assessments.find((x) => x.kind === 'pres');
        NM.app.state.ui.presId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'pres' }); await wait();
        const p = a.pres;
        const out = { tab: !!document.querySelector('.rate-card'), picker: document.querySelector('.picker-item.active .picker-name').textContent, rows: document.querySelectorAll('[data-scroll-key="pres-results"] tbody tr').length };
        // Live bewerten: Person ohne Bewertung wählen, je Kriterium „2“
        const s = c.students[7];
        const sel = document.querySelector('[data-focus-key="rate-person"]');
        sel.value = s.id; sel.dispatchEvent(new Event('change')); await wait();
        for (const cr of p.criteria) { document.querySelector(`[data-focus-key="rate-${cr.id}-2"]`).click(); await wait(80); }
        const topic = document.querySelector(`[data-focus-key="rate-topic-${s.id}"]`);
        topic.value = 'Wahrscheinlichkeit'; topic.dispatchEvent(new Event('change')); await wait();
        const r = NM.grades.presResult(p, s.id, 'sek1');
        out.rate = [r.score, r.max, p.results[s.id].topic, document.querySelectorAll('.rate-btn.active').length];
        // nochmal klicken hebt auf
        document.querySelector(`[data-focus-key="rate-${p.criteria[0].id}-2"]`).click(); await wait();
        out.toggle = p.results[s.id].scores[p.criteria[0].id] === undefined;
        // Tabelle: 3 eintragen, 5 abgelehnt
        const cell = () => document.querySelector(`[data-focus-key="ps-${s.id}-${p.criteria[0].id}"]`);
        cell().value = '3'; cell().dispatchEvent(new Event('change')); await wait();
        out.cell = p.results[s.id].scores[p.criteria[0].id];
        cell().value = '5'; cell().dispatchEvent(new Event('change')); await wait();
        out.invalid = p.results[s.id].scores[p.criteria[0].id];
        // Gewicht ×3
        const w = document.querySelector(`[data-focus-key="crit-w-${p.criteria[1].id}"]`);
        w.value = '3'; w.dispatchEvent(new Event('change')); await wait();
        out.max = NM.grades.presResult(p, s.id, 'sek1').max;
        // Kriterium aus dem Pool hinzufügen
        const n0 = p.criteria.length;
        [...document.querySelectorAll('.btn-ghost')].find((b) => b.textContent === '+ aus dem Pool').click(); await wait();
        document.querySelector('dialog .pool-check input:not([disabled])').checked = true;
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.fromPool = p.criteria.length - n0;
        // Eigenes Kriterium, auch in den Pool
        const pool0 = db.criteriaPool.length;
        [...document.querySelectorAll('.btn-ghost')].find((b) => b.textContent === '+ eigenes Kriterium').click(); await wait();
        const inputs = document.querySelectorAll('dialog input.input');
        inputs[0].value = 'Kreativität'; inputs[1].value = 'Inhalt'; inputs[2].value = 'keine eigenen Ideen'; inputs[5].value = 'originell';
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.own = [p.criteria[p.criteria.length - 1].name, p.criteria[p.criteria.length - 1].desc[3], db.criteriaPool.length - pool0];
        // Neue Bewertung mit Kriterien einer früheren Bewertung
        document.querySelector('.picker-add').click(); await wait();
        const from = document.querySelectorAll('dialog select')[0];
        from.value = [...from.querySelectorAll('optgroup[label="Frühere Bewertungen"] option')].find((o) => o.textContent.includes('Referat Statistik')).value; from.dispatchEvent(new Event('change'));
        document.querySelector('dialog .btn-primary').click(); await wait();
        const list = c.assessments.filter((x) => x.kind === 'pres');
        const added = list[list.length - 1];
        out.tpl = [list.length, added.pres.criteria.length === p.criteria.length, added.pres.criteria[0].id !== p.criteria[0].id, NM.app.state.ui.presId[c.id] === added.id];
        // Druckauswahl und Ausdrucke
        document.querySelector('[data-print-menu]').click(); await wait();
        out.menu = [...document.querySelectorAll('dialog .print-option')].map((o) => o.dataset.print);
        document.querySelector('dialog .modal-actions .btn').click(); await wait();
        const printed = (mode, o) => { NM.print.pres(c, a, mode, o); const txt = document.getElementById('print-root').textContent; const t = document.title; const grade = !!document.querySelector('#print-root .p-mr-grade'); document.body.classList.remove('printing'); return [t, txt, grade]; };
        const [t1, x1] = printed('list');
        const [t2, x2] = printed('blank');
        const [t3, x3, g3] = printed('sheets', { withGrade: false });
        const [, , g3b] = printed('sheets', { withGrade: true });
        const [t4] = printed('key');
        out.print = [t1.endsWith('Bewertungsliste') && x1.includes('Wahrscheinlichkeit'), t2.endsWith('Leere Bewertungsbögen') && x2.includes('Kreativität'), t3.endsWith('Bewertungsbögen') && x3.includes('Kreativität') && x3.includes('Wahrscheinlichkeit') && !g3 && g3b, t4.endsWith('Notenschlüssel')];
        out.sheetsN = (() => { NM.print.pres(c, a, 'sheets', {}); const n = document.querySelectorAll('#print-root .p-pres').length; document.body.classList.remove('printing'); return n; })();
        // Notenübersicht HJ2: Spalte mit Sprung zur Präsentation
        NM.app.select({ tab: 'overview' }); await wait();
        const jump = [...document.querySelectorAll('.link.tiny')].find((b) => b.textContent === 'Präs. ›');
        out.overview = !!jump && !!document.querySelector('.kind-pres');
        jump.click(); await wait();
        out.jump = NM.app.state.ui.tab === 'pres';
        // Pool-Eintrag löschen: bestehende Bewertung behält das Kriterium
        NM.app.state.ui.presId[c.id] = a.id; NM.app.rerender(); await wait();
        document.querySelector('.pool-card').open = true; await wait();
        const del = [...document.querySelectorAll('.pool-item .icon-btn')].find((b) => b.getAttribute('aria-label') === 'Aus dem Pool löschen: Kreativität');
        del.click(); await wait();
        document.querySelector('dialog .btn-danger').click(); await wait();
        out.poolDel = [!db.criteriaPool.some((x) => x.name === 'Kreativität'), p.criteria.some((x) => x.name === 'Kreativität')];
        // Startbestand ergänzen: Knopf nur, wenn Kriterien fehlen
        const restore = () => [...document.querySelectorAll('.pool-card .btn-ghost')].find((b) => b.textContent.startsWith('Startbestand ergänzen'));
        const noBtn = !restore();
        const lesb = [...document.querySelectorAll('.pool-item .icon-btn')].find((b) => b.getAttribute('aria-label') === 'Aus dem Pool löschen: Lesbarkeit');
        lesb.click(); await wait(); document.querySelector('dialog .btn-danger').click(); await wait();
        const label = restore() && restore().textContent;
        restore().click(); await wait();
        out.restore = [noBtn, label, db.criteriaPool.some((x) => x.name === 'Lesbarkeit'), !restore()];
        // Vorlagen: aus der Bewertung speichern (zweimal gleicher Name → ersetzen), aus dem Pool anlegen, verwenden, drucken, löschen
        const saveTpl = async (name, replace) => {
            [...document.querySelectorAll('.btn-ghost')].find((b) => b.textContent.trim() === 'Als Vorlage speichern').click(); await wait();
            document.querySelector('dialog input').value = name; document.querySelector('dialog .btn-primary').click(); await wait();
            if (replace) { document.querySelector('dialog .btn-primary').click(); await wait(); }
        };
        const t0 = db.presTemplates.length;
        const tpl = (n) => db.presTemplates.find((t) => t.name === n);
        out.stdTpl = [t0, ['Kurzvortrag (ohne Handout)', 'Vortrag', 'Hausaufgaben vorstellen'].every((n) => tpl(n) && tpl(n).criteria.every((k) => k.desc[0] && k.desc[3])), tpl('Hausaufgaben vorstellen').criteria.some((k) => k.name === 'Lösungsweg erklären' && k.weight === 2)];
        await saveTpl('Referat', false);
        await saveTpl('referat', true);
        out.tplSave = [db.presTemplates.length - t0, tpl('Referat').name, tpl('Referat').criteria.length === p.criteria.length, tpl('Referat').criteria[1].weight];
        document.querySelector('.tpl-card').open = true; await wait();
        [...document.querySelectorAll('.tpl-card .btn-ghost')].find((b) => b.textContent === '+ Vorlage aus dem Pool').click(); await wait();
        document.querySelector('dialog input.input').value = 'Plakat';
        [...document.querySelectorAll('dialog .pool-check input')].slice(0, 2).forEach((x) => (x.checked = true));
        document.querySelector('dialog .btn-primary').click(); await wait();
        document.querySelector('.picker-add').click(); await wait();
        const from2 = document.querySelectorAll('dialog select')[0];
        const opt = [...from2.options].find((o) => o.textContent.startsWith('Plakat'));
        from2.value = opt.value;
        out.groups = [...from2.querySelectorAll('optgroup')].map((g) => g.label);
        document.querySelector('dialog .btn-primary').click(); await wait();
        const newest = c.assessments.filter((x) => x.kind === 'pres').pop();
        out.fromTpl = [db.presTemplates.length - t0, newest.pres.criteria.length, newest.pres.criteria[0].poolId === db.criteriaPool[0].id];
        // Handreichung über die Druckauswahl (mit Notenschlüssel)
        document.querySelector('[data-print-menu]').click(); await wait();
        out.menu2 = [...document.querySelectorAll('dialog .print-option')].map((o) => o.dataset.print);
        document.querySelector('dialog .print-option[data-print="guide"]').click(); await wait();
        document.querySelector('dialog input[type=checkbox]').checked = true;
        document.querySelector('dialog .btn-primary').click(); await wait();
        const g1 = [document.title, document.getElementById('print-root').textContent];
        document.body.classList.remove('printing');
        out.guide = [g1[0].endsWith('– Bewertungskriterien'), g1[1].includes(newest.pres.criteria[0].desc[3]), g1[1].includes('Notenschlüssel'), !g1[1].includes(c.students[0].last)];
        document.querySelector('.tpl-card').open = true; await wait();
        document.querySelector(`[data-tpl-print="${tpl('Plakat').id}"]`).click(); await wait();
        out.tplPrint = document.title === 'Plakat – Bewertungskriterien' && !document.getElementById('print-root').textContent.includes('Notenschlüssel');
        document.body.classList.remove('printing');
        [...document.querySelectorAll('.tpl-card .icon-btn')].find((b) => b.getAttribute('aria-label') === 'Vorlage löschen: Plakat').click(); await wait();
        document.querySelector('dialog .btn-danger').click(); await wait();
        out.tplDel = [db.presTemplates.length - t0, newest.pres.criteria.length];
        // Standardvorlagen ergänzen: Knopf nur, wenn eine fehlt
        const stdBtn = () => [...document.querySelectorAll('.tpl-card .btn-ghost')].find((b) => b.textContent.startsWith('Standardvorlagen ergänzen'));
        const noStd = !stdBtn();
        document.querySelector('.tpl-card').open = true; await wait();
        [...document.querySelectorAll('.tpl-card .icon-btn')].find((b) => b.getAttribute('aria-label') === 'Vorlage löschen: Vortrag').click(); await wait();
        document.querySelector('dialog .btn-danger').click(); await wait();
        const stdLabel = stdBtn() && stdBtn().textContent;
        stdBtn().click(); await wait();
        out.stdRestore = [noStd, stdLabel, !!tpl('Vortrag'), !stdBtn()];
        return out; })()""")
    ok = bool(res) and res["tab"] and res["picker"] == "Referat Statistik" and res["rows"] == 12 \
        and res["rate"][0] == 12 and res["rate"][1] == 18 and res["rate"][2] == "Wahrscheinlichkeit" and res["rate"][3] == 5 and res["toggle"] \
        and res["cell"] == 3 and res["invalid"] == 3 and res["max"] == 24 and res["fromPool"] == 1 and res["own"] == ["Kreativität", "originell", 1] \
        and res["tpl"] == [4, True, True, True] and res["menu"] == ["list", "key", "blank", "guide", "sheets"] and res["print"] == [True] * 4 \
        and res["sheetsN"] == 7 and res["overview"] and res["jump"] and res["poolDel"] == [True, True] and res["restore"] == [True, "Startbestand ergänzen (1)", True, True] \
        and res["tplSave"] == [1, "Referat", True, 3] and res["groups"] == ["Vorlagen", "Frühere Bewertungen"] and res["fromTpl"] == [2, 2, True] \
        and res["menu2"] == ["list", "key", "blank", "guide", "sheets"] and res["guide"] == [True] * 4 and res["tplPrint"] and res["tplDel"] == [1, 2] \
        and res["stdTpl"] == [3, True, True] and res["stdRestore"] == [True, "Standardvorlagen ergänzen (1)", True, True]
    report("Präsentationen: bewerten (Knöpfe, Tabelle), Gewicht, Kriterien aus Pool/eigene, Vorlagen, Handreichung, Ausdrucke, Notenübersicht, Pool", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_group_check(br, base):
    print("Gruppenpräsentationen (Gruppen, Gruppenwert, Abweichung, Druck, Auflösen):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const G = NM.grades;
        const db = NM.app.db();
        const c = db.courses[0];
        const a = c.assessments.find((x) => x.name === 'Gruppenpräsentation Zufall');
        const p = a.pres;
        NM.app.state.ui.half[c.id] = 'HJ2';
        NM.app.state.ui.presId[c.id] = a.id;
        NM.app.select({ courseId: c.id, tab: 'pres' }); await wait();
        const q = (k) => document.querySelector(`[data-focus-key="${k}"]`);
        const out = {};
        out.start = [q('pres-mode').value, document.querySelectorAll('.grp-row').length, !!q('rate-group'), document.querySelectorAll('.grp-member').length, document.querySelector('.grp-card').textContent.includes('Ohne Gruppe')];
        const g1 = p.groups[0];
        const [m0, m1] = g1.members;
        const gl = p.criteria.find((x) => x.name === 'Gliederung');
        const fs = p.criteria.find((x) => x.name === 'Freies Sprechen');
        // Gruppenwert setzen: gilt für alle Mitglieder
        q(`grp-${gl.id}-0`).click(); await wait();
        out.groupVal = [g1.scores[gl.id], g1.members.map((sid) => G.presScores(p, sid)[gl.id])];
        // Personenkriterium je Mitglied
        q(`grp-${m0}-${fs.id}-1`).click(); await wait();
        out.personVal = [p.results[m0].scores[fs.id], G.presScores(p, m1)[fs.id] !== 1 || p.results[m1].scores[fs.id] === 1];
        // Abweichung in der Personenansicht setzen und zurücksetzen
        q(`grp-person-${m1}`).click(); await wait();
        out.personView = [!!q('rate-person'), q('rate-person').value === m1];
        q(`rate-${gl.id}-2`).click(); await wait();
        const devSet = [G.presDeviation(p, m1, gl), G.presScores(p, m1)[gl.id], !!document.querySelector('.dev-note')];
        q(`rate-reset-${gl.id}`).click(); await wait();
        q(`rate-${gl.id}-0`).click(); await wait(); // Gruppenwert gewählt → keine Abweichung
        out.dev = [...devSet, G.presDeviation(p, m1, gl), G.presScores(p, m1)[gl.id]];
        // Tabelle: Gruppenwert grau, andere Zahl = Abweichung
        const cell = () => q(`ps-${m0}-${gl.id}`);
        const fromGroup = cell().classList.contains('from-group');
        cell().value = '3'; cell().dispatchEvent(new Event('change')); await wait();
        out.table = [fromGroup, cell().classList.contains('dev'), G.presDeviation(p, m0, gl), [...document.querySelectorAll('[data-scroll-key="pres-results"] th')].some((th) => th.textContent.includes('Gruppe'))];
        cell().value = '0'; cell().dispatchEvent(new Event('change')); await wait();
        out.tableBack = G.presDeviation(p, m0, gl);
        // Bewertungsart je Kriterium
        q(`crit-scope-${gl.id}`).value = 'person'; q(`crit-scope-${gl.id}`).dispatchEvent(new Event('change')); await wait();
        out.scope = [gl.scope, G.presScores(p, m1)[gl.id] === undefined];
        q(`crit-scope-${gl.id}`).value = 'group'; q(`crit-scope-${gl.id}`).dispatchEvent(new Event('change')); await wait();
        out.scopeBack = [gl.scope === undefined, G.presScores(p, m1)[gl.id]];
        // Gruppen bearbeiten: neue Gruppe, Person hinzufügen und herausnehmen, löschen
        [...document.querySelectorAll('.grp-card .btn-ghost')].find((b) => b.textContent === '+ Gruppe').click(); await wait();
        const g4 = p.groups[3];
        const add = q(`grp-add-${g4.id}`);
        const free = add.options[1].value;
        add.value = free; add.dispatchEvent(new Event('change')); await wait();
        const added = [p.groups.length, g4.name, g4.members.slice()];
        [...document.querySelectorAll('.grp-chip .chip-x')].find((b) => b.getAttribute('aria-label').startsWith('Aus Gruppe 4')).click(); await wait();
        const removed = g4.members.length;
        [...document.querySelectorAll('.grp-row .icon-btn')].find((b) => b.getAttribute('aria-label') === 'Gruppe löschen: Gruppe 4').click(); await wait();
        out.edit = [added[0], added[1], added[2].length, removed, p.groups.length];
        // Ausdrucke
        const printed = (fn) => { fn(); const t = document.getElementById('print-root').textContent; document.body.classList.remove('printing'); return t; };
        const list = printed(() => NM.print.pres(c, a, 'list'));
        const sheet = printed(() => NM.print.pres(c, a, 'sheets', { sid: m1 }));
        const guide = printed(() => NM.print.presGuide({ title: 'X', criteria: p.criteria, groupMode: p.groupMode }));
        out.print = [list.includes('Gruppe 1') && list.includes(g1.topic), sheet.includes('Gruppe 1') && sheet.includes('für die Gruppe') && sheet.includes(g1.topic), guide.includes('für jede Person einzeln') && guide.includes('ganze Gruppe')];
        // Gruppen übernehmen in eine neue Bewertung
        const b = NM.model.newPres(c, 'HJ2', db.settings, p.criteria);
        b.name = 'Zweite Runde'; b.pres.groupMode = 'group'; b.pres.groups = [];
        c.assessments.push(b); NM.app.state.ui.presId[c.id] = b.id; NM.app.commit(); await wait();
        const imp = q('grp-import');
        imp.value = 'pres:' + a.id; imp.dispatchEvent(new Event('change')); await wait();
        out.import = [b.pres.groups.length, b.pres.groups.map((g) => g.members.length).join(), b.pres.groups.every((g) => !Object.keys(g.scores).length)];
        // Auflösen: Gruppenwerte werden Einzelbewertung, Noten bleiben gleich
        NM.app.state.ui.presId[c.id] = a.id; NM.app.rerender(); await wait();
        const before = c.students.map((s) => G.presResult(p, s.id, 'sek1').p).join();
        q('pres-mode').value = ''; q('pres-mode').dispatchEvent(new Event('change')); await wait();
        document.querySelector('dialog .btn-primary').click(); await wait();
        const after = c.students.map((s) => G.presResult(p, s.id, 'sek1').p).join();
        out.dissolve = [p.groupMode === undefined, p.groups === undefined, before === after, p.results[m1].topic === g1.topic, !document.querySelector('.grp-card')];
        NM.app.select({ tab: 'overview' }); await wait();
        return out; })()""")
    ok = bool(res) and res["start"] == ["mixed", 3, True, 3, True] and res["groupVal"][0] == 0 and res["groupVal"][1] == [0, 0, 0] \
        and res["personVal"] == [1, True] and res["personView"] == [True, True] and res["dev"] == [True, 2, True, False, 0] \
        and res["table"] == [True, True, True, True] and res["tableBack"] is False and res["scope"] == ["person", True] and res["scopeBack"] == [True, 0] \
        and res["edit"] == [4, "Gruppe 4", 1, 0, 3] and res["print"] == [True] * 3 and res["import"] == [3, "3,4,3", True] and res["dissolve"] == [True] * 5
    report("Gruppenpräsentationen: Gruppenwert für alle, Personenkriterien, Abweichung setzen/zurücksetzen, Tabelle, Gruppen bearbeiten/übernehmen, Druck, Auflösen ohne Notenänderung", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_groups_tab_check(br, base):
    print("Reiter Gruppen (Einteilung, Regeln, Abwesende, Fixieren, Verschieben, Puzzle, Beamer, Druck, Präsentation):")
    # Großes Fenster, damit beim Ziehen Start und Ziel gleichzeitig sichtbar sind
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1200, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db();
        const c = db.courses[0];
        const q = (k) => document.querySelector(`[data-focus-key="${k}"]`);
        const out = {};
        NM.app.select({ courseId: c.id, tab: 'groups' }); await wait();
        out.start = [document.querySelector('.picker-item.active .picker-name').textContent, document.querySelectorAll('.grp-box').length, !document.querySelector('.notice.warn'), document.querySelectorAll('.tab').length];
        // Neue Einteilung: je 4, leistungsgemischt
        document.querySelector('.picker-add').click(); await wait();
        q('grp-n').value = '4'; q('grp-n').dispatchEvent(new Event('input'));
        q('grp-mode').value = 'mixed';
        const preview = document.querySelector('dialog .small.muted').textContent;
        document.querySelector('dialog .btn-primary').click(); await wait();
        const set = c.groupSets[c.groupSets.length - 1];
        const all = () => set.groups.flatMap((g) => g.members);
        out.created = [preview.includes('12 Personen') && preview.includes('4 · 4 · 4'), set.groups.map((g) => g.members.length).join(), new Set(all()).size, set.opts.mode, NM.app.state.ui.groupSetId[c.id] === set.id, NM.groups.check(set.groups, c.groupRules).apart.length];
        // Abwesend: beim Neuwürfeln ausgelassen
        const away = c.students[2].id;
        document.querySelector('.grp-away').open = true; await wait();
        q('away-' + away).click(); await wait();
        q('gs-roll').click(); await wait();
        out.away = [all().includes(away), all().length, !!document.querySelector(`.grp-free [data-sid="${away}"]`)];
        // Fixieren: Gruppe bleibt beim Neuwürfeln
        const g0 = set.groups[0];
        q('gb-lock-' + g0.id).click(); await wait();
        const keep = g0.members.join();
        for (let i = 0; i < 3; i++) { q('gs-roll').click(); await wait(100); }
        out.lock = [g0.locked, set.groups[0].members.join() === keep, set.groups.length];
        // Anklicken: verschieben und tauschen
        const [ga, gb] = [set.groups[1], set.groups[2]];
        const x = ga.members[0];
        q(`gp-${set.id}-${x}`).click(); await wait();
        document.querySelector(`.grp-box[data-group="${gb.id}"]`).click(); await wait();
        const moved = gb.members.includes(x) && !ga.members.includes(x);
        const [y, z] = [ga.members[0], gb.members[0]];
        q(`gp-${set.id}-${y}`).click(); await wait(); q(`gp-${set.id}-${z}`).click(); await wait();
        out.click = [moved, ga.members.includes(z) && gb.members.includes(y)];
        // Ziehen und Ablegen
        // Ziehen per Pointer-Events (wie im Sitzplan): auf eine Gruppe = verschieben, auf eine Person = tauschen, Lücke = nichts
        const center = (el) => { const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
        const drag = async (el, toEl, at) => {
            (toEl || el).scrollIntoView({ block: 'center' }); await wait(50);
            const [x0, y0] = center(el);
            el.dispatchEvent(new PointerEvent('pointerdown', { clientX: x0, clientY: y0, button: 0, bubbles: true }));
            document.dispatchEvent(new PointerEvent('pointermove', { clientX: x0 + 10, clientY: y0 + 10, bubbles: true }));
            const [x1, y1] = at || center(toEl);
            document.dispatchEvent(new PointerEvent('pointermove', { clientX: x1, clientY: y1, bubbles: true }));
            const ghost = !!document.querySelector('.grp-ghost');
            const marked = toEl ? toEl.classList.contains('drag-over') || !!toEl.closest('.drag-over') : null;
            document.dispatchEvent(new PointerEvent('pointerup', { clientX: x1, clientY: y1, bubbles: true }));
            await wait();
            return [ghost, marked];
        };
        const chipOf = (sid) => q(`gp-${set.id}-${sid}`);
        const boxOf = (g) => document.querySelector(`.grp-box[data-group="${g.id}"]`);
        const [gh1, mk1] = await drag(chipOf(y), boxOf(ga).querySelector('.grp-task'));
        const movedA = ga.members.includes(y) && !gb.members.includes(y) && !ga.task;
        const [u, v] = [ga.members[0], gb.members[0]];
        await drag(chipOf(u), chipOf(v));
        const swapped = ga.members.includes(v) && gb.members.includes(u);
        const before = JSON.stringify(set.groups.map((g) => g.members));
        const gr = document.querySelector('.grp-set .grp-grid').getBoundingClientRect();
        await drag(chipOf(u), null, [gr.right - 2, gr.bottom + 200]);
        out.drag = [gh1, mk1, movedA, swapped, JSON.stringify(set.groups.map((g) => g.members)) === before, !document.querySelector('.grp-ghost, .drag-over'), !document.body.classList.contains('grp-dragging')];
        // Name und Auftrag
        q('gb-task-' + ga.id).value = 'Plakat gestalten'; q('gb-task-' + ga.id).dispatchEvent(new Event('change')); await wait();
        q('gb-name-' + ga.id).value = 'Team Rot'; q('gb-name-' + ga.id).dispatchEvent(new Event('change')); await wait();
        out.edit = [ga.task, ga.name];
        // Regel „nicht zusammen“ für zwei in derselben Gruppe → Warnung
        document.querySelector('.grp-rules').open = true; await wait();
        // Paar ohne bestehende Regel (nach dem Ziehen kann zufällig das Regelpaar der Demo in Gruppe A stehen)
        const known = (x, y) => c.groupRules.apart.concat(c.groupRules.together).some((r) => r.includes(x) && r.includes(y));
        const pairs = ga.members.flatMap((x, i) => ga.members.slice(i + 1).map((y) => [x, y]));
        const [p1, p2] = pairs.find(([x, y]) => !known(x, y));
        q('rule-apart-a').value = p1; q('rule-apart-b').value = p2; q('rule-apart-add').click(); await wait();
        out.rule = [c.groupRules.apart.length, document.querySelector('.notice.warn') && document.querySelector('.notice.warn').textContent.includes('Nicht zusammen')];
        q('gb-lock-' + g0.id).click(); await wait();
        q('gs-roll').click(); await wait();
        out.ruleRoll = NM.groups.check(set.groups, c.groupRules).apart.length;
        // Beamer: Gruppen groß, ohne Noten und Regeln
        q('gs-beamer').click(); await wait();
        const bm = document.querySelector('.grp-beamer');
        out.beamer = [!!bm, bm.querySelectorAll('.grp-tile').length === set.groups.length, !bm.textContent.includes('Ø'), !bm.textContent.includes('Nicht zusammen')];
        // Schrift füllt den Bildschirm, ohne zu scrollen; Fotos und Nachnamen per Umschalter
        const grid = bm.querySelector('.grp-beamer-grid');
        const s0 = c.students.find((x) => x.id === set.groups.find((g) => g.members.length).members[0]);
        const tileText = () => bm.querySelector('.grp-tile').textContent;
        out.beamerFit = [parseFloat(grid.style.fontSize) >= 24, grid.scrollHeight <= grid.clientHeight + 1];
        bm.querySelector('[data-beamer-toggle="photos"]').click(); await wait();
        bm.querySelector('[data-beamer-toggle="last"]').click(); await wait();
        out.beamerToggle = [bm.querySelectorAll('.grp-photo').length === all().length, !tileText().includes(s0.last), tileText().includes(s0.first), NM.app.state.ui.groupBeamer.photos, NM.app.state.ui.groupBeamer.last, grid.scrollHeight <= grid.clientHeight + 1];
        bm.querySelector('[data-beamer-toggle="photos"]').click(); bm.querySelector('[data-beamer-toggle="last"]').click(); await wait();
        out.beamerBack = [bm.querySelectorAll('.grp-photo').length, tileText().includes(s0.last)];
        bm.querySelector('[data-beamer-close]').click(); await wait();
        // Druck
        document.querySelector('[data-print-menu]').click(); await wait();
        out.menu = [...document.querySelectorAll('dialog .print-option')].map((o) => o.dataset.print);
        document.querySelector('dialog .print-option[data-print="list"]').click(); await wait();
        const txt = document.getElementById('print-root').textContent;
        out.print = [document.title.endsWith('Gruppeneinteilung'), document.querySelectorAll('#print-root .p-grp').length === set.groups.length, !txt.includes('Ø')];
        document.body.classList.remove('printing');
        // Anzeige in der App: Fotos und Nachnamen umschalten
        const first = c.students.find((x) => x.id === set.groups[0].members[0]);
        const chipText = () => q(`gp-${set.id}-${first.id}`).textContent;
        q('gv-photos').click(); await wait(); q('gv-last').click(); await wait();
        out.view = [document.querySelectorAll('.grp-set .grp-person .grp-photo').length > 0, chipText().includes(first.first), !chipText().includes(first.last), NM.app.state.ui.groupView.photos, NM.app.state.ui.groupView.last];
        q('gv-photos').click(); await wait(); q('gv-last').click(); await wait();
        out.viewBack = [document.querySelectorAll('.grp-set .grp-photo').length, chipText().includes(first.last)];
        // Gruppenpuzzle: Expertengruppen erscheinen unter den Stammgruppen (gleiche Einteilung, kein eigener Eintrag)
        const pickers = document.querySelectorAll('.picker-item:not(.picker-add)').length;
        q('gs-experts').click(); await wait();
        const ex = c.groupSets[c.groupSets.length - 1];
        const exCard = document.querySelector('.grp-experts');
        out.puzzle = [ex.homeId === set.id, ex.groups.length === Math.max(...set.groups.map((g) => g.members.length)), ex.groups[0].members.length === set.groups.length, !!exCard && exCard.querySelectorAll('.grp-box').length === ex.groups.length, document.querySelectorAll('.picker-item:not(.picker-add)').length === pickers, !q('gs-experts'), !!document.querySelector('.grp-set .grp-letter')];
        // Stammgruppen ändern → Hinweis, „Neu verteilen“ passt an (Teilthema bleibt)
        q('gb-task-' + ex.groups[0].id).value = 'Text A'; q('gb-task-' + ex.groups[0].id).dispatchEvent(new Event('change')); await wait();
        const [h0, h1] = [set.groups[0], set.groups[1]];
        [h0.members[0], h1.members[1]] = [h1.members[1], h0.members[0]]; NM.app.commit(); await wait();
        const stale = !!document.querySelector('.grp-experts .notice.warn');
        q('ex-rebuild').click(); await wait();
        out.rebuild = [stale, !document.querySelector('.grp-experts .notice.warn'), ex.groups[0].task, c.groupSets.filter((x) => x.homeId === set.id).length];
        // Anzahl der Teilthemen ändern: bleibt beim Neu verteilen, Namen und Teilthemen bleiben, Buchstaben in den Stammgruppen passen
        q('gb-name-' + ex.groups[1].id).value = 'Profis B'; q('gb-name-' + ex.groups[1].id).dispatchEvent(new Event('change')); await wait();
        q('ex-count').value = '4'; q('ex-count').dispatchEvent(new Event('change')); await wait();
        const n4 = [ex.groups.length, ex.groups.map((g) => g.name).join(), ex.groups.flatMap((g) => g.members).length === set.groups.flatMap((g) => g.members).length];
        q('ex-rebuild').click(); await wait();
        const letterOk = [...document.querySelectorAll('.grp-set:not(.grp-experts) .grp-person')].every((el) => { const l = el.querySelector('.grp-letter'); const i = ex.groups.findIndex((g) => g.members.includes(el.dataset.sid)); return !l || l.textContent === NM.groups.letter(i); });
        q('ex-add').click(); await wait();
        out.count = [...n4, ex.groups.length, ex.groups[1].name, ex.groups[0].task, letterOk, ex.groups[4].name];
        ex.groups.pop(); NM.app.commit(); await wait();
        // Beamer: Umschalter Stamm-/Expertengruppen
        q('gs-beamer').click(); await wait();
        const bm2 = document.querySelector('.grp-beamer');
        const t1 = bm2.querySelector('h1').textContent;
        bm2.querySelector('[data-beamer-which="experts"]').click(); await wait();
        out.beamerExperts = [t1.startsWith(set.name), bm2.querySelector('h1').textContent.includes('Expertengruppen'), bm2.querySelectorAll('.grp-tile').length === ex.groups.length];
        bm2.querySelector('[data-beamer-close]').click(); await wait();
        q('ex-beamer').click(); await wait();
        out.beamerExperts.push(document.querySelector('.grp-beamer h1').textContent.includes('Expertengruppen'));
        document.querySelector('[data-beamer-close]').click(); await wait();
        // In eine Präsentation übernehmen (Einzel → Gruppen, Auftrag → Thema)
        NM.app.state.ui.groupSetId[c.id] = 'gs1'; NM.app.rerender(); await wait();
        const pres = c.assessments.find((a) => a.name === 'Referat Statistik');
        q('gs-to-pres').value = pres.id; q('gs-to-pres').dispatchEvent(new Event('change')); await wait();
        out.toPres = [pres.pres.groupMode, pres.pres.groups.length, pres.pres.groups[0].topic, pres.pres.groups[0].members.length];
        // Präsentation: Gruppen aus einer Einteilung übernehmen
        const gp = c.assessments.find((a) => a.name === 'HA vorstellen');
        gp.pres.groupMode = 'group'; gp.pres.groups = [];
        NM.app.state.ui.half[c.id] = 'HJ2'; NM.app.state.ui.presId[c.id] = gp.id;
        NM.app.select({ tab: 'pres' }); await wait();
        const imp = q('grp-import');
        out.importOpts = [...imp.querySelectorAll('optgroup')].map((g) => g.label);
        imp.value = 'set:gs1'; imp.dispatchEvent(new Event('change')); await wait();
        out.fromSet = [gp.pres.groups.length, gp.pres.groups[1].topic];
        NM.app.select({ tab: 'groups' }); await wait();
        return out; })()""")
    ok = bool(res) and res["start"] == ["Stationenlernen Prozent", 4, True, 11] and res["created"] == [True, "4,4,4", 12, "mixed", True, 0] \
        and res["away"] == [False, 11, True] and res["lock"] == [True, True, 3] and res["click"] == [True, True] and res["drag"] == [True] * 7 \
        and res["edit"] == ["Plakat gestalten", "Team Rot"] and res["rule"] == [2, True] and res["ruleRoll"] == 0 and res["beamer"] == [True] * 4 and res["beamerFit"] == [True, True] and res["beamerToggle"] == [True, True, True, True, False, True] and res["beamerBack"] == [0, True] \
        and res["menu"] == ["list", "cards"] and res["print"] == [True] * 3 and res["puzzle"] == [True] * 7 and res["view"] == [True, True, True, True, False] and res["viewBack"] == [0, True] \
        and res["rebuild"] == [True, True, "Text A", 1] and res["count"] == [4, "Experten A,Profis B,Experten C,Experten D", True, 5, "Profis B", "Text A", True, "Experten E"] and res["beamerExperts"] == [True] * 4 \
        and res["toPres"] == ["mixed", 4, "Station 1: Grundwert", 3] and res["importOpts"][0].startswith("Gruppeneinteilungen") and res["fromSet"] == [4, "Station 2: Prozentwert"]
    br.call("Emulation.clearDeviceMetricsOverride")
    report("Gruppen: Einteilung (Größe, leistungsgemischt), Abwesende, Fixieren, Anklicken/Ziehen, Auftrag, Regel mit Warnung, Beamer ohne Noten, Druck, Gruppenpuzzle, Übernahme in Präsentation", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_moodle_check(br, base):
    print("Moodle-Import (Dialog, Übernahme, Ausdruck):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async (answers, grades) => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const c = NM.app.db().courses[0];
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const click = (t, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.includes(t)).click();
        const pick = async (files) => {
            const inp = document.querySelector('dialog input[type=file]');
            const dt = new DataTransfer();
            files.forEach(([name, text]) => dt.items.add(new File([text], name, { type: 'text/csv' })));
            inp.files = dt.files; inp.dispatchEvent(new Event('change')); await wait(400);
        };
        const out = {};
        out.noPickerButton = ![...document.querySelectorAll('.picker-item')].some((b) => b.textContent.includes('Moodle'));
        // In einen bestehenden Test mit Punkten: Ersetzen nicht vorausgewählt, Warnung erst mit Haken
        const half = NM.app.currentHalf(c);
        const old = c.assessments.find((x) => x.kind === 'test' && x.half === half && !NM.grades.hasParts(x.test) && Object.keys(x.test.results).length);
        NM.app.state.ui.testId[c.id] = old.id; NM.app.rerender(); await wait();
        const oldTasks = old.test.tasks.length;
        click('Moodle-CSV'); await wait();
        const rep = () => document.querySelector('dialog [data-moodle-replace]');
        const warn = () => !document.querySelector('dialog .alert-danger').hidden;
        out.keep = [rep().checked, warn()];
        rep().checked = true; rep().dispatchEvent(new Event('change')); out.keep.push(warn());
        rep().checked = false; rep().dispatchEvent(new Event('change'));
        await pick([['10a-HÜ Test-Antworten.csv', answers], ['10a-HÜ Test-Bewertungen.csv', grades]]);
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.keep.push(old.test.tasks.length - oldTasks, old.name !== 'HÜ Test');
        // Neuer Test: A1/A2 werden ersetzt, Bezeichnung und Datum aus Moodle
        const n = c.assessments.length;
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        out.replaceDefault = rep().checked;
        await pick([['10a-HÜ Test-Antworten.csv', answers], ['10a-HÜ Test-Bewertungen.csv', grades]]);
        out.rows = document.querySelectorAll('dialog tbody tr').length;
        out.name = document.querySelector('dialog input.input:not([type=file])').value;
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.newButton = [...document.querySelectorAll('.card-head button')].some((b) => b.textContent.includes('Moodle-CSV'));
        const a = c.assessments[c.assessments.length - 1];
        const sid = (last) => c.students.find((s) => s.last === last).id;
        const r = (last) => NM.grades.testResult(a.test, sid(last), 'sek1');
        out.test = [c.assessments.length - n, a.name, a.test.tasks.map((t) => t.name).join(), a.test.precision, r('Becker').score, r('Demir').score, (a.test.results[sid('Fischer')] || {}).status, a.test.moodle.files.length];
        out.card = !!document.querySelector('.card h2') && [...document.querySelectorAll('.card h2')].some((x) => x.textContent === 'Moodle');
        // Ausdruck mit und ohne Note
        NM.print.moodle(c, a, { withGrade: true }); await wait();
        const root = document.getElementById('print-root');
        out.printGrade = [root.querySelectorAll('.p-page').length, !!root.querySelector('.p-mr-grade'), root.textContent.includes('Hauptstadt?'), root.querySelectorAll('tr.p-mr-part').length, root.textContent.includes('sehr gut'), root.querySelectorAll('.p-mr-sign').length];
        NM.print.moodle(c, a, { withGrade: false, sid: sid('Demir') }); await wait();
        out.printNoGrade = [root.querySelectorAll('.p-page').length, !!root.querySelector('.p-mr-grade'), root.textContent.includes('1,5 / 2'), root.textContent.includes('Unterschrift Lehrkraft')];
        document.body.classList.remove('printing');
        // Erneut importieren: nur Bewertungen, Demir korrigiert
        NM.app.rerender(); await wait();
        click('Erneut importieren'); await wait();
        await pick([['10a-HÜ Test-Bewertungen.csv', grades.replace('"1,50","0,50",1', '"2,00",1,1')]]);
        document.querySelector('dialog .btn-primary').click(); await wait();
        out.reimport = [c.assessments.length - n, r('Demir').score, a.test.moodle.answers[sid('Demir')][a.test.tasks[0].id].a];
        return out; })(%s, %s)""" % (json.dumps(MOODLE_ANSWERS), json.dumps(MOODLE_GRADES)))
    ok = bool(res) and res["noPickerButton"] and res["keep"] == [False, False, True, 2, True] and res["replaceDefault"] is True and res["newButton"] is False \
        and res["rows"] == 3 and res["name"] == "HÜ Test" and res["test"] == [1, "HÜ Test", "F1,F2", 0.5, 2, 1.5, "fehlt", 2] \
        and res["card"] and res["printGrade"] == [2, True, True, 1, True, 2] and res["printNoGrade"] == [1, False, True, True] and res["reimport"] == [1, 2, "5"]
    report("Moodle: Import im Test (Aufgaben ersetzen/behalten), Zuordnung, „fehlt“, Ausdruck mit/ohne Note, erneuter Import", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_ka_import_check(br, base):
    print("Aufgaben aus der Begleitdatei einer Klassenarbeit (2.23):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    ka = json.dumps({
        "format": "ordonota-ka-aufgaben", "formatVersion": 1, "katalog": {"id": "mathe-sek1", "version": 1},
        "arbeit": {"name": "KA 3 – Quadratische Funktionen", "bereich": "ka"},
        "teile": [{"name": "Ohne Hilfsmittel"}, {"name": "Mit Hilfsmitteln"}],
        "aufgaben": [
            {"name": "1a", "punkte": 3, "teil": 0, "kompetenzen": ["M-L3", "M-K5"]},
            {"name": "1b", "punkte": 4.5, "teil": 0, "kompetenzen": ["M-L3"]},
            {"name": "2", "punkte": 8, "teil": 1, "kompetenzen": ["M-K4", "M-K9"]},
            {"name": "Bonus", "punkte": 2, "bonus": True, "teil": 1},
        ],
    }, ensure_ascii=False)
    res = br.eval("""(async (ka) => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const pick = async (name, text) => {
            const inp = document.querySelector('dialog input[type=file]');
            const dt = new DataTransfer(); dt.items.add(new File([text], name, { type: 'application/json' }));
            inp.files = dt.files; inp.dispatchEvent(new Event('change')); await wait(400);
        };
        const q = (sel) => document.querySelector('dialog ' + sel);
        const db = NM.app.db(), out = {};
        const c = db.courses.find((x) => x.klasse === '8b');
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const n0 = c.assessments.length;
        // Neuer Test aus der KA-Datei; zuerst eine falsche Datei
        document.querySelector('[data-ka-new]').click(); await wait();
        await pick('falsch.json', '{"format":"x"}');
        out.err = !!q('[data-ka-error]') && !q('[data-ka-summary]');
        await pick('KA 3 (Aufgaben).json', ka);
        out.noNull = !/\bnull\b/.test(q('[data-ka-plan]').textContent);
        out.dialog = [(q('[data-ka-summary]') || {}).textContent || '', document.querySelectorAll('dialog [data-ka-plan] tbody tr').length, [...document.querySelectorAll('dialog [data-ka-unknown]')].map((x) => x.dataset.kaUnknown).join()];
        const sel = q('[data-ka-unknown="M-K9"] select');
        sel.value = 'map:M-K3'; sel.dispatchEvent(new Event('change')); await wait();
        q('.btn-primary').click(); await wait(400);
        const a = c.assessments[c.assessments.length - 1];
        out.created = [c.assessments.length === n0 + 1, a.name, a.cat, a.test.parts.map((x) => x.name).join(), a.test.tasks.map((t) => t.name + ':' + t.max + ':' + (t.competencies || []).join('+')).join('|'), a.test.precision, a.test.tasks[3].bonus === true];
        out.shown = [NM.app.state.ui.testId[c.id] === a.id, !!document.querySelector('[data-ka-import]')];
        // Punkte eintragen, dann nur Kompetenzen übernehmen
        const s0 = c.students[0];
        a.test.results[s0.id] = { scores: { [a.test.tasks[0].id]: 2 } };
        a.test.tasks[1].name = 'Aufgabe 1b'; a.test.tasks[2].name = 'A2';
        NM.app.rerender(); await wait();
        document.querySelector('[data-ka-import]').click(); await wait();
        const ka2 = JSON.parse(ka); ka2.aufgaben[0].kompetenzen = ['M-K1']; ka2.aufgaben[1].kompetenzen = ['M-K2'];
        await pick('KA 3 (Aufgaben).json', JSON.stringify(ka2));
        out.compOnly = [!!q('[data-ka-comp-only]'), q(`[data-ka-pick="${a.test.tasks[1].id}"]`).value, q(`[data-ka-pick="${a.test.tasks[2].id}"]`).value];
        q('.btn-primary').click(); await wait(400);
        out.after = [a.test.tasks.map((t) => t.name + ':' + (t.competencies || []).join('+')).join('|'), a.test.results[s0.id].scores[a.test.tasks[0].id], a.test.tasks.length];
        // Kurs ohne Katalog: Vorlage aus der Datei übernehmen, neuer Test ohne Teile
        delete c.catalogId; c.catalogHintOff = true;
        NM.app.rerender(); await wait();
        document.querySelector('[data-ka-new]').click(); await wait();
        const ka3 = JSON.parse(ka); delete ka3.teile; ka3.aufgaben.forEach((x) => delete x.teil); ka3.aufgaben[2].kompetenzen = ['M-K4'];
        await pick('KA 4 (Aufgaben).json', JSON.stringify(ka3));
        out.useCat = !!q('[data-ka-use-cat]') && q('[data-ka-use-cat]').checked;
        q('.btn-primary').click(); await wait(400);
        const b = c.assessments[c.assessments.length - 1];
        out.newCat = [!!c.catalogId, !b.test.parts, b.test.tasks[2].competencies.join(), [...document.querySelectorAll('.tabs .tab')].some((x) => x.dataset.tab === 'competencies')];
        return out; })(%s)""" % json.dumps(ka))
    ok = bool(res) and res["err"] and res["noNull"] and res["dialog"][0].startswith("✓ „KA 3 – Quadratische Funktionen“: 4 Aufgaben, 15,5 Punkte + 2 Bonus") \
        and res["dialog"][1] == 4 and res["dialog"][2] == "M-K9" \
        and res["created"] == [True, "KA 3 – Quadratische Funktionen", "ka", "Ohne Hilfsmittel,Mit Hilfsmitteln", "1a:3:M-L3+M-K5|1b:4.5:M-L3|2:8:M-K4+M-K3|Bonus:2:", 0.5, True] \
        and res["shown"] == [True, True] and res["compOnly"] == [True, "1", ""] \
        and res["after"] == ["1a:M-K1|Aufgabe 1b:M-K2|A2:M-K4+M-K3|Bonus:", 2, 4] and res["newCat"] == [True, True, "M-K4", True]
    report("KA-Datei: neuer Test mit Teilen, Bonus, Kompetenzen; mit Punkten nur Kompetenzen; Kurs ohne Katalog", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_moodle_comp_check(br, base):
    print("Moodle-Import mit Begleitdatei (Kompetenzen):")
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async (answers, grades, comp1, comp2, zAnswers, zGrades, zComp) => {
        const wait = (ms = 200) => new Promise((r) => setTimeout(r, ms));
        const click = (t, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.includes(t)).click();
        const pick = async (files) => {
            const inp = document.querySelector('dialog input[type=file]');
            const dt = new DataTransfer();
            files.forEach(([name, text]) => dt.items.add(new File([text], name, { type: 'text/plain' })));
            inp.files = dt.files; inp.dispatchEvent(new Event('change')); await wait(400);
        };
        const q = (sel) => document.querySelector('dialog ' + sel);
        const out = {};
        const db = NM.app.db();
        const c = db.courses.find((x) => x.klasse === '8b');
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        await pick([['K-Antworten.csv', answers], ['K-Bewertungen.csv', grades], ['Moodle-Test – Probe (Kompetenzen).json', comp1]]);
        out.dialog = [document.querySelectorAll('dialog [data-comp-row]').length, q('[data-comp-frage="1"]').value, q('[data-comp-frage="2"]').value,
            [...document.querySelectorAll('dialog [data-comp-unknown]')].map((x) => x.dataset.compUnknown).join(), !!q('[data-moodle-pending]'), (q('[data-moodle-pending]') || {}).textContent || ''];
        const sel = q('[data-comp-unknown="M-K2.1"] select');
        sel.value = 'add:K'; sel.dispatchEvent(new Event('change')); await wait();
        q('.btn-primary').click(); await wait();
        const a = c.assessments[c.assessments.length - 1];
        const cat = NM.competencies.forCourse(db, c);
        out.applied = [a.test.tasks.map((t) => (t.competencies || []).join('+')).join('|'), !!NM.competencies.find(cat, 'M-K2.1'), a.test.moodle.files.map((f) => f.kind).sort().join()];
        // Nachträglich über die Karte „Moodle“: nur die Begleitdatei, F1 bekommt andere Kompetenzen
        NM.app.rerender(); await wait();
        document.querySelector('[data-comp-companion]').click(); await wait();
        await pick([['Moodle-Test – Probe (Kompetenzen).json', comp2]]);
        out.replaced = (q('[data-comp-row="1"]') || {}).textContent || '';
        q('.btn-primary').click(); await wait();
        out.after = [a.test.tasks[0].competencies.join('+'), a.test.moodle.files.filter((f) => f.kind === 'komp').length, a.test.moodle.files.length];
        // Kurs ohne Katalog: Katalog der Begleitdatei für den Kurs übernehmen (die Demo hat nur einen Sek-I-Kurs)
        const c0 = c;
        delete c0.catalogId; NM.app.rerender(); await wait();
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        // seit 2.26.1 in zwei Zügen: erst die CSVs, dann die Begleitdatei – die CSVs bleiben
        await pick([['K-Antworten.csv', answers], ['K-Bewertungen.csv', grades]]);
        await pick([['Moodle-Test – Probe (Kompetenzen).json', comp1]]);
        out.twoSteps = [document.querySelectorAll('dialog [data-comp-row]').length, document.querySelector('dialog').textContent.includes('✓ Begleitdatei mit Kompetenzen'), / · [1-9]\\d* Person/.test(document.querySelector('dialog').textContent)];
        out.useCat = !!(q('[data-comp-use-cat]') || {}).checked;
        q('.btn-primary').click(); await wait();
        out.c0 = [c0.catalogId, c0.assessments[c0.assessments.length - 1].test.tasks[1].competencies.join('+')];
        // 2.40: Zufallsfrage – F1 mit zwei Texten (Varianten a1/a2 mit gleichen Kompetenzen), F2 mit Varianten ohne gleiche Kompetenzen
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        await pick([['Z-Antworten.csv', zAnswers], ['Z-Bewertungen.csv', zGrades], ['Moodle-Test – Zufall (Kompetenzen).json', zComp]]);
        const row = (n) => q(`[data-comp-row="${n}"]`);
        out.random = [!!q('[data-comp-random="1"]') && q('[data-comp-random="1"]').textContent, q('[data-comp-frage="1"]').value, row(1).classList.contains('comp-unmatched'),
            row(1).querySelector('.comp-chips').textContent, !!q('[data-comp-random="2"]'), q('[data-comp-frage="2"]').value, row(2).querySelector('.comp-status').textContent];
        q('.btn-primary').click(); await wait();
        out.randomApplied = c0.assessments[c0.assessments.length - 1].test.tasks.map((t) => (t.competencies || []).join('+')).join('|');
        return out; })(%s, %s, %s, %s, %s, %s, %s)""" % (json.dumps(KOMP_ANSWERS), json.dumps(KOMP_GRADES), json.dumps(komp_companion(["M-L1", "M-K2.1"])), json.dumps(komp_companion(["M-K1"])),
        json.dumps(KOMP_Z_ANSWERS), json.dumps(KOMP_Z_GRADES), json.dumps(KOMP_Z_COMP)))
    ok = bool(res) and res["dialog"][:5] == [2, "1", "0", "M-K2.1", True] and "F2 bei 1 Person" in res["dialog"][5] \
        and res["applied"] == ["M-L1+M-K2.1|M-K1", True, "answers,grades,komp"] \
        and "ersetzt: M-L1, M-K2.1" in res["replaced"] and res["after"] == ["M-K1", 1, 3] \
        and res["useCat"] is True and res["c0"] == ["mathe-sek1", "M-K1"] and res["twoSteps"] == [2, True, True] \
        and res["random"] == ["Zufallsfrage (2 Varianten), gleiche Kompetenzen: GW10-07a1, GW10-07a2", "0", False, "M-L3M-K1", False, "", "verschiedene Texte (Zufallsfrage?)"] \
        and res["randomApplied"] == "M-L3+M-K1|" 
    report("Moodle mit Begleitdatei: Abgleich, unbekannte Kennung aufnehmen, „Bewertung notwendig“, nachträglich zuordnen, Katalog übernehmen, Dateien in zwei Zügen, Zufallsfrage mit gleichen Kompetenzen", ok and not br.errors, str(res) + "; ".join(br.errors))


def run_ai_prompt_check(br, base):
    print("Anleitung für eine KI und eingefügter Text (2.29):")
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    ka = json.dumps({
        "format": "ordonota-ka-aufgaben", "formatVersion": 1, "katalog": {"id": "mathe-sek1", "version": 1},
        "arbeit": {"name": "KA 5 – Prozent", "bereich": "ka"},
        "aufgaben": [{"name": "1", "punkte": 4, "kompetenzen": ["M-L1", "M-K5"]}, {"name": "2", "punkte": 3.5, "kompetenzen": ["M-L1"]}],
    }, ensure_ascii=False, indent=2)
    res = br.eval("""(async (ka, answers, grades, comp1, comp2) => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        const click = (t, root = document) => [...root.querySelectorAll('button')].find((b) => b.textContent.includes(t)).click();
        const pick = async (files) => {
            const inp = document.querySelector('dialog input[type=file]');
            const dt = new DataTransfer();
            files.forEach(([name, text]) => dt.items.add(new File([text], name, { type: 'text/plain' })));
            inp.files = dt.files; inp.dispatchEvent(new Event('change')); await wait(400);
        };
        const q = (sel) => document.querySelector('dialog ' + sel);
        const paste = async (text) => { const t = q('[data-ai-paste]'); t.value = text; t.dispatchEvent(new Event('input')); q('[data-ai-take]').click(); await wait(400); };
        const toasts = () => [...document.querySelectorAll('#toasts .toast')].map((x) => x.textContent).join(' | ');
        const db = NM.app.db(), out = {};
        const c = db.courses.find((x) => x.klasse === '8b');
        NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
        const n0 = c.assessments.length;
        // KA-Dialog: Abschnitt eingeklappt, Anleitung mit Katalog, Kopieren, Speichern
        document.querySelector('[data-ka-new]').click(); await wait();
        const help = q('[data-ai-help="ka"]');
        out.closed = !!help && !help.open;
        help.open = true; await wait();
        const prompt = q('[data-ai-prompt]').value;
        out.prompt = [prompt.includes('ordonota-ka-aufgaben'), prompt.includes('- M-K1: Mathematisch argumentieren'), prompt.includes('M-L5'), prompt.includes('1 bis 3 Kennungen'), q('[data-ai-prompt]').readOnly, help.textContent.includes('Geben Sie der KI nur die Aufgaben')];
        q('[data-ai-copy]').click(); await wait(400);
        out.copy = /Anleitung kopiert|Strg\\+C/.test(toasts());
        let saved = null; const dl = NM.util.download; NM.util.download = (name, text) => (saved = [name, text]);
        q('[data-ai-save]').click(); await wait();
        NM.util.download = dl;
        out.saved = !!saved && saved[0] === 'Anleitung KA-Datei für eine KI.txt' && saved[1] === prompt;
        // Leer, kaputt, dann mit Text drumherum
        await paste('');
        out.empty = !q('[data-ka-summary]') && toasts().includes('Bitte zuerst die Antwort der KI einfügen');
        await paste('Hier ist dein JSON: { "format": "ordonota-ka-aufgaben", ');
        out.broken = !!q('[data-ka-error]') && !q('[data-ka-summary]') && q('[data-ai-paste]').value.startsWith('Hier ist');
        await paste('Gern! Hier ist die Datei:\\n```json\\n' + ka + '\\n```\\nSag Bescheid, wenn du Änderungen brauchst.');
        out.ok = [(q('[data-ka-summary]') || {}).textContent || '', !q('[data-ka-error]'), (q('[data-sd-dropzone-file]') || {}).textContent || ''];
        out.dialogOpen = !!document.querySelector('dialog[open]');
        q('.modal-actions .btn-primary').click(); await wait(400);
        const a = c.assessments[c.assessments.length - 1];
        out.created = [c.assessments.length === n0 + 1, a.name, a.test.tasks.map((t) => t.name + ':' + t.max + ':' + (t.competencies || []).join('+')).join('|')];
        // Moodle-Import: Abschnitt mit Moodle-Anleitung, CSVs als Datei, Begleitdatei als eingefügter Text
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        const mh = q('[data-ai-help="moodle"]');
        out.moodleHelp = !!mh && !mh.open;
        mh.open = true;
        const mp = q('[data-ai-prompt]').value;
        out.moodlePrompt = [mp.includes('ordonota-moodle-kompetenzen'), mp.includes('textanfang'), mp.includes('Lückentexten'), mp.includes('- M-K1: ')];
        await pick([['K-Antworten.csv', answers], ['K-Bewertungen.csv', grades]]);
        await paste('```json\\n' + comp1 + '\\n```');
        out.moodle = [document.querySelectorAll('dialog [data-comp-row]').length, document.querySelector('dialog').textContent.includes('✓ Begleitdatei mit Kompetenzen'), / · [1-9]\\d* Person/.test(document.querySelector('dialog').textContent)];
        q('.modal-actions .btn-primary').click(); await wait(400);
        const m = c.assessments[c.assessments.length - 1];
        out.moodleApplied = [m.test.tasks.map((t) => (t.competencies || []).join('+')).join('|'), m.test.moodle.files.map((f) => f.kind + ':' + f.name).sort().join()];
        // Nachträglich „Kompetenzen zuordnen“ mit eingefügtem Text
        NM.app.rerender(); await wait();
        document.querySelector('[data-comp-companion]').click(); await wait();
        out.compHelp = !!q('[data-ai-help="moodle"]');
        await paste(comp2);
        out.replaced = (q('[data-comp-row="1"]') || {}).textContent || '';
        q('.modal-actions .btn-primary').click(); await wait(400);
        out.after = m.test.tasks[0].competencies.join('+');
        // Kurs ohne Katalog: KA-Dialog mit Anleitung ohne Kompetenzen, Moodle ohne Abschnitt
        delete c.catalogId; c.catalogHintOff = true; NM.app.rerender(); await wait();
        document.querySelector('[data-ka-new]').click(); await wait();
        const p2 = (q('[data-ai-prompt]') || {}).value || '';
        out.noCat = [!!q('[data-ai-help="ka"]'), !p2.includes('Kompetenzen (Katalog'), p2.includes('Lass „katalog“ und „kompetenzen“ weg')];
        click('Abbrechen', document.querySelector('dialog')); await wait();
        click('+ Neuer Test'); await wait();
        click('Moodle-CSV'); await wait();
        out.noCatMoodle = !q('[data-ai-help]');
        click('Abbrechen', document.querySelector('dialog')); await wait();
        out.noNull = true;
        return out; })(%s, %s, %s, %s, %s)""" % (json.dumps(ka), json.dumps(KOMP_ANSWERS), json.dumps(KOMP_GRADES), json.dumps(komp_companion(["M-L1", "M-K3"])), json.dumps(komp_companion(["M-K1"]))))
    ok = bool(res) and res["closed"] and res["prompt"] == [True] * 6 and res["copy"] and res["saved"] and res["empty"] and res["broken"] \
        and res["ok"][0].startswith("✓ „KA 5 – Prozent“: 2 Aufgaben, 7,5 Punkte") and res["ok"][1] and res["ok"][2] == "aus eingefügtem Text" and res["dialogOpen"] \
        and res["created"] == [True, "KA 5 – Prozent", "1:4:M-L1+M-K5|2:3.5:M-L1"] \
        and res["moodleHelp"] and res["moodlePrompt"] == [True] * 4 and res["moodle"] == [2, True, True] \
        and res["moodleApplied"][0] == "M-L1+M-K3|M-K1" and "komp:Begleitdatei (eingefügt).json" in res["moodleApplied"][1] \
        and res["compHelp"] and "ersetzt: M-L1, M-K3" in res["replaced"] and res["after"] == "M-K1" \
        and res["noCat"] == [True, True, True] and res["noCatMoodle"]
    report("KI-Anleitung: Abschnitt in KA-, Moodle- und Zuordnungsdialog, Kopieren, Speichern, eingefügter Text mit Text drumherum, Fehler, ohne Katalog", ok and not br.errors, str(res) + "; ".join(br.errors))
    # Schmal (390 px), hell und dunkel: Abschnitt offen, nichts läuft waagerecht über
    widths = []
    for theme in ("light", "dark"):
        br.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
        br.open(f"{base}/index.html?demo")
        br.wait(APP_READY, 30)
        widths.append(br.eval("""(async (theme) => {
            const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
            document.documentElement.dataset.theme = theme;
            const c = NM.app.db().courses.find((x) => x.klasse === '8b');
            NM.app.select({ courseId: c.id, tab: 'tests' }); await wait();
            document.querySelector('[data-ka-new]').click(); await wait();
            const help = document.querySelector('dialog [data-ai-help]'); help.open = true; await wait();
            const body = document.querySelector('dialog .modal-body');
            const over = [...help.querySelectorAll('*')].filter((e) => e.getBoundingClientRect().right > body.getBoundingClientRect().right + 1).length;
            return [body.scrollWidth <= body.clientWidth + 1, over]; })(%s)""" % json.dumps(theme)))
    br.call("Emulation.setDeviceMetricsOverride", width=1440, height=1000, deviceScaleFactor=1, mobile=False)
    report("KI-Abschnitt bei 390 px hell und dunkel ohne Überlauf", all(w and w[0] and w[1] == 0 for w in widths), str(widths))


def run_launcher_check(br, base):
    """Startprogramm (launcher/): Go-Tests, echter Server, App legt Datenbank an und speichert in den Ordner."""
    print("Startprogramm (launcher/):")
    go = shutil.which("go")
    if not go:
        print("  –     übersprungen: Go ist nicht installiert")
        return
    lroot = os.path.join(ROOT, "launcher")
    r = subprocess.run([go, "test", "./..."], cwd=lroot, capture_output=True, text=True)
    report("go test", r.returncode == 0, (r.stdout + r.stderr)[-500:])
    tmp = tempfile.mkdtemp(prefix="nm-launcher-")
    exe = os.path.join(tmp, "ordonota" + (".exe" if os.name == "nt" else ""))
    r = subprocess.run([go, "build", "-o", exe, "."], cwd=lroot, capture_output=True, text=True)
    report("Programm baut", r.returncode == 0, r.stderr[-500:])
    if r.returncode:
        shutil.rmtree(tmp, ignore_errors=True)
        return
    data, cfg = os.path.join(tmp, "Daten ä"), os.path.join(tmp, "cfg")
    os.makedirs(data)
    port = free_port()
    args = [exe, "--no-browser", "--port", str(port), "--config-dir", cfg, "--data", data, "--app-dir", ROOT]
    env = dict(os.environ, ORDONOTA_NO_DESKTOP="1")
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
    spec = importlib.util.spec_from_file_location("entschluesseln", os.path.join(ROOT, "tools", "entschluesseln.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    dbf, lockf = os.path.join(data, "notenmanager.nmdb"), os.path.join(data, "notenmanager.lock.json")

    def setting(path, password):
        """keepBackups aus der Datei (None, wenn nicht lesbar)."""
        try:
            with open(path, encoding="utf-8") as f:
                return tool.entschluesseln(json.load(f), password)["settings"]["keepBackups"]
        except Exception:
            return None

    def modal_with(title):
        return f"[...document.querySelectorAll('dialog.modal h2')].some((x) => x.textContent.includes({json.dumps(title)}))"

    def click_modal(label):
        br.eval(f"(() => {{ const d = [...document.querySelectorAll('dialog.modal')].pop(); [...d.querySelectorAll('button')].find((b) => b.textContent.trim() === {json.dumps(label)}).click(); return 1; }})()")
    try:
        url = proc.stdout.readline().strip()
        report("Server startet", url.startswith(f"http://127.0.0.1:{port}/start?t="), url)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info")
            report("Ohne Kennwort kein Zugriff", False, "Antwort 200")
        except urllib.error.HTTPError as e:
            report("Ohne Kennwort kein Zugriff", e.code == 401, str(e.code))
        second = subprocess.run(args, capture_output=True, text=True, env=env, timeout=10)
        report("Zweiter Start erkennt laufendes Programm", second.returncode == 0 and second.stdout.strip() == url, second.stdout + second.stderr)

        br.open(url)
        ok = br.wait("!!(window.NM && NM.app && NM.app.state.server && NM.app.state.store && document.querySelector('.auth-card input[type=password]'))", 30)
        report("App erkennt das Startprogramm", ok and br.eval("NM.app.state.store.name") == "Daten ä", "; ".join(br.errors))
        ver = br.eval("(document.querySelector('.auth-card .auth-version') || {}).textContent")
        report("Sperrbildschirm zeigt die Version", ver == "Version " + br.eval("NM.model.APP_VERSION"), str(ver))
        pw = "Prüf-Passwort 2026"
        # Entsperren ohne Datenbank → „Neue Datenbank anlegen“
        br.eval(f"(() => {{ const i = document.querySelector('.auth-card input[type=password]'); i.value = {json.dumps(pw)}; i.form.requestSubmit(); return 1; }})()")
        br.wait("document.querySelectorAll('.auth-card input[type=password]').length === 2", 20)
        br.eval(f"(() => {{ const [a, b] = document.querySelectorAll('.auth-card input[type=password]'); a.value = b.value = {json.dumps(pw)}; a.form.requestSubmit(); return 1; }})()")
        br.wait("!!document.querySelector('dialog.modal input[type=checkbox]')", 60)
        br.eval("(() => { const d = document.querySelector('dialog.modal'); d.querySelector('input[type=checkbox]').checked = true; d.querySelector('.btn-primary').click(); return 1; })()")
        # 2.34: Schritt „Was möchten Sie nutzen?“ – Vorlage „Nur Noten“, dann „Los geht’s“
        ok = br.wait("!!document.querySelector('[data-setup-done]') && document.querySelector('[data-preset=\"alles\"]').getAttribute('aria-checked') === 'true'", 30)
        br.eval("(async () => { document.querySelector('[data-preset=\"noten\"]').click(); await new Promise((r) => setTimeout(r, 100)); document.querySelector('[data-setup-done]').click(); return 1; })()")
        report("Anlegen: Schritt mit Vorlagen, „Alles“ vorausgewählt", ok, "; ".join(br.errors))
        ok = br.wait("!!document.getElementById('save-status')", 60)
        tabs_now = br.eval("[...document.querySelectorAll('.tabs .tab')].map((b) => b.dataset.tab).join()")
        report("Anlegen: Vorlage „Nur Noten“ gilt sofort", tabs_now == "course,tests,epo,overview,settings", str(tabs_now))
        for _ in range(50):
            if os.path.exists(dbf) and os.path.exists(lockf):
                break
            time.sleep(0.2)
        report("Datenbank und Lock im Ordner angelegt (ohne Rückfrage)", ok and os.path.exists(dbf) and os.path.exists(lockf), "; ".join(br.errors))
        with open(dbf, encoding="utf-8") as f:
            outer = json.load(f)
        inner = tool.entschluesseln(outer, pw)
        report("Datei mit Notfallwerkzeug lesbar", outer.get("format") == "notenmanager-db" and "schema" in inner)
        report("Anlegen: Vorlage gespeichert", inner.get("settings", {}).get("modules") == {"moodle": False, "scripto": False} and inner.get("settings", {}).get("tabs", {}).get("draw") is False, str(inner.get("settings", {}).get("modules")))
        br.eval("NM.app.state.db.settings.keepBackups = 7; NM.app.commit(); 1")
        def saved():
            return setting(dbf, pw) == 7
        for _ in range(40):
            time.sleep(0.25)
            if saved():
                break
        report("Änderung wird in den Ordner gespeichert", saved())
        # Anderes Gerät ändert die Datei → Konflikt-Dialog statt Überschreiben
        time.sleep(0.05)
        os.utime(dbf, None)
        br.eval("NM.app.state.db.settings.keepBackups = 8; NM.app.commit(); 1")
        ok = br.wait("[...document.querySelectorAll('dialog.modal h2')].some((x) => x.textContent.includes('extern geändert'))", 15)
        report("Externe Änderung erkannt (Konflikt-Dialog)", ok and saved() and not br.errors, "; ".join(br.errors))
        click_modal("Überschreiben")
        ok = False
        for _ in range(40):
            time.sleep(0.25)
            if setting(dbf, pw) == 8:
                ok = True
                break
        names = br.eval("NM.app.state.store.listBackups()")
        report("Überschreiben speichert, alter Stand als Sicherung", ok and isinstance(names, list) and len(names) >= 1, str(names))

        # Aus Datei wiederherstellen: Kopie mit anderem Passwort, das eigene Passwort bleibt
        other = "Anderes Passwort 123"
        br.eval(f"""(async () => {{ const db = JSON.parse(JSON.stringify(NM.app.state.db)); db.settings.keepBackups = 3;
            const r = await NM.crypto.Vault.create({json.dumps(other)}); const obj = await r.vault.seal(db, {{ savedAt: 'kopie' }});
            window.__kopie = JSON.stringify(obj);
            NM.util.pickFile = async () => new File([window.__kopie], 'kopie.nmdb'); return 1; }})()""")
        br.eval("NM.app.select({ tab: 'settings' }); 1")
        br.wait("[...document.querySelectorAll('button')].some((b) => b.textContent === 'Aus Datei wiederherstellen …')", 10)
        br.eval("[...document.querySelectorAll('button')].find((b) => b.textContent === 'Aus Datei wiederherstellen …').click(); 1")
        br.wait(modal_with("Aus Datei wiederherstellen"), 10)
        click_modal("Wiederherstellen")
        br.wait("!!document.querySelector('dialog.modal input[type=password]')", 30)
        br.eval(f"(() => {{ const d = document.querySelector('dialog.modal'); d.querySelector('input').value = {json.dumps(other)}; d.querySelector('.btn-primary').click(); return 1; }})()")
        ok = False
        for _ in range(80):
            time.sleep(0.25)
            if setting(dbf, pw) == 3:
                ok = True
                break
        report("Aus Datei wiederherstellen (fremdes Passwort, eigenes bleibt)", ok and not br.errors, "; ".join(br.errors))

        # Datenordner wechseln mit Sicherungen; alter Ordner bleibt
        neu = os.path.join(tmp, "Neuer Ordner")
        os.makedirs(neu)
        br.eval("NM.app.rerender(); 1")
        br.wait("[...document.querySelectorAll('button')].some((b) => b.textContent === 'Datenordner wechseln …')", 10)
        br.eval("[...document.querySelectorAll('button')].find((b) => b.textContent === 'Datenordner wechseln …').click(); 1")
        br.wait("!!document.querySelector('dialog.modal input')", 10)
        br.eval(f"(() => {{ const d = document.querySelector('dialog.modal'); d.querySelector('input').value = {json.dumps(neu)}; d.querySelector('.btn-primary').click(); return 1; }})()")
        br.wait(modal_with("Datenordner wechseln"), 10)
        click_modal("Mit Sicherungen")
        ok = br.wait("NM.app.state.store.name === 'Neuer Ordner'", 20)
        ndb = os.path.join(neu, "notenmanager.nmdb")
        with open(os.path.join(cfg, "config.json"), encoding="utf-8") as f:
            conf = json.load(f)
        report("Datenordner wechseln (Datenbank, Sicherungen, gemerkt)",
               ok and setting(ndb, pw) == 3 and sorted(os.listdir(os.path.join(neu, "Sicherungen"))) == sorted(os.listdir(os.path.join(data, "Sicherungen")))
               and conf["dataDir"] == neu and os.path.exists(dbf) and not os.path.exists(lockf), "; ".join(br.errors))
        br.eval("NM.app.state.db.settings.keepBackups = 4; NM.app.commit(); 1")
        for _ in range(40):
            time.sleep(0.25)
            if setting(ndb, pw) == 4:
                break
        report("Nach dem Wechsel wird im neuen Ordner gespeichert", setting(ndb, pw) == 4 and setting(dbf, pw) == 3)

        # Leerer Ordner: vorhandene Datenbank aus Datei übernehmen
        leer = os.path.join(tmp, "Leer")
        os.makedirs(leer)
        br.eval(f"(async () => {{ await NM.app.switchStore(await NM.storage.ServerStore.useTarget({{ path: {json.dumps(leer)} }})); return 1; }})()")
        br.wait("!!document.querySelector('.auth-card input[type=password]')", 20)
        br.eval(f"(() => {{ const i = document.querySelector('.auth-card input[type=password]'); i.value = 'egal egal'; i.form.requestSubmit(); return 1; }})()")
        br.wait("[...document.querySelectorAll('.auth-links button')].some((b) => b.textContent.startsWith('Vorhandene Datenbank'))", 20)
        br.eval("[...document.querySelectorAll('.auth-links button')].find((b) => b.textContent.startsWith('Vorhandene Datenbank')).click(); 1")
        br.wait("!!document.querySelector('dialog.modal input[type=password]')", 10)
        br.eval(f"(() => {{ const d = document.querySelector('dialog.modal'); d.querySelector('input').value = {json.dumps(other)}; d.querySelector('.btn-primary').click(); return 1; }})()")
        ok = br.wait("!!document.getElementById('save-status')", 60)
        ldb = os.path.join(leer, "notenmanager.nmdb")
        for _ in range(40):
            if os.path.exists(ldb):
                break
            time.sleep(0.25)
        report("Leerer Ordner: Datenbank aus Datei übernehmen (mit deren Passwort)", ok and setting(ldb, other) == 3, "; ".join(br.errors))
    except Exception as e:
        report("Startprogramm im Browser", False, str(e))
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if os.name != "nt":
            report("Beim Beenden wird der eigene Lock freigegeben", not os.path.exists(lockf))
        br.open("about:blank")
        shutil.rmtree(tmp, ignore_errors=True)


def run_decrypt_tool(br, base):
    print("Notfallwerkzeug tools/entschluesseln.py:")
    spec = importlib.util.spec_from_file_location("entschluesseln", os.path.join(ROOT, "tools", "entschluesseln.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    # CSV-Ausgabe auch für Datenbanken früherer Versionen (tests/altdaten, ohne Migration)
    import glob, tempfile
    bad = []
    for f in sorted(glob.glob(os.path.join(ROOT, "tests", "altdaten", "v*.js"))):
        text = open(f, encoding="utf-8").read()
        fx = json.loads(text[text.index(".push(") + 6:text.rindex(");")])
        with tempfile.TemporaryDirectory() as tmp:
            try:
                pfade = tool.schreibe_csv(fx["db"], tmp)
                if len(pfade) != len(fx["db"]["courses"]):
                    bad.append(f"{fx['version']}: {len(pfade)} CSV-Dateien")
            except Exception as e:  # noqa: BLE001
                bad.append(f"{fx['version']}: {e!r}")
    report("CSV-Ausgabe für Datenbanken aller früheren Versionen", not bad, "; ".join(bad))

    br.open(f"{base}/index.html?demo")
    br.wait("!!window.NM && !!NM.crypto && !!NM.model")
    pw = "Prüf-Passwort ä€ 2026"
    sample = br.eval(
        "(async () => { const db = NM.model.migrate(NM.model.demoDb());"
        f" const r = await NM.crypto.Vault.create({json.dumps(pw)});"
        " const file = await r.vault.seal(db, { savedAt: 'test' });"
        " return { file: JSON.parse(JSON.stringify(file)), rk: r.recoveryKey, db: JSON.parse(JSON.stringify(db)) }; })()"
    )
    try:
        out = tool.entschluesseln(sample["file"], pw)
        report("Entschlüsseln mit Passwort (Umlaute/€)", out == sample["db"])
    except Exception as e:
        report("Entschlüsseln mit Passwort (Umlaute/€)", False, str(e))
    try:
        rk = sample["rk"].lower().replace("-", " ")
        out = tool.entschluesseln(sample["file"], rk, wiederherstellung=True)
        report("Entschlüsseln mit Wiederherstellungsschlüssel", out == sample["db"])
    except Exception as e:
        report("Entschlüsseln mit Wiederherstellungsschlüssel", False, str(e))
    try:
        tool.entschluesseln(sample["file"], "falsch")
        report("Falsches Passwort abgelehnt", False, "keine Fehlermeldung")
    except tool.EntschluesselungsFehler as e:
        report("Falsches Passwort abgelehnt", "Falsches Passwort" in str(e))
    tampered = json.loads(json.dumps(sample["file"]))
    tampered["data"]["ct"] = tampered["data"]["ct"][:-8] + "AAAAAAA="
    try:
        tool.entschluesseln(tampered, pw)
        report("Manipulierte Datei erkannt", False, "keine Fehlermeldung")
    except tool.EntschluesselungsFehler:
        report("Manipulierte Datei erkannt", True)
    # Kommandozeile + CSV in einem temporären Ordner
    tmp = tempfile.mkdtemp(prefix="nm-entschl-")
    try:
        path = os.path.join(tmp, "notenmanager.nmdb")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sample["file"], f)
        orig = tool.getpass.getpass
        tool.getpass.getpass = lambda prompt="": pw
        try:
            code = tool.main([path, "--csv", os.path.join(tmp, "csv")])
        finally:
            tool.getpass.getpass = orig
        klartext = os.path.join(tmp, "notenmanager_klartext.json")
        ok = code == 0 and os.path.exists(klartext) and json.load(open(klartext, encoding="utf-8")) == sample["db"]
        csvs = os.listdir(os.path.join(tmp, "csv")) if os.path.isdir(os.path.join(tmp, "csv")) else []
        report("Kommandozeile schreibt JSON", ok)
        komp = {"Kompetenzkataloge.csv", "Kompetenzen.csv"}  # Demo 8b hat einen Katalog (2.9)
        report(f"CSV je Kurs, Personenregister und Kompetenzen ({len(csvs)} Dateien)", len(csvs) == len(sample["db"]["courses"]) + 3 and "Personenregister.csv" in csvs and komp <= set(csvs))
        try:
            import csv as _csv
            with open(os.path.join(tmp, "csv", "Personenregister.csv"), encoding="utf-8-sig") as f:
                reg = list(_csv.reader(f, delimiter=";"))
            kurs_csv = next(n for n in csvs if n != "Personenregister.csv" and n not in komp)
            with open(os.path.join(tmp, "csv", kurs_csv), encoding="utf-8-sig") as f:
                kz = list(_csv.reader(f, delimiter=";"))
            ids = {p["id"] for p in sample["db"]["people"]}
            ok_reg = (reg[0][:3] == ["Person", "Nachname", "Vorname"] and len(reg) == len(sample["db"]["people"]) + 1
                      and all(r[0] in ids and r[4] for r in reg[1:]) and kz[0][-1] == "Person" and all(z[-1] in ids for z in kz[1:]))
            report("CSV: Personenregister mit Kursen je Person, Spalte „Person“ in den Kurs-CSVs", ok_reg, str(reg[:3]))
        except Exception as e:  # noqa: BLE001
            report("CSV: Personenregister mit Kursen je Person, Spalte „Person“ in den Kurs-CSVs", False, repr(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # Arbeit in Teilen: Rohpunkte je Teil in der CSV (Aufgabe ohne gültigen Teil → erster Teil)
    teile = {"parts": [{"id": "T", "name": "Theorie"}, {"id": "P", "name": "Praxis"}],
             "tasks": [{"id": "a", "partId": "T"}, {"id": "b", "partId": "P"}, {"id": "c"}]}
    text = tool._teilpunkte(teile, {"scores": {"a": 3, "b": 4.5, "c": 1}})
    text2 = tool._teilpunkte(teile, {"scores": {"a": 3}, "partStatus": {"P": "nachschreiben"}})
    report("CSV: Rohpunkte je Teil", text == "Theorie 4 + Praxis 4.5" and text2 == "Theorie 3 + Praxis nachschreiben", text + " | " + text2)
    # Gruppenpräsentation: Gruppenwert, Abweichung und Personenkriterium in der CSV
    gp = {"groupMode": "mixed", "criteria": [{"id": "i"}, {"id": "v", "scope": "person"}],
          "groups": [{"id": "g", "name": "G1", "members": ["a", "b"], "scores": {"i": 3, "v": 0}}],
          "results": {"a": {"scores": {"v": 2}}, "b": {"scores": {"i": 1}}}}
    wa, ga = tool._praes_punkte(gp, "a")
    wb, _ = tool._praes_punkte(gp, "b")
    report("CSV: Gruppenpräsentation (Gruppenwert, Abweichung)", wa == {"i": 3.0, "v": 2.0} and wb == {"i": 1.0} and ga["name"] == "G1", f"{wa} | {wb}")
    # OrdoScripto (1.41): Test-ID im Spaltenkopf, Pseudonym je Person; Nachschreibtermin mit den IDs der Arbeit
    tmp = tempfile.mkdtemp(prefix="nm-csv-")
    try:
        sc = {"testId": "T-2026-0007", "ids": {"a": "S-7F3K9Q"}, "created": "2026-11-10T08:00:00Z"}
        kurs = {"id": "k", "klasse": "9a", "fach": "M", "jahrgang": 9, "einstufung": "E",
                "students": [{"id": "a", "last": "A", "first": "X"}, {"id": "b", "last": "B", "first": "Y", "einstufung": "E2"}],
                "assessments": [{"id": "t1", "kind": "test", "half": "HJ1", "name": "KA", "weight": 1,
                                 "test": {"tasks": [], "results": {"a": {"scores": {"x": 3}}}, "scripto": sc}},
                                {"id": "t2", "kind": "test", "half": "HJ1", "name": "NS", "weight": 1, "makeupOf": "t1",
                                 "test": {"tasks": [], "results": {"a": {"status": "fehlt"}}}}]}
        pfad = tool.schreibe_csv({"years": [], "courses": [kurs]}, tmp)[0]
        with open(pfad, encoding="utf-8-sig") as f:
            zeilen = [z.rstrip("\n").split(";") for z in f]
        ok = ("OrdoScripto T-2026-0007" in zeilen[0][4] and "OrdoScripto T-2026-0007" in zeilen[0][5]
              and zeilen[1][4:6] == ["3 Pkt. [S-7F3K9Q]", "fehlt [S-7F3K9Q]"] and zeilen[2][4:6] == ["", ""])
        report("CSV: Pseudonyme für OrdoScripto (Test-ID im Kopf, Schüler-ID je Person, Nachschreibtermin)", ok, str(zeilen))
        report("CSV: Einstufung je Person (Kurs E, Abweichung E2)", zeilen[0][3] == "Einstufung" and zeilen[1][3] == "E" and zeilen[2][3] == "E2", str(zeilen))
        # Fehlzeiten (1.45): je Halbjahr Fehlstunden gesamt (E/U/offen)
        kurs["attendance"] = {"2026-09-01": {"half": "HJ1", "hours": 2, "abs": {"a": "e", "b": "a"}},
                              "2026-09-08": {"half": "HJ1", "hours": 1, "abs": {"a": "u"}},
                              "2026-03-02": {"half": "HJ2", "hours": 1, "abs": {"b": "u"}}}
        pfad = tool.schreibe_csv({"years": [], "courses": [kurs]}, tmp)[0]
        with open(pfad, encoding="utf-8-sig") as f:
            zf = [z.rstrip("\n").split(";") for z in f]
        i1, i2 = zf[0].index("Fehlstunden HJ1 (E/U/offen)"), zf[0].index("Fehlstunden HJ2 (E/U/offen)")
        report("CSV: Fehlzeiten je Halbjahr in Unterrichtsstunden", [zf[1][i1], zf[2][i1], zf[1][i2], zf[2][i2]] == ["3 (2/1/0)", "2 (0/0/2)", "", "1 (0/1/0)"], str(zf))
        # Verbalbeurteilung (2.3.0): eigene Spalte hinter der Arbeit, nur wenn es dort eine gibt
        kurs["assessments"][0]["test"]["results"]["a"]["verbal"] = "Löst Grundaufgaben sicher. "
        pfad = tool.schreibe_csv({"years": [], "courses": [kurs]}, tmp)[0]
        with open(pfad, encoding="utf-8-sig") as f:
            zv = [z.rstrip("\n").split(";") for z in f]
        iv = [i for i, k in enumerate(zv[0]) if k.endswith("– Verbalbeurteilung")]
        report("CSV: Verbalbeurteilung als eigene Spalte hinter der Arbeit (nur dort)", len(iv) == 1 and iv[0] == 5 and zv[1][5] == "Löst Grundaufgaben sicher." and zv[2][5] == "" and zv[1][6] == "fehlt [S-7F3K9Q]", str(zv))
        # Nachteilsausgleich (2.5.0): Spalte im Personenregister
        personen = [{"id": "p1", "last": "Muster", "first": "Mia", "created": "2026-08-20",
                     "ausgleiche": [{"id": "x", "art": "lrs", "faecher": ["Deutsch", "E"], "massnahmen": "25 % mehr Zeit", "bis": "2027-07-31"},
                                    {"id": "y", "art": "sonst", "text": "ADHS", "faecher": [], "massnahmen": ""}]},
                    {"id": "p2", "last": "Beispiel", "first": "Ben", "created": "2026-08-20"}]
        pfade = tool.schreibe_csv({"years": [], "courses": [], "people": personen}, tmp)
        reg_pfad = next(x for x in pfade if x.endswith("Personenregister.csv"))
        with open(reg_pfad, encoding="utf-8-sig") as f:
            zr = [z.rstrip("\n").split(";") for z in f]
        report("CSV: Nachteilsausgleich als Spalte im Personenregister", zr[0][-1] == "Nachteilsausgleich" and zr[1][-1] == "" and zr[2][-1] == "LRS (Deutsch, E) bis 2027-07-31: 25 % mehr Zeit | ADHS (alle Fächer)", str(zr))
        # Notizverlauf (2.6.0): eigene Datei Notizen.csv, neueste zuerst, Kurs oder „gelöschter Kurs“
        personen[0]["notizen"] = [{"id": "n1", "datum": "2026-11-10", "courseId": "k1", "text": "Unruhig"},
                                  {"id": "n2", "datum": "2026-11-18", "text": "Elterngespräch"},
                                  {"id": "n3", "datum": "2026-10-01", "courseId": "weg", "text": "Alt"}]
        pfade = tool.schreibe_csv({"years": [{"id": "y", "name": "2026/27"}], "courses": [{"id": "k1", "yearId": "y", "klasse": "8b", "fach": "M", "students": [], "assessments": []}], "people": personen}, tmp)
        nz_pfad = next((x for x in pfade if x.endswith("Notizen.csv")), None)
        zn = []
        if nz_pfad:
            with open(nz_pfad, encoding="utf-8-sig") as f:
                zn = [z.rstrip("\n").split(";") for z in f]
        report("CSV: Notizen.csv mit Datum, Kurs und Text (neueste zuerst)", zn and zn[0] == ["Person", "Nachname", "Vorname", "Datum", "Kurs", "Notiz"] and [z[3:] for z in zn[1:]] == [["2026-11-18", "", "Elterngespräch"], ["2026-11-10", "2026/27 8b M", "Unruhig"], ["2026-10-01", "gelöschter Kurs", "Alt"]], str(zn))
        # Förderplan (2.7.0): eigene Datei Foerderplaene.csv, neueste zuerst, „gilt“ nur bei der neuesten
        personen[0]["foerderplaene"] = [{"id": "f1", "datum": "2025-09-04", "schwerpunkte": ["lernen"], "ziele": "Lesen", "massnahmen": "Training"},
                                        {"id": "f2", "datum": "2026-02-10", "schwerpunkte": ["lernen", "sonst"], "sonst": "Autismus", "von": "2026-02-01", "bis": "2026-07-31", "ziele": "Lesen 2", "massnahmen": ""}]
        pfade = tool.schreibe_csv({"years": [], "courses": [], "people": personen}, tmp)
        fp_pfad = next((x for x in pfade if x.endswith("Foerderplaene.csv")), None)
        zf2 = []
        if fp_pfad:
            with open(fp_pfad, encoding="utf-8-sig") as f:
                zf2 = [z.rstrip("\n").split(";") for z in f]
        report("CSV: Foerderplaene.csv mit Schwerpunkten, Zeitraum, „gilt“ bei der neuesten", zf2 and zf2[0][3:6] == ["Datum", "gilt", "Schwerpunkte"] and [z[3:9] for z in zf2[1:]] == [["2026-02-10", "ja", "Lernen, Autismus", "2026-02-01", "2026-07-31", "Lesen 2"], ["2025-09-04", "", "Lernen", "", "", "Lesen"]], str(zf2))
        # Kompetenzen (2.9–2.13): Kataloge und Zuordnung je Aufgabe als Rohdaten
        kat = {"id": "mathe", "name": "Mathe Sek I", "fach": "Mathematik", "version": 3,
               "bereiche": [{"id": "b1", "name": "Prozess", "kompetenzen": [{"id": "M-K1", "name": "Argumentieren", "texte": {"worum": "Du begründest.", "sicher": "Ich kann begründen."}, "teil": [{"id": "M-K1.1", "name": "Begründen", "ausgeblendet": True}]}]}]}
        kurs = {"id": "k1", "yearId": "y", "klasse": "8b", "fach": "M", "catalogId": "mathe", "students": [],
                "assessments": [{"id": "t1", "kind": "test", "half": "HJ1", "name": "KT 1", "test": {"tasks": [{"id": "a", "name": "A1", "max": 4, "competencies": ["M-K1", "M-K1.1"]}, {"id": "b", "max": 2}, {"id": "c", "max": 1, "bonus": True, "competencies": ["M-K1"]}], "results": {}}}]}
        pfade = tool.schreibe_csv({"settings": {"competencyCatalogs": [kat]}, "years": [{"id": "y", "name": "2026/27"}], "courses": [kurs]}, tmp)
        lies = lambda name: next(([z.rstrip("\n").split(";") for z in open(x, encoding="utf-8-sig")] for x in pfade if x.endswith(name)), [])
        zk, za = lies("Kompetenzkataloge.csv"), lies("Kompetenzen.csv")
        report("CSV: Kompetenzkataloge.csv und Kompetenzen.csv (Zuordnung je Aufgabe)",
               zk[1:] == [["mathe", "Mathe Sek I", "Mathematik", "3", "Prozess", "M-K1", "Argumentieren", "Kompetenz", "", "", "Du begründest.", "", "", "Ich kann begründen."], ["mathe", "Mathe Sek I", "Mathematik", "3", "Prozess", "M-K1.1", "Begründen", "Teil", "ja", "", "", "", "", ""]]
               and za[1:] == [["2026/27 8b M", "mathe", "HJ1", "KT 1", "A1", "4", "", "M-K1, M-K1.1"], ["2026/27 8b M", "mathe", "HJ1", "KT 1", "A3", "1", "ja", "M-K1"]]
               and not any(x.endswith("Kompetenzen.csv") for x in tool.schreibe_csv({"years": [], "courses": []}, tmp + "/leer")), str(zk) + str(za))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_focus_check(br, base):
    print("Nur eine Person zeigen (2.41, Notengespräch):")
    br.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
    br.open(f"{base}/index.html?demo")
    br.wait(APP_READY, 30)
    br.errors = []
    res = br.eval("""(async () => {
        const wait = (ms = 250) => new Promise((r) => setTimeout(r, ms));
        window.print = () => {};
        const db = NM.app.db(), P = NM.people, G = NM.grades, M = NM.model, out = {};
        const c = db.courses.find((x) => x.klasse === '8b');
        const act = M.activeStudents(c);
        const s0 = act[2], s1 = act[3];
        s0.iStatus = true; s1.iStatus = true;
        P.setAusgleich(db, s0.personId, { art: 'lrs', faecher: [], massnahmen: 'mehr Zeit' });
        P.setNotiz(db, s0.personId, { datum: '2026-12-01', text: 'Gespräch', courseId: c.id });
        NM.app.commit(); await wait();
        const rows = (sel) => document.querySelectorAll(sel + ' tbody tr').length;
        const strip = () => document.querySelector('[data-focus-strip]');
        const name = () => document.querySelector(`[data-focus-name="${s0.id}"]`);
        const esc = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        const show = async (tab, kind) => {
            const a = kind && c.assessments.find((x) => x.kind === kind);
            NM.app.select({ courseId: c.id, tab }); if (a) NM.app.setHalf(c, a.half); await wait();
            if (a && tab === 'tests') { NM.app.state.ui.testId[c.id] = a.id; NM.app.rerender(); await wait(); }
        };
        // ---- Tests ----
        const t = c.assessments.find((x) => x.kind === 'test' && !x.ungraded && Object.values(x.test.results).some((r) => Object.keys(r.scores || {}).length));
        NM.app.state.ui.testId[c.id] = t.id;
        NM.app.select({ courseId: c.id, tab: 'tests' }); NM.app.setHalf(c, t.half); await wait();
        out.before = [rows('.grid-table') > 3, !!document.querySelector('.grid-table .foot'), !!document.querySelector('.na-mark'), !!document.querySelector('.i-mark'), !!document.querySelector('.key-card .dist'), !![...document.querySelectorAll('button')].find((b) => b.textContent.includes('Beamer')), !strip(), document.querySelectorAll('.verbal-item').length];
        name().click(); await wait();
        out.tests = [rows('.grid-table'), !!strip(), strip().getAttribute('role'), strip().textContent.includes(M.studentName(s0) + ' sichtbar'), !document.querySelector('.grid-table .foot'), !document.querySelector('.na-mark'), !document.querySelector('.i-mark'), !document.querySelector('.key-card .dist'), !document.querySelector('.key-card .stats'), !document.querySelector('.key-card .alert'), ![...document.querySelectorAll('button')].find((b) => b.textContent.includes('Beamer')), document.querySelectorAll('.verbal-item').length, !![...document.querySelectorAll('.picker-sub')].length && ![...document.querySelectorAll('.picker-sub')].some((e) => e.textContent.includes('Ø')), !!document.querySelector('.key-card .key-table'), name().classList.contains('is-picked'), document.activeElement === name()];
        // Eintragen bleibt möglich
        const inp = document.querySelector('.grid-table tbody tr input[data-grid]');
        out.canEdit = !!inp && !inp.disabled && !inp.readOnly;
        // ---- Reiterwechsel behält die Auswahl ----
        for (const tab of ['overview', 'competencies']) {
            NM.app.select({ tab }); if (tab === 'overview') NM.app.setHalf(c, 'HJ1'); await wait();
            out[tab] = [!!strip(), rows(tab === 'overview' ? '.overview-table' : '.comp-grid')];
        }
        // Notenübersicht: Notizknopf und Kürzel weg
        NM.app.select({ tab: 'overview' }); await wait();
        out.ovMarks = [!document.querySelector('.note-btn'), !document.querySelector('.na-mark'), !document.querySelector('.i-mark')];
        // Kompetenzen: keine Kurszeile, Verlauf über das Symbol
        NM.app.select({ tab: 'competencies' }); NM.app.setHalf(c, 'HJ1'); await wait();
        out.comp = [!document.querySelector('[data-comp-dist-row]'), !document.querySelector('.comp-grid tfoot'), !document.querySelector('.na-mark')];
        const hist = document.querySelector(`[data-comp-person="${s0.id}"]`);
        out.histLabel = hist.getAttribute('aria-label');
        hist.click(); await wait();
        out.hist = [!!document.querySelector('dialog.modal[open]'), (document.querySelector('dialog.modal h2') || {}).textContent, document.querySelector('[data-hist-prev]').disabled, document.querySelector('[data-hist-next]').disabled];
        out.escDialog = (esc(), await wait(), true);
        document.querySelector('dialog.modal') && document.querySelector('dialog.modal').close(); await wait();
        out.stripAfterDialog = !!strip();
        // ---- EPO (Raster und Kacheln) ----
        await show('epo', 'epo');
        out.epo = [!!strip(), rows('.epo-table'), [...document.querySelectorAll('.epo-table .lesson-head button')].some((b) => b.textContent === 'füllen')];
        document.querySelector('[data-tiles-open]').click(); await wait();
        out.tiles = [document.querySelectorAll('.tiles-grid [data-tile]').length + document.querySelectorAll('.tiles-free [data-tile]').length, !!document.querySelector(`[data-tile="${s0.id}"]`)];
        document.querySelector('[data-tiles-close]').click(); await wait();
        // ---- Präsentationen ----
        await show('pres', 'pres');
        out.pres = [!!strip(), rows('.grid-table'), !document.querySelector('.grp-row'), document.querySelectorAll('.rate-card [data-focus-key="rate-person"]').length];
        // ---- Reiter ohne Auswahl ----
        NM.app.select({ tab: 'seating' }); await wait();
        out.seating = [!strip(), !document.querySelector('[data-focus-name]')];
        NM.app.select({ tab: 'tests' }); await wait();
        out.back = [!!strip(), rows('.grid-table')];
        // ---- Druck enthält alle ----
        NM.print.test(c, t, 'list'); await wait();
        out.print = document.getElementById('print-root').querySelectorAll('tbody tr').length >= act.length;
        document.getElementById('print-root').innerHTML = ''; document.body.classList.remove('printing');
        out.notStored = [JSON.stringify(NM.app.state.ui).includes(s0.id), JSON.stringify(db).includes('focusPerson')];
        // ---- Aufheben: Knopf, Esc, zweiter Klick ----
        strip().querySelector('[data-focus-clear]').click(); await wait(100);
        out.cleared = [!strip(), rows('.grid-table') > 3, document.activeElement === name()];
        name().click(); await wait(); name().click(); await wait();
        out.secondClick = [!strip(), rows('.grid-table') > 3];
        document.querySelector(`[data-focus-name="${s0.id}"]`).closest('tr').querySelector('.name-first').click(); await wait();
        out.firstCell = [!!strip(), rows('.grid-table')];
        esc(); await wait();
        out.esc = [!strip(), rows('.grid-table') > 3];
        // Esc bei offenem Dialog hebt nicht auf
        name().click(); await wait();
        const dlg = document.createElement('dialog'); document.body.appendChild(dlg); dlg.showModal();
        esc(); await wait(100);
        out.escKeeps = !!strip(); dlg.close(); dlg.remove();
        // ---- Kurswechsel hebt auf ----
        const other = db.courses.find((x) => x !== c);
        NM.app.select({ courseId: other.id }); await wait();
        NM.app.select({ courseId: c.id }); await wait();
        out.courseSwitch = [!strip(), rows('.grid-table') > 3];
        // ---- Person ohne Eintrag: inaktiv ----
        s0.active = false; NM.app.commit(); await wait();
        NM.app.setFocusPerson(s0.id); await wait();
        out.empty = [!!strip(), !!document.querySelector('[data-focus-empty]'), (document.querySelector('[data-focus-empty]') || {}).textContent];
        NM.app.setFocusPerson(null); s0.active = true; await wait();
        NM.app.state.dirty = false;
        return out; })()""")
    nm = "Beispiel"
    ok = bool(res) and res["before"][:7] == [True, True, True, True, True, True, True] and res["before"][7] == 2 \
        and res["tests"][:2] == [1, True] and res["tests"][2] == "status" and all(res["tests"][3:11]) and res["tests"][11] == 1 and all(res["tests"][12:]) \
        and res["canEdit"] and res["overview"] == [True, 1] and res["competencies"] == [True, 1] and all(res["ovMarks"]) and all(res["comp"]) \
        and res["histLabel"].startswith("Verlauf von ") and res["hist"][0] and res["hist"][1].startswith("Verlauf: ") and res["hist"][2] and res["hist"][3] \
        and res["stripAfterDialog"] and res["epo"] == [True, 1, False] and res["tiles"] == [1, True] \
        and res["pres"] == [True, 1, True, 0] and all(res["seating"]) and res["back"] == [True, 1] and res["print"] and res["notStored"] == [False, False] \
        and res["cleared"] == [True, True, True] and res["secondClick"] == [True, True] and res["firstCell"] == [True, 1] and res["esc"] == [True, True] \
        and res["escKeeps"] and res["courseSwitch"] == [True, True] and res["empty"][:2] == [True, True] and res["empty"][2].startswith("Für ") and res["empty"][2].endswith(" gibt es hier keine Einträge.")
    report("Nur eine Person zeigen: Klick auf Namen, Klassenwerte/Kürzel/Notizknopf/Beamer weg, Reiterwechsel, Verlauf-Symbol, Esc, Kurswechsel, Leerzeile, Druck unverändert", ok and not br.errors, str(res) + "; ".join(br.errors))


def main():
    blocks = [
        run_test_pages, run_app_smoke, run_sort_check, run_course_check, run_seat_beamer_check,
        run_epo_material_check, run_epo_presets_check, run_epo_show_check, run_attendance_check, run_epo_tiles_check, run_print_head_check,
        run_draw_check, run_draw_pools_check, run_random_check, run_timer_check, run_tools_layout_check,
        run_tools_menu_check, run_terms_tool_check, run_pomodoro_check, run_transition_check, run_sidebar_check,
        run_tests_view_check, run_competency_check, run_card_fold_check, run_task_sums_check, run_fold_zebra_check, run_max_score_check, run_test_beamer_check, run_modules_check, run_follow_up_check, run_task_add_click_check, run_makeup_check, run_verbal_check, run_ausgleich_check, run_notes_check, run_foerder_check, run_people_check, run_people_page_check, run_unreachable_check,
        run_tabs_check, run_tab_order_check, run_overview_fold_check, run_overview_off_check, run_settings_layout_check,
        run_theme_check, run_demo_link_check, run_sleep_lock_check, run_lock_save_check, run_old_db_check, run_parts_check, run_print_menu_check,
        run_pres_check, run_group_check, run_groups_tab_check, run_moodle_check, run_moodle_comp_check, run_ai_prompt_check, run_competency_tab_check, run_competency_teile_check, run_competency_heat_teile_check, run_comp_offer_check, run_ka_import_check, run_competency_history_check, run_competency_heat_check, run_competency_net_check, run_competency_print_check, run_comp_sheet_net_check, run_comp_texts_check, run_comp_sheet_teile_check, run_focus_check, run_scripto_check,
        run_decrypt_tool, run_launcher_check,
    ]
    only = os.environ.get("ONLY")
    if only:
        blocks = [b for b in blocks if b.__name__ in only.split(",")]
    srv, base = serve()
    br = Browser()
    t_start = time.time()
    slow = []
    try:
        for block in blocks:
            t0 = time.time()
            try:
                block(br, base)
            except Exception as e:
                # Ein abgestürzter oder hängender Block zählt als Fehler; die übrigen laufen
                # in einem frischen Browser weiter.
                report(f"{block.__name__} abgebrochen", False, f"{type(e).__name__}: {e}")
                try:
                    br.close()
                except Exception:
                    pass
                br = Browser()
            dt = time.time() - t0
            if dt > 60:
                slow.append(f"{block.__name__} {dt:.0f} s")
    finally:
        br.close()
        srv.shutdown()
    failed = results.count(False)
    print()
    if slow:
        print("Langsame Blöcke (> 60 s): " + ", ".join(slow))
    print(f"Laufzeit: {time.time() - t_start:.0f} s")
    print(f"ERGEBNIS: {len(results) - failed} von {len(results)} bestanden" + ("" if not failed else f" – {failed} FEHLGESCHLAGEN"))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
