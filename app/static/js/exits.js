// Вкладка «Выходы»: карточки выходов и окно выхода (AmneziaWG и SOCKS5).
"use strict";

function remainingHtml(quota, remaining) {
  if (!quota) return `<span class="muted">${esc(t("pool.unlimited"))}</span>`;
  if (remaining == null) return `<span class="muted">—</span>`;
  const ratio = Math.min(1, Math.max(0, remaining / quota));
  return `<div class="pool-quota"><b>${esc(fmtBytes(remaining))}</b> <span class="small muted">${esc(t("pool.of_total", { total: fmtBytes(quota) }))}</span>
    <div class="meter ${ratio <= 0.1 ? "hot" : ""}" aria-hidden="true"><span style="width:${ratio * 100}%"></span></div></div>`;
}
function poolLoadHtml(u) {
  if (!u.speed) return "—";
  const [up, down] = u.speed;
  const ratio = u.rate_down && u.rate_up ? Math.max((down * 8e-6) / u.rate_down, (up * 8e-6) / u.rate_up) : null;
  const speed = `${transferHtml(fmtMbps(down), null)} <span class="nowrap">${transferHtml(null, fmtMbps(up))} ${esc(t("u.mbps"))}</span>`;
  return ratio == null
    ? speed
    : `<b>${esc(numFmt({ style: "percent", maximumFractionDigits: 1 }).format(ratio))}</b> <span class="small muted">${speed}</span>`;
}
const POOL_STATUS_DOTS = {
  available: "ok",
  attention: "warn",
  slow: "warn",
  lossy: "warn",
  checking: "warn",
  unavailable: "bad"
};
const EXIT_WARNINGS = ["attention", "slow", "lossy"];

function poolDisplayStatus(u) {
  return ["available", "checking"].includes(u.status) && u.probe_warning ? "attention" : u.status;
}

function poolStatusHtml(status) {
  return `<span class="state"><span class="dot ${POOL_STATUS_DOTS[status]}"></span>${esc(t("pool." + status))}</span>`;
}
function statusDotHtml(kind, label, tip, key, opened) {
  const detail = esc(label);
  const expanded = opened?.getAttribute("aria-controls") === tip && opened.dataset.statusKey === key;
  return `<span class="pool-status">
      <button type="button" class="pool-status-dot" data-status-key="${esc(key)}" aria-label="${detail}"
        aria-expanded="${expanded}" aria-controls="${tip}">
        <span class="dot ${kind}" aria-hidden="true"></span>
      </button>
      <span class="pool-status-tip" id="${tip}" role="tooltip">${detail}</span>
    </span>`;
}
function poolExitName(u, tip, opened = null) {
  const display = poolDisplayStatus(u);
  const status = t("pool." + display);
  const detail = u.latency_ms == null ? status : `${status} (${t("probe.ms", { n: u.latency_ms })})`;
  return `<span class="pool-exit-name">${statusDotHtml(POOL_STATUS_DOTS[display], detail, tip, u.name, opened)}
    ${exitNameHtml(u.name, u.scope)}</span>`;
}
function viewPool() {
  const order = Object.keys(POOL_STATUS_DOTS);
  const exits = (S.pool || [])
    .filter((u) => u.scope !== "own")
    .sort(
      (a, b) =>
        order.indexOf(poolDisplayStatus(a)) - order.indexOf(poolDisplayStatus(b)) || a.name.localeCompare(b.name, LANG)
    );
  const active = S.pool_active_clients;
  const activeLabel = esc(t("pool.active_clients"));
  const rows = exits
    .map((u) => {
      const status = poolDisplayStatus(u);
      return `<tr class="${EXIT_WARNINGS.includes(status) ? "exit-probe-warning" : ""}">
    <td>${exitNameHtml(u.name, u.scope)}</td><td data-m="sub">${poolStatusHtml(status)}</td>
    <td data-m="sub"><span class="m-label">${activeLabel} · </span>${u.active_clients == null ? "—" : esc(fmtNum(u.active_clients))}</td>
    <td data-m="sub"><span class="m-label">${esc(t("pool.load"))}: </span>${poolLoadHtml(u)}</td>
    <td data-m="sub"><span class="m-label">${esc(t("ex.rate"))}: </span>${rateHtml(u.rate_down, u.rate_up, false) || "—"}</td></tr>`;
    })
    .join("");
  return `<section class="section">
    <div class="section-head"><h2>${esc(t("pool.title"))}</h2>
      ${active != null && exits.length ? `<p class="small"><b>${esc(t("pool.active_total", { n: active }))}</b></p>` : ""}</div>
    ${rows && S.acct?.state === "off" ? `<div class="notice warn">${esc(t("ex.acct_unavailable"))}</div>` : ""}
    ${
      rows
        ? `<div class="panel"><table class="table responsive pool-table">
      <thead><tr><th>${esc(t("ex.name"))}</th>
        <th>${esc(t("quality.availability"))}</th>
        <th title="${esc(t("pool.active_hint"))}">${activeLabel}</th>
        <th>${esc(t("pool.load"))}</th><th>${esc(t("ex.rate"))}</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`
        : `<div class="panel empty">${esc(t("bal.no_exits"))}</div>`
    }
    ${active != null && rows ? `<p class="small muted">${esc(t("pool.active_hint"))}</p>` : ""}
  </section>`;
}

