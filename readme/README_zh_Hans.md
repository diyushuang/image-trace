# 图片溯源 · LangBot 插件

**群聊里随手转发的一张图，一键找回它的原图。**

[![LangBot](https://img.shields.io/badge/LangBot-%3E%3D4.12.0-blue?style=flat-square)](https://github.com/langbot-app/LangBot)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-AGPL--3.0-blue?style=flat-square)](./LICENSE)

> 本插件由 [astrbot_plugin_image_trace](https://github.com/diyushuang/astrbot_plugin_image_trace) 1.8.7 移植适配 LangBot 4.x，保留哈希 + 向量双引擎、图床/对象存储登记、`/原图` 直取、随机图、每日签到与 `sendRandomMedia` 工具。

## 插件能力

| 能力 | 说明 |
| --- | --- |
| 🔍 **发图溯源** | 与图片同条消息（或引用图片）发送 `/溯源`，按当前引擎检索最相似的原图，相似度达标即回传 |
| 🧠 **向量引擎**（可选） | 多模态向量 AI（OpenAI 兼容 `/v1/embeddings`）+ Qdrant 检索，对压缩、缩放、裁剪、水印比哈希更鲁棒 |
| 🧮 **哈希引擎**（可离线） | pHash / dHash / aHash，纯 Pillow + numpy 实现，无需 GPU，数万张图毫秒级比对。开启「图床哈希索引」后，图床里的原图也能被哈希直接反查 |
| 🧩 **一次一条** | 向量命中的多张相似图合并为一条消息，配文集中在开头（带 `1.`/`2.` 序号）、图片连续排在末尾 |
| 🗂️ **多种存储** | 图床副本 / 通用 HTTP 图床（Lsky Pro、EasyImages、Chevereto…）/ CloudFlare-ImgBed / Cloudflare R2 / 甲骨文 OCI |
| 🎲 **随机图** | `/随机图`、`/随机视频` 从图床随机接口取图回传，并可被 LLM 工具 `sendRandomMedia` 调用 |
| 📅 **每日签到** | `/签到` 每天首次计入连续/累计天数；同日重复签到天数不变，但仍会回传一张新的随机卡片/图片 |
| 🖼️ **`/原图` 直取** | 引用机器人发过的图时，优先按配文发送记录精确取回；没有记录时按文件名、缩略图或图片内容哈希兜底 |
| 🛡️ **安全加固** | 插件自身发起的全部出网（下载兜底、图床 / 对象存储 / Qdrant / 随机图 / 语句接口）经 SSRF 防护（逐跳校验 + IP 钉扎 + 响应限长） |

## 指令

命令由事件监听器在消息进入 LangBot 默认流程前拦截处理，命中后调用 `prevent_default()`，不会再把消息交给 AI 聊天或其它处理器。

| 指令 | 别名 | 说明 | 权限 |
| --- | --- | --- | --- |
| `/溯源` | `/找原图` | 与图片同条消息发送，或引用图片发送，检索并回传原图 | 所有人 |
| `/登记原图 [备注]` | `/原图登记` | 将图片作为原图登记入库 | 默认仅管理员（`basic_register_admin_only`） |
| `/原图 [文件名]` | - | 带文件名时直接到图床按名取；不带文件名时优先取被引用的图，无引用才取本会话最近回传的原图 | 所有人 |
| `/原图修复` | - | 清理会话历史里带配文前缀的旧记录 | 所有人 |
| `/随机图 [目录]` | `/随机图片` | 从图床随机图接口取一张随机图片并回传 | 所有人 |
| `/随机视频 [目录]` | - | 从图床随机图接口取一段随机视频并回传（LangBot 侧以文件卡片发送） | 所有人 |
| `/签到` | `/打卡` | 每日签到：首次计入天数；同日重复签到天数不变，但仍回传新的卡片/图片 | 所有人 |
| `/签到文案导入` | `/签到文案上传` | 把微博文案 CSV/MD 作为附件发送并导入插件数据目录 | 管理员 |
| `/溯源状态` | - | 查看图库统计与配置摘要 | 所有人 |
| `/溯源昵称` | - | 诊断当前会话能否取到群昵称 | 管理员 |
| `/溯源重扫 [force]` | - | 扫描 `basic_scan_dirs` 目录建立/更新索引；`force` 重建全部 | 管理员 |
| `/溯源删除 <编号>` | - | 按 ID 删除图库条目（同步清理插件侧写入的向量点、远端对象与本地副本） | 管理员 |
| `/溯源帮助` | - | 使用帮助 | 所有人 |

此外提供 LLM 工具 `sendRandomMedia`（见 `components/tools/send_random_media.yaml`），受 `random_media_enable_llm` 开关控制。

**管理员判定**：群聊中发送者为群主/管理员，或发送者 ID 在 `basic_admin_ids` 列表中；私聊需列入 `basic_admin_ids`。`/登记原图` 的权限另由 `basic_register_admin_only` 控制。

## 安装与启用

### 从 GitHub 链接安装的完整流程（LangBot 4.12+）

仓库地址：`https://github.com/diyushuang/image-trace`。**请使用 GitHub Release 里的 `.lbpkg` 安装包安装，不要选 `main` 分支**：LangBot 4.12.x 的分支安装会把分支名拼进安装任务（`diyushuang/image-trace@main`），安装完成后的「需要确认插件权限」弹窗会拿 `diyushuang/image-trace@main` 去请求权限接口，而后端只认插件真实身份 `diyushuang/image-trace`，返回 404 后面板只剩一个永远无效的「重试」按钮——这就是「需要确认插件权限 重试」的根因。Release 安装的任务名是 `diyushuang/image-trace`（与 `manifest.yaml` 的 `metadata.name` 一致），权限面板能正常加载并授权。插件安装身份为 `diyushuang/image-trace`，与早期版本一致，覆盖安装/升级不会重置配置和已确认的权限。

1. 在 LangBot WebUI「插件 → 添加插件 → GitHub」中填入 `https://github.com/diyushuang/image-trace`（不要粘贴带 `/tree/main` 的地址），等待加载后停留在 **Release** 标签页；
2. 选择最新 Release（如 `v1.0.7`）和其中的 `diyushuang-image-trace-1.0.7.lbpkg` 资产，提交安装；
3. 等待任务完成。**首次安装**时插件在 LangBot 中一律先停用并等待权限确认（GitHub 安装不支持自动确认，只有市场安装/初始化向导的 `auto_confirm_permissions` 可以一步确认）；本插件声明为空权限（`permissions: {capabilities: [], workspace_operations: []}`），弹窗里无需勾选，直接点击「授权」→ 确认即可，插件随后自动启动；已有 `diyushuang/image-trace` 安装的升级会保留启用状态与配置；
4. 若已经用 `main` 分支装过并卡在「重试」：直接关掉安装弹窗，到「插件 → 图片溯源 → 插件权限」中点击「授权」（这里用的是正确的插件身份），或改用 Release 重新安装/升级；
5. 到目标机器人的「事件路由 → 插件」中启用本插件（启用后事件监听器才会收到消息），在聊天中发送 `/溯源帮助` 验证。

> 手动上传 `lbp build` 生成的 `.lbpkg` 包流程相同。如果之前装过其他名字的残留安装（如 `diyushuang/langbot_plugin_image_trace` 或 `diyushuang/langbot-image-trace`），请先在插件列表删除，避免同一插件出现多个安装条目。

> 若使用 LLM 工具 `sendRandomMedia`，还需在 Agent / 聊天的工具选择中启用该插件工具。

> 指令回复通过事件上下文（`EventContext.reply`）发送，`sendRandomMedia` 工具通过当前查询的 `reply_message` 动作回复，均不依赖 `bot.message.send`；AI 视觉复核走配置的 OpenAI 兼容接口，不依赖 `models.invoke`。若使用 LLM 工具 `sendRandomMedia`，还需在 Agent / 聊天的工具选择中启用该插件工具。

## 快速开始

1. **登记原图** — 管理员发送一张原图 + `/登记原图 长草颜文字素材`（或引用原图发送）；
2. **触发溯源** — 之后有人发出该图的压缩/转发版本时，引用它发送 `/溯源`；
3. **拿到原图** — 机器人回传相似度与登记时的原图，可直接发送 `/原图` 再取一次。

批量建库：把所有原图放进一个目录，在配置 `basic_scan_dirs` 填入该目录**绝对路径**，然后执行 `/溯源重扫`。

## 与 AstrBot 版的适配差异

| 项目 | AstrBot 版 | LangBot 版 |
| --- | --- | --- |
| 消息入口 | `@filter.command` / `@filter.llm_tool` | `EventListener` 监听 `PersonMessageReceived` / `GroupMessageReceived`，自行解析指令并 `prevent_default()`；`Tool` 组件提供 `sendRandomMedia` |
| 图片回传 | OneBot 原生直发 / QQ 官方上传接管 / 标准消息链 | 统一走 LangBot 消息链（`event_context.reply` / `plugin.send_message`） |
| 投递通道 | `delivery_napcat_mode` / `delivery_qq_mode` 双平台 | 仅使用 `delivery_napcat_*` 一组配置：`auto`/`bytes` 本地压缩后以 base64 字节发送，`url`/`url-scaled` 发送直链，`native` 原样交给适配器；识别为 QQ 官方后 `auto` 优先公网直链 URL 上传（避开 850027 上传超时），失败再回退本地字节链与小图重压 |
| 本地文件 | 交给适配器读取本地路径 | 统一读成 base64 数据 URI 发送，兼容插件运行时与 Core 分进程/容器部署 |
| AI 视觉复核 | 当前会话的 AstrBot LLM 提供商 | 配置 `basic_ai_verify_base_url` / `basic_ai_verify_model` / `basic_ai_verify_api_key`，直接请求 OpenAI 兼容 `/chat/completions`，不依赖 `models.invoke` |
| 插件权限 | AstrBot 无此机制 | 声明空权限，避免因 `bot.message.send` / `models.invoke` 不可授予导致安装卡在权限确认 |
| 群昵称 | OneBot `get_group_member_info` 接口 | 使用 LangBot 事件自带的群名片/昵称（`sender.member_name` / `nickname`），不再直接调 OneBot 接口 |
| 管理员 | AstrBot 管理员列表 | 群主/管理员角色 + `basic_admin_ids` |
| 发送记录 | 平台回执 `message_id` + 配文 | LangBot 回复接口不回传消息 ID，`/原图` 引用回查主要依赖配文匹配 + 文件名/缩略图/哈希兜底 |
| 配置布局 | AstrBot 嵌套分组 schema | LangBot 扁平配置项 `<组名>_<字段名>`，运行时还原为原分组结构 |

## 配置说明

所有配置在 LangBot 插件配置面板中按 `组名_字段名` 展示（例如 `basic_search_engine`、`vector_search_qdrant_url`）。常用项：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `basic_data_dir` | 空（`~/.langbot_plugin_image_trace`） | 插件数据目录：`library.db`、`checkin.db`、`sent_messages.json`、`tmp/`、`weibo/` |
| `basic_command_prefix` | `/` | 指令前缀，需与机器人的命令前缀一致 |
| `basic_admin_ids` | `[]` | 管理员发送者 ID 列表 |
| `basic_search_engine` | `auto` | `auto`=向量优先（未命中/不可用回退哈希）/ `vector` / `hash` |
| `basic_scan_dirs` | `[]` | 本地图库目录绝对路径列表 |
| `basic_hash_similarity_threshold` | `0.85` | 哈希命中阈值（0~1） |
| `basic_ai_verify` | `false` | 是否用视觉大模型复核哈希命中 |
| `basic_ai_verify_base_url` | 空 | AI 复核接口地址（OpenAI 兼容 base，如 `https://api.openai.com/v1`） |
| `basic_ai_verify_model` | 空 | AI 复核使用的视觉模型 ID |
| `basic_ai_verify_api_key` | 空 | AI 复核接口 Bearer Key（可留空） |
| `basic_register_admin_only` | `true` | 仅管理员可登记原图 |
| `basic_max_images_per_query` | `3` | 单次溯源最多处理图片数（1~10） |
| `basic_hash_size` | `16` | pHash 精度（4 的倍数），修改后需 `/溯源重扫 force` |
| `basic_top_n` | `3` | 未命中时提示的最接近候选数 |
| `delivery_napcat_mode` | `auto` | 图片推送通道：`auto` / `bytes` / `url` / `url-scaled` / `native` |
| `delivery_napcat_max_side` | `1920` | 本地压缩最长边 |
| `delivery_napcat_quality` | `85` | 本地压缩 JPEG 质量 |
| `image_bed_mode` | `local` | `local` / `generic_http` / `cloudflare_imgbed` |
| `storage_bucket_mode` | `none` | `none` / `cloudflare_r2` / `oracle_oci`，配置完整时优先于图床 |
| `random_media_base_url` | 空 | 随机图图床站点地址 |
| `checkin_enabled` | `true` | 是否启用每日签到 |
| `checkin_mode` | `quote` | `quote`=随机图 + 随机语句；`weibo`=微博文案 + 图库对应图 |
| `checkin_render_mode` | `card` | `card`=本地合成卡片；`simple`=图片 + 文字直发 |
| `vector_search_qdrant_url` | 空 | Qdrant REST 地址 |
| `vector_search_collection_name` | `imgbed_images` | Qdrant 集合名 |
| `vector_search_embed_base_url` | 空 | 多模态向量 AI 的 base |
| `vector_search_embed_model` | 空 | 接受图片输入的 embedding 模型 ID |
| `vector_search_similarity_threshold` | `0.80` | 向量 cosine 相似度阈值 |
| `limits_max_download_mb` | `20` | 单张图片下载上限（MB） |
| `limits_remote_hash_enabled` | `true` | 图床哈希索引开关 |

对象型配置（`image_bed_extra_fields`、`checkin_quote_api_headers`）在面板中以 JSON 文本填写，例如 `{"album": "x"}`。

完整配置项与默认值见 [manifest.yaml](./manifest.yaml) 的 `spec.config`；默认值口径来自 [`image_trace/config/typed.py`](./image_trace/config/typed.py)。

## 数据目录与持久化

- 数据目录默认 `~/.langbot_plugin_image_trace`，可通过 `basic_data_dir` 改为绝对路径；LangBot 升级/重装插件不会清空它。
- 目录内包含：`library.db`（哈希图库）、`checkin.db`（签到）、`sent_messages.json`（发送记录）、`remote_phash.json`（图床哈希缓存）、`images/`（本地图床副本）、`quotes.txt`（签到语句库）、`weibo/`（微博文案与缩略图）、`tmp/`（临时文件，自动清理）。
- 插件运行时（尤其是容器化独立 Runtime）需要持久化该目录；`basic_scan_dirs` 中的目录也必须是插件进程可读的本地/挂载路径。

## 开发与测试

```bash
# 安装依赖（建议使用虚拟环境）
pip install -r requirements.txt
pip install pytest pytest-asyncio ruff

# 代码检查与测试
ruff check .
pytest -q

# 构建 LangBot 插件包
lbp build
```

目录结构：

```
.
├── manifest.yaml            # 插件清单与配置 schema
├── main.py                  # BasePlugin 入口
├── components/
│   ├── event_listener/      # 消息监听：识别并拦截插件指令
│   └── tools/               # sendRandomMedia 工具
├── image_trace/             # 核心包（适配层 / 路由 / 控制器 / 服务 / 检索 / 存储 / 投递）
├── assets/icon.png
└── tests/
```

## 常见问题

- **发送 `/溯源` 没反应**：确认插件已在目标机器人的「事件路由 → 插件」中启用，且 `basic_command_prefix` 与机器人命令前缀一致。
- **`/随机图` 只回了文字没有图片**：先确认 `random_media_base_url`（以及必要时的 `random_media_api_endpoint`）已配置；未单独填写时会尝试复用图床站点地址。1.0.2+ 本地压缩字节链失败时会自动改发直链图片兜底，并对超过平台直传上限的图片改走 URL，同时按调用时配置重建核心（修复部分 Runtime 在 `initialize()` 读不到配置导致所有依赖配置的指令失败）。
- **群里需要 @ 机器人才触发**：LangBot 的事件监听器在 `*MessageReceived` 阶段触发，早于群响应规则；只要消息文本以指令前缀开头即可命中。若机器人配置了命令前缀白名单，请保证前缀一致。
- **`/原图` 引用机器人发过的图查不到**：LangBot 适配器通常不把被引用消息 ID 传给插件，本插件会用被引用消息的配文匹配发送记录；仍失败时按文件名/缩略图/图片哈希兜底。可在配置 `image_bed` / `random_media` 后使用 `/原图 文件名` 直接按名取。
- **AI 复核不生效**：需要同时填写 `basic_ai_verify_base_url` 与 `basic_ai_verify_model`（模型需支持图片输入），并按接口要求填写 `basic_ai_verify_api_key`。
- **安装后提示「待确认权限」且没有授权按钮**：旧版本 LangBot 的权限确认按钮只在插件声明的权限可授予时出现；本插件 1.0.1 起声明为空权限，确认框里无需勾选任何能力，直接点「授权」即可。若仍无按钮，请确认当前账号角色为 owner / admin / developer（需要 `resource.manage`）。
- **安装弹窗只显示「需要确认插件权限」和「重试」按钮**：这是用 `main` 分支安装触发的 LangBot 4.12.x 前端缺陷（权限面板请求 `/api/v1/plugins/diyushuang/image-trace@main/permissions` → 404）。请改用 Release 的 `.lbpkg` 安装，或关闭弹窗后到插件详情页的「插件权限」里授权，详见上文安装步骤。
- **`/随机视频` 收到的是文件卡片**：LangBot 标准消息组件没有 Video 类型，视频以 `File` 组件发送。
- **QQ 官方机器人报 `Failed to upload media: HTTP 400 ... 850027 富媒体文件上传超时`**：QQ 开放平台错误码 850027 的官方说明是「发送数据超时 / 富媒体文件上传超时」，排查建议为稍后重试。LangBot 的 QQ 官方适配器只实现了 URL 上传与二进制（base64 `file_data`）直传：二进制直传官方上限 5MB，把 base64 放进 JSON 请求体上传时，体积偏大或链路较慢就会被腾讯侧判超时；URL 上传只需一次极小的 JSON 请求，由腾讯服务器下载转存，稳定得多。1.0.7 起：识别为 QQ 官方（事件带 `adapter_name`，或首次观测到该适配器独有的 `Failed to upload media` / `Failed to send rich media message` 报错后记住特征）后，`auto` 模式在图片有公网直链时优先 URL 上传（内网直连地址会按 `random_media_base_url` 换回公网源），明确失败再回退本地压缩字节链与小图重压（1024px / q70 / 400KB，动图取首帧）；未识别平台时仍先走本地压缩字节链（默认目标 1MB），遇到 850027 会先试公网直链、再小图重压，全部失败时补发失败提示。若图床只有内网地址、腾讯拉不到直链，请保证 `random_media_base_url` 填的是公网可访问域名。
- **QQ 官方机器人报 `HTTP 400 ... 850019 富媒体文件格式不支持`**：图床里混有 HEIF/HEIC（如 iPhone 实况图伪装成 `.jpeg`）或动图等 QQ 上传接口不接受的格式，原样 URL/字节发送都会被拒。1.0.8 起：`url` 模式的字节兜底链也会正常压缩/转码（不再原样回传原文件）；遇到 850019 直接跳过原样字节链，转成静态 JPEG（1024px / q70 / ≤400KB，动图取首帧）重试，失败提示也会明确写「平台不支持该图片格式」。
- **`/签到` 想和 AstrBot 原版一样发缩略图**：`checkin_image_mode` 设为 `thumbnail`（默认）时，插件通过 Qdrant 里登记的 `thumb_url` 找同一点的 720px 缩略图；**需要配置 `vector_search`（Qdrant 地址/密钥与集合名，至少 `vector_search_qdrant_url` + `vector_search_qdrant_api_key`）**，否则查不到替身会退回原图。`checkin_render_mode` 选 `simple` 即 AstrBot 原版的「缩略图 + 文字」；选 `card` 需要运行环境有中文字体（可用 `checkin_font_path` 指定 `.ttf/.ttc`），否则会打日志并自动退回 `simple`。
- **为什么 QQ 官方机器人把文字和图片分成两条消息发**：LangBot v4.12.x 的 QQ 官方适配器（`qqofficial/adapter.py` 的 `_send_content_list`）会把消息链逐项发送——文字用文本接口发一条，图片用 `send_image_msg`（`msg_type=7`，不带 `content`）再发一条，所以插件即使把 `[文字, 图片]` 放在同一个消息链里，到 QQ 侧仍是两条消息。AstrBot 原版能「图文一起发」是因为原版插件对 QQ 官方做了上传接管：自己调 QQ 接口上传媒体，再用 `msg_type=7` 把 `content` 与 `media.file_info` 放在同一条消息里；LangBot 插件 API 不暴露 QQ 媒体上传接口与机器人密钥，插件层无法复刻。1.0.8 起 `/溯源` 的标题已并入配文消息，减少为「一条文字 + 一条图片」；若必须合并成一条 QQ 富媒体消息，需要修改 LangBot 核心适配器（把紧邻文字作为 `content` 传给 `send_image_msg`）。

## 许可证

[AGPL-3.0](./LICENSE)（沿用上游项目许可证）。
