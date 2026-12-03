// Вкладка «Обзор».
"use strict";

const speedCharts = new WeakMap();
let overviewSpeedMinutes = 15;
let overviewPeakPeriod = "day";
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

function speedLegendHtml(average = false) {
  return `<div class="speed-legend small muted">
    <span><b class="transfer-down" aria-hidden="true">↓</b> ${esc(t("speed.download"))}</span>
    <span><b class="transfer-up" aria-hidden="true">↑</b> ${esc(t("speed.upload"))}</span>
    ${average ? `<span><b aria-hidden="true">┄</b> ${esc(t("speed.previous_average"))}</span>` : ""}
  </div>`;
}

function renderSpeedPlot(chart) {
  const { canvas, tooltip, data, selected } = chart;
  const { start, end, points, maxGap, formatPoint, average } = data;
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
  if (average) {
    context.setLineDash([5, 4]);
    series.forEach((color, i) => {
      context.strokeStyle = color;
      context.beginPath();
      context.moveTo(inset, y(average[i]));
      context.lineTo(width - inset, y(average[i]));
      context.stroke();
    });
    context.setLineDash([]);
  }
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
  const value =
    data.measured && !data.measured.has(point[0]) ? esc(t("speed.missing_sample")) : clientSpeedHtml(point.slice(1));
  const label = `<span>${esc(formatPoint(point[0]))}</span><b>${value}</b>`;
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
  chart.max = Math.max(
    data.minScale ?? 125000,
    ...(data.average || []),
    ...data.points.flatMap(([, down, up]) => [down, up])
  );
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

function speedPlotSeries(points, first, end, step) {
  const measured = new Map(points.map((point) => [point[0], point]));
  const plot = [];
  for (let ts = first; ts <= end; ts += step) plot.push(measured.get(ts) || [ts, 0, 0]);
  return { points: plot, measured };
}

function fillSpeedChart() {
  const container = $("#client-speed-chart");
  if (!container) return;
  const chart = S.speed_chart;
  const legend = $("#overview-speed-legend");
  const ready = chart?.window === overviewSpeedMinutes * 60;
  const legendHtml = speedLegendHtml(ready && !!chart.average);
  if (legend.innerHTML !== legendHtml) legend.innerHTML = legendHtml;
  const reading = $("#client-speed-reading");
  const stampLabel = $("#overview-speed-stamp");
  if (!ready) {
    reading.innerHTML = speedReadings();
    stampLabel.textContent = "";
    if (!speedCharts.has(container)) drawSpeedChart(container, { points: [], empty: "ls.loading" });
    return;
  }
  const { end, window: span, step, points, peak, average } = chart;
  const time = (ts, seconds = false) =>
    dateFmt({ hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) }).format(
      new Date(ts * 1000)
    );
  const [stamp, ...latest] = points.at(-1) || [];
  const stampText = stamp == null ? t("speed.missing_sample") : t("speed.latest", { time: time(stamp) });
  if (stampLabel.textContent !== stampText) stampLabel.textContent = stampText;
  const summary = speedReadings(stamp == null ? null : latest, peak);
  if (reading.innerHTML !== summary) reading.innerHTML = summary;
  const start = end - span;
  const first = points[0]?.[0] === start + step ? start + step : start;
  drawSpeedChart(container, {
    start,
    end,
    ...speedPlotSeries(points, first, end, step),
    average,
    maxGap: step,
    ticks: [end - span, end - (2 * span) / 3, end - span / 3, end],
    formatTick: time,
    formatPoint: (ts) => time(ts, true),
    label: t(overviewSpeedMinutes === 15 ? "speed.recent" : "speed.last_two_hours")
  });
}

function speedValue(value) {
  return value == null ? "–" : `${esc(fmtMbps(value))} <small>${esc(t("u.mbps"))}</small>`;
}

function speedReadings(latest, peak) {
  return ["down", "up"]
    .map((direction, index) => {
      const label = direction === "down" ? "speed.download" : "speed.upload";
      return `<div class="speed-direction">
      <dt><b class="transfer-${direction}" aria-hidden="true">${direction === "down" ? "↓" : "↑"}</b> ${esc(t(label))}</dt>
      <dd class="speed-value">${speedValue(latest?.[index])}</dd>
      <dd class="speed-direction-peak">${esc(t("speed.aggregate_peak"))} <b>${speedValue(peak?.[index])}</b></dd>
    </div>`;
    })
    .join("");
}

function speedPeriodControl(id, label, options, selected) {
  return `<div class="seg speed-period" role="group" id="${id}" aria-label="${esc(t(label))}">
    ${options
      .map(
        ([value, name]) => `<button type="button" id="${id}-${value}" data-period="${value}"
      aria-pressed="${value === selected}">${esc(t(name))}</button>`
      )
      .join("")}</div>`;
}

