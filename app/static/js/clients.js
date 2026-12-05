// Вкладка «Клиенты»: таблица, QR-коды, окно клиента.
"use strict";

/* ================================================================ клиенты */
function serverMissing() {
  return S.target && S.target.exists === false;
}
/* При опросе обновляем только изменившиеся строки и сохраняем поле поиска, даже если изменился порядок. */
let clientParts = null,
  clientsShown = null;
const ROWS_MARK = "\u0000rows\u0000";
function patchClients(html) {
  const now = clientParts,
    was = clientsShown;
  const table = $("#cl-rows");
  if (!now || !was || !table || now.members !== was.members) return false;
  const banner = html.slice(0, html.length - now.html.length);
  if (banner + now.shell !== was.banner + was.shell) return false;
  const tpl = document.createElement("tbody");
  for (const [i, [, rows]] of now.groups.entries()) {
    const body = table.tBodies[i];
    const nodes = body.querySelectorAll("tr[data-pk]");
    const previous = new Map(was.groups[i][1].map(([pk, h], j) => [pk, { h, node: nodes[j] }]));
    let next = null;
    for (let j = rows.length - 1; j >= 0; j--) {
      const [pk, h] = rows[j];
      const old = previous.get(pk);
      let tr = old.node;
      if (h !== old.h) {
        tpl.innerHTML = h;
        tr = tpl.firstElementChild;
        tr.onclick = clientRowClick;
        old.node.replaceWith(tr);
      }
      if (tr.nextElementSibling !== next) body.insertBefore(tr, next);
      next = tr;
    }
  }
  now.banner = banner;
  clientsShown = now;
  if ($("#client-search")) filterClients();
  return true;
}
/* Нажатие на строку клиента — одна функция на все строки, не стрелка внутри patchClients: стрелка держала всю
   область patchClients (прежние строки `rows`, прежние `was`/`now`), а строка с ней — следующая замена, и так
   по цепочке. Каждая заменённая строка оставалась в памяти навсегда: на тысяче клиентов страница росла на
   ~20 МБ в минуту, на пятидесяти — ~70 МБ в час (оптимизация 2026-11-21). */
function clientRowClick(e) {
  editClient(e.currentTarget.dataset.pk);
}

const CLIENT_ONLINE_WINDOW = 180;
const CLIENT_SORT_FIELDS = {
  name: { label: "cl.col_name" },
  activity: { label: "cl.col_activity" },
  exit: { label: "cl.col_exit", shortLabel: "quality.route_exit" },
  traffic: { label: "cl.col_month", shortLabel: "ex.traffic" }
};
const CLIENT_SORT_DEFAULT = { field: "name", direction: "asc" };
const CLIENT_SORT_ARROW = "M5 4v12M2 13l3 3 3-3";
const CLIENT_SORT_ICONS = {
  none: "M6 8l4-4 4 4M6 12l4 4 4-4",
  asc: `${CLIENT_SORT_ARROW}M11 5h3M11 10h5M11 15h7`,
  desc: `${CLIENT_SORT_ARROW}M11 5h7M11 10h5M11 15h3`
};
const CLIENT_SORT_ICON = `<svg class="client-sort-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor"
  stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
  <path d="${CLIENT_SORT_ICONS.none}"></path></svg>`;
let clientSort = CLIENT_SORT_DEFAULT;
let clientOnline = false;

function compareClients(a, b, collator) {
  if (a.value == null && b.value != null) return 1;
  if (b.value == null && a.value != null) return -1;
  const order = typeof a.value === "number" ? a.value - b.value : collator.compare(a.value, b.value);
  return (clientSort.direction === "asc" ? order : -order) || collator.compare(a.name, b.name);
}

function clientSortHead(field, { label }) {
  return `<th scope="col"${field === "traffic" ? ' class="client-traffic"' : ""}>
    <button type="button" class="client-sort-head" id="client-sort-${field}" data-client-sort="${field}">
      ${esc(t(label))}${CLIENT_SORT_ICON}
    </button>
  </th>`;
}

function clientSortDropdown() {
  const choices = Object.entries(CLIENT_SORT_FIELDS).map(
    ([field, { label }]) => `<li><button type="button" class="client-sort-option" aria-pressed="false"
      data-client-sort="${field}">${esc(t(label))}${CLIENT_SORT_ICON}</button></li>`
  );
  return `<details class="client-sort" id="client-sort">
    <summary class="btn" id="client-sort-button"><span id="client-sort-label"></span>${CLIENT_SORT_ICON}</summary>
    <ul class="client-sort-options" aria-label="${esc(t("cl.sort"))}">${choices.join("")}</ul>
  </details>`;
}

function updateClientSortControls() {
  const trigger = $("#client-sort-button");
  if (!trigger) return;
  const { field, direction } = clientSort;
  const { label, shortLabel } = CLIENT_SORT_FIELDS[field];
  const directionLabel = t("cl.sort_" + direction);
  $("#client-sort-label").textContent = t(shortLabel || label);
  $("path", trigger).setAttribute("d", CLIENT_SORT_ICONS[direction]);
  trigger.title = t("cl.sort_current", { field: t(label), direction: directionLabel });
  trigger.setAttribute("aria-label", trigger.title);
  $$("[data-client-sort]", $("#main")).forEach((button) => {
    const key = button.dataset.clientSort;
    const selected = key === field;
    const name = t(CLIENT_SORT_FIELDS[key].label);
    $("path", button).setAttribute("d", CLIENT_SORT_ICONS[selected ? direction : "none"]);
    button.title = selected ? t("cl.sort_option", { field: name, direction: directionLabel }) : name;
    const header = button.closest("th");
    if (header) {
      if (selected) header.setAttribute("aria-sort", direction === "asc" ? "ascending" : "descending");
      else header.removeAttribute("aria-sort");
    } else {
      button.setAttribute("aria-pressed", selected);
      button.setAttribute("aria-label", button.title);
    }
  });
}

document.addEventListener("click", (e) => {
  const sort = $("#client-sort[open]");
  if (sort && !sort.contains(e.target)) sort.open = false;
});