document.addEventListener("click", (e) => {
  const opened = $(".pool-status-dot[aria-expanded=true]");
  const clicked = e.target.closest?.(".pool-status-dot");
  if (opened) opened.setAttribute("aria-expanded", "false");
  if (clicked && clicked !== opened) clicked.setAttribute("aria-expanded", "true");
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    $(".pool-status-dot[aria-expanded=true]")?.setAttribute("aria-expanded", "false");
  }
});

/* ================================================================ выходы */
function exitTrafficDetails(u, showSpeed = true) {
  const h = u.health || {};
  if (!acctOn())
    return `<div><span>${esc(t("ex.traffic"))}</span><b>${transferHtml(fmtBytes(h.rx), fmtBytes(h.tx))}</b></div>`;
  return `<div><span>${esc(t("ex.month"))}</span><b>${arrows(u.traffic)}</b></div>
    <div><span>${esc(t("ex.all_time"))}</span><b>${arrows(u.traffic, "total")}</b></div>
    ${showSpeed && u.enabled ? `<div><span>${esc(t("ex.speed"))}</span><b>${speedHtml(u, false)}</b></div>` : ""}`;
}
function viewExitPool() {
  return viewExits() + (groupAdmin() ? viewPool() : "");
}

let exitPreview = null;

function exitHourStrip(uid) {
  const cache = exitPreview?.account === S.account.username ? exitPreview : null;
  const intervals = cache?.data?.exits?.[uid];
  if (!intervals)
    return `<span class="exit-hour-message muted">${esc(t(cache?.failed ? "quality.exit_summary_unavailable" : "ls.loading"))}</span>`;

  const { start, until, step } = cache.data;
  const clock = dateFmt({ hour: "2-digit", minute: "2-digit" });
  const at = (seconds) => new Date(seconds * 1000);
  return `<span class="exit-hour-time" aria-hidden="true">${esc(clock.format(at(start)))}</span>
    <div class="exit-hour-cells" role="list" aria-label="${esc(t("quality.timeline_last_hour"))}">
      ${intervals
        .map((slot, index) => {
          const range = clock.formatRange(at(start + index * step), at(Math.min(until, start + (index + 1) * step)));
          const states = qualitySignalStates.slice(1).filter((_, i) => slot.checks?.[i] || slot.aggregated?.[i]);
          const label = [range, ...(states.length ? states : ["quality.no_sample"]).map((key) => t(key))].join(" · ");
          return `<span class="exit-hour-cell" role="listitem" aria-label="${esc(label)}" title="${esc(label)}">${availabilitySegments(slot)}</span>`;
        })
        .join("")}
    </div>
    <span class="exit-hour-time" aria-hidden="true">${esc(clock.format(at(until)))}</span>`;
}

function exitHourPanel(u) {
  return `<div class="exit-hour">
    <div class="exit-hour-strip" data-exit-hour="${esc(u.id)}">${exitHourStrip(u.id)}</div>
    <button type="button" class="btn sm exit-hour-history" data-exit-preview="${esc(u.id)}"
      aria-label="${esc(t("quality.timeline_open_exit", { exit: u.name }))}">
      ${esc(t("quality.exit_summary_history"))}
    </button>
  </div>`;
}

async function fillExitPreviews() {
  const account = S.account.username;
  const exits = $$("[data-exit-hour]")
    .map((slot) => slot.dataset.exitHour)
    .join(",");
  const now = performance.now();
  const previous = exitPreview?.account === account ? exitPreview : null;
  if (previous?.exits === exits && (previous.pending || now - previous.at < 45000)) return;
  const request = { account, exits, at: now, pending: true, data: previous?.data };
  exitPreview = request;
  try {
    request.data = await api("GET", "exit-availability-preview", undefined, STATE_TIMEOUT_MS);
  } catch (e) {
    if (e instanceof AuthError) return;
    request.failed = true;
  } finally {
    request.pending = false;
  }
  if (exitPreview !== request || tab !== "exits" || S?.account?.username !== account) return;
  for (const slot of $$("[data-exit-hour]")) slot.innerHTML = exitHourStrip(slot.dataset.exitHour);
}

