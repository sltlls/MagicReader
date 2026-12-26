# 参与贡献（Contributing）

感谢你愿意改进 MagicReader！这是一个本地优先的小型项目：FastAPI 后端 + 原生 ES Module 前端，无构建步骤。

## 开发环境

- Python 3.11+（`pip install -r requirements.txt pytest`）
- 现代 Chrome / Edge / Safari（需要 `showOpenFilePicker` 之外的标准 Web API 即可；推荐 Chrome）
- 前端依赖（pdf.js、markdown-it、KaTeX、highlight.js）已本地化在 `static/vendor/`，日常开发无需 Node；如需升级，执行 `npm install` 后把 `node_modules` 中对应 dist 文件复制进 `static/vendor/`（版本记录见 `package.json`）

## 本地运行

```bash
python server.py                         # 默认 127.0.0.1:8787，配置目录 ~/.config/paper-reader
python server.py --port 8787 --config-dir /tmp/paper-reader-demo/config
```

用演示库快速体验：

```bash
python scripts/make_demo.py demo         # 生成 demo/library、demo/notes、demo/config
python server.py --config-dir demo/config
```

## 运行测试

```bash
python -m pytest tests -q
```

测试全部使用临时目录与本地 mock 上游（arXiv、OpenAI 兼容接口），不会访问网络或改动真实数据。
前端行为可用无头 Chrome + CDP 做 E2E（连接 `/json/list` 页面目标，用 `Runtime.evaluate` 读 DOM、`Input.dispatch*` 模拟输入、`Page.captureScreenshot` 取图）。

## 代码约定

- Python：4 空格缩进、`pathlib`、类型注解、中文 docstring；服务路径不打印控制台输出；不得记录或回传 API Key。
- 前端：`static/js/app.js` 为单文件 ES Module，保持无构建、无框架；新增交互尽量沿用现有 `state` 与 `toast()` 模式。
- 所有非 GET 的 `/api/*` 请求必须带 `X-Paper-Reader: 1` 请求头（防跨站）；不要关闭 CSRF 校验。
- 不引入新依赖（上传走 raw binary，不依赖 `python-multipart`）。
- 用户数据（`.paper-reader/`、笔记）保持纯文本、可迁移；写入用原子替换。

## 提交 PR

1. 先开 Issue 描述问题或需求（Bug 请附复现步骤、浏览器版本与 `server.log` 关键报错，注意脱敏）。
2. 从 `main` 切分支，保持一个 PR 聚焦一个主题；附测试（后端 pytest；涉及前端交互请说明手动验证步骤）。
3. 确保 `python -m pytest tests -q` 全过。
4. 行为/配置/接口变更同步更新 `README.md`。

## 报告安全问题

请勿在公开 Issue 中粘贴 API Key、私人笔记或论文全文；安全问题请通过仓库主页的联系方式私下告知。
