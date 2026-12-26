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
- **划词翻译**：选中 PDF 文本 →「译」按钮紧贴选区右下方浮出（或勾选「划选即译」）→ 卡片流式显示译文；相同文本命中本地 SQLite 缓存；「存入笔记」追加 `> [!QUOTE] 原文 · 第 N 页` 引用块。译文卡片可拖动，位置本次会话内记住。
- **AI 辅读**：右侧「笔记 | AI」页签。划词点「AI」会带着选中文本预填「解释这段」；快捷提问（核心贡献与局限 / 方法要点 / 与 baseline 对比）；流式输出并渲染 Markdown、公式与代码；可停止、可清空。前端按「选中文本 + 当前页 + 首页 + 关键词匹配页」组装上下文并限长（约 12,000 字符，标明 `【第 N 页】`），历史按论文保存在本地。
- **PDF 全文搜索**：`⌘F` 浮动搜索框，边输边搜并统计命中数，`Enter` / `⇧Enter` 或按钮跳转定位。
- **库管理与导入**：多根（归档库、通用文件夹库、旧版松散 PDF 目录）；上传 / 拖拽 / arXiv 导入，去重、同名冲突改名、单文件大小限制；按文件夹树或分类折叠分组；重扫、笔记绑定、导入模板。
- **可选 Notion 同步**：仅当配置了发布脚本且笔记绑定了页面时可用；确认后以流式日志显示进度，退出码 0 后在根目录记录已同步的 etag。
- **主题与细节**：浅色 / 深色主题；触控板和 `⌘+` / `⌘−` 缩放；`Esc` 逐层关闭浮层；窄窗口下工具栏自动收纳。

## 截图

| 笔记与阅读 | 高亮与批注 |
|---|---|
| ![笔记与阅读](docs/screenshots/02-notes.png) | ![高亮与批注](docs/screenshots/03-annotations.png) |
| **AI 辅读** | **深色主题** |
| ![AI 辅读](docs/screenshots/04-ai.png) | ![深色主题](docs/screenshots/05-dark.png) |

截图由 `scripts/make_demo.py` 生成的虚构演示论文与本地 mock 模型接口渲染，不含任何真实论文或个人笔记。

## 快速开始

需要 Python 3.11+ 与较新的 Chrome / Edge / Safari。

```bash
pip install -r requirements.txt
python server.py
```

