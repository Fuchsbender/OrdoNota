#!/usr/bin/env python3
"""OrdoNota – Notfall-Entschlüsselung ohne App.

Entschlüsselt eine OrdoNota-Datenbank (.nmdb, auch Sicherungen) mit dem
Passwort oder dem Wiederherstellungsschlüssel und schreibt den Inhalt als
lesbares JSON. Damit sind die Daten auch dann zugänglich, wenn die App selbst
nicht mehr läuft.

Voraussetzung: Python 3.8+ und das Paket "cryptography"
    pip install cryptography
  oder ohne Installation:
    uv run --with cryptography tools/entschluesseln.py notenmanager.nmdb

Aufruf:
    python3 entschluesseln.py DATEI.nmdb                  (fragt nach dem Passwort)
    python3 entschluesseln.py DATEI.nmdb --wiederherstellung
    python3 entschluesseln.py DATEI.nmdb -o ausgabe.json
    python3 entschluesseln.py DATEI.nmdb --csv ordner/     (zusätzlich eine CSV je Kurs, das Personenregister und ggf. Notizen.csv, Foerderplaene.csv,
                                                            Kompetenzkataloge.csv, Kompetenzen.csv)

ACHTUNG: Die Ausgabe ist NICHT verschlüsselt. Nach Gebrauch löschen.
"""
import argparse
import base64
import csv
import getpass
import hashlib
import json
import os
import re
import sys

FORMAT = "notenmanager-db"


class EntschluesselungsFehler(Exception):
    pass


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise EntschluesselungsFehler(
            'Das Python-Paket "cryptography" fehlt. Installation: pip install cryptography'
        )
    return AESGCM


def normalisiere_wiederherstellungsschluessel(s):
    """Wie in der App: Großbuchstaben, nur A–Z und 0–9 (Bindestriche/Leerzeichen egal)."""
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def entschluesseln(datei_obj, geheimnis, wiederherstellung=False):
    """Gibt den entschlüsselten Inhalt (dict) zurück.

    datei_obj: geladenes JSON der .nmdb-Datei
    geheimnis: Passwort bzw. Wiederherstellungsschlüssel
    """
    if not isinstance(datei_obj, dict) or datei_obj.get("format") != FORMAT:
        raise EntschluesselungsFehler("Diese Datei ist keine OrdoNota-Datenbank.")
    if datei_obj.get("version", 1) > 1:
        raise EntschluesselungsFehler("Unbekannte Dateiversion – bitte neuere Version dieses Werkzeugs verwenden.")
    AESGCM = _aesgcm()
    b = base64.b64decode
    huelle = datei_obj["rec" if wiederherstellung else "pw"]
    if wiederherstellung:
        geheimnis = normalisiere_wiederherstellungsschluessel(geheimnis)
    # 1. Schlüssel ableiten (PBKDF2-SHA256, Parameter stehen in der Datei)
    k = hashlib.pbkdf2_hmac("sha256", geheimnis.encode("utf-8"), b(huelle["salt"]), int(huelle["iter"]), 32)
    # 2. Datenschlüssel auspacken (AES-256-GCM; Prüfsumme hängt am Ende von ct – wie bei WebCrypto)
    try:
        datenschluessel = AESGCM(k).decrypt(b(huelle["iv"]), b(huelle["ct"]), None)
    except Exception:
        raise EntschluesselungsFehler(
            "Wiederherstellungsschlüssel ist nicht korrekt." if wiederherstellung else "Falsches Passwort."
        )
    # 3. Daten entschlüsseln
    try:
        klartext = AESGCM(datenschluessel).decrypt(b(datei_obj["data"]["iv"]), b(datei_obj["data"]["ct"]), None)
    except Exception:
        raise EntschluesselungsFehler("Die Daten sind beschädigt oder wurden verändert.")
    return json.loads(klartext.decode("utf-8"))


# ---------- optionale CSV-Ausgabe (Rohdaten, ohne Berechnung) ----------

