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

// What FrameLoad hands out before a report is sent to GitHub: as long as it can be, with lines that have no space.
const REPORT = { success: true, id: "r1", repo: "Crypto90/frameload", public: true, comment: false, number: null, again_of: null, labels: ["crash-report", "crash"],
  title: `Alpha Arena crashed - com.studio.alpha ${"x".repeat(60)}`,
  body: Array.from({ length: 700 }, (_, n) => (n % 9 ? `**${n}** <b>a line</b> &amp; \t"more" of the log ${"word ".repeat(12)}` : "x".repeat(300))).join("\n").slice(0, 65000) };

// A library with something of everything: BETA has to be ported and that failed, GAMMA cannot run, ALPHA has an update.
const [ALPHA, BETA] = ["com.studio.alpha", "com.studio.beta"];
async function mixedLibrary(page, newFrameLoad = true) {
  await change(page, "/api/installed", (d) => {
    const game = Object.fromEntries(d.games.map((g) => [g.package, g]));
    game[GAMMA].compat = { level: "blocked", label: "Cannot run on Steam Frame", issues: [{ severity: "error", message: "It needs a Meta library." }] };
    Object.assign(game[BETA], { compat: { level: "needs_port", label: "Needs porting" }, port_failed: true, port_error: "Signed twice." });
    game[ALPHA].community = { status: "partial", label: "Partial", note: "Radio", url: "https://frameload.crypto90.de/game/x" };
    Object.assign(game[ALPHA], { last_session: { abnormal: true, end: 5 }, old_adapter: true });
  });
  await answer(page, "/api/updates", { app: { has_update: newFrameLoad, current_version: "1.0.0", latest_version: "1.0.1", is_git: false },
    games: { updates_count: 1, games: [{ package: ALPHA, title: "Alpha Arena", new_version: "1.4", size_formatted: "2 GB" }] } });
  const task = (status, more) => ({ id: status, status, status_detail: "", game: { name: `A game that is ${status}`, package_name: `x.${status}` }, progress_percent: 40,
    downloaded_formatted: "1 GB", total_formatted: "3 GB", speed_formatted: "5 MB/s", eta_seconds: 4884, ...more });
  await answer(page, "/api/downloads", { pending_links: [], porting_job: null,
    tasks: ["downloading", "queued", "paused", "waiting", "waiting_for_game", "installing", "completed", "canceled", "error"].map((status) => task(status)) });
  await page.route((u) => u.pathname.startsWith("/api/sessions/"), (route) => route.fulfill({ json: { exists: true, client_local: true, copy_text: "x", excerpt: ["a line"], lines: ["a line"],
    findings: [{ severity: "error", title: "The launcher could not start the game", advice: "This game has not been started yet" }], record: { package: ALPHA, title: "Alpha Arena", headline: "This game has not been started yet", outcome: "crashed", end: 5, cause: "The launcher could not start the game" } } }));
  await answer(page, "/api/reports/github/prepare", REPORT);
  await answer(page, "/api/installed/backups", { total_bytes: 3, skipped: [{ package: BETA, title: "Beta Beats", size_bytes: 5 }], backups: [{ filename: "a", package: ALPHA, title: "Alpha Arena", modified: 5, size_bytes: 1, kind: "update", complete: false, installed: true }] });
  await answer(page, "/api/storage/moves", { moves: [{ id: "m", packages: [BETA], package: BETA, title: "Beta Beats", target_name: "a card", step: "copying", running: true, percent: 40, written: 1, total: 2, written_formatted: "1 GB", total_formatted: "2 GB" }] });
  await answer(page, "/api/access/devices", { local: true, addresses: [], devices: [{ id: "a", label: "A phone", created: 5 }] });
}

// First steps (manager/first_steps.py): the server's answer with one step in every state, or changed by hand.
const firstSteps = (states = {}, more = {}) => ({ shown: true, finished: false, ...more, steps: Object.entries({ headset: "problem", install: "done",
  tools: "working", steam: "todo", start: "todo", devices: "optional", ...states }).map(([id, state]) => ({ id, state, text: "This game has not been started yet",
  ...(id === "steam" ? { restart: true, whole: true } : {}) })) });
// A page that may have the card (server.serve_index marks it), on an empty library or this one.
const newPlayer = async (page, steps, empty = true) => {
  await page.route((u) => u.pathname === "/", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, body: (await response.text()).replace('id="first-steps"', 'id="first-steps" data-ask="1"') });
  });
  await answer(page, "/api/first-steps", steps);
  if (empty) await answer(page, "/api/installed", { games: [] });
};

// Every tab and every dialog; what each function leaves open is closed before the next one.
const later = (ms = 0) => `await new Promise((r) => setTimeout(r, ${ms}));`;
const PLACES = {
  "a running game": `goToTab("library"); state.installed.find((g) => g.package === "${ALPHA}").is_running = true; state.play.dismissed.add("${ALPHA}");
    renderPortingJob({ id: "p", kind: "port", package: "${BETA}", status: "running", step: 0, progress: 43, steps: ["Signing"] }); renderInstalledGrid(); renderStopChip();`,
  "first steps": `goToTab("library"); takeFirstSteps(${JSON.stringify(firstSteps())});`,
  "first steps, all done": `goToTab("library"); takeFirstSteps(${JSON.stringify(firstSteps({}, { finished: true }))});`,
  library: 'takeFirstSteps({}); await loadInstalled(); goToTab("library")', catalog: 'goToTab("catalog")', sideload: 'goToTab("sideload")', downloads: 'goToTab("downloads")',
  storage: `goToTab("storage"); document.querySelector('#storage-games-list [aria-checked="false"]').click(); toggleStorageMenu();`,
  system: 'goToTab("system"); await runDoctor(); await showPairingCode();',
  "game page": `openGameModal("${ALPHA}", "installed"); openModalMods();`, "page of a game that cannot run": `openGameModal("${GAMMA}", "installed")`,
  "page in Browse": 'openGameModal(state.catalog.items[0].id, "catalog")', "now playing": `openPlayOverlay("${ALPHA}")`,
  settings: `await openTuningModal("${ALPHA}")`, defaults: "await openGlobalTuningModal(); await openTuningModal('__global__');",
  files: "await openFileBrowser()", "what happened": `await openSessionDialog("${ALPHA}")`, "launch log": `await openLogModal("${ALPHA}")`,
  "send to GitHub": `await openSessionDialog("${ALPHA}"); await openLogModal("${ALPHA}"); await sendLogToGithub()`,
  porting: "openPortingModal()", "install drive": `chooseInstallDrive("A game", 5); ${later(150)}`, sources: "openAppSourcesModal()",
  question: 'confirmDialog("Alpha Arena", "Radio", { yes: tr`Uninstall`, danger: true }); 0', mirror: "openMirrorModal()", update: "openUpdateModal()",
  "uninstall FrameLoad": "openUninstallAppModal()", "clean cache": "openCleanCacheModal()", "uninstall games": "openBatchUninstallModal()",
};
const goTo = async (page, code) => {
  await page.evaluate(() => {
    document.querySelectorAll(".modal-backdrop.open").forEach((m) => closeDialog(m.id));
    document.getElementById("storage-dropdown-menu").classList.remove("open");
    state.play.pkg = null;
  });
  await page.evaluate(`(async () => { ${code}; ${later(20)} })()`);
};

const atOnce = "*, ::before, ::after { transition: none !important; animation: none !important }";

// What is wrong with the controls that can be reached now: too low for a laser or a finger, without a name, off the page.
const controlFaults = () => {
  const faults = [], width = document.documentElement.clientWidth;
  const text = (el) => (!el ? "" : el.checkVisibility() ? el.innerText : el.textContent).trim();
  if (document.documentElement.scrollWidth > width) faults.push(`the page is ${document.documentElement.scrollWidth} px wide`);
  for (const el of gamepadNav.getFocusableCandidates()) {
    if (el.closest("[inert]")) continue;
    const label = ["checkbox", "radio"].includes(el.type) && el.closest("label");  // the whole label is pressed
    const box = (label || el).getBoundingClientRect();
    const id = el.id ? `#${el.id}` : `${el.tagName}.${el.className}`;
    if (box.height < 39.5) faults.push(`${id} is ${Math.round(box.height)} px high`);
    let scrolls = false;  // sideways, as the row of tabs on a phone
    for (let p = el.parentElement; p; p = p.parentElement) scrolls = scrolls || (/auto|scroll/.test(getComputedStyle(p).overflowX) && p.scrollWidth > p.clientWidth);
    if (!scrolls && (box.right > width + 1 || box.left < -1)) faults.push(`${id} is off the page: ${Math.round(box.left)} to ${Math.round(box.right)} of ${width}`);
    const field = /INPUT|SELECT|TEXTAREA/.test(el.tagName);
    if (isTextField(el) && el.id !== "search-input" && box.width < 140) faults.push(`${id} is only ${Math.round(box.width)} px wide`);
    const name = (el.getAttribute("aria-labelledby") || "").split(" ").filter(Boolean).map((i) => text(document.getElementById(i))).join(" ")
      || el.getAttribute("aria-label") || (field ? text(el.labels && el.labels[0]) : text(el));
    if (!/[\p{L}\p{N}]/u.test(name)) faults.push(`${id} has no name`);
  }
  return faults;
};

