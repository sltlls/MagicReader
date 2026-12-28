"""S5 测试：AI 辅读问答接口（/api/chat 流式 SSE 与按论文保存的对话历史）。"""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

HDR = {"X-Paper-Reader": "1"}
ENV_NAMES = (
    "PAPER_READER_ARCHIVE", "PAPER_READER_LOOSE", "PAPER_READER_PUBLISH_SCRIPT", "PAPER_READER_PORT",
    "KIMI_API_KEY", "KIMI_BASE_URL", "KIMI_MODEL", "KIMI_REASONING_EFFORT",
    "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_REASONING_EFFORT",
)
NOT_CONFIGURED_MSG = "还没有配置模型 API Key：请在「设置 → 模型」中填写。"


def _mkpdf(path: Path, content: bytes = b"%PDF-1.4 test") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _folder_root(root_id: str, path: Path) -> dict:
    return {
        "id": root_id, "type": "folder", "name": root_id.title(), "path": str(path), "enabled": True,
        "group_by": "folder", "recursive": True, "notes_dir": None, "note_mode": "sidecar", "state_dir": None,
    }


def _archive_root(root_id: str, path: Path) -> dict:
    return {
        "id": root_id, "type": "archive", "name": path.name, "path": str(path), "enabled": True,
        "group_by": "category", "recursive": True, "notes_dir": None, "note_mode": None, "state_dir": None,
    }


def _config(roots: list[dict]) -> dict:
    return {
        "version": 1, "port": 8787, "roots": roots, "note_template": "# {title} 阅读笔记\n\n",
        "import": {"max_mb": 200, "arxiv_enabled": True},
        "notion": {"enabled": False, "publish_script": None},
    }


