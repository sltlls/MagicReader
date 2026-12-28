"""后端接口测试：库索引、笔记读写/冲突、素材访问、翻译流式/缓存、Notion 同步。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="paper-reader-test-"))
ARCHIVE = TMP / "ResearchNotes"
LOOSE = TMP / "paper_reading"
CONFIG = TMP / "config"
PAPERS = ARCHIVE / "papers"
PAPERS.mkdir(parents=True)
LOOSE.mkdir(parents=True)
CONFIG.mkdir(parents=True)

os.environ["PAPER_READER_ARCHIVE"] = str(ARCHIVE)
os.environ["PAPER_READER_LOOSE"] = str(LOOSE)
os.environ["PAPER_READER_CONFIG"] = str(CONFIG)
# 一个真正的 Notion 发布脚本替身（必须在 import server 前设置，server 在导入时读取该路径）
FAKE_PUBLISH = TMP / "fake_publish.py"
FAKE_PUBLISH.write_text(
    "import sys\nprint('fake publish', ' '.join(sys.argv[1:]))\n"
    "if 'fail' in sys.argv: sys.exit(4)\n",
    encoding="utf-8",
)
os.environ["PAPER_READER_PUBLISH_SCRIPT"] = str(FAKE_PUBLISH)

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

HEADERS = {"X-Paper-Reader": "1"}


def _setup_fixture_archive() -> None:
    # 归档论文 A：pdf + md + assets
    a = PAPERS / "Alpha"
    (a / "assets").mkdir(parents=True)
    (a / "paper.pdf").write_bytes(b"%PDF-1.4 alpha" + b"0" * 100)
    (a / "Alpha.md").write_text("# Alpha 论文阅读笔记\n\n正文\n", encoding="utf-8")
    (a / "assets" / "fig.png").write_bytes(b"PNGDATA")
    (a / "notes_backup.txt").write_text("secret", encoding="utf-8")
    # 归档论文 B：只有 md（网页报告）
    b = PAPERS / "Beta"
    b.mkdir()
    (b / "Beta.md").write_text("# Beta\n", encoding="utf-8")
    # 归档论文 C：目录存在但无 md
    c = PAPERS / "Gamma"
    c.mkdir()
    (c / "paper.pdf").write_bytes(b"%PDF-1.4 gamma" + b"1" * 50)
    index = {
        "version": 1,
        "entries": [
            {"title": "Alpha 论文阅读笔记", "local_dir": str(a), "notion_page_id": "page-alpha-123",
             "notion_url": "https://notion.so/alpha", "kind": "paper", "category": "🧪 测试"},
            {"title": "Beta 论文阅读笔记", "local_dir": str(b), "notion_page_id": "page-beta-123",
             "notion_url": "https://notion.so/beta", "kind": "web_report", "category": "🧪 测试"},
        ],
    }
    (ARCHIVE / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    # 未归档 PDF：Loose1 单独；LooseDup 与归档 Alpha 的 pdf 同大小（应被去重）
    (LOOSE / "Loose1.pdf").write_bytes(b"%PDF-1.4 loose" + b"2" * 30)
    (LOOSE / "LooseDup.pdf").write_bytes(b"%PDF-1.4 alpha" + b"0" * 100)


_setup_fixture_archive()
client = TestClient(server.app)


def _lib():
    r = client.get("/api/library")
    assert r.status_code == 200
    return {x["id"]: x for x in r.json()["items"]}


def test_library_index():
    lib = _lib()
    alpha = lib["arc__Alpha"]
    assert alpha["has_pdf"] and alpha["has_note"] and alpha["note_name"] == "Alpha.md"
    assert alpha["note_etag"] and alpha["notion_page_id"] == "page-alpha-123"
    beta = lib["arc__Beta"]
    assert not beta["has_pdf"] and beta["has_note"]
    gamma = lib["arc__Gamma"]
    assert gamma["has_pdf"] and not gamma["has_note"]
    loose = [v for v in lib.values() if v["source"] == "loose"]
    assert [x["title"] for x in loose] == ["Loose1"]
    assert all(x["id"].startswith("pdf__") for x in loose)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["counts"]["archive"] == 3 and body["counts"]["loose"] == 1


def test_note_roundtrip_conflict_history():
    r = client.get("/api/paper/arc__Alpha/note")
    data = r.json()
    assert data["exists"] and "Alpha 论文阅读笔记" in data["content"]
    etag0 = data["etag"]
    # 无 header 被拒
    assert client.put("/api/paper/arc__Alpha/note", json={"content": "x", "base_etag": etag0}).status_code == 403
    # 正常写入
    new_content = "# Alpha 新笔记\n\n$$\nx=1\n$$\n"
    r = client.put("/api/paper/arc__Alpha/note", headers=HEADERS, json={"content": new_content, "base_etag": etag0})
    assert r.status_code == 200
    etag1 = r.json()["etag"]
    assert etag1 != etag0
    assert (PAPERS / "Alpha" / "Alpha.md").read_text(encoding="utf-8") == new_content
    # 历史备份存在
    hist = list((PAPERS / "Alpha" / ".history").glob("Alpha.md.*.md"))
    assert len(hist) == 1
    # 过期 etag 冲突
    r = client.put("/api/paper/arc__Alpha/note", headers=HEADERS, json={"content": "stale write", "base_etag": etag0})
    assert r.status_code == 409
    body = r.json()
    assert body["error"] == "conflict" and body["content"] == new_content and body["etag"] == etag1
    # 相同内容无操作
    r = client.put("/api/paper/arc__Alpha/note", headers=HEADERS, json={"content": new_content, "base_etag": etag1})
    assert r.status_code == 200 and r.json().get("unchanged") is True


def test_loose_pdf_note_empty_then_create():
    lib = _lib()
    pid = next(k for k, v in lib.items() if v["source"] == "loose")
    r = client.get(f"/api/paper/{pid}/note")
    assert r.json()["exists"] is False
    r = client.put(f"/api/paper/{pid}/note", headers=HEADERS, json={"content": "# 新笔记\n", "base_etag": None})
    assert r.status_code == 200
    md = LOOSE / "Loose1.md"
    assert md.read_text(encoding="utf-8") == "# 新笔记\n"
    r = client.get(f"/api/paper/{pid}/note")
    assert r.json()["exists"] is True


def test_pdf_and_asset_access():
    r = client.get("/api/paper/arc__Alpha/pdf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf")
    r = client.get("/api/paper/arc__Alpha/asset/assets/fig.png")
    assert r.status_code == 200 and r.content == b"PNGDATA"
    # 目录穿越 / 点目录被拒
    assert client.get("/api/paper/arc__Alpha/asset/../Alpha.md").status_code == 404
    assert client.get("/api/paper/arc__Alpha/asset/..%2FAlpha.md").status_code == 404
    assert client.get("/api/paper/arc__Alpha/asset/.history/x.md").status_code == 404
    assert client.get("/api/paper/arc__Beta/pdf").status_code == 404
    assert client.get("/api/paper/nope/note").status_code == 404


def test_clean_selection():
    assert server._clean_selection("transfor-\nmation  of\nmodels") == "transformation of models"
    assert server._clean_selection("a\u00adb  c") == "ab c"
    assert server._clean_selection("   \n ") == ""


def test_translate_requires_key_and_text():
    # 无 key -> 503
    server.KIMI_ENV.unlink(missing_ok=True)
    r = client.post("/api/translate", headers=HEADERS, json={"text": "hello"})
    assert r.status_code == 503 and r.json()["error"] == "kimi_not_configured"
    # 写入 key 但空文本 -> 400
    server.KIMI_ENV.write_text("KIMI_API_KEY=test-key\n", encoding="utf-8")
    r = client.post("/api/translate", headers=HEADERS, json={"text": "   "})
    assert r.status_code == 400


def test_env_var_takes_precedence(monkeypatch):
    server.KIMI_ENV.write_text("KIMI_API_KEY=file-key\nKIMI_MODEL=file-model\n", encoding="utf-8")
    monkeypatch.setenv("KIMI_API_KEY", "env-key")
    monkeypatch.setenv("KIMI_BASE_URL", "http://127.0.0.1:9/v1/")
    monkeypatch.delenv("KIMI_MODEL", raising=False)
    cfg = server.load_kimi_config()
    assert cfg["api_key"] == "env-key"
    assert cfg["base_url"] == "http://127.0.0.1:9/v1"
    assert cfg["model"] == "file-model"
    # 只有环境变量、没有 kimi.env 时也生效
    server.KIMI_ENV.unlink()
    cfg2 = server.load_kimi_config()
    assert cfg2["api_key"] == "env-key" and cfg2["model"] == server.KIMI_DEFAULT_MODEL
    # 恢复默认配置，避免影响后续用例
    monkeypatch.setenv("KIMI_BASE_URL", server.KIMI_DEFAULT_BASE)
    monkeypatch.setenv("KIMI_API_KEY", "test-key")


def test_translate_cache_hit():
    server.KIMI_ENV.write_text("KIMI_API_KEY=test-key\n", encoding="utf-8")
    text = "We propose a new method."
    title = "Alpha 论文阅读笔记"
    clean = server._clean_selection(text)
    key = server._sha256(f"{server.KIMI_DEFAULT_MODEL}|{server.KIMI_DEFAULT_EFFORT}|{server.PROMPT_VERSION}|{title}|{clean}")
    server._cache_put(key, "我们提出了一种新方法。")
    r = client.post("/api/translate", headers=HEADERS, json={"text": text, "title": title})
    assert r.status_code == 200
    lines = [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:")]
    assert lines[0]["type"] == "meta" and lines[0]["cached"] is True
    assert "".join(x.get("text", "") for x in lines if x["type"] == "delta") == "我们提出了一种新方法。"
    assert lines[-1]["type"] == "done"


class _MockKimi(BaseHTTPRequestHandler):
    seen_effort: list[bool] = []

    def log_message(self, *args):  # noqa: D401
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        assert self.headers.get("Authorization") == "Bearer test-key"
        assert body["model"] == "k3.2-flash"
        if "temperature" in body:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"invalid temperature: only 1 is allowed for this model"}}')
            return
        if "reasoning_effort" in body:
            _MockKimi.seen_effort.append(True)
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"unknown field reasoning_effort"}')
            return
        assert body["messages"][0]["role"] == "system" and "学术论文翻译" in body["messages"][0]["content"]
        assert "<text>" in body["messages"][1]["content"]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in ["我们", "提出了", "一种新方法。"]:
            chunk = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def test_translate_stream_and_fallback_and_cache():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockKimi)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        server.KIMI_ENV.write_text(
            f"KIMI_API_KEY=test-key\nKIMI_BASE_URL=http://127.0.0.1:{srv.server_address[1]}/v1\n",
            encoding="utf-8",
        )
        text = "We propose a new method for streaming."
        r = client.post("/api/translate", headers=HEADERS, json={"text": text, "title": "T"})
        assert r.status_code == 200
        lines = [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:")]
        assert lines[0]["type"] == "meta" and lines[0]["cached"] is False
        out = "".join(x.get("text", "") for x in lines if x["type"] == "delta")
        assert out == "我们提出了一种新方法。"
        assert lines[-1]["type"] == "done"
        assert _MockKimi.seen_effort == [True]  # 400 后去掉 reasoning_effort 重试成功
        # 第二次命中缓存，不再请求上游
        r2 = client.post("/api/translate", headers=HEADERS, json={"text": text, "title": "T"})
        lines2 = [json.loads(x[5:]) for x in r2.text.splitlines() if x.startswith("data:")]
        assert lines2[0]["cached"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_sync_stream_success_and_state():
    r = client.post("/api/paper/arc__Alpha/sync", headers=HEADERS)
    assert r.status_code == 200
    events = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    assert any(e["type"] == "log" and "fake publish" in e["text"] for e in events)
    assert events[-1] == {"type": "exit", "code": 0}
    lib = _lib()
    assert lib["arc__Alpha"]["sync"]["state"] == "synced"
    # 修改笔记后状态变为 modified
    cur = client.get("/api/paper/arc__Alpha/note").json()
    r = client.put("/api/paper/arc__Alpha/note", headers=HEADERS,
                   json={"content": cur["content"] + "\n追加\n", "base_etag": cur["etag"]})
    assert r.status_code == 200
    assert _lib()["arc__Alpha"]["sync"]["state"] == "modified"
    # 没有 Notion 页面的条目拒绝同步
    r = client.post("/api/paper/arc__Gamma/sync", headers=HEADERS)
    assert r.status_code == 400


def test_favicon_is_empty_204():
    # 204 必须无响应体，否则 uvicorn 会报 "Response content longer than Content-Length"
    r = client.get("/favicon.ico")
    assert r.status_code == 204
    assert r.content == b""


def test_onboarding_demo_copies_sample_and_adds_root():
    r = client.post("/api/onboarding/demo", headers=HEADERS)
    assert r.status_code == 200
    payload = r.json()
    roots = payload["config"]["roots"]
    demo = [x for x in roots if x.get("id") == "demo"]
    assert len(demo) == 1
    root = demo[0]
    assert root["name"] == "示例论文"
    assert root["type"] == "folder"
    assert root["group_by"] == "flat"
    assert root["recursive"] is False
    assert root["note_mode"] == "mirror"
    lib_dir = server.CONFIG_DIR / "demo" / "library"
    notes_dir = server.CONFIG_DIR / "demo" / "notes"
    assert Path(root["path"]) == lib_dir
    assert Path(root["notes_dir"]) == notes_dir
    assert (lib_dir / "demo-paper.pdf").is_file()
    assert (notes_dir / "demo-paper.md").is_file()
    assert payload["config"].get("onboarding_done") is True
    # 再次调用保持幂等，不会重复插入 demo 根
    r2 = client.post("/api/onboarding/demo", headers=HEADERS)
    assert r2.status_code == 200
    assert len([x for x in r2.json()["config"]["roots"] if x.get("id") == "demo"]) == 1


def test_llm_test_error_messages():
    class _Resp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data
        def json(self):
            return self._data

    assert "API Key 无效" in server._llm_test_error(_Resp(401, {"error": {"message": "bad key"}}))
    assert "接口地址或模型名不存在" in server._llm_test_error(_Resp(404, {}))
    assert "请求过于频繁或额度不足" in server._llm_test_error(_Resp(429, {}))
    msg400 = server._llm_test_error(_Resp(400, {"error": {"message": "unknown model"}}))
    assert "请求被拒绝" in msg400 and "unknown model" in msg400
    msg500 = server._llm_test_error(_Resp(500, {"error": {"message": "boom"}}))
    assert "HTTP 500" in msg500 and "boom" in msg500
    # 非 JSON 响应也能给出可读提示
    class _BadJson(_Resp):
        def json(self):
            raise ValueError("no json")
    assert "HTTP 502" in server._llm_test_error(_BadJson(502, {}))


def teardown_module(module):
    shutil.rmtree(TMP, ignore_errors=True)
