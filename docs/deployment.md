# 部署与配置

[返回 README](../README.md)

以下命令均在仓库根目录执行。

## 完整部署（Docker Compose）

1. 复制环境变量模板：

```bash
cp .env.example .env.prod
```

2. 编辑 `.env.prod`，填写真实配置（QQ 账号、LXNS API Key、数据库密码等）。

3. 为 priconne 会战账号的密码和游戏登录令牌生成加密密钥。所有 Bot 实例挂载同一份密钥，通过 `PRICONNE_CREDENTIAL_KEY_FILE` 指定路径，并单独备份。密钥丢失后需要持有人重新绑定。

```powershell
New-Item -ItemType Directory -Force secrets
uv run python -c "import secrets; print(secrets.token_urlsafe(32))" > secrets/priconne_credential_key
```

4. 个人会战账号需要游戏验证时，持有人在处理本次登录的 Bot 好友私聊中发送 `/priconne.validate`，按链接完成人工验证，再于同一私聊提交结果。等待时限由 `priconne_captcha_timeout` 设置，单位为秒。

```text
/priconne.validate <编号> <人工验证结果>
```

5. 使用 `docker-compose.example.yml` 作为部署配置。在 Linux／WSL 上，以拥有运行数据的宿主用户执行以下命令。

```bash
cp docker-compose.example.yml docker-compose.yml
mkdir -p runtime/data runtime/logs
./scripts/docker-compose.sh --env-file .env.prod up --build
```

如果设置了 `APP_DATA_DIR` 或 `APP_LOG_DIR`，在宿主上创建相应目录。Bot 直接以宿主 UID/GID 启动，挂载的数据和日志须对该身份可写，`.env.prod` 和凭据密钥须可读。两个文件均为只读挂载。已有目录如果属主不同，可在 `.env.prod` 里指定该部署所用的 `UID` 和 `GID`，或在宿主侧调整访问权限。

脚本将当前 UID/GID 传给 Compose，环境变量或 `.env.prod` 的显式值优先。已有配置若沿用了旧模板的 `UID=1000` 和 `GID=1000`，可以在核对目录属主后删去这两行，启用自动识别。用 PowerShell 或 Portainer 直接运行 Compose 时，在部署配置中设置所需的 `UID` 和 `GID`，缺省值为 `1000:1000`。更改 UID/GID 时使用 `--build`，使镜像内可写目录和运行身份一致。

