// Вкладка «Обзор».
"use strict";

const speedCharts = new WeakMap();
const speedPlotInset = 4;
const speedChartResize = new ResizeObserver((entries) => {
  for (const { target } of entries) {
    if (!target.isConnected) {
      speedChartResize.unobserve(target);
      continue;
    }
    const chart = speedCharts.get(target);
    if (chart) renderSpeedPlot(chart);
  }
});

function speedLegendHtml() {
  return `<div class="speed-legend small muted">
    <span><b class="transfer-down" aria-hidden="true">↓</b> ${esc(t("speed.download"))}</span>
    <span><b class="transfer-up" aria-hidden="true">↑</b> ${esc(t("speed.upload"))}</span>
  </div>`;
}

function renderSpeedPlot(chart) {
  const { canvas, tooltip, data, selected } = chart;
  const { start, end, points, maxGap, formatPoint } = data;
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  const context = canvas.getContext("2d");
  if (!context) return;
  const pixelWidth = Math.round(width * ratio),
    pixelHeight = Math.round(height * ratio);
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  context.lineWidth = 1;
  context.setLineDash([]);
  const inset = speedPlotInset,
    bottom = height - inset;
  const x = (ts) => inset + ((ts - start) / (end - start)) * (width - 2 * inset);
  const y = (speed) => bottom - (speed / chart.max) * (height - 2 * inset);
  const colors = getComputedStyle(canvas);
  context.strokeStyle = colors.getPropertyValue("--rule-strong");
  context.beginPath();
  for (const speed of [0, chart.max / 2, chart.max]) {
    context.moveTo(inset, y(speed));
    context.lineTo(width - inset, y(speed));
  }
  context.stroke();

  const segments = [];
  for (const point of points) {
    const tail = segments.at(-1)?.at(-1);
    if (!tail || point[0] - tail[0] > maxGap) segments.push([]);
    segments.at(-1).push(point);
  }
  const series = [colors.getPropertyValue("--l1"), colors.getPropertyValue("--l2")];
  series.forEach((color, i) => {
    context.strokeStyle = context.fillStyle = color;
    context.lineWidth = 1.5;
    for (const segment of segments) {
      const first = segment[0],
        last = segment.at(-1);
      context.beginPath();
      if (segment.length === 1) {
        context.arc(x(first[0]), y(first[i + 1]), 2.5, 0, 2 * Math.PI);
        context.fill();
        continue;
      }
      context.moveTo(x(first[0]), y(first[i + 1]));
      for (const p of segment.slice(1)) context.lineTo(x(p[0]), y(p[i + 1]));
      context.stroke();
      context.lineTo(x(last[0]), bottom);
      context.lineTo(x(first[0]), bottom);
      context.globalAlpha = 0.15;
      context.fill();
      context.globalAlpha = 1;
    }
  });

  const point = points.find(([ts]) => ts === selected);
  tooltip.hidden = !point;
  if (!point) return;
  const px = x(point[0]);
  context.strokeStyle = colors.getPropertyValue("--muted");
  context.lineWidth = 1;
  context.setLineDash([3, 3]);
  context.beginPath();
  context.moveTo(px, inset);
  context.lineTo(px, bottom);
  context.stroke();
  series.forEach((color, i) => {
    context.fillStyle = color;
    context.beginPath();
    context.arc(px, y(point[i + 1]), 4, 0, 2 * Math.PI);
    context.fill();
  });
  const label = `<span>${esc(formatPoint(point[0]))}</span><b>${clientSpeedHtml(point.slice(1))}</b>`;
  if (tooltip.innerHTML !== label) tooltip.innerHTML = label;
  const right = px + 10;
  const left = right + tooltip.offsetWidth <= width ? right : px - tooltip.offsetWidth - 10;
  tooltip.style.left = `${Math.max(inset, left)}px`;
}

