"use strict";

const API = "/app/hc620bind/api";
const state = {
  uid: "",
  config: { rules: {} },
  devices: [],
  rules: {},
  draft: {},
  cardState: {},
  rawLogLines: [],
  runtimeStates: {},
  busySerials: new Set(),
};

const DISK_ICON = `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill-rule="evenodd" d="M7.24 3h9.52a3 3 0 0 1 2.685 1.665l3.45 6.887A1 1 0 0 1 23 12v6a3 3 0 0 1-3 3H4a3 3 0 0 1-3-3v-6a1 1 0 0 1 .106-.448l3.448-6.887A3 3 0 0 1 7.24 3Zm0 2a1 1 0 0 0-.894.555L3.62 11h16.762l-2.725-5.442A1 1 0 0 0 16.76 5H7.24ZM21 13H3v5a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1v-5ZM5 16a1 1 0 0 1 1-1h.01a1 1 0 1 1 0 2H6a1 1 0 0 1-1-1Zm4 0a1 1 0 0 1 1-1h.01a1 1 0 1 1 0 2H10a1 1 0 0 1-1-1Z"/></svg>`;

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

const THEME_LIGHT = 10;
const THEME_DARK = 20;
const THEME_OS = 30;

function syncTheme() {
  let mode = THEME_OS;
  try {
    const stored = window.localStorage.getItem("os-theme-mode") || window.localStorage.getItem("fnos-theme-mode");
    if ([THEME_LIGHT, THEME_DARK, THEME_OS].includes(Number(stored))) mode = Number(stored);
  } catch { /* Embedded browsers may deny localStorage; follow system. */ }
  const followsSystem = mode === THEME_OS;
  const systemIsDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.body.setAttribute("theme-mode", mode === THEME_DARK || (followsSystem && systemIsDark) ? "dark" : "light");
}

function bindTheme() {
  const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  const onThemeChange = () => syncTheme();
  window.addEventListener("storage", (event) => {
    if (event.key === "os-theme-mode" || event.key === "fnos-theme-mode") syncTheme();
  });
  if (media?.addEventListener) media.addEventListener("change", onThemeChange);
  else if (media?.addListener) media.addListener(onThemeChange);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) syncTheme();
  });
}

async function request(path, options = {}) {
  const init = { ...options, headers: { ...(options.headers || {}) } };
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 150000);
  init.signal = options.signal || controller.signal;
  if (init.body && typeof init.body !== "string") {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(init.body);
  }
  try {
    const response = await fetch(`${API}${path}`, init);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `请求失败 (${response.status})`);
    return data;
  } catch (error) {
    if (error?.name === "AbortError") throw new Error("请求超时，请稍后重试");
    throw error;
  } finally {
    window.clearTimeout(timeout);
  }
}

function toast(message, type = "info") {
  const item = document.createElement("div");
  item.className = `toast ${type}`;
  item.textContent = message;
  $("#toastRegion").append(item);
  setTimeout(() => item.remove(), 4200);
}

function setBusy(button, busy, label) {
  if (!button) return;
  if (button.id === "refreshButton") {
    button.disabled = busy;
    button.setAttribute("aria-busy", String(busy));
    button.setAttribute("aria-label", busy ? "刷新中" : "刷新");
    button.title = busy ? "刷新中" : "刷新";
    return;
  }
  if (busy) {
    button.dataset.content = button.innerHTML;
    button.textContent = label || "处理中...";
    button.disabled = true;
  } else {
    if (button.dataset.content) button.innerHTML = button.dataset.content;
    delete button.dataset.content;
    button.disabled = false;
  }
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "-";
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** index;
  return `${value.toFixed(value >= 100 || index === 0 ? 0 : value >= 10 ? 1 : 2)} ${units[index]}`;
}

function formatTime(value) {
  if (!value) return "-";
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(new Date(value));
}

function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);
}

