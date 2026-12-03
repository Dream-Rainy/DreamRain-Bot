# 从 OneBot 迁移到 QQ 官方 Bot

[返回 README](../README.md) · [部署与配置](deployment.md)

这份指南适用于已有数据的 DreamRain-Bot OneBot V11 实例。命令以 Linux／WSL 上的 Docker Compose 为例。使用已有的 Compose 项目名、数据库和数据挂载。接入官方 Bot 与更换数据库引擎是独立操作，升级时沿用原数据库引擎和主版本。

| 旧 Bot 状态 | 目标配置 | 接续旧身份的方式 |
| --- | --- | --- |
| 继续运行 | `BOT_ADAPTERS=["onebot.v11","qq"]` | 两端连接同一个新版实例，先核对一个群，再逐群切换。 |
| 已停用 | `BOT_ADAPTERS=["qq"]` | 在官方好友私聊认领旧 QQ，在目标群申请原群关联。 |

## 1. 记录基线并备份

在当前部署目录用原来的 Compose 配置执行命令。若部署时指定过项目名或多份 Compose 文件，沿用原来的 `-p` 和 `-f` 参数。

升级前选一个有历史的群和成员，记录出刀流水或战报、预约队列、LXNS 默认账号、竞技场订阅和群权限。另记录原 Playwright 和 AutoPCR 版本，以便回退时恢复相同的依赖。之后对照这些记录验收。

```bash
old_compose=(docker compose --env-file .env.prod -f docker-compose.yml)
stamp=$(date +%Y%m%d-%H%M%S)
umask 077
backup_dir="$HOME/dreamrain-backups/$stamp"
mkdir -p "$backup_dir"

old_container=$("${old_compose[@]}" ps --all -q dreamrain-bot)
old_image=$(docker inspect --type container --format '{{.Image}}' "$old_container")
old_project=$(docker inspect --type container --format '{{index .Config.Labels "com.docker.compose.project"}}' "$old_container")
printf '%s\n' "$old_project" > "$backup_dir/compose-project.txt"
old_tag="dreamrain-bot:pre-qq-$stamp"
docker image tag "$old_image" "$old_tag"
docker image inspect --format '{{.Id}} {{json .RepoDigests}}' "$old_image" > "$backup_dir/old-image.txt"
printf '%s\n' "$old_tag" >> "$backup_dir/old-image.txt"
```

如果旧容器已移除，用部署记录里的旧镜像 ID 或已核验的固定标签取得原镜像，并记录原 Compose 项目名。确认旧 digest 能从备用部署环境拉取，或用 `docker image save -o "$backup_dir/old-image.tar" "$old_tag"` 保存本地版本。使用旧 GHCR 标签时先实际拉取一次，包版本列表可能还显示缺少平台清单的版本。

停止所有写入同一份数据的 Bot、独立管理后台、会战监控和定时任务。默认 Compose 下，先停止 `dreamrain-bot`，保留 PostgreSQL 运行以便导出。以下示例使用当前模板的挂载路径。若原部署用了自定义路径，先将 `tar -C` 的目录替换为实际的 `APP_DATA_DIR`。

```bash
"${old_compose[@]}" stop dreamrain-bot
cp -p -- .env.prod docker-compose.yml "$backup_dir/"
tar -czf "$backup_dir/runtime-data.tar.gz" -C runtime/data .
```

- **数据库**。备份 `SQLALCHEMY_DATABASE_URL` 对应的 ORM 库和 `db_engine`、`db_credentials`、`db_url` 对应的 Chiffon 库。两者连接同一数据库时导出一次即可。另有独立的聊天记录库时也要备份。
- **运行文件**。保留完整数据挂载和单独指定的 localstore 目录，包括旧 `permissions.json`、`binds.json`、`schedule_push.json`、会战账号、快照、名册和群配置。继续使用同一 OneBot 账号时，一并保存 NapCat 和 QQ 的配置挂载。
- **配置和密钥**。保存实际使用的 Compose 配置、覆盖文件、dotenv 文件、AutoPCR 服务配置及密钥挂载。已有加密凭据时，保留 `PRICONNE_CREDENTIAL_KEY_SOURCE` 所指的原密钥。另有账号核验库或文件挂载时，将它和上述数据归为同一批备份。

