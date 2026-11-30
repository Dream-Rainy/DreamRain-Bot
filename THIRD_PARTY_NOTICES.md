# Third Party Notices

This file records third-party code and assets that are included in this
repository. It is a best-effort engineering notice, not legal advice. The
project's root `LICENSE` applies to DreamRain-Bot code unless a file, directory,
submodule, or notice below states otherwise.

For Python package dependencies that are installed from package indexes instead
of vendored into this repository, see `pyproject.toml`, `requirements.txt`, and
`uv.lock`. Generate a dependency license report separately when preparing a
release.

## Included Third-Party Code

### nonebot_plugin_crazy_thursday

- Path: `src/plugins/nonebot_plugin_crazy_thursday/`
- Source: <https://github.com/MinatoAquaCrews/nonebot_plugin_crazy_thursday>
- Package metadata: <https://pypi.org/project/nonebot_plugin_crazy_thursday/>
- Author: KafCoppelia
- License: MIT
- Local changes: included as local plugin code; may have project integration
  changes.
- Notes: upstream package description says this plugin is modified from
  `HoshinoBot-fucking_crazy_thursday`.

### nonebot_plugin_fortune

- Path: `src/plugins/nonebot_plugin_fortune/`
- Source: <https://github.com/MinatoAquaCrews/nonebot_plugin_fortune>
- Package metadata: <https://pypi.org/project/nonebot-plugin-fortune/>
- Author: KafCoppelia
- License: MIT
- Local changes: included as local plugin code with project-specific changes.

### nonebot_plugin_tarot

- Path: `src/plugins/nonebot_plugin_tarot/`
- Source: <https://github.com/MinatoAquaCrews/nonebot_plugin_tarot>
- Package metadata: <https://pypi.org/project/nonebot_plugin_tarot/>
- Author: KafCoppelia
- License: MIT
- Local changes: included as local plugin code with project-specific changes.

### nonebot_plugin_githubcard

- Path: `src/plugins/nonebot_plugin_githubcard/`
- Source: <https://github.com/ElainaFanBoy/nonebot_plugin_githubcard>
- Package metadata: <https://pypi.org/project/nonebot-plugin-githubcard/>
- License reference: <https://data.safetycli.com/packages/pypi/nonebot-plugin-githubcard/>
- Author: Nanako
- License: MIT
- Local changes: included as local plugin code with project-specific changes.

### nonebot_plugin_picstatus

- Path: `src/plugins/nonebot_plugin_picstatus/`
- Source: <https://github.com/lgc-NB2Dev/nonebot-plugin-picstatus>
- Package metadata: <https://pypi.org/project/nonebot-plugin-picstatus/>
- Author: student_2333
- License: MIT
- Local changes: included as local plugin code with project-specific changes.

### nonebot_plugin_wordle

- Path: `src/plugins/nonebot_plugin_wordle/`
- Source: <https://github.com/noneplugin/nonebot-plugin-wordle>
- Package metadata: <https://pypi.org/project/nonebot-plugin-wordle/>
- License reference: <https://data.safetycli.com/packages/pypi/nonebot-plugin-wordle/>
- Copyright holder: noneplugin/nonebot-plugin-wordle contributors
- License: MIT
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

- Path: `src/plugins/nonebot_plugin_pcrjjc/`
- Source: <https://github.com/reine-ishyanami/nonebot-plugin-pcrjjc>
- Package metadata: <https://pypi.org/project/nonebot-plugin-pcrjjc/>
- License reference: <https://getsafety.com/packages/pypi/nonebot-plugin-pcrjjc/>
- License: AGPL-3.0
- Local changes: included as local plugin code with project-specific changes.
- Notes: upstream includes the official GNU AGPLv3 license text but does not
  explicitly state whether the license is `AGPL-3.0-only` or
  `AGPL-3.0-or-later`, so this directory is not annotated in `REUSE.toml` yet.

### nonebot_plugin_repeater