function viewExits() {
  const group = groupAdmin();
  const accounting = acctOn();
  const upstreams = group ? [...S.upstreams].sort((a, b) => Number(b.primary) - Number(a.primary)) : S.upstreams;
  const qualityById = new Map((S.exit_quality || []).map((row) => [row.id, row]));
  const cards = upstreams
    .map((u) => {
      const h = u.health || {};
      const issues = u.enabled ? h.probe_issues || [] : [];
      const warning =
        h.healthy &&
        h.group_quality !== "unreachable" &&
        (issues.length > 0 || EXIT_WARNINGS.includes(h.group_quality));
      const groupReady = h.healthy && u.verified && !["checking", "unreachable"].includes(h.group_quality);
      let st = stateBadge(u);
      if (group && u.enabled && h.healthy) {
        if (h.group_quality === "unreachable") st = poolStatusHtml("unavailable");
        else if (!u.verified || h.group_quality === "checking") st = poolStatusHtml("checking");
      } else if (!group && u.enabled && h.healthy && !quotaSwitched(u))
        st = `<span class="state"><span class="dot ok"></span>${esc(u.kind === "socks5" ? t("ex.working_socks", { ms: h.latency_ms ?? "?" }) : t("ex.working", { ago: fmtHandshakeAge(h.handshake_age) }))}</span>`;
      else if (u.enabled && u.kind === "socks5" && h.error && h.state !== "error")
        st += ` <span class="small warn-text">${esc(tm(h.error))}</span>`;
      else if (u.enabled && h.state === "error")
        st = `<span class="state"><span class="dot bad"></span>${esc(tm(h.error) || t("st.error"))}</span>`;
      else if (!group && u.enabled && h.handshake_age)
        st += ` <span class="muted small">${esc(t("ex.last_handshake", { ago: fmtHandshakeAge(h.handshake_age) }))}</span>`;
      if (u.enabled && h.healthy && !quotaSwitched(u)) {
        if (h.group_quality === "unreachable") st = poolStatusHtml("unavailable");
        else if (warning) st = poolStatusHtml(EXIT_WARNINGS.includes(h.group_quality) ? h.group_quality : "attention");
      }
      const quality = qualityById.get(u.id);
      if (group && quality && !quotaSwitched(u) && !u.config_error) {
        st = qualityStateHtml(
          !u.verified && quality.status === "stable" ? { ...quality, status: "checking" } : quality
        );
      }
      const latency = group && u.enabled && h.group_latency_ms != null ? t("probe.ms", { n: h.group_latency_ms }) : "";
      const handshake =
        group && u.enabled && h.handshake_age != null
          ? t("ex.last_handshake", { ago: fmtHandshakeAge(h.handshake_age) })
          : "";
      const caps = rateHtml(u.rate_down, u.rate_up, false);
      const ver = u.kind === "socks5" ? "SOCKS5" : u.version ? `AWG ${u.version}` : u.config_error ? "" : "WireGuard";
      return `
    <div class="${group ? "own-exit" : "panel"} exit ${u.enabled ? (warning ? "exit-probe-warning" : "") : "disabled-exit"}" style="--c:${lineVar(u)}">
      ${group ? "" : '<div class="exit-bar"></div>'}
      <div class="exit-main">
        <div class="exit-head">
          <h3>${exitNameHtml(u.name, group ? "own" : null)}${!group && u.owner ? ` <span class="tag"><bdi>${esc(u.owner)}</bdi></span>` : ""}${u.primary ? ` <span class="tag">${esc(t("acc.primary"))}</span>` : ""}${!group && ver ? ` <span class="tag">${esc(ver)}</span>` : ""}</h3>
          <label class="switch" title="${esc(t(u.enabled ? "ex.turn_off" : "ex.turn_on"))}"><input type="checkbox" data-toggle="${u.id}" ${u.enabled ? "checked" : ""} aria-label="${esc(t("ex.enabled") + sep("phrase") + u.name)}"><span></span></label>
        </div>
        <div class="exit-health">
          <div class="exit-health-status">${st}${latency ? ` <span class="small muted">· ${esc(latency)}</span>` : ""}</div>
          ${group ? exitHourPanel(u) : ""}
          ${issues.length ? `<div class="small warn-text">${esc(qualityIssueText(issues))}</div>` : ""}
          ${group && accounting && u.enabled && u.over_quota ? `<div class="small warn-text">${esc(t("st.quota"))}</div>` : ""}
          ${handshake ? `<div class="exit-health-note small muted">${esc(handshake)}</div>` : ""}
        </div>
        ${!group && u.pool_access ? `<div class="small muted">${esc(t("pool.scope_" + u.pool_access.scope))}</div>` : ""}
        ${!group && u.owner && u.group_preference !== "normal" ? `<div class="small muted">${esc(t("pool.preference"))} · ${esc(t("pool.pref_" + u.group_preference))}</div>` : ""}
        ${u.config_error ? `<p class="err">${esc(tm(u.config_error))}</p>` : ""}
        <div class="kv">
          ${
            group
              ? `
            <div><span>${esc(t("ex.month"))}</span><b>${accounting ? esc(fmtBytes(monthBytes(u))) : "—"}</b></div>
            <div><span>${esc(t("pool.remaining"))}</span>${remainingHtml(u.quota, accounting ? Math.max(0, u.quota - monthBytes(u)) : null)}</div>
            ${caps ? `<div><span>${esc(t("ex.rate"))}</span><b>${caps}</b></div>` : ""}
            ${accounting && u.enabled ? `<div class="exit-load"><span>${esc(t("pool.load"))}</span><div>${groupReady ? poolLoadHtml(u) : "—"}</div></div>` : ""}`
              : `
          <div><span>${esc(t("ex.server"))}</span><b><bdi>${esc(u.endpoint || "—")}</bdi></b></div>
          ${
            u.kind === "socks5"
              ? `<div><span>${esc(t("ex.socks_user"))}</span><b><bdi>${esc(u.socks_user || t("ex.socks_noauth"))}</bdi></b></div>`
              : `<div><span>${esc(t("ex.address"))}</span><b><bdi>${esc(u.address || "—")}</bdi></b></div>`
          }
          ${exitTrafficDetails(u)}
          ${caps ? `<div><span>${esc(t("ex.rate"))}</span><b>${caps}</b></div>` : ""}
          ${balOn() && u.balance ? `<div><span>${esc(t("ex.bal"))}</span><b>${esc(t("ex.bal_clients", { n: u.bal_clients }))}</b></div>` : ""}
          ${u.quota ? `<div><span>${esc(t(u.quota_action === "notify" ? "ex.limit_notify" : "ex.limit"))}</span><b>${exitQuota(u)}</b></div>` : ""}
          ${u.quota && u.quota_action !== "notify" ? `<div><span>${esc(t("ex.quota_action"))}</span><b>${outChip(u.quota_action)}</b></div>` : ""}
          <div><span>${esc(t("ex.on_fail"))}</span><b>${outChip(u.fallback)}</b></div>`
          }
        </div>
        ${u.refs.length ? `<div class="small muted">${esc(t("ex.used_by", { refs: tm(u.refs) }))}</div>` : ""}
        <div class="actions">
          <button class="btn sm" data-icon="probe" data-probe="up:${u.id}">${esc(t("btn.check"))}</button>
          <button class="btn sm" data-icon="edit" data-edit="${u.id}">${esc(t("btn.edit"))}</button>
          ${u.owner && !u.primary ? `<button class="btn sm" data-icon="primary" data-primary="${u.id}" title="${esc(t("acc.primary_hint"))}">${esc(t("acc.make_primary"))}</button>` : ""}
          <button class="btn sm danger" data-icon="delete" data-del="${u.id}" aria-label="${esc(t("btn.delete"))}" title="${esc(t("btn.delete"))}"><span>${esc(t("btn.delete"))}</span></button>
          <span class="probe-res" data-probe-res="up:${u.id}">${probeHtml("up:" + u.id)}</span>
        </div>
      </div>
    </div>`;
    })
    .join("");
  const direct =
    acctOn() && !group
      ? `
    <div class="panel exit" style="--c:var(--direct)">
      <div class="exit-bar"></div>
      <div class="exit-main">
        <div class="exit-head"><h3>${esc(t("out.direct"))}</h3></div>
        <div class="small muted">${esc(t("ex.direct_sub"))}</div>
        <div class="kv">
          <div><span>${esc(t("ex.month"))}</span><b>${arrows(S.direct_traffic)}</b></div>
          <div><span>${esc(t("ex.all_time"))}</span><b>${arrows(S.direct_traffic, "total")}</b></div>
        </div>
      </div>
    </div>`
      : "";
  const off =
    S.acct && S.acct.state === "off"
      ? `<div class="notice warn">${esc(group ? t("ex.acct_unavailable") : t("ex.acct_off", { error: S.acct.error || "?" }))}</div>`
      : "";
  return `
  <section class="section">
    <div class="section-head">
      <div><h2>${esc(t(group ? "quality.own_exits" : "ex.title"))}</h2>${group ? "" : `<p class="muted small">${esc(t("ex.subtitle"))}</p>`}</div>
      <button class="btn primary" id="add-up">${esc(t("ov.add_exit"))}</button>
    </div>
    ${off}${shapingNotice()}
    ${cards ? (group ? `<div class="panel owned-exit-list">${cards}</div>` : cards) : `<div class="panel empty"><p>${esc(t("ex.empty"))}</p><p class="small">${esc(t("ex.empty_hint"))}</p></div>`}
    ${direct}
  </section>`;
}
bind.exits = () => {
  if (groupAdmin() && $("[data-exit-preview]")) {
    fillExitPreviews();
    for (const button of $$("[data-exit-preview]"))
      button.onclick = () => {
        selectedQualityExit = button.dataset.exitPreview;
        qualityTimelinePeriod = "hour";
        goTab("overview");
        $("#quality-timeline-title")?.focus({ preventScroll: true });
        $(".quality-timeline")?.scrollIntoView({ block: "start" });
      };
  }
  const add = () => editUpstream(null);
  $("#add-up").onclick = add;
  $$("[data-edit]").forEach((b) => (b.onclick = () => editUpstream(b.dataset.edit)));
  $$("[data-primary]").forEach(
    (b) =>
      (b.onclick = async () => {
        b.disabled = true;
        try {
          await api("PUT", "upstreams/" + b.dataset.primary, { primary: true });
          await refresh();
        } catch (e) {
          if (!(e instanceof AuthError)) toast(e.message, true);
        } finally {
          b.disabled = false;
        }
      })
  );
  $$("[data-probe]").forEach(
    (b) =>
      (b.onclick = () => {
        const k = b.dataset.probe;
        runProbe(k, () => {
          const el = $(`[data-probe-res="${k}"]`);
          if (el) el.innerHTML = probeHtml(k);
        });
      })
  );
  $$("[data-toggle]").forEach(
    (i) =>
      (i.onchange = async () => {
        const enabled = i.checked;
        i.disabled = true;
        try {
          await api("PUT", "upstreams/" + i.dataset.toggle, { enabled });
          await refresh();
        } catch (err) {
          if (!(err instanceof AuthError)) toast(err.message, true);
          i.checked = !enabled;
        } finally {
          i.disabled = false;
        }
      })
  );
  $$("[data-del]").forEach((b) => (b.onclick = () => deleteUpstream(upstreamById(b.dataset.del))));
};

