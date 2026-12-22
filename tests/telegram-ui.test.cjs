const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { setImmediate: settle } = require("node:timers/promises");
const vm = require("node:vm");

const source = readFileSync(join(__dirname, "../app/static/js/telegram.js"), "utf8");
const accountSource = readFileSync(join(__dirname, "../app/static/js/settings.js"), "utf8");
const coreSource = readFileSync(join(__dirname, "../app/static/js/core.js"), "utf8");
const botUrl = "https://t.me/awgr_test_bot";

function panel(nodes = {}) {
  const context = vm.createContext({
    $: (selector) => nodes[selector],
    bind: {},
    t: (key) => key,
    esc: String,
    toast() {},
    markField() {},
    AuthError: class extends Error {},
    S: {
      account: { username: "group" },
      group_telegram: {
        enabled: true,
        available: true,
        linked: true,
        bot_url: botUrl,
        events: { client_expiring: { on: true, locked: false }, monthly: { on: false, locked: false } }
      }
    },
    GROUP_NOTIFICATIONS_TAB: "account/notifications",
    tab: "account/notifications",
    groupNotificationsOpen: () => context.tab === "account/notifications",
    LANG: "en",
    groupAdmin: () => true,
    clearTimeout,
    setTimeout() {},
    render() {},
    refresh: async () => {}
  });
  vm.runInContext(source, context);
  return context;
}

test("the account has one navigation for notifications and security", () => {
  const ui = panel();
  vm.runInContext(accountSource, ui);

  const alerts = ui.viewGroupAccount();
  assert.match(alerts, /href="#account\/notifications"[^>]+aria-current="page"[\s>]+tab\.notifications/);
  assert.match(alerts, /id="tg-group-events"/);
  assert.match(alerts, /aria-labelledby="tg-alerts-private"[\s\S]+aria-labelledby="tg-alerts-clients"/);
  assert.doesNotMatch(alerts, /id="totp-btn"/);

  ui.tab = "account";
  const security = ui.viewGroupAccount();
  assert.match(security, /href="#account"[^>]+aria-current="page"[\s>]+tab\.security/);
  assert.match(security, /id="totp-btn"/);
  assert.doesNotMatch(security, /id="tg-group-events"/);
});

test("the renderer resolves legacy and unrecognized hashes using the current role", () => {
  const navigation = coreSource.slice(
    coreSource.indexOf("const GROUP_NOTIFICATIONS_TAB"),
    coreSource.indexOf("let routingDraft")
  );
  const render = coreSource.slice(coreSource.indexOf("function render("), coreSource.indexOf("function banners("));
  const cases = [
    ["group", "notifications", "account/notifications", "group alerts"],
    ["group", "account/notifications", "account/notifications", "group alerts"],
    ["group", "security", "account", "security"],
    ["group", "system", "clients", "clients"],
    ["group", "pool", "exits", "exits"],
    ["system", "account/notifications", "system", "system"]
  ];
  for (const hash of ["toString", "constructor", "__proto__"])
    for (const role of ["group", "system"]) cases.push([role, hash, "overview", "overview"]);

  for (const [role, requested, target, content] of cases) {
    const main = { dataset: {} };
    const location = { hash: "#" + requested };
    const context = vm.createContext({
      S: {},
      $: (selector) => (selector === "#main" ? main : null),
      $$: () => [],
      location,
      history: { replaceState: (_state, _unused, hash) => (location.hash = hash) },
      tabsBar: { classList: { toggle() {} } },
      groupAdmin: () => role === "group",
      toggleExtraTabs() {},
      viewOverview: () => "overview",
      viewClients: () => "clients",
      viewExitPool: () => "exits",
      viewAccounts: () => "accounts",
      viewRouting: () => "routing",
      viewServer: () => "server",
      viewSystem: () => "system",
      viewGroupAccount: () => (context.groupNotificationsOpen() ? "group alerts" : "security"),
      banners: () => "",
      bind: {},
      clientParts: null,
      patchQualityOverview: () => false,
      watchRules() {}
    });
    vm.runInContext(navigation + render + "\nrender(true);", context);
    const description = `${role} opening #${requested}`;
    assert.equal(location.hash, "#" + target, description);
    assert.equal(main.dataset.tab, target, description);
    assert.equal(main.innerHTML, content, description);
  }
});