function drawSpeedChart(container, data) {
  if (!data?.points.length) {
    speedChartResize.unobserve(container);
    speedCharts.delete(container);
    container.innerHTML = `<div class="speed-empty muted">${esc(t(data?.empty || "speed.empty"))}</div>`;
    return;
  }
  let chart = speedCharts.get(container);
  if (!chart) {
    container.innerHTML = `
      <div class="speed-scale muted small" aria-hidden="true"></div>
      <div class="speed-plot" dir="ltr">
        <canvas id="${esc(container.id)}-plot" tabindex="0"></canvas>
        <div class="speed-tooltip" role="status" hidden></div>
      </div>
      <div class="speed-times muted small" dir="ltr" aria-hidden="true"></div>`;
    const canvas = $("canvas", container);
    chart = { canvas, tooltip: $(".speed-tooltip", container), selected: null };
    speedCharts.set(container, chart);
    speedChartResize.observe(container);
    const select = (ts) => {
      if (ts === chart.selected) return;
      chart.selected = ts;
      renderSpeedPlot(chart);
    };
    const pointer = (event) => {
      const { start, end, points, maxGap } = chart.data;
      const { left, width } = canvas.getBoundingClientRect();
      const time = start + ((event.clientX - left - speedPlotInset) / (width - 2 * speedPlotInset)) * (end - start);
      const closest = points.reduce(
        (best, [ts]) => (Math.abs(ts - time) < Math.abs(best - time) ? ts : best),
        points[0][0]
      );
      select(Math.abs(closest - time) <= maxGap / 2 ? closest : null);
    };
    canvas.onpointermove = (event) => {
      if (event.pointerType !== "touch") pointer(event);
    };
    canvas.onpointerdown = pointer;
    canvas.onpointerleave = (event) => {
      if (event.pointerType !== "touch") select(null);
    };
    canvas.onblur = () => select(null);
    canvas.onkeydown = (event) => {
      if (event.key === "Escape" && chart.selected !== null) {
        event.preventDefault();
        select(null);
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const { points } = chart.data;
        const index = points.findIndex(([ts]) => ts === chart.selected);
        const next =
          index < 0
            ? points.length - 1
            : Math.max(0, Math.min(points.length - 1, index + (event.key === "ArrowLeft" ? -1 : 1)));
        select(points[next][0]);
      }
    };
  }
  if (chart.data?.label !== data.label) chart.selected = null;
  chart.data = data;
  chart.max = Math.max(data.minScale ?? 125000, ...data.points.flatMap(([, down, up]) => [down, up]));
  chart.canvas.setAttribute("aria-label", data.label);
  $(".speed-scale", container).textContent = `${fmtMbps(chart.max)} ${t("u.mbps")}`;
  $(".speed-times", container).innerHTML = (data.ticks || [data.start, data.end])
    .map((ts) => `<span>${esc(data.formatTick(ts))}</span>`)
    .join("");
  renderSpeedPlot(chart);
}

window.addEventListener("awgr-theme", () => {
  for (const container of $$("[data-speed-plot]")) {
    const chart = speedCharts.get(container);
    if (chart) renderSpeedPlot(chart);
  }
});

function fillSpeedChart() {
  const container = $("#client-speed-chart");
  if (!container) return;
  const chart = S.speed_chart;
  if (!chart?.points.length) {
    $("#client-speed-reading").hidden = true;
    drawSpeedChart(container);
    return;
  }
  const { end, window: span, step, points } = chart;
  const time = (ts, seconds = false) =>
    dateFmt({ hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) }).format(
      new Date(ts * 1000)
    );
  const [stamp, ...latest] = points.at(-1);
  const reading = $("#client-speed-reading");
  reading.hidden = false;
  const summary = `<span class="muted small">${esc(t("speed.latest", { time: time(stamp) }))}</span><b>${clientSpeedHtml(latest)}</b>`;
  if (reading.innerHTML !== summary) reading.innerHTML = summary;
  drawSpeedChart(container, {
    start: end - span,
    end,
    points,
    maxGap: 2 * step,
    formatTick: time,
    formatPoint: (ts) => time(ts, true),
    label: t("speed.recent")
  });
}