/** удаление выхода: если он где-то используется — выбрать, что встанет на его место */
async function deleteUpstream(u) {
  let info;
  try {
    info = await api("GET", `upstreams/${u.id}/delete-info`);
  } catch (e) {
    if (!(e instanceof AuthError)) toast(e.message, true);
    return;
  }
  const expected = info.pins.map((c) => c.key);
  if (!info.refs.length && !info.pins.length) {
    if (!confirm(t("ex.delete_confirm", { name: u.name }))) return;
    try {
      await api("DELETE", "upstreams/" + u.id, { expected_pins: expected });
      toast(t("toast.exit_deleted"));
      refresh();
    } catch (err) {
      if (!(err instanceof AuthError)) toast(err.message, true);
    }
    return;
  }
  // по умолчанию — его резервный выход: туда трафик и так ушёл бы, если бы выход перестал работать
  const self = "up:" + u.id;
  const fb =
    u.fallback &&
    u.fallback !== self &&
    (u.fallback === "direct" || u.fallback === "block" || upstreamById(u.fallback.slice(3)))
      ? u.fallback
      : "direct";
  openModal(
    t("ex.delete_title", { name: u.name }),
    `
    ${
      info.refs.length
        ? `<p style="margin-top:0">${esc(t("ex.delete_used"))}</p>
    <ul class="small" style="margin:0 0 12px;padding-inline-start:20px">${info.refs.map((r) => `<li><bdi>${esc(tm(r))}</bdi></li>`).join("")}</ul>
    <label class="field"><span>${esc(t("ex.delete_replace"))}</span>
      <select id="del-repl">${outOptions(fb, { exclude: self })}</select>
      <span class="hint">${esc(t("ex.delete_hint"))}</span></label>`
        : ""
    }
    ${
      info.pins.length
        ? `<p style="margin-top:0">${esc(t("ex.delete_pinned"))}</p>
    <ul class="small" style="margin:0 0 12px;padding-inline-start:20px">${info.pins.map((c) => `<li><bdi>${esc(c.name)}</bdi></li>`).join("")}</ul>
    <label class="field"><span>${esc(t("ex.delete_pin_route"))}</span>
      <select id="del-pin" data-field="fixed_exit" required><option value="">—</option>
        <option value="auto">${esc(t("ex.delete_unpin"))}</option>
        ${info.pin_choices.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("")}</select>
    </label>`
        : ""
    }`,
    `<button class="btn" data-close>${esc(t("btn.cancel"))}</button><button class="btn danger" id="del-go">${esc(t("btn.delete"))}</button>`
  );
  $("#del-go").onclick = async () => {
    const pin = $("#del-pin"),
      replacement = $("#del-repl"),
      button = $("#del-go");
    if (pin && !pin.reportValidity()) return;
    const body = { expected_pins: expected };
    if (pin) body.replace_fixed = pin.value === "auto" ? null : pin.value;
    if (replacement) body.replace = replacement.value;
    button.disabled = true;
    try {
      await api("DELETE", "upstreams/" + u.id, body);
      closeModal();
      toast(t("toast.exit_deleted"));
      refresh();
    } catch (err) {
      if (!(err instanceof AuthError)) {
        toast(err.message, true);
        markField(err, $("#modal"));
      }
    } finally {
      button.disabled = false;
    }
  };
}