test("locked group events lose their draft without affecting other choices", () => {
  const ui = panel();
  vm.runInContext(
    `const draft = groupTelegramDraft(S.group_telegram);
     draft.changes.set("client_expiring", false);
     draft.changes.set("monthly", true);`,
    ui
  );
  ui.S.group_telegram.events.client_expiring.locked = true;
  assert.match(
    ui.viewGroupTelegram(),
    /tg-alert-client_expiring" aria-describedby="tg-alert-client_expiring-detail"\s+disabled/
  );
  assert.equal(vm.runInContext('draft.changes.has("client_expiring")', ui), false);
  assert.equal(vm.runInContext('draft.changes.get("monthly")', ui), true);
  ui.resetTelegramViews();
  assert.equal(vm.runInContext("telegramDraft", ui), null);
});

test("an invite expires and a bot change invalidates a pending link", async () => {
  const link = { isConnected: true };
  const form = { querySelector: () => ({}) };
  const ui = panel({ "#tg-group-link": link, "#tg-group-events": form });
  ui.S.group_telegram.linked = false;
  ui.api = async () => ({ url: botUrl + "?start=admin_example", expires_in: 600 });
  ui.viewGroupTelegram();
  ui.bindGroupTelegram();
  await link.onclick();
  assert.match(ui.viewGroupTelegram(), /data-status="pending"/);
  vm.runInContext("telegramInvitation.expires = Date.now()", ui);
  assert.match(ui.viewGroupTelegram(), /data-status="unlinked"/);
  await link.onclick();
  ui.S.group_telegram.bot_url = "https://t.me/other_test_bot";
  assert.doesNotMatch(ui.viewGroupTelegram(), /start=admin_example/);
  assert.match(ui.viewGroupTelegram(), /data-status="unlinked"/);
});

test("a group alert save stays in flight across redraw and submits once", async () => {
  const save = { isConnected: true };
  const form = { isConnected: true, querySelector: () => save };
  const ui = panel({ "#tg-group-events": form, "#tg-alert-feedback": {} });
  let finish;
  const requests = [];
  ui.api = (method, path, body) => {
    requests.push([method, path, JSON.stringify(body)]);
    return new Promise((resolve) => (finish = resolve));
  };
  ui.viewGroupTelegram();
  ui.bindGroupTelegram();
  form.onchange({ target: { name: "client_expiring", checked: false } });
  form.onsubmit({ preventDefault() {} });
  assert.match(ui.viewGroupTelegram(), /id="tg-group-events" inert/);
  form.onsubmit({ preventDefault() {} });
  assert.deepEqual(requests, [["PUT", "group/telegram/events", '{"client_expiring":false}']]);
  form.isConnected = save.isConnected = false;
  finish();
  await settle();
  assert.doesNotMatch(ui.viewGroupTelegram(), /id="tg-group-events" inert/);
  assert.equal(ui.S.group_telegram.events.client_expiring.on, false);
  assert.equal(vm.runInContext("telegramDraft.changes.size", ui), 0);
});