function speedOverview() {
  const group = groupAdmin();
  const field = overviewPeakPeriod === "month" ? "speed_peak" : "speed_peak_" + overviewPeakPeriod;
  const ranked = S.clients
    .filter((c) => c.traffic?.[field])
    .sort(
      (a, b) =>
        Math.max(...b.traffic[field]) - Math.max(...a.traffic[field]) ||
        (a.name || a.ip || "").localeCompare(b.name || b.ip || "", LANG)
    )
    .slice(0, group ? 5 : 8);
  const scale = Math.max(1, ...ranked.flatMap((c) => c.traffic[field]));
  return `
  <section class="section speed-overview">
    <div class="section-head"><h2>${esc(t("speed.title"))}</h2><button class="btn sm" data-goto="clients">${esc(t("tab.clients"))}</button></div>
    <div class="speed-layout">
      <div class="panel panel-pad speed-panel">
        <div class="speed-head"><h3>${esc(t("speed.total"))}</h3>
          ${speedPeriodControl(
            "overview-speed-window",
            "speed.window",
            [
              [15, "speed.short_15m"],
              [120, "speed.short_2h"]
            ],
            overviewSpeedMinutes
          )}</div>
        <dl class="speed-reading" id="client-speed-reading">${speedReadings()}</dl>
        <div id="client-speed-chart" data-speed-plot></div>
        <div class="speed-foot"><div id="overview-speed-legend"></div><time id="overview-speed-stamp" class="muted small"></time></div>
      </div>
      <div class="panel panel-pad speed-panel">
        <div class="speed-head"><h3>${esc(t("speed.peaks"))}</h3>
          ${speedPeriodControl(
            "overview-peak-period",
            "gj.period",
            [
              ["hour", "speed.peak_hour"],
              ["day", "speed.peak_day"],
              ["month", "speed.peak_month"]
            ],
            overviewPeakPeriod
          )}</div>
        ${
          ranked.length
            ? `<ul class="speed-ranked">${ranked
                .map(
                  (c) => `<li>
          <button type="button" class="speed-rank-link" id="speed-client-${esc(c.public_key)}" data-speed-client="${esc(c.public_key)}">
            <span class="speed-rank-head"><strong><bdi>${esc(c.name || c.ip || t("cl.unnamed"))}</bdi></strong>
              ${!group && c.owner ? `<span class="muted small"><bdi>${esc(c.owner)}</bdi></span>` : ""}</span>
            <span class="speed-rank-values">${clientSpeedHtml(c.traffic[field])}</span>
            <span class="speed-rank-bars" aria-hidden="true">${c.traffic[field]
              .map(
                (rate, index) =>
                  `<i class="speed-rank-${index === 0 ? "down" : "up"}" style="--share:${(rate / scale) * 100}%"></i>`
              )
              .join("")}</span>
          </button></li>`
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
  const count = (value) => (value == null ? "–" : esc(fmtNum(value)));
  const total = usage.own == null || usage.guests == null ? null : usage.own + usage.guests;
  return `<section class="section panel panel-pad exit-usage" aria-labelledby="exit-usage-title">
    <div><h2 id="exit-usage-title">${esc(t("gj.owned_usage"))}</h2>
      <p class="muted small">${esc(t(usage.own == null ? "gj.owned_usage_unavailable" : "gj.owned_usage_hint"))}</p></div>
    <dl>
      <div><dt class="muted small">${esc(t("gj.owned_usage_total"))}</dt><dd>${count(total)}</dd></div>
      <div><dt class="muted small" data-activity="own">${esc(t("gj.owned_usage_own"))}</dt><dd>${count(usage.own)}</dd></div>
      <div><dt class="muted small" data-activity="guests">${esc(t("gj.owned_usage_guest"))}</dt><dd>${count(usage.guests)}</dd></div>
    </dl>
    <div class="exit-usage-bar" aria-hidden="true">${total ? `<i style="--share:${(usage.own / total) * 100}%"></i>` : ""}</div>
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
          href="api/balance-journal/${kind}/${balanceExportDays}" aria-label="${esc(t("gj.download", { format: kind.toUpperCase() }))}">${kind.toUpperCase()}</a>`
            )
            .join("")}`
        }
      </div>
    </div>
    ${balanceJournalList(recent)}
  </section>`;
}

function balanceJournalList(rows) {
  const group = groupAdmin();
  const date = dateFmt({ day: "numeric", month: "long" });
  const clock = dateFmt({ hour: "2-digit", minute: "2-digit" });
  let day = "";
  const exit = (id, name, scope, position) =>
    `<span class="journal-exit" data-route-side="${position}">${exitNameHtml(id ? name || (group ? t("gj.other_exit") : id) : t("gj.no_route"), scope)}</span>`;
  const client = (e) => {
    if (!group)
      return `<bdi>${esc(e.client_name || t("cl.unnamed"))}</bdi>
        ${e.group ? `<small><bdi>${esc(e.group)}</bdi></small>` : ""}`;
    if (!e.client) return `<span class="muted">${esc(t("gj.guest_client"))}</span>`;
    return `<button class="balance-client" type="button" data-speed-client="${esc(e.client)}"><bdi>${esc(e.client_name || t("cl.unnamed"))}</bdi></button>`;
  };
  return rows.length
    ? `<ol class="balance-journal-list">${rows
        .map((e) => {
          const stamp = new Date(e.at * 1000);
          const label = date.format(stamp);
          const heading = day === label ? "" : `<li class="journal-day">${esc(label)}</li>`;
          day = label;
          return (
            heading +
            `<li class="journal-entry panel" data-result="${esc(e.status)}">
        <time class="journal-time" datetime="${stamp.toISOString()}">${esc(clock.format(stamp))}</time>
        <div class="journal-client">${client(e)}</div>
        <div class="journal-change"><div class="journal-route">
          ${exit(e.from, e.from_name, e.from_scope, "from")}<span class="journal-arrow" aria-hidden="true">→</span>${exit(e.to, e.to_name, e.to_scope, "to")}</div>
        <div class="journal-reason">${esc(t("gj.reason_" + e.reason))}
          ${e.reason === "packet_loss" && e.source_loss_pct != null ? `<div class="small muted">${esc(qualityLoss(e.source_loss_pct))}</div>` : ""}
          ${
            e.reason === "sustained_load" && e.source_load_pct != null && e.threshold_pct != null
              ? `<div class="small muted">${esc(
                  t("gj.load_detail", {
                    load: fmtNum(e.source_load_pct),
                    threshold: fmtNum(e.threshold_pct)
                  })
                )}</div>`
              : ""
          }</div></div>
        <span class="journal-result"><i aria-hidden="true">${e.status === "applied" ? "✓" : "!"}</i> ${esc(t("gj." + e.status))}</span>
      </li>`
          );
        })
        .join("")}</ol>`
    : `<div class="panel empty">${esc(t("gj.empty"))}</div>`;
}

function bindJournalClients(root) {
  $$("[data-speed-client]", root).forEach((b) => (b.onclick = () => editClient(b.dataset.speedClient, "stats")));
}

function openBalanceHistory() {
  openOverviewHistory("balance-history", t("gj.history"), balanceJournalList);
}

