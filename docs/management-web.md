# 通用管理后台

后台采用独立 Web 后端 + 独立数据库架构（`src/management_web/`），不依赖 NoneBot 与机器人数据库。机器人仅通过单条常驻出站 WebSocket（`/manage/internal/uplink`）连接管理后端，不在机器人 HTTP 端口暴露管理 API，适合内网/NAT 后部署。

## 启用与部署

1. 在独立服务器配置环境变量并启动服务（独立管理后台不依赖 `arcade-helper` 子模块与机器人数据库）：

```bash
export ARCADE_RELAY_TOKEN="<至少32位随机ASCII密钥>"
export MANAGEMENT_WEB_DOMAIN="manage.example.com"
# 可选：默认使用容器卷内 SQLite（sqlite+aiosqlite:////data/management-web.db），也可指定 PostgreSQL URL
# export MANAGEMENT_WEB_DB_URL="postgresql+asyncpg://user:pass@host:5432/management_web"
docker compose -f deploy/management-web/compose.yml up -d --build
```

`deploy/management-web/compose.yml` 通过 Caddy 提供 HTTPS，并将账号、会话与绑定数据持久化在 `management_data` 卷（`/data`）中，不访问机器人数据库。

2. 机器人配置（`.env` / `.env.prod`）：

```dotenv
management_web_enabled=true
management_web_relay_url=https://manage.example.com
management_web_relay_token=与ARCADE_RELAY_TOKEN相同的服务密钥
```

默认关闭管理后台入口；`alias_web_enabled` 控制是否在统一管理后台内注册别名工作台模块（`/manage/aliases/`）。

本地开发可直接运行独立后端（默认写入 `data/management-web.db`，可通过 `MANAGEMENT_WEB_DB_URL` 覆盖）：

```bash
ARCADE_RELAY_TOKEN="dev-token-at-least-32-ascii-chars" uv run python scripts/management_relay.py
```

随后将 `management_web_relay_url` 设为 `http://127.0.0.1:8765`。公网部署必须使用 HTTPS，以便会话 Cookie 启用 `Secure` 标记。前端无外部 CDN 与构建步骤。

## 账号登录、身份绑定与找回密码

管理后台不再下发一次性临时链接；群聊或私聊发送【管理后台】会返回固定入口地址 `/manage/` 与绑定指引。浏览器使用标准 HTTPS + `HttpOnly; SameSite=Lax` 会话 Cookie 维持登录，不再依赖 URL fragment 凭据或浏览器端中继脚本。

### 首次注册与两步绑定

1. 打开 `https://<管理域名>/manage/` 注册账号（用户名 + 密码）并登录。未绑定身份前仅可访问「账号中心」（`/manage/account/`）。
2. 在「账号中心」点击生成 8 位绑定码（有效期 5 分钟）。
3. 在**任意群聊或私聊**（OneBot 或官方 QQ 通道均可）向机器人发送：
   ```text
   /web bind <验证码>
   ```
4. 回到网页「账号中心」核对上报的 QQ / OpenID 信息并点击「确认绑定」，完成绑定后立即生效并拉取可访问模块。

### 常用 `/web` 指令

| 指令 | 说明 |
|---|---|
| `/web bind <验证码>` | 提交网页端生成的绑定码，进入网页二次确认 |
| `/web reset <验证码>` | 核验网页端发起的找回密码请求（仅匹配已绑定身份） |
| `/web status` | 查看当前 QQ / OpenID 的管理后台绑定状态 |
| `/web unbind` | 解除当前身份与管理后台账号的绑定 |
| `管理后台` | 获取固定管理后台入口地址与绑定指引 |

### 密码修改与找回

- 已登录用户可在「账号中心」修改密码，修改后自动吊销其他设备的活跃会话。
- 忘记密码时在登录页切换到「找回密码」，输入用户名获取重置码后在已绑定 QQ / OpenID 会话发送 `/web reset <验证码>`，核验通过即可在网页设置新密码并吊销全部旧会话。

## 严格权限门禁与同域页面入口

所有业务模块默认拒绝（default-deny），未绑定或未获授权的账号访问受限路由时统一返回 403，且无法在模块间越权切换。权限在 Bot 侧实时解析并缓存短时快照；在 QQ 侧执行 `/perm` 或后台修改权限后会主动推送失效通知。Bot 离线时，登录与账号管理仍可用，业务模块接口返回 `503` 并提示机器人离线。