test("campaign reload preserves an edited time zone and checks only linked accounts", async () => {
  const field = { value: "", defaultValue: "" };
  const zone = { elements: { timezone: field }, querySelector: () => ({}) };
  const audience = { value: "selected", setCustomValidity() {} };
  const form = { elements: { audience, mode: { value: "interval" }, every: {}, unit: {} }, querySelector: () => ({}) };
  const accounts = {},
    refresh = {},
    repeat = {};
  const ui = panel({
    "#tg-campaigns": { isConnected: true },
    "#tg-zone-form": zone,
    "#tg-campaign-form": form,
    "#tg-campaign-accounts": accounts,
    "#tg-campaign-list": { querySelectorAll: () => [] },
    "#tg-campaign-refresh": refresh,
    "#tg-repeat": repeat
  });
  const replies = [];
  ui.api = () => new Promise((resolve) => replies.push(resolve));
  ui.bindTelegramCampaigns();
  const data = (zone, names) => ({ zone, accounts: names, startup: [], campaigns: [] });
  replies.shift()(data("UTC", ["alpha", "beta"]));
  await settle();
  assert.equal(field.value, "UTC");
  assert.equal(repeat.hidden, false);
  accounts.onchange({ target: { value: "alpha", checked: true } });
  accounts.onchange({ target: { value: "beta", checked: true } });
  field.value = "Europe/Moscow";
  const old = refresh.onclick();
  const latest = refresh.onclick();
  const [resolveOld, resolveLatest] = replies;
  resolveLatest(data("Europe/Berlin", ["alpha"]));
  await latest;
  resolveOld(data("UTC", ["beta"]));
  await old;
  assert.equal(field.value, "Europe/Moscow");
  assert.equal(field.defaultValue, "Europe/Berlin");
  assert.match(accounts.innerHTML, /value="alpha"\s+checked/);
  assert.doesNotMatch(accounts.innerHTML, /value="beta"/);
});

test("the campaign form requires selected recipients and sends the chosen interval only once", async () => {
  const validation = [];
  const audience = {
    value: "selected",
    setCustomValidity: (value) => validation.push(value),
    reportValidity() {}
  };
  const submit = { isConnected: true };
  const elements = {
    audience,
    text: { value: "Monthly reminder" },
    anchor: { value: "2027-01-05T10:00" },
    mode: { value: "interval" },
    every: { value: "2" },
    unit: { value: "weeks" }
  };
  let resets = 0;
  const form = { elements, querySelector: () => submit, reset: () => ++resets };
  const accounts = {};
  const ui = panel({
    "#tg-campaigns": { isConnected: true },
    "#tg-zone-form": { elements: { timezone: { value: "", defaultValue: "" } }, querySelector: () => ({}) },
    "#tg-campaign-form": form,
    "#tg-campaign-accounts": accounts,
    "#tg-campaign-list": { querySelectorAll: () => [] },
    "#tg-campaign-refresh": {},
    "#tg-repeat": {}
  });
  let finish;
  const requests = [];
  ui.api = async (method, path, body) => {
    if (method === "GET") return { zone: "UTC", accounts: ["alpha", "beta"], startup: [], campaigns: [] };
    requests.push([method, path, JSON.parse(JSON.stringify(body))]);
    return new Promise((resolve) => (finish = resolve));
  };
  ui.bindTelegramCampaigns();
  await settle();
  const event = { preventDefault() {} };
  form.onsubmit(event);
  assert.equal(validation.at(-1), "tg.select_admin");
  assert.deepEqual(requests, []);

  accounts.onchange({ target: { value: "beta", checked: true } });
  form.onsubmit(event);
  form.onsubmit(event);
  assert.deepEqual(requests, [
    [
      "POST",
      "telegram/campaigns",
      {
        text: "Monthly reminder",
        anchor: "2027-01-05T10:00",
        accounts: ["beta"],
        mode: "interval",
        every: 2,
        unit: "weeks"
      }
    ]
  ]);
  assert.equal(submit.disabled, true);
  finish();
  await settle();
  assert.equal(resets, 1);
  assert.equal(submit.disabled, false);
  assert.doesNotMatch(accounts.innerHTML, /checked/);
});