打开 <http://127.0.0.1:8787/>。首次启动进入引导向导，用来添加第一个库根（文件夹根或归档库）并可选配置模型；也可以跳过，之后在右上角「设置」里补充。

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
  "notion": { "enabled": false, "publish_script": null }
}
```

| 字段 | 说明 |
|---|---|
| `port` | 默认端口（命令行 `--port` 优先） |
| `roots[]` | 库根列表，字段见上节；`archive` 根的 `group_by` 固定为 `category` |
| `note_template` | 新建笔记的模板，`{title}` 会被替换为论文标题 |
| `import.max_mb` | 单文件导入大小上限（1–2048 MB，JSON 上传走 raw binary，不依赖 `python-multipart`） |
| `import.arxiv_enabled` | 是否显示 arXiv 导入入口 |
| `import.default_root_id` | 导入对话框默认目标根（必须是 `folder` 根） |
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

请求上游时若接口不接受 `reasoning_effort` 会自动去掉该参数重试；不发送 `temperature`。不配置 Key 时，阅读、笔记、高亮批注、截图摘录都可用，翻译与 AI 会提示去设置里填写。

其他环境变量：`PAPER_READER_CONFIG`（配置目录）、`PAPER_READER_PORT`；旧版兼容：`PAPER_READER_ARCHIVE`、`PAPER_READER_LOOSE`、`PAPER_READER_PUBLISH_SCRIPT`。

## 快捷键

| 快捷键 | 作用 |
|---|---|
| `←` / `→`、`PageUp` / `PageDown` | 上一页 / 下一页 |
| `⌘F` | PDF 全文搜索 |
| `⌘K` | 聚焦文库搜索 |
| `⌘E` | 渲染视图 / Markdown 源码模式切换 |
| `⌘S` | 立即保存笔记 |
| `⌘+` / `⌘−` / `⌘0` / `⌘9` | 放大 / 缩小 / 100% / 适应宽度 |
| `Esc` | 逐层关闭：弹窗 → 批注框 → 框选 → 搜索 → 放弃当前块编辑 → 翻译卡片与灯箱 |
| `Enter` / `⇧Enter` | 源码模式下插入换行；块编辑里段落内换行，标题与表格单元格结束编辑 |

## 隐私说明

- 服务只监听 `127.0.0.1`，默认不对局域网或公网开放；所有非 GET 的 `/api/*` 请求要求 `X-Paper-Reader: 1` 请求头，用于防跨站请求。
- 论文、笔记、批注、AI 对话历史、翻译缓存全部保存在本机文件（`config.json` 指定的根与配置目录）。
- API Key 保存在 `<config_dir>/llm.env`（0600）或你的环境变量中，只在后端发往你配置的模型服务。
- 只有翻译与 AI 问答会把文本发给你配置的模型服务：翻译发送选中文本（及可选的论文标题、页码），AI 会发送论文标题、组装好的上下文（含选中文本与若干页文本）以及最近几轮对话。不需要这些功能时不要配置 Key 即可。
- arXiv 导入会向 `arxiv.org` 发起查询；Notion 同步只在你确认后调用你配置的外部脚本。

## 接口速览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 服务状态、模型是否配置、Notion 是否启用、根是否存在 |
| GET | `/api/library` | 文库条目（id、标题、根、笔记是否存在等） |
| POST | `/api/rescan` | 重新扫描各根 |
| POST | `/api/import/upload` / `/api/import/arxiv` | 上传 PDF / 按 arXiv id 导入 |
| GET / PUT | `/api/config` | 读取 / 保存配置（`PUT` 可带 `create_dirs`） |
| PUT | `/api/config/llm` / POST `/api/config/test-llm` | 保存模型配置 / 测试连通性 |
| POST | `/api/config/validate-path` / GET `/api/fs/browse` | 路径校验 / 目录浏览 |
| GET / PUT | `/api/paper/{pid}/note` | 读取 / 保存笔记（`{content, base_etag}`，冲突返回 409） |
| PUT | `/api/paper/{pid}/note-binding` | 显式绑定笔记文件 |
| GET | `/api/paper/{pid}/pdf` / `/api/paper/{pid}/asset/{rel}` | PDF 与笔记图片/资产 |
| POST / DELETE | `/api/paper/{pid}/assets` / `.../assets/{rel}` | 上传截图摘录 PNG / 删除 |
| GET / PUT | `/api/paper/{pid}/annotations` | 高亮与批注（etag 冲突返回 409） |
| GET / PUT | `/api/paper/{pid}/chat` | AI 对话历史（`{messages, base_etag}`，冲突返回 409） |
| POST | `/api/paper/{pid}/sync` | 同步到 Notion（NDJSON 流式日志） |
| POST | `/api/translate` | 划词翻译（`{text, paper_id?, title?, page?}`，SSE 流） |
| POST | `/api/chat` | AI 辅读（`{paper_id?, title?, question, context, selected_text?, history?}`，SSE 流） |

SSE 事件顺序为 `meta` → 若干 `delta` → `done`（出错时为 `error`）。

## 开发与测试

```bash
pip install -r requirements.txt pytest
python -m pytest tests -q
```

测试共 81 项（`tests/test_server.py`、`test_config_roots.py`、`test_import.py`、`test_annotations.py`、`test_assets.py`、`test_chat.py`），全部使用临时目录与本地 mock 上游（arXiv、OpenAI 兼容接口），不访问网络、不改动真实数据。代码结构与贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)。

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
导入界面支持上传和拖拽；本地 PDF 也可以直接放进库根目录后点「重新扫描」。

**AI 回答和翻译用哪个模型？**
都可以，只要是 OpenAI 兼容的 `/chat/completions` 接口，在「设置 → 模型」里填写地址、模型名与 Key，保存前可点「测试连接」。

**支持哪些浏览器？**
推荐较新的 Chrome / Edge；Safari 也可用。PDF 渲染和划选基于 pdf.js 与标准 Selection API，不依赖浏览器扩展。

**会发送我的论文到第三方吗？**
不会主动发送。只有你在使用翻译或 AI 辅读时，相关文本才会发往你在设置里配置的模型服务；Notion 同步仅在你确认后由你配置的脚本执行。

## License

[MIT](LICENSE)

---

## English overview

MagicReader is a local-first web app for reading papers: PDF on the left (pdf.js), Markdown notes on the right, stored as plain `.md` files on your disk. It supports in-place editing in the rendered note view with etag conflict detection, multi-color highlights and annotations, screenshot excerpts (saved as PNG assets), selection translation with a local cache, an AI reading assistant with streaming Markdown answers, full-text PDF search, PDF import (upload, drag & drop, arXiv), and optional Notion sync via a user-supplied script.

The backend is a single FastAPI process listening on `127.0.0.1:8787` by default; the frontend has no build step and all frontend libraries are vendored. Everything—papers, notes, annotations, AI chat history—stays on your machine. Only translation and AI requests send text to the LLM endpoint you configure.

```bash
pip install -r requirements.txt
python server.py                       # http://127.0.0.1:8787/
python scripts/make_demo.py demo && python server.py --config-dir demo/config   # demo library
python -m pytest tests -q              # 81 tests, no network
```

See the Chinese sections above and [CONTRIBUTING.md](CONTRIBUTING.md) for configuration, directory conventions, API summary and development notes.
