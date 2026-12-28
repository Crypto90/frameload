"""The dashboard's texts and their translations (docs/design/languages.md)."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

from frameload import server
from frameload.config import Config
from tests.test_server_answers import ServerCase as _ServerCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import texts  # noqa: E402

JS = os.path.join(ROOT, "frameload", "web", "static", "js")


class TestLists(unittest.TestCase):
    def test_german_has_every_text_and_no_old_one(self):
        german, said = texts.read_list("de"), {}
        for path, found in texts.sources():
            for text in found:
                said.setdefault(text, path)
        self.assertEqual({text: path for text, path in said.items() if text not in german}, {}, "scripts/texts.py de --todo")
        self.assertEqual([text for text in german if text not in said], [], "nobody says these any more")

    def test_no_translation_lost_what_the_code_puts_in(self):
        for lang in server.languages()[1:]:
            self.assertEqual(texts.faults(texts.read_list(lang)), [], lang)

    def test_a_translation_cannot_break_the_page(self):
        for lang in server.languages()[1:]:
            broken = [key for key, text in texts.read_list(lang).items() if any(c in text and c not in key for c in '"<>&`\\')]
            self.assertEqual(broken, [], lang)

    def test_the_lists_are_written_by_the_tool(self):
        for lang in server.languages()[1:]:
            with open(os.path.join(texts.LISTS, f"{lang}.js"), encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(text, texts.as_file(lang, texts.read_list(lang)), lang)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_page_finds_what_the_server_puts_a_name_into(self):
        german = texts.read_list("de")
        keys = sorted({text for path, found in texts.sources() if path.endswith(".py") for text in found if "{0}" in text})
        code = """const fs = require("fs"), [folder, texts] = JSON.parse(fs.readFileSync(0, "utf8"));
            globalThis.window = {}; globalThis.document = { documentElement: { lang: "de" } }; Object.defineProperty(globalThis, "navigator", { value: {} });
            for (const f of ["i18n/de.js", "js/i18n.js"]) (0, eval)(fs.readFileSync(`${folder}/${f}`, "utf8"));
            console.log(JSON.stringify(texts.map((text) => ts(text))));"""
        said = [re.sub(r"\{(\d+)\}", r"Name\1", key) for key in keys]
        run = subprocess.run(["node", "-e", code], input=json.dumps([os.path.dirname(JS), said]), capture_output=True, text=True,
                             encoding="utf-8", check=True, timeout=60)
        lost = {key for key, text, answer in zip(keys, said, json.loads(run.stdout)) if answer == text and german[key] != key}
        self.assertEqual(lost, set())

    def test_the_texts_sorted_by_hand_still_exist(self):
        silent, said = set(), ""
        for folder, _, names in os.walk(os.path.join(ROOT, "frameload")):
            for name in names:
                if name.endswith(".py"):
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        code = f.read()
                    said += code
                    silent.update(texts.server_texts(code))
        self.assertEqual([text for text in texts.not_shown() if text not in silent], [])
        self.assertEqual([text for text in texts.also_shown() if json.dumps(text, ensure_ascii=False) not in said], [])

    def test_stylesheets_and_script_agree(self):
        in_css = {}
        folder = os.path.join(ROOT, "frameload", "web", "static", "css", "skins")
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                in_css.update(re.findall(r'var\(--say-([\w-]+), "([^"]+)"\)', f.read()))
        with open(os.path.join(JS, "i18n.js"), encoding="utf-8") as f:
            named = re.search(r"SAID_BY_CSS = \{(.*?)\};", f.read())[1]
        self.assertEqual({k: v for k, v in re.findall(r'"?([\w-]+)"?: "([^"]+)"', named)}, in_css)


class TestReading(unittest.TestCase):
    def test_scripts(self):
        code = '''x = tr`Move ${a.b({ c: `n${1}` })} to "${y}"`; tr("It's here"); // tr`not this`
                  countOf(list.filter((a) => a).length, "game"); str`no`; const tr2 = 1;'''
        self.assertEqual(texts.script_texts(code), ['Move {0} to "{1}"', "It's here", "1 game", "{0} games"])

    def test_pages(self):
        page = '''<p title="A tip">Open <b>System</b> <svg><path/></svg> now<input placeholder="Say it">&amp; go</p>
                  <div><span>One word</span><i translate="no">A Name</i><script>Not this one</script></div>'''
        self.assertEqual(texts.page_texts(page), ["A tip", "Open <0>System</0> <1/> now<2/>& go", "Say it", "One word"])

    def test_the_server(self):
        code = '''"""Not a docstring."""
def f(name, e):
    """Nor this one."""
    print("Only for the terminal")
    return {"error": f"Could not move {name}: {e}", "label": "Ready", "key": "nothing_here", "text": "In two "
            f"parts for {name}", "path": "/not/a text"}'''
        self.assertEqual(texts.server_texts(code), ["Ready", "Could not move {0}: {1}", "In two parts for {0}"])

    def test_the_launch_scripts(self):
        code = '''TEMPLATE = r"""fail() {{ echo "$1"; }}