test("the immediate broadcast previews the attachment and sends only after confirmation", async () => {
  const image = "data:image/png;base64,cGhvdG8=";
  const photo = { files: [{ type: "image/png", size: 5 }], setCustomValidity() {} };
  const previewPhoto = { removeAttribute() {} };
  const previewText = {};
  const anchorField = {};
  const submit = { isConnected: true };
  const text = { value: "<b>Broadcast</b>", setCustomValidity() {} };
  const form = {
    elements: {
      audience: { value: "all", setCustomValidity() {} },
      text,
      anchor: { value: "" },
      mode: { value: "now" },
      every: { value: "2" },
      unit: { value: "weeks" }
    },
    querySelector: () => submit,
    reset() {}
  };
  const ui = panel({
    "#tg-campaigns": { isConnected: true },
    "#tg-zone-form": { elements: { timezone: { value: "", defaultValue: "" } }, querySelector: () => ({}) },
    "#tg-campaign-form": form,
    "#tg-campaign-accounts": {},
    "#tg-campaign-list": { querySelectorAll: () => [] },
    "#tg-campaign-refresh": {},
    "#tg-repeat": {},
    "#tg-anchor-field": anchorField,
    "#tg-photo": photo,
    "#tg-remove-photo": {},
    "#tg-preview-photo": previewPhoto,
    "#tg-preview-text": previewText
  });
  ui.FileReader = class {
    readAsDataURL() {
      this.result = image;
      this.onload();
    }
  };
  let confirmed = false;
  ui.confirm = () => confirmed;
  const posts = [];
  ui.api = async (method, path, body) => {
    if (method === "GET") return { zone: "UTC", accounts: ["alpha"], startup: [], campaigns: [] };
    posts.push([path, JSON.parse(JSON.stringify(body))]);
  };
  ui.bindTelegramCampaigns();
  await settle();
  photo.onchange();
  assert.equal(anchorField.hidden, true);
  assert.equal(text.maxLength, 1000);
  assert.equal(previewPhoto.src, image);
  assert.equal(previewText.textContent, "<b>Broadcast</b>");
  form.onsubmit({ preventDefault() {} });
  assert.deepEqual(posts, []);
  confirmed = true;
  form.onsubmit({ preventDefault() {} });
  await settle();
  assert.equal(posts.length, 1);
  assert.equal(posts[0][0], "telegram/campaigns");
  assert.equal(posts[0][1].mode, "now");
  assert.equal(posts[0][1].photo, "cGhvdG8=");
  assert.equal(posts[0][1].accounts, null);
});

test("editing updates the existing campaign and copying starts a fresh schedule", async () => {
  const edit = { dataset: { tgEdit: "abc" } };
  const copy = { dataset: { tgCopy: "abc" } };
  const list = { querySelectorAll: (selector) => (selector.includes("data-tg-edit") ? [edit, copy] : []) };
  const submit = { isConnected: true };
  const alpha = { value: "alpha" };
  const input = () => ({ value: "", setCustomValidity() {}, focus() {}, addEventListener() {} });
  const fields = { audience: input(), text: input(), mode: input(), anchor: input(), every: input(), unit: input() };
  const form = {
    elements: fields,
    querySelector: () => submit,
    reset() {
      fields.text.value = "";
    }
  };
  const format = input();
  const ui = panel({
    "#tg-campaigns": { isConnected: true },
    "#tg-zone-form": { elements: { timezone: input() }, querySelector: () => ({}) },
    "#tg-campaign-form": form,
    "#tg-campaign-accounts": { querySelectorAll: () => [alpha] },
    "#tg-campaign-list": list,
    "#tg-campaign-refresh": {},
    "#tg-repeat": {},
    "#tg-anchor-field": {},
    "#tg-stop-edit": {},
    "#tg-format": format,
    "#tg-editor-tools": {},
    "#tg-link-editor": {},
    "#tg-link-url": input(),
    "#tg-insert-link": {},
    "#tg-cancel-link": {}
  });
  const job = {
    id: "abc",
    text: "Notice",
    status: "active",
    accounts: ["alpha"],
    format: "plain",
    revision: "v1",
    schedule: { mode: "interval", every: 2, unit: "days", anchor: "2027-01-01T10:00" }
  };
  const requests = [];
  ui.api = async (method, path, body) => {
    if (method === "GET")
      return path.endsWith("abc") ? job : { zone: "UTC", accounts: ["alpha"], startup: [], campaigns: [job] };
    requests.push({ method, path, body });
  };
  ui.bindTelegramCampaigns();
  await settle();
  assert.match(list.innerHTML, /data-tg-edit="abc"/);
  await edit.onclick();
  assert.equal(submit.textContent, "btn.save");
  assert.equal(fields.anchor.value, job.schedule.anchor);
  assert.equal(alpha.checked, true);
  fields.anchor.value = "2027-02-01T10:00";
  form.onsubmit({ preventDefault() {} });
  await settle();
  assert.equal(requests[0].method, "PUT");
  assert.equal(requests[0].path, "telegram/campaigns/abc");
  assert.equal(requests[0].body.revision, "v1");
  assert.equal(requests[0].body.anchor, "2027-02-01T10:00");
  await copy.onclick();
  assert.equal(fields.anchor.value, "");
  assert.equal(fields.text.value, "Notice");
  assert.equal(fields.unit.value, "days");
  assert.equal(submit.textContent, "tg.schedule_create");
  assert.equal(requests.length, 1);
});

