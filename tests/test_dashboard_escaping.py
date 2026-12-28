"""Names that games, cards, archives and catalogues bring along never become script, markup or CSS in the dashboard.

app.js and the six looks run in Node with an empty page; what they write into the page is read back with
Python's HTML parser."""
from __future__ import annotations
import tests  # noqa: F401 - first: a throwaway home folder and no network

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser

JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frameload", "web", "static", "js")
NASTY = """a'-pwn()-'"><img src=x onerror=pwn()>');pwn();('&#39;&quot;\\"""

# The page's own objects, as far as drawing a list needs them.
PAGE = """
const fs = require("fs"), vm = require("vm");
const els = {};
const element = () => ({ innerHTML: "", textContent: "", style: {}, dataset: {}, classList: { add() {}, remove() {}, toggle() {} },
  querySelector: () => null, querySelectorAll: () => [], contains: () => false, setAttribute() {}, appendChild() {} });
const page = {
  console, URLSearchParams, CSS: { escape: s => String(s) }, navigator: {}, location: { hash: "", hostname: "x" },
  setTimeout() {}, setInterval() {}, clearTimeout() {}, clearInterval() {}, requestAnimationFrame() {}, addEventListener() {},
  matchMedia: () => ({ matches: false }), localStorage: { getItem: () => null, setItem() {} },
  document: { addEventListener() {}, getElementById: id => els[id] || null, querySelector: () => null, querySelectorAll: () => [],
    documentElement: { getAttribute: () => "a", setAttribute() {} } },
};
page.window = page;
page.els = els;
page.element = element;
vm.createContext(page);
for (const name of FILES) vm.runInContext(fs.readFileSync(name, "utf-8"), page, { filename: name });
const drawn = {};
page.drawn = drawn;
vm.runInContext(TEST, page);
Promise.resolve(page.done).then(() => process.stdout.write(JSON.stringify(drawn)));
"""