已有 OneBot 实例接入官方 Bot 时，按 [迁移指南](qq-official-migration.md) 备份、升级并核验身份。日常生产更新也要先拉取或构建目标镜像，再停写、备份并迁移数据库。升级流程见 [生产环境数据库迁移](#生产环境数据库迁移)。

> [!TIP]
> 如果你使用浮动标签（`nightly` / `latest` / `master`），新镜像拉取后旧镜像可能变成 dangling（`<none>:<none>`）。需要清理时可执行 `docker image prune`。

### GHCR 镜像保留

每次成功发布（含同仓库 PR 测试镜像）后，工作流执行 GHCR 镜像保留。同仓库 PR 镜像仅发布 `pr-<编号>` 与 `pr-<编号>-sha-<短提交>` 标签，不会附带 `latest`、`next`、`master` 或 `nightly` 等正式标签。

保留策略按 digest 区分正式镜像与纯 PR 测试镜像：
- **正式镜像**：选取最近 3 个通过 `linux/amd64` 平台清单、配置和镜像层检查的带标签版本。同一 digest 的多个标签只算一版。本次推送、浮动标签（`latest`、`next`、`master`、`nightly`）指向的版本及其引用的子清单也受保护。
- **PR 测试镜像**：使用独立名额，保留最近 3 个仍带有 `pr-<编号>` 标签的可拉取版本，不占用正式镜像的 3 版配额；同一 PR 推送新提交后，仅剩 `pr-<编号>-sha-*` 的旧版本会被直接清理。

缺少必需内容的版本跳过三版名额，缺少 BuildKit 构建证明清单会单独告警。遇到鉴权、限流、读取失败、本次推送不可用或无法确认保留镜像的引用时，工作流会在预检阶段停止。预检通过后，工作流先将保留与清理名单写入发布日志，再删除名单中的版本。删除请求失败时停止后续清理，失败版本可从日志核对。

回滚前，用部署环境的 GHCR 登录账号实际拉取目标 digest 或固定标签。包版本列表仍可能显示缺少镜像内容的旧版本。

### 生产环境数据库迁移

更新镜像或插件后，应在启动 Bot 前执行迁移。若日志出现 `目标数据库未更新到最新迁移, 是否更新? [y/N]`，说明数据库仍有未执行的迁移；后台容器无法回答确认提示，会因 `click.exceptions.Abort` 而启动失败。

提前按部署方式用 `build dreamrain-bot` 或 `pull dreamrain-bot` 准备新版镜像，并确认 PostgreSQL、Playwright 等依赖可用。沿用原数据库和挂载配置，在旧 Bot 和其他写入端停止后，备份数据库、运行文件和密钥。依次执行以下命令，每条成功后再继续。迁移和最终启动均使用已准备好的同一版镜像。

```bash
compose=(./scripts/docker-compose.sh --env-file .env.prod -f docker-compose.yml)
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py upgrade &&
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py check &&
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py current &&
"${compose[@]}" up -d --no-build --pull never dreamrain-bot
```

`run --rm -T` 使用服务的环境配置、数据卷和容器入口创建一次性容器，并禁用伪终端。`scripts/orm.py upgrade` 在项目插件加载完成后直接执行 `nonebot-plugin-orm` 迁移，无需回答 Bot 启动时的确认提示。此操作只需在部署时执行一次；生产环境保留默认启动检查。

不要通过设置 `ALEMBIC_STARTUP_CHECK=false` 解决生产容器的交互问题：当前插件版本会在关闭检查后自动同步数据库结构，并非单纯跳过确认。

可用 `heads` 核对 `current` 是否覆盖目标镜像的所有分支头，用 `history` 查看迁移历史。Chiffon 的 Tortoise 库在 Bot 首次启动时另行迁移。源码部署可直接运行以下检查命令。

```powershell
uv run python scripts/orm.py check
uv run python scripts/orm.py current
```

开发环境（含代码热重载）：

```powershell
docker compose -f docker-compose-dev.yml up --build
```

仅重启 bot 容器（代码变更后）：

```bash
docker compose -f docker-compose-dev.yml restart dreamrain-bot
```

服务组成：

| 容器 | 说明 |
|------|------|
| `napcat` | QQ 协议端（NapCat） |
| `dreamrain-bot` | NoneBot2 机器人本体 |
| `playwright` | HTML 渲染服务 |
| `postgres` | PostgreSQL 数据库 |

## QQ 官方 Bot 与 OneBot 双协议试点

设置 `BOT_ADAPTERS=["onebot.v11"]`、`["qq"]` 或 `["onebot.v11","qq"]` 后重启。省略此项时 OneBot 会启动，填有应用的 `QQ_BOTS` 会额外启用官方 QQ。显式启用 `qq` 需要至少一个有效应用配置。

两个已启用的协议都可接收已适配的功能。通过 `PLUGIN_ADAPTERS` 按功能限制协议，空列表可关闭该功能。例如只让官方 QQ 接点餐命令，可设置：

```dotenv
PLUGIN_ADAPTERS={"whateat.eat":["qq"]}
```

### 娱乐插件与 UUID

| 功能路由 | 群内命令示例 | 数据和触发方式 |
| --- | --- | --- |
| `fortune` | `/抽签`、`/查看主题`、`/设置原神签` | 每群每人每天一张。核验用户和群后可以接续当天的签图、原群主题。设置与重置主题需要群管理权限。 |
| `whateat.eat` | `/今天吃什么`、`/今天喝什么`、`/全部菜单 菜品` | 群和好友私聊共用素材，开启 `whateat_max` 时按用户 UUID 共用吃喝额度。菜单增删使用超管权限，官方超管在配置的好友私聊操作。 |
| `memes` | `/表情包制作`、`/我的今日表情调用统计`、`/禁用表情 摸` | 使用消息图片、本人头像或实际 @ 的成员头像。个人与本群的旧统计按核验关系查询，显式全局统计按当前 Bot 查询。名单变更保存到 UUID 库，旧 YAML 提供初始规则。关键词遵循已有表情命令前缀配置。 |
| `wordcloud` | `/今日词云`、`/我的昨日词云`、`/开启词云每日定时发送 22:00` | 从聊天记录器按群、成员和时间窗读取消息。绑定后按选定来源切换的时间分段查询。管理员可配置定时发送，首次启动接续原有的 QQ 群订阅时间。 |
| `guess_song` | `/开字母`、`/猜曲绘`、`/听歌猜曲`、`/前三` | 各玩法复用原曲库、封面和音频。按群 UUID 开局、按用户 UUID 计入每日榜。15:00 和 23:57 按有成绩的群生成排行。 |
| `wordle` | `猜单词`、`提示`、`结束猜单词` | 群内共用一局，好友私聊按用户 UUID 单独开局。进行中的对局保存在进程内。 |
| `tarot` | `塔罗牌`、`占卜` | 官方 QQ 以图文发送牌面及说明。OneBot 群可使用原有合并转发。 |
| `picstatus` | `运行状态` | 运行状态沿用 `PS_COMMAND` 和 `PS_ONLY_SU`。在官方 QQ 群，`状态` 用于会战。 |
| `githubcard`、`bilibili` | GitHub 仓库链接、B 站链接、`搜视频 <标题>` | 全量群直接发链接即可。B 站沿用原有名单与 `analysis_enable_search` 设置。 |

运行状态图默认使用内置的本地背景。配置 `PS_BG_LOCAL_PATH` 可用自己的图片文件或目录，命令附带或引用的图片优先。需要指定其它背景源时，显式设置 `PS_BG_PROVIDER`，例如 `loli`、`lolicon` 或 `none`。取不到 Bot 平台头像时，从 `PS_DEFAULT_AVATAR` 读取自定义头像，路径不存在时使用内置头像。

抽签的标题和签文默认使用镜像内的思源黑体 CN。已有自定义字体时，分别优先读取 `fortune_path/font/Mamelon.otf` 和 `fortune_path/font/sakura.ttf`。主题底图由部署者放在 `fortune_path/img/<主题>/`，首次启动从上游下载签文。

部署时在共享身份库执行 `scripts/orm.py upgrade`、`check` 和 `current`，确认修订 `be716e02a9dc` 已生效。各实例应使用同一身份库、群路由和聊天记录库，挂载原有 localstore、菜单和猜歌素材。表情与词云继续使用原有的 uninfo 会话表、使用记录和消息表。

切换有活动的旧实例时，猜歌在当日结算、零点清榜后启用新版；启用了点餐限额的实例在调度器时区 8 点重置后接管。旧点餐额度只存在于原进程。过期额度、昨日猜歌榜和未结束的旧对局均从新周期开始。当天仍有效的运势签图会按已核验的旧群和旧用户寻找。

在开启“接收全部消息”的官方群，已接入的插件按注册的指令匹配。示例配置允许直接发 `boss状态`、`预约表`、`今天吃什么`，也可以加 `/`。普通发言可用于词云或参与进行中的猜歌。仅投递 @ 消息的群需要选中官方 Bot 发言。两端完成群核验并选定投递端后，同群由选定的一端接单和计分。定时词云和排名按群及发送时段领取一次，官方主动发送还需群内允许。

### 查歌和官方 QQ 连接

示例配置 `COMMAND_START=["/", ""]`、`COMMAND_SEP=[".", " "]`。全量群中，`mai.song 181`、`mai song 181`、`/mai.song 181`、`/mai song 181` 都能查同一首歌。中二同理，例如 `chuni song 1`。数字也可以换成歌名。要让群内免 @ 命令必须带斜线，设置 `COMMAND_START=["/"]` 并重启 Bot。仅接收 @ 消息的群请用成员菜单 @ 官方 Bot，再输入命令。好友私聊支持相同写法。[QQ 群事件说明](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)

舞萌和中二查歌命中多首时，官方 Bot 最多列出五首。QQ 已为应用开通自定义键盘且 `QQ_BOTS` 对应账号的 `intent.interaction` 为 `true` 时，群聊和好友私聊均可点消息底部的歌曲按钮，直接收到曲卡。WebSocket 通过该选项订阅互动事件，Webhook 还需在管理端订阅 `INTERACTION_CREATE`。关闭互动或腾讯拒绝自定义键盘权限时，群里点曲名再按发送，好友私聊点击对应指令即可查歌。OneBot 显示带编号的文字列表。手动精确查询可用 `/mai song id:181` 指定原生编号，或用 `/chuni song catalog:17511` 指定目录编号。[QQ 消息按钮](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/trans/msg-btn.html) · [QQ 文本交互](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/trans/text-chain.html)

唯一命中时返回歌曲图片，没有匹配时返回文字。曲图附带说明时，官方 Bot 在群聊和好友私聊用一条 Markdown 回复，按顺序展示文字和图片。会战指挥台的多张图和成员明细也在同一条回复里。公网图片直接引用原地址，本地图片通过腾讯素材接口上传，收到发送回执后释放本次素材。每张本地图片上限为 10 MB，支持 PNG、JPEG、GIF 和 WebP。[QQ Markdown](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/markdown.html) · [腾讯素材管理](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/material-management.html)

同群运行两个 Bot 时，两端升级并共用群绑定库后，两种查歌写法都由群选定的 Bot 回复。新核验的群默认选择官方 Bot。已设置 `OPENID_OFFICIAL_UINS` 时，OneBot 也能在核验前识别同群的官方账号。群成员可以直接查歌，无需关联个人账号。仅有 OneBot 的群和好友私聊照常使用。分开升级时，先升级旧进程，再将已核验群切到官方端。

官方 Bot 的好友私聊也可以直接发 `セツナトリップ是什么歌`、`セツナトリップ在哪些游戏里`、`查歌 sdvx セツナトリップ` 或 `Last Note. 在 sdvx 里有哪些歌`。群开启“接收全部消息”且 `COMMAND_START` 包含空前缀时，可以直接发送这些句式。只接收 @ 消息的官方群需要从成员菜单 @官方 Bot。找到多个收录时，官方 Bot 显示最多十个按钮。用发起查询的账号在原会话点一下，即可收到对应游戏的曲目详情。使用 OneBot 或官方 Bot 无法发按钮时，在原会话回复序号或能唯一确定候选的游戏名。群内由群选定的 Bot 回复，可用 `PLUGIN_ADAPTERS` 中的 `arcade.query` 按协议启用这组查询。

在本机的 `.env` 或容器挂载的 `.env.prod` 中填写以下配置。每一项 `QQ_BOTS` 记录对应一个应用，`id` 填 AppID，`secret` 填 AppSecret。默认值 `[]` 表示关闭官方适配器。

```dotenv
DRIVER=~fastapi+~httpx
QQ_BOTS=[{"id":"APP_ID","secret":"APP_SECRET","use_websocket":false}]
```

使用 Webhook 时，在 QQ 开放平台填写腾讯可访问的 HTTPS 回调地址，路径为 `/qq/webhook`。将这个路径转发到 Bot 的 8080 端口，并订阅群 @ 消息（`GROUP_AT_MESSAGE_CREATE`）和好友消息（`C2C_MESSAGE_CREATE`）。适配器负责回调验证与签名校验。项目的内网测试域名只接受局域网流量。[QQ 事件订阅文档](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)

如果测试应用支持 WebSocket 网关，可以使用以下出站连接配置。在同一份 dotenv 文件中先定义 `appid` 和 `appsecret`，再用 `${appid}`、`${appsecret}` 引用已有值。`c2c_group_at_messages` 同时订阅群 @ 和好友私聊。[QQ 适配器配置](https://github.com/nonebot/adapter-qq/blob/v1.7.4/nonebot/adapters/qq/config.py)

```dotenv
DRIVER=~fastapi+~httpx+~websockets
QQ_BOTS=[{"id":"${appid}","secret":"${appsecret}","use_websocket":true,"intent":{"c2c_group_at_messages":true,"interaction":true,"guilds":false,"guild_members":false,"guild_message_reactions":false,"message_audit":false,"at_messages":false}}]
```

重启后，双协议部署的 `Loaded adapters` 应列出 `OneBot V11` 和 `QQ`。只启用官方 Bot 时配置 `BOT_ADAPTERS=["qq"]` 并保留 `QQ_BOTS`，启动日志应只列出 `QQ`。可在登记的测试群 @ 机器人发送 `/mai.song 987654321` 验证未命中时的文字回复，再在好友私聊发送 `/chuni.song 歌名` 验证有封面曲目的图片回复。

### UUID 权限存储演练

ORM 修订 `f2a7c840bd13` 建立 UUID 权限规则、命令等级和快照修订表。当前聊天守卫仍读取 `permissions.json`，身份库可用时还会核对 UUID 规则。保留原 JSON，并在升级 ORM 后用停止旧写入端时的最终文件执行 `import-v3`。后续仅在需要手动编辑 v4 快照时使用 `reload-v4`，用 `export-v4` 可从数据库导出当前快照。

```bash
uv run python scripts/orm.py upgrade
uv run python scripts/permissions.py import-v3 /path/to/permissions.json

# 仅在手动编辑 v4 快照后重载
uv run python scripts/permissions.py reload-v4 /path/to/permissions.v4.json

# 按需导出快照
uv run python scripts/permissions.py export-v4 /path/to/current.v4.json
```

首次导入保留输入文件并在同目录生成 `permissions.v4.json`。再次导入相同来源会保留 SQL 中的后续修改和已有的 v4 文件，不同来源会提示冲突。编辑 v4 副本时保留 `global.blacklist` 和 `global.whitelist`，清空名单使用 `[]`。用 `reload-v4` 提交后，过期的本地编辑会保留，当前数据库快照另存为 `*.current.json` 供核对。变更生效后导出失败，可用 `export-v4` 写到一个新路径。恢复旧版本时使用升级前的备份。

### OpenID 与旧绑定迁移

升级前先停止所有可写的 Bot 实例、管理后台和出刀监控，再备份同一时点的身份与会战数据库、账号核验库、`data/priconne/account/` 和 `data/priconne/clanbattle/`，并核实加密密钥备份可读。按 [迁移指南](qq-official-migration.md#3-迁移数据库并启动) 核对 ORM 各分支头，再启动新版。会战账号归属由修订 `a5169bcc704e` 引入。

`d7b3e26c2410` 按旧群号迁移出刀流水，保留每笔出刀的主键、游戏 UID、出刀编号和人工结算引用。`a64c9f20e7d1` 接在 `f2a7c840bd13` 之后，将现场登记里的群号和 QQ 号分别回填为群 UUID 和用户 UUID。

修订 `b3d01ac9f842` 为会战登记补上修改时间，并创建提醒投递表 `priconne_battle_reminder`。旧预约以升级时刻作为版本起点，旧挂树和申请取原登记时间。双 Bot 实例使用同一份会战身份库、群绑定及投递配置。官方群需要开启主动推送权限。

监控把到王、自动下树的待发记录与相应登记的清理一起提交。选定的 Bot 离线时，待发记录保留在库中；该 Bot 恢复后可领取有效期内的提醒。到王提醒有效至本次观测后 120 秒、该王已过或活动结束，自动下树提醒有效至活动结束。对明确的暂时失败，调度器按 30 秒、60 秒间隔重试，每项最多尝试三次。

排查重复或漏收时，可用群 UUID、期号、王和周目查询投递表。`sender` 和 `attempted_at` 指向最近尝试的 Bot 和 Unix 时间，`sent` 的 `message_id` 可用于核对平台回执。`uncertain` 表示发送途中断开或尚未取得确定回执，调度器只领取 `pending`。请根据群历史人工核对。降级遇到待发或待核对记录会停止；先停写并备份投递表与队列，核对实际送达及已清理登记，再决定恢复点。

预约、挂树、出刀申请只折叠内容相同的登记。合并保留最早的行 ID，SL 取最近一次游戏日。合并后同一王有多条登记时，预约可按唯一周目修改，也可在管理后台逐条清理。挂树和申请可用「下树」「取消申请」清理本人登记后重登。有旧队列而群配置缺失期号时，监控会保留队列并提示核对。请先用备份核实所属期次，再恢复群的会战配置。

旧表需要每条登记都有可还原的群号和 QQ 号。已有纯 OpenID 登记时，降级会在改表前停止。需要恢复旧版本时，先停写并保存升级后的增量，再恢复同一时点的备份，对账期间新增的登记。完全相同的历史副本也只能从升级前备份还原。

首次访问旧群或手动认领旧群时，会从该群的 `clanbattle.json`、`member_links.json` 导入配置、名册和成员登记。导入后通过 Bot 和管理后台修改，这些操作写入 UUID 业务表。已使用原生身份或已导入业务配置的实例如需回退，请恢复升级前的备份。

在 OneBot 或官方会话发 `/openid uuid` 查看当前身份。官方群里的成员 OpenID 按应用和群隔离，好友 OpenID 按应用隔离。完成原有 `bind`、`link` 或群核验流程后，旧 UUID 指向活动 UUID。已确认的 v5 关系在首次使用 UUID 功能时接续。两端都有战绩时，保留独立出刀，仅折叠战斗标识及内容一致的副本。若伤害、配置或游戏 UID 归属冲突，UUID 合并整笔回滚；核验凭据独立保存。核对数据后在对应会话发 `/openid uuid` 即可重试。

`当前战报`、`会战复盘`、`今日出刀` 等报表按群 UUID 读取。活动期内，新官方群的群主或管理员可发送【开启本期登记】，成员可在离线时预约、挂树、留言申请和取消。伤害申报使用本期 120 秒内的在线监控。已核验双协议群沿用所选 Bot 的响应路由。名册由会战监控或已认领群提供。适配的插件可用 `src.plugins.platform_adapter.identity.subjects_for_event(bot, event)` 取得用户和群 UUID。游戏角色继续使用游戏 UID。


**纯官方新用户和新群**

- 好友私聊发送 `/acc.bind` 开始 LXNS OAuth 授权，也可以直接发送 `/acc.bind <舞萌好友码>`。用 `/acc.list` 查看绑定和默认账号。好友身份与群成员身份各自建档。
- 要在群里使用同一份绑定，在目标群发 `/openid`，复制**个人绑定标识**。在官方私聊发 `/openid link <群内个人绑定标识>`，十分钟内用本人账号回目标群发收到的 `/openid link-confirm <码>`。用 `/openid status` 查看关联并用 `/acc.list` 核对账号。双方已有独立资料时保留两边的记录，交由运营核对。
- 群管理员或群主发送 `/日程提醒设置 18:42` 订阅日程，用 `/日程提醒状态` 查看。两个协议都按内部群 UUID 保存设置，重启后从身份库恢复。官方 Bot 需要该群的主动消息权限。

**从旧库迁移**

双 Bot 共存时连接同一套业务库。首次升级到 v5 会回填已有个人绑定和群路由。管理员可在新群已使用日程后补认领旧群号。

**日程订阅升级**

1. 停止各实例的旧日程调度，备份身份库、群核验库和 localstore 中的 `schedule_push.json`。各实例共用身份库与群路由。按本页 ORM 流程执行 `scripts/orm.py upgrade`、`check` 和 `current`，确认包含修订 `c7e24d9a610b` 后启动新版。
2. 启动时从原路径导入配置。指向同一群的两份旧配置优先采用 `g:<id>` 的区服、时分和到期开关。日志列出被覆盖的键和找不到群记录的键，原 JSON 留作核对。补齐群核验记录后重启可重跑导入。管理员通过命令改过的设置优先，同一优先级在群合并时沿用目标群配置。
3. 每个区服按上海日期每天投递一张图，有效窗口为计划时刻起 60 秒。每小时把该群订阅区服中一小时内到期的活动汇总为一条消息。选定 Bot 离线时可在有效期内恢复，切换路由或并行运行多实例共用同一份去重记录。
4. 核对投递时，按群 UUID 查看 `bot_delivery`，用 `id` 关联 `bot_delivery_attempt.delivery_id`。尝试表保存 `sender`、Unix 时间 `attempted_at`、`state` 和平台 `message_id`。明确限流会在有效期内退避重试，最多三次尝试。`uncertain` 表示需要按群历史核对，该记录会阻止自动重发。降级遇到新编辑的设置或投递记录会停止。如需回退，可在停写后恢复升级前的整套备份。

**竞技场订阅与查询升级**

1. 停止各实例的旧竞技场写入和轮询，备份同一时点的身份库、群核验库和 `DATA_PATH/binds.json`（默认 `data/pcrjjc/binds.json`）。各实例共用身份库与群核验库。在一个实例按本页 ORM 流程执行 `scripts/orm.py upgrade`、`check`、`current`。竞技场订阅、查询队列、通知依次对应 `d84e19bd405a`、`ed5b731ca602`、`f3c90d7124be`。查询账号的加密登录凭据由 `fa6be72a384f` 新增，当天的全局一级上线时段由 `e3618cfda97b` 新增。升级后再启动实例。
2. 新版启动时逐人导入 `arena_bind`，保留昵称、列表顺序、逐角色通知选项、原开关和投递目标。日志列出被跳过的旧键，例如 UID、昵称和选项三列长度不一致的订阅人。可对照备份核实后修正该条，再重启导入。每个已导入的旧键有独立记录，后续改名、退订和清空均以数据库为准。
3. 在群里用 `/竞技场订阅状态` 核对。用户 UUID 合并后，活动身份保留原序号，另一侧独有的 UID 依次追加。冲突的目标或开关会暂停推送。本人可发 `/在本群推送` 确认目标，或在希望接收提醒的 Bot 好友私聊发 `/换私聊推送`。单角色选项有分歧时，状态列出双方设置，用 `/竞技场设置 11010 1` 确认第一个角色的五位设置，用 `/竞技场修改昵称 1 新昵称` 确认名字。
4. 查询使用已有授权的 `PCRJJC_ACCOUNTS`。应用启动后即可处理查询，各实例对同一账号共享领取权。群里发送 `/竞技场绑定 <13位游戏UID>` 添加订阅，群里或好友私聊发 `/竞技场查询 <13位游戏UID>` 查实时排名。群内也可用 QQ 的成员菜单发送 `竞技场查询 @成员`，命令和 @ 可以紧贴。第一次成功观测建立排名基线，以后的升降写入历史。旧版内存里的观测无法从 `binds.json` 恢复。账号离线时仍可在群里查看、修改订阅和读取 `/击剑记录`。

   游戏端确认登录成功后，插件用会战凭据密钥加密保存查询账号的 `uid` 和 `access_key`。共享身份库的各实例挂载同一份 `PRICONNE_CREDENTIAL_KEY_FILE`。新查询进程优先用保存的凭据建立游戏会话。游戏端明确拒绝后，插件按已配置账号重新登录一次。密钥不可用时，本次凭据只保存在进程内。升级后的首次登录可能需要完成人工验证。

5. 登录需要人工验证时，超管发送 `/validatex` 领取当前验证信息，在同一管理入口用 `/validatex <任务码> <人工验证结果>` 提交。OneBot 支持超管私聊和配置的 `PCRJJC_GROUP` 管理群，官方 Bot 支持在 `SUPERUSERS` 明确配置了 `qq:APP_ID:user_openid` 的好友私聊。验证任务绑定到具体查询账号和请求，只能使用一次。账号暂停后，核对授权配置，通过 `/validatex 重试 <列表中的账号标识>` 恢复。其余查询账号可继续工作。

   每次需要人工验证的登录只提醒一位 `SUPERUSERS` 中的超管。优先使用在线官方应用匹配的好友私聊，其次使用已和数字 QQ 超管添加好友的 OneBot。收到提醒后，在该私聊发送 `/validatex` 查看验证或重试方式。验证提醒的投递回执使用 `arena.verification`。

6. 竞技场按国服 B 服游戏 UID、观测版本和变化类型识别提醒。多个订阅人在同一群关注同一变化时，群内合发一条，显示各自的角色昵称，仅提及在该群已核实且开启 @ 的成员。不同群分别投递。每条提醒自观测起五分钟内有效，期间可以等待所选 Bot 上线。关闭推送、换群或退订后，发送端会重新核实目标。

   维护当天，超管可在 OneBot 或官方 Bot 好友私聊发 `pcrjjc上线时段 10:00-11:00`，为所有一级上线提醒订阅调整时段。发 `pcrjjc上线时段` 查看，发 `pcrjjc上线时段 默认` 立即恢复。时段按北京时间计算，从开始时刻生效，到结束时刻停止，结束时间可写 `24:00`。登录和投递都须落在时段内。零点自动恢复 14:00–15:00。二级和三级为全天模式，冷却时间沿用原设置。

7. 私聊接收使用本人选择的渠道。`MAX_PRI` 设置可启用私聊的订阅人数，默认值为 `0`。官方端需要先关联本人的群身份和好友身份，再从对应应用的好友私聊选择私聊推送。客户端需要允许主动消息。OneBot 发送前检查好友关系。群内或好友私聊发 `/竞技场订阅状态` 可查看所选渠道及最近的投递问题。本人在目标群发 `/在本群推送` 才会切回群聊。[腾讯主动消息说明](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)
8. 在 `bot_delivery` 按 `source = 'arena.change'`、`event_key`、`target_uuid` 查找提醒。按 `delivery_id` 查 `bot_delivery_attempt` 可看到发送端、尝试时间、结果和平台消息 ID。`sent` 表示已收到平台回执，`uncertain` 表示发送开始后连接中断、缺少回执或进程退出，需核对实际会话。明确限流在有效期内最多尝试三次，间隔 15 秒和 30 秒。发送期间切换路由或重启，已送达和待核对的记录都能阻止重复投递。
9. 回退前停止接单、轮询和写入，保存升级后的订阅、观测、请求、待发项和回执。将 `fa6be72a384f` 回退到 `5ace984ba627` 会移除加密登录缓存，之后的查询登录可能需要再次验证。继续回退 4C 时，存在待发项、竞技场投递记录或官方私聊选择时，降级会停止。仍有排队、执行中或等待人工验证的查询时，降级会停止。已有订阅、导入标记或观测时，需使用同一备份点恢复并核对增量。

官方路由群收到成员退群通知时，竞技场会按同一组群与成员 UUID 清理该成员发往本群的订阅。两端报告同一次退群时，订阅只删除一次。OneBot 在这些群里静默处理，好友私聊和发往其他群的订阅按原投递设置继续工作。

### 竞技场源码

在群聊或好友私聊发送 `/竞技场帮助`，可从帮助图前的文字复制当前镜像对应的源码链接。GHCR 发布会自动传入构建参数 `IMAGE_SOURCE` 和 `VCS_REF`。自行构建并提供给用户时，将两项分别设为发布源码的 GitHub 仓库地址和实际用于构建的提交号。

### 会战账号与 AutoPCR 升级

Bot 镜像通过 HTTP 连接独立的 AutoPCR 服务。部署 AutoPCR 时，在与 Bot 对应的主仓版本检出固定的服务端源码，再与同版本的 [HTTP 桥接](../src/plugins/autopcr/_httpserver_asgi.py) 一起部署。

```bash
git submodule update --init src/submodule/autopcr
```

在 Bot 环境中填写 `autopcr_api_base_url`、`autopcr_public_base_url` 和 `autopcr_bot_token`。

1. 在已完成数据库迁移的实例上保留旧 `account/<QQ>.json` 和 `clanbattle/rungroup.json`。首次连接或开启监控时会按旧文件导入账号及群快照。损坏的账号文件在日志中列出文件名和错误类型，可修复后重启重试。已导入的账号和已取消的监控均保留数据库中的状态。
2. 在 OneBot 或官方 Bot 的好友私聊发 `绑定账号 <游戏账号> <密码>`。用 `会战账号` 查看账号编号，发 `会战账号 默认 <编号>` 选择默认账号。身份关联后，不同游戏账号都保留。两边原先各有不同默认账号时，需本人重新选择。官方好友与群身份通过 `/openid` 关联后即可在群中使用同一份授权。
3. 会战期内在群发 `/出刀监控`。管理员可用 QQ 的成员选择器在同一条消息里 @ 一名已授权的群成员。官方 Bot 通过此次群消息的原生 @ 识别目标，使用该成员的默认游戏账号。手动启动成功时会通知一次。切换 Bot、重启或后台续接同一期监控时静默恢复采集。监控人或群管理员可发 `/取消出刀监控`。群内的 `/状态` 和管理后台均可查看最近快照及等待原因。超管命令「缓存运行群」会将所有群的监控状态导出到 `clanbattle/rungroup-uuid.json`。
4. AutoPCR 聊天命令沿用 `autopcr_prefix`（默认 `#`）。例如在官方群发送 `/#日常记录`。个人操作使用已核验的旧 QQ，群账号使用已核验的旧群号及当前群角色。群管理员的「查禁用」仅查询本群可核验成员，「查群禁用」查询本群账号。「查内鬼」和「清内鬼」已在两个 Bot 和远端桥接停用。
5. 清日常等执行请求中断后，可从已关联的另一端发送相同指令。已取得远端任务号的请求会继续查询原任务。若收到「提交回执待核对」，请运营人员按本地回执号查询 `pcr_remote_operation` 的 `id`、`remote_path`、`created_at`、`job` 和 `state`，与远端同一账号的执行记录核对。确认原任务号后，可将该条回执从 `uncertain` 更新为 `accepted` 并填入 `job`。确认已有终态或远端确未接单后，才可将该条回执标记为 `done`。人工更新须限定原回执号、`state = 'uncertain'` 和 `job IS NULL`。
6. 需要回退时，先停止所有实例的接单和监控，保存新增账号、快照和未结回执。修订 `a5169bcc704e` 的表中已有数据时，降级命令会停止。使用同一备份点的数据库、旧文件与密钥恢复，再核对升级后的增量。

**个人绑定**

1. 在官方 Bot 好友私聊或开启全量消息的官方群直接发 `/openid`。仅接收 @ 消息的群需先从成员菜单 @ 官方 Bot。回复列出 AppID、当前 OpenID 和可直接复制的个人绑定标识。群内还会列出群绑定标识。
2. 本人用旧 QQ 私聊 OneBot，发送 `/openid bind <个人绑定标识>`。回到刚才的官方会话，发送收到的 `/openid confirm <核验码>`。每个码有效十分钟。
3. 用 `/openid status` 查看结果，或在已绑定的官方私聊发 `/acc.list` 核对原来的 LXNS 列表和默认账号。出现归属冲突时请运营核对原记录。

**两个 Bot 都在群内**

1. 部署时设置 `OPENID_OFFICIAL_UINS={"APP_ID":"官方机器人数字QQ号"}`。值使用 OneBot 在群中看到的官方机器人发送者 QQ 号。群管理员在官方端用 `/openid` 取得群绑定标识，然后在旧群向 OneBot 发 `/openid group-bind <群绑定标识>`。
2. 原群管理员向官方 Bot 发 `/openid group-confirm <申请号>`，在同一条消息里用 QQ 的成员选择器 @ 旧 Bot。官方 Bot 回复随机挑战并提及选中的成员。旧 Bot 只有收到来自已配置官方 QQ、且原生 @ 自己的挑战才确认群映射。
3. 在开启“接收全部消息”的已核验群，成员也可将个人绑定标识私发旧 Bot，使用 `/openid auto <个人绑定标识>`。旧 Bot 在该群原生 @ 发起人，官方端核对发送者、群、核验码和被提及的成员后关联账号。每位成员分别发起。缺少原生提及或未收到群事件时，使用上面的个人手动绑定。

**双 Bot 群的静默绑定**

两个协议连接同一实例，并通过 `OPENID_OFFICIAL_UINS` 配置官方 Bot 的数字 QQ。按需要选择启用范围，修改配置后重启实例。

- `OPENID_AUTO_BIND_GROUPS=["123456789"]` 为列出的数字群启用，包括尚未关联的群；`OPENID_AUTO_BIND_ALL=true` 为所有双 Bot 群启用。开启“接收全部消息”的群可以用一条普通文字发言。只接收 @ 的群可以在成员菜单选择 @ 官方 Bot 后输入文字。两种消息均在插件匹配前观察，文字可以是普通对话或业务指令。
- `OPENID_FIRST_COMMAND_USERS={"旧群号":["参加者QQ号"]}` 可在已有群映射中按名单试点，参加者可用已注册的命令或 @ 官方 Bot 后的文字触发。命令前缀遵循 `COMMAND_START`。所有范围默认关闭。

未关联的群用两端的群名、两秒内的相同文本以及匹配的账号昵称或群名片定位同一次发言。群名片缺省时仍可按账号昵称匹配。原生 @ 还要对应同一官方 Bot。群和成员各自双向唯一时，系统关联群号与群 OpenID、发言人的 QQ 与成员 OpenID，并合并内部 UUID。已有关联的群直接使用保存的群标识。绑定过程不发群消息，业务指令按群路由正常回复。

普通发言只观察到一份事件、同时有多个候选、已有绑定冲突或群指定由 OneBot 回复时，自动流程跳过。成员可以继续正常发言或使用手动绑定命令。`/openid status` 可查看自己的绑定。

已关联的双 Bot 群选择官方回复后，收到官方 Bot 的离群通知，群回复和主动投递会转到 OneBot。官方 Bot 重新入群时恢复官方优先。QQ 的机器人进退群事件与 OneBot 对 `OPENID_OFFICIAL_UINS` 中账号的成员进退通知均可更新状态。核验库 v8 在启动时增加在场状态和事件时间，较旧的通知不会回退路由。可用 `/openid status` 查看当前业务端。

在启用自动绑定的双 Bot 群，`竞技场查询 @成员` 会配对两端收到的同一条消息。两端必须各有一个原生提及并能唯一核对，才能关联目标的 QQ 号和群内 OpenID。目标无需先发言。新关联完成后，当前查询使用合并后的 UUID 读取旧订阅，由群路由选定的 Bot 回复。缺少另一端的事件或发生冲突时，可通过 13 位游戏 UID 查询，也可请成员手动绑定。

同一 App 的好友私聊可以复用与 `user_openid` 值相同的已核验 `member_openid`。已有明确私聊绑定时按该记录处理。值不同或历史记录存在歧义时，可用 `/openid link` 或手动绑定。旧 Bot 停用时可使用 QQ 邮箱认领。

**旧 Bot 已停用**

个人可在官方 Bot 好友私聊发 `/openid email <旧QQ号>`。Bot 按旧号码生成收件地址 `<旧QQ号>@qq.com`。在同一私聊发邮件中的 `/openid confirm <六位验证码>` 完成认领，之后可用 `/openid uuid` 和 `/acc.list` 核对。已通过 `/openid link` 关联的群成员身份会接续已有绑定。群本身的归属另走下方群核验流程。

要启用发信，在 Bot 的部署环境设置 `OPENID_MAIL`。发件服务器使用隐式 TLS 并校验证书，默认端口为 465。`username` 默认使用 `sender`，`password` 填 SMTP 发信凭据。用 `openssl rand -hex 32` 生成独立的 `code_key`，各 Bot 实例共用该密钥。密钥用于验证数据库里的验证码摘要，轮换后可重新申请验证码。使用 QQ 邮箱作为发件箱时，请开通 SMTP 并使用邮箱授权码。[腾讯发信配置说明](https://hiflow.tencent.com/document/applications/qq-mail/)

```dotenv
OPENID_MAIL={"host":"smtp.example.org","port":465,"sender":"bot@example.org","password":"<SMTP 发信凭据>","code_key":"<本地生成的随机密钥>"}
```

验证码 10 分钟有效，最多可尝试 5 次。发起私聊和收件号码分别计数，相邻申请至少间隔 60 秒。从首次申请算起，每个 24 小时配额窗口最多申请 5 次。重发后使用新邮件。核验库 v6 在升级时建立验证码与发信计数表。已有归属冲突按原绑定规则处理。邮箱未启用或无法收信时，可以申请人工核验。

- 个人在目标官方会话发 `/openid recover <旧QQ号>`。运营人员通过原 QQ 私聊核验申请人，在当前应用的官方超管私聊发 `/openid issue <申请号> <已核验的旧QQ号>`，把收到的确认码交付给该旧 QQ。申请人回原官方会话发 `/openid confirm <确认码>`。
- 群主或管理员在官方群发 `/openid group-request <旧群号>`。运营人员进入原群，核对群资料中的数字群号和当次申请，再在官方超管私聊发 `/openid group-approve <申请号> <旧群号>`。
- 超管的 `SUPERUSERS` 项使用 `qq:APP_ID:user_openid`，其中 `user_openid` 从本人的官方私聊取得。OneBot 的数字超管项可同时保留。

**切换群业务**

新核验群和纯 OpenID 群默认由官方 Bot 处理业务。已有群使用库内保存的路由。运营人员可在官方超管私聊发 `/openid route <旧群号> qq` 或 `/openid route <旧群号> onebot` 显式选择回复端。选择官方端后，即使网关短时离线，OneBot 也只处理身份绑定。开启“接收全部消息”并配置空前缀后，群内直接发 `状态`、`boss状态` 或 `预约表` 即可查询。两端首次从同一条消息确认群和成员身份时，需要旧身份的命令会等 UUID 合并提交后再执行。舞萌、中二及自然语言查歌可以在后台核验期间先回复。群内由群选定的 Bot 回复。

尚未核验的群使用 `OPENID_OFFICIAL_UINS` 识别官方账号。OneBot 查询群成员列表，只缓存配置中官方账号的在群状态，五分钟后刷新，并在收到这些账号的入群、退群通知或发言时更新。查询暂时失败时沿用已知状态，首次查询失败的群维持 OneBot 服务。只看到官方账号在群不会建立群号、OpenID 或个人 UUID 之间的关联。

官方账号在群且未显式切回 OneBot 时，普通群命令、第三方插件和主动群消息均停止从 OneBot 投递。仅支持 OneBot 的群功能也会暂停。认领旧订阅、会战记录等数据仍需核验旧群；核验后，支持官方端的推送方可投递至对应的群 OpenID。旧 Bot 的私聊绑定、群绑定挑战和核验回执继续可用。

| 功能键 | 已接入的业务 |
| --- | --- |
| `openid` | 身份查询、官方私聊和群身份关联、旧号手动认领、人工恢复和切换群业务。使用独立的 `openid` 插件权限。 |
| `accounts`、`calendar` | 支持纯 OpenID 的 LXNS 绑定、账号列表与默认账号、舞萌查分和群日程设置 |
| `events` | OneBot 和官方 Bot 的赛事、队伍命令均返回暂停说明。历届参赛记录和成绩保留，赛事排名自动查分已停用 |
| `arcade.query` | 两端支持自然语言查歌、查歌曲收录的游戏和查曲师。群聊使用群路由，好友私聊可直接发问 |
| `aliases` | 两端支持 `/arcade.alias` 和 `/arcade.editor`（引导至统一管理后台 `/manage/aliases/`）。`/admin.alias` 的官方超管权限由当前应用的好友私聊核验 |
| `clanbattle` | 按 UUID 登记、预约、挂树、SL、查看状态和战报，用已授权的游戏账号启停本期监控，由本群选定的 Bot 发送到王与自动下树提醒 |
| `arena` | 按用户和群 UUID 保存竞技场订阅。两端支持新增游戏 UID、实时查询、状态、记录和设置。群提醒按变化合发并记录回执。私聊使用本人所选的官方好友会话或 OneBot 好友关系 |
| `autopcr` | 按 UUID 核验个人或群的远端账号，跨 Bot 续查已接单的任务，群内示例为 `/#日常记录` |
| `management` | 官方好友私聊可发送 `管理后台 公会战 <群 UUID>`。好友身份须先与该群成员身份关联，后台每次写入会复核本群权限 |
| `permission_admin` | 当前应用的好友私聊超管可发 `/perm help`。支持按用户 UUID 或旧 QQ 号管理禁用、全局名单和 handler 等级。群权限操作仍在 OneBot 群内进行，跨群操作须从已配置的控制台群发起。 |

合刀可直接发送 `cal 700 30s`、`合刀 700 30s` 或 `尾刀计算 700 30s`。官方端也支持会战帮助、档线、催刀、KPI、播报设置和管理员出刀修正。环奈笔记支持日程及 Wiki 查询，原需 @ 的角色查询继续需要 @。`mai.pic` 支持附图和协议已解析的引用图片。

「记一下」用于在已启用竞技场的群录入 B 服对战履历详情。用同一条消息附图，或引用消息中带的图片。默认按本人主动发起的挑战取左侧进攻方，也可用 `记一下 右攻` 标明右侧进攻。每场分别识别双方五个头像与胜负。双 Bot 使用当前群路由，重复上传的阵容和结果只保留一份。部署时运行数据库迁移，确保修订 `5ace984ba627` 已生效。

用 `bjjc 五人防守阵容` 查询本群已录入的进攻胜利战报。可以同发或引用防守截图，也可先发 `bjjc`，由同一成员在原会话 60 秒内补发。完整对战履历详情取右侧队伍作防守阵容。外部查作业和依赖外部资料的 `tjjc`、`rjjc` 已下线。


群主或管理员可在本群发送 `清空KPI` 查看本群修正条数。同一人须在两分钟内在本群发送 `清空KPI 确认 <确认码>`。确认时复核群角色与预览的修正内容，只清理本群 KPI 修正。两端同群由已选定的 Bot 处理。

### 官方好友私聊维护

在 `SUPERUSERS` 配置当前应用的 `qq:APP_ID:user_openid` 后，可向官方 Bot 的好友私聊发送以下命令。

| 命令 | 用途 |
| --- | --- |
| `/admin.update`、`/admin.update status` | 发起单次后台曲库同步并查询结果 |
| `/admin.clean` | 清理可重建的舞萌、中二曲图缓存 |
| `/admin.search pending [数量]`、`/admin.search show <编号>`、`/admin.search embedding status` | 查询待审记录、单条诊断及索引状态 |
| `更新wiki数据库`、`wiki更新状态` | 发起后台 Wiki 更新并查询各区服结果。更新失败的区服继续使用原库 |
| `缓存运行群` | 将监控快照写入本机的 `clanbattle/rungroup-uuid.json`，回复已导出的群数 |
| `更新花名册`、`重载花名册`、`花名册更新状态` | 后台更新全实例的角色名和别名。更新失败时继续使用上一份可用名册 |
| `pcrjjc关闭排名上升` | 批量关闭当前竞技场订阅中的排名上升提醒 |
| `pcrjjc关闭私聊推送` | 停用当前开启的私聊推送，保留订阅和私聊渠道 |
| `pcrjjc删除绑定 <用户 UUID 或已关联旧 QQ>` | 预览并删除指定用户的竞技场订阅 |
| `提醒掉线` | 预览过期且尚未恢复的监控，确认后停止这些监控，再按各群投递路由通知 |
| `启用肃正协议 <群 UUID>` | 在目标群停止监控后，预览并清理该群的战绩、登记、SL 和提醒记录。官方群须关联当前应用 |
| `update_device_id` | 预览并更新本机自动报刀设备 ID，下次应用启动时生效 |
| `/priconne.captcha`、`/priconne.captcha 手动`、`/priconne.captcha 自动` | 查看或切换本实例的过码模式 |
| `开启群聊转发`、`关闭群聊转发` | 控制 OneBot 塔罗占卜的合并转发 |

花名册和竞技场批量命令也支持 OneBot 超管好友私聊。批量命令先显示受影响的订阅人和条数，并在同一好友私聊按提示于两分钟内确认。影响范围变化后需重新预览。

删除订阅、提醒掉线、肃正协议和更新设备 ID 在两个协议上均限超管好友私聊。预览后，由同一账号在原 Bot 的好友私聊中，于两分钟内按提示发送原命令加 `确认 <确认码>`。确认码只能使用一次。目标、租约、数据范围或设备文件变化后需重新预览。

### 本群竞技场提醒设置

部署时按数据库迁移步骤执行 `scripts/orm.py upgrade` 和 `check`，确认 `430af795d612` 已生效。群主或管理员可在本群发 `竞技场群设置` 查询，或发送 `竞技场群设置 关闭排名上升`、`竞技场群设置 恢复排名上升`。开关按群 UUID 保存，作用于发往本群的 JJC 和 PJJC 排名上升消息。恢复后按成员自己的订阅设置投递。双 Bot 群使用已选投递端。

LXNS 账号按内部用户 UUID 归属。两端核验关联后，已有的游戏资料、OAuth 凭据和别名申请会接续。双方分别有游戏账号时，请用 `/acc.list` 查看列表，再用 `/acc.default set <账号键>` 选定默认账号。若两条历史 LXNS 记录使用同一游戏好友码，认领会中止，双方资料保留供核对。

这些功能也可通过 `PLUGIN_ADAPTERS` 按协议启用。定时群推送按已选路由发送，官方端会先检查群的主动消息权限。若权限关闭或目标 Bot 离线，群设置和订阅保留。其他 pip 插件仍需分别接入协议路由和身份解析。[QQ 主动与被动消息](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html)

## Playwright GPU 与字体

渲染镜像由 `Dockerfile.playwright` 构建，Node 服务和 Python 客户端均固定 Playwright 1.57.0。默认 `PLAYWRIGHT_GPU_MODE=auto`：在实际渲染进程核对 renderer、GPU 合成和栅格状态，硬件不可用时退回软件渲染。`cpu` 强制软件，`gpu` 要求硬件成功，否则服务启动失败。就绪检查在探测和回退结束后才通过。

Linux NVIDIA 部署需先安装宿主 NVIDIA 驱动与 NVIDIA Container Toolkit，再启用设备覆盖：

```bash
./scripts/docker-compose.sh --env-file .env.prod -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
docker logs playwright --tail 30
```

开发栈将第一个配置换为 `docker-compose-dev.yml`。覆盖只为 Playwright 预留 GPU，并开放 `graphics,utility` 驱动能力；普通 Docker/Windows Docker Desktop 使用基础配置即可。设备预留报错需检查宿主驱动/Toolkit，浏览器的软件回退无法绕过 Docker 的设备配置错误。GPU 模式是 Compose 服务配置；写在 `.env.prod` 时需要上面的 `--env-file .env.prod`。启动日志会列出实际 mode、renderer、hardware、features 和回退原因；仅 `nvidia-smi` 可见不能证明 Chromium 已加速。

本地 Windows 可用同版本 Node Playwright 执行 `node tools/playwright_server.cjs`，启用 GPU 时使用 ANGLE/D3D11；Linux 使用 Vulkan 参数。服务端按自己的操作系统选择参数，远程 `HTMLRENDER_CONNECT` 不受 bot 的 `htmlrender_browser_args` 控制。其他平台可使用默认/软件路径；本轮未验证 macOS 硬件加速。

Playwright 镜像注册 Inter、Noto Sans JP、思源黑体 CN 和修复后的六个源泉圆体 TW 字重。Chiffon 卡片优先使用 Bot 和 Playwright 两端只读挂载的 MiSans Regular，缺文件或缺字时按模板使用内置 OFL 字体。模板和预热共用同一份字体声明。MiSans 文件来源和挂载路径见 [README 渲染字体](../README.md#渲染字体)。原 GenSen TTC 的损坏 cmap 已修复为保留完整 TW 字形的 TTF，可核对或重新生成：

```bash
uv run python tools/repair_gensen_fonts.py --check
uv run python tools/repair_gensen_fonts.py
```

本地浏览器要获得 `local()` 收益，需从 `src/plugins/chiffon_bot/shared/render_templates/fonts` 安装上述相同文件和版本；GenSen 安装修复的 `GenSenRounded2-TW-*.ttf`，避免同时安装同名旧 TTC。Windows 选择字体文件后使用“为所有用户安装”；Linux 将指定字体复制到 `/usr/local/share/fonts/chiffon` 并执行 `fc-cache -f`。无需安装全部展示字体，未安装字体仍由 URL 加载。

字体和启动器随渲染镜像打包；修改后执行 `docker compose -f docker-compose-dev.yml up -d --build playwright`，生产配置同理。bot 源码热更新挂载保留。容器内字体位于 `/app/src/.../fonts`，素材在双方共同挂载的 `/app/data`；本地/远端浏览器必须能访问模板里的文件路径，跨操作系统 `file:` URI 不会自动映射。

## Playwright 二进制图片返回

`HTMLRENDER_BINARY_ENDPOINT` 指定同一 Playwright 服务的 HTTP 地址，例如容器间 `http://playwright:3002`。截图仍使用标准 Playwright API，图片字节经 HTTP 返回，避免大图片在服务端到 bot 的协议链路中反复序列化。留空继续使用标准协议；旧服务、版本不兼容或 HTTP 失败会回退。图片质量、尺寸、资源检查和素材热更新保持原行为。

Compose 示例默认启用容器内地址，不发布生产 HTTP 端口。开发栈另提供 `127.0.0.1:23002`，主机运行 bot 时设 `HTMLRENDER_BINARY_ENDPOINT=http://127.0.0.1:23002`；本机 Node 服务使用 `http://127.0.0.1:3002`。HTTP 服务须与 WebSocket 连接指向同一服务，仅供可信内网使用。每个请求独立关联页面，结果领取后删除，最多16个请求/64MiB临时图片字节、单张16MiB、60秒过期，不复用结果图片或落盘。

升级时重建 Playwright 镜像并重建 bot 容器以载入端点环境变量，例如 `docker compose -f docker-compose-dev.yml up -d --build playwright dreamrain-bot`。清空该配置可回到标准返回路径。二进制适配固定 Playwright1.57.0；升级版本时需同时验证服务端和 Python 客户端，未知服务端版本保留标准截图路径。

## 配置

主要环境变量（`.env` / `.env.prod`）：

| 变量 | 说明 |
|------|------|
| `SUPERUSERS` | 管理员 QQ 号列表 |
| `COMMAND_START` | NoneBot 命令起始符，框架默认 `["/"]`。本项目示例含空字符串，允许直接发送命令。 |
| `COMMAND_SEP` | NoneBot 命令组的层级分隔符。示例为 `[".", " "]`（如 `/mai.b50`、`/mai b50`）。省略此项时框架默认使用点号 |
| `db_engine` | 数据库引擎：`postgres` / `sqlite` |
| `lxns_api_key` | LXNS API 密钥（LXNS 查分/数据接口相关功能需要；未配置时插件仍可启动） |
| `song_search_embedding_enabled` | 是否启用查歌 embedding 兜底，默认 `false` |
| `song_search_embedding_endpoint` | 本地 embedding HTTP 端点，兼容 Ollama `/api/embed` 和 Hugging Face TEI `/embed`，默认 `http://127.0.0.1:11434/api/embed` |
| `song_search_embedding_model` | embedding 模型名，例如 `Qwen/Qwen3-Embedding-0.6B` / `bge-m3` / `embeddinggemma` |
| `song_search_embedding_path` | embedding 缓存基准路径；歌曲向量按游戏保存在同目录 `<文件名>.<游戏>.npz`，查询向量保存在 `<文件名>.queries.jsonl`；旧歌曲 JSONL 缓存可读取并在后台更新时迁移，原文件保留 |
| `song_search_embedding_threshold` | embedding 命中阈值，默认 `80.0` |
| `song_search_embedding_rebuild_batch_size` | rebuild embedding 时每批请求条数，默认 `32`；如调大 TEI `--max-client-batch-size` 可同步调大 |
| `song_search_reranker_enabled` | 是否启用查歌 reranker 精排，默认 `false` |
| `song_search_reranker_endpoint` | 本地 reranker HTTP 端点，兼容 Hugging Face TEI `/rerank`，默认 `http://127.0.0.1:11435/rerank` |
| `song_search_reranker_model` | reranker 模型名，例如 `Alibaba-NLP/gte-multilingual-reranker-base` / `bge-reranker-v2-m3` |
| `song_search_reranker_threshold` | reranker top1 最低分，默认 `0.0`；纯语义候选须设置正值并通过此门槛 |
| `song_search_reranker_min_margin` | reranker top1/top2 最小分差，默认 `0.0` |
| `ONEBOT_ACCESS_TOKEN` | OneBot 鉴权 Token |
| `PLAYWRIGHT_GPU_MODE` | 渲染服务模式：`auto`（默认，硬件不可用时回退）、`cpu`、`gpu`（硬件失败则拒绝启动）；通过 Compose 环境传给渲染服务 |

完整配置项参见 [.env.example](../.env.example)。