function openOverviewHistory(endpoint, title, table, exit = null) {
  openModal(
    title,
    `${
      exit
        ? `<div class="seg quality-history-filter" role="group" aria-label="${esc(t("quality.pick_exit"))}">
      <button type="button" aria-pressed="true" data-history-filter="all">${esc(t("quality.all_exits"))}</button>
      <button type="button" aria-pressed="false" data-history-filter="selected" title="${esc(exit.name)}"><bdi>${esc(exit.name)}</bdi></button>
    </div>`
        : ""
    }<div id="balance-history-rows"${endpoint === "exit-history" ? ' class="quality-history-rows"' : ""}></div>`,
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
    more = false,
    sequence = 0,
    filtered = false;
  const load = async (target) => {
    const request = ++sequence;
    previous.disabled = next.disabled = true;
    status.textContent = t("ls.loading");
    try {
      const headers = filtered ? { "X-AWGR-Exit": exit.id } : null;
      const data = await api("GET", `${endpoint}/${target}/${snapshot}`, undefined, 0, headers);
      if (request !== sequence || !output.isConnected || !dialog.open) return;
      page = target;
      snapshot = data.snapshot;
      more = data.more;
      output.innerHTML = table(data.rows);
      bindJournalClients(output);
      status.textContent = data.rows.length ? t("gj.history_page", { n: fmtNum(page) }) : "";
      dialog.scrollTop = 0;
    } catch (e) {
      if (request !== sequence || !output.isConnected || !dialog.open || e instanceof AuthError) return;
      if (!snapshot) {
        output.innerHTML = `<p class="err">${esc(e.message)}</p><button class="btn sm" type="button">${esc(t("btn.retry"))}</button>`;
        $("button", output).onclick = () => load(target);
      } else {
        status.textContent = e.message;
      }
    } finally {
      if (request === sequence) {
        previous.disabled = page === 1;
        next.disabled = !more;
      }
    }
  };
  previous.onclick = () => load(page - 1);
  next.onclick = () => load(page + 1);
  const filters = $$("[data-history-filter]", dialog);
  for (const button of filters)
    button.onclick = () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      filtered = button.dataset.historyFilter === "selected";
      for (const option of filters) option.setAttribute("aria-pressed", String(option === button));
      snapshot = 0;
      page = 1;
      more = false;
      output.innerHTML = "";
      load(1);
    };
  load(1);
}

function exitQualityLabel(status) {
  const keys = {
    stable: "pool.available",
    attention: "pool.attention",
    checking: "pool.checking",
    slow: "pool.slow",
    lossy: "pool.lossy",
    transport_down: "quality.transport_down",
    monitor_unavailable: "quality.monitor_unavailable",
    unreachable: "quality.unreachable",
    disabled: "bal.off"
  };
  return t(keys[status] || keys.checking);
}

function qualityIssueText(issues) {
  return issues.map((issue) => t("quality.issue_" + issue)).join(" · ");
}

function qualityLoss(percent) {
  return t("quality.loss_pct", { n: fmtNum(percent) });
}

function qualityReplies(pair) {
  const [replies, sent] = pair;
  const label = t("quality.replies", { replies: fmtNum(replies), sent: fmtNum(sent) });
  return `<bdi class="quality-replies" role="img" aria-label="${esc(label)}" title="${esc(label)}">${esc(fmtNum(replies))}/${esc(fmtNum(sent))}</bdi>`;
}

function qualityTime(at, withSeconds = false) {
  return dateFmt({
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: withSeconds ? "2-digit" : undefined
  }).format(new Date(at * 1000));
}

function qualityMetrics(probe, issues = []) {
  const { endpoint, tls, latency_ms, udp, endpoint_loss_pct, udp_loss_pct } = probe || {};
  const empty = `<span class="muted">${esc(t("quality.no_sample"))}</span>`;
  const reading = (label, value, tone = "idle") => `<div class="quality-metric" data-tone="${tone}">
    <dt>${esc(t(label))}</dt><dd>${value}</dd></div>`;
  const sample = (pair, loss) => {
    if (!pair) return empty;
    return `<strong>${qualityReplies(pair)}</strong>
      ${loss > 0 ? `<small>${esc(qualityLoss(loss))}</small>` : ""}`;
  };
  const directTone = endpoint ? (endpoint[0] === endpoint[1] ? "ok" : "warn") : "idle";
  const tlsTone = !tls ? "idle" : tls[0] === tls[1] ? "ok" : tls[0] ? "warn" : "bad";
  const udpRows = udp
    ?.map(
      (pair, i) => `<span><span>${esc(t("quality.udp_target", { n: i + 1 }))}</span>
    ${pair ? qualityReplies(pair) : empty}</span>`
    )
    .join("");
  const udpResult = udpRows
    ? `<span class="quality-targets">${udpRows}</span>
    ${
      udp_loss_pct > 0
        ? `<small title="${esc(t("quality.udp_best_loss", { n: fmtNum(udp_loss_pct) }))}">
      ${esc(t("quality.udp_min_loss", { n: fmtNum(udp_loss_pct) }))}</small>`
        : ""
    }`
    : empty;
  return `<dl class="quality-metrics">
    ${reading("quality.icmp", sample(endpoint, endpoint_loss_pct), directTone)}
    ${reading("quality.tls", sample(tls), tlsTone)}
    ${reading("quality.udp", udpResult, udp?.some((pair) => pair && pair[0] < pair[1]) ? "warn" : udp?.some(Boolean) ? "ok" : "idle")}
    ${reading(
      "quality.latency",
      latency_ms == null ? empty : `<strong>${esc(t("probe.ms", { n: latency_ms }))}</strong>`,
      issues.includes("latency") ? "warn" : "idle"
    )}
  </dl>`;
}

function qualityTone(row) {
  if (["unreachable", "transport_down"].includes(row.status)) return "bad";
  if (["slow", "lossy", "attention"].includes(row.status) || row.issues?.length) return "warn";
  if (row.status === "stable") return "ok";
  return "idle";
}

function qualityProbe(protocol, [tone, value], details) {
  return `<div class="quality-probe" data-protocol="${esc(protocol)}" data-tone="${tone}">
    <strong class="quality-probe-name">${esc(protocol)}</strong>
    <span class="quality-probe-state"><i aria-hidden="true"></i>${esc(value)}</span>
    ${details ? `<div class="quality-probe-values">${details}</div>` : ""}
  </div>`;
}

function qualityTransport(transport, historical) {
  if (!transport) return "";
  const { kind, state, at } = transport;
  const socks = kind === "socks5";
  const up = state === "up";
  const failed = ["stale", "down", "error"].includes(state);
  const tone = up ? "ok" : failed ? "bad" : "idle";
  let label = "pool.checking";
  if (up) label = socks ? "quality.link_up" : "quality.handshake";
  else if (failed) label = socks ? "quality.no_reply" : at ? "quality.handshake_stale" : "quality.no_handshake";
  const stamp = at ? qualityTime(at) : "";
  const age = S.now - at;
  const details = at
    ? `<time datetime="${new Date(at * 1000).toISOString()}" title="${esc(socks ? stamp : qualityTime(at, true))}">${esc(historical ? stamp : socks ? fmtAge(age) : fmtHandshakeAge(age))}</time>`
    : "";
  return qualityProbe(socks ? "SOCKS5" : "AWG", [tone, t(label)], details);
}

