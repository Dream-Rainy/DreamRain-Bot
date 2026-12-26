# DreamRain-Bot

基于 [NoneBot2](https://github.com/nonebot/nonebot2) 的 QQ 机器人，支持 QQ 官方 Bot 与 [OneBot V11](https://github.com/nonebot/nonebot-adapter-onebot) 单独运行或并行接入。提供舞萌 DX、CHUNITHM 查歌查分，公主连结公会战、竞技场，以及多种群聊娱乐功能。

[身份绑定与旧数据迁移](#身份绑定与旧数据迁移) · [常用命令](#常用命令示例) · [快速开始](#快速开始)

## 功能

### 音游查分（chiffon_bot）

- **舞萌 DX** — Best 50 / 歌曲详情 / 拍照曲绘查歌 / 最近成绩 / 定数查分 / 版本别名
- **CHUNITHM** — Best 50 / 歌曲详情 / 搭档进度
- **通用街机曲库** — 通过 arcade-songs 按游戏、曲名或曲师查询
- **LXNS OAuth 绑定** — 通过 LXNS 平台绑定玩家账号
- **自然语言查歌** — 用曲名查询歌曲详情或收录的游戏，按候选查看对应曲目

### 公主连结 Re:Dive

- **公会战** — 出刀监控、状态图、战报、预约、挂树、到王和自动下树提醒。关联旧群后可接续本群历史记录。
- **竞技场** — 实时排名查询和订阅。关注同一次排名变化的成员在同群收到一条合并提醒。

### 权限管理（permission_admin）

- 按群控制插件启用/禁用
- 远程管理（跨群设置）
- SUPERUSER 全局控制

### 娱乐功能

| 插件 | 说明 | 来源 |
|------|------|------|
| 随机吃啥 | 今日伙食选择困难症终结者 | [whateat-pic](https://github.com/Cvandia/nonebot-plugin-whateat-pic) |
| B站解析 | 分享 Bilibili 链接自动解析 | [analysis-bilibili](https://github.com/mengshouer/nonebot_plugin_analysis_bilibili) |
| 表情包生成 | nonebot-plugin-memes | [plugin-memes](https://github.com/MemeCrafters/nonebot-plugin-memes) |
| 词云 | 群聊词云统计 | [wordcloud](https://github.com/he0119/nonebot-plugin-wordcloud) |
| 猜歌 | 舞萌猜曲小游戏 | [guess-song](https://github.com/apshuang/nonebot-plugin-guess-song) |
| 抽签 / 塔罗 | 运势占卜 | [fortune](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune) · [tarot](https://github.com/MinatoAquaCrews/nonebot_plugin_tarot)（改） |
| 状态图 | 服务器状态图生成 | [picstatus](https://github.com/lgc-NB2Dev/nonebot-plugin-picstatus)（改） |
| 公主连接 | 公会战 / 竞技场排名与本群作业 / 角色猜谜 / Wiki 资料查询 | [pcrjjc](https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc)（改） · [priconne](THIRD_PARTY_NOTICES.md#priconne)（改） · [kanna_note](https://github.com/SonderXiaoming/kanna_note)（改） |
| GitHub 卡片 | 检测 GitHub 链接自动发送仓库信息 | [githubcard](https://github.com/ElainaFanBoy/nonebot_plugin_githubcard)（改） |
| Wordle | 猜词游戏 | [wordle](https://github.com/noneplugin/nonebot-plugin-wordle) |

> 标注 **（改）** 的为基于社区插件修改，已合入本仓库源码。其余为 pip 依赖，开箱即用。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [部署与配置](docs/deployment.md) | QQ 官方 Bot 与 OneBot 接入、Docker 部署、数据库迁移、Playwright 和环境变量 |
| [从 OneBot 迁移到 QQ 官方 Bot](docs/qq-official-migration.md) | 现有实例的备份、升级、身份关联、切换与回退 |
| [歌曲别名与审核](docs/aliases.md) | 别名提交、网页编辑器、管理员命令、作品关联与旧数据迁移 |
| [通用管理后台](docs/management-web.md) | 临时管理入口、别名审批、公会战报表、群权限与独立中继部署 |
| [查歌与搜索配置](docs/song-search.md) | 查询与选曲规则、embedding、reranker 和搜索维护 |

## 身份绑定与旧数据迁移

已有 OneBot 实例请先按 [迁移指南](docs/qq-official-migration.md) 完成备份和数据库升级，再按下方命令关联账号与群。

在官方 Bot 发 `/openid` 可查看当前 OpenID 和绑定标识，用 `/openid status` 核对关联状态。两端均可用 `/openid uuid` 查看内部用户 UUID，群内也会显示群 UUID。核验后的旧 QQ 号和官方 OpenID 共用用户 UUID，旧群号与 `group_openid` 共用群 UUID。

### 双 Bot 静默绑定

双 Bot 接入同一实例时，配置 `OPENID_OFFICIAL_UINS` 并设置 `OPENID_AUTO_BIND_ALL=true`，可为所有双 Bot 群启用静默绑定。两端收到并唯一匹配同一条成员发言后，自动关联群号和发言人的身份。开启「接收全部消息」的群可以发一句普通文字。只接收 @ 的群需从成员菜单 @ 官方 Bot，再输入文字。

### 手动绑定与认领

| 场景 | 操作 |
| --- | --- |
| 手动关联旧 QQ | 在目标官方会话发 `/openid` 取得个人绑定标识。用旧 QQ 私聊 OneBot 发 `/openid bind <个人绑定标识>`，再回原官方会话发送收到的 `/openid confirm <核验码>`。 |
| 旧 Bot 已停用 | 如果部署方已配置发信，在官方 Bot 好友私聊发 `/openid email <旧QQ号>`，再把 QQ 邮箱收到的 `/openid confirm <六位验证码>` 发回同一私聊。也可用 `/openid recover <旧QQ号>` 申请人工核验。 |
| 手动关联旧群号 | 群主或管理员在目标群向官方 Bot 发 `/openid group-request <旧群号>`。运营人员核对原群后，由该应用的超管在官方好友私聊发 `/openid group-approve <申请号> <旧群号>`。 |
| 绑定 LXNS 账号 | 在官方 Bot 好友私聊发 `/acc.bind` 开始 OAuth 授权，或发送 `/acc.bind <舞萌好友码>`。用 `/acc.list` 核对账号。需要在群里共享同一账号时，在群发 `/openid` 取得个人绑定标识，私聊官方 Bot 发 `/openid link <群内个人绑定标识>`，然后回群发送收到的 `/openid link-confirm <码>`。 |

关联旧群后，已导入的竞技场群订阅可按群路由继续投递。官方 Bot 仍会显示尚未关联成员的游戏昵称，真正的 @ 需要本群成员 OpenID 且该订阅已开启 @。完整步骤和冲突处理见 [OpenID 与旧绑定迁移](docs/deployment.md#openid-与旧绑定迁移)。

## 常用命令示例

示例配置支持斜杠和空前缀，以及点号和空格分隔符。全量群可直接发 `mai song 181`，仅接收 @ 的群需先从成员菜单 @ 官方 Bot。官方好友私聊也支持查歌。

- **全局帮助** — `/help` 或 `帮助`（QQ 官方 Bot 支持点击指令直接执行或预填；直接发送父指令如 `/mai`、`/chuni`、`/acc`、`/arcade`、`/tour`、`/web`、`/perm`、`/admin` 即可打开对应帮助）
- **音游帮助** — `/arcade.help`、`/arcade.list`、`/mai.help`、`/chuni.help`
- **舞萌和中二** — `/mai.song テオ`、`/mai.pic`（附图或引用已解析的图片）、`/mai.b50`、`/chuni song 1`
- **街机曲库** — `/arcade.song sdvx FLOWER`、`/arcade.games FLOWER`、`/arcade.artist sdvx xi`
- **自然语言查歌** — 发送 `セツナトリップ是什么歌`。官方应用已开通自定义键盘并启用互动时，点歌曲按钮可直接查看曲目。备用选曲方式见 [查歌和官方 QQ 连接](docs/deployment.md#查歌和官方-qq-连接)。
- **账号系统** — `/acc help`、`/acc.bind`、`/acc.list`
- **会战** — `状态`、`今日刀表`、`剩余补偿`、`预约表`、`/当前战报`、`/会战复盘`。群管理员可用 `开启本期登记`，会战成员可用 `/登记会战成员 <游戏ID>`。
- **竞技场排名** — `/竞技场绑定 <13位游戏UID>` 订阅播报，可用 `/竞技场查询 <13位游戏UID>`、`竞技场查询 @成员` 和 `/竞技场订阅状态`。
- **本群竞技场作业** — 附图或引用对战履历详情后发「记一下」。用 `bjjc 五人防守阵容` 或附图查本群录入的进攻胜利战报。
- **一级上线提醒** — 超管好友私聊发 `pcrjjc上线时段 10:00-11:00` 可调整当天的全局时段，北京时间零点恢复 14:00–15:00。
- **日程提醒** — 群主或管理员可发 `/日程提醒设置 18:42`。官方端需要群允许主动消息。
- **今天吃什么** — `/今天吃什么` 返回一道菜的名称和图片。
- 上一届音游赛事已结束。`/event.help` 可查看暂停说明，历届队伍与成绩保留。
- 管理命令：`/admin.update`、`/admin.clean`、`/admin.search pending`（SUPERUSER）
- 权限管理：`/perm`
- 公主连结：`/猜头像`
- 今日运势：`/今日运势`
- 塔罗占卜：`/占卜`
- 猜单词：`/猜单词`
- B 站解析：直接发送 B 站视频链接（如 `https://www.bilibili.com/video/BV1xx411c7mD`）
- GitHub 卡片：直接发送 GitHub 仓库链接（如 `https://github.com/Dream-Rainy/DreamRain-Bot`）

## 快速开始

### 前置依赖

- 本地开发：Python >= 3.12 和 [uv](https://docs.astral.sh/uv/)。
- 完整部署：[Docker](https://docs.docker.com/desktop/) + Docker Compose。

### 本地调试（无需 QQ / NapCat）

先复制 [.env.example](.env.example) 为 `.env` 并填写配置。数据库、渲染服务等配置见[部署与配置](docs/deployment.md)。

```powershell
# 安装依赖前初始化子模块
git submodule update --init --recursive
uv sync

# 启动 bot
uv run bot.py
```

另开一个终端启动 OneBot V11 Web Debugger：

```powershell
cd src/submodule/onebot-v11-web-debugger
uv run onebot-v11-web-debugger --connect ws://127.0.0.1:8080/onebot/v11/ws --self-id 10000
```

打开 `http://127.0.0.1:8088/`，在页面里发送调试消息：

```
/mai.b50
/mai.song テオ
/mai.pic
/chuni.song 1
/acc help
/admin.update
```

Web Debugger 通过真实 OneBot V11 反向 WebSocket 接入，因此 SAA、uniseg、回复段、图片段和 OneBot V11 事件类型都会走正常适配路径。若配置了 `ONEBOT_ACCESS_TOKEN`，启动 debugger 时追加 `--access-token <token>`；若 bot 在 Docker 中运行且需要读取上传图片，追加 `--public-base-url http://host.docker.internal:8088`。

控制台调试仍可作为备用的纯文本入口：

```powershell
$env:ENABLE_CONSOLE_DEBUG = "1"
uv run bot.py
```

等待 `Running NoneBot...` 后直接在终端输入命令。

### Docker 部署

复制 [.env.example](.env.example) 为 `.env.prod`，填写配置，并参考[完整部署步骤](docs/deployment.md#完整部署docker-compose)准备账号加密密钥、Compose 配置和数据库。

| 接入方式 | 配置 |
| --- | --- |
| QQ 官方 Bot | `BOT_ADAPTERS=["qq"]`，在 `QQ_BOTS` 中填写应用的 AppID、AppSecret 和接入方式 |
| OneBot V11 | `BOT_ADAPTERS=["onebot.v11"]`，用 NapCat 等 OneBot 客户端连接反向 WebSocket |
| 双 Bot | `BOT_ADAPTERS=["onebot.v11","qq"]`，两端连接同一实例并共用身份、群绑定和投递库 |

双 Bot 群由选定端处理业务，新核验的群默认使用官方 Bot。对于首选官方端的已关联群，官方 Bot 离群后由 OneBot 接手回复和推送，重新入群后切回官方端。应用配置、WebSocket、Webhook 和订阅方式见 [双协议部署](docs/deployment.md#qq-官方-bot-与-onebot-双协议试点)。

更新镜像或插件时，先准备新版镜像、停止旧 Bot 并备份，再执行迁移和检查，成功后启动。具体命令见 [生产环境数据库迁移](docs/deployment.md#生产环境数据库迁移)。

### 渲染字体

会战报表、舞萌 B50／最近成绩图、舞萌曲卡和中二曲卡优先使用 MiSans Regular。下载小米的 MiSans 字体包，将其中的 `MiSans/ttf/MiSans-Regular.ttf` 放入宿主机的 `./runtime/fonts/misans/`，并在同一目录保存许可文件 `MiSans-LICENSE.pdf`。 [小米 MiSans 下载](https://hyperos.mi.com/font/download) · [字体许可](https://hyperos.mi.com/font-download/MiSans%E5%AD%97%E4%BD%93%E7%9F%A5%E8%AF%86%E4%BA%A7%E6%9D%83%E8%AE%B8%E5%8F%AF%E5%8D%8F%E8%AE%AE.pdf)

在 Compose 中将这个目录只读挂载到以下位置，并重建 Bot 和 Playwright 容器。路径以 Compose 文件所在目录为基准。

| 服务 | `volumes` 条目 |
| --- | --- |
| Bot（会战报表） | `./runtime/fonts/misans:/app/src/plugins/priconne/fonts/misans:ro` |
| Bot 和 Playwright（Chiffon HTML） | `./runtime/fonts/misans:/app/src/plugins/chiffon_bot/shared/render_templates/fonts/misans:ro` |

直接运行 Bot 时，可将同一字体放在源码的 `src/plugins/priconne/fonts/misans/` 和 `src/plugins/chiffon_bot/shared/render_templates/fonts/misans/`。远端 Playwright 需要能读取 HTML 中相同的文件 URI。MiSans 文件由部署方下载，缺文件或缺字时沿用现有字体回退。

Bot 和 Playwright 镜像内置下列 OFL 1.1 字体。无 MiSans 时，Chiffon 按模板使用思源黑体、Inter、Noto Sans JP 和源泉圆体回退。Wordle 使用 Inter Bold。

Chiffon 的回退字体位于 `src/plugins/chiffon_bot/shared/render_templates/fonts/`，容器内对应 `/app/src/plugins/chiffon_bot/shared/render_templates/fonts/`。

| 文件 | 来源 |
| --- | --- |
| `SourceHanSansCN-VF.ttf`、`思源黑体CN-Bold.otf` | [Adobe 思源黑体](https://github.com/adobe-fonts/source-han-sans) |
| `Inter-VariableFont_opsz,wght.ttf` | [Inter](https://rsms.me/inter/) |
| `NotoSansJP-VariableFont_wght.ttf` | [Google Fonts Noto Sans JP](https://fonts.google.com/specimen/Noto+Sans+JP) |
| `GenSenRounded2-ttc/GenSenRounded2-TW-{EL,L,R,M,B,H}.ttf` | [ButTaiwan 源泉圆体](https://github.com/ButTaiwan/gensen-font) |

## 配置

本地使用 `.env`，生产环境使用 `.env.prod`。QQ 应用、OneBot、管理员、数据库和 LXNS 的配置参见 [.env.example](.env.example) 与 [配置参考](docs/deployment.md#配置)。可选的搜索模型参见 [搜索配置](docs/song-search.md)。

## 项目结构

```
src/plugins/
├── chiffon_bot/          # 音游查分（主插件）
│   ├── app/commands/     #   NoneBot 命令处理器
│   ├── domains/          #   领域逻辑（maimai / chunithm）
│   ├── infra/            #   基础设施（数据库 / HTTP）
│   ├── integrations/     #   外部集成（LXNS API）
│   └── shared/           #   公共工具（BotResponse 等）
├── platform_adapter/     # 跨平台适配层
├── permission_admin/     # 权限管理
├── priconne/             # 公主连接 Re:Dive
└── ...                   # 娱乐插件
```

## 架构特点

- **跨协议消息与身份** — 通过 SAA（send-anything-anywhere）和 `platform_adapter` 统一消息发送，用内部 UUID 关联各协议的用户和群
- **领域驱动分层** — `chiffon_bot` 采用 command → domain → infra 三层架构，业务逻辑返回 `BotResponse`，与消息平台解耦
- **Tortoise ORM** — 异步 ORM，支持 PostgreSQL / SQLite 切换
- **Playwright 渲染** — 复杂数据展示渲染为图片（排行榜、B50 等）
- **Docker 容器化** — 完整 Docker Compose 编排，一键部署

## 开发

```powershell
# 安装开发依赖
uv sync --group dev

# 运行测试
uv run pytest tests/unit tests/integration tests/nonebot

# 代码变更后重启开发栈
docker compose -f docker-compose-dev.yml restart dreamrain-bot
```

本地也可以将全量测试拆成两路并行运行。

```powershell
uv run python scripts/pytest_parallel.py
```

一路运行 `tests/unit` 和 `tests/integration`，另一路运行 `tests/nonebot`。两路使用当前 Git 工作树的独立临时副本和测试数据库，各自输出结果。任一路测试失败时，命令返回非零退出码。

GitHub Actions 的 `Test` 默认并行。手动运行时，可将 `pytest_mode` 选为 `serial`，用单进程执行全量测试。

## 许可

本项目原创代码以 MIT License 开源，详见 [LICENSE](LICENSE)。

本仓库包含或改造了部分第三方插件、子模块和资源；这些内容仍遵循其各自的原始许可证，而不一定适用本项目的 MIT License。完整来源、路径与许可证说明请参见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和 [REUSE.toml](REUSE.toml)。

需要特别注意的第三方内容包括：

- `src/plugins/nonebot_plugin_pcrjjc/`：AGPL-3.0
- `src/submodule/autopcr/` 采用 CC-BY-NC-SA-4.0，由主仓固定独立 AutoPCR 服务的源码版本。Bot 镜像中的日常插件通过 HTTP 调用该服务。 [部署说明](docs/deployment.md#会战账号与-autopcr-升级)
- `src/plugins/priconne/` 含来自 KCR 一代、HoshinoBot 和 LandosolRoster 的 GPLv3 上游代码。当前的本群竞技场作业与合刀计算器由本项目独立实现。[来源和致谢](THIRD_PARTY_NOTICES.md#priconne)

如果你计划分发本项目、发布 Docker 镜像，或部署为公开网络服务，请先核对上述第三方许可证义务，尤其是 GPL / AGPL 相关条款。