// Words that are hard to read: the colours as they are on the screen, against WCAG AA.
async function contrastFaults(page) {
  await page.evaluate(() => scrollTo(0, 0));
  const measure = () => page.evaluate(() => Array.from(document.querySelectorAll(".badge, .download-state, .doctor-state, .temp-chip, .a-flag, .a-compat, .sp-pip, .c-row i, .e-chip, .f-pill, "
    + ".tuning-micro-note, .storage-game-breakdown, .btn-danger, .btn-secondary, .btn-primary, .btn-kofi, .card-btn, .storage-backup-note, .storage-backup-text span, .storage-backup-text em, .storage-task-text span:not(.storage-task-bar), #inspect-meta, .job-result span, #access-code-note, .first-steps strong, .first-steps em, .first-steps p, #github-modal :is(p, h3, strong, span, pre)")).filter((el) => {
    const r = el.getBoundingClientRect(), top = gamepadNav.getActiveModal(), hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return el.innerText.trim() && el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && !el.disabled && (!top || top.contains(el))
      && hit && (el.contains(hit) || hit.contains(el));  // on the screen, under nothing
  }).map((el) => {
    const range = document.createRange(), style = getComputedStyle(el), walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode() && !walk.currentNode.textContent.trim());  // the words, not the dot before them
    range.selectNodeContents(walk.currentNode);
    const { x, y, width, height } = range.getClientRects()[0];
    let alpha = 1;
    for (let p = el; p; p = p.parentElement) alpha *= Number(getComputedStyle(p).opacity);
    const px = parseFloat(style.fontSize);
    return { text: el.innerText.trim().slice(0, 30), what: el.className || el.id, box: [x, y, width, height], colour: style.color, alpha, need: px >= 24 || (px >= 18.66 && style.fontWeight >= 700) ? 3 : 4.5 };
  }));
  let words, picture, still = false;
  for (let i = 0; i < 8 && !still; i++) {  // until nothing moved while the picture was taken
    words = await measure();
    const hidden = await page.addStyleTag({ content: "*, ::before, ::after { color: transparent !important; -webkit-text-fill-color: transparent !important } svg { visibility: hidden !important }" });
    picture = (await page.screenshot({ scale: "css" })).toString("base64");
    await hidden.evaluate((style) => style.remove());
    still = JSON.stringify(words) === JSON.stringify(await measure());
  }
  return page.evaluate(async ([data, items]) => {
    const image = new Image();
    image.src = `data:image/png;base64,${data}`;
    await image.decode();
    const canvas = Object.assign(document.createElement("canvas"), { width: image.width, height: image.height });
    const draw = canvas.getContext("2d", { willReadFrequently: true });
    draw.drawImage(image, 0, 0);
    const light = (c) => c.map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4)).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0.05);
    return items.map(({ text, what, box: [x, y, w, h], colour, alpha, need }) => {
      const [r, g, b, a = 1] = colour.match(/[\d.]+/g).map(Number), at = draw.getImageData(x, y, Math.max(1, w), Math.max(1, h)).data, all = [];
      for (let i = 0; i < at.length; i += 4 * Math.ceil(at.length / 400)) {
        const under = [at[i], at[i + 1], at[i + 2]], over = light([r, g, b].map((v, k) => v * a * alpha + under[k] * (1 - a * alpha)));
        all.push(Math.max(over, light(under)) / Math.min(over, light(under)));
      }
      const ratio = all.sort((m, n) => m - n)[Math.floor(all.length / 5)];
      return ratio < need - 0.05 ? `"${text}" (${what}): ${ratio.toFixed(2)}` : null;
    }).filter(Boolean);
  }, [picture, words]);
}

// What a page may show without its going through the list (i18n.js): names, addresses, numbers and the made-up library.
const DATA = new RegExp(["FrameLoad", "GitHub", "Lepton", "SteamVR", "OpenXR", "Python", "Ubuntu", "podman", "FramePort", "FrameBridge", "Proton", "Ko-fi", "F-Droid", "IzzyOnDroid", "Guardian Project",
  "A game that is \\w+", "A phone", "a card", "a line", "It needs a Meta library", "Alpha Arena", "Beta Beats", "Gamma Golf", "Delta Dash", "Notes", "Radio", "Test Title \\d+", "Big Picture", "Spatial", "Showcase", "Neon", "Command Center",
  "Daylight", "English", "Deutsch", "Automatisch", "(?:com|org|net)\\.[\\w.]+", "https?://\\S+", "~?/[\\w./~-]+", "v?\\d[\\w.,:/-]*", "[KMGT]B", "VR", "2D", "CPU", "RAM",
  "GPU", "PC", "USB", "Hz", "fps", "AM", "PM", "x86_64", "aarch64"].join("|"), "g");
const untranslated = (page) => page.evaluate((data) => {
  const known = new RegExp(data, "g"), faults = new Set();
  const root = gamepadNav.getActiveModal() || document.body;
  let depth = 0;
  const words = (text) => /\p{L}{2}/u.test(text.replace(known, ""));
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let node = walk.currentNode; node; node = walk.nextNode()) {
    if (node.nodeType === Node.ELEMENT_NODE) {
      if (!node.checkVisibility() || node.closest('script, style, [translate="no"]')) continue;
      for (const name of ["title", "aria-label", "placeholder"]) {
        const text = node.getAttribute(name) || "";
        if (!text.includes("⟦") && words(text)) faults.add(`${name}="${text}"`);
      }
      continue;
    }
    if (node.parentElement.closest('script, style, [translate="no"]')) continue;
    for (const piece of node.data.split(/([⟦⟧])/)) {
      if (piece === "⟦") depth++;
      else if (piece === "⟧") depth--;
      else if (!depth && node.parentElement.checkVisibility() && words(piece)) faults.add(piece.trim());
    }
  }
  return Array.from(faults);
}, DATA.source);
async function languageFaults(open, look, lang, find, names = Object.keys(PLACES)) {
  const page = await open({ look, lang, before: mixedLibrary }), all = [];
  await page.addStyleTag({ content: atOnce });
  await until(page, () => state.catalog.items.length && state.downloads.length && state.updates.app);
  for (const name of names) {
    await goTo(page, PLACES[name]);
    await sleep(60);
    const faults = lang === "zz" ? [] : (await page.evaluate(() => { const all = Array.from(window.missedTexts); window.missedTexts.clear(); return all; }))
      .filter((text) => /\p{L}{2}/u.test(text.replace(DATA, ""))).map((text) => `not in the list: ${text}`);
    faults.push(...await find(page));
    if (faults.length) all.push(`${name}: ${faults.join(" | ")}`);
  }
  assert.ok(!all.length, all.join("\n"));
}

// Longer words than the English ones: running out of their button, broken in two, or under a dialog's X.
const textFaults = () => {
  const faults = [], root = gamepadNav.getActiveModal() || document.body, close = root.querySelector(".modal-close"), range = document.createRange();
  const seen = (el) => el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
  const over = (a, b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 2 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 2;
  for (const el of root.querySelectorAll("button, h2")) {
    const box = el.getBoundingClientRect(), walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let node = walk.nextNode(); node; node = walk.nextNode()) {
      const parent = node.parentElement;
      if (!seen(parent) || parent.offsetWidth < 2 || getComputedStyle(parent).textOverflow === "ellipsis") continue;  // for screen readers, or cut off on purpose
      for (const word of node.data.matchAll(/[\p{L}\p{N}.:]+/gu)) {
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        const rects = Array.from(range.getClientRects()).filter((r) => r.width);
        if (new Set(rects.map((r) => Math.round(r.top))).size > 1 && /^\p{L}+$/u.test(word[0])) faults.push(`"${word[0]}" is broken in two`);
        if (el.localName === "button" && rects.some((r) => r.left < box.left - 1 || r.right > box.right + 1)) faults.push(`"${word[0]}" runs out of its button`);
        if (el.localName === "h2" && close && seen(close) && rects.some((r) => over(r, close.getBoundingClientRect()))) faults.push(`"${word[0]}" is under the X`);
      }
    }
  }
  return faults;
};

