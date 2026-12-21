"use strict";

let telegramInvitation = null;
let telegramDraft = null;
let telegramSession = 0;
const telegramCampaignSelection = new Set();
const GROUP_CLIENT_ALERTS = [
  "client_expiring",
  "client_expired",
  "client_quota_warn",
  "client_quota",
  "client_quota_reset",
  "client_first"
];

function clearTelegramInvitation() {
  clearTimeout(telegramInvitation?.timer);
  telegramInvitation = null;
}

function resetTelegramViews() {
  telegramSession++;
  clearTelegramInvitation();
  telegramDraft = null;
  telegramCampaignSelection.clear();
}

function groupTelegramDraft(group) {
  const account = S.account.username;
  if (telegramDraft?.account !== account || !group.linked)
    telegramDraft = { account, changes: new Map(), saving: false };
  for (const [kind, value] of telegramDraft.changes) {
    const event = group.events?.[kind];
    if (!event || event.locked || event.on === value) telegramDraft.changes.delete(kind);
  }
  return telegramDraft;
}

function groupAlertRows(group, wanted, draft) {
  const kinds = wanted.filter((kind) => group.events?.[kind]);
  const allLocked = kinds.length && kinds.every((kind) => group.events[kind].locked);
  return `
    ${allLocked && group.enabled ? `<p class="tg-alert-policy">${esc(t("err.tg_group_disabled"))}</p>` : ""}
    <div class="tg-alert-list">
      ${kinds
        .map((kind) => {
          const event = group.events[kind];
          const editable = group.linked && !event.locked;
          const on = !event.locked && (draft.get(kind) ?? event.on);
          const id = `tg-alert-${kind}`;
          const showLock = group.enabled && event.locked && !allLocked;
          return `<label class="tg-alert-row${editable ? "" : " is-disabled"}">
          <span class="tg-alert-text">
            <strong id="${id}">${esc(t("tg.group_" + kind))}</strong>
            <span id="${id}-detail" class="tg-alert-detail">${esc(t("tg.group_desc_" + kind))}</span>
            ${
              showLock
                ? `<span id="${id}-policy" class="tg-alert-policy">${esc(t("err.tg_group_disabled"))}</span>`
                : ""
            }
          </span>
          <span class="switch tg-alert-switch"><input type="checkbox" role="switch" name="${kind}"
            aria-labelledby="${id}" aria-describedby="${id}-detail${showLock ? ` ${id}-policy` : ""}" ${on ? "checked" : ""} ${editable ? "" : "disabled"}>
            <span aria-hidden="true"></span></span>
        </label>`;
        })
        .join("")}
    </div>`;
}