- Path: `src/plugins/nonebot_plugin_repeater/`
- Source: <https://github.com/Utmost-Happiness-Planet/nonebot-plugin-repeater>
- License: GPL-3.0
- Local changes: included as local plugin code with project-specific changes.
- Notes: upstream includes the official GNU GPLv3 license text but does not
  explicitly state whether the license is `GPL-3.0-only` or
  `GPL-3.0-or-later`, so this directory is not annotated in `REUSE.toml` yet.

### pokepoke_miss

- Path: `src/plugins/pokepoke_miss/`
- Source in local metadata: <https://github.com/shengwang52005/pokepoke_miss>
- Source in README: <https://github.com/MWNya520/pokepoke_miss>
- License: MIT
- Local changes: included as local plugin code with project-specific changes.

### priconne

- Path: `src/plugins/priconne/`
- Source in README: <https://github.com/SonderXiaoming/kanna_connection_redive_2>
- License: no repository-level license identified
- Local changes: migrated and adapted for this project.
- Notes: at least the following files carry their own GPL-3.0 notice from
  GWYOG-Hoshino-plugins and are annotated in `REUSE.toml`:
  - `src/plugins/priconne/games/avatar_guess.py`
  - `src/plugins/priconne/games/desc_guess.py`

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
| `nonebot_plugin_analysis_bilibili/` | [mengshouer/nonebot_plugin_analysis_bilibili](https://github.com/mengshouer/nonebot_plugin_analysis_bilibili) · [2.8.0](https://pypi.org/project/nonebot-plugin-analysis-bilibili/2.8.0/) | MIT as declared in the 2.8.0 wheel `METADATA` and source distribution `PKG-INFO`. Upstream author mengshouer. |
| `nonebot_plugin_guess_song/` | [apshuang/nonebot-plugin-guess-song](https://github.com/apshuang/nonebot-plugin-guess-song) · [1.4.1](https://pypi.org/project/nonebot-plugin-guess-song/1.4.1/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_guess_song/LICENSE) · Copyright (c) 2025 CainithmBot |
| `nonebot_plugin_memes/` | [MemeCrafters/nonebot-plugin-memes](https://github.com/MemeCrafters/nonebot-plugin-memes) · [0.8.1](https://pypi.org/project/nonebot-plugin-memes/0.8.1/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_memes/LICENSE) · Copyright (c) 2021 MeetWq |
| `nonebot_plugin_whateat_pic/` | [Cvandia/nonebot-plugin-whateat-pic](https://github.com/Cvandia/nonebot-plugin-whateat-pic) · [1.5.3](https://pypi.org/project/nonebot-plugin-whateat-pic/1.5.3/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_whateat_pic/LICENSE) · Copyright (c) 2022 divandia |
| `nonebot_plugin_wordcloud/` | [he0119/nonebot-plugin-wordcloud](https://github.com/he0119/nonebot-plugin-wordcloud) · [0.9.0](https://pypi.org/project/nonebot-plugin-wordcloud/0.9.0/) | [MIT](src/plugin_adapters/upstream/nonebot_plugin_wordcloud/LICENSE) · Copyright (c) 2022 hemengyang |

The Bilibili adaptation registers link and search handlers and uses the
upstream parser from the installed wheel. Its local entry point is covered by
the project's [MIT license](LICENSE).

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

The Bot image installs Debian's OFL-licensed `fonts-noto-cjk` package. Its
attribution and license are in `/usr/share/doc/fonts-noto-cjk/copyright`. MiSans
is supplied by the operator through the [runtime mounts](README.md#渲染字体)
under Xiaomi's license.

## Package Dependencies

The [NoneBot QQ adapter](https://github.com/nonebot/adapter-qq) is installed
from its [1.7.4 release](https://pypi.org/project/nonebot-adapter-qq/1.7.4/),
which declares MIT. See the dependency manifests for the full installed set,
including the matching plugin wheels listed above. Generate and ship a
dependency license report when preparing release artifacts.
