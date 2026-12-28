/**
 * FrameLoad Web Application Core
 * Connects frontend dashboard to backend REST API.
 */

const state = {
  sideload: null,  // Install File: { path, insp } of the last Inspect
  catalog: {
    items: [],
    page: 1,
    totalPages: 1,
    totalCount: 0,
    query: "",
    sortBy: "downloads",
    sortOrder: "desc",
    kind: "vr",
    source: savedAppSource()  // where 2D apps come from: an app source id, or "all"
  },
  // Browse > Sources (/api/app-sources); `local` is true at the headset, the only place they can be changed.
  appSources: { list: [], local: false, loaded: false },
  mirrorEnabled: false,  // the VR game mirror: off until the player turns it on (System > Mirror Manager)
  installed: [],
  downloads: [],
  system: null,
  storage: {
    data: null,
    activeDeviceId: "internal",
    selectedPackages: new Set(),
    searchQuery: "",
    sortBy: "size_desc"
  },
  updates: {
    app: null,
    games: []
  },
  activeTab: "library",
  selectedGame: null
};

// --- API Helpers ---
// Every request goes through api(). It throws when FrameLoad does not answer, when it answers with an HTTP error, and
// when its answer says that it did not work ({error: ...} or success: false), so that no caller can take one of these
// for a success or an empty list. The error has the text for the player, already in the page's language, .offline or .status, and .data (the answer).
// limit: give up after so many ms (for what is asked again soon anyway).
async function api(url, data, limit = 0) {
  const options = data === undefined ? {}
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
  if (limit && window.AbortSignal && AbortSignal.timeout) options.signal = AbortSignal.timeout(limit);
  let res, text;
  try {
    res = await fetch(url, options);
    text = await res.text();
  } catch (_) {
    noteAnswer(false);
    throw Object.assign(new Error(tr`FrameLoad does not answer. Try again in a moment.`), { offline: true, data: {} });
  }
  noteAnswer(true);
  if (res.status === 401 && !state.uninstalling) location.reload();
  if (res.status === 403 && /refused/i.test(text)) showHostRefused();
  let answer = null;
  try {
    answer = JSON.parse(text);
  } catch (_) { /* a plain error page */ }
  if (res.ok && answer && !answer.error && answer.success !== false) return answer;
  const said = answer ? answer.error || answer.message : "";
  throw Object.assign(new Error(ts(said) || (res.ok ? tr`FrameLoad could not do this.` : tr`FrameLoad answered with an error (HTTP ${res.status}).`)),
    { status: res.status, data: answer || {} });
}

const apiGet = (url) => api(url);
const apiPost = (url, data = {}) => api(url, data);
const apiPoll = (url) => api(url, undefined, 30000);

// api(...).catch(answerOf): for an answer whose "no" the caller reads itself. No answer is still an error.
function answerOf(error) {
  if (error.status === 200) return error.data;
  throw error;
}

// === Is FrameLoad there? ===
// api() reports every answer and every failure. After the second failure in a row a bar at the top says so, whatever is
// asked again and again waits, and only this asks, less and less often, until FrameLoad is back.
const connection = { lost: false, wait: 0, timer: null, restarting: false };

function noteAnswer(answered) {
  if (answered) {
    clearTimeout(connection.timer);
    connection.timer = null;
    connection.wait = 0;
    if (!connection.lost) return;
    connection.lost = false;
    showConnection();
    pollNow();
    if (state.catalog.failed) loadCatalog();
    else if (state.catalog.retry && catalogEndInView()) loadMoreCatalog();
    if (!state.updates.app) checkForUpdates(false);
    if (state.activeTab === "storage") loadStorageOverview();
    return;
  }
  if (connection.timer) return;
  connection.lost = connection.wait > 0;
  connection.wait = Math.min(15000, connection.wait * 2 || 1000);
  connection.timer = setTimeout(() => {
    connection.timer = null;
    api("/api/config", undefined, 10000).catch(() => {});
  }, connection.wait);
  showConnection();
}

function showConnection() {
  const lost = connection.lost && !connection.restarting;  // an update says itself that FrameLoad restarts
  const banner = document.getElementById("connection-banner");
  if (banner) banner.hidden = !lost;
  document.querySelectorAll(".main-content").forEach(el => { el.style.opacity = lost ? "0.55" : ""; });
}

// === What is asked again and again ===
// every() says how long to wait until the next time. A page nobody can see asks for nothing.
const polls = [];

function startPolling(ask, every) {
  const poll = { ask, every, timer: null, asking: null, again: false };
  polls.push(poll);
  runPoll(poll);
  return poll;
}

// Asks now, then goes on from there. Resolves when the answer is on the page.
function runPoll(poll) {
  if (poll.asking) {  // an answer is on its way that may be older than what just happened: once more after it
    poll.again = true;
    return poll.asking;
  }
  clearTimeout(poll.timer);
  poll.asking = askPoll(poll).then(() => {
    poll.asking = null;
    if (polls.includes(poll)) poll.timer = setTimeout(() => runPoll(poll), poll.every());
  });
  return poll.asking;
}

async function askPoll(poll) {
  do {
    poll.again = false;
    if (document.hidden || connection.lost) return;
    try {
      await poll.ask();
    } catch (e) {
      if (!e.offline) console.warn("Asked again later:", e);
    }
  } while (poll.again);
}

function pollNow() {
  polls.forEach(runPoll);
}

// The laser, a mouse, keys, a gamepad: somebody is here. After a minute without them, and most of all while a VR game
// needs the headset for itself, the page asks far less often; the first sign of somebody brings everything up to date.
let lastInput = Date.now();

function somebodyIsHere() {
  return Date.now() - lastInput < 60000;
}

function noteInput() {
  const away = !somebodyIsHere();
  lastInput = Date.now();
  if (away) pollNow();
}
window.noteInput = noteInput;

// The wait in ms: `near` seconds while somebody is here, `far` when not, `game` when a VR game runs then.
function pace(near, far, game = far) {
  if (somebodyIsHere()) return near * 1000;
  return ((state.installed || []).some(g => g.is_running && g.is_vr) ? game : far) * 1000;
}

// The server answers 403 when the dashboard was opened under a host name it does not trust.
function showHostRefused() {
  const banner = document.getElementById("host-refused-banner");
  const command = document.getElementById("host-refused-command");
  if (command) command.textContent = `frameload allow-host ${location.hostname}`;
  if (banner) banner.style.display = "block";
}

// Catalog names, app titles and paths are third-party text: never put them into HTML unescaped.
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

// A value as a JavaScript string literal that is safe inside an inline event-handler attribute.
function jsArg(value) {
  return escapeHtml(JSON.stringify(String(value ?? "")));
}

// An address as a CSS url(). encodeURIComponent leaves ' ( ) alone, and escapeHtml is undone before CSS reads it.
function cssUrl(url) {
  return `url("${String(url ?? "").replace(/[\x00-\x20"'()\\<>]/g, ch => `%${ch.charCodeAt(0).toString(16).padStart(2, "0")}`)}")`;
}

// <img data-fallback="address">: what to show when the picture does not load, then the plain cover (also when
// it is empty). One listener for all of them, because an address inside an onerror="..." would run as script.
// Error events do not bubble, hence the capture phase.
document.addEventListener("error", (e) => {
  const img = e.target;
  if (!(img instanceof HTMLImageElement) || img.dataset.fallback === undefined) return;
  const next = img.dataset.fallback || "/static/assets/fallback_cover.svg";
  if (img.dataset.fallback) img.dataset.fallback = "";
  else delete img.dataset.fallback;
  img.src = next;
}, true);

// --- Steam Frame On-Screen Keyboard Integration ---
window.SteamOSK = {
  enabled: true,
  lastTrigger: 0,
  supported: true,

  remote() {  // server.serve_index marks the page of a paired device
    return document.documentElement.dataset.remote === "1";
  },

  async init() {
    if (this.remote()) {  // a paired phone or PC has a keyboard of its own; Steam's would open in the headset
      this.enabled = false;
      ["btn-search-osk", "keyboard-card"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.hidden = true;
      });
      return;
    }
    const local = localStorage.getItem("frameload_osk_auto");
    if (local !== null) {
      this.enabled = local === "true";
    }

    try {
      const res = await apiGet("/api/system/keyboard");
      if (res) {
        this.supported = !!res.supported;
        if (local === null && typeof res.auto_trigger === "boolean") {
          this.enabled = res.auto_trigger;
        }
      }
    } catch (e) {
      // Offline fallback
    }

    this.updateUI();

    // Automatically trigger Steam Frame keyboard on focusin for text fields
    document.addEventListener("focusin", (e) => {
      if (!this.enabled) return;
      const el = e.target;
      if (!el) return;
      const tag = el.tagName ? el.tagName.toUpperCase() : "";
      const type = (el.type || "text").toLowerCase();
      const isInput = (tag === "INPUT" && ["text", "search", "url", "number", "password"].includes(type)) || tag === "TEXTAREA";
      if (isInput) {
        this.trigger("show");
      }
    });

    // Dismiss keyboard on Escape key
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        this.trigger("hide");
      }
    });
  },

  updateUI() {
    const check = document.getElementById("osk-auto-trigger-check");
    if (check) check.checked = this.enabled;
    const badge = document.getElementById("sys-keyboard-badge");
    if (badge) {
      if (this.enabled) {
        badge.textContent = tr`Auto-Trigger Active`;
        badge.style.background = "rgb(var(--ok-rgb) / 0.15)";
        badge.style.color = "var(--accent-emerald)";
      } else {
        badge.textContent = tr`Manual Only (Steam + X)`;
        badge.style.background = "rgb(var(--fg-rgb) / 0.1)";
        badge.style.color = "var(--text-muted)";
      }
    }
  },

  setEnabled(val) {
    this.enabled = !!val;
    localStorage.setItem("frameload_osk_auto", this.enabled ? "true" : "false");
    this.updateUI();
    apiPost("/api/system/keyboard", { auto_trigger: this.enabled }).catch(e => {
      if (e.status === 200) return;  // saved; the answer is about the keyboard itself
      window.showToast(tr`The keyboard setting is kept on this device only. ${e.message}`, "warning");
    });
    if (window.showToast) {
      window.showToast(this.enabled ? tr`⌨️ Steam Frame Keyboard: Auto-trigger on focus enabled` : tr`⌨️ Steam Frame Keyboard: Auto-trigger disabled (Manual mode)`, "info");
    }
  },

  async trigger(action = "show") {
    if (this.remote()) return;
    const now = Date.now();
    // Debounce rapid focus triggers within 700ms
    if (action === "show" && now - this.lastTrigger < 700) return;
    this.lastTrigger = now;

    const btn = document.getElementById("btn-search-osk");
    if (btn) {
      btn.classList.add("active");
      setTimeout(() => btn.classList.remove("active"), 350);
    }

    try {
      const res = await apiPost("/api/system/keyboard", { action: action });
      console.log("[SteamOSK]", action, res);
    } catch (err) {
      console.warn("[SteamOSK] Error:", err);
    }
  },

  toggle() {
    this.trigger("show");
  }
};

function toggleOSKAutoTrigger(enabled) {
  if (window.SteamOSK) {
    window.SteamOSK.setEnabled(enabled);
  }
}
window.toggleOSKAutoTrigger = toggleOSKAutoTrigger;

function setupSteamOSK() {
  if (window.SteamOSK) {
    window.SteamOSK.init();
  }
}

// --- Initialization ---
document.addEventListener("DOMContentLoaded", () => {
  setupTabs();
  setupSearch();
  setupModals();
  setupSideloadForm();
  setupStorage();
  setupSteamOSK();

  loadCatalog();
  downloadsPoll = startPolling(pollDownloads, downloadsPace);
  startPolling(loadSystemTelemetry, () => pace(15, 30));
  loadSteamStatus();
  loadLibraryFirst();
  // Coming back to the page asks at once, so "What happened" shows up.
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { lastInput = Date.now(); pollNow(); } });
  ["pointermove", "pointerdown", "keydown", "wheel"].forEach(type =>
    window.addEventListener(type, noteInput, { passive: true, capture: true }));
  window.addEventListener("focus", noteInput);
  setInterval(() => checkForUpdates(false), 6 * 3600 * 1000);
});

// The library is what the page opens with, so it is asked for alone: storage, updates and the self-test read every
// installed game too, and four of them at once made a large library wait for all.
async function loadLibraryFirst() {
  await loadInstalled();
  libraryPoll = startPolling(readLibraryAgain, () => pace(10, 30));
  movesPoll = startPolling(askMoves, () => (movingGames.size ? pace(2, 5, 10) : 600000));
  if (state.firstSteps.asking) followFirstSteps();
  await loadStorageOverview();
  await checkForUpdates(false);
  await checkHealthOnce();
}

// --- Tab Switching ---
const SEARCH_HINTS = { library: tr`Search your library...`, catalog: tr`Search games and apps...` };

function syncSearchBox() {
  const input = document.getElementById("search-input");
  if (!input) return;
  input.placeholder = SEARCH_HINTS[state.activeTab] || SEARCH_HINTS.catalog;
  input.value = state.activeTab === "library" ? (state.libraryQuery || "")
    : state.activeTab === "catalog" ? (state.catalog.query || "") : "";
}

function goToTab(name) {
  const tab = document.querySelector(`.tab-btn[data-tab="${name}"]`);
  if (tab && !tab.classList.contains("active")) tab.click();
}
window.goToTab = goToTab;

// Where the row of tabs scrolls sideways (a phone), the open one stands in its middle, with its neighbours beside it.
function showActiveTab() {
  const tab = document.querySelector(".tab-btn.active");
  if (!tab) return;
  const row = tab.parentElement, [at, view] = [tab.getBoundingClientRect(), row.getBoundingClientRect()];
  row.scrollLeft += at.left + at.width / 2 - view.left - view.width / 2;
}

function setupTabs() {
  const tabs = document.querySelectorAll(".tab-btn");
  tabs.forEach(tab => {
    tab.addEventListener("click", () => {
      const targetId = tab.dataset.tab;
      // Pressing the tab you are already on is the quick way back to the top of a long list.
      if (tab.classList.contains("active")) {
        window.scrollTo({ top: 0, behavior: "smooth" });
        return;
      }
      state.activeTab = targetId;

      tabs.forEach(t => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", t === tab);
      });
      showActiveTab();

      document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
      const targetPanel = document.getElementById(`tab-${targetId}`);
      if (targetPanel) targetPanel.classList.add("active");
      window.scrollTo(0, 0);  // a new tab starts at its top, not where the last one was left
      try { history.replaceState(null, "", `#${targetId}`); } catch (e) { /* file:// or sandboxed */ }
      syncSearchBox();
      if (targetId !== "system" && typeof stopControllerTest === "function") stopControllerTest();

      if (targetId === "catalog") openCatalogTab();
      else if (targetId === "library") { loadInstalled(); loadSteamStatus(); }
      else if (targetId === "storage") { loadStorageOverview(); if (movesPoll) runPoll(movesPoll); }
      else if (targetId === "system") { loadSystemTelemetry(); loadMirrorStatus(); loadHandStatus(); loadPortingStatus(); loadAccess(); loadGuard(); loadKeepAwake(); loadStartingGames(); loadCompatList(); loadGithubReports(); }
      if (targetId === "system" && perfPoll) runPoll(perfPoll);

      if (window.gamepadNav) window.gamepadNav.updateFocusables();
    });
  });

  // Handle URL hash on load (e.g. #library, #system, #downloads)
  const hash = window.location.hash.replace("#", "");
  if (hash) goToTab(hash);
  syncSearchBox();
}

// --- Search & Filters ---
function setupSearch() {
  const searchInput = document.getElementById("search-input");
  let debounceTimeout = null;

  if (searchInput) {
    searchInput.addEventListener("input", (e) => {
      clearTimeout(debounceTimeout);
      const value = e.target.value;
      if (state.activeTab === "library") {  // the search box searches what you are looking at
        state.libraryQuery = value;
        renderInstalledGrid();
        return;
      }
      debounceTimeout = setTimeout(() => {
        state.catalog.query = value;
        state.catalog.page = 1;
        if (state.activeTab !== "catalog") goToTab("catalog");  // loads the catalog itself
        else loadCatalog();
      }, 350);
    });
  }

  const sortSelect = document.getElementById("sort-select");
  if (sortSelect) {
    sortSelect.addEventListener("change", (e) => {
      const val = e.target.value;
      if (val === "downloads_desc") { state.catalog.sortBy = "downloads"; state.catalog.sortOrder = "desc"; }
      else if (val === "downloads_asc") { state.catalog.sortBy = "downloads"; state.catalog.sortOrder = "asc"; }
      else if (val === "date_desc") { state.catalog.sortBy = "date"; state.catalog.sortOrder = "desc"; }
      else if (val === "rating_desc") { state.catalog.sortBy = "rating"; state.catalog.sortOrder = "desc"; }
      else if (val === "name_asc") { state.catalog.sortBy = "name"; state.catalog.sortOrder = "asc"; }
      else if (val === "name_desc") { state.catalog.sortBy = "name"; state.catalog.sortOrder = "desc"; }
      else if (val === "size_desc") { state.catalog.sortBy = "size"; state.catalog.sortOrder = "desc"; }
      else if (val === "size_asc") { state.catalog.sortBy = "size"; state.catalog.sortOrder = "asc"; }
      state.catalog.page = 1;
      loadCatalog();
    });
  }

  const kindSelect = document.getElementById("catalog-kind-select");
  if (kindSelect) {
    kindSelect.addEventListener("change", (e) => {
      state.catalog.kind = e.target.value;
      state.catalog.page = 1;
      applyCatalogKind();
      loadCatalog();
    });
  }

  const sourceSelect = document.getElementById("catalog-source-select");
  if (sourceSelect) {
    sourceSelect.value = state.catalog.source;
    sourceSelect.addEventListener("change", (e) => {
      state.catalog.source = e.target.value;
      rememberAppSource(state.catalog.source);
      state.catalog.category = "";  // categories differ between sources
      state.catalog.page = 1;
      applyCatalogKind();
      loadCatalog();
    });
  }

  const categorySelect = document.getElementById("catalog-category-select");
  if (categorySelect) {
    categorySelect.addEventListener("change", (e) => {
      state.catalog.category = e.target.value;
      state.catalog.page = 1;
      loadCatalog();
    });
  }
  applyCatalogKind();

  const syncBtn = document.getElementById("sync-catalog-btn");
  if (syncBtn) {
    syncBtn.addEventListener("click", syncCatalog);
  }

  initCatalogInfiniteScroll();
}

// The two catalogs differ: app sources have categories but no download counts or ratings.
function applyCatalogKind() {
  const isFlat = state.catalog.kind === "flat";
  const categorySelect = document.getElementById("catalog-category-select");
  const sortSelect = document.getElementById("sort-select");
  const search = document.getElementById("search-input");
  if (categorySelect) categorySelect.style.display = isFlat ? "" : "none";
  ["catalog-source-select", "app-sources-btn"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = isFlat ? "" : "none";
  });
  updateCatalogHint();
  SEARCH_HINTS.catalog = isFlat ? tr`Search apps...` : tr`Search games and apps...`;
  if (search) search.placeholder = SEARCH_HINTS[state.activeTab] || SEARCH_HINTS.catalog;
  if (sortSelect) {
    Array.from(sortSelect.options).forEach(opt => {
      const unsupported = isFlat && /^(downloads|rating)_/.test(opt.value);
      opt.hidden = unsupported;
      opt.disabled = unsupported;
    });
    if (isFlat && /^(downloads|rating)_/.test(sortSelect.value)) {
      sortSelect.value = "date_desc";
      state.catalog.sortBy = "date";
      state.catalog.sortOrder = "desc";
    }
  }
  if (isFlat) { loadAppSources(); loadCatalogCategories(); loadAppUpdates(); }
  else { const btn = document.getElementById("app-updates-btn"); if (btn) btn.style.display = "none"; }
}

// --- App sources: where 2D apps come from (F-Droid, IzzyOnDroid, ...) ---
// The choice is remembered per browser; without storage (private window) it is F-Droid each time.
function savedAppSource() {
  try {
    return localStorage.getItem("frameload_app_source") || "fdroid";
  } catch (_) {
    return "fdroid";
  }
}

function rememberAppSource(id) {
  try {
    localStorage.setItem("frameload_app_source", id);
  } catch (_) { /* not kept: the default applies next time */ }
}

function currentAppSource() {
  return (state.appSources.list || []).find(s => s.id === state.catalog.source) || null;
}

function updateCatalogHint() {
  const hint = document.getElementById("catalog-source-hint");
  if (!hint) return;
  const mirrorOff = state.catalog.kind !== "flat" && !state.mirrorEnabled;
  const syncBtn = document.getElementById("sync-catalog-btn");
  if (syncBtn) syncBtn.style.display = mirrorOff ? "none" : "";  // nothing to sync; the empty list says why
  if (state.catalog.kind !== "flat") { hint.textContent = mirrorOff ? tr`The VR game mirror is off` : tr`VR games from the mirror`; return; }
  const src = currentAppSource();
  hint.textContent = state.catalog.source === "all" ? tr`Apps from all your sources, shown as 2D windows`
    : src ? tr`${ts(src.blurb)}, shown as 2D windows` : tr`Android apps, shown as 2D windows`;
}

function appSourceLabel(src) {
  return src.app_count ? tr`${src.name} (${Number(src.app_count).toLocaleString(LOCALE)} apps)` : tr`${src.name} (not downloaded)`;
}

function renderAppSourceSelect() {
  const select = document.getElementById("catalog-source-select");
  if (!select) return;
  const shown = state.appSources.list.filter(s => s.enabled);
  select.innerHTML = `<option value="all">${tr`All sources`}</option>` + shown.map(s =>
    `<option value="${escapeHtml(s.id)}">${escapeHtml(appSourceLabel(s))}</option>`).join("");
  select.value = state.catalog.source;
}

async function loadAppSources() {
  try {
    const data = await apiGet("/api/app-sources");
    state.appSources = { list: data.sources || [], local: !!data.local, loaded: true };
  } catch (e) {
    console.error("Error loading app sources:", e);
    return;
  }
  // The remembered source may have been hidden or removed since.
  const shown = state.appSources.list.filter(s => s.enabled);
  if (state.catalog.source !== "all" && !shown.some(s => s.id === state.catalog.source)) {
    state.catalog.source = shown.some(s => s.id === "fdroid") ? "fdroid" : (shown[0] ? shown[0].id : "all");
    rememberAppSource(state.catalog.source);
    state.catalog.category = "";
    if (state.catalog.kind === "flat") { loadCatalogCategories(); loadCatalog(); }
  }
  renderAppSourceSelect();
  updateCatalogHint();
  // An empty catalog says which source to sync and how large it is, which is known only now.
  const empty = document.querySelector("#catalog-grid > .empty-state");
  if (empty && state.catalog.kind === "flat") empty.innerHTML = catalogEmptyMessage({ last_sync: state.catalog.lastSync });
  const modal = document.getElementById("app-sources-modal");
  if (modal && modal.classList.contains("open")) renderAppSourcesList();
}

async function loadAppUpdates() {
  const btn = document.getElementById("app-updates-btn");
  if (!btn) return;
  try {
    const data = await apiGet("/api/catalog/updates");
    const count = (data.updates || []).length;
    btn.style.display = count && state.catalog.kind === "flat" ? "" : "none";
    btn.textContent = count === 1 ? tr`Update 1 App` : tr`Update ${count} Apps`;
    btn.title = (data.updates || []).map(u =>
      `${u.title} (${u.source_name || u.source}): ${u.installed_version} -> ${u.new_version}`).join("\n");
  } catch (e) {
    btn.style.display = "none";
  }
}

async function updateAllApps() {
  try {
    const res = await apiPost("/api/catalog/update-all", {});
    showToast(!res.queued ? tr`Everything is up to date.` : res.queued === 1 ? tr`Updating 1 app...` : tr`Updating ${res.queued} apps...`, "info");
    loadAppUpdates();
  } catch (e) {
    showToast(e.message, "error");
  }
}
window.updateAllApps = updateAllApps;

// --- Browse > Sources: the list of app sources and adding a repository (changes only at the headset) ---
const REPOSITORY_WARNING = tr`Anyone can run a repository. F-Droid, IzzyOnDroid and Guardian Project review what they publish; this one may not. FrameLoad checks that the list is signed by the same key every time and that every app matches its checksum, but it cannot tell whether an app is safe. Add it only if you trust the people who run it.`;

function groupedFingerprint(fingerprint) {
  return (String(fingerprint || "").toUpperCase().match(/.{1,4}/g) || []).join(" ");
}

function renderAppSourcesList() {
  const list = document.getElementById("app-sources-list");
  if (!list) return;
  const { local, loaded } = state.appSources;
  const sources = state.appSources.list || [];
  list.innerHTML = !sources.length ? `<p class="tuning-micro-note">${loaded ? tr`No sources.` : tr`Loading sources...`}</p>`
    : sources.map(src => {
      const meta = src.syncing ? tr`Downloading its app list now...`
        : src.last_sync ? tr`${Number(src.app_count || 0).toLocaleString(LOCALE)} apps, last synced ${new Date(src.last_sync).toLocaleString(LOCALE)}`
        : src.size_hint ? tr`Not downloaded yet (about ${src.size_hint})` : tr`Not downloaded yet`;
      return `
        <div class="source-row${src.enabled ? "" : " off"}" data-nav-key="source:${escapeHtml(src.id)}">
          <div class="source-main">
            <div class="source-name">${escapeHtml(src.name)} <span class="badge source-tag">${src.builtin ? tr`Built in` : tr`Added by you`}</span></div>
            <div class="source-url">${escapeHtml(src.url)}</div>
            <div class="source-meta">${escapeHtml(meta)}</div>
            <div class="source-fp" title="${tr`Fingerprint of the key that signs this source's app list`}">${src.fingerprint ? tr`Key ${escapeHtml(groupedFingerprint(src.fingerprint))}` : tr`Key not known yet`}</div>
          </div>
          <div class="source-actions">
            <label class="check-row"><input type="checkbox" ${src.enabled ? "checked" : ""} ${local ? "" : "disabled"}
              onchange="setAppSourceEnabled(${jsArg(src.id)}, this.checked, this)"> <span>${tr`Show in Browse`}</span></label>
            ${!src.builtin && local ? `<button type="button" class="btn-secondary compact" onclick="removeAppSource(${jsArg(src.id)})">${tr`Remove`}</button>` : ""}
          </div>
        </div>`;
    }).join("");
  const readonly = document.getElementById("app-sources-readonly");
  const addForm = document.getElementById("app-sources-add");
  if (readonly) readonly.style.display = loaded && !local ? "" : "none";
  if (addForm) addForm.style.display = local ? "" : "none";
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

function openAppSourcesModal() {
  const modal = document.getElementById("app-sources-modal");
  if (!modal) return;
  renderAppSourcesList();
  modal.onclick = (e) => { if (e.target === modal) closeAppSourcesModal(); };
  openDialog("app-sources-modal");
  loadAppSources();  // fresh app counts; re-renders the list
}
window.openAppSourcesModal = openAppSourcesModal;

function closeAppSourcesModal() {
  closeDialog("app-sources-modal");
}
window.closeAppSourcesModal = closeAppSourcesModal;

async function setAppSourceEnabled(id, enabled, input) {
  try {
    await apiPost("/api/app-sources/enable", { id, enabled });
  } catch (e) {
    if (input) input.checked = !enabled;
    showToast(e.message, "error");
    return;
  }
  await loadAppSources();
  if (state.catalog.kind === "flat") {
    loadCatalog();  // "All sources" shows a different set now
    loadAppUpdates();
  }
}
window.setAppSourceEnabled = setAppSourceEnabled;

async function removeAppSource(id) {
  const src = (state.appSources.list || []).find(s => s.id === id);
  if (!src) return;
  if (!await confirmDialog(tr`Remove ${src.name}?`, tr`Its app list is deleted from the headset. Apps you installed from it stay installed, but they get no more updates.`,
    { yes: tr`Remove`, danger: true })) return;
  try {
    const res = await apiPost("/api/app-sources/remove", { id });
    const lost = (res.lost_updates || []).length;
    showToast(!lost ? tr`${src.name} removed.` : lost === 1 ? tr`${src.name} removed. 1 installed app from it no longer get updates.`
      : tr`${src.name} removed. ${lost} installed apps from it no longer get updates.`, "success");
  } catch (e) {
    showToast(e.message, "error");
    return;
  }
  await loadAppSources();
  if (state.catalog.kind === "flat") {
    loadCatalog();
    loadAppUpdates();  // its apps no longer get updates
  }
}
window.removeAppSource = removeAppSource;

// Check Repository: the headset downloads the repository's app list and checks its signature (nothing is
// kept), then asks before adding it. A new repository is shown in Browse and synced right away.
async function checkAppRepository() {
  const urlInput = document.getElementById("app-source-url");
  const fpInput = document.getElementById("app-source-fingerprint");
  const result = document.getElementById("app-source-result");
  const btn = document.getElementById("app-source-check");
  if (!urlInput || !fpInput || !result || !btn) return;
  const show = (text, isError) => {
    result.textContent = text;
    result.className = `source-result${isError ? " error" : ""}`;
    result.style.display = text ? "" : "none";
  };
  const url = urlInput.value.trim();
  if (!url) {
    show(tr`Enter the repository's address first.`, true);
    urlInput.focus();
    return;
  }
  btn.disabled = true;
  btn.textContent = tr`Checking...`;
  show(tr`Downloading the repository's app list and checking its signature...`, false);
  let info;
  try {
    info = await apiPost("/api/app-sources/probe", { url, fingerprint: fpInput.value.trim() });
  } catch (e) {
    show(e.message, true);
    return;
  } finally {
    btn.disabled = false;
    btn.textContent = tr`Check Repository`;
  }
  const signed = info.pinned ? tr`Its app list is signed with the key you entered.`
    : tr`Its app list is signed with the key ${groupedFingerprint(info.fingerprint)}; from now on FrameLoad accepts lists from it only with this key.`;
  const summary = `${tr`${info.name} lists ${Number(info.apps).toLocaleString(LOCALE)} apps; ${Number(info.compatible).toLocaleString(LOCALE)} of them can run on the Steam Frame.`} ${signed}`;
  show(summary, false);
  if (!await confirmDialog(tr`Add this repository?`, `${summary} ${REPOSITORY_WARNING}`, { yes: tr`Add repository`, danger: true })) return;
  let added;
  try {
    added = await apiPost("/api/app-sources/add", { url: info.url, fingerprint: info.fingerprint, name: info.name });
  } catch (e) {
    show(e.message, true);
    return;
  }
  urlInput.value = "";
  fpInput.value = "";
  show("", false);
  closeAppSourcesModal();
  state.catalog.source = added.source.id;
  rememberAppSource(state.catalog.source);
  state.catalog.category = "";
  await loadAppSources();
  updateCatalogHint();
  syncCatalog();
}
window.checkAppRepository = checkAppRepository;

async function loadCatalogCategories() {
  const select = document.getElementById("catalog-category-select");
  if (!select) return;
  const wanted = state.catalog.source;
  try {
    const data = await apiGet(`/api/catalog/categories?source=${encodeURIComponent(wanted)}`);
    if (wanted !== state.catalog.source) return;  // another source was picked meanwhile
    const current = state.catalog.category || "";
    select.innerHTML = `<option value="">${tr`All categories`}</option>` + (data.categories || []).map(c =>
      `<option value="${escapeHtml(c.name)}">${escapeHtml(c.name)} (${c.count})</option>`).join("");
    select.value = current;
  } catch (e) {
    console.error("Error loading categories:", e);
  }
}

// --- Progressive Infinite Catalog Loading ---
function buildGameCardHTML(game, installedPkgs) {
  const isFlat = game.kind === "flat";
  const isInstalled = game.is_installed || installedPkgs.has(game.package_name);
  const thumbUrl = game.thumbnail_url || `/api/thumbnail/${encodeURIComponent(game.package_name)}`;
  const version = game.version_name || (game.version_code ? "v" + game.version_code : "");
  const meta = game.downloads ? tr`${Number(game.downloads).toLocaleString(LOCALE)} downloads` : version;

  let action = `<button class="card-btn download" onclick="event.stopPropagation(); queueDownload(${jsArg(game.id)})">${isFlat ? tr`Install` : tr`Download`}</button>`;
  if (isInstalled && game.update_available) {
    action = `<button class="card-btn update" onclick="event.stopPropagation(); queueDownload(${jsArg(game.id)})">${tr`Update`}</button>`;
  } else if (isInstalled) {
    // An app installed from another source is opened here; it is updated from where it came from.
    const elsewhere = game.installed_source && game.source && game.installed_source !== game.source;
    const start = startAction((state.installed || []).find(g => g.package === game.package_name) || { package: game.package_name, is_vr: !isFlat });
    const tip = elsewhere ? tr`Installed from ${game.installed_source_name}` : start.title;
    action = `<button class="card-btn ${start.blocked ? "download" : "play"}" title="${escapeHtml(tip)}" onclick="event.stopPropagation(); ${start.press}">${escapeHtml(start.label)}</button>`;
  }
  const sourceBadge = isFlat && state.catalog.source === "all" && game.source_name
    ? `<span class="badge source">${escapeHtml(game.source_name)}</span>` : "";

  return `
    <div class="game-card${isFlat ? " app-card" : ""}" role="button" tabindex="0" aria-label="${escapeHtml(game.name)}" data-id="${escapeHtml(game.id)}" data-nav-key="title:${escapeHtml(game.id)}" draggable="false" onclick="openGameModal(${jsArg(game.id)}, 'catalog')">
      <div class="card-poster">
        <img src="${escapeHtml(thumbUrl)}" alt="" draggable="false" loading="lazy" decoding="async" data-fallback>
        <div class="badge-overlay">
          <span class="badge ${isFlat ? "flat" : "vr"}">${isFlat ? "2D" : "VR"}</span>
          ${isInstalled ? `<span class="badge installed">${tr`Installed`}</span>` : ""}
          ${sourceBadge}
        </div>
      </div>
      <div class="card-body">
        <div class="card-title" title="${escapeHtml(game.name)}">${escapeHtml(game.name)}</div>
        ${isFlat && game.summary ? `<div class="card-summary">${escapeHtml(game.summary)}</div>` : ""}
        <div class="card-meta">
          <span>${escapeHtml(tn(game.size_formatted))}</span>
          <span>${escapeHtml(meta)}</span>
        </div>
        <div class="card-actions">${action}</div>
      </div>
    </div>
  `;
}

async function catalogPage(page, perPage) {
  const params = new URLSearchParams({
    page: page,
    per_page: perPage,
    q: state.catalog.query,
    sort_by: state.catalog.sortBy,
    sort_order: state.catalog.sortOrder,
    kind: state.catalog.kind
  });
  if (state.catalog.kind === "flat") {
    params.set("source", state.catalog.source);
    if (state.catalog.category) params.set("category", state.catalog.category);
  }
  return apiGet(`/api/catalog?${params}`);
}

// What the list was asked for, and what its cards show of the library: the same again means nothing to draw.
function catalogChoice() {
  const { kind, query, sortBy, sortOrder, source, category } = state.catalog;
  return JSON.stringify(kind === "flat" ? [kind, query, sortBy, sortOrder, source, category || ""] : [kind, query, sortBy, sortOrder]);
}

function installedPackages() {
  return (state.installed || []).map(g => g.package).sort().join(" ");
}

// Back in Browse: the pages that were loaded stay, and are read again quietly for what was installed or synced since.
function openCatalogTab() {
  if (!state.catalog.items.length || state.catalog.choice !== catalogChoice()) loadCatalog();
  else refreshCatalog();
}

// The VR list says whether the mirror is on: it may have been turned off on another device.
function noteMirror(data) {
  if (typeof data.mirror_enabled !== "boolean") return;
  state.mirrorEnabled = data.mirror_enabled;
  updateCatalogHint();
}

async function refreshCatalog() {
  const { request, items } = state.catalog;
  const turn = state.catalog.turn = (state.catalog.turn || 0) + 1;
  const fresh = [];
  let data;
  try {
    for (let page = 1; fresh.length < items.length; page++) {
      data = await catalogPage(page, 100);
      if (request !== state.catalog.request || turn !== state.catalog.turn || items !== state.catalog.items) return;  // it has moved on
      fresh.push(...(data.items || []));
      if (page >= (data.total_pages || 1)) break;
    }
  } catch (e) {
    return;  // the pages on screen are still good
  }
  noteMirror(data);
  fresh.length = Math.min(fresh.length, items.length);
  state.catalog.items = fresh;
  state.catalog.page = Math.max(1, Math.ceil(fresh.length / 40));
  state.catalog.totalCount = data.total_count || 0;
  state.catalog.totalPages = Math.max(1, Math.ceil(state.catalog.totalCount / 40));
  state.catalog.hasMore = state.catalog.page < state.catalog.totalPages;
  state.catalog.lastSync = data.last_sync || "";
  if (state.catalog.drawnWith !== installedPackages() || JSON.stringify(fresh) !== JSON.stringify(items)) renderCatalogGrid();
}

// Resolves false when the page could not be loaded.
async function loadCatalog(page = 1, append = false) {
  const container = document.getElementById("catalog-grid");
  if (!container) return true;

  const request = append ? state.catalog.request || 0 : (state.catalog.request = (state.catalog.request || 0) + 1);
  if (!append) {
    state.catalog.opening = request;  // the next pages wait for the first one: answers can overtake each other
    clearTimeout(state.catalog.retry);
    state.catalog.retry = null;
    state.catalog.page = 1;
    state.catalog.items = [];
    state.catalog.hasMore = true;
    state.catalog.failed = false;
    state.catalog.choice = catalogChoice();
    showCatalogLoader("");
    container.innerHTML = `<div class="loading-state">${state.catalog.kind === "flat" ? tr`Loading apps...` : tr`Loading games...`}</div>`;
  }

  try {
    const data = await catalogPage(page, 40);
    if (request !== state.catalog.request) return true;  // the source or search changed meanwhile
    if (append && page !== state.catalog.page + 1) return true;  // it is here already

    noteMirror(data);
    const newItems = data.items || [];
    state.catalog.totalPages = data.total_pages || 1;
    state.catalog.totalCount = data.total_count || 0;
    if (append && data.page !== page) {  // the list got shorter: the server sent its last page, which is here already
      state.catalog.hasMore = false;
      return true;
    }
    state.catalog.page = data.page || 1;
    state.catalog.hasMore = state.catalog.page < state.catalog.totalPages;

    const installedPkgs = new Set((state.installed || []).map(g => g.package));

    if (append) {
      state.catalog.items = state.catalog.items.concat(newItems);
      if (newItems.length > 0) {
        container.insertAdjacentHTML("beforeend", catalogPageHTML(newItems, installedPkgs));
      }
    } else {
      state.catalog.items = newItems;
      state.catalog.lastSync = data.last_sync || "";
      if (newItems.length === 0) {
        container.innerHTML = `<div class="empty-state">${catalogEmptyMessage(data)}</div>`;
      } else {
        container.innerHTML = catalogPageHTML(newItems, installedPkgs);
      }
    }
    if (!append) {
      state.catalog.drawnWith = installedPackages();
      goOnAtTheEnd();
    }

    if (window.gamepadNav) window.gamepadNav.updateFocusables();
    return true;
  } catch (err) {
    if (request !== state.catalog.request) return true;
    if (!append) {
      state.catalog.failed = true;
      state.catalog.hasMore = false;
      container.innerHTML = `<div class="error-state">
        <p>${tr`Could not load the catalog. ${escapeHtml(err.message)}`}</p>
        <div class="empty-actions"><button type="button" class="btn-primary" onclick="loadCatalog()">${tr`Try Again`}</button></div>
      </div>`;
    }
    console.error("Error loading catalog:", err);
    return false;
  } finally {
    if (append) state.catalog.loadingMore = false;
    else if (request === state.catalog.opening) state.catalog.opening = null;
  }
}

// Below the list: "loading", "failed" (with a button to try again) or nothing.
function showCatalogLoader(what) {
  const loader = document.getElementById("catalog-infinite-loader");
  if (!loader) return;
  loader.style.display = what ? "flex" : "none";
  loader.querySelector(".spinner").style.display = what === "loading" ? "inline-block" : "none";
  document.getElementById("catalog-loader-text").textContent = what === "failed" ? tr`Could not load more.` : tr`Loading more titles...`;
  document.getElementById("catalog-loader-retry").style.display = what === "failed" ? "" : "none";
}

function catalogEmptyMessage(data) {
  if (state.catalog.kind !== "flat" && !state.mirrorEnabled) {
    return `<h3>${tr`The VR game mirror is off`}</h3>
      <p>${tr`VR games are listed here only after you turn the mirror on under System &gt; Mirror Manager. You can install games you already have from Install File, and 2D apps from the 2D Apps catalog.`}</p>
      <div class="empty-actions">
        <button type="button" class="btn-primary" onclick="browseFlatApps()">${tr`Browse 2D Apps`}</button>
        <button type="button" class="btn-secondary" onclick="goToTab('sideload')">${tr`Install File`}</button>
        <button type="button" class="btn-secondary" onclick="showMirrorManager()">${tr`Mirror Manager`}</button>
      </div>`;
  }
  const failed = state.catalog.syncError && state.catalog.syncError.choice === catalogSyncChoice()
    ? `<br>${tr`The last try did not work: ${escapeHtml(state.catalog.syncError.text)}`}` : "";
  if (state.catalog.kind !== "flat") {
    // Without a search, or with no titles in the mirror's list at all, there is nothing yet to search in.
    return state.catalog.query && state.mirrorGames !== 0 ? tr`No VR games match your search.`
      : tr`The list of VR games has not been downloaded yet. Press "Sync Catalog" to fetch it.` + failed;
  }
  if (!data.last_sync) {
    if (state.catalog.source === "all") {
      return tr`None of your app sources has been downloaded yet. Press "Sync Catalog" to fetch them, one after another.` + failed;
    }
    const src = currentAppSource();
    return (!src ? tr`The app catalog has not been downloaded yet. Press "Sync Catalog" to fetch it.`
      : src.size_hint ? tr`The ${escapeHtml(src.name)} catalog has not been downloaded yet. Press "Sync Catalog" to fetch it (about ${escapeHtml(src.size_hint)}).`
      : tr`The ${escapeHtml(src.name)} catalog has not been downloaded yet. Press "Sync Catalog" to fetch it.`) + failed;
  }
  return tr`No apps match your search.`;
}

// Which list "Sync Catalog" fetches right now.
function catalogSyncChoice() {
  return state.catalog.kind === "flat" ? state.catalog.source : state.catalog.kind;
}

async function loadMoreCatalog() {
  if (state.catalog.loadingMore || state.catalog.opening || !state.catalog.hasMore) return;
  clearTimeout(state.catalog.retry);
  state.catalog.retry = null;
  state.catalog.loadingMore = true;
  showCatalogLoader("loading");

  const nextPage = (state.catalog.page || 1) + 1;
  const loaded = await loadCatalog(nextPage, true);
  if (!loaded) {
    // Asked again after 2, 4, 8 ... seconds, or at once with the button.
    state.catalog.failures = (state.catalog.failures || 0) + 1;
    showCatalogLoader("failed");
    state.catalog.retry = setTimeout(() => {
      state.catalog.retry = null;
      if (catalogEndInView()) loadMoreCatalog();
    }, Math.min(60, 2 ** state.catalog.failures) * 1000);
    return;
  }
  state.catalog.failures = 0;
  showCatalogLoader("");
  goOnAtTheEnd();
}

// The observer only reports changes: when a short page leaves the end of the list in view, keep going. The new cards have
// their real height only after the next frame (content-visibility).
function goOnAtTheEnd() {
  requestAnimationFrame(() => requestAnimationFrame(() => { if (catalogEndInView()) loadMoreCatalog(); }));
}

function catalogEndInView() {
  const sentinel = document.getElementById("catalog-sentinel");
  return !!sentinel && state.activeTab === "catalog" && !document.hidden
    && sentinel.getBoundingClientRect().top < window.innerHeight + 350;
}

function initCatalogInfiniteScroll() {
  const sentinel = document.getElementById("catalog-sentinel");
  if (!sentinel) return;

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      entries.forEach(entry => {
        if (entry.isIntersecting && state.activeTab === "catalog" && !state.catalog.retry) loadMoreCatalog();
      });
    }, { rootMargin: "350px 0px" });
    observer.observe(sentinel);
  } else {
    // Without IntersectionObserver: check once per frame at most (reading the page height on every
    // scroll event forces a layout of the whole grid).
    let queued = false;
    window.addEventListener("scroll", () => {
      if (queued || state.activeTab !== "catalog") return;
      queued = true;
      requestAnimationFrame(() => {
        queued = false;
        const doc = document.documentElement;
        if (doc.scrollHeight - (window.scrollY + window.innerHeight) < 450 && !state.catalog.retry) loadMoreCatalog();
      });
    }, { passive: true });
  }
}

function renderCatalogGrid() {
  const container = document.getElementById("catalog-grid");
  if (!container) return;
  if (!state.catalog.items || state.catalog.items.length === 0) {
    container.innerHTML = `<div class="empty-state">${catalogEmptyMessage({ last_sync: state.catalog.lastSync })}</div>`;
    return;
  }
  const installedPkgs = new Set((state.installed || []).map(g => g.package));
  const pages = [];
  for (let i = 0; i < state.catalog.items.length; i += 40) {
    pages.push(catalogPageHTML(state.catalog.items.slice(i, i + 40), installedPkgs));
  }
  container.innerHTML = pages.join("");
  state.catalog.drawnWith = installedPackages();
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

// Each loaded page is a small grid of its own. Pages off screen are skipped whole by the browser
// (content-visibility), so scrolling stays smooth however many pages are loaded; one big grid of
// thousands of cards was laid out again as cards came into view.
function catalogPageHTML(items, installedPkgs) {
  return `<div class="catalog-page games-grid">${items.map(game => buildGameCardHTML(game, installedPkgs)).join("")}</div>`;
}

async function syncCatalog() {
  const btn = document.getElementById("sync-catalog-btn");
  const isFlat = state.catalog.kind === "flat";
  if (btn) { btn.classList.add("spinning"); btn.disabled = true; }
  const choice = catalogSyncChoice();
  state.catalog.syncError = null;
  const src = currentAppSource();
  showToast(!isFlat ? tr`Syncing the VR catalog from the mirror...`
    : state.catalog.source === "all" ? tr`Downloading the catalogs of all your app sources, one after another...`
    : !src ? tr`Downloading the app catalog...`
    : src.size_hint ? tr`Downloading the ${src.name} catalog (about ${src.size_hint})...` : tr`Downloading the ${src.name} catalog...`, "info");

  try {
    const data = await apiPost("/api/catalog/sync", isFlat ? { kind: "flat", source: state.catalog.source } : { kind: state.catalog.kind });
    showToast(isFlat ? (ts(data.message) || tr`${data.total_games} apps available.`) : tr`Catalog synced: ${data.total_games} games available.`, "success");
    if (isFlat) loadCatalogCategories();
    else await loadMirrorStatus();  // how many games the list has now
    loadCatalog(1, false);
  } catch (err) {
    const text = err.status === 200 && !err.data.message && !err.data.error
      ? tr`Could not download the catalog. Check the network connection.` : err.message;
    showToast(text, "error");
    state.catalog.syncError = { choice, text };
    if (choice === catalogSyncChoice() && !state.catalog.items.length && !state.catalog.failed) renderCatalogGrid();
  } finally {
    if (isFlat) loadAppSources();  // app counts and sync times in the source list
    if (btn) { btn.classList.remove("spinning"); btn.disabled = false; }
  }
}

// --- Download Queue Controls ---
async function queueDownload(gameId) {
  const game = (state.catalog.items || []).find(g => g.id === gameId)
    || (state.selectedGame && state.selectedGame.id === gameId ? state.selectedGame : null)
    || (state.alsoIn || []).find(g => g.id === gameId);  // "Install from <source>" on an app's page
  // An update goes where the game already is (the server knows); a new game goes where the player says.
  const installed = game && (state.installed || []).find(g => g.package === game.package_name);
  let deviceId;
  if (!installed) {
    deviceId = await chooseInstallDrive(game ? game.name : tr`this game`, game ? game.size_bytes : 0);
    if (deviceId === null) return;  // cancelled, or no drive has room
  }
  showToast(tr`Adding game to download queue...`, "info");
  try {
    await apiPost("/api/downloads/queue", deviceId ? { game_id: gameId, device_id: deviceId } : { game_id: gameId });
    showToast(tr`Download queued.`, "success");
    pollDownloadsOnce();
  } catch (err) {
    // A different signing key, or the same app already downloading from another source, is not a fault.
    showToast(err.message, err.status === 409 ? "warning" : "error");
  }
}

// Pause, cancel and the like on one download: done() after a yes; no() after a "no", which is not a fault here.
async function changeDownload(action, taskId, done, no) {
  try {
    await apiPost(`/api/downloads/${action}`, { task_id: taskId });
    done();
  } catch (err) {
    if (err.status === 200) no();
    else showToast(err.message, "error");
  }
  pollDownloadsOnce();
}

function cancelDownload(taskId) {
  return changeDownload("cancel", taskId, () => showToast(tr`Task cancelled`, "info"),
    () => showToast(tr`Too late to cancel: it is already being installed. You can uninstall it from the Library.`, "warning"));
}

function pauseDownload(taskId) {
  return changeDownload("pause", taskId, () => showToast(tr`Download paused.`, "info"), () => {});  // it is done: its card says so
}

function resumeDownload(taskId) {
  return changeDownload("resume", taskId, () => showToast(tr`Download resumed.`, "info"),
    () => showToast(tr`This app is already being downloaded.`, "info"));
}

function removeDownload(taskId) {
  return changeDownload("remove", taskId, () => {}, () => {});  // gone already: the list shows it
}

async function clearCompletedDownloads() {
  try {
    const data = await apiPost("/api/downloads/clear");
    showToast(data.cleared === 1 ? tr`Cleared 1 finished download.` : tr`Cleared ${data.cleared || 0} finished downloads.`, "info");
  } catch (err) {
    showToast(err.message, "error");
  }
  pollDownloadsOnce();
}

function toggleActiveDownloadPause() {
  const active = state.downloads.find(t => t.status === "downloading" || t.status === "paused");
  if (!active) return;
  if (active.status === "downloading") {
    pauseDownload(active.id);
  } else if (active.status === "paused") {
    resumeDownload(active.id);
  }
}

let downloadsPoll = null;
const ACTIVE_DOWNLOAD = ["queued", "downloading", "decompressing", "installing"];

// Progress moves every 1.2 s while something is downloading or porting. Otherwise this only finds links, porting jobs
// and downloads that were started elsewhere.
function downloadsPace() {
  const active = state.activity.port || state.downloads.some(t => ACTIVE_DOWNLOAD.includes(t.status));
  return active ? pace(1.2, 1.2, 5) : pace(4, 5, 15);
}

function pollDownloadsOnce() {
  if (downloadsPoll) runPoll(downloadsPoll);
}

let seenDownloads = null;  // the state of every download at the last look; null before the first one

async function pollDownloads() {
  const data = await apiPoll("/api/downloads");
  state.downloads = data.tasks || [];
  noteDownloadActivity();
  renderDownloadsBadge();
  notePortingJob(data.porting_job);
  renderDownloadsDrawer();
  renderDownloadsTab();
  offerPendingLink(data.pending_links || []);

  // What was finished before the page opened is no news.
  const before = seenDownloads;
  seenDownloads = new Map(state.downloads.map(t => [t.id, t.status]));
  const finished = before ? state.downloads.filter(t => t.status === "completed" && before.get(t.id) !== "completed") : [];
  if (!finished.length) return;
  finished.forEach(t => showToast(tr`${t.game.name} is installed.`, "success"));
  loadInstalled();
  loadSteamStatus();
  if (state.catalog.kind === "flat") loadAppUpdates();
}

function renderDownloadsDrawer() {
  const drawer = document.getElementById("downloads-drawer");
  if (!drawer) return;

  const activeTask = state.downloads.find(t => 
    t.status === "downloading" || t.status === "decompressing" || t.status === "installing" || t.status === "paused"
  ) || state.downloads.find(t => t.status === "waiting") || state.downloads.find(t => t.status === "waiting_for_game");

  if (!activeTask) {
    drawer.classList.remove("visible");
    return;
  }

  drawer.classList.add("visible");
  const titleEl = document.getElementById("drawer-title");
  const statusEl = document.getElementById("drawer-status");
  const progressEl = document.getElementById("drawer-progress");
  const pauseBtn = document.getElementById("drawer-pause-btn");

  if (titleEl) titleEl.textContent = activeTask.game.name;

  if (progressEl) {
    progressEl.className = "progress-fill";
    if (activeTask.status === "decompressing") progressEl.classList.add("extracting");
    else if (activeTask.status === "installing") progressEl.classList.add("installing");
    else if (activeTask.status === "completed") progressEl.classList.add("completed");
    progressEl.style.width = `${activeTask.status === 'completed' ? 100 : activeTask.progress_percent}%`;
  }

  if (statusEl) {
    if (activeTask.status === "decompressing") {
      statusEl.textContent = tr`EXTRACTING • ${ts(activeTask.status_detail) || tn(`${activeTask.progress_percent}%`)}`;
    } else if (activeTask.status === "installing") {
      statusEl.textContent = tr`INSTALLING • ${ts(activeTask.status_detail) || tr`Setting up Lepton container...`}`;
    } else if (activeTask.status === "paused") {
      statusEl.textContent = tr`PAUSED • ${activeTask.downloaded_formatted} / ${activeTask.total_formatted}`;
    } else if (activeTask.status === "waiting_for_game") {
      statusEl.textContent = tr`READY • ${ts(activeTask.status_detail)}`;
    } else if (activeTask.status === "waiting" || activeTask.retries) {
      statusEl.textContent = tr`INTERRUPTED • ${ts(activeTask.status_detail)}`;
    } else {
      statusEl.textContent = activeTask.eta_seconds
        ? tr`DOWNLOADING • ${activeTask.speed_formatted} • ${activeTask.downloaded_formatted} / ${activeTask.total_formatted} • ${formatDuration(activeTask.eta_seconds)} left`
        : tr`DOWNLOADING • ${activeTask.speed_formatted} • ${activeTask.downloaded_formatted} / ${activeTask.total_formatted}`;
    }
  }

  if (pauseBtn) {
    if (activeTask.status === "downloading" || activeTask.status === "waiting") {
      pauseBtn.style.display = "inline-flex";
      pauseBtn.textContent = tr`Pause`;
      pauseBtn.onclick = () => pauseDownload(activeTask.id);
    } else if (activeTask.status === "paused") {
      pauseBtn.style.display = "inline-flex";
      pauseBtn.textContent = tr`Resume`;
      pauseBtn.onclick = () => resumeDownload(activeTask.id);
    } else {
      pauseBtn.style.display = "none";
    }
  }
}

function formatDuration(seconds) {
  const sec = Math.max(0, Math.round(Number(seconds) || 0));
  const [h, m, s] = [tr`h`, tr`m`, tr`s`];  // the units alone: "{0}s" in the list would fit any word that ends with an s (ts)
  if (sec < 60) return `${sec}${s}`;
  if (sec < 3600) return `${Math.floor(sec / 60)}${m} ${String(sec % 60).padStart(2, "0")}${s}`;
  return `${Math.floor(sec / 3600)}${h} ${String(Math.floor((sec % 3600) / 60)).padStart(2, "0")}${m}`;
}

function downloadState(t) {
  const percent = t.status === "completed" ? 100 : Math.max(0, Math.min(100, Number(t.progress_percent) || 0));
  switch (t.status) {
    case "waiting":  // the server or the network is away; the downloader tries again by itself
      return { label: tr`Interrupted`, fill: "", percent, detail: tr`${t.downloaded_formatted} of ${t.total_formatted} · ${ts(t.status_detail)}` };
    case "waiting_for_game":  // it is running; the install starts by itself once it is closed
      return { label: tr`Ready`, fill: "completed", percent: 100, detail: ts(t.status_detail) };
    case "downloading":
      if (t.retries) return { label: tr`Downloading`, fill: "", percent, detail: ts(t.status_detail) };
      return { label: tr`Downloading`, fill: "", percent,
        detail: t.eta_seconds ? tr`${t.downloaded_formatted} of ${t.total_formatted} · ${t.speed_formatted} · ${formatDuration(t.eta_seconds)} left`
          : tr`${t.downloaded_formatted} of ${t.total_formatted} · ${t.speed_formatted}` };
    case "decompressing":
      return { label: tr`Unpacking`, fill: "extracting", percent, detail: ts(t.status_detail) || tn(`${percent}%`) };
    case "installing":
      return { label: tr`Installing`, fill: "installing", percent, detail: ts(t.status_detail) || tr`Setting up the game` };
    case "completed":
      return { label: tr`Installed`, fill: "completed", percent, detail: tr`Ready to play` };
    case "paused":
      return { label: tr`Paused`, fill: "", percent,  // or why FrameLoad paused it at its start
        detail: /^FrameLoad /.test(t.status_detail) ? ts(t.status_detail) : tr`${t.downloaded_formatted} of ${t.total_formatted}` };
    case "error":
      return { label: tr`Failed`, fill: "error", percent, detail: ts(t.error_message) || tr`The download failed` };
    case "ready_to_install":
      return { label: tr`Downloaded`, fill: "completed", percent: 100, detail: tr`Not installed: automatic installs are switched off in config.json` };
    case "queued":
      return { label: tr`Waiting`, fill: "", percent, detail: tr`Starts when the current download is done` };
    case "canceled":
      return { label: tr`Canceled`, fill: "", percent, detail: ts(t.status_detail) };
    default:
      return { label: t.status ? t.status.charAt(0).toUpperCase() + t.status.slice(1) : "", fill: "", percent, detail: ts(t.status_detail) };
  }
}

function downloadActions(t) {
  const id = jsArg(t.id);
  if (t.status === "downloading") {
    return `<button class="btn-secondary compact" onclick="pauseDownload(${id})">${tr`Pause`}</button>
            <button class="btn-secondary compact" onclick="cancelDownload(${id})">${tr`Cancel`}</button>`;
  }
  if (t.status === "waiting") {
    return `<button class="btn-primary compact" onclick="resumeDownload(${id})">${tr`Try Now`}</button>
            <button class="btn-secondary compact" onclick="pauseDownload(${id})">${tr`Pause`}</button>
            <button class="btn-secondary compact" onclick="cancelDownload(${id})">${tr`Cancel`}</button>`;
  }
  if (t.status === "installing") return "";  // an install that has begun is always finished
  if (t.status === "paused") {
    return `<button class="btn-primary compact" onclick="resumeDownload(${id})">${tr`Resume`}</button>
            <button class="btn-secondary compact" onclick="cancelDownload(${id})">${tr`Cancel`}</button>`;
  }
  if (t.status === "completed") {
    const pkg = (t.game && t.game.package_name) || "";
    const start = startAction((state.installed || []).find(g => g.package === pkg) || { package: pkg, is_vr: t.game.kind !== "flat" });
    return `${pkg ? `<button class="btn-${start.blocked ? "secondary" : "primary"} compact" onclick="${start.press}">${escapeHtml(start.label)}</button>` : ""}
            <button class="btn-secondary compact" onclick="removeDownload(${id})">${tr`Dismiss`}</button>`;
  }
  if (t.status === "error") {
    return `<button class="btn-primary compact" onclick="resumeDownload(${id})">${tr`Retry`}</button>
            <button class="btn-secondary compact" onclick="removeDownload(${id})">${tr`Dismiss`}</button>`;
  }
  return `<button class="btn-secondary compact" onclick="cancelDownload(${id})">${tr`Cancel`}</button>`;
}

// Cards are updated in place: rebuilding the list on every poll (1.2 s) reloaded each cover and
// could swallow a click that landed while the button was being replaced.
function renderDownloadsTab() {
  const container = document.getElementById("downloads-list");
  if (!container) return;

  if (state.downloads.length === 0) {
    if (container.dataset.empty !== "1") {
      container.dataset.empty = "1";
      container.innerHTML = `
        <div class="empty-state">
          <h3>${tr`Nothing is downloading`}</h3>
          <p>${tr`Games and apps you install from Browse show their progress here.`}</p>
          <div class="empty-actions"><button class="btn-primary" onclick="goToTab('catalog')">${tr`Browse Apps`}</button></div>
        </div>`;
      if (window.gamepadNav) window.gamepadNav.updateFocusables();
    }
    return;
  }
  if (container.dataset.empty === "1") {
    container.innerHTML = "";
    delete container.dataset.empty;
  }

  let changed = false;
  const keep = new Set();
  state.downloads.forEach((t, index) => {
    keep.add(t.id);
    let card = Array.from(container.children).find(c => c.dataset.id === t.id);
    if (!card) {
      const pkg = (t.game && t.game.package_name) || "";
      const owned = pkg && (state.installed || []).find(g => g.package === pkg);
      const thumb = owned ? artUrl(owned, "icon") : (t.game && t.game.thumbnail_url) || (pkg ? `/api/thumbnail/${encodeURIComponent(pkg)}` : "");
      card = document.createElement("div");
      card.className = "download-item-card";
      card.dataset.id = t.id;
      card.dataset.navKey = `download:${t.id}`;
      card.innerHTML = `
        <img class="download-thumb" src="${escapeHtml(thumb || "/static/assets/fallback_cover.svg")}" alt="" draggable="false"
             data-fallback>
        <div class="download-body">
          <div class="download-head">
            <h3 class="download-title"></h3>
            <span class="download-state"></span>
          </div>
          <p class="download-detail"></p>
          <div class="progress-track"><div class="progress-fill"></div></div>
        </div>
        <div class="download-actions"></div>`;
      changed = true;
    }
    if (container.children[index] !== card) {
      container.insertBefore(card, container.children[index] || null);
    }
    const st = downloadState(t);
    card.querySelector(".download-title").textContent = (t.game && t.game.name) || t.id;
    const badge = card.querySelector(".download-state");
    badge.textContent = st.label;
    badge.className = `download-state ${t.status}`;
    card.querySelector(".download-detail").textContent = st.detail;
    const fill = card.querySelector(".progress-fill");
    fill.className = `progress-fill ${st.fill}`;
    fill.style.width = `${st.percent}%`;
    if (card.dataset.status !== t.status) {  // the buttons change only with the state
      card.dataset.status = t.status;
      card.querySelector(".download-actions").innerHTML = downloadActions(t);
      changed = true;
    }
  });
  Array.from(container.children).forEach(card => {
    if (!keep.has(card.dataset.id)) { card.remove(); changed = true; }
  });
  if (changed && window.gamepadNav) window.gamepadNav.updateFocusables();
}

// --- Installed Library API ---
async function loadInstalled() {
  if (!document.getElementById("library-view")) return;
  try {
    showLibrary((await apiGet("/api/installed")).games, true);
  } catch (err) {
    libraryNotLoaded(err);
  }
}

function showLibrary(games, redraw) {
  state.installed = Array.isArray(games) ? games : [];
  state.installedLoaded = true;  // from now on "no game is running" can be told (noteSessionAlerts)
  if (redraw || state.libraryDrawn !== librarySignature()) renderInstalledGrid();
  // Something was updated, installed or uninstalled: its Update button and the banner's count go or come.
  const versions = state.installed.map(g => `${g.package} ${g.version_code}`).sort().join();
  if (state.updates.app && versions !== state.libraryVersions) checkForUpdates(false);
  if (state.firstSteps.poll && (redraw || versions !== state.libraryVersions)) runPoll(state.firstSteps.poll);
  state.libraryVersions = versions;
  renderStopChip();
  offerPlayOverlay();
  if (state.installed.some(artworkWaits)) setTimeout(composePendingArtwork, 500);
}

// What the library's cards show of the games. The poll draws them again only when this changed.
function librarySignature() {
  return JSON.stringify(state.installed.map(g => [g.package, g.title, g.version_name, g.version_code, g.is_running, g.is_vr, g.compat,
    g.port_failed, g.port_error, g.community, g.device_id, g.device_name, g.apk_size, g.thumbnail_url, g.last_session]));
}

// The library could not be read. The last good one stays on the page; without one, the page says what happened.
function libraryNotLoaded(err) {
  console.error("Error loading installed library:", err);
  if (state.installedLoaded) {
    if (!err.offline) showToast(tr`Your library could not be read again: ${err.message}`, "warning");
    return;
  }
  state.libraryDrawn = null;
  document.getElementById("library-view").innerHTML = `
      <div class="error-state" style="padding:40px; text-align:center;">
        <p style="margin-bottom:12px; font-weight:600;">${tr`Your library could not be loaded. ${escapeHtml(err.message)}`}</p>
        <button class="btn-primary compact" onclick="loadInstalled()">${tr`Try Again`}</button>
      </div>
    `;
}

// Global window bindings
window.pauseDownload = pauseDownload;
window.resumeDownload = resumeDownload;
window.removeDownload = removeDownload;
window.clearCompletedDownloads = clearCompletedDownloads;
window.toggleActiveDownloadPause = toggleActiveDownloadPause;
window.cancelDownload = cancelDownload;
window.loadCatalog = loadCatalog;
window.loadMoreCatalog = loadMoreCatalog;
window.loadInstalled = loadInstalled;

const LIBRARY_LOADING = `<div class="loading-state">${tr`Loading your library...`}</div>`;

function renderInstalledGrid() {
  const view = document.getElementById("library-view");
  if (!view) return;
  if (!state.installedLoaded) {  // not known yet, which is not the same as empty
    if (!view.querySelector(".error-state")) view.innerHTML = LIBRARY_LOADING;
    return;
  }
  state.libraryDrawn = librarySignature();

  const count = document.getElementById("library-count");
  if (count) {
    count.textContent = state.installed.length;
    count.style.display = state.installed.length ? "" : "none";
  }

  const words = (state.libraryQuery || "").toLowerCase().split(/\s+/).filter(Boolean);
  const games = state.installed.filter(game => {
    const text = `${game.title || ""} ${game.package || ""}`.toLowerCase();
    return words.every(word => text.includes(word));
  });
  sortLibrary(games);
  const ctx = Object.assign(skinContext(), { games, query: state.libraryQuery || "", recent: recentGames(words.length ? [] : state.installed) });
  const skin = SKIN_VIEWS[currentSkin()];

  if (state.installed.length === 0) {
    const nothing = skin && skin.empty ? skin.empty(ctx) : `
      <div class="empty-state">
        <h3>${tr`Your library is empty`}</h3>
        <p>${tr`Install something from Browse, or a file you already have. Everything you install appears here and in your Steam library.`}</p>
        <div class="empty-actions">
          <button class="btn-primary" onclick="goToTab('catalog')">${tr`Browse Apps`}</button>
          <button class="btn-secondary" onclick="goToTab('sideload')">${tr`Install a File`}</button>
        </div>
      </div>`;
    const { data, asking } = state.firstSteps;  // the checklist above says what to do, or whether it is there is not known yet
    view.innerHTML = data && !data.finished ? "" : asking ? LIBRARY_LOADING : nothing;
  } else if (games.length === 0) {
    view.innerHTML = skin && skin.noMatch ? skin.noMatch(ctx) : `
      <div class="empty-state">
        <h3>${tr`Nothing in your library matches &ldquo;${escapeHtml(state.libraryQuery)}&rdquo;`}</h3>
        <div class="empty-actions">
          <button class="btn-secondary" onclick="clearLibrarySearch()">${tr`Clear Search`}</button>
          <button class="btn-primary" onclick="searchCatalogInstead()">${tr`Search Browse Instead`}</button>
        </div>
      </div>`;
  } else if (skin && skin.library) {
    skin.library(ctx);
  } else {
    defaultLibraryView(ctx);
  }
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

// The neon look's library (also used by any look that does not draw its own): a Recently Played
// shelf and a grid of cards.
function defaultLibraryView(ctx) {
  ctx.root.innerHTML = `
    ${ctx.recent.length ? `
      <section class="library-recent" aria-label="${tr`Recently played`}">
        <h2 class="section-title">${tr`Recently Played`}</h2>
        <div class="recent-grid">${ctx.recent.map(recentCardHtml).join("")}</div>
        <h2 class="section-title">${tr`All Games`}</h2>
      </section>` : ""}
    <div id="library-grid" class="games-grid">${ctx.games.map(libraryCardHtml).join("")}</div>`;
}

function libraryCardHtml(game) {
  const pkg = jsArg(game.package);
  const level = (game.compat && game.compat.level) || "";
  const needsAttention = level === "needs_port" || level === "blocked";
  const updateInfo = libraryUpdateFor(game);
  return `
    <div class="game-card" role="button" tabindex="0" aria-label="${escapeHtml(game.title)}" data-package="${escapeHtml(game.package)}" data-nav-key="tile:${escapeHtml(game.package)}" draggable="false" onclick="openGameModal(${pkg}, 'installed')">
      <div class="card-poster">
        <img src="${escapeHtml(libraryArt(game))}" alt="" draggable="false" decoding="async" data-fallback>
        <div class="badge-overlay">
          <span class="badge ${game.is_vr ? 'vr' : 'flat'}">${game.is_vr ? 'VR' : '2D'}</span>
          ${game.is_external ? `<span class="badge badge-external" title="${tr`Installed on a microSD card or USB drive`}">${tr`External`}</span>` : ''}
          ${game.is_running ? `<span class="badge installed">${tr`Running`}</span>` : ''}
          ${updateInfo ? `<span class="badge update" title="${tr`New update available on mirror`}">${tr`Update Available`}</span>` : ''}
          ${needsAttention ? `<span class="badge compat-${escapeHtml(level)}" title="${escapeHtml(ts(game.compat.label))}">${level === "blocked" ? tr`Cannot run` : tr`Needs porting`}</span>` : ''}
          ${!needsAttention && communityStatus(game) ? `<span class="badge community-${escapeHtml(game.community.status)}" title="${escapeHtml(communityStatus(game).note)}">${escapeHtml(communityStatus(game).label)}</span>` : ''}
        </div>
      </div>
      <div class="card-body">
        <div class="card-title" title="${escapeHtml(game.title)}">${escapeHtml(game.title)}</div>
        <div class="card-meta">
          <span>${game.is_external ? tr`External` : tr`Internal`}</span>
          <span>${escapeHtml(playedLabel(game))}</span>
        </div>
        <div class="card-actions${libraryUpdateButton(game) ? " has-update" : ""}">
          ${libraryPrimaryButton(game)}
          <button class="card-btn download" onclick="event.stopPropagation(); openSettingsModal(${pkg})">${tr`Settings`}</button>
          ${libraryUpdateButton(game)}
        </div>
      </div>
    </div>`;
}

function recentCardHtml(game) {
  const art = libraryArt(game);
  const total = formatPlaytime(game.playtime_seconds);
  return `
    <div class="recent-card" role="button" tabindex="0" aria-label="${escapeHtml(game.title)}" data-nav-key="recent:${escapeHtml(game.package)}" draggable="false" onclick="openGameModal(${jsArg(game.package)}, 'installed')">
      <div class="recent-backdrop" style="background-image:${escapeHtml(cssUrl(art))}"></div>
      <img class="recent-cover" src="${escapeHtml(art)}" alt="" draggable="false" decoding="async" data-fallback>
      <div class="recent-info">
        <div class="recent-title" title="${escapeHtml(game.title)}">${escapeHtml(game.title)}</div>
        <div class="recent-meta">${escapeHtml(playedLabel(game))}${total ? ` · ${escapeHtml(total)}` : ""}</div>
        <div class="recent-actions">${showButtonHtml(game, "card-btn play", { short: true })}${libraryPrimaryButton(game)}${libraryUpdateButton(game)}</div>
      </div>
    </div>`;
}

// The last games played, the running one first.
function recentGames(games, n = 3) {
  return games.filter(g => g.last_played || g.is_running)
    .sort((a, b) => (b.is_running - a.is_running) || (b.last_played - a.last_played))
    .slice(0, n);
}

function libraryUpdateFor(game) {
  return (state.updates && Array.isArray(state.updates.games))
    ? state.updates.games.find(u => u.package === game.package) : null;
}

// What the Update button says about the update ("" without one): the new version and its size.
function libraryUpdateTitle(game) {
  const u = libraryUpdateFor(game);
  if (!u) return "";
  const [version, size] = [u.new_version, u.size_formatted];
  const what = version ? (size ? tr`Update to ${version} (${size}).` : tr`Update to ${version}.`)
    : size ? tr`Update to the newest version (${size}).` : tr`Update to the newest version.`;
  return `${what} ${tr`Saves are kept. Play starts the version you have.`}`;
}

// Update beside Play, never instead of it: the player decides whether to play the version they have first.
// Nothing while the game runs (an update replaces its APK).
function libraryUpdateButton(game, cls = "card-btn update", inner = tr`Update`) {
  if (!libraryUpdateFor(game) || game.is_running) return "";
  return `<button type="button" class="${cls}" title="${escapeHtml(libraryUpdateTitle(game))}" onclick="event.stopPropagation(); updateGame(${jsArg(game.package)})">${inner}</button>`;
}

// What starts a game that does not run: the one rule for the cards of every look and for the game's page. `press` is the
// code for an onclick. A game that cannot run on the Steam Frame gets no Play but "Why?" (blocked: true), which opens its
// page, where the reason stands; the page itself then has no button to start it.
function startAction(game) {
  const pkg = jsArg(game.package);
  const level = (game.compat && game.compat.level) || "";
  if (level === "blocked") {
    return { blocked: true, label: tr`Why?`, icon: "why", title: tr`Why it cannot run on the Steam Frame`, press: `openGameModal(${pkg}, 'installed')` };
  }
  if (level === "needs_port" && game.kind === "quest") {
    return game.port_failed ? { label: tr`Port Again`, icon: "port", title: tr`Tries again to port the game for the Steam Frame`, press: `portGame(${pkg})` }
      : { label: tr`Port & Play`, icon: "port", title: tr`Ports the game for the Steam Frame, then starts it`, press: `launchGame(${pkg})` };
  }
  return { label: game.is_vr ? tr`Play` : tr`Open`, icon: "play", title: "", press: `launchGame(${pkg})` };
}

// The one button a game's card leads with: Stop while it runs, otherwise what starts it.
function libraryPrimaryButton(game) {
  if (game.is_running) {
    return `<button class="card-btn stop" onclick="event.stopPropagation(); stopGame(${jsArg(game.package)})">${tr`Stop`}</button>`;
  }
  const start = startAction(game);
  return `<button class="card-btn ${start.blocked ? "download" : "play"}" title="${escapeHtml(start.title)}" onclick="event.stopPropagation(); ${start.press}">${escapeHtml(start.label)}</button>`;
}

function timeAgo(epochSeconds) {
  const seconds = Math.max(0, Date.now() / 1000 - epochSeconds);
  if (seconds < 90) return tr`just now`;
  if (seconds < 3600) return tr`${Math.round(seconds / 60)} minutes ago`;
  if (seconds < 86400) {
    const hours = Math.round(seconds / 3600);
    return hours === 1 ? tr`an hour ago` : tr`${hours} hours ago`;
  }
  const days = Math.floor(seconds / 86400);
  if (days === 1) return tr`yesterday`;
  if (days < 7) return tr`${days} days ago`;
  return new Date(epochSeconds * 1000).toLocaleDateString(LOCALE);
}

function formatPlaytime(seconds) {
  const s = Number(seconds) || 0;
  if (s < 60) return "";
  if (s < 3600) return tr`${Math.round(s / 60)} min played`;
  return tr`${(s / 3600).toFixed(s < 36000 ? 1 : 0)} h played`;
}

function playedLabel(game) {
  if (game.is_running) return tr`Playing now`;
  return game.last_played ? tr`Played ${timeAgo(game.last_played)}` : tr`Not played yet`;
}

// "VR · Played 2 hours ago" on a small tile: one text, so that a language with longer words can say it shorter.
function playedAfter(what, game) {
  return game.is_running || !game.last_played ? `${what} · ${playedLabel(game)}` : tr`${what} · Played ${timeAgo(game.last_played)}`;
}

state.librarySort = (() => {
  try { return localStorage.getItem("frameload.librarySort") || "recent"; } catch (e) { return "recent"; }
})();

function setLibrarySort(value) {
  state.librarySort = value;
  try { localStorage.setItem("frameload.librarySort", value); } catch (e) { /* private window */ }
  renderInstalledGrid();
}
window.setLibrarySort = setLibrarySort;

function sortLibrary(games) {
  const byName = (a, b) => (a.title || a.package).localeCompare(b.title || b.package, undefined, { sensitivity: "base" });
  const order = {
    recent: (a, b) => (b.is_running - a.is_running) || ((b.last_played || 0) - (a.last_played || 0)) || byName(a, b),
    name: byName,
    installed: (a, b) => ((b.installed_time || 0) - (a.installed_time || 0)) || byName(a, b),
    size: (a, b) => ((b.apk_size || 0) - (a.apk_size || 0)) || byName(a, b),
  }[state.librarySort] || byName;
  const select = document.getElementById("library-sort");
  if (select && select.value !== state.librarySort) select.value = state.librarySort;
  return games.sort(order);
}


async function launchGame(pkg) {
  const game = (state.installed || []).find(g => g.package === pkg);
  const name = game ? game.title : pkg;
  state.launchingUntil = Date.now() + 60000;  // no "What happened" dialog over a game that is starting
  const modal = document.getElementById("game-modal");
  if (modal && modal.classList.contains("open")) closeModal();
  openPlayOverlay(pkg, { launching: true });
  try {
    const data = await apiPost("/api/installed/launch", { package: pkg }).catch(answerOf);
    const port = data.porting;
    if (port && (port.started || port.needed || port.reason === "failed")) closePlayOverlay();
    if (port && port.started) {
      // Built for Meta's runtime: it is ported first and started as soon as that is done.
      state.porting.jobId = port.job.id;
      state.porting.launchAfter = pkg;
      openPortingModal();
      showToast(port.reason === "setting_up"
        ? tr`${name} has to be ported first. Getting the porting tools (one time), then porting and starting it...`
        : tr`${name} has to be ported first. Porting it now, then starting it...`, "info");
    } else if (port && port.reason === "failed") {
      showToast(port.error ? tr`${name} could not be ported: ${ts(port.error)}. Open the game and press Port Again to retry.`
        : tr`${name} could not be ported: see its launch log. Open the game and press Port Again to retry.`, "error");
    } else if (port && port.needed) {
      showToast(tr`${name} needs porting before it can start. Open the game and press Port & Play.`, "warning");
    } else if (data.success) {
      // A VR game appears when it shows its first picture; until then (or if Steam's menu stays
      // over it) it can only be heard, and Resume (Show) brings it to the front.
      const direct = !data.launched_via_steam && data.in_steam_library === false;
      if (state.play.pkg === pkg && state.play.launch) state.play.launch.direct = direct;
      if (playOverlayOpen()) renderPlayOverlay();
      else showToast(direct ? tr`Starting directly: Steam has not loaded this game yet. Use Stop in FrameLoad to close it.` : tr`Starting ${name}...`, "success");
      loadInstalled();
      [4000, 12000, 25000].forEach(delay => setTimeout(refreshRunningGames, delay));
    } else if (!playOverlayFailed(pkg, ts(data.error) || tr`FrameLoad could not start it.`)) {
      showToast(ts(data.error) || tr`Failed to launch game`, "error");
    }
  } catch (err) {
    if (!playOverlayFailed(pkg, err.message)) showToast(tr`Error: ${err.message}`, "error");
  }
}

// A game FrameLoad started itself has no "exit" in Steam, so the dashboard always offers Stop. A
// running VR game also gets Show: it can play behind Steam's menu and this window (see showGame).
function renderStopChip() {
  const running = (state.installed || []).filter(g => g.is_running);
  const chip = document.getElementById("header-stop-game");
  if (chip) {
    chip.style.display = running.length ? "" : "none";
    chip.textContent = running.length === 1 ? tr`Stop ${running[0].title}` : tr`Stop ${running.length} Games`;
  }
  // The running game's screen has Resume; the header offers it back while that screen is closed.
  const playing = document.getElementById("header-now-playing");
  const screenOpen = playOverlayOpen();
  if (playing) {
    playing.style.display = running.length && !screenOpen ? "" : "none";
    playing.innerHTML = `${icon("play")}${running.length === 1 ? escapeHtml(running[0].title) : tr`${running.length} Games Running`}`;
  }
  if (window.gamepadNav) window.gamepadNav.updateFocusables();  // Stop may have been what was pressed
}

const MENU_LEFT_OPEN = tr`Steam's menu could not be closed from here. Press the Steam button on your controller.`;

// Show <game>: a VR game draws behind SteamVR's dashboard, where this window lives, until the
// dashboard is closed. The server closes it through Steam's own interface, as Steam's Resume does.
// When that fails, or Show is pressed again soon after it worked (the game stayed hidden), closing
// FrameLoad's own window is offered: the game keeps running and FrameLoad opens again from Steam.
state.showWorked = {};
async function showGame(pkg) {
  const game = (state.installed || []).find(g => g.package === pkg);
  const name = game ? game.title : pkg;
  const again = Date.now() - (state.showWorked[pkg] || 0) < 120000;
  let res;
  try {
    res = await apiPost("/api/installed/show-game", { package: pkg }).catch(answerOf);
  } catch (e) {
    showToast(MENU_LEFT_OPEN, "error");
    return;
  }
  if (res.running === false) {
    showToast(ts(res.error) || tr`${name} is not running.`, "warning");
    refreshRunningGames();
    return;
  }
  if (res.success && !again) {
    state.showWorked[pkg] = Date.now();
    showToast(tr`${name} is in front now. Still only hear it? Press Show again.`, "success");
    return;
  }
  if (!res.window_open) {
    showToast(ts(res.error) || MENU_LEFT_OPEN, "error");
    return;
  }
  const why = res.success ? tr`Steam's menu closed, but ${name} still did not come to the front.` : (ts(res.error) || MENU_LEFT_OPEN);
  const close = await confirmDialog(tr`Close FrameLoad's Window?`,
    `${why} ${tr`Closing FrameLoad's window leaves ${name} alone in front. The game keeps running; open FrameLoad again from your Steam library to stop it.`}`,
    { yes: tr`Close Window`, no: tr`Keep Open` });
  if (!close) return;
  try {
    await apiPost("/api/window/close");
  } catch (e) {
    showToast(e.message, "error");
  }
}

window.showGame = showGame;

// The button a running VR game gets next to Stop on its card, page or a look's "playing now" area.
function showButtonHtml(game, cls, opts = {}) {
  if (!game.is_running || !game.is_vr) return "";
  const label = opts.short ? tr`Show` : tr`Show ${escapeHtml(game.title)}`;
  return `<button type="button" class="${cls}" title="${tr`Close Steam's menu so ${escapeHtml(game.title)} is in front`}"${opts.short ? ` aria-label="${tr`Show ${escapeHtml(game.title)}`}"` : ""} onclick="event.stopPropagation(); showGame(${jsArg(game.package)})">${opts.icon || ""}${label}</button>`;
}

let libraryPoll = null;

function refreshRunningGames() {
  return libraryPoll ? runPoll(libraryPoll) : loadInstalled();
}

// The library again, for what changed outside this page: games started or stopped from Steam, installs, ports.
async function readLibraryAgain() {
  const before = (state.installed || []).filter(g => g.is_running).map(g => g.package);
  showLibrary((await apiPoll("/api/installed")).games, false);
  const after = state.installed.filter(g => g.is_running).map(g => g.package);
  before.filter(pkg => !after.includes(pkg)).forEach(pkg => state.play.dismissed.delete(pkg));
  // A game ended: its session is recorded within seconds, then "What happened" can open.
  if (before.some(pkg => !after.includes(pkg))) [3000, 10000].forEach(delay => setTimeout(loadSystemTelemetry, delay));
}

async function stopGame(pkg) {
  const game = (state.installed || []).find(g => g.package === pkg);
  showToast(tr`Stopping ${game ? game.title : pkg}...`, "info");
  try {
    const res = await apiPost("/api/installed/stop", { package: pkg });
    showToast(res.stopped ? tr`Stopped.` : ts(res.message), "success");
  } catch (e) {
    showToast(e.message, "error");
  }
  refreshRunningGames();
}

async function stopRunningGames() {
  showToast(tr`Stopping...`, "info");
  try {
    const res = await apiPost("/api/installed/stop-all");
    showToast(res.stopped === 1 ? tr`Stopped 1 game.` : tr`Stopped ${res.stopped} games.`, "success");
  } catch (e) {
    showToast(e.status === 200 ? tr`Some games could not be stopped.` : e.message, "error");
  }
  refreshRunningGames();
}
window.stopGame = stopGame;
window.stopRunningGames = stopRunningGames;

// Now Playing: a full-page screen over the dashboard from Play until the game ends, with Resume
// (Show for a VR game), Stop and live numbers. It opens again by itself for a game that is running
// when the dashboard opens, unless the player went Back to the Library from it for that game.
state.play = { pkg: null, phase: "", error: "", launch: null, guard: null, perf: null,
  polls: 0, missing: 0, closeTimer: null, dismissed: new Set(), seenRunning: false };

const PLAY_STATS = [
  ["fps", tr`Frame rate`], ["gpu", "GPU"], ["cpu", "CPU"], ["mem", tr`Memory`], ["temp", tr`Temperature`], ["battery", tr`Battery`],
];

function playGame() {
  return (state.installed || []).find(g => g.package === state.play.pkg) || null;
}

function openPlayOverlay(pkg = null, opts = {}) {
  const target = pkg || ((state.installed || []).find(g => g.is_running) || {}).package;
  if (!target) return;
  const play = state.play;
  if (play.pkg !== target) {
    Object.assign(play, { pkg: target, guard: null, error: "", seenRunning: false, polls: 0, missing: 0 });
    play.launch = null;
  }
  play.dismissed.delete(target);
  play.phase = opts.launching ? "launching" : "";
  if (opts.launching) play.launch = { at: Date.now() };
  clearTimeout(play.closeTimer);
  const game = playGame() || { package: target, title: target };
  const art = document.getElementById("play-art");
  art.style.backgroundImage = cssUrl(artUrl(game, "hero"));
  const iconEl = document.getElementById("play-icon");
  iconEl.style.visibility = "";
  iconEl.onerror = () => { iconEl.style.visibility = "hidden"; };
  iconEl.src = artUrl(game, "icon");
  document.getElementById("play-title").textContent = game.title || target;
  const stats = document.getElementById("play-stats");
  stats.innerHTML = PLAY_STATS.map(([key, label]) =>
    `<div class="play-stat" data-stat="${key}"><span class="play-stat-label">${label}</span><strong class="play-stat-value">–</strong><span class="play-stat-note"></span></div>`).join("");
  renderPlayOverlay();
  // While it starts there is no Resume yet, and a second quick press on Play must not stop the start.
  const first = ["play-resume", ...(opts.launching ? ["play-back", "play-stop"] : ["play-stop", "play-back"])].map(id => document.getElementById(id))
    .find(b => b && b.style.display !== "none" && !b.disabled);
  openDialog("play-overlay", first);
  renderStopChip();
  pollPlayOverlay();
  loadPlayFacts(target);
}

// What the game runs with: the rate SteamVR gets, its resolution and the headset it is told it runs on.
const HEADSET_NAMES = { quest3: "Meta Quest 3", quest3s: "Meta Quest 3S", questpro: "Quest Pro", quest2: "Quest 2" };
async function loadPlayFacts(pkg) {
  state.play.facts = null;
  try {
    const info = await apiGet(`/api/installed/tuning/${encodeURIComponent(pkg)}`);
    if (state.play.pkg === pkg) state.play.facts = info;
  } catch (e) {
    /* the screen works without them */
  }
  if (state.play.pkg === pkg && playOverlayOpen()) renderPlayOverlay();
}

function playFactsText(game) {
  const info = state.play.facts;
  if (!info || game.is_vr === false) return "";
  const parts = [];
  if (info.display_rate) parts.push(`${info.display_rate} Hz`);
  if (typeof info.scale === "number") {
    const scale = figure(Number(info.scale.toFixed(2)));
    const automatic = info.auto_quality && info.auto_quality.scale && !(info.own_keys || []).includes("scale");
    parts.push(automatic ? tr`${scale}× resolution (automatic)` : tr`${scale}× resolution`);
  }
  if (HEADSET_NAMES[game.headset]) parts.push(tr`sees a ${HEADSET_NAMES[game.headset]}`);
  return parts.join(" · ");
}

function closePlayOverlay(dismiss = false) {
  const play = state.play;
  clearTimeout(play.closeTimer);
  if (dismiss && play.pkg && play.phase !== "ended" && play.phase !== "error") play.dismissed.add(play.pkg);
  closeDialog("play-overlay");
  renderStopChip();
}

function playOverlayOpen() {
  const overlay = document.getElementById("play-overlay");
  return !!(overlay && overlay.classList.contains("open"));
}

// Launch errors land here instead of a toast while the screen is up.
function playOverlayFailed(pkg, message) {
  if (!playOverlayOpen() || state.play.pkg !== pkg) return false;
  state.play.phase = "error";
  state.play.error = message;
  state.launchingUntil = 0;
  renderPlayOverlay();
  return true;
}

let playPoll = null;

function pollPlayOverlay() {
  // The numbers move every 2 s for somebody who looks; the game itself needs none of this.
  if (!playPoll) playPoll = startPolling(lookAtPlayedGame, () => (state.play.phase === "launching" ? 2000 : pace(2, 5, 15)));
  else runPoll(playPoll);
}

async function lookAtPlayedGame() {
  const play = state.play;
  if (!play.pkg || !playOverlayOpen()) return;
  play.polls += 1;
  const pkg = play.pkg;
  const [guard, perf] = await Promise.all([
    apiPoll("/api/guard").catch(() => null),
    apiPoll("/api/system/perf").catch(() => null),
  ]);
  if (pkg !== play.pkg) return;
  if (perf) {
    play.perf = perf;
    if (state.perf) state.perf.last = perf;
  }
  const entry = guard && Array.isArray(guard.games) ? guard.games.find(g => g.package === pkg) : null;
  // The guard finds a session by its lock; the library asks podman, so it is asked less often.
  if (play.polls % 3 === 1 || (play.guard && !entry) || play.missing || (!entry && play.phase === "launching")) await refreshRunningGames();
  const game = playGame();
  const running = !!entry || !!(game && game.is_running);
  // One answer without the game is not its end: the guard's list and podman both blink now and then,
  // so the screen keeps showing the last state until a second answer agrees.
  play.missing = running || !guard ? 0 : play.missing + 1;
  if (entry || play.missing !== 1) play.guard = entry;
  if (running) {
    play.seenRunning = true;
    if (play.phase === "launching") play.phase = "";
  } else if (play.phase !== "error" && play.phase !== "ended" && !play.restarting) {
    const starting = play.phase === "launching" && Date.now() < (state.launchingUntil || 0);
    if (!starting && play.missing >= 2) {
      play.phase = "ended";
      play.error = play.seenRunning ? "" : "It did not start.";
      clearTimeout(play.closeTimer);
      play.closeTimer = setTimeout(() => { if (state.play.phase === "ended") closePlayOverlay(); }, 4000);
      setTimeout(loadSystemTelemetry, 4500);  // "What happened" may follow, once this screen is gone
    }
  }
  renderPlayOverlay();
}

function formatClock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? tr`${h} h ${m} min` : m ? tr`${m} min` : tr`${s} s`;
}

function setPlayStat(key, value, note = "", tone = "") {
  const el = document.querySelector(`#play-stats [data-stat="${key}"]`);
  if (!el) return;
  el.querySelector(".play-stat-value").textContent = value;
  el.querySelector(".play-stat-note").textContent = note;
  el.dataset.tone = tone;
}

function renderPlayOverlay() {
  const play = state.play;
  const game = playGame() || { package: play.pkg, title: play.pkg, is_vr: true };
  const name = game.title || play.pkg;
  const vr = game.is_vr !== false;
  const entry = play.guard;
  const running = !!entry || !!game.is_running || (play.missing === 1 && play.seenRunning);
  let kicker = tr`Now Playing`;
  let status = "";
  let tone = "";
  let busy = false;
  if (play.phase === "error") {
    kicker = tr`Could Not Start`;
    status = play.error || tr`${name} could not be started.`;
    tone = "bad";
  } else if (play.phase === "ended") {
    kicker = play.error ? tr`Did Not Start` : tr`Ended`;
    status = play.error ? tr`${name} closed before it showed a picture.` : tr`${name} has closed.`;
    tone = play.error ? "bad" : "";
  } else if (!running) {
    kicker = tr`Starting`;
    status = tr`Starting Android for ${name}…`;
    busy = true;
  } else if (!entry || entry.state === "loading") {
    kicker = tr`Loading`;
    status = vr ? tr`${name} is loading. It appears in the headset with its first picture.` : tr`${name} is opening in its own window.`;
    busy = true;
  } else if (entry.state === "paused") {
    status = tr`Paused because ${ts(entry.paused || "it is in the background")}.`;
  } else if (entry.state === "silent") {
    status = tr`No new picture for ${entry.frame_age || 0} s.`;
    tone = "warn";
  } else {
    status = entry.fps ? tr`Running at ${Math.round(entry.fps)} fps.` : tr`Running.`;
    tone = "ok";
  }
  if (running && game.last_played && !play.phase) kicker += ` · ${formatClock(Date.now() / 1000 - game.last_played)}`;
  document.getElementById("play-kicker").textContent = kicker;
  const statusEl = document.getElementById("play-status");
  statusEl.textContent = status;
  statusEl.dataset.tone = tone;
  document.getElementById("play-progress").classList.toggle("busy", busy);

  const over = play.phase === "ended" || play.phase === "error";
  const resume = document.getElementById("play-resume");
  resume.innerHTML = `${icon("play")}${tr`Resume ${escapeHtml(name)}`}`;
  resume.style.display = vr && !over ? "" : "none";
  resume.disabled = !running;
  resume.title = tr`Close Steam's menu so ${name} is in front`;
  const stop = document.getElementById("play-stop");
  stop.innerHTML = `${icon("stop")}${tr`Stop`}`;
  stop.style.display = over ? "none" : "";
  stop.disabled = !running && play.phase !== "launching";
  document.getElementById("play-back").textContent = over ? tr`Close` : tr`Back to Library`;
  document.getElementById("play-facts").textContent = playFactsText(game);
  const restart = document.getElementById("play-restart");
  restart.style.display = over || !running ? "none" : "";
  restart.disabled = !!play.restarting;
  document.getElementById("play-settings").style.display = state.play.facts && state.play.facts.configurable ? "" : "none";
  document.getElementById("play-stats").style.display = over ? "none" : "";

  const launch = play.launch || {};
  document.getElementById("play-hint").textContent = over ? ""
    : launch.direct ? tr`Steam has not loaded this game yet, so close it with Stop here, not from Steam's menu.`
    : vr ? tr`Open Steam's menu to come back here. If you only hear the game, press Resume.`
    : "";
  renderPlayStats(entry, play.perf || {}, vr);
  const nav = window.gamepadNav;
  if (nav && over && playOverlayOpen() && !nav.reachable(nav.focusedElement)) nav.setFocus(document.getElementById("play-back"));  // Stop is gone
}

function renderPlayStats(entry, perf, vr) {
  const sys = state.system || {};
  const target = (state.play.facts || {}).display_rate || 0;
  if (entry && entry.fps) {
    const behind = target && entry.fps < target * 0.9;
    setPlayStat("fps", `${Math.round(entry.fps)}`, entry.state === "silent" ? tr`picture stopped` : target ? tr`fps of ${target}` : "fps",
      entry.state === "silent" || behind ? "warn" : "");
  } else {
    setPlayStat("fps", "–", !vr ? tr`2D window` : entry && !entry.framebridge ? tr`not reported by this game` : tr`waiting for the first picture`);
  }
  const gpu = perf.gpu || {};
  const clock = gpu.mhz ? `${gpu.mhz} MHz` : "";
  if (entry && entry.gpu !== null && entry.gpu !== undefined) setPlayStat("gpu", `${entry.gpu}%`, `${tr`this game`}${clock ? ` · ${clock}` : ""}`);
  else if (typeof gpu.busy === "number") setPlayStat("gpu", `${gpu.busy}%`, clock || tr`busy`);
  else setPlayStat("gpu", gpu.mhz ? `${gpu.mhz} MHz` : "–", gpu.mhz ? tr`clock, up to ${gpu.max_mhz || "?"} MHz` : "");
  setPlayStat("cpu", typeof perf.cpu_percent === "number" ? `${Math.round(perf.cpu_percent)}%` : "–",
    perf.cores ? tr`${perf.cores} cores` : "");
  const mem = perf.memory;
  if (mem) {
    const share = mem.used / mem.total;
    setPlayStat("mem", tn(`${(mem.used / 1024 ** 3).toFixed(1)} GB`), tr`of ${Math.round(mem.total / 1024 ** 3)} GB`, share > 0.9 ? "bad" : share > 0.8 ? "warn" : "");
  }
  const temps = perf.temps || {};
  const hottest = Math.max(temps.cpu || 0, temps.gpu || 0);
  if (hottest) {
    const parts = [temps.cpu ? `CPU ${Math.round(temps.cpu)}°` : "", temps.gpu ? `GPU ${Math.round(temps.gpu)}°` : ""].filter(Boolean);
    setPlayStat("temp", `${Math.round(hottest)}°C`, parts.join(" · "), hottest >= 90 ? "bad" : hottest >= 80 ? "warn" : "");
  }
  if (sys.battery) {
    const pct = sys.battery.percent;
    setPlayStat("battery", `${pct}%`, sys.battery.plugged ? tr`charging` : "", !sys.battery.plugged && pct <= 10 ? "bad" : !sys.battery.plugged && pct <= 20 ? "warn" : "");
  }
}

// Settings apply at a game's next start: Restart stops it, waits until it is gone and starts it again. A game that
// cannot be stopped keeps running, and one whose screen was closed meanwhile is not started behind the player's back.
async function playOverlayRestart() {
  const play = state.play;
  const pkg = play.pkg;
  if (!pkg || play.restarting) return;
  const name = (playGame() || {}).title || pkg;
  play.restarting = true;
  renderPlayOverlay();
  let running = true;
  try {
    await apiPost("/api/installed/stop", { package: pkg });
    for (let i = 0; i < 20 && running; i++) {
      await new Promise(r => setTimeout(r, 1000));
      const games = (await apiGet("/api/installed")).games || [];
      running = games.some(g => g.package === pkg && g.is_running);
    }
    if (running) throw new Error(tr`${name} is still running, so it was not started again. Try Stop.`);
  } catch (e) {
    showToast(e.message, "error");
  } finally {
    play.restarting = false;
  }
  if (!running && playOverlayOpen() && play.pkg === pkg) {
    launchGame(pkg);
    return;
  }
  if (!running) showToast(tr`${name} is stopped. Press Play to start it again.`, "info");
  refreshRunningGames();
  if (playOverlayOpen()) renderPlayOverlay();
}

function playOverlaySettings() {
  if (state.play.pkg) openTuningModal(state.play.pkg);
}

function playOverlayResume() {
  if (state.play.pkg) showGame(state.play.pkg);
}

async function playOverlayStop() {
  const pkg = state.play.pkg;
  if (!pkg) return;
  document.getElementById("play-stop").disabled = true;
  await stopGame(pkg);
  pollPlayOverlay();
}

// A game that is running when the dashboard opens (or starts from Steam) gets the screen too.
function offerPlayOverlay() {
  if (playOverlayOpen() || document.querySelector(".modal-backdrop.open")) return;
  const game = (state.installed || []).find(g => g.is_running && !state.play.dismissed.has(g.package));
  if (game) openPlayOverlay(game.package);
}

window.openPlayOverlay = openPlayOverlay;
window.closePlayOverlay = closePlayOverlay;
window.playOverlayResume = playOverlayResume;
window.playOverlayStop = playOverlayStop;
window.playOverlayRestart = playOverlayRestart;
window.playOverlaySettings = playOverlaySettings;

async function uninstallGame(pkg, keepSaves = true) {
  const target = (state.installed || []).find(g => g.package === pkg);
  const name = target ? target.title : pkg;
  if (!await confirmDialog(tr`Uninstall ${name}?`,
    keepSaves ? tr`It is removed from this headset and from your Steam library. Its save data is kept.`
      : tr`It is removed from this headset and from your Steam library, together with its save data.`,
    { yes: tr`Uninstall`, danger: true })) return;

  const request = (keep) => apiPost("/api/installed/uninstall", { package: pkg, keep_saves: keep });
  showToast(tr`Removing ${pkg}...`, "info");
  try {
    let data;
    try {
      data = await request(keepSaves);
    } catch (err) {
      if (!err.data.backup_failed) throw err;
      // The game was left installed because its saves could not be backed up: deleting them is the player's call.
      if (!await confirmDialog(tr`Uninstall ${name} anyway?`,
        `${err.message} ${tr`Uninstalling anyway deletes its save data.`}`,
        { yes: tr`Uninstall anyway`, no: tr`Keep the game`, danger: true })) return;
      data = await request(false);
    }
    showToast(tr`${name} was uninstalled.`, "success");
    if (data.warning) showToast(ts(data.warning), "warning");
    closeModal();
    loadInstalled();
    loadSteamStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
}

// --- System Telemetry ---
async function loadSystemTelemetry() {
  try {
    const data = await apiPoll("/api/system");
    state.system = data;

    // Header chips
    const batChip = document.getElementById("header-battery");
    if (batChip && data.battery) {
      batChip.innerHTML = `<span class="pulse-dot"></span> ${data.battery.plugged ? tr`${data.battery.percent}% charging` : `${data.battery.percent}%`}`;
    }

    const storageChip = document.getElementById("header-storage");
    if (storageChip && data.storage) {
      storageChip.textContent = tr`${data.storage.free_gb} GB free`;
    }

    // The header shows Lepton only when something is wrong with it.
    const lepChip = document.getElementById("header-lepton");
    if (lepChip) {
      const isReady = data.lepton && data.lepton.installed;
      lepChip.style.display = isReady ? "none" : "";
      lepChip.textContent = tr`Lepton Not Found`;
      lepChip.title = tr`Lepton ships with the Steam Frame. It was not found in any Steam library on this machine.`;
    }
    noteGuardEvent(data.guard_event);
    noteSessionAlerts(data.session_alerts);

    renderSystemTab(data);
    renderShellStatus();
  } catch (err) {
    if (!err.offline) console.error("Telemetry error", err);
  }
}

function renderSystemTab(sys) {
  const panel = document.getElementById("tab-system");
  if (!panel || !sys) return;

  // Lepton ships with the Steam Frame; offering a reinstall only makes sense if it has gone missing.
  const leptonHtml = sys.lepton.installed
    ? `<span style="color:var(--accent-emerald);">${tr`Ready`}</span> <code style="font-size:0.75rem; word-break:break-all;">${escapeHtml(sys.lepton.path)}</code>`
    : `<span style="color:var(--accent-amber);">${tr`Not found on this system.`}</span> ${sys.is_steam_frame ? `<button class="btn-secondary compact" onclick="installLepton()">${tr`Ask Steam to reinstall it`}</button>` : ''}`;

  const protonHtml = sys.proton.has_proton
    ? `<span style="color:var(--accent-emerald);">${escapeHtml(sys.proton.installed_tools.join(', '))}</span>`
    : `<span style="color:var(--accent-amber);">${tr`No Proton found in your Steam libraries`}</span>`;

  document.getElementById("sys-os").textContent = `${sys.os_name} ${sys.os_version} (${sys.arch})`;
  const lepton = document.getElementById("sys-lepton");
  if (lepton.drawn !== leptonHtml) lepton.innerHTML = lepton.drawn = leptonHtml;  // its button keeps the focus
  document.getElementById("sys-proton").innerHTML = protonHtml;
  document.getElementById("sys-storage").textContent = tr`${sys.storage.free_gb} GB free / ${sys.storage.total_gb} GB (${sys.storage.percent_used}% used)`;
  const notFrame = document.getElementById("sys-not-frame-note");
  if (notFrame) notFrame.style.display = sys.is_steam_frame ? "none" : "block";
}

async function loadHandStatus() {
  const summary = document.getElementById("hand-status-summary");
  const list = document.getElementById("hand-status-games");
  if (!summary || !list) return;
  try {
    const data = await apiGet("/api/tuning/hand-tracking");
    summary.textContent = ts(data.summary);
    const labels = { hands: tr`Hands`, controllers: tr`Controllers`, game: tr`Game default` };
    const games = (data.games || []).filter(g => g.requirement !== "none" || g.mode !== "auto");
    list.innerHTML = games.length
      ? games.map(g => `
          <button type="button" class="hand-game-row" data-nav-key="hand:${escapeHtml(g.package)}" onclick="openTuningModal(${jsArg(g.package)})">
            <span class="hand-game-title">${escapeHtml(g.title || g.package)}</span>
            <span class="hand-game-meta">${g.requirement === "required" ? tr`requires hands` : g.requirement === "optional" ? tr`supports hands` : tr`no hand tracking`}</span>
            <span class="badge ${g.effective === "hands" ? "installed" : ""}">${labels[g.effective] || g.effective}${g.framebridge ? "" : " *"}</span>
          </button>`).join("") + (games.some(g => !g.framebridge)
            ? `<p class="tuning-micro-note" style="margin-top:8px;">${tr`* Not a FramePort-ported build: the Frame's runtime decides, FrameLoad's switch has no effect.`}</p>` : "")
      : `<p class="tuning-micro-note">${tr`None of your installed games ask for hand tracking.`}</p>`;
    if (window.gamepadNav) window.gamepadNav.updateFocusables();
  } catch (e) {
    summary.textContent = tr`Could not load hand tracking status.`;
  }
}
window.loadHandStatus = loadHandStatus;

async function installLepton() {
  showToast(tr`Requesting Lepton runtime installation via Steam...`, "info");
  try {
    await apiPost("/api/system/install_lepton");
    showToast(tr`Steam install dialog triggered. Confirm in headset!`, "success");
  } catch (err) {
    showToast(err.status === 200 ? tr`Steam could not be asked: it was not found on this system.` : err.message, "error");
  }
}

async function fixKeyring() {
  try {
    const data = await apiPost("/api/system/fix_keyring");  // an error says why it could not be set
    showToast((data.fixes || []).length ? tr`Podman keyring fix applied.` : tr`The podman keyring fix is already set.`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

// --- Modals ---
function setupModals() {
  const backdrop = document.getElementById("game-modal");
  const closeBtn = document.getElementById("modal-close-btn");
  if (closeBtn) closeBtn.addEventListener("click", closeModal);
  if (backdrop) {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal();
    });
  }
}

// Every dialog opens and closes here (the focus rule: see SpatialGamepadNavigator in gamepad.js). It takes the focus,
// on `first` (an element or a selector inside it) or on its first control, and everything behind it is out of reach.
// Closing it gives the focus back to where it was. Opening one that is open only moves the focus.
function openDialog(id, first = null) {
  const modal = document.getElementById(id);
  if (!modal) return;
  const nav = window.gamepadNav;
  if (!modal.classList.contains("open")) {
    modal.focusBefore = nav ? nav.rememberFocus() : null;
    modal.classList.add("open");
    reachTopDialogOnly();
    const content = modal.querySelector(".modal-content");
    if (content) content.scrollTop = 0;
  }
  if (!nav || nav.getActiveModal() !== modal) return;  // it opened under another one
  const wanted = typeof first === "string" ? Array.from(modal.querySelectorAll(first)).find(el => nav.reachable(el)) : first;
  nav.setFocus(wanted || nav.startingPoint(), { scroll: false });
}

function closeDialog(id) {
  const modal = document.getElementById(id);
  if (!modal || !modal.classList.contains("open")) return;
  const nav = window.gamepadNav;
  const onTop = nav && nav.getActiveModal() === modal;
  modal.classList.remove("open");
  reachTopDialogOnly();
  if (!nav || !modal.focusBefore) return;
  if (onTop) {
    nav.restoreFocus(modal.focusBefore);
    return;
  }
  // The dialog above stays. When that one closes, the focus goes to where this one had it from.
  document.querySelectorAll(".modal-backdrop.open").forEach(other => {
    if (other.focusBefore && modal.contains(other.focusBefore.el)) other.focusBefore = modal.focusBefore;
  });
}

function reachTopDialogOnly() {
  const open = Array.from(document.querySelectorAll(".modal-backdrop.open"));
  const top = open[open.length - 1];
  document.querySelectorAll(".app-shell, #downloads-drawer").forEach(el => { el.inert = !!top; });
  open.forEach(modal => { modal.inert = modal !== top; });
}

function closeModal() {
  closeDialog("game-modal");
}

function openGameModal(id, mode = "catalog") {
  const modal = document.getElementById("game-modal");
  if (!modal) return;

  let game = null;
  if (mode === "catalog") {
    game = state.catalog.items.find(g => g.id === id);
  } else {
    game = state.installed.find(g => g.package === id);
  }

  if (!game) return;
  state.selectedGame = game;

  const pkg = game.package_name || game.package;
  const thumbUrl = game.thumbnail_url || `/api/thumbnail/${encodeURIComponent(pkg)}`;
  const installedGame = (state.installed || []).find(g => g.package === pkg);

  // Picture strip: an installed game's wide hero art (made for this shape), then its cover.
  const coverEl = document.getElementById("modal-game-cover");
  if (coverEl) {
    const chain = [installedGame ? artUrl(installedGame, "hero") : null, thumbUrl, "/static/assets/fallback_cover.svg"].filter(Boolean);
    let step = 0;
    coverEl.onerror = () => {
      step += 1;
      if (step < chain.length) coverEl.src = chain[step];
      else coverEl.onerror = null;
    };
    coverEl.src = chain[0];
  }

  // Badges: Kind & Installed
  const isInstalled = (mode === "installed") || (state.installed.some(g => g.package === pkg));
  const kindBadge = document.getElementById("modal-badge-kind");
  if (kindBadge) {
    kindBadge.className = `badge ${game.kind === 'flat' ? 'flat' : 'vr'}`;
    kindBadge.textContent = game.kind === 'flat' ? tr`2D App` : 'VR';
  }
  const instBadge = document.getElementById("modal-badge-installed");
  if (instBadge) {
    instBadge.style.display = isInstalled ? "inline-block" : "none";
  }

  document.getElementById("modal-game-title").textContent = game.name || game.title;
  document.getElementById("modal-game-pkg").textContent = pkg;

  // Only what is known: a fact without a value has no row.
  const fact = (id, value) => {
    const el = document.getElementById(id);
    el.textContent = value || "";
    el.parentElement.hidden = !value;
  };
  const bytes = Number(game.size_bytes || game.apk_size) || 0;
  fact("modal-game-rating", game.rating > 0 ? `${figure(Number(game.rating).toFixed(1))} / 5` : "");
  fact("modal-game-size", bytes ? tn(formatBytes(bytes)) : "");
  fact("modal-game-version", game.version_name || (Number(game.version_code) ? `v${game.version_code}` : ""));
  const updated = /^(\d{4})-(\d\d)-(\d\d)/.exec(game.last_updated);
  fact("modal-game-updated", LANG === "en" || !updated ? game.last_updated
    : tn(new Date(updated[1], updated[2] - 1, updated[3]).toLocaleDateString(LOCALE, { dateStyle: "medium" })));
  fact("modal-game-downloads", game.downloads > 0 ? Number(game.downloads).toLocaleString(LOCALE) : "");

  const media = document.getElementById("modal-media");
  if (media) { media.style.display = "none"; media.innerHTML = ""; }

  // Which source a 2D app comes from, or was installed from, and the other sources that list it.
  const fromSource = mode === "catalog" && game.kind === "flat" && !!game.source;
  renderAppSourceRow(game, mode);
  renderAlsoIn(null);

  // Release Notes / Instructions section
  const notesSection = document.getElementById("modal-notes-section");
  const notesText = document.getElementById("modal-game-notes");
  if (notesSection && notesText) {
    const notesHeading = notesSection.querySelector("span");
    notesText.textContent = "";  // not the last game's, while this one's are on their way
    if (notesHeading) notesHeading.textContent = fromSource ? tr`About this app` : tr`💡 Release Notes & Headset Instructions`;
    if (fromSource) {
      const about = [game.summary, (game.categories || []).join(", "), game.license ? tr`License: ${game.license}` : "",
        !(game.anti_features || []).length ? "" : game.source_name ? tr`Notes from ${game.source_name}: ${game.anti_features.join(", ")}`
          : tr`Notes from the repository: ${game.anti_features.join(", ")}`].filter(Boolean).join("\n");
      notesText.textContent = about;
      notesSection.style.display = about ? "block" : "none";
      apiGet(`/api/catalog/game/${encodeURIComponent(game.id)}`)
        .then(data => {
          if (state.selectedGame !== game || !data.game) return;
          renderAppMedia(data.game);
          renderAppSourceRow(data.game, mode);
          renderAlsoIn(data.game);
          if (!data.game.description) return;
          // Repository descriptions contain simple HTML; show them as plain text.
          const plain = new DOMParser().parseFromString(data.game.description, "text/html").body.textContent || "";
          notesText.textContent = [about, plain.trim()].filter(Boolean).join("\n\n");
          notesSection.style.display = "block";
        })
        .catch(() => {});
    } else if (game.notes && game.notes.trim()) {
      notesText.textContent = game.notes.trim();
      notesSection.style.display = "block";
    } else {
      notesSection.style.display = "none";
      if (mode === "catalog" && (game.id || pkg)) {
        apiGet(`/api/catalog/notes/${encodeURIComponent(game.id || pkg)}`)
          .then(data => {
            if (state.selectedGame === game && data.notes && data.notes.trim()) {
              notesText.textContent = data.notes.trim();
              notesSection.style.display = "block";
            }
          })
          .catch(() => {});
      }
    }
  }

  const driveEl = document.getElementById("modal-game-drive");
  const moveBtn = document.getElementById("modal-game-move-btn");
  if (driveEl) {  // where it is installed; a title in Browse is on no drive yet
    driveEl.textContent = installedGame ? ts(installedGame.device_name) || (installedGame.is_external ? tr`MicroSD Card` : tr`Internal Storage`) : "";
    driveEl.closest("div").hidden = !installedGame;
  }
  if (moveBtn) {
    // Offered when another connected drive can hold games; the dialog then compares free space and size.
    const here = game.device_id || "internal";
    const drives = (state.storage.data && state.storage.data.devices) || [];
    const elsewhere = drives.some(d => d.id !== here && d.supports_lepton !== false);
    moveBtn.style.display = mode === "installed" && elsewhere ? "inline-flex" : "none";
    updateMoveButton(game.package || game.package_name);
  }

  // Runtime platform & OpenXR details. The kinds come from each installer's deployment.json;
  // Windows and Linux launchers are experimental, so they say what they start and nothing more.
  const platformEl = document.getElementById("modal-game-platform");
  const openxrEl = document.getElementById("modal-game-openxr");
  const windowsApp = game.kind === "pcvr" || game.kind === "windows_flat";
  const linuxApp = game.kind === "linux_native";
  if (platformEl) {
    if (windowsApp) {
      platformEl.textContent = tr`Windows app, started with Proton or Wine (experimental)`;
    } else if (linuxApp) {
      platformEl.textContent = tr`Linux app (experimental)`;
    } else if (game.kind === "flat") {
      platformEl.textContent = tr`Lepton (Android), shown as a 2D window`;
    } else {
      platformEl.textContent = tr`Lepton (Android VR)`;
    }
  }
  if (openxrEl) {
    if (windowsApp || linuxApp) {
      openxrEl.textContent = game.is_vr ? tr`SteamVR's OpenXR runtime (not verified on the Frame)` : tr`Not used (2D app)`;
    } else if (game.kind === "flat") {
      openxrEl.textContent = tr`Not used (2D app)`;
    } else if (mode === "installed") {
      const runtimes = { framebridge: tr`SteamVR via FrameBridge (FramePort port)`, openxr: tr`SteamVR (native OpenXR)`,
        meta: tr`Built for Meta's runtime - not ported`, vrapi: tr`Legacy VrApi - not ported` };
      openxrEl.textContent = runtimes[game.xr_runtime] || "SteamVR";
    } else {
      openxrEl.textContent = tr`Checked when installed`;
    }
  }

  // Mods: open for Beat Saber and for a game that has some, one press away for the others
  showModalMods(mode === "installed" && isBeatSaber(pkg));
  document.getElementById("modal-mods-open").style.display = mode === "installed" && !isBeatSaber(pkg) ? "" : "none";
  if (mode === "installed") loadModalMods(pkg);

  renderCompatNotice(document.getElementById("modal-compat"), mode === "installed" ? game.compat : null);
  renderCommunityNotice(document.getElementById("modal-community"), mode === "installed" ? game.community : null);

  const actionContainer = document.getElementById("modal-actions");
  if (mode === "catalog") {
    // An app installed from another source can switch to this one only when both are signed by the same key.
    const startsNot = installedGame && startAction(installedGame).blocked;
    const elsewhere = isInstalled && game.installed_source && game.source && game.installed_source !== game.source;
    const verb = isInstalled ? (game.update_available ? tr`Update` : elsewhere ? tr`Install from ${escapeHtml(game.source_name || game.source)}` : tr`Reinstall`)
      : (game.kind === "flat" ? tr`Install` : tr`Download to Steam Frame`);
    actionContainer.innerHTML = `
      <button class="btn-primary" ${game.blocked ? "disabled" : ""} onclick="queueDownload(${jsArg(game.id)}); closeModal();">${verb}</button>
      ${isInstalled && !startsNot ? `<button class="btn-secondary" onclick="launchGame(${jsArg(pkg)}); closeModal();">${tr`Open`}</button>` : ""}
      ${game.blocked ? `<span class="tuning-micro-note" style="flex-basis:100%;">${escapeHtml(ts(game.blocked))}</span>` : ""}
    `;
  } else {
    const arg = jsArg(game.package);
    const lepton = game.kind === "quest" || game.kind === "flat";
    const start = startAction(game);
    const primary = game.is_running
      ? `${showButtonHtml(game, "btn-primary")}<button class="btn-danger" onclick="closeModal(); stopGame(${arg})">${tr`Stop`}</button>`
      : start.blocked ? ""  // the notice below says why
      : `<button class="btn-primary" title="${escapeHtml(start.title)}" onclick="closeModal(); ${start.press}">${start.icon === "play" && game.is_vr ? tr`Launch in VR` : escapeHtml(start.label)}</button>`;
    const newer = libraryUpdateFor(game);
    const update = newer && !game.is_running
      ? `<button class="btn-secondary" title="${escapeHtml(libraryUpdateTitle(game))}" onclick="closeModal(); updateGame(${arg})">${newer.new_version ? tr`Update to ${escapeHtml(newer.new_version)}` : tr`Update to newest`}</button>` : "";
    actionContainer.innerHTML = `
      ${primary}
      ${update}
      ${lepton ? `<button class="btn-secondary" onclick="openTuningModal(${arg})">${tr`Settings`}</button>` : ""}
      ${start.icon === "port" && game.port_failed && game.port_error ? `<span class="tuning-micro-note" style="flex-basis:100%; color:var(--accent-amber);">${tr`Last port failed: ${escapeHtml(ts(game.port_error))}`}</span>` : ""}
      ${game.old_adapter && start.icon === "play" && !game.is_running ? `<button class="btn-secondary" onclick="closeModal(); portGame(${arg})">${tr`Port Again`}</button>
        <span class="tuning-micro-note" style="flex-basis:100%;">${tr`An older FrameLoad ported this game. If it crashes while it loads, press Port Again: that takes a few minutes and keeps your saves.`}</span>` : ""}
      <button class="btn-secondary" onclick="openLogModal(${arg})">${tr`Launch Log`}</button>
      ${lepton && game.last_session && game.last_session.abnormal ? `<button class="btn-secondary" onclick="openSessionDialog(${arg})">${tr`What Happened`}</button>` : ""}
      <button class="btn-secondary" onclick="backupSaves(${arg})">${tr`Backup Saves`}</button>
      <button class="btn-secondary" style="color:var(--danger-text);" onclick="uninstallGame(${arg})">${tr`Uninstall`}</button>
    `;
  }

  openDialog("game-modal", "#modal-actions button:not([disabled])");
}

// The game page's Source row: where a 2D app in Browse comes from, or where an installed one came from.
function renderAppSourceRow(game, mode) {
  const row = document.getElementById("modal-source-row");
  const text = document.getElementById("modal-game-source");
  if (!row || !text) return;
  let label = "";
  if (mode === "catalog" && game.kind === "flat" && game.source) {
    label = game.source_name || game.source;
    if (game.installed_source && game.installed_source !== game.source) {
      label = game.installed_source === "file" ? tr`${label} (installed from a file)` : game.installed_source === "link" ? tr`${label} (installed from a link)`
        : tr`${label} (installed from ${game.installed_source_name})`;
    }
  } else if (mode === "installed" && game.origin && game.origin.source) {
    const origin = game.origin;
    label = origin.source === "file" ? tr`Installed from a file` : origin.source === "link" ? tr`Installed from a link`
      : (origin.source_name || origin.source);
  }
  text.textContent = label;
  row.style.display = label ? "" : "none";
}

// Other sources that list the same app. One of them can replace the installed app only when its APK is
// signed by the same key; otherwise its button is off and says why.
function renderAlsoIn(game) {
  const box = document.getElementById("modal-also-in");
  if (!box) return;
  const others = (game && game.also_in) || [];
  state.alsoIn = others;
  if (!others.length) {
    box.style.display = "none";
    box.innerHTML = "";
    return;
  }
  box.innerHTML = `<div class="also-in-title">${tr`Also in`}</div>` + others.map(other => {
    const name = escapeHtml(other.source_name || other.source);
    const version = escapeHtml(other.version_name || (other.version_code ? `v${other.version_code}` : ""));
    return `
      <div class="also-in-row">
        <span>${name} ${version}</span>
        <button type="button" class="btn-secondary compact" ${other.blocked ? "disabled" : ""} onclick="closeModal(); queueDownload(${jsArg(other.id)})">${tr`Install from ${name}`}</button>
        ${other.blocked ? `<span class="also-in-note">${escapeHtml(ts(other.blocked))}</span>` : ""}
      </div>`;
  }).join("");
  box.style.display = "";
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

// Moves run on in the server, for hours with a large game and a slow card. The page asks how far they are, also for
// ones it did not start itself: a move goes on when the dashboard is closed and opened again.
const movingGames = new Set();
const watchedMoves = new Set();  // ids of moves that were seen running: what comes of them is told once
let movesPoll = null;

function updateMoveButton(pkg) {
  const button = document.getElementById("modal-game-move-btn");
  if (!button) return;
  const move = (state.moves || []).find(m => m.running && m.package === pkg);
  button.disabled = movingGames.has(pkg);
  button.textContent = !button.disabled ? tr`Move Drive` : move ? tr`Moving, ${move.percent}%` : tr`Moving...`;
}

async function startMove(url, body) {
  const res = await apiPost(url, { ...body, background: true });
  if (res.job) watchedMoves.add(res.job.id);
  if (movesPoll) runPoll(movesPoll);  // else the page is just opening, and asks for them by itself
}

async function askMoves() {
  const known = Array.from(watchedMoves), before = state.moves || [];
  const moves = (await apiPoll("/api/storage/moves")).moves || [];
  state.moves = moves;
  // FrameLoad lists a move until long after its end, but not one from before a restart.
  const cutOff = known.filter(id => !moves.some(m => m.id === id) && watchedMoves.delete(id));
  if (cutOff.length) {
    const names = cutOff.map(id => (before.find(m => m.id === id) || {}).title || tr`a game`).join(", ");
    showToast(tr`FrameLoad was probably restarted while it moved ${names}. Look in Storage which drive it is on, then move it again if needed.`, "warning");
    loadInstalled();
    loadStorageOverview();
  }
  const running = moves.filter(m => m.running);
  movingGames.clear();
  running.forEach(m => { watchedMoves.add(m.id); m.packages.forEach(pkg => movingGames.add(pkg)); });
  moves.filter(m => !m.running && watchedMoves.delete(m.id)).forEach(moveFinished);

  const first = running[0];
  state.activity.move = first ? { label: first.title ? tr`Moving ${first.title}` : tr`Moving games`, percent: first.percent } : null;
  renderShellStatus();
  renderMoves();
  const shown = state.selectedGame;
  if (shown) updateMoveButton(shown.package || shown.package_name);
}

const MOVE_STEPS = { starting: tr`Getting ready`, copying: tr`Copying`, saving: tr`Writing the rest to the drive`, checking: tr`Checking the copy`,
  deleting: tr`Deleting the old copy` };

// Storage tab: what is being moved right now.
function renderMoves() {
  const box = document.getElementById("storage-moves");
  if (!box) return;
  box.innerHTML = (state.moves || []).filter(m => m.running).map(m => `
    <div class="storage-task">
      <div class="storage-task-text">
        <strong>${m.title ? tr`Moving ${escapeHtml(m.title)} to ${escapeHtml(ts(m.target_name))}` : tr`Moving games to ${escapeHtml(ts(m.target_name))}`}</strong>
        <span>${m.packages.length > 1 && m.number ? `${tr`Game ${m.number} of ${m.packages.length}`} · ` : ""}${m.step === "copying" && m.total
          ? tr`Copying · ${escapeHtml(m.written_formatted)} of ${escapeHtml(m.total_formatted)}` : MOVE_STEPS[m.step] || ""}</span>
        <span class="storage-task-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${m.percent}"><i style="width:${m.percent}%"></i></span>
      </div>
      <button type="button" class="btn-secondary compact" data-nav-key="move:${escapeHtml(m.id)}" ${m.cancel || m.step === "deleting" ? "disabled" : ""} onclick="cancelMove(${jsArg(m.id)})">${m.cancel ? tr`Canceling...` : tr`Cancel`}</button>
    </div>`).join("");
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

async function cancelMove(id) {
  try {
    await apiPost("/api/storage/moves/cancel", { id });
  } catch (e) {
    showToast(e.message, "error");
  }
  runPoll(movesPoll);
}
window.cancelMove = cancelMove;

function moveFinished(move) {
  const result = move.result || {};
  const title = pkg => ((state.installed || []).find(g => g.package === pkg) || {}).title || pkg;
  const moved = (result.results || []).filter(r => r.moved);
  if (moved.length) {
    showToast(moved.length === 1 ? tr`${moved[0].title} is now on ${ts(move.target_name)}.`
      : tr`${moved.length} games are now on ${ts(move.target_name)} (${result.total_formatted}).`, "success");
    moved.filter(r => r.warning).forEach(r => showToast(`${r.title}: ${ts(r.warning)}`, "warning"));
  }
  if (result.canceled) showToast(move.title ? tr`The move was canceled. ${move.title} is where it was.` : tr`The move was canceled. The game is where it was.`, "info");
  const errors = result.errors || [];
  if (errors.length) showToast(tr`Not moved: ${errors.map(e => `${title(e.package)}: ${ts(e.error)}`).join(" ")}`, "error");
  else if (result.error) showToast(ts(result.error), "error");
  loadInstalled();
  loadStorageOverview();
  loadSteamStatus();
}

// A drive's `unusable` in the middle of a sentence.
function midSentence(reason) {
  return LANG === "en" ? reason.toLowerCase() : ts(reason).replace(/^\p{Lu}/u, letter => letter.toLowerCase());
}

// Game page > Move Drive: the drive dialog lists every other drive with its free space against the
// game's size (StorageManager.move_targets); choosing one and pressing Move is the only question.
async function moveCurrentModalGame() {
  const game = state.selectedGame;
  if (!game) return;
  const pkg = game.package || game.package_name;
  const name = game.title || pkg;
  let info;
  try {
    info = await apiGet(`/api/storage/move-targets?package=${encodeURIComponent(pkg)}`);
  } catch (err) {
    showToast(tr`Error: ${err.message}`, "error");
    return;
  }
  const drives = info.devices || [];
  if (!drives.some(d => !d.unusable)) {
    showToast(drives.length
      ? tr`No other drive can take ${name}: ${drives.map(d => `${ts(d.name)}, ${midSentence(d.unusable)}`).join("; ")}.`
      : tr`There is no other drive to move it to.`, "warning");
    return;
  }

  const targetId = await pickDrive({
    title: tr`Move ${name}`,
    note: [tr`It takes ${tn(info.size_formatted)}.`, game.is_running ? tr`It is stopped first.` : "", tr`Its Steam shortcut is updated to the new place.`].filter(Boolean).join(" "),
    okLabel: tr`Move`,
    listLabel: tr`Move to`,
    drives: drives.map(d => ({ ...d, unusable: ts(d.unusable) })),
    offerDefault: false,
  });
  if (!targetId) return;
  const target = drives.find(d => d.id === targetId);
  if (movingGames.has(pkg)) {
    showToast(tr`${name} is already being moved.`, "info");
    return;
  }

  movingGames.add(pkg);
  showToast(tr`Moving ${name} to ${ts(target.name)}. The Storage tab shows how far it is.`, "info");
  closeModal();
  try {
    await startMove("/api/storage/move", { package: pkg, target_device_id: target.id });
  } catch (err) {
    movingGames.delete(pkg);
    showToast(tr`Error: ${err.message}`, "error");
  }
}
window.moveCurrentModalGame = moveCurrentModalGame;

async function backupSaves(pkg) {
  showToast(tr`Creating save archive for ${pkg}...`, "info");
  try {
    const data = await apiPost("/api/installed/backup", { package: pkg });
    if (data.complete === false) showToast(ts(data.warning), "warning");  // kept, but files are missing from it
    else showToast(tr`Backup saved. Storage > Save backups lists it.`, "success");
    loadSaveBackups();
  } catch (err) {
    showToast(err.message, "error");
  }
}

// Shows an APK's Steam Frame verdict (from /api/local/inspect or an installed game's record).
function renderCompatNotice(el, compat) {
  if (!el) return;
  if (!compat || !compat.level) {
    el.style.display = "none";
    el.innerHTML = "";
    return;
  }
  const issues = (compat.issues || []).map(i =>
    `<li class="compat-issue ${escapeHtml(i.severity)}">${escapeHtml(ts(i.message))}</li>`).join("");
  el.className = `compat-notice compat-${compat.level}`;
  el.innerHTML = `<div class="compat-title">${escapeHtml(ts(compat.label))}</div>${issues ? `<ul>${issues}</ul>` : ""}`;
  el.style.display = "block";
}

// --- Sideload Form ---
// What only the player can tell about a Windows or Linux program: whether it replaces an installed app of the same
// name, whether the folder an .exe needs comes along, and which file is started. insp: null for anything else.
function renderSideloadChoices(insp) {
  const box = document.getElementById("sideload-choices");
  if (!box) return;
  const select = (id, label, options) => `
    <label for="${id}" style="display:block; margin-bottom:8px; font-weight:600;">${escapeHtml(label)}</label>
    <select id="${id}" class="select-styled" style="width:100%; margin-bottom:14px; border-radius:var(--radius-sm); padding:10px 14px; background:rgb(var(--shade-rgb) / 0.4); color:var(--text-strong); border:1px solid var(--border-subtle);">
      ${options.map(([value, text]) => `<option value="${escapeHtml(value)}">${escapeHtml(text)}</option>`).join("")}
    </select>`;
  const sameName = (insp && insp.same_name) || [];
  const programs = (insp && insp.programs) || [];
  let html = "";
  if (sameName.length) {
    const label = app => sameName.filter(a => a.title === app.title).length > 1 ? `${app.title} [${app.package}]` : app.title;
    html += select("sideload-replaces", tr`An app of this name is installed already. This one is:`, [
      ["", tr`Choose...`],
      ...sameName.map(app => [`=${app.package}`, tr`A new version of ${label(app)} (replaces it and keeps its saves)`]),
      ["=", tr`Another program (installed beside it)`]]);
  }
  if (insp && insp.program_folder) {
    html += `<div style="display:flex; align-items:center; gap:12px; min-height:40px; margin-bottom:14px;">
      <input type="checkbox" id="sideload-whole-folder" style="width:18px; height:18px;" ${insp.whole_folder ? "checked" : ""}>
      <label for="sideload-whole-folder" style="font-size:0.9rem; padding:10px 0; min-width:0; overflow-wrap:anywhere;">${tr`This program needs the files around it: install the whole folder ${escapeHtml(insp.program_folder)} (${formatBytes(insp.program_folder_bytes || 0)})`}</label>
    </div>`;
  }
  if (programs.length > 1) {
    html += select("sideload-program", tr`Program to start:`, [insp.program, ...programs.map(p => p.path).filter(p => p !== insp.program)]
      .map(path => [path, `${path} (${tn(formatBytes((programs.find(p => p.path === path) || {}).size || 0))})`]));
  }
  box.innerHTML = html;
  box.style.display = html ? "block" : "none";
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

// The answers to renderSideloadChoices, for /api/local/install. They count only for the file they were asked about.
function sideloadChoices(sourcePath) {
  if (!state.sideload || state.sideload.path !== sourcePath) return {};
  const value = id => { const el = document.getElementById(id); return el ? el.value : ""; };
  const whole = document.getElementById("sideload-whole-folder");
  const replaces = value("sideload-replaces");
  return {
    program: value("sideload-program"),
    ...(whole ? { whole_folder: whole.checked } : {}),
    ...(replaces ? { replaces: replaces.slice(1) } : {})
  };
}

// What the form filled in by itself, and for which path: it holds for that file only.
let sideloadFilled = { path: "", title: "", flat: false };

// Fills in an inspected file's name and 2D tick. What the player changed by hand stays while it is the same file.
function fillSideloadForm(path, insp) {
  const title = document.getElementById("sideload-title");
  const flat = document.getElementById("sideload-flat");
  const known = { path, title: insp.title || "",
    flat: insp.is_vr === false && (insp.source_type === "apk" || insp.source_type === "directory") };
  const another = sideloadFilled.path && sideloadFilled.path !== path;
  if (another || !title.value || title.value === sideloadFilled.title) title.value = known.title;
  if (another) flat.checked = known.flat;
  else if (!sideloadFilled.path) flat.checked = flat.checked || known.flat;
  sideloadFilled = known;
}

async function inspectSideloadPath() {
  const input = document.getElementById("sideload-apk-path");
  const preview = document.getElementById("sideload-inspect-preview");
  const titleEl = document.getElementById("inspect-title");
  const pkgEl = document.getElementById("inspect-pkg");
  const metaEl = document.getElementById("inspect-meta");
  const badgeEl = document.getElementById("inspect-badge");

  const p = input ? input.value.trim() : "";
  if (!p) {
    showToast(tr`Please enter a file or folder path first.`, "warning");
    return;
  }

  showToast(tr`Inspecting package...`, "info");
  try {
    const insp = (await apiPost("/api/local/inspect", { source_path: p })).inspection;
    if (input.value.trim() !== p) return;  // another file was chosen meanwhile
    const isProgram = insp.runtime === "proton" || insp.runtime === "linux_native";
    state.sideload = { path: p, insp };
    renderSideloadChoices(insp);
    if (preview) preview.style.display = "block";
    if (titleEl) titleEl.textContent = insp.title || insp.package_name;
    if (pkgEl) pkgEl.textContent = `${insp.package_name} • ${tr`Type: ${insp.source_type}`} ${insp.format ? '(' + insp.format + ')' : ''}`;
    if (metaEl) metaEl.textContent = [tr`Size: ${formatBytes(insp.size_bytes || 0)}`, isProgram ? tr`Starts: ${insp.program}` : insp.has_obb ? tr`OBB: Included` : tr`OBB: None`,
      insp.left_out_count ? tr`Not installed: ${countOf(insp.left_out_count, "other file")}, ${formatBytes(insp.left_out_bytes || 0)}` : ""].filter(Boolean).join(" • ");
    if (badgeEl) {
      if (insp.runtime === "proton") {
        badgeEl.textContent = insp.is_vr ? "Proton VR" : "Proton Windows";
        badgeEl.style.background = insp.is_vr ? "var(--accent-cyan)" : "#a370f7";
      } else if (insp.runtime === "linux_native") {
        badgeEl.textContent = insp.is_vr ? "Linux VR" : tr`Linux Native`;
        badgeEl.style.background = insp.is_vr ? "var(--accent-cyan)" : "#2ec4b6";
      } else {
        badgeEl.textContent = insp.is_vr === null ? "Android" : (insp.is_vr ? "Android VR" : tr`2D App`);
        badgeEl.style.background = insp.is_vr ? "var(--accent-cyan)" : "var(--accent-amber)";
      }
      badgeEl.style.color = "#000";
    }
    fillSideloadForm(p, insp);
    renderCompatNotice(document.getElementById("inspect-compat"), insp.compat);
    const there = insp.installed_on;
    const installedEl = document.getElementById("inspect-installed");
    if (installedEl) {
      installedEl.textContent = there ? tr`Already installed on ${ts(there.device_name)}. Installing replaces it there and keeps its saves.` : "";
      installedEl.style.display = there ? "block" : "none";
    }
    selectSideloadDrive(there ? there.device_id : "");
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.inspectSideloadPath = inspectSideloadPath;

// Chooses the drive an app is installed on already. "" (a new app comes next) brings the player's own choice back.
function selectSideloadDrive(deviceId) {
  const select = document.getElementById("sideload-target-drive");
  if (!select) return;
  const wanted = deviceId || select.dataset.own;
  if (!deviceId) delete select.dataset.own;
  else if (!select.dataset.own) select.dataset.own = select.value;
  if (wanted && Array.from(select.options).some(o => o.value === wanted)) select.value = wanted;
}

function setupSideloadForm() {
  const form = document.getElementById("sideload-form");
  if (!form) return;

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const sourcePath = document.getElementById("sideload-apk-path").value.trim();
    let title = document.getElementById("sideload-title").value.trim();
    let forceFlat = document.getElementById("sideload-flat").checked;
    if (sourcePath !== sideloadFilled.path) {  // typed over the inspected one: its name and tick are another file's
      if (title === sideloadFilled.title.trim()) title = "";
      if (forceFlat === sideloadFilled.flat) forceFlat = false;
    }
    const targetDriveSelect = document.getElementById("sideload-target-drive");
    const deviceId = targetDriveSelect ? targetDriveSelect.value : "internal";

    showToast(tr`Installing package onto Steam Frame...`, "info");
    const submitBtn = document.getElementById("sideload-submit-btn");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = tr`Installing...`;
    }

    try {
      const data = await apiPost("/api/local/install", {
        source_path: sourcePath,
        title: title,
        force_flat: forceFlat,
        device_id: deviceId,
        ...sideloadChoices(sourcePath)
      });
      const level = data.compat && data.compat.level;
      const port = data.porting || {};
      if (port.started) {
        // Built for Meta's runtime: the port starts on its own, and its progress is shown.
        state.porting.jobId = port.job.id;
        openPortingModal();
        showToast(port.reason === "setting_up"
          ? tr`Installed. Getting the porting tools first (one time), then porting it...`
          : port.reason === "merging" ? tr`Making one app of its parts. It is installed when that is done.`
          : tr`Installed. Porting it for the Steam Frame now...`, "info");
      } else if (port.needed && port.reason === "not_set_up") {
        showToast(tr`Installed. It needs porting before it starts: switch on the automatic tool download under System > Quest Game Porting, or press Set Up Now there.`, "warning");
      } else if (level === "needs_port" || level === "blocked") {
        showToast(tr`Installed, but: ${ts(data.compat.label)}. Open it in the library for details.`, "warning");
      } else {
        showToast([tr`Installed and added to your Steam library.`, data.program ? tr`It starts ${data.program}.` : "", tr`Restart Steam to see the new shortcut.`].filter(Boolean).join(" "), "success");
      }
      form.reset();
      state.sideload = null;
      renderSideloadChoices(null);
      sideloadFilled = { path: "", title: "", flat: false };
      selectSideloadDrive("");
      loadSteamStatus();
      const preview = document.getElementById("sideload-inspect-preview");
      if (preview) preview.style.display = "none";
      loadInstalled();
      loadStorageOverview();
    } catch (err) {
      const data = err.data;
      if (data.code === "installed_elsewhere") selectSideloadDrive(data.device_id);  // the next press on Install updates it there
      if (data.code === "same_name") {
        const known = state.sideload && state.sideload.path === sourcePath ? state.sideload.insp : {};
        state.sideload = { path: sourcePath, insp: { ...known, same_name: data.same_name } };
        renderSideloadChoices(state.sideload.insp);
        showToast(tr`An app of this name is installed already. Choose what this one is, then press Install again.`, "warning");
        const question = document.getElementById("sideload-replaces");
        if (question) question.focus();
        return;
      }
      // A game that is running, being moved or on another drive is not a fault.
      const known = data.code === "installed_elsewhere" || data.code === "game_busy";
      showToast(err.offline ? tr`FrameLoad does not answer. Whether the app was installed shows in the library once it is back.` : err.message,
        known ? "warning" : "error");
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = tr`Install and Add to Steam Library`;
      }
    }
  });
}

// --- Mods & Custom Content Management ---
function isOnGamePage(pkg) {
  return !!state.selectedGame && (state.selectedGame.package || state.selectedGame.package_name) === pkg;
}

function isBeatSaber(pkg) {
  return /beatsaber/i.test(pkg);  // the packages mods.py puts songs into
}

function showModalMods(shown) {
  document.getElementById("modal-mods-section").style.display = shown ? "block" : "none";
}

// "Add Mod Files" on the page of a game that has none
function openModalMods() {
  showModalMods(true);
  document.getElementById("modal-mods-open").style.display = "none";
  const nav = window.gamepadNav;
  if (nav && !nav.pointing) nav.setFocus(document.getElementById("modal-inject-path"));
}
window.openModalMods = openModalMods;

async function loadModalMods(pkg) {
  const container = document.getElementById("modal-mods-list");
  const countEl = document.getElementById("modal-mods-count");
  if (!container) return;
  const songs = isBeatSaber(pkg);
  document.getElementById("modal-mods-title").textContent = songs ? tr`Mods & Custom Songs` : tr`Mods`;
  document.getElementById("modal-mods-hint").textContent = songs ? tr`Beat Saber maps (.zip) go into the game's CustomSongs folder.`
    : tr`A .zip or a folder on this headset. Its files go into the game's mods folder; what the game does with them is up to the game.`;

  container.innerHTML = `<p style="color:var(--text-muted); font-size:0.8rem;">${tr`Loading...`}</p>`;

  try {
    const mods = (await apiGet(`/api/installed/mods?pkg=${encodeURIComponent(pkg)}`)).mods || [];
    if (!isOnGamePage(pkg)) return;  // another game's page is open by now
    if (countEl) countEl.textContent = countOf(mods.length, "item");

    if (mods.length === 0) {
      container.innerHTML = `<p style="color:var(--text-muted); font-style:italic;">${songs ? tr`No custom songs or mods installed.` : tr`No mods installed.`}</p>`;
      return;
    }
    if (document.getElementById("modal-mods-section").style.display === "none") {
      showModalMods(true);
      document.getElementById("modal-mods-open").style.display = "none";
    }

    container.innerHTML = mods.map(m => `
      <div data-nav-key="mod:${escapeHtml(m.id)}" style="display:flex; justify-content:space-between; align-items:center; padding:6px 8px; border-bottom:1px solid rgb(var(--fg-rgb) / 0.05);">
        <div>
          <span style="font-weight:600; color:var(--text-strong);">${escapeHtml(m.name)}</span>
          <span style="font-size:0.75rem; color:var(--text-muted); margin-left:6px;">(${m.type === 'custom_song' ? tr`🎵 Song` : tr`📦 Mod`} • ${tn(m.size_formatted)})</span>
        </div>
        <button class="btn-secondary compact" style="color:var(--danger-text); font-size:0.75rem; padding:2px 8px;" onclick="deleteModalMod(${jsArg(pkg)}, ${jsArg(m.id)})">${tr`Delete`}</button>
      </div>
    `).join("");
    if (window.gamepadNav) window.gamepadNav.updateFocusables();
  } catch (err) {
    if (!isOnGamePage(pkg)) return;
    container.innerHTML = `<p style="color:var(--danger-text); font-size:0.8rem;">${tr`Failed to load mods: ${escapeHtml(err.message)}`}</p>`;
  }
}
window.loadModalMods = loadModalMods;

async function injectModFromModal() {
  if (!state.selectedGame) return;
  const pkg = state.selectedGame.package || state.selectedGame.package_name;
  const input = document.getElementById("modal-inject-path");
  const p = input ? input.value.trim() : "";
  if (!p) {
    showToast(tr`Please enter path to a mod .zip or folder`, "warning");
    return;
  }

  showToast(tr`Injecting custom content into ${state.selectedGame.title || pkg}...`, "info");
  try {
    const data = await apiPost("/api/installed/mods/inject", { package: pkg, source_path: p });
    showToast(tr`Added ${countOf(data.files_injected, "file")}.`, "success");
    if (input) input.value = "";
    if (isOnGamePage(pkg)) loadModalMods(pkg);
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.injectModFromModal = injectModFromModal;

async function deleteModalMod(pkg, modId) {
  if (!await confirmDialog(tr`Delete this item?`, tr`The file is removed from the game's folder.`, { yes: tr`Delete`, danger: true })) return;
  showToast(tr`Removing mod...`, "info");
  try {
    await apiPost("/api/installed/mods/delete", { package: pkg, mod_id: modId });
    showToast(tr`Mod removed successfully.`, "success");
    if (isOnGamePage(pkg)) loadModalMods(pkg);
  } catch (err) {
    showToast(err.status === 200 && !err.data.error ? tr`The item could not be deleted.` : err.message, "error");
  }
}
window.deleteModalMod = deleteModalMod;

// --- Toast Notifications ---
function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container || !message) return;
  const text = String(message);

  // The same message again replaces its toast instead of stacking; four at most stay on screen.
  Array.from(container.children).filter(t => t.dataset.text === text).forEach(t => t.remove());
  while (container.children.length >= 4) container.firstElementChild.remove();

  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;
  toast.dataset.text = text;
  toast.setAttribute("role", type === "error" ? "alert" : "status");
  toast.title = tr`Dismiss`;
  const mark = document.createElement("span");
  mark.className = "toast-mark";
  const body = document.createElement("span");
  body.textContent = text;
  toast.append(mark, body);
  container.appendChild(toast);

  const dismiss = () => {
    toast.style.opacity = "0";
    setTimeout(() => toast.remove(), 300);
  };
  toast.addEventListener("click", dismiss);
  // Problems stay long enough to be read in a headset; long messages get extra time.
  const base = type === "error" ? 9000 : type === "warning" ? 7000 : 4000;
  setTimeout(dismiss, base + Math.min(6000, text.length * 35));
}
window.showToast = showToast;

// ==========================================================================
// Steam Storage Manager Implementation
// ==========================================================================

function openStorageTab() {
  const tab = document.querySelector('.tab-btn[data-tab="storage"]');
  if (tab) tab.click();
}
window.openStorageTab = openStorageTab;

function setupStorage() {
  const searchInput = document.getElementById("storage-search-input");
  if (searchInput) {
    searchInput.addEventListener("input", (e) => {
      state.storage.searchQuery = e.target.value.toLowerCase().trim();
      renderStorageGames();
      renderSaveBackups();
    });
  }

  const sortSelect = document.getElementById("storage-sort-select");
  if (sortSelect) {
    sortSelect.addEventListener("change", (e) => {
      state.storage.sortBy = e.target.value;
      renderStorageGames();
    });
  }

  // Close dropdown on outside click
  document.addEventListener("click", (e) => {
    const menu = document.getElementById("storage-dropdown-menu");
    const btn = document.getElementById("storage-menu-btn");
    if (menu && menu.classList.contains("open")) {
      if (!menu.contains(e.target) && !btn.contains(e.target)) {
        menu.classList.remove("open");
      }
    }
  });
}

function toggleStorageMenu() {
  const menu = document.getElementById("storage-dropdown-menu");
  if (menu) menu.classList.toggle("open");
}
window.toggleStorageMenu = toggleStorageMenu;

// The drive whose games the list shows. activeDeviceId is the one that was asked for: it may still be on its way, or
// not have answered, and what is ticked in the list is not on it.
function shownDriveId() {
  const { data, activeDeviceId } = state.storage;
  return (data && data.active_device && data.active_device.id) || activeDeviceId || "internal";
}

async function loadStorageOverview(deviceId = state.storage.activeDeviceId) {
  state.storage.activeDeviceId = deviceId;
  try {
    const data = await apiGet(`/api/storage?device=${encodeURIComponent(deviceId || "internal")}`);
    if (deviceId !== state.storage.activeDeviceId) return;  // another drive was chosen meanwhile
    const before = shownDriveId();
    state.storage.data = data;
    if (shownDriveId() !== before) {  // what was ticked while this drive was on its way is on the other one
      state.storage.selectedPackages.clear();
      closeBatchModal();
    }
    if (data.active_device) {
      state.storage.activeDeviceId = data.active_device.id;
    }
    // What was moved or uninstalled meanwhile is not selected any more.
    const here = new Set((data.games || []).map(g => g.package));
    state.storage.selectedPackages.forEach(pkg => { if (!here.has(pkg)) state.storage.selectedPackages.delete(pkg); });

    // Current Anchor Path Display
    const currentPath = document.getElementById("storage-current-path");
    if (currentPath) {
      currentPath.textContent = data.anchor_dir || (data.active_device ? data.active_device.path : tr`Internal Storage`);
    }

    // Cache Size in Options Menu
    const menuCache = document.getElementById("menu-cache-size");
    if (menuCache && data.cache) {
      menuCache.textContent = tn(data.cache.formatted);
    }

    // Visualizer Multi-Color Segmented Progress Bar
    const bd = data.breakdown || {};
    const barGames = document.getElementById("seg-bar-games");
    const barSaves = document.getElementById("seg-bar-saves");
    const barShaders = document.getElementById("seg-bar-shaders");
    const barOther = document.getElementById("seg-bar-other");
    const barFree = document.getElementById("seg-bar-free");

    if (barGames) {
      barGames.style.width = `${bd.games_percent || 0}%`;
      barGames.title = tr`Games: ${bd.games_formatted} (${bd.games_percent}%)`;
    }
    if (barSaves) {
      barSaves.style.width = `${(bd.saves_percent || 0) + (bd.backups_percent || 0)}%`;
      barSaves.title = bd.backups_bytes ? tr`Saves & Data: ${bd.saves_formatted} (${bd.saves_percent}%), save backups: ${bd.backups_formatted} (${bd.backups_percent}%)`
        : tr`Saves & Data: ${bd.saves_formatted} (${bd.saves_percent}%)`;
    }
    if (barShaders) {
      const shadersCombinedPct = (bd.shaders_percent || 0) + (bd.cache_percent || 0);
      barShaders.style.width = `${shadersCombinedPct}%`;
      barShaders.title = tr`Shaders & Cache: ${bd.shaders_formatted} (${bd.shaders_percent}%)`;
    }
    if (barOther) {
      barOther.style.width = `${bd.other_percent || 0}%`;
      barOther.title = tr`Other / System: ${bd.other_formatted} (${bd.other_percent}%)`;
    }
    if (barFree) {
      barFree.style.width = `${bd.free_percent || 0}%`;
      barFree.title = tr`Free Space: ${bd.free_formatted} (${bd.free_percent}%)`;
    }

    // Legend
    const legGames = document.getElementById("leg-games-val");
    if (legGames) legGames.textContent = tn(bd.games_formatted || "0 B");
    const legSaves = document.getElementById("leg-saves-val");
    if (legSaves) legSaves.textContent = tn(formatBytes((bd.saves_bytes || 0) + (bd.backups_bytes || 0)));
    const legShaders = document.getElementById("leg-shaders-val");
    if (legShaders) legShaders.textContent = tn(bd.shaders_formatted || "0 B");
    const legOther = document.getElementById("leg-other-val");
    if (legOther) legOther.textContent = tn(bd.other_formatted || "0 B");
    const legFree = document.getElementById("leg-free-val");
    if (legFree) legFree.textContent = tn(bd.free_formatted || "0 B");

    // Header Count Badge
    const countBadge = document.getElementById("storage-games-count");
    if (countBadge) countBadge.textContent = data.games_count || 0;

    // Render Drive Switcher Cards
    renderStorageDrives(data.devices || [], data.active_device);

    // Render Games List
    renderStorageGames();

    // Update Bottom Batch Action Bar
    updateStorageBatchBar();
    loadSaveBackups();

  } catch (err) {
    console.error("Error loading storage overview:", err);
    if (deviceId === state.storage.activeDeviceId) state.storage.activeDeviceId = shownDriveId();
    if (!state.storage.data) {
      document.getElementById("storage-games-list").innerHTML = `
        <div class="error-state">
          <p>${tr`The drives could not be read.`} ${escapeHtml(err.message)}</p>
          <div class="empty-actions"><button type="button" class="btn-primary" onclick="loadStorageOverview()">${tr`Try Again`}</button></div>
        </div>`;
    } else if (state.activeTab === "storage" && !err.offline) {
      showToast(tr`The drives could not be read again: ${err.message}`, "warning");
    }
  }
}
window.loadStorageOverview = loadStorageOverview;

// Storage > Save backups: every archive on the headset, of uninstalled games too, with what made it.
async function loadSaveBackups() {
  if (!document.getElementById("storage-backups-list")) return;
  try {
    state.storage.backups = await apiGet("/api/installed/backups");
  } catch (e) {
    state.storage.backups = { backups: [], error: e.message };
  }
  renderSaveBackups();
}

const BACKUP_KINDS = { manual: tr`Made by you or before uninstalling`, update: tr`Before an update`, restore: tr`Before a restore` };

function backupDate(backup) {
  return tn(new Date(backup.modified * 1000).toLocaleString(LOCALE, { dateStyle: "medium", timeStyle: "short" }));
}

function renderSaveBackups() {
  const box = document.getElementById("storage-backups-list");
  const data = state.storage.backups;
  if (!box || !data) return;
  const total = document.getElementById("storage-backups-total");
  if (total) total.textContent = tn(formatBytes(data.total_bytes || 0));
  const q = state.storage.searchQuery || "";
  const wanted = b => !q || b.title.toLowerCase().includes(q) || b.package.toLowerCase().includes(q);
  const skipped = (data.skipped || []).filter(wanted).map(s => `
    <p class="storage-backup-note warn">${tr`There was no room to back up the saves of ${escapeHtml(s.title)} before its last update (${formatBytes(s.size_bytes)}). Free some space on the internal storage, or make a backup yourself on its page.`}</p>`).join("");
  const rows = (data.backups || []).filter(wanted).map(b => `
    <div class="storage-backup-row" data-nav-key="backup:${escapeHtml(b.filename)}">
      <div class="storage-backup-text">
        <strong>${escapeHtml(b.title)}</strong>
        <span>${escapeHtml(backupDate(b))} · ${tn(formatBytes(b.size_bytes))} · ${BACKUP_KINDS[b.kind] || ""}${b.complete ? "" : ` · <em>${tr`some files are missing from it`}</em>`}${
          b.installed ? "" : ` · ${tr`install the game to restore it`}`}</span>
      </div>
      <div class="storage-backup-actions">
        ${b.installed ? `<button type="button" class="btn-secondary compact" onclick="restoreSaveBackup(${jsArg(b.package)}, ${jsArg(b.filename)})">${tr`Restore`}</button>` : ""}
        <button type="button" class="btn-secondary compact danger-text" onclick="deleteSaveBackup(${jsArg(b.package)}, ${jsArg(b.filename)})">${tr`Delete`}</button>
      </div>
    </div>`).join("");
  box.innerHTML = skipped + (rows || `<p class="storage-backup-note">${data.error ? escapeHtml(data.error) : q ? tr`No save backups match your search.`
    : tr`No save backups yet. Backup Saves on a game's page makes one.`}</p>`);
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

const restoringSaves = new Set();

async function restoreSaveBackup(pkg, filename) {
  const backup = ((state.storage.backups || {}).backups || []).find(b => b.filename === filename);
  if (!backup) return;
  if (restoringSaves.has(pkg)) {
    showToast(tr`The saves of ${backup.title} are being restored already.`, "info");
    return;
  }
  if (!await confirmDialog(tr`Restore the saves of ${backup.title}?`,
    tr`The game goes back to ${backupDate(backup)}. What it saved since then is replaced, and songs and mods that were added since are gone. FrameLoad backs up the present state first, so you can go back to it here.`,
    { yes: tr`Restore` })) return;
  restoringSaves.add(pkg);
  showToast(tr`Restoring the saves of ${backup.title}. Do not start it until this is done.`, "info");
  try {
    const data = await apiPost("/api/installed/restore", { package: pkg, filename });
    showToast(tr`${backup.title} has its saves from ${backupDate(backup)} again.`, "success");
    if ((data.left_out || []).length) showToast(tr`Left out, because it leads out of the game's data: ${data.left_out.join(", ")}`, "warning");
    if (data.warning) showToast(ts(data.warning), "warning");
  } catch (e) {
    showToast(e.message, "error");
  } finally {
    restoringSaves.delete(pkg);
    loadStorageOverview();
  }
}
window.restoreSaveBackup = restoreSaveBackup;

async function deleteSaveBackup(pkg, filename) {
  const backup = ((state.storage.backups || {}).backups || []).find(b => b.filename === filename);
  if (!backup) return;
  const last = state.storage.backups.backups.filter(b => b.package === pkg).length === 1;
  if (!await confirmDialog(tr`Delete this backup?`,
    [`${backup.title}, ${backupDate(backup)}.`, !last ? "" : backup.installed ? tr`It is the only one.`
      : tr`It is the only one, and the game is not installed: its saves are nowhere else.`].filter(Boolean).join(" "),
    { yes: tr`Delete`, danger: true })) return;
  try {
    await apiPost("/api/installed/backups/delete", { package: pkg, filename });
  } catch (e) {
    showToast(e.message, "error");
  }
  loadStorageOverview();
}
window.deleteSaveBackup = deleteSaveBackup;

// Storage tab drive card icons, by storage.py's device_type.
const DRIVE_TYPE_ICONS = {
  internal:`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <rect x="2" y="2" width="20" height="8" rx="2" ry="2"></rect>
      <rect x="2" y="14" width="20" height="8" rx="2" ry="2"></rect>
      <line x1="6" y1="6" x2="6.01" y2="6"></line>
      <line x1="6" y1="18" x2="6.01" y2="18"></line>
    </svg>`,
  microsd: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <path d="M6 2h9l5 5v15H6z"></path>
      <path d="M10 2v4h4"></path>
      <line x1="9" y1="10" x2="9" y2="12"></line>
      <line x1="12" y1="10" x2="12" y2="12"></line>
      <line x1="15" y1="10" x2="15" y2="12"></line>
    </svg>`,
  usb: `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <rect x="7" y="9" width="10" height="13" rx="2"></rect>
      <path d="M9 9V3h6v6"></path>
      <line x1="11" y1="5.5" x2="11" y2="6.5"></line>
      <line x1="13" y1="5.5" x2="13" y2="6.5"></line>
    </svg>`,
};

function renderStorageDrives(devices, activeDev) {
  const container = document.getElementById("storage-drives-list");
  if (!container) return;

  // Also populate the Install File tab's drive dropdown with the drives that can hold games
  const sideloadSelect = document.getElementById("sideload-target-drive");
  if (sideloadSelect) {
    const currentVal = sideloadSelect.value;
    const usable = devices.filter(dev => dev.supports_lepton !== false);
    sideloadSelect.innerHTML = usable.map(dev => `
      <option value="${escapeHtml(dev.id)}" ${(currentVal ? dev.id === currentVal : dev.is_default) ? 'selected' : ''}>
        ${dev.is_default ? tr`${escapeHtml(ts(dev.name))} (${escapeHtml(dev.free_formatted)} free) - default` : tr`${escapeHtml(ts(dev.name))} (${escapeHtml(dev.free_formatted)} free)`}
      </option>
    `).join("");
    const row = sideloadSelect.closest("div");
    if (row) row.style.display = usable.length > 1 ? "" : "none";  // one drive: nothing to choose
  }

  // The badge and icon follow storage.py's device_type (classified by bus), so a USB drive says USB.
  container.innerHTML = devices.map(dev => {
    const isActive = activeDev && activeDev.id === dev.id;
    const type = DRIVE_TYPE_ICONS[dev.device_type] ? dev.device_type : "internal";
    return `
      <div class="storage-drive-card ${isActive ? 'active' : ''}" role="button" tabindex="0" aria-pressed="${!!isActive}" data-nav-key="drive:${escapeHtml(dev.id)}" onclick="selectStorageDrive(${jsArg(dev.id)})">
        <div class="drive-icon-box">${DRIVE_TYPE_ICONS[type]}</div>
        <div class="drive-meta">
          <div class="drive-name">
            ${escapeHtml(ts(dev.name))} <span class="badge drive-type ${type}">${driveIcon(dev)}</span> ${dev.is_default ? `<span class="drive-star" title="${tr`Default Install Drive`}">★</span>` : ''}
          </div>
          <div class="drive-caption">${tr`${escapeHtml(dev.free_formatted)} FREE OF ${escapeHtml(dev.total_formatted)}`}</div>
        </div>
      </div>
    `;
  }).join("");
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

function selectStorageDrive(devId) {
  state.storage.selectedPackages.clear();
  loadStorageOverview(devId);
}
window.selectStorageDrive = selectStorageDrive;

// The chosen drive's games that the text filter leaves over: what the list shows and Select All means.
function visibleStorageGames() {
  const games = (state.storage.data && state.storage.data.games) || [];
  const q = state.storage.searchQuery;
  return games.filter(g => !q || (g.title && storageTitle(g).toLowerCase().includes(q)) || (g.package && g.package.toLowerCase().includes(q)));
}

// A copy or a leftover says so behind its title: only then it is not just a name.
const storageTitle = (game) => (game.title_says_more ? ts(game.title) : game.title);

// The server writes the day in English.
const installedOn = (game) => (LANG === "en" || !game.installed_time ? ts(game.installed_formatted)
  : tn(new Date(game.installed_time * 1000).toLocaleDateString(LOCALE, { dateStyle: "medium" })));

function renderStorageGames() {
  const container = document.getElementById("storage-games-list");
  if (!container) return;

  if (!state.storage.data || !state.storage.data.games) {
    container.innerHTML = `<div class="loading-state">${tr`Scanning storage telemetry...`}</div>`;
    return;
  }

  const games = visibleStorageGames();
  updateStorageBatchBar();  // how many of the selected games the filter hides

  // Sorting
  const sortBy = state.storage.sortBy;
  if (sortBy === "size_desc") {
    games.sort((a, b) => (b.total_bytes || 0) - (a.total_bytes || 0));
  } else if (sortBy === "size_asc") {
    games.sort((a, b) => (a.total_bytes || 0) - (b.total_bytes || 0));
  } else if (sortBy === "name_asc") {
    games.sort((a, b) => (a.title || "").localeCompare(b.title || ""));
  } else if (sortBy === "saves_desc") {
    games.sort((a, b) => (b.saves_bytes || 0) - (a.saves_bytes || 0));
  } else if (sortBy === "date_desc") {
    games.sort((a, b) => (b.installed_time || 0) - (a.installed_time || 0));
  }

  if (games.length === 0) {
    const none = state.storage.data.games.length === 0;
    container.innerHTML = `
      <div style="text-align:center; padding:48px 20px; color:var(--text-muted); background:var(--bg-card); border-radius:var(--radius-md); border:1px solid var(--border-subtle);">
        <p style="font-size:1.05rem; font-weight:600; color:var(--text-strong); margin-bottom:6px;">${none ? tr`Nothing is installed on this drive yet` : tr`No installed games match your search`}</p>
        <p style="font-size:0.85rem;">${none ? tr`Install something from Browse or Install File, or move a game here.` : tr`Clear the filter to see all games on this drive.`}</p>
      </div>
    `;
    return;
  }

  container.innerHTML = games.map(game => {
    const isSelected = state.storage.selectedPackages.has(game.package);
    const thumbUrl = game.thumbnail_url || "";
    const thumbHtml = thumbUrl
      ? `<img src="${escapeHtml(thumbUrl)}" class="storage-game-thumb" alt="" data-fallback>`
      : `<div class="storage-game-thumb" style="display:flex; align-items:center; justify-content:center; color:var(--accent-cyan);">
           <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
             <polygon points="12 2 2 7 12 12 22 7 12 2"></polygon>
             <polyline points="2 17 12 22 22 17"></polyline>
             <polyline points="2 12 12 17 22 12"></polyline>
           </svg>
         </div>`;

    return `
      <div class="storage-game-row ${isSelected ? 'selected' : ''}" 
           data-package="${escapeHtml(game.package)}"
           data-nav-key="storage:${escapeHtml(game.package)}"
           tabindex="0"
           role="checkbox"
           aria-checked="${isSelected}"
           onclick="toggleStorageGameSelection(${jsArg(game.package)})">
        <div class="storage-game-left">
          ${thumbHtml}
          <div class="storage-game-info">
            <div class="storage-game-title">${escapeHtml(storageTitle(game))}</div>
            <div class="storage-game-meta">
              <span class="storage-game-badge ${game.is_vr ? 'vr' : ''}">${game.is_vr ? tr`Quest VR` : tr`Flat`}</span>
              <span>•</span>
              <span class="storage-game-breakdown">
                ${tr`App: ${game.app_formatted} • Saves: ${game.saves_formatted} • Shaders: ${game.shaders_formatted}`}
              </span>
              <span>•</span>
              <span>${installedOn(game)}</span>
            </div>
          </div>
        </div>

        <div class="storage-game-right">
          <div class="storage-game-size">${tn(game.total_formatted)}</div>
          <div class="steam-checkbox-box" title="${tr`Select for uninstall`}">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor">
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
          </div>
        </div>
      </div>
    `;
  }).join("");

  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

function toggleStorageGameSelection(pkg) {
  if (state.storage.selectedPackages.has(pkg)) {
    state.storage.selectedPackages.delete(pkg);
  } else {
    state.storage.selectedPackages.add(pkg);
  }

  // Update DOM row
  const row = document.querySelector(`.storage-game-row[data-package="${CSS.escape(pkg)}"]`);
  if (row) {
    const isSelected = state.storage.selectedPackages.has(pkg);
    row.classList.toggle("selected", isSelected);
    row.setAttribute("aria-checked", isSelected ? "true" : "false");
  }

  updateStorageBatchBar();
}
window.toggleStorageGameSelection = toggleStorageGameSelection;

// Only what the list shows: the filter's hidden games are neither ticked nor unticked.
function toggleSelectAllStorageGames() {
  const games = visibleStorageGames();
  const selected = state.storage.selectedPackages;
  const all = games.every(g => selected.has(g.package));
  games.forEach(g => (all ? selected.delete(g.package) : selected.add(g.package)));

  renderStorageGames();
}
window.toggleSelectAllStorageGames = toggleSelectAllStorageGames;

function deselectAllStorageGames() {
  state.storage.selectedPackages.clear();
  document.querySelectorAll(".storage-game-row").forEach(r => {
    r.classList.remove("selected");
    r.setAttribute("aria-checked", "false");
  });
  updateStorageBatchBar();
}
window.deselectAllStorageGames = deselectAllStorageGames;

function updateStorageBatchBar() {
  const bar = document.getElementById("storage-batch-bar");
  const countEl = document.getElementById("batch-selected-count");
  const sizeEl = document.getElementById("batch-selected-size");
  const btnCount = document.getElementById("batch-uninstall-btn-count");
  const uninstallBtn = document.getElementById("batch-uninstall-btn");

  const count = state.storage.selectedPackages.size;
  let totalBytes = 0;

  if (state.storage.data && state.storage.data.games) {
    for (const g of state.storage.data.games) {
      if (state.storage.selectedPackages.has(g.package)) {
        totalBytes += (g.total_bytes || 0);
      }
    }
  }

  const formattedSize = formatBytes(totalBytes);

  if (countEl) countEl.textContent = countOf(count, "game");
  if (sizeEl) sizeEl.textContent = tn(formattedSize);
  const shown = visibleStorageGames();
  const hidden = count - shown.filter(g => state.storage.selectedPackages.has(g.package)).length;
  const hiddenEl = document.getElementById("batch-hidden-count");
  if (hiddenEl) hiddenEl.textContent = hidden ? tr`, ${hidden} hidden by the filter` : "";
  const selectAll = document.getElementById("storage-select-all-btn");
  if (selectAll) {
    const all = shown.length > 0 && count - hidden === shown.length;
    selectAll.textContent = !state.storage.searchQuery ? (all ? tr`Deselect All` : tr`Select All`)
      : all ? tr`Deselect Shown (${shown.length})` : tr`Select Shown (${shown.length})`;
    selectAll.disabled = !shown.length;
  }
  if (btnCount) btnCount.textContent = count;

  if (bar) {
    bar.classList.toggle("visible", count > 0);
    const nav = window.gamepadNav;
    if (!count && nav && bar.contains(nav.focusedElement)) nav.setFocus(document.querySelector(".storage-game-row") || nav.startingPoint());
  }

  if (uninstallBtn) {
    uninstallBtn.disabled = count === 0;
  }

  // Multi-Drive Batch Move Group
  const moveGroup = document.getElementById("batch-move-group");
  const moveSelect = document.getElementById("batch-move-target");
  if (moveGroup && moveSelect && state.storage.data && state.storage.data.devices) {
    const devices = state.storage.data.devices;
    const currentDevId = shownDriveId();
    const otherDevices = devices.filter(d => d.id !== currentDevId && d.supports_lepton !== false);
    if (otherDevices.length > 0 && count > 0) {
      moveGroup.style.display = "inline-flex";
      // Drawn again only when the drives changed: the chosen one must stay chosen.
      const options = otherDevices.map(d => `<option value="${escapeHtml(d.id)}">${tr`Move to ${escapeHtml(ts(d.name))}`}</option>`).join("");
      if (moveSelect.drawn !== options) {
        const chosen = moveSelect.value;
        moveSelect.innerHTML = moveSelect.drawn = options;
        if (otherDevices.some(d => d.id === chosen)) moveSelect.value = chosen;
      }
    } else {
      moveGroup.style.display = "none";
    }
  }
}

async function executeBatchMove() {
  const targetSelect = document.getElementById("batch-move-target");
  const target = ((state.storage.data && state.storage.data.devices) || []).find(d => targetSelect && d.id === targetSelect.value);
  const waiting = () => state.storage.data.games.filter(g => state.storage.selectedPackages.has(g.package) && !movingGames.has(g.package));
  if (!target || !state.storage.selectedPackages.size) return;

  const games = waiting();
  if (!games.length) {
    showToast(tr`These games are already being moved.`, "info");
    return;
  }
  const running = games.filter(g => (state.installed || []).some(i => i.package === g.package && i.is_running)).map(storageTitle);
  const what = games.length === 1 ? storageTitle(games[0]) : countOf(games.length, "game");
  if (!await confirmDialog(tr`Move ${what} to ${ts(target.name)}?`,
    [tr`${formatBytes(games.reduce((sum, g) => sum + (g.total_bytes || 0), 0))} to move, ${target.free_formatted} free there.`,
      !running.length ? "" : running.length === 1 ? tr`${running[0]} is running and will be stopped first.` : tr`${running.join(", ")} are running and will be stopped first.`,
      tr`Large games take several minutes.`].filter(Boolean).join(" "),
    { yes: tr`Move` })) return;
  const packages = waiting().map(g => g.package).filter(pkg => games.some(g => g.package === pkg));
  if (!packages.length) return;

  packages.forEach(pkg => movingGames.add(pkg));
  showToast(games.length === 1 ? tr`Moving ${what} to ${ts(target.name)}. The Storage tab shows how far it is.`
    : tr`Moving ${games.length} games to ${ts(target.name)}. The Storage tab shows how far it is.`, "info");
  try {
    await startMove("/api/storage/batch-move", { packages, target_device_id: target.id, device_id: shownDriveId() });
    deselectAllStorageGames();
  } catch (err) {
    packages.forEach(pkg => movingGames.delete(pkg));
    showToast(err.offline ? tr`FrameLoad does not answer. What is being moved shows here once it is back.` : err.message, "error");
  }
}
window.executeBatchMove = executeBatchMove;

function openBatchUninstallModal() {
  const count = state.storage.selectedPackages.size;
  if (count === 0) return;

  const modal = document.getElementById("batch-uninstall-modal");
  const preview = document.getElementById("modal-batch-games-preview");
  const countEl = document.getElementById("modal-batch-count");
  const reclaimEl = document.getElementById("modal-batch-reclaim");

  if (!modal || !state.storage.data) return;

  const selectedGames = state.storage.data.games.filter(g => state.storage.selectedPackages.has(g.package));
  const totalBytes = selectedGames.reduce((acc, g) => acc + (g.total_bytes || 0), 0);

  if (countEl) countEl.textContent = count;
  if (reclaimEl) reclaimEl.textContent = tn(formatBytes(totalBytes));

  if (preview) {
    preview.innerHTML = selectedGames.map(g => `
      <div class="batch-preview-row">
        <span class="batch-preview-row-title">${escapeHtml(storageTitle(g))}</span>
        <span class="batch-preview-row-size">${tn(g.total_formatted)}</span>
      </div>
    `).join("");
  }

  openDialog("batch-uninstall-modal", ".btn-secondary");
}
window.openBatchUninstallModal = openBatchUninstallModal;

function closeBatchModal() {
  closeDialog("batch-uninstall-modal");
}
window.closeBatchModal = closeBatchModal;

async function executeBatchUninstall() {
  const packages = Array.from(state.storage.selectedPackages);
  if (packages.length === 0) return;

  const keepSaves = document.getElementById("modal-confirm-keep-saves").checked;
  const btn = document.getElementById("modal-batch-confirm-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = tr`Uninstalling...`;
  }

  showToast(tr`Uninstalling ${packages.length} games...`, "info");

  try {
    const data = await apiPost("/api/storage/batch-uninstall",
      { packages: packages, keep_saves: keepSaves, device_id: shownDriveId() });
    const failed = (data.results || []).filter(r => !r.success);
    if (data.uninstalled_count) {
      showToast(data.uninstalled_count === 1 ? tr`Uninstalled 1 game. Reclaimed ${data.reclaimed_formatted}.`
        : tr`Uninstalled ${data.uninstalled_count} games. Reclaimed ${data.reclaimed_formatted}.`, "success");
    }
    if (failed.length) {
      const hint = failed.some(r => r.backup_failed) ? ` ${tr`Untick the save backup to uninstall without one.`}` : "";
      showToast((failed.length === 1 ? ts(failed[0].error)
        : tr`${failed.length} games were not uninstalled (${failed.map(r => r.title || r.package).join(", ")}). ${ts(failed[0].error)}`) + hint, "error");
    }
    (data.results || []).filter(r => r.warning).forEach(r => showToast(ts(r.warning), "warning"));
    closeBatchModal();
    // Games kept because their backup failed stay selected, to try again without the backup.
    deselectAllStorageGames();
    failed.filter(r => r.backup_failed).forEach(r => state.storage.selectedPackages.add(r.package));
    loadStorageOverview();
    loadInstalled();
    loadSystemTelemetry();
    loadSteamStatus();
  } catch (err) {
    showToast(err.offline ? tr`FrameLoad does not answer. What was uninstalled shows here once it is back.` : err.message, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = tr`Uninstall & Free Space`;
    }
  }
}
window.executeBatchUninstall = executeBatchUninstall;

// Cache Cleaning Modals & Actions
function openCleanCacheModal() {
  const modal = document.getElementById("clean-cache-modal");
  const menu = document.getElementById("storage-dropdown-menu");
  if (menu) menu.classList.remove("open");

  if (!modal) return;
  const cacheData = state.storage.data ? state.storage.data.cache : null;
  const sizeEl = document.getElementById("clean-cache-size");
  if (sizeEl && cacheData) {
    sizeEl.textContent = tr`${cacheData.formatted} (${cacheData.file_count} files)`;
  }
  openDialog("clean-cache-modal", ".btn-primary");
}
window.openCleanCacheModal = openCleanCacheModal;

function closeCleanCacheModal() {
  closeDialog("clean-cache-modal");
}
window.closeCleanCacheModal = closeCleanCacheModal;

async function executeCleanCache() {
  closeCleanCacheModal();
  showToast(tr`Cleaning download cache...`, "info");
  try {
    const data = await apiPost("/api/storage/clean-cache", { clear_downloads: true, clear_shaders: false });
    showToast(tr`Cache cleaned! Reclaimed ${data.reclaimed_formatted}.`, "success");
    loadStorageOverview();
    loadSystemTelemetry();
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.executeCleanCache = executeCleanCache;

async function cleanShaderCaches() {
  const menu = document.getElementById("storage-dropdown-menu");
  if (menu) menu.classList.remove("open");

  if (!await confirmDialog(tr`Reset all shader caches?`,
    tr`Every game rebuilds its shaders the next time it starts, so the first minutes may stutter.`, { yes: tr`Reset` })) return;

  showToast(tr`Resetting Lepton shader caches...`, "info");
  try {
    const data = await apiPost("/api/storage/clean-cache", { clear_downloads: false, clear_shaders: true });
    showToast(tr`Shader caches cleared! Reclaimed ${data.reclaimed_formatted}.`, "success");
    loadStorageOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.cleanShaderCaches = cleanShaderCaches;

// ==========================================================================
// Updates Management (1-Click OTA & Game Updates)
// ==========================================================================

async function checkForUpdates(userTriggered = false) {
  const checkBtn = document.getElementById("btn-check-updates");
  if (checkBtn && userTriggered) {
    checkBtn.disabled = true;
    checkBtn.textContent = tr`Checking...`;
  }

  try {
    const data = await apiGet(userTriggered ? "/api/updates?force=1" : "/api/updates");
    const gamesError = (data.games && data.games.error) || "";
    // The server sends games as {updates_count, games: [...]}; everything here works with the list.
    const gameUpdates = Array.isArray(data.games) ? data.games : ((data.games && data.games.games) || []);
    data.games = gameUpdates;
    state.updates = data;

    // 1. App Update Banner & Telemetry Chip
    const appUpdate = data.app || {};
    const alertChip = document.getElementById("header-update-alert");
    const alertTag = document.getElementById("header-update-tag");
    const sysBadge = document.getElementById("sys-update-badge");
    const sysUpdateBtn = document.getElementById("btn-system-update");
    const sysVersion = document.getElementById("sys-version");

    if (sysVersion && appUpdate.current_version) {
      sysVersion.textContent = `v${appUpdate.current_version}`;
    }

    const topBanner = document.getElementById("app-update-top-banner");
    const topBannerVer = document.getElementById("top-banner-version");

    if (appUpdate.has_update) {
      if (alertChip) {
        alertChip.style.display = "inline-flex";
        if (alertTag) alertTag.textContent = `v${appUpdate.latest_version}`;
      }
      if (topBanner && topBannerVer) {
        topBannerVer.textContent = `v${appUpdate.latest_version}`;
        const isDismissed = sessionStorage.getItem(`dismissed_update_${appUpdate.latest_version}`);
        if (!isDismissed) {
          topBanner.style.display = "flex";
        }
      }
      if (sysBadge) {
        sysBadge.style.background = "rgb(var(--warn-rgb) / 0.15)";
        sysBadge.style.color = "var(--accent-amber)";
        sysBadge.textContent = tr`Update: v${appUpdate.latest_version}`;
      }
      if (sysUpdateBtn) sysUpdateBtn.style.display = "inline-flex";
    } else {
      if (alertChip) alertChip.style.display = "none";
      if (topBanner) topBanner.style.display = "none";
      if (sysBadge) {
        const unknown = !!appUpdate.error;
        sysBadge.style.background = unknown ? "rgb(var(--fg-rgb) / 0.08)" : "rgb(var(--ok-rgb) / 0.15)";
        sysBadge.style.color = unknown ? "var(--text-muted)" : "var(--accent-emerald)";
        sysBadge.textContent = unknown ? tr`Not Checked` : tr`Up to Date`;
        sysBadge.title = unknown ? tr`Could not check for updates: ${ts(appUpdate.error)}` : "";
      }
      if (sysUpdateBtn) sysUpdateBtn.style.display = "none";
    }

    // 2. Installed Game Updates Banner
    const updatesBanner = document.getElementById("library-updates-banner");
    const updatesCountEl = document.getElementById("library-updates-count");

    if (gameUpdates.length > 0) {
      if (updatesBanner) updatesBanner.style.display = "flex";
      if (updatesCountEl) updatesCountEl.textContent = countOf(gameUpdates.length, "Game Update");
    } else {
      if (updatesBanner) updatesBanner.style.display = "none";
    }

    // Refresh game cards to show badges and 1-click update buttons
    if (state.installed && state.installed.length > 0) {
      renderInstalledGrid();
    }

    if (userTriggered) {
      const appError = appUpdate.error && !appUpdate.has_update;
      if (appUpdate.has_update || gameUpdates.length > 0) {
        const app = appUpdate.has_update && `FrameLoad v${appUpdate.latest_version}`, games = gameUpdates.length && countOf(gameUpdates.length, "game");
        showToast(app && games ? tr`Updates available: ${app} and ${games}.` : tr`Updates available: ${app || games}.`, "info");
      }
      if (appError || gamesError) {
        showToast(!gamesError ? tr`Could not check for updates of FrameLoad. Check the internet connection, then try again.`
          : !appError ? tr`Could not check for updates of your games. Check the internet connection, then try again.`
            : tr`Could not check for updates of FrameLoad and your games. Check the internet connection, then try again.`, "warning");
      } else if (!appUpdate.has_update && !gameUpdates.length) {
        showToast(tr`FrameLoad and all installed games are up to date!`, "success");
      }
    }

  } catch (err) {
    console.error("Error checking for updates:", err);
    if (userTriggered) showToast(tr`Could not check for updates. ${err.message}`, "error");
  } finally {
    if (checkBtn && userTriggered) {
      checkBtn.disabled = false;
      checkBtn.innerHTML = `
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <polyline points="23 4 23 10 17 10"></polyline>
          <polyline points="1 20 1 14 7 14"></polyline>
          <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>
        </svg>
        ${tr`Check for Updates`}
      `;
    }
  }
}
window.checkForUpdates = checkForUpdates;

function openUpdateModal() {
  const modal = document.getElementById("update-modal");
  if (!modal) return;

  const appUpdate = (state.updates && state.updates.app) ? state.updates.app : {};
  const curVerEl = document.getElementById("modal-update-cur-ver");
  const newVerEl = document.getElementById("modal-update-new-ver");
  const notesEl = document.getElementById("modal-update-notes");

  if (curVerEl) curVerEl.textContent = `v${appUpdate.current_version || '1.0.0'}`;
  if (newVerEl) newVerEl.textContent = `v${appUpdate.latest_version || '1.0.1'}`;
  if (notesEl) {
    notesEl.textContent = appUpdate.release_notes || tr`Bug fixes, stability enhancements, and performance optimizations.`;
  }

  openDialog("update-modal", "#modal-update-confirm-btn");
}
window.openUpdateModal = openUpdateModal;

function closeUpdateModal() {
  closeDialog("update-modal");
}
window.closeUpdateModal = closeUpdateModal;

function dismissUpdateBanner() {
  const topBanner = document.getElementById("app-update-top-banner");
  if (topBanner) topBanner.style.display = "none";
  if (state.updates && state.updates.app && state.updates.app.latest_version) {
    sessionStorage.setItem(`dismissed_update_${state.updates.app.latest_version}`, "true");
  }
}
window.dismissUpdateBanner = dismissUpdateBanner;

async function triggerAppUpdate() {
  const btn = document.getElementById("modal-update-confirm-btn");
  const sysBtn = document.getElementById("btn-system-update");

  if (btn) {
    btn.disabled = true;
    btn.textContent = tr`Updating FrameLoad...`;
  }
  if (sysBtn) {
    sysBtn.disabled = true;
    sysBtn.textContent = tr`Updating...`;
  }

  showToast(tr`Downloading FrameLoad update...`, "info");

  // The update did not happen (nothing was restarted): the buttons work again for another try.
  const failed = (message) => {
    showToast(message, "error");
    if (btn) {
      btn.disabled = false;
      btn.textContent = tr`Update and Restart`;
    }
    if (sysBtn) {
      sysBtn.disabled = false;
      sysBtn.textContent = tr`Update Now`;
    }
  };
  let before;
  try {
    before = await runningServer(true);
    await apiPost("/api/updates/app");
  } catch (err) {
    failed(err.offline && before ? tr`FrameLoad stopped answering during the update. Reload this page in a minute to see which version runs.` : err.message);
    return;
  }
  waitForRestart(before);
}
window.triggerAppUpdate = triggerAppUpdate;

// Which FrameLoad answers: its version, and with `started` also since when its service runs (a git update can bring
// new code under the same version).
async function runningServer(started) {
  const { version } = await apiGet("/api/config");
  const unit = started ? (await apiGet("/api/system/log").catch(() => ({}))).unit || {} : {};
  return { version, started: unit.ExecMainStartTimestamp || "" };
}

// The update is in place and the service restarts in a moment. The page is loaded again as soon as the new FrameLoad
// answers, not after a fixed time: until then the browser would only show an error page.
async function waitForRestart(before) {
  const status = document.getElementById("restart-status");
  const progress = document.getElementById("restart-progress");
  connection.restarting = true;
  openDialog("restart-modal");
  closeUpdateModal();
  let gone = false;
  for (let second = 1; ; second++) {
    await new Promise(r => setTimeout(r, 1000));
    try {
      const now = await runningServer(second % 5 === 0);
      if (gone || now.version !== before.version || (now.started && now.started !== before.started)) {
        location.reload();
        return;
      }
    } catch (e) {
      gone = true;
    }
    if (second === 60) {
      progress.style.display = "none";
      status.textContent = gone
        ? tr`The new version is installed, but FrameLoad has not started again yet. This page opens it as soon as it answers. To see why it does not, run this in a terminal: journalctl --user -u frameload -n 50`
        : tr`The new version is installed, but FrameLoad still runs the old one. Restart it in a terminal: systemctl --user restart frameload`;
      document.getElementById("restart-actions").style.display = "flex";
    }
  }
}

async function updateGame(pkg) {
  showToast(tr`Queuing 1-click update for ${pkg}...`, "info");
  try {
    await apiPost("/api/updates/game", { package: pkg });
    showToast(tr`Game update added to download queue! Saves will be preserved.`, "success");
    pollDownloadsOnce();
    goToTab("downloads");  // to see its progress
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.updateGame = updateGame;

async function updateAllGames() {
  showToast(tr`Queuing 1-click updates for all games...`, "info");
  try {
    const data = await apiPost("/api/updates/all-games");
    showToast(tr`Queued ${data.queued_count} game updates!`, "success");
    pollDownloadsOnce();
    goToTab("downloads");
  } catch (err) {
    showToast(err.message, "error");
  }
}
window.updateAllGames = updateAllGames;

// --- Clean Uninstallation of FrameLoad App ---
function openUninstallAppModal() {
  const modal = document.getElementById("uninstall-app-modal");
  if (!modal) return;
  const input = document.getElementById("uninst-confirm-input");
  const btn = document.getElementById("uninst-submit-btn");
  if (input) {
    input.value = "";
    input.oninput = () => {
      if (btn) btn.disabled = (input.value.trim().toUpperCase() !== "UNINSTALL");
    };
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = tr`Confirm & Completely Remove`;
  }
  openDialog("uninstall-app-modal", ".btn-secondary");
}
window.openUninstallAppModal = openUninstallAppModal;

function closeUninstallAppModal() {
  closeDialog("uninstall-app-modal");
}
window.closeUninstallAppModal = closeUninstallAppModal;

async function executeUninstallApp() {
  const purgeGames = document.getElementById("uninst-purge-games")?.checked || false;
  const keepBackups = document.getElementById("uninst-keep-backups")?.checked || false;
  const btn = document.getElementById("uninst-submit-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = tr`Uninstalling & Cleaning...`;
  }

  const again = (message) => {
    showToast(message, "error");
    if (btn) {
      btn.disabled = false;
      btn.textContent = tr`Confirm & Completely Remove`;
    }
  };
  state.uninstalling = true;  // it forgets the paired devices too: this one still gets to see how it went
  const begun = Date.now();
  let details;
  try {
    const data = await apiPost("/api/system/uninstall-app", { confirm: "UNINSTALL", purge_games: purgeGames, keep_backups: keepBackups });
    details = (data.summary && data.summary.details) || [];  // what was kept, and what did not work
  } catch (err) {
    const quick = Date.now() - begun < 5000;
    let there = false;  // no answer: the request may have arrived, or not. A FrameLoad that still answers was not removed.
    for (let i = 0; err.offline && quick && i < 6; i++) {
      await new Promise(r => setTimeout(r, 1500));
      there = await apiGet("/api/config").then(() => true, (e) => !e.offline);
    }
    if (!err.offline || there) {
      state.uninstalling = false;
      again(err.offline ? tr`The uninstall did not start: FrameLoad is still running. Try again.` : err.message);
      return;
    }
    // It ended before it could answer, or removing many games took longer than the browser waits.
    connection.restarting = true;
    showUninstallPage(tr`FrameLoad Does Not Answer`,
      tr`The connection ended before FrameLoad could say whether everything was removed. If its folder ~/Applications/FrameLoad is still there in a few minutes, run its uninstaller in a terminal on the headset.`,
      "<code>bash ~/Applications/FrameLoad/uninstall.sh</code>");
    return;
  }
  connection.restarting = true;  // FrameLoad ends now: no answer any more is what is expected
  showUninstallPage(tr`FrameLoad Successfully Uninstalled`,
    tr`FrameLoad's background service, desktop entry, its own Steam shortcut and its data are removed. Installed games keep their Steam shortcuts unless you chose to delete them.`,
    (details.length ? `<strong>${tr`Please note:`}</strong><ul style="margin:6px 0 12px 20px; text-align:left;">${details.map(line => `<li>${escapeHtml(ts(line))}</li>`).join("")}</ul>` : "")
      + (keepBackups ? tr`Save game backups were kept in <code>~/.local/share/frameload/backups</code>.` : tr`All data and caches were removed.`),
    true);
}

function showUninstallPage(title, text, boxHtml, done = false) {
  polls.length = 0;
  document.body.innerHTML = `
    <div style="display:flex; flex-direction:column; align-items:center; justify-content:center; min-height:100vh; background:var(--bg); color:var(--text-strong); font-family:var(--font-ui); text-align:center; padding:24px;">
      <h1 style="color:${done ? "var(--ok)" : "var(--warn)"}; font-size:2rem; font-weight:800; margin-bottom:14px;">${title}</h1>
      <p style="color:var(--text-muted); max-width:520px; line-height:1.6; margin-bottom:24px; font-size:1rem;">${text}</p>
      <div style="background:rgb(var(--fg-rgb) / 0.04); border:1px solid rgb(var(--fg-rgb) / 0.1); border-radius:12px; padding:16px 24px; color:var(--text); font-size:0.9rem; margin-bottom:20px; overflow-wrap:anywhere;">${boxHtml}</div>
      ${done ? `<p style="color:var(--text-dim); font-size:0.85rem;">${tr`You may now safely close this window.`}</p>` : ""}
    </div>
  `;
}
window.executeUninstallApp = executeUninstallApp;

// ============================================================
// Mirror Manager
// ============================================================

async function loadMirrorStatus() {
  try {
    const data = await apiGet("/api/mirrors");
    const badge = document.getElementById("mirror-status-badge");
    const text = document.getElementById("mirror-status-text");
    const url = document.getElementById("mirror-modal-url");
    const count = document.getElementById("mirror-modal-count");
    const clearBtn = document.getElementById("btn-clear-mirror");
    const check = document.getElementById("mirror-enabled-check");
    const testBtns = ["btn-test-mirror", "btn-modal-test"].map(id => document.getElementById(id)).filter(Boolean);

    state.mirrorEnabled = data.enabled === true;
    state.mirrorGames = data.catalog_game_count;
    updateCatalogHint();
    if (check) {
      check.checked = state.mirrorEnabled;
      // A paired PC or phone can only turn it off (the server refuses the rest).
      check.disabled = !state.mirrorEnabled && document.documentElement.dataset.remote === "1";
    }
    testBtns.forEach(btn => { btn.disabled = !state.mirrorEnabled; });
    if (clearBtn) clearBtn.style.display = data.has_custom_mirror ? "" : "none";
    if (state.mirrorEnabled) {
      if (badge) {
        badge.textContent = tr`On`;
        badge.style.background = "rgb(var(--accent-rgb) / 0.12)";
        badge.style.color = "var(--accent-cyan)";
        badge.style.border = "1px solid rgb(var(--accent-rgb) / 0.3)";
      }
      if (text) text.textContent = tr`On: ${data.active_base_url}`;
      if (url) url.textContent = data.active_base_url;
    } else {
      if (badge) {
        badge.textContent = tr`Off`;
        badge.style.background = "rgb(var(--fg-rgb) / 0.08)";
        badge.style.color = "var(--text-muted)";
        badge.style.border = "none";
      }
      if (text) text.textContent = data.has_custom_mirror ? tr`Off. The mirror config you applied is kept.` : "";
      if (url) url.textContent = tr`Off`;
    }
    if (count) count.textContent = tr`${data.catalog_game_count.toLocaleString(LOCALE)} games`;
  } catch (e) {
    console.warn("Mirror status load failed:", e);
  }
}

// The one switch for the VR game mirror. It is off until the player turns it on here.
let mirrorSwitching = false;
async function setMirrorEnabled(enabled) {
  const check = document.getElementById("mirror-enabled-check");
  if (mirrorSwitching) {  // a second press while the first is on its way; disabling the box would drop its focus
    if (check) check.checked = !enabled;
    return;
  }
  mirrorSwitching = true;
  try {
    const data = await apiPost("/api/mirrors/enabled", { enabled });
    if (data.saved === false) showToast(`${tr`The VR game mirror is off.`}${canceledDownloads(data)} ${ts(data.message)}`, "warning");
    else showToast(data.enabled ? tr`The VR game mirror is on. Press Sync Catalog in Browse to load its games.`
      : `${tr`The VR game mirror is off.`}${canceledDownloads(data)}`, "success");
  } catch (e) {
    if (check) check.checked = !enabled;
    showToast(tr`Error: ${e.message}`, "error");
  } finally {
    mirrorSwitching = false;
  }
  await mirrorChanged();
}

function canceledDownloads(data) {
  const n = data.canceled_downloads || 0;
  return n ? ` ${n === 1 ? tr`1 download was canceled.` : tr`${n} downloads were canceled.`}` : "";
}

// After the mirror was turned on or off, or its config changed: every place that shows its games.
async function mirrorChanged() {
  await loadMirrorStatus();
  if (state.catalog.kind !== "flat") loadCatalog();
  checkForUpdates(false);
}

function showMirrorManager() {
  openSystemCard("mirror-enabled-check");
}

// Opens System at the card a control is in, with the focus on that control.
function openSystemCard(id) {
  goToTab("system");
  const control = document.getElementById(id);
  if (!control) return;
  const card = control.closest(".sys-card");  // one that is too long for the window (the self-test's list) from its beginning
  const show = () => card.scrollIntoView({ block: card.offsetHeight > innerHeight * 0.75 ? "start" : "center" });
  show();
  const loading = new ResizeObserver(show);  // the cards above it still load and push it down
  loading.observe(document.getElementById("tab-system"));
  const settled = () => loading.disconnect();
  setTimeout(settled, 1500);
  ["wheel", "pointerdown", "keydown"].forEach(e => window.addEventListener(e, settled, { once: true, passive: true }));
  control.focus({ preventScroll: true });
  if (window.gamepadNav && window.gamepadNav.setFocus) window.gamepadNav.setFocus(control);  // A presses it
}
window.openSystemCard = openSystemCard;

function browseFlatApps() {
  const select = document.getElementById("catalog-kind-select");
  if (!select) return;
  select.value = "flat";
  select.dispatchEvent(new Event("change"));
}

function openMirrorModal() {
  openDialog("mirror-modal", "#mirror-config-input");
  loadMirrorStatus();
  checkRcloneStatus();
}

function closeMirrorModal() {
  closeDialog("mirror-modal");
}

async function checkRcloneStatus() {
  const statusText = document.getElementById("rclone-status-text");
  const installBtn = document.getElementById("btn-install-rclone");
  const bar = document.getElementById("rclone-status-bar");
  try {
    await apiGet("/api/mirrors");
    if (statusText) statusText.textContent = tr`rclone: ready (installs itself on the first sync)`;
    if (bar) {
      bar.style.background = "rgb(var(--accent-rgb) / 0.05)";
      bar.style.borderColor = "rgb(var(--accent-rgb) / 0.15)";
      statusText.style.color = "var(--accent-cyan)";
    }
    if (installBtn) installBtn.style.display = "none";
  } catch (e) {
    if (statusText) statusText.textContent = tr`⚙️ rclone status unknown`;
    if (installBtn) installBtn.style.display = "";
  }
}

async function installRclone() {
  const btn = document.getElementById("btn-install-rclone");
  const statusText = document.getElementById("rclone-status-text");
  if (btn) { btn.disabled = true; btn.textContent = tr`Installing...`; }
  if (statusText) statusText.textContent = tr`⬇️ Downloading rclone...`;
  try {
    await apiPost("/api/mirrors/install-rclone");
    if (statusText) statusText.textContent = tr`rclone installed.`;
    if (btn) btn.style.display = "none";
    showToast(tr`rclone installed successfully`, "success");
  } catch (e) {
    const said = (e.data.messages || []).map(m => ts(m)).join("; ");
    if (statusText) statusText.textContent = tr`⚠️ Install failed: ${said || e.message}`;
    if (btn) { btn.disabled = false; btn.textContent = tr`Retry`; }
  }
}

async function applyMirrorConfig() {
  const input = document.getElementById("mirror-config-input");
  const btn = document.getElementById("btn-apply-mirror");

  if (!input || !input.value.trim()) {
    showToast(tr`Paste your vrp-public.json config first`, "error");
    return;
  }

  let config;
  try {
    config = JSON.parse(input.value.trim());
  } catch (e) {
    showToast(tr`Invalid JSON — check your config format`, "error");
    return;
  }

  if (!config.baseUri) {
    showToast(tr`Config must contain a 'baseUri' field`, "error");
    return;
  }

  if (btn) { btn.disabled = true; btn.textContent = tr`Applying...`; }

  try {
    const data = await apiPost("/api/mirrors/apply", config);
    showToast(tr`Mirror configured: ${data.base_url}`, "success");
    showMirrorResult(`${ts(data.message)} ${tr`Press Sync Catalog in Browse to load the games.`}`, true);
    mirrorChanged();
  } catch (e) {
    showToast(e.message, "error");
    showMirrorResult(`❌ ${e.message}`, false);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = tr`Apply Config`; }
  }
}

// The line under the mirror dialog's fields: ok is true, false, or null while it is still asking.
function showMirrorResult(text, ok) {
  const el = document.getElementById("mirror-test-result");
  if (!el) return;
  const tone = ok === null ? "--warn-rgb" : ok ? "--accent-rgb" : "--danger-rgb";
  el.style.display = "block";
  el.style.background = `rgb(var(${tone}) / 0.08)`;
  el.style.border = `1px solid rgb(var(${tone}) / 0.3)`;
  el.style.color = ok === null ? "var(--accent-amber)" : ok ? "var(--accent-cyan)" : "var(--danger-text)";
  el.textContent = text;
}

async function testMirrorFromModal() {
  const btn = document.getElementById("btn-modal-test");
  if (btn) { btn.disabled = true; btn.textContent = tr`Testing...`; }
  showMirrorResult(tr`⌛ Connecting...`, null);

  try {
    const data = await apiPost("/api/mirrors/test");
    showMirrorResult(ts(data.message), true);
    showToast(tr`Mirror connection OK!`, "success");
  } catch (e) {
    showMirrorResult(`❌ ${e.message}`, false);
    showToast(e.message, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = tr`Test Connection`; }
  }
}

async function testMirrorConnection() {
  const btn = document.getElementById("btn-test-mirror");
  if (btn) { btn.disabled = true; btn.textContent = tr`Testing...`; }
  try {
    showToast(ts((await apiPost("/api/mirrors/test")).message), "success");
  } catch (e) {
    showToast(e.message, "error");
  } finally {
    if (btn) { btn.disabled = !state.mirrorEnabled; btn.textContent = tr`Test Connection`; }
  }
}

async function clearMirrorConfig() {
  if (!await confirmDialog(tr`Remove your mirror config?`, tr`The VR game mirror is turned off as well, and downloads still coming from it are canceled.`,
    { yes: tr`Remove`, danger: true })) return;
  try {
    const data = await apiPost("/api/mirrors/clear", {});
    showToast((ts(data.message) || tr`Mirror cleared`) + canceledDownloads(data), data.saved === false ? "warning" : "success");
    mirrorChanged();
    const resultEl = document.getElementById("mirror-test-result");
    if (resultEl) resultEl.style.display = "none";
    closeMirrorModal();
  } catch (e) {
    showToast(tr`Error: ${e.message}`, "error");
  }
}

// Load mirror status on init
document.addEventListener("DOMContentLoaded", () => {
  loadMirrorStatus();
});

// Expose globally
window.setMirrorEnabled = setMirrorEnabled;
window.showMirrorManager = showMirrorManager;
window.browseFlatApps = browseFlatApps;
window.openMirrorModal = openMirrorModal;
window.closeMirrorModal = closeMirrorModal;
window.applyMirrorConfig = applyMirrorConfig;
window.testMirrorFromModal = testMirrorFromModal;
window.testMirrorConnection = testMirrorConnection;
window.installRclone = installRclone;
window.clearMirrorConfig = clearMirrorConfig;

// === Per-game settings (Lepton + FrameBridge) ===
// The dialog is built from the server's schema, so every control maps to a setting the headset reads.
state.tuningTarget = null;
state.tuningSchema = null;
state.tuningPresets = null;
state.tuningInfo = null;

async function loadTuningSchema() {
  if (state.tuningSchema) return;
  const data = await apiGet("/api/tuning/presets");
  state.tuningSchema = data.schema || [];
  state.tuningPresets = data.presets || {};
}

function tuningInputId(key) {
  return `tune-${key}`;
}

function formatTuningValue(spec, value) {
  if (spec.type === "range") return tn(`${Number(value).toFixed(2)}${spec.unit || ""}`);
  if (spec.type === "bool") return value ? tr`On` : tr`Off`;
  const choice = (spec.choices || []).find(c => String(c.value) === String(value));
  return choice ? tuningLabel(choice.label) : String(value);
}

// A choice or a preset that is only a number ("90 Hz") is not in the list of texts.
function tuningLabel(label) {
  return /^\d/.test(label) ? tn(label) : ts(label);
}

function recommendedText(spec, value) {
  if (spec.type === "range") return figure(value);
  return formatTuningValue(spec, value);
}

// "Recommended" on a setting the compatibility list sets for this game; "Your own" when the game overrides it.
function tuningRecommendTag(spec) {
  const info = state.tuningInfo || {};
  const rec = info.recommended || {};
  if (info.target === "__global__" || !(spec.key in rec)) return "";
  const own = (info.own_keys || []).includes(spec.key) && String(info[spec.key]) !== String(rec[spec.key]);
  const what = recommendedText(spec, rec[spec.key]);
  return own
    ? `<span class="badge tuning-rec-tag own" title="${escapeHtml(tr`The compatibility list recommends: ${what}`)}">${tr`Your own`}</span>`
    : `<span class="badge tuning-rec-tag" title="${tr`From the compatibility list`}">${tr`Recommended`}</span>`;
}

function recommendedSummary(info) {
  const rec = info.recommended || {};
  return Object.keys(rec).map(key => {
    const spec = (state.tuningSchema || []).find(s => s.key === key);
    if (!spec) return null;
    return `${ts(spec.title)}: ${recommendedText(spec, rec[key])}`;
  }).filter(Boolean);
}

async function restoreRecommendedTuning() {
  const pkg = (state.tuningInfo || {}).target;
  if (!pkg || pkg === "__global__") return;
  const ok = await confirmDialog(tr`Restore recommended settings?`,
    tr`This game drops its own settings and uses the defaults under System plus what the compatibility list recommends for it. Automatic quality begins again, too.`,
    { yes: tr`Restore` });
  if (!ok) return;
  try {
    await apiPost("/api/installed/tuning/restore", { package: pkg });
    showToast(tr`Recommended settings restored`, "success");
    await openTuningModal(pkg);
  } catch (e) {
    showToast(tr`Could not restore: ${e.message}`, "error");
  }
}

function renderTuningControl(spec, value, inactive) {
  const id = tuningInputId(spec.key);
  const named = `aria-labelledby="${id}-title" aria-describedby="${id}-note"`;
  let control = "";
  if (spec.type === "choice") {
    control = `<select id="${id}" ${named} class="select-styled" onchange="onTuningInput('${spec.key}')">` +
      spec.choices.map(c => `<option value="${escapeHtml(c.value)}" ${String(c.value) === String(value) ? "selected" : ""}>${escapeHtml(tuningLabel(c.label))}</option>`).join("") +
      `</select>`;
  } else if (spec.type === "range") {
    control = `<input type="range" id="${id}" ${named} class="tuning-range-slider" min="${spec.min}" max="${spec.max}" step="${spec.step}" value="${escapeHtml(value)}" oninput="onTuningInput('${spec.key}')">`;
  } else {
    control = `<label class="tuning-toggle"><input type="checkbox" id="${id}" ${named} ${value ? "checked" : ""} onchange="onTuningInput('${spec.key}')"><span>${tr`Enabled`}</span></label>`;
  }
  return `
    <div class="tuning-card${inactive ? " inactive" : ""}" data-key="${spec.key}">
      <div class="tuning-card-header">
        <span id="${id}-title" class="tuning-card-title">${escapeHtml(ts(spec.title))}</span>
        ${tuningRecommendTag(spec)}
        ${spec.type === "range" ? `<span id="${id}-val" class="tuning-card-val">${escapeHtml(formatTuningValue(spec, value))}</span>` : ""}
      </div>
      ${control}
      <p id="${id}-note" class="tuning-micro-note">${escapeHtml(ts(spec.description))}</p>
    </div>`;
}

function readTuningValue(spec) {
  const el = document.getElementById(tuningInputId(spec.key));
  if (!el) return undefined;
  if (spec.type === "bool") return el.checked;
  if (spec.type === "range") return parseFloat(el.value);
  return typeof spec.default === "number" ? Number(el.value) : el.value;
}

function onTuningInput(key) {
  const spec = (state.tuningSchema || []).find(s => s.key === key);
  const label = document.getElementById(`${tuningInputId(key)}-val`);
  if (spec && label) label.textContent = formatTuningValue(spec, readTuningValue(spec));
  refreshTuningPresetChips();
}

// A preset is lit whenever the form holds all of its values, so several can be (Sharper and 120 Hz).
function tuningPresetActive(preset) {
  return Object.entries(preset.settings).every(([key, value]) => {
    const spec = (state.tuningSchema || []).find(s => s.key === key);
    return spec && readTuningValue(spec) === value;
  });
}

function refreshTuningPresetChips() {
  document.querySelectorAll(".tuning-preset-chip").forEach(chip => {
    const preset = (state.tuningPresets || {})[chip.dataset.preset];
    const on = !!preset && tuningPresetActive(preset);
    chip.classList.toggle("active", on);
    chip.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

// What automatic quality and the learnt refresh rate do for a game (quality.py, sessions.learn_refresh_rate).
function autoQualitySummary(info) {
  const parts = [];
  const auto = info.auto_quality || {};
  if (info.display_rate) {
    parts.push(info.refresh_rate ? tr`Runs at ${info.display_rate} Hz (your setting).`
      : auto.rate_cap && info.game_refresh_rate > info.display_rate
        ? tr`Runs at ${info.display_rate} Hz: it asked for ${info.game_refresh_rate} Hz but could not keep up.`
        : tr`Runs at ${info.display_rate} Hz, the rate the game asks for.`);
  }
  if (auto.note) {
    const own = (info.own_keys || []).includes("scale");
    parts.push(own ? tr`Automatic quality: ${ts(auto.note)} (your own resolution setting wins).` : tr`Automatic quality: ${ts(auto.note)}.`);
  }
  return parts.join(" ");
}

function visibleTuningSpecs(info, isGlobal) {
  return (state.tuningSchema || []).filter(spec => isGlobal || spec.scope === (info.is_vr ? "vr" : "flat"));
}

async function openTuningModal(pkg) {
  const modal = document.getElementById("tuning-modal");
  const body = document.getElementById("tuning-body");
  if (!modal || !body) return;
  state.tuningTarget = pkg;
  const isGlobal = pkg === "__global__";

  let info;
  try {
    await loadTuningSchema();
    info = await apiGet(isGlobal ? "/api/tuning/global" : `/api/installed/tuning/${encodeURIComponent(pkg)}`);
  } catch (err) {
    if (state.tuningTarget === pkg) showToast(tr`Could not load settings: ${err.message}`, "error");
    return;
  }
  if (state.tuningTarget !== pkg) return;  // another game's settings were asked for meanwhile
  state.tuningInfo = { ...info, target: pkg };  // the form below is this game's, whatever is asked for next

  document.getElementById("tuning-modal-title").textContent = isGlobal ? tr`Default settings for all games` : tr`${info.title} - Settings`;
  document.getElementById("tuning-modal-subtitle").textContent = isGlobal ? tr`Used by every game that has no setting of its own` : pkg;
  const badge = document.getElementById("tuning-modal-engine-badge");
  if (badge) badge.textContent = isGlobal ? tr`Defaults` : !info.is_vr ? tr`2D app` : info.engine === "Unknown" ? tr`Unknown` : info.engine || "VR";

  if (!isGlobal && !info.configurable) {
    body.innerHTML = `<p class="tuning-micro-note">${tr`These settings apply to Android apps running in Lepton. Windows and Linux apps have none.`}</p>`;
    document.getElementById("tuning-presets").style.display = "none";
    document.getElementById("btn-save-tuning").style.display = "none";
    openDialog("tuning-modal");
    return;
  }
  document.getElementById("btn-save-tuning").style.display = "";
  const restore = document.getElementById("btn-restore-tuning");
  if (restore) restore.style.display = isGlobal ? "none" : "";

  const specs = visibleTuningSpecs(info, isGlobal);
  const bridgeSpecs = specs.filter(s => s.needs_framebridge);
  const leptonSpecs = specs.filter(s => !s.needs_framebridge);
  const bridgeInactive = !isGlobal && !info.framebridge;
  const requirement = info.hand_tracking_requirement || "none";

  let html = "";
  if (!isGlobal) {
    html += `<div id="tuning-compat"></div>`;
    const rec = recommendedSummary(info);
    if (rec.length) {
      html += `<p class="tuning-section-note">${escapeHtml(tr`The compatibility list recommends for this game: ${rec.join(", ")}. These apply unless you change them here.`)}</p>`;
    }
    const auto = autoQualitySummary(info);
    if (auto) html += `<p class="tuning-section-note">${escapeHtml(auto)}</p>`;
  } else {
    html += `<h3 class="tuning-section-title">${tr`Automatic quality`}</h3>
      <label class="tuning-toggle"><input type="checkbox" id="tuning-auto-quality"${info.auto_quality !== false ? " checked" : ""}>
      <span>${tr`After each session, raise a game's resolution when it kept its frame rate with graphics power to spare, and lower it (or the refresh rate) when it could not. A game's own settings always win.`}</span></label>`;
  }
  if (leptonSpecs.length) {
    html += `<h3 class="tuning-section-title">${isGlobal || info.is_vr ? "Lepton" : tr`Window`}</h3>
      <div class="tuning-grid">${leptonSpecs.map(s => renderTuningControl(s, info[s.key], false)).join("")}</div>`;
  }
  if (bridgeSpecs.length) {
    const note = isGlobal
      ? tr`Read by games ported with FramePort (they contain the FrameBridge adapter). Other games ignore them.`
      : bridgeInactive
        ? tr`This build has no FrameBridge adapter, so nothing reads these settings. They take effect once you install a FramePort-ported build of the game.`
        : requirement === "required"
          ? tr`This game requires hand tracking. On the Frame the hand skeleton comes from the controllers' finger sensors, so keep holding them.`
          : tr`Read by the FrameBridge adapter inside this game.`;
    html += `<h3 class="tuning-section-title">${tr`Game (FrameBridge)`}</h3>
      <p class="tuning-section-note${bridgeInactive ? " warn" : ""}">${escapeHtml(note)}</p>
      <div class="tuning-grid">${bridgeSpecs.map(s => renderTuningControl(s, info[s.key], bridgeInactive)).join("")}</div>`;
  }
  body.innerHTML = html;
  if (!isGlobal) renderCompatNotice(document.getElementById("tuning-compat"), info.compat);

  const presets = document.getElementById("tuning-presets");
  if (presets) {
    const show = bridgeSpecs.length > 0 && !bridgeInactive;
    presets.style.display = show ? "" : "none";
    presets.innerHTML = show ? Object.values(state.tuningPresets || {}).map(p =>
      `<button type="button" class="tuning-preset-chip" data-preset="${escapeHtml(p.id)}" aria-pressed="false" title="${escapeHtml(ts(p.description))}" onclick="selectTuningPreset('${p.id}')">${escapeHtml(tuningLabel(p.name))}</button>`).join("") : "";
    refreshTuningPresetChips();
  }

  openDialog("tuning-modal");
}

function closeTuningModal() {
  closeDialog("tuning-modal");
}

function openGlobalTuningModal() {
  openTuningModal("__global__");
}

// Sets only the preset's own values, so it adds to the others; pressing a lit preset turns it off
// (its settings go back to the built-in defaults).
function selectTuningPreset(presetId) {
  const preset = (state.tuningPresets || {})[presetId];
  if (!preset) return;
  const off = presetId !== "default" && tuningPresetActive(preset);
  Object.entries(preset.settings).forEach(([key, value]) => {
    const spec = state.tuningSchema.find(s => s.key === key);
    const el = document.getElementById(tuningInputId(key));
    if (!spec || !el) return;
    const next = off ? spec.default : value;
    if (spec.type === "bool") el.checked = !!next; else el.value = next;
    onTuningInput(key);
  });
}

async function saveGameTuningFromModal() {
  const btn = document.getElementById("btn-save-tuning");
  const target = (state.tuningInfo || {}).target;  // whose settings the form holds
  if (!target) return;
  const isGlobal = target === "__global__";
  // Every visible value is sent. For a game the server keeps only those that differ from the defaults,
  // so the defaults go on reaching the settings left as they were.
  const settings = {};
  visibleTuningSpecs(state.tuningInfo, isGlobal).forEach(spec => {
    const value = readTuningValue(spec);
    if (value !== undefined) settings[spec.key] = value;
  });

  if (btn) { btn.disabled = true; btn.textContent = tr`Saving...`; }
  try {
    const autoBox = document.getElementById("tuning-auto-quality");
    if (isGlobal) await apiPost("/api/tuning/global", { settings, auto_quality: autoBox ? autoBox.checked : true });
    else await apiPost("/api/installed/tuning", { package: target, settings });
    showToast(isGlobal ? tr`Default settings saved.` : tr`Settings saved. They apply the next time the game starts.`, "success");
    if ((state.tuningInfo || {}).target === target) closeTuningModal();
    loadInstalled();
    loadHandStatus();
  } catch (err) {
    showToast(tr`The settings were not saved. ${err.message}`, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = tr`Save`; }
  }
}

window.openTuningModal = openTuningModal;
window.closeTuningModal = closeTuningModal;
window.openSettingsModal = openTuningModal;
window.openGlobalTuningModal = openGlobalTuningModal;
window.selectTuningPreset = selectTuningPreset;
window.onTuningInput = onTuningInput;
window.saveGameTuningFromModal = saveGameTuningFromModal;

// === Quest game porting (FramePort on this headset) and self-test ===
state.porting = { status: null, jobId: null, timer: null, launchAfter: null };

async function loadPortingStatus() {
  const badge = document.getElementById("porting-badge");
  const detail = document.getElementById("porting-detail");
  const setupBtn = document.getElementById("btn-porting-setup");
  const logBtn = document.getElementById("btn-porting-log");
  if (!badge) return null;
  try {
    const st = await apiGet("/api/porting/status").catch(answerOf);  // its `error` is why FramePort did not run
    state.porting.status = st;
    const ready = st.installed && st.tools_ready;
    const settingUp = st.job && st.job.kind !== "port";
    badge.textContent = settingUp ? (st.job.kind === "update" ? tr`Updating...` : tr`Setting up...`)
      : st.job ? tr`Porting...` : ready ? tr`Ready` : st.setup_error ? tr`Setup failed` : st.auto_setup ? tr`Sets up by itself` : tr`Not set up`;
    badge.style.color = ready ? "var(--accent-emerald)" : "var(--text-muted)";
    const waiting = (st.pending || []).map(g => g.title);
    const parts = [];
    if (st.installed) parts.push(ready ? tr`FramePort ${st.version} with Java, OVRPort and apksigner.` : tr`FramePort ${st.version}; its tools still need to be downloaded.`);
    if (st.limited) parts.push(ts(st.limited));
    if (!ready && !st.job && st.setup_error) parts.push(tr`The last setup attempt failed: ${ts(st.setup_error)} FrameLoad tries again later, or press Set Up Now.`);
    else if (!ready && !st.job && st.auto_setup) parts.push(tr`The tools are downloaded in the background shortly after FrameLoad starts, or as soon as a game needs them.`);
    if (waiting.length) parts.push(tr`Waiting to be ported after setup: ${waiting.join(", ")}.`);
    if (st.ignored_command) parts.push(tr`config.json names a FramePort program under porting.frameport_cli (${st.ignored_command}). It is not used any more. If you set it yourself, rename it to porting.frameport_command. If you did not, remove the devices you do not know under Phone & PC Access.`);
    if (detail) detail.textContent = parts.join(" ");
    const autoCheck = document.getElementById("porting-auto-check");
    if (autoCheck) autoCheck.checked = st.auto !== false;
    const setupCheck = document.getElementById("porting-setup-check");
    if (setupCheck) setupCheck.checked = st.auto_setup !== false;
    if (setupBtn) {
      setupBtn.style.display = ready ? "none" : "";
      setupBtn.disabled = !!st.job;
    }
    if (st.job) {
      state.porting.jobId = st.job.id;
      if (logBtn) logBtn.style.display = "";
    }
    return st;
  } catch (e) {
    badge.textContent = tr`Unavailable`;
    return null;
  }
}

function openPortingModal() {
  openDialog("porting-modal", "#porting-modal-close");
  pollPortingJob();
}

// Closing only hides the dialog: the job keeps running and FrameLoad keeps following it.
function closePortingModal() {
  closeDialog("porting-modal");
}

function formatElapsed(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`;
}

function togglePortingDetails(show) {
  const log = document.getElementById("porting-modal-log");
  const btn = document.getElementById("porting-modal-details");
  if (!log) return;
  const open = typeof show === "boolean" ? show : log.style.display === "none";
  log.style.display = open ? "" : "none";
  if (btn) btn.textContent = open ? tr`Hide Details` : tr`Show Details`;
  if (open) log.scrollTop = log.scrollHeight;
}
window.togglePortingDetails = togglePortingDetails;

function portingJobGame(job) {
  const game = (state.installed || []).find(g => g.package === job.package);
  return game ? game.title : job.package;
}

function portingJobTitle(job) {
  if (job.kind === "setup") return tr`Getting the porting tools`;
  if (job.kind === "update") return tr`Updating the porting tools`;
  return job.package ? tr`Porting ${portingJobGame(job)}` : tr`Porting the games that need it`;
}

// The same once it has ended.
function portingJobEnded(job) {
  const game = portingJobGame(job), error = portingJobError(job);
  if (job.status === "done") {
    return job.kind === "setup" ? tr`Getting the porting tools: finished.` : job.kind === "update" ? tr`Updating the porting tools: finished.`
      : job.package ? tr`Porting ${game}: finished.` : tr`Porting the games that need it: finished.`;
  }
  return job.kind === "setup" ? tr`Getting the porting tools failed: ${error}` : job.kind === "update" ? tr`Updating the porting tools failed: ${error}`
    : job.package ? tr`Porting ${game} failed: ${error}` : tr`Porting the games that need it failed: ${error}`;
}

function portingJobError(job) {
  return job.cutOff ? tr`FrameLoad was restarted before this was done. Start it again if it does not begin again by itself in a few minutes.`
    : ts(job.error) || tr`Unknown error`;
}

function renderPortingJob(job) {
  const el = id => document.getElementById(`porting-modal-${id}`);
  if (!el("title")) return;
  const active = job.status === "running" || job.status === "queued";
  const percent = job.status === "done" ? 100 : Math.max(0, Math.min(99, job.progress || 0));
  const title = portingJobTitle(job);

  state.activity.port = active ? {
    label: job.kind === "port" && job.package ? title : job.kind === "port" ? tr`Porting` : tr`Getting porting tools`,
    percent, queued: job.status === "queued",
  } : null;
  renderShellStatus();

  // The header chip shows the job while the dialog is closed.
  const chip = document.getElementById("header-porting");
  if (chip) {
    chip.style.display = active ? "" : "none";
    chip.textContent = job.status === "queued" ? tr`Porting: waiting`
      : job.kind === "port" ? tr`Porting ${percent}%` : tr`Porting tools ${percent}%`;
  }

  el("title").textContent = title;
  const look = job.status === "error" ? "failed" : job.status;  // a job that fails ends as "error"
  el("icon").className = `job-icon ${look}`;
  el("bar").className = `job-bar ${look}`;
  el("bar").setAttribute("aria-valuenow", percent);
  el("fill").style.width = `${job.status === "queued" ? 100 : percent}%`;
  el("percent").textContent = job.status === "queued" ? tr`Waiting` : `${percent}%`;
  el("elapsed").textContent = job.status === "queued" ? "" : formatElapsed(job.elapsed);
  el("close").textContent = active ? tr`Run in Background` : tr`Close`;

  const ported = (job.result && job.result.ported) || [];
  const label = ts(job.result && job.result.compat && job.result.compat.label) || tr`Ready`;
  el("status").textContent = job.status === "queued" ? tr`Waiting for another porting job to finish.`
    : job.status === "running"
      ? (state.porting.launchAfter ? tr`The game starts by itself when this is done. You can close this window.`
        : tr`This takes a few minutes. You can close this window; it keeps going.`)
      : job.status === "error" ? tr`This did not work.`
        : job.kind === "port" ? tr`${label}. The game is in your library.`
          : ported.length ? tr`The porting tools are ready. Ported with them: ${countOf(ported.length, "waiting game")}.`
            : tr`The porting tools are ready.`;

  // Steps and result change rarely; rebuilding them on every poll would steal the focus.
  const signature = `${job.id}:${job.status}:${job.step}:${state.porting.launchAfter || ""}`;
  if (state.porting.rendered !== signature) {
    state.porting.rendered = signature;
    el("steps").innerHTML = (job.steps || []).map((text, i) => {
      const st = job.status === "done" ? "done" : job.status === "queued" ? "todo"
        : i < job.step ? "done" : i > job.step ? "todo" : job.status === "error" ? "failed" : "active";
      return `<li class="${st}"><span class="job-step-mark"></span><span>${escapeHtml(ts(text))}</span></li>`;
    }).join("");

    const result = el("result");
    if (job.status === "error") {
      result.className = "job-result failed";
      result.innerHTML = `<strong>${tr`What went wrong`}</strong><span>${escapeHtml(portingJobError(job))}</span>`;
      result.style.display = "";
      togglePortingDetails(true);
    } else if (job.status === "done" && job.kind === "port" && job.package && !state.porting.launchAfter) {
      result.className = "job-result done";
      result.innerHTML = `<span>${tr`Ported and installed.`}</span>
        <button type="button" class="btn-primary compact" onclick="closePortingModal(); launchGame(${jsArg(job.package)})">${tr`Play Now`}</button>`;
      result.style.display = "";
    } else {
      result.style.display = "none";
    }
    if (window.gamepadNav) window.gamepadNav.updateFocusables();
  }

  const log = el("log");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.textContent = (job.log || []).join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
}

// The server names its running porting job with every downloads poll, so jobs it starts by itself
// (after an install, or the first setup) show up without anyone opening a dialog.
function notePortingJob(id) {
  if (!id || state.porting.watching === id) return;
  state.porting.jobId = id;
  pollPortingJob();
}

// A job as the server knows it (its `error` is why it failed). After a restart FrameLoad does not know it any more: then
// it is what it was at the last look, and one that was not done has ended there.
async function readPortingJob(id) {
  const last = state.porting.job && state.porting.job.id === id ? state.porting.job : { id, kind: "port" };
  try {
    return await apiGet(`/api/porting/jobs/${encodeURIComponent(id)}`).catch(answerOf);
  } catch (e) {
    if (e.status !== 404) throw e;
    return ["done", "error"].includes(last.status) ? last : { ...last, status: "error", cutOff: true };
  }
}

async function pollPortingJob() {
  clearTimeout(state.porting.timer);
  const id = state.porting.jobId;
  if (!id) return;
  try {
    const job = await readPortingJob(id);
    if (state.porting.jobId !== id) return;  // another job took over while this answer was on its way
    state.porting.job = job;
    renderPortingJob(job);
    if (job.status === "running" || job.status === "queued") {
      state.porting.watching = id;
      state.porting.timer = setTimeout(pollPortingJob, 1000);
      return;
    }
    state.porting.watching = null;
    if (state.porting.announced === id) return;  // reopening the dialog only shows the result again
    state.porting.announced = id;
    showToast(portingJobEnded(job), job.status === "done" ? "success" : "error");
    loadPortingStatus();
    await loadInstalled();
    // Launch asked for this: start the game now that it is ported.
    const wanted = state.porting.launchAfter;
    if (wanted) {
      const ported = (job.kind === "port" && job.package === wanted) || (job.result && (job.result.ported || []).includes(wanted));
      const portFailed = job.result && (job.result.failed || []).find(f => f.package === wanted);
      if (job.status === "done" && ported) {
        state.porting.launchAfter = null;
        closePortingModal();
        launchGame(wanted);
      } else if (portFailed) {
        // The tools were set up, but the game itself could not be ported.
        state.porting.launchAfter = null;
        showToast(tr`${portFailed.title || wanted} could not be ported: ${ts(portFailed.error)}`, "error");
        renderPortingJob(job);
      } else if (job.kind === "port" || job.status !== "done") {
        state.porting.launchAfter = null;
        renderPortingJob(job);
      } else if (state.porting.status && state.porting.status.job) {
        state.porting.jobId = state.porting.status.job.id;  // setup finished; the port itself is next
        state.porting.timer = setTimeout(pollPortingJob, 1000);
      } else {
        state.porting.launchAfter = null;  // nothing is porting it any more
      }
    }
  } catch (e) {
    const status = document.getElementById("porting-modal-status");
    if (status) status.textContent = tr`Could not read progress: ${e.message}`;
    if (state.porting.jobId === id) state.porting.timer = setTimeout(pollPortingJob, Math.max(3000, connection.wait));  // it goes on, or ends, meanwhile
  }
}

async function startPortingJob(url, body) {
  try {
    const res = await apiPost(url, body);
    state.porting.jobId = res.job.id;
    const logBtn = document.getElementById("btn-porting-log");
    if (logBtn) logBtn.style.display = "";
    openPortingModal();
    loadPortingStatus();
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function setPortingAuto(enabled) {
  try {
    await apiPost("/api/porting/settings", { auto: !!enabled });
    showToast(enabled ? tr`Quest games are ported automatically after installing.` : tr`Automatic porting is off. Port & Play on a game ports it when you ask.`, "info");
  } catch (e) {
    showToast(e.message, "error");
    loadPortingStatus();  // the box shows what is saved
  }
}
window.setPortingAuto = setPortingAuto;

async function setPortingAutoSetup(enabled) {
  try {
    await apiPost("/api/porting/settings", { auto_setup: !!enabled });
    showToast(enabled ? tr`FrameLoad downloads and updates the porting tools by itself.` : tr`Automatic download is off. Use Set Up Now when you want the tools.`, "info");
  } catch (e) {
    showToast(e.message, "error");
  }
  loadPortingStatus();
}
window.setPortingAutoSetup = setPortingAutoSetup;

function startPortingSetup() {
  return startPortingJob("/api/porting/setup", {});
}

async function portGame(pkg) {
  const st = state.porting.status || await loadPortingStatus();
  if (!st || !st.installed || !st.tools_ready) {
    // Not ready yet: fetch the tools now; the waiting game is ported when that finishes.
    showToast(tr`Getting the porting tools first (one time). The game is ported right after.`, "info");
    return startPortingJob("/api/porting/setup", { package: pkg });
  }
  return startPortingJob("/api/porting/port", { package: pkg });
}

// Nobody has to run the self-test by hand: it runs once when the dashboard opens, and the banner
// appears only for failures on a real Steam Frame.
function renderHealthBanner(report) {
  const banner = document.getElementById("health-banner");
  const list = document.getElementById("health-banner-list");
  if (!banner || !list) return;
  const failures = (report && report.on_frame) ? report.checks.filter(c => c.state === "fail") : [];
  list.innerHTML = failures.map(c => `<li class="compat-issue error">${escapeHtml(ts(c.name))}: ${escapeHtml(ts(c.detail))}</li>`).join("");
  banner.style.display = failures.length ? "block" : "none";
}

async function checkHealthOnce() {
  try {
    renderHealthBanner(await apiGet("/api/system/doctor"));
  } catch (e) {
    console.error("Self-test failed to run:", e);
  }
}
window.renderHealthBanner = renderHealthBanner;

async function runDoctor() {
  const badge = document.getElementById("doctor-badge");
  const results = document.getElementById("doctor-results");
  if (!results) return;
  if (badge) badge.textContent = tr`Running...`;
  try {
    const report = await apiGet("/api/system/doctor");
    renderHealthBanner(report);
    const labels = { ok: tr`All good`, warn: tr`Needs attention`, fail: tr`Problems found` };
    const said = { ok: tr`ok`, info: tr`info`, warn: tr`warn`, fail: tr`fail` };
    if (badge) {
      badge.textContent = labels[report.state] || report.state;
      badge.style.color = report.state === "ok" ? "var(--accent-emerald)" : report.state === "warn" ? "var(--accent-amber)" : "var(--danger-text)";
    }
    results.innerHTML = report.checks.map(c => `
      <div class="doctor-row">
        <span class="doctor-state ${escapeHtml(c.state)}">${escapeHtml(said[c.state] || c.state)}</span>
        <span><span class="doctor-name">${escapeHtml(ts(c.name))}</span><br><span class="doctor-detail">${escapeHtml(ts(c.detail))}</span></span>
      </div>`).join("");
  } catch (e) {
    if (badge) badge.textContent = tr`Failed`;
    results.textContent = e.message;
  }
}

window.loadPortingStatus = loadPortingStatus;
window.openPortingModal = openPortingModal;
window.closePortingModal = closePortingModal;
window.startPortingSetup = startPortingSetup;
window.portGame = portGame;
window.runDoctor = runDoctor;

// === Steam library state ===
async function loadSteamStatus() {
  const banner = document.getElementById("steam-banner");
  if (!banner) return;
  try {
    const st = await apiGet("/api/steam/status");
    const names = st.pending || [], removed = st.removed || [], damaged = st.damaged_accounts || [];
    banner.style.display = st.restart_needed || damaged.length ? "block" : "none";
    if (!st.restart_needed && !damaged.length) return;
    document.getElementById("steam-banner-title").textContent =
      names.length === 1 ? tr`1 new game is not in your Steam library yet` : names.length ? tr`${names.length} new games are not in your Steam library yet`
        : removed.length === 1 ? tr`1 uninstalled game is still in your Steam library` : removed.length ? tr`${removed.length} uninstalled games are still in your Steam library`
          : tr`FrameLoad cannot read Steam's list of games`;
    const texts = [];
    if (names.length) texts.push(`${names.join(", ")}. ${tr`Steam loads new entries when it starts. You can already start them from FrameLoad's library with Launch.`}`);
    if (removed.length) {
      texts.push(`${names.length ? tr`Uninstalled, but still shown by Steam: ${removed.join(", ")}.` : `${removed.join(", ")}.`} ` + (st.can_restart
        ? tr`Steam forgets them when you restart it with this button.`
        : tr`To remove them, quit Steam, wait a minute until FrameLoad has changed its list, then start it again.`));
    }
    if (damaged.length) {
      texts.push(tr`The list of Steam account ${damaged.join(", ")} (shortcuts.vdf) is damaged. FrameLoad leaves it as it is, so games do not appear in that library. Older copies are beside it: shortcuts.vdf.backup-<date>.`);
    }
    document.getElementById("steam-banner-text").textContent = texts.join(" ");
    const btn = document.getElementById("steam-restart-btn");
    if (btn) btn.style.display = st.can_restart ? "" : "none";
  } catch (e) {
    banner.style.display = "none";
  }
}

async function restartSteam() {
  if (!await confirmDialog(tr`Restart Steam now?`,
    tr`This closes FrameLoad's window and any running game. Steam comes back by itself with your library up to date.`,
    { yes: tr`Restart Steam` })) return;
  try {
    showToast(ts((await apiPost("/api/steam/restart")).message), "success");
  } catch (e) {
    showToast(e.message, "error");
  }
}
window.restartSteam = restartSteam;

// === First steps: the checklist for somebody new, above the library (manager/first_steps.py) ===
// The server marks its place in the page (data-ask) while there may be one: without that nothing asks for it.
// data: the last answer, while the card is there. asking: not known yet, so an empty library is not called one.
// full: asked for under System, so its steps are listed even when all of them are done.
state.firstSteps = { data: null, asking: !!document.querySelector("#first-steps[data-ask]"), full: false, poll: null };
const FIRST_STEPS = {
  headset: [tr`Check the headset`, () => stepButton(tr`Open Self-Test`, "openSystemCard('btn-run-doctor'); runDoctor()")],
  install: [tr`Install a first game or app`, () => stepButton(tr`Install File`, "goToTab('sideload')", "btn-primary")
    + stepButton(tr`Browse 2D Apps`, "goToTab('catalog'); browseFlatApps()")],
  tools: [tr`Get the porting tools`, () => stepButton(tr`Set Up Now`, "startPortingSetup()")],
  steam: [tr`Restart Steam`, (step) => (step.restart ? stepButton(tr`Restart Steam Now`, "restartSteam()") : "")],
  start: [tr`Start it`, () => firstStartButton()],
  devices: [tr`Send files from a phone or PC`, () => stepButton(tr`Pair a Device`, "openSystemCard('btn-access-code')")],
};
const STEP_STATES = { done: tr`Done`, todo: tr`To do`, working: tr`Working`, problem: tr`Problem`, optional: tr`Optional` };

function stepButton(label, press, look = "btn-secondary") {
  return `<button type="button" class="${look} compact" onclick="${press}">${escapeHtml(label)}</button>`;
}

// Starts the newest game that can run.
function firstStartButton() {
  const game = [...state.installed].sort((a, b) => (b.installed_time || 0) - (a.installed_time || 0)).find(g => !startAction(g).blocked);
  if (!game || game.is_running) return "";
  const start = startAction(game), name = game.title || game.package;
  const label = start.icon === "port" ? (game.port_failed ? tr`Port Again ${name}` : tr`Port & Play ${name}`) : game.is_vr ? tr`Play ${name}` : tr`Open ${name}`;
  return stepButton(label, start.press, "btn-primary");
}

function firstStepHtml(step) {
  const [title, buttons] = FIRST_STEPS[step.id];
  return `<li class="first-step ${step.state}" data-nav-key="step:${step.id}">
      <span class="first-step-mark" role="img" aria-label="${STEP_STATES[step.state]}"></span>
      <div class="first-step-text"><strong>${title}</strong>${step.state === "optional" ? ` <em>${tr`Optional`}</em>` : ""}<p>${escapeHtml(ts(step.text))}</p></div>
      <div class="first-step-buttons">${["done", "working"].includes(step.state) ? "" : buttons(step)}</div>
    </li>`;
}

function renderFirstSteps() {
  const box = document.getElementById("first-steps"), { data, full } = state.firstSteps;
  if (!box) return;
  const steps = data && (full || !data.finished) ? data.steps : [];
  const needed = steps.filter(s => s.state !== "optional" && s.id !== "devices");
  const [title, text, away] = data && data.finished ? [tr`You are all set`, tr`That was all of it. Have fun!`, tr`Close`]
    : [tr`First Steps`, tr`${needed.filter(s => s.state === "done").length} of ${needed.length} done. This goes away when you are through.`, tr`Hide`];
  const parts = data ? [`<div class="first-steps-head">
      <div><h3>${title}</h3><p>${text}</p></div>
      <button type="button" class="btn-secondary compact" data-nav-key="tool-steps:hide" onclick="hideFirstSteps()">${away}</button>
    </div>`, ...steps.map(firstStepHtml)] : [];
  if (box.children.length && box.drawn.length === parts.length) {  // only what changed: the button under the laser stays
    box.querySelectorAll(".first-steps-head, .first-step").forEach((el, i) => { if (box.drawn[i] !== parts[i]) el.outerHTML = parts[i]; });
  } else {
    box.innerHTML = (parts[0] || "") + (steps.length ? `<ol>${parts.slice(1).join("")}</ol>` : "");
  }
  box.drawn = parts;
  box.hidden = !data;
  // The banner above the page would say the same about new games. Before it comes back it is asked for again: what it
  // says is from before Steam was restarted, or before another device installed something.
  state.firstSteps.saysSteam = steps.some(s => s.id === "steam" && s.state === "todo" && s.whole);
  if (state.firstSteps.saysSteam) box.classList.add("says-steam");
  else if (box.classList.contains("says-steam")) loadSteamStatus().then(() => box.classList.toggle("says-steam", state.firstSteps.saysSteam));
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

function takeFirstSteps(answer) {
  const steps = state.firstSteps, before = steps.asking ? null : !!steps.data;
  steps.data = answer.shown ? answer : null;
  steps.asking = false;
  renderFirstSteps();
  if (before !== !!steps.data && state.installedLoaded && !state.installed.length) renderInstalledGrid();
  if (steps.poll && (!steps.data || steps.data.finished)) {  // nothing more to ask for
    polls.splice(polls.indexOf(steps.poll), 1);
    clearTimeout(steps.poll.timer);
    steps.poll = null;
  }
}

function followFirstSteps() {
  const steps = state.firstSteps;
  steps.poll = startPolling(async () => {
    if (state.activeTab !== "library" && !steps.asking) return;  // opening the Library asks at once
    let answer;
    try {
      answer = await apiPoll("/api/first-steps");
    } catch (e) {
      if (steps.asking) {
        steps.asking = false;
        renderInstalledGrid();
      }
      throw e;
    }
    if (steps.poll) takeFirstSteps(answer);  // else it was hidden meanwhile
  }, () => pace(steps.data && steps.data.steps.some(s => s.state === "working") ? 3 : 10, 30, 60));
}

async function hideFirstSteps() {
  const finished = state.firstSteps.data && state.firstSteps.data.finished;
  try {
    takeFirstSteps(await apiPost("/api/first-steps", { show: false }));
    if (!finished) showToast(tr`First Steps are hidden. Show First Steps under System brings them back.`, "info");
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function showFirstSteps() {
  try {
    const answer = await apiPost("/api/first-steps", { show: true });
    state.firstSteps.full = true;
    takeFirstSteps(answer);
    if (!answer.finished && !state.firstSteps.poll) followFirstSteps();
    goToTab("library");
  } catch (e) {
    showToast(e.message, "error");
  }
}

window.hideFirstSteps = hideFirstSteps;
window.showFirstSteps = showFirstSteps;

// === Phone & PC access ===
function pairedWhen(device) {
  const day = seconds => new Date(seconds * 1000).toLocaleDateString(LOCALE);
  return !device.last_seen ? tr`paired ${day(device.created)}`
    : device.address ? tr`paired ${day(device.created)}, last used ${day(device.last_seen)} from ${device.address}`
      : tr`paired ${day(device.created)}, last used ${day(device.last_seen)}`;
}

async function loadAccess() {
  const list = document.getElementById("access-devices");
  const button = document.getElementById("btn-access-code");
  const address = document.getElementById("access-address");
  if (!list) return;
  try {
    const data = await apiGet("/api/access/devices");
    if (button) button.style.display = data.local ? "" : "none";
    if (address) {
      const urls = (data.addresses || []).map(a => a.url);
      const strong = url => `<strong class="access-url">${escapeHtml(url)}</strong>`;
      address.innerHTML = !data.local
        ? tr`You are connected from another device. New devices are approved on the headset.`
        : urls.length
          ? tr`On your phone or PC, open ${urls.map(strong).join(` ${tr`or`} `)} in a browser on the same network.`
            + (data.name_url ? ` ${tr`Easier to type, and most devices find it too: ${strong(data.name_url)}.`}` : "")
          : tr`This headset is not connected to a network right now. Connect it to Wi-Fi to open FrameLoad from another device.`;
    }
    list.innerHTML = (data.devices || []).length
      ? data.devices.map(d => `
          <div class="doctor-row" data-nav-key="device:${escapeHtml(d.id)}" style="grid-template-columns:1fr auto;">
            <span><span class="doctor-name">${escapeHtml(d.label)}</span><br><span class="doctor-detail">${escapeHtml(pairedWhen(d))}</span></span>
            ${data.local ? `<button class="btn-secondary compact" onclick="removePairedDevice(${jsArg(d.id)})">${tr`Remove`}</button>` : ""}
          </div>`).join("")
      : `<p class="tuning-micro-note">${tr`No other device is paired.`}</p>`;
    if (window.gamepadNav) window.gamepadNav.updateFocusables();
  } catch (e) {
    list.textContent = "";
  }
}

async function showPairingCode() {
  try {
    const res = await apiPost("/api/access/code");
    const until = Date.now() + res.expires_in * 1000;
    document.getElementById("access-code").textContent = res.code.replace(/^(\d{3})(\d{3})$/, "$1 $2");  // easier to keep in mind
    document.getElementById("access-code-note").textContent = tr`Enter this code on the other device. It works once.`;
    document.getElementById("access-code-box").style.display = "block";
    clearInterval(state.accessTimer);  // the code before this one: its end must not hide the new one
    let seconds = 0;
    const countDown = () => {
      const left = Math.ceil((until - Date.now()) / 1000);
      document.getElementById("access-code-left").textContent = left > 0 ? tr`It works for another ${formatDuration(left)}.` : "";
      if (left > 0) {
        if (seconds++ % 3 === 2) watchPairingCode();
        return;
      }
      clearInterval(state.accessTimer);
      document.getElementById("access-code-box").style.display = "none";
      loadAccess();
    };
    countDown();
    state.accessTimer = setInterval(countDown, 1000);
  } catch (e) {
    showToast(e.message, "error");
  }
}

// While a code is shown: it goes when it was used or has expired, and says so when wrong codes were entered.
async function watchPairingCode() {
  let code;
  try {
    code = await apiGet("/api/access/code");
  } catch (e) {
    return;  // the next round asks again
  }
  const note = document.getElementById("access-code-note");
  if (code.active) {
    if (code.refused.length) {
      note.textContent = tr`Too many wrong codes were entered from ${code.refused.join(", ")}. That device needs a new code; others can still use this one.`;
    }
    return;
  }
  clearInterval(state.accessTimer);
  if (code.withdrawn) {
    document.getElementById("access-code").textContent = document.getElementById("access-code-left").textContent = "";
    note.textContent = tr`Too many wrong codes were entered, the last one from ${ts(code.withdrawn)}, so this code no longer works. If that was not you, someone on your network is trying to get in. Press Show Pairing Code for a new one.`;
  } else {
    document.getElementById("access-code-box").style.display = "none";
    if (code.used) showToast(tr`Connected: ${code.used}. It is in the list now.`, "success");
  }
  loadAccess();
}

async function removePairedDevice(id) {
  try {
    await apiPost("/api/access/revoke", { id });
    loadAccess();
  } catch (e) {
    showToast(e.message, "error");
  }
}
window.loadAccess = loadAccess;
window.showPairingCode = showPairingCode;
window.removePairedDevice = removePairedDevice;

// === File browser and upload ===
state.files = { path: "" };

async function openFileBrowser(path = "") {
  const modal = document.getElementById("files-modal");
  const list = document.getElementById("files-list");
  if (!modal || !list) return;
  try {
    const data = await apiGet(`/api/files?path=${encodeURIComponent(path)}`);
    state.files.path = data.path;
    document.getElementById("files-path").textContent = data.path || tr`Places`;
    document.getElementById("files-use-folder").style.display = data.path ? "" : "none";
    const rows = [];
    if (data.path) {
      rows.push(`<button type="button" class="file-row is-dir" onclick="openFileBrowser(${jsArg(data.parent || "")})"><span class="file-kind">${tr`Up`}</span><span class="file-name">..</span></button>`);
    }
    data.entries.forEach(e => {
      rows.push(e.is_dir
        ? `<button type="button" class="file-row is-dir" onclick="openFileBrowser(${jsArg(e.path)})"><span class="file-kind">${tr`Folder`}</span><span class="file-name">${escapeHtml(data.path ? e.name : ts(e.name))}</span></button>`
        : `<button type="button" class="file-row" onclick="chooseBrowsedFile(${jsArg(e.path)})"><span class="file-kind">${escapeHtml(e.name.split(".").pop())}</span><span class="file-name">${escapeHtml(e.name)}</span><span class="file-size">${tn(formatBytes(e.size))}</span></button>`);
    });
    list.innerHTML = rows.join("") || `<p class="tuning-micro-note" style="padding:14px;">${tr`Nothing installable here.`}</p>`;
    if (data.truncated) list.insertAdjacentHTML("beforeend", `<p class="tuning-micro-note" style="padding:10px 14px;">${tr`Only the first 500 entries are shown.`}</p>`);
    list.scrollTop = 0;
    const found = list.querySelectorAll(".file-row");
    openDialog("files-modal", found[data.path && found[1] ? 1 : 0]);  // the first entry, not the way up
  } catch (e) {
    showToast(e.message, "error");
  }
}

function closeFileBrowser() {
  closeDialog("files-modal");
}

function chooseBrowsedFile(path) {
  document.getElementById("sideload-apk-path").value = path;
  closeFileBrowser();
  inspectSideloadPath();
}

function chooseBrowsedFolder() {
  if (state.files.path) chooseBrowsedFile(state.files.path);
}

function uploadOneFile(session, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/upload?session=${session}&name=${encodeURIComponent(file.name)}`);
    xhr.upload.onprogress = (event) => { if (event.lengthComputable) onProgress(event.loaded); };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* not JSON */ }
      if (xhr.status === 200) resolve(data); else reject(new Error(ts(data.error) || tr`Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error(tr`The connection to the headset was lost.`));
    xhr.send(file);
  });
}

async function uploadSelectedFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const status = document.getElementById("upload-status");
  const track = document.getElementById("upload-progress");
  const fill = document.getElementById("upload-progress-fill");
  const total = files.reduce((sum, f) => sum + f.size, 0);
  const session = Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, "0")).join("");
  let done = 0;
  let last = null;
  if (track) track.style.display = "block";
  try {
    for (const file of files) {
      last = await uploadOneFile(session, file, (loaded) => {
        const pct = Math.round(((done + loaded) / Math.max(total, 1)) * 100);
        if (fill) fill.style.width = `${pct}%`;
        if (status) status.textContent = tr`Uploading ${file.name}... ${pct}%`;
      });
      done += file.size;
    }
    if (status) status.textContent = tr`Received ${countOf(files.length, "file")}, ${formatBytes(total)}.`;
    // One file: install that file. Several (an APK with its OBB): install the folder they landed in.
    document.getElementById("sideload-apk-path").value = files.length === 1 ? last.path : last.folder;
    inspectSideloadPath();
  } catch (e) {
    if (status) status.textContent = "";
    showToast(e.message, "error");
  } finally {
    if (track) track.style.display = "none";
    if (fill) fill.style.width = "0%";
    const input = document.getElementById("sideload-upload-input");
    if (input) input.value = "";
  }
}
window.openFileBrowser = openFileBrowser;
window.closeFileBrowser = closeFileBrowser;
window.chooseBrowsedFile = chooseBrowsedFile;
window.chooseBrowsedFolder = chooseBrowsedFolder;
window.uploadSelectedFiles = uploadSelectedFiles;

// === Launch log ===
// The report Copy Log puts on the clipboard comes with the log: a browser only copies inside the click.
state.logView = { pkg: "", source: "live", text: "", local: false };

async function openLogModal(pkg, options = {}) {
  const modal = document.getElementById("log-modal");
  if (!modal) return;
  const source = options.session ? "session" : "live";  // session: the copy kept of the last session
  try {
    const log = await apiGet(`/api/sessions/${encodeURIComponent(pkg)}${source === "live" ? "?source=live" : ""}`);
    const game = (state.installed || []).find(g => g.package === pkg);
    const name = game ? game.title : pkg;
    document.getElementById("log-modal-title").textContent = log.session ? tr`${name} - Launch Log (last session)` : tr`${name} - Launch Log`;
    document.getElementById("log-findings").innerHTML = (log.findings || []).map(f =>
      `<div class="log-finding ${escapeHtml(f.severity)}"><strong>${escapeHtml(ts(f.title))}</strong><span>${escapeHtml(ts(f.advice))}</span></div>`).join("");
    const lines = document.getElementById("log-lines");
    lines.style.display = log.exists ? "" : "none";
    lines.textContent = (log.truncated ? `${tr`(earlier lines not shown)`}\n` : "") + (log.lines || []).join("\n");
    state.logView = { pkg, source, text: log.copy_text || "", local: !!log.client_local };
    setLogGameButtons(true);
    openDialog("log-modal", ".session-actions button");  // findings first; the scroll arrows go down the log
  } catch (e) {
    showToast(e.message, "error");
  }
}

// The launch log's Save and Send to GitHub belong to a game; FrameLoad's own log has Copy only.
function setLogGameButtons(on) {
  const save = document.getElementById("log-save");
  if (save) save.style.display = on ? "" : "none";
  const github = document.getElementById("log-github");
  if (!github) return;
  if (!on) {
    github.dataset.wasShown = github.style.display === "none" ? "" : "1";
    github.style.display = "none";
  } else if (github.dataset.wasShown) {
    github.style.display = "";
    delete github.dataset.wasShown;
  }
}

// System > FrameLoad Log: the server's own output, and why it last stopped or restarted (applog.py).
async function openAppLog() {
  const modal = document.getElementById("log-modal");
  if (!modal) return;
  let log;
  try {
    log = await apiGet("/api/system/log");
  } catch (e) {
    showToast(e.message, "error");
    return;
  }
  const unit = log.unit || {};
  const findings = [];  // copied: what Copy Log takes instead, a report is always English
  if (unit.ActiveState) {
    const restarts = Number(unit.NRestarts || 0), since = unit.ExecMainStartTimestamp;
    const result = unit.Result || "unknown";
    findings.push({ severity: unit.Result && unit.Result !== "success" ? "warn" : "ok",
      title: since ? tr`FrameLoad's service is ${unit.ActiveState}, running since ${since}` : tr`FrameLoad's service is ${unit.ActiveState}`,
      advice: !restarts ? tr`Last result: ${result}.` : restarts === 1 ? tr`Last result: ${result}; systemd restarted it 1 time.`
        : tr`Last result: ${result}; systemd restarted it ${restarts} times.`,
      copied: `FrameLoad's service is ${unit.ActiveState}${since ? `, running since ${since}` : ""}\n`
        + `Last result: ${result}${restarts ? `; systemd restarted it ${restarts} time${restarts === 1 ? "" : "s"}` : ""}.` });
  }
  if ((log.oom || []).length) {
    const killed = log.oom.slice(-4).join("\n");
    findings.push({ severity: "error", title: tr`The system ran out of memory and killed processes`, advice: killed,
      copied: `The system ran out of memory and killed processes\n${killed}` });
  }
  if ((log.lifecycle || []).length) {
    const starts = log.lifecycle.slice(-8).join("\n");
    findings.push({ severity: "info", title: tr`Starts and stops of FrameLoad`, advice: starts, copied: `Starts and stops of FrameLoad\n${starts}` });
  }
  document.getElementById("log-modal-title").textContent = tr`FrameLoad Log`;
  document.getElementById("log-findings").innerHTML = findings.map(f =>
    `<div class="log-finding ${escapeHtml(f.severity)}"><strong>${escapeHtml(f.title)}</strong><span style="white-space:pre-line;">${escapeHtml(f.advice)}</span></div>`).join("");
  const lines = document.getElementById("log-lines");
  const text = (log.lines || []).join("\n");
  lines.style.display = text ? "" : "none";
  lines.textContent = text;
  state.logView = { pkg: "", source: "app", text: findings.map(f => f.copied).join("\n\n") + "\n\n" + text, local: false };
  setLogGameButtons(false);
  openDialog("log-modal", ".session-actions button");
}
window.openAppLog = openAppLog;

function closeLogModal() {
  closeDialog("log-modal");
}

function copyLogReport(button) {
  return copyReport(button, state.logView.text, document.getElementById("log-lines"));
}

function saveLogReport() {
  return saveReport(state.logView.pkg, state.logView.source, state.logView.local);
}
window.openLogModal = openLogModal;
window.closeLogModal = closeLogModal;
window.copyLogReport = copyLogReport;
window.saveLogReport = saveLogReport;

// Copies text. The clipboard API exists only in a secure context (the headset's own http://127.0.0.1);
// a phone on http://<ip> gets a selection and execCommand, which works only inside the click itself,
// so nothing may be awaited before it. Never a text field: focusing one opens the Steam keyboard.
async function copyText(text) {
  if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      /* refused: try the selection */
    }
  }
  return copyWithSelection(text);
}

function copyWithSelection(text) {
  const buffer = document.createElement("div");
  buffer.className = "copy-buffer";
  buffer.textContent = text;
  document.body.appendChild(buffer);
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(buffer);
  selection.removeAllRanges();
  selection.addRange(range);
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch (e) {
    copied = false;
  }
  selection.removeAllRanges();
  buffer.remove();
  return copied;
}

async function copyReport(button, text, fallbackEl) {
  if (!text) {
    showToast(tr`There is no log to copy yet.`, "info");
    return;
  }
  if (await copyText(text)) {
    if (button) {
      const label = button.dataset.label || button.textContent;  // a second press within 2 s keeps the real label
      button.dataset.label = label;
      button.textContent = tr`Copied`;
      setTimeout(() => { button.textContent = label; }, 2000);
    }
    showToast(tr`Copied the report (${Math.max(1, Math.round(text.length / 1024))} KB).`, "success");
    return;
  }
  showToast(tr`This browser blocked copying. Use Save Log.`, "warning");
  if (fallbackEl) {  // selected, so the browser's own Copy works
    const range = document.createRange();
    range.selectNodeContents(fallbackEl);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }
}

// On the headset the server writes the report to ~/Downloads (no file dialog in VR); another device downloads it.
async function saveReport(pkg, source, local) {
  if (!pkg) return;
  if (!local) {
    const link = document.createElement("a");
    link.href = `/api/sessions/${encodeURIComponent(pkg)}/report.txt${source === "live" ? "?source=live" : ""}`;
    link.download = "";
    document.body.appendChild(link);
    link.click();
    link.remove();
    return;
  }
  try {
    const res = await apiPost("/api/sessions/save", { package: pkg, source });
    showToast(tr`Saved on the headset: Downloads/${res.name}`, "success");
  } catch (e) {
    showToast(e.message, "error");
  }
}

// === What happened: how a game's last session ended ===
state.sessions = { current: null, text: "", local: false, handled: new Set() };

const SESSION_SEVERITY = { quit: "ok", stopped_player: "ok", closed_by_steam: "ok", stopped_frameload: "ok" };
// Launch log findings that only say again what the cause already says: the server's own words, before ts().
const SESSION_SAME_FINDING = { crashed: "The game crashed", gpu_hang: "The graphics processor hung" };

// Alerts come with /api/system. One opens by itself only when no other dialog is open and no game runs,
// so it never covers what the player is doing; it comes back later until it is dismissed.
function noteSessionAlerts(alerts) {
  if (!Array.isArray(alerts) || !alerts.length) return;
  if (document.querySelector(".modal-backdrop.open")) return;
  // Before the library has loaded, nobody knows whether a game runs: the next poll asks again.
  if (!state.installedLoaded || sessionDialogMustWait()) return;
  const next = alerts.find(a => !state.sessions.handled.has(`${a.package}:${a.end}`));
  if (!next || state.sessions.opening) return;
  openSessionDialog(next.package, { auto: true, end: next.end });
}

// A game runs, or one was just started (Lepton creates its container seconds after Play): a dialog
// about an earlier session would cover it and its Show button.
function sessionDialogMustWait() {
  return (state.installed || []).some(g => g.is_running) || Date.now() < (state.launchingUntil || 0);
}

function sessionMeta(rec) {
  const parts = [];
  if (rec.end) {
    const end = new Date(rec.end * 1000);
    const sameDay = end.toDateString() === new Date().toDateString();
    const time = end.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
    parts.push(sameDay ? tr`Ended today at ${time}` : tr`Ended ${end.toLocaleDateString(LOCALE)} ${time}`);
  }
  if (rec.duration) {
    const minutes = Math.floor(rec.duration / 60);
    parts.push(minutes ? tr`after ${minutes} min ${rec.duration % 60} s` : tr`after ${rec.duration} s`);
  }
  const frames = rec.frames || {};
  if (frames.fps) parts.push(`${Math.round(frames.fps)} fps`);
  if (frames.last_frame_age !== null && frames.last_frame_age !== undefined && frames.last_frame_age > 8) {
    parts.push(tr`last new picture ${frames.last_frame_age} s before the end`);
  }
  return parts.join(" · ");
}

async function openSessionDialog(pkg, options = {}) {
  const modal = document.getElementById("session-modal");
  if (!modal) return;
  let data;
  if (options.auto) state.sessions.opening = true;
  try {
    data = await apiGet(`/api/sessions/${encodeURIComponent(pkg)}`);
  } catch (e) {
    if (!options.auto) showToast(e.message, "error");
    return;
  } finally {
    if (options.auto) state.sessions.opening = false;
  }
  const rec = data.record;
  if (!rec) {
    if (!options.auto) showToast(tr`FrameLoad has no record of how this game's last session ended.`, "info");
    return;
  }
  // Something opened, or a game started, meanwhile: the next poll offers it again.
  if (options.auto && (document.querySelector(".modal-backdrop.open") || sessionDialogMustWait())) return;
  if (options.auto) state.sessions.handled.add(`${pkg}:${options.end ?? rec.end}`);
  state.sessions.current = rec;
  state.sessions.text = data.copy_text || "";
  state.sessions.local = !!data.client_local;
  document.getElementById("session-title").textContent = ts(rec.headline) || tr`What Happened`;
  document.getElementById("session-meta").textContent = sessionMeta(rec);
  const cause = rec.cause ? [{ severity: SESSION_SEVERITY[rec.outcome] || "error", title: rec.cause, advice: rec.advice || "" }] : [];
  const others = (rec.findings || []).filter(f => (f.severity === "error" || f.severity === "warn")
    && f.title !== rec.cause && f.title !== SESSION_SAME_FINDING[rec.outcome]).slice(0, 3);
  document.getElementById("session-findings").innerHTML = cause.concat(others).map(f =>
    `<div class="log-finding ${escapeHtml(f.severity)}"><strong>${escapeHtml(ts(f.title))}</strong>${f.advice ? `<span>${escapeHtml(ts(f.advice))}</span>` : ""}</div>`).join("");
  const excerpt = document.getElementById("session-excerpt");
  excerpt.textContent = (data.excerpt || []).join("\n") || tr`The log of this session was not kept.`;
  document.getElementById("session-mute").textContent = rec.muted ? tr`Show Again for This Game` : tr`Don't Show for This Game`;
  openDialog("session-modal", "#session-copy");  // the headline stays in view, also where Copy Log is below the fold
}

async function closeSessionDialog(mute = null) {
  const rec = state.sessions.current;
  closeDialog("session-modal");
  state.sessions.current = null;
  if (!rec) return;
  const body = { package: rec.package, end: rec.end };
  if (mute !== null) body.mute = mute;
  try {
    await apiPost("/api/sessions/seen", body);
  } catch (e) {
    /* shown again next time, at worst */
  }
  if (mute === true) showToast(tr`FrameLoad will not open this by itself for ${rec.title} again. Its page still has What Happened.`, "info");
  if (mute === false) showToast(tr`FrameLoad will tell you again when ${rec.title} crashes or is stopped.`, "info");
}

function toggleSessionMute() {
  const rec = state.sessions.current;
  return closeSessionDialog(rec ? !rec.muted : null);
}

function copySessionReport(button) {
  return copyReport(button, state.sessions.text, document.getElementById("session-excerpt"));
}

function saveSessionReport() {
  const rec = state.sessions.current;
  return saveReport(rec && rec.package, "session", state.sessions.local);
}

function openSessionLog() {
  const rec = state.sessions.current;
  if (rec) openLogModal(rec.package, { session: true });  // launch.log may already be a newer session's
}

// === Send to GitHub (System > Crash Reports to GitHub) ===
// The report becomes an issue; the same problem of the same game version becomes a
// comment on its open issue. The buttons only show once a token is set.
state.github = { configured: false, repo: "" };

function renderGithubButtons() {
  document.querySelectorAll(".github-send").forEach(b => { b.style.display = state.github.configured ? "" : "none"; });
}

function renderGithubReports(info) {
  state.github = { configured: !!info.configured, repo: info.repo || "" };
  renderGithubButtons();
  const badge = document.getElementById("github-reports-badge");
  if (badge) {
    badge.textContent = info.configured ? tr`On · token ${info.hint}` : tr`Off`;
    badge.classList.toggle("badge-on", !!info.configured);
  }
  const repo = document.getElementById("github-repo");
  if (repo && document.activeElement !== repo) repo.value = info.repo || "";
  const remove = document.getElementById("github-token-remove");
  if (remove) remove.style.display = info.configured ? "" : "none";
}

// --- Compatibility list (manager/compat_reports.py) ---
const COMPAT_RATINGS = { working: tr`working`, partial: tr`partial`, broken: tr`broken` };  // what a session was rated

function renderCompatList(info) {
  const show = document.getElementById("compat-show-check");
  const share = document.getElementById("compat-share-check");
  const recommended = document.getElementById("compat-recommended-check");
  const badge = document.getElementById("compat-list-badge");
  const status = document.getElementById("compat-list-status");
  if (show) show.checked = !!info.show;
  if (recommended) recommended.checked = info.recommended !== false;
  if (share) share.checked = !!info.share;
  if (badge) badge.textContent = info.share ? tr`Sharing` : info.show ? tr`Showing` : tr`Off`;
  if (status) {
    const last = info.last_report;
    status.textContent = last
      ? (last.error ? tr`Last report (${last.package}) could not be sent: ${ts(last.error)}`
                    : tr`Last report sent ${timeAgo(last.time)}: ${last.package} rated ${COMPAT_RATINGS[last.rating] || last.rating}.`)
      : info.list_updated ? tr`List updated ${timeAgo(info.list_updated)}.` : "";
  }
}

async function loadCompatList() {
  try {
    renderCompatList(await apiGet("/api/compat"));
  } catch (e) {
    /* next visit */
  }
}

async function saveCompatList() {
  const show = document.getElementById("compat-show-check");
  const share = document.getElementById("compat-share-check");
  const recommended = document.getElementById("compat-recommended-check");
  try {
    renderCompatList(await apiPost("/api/compat/settings", {
      show: !!(show && show.checked), share: !!(share && share.checked),
      recommended: !!(recommended && recommended.checked),
    }));
  } catch (e) {
    showToast(e.message, "error");
    loadCompatList();
  }
}

// The list's own words, for its translation only: they come from the website (website/app/bootstrap.php STATUSES,
// status.php settings_text) and stand in no other file of FrameLoad's. ts() finds them.
const COMPAT_WORDS = [tr`Working`, tr`Partial`, tr`Not working`, tr`Untested`, tr`Foveated rendering: Off`, tr`Graphics driver: direct to memory`,
  tr`Graphics driver: no concurrent binning`, tr`Graphics driver: no depth pre-pass`, tr`Graphics driver: no compressed images`,
  tr`Graphics driver: flush after every pass`, tr`Resolution ${1}x`, tr`FrameLoad ${1} or newer`];

// The label is in the page's language already, the note is somebody's text.
function communityStatus(game) {
  const c = game && game.community;
  if (!c || !["working", "partial", "broken"].includes(c.status)) return null;
  return { status: c.status, label: ts(c.label || c.status), note: c.note || tr`Compatibility list` };
}

// What players report about a game (the community list), on its page.
function renderCommunityNotice(el, community) {
  if (!el) return;
  if (!community || !community.status) {
    el.style.display = "none";
    el.innerHTML = "";
    return;
  }
  const tips = (community.settings_text || []).map(t => `<li>${escapeHtml(ts(t))}</li>`).join("");
  const label = ts(community.label || community.status);
  const verdict = community.version ? tr`Compatibility list: ${label} for version ${community.version}` : tr`Compatibility list: ${label}`;
  const basis = community.reports ? countOf(community.reports, "report") : community.status === "untested" ? "" : tr`team test`;
  el.className = `compat-notice community-${escapeHtml(community.status)}`;
  // Only the site's own address is linked, whatever the cached list says.
  const url = typeof community.url === "string" && community.url.startsWith("https://frameload.crypto90.de/") ? community.url : "";
  el.innerHTML = `<div class="compat-title">${escapeHtml(basis ? `${verdict} · ${basis}` : verdict)}</div>
    ${community.note ? `<p style="margin:6px 0 0;">${escapeHtml(community.note)}</p>` : ""}
    ${tips ? `<ul>${tips}</ul>` : ""}
    ${url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener" style="display:inline-block; margin-top:8px; color:var(--accent-cyan);">${tr`Open on frameload.crypto90.de`}</a>` : ""}`;
  el.style.display = "block";
}

async function loadGithubReports() {
  try {
    renderGithubReports(await apiGet("/api/reports/github"));
  } catch (e) {
    /* next visit */
  }
}

function githubStatus(text, kind = "") {
  const el = document.getElementById("github-reports-status");
  if (!el) return;
  el.textContent = text;
  el.dataset.kind = kind;
}

async function saveGithubReports() {
  const repo = document.getElementById("github-repo");
  const token = document.getElementById("github-token");
  const body = { repo: repo ? repo.value : "" };
  if (token && token.value.trim()) body.token = token.value.trim();
  try {
    const res = await apiPost("/api/reports/github/settings", body);
    if (token) token.value = "";
    renderGithubReports(res);
    githubStatus(res.configured ? tr`Saved. Reports go to ${res.repo}. Press Test to check the token.` : tr`Saved. Add a token to send reports to ${res.repo}.`, "ok");
  } catch (e) {
    githubStatus(e.message, "error");
  }
}

async function checkGithubReports() {
  githubStatus(tr`Asking GitHub...`);
  try {
    const res = await apiPost("/api/reports/github/check");
    renderGithubReports(res);
    githubStatus(`${ts(res.message)} ${tr`The first report shows whether the token may create issues.`}`, "ok");
  } catch (e) {
    if (e.status === 200) renderGithubReports(e.data);
    githubStatus(e.message, "error");
  }
}

async function removeGithubToken() {
  const yes = await confirmDialog(tr`Remove the GitHub Token?`, tr`Send to GitHub disappears until you add a token again. The token itself stays valid on GitHub until you delete it there.`,
    { yes: tr`Remove`, no: tr`Keep`, danger: true });
  if (!yes) return;
  try {
    renderGithubReports(await apiPost("/api/reports/github/settings", { clear: true }));
    githubStatus(tr`The token is removed from this headset.`, "ok");
  } catch (e) {
    githubStatus(e.message, "error");
  }
}

// Send to GitHub shows first what would be sent, and where: anybody may be able to read it there, and no pattern knows
// everything that is personal. FrameLoad keeps the text it handed out, and Send names it by its id, so nothing else can
// be posted. Closing the dialog while GitHub is asked sends nothing.
state.githubReport = null;  // the one in the dialog: { pkg, source, local } and what FrameLoad answered

// Closed and opened again while GitHub is slow, the dialog waits for the same answer. A question for every press would
// soon take all the connections the browser has for this page, and nothing in it would answer any more.
const githubAsked = new Map();
function askGithub(pkg, source) {
  const key = `${pkg} ${source}`;
  if (!githubAsked.has(key)) {
    githubAsked.set(key, apiPost("/api/reports/github/prepare", { package: pkg, source }).finally(() => githubAsked.delete(key)));
  }
  return githubAsked.get(key);
}

async function sendToGithub(pkg, source, local, changed = "") {
  if (!pkg) return;
  const report = state.githubReport = { pkg, source, local };
  drawGithubDialog([{ title: tr`Asking GitHub...`, advice: tr`FrameLoad looks for an open issue about the same problem. Nothing is sent yet.` }], report);
  let facts;
  try {
    Object.assign(report, await askGithub(pkg, source));
    facts = githubFacts(report);
  } catch (e) {
    facts = [{ severity: "error", title: tr`The report cannot be sent`, advice: e.message }];
  }
  if (state.githubReport !== report) return;  // closed meanwhile
  report.asked = true;
  if (changed) facts.unshift({ severity: "warn", title: changed, advice: report.id ? tr`Below is what would be sent now. Look through it again.` : "" });
  drawGithubDialog(facts, report);
}

function githubFacts(report) {
  const { number, repo } = report;
  if (report.already) {
    return [{ severity: "ok", title: tr`Already sent`,
      advice: report.comment ? tr`This session was already sent as a comment on issue #${number} in ${repo}. There is nothing to send.`
        : tr`This session was already sent as issue #${number} in ${repo}. There is nothing to send.` }];
  }
  return [{
    severity: report.public === false ? "ok" : "warn", title: tr`It goes to ${repo}`,
    advice: report.public ? tr`This repository is public: anybody can read what you send.`
      : report.public === false ? tr`This repository is private: only people with access to it can read what you send.`
      : tr`FrameLoad could not find out who can read this repository. It may be public, and then anybody can read what you send.`,
  }, report.comment ? {
    title: tr`It becomes a comment on issue #${number}`, advice: tr`That issue is open and about the same problem.`,
  } : {
    title: tr`It becomes a new issue`,
    advice: `${report.again_of ? tr`Issue #${report.again_of} about the same problem is closed.` : tr`FrameLoad found no open issue about the same problem.`} ${tr`Labels: ${report.labels.join(", ")}.`}`,
  }];
}

function drawGithubDialog(facts, report) {
  document.getElementById("github-facts").innerHTML = facts.map(f =>
    `<div class="log-finding ${f.severity || ""}"><strong>${escapeHtml(f.title)}</strong>${f.advice ? `<span>${escapeHtml(f.advice)}</span>` : ""}</div>`).join("");
  document.getElementById("github-report").hidden = !report.id;
  document.getElementById("github-report-named").hidden = !report.title;  // a comment has none
  document.getElementById("github-report-title").textContent = report.title || "";
  const text = document.getElementById("github-report-text");
  text.textContent = report.body || "";
  text.toggleAttribute("data-drag-selects", !report.local);
  const post = document.getElementById("github-post");
  post.hidden = !report.id;
  post.disabled = false;
  post.textContent = tr`Send`;
  document.getElementById("github-cancel").textContent = report.id || !report.asked ? tr`Don't Send` : tr`Close`;
  openDialog("github-modal", "#github-cancel");  // Send publishes something: never where the focus is
  document.querySelector("#github-modal .modal-content").scrollTop = 0;
}

function closeGithubDialog() {
  state.githubReport = null;
  closeDialog("github-modal");
}

async function postGithubReport() {
  const report = state.githubReport;
  const post = document.getElementById("github-post");
  if (!report || !report.id || post.disabled) return;
  const cancel = document.getElementById("github-cancel");
  openDialog("github-modal", cancel);  // Send is switched off now
  post.disabled = true;
  post.textContent = tr`Sending...`;
  cancel.textContent = tr`Close`;
  let res;
  try {
    res = await apiPost("/api/reports/github/send", { id: report.id });
  } catch (e) {
    res = { success: false, look_again: e.data.look_again, error: e.message };
  }
  const open = state.githubReport === report;  // closed meanwhile: a message says how it went
  if (res.success) {
    if (open) closeGithubDialog();
    if (res.already) showToast(tr`This session was already sent: issue #${res.number} in ${res.repo}.`, "info");
    else showToast(res.comment ? tr`Added to issue #${res.number} in ${res.repo}.` : tr`Sent as issue #${res.number} in ${res.repo}.`, "success");
  } else if (!open) {
    showToast(res.error, "error");
  } else if (res.look_again) {
    sendToGithub(report.pkg, report.source, report.local, res.error);
  } else {
    drawGithubDialog([{ severity: "error", title: tr`Sending did not work`, advice: res.error }, ...githubFacts(report)], report);
  }
}

function sendSessionToGithub() {
  const rec = state.sessions.current;
  return sendToGithub(rec && rec.package, "session", state.sessions.local);
}

function sendLogToGithub() {
  return sendToGithub(state.logView.pkg, state.logView.source, state.logView.local);
}
window.closeGithubDialog = closeGithubDialog;
window.postGithubReport = postGithubReport;
window.saveGithubReports = saveGithubReports;
window.checkGithubReports = checkGithubReports;
window.removeGithubToken = removeGithubToken;
window.sendSessionToGithub = sendSessionToGithub;
window.sendLogToGithub = sendLogToGithub;
window.openSessionDialog = openSessionDialog;
window.closeSessionDialog = closeSessionDialog;
window.toggleSessionMute = toggleSessionMute;
window.copySessionReport = copySessionReport;
window.saveSessionReport = saveSessionReport;
window.openSessionLog = openSessionLog;

// === Installs requested by a frameload:// link ===
state.link = { current: null, answered: new Set() };

function offerPendingLink(links) {
  if (state.link.current) return;
  const next = links.find(l => !state.link.answered.has(l.id));
  if (!next) return;
  state.link.current = next;
  document.getElementById("link-title").textContent = next.title;
  document.getElementById("link-source").textContent = next.kind === "download" ? tr`From ${next.host}: ${next.url}` : tr`File on this headset: ${next.path}`;
  openDialog("link-modal", ".btn-secondary");  // it opens by itself: a press meant for something else must not install
}

async function answerLink(install) {
  const link = state.link.current;
  if (!link) return;
  state.link.answered.add(link.id);
  state.link.current = null;
  closeDialog("link-modal");
  try {
    const res = await apiPost(install ? "/api/links/confirm" : "/api/links/dismiss", { id: link.id });
    if (install) {
      const port = (res.result && res.result.porting) || {};
      if (port.started) {
        // Built for Meta's runtime: ported right away, as after an install from the Install File tab.
        state.porting.jobId = port.job.id;
        openPortingModal();
        showToast(port.reason === "setting_up"
          ? tr`Installed. Getting the porting tools first (one time), then porting it...`
          : port.reason === "merging" ? tr`Making one app of its parts. It is installed when that is done.`
          : tr`Installed. Porting it for the Steam Frame now...`, "info");
      } else if (port.needed) {
        showToast(tr`Installed. It needs porting before it starts: open it in the library and press Port & Play.`, "warning");
      } else {
        showToast(res.action === "sideload" ? tr`Installed.` : tr`Download started.`, "success");
      }
      loadInstalled();
      loadSteamStatus();
    }
  } catch (e) {
    if (e.offline) state.link.answered.delete(link.id);  // asked again when it still waits
    showToast(e.message, "error");
  }
}
window.answerLink = answerLink;

// === Dashboard behaviour shared by every tab ===

// Asks a yes/no question in the page. Resolves true for yes; Back, Cancel and a click outside mean no.
function confirmDialog(title, text = "", options = {}) {
  const modal = document.getElementById("confirm-modal");
  const yes = document.getElementById("confirm-yes");
  const no = document.getElementById("confirm-no");
  document.getElementById("confirm-title").textContent = title;
  const body = document.getElementById("confirm-text");
  body.textContent = text;
  body.style.display = text ? "" : "none";
  yes.textContent = options.yes || tr`OK`;
  no.textContent = options.no || tr`Cancel`;
  yes.className = options.danger ? "btn-danger" : "btn-primary";
  return new Promise(resolve => {
    const finish = (answer) => {
      yes.onclick = no.onclick = modal.onclick = null;
      closeDialog("confirm-modal");
      resolve(answer);
    };
    yes.onclick = () => finish(true);
    no.onclick = () => finish(false);
    modal.onclick = (e) => { if (e.target === modal) finish(false); };
    openDialog("confirm-modal", options.danger ? no : yes);
  });
}
window.confirmDialog = confirmDialog;

function clearLibrarySearch() {
  state.libraryQuery = "";
  syncSearchBox();
  renderInstalledGrid();
}
window.clearLibrarySearch = clearLibrarySearch;

function searchCatalogInstead() {
  state.catalog.query = state.libraryQuery || "";
  state.catalog.page = 1;
  state.libraryQuery = "";
  goToTab("catalog");
}
window.searchCatalogInstead = searchCatalogInstead;

function renderDownloadsBadge() {
  const badge = document.getElementById("tab-downloads-count");
  if (!badge) return;
  const finished = ["completed", "canceled", "cancelled", "failed", "error"];
  const busy = (state.downloads || []).filter(t => !finished.includes(t.status)).length;
  badge.textContent = busy;
  badge.style.display = busy ? "" : "none";
}

// The tab bar sticks right under the header, whose height changes when its chips wrap.
function syncHeaderHeight() {
  const header = document.querySelector(".app-header");
  if (header) document.documentElement.style.setProperty("--header-h", `${Math.round(header.getBoundingClientRect().height)}px`);
}

// --- System > Controller Test: what the controllers send to this page ---
state.inputTest = { timer: null };

function renderControllerTest() {
  const out = document.getElementById("input-test-output");
  if (!out || !window.FrameLoadInput) return;
  const snap = window.FrameLoadInput.snapshot();
  const ago = (event) => tr`${Math.max(0, (Date.now() - event.time) / 1000).toFixed(1)}s ago`;
  const row = (name, value) => `<div class="input-test-row"><span>${name}</span><span>${value}</span></div>`;
  const rows = [];
  if (!snap.gamepads.length) {
    rows.push(`<p class="tuning-micro-note">${tr`No controller is reporting as a gamepad yet. Press any button on a controller: a browser only shows a gamepad after its first button press. If none appears, the headset sends pointer and scroll input only; the arrows at the right edge of the window scroll in that case.`}</p>`);
  }
  snap.gamepads.forEach((pad, i) => {
    rows.push(row(tr`Gamepad ${i + 1}`, `${escapeHtml(pad.id)} (${escapeHtml(pad.mapping)}${pad.hand ? ", " + escapeHtml(pad.hand) : ""})`));
    rows.push(row(tr`Sticks / axes`, pad.axes.map(a => `<code class="${Math.abs(a) > 0.2 ? "on" : ""}">${a.toFixed(2)}</code>`).join(" ") || tr`none`));
    rows.push(row(tr`Buttons held`, pad.pressed.length ? pad.pressed.map(b => `<code class="on">${b}</code>`).join(" ") : tr`none`));
  });
  const last = snap.last;
  rows.push(row(tr`Last scroll`, last.wheel ? `x ${last.wheel.deltaX}, y ${last.wheel.deltaY} (${ago(last.wheel)})` : tr`none yet`));
  rows.push(row(tr`Last key`, last.key ? `${escapeHtml(last.key.key)} (${ago(last.key)})` : tr`none yet`));
  rows.push(row(tr`Last pointer press`, last.pointer ? `${escapeHtml(last.pointer.type)} (${ago(last.pointer)})` : tr`none yet`));
  out.innerHTML = rows.join("");
}

function stopControllerTest() {
  if (!state.inputTest.timer) return;
  clearInterval(state.inputTest.timer);
  state.inputTest.timer = null;
  const btn = document.getElementById("btn-input-test");
  const badge = document.getElementById("input-test-badge");
  if (btn) btn.textContent = tr`Start Test`;
  if (badge) { badge.textContent = tr`Off`; badge.style.color = "var(--text-muted)"; }
}

function toggleControllerTest() {
  if (state.inputTest.timer) return stopControllerTest();
  const out = document.getElementById("input-test-output");
  const btn = document.getElementById("btn-input-test");
  const badge = document.getElementById("input-test-badge");
  if (out) out.style.display = "";
  if (btn) btn.textContent = tr`Stop Test`;
  if (badge) { badge.textContent = tr`Live`; badge.style.color = "var(--accent-emerald)"; }
  renderControllerTest();
  state.inputTest.timer = setInterval(renderControllerTest, 150);
}
window.toggleControllerTest = toggleControllerTest;

document.addEventListener("DOMContentLoaded", () => {
  syncHeaderHeight();
  window.addEventListener("resize", syncHeaderHeight);
  const header = document.querySelector(".app-header");
  if (header && window.ResizeObserver) new ResizeObserver(syncHeaderHeight).observe(header);
  if (window.ResizeObserver) {  // a count or the look's font makes a tab wider
    const tabs = new ResizeObserver(showActiveTab);
    document.querySelectorAll(".tab-btn").forEach(tab => tabs.observe(tab));
  }
});

// --- Install location: asked like Steam does, but only when there is a real choice ---
function driveIcon(dev) {
  return dev.device_type === "microsd" ? tr`microSD` : dev.device_type === "usb" ? "USB" : tr`Internal`;
}

// Resolves a drive id, undefined when there is nothing to choose (the server's default applies),
// or null when the player cancelled or no drive has room, which is said here.
async function chooseInstallDrive(title, sizeBytes) {
  let devices = [];
  try {
    devices = (await apiGet("/api/storage/devices")).devices || [];
  } catch (e) {
    return undefined;
  }
  const need = Number(sizeBytes) || 0;
  const drives = devices.map(d => ({ ...d,
    unusable: d.supports_lepton === false ? (d.filesystem ? tr`Cannot hold games (${d.filesystem})` : tr`Cannot hold games (unsupported format)`)
      : need && d.free_bytes <= need * 1.1 ? tr`Not enough free space` : "" }));
  const usable = drives.filter(d => !d.unusable);
  if (drives.length && !usable.length) {
    const full = drives.filter(d => d.supports_lepton !== false);
    showToast(full.length
      ? tr`Not enough free space for ${title}. It needs about ${formatBytes(need * 1.1)}; ${full.map(d => tr`${ts(d.name)} has ${d.free_formatted} free`).join(", ")}.`
      : tr`No connected drive can hold games: ${drives.map(d => (d.filesystem ? tr`${ts(d.name)}, cannot hold games (${d.filesystem.toLowerCase()})`
        : tr`${ts(d.name)}, cannot hold games (unsupported format)`)).join("; ")}.`, "error");
    return null;
  }
  if (usable.length <= 1) return usable.length ? usable[0].id : undefined;
  return pickDrive({
    title: tr`Install ${title}`,
    note: need ? tr`Needs about ${formatBytes(need * 1.1)} including room to unpack.` : tr`Choose where to install it.`,
    okLabel: tr`Install`,
    listLabel: tr`Install location`,
    drives,
    offerDefault: true,
  });
}
window.chooseInstallDrive = chooseInstallDrive;

// The drive dialog (#install-drive-modal), for installing and for moving a game. Each drive carries
// `unusable`: why it cannot be picked, empty when it can. Resolves the chosen drive id, or null
// when the player cancelled. What it is given is shown as it is, in the page's language already.
function pickDrive({ title, note, okLabel, listLabel, drives, offerDefault }) {
  const modal = document.getElementById("install-drive-modal");
  if (!modal) return Promise.resolve(null);
  const list = document.getElementById("install-drive-list");
  const makeDefault = document.getElementById("install-drive-default");
  const defaultRow = document.getElementById("install-drive-default-row");
  const ok = document.getElementById("install-drive-ok");
  const cancel = document.getElementById("install-drive-cancel");
  document.getElementById("install-drive-title").textContent = title;
  document.getElementById("install-drive-size").textContent = note;
  list.setAttribute("aria-label", listLabel);
  ok.textContent = okLabel;
  makeDefault.checked = false;
  if (defaultRow) defaultRow.style.display = offerDefault ? "" : "none";

  const usable = drives.filter(d => !d.unusable);
  let chosen = (usable.find(d => d.is_default) || usable[0]).id;
  list.innerHTML = drives.map(dev => {
    const used = Math.min(100, Math.max(0, dev.percent_used || 0));
    return `
      <button type="button" class="drive-choice${dev.id === chosen ? " selected" : ""}" role="radio"
              aria-checked="${dev.id === chosen}" data-drive="${escapeHtml(dev.id)}" ${dev.unusable ? "disabled" : ""}>
        <span class="drive-choice-kind">${driveIcon(dev)}</span>
        <span class="drive-choice-main">
          <span class="drive-choice-name">${escapeHtml(ts(dev.name))}${dev.is_default ? ` <span class="drive-choice-default">${tr`Default`}</span>` : ""}</span>
          <span class="drive-choice-bar"><span style="width:${used}%"></span></span>
          <span class="drive-choice-free">${escapeHtml(dev.unusable) || escapeHtml(tr`${dev.free_formatted} free of ${dev.total_formatted}`)}</span>
        </span>
      </button>`;
  }).join("");

  return new Promise(resolve => {
    const select = (id) => {
      chosen = id;
      list.querySelectorAll(".drive-choice").forEach(b => {
        const on = b.dataset.drive === id;
        b.classList.toggle("selected", on);
        b.setAttribute("aria-checked", on);
      });
    };
    list.onclick = (e) => {
      const btn = e.target.closest(".drive-choice");
      if (btn && !btn.disabled) select(btn.dataset.drive);
    };
    const finish = async (answer) => {
      list.onclick = ok.onclick = cancel.onclick = modal.onclick = null;
      closeDialog("install-drive-modal");
      if (answer && offerDefault && makeDefault.checked) {
        try {
          await apiPost("/api/storage/default", { device_id: answer });
        } catch (e) {
          showToast(tr`The install goes on, but your default drive was not changed. ${e.message}`, "warning");
        }
      }
      resolve(answer);
    };
    ok.onclick = () => finish(chosen);
    cancel.onclick = () => finish(null);
    modal.onclick = (e) => { if (e.target === modal) finish(null); };
    openDialog("install-drive-modal", ok);
  });
}

function formatBytes(bytes) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(bytes) || 0;
  let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
  return tn(`${value.toFixed(value >= 10 || i === 0 ? 0 : 1)} ${units[i]}`);
}

// === Performance: CPU, memory, temperatures ===
state.perf = { history: [] };

// A number whose unit does not follow at once ("5.1/15 GB"), or has none: tn() and tr() leave it alone.
const figure = (n) => (COMMA ? String(n).replace(".", ",") : String(n));

function gb(bytes) {
  return figure((bytes / 1024 ** 3).toFixed(bytes >= 10 * 1024 ** 3 ? 0 : 1));
}

function sparkline(values, max = 100) {
  if (values.length < 2) return "";
  const w = 240, h = 40;
  const points = values.map((v, i) => `${(i / (values.length - 1) * w).toFixed(1)},${(h - Math.min(1, v / max) * (h - 2) - 1).toFixed(1)}`).join(" ");
  return `<svg class="sparkline" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><polyline points="${points}"></polyline></svg>`;
}

function meter(label, percent, text, history) {
  const p = Math.max(0, Math.min(100, percent || 0));
  const level = p >= 90 ? "high" : p >= 70 ? "mid" : "";
  return `
    <div class="perf-row">
      <div class="perf-label"><span>${label}</span><strong>${escapeHtml(text)}</strong></div>
      <div class="perf-meter ${level}"><span style="width:${p}%"></span></div>
      ${history ? sparkline(history) : ""}
    </div>`;
}

function renderPerf(snap) {
  const chip = document.getElementById("header-perf");
  const mem = snap.memory;
  const hasData = snap.cpu_percent !== null && snap.cpu_percent !== undefined && mem;
  if (chip) {
    chip.style.display = hasData ? "" : "none";
    if (hasData) chip.textContent = `CPU ${Math.round(snap.cpu_percent)}% · RAM ${gb(mem.used)}/${gb(mem.total)} GB`;
  }
  const body = document.getElementById("perf-body");
  if (!body) return;
  if (!hasData) {
    body.innerHTML = `<p class="tuning-micro-note">${tr`This system does not report CPU and memory use.`}</p>`;
    return;
  }
  state.perf.last = snap;
  renderShellStatus();
  const memPct = mem.used / mem.total * 100;
  state.perf.history.push({ cpu: snap.cpu_percent, mem: memPct });
  state.perf.history = state.perf.history.slice(-60);
  const rows = [
    meter("CPU", snap.cpu_percent, tr`${Math.round(snap.cpu_percent)}% of ${snap.cores} cores`, state.perf.history.map(h => h.cpu)),
    meter(tr`Memory`, memPct, tr`${gb(mem.used)} of ${gb(mem.total)} GB`, state.perf.history.map(h => h.mem)),
  ];
  if (mem.swap_total) rows.push(meter(tr`Swap`, mem.swap_used / mem.swap_total * 100, tr`${gb(mem.swap_used)} of ${gb(mem.swap_total)} GB`));
  if (snap.gpu && snap.gpu.mhz) {
    rows.push(snap.gpu.busy !== undefined
      ? meter("GPU", snap.gpu.busy, tr`${snap.gpu.busy}% at ${snap.gpu.mhz} MHz`)
      : meter(tr`GPU clock`, snap.gpu.max_mhz ? snap.gpu.mhz / snap.gpu.max_mhz * 100 : 0, tr`${snap.gpu.mhz} of ${snap.gpu.max_mhz} MHz`));
  }
  const temps = snap.temps || {};
  const names = { cpu: "CPU", gpu: "GPU", memory: tr`Memory`, battery: tr`Battery` };
  const chips = Object.keys(names).filter(k => temps[k] !== undefined)
    .map(k => `<span class="temp-chip ${temps[k] >= 85 ? "hot" : temps[k] >= 70 ? "warm" : ""}">${names[k]} ${Math.round(temps[k])}°C</span>`).join("");
  const pressure = snap.pressure && snap.pressure.some !== undefined
    ? `<p class="tuning-micro-note">${snap.pressure.full >= 5 ? tr`Waiting for memory: ${snap.pressure.some.toFixed(1)}% of the last 10 s (the headset is short of memory).`
      : tr`Waiting for memory: ${snap.pressure.some.toFixed(1)}% of the last 10 s.`}</p>` : "";
  body.innerHTML = rows.join("") + (chips ? `<div class="temp-row">${chips}</div>` : "") + pressure;
}

let perfPoll = null;

async function lookAtGuard() {
  if (state.activeTab === "system") await Promise.all([loadGuard(), loadKeepAwake()]);
}

async function loadPerf() {
  if (playOverlayOpen()) return;  // its own look at the numbers is enough
  renderPerf(await apiPoll("/api/system/perf"));
}

function openPerformanceCard() {
  goToTab("system");
  setTimeout(() => {
    const card = document.getElementById("perf-card");
    if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
  }, 120);
}
window.openPerformanceCard = openPerformanceCard;

// === Freeze guard ===
state.guard = { seen: null };

function noteGuardEvent(event) {
  if (!event) return;
  if (state.guard.seen === null) {
    state.guard.seen = event.id;
    // Something happened while the dashboard was closed: still worth knowing for a while.
    if (Date.now() / 1000 - event.time > 600) return;
  } else if (event.id <= state.guard.seen) {
    return;
  }
  state.guard.seen = event.id;
  refreshRunningGames();
  const type = event.kind === "info" ? "info" : event.kind === "memory" ? "error" : "warning";
  showToast(`${event.title || event.package} ${ts(event.message)}`, type);
}

// One running game in the Freeze Guard card: what the guard sees of it right now.
function guardGameText(g) {
  const parts = [];
  if (g.state === "paused" && g.paused) parts.push(tr`waiting: ${ts(g.paused)}`);
  if (!g.vr) {
    parts.push(tr`2D app: not judged by its picture`);
  } else if (g.framebridge) {
    parts.push(g.fps ? `${Math.round(g.fps)} fps` : tr`no frames yet`);
    if (g.frame_age !== null && g.frame_age > 8) parts.push(tr`no new frame for ${g.frame_age} s`);
  } else {
    parts.push(g.state === "loading" ? tr`FrameLoad cannot see this game's frames, waiting for it to draw`
      : tr`FrameLoad cannot see this game's frames, judged by its graphics work`);
  }
  if (g.vr && g.gpu !== null && g.gpu !== undefined) parts.push(tr`graphics ${g.gpu}%`);
  if (g.memory_limit) parts.push(g.memory_limit === "applied" ? tr`memory limited` : tr`limit not set: ${g.memory_limit}`);
  return parts.join(" · ");
}

async function loadGuard() {
  const badge = document.getElementById("guard-badge");
  if (!badge) return;
  try {
    const st = await apiGet("/api/guard");
    const cfg = st.settings;
    document.getElementById("guard-enabled").checked = cfg.enabled;
    document.getElementById("guard-limit").checked = cfg.memory_limit;
    document.getElementById("guard-frozen").checked = cfg.stop_frozen;
    document.getElementById("guard-frozen-seconds").value = String(cfg.frozen_seconds);
    document.getElementById("guard-report").checked = cfg.report_crashes;
    const anything = cfg.enabled || cfg.memory_limit || cfg.stop_frozen;
    badge.textContent = !st.running ? tr`Not on this system` : anything ? tr`Watching` : tr`Reporting only`;
    badge.style.color = anything && st.running ? "var(--accent-emerald)" : "var(--text-muted)";
    const games = document.getElementById("guard-games");
    games.innerHTML = (st.games || []).map(g => {
      const label = g.state === "paused" ? tr`WAIT` : g.state === "silent" ? tr`STILL` : tr`RUN`;
      return `<div class="doctor-row"><span class="doctor-state ${g.state === "silent" ? "warn" : "ok"}">${label}</span><span><strong>${escapeHtml(g.title)}</strong> · ${escapeHtml(guardGameText(g))}</span></div>`;
    }).join("");
    const events = document.getElementById("guard-events");
    events.innerHTML = (st.events || []).slice().reverse().slice(0, 4).map(e =>
      `<div class="log-finding ${e.kind === "memory" ? "error" : e.kind === "info" ? "ok" : "warn"}"><strong>${escapeHtml(e.title || e.package)} · ${escapeHtml(timeAgo(e.time))}</strong><span>${escapeHtml(ts(e.message))}</span></div>`).join("");
  } catch (e) {
    badge.textContent = tr`Unavailable`;
  }
}

async function saveGuardSettings() {
  try {
    await apiPost("/api/guard/settings", {
      enabled: document.getElementById("guard-enabled").checked,
      memory_limit: document.getElementById("guard-limit").checked,
      stop_frozen: document.getElementById("guard-frozen").checked,
      frozen_seconds: Number(document.getElementById("guard-frozen-seconds").value) || 30,
      report_crashes: document.getElementById("guard-report").checked,
    });
    showToast(tr`Freeze guard settings saved.`, "success");
  } catch (e) {
    showToast(e.message, "error");
  }
  loadGuard();
}
window.saveGuardSettings = saveGuardSettings;

// === Keep awake ===
function renderKeepAwake(st) {
  const badge = document.getElementById("awake-badge");
  const text = document.getElementById("awake-status");
  if (!badge || !text) return;
  document.getElementById("awake-busy").checked = st.while_busy !== false;
  document.getElementById("awake-off").style.display = st.manual ? "" : "none";
  if (window.gamepadNav) window.gamepadNav.updateFocusables();  // Allow Sleep goes when it was pressed
  if (!st.available) {
    badge.textContent = tr`Not available`;
    text.textContent = tr`This system has no sleep inhibitor (systemd-inhibit), so FrameLoad cannot keep it awake.`;
    return;
  }
  badge.textContent = st.held ? tr`Awake` : tr`Sleep allowed`;
  badge.style.color = st.held ? "var(--accent-emerald)" : "var(--text-muted)";
  const until = st.manual && st.manual_until ? new Date(st.manual_until * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" }) : "";
  text.textContent = !st.held ? tr`The headset may sleep as usual. FrameLoad keeps it awake on its own while it downloads, installs or ports.`
    : until ? tr`Keeping the headset awake: ${ts(st.reason)} (until ${until}).` : tr`Keeping the headset awake: ${ts(st.reason)}.`;
}

async function loadKeepAwake() {
  try { renderKeepAwake(await apiGet("/api/power")); } catch (e) { /* next round */ }
}

async function setKeepAwake(hours) {
  try {
    const st = await apiPost("/api/power/keep-awake", { hours });
    renderKeepAwake({ ...st, while_busy: document.getElementById("awake-busy").checked });
    showToast(hours === 0 ? tr`The headset may sleep again.` : hours < 0 ? tr`Staying awake until you switch it off.` : tr`Staying awake for an hour.`, "success");
  } catch (e) {
    showToast(e.message, "error");
  }
}
window.setKeepAwake = setKeepAwake;

async function setKeepAwakeWhileBusy(enabled) {
  try {
    renderKeepAwake(await apiPost("/api/power/settings", { while_busy: !!enabled }));
  } catch (e) {
    showToast(e.message, "error");
    loadKeepAwake();
  }
}
window.setKeepAwakeWhileBusy = setKeepAwakeWhileBusy;

// === Starting games ===
// The game's launcher reads this setting itself (system/steam_ui.py) when the game shows its first picture.
async function loadStartingGames() {
  const box = document.getElementById("close-on-vr-start");
  if (!box) return;
  try {
    const cfg = await apiGet("/api/config");
    box.checked = !!(cfg.ui && cfg.ui.close_on_vr_start === true);
    document.getElementById("covers-look-online").checked = !cfg.artwork || cfg.artwork.look_online !== false;
  } catch (e) {
    /* next visit */
  }
}

async function setCloseOnVrStart(enabled) {
  try {
    const res = await apiPost("/api/ui/starting", { close_on_vr_start: !!enabled });
    showToast(res.close_on_vr_start
      ? tr`FrameLoad's window now closes when a VR game shows its first picture.`
      : tr`FrameLoad's window now stays open when a game starts.`, "success");
  } catch (e) {
    showToast(e.message, "error");
    loadStartingGames();
  }
}
window.setCloseOnVrStart = setCloseOnVrStart;

async function setCoversOnline(enabled) {
  try {
    const res = await apiPost("/api/artwork/settings", { look_online: !!enabled });
    showToast(res.look_online ? tr`FrameLoad looks for missing covers on GitHub again.`
      : tr`FrameLoad does not look for covers on GitHub any more.`, "success");
  } catch (e) {
    showToast(e.message, "error");
    loadStartingGames();
  }
}
window.setCoversOnline = setCoversOnline;

document.addEventListener("DOMContentLoaded", () => {
  loadGithubReports();
  perfPoll = startPolling(loadPerf, () => (state.activeTab === "system" ? pace(2, 10, 30) : pace(5, 30)));
  if (state.activeTab === "system") loadStartingGames();
  startPolling(lookAtGuard, () => pace(6, 30));
});

// === Steam artwork, drawn by the dashboard ===
// Python's standard library cannot decode or scale images; a browser can. Every game whose Steam
// artwork is still a plain placeholder gets a poster, banner, hero, logo and icon drawn here from
// its own launcher icon, a downloaded cover and its title. The server stores them and copies them
// into each Steam user's grid folder (Steam shows them after a restart at the latest).
state.artwork = { done: new Set(), running: false, version: {} };

function libraryArt(game) {
  const url = game.thumbnail_url || "/static/assets/fallback_cover.svg";
  const v = state.artwork.version[game.package];
  return v ? `${url}${url.includes("?") ? "&" : "?"}v=${v}` : url;
}

function loadArtImage(url) {
  return new Promise(resolve => {
    const img = new Image();
    img.decoding = "async";
    img.onload = () => resolve(img.naturalWidth ? img : null);
    img.onerror = () => resolve(null);
    img.src = url;
  });
}

function drawCover(ctx, img, x, y, w, h) {
  const scale = Math.max(w / img.naturalWidth, h / img.naturalHeight);
  const sw = w / scale, sh = h / scale;
  ctx.drawImage(img, (img.naturalWidth - sw) / 2, (img.naturalHeight - sh) / 2, sw, sh, x, y, w, h);
}

function roundRectPath(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

function artBackdrop(ctx, w, h, colors, img, blur) {
  const g = ctx.createLinearGradient(0, 0, w * 0.4, h);
  g.addColorStop(0, colors[0]);
  g.addColorStop(1, colors[1]);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, w, h);
  if (img) {
    ctx.save();
    ctx.filter = `blur(${blur}px) saturate(1.3)`;
    ctx.globalAlpha = 0.8;
    drawCover(ctx, img, -blur * 3, -blur * 3, w + blur * 6, h + blur * 6);
    ctx.restore();
  }
  const glow = ctx.createRadialGradient(w * 0.5, h * 0.35, 0, w * 0.5, h * 0.35, Math.max(w, h) * 0.75);
  glow.addColorStop(0, "rgba(255,255,255,0.10)");
  glow.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, w, h);
  const shade = ctx.createLinearGradient(0, 0, 0, h);
  shade.addColorStop(0, "rgba(4,8,18,0.10)");
  shade.addColorStop(1, "rgba(4,8,18,0.72)");
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, w, h);
}

const ART_FONT = 'system-ui, "Segoe UI", "Noto Sans", Roboto, sans-serif';

function wrapLines(ctx, text, maxWidth, maxLines) {
  const words = String(text).split(/\s+/).filter(Boolean);
  const lines = [];
  let line = "";
  for (const word of words) {
    const next = line ? `${line} ${word}` : word;
    if (ctx.measureText(next).width <= maxWidth || !line) {
      line = next;
    } else {
      lines.push(line);
      line = word;
    }
  }
  if (line) lines.push(line);
  if (lines.length > maxLines) {
    lines.length = maxLines;
    let last = lines[maxLines - 1];
    while (last.length > 1 && ctx.measureText(`${last}…`).width > maxWidth) last = last.slice(0, -1);
    lines[maxLines - 1] = `${last.trim()}…`;
  }
  return lines;
}

// Draws a title in as large a size as fits; returns the height used.
function drawTitle(ctx, text, x, y, maxWidth, size, maxLines, align, maxHeight = Infinity) {
  let lines;
  for (;; size -= 4) {
    ctx.font = `800 ${size}px ${ART_FONT}`;
    lines = wrapLines(ctx, text, maxWidth, maxLines);
    const fits = lines.every(l => ctx.measureText(l).width <= maxWidth) && lines.length * size * 1.12 <= maxHeight;
    if (fits || size <= 24) break;
  }
  ctx.save();
  ctx.fillStyle = "#ffffff";
  ctx.textAlign = align;
  ctx.textBaseline = "top";
  ctx.shadowColor = "rgba(0,0,0,0.55)";
  ctx.shadowBlur = size * 0.35;
  ctx.shadowOffsetY = size * 0.06;
  lines.forEach((l, i) => ctx.fillText(l, x, y + i * size * 1.12));
  ctx.restore();
  return lines.length * size * 1.12;
}

function drawTile(ctx, img, x, y, size, radius) {
  ctx.save();
  ctx.shadowColor = "rgba(0,0,0,0.5)";
  ctx.shadowBlur = size * 0.12;
  ctx.shadowOffsetY = size * 0.04;
  roundRectPath(ctx, x, y, size, size, radius);
  ctx.fillStyle = "rgba(255,255,255,0.06)";
  ctx.fill();
  ctx.restore();
  ctx.save();
  roundRectPath(ctx, x, y, size, size, radius);
  ctx.clip();
  drawCover(ctx, img, x, y, size, size);
  ctx.restore();
}

function artCanvas(w, h) {
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  return [canvas, canvas.getContext("2d")];
}

async function composeArtwork(game) {
  const info = game.artwork;
  if (!info || !info.pending || !info.pending.length) return false;
  const base = `/api/installed/artwork/${encodeURIComponent(game.package)}`;
  let icon = null, iconSlot = "";
  for (const slot of info.icon ? (info.icon_from === "icon" ? ["icon", "apk_icon"] : ["apk_icon", "icon"]) : []) {
    icon = await loadArtImage(`${base}?slot=${slot}`);
    if (icon) { iconSlot = slot; break; }
  }
  // Only the foreground layer of an adaptive icon: it needs a background behind it.
  const iconLayer = !!info.icon_layer && iconSlot === "apk_icon";
  const cover = info.cover ? await loadArtImage(`${base}?slot=poster`) : null;
  const art = cover || icon;
  const colors = info.colors || ["#123456", "#0a1020"];
  const title = game.title || game.package;
  const slots = {};

  for (const slot of info.pending) {
    if (slot === "poster") {
      const [c, ctx] = artCanvas(600, 900);
      artBackdrop(ctx, 600, 900, colors, art, 34);
      if (icon) drawTile(ctx, icon, 160, 200, 280, 56);
      drawTitle(ctx, title, 300, icon ? 560 : 330, 520, 60, 3, "center", 260);
      slots.poster = c.toDataURL("image/jpeg", 0.9);
    } else if (slot === "banner") {
      const [c, ctx] = artCanvas(920, 430);
      artBackdrop(ctx, 920, 430, colors, art, 26);
      if (art) drawTile(ctx, icon || cover, 64, 80, 270, 48);
      ctx.font = `800 58px ${ART_FONT}`;
      const x = art ? 380 : 460, width = art ? 480 : 800;
      const lines = Math.min(3, wrapLines(ctx, title, width, 3).length);
      drawTitle(ctx, title, x, 215 - lines * 58 * 0.56, width, 58, 3, art ? "left" : "center", 330);
      slots.banner = c.toDataURL("image/jpeg", 0.9);
    } else if (slot === "hero") {
      const [c, ctx] = artCanvas(1920, 620);
      artBackdrop(ctx, 1920, 620, colors, art, 50);
      if (cover) {  // the real cover, sharp on the right, fading into the backdrop
        const [layer, lctx] = artCanvas(820, 620);
        drawCover(lctx, cover, 0, 0, 820, 620);
        lctx.globalCompositeOperation = "destination-in";
        const fade = lctx.createLinearGradient(0, 0, 420, 0);
        fade.addColorStop(0, "rgba(0,0,0,0)");
        fade.addColorStop(1, "rgba(0,0,0,1)");
        lctx.fillStyle = fade;
        lctx.fillRect(0, 0, 820, 620);
        ctx.drawImage(layer, 1100, 0);
      }
      slots.hero = c.toDataURL("image/jpeg", 0.88);
    } else if (slot === "logo") {
      const [measure] = artCanvas(10, 10);
      const mctx = measure.getContext("2d");
      mctx.font = `800 120px ${ART_FONT}`;
      const lines = wrapLines(mctx, title, 1500, 2);
      const width = Math.ceil(Math.max(...lines.map(l => mctx.measureText(l).width))) + 60;
      const [c, ctx] = artCanvas(Math.min(1600, width), Math.ceil(lines.length * 134 + 50));
      drawTitle(ctx, title, c.width / 2, 25, c.width - 60, 120, 2, "center");
      slots.logo = c.toDataURL("image/png");
    } else if (slot === "icon") {
      const [c, ctx] = artCanvas(256, 256);
      if (icon && iconLayer) {
        roundRectPath(ctx, 8, 8, 240, 240, 52);
        ctx.save();
        ctx.clip();
        artBackdrop(ctx, 256, 256, colors, null, 0);
        const scale = Math.min(240 / icon.naturalWidth, 240 / icon.naturalHeight);
        const w = icon.naturalWidth * scale, h = icon.naturalHeight * scale;
        ctx.drawImage(icon, (256 - w) / 2, (256 - h) / 2, w, h);
        ctx.restore();
      } else if (icon) {
        const scale = Math.min(256 / icon.naturalWidth, 256 / icon.naturalHeight);
        const w = icon.naturalWidth * scale, h = icon.naturalHeight * scale;
        ctx.drawImage(icon, (256 - w) / 2, (256 - h) / 2, w, h);
      } else {
        roundRectPath(ctx, 8, 8, 240, 240, 52);
        ctx.save();
        ctx.clip();
        artBackdrop(ctx, 256, 256, colors, cover, 0);
        if (cover) drawCover(ctx, cover, 8, 8, 240, 240);
        ctx.restore();
        if (!cover) {
          const initials = title.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join("").toUpperCase();
          drawTitle(ctx, initials || "?", 128, 72, 200, 110, 1, "center");
        }
      }
      slots.icon = c.toDataURL("image/png");
    }
  }
  if (!Object.keys(slots).length) return false;
  await apiPost(base, { slots });
  state.artwork.version[game.package] = Date.now();
  return true;
}

function artworkWaits(game) {
  return !!(game.artwork && game.artwork.pending && game.artwork.pending.length) && !state.artwork.done.has(game.package);
}

// One game at a time, quietly in the background, once per game per session.
async function composePendingArtwork() {
  if (state.artwork.running) return;
  state.artwork.running = true;
  let changed = false;
  try {
    for (const game of state.installed || []) {
      if (!artworkWaits(game)) continue;
      state.artwork.done.add(game.package);
      try {
        if (await composeArtwork(game)) changed = true;
      } catch (e) {
        console.warn("Could not draw artwork for", game.package, e);
      }
      await new Promise(r => setTimeout(r, 250));
    }
  } finally {
    state.artwork.running = false;
  }
  if (changed) renderInstalledGrid();
}

// === Store media: screenshots and a trailer from the app's own metadata in its repository ===
state.media = { shots: [], index: 0 };

function youtubeId(url) {
  const m = String(url || "").match(/(?:youtube(?:-nocookie)?\.com\/(?:watch\?(?:.*&)?v=|embed\/|shorts\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/);
  return m ? m[1] : "";
}

function renderAppMedia(game) {
  const box = document.getElementById("modal-media");
  if (!box) return;
  const shots = (game.screenshots || []).filter(u => /^https:\/\//.test(u));
  const video = youtubeId(game.video);
  state.media.shots = shots;
  if (!shots.length && !video) {
    box.style.display = "none";
    return;
  }
  const videoTile = video ? `
    <button type="button" class="media-tile media-video" onclick="playAppVideo(this, ${jsArg(video)})" aria-label="${tr`Play the trailer`}">
      <img src="https://i.ytimg.com/vi/${video}/hqdefault.jpg" alt="" loading="lazy" draggable="false">
      <span class="media-play" aria-hidden="true"></span>
    </button>` : "";
  box.innerHTML = `
    <div class="media-strip">
      ${videoTile}
      ${shots.map((url, i) => `
        <button type="button" class="media-tile" onclick="openMediaViewer(${i})" aria-label="${tr`Screenshot ${i + 1}`}">
          <img src="${escapeHtml(url)}" alt="" loading="lazy" draggable="false" onerror="this.closest('.media-tile').remove()">
        </button>`).join("")}
    </div>`;
  box.style.display = "";
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

function playAppVideo(tile, id) {
  const frame = document.createElement("iframe");
  frame.className = "media-frame";
  frame.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1&rel=0`;
  frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  frame.allowFullscreen = true;
  frame.title = tr`Trailer`;
  tile.replaceWith(frame);
}
window.playAppVideo = playAppVideo;

function openMediaViewer(index) {
  const viewer = document.getElementById("media-viewer");
  if (!viewer || !state.media.shots.length) return;
  state.media.index = index;
  stepMediaViewer(0);
  openDialog("media-viewer", ".media-nav.next");
}
window.openMediaViewer = openMediaViewer;

function stepMediaViewer(delta) {
  const shots = state.media.shots;
  if (!shots.length) return;
  state.media.index = (state.media.index + delta + shots.length) % shots.length;
  document.getElementById("media-viewer-img").src = shots[state.media.index];
  document.getElementById("media-viewer-count").textContent = `${state.media.index + 1} / ${shots.length}`;
}
window.stepMediaViewer = stepMediaViewer;

function closeMediaViewer() {
  closeDialog("media-viewer");
}
window.closeMediaViewer = closeMediaViewer;

// ==========================================================================
// Looks (System > Appearance). A look is a stylesheet, static/css/skins/<id>.css, plus, where it
// arranges things differently, a view registered by static/js/skins/<id>.js. The server writes the
// saved look into <html data-skin> so the page paints in it; ?skin=<id> previews one without saving.
// ==========================================================================
const SKINS = [
  { id: "a", name: "Big Picture", note: tr`Looks like SteamOS: tabs on top, Steam covers, button hints.` },
  { id: "b", name: "Spatial", note: tr`A floating glass window with the navigation beside it.` },
  { id: "c", name: "Showcase", note: tr`Your last game fills the screen, the library sits in one row.` },
  { id: "d", name: "Neon", note: tr`The original FrameLoad look, refined.` },
  { id: "e", name: "Command Center", note: tr`A sortable list beside a detail panel, for big libraries.` },
  { id: "f", name: "Daylight", note: tr`Calm and very legible, in a light and a dark version.` },
];
const SKIN_VIEWS = {};
state.activity = { port: null, move: null, download: null };

function currentSkin() {
  const id = document.documentElement.getAttribute("data-skin");
  return SKINS.some(k => k.id === id) ? id : "a";
}

function currentMode() {
  return document.documentElement.getAttribute("data-mode") === "dark" ? "dark" : "light";
}

// Called by each static/js/skins/<id>.js. A view may have: library(ctx), empty(ctx),
// status(ctx) (after device or activity changes), mount(ctx) and unmount() (on switching looks).
function registerSkin(id, view) {
  SKIN_VIEWS[id] = view || {};
  if (id === currentSkin()) {
    if (view && view.mount) view.mount(skinContext());
    if (state.installed) renderInstalledGrid();
    renderShellStatus();
  }
}
window.registerSkin = registerSkin;

const ICONS = {
  battery: '<rect x="2.5" y="7" width="17" height="10" rx="2.5"/><path d="M22 10.5v3"/><rect x="5" y="9.5" width="10" height="5" rx="1" fill="currentColor" stroke="none"/>',
  drive: '<rect x="3" y="4.5" width="18" height="6.5" rx="2"/><rect x="3" y="13" width="18" height="6.5" rx="2"/><path d="M7 7.75h.01M7 16.25h.01"/>',
  cpu: '<rect x="6" y="6" width="12" height="12" rx="2.5"/><path d="M9.5 2.5v3M14.5 2.5v3M9.5 18.5v3M14.5 18.5v3M2.5 9.5h3M2.5 14.5h3M18.5 9.5h3M18.5 14.5h3"/>',
  memory: '<rect x="2.5" y="6.5" width="19" height="9.5" rx="1.5"/><path d="M6.5 10v2.5M10 10v2.5M14 10v2.5M17.5 10v2.5M5.5 16v2.5M9.5 16v2.5M14.5 16v2.5M18.5 16v2.5"/>',
  download: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M4 19.5h16"/>',
  port: '<path d="M20 11a8 8 0 0 0-14.3-4.6L4 8.5M4 4v4.5h4.5M4 13a8 8 0 0 0 14.3 4.6L20 15.5M20 20v-4.5h-4.5"/>',
  play: '<path d="M8 5.2v13.6L19 12z" fill="currentColor" stroke="none"/>',
  stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2" fill="currentColor" stroke="none"/>',
  settings: '<path d="M4 6.5h9M17 6.5h3M4 12h3M11 12h9M4 17.5h11M19 17.5h1"/><circle cx="15" cy="6.5" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="17.5" r="2"/>',
  dots: '<circle cx="5.5" cy="12" r="1.6" fill="currentColor"/><circle cx="12" cy="12" r="1.6" fill="currentColor"/><circle cx="18.5" cy="12" r="1.6" fill="currentColor"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  chevron: '<path d="m6.5 9.5 5.5 5.5 5.5-5.5"/>',
  arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  update: '<path d="M12 20V9M7 13.5l5-5 5 5M5 4.5h14"/>',
  wifi: '<path d="M2.5 9a14 14 0 0 1 19 0M5.8 12.6a9.2 9.2 0 0 1 12.4 0M9 16.1a4.5 4.5 0 0 1 6 0"/><circle cx="12" cy="19.4" r="1.1" fill="currentColor" stroke="none"/>',
  why: '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.4a2.5 2.5 0 1 1 3.5 2.3c-.8.4-1.1.9-1.1 1.8M12 16.8h.01"/>',
  show: '<path d="M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
};
function icon(name, cls = "") {
  return `<svg class="ic ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ""}</svg>`;
}
window.icon = icon;

// A specific artwork slot of an installed game: poster, banner, hero, logo, icon or apk_icon.
function artUrl(game, slot = "poster") {
  const base = `/api/installed/artwork/${encodeURIComponent(game.package)}`;
  const v = state.artwork && state.artwork.version[game.package];
  return slot === "poster" ? libraryArt(game) : `${base}?slot=${slot}${v ? `&v=${v}` : ""}`;
}

function deviceStatus() {
  const sys = state.system || {};
  const perf = (state.perf && state.perf.last) || {};
  const mem = perf.memory;
  const ramUsedGb = mem ? +(mem.used / 1024 ** 3).toFixed(1) : null, ramTotalGb = mem ? Math.round(mem.total / 1024 ** 3) : null;
  return {
    battery: sys.battery ? sys.battery.percent : null,
    plugged: !!(sys.battery && sys.battery.plugged),
    freeGb: sys.storage ? sys.storage.free_gb : null,
    cpu: typeof perf.cpu_percent === "number" ? Math.round(perf.cpu_percent) : null,
    ramUsedGb,
    ramTotalGb,
    ramTitle: mem ? tr`RAM ${figure(ramUsedGb)} of ${ramTotalGb} GB used` : "",
  };
}

// "40 min", "1.5 h": how long a game was played, where the word "played" does not fit; "" for less than a minute.
function playedHours(seconds) {
  const s = Number(seconds) || 0;
  return s < 60 ? "" : tn(s < 3600 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(s < 36000 ? 1 : 0)} h`);
}

// Everything a look's view needs, so looks never reach into app.js's internals.
function skinContext() {
  return {
    state,
    root: document.getElementById("library-view"),
    navExtra: document.getElementById("nav-extra"),
    skin: currentSkin(),
    mode: currentMode(),
    games: state.installed || [],
    recent: recentGames(state.installed || []),
    activity: state.activity,
    device: deviceStatus(),
    esc: escapeHtml,
    arg: jsArg,
    cssUrl,
    icon,
    art: artUrl,
    played: playedLabel,
    playedAfter,
    playtime: formatPlaytime,
    hours: playedHours,
    ago: timeAgo,
    primaryButton: libraryPrimaryButton,
    start: startAction,
    updateButton: libraryUpdateButton,
    updateTitle: libraryUpdateTitle,
    // showButton(game, cls, {short, icon}): Show for a running VR game, "" for anything else.
    showButton: showButtonHtml,
    updateFor: libraryUpdateFor,
    // community(game): {status, label, note} from the compatibility list, or null (unlisted, untested,
    // or the list is switched off). Each look draws it in its own style.
    community: communityStatus,
    cardHtml: libraryCardHtml,
    sortSelect: () => {
      const options = [["recent", tr`Recently played`], ["name", tr`Name`], ["installed", tr`Recently installed`], ["size", tr`Size`]];
      return `<select class="select-styled compact library-sort-select" aria-label="${tr`Sort the library`}" data-nav-key="tool:sort" onchange="setLibrarySort(this.value)">${options.map(([v, l]) => `<option value="${v}"${state.librarySort === v ? " selected" : ""}>${l}</option>`).join("")}</select>`;
    },
  };
}

function skinName(id) {
  return (SKINS.find(k => k.id === id) || SKINS[0]).name;
}

function applySkin(skin, mode) {
  const root = document.documentElement;
  const before = root.getAttribute("data-skin");
  root.setAttribute("data-skin", skin);
  root.setAttribute("data-mode", mode);
  const link = document.getElementById("skin-css");
  const href = `/static/css/skins/${skin}.css`;
  if (link && link.getAttribute("href") !== href) link.setAttribute("href", href);
  if (before !== skin) {
    const old = SKIN_VIEWS[before];
    if (old && old.unmount) old.unmount();
    const nav = document.getElementById("nav-extra");
    if (nav) nav.innerHTML = "";
    const view = SKIN_VIEWS[skin];
    if (view && view.mount) view.mount(skinContext());
  }
  if (state.installed) renderInstalledGrid();
  renderShellStatus();
  renderAppearance();
  if (typeof syncHeaderHeight === "function") setTimeout(syncHeaderHeight, 60);
  if (window.gamepadNav) window.gamepadNav.updateFocusables();
}

// The language: each one is called by its own name, so that whoever reads only that one finds it.
function renderLanguage() {
  const box = document.getElementById("language-choice");
  if (!box) return;
  const { chosen, languages } = box.dataset;
  const nameOf = (code) => (window.Intl && Intl.DisplayNames ? new Intl.DisplayNames([code], { type: "language" }).of(code) : code);
  box.innerHTML = ["auto", ...languages.split(" ")].map(code => `
    <button type="button" class="${code === chosen ? "on" : ""}" aria-pressed="${code === chosen}" data-nav-key="language:${code}"${code === "auto" ? "" : ` lang="${code}" translate="no"`}
      onclick="chooseLanguage(${jsArg(code)})">${code === "auto" ? tr`Automatic` : escapeHtml(nameOf(code))}</button>`).join("");
}

async function chooseLanguage(code) {
  try {
    await apiPost("/api/ui/language", { language: code });
    const address = new URL(location.href);
    address.searchParams.delete("lang");  // a language only looked at until now
    history.replaceState(null, "", address);
    location.reload();
  } catch (e) {
    showToast(e.message, "error");
  }
}
window.chooseLanguage = chooseLanguage;

async function saveAppearance(skin, mode, message) {
  if (document.documentElement.getAttribute("data-preview") === "1") {
    showToast(tr`Previewing. Remove ?skin= from the address to keep a look.`, "info");
    return;
  }
  try {
    await apiPost("/api/ui/appearance", { skin, daylight: mode });
    showToast(message, "success");
  } catch (e) {
    showToast(tr`Could not save the look: ${e.message}`, "error");
  }
}

function chooseSkin(skin) {
  if (skin === currentSkin()) return;
  applySkin(skin, currentMode());
  saveAppearance(skin, currentMode(), tr`${skinName(skin)} is now FrameLoad's look.`);
}
window.chooseSkin = chooseSkin;

function chooseDaylight(mode) {
  applySkin(currentSkin(), mode);
  saveAppearance(currentSkin(), mode, mode === "dark" ? tr`Daylight now uses its dark version.` : tr`Daylight now uses its light version.`);
}
window.chooseDaylight = chooseDaylight;

function renderAppearance() {
  const box = document.getElementById("appearance-options");
  if (!box) return;
  const cur = currentSkin();
  box.innerHTML = SKINS.map(k => `
    <button type="button" class="skin-tile${k.id === cur ? " on" : ""}" data-nav-key="look:${k.id}" role="radio" aria-checked="${k.id === cur}" onclick="chooseSkin('${k.id}')">
      <span class="skin-thumb skin-thumb-${k.id}" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
      <span class="skin-text">
        <span class="skin-name">${escapeHtml(k.name)}${k.id === "a" ? `<em>${tr`Default`}</em>` : ""}</span>
        <span class="skin-note">${escapeHtml(k.note)}</span>
      </span>
    </button>`).join("");
  const modes = document.getElementById("daylight-mode");
  if (modes) {
    modes.hidden = cur !== "f";
    modes.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.mode === currentMode()));
  }
  renderLanguage();
}

function noteDownloadActivity() {
  const active = (state.downloads || []).find(t => ["downloading", "decompressing", "installing"].includes(t.status));
  const name = (active && active.game && active.game.name) || "";
  state.activity.download = active ? {
    label: active.status === "installing" ? (name ? tr`Installing ${name}` : tr`Installing`)
      : active.status === "decompressing" ? (name ? tr`Unpacking ${name}` : tr`Unpacking`)
      : name ? tr`Downloading ${name}` : tr`Downloading`,
    percent: Math.max(0, Math.min(100, Number(active.progress_percent) || 0)),
    detail: active.status === "downloading" ? tn(active.speed_formatted) : "",
  } : null;
  renderShellStatus();
}

// The status dock and the controller-hint bar, filled for every look; the look decides whether and
// where they show. A look with its own status area gets status(ctx).
function renderShellStatus() {
  const dev = deviceStatus();
  const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
  set("dock-battery", dev.battery == null ? "" : `${icon("battery")}<span>${dev.plugged ? tr`${dev.battery}% charging` : `${dev.battery}%`}</span>`);
  set("dock-storage", dev.freeGb == null ? "" : `${icon("drive")}<span>${tr`${dev.freeGb} GB free`}</span>`);
  set("dock-cpu", dev.cpu == null ? "" : `${icon("cpu")}<span>CPU ${dev.cpu}%</span>`);
  set("dock-mem", dev.ramUsedGb == null ? "" : `${icon("memory")}<span>RAM ${figure(dev.ramUsedGb)}/${dev.ramTotalGb} GB</span>`);
  // The bottom bar's figures (for looks that show it). The buttons stay, only their content
  // changes, so a controller's focus on one survives the updates.
  const stat = (id, html, title) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.hidden = !html;
    if (html && el.innerHTML !== html) el.innerHTML = html;
    if (title) el.title = title;
  };
  stat("hint-free", dev.freeGb == null ? "" : `${icon("drive")}<span>${tr`${Math.round(dev.freeGb)} GB free`}</span>`);
  stat("hint-perf", dev.cpu == null ? "" : `${icon("cpu")}<span>CPU ${dev.cpu}%</span>` +
    (dev.ramUsedGb == null ? "" : `<i class="hint-sep" aria-hidden="true"></i>${icon("memory")}<span>RAM ${figure(dev.ramUsedGb)}/${dev.ramTotalGb} GB</span>`),
    dev.cpu == null ? "" : `CPU ${dev.cpu}%` + (dev.ramTitle && ` · ${dev.ramTitle}`));
  const act = state.activity.port || state.activity.move || state.activity.download;
  const actHtml = act ? `${icon(state.activity.port ? "port" : state.activity.move ? "drive" : "download", "act-icon")}<span class="act-label">${escapeHtml(act.label)}</span><span class="act-bar"><i style="width:${act.queued ? 100 : act.percent}%"></i></span><span class="act-pct">${act.queued ? tr`Waiting` : act.percent + "%"}</span>` : "";
  ["dock-activity", "hint-activity"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.hidden = !act;
    el.innerHTML = actHtml;
  });
  const view = SKIN_VIEWS[currentSkin()];
  if (view && view.status) view.status(skinContext());
}

function openActivity() {
  if (state.activity.port) openPortingModal();
  else goToTab(state.activity.move ? "storage" : "downloads");
}
window.openActivity = openActivity;

document.addEventListener("DOMContentLoaded", () => {
  renderAppearance();
  renderShellStatus();
});