class _LlmMock:
    """本地 mock OpenAI 兼容上游：记录请求并按模式返回流式/错误响应。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.mode = "ok"
        self.chunks = ["你好", "，世界"]
        self.summary_chunks = ["对话", "摘要"]
        self.usage = None
        self.overflow_once = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401
                pass

            def _send_json(self, code: int, payload: dict) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                outer.requests.append(body)
                if outer.mode == "reject_effort" and "reasoning_effort" in body:
                    self._send_json(400, {"error": {"message": "unknown field reasoning_effort"}})
                    return
                if outer.mode == "reject_effort_on_model":
                    self._send_json(400, {"error": {"message": "bad request"}})
                    return
                if outer.mode == "reject_cache" and "prompt_cache_options" in body:
                    self._send_json(400, {"error": {"message": "unknown field prompt_cache_options"}})
                    return
                if outer.mode == "reject_reasoning_content" and any(
                        isinstance(m, dict) and "reasoning_content" in m for m in body.get("messages", [])):
                    self._send_json(400, {"error": {"message": "unknown field reasoning_content"}})
                    return
                if outer.mode == "overflow" or (outer.mode == "overflow_once" and outer.overflow_once is False):
                    outer.overflow_once = True
                    self._send_json(400, {"error": {"message": "This model's maximum context length is 4096 tokens"}})
                    return
                if outer.mode == "error500":
                    self._send_json(500, {"error": {"message": "boom"}})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                is_compact = "交接摘要" in str((body.get("messages") or [{}])[0].get("content") or "")
                for c in (outer.summary_chunks if is_compact else outer.chunks):
                    line = "data: " + json.dumps({"choices": [{"delta": {"content": c}}]}, ensure_ascii=False) + "\n\n"
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
                if outer.usage is not None:
                    ev = {"choices": [], "usage": outer.usage}
                    self.wfile.write(("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import server

    orig = (server.CONFIG_DIR, server.KIMI_ENV, server.LLM_ENV, server.CONFIG_FILE, server.CACHE_DB, server._CONFIG_ERROR)
    home = tmp_path / "home"
    home.mkdir()
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    monkeypatch.setattr(server, "HOME", home)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    server._set_config_dir(cfg_dir)
    server._CONFIG_ERROR = None
    client = TestClient(server.app)
    fld = tmp_path / "library"
    _mkpdf(fld / "papers" / "alpha.pdf", b"%PDF-1.4 alpha" + b"1" * 40)
    r = client.put("/api/config", headers=HDR, json=_config([_folder_root("fld", fld)]))
    assert r.status_code == 200, r.text
    items = client.get("/api/library").json()["items"]
    item = next(x for x in items if x["source"] == "folder")
    try:
        yield SimpleNamespace(server=server, client=client, home=home, cfg_dir=cfg_dir, tmp=tmp_path,
                              fld=fld, item=item, pid=item["id"])
    finally:
        (server.CONFIG_DIR, server.KIMI_ENV, server.LLM_ENV, server.CONFIG_FILE,
         server.CACHE_DB, server._CONFIG_ERROR) = orig


@pytest.fixture()
def llm(env, monkeypatch):
    mock = _LlmMock()
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", mock.url)
    monkeypatch.setenv("LLM_MODEL", "mock-model")
    monkeypatch.setenv("LLM_REASONING_EFFORT", "")
    env.llm = mock
    try:
        yield env
    finally:
        mock.close()


def _sse_events(resp) -> list[dict]:
    out = []
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def _chat(client, body: dict, headers: dict | None = HDR):
    return client.post("/api/chat", headers=HDR if headers is None else headers, json=body)


def _chat_body(**kw) -> dict:
    body = {
        "paper_id": "fld__p", "title": "Attention Test", "question": "核心贡献是什么？",
        "context": "【第 1 页】\nAbstract text.\n\n【第 3 页】\nMethod text.", "selected_text": "", "history": [],
    }
    body.update(kw)
    return body


def _msg(role: str = "user", content: str = "hi", **kw) -> dict:
    m = {"role": role, "content": content}
    m.update(kw)
    return m


def _put(env, messages: list, base_etag=None, pid: str | None = None):
    return env.client.put(f"/api/paper/{pid or env.pid}/chat", headers=HDR,
                          json={"messages": messages, "base_etag": base_etag})


def _get(env, pid: str | None = None):
    return env.client.get(f"/api/paper/{pid or env.pid}/chat")


def test_chat_history_empty_and_roundtrip(env):
    r = _get(env)
    assert r.status_code == 200
    j = r.json()
    assert j["version"] == 1 and j["paper_id"] == env.pid and j["messages"] == [] and j["etag"] is None
    ctx = j["context"]
    assert ctx["context_window"] == 262144 and ctx["auto_compact_at"] == 235929
    assert 0 < ctx["context_percent"] < 5 and ctx["source"] == "estimate"
    msgs = [
        {"role": "user", "content": "核心贡献？", "ts": "2026-12-26T10:30:00", "selected_text": "原文段落"},
        {"role": "assistant", "content": "**回答**……", "ts": "2026-12-26T10:30:12", "pages": [1, 3], "extra": "drop"},
    ]
    r = _put(env, msgs, None)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["count"] == 2 and j["etag"]
    r2 = _get(env)
    j2 = r2.json()
    assert j2["etag"] == j["etag"]
    assert len(j2["messages"]) == 2
    assert j2["messages"][0] == {"role": "user", "content": "核心贡献？", "ts": "2026-12-26T10:30:00", "selected_text": "原文段落"}
    assert j2["messages"][1] == {"role": "assistant", "content": "**回答**……", "ts": "2026-12-26T10:30:12", "pages": [1, 3]}
    assert "extra" not in j2["messages"][1]
    path = env.fld / ".paper-reader" / "chats" / (env.pid + ".json")
    assert path.is_file(), str(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1 and raw["paper_id"] == env.pid and len(raw["messages"]) == 2


def test_chat_history_extended_fields_and_compaction(env):
    msgs = [
        {"role": "user", "content": "问", "extra_images": [{"page": 2, "id": "img-abcdef0123456789"}, {"page": 0, "id": "bad"}]},
        {"role": "assistant", "content": "答", "reasoning": "思考过程", "model": "mock-model", "effort": "low",
         "usage": {"prompt_tokens": 120, "completion_tokens": 30, "cached_tokens": 100, "reasoning_tokens": 5, "bad": "x"}},
        {"role": "compaction", "content": "摘要正文", "meta": {"summarized": 4, "kept": 2, "reason": "auto", "x": 1}},
    ]
    r = _put(env, msgs, None)
    assert r.status_code == 200, r.text
    got = _get(env).json()["messages"]
    assert got[0]["extra_images"] == [{"page": 2, "id": "img-abcdef0123456789"}]
    assert got[1]["reasoning"] == "思考过程" and got[1]["model"] == "mock-model" and got[1]["effort"] == "low"
    assert got[1]["usage"] == {"prompt_tokens": 120, "completion_tokens": 30, "cached_tokens": 100, "reasoning_tokens": 5}
    assert got[2] == {"role": "compaction", "content": "摘要正文", "ts": got[2]["ts"],
                      "meta": {"summarized": 4, "kept": 2, "reason": "auto"}}


def test_chat_history_defaults_and_truncation(env):
    many = [_msg("user", f"q{i}") for i in range(230)]
    r = _put(env, many, None)
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 200
    got = _get(env).json()["messages"]
    assert len(got) == 200 and got[0]["content"] == "q30" and got[-1]["content"] == "q229"
    assert all(m["ts"] for m in got)
    assert "selected_text" not in got[0] and "pages" not in got[0]
    # 助手消息带空 pages / selected_text 时也规整
    r = _put(env, [_msg("assistant", "a", pages=[1, 1, "3", 0, 2], selected_text=None)], r.json()["etag"])
    assert r.status_code == 200, r.text
    m = _get(env).json()["messages"][0]
    assert m["pages"] == [1, 2]
    assert "selected_text" not in m


def test_chat_history_etag_conflict(env):
    e1 = _put(env, [_msg("user", "one")], None).json()["etag"]
    r = _put(env, [_msg("user", "one"), _msg("assistant", "two")], e1)
    assert r.status_code == 200
    e2 = r.json()["etag"]
    assert e2 != e1
    r = _put(env, [_msg("user", "stale")], e1)
    assert r.status_code == 409
    j = r.json()
    assert j["error"] == "conflict" and j["etag"] == e2
    assert [m["content"] for m in j["messages"]] == ["one", "two"]
    assert _put(env, [_msg("user", "stale")], None).status_code == 409
    assert [m["content"] for m in _get(env).json()["messages"]] == ["one", "two"]
    assert _put(env, [], e2).status_code == 200
    assert _get(env).json()["messages"] == []


def test_chat_history_validation(env):
    etag = _put(env, [_msg()], None).json()["etag"]
    bad_bodies = [
        {"messages": "nope", "base_etag": etag},
        {"base_etag": etag},
        {"messages": [{"role": "system", "content": "x"}], "base_etag": etag},
        {"messages": [{"role": "tool", "content": "x"}], "base_etag": etag},
        {"messages": [{"role": "user"}], "base_etag": etag},
        {"messages": [{"role": "user", "content": 123}], "base_etag": etag},
        {"messages": ["x"], "base_etag": etag},
        {"messages": [{"role": "user", "content": "x", "pages": "1,2"}], "base_etag": etag},
    ]
    for body in bad_bodies:
        r = env.client.put(f"/api/paper/{env.pid}/chat", headers=HDR, json=body)
        assert r.status_code == 400, (body, r.text)
        assert r.json()["error"] == "invalid_chat"
    assert [m["content"] for m in _get(env).json()["messages"]] == ["hi"]
    # 缺 base_etag 字段等价于 null → 冲突
    r = env.client.put(f"/api/paper/{env.pid}/chat", headers=HDR, json={"messages": []})
    assert r.status_code == 409


def test_chat_history_archive_root_and_state_dir(env):
    arc = env.tmp / "ResearchNotes"
    _mkpdf(arc / "papers" / "Alpha" / "paper.pdf", b"%PDF-1.4 arch" + b"2" * 40)
    r = env.client.put("/api/config", headers=HDR, json=_config([_archive_root("arc", arc), _folder_root("fld", env.fld)]))
    assert r.status_code == 200, r.text
    pid = next(x["id"] for x in env.client.get("/api/library").json()["items"] if x["source"] == "archive")
    assert _put(env, [_msg("user", "arc")], None, pid=pid).status_code == 200
    assert (arc / ".paper-reader" / "chats" / (pid + ".json")).is_file()
    # state_dir 覆盖
    sd = env.tmp / "custom-state"
    fld_cfg = _folder_root("fld", env.fld)
    fld_cfg["state_dir"] = str(sd)
    r = env.client.put("/api/config", headers=HDR, json=_config([fld_cfg]))
    assert r.status_code == 200, r.text
    assert _put(env, [_msg("user", "sd")], None).status_code == 200
    assert (sd / "chats" / (env.pid + ".json")).is_file()


def test_chat_history_state_fallback_unwritable(env):
    blocker = env.fld / ".paper-reader"
    blocker.write_text("not a dir", encoding="utf-8")
    r = _put(env, [_msg("user", "fallback")], None)
    assert r.status_code == 200, r.text
    fallback = env.cfg_dir / "state" / "fld" / "chats" / (env.pid + ".json")
    assert fallback.is_file(), str(fallback)
    assert [m["content"] for m in _get(env).json()["messages"]] == ["fallback"]


def test_chat_history_404_and_csrf(env):
    assert env.client.get("/api/paper/fld__fld__nope/chat").status_code == 404
    assert env.client.put("/api/paper/fld__fld__nope/chat", headers=HDR, json={"messages": [], "base_etag": None}).status_code == 404
    r = env.client.put(f"/api/paper/{env.pid}/chat", json={"messages": [], "base_etag": None})
    assert r.status_code == 403
    r = env.client.post("/api/chat", json=_chat_body())
    assert r.status_code == 403


def test_chat_unconfigured(env):
    r = _chat(env.client, _chat_body())
    assert r.status_code == 400
    j = r.json()
    assert j["error"] == "llm_not_configured"
    assert j["message"] == NOT_CONFIGURED_MSG


def test_chat_unconfigured_takes_precedence_over_empty(llm, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    r = _chat(llm.client, _chat_body(question="   "))
    assert r.status_code == 400 and r.json()["error"] == "llm_not_configured"


def test_chat_empty_question(llm):
    r = _chat(llm.client, _chat_body(question="  \n "))
    assert r.status_code == 400 and r.json()["error"] == "empty"
    assert llm.llm.requests == []


def test_chat_stream_ok(llm):
    history = []
    for i in range(14):
        history.append({"role": "user" if i % 2 == 0 else "assistant", "content": f"h{i}"})
    history.append({"role": "system", "content": "should be dropped"})
    history.append({"role": "user", "content": "x" * 5000})
    long_context = "【第 1 页】\n" + ("A" * 15000) + "\n\n【第 3 页】\n" + ("B" * 15000)
    body = _chat_body(question="  " + ("问" * 4500) + "  ", context=long_context,
                      selected_text="选中的原文", history=history)
    r = _chat(llm.client, body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    events = _sse_events(r)
    types = [e["type"] for e in events]
    assert types[0] == "meta" and types[-1] == "done"
    meta = events[0]
    assert meta["model"] == "mock-model"
    assert meta["paper_pages"] == [1, 3] and meta["bundle"] is False
    assert meta["context_window"] == 262144 and meta["auto_compact_at"] == 235929
    assert meta["will_compact"] is False
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert deltas == "你好，世界"
    assert events[-1]["chars"] == len("你好，世界")
    assert events[-1]["usage"] is None and events[-1]["context_source"] == "estimate"
    # 上游请求校验：system → 论文 → 固定确认 → 完整历史 → 新问题
    assert len(llm.llm.requests) == 1
    payload = llm.llm.requests[0]
    assert payload["model"] == "mock-model" and payload["stream"] is True
    assert "temperature" not in payload
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["prompt_cache_options"] == {"mode": "implicit", "ttl": "5m"}
    msgs = payload["messages"]
    assert msgs[0]["role"] == "system" and "学术论文精读助手" in msgs[0]["content"]
    paper_msg = msgs[1]
    assert paper_msg["role"] == "user"
    assert paper_msg["content"].startswith("论文标题：Attention Test\n\n=== 论文内容（按页标注）===\n【第 1 页】")
    assert paper_msg["content"].count("=== 论文内容结束 ===") == 1
    assert len(paper_msg["content"]) == len(long_context) + len("论文标题：Attention Test\n\n=== 论文内容（按页标注）===\n") + len("\n=== 论文内容结束 ===")
    assert msgs[2]["role"] == "assistant"
    hist = msgs[3:-1]
    assert len(hist) == 15  # 不再截断到 12 条
    assert hist[-1]["content"] == "x" * 5000
    assert all(m["role"] in ("user", "assistant") for m in hist)
    assert hist[0]["content"] == "h0"
    user = msgs[-1]
    assert user["role"] == "user"
    content = user["content"]
    assert content == "【用户选中的原文】\n选中的原文\n\n【用户问题】\n" + "问" * 4000
    # 问答不写翻译缓存
    assert not llm.server.CACHE_DB.exists() or llm.server._cache_get("x") is None


def test_chat_stream_without_selected_or_pages(llm):
    body = _chat_body(context="no page headings here", selected_text="", title="", history=[])
    r = _chat(llm.client, body)
    events = _sse_events(r)
    meta = events[0]
    assert meta["paper_pages"] == []
    msgs = llm.llm.requests[0]["messages"]
    paper_msg = msgs[1]["content"]
    assert "论文标题：\n" in paper_msg or "论文标题：（未命名）" in paper_msg
    user = msgs[-1]["content"]
    assert "用户选中的原文" not in user and user == "" or "用户问题" not in user





def test_chat_stream_reasoning_effort_retry(llm, monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "high")
    llm.llm.mode = "reject_effort"
    r = _chat(llm.client, _chat_body())
    events = _sse_events(r)
    assert events[0]["type"] == "meta" and events[-1]["type"] == "done"
    assert len(llm.llm.requests) == 2
    assert llm.llm.requests[0].get("reasoning_effort") == "high"
    assert "reasoning_effort" not in llm.llm.requests[1]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "你好，世界"


def test_chat_stream_upstream_error(llm):
    llm.llm.mode = "error500"
    r = _chat(llm.client, _chat_body())
    events = _sse_events(r)
    assert events[0]["type"] == "meta"
    err = [e for e in events if e["type"] == "error"]
    assert len(err) == 1 and "HTTP 500" in err[0]["message"]


def test_chat_stream_unreachable(llm, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(llm.server, "_sleep", _no_sleep)
    r = _chat(llm.client, _chat_body())
    events = _sse_events(r)
    err = [e for e in events if e["type"] == "error"]
    assert len(err) == 1 and "网络错误" in err[0]["message"]


async def _no_sleep(seconds: float) -> None:
    return None


def test_translate_still_streams_and_caches(llm):
    body = {"text": "Hello world.", "paper_id": None, "title": "Test", "page": 1}
    r = llm.client.post("/api/translate", headers=HDR, json=body)
    assert r.status_code == 200, r.text
    events = _sse_events(r)
    assert events[0] == {"type": "meta", "cached": False, "model": "mock-model"}
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "你好，世界"
    assert events[-1] == {"type": "done", "chars": len("你好，世界")}
    req = llm.llm.requests[0]
    assert req["messages"][0]["role"] == "system" and "翻译" in req["messages"][0]["content"]
    r2 = llm.client.post("/api/translate", headers=HDR, json=body)
    events2 = _sse_events(r2)
    assert events2[0]["cached"] is True
    assert "".join(e["text"] for e in events2 if e["type"] == "delta") == "你好，世界"
    assert len(llm.llm.requests) == 1


# --------------------------------------------------------------------------- 新 AI 底层能力测试
import base64 as _b64  # noqa: E402

PNG_DATA_URL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
PNG_BYTES = _b64.b64decode(PNG_DATA_URL.split(",", 1)[1])


def _set_ai(env, **ai):
    cfg = _config([_folder_root("fld", env.fld)])
    cfg["ai"] = ai
    r = env.client.put("/api/config", headers=HDR, json=cfg)
    assert r.status_code == 200, r.text
    return r


def _upload_bundle(env, pages, figures=(), sig="sig-1"):
    body = {"sig": sig, "page_count": len(pages), "pages": [{"n": n, "text": t} for n, t in pages],
            "figures": [{"n": n, "data_url": PNG_DATA_URL} for n in figures]}
    return env.client.post(f"/api/paper/{env.pid}/ai-context", headers=HDR, json=body)


def test_ai_context_bundle_roundtrip(env):
    r = env.client.get(f"/api/paper/{env.pid}/ai-context")
    assert r.status_code == 200 and r.json() == {"ready": False}
    r = _upload_bundle(env, [(1, "Page one text"), (2, "Figure page text"), (3, "Conclusion")], figures=[2])
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["sig"] == "sig-1" and j["page_count"] == 3 and j["figure_pages"] == [2]
    assert j["has_text"] is True and j["images_bytes"] == len(PNG_BYTES)
    assert j["chars"] == len("Page one text") + len("Figure page text") + len("Conclusion")
    info = env.client.get(f"/api/paper/{env.pid}/ai-context").json()
    assert info["ready"] is True and info["sig"] == "sig-1" and info["figure_pages"] == [2]
    # 重新上传（无图表页）：旧图片文件应被清理
    r = _upload_bundle(env, [(1, "Only text")], figures=[], sig="sig-2")
    assert r.status_code == 200 and r.json()["figure_pages"] == []
    img_dir = env.fld / ".paper-reader" / "ai-context"
    leftovers = [p.name for p in img_dir.iterdir() if p.name.endswith((".jpg", ".png", ".webp"))]
    assert leftovers == []
    assert env.client.get(f"/api/paper/{env.pid}/ai-context").json()["sig"] == "sig-2"


def test_ai_context_bundle_validation(env):
    bad = [
        {"sig": "", "page_count": 1, "pages": [], "figures": []},
        {"sig": "s", "page_count": 0, "pages": [], "figures": []},
        {"sig": "s", "page_count": 2, "pages": [{"n": 3, "text": "x"}], "figures": []},
        {"sig": "s", "page_count": 2, "pages": [{"n": 1, "text": 1}], "figures": []},
        {"sig": "s", "page_count": 2, "pages": [{"n": 1, "text": "a"}, {"n": 1, "text": "b"}], "figures": []},
        {"sig": "s", "page_count": 2, "pages": [], "figures": [{"n": 1, "data_url": "http://x/y.png"}]},
        {"sig": "s", "page_count": 2, "pages": [], "figures": [{"n": 9, "data_url": PNG_DATA_URL}]},
    ]
    for body in bad:
        r = env.client.post(f"/api/paper/{env.pid}/ai-context", headers=HDR, json=body)
        assert r.status_code == 400, (body, r.text)
    assert env.client.get(f"/api/paper/{env.pid}/ai-context").json()["ready"] is False
    r = env.client.post("/api/paper/arc__nope/ai-context", headers=HDR, json=bad[0])
    assert r.status_code == 404


def test_chat_with_bundle_full_text_and_images(llm):
    r = _upload_bundle(llm, [(1, "Intro text about looping"), (2, "Method details"), (3, "Results and figure")], figures=[3])
    assert r.status_code == 200, r.text
    body = _chat_body(paper_id=llm.pid, context="", question="这篇论文的局限是什么？", history=[])
    events = _sse_events(_chat(llm.client, body))
    meta = events[0]
    assert meta["bundle"] is True and meta["page_count"] == 3
    assert meta["paper_pages"] == [1, 2, 3] and meta["figure_pages"] == [3]
    msgs = llm.llm.requests[0]["messages"]
    paper = msgs[1]["content"]
    assert isinstance(paper, list)
    assert [p["type"] for p in paper] == ["text", "text", "image_url", "text"]
    text = paper[0]["text"]
    assert "【第 1 页】\nIntro text about looping" in text
    assert "【第 2 页】\nMethod details" in text and "【第 3 页】\nResults and figure" in text
    assert paper[1]["text"] == "【第 3 页图像】"
    assert paper[2]["image_url"]["url"] == PNG_DATA_URL
    assert paper[3]["text"].startswith("\n=== 论文内容结束 ===")
    assert "论文标题" not in text


def test_chat_bundle_send_figures_off(llm):
    _upload_bundle(llm, [(1, "Page one"), (2, "Page two")], figures=[2])
    _set_ai(llm, send_figures=False)
    events = _sse_events(_chat(llm.client, _chat_body(paper_id=llm.pid, context="", history=[])))
    assert events[0]["bundle"] is True and events[0]["figure_pages"] == [2]
    paper = llm.llm.requests[0]["messages"][1]["content"]
    assert isinstance(paper, str) and "【第 2 页】\nPage two" in paper
    assert "【第 2 页图像】" not in paper


def test_chat_extra_image_attached(llm):
    r = llm.client.post(f"/api/paper/{llm.pid}/ai-image", headers=HDR, json={"page": 5, "data_url": PNG_DATA_URL})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["id"].startswith("img-") and j["page"] == 5
    img_id = j["id"]
    body = _chat_body(paper_id=llm.pid, question="解释这张图", extra_images=[{"page": 5, "id": img_id}], history=[])
    events = _sse_events(_chat(llm.client, body))
    assert events[-1]["type"] == "done"
    user = llm.llm.requests[0]["messages"][-1]
    assert isinstance(user["content"], list)
    assert user["content"][0] == {"type": "text", "text": "解释这张图"}
    assert user["content"][1] == {"type": "text", "text": "【第 5 页图像】"}
    assert user["content"][2]["type"] == "image_url"
    assert user["content"][2]["image_url"]["url"] == PNG_DATA_URL
    # 历史中的同一条用户消息（带 extra_images）下一轮会重发同一份图像，保持前缀稳定
    history = [{"role": "user", "content": "解释这张图", "extra_images": [{"page": 5, "id": img_id}]},
               {"role": "assistant", "content": "这是……"}]
    events2 = _sse_events(_chat(llm.client, _chat_body(paper_id=llm.pid, question="继续", history=history)))
    assert events2[-1]["type"] == "done"
    hist_user = llm.llm.requests[1]["messages"][-3]
    assert hist_user["content"][0] == {"type": "text", "text": "解释这张图"}
    assert hist_user["content"][2]["image_url"]["url"] == PNG_DATA_URL
    bad = llm.client.post(f"/api/paper/{llm.pid}/ai-image", headers=HDR, json={"page": 0, "data_url": PNG_DATA_URL})
    assert bad.status_code == 400


def test_chat_reasoning_passthrough_and_cache_reset(llm):
    history = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答", "reasoning": "内部推理", "model": "mock-model", "effort": "low"},
    ]
    events = _sse_events(_chat(llm.client, _chat_body(history=history)))
    assert events[0]["cache_reset"] is False
    msgs = llm.llm.requests[0]["messages"]
    hist_assistant = [m for m in msgs if m["role"] == "assistant"][1]
    assert hist_assistant["content"] == "第一答" and hist_assistant["reasoning_content"] == "内部推理"
    # 换模型后：提示缓存重建，且不携带旧模型的 reasoning_content
    history[1]["model"] = "old-model"
    events = _sse_events(_chat(llm.client, _chat_body(history=history)))
    assert events[0]["cache_reset"] is True
    msgs = llm.llm.requests[1]["messages"]
    hist_assistant = [m for m in msgs if m["role"] == "assistant"][1]
    assert "reasoning_content" not in hist_assistant


def test_chat_reasoning_content_rejected_fallback(llm):
    llm.llm.mode = "reject_reasoning_content"
    history = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答", "reasoning": "内部推理", "model": "mock-model", "effort": ""},
    ]
    events = _sse_events(_chat(llm.client, _chat_body(history=history)))
    assert events[-1]["type"] == "done"
    assert len(llm.llm.requests) == 2
    assert "reasoning_content" in [m for m in llm.llm.requests[0]["messages"] if m["role"] == "assistant"][1]
    assert all("reasoning_content" not in m for m in llm.llm.requests[1]["messages"])


def test_chat_usage_and_context_fields(llm):
    llm.llm.usage = {"prompt_tokens": 5000, "completion_tokens": 120, "total_tokens": 5120,
                     "prompt_tokens_details": {"cached_tokens": 4096},
                     "completion_tokens_details": {"reasoning_tokens": 40}}
    events = _sse_events(_chat(llm.client, _chat_body(history=[])))
    done = events[-1]
    assert done["usage"] == {"prompt_tokens": 5000, "completion_tokens": 120, "total_tokens": 5120,
                             "cached_tokens": 4096, "reasoning_tokens": 40}
    assert done["context_tokens"] == 5120 and done["context_source"] == "usage"
    assert done["context_percent"] == 2.0
    assert done["model"] == "mock-model"
    # GET chat 以最后一条 assistant 的真实 usage 计算上下文用量
    _put(llm, [{"role": "user", "content": "q"},
               {"role": "assistant", "content": "a", "usage": {"prompt_tokens": 5000, "completion_tokens": 120}}], None)
    ctx = _get(llm).json()["context"]
    assert ctx["context_tokens"] == 5120 and ctx["source"] == "usage" and ctx["context_percent"] == 2.0


def test_chat_cache_options_rejected_retry(llm):
    llm.llm.mode = "reject_cache"
    events = _sse_events(_chat(llm.client, _chat_body()))
    assert events[-1]["type"] == "done"
    assert len(llm.llm.requests) == 2
    assert "prompt_cache_options" in llm.llm.requests[0]
    assert "prompt_cache_options" not in llm.llm.requests[1]
    assert llm.llm.requests[1]["stream_options"] == {"include_usage": True}


def _long_history(pairs: int, chars: int = 3000) -> list[dict]:
    msgs = []
    for i in range(pairs):
        msgs.append({"role": "user", "content": f"问题{i} " + ("长" * chars)})
        msgs.append({"role": "assistant", "content": f"回答{i} " + ("答" * chars)})
    return msgs


def test_chat_auto_compaction(llm):
    _set_ai(llm, context_window=8192, auto_compact_ratio=0.9, send_figures=True)
    history = _long_history(6)
    events = _sse_events(_chat(llm.client, _chat_body(history=history)))
    types = [e["type"] for e in events]
    assert types[0] == "meta" and "compaction" in types and types[-1] == "done"
    meta = events[0]
    assert meta["will_compact"] is True and meta["context_window"] == 8192 and meta["auto_compact_at"] == 7372
    comp = next(e for e in events if e["type"] == "compaction")
    assert comp["reason"] == "auto" and comp["summary"] == "对话摘要"
    assert comp["summarized"] == 10 and comp["kept"] == 2 and comp["at_index"] == 10
    assert len(llm.llm.requests) == 2
    summary_req = llm.llm.requests[0]["messages"]
    assert summary_req[0]["role"] == "system" and "交接摘要" in summary_req[0]["content"]
    assert "问题0" in summary_req[-1]["content"] and "回答4" in summary_req[-1]["content"]
    main_msgs = llm.llm.requests[1]["messages"]
    # system → 论文 → 固定确认 → 摘要(user) → 保留的最近 2 条 → 新问题
    summary_msg = main_msgs[3]
    assert summary_msg["role"] == "user"
    assert summary_msg["content"] == "【此前对话摘要（系统自动压缩生成，不是用户新问题）】\n对话摘要"
    assert main_msgs[4]["content"].startswith("问题5 ") and main_msgs[5]["content"].startswith("回答5 ")
    assert main_msgs[-1]["role"] == "user" and main_msgs[-1]["content"] == "核心贡献是什么？"
    assert "问题0" not in json.dumps(main_msgs, ensure_ascii=False)


def test_chat_manual_compact(llm):
    history = _long_history(8)
    r = llm.client.post(f"/api/paper/{llm.pid}/chat/compact", headers=HDR,
                        json={"history": history, "focus": "只保留方法部分"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["compaction"]["reason"] == "manual" and j["compaction"]["summary"] == "对话摘要"
    assert j["compaction"]["summarized"] == 8 and j["compaction"]["kept"] == 8
    assert j["compaction"]["at_index"] == 8
    msgs = j["messages"]
    assert len(msgs) == 17
    comp = msgs[8]
    assert comp["role"] == "compaction" and comp["meta"] == {"summarized": 8, "kept": 8, "reason": "manual",
                                                             "focus": "只保留方法部分"}
    assert msgs[7]["role"] == "assistant" and msgs[9]["role"] == "user" and msgs[-1]["role"] == "assistant"
    req = llm.llm.requests[0]["messages"]
    assert "交接摘要" in req[0]["content"]
    assert "只保留方法部分" in req[-1]["content"] and "问题0" in req[-1]["content"]
    # 结果可保存并回读
    r2 = _put(llm, msgs, None)
    assert r2.status_code == 200, r2.text
    assert _get(llm).json()["messages"][8]["role"] == "compaction"
    # 太短
    r3 = llm.client.post(f"/api/paper/{llm.pid}/chat/compact", headers=HDR,
                         json={"history": [{"role": "user", "content": "q"}]})
    assert r3.status_code == 400 and r3.json()["error"] == "nothing_to_compact"


def test_chat_context_overflow_compacts_and_retries(llm):
    llm.llm.mode = "overflow_once"
    history = [{"role": "user", "content": "第一问"}, {"role": "assistant", "content": "第一答"},
               {"role": "user", "content": "第二问"}, {"role": "assistant", "content": "第二答"}]
    events = _sse_events(_chat(llm.client, _chat_body(history=history)))
    types = [e["type"] for e in events]
    assert types[0] == "meta" and "compaction" in types and types[-1] == "done"
    comp = next(e for e in events if e["type"] == "compaction")
    assert comp["reason"] == "auto" and comp["summarized"] == 2 and comp["kept"] == 2
    # 请求：主回答(超限) → 摘要调用 → 主回答重试
    assert len(llm.llm.requests) == 3
    assert "交接摘要" in llm.llm.requests[1]["messages"][0]["content"]


def test_chat_overflow_without_history_errors(llm):
    llm.llm.mode = "overflow"
    events = _sse_events(_chat(llm.client, _chat_body(history=[])))
    errs = [e for e in events if e["type"] == "error"]
    assert len(errs) == 1 and "maximum context length" in errs[0]["message"]