/* Строка SOCKS5 ⇄ отдельные поля (как awgconf.parse_socks: socks5://логин:пароль@адрес:порт,
   socks5h://, socks://, логин:пароль@адрес:порт, адрес:порт:логин:пароль) */
function socksParse(text) {
  const s = text.trim();
  let m;
  const dec = (x) => {
    try {
      return decodeURIComponent(x);
    } catch (e) {
      return x;
    }
  };
  if (!/^socks(5h?)?:\/\//i.test(s) && (m = s.match(/^([^\s:@\/\[\]]+):(\d{1,5}):([^:]*):(.*)$/)))
    return { host: m[1], port: m[2], user: m[3], pass: m[4] };
  let rest = s.replace(/^socks(5h?)?:\/\//i, "").replace(/\/$/, ""),
    user = "",
    pass = "";
  const at = rest.lastIndexOf("@");
  if (at >= 0) {
    const up = rest.slice(0, at),
      i = up.indexOf(":");
    user = dec(i < 0 ? up : up.slice(0, i));
    pass = i < 0 ? "" : dec(up.slice(i + 1));
    rest = rest.slice(at + 1);
  }
  m = rest.match(/^\[([0-9a-fA-F:.]+)\](?::(\d*))?$/) || rest.match(/^([^\s:\/\[\]@]*)(?::(\d*))?$/);
  return m ? { host: m[1], port: m[2] || "", user, pass } : null;
}
function socksBuild(f) {
  if (!f.host && !f.port && !f.user && !f.pass) return "";
  const q = encodeURIComponent,
    h = f.host.includes(":") ? `[${f.host}]` : f.host;
  return (
    "socks5://" +
    (f.user || f.pass ? q(f.user) + (f.pass ? ":" + q(f.pass) : "") + "@" : "") +
    h +
    (f.port ? ":" + f.port : "")
  );
}

function poolAccessFields(u) {
  const access = u?.pool_access;
  const picked = new Set(access?.clients || []);
  return `<label class="field"><span>${esc(t("pool.access"))}</span>
    <select id="u-pool-scope" data-field="pool_access">${["shared", "owner", "selected"]
      .map(
        (scope) =>
          `<option value="${scope}" ${scope === (access?.scope || "shared") ? "selected" : ""}>${esc(t("pool.scope_" + scope))}</option>`
      )
      .join("")}</select></label>
    <details id="u-pool-clients" ${access ? "open" : "hidden"}><summary>${esc(t("pool.scope_selected"))}</summary>
      <div class="check-cols pool-client-list">${S.clients
        .map(
          (c) => `<label class="check">
        <input type="checkbox" value="${esc(c.public_key)}" ${picked.has(c.public_key) ? "checked" : ""}>
        <span><bdi>${esc(c.name || c.ip || c.public_key.slice(0, 10))}</bdi> <span class="muted small"><bdi>${esc(c.owner || c.ip || "")}</bdi></span></span></label>`
        )
        .join("")}</div>
    </details>`;
}
const looksSocks = (s) =>
  /^socks(5h?)?:\/\//i.test(s.trim()) ||
  (!!s.trim() && !/[\[\]=\n]/.test(s.trim()) && !/^vpn:\/\//i.test(s.trim()) && !!socksParse(s));

async function editUpstream(id) {
  const groupAdminEditing = groupAdmin();
  const u = id ? upstreamById(id) : null;
  const groupCapacity = groupAdminEditing || !!u?.owner;
  const capacityAttrs = groupCapacity ? "required" : `placeholder="${esc(t("cl.no_limit"))}"`;
  const out = u ? "up:" + u.id : null;
  let conf = "",
    ownText = "";
  if (u) {
    try {
      conf = (await api("GET", `upstreams/${id}/config`)).config;
    } catch (e) {
      toast(e.message, true);
      return;
    }
    if (u.own_list && listObj(u.own_list)) {
      try {
        ownText = (await api("GET", "lists/" + u.own_list)).source || "";
      } catch (e) {
        /* пусто */
      }
    }
  }
  let kind = u ? (u.kind === "socks5" ? "socks5" : "awg") : "awg";
  const buf = { awg: kind === "awg" ? conf : "", socks5: kind === "socks5" ? conf : "" };
  // что сейчас ведёт на этот выход в общих правилах
  const routed = new Set(
    out ? S.routing.rules.filter((r) => r.outbound === out && r.enabled !== false).flatMap((r) => r.lists) : []
  );
  const dlists = S.lists.filter((l) => l.kind === "domains" && l.id !== (u && u.own_list));
  const nlists = S.lists.filter((l) => l.kind !== "domains");
  const box = (l) =>
    `<label class="check"><input type="checkbox" data-rl="${esc(l.id)}" ${routed.has(l.id) ? "checked" : ""}><span><bdi>${esc(listName(l.id))}</bdi></span></label>`;
  const group = (title, ls) =>
    ls.length
      ? `<div class="field"><span>${esc(title)}</span><div class="check-cols">${ls.map(box).join("")}</div></div>`
      : "";
  openModal(
    u ? t("ex.modal_title", { name: u.name }) : t("ex.new"),
    `
    <div class="field"><span>${esc(t("ex.kind"))}</span>
      <div class="seg" id="u-kind"><button type="button" data-v="awg">AmneziaWG</button><button type="button" data-v="socks5">SOCKS5</button></div>
      ${u ? `<span class="hint">${esc(t("ex.kind_locked"))}</span>` : ""}</div>
    <label class="field"><span>${esc(t("ex.name"))}</span><input type="text" data-field="name" id="u-name" maxlength="40" value="${esc(u ? u.name : "")}" placeholder="${esc(t("ex.name_ph"))}"></label>
    <div id="u-sf">
      <div class="row2 row2-port">
        <label class="field"><span>${esc(t("ex.socks_host"))}</span><input type="text" data-field="config" id="u-sh" dir="ltr" spellcheck="false" autocomplete="off" placeholder="203.0.113.20"></label>
        <label class="field"><span>${esc(t("ex.socks_port"))}</span><input type="text" data-field="config" id="u-sp" dir="ltr" inputmode="numeric" maxlength="5" autocomplete="off" placeholder="1080"></label>
      </div>
      <div class="row2">
        <label class="field"><span>${esc(t("ex.socks_user"))}</span><input type="text" data-field="config" id="u-su" dir="ltr" spellcheck="false" autocomplete="off" placeholder="${esc(t("ex.socks_opt"))}"></label>
        <label class="field"><span>${esc(t("ex.socks_pass"))}</span><input type="password" data-field="config" id="u-sw" dir="ltr" autocomplete="new-password" placeholder="${esc(t("ex.socks_opt"))}"></label>
      </div>
      <div class="field"><label class="check"><input type="checkbox" data-field="quic" id="u-quic" ${u && u.quic === true && u.kind === "socks5" ? "checked" : ""}><span>${esc(t("ex.socks_quic"))}</span></label>
        <span class="hint">${esc(t("ex.socks_quic_hint"))}</span></div>
    </div>
    <label class="field"><span id="u-conf-l"></span>
      <textarea data-field="config" id="u-conf" dir="ltr" spellcheck="false"></textarea>
      <span class="hint" id="u-conf-h"></span>
    </label>
    <div class="field" id="u-filef"><input type="file" id="u-file" accept=".conf,.txt,.vpn" aria-label="${esc(t("ex.file"))}"></div>
    <fieldset class="subbox" id="u-route" ${groupAdminEditing ? "hidden" : ""}>
      <legend>${esc(t("ex.route_title"))}</legend>
      <p class="small muted" style="margin-top:0">${esc(t("ex.route_hint"))}</p>
      <label class="field"><span>${esc(t("ex.route_sites"))}</span>
        <textarea data-field="routing" id="u-doms" class="short" dir="ltr" spellcheck="false" placeholder="${esc(t("ex.route_sites_ph"))}">${esc(ownText)}</textarea>
        <span class="hint">${esc(t("ex.route_sites_hint"))}</span></label>
      ${group(t("ex.route_dlists"), dlists)}
      ${group(t("ex.route_nlists"), nlists)}
      <label class="check"><input type="checkbox" id="u-rdef" ${out && S.routing.default === out ? "checked" : ""}><span>${esc(t("ex.route_default"))}</span></label>
    </fieldset>
    <label class="field" ${groupAdminEditing ? "hidden" : ""}><span>${esc(t("ex.fallback"))}</span>
      <select data-field="fallback" id="u-fb">${outOptions(u ? u.fallback : "block", { exclude: out })}</select>
      <span class="hint">${esc(t("ex.fallback_hint"))}</span>
    </label>
    <div class="row2">
      <label class="field"><span>${esc(t("ex.quota"))}</span>
        <input type="number" data-field="quota_gb" id="u-quota" min="0" step="any" inputmode="decimal" placeholder="${esc(t("pool.unlimited"))}" value="${u && u.quota ? +(u.quota / 1024 ** 3).toFixed(3) : ""}"></label>
      <label class="field" ${groupAdminEditing || u?.owner ? "hidden" : ""}><span>${esc(t("ex.quota_action"))}</span>
        <select data-field="quota_action" id="u-qa">${quotaOptions(u)}</select></label>
    </div>
    <p class="small muted" style="margin:-6px 0 14px">${esc(t("ex.quota_hint", { time: monthResetLocal() }))}</p>
    <div class="row2">
      <label class="field"><span>${esc(t("ex.rate_down"))}</span>
        <input type="number" data-field="rate_down" id="u-rd" min="0" step="any" inputmode="decimal" ${capacityAttrs} value="${u && u.rate_down ? u.rate_down : ""}"></label>
      <label class="field"><span>${esc(t("ex.rate_up"))}</span>
        <input type="number" data-field="rate_up" id="u-ru" min="0" step="any" inputmode="decimal" ${capacityAttrs} value="${u && u.rate_up ? u.rate_up : ""}"></label>
    </div>
    <p class="small muted" style="margin:-6px 0 14px">${esc(t(groupCapacity ? "acc.capacity_hint" : "ex.rate_hint"))}</p>
    ${groupAdminEditing ? "" : poolAccessFields(u)}
    ${
      groupAdminEditing || u?.owner
        ? `<label class="field"><span>${esc(t("pool.preference"))}</span>
      <select id="u-group-pref" data-field="group_preference">${["normal", "preferred", "standby"]
        .map(
          (option) =>
            `<option value="${option}" ${option === (u?.group_preference || "normal") ? "selected" : ""}>${esc(t("pool.pref_" + option))}</option>`
        )
        .join("")}</select>
      <span class="hint">${esc(t("pool.preference_hint"))}</span></label>`
        : ""
    }
    ${
      groupAdminEditing && u
        ? `<details id="u-traffic"><summary>${esc(t("ex.traffic"))}</summary>
      <div class="kv">${exitTrafficDetails(u, false)}</div></details>`
        : ""
    }
  `,
    `<button class="btn" data-close>${esc(t("btn.cancel"))}</button><button class="btn primary" id="u-save">${esc(t(u ? "btn.save" : "btn.add"))}</button>`,
    !groupAdminEditing && u && u.iface
  );
  const F = { host: $("#u-sh"), port: $("#u-sp"), user: $("#u-su"), pass: $("#u-sw") };
  const ta = $("#u-conf");
  let routeTouched = false,
    rdefTouched = false;
  // новый выход AWG становится основным, если основного ещё нет и в нём не вписаны свои сайты: вписали сайты — выход для
  // них, а не для всего трафика (решение владельца 2026-11-21)
  const rdefAuto = () => kind !== "socks5" && S.routing.default === "direct" && !$("#u-doms").value.trim();
  const toFields = () => {
    const f = socksParse(ta.value);
    if (f) for (const k in F) F[k].value = f[k];
  };
  const draw = () => {
    const socks = kind === "socks5";
    $$("#u-kind button").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.v === kind);
      b.disabled = !!u && b.dataset.v !== kind; // тип существующего выхода не меняется
    });
    $("#u-sf").hidden = !socks;
    $("#u-filef").hidden = socks;
    // новый выход AWG, пока ничего не выбрано, становится основным, если основного ещё нет (как раньше)
    if (!u && !routeTouched) $("#u-rdef").checked = rdefAuto();
    $("#u-conf-l").textContent = t(socks ? "ex.socks_line" : "ex.config");
    $("#u-conf-h").textContent = socks ? t("ex.socks_line_hint") : t("ex.config_hint");
    ta.placeholder = socks ? "socks5://login:password@203.0.113.20:1080" : t("ex.config_ph");
    ta.classList.toggle("short", socks);
    ta.value = buf[kind];
    if (socks) toFields();
  };
  $$("#u-kind button").forEach(
    (b) =>
      (b.onclick = () => {
        if (b.disabled || b.dataset.v === kind) return;
        buf[kind] = ta.value;
        kind = b.dataset.v;
        draw();
      })
  );
  Object.values(F).forEach(
    (el) =>
      (el.oninput = () => {
        if (el === F.port) el.value = el.value.replace(/\D/g, "");
        ta.value = buf.socks5 = socksBuild({
          host: F.host.value.trim(),
          port: F.port.value.trim(),
          user: F.user.value,
          pass: F.pass.value
        });
      })
  );
  ta.oninput = () => {
    if (kind === "socks5") {
      buf.socks5 = ta.value;
      toFields();
      return;
    }
    buf.awg = ta.value;
    if (!u && looksSocks(ta.value)) {
      buf.socks5 = ta.value.trim();
      buf.awg = "";
      kind = "socks5";
      draw();
    } // вставили прокси — сразу SOCKS5
  };
  $$("#u-route input, #u-route textarea").forEach((el) => el.addEventListener("input", () => (routeTouched = true)));
  $("#u-rdef").addEventListener("change", () => {
    rdefTouched = true;
  });
  $("#u-doms").addEventListener("input", () => {
    if (!u && !rdefTouched) $("#u-rdef").checked = rdefAuto();
  });
  $("#u-file").onchange = async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    ta.value = buf.awg = (await f.text()).trim();
    if (!$("#u-name").value) $("#u-name").value = f.name.replace(/\.(conf|txt|vpn)$/i, "").slice(0, 40);
  };
  const scope = $("#u-pool-scope");
  if (scope)
    scope.onchange = () => {
      const list = $("#u-pool-clients");
      list.hidden = scope.value === "shared";
      list.open = !list.hidden;
    };
  draw();
  $("#u-save").onclick = async () => {
    if (badNumber(["u-quota", "u-rd", "u-ru"])) return;
    const body = {
      name: $("#u-name").value.trim(),
      quota_gb: $("#u-quota").value.trim(),
      rate_down: $("#u-rd").value.trim() || null,
      rate_up: $("#u-ru").value.trim() || null
    };
    if (!groupAdminEditing) body.fallback = $("#u-fb").value;
    if (!groupAdminEditing && !u?.owner) body.quota_action = $("#u-qa").value;
    const preference = $("#u-group-pref");
    if (preference) body.group_preference = preference.value;
    if (scope)
      body.pool_access =
        scope.value === "shared"
          ? null
          : {
              scope: scope.value,
              clients: $$("#u-pool-clients input:checked").map((i) => i.value)
            };
    const c = ta.value.trim();
    if (!u || c !== conf.trim()) body.config = c;
    if (kind === "socks5") body.quic = $("#u-quic").checked;
    if (!groupAdminEditing && (routeTouched || !u)) {
      const picked = $$("#u-route [data-rl]")
        .filter((x) => x.checked)
        .map((x) => x.dataset.rl);
      body.routing = {
        domains: $("#u-doms").value.trim(),
        default: $("#u-rdef").checked,
        domain_lists: picked.filter((x) => dlists.some((l) => l.id === x)),
        net_lists: picked.filter((x) => nlists.some((l) => l.id === x))
      };
      if (!u && !body.routing.domains && !picked.length && !body.routing.default) delete body.routing;
    }
    const btn = $("#u-save");
    btn.disabled = true;
    try {
      if (u) await api("PUT", "upstreams/" + u.id, body);
      else await api("POST", "upstreams", body);
      closeModal();
      toast(t(u ? "toast.exit_saved" : "toast.exit_added"));
      refresh();
    } catch (e) {
      toast(e.message, true);
      markField(e, $("#modal"));
    }
    btn.disabled = false;
  };
}