function qualityTopology(row, tls, udp, history) {
  const { service = "starting", status, hold } = S.node_health || {};
  const unconfirmed = ["idle", "quality.route_unconfirmed"];
  const nodeWarning = service === "ok" && (hold || (status && !["ok", "checking"].includes(status)));
  const router = history
    ? history.slot.node_hold
      ? ["warn", "pool.attention"]
      : unconfirmed
    : nodeWarning
      ? ["warn", "pool.attention"]
      : [service === "down" ? "bad" : service === "ok" ? "ok" : "idle", "node_health.service_" + service];

  let exit = row.status === "disabled" ? ["idle", "bal.off"] : unconfirmed;
  let resources = unconfirmed;
  if ((history || service === "ok") && !["disabled", "monitor_unavailable"].includes(row.status)) {
    if (row.status === "transport_down") {
      exit = ["bad", "pool.unavailable"];
    } else {
      const responds =
        row.transport?.state === "up" ||
        row.probe?.tls?.[0] > 0 ||
        row.probe?.udp?.some((pair) => pair?.[0] > 0) ||
        (history && !row.transport && [0, 2, 3].some((signal) => history.slot.signals[signal][1] > 0));
      if (responds)
        exit = row.issues?.includes("endpoint") ? ["warn", "quality.partial_reply"] : ["ok", "quality.link_up"];

      if (tls === "bad" && ["bad", "idle"].includes(udp)) {
        if (history ? history.slot.node_hold : hold || status === "shared") resources = unconfirmed;
        else if (history && !row.probe && !history.slot.overall[3]) resources = ["warn", "pool.attention"];
        else resources = ["bad", "quality.no_reply"];
      } else if (["warn", "bad"].includes(tls) || ["warn", "bad"].includes(udp)) resources = ["warn", "pool.attention"];
      else if (tls === "ok" || udp === "ok") resources = ["ok", "quality.link_up"];
    }
  }

  const node = (kind, label, [tone, state], linkTone) =>
    `<li class="quality-route-point" data-tone="${tone}">
      <i class="quality-node quality-node-${kind}" aria-hidden="true"></i>
      <span class="quality-route-name">${esc(t(label))}</span>
      <small class="quality-route-state">${esc(t(state))}</small>
      ${linkTone ? `<i class="quality-route-link" data-tone="${linkTone}" aria-hidden="true"></i>` : ""}
    </li>`;
  return `<ol class="quality-topology" role="list" aria-label="${esc(t("gj.route"))}">
    ${node("router", "node_health.title", router, exit[0])}
    ${node("exit", "quality.route_exit", exit, resources[0])}
    ${node("resource", "quality.route_resources", resources)}
  </ol>`;
}

function qualityHistorySignal(counts, warningOnly = false) {
  const state = Math.max(0, counts.findLastIndex(Boolean));
  if (warningOnly && state === 3)
    return ["warn", t(counts[1] || counts[2] ? "quality.partial_reply" : "quality.no_reply")];
  const label = state === 3 && (counts[1] || counts[2]) ? "quality.timeline_mixed_failure" : qualitySignalStates[state];
  return [["idle", "ok", "warn", "bad"][state], t(label)];
}

function qualityChecks(row, history = null) {
  const sample = history?.slot.sample;
  const probe = history ? sample?.probe : row.probe;
  const signals = history?.slot.signals;
  const transport = history ? sample?.transport : row.transport;
  const { tls, udp, latency_ms, udp_loss_pct } = probe || {};
  const savedIcmp = history ? sample?.icmp_probe : row.icmp_probe;
  const direct = (savedIcmp && (!history || savedIcmp.at >= history.start) ? savedIcmp : null) || probe;
  const endpoint = direct?.endpoint;
  const missing = ["idle", t("quality.no_sample")];
  const reading = (pairs, slow = false, warningOnly = false) => {
    const measured = pairs.filter(Boolean);
    if (!measured.length) return missing;
    if (measured.every(([replies]) => !replies)) return [warningOnly ? "warn" : "bad", t("quality.no_reply")];
    if (measured.some(([replies, sent]) => replies < sent)) return ["warn", t("quality.partial_reply")];
    return slow ? ["warn", t("pool.slow")] : ["ok", t("quality.link_up")];
  };
  const icmp = history && !endpoint ? qualityHistorySignal(signals[1], true) : reading([endpoint], false, true);
  const tlsWorking = tls ? tls[0] === tls[1] : signals?.[2][1] > 0 && !signals[2][2] && !signals[2][3];
  const tlsState =
    history && !probe
      ? qualityHistorySignal(signals[2])
      : reading([tls], (history ? sample?.issues : row.issues)?.includes("latency"));
  const udpState =
    history && !probe
      ? qualityHistorySignal(signals[3], tlsWorking)
      : (history ? sample?.udp_enabled : row.udp_enabled) === false
        ? ["idle", t("quality.udp_off")]
        : reading(udp || [], false, tlsWorking);
  const delay = latency_ms == null ? "" : t("probe.ms", { n: fmtNum(latency_ms) });
  const latency = delay
    ? `<bdi class="quality-latency" title="${esc(t("quality.latency"))}" aria-label="${esc(t("quality.latency"))} · ${esc(delay)}">${esc(delay)}</bdi>`
    : "";

  const loss = (percent) => (percent > 0 ? `<small>${esc(qualityLoss(percent))}</small>` : "");
  const icmpDetails = endpoint
    ? qualityReplies(endpoint) + loss(direct.endpoint_loss_pct) + (direct.at ? sampleTimestamp(direct.at) : "")
    : "";
  const udpDetails =
    udp
      ?.map(
        (pair, i) => `<span><bdi>${esc(S.exit_probe_targets?.[i] || t("quality.udp_target", { n: i + 1 }))}</bdi>
    ${pair ? qualityReplies(pair) : `<span class="muted">${esc(t("quality.no_sample"))}</span>`}</span>`
      )
      .join("") || "";
  const udpLoss =
    udp_loss_pct > 0
      ? `<small title="${esc(t("quality.udp_best_loss", { n: fmtNum(udp_loss_pct) }))}">${esc(t("quality.udp_min_loss", { n: fmtNum(udp_loss_pct) }))}</small>`
      : "";
  const sampleTime = probe?.at;
  const routeTime = sampleTime ? sampleTimestamp(sampleTime) : "";
  const historyLink = history && qualityHistorySignal(signals[0]);
  const route = history
    ? {
        probe,
        transport,
        status: (transport ? ["down", "error", "stale"].includes(transport.state) : signals[0][3] && !signals[0][1])
          ? "transport_down"
          : "checking",
        issues: (endpoint ? direct.endpoint_loss_pct > 0 : signals[1][2] || signals[1][3]) ? ["endpoint"] : []
      }
    : row;
  return `${qualityTopology(route, tlsState[0], udpState[0], history)}
  <div class="quality-stage-deck">
    <section class="quality-stage">
      <h4>${esc(t("quality.to_exit"))}</h4>
      ${transport ? qualityTransport(transport, !!history) : history ? qualityProbe(t("quality.timeline_transport"), historyLink, "") : ""}
      ${qualityProbe("ICMP", icmp, icmpDetails)}
    </section>
    <section class="quality-stage">
      <h4>${esc(t("quality.through_exit"))}</h4>
      ${qualityProbe("TLS", tlsState, (tls ? qualityReplies(tls) : "") + latency)}
      ${qualityProbe("UDP", udpState, udpDetails + udpLoss)}
    </section>
  </div>
  <div class="quality-route-context">${routeTime}</div>`;
}