| 路径 | 模块 | 访问条件 |
|---|---|---|
| `/manage/login/` | 登录 / 注册 / 找回密码 | 未登录访问 |
| `/manage/account/` | 账号中心 | 所有已登录用户 |
| `/manage/tournament/` | 通用赛事管理工作台 | `SUPERUSER`、`tournament.admin` 能力，或已参与/获授赛内权限的赛事成员 |
| `/manage/aliases/` | 统一后台内的别名审批 | `SUPERUSER`，或拥有 `aliases.review` / `aliases.manage` 能力 |
| `/manage/clanbattle/` | 公会战指挥台 | `SUPERUSER`、拥有 `clanbattle.manage` / `clanbattle.view` 能力，或经核验的已有会战群成员/管理员 |
| `/manage/permissions/` | 权限与账号管理 | 仅 `SUPERUSER` |

页面顶部导航只渲染当前账号有权访问的模块，切换路由同步更新地址栏并支持浏览器前进/后退。写操作接口同时要求同源 `Origin`/`Referer` 与 `X-Requested-With: fetch` 校验。

## 权限与账号管理（超管）

`/manage/permissions/` 仅对 `SUPERUSER` 开放，包含四个标签页：

- **能力授权**：支持按**个人**或按**整个群聊**授予/撤销能力（群聊支持从 Bot 已加入的 OneBot 群与已记录的官方 QQ 群下拉选择；群级能力在用户登录/请求时由 Bot 实时核验群成员身份后继承，黑名单优先拒绝）：
  - `aliases.submit`：解锁别名页及「检索与提交」子页；`aliases.review`：解锁「审核队列」子页；`aliases.manage`：解锁「作品关系与来源映射」子页与证据管理。
  - `clanbattle.view`：公会战只读查看；`clanbattle.manage`：公会战群设置、成员关联与出刀修正。
  - `tournament.view`：赛事总览与榜单只读查看；`tournament.admin`：赛事创建与全局管理（单场赛事内仍可按 5 项权限细分）。
  - 也可在 QQ 内使用 `/perm cap grant|revoke <能力> <目标>` 或 `/perm cap group grant|revoke <能力> <群标识>` 管理。
- **插件开关**：按群或按用户封禁/解除封禁指定插件。
- **全局黑白名单**：维护全局黑名单与白名单。
- **网页账号**：查看所有后台注册账号与绑定状态，支持启用/禁用账号、强制解绑与强制下线。

## 公会战

提供状态、今日出刀、成员五日矩阵、刀伤分档、申请/预约/挂树队列和补偿库存。仅读取现有采集数据，不因打开页面登录游戏或触发补采。已绑定用户打开页面后可直接从已核验的可访问群下拉列表切换目标群，也可按群号或群 UUID 查询。

- 普通成员：经机器人核验所在群后，可查看该群会战数据及自助登记游戏角色。
- 群管理员/群主或拥有 `clanbattle.manage` 能力：可修改本群普通播报和档线订阅开关、管理成员关联、清理队列与纠正出刀记录。
- 超级用户：可管理经核验机器人所在的群。

统计与 QQ 共用：05:00 换日、第五天 23:59:59 截止；今日和五日保留折算/星号规则；刀伤分档按起始 90 秒且实际打满 90 秒筛选，使用原始刀伤；补偿保守求解并显示范围。大整数不交给浏览器作隐式数值转换。

管理员可修改普通播报和期末档线订阅。页面携带读取时的旧设置，遇到其他入口修改会要求刷新。保存失败不更新内存，超时后先刷新核对，不自动重放。后台不开放游戏密码、任意命令或清空群数据；刀型纠正在记录管理页单独处理。

## 接入模块

业务模块向 `src.plugins.management.portal` 的 `Portal.register()` 注册 `Module(id, title, plugin, dispatch, authorize, groups_provider=None)`。`authorize(identity)` 与 `dispatch(identity, method, path, query, body)` 为异步函数，身份由后端在已验证绑定关系的会话上生成 `actor` 并经 Uplink RPC 交由 Bot 侧还原，不接受浏览器伪造。`dispatch` 必须逐项核验资源范围、方法和输入；模块自己的领域用户 ID 由服务端换取。

别名面板已整合为管理后台原生 Ant Design 页面，由前端通过 Cookie `fetch` 统一调用 `/manage/api/aliases/*`（同时保留 `/arcade/aliases/` 独立临时编辑器入口）。

## 前端开发与构建

管理后台前端源码位于 `web/management-ui/`（React + TypeScript + Vite + Ant Design v5），构建产物输出至 `web/management/`，由 `scripts/management_relay.py` 与 `deploy/management-web/Dockerfile` 直接托管。

```bash
cd web/management-ui
npm install
npm run build   # 类型检查并构建输出至 web/management/
npm run dev     # 本地开发（默认代理 /manage/api 到 http://127.0.0.1:8765）
```

## 人员管理

