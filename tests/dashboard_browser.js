// The dashboard in a real browser: focus, dialogs, errors, a server that goes away. test_dashboard_browser.py starts it
// with the address of tests/dashboard_server.py; by hand: node tests/dashboard_browser.js http://127.0.0.1:<port>/ [name ...]
// Prints {"<check>": null | "<what went wrong>"}, or {"skip": "<why>"} without Playwright and its Chromium.
const assert = require("assert");
const [url, ...only] = process.argv.slice(2);
const LOOKS = ["a", "b", "c", "d", "e", "f"];
const GAMMA = "com.studio.gamma";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// A gamepad the page can read: pad.press(0) is A, 1 is B, 3 is Y, 4 and 5 are LB and RB, 12 to 15 the D-pad.
function gamepad() {
  const pad = { id: "Test Pad", index: 0, connected: true, mapping: "standard", axes: [0, 0, 0, 0],
    buttons: Array.from({ length: 17 }, () => ({ pressed: false, value: 0 })) };
  navigator.getGamepads = () => [pad];
  const frames = async (n) => { for (let i = 0; i < n; i++) await new Promise(requestAnimationFrame); };
  window.pad = { async press(button) {
    gamepadNav.repeatDelay = 5000;  // held for a moment on a busy machine it is still one press
    gamepadNav.lastAxisTime = 0;
    pad.buttons[button] = { pressed: true, value: 1 };
    await frames(3);
    pad.buttons[button] = { pressed: false, value: 0 };
    await frames(3);
  } };
}

// Where the focus is, for the controller (ring) and for the browser. They must be the same.
const focus = (page) => page.evaluate(() => {
  const name = (el) => (!el || el === document.body ? "" : el.id ? `#${el.id}`
    : ((el.closest("[data-nav-key]") || {}).dataset || {}).navKey || el.textContent.trim());
  return { ring: name(gamepadNav.focusedElement), browser: name(document.activeElement) };
});
async function focusIs(page, wanted, when) {
  let now;
  for (let i = 0; i < 40; i++) {
    now = await focus(page);
    if (now.ring === wanted && now.browser === wanted) return;
    await sleep(25);
  }
  assert.fail(`${when}: the focus is on ${JSON.stringify(now)}, not on ${wanted}`);
}
const tileKey = (look) => ({ b: "app", e: "row" }[look] || "tile");
const focusTile = (page, look) => page.evaluate((key) =>
  gamepadNav.setFocus(document.querySelector(`#library-view [data-nav-key="${key}"]`)), `${tileKey(look)}:${GAMMA}`);
// The same page in another look, as System > Appearance changes it.
const wear = async (page, look) => {
  await page.evaluate((l) => applySkin(l, "light"), look);
  await until(page, (l) => document.getElementById("skin-css").sheet && document.getElementById("skin-css").sheet.href.endsWith(`/${l}.css`), look);
};
const toasts = (page) => page.evaluate(() => Array.from(document.querySelectorAll(".toast")).map((t) =>
  [t.className.replace(/^toast toast-/, ""), t.dataset.text]));
const until = (page, what, arg) => page.waitForFunction(what, arg, { timeout: 6000, polling: 50 });
// Answers of the server, changed or held back.
const answer = (page, path, body, status = 200) => page.route((u) => u.pathname === path, (route) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(typeof body === "function" ? body(route.request()) : body) }));
const change = (page, path, edit) => page.route((u) => u.pathname === path, async (route) => {
  const response = await route.fetch();
  const data = await response.json();
  await route.fulfill({ response, json: edit(data) || data });
});