function qualityStatus(row, tone) {
  if (row.status === "transport_down") return exitQualityLabel(row.status);
  return tone === "warn" ? t("pool.attention") : tone === "bad" ? t("pool.unavailable") : exitQualityLabel(row.status);
}

function sampleTimestamp(at) {
  return `<time datetime="${new Date(at * 1000).toISOString()}">${esc(t("quality.last_check"))} ${esc(qualityTime(at))}</time>`;
}

let qualityTimelinePeriod = "hour";
const qualityTimelineRequests = new WeakMap();
const qualitySignalStates = [
  "quality.no_sample",
  "quality.timeline_normal",
  "pool.attention",
  "quality.timeline_failed"
];

function qualityIntervalSummary(slot, date, range, total) {
  if (!slot) return esc(t("quality.timeline_current"));
  const state = Math.max(0, slot.overall.findLastIndex(Boolean));
  const coverage =
    total > 1 && state
      ? ` · ${t("quality.timeline_coverage", { done: fmtNum(slot.overall[state]), total: fmtNum(total) })}`
      : "";
  return `<div class="quality-interval-date"><span>${esc(date)}</span><strong><bdi>${esc(range)}</bdi></strong></div>
    <div class="quality-history-state"><i data-state="${state}" aria-hidden="true"></i>${esc(t(qualitySignalStates[state]) + coverage)}</div>
    ${slot.node_hold ? `<div class="node-interval-note">${esc(t("node_health.timeline_hold"))}</div>` : ""}`;
}

function qualityTimeline(row) {
  return `<section class="quality-timeline">
    <div class="quality-timeline-head"><h3>${esc(t("quality.timeline"))}</h3>
      <div class="quality-timeline-tools">
        ${speedPeriodControl(
          "quality-period",
          "quality.timeline",
          [
            ["hour", "quality.timeline_hour"],
            ["day", "quality.timeline_day"]
          ],
          qualityTimelinePeriod
        )}
        <div class="seg quality-heatmap-nav">
          <button type="button" data-cell-nav="-1" aria-label="${esc(t("quality.timeline_previous"))}" disabled></button>
          <button type="button" data-cell-nav="1" aria-label="${esc(t("quality.timeline_next"))}" disabled></button>
        </div>
      </div>
    </div>
    <div id="quality-timeline-data" data-quality-exit="${esc(row.id)}"></div>
    <div class="quality-timeline-footer">
      <div class="quality-timeline-detail">
        <div class="quality-interval-summary" aria-live="polite">${qualityIntervalSummary()}</div>
        <button type="button" data-quality-live hidden>${esc(t("quality.timeline_live"))}</button>
      </div>
      <ul class="quality-timeline-legend">
        ${qualitySignalStates
          .map((label, state) => `<li><i data-state="${state}" aria-hidden="true"></i>${esc(t(label))}</li>`)
          .join("")}
      </ul>
    </div>
  </section>`;
}

function showLiveQuality(output) {
  const card = output.closest(".quality-card");
  if (card?.dataset.historical !== "true") return;
  const row = S.exit_quality?.find((exit) => exit.id === card.dataset.exit);
  if (row) $(".quality-observation", card).innerHTML = qualityChecks(row);
  delete card.dataset.historical;
}

