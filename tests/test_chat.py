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
                if outer.mode == "error500":
                    self._send_json(500, {"error": {"message": "boom"}})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                for c in outer.chunks:
                    line = "data: " + json.dumps({"choices": [{"delta": {"content": c}}]}, ensure_ascii=False) + "\n\n"
                    self.wfile.write(line.encode("utf-8"))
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
    assert j == {"version": 1, "paper_id": env.pid, "messages": [], "etag": None}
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
    assert meta["pages"] == [1, 3]
    assert meta["context_chars"] == 20000
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert deltas == "你好，世界"
    assert events[-1]["chars"] == len("你好，世界")
    # 上游请求校验
    assert len(llm.llm.requests) == 1
    payload = llm.llm.requests[0]
    assert payload["model"] == "mock-model" and payload["stream"] is True
    assert "temperature" not in payload
    msgs = payload["messages"]
    assert msgs[0]["role"] == "system"
    assert "只依据下面提供的论文内容回答" in msgs[0]["content"]
    assert "（第 3 页）" in msgs[0]["content"]
    hist = msgs[1:-1]
    assert len(hist) == 12
    assert hist[-1]["content"] == "x" * 4000
    assert all(m["role"] in ("user", "assistant") for m in hist)
    assert hist[0]["content"] == "h3"
    user = msgs[-1]
    assert user["role"] == "user"
    content = user["content"]
    assert content.startswith("论文标题：Attention Test\n\n=== 论文内容（按页标注）===\n【第 1 页】")
    assert content.count("=== 论文内容结束 ===") == 1
    assert "用户选中的原文：\n选中的原文" in content
    assert content.endswith("用户问题：" + "问" * 4000)
    assert len(content) <= 20000 + 4000 + 4000 + 200
    # 问答不写翻译缓存
    assert not llm.server.CACHE_DB.exists() or llm.server._cache_get("x") is None


def test_chat_stream_without_selected_or_pages(llm):
    body = _chat_body(context="no page headings here", selected_text="", title="", history=[])
    r = _chat(llm.client, body)
    events = _sse_events(r)
    meta = events[0]
    assert meta["pages"] == [] and meta["context_chars"] == len("no page headings here")
    user = llm.llm.requests[0]["messages"][-1]["content"]
    assert "论文标题：\n" in user or "论文标题：（未命名）" in user
    assert "用户选中的原文" not in user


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
