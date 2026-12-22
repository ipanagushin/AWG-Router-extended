// Вкладка «Обзор».
"use strict";

const speedCharts = new WeakMap();
const overviewSpeedSnapshots = new WeakMap();
let overviewSpeedMinutes = 15;
let overviewSpeedSelection = 0;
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
  const fetched = S.speed_chart;
  const chart =
    fetched?.window === overviewSpeedMinutes * 60 ? fetched : overviewSpeedSnapshots.get(container) || fetched;
  const shown = chart ? chart.window / 60 : overviewSpeedMinutes;
  showPeriodSelection($("#overview-speed-window"), shown, overviewSpeedMinutes);
  const legend = $("#overview-speed-legend");
  const legendHtml = speedLegendHtml(!!chart?.average);
  if (legend.innerHTML !== legendHtml) legend.innerHTML = legendHtml;
  const reading = $("#client-speed-reading");
  const stampLabel = $("#overview-speed-stamp");
  if (!chart) {
    if (!container.firstChild) drawSpeedChart(container, { points: [], empty: "ls.loading" });
    return;
  }
  overviewSpeedSnapshots.set(container, chart);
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
    label: t(shown === 15 ? "speed.recent" : "speed.last_two_hours")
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

function showPeriodSelection(control, shown, requested = shown) {
  for (const button of $$("[data-period]", control)) {
    const period = button.dataset.period;
    button.setAttribute("aria-pressed", String(period === String(shown)));
    button.toggleAttribute("data-pending", shown !== requested && period === String(requested));
  }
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
    <div class="section-head"><h2>${esc(t("speed.title"))}</h2><button class="btn" data-goto="clients">${esc(t("tab.clients"))}</button></div>
    <div class="panel speed-layout">
      <div class="panel-pad speed-panel">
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
      <div class="panel-pad speed-panel">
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
  if (!usage || !S.upstreams.some((u) => u.scope !== "shared")) return "";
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
      <button class="btn" data-goto="exits">${esc(t("tab.exits"))}</button></div>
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
        <button type="button" id="balance-show-history" class="btn" data-icon="history">${esc(t("gj.history"))}</button>
        ${
          group
            ? ""
            : `
        <select id="balance-export-days" aria-label="${esc(t("gj.period"))}">
          ${[1, 7, 30].map((days) => `<option value="${days}" ${days === balanceExportDays ? "selected" : ""}>${esc(t("gj.days_" + days))}</option>`).join("")}
        </select>
          ${["jsonl", "csv"]
            .map(
              (kind) => `<a class="btn" data-balance-format="${kind}" download="balance-journal.${kind}"
          href="api/balance-journal/${kind}/${balanceExportDays}" aria-label="${esc(t("gj.download", { format: kind.toUpperCase() }))}">${kind.toUpperCase()}</a>`
            )
            .join("")}`
        }
      </div>
    </div>
    <div class="panel panel-pad balance-journal">${balanceJournalList(recent)}</div>
  </section>`;
}

function balanceJournalList(rows) {
  const group = groupAdmin();
  const date = dateFmt({ weekday: "short", day: "numeric", month: "long" });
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
    ? `<ol class="event-list">${rows
        .map((e) => {
          const stamp = new Date(e.at * 1000);
          const label = date.format(stamp);
          const heading = day === label ? "" : `<li class="event-day">${esc(label)}</li>`;
          day = label;
          return (
            heading +
            `<li class="event-row journal-entry" data-result="${esc(e.status)}">
        <div class="journal-identity"><div class="journal-client">${client(e)}</div>
          <time class="event-time" datetime="${stamp.toISOString()}">${esc(clock.format(stamp))}</time></div>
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
        <span class="quality-chip journal-result">${esc(t("gj." + e.status))}</span>
      </li>`
          );
        })
        .join("")}</ol>`
    : `<p class="journal-empty muted">${esc(t("gj.empty"))}</p>`;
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
      <button type="button" aria-pressed="true" data-history-filter="all"><bdi>${esc(t("quality.all_exits"))}</bdi></button>
      <button type="button" aria-pressed="false" data-history-filter="selected" title="${esc(exit.name)}">${exitNameHtml(exit.name, exit.scope === "shared" ? "shared" : null)}</button>
    </div>`
        : ""
    }<div id="balance-history-rows" class="journal-history${endpoint === "exit-history" ? " quality-history-rows" : ""}"></div>`,
    `
    <span id="balance-history-status" class="small muted left" role="status"></span>
    <button class="btn" id="balance-history-prev" disabled>${esc(t("gj.history_prev"))}</button>
    <button class="btn" id="balance-history-next" disabled>${esc(t("gj.history_next"))}</button>`
  );
  const output = $("#balance-history-rows"),
    status = $("#balance-history-status");
  const previous = $("#balance-history-prev"),
    next = $("#balance-history-next"),
    dialog = $("#modal");
  const footer = status.closest(".modal-foot");
  let page = 1,
    snapshot = 0,
    more = false,
    sequence = 0,
    filtered = false;
  const load = async (target, reset = false) => {
    const request = ++sequence;
    previous.disabled = next.disabled = true;
    if (reset) {
      snapshot = 0;
      page = 1;
      more = false;
      footer.hidden = true;
      output.innerHTML = `<p class="journal-empty muted" role="status">${esc(t("ls.loading"))}</p>`;
    }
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
      footer.hidden = page === 1 && !more;
      output.closest(".modal-body").scrollTop = 0;
    } catch (e) {
      if (request !== sequence || !output.isConnected || !dialog.open || e instanceof AuthError) return;
      if (!snapshot) {
        output.innerHTML = `<p class="err">${esc(e.message)}</p><button class="btn" type="button">${esc(t("btn.retry"))}</button>`;
        $("button", output).onclick = () => load(target, true);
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
      load(1, true);
    };
  load(1, true);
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
  if (row.condition === "checking") return "idle";
  if (["slow", "lossy", "attention"].includes(row.status) || row.condition === "udp_unknown") return "warn";
  if (["loaded", "node_loaded"].includes(row.condition)) return "loaded";
  if (row.status === "stable") return "ok";
  return "idle";
}

function qualityProbe(protocol, [tone, value], details) {
  return `<div class="quality-probe" data-protocol="${esc(protocol)}" data-tone="${tone}">
    <strong class="quality-probe-name"><bdi>${esc(protocol)}</bdi></strong>
    <span class="quality-probe-state"><i aria-hidden="true"></i>${esc(value)}</span>
    ${details ? `<div class="quality-probe-values">${details}</div>` : ""}
  </div>`;
}

function qualityReading(pairs, slow = false, warningOnly = false) {
  const measured = pairs.filter(Boolean);
  if (!measured.length) return ["idle", t("quality.no_sample")];
  if (measured.every(([replies]) => !replies)) return [warningOnly ? "warn" : "bad", t("quality.no_reply")];
  if (measured.some(([replies, sent]) => replies < sent)) return ["warn", t("quality.partial_reply")];
  return slow ? ["warn", t("pool.slow")] : ["ok", t("quality.link_up")];
}

function qualityTransport(transport, historical = false) {
  if (!transport) return "";
  const { kind, state, at } = transport;
  const socks = kind === "socks5";
  const up = state === "up";
  const failed = ["stale", "down", "error"].includes(state);
  const tone = up ? "ok" : failed ? "bad" : "idle";
  let label = "pool.checking";
  if (up) label = socks ? "quality.link_up" : "quality.handshake";
  else if (failed) label = socks ? "quality.no_reply" : at ? "quality.handshake_stale" : "quality.no_handshake";
  const stamp = at ? qualityTime(at, historical || !socks) : "";
  const details = at
    ? `<time datetime="${new Date(at * 1000).toISOString()}" title="${esc(stamp)}">${esc(historical ? stamp : socks ? fmtAge(S.now - at) : fmtHandshakeAge(S.now - at))}</time>`
    : "";
  return qualityProbe(socks ? "SOCKS5" : "AWG", [tone, t(label)], details);
}

const QUALITY_ROUTE_ICONS = {
  router: `<rect x="3" y="11" width="18" height="9" rx="2" />
    <path d="M6 4v7M18 4v7M7 15.5h.01M10.5 15.5h.01M14 15.5h3" />`,
  exit: `<rect x="3" y="4" width="18" height="6.5" rx="1.75" />
    <rect x="3" y="13.5" width="18" height="6.5" rx="1.75" />
    <path d="M7 7.25h.01M7 16.75h.01M12 7.25h5M12 16.75h5" />`,
  resource: `<circle cx="12" cy="12" r="9" />
    <path d="M3 12h18M12 3c5 5 5 13 0 18-5-5-5-13 0-18Z" />`
};

function qualityTopology(row, tls, udp) {
  const { service = "starting", status, hold } = S.node_health || {};
  const unconfirmed = ["idle", "quality.route_unconfirmed"];
  const nodeWarning = hold || (status && !["ok", "checking", "partial"].includes(status));
  const router =
    service === "down"
      ? ["bad", "pool.unavailable"]
      : service !== "ok"
        ? ["idle", "pool.checking"]
        : nodeWarning
          ? ["warn", "pool.attention"]
          : ["ok", "pool.available"];

  let exit = row.status === "disabled" ? ["idle", "bal.off"] : unconfirmed;
  let resources = unconfirmed;
  if (service === "ok" && !["disabled", "monitor_unavailable"].includes(row.status)) {
    if (row.status === "transport_down") {
      exit = ["bad", "pool.unavailable"];
    } else {
      const responds =
        row.transport?.state === "up" || row.probe?.tls?.[0] > 0 || row.probe?.udp?.some((pair) => pair?.[0] > 0);
      if (responds) exit = ["ok", "quality.link_up"];

      if (row.condition === "checking") resources = ["idle", "pool.checking"];
      else if (tls === "bad" && ["bad", "idle"].includes(udp)) {
        if (hold || status === "shared") resources = unconfirmed;
        else resources = ["bad", "quality.no_reply"];
      } else if (row.condition === "udp_unknown") resources = ["warn", "pool.udp_unknown"];
      else if (row.issues?.includes("latency")) resources = ["warn", "pool.slow"];
      else if (["warn", "bad"].includes(tls)) resources = ["warn", "quality.partial_reply"];
      else if (tls === "ok" || udp === "ok") resources = ["ok", "quality.link_up"];
    }
  }

  const node = (kind, label, [tone, state], linkTone) => {
    const body = `
      <span class="quality-node" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"
          stroke-linejoin="round" focusable="false">${QUALITY_ROUTE_ICONS[kind]}</svg>
      </span>
      <span class="quality-route-name">${esc(t(label))}</span>
      <small class="quality-route-state">${esc(t(state))}</small>`;
    return `<li class="quality-route-point" data-tone="${tone}">
      ${kind === "router" ? `<button type="button" class="quality-node-action" id="node-health-details" aria-haspopup="dialog">${body}</button>` : body}
      ${linkTone ? `<i class="quality-route-link" data-tone="${linkTone}" aria-hidden="true"></i>` : ""}
    </li>`;
  };
  return `<ol class="quality-topology" role="list" aria-label="${esc(t("gj.route"))}">
    ${node("router", "node_health.title", router, exit[0])}
    ${node("exit", "quality.route_exit", exit, resources[0])}
    ${node("resource", "quality.route_resources", resources)}
  </ol>`;
}

function qualityLoad(load) {
  if (!load || groupAdmin()) return "";
  const parts = [];
  for (const [label, value] of [
    ["CPU", load.cpu],
    ["softirq", load.softirq],
    ["steal", load.steal]
  ]) {
    if (Number.isFinite(value)) parts.push(`${label} ${fmtNum(value)}%`);
  }
  for (const [label, value] of [
    ["RX", load.rx_mbps],
    ["TX", load.tx_mbps]
  ]) {
    if (Number.isFinite(value)) parts.push(`${label} ${fmtNum(value)} ${t("u.mbps")}`);
  }
  for (const [label, value] of [
    ["RX", load.rx_pps],
    ["TX", load.tx_pps]
  ]) {
    if (Number.isFinite(value)) parts.push(`${label} ${fmtNum(value)} ${t("sy.pps")}`);
  }
  if (load.baseline_ms != null) parts.push(t("quality.baseline", { n: fmtNum(load.baseline_ms) }));
  if (load.threshold_ms != null) parts.push(t("quality.threshold", { n: fmtNum(load.threshold_ms) }));
  for (const key of ["rx_drops", "tx_drops", "rx_errors", "tx_errors", "softnet_drops", "time_squeeze", "backlog"]) {
    if (load[key]) parts.push(`${key.replace("_", " ")} ${fmtNum(load[key])}`);
  }
  if (!parts.length) return "";
  return `<details class="quality-load-details"><summary class="small muted">${esc(t("quality.diagnostics"))}</summary>
  <div class="quality-load" title="${esc(t("quality.load_help"))}">
    ${typeof load.high === "boolean" ? `<strong>${esc(t(load.high ? "quality.loaded" : "quality.normal_load"))}</strong>` : ""}
    ${parts.map((v) => `<bdi>${esc(v)}</bdi>`).join("")}
  </div></details>`;
}

function qualityReplyLabel(probe, protocol, state) {
  if (state[1] !== t("quality.partial_reply") || !probe?.repeated) return state;
  return ["warn", t(probe?.repeated?.includes(protocol) ? "quality.repeat_miss" : "quality.single_miss")];
}

function openNodeHealth() {
  const node = S.node_health || {};
  const service = node.service || "starting";
  const status = service === "ok" ? node.status || "checking" : service;
  const serviceTone = service === "ok" ? "ok" : service === "down" ? "bad" : "idle";
  const tone =
    service !== "ok"
      ? serviceTone
      : ["ok", "partial"].includes(status)
        ? "ok"
        : status === "checking"
          ? "idle"
          : "warn";
  const targets = (node.tls_targets || S.exit_probe_targets || []).map((ip, index) => {
    const ms = node.tls_ms?.[index];
    const targetState = qualityReading([ms === undefined ? null : [ms === null ? 0 : 1, 1]]);
    return qualityProbe(`${ip}:443`, targetState, qualityLatency(ms));
  });
  openModal(
    t("node_health.title"),
    `<div class="node-health-detail">
      <div class="node-health-summary">
        <span class="state quality-state" data-tone="${tone}"><i class="dot" aria-hidden="true"></i>${esc(t("node_health." + status))}</span>
        ${node.at ? sampleTimestamp(node.at) : ""}
      </div>
      ${status === "ok" ? "" : `<p>${esc(t("node_health.reason_" + status))}</p>`}
      ${node.hold ? `<p class="warn-text"><strong>${esc(t("node_health.hold"))}</strong>${node.affected ? ` · ${esc(t("node_health.affected", { n: fmtNum(node.affected) }))}` : ""}</p>` : ""}
      ${qualityLoad(node.load)}
      <div class="node-health-readings">
        ${qualityProbe("AWG", [serviceTone, t("node_health.service_" + service)], "")}
        ${qualityProbe(t("node_health.direct_tls_label"), qualityReplyLabel({ repeated: node.repeated ? ["tls"] : [] }, "tls", qualityReading([node.tls])), (node.tls ? qualityReplies(node.tls) : "") + qualityLatency(node.max_latency_ms, "node_health.slowest_latency"))}
      </div>
      ${targets.length ? `<section class="node-health-targets quality-stage"><h4>${esc(t("node_health.direct_targets"))}</h4>${targets.join("")}</section>` : ""}
      <details class="node-health-method">
        <summary>${esc(t("node_health.method_title"))}</summary>
        <p>${esc(t("node_health.method_direct"))}${node.check_interval ? ` ${esc(t("node_health.method_frequency", { n: fmtNum(node.check_interval) }))}` : ""}</p>
        <p>${esc(t("node_health.method_shared"))}</p>
        ${node.hold ? `<p>${esc(t("node_health.hold_help"))}</p>` : ""}
      </details>
    </div>`
  );
}

function qualityLatency(ms, label = "quality.latency") {
  if (ms == null) return "";
  const delay = esc(t("probe.ms", { n: ms }));
  const description = esc(t(label));
  return `<bdi class="quality-latency" title="${description}" aria-label="${description} · ${delay}">${delay}</bdi>`;
}

function qualityChecks(row, historical = false) {
  const { tls, udp, latency_ms, udp_loss_pct } = row.probe || {};
  const direct = row.icmp_probe || row.probe;
  const endpoint = direct?.endpoint;
  const icmp = qualityReading([endpoint], false, true);
  const tlsWorking = tls && tls[0] === tls[1];
  const tlsState = qualityReading([tls], row.issues?.includes("latency"));
  const udpState =
    row.udp_enabled === false ? ["idle", t("quality.udp_off")] : qualityReading(udp || [], false, tlsWorking);
  const latency = qualityLatency(latency_ms);

  const loss = (percent) => (percent > 0 ? `<small>${esc(qualityLoss(percent))}</small>` : "");
  const icmpDetails = endpoint
    ? qualityReplies(endpoint) +
      qualityLatency(direct.endpoint_ms, "quality.icmp") +
      loss(direct.endpoint_loss_pct) +
      (direct.at ? sampleTimestamp(direct.at) : "")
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
  const node = historical ? null : S.node_health;
  const nodeState = node?.tls
    ? qualityReplyLabel({ repeated: node.repeated ? ["tls"] : [] }, "tls", qualityReading([node.tls]))
    : null;
  return `${historical ? "" : qualityTopology(row, tlsState[0], udpState[0])}
  <div class="quality-stage-deck">
    ${nodeState ? qualityProbe(t("node_health.direct_tls_label"), nodeState, qualityLatency(node.latency_ms, "quality.direct_fastest") + sampleTimestamp(node.at)) : ""}
    <section class="quality-stage">
      <h4>${esc(t("quality.to_exit"))}</h4>
      ${qualityTransport(row.transport, historical)}
      ${qualityProbe("ICMP", icmp, icmpDetails)}
    </section>
    <section class="quality-stage">
      <h4>${esc(t("quality.through_exit"))}</h4>
      ${qualityProbe("TLS", qualityReplyLabel(row.probe, "tls", tlsState), (tls ? qualityReplies(tls) : "") + latency)}
      ${qualityProbe("UDP", qualityReplyLabel(row.probe, "udp", udpState), udpDetails + udpLoss)}
    </section>
    ${qualityLoad(row.load)}
  </div>`;
}

function qualityStatus(row, tone) {
  if (row.status === "stable" && row.condition) return t("pool." + row.condition);
  return tone === "bad" && row.status !== "transport_down" ? t("pool.unavailable") : exitQualityLabel(row.status);
}

function qualityStateHtml(row, tone = qualityTone(row)) {
  return `<span class="state quality-state" data-tone="${tone}"><i class="dot" aria-hidden="true"></i>${esc(qualityStatus(row, tone))}</span>`;
}

function sampleTimestamp(at) {
  return `<time datetime="${new Date(at * 1000).toISOString()}">${esc(t("quality.last_check"))} ${esc(qualityTime(at))}</time>`;
}

let qualityTimelinePeriod = "hour";
const qualityTimelineRequests = new WeakMap();
const qualityDetailRequests = new WeakMap();
const qualitySignalStates = [
  "quality.no_sample",
  "quality.timeline_normal",
  "quality.timeline_warning",
  "quality.timeline_failed"
];

function availabilitySegments({ checks, aggregated }) {
  const values = checks || aggregated;
  const extra = checks && aggregated && 1 + aggregated.findLastIndex(Boolean);
  return `<span class="availability-segments" aria-hidden="true"${extra > 1 ? ` data-extra="${extra}"` : ""}>${
    values
      ? values.map((n, i) => (n ? `<i data-state="${i + 1}" style="--share:${Number(n)}"></i>` : "")).join("")
      : '<i data-state="0"></i>'
  }</span>`;
}

function availabilityDescription({ checks, aggregated, sample }) {
  const states = qualitySignalStates.slice(1).filter((_, i) => checks?.[i] || aggregated?.[i]);
  if (!states.length && sample) return t("pool.checking");
  return (states.length ? states : ["quality.no_sample"]).map((label) => t(label)).join(" · ");
}

function qualityIntervalProtocols() {
  return [t("quality.timeline_transport"), "ICMP", "TLS", "UDP"];
}

function qualityIntervalSignal(entry, index, state) {
  if (state === 3) return "quality.no_reply";
  if (state === 2 && index === 2) {
    if (entry.slow) return "pool.slow";
    if (entry.summary) return "quality.timeline_warning";
  }
  return state === 2 ? "quality.timeline_loss" : qualitySignalStates[state];
}

function qualityIntervalCauses(entry) {
  const protocols = qualityIntervalProtocols();
  const causes = new Map();
  for (const [i, signal] of (entry.signals || []).entries()) {
    if (signal < 2) continue;
    const protocol = i === 2 ? "tls" : i === 3 ? "udp" : null;
    const label =
      protocol && signal === 2 && !entry.slow && !entry.summary && entry.sample?.probe?.repeated
        ? entry.sample.probe.repeated.includes(protocol)
          ? "quality.repeat_miss"
          : "quality.single_miss"
        : qualityIntervalSignal(entry, i, signal);
    const names = causes.get(label) || [];
    names.push(protocols[i]);
    causes.set(label, names);
  }
  return Array.from(causes, ([label, names]) => `${names.join(", ")} · ${t(label)}`);
}

function qualityIntervalDetails(entry) {
  if (entry.sample?.probe) return qualityChecks(entry.sample, true);
  const protocols = qualityIntervalProtocols();
  const readings = (entry.signals || [])
    .map((state, index) => {
      if (!state) return "";
      const tone = ["idle", "ok", "warn", "bad"][state];
      return qualityProbe(protocols[index], [tone, t(qualityIntervalSignal(entry, index, state))], "");
    })
    .join("");
  return `<p class="muted small">${esc(t("quality.timeline_summary_only"))}</p>
    ${readings ? `<div class="quality-interval-signals">${readings}</div>` : ""}`;
}

function qualityIntervalLog(body, entries, period, limit, retainOpen = true) {
  if (!entries.some((entry) => entry.state || entry.sample)) {
    body.textContent = t("quality.no_sample");
    return;
  }
  const time = dateFmt({ hour: "2-digit", minute: "2-digit" });
  const precise = dateFmt({ hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const date = (at) => new Date(at * 1000);
  const open = retainOpen
    ? new Set($$("details[data-interval-row][open]", body).map((el) => el.dataset.intervalRow))
    : new Set();
  const focused =
    retainOpen && body.contains(document.activeElement)
      ? document.activeElement.closest("details[data-interval-row]")?.dataset.intervalRow
      : null;
  const rows = [];
  for (const entry of entries) {
    const causes = qualityIntervalCauses(entry);
    if (entry.sample?.condition) causes.unshift(t("pool." + entry.sample.condition));
    else if (!entry.state && entry.sample) causes.unshift(t("pool.checking"));
    const measured = Number.isFinite(entry.latency_ms);
    const threshold = entry.sample?.threshold_ms;
    const overLimit = measured && !!(entry.slow || entry.sample?.issues?.includes("latency"));
    const latencyKey = period === "hour" ? entry.latency_ms : measured;
    const previous = rows.at(-1);
    const key = JSON.stringify([entry.state, !!entry.summary, causes, latencyKey, overLimit, threshold]);
    if (!entry.sample?.load && !previous?.sample?.load && !causes.length && entry.state < 2 && key === previous?.key) {
      previous.until = entry.until ?? entry.at;
      if (measured) {
        previous.minLatency = Math.min(previous.minLatency, entry.latency_ms);
        previous.maxLatency = Math.max(previous.maxLatency, entry.latency_ms);
      }
    } else rows.push({ ...entry, causes, key, overLimit, minLatency: entry.latency_ms, maxLatency: entry.latency_ms });
  }
  const byLoad = (groupAdmin() ? [] : [false, true])
    .map((high) => {
      const checks = entries.filter((entry) => entry.sample?.load?.high === high && entry.state);
      if (!checks.length) return "";
      const ok = checks.filter((entry) => entry.state === 1).length;
      return `<span>${esc(t(high ? "quality.loaded" : "quality.normal_load"))} · ${esc(t("quality.timeline_normal"))} <bdi>${fmtNum(ok)}/${fmtNum(checks.length)}</bdi></span>`;
    })
    .join("");
  body.innerHTML = `${byLoad ? `<div class="quality-load" title="${esc(t("quality.load_help"))}">${byLoad}</div>` : ""}<ol class="quality-interval-log">${rows
    .slice(0, limit)
    .map((row) => {
      const { at, until, state, causes, summary, minLatency, maxLatency, overLimit } = row;
      const start = date(at);
      const end = until == null ? null : date(until);
      const format = end && period === "day" && time.format(start) !== time.format(end) ? time : precise;
      const stamp = end ? format.formatRange(start, end) : precise.format(start);
      const outcome = state;
      const label = t(!state && row.sample ? "pool.checking" : qualitySignalStates[state]);
      const delay =
        minLatency == null
          ? ""
          : t("probe.ms", {
              n: maxLatency,
              nText: minLatency === maxLatency ? undefined : `${fmtNum(minLatency)}-${fmtNum(maxLatency)}`
            });
      const threshold = row.sample?.threshold_ms;
      const latencyHint =
        overLimit && threshold != null
          ? t("quality.latency_over_limit", { n: fmtNum(threshold) })
          : t("quality.latency");
      const heading = `
        <bdi class="quality-interval-time">${esc(stamp)}</bdi>
        <span class="quality-interval-outcome" data-outcome="${outcome}">
          <i data-state="${outcome}" aria-hidden="true"></i>
          <span class="quality-interval-causes">${causes.length ? `<span class="sr-only">${esc(label)} </span>${causes.map((cause) => `<span>${esc(cause)}</span>`).join("")}` : esc(label)}${summary ? ` <small>${esc(t("quality.timeline_recorded_signals"))}</small>` : ""}</span>
        </span>
        ${delay ? `<bdi class="quality-interval-latency${overLimit ? " warn-text" : ""}" title="${esc(latencyHint)}">${esc(delay)}</bdi>` : ""}`;
      if (state < 2 && !row.sample?.load && !causes.length)
        return `<li><div class="quality-interval-row">${heading}</div></li>`;
      const id = `${at}:${state}:${summary ? "summary" : "sample"}`;
      return `<li><details data-interval-row="${esc(id)}" ${open.has(id) ? "open" : ""}>
        <summary class="quality-interval-row">${heading}<i class="quality-interval-chevron" aria-hidden="true"></i></summary>
        <div class="quality-interval-details">${qualityIntervalDetails(row)}</div>
      </details></li>`;
    })
    .join(
      ""
    )}</ol>${rows.length > limit ? `<button type="button" class="btn quality-interval-more">${esc(t("tab.more"))}</button>` : ""}`;
  if (focused) {
    $$("details[data-interval-row]", body)
      .find((el) => el.dataset.intervalRow === focused)
      ?.querySelector("summary")
      ?.focus({ preventScroll: true });
  }
  const more = $(".quality-interval-more", body);
  if (more)
    more.onclick = () => {
      qualityIntervalLog(body, entries, period, limit + 8);
      const row = $$(".quality-interval-log > li", body)[limit];
      const target = $("summary", row) || row;
      if (target === row) target.tabIndex = -1;
      target.focus();
    };
}

async function fillQualityInterval(body, exit, { period, stamp, version, range, nodeHold, retain }) {
  const key = `exit-availability/${encodeURIComponent(exit)}/${period}/${stamp}`;
  const previous = qualityDetailRequests.get(body);
  const threshold = S.exit_latency_threshold;
  if (previous?.key === key && (previous.pending || (previous.version === version && previous.threshold === threshold)))
    return;
  const request = { key, version, threshold, pending: true };
  qualityDetailRequests.set(body, request);
  const describe = () => {
    $(".quality-interval-date", body.parentElement).innerHTML = `<strong><bdi>${esc(range)}</bdi></strong>`;
    $(".node-interval-note", body.parentElement).hidden = !nodeHold;
  };
  if (previous?.key !== key) {
    body.setAttribute("aria-busy", "true");
    if (!retain || !body.dataset.intervalKey) {
      describe();
      body.innerHTML = `<p class="quality-interval-loading" role="status">${esc(t("ls.loading"))}</p>`;
      delete body.dataset.intervalKey;
    }
  }
  try {
    const entries = await api("GET", key, undefined, STATE_TIMEOUT_MS);
    if (!body.isConnected || qualityDetailRequests.get(body) !== request) return;
    const sameInterval = body.dataset.intervalKey === key;
    const limit = sameInterval ? Math.max($$(".quality-interval-log > li", body).length, 8) : 8;
    const focused = body.contains(document.activeElement);
    describe();
    qualityIntervalLog(body, entries, period, limit, sameInterval);
    body.dataset.intervalKey = key;
    if (focused && document.activeElement === document.body) {
      const restore = $(".quality-interval-more", body) || $(".quality-interval-close", body.parentElement);
      restore.focus({ preventScroll: true });
    }
  } catch (e) {
    if (body.isConnected && qualityDetailRequests.get(body) === request && !(e instanceof AuthError)) {
      describe();
      body.textContent = t("quality.exit_summary_unavailable");
      body.removeAttribute("aria-busy");
      delete body.dataset.intervalKey;
      qualityDetailRequests.delete(body);
    }
  } finally {
    request.pending = false;
    if (qualityDetailRequests.get(body) === request) body.removeAttribute("aria-busy");
  }
}

function qualityTimeline(row) {
  return `<section class="quality-timeline" aria-labelledby="quality-timeline-title">
    <div class="quality-timeline-head"><h3 id="quality-timeline-title" tabindex="-1">${esc(t("quality.timeline"))}</h3>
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
        <div class="seg speed-period quality-heatmap-nav">
          <button type="button" data-cell-nav="-1" aria-label="${esc(t("quality.timeline_previous"))}" title="${esc(t("quality.timeline_previous"))}" disabled></button>
          <button type="button" data-cell-nav="1" aria-label="${esc(t("quality.timeline_next"))}" disabled></button>
        </div>
      </div>
    </div>
    <div id="quality-timeline-data" data-quality-exit="${esc(row.id)}"></div>
    <div class="quality-timeline-footer">
      <ul class="quality-timeline-legend">
        ${qualitySignalStates
          .map((label, state) => `<li><i data-state="${state}" aria-hidden="true"></i>${esc(t(label))}</li>`)
          .join("")}
      </ul>
    </div>
    <div class="quality-interval-summary" hidden>
      <div class="quality-interval-date"></div>
      <button type="button" class="icon-btn quality-interval-close" aria-label="${esc(t("btn.close"))}" title="${esc(t("btn.close"))}">✕</button>
      <div class="node-interval-note" hidden>${esc(t("node_health.timeline_hold"))}</div>
      <div class="quality-interval-body"></div>
    </div>
    <span class="sr-only quality-interval-announcement" role="status"></span>
  </section>`;
}

function paintQualityTimeline(output, timeline, data, selected) {
  const { start, step, resolution, intervals, until } = data;
  const latest = intervals.length - 1;
  const time = dateFmt({ hour: "2-digit", minute: "2-digit" });
  const shortDateTime = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  const dateTime = dateFmt(shortDateTime);
  const preciseTime = dateFmt({ ...shortDateTime, second: "2-digit" });
  const dateAt = (index) => new Date((start + index * step) * 1000);
  const endAt = (index) => new Date(Math.min(until, start + (index + 1) * step) * 1000);
  const interval = (index) => {
    const end = endAt(index);
    const format = step === resolution || end.getSeconds() ? preciseTime : dateTime;
    return format.formatRange(dateAt(index), end);
  };
  output.innerHTML = `<div class="quality-heatmap">
    <div class="quality-heatmap-columns" role="group" aria-label="${esc(t("quality.timeline"))}">
      ${intervals
        .map((slot, index) => {
          const label = [
            interval(index),
            index === latest && t("quality.timeline_open"),
            availabilityDescription(slot),
            slot.node_hold && t("node_health.timeline_hold")
          ]
            .filter(Boolean)
            .join(" · ");
          return `<button type="button" class="quality-heatmap-column" data-cell="${index}" tabindex="-1"
          ${index === latest ? 'aria-current="time"' : ""}
          data-node-hold="${!!slot.node_hold}"
          aria-pressed="false" aria-label="${esc(label)}" title="${esc(label)}">${availabilitySegments(slot)}</button>`;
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
  const body = $(".quality-interval-body", summary);
  const announcement = $(".quality-interval-announcement", timeline);
  const select = (index, announce = false) => {
    selected = index;
    const cursor = index ?? latest;
    if (index === null) delete output.dataset.selectedTime;
    else output.dataset.selectedTime = String(start + index * step);
    for (const [i, button] of buttons.entries()) {
      button.tabIndex = i === cursor ? 0 : -1;
      button.setAttribute("aria-pressed", String(i === index));
    }
    previous.disabled = cursor === 0;
    next.disabled = cursor === latest;
    const retain = !summary.hidden;
    summary.hidden = index === null;
    if (index !== null)
      fillQualityInterval(body, output.dataset.qualityExit, {
        period: step === resolution ? "hour" : "day",
        stamp: start + index * step,
        version: index === latest ? until : null,
        range: interval(index),
        nodeHold: intervals[index].node_hold,
        retain
      });
    if (announce) announcement.textContent = buttons[cursor].getAttribute("aria-label");
  };
  const close = () => {
    select(null, true);
    buttons[latest].focus({ preventScroll: true });
  };
  const move = (offset) => {
    const cursor = selected ?? latest;
    const target = Math.min(latest, Math.max(0, cursor + offset));
    if (target !== cursor) select(target === latest ? null : target, true);
    return target;
  };
  previous.onclick = () => {
    move(-1);
    if (previous.disabled) next.focus({ preventScroll: true });
  };
  next.onclick = () => {
    move(1);
    if (next.disabled) previous.focus({ preventScroll: true });
  };
  $(".quality-interval-close", summary).onclick = close;
  timeline.onkeydown = (event) => {
    if (event.key !== "Escape" || summary.hidden) return;
    event.preventDefault();
    event.stopPropagation();
    close();
  };
  select(selected);
  const columns = $(".quality-heatmap-columns", output);
  columns.onclick = (event) => {
    const button = event.target.closest("[data-cell]");
    if (!button) return;
    const index = Number(button.dataset.cell);
    if (index === selected) close();
    else select(index, true);
  };
  columns.onkeydown = (event) => {
    const movement = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!movement) return;
    event.preventDefault();
    const direction = getComputedStyle(columns).direction === "rtl" ? -1 : 1;
    buttons[move(movement * direction)].focus({ preventScroll: true });
  };
}

async function fillQualityTimeline() {
  const output = $("#quality-timeline-data");
  if (!output) return;
  const timeline = output.closest(".quality-timeline");
  const navigation = $(".quality-heatmap-nav", timeline);
  const control = $("#quality-period", timeline);
  const summary = $(".quality-interval-summary", timeline);
  const previousArrow = $("[data-cell-nav='-1']", navigation);
  const period = qualityTimelinePeriod;
  const previous = qualityTimelineRequests.get(output);
  const now = performance.now();
  const probeAt = S.exit_quality?.find((exit) => exit.id === output.dataset.qualityExit)?.probe?.at;
  const threshold = S.exit_latency_threshold;
  const received = previous?.waitingSince != null && probeAt >= previous.waitingSince && probeAt !== previous.probeAt;
  if (
    previous?.period === period &&
    (previous.pending || (previous.threshold === threshold && !received && now - previous.at < 45000))
  )
    return;
  const shown = output.dataset.period;
  const switching = shown !== period;
  const request = { period, threshold, pending: true, at: now, probeAt, signature: previous?.signature };
  qualityTimelineRequests.set(output, request);
  if (switching) output.setAttribute("aria-busy", "true");
  else output.removeAttribute("aria-busy");
  showPeriodSelection(control, shown || period, period);
  if (!shown) output.innerHTML = `<div class="quality-heatmap-empty muted" role="status">${esc(t("ls.loading"))}</div>`;
  try {
    const data = await api(
      "GET",
      `exit-availability/${encodeURIComponent(output.dataset.qualityExit)}/${period}`,
      undefined,
      STATE_TIMEOUT_MS
    );
    if (!output.isConnected || qualityTimelineRequests.get(output) !== request) return;
    const open = data.intervals.at(-1);
    if (!open.checks && !open.aggregated) request.waitingSince = data.start + (data.intervals.length - 1) * data.step;
    const signature = JSON.stringify([data.start, data.step, Math.floor(data.until / 60), data.intervals, threshold]);
    if (switching || signature !== request.signature) {
      const index = Math.floor((Number(output.dataset.selectedTime) - data.start) / data.step);
      const retained = !switching && index >= 0 && index < data.intervals.length;
      const active = document.activeElement;
      const focusedNav = navigation.contains(active);
      const focusedCell = output.contains(active);
      paintQualityTimeline(output, timeline, data, retained ? index : null);
      if (focusedNav && active.disabled) {
        ($("[data-cell-nav]:enabled", navigation) || previousArrow).focus({ preventScroll: true });
      } else if (focusedCell || (summary.contains(active) && summary.hidden))
        $("[data-cell][tabindex='0']", output)?.focus({ preventScroll: true });
      request.signature = signature;
    }
    output.dataset.period = period;
    showPeriodSelection(control, period);
  } catch (e) {
    if (!output.isConnected || qualityTimelineRequests.get(output) !== request || e instanceof AuthError) return;
    if (switching) request.at = -Infinity;
    if (!shown) output.innerHTML = `<div class="quality-heatmap-empty muted" role="status">${esc(e.message)}</div>`;
    else if (switching) {
      qualityTimelinePeriod = shown;
      showPeriodSelection(control, shown);
      toast(e.message, true);
    }
  } finally {
    request.pending = false;
    if (qualityTimelineRequests.get(output) === request) output.removeAttribute("aria-busy");
  }
}

function qualityCard({ row, tone }) {
  return `<div class="quality-card" data-tone="${tone}" data-exit="${esc(row.id)}"
    data-running="${!!row.probe_running}">
    <div class="quality-summary">
      <div class="quality-card-head">
        <h3 class="quality-name">${exitNameHtml(row.name, row.scope === "shared" ? "shared" : null)}${row.owner ? `<small><bdi>${esc(row.owner)}</bdi></small>` : ""}</h3>
        <div class="quality-card-meta">${qualityStateHtml(row, tone)}${row.probe?.at ? sampleTimestamp(row.probe.at) : ""}</div>
      </div>
      <div class="quality-observation">
        ${qualityChecks(row)}
      </div>
    </div>
  </div>`;
}

function qualityHistory(rows) {
  if (!rows.length) return `<p class="journal-empty muted">${esc(t("quality.no_events"))}</p>`;
  const dayFormat = dateFmt({ weekday: "short", day: "numeric", month: "long" });
  const clockFormat = dateFmt({ hour: "2-digit", minute: "2-digit" });
  let day = "";
  return `<ol class="event-list quality-events">${rows
    .map((event) => {
      const eventDate = new Date(event.at * 1000);
      const eventDay = dayFormat.format(eventDate);
      const dayHeading = day !== eventDay ? `<li class="event-day">${esc(eventDay)}</li>` : "";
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
        `<li class="event-row quality-event" data-tone="${tone}">
        <div class="quality-event-head">
          <div class="quality-event-name">${exitNameHtml(event.name, event.scope === "shared" ? "shared" : null)}
            ${event.owner ? `<small class="muted"><bdi>${esc(event.owner)}</bdi></small>` : ""}</div>
          <time class="event-time" datetime="${eventDate.toISOString()}">${esc(clockFormat.format(eventDate))}</time>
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
      <span class="quality-choice-name">${exitNameHtml(row.name, row.scope === "shared" ? "shared" : null)}
        ${row.owner ? `<small><bdi>${esc(row.owner)}</bdi></small>` : ""}</span>
      <span class="quality-choice-status">${esc(qualityStatus(row, tone))}</span>
    </button>`;
}

function openQualityPicker() {
  const rows = qualityRows();
  const searchable = rows.length > 3;
  openModal(
    t("quality.pick_exit"),
    `
    ${searchable ? `<input id="quality-search" type="search" aria-label="${esc(t("quality.search"))}" placeholder="${esc(t("quality.search"))}">` : ""}
    <div class="quality-search-list">${rows.map(qualityChoice).join("")}</div>
    ${searchable ? `<p id="quality-search-empty" class="muted small" hidden>${esc(t("quality.search_empty"))}</p>` : ""}`
  );
  const field = $("#quality-search");
  const choices = $$(".quality-search-list [data-quality-pick]");
  for (const button of choices)
    button.onclick = () => {
      selectedQualityExit = button.dataset.qualityPick;
      closeModal();
    };
  if (!field) {
    $(".quality-search-list [aria-pressed='true']")?.focus({ preventScroll: true });
    return;
  }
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
  if (matchMedia("(pointer: fine)").matches) field.focus({ preventScroll: true });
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
  const priority = { bad: 0, warn: 1, loaded: 2, ok: 3, idle: 4 };
  const rows = qualityRows();
  const selected =
    rows.find((item) => item.key === selectedQualityExit) ||
    rows.reduce((first, item) => (!first || priority[item.tone] < priority[first.tone] ? item : first), null);
  selectedQualityExit = selected?.key || "";
  const picker =
    rows.length === 2
      ? `<div id="quality-picker" class="quality-picker" role="group" aria-label="${esc(t("quality.pick_exit"))}">
      ${rows.map(qualityChoice).join("")}</div>`
      : "";
  return `<section id="exit-quality" class="section quality-overview">
    <div class="section-head quality-section-head"><h2>${esc(t("quality.title"))}</h2>
      <div class="quality-section-actions">
        ${rows.length > 2 ? `<button id="quality-search-open" class="btn" type="button" data-icon="search">${esc(t("quality.pick_exit"))}</button>` : ""}
        <button id="exit-show-history" class="btn" type="button" data-icon="history">${esc(t("quality.history_button"))}</button>
      </div>
    </div>
    <div class="node-notice-slot" role="status">${nodeHealthNotice()}</div>
    ${
      selected
        ? `${picker}<div class="quality-panels panel" data-exit="${esc(selected.row.id)}">
      ${qualityCard(selected)}
      ${qualityTimeline(selected.row)}
    </div>`
        : `<div class="panel empty">${esc(t("bal.no_exits"))}</div>`
    }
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
  const panels = current.lastElementChild;
  const nextPanels = next.lastElementChild;
  if (panels.dataset.exit && panels.dataset.exit === nextPanels.dataset.exit) {
    const card = $(".quality-card", panels);
    const nextCard = $(".quality-card", nextPanels);
    for (const key of ["tone", "running"])
      if (card.dataset[key] !== nextCard.dataset[key]) card.dataset[key] = nextCard.dataset[key];
    const diagnostics = $(".quality-load-details", nextCard);
    if (diagnostics && $(".quality-load-details", card)?.open) diagnostics.open = true;
    replaceChanged(".quality-card-head", card, nextCard);
    for (const selector of [".quality-topology", ".quality-stage-deck"]) replaceChanged(selector, card, nextCard);
  } else if (panels.outerHTML !== nextPanels.outerHTML) {
    panels.replaceWith(nextPanels);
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
      (label ? ` <button class="btn" data-icon="probe" data-probe="${esc(k)}">${esc(t(label))}</button>` : "")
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
    <div class="cp-btns">${order.map((cc) => `<button class="btn" data-cp="${cc}">${esc(t("cp.apply_" + cc))}</button>`).join("")}</div>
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
      if (!choice || (choice.dataset.period === qualityTimelinePeriod && $("#quality-timeline-data").dataset.period))
        return;
      qualityTimelinePeriod = choice.dataset.period;
      fillQualityTimeline();
    };
  $("#overview-speed-window").onclick = async (event) => {
    const choice = event.target.closest("[data-period]");
    if (!choice || Number(choice.dataset.period) === overviewSpeedMinutes) return;
    const request = ++overviewSpeedSelection;
    overviewSpeedMinutes = Number(choice.dataset.period);
    fillSpeedChart();
    await refresh();
    if (request !== overviewSpeedSelection || tab !== "overview") return;
    const shown = overviewSpeedSnapshots.get($("#client-speed-chart"));
    if (shown && shown.window !== overviewSpeedMinutes * 60) {
      overviewSpeedMinutes = shown.window / 60;
      fillSpeedChart();
    }
    if (document.activeElement === document.body) document.getElementById(choice.id)?.focus({ preventScroll: true });
  };
  $("#overview-peak-period").onclick = (event) => {
    const choice = event.target.closest("[data-period]");
    if (!choice || choice.getAttribute("aria-pressed") === "true") return;
    overviewPeakPeriod = choice.dataset.period;
    render();
    document.getElementById(choice.id)?.focus({ preventScroll: true });
  };
  $("#exit-show-history").onclick = () => {
    const exits = S.exit_quality || [];
    const selected = exits.length > 1 ? exits.find((row) => row.id === selectedQualityExit) : null;
    openOverviewHistory("exit-history", t("quality.history"), qualityHistory, selected);
  };
  const qualitySearch = $("#quality-search-open");
  if (qualitySearch) qualitySearch.onclick = openQualityPicker;
  const nodeDetails = $("#node-health-details");
  if (nodeDetails) nodeDetails.onclick = openNodeHealth;
  const qualityPicker = $("#quality-picker");
  if (qualityPicker) {
    qualityPicker.onclick = (event) => {
      const choice = event.target.closest("[data-quality-pick]");
      if (!choice || choice.dataset.qualityPick === selectedQualityExit) return;
      selectedQualityExit = choice.dataset.qualityPick;
      render();
      document.getElementById(choice.id)?.focus({ preventScroll: true });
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
  $$("[data-goto]").forEach((b) => (b.onclick = () => goTab(b.dataset.goto)));
  bindJournalClients($("#main"));
  $$("[data-probe]").forEach((b) => (b.onclick = () => runProbe(b.dataset.probe, render)));
  $$("[data-cp]").forEach((b) => (b.onclick = () => applyCountry(b.dataset.cp, b)));
};