function viewClients() {
  const grouped = !groupAdmin();
  const needsExit = !grouped && !S.can_create_clients;
  const search = t(grouped ? "cl.search_grouped" : "cl.search");
  const nSoon = S.clients.filter(endingSoon).length;
  if (!nSoon) clientSoon = false;
  const soon = nSoon
    ? `<button type="button" class="btn" id="client-soon" aria-pressed="false">⏳ ${esc(t("cl.soon", { n: nSoon }))}</button>`
    : "";
  const { field } = clientSort;
  const filters =
    S.clients.length && !serverMissing()
      ? `
      ${clientSortDropdown()}
      <button type="button" class="btn" id="client-online" aria-controls="cl-rows" aria-pressed="false">
        <span class="dot" aria-hidden="true"></span><span id="client-online-label"></span></button>
      ${soon}`
      : "";
  clientParts = null;
  const head = `
    <div class="section-head">
      <div><h2>${esc(t("cl.title"))}</h2>${grouped ? `<p class="muted small">${esc(t("cl.subtitle"))}</p>` : ""}</div>
      <button class="btn primary" id="add-client" ${needsExit ? `title="${esc(t("err.own_exit_required"))}"` : ""} ${serverMissing() || !S.target || needsExit ? "disabled" : ""}>${esc(t("cl.add"))}</button>
    </div>
    ${S.clients.length ? `<div class="actions client-toolbar"><input type="search" id="client-search" aria-label="${esc(search)}" placeholder="${esc(search)}">${filters}</div>` : ""}`;
  if (serverMissing())
    return `<section class="section">${head}<div class="panel empty"><p>${esc(t("srv.missing"))}</p>${groupAdmin() ? "" : `<button class="btn primary" data-goto="server">${esc(t("srv.create_title"))}</button>`}</div></section>`;
  if (!S.clients.length)
    return `<section class="section">${head}<div class="panel empty"><p>${esc(t("cl.empty"))}</p><p class="small">${esc(t(needsExit ? "err.own_exit_required" : "cl.empty_hint2"))}</p></div></section>`;
  const byOwner = new Map();
  const systemGroup = t("cl.system_group");
  let nextOfflineAt = Infinity;
  for (const c of S.clients) {
    const owner = grouped ? c.owner || "" : "";
    const expires = c.enabled && c.live?.handshake ? c.live.handshake + CLIENT_ONLINE_WINDOW : 0;
    const online = expires > S.now;
    if (online) nextOfflineAt = Math.min(nextOfflineAt, expires);
    if (!byOwner.has(owner)) byOwner.set(owner, []);
    const route = clientRoute(c);
    const name = c.name || t("cl.unnamed");
    const value = {
      name,
      activity: c.enabled ? c.live?.handshake || null : null,
      exit: route.name || null,
      traffic: monthBytes(c)
    }[field];
    const row = clientRow(c, grouped ? owner || systemGroup : "", online, route);
    byOwner.get(owner).push({ name, value, row });
  }
  const owners = [...byOwner].sort(([a], [b]) => a.localeCompare(b, LANG));
  const members = JSON.stringify(owners.map(([owner, entries]) => [owner, entries.map(({ row }) => row[0])]));
  const collator = new Intl.Collator(LANG, { numeric: true, sensitivity: "base" });
  const groups = owners.map(([owner, entries]) => [
    owner,
    entries.sort((a, b) => compareClients(a, b, collator)).map(({ row }) => row)
  ]);
  const bodies = groups
    .map(
      ([owner, rows]) => `<tbody${grouped ? ` data-client-group="${esc(owner)}"` : ""}>${
        grouped
          ? `
    <tr class="client-group-head"><th scope="rowgroup" colspan="4"><bdi>${esc(owner || systemGroup)}</bdi>
      <span class="client-group-count">${esc(fmtNum(rows.length))}</span></th></tr>`
          : ""
      }
    ${rows.map(([, html]) => html).join("")}</tbody>`
    )
    .join("");
  const shell = `
  <section class="section">${head}
    <div class="panel"><table class="table responsive" id="cl-rows">
      <colgroup><col class="client-col-name"><col class="client-col-activity"><col><col class="client-col-traffic"></colgroup>
      <thead><tr>${Object.entries(CLIENT_SORT_FIELDS)
        .map(([field, config]) => clientSortHead(field, config))
        .join("")}</tr></thead>
      ${ROWS_MARK}
    </table><div class="empty" id="client-no-match" role="status" hidden>${esc(t("cl.no_match"))}</div></div>
  </section>`;
  const html = shell.replace(ROWS_MARK, () => bodies);
  clientParts = { shell, groups, members, html, banner: "", nextOfflineAt };
  return html;
}
function clientRoute(c) {
  const wanted = c.fixed_exit ? "up:" + c.fixed_exit : c.policy.outbound !== "inherit" ? c.policy.outbound : c.default;
  const preferredId = wanted?.startsWith("up:") ? wanted.slice(3) : null;
  const preferred = preferredId && upstreamById(preferredId);
  const upstream = upstreamByNum(c.effective);
  const blocked = c.enabled && !c.shared_exit && c.effective === "block";
  const reserve = c.fixed_exit_assigned && c.balanced;
  if (!c.enabled) return { name: "", note: "", blocked, preferred };
  if (blocked) {
    const explicit = wanted === "block" && !c.balanced && !c.fixed_exit_assigned;
    const note = c.fixed_access_revoked
      ? t("sharing.fixed_revoked")
      : reserve
        ? t("cl.route_no_reserve")
        : preferred
          ? t("cl.route_exit_down", { name: preferred.name })
          : "";
    return { name: t(explicit ? "out.block" : "cl.route_unavailable"), note, blocked, preferred };
  }
  const name = c.shared_exit
    ? c.shared_exit_name || t("acc.shared_exit")
    : upstream?.name || t(c.effective === "direct" ? "out.direct" : "out.deleted");
  const fallback = reserve || (preferred && preferred.id !== (upstream?.id || c.shared_exit_id));
  let note = "";
  if (fallback) {
    note = t("cl.route_reserve");
    if (c.fixed_access_revoked) note += " · " + t("sharing.fixed_revoked");
    else if (preferred) note += " " + t("out.instead", { name: preferred.name });
  } else if (!c.shared_pool) {
    if (c.fixed_exit_assigned) note = t("cl.route_pinned");
    else if (c.manual_route) note = t("cl.manual");
    else if (c.balanced) note = t("pool.fixed_auto");
  }
  const scope = c.shared_exit ? c.shared_exit_scope || "pool" : upstream ? "own" : null;
  return { name, note, blocked, preferred, scope };
}

function clientRow(c, groupLabel, online, route) {
  const group = groupAdmin();
  const live = c.live || {};
  const age = live.handshake ? S.now - live.handshake : null;
  const p = c.policy;
  const tags = group
    ? p.note
      ? `<div class="small muted"><bdi>${esc(p.note)}</bdi></div>`
      : ""
    : (!c.enabled ? `<span class="tag tag-off">${esc(t("cl.disabled_tag"))}</span>` : "") +
      (p.rules_mode === "custom" ? `<span class="tag">${esc(t("cl.custom_tag"))}</span>` : "") +
      (p.note ? `<span class="tag"><bdi>${esc(p.note)}</bdi></span>` : "") +
      (c.cps ? `<span class="tag" title="${esc(t("cl.cps"))}">${esc(cpsTag(c.cps))}</span>` : "") +
      limitTags(c);
  const query = [c.name, c.ip, p.note, groupLabel, route.name, route.preferred?.name].join(" ").toLowerCase();
  const autoOff = c.limits?.auto_off || "";
  const stopped =
    autoOff === "group_exit"
      ? "group_exit.client_paused"
      : autoOff === "exp"
        ? "cl.tag_expired"
        : autoOff.startsWith("quota:")
          ? "cl.tag_quota"
          : "cl.disabled_tag";
  // Скорость сейчас заполняет fillSpeeds: строка не меняется на каждом опросе.
  const activity = !c.enabled
    ? `<span class="muted">${group || autoOff === "group_exit" ? esc(t(stopped)) : "—"}</span>`
    : `<span class="state"><span class="dot ${online ? "ok" : ""}"></span>${esc(online ? t("cl.online") : fmtAge(age))}</span>`;
  const speed = online ? ` data-speed="${esc(c.public_key)}"` : "";
  return [
    c.public_key,
    `<tr class="click ${c.enabled ? "" : "row-off"}" ${online ? "data-online" : ""} ${endingSoon(c) ? 'data-soon="1"' : ""} data-pk="${esc(c.public_key)}" data-q="${esc(query)}">
    <td><span class="client-name"><bdi>${esc(c.name || t("cl.unnamed"))}</bdi></span>${tags}</td>
    <td data-m="sub" class="client-activity">${activity}<span class="cl-speed small muted"${speed}>—</span></td>
    <td data-m="right" class="client-route"><span class="client-route-name ${route.blocked ? "err" : ""}">${exitNameHtml(route.name || "—", group ? route.scope : null)}</span>
      ${route.note ? `<div class="small muted">${esc(route.note)}</div>` : ""}
      ${c.enabled && c.exit_issue ? `<div class="small warn-text">${esc(exitQualityLabel(c.exit_issue))}</div>` : ""}</td>
    <td data-m="month" class="client-traffic muted"><div class="client-traffic-value">${group ? esc(fmtBytes(monthBytes(c))) : trafficCell(c)}</div><span class="m-label">${esc(t("ex.month"))}</span></td>
  </tr>`
  ];
}
/* Скорость клиентов сейчас (1.23.0): S.speeds приходит с каждым ответом опроса, и короткий ответ «ничего не
   изменилось» её тоже несёт — обновляются только эти места, не строки таблицы. «↓ к клиенту ↑ от клиента». */
