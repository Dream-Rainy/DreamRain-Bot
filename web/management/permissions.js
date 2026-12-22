"use strict";
(() => {
  window.mountPermissions = function (root, helpers, profile) {
    const el = (tag, text, cls) => {
      const element = document.createElement(tag);
      if (text !== undefined) element.textContent = String(text);
      if (cls) element.className = cls;
      return element;
    };
    const button = (text, handler, cls = "secondary") => {
      const element = el("button", text, cls);
      element.type = "button";
      element.onclick = handler;
      return element;
    };
    const textInput = (placeholder = "", maxLength = 512) => {
      const element = el("input");
      element.type = "text";
      element.placeholder = placeholder;
      element.maxLength = maxLength;
      return element;
    };
    const select = options => {
      const element = el("select");
      for (const [value, text] of options) {
        element.append(new Option(text, value));
      }
      return element;
    };
    const field = (label, control, hint = "") => {
      const box = el("label", undefined, "manage-field permissions-field");
      box.append(el("span", label), control);
      if (hint) box.append(el("small", hint, "subtext"));
      return box;
    };
    const dataTable = headers => {
      const wrapper = el("div", undefined, "table-card permissions-table");
      const table = el("table");
      const head = el("thead");
      const headRow = el("tr");
      for (const title of headers) headRow.append(el("th", title));
      head.append(headRow);
      const body = el("tbody");
      table.append(head, body);
      wrapper.append(table);
      return { wrapper, body };
    };
    const datalist = (id, values) => {
      const list = el("datalist");
      list.id = id;
      for (const value of [...new Set(values.filter(Boolean).map(String))]) {
        list.append(new Option(value, value));
      }
      return list;
    };

    const tabs = [
      ["capabilities", "能力授权"],
      ["plugins", "插件开关"],
      ["global", "全局黑白名单"],
      ["users", "Web 账号管理"],
    ];
    let dead = false;
    let activeTab = "capabilities";
    let overview = null;
    let users = null;
    let overviewVersion = 0;
    let usersVersion = 0;

    root.replaceChildren();
    root.classList.add("permissions-console");

    const toolbar = el("div", undefined, "permissions-toolbar");
    const heading = el("div");
    heading.append(
      el("h2", "权限与账号管理"),
      el("p", "统一维护能力授权、插件开关、全局黑白名单与 Web 管理账号。", "muted"),
    );
    const refreshButton = button("刷新数据", () => refreshActive(), "secondary");
    toolbar.append(heading, refreshButton);

    const nav = el("nav", undefined, "permissions-tabs");
    nav.setAttribute("aria-label", "权限管理分栏");
    for (const [id, title] of tabs) {
      const item = button(title, () => selectTab(id), "permissions-tab");
      item.dataset.tab = id;
      nav.append(item);
    }
    const content = el("div", undefined, "permissions-content");
    root.append(toolbar, nav, content);

    function updateTabs() {
      for (const item of nav.children) {
        item.setAttribute(
          "aria-current",
          item.dataset.tab === activeTab ? "page" : "false",
        );
      }
    }

    function targetId(target) {
      if (!target || typeof target !== "object") return "";
      return String(target.id || target.legacy_qq || target.subject_uuid || "");
    }

    function shortUuid(value) {
      const text = String(value || "");
      if (text.length <= 14) return text || "—";
      return text.slice(0, 8) + "…" + text.slice(-4);
    }

    function targetDetails(target) {
      const details = [];
      if (target?.legacy_qq) details.push("QQ " + target.legacy_qq);
      if (target?.subject_uuid) details.push("UUID " + shortUuid(target.subject_uuid));
      return details.length ? details.join(" · ") : "—";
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

    function targetChipList(items, emptyText = "—") {
      const list = el("div", undefined, "permissions-chip-list");
      if (!items.length) {
        list.append(el("span", emptyText, "muted"));
        return list;
      }
      for (const item of items) {
        const chip = el("span", undefined, "permissions-chip");
        chip.append(el("span", String(item), "permissions-chip-text"));
        list.append(chip);
      }
      return list;
    }

    function loadingMessage(text = "正在读取权限数据…") {
      content.replaceChildren(el("p", text, "permissions-empty"));
    }

    function showLoadError(prefix, error) {
      if (dead) return;
      if (error.status === 401) {
        refreshProfileAfterUnauthorized();
        return;
      }
      helpers.notice(error.message, true);
      content.replaceChildren(
        el("p", `${prefix}：${error.message}`, "permissions-empty"),
      );
    }

    async function refreshProfileAfterUnauthorized() {
      if (typeof helpers.refreshProfile !== "function") return;
      try {
        await helpers.refreshProfile();
      } catch (error) {
        if (!dead && error.status !== 401) helpers.notice(error.message, true);
      }
    }

    async function refreshProfileSoft() {
      if (typeof helpers.refreshProfile !== "function") return null;
      try {
        return await helpers.refreshProfile();
      } catch (error) {
        if (!dead && error.status !== 401) {
          helpers.notice(
            "操作已成功，但当前账号权限状态刷新失败：" + error.message,
            true,
          );
        }
        return null;
      }
    }

    async function loadOverview(showLoading = true) {
      const version = ++overviewVersion;
      if (showLoading && !overview && activeTab !== "users") loadingMessage();
      try {
        const data = await helpers.request("overview");
        if (dead || version !== overviewVersion) return;
        overview = data;
        if (activeTab !== "users") render();
      } catch (error) {
        if (dead || version !== overviewVersion) return;
        showLoadError("权限数据加载失败", error);
      }
    }

    async function loadUsers() {
      const version = ++usersVersion;
      if (!users) loadingMessage("正在读取 Web 管理账号…");
      try {
        const data = await helpers.adminRequest("users");
        if (dead || version !== usersVersion) return;
        users = Array.isArray(data.users) ? data.users : [];
        if (activeTab === "users") render();
      } catch (error) {
        if (dead || version !== usersVersion) return;
        showLoadError("Web 账号加载失败", error);
      }
    }

    async function performOverviewWrite(path, body, successMessage, trigger) {
      if (dead) return;
      if (trigger) trigger.disabled = true;
      try {
        await helpers.request(path, body);
        if (dead) return;
        helpers.notice(successMessage);
        await refreshProfileSoft();
        if (dead) return;
        await loadOverview(false);
      } catch (error) {
        if (dead) return;
        if (error.status === 401) {
          refreshProfileAfterUnauthorized();
        } else {
          helpers.notice(error.message, true);
        }
      } finally {
        if (trigger?.isConnected) trigger.disabled = false;
      }
    }

    async function performAdminWrite(
      path,
      body,
      successMessage,
      trigger,
      refreshSelf = false,
    ) {
      if (dead) return;
      if (trigger) trigger.disabled = true;
      try {
        await helpers.adminRequest(path, body);
        if (dead) return;
        helpers.notice(successMessage);
        if (refreshSelf) {
          const updated = await refreshProfileSoft();
          if (dead) return;
          if (
            updated &&
            !(Array.isArray(updated.modules) ? updated.modules : []).includes(
              "permissions",
            )
          ) {
            return;
          }
        }
        await loadUsers();
      } catch (error) {
        if (dead) return;
        if (error.status === 401) {
          refreshProfileAfterUnauthorized();
        } else {
          helpers.notice(error.message, true);
        }
      } finally {
        if (trigger?.isConnected) trigger.disabled = false;
      }
    }

    function selectTab(tab) {
      if (!tabs.some(([id]) => id === tab)) return;
      activeTab = tab;
      updateTabs();
      if (tab === "users") {
        if (users) render();
        loadUsers();
      } else if (overview) {
        render();
      } else {
        loadOverview();
      }
    }

    function refreshActive() {
      if (activeTab === "users") loadUsers();
      else loadOverview(false);
    }

    function render() {
      if (dead) return;
      updateTabs();
      content.replaceChildren();
      if (activeTab === "capabilities") renderCapabilities();
      else if (activeTab === "plugins") renderPlugins();
      else if (activeTab === "global") renderGlobal();
      else renderUsers();
    }

    function renderCapabilities() {
      const section = el("div", undefined, "permissions-section");
      const formCard = el("section", undefined, "permissions-card");
      formCard.append(
        el("h3", "授予能力"),
        el("p", "输入能力名与目标标识，提交后立即生效。", "muted"),
      );

      const capabilityValues = [
        ...(overview.known_capabilities || []),
        ...(overview.capabilities || []).map(item => item.capability),
      ];
      const listId = "permissions-capability-options";
      const capabilityInput = textInput("例如 tournament.admin", 255);
      capabilityInput.required = true;
      capabilityInput.setAttribute("list", listId);
      const targetInput = textInput("QQ 号 / OpenID / 用户 UUID", 512);
      targetInput.required = true;
      const form = el("form", undefined, "permissions-form");
      const submit = el("button", "授予能力");
      submit.type = "submit";
      form.append(
        datalist(listId, capabilityValues),
        field("能力名称", capabilityInput, "可下拉选择，也可输入自定义能力名。"),
        field("目标标识", targetInput, "支持 QQ 号、OpenID 或用户 UUID。"),
        submit,
      );
      form.addEventListener("submit", event => {
        event.preventDefault();
        performOverviewWrite(
          "capabilities/grant",
          {
            capability: capabilityInput.value.trim(),
            target: targetInput.value.trim(),
          },
          "能力已授予。",
          submit,
        );
      });
      formCard.append(form);
      section.append(formCard);

      const { wrapper, body } = dataTable(["能力", "授权目标", "身份信息", "操作"]);
      for (const entry of overview.capabilities || []) {
        for (const target of entry.targets || []) {
          const row = el("tr");
          const identity = el("td");
          identity.append(
            el("strong", targetId(target) || "—"),
            el("small", targetDetails(target), "subtext"),
          );
          const action = el("td");
          const revoke = button(
            "撤销",
            () =>
              performOverviewWrite(
                "capabilities/revoke",
                { capability: entry.capability, target: targetId(target) },
                "已撤销能力授权。",
                revoke,
              ),
            "secondary permissions-chip-button",
          );
          action.append(revoke);
          row.append(
            el("td", entry.capability),
            el("td", targetId(target) || "—"),
            identity,
            action,
          );
          body.append(row);
        }
      }
      section.append(wrapper);
      if (!body.children.length) {
        section.append(el("p", "当前没有已授权的能力目标。", "permissions-empty"));
      }
      content.append(section);
    }

    function renderPlugins() {
      const section = el("div", undefined, "permissions-section");
      const pluginIds = (overview.plugins || []).map(item => item.id);
      const pluginListId = "permissions-plugin-options";
      section.append(datalist(pluginListId, pluginIds));

      const grid = el("div", undefined, "permissions-grid");
      const buildForm = (title, description, targetLabel, targetPlaceholder, submitText, path, bodyKey) => {
        const card = el("section", undefined, "permissions-card");
        card.append(el("h3", title), el("p", description, "muted"));
        const pluginInput = textInput("plugin_id", 255);
        pluginInput.required = true;
        pluginInput.setAttribute("list", pluginListId);
        const targetInput = textInput(targetPlaceholder, 512);
        targetInput.required = true;
        const operation = select([
          ["true", "禁用"],
          ["false", "恢复"],
        ]);
        const form = el("form", undefined, "permissions-form");
        const submit = el("button", submitText);
        submit.type = "submit";
        form.append(
          field("插件标识", pluginInput, "可从已加载插件中选择，也可手动输入。"),
          field(targetLabel, targetInput),
          field("操作", operation),
          submit,
        );
        form.addEventListener("submit", event => {
          event.preventDefault();
          performOverviewWrite(
            path,
            {
              plugin: pluginInput.value.trim(),
              [bodyKey]: targetInput.value.trim(),
              blocked: operation.value === "true",
            },
            operation.value === "true" ? "插件限制已生效。" : "插件限制已恢复。",
            submit,
          );
        });
        card.append(form);
        return card;
      };

      grid.append(
        buildForm(
          "按群禁用 / 恢复",
          "在指定群中关闭或恢复某个插件的响应。",
          "群标识",
          "群号 / group_openid / 群 UUID",
          "提交群规则",
          "plugins/group",
          "group",
        ),
        buildForm(
          "按用户禁用 / 恢复",
          "在全局范围内对指定用户关闭或恢复某个插件。",
          "用户标识",
          "QQ 号 / OpenID / 用户 UUID",
          "提交用户规则",
          "plugins/user",
          "target",
        ),
      );
      section.append(grid);

      const { wrapper, body } = dataTable(["插件", "禁用群组", "禁用用户"]);
      for (const plugin of overview.plugins || []) {
        const row = el("tr");
        const groupCell = el("td");
        const userCell = el("td");
        const groupList = targetChipList(plugin.blocked_groups || []);
        const userList = targetChipList(plugin.blocked_users || []);
        for (const [index, target] of (plugin.blocked_groups || []).entries()) {
          const chip = groupList.children[index];
          if (!chip) continue;
          const restore = button(
            "恢复",
            () =>
              performOverviewWrite(
                "plugins/group",
                { plugin: plugin.id, group: target, blocked: false },
                "已恢复该群的插件权限。",
                restore,
              ),
            "secondary permissions-chip-button",
          );
          chip.append(restore);
        }
        for (const [index, target] of (plugin.blocked_users || []).entries()) {
          const chip = userList.children[index];
          if (!chip) continue;
          const restore = button(
            "恢复",
            () =>
              performOverviewWrite(
                "plugins/user",
                { plugin: plugin.id, target, blocked: false },
                "已恢复该用户的插件权限。",
                restore,
              ),
            "secondary permissions-chip-button",
          );
          chip.append(restore);
        }
        groupCell.append(groupList);
        userCell.append(userList);
        row.append(el("td", plugin.id), groupCell, userCell);
        body.append(row);
      }
      section.append(wrapper);
      if (!body.children.length) {
        section.append(el("p", "当前没有可管理的插件。", "permissions-empty"));
      }
      content.append(section);
    }

    function renderGlobal() {
      const section = el("div", undefined, "permissions-section");
      const grid = el("div", undefined, "permissions-grid");
      for (const [rule, title, description] of [
        ["blacklist", "全局黑名单", "名单中的用户无法使用受权限管理的后台能力。"],
        ["whitelist", "全局白名单", "用于显式放行指定用户，具体优先级由权限模块执行。"],
      ]) {
        const card = el("section", undefined, "permissions-card");
        card.append(el("h3", title), el("p", description, "muted"));
        const targetInput = textInput("QQ 号 / OpenID / 用户 UUID", 512);
        targetInput.required = true;
        const form = el("form", undefined, "permissions-form");
        const submit = el("button", `加入${title}`);
        submit.type = "submit";
        form.append(field("目标标识", targetInput), submit);
        form.addEventListener("submit", event => {
          event.preventDefault();
          performOverviewWrite(
            `global/${rule}`,
            { target: targetInput.value.trim(), enabled: true },
            `已加入${title}。`,
            submit,
          );
        });
        card.append(form);

        const list = el("div", undefined, "permissions-list");
        const entries = overview.global?.[rule] || [];
        for (const target of entries) {
          const row = el("div", undefined, "permissions-list-item");
          const details = el("div");
          details.append(
            el("strong", targetId(target) || "—"),
            el("small", targetDetails(target), "subtext"),
          );
          const remove = button(
            "移除",
            () =>
              performOverviewWrite(
                `global/${rule}`,
                { target: targetId(target), enabled: false },
                `已从${title}移除。`,
                remove,
              ),
            "secondary",
          );
          row.append(details, remove);
          list.append(row);
        }
        if (!entries.length) {
          list.append(el("p", `${title}为空。`, "permissions-empty"));
        }
        card.append(list);
        grid.append(card);
      }
      section.append(grid);
      content.append(section);
    }

    function renderUsers() {
      if (!users) {
        loadingMessage("正在读取 Web 管理账号…");
        return;
      }
      const section = el("div", undefined, "permissions-section");
      const currentUserId = profile?.user?.id;
      const { wrapper, body } = dataTable([
        "用户名",
        "显示名",
        "绑定 QQ / OpenID",
        "状态",
        "活跃会话",
        "最近登录",
        "操作",
      ]);
      for (const user of users) {
        const row = el("tr");
        const usernameCell = el("td");
        usernameCell.append(el("strong", user.username || "—"));
        if (user.id === currentUserId) {
          usernameCell.append(el("small", "当前账号", "subtext"));
        }

        const bindingCell = el("td");
        if (user.binding || user.subject_uuid) {
          const label =
            user.external_label ||
            user.binding?.external_label ||
            (user.legacy_qq ? `QQ ${user.legacy_qq}` : "已绑定");
          const details = [];
          const adapter = user.primary_adapter || user.binding?.primary_adapter;
          if (adapter) details.push("适配器 " + adapter);
          if (user.subject_uuid) details.push("UUID " + shortUuid(user.subject_uuid));
          if (user.legacy_qq) details.push("QQ " + user.legacy_qq);
          bindingCell.append(
            el("strong", label),
            el("small", details.join(" · ") || "—", "subtext"),
          );
        } else {
          bindingCell.textContent = "未绑定";
        }

        const statusCell = el("td");
        statusCell.append(
          el(
            "span",
            user.is_disabled ? "已禁用" : "正常",
            "permissions-status " + (user.is_disabled ? "disabled" : "enabled"),
          ),
        );

        const actions = el("div", undefined, "row-actions");
        const disable = button(
          user.is_disabled ? "启用" : "禁用",
          () => {
            if (
              !user.is_disabled &&
              !window.confirm(`确定禁用账号 ${user.username}？该账号全部会话会立即失效。`)
            ) {
              return;
            }
            performAdminWrite(
              `users/${encodeURIComponent(user.id)}/disable`,
              { disabled: !user.is_disabled },
              user.is_disabled ? "账号已启用。" : "账号已禁用。",
              disable,
            );
          },
          "secondary",
        );
        disable.disabled = user.id === currentUserId && !user.is_disabled;
        if (disable.disabled) disable.title = "不能禁用当前登录账号";

        const forceLogout = button("强制下线", () => {
          if (
            !window.confirm(
              `确定强制下线账号 ${user.username}？该账号全部会话会被清空。`,
            )
          ) {
            return;
          }
          performAdminWrite(
            `users/${encodeURIComponent(user.id)}/force-logout`,
            {},
            "已强制下线该账号的全部会话。",
            forceLogout,
            user.id === currentUserId,
          );
        });

        actions.append(disable, forceLogout);
        if (user.binding || user.subject_uuid) {
          const unbind = button("解除绑定", () => {
            if (
              !window.confirm(
                `确定解除账号 ${user.username} 的 QQ / OpenID 绑定？`,
              )
            ) {
              return;
            }
            performAdminWrite(
              `users/${encodeURIComponent(user.id)}/unbind`,
              {},
              "已解除该账号的身份绑定。",
              unbind,
              user.id === currentUserId,
            );
          });
          actions.append(unbind);
        }

        row.append(
          usernameCell,
          el("td", user.display_name || "—"),
          bindingCell,
          statusCell,
          el("td", String(user.active_sessions ?? 0)),
          el("td", formatDate(user.last_login_at)),
          actions,
        );
        body.append(row);
      }
      section.append(wrapper);
      if (!body.children.length) {
        section.append(el("p", "当前没有 Web 管理账号。", "permissions-empty"));
      }
      content.append(section);
    }

    refreshButton.onclick = refreshActive;
    updateTabs();
    loadOverview();

    return {
      close() {
        dead = true;
        overviewVersion++;
        usersVersion++;
        content.replaceChildren();
        root.replaceChildren();
        root.classList.remove("permissions-console");
      },
    };
  };
})();
