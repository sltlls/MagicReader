# MagicReader

本地优先的论文阅读 Web 应用：左侧 PDF 原文（pdf.js），右侧 Markdown 阅读笔记，两边并排；笔记直接读写磁盘上的 `.md` 文件，可在渲染视图里点选段落原地编辑。支持多色高亮与批注、框选截图摘录、划词翻译、AI 辅读问答、PDF 全文搜索，以及可选的 Notion 同步。

后端是单个 FastAPI 进程（默认只监听 `127.0.0.1:8787`），前端是无构建步骤的原生 ES Module，依赖（pdf.js、markdown-it、KaTeX、highlight.js）全部本地化在 `static/vendor/`，离线可用。你的论文、笔记和批注都在自己的磁盘上，不依赖任何云端账号。

![MagicReader 主界面](docs/screenshots/02-notes.png)

## 功能

- **并排阅读**：左侧 PDF（翻页、缩放、适应宽度、深色反色），右侧笔记渲染（markdown-it + KaTeX + highlight.js，支持 GFM 提示块、任务列表、`<details>` 折叠、表格、图注、点击图片灯箱放大、标题目录、阅读进度条）。
- **笔记就地编辑**：在渲染好的笔记里点击段落、标题、列表项、表格单元格等即可编辑，只把当前顶层块序列化回 Markdown 并按行号拼接，其余内容原样不动；公式块与代码块双击打开源码编辑框。也可切换到 Markdown 源码模式（`⌘E`）。写入原子替换，旧版本备份在同目录 `.history/`。
- **冲突保护**：保存带 `base_etag`，磁盘文件被外部改动时返回 409 并弹出冲突条（载入磁盘版本 / 用我的内容覆盖）；切回窗口时若磁盘版本变了且无未保存改动会自动刷新。
- **多色高亮与批注**：选中 PDF 文本后浮条弹出 4 个色点、AI 与「译」；点色点即高亮，点高亮出批注框（Markdown 批注、改色、删除、存入笔记）；右侧批注面板按页汇总、点击跳回。高亮坐标归一化存储，缩放、翻页、重渲染都不丢。
- **截图摘录**：工具栏框选按钮在页面内框选区域 → 从画布抓图存为 PNG 到笔记旁 `assets/` → 预览条可插入笔记（追加 `![摘录 · 第 N 页](assets/...)`），同时进入批注面板。
- **划词翻译**：选中 PDF 或网页快照文本 →「译」按钮紧贴选区右下方浮出 → 卡片流式显示译文；相同文本命中本地 SQLite 缓存；「存入笔记」追加 `> [!QUOTE] 原文 · 第 N 页` 引用块。译文卡片可拖动，位置本次会话内记住。
- **划选即译（可开关）**：顶栏的「划选即译」开关默认关闭；打开后划选并松开鼠标约 0.25 秒即自动翻译（拖选过程中的中间选区不会误触发）。新手引导页有专门说明和「立即开启」勾选框，之后随时可在顶栏切换。
- **AI 辅读**：右侧「笔记 | AI」页签。默认把论文全文连同图表页图像（多模态）发给模型精读：打开论文后在浏览器里用 pdf.js 逐页抽取文本、识别并渲染图表页（上限 12 页），生成一次性的上下文包缓存在本地，之后每轮只发问题与历史；历史完整回传（含思考过程）保持多轮连续。内置论文精读系统提示，回答标注原文页码；支持 256K 上下文窗口（可调）与 90% 自动压缩——早期对话整理成结构化摘要后旧消息仍保留可回看，也可手动「压缩上下文」并指定摘要重点。流式输出并渲染 Markdown、公式、代码块（带复制）与表格；思考过程可折叠；空状态提供 4 张意图卡片；消息带参考页码、缓存命中率与复制操作；划词点「AI」会带着选中文本提问，当前页是图表页时会自动附图。论文过大超出预算时自动切换为按页节选并提示。历史与上下文用量按论文保存在本地。
- **PDF 全文搜索**：`⌘F` 浮动搜索框，边输边搜并统计命中数，`Enter` / `⇧Enter` 或按钮跳转定位。
- **库管理与导入**：多根（归档库、通用文件夹库、旧版松散 PDF 目录）；上传 / 拖拽 / 链接导入，去重、同名冲突改名、单文件大小限制；按文件夹树或分类折叠分组；重扫、笔记绑定、导入模板。
- **链接导入**（导入弹窗 →「链接导入」）：
  - arXiv 家族链接（`/abs/`、`/pdf/`、`/html/` 会自动解析为该论文的 PDF、`/format/`、ar5iv、`arxiv.org/doi.org/10.48550/arXiv.<id>`、Hugging Face papers、alphaXiv、`arXiv:<id>` 或裸编号）→ 拉取元数据并保存 PDF；
  - PDF 直链 → 直接保存 PDF；
  - 会议（CVPR / ECCV / NeurIPS…）与期刊（IEEE / ACM / Springer…）论文落地页 → 从页面的 `citation_pdf_url` 自动下载 PDF；找不到或下载失败且启用了开放获取查询时，按 DOI 依次查询 arXiv、OpenAlex（配置了联系邮箱时再查 Unpaywall）；
  - 需要登录或订阅的付费页面不会绕过任何付费墙，会明确提示并给出「打开原链接」「改用本地 PDF」两个操作；
  - 普通网页（博客 / 技术报告）→ 用 trafilatura 提取正文、图片内联为 data URI，保存为单个自包含的 `<标题>.html` 快照（带 `MagicReader snapshot` 标记），在左栏「网页快照」阅读视图中离线查看，同样支持划选翻译与 AI 问答（服务端按小标题把快照拆成伪页作为 AI 上下文）。