function fillSpeeds() {
  const sp = (S && S.speeds) || {};
  $$("#main [data-speed]").forEach((el) => {
    const v = sp[el.dataset.speed];
    const d = v ? fmtMbps(v[0], false) : "0",
      u = v ? fmtMbps(v[1], false) : "0";
    const active = v && (d !== "0" || u !== "0");
    const html = active ? mbpsHtml(d, u) : "—";
    if (el.innerHTML !== html) {
      el.innerHTML = html;
      el.title = active ? el.textContent : "";
    }
  });
}
function monthBytes(c) {
  const x = c.traffic || {};
  return (x.month_rx || 0) + (x.month_tx || 0);
}
function totalBytes(c) {
  const x = c.traffic || {};
  return (x.total_rx || 0) + (x.total_tx || 0);
}
function clientSpeedHtml(speed) {
  return speed ? mbpsHtml(fmtMbps(speed[0]), fmtMbps(speed[1])) : "—";
}
function isoDay(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function fmtDay(ts) {
  return dateFmt({ day: "numeric", month: "short", year: "numeric" }).format(new Date(ts * 1000));
}
function limitTags(c) {
  const L = c.limits || {};
  const defaults = c.default_rates || {};
  let h = "";
  if (L.auto_off === "exp") h += `<span class="tag tag-off">${esc(t("cl.tag_expired"))}</span>`;
  else if ((L.auto_off || "").startsWith("quota:")) h += `<span class="tag tag-off">${esc(t("cl.tag_quota"))}</span>`;
  else if (L.expires && L.expires <= S.now) h += `<span class="tag tag-warn">${esc(t("cl.tag_expired"))}</span>`;
  else if (L.expires)
    h += `<span class="tag ${L.expires - S.now < 3 * 86400 ? "tag-warn" : ""}">${esc(t("cl.tag_until", { date: fmtDay(L.expires) }))}</span>`;
  const down = L.rate_down || defaults.rate_down,
    up = L.rate_up || defaults.rate_up;
  if (down || up)
    h += `<span class="tag" title="${esc(t(L.rate_down || L.rate_up ? "cl.rate" : "acc.default_limit"))}">${rateHtml(down, up)}</span>`;
  return h;
}
function trafficCell(c) {
  const L = c.limits || {};
  const month = monthBytes(c);
  if (!L.quota) return esc(fmtBytes(month));
  const allTime = L.period === "total";
  const used = allTime ? totalBytes(c) : month;
  const pct = Math.min(100, Math.round((used / L.quota) * 100));
  const quota = esc(t("share.of", { used: fmtBytes(used), limit: fmtBytes(L.quota) }));
  const label = esc(t(allTime ? "cl.quota_total" : "cl.quota_month"));
  return `${allTime ? `${esc(fmtBytes(month))}<div class="small" title="${label}">${esc(t("footer.total"))} · ${quota}</div>` : quota}
    <div class="meter ${pct >= 90 ? "hot" : ""}" title="${label}"><span style="width:${pct}%"></span></div>`;
}
/* трафик по выходам: месячные итоги, квоты выходов */
function acctOn() {
  return !!(S.acct && S.acct.state === "ok");
}
function arrowsText(x, period = "month") {
  x = x || {};
  return `↓ ${fmtBytes(x[period + "_tx"])} ↑ ${fmtBytes(x[period + "_rx"])}`;
}
function arrows(x, period = "month") {
  x = x || {};
  return transferHtml(fmtBytes(x[period + "_tx"]), fmtBytes(x[period + "_rx"]));
}
function quotaSwitched(u) {
  return !!(u.enabled && u.over_quota && u.quota_action !== "notify");
}
// варианты «Когда лимит исчерпан»: уведомить, блокировать, напрямую, другие выходы (не сам)
function quotaOptions(u) {
  const sel = u ? u.quota_action : "notify";
  const opts = [
    ["notify", t("ex.qa_notify")],
    ["block", t("out.block")],
    ["direct", t("out.direct")]
  ];
  for (const x of S.upstreams) if (!u || x.id !== u.id) opts.push(["up:" + x.id, x.name]);
  return opts.map(([v, l]) => `<option value="${esc(v)}" ${v === sel ? "selected" : ""}>${esc(l)}</option>`).join("");
}
function exitQuota(u) {
  const x = u.traffic || {},
    used = (x.month_rx || 0) + (x.month_tx || 0);
  const pct = Math.min(100, Math.round((used / u.quota) * 100));
  return `${esc(t("share.of", { used: fmtBytes(used), limit: fmtBytes(u.quota) }))}
    <div class="meter ${pct >= 90 ? "hot" : ""}"><span style="width:${pct}%"></span></div>`;
}
function clientStatsHtml(c) {
  const tr = c.traffic || {},
    bo = tr.by_out || {};
  const group = groupAdmin();
  const route = clientRoute(c);
  const active = (c.active_exits || []).map((u) => (u.direct ? { name: t("out.direct") } : u));
  const showActive = active.some((u) => u.name !== route.name || (group && u.scope !== route.scope));
  const handshake = c.live?.handshake;
  const exits =
    c.exit_traffic ||
    [{ id: "direct", direct: true }, ...S.upstreams]
      .filter((u) => bo[u.id])
      .map((u) => ({
        name: u.name,
        direct: u.direct,
        month_rx: bo[u.id][0],
        month_tx: bo[u.id][1]
      }));
  const trafficRow = (label, x, period = "month") => `<tr><th scope="row">${label}</th>
    <td><bdi>${esc(fmtBytes(x[period + "_tx"]))}</bdi></td><td><bdi>${esc(fmtBytes(x[period + "_rx"]))}</bdi></td></tr>`;
  const rows = exits.map((u) => trafficRow(exitNameHtml(u.direct ? t("out.direct") : u.name, u.scope), u)).join("");
  return `
    <section class="client-stat-block" aria-labelledby="c-speed-heading">
      <div class="client-stat-head"><h3 id="c-speed-heading">${esc(t("speed.peaks"))}</h3>
        <div class="seg" id="c-speed-period" role="group" aria-labelledby="c-speed-heading">
          <button type="button" data-period="hours" aria-pressed="true">${esc(t("speed.hourly"))}</button>
          <button type="button" data-period="days" aria-pressed="false">${esc(t("speed.daily"))}</button>
        </div>
      </div>
      <div class="speed-head client-stat-chart-head"><span class="muted small" id="c-speed-window">${esc(t("speed.last_hours"))}</span>${speedLegendHtml()}</div>
      <div id="c-speed-data" data-speed-plot aria-describedby="c-speed-window"></div>
      <p class="client-stat-speed-note muted small" id="c-speed-note" hidden>${esc(t("speed.no_peaks"))}</p>
      <div class="client-stat-peak"><span class="muted small">${esc(t("speed.month_peak"))}</span><b>${clientSpeedHtml(tr.speed_peak)}</b></div>
    </section>
    <section class="client-stat-block" aria-labelledby="c-traffic-heading">
      <table class="client-stat-traffic">
        <thead><tr>
          <th scope="col" id="c-traffic-heading">${esc(t("ex.traffic"))}</th>
          <th scope="col"><b class="transfer-down" aria-hidden="true">↓</b> ${esc(t("speed.download"))}</th>
          <th scope="col"><b class="transfer-up" aria-hidden="true">↑</b> ${esc(t("speed.upload"))}</th>
        </tr></thead>
        <tbody>${trafficRow(esc(t("cl.this_month")), tr)}${trafficRow(esc(t("cl.all_time")), tr, "total")}</tbody>
        <tbody><tr class="client-stat-exit-heading"><th scope="rowgroup" colspan="3">${esc(t("cl.by_exit"))}</th></tr>
          ${rows || `<tr><td class="muted small" colspan="3">${esc(t("cl.no_exit_traffic"))}</td></tr>`}</tbody>
      </table>
    </section>
    ${
      route.name || showActive || handshake
        ? `<dl class="client-stat-block client-stat-routes">
      ${handshake ? `<div><dt>${esc(t("cl.last_handshake"))}</dt><dd>${esc(fmtTime(handshake))}</dd></div>` : ""}
      ${
        route.name
          ? `<div><dt>${esc(t("cl.default_exit"))}</dt><dd>${exitNameHtml(route.name, group ? route.scope : null)}
        ${c.exit_issue ? `<span class="small warn-text">${esc(exitQualityLabel(c.exit_issue))}</span>` : ""}</dd></div>`
          : ""
      }
      ${showActive ? `<div><dt>${esc(t("cl.sample_exits"))}</dt><dd>${active.map((u) => exitNameHtml(u.name, u.scope)).join("")}</dd></div>` : ""}
    </dl>`
        : ""
    }
    ${group ? "" : `<div class="actions"><button type="button" class="btn" id="c-balance-diagnostic">${esc(t("gj.diagnostic"))}</button></div>`}`;
}

function bindClientSpeed(pk) {
  const output = $("#c-speed-data"),
    windowLabel = $("#c-speed-window"),
    note = $("#c-speed-note");
  const buttons = $$("#c-speed-period button");
  let period = "hours",
    history = null,
    loading = false;
  const render = () => {
    const hourly = period === "hours";
    const step = hourly ? history.hours.step : 86400;
    const points = hourly
      ? history.hours.points
      : history.days.map(([day, ...rates]) => [Date.parse(day) / 1000, ...rates]).reverse();
    const end = hourly ? history.hours.end : Math.floor(history.hours.end / step) * step;
    const start = hourly ? history.hours.start : end - 13 * step;
    const date = { day: "numeric", month: "short" },
      time = { hour: "2-digit", minute: "2-digit" };
    const tick = dateFmt(hourly ? time : date);
    const dateTime = dateFmt({ ...date, ...time });
    note.hidden = points.length > 0;
    drawSpeedChart(output, {
      start,
      end,
      ...speedPlotSeries(points, start, end, step),
      maxGap: step,
      minScale: 12500,
      ticks: [start, end - Math.floor((end - start) / step / 2) * step, end],
      formatTick: (ts) => tick.format(new Date(ts * 1000)),
      formatPoint: (ts) => dateTime.formatRange(new Date(ts * 1000), new Date((ts + step) * 1000)),
      label: windowLabel.textContent
    });
  };
  const load = async () => {
    if (history) {
      render();
      return;
    }
    if (loading) return;
    loading = true;
    output.innerHTML = `<div class="speed-empty muted" role="status">${esc(t("ls.loading"))}</div>`;
    try {
      history = await api("GET", "client-speed/" + encodeURIComponent(pk));
      if (output.isConnected) render();
    } catch (e) {
      if (output.isConnected && !(e instanceof AuthError))
        output.innerHTML = `<div class="speed-empty err" role="status">${esc(e.message)}</div>`;
    } finally {
      loading = false;
    }
  };
  for (const button of buttons)
    button.onclick = () => {
      if (button.dataset.period === period && (history || loading)) return;
      period = button.dataset.period;
      for (const other of buttons) other.setAttribute("aria-pressed", other === button);
      windowLabel.textContent = t(period === "hours" ? "speed.last_hours" : "speed.last_days");
      load();
    };
  return load;
}
function filterClients() {
  const q = ($("#client-search").value || "").toLowerCase().trim();
  const table = $("#cl-rows");
  if (!table) return;
  const onlineButton = $("#client-online");
  onlineButton.setAttribute("aria-pressed", clientOnline);
  $(".dot", onlineButton).classList.toggle("ok", clientOnline);
  $("#client-soon")?.setAttribute("aria-pressed", clientSoon);
  let any = false;
  let onlineCount = 0;
  for (const group of table.tBodies) {
    let visible = 0;
    for (const row of $$("tr[data-q]", group)) {
      const online = row.hasAttribute("data-online");
      if (online) onlineCount++;
      row.hidden = !row.dataset.q.includes(q) || (clientSoon && !row.dataset.soon) || (clientOnline && !online);
      if (!row.hidden) visible++;
    }
    group.hidden = visible === 0;
    const count = $(".client-group-count", group);
    if (count) {
      const value = fmtNum(visible);
      if (count.textContent !== value) count.textContent = value;
    }
    any ||= visible > 0;
  }
  const onlineLabel = $("#client-online-label");
  const label = t("cl.online_filter", { n: onlineCount });
  if (onlineLabel.textContent !== label) onlineLabel.textContent = label;
  table.hidden = !any;
  const empty = $("#client-no-match");
  empty.hidden = any;
  if (!any) empty.textContent = t(clientOnline && !q && !clientSoon ? "cl.no_online" : "cl.no_match");
}
/** срок кончается через 3 дня или меньше, или израсходовано 90 % лимита (как предупреждения в Telegram) */
let clientSoon = false;
function endingSoon(c) {
  const L = c.limits || {};
  if (!c.enabled) return false;
  if (L.expires && L.expires > S.now && L.expires - S.now <= 3 * 86400) return true;
  if (!L.quota) return false;
  const used = L.period === "total" ? totalBytes(c) : monthBytes(c);
  return used >= L.quota * 0.9 && used < L.quota;
}
bind.clients = () => {
  fillSpeeds();
  const s = $("#client-search");
  if (s) s.oninput = filterClients;
  const online = $("#client-online");
  if (online)
    online.onclick = () => {
      clientOnline = !clientOnline;
      filterClients();
    };
  const soon = $("#client-soon");
  if (soon)
    soon.onclick = () => {
      clientSoon = !clientSoon;
      filterClients();
    };
  if (s) filterClients();
  const sort = $("#client-sort");
  if (sort) {
    sort.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || !sort.open) return;
      e.stopPropagation();
      sort.open = false;
      $("#client-sort-button").focus();
    });
    sort.addEventListener("focusout", (e) => {
      if (e.relatedTarget && !sort.contains(e.relatedTarget)) sort.open = false;
    });
  }
  updateClientSortControls();
  $$("[data-client-sort]", $("#main")).forEach((button) => {
    button.onclick = () => {
      const field = button.dataset.clientSort;
      const direction = clientSort.field === field && clientSort.direction === "asc" ? "desc" : "asc";
      clientSort = { field, direction };
      render();
      updateClientSortControls();
    };
  });
  const add = $("#add-client");
  if (add) add.onclick = addClient;
  $$("[data-goto]").forEach((b) => (b.onclick = () => goTab(b.dataset.goto)));
  $$("tr[data-pk]").forEach((tr) => (tr.onclick = clientRowClick));
};