function speedOverview() {
  const group = groupAdmin();
  const ranked = S.clients
    .filter((c) => c.traffic?.speed_peak)
    .sort((a, b) => Math.max(...b.traffic.speed_peak) - Math.max(...a.traffic.speed_peak))
    .slice(0, group ? 5 : 8);
  return `
  <section class="section speed-overview">
    <div class="section-head"><h2>${esc(t("speed.title"))}</h2><button class="btn sm" data-goto="clients">${esc(t("tab.clients"))}</button></div>
    <div class="speed-layout">
      <div class="panel panel-pad">
        <div class="speed-head"><h3>${esc(t("speed.recent"))}</h3>
          ${speedLegendHtml()}</div>
        <div class="speed-reading" id="client-speed-reading" hidden></div>
        <div id="client-speed-chart" data-speed-plot></div>
      </div>
      <div class="panel panel-pad">
        <h3>${esc(t("speed.month_peak"))}</h3>
        ${
          ranked.length
            ? `<ul class="speed-ranked">${ranked
                .map(
                  (c) => `<li>
          <button type="button" class="btn ghost sm" id="speed-client-${esc(c.public_key)}" data-speed-client="${esc(c.public_key)}">
            <bdi>${esc(c.name || c.ip || t("cl.unnamed"))}</bdi>
            ${!group && c.owner ? `<span class="muted"><bdi>${esc(c.owner)}</bdi></span>` : ""}</button>
          <span>${clientSpeedHtml(c.traffic.speed_peak)}</span></li>`
                )
                .join("")}</ul>`
            : `<div class="speed-empty muted">${esc(t("speed.no_peaks"))}</div>`
        }
      </div>
    </div>
  </section>`;
}

let balanceExportDays = 7;

function ownedExitUsage() {
  const usage = S.balance_activity?.owned_exit_clients;
  if (!S.upstreams.length || !usage) return "";
  const count = (value) => (value == null ? "—" : esc(fmtNum(value)));
  return `<section class="section panel panel-pad exit-usage" aria-labelledby="exit-usage-title">
    <div><h2 id="exit-usage-title">${esc(t("gj.owned_usage"))}</h2>
      <p class="muted small">${esc(t(usage.own == null ? "gj.owned_usage_unavailable" : "gj.owned_usage_hint"))}</p></div>
    <dl>
      <div><dt class="muted small">${esc(t("gj.owned_usage_own"))}</dt><dd>${count(usage.own)}</dd></div>
      <div><dt class="muted small">${esc(t("gj.owned_usage_guest"))}</dt><dd>${count(usage.guests)}</dd></div>
    </dl>
  </section>`;
}

function balanceActivityOverview() {
  const data = S.balance_activity;
  if (!data) return "";
  const number = (value) => (value == null ? "—" : esc(fmtNum(value)));
  const opened = $(".pool-status-dot[aria-expanded=true]");
  const rows = data.exits
    .map(
      (u, index) => `<tr>
    <td>${poolExitName(u, "overview-exit-" + index, opened)}
      ${u.owner ? ` <span class="muted small"><bdi>${esc(u.owner)}</bdi></span>` : ""}</td>
    <td data-m="sub" class="balance-load"><span class="m-label">${esc(t("gj.channel_load"))} </span>${poolLoadHtml(u)}</td>
    <td data-m="sub" class="balance-count"><span class="m-label">${esc(t("gj.own"))} </span>${number(u.own)}</td>
    <td data-m="sub" class="balance-count"><span class="m-label">${esc(t("gj.foreign_groups"))} </span>${number(u.guests)}</td>
    <td data-m="sub" class="balance-count balance-guest-today"><span class="m-label">${esc(t("gj.guest_today_exit"))} </span>${number(u.guest_today)}</td>
  </tr>`
    )
    .join("");
  return `<section class="section">
    <div class="section-head"><h2>${esc(t("gj.exit_activity"))}</h2>
      <button class="btn sm" data-goto="exits">${esc(t("tab.exits"))}</button></div>
    ${
      rows
        ? `<div class="panel"><table class="table responsive pool-table balance-exits">
      <thead><tr><th>${esc(t("ex.name"))}</th><th>${esc(t("gj.channel_load"))}</th>
        <th>${esc(t("gj.own"))}</th><th>${esc(t("gj.foreign_groups"))}</th>
        <th title="${esc(t("gj.today_hint"))}">${esc(t("gj.guest_today_exit"))}</th></tr></thead>
      <tbody>${rows}</tbody></table></div><p class="small muted">${esc(t("gj.exit_hint"))}</p>`
        : `<div class="panel empty">${esc(t("bal.no_exits"))}</div>`
    }
  </section>`;
}