- **可选 Notion 同步**：仅当配置了发布脚本且笔记绑定了页面时可用；确认后以流式日志显示进度，退出码 0 后在根目录记录已同步的 etag。
- **右侧栏可收起**：点右侧栏工具栏右端的收起按钮或按 `⌘\` 收起笔记 / AI 栏，右边缘留一条窄竖条可随时展开；收起状态与栏宽都会被记住，纯读论文时 PDF 区自动铺满（适应宽度模式下重新计算缩放）；需要右侧栏的操作（如选中文字后「问 AI」）会自动展开。
- **主题与细节**：浅色 / 深色主题；触控板和 `⌘+` / `⌘−` 缩放；`Esc` 逐层关闭浮层；窄窗口下工具栏自动收纳。

## 截图

| 笔记与阅读 | 高亮与批注 |
|---|---|
| ![笔记与阅读](docs/screenshots/02-notes.png) | ![高亮与批注](docs/screenshots/03-annotations.png) |
| **AI 辅读** | **深色主题** |
| ![AI 辅读](docs/screenshots/04-ai.png) | ![深色主题](docs/screenshots/05-dark.png) |

截图由 `scripts/make_demo.py` 生成的虚构演示论文与本地 mock 模型接口渲染（当前界面版本），不含任何真实论文或个人笔记。

## 快速开始

需要 Python 3.11+ 与较新的 Chrome / Edge / Safari。

```bash
pip install -r requirements.txt
python server.py
```

打开 <http://127.0.0.1:8787/>。首次启动只有一项必填：文献库文件夹。首屏可以二选一——「选择我的论文文件夹」进入两步向导（PDF 目录 → 笔记目录），或「先看示例论文」一键把内置演示库加入文献库立刻体验。首屏引导里专门说明了「划选即译」可自由开关，并可直接勾选「立即开启」；模型 Key、Notion 同步都是可选增强：未配置 Key 时 AI 页与划词翻译会给出内联引导卡，点击即可去设置；侧栏有 3 项新手清单（添加文件夹 / 配置 Key / 问第一个问题），可在「设置 → 高级 → 重播新手引导」重新打开。

常用参数与环境变量：

| 项目 | 说明 |
|---|---|
| `--port 8787` | 监听端口（或环境变量 `PAPER_READER_PORT`） |
| `--host 127.0.0.1` | 监听地址，默认仅本机；如需局域网访问请自行评估风险 |
| `--config-dir ~/.config/paper-reader` | 配置目录（或环境变量 `PAPER_READER_CONFIG`），存放 `config.json`、`llm.env`、日志与缓存 |
| `--config-dir demo/config` | 用演示库启动（见下节） |

可选：`pip install pytest` 用于运行测试。

### 演示库

仓库附带一个纯 Python 生成的虚构论文演示库（3 页 PDF + Markdown 笔记 + 示意图），可用来快速体验所有功能：

```bash
python scripts/make_demo.py demo   # 重新生成 demo/library、demo/notes、demo/config
python server.py --config-dir demo/config
```

演示库只包含虚构内容，不含真实论文或私人笔记。`demo/config/` 会在首次生成时写入指向当前目录的绝对路径，因此被 `.gitignore` 忽略。

### 可选启动脚本

`paperreader` 是一个 macOS 启动脚本样例（启动后台服务并用 Chrome 应用窗口打开，支持 `paperreader status` / `stop`）。它是个人环境用的，路径写死为作者本机，可以按需改成自己的；通用方式直接用 `python server.py`。

## 目录约定

每个「根（root）」是一组论文来源，配置在 `config.json` 的 `roots` 数组里：

| 根类型 `type` | 说明 |
|---|---|
| `archive` | 旧版归档库：`<方法>/paper.pdf` + `<方法>/<方法>.md` + `assets/`，分类来自归档的 `category` / `section` |
| `folder` | 通用文件夹根：递归或非递归扫描 PDF；`group_by: "folder"` 按目录树分组，`"flat"` 平铺；笔记用 `note_mode: "mirror"`（写到 `notes_dir` 下保持相对路径镜像）或 `"sidecar"`（与 PDF 同目录同名 `.md`） |
| `loose`（旧版） | 扁平松散 PDF 目录，不递归、sidecar 笔记，按所有归档根的 PDF 大小去重 |

笔记匹配顺序：显式绑定（`PUT /api/paper/{pid}/note-binding`）→ `notes_dir` 镜像 → 同目录 sidecar → 预测新建路径。

每个根有一个隐藏状态目录 `<根>/.paper-reader/`（可通过根的 `state_dir` 覆盖）：

```
<根>/.paper-reader/
  meta.json                 导入条目的元数据索引（folder 根）
  annotations/<key>.json    每条论文的高亮、批注与截图批注
  chats/<key>.json          每条论文的 AI 对话历史
