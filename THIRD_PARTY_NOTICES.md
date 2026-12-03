# Third Party Notices

This file records third-party code and assets that are included in this
repository. It is a best-effort engineering notice, not legal advice. The
project's root `LICENSE` applies to DreamRain-Bot code unless a file, directory,
submodule, or notice below states otherwise.

For Python package dependencies installed from package indexes, see
`pyproject.toml` and `uv.lock`. The image ships the dependency license report,
the Python source list and the Debian source list described below.

## Source for published Bot images

The release workflow records the source repository and build revision in the
`org.opencontainers.image.source` and `org.opencontainers.image.revision` OCI
labels. The matching source is the tree at that revision, including the
submodule revisions recorded there. The Bot image carries this notice in
`/usr/share/doc/dreamrain-bot/` and the bundled plugin license texts in
`/app/src/` alongside the plugin source. Additional license texts for installed
dependencies are in `/usr/share/doc/dreamrain-bot/licenses/`.

Bot users can use `竞技场帮助` to obtain the corresponding source link for
the running image. The link uses the repository and revision passed to the image
build. [Deployment](docs/deployment.md#竞技场源码)

## Included Third-Party Code

### nonebot_plugin_fortune

- Path: `src/plugins/nonebot_plugin_fortune/`
- Source: [MinatoAquaCrews/nonebot_plugin_fortune at `136a6db`](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/tree/136a6db97bd8c778811fdb2f60d07b6b95f3e70e)
- Package metadata: <https://pypi.org/project/nonebot-plugin-fortune/>
- Author: KafCoppelia
- Bundled MIT license with the 2022 KafCoppelia copyright notice.
  [Local license](src/plugins/nonebot_plugin_fortune/LICENSE) · [Upstream license at `136a6db`](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/blob/136a6db97bd8c778811fdb2f60d07b6b95f3e70e/LICENSE)
- Local changes: the commands use dual-protocol group routing and UUID-based
  records. Rendering uses the bundled [Source Han Sans CN](src/plugins/chiffon_bot/shared/render_templates/fonts/SourceHanSans-LICENSE.txt)
  for the title and body when the operator has not supplied a custom font.
- Runtime resources: the plugin downloads the upstream [copywriting](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/blob/136a6db97bd8c778811fdb2f60d07b6b95f3e70e/nonebot_plugin_fortune/resource/fortune/copywriting.json)
  and [specific rules](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/blob/136a6db97bd8c778811fdb2f60d07b6b95f3e70e/nonebot_plugin_fortune/resource/specific_rules.json)
  from the upstream branch at startup. The links identify the reviewed
  revisions of those files. The operator supplies theme backgrounds and any
  optional custom fonts.

### nonebot_plugin_tarot

- Path: `src/plugins/nonebot_plugin_tarot/`
- Source: <https://github.com/MinatoAquaCrews/nonebot_plugin_tarot>
- Package metadata: <https://pypi.org/project/nonebot_plugin_tarot/>
- Author: KafCoppelia
- The upstream [MIT license](https://github.com/MinatoAquaCrews/nonebot_plugin_tarot/blob/5b8638f0e/LICENSE) is bundled as [LICENSE](src/plugins/nonebot_plugin_tarot/LICENSE).
- Local changes: included as local plugin code with project-specific changes.
- The bundled `tarot.json` matches the [direct upstream copy](https://github.com/MinatoAquaCrews/nonebot_plugin_tarot/blob/5b8638f0e/nonebot_plugin_tarot/tarot.json).
  The upstream README [credits its interpretation references](https://github.com/MinatoAquaCrews/nonebot_plugin_tarot/blob/5b8638f0e/README.md#L86).

### nonebot_plugin_githubcard

- Path: `src/plugins/nonebot_plugin_githubcard/`
- Source: <https://github.com/ElainaFanBoy/nonebot_plugin_githubcard>
- Package metadata: <https://pypi.org/project/nonebot-plugin-githubcard/>
- Author: Nanako
- Bundled MIT license with the 2023 Nanako copyright notice.
  [Local license](src/plugins/nonebot_plugin_githubcard/LICENSE) · [Upstream license at `f67f436`](https://github.com/ElainaFanBoy/nonebot_plugin_githubcard/blob/f67f436c3f84fb541f8f751476ae9f984054f083/LICENSE)
- Local changes: included as local plugin code with project-specific changes.

### nonebot_plugin_picstatus

- Path: `src/plugins/nonebot_plugin_picstatus/`
- Source: <https://github.com/lgc-NB2Dev/nonebot-plugin-picstatus>
- Package metadata: <https://pypi.org/project/nonebot-plugin-picstatus/>
- Author: student_2333
- Bundled MIT license with the 2022 LgCookie copyright notice.
  [Local license](src/plugins/nonebot_plugin_picstatus/LICENSE) · [Upstream license at `0112714`](https://github.com/lgc-NB2Dev/nonebot-plugin-picstatus/blob/0112714ae5f128007e7a17f692e17083a67bed37/LICENSE)
- Local changes: included as local plugin code with project-specific changes.
  The local provider is the default for status backgrounds.
- DreamRain generates `res/assets/default_avatar.webp` and
  `res/assets/default_bg.webp` from geometric shapes and a color gradient
  using [the asset generator](tools/generate_picstatus_assets.py). Both files
  are distributed under the project's [MIT license](LICENSE),
  copyright (c) 2026 DreamRain.

### nonebot_plugin_wordle

- Path: `src/plugins/nonebot_plugin_wordle/`
- Source: <https://github.com/noneplugin/nonebot-plugin-wordle>
- Package metadata: <https://pypi.org/project/nonebot-plugin-wordle/>
- Copyright holder: noneplugin/nonebot-plugin-wordle contributors
- Bundled MIT license with the 2022 MeetWq copyright notice.
  [Local license](src/plugins/nonebot_plugin_wordle/LICENSE) · [Upstream license at `d6d7349`](https://github.com/noneplugin/nonebot-plugin-wordle/blob/d6d73494c943c519e28344bad5e929f07502fb2f/LICENSE)
- Local changes: included as local plugin code.

### kanna_note

- Path: `src/plugins/kanna_note/`
- Source: <https://github.com/SonderXiaoming/kanna_note>
- Copyright holder: SonderXiaoming/kanna_note contributors
- License: Apache-2.0
- License text: `src/plugins/kanna_note/LICENSE.txt`
- Local changes: migrated and adapted for NoneBot, SQLAlchemy-based external
  sqlite access, and project storage/runtime conventions.

### nonebot_plugin_pcrjjc

- Local path `src/plugins/nonebot_plugin_pcrjjc/`.
- Upstream credit goes to reine-ishyanami and the upstream contributors. The
  verified comparison is release `0.8.1` at `15dedd6`, which matches four
  source files in the initial local import. [Upstream source](https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc/tree/15dedd6e255ab99d3deaf1fa075b3519921b42a4) · [Upstream author metadata](https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc/blob/15dedd6e255ab99d3deaf1fa075b3519921b42a4/pyproject.toml)
- The bundled text is the [GNU Affero General Public License version 3](src/plugins/nonebot_plugin_pcrjjc/LICENSE).
  The upstream package metadata specifies `AGPL-3` and leaves the
  `only`/`or-later` distinction unspecified.
- DreamRain-Bot imported and adapted the plugin on 2026-05-23. On 2026-11-28
  it added QQ Official Bot support, UUID-based subscription ownership, database
  query jobs, and routed rank notifications. On 2026-11-30 it added encrypted
  login credential reuse and private verification reminders for superusers.
  [Initial import](https://github.com/Dream-Rainy/DreamRain-Bot/commit/59e9521) · [Dual-protocol adaptation](https://github.com/Dream-Rainy/DreamRain-Bot/commit/40a7270) · [Credential reuse](https://github.com/Dream-Rainy/DreamRain-Bot/commit/a201e1c)

### priconne

The paths below are relative to `src/plugins/priconne/`. The listed upstream
revisions were used to verify the provenance of the ported code.
The bundled [GNU General Public License version 3](src/plugins/priconne/LICENSE.GPL-3.0)
applies to the upstream-derived files listed in the three GPLv3 rows.

| Local files | Upstream reference and attribution | License or permission status |
| --- | --- | --- |
| `clanbattle/__init__.py`, `clanbattle/base.py`, `clanbattle/bigfun.py`, `clanbattle/kpi.py`, `clanbattle/model.py`, `clanbattle/sql.py`, `login.py`, `pcrclient.py`, `bsgamesdk.py`, `playerpref.py`, `rsacr.py`, `safeservice.py`, `util/text2img.py`, `util/tools.py` | SonderXiaoming and KCR contributors. [KCR v1, `6fd3bc5`](https://github.com/SonderXiaoming/kanna_connection_redive/tree/6fd3bc51e6f1fb2a400088a687c92917fcfd2695) | Retained and adapted battle, login, client, and utility code. [GNU GPLv3](https://github.com/SonderXiaoming/kanna_connection_redive/blob/6fd3bc51e6f1fb2a400088a687c92917fcfd2695/LICENSE) |
| `cherugo.py`, `compat/aiorequests.py`, `chara.py`, `pcr_data_updater.py` | HoshinoBot developers and contributors to the Ice9Coffee fork. [HoshinoBot, `781a902`](https://github.com/Ice9Coffee/HoshinoBot/tree/781a902a4d701162d87456bebb7254a8803a4e31) | Adapted Cheru language, HTTP utility, and character handling code. [GNU GPLv3](https://github.com/Ice9Coffee/HoshinoBot/blob/781a902a4d701162d87456bebb7254a8803a4e31/LICENSE) |
| `_pcr_data.py` | Ice9Coffee and LandosolRoster contributors. [LandosolRoster, `6ac64ad`](https://github.com/Ice9Coffee/LandosolRoster/tree/6ac64addc8626ed48ab210fe8743f0e22a2483f2) | Upstream character names and aliases. [GNU GPLv3](https://github.com/Ice9Coffee/LandosolRoster/blob/6ac64addc8626ed48ab210fe8743f0e22a2483f2/LICENSE) |

The current [arena homework module](src/plugins/priconne/arena/README.md) is
a DreamRain-Bot implementation of group-scoped screenshot recording and
lookup. Its command, follow-up, and portrait indexing code for this release
uses the existing group homework database and runtime portrait cache.

The current [clan battle calculator](src/plugins/priconne/clanbattle/calculator.py)
is an independent implementation. It uses the compensation formula and the
command behavior documented by ellye in the
[calculator reference](https://github.com/watermellye/pcr_calculator_plus/blob/dbc9995fe5ad6049e4908fd64573a12c64cacaec/README.md).

DreamRain-Bot contributors made the following local adaptations to the
GPLv3-derived files.

- On 2026-05-23 the initial port integrated the battle, game client, language,
  and character helpers into the local NoneBot plugin. [Initial import](https://github.com/Dream-Rainy/DreamRain-Bot/commit/59e9521)
- On 2026-05-30 character data handling and client utilities gained local
  storage paths and runtime data overrides. [Storage adaptation](https://github.com/Dream-Rainy/DreamRain-Bot/commit/9267c50)
- On 2026-11-28 the battle and Cheru commands gained dual-protocol routing, and
  the battle storage and game account paths gained UUID-based ownership. The
  command entry also gained next-round reservations and updated status
  reporting. [Dual-protocol adaptation](https://github.com/Dream-Rainy/DreamRain-Bot/commit/40a7270) · [Battle command changes](https://github.com/Dream-Rainy/DreamRain-Bot/commit/2633f58)
- On 2026-11-30 the login and battle command paths gained clearer manual
  verification and pending-task messages. [Verification changes](https://github.com/Dream-Rainy/DreamRain-Bot/commit/22cf3d2)

Thanks to SonderXiaoming, the KCR contributors, the HoshinoBot developers, and
the LandosolRoster contributors for their code and data.
Earlier revisions of the arena feature included the port by ellye
(watermellye), based on the original 可可萝·Android bot by 0皆无0 and
refactored by IceCoffee. [Arena upstream credits](https://github.com/watermellye/arena/blob/b1e1ceafec5d0b8558c1a4b1549f51879ab018f0/README.md#L50)

Earlier revisions included character-guessing ports based on
GWYOG-Hoshino-plugins, with credit to GWYOG and Ice9Coffee.

### autopcr

- Path: `src/submodule/autopcr/`
- Source: <https://github.com/cc004/autopcr>
- Local form: git submodule at commit `c975851ec196bd9016f3c3958e178f939eb2b232`
- License: CC-BY-NC-SA-4.0
- License text: `src/submodule/autopcr/LICENSE`
- Notes: this license includes NonCommercial and ShareAlike terms. It is not
  covered by the root MIT license.

The submodule pins the source version for a separately deployed AutoPCR service.
The Bot image ships the HTTP client plugin. Deploy the service and its HTTP
bridge from the matching source checkout. [Deployment](docs/deployment.md#会战账号与-autopcr-升级)

### Plugin adapters with local source

The modules under `src/plugin_adapters/upstream/` adapt the pinned releases
below for QQ Official Bot and OneBot. The package paths also include the
matching installed wheels for upstream modules and resources. See `uv.lock`
for the distribution hashes.

| Local source under `src/plugin_adapters/upstream/` | Upstream and release | License and notice |
| --- | --- | --- |
| `nonebot_plugin_analysis_bilibili/` | [mengshouer/nonebot_plugin_analysis_bilibili](https://github.com/mengshouer/nonebot_plugin_analysis_bilibili) · [2.8.0 source archive](https://files.pythonhosted.org/packages/43/7b/99e63a251aa4c9ae03abc422ecb62470355e2c2dbd94f9d8793b70e37268/nonebot_plugin_analysis_bilibili-2.8.0.tar.gz) | [MIT terms and upstream attribution](LICENSES/packages/nonebot-plugin-analysis-bilibili.txt) from the 2.8.0 release metadata. |
| `nonebot_plugin_guess_song/` | [apshuang/nonebot-plugin-guess-song](https://github.com/apshuang/nonebot-plugin-guess-song) · [1.4.1](https://pypi.org/project/nonebot-plugin-guess-song/1.4.1/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_guess_song/LICENSE) · Copyright (c) 2025 CainithmBot |
| `nonebot_plugin_memes/` | [MemeCrafters/nonebot-plugin-memes](https://github.com/MemeCrafters/nonebot-plugin-memes) · [0.8.1](https://pypi.org/project/nonebot-plugin-memes/0.8.1/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_memes/LICENSE) · Copyright (c) 2021 MeetWq |
| `nonebot_plugin_whateat_pic/` | [Cvandia/nonebot-plugin-whateat-pic](https://github.com/Cvandia/nonebot-plugin-whateat-pic) · [1.5.3](https://pypi.org/project/nonebot-plugin-whateat-pic/1.5.3/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_whateat_pic/LICENSE) · Copyright (c) 2022 divandia |
| `nonebot_plugin_wordcloud/` | [he0119/nonebot-plugin-wordcloud](https://github.com/he0119/nonebot-plugin-wordcloud) · [0.9.0](https://pypi.org/project/nonebot-plugin-wordcloud/0.9.0/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_wordcloud/LICENSE) · Copyright (c) 2022 hemengyang |

The Bilibili adaptation registers link and search handlers and uses the
upstream parser from the installed wheel. Its local entry point is covered by
the project's [MIT license](LICENSE).

The menu renderer uses the bundled Source Han Sans CN variable font and
generates its background at runtime. The Bot image build removes
`FZSJ-QINGCRJ.TTF` and `menu_bg.jpg` from the installed
`nonebot-plugin-whateat-pic` wheel before copying the environment into the
runtime image.

## Bundled Fonts

The following fonts are distributed under SIL Open Font License 1.1. Their
copyright and license texts ship in the shared render-font directory in both
the Bot and Playwright images. Versions are from the bundled font metadata.

| Font | Upstream and version | Local license |
| --- | --- | --- |
| Inter variable | [Inter](https://github.com/rsms/inter/tree/66647c0bb), 4.001 (git-66647c0bb) | [Inter-LICENSE.txt](src/plugins/chiffon_bot/shared/render_templates/fonts/Inter-LICENSE.txt) |
| Noto Sans JP variable | [Google Fonts Noto Sans JP](https://github.com/google/fonts/tree/main/ofl/notosansjp), 2.004-H2 | [NotoSansJP-LICENSE.txt](src/plugins/chiffon_bot/shared/render_templates/fonts/NotoSansJP-LICENSE.txt) |
| Source Han Sans CN variable and SC Bold | [Adobe Source Han Sans](https://github.com/adobe-fonts/source-han-sans), 2.005 and 2.004 | [SourceHanSans-LICENSE.txt](src/plugins/chiffon_bot/shared/render_templates/fonts/SourceHanSans-LICENSE.txt) |
| GenSenRounded2 | [ButTaiwan gensen-font](https://github.com/ButTaiwan/gensen-font/tree/d347d3fffcb45e08857052433a0b432ed4f7ace8), 2.100 | [SIL_Open_Font_License_1.1.txt](src/plugins/chiffon_bot/shared/render_templates/fonts/GenSenRounded2-ttc/SIL_Open_Font_License_1.1.txt) |

The GenSenRounded2 TW TTF files are derived from the bundled upstream TTC
files with [the cmap repair script](tools/repair_gensen_fonts.py). They retain
the GenSenRounded2 TW family name and the upstream OFL terms.

The Bot image also contains the following fonts from installed Python packages.

| Font and package | Attribution and source | License |
| --- | --- | --- |
| `SourceHanSans.otf` in `nonebot-plugin-wordcloud 0.9.0` | Source Han Sans CN 2.004, copyright 2014–2021 Adobe, with Reserved Font Name “Source”. [Adobe release 2.004R](https://github.com/adobe-fonts/source-han-sans/tree/2.004R) | [OFL-1.1](LICENSES/OFL-1.1.txt) |
| `DroidSansMono.ttf` in `wordcloud 1.9.6` | Droid Sans Mono 1.00, digitized data copyright 2007 Google Corporation. Identical to the [AOSP Android 4.4 font](https://android.googlesource.com/platform/frameworks/base/+/android-4.4_r1/data/fonts/DroidSansMono.ttf). | [Apache-2.0](LICENSES/Apache-2.0.txt) |
| Computer Modern TrueType fonts in `matplotlib 3.9.2` | BaKoMa-CM, copyright 1994–1995 Basil K. Malyshev. [Matplotlib's release notice](https://matplotlib.org/3.9.2/project/license.html#bakoma-fonts) | [BaKoMa license](LICENSES/LicenseRef-BaKoMa.txt) |
| Codicon in the `playwright 1.57.0` recorder and trace viewer | Microsoft Corporation and VS Code Codicons contributors. [Font shipped by Playwright 1.57.0](https://github.com/microsoft/playwright/blob/v1.57.0/packages/web/src/third_party/vscode/codicon.ttf) | [CC BY 4.0](LICENSES/CC-BY-4.0.txt) |

Debian's Noto CJK, Noto Color Emoji and WenQuanYi font packages retain their
license and attribution files under `/usr/share/doc/<package>/copyright`.
MiSans is supplied by the operator through the
[runtime mounts](README.md#渲染字体) under Xiaomi's license.

## Package Dependencies

The [NoneBot QQ adapter](https://github.com/nonebot/adapter-qq) is installed
from its [1.7.4 release](https://pypi.org/project/nonebot-adapter-qq/1.7.4/),
with its [upstream MIT text](LICENSES/packages/nonebot-adapter-qq.txt).
See the dependency manifests for the full installed set,
including the matching plugin wheels listed above. The Bot image ships the
generated report at `/usr/share/doc/dreamrain-bot/DEPENDENCY_LICENSES.json`.

The supplemental license texts below ship under
`/usr/share/doc/dreamrain-bot/licenses/packages/`.

| Release | Supplemental text | Provenance |
| --- | --- | --- |
| `fleep 1.0.1` | [MIT](LICENSES/packages/fleep.txt) | [Upstream at 994bc2c](https://github.com/floyernick/fleep/blob/994bc2c274482d80ab13d89d8f7343eb316d3e44/LICENSE) |
| `jieba 0.42.1` | [MIT](LICENSES/packages/jieba.txt) | [Upstream at 1e20c89](https://github.com/fxsjy/jieba/blob/1e20c89b66f56c9301b0feed211733ffaa1bd72a/LICENSE) |
| `nonebot-adapter-qq 1.7.4` | [MIT](LICENSES/packages/nonebot-adapter-qq.txt) | [Upstream at 11c0991](https://github.com/nonebot/adapter-qq/blob/11c099152f0c3aa68dffdf1eee103508ab866bca/LICENSE) |
| `nonebot-plugin-analysis-bilibili 2.8.0` | [MIT](LICENSES/packages/nonebot-plugin-analysis-bilibili.txt) | The release metadata credits mengshouer and declares MIT. The supplemental text reproduces the standard MIT terms and records the metadata attribution. |
| `nonebot-plugin-waiter 0.8.0` | [MIT](LICENSES/packages/nonebot-plugin-waiter.txt) | The release metadata credits RF-Tar-Railt and declares MIT. The supplemental text reproduces the standard MIT terms and records the metadata attribution. [Upstream at 17a0106](https://github.com/RF-Tar-Railt/nonebot-plugin-waiter/tree/17a0106b6208e85ef0fee88faf2f4dd94daa390a) |
| `nonebot2 2.5.0` | [MIT](LICENSES/packages/nonebot2.txt) | [Upstream at c0f9a49](https://github.com/nonebot/nonebot2/blob/c0f9a494bcd308c2ec530ba60c167f9145d21aec/LICENSE) |

The following entries identify exact source releases and supplement the
license details in that report.

| Locked dependency | License shipped in the Bot image | Matching source |
| --- | --- | --- |
| `aiocache 0.12.3` | BSD-3-Clause in the installed wheel | [0.12.3 source distribution](https://pypi.org/project/aiocache/0.12.3/#files) |
| `arcade-helper 0.1.0` | [MIT](src/submodule/arcade-helper/LICENSE) in the editable source checkout | [Pinned submodule](https://github.com/Dream-Rainy/arcade-helper/tree/bd925222d659d5b38b591f9bb7a7d707d5a0c2f8) |
| `bili-ticket-gt-python 0.3.2` | GNU AGPLv3 in the installed wheel. The locked `ort` and `ort-sys` bindings by pyke.io offer MIT or [Apache-2.0](LICENSES/Apache-2.0.txt). | [Locked source archive](https://files.pythonhosted.org/packages/cc/0a/fd85c2f1728070457864b89e0cd23addd9585c456e3c83c6909504ef8ec5/bili_ticket_gt_python-0.3.2.tar.gz) · [ort at 77e15fd](https://github.com/biliticket/ort/tree/77e15fdfc462c61dd81c900f2949595da297e06c) |
| `gtlv 0.1.3` | AGPL-3.0-only in the installed wheel. Its `Cargo.lock` pins the embedded `gtlv-core` library. | [Locked source archive](https://files.pythonhosted.org/packages/62/56/20e7128559290b9d9381749bdcb1c5129b809d942cd57c2854cb81e3df17/gtlv-0.1.3.tar.gz) · [gtlv-core at 32cebb1](https://github.com/cca2878/gtlv-core/tree/32cebb1bf5b11273ae8f66e5cfdd3b71b6cc9669) |
| `meme-generator 0.2.2` | [MIT](LICENSES/MIT.txt) · Copyright (c) 2021 MeetWq | [meme-generator-rs at 95c9d76](https://github.com/MemeCrafters/meme-generator-rs/tree/95c9d76c31b88bab640289be1d28597e09e41868) |
| `nonestorage 0.1.0` | MIT in the installed wheel | [0.1.0 source distribution](https://pypi.org/project/nonestorage/0.1.0/#files) |
| `psycopg` and `psycopg-binary 3.3.4` | LGPL-3.0-only in both wheels | [Psycopg release source](https://github.com/psycopg/psycopg/tree/3.3.4) · [Binary wheel build settings](https://github.com/psycopg/psycopg/blob/3.3.4/.github/workflows/build-and-cache-libpq.yml) · [libpq 18.0 source](https://www.postgresql.org/ftp/source/v18.0/) · [OpenSSL 3.5.4 source](https://github.com/openssl/openssl/tree/openssl-3.5.4) |
| `zhconv 1.4.3` | MIT for code. The wheel includes a separate `LICENSE.data` for the conversion data. | [Locked source archive](https://files.pythonhosted.org/packages/25/47/c8ae2d5d4025e253211ff3d8c163f457db1da94976cb582337a5ab76cb87/zhconv-1.4.3.tar.gz) |

The SILPA libraries declare LGPL-2.1-or-later in their package metadata and
LGPL-3.0-or-later in source headers. The upstream authors are Santhosh
Thottingal and the SILPA developers. Both license versions are available under
`/usr/share/common-licenses/`. The installed `soundex` wheel also includes
its upstream LGPLv3 text. Locked source archives:
[`inexactsearch 1.0.2`](https://files.pythonhosted.org/packages/45/23/0b398af4295da99c5ab69d7b0bff36a2cb68e260a65f64717c17f6a20035/inexactsearch-1.0.2.tar.gz),
[`silpa-common 0.3`](https://files.pythonhosted.org/packages/8d/55/452f5103cb7071d188a818d9e2f12c19c4c8a12124a28aaa212eb6716a4d/silpa_common-0.3.tar.gz),
and [`soundex 1.1.3`](https://files.pythonhosted.org/packages/f8/8f/37b9711595d007e82f70ae6f41b6ab6a1fda406a8321ccfc458fb5023b5f/soundex-1.1.3.tar.gz).

### Python packages in the Bot image

`/usr/share/doc/dreamrain-bot/PYTHON_PACKAGE_SOURCES.json` lists the name,
version and source references for each distribution installed in the image.
Entries with a locked source archive include its URL and SHA-256 hash.
Wheel-only releases link to the verified upstream revisions. An editable
package entry identifies its path in the image's corresponding source tree.
The Git revision from the image labels identifies the exact submodule revision
for that path.

The `dependency-licenses` Actions artifact includes the Python source list,
the license report, this notice and the supplemental texts under `LICENSES/`.
Paths to licenses under `src/` refer to the matching source checkout.

### Debian packages in the Bot image

`/usr/share/doc/dreamrain-bot/DEBIAN_PACKAGE_SOURCES.tsv` records each package's
binary name, installed version, source package name and source version, in
that order. Use the last two columns to find the exact release in the
[Debian Snapshot source archive](https://snapshot.debian.org/package/) at
`/package/<source-package>/<source-version>/`. Package copyright and license
files are in `/usr/share/doc/<package>/copyright`.