function goTab(name) {
  if (!leaveOk()) return;
  if (tab === "server" && name !== "server") resetServerView();
  tab = name;
  history.replaceState(null, "", "#" + tab);
  render();
  window.scrollTo(0, 0);
}
/** Уход с вкладки с несохранёнными правками: правила маршрутизации и настройки сервера — спросить. */
function leaveOk() {
  if (tab === "routing" && routingDirty()) return confirm(t("rt.leave"));
  if (tab === "server" && srvDirty()) return confirm(t("srv.leave"));
  return true;
}

/** Свой адрес сервера в конфиге клиента (#37): «как у всех» и адреса с вкладки «Сервер».
 *  Выбора нет, пока у сервера один адрес. */
function hostSelect(id, cur, hint = "cl.host_hint") {
  const H = S.hosts || {},
    choices = (H.choices || []).filter((h) => h !== H.default);
  if (H.domain || (!choices.length && !cur)) return "";
  const opts = [["", t("cl.host_default", { v: H.default || "—" })], ...choices.map((h) => [h, h])];
  if (cur && !opts.some(([v]) => v === cur)) opts.push([cur, cur]);
  return `<label class="field"><span>${esc(t("cl.host"))}</span>
    <select id="${id}" dir="auto">${opts.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>
    <span class="hint">${esc(t(hint))}</span></label>`;
}

function configHostSelect() {
  const H = S.hosts || {},
    hosts = H.choices || [];
  if (H.domain || hosts.length < 2) return "";
  return `<label class="field"><span>${esc(t("cl.config_host"))}</span>
    <select id="c-config-host" dir="auto"><option value="">${esc(t("cl.config_host_saved"))}</option>
    ${hosts.map((host) => `<option value="${esc(host)}">${esc(host)}</option>`).join("")}</select></label>`;
}

function addClient() {
  openModal(
    t("cl.add_title"),
    `
    <label class="field"><span>${esc(t("cl.name"))}</span>
      <input type="text" id="n-name" maxlength="60" placeholder="${esc(t("cl.name_ph"))}" autofocus>
      <span class="hint">${esc(t("cl.add_hint"))}</span>
    </label>${hostSelect("n-host", "", "cl.host_new_hint")}`,
    `<button class="btn" data-close>${esc(t("btn.cancel"))}</button><button class="btn primary" id="n-save">${esc(t("cl.create"))}</button>`
  );
  const go = async () => {
    const name = $("#n-name").value.trim();
    if (!name) {
      $("#n-name").focus();
      return;
    }
    if ($("#n-save").disabled) return; // второй Enter, пока первый запрос идёт, — не второй клиент
    $("#n-save").disabled = true;
    try {
      const body = { name };
      if ($("#n-host") && $("#n-host").value) body.host = $("#n-host").value;
      const r = await api("POST", "users", body);
      await refresh();
      toast(t("toast.client_added", { name }));
      editClient(r.public_key, "connect");
    } catch (e) {
      toast(e.message, true);
      $("#n-save").disabled = false;
    }
  };
  $("#n-save").onclick = go;
  $("#n-name").onkeydown = (e) => {
    if (e.key === "Enter") go();
  };
}