function viewGroupTelegram() {
  const group = S.group_telegram || {};
  const botUrl =
    group.enabled && /^https:\/\/t\.me\/[A-Za-z0-9_]{3,64}$/.test(group.bot_url || "") ? group.bot_url : "";
  if (
    telegramInvitation &&
    (telegramInvitation.account !== S.account.username ||
      group.linked ||
      telegramInvitation.botUrl !== botUrl ||
      Date.now() >= telegramInvitation.expires)
  )
    clearTelegramInvitation();
  const invite = telegramInvitation?.url || "";
  const { changes: draft, saving } = groupTelegramDraft(group);
  const status = !group.enabled
    ? "off"
    : group.linked
      ? "linked"
      : invite
        ? "pending"
        : group.available
          ? "unlinked"
          : "waiting";
  const title = status === "linked" || status === "unlinked" ? `tg.group_${status}` : `tg.connection_${status}`;
  const description = !group.enabled ? "err.tg_group_disabled" : `tg.connection_${status}_hint`;
  return `
    <section class="section tg-group-settings">
      <div class="tg-connection" data-status="${status}">
        <div class="tg-connection-info" aria-live="polite">
          <span class="tg-connection-dot" aria-hidden="true"></span>
          <div><strong>${esc(t(title))}</strong>
            <p>${esc(t(description))}</p></div>
        </div>
        <div class="tg-connection-actions">
          ${
            group.linked
              ? `${botUrl ? `<a class="btn" href="${esc(botUrl)}" target="_blank" rel="noopener noreferrer">${esc(t("tg.group_open_bot"))}</a>` : ""}
                <button class="btn" type="button" id="tg-group-unlink">${esc(t("tg.group_unlink"))}</button>`
              : group.enabled && group.available
                ? invite
                  ? `<a class="btn primary" href="${esc(invite)}" target="_blank" rel="noopener noreferrer">${esc(t("tg.group_open"))}</a>
                    <button class="btn" type="button" id="tg-group-link">${esc(t("tg.group_new_link"))}</button>`
                  : `<button class="btn primary" type="button" id="tg-group-link">${esc(t("tg.group_link"))}</button>`
                : ""
          }
        </div>
      </div>
      <form class="tg-alerts" id="tg-group-events" ${saving ? "inert" : ""}>
        <div class="tg-alert-columns">
          <section class="tg-alert-section" aria-labelledby="tg-alerts-private">
            <header><h3 id="tg-alerts-private">${esc(t("tg.group_personal_heading"))}</h3>
              <p>${esc(t("tg.group_personal_audience"))}</p></header>
            <h4>${esc(t("tg.group_routing_heading"))}</h4>
            ${groupAlertRows(group, ["exit", "balance"], draft)}
            <h4>${esc(t("tg.group_account_heading"))}</h4>
            ${groupAlertRows(group, ["login", "monthly"], draft)}
          </section>
          <section class="tg-alert-section" aria-labelledby="tg-alerts-clients">
            <header><h3 id="tg-alerts-clients">${esc(t("tg.group_clients_heading"))}</h3>
              <p>${esc(t("tg.group_clients_audience"))}</p></header>
            ${groupAlertRows(group, GROUP_CLIENT_ALERTS, draft)}
          </section>
        </div>
        <div class="tg-alert-footer">
          <span id="tg-alert-feedback" aria-live="polite">${draft.size ? esc(t("rt.unsaved")) : ""}</span>
          <button type="submit" class="btn primary" ${draft.size && !saving ? "" : "disabled"}>${esc(t("btn.save"))}</button>
        </div>
      </form>
    </section>`;
}