function paintQualityTimeline(output, timeline, data, latest, selected) {
  const { start, step, resolution, intervals, until = Infinity } = data;
  const card = output.closest(".quality-card");
  const observation = $(".quality-observation", card);
  const time = dateFmt({ hour: "2-digit", minute: "2-digit" });
  const clockWithSeconds = dateFmt({ hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const day = dateFmt({ day: "numeric", month: "short" });
  const shortDateTime = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  const dateTime = dateFmt(shortDateTime);
  const preciseTime = dateFmt({ ...shortDateTime, second: "2-digit" });
  const dateAt = (index) => new Date((start + index * step) * 1000);
  const count = (values) => values.reduce((total, n) => total + n, 0);
  const endAt = (index) =>
    new Date(Math.min(until, start + index * step + count(intervals[index].overall) * resolution) * 1000);
  const interval = (index) => {
    const end = endAt(index);
    const format = step === resolution || end.getSeconds() ? preciseTime : dateTime;
    return format.formatRange(dateAt(index), end);
  };
  const describe = (values) =>
    values.flatMap((n, state) => (n ? [`${t(qualitySignalStates[state])} ${fmtNum(n)}`] : [])).join(" · ");
  output.innerHTML = `<div class="quality-heatmap">
    <div class="quality-heatmap-columns" role="group" aria-label="${esc(t("quality.timeline"))}">
      ${intervals
        .map(({ overall, node_hold }, index) => {
          const state = Math.max(0, overall.findLastIndex(Boolean));
          const label = [interval(index), describe(overall), node_hold && t("node_health.timeline_hold")]
            .filter(Boolean)
            .join(" · ");
          return `<button type="button" class="quality-heatmap-column" data-cell="${index}" tabindex="-1"
          data-node-hold="${!!node_hold}" aria-pressed="false" aria-label="${esc(label)}" title="${esc(label)}"><i data-state="${state}" aria-hidden="true"></i></button>`;
        })
        .join("")}
    </div>
    <div class="quality-heatmap-axis" aria-hidden="true">
      ${[0, intervals.length / 2, intervals.length]
        .map((index) => {
          const format = step !== resolution && index % intervals.length === 0 ? dateTime : time;
          const stamp = index === intervals.length ? endAt(index - 1) : dateAt(index);
          return `<span>${esc(format.format(stamp))}</span>`;
        })
        .join("")}
    </div>
  </div>`;
  const buttons = $$(".quality-heatmap-column", output);
  const [previous, next] = $$("[data-cell-nav]", timeline);
  const summary = $(".quality-interval-summary", timeline);
  const live = $("[data-quality-live]", timeline);
  const select = (index, inspect, focus = false) => {
    selected = index;
    if (inspect) output.dataset.selectedTime = String(start + index * step);
    else delete output.dataset.selectedTime;
    for (const [i, button] of buttons.entries()) {
      button.tabIndex = i === index ? 0 : -1;
      button.setAttribute("aria-pressed", String(inspect && i === index));
    }
    live.hidden = !inspect;
    previous.disabled = inspect && index === 0;
    next.disabled = !inspect;
    next.setAttribute(
      "aria-label",
      t(inspect && index === intervals.length - 1 ? "quality.timeline_live" : "quality.timeline_next")
    );
    if (inspect) {
      card.dataset.historical = "true";
      observation.innerHTML = qualityChecks(null, {
        slot: intervals[index],
        start: start + index * step
      });
      const from = dateAt(index);
      const to = endAt(index);
      const clock = step === resolution || to.getSeconds() ? clockWithSeconds : time;
      const range =
        day.format(from) === day.format(to)
          ? clock.formatRange(from, to)
          : `${clock.format(from)} - ${clock.format(to)}`;
      summary.innerHTML = qualityIntervalSummary(
        intervals[index],
        day.formatRange(from, to),
        range,
        count(intervals[index].overall)
      );
    } else {
      showLiveQuality(output);
      summary.innerHTML = qualityIntervalSummary();
    }
    if (focus) buttons[index].focus({ preventScroll: true });
  };
  const returnToLive = () => {
    select(selected, false);
    previous.focus({ preventScroll: true });
  };
  live.onclick = returnToLive;
  previous.onclick = () => {
    select(card.dataset.historical === "true" ? selected - 1 : latest, true);
    if (previous.disabled) next.focus({ preventScroll: true });
  };
  next.onclick = () => {
    if (selected === intervals.length - 1) returnToLive();
    else select(selected + 1, true);
  };
  select(selected, output.dataset.selectedTime !== undefined);
  const columns = $(".quality-heatmap-columns", output);
  columns.onclick = (event) => {
    const button = event.target.closest("[data-cell]");
    if (button) select(Number(button.dataset.cell), true);
  };
  columns.onkeydown = (event) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const direction = getComputedStyle(columns).direction === "rtl" ? -1 : 1;
    select(Math.min(intervals.length - 1, Math.max(0, selected + step * direction)), true, true);
  };
}

async function fillQualityTimeline() {
  const output = $("#quality-timeline-data");
  if (!output) return;
  const timeline = output.closest(".quality-timeline");
  const navigation = $(".quality-heatmap-nav", timeline);
  const previousArrow = $("[data-cell-nav='-1']", navigation);
  const live = $("[data-quality-live]", timeline);
  const period = qualityTimelinePeriod;
  const previous = qualityTimelineRequests.get(output);
  const now = performance.now();
  if (previous?.period === period && (previous.pending || now - previous.at < 45000)) return;
  const same = previous?.period === period;
  const request = { period, pending: true, at: now, signature: same ? previous.signature : "" };
  qualityTimelineRequests.set(output, request);
  if (!same) {
    delete output.dataset.selectedTime;
    for (const button of $$("[data-cell-nav]", navigation)) button.disabled = true;
    $(".quality-interval-summary", timeline).innerHTML = qualityIntervalSummary();
    live.hidden = true;
    showLiveQuality(output);
    output.innerHTML = `<div class="quality-heatmap-empty muted">${esc(t("ls.loading"))}</div>`;
  }
  try {
    const data = await api("GET", `exit-availability/${encodeURIComponent(output.dataset.qualityExit)}/${period}`);
    if (!output.isConnected || qualityTimelineRequests.get(output) !== request) return;
    const signature = JSON.stringify([data.start, data.step, Math.floor(data.until / 60), data.intervals]);
    if (signature !== request.signature) {
      const index = Math.floor((Number(output.dataset.selectedTime) - data.start) / data.step);
      const retained = index >= 0 && index < data.intervals.length;
      if (!retained) delete output.dataset.selectedTime;
      const active = document.activeElement;
      const focusedNav = navigation.contains(active);
      const lastMeasured = data.intervals.findLastIndex(({ overall }) => overall.slice(1).some(Boolean));
      const latest = lastMeasured < 0 ? data.intervals.length - 1 : lastMeasured;
      const focusedCell = output.contains(active);
      paintQualityTimeline(output, timeline, data, latest, retained ? index : latest);
      if (focusedNav && active.disabled) {
        ($("[data-cell-nav]:enabled", navigation) || previousArrow).focus({ preventScroll: true });
      } else if (active === live && live.hidden) previousArrow.focus({ preventScroll: true });
      else if (focusedCell) $("[data-cell][tabindex='0']", output)?.focus({ preventScroll: true });
      request.signature = signature;
    }
  } catch (e) {
    if (
      output.isConnected &&
      qualityTimelineRequests.get(output) === request &&
      !(e instanceof AuthError) &&
      !request.signature
    )
      output.innerHTML = `<div class="quality-heatmap-empty muted">${esc(e.message)}</div>`;
  } finally {
    request.pending = false;
  }
}

function qualityCard({ row, tone }) {
  return `<div class="quality-card panel" data-tone="${tone}" data-exit="${esc(row.id)}"
    data-running="${!!row.probe_running}">
    <div class="quality-summary">
      <div class="quality-card-head">
        <span class="quality-name"><bdi>${esc(row.name)}</bdi>${row.owner ? `<small><bdi>${esc(row.owner)}</bdi></small>` : ""}</span>
        <span class="quality-chip quality-live-chip" data-tone="${tone}">${esc(qualityStatus(row, tone))}</span>
        <span class="quality-chip quality-history-chip" data-tone="idle">${esc(t("quality.timeline_history"))}</span>
      </div>
      <div class="quality-observation">
        ${qualityChecks(row)}
      </div>
      ${qualityTimeline(row)}
    </div>
  </div>`;
}

function qualityHistory(rows) {
  if (!rows.length) return `<div class="panel empty">${esc(t("quality.no_events"))}</div>`;
  const dayFormat = dateFmt({ weekday: "short", day: "numeric", month: "long" });
  const clockFormat = dateFmt({ hour: "2-digit", minute: "2-digit" });
  let day = "";
  return `<ol class="quality-events">${rows
    .map((event) => {
      const eventDate = new Date(event.at * 1000);
      const eventDay = dayFormat.format(eventDate);
      const dayHeading = day !== eventDay ? `<li class="quality-event-day">${esc(eventDay)}</li>` : "";
      day = eventDay;
      const tone = qualityTone(event);
      const label =
        event.signal === "endpoint"
          ? t(event.status === "stable" ? "quality.icmp_recovered" : "quality.icmp_loss")
          : event.status === "stable"
            ? t("quality.recovered")
            : exitQualityLabel(event.status);
      const { endpoint, tls, udp, latency_ms } = event.probe || {};
      const prior =
        event.previous &&
        (event.signal === "endpoint"
          ? t(event.previous === "stable" ? "quality.link_up" : "pool.attention")
          : exitQualityLabel(event.previous));
      const sampleTime = event.probe?.at;
      return (
        dayHeading +
        `<li class="quality-event" data-tone="${tone}">
        <div class="quality-event-head">
          <div class="quality-event-name"><bdi>${esc(event.name)}</bdi>
            ${event.owner ? `<small class="muted"><bdi>${esc(event.owner)}</bdi></small>` : ""}</div>
          <time datetime="${eventDate.toISOString()}">${esc(clockFormat.format(eventDate))}</time>
        </div>
        <div class="quality-event-context">
          <div class="quality-event-change">
            ${
              prior
                ? `<span class="quality-event-prior" title="${esc(t("quality.before_event"))}">${esc(prior)}</span>
                  <span class="journal-arrow" aria-hidden="true">→</span>`
                : ""
            }
            <span class="quality-chip">${esc(label)}</span>
          </div>
          ${sampleTime && qualityTime(sampleTime) !== qualityTime(event.at) ? sampleTimestamp(sampleTime) : ""}
        </div>
        ${
          endpoint || tls || udp?.some(Boolean) || latency_ms != null
            ? qualityMetrics(event.probe, event.status === "slow" ? ["latency"] : [])
            : `<p class="muted small quality-event-no-sample">${esc(t("quality.no_sample"))}</p>`
        }
      </li>`
      );
    })
    .join("")}</ol>`;
}

let selectedQualityExit = "";

function qualityRows() {
  return (S.exit_quality || [])
    .map((row) => ({ row, tone: qualityTone(row), key: row.id }))
    .sort(
      (a, b) =>
        a.row.name.localeCompare(b.row.name, LANG) ||
        (a.row.owner || "").localeCompare(b.row.owner || "", LANG) ||
        a.key.localeCompare(b.key)
    );
}

function qualityChoice({ row, tone, key }) {
  return `<button class="quality-choice" type="button" id="quality-pick-${esc(key)}"
    data-quality-pick="${esc(key)}" data-tone="${tone}" aria-pressed="${key === selectedQualityExit}">
      <span class="quality-choice-name"><bdi>${esc(row.name)}</bdi>
        ${row.owner ? `<small><bdi>${esc(row.owner)}</bdi></small>` : ""}</span>
      <span class="quality-choice-status">${esc(qualityStatus(row, tone))}</span>
    </button>`;
}

function openQualityPicker() {
  const rows = qualityRows();
  openModal(
    t("quality.pick_exit"),
    `
    <input id="quality-search" type="search" aria-label="${esc(t("quality.search"))}" placeholder="${esc(t("quality.search"))}">
    <div class="quality-search-list">${rows.map(qualityChoice).join("")}</div>
    <p id="quality-search-empty" class="muted small" hidden>${esc(t("quality.search_empty"))}</p>`
  );
  const field = $("#quality-search");
  const choices = $$(".quality-search-list [data-quality-pick]");
  for (const button of choices)
    button.onclick = () => {
      selectedQualityExit = button.dataset.qualityPick;
      closeModal();
      render();
      $("#quality-search-open")?.focus({ preventScroll: true });
    };
  field.oninput = () => {
    const query = field.value.trim().toLocaleLowerCase(LANG);
    let matches = 0;
    for (const [index, button] of choices.entries()) {
      const { name, owner } = rows[index].row;
      button.hidden = !`${name} ${owner || ""}`.toLocaleLowerCase(LANG).includes(query);
      if (!button.hidden) matches++;
    }
    $("#quality-search-empty").hidden = matches > 0;
  };
  field.focus();
}

function nodeHealthNotice() {
  const node = S.node_health;
  if (!node || !(node.service === "down" || node.status === "shared" || node.hold)) return "";
  const state = node.service === "ok" ? node.status : node.service;
  const paused = node.hold ? `<span class="quality-chip">${esc(t("node_health.hold"))}</span>` : "";
  const evidence =
    state === "shared"
      ? node.affected
        ? t("node_health.affected", { n: fmtNum(node.affected) })
        : t("node_health.note_shared")
      : "";
  return `<div class="node-notice panel" data-tone="${state === "down" ? "bad" : "warn"}">
    <div class="node-notice-main">
      <strong>${esc(t("node_health." + state))}</strong>${evidence ? `<span>${esc(evidence)}</span>` : ""}
    </div>${paused}
  </div>`;
}

function exitQualityOverview() {
  const priority = { bad: 0, warn: 1, ok: 2, idle: 3 };
  const rows = qualityRows();
  const selected =
    rows.find((item) => item.key === selectedQualityExit) ||
    rows.reduce((first, item) => (!first || priority[item.tone] < priority[first.tone] ? item : first), null);
  selectedQualityExit = selected?.key || "";
  let picker = "";
  if (rows.length > 3) {
    picker = `<div id="quality-picker" class="quality-picker-many">
      <span class="muted small">${esc(t("quality.exit_count", { n: fmtNum(rows.length) }))}</span>
      <button id="quality-search-open" class="btn sm" type="button">${esc(t("quality.pick_exit"))}</button>
    </div>`;
  } else if (rows.length > 1) {
    picker = `<div id="quality-picker" class="quality-picker" role="group" aria-label="${esc(t("quality.pick_exit"))}">
      ${rows.map(qualityChoice).join("")}</div>`;
  }
  return `<section id="exit-quality" class="section quality-overview">
    <div class="section-head"><h2>${esc(t("quality.title"))}</h2>
      <button id="exit-show-history" class="btn sm" type="button">${esc(t("quality.history_button"))}</button></div>
    <div class="node-notice-slot" role="status">${nodeHealthNotice()}</div>
    ${selected ? picker + qualityCard(selected) : `<div class="panel empty">${esc(t("bal.no_exits"))}</div>`}
  </section>`;
}

function patchQualityOverview(main, html) {
  const current = $("#exit-quality", main);
  if (!current) return false;
  const template = document.createElement("template");
  template.innerHTML = html;
  const next = $("#exit-quality", template.content);
  if (!next) return false;

  const replaceChanged = (selector, before, after) => {
    const old = $(selector, before);
    const updated = $(selector, after);
    if (old && updated && old.outerHTML !== updated.outerHTML) old.replaceWith(updated);
  };
  const picker = $("#quality-picker", current);
  const nextPicker = $("#quality-picker", next);
  if (
    picker?.className === "quality-picker" &&
    nextPicker?.className === "quality-picker" &&
    picker.children.length === nextPicker.children.length &&
    Array.from(picker.children).every((button, i) => button.id === nextPicker.children[i].id)
  ) {
    Array.from(picker.children).forEach((button, i) => {
      const updated = nextPicker.children[i];
      for (const attr of ["aria-pressed", "data-tone"]) {
        const value = updated.getAttribute(attr);
        if (button.getAttribute(attr) !== value) button.setAttribute(attr, value);
      }
      replaceChanged(".quality-choice-name", button, updated);
      replaceChanged(".quality-choice-status", button, updated);
    });
  } else if (picker || nextPicker) {
    if (!picker) $(".node-notice-slot", current).after(nextPicker);
    else if (!nextPicker) picker.remove();
    else if (picker.outerHTML !== nextPicker.outerHTML) picker.replaceWith(nextPicker);
  }
  const notice = $(".node-notice-slot", current);
  const nextNotice = $(".node-notice-slot", next);
  if (notice.innerHTML !== nextNotice.innerHTML) notice.innerHTML = nextNotice.innerHTML;
  const card = current.lastElementChild;
  const nextCard = next.lastElementChild;
  if (card.dataset.exit && card.dataset.exit === nextCard.dataset.exit) {
    for (const key of ["tone", "running"])
      if (card.dataset[key] !== nextCard.dataset[key]) card.dataset[key] = nextCard.dataset[key];
    replaceChanged(".quality-card-head", card, nextCard);
    if (card.dataset.historical !== "true")
      for (const selector of [".quality-topology", ".quality-stage-deck", ".quality-route-context"])
        replaceChanged(selector, card, nextCard);
  } else if (card.outerHTML !== nextCard.outerHTML) {
    card.replaceWith(nextCard);
  }
  replaceChanged(".section-head", current, next);
  const range = document.createRange();
  range.setStartBefore(main.firstChild);
  range.setEndBefore(current);
  range.deleteContents();
  while (template.content.firstChild !== next) current.before(template.content.firstChild);
  range.setStartAfter(current);
  range.setEndAfter(main.lastChild);
  range.deleteContents();
  next.remove();
  current.after(template.content);
  return true;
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
  const quality = exitQualityOverview();
  if (groupAdmin()) return quality + speed + ownedExitUsage() + journal;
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
        ? `<span>${esc(u.kind === "socks5" ? t("ov.socks_ms", { ms: h.latency_ms ?? "?" }) : t("ov.handshake", { ago: fmtHandshakeAge(h.handshake_age) }))}</span>`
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
  ${quality}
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
  fillQualityTimeline();
  const timelinePeriods = $("#quality-period");
  if (timelinePeriods)
    timelinePeriods.onclick = (event) => {
      const choice = event.target.closest("[data-period]");
      if (!choice || choice.getAttribute("aria-pressed") === "true") return;
      qualityTimelinePeriod = choice.dataset.period;
      for (const button of $$("[data-period]", timelinePeriods))
        button.setAttribute("aria-pressed", String(button === choice));
      fillQualityTimeline();
    };
  $("#overview-speed-window").onclick = async (event) => {
    const choice = event.target.closest("[data-period]");
    if (!choice || choice.getAttribute("aria-pressed") === "true") return;
    overviewSpeedMinutes = Number(choice.dataset.period);
    $$("#overview-speed-window [data-period]").forEach((button) =>
      button.setAttribute("aria-pressed", String(button === choice))
    );
    fillSpeedChart();
    await refresh();
  };
  $("#overview-peak-period").onclick = (event) => {
    const choice = event.target.closest("[data-period]");
    if (!choice || choice.getAttribute("aria-pressed") === "true") return;
    overviewPeakPeriod = choice.dataset.period;
    render();
    document.getElementById(choice.id)?.focus();
  };
  $("#exit-show-history").onclick = () => {
    const exits = S.exit_quality || [];
    const selected = exits.length > 1 ? exits.find((row) => row.id === selectedQualityExit) : null;
    openOverviewHistory("exit-history", t("quality.history"), qualityHistory, selected);
  };
  const qualitySearch = $("#quality-search-open");
  if (qualitySearch) qualitySearch.onclick = openQualityPicker;
  const qualityPicker = $("#quality-picker");
  if (qualityPicker) {
    qualityPicker.onclick = (event) => {
      const choice = event.target.closest("[data-quality-pick]");
      if (!choice || choice.dataset.qualityPick === selectedQualityExit) return;
      selectedQualityExit = choice.dataset.qualityPick;
      render();
      document.getElementById(choice.id)?.focus();
    };
  }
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
