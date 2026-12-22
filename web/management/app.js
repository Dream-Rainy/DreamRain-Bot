"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (cls) element.className = cls;
    return element;
  };

  const API_ROOT = "/manage/api/";
  const MODULE_META = {
    account: { path: "/manage/account/", title: "账号中心" },
    clanbattle: { path: "/manage/clanbattle/", title: "公会战" },
    aliases: { path: "/manage/aliases/", title: "别名审批" },
    tournament: { path: "/manage/tournament/", title: "赛事管理" },
    permissions: { path: "/manage/permissions/", title: "权限管理" },
  };
  const BUSINESS_PRIORITY = ["clanbattle", "tournament", "aliases", "permissions"];
  const PANEL_IDS = [
    "auth-panel",
    "account-panel",
    "forbidden-panel",
    "clan-panel",
    "aliases-panel",
    "tournament-panel",
    "permissions-panel",
  ];
  const tabs = {
    status: "会战状态",
    daily: "今日出刀",
    members: "五日明细",
    ranges: "刀伤分档",
    queues: "登记队列",
    carryover: "补偿库存",
    settings: "播报设置",
    people: "人员管理",
    records: "出刀纠正",
  };

  let profile = null;
  let currentModule = null;
  let view = "status";
  let offset = 0;
  let generation = 0;
  let aliasMounted = false;
  let tournamentMounted = null;
  let permissionsMounted = null;
  let settings = null;
  let revision = 0;
  let expiryTimer = null;
  let bindState = null;
  let resetState = null;
  let bindPollTimer = null;
  let bindCountdownTimer = null;
  let bindPollBusy = false;
  let resetPollTimer = null;
  let resetCountdownTimer = null;
  let resetPollBusy = false;
  let lastResetUsername = "";

  const cached = new Map();
  const pending = new Map();
  const readable = path =>
    /^clanbattle\/(status|daily|members|ranges|queues|carryover|people|records)\?/.test(path);

  function notice(text, error = false) {
    $("notice").textContent = text;
    $("notice").className = error ? "error" : "";
    $("notice").hidden = !text;
  }

  function setFieldError(id, text) {
    const element = $(id);
    if (!element) return;
    element.textContent = text || "";
    element.hidden = !text;
  }

  function invalidate() {
    revision++;
    cached.clear();
    pending.clear();
    clearTimeout(expiryTimer);
  }

  function timing(name, start) {
    performance.clearMeasures(name);
    performance.measure(name, { start, end: performance.now() });
  }

  async function rawFetch(path, body) {
    const init = { credentials: "same-origin" };
    if (body !== undefined) {
      init.method = "POST";
      init.headers = {
        "Content-Type": "application/json",
        "X-Requested-With": "fetch",
      };
      init.body = JSON.stringify(body);
    }
    return fetch(API_ROOT + path, init);
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch {
      return {};
    }
  }

  async function api(path, body) {
    const reading = body === undefined && readable(path);
    const version = revision;
    const key = version + ":" + path;
    if (reading && pending.has(key)) return pending.get(key);

    const send = async () => {
      const start = performance.now();
      try {
        const response = await rawFetch(path, body);
        const data = await readJson(response);
        if (!response.ok) {
          if (response.status === 401) {
            enterUnauthenticated("登录已过期，请重新登录。", true);
          } else if (response.status === 403) {
            invalidate();
          }
          const error = new Error(data.detail || "操作失败");
          error.status = response.status;
          throw error;
        }
        if (body !== undefined && !path.split("?")[0].endsWith("/preview")) {
          invalidate();
        } else if (version !== revision) {
          throw new Error("数据已变化，请刷新核对。");
        }
        return data;
      } finally {
        timing("management.rpc", start);
      }
    };

    const task = send();
    if (reading) pending.set(key, task);
    try {
      return await task;
    } finally {
      if (pending.get(key) === task) pending.delete(key);
    }
  }

  async function jsonApi(path, body) {
    const response = await rawFetch(path, body);
    const data = await readJson(response);
    if (!response.ok) {
      const error = new Error(data.detail || "操作失败");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const input = document.createElement("textarea");
    input.value = text;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.append(input);
    input.select();
    const copied = document.execCommand("copy");
    input.remove();
    if (!copied) throw new Error("复制失败，请手动选择指令。");
  }

  function formatDate(value) {
    if (!value) return "—";
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return String(value);
    return parsed.toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
    });
  }

  function moduleNames(ids) {
    return ids
      .map(id => MODULE_META[id]?.title || id)
      .filter(Boolean)
      .join("、");
  }

  function hideAllPanels() {
    for (const id of PANEL_IDS) $(id).hidden = true;
  }

  function showPanel(id) {
    hideAllPanels();
    $(id).hidden = false;
  }

  function clearBindTimers() {
    if (bindPollTimer !== null) {
      clearInterval(bindPollTimer);
      bindPollTimer = null;
    }
    if (bindCountdownTimer !== null) {
      clearInterval(bindCountdownTimer);
      bindCountdownTimer = null;
    }
  }

  function clearResetTimers() {
    if (resetPollTimer !== null) {
      clearInterval(resetPollTimer);
      resetPollTimer = null;
    }
    if (resetCountdownTimer !== null) {
      clearInterval(resetCountdownTimer);
      resetCountdownTimer = null;
    }
  }

  function clearAuthTimers() {
    clearBindTimers();
    clearResetTimers();
  }

  function closePageMounts() {
    if (tournamentMounted) {
      tournamentMounted.close();
      tournamentMounted = null;
    }
    if (permissionsMounted) {
      permissionsMounted.close();
      permissionsMounted = null;
    }
  }

  function resetAliasPanel() {
    delete $("aliases-panel").dataset.mounted;
    $("aliases-panel").replaceChildren();
    aliasMounted = false;
  }

  function clearSensitiveInputs() {
    for (const id of [
      "login-password",
      "register-password",
      "register-confirm",
      "reset-new-password",
      "reset-confirm-password",
      "current-password",
      "new-password",
      "new-password-confirm",
    ]) {
      const input = $(id);
      if (input) input.value = "";
    }
  }

  function updateBotStatus() {
    const badge = $("bot-status");
    if (!profile) {
      badge.hidden = true;
      badge.className = "bot-status";
      badge.textContent = "";
      return;
    }
    const online = Boolean(profile.bot_online);
    badge.hidden = false;
    badge.className = "bot-status " + (online ? "online" : "offline");
    badge.textContent =
      (online ? "Bot 在线" : "Bot 离线") +
      (profile.permissions_stale ? " · 权限缓存" : "");
  }

  function renderModuleNav() {
    const nav = $("modules");
    nav.replaceChildren();
    if (!profile) {
      nav.hidden = true;
      return;
    }
    nav.hidden = false;
    const appendItem = id => {
      const button = node("button", MODULE_META[id].title);
      button.type = "button";
      button.dataset.module = id;
      button.setAttribute("aria-current", "false");
      button.onclick = () => select(id, true);
      nav.append(button);
    };
    appendItem("account");
    const seen = new Set(["account"]);
    for (const id of profile.modules || []) {
      if (!MODULE_META[id] || seen.has(id)) continue;
      seen.add(id);
      appendItem(id);
    }
  }

  function highlightNav() {
    for (const button of $("modules").children) {
      button.setAttribute(
        "aria-current",
        button.dataset.module === currentModule ? "page" : "false",
      );
    }
  }

  function groupEntries() {
    const groups =
      profile && profile.bound && Array.isArray(profile.clanbattle_groups)
        ? profile.clanbattle_groups
        : [];
    return groups.filter(group => group && group.id !== undefined && group.id !== null);
  }

  function populateGroupPicker() {
    const picker = $("group-picker");
    const input = $("group-id");
    const groups = groupEntries();
    picker.replaceChildren();
    if (!groups.length) {
      picker.hidden = true;
      picker.value = "";
      return;
    }
    picker.append(new Option("手动输入群号 / UUID", ""));
    for (const group of groups) {
      const id = String(group.id);
      const label = String(group.label || id);
      const suffix = group.editable === false ? " · 只读" : "";
      picker.append(new Option(label + suffix, id));
    }
    picker.hidden = false;
    const current = input.value.trim();
    if (current && groups.some(group => String(group.id) === current)) {
      picker.value = current;
    } else if (!current) {
      const first = String(groups[0].id);
      input.value = first;
      picker.value = first;
    } else {
      picker.value = "";
    }
  }

  function syncGroupPicker() {
    const picker = $("group-picker");
    if (picker.hidden) return;
    const value = $("group-id").value.trim();
    picker.value = Array.from(picker.options).some(option => option.value === value)
      ? value
      : "";
  }

  function applyProfile(next) {
    profile = next;
    const user = profile?.user || {};
    $("identity").textContent = user.display_name || user.username || "已登录";
    $("refresh-profile").hidden = false;
    $("logout").hidden = false;
    updateBotStatus();
    renderModuleNav();
    populateGroupPicker();
    highlightNav();
    if (currentModule === "account" && !$("account-panel").hidden) {
      renderAccount();
    }
  }

  function defaultModule() {
    if (!profile) return "account";
    const modules = Array.isArray(profile.modules) ? profile.modules : [];
    if (profile.bound) {
      const match = BUSINESS_PRIORITY.find(id => modules.includes(id));
      if (match) return match;
    }
    return "account";
  }

  async function redirectDefault() {
    const module = defaultModule();
    const target = MODULE_META[module].path;
    if (location.pathname !== target) {
      history.replaceState(null, "", target);
    }
    await select(module, false);
  }

  function renderForbidden(module) {
    $("forbidden-title").textContent = "无法访问此模块";
    if (!profile?.bound) {
      $("forbidden-message").textContent =
        "当前账号尚未绑定 QQ / OpenID 身份。请先前往账号中心完成绑定，再由机器人核验模块权限。";
    } else {
      const title = MODULE_META[module]?.title || "该";
      $("forbidden-message").textContent =
        `当前账号没有「${title}」模块的访问权限。请前往账号中心查看已授权模块，或联系管理员。`;
    }
  }

  function showNotFound() {
    clearAuthTimers();
    clearTimeout(expiryTimer);
    generation++;
    closePageMounts();
    currentModule = null;
    highlightNav();
    hideAllPanels();
    $("forbidden-title").textContent = "页面不存在";
    $("forbidden-message").textContent = "没有找到对应的管理工作台页面。";
    $("page-title").textContent = "管理工作台";
    showPanel("forbidden-panel");
    notice("");
  }

  function enterUnauthenticated(message = "", error = false) {
    invalidate();
    generation++;
    clearAuthTimers();
    closePageMounts();
    profile = null;
    currentModule = null;
    bindState = null;
    resetState = null;
    $("group-id").value = "";
    $("group-picker").replaceChildren();
    $("group-picker").hidden = true;
    $("report").replaceChildren();
    $("identity").textContent = "未登录";
    $("refresh-profile").hidden = true;
    $("logout").hidden = true;
    $("bot-status").hidden = true;
    $("modules").replaceChildren();
    $("modules").hidden = true;
    hideAllPanels();
    showPanel("auth-panel");
    $("page-title").textContent = "登录";
    switchAuthTab("login");
    clearSensitiveInputs();
    if (location.pathname !== "/manage/login/") {
      history.replaceState(null, "", "/manage/login/");
    }
    window.setTimeout(resetAliasPanel, 0);
    notice(message, error);
  }

  function showLoginRoute() {
    clearAuthTimers();
    clearTimeout(expiryTimer);
    generation++;
    closePageMounts();
    currentModule = null;
    hideAllPanels();
    $("page-title").textContent = "登录";
    showPanel("auth-panel");
    switchAuthTab("login");
    if (location.pathname !== "/manage/login/") {
      history.replaceState(null, "", "/manage/login/");
    }
  }

  async function reloadProfile(force = false) {
    try {
      const next = await jsonApi("me" + (force ? "?refresh=1" : ""));
      applyProfile(next);
      return next;
    } catch (error) {
      if (error.status === 401) {
        enterUnauthenticated("登录已过期，请重新登录。", true);
      }
      throw error;
    }
  }

  function setAuthTab(tab) {
    const allowed = ["login", "register", "reset"];
    const selected = allowed.includes(tab) ? tab : "login";
    for (const button of document.querySelectorAll("[data-auth-tab]")) {
      button.setAttribute(
        "aria-current",
        button.dataset.authTab === selected ? "page" : "false",
      );
    }
    $("auth-login-card").hidden = selected !== "login";
    $("auth-register-card").hidden = selected !== "register";
    $("auth-reset-card").hidden = selected !== "reset";
  }

  function switchAuthTab(tab) {
    setAuthTab(tab);
    if (tab !== "reset") {
      clearResetTimers();
    } else {
      renderResetGuide();
      if (
        resetState &&
        ["pending", "bot_verified"].includes(resetState.status)
      ) {
        startResetTimers(resetState.status === "pending");
      } else {
        clearResetTimers();
      }
    }
  }

  function renderResetGuide() {
    const startForm = $("reset-start-form");
    const guide = $("reset-guide");
    if (!resetState) {
      startForm.hidden = false;
      guide.hidden = true;
      $("reset-complete-form").hidden = true;
      return;
    }
    startForm.hidden = true;
    guide.hidden = false;
    $("reset-code").textContent = resetState.code;
    $("reset-command").textContent = `/web reset ${resetState.code}`;
    const labels = {
      pending: "等待机器人在 QQ / OpenID 会话中完成核验…",
      bot_verified: "机器人已核验身份，请设置新密码。",
      consumed: "密码重置已完成，请使用新密码登录。",
      rejected: "机器人在会话中拒绝了本次重置请求，请重新发起。",
      expired: "重置码不存在或已过期，请重新发起。",
    };
    $("reset-status").textContent = labels[resetState.status] || resetState.status;
    $("reset-complete-form").hidden = resetState.status !== "bot_verified";
    $("reset-restart").textContent =
      resetState.status === "consumed" ? "返回登录" : "重新开始";
    updateResetCountdown();
  }

  function updateResetCountdown() {
    if (!resetState) return;
    if (["consumed", "rejected", "expired"].includes(resetState.status)) {
      $("reset-countdown").textContent = "";
      return;
    }
    const left = Math.max(0, Math.ceil((resetState.expiresAt - Date.now()) / 1000));
    $("reset-countdown").textContent =
      `重置码剩余 ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (left === 0) {
      clearResetTimers();
      resetState.status = "expired";
      renderResetGuide();
      setFieldError("reset-start-error", "重置码已过期，请重新获取。");
    }
  }

  function startResetTimers(withPolling) {
    clearResetTimers();
    resetCountdownTimer = setInterval(updateResetCountdown, 1000);
    if (withPolling) {
      resetPollTimer = setInterval(pollResetStatus, 2500);
    }
    updateResetCountdown();
  }

  async function pollResetStatus() {
    if (!resetState || resetPollBusy || resetState.status !== "pending") return;
    resetPollBusy = true;
    const code = resetState.code;
    try {
      const data = await jsonApi(
        "auth/reset/status?code=" + encodeURIComponent(code),
      );
      if (!resetState || resetState.code !== code) return;
      resetState.status = data.status;
      if (Number.isFinite(data.expires_in)) {
        resetState.expiresAt = Date.now() + data.expires_in * 1000;
      }
      if (data.status === "bot_verified") {
        if (resetPollTimer !== null) {
          clearInterval(resetPollTimer);
          resetPollTimer = null;
        }
      } else if (["consumed", "rejected"].includes(data.status)) {
        clearResetTimers();
      }
      renderResetGuide();
    } catch (error) {
      if (error.status === 404) {
        clearResetTimers();
        if (resetState && resetState.code === code) {
          resetState.status = "expired";
          renderResetGuide();
        }
      } else if (resetState && resetState.code === code) {
        $("reset-status").textContent = "状态查询暂时失败，正在重试…";
      }
    } finally {
      resetPollBusy = false;
    }
  }

  function renderChips(container, items, emptyText) {
    container.replaceChildren();
    if (!items.length) {
      container.append(node("span", emptyText, "muted"));
      return;
    }
    for (const item of items) {
      container.append(node("span", item, "chip"));
    }
  }

  function appendFact(list, label, value) {
    const row = node("div");
    row.append(node("dt", label), node("dd", value || "—"));
    list.append(row);
  }

  function renderAccount() {
    if (!profile) return;
    const user = profile.user || {};
    $("account-username").textContent = user.username || "—";
    $("account-display-name").textContent = user.display_name || "未设置";
    $("account-bound-state").textContent = profile.bound
      ? "已绑定"
      : "未绑定";

    const roles = [];
    if (profile.admin) roles.push("超级用户");
    for (const capability of profile.capabilities || []) {
      const value = String(capability);
      if (!roles.includes(value)) roles.push(value);
    }
    renderChips($("account-roles"), roles, "无额外角色或能力");

    const modules = ["账号中心"];
    for (const id of profile.modules || []) {
      const title = MODULE_META[id]?.title || String(id);
      if (!modules.includes(title)) modules.push(title);
    }
    renderChips($("account-modules"), modules, "仅账号中心");

    const summary = $("account-binding-summary");
    summary.replaceChildren();
    if (profile.bound && profile.binding) {
      const binding = profile.binding;
      const facts = node("dl", undefined, "account-facts");
      appendFact(
        facts,
        "外部身份",
        binding.external_label ||
          (binding.legacy_qq ? `QQ ${binding.legacy_qq}` : "已绑定"),
      );
      appendFact(facts, "适配器", binding.primary_adapter);
      appendFact(facts, "QQ", binding.legacy_qq);
      appendFact(facts, "用户 UUID", binding.subject_uuid);
      appendFact(facts, "绑定时间", formatDate(binding.bound_at));
      summary.append(facts);
    } else {
      summary.append(
        node(
          "p",
          "尚未绑定 QQ / OpenID 身份。绑定后可解锁机器人核验的模块与权限。",
          "inline-warning",
        ),
      );
    }

    $("bind-generate").textContent = profile.bound
      ? "重新绑定身份"
      : "生成绑定码";
    $("bind-unbind").hidden = !profile.bound;
    renderBindFlow();
  }

  function renderBindFlow() {
    const flow = $("bind-flow");
    if (!bindState) {
      flow.hidden = true;
      return;
    }
    flow.hidden = false;
    $("bind-code").textContent = bindState.code;
    $("bind-command").textContent = `/web bind ${bindState.code}`;
    const candidate = bindState.candidate;
    const verified = bindState.status === "bot_verified" && candidate;
    $("bind-candidate").hidden = !verified;
    $("bind-state").textContent = verified
      ? "机器人已核验候补身份，请确认是否为本人。"
      : "等待机器人在 QQ / OpenID 会话中核验身份…";
    if (verified) {
      $("bind-candidate-adapter").textContent = candidate.adapter || "—";
      $("bind-candidate-name").textContent = candidate.display_name || "—";
      $("bind-candidate-label").textContent = candidate.external_label || "—";
      $("bind-candidate-qq").textContent = candidate.legacy_qq || "—";
    }
    updateBindCountdown();
  }

  function updateBindCountdown() {
    if (!bindState) return;
    const left = Math.max(0, Math.ceil((bindState.expiresAt - Date.now()) / 1000));
    $("bind-countdown").textContent =
      `绑定码剩余 ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (left === 0) {
      clearBindTimers();
      bindState = null;
      renderAccount();
      notice("绑定码已过期，请重新生成。", true);
    }
  }

  function startBindTimers(withPolling) {
    clearBindTimers();
    bindCountdownTimer = setInterval(updateBindCountdown, 1000);
    if (withPolling) {
      bindPollTimer = setInterval(pollBindStatus, 2500);
    }
    updateBindCountdown();
  }

  function applyBindStatus(data) {
    if (!bindState) return;
    if (!data.code || !["pending", "bot_verified"].includes(data.status)) {
      clearBindTimers();
      bindState = null;
      renderAccount();
      notice("绑定码已过期，请重新生成。", true);
      return;
    }
    if (data.code !== bindState.code) {
      bindState = {
        code: data.code,
        expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
        status: data.status,
        candidate: data.candidate || null,
      };
    } else {
      bindState.status = data.status;
      bindState.candidate = data.candidate || null;
      if (Number.isFinite(data.expires_in)) {
        bindState.expiresAt = Date.now() + data.expires_in * 1000;
      }
    }
    if (bindState.status === "bot_verified" && bindPollTimer !== null) {
      clearInterval(bindPollTimer);
      bindPollTimer = null;
    }
    renderBindFlow();
  }

  async function pollBindStatus() {
    if (!bindState || bindState.status !== "pending" || bindPollBusy) return;
    bindPollBusy = true;
    const code = bindState.code;
    try {
      const data = await jsonApi("account/bind/status");
      if (!bindState || bindState.code !== code) return;
      applyBindStatus(data);
    } catch (error) {
      if (error.status === 401) {
        clearBindTimers();
        enterUnauthenticated("登录已过期，请重新登录。", true);
      } else if (bindState && bindState.code === code) {
        $("bind-state").textContent = "状态查询暂时失败，正在重试…";
      }
    } finally {
      bindPollBusy = false;
    }
  }

  async function resumeBindStatus() {
    if (currentModule !== "account") return;
    if (bindState) {
      renderBindFlow();
      startBindTimers(bindState.status === "pending");
      return;
    }
    try {
      const data = await jsonApi("account/bind/status");
      if (currentModule !== "account") return;
      if (data.code && ["pending", "bot_verified"].includes(data.status)) {
        bindState = {
          code: data.code,
          expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
          status: data.status,
          candidate: data.candidate || null,
        };
        renderBindFlow();
        startBindTimers(data.status === "pending");
      } else {
        bindState = null;
        renderBindFlow();
      }
    } catch (error) {
      if (error.status === 401) {
        enterUnauthenticated("登录已过期，请重新登录。", true);
      } else {
        notice(error.message, true);
      }
    }
  }

  function handleAccountError(error, errorId = "") {
    if (error.status === 401) {
      clearAuthTimers();
      enterUnauthenticated("登录已过期，请重新登录。", true);
    } else if (errorId) {
      setFieldError(errorId, error.message);
    } else {
      notice(error.message, true);
    }
  }

  async function generateBindCode() {
    const button = $("bind-generate");
    button.disabled = true;
    clearBindTimers();
    try {
      const data = await jsonApi("account/bind/start", {});
      if (!data.code) throw new Error("未能生成绑定码");
      bindState = {
        code: data.code,
        expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
        status: "pending",
        candidate: null,
      };
      renderBindFlow();
      startBindTimers(true);
      notice("绑定码已生成，请在机器人会话中完成核验。");
    } catch (error) {
      handleAccountError(error);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function confirmBind() {
    if (!bindState) return;
    const button = $("bind-confirm");
    button.disabled = true;
    const previousModules = new Set(profile?.modules || []);
    try {
      const next = await jsonApi("account/bind/confirm", {
        code: bindState.code,
      });
      clearAuthTimers();
      bindState = null;
      applyProfile(next);
      const modules = Array.isArray(next.modules) ? next.modules : [];
      const unlocked = modules.filter(id => !previousModules.has(id));
      if (unlocked.length) {
        notice("绑定成功，已解锁：" + moduleNames(unlocked));
      } else if (modules.length) {
        notice("绑定成功，当前可访问：" + moduleNames(modules));
      } else {
        notice("绑定成功；当前身份暂无业务模块权限。");
      }
    } catch (error) {
      handleAccountError(error);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function rejectBind() {
    if (!bindState) return;
    const code = bindState.code;
    const button = $("bind-reject");
    button.disabled = true;
    clearBindTimers();
    try {
      await jsonApi("account/bind/reject", { code });
      bindState = null;
      renderAccount();
      notice("已拒绝该身份绑定。");
    } catch (error) {
      if (error.status === 404) {
        bindState = null;
        renderAccount();
      }
      handleAccountError(error);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function unbindAccount() {
    if (
      !window.confirm(
        "确定解除当前 QQ / OpenID 身份绑定？解除后关联模块与权限将不可用。",
      )
    ) {
      return;
    }
    const button = $("bind-unbind");
    button.disabled = true;
    clearBindTimers();
    try {
      await jsonApi("account/unbind", {});
      bindState = null;
      await reloadProfile(false);
      notice("已解除绑定。");
    } catch (error) {
      handleAccountError(error);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function logout() {
    clearAuthTimers();
    invalidate();
    generation++;
    closePageMounts();
    let failure = null;
    try {
      await jsonApi("auth/logout", {});
    } catch (error) {
      if (error.status !== 401) failure = error;
    }
    enterUnauthenticated(
      failure
        ? "本地已退出，但服务器会话注销失败：" + failure.message
        : "已退出登录。",
      Boolean(failure),
    );
  }

  function query(path, group = $("group-id").value) {
    const params = new URLSearchParams({ group, offset, limit: 30 });
    if (path === view && ["people", "records"].includes(view)) {
      for (const field of $("editor-filters").querySelectorAll("[name]")) {
        if (field.value) params.set(field.name, field.value);
      }
    }
    return "clanbattle/" + path + "?" + params;
  }

  function previousResult(path) {
    for (const [key, entry] of cached) {
      if (entry.expires <= performance.now()) cached.delete(key);
      else if (entry.path === path) {
        cached.delete(key);
        cached.set(key, entry);
        return entry;
      }
    }
  }

  function remember(path, group, data, started) {
    const info = data.freshness;
    if (!info || !Number.isFinite(info.valid_until) || !Number.isFinite(info.as_of)) {
      return;
    }
    for (const [key, entry] of cached) {
      if (
        entry.group === group &&
        (entry.info.period_id !== info.period_id ||
          entry.info.game_day !== info.game_day ||
          entry.path === path)
      ) {
        cached.delete(key);
      }
    }
    const key = path + "|" + info.period_id + "|" + info.game_day;
    const expires =
      started + Math.min(10, info.valid_until - info.as_of) * 1000;
    if (expires > performance.now()) {
      cached.set(key, { path, group, data, info, expires });
    }
    while (cached.size > 16) cached.delete(cached.keys().next().value);
  }

  function refreshState(text, stale = false) {
    $("refresh-state").textContent = text;
    $("refresh-state").classList.toggle("stale", stale);
  }

  function renderSettings(editable, group) {
    const card = node("form", undefined, "settings-card");
    for (const [key, label, detail] of [
      ["broadcast", "普通监控播报", "结算与常规排名消息"],
      ["rankline", "期末档线订阅", "当期最后一天 23:55"],
    ]) {
      const row = node("div", undefined, "setting-row");
      const labelNode = node("label", label);
      const input = node("input");
      input.id = "setting-" + key;
      input.type = "checkbox";
      input.checked = settings[key];
      input.disabled = !editable;
      labelNode.htmlFor = input.id;
      labelNode.append(node("small", detail));
      row.append(labelNode, input);
      card.append(row);
    }
    const button = node("button", "保存设置");
    button.disabled = !editable;
    card.append(button);
    card.addEventListener("submit", async event => {
      event.preventDefault();
      button.disabled = true;
      try {
        const changes = {
          broadcast: $("setting-broadcast").checked,
          rankline: $("setting-rankline").checked,
        };
        await api(query("settings", group), { expected: settings, changes });
        await load();
        notice("设置已保存");
      } catch (error) {
        notice(error.message + "；请刷新核对后再操作。", true);
      } finally {
        if (button.isConnected) button.disabled = !editable;
      }
    });
    $("report").replaceChildren(card);
  }

  function display(data, target, group, page, stamp, stale) {
    $("permission").textContent = stale
      ? "刷新中 · 操作暂不可用"
      : data.editable
        ? "群管理权限"
        : target === "people"
          ? "成员 · 自助登记"
          : "成员 · 只读";
    $("report-title").textContent = tabs[target];
    $("report-meta").textContent = "群 " + group;
    if (target === "settings") {
      settings = data.settings;
      renderSettings(data.editable, group);
      $("report-note").textContent =
        "关闭普通播报仍继续采集。监控群默认收到期末档线。";
      $("page-number").textContent = "";
      return;
    }
    if (["people", "records"].includes(target)) {
      window.clanUI.manage(target, data, $("report"), {
        stale,
        request: async (path, body) => {
          if (stale || stamp !== generation) {
            throw new Error("请等待最新数据后再操作。");
          }
          const result = await api(query(path, group), body);
          if (body === undefined && stamp !== generation) {
            throw new Error("页面已切换，请重新打开详情。");
          }
          return result;
        },
        refresh: load,
        notice,
        focusRecords: uid => chooseView("records", uid),
      });
      $("report-meta").textContent =
        "群 " + group + " · 第" + data.period_id + "期 · " + data.total + "条";
      $("report-note").textContent =
        target === "records"
          ? "修正先预览整日影响；保存后可查看历史并撤销。"
          : "成员身份关联用于会战调度。";
    } else {
      const report = data.report;
      $("report-title").textContent = report.title;
      $("report-meta").textContent =
        report.metadata + (report.caption ? "\n" + report.caption : "");
      $("report-note").textContent = report.note;
      window.clanUI.render(report, $("report"));
    }
    $("previous").disabled = page === 0;
    $("next").disabled = !data.has_more;
    $("page-number").textContent = "第 " + (page / 30 + 1) + " 页";
  }

  async function load() {
    window.clanUI.editorFilters(view, $("editor-filters"), () => {
      offset = 0;
      load();
    });
    if (!$("group-id").checkValidity()) {
      notice("请输入群号或群 UUID", true);
      return;
    }
    const stamp = ++generation;
    const group = $("group-id").value;
    const target = view;
    const page = offset;
    const path = query(target, group);
    const started = performance.now();
    const old = previousResult(path);
    clearTimeout(expiryTimer);
    notice("");
    $("refresh").disabled = true;
    $("previous").disabled = $("next").disabled = true;
    if (old) {
      display(old.data, target, group, page, stamp, true);
      refreshState("上次结果 · 刷新中", true);
      timing("management.display", started);
      expiryTimer = setTimeout(() => {
        if (stamp === generation) {
          $("report").replaceChildren();
          refreshState("结果已过期，请刷新", true);
        }
      }, Math.max(0, old.expires - performance.now()));
    } else {
      $("report").replaceChildren(node("p", "正在读取…", "empty"));
      $("permission").textContent = "核验中";
      $("report-title").textContent = tabs[target];
      $("report-meta").textContent = "群 " + group;
      $("report-note").textContent = "";
      refreshState("刷新中");
    }
    try {
      const data = await api(path);
      if (stamp !== generation) return;
      const info = data.freshness;
      if (
        info &&
        started + Math.min(10, info.valid_until - info.as_of) * 1000 <=
          performance.now()
      ) {
        invalidate();
        $("report").replaceChildren();
        throw new Error("结果已过期，请重新刷新。");
      }
      clearTimeout(expiryTimer);
      if (readable(path)) remember(path, group, data, started);
      display(data, target, group, page, stamp, false);
      refreshState(
        "已刷新 " +
          new Date().toLocaleTimeString("zh-CN", {
            timeZone: "Asia/Shanghai",
            hour12: false,
          }),
      );
      timing("management.display", started);
    } catch (error) {
      if (stamp === generation) {
        const denied = [401, 403].includes(error.status);
        if (!old || denied) $("report").replaceChildren();
        $("permission").textContent = denied ? "无访问权限" : "操作不可用";
        refreshState(
          old && !denied ? "上次结果 · 刷新失败，操作不可用" : "刷新失败",
          Boolean(old),
        );
        notice(error.message, true);
      }
    } finally {
      if (stamp === generation) $("refresh").disabled = false;
    }
  }

  function chooseView(id, pcrid = "") {
    view = id;
    offset = 0;
    for (const button of $("clan-tabs").children) {
      button.setAttribute(
        "aria-current",
        button.dataset.view === id ? "page" : "false",
      );
    }
    window.clanUI.editorFilters(view, $("editor-filters"), () => {
      offset = 0;
      load();
    });
    if (pcrid) $("editor-filters").elements.pcrid.value = pcrid;
    load();
  }

  async function mountAliases() {
    if (aliasMounted) return;
    aliasMounted = true;
    try {
      await window.mountAliasPortal(
        $("aliases-panel"),
        {
          request: (path, body) => rawFetch("aliases/" + path, body),
          socket: null,
        },
        logout,
      );
    } catch (error) {
      aliasMounted = false;
      throw error;
    }
  }

  async function select(module, push = true) {
    if (!profile) {
      enterUnauthenticated("", false);
      return;
    }
    if (module === "login") {
      await redirectDefault();
      return;
    }
    const meta = MODULE_META[module];
    if (!meta) {
      showNotFound();
      return;
    }

    clearAuthTimers();
    clearTimeout(expiryTimer);
    generation++;
    closePageMounts();
    const allowed =
      module === "account" ||
      (profile.bound && (profile.modules || []).includes(module));
    if (push && location.pathname !== meta.path) {
      history.pushState(null, "", meta.path);
    }
    currentModule = module;
    highlightNav();
    hideAllPanels();
    if (!allowed) {
      renderForbidden(module);
      showPanel("forbidden-panel");
      $("page-title").textContent = "无法访问";
      notice("");
      return;
    }
    notice("");
    $("page-title").textContent =
      module === "clanbattle" ? "公会战指挥台" : meta.title;

    if (module === "account") {
      showPanel("account-panel");
      renderAccount();
      await resumeBindStatus();
      return;
    }
    if (module === "clanbattle") {
      showPanel("clan-panel");
      populateGroupPicker();
      const groups = groupEntries();
      if (!$("group-id").value.trim() && groups.length) {
        $("group-id").value = String(groups[0].id);
        syncGroupPicker();
      }
      if ($("group-id").value.trim()) {
        await load();
      } else {
        $("report").replaceChildren(
          node("p", "请选择或输入有权限的公会群。", "empty"),
        );
        $("permission").textContent = "";
      }
      return;
    }
    if (module === "aliases") {
      showPanel("aliases-panel");
      try {
        await mountAliases();
      } catch (error) {
        if (error.status !== 401) notice(error.message, true);
      }
      return;
    }
    if (module === "tournament") {
      showPanel("tournament-panel");
      try {
        tournamentMounted = window.mountTournament(
          $("tournament-panel"),
          (path, body) => api("tournament/" + path, body),
          profile,
        );
      } catch (error) {
        notice(error.message, true);
      }
      return;
    }
    if (module === "permissions") {
      showPanel("permissions-panel");
      try {
        permissionsMounted = window.mountPermissions(
          $("permissions-panel"),
          {
            request: (path, body) => jsonApi("permissions/" + path, body),
            adminRequest: (path, body) => jsonApi("admin/" + path, body),
            refreshProfile: async () => {
              const next = await reloadProfile(true);
              if (
                currentModule === "permissions" &&
                (!next.bound || !(next.modules || []).includes("permissions"))
              ) {
                await select("permissions", false);
              }
              return next;
            },
            notice,
          },
          profile,
        );
      } catch (error) {
        notice(error.message, true);
      }
    }
  }

  async function followLocation() {
    if (!profile) {
      showLoginRoute();
      return;
    }
    const pathname = location.pathname;
    if (
      pathname === "/manage" ||
      pathname === "/manage/" ||
      pathname === "/manage/login" ||
      pathname === "/manage/login/"
    ) {
      await redirectDefault();
      return;
    }
    const module = Object.keys(MODULE_META).find(
      id =>
        MODULE_META[id].path === pathname ||
        MODULE_META[id].path === pathname + "/",
    );
    if (module) {
      await select(module, false);
    } else {
      showNotFound();
    }
  }

  async function refreshCurrentPage() {
    const button = $("refresh-profile");
    button.disabled = true;
    try {
      await reloadProfile(true);
      if (!currentModule) {
        await followLocation();
      } else {
        if (currentModule === "aliases") resetAliasPanel();
        await select(currentModule, false);
      }
      notice("权限信息已刷新。");
    } catch (error) {
      if (error.status !== 401) notice(error.message, true);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function submitLogin(event) {
    event.preventDefault();
    const form = $("login-form");
    const button = event.submitter || form.querySelector('[type="submit"]');
    setFieldError("login-error", "");
    if (button) button.disabled = true;
    try {
      const next = await jsonApi("auth/login", {
        username: $("login-username").value.trim(),
        password: $("login-password").value,
      });
      clearAuthTimers();
      $("login-password").value = "";
      applyProfile(next);
      await followLocation();
      notice("登录成功。");
    } catch (error) {
      setFieldError(
        "login-error",
        error.status === 401 ? "用户名或密码错误。" : error.message,
      );
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  }

  async function submitRegister(event) {
    event.preventDefault();
    const form = $("register-form");
    const button = event.submitter || form.querySelector('[type="submit"]');
    setFieldError("register-error", "");
    if ($("register-password").value !== $("register-confirm").value) {
      setFieldError("register-error", "两次输入的密码不一致。");
      return;
    }
    if (button) button.disabled = true;
    try {
      await jsonApi("auth/register", {
        username: $("register-username").value.trim(),
        display_name: $("register-display-name").value.trim(),
        password: $("register-password").value,
      });
      form.reset();
      await reloadProfile(false);
      await followLocation();
      notice("注册成功，请绑定 QQ / OpenID 身份以获取模块权限。");
    } catch (error) {
      setFieldError("register-error", error.message);
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  }

  async function submitResetStart(event) {
    event.preventDefault();
    const form = $("reset-start-form");
    const button = event.submitter || form.querySelector('[type="submit"]');
    setFieldError("reset-start-error", "");
    if (button) button.disabled = true;
    const username = $("reset-username").value.trim();
    try {
      const data = await jsonApi("auth/reset/start", { username });
      lastResetUsername = username;
      clearResetTimers();
      resetState = {
        code: data.code,
        expiresAt: Date.now() + Number(data.expires_in || 0) * 1000,
        status: "pending",
      };
      renderResetGuide();
      startResetTimers(true);
      $("reset-complete-form").reset();
      setFieldError("reset-complete-error", "");
    } catch (error) {
      setFieldError("reset-start-error", error.message);
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  }

  async function submitResetComplete(event) {
    event.preventDefault();
    const form = $("reset-complete-form");
    const button = event.submitter || form.querySelector('[type="submit"]');
    setFieldError("reset-complete-error", "");
    if (!resetState) {
      setFieldError("reset-complete-error", "请先获取重置码。");
      return;
    }
    if ($("reset-new-password").value !== $("reset-confirm-password").value) {
      setFieldError("reset-complete-error", "两次输入的新密码不一致。");
      return;
    }
    if (button) button.disabled = true;
    try {
      await jsonApi("auth/reset/complete", {
        code: resetState.code,
        new_password: $("reset-new-password").value,
      });
      clearResetTimers();
      resetState = null;
      form.reset();
      renderResetGuide();
      $("reset-username").value = lastResetUsername;
      switchAuthTab("login");
      setFieldError("login-error", "");
      notice("密码已重置，请使用新密码登录。");
    } catch (error) {
      setFieldError("reset-complete-error", error.message);
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  }

  async function submitPassword(event) {
    event.preventDefault();
    const form = $("password-form");
    const button = event.submitter || form.querySelector('[type="submit"]');
    setFieldError("password-error", "");
    if ($("new-password").value !== $("new-password-confirm").value) {
      setFieldError("password-error", "两次输入的新密码不一致。");
      return;
    }
    if (button) button.disabled = true;
    try {
      await jsonApi("account/password", {
        current_password: $("current-password").value,
        new_password: $("new-password").value,
      });
      form.reset();
      notice("密码已修改，其他已登录会话已退出。");
    } catch (error) {
      handleAccountError(error, "password-error");
    } finally {
      if (button?.isConnected) button.disabled = false;
    }
  }

  function bindEvents() {
    for (const [id, title] of Object.entries(tabs)) {
      const button = node("button", title);
      button.type = "button";
      button.dataset.view = id;
      button.setAttribute("aria-current", id === view ? "page" : "false");
      button.onclick = () => chooseView(id);
      $("clan-tabs").append(button);
    }

    $("group-form").onsubmit = event => {
      event.preventDefault();
      offset = 0;
      load();
    };
    $("group-picker").addEventListener("change", () => {
      const value = $("group-picker").value;
      if (!value) return;
      $("group-id").value = value;
      if (currentModule === "clanbattle") {
        offset = 0;
        load();
      }
    });
    $("group-id").addEventListener("input", syncGroupPicker);
    $("refresh").onclick = load;
    $("previous").onclick = () => {
      offset = Math.max(0, offset - 30);
      load();
    };
    $("next").onclick = () => {
      offset += 30;
      load();
    };
    $("logout").onclick = logout;
    $("refresh-profile").onclick = refreshCurrentPage;
    $("forbidden-account").onclick = () => select("account", true);

    for (const button of document.querySelectorAll("[data-auth-tab]")) {
      button.addEventListener("click", () => switchAuthTab(button.dataset.authTab));
    }
    $("login-form").addEventListener("submit", submitLogin);
    $("register-form").addEventListener("submit", submitRegister);
    $("reset-start-form").addEventListener("submit", submitResetStart);
    $("reset-complete-form").addEventListener("submit", submitResetComplete);
    $("password-form").addEventListener("submit", submitPassword);

    $("reset-copy").onclick = async () => {
      if (!resetState) return;
      const command = `/web reset ${resetState.code}`;
      try {
        await copyText(command);
        notice("已复制重置指令：" + command);
      } catch (error) {
        notice(error.message, true);
      }
    };
    $("reset-restart").onclick = () => {
      const wasConsumed = resetState?.status === "consumed";
      clearResetTimers();
      resetState = null;
      $("reset-start-form").reset();
      if (lastResetUsername) $("reset-username").value = lastResetUsername;
      $("reset-complete-form").reset();
      setFieldError("reset-start-error", "");
      setFieldError("reset-complete-error", "");
      renderResetGuide();
      if (wasConsumed) switchAuthTab("login");
    };

    $("bind-generate").onclick = generateBindCode;
    $("bind-copy").onclick = async () => {
      if (!bindState) return;
      const command = `/web bind ${bindState.code}`;
      try {
        await copyText(command);
        notice("已复制绑定指令：" + command);
      } catch (error) {
        notice(error.message, true);
      }
    };
    $("bind-confirm").onclick = confirmBind;
    $("bind-reject").onclick = rejectBind;
    $("bind-unbind").onclick = unbindAccount;

    window.addEventListener("popstate", () => {
      if (profile) followLocation();
      else showLoginRoute();
    });
  }

  async function initialize() {
    bindEvents();
    try {
      const response = await rawFetch("me");
      const data = await readJson(response);
      if (response.status === 401) {
        enterUnauthenticated("", false);
        return;
      }
      if (!response.ok) {
        const error = new Error(data.detail || "无法读取登录状态");
        error.status = response.status;
        throw error;
      }
      applyProfile(data);
      await followLocation();
    } catch (error) {
      enterUnauthenticated(error.message, true);
    }
  }

  initialize();
})();