function bindGroupTelegram() {
  const link = $("#tg-group-link"),
    unlink = $("#tg-group-unlink"),
    form = $("#tg-group-events");
  const run = async (button, action) => {
    button.disabled = true;
    try {
      await action();
    } catch (e) {
      if (!(e instanceof AuthError)) toast(e.message, true);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  };
  if (link && !link.disabled)
    link.onclick = () =>
      run(link, async () => {
        const account = S.account.username;
        const botUrl = S.group_telegram?.bot_url;
        const session = telegramSession;
        const response = await api("POST", "group/telegram/link", {});
        if (
          telegramSession === session &&
          !S?.group_telegram?.linked &&
          S?.account?.username === account &&
          S.group_telegram?.bot_url === botUrl &&
          /^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=admin_[\w-]+$/.test(response.url) &&
          response.url.split("?")[0] === botUrl &&
          Number.isFinite(response.expires_in) &&
          response.expires_in > 0
        ) {
          clearTelegramInvitation();
          const ttl = response.expires_in * 1000;
          const refreshView = () => {
            if (groupNotificationsOpen()) render(true);
          };
          telegramInvitation = {
            account,
            botUrl,
            url: response.url,
            expires: Date.now() + ttl,
            timer: setTimeout(refreshView, ttl)
          };
          refreshView();
        }
      });
  if (unlink)
    unlink.onclick = () => {
      openModal(
        t("tg.group_unlink_confirm"),
        esc(t("tg.group_unlink_hint")),
        `<button class="btn" type="button" data-close>${esc(t("btn.cancel"))}</button>
         <button class="btn danger" type="button" id="tg-group-unlink-confirm">${esc(t("tg.group_unlink"))}</button>`
      );
      const confirm = $("#tg-group-unlink-confirm");
      confirm.onclick = () =>
        run(confirm, async () => {
          await api("DELETE", "group/telegram/link");
          clearTelegramInvitation();
          telegramDraft = null;
          closeModal();
          await refresh();
        });
    };
  const save = form.querySelector("button[type=submit]");
  const update = () => {
    const { changes, saving } = groupTelegramDraft(S.group_telegram || {});
    save.disabled = !changes.size || saving;
    $("#tg-alert-feedback").textContent = changes.size ? t("rt.unsaved") : "";
  };
  form.onchange = (e) => {
    const input = e.target;
    const group = S.group_telegram || {};
    const event = group.events?.[input.name];
    if (!group.linked || input.disabled || !event || event.locked) return;
    const { changes } = groupTelegramDraft(group);
    if (input.checked === event.on) changes.delete(input.name);
    else changes.set(input.name, input.checked);
    update();
  };
  form.onsubmit = (e) => {
    e.preventDefault();
    const draft = groupTelegramDraft(S.group_telegram || {});
    if (!draft.changes.size || draft.saving) return;
    const submitted = Object.fromEntries(draft.changes);
    draft.saving = true;
    form.inert = true;
    run(save, async () => {
      await api("PUT", "group/telegram/events", submitted);
      if (telegramDraft === draft) {
        for (const [kind, value] of Object.entries(submitted)) {
          const event = S?.group_telegram?.events?.[kind];
          if (event && !event.locked) event.on = value;
          draft.changes.delete(kind);
        }
      }
      toast(t("tg.saved"));
      await refresh();
    }).finally(() => {
      draft.saving = false;
      if (form.isConnected) {
        form.inert = false;
        update();
      } else if (telegramDraft === draft && groupNotificationsOpen()) {
        render(true);
      }
    });
  };
}

function viewTelegramCampaigns() {
  return `
    <section class="section" id="tg-campaigns">
      <div class="section-head"><h2>${esc(t("tg.campaigns"))}</h2></div>
      <form class="panel panel-pad" id="tg-zone-form">
        <label class="field"><span>${esc(t("tg.zone"))}</span>
          <input id="tg-zone" name="timezone" data-field="timezone" required maxlength="80" placeholder="Europe/Moscow" dir="ltr">
          <span class="hint">${esc(t("tg.zone_hint"))}</span></label>
        <button class="btn" type="submit" disabled>${esc(t("btn.save"))}</button>
      </form>
      <form class="panel panel-pad tg-compose" id="tg-campaign-form">
        <div class="tg-compose-message">
        <div class="field tg-editor">
          <div class="tg-editor-head">
            <label for="tg-message">${esc(t("tg.message"))}</label>
            <select id="tg-format" name="format" aria-label="${esc(t("tg.format"))}">
              <option value="markdown">Markdown</option>
              <option value="plain">${esc(t("tg.plain"))}</option>
            </select>
          </div>
          <div class="tg-editor-tools" id="tg-editor-tools" role="group" aria-label="${esc(t("tg.format"))}">
            ${[
              ["bold", "<b>B</b>"],
              ["italic", "<i>I</i>"],
              ["strike", "<s>S</s>"],
              ["code", "<code>&lt;/&gt;</code>"],
              ["link", "↗"],
              ["list", "• ≡"]
            ]
              .map(([style, label]) => {
                const name = esc(t("tg.mark_" + style));
                return `<button class="btn" type="button" data-mark="${style}" aria-label="${name}" title="${name}">${label}</button>`;
              })
              .join("")}
          </div>
          <textarea id="tg-message" name="text" data-field="text" rows="5" maxlength="16384"
            dir="auto" aria-describedby="tg-message-count"></textarea>
          <div class="tg-link-editor" id="tg-link-editor" hidden>
            <input id="tg-link-url" aria-label="${esc(t("tg.link_url"))}" type="url" dir="ltr" placeholder="https://" disabled>
            <button type="button" class="btn" id="tg-cancel-link">${esc(t("btn.cancel"))}</button>
            <button type="button" class="btn primary" id="tg-insert-link">${esc(t("tg.link_insert"))}</button>
          </div>
          <span class="hint tg-message-count" id="tg-message-count" dir="ltr"></span>
        </div>
        <div class="tg-attachment">
          <label class="field"><span>${esc(t("tg.photo"))}</span>
            <input id="tg-photo" name="photo" data-field="photo" type="file" accept="image/png,image/jpeg">
            <span class="hint">${esc(t("tg.photo_hint"))}</span>
          </label>
          <button type="button" class="btn" id="tg-remove-photo" hidden>${esc(t("tg.photo_remove"))}</button>
        </div>
        </div>
        <aside class="tg-preview" aria-labelledby="tg-preview-title">
        <h3 id="tg-preview-title">${esc(t("tg.preview"))}</h3>
        <div class="tg-preview-message">
          <img id="tg-preview-photo" alt="${esc(t("tg.photo"))}" hidden>
          <div id="tg-preview-text">${esc(t("tg.preview_empty"))}</div>
        </div>
        <p id="tg-preview-audience" class="muted small" aria-live="polite"></p>
        <p id="tg-preview-time" class="muted small" hidden></p>
        </aside>
        <div class="tg-compose-delivery">
        <label class="field"><span>${esc(t("tg.audience"))}</span>
          <select id="tg-audience" name="audience"><option value="all">${esc(t("tg.all_admins"))}</option>
          <option value="selected">${esc(t("tg.selected_admins"))}</option></select></label>
        <fieldset id="tg-campaign-accounts" class="pgroup" hidden></fieldset>
        <div class="tg-cols">
          <label class="field"><span>${esc(t("tg.schedule"))}</span>
            <select id="tg-mode" name="mode">${["now", "once", "daily", "weekly", "monthly", "interval"]
              .map((mode) => `<option value="${mode}">${esc(t("tg.mode_" + mode))}</option>`)
              .join("")}</select></label>
          <label class="field" id="tg-anchor-field"><span>${esc(t("tg.first_at"))}</span>
            <input id="tg-anchor" name="anchor" data-field="anchor" type="datetime-local"></label>
        </div>
        <div id="tg-repeat" hidden>
          <div class="tg-cols">
            <label class="field"><span>${esc(t("tg.every"))}</span>
              <input id="tg-every" name="every" data-field="every" type="number" min="1" max="1200" value="2" required></label>
            <label class="field"><span>${esc(t("tg.unit"))}</span>
              <select id="tg-unit" name="unit">${["minutes", "hours", "days", "weeks", "months"]
                .map(
                  (unit) =>
                    `<option value="${unit}" ${unit === "weeks" ? "selected" : ""}>${esc(t("tg.unit_" + unit))}</option>`
                )
                .join("")}
              </select></label>
          </div>
        </div>
        </div>
        <div class="tg-compose-submit">
          <button type="button" class="btn" id="tg-stop-edit" hidden>${esc(t("btn.cancel"))}</button>
          <button type="submit" class="btn primary" disabled>${esc(t("tg.send_now"))}</button></div>
      </form>
      <div class="panel panel-pad">
        <div class="manage-row"><b>${esc(t("tg.campaigns_status"))}</b>
          <button type="button" class="btn" id="tg-campaign-refresh">${esc(t("tg.campaigns_refresh"))}</button></div>
        <div id="tg-campaign-list" aria-live="polite"></div>
      </div>
    </section>`;
}

function renderCampaignPreview(node, { text, entities }) {
  const fragment = document.createDocumentFragment();
  const tags = { bold: "strong", italic: "em", strikethrough: "s", code: "code", pre: "pre", text_link: "a" };
  let end = 0;
  for (let i = 0; i < entities.length;) {
    const { offset, length } = entities[i];
    fragment.append(text.slice(end, offset));
    let parent = fragment;
    do {
      const { type, url } = entities[i++];
      if (!Object.hasOwn(tags, type)) continue;
      const element = document.createElement(tags[type]);
      if (type === "text_link" && /^https?:\/\//i.test(url)) {
        element.href = url;
        element.target = "_blank";
        element.rel = "noopener noreferrer";
      }
      parent.append(element);
      parent = element;
    } while (entities[i]?.offset === offset && entities[i].length === length);
    end = offset + length;
    parent.append(text.slice(offset, end));
  }
  fragment.append(text.slice(end));
  node.replaceChildren(fragment);
}

function bindCampaignTools(input, toolbar, changed) {
  const linkEditor = $("#tg-link-editor"),
    address = $("#tg-link-url"),
    addLink = $("#tg-insert-link");
  const hideLink = () => {
    linkEditor.hidden = address.disabled = true;
    address.value = "";
    address.setCustomValidity("");
  };
  const cancelLink = () => {
    hideLink();
    input.focus();
  };
  $("#tg-cancel-link").onclick = cancelLink;
  address.oninput = () => address.setCustomValidity("");
  address.onkeydown = (event) => {
    if (event.key === "Enter" || event.key === "Escape") {
      event.preventDefault();
      if (event.key === "Enter") addLink.click();
      else cancelLink();
    }
  };
  input.addEventListener("input", hideLink);
  const insert = (style) => {
    hideLink();
    const start = input.selectionStart,
      end = input.selectionEnd;
    const selected = input.value.slice(start, end);
    const replace = (value, from, to = from) => {
      if (input.value.length - (end - start) + value.length > input.maxLength) return;
      input.setRangeText(value, start, end);
      input.focus();
      input.setSelectionRange(start + from, start + to);
      changed();
    };
    if (style === "link") {
      linkEditor.hidden = address.disabled = false;
      addLink.onclick = () => {
        let url;
        try {
          url = new URL(address.value);
        } catch {
          // reportValidity below will focus the invalid address.
        }
        address.setCustomValidity(
          url && ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? "" : t("tg.link_error")
        );
        if (!address.reportValidity()) return;
        hideLink();
        const label = (selected.trim().replace(/\s+/g, " ") || url.hostname).replace(/[\\\[\]]/g, "\\$&");
        const href = url.href.replace(/[()]/g, (char) => (char === "(" ? "%28" : "%29"));
        replace(`[${label}](${href})`, 1, 1 + label.length);
      };
      address.focus();
    } else if (style === "list") {
      const prefix = start && input.value[start - 1] !== "\n" ? "\n" : "";
      const value =
        prefix +
        selected
          .split("\n")
          .map((line) => "- " + line)
          .join("\n");
      replace(value, value.length);
    } else {
      const marker = { bold: "**", italic: "*", strike: "~~", code: "`" }[style];
      if (marker) {
        const value = selected
          ? selected
              .split("\n")
              .map((line) => {
                const trimmed = line.trim();
                return trimmed ? line.replace(trimmed, marker + trimmed + marker) : line;
              })
              .join("\n")
          : marker + marker;
        replace(value, selected ? value.length : marker.length);
      }
    }
  };
  toolbar.onpointerdown = (event) => {
    if (event.target.closest("[data-mark]")) event.preventDefault();
  };
  toolbar.onclick = (event) => {
    const button = event.target.closest("[data-mark]");
    if (button) insert(button.dataset.mark);
  };
  input.onkeydown = (event) => {
    if (toolbar.hidden || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    const key = event.key.toLowerCase();
    if (key === "b" || key === "i") {
      event.preventDefault();
      insert(key === "b" ? "bold" : "italic");
    }
  };
  return hideLink;
}

function bindTelegramCampaigns() {
  const root = $("#tg-campaigns");
  if (!root) return;
  const zone = $("#tg-zone-form"),
    form = $("#tg-campaign-form"),
    accounts = $("#tg-campaign-accounts");
  const list = $("#tg-campaign-list");
  const format = $("#tg-format"),
    toolbar = $("#tg-editor-tools"),
    counter = $("#tg-message-count"),
    message = form.elements.text;
  const photo = $("#tg-photo"),
    previewPhoto = $("#tg-preview-photo"),
    previewText = $("#tg-preview-text"),
    removePhoto = $("#tg-remove-photo"),
    anchorField = $("#tg-anchor-field"),
    submitCampaign = form.querySelector('button[type="submit"]');
  const stopEdit = $("#tg-stop-edit");
  const sendNow = form.elements.mode.querySelector?.('option[value="now"]');
  let editing = null;
  let photoData = "",
    photoRead = 0,
    linkedCount = 0,
    campaignZone = "UTC";
  let lastPreview = "",
    previewTimer,
    previewRevision = 0;
  const showText = (data) => {
    previewText.hidden = !!photoData && !data.text;
    if (data.entities.length) renderCampaignPreview(previewText, data);
    else previewText.textContent = data.text || (photoData ? "" : t("tg.preview_empty"));
    message.setCustomValidity(data.length > data.limit ? t(photoData ? "err.tg_caption" : "err.tg_message_limit") : "");
    if (counter) {
      counter.textContent = `${data.length} / ${data.limit}`;
      counter.classList.toggle("warn-text", data.length > data.limit);
    }
  };
  const previewMessage = () => {
    const text = message.value.trim();
    const mode = format?.value || "plain";
    const limit = photoData ? 1000 : 4096;
    const key = JSON.stringify([text, mode, limit]);
    if (lastPreview === key) return;
    lastPreview = key;
    if (previewTimer) clearTimeout(previewTimer);
    const revision = ++previewRevision;
    const literal = { text, entities: [], length: text.length, limit };
    if (mode === "plain" || !text) {
      showText(literal);
      return;
    }
    message.setCustomValidity("");
    if (counter) {
      counter.textContent = `… / ${limit}`;
      counter.classList.remove("warn-text");
    }
    previewTimer = setTimeout(async () => {
      if (!root.isConnected) return;
      try {
        const data = await api("POST", "telegram/campaigns/preview", { text, format: mode, has_photo: !!photoData });
        if (root.isConnected && revision === previewRevision) showText(data);
      } catch (e) {
        if (root.isConnected && revision === previewRevision && !(e instanceof AuthError)) {
          lastPreview = "";
          showText(literal);
          if (counter) counter.textContent = t("tg.preview_error");
        }
      }
    }, 140);
  };
  const preview = () => {
    if (previewText && message) previewMessage();
    if (previewPhoto) {
      previewPhoto.hidden = !photoData;
      if (photoData) previewPhoto.src = photoData;
      else previewPhoto.removeAttribute("src");
    }
    if (removePhoto) removePhoto.hidden = !photoData && !photo.files.length;
    const count = form.elements.audience.value === "selected" ? telegramCampaignSelection.size : linkedCount;
    const recipients = $("#tg-preview-audience");
    if (recipients) recipients.textContent = t("tg.audience_count", { count });
    const time = $("#tg-preview-time");
    if (time) {
      const anchor = form.elements.anchor?.value;
      time.hidden = form.elements.mode.value === "now" || !anchor;
      time.textContent = time.hidden ? "" : `${anchor.replace("T", " ")} · ${campaignZone}`;
    }
  };
  const setPhoto = (value) => {
    photoData = value;
    message.maxLength = format?.value === "markdown" ? 16384 : value ? 1000 : 4096;
    preview();
  };
  const hideLink = format && toolbar ? bindCampaignTools(message, toolbar, preview) : null;
  if (hideLink) {
    format.onchange = () => {
      toolbar.hidden = format.value === "plain";
      hideLink();
      setPhoto(photoData);
    };
  }
  if (photo) {
    photo.onchange = () => {
      const request = ++photoRead;
      const file = photo.files[0];
      setPhoto("");
      photo.setCustomValidity("");
      if (!file) return;
      if (!["image/png", "image/jpeg"].includes(file.type) || file.size > 2 * 1024 * 1024 || !file.size) {
        photo.setCustomValidity(t("err.tg_photo"));
        photo.reportValidity();
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        if (request === photoRead && root.isConnected) setPhoto(String(reader.result));
      };
      reader.onerror = () => {
        if (request !== photoRead || !root.isConnected) return;
        photo.setCustomValidity(t("err.tg_photo"));
        photo.reportValidity();
      };
      reader.readAsDataURL(file);
    };
    removePhoto.onclick = () => {
      photo.value = "";
      photo.onchange();
    };
    message.oninput = preview;
    form.elements.anchor.oninput = preview;
  }
  const showError = (e) => {
    if (root.isConnected && !(e instanceof AuthError)) {
      toast(e.message, true);
      markField(e, root);
    }
  };
  const mode = () => {
    form.elements.audience.setCustomValidity("");
    accounts.hidden = form.elements.audience.value !== "selected";
    const immediate = form.elements.mode.value === "now";
    if (anchorField) {
      anchorField.hidden = immediate;
      form.elements.anchor.required = !immediate;
      form.elements.anchor.disabled = immediate;
      submitCampaign.textContent = t(immediate ? "tg.send_now" : editing ? "btn.save" : "tg.schedule_create");
    }
    $("#tg-repeat").hidden = form.elements.mode.value !== "interval";
    form.elements.every.disabled = form.elements.unit.disabled = $("#tg-repeat").hidden;
    preview();
  };
  form.elements.audience.onchange = form.elements.mode.onchange = mode;
  accounts.onchange = (e) => {
    const input = e.target;
    if (input.checked) telegramCampaignSelection.add(input.value);
    else telegramCampaignSelection.delete(input.value);
    form.elements.audience.setCustomValidity("");
    preview();
  };
  mode();
  const resetDraft = () => {
    editing = null;
    if (stopEdit) stopEdit.hidden = true;
    if (sendNow) sendNow.disabled = false;
    form.reset();
    if (toolbar) toolbar.hidden = false;
    hideLink?.();
    if (photo) {
      ++photoRead;
      photo.setCustomValidity("");
      setPhoto("");
    }
    telegramCampaignSelection.clear();
    for (const input of accounts.querySelectorAll?.("input") || []) input.checked = false;
    mode();
  };
  if (stopEdit) stopEdit.onclick = resetDraft;
  let latestLoad = 0;
  const busy = new Set();
  const load = async () => {
    const request = ++latestLoad;
    const data = await api("GET", "telegram/campaigns");
    if (!root.isConnected || request !== latestLoad) return;
    const field = zone.elements.timezone;
    if (field.value === field.defaultValue) field.value = data.zone;
    field.defaultValue = data.zone;
    campaignZone = data.zone;
    linkedCount = data.accounts.length;
    for (const account of telegramCampaignSelection)
      if (!data.accounts.includes(account)) telegramCampaignSelection.delete(account);
    accounts.innerHTML = data.accounts.length
      ? data.accounts
          .map(
            (account) => `<label class="check"><input type="checkbox" value="${esc(account)}"
        ${telegramCampaignSelection.has(account) ? "checked" : ""}><bdi>${esc(account)}</bdi></label>`
          )
          .join("")
      : `<p class="muted small">${esc(t("tg.no_linked_admins"))}</p>`;
    mode();
    let calendar;
    try {
      calendar = new Intl.DateTimeFormat(LANG, { timeZone: data.zone, dateStyle: "short", timeStyle: "short" });
    } catch (e) {
      calendar = new Intl.DateTimeFormat(LANG, { timeZone: "UTC", dateStyle: "short", timeStyle: "short" });
    }
    const time = (ts) => (ts ? calendar.format(new Date(ts * 1000)) : "");
    const status = (key) => t("tg.status_" + key);
    const stats = (last) => (last ? t("tg.sent_stats", last) : "");
    const row = (title, when, state, job, cancelPath, resumePath) => `
      <div class="manage-row">
        <div><bdi><b>${esc(title)}</b></bdi>
          <div class="muted small">${esc([status(state), time(when), stats(job.last)].filter(Boolean).join(" · "))}</div>
          ${job.schedule ? `<div class="muted small">${esc(job.accounts?.join(", ") || t("tg.all_admins"))}</div>` : ""}
          ${
            job.waiting
              ? `<div class="tg-wait small">${esc(t("tg.wait_" + job.waiting))}${
                  job.retry_at ? ` · ${esc(t("tg.retry_at", { time: time(job.retry_at) }))}` : ""
                }</div>`
              : ""
          }
        </div>
        <div class="tg-job-actions">
        ${job.schedule ? `<button type="button" class="btn" data-tg-copy="${esc(job.id)}">${esc(t("btn.copy"))}</button>` : ""}
        ${job.schedule && cancelPath && !job.sending ? `<button type="button" class="btn" data-tg-edit="${esc(job.id)}">${esc(t("btn.edit"))}</button>` : ""}
        ${resumePath ? `<button type="button" class="btn" data-tg-resume="${esc(resumePath)}">${esc(t("tg.resume"))}</button>` : ""}
        ${cancelPath ? `<button type="button" class="btn" data-tg-cancel="${esc(cancelPath)}">${esc(t("btn.cancel"))}</button>` : ""}
        </div>
      </div>`;
    const rows = [
      ...data.startup.map((job) =>
        row(
          t("tg.startup_" + job.kind),
          job.due,
          job.status,
          job,
          job.status === "pending" ? "telegram/startup/" + job.kind : ""
        )
      ),
      ...data.campaigns.map((job) =>
        row(
          job.text.slice(0, 100) || t("tg.photo"),
          job.next || job.last?.finished,
          job.waiting ? "pending" : job.sending ? "sending" : job.status,
          job,
          ["active", "paused"].includes(job.status) ? "telegram/campaigns/" + job.id : "",
          job.status === "paused" ? "telegram/campaigns/" + job.id + "/resume" : ""
        )
      )
    ];
    list.innerHTML = rows.join("") || `<p class="muted small">${esc(t("tg.campaigns_empty"))}</p>`;
    for (const button of list.querySelectorAll("[data-tg-edit], [data-tg-copy]")) {
      button.onclick = async () => {
        if (busy.size) return;
        const id = button.dataset.tgEdit || button.dataset.tgCopy;
        try {
          busy.add(button);
          button.disabled = submitCampaign.disabled = true;
          const draft = await api("GET", "telegram/campaigns/" + id);
          if (!root.isConnected) return;
          if ((message.value || photoData || editing) && !confirm(t("tg.replace_draft"))) return;
          resetDraft();
          const fields = form.elements;
          const schedule = draft.schedule;
          if (button.dataset.tgEdit) editing = { id, revision: draft.revision };
          if (sendNow) sendNow.disabled = !!editing && draft.status === "paused";
          stopEdit.hidden = false;
          message.value = draft.text;
          format.value = draft.format;
          toolbar.hidden = format.value === "plain";
          fields.mode.value = schedule.mode;
          fields.anchor.value = editing ? schedule.anchor || "" : "";
          if (schedule.mode === "interval") {
            fields.every.value = schedule.every;
            fields.unit.value = schedule.unit;
          }
          fields.audience.value = draft.accounts ? "selected" : "all";
          for (const input of accounts.querySelectorAll("input")) {
            input.checked = !!draft.accounts?.includes(input.value);
            if (input.checked) telegramCampaignSelection.add(input.value);
          }
          if (draft.accounts && draft.accounts.length !== telegramCampaignSelection.size)
            toast(t("err.tg_resume_accounts"), true);
          const mime = draft.photo?.startsWith("iVBOR") ? "png" : "jpeg";
          setPhoto(draft.photo ? `data:image/${mime};base64,${draft.photo}` : "");
          if (draft.had_photo && !draft.photo) toast(t("tg.photo_expired"), true);
          mode();
          message.focus();
        } catch (e) {
          showError(e);
        } finally {
          busy.delete(button);
          button.disabled = submitCampaign.disabled = false;
        }
      };
    }
    for (const button of list.querySelectorAll("[data-tg-cancel]")) {
      button.onclick = () => {
        if (confirm(t("tg.cancel_confirm")))
          submit(button, async () => {
            await api("DELETE", button.dataset.tgCancel);
            if (editing && button.dataset.tgCancel === "telegram/campaigns/" + editing.id) resetDraft();
          });
      };
    }
    for (const button of list.querySelectorAll("[data-tg-resume]")) {
      button.onclick = () => {
        if (confirm(t("tg.resume_confirm"))) submit(button, () => api("POST", button.dataset.tgResume, {}));
      };
    }
    for (const button of [zone.querySelector("button"), submitCampaign]) button.disabled = busy.has(button);
  };
  const submit = async (button, request) => {
    if (busy.has(button)) return;
    busy.add(button);
    button.disabled = true;
    try {
      await request();
      await load();
    } catch (e) {
      showError(e);
    } finally {
      busy.delete(button);
      if (button.isConnected) button.disabled = false;
    }
  };
  zone.onsubmit = (e) => {
    e.preventDefault();
    submit(zone.querySelector("button"), async () => {
      const field = zone.elements.timezone;
      const entered = field.value;
      await api("PUT", "telegram/campaigns/timezone", { timezone: entered.trim() });
      if (field.value === entered) field.value = field.defaultValue = entered.trim();
    });
  };
  form.onsubmit = (e) => {
    e.preventDefault();
    if (form.elements.audience.value === "selected" && !telegramCampaignSelection.size) {
      form.elements.audience.setCustomValidity(t("tg.select_admin"));
      form.elements.audience.reportValidity();
      return;
    }
    if (!form.elements.text.value.trim() && !photoData) {
      form.elements.text.setCustomValidity(t("tg.preview_empty"));
      form.elements.text.reportValidity();
      return;
    }
    if (busy.has(submitCampaign)) return;
    if (photo?.files.length && !photoData) return;
    if (form.elements.mode.value === "now") {
      const count = form.elements.audience.value === "selected" ? telegramCampaignSelection.size : linkedCount;
      if (!count) {
        form.elements.audience.setCustomValidity(t("tg.no_linked_admins"));
        form.elements.audience.reportValidity();
        return;
      }
      if (!confirm(t("tg.send_confirm", { count }))) return;
    }
    submit(submitCampaign, async () => {
      const { text, anchor, mode: frequency, audience, every, unit } = form.elements;
      await api(editing ? "PUT" : "POST", editing ? "telegram/campaigns/" + editing.id : "telegram/campaigns", {
        ...(editing ? { revision: editing.revision } : {}),
        text: text.value,
        ...(format ? { format: format.value } : {}),
        anchor: anchor.value,
        mode: frequency.value,
        every: Number(every.value),
        unit: unit.value,
        accounts: audience.value === "all" ? null : [...telegramCampaignSelection],
        ...(photoData ? { photo: photoData.split(",")[1] } : {})
      });
      resetDraft();
    });
  };
  $("#tg-campaign-refresh").onclick = () => load().catch(showError);
  root.refreshCampaigns = () => {
    if (!busy.size) load().catch(() => {});
  };
  load().catch(showError);
}