function balanceJournalOverview() {
  const group = groupAdmin();
  const recent = (S.balance_activity?.recent || []).slice(0, 4);
  return `<section class="section">
    <div class="section-head"><h2>${esc(t(group ? "gj.my_journal" : "gj.journal"))}</h2>
      <div class="actions balance-export">
        <button type="button" id="balance-show-history" class="btn sm">${esc(t("gj.history"))}</button>
        ${
          group
            ? ""
            : `
        <select id="balance-export-days" aria-label="${esc(t("gj.period"))}">
          ${[1, 7, 30].map((days) => `<option value="${days}" ${days === balanceExportDays ? "selected" : ""}>${esc(t("gj.days_" + days))}</option>`).join("")}
        </select>
        ${["jsonl", "csv"]
          .map(
            (kind) => `<a class="btn sm" data-balance-format="${kind}" download="balance-journal.${kind}"
          href="api/balance-journal/${kind}/${balanceExportDays}">${esc(t("gj.download", { format: kind.toUpperCase() }))}</a>`
          )
          .join("")}`
        }
      </div>
    </div>
    ${balanceJournalTable(recent)}
  </section>`;
}

function balanceJournalTable(rows, showDate = false) {
  const group = groupAdmin();
  const date = showDate ? dateFmt({ day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : null;
  const exit = (id, name, scope) =>
    exitNameHtml(id ? name || (group ? t("gj.other_exit") : id) : t("gj.no_route"), scope);
  const client = (e) => {
    if (!group)
      return `<bdi>${esc(e.client_name)}</bdi> <span class="muted small"><bdi>${esc(e.group || "")}</bdi></span>`;
    if (!e.client) return `<span class="muted">${esc(t("gj.guest_client"))}</span>`;
    return `<button class="balance-client" type="button" data-speed-client="${esc(e.client)}"><bdi>${esc(e.client_name || t("cl.unnamed"))}</bdi></button>`;
  };
  return rows.length
    ? `<div class="panel"><table class="table responsive balance-journal-table">
      <thead><tr><th>${esc(t("gj.time"))}</th><th>${esc(t("tr.client"))}</th><th>${esc(t("gj.route"))}</th>
        <th>${esc(t("gj.reason"))}</th><th>${esc(t("gj.result"))}</th></tr></thead>
      <tbody>${rows
        .map(
          (e) => `<tr>
        <td data-m="sub"><time>${esc(date ? date.format(new Date(e.at * 1000)) : fmtTime(e.at))}</time></td>
        <td>${client(e)}</td>
        <td data-m="sub">${exit(e.from, e.from_name, e.from_scope)} → ${exit(e.to, e.to_name, e.to_scope)}</td>
        <td data-m="sub">${esc(t("gj.reason_" + e.reason))}
          ${
            e.reason === "sustained_load" && e.source_load_pct != null && e.threshold_pct != null
              ? `<div class="small muted">${esc(
                  t("gj.load_detail", {
                    load: fmtNum(e.source_load_pct),
                    threshold: fmtNum(e.threshold_pct)
                  })
                )}</div>`
              : ""
          }</td>
        <td data-m="sub" class="${e.status === "failed" ? "warn-text" : "muted"}">${esc(t("gj." + e.status))}</td>
      </tr>`
        )
        .join("")}</tbody></table></div>`
    : `<div class="panel empty">${esc(t("gj.empty"))}</div>`;
}

function bindJournalClients(root) {
  $$("[data-speed-client]", root).forEach((b) => (b.onclick = () => editClient(b.dataset.speedClient, "stats")));
}

function openBalanceHistory() {
  openModal(
    t("gj.history"),
    `<div id="balance-history-rows"></div>`,
    `
    <span id="balance-history-status" class="small muted left" role="status"></span>
    <button class="btn sm" id="balance-history-prev" disabled>${esc(t("gj.history_prev"))}</button>
    <button class="btn sm" id="balance-history-next" disabled>${esc(t("gj.history_next"))}</button>`
  );
  const output = $("#balance-history-rows"),
    status = $("#balance-history-status");
  const previous = $("#balance-history-prev"),
    next = $("#balance-history-next"),
    dialog = $("#modal");
  let page = 1,
    snapshot = 0,
    more = false;
  const load = async (target) => {
    previous.disabled = next.disabled = true;
    status.textContent = t("ls.loading");
    try {
      const data = await api("GET", `balance-history/${target}/${snapshot}`);
      if (!output.isConnected || !dialog.open) return;
      page = target;
      snapshot = data.snapshot;
      more = data.more;
      output.innerHTML = balanceJournalTable(data.rows, true);
      bindJournalClients(output);
      status.textContent = data.rows.length ? t("gj.history_page", { n: fmtNum(page) }) : "";
      dialog.scrollTop = 0;
    } catch (e) {
      if (!output.isConnected || !dialog.open || e instanceof AuthError) return;
      if (!snapshot) {
        output.innerHTML = `<p class="err">${esc(e.message)}</p><button class="btn sm" type="button">${esc(t("btn.retry"))}</button>`;
        $("button", output).onclick = () => load(target);
      } else {
        status.textContent = e.message;
      }
    } finally {
      previous.disabled = page === 1;
      next.disabled = !more;
    }
  };
  previous.onclick = () => load(page - 1);
  next.onclick = () => load(page + 1);
  load(1);
}

/* ================================================================ обзор */
function groupExitOverview() {
  const warnings = S.group_exit_warnings || [];
  if (!warnings.length) return "";
  const rows = warnings
    .map(
      (row) => `<tr>
    <td><button class="balance-client" type="button" data-exit-account="${esc(row.username)}"><bdi>${esc(row.username)}</bdi></button></td>
    <td data-m="sub">${esc(t("group_exit." + row.reason))}</td>
    <td data-m="sub" class="group-exit-time">
      ${row.suspended ? `<b class="err">${esc(t("group_exit.timer_due"))}</b>` : `<b data-group-exit-timer="${esc(row.deadline)}"></b>`}
      <div class="small muted">${esc(fmtDeadline(row.deadline))}</div>
    </td></tr>`
    )
    .join("");
  return `<section class="section">
    <div class="section-head"><h2>${esc(t("group_exit.overview"))}</h2></div>
    <div class="panel"><table class="table responsive group-exit-table">
      <thead><tr><th>${esc(t("acc.username"))}</th><th>${esc(t("gj.reason"))}</th><th>${esc(t("group_exit.timer"))}</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    </section>`;
}

function fillGroupExitTimers() {
  for (const el of $$("[data-group-exit-timer]")) {
    const mins = Math.ceil((Number(el.dataset.groupExitTimer) - S.now) / 60);
    const format = (n, unit) => numFmt({ style: "unit", unit, unitDisplay: "short" }).format(n);
    const days = Math.floor(mins / 1440),
      hours = Math.floor(mins / 60) % 24;
    const text =
      mins <= 0
        ? t("group_exit.timer_due")
        : days
          ? [format(days, "day"), hours && format(hours, "hour")].filter(Boolean).join(" ")
          : [hours && format(hours, "hour"), mins % 60 && format(mins % 60, "minute")].filter(Boolean).join(" ");
    if (el.textContent !== text) el.textContent = text;
  }
}

function viewOverview() {
  const speed = speedOverview();
  const journal = balanceJournalOverview();
  if (groupAdmin()) return ownedExitUsage() + speed + journal;
  const activity = balanceActivityOverview();
  const counts = {},
    assigned = {};
  for (const c of S.clients) {
    counts[c.effective] = (counts[c.effective] || 0) + 1;
    assigned[c.default] = (assigned[c.default] || 0) + 1;
  }
  const track = (cls, color, title, meta, side) => `
    <div class="track ${cls}" style="--c:${color}">
      <div class="track-body"><div class="track-title">${title}</div><div class="track-meta">${meta}</div></div>
      <div class="track-side">${side}</div>
    </div>`;
  const countHtml = (k) => {
    const n = counts[k] || 0;
    return `<div class="track-count">${esc(fmtNum(n))}<small>${esc(t("ov.by_default", { n }))}</small></div>`;
  };
  const probeSide = (k) => {
    const p = probes[k];
    const label = !p ? "btn.check" : p === "…" ? null : p.ok ? "btn.refresh" : "btn.again";
    return (
      `<span class="probe-res">${probeHtml(k)}</span>` +
      (label ? ` <button class="btn sm ${p ? "ghost" : ""}" data-probe="${esc(k)}">${esc(t(label))}</button>` : "")
    );
  };

  let lines = "";
  for (const u of S.upstreams) {
    const h = u.health || {};
    const dead = !u.enabled || !h.healthy || quotaSwitched(u);
    const na = assigned["up:" + u.id] || 0;
    const meta = [
      `<span><bdi>${esc(u.endpoint || "")}</bdi></span>`,
      h.healthy
        ? `<span>${esc(u.kind === "socks5" ? t("ov.socks_ms", { ms: h.latency_ms ?? "?" }) : t("ov.handshake", { ago: fmtAge(h.handshake_age) }))}</span>`
        : "",
      acctOn()
        ? `<span>${esc(t("ex.month"))} ${arrows(u.traffic)}</span>`
        : h.rx != null && u.enabled
          ? `<span>${transferHtml(fmtBytes(h.rx), fmtBytes(h.tx))}</span>`
          : "",
      acctOn() && !dead && (u.rate_down || u.rate_up || Math.max(...(u.speed || [0])) >= 12500)
        ? `<span>${speedHtml(u)}</span>`
        : "",
      balOn() && u.balance ? `<span>⚖️ ${esc(t("ex.bal_clients", { n: u.bal_clients }))}</span>` : "",
      dead
        ? `<span>${esc(na ? t("ov.assigned_now", { n: na }) : t("ov.traffic_goes"))} ${effChip(u.effective)}</span>`
        : ""
    ].join("");
    lines += track(
      dead ? "dead" : "",
      lineVar(u),
      `<h3><bdi>${esc(u.name)}</bdi></h3>${stateBadge(u)}`,
      meta,
      countHtml(u.num) + (u.enabled ? probeSide("up:" + u.id) : "")
    );
  }
  lines += track(
    "direct",
    "var(--direct)",
    `<h3>${esc(t("out.direct"))}</h3><span class="muted small">${esc(t("ov.direct_sub"))}</span>`,
    acctOn() ? `<span>${esc(t("ex.month"))} ${arrows(S.direct_traffic)}</span>` : "",
    countHtml("direct") + probeSide("direct")
  );
  if (counts.block) lines += track("dead", "var(--block)", `<h3>${esc(t("ov.blocked"))}</h3>`, "", countHtml("block"));

  const evs = [];
  for (const e of S.events) {
    const msg = tm(e.msg);
    const last = evs[evs.length - 1];
    if (last && last.msg === msg) last.n++;
    else evs.push({ ...e, msg, n: 1 });
  }
  const ev = evs.length
    ? `<ul class="events">${evs
        .slice(0, 12)
        .map(
          (e) =>
            `<li><time>${esc(fmtTime(e.t))}</time><span class="${e.level}">${esc(e.msg)}${e.n > 1 ? ` <span class="muted">×${esc(fmtNum(e.n))}</span>` : ""}</span></li>`
        )
        .join("")}</ul>`
    : `<p class="muted small">${esc(t("ov.log_empty"))}</p>`;

  return `
  ${groupExitOverview()}
  ${speed}
  ${activity}
  ${journal}
  <div class="ov-grid">
    <div class="section-head ov-head ov-h1"><div><h2>${esc(t("ov.title"))}</h2><p class="muted small">${esc(t("ov.subtitle"))}</p></div>
      <button class="btn" data-goto="exits">${esc(t("ov.add_exit"))}</button></div>
    <div class="section-head ov-head ov-h2"><div><h2>${esc(t("ov.policy"))}</h2><p class="muted small">${esc(t("ov.policy_sub"))}</p></div>
      <button class="btn" data-goto="routing">${esc(t("btn.edit"))}</button></div>
    <div class="map-lines ov-c1">${lines}</div>
    <div class="ov-c2">
      <div class="panel panel-pad">
        ${rulesSummary(S.routing.rules)}
        ${countryButtons()}
        <div style="margin-top:10px">${
          !balOn()
            ? th("ov.everything_else", { exit: effChip(S.global_effective, S.routing.default) })
            : balMembers().length
              ? th("ov.everything_bal", {
                  exits: balMembers()
                    .map((id) => outChip("up:" + id))
                    .join(" ")
                })
              : th("ov.everything_bal_down", { exit: effChip(S.global_effective, S.routing.default) })
        }</div>
      </div>
      <div class="section-head" style="margin-top:20px"><h2>${esc(t("ov.log"))}</h2></div>
      <div class="panel panel-pad ov-log">${ev}</div>
    </div>
  </div>`;
}
/* Готовые правила стран (решение владельца 2026-11-19): пока общих правил нет совсем — «Применить для …» во всех
   языках, первой страна языка интерфейса. Нажатие: при выданных клиентах и выключенном «DNS на сервере» — сначала
   вопрос; затем список страны, список её доменов и два правила «Напрямую» (POST /api/country-preset), и DNS на
   сервере включается: без него свой DNS страны не работает. */
const COUNTRY_ORDER = { ru: ["ru", "cn", "ir"], zh: ["cn", "ru", "ir"], fa: ["ir", "ru", "cn"] };
function countryButtons() {
  if (S.routing.rules.length || !S.country_presets) return "";
  const order = (COUNTRY_ORDER[LANG] || COUNTRY_ORDER.ru).filter((cc) => S.country_presets[cc]);
  return `<div class="cp-box"><p class="small muted">${esc(t("cp.hint"))}</p>
    <div class="cp-btns">${order.map((cc) => `<button class="btn sm" data-cp="${cc}">${esc(t("cp.apply_" + cc))}</button>`).join("")}</div>
    ${S.settings.panel_dns ? "" : `<p class="small muted">${esc(t("cp.dns_note"))}</p>`}</div>`;
}
async function applyCountry(cc, b) {
  const pseudo = Object.assign([{ dns: S.country_presets[cc].dns }], { _cc: true });
  if (!panelDnsAsk(pseudo)) return;
  $$("[data-cp]").forEach((x) => {
    x.disabled = true;
  });
  try {
    await api("POST", "country-preset", { cc, apply: true });
    toast(t("cp.applied", { country: countryName(cc) }));
    await panelDnsOn(pseudo);
    await refresh();
  } catch (e) {
    toast(e.message, true);
    $$("[data-cp]").forEach((x) => {
      x.disabled = false;
    });
  }
}

bind.overview = () => {
  fillSpeedChart();
  fillGroupExitTimers();
  $$("[data-exit-account]").forEach(
    (button) =>
      (button.onclick = () => {
        const account = S.accounts.find((entry) => entry.username === button.dataset.exitAccount);
        if (account) showAccountForm(account);
      })
  );
  $("#balance-show-history").onclick = openBalanceHistory;
  const period = $("#balance-export-days");
  if (period)
    period.onchange = () => {
      balanceExportDays = Number(period.value);
      $$("[data-balance-format]").forEach((a) => {
        a.href = `api/balance-journal/${a.dataset.balanceFormat}/${balanceExportDays}`;
      });
    };
  $$("[data-goto]").forEach(
    (b) =>
      (b.onclick = () => {
        tab = b.dataset.goto;
        history.replaceState(null, "", "#" + tab);
        render();
      })
  );
  bindJournalClients($("#main"));
  $$("[data-probe]").forEach((b) => (b.onclick = () => runProbe(b.dataset.probe, render)));
  $$("[data-cp]").forEach((b) => (b.onclick = () => applyCountry(b.dataset.cp, b)));
};