/** Растровая картинка, где каждый модуль — целое число физических пикселей (не меньше 3):
 *  SVG с дробным или даже целым размером сканер AmneziaWG на Android читает плохо или не читает.
 *  Размер подбирается после вёрстки по ширине .connect: сначала сам код (до QR_TARGET_CSS_PX),
 *  потом белое поле из оставшегося места — поле никогда не уменьшает код.
 *  На тёмном фоне камера пересвечивает тонкое белое поле, и сканер теряет «тихую зону», поэтому
 *  в тёмной теме тихая зона внутри картинки шире (QR_QUIET_MODULES_DARK, растёт вместе с кодом),
 *  а рамка .qr-box добирает до QR_DARK_PAD_CSS_PX, если хватает места. */
const QR_TARGET_CSS_PX = 300,
  QR_MIN_MODULE_PX = 3,
  QR_QUIET_MODULES = 4,
  QR_QUIET_MODULES_DARK = 6,
  QR_DARK_PAD_CSS_PX = 64;
const qrCodes = new WeakMap();
let qrSeq = 0,
  qrLayoutWidth = 0;
function qrImage(text) {
  qrcode.stringToBytes = qrcode.stringToBytesFuncs["UTF-8"];
  let qr = null;
  for (const lvl of ["M", "L"]) {
    try {
      qr = qrcode(0, lvl);
      qr.addData(text, "Byte");
      qr.make();
      break;
    } catch {
      qr = null;
    }
  }
  if (!qr) return `<p class="muted small">${esc(t("cl.qr_too_big"))}</p>`;
  const id = `qr-${++qrSeq}`;
  requestAnimationFrame(() => {
    const img = document.getElementById(id);
    if (img) {
      qrCodes.set(img, qr);
      drawQr(img);
    }
  });
  return `<img class="qr" id="${id}" alt="QR">`;
}
function drawQr(img) {
  const qr = qrCodes.get(img),
    box = img.parentElement;
  const dark = themeDark();
  const n = qr.getModuleCount(),
    m = dark ? QR_QUIET_MODULES_DARK : QR_QUIET_MODULES,
    size = n + 2 * m;
  const dpr = window.devicePixelRatio || 1;
  box.style.padding = "";
  const style = getComputedStyle(box);
  const pad = parseFloat(style.paddingLeft),
    border = 2 * parseFloat(style.borderLeftWidth);
  const layout = box.closest(".client-connect");
  if (layout && layout.clientWidth) {
    const column = Math.min(400, Math.floor(layout.clientWidth * 0.67));
    const minimumWidth = Math.ceil((size * QR_MIN_MODULE_PX) / dpr) + 2 * pad + border;
    layout.style.setProperty("--connect-qr-width", `${column}px`);
    layout.classList.toggle("connect-split", layout.clientWidth >= 540 && column >= minimumWidth);
  }
  const room = box.parentElement.clientWidth - border;
  const fitPx = Math.floor((Math.min(QR_TARGET_CSS_PX, room - 2 * pad) * dpr) / size);
  const modulePx = Math.max(QR_MIN_MODULE_PX, fitPx);
  const cssPx = (size * modulePx) / dpr;
  if (dark) box.style.padding = `${Math.max(pad, Math.min(QR_DARK_PAD_CSS_PX, Math.floor((room - cssPx) / 2)))}px`;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size * modulePx;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#000";
  for (let r = 0; r < n; r++)
    for (let c = 0; c < n; c++)
      if (qr.isDark(r, c)) ctx.fillRect((c + m) * modulePx, (r + m) * modulePx, modulePx, modulePx);
  img.src = canvas.toDataURL("image/png");
  img.style.width = `${cssPx}px`;
}
function redrawQrs() {
  document.querySelectorAll("img.qr").forEach((img) => {
    if (qrCodes.has(img)) drawQr(img);
  });
}
window.addEventListener("resize", () => {
  const w = document.documentElement.clientWidth;
  if (w === qrLayoutWidth) return;
  qrLayoutWidth = w;
  redrawQrs();
});
window.addEventListener("awgr-theme", redrawQrs); // кнопка «день/ночь» или смена темы системы

// application/octet-stream: с text/plain Chrome на Android дописывает к имени «.txt»,
// и приложение AmneziaVPN не принимает файл «client.conf.txt»
function download(name, text) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "application/octet-stream" }));
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast(t("toast.copied"));
}

async function openClientExitMove(pk, trigger) {
  const path = "client-exit-move/" + encodeURIComponent(pk);
  trigger.disabled = true;
  try {
    const { current, pending, exits } = await api("GET", path);
    if (!trigger.isConnected || !trigger.getClientRects().length || $("#modal2").open) return;
    const targets = exits.filter((u) => u.id !== pending && (pending || u.id !== current?.id));
    if (!targets.length) {
      toast(t(pending ? "cl.move_exit_queued" : "cl.move_exit_no_targets"));
      return;
    }
    const exitLabel = (u) => {
      const duplicate = [...exits, current].some((other) => other && other.id !== u.id && other.name === u.name);
      return duplicate ? `${u.name} · ${u.owner || u.id}` : u.name;
    };
    const currentLabel = current ? exitLabel(current) : t("cl.move_exit_unassigned");
    openModal2(
      t("cl.move_exit"),
      `<p class="small muted">${esc(t("cl.move_exit_current"))} <bdi><strong>${esc(currentLabel)}</strong></bdi></p>
      <label class="field"><span>${esc(t("cl.move_exit_destination"))}</span>
        <select id="c-move-destination" data-field="exit">
          <option value="" disabled selected>${esc(t("cl.move_exit_pick"))}</option>
          ${targets.map((u) => `<option value="${esc(u.id)}">${esc(exitLabel(u))}</option>`).join("")}
        </select>
        <span class="hint">${esc(t("cl.move_exit_hint"))}</span>
      </label>`,
      `<button class="btn" data-close>${esc(t("btn.cancel"))}</button>
      <button class="btn primary" id="c-move-confirm" disabled>${esc(t("cl.move_exit_apply"))}</button>`
    );
    const dialog = $("#modal2");
    dialog.addEventListener(
      "close",
      () => {
        if (!dialog.open && trigger.isConnected) trigger.focus({ preventScroll: true });
      },
      { once: true }
    );
    const select = $("#c-move-destination", dialog);
    const confirm = $("#c-move-confirm", dialog);
    select.onchange = () => (confirm.disabled = !select.value);
    confirm.onclick = async () => {
      select.disabled = confirm.disabled = true;
      try {
        const { queued } = await api("POST", path, { exit: select.value });
        if (dialog.open && confirm.isConnected) closeModal2();
        if (queued) toast(t("cl.move_exit_queued"));
        refresh();
      } catch (e) {
        if (!(e instanceof AuthError)) toast(e.message, true);
        select.disabled = confirm.disabled = false;
        if (dialog.open && confirm.isConnected) markField(e, dialog);
      }
    };
  } catch (e) {
    if (!(e instanceof AuthError)) toast(e.message, true);
  } finally {
    trigger.disabled = false;
  }
}