[[ -d "$app_dir" ]] || fail "Nothing at $app_dir (is it out?)"; fail "$(head -c 300 "$lock")"; fail "No Wine." """'''
        self.assertEqual(texts.launcher_texts(code), ["Nothing at {0} (is it out?)", "No Wine."])


# i18n.js without a browser: takes [list, [texts]] and answers what ts() makes of each and how long it took.
RUN = """const vm = require("vm"), fs = require("fs");
const [file, list, said] = JSON.parse(fs.readFileSync(0, "utf8"));
const page = { document: { documentElement: { lang: "de" } }, navigator: { languages: ["de-DE"] }, FRAMELOAD_TEXTS: list };
page.window = page;
vm.runInNewContext(fs.readFileSync(file, "utf8") + ";window.ts = ts;", page);
console.log(JSON.stringify(said.map((text) => { const from = Date.now(); return [page.ts(text), Date.now() - from]; })));"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestServerTexts(unittest.TestCase):
    """What ts() makes of a message of the server."""
    LIST = {"{0} was moved.": "{0} wurde verschoben.", "Press Stop.": "Drück auf Beenden.", "{0} (copy)": "{0} (Kopie)",
            "Could not move {0}: {1}": "{0} konnte nicht verschoben werden: {1!}", "The drive is full.": "Das Laufwerk ist voll.",
            "{0} of {1}": "{0} von {1}", "It takes {0}. Then press Stop.": "Es dauert {0}. Drück dann auf Beenden."}

    def ts(self, said, texts=None):
        given = json.dumps([os.path.join(JS, "i18n.js"), self.LIST if texts is None else texts, said])
        run = subprocess.run(["node", "-e", RUN], input=given, capture_output=True, text=True, encoding="utf-8", timeout=100)
        self.assertEqual(run.returncode, 0, run.stderr[-1000:])
        return json.loads(run.stdout)

    def test_whole_by_its_pattern_or_sentence_by_sentence(self):
        cases = {"Press Stop.": "Drück auf Beenden.", "Alpha Arena was moved.": "Alpha Arena wurde verschoben.",
                 "Could not move Alpha: The drive is full.": "Alpha konnte nicht verschoben werden: Das Laufwerk ist voll.",
                 "Dr. Example was moved.  Press Stop.": "Dr. Example wurde verschoben.  Drück auf Beenden.",
                 "It takes 5 s. Then press Stop. The drive is full.": "Es dauert 5 s. Drück dann auf Beenden. Das Laufwerk ist voll.",
                 "Alpha (copy)": "Alpha (Kopie)", "Half of it": "Half of it", "Not in the list": "Not in the list",
                 "constructor": "constructor", "": ""}
        self.assertEqual({text: said for text, (said, _) in zip(cases, self.ts(list(cases)))}, cases)

    def test_a_name_comes_out_as_it_went_in(self):
        names = ["$&", "$1", "{0}", "{1!}", "<b>x</b>", "a\0b", "A\nB", "Was? Nein! (Ja) Gut", "  ", "😀"]
        for name, (said, _) in zip(names, self.ts([f"{name} was moved." for name in names])):
            self.assertEqual(said, f"{name} wurde verschoben.", repr(name))

    def test_no_text_keeps_the_page_waiting(self):
        # A game, a store or a file can be called anything, and the page stands still while it looks for the text.
        german = texts.read_list("de")
        many = [". ", "A. ", ": A ", ") B", ".", " ", "Ab cd. ", "A line.\n", " of ", "x"]
        said = [bit * (5000 // len(bit)) for bit in many]
        said += [f"{name} was uninstalled. The drive is full" for name in said]
        for key in german:
            around = texts.HOLE.split(key)[::2]
            if len(around) > 2:  # a name made of the words between the names
                said.append(around[0] + ("x" + "x".join(around[1:-1])) * (2000 // len(key)) + "y".join(around[1:]) + " no")
        slow = [(ms, text[:60]) for text, (_, ms) in zip(said, self.ts(said, german)) if ms > 1000]
        self.assertEqual(slow, [])

    def test_no_text_has_more_sentences_than_are_put_together(self):
        with open(os.path.join(JS, "i18n.js"), encoding="utf-8") as f:
            together = int(re.search(r"const TOGETHER = (\d+);", f.read())[1])
        most = max(len(re.findall(r"[.!?:)]\s+(?=[^\sa-z])", key)) + 1 for key in texts.read_list("de"))
        self.assertLessEqual(most + 4, together, "and as many brackets and colons in names")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestMessages(unittest.TestCase):
    """ts() of i18n.js: messages as the server puts them together."""
    TEXTS = {
        "Nothing was restored: the saves are as they were.": "Nichts wiederhergestellt.",
        "The saves could not be backed up first ({0}).": "Vorher ging keine Sicherung ({0!}).",
        "The storage is full. Free some space, then try again.": "Der Speicher ist voll. Schaff Platz.",
        "The backup of {0} failed: {1}": "Keine Sicherung von {0}: {1!}",
        "{0} is running. Close it, then try again.": "{0} läuft. Beende es.",
        "{0} It stays in {1}.": "{0!} Es bleibt in {1}.",
        "{0} installed in {1}.": "{0} installiert in {1}.",
        "Need porting: {0}.": "Zu portieren: {0}.",
        "Not up to date yet: {0} ({1}).": "Noch nicht aktuell: {0} ({1!}).",
    }

    def said(self, *messages):
        code = """const fs = require("fs"), vm = require("vm"), [file, texts, messages] = JSON.parse(fs.readFileSync(0, "utf-8"));
            const page = { window: { FRAMELOAD_TEXTS: texts }, document: { documentElement: { lang: "de" } }, navigator: {} };
            vm.createContext(page);
            vm.runInContext(fs.readFileSync(file, "utf-8") + "; this.ts = ts;", page);
            process.stdout.write(JSON.stringify(messages.map((m) => page.ts(m))));"""
        run = subprocess.run(["node", "-e", code], input=json.dumps([os.path.join(JS, "i18n.js"), self.TEXTS, messages]),
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        return json.loads(run.stdout)

    def test_sentences_inside_a_sentence(self):
        self.assertEqual(self.said(
            "The saves could not be backed up first (The storage is full. Free some space, then try again). "
            "Nothing was restored: the saves are as they were.",
            "The backup of Moss failed: Moss is running. Close it, then try again.",
            "The backup of Moss failed: The storage is full. Free some space, then try again. It stays in /x.",
        ), ["Vorher ging keine Sicherung (Der Speicher ist voll. Schaff Platz). Nichts wiederhergestellt.",
            "Keine Sicherung von Moss: Moss läuft. Beende es.",
            "Keine Sicherung von Moss: Der Speicher ist voll. Schaff Platz. Es bleibt in /x."])

    def test_a_name_with_a_full_stop(self):
        self.assertEqual(self.said("Dr. Mario is running. Close it, then try again.",
                                   "The backup of Dr. Mario failed: Dr. Mario is running. Close it, then try again."),
                         ["Dr. Mario läuft. Beende es.", "Keine Sicherung von Dr. Mario: Dr. Mario läuft. Beende es."])

    def test_a_path_does_not_take_in_the_sentences_behind_it(self):
        self.assertEqual(self.said("1 installed in /x. Need porting: Moss. Not up to date yet: Moss ([Errno 28] No space left)."),
                         ["1 installiert in /x. Zu portieren: Moss. Noch nicht aktuell: Moss ([Errno 28] No space left)."])

    def test_what_a_full_drive_leaves_in_a_file(self):
        self.assertEqual(self.said("\0\0\0", "Odd\0text. More"), ["\0\0\0", "Odd\0text. More"])


class TestChoice(_ServerCase):
    def setUp(self):
        super().setUp()
        cfg = Config.get()
        self.addCleanup(cfg.raw.__setitem__, "ui", dict(cfg.raw.get("ui", {})))
        self.patch(Config, "save")

    def page(self, path="/", **headers):
        return self.request("GET", path, headers={k.replace("_", "-"): v for k, v in headers.items()})[2].decode()

    def language(self, *args, **headers):
        return re.search(r'<html lang="(\w+)"', self.page(*args, **headers))[1]

    def test_the_browser_decides_until_one_is_chosen(self):
        for asked, lang in (("de-DE,de;q=0.9,en;q=0.8", "de"), ("en-US,en;q=0.9,de;q=0.8", "en"), ("fr-FR, de;q=0.7", "de"),
                            ("fr", "en"), ("", "en"), ("de;q=0, en", "en"), ("de;q=x,;;=,", "en"), ("en;q=0.3,de;q=0.4", "de"),
                            ("fr, de; q=0.7, en ; q=0.5", "de"), ("*", "en"), ("de-Latn-DE,de-DE,de-Latn,de", "de")):
            self.assertEqual(self.language(Accept_Language=asked), lang, asked)
        self.assertEqual(self.request("POST", "/api/ui/language", body={"language": "en"})[0], 200)
        self.assertEqual(self.language(Accept_Language="de"), "en")
        self.assertEqual(self.language("/?lang=de"), "de")
        self.request("POST", "/api/ui/language", body={"language": "auto"})
        self.assertEqual(self.language(Accept_Language="de"), "de")

    def test_unknown_languages_are_refused(self):
        for language in ("fr", "../de", "", None, 5, ["de"], "zz"):
            self.assertEqual(self.request("POST", "/api/ui/language", body={"language": language})[0], 400, language)
        self.assertNotIn("/i18n/fr.js", self.page("/?lang=fr"))

    def test_a_kept_page_is_asked_for_again_when_the_language_changed(self):
        _, headers, german = self.request("GET", "/", headers={"Accept-Language": "de"})
        self.assertEqual(headers["Cache-Control"], "no-cache")
        kept = {"If-None-Match": headers["ETag"]}
        self.assertEqual(self.request("GET", "/", headers={"Accept-Language": "de", **kept})[0], 304)
        self.request("POST", "/api/ui/language", body={"language": "en"})
        status, _, english = self.request("GET", "/", headers={"Accept-Language": "de", **kept})
        self.assertEqual(status, 200)
        self.assertNotEqual(german, english)

    def test_a_device_without_a_code_is_asked_for_it_in_its_language(self):
        for path in ("/", "/live"):
            page = self.request("GET", path, headers={"Accept-Language": "de"}, address="127.0.0.2")[2].decode()
            self.assertIn('<html lang="de" data-translating="1"', page)
            self.assertIn('id="pairing-code"', page)
            self.assertNotIn("/static/js/app.js", page)
        self.assertEqual(self.request("GET", "/static/i18n/de.js", address="127.0.0.2")[0], 200)
        self.assertEqual(self.request("POST", "/api/ui/language", body={"language": "de"}, address="127.0.0.2")[0], 401)
        self.assertNotEqual(Config.get()["ui"].get("language"), "de")

    def test_english_is_served_as_it_was(self):
        page = self.page()
        self.assertNotIn("data-translating", page)
        self.assertNotIn("/static/i18n/", page)

    def test_every_page_gets_its_list_before_the_script(self):
        for path in ("/?lang=de", "/live?lang=de"):
            page = self.page(path)
            self.assertIn('data-translating="1"', page)
            self.assertLess(page.index("/static/i18n/de.js"), page.index("/static/js/i18n.js"))
            self.assertLess(page.index("translatePage();"), page.rindex("<script>") + 40)


if __name__ == "__main__":
    unittest.main()