def _label(p, mss):
    if p is None:
        return ""
    if mss:
        return f"{p:02d}"
    if p <= 0:
        return "6"
    ganz = 6 - ((p - 1) // 3 + 1)
    tendenz = "+" if p % 3 == 0 else "-" if p % 3 == 1 else ""
    return f"{ganz}{tendenz}"


def _praes_punkte(pr, sid):
    """Rohpunkte (0–3) je Kriterium einer Präsentation; bei Gruppen gilt der Gruppenwert, eine eigene Bewertung ersetzt ihn."""
    leer = (None, "")
    eigen = pr.get("results", {}).get(sid, {}).get("scores", {})
    modus = pr.get("groupMode")
    gruppe = next((g for g in pr.get("groups", []) if sid in g.get("members", [])), None) if modus else None
    out = {}
    for c in pr.get("criteria", []):
        if eigen.get(c["id"]) not in leer:
            out[c["id"]] = float(eigen[c["id"]])
        elif gruppe and (modus == "group" or c.get("scope") != "person") and gruppe.get("scores", {}).get(c["id"]) not in leer:
            out[c["id"]] = float(gruppe["scores"][c["id"]])
    return out, gruppe


def _teilpunkte(t, r):
    """Rohpunkte je Teil einer Arbeit in Teilen, z. B. „Theorie 8 + Praxis nachschreiben“."""
    teile = t.get("parts", [])
    ids = {p["id"] for p in teile}
    zu = {a["id"]: (a.get("partId") if a.get("partId") in ids else teile[0]["id"]) for a in t.get("tasks", [])}
    texte = []
    for p in teile:
        status = (r.get("partStatus") or {}).get(p["id"])
        werte = [float(v) for k, v in r.get("scores", {}).items() if zu.get(k) == p["id"] and v not in (None, "")]
        mx = p.get("maxScore")  # 2.37: Höchstpunktzahl des Teils von Hand
        von = f" von {mx:g}" if isinstance(mx, (int, float)) and not isinstance(mx, bool) and mx > 0 and werte and not status else ""
        texte.append(f'{p.get("name", "")} {status or (f"{sum(werte):g}{von}" if werte else "–")}')
    return " + ".join(texte)


def schreibe_csv(daten, ordner):
    """Eine CSV je Kurs mit den direkt eingetragenen Noten und gesetzten Noten.

    Testergebnisse und EPO-Bewertungen werden als Rohdaten aufgeführt; die
    Berechnung der Noten erfolgt nur in der App.
    """
    os.makedirs(ordner, exist_ok=True)
    jahre = {j["id"]: j["name"] for j in daten.get("years", [])}
    pfade = []
    for kurs in daten.get("courses", []):
        mss = int(kurs.get("jahrgang", 5)) >= 11
        schueler = sorted(kurs.get("students", []), key=lambda s: (s.get("last", ""), s.get("first", "")))
        spalten = []
        for a in kurs.get("assessments", []):
            spalten.append(a)
        kopf = ["Nachname", "Vorname", "aktiv", "Einstufung"]
        stufen = ("U", "G", "E", "E1", "E2", "GK", "LK")  # 1.42: undifferenziert, G, E, E1, E2; 1.43.1: GK, LK (MSS); je Person abweichend möglich
        kurs_stufe = kurs.get("einstufung") if kurs.get("einstufung") in stufen else "U"
        namen = {a.get("id"): a.get("name") for a in spalten}
        nach_id = {a.get("id"): a for a in spalten}

        def scripto(a):
            # OrdoScripto (1.41): Pseudonyme stehen in der Arbeit, ein Nachschreibtermin nutzt die der Arbeit
            o = nach_id.get(a.get("makeupOf")) or a
            return (o.get("test") or {}).get("scripto") or {}
        # Verbalbeurteilung bei I-Status (2.3.0): eigene Spalte hinter jeder Arbeit, in der es eine gibt
        verbal_tests = {a.get("id") for a in spalten if a.get("kind") == "test"
                        and any(str((r or {}).get("verbal") or "").strip() for r in ((a.get("test") or {}).get("results") or {}).values())}
        for a in spalten:
            titel = f'{a.get("half")} {a.get("name")} ({a.get("kind")}, Gewicht {a.get("weight")})'
            # Nachschreibtermin (1.40): zählt in der App mit der Original-Arbeit als eine Note
            if a.get("makeupOf") in namen:
                titel += f' – Nachschreibtermin zu „{namen[a["makeupOf"]]}“'
            if a.get("kind") == "test" and scripto(a).get("testId"):
                titel += f' – OrdoScripto {scripto(a)["testId"]}'
            if a.get("ungraded"):
                titel += " – nicht gewertet"
            kopf.append(titel)
            if a.get("id") in verbal_tests:
                kopf.append(titel + " – Verbalbeurteilung")
        override_keys = sorted(kurs.get("overrides", {}).keys())
        # Fehlzeiten (1.45): je Halbjahr Unterrichtsstunden gesamt, entschuldigt, unentschuldigt, offen
        fehl = kurs.get("attendance") or {}
        fehl_halbjahre = sorted({t.get("half") for t in fehl.values() if isinstance(t, dict) and t.get("half")})
        kopf += [f"gesetzt {k}" for k in override_keys] + [f"Fehlstunden {hj} (E/U/offen)" for hj in fehl_halbjahre] + ["Bemerkung", "Person"]
        zeilen = [kopf]
        for s in schueler:
            sid = s["id"]
            stufe = s.get("einstufung") if s.get("einstufung") in stufen else kurs_stufe
            z = [s.get("last", ""), s.get("first", ""), "ja" if s.get("active", True) else "nein",
                 "undifferenziert" if stufe == "U" else stufe]
            for a in spalten:
                # 2.18: einzeln abgeschaltete Note (EPO, eigene Spalten)
                aus = " (nicht gewertet)" if (a.get("off") or {}).get(sid) is True else ""
                if a.get("kind") == "manual":
                    g = a.get("manual", {}).get("grades", {}).get(sid, {})
                    z.append(((g.get("status") or _label(g.get("p"), mss) or "") + aus).strip())
                elif a.get("kind") == "test":
                    t = a.get("test", {})
                    r = t.get("results", {}).get(sid, {})
                    punkte = sum(float(v) for v in r.get("scores", {}).values() if v not in (None, ""))
                    text = f"{punkte:g} Pkt." if r.get("scores") else ""
                    # 2.37: Höchstpunktzahl von Hand (nur ohne Teile; Teile siehe _teilpunkte)
                    mx = t.get("maxScore")
                    if text and not t.get("parts") and isinstance(mx, (int, float)) and not isinstance(mx, bool) and mx > 0:
                        text = f"{punkte:g} von {mx:g} Pkt."
                    if text and t.get("parts"):
                        text = _teilpunkte(t, r) + " = " + text
                    if r.get("status") == "ungewertet":
                        text = f"{text} (nicht gewertet)".strip()
                    else:
                        text = r.get("status") or text
                    pseudonym = (scripto(a).get("ids") or {}).get(sid)
                    z.append(f"{text} [{pseudonym}]".strip() if pseudonym else text)
                    if a.get("id") in verbal_tests:
                        z.append(str(r.get("verbal") or "").strip())
                elif a.get("kind") == "pres":
                    pr = a.get("pres", {})
                    r = pr.get("results", {}).get(sid, {})
                    gewicht = {c["id"]: float(c.get("weight") or 1) for c in pr.get("criteria", [])}
                    werte, gruppe = _praes_punkte(pr, sid)
                    punkte = sum(v * gewicht.get(k, 1) for k, v in werte.items())
                    text = f"{punkte:g} Pkt." if werte else ""
                    thema = r.get("topic") or (gruppe or {}).get("topic")
                    if text and gruppe:
                        text += f' [{gruppe.get("name", "Gruppe")}]'
                    z.append(r.get("status") or (f"{text} ({thema})" if text and thema else text))
                else:
                    e = a.get("epo", {}).get("entries", {}).get(sid, {})
                    z.append((" ".join((c.get("r", "") + c.get("hw", "") + ("m" if c.get("m") else "")) for c in e.values()) + aus).strip())
            for k in override_keys:
                z.append(_label(kurs["overrides"][k].get(sid, {}).get("p"), mss))
            for hj in fehl_halbjahre:
                summe = {"a": 0, "e": 0, "u": 0}
                for tag in fehl.values():
                    if not isinstance(tag, dict) or tag.get("half") != hj:
                        continue
                    wert = (tag.get("abs") or {}).get(sid)
                    if wert in summe:
                        summe[wert] += max(1, round(float(tag.get("hours") or 1)))
                gesamt = sum(summe.values())
                z.append(f'{gesamt} ({summe["e"]}/{summe["u"]}/{summe["a"]})' if gesamt else "")
            z.append(kurs.get("comments", {}).get(sid, ""))
            z.append(s.get("personId", ""))  # Schema 5: Person im Register (siehe Personenregister.csv)
            zeilen.append(z)
        name = f'{jahre.get(kurs.get("yearId"), "")}_{kurs.get("klasse", "")}_{kurs.get("fach", "")}'
        name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or kurs["id"]
        pfad = os.path.join(ordner, name + ".csv")
        with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(zeilen)
        pfade.append(pfad)
    # 2.9–2.13: Kompetenzen. Stand und Verlauf rechnet nur die App aus den Punkten;
    # hier die Rohdaten: die Kataloge und welche Aufgabe welche Kompetenzen trägt.
    kataloge = [k for k in ((daten.get("settings") or {}).get("competencyCatalogs") or []) if isinstance(k, dict)]
    if kataloge:
        zk = [["Katalog", "Katalogname", "Fach", "Version", "Bereich", "Kennung", "Name", "Ebene", "ausgeblendet", "Stufe",
               "Darum geht es", "Text noch nicht", "Text teilweise", "Text sicher"]]
        for k in kataloge:
            for b in k.get("bereiche") or []:
                for ko in b.get("kompetenzen") or []:
                    eintraege = [(ko, "Kompetenz")] + [(t, "Teil") for t in ko.get("teil") or []]
                    for e, ebene in eintraege:
                        zk.append([k.get("id", ""), k.get("name", ""), k.get("fach", ""), k.get("version", ""), b.get("name", ""),
                                   e.get("id", ""), e.get("name", ""), ebene, "ja" if e.get("ausgeblendet") or ko.get("ausgeblendet") else "",
                                   {"sek1": "Sek I", "mss": "MSS"}.get(k.get("stufe"), "")]  # Stufe seit 2.22
                                  + [(e.get("texte") or {}).get(x, "") if ebene == "Kompetenz" else "" for x in ("worum", "noch", "teilweise", "sicher")])  # Erklärtexte seit 2.24
        pfad = os.path.join(ordner, "Kompetenzkataloge.csv")
        with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(zk)
        pfade.append(pfad)
    za = [["Kurs", "Katalog", "Halbjahr", "Test", "Aufgabe", "Höchstpunkte", "Bonus", "Kompetenzen"]]
    for kurs in daten.get("courses", []):
        titel = f'{jahre.get(kurs.get("yearId"), "")} {kurs.get("klasse", "")} {kurs.get("fach", "")}'.strip()
        for a in kurs.get("assessments", []):
            if a.get("kind") != "test":
                continue
            for i, t in enumerate((a.get("test") or {}).get("tasks") or []):
                ids = [x for x in (t.get("competencies") or []) if isinstance(x, str)]
                if ids:
                    za.append([titel, kurs.get("catalogId", ""), a.get("half", ""), a.get("name", ""), t.get("name") or f"A{i + 1}",
                               t.get("max", ""), "ja" if t.get("bonus") else "", ", ".join(ids)])
    if len(za) > 1:
        pfad = os.path.join(ordner, "Kompetenzen.csv")
        with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(za)
        pfade.append(pfad)
    # Schema 5: Personenregister mit den Kursen jeder Person
    personen = daten.get("people") or []
    if personen:
        kurse_je = {}
        for kurs in daten.get("courses", []):
            titel = f'{jahre.get(kurs.get("yearId"), "")} {kurs.get("klasse", "")} {kurs.get("fach", "")}'.strip()
            for s in kurs.get("students", []):
                if s.get("personId"):
                    kurse_je.setdefault(s["personId"], []).append(titel)
        # 2.5: Nachteilsausgleiche (Gesundheitsdaten) als eine Spalte: „LRS (Deutsch, Englisch) bis 2027-07-31: Maßnahmen“
        arten = {"lrs": "LRS", "dyskalkulie": "Dyskalkulie"}

        def ausgleiche(p):
            teile = []
            for a in p.get("ausgleiche") or []:
                if not isinstance(a, dict):
                    continue
                t = arten.get(a.get("art"), (a.get("text") or "").strip() or "Sonstiges")
                t += f' ({", ".join(a.get("faecher") or []) or "alle Fächer"})'
                if a.get("bis"):
                    t += f' bis {a["bis"]}'
                if (a.get("massnahmen") or "").strip():
                    t += ": " + a["massnahmen"].strip()
                teile.append(t)
            return " | ".join(teile)

        zeilen = [["Person", "Nachname", "Vorname", "angelegt", "Kurse", "seit (in keinem Kurs)", "Nachteilsausgleich"]]
        for p in sorted(personen, key=lambda p: (p.get("last", ""), p.get("first", ""))):
            zeilen.append([p.get("id", ""), p.get("last", ""), p.get("first", ""), p.get("created", ""),
                           " | ".join(kurse_je.get(p.get("id"), [])), p.get("orphanSince", ""), ausgleiche(p)])
        pfad = os.path.join(ordner, "Personenregister.csv")
        with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f, delimiter=";").writerows(zeilen)
        pfade.append(pfad)
        # 2.6: Notizverlauf als eigene Datei, je Notiz eine Zeile (neueste zuerst je Person)
        kurs_titel = {k.get("id"): f'{jahre.get(k.get("yearId"), "")} {k.get("klasse", "")} {k.get("fach", "")}'.strip()
                      for k in daten.get("courses", [])}
        notizen = [["Person", "Nachname", "Vorname", "Datum", "Kurs", "Notiz"]]
        for p in sorted(personen, key=lambda p: (p.get("last", ""), p.get("first", ""))):
            liste = [n for n in (p.get("notizen") or []) if isinstance(n, dict)]
            for n in sorted(liste, key=lambda n: n.get("datum", ""), reverse=True):
                kid = n.get("courseId")
                kurs = "" if not kid else kurs_titel.get(kid, "gelöschter Kurs")
                notizen.append([p.get("id", ""), p.get("last", ""), p.get("first", ""), n.get("datum", ""), kurs, n.get("text", "")])
        if len(notizen) > 1:
            pfad = os.path.join(ordner, "Notizen.csv")
            with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
                csv.writer(f, delimiter=";").writerows(notizen)
            pfade.append(pfad)
        # 2.7: Förderplan-Fassungen (Gesundheitsdaten), je Fassung eine Zeile, neueste zuerst
        sp_namen = {"lernen": "Lernen", "sprache": "Sprache", "emsoz": "emotionale und soziale Entwicklung",
                    "ganzheitlich": "ganzheitliche Entwicklung", "motorik": "körperliche und motorische Entwicklung",
                    "hoeren": "Hören", "sehen": "Sehen"}
        plaene = [["Person", "Nachname", "Vorname", "Datum", "gilt", "Schwerpunkte", "von", "bis", "Ziele", "Maßnahmen"]]
        for p in sorted(personen, key=lambda p: (p.get("last", ""), p.get("first", ""))):
            liste = sorted([f for f in (p.get("foerderplaene") or []) if isinstance(f, dict)], key=lambda f: f.get("datum", ""), reverse=True)
            for i, fp in enumerate(liste):
                sp = ", ".join((fp.get("sonst") or "Sonstiges") if k == "sonst" else sp_namen.get(k, k) for k in fp.get("schwerpunkte") or [])
                plaene.append([p.get("id", ""), p.get("last", ""), p.get("first", ""), fp.get("datum", ""), "ja" if i == 0 else "",
                               sp, fp.get("von", ""), fp.get("bis", ""), fp.get("ziele", ""), fp.get("massnahmen", "")])
        if len(plaene) > 1:
            pfad = os.path.join(ordner, "Foerderplaene.csv")
            with open(pfad, "w", newline="", encoding="utf-8-sig") as f:
                csv.writer(f, delimiter=";").writerows(plaene)
            pfade.append(pfad)
    return pfade