const checks = {
  // --- the focus -------------------------------------------------------------------------------
  async "a redraw keeps the focused game, also when it starts"(open) {
    const page = await open({ look: "a" });
    let runs = false;
    await change(page, "/api/installed", (d) => { d.games.find((g) => g.package === GAMMA).is_running = runs; });
    for (const look of LOOKS) {
      await wear(page, look);
      await focusTile(page, look);
      await page.evaluate(() => renderInstalledGrid());
      await focusIs(page, `${tileKey(look)}:${GAMMA}`, `look ${look}, redrawn`);
      runs = !runs;
      await page.evaluate((pkg) => { state.play.dismissed.add(pkg); return refreshRunningGames(); }, GAMMA);
      assert.equal(await page.evaluate((pkg) => state.installed.find((g) => g.package === pkg).is_running, GAMMA), runs);
      await focusIs(page, `${tileKey(look)}:${GAMMA}`, `look ${look}, the game ${runs ? "started" : "ended"}`);
    }
  },
  async "a dialog takes the focus, keeps it and gives it back"(open) {
    const page = await open({ look: "a" });
    for (const look of LOOKS) {
      await wear(page, look);
      await focusTile(page, look);
      await page.evaluate((pkg) => openGameModal(pkg, "installed"), GAMMA);
      await focusIs(page, "Launch in VR", `look ${look}, game page`);
      for (let i = 0; i < 10; i++) {
        await page.keyboard.press(i % 3 ? "Tab" : "Shift+Tab");
        const outside = await page.evaluate(() => document.activeElement !== document.body
          && !document.activeElement.closest("#game-modal, .scroll-rail") && document.activeElement.outerHTML.slice(0, 120));
        assert.equal(outside, false, `look ${look}: Tab left the dialog`);
      }
      await page.evaluate(() => gamepadNav.setFocus(Array.from(document.querySelectorAll("#modal-actions button")).find((b) => b.textContent === "Uninstall")));
      await page.evaluate(() => pad.press(0));  // Uninstall asks in a dialog of its own
      await focusIs(page, "#confirm-no", `look ${look}, question`);
      await page.evaluate(() => renderInstalledGrid());  // behind the dialogs
      await page.evaluate(() => pad.press(1));
      await focusIs(page, "Uninstall", `look ${look}, question closed`);
      await page.evaluate(() => pad.press(1));
      await focusIs(page, `${tileKey(look)}:${GAMMA}`, `look ${look}, game page closed`);
    }
  },
  async "somebody who points gets no ring on the page"(open) {
    const page = await open({ look: "d" });
    await page.click(`[data-nav-key="tile:${GAMMA}"] .card-title`);
    await focusIs(page, "Launch in VR", "game page");
    await page.click("#modal-close-btn");
    await sleep(300);
    assert.equal(await page.evaluate(() => document.querySelectorAll(".gamepad-focused").length), 0);
    assert.equal((await focus(page)).ring, "");
  },
  async "an uninstalled game hands the focus to its neighbour"(open) {
    const page = await open({ look: "d" });
    await focusTile(page, "d");
    const next = await page.evaluate((key) => document.querySelector(`[data-nav-key="${key}"]`).nextElementSibling.dataset.navKey, `tile:${GAMMA}`);
    await change(page, "/api/installed", (d) => { d.games = d.games.filter((g) => g.package !== GAMMA); });
    await page.evaluate(() => loadInstalled());
    await focusIs(page, next, "after the uninstall");
  },
  async "Enter presses what Tab reached, not what the arrows reached before"(open) {
    const page = await open({ look: "d", tab: "storage" });
    await until(page, () => document.querySelector(".storage-game-row"));
    await page.evaluate(() => gamepadNav.setFocus(document.getElementById("storage-select-all-btn")));
    await page.keyboard.press("ArrowUp");
    await page.evaluate(() => { gamepadNav.setFocus(document.getElementById("storage-select-all-btn")); });
    await page.evaluate(() => document.getElementById("storage-refresh-btn").focus());
    await page.keyboard.press("Tab");
    await focusIs(page, "#storage-menu-btn", "after Tab");
    await page.keyboard.press("Enter");
    const now = await page.evaluate(() => [state.storage.selectedPackages.size, document.getElementById("storage-dropdown-menu").classList.contains("open")]);
    assert.deepEqual(now, [0, true]);
  },
  async "tiles, rows and cards open with Tab and Enter, once"(open) {
    for (const look of LOOKS) {
      const page = await open({ look });  // looks a and f wrap openGameModal when they start
      await page.evaluate(() => { window.opened = 0; const real = openGameModal; window.openGameModal = (...a) => { window.opened++; return real(...a); }; });
      const keys = { a: ["lead", "cap", "tile"], b: ["card", "app"], c: ["tile"], d: ["recent", "tile"], e: ["row"], f: ["recent", "tile"] }[look];
      for (const key of keys) {
        const before = await page.evaluate(() => window.opened);
        const twice = look === "c" || look === "e";  // the first press chooses, the second opens
        await page.evaluate((k) => {
          const el = document.querySelector(`#library-view [data-nav-key^="${k}:"]:not([hidden])`);
          if (el.tabIndex < 0) throw new Error("not reachable with Tab");
          el.focus();
        }, key);
        await page.keyboard.press("Enter");
        if (twice && !(await page.evaluate(() => !!gamepadNav.getActiveModal()))) await page.keyboard.press("Enter");
        await until(page, () => document.getElementById("game-modal").classList.contains("open"));
        assert.equal(await page.evaluate(() => window.opened), before + 1, `look ${look}, ${key}`);
        await page.evaluate(() => closeModal());
      }
      await page.evaluate(() => goToTab("catalog"));
      await until(page, () => document.querySelector("#catalog-grid .game-card"));
      await page.evaluate(() => document.querySelector("#catalog-grid .game-card").focus());
      await page.keyboard.press("Space");
      await until(page, () => document.getElementById("game-modal").classList.contains("open"));
    }
  },
  async "a controller chooses a drive and stays on it"(open) {
    const page = await open({ look: "a", tab: "storage" });
    for (const look of LOOKS) {
      await wear(page, look);
      await page.evaluate(() => selectStorageDrive("internal"));
      await until(page, () => state.storage.data.active_device.id === "internal" && document.querySelector('[data-nav-key="drive:internal"][aria-pressed="true"]'));
      await page.evaluate(() => gamepadNav.setFocus(document.querySelector('[data-nav-key="drive:internal"]')));
      await page.evaluate(() => pad.press(15));
      await sleep(250);
      await focusIs(page, "drive:ext_card", `look ${look}, D-pad right`);
      await page.evaluate(() => pad.press(0));
      await until(page, () => state.storage.data.active_device.id === "ext_card" && document.querySelector('[data-nav-key="drive:ext_card"][aria-pressed="true"]'));
      await focusIs(page, "drive:ext_card", `look ${look}, drive opened`);
      assert.deepEqual(await page.evaluate(() => Array.from(document.querySelectorAll(".storage-game-title")).map((t) => t.textContent)), ["Delta Dash"]);
    }
  },
  async "LB, RB and Y do nothing behind a dialog"(open) {
    const page = await open({ look: "a" });
    await page.evaluate((pkg) => openGameModal(pkg, "installed"), GAMMA);
    for (const button of [5, 4, 5, 3]) await page.evaluate((b) => pad.press(b), button);
    await focusIs(page, "Launch in VR", "in the dialog");
    assert.equal(await page.evaluate(() => state.activeTab), "library");
    await page.evaluate(() => pad.press(1));
    await focusTile(page, "a");
    await page.evaluate(() => pad.press(4));  // to System and Storage: a section starts at its first item
    await page.evaluate(() => pad.press(4));
    await focusIs(page, "drive:internal", "Storage");
    assert.equal(await page.evaluate(() => state.activeTab), "storage");
  },
  async "a controller reaches links and text areas"(open) {
    const page = await open({ look: "a", tab: "system" });
    const reached = await page.evaluate(() => gamepadNav.getFocusableCandidates().filter((el) => el.tagName === "A").length);
    assert.ok(reached > 3, `${reached} links`);
    await page.evaluate(() => { gamepadNav.setFocus(document.querySelector('[onclick="openMirrorModal()"]')); return pad.press(0); });
    await until(page, () => gamepadNav.focusedElement && gamepadNav.focusedElement.id === "mirror-config-input");
    assert.notEqual((await focus(page)).browser, "#mirror-config-input", "moving past a text field must not open the keyboard");
    await page.evaluate(() => pad.press(0));
    await focusIs(page, "#mirror-config-input", "A starts typing");
  },
  // --- answers that say no ---------------------------------------------------------------------
  async "a library that cannot be read is not an empty one"(open) {
    for (const [status, body] of [[200, { games: [], error: "The drive went away" }], [500, { error: "The drive went away" }]]) {
      let broken = true;
      const page = await open({ look: "a", before: (p) => p.route("**/api/installed", (route) => (broken
        ? route.fulfill({ status, json: body }) : route.continue())) });
      const text = await page.innerText("#library-view");
      assert.match(text, /could not be loaded\. The drive went away/);
      assert.doesNotMatch(text, /is empty/);
      broken = false;
      await page.evaluate(() => refreshRunningGames());  // the next look, without pressing Try Again
      assert.equal(await page.evaluate(() => document.querySelectorAll('#library-view [data-nav-key^="tile:"]').length), 6);
      broken = true;
      await page.evaluate(() => loadInstalled());  // one failed look later: the last good list stays
      assert.equal(await page.evaluate(() => document.querySelectorAll('#library-view [data-nav-key^="tile:"]').length), 6);
    }
  },
  async "no action reports a success the server did not"(open) {
    const actions = {
      fixKeyring: "fixKeyring()", installLepton: "installLepton()", clean: "executeCleanCache()", backup: `backupSaves("${GAMMA}")`,
      stop: `stopGame("${GAMMA}")`, stopAll: "stopRunningGames()", clear: "clearCompletedDownloads()", update: `updateGame("${GAMMA}")`,
      updateAll: "updateAllGames()", updateApps: "updateAllApps()", sync: "syncCatalog()", queue: "queueDownload(state.catalog.items[0].id)",
      mod: 'deleteModalMod("x.y", "z")', uninstall: `uninstallGame("${GAMMA}")`, shaders: "cleanShaderCaches()", steam: "restartSteam()",
      mirror: "testMirrorConnection()", guard: "saveGuardSettings()", code: "showPairingCode()", window: "setCloseOnVrStart(true)",
    };
    for (const [status, body] of [[200, { success: false, error: "No room on the drive" }], [500, { error: "No room on the drive" }]]) {
      const page = await open({ look: "a" });
      await until(page, () => state.catalog.items.length);
      await page.route((u) => u.pathname.startsWith("/api/"), (route) => (route.request().method() === "POST"
        ? route.fulfill({ status, json: body }) : route.continue()));
      await page.evaluate(() => { window.confirmDialog = confirmDialog = async () => true; window.chooseInstallDrive = chooseInstallDrive = async () => "internal"; });
      for (const [name, call] of Object.entries(actions)) {
        await page.evaluate(() => document.querySelectorAll(".toast").forEach((t) => t.remove()));
        await page.evaluate(call);
        const said = await toasts(page);
        assert.ok(!said.some(([type]) => type === "success"), `${name} (${status}): ${JSON.stringify(said)}`);
        assert.ok(said.some(([type]) => type === "error"), `${name} (${status}) said nothing: ${JSON.stringify(said)}`);
      }
    }
  },
  async "an update check that did not work says so"(open) {
    const page = await open({ look: "a", before: (p) => answer(p, "/api/updates", { games: { updates_count: 0, games: [] },
      app: { has_update: false, current_version: "1.0.0", latest_version: "1.0.0", is_git: false, checked: false, error: "No connection" } }) });
    await page.evaluate(() => checkForUpdates(true));
    assert.equal(await page.textContent("#sys-update-badge"), "Not Checked");
    const said = (await toasts(page)).map((t) => t[1]).join();
    assert.match(said, /Could not check for updates of FrameLoad/);
    assert.doesNotMatch(said, /up to date/);
  },
  // --- FrameLoad does not answer ---------------------------------------------------------------
  async "a FrameLoad that stops answering is named, asked less often, and welcomed back"(open) {
    const page = await open({ look: "a" });
    let down = true, asked = 0;
    await page.route((u) => u.pathname.startsWith("/api/"), (route) => { if (!down) return route.continue(); asked++; return route.abort(); });
    await page.evaluate(() => pollNow());
    await page.waitForSelector("#connection-banner", { state: "visible", timeout: 12000 });
    asked = 0;
    await sleep(3000);
    assert.ok(asked <= 2, `${asked} requests in 3 s`);
    await page.evaluate((pkg) => stopGame(pkg), GAMMA);
    assert.ok((await toasts(page)).some(([type, text]) => type === "error" && /does not answer/.test(text)));
    assert.equal(await page.evaluate(() => document.querySelectorAll('#library-view [data-nav-key^="tile:"]').length), 6);
    down = false;
    const again = ["/api/downloads", "/api/system", "/api/installed", "/api/system/perf"].map((path) =>
      page.waitForResponse((r) => new URL(r.url()).pathname === path, { timeout: 9000 }));
    await page.waitForSelector("#connection-banner", { state: "hidden", timeout: 9000 });
    await Promise.all(again);
  },
  async "a page nobody can see asks for nothing, and for everything when it is seen again"(open) {
    const page = await open({ look: "a" });
    const see = (seen) => page.evaluate((s) => {
      Object.defineProperty(document, "hidden", { configurable: true, get: () => !s });
      document.dispatchEvent(new Event("visibilitychange"));
    }, seen);
    await page.waitForLoadState("networkidle");
    await see(false);
    let asked = 0;
    page.on("request", (r) => { if (/\/api\//.test(r.url())) asked++; });
    await page.evaluate(() => pollNow());
    await sleep(2500);
    assert.equal(asked, 0);
    const again = ["/api/downloads", "/api/system", "/api/installed"].map((path) =>
      page.waitForResponse((r) => new URL(r.url()).pathname === path, { timeout: 2000 }));
    await see(true);
    await Promise.all(again);
  },
  async "one failed request is not a lost FrameLoad"(open) {
    const page = await open({ look: "a" });
    await page.route("**/api/downloads", (route) => route.abort(), { times: 1 });
    await page.evaluate(() => pollDownloadsOnce());
    await sleep(1500);
    assert.equal(await page.isVisible("#connection-banner"), false);
  },
  async "Browse does not ask again and again for a page that fails"(open) {
    const page = await open({ look: "a", tab: "catalog", size: { width: 2560, height: 1440 } });
    await until(page, () => state.catalog.items.length >= 80);
    let asked = 0, down = true;
    await page.route((u) => u.pathname === "/api/catalog", (route) => { asked++; return down ? route.abort() : route.continue(); });
    await page.evaluate(() => { state.catalog.hasMore = true; window.scrollTo(0, 1e6); return loadMoreCatalog(); });
    await sleep(3500);
    assert.ok(asked >= 1 && asked <= 3, `${asked} requests`);
    assert.match(await page.innerText("#catalog-infinite-loader"), /Could not load more\.\s*Try Again/);
    down = false;
    await page.click("#catalog-loader-retry");
    await until(page, () => state.catalog.items.length >= 120);
    await page.evaluate(() => window.scrollTo(0, 1e6));
    await until(page, () => state.catalog.items.length === 130);
    assert.equal(await page.isVisible("#catalog-infinite-loader"), false);
  },
  async "after an update the page waits for the new FrameLoad"(open) {
    const page = await open({ look: "a" });
    await answer(page, "/api/updates/app", { success: true });
    let loads = 0;
    page.on("load", () => { loads++; });
    await page.evaluate(() => triggerAppUpdate());
    await sleep(1500);
    let down = true;
    await page.context().route("**/*", (route) => (down ? route.abort() : route.continue()));
    await sleep(3500);
    assert.equal(loads, 0);
    assert.equal(await page.isVisible("#restart-modal"), true);
    assert.equal(await page.isVisible("#connection-banner"), false);
    down = false;
    await page.waitForEvent("load", { timeout: 5000 });
  },
  async "an uninstall nobody confirmed is not called a success"(open) {
    const wait = async (page) => { for (let i = 0; i < 8; i++) { await sleep(80); await page.clock.fastForward(1500); } await sleep(80); };
    let page = await open({ look: "a", clock: true });
    await page.route("**/api/system/uninstall-app", (route) => route.abort());
    await page.evaluate(() => { openUninstallAppModal(); executeUninstallApp(); });
    await wait(page);
    assert.match((await toasts(page)).map((t) => t[1]).join(), /did not start/);
    assert.equal(await page.isVisible("#uninstall-app-modal"), true);
    page = await open({ look: "a", clock: true });
    await page.route((u) => u.pathname.startsWith("/api/"), (route) => route.abort());
    await page.evaluate(() => { executeUninstallApp(); });
    await wait(page);
    const text = await page.innerText("body");
    assert.match(text, /Does Not Answer[^]*uninstall\.sh/);
    assert.doesNotMatch(text, /Successfully/);
  },
  // --- how often it asks -----------------------------------------------------------------------
  async "an idle page asks seldom, and at once when somebody comes back"(open) {
    const page = await open({ look: "a" });
    const perMinute = () => page.evaluate(() => Math.round(polls.reduce((n, poll) => n + 60000 / poll.every(), 0)
      - 60000 / polls.find((p) => /lookAtGuard/.test(p.ask)).every()));  // that one asks only on the System tab
    const away = () => page.evaluate(() => { lastInput -= 61000; });
    let n = await perMinute();
    assert.ok(n <= 40, `${n} requests a minute while somebody is here`);
    await away();
    n = await perMinute();
    assert.ok(n <= 20, `${n} requests a minute when nobody is here`);
    await page.evaluate(() => { state.installed[0].is_running = true; });
    n = await perMinute();
    assert.ok(n <= 10, `${n} requests a minute while a VR game runs`);
    await page.evaluate(() => { state.downloads = [{ status: "downloading" }]; lastInput = Date.now(); });
    assert.equal(await page.evaluate(() => downloadsPace()), 1200);
    await away();
    const next = page.waitForRequest("**/api/installed", { timeout: 2000 });
    await page.mouse.move(200, 200);
    await next;
    // And what it says is what it does.
    await page.evaluate(() => { state.downloads = []; });
    let asked = 0;
    page.on("request", (r) => { if (/\/api\//.test(r.url())) asked++; });
    await sleep(5000);
    assert.ok(asked >= 1 && asked <= 6, `${asked} requests in 5 s`);
  },
  async "the library is asked for alone at first"(open) {
    const early = [];
    let there = false;
    const page = await open({ look: "a", wait: false, before: async (p) => {
      p.on("request", (r) => { if (!there) early.push(new URL(r.url()).pathname); });
      await p.route("**/api/installed", async (route) => { await sleep(900); there = true; await route.continue(); });
    } });
    assert.match(await page.innerText("#library-view"), /Loading your library/);
    await until(page, () => state.storage.data && state.updates.app);
    assert.deepEqual(early.filter((p) => /storage|updates|doctor/.test(p)), []);
  },
  async "missing pictures are drawn, however long the library takes"(open) {
    let drawn = null;
    const page = await open({ look: "a", wait: false, before: async (p) => {
      await p.route("**/api/installed", async (route) => {
        const response = await route.fetch(), data = await response.json();
        data.games[1].artwork = { pending: ["icon"], cover: false, icon: false, colors: ["#112233", "#445566"] };
        await sleep(2200);
        await route.fulfill({ response, json: data });
      });
      await p.route("**/api/installed/artwork/*", (route) => {
        if (route.request().method() !== "POST") return route.fulfill({ status: 404, body: "" });
        drawn = route.request().postDataJSON();
        return route.fulfill({ json: { success: true } });
      });
    } });
    for (let i = 0; i < 80 && !drawn; i++) await sleep(50);
    assert.match((drawn || { slots: {} }).slots.icon || "nothing", /^data:image\/png/);
    await page.close();
  },
  // --- answers that come late ------------------------------------------------------------------
  async "settings are saved to the game they were read from"(open) {
    const page = await open({ look: "a" });
    let wait = 400;
    await page.route(`**/api/installed/tuning/${GAMMA}`, async (route) => { await sleep(wait); await route.continue(); });
    let saved = null;
    await page.route("**/api/installed/tuning", (route) => { saved = route.request().postDataJSON().package; return route.fulfill({ json: { success: true } }); });
    await page.evaluate(async (pkg) => { openTuningModal(pkg); await openTuningModal("com.studio.beta"); }, GAMMA);
    await sleep(700);
    wait = 20000;
    assert.match(await page.textContent("#tuning-modal-title"), /Beta Beats/);
    await page.evaluate((pkg) => { openTuningModal(pkg); }, GAMMA);  // asked for, not here yet: the form is still Beta's
    await page.click("#btn-save-tuning");
    await until(page, () => !document.getElementById("btn-save-tuning").disabled);
    assert.equal(saved, "com.studio.beta");
  },
  async "notes and mods of the last game stay off the next one's page"(open) {
    const page = await open({ look: "a" });
    await until(page, () => state.catalog.items.length > 3);
    const [first, second] = await page.evaluate(() => state.catalog.items.slice(0, 2).map((g) => g.id));
    await page.route(`**/api/catalog/notes/${first}`, async (route) => { await sleep(500); await route.fulfill({ json: { notes: "Notes of the first" } }); });
    await answer(page, `/api/catalog/notes/${second}`, { notes: "" });
    await page.evaluate(([a, b]) => { openGameModal(a, "catalog"); openGameModal(b, "catalog"); }, [first, second]);
    await sleep(800);
    assert.equal(await page.textContent("#modal-game-notes"), "");
    await page.route((u) => u.pathname === "/api/installed/mods", async (route) => {
      const slow = route.request().url().includes(GAMMA);
      if (slow) await sleep(500);
      await route.fulfill({ json: { mods: slow ? [{ id: "x", name: "Mod of Gamma", type: "mod", size_formatted: "1 B" }] : [] } });
    });
    await page.evaluate((pkg) => { openGameModal(pkg, "installed"); openGameModal("com.studio.beta", "installed"); }, GAMMA);
    await sleep(800);
    assert.doesNotMatch(await page.textContent("#modal-mods-list"), /Gamma/);
  },
  async "Restart starts nothing that could not be stopped"(open) {
    for (const stops of [false, true]) {
      const page = await open({ look: "a" });
      let running = true, launched = 0;
      await change(page, "/api/installed", (d) => { d.games.find((g) => g.package === GAMMA).is_running = running; });
      await page.route("**/api/installed/launch", (route) => { launched++; return route.fulfill({ json: { success: true } }); });
      await page.route("**/api/installed/stop", (route) => { running = !stops; return route.fulfill({ json: stops ? { success: true, stopped: true }
        : { success: false, error: "The game's container could not be stopped." } }); });
      await page.evaluate(() => refreshRunningGames());
      await until(page, () => document.getElementById("play-overlay").classList.contains("open"));
      await page.evaluate(() => playOverlayRestart());
      await sleep(200);
      assert.equal(launched, stops ? 1 : 0);
      if (!stops) assert.ok((await toasts(page)).some(([type, text]) => type === "error" && /could not be stopped/.test(text)));
    }
  },
  async "Browse keeps its pages, and never shows a title twice"(open) {
    const page = await open({ look: "a", tab: "catalog" });
    await page.evaluate(async () => { while (state.catalog.items.length < 120) { await loadMoreCatalog(); await new Promise((r) => setTimeout(r, 20)); } });
    let edit = false;
    await change(page, "/api/catalog", (d) => { if (edit) d.items.filter((g) => g.name === "Test Title 001").forEach((g) => { g.is_installed = true; }); });
    await page.evaluate(() => { goToTab("library"); goToTab("catalog"); });
    assert.equal(await page.evaluate(() => document.querySelectorAll("#catalog-grid .game-card").length >= 120), true);
    edit = true;
    await page.evaluate(() => { goToTab("library"); goToTab("catalog"); });
    await until(page, () => document.querySelector("#catalog-grid .badge.installed"));
    await page.evaluate(() => { state.catalog.query = "Title 00"; return loadCatalog(); });
    await page.evaluate(async () => { state.catalog.hasMore = true; await loadCatalog(2, true); });  // there is no second page
    const names = await page.evaluate(() => Array.from(document.querySelectorAll("#catalog-grid .card-title")).map((t) => t.textContent));
    assert.deepEqual([names.length, new Set(names).size], [11, 11]);
  },
  async "an empty Browse says why"(open) {
    const page = await open({ look: "a" });
    const none = { items: [], total_count: 0, page: 1, total_pages: 1, mirror_enabled: true };
    await answer(page, "/api/catalog", none);
    const says = async (query, games) => page.evaluate(async ([q, n]) => {
      Object.assign(state, { mirrorGames: n });
      state.catalog.query = q;
      await loadCatalog();
      return document.getElementById("catalog-grid").innerText;
    }, [query, games]);
    assert.match(await says("", 0), /has not been downloaded yet/);
    assert.match(await says("zelda", 0), /has not been downloaded yet/);
    assert.match(await says("zelda", 130), /No VR games match your search/);
    await answer(page, "/api/catalog/sync", { success: false, message: "The mirror refused access." });
    await answer(page, "/api/mirrors", { enabled: true, catalog_game_count: 0, active_base_url: "x" });
    await says("", 0);
    await page.evaluate(() => syncCatalog());
    assert.match(await page.innerText("#catalog-grid"), /The mirror refused access/);
    await answer(page, "/api/catalog", { error: "Broken" }, 500);
    assert.match(await says("", 0), /Could not load the catalog\. Broken\s*Try Again/i);
  },
  async "finished downloads are announced once, and not again at every start"(open) {
    let tasks = ["one", "two", "three"].map((id) => ({ id, status: "completed", progress_percent: 100, game: { name: `App ${id}`, package_name: `x.${id}` } }));
    let library = 0;
    const page = await open({ look: "a", before: async (p) => {
      p.on("request", (r) => { if (/\/api\/installed$/.test(r.url())) library++; });
      await answer(p, "/api/downloads", () => ({ tasks, pending_links: [], porting_job: null }));
    } });
    assert.deepEqual((await toasts(page)).filter((t) => /installed/.test(t[1])), []);
    assert.ok(library <= 2, `${library} times the library`);
    tasks = tasks.concat([{ ...tasks[0], id: "four", status: "installing", game: { name: "App four" } }]);
    await page.evaluate(() => pollDownloads());
    tasks = tasks.map((t) => ({ ...t, status: "completed" }));
    await page.evaluate(async () => { await pollDownloads(); await pollDownloads(); });
    assert.deepEqual((await toasts(page)).filter((t) => /installed/.test(t[1])), [["success", "App four is installed."]]);
  },
  // --- storage, pairing, a paired phone --------------------------------------------------------
  async "Select All means what the filter shows"(open) {
    const page = await open({ look: "a", tab: "storage" });
    await until(page, () => document.querySelectorAll(".storage-game-row").length === 5);
    await page.fill("#storage-search-input", "org.apps");
    assert.equal(await page.textContent("#storage-select-all-btn"), "Select Shown (2)");
    await page.click("#storage-select-all-btn");
    const picked = () => page.evaluate(() => Array.from(state.storage.selectedPackages).sort());
    assert.deepEqual(await picked(), ["org.apps.notes", "org.apps.radio"]);
    await page.fill("#storage-search-input", "radio");
    assert.match(await page.innerText("#storage-batch-bar"), /2 games \(.*\), 1 hidden by the filter/);
    await page.click("#storage-select-all-btn");
    assert.deepEqual(await picked(), ["org.apps.notes"]);
  },
  async "Move Selected keeps the chosen drive and asks first"(open) {
    const page = await open({ look: "a", tab: "storage" });
    await until(page, () => document.querySelectorAll(".storage-game-row").length === 5);
    const sent = [];
    let done = null;
    await page.route("**/api/storage/batch-move", async (route) => {
      sent.push(route.request().postDataJSON());
      await new Promise((r) => { done = r; });
      await route.fulfill({ json: { success: true, moved_count: 2, total_formatted: "2 KB", results: [] } });
    });
    await change(page, "/api/installed", (d) => { d.games.find((g) => g.package === GAMMA).is_running = true; });
    await page.evaluate((pkg) => { state.play.dismissed.add(pkg); return refreshRunningGames(); }, GAMMA);
    await page.click(`[data-package="${GAMMA}"].storage-game-row`);
    await page.selectOption("#batch-move-target", "ext_stick");
    await page.click('[data-package="com.studio.beta"].storage-game-row');
    assert.equal(await page.inputValue("#batch-move-target"), "ext_stick");
    await page.click("#batch-move-btn");
    await until(page, () => document.getElementById("confirm-modal").classList.contains("open"));
    assert.equal(sent.length, 0);
    assert.match(await page.innerText("#confirm-modal"), /Move 2 games to USB Drive \(stick\)\?[^]*Gamma Golf is running/);
    await page.click("#confirm-yes");
    await until(page, () => document.getElementById("batch-move-btn").disabled);
    await page.evaluate(() => executeBatchMove());  // a second press, however it is sent
    done();
    await until(page, () => state.storage.activeDeviceId === "ext_stick");
    assert.deepEqual(sent.map((s) => [s.target_device_id, s.packages.length]), [["ext_stick", 2]]);
  },
  async "a drive without room is named, and nothing is queued"(open) {
    const page = await open({ look: "a" });
    await until(page, () => state.catalog.items.length);
    let queued = 0;
    await page.route("**/api/downloads/queue", (route) => { queued++; return route.fulfill({ json: { success: true } }); });
    await page.evaluate(() => { state.catalog.items[0].size_bytes = 1e18; return queueDownload(state.catalog.items[0].id); });
    assert.equal(queued, 0);
    assert.match((await toasts(page)).map((t) => t[1]).join(), /Not enough free space for Test Title 000\. It needs about .* free/);
  },
  async "a second pairing code outlives the first one's end"(open) {
    const page = await open({ look: "a", tab: "system", clock: true });
    let n = 0;
    await page.route("**/api/access/code", (route) => { n++; return route.fulfill({ json: { code: `CODE-${n}`, expires_in: 300 } }); });
    await page.evaluate(() => showPairingCode());
    await page.clock.fastForward(200000);
    await page.evaluate(() => showPairingCode());
    await page.clock.fastForward(150000);
    assert.equal(await page.isVisible("#access-code-box"), true);
    assert.equal(await page.textContent("#access-code"), "CODE-2");
    assert.match(await page.textContent("#access-code-left"), /^2m (29|30|31)s$/);
    await page.clock.fastForward(152000);
    assert.equal(await page.isVisible("#access-code-box"), false);
  },
  async "typing on a paired phone leaves the headset's keyboard alone"(open) {
    for (const remote of [true, false]) {
      let asked = 0;
      const page = await open({ look: "a", before: async (p) => {
        if (remote) await p.route((u) => u.pathname === "/", async (route) => {
          const response = await route.fetch();
          await route.fulfill({ response, body: (await response.text()).replace('<html lang="en"', '<html lang="en" data-remote="1"') });
        });
        await p.route("**/api/system/keyboard", (route) => { if (route.request().method() === "POST") asked++; return route.fulfill({ json: { supported: true, auto_trigger: true } }); });
      } });
      await page.click("#search-input");
      await page.evaluate(() => gamepadNav.triggerSearch());
      await sleep(200);
      assert.equal(asked > 0, !remote, `remote ${remote}: asked ${asked} times`);
      assert.equal(await page.isVisible("#btn-search-osk"), !remote);
      await page.evaluate(() => goToTab("system"));
      assert.equal(await page.isVisible("#keyboard-card"), !remote);
    }
  },
};

process.on("unhandledRejection", () => {});  // an answer held back until after its page was closed

(async () => {
  let browser;
  try {
    browser = await require("playwright").chromium.launch();
  } catch (e) {
    console.log(JSON.stringify({ skip: String(e.message).split("\n")[0] }));
    return;
  }
  const results = {};
  const names = Object.keys(checks).filter((name) => !only.length || only.some((part) => name.includes(part)));
  const run = async () => {
    for (let name = names.shift(); name; name = names.shift()) {
      const contexts = [], errors = [];
      const open = async ({ look, tab = "library", size = { width: 1280, height: 800 }, before, clock = false, wait = true }) => {
        const context = await browser.newContext({ viewport: size });
        contexts.push(context);
        const page = await context.newPage();
        page.setDefaultTimeout(6000);
        page.on("pageerror", (e) => errors.push(e.message));
        await page.addInitScript(gamepad);
        if (clock) await page.clock.install();
        if (before) await before(page);
        await page.goto(`${url}?skin=${look}#${tab}`);
        if (wait) await until(page, () => document.querySelector("#library-view .error-state") || (state.installedLoaded && state.storage.data));
        return page;
      };
      const began = Date.now();
      try {
        await checks[name](open);
        results[name] = errors.length ? `script error: ${errors[0]}` : null;
      } catch (e) {
        results[name] = String(e.message || e).slice(0, 600);
      }
      if (only.length || process.env.SLOW) console.error(`${Date.now() - began} ms  ${name}: ${results[name] || "ok"}`);
      await Promise.all(contexts.map((c) => c.close().catch(() => {})));
    }
  };
  await Promise.all([1, 2, 3, 4, 5, 6].map(run));
  await browser.close();
  console.log(JSON.stringify(results));
})();
