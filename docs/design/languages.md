# The languages of the dashboard

The whole text of item 45 of section 4a in [AGENTS.md](../../AGENTS.md), which has only the rules nobody may break. Change both
when a rule changes.

## 45. Languages

The code speaks English; a language is one file, `frameload/web/static/i18n/<lang>.js`, a list from the English text to
its translation. Without that file, or for a text that is not in it, the English text stands there, never a gap.

**What is translated:** everything a player reads on the dashboard, the pairing page and in the Live View, also what the
server answers. **What stays English:** names of games, apps, looks and programs; the terminal (`cli.py`, `run.sh`, the
installer), logs, launch logs and session reports, what is sent to GitHub and the compatibility list (the same fault has to
read the same, whoever sends it), the names of FrameLoad's shortcuts in Steam, the README.

**Which language:** System > Appearance, `ui.language`: `auto` or not there means what the browser asks for
(`Accept-Language`), for each device its own; a chosen one is for all of them. `server.page_language()` decides,
`server.in_language()` writes it into the page, `static/js/i18n.js` does the rest. `?lang=xx` looks at another one.

### In the scripts

- ``tr`${name} was moved.` `` for every text of the page, also `title`, `aria-label`, `placeholder`, toasts and dialogs. It
  is looked up as `{0} was moved.`: whole sentences, on one line, never glued together from halves
  (`"Move " + (up ? "up" : "down")` is two texts). `tr("...")` only with a literal.
- `countOf(n, "game")` for "1 game" / "3 games" by itself. A sentence whose verb changes is two texts:
  ``n === 1 ? tr`1 game was moved.` : tr`${n} games were moved.` ``.
- `ts(message)` for every text that comes from the server and is FrameLoad's own (`status_detail`, labels, findings). Never
  for names, paths, notes of players or logs. As before, `escapeHtml()` goes around it. The `message` of an error that
  `api()` throws is translated already; what is in its `.data` is not.
- `tn(text)` for a size or a rate as text; `toLocaleString(LOCALE)`, `toLocaleDateString(LOCALE)` for the rest.
- What is compared, stored, sent or used as a key stays English: compare ids and codes, never a text that was translated.
- Markup may stand inside `tr` when it belongs to the sentence (`<b>`), else outside. A text in an attribute must not get
  a `"` from a translation: a translation has `"`, `<`, `>`, `&`, `` ` `` and `\` only where the English text has them.
- A stylesheet writes `content: var(--say-stop, "Stop")`; the names are in `SAID_BY_CSS` (`i18n.js`).

### In the pages

Texts in `templates/*.html` need nothing: `translatePage()` finds them before any other script runs. A sentence with elements
in it is one text, `Open <0>System</0> now`; the elements themselves (handlers, ids) are moved, not copied. `translate="no"`
keeps a name as it is.

### In Python

The server goes on speaking English and knows no language. It sends whole sentences; the page looks them up whole, then by
their pattern (`"{0} was moved."` from `f"{name} was moved."`), then sentence by sentence. So a message is a plain string or
an f-string, not put together with `+=` from parts of a sentence, and a sentence that carries another one ends with it
(`f"Could not move {name}: {e}"`). In its translation that place is `{1!}`: it is translated, too.
`scripts/texts_by_hand.txt` has what `scripts/texts.py` cannot tell by itself.

### The lists

`python3 scripts/texts.py de` says what is missing, `--todo FILE...` prints it as JSON to be filled in, `--add FILE.json` puts
it into the list. `tests/test_texts.py` fails when German lacks a text of the page or has one nobody says any more, and
for every language when `{0}` or a tag got lost. Whoever changes an English text changes the German one with it. Another
language is a new file; as long as it is not complete, the rest is English.

`?lang=zz` marks every text that went through here; `tests/dashboard_browser.js` ("every text can be translated") opens each
place in each look that way and fails for one that did not. "German is complete and fits" does the same with German and
looks for texts that are cut off or lie over each other.

### German

"du", never "Sie"; short, friendly and plain, as a person would say it at the headset. Buttons are verbs in the infinitive
("Neu portieren", "Abbrechen"). No word for word: the meaning, in a sentence German people would write. No colon, star or
"in" endings for players: rather avoid it ("wer mitspielt"). Quotes „so“, a dash – with spaces, ellipsis as in the English text.
German words are longer: on buttons, tabs, chips and tiles take the shortest one that is right.

| English | German |
|---|---|
| Library / Browse / Install File / Downloads / Storage / System | Bibliothek / Stöbern / Datei installieren / Downloads / Speicher / System |
| Play, playing / Stop (a game) / Launch in VR | Spielen, läuft / Beenden / In VR starten |
| Settings / Appearance, look / Self-Test | Einstellungen / Aussehen, Design / Selbsttest |
| game / app / 2D app / title | Spiel / App / 2D-App / Titel |
| port, porting / Port Again / porting tools | portieren, Portierung / Neu portieren / Portierungswerkzeuge |
| save, saves / backup / restore | Spielstand, Spielstände / Sicherung, sichern / wiederherstellen |
| install / uninstall / update / remove / delete | installieren / deinstallieren / Update, aktualisieren / entfernen / löschen |
| headset / controller / trigger / grip / stick / passthrough | Headset / Controller / Trigger / Griff-Taste / Stick / Passthrough |
| drive / microSD card / internal storage / free | Laufwerk / microSD-Karte / interner Speicher / frei |
| folder / file / path / game data (OBB) | Ordner / Datei / Pfad / Spieldaten (OBB) |
| queue / waiting / paused / canceled / failed | Warteschlange / wartet / angehalten / abgebrochen / fehlgeschlagen |
| pair, pairing / pairing code / paired device | koppeln, Kopplung / Kopplungscode / gekoppeltes Gerät |
| crash / freeze / stutter / frame rate | Absturz, abstürzen / einfrieren, hängen / ruckeln / Bildrate |
| What Happened / Launch Log / log / report | Was ist passiert? / Startprotokoll / Protokoll / Bericht |
| source, app source / repository / key, fingerprint | Quelle, App-Quelle / Repository / Schlüssel, Fingerabdruck |
| mirror (the VR game mirror) | Mirror |
| compatibility list / Ready / Cannot run on Steam Frame | Kompatibilitätsliste / Bereit / Läuft nicht auf der Steam Frame |
| the Steam Frame, on your Steam Frame | die Steam Frame, auf deiner Steam Frame |
| Live View / Keep Awake / Freeze Guard / First Steps | Live-Ansicht / Wach halten / Freeze Guard / Erste Schritte |
| Cancel / Close / Back / Done / Retry / Details / Show / Hide | Abbrechen / Schließen / Zurück / Fertig / Nochmal versuchen / Details / Anzeigen / Ausblenden |