def main(argv=None):
    ap = argparse.ArgumentParser(description="OrdoNota-Datenbank ohne App entschlüsseln.")
    ap.add_argument("datei", help="Pfad zur .nmdb-Datei (auch Sicherungen)")
    ap.add_argument("-w", "--wiederherstellung", action="store_true", help="mit Wiederherstellungsschlüssel statt Passwort")
    ap.add_argument("-o", "--ausgabe", help="Ausgabedatei (Standard: <datei>_klartext.json)")
    ap.add_argument("--csv", metavar="ORDNER", help="zusätzlich eine CSV-Datei je Kurs in diesen Ordner schreiben")
    ap.add_argument("-f", "--ueberschreiben", action="store_true", help="vorhandene Ausgabedatei überschreiben")
    args = ap.parse_args(argv)

    try:
        with open(args.datei, encoding="utf-8") as f:
            datei_obj = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"Datei kann nicht gelesen werden: {e}", file=sys.stderr)
        return 2

    frage = "Wiederherstellungsschlüssel: " if args.wiederherstellung else "Passwort: "
    geheimnis = getpass.getpass(frage)

    try:
        daten = entschluesseln(datei_obj, geheimnis, args.wiederherstellung)
    except EntschluesselungsFehler as e:
        print(e, file=sys.stderr)
        return 1

    ausgabe = args.ausgabe or os.path.splitext(args.datei)[0] + "_klartext.json"
    if os.path.exists(ausgabe) and not args.ueberschreiben:
        print(f"{ausgabe} existiert bereits (mit -f überschreiben).", file=sys.stderr)
        return 2
    with open(ausgabe, "w", encoding="utf-8") as f:
        json.dump(daten, f, ensure_ascii=False, indent=2)
    kurse = len(daten.get("courses", []))
    schueler = sum(len(c.get("students", [])) for c in daten.get("courses", []))
    print(f"Entschlüsselt: {kurse} Kurse, {schueler} Schülerinnen/Schüler → {ausgabe}")
    if args.csv:
        for p in schreibe_csv(daten, args.csv):
            print(f"CSV: {p}")
    print("ACHTUNG: Die Ausgabe ist unverschlüsselt. Bitte nach Gebrauch löschen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