const checks = {
  ...Object.fromEntries(LOOKS.map((look) => [`look ${look}: every text can be translated`, (open) => languageFaults(open, look, "zz", untranslated)])),
  ...Object.fromEntries(LOOKS.map((look) => [`look ${look}: German is complete and fits`, async (open) => {
    const find = async (page) => [...await page.evaluate(controlFaults), ...await page.evaluate(textFaults)];
    await languageFaults(open, look, "de", find);
    await languageFaults((o) => open({ ...o, phone: true }), look, "de", find);
  }])),
  // --- the languages ---------------------------------------------------------------------------
  async "German also in a browser without the newest functions"(open) {
    // Qt 5's web engine, which can be the headset's window, is a Chromium 83; phones are often older than two years.
    const page = await open({ look: "a", lang: "de", tab: "storage", before: (p) => p.addInitScript(() => {
      delete Object.hasOwn;
      for (const kind of [Element, Document, DocumentFragment]) delete kind.prototype.replaceChildren;
      for (const kind of [Array, String]) { delete kind.prototype.at; delete kind.prototype.replaceAll; }
      delete window.structuredClone;
    }) });
    assert.equal(await page.evaluate(() => document.documentElement.hasAttribute("data-translating")), false);
    assert.ok(await page.evaluate(() => Array.from(document.querySelectorAll(".nav-tab, [data-tab]")).some((tab) => tab.textContent.includes("Bibliothek"))));
    await until(page, () => document.querySelector("#storage-games-list").textContent.includes("Alpha Arena"));
  },
  async "a page whose texts were not translated is shown all the same"(open) {
    for (const look of ["a", "e"]) {
      const page = await open({ look, lang: "de", before: async (p) => {
        await p.emulateMedia({ reducedMotion: "reduce" });
        await p.route((u) => u.pathname === "/static/js/i18n.js", async (route) => {
          const response = await route.fetch();
          await route.fulfill({ response, body: `${await response.text()}\nwindow.translatePage = () => {};` });
        });
      } });
      await until(page, () => getComputedStyle(document.body).visibility === "visible");
    }
  },
  async "a language that was only looked at gives way to the chosen one"(open) {
    const page = await open({ look: "a", lang: "de", tab: "system", before: (p) => answer(p, "/api/ui/language", { success: true }) });
    await page.evaluate(() => chooseLanguage("en"));
    await until(page, () => document.documentElement.lang === "en" && document.readyState === "complete");
    assert.equal(await page.evaluate(() => location.search + location.hash), "?skin=a#system");
  },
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
  async "everything read again keeps the focus on every control of Storage and System"(open) {
    const page = await open({ look: "a", before: async (p) => {
      await mixedLibrary(p);
      await answer(p, "/api/installed/backups", { total_bytes: 3, skipped: [], backups: ["1", "2", "3"].map((n) => ({ filename: `${ALPHA}_save_${n}.tar.gz`, package: ALPHA,
        title: "Alpha Arena", modified: Number(n), size_bytes: 1, kind: "manual", complete: true, installed: true })) });
      await answer(p, "/api/tuning/hand-tracking", { summary: "", games: [ALPHA, BETA].map((name) => ({ package: name, title: name, requirement: "required", effective: "hands", framebridge: true })) });
      await change(p, "/api/system", (d) => { d.is_steam_frame = true; d.lepton.installed = false; });
    } });
    for (const tab of ["storage", "system"]) {
      await page.evaluate((t) => goToTab(t), tab);
      await page.waitForLoadState("networkidle");
      const lost = await page.evaluate(async () => {
        const name = (el) => el && el.isConnected && `${el.id || (el.closest("[data-nav-key]") || el).dataset.navKey || ""} ${el.textContent.trim().replace(/[\d.]+/g, "")}`;  // the free space moves on
        const lost = [], count = gamepadNav.getFocusableCandidates().filter((el) => el.closest(".tab-panel")).length;
        for (let i = 0; i < count; i++) {
          const el = gamepadNav.getFocusableCandidates().filter((e) => e.closest(".tab-panel"))[i], before = name(el);
          gamepadNav.setFocus(el, { scroll: false });
          await Promise.all([loadInstalled(), loadStorageOverview(), loadSaveBackups(), loadSystemTelemetry(), loadHandStatus(), loadAccess(), loadGuard(), loadPortingStatus()]);
          if (name(gamepadNav.focusedElement) !== before) lost.push(`${before} -> ${name(gamepadNav.focusedElement)}`);
        }
        return lost;
      });
      assert.equal(lost.join("; "), "");
    }
    // One uninstalled or deleted hands over to its neighbour, also when nobody told the controller about it.
    await page.evaluate(() => goToTab("storage"));
    await until(page, () => document.querySelectorAll(".storage-backup-row").length === 3);
    const key = await page.evaluate(() => {
      const row = document.querySelectorAll(".storage-backup-row")[1];
      gamepadNav.setFocus(row.querySelector("button"));
      row.remove();
      gamepadNav.navigateSpatial("down");
      return gamepadNav.focusedElement.closest("[data-nav-key]").dataset.navKey;
    });
    assert.equal(key, `backup:${ALPHA}_save_3.tar.gz`);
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
  async "a button that goes when it is pressed hands the focus on"(open) {
    let runs = true, awake = true;
    const page = await open({ look: "a", tab: "storage", before: async (p) => {
      await change(p, "/api/installed", (d) => { d.games.find((g) => g.package === GAMMA).is_running = runs; });
      await answer(p, "/api/installed/stop-all", () => { runs = false; return { success: true, stopped: 1 }; });
      await answer(p, "/api/power", () => ({ available: false, held: awake, manual: awake, reason: "x" }));
      await answer(p, "/api/power/keep-awake", () => { awake = false; return { available: false, held: false, manual: false }; });
      await p.addInitScript((pkg) => document.addEventListener("DOMContentLoaded", () => state.play.dismissed.add(pkg)), GAMMA);
    } });
    const press = async (id) => {
      await page.waitForSelector(id, { state: "visible" });
      await page.evaluate((i) => { gamepadNav.setFocus(document.querySelector(i)); return pad.press(0); }, id);
      await page.waitForSelector(id, { state: "hidden" });
      await until(page, () => gamepadNav.focusedElement.checkVisibility({ visibilityProperty: true }) && document.activeElement === gamepadNav.focusedElement);
    };
    await press("#header-stop-game");
    await page.click(".storage-game-row");
    await press('[onclick="deselectAllStorageGames()"]');
    assert.match((await focus(page)).ring, /^storage:/);
    await page.evaluate(() => goToTab("system"));
    await press("#awake-off");
  },
  async "the arrows alone reach every control of System"(open) {
    const page = await open({ look: "a", tab: "system", size: { width: 1024, height: 700 } });
    await page.waitForLoadState("networkidle");
    const missed = await page.evaluate(() => {
      const nav = gamepadNav, scroll = Element.prototype.scrollIntoView;
      Element.prototype.scrollIntoView = function (how) { scroll.call(this, { ...how, behavior: "auto" }); };
      const found = new Set([nav.startingPoint()]);
      for (const el of found) {  // what is found on the way is looked at, too
        for (const way of ["down", "up", "left", "right"]) {
          nav.setFocus(el);
          nav.navigateSpatial(way);
          found.add(nav.focusedElement);
        }
      }
      return nav.getFocusableCandidates().filter((el) => !found.has(el)).map((el) => el.id || el.textContent.trim());
    });
    assert.deepEqual(missed, []);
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
  async "a list keeps the up and down keys after Tab, and lets the arrows pass on their way"(open) {
    const page = await open({ look: "d" });
    const now = () => page.evaluate(() => [document.activeElement.id, document.getElementById("library-sort").value]);
    await page.focus("#btn-check-updates");
    await page.keyboard.press("Tab");
    await page.keyboard.press("ArrowDown");
    assert.deepEqual(await now(), ["library-sort", "name"]);
    await page.keyboard.press("ArrowRight");  // sideways leaves it
    assert.notEqual((await now())[0], "library-sort");
    await page.keyboard.press("ArrowLeft");
    assert.deepEqual(await now(), ["library-sort", "name"]);
    await page.keyboard.press("ArrowDown");  // only on the way
    assert.deepEqual([(await now())[0] !== "library-sort", (await now())[1]], [true, "name"]);
    await page.evaluate(() => gamepadNav.setFocus(document.getElementById("library-sort")));
    await page.keyboard.press("Enter");  // the browser opens the list and takes the keys
    assert.equal(await page.evaluate(() => document.getElementById("library-sort").matches(":open")), true);
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    assert.deepEqual(await now(), ["library-sort", "installed"]);
  },
  async "the stick of a right-hand controller only scrolls"(open) {
    const page = await open({ look: "d", tab: "system" });
    const moved = await page.evaluate(async () => {
      gamepadNav.setFocus(document.querySelector("#appearance-options button"));
      const [pad] = navigator.getGamepads(), first = gamepadNav.focusedElement;
      const frames = async (n) => { for (let i = 0; i < n; i++) await new Promise(requestAnimationFrame); };
      Object.assign(pad, { hand: "right", axes: [0, 1] });
      await frames(20);
      const result = { focus: gamepadNav.focusedElement !== first, scrolled: scrollY > 50 };
      pad.axes = [0, 0];
      gamepadNav.lastAxisTime = 0;
      await window.pad.press(13);  // its D-pad still moves the focus
      return { ...result, dpad: gamepadNav.focusedElement !== first };
    });
    assert.deepEqual(moved, { focus: false, scrolled: true, dpad: true });
  },
  async "a question has its safe button at once"(open) {
    const page = await open({ look: "a" });
    for (const look of LOOKS) {
      await wear(page, look);
      const [now, answer] = await page.evaluate(async () => {
        const wait = confirmDialog("Uninstall it?", "", { yes: "Uninstall", danger: true });
        const now = document.activeElement.id;
        document.activeElement.click();
        return [now, await wait];
      });
      assert.deepEqual([now, answer], ["confirm-no", false], `look ${look}`);
    }
  },
  // --- Send to GitHub: the text first ------------------------------------------------------------
  async "Send to GitHub shows the text first, and Don't Send posts nothing"(open) {
    let prepared = 0, hold = null;
    const sent = [];
    const page = await open({ look: "a", before: async (p) => {
      await mixedLibrary(p);
      await answer(p, "/api/reports/github", { configured: true, repo: REPORT.repo, hint: "...abcd" });
      await p.route((u) => u.pathname === "/api/reports/github/prepare", async (route) => { prepared++; await hold; return route.fulfill({ json: REPORT }); });
      await answer(p, "/api/reports/github/send", (request) => { sent.push(request.postDataJSON()); return { success: true, number: 7, repo: REPORT.repo, comment: false }; });
    } });
    await until(page, () => state.github.configured);
    const top = () => page.evaluate(() => gamepadNav.getActiveModal().id);
    const press = (id) => page.evaluate((i) => { gamepadNav.setFocus(document.querySelector(i)); return pad.press(0); }, id);
    for (const [from, code] of [["session", `openSessionDialog("${ALPHA}")`], ["log", `openLogModal("${ALPHA}")`]]) {
      let go;
      hold = new Promise((r) => { go = r; });
      await page.evaluate(code);
      await press(`#${from}-github`);
      await focusIs(page, "#github-cancel", `${from}: while GitHub is asked`);
      assert.match(await page.innerText("#github-modal"), /Asking GitHub[^]*Don't Send$/);
      await page.evaluate(() => pad.press(1));  // closed before the answer: it must not come back
      await focusIs(page, `#${from}-github`, `${from}: closed while GitHub is asked`);
      for (let i = 0; i < 3; i++) await page.evaluate(async () => { await pad.press(0); await pad.press(1); });  // the same question: `prepared` below
      go();
      await sleep(150);
      assert.equal(await top(), `${from}-modal`);

      await page.evaluate(() => pad.press(0));
      await until(page, () => document.getElementById("github-post").checkVisibility());
      await focusIs(page, "#github-cancel", `${from}: the text is there`);
      const shown = await page.evaluate(() => [document.getElementById("github-report-title").textContent, document.getElementById("github-report-text").textContent]);
      assert.deepEqual(shown, [REPORT.title, REPORT.body]);
      assert.match(await page.innerText("#github-facts"), /Crypto90\/frameload[^]*anybody can read[^]*new issue[^]*crash-report, crash/);
      await page.evaluate(() => pad.press(0));  // Don't Send, where the focus is
      await focusIs(page, `#${from}-github`, `${from}: not sent`);
      assert.equal(await top(), `${from}-modal`);  // only the one on top is closed
      await page.evaluate(() => pad.press(1));
    }
    assert.deepEqual([sent, prepared], [[], 4]);
    // Send: what FrameLoad keeps under the id of the text that was shown, and nothing else.
    await page.evaluate(`openSessionDialog("${ALPHA}")`);
    await press("#session-github");
    await until(page, () => document.getElementById("github-post").checkVisibility());
    await page.evaluate(() => pad.press(15));
    await focusIs(page, "#github-post", "D-pad right");
    await page.evaluate(() => { const post = document.getElementById("github-post"); post.click(); post.click(); });
    await focusIs(page, "#session-github", "sent");
    assert.deepEqual(sent, [{ id: "r1" }]);
    assert.ok((await toasts(page)).some(([type, text]) => type === "success" && /issue #7/.test(text)));
  },
  async "Send to GitHub says what is wrong, and shows a changed text again"(open) {
    let first = REPORT, send = { success: false, look_again: true, error: "Issue #3 is not open any more. Nothing was sent." };
    const page = await open({ look: "a", before: async (p) => {
      await mixedLibrary(p);
      await answer(p, "/api/reports/github/prepare", () => first);
      await answer(p, "/api/reports/github/send", () => send);
    } });
    const facts = () => page.innerText("#github-facts");
    const show = () => page.evaluate((pkg) => sendToGithub(pkg, "session", true), ALPHA);
    first = { ...REPORT, title: undefined, labels: undefined, comment: true, number: 3, public: false };
    await show();
    assert.match(await facts(), /only people with access[^]*comment on issue #3/);
    assert.equal(await page.isVisible("#github-report-named"), false);  // a comment has no title
    first = { ...REPORT, id: "r2", body: "the new text", again_of: 3, public: null };
    await page.click("#github-post");
    await until(page, () => document.getElementById("github-report-text").textContent === "the new text");
    assert.match(await facts(), /#3 is not open any more[^]*Look through it again[^]*may be public[^]*new issue[^]*#3 about the same problem is closed/);
    await focusIs(page, "#github-cancel", "the new text");
    send = { success: false, error: "The token cannot create issues in Crypto90/frameload." };
    await page.click("#github-post");
    await until(page, () => /cannot create issues/.test(document.getElementById("github-facts").textContent));
    assert.deepEqual([await page.isEnabled("#github-post"), await page.innerText("#github-post")], [true, "Send"]);  // it can be tried again
    first = { success: false, error: "GitHub refused the token." };
    await show();
    assert.match(await facts(), /cannot be sent[^]*refused the token/);
    assert.equal(await page.innerText("#github-modal .github-actions"), "Close");
    first = { success: true, already: true, number: 9, repo: REPORT.repo, comment: true };
    await show();
    assert.match(await facts(), /already sent as a comment on issue #9[^]*nothing to send/);
    assert.equal(await page.innerText("#github-modal .github-actions"), "Close");
  },
  async "the text for GitHub scrolls with the arrows, the stick and a finger, and its buttons stay"(open) {
    for (const phone of [false, true]) {
      const page = await open({ look: "a", phone, before: mixedLibrary });
      await page.addStyleTag({ content: atOnce });
      const at = () => page.evaluate(() => document.querySelector("#github-modal .modal-content").scrollTop);
      for (const look of LOOKS) {
        await wear(page, look);
        await page.evaluate((pkg) => sendToGithub(pkg, "session", false), ALPHA);
        for (const how of ["top", "middle", "end"]) {
          const faults = await page.evaluate((h) => {
            const box = document.querySelector("#github-modal .modal-content");
            box.scrollTop = { top: 0, middle: box.scrollHeight / 2, end: box.scrollHeight }[h];
            const faults = box.scrollWidth > box.clientWidth ? ["sideways"] : [];
            for (const id of ["github-cancel", "github-post"]) {
              const el = document.getElementById(id), r = el.getBoundingClientRect(), hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
              if (r.bottom > innerHeight || !el.contains(hit)) faults.push(id);
            }
            if (h === "end" && document.getElementById("github-report-text").getBoundingClientRect().bottom > document.querySelector(".github-actions").getBoundingClientRect().top) faults.push("the last lines are covered");
            return faults;
          }, how);
          assert.deepEqual(faults, [], `look ${look}, ${phone ? "phone" : "headset"}, ${how}`);
        }
        await page.evaluate(() => closeGithubDialog());
      }
      await page.evaluate((pkg) => sendToGithub(pkg, "session", false), ALPHA);
      if (phone) {
        const finger = await page.context().newCDPSession(page);
        await finger.send("Input.synthesizeScrollGesture", { x: 190, y: 500, yDistance: -250, gestureSourceType: "touch", speed: 1500 });
        assert.ok(await at() > 100, "a finger");
        continue;
      }
      await until(page, () => document.querySelector(".scroll-rail.visible.in-dialog"));
      await page.click('.scroll-rail [data-scroll="down"]');
      await sleep(400);
      const arrows = await at();
      assert.ok(arrows > 50, "the arrows");
      await page.evaluate(async () => {
        const [stick] = navigator.getGamepads();
        stick.axes = [0, 0, 0, 1];
        for (let i = 0; i < 15; i++) await new Promise(requestAnimationFrame);
        stick.axes = [0, 0, 0, 0];
      });
      assert.ok(await at() > arrows + 100, "the right stick");
      // The mouse of a PC selects in the text; on the headset, where the laser is a mouse, it scrolls.
      for (const headset of [false, true]) {
        await page.evaluate(([pkg, local]) => { getSelection().removeAllRanges(); return sendToGithub(pkg, "session", local); }, [ALPHA, headset]);
        const box = await page.evaluate(() => { const r = document.getElementById("github-report-text").getBoundingClientRect(); return [r.x, r.y]; });
        await page.mouse.move(box[0] + 40, box[1] + 90);
        await page.mouse.down();
        await page.mouse.move(box[0] + 300, box[1] + 60, { steps: 6 });
        await page.mouse.move(box[0] + 300, box[1] + 30, { steps: 6 });
        await page.mouse.up();
        const [chars, moved] = [await page.evaluate(() => String(getSelection()).length), await at()];
        assert.deepEqual([chars > 20, moved > 20], [!headset, headset], `headset ${headset}: ${chars} characters, ${moved} px`);
      }
    }
  },
  // --- what the looks show ---------------------------------------------------------------------
  ...Object.fromEntries(LOOKS.map((look) => [`look ${look}: every control can be pressed, has a name and is on the page`, async (open) => {
    for (const phone of [false, true]) {
      const page = await open({ look, phone, before: mixedLibrary });
      await until(page, () => state.catalog.items.length && state.downloads.length && state.updates.app);
      await page.addStyleTag({ content: atOnce });
      for (const [name, code] of Object.entries(PLACES)) {
        await goTo(page, code);
        const faults = await page.evaluate(controlFaults);
        assert.ok(!faults.length, `${phone ? "phone" : "headset"}, ${name}: ${faults.join("; ")}`);
      }
      const rail = await page.evaluate(() => getComputedStyle(document.querySelector(".scroll-rail")).display);
      assert.equal(rail === "none", phone, "the scroll arrows");  // needed in the headset, in the way on a phone
    }
  }])),
  ...Object.fromEntries(LOOKS.map((look) => [`look ${look}: badges and buttons can be read`, async (open) => {
    const page = await open({ look, before: mixedLibrary });
    await until(page, () => state.downloads.length && state.updates.app);
    await page.addStyleTag({ content: atOnce });
    for (const mode of look === "f" ? ["light", "dark"] : ["light"]) {
      await page.evaluate(([l, m]) => applySkin(l, m), [look, mode]);
      for (const name of ["first steps", "library", "downloads", "storage", "system", "game page", "question", "sources", "send to GitHub"]) {
        await page.setViewportSize({ width: 1280, height: 800 });
        await goTo(page, PLACES[name]);
        const height = await page.evaluate(() => Math.max(1500, document.documentElement.scrollHeight + 300));
        await page.setViewportSize({ width: 1280, height });  // all of it at once
        let faults = await contrastFaults(page);
        for (let i = 0; i < 3 && faults.length; i++) faults = await contrastFaults(page);  // a busy machine leaves holes in a picture
        assert.ok(!faults.length, `${name}${look === "f" ? `, ${mode}` : ""}: ${faults.join("; ")}`);
      }
    }
  }])),
  async "a message does not cover the buttons for ticked games"(open) {
    for (const phone of [false, true]) {
      const page = await open({ look: "a", tab: "storage", phone });
      await page.addStyleTag({ content: atOnce });
      await page.click(".storage-game-row");
      for (const look of LOOKS) {
        await wear(page, look);
        const covered = await page.evaluate(() => {
          showToast("Moving Alpha Arena to microSD Card (card). The Storage tab shows how far it is.");
          return Array.from(document.querySelectorAll("#storage-batch-bar button")).filter((button) => {
            const box = button.getBoundingClientRect();
            return !button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
          }).map((button) => button.textContent.trim());
        });
        assert.deepEqual(covered, [], `look ${look}${phone ? ", phone" : ""}`);
      }
    }
  },
  async "a name without a space stays inside its dialog"(open) {
    const page = await open({ look: "a", phone: true, before: (p) => change(p, "/api/installed", (d) => { d.games.forEach((g) => { g.title = `my_game_${"x".repeat(90)}`; }); }) });
    await page.addStyleTag({ content: atOnce });
    const places = { page: `openGameModal("${ALPHA}", "installed")`, question: `uninstallGame("${ALPHA}"); 0`, playing: `openPlayOverlay("${ALPHA}")`,
      settings: `await openTuningModal("${ALPHA}")`, link: 'offerPendingLink([{ id: "l", title: "x".repeat(99), kind: "download", host: "h.example", url: "https://h.example/x.apk" }])' };
    for (const look of LOOKS) {
      await wear(page, look);
      for (const [name, code] of Object.entries(places)) {
        await page.evaluate(() => { state.link.current = null; });
        await goTo(page, code);
        const [wide, room] = await page.evaluate(() => { const box = gamepadNav.getActiveModal().querySelector(".modal-content"); return [box.scrollWidth, box.clientWidth]; });
        assert.ok(wide <= room + 1, `look ${look}, ${name}: ${wide} px in ${room}`);
      }
    }
  },
  async "on a phone every section starts near the top"(open) {
    for (const [look, most] of [["a", 260], ["b", 260], ["f", 190]]) {
      const page = await open({ look, phone: true, before: (p) => mixedLibrary(p, false) });
      await until(page, () => state.activity.download);
      for (const tab of ["library", "downloads", "storage", "system"]) {
        await goTo(page, `goToTab("${tab}"); scrollTo(0, 0);`);
        const { top, tabs } = await page.evaluate(() => {
          const panel = document.querySelector(".tab-panel.active");
          scrollTo(0, 400);
          const row = document.querySelector(".nav-tabs").getBoundingClientRect();  // still there further down
          const result = { top: panel.getBoundingClientRect().top + scrollY, tabs: row.top >= 0 && row.bottom <= innerHeight };
          scrollTo(0, 0);
          return result;
        });
        assert.ok(top <= most, `look ${look}, ${tab}: starts at ${top}`);
        assert.ok(tabs, `look ${look}, ${tab}: the tabs scroll away`);
        if (look !== "a") assert.equal(await page.evaluate(() => Array.from(document.querySelectorAll("#dock-activity, .f-jobs")).some((el) => el.checkVisibility())), tab !== "downloads");
      }
    }
  },
  async "on a phone the open section's tab is in view"(open) {
    for (const look of LOOKS) {
      const page = await open({ look, tab: "system", phone: true, before: (p) => mixedLibrary(p, false) });
      const place = () => page.evaluate(() => { const r = document.querySelector(".tab-btn.active").getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right)]; });
      await until(page, () => state.downloads.length && document.fonts.status === "loaded");
      let at = await place();
      for (let i = 0; i < 40 && (at[0] < 0 || at[1] > 390); i++) { await sleep(25); at = await place(); }
      assert.ok(at[0] >= 0 && at[1] <= 390, `look ${look}: ${at}`);
    }
  },
  async "on a phone the drives can be told apart"(open) {
    const page = await open({ look: "a", tab: "storage", phone: true });
    for (const look of ["a", "d"]) {
      await wear(page, look);
      const cut = await page.evaluate(() => Array.from(document.querySelectorAll(".drive-name")).filter((el) => el.scrollWidth > el.clientWidth || el.clientWidth < 100).map((el) => el.innerText));
      assert.deepEqual(cut, [], `look ${look}`);
    }
  },
  async "a game that cannot run has no Play, and says why"(open) {
    for (const look of LOOKS) {
      const page = await open({ look, before: mixedLibrary });
      let started = 0;
      await page.route("**/api/installed/launch", (route) => { started++; return route.fulfill({ json: { success: true } }); });
      if (look === "c") await page.click(`[data-nav-key="tile:${GAMMA}"]`);  // the hero shows the chosen game
      if (look === "e") await page.click(`[data-nav-key="row:${GAMMA}"]`);
      const press = await page.evaluate((pkg) => {
        const code = Array.from(document.querySelectorAll("#library-view [onclick], #e-det [onclick]")).map((el) => [el, el.getAttribute("onclick")]).filter(([, c]) => c.includes(pkg));
        const why = code.map(([el]) => el).find((el) => /^Why\?/.test(el.innerText.trim() || el.getAttribute("aria-label")));
        const starts = code.filter(([, c]) => /launchGame|portGame/.test(c)).length;
        if (why) why.click();
        return { starts, why: !!why };
      }, GAMMA);
      assert.equal(press.starts, 0, `look ${look}`);
      if (look === "a") await page.evaluate((pkg) => openGameModal(pkg, "installed"), GAMMA);  // its tiles have no buttons
      else assert.ok(press.why, `look ${look} says nothing`);
      await until(page, () => document.getElementById("game-modal").classList.contains("open"));
      assert.match(await page.innerText("#modal-compat"), /Cannot run[^]*needs a Meta library/i);
      assert.doesNotMatch(await page.innerText("#modal-actions"), /Launch in VR|Play|Open|Port/);
      await page.evaluate((pkg) => openGameModal(pkg, "installed"), BETA);
      assert.match(await page.innerText("#modal-actions"), /Port Again/i);
      assert.equal(started, 0);
      if (look !== "a") continue;
      // The same game in Browse, and just downloaded. Read at once: the page asks for its real downloads again and again.
      const labels = await page.evaluate((pkg) => {
        const of = (where) => Array.from(document.querySelectorAll(where)).map((b) => b.textContent);
        closeModal();
        Object.assign(state.catalog.items[0], { package_name: pkg, is_installed: true });
        renderCatalogGrid();
        state.downloads = [{ id: "g", status: "completed", game: { name: "Gamma Golf", package_name: pkg } }];
        renderDownloadsTab();
        return [of("#catalog-grid .game-card:first-child .card-btn"), of("#downloads-list button")];
      }, GAMMA);
      assert.deepEqual(labels, [["Why?"], ["Why?", "Dismiss"]]);
      await page.evaluate(() => openGameModal(state.catalog.items[0].id, "catalog"));
      assert.equal(await page.innerText("#modal-actions"), "REINSTALL");
      assert.equal(started, 0);
    }
  },
  async "the game page tells only what is known"(open) {
    const page = await open({ look: "d", before: mixedLibrary });
    await until(page, () => state.catalog.items.length);
    const facts = async (id, mode) => {
      await page.evaluate(([i, m]) => openGameModal(i, m), [id, mode]);
      await sleep(150);
      return page.innerText("#game-modal .modal-content");
    };
    let text = await facts("org.apps.notes", "installed");
    assert.match(text, /Size: 20 KB[^]*Version: 1\.0/);
    assert.doesNotMatch(text, /Community|Active|N\/A|Updated:|Downloads:|0 MB|Beat Saber|Songs/);
    assert.equal(await page.isVisible("#modal-mods-section"), false);
    await page.click("#modal-mods-open");
    assert.match(await page.innerText("#modal-mods-section"), /No mods installed/);
    const id = await page.evaluate(() => { Object.assign(state.catalog.items[0], { rating: 4.5, downloads: 1234 }); return state.catalog.items[0].id; });
    text = await facts(id, "catalog");
    assert.match(text, /4\.5 \/ 5[^]*Downloads: 1,234/);
    assert.doesNotMatch(text, /Storage Drive|Mod/);  // it is on no drive yet
    await page.route((u) => u.pathname === "/api/installed/mods", (route) => route.fulfill({ json: { mods: [{ id: "x", name: "A mod", type: "mod", size_formatted: "1 B" }] } }));
    await facts("org.apps.radio", "installed");
    await until(page, () => document.getElementById("modal-mods-section").checkVisibility());
  },
  async "a game an older FrameLoad ported can be ported again from its page"(open) {
    const page = await open({ look: "d", before: mixedLibrary });
    const buttons = async (pkg) => {
      await page.evaluate((p) => openGameModal(p, "installed"), pkg);
      return page.evaluate(() => Array.from(document.querySelectorAll("#modal-actions button")).map((b) => b.textContent));
    };
    assert.ok((await buttons(ALPHA)).includes("Port Again"));
    await page.evaluate((pkg) => { state.installed.find((g) => g.package === pkg).is_running = true; }, ALPHA);
    assert.ok(!(await buttons(ALPHA)).includes("Port Again"));
    assert.ok(!(await buttons("com.studio.delta")).includes("Port Again"));
  },
  async "numbers and times are words a player reads"(open) {
    const page = await open({ look: "d", before: mixedLibrary });
    await until(page, () => state.downloads.length && state.updates.app);
    assert.equal(await page.innerText("#library-updates-banner span:last-child"), "1 Game Update Available");
    assert.match(await page.innerText("#drawer-status"), /1h 21m left/);
    await page.evaluate(() => checkForUpdates(true));
    assert.ok((await toasts(page)).some(([, text]) => text === "Updates available: FrameLoad v1.0.1 and 1 game."));
    assert.equal(await page.getAttribute(".tab-btn.active", "aria-selected"), "true");
    await page.evaluate(() => goToTab("storage"));
    assert.deepEqual(await page.evaluate(() => Array.from(document.querySelectorAll('.tab-btn[aria-selected="true"]')).map((t) => t.dataset.tab)), ["storage"]);
  },
  // --- Live View -------------------------------------------------------------------------------
  async "Live View: a stream nobody watches is ended"(open) {
    const page = await openLive(open, {});
    const streams = () => page.evaluate(() => [streams.open, streams.all]);
    await until(page, () => document.getElementById("lv-veil").hidden);
    assert.deepEqual(await streams(), [1, 1]);
    await page.click("#lv-play");
    assert.deepEqual(await streams(), [0, 1]);
    await page.selectOption("#lv-quality", "480p");  // while paused: only for the next time
    await sleep(200);
    assert.deepEqual(await streams(), [0, 1]);
    await page.evaluate(() => { streams.wait = 400; });
    await page.click("#lv-play");
    await sleep(100);  // it still connects
    assert.deepEqual(await streams(), [1, 2]);
    assert.equal(await page.evaluate(() => streams.asked), "quality=480p&switch=1");  // the old stream may still run
    await page.click("#lv-play");
    assert.deepEqual(await streams(), [0, 2]);
    await sleep(500);
    assert.equal(await page.innerText("#lv-veil-text"), "Paused. The headset stops streaming when nobody watches.");
    await page.click("#lv-play");
    await page.selectOption("#lv-quality", "1080p");  // asked again before the first answer
    await until(page, () => document.getElementById("lv-veil").hidden);
    assert.deepEqual(await streams(), [1, 4]);
  },
  async "Live View: on a phone nothing covers the controls or a message"(open) {
    for (const [width, height] of [[360, 640], [390, 844], [844, 390]]) {
      for (const error of ["", "The picture of the headset is not available. Put the headset on and try again."]) {
        const page = await openLive(open, { error, size: { width, height }, phone: true });
        await until(page, (e) => (e ? document.getElementById("lv-veil-text").textContent === e : document.getElementById("lv-veil").hidden), error);
        assert.equal(await page.isVisible("#lv-sound"), !error);
        const faults = await page.evaluate(() => {
          const out = [];
          for (const el of document.querySelectorAll(".lv-stage button, .lv-stage select, .lv-stage input, #lv-veil-text")) {
            if (!el.checkVisibility()) continue;
            el.scrollIntoView({ block: "center" });
            const r = el.getBoundingClientRect();
            if (r.height < 39.5 && el.id !== "lv-veil-text") out.push(`${el.id} is ${r.height} px high`);
            for (const [x, y] of [[0.1, 0.5], [0.5, 0.1], [0.5, 0.9], [0.9, 0.5]]) {
              const hit = document.elementFromPoint(r.left + r.width * x, r.top + r.height * y);
              if (!hit || !el.contains(hit)) { out.push(`${el.id} is covered by ${hit && (hit.id || hit.className)}`); break; }
            }
          }
          return out.concat(document.documentElement.scrollWidth > innerWidth ? ["the page is too wide"] : []);
        });
        assert.deepEqual(faults, [], `${width} x ${height} ${error}`);
      }
    }
  },
  async "Live View: Space presses the focused button, else it pauses"(open) {
    const page = await openLive(open, {});
    await until(page, () => document.getElementById("lv-veil").hidden);
    const now = () => page.evaluate(() => [document.getElementById("lv-play").getAttribute("aria-label"), document.getElementById("lv-mute").getAttribute("aria-label")]);
    assert.deepEqual(await now(), ["Pause", "Turn sound on"]);
    await page.focus("#lv-mute");
    await page.keyboard.press("Space");
    assert.deepEqual(await now(), ["Pause", "Mute"]);
    await page.evaluate(() => document.getElementById("lv-stage").classList.add("idle"));
    await sleep(350);
    assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector(".lv-bar")).opacity), "1", "the bar with the focus");
    await page.click("#lv-mute");  // with the mouse: Space is for the picture again
    await page.keyboard.press("Space");
    assert.deepEqual(await now(), ["Play", "Turn sound on"]);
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
  async "a port is followed over a lost answer, and ends when FrameLoad was restarted"(open) {
    const page = await open({ look: "a" });
    const job = { id: "j1", kind: "port", package: ALPHA, status: "running", step: 1, progress: 43, steps: ["One", "Two"], log: [], error: "" };
    let how = "answers";
    await page.route((u) => u.pathname === "/api/porting/jobs/j1", (route) => (how === "is away" ? route.abort()
      : how === "is new" ? route.fulfill({ status: 404, json: { error: "Job not found" } }) : route.fulfill({ json: job })));
    const port = () => page.evaluate(() => { state.porting.jobId = "j1"; state.porting.announced = null; return pollPortingJob(); });
    const now = () => page.evaluate(() => [state.activity.port && state.activity.port.percent, document.getElementById("header-porting").style.display]);
    await port();
    assert.deepEqual(await now(), [43, ""]);
    assert.equal(await page.evaluate((j) => { const games = state.installed; state.installed = []; renderPortingJob(j); state.installed = games; return state.activity.port.label; }, job), `Porting ${ALPHA}`);
    how = "is away";
    await sleep(1500);
    assert.deepEqual(await now(), [43, ""]);
    Object.assign(job, { status: "done", result: { compat: { label: "Ready" } } });  // it ended meanwhile
    how = "answers";
    await until(page, () => !state.activity.port);
    assert.ok((await toasts(page)).some(([type, text]) => type === "success" && text === "Porting Alpha Arena: finished."));
    await page.evaluate(() => openPortingModal());
    how = "is new";  // it does not know the job any more, which was done
    await page.evaluate(() => pollPortingJob());
    assert.match(await page.innerText("#porting-modal-status"), /The game is in your library/);
    Object.assign(job, { status: "running" });
    how = "answers";
    await port();
    how = "is new";
    await page.evaluate(() => pollPortingJob());
    assert.deepEqual(await now(), [null, "none"]);
    assert.match(await page.innerText("#porting-modal"), /This did not work\.[^]*FrameLoad was restarted before this was done/);
  },
  async "a move that a restart of FrameLoad cut off is named"(open) {
    const page = await open({ look: "a", tab: "storage" });
    const job = { id: "m1", packages: [ALPHA], package: ALPHA, title: "Alpha Arena", target_name: "microSD Card (card)", number: 1, step: "copying", running: true, percent: 40 };
    let moves = [job];
    await page.route((u) => u.pathname === "/api/storage/moves", async (route) => { const json = { moves }; await sleep(100); await route.fulfill({ json }); });
    await page.evaluate(() => runPoll(movesPoll));
    assert.match(await page.innerText("#storage-moves"), /Moving Alpha Arena/);
    const later = page.evaluate(() => runPoll(movesPoll));  // the answer that is on its way does not know the next move yet
    await sleep(50);
    await page.evaluate(() => watchedMoves.add("m2"));
    await later;
    assert.deepEqual(await toasts(page), []);
    moves = [job, { ...job, id: "m2", running: false, percent: 100, result: { results: [{ moved: true, title: "Alpha Arena" }] } }];
    await page.evaluate(() => runPoll(movesPoll));
    assert.deepEqual((await toasts(page)).map(([, text]) => text), ["Alpha Arena is now on microSD Card (card)."]);
    moves = [];
    await page.evaluate(() => runPoll(movesPoll));
    assert.match((await toasts(page)).map(([, text]) => text).join(), /FrameLoad was probably restarted while it moved Alpha Arena/);
    assert.deepEqual(await page.evaluate(() => [movingGames.size, state.activity.move, document.getElementById("storage-moves").innerText]), [0, null, ""]);
  },
  async "an install link that did not reach FrameLoad is asked again"(open) {
    const page = await open({ look: "a" });
    const link = { id: "l1", title: "An app", kind: "download", host: "h.example", url: "https://h.example/x.apk" };
    await page.route("**/api/links/confirm", (route) => route.abort());
    const offered = () => page.evaluate((l) => { offerPendingLink([l]); return document.getElementById("link-modal").classList.contains("open"); }, link);
    assert.equal(await offered(), true);
    await page.evaluate(() => answerLink(true));
    assert.equal(await offered(), true);
    await page.evaluate(() => answerLink(false));
    assert.equal(await offered(), false);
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
  async "Browse shows all titles, also when the first page is the slowest answer"(open) {
    const page = await open({ look: "a", size: { width: 2560, height: 1440 } });
    await page.route((u) => u.pathname === "/api/catalog", async (route) => {
      await sleep(new URL(route.request().url()).searchParams.get("page") === "1" ? 900 : 0);
      await route.continue();
    });
    await page.evaluate(() => { state.catalog.items = []; goToTab("catalog"); });
    await until(page, () => state.catalog.items.length >= 80);  // the end of 40 titles is in view here
    await until(page, () => { window.scrollTo(0, 1e6); return state.catalog.items.length === 130; });
    assert.equal(await page.evaluate(() => new Set(state.catalog.items.map((g) => g.id)).size), 130);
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
  // --- first steps -----------------------------------------------------------------------------
  async "first steps take the place of the empty library, in every look, until they are hidden"(open) {
    let asked = 0, hidden = false;
    const steps = firstSteps({ install: "todo", tools: "todo" });
    const page = await open({ look: "a", before: (p) => newPlayer(p, (request) => {
      if (request.method() === "POST") hidden = request.postDataJSON().show === false;
      else asked++;
      return hidden ? { shown: false } : steps;
    }) });
    const empty = () => page.evaluate(() => /library is empty/i.test(document.getElementById("tab-library").innerText));
    for (const look of LOOKS) {
      await wear(page, look);
      assert.ok(await page.isVisible("#first-steps"), `look ${look}`);
      assert.equal(await empty(), false, `look ${look}: said twice`);
    }
    await page.click("#first-steps >> text=Hide");
    await page.waitForSelector("#first-steps", { state: "hidden" });
    const before = asked;
    for (const look of LOOKS) {
      await wear(page, look);
      assert.ok(await empty(), `look ${look}: nothing says what to do`);
    }
    await page.evaluate(async () => { pollNow(); await loadInstalled(); goToTab("storage"); goToTab("library"); });
    await sleep(200);
    assert.equal(asked, before);
  },
  async "first steps: an empty library is not called one before it is known"(open) {
    let go, broken = false;
    const known = new Promise((r) => { go = r; });
    const before = async (p) => {
      await newPlayer(p, {});
      await p.route("**/api/first-steps", async (route) => { await known; await (broken ? route.fulfill({ status: 500, body: "x" }) : route.fulfill({ json: { shown: false } })); });
    };
    const page = await open({ look: "a", before });
    await until(page, () => state.system);
    assert.match(await page.innerText("#library-view"), /Loading your library/);
    go();
    await until(page, () => /library is empty/i.test(document.getElementById("library-view").innerText));
    broken = true;
    const other = await open({ look: "b", before });
    await until(other, () => /library is empty/i.test(document.getElementById("library-view").innerText));
  },
  async "first steps are asked for only where the server marked the page"(open) {
    const asked = [];
    const watch = (p) => p.on("request", (r) => { if (r.url().endsWith("/api/first-steps")) asked.push(r.method()); });
    await (await fetch(`${url}api/first-steps`)).json();  // the made-up library is played: nobody new
    const page = await open({ look: "a", before: watch });
    await page.evaluate(async () => { pollNow(); await loadInstalled(); });
    assert.deepEqual(asked, []);
    const none = await open({ look: "a", before: async (p) => { watch(p); await newPlayer(p, { shown: false }, false); } });
    await until(none, () => !state.firstSteps.asking && !state.firstSteps.poll);
    await none.evaluate(async () => { pollNow(); await loadInstalled(); });
    assert.deepEqual(asked, ["GET"]);
    assert.equal(await none.isVisible("#first-steps"), false);
  },
  async "first steps: a controller starts at what is to do and stays there"(open) {
    let steps = firstSteps({ headset: "done", install: "todo", tools: "working" });
    const page = await open({ look: "a", before: (p) => newPlayer(p, () => steps) });
    const again = () => page.evaluate(() => runPoll(state.firstSteps.poll));
    const pressed = () => page.evaluate(() => [gamepadNav.focusedElement.textContent, document.activeElement === gamepadNav.focusedElement]);
    await until(page, () => state.firstSteps.data);
    assert.match(await page.innerText("#first-steps"), /1 of 5 done/);
    for (const look of LOOKS) {
      await wear(page, look);
      await page.evaluate(() => gamepadNav.mark(null));
      await page.evaluate(() => pad.press(13));
      assert.deepEqual(await pressed(), ["Install File", true], `look ${look}`);
    }
    await page.evaluate(() => { window.button = gamepadNav.focusedElement; });
    steps = firstSteps({ headset: "done", install: "todo", tools: "problem" });  // another line has changed
    await again();
    assert.ok(await page.evaluate(() => window.button === gamepadNav.focusedElement && button.isConnected));
    assert.equal(await page.evaluate(() => document.querySelectorAll('[data-nav-key="step:tools"] button').length), 1);
    steps = firstSteps({ headset: "done", install: "done", tools: "problem" });  // this one is done: on to the next
    await again();
    assert.deepEqual(await pressed(), ["Set Up Now", true]);
    await page.evaluate(() => { gamepadNav.setFocus(document.querySelector('[data-nav-key="tool-steps:hide"]')); });
    steps = firstSteps({ headset: "done", install: "done", tools: "done" });
    await again();
    assert.deepEqual(await pressed(), ["Hide", true]);
  },
  async "first steps lead to where they are done"(open) {
    const page = await open({ look: "d", before: async (p) => {
      await mixedLibrary(p, false);
      await newPlayer(p, firstSteps({ install: "todo" }), false);
      await answer(p, "/api/steam/status", { restart_needed: true, can_restart: true, pending: ["Alpha Arena"] });
    } });
    await until(page, () => state.firstSteps.data);
    const press = async (label) => {
      await page.evaluate(() => goToTab("library"));
      await page.click(`#first-steps >> text="${label}"`);
    };
    assert.equal(await page.isVisible("#steam-banner"), false, "the same twice");
    await press("Install File");
    assert.equal(await page.evaluate(() => state.activeTab), "sideload");
    assert.equal(await page.isVisible("#steam-banner"), true);
    await press("Browse 2D Apps");
    assert.deepEqual(await page.evaluate(() => [state.activeTab, state.catalog.kind]), ["catalog", "flat"]);
    await press("Open Self-Test");
    await focusIs(page, "#btn-run-doctor", "the self-test");
    await until(page, () => document.querySelectorAll("#doctor-results .doctor-row").length > 8);  // longer than the window
    await until(page, () => { const top = document.getElementById("doctor-badge").getBoundingClientRect().top; return top > 0 && top < innerHeight / 2; });
    await press("Pair a Device");
    await focusIs(page, "#btn-access-code", "the pairing card");
    await sleep(300);
    const seen = await page.evaluate(() => { const box = document.getElementById("btn-access-code").getBoundingClientRect(); return box.top >= 0 && box.bottom <= innerHeight; });
    assert.ok(seen, "the pairing card is on the screen");
    await press("Restart Steam Now");
    await focusIs(page, "#confirm-yes", "Steam is not restarted unasked");
    await page.click("#confirm-no");
    await page.evaluate(() => { window.started = []; window.launchGame = (pkg) => started.push(pkg); });
    await press("Play Alpha Arena");  // the newest game that can run and needs nothing first
    assert.deepEqual(await page.evaluate(() => window.started), [ALPHA]);
  },
  async "first steps: the banner about Steam says what is true when it comes back"(open) {
    let steps = firstSteps(), steam = { restart_needed: true, can_restart: true, pending: ["Alpha Arena"] };
    const page = await open({ look: "a", before: async (p) => {
      await newPlayer(p, (request) => (request.method() === "POST" ? { shown: false } : steps), false);
      await answer(p, "/api/steam/status", () => steam);
    } });
    await until(page, () => state.firstSteps.data);
    await page.evaluate(() => { window.said = []; const banner = document.getElementById("steam-banner");
      (function look() { if (banner.checkVisibility()) said.push(document.getElementById("steam-banner-text").textContent); requestAnimationFrame(look); })(); });
    const says = (waits) => until(page, (w) => document.getElementById("first-steps").classList.contains("says-steam") === w, waits);
    const again = () => page.evaluate(() => runPoll(state.firstSteps.poll));
    await says(true);
    steps = firstSteps({ steam: "done" });  // Steam was restarted, and this page stayed open
    steam = { restart_needed: false, can_restart: false, pending: [] };
    await again();
    await says(false);
    await sleep(100);
    assert.deepEqual(await page.evaluate(() => said), []);
    steps = firstSteps();  // installed from a phone: the banner of this page does not know of it yet
    steam = { restart_needed: true, can_restart: true, pending: ["Notes"] };
    await again();
    await says(true);
    await page.click("#first-steps >> text=Hide");
    await until(page, () => said.length);
    assert.match(await page.evaluate(() => said[0]), /^Notes\./);
  },
  async "first steps, all done: one line, once, and the whole list when it is asked for"(open) {
    let asked = 0;
    const done = firstSteps({ headset: "done", tools: "done", steam: "done", start: "done" }, { finished: true });
    const page = await open({ look: "d", before: (p) => newPlayer(p, (request) => {
      asked++;
      return request.method() === "POST" && !request.postDataJSON().show ? { shown: false } : done;
    }, false) });
    await until(page, () => /You are all set/.test(document.getElementById("first-steps").innerText));
    assert.equal(await page.evaluate(() => document.querySelectorAll(".first-step").length), 0);
    await page.evaluate(async () => { pollNow(); await loadInstalled(); });
    assert.equal(asked, 1);
    assert.match(await page.evaluate(() => {  // everything uninstalled since
      const games = state.installed;
      state.installed = [];
      renderInstalledGrid();
      const text = document.getElementById("library-view").innerText;
      state.installed = games;
      return text;
    }), /library is empty/i);
    await page.evaluate(() => goToTab("system"));
    await page.click("text=Show First Steps");
    await until(page, () => state.activeTab === "library" && document.querySelectorAll(".first-step.done").length === 5);
    await page.click("#first-steps >> text=Close");
    await page.waitForSelector("#first-steps", { state: "hidden" });
    assert.deepEqual(await toasts(page), []);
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
    const other = await open({ look: "a", tab: "catalog" });  // the mirror is turned off on another device meanwhile
    await until(other, () => state.catalog.items.length);
    await other.evaluate(() => goToTab("library"));
    await answer(other, "/api/catalog", { ...none, mirror_enabled: false });
    await other.evaluate(() => goToTab("catalog"));
    await until(other, () => /The VR game mirror is off/.test(document.getElementById("catalog-grid").innerText));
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
  async "an installed update is offered no more"(open) {
    let version = "1", asked = 0;
    const page = await open({ look: "d", before: async (p) => {
      await change(p, "/api/installed", (d) => { d.games.find((g) => g.package === ALPHA).version_code = version; });
      await answer(p, "/api/updates", () => { asked++; return { app: { current_version: "1.0.0" }, games: { games: version === "1" ? [{ package: ALPHA, new_version: "2" }] : [] } }; });
    } });
    const offered = () => page.evaluate(() => [document.getElementById("library-updates-banner").style.display, document.querySelectorAll("#library-grid .badge.update").length]);
    await until(page, () => state.updates.app);
    assert.deepEqual(await offered(), ["flex", 1]);
    const before = asked;
    await page.evaluate(() => refreshRunningGames());  // nothing new: nothing is asked
    await sleep(100);
    assert.equal(asked, before);
    version = "2";
    await page.evaluate(() => refreshRunningGames());
    await until(page, () => !state.updates.games.length);
    assert.deepEqual(await offered(), ["none", 0]);
  },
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
  async "days are written as the page's reader writes them"(open) {
    // English is what everybody gets whose language is not there: 2/5/2026 would be the 2nd of May for most of them.
    for (const [locale, lang, day, scale] of [["fr-FR", "en", "05/02/2026", "1.25"], ["de-DE", "en", "5.2.2026", "1.25"], ["en-US", "en", "2/5/2026", "1.25"], ["fr-FR", "de", "5.2.2026", "1,25"]]) {
      const page = await open({ look: "a", lang, locale });
      const [paired, facts] = await page.evaluate(() => { state.play.facts = { scale: 1.25 }; return [pairedWhen({ created: Date.UTC(2026, 1, 5, 12) / 1000 }), playFactsText({})]; });
      assert.ok(paired.includes(day), `${locale}, ${lang}: ${paired}`);
      assert.ok(facts.startsWith(scale), `${locale}, ${lang}: ${facts}`);
    }
  },
  async "Storage says in the page's language what is left of an install, and finds it by that"(open) {
    const left = (p) => change(p, "/api/storage", (d) => { Object.assign(d.games.find((g) => g.package === ALPHA), { title: `${ALPHA} (unfinished install)`, title_says_more: true }); });
    for (const [lang, title, word] of [["de", `${ALPHA} (nicht fertig installiert)`, "nicht fertig"], ["en", `${ALPHA} (unfinished install)`, "unfinished"]]) {
      const page = await open({ look: "a", tab: "storage", lang, before: left });
      await page.fill("#storage-search-input", word);
      assert.deepEqual(await page.locator(".storage-game-title").allInnerTexts(), [title]);
      await page.click("#storage-select-all-btn");
      await page.evaluate(() => openBatchUninstallModal());
      assert.equal(await page.innerText(".batch-preview-row-title"), title);
    }
  },
  async "what is ticked is uninstalled and moved on the drive the list shows"(open) {
    const page = await open({ look: "a", tab: "storage" });
    let card = (route) => route.fulfill({ status: 500, json: { error: "The card did not answer" } });
    const asked = [];
    await page.route((u) => u.pathname === "/api/storage" && u.searchParams.get("device") === "ext_card", (route) => card(route));
    await page.route((u) => u.pathname.startsWith("/api/storage/batch-"), (route) => { asked.push(route.request().postDataJSON().device_id); return route.fulfill({ json: { success: false, error: "No" } }); });
    const both = async () => {
      await page.evaluate((pkg) => { toggleStorageGameSelection(pkg); return executeBatchUninstall(); }, ALPHA);
      await page.evaluate(() => { const wait = executeBatchMove(); document.getElementById("confirm-yes").click(); return wait; });
      assert.deepEqual(await page.evaluate(() => Array.from(document.getElementById("batch-move-target").options).map((o) => o.value)), ["ext_card", "ext_stick"]);
      await page.evaluate(() => deselectAllStorageGames());
    };
    await page.evaluate(() => selectStorageDrive("ext_card"));
    await sleep(200);  // no answer from the card
    await both();
    let answered;
    card = (route) => new Promise((go) => { answered = go; }).then(() => route.continue());  // a slow one
    await page.evaluate(() => selectStorageDrive("ext_card"));
    await both();
    assert.deepEqual(asked, ["internal", "internal", "internal", "internal"]);
    await page.evaluate((pkg) => { toggleStorageGameSelection(pkg); openBatchUninstallModal(); }, ALPHA);
    answered();
    await until(page, () => state.storage.data.active_device.id === "ext_card");
    assert.deepEqual(await page.evaluate(() => [state.storage.selectedPackages.size, !!gamepadNav.getActiveModal()]), [0, false]);
  },
  async "after Uninstall Selected the page asks what Steam still shows"(open) {
    const page = await open({ look: "a", tab: "storage" });
    await answer(page, "/api/storage/batch-uninstall", { success: true, uninstalled_count: 1, reclaimed_formatted: "1 GB", results: [{ package: GAMMA, success: true }] });
    await answer(page, "/api/steam/status", { restart_needed: true, pending: [], removed: ["Gamma Golf"], can_restart: true });
    await page.evaluate((pkg) => { state.storage.selectedPackages.add(pkg); return executeBatchUninstall(); }, GAMMA);
    await until(page, () => document.getElementById("steam-banner").style.display === "block");
    assert.equal(await page.textContent("#steam-banner-title"), "1 uninstalled game is still in your Steam library");
  },
  async "Move Selected keeps the chosen drive and asks first"(open) {
    const page = await open({ look: "a", tab: "storage" });
    await until(page, () => document.querySelectorAll(".storage-game-row").length === 5);
    const sent = [];
    let done = null;
    await page.route("**/api/storage/batch-move", async (route) => {
      sent.push(route.request().postDataJSON());
      await new Promise((r) => { done = r; });
      await route.fulfill({ json: { success: true, job: { id: "m1" } } });
    });
    let move = null;
    await page.route("**/api/storage/moves", (route) => route.fulfill({ json: { moves: move ? [move] : [] } }));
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
    await until(page, () => movingGames.size === 2);
    await page.evaluate(() => executeBatchMove());  // a second press, however it is sent
    move = { id: "m1", running: true, packages: [GAMMA, "com.studio.beta"], title: "Gamma Golf", target_name: "USB Drive (stick)",
      number: 1, step: "copying", percent: 40, written_formatted: "4 KB", total: 10, total_formatted: "10 KB", cancel: false };
    done();
    await until(page, () => /Moving Gamma Golf to USB Drive[^]*Game 1 of 2[^]*4 KB of 10 KB/.test(document.getElementById("storage-moves").innerText));
    move = { ...move, running: false, result: { total_formatted: "10 KB", errors: [],
      results: move.packages.map((pkg) => ({ package: pkg, title: pkg, moved: true })) } };
    await page.waitForFunction(() => /2 games are now on USB Drive \(stick\) \(10 KB\)/.test(document.body.innerText), null, { timeout: 15000 });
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
  async "the pairing page sends the code with its sixth digit"(open) {
    const page = await open({ look: "a" });
    const sent = [];
    let gone = false;
    await page.route("**/api/pair", (route) => {
      const { code, label } = route.request().postDataJSON();
      sent.push(code);
      assert.equal(label, "Linux PC");
      if (gone) return route.abort();
      return code === "123456" ? route.fulfill({ json: { success: true } }) : route.fulfill({ status: 403, json: { error: "That code is wrong." } });
    });
    const html = require("fs").readFileSync(require("path").join(__dirname, "../frameload/web/templates/pair.html"), "utf8");
    await page.route(url, (route) => route.fulfill({ contentType: "text/html", body: html }));
    await page.goto(url);
    const said = (text) => page.waitForFunction((t) => document.getElementById("pair-error").textContent.includes(t), text);
    await page.focus("#pairing-code");
    await page.keyboard.type("99999");
    assert.deepEqual(sent, []);
    await page.keyboard.type("9");
    await said("wrong");
    assert.equal(await page.inputValue("#pairing-code"), "999 999");
    gone = true;
    await page.keyboard.type("123456");  // over the wrong one
    await said("Press Connect");
    gone = false;
    await Promise.all([page.waitForNavigation(), page.click("#pair-submit")]);
    await page.fill("#pairing-code", "123 456");  // pasted as the headset shows it
    await page.waitForNavigation();
    assert.deepEqual(sent, ["999999", "123456", "123456", "123456"]);
  },
  async "the pairing page sends the code that was meant"(open) {
    const sent = [];
    let answered = null;
    const page = await open({ look: "a", size: { width: 375, height: 290 }, wait: false, before: async (p) => {  // a small phone, its keyboard open
      await p.route("**/api/pair", async (route) => {
        const { code } = route.request().postDataJSON();
        sent.push(code);
        await answered;
        return route.fulfill(code === "123456" ? { json: { success: true } } : { status: 403, json: { error: "That code is wrong." } });
      });
      const html = require("fs").readFileSync(require("path").join(__dirname, "../frameload/web/templates/pair.html"), "utf8");
      await p.route((u) => u.pathname === "/", (route) => route.fulfill({ contentType: "text/html", body: html }));
    } });
    const again = async () => { await page.goto(url); sent.length = 0; await page.focus("#pairing-code"); };
    const arrived = (n) => page.waitForEvent("load").then(() => assert.equal(sent.length, n, sent.join()));

    await again();
    const seen = (...all) => page.evaluate((all) => all.every((what) => { const box = document.querySelector(what).getBoundingClientRect(); return box.top >= 0 && box.bottom <= innerHeight; }), all);
    assert.ok(await seen(".pair-warning", "#pairing-code"));
    await page.keyboard.type("999999");
    await page.waitForFunction(() => /wrong/.test(document.getElementById("pair-error").textContent));
    assert.ok(await seen("#pairing-code", "#pair-error"), "why nothing happened");
    sent.length = 0;
    let tell;
    answered = new Promise((done) => { tell = done; });
    await page.keyboard.type("123457");
    await page.keyboard.press("Backspace");  // seen before the headset has answered
    await page.keyboard.type("6");
    let connected = arrived(2);
    tell();
    await connected;
    assert.deepEqual(sent, ["123457", "123456"]);

    await again();
    const keyboard = await page.context().newCDPSession(page);  // one that shows its digits before it hands them over
    connected = arrived(1);
    for (let n = 1; n <= 6; n++) await keyboard.send("Input.imeSetComposition", { text: "123456".slice(0, n), selectionStart: n, selectionEnd: n });
    await connected;
    assert.deepEqual(sent, ["123456"]);

    for (const text of [" 123 456 ", "Its address is http://192.168.178.20:5050 and the code 123 456.", "123-456"]) {
      await again();
      connected = arrived(1);
      await page.evaluate((words) => {
        const data = new DataTransfer();
        data.setData("text/plain", words);
        document.getElementById("pairing-code").dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
      }, text);
      await connected;
      assert.deepEqual(sent, ["123456"], text);
    }
  },
  async "the headset shows the code in two halves and who came in with it"(open) {
    const page = await open({ look: "a", tab: "system", clock: true });
    let used = "";
    await page.route("**/api/access/code", (route) => route.fulfill({ json: route.request().method() === "GET"
      ? { active: !used, withdrawn: "", used, refused: [] } : { code: "012345", expires_in: 300 } }));
    await change(page, "/api/access/devices", (d) => {
      Object.assign(d, { addresses: [{ ip: "192.0.2.7", url: "http://192.0.2.7:5050" }], name_url: "http://frame.local:5050" });
    });
    await page.evaluate(() => loadAccess());
    assert.match(await page.innerText("#access-address"), /most devices find it too: http:\/\/frame\.local:5050\./);
    await page.evaluate(() => showPairingCode());
    assert.equal(await page.textContent("#access-code"), "012 345");
    used = "Tom's <b>phone</b>";
    await page.clock.runFor(4000);
    await until(page, () => /Connected: Tom's <b>phone<\/b>\./.test(document.getElementById("toast-container").textContent));
    assert.equal(await page.isVisible("#access-code-box"), false);
  },
  async "a second pairing code outlives the first one's end"(open) {
    const page = await open({ look: "a", tab: "system", clock: true });
    let n = 0;
    await page.route("**/api/access/code", (route) => { n++; return route.fulfill({ json: { code: `CODE-${n}`, expires_in: 300 } }); });
    await page.route("**/api/access/code", (route) => (route.request().method() === "GET"
      ? route.fulfill({ json: { active: true, withdrawn: "", refused: [] } }) : route.fallback()));
    await page.evaluate(() => showPairingCode());
    await page.clock.fastForward(200000);
    await page.evaluate(() => showPairingCode());
    await page.clock.fastForward(150000);
    assert.equal(await page.isVisible("#access-code-box"), true);
    assert.equal(await page.textContent("#access-code"), "CODE-2");
    assert.match(await page.textContent("#access-code-left"), /^It works for another 2m (29|30|31)s\.$/);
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

// The Live View page with a stand-in for the headset's stream, which never ends by itself (this Chromium has no H.264).
async function openLive(open, { error = "", ...options }) {
  const page = await open({ look: "a", path: "live", ...options, before: (p) => p.addInitScript((text) => {
    const real = window.fetch;
    window.streams = { open: 0, all: 0, wait: 0 };
    window.fetch = async (url, given = {}) => {
      if (!String(url).startsWith("/api/live/stream")) return real(url, given);
      if (text) return new Response(JSON.stringify({ error: text }), { status: 503 });
      streams.open++; streams.all++; streams.asked = String(url).split("?")[1];
      given.signal.addEventListener("abort", () => { streams.open--; });
      await new Promise((r) => setTimeout(r, streams.wait));
      given.signal.throwIfAborted();
      return new Response(new ReadableStream({ start(c) { given.signal.addEventListener("abort", () => c.error(new Error("aborted"))); } }), { headers: { "X-Codecs": "x" } });
    };
    window.ManagedMediaSource = class extends EventTarget { addSourceBuffer() { return Object.assign(new EventTarget(), { buffered: [], appendBuffer() {} }); } };
    URL.createObjectURL = (source) => { setTimeout(() => source.dispatchEvent(new Event("sourceopen")), 5); return "about:blank"; };
  }, error) });
  return page;
}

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
      const open = async ({ look, tab = "library", phone = false, size = phone ? { width: 390, height: 844 } : { width: 1280, height: 800 }, before, clock = false, wait = true, path = "", lang = "en", locale }) => {
        const context = await browser.newContext({ viewport: size, isMobile: phone, hasTouch: phone, locale });
        contexts.push(context);
        const page = await context.newPage();
        page.setDefaultTimeout(6000);
        page.on("pageerror", (e) => errors.push(e.message));
        await page.addInitScript(gamepad);
        if (clock) await page.clock.install();
        if (before) await before(page);
        await page.addInitScript(() => { window.missedTexts = new Set(); });
        await page.goto(`${url}${path}?skin=${look}${lang === "en" && !locale ? "" : `&lang=${lang}`}#${tab}`);
        if (wait && !path) await until(page, () => document.querySelector("#library-view .error-state") || (state.installedLoaded && state.storage.data));
        return page;
      };
      const began = Date.now();
      try {
        await checks[name](open);
        results[name] = errors.length ? `script error: ${errors[0]}` : null;
      } catch (e) {
        results[name] = String(e.message || e).slice(0, process.env.LONG ? 60000 : 600);
      }
      if (only.length || process.env.SLOW) console.error(`${Date.now() - began} ms  ${name}: ${results[name] || "ok"}`);
      await Promise.all(contexts.map((c) => c.close().catch(() => {})));
    }
  };
  await Promise.all([1, 2, 3, 4, 5, 6].map(run));
  await browser.close();
  console.log(JSON.stringify(results));
})();
