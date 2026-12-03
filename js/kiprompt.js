/* OrdoNota – Anleitung für eine andere KI: KA-Datei und Moodle-Begleitdatei erzeugen lassen (seit 2.29, PLANUNG.md AS).
 * Rein, ohne DOM. Liefert den Anleitungstext mit Format, Regeln, Beispiel und dem Katalog des Kurses
 * und holt das JSON aus der Antwort einer KI. Die Formate selbst prüfen NM.kaimport.parse und NM.moodle.parseCompanion. */
(function (NM) {
  'use strict';

  /** Hinweis für die Lehrkraft (Oberfläche) und für die KI (Anleitung). */
  const PRIVACY = 'Geben Sie der KI nur die Aufgaben, keine Namen oder Ergebnisse von Schülern.';
  const PRIVACY_AI = 'Datenschutz: Du bekommst nur Aufgaben. Stehen doch Namen oder Ergebnisse von Schülern darin, übernimm sie nicht.';

  /** Sichtbare Kompetenzen des Katalogs nach Bereich, mit Teilkompetenzen und „Darum geht es“. */
  function catalogLines(cat) {
    const lines = [];
    for (const b of (cat && cat.bereiche) || []) {
      const komps = (b.kompetenzen || []).filter((k) => !k.ausgeblendet);
      if (!komps.length) continue;
      lines.push(`Bereich „${b.name || b.id}“:`);
      for (const k of komps) {
        const worum = k.texte && k.texte.worum ? ` – ${k.texte.worum}` : '';
        lines.push(`- ${k.id}: ${k.name}${worum}`);
        for (const t of (k.teil || []).filter((x) => !x.ausgeblendet)) lines.push(`  - ${t.id}: ${t.name}`);
      }
    }
    return lines;
  }

  /** Kennungen für das Beispiel: eine aus dem letzten Bereich (meist inhaltlich), eine aus dem ersten. */
  function sampleIds(cat) {
    const visible = ((cat && cat.bereiche) || []).map((b) => (b.kompetenzen || []).filter((k) => !k.ausgeblendet)).filter((l) => l.length);
    if (!visible.length) return [];
    const last = visible[visible.length - 1];
    const first = visible[0];
    const ids = [last[0].id];
    if (first !== last) ids.push(first[0].id);
    else if (last[1]) ids.push(last[1].id);
    return ids;
  }

  /** Gibt es sichtbare Teile unter sichtbaren Kompetenzen? (seit 2.30) */
  const hasTeile = (cat) => ((cat && cat.bereiche) || []).some((b) => (b.kompetenzen || []).some((k) => !k.ausgeblendet && (k.teil || []).some((t) => !t.ausgeblendet)));

  const katalogRef = (cat) => ({ id: cat.id, version: Number(cat.version) || 1 });

  function rulesForCompetencies(cat) {
    const multi = ((cat && cat.bereiche) || []).filter((b) => (b.kompetenzen || []).some((k) => !k.ausgeblendet)).length > 1;
    return [
      'Regeln für die Kompetenzen:',
      '- Je Aufgabe 1 bis 3 Kennungen, nur aus der Liste unten. Schreibe die Kennungen genau so wie dort.',
      multi ? '- Nimm meist eine Kennung aus dem inhaltlichen Bereich (worum es fachlich geht) und höchstens zwei aus dem prozessbezogenen Bereich (was man dabei tut).' : null,
      hasTeile(cat) ? '- Hat eine Kompetenz Teile (eingerückt), nimm den passenden Teil statt der Kompetenz darüber. Die Kompetenz darüber zählt dann von selbst mit.' : null,
      '- Im Zweifel lieber weniger Kennungen. Erfinde keine Kennung, die nicht in der Liste steht.',
      `- „katalog“ bleibt genau so: ${JSON.stringify(katalogRef(cat))}.`,
      '',
      `Kompetenzen (Katalog „${cat.name || cat.id}“):`,
      ...catalogLines(cat),
    ].filter((x) => x !== null);
  }

  /** Beispiel der KA-Datei; besteht die Prüfung von NM.kaimport.parse. */
  function kaExample(cat) {
    const ids = cat ? sampleIds(cat) : [];
    const k = (list) => (ids.length ? { kompetenzen: list.filter(Boolean) } : {});
    const ex = { format: 'ordonota-ka-aufgaben', formatVersion: 1 };
    if (ids.length) ex.katalog = katalogRef(cat);
    ex.arbeit = { name: 'KA 2 – Quadratische Funktionen', bereich: 'ka' };
    ex.teile = [{ name: 'Ohne Hilfsmittel' }, { name: 'Mit Hilfsmitteln' }];
    ex.aufgaben = [
      { name: '1a', punkte: 3, teil: 0, ...k([ids[0], ids[1]]) },
      { name: '1b', punkte: 2.5, teil: 0, ...k([ids[0]]) },
      { name: '2', punkte: 6, teil: 1, ...k([ids[0], ids[1]]) },
      { name: 'Bonus', punkte: 2, bonus: true, teil: 1, ...k([ids[1] || ids[0]]) },
    ];
    return ex;
  }

  /** Beispiel der Moodle-Begleitdatei; besteht die Prüfung von NM.moodle.parseCompanion. */
  function moodleExample(cat) {
    const ids = sampleIds(cat);
    return {
      format: 'ordonota-moodle-kompetenzen',
      formatVersion: 1,
      katalog: katalogRef(cat),
      test: 'Quadratische Funktionen – Eingangstest',
      fragen: [
        { name: 'QF-01 Scheitel', textanfang: 'Gib den Scheitelpunkt der Parabel an.', kompetenzen: ids.slice(0, 1) },
        { name: 'QF-02 Gestaucht', textanfang: 'Der Graph von \\(f(x)=0{,}5x^2\\) ist', kompetenzen: ids.slice(0, 2) },
      ],
    };
  }

  const json = (o) => JSON.stringify(o, null, 2);

  /** Anleitung für die KA-Datei („… (Aufgaben).json“); cat = Katalog des Kurses oder null. */
  function kaPrompt(cat) {
    const withCat = !!(cat && sampleIds(cat).length);
    return [
      'Anleitung für eine KI: Klassenarbeit als JSON für OrdoNota',
      '',
      'Deine Aufgabe: Ich gebe dir eine Klassenarbeit oder einen Test (z. B. als Word- oder PDF-Datei). Lies die Aufgaben und schreibe daraus eine JSON-Datei für die Notenverwaltung OrdoNota. Gib nur das JSON in einem Codeblock aus, ohne Text davor oder danach.',
      '',
      `${PRIVACY_AI} Die JSON-Datei enthält nur Aufgaben und Punkte, keine Lösungen.`,
      '',
      'Beispiel:',
      json(kaExample(withCat ? cat : null)),
      '',
      'Regeln:',
      '- „format“ ist immer "ordonota-ka-aufgaben", „formatVersion“ immer 1.',
      '- „arbeit.name“: der Titel der Arbeit. „arbeit.bereich“: "ka" für eine Klassen- oder Kursarbeit, "sonstige" für alles andere (z. B. Hausaufgabenüberprüfung, Test).',
      '- „aufgaben“: in der Reihenfolge der Arbeit. Jede Teilaufgabe mit eigenen Punkten ist eine eigene Aufgabe („1a“, „1b“). Eine Aufgabe ohne Teilaufgaben heißt nur „1“. Jeder Name kommt nur einmal vor.',
      '- „punkte“: die Punkte aus der Arbeit, eine Zahl größer 0, ganze oder halbe Punkte, mit Punkt statt Komma (z. B. 2.5). Stehen in der Arbeit keine Punkte, frag nach, statt zu raten.',
      '- „bonus“: true nur bei Bonus- oder Zusatzaufgaben, sonst weglassen.',
      '- „teile“: nur, wenn die Arbeit in Teile gegliedert ist (z. B. „Ohne Hilfsmittel“ und „Mit Hilfsmitteln“). Dann bekommt jede Aufgabe „teil“ mit der Nummer ihres Teils, gezählt ab 0. Ohne Teile fehlen „teile“ und „teil“.',
      withCat ? '- „kompetenzen“: die Kennungen der Kompetenzen, die die Aufgabe prüft (siehe unten).' : '- Lass „katalog“ und „kompetenzen“ weg.',
      '- Keine weiteren Felder. Das Beispiel zeigt nur den Aufbau: Namen, Punkte und Kennungen kommen aus der Arbeit.',
      ...(withCat ? ['', ...rulesForCompetencies(cat)] : []),
      '',
    ].join('\n');
  }

  /** Anleitung für die Moodle-Begleitdatei („Moodle-Test – … (Kompetenzen).json“); braucht einen Katalog. */
  function moodlePrompt(cat) {
    return [
      'Anleitung für eine KI: Kompetenzen eines Moodle-Tests als JSON für OrdoNota',
      '',
      'Deine Aufgabe: Ich gebe dir die Fragen eines Moodle-Tests (als Moodle-XML-Export oder als Text). Ordne jeder Frage die Kompetenzen zu, die sie prüft, und schreibe daraus eine JSON-Datei für die Notenverwaltung OrdoNota. Gib nur das JSON in einem Codeblock aus, ohne Text davor oder danach.',
      '',
      PRIVACY_AI,
      '',
      'Beispiel:',
      json(moodleExample(cat)),
      '',
      'Regeln:',
      '- „format“ ist immer "ordonota-moodle-kompetenzen", „formatVersion“ immer 1.',
      '- „test“: der Name des Tests.',
      '- „fragen“: je Frage des Tests ein Eintrag, in der Reihenfolge des Tests. „name“: der Name der Frage in Moodle.',
      '- „textanfang“ ist am wichtigsten. OrdoNota erkennt die Frage daran, dass ihr Fragetext genau so beginnt. Deshalb:',
      '  - Nimm den Anfang des Fragetexts wörtlich, ohne HTML-Tags, ohne Formatierung und ohne Bilder.',
      '  - Zeilenumbrüche und mehrere Leerzeichen werden zu einem Leerzeichen.',
      '  - Formeln stehen genau so wie im Fragetext, z. B. \\(f(x)=x^2\\) mit \\( und \\).',
      '  - Sonderzeichen als Zeichen, nicht als HTML (also & statt &amp; und < statt &lt;).',
      '  - Bei Lückentexten (Cloze) nur der Text vor der ersten Lücke.',
      '  - Lieber kürzer als länger: etwa 30 bis 60 Zeichen, höchstens 80. Aber so lang, dass sich die Anfänge aller Fragen unterscheiden.',
      '- „kompetenzen“: die Kennungen der Kompetenzen, die die Frage prüft.',
      '- Keine weiteren Felder. Das Beispiel zeigt nur den Aufbau: Namen, Texte und Kennungen kommen aus dem Test.',
      '',
      ...rulesForCompetencies(cat),
      '',
    ].join('\n');
  }

  /**
   * JSON aus der Antwort einer KI holen: Codeblock-Zeichen und Text davor oder danach fallen weg,
   * genommen wird der Teil von der ersten „{“ bis zur letzten „}“. Ohne „{ … }“ kommt der Text unverändert zurück.
   */
  function extractJson(text) {
    const t = String(text || '').replace(/^﻿/, '');
    const a = t.indexOf('{');
    const b = t.lastIndexOf('}');
    return a >= 0 && b > a ? t.slice(a, b + 1) : t.trim();
  }

  const FILE_NAMES = { ka: 'Anleitung KA-Datei für eine KI.txt', moodle: 'Anleitung Moodle-Begleitdatei für eine KI.txt' };

  NM.kiprompt = { PRIVACY, PRIVACY_AI, FILE_NAMES, catalogLines, sampleIds, kaExample, moodleExample, kaPrompt, moodlePrompt, extractJson };
})(window.NM = window.NM || {});