```

若根目录只读，状态回退写到 `<config_dir>/state/<root_id>/` 下同名文件。截图摘录的 PNG 与笔记图片放在笔记旁的 `assets/<笔记名>/`。

## 配置说明

配置文件位于 `<config_dir>/config.json`，设置界面会读写它。示例：

```json
{
  "version": 1,
  "port": 8787,
  "roots": [
    {
      "id": "papers",
      "type": "folder",
      "name": "我的论文库",
      "path": "/Users/me/Papers",
      "enabled": true,
      "group_by": "folder",
      "recursive": true,
      "notes_dir": "/Users/me/PapersNotes",
      "note_mode": "mirror",
      "state_dir": null
    }
  ],
  "note_template": "# {title} 阅读笔记\n\n",
  "import": { "max_mb": 200, "arxiv_enabled": true, "default_root_id": null },
  "notion": { "enabled": false, "publish_script": null },
  "ai": { "context_window": 262144, "auto_compact_ratio": 0.9, "send_figures": true }
}
```

| 字段 | 说明 |
|---|---|
| `port` | 默认端口（命令行 `--port` 优先） |
| `roots[]` | 库根列表，字段见上节；`archive` 根的 `group_by` 固定为 `category` |
| `note_template` | 新建笔记的模板，`{title}` 会被替换为论文标题 |
| `import.max_mb` | 单文件导入大小上限（1–2048 MB，JSON 上传走 raw binary，不依赖 `python-multipart`） |
| `import.arxiv_enabled` | 是否允许从 arXiv 导入（链接导入中的 arXiv 家族链接同样受此开关控制） |
| `import.default_root_id` | 导入对话框默认目标根（必须是 `folder` 根） |
| `import.oa_lookup` | 论文页没有可用 PDF 时，是否按 DOI 查询开放获取版本（arXiv / OpenAlex / Unpaywall，默认 `true`） |
| `import.contact_email` | 可选联系邮箱（用于 OpenAlex polite pool 与 Unpaywall 查询，留空则不查 Unpaywall） |
| `notion.enabled` / `notion.publish_script` | 是否启用 Notion 同步，以及外部发布脚本路径（如 `notion_publish.py publish <md> --replace <page_id>`）；不配置则相关按钮隐藏 |
| `llm` | 可选。`base_url`、`model`、`reasoning_effort`（`""` 表示不发送该字段）；API Key 不写在这里 |

### 模型与密钥

翻译与 AI 辅读共用一套「OpenAI 兼容」的 `/chat/completions` 配置。密钥只由后端读取，不写日志、不回传前端。

优先级（从高到低）：

1. 环境变量：`LLM_API_KEY`（兼容 `KIMI_API_KEY`）、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_REASONING_EFFORT`（兼容 `KIMI_*`）
2. `config.json` 的 `llm` 字段：`base_url`、`model`、`reasoning_effort`
3. `<config_dir>/llm.env` 中的 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` / `LLM_REASONING_EFFORT`（权限 0600，由设置界面写入）
4. `<config_dir>/kimi.env` 中的 `KIMI_*`（旧版兼容）
5. 默认值：`https://api.kimi.com/coding/v1`、`k3.2-flash`、`low`