function mountState(device) {
  if (device.vol00Point) return { text: "已挂载到 /vol00", cls: "mounted" };
  return { text: "未挂载到 /vol00", cls: "unmounted" };
}

function currentMountName(device) {
  const point = device.vol00Point || "";
  if (point === "/vol00") return "/vol00";
  if (point.startsWith("/vol00/")) return point.slice("/vol00/".length);
  return "";
}

function captureDrafts() {
  for (const card of $$(".rule-card")) {
    const serial = card.dataset.serial;
    if (!serial || state.cardState[serial] !== "dirty") continue;
    const nameInput = card.querySelector(".rule-input[id^='name-']");
    const targetInput = card.querySelector(".rule-input[id^='target-']");
    const enabledInput = card.querySelector(".rule-enabled");
    const mapEnabledInput = card.querySelector(".rule-map-enabled");
    if (!nameInput || !targetInput || !enabledInput || !mapEnabledInput) continue;
    state.draft[serial] = {
      mountName: nameInput.value,
      target: targetInput.value,
      enabled: enabledInput.checked,
      mapEnabled: mapEnabledInput.checked,
      nameFromMapping: Boolean(card.querySelector(".rule-name-linked")?.checked),
    };
  }
}

function ruleStatusChips(rule, active, runtime = {}) {
  if (!rule && !active) return '<span class="status-chip unmounted">未配置</span>';
  const chips = [];
  if (active) {
    const observed = runtime.updatedAt === active.updatedAt;
    const mappingDone = observed && runtime.mapComplete;
    const renameDone = observed && runtime.renameComplete;
    chips.push(`<span class="status-chip ${!active.mapEnabled ? "unmounted" : mappingDone ? "success" : "pending"}">${!active.mapEnabled ? "映射未启用" : mappingDone ? "映射已启用" : "映射待生效"}</span>`);
    chips.push(`<span class="status-chip ${!active.enabled ? "unmounted" : renameDone ? "success" : "pending"}">${!active.enabled ? "改名未启用" : renameDone ? "改名已启用" : "改名待生效"}</span>`);
  }
  if (rule && (!active || active.updatedAt !== rule.updatedAt)) chips.push('<span class="status-chip pending">待应用</span>');
  return chips.join("");
}

function mappingDirectoryName(path) {
  return String(path || "").replace(/\/+$/, "").split("/").pop() || "";
}

function syncNameLink(card) {
  const link = card.querySelector(".rule-name-linked");
  if (!link) return;
  const name = card.querySelector(".rule-input[id^='name-']");
  const target = card.querySelector(".rule-input[id^='target-']");
  const enabled = card.querySelector(".rule-enabled").checked;
  const mapEnabled = card.querySelector(".rule-map-enabled").checked;
  const eligible = enabled && mapEnabled && Boolean(mappingDirectoryName(target.value));
  if (!eligible) link.checked = false;
  link.disabled = !eligible || state.busySerials.has(card.dataset.serial);
  if (link.checked) name.value = mappingDirectoryName(target.value);
  name.readOnly = link.checked;
}

function setCardBusy(card, busy) {
  const serial = card.dataset.serial;
  if (busy) state.busySerials.add(serial); else state.busySerials.delete(serial);
  card.setAttribute("aria-busy", String(busy));
  card.querySelectorAll("input, button").forEach(control => control.disabled = busy);
  syncNameLink(card);
  updateCardButtons(card);
}