class Attributes(HTMLParser):
    """Every element with its attributes as the browser would see them."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestNamesStayText(unittest.TestCase):
    def draw(self, test):
        files = [os.path.join(JS, "i18n.js"), os.path.join(JS, "app.js")] + sorted(glob.glob(os.path.join(JS, "skins", "*.js")))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "draw.js")
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"const FILES = {json.dumps(files)};\nconst TEST = {json.dumps(test)};\n{PAGE}")
            run = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        return json.loads(run.stdout)

    def check(self, html, where):
        elements = Attributes(html).elements
        self.assertTrue(elements, where)
        for tag, attrs in elements:
            self.assertNotEqual(attrs.get("src"), "x", f"{where}: a name became a <{tag}>")
            for name, value in attrs.items():
                self.assertNotIn("pwn", name, f"{where}: a name became attributes of a <{tag}>")
                if name.startswith("on"):  # without its string literals, the handler is only FrameLoad's own code
                    code = re.sub(r'"(?:[^"\\]|\\.)*"', '""', value or "")
                    self.assertNotIn("pwn", code, f"{where}: {name} of <{tag}>")
                if name == "style":
                    self.assertNotIn("pwn", re.sub(r'url\("[^"\\()\']*"\)', "", value or ""), f"{where}: style of <{tag}>")
        return elements

    GAME = """
      const nasty = %s;
      const game = extra => Object.assign({ package: nasty, title: nasty, thumbnail_url: "/api/installed/artwork/" + nasty,
        kind: "quest", is_vr: true, version_name: nasty, device_name: nasty, is_external: true, last_played: 1790000000,
        playtime_seconds: 7200, apk_size: 5, port_error: nasty, headset: nasty, engine: nasty, last_session: { abnormal: true },
        compat: { level: "ready", label: nasty }, community: { status: "working", label: nasty, note: nasty },
        artwork: { colors: [nasty, 'red;x:y"'], pending: [] } }, extra);
      state.installed = [game({}), game({ is_running: true }), game({ is_running: true, is_vr: false, kind: "flat" }),
        game({ port_failed: true, compat: { level: "needs_port", label: nasty } }), game({ compat: { level: "blocked", label: nasty } })];
      state.updates = { games: [{ package: nasty, new_version: nasty, size_formatted: nasty }] };
    """ % json.dumps(NASTY)

    def test_the_library_in_every_look(self):
        drawn = self.draw(self.GAME + """
          for (const id of ["", ..."abcdef"]) for (const first of [0, 1, 2, 3]) {
            const games = [state.installed[first], ...state.installed.filter((g, i) => i !== first)];
            const ctx = Object.assign(skinContext(), { games, query: "", recent: games, root: element() });
            if (id) SKIN_VIEWS[id].library(ctx); else defaultLibraryView(ctx);
            drawn[(id || "default") + first] = ctx.root.innerHTML;
          }
        """)
        self.assertEqual(len(drawn), 28)
        for look, html in drawn.items():
            pictures = [attrs for tag, attrs in self.check(html, f"look {look}") if tag == "img"]
            self.assertTrue(pictures, look)
        for first in "0123":
            style = [attrs["style"] for _, attrs in Attributes(drawn["c" + first]).elements if "c-show" in attrs.get("class", "")]
            self.assertEqual(style, ["--c-top:#2a1640;--c-bottom:#07080d"])  # not colours: the look's own

    def test_the_storage_tab(self):
        drawn = self.draw(self.GAME + """
          els["storage-games-list"] = element();
          state.storage.data = { games: state.installed };
          renderStorageGames();
          drawn.storage = els["storage-games-list"].innerHTML;
        """)
        rows = [attrs for _, attrs in self.check(drawn["storage"], "storage") if "storage-game-row" in attrs.get("class", "")]
        self.assertEqual([r["data-package"] for r in rows], [NASTY] * 5)
        self.assertEqual(rows[0]["onclick"], f"toggleStorageGameSelection({json.dumps(NASTY)})")

    def test_save_backups_and_moves(self):
        drawn = self.draw(self.GAME + """
          for (const id of ["storage-backups-list", "storage-moves"]) els[id] = element();
          const backup = extra => Object.assign({ package: nasty, title: nasty, filename: nasty, kind: "manual", complete: false, installed: true, modified: 1790000000, size_bytes: 5 }, extra);
          state.storage.backups = { backups: [backup({}), backup({ installed: false, kind: nasty })], skipped: [{ package: nasty, title: nasty, size_bytes: 5 }], total_bytes: 10 };
          renderSaveBackups();
          drawn.backups = els["storage-backups-list"].innerHTML;
          state.storage.backups = { backups: [], error: nasty };
          renderSaveBackups();
          drawn.backupsError = els["storage-backups-list"].innerHTML;
          state.moves = [{ id: nasty, title: nasty, target_name: nasty, packages: [nasty, nasty], number: 1, step: "copying", total: 5, percent: 3,
            written_formatted: nasty, total_formatted: nasty, running: true }, { id: "done", running: false }];
          renderMoves();
          drawn.moves = els["storage-moves"].innerHTML;
          state.activity.move = { label: nasty, percent: 3 };
          els["dock-activity"] = element();
          renderShellStatus();
          drawn.dock = els["dock-activity"].innerHTML;
        """)
        for where, html in drawn.items():
            self.check(html, where)
        buttons = [attrs["onclick"] for tag, attrs in Attributes(drawn["backups"] + drawn["moves"]).elements if tag == "button"]
        both = f"({json.dumps(NASTY)}, {json.dumps(NASTY)})"
        self.assertEqual(buttons, ["restoreSaveBackup" + both, "deleteSaveBackup" + both, "deleteSaveBackup" + both,
                                   f"cancelMove({json.dumps(NASTY)})"])

    def test_mods_songs_and_error_texts(self):
        drawn = self.draw(self.GAME + """
          for (const part of ["list", "section", "open", "title", "hint"]) els[`modal-mods-${part}`] = element();
          els["library-view"] = element();
          const answer = (status, data) => async () => ({ status, ok: status === 200, text: async () => JSON.stringify(data) });
          fetch = answer(200, { mods: [{ id: "song:" + nasty, name: nasty, type: "custom_song", size_formatted: "1 B" }] });
          console = { error() {} };
          state.selectedGame = { package: "com.beat.game" };
          done = loadModalMods("com.beat.game").then(async () => {
            drawn.mods = els["modal-mods-list"].innerHTML;
            fetch = answer(500, { error: nasty });
            await loadModalMods("com.beat.game");
            drawn.modsError = els["modal-mods-list"].innerHTML;
            await loadInstalled();
            drawn.libraryError = els["library-view"].innerHTML;
          });
        """)
        for where, html in drawn.items():
            self.check(html, where)
        delete = [attrs["onclick"] for tag, attrs in Attributes(drawn["mods"]).elements if tag == "button"]
        self.assertEqual(delete, [f'deleteModalMod("com.beat.game", {json.dumps("song:" + NASTY)})'])

    def test_browse_sources_and_notices(self):
        drawn = self.draw(self.GAME + """
          const app = { id: nasty, name: nasty, package_name: nasty, source: nasty, source_name: nasty, kind: "flat", summary: nasty,
            size_formatted: nasty, version_name: nasty, thumbnail_url: "https://x.example/" + nasty, update_available: false,
            installed_source: "other", installed_source_name: nasty, blocked: nasty };
          state.catalog.source = "all";
          const show = (id, draw) => { els[id] = element(); draw(els[id]); drawn[id] = els[id].innerHTML; };
          drawn.card = buildGameCardHTML(app, new Set([nasty])) + buildGameCardHTML({ ...app, kind: "quest", update_available: true }, new Set());
          state.appSources = { local: true, loaded: true, list: [{ id: nasty, name: nasty, url: nasty, fingerprint: nasty, size_hint: nasty, enabled: true }] };
          show("app-sources-list", renderAppSourcesList);
          show("catalog-source-select", renderAppSourceSelect);
          show("modal-also-in", () => renderAlsoIn({ also_in: [app] }));
          show("modal-compat", el => renderCompatNotice(el, { level: nasty, label: nasty, issues: [{ severity: nasty, message: nasty }] }));
          show("modal-community", el => renderCommunityNotice(el, { status: nasty, label: nasty, note: nasty, version: nasty,
            reports: nasty, settings_text: [nasty], url: "https://frameload.crypto90.de/" + nasty }));
          show("modal-media", () => renderAppMedia({ screenshots: ["https://x.example/" + nasty], video: "https://youtu.be/" + nasty }));
          drawn.downloads = downloadActions({ id: nasty, status: "completed", game: app });
        """)
        self.assertEqual(len(drawn), 8)
        for where, html in drawn.items():
            self.check(html, where)

    def test_a_picture_that_fails_shows_its_fallback_and_then_the_plain_cover(self):
        drawn = self.draw("""
          HTMLImageElement = class { constructor(dataset) { this.dataset = dataset; this.src = "first"; } };
          const heard = [];
          document.addEventListener = (type, listener, capture) => heard.push([type, capture, listener]);
        """ + re.search(r'^document\.addEventListener\("error".*?^\}, true\);$', self.source("app.js"), re.M | re.S).group(0) + """
          const shown = (dataset) => {
            const img = new HTMLImageElement(dataset), out = [];
            for (let i = 0; i < 4; i++) { heard[0][2]({ target: img }); out.push(img.src); }
            return out;
          };
          drawn.registered = heard.map(h => h.slice(0, 2));
          drawn.two = shown({ fallback: "second" });
          drawn.plain = shown({ fallback: "" });
          drawn.none = shown({});
        """)
        cover = "/static/assets/fallback_cover.svg"
        self.assertEqual(drawn["registered"], [["error", True]])  # error events do not bubble
        self.assertEqual(drawn["two"], ["second", cover, cover, cover])
        self.assertEqual(drawn["plain"], [cover] * 4)
        self.assertEqual(drawn["none"], ["first"] * 4)

    @staticmethod
    def source(name):
        with open(os.path.join(JS, name), encoding="utf-8") as f:
            return f.read()


class TestInlineHandlers(unittest.TestCase):
    def test_no_value_is_put_into_a_handler_between_quotes(self):
        # jsArg() writes its own quotes; '${...}' inside a handler is only for the fixed names listed here.
        fixed = {"id", "k.id", "key", "k", "j.key", "SORTABLE[key]", "spec.key", "p.id", "code"}
        for path in [os.path.join(JS, "app.js"), os.path.join(JS, "gamepad.js")] + glob.glob(os.path.join(JS, "skins", "*.js")):
            with open(path, encoding="utf-8") as f:
                source = f.read()
            found = re.findall(r"""\bon[a-z]+="[^"]*?'\$\{([^}]+)\}'""", source)
            self.assertLessEqual(set(found), fixed, os.path.basename(path))
            self.assertNotIn("this.src='${", source.replace("this.src = '${", "this.src='${"), os.path.basename(path))


if __name__ == "__main__":
    unittest.main()