环境变量示例：

```bash
export LLM_API_KEY=sk-...
# 可选：LLM_BASE_URL、LLM_MODEL、LLM_REASONING_EFFORT
```

请求上游时若接口不接受 `reasoning_effort` 会自动去掉该参数重试；不发送 `temperature`。不配置 Key 时，阅读、笔记、高亮批注、截图摘录都可用，翻译与 AI 页会显示内联引导卡（可点「去配置模型」或「暂不配置」）。设置页「模型」提供 Kimi Code / OpenAI / DeepSeek 预设快速填充，「测试连接」会把 401/403、404、429、超时、无法连接等失败翻译成可据此排查的提示。

其他环境变量：`PAPER_READER_CONFIG`（配置目录）、`PAPER_READER_PORT`；旧版兼容：`PAPER_READER_ARCHIVE`、`PAPER_READER_LOOSE`、`PAPER_READER_PUBLISH_SCRIPT`。

## 快捷键

| 快捷键 | 作用 |
|---|---|
| `←` / `→`、`PageUp` / `PageDown` | 上一页 / 下一页 |
| `⌘F` | PDF 全文搜索 |
| `⌘K` | 聚焦文库搜索 |
| `⌘E` | 渲染视图 / Markdown 源码模式切换 |
| `⌘S` | 立即保存笔记 |
| `⌘\` | 收起 / 展开右侧笔记与 AI 栏 |
| `⌘+` / `⌘−` / `⌘0` / `⌘9` | 放大 / 缩小 / 100% / 适应宽度 |
| `Esc` | 逐层关闭：弹窗 → 批注框 → 框选 → 搜索 → 放弃当前块编辑 → 翻译卡片与灯箱 |
| `Enter` / `⇧Enter` | 源码模式下插入换行；块编辑里段落内换行，标题与表格单元格结束编辑 |

## 隐私说明

- 服务只监听 `127.0.0.1`，默认不对局域网或公网开放；所有非 GET 的 `/api/*` 请求要求 `X-Paper-Reader: 1` 请求头，用于防跨站请求。
- 论文、笔记、批注、AI 对话历史、翻译缓存全部保存在本机文件（`config.json` 指定的根与配置目录）。
- API Key 保存在 `<config_dir>/llm.env`（0600）或你的环境变量中，只在后端发往你配置的模型服务。
- 只有翻译与 AI 问答会把内容发给你配置的模型服务：翻译发送选中文本（及可选的论文标题、页码）；AI 会发送论文标题、论文全文（文本上限约 190 万字符）与图表页图像（若 `ai.send_figures` 为 true，上限 12 页）、当前选中文本以及本论文的对话历史。不需要这些功能时不要配置 Key 即可；不想发送图表图像可在「设置 → AI 上下文」关闭。
- arXiv 导入与链接导入会访问你粘贴的链接、`arxiv.org` 以及开放获取查询接口（`api.openalex.org`，配置联系邮箱时还有 `api.unpaywall.org`）；网页快照会下载正文图片并内联保存。出于安全考虑，链接导入只允许公网 http/https 地址（拒绝本机、内网与保留地址，重定向逐跳校验）。Notion 同步只在你确认后调用你配置的外部脚本。

## 接口速览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 服务状态、模型是否配置、Notion 是否启用、根是否存在 |
| GET | `/api/library` | 文库条目（id、标题、根、笔记是否存在等） |
| POST | `/api/rescan` | 重新扫描各根 |
| POST | `/api/import/upload` / `/api/import/arxiv` / `/api/import/url` | 上传 PDF / 按 arXiv id 导入 / 通用链接导入（arXiv、PDF 直链、论文页、网页报告） |
| GET / PUT | `/api/config` | 读取 / 保存配置（`PUT` 可带 `create_dirs`） |
| PUT | `/api/config/llm` / POST `/api/config/test-llm` | 保存模型配置 / 测试连通性 |
| POST | `/api/config/validate-path` / GET `/api/fs/browse` | 路径校验 / 目录浏览 |
| GET / PUT | `/api/paper/{pid}/note` | 读取 / 保存笔记（`{content, base_etag}`，冲突返回 409） |
| PUT | `/api/paper/{pid}/note-binding` | 显式绑定笔记文件 |
| GET | `/api/paper/{pid}/pdf` / `/api/paper/{pid}/html` / `/api/paper/{pid}/asset/{rel}` | PDF、网页报告快照（带 CSP）与笔记图片/资产 |
| POST / DELETE | `/api/paper/{pid}/assets` / `.../assets/{rel}` | 上传截图摘录 PNG / 删除 |
| GET / PUT | `/api/paper/{pid}/annotations` | 高亮与批注（etag 冲突返回 409） |
| GET / PUT | `/api/paper/{pid}/chat` | AI 对话历史（`{messages, base_etag, context?}`，冲突返回 409；`context` 为上下文用量快照） |
| GET / POST | `/api/paper/{pid}/ai-context` | AI 上下文包：GET 取 manifest（`ready`、文本、图表页图像列表、`sig`），POST 上传文本与图表页 JPEG（按 `sig` 复用） |
| POST | `/api/paper/{pid}/ai-image` | 上传单张图表页图像（用于当前页附图），返回 `img-<sha1前16>`，同字节重复上传保持前缀稳定 |
| POST | `/api/paper/{pid}/chat/compact` | 手动压缩对话历史（可带 `focus` 摘要重点），返回 `{ok, compaction, messages, usage, context}` |
| POST | `/api/paper/{pid}/sync` | 同步到 Notion（NDJSON 流式日志） |
| POST | `/api/translate` | 划词翻译（`{text, paper_id?, title?, page?}`，SSE 流） |
| POST | `/api/chat` | AI 辅读（`{paper_id, title, question, context?, selected_text?, history?, current_page?, extra_images?}`，SSE 流） |
| POST | `/api/onboarding/demo` | 首次引导「先看示例论文」：把内置演示库复制到配置目录并加入文献库 |

`/api/chat` 的 SSE 事件：`meta`（模型 / 生效 effort / 上下文用量 / 是否将压缩）→ 可选的 `compaction`（自动压缩摘要）→ `notice`（如论文过大切换节选）→ 若干 `reasoning`（思考过程）与 `delta`（正文）→ `done`（页码、用量、上下文用量）；出错时为 `error`。请求可带 `stream_options.include_usage` 与 `prompt_cache_options`（`mode: "implicit"`、`ttl: "5m"`，上游返回 400 时自动去掉重试）。

## 开发与测试

```bash
pip install -r requirements.txt pytest
python -m pytest tests -q
```

测试共 115 项（`tests/test_server.py`、`test_config_roots.py`、`test_import.py`、`test_link_import.py`、`test_annotations.py`、`test_assets.py`、`test_chat.py`），全部使用临时目录与本地 mock 上游（arXiv、开放获取接口、链接导入上游、OpenAI 兼容接口），不访问网络、不改动真实数据。代码结构与贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 目录结构

```
server.py                FastAPI 后端（配置/多根、文库索引、导入、笔记读写与历史、资产、批注、AI 对话、翻译流式代理、Notion 同步）
paperreader              个人用 macOS 启动脚本样例
static/index.html        页面
static/js/app.js         前端逻辑（PDF.js 视图、渲染与原地编辑、高亮批注、截图摘录、翻译、AI 辅读）
static/css/style.css     样式（CSS 变量设计系统，浅色 / 深色主题）
static/vendor/           本地化的 pdf.js、markdown-it、KaTeX、highlight.js
scripts/make_demo.py     生成虚构演示库
demo/                    演示库（演示配置由脚本生成，已忽略）
tests/                   后端 pytest 测试
docs/screenshots/        界面截图
```

## FAQ

**为什么不把笔记和批注存到数据库？**
笔记就是磁盘上的 Markdown 文件（可用任何编辑器打开、可版本管理）；批注与历史对话是根目录下的 JSON 文件，纯文本、可迁移，删除应用不会丢数据。

**PDF 能直接剪贴板粘贴吗？**
导入界面支持上传、拖拽和链接导入（arXiv / 会议 / 期刊 / PDF 直链 / 博客网页）；本地 PDF 也可以直接放进库根目录后点「重新扫描」。付费墙页面不会自动下载，请先在浏览器里下载 PDF 后用「本地 PDF」导入。

**AI 回答和翻译用哪个模型？**
都可以，只要是 OpenAI 兼容的 `/chat/completions` 接口，在「设置 → 模型」里填写地址、模型名与 Key（也可以从预设快速填充），保存前可点「测试连接」。AI 会发送论文全文与图表页图像，建议使用支持长上下文与多模态的模型；如果所用模型上下文较小，可在「设置 → AI 上下文」调小上下文窗口并关闭图表页图像。

**支持哪些浏览器？**
推荐较新的 Chrome / Edge；Safari 也可用。PDF 渲染和划选基于 pdf.js 与标准 Selection API，不依赖浏览器扩展。

**会发送我的论文到第三方吗？**
不会主动发送。只有你在使用翻译或 AI 辅读时，相关内容才会发往你在设置里配置的模型服务（AI 会发送论文全文与图表页图像，可在「设置 → AI 上下文」关闭图像）；Notion 同步仅在你确认后由你配置的脚本执行。

## License

[MIT](LICENSE)

---

## English overview

MagicReader is a local-first web app for reading papers: PDF on the left (pdf.js), Markdown notes on the right, stored as plain `.md` files on your disk. It supports in-place editing in the rendered note view with etag conflict detection, multi-color highlights and annotations, screenshot excerpts (saved as PNG assets), selection translation with a local cache, an AI reading assistant, full-text PDF search, PDF import (upload, drag & drop, arXiv, generic links including conference/journal pages and web reports), and optional Notion sync via a user-supplied script.

The AI assistant reads the full paper text together with figure-page images (multimodal), keeps full multi-turn history including reasoning, renders streaming Markdown with formulas, tables and copyable code blocks, and manages a configurable context window (256K by default) with automatic 90% compaction plus manual compaction with a focus hint. First-run onboarding only requires a library folder: pick your own folder or try the bundled demo paper, with optional inline guidance for the model API key.

The backend is a single FastAPI process listening on `127.0.0.1:8787` by default; the frontend has no build step and all frontend libraries are vendored. Everything—papers, notes, annotations, AI chat history—stays on your machine. Only translation and AI requests send content (selected text; for AI, the paper text, figure-page images and conversation history) to the LLM endpoint you configure.

```bash
pip install -r requirements.txt
python server.py                       # http://127.0.0.1:8787/
python scripts/make_demo.py demo && python server.py --config-dir demo/config   # demo library
python -m pytest tests -q              # 97 tests, no network
```

See the Chinese sections above and [CONTRIBUTING.md](CONTRIBUTING.md) for configuration, directory conventions, API summary and development notes.
