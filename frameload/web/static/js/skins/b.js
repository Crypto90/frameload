// Look B: Spatial. Registers how this look draws the library (see registerSkin in app.js).
// The Library is a big title, a segmented filter, a "Jump back in" row of wide cards and a grid of
// app icons with their names below, like a headset's home screen.
(function () {
  const FILTERS = [
    ["all", tr`All`],
    ["vr", tr`VR games`],
    ["flat", tr`2D apps`],
    ["attention", tr`Needs attention`],
  ];
  let filter = "all";   // kept across re-renders (search, sort, running state)

  function level(game) {
    return (game.compat && game.compat.level) || "";
  }

  function needsAttention(ctx, game) {
    const l = level(game);
    return l === "needs_port" || l === "blocked" || !!game.port_failed || !!ctx.updateFor(game);
  }

  function inFilter(ctx, game, id) {
    if (id === "vr") return !!game.is_vr;
    if (id === "flat") return !game.is_vr;
    if (id === "attention") return needsAttention(ctx, game);
    return true;
  }

  // The status shown on an icon, most important first.
  function pip(ctx, game) {
    const l = level(game);
    if (game.is_running) return { cls: "run", text: tr`Playing`, say: tr`playing now` };
    if (l === "blocked") return { cls: "blocked", text: tr`Can't run`, say: tr`cannot run on the Steam Frame` };
    if (game.port_failed) return { cls: "", text: tr`Port failed`, say: tr`porting failed` };
    if (l === "needs_port") return { cls: "", text: tr`Port`, say: tr`needs porting` };
    if (ctx.updateFor(game)) return { cls: "update", text: tr`Update`, say: tr`update ready` };
    return null;
  }

  // The round button on a Jump back in card: the same choice as the standard Play button.
  function roundButton(ctx, game) {
    const pkg = ctx.arg(game.package);
    const name = ctx.esc(game.title || game.package);
    if (game.is_running) {
      // A running VR game can play behind Steam's menu and this window: Show brings it in front.
      const show = game.is_vr
        ? `<button type="button" class="sp-round show" aria-label="${tr`Show ${name}`}" title="${tr`Show ${name}`}" onclick="event.stopPropagation(); showGame(${pkg})">${ctx.icon("play")}</button>`
        : "";
      return `${show}<button type="button" class="sp-round stop" aria-label="${tr`Stop ${name}`}" title="${tr`Stop`}" onclick="event.stopPropagation(); stopGame(${pkg})">${ctx.icon("stop")}</button>`;
    }
    // Update sits beside Play: the player chooses whether to play the version they have first.
    const update = ctx.updateFor(game)
      ? `<button type="button" class="sp-round update" aria-label="${tr`Update ${name}`}" title="${ctx.esc(ctx.updateTitle(game))}" onclick="event.stopPropagation(); updateGame(${pkg})">${ctx.icon("update")}</button>`
      : "";
    const start = ctx.start(game);
    return `<button type="button" class="sp-round" aria-label="${ctx.esc(start.label)} ${name}" title="${ctx.esc(start.title || start.label)}" onclick="event.stopPropagation(); ${start.press}">${ctx.icon(start.icon)}</button>${update}`;
  }

  function cardHtml(ctx, game) {
    const pkg = ctx.arg(game.package);
    const title = ctx.esc(game.title || game.package);
    const total = ctx.playtime(game.playtime_seconds);
    const status = game.is_running
      ? `<span class="sp-dot" aria-hidden="true"></span>${tr`Playing now`}${total ? ` · ${ctx.esc(total)}` : ""}`
      : `${ctx.esc(ctx.played(game))}${total ? ` · ${ctx.esc(total)}` : ""}`;
    // The hero has no title painted into it (a banner usually does), so the card's own title and
    // the app's icon read cleanly on top of it.
    const banner = ctx.esc(ctx.art(game, "banner"));
    return `
      <div class="sp-card" role="button" tabindex="0" data-nav-key="card:${ctx.esc(game.package)}"
           aria-label="${title}" onclick="openGameModal(${pkg}, 'installed')">
        <img class="sp-card-art" src="${ctx.esc(ctx.art(game, "hero"))}" alt="" draggable="false" decoding="async"
             data-fallback="${banner}">
        <span class="sp-card-icon"><img src="${ctx.esc(ctx.art(game, "icon"))}" alt="" draggable="false" decoding="async"
             data-fallback="${ctx.esc(ctx.art(game, "apk_icon"))}"></span>
        <div class="sp-card-info"><b>${title}</b><small>${status}</small></div>
        ${roundButton(ctx, game)}
      </div>`;
  }

  function appHtml(ctx, game) {
    const pkg = ctx.arg(game.package);
    const title = ctx.esc(game.title || game.package);
    const p = pip(ctx, game);
    const kind = game.is_vr ? tr`VR game` : tr`2D app`;
    const apk = ctx.esc(ctx.art(game, "apk_icon"));
    const c = ctx.community(game);
    return `
      <button type="button" class="sp-app" data-nav-key="app:${ctx.esc(game.package)}"
              aria-label="${title}, ${kind}${p ? `, ${p.say}` : ""}${c ? `, ${ctx.esc(tr`compatibility list: ${c.label}`)}` : ""}"
              title="${title}${c ? ` · ${ctx.esc(c.label)}` : ""}"
              onclick="openGameModal(${pkg}, 'installed')">
        <span class="sp-icon">
          <img src="${ctx.esc(ctx.art(game, "icon"))}" alt="" draggable="false" decoding="async" loading="lazy"
               data-fallback="${apk}">
          ${p ? `<i class="sp-pip ${p.cls}">${p.text}</i>` : ""}
          ${c ? `<b class="sp-compat ${ctx.esc(c.status)}" aria-hidden="true"></b>` : ""}
        </span>
        <span class="sp-name">${title}</span>
      </button>`;
  }

  function headHtml(ctx) {
    const all = ctx.state.installed || [];
    const parts = [];
    if (ctx.query) {
      parts.push(tr`${ctx.games.length} of ${all.length} match “${ctx.esc(ctx.query)}”`);
    } else {
      parts.push(all.length === 1 ? tr`1 game or app` : tr`${all.length} games and apps`);
      const running = all.filter(g => g.is_running).length;
      const updates = all.filter(g => ctx.updateFor(g)).length;
      const ports = all.filter(g => level(g) === "needs_port").length;
      if (running) parts.push(running === 1 ? tr`1 playing` : tr`${running} playing`);
      if (updates) parts.push(updates === 1 ? tr`1 update ready` : tr`${updates} updates ready`);
      if (ports) parts.push(tr`${ports} to port`);
    }
    return `<header class="sp-head"><h2>${tr`Library`}</h2><p>${parts.map(t => `<span>${t}</span>`).join(" · ")}</p></header>`;
  }

  function segHtml(ctx) {
    return `
      <div class="sp-seg" role="group" aria-label="${tr`Show`}">
        ${FILTERS.map(([id, label]) => {
          const n = ctx.games.filter(g => inFilter(ctx, g, id)).length;
          const count = id === "attention"
            ? (n ? `<small class="sp-alert">${n}</small>` : "")
            : `<small>${n}</small>`;
          return `<button type="button" class="${filter === id ? "on" : ""}" aria-pressed="${filter === id}"
                    data-nav-key="tool-filter:${id}" onclick="SpatialLook.filter('${id}')">${label}${count}</button>`;
        }).join("")}
      </div>`;
  }

  function noneHtml(id) {
    const [title, text] = {
      vr: [tr`No VR games here`, tr`Nothing in your library is one of the VR games.`],
      flat: [tr`No 2D apps here`, tr`Nothing in your library is one of the 2D apps.`],
      attention: [tr`No games that need attention here`, tr`Every game is ported, up to date and ready to play.`],
    }[id] || [tr`No games here`, tr`Nothing in your library is one of the games.`];
    return `
      <div class="sp-none">
        <h3>${title}</h3>
        <p>${text}</p>
        <div class="empty-actions"><button type="button" class="btn-secondary" data-nav-key="tool-filter:all" onclick="SpatialLook.filter('all')">${tr`Show Everything`}</button></div>
      </div>`;
  }

  function library(ctx) {
    const shown = ctx.games.filter(g => inFilter(ctx, g, filter));
    const recent = filter === "all" ? ctx.recent : [];
    ctx.root.innerHTML = `
      ${headHtml(ctx)}
      ${segHtml(ctx)}
      ${recent.length ? `
        <h3 class="sp-label">${tr`Jump back in`}</h3>
        <div class="sp-continue">${recent.map(g => cardHtml(ctx, g)).join("")}</div>
        <h3 class="sp-label">${tr`All games and apps`}</h3>` : ""}
      ${shown.length ? `<div class="sp-grid">${shown.map(g => appHtml(ctx, g)).join("")}</div>` : noneHtml(filter)}`;
  }

  function empty(ctx) {
    return `
      <header class="sp-head"><h2>${tr`Library`}</h2><p>${tr`Nothing installed yet`}</p></header>
      <div class="sp-none">
        <h3>${tr`Your library is empty`}</h3>
        <p>${tr`Install something from Browse, or a file you already have. Everything you install appears here and in your Steam library.`}</p>
        <div class="empty-actions">
          <button type="button" class="btn-primary" onclick="goToTab('catalog')">${tr`Browse Apps`}</button>
          <button type="button" class="btn-secondary" onclick="goToTab('sideload')">${tr`Install a File`}</button>
        </div>
      </div>`;
  }

  window.SpatialLook = {
    filter(id) {
      if (!FILTERS.some(([f]) => f === id)) return;
      filter = id;
      renderInstalledGrid();
    },
  };

  registerSkin("b", {
    library,
    empty,
    unmount() {
      filter = "all";
    },
  });
})();