**PostgreSQL**。以下命令用于模板中名为 `postgres` 的服务。应用接入外置数据库或使用多套数据库时，在原数据库服务分别导出实际连接的库。

```bash
"${old_compose[@]}" exec -T postgres sh -ec 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$backup_dir/postgres.dump"
"${old_compose[@]}" exec -T postgres pg_restore --list < "$backup_dir/postgres.dump"
```

**SQLite**。停写后备份实际使用的每个 SQLite 数据库及仍存在的 `-wal` 文件，放在同一批备份中。位于 `APP_DATA_DIR` 内的库会随目录归档，外部挂载需另行复制。Chiffon 的默认容器路径为 `/app/data/chiffon_bot/db.sqlite3`，以实际配置为准。也可以使用 SQLite 的 `.backup` 生成独立副本。用备份副本打开或试恢复一次，再继续升级。

## 2. 准备新版配置和镜像

保留原 `.env.prod` 的数据库、挂载和凭据配置，参照 [配置示例](../.env.example) 合并新设置。已有会战密钥继续挂载原文件。首次启用加密时，按 [部署步骤](deployment.md#完整部署docker-compose) 生成并备份密钥。需要出刀监控或日常功能的实例，请先按 [AutoPCR 升级说明](deployment.md#会战账号与-autopcr-升级) 准备对应版本的独立 HTTP 服务。

1. 在 QQ 开放平台为当前应用配置好友私聊和群消息接入，把官方 Bot 加入试点群。按 [QQ 连接配置](deployment.md#查歌和官方-qq-连接) 填好 `QQ_BOTS`、`DRIVER` 及 WebSocket 或 Webhook 订阅。Webhook 回调需要腾讯能够访问的 HTTPS 地址。
2. 在试点群的机器人权限设置分别核对**接收全部消息**与**允许主动发送消息**。前者决定普通消息是否投递给 Bot，后者用于会战、竞技场等群主动提醒。只接收 @ 消息的群，请从 QQ 成员菜单 @ 官方 Bot 再发命令。
3. 双 Bot 部署设置 `BOT_ADAPTERS=["onebot.v11","qq"]`、保留原 OneBot 反向 WebSocket 连接，并配置 `OPENID_OFFICIAL_UINS={"APP_ID":"官方机器人的数字QQ号"}`。这里用 OneBot 看到的官方账号 QQ 号。旧 Bot 已停用时设置 `BOT_ADAPTERS=["qq"]`。
4. 检查 `APP_DATA_DIR`、`APP_LOG_DIR` 的宿主目录已经存在，且运行 UID/GID 对它们可写，对 `.env.prod` 和密钥可读。保留原 PostgreSQL 数据目录和连接配置。

用新版仓库内的脚本准备镜像。下面两种方式按部署来源选一种。源码构建时把 `BOT_IMAGE` 设为目标版本专用的本地标签。使用预构建镜像时，将 `BOT_IMAGE` 设为已验收的固定标签或 `ghcr.io/所有者/镜像名@sha256:…`，并用有读取权限的账号登录镜像仓库。

从源码构建

```bash
compose=(./scripts/docker-compose.sh --env-file .env.prod -f docker-compose.yml)
"${compose[@]}" build dreamrain-bot playwright
```

使用已发布的 Bot 镜像

```bash
compose=(./scripts/docker-compose.sh --env-file .env.prod -f docker-compose.yml)
"${compose[@]}" pull dreamrain-bot
"${compose[@]}" build playwright
```

如果使用的是外置渲染服务，沿用实际 Compose 中的 Playwright 配置和目标版本。准备好 Compose 依赖的镜像，后续启动使用已经拉取或构建的镜像。

## 3. 迁移数据库并启动

保持旧写入端停止。用新版镜像和原数据挂载执行下列命令。`run` 会按 Compose 配置启动所需依赖。数据库或渲染服务尚未就绪时，先确认对应服务健康。每条命令成功后再继续。

```bash
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py upgrade &&
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py check &&
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py current &&
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py heads
```

`current` 应覆盖 `heads` 列出的所有版本分支。当前版本的会战与竞技场相关修订头是 `e3618cfda97b`。以目标镜像实际列出的修订头为准。迁移失败时保留日志和备份，先查明失败位置。

有旧 `permissions.json` 时，按 [旧权限导入](deployment.md#uuid-权限存储演练) 将停写后的最终配置导入 UUID 权限库，并保留现有 JSON。以下路径适用于示例的 `LOCALSTORE_DATA_DIR=data`，如有插件目录覆盖则替换为实际路径。

```bash
"${compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/permissions.py import-v3 /app/data/permission_admin/permissions.json
```

确认版本和权限导入后，再启动 Bot 和查看日志。

```bash
"${compose[@]}" up -d --no-build --pull never dreamrain-bot
"${compose[@]}" logs --tail 200 dreamrain-bot
```

- `Loaded adapters` 应和目标协议一致。双 Bot 应看到 `OneBot V11` 与 `QQ`。分别核对 OneBot 反向连接和官方应用连接状态。
- Chiffon 首次启动升级 Tortoise 数据库并回填身份与曲库。在 Chiffon 库只读执行 `SELECT version FROM db_version ORDER BY id DESC LIMIT 1;`，当前版应返回 `8`。上一步的 ORM `check` 检查的是 Alembic 管理的库。
- 竞技场订阅和日程从原路径导入。会战群配置、成员名册及账号随首次使用、核验或监控恢复接续。核对日志中的跳过或冲突记录，再和旧文件对账。专项说明见 [OpenID 与旧绑定迁移](deployment.md#openid-与旧绑定迁移)。新版会重新建立竞技场排名基线，进行中的旧猜歌对局需重新开局。

## 4. 核验身份并切换群回复

先在官方好友私聊和试点群发 `/openid`，确认对应应用可回复。在官方好友私聊取得运营账号的 `user_openid` 后，将 `qq:APP_ID:user_openid` 加入 `.env.prod` 的 `SUPERUSERS`，重启使配置生效。原 OneBot 数字超管可一并保留。

### 旧 Bot 仍在运行

1. 为试点群设置 `OPENID_AUTO_BIND_GROUPS=["旧群号"]` 并重启。用一个成员账号在群里发普通文字。只接收 @ 的群用成员菜单 @ 官方 Bot 后发文字。两端匹配到同一次发言时会静默关联群和该成员。
2. 用 `/openid status` 核对个人和群关联。如果没有自动关联，继续用 [手动群核验和个人绑定](deployment.md#openid-与旧绑定迁移)。个人场景是在目标官方会话取得个人绑定标识，用原 QQ 私聊 OneBot 发 `/openid bind <个人绑定标识>`，再回原官方会话发 `/openid confirm <核验码>`。
3. 新核验群默认由官方 Bot 处理业务。需要调整已有群路由时，在当前应用的超管好友私聊发 `/openid route <旧群号> qq` 或 `/openid route <旧群号> onebot`。先用试点结果确认历史可查且回复只有一份，再扩展试点群名单，或用 `OPENID_AUTO_BIND_ALL=true` 为所有双 Bot 群启用。

正式邀请其他群之前先验证试点。配置官方数字 QQ 后，OneBot 识别到官方端在群即会按路由让出群业务，历史数据仍需等群核验后接续。OneBot 保留旧身份绑定能力，并在只有 OneBot 的群继续回复。官方 Bot 被移出已关联群时，OneBot 可以接手，官方 Bot 重新入群后恢复官方优先。

### 旧 Bot 已停用

1. 已配置 [QQ 邮箱发信](deployment.md#openid-与旧绑定迁移) 时，本人向官方 Bot 好友私聊发 `/openid email <旧QQ号>`，把邮件中的 `/openid confirm <六位验证码>` 发回该私聊。也可在目标会话发 `/openid recover <旧QQ号>`。运营人员核验原 QQ 后在超管好友私聊发 `/openid issue <申请号> <已核验的旧QQ号>`，将确认命令交给该旧 QQ。申请人回原会话提交。
2. 群主或管理员在原群向官方 Bot 发 `/openid group-request <旧群号>`。运营人员核对原群资料和当次申请，再在当前官方应用的超管好友私聊发 `/openid group-approve <申请号> <旧群号>`。
3. 好友和群身份需要共用绑定时，在目标群发 `/openid` 取得**个人绑定标识**，再在官方好友私聊发 `/openid link <群内个人绑定标识>`。按回复在原群发送 `/openid link-confirm <码>`。

## 5. 验收与回退

按升级前选定的群和成员对照数据。启用主动推送的群，在实际有提醒事件时核对一份消息；群消息权限与会话连接问题可从对应插件的投递回执排查。命令前缀沿用 `COMMAND_START`，只接收 @ 消息时先 @ 官方 Bot。

| 项目 | 核对方法 |
| --- | --- |
| 身份与群路由 | `/openid status` 显示旧关联及选定的业务端。两端的 `/openid uuid` 显示同一活动用户 UUID、群 UUID。 |
| LXNS | 官方好友私聊用 `/acc.list` 核对旧账号和默认账号。群内需要查同一账号时确认群、好友身份已关联。 |
| 会战 | 用 `状态`、`当前战报`、`预约表` 对照期次、出刀和现场登记。验证原监控账号与采集状态。 |
| 竞技场和日程 | 用 `/竞技场订阅状态` 核对订阅、选项和目标，用 `/日程提醒状态` 核对订阅时间。在下一次符合条件的提醒核对送达端。 |
| 权限和消息 | 用已有管理员和普通成员分别验证权限。按群消息接收范围发送一条查歌命令，确认群路由选定的 Bot 只回一条。 |

需要回退时，先停掉新版写入端并另存升级后的数据。恢复到独立目录或空库，保留新旧两套用于对账。已经写入的纯 OpenID 数据可能无法降级为旧 QQ 记录。

1. 在独立恢复目录用同一批备份还原数据和配置。默认运行目录可按下面的例子解包。再恢复密钥和其他外部挂载，核对恢复环境的挂载和数据库连接均指向恢复副本。

   ```bash
   restore_dir="$HOME/dreamrain-restore/$stamp"
   mkdir -p "$restore_dir/runtime/data" "$restore_dir/runtime/logs"
   cp -p -- "$backup_dir/.env.prod" "$backup_dir/docker-compose.yml" "$restore_dir/"
   tar -xzf "$backup_dir/runtime-data.tar.gz" -C "$restore_dir/runtime/data"
   cd "$restore_dir"
   old_project=$(cat "$backup_dir/compose-project.txt")
   restore_compose=(docker compose -p "$old_project" --env-file .env.prod -f docker-compose.yml)
   ```

   如果原部署用了多个 Compose 文件，请补上它们的 `-f` 参数。在同一 Docker 引擎正式回退时沿用原项目名。需要让演练栈与原实例并存时使用独立 Docker 环境。

2. PostgreSQL 用原部署所用的角色和主版本在恢复环境建立空库。模板内置数据库的命令如下。SQLite 直接恢复文件并跳到下一步。

   ```bash
   "${restore_compose[@]}" up -d --no-build --pull never --wait postgres
   "${restore_compose[@]}" exec -T postgres sh -ec 'pg_restore --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$backup_dir/postgres.dump"
   ```

   SQLite 恢复同批的数据库与伴随文件到旧配置指定的目录。恢复前确认旧 `.env.prod` 指向恢复库。
3. 将恢复配置中的 `BOT_IMAGE` 设为保存的旧标签或已核验的旧 digest。需要跨机器恢复时，先 `docker image load -i "$backup_dir/old-image.tar"`，并配齐旧版渲染服务等依赖。用旧镜像执行检查并启动。

   ```bash
   "${restore_compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py check &&
   "${restore_compose[@]}" run --rm -T --pull never dreamrain-bot /app/.venv/bin/python scripts/orm.py current &&
   "${restore_compose[@]}" up -d --no-build --pull never dreamrain-bot
   ```

4. 核对旧 Bot 连接、旧战报、订阅和权限。迁移期间新增的登记或绑定留在单独保存的新版数据中，按对账结果处理。