test("exit badges reflect confirmed outcomes and hide host counters for groups", () => {
  const ui = vm.createContext({
    ResizeObserver: class {},
    bind: {},
    window: { addEventListener() {} },
    groupAdmin: () => true,
    esc: String,
    fmtNum: String,
    t: (key) => key
  });
  vm.runInContext(readFileSync(join(__dirname, "../app/static/js/overview.js"), "utf8"), ui);
  const stable = { status: "stable", issues: ["udp", "endpoint"] };
  assert.equal(ui.qualityTone(stable), "ok");
  assert.equal(ui.qualityTone({ ...stable, condition: "checking" }), "idle");
  assert.match(ui.qualityStateHtml(stable), /pool.available/);
  assert.match(ui.qualityStateHtml({ ...stable, condition: "udp_unknown" }), /pool.udp_unknown/);
  assert.match(ui.qualityStateHtml({ ...stable, condition: "loaded" }), /data-tone="loaded"/);
  assert.match(ui.qualityStateHtml({ status: "slow" }), /pool.slow/);
  const load = { cpu: 85, high: true, rx_pps: 18 };
  assert.equal(ui.qualityLoad(load), "");
  ui.groupAdmin = () => false;
  assert.match(ui.qualityLoad(load), /<details.*[\s\S]*CPU 85%/);
  assert.match(ui.qualityLoad({ baseline_ms: 50, threshold_ms: 150 }), /quality.baseline.*quality.threshold/);
  ui.S = { node_health: { service: "ok", status: "ok" } };
  const topology = ui.qualityTopology({ ...stable, transport: { state: "up" } }, "ok", "warn");
  assert.doesNotMatch(topology, /quality.partial_reply/);
  assert.match(ui.qualityTopology({ ...stable, issues: ["latency"] }, "warn", "ok"), /pool.slow/);
});

test("history uses the recorded threshold and keeps checks awaiting confirmation visible", () => {
  const ui = vm.createContext({
    ResizeObserver: class {},
    bind: {},
    window: { addEventListener() {} },
    document: {},
    groupAdmin: () => true,
    esc: String,
    fmtNum: String,
    S: { exit_latency_threshold: 100 },
    dateFmt: (options) => new Intl.DateTimeFormat("en", options),
    $: () => null,
    t: (key, vars) => key + (vars?.n ?? "")
  });
  vm.runInContext(readFileSync(join(__dirname, "../app/static/js/overview.js"), "utf8"), ui);
  const body = {};
  const render = (entry) => {
    ui.qualityIntervalLog(body, [{ at: 100, ...entry }], "hour", 8, false);
    return body.innerHTML;
  };
  assert.doesNotMatch(render({ state: 1, latency_ms: 130 }), /warn-text/);
  assert.match(
    render({ state: 2, latency_ms: 180, slow: true, sample: { threshold_ms: 150 } }),
    /latency_over_limit150/
  );
  assert.match(render({ state: 0, sample: { condition: "checking" } }), /pool.checking/);
  assert.equal(ui.availabilityDescription({ sample: { probe: { tls: [0, 2] } } }), "pool.checking");
  assert.equal(ui.availabilityDescription({}), "quality.no_sample");
});