function renderDevices() {
  const cards = $("#deviceCards");
  cards.replaceChildren();
  $("#deviceEmpty").hidden = state.devices.length > 0;

  for (const device of state.devices) {
    const rule = state.rules?.[device.serial] || null;
    const active = state.config.activeRules?.[device.serial];
    const ambiguous = !device.serial || state.devices.filter(item => item.serial === device.serial).length > 1;
    const draft = state.draft?.[device.serial] || null;
    const status = mountState(device);
    const model = [device.vendor, device.model].filter(Boolean).join(" ") || "未知型号";
    const current = currentMountName(device);
    const mountName = draft?.mountName ?? rule?.mountName ?? "";
    const target = draft?.target ?? rule?.mapTarget ?? "";
    const enabled = draft ? Boolean(draft.enabled) : (rule ? Boolean(rule.enabled) : true);
    const mapEnabled = draft ? Boolean(draft.mapEnabled) : (rule ? Boolean(rule.mapEnabled) : false);
    const nameFromMapping = draft?.nameFromMapping ?? rule?.nameFromMapping ?? false;

    // Saved rules can be applied; dirty forms may also be applied directly.
    // Button state machine (per card):
    //   initial: nothing changed, nothing saved -> all disabled
    //   dirty:   inputs changed, not yet saved    -> save+reset+apply enabled
    //   saved:   saved but not yet applied        -> apply enabled, save+reset disabled
    //   applied: activated                        -> reset+retry enabled
    //   reset:   reset back to defaults           -> save enabled, apply+reset disabled
    const st = state.cardState[device.serial] || "initial";
    const busy = state.busySerials.has(device.serial);
    const canSave = !busy && (st === "dirty" || st === "reset");
    const canApply = !busy && ["dirty", "reset", "saved", "applied"].includes(st);
    const canReset = !busy && (st === "dirty" || st === "applied" || st === "saved");

    const card = document.createElement("article");
    card.className = "info-card rule-card";
    card.dataset.serial = device.serial;
    card.innerHTML = `
      <div class="card-head">
        <span class="device-icon">${DISK_ICON}</span>
        <div class="card-identity">
          <div class="card-title-line">
            <span class="card-title">${escapeHTML(mountName || current || "未命名")}</span>
            <span class="status-chip ${status.cls}">${status.text}</span>
            ${ruleStatusChips(rule, active, state.runtimeStates[device.serial])}
          </div>
          <span class="card-subtitle">${escapeHTML(device.path)} · ${escapeHTML(model)}</span>
        </div>
        <div class="card-action"><span class="rule-badge">SN ${escapeHTML(device.serial)}</span></div>
      </div>
      <div class="card-details">
        <div class="detail-item"><span class="detail-label">容量</span><span class="detail-value">${formatBytes(device.size)}</span></div>
        <div class="detail-item"><span class="detail-label">已用</span><span class="detail-value">${formatBytes(device.usedSize)}${device.size > 0 ? `（${(device.usedSize / device.size * 100).toFixed(1)}%）` : ""}</span></div>
        <div class="detail-item"><span class="detail-label">文件系统</span><span class="detail-value">${escapeHTML((device.fsType || "未知").toUpperCase())}</span></div>
        <div class="detail-item"><span class="detail-label">当前挂载名</span><span class="detail-value mono">${escapeHTML(current || "未挂载")}</span></div>
      </div>

      <div class="rule-fields">
        <div class="rule-section mapping-section">
          <div class="rule-section-title">① 映射到「我的文件」<span class="mapping-note">（目标须为已创建的空文件夹）</span></div>
          <div class="rule-row">
            <div class="rule-field rule-field-grow">
              <div class="path-control">
                <input id="target-${escapeHTML(device.serial)}" class="rule-input mono" type="text" aria-label="映射目标文件夹" spellcheck="false" autocomplete="off" value="${escapeHTML(target)}" placeholder="选择文件夹" readonly>
                <button class="secondary rule-browse" type="button">选择文件夹</button>
              </div>
            </div>
            <label class="check-row fn-checkbox rule-toggle">
              <input class="rule-map-enabled" type="checkbox" ${mapEnabled ? "checked" : ""}>
              <span class="checkbox-box" aria-hidden="true"></span><span>启用映射</span>
            </label>
          </div>
        </div>
        <div class="rule-section rename-section">
          <div class="rule-section-title">② 外接存储名称</div>
          <div class="rule-row">
            <div class="rule-field rename-name-field">
              <input id="name-${escapeHTML(device.serial)}" class="rule-input" type="text" aria-label="外接存储名称" maxlength="64" spellcheck="false" autocomplete="off" value="${escapeHTML(mountName)}" placeholder="自定义名称">
            </div>
            <label class="check-row fn-checkbox rule-toggle">
              <input class="rule-enabled" type="checkbox" ${enabled ? "checked" : ""}>
              <span class="checkbox-box" aria-hidden="true"></span><span>启用改名</span>
            </label>
            <label class="check-row fn-checkbox rule-toggle">
              <input class="rule-name-linked" type="checkbox" ${nameFromMapping ? "checked" : ""}>
              <span class="checkbox-box" aria-hidden="true"></span><span>同映射目录</span>
            </label>
          </div>
        </div>
      </div>
      <div class="card-actions">
        <button class="secondary rule-reset" type="button" ${canReset ? "" : "disabled"}>重置</button>
        <button class="primary rule-save" type="button" ${canSave ? "" : "disabled"}>保存配置</button>
        <button class="secondary rule-apply" type="button" ${canApply ? "" : "disabled"}>应用</button>
      </div>`;
    syncNameLink(card);
    if (state.busySerials.has(device.serial)) setCardBusy(card, true);
    if (ambiguous) {
      card.querySelectorAll("input, button").forEach(el => el.disabled = true);
      const note = document.createElement("p"); note.className = "rule-hint";
      note.textContent = "缺少唯一序列号，或同一硬盘有多个外接分区；为避免误操作，暂不支持修改。";
      card.append(note);
    }
    cards.append(card);
  }
}