【人员管理】可按本群显示名、游戏名、游戏 ID、用户 UUID、已核验的 QQ 号和关联状态筛选成员。名册、今日参考折算、补偿库存及登记通过用户 UUID 归到同一人名下，纯官方成员也可归入其已登记的游戏角色。游戏名册由游戏采集；关联失效或冲突会保留展示，不能用于调度。普通成员可关联或解绑自己，管理员可用用户 UUID 或已核验的 QQ 号代为登记。绑定他人时会核验对方属于本群。群内也可发送【登记会战成员 游戏ID】。人员接口返回 `user_uuids`，旧客户端仍可使用数字 `qq` 字段，按 UUID 编辑使用 `user_uuid`。

【登记队列】可在监控离线时查看本期登记。接口的 `items` 包含 `user_uuid`、`display_name` 和可空的 `qq`。群名片或昵称取自本群，缺失时显示已登记的游戏名或“群成员”。

管理员可逐条清理预约、申请或挂树。身份合并、登记内容变更或换期后，使用旧版本清理会返回 409，刷新后可选中当前条目再操作。成员身份与管理员权限按请求复核。纯官方群可用群 UUID 在后台查看和编辑。

## 出刀纠正

【出刀纠正】提供成员、活动日、王号、刀型与待核验筛选。详情分别显示原始刀伤/标记、采集时长、推断结果、有效扣血、人工覆盖、补偿来源和最近 20 条修正历史。原始字段只读，不补造战绩。

群管理员/超级用户可修正为完整刀、尾刀、补偿刀，或撤销人工修正。补偿来源按数据库记录 ID 指定，须为同成员、同一期、同游戏日更早的可用来源；不能重复消费，90 秒满补也由整日约束验证。秒数和采集覆盖不足时仍保留待核验，不把人工指定解释为已经确认实际库存。

填写原因后先【预览整日影响】，核对相关刀型、参考折算和补偿库存，再【确认保存】。影响判断的采集变化或他人修正会使预览失效，须重新预览；仅刷新成功时间推进不会要求重做。改变刀型/来源/理由后也需重新预览。新增人工约束与已知事实冲突会拒绝保存；撤销覆盖可以恢复到仍待核验的自动结果。保存和撤销均在事务内记录操作者、时间、原因、前后值及修订号。后续采集不会覆盖修正，也不会复活已经撤销的旧覆盖。

QQ 群【修正出刀 编号 完整刀/尾刀/补偿】同样要求管理员或超级用户，记录操作者并共用校验。编号匹配多条记录时拒绝批量修改，请在后台按稳定记录 ID 核对；后台提供预览和撤销。

## 赛事管理

已绑定身份且具备赛事权限的用户可直接访问 `/manage/tournament/`。权限遵循两层模型：超级用户或已通过 `/perm cap grant tournament.admin <uid|@成员>`（或在 `/manage/permissions/`）授权的全局赛事管理员可创建赛事；单场赛事内再由所有者授予 `manage_event`、`manage_participants`、`submit_score`、`override_score`、`sync_score` 细粒度权限。

后台提供赛事创建与规则编辑（内置 8 选 3 预选模板与自定义 JSON 校验）、赛内授权管理、选手名册（支持线下先录分后绑定 QQ 身份）、团队管理、手动录分与配额查看、个人/团队榜单与成绩单查看，以及可控外部同步源的预览/应用与定时计划配置。

## OAuth 回调接入（`GET /callback`）

独立管理后台内置公开 OAuth 回调路由 `GET /callback`，可直接替代单独部署的外部 OAuth Relay 服务：

- **回调地址**：`https://<MANAGEMENT_WEB_DOMAIN>/callback`（需在 LXNS 等 OAuth 应用后台的回调白名单中填写一致地址）。
- **投递链路**：浏览器携带 `?code=...&state=...` 跳转至 `/callback` 后，管理后台经现有 Management Uplink WebSocket RPC（`oauth.callback`）将 `(code, state)` 转发给 Bot；Bot 按 `state` 精准路由到发起本次授权的用户会话：
  - 通过管理后台「个人工具」发起的授权会直接完成 token 换取与绑定，浏览器页面展示绑定结果并提供返回 `/manage/selfservice/?oauth=bound` 的入口；
  - 通过 QQ 私聊 `/acc.bind` 发起的授权会唤醒对应等待器并在聊天窗口返回绑定结果。
- **自动推导**：当 Bot 侧 `lxns_oauth_redirect_uri` 与 `lxns_oauth_relay_url` 均留空，且 `management_web_enabled=true` 且配置了 `management_web_relay_url` 时，默认自动推导 `redirect_uri` 为 `<management_origin>/callback`（显式配置 `lxns_oauth_redirect_uri` 或旧版 `lxns_oauth_relay_url` 仍优先保持原行为）。
- **安全头与脱敏**：`/callback` 响应统一附带 `Cache-Control: no-store`、`Referrer-Policy: no-referrer`、`X-Frame-Options: DENY` 与严格 CSP，且不在页面中回显明文 `code`。