function editClient(pk, section = null) {
  const c = S.clients.find((x) => x.public_key === pk);
  if (!c) return;
  const draft = {
    outbound: c.policy.outbound,
    rules_mode: c.policy.rules_mode,
    note: c.policy.note,
    rules: c.policy.rules_mode === "custom" ? structuredClone(c.policy.rules) : copyRules(S.routing.rules)
  };
  const group = groupAdmin();
  const canMoveExit = !group && c.enabled && c.balanced && !c.fixed_exit_assigned;
  let view = section || (c.has_config ? "connect" : group ? "manage" : "route");
  const L = c.limits || {};
  const heldByGroup = !c.enabled && L.auto_off === "group_exit";
  const fixed = c.fixed_exit || (c.fixed_exit_assigned ? "_" : "");
  const fixedFallback = c.fixed_fallback || (fixed ? "block" : "auto");
  const choices = new Set(c.fixed_choices || []);
  const exitChoices = S.upstreams.filter((u) => choices.has(u.id));
  const ownExits = exitChoices.filter((u) => u.scope !== "shared");
  const grantedExits = exitChoices.filter((u) => u.scope === "shared");
  const exitOptions = (list) =>
    list
      .map((u) => `<option value="${esc(u.id)}" ${u.id === fixed ? "selected" : ""}>${esc(u.name)}</option>`)
      .join("");
  const exitGroup = (list, title) =>
    list.length ? `<optgroup label="${esc(t(title))}">${exitOptions(list)}</optgroup>` : "";
  const fixedField =
    fixed || choices.size
      ? `<div class="client-fixed-fields"><label class="field"><span>${esc(t("pool.fixed"))}</span>
    <select id="c-fixed" data-field="fixed_exit"><option value="">${esc(t("pool.fixed_auto"))}</option>
      ${fixed && !choices.has(fixed) ? `<option value="${esc(fixed)}" selected>${esc(t("pool.fixed_unavailable"))}</option>` : ""}
      ${group ? exitGroup(ownExits, "quality.own_exits") + exitGroup(grantedExits, "sharing.received") : exitOptions(ownExits)}</select>
    ${c.fixed_access_revoked ? `<span class="hint" id="c-fixed-revoked">${esc(t("sharing.fixed_revoked"))}</span>` : ""}</label>
    <label class="field" id="c-fixed-fallback-field" ${fixed ? "" : "hidden"}>
      <span>${esc(t("sharing.fallback_label"))}</span>
      <select id="c-fixed-fallback" data-field="fixed_fallback" aria-describedby="c-fixed-explanation">
        <option value="auto" ${fixedFallback === "auto" ? "selected" : ""}>${esc(t("pool.fixed_failover_auto"))}</option>
        <option value="block" ${fixedFallback === "block" ? "selected" : ""}>${esc(t("pool.fixed_failover_block"))}</option>
      </select>
      <span class="hint" id="c-fixed-explanation">${esc(t("sharing.fallback_" + fixedFallback))}</span>
    </label></div>`
      : "";
  const rateField = (key, id) => {
    const cap = c.default_rates?.[key];
    return `<label class="field"><span>${esc(t("cl." + key))}</span>
      <input type="number" id="${id}" data-field="${key}" min="0" ${cap ? `max="${esc(cap)}"` : ""} step="any"
        inputmode="decimal" placeholder="${esc(cap ? t("acc.rate_default", { n: cap }) : t("cl.no_limit"))}" value="${esc(L[key] || "")}">
      ${cap ? `<span class="hint">${esc(t("acc.rate_max", { n: cap }))}</span>` : ""}</label>`;
  };
  const note = `<label class="field" style="margin-top:14px"><span>${esc(t("cl.note"))}</span><input type="text" id="c-note" maxlength="120" value="${esc(draft.note)}" placeholder="${esc(t("cl.note_ph"))}"></label>`;
  openModal(
    c.name || t("cl.unnamed"),
    `
    <div class="seg seg-wide${group ? " client-tabs-group" : ""}" id="c-view">
      <button type="button" data-v="connect">${esc(t("cl.v_connect"))}</button>
      ${group ? "" : `<button type="button" data-v="route">${esc(t("cl.v_route"))}</button>`}
      <button type="button" data-v="manage">${esc(t("cl.v_manage"))}</button>
      <button type="button" data-v="stats">${esc(t("cl.v_stats"))}</button>
    </div>
    <div id="c-pane-connect" class="c-pane">
      <div class="client-connection-meta small">
        <dl>
          ${c.ip ? `<div><dt>${esc(t("cl.col_ip"))}</dt><dd><bdi dir="ltr">${esc(c.ip)}</bdi></dd></div>` : ""}
          <div><dt>${esc(t("cl.key"))}</dt><dd><bdi class="mono" dir="ltr">${esc(pk.slice(0, 10))}…</bdi></dd></div>
        </dl>
        ${c.enabled ? "" : `<span class="err">${esc(t("cl.disabled_tag"))}</span>`}
      </div>
      ${hostSelect("c-host", c.host || "")}<div id="c-cps-box"></div>${c.has_config ? configHostSelect() : ""}<div id="c-conn"></div>
      <div id="c-client-links" data-pk="${esc(pk)}"></div>
    </div>
    <div id="c-pane-route" class="c-pane">
      <label class="field"><span>${esc(t("cl.default_exit"))}</span>
        <select id="c-out">${outOptions(draft.outbound, { inherit: t("out.inherit_now", { exit: exitName(S.routing.default) }) })}</select>
        <span class="hint">${esc(t("cl.default_exit_hint"))}</span>
      </label>
      ${canMoveExit ? `<div class="actions field"><button type="button" class="btn" id="c-move-exit">${esc(t("cl.move_exit"))}</button></div>` : ""}
      <div class="field"><span>${esc(t("cl.rules"))}</span>
        <div class="seg" id="c-mode"><button type="button" data-v="inherit">${esc(t("cl.rules_global"))}</button><button type="button" data-v="custom">${esc(t("cl.rules_own"))}</button></div>
      </div>
      <div id="c-rules"></div>
      ${group ? "" : note}
    </div>
    <div id="c-pane-stats" class="c-pane client-stats">${clientStatsHtml(c)}</div>
    <div id="c-pane-manage" class="c-pane">
      <label class="field"><span>${esc(t("cl.name"))}</span><input type="text" id="c-name" maxlength="60" value="${esc(c.name)}"></label>
      ${fixedField}
      <label class="field"><span>${esc(t("acc.client_dns"))}</span><input type="text" data-field="dns" id="c-dns" dir="ltr" value="${esc((c.dns || []).join(", "))}" placeholder="${esc(t("acc.dns_default"))}"></label>
      ${group ? note : ""}
      <div class="row2">
        <label class="field"><span>${esc(t("cl.expires"))}</span>
          <input type="date" id="c-exp" value="${esc(L.expires ? isoDay(L.expires) : "")}">
          <span class="hint">${esc(t("cl.expires_hint"))}</span></label>
        <div class="field"><span>${esc(t("cl.quota"))}</span>
          <div class="input-btn"><input type="number" id="c-quota" min="0" step="any" inputmode="decimal" placeholder="${esc(t("cl.no_limit"))}" value="${L.quota ? +(L.quota / 1024 ** 3).toFixed(3) : ""}">
            <select id="c-period"><option value="month" ${L.period !== "total" ? "selected" : ""}>${esc(t("cl.per_month"))}</option><option value="total" ${L.period === "total" ? "selected" : ""}>${esc(t("cl.in_total"))}</option></select></div>
          <span class="hint">${esc(t("cl.quota_hint", { time: monthResetLocal() }))}</span></div>
      </div>
      <div class="row2">
        ${rateField("rate_down", "c-rd")}
        ${rateField("rate_up", "c-ru")}
      </div>
      <p class="small muted" style="margin:-6px 0 14px">${esc(t(c.default_rates ? "acc.rate_hint" : "cl.rate_hint"))}</p>
      <div class="manage-row">
        <div><b>${esc(t(heldByGroup ? "group_exit.client_paused" : c.enabled ? "cl.disable" : "cl.enable"))}</b><div class="small muted">${esc(t(heldByGroup ? "group_exit.keep_off_hint" : c.enabled ? "cl.disable_hint" : "cl.enable_hint"))}</div></div>
        <button class="btn" id="c-toggle">${esc(t(heldByGroup ? "group_exit.keep_off" : c.enabled ? "cl.disable_btn" : "cl.enable_btn"))}</button>
      </div>
    </div>
  `, // «Удалить клиента» находится у начала строки, как «Удалить правило». На узком экране подпись короче.
    `<button class="btn danger left" id="c-delete" data-icon="delete" aria-label="${esc(t("cl.delete"))}">
      <span class="client-delete-full">${esc(t("cl.delete"))}</span><span class="client-delete-short">${esc(t("btn.delete"))}</span>
    </button><button class="btn" data-close>${esc(t("btn.close"))}</button><button class="btn primary" id="c-save">${esc(t("btn.save"))}</button>`
  );

  const clientTabs = $("#c-view");
  const modalBody = clientTabs.closest(".modal-body");
  modalBody.before(clientTabs);
  const moveExit = $("#c-move-exit");
  if (moveExit) moveExit.onclick = () => openClientExitMove(pk, moveExit);

  const pin = $("#c-fixed");
  const fallback = $("#c-fixed-fallback");
  if (pin) {
    fallback.onchange = () => {
      $("#c-fixed-explanation").textContent = t("sharing.fallback_" + fallback.value);
    };
    pin.onchange = () => {
      $("#c-fixed-fallback-field").hidden = !pin.value;
      fallback.value = pin.value === fixed ? fixedFallback : "auto";
      if ($("#c-fixed-revoked")) $("#c-fixed-revoked").hidden = pin.value !== fixed;
      fallback.onchange();
    };
  }
  const hostSel = $("#c-host");
  if (hostSel)
    hostSel.onchange = async () => {
      hostSel.disabled = true;
      try {
        const r = await api("PUT", "hosts/" + encodeURIComponent(pk), { host: hostSel.value });
        c.host = r.host;
        toast(t("cl.host_saved"));
        loadConnect();
        refresh();
      } catch (e) {
        if (!(e instanceof AuthError)) toast(e.message, true);
        hostSel.value = c.host || "";
      }
      hostSel.disabled = false;
    };
  const drawCps = (box, info) => {
    const cur = c.cps ? c.cps.preset : "server";
    // шаблон сервера — это и есть пункт «по умолчанию»: отдельно его не показываем
    // (кроме клиента, за которым он закреплён раньше, чтобы его выбор было видно)
    const srv = info.server_match;
    const srvLabel = srv ? t("cl.cps_server", { name: cpsName(srv) }) : t("cl.cps_server_custom");
    const presets = info.presets.filter((p) => p.id === cur || p.id !== srv);
    box.innerHTML = `
      <label class="field"><span>${esc(t("cl.cps"))}</span>
        <select id="c-cps"><option value="server" ${cur === "server" ? "selected" : ""}>${esc(srvLabel)}</option>
          ${presets.map((p) => `<option value="${p.id}" ${cur === p.id ? "selected" : ""}>${esc(cpsName(p.id))}</option>`).join("")}
          <option value="custom" ${cur === "custom" ? "selected" : ""}>${esc(t("cps.custom"))}</option></select>
        <span class="hint">${esc(t("cl.cps_hint"))}</span></label>
      <div id="c-cps-custom" hidden></div>`;
    const sel = $("#c-cps", box),
      custom = $("#c-cps-custom", box);
    const save = async (body) => {
      sel.disabled = true;
      try {
        const r = await api("PUT", "cps/" + encodeURIComponent(pk), body);
        c.cps = r.cps;
        toast(t("cl.cps_saved"));
        loadConnect();
        refresh();
      } catch (e) {
        if (!(e instanceof AuthError)) toast(e.message, true);
      }
      sel.disabled = false;
    };
    const showCustom = () => {
      const start =
        c.cps && c.cps.preset === "custom"
          ? c.cps.values
          : c.cps
            ? (info.presets.find((p) => p.id === c.cps.preset) || {}).values || {}
            : info.server;
      custom.hidden = false;
      custom.innerHTML =
        cpsFields("cc", start) +
        `<div class="actions" style="margin:-4px 0 14px"><button class="btn primary" id="c-cps-apply">${esc(t("cl.cps_apply"))}</button></div>`;
      bindCpsSizes("cc");
      $("#c-cps-apply").onclick = () => {
        const values = {};
        CPS_KEYS.forEach((k) => {
          values[k] = $("#cc-" + k).value.trim();
        });
        save({ preset: "custom", values });
      };
    };
    if (cur === "custom") showCustom();
    sel.onchange = () => {
      if (sel.value === "custom") {
        showCustom();
        return;
      }
      custom.hidden = true;
      save({ preset: sel.value });
    };
  };
  let connectRequest = 0;
  let cpsRequest;
  const loadConnect = async () => {
    const box = $("#c-conn");
    if (!c.has_config) {
      box.innerHTML = `<div class="notice">${esc(t("cl.no_config"))}</div>`;
      return;
    }
    const id = ++connectRequest;
    const host = $("#c-config-host")?.value;
    const path = `users/${encodeURIComponent(pk)}/config`;
    const loading = `<p class="client-connect-loading muted" role="status">${esc(t("probe.checking"))}</p>`;
    if (!$(".client-connect-loading", box)) {
      if ($(".client-connect", box)) box.insertAdjacentHTML("beforeend", loading);
      else box.innerHTML = loading;
    }
    box.setAttribute("aria-busy", "true");
    try {
      const [config, cps] = await Promise.allSettled([
        host ? api("POST", path, { host }, STATE_TIMEOUT_MS) : api("GET", path, undefined, STATE_TIMEOUT_MS),
        cpsRequest
      ]);
      if (id !== connectRequest || !box.isConnected) return;
      const cpsBox = $("#c-cps-box");
      if (cps.status === "fulfilled" && cps.value && !cpsBox.firstElementChild) drawCps(cpsBox, cps.value);
      if (config.status === "rejected") throw config.reason;
      const cfg = config.value;
      box.innerHTML = `
        ${cfg.warn_host ? `<div class="notice warn">${esc(t("cl.warn_host"))}</div>` : ""}
        <div class="client-connect">
          <div class="connect-tools">
            <p class="connect-hint small muted">${esc(t("cl.qr_hint"))}</p>
            <div class="connect-transfer actions">
              <button type="button" class="btn primary" id="c-dl" data-icon="download">${esc(t("cl.download"))}</button>
              <button type="button" class="btn" id="c-link" data-icon="link">${esc(t("cl.copy_link"))}</button>
              <button type="button" class="btn" id="c-copy" data-icon="copy">${esc(t("cl.copy_conf"))}</button>
            </div>
          </div>
          <div class="connect-qr"><div class="qr-box">${qrImage(cfg.conf)}</div></div>
          <details class="connect-config small"><summary class="btn">${esc(t("cl.show_conf"))}</summary><pre class="code" dir="ltr">${esc(cfg.conf)}</pre></details>
        </div>`;
      $("#c-dl").onclick = () => download(cfg.filename, cfg.conf);
      $("#c-link").onclick = () => copyText(cfg.link);
      $("#c-copy").onclick = () => copyText(cfg.conf);
    } catch (e) {
      if (id === connectRequest && box.isConnected && !(e instanceof AuthError))
        box.innerHTML = `<p class="err">${esc(e.message)}</p>`;
    } finally {
      if (id === connectRequest) box.removeAttribute("aria-busy");
    }
  };
  if ($("#c-config-host")) $("#c-config-host").onchange = loadConnect;
  const loadSpeed = bindClientSpeed(pk);
  const showView = () => {
    $$("#c-view button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.v === view));
    $$(".c-pane").forEach((el) => (el.hidden = el.id !== "c-pane-" + view));
    modalBody.scrollTop = 0;
    if (view === "connect" && !$("#c-pane-connect").dataset.loaded) {
      $("#c-pane-connect").dataset.loaded = 1;
      if (c.has_config) cpsRequest = api("GET", "cps", undefined, STATE_TIMEOUT_MS);
      loadConnect();
    }
    if (view === "stats") loadSpeed();
  };
  $$("#c-view button").forEach(
    (b) =>
      (b.onclick = () => {
        if (view === b.dataset.v) return;
        view = b.dataset.v;
        showView();
      })
  );
  const diagnostic = $("#c-balance-diagnostic");
  if (diagnostic)
    diagnostic.onclick = async () => {
      diagnostic.disabled = true;
      try {
        const report = await api("GET", "balance-diagnostic/" + encodeURIComponent(pk));
        download("balance-diagnostic.json", JSON.stringify(report, null, 2));
      } catch (e) {
        if (!(e instanceof AuthError)) toast(e.message, true);
      } finally {
        diagnostic.disabled = false;
      }
    };

  // свои правила клиента — то же окно правила, что на «Маршрутизации» (1.23.0); «Готово» кладёт правило в черновик,
  // сохраняется всё кнопкой окна клиента. Списки, созданные в окне правила, — сразу на сервере: окно клиента закрыли
  // без сохранения — они удаляются (если не стоят в другом правиле)
  const newLists = [];
  $("#modal").addEventListener("close", () => dropNewLists(newLists.splice(0)), { once: true });
  const setRules = (next) => draft.rules.splice(0, draft.rules.length, ...next);
  const openOwn = (i) =>
    ruleWindow(i === null ? { lists: [], outbound: "block", enabled: true, comment: "" } : draft.rules[i], {
      title: i === null ? t("rw.new") : t("rw.title"),
      okLabel: t("rw.done"),
      at: i === null ? draft.rules.length : i,
      pk,
      ok: (nr, made) => {
        setRules(withRule(draft.rules, i, nr));
        newLists.push(...made);
        drawMode();
      },
      del:
        i === null
          ? null
          : {
              i,
              fn: () => {
                draft.rules.splice(i, 1);
                drawMode();
              }
            }
    });
  /* трафик клиента по правилам за месяц (1.24.0) — отдельным запросом при открытии окна: в опросе его нет */
  let ruleTr = null,
    ruleAt = {};
  const fillOwn = () => {
    $$("#modal [data-rbal-c]").forEach((el) => {
      // правило с балансировкой (1.24.0): на каком выходе клиент сейчас
      const u = upstreamById(ruleAt[el.dataset.rbalC]);
      el.textContent = u ? t("rbal.now", { exit: u.name }) : "";
    });
    if (!ruleTr) return;
    $$("#modal [data-rtr-c]").forEach((el) => {
      const html = ruleTrafficHtml(ruleTr[el.dataset.rtrC]);
      if (el.innerHTML !== html) el.innerHTML = html;
    });
  };
  if (!group)
    api("GET", "rule-traffic/" + encodeURIComponent(pk))
      .then((r) => {
        ruleAt = r.assign || {};
        if (r.state === "ok") ruleTr = r.rules || {};
        fillOwn();
      })
      .catch(() => {});
  const elseLine = `<div class="small muted rule-else"><span aria-hidden="true">∗</span> ${esc(t("rt.else"))} · <span class="rule-tr" data-rtr-c="_d"></span></div>`;
  const drawMode = () => {
    $$("#c-mode button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.v === draft.rules_mode));
    const box = $("#c-rules");
    if (draft.rules_mode === "inherit") {
      box.innerHTML = S.routing.rules.length
        ? rulesSummary(S.routing.rules, "c") + elseLine
        : `<p class="muted small">${esc(t("cl.no_global"))}</p>`;
      watchRules(box);
    } else {
      box.innerHTML =
        ruleRowsHtml(draft.rules, "c") +
        elseLine +
        `<button class="btn" type="button" id="c-rule-add" style="margin-top:8px">${esc(t("rw.add"))}</button>`;
      bindRuleRows(
        box,
        draft.rules,
        (next) => {
          setRules(next);
          drawMode();
        },
        openOwn
      );
      $("#c-rule-add").onclick = () => openOwn(null);
    }
    fillOwn();
  };
  $$("#c-mode button").forEach(
    (b) =>
      (b.onclick = () => {
        draft.rules_mode = b.dataset.v;
        drawMode();
      })
  );
  if (!group) drawMode();
  showView();

  $("#c-save").onclick = async () => {
    const numberFields = ["c-quota", "c-rd", "c-ru"];
    if (view !== "manage" && numberFields.some((id) => $("#" + id).validity.badInput)) {
      view = "manage";
      showView();
    }
    if (badNumber(numberFields)) return;
    try {
      const exp = $("#c-exp").value ? Math.floor(new Date($("#c-exp").value + "T23:59:59").getTime() / 1000) : null;
      const q = $("#c-quota").value.trim();
      const per = $("#c-period").value;
      const oldQ = L.quota ? String(+(L.quota / 1024 ** 3).toFixed(3)) : "";
      const rates = {};
      for (const [key, id] of [
        ["rate_down", "c-rd"],
        ["rate_up", "c-ru"]
      ]) {
        const field = $("#" + id);
        const value = field.value.trim();
        if (value === String(L[key] || "")) continue;
        if (field.validity.rangeOverflow) {
          const error = { field: key, message: t("err.group_rate_max", { max: field.max }) };
          view = "manage";
          showView();
          toast(error.message, true);
          markField(error, $("#modal"));
          return;
        }
        rates[key] = value || null;
      }
      if (exp !== (L.expires || null) || q !== oldQ || per !== (L.period || "month") || Object.keys(rates).length) {
        const r = await api("PUT", "limits/" + encodeURIComponent(pk), {
          expires: exp,
          quota_gb: q === "" ? null : +q,
          period: per,
          ...rates
        });
        if (r.enabled) toast(t("toast.client_enabled"));
      }
      const name = $("#c-name").value.trim();
      if (name && name !== c.name) await api("PUT", "users/" + encodeURIComponent(pk), { name });
      const dns = $("#c-dns").value.trim();
      if (dns !== (c.dns || []).join(", ")) await api("PUT", "client-dns/" + encodeURIComponent(pk), { dns });
      const note = $("#c-note").value.trim();
      const policy = group
        ? { note }
        : {
            outbound: $("#c-out").value,
            rules_mode: draft.rules_mode,
            rules: draft.rules_mode === "custom" ? draft.rules : [],
            note
          };
      if (pin && pin.value !== fixed) policy.fixed_exit = pin.value || null;
      if (pin?.value && (pin.value !== fixed || fallback.value !== fixedFallback))
        policy.fixed_fallback = fallback.value;
      await api("PUT", "clients/" + encodeURIComponent(pk), policy);
      newLists.length = 0; // сохранены вместе с правилами клиента
      closeModal();
      toast(t("toast.saved_applying"));
      refresh();
    } catch (e) {
      const field = $$("#modal .c-pane [data-field]").find((el) => el.dataset.field.split(" ").includes(e.field));
      const pane = field?.closest(".c-pane");
      if (pane?.hidden) {
        view = pane.id.slice("c-pane-".length);
        showView();
      }
      toast(e.message, true);
      markField(e, document.querySelector("dialog[open]"));
    }
  };
  syncClientLinks(S, c);
  $("#c-toggle").onclick = async () => {
    try {
      const enabled = !c.enabled && !heldByGroup;
      await api("PUT", "users/" + encodeURIComponent(pk), { enabled });
      closeModal();
      toast(t(enabled ? "toast.client_enabled" : "toast.client_disabled"));
      refresh();
    } catch (e) {
      toast(e.message, true);
    }
  };
  $("#c-delete").onclick = async () => {
    if (!confirm(t("cl.delete_confirm", { name: c.name || c.ip }))) return;
    try {
      await api("DELETE", "users/" + encodeURIComponent(pk));
      closeModal();
      toast(t("toast.client_deleted"));
      refresh();
    } catch (e) {
      toast(e.message, true);
    }
  };
}

/* Личная ссылка и приглашение в бота — в «Подключении», под QR и кнопками (1.22.0). Обе — по одному ключу:
   есть с создания клиента, «Обновить» меняет обе сразу (прежние перестают работать); у клиентов до 1.22.0 без
   ссылки — «Создать». */
function syncClientLinks(state, client) {
  const el = $("#c-client-links");
  if (!el) return;
  const c = client || state.clients.find((row) => row.public_key === el.dataset.pk);
  const web = !!c && state.panel?.access !== "ssh";
  const invites = !!c && state.bot_invites;
  const html = web || invites ? clientLinks(c, web, invites) : "";
  if (el.clientLinksHtml === html) return;
  el.clientLinksHtml = html;
  el.innerHTML = html;
  if (html) bindClientLinks(c, web && invites, invites);
}
function clientLinks(c, web, invites) {
  const row = (title, hint, url, id) => `<div class="manage-row">
      <div style="min-width:0"><b>${esc(title)}</b><div class="small muted">${esc(hint)}</div>
        ${url ? `<div class="mono small share-url" dir="ltr">${esc(url)}</div>` : ""}</div>
      ${url ? `<div class="actions" style="flex:none"><button class="btn" data-icon="link" id="${id}">${esc(t("btn.copy"))}</button></div>` : ""}
    </div>`;
  return `<div class="client-links">
    ${web ? row(t("cl.share"), t("cl.share_hint"), c.share_url, "c-share-copy") : ""}
    ${invites ? row(t("cl.bot_invite"), t("cl.bot_hint"), c.bot_url, "c-bot-copy") : ""}
    <div class="actions"><button class="btn" id="c-links-renew">${esc(
      t(
        c.share_url
          ? web && invites
            ? "cl.links_renew"
            : "cl.link_renew"
          : web && invites
            ? "cl.links_create"
            : web
              ? "cl.share_create"
              : "cl.invite_create"
      )
    )}</button></div>
  </div>`;
}
function bindClientLinks(c, both, invites) {
  const pk = c.public_key;
  const share = $("#c-share-copy"),
    bot = $("#c-bot-copy"),
    renew = $("#c-links-renew");
  if (share) share.onclick = () => copyText(c.share_url);
  if (bot) bot.onclick = () => copyText(c.bot_url);
  if (!renew) return;
  renew.onclick = async () => {
    if (
      c.share_url &&
      !confirm(t(both ? "cl.links_renew_confirm" : invites ? "cl.invite_renew_confirm" : "cl.link_renew_confirm"))
    )
      return;
    renew.disabled = true;
    try {
      await api("POST", (c.share_url ? "shares-renew/" : "shares/") + encodeURIComponent(pk));
      toast(
        t(c.share_url ? (both ? "cl.links_renewed" : "cl.link_renewed") : both ? "cl.links_created" : "cl.link_created")
      );
      await refresh();
      syncClientLinks(S);
    } catch (e) {
      if (!(e instanceof AuthError)) toast(e.message, true);
    } finally {
      renew.disabled = false;
    }
  };
}