function renderEvents(events) {
  const list = $("#eventList");
  list.replaceChildren();
  $("#eventsEmpty").hidden = events.length > 0;
  const labels = { success: "成功", error: "错误", warning: "警告", info: "信息" };
  for (const event of events) {
    const item = document.createElement("li");
    item.innerHTML = `<span class="event-level status-chip ${escapeHTML(event.level)}">${labels[event.level] || "信息"}</span><span>${escapeHTML(event.message)}</span><time class="event-time">${formatTime(event.time)}</time>`;
    list.append(item);
  }
}

let refreshing = false;
async function loadAll(showError = true) {
  if (refreshing || state.busySerials.size) return;
  refreshing = true;
  try {
    const [status, devices, events] = await Promise.all([request("/status"), request("/devices"), request("/events")]);
    state.uid = status.uid;
    state.config = status.config;
    state.devices = devices.devices || [];
    state.rules = devices.rules || {};
    state.config.activeRules = devices.activeRules || status.config.activeRules || {};
    state.runtimeStates = devices.states || {};
    // Initialize per-card state only for cards not yet tracked, so a
    // save/apply/reset transition survives the reload that follows it.
    for (const device of state.devices) {
      if (state.cardState[device.serial] === undefined) {
        const rule = state.rules[device.serial];
        const active = state.config.activeRules?.[device.serial];
        state.cardState[device.serial] = !rule ? "initial" : active?.updatedAt === rule.updatedAt ? "applied" : "saved";
      }
    }
    captureDrafts();
    renderDevices();
    renderEvents(events.events || []);
    mountLastRefresh = `更新于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    mountRefreshError = "";
    renderRefreshStatus();
  } catch (error) {
    mountRefreshError = error.message;
    renderRefreshStatus();
    if (showError) toast(error.message, "error");
  } finally { refreshing = false; }
}

function readRuleFromCard(card) {
  syncNameLink(card);
  const serial = card.dataset.serial;
  const device = state.devices.find((item) => item.serial === serial);
  if (!device) return null;
  const mountName = card.querySelector(".rule-input[id^='name-']").value.trim();
  const target = card.querySelector(".rule-input[id^='target-']").value.trim();
  const enabled = card.querySelector(".rule-enabled").checked;
  const mapEnabled = card.querySelector(".rule-map-enabled").checked;
  return {
    serial: device.serial,
    model: [device.vendor, device.model].filter(Boolean).join(" ").trim(),
    mountName,
    enabled,
    mapEnabled,
    mapTarget: target || "",
    nameFromMapping: Boolean(card.querySelector(".rule-name-linked")?.checked),
  };
}

async function persistCardRule(rule) {
  if (rule.enabled && !rule.mountName) throw new Error("请填写挂载名称");
  if (rule.mapEnabled && !rule.mapTarget) throw new Error("请先选择映射目标文件夹");
  const result = await request("/rules", { method: "POST", body: rule });
  state.config = result.config;
  state.rules = result.config.rules || {};
  delete state.draft[rule.serial];
  state.cardState[rule.serial] = "saved";
  return state.rules[rule.serial];
}

async function saveRule(card) {
  if (state.busySerials.has(card.dataset.serial)) return;
  const rule = readRuleFromCard(card);
  if (!rule) return;
  const button = card.querySelector(".rule-save");
  setCardBusy(card, true);
  setBusy(button, true, "保存中...");
  let saved = false;
  try {
    await persistCardRule(rule);
    saved = true;
    toast("配置已暂存，点击「应用」后生效", "success");
  } catch (error) { toast(error.message, "error"); }
  finally { setBusy(button, false); setCardBusy(card, false); }
  if (saved) await loadAll(false);
}

async function applyRule(card) {
  const serial = card.dataset.serial;
  if (state.busySerials.has(serial)) return;
  const rule = readRuleFromCard(card);
  if (!rule) return;
  const button = card.querySelector(".rule-apply");
  setCardBusy(card, true);
  setBusy(button, true, "应用中...");
  let accepted = false;
  let staged = false;
  try {
    const needsSave = !state.rules[serial] || ["dirty", "reset"].includes(state.cardState[serial]);
    const savedRule = needsSave ? await persistCardRule(rule) : state.rules[serial];
    staged = needsSave;
    await request("/apply", { method: "POST", body: { serial, expectedUpdatedAt: savedRule.updatedAt } });
    state.cardState[serial] = "applied";
    accepted = true;
    toast("已提交应用，完成状态将自动更新", "info");
  } catch (error) { toast(error.message + (staged ? "（配置已暂存，可重试应用）" : ""), "error"); }
  finally { setBusy(button, false); setCardBusy(card, false); }
  if (accepted || staged) await loadAll(false);
  if (accepted) setTimeout(() => loadAll(false), 2500);
}

async function resetRule(card) {
  const serial = card.dataset.serial;
  if (state.busySerials.has(serial)) return;
  const button = card.querySelector(".rule-reset");
  setBusy(button, true, "重置中...");
  try {
    await request("/rules/reset", { method: "POST", body: { serial } });
    delete state.rules[serial];
    delete state.draft[serial];
    state.cardState[serial] = "initial";
    toast("已重置为默认", "success");
    await loadAll(false);
    setTimeout(() => loadAll(false), 3000);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusy(button, false);
    if (card.isConnected) updateCardButtons(card);
  }
}

// ---- 文件夹选择器 ----

const directoryState = { targetCard: null, path: "", roots: [], dirs: [], requestId: 0 };

async function openDirectoryPicker(card) {
  directoryState.targetCard = card;
  try {
    const initial = await request("/directories");
    directoryState.roots = initial.roots;
    if (!initial.roots.length) { toast("没有可用的用户存储目录", "error"); return; }
    await loadDirectory(card.querySelector(".rule-input[id^='target-']").value || initial.roots[0]);
    $("#directoryDialog").showModal();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function loadDirectory(path) {
  const requestId = ++directoryState.requestId;
  $("#chooseDirectory").disabled = true;
  try {
    const result = await request(`/directories?path=${encodeURIComponent(path)}`);
    if (requestId !== directoryState.requestId) return;
    directoryState.path = result.path;
    directoryState.roots = result.roots;
    directoryState.dirs = result.directories;
    renderDirectoryPicker();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderDirectoryPicker() {
  const pathEl = $("#directoryPath");
  const listEl = $("#directoryList");
  const rootsEl = $("#directoryRoots");
  pathEl.textContent = directoryState.path;
  pathEl.title = directoryState.path;
  const activeRoot = directoryState.roots.find((root) => directoryState.path === root || directoryState.path.startsWith(`${root}/`));
  $("#directoryUp").disabled = !activeRoot || directoryState.path === activeRoot;

  rootsEl.replaceChildren();
  for (const root of directoryState.roots) {
    const btn = document.createElement("button");
    btn.className = "directory-root" + (root === activeRoot ? " active" : "");
    btn.type = "button";
    btn.textContent = `存储空间 ${root.match(/^\/vol(\d+)\//)?.[1] || root}`;
    btn.title = root;
    btn.onclick = () => loadDirectory(root);
    rootsEl.append(btn);
  }

  listEl.replaceChildren();
  if (directoryState.path !== activeRoot) {
    const up = document.createElement("button");
    up.className = "directory-item";
    up.type = "button";
    up.innerHTML = `<span class="directory-folder" aria-hidden="true">↰</span><span class="directory-name">上级目录</span>`;
    up.onclick = () => loadDirectory(directoryState.path.slice(0, directoryState.path.lastIndexOf("/")));
    listEl.append(up);
  }
  for (const name of directoryState.dirs) {
    const btn = document.createElement("button");
    btn.className = "directory-item";
    btn.type = "button";
    btn.title = name;
    btn.innerHTML = `<span class="directory-folder" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M3 5.75A2.75 2.75 0 0 1 5.75 3h3.34c.73 0 1.43.29 1.94.8l1.2 1.2h6.02A2.75 2.75 0 0 1 21 7.75v8.5A2.75 2.75 0 0 1 18.25 19H5.75A2.75 2.75 0 0 1 3 16.25V5.75Z"/></svg></span><span class="directory-name">${escapeHTML(name)}</span>`;
    btn.onclick = () => loadDirectory(`${directoryState.path}/${name}`);
    listEl.append(btn);
  }
  $("#directoryEmpty").hidden = directoryState.dirs.length !== 0;
  $("#chooseDirectory").disabled = !activeRoot || directoryState.path === activeRoot;
}

function chooseDirectory() {
  const card = directoryState.targetCard;
  if (!card || !card.isConnected || $("#chooseDirectory").disabled) return;
  const targetInput = card.querySelector(".rule-input[id^='target-']");
  targetInput.value = directoryState.path;
  const serial = card.dataset.serial;
  if (serial) {
    syncNameLink(card);
    state.cardState[serial] = "dirty";
    updateCardButtons(card);
  }
  $("#directoryDialog").close();
  syncNameLink(card);
  toast("已选择文件夹，可直接应用或暂存配置", "info");
}

function directoryUp() {
  const activeRoot = directoryState.roots.find((root) => directoryState.path === root || directoryState.path.startsWith(`${root}/`));
  if (!activeRoot || directoryState.path === activeRoot) return;
  loadDirectory(directoryState.path.slice(0, directoryState.path.lastIndexOf("/")));
}

let aboutLoading = false;
async function loadAbout() {
  if (aboutLoading) return;
  aboutLoading = true;
  $("#latestVersion").textContent = "加载中…";
  try {
    await Promise.all([
      request("/version").then(data => { $("#currentVersion").textContent = data.version; }).catch(() => { $("#currentVersion").textContent = "获取失败"; }),
      request("/update").then(data => { $("#latestVersion").textContent = data.latestVersion; }).catch(error => { $("#latestVersion").textContent = error.message; }),
    ]);
  } finally { aboutLoading = false; }
}

let currentModule = "mount";
let diskPage = "overview";
let mountPage = "devices";
let diskStatus = "";
let mountLastRefresh = "";
let mountRefreshError = "";
function renderRefreshStatus() {
  const label = $("#lastRefresh");
  if (currentModule === "mount") {
    label.textContent = [mountLastRefresh, mountRefreshError ? "刷新失败" : ""].filter(Boolean).join(" · ");
    label.title = mountRefreshError;
  } else {
    label.textContent = currentModule === "disk" ? diskStatus : "";
    label.title = "";
  }
}
function sendDisk(message) { $("#diskFrame").contentWindow?.postMessage(message, location.origin); }
function selectDiskTab(page) {
  diskPage = page;
  $$(".disk-tab").forEach(item => {
    item.classList.toggle("active", item.dataset.page===page);
    item.setAttribute("aria-selected", String(item.dataset.page===page));
  });
}
function switchModule(module) {
  currentModule = module;
  if (module === "about") loadAbout();
  $$(".module-tab").forEach(item => {
    item.classList.toggle("active",item.dataset.module===module);
    item.setAttribute("aria-selected",String(item.dataset.module===module));
  });
  $("#mountTabs").hidden = module !== "mount";
  $("#diskTabs").hidden = module !== "disk";
  $("#diskView").hidden = module !== "disk";
  $("#aboutView").hidden = module !== "about";
  $("#aboutHeading").hidden = module !== "about";
  $("#refreshButton").hidden = module === "about";
  $("#lastRefresh").hidden = module === "about";
  $$(".view").forEach(view => view.classList.toggle("active",module === "mount" && view.id===`${mountPage}View`));
  $("#exportLogsBtn").hidden = module !== "mount" || mountPage !== "logs";
  renderRefreshStatus();
  if (module === "disk") {
    const frame = $("#diskFrame");
    if (!frame.getAttribute("src")) frame.src = frame.dataset.src;
    else sendDisk({type:"hm-disk-page",page:diskPage});
  }
}
function bindEvents() {
  $$(".module-tab").forEach(button => button.addEventListener("click", () => switchModule(button.dataset.module)));
  $$(".disk-tab").forEach(button => button.addEventListener("click", () => {
    selectDiskTab(button.dataset.page);
    sendDisk({type:"hm-disk-page",page:diskPage});
  }));
  window.addEventListener("message", event => {
    if (event.origin !== location.origin || event.source !== $("#diskFrame").contentWindow) return;
    if (event.data?.type === "hm-disk-ready") sendDisk({type:"hm-disk-page",page:diskPage});
    if (event.data?.type === "hm-disk-page" && ["overview","history","logs"].includes(event.data.page)) selectDiskTab(event.data.page);
    if (event.data?.type === "hm-disk-status" && typeof event.data.text === "string") {
      diskStatus = event.data.text;
      if (currentModule === "disk") renderRefreshStatus();
    }
  });
  $$(".tab").forEach((tab) => tab.addEventListener("click", async () => {
    mountPage = tab.dataset.view;
    $$(".tab").forEach((item) => item.classList.toggle("active", item.dataset.view === tab.dataset.view));
    $$(".tab").forEach((item) => item.setAttribute("aria-selected", String(item.dataset.view === tab.dataset.view)));
    $$(".view").forEach((view) => view.classList.toggle("active", view.id === `${tab.dataset.view}View`));
    $("#exportLogsBtn").hidden = tab.dataset.view !== "logs";
    if (tab.dataset.view === "activity") {
      try { renderEvents((await request("/events")).events); } catch (error) { toast(error.message, "error"); }
    }
    if (tab.dataset.view === "logs") {
      loadLogContent();
    }
  }));
  $("#refreshButton").addEventListener("click", async (event) => {
    if (currentModule === "disk") { sendDisk({type:"hm-disk-refresh"}); return; }
    const button = event.currentTarget;
    setBusy(button, true, "刷新中...");
    try {
      await loadAll();
    } finally {
      setBusy(button, false);
    }
  });
  $("#deviceCards").addEventListener("click", (event) => {
    const saveButton = event.target.closest(".rule-save");
    const applyButton = event.target.closest(".rule-apply");
    const resetButton = event.target.closest(".rule-reset");
    const browseButton = event.target.closest(".rule-browse");
    const card = event.target.closest(".rule-card");
    if (saveButton && card) saveRule(card);
    if (applyButton && card) applyRule(card);
    if (resetButton && card) resetRule(card);
    if (browseButton && card) openDirectoryPicker(card);
  });
  // Any change to a card's inputs marks it dirty: save and reset become
  // available, including direct apply. We only
  // toggle the buttons in place — rebuilding the card here would steal focus
  // from the input and undo a just-clicked checkbox.
  $("#deviceCards").addEventListener("input", (event) => {
    const card = event.target.closest(".rule-card");
    if (!card) return;
    const serial = card.dataset.serial;
    if (!serial) return;
    syncNameLink(card);
    state.cardState[serial] = "dirty";
    updateCardButtons(card);
  });
}

function updateCardButtons(card) {
  const serial = card.dataset.serial;
  const st = state.cardState[serial] || "initial";
  const busy = state.busySerials.has(serial);
  const canSave = !busy && (st === "dirty" || st === "reset");
  const canApply = !busy && ["dirty", "reset", "saved", "applied"].includes(st);
  const canReset = !busy && (st === "dirty" || st === "applied" || st === "saved");
  const saveBtn = card.querySelector(".rule-save");
  const applyBtn = card.querySelector(".rule-apply");
  const resetBtn = card.querySelector(".rule-reset");
  if (saveBtn) saveBtn.disabled = !canSave;
  if (applyBtn) applyBtn.disabled = !canApply;
  if (resetBtn) resetBtn.disabled = !canReset;
}

async function loadLogContent() {
  const pre = $("#logContent");
  const summary = $("#logSizeInfo");
  if (!pre) return;
  try {
    const data = await request("/log-content");
    state.rawLogLines = data.lines || [];
    if (summary && data.logSize) {
      summary.textContent = `(${formatBytes(data.logSize)})`;
    }
    renderLogContent();
  } catch {
    pre.textContent = "读取日志失败";
  }
}

function renderLogContent() {
  const pre = $("#logContent");
  if (!pre) return;
  const filterError = $("#logFilterError").checked;
  let lines = state.rawLogLines || [];
  if (filterError) {
    lines = lines.filter((line) =>
      /FAIL|error|错误|失败|ERROR|\[error\]/i.test(line)
    );
  }
  pre.textContent = lines.join("\n") || (filterError ? "（无错误日志）" : "（日志为空）");
}

async function downloadLogs() {
  const button = $("#exportLogsBtn");
  setBusy(button, true, "导出中...");
  try {
    const response = await fetch(`${API}/logs`);
    if (!response.ok) throw new Error("导出失败");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `hc620bind-debug-${new Date().toISOString().slice(0, 10)}.txt`;
    a.click();
    URL.revokeObjectURL(url);
    toast("日志已导出", "success");
  } catch (error) {
    toast("导出日志失败: " + error.message, "error");
  } finally {
    setBusy(button, false);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  syncTheme();
  bindTheme();
  bindEvents();
  $("#directoryUp").addEventListener("click", directoryUp);
  $("#chooseDirectory").addEventListener("click", chooseDirectory);
  $$(".directory-close").forEach((button) => button.addEventListener("click", () => $("#directoryDialog").close()));
  $("#exportLogsBtn").addEventListener("click", downloadLogs);
  $("#logFilterError").addEventListener("change", renderLogContent);
  loadAll();
  setInterval(() => {
    if (currentModule !== "mount" || document.hidden || state.busySerials.size || $("#directoryDialog").open || document.activeElement?.closest(".rule-card") || Object.values(state.cardState).includes("dirty")) return;
    loadAll(false);
  }, 15000);
});
