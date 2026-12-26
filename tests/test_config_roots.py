"""S1 测试：配置体系、多根扫描、笔记匹配/绑定、资产基准与配置接口。"""
from __future__ import annotations

import hashlib
import json
import os
import stat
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


def _mkpdf(path: Path, content: bytes = b"%PDF-1.4 test") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _folder_root(root_id: str, path: Path, notes_dir: Path | None = None, note_mode: str = "mirror",
                 recursive: bool = True, group_by: str = "folder") -> dict:
    return {
        "id": root_id, "type": "folder", "name": root_id.title(), "path": str(path), "enabled": True,
        "group_by": group_by, "recursive": recursive,
        "notes_dir": str(notes_dir) if notes_dir else None, "note_mode": note_mode, "state_dir": None,
    }


def _archive_root(root_id: str, path: Path) -> dict:
    return {
        "id": root_id, "type": "archive", "name": path.name, "path": str(path), "enabled": True,
        "group_by": "category", "recursive": True, "notes_dir": None, "note_mode": None, "state_dir": None,
    }


def _config(roots: list[dict], **extra) -> dict:
    cfg = {
        "version": 1, "port": 8787, "roots": roots, "note_template": "# {title} 阅读笔记\n\n",
        "import": {"max_mb": 200, "arxiv_enabled": True},
        "notion": {"enabled": False, "publish_script": None},
    }
    cfg.update(extra)
    return cfg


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
    try:
        yield SimpleNamespace(server=server, client=client, home=home, cfg_dir=cfg_dir, tmp=tmp_path)
    finally:
        (server.CONFIG_DIR, server.KIMI_ENV, server.LLM_ENV, server.CONFIG_FILE,
         server.CACHE_DB, server._CONFIG_ERROR) = orig


def _lib(env) -> dict[str, dict]:
    r = env.client.get("/api/library")
    assert r.status_code == 200
    return {x["id"]: x for x in r.json()["items"]}


def _save_config(env, roots, **extra):
    r = env.client.put("/api/config", headers=HDR, json=_config(roots, **extra))
    assert r.status_code == 200, r.text
    return r.json()


def _write_config(env, roots, **extra):
    """直接写 config.json（用于保留 id archive/loose 的兼容场景）。"""
    (env.cfg_dir / "config.json").write_text(json.dumps(_config(roots, **extra), ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- config seeding
def test_legacy_env_seeds_config_without_llm(env, monkeypatch):
    arch = env.tmp / "ResearchNotes"
    loose = env.tmp / "paper_reading"
    alpha = arch / "papers" / "Alpha"
    _mkpdf(alpha / "paper.pdf")
    (alpha / "Alpha.md").write_text("# Alpha\n", encoding="utf-8")
    loose.mkdir(parents=True)
    _mkpdf(loose / "Loose1.pdf", b"%PDF-1.4 loose1" + b"2" * 30)
    pub = env.tmp / "publish.py"
    pub.write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setenv("PAPER_READER_ARCHIVE", str(arch))
    monkeypatch.setenv("PAPER_READER_LOOSE", str(loose))
    monkeypatch.setenv("PAPER_READER_PUBLISH_SCRIPT", str(pub))

    lib = _lib(env)
    raw = json.loads((env.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert raw["legacy_seeded"] is True and "llm" not in raw
    assert [r["id"] for r in raw["roots"]] == ["archive", "loose"]
    assert raw["notion"]["enabled"] is True and raw["notion"]["publish_script"] == str(pub)
    assert "arc__Alpha" in lib
    loose_id = "pdf__" + hashlib.sha256(b"Loose1.pdf").hexdigest()[:12]
    assert lib[loose_id]["source"] == "loose" and lib[loose_id]["root_id"] == "loose"
    h = env.client.get("/api/health").json()
    assert h["counts"]["archive"] == 1 and h["counts"]["loose"] == 1
    assert h["setup_required"] is False
    assert h["archive_root"] == str(arch) and h["loose_root"] == str(loose)
    assert h["notion_enabled"] is True
    assert h["kimi_configured"] is False and h["llm_configured"] is False


def test_fresh_user_setup_required_and_skip(env):
    h = env.client.get("/api/health").json()
    assert h["setup_required"] is True and h["counts"]["total"] == 0
    assert not (env.cfg_dir / "config.json").exists()
    r = env.client.put("/api/config", headers=HDR, json=_config([]))
    assert r.status_code == 200 and r.json()["config"]["roots"] == []
    assert (env.cfg_dir / "config.json").is_file()
    assert env.client.get("/api/health").json()["setup_required"] is False
    # POST 需要 CSRF 头
    assert env.client.post("/api/rescan").status_code == 403


def test_wizard_create_dirs_and_auto_root_id(env):
    papers = env.tmp / "PaperReader" / "papers"
    notes = env.tmp / "PaperReader" / "notes"
    cfg = _config([{"id": "", "type": "folder", "name": "Papers", "path": str(papers), "enabled": True,
                    "group_by": "folder", "recursive": True, "notes_dir": str(notes),
                    "note_mode": "mirror", "state_dir": None}], onboarding_done=True)
    r = env.client.put("/api/config", headers=HDR, json={**cfg, "create_dirs": True})
    assert r.status_code == 200, r.text
    rid = r.json()["config"]["roots"][0]["id"]
    assert rid.startswith("fld-") and rid not in ("archive", "loose")
    assert papers.is_dir() and notes.is_dir()
    assert r.json()["warnings"] == []
    assert r.json()["config"]["onboarding_done"] is True


def test_config_put_validation(env):
    base = env.tmp / "base"
    base.mkdir()
    notes = env.tmp / "notes"
    notes.mkdir()
    c = env.client
    # 重复路径
    roots = [_folder_root("r1", base, notes), _folder_root("r2", base, notes)]
    r = c.put("/api/config", headers=HDR, json=_config(roots))
    assert r.status_code == 400 and r.json()["error"] == "duplicate_root_path"
    # 镜像缺笔记目录
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", base, None)]))
    assert r.status_code == 400 and r.json()["error"] == "notes_dir_required"
    # 非法枚举
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", base, notes, note_mode="x")]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_note_mode"
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", base, notes, group_by="x")]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_group_by"
    r = c.put("/api/config", headers=HDR, json=_config([{"id": "r1", "type": "weird", "path": str(base)}]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_root_type"
    # 越界数值
    r = c.put("/api/config", headers=HDR, json={**_config([_folder_root("r1", base, notes)]), "import": {"max_mb": 0, "arxiv_enabled": True}})
    assert r.status_code == 400 and r.json()["error"] == "invalid_max_mb"
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", base, notes)], port=70000))
    assert r.status_code == 400 and r.json()["error"] == "invalid_port"
    # 重复 id
    roots = [_folder_root("r1", base, notes), _folder_root("r1", env.tmp / "b2", notes)]
    (env.tmp / "b2").mkdir()
    r = c.put("/api/config", headers=HDR, json=_config(roots))
    assert r.status_code == 400 and r.json()["error"] == "duplicate_root_id"
    # 保留 id 不允许新建
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("archive", base, notes)]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_root_id"
    # 相对路径
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", Path("rel/dir"), notes)]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_path"
    # 缺失目录允许保存但给出警告
    missing = env.tmp / "missing_dir"
    r = c.put("/api/config", headers=HDR, json=_config([_folder_root("r1", missing, notes)]))
    assert r.status_code == 200
    assert any("不存在" in w for w in r.json()["warnings"])
    got = c.get("/api/config").json()
    assert got["config"]["roots"][0]["path"] == str(missing)


def test_corrupt_config_backed_up_and_reseeded(env):
    (env.cfg_dir / "config.json").write_text("{not json", encoding="utf-8")
    h = env.client.get("/api/health").json()
    assert h["setup_required"] is True
    assert "config_error" in h
    backups = list(env.cfg_dir.glob("config.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{not json"
    # 非法结构同样按损坏处理
    (env.cfg_dir / "config.json").write_text(json.dumps({"roots": "bad"}), encoding="utf-8")
    h2 = env.client.get("/api/health").json()
    assert h2["setup_required"] is True and "config_error" in h2


# --------------------------------------------------------------------------- LLM config
def test_llm_config_priority_and_key_isolation(env):
    s = env.server
    c = env.client
    r = c.get("/api/config").json()
    assert r["effective_llm"] == {"base_url": s.KIMI_DEFAULT_BASE, "model": s.KIMI_DEFAULT_MODEL,
                                  "reasoning_effort": s.KIMI_DEFAULT_EFFORT}
    assert r["llm_key_configured"] is False and r["llm_key_source"] is None
    # 保存 llm 配置
    r = c.put("/api/config/llm", headers=HDR, json={
        "base_url": "https://example.test/v1/", "model": "m1", "reasoning_effort": "high", "api_key": "sk-test-123",
    })
    assert r.status_code == 200, r.text
    body_text = r.text
    assert "sk-test-123" not in body_text
    data = r.json()
    assert data["llm_key_configured"] is True and data["llm_key_source"] == "llm.env"
    assert data["effective_llm"] == {"base_url": "https://example.test/v1", "model": "m1", "reasoning_effort": "high"}
    env_file = env.cfg_dir / "llm.env"
    assert env_file.is_file() and stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert "sk-test-123" in env_file.read_text(encoding="utf-8")
    raw = json.loads((env.cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert raw["llm"] == {"base_url": "https://example.test/v1", "model": "m1", "reasoning_effort": "high"}
    assert "sk-test-123" not in (env.cfg_dir / "config.json").read_text(encoding="utf-8")
    assert "sk-test-123" not in c.get("/api/config").text
    # 环境变量优先于文件
    runner = __import__("pytest").MonkeyPatch()
    try:
        runner.setenv("LLM_API_KEY", "sk-env")
        runner.setenv("LLM_MODEL", "m-env")
        data = c.get("/api/config").json()
        assert data["llm_key_source"] == "env"
        assert data["effective_llm"]["model"] == "m-env"
        assert data["effective_llm"]["base_url"] == "https://example.test/v1"
    finally:
        runner.undo()
    # 清除 key 但保留文件其他行
    env_file.write_text(env_file.read_text(encoding="utf-8") + "OTHER=keep\n", encoding="utf-8")
    r = c.put("/api/config/llm", headers=HDR, json={"clear_key": True})
    assert r.status_code == 200 and r.json()["llm_key_configured"] is False
    text = env_file.read_text(encoding="utf-8")
    assert "sk-test-123" not in text and "OTHER=keep" in text
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_load_kimi_config_alias_and_fallback_order(env, monkeypatch):
    s = env.server
    assert s.load_kimi_config is s.load_llm_config
    s.CONFIG_FILE.write_text(json.dumps(_config([], llm={
        "base_url": "https://cfg/v1", "model": "cfg-model", "reasoning_effort": ""})), encoding="utf-8")
    s.LLM_ENV.write_text("LLM_API_KEY=file-llm-key\nLLM_MODEL=llm-file-model\n", encoding="utf-8")
    s.KIMI_ENV.write_text("KIMI_API_KEY=kimi-file-key\nKIMI_BASE_URL=https://kimi-file/v1\nKIMI_MODEL=kimi-file-model\n",
                          encoding="utf-8")
    cfg = s.load_llm_config()
    assert cfg["api_key"] == "file-llm-key" and cfg["key_source"] == "llm.env"
    assert cfg["base_url"] == "https://cfg/v1"
    assert cfg["model"] == "cfg-model"
    assert cfg["effort"] == ""  # config 里显式的空值表示不发送 reasoning_effort
    monkeypatch.setenv("KIMI_MODEL", "env-kimi-model")
    assert s.load_llm_config()["model"] == "env-kimi-model"
    monkeypatch.setenv("LLM_MODEL", "env-llm-model")
    assert s.load_llm_config()["model"] == "env-llm-model"
    monkeypatch.setenv("LLM_API_KEY", "env-key")
    cfg2 = s.load_llm_config()
    assert cfg2["api_key"] == "env-key" and cfg2["key_source"] == "env"
    # 去掉 config.llm 后回落到 llm.env / kimi.env / 默认值
    monkeypatch.delenv("LLM_API_KEY")
    monkeypatch.delenv("LLM_MODEL")
    monkeypatch.delenv("KIMI_MODEL")
    s.CONFIG_FILE.write_text(json.dumps(_config([])), encoding="utf-8")
    cfg3 = s.load_llm_config()
    assert cfg3["base_url"] == "https://kimi-file/v1"
    assert cfg3["model"] == "llm-file-model"
    assert cfg3["api_key"] == "file-llm-key"
    s.LLM_ENV.unlink()
    cfg4 = s.load_llm_config()
    assert cfg4["api_key"] == "kimi-file-key" and cfg4["key_source"] == "kimi.env"
    s.KIMI_ENV.unlink()
    cfg5 = s.load_llm_config()
    assert cfg5["api_key"] == "" and cfg5["base_url"] == s.KIMI_DEFAULT_BASE


class _MockChat(BaseHTTPRequestHandler):
    calls: list[dict] = []
    status = 200

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        _MockChat.calls.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        self.send_response(_MockChat.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"id":"secret-response-body"}')


def test_test_llm_endpoint(env):
    _MockChat.calls = []
    _MockChat.status = 200
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockChat)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        c = env.client
        r = c.post("/api/config/test-llm", headers=HDR, json={"base_url": base, "model": "mm", "api_key": "sk-x"})
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["status"] == 200 and isinstance(j["latency_ms"], int)
        assert "secret" not in r.text
        call = _MockChat.calls[-1]
        assert call["path"] == "/v1/chat/completions" and call["auth"] == "Bearer sk-x"
        assert call["body"]["model"] == "mm" and call["body"]["stream"] is False
        assert call["body"]["max_tokens"] == 16
        _MockChat.status = 401
        j2 = c.post("/api/config/test-llm", headers=HDR, json={"base_url": base, "api_key": "sk-x"}).json()
        assert j2["ok"] is False and j2["status"] == 401
        j3 = c.post("/api/config/test-llm", headers=HDR, json={}).json()
        assert j3["ok"] is False and "Key" in j3["message"]
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------------------------------- folder roots / note matching
def test_folder_root_scan_ids_and_skip_rules(env):
    root = env.tmp / "papers"
    notes = env.tmp / "notes"
    _mkpdf(root / "a.pdf")
    _mkpdf(root / "cv" / "attention.pdf")
    _mkpdf(root / "cv" / "notes.txt")
    _mkpdf(root / ".hidden" / "hidden.pdf")
    _mkpdf(root / "node_modules" / "pkg" / "x.pdf")
    _mkpdf(root / ".history" / "h.pdf")
    _mkpdf(root / "deep" / "UP.PDF")
    outside = env.tmp / "outside"
    _mkpdf(outside / "link.pdf")
    os.symlink(outside, root / "linked_dir")
    _save_config(env, [_folder_root("papers", root, notes)])
    lib = _lib(env)
    rels = sorted(v["rel_path"] for v in lib.values())
    assert rels == ["a.pdf", "cv/attention.pdf", "deep/UP.PDF"]
    pid = "fld__papers__" + hashlib.sha1(b"cv/attention.pdf").hexdigest()[:10]
    assert pid in lib
    item = lib[pid]
    assert item["source"] == "folder" and item["root_id"] == "papers" and item["root_type"] == "folder"
    assert item["dir_rel"] == "cv" and item["category"] == "cv" and item["kind"] == "paper"
    assert item["method"] == "attention" and item["title"] == "attention"
    assert item["has_pdf"] and not item["has_note"]
    # id 稳定
    assert sorted(_lib(env).keys()) == sorted(lib.keys())
    # 非递归只扫顶层
    _save_config(env, [_folder_root("papers", root, notes, recursive=False)])
    rels2 = sorted(v["rel_path"] for v in _lib(env).values())
    assert rels2 == ["a.pdf"]


def test_archive_secondary_root_ids(env):
    arch = env.tmp / "Archive2"
    d = arch / "papers" / "Delta"
    _mkpdf(d / "paper.pdf")
    (d / "Delta.md").write_text("# Delta\n", encoding="utf-8")
    _save_config(env, [_archive_root("lab", arch)])
    lib = _lib(env)
    assert "arc__lab__Delta" in lib
    item = lib["arc__lab__Delta"]
    assert item["source"] == "archive" and item["root_id"] == "lab" and item["rel_path"] == "papers/Delta"
    assert item["has_note"] and item["note_name"] == "Delta.md"


def test_note_matching_order_and_new_note_targets(env):
    root = env.tmp / "papers"
    notes = env.tmp / "notes"
    _mkpdf(root / "cv" / "foo.pdf")
    (notes / "cv").mkdir(parents=True)
    (notes / "cv" / "foo.md").write_text("# mirror foo\n", encoding="utf-8")
    _mkpdf(root / "bar.pdf")
    (root / "bar.md").write_text("# sidecar bar\n", encoding="utf-8")
    _mkpdf(root / "sub" / "new.pdf")
    _save_config(env, [_folder_root("papers", root, notes)])
    lib = _lib(env)
    by_rel = {v["rel_path"]: v for v in lib.values()}
    assert by_rel["cv/foo.pdf"]["has_note"] and by_rel["cv/foo.pdf"]["note_name"] == "foo.md"
    assert by_rel["bar.pdf"]["has_note"]  # mirror 无 → 回退 sidecar
    assert not by_rel["sub/new.pdf"]["has_note"]
    pid_foo = by_rel["cv/foo.pdf"]["id"]
    assert env.client.get(f"/api/paper/{pid_foo}/note").json()["path"] == str(notes / "cv" / "foo.md")
    pid_new = by_rel["sub/new.pdf"]["id"]
    g = env.client.get(f"/api/paper/{pid_new}/note").json()
    assert g["exists"] is False and g["path"] == str(notes / "sub" / "new.md")
    assert g["blank_content"] == "# new 阅读笔记\n\n"
    # 新建笔记：自动创建镜像目录
    r = env.client.put(f"/api/paper/{pid_new}/note", headers=HDR,
                       json={"content": g["blank_content"], "base_etag": None})
    assert r.status_code == 200
    assert (notes / "sub" / "new.md").read_text(encoding="utf-8") == "# new 阅读笔记\n\n"
    # 已有 md 不被改写
    assert (notes / "cv" / "foo.md").read_text(encoding="utf-8") == "# mirror foo\n"
    # sidecar 模式的新笔记落到 PDF 旁
    root2 = env.tmp / "papers2"
    _mkpdf(root2 / "z.pdf")
    _save_config(env, [_folder_root("papers", root, notes), _folder_root("side", root2, None, note_mode="sidecar")])
    lib2 = _lib(env)
    zid = next(v["id"] for v in lib2.values() if v["rel_path"] == "z.pdf")
    gz = env.client.get(f"/api/paper/{zid}/note").json()
    assert gz["path"] == str(root2 / "z.md")
    assert env.client.put(f"/api/paper/{zid}/note", headers=HDR, json={"content": "# z\n", "base_etag": None}).status_code == 200
    assert (root2 / "z.md").read_text(encoding="utf-8") == "# z\n"
    # note_template 影响 blank_content
    cfg = _config([_folder_root("papers", root, notes)], note_template="---\ntitle: {title}\n---\n")
    assert env.client.put("/api/config", headers=HDR, json={**cfg, "legacy_seeded": False}).status_code == 200
    g2 = env.client.get(f"/api/paper/{pid_new}/note").json()
    assert g2["exists"] is True


def test_binding_precedence_and_persistence(env):
    root = env.tmp / "papers"
    notes = env.tmp / "notes"
    _mkpdf(root / "baz.pdf")
    (notes / "mirror").mkdir(parents=True)
    mirror_md = notes / "baz.md"
    mirror_md.write_text("# mirror baz\n", encoding="utf-8")
    custom = env.tmp / "custom" / "my-note.md"
    custom.parent.mkdir(parents=True)
    custom.write_text("# custom baz\n", encoding="utf-8")
    _save_config(env, [_folder_root("papers", root, notes)])
    lib = _lib(env)
    pid = next(v["id"] for v in lib.values() if v["rel_path"] == "baz.pdf")
    assert env.client.get(f"/api/paper/{pid}/note").json()["content"] == "# mirror baz\n"
    # 显式绑定覆盖镜像
    r = env.client.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": str(custom)})
    assert r.status_code == 200 and r.json()["note_binding"] == str(custom)
    assert env.client.get(f"/api/paper/{pid}/note").json()["content"] == "# custom baz\n"
    meta = json.loads((root / ".paper-reader" / "meta.json").read_text(encoding="utf-8"))
    assert meta["papers"]["baz.pdf"]["note_binding"] == str(custom)
    # 绑定到笔记目录内的文件 → 存相对 notes_dir 的路径
    inner = notes / "x" / "inner.md"
    inner.parent.mkdir(parents=True)
    inner.write_text("# inner\n", encoding="utf-8")
    r = env.client.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": str(inner)})
    assert r.json()["note_binding"] == "x/inner.md"
    assert env.client.get(f"/api/paper/{pid}/note").json()["content"] == "# inner\n"
    # 绑定目标被删 → 忽略绑定，回退到镜像
    inner.unlink()
    assert env.client.get(f"/api/paper/{pid}/note").json()["content"] == "# mirror baz\n"
    # 解绑
    r = env.client.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": None})
    assert r.status_code == 200 and r.json()["note_binding"] is None
    meta = json.loads((root / ".paper-reader" / "meta.json").read_text(encoding="utf-8"))
    assert "note_binding" not in meta["papers"]["baz.pdf"]


def test_binding_errors(env):
    root = env.tmp / "papers"
    notes = env.tmp / "notes"
    _mkpdf(root / "a.pdf")
    _save_config(env, [_folder_root("papers", root, notes)])
    pid = next(iter(_lib(env)))
    c = env.client
    assert c.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": "rel.md"}).status_code == 400
    not_md = env.tmp / "x.txt"
    not_md.write_text("x", encoding="utf-8")
    r = c.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": str(not_md)})
    assert r.status_code == 400 and r.json()["error"] == "not_markdown"
    r = c.put(f"/api/paper/{pid}/note-binding", headers=HDR, json={"path": str(env.tmp / "nope.md")})
    assert r.status_code == 404
    # 归档条目不支持绑定
    arch = env.tmp / "Arch"
    d = arch / "papers" / "Al"
    _mkpdf(d / "paper.pdf")
    (d / "Al.md").write_text("# Al\n", encoding="utf-8")
    _save_config(env, [_folder_root("papers", root, notes), _archive_root("lab", arch)])
    md = env.tmp / "b.md"
    md.write_text("# b\n", encoding="utf-8")
    r = c.put("/api/paper/arc__lab__Al/note-binding", headers=HDR, json={"path": str(md)})
    assert r.status_code == 400 and r.json()["error"] == "not_supported"


def test_asset_basis_follows_note_dir(env):
    root = env.tmp / "papers"
    notes = env.tmp / "notes"
    _mkpdf(root / "cv" / "foo.pdf")
    (notes / "cv" / "assets" / "foo").mkdir(parents=True)
    (notes / "cv" / "assets" / "foo" / "pic.png").write_bytes(b"PNGDATA")
    (notes / "cv" / "foo.md").write_text("# foo\n", encoding="utf-8")
    loose = env.tmp / "loose"
    _mkpdf(loose / "Loose.pdf")
    (loose / "Loose.md").write_text("# Loose\n", encoding="utf-8")
    (loose / "assets" / "Loose").mkdir(parents=True)
    (loose / "assets" / "Loose" / "shot.png").write_bytes(b"SHOT")
    _write_config(env, [_folder_root("papers", root, notes), _folder_root("loose", loose, None, note_mode="sidecar",
                                                                          recursive=False, group_by="flat")])
    lib = _lib(env)
    foo_id = next(v["id"] for v in lib.values() if v.get("rel_path") == "cv/foo.pdf")
    r = env.client.get(f"/api/paper/{foo_id}/asset/assets/foo/pic.png")
    assert r.status_code == 200 and r.content == b"PNGDATA"
    loose_id = next(k for k, v in lib.items() if v["source"] == "loose")
    r = env.client.get(f"/api/paper/{loose_id}/asset/assets/Loose/shot.png")
    assert r.status_code == 200 and r.content == b"SHOT"
    # 穿越 / 点目录 / 越出基准
    assert env.client.get(f"/api/paper/{foo_id}/asset/../../x.png").status_code == 404
    assert env.client.get(f"/api/paper/{foo_id}/asset/.history/x.md").status_code == 404
    assert env.client.get(f"/api/paper/{foo_id}/asset/%2e%2e/foo.md").status_code == 404
    # PDF 可读
    r = env.client.get(f"/api/paper/{loose_id}/pdf")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf")


def test_loose_dedup_against_archive_and_mtime_order(env):
    arch = env.tmp / "Arch"
    d = arch / "papers" / "Al"
    _mkpdf(d / "paper.pdf", b"%PDF-1.4 same" + b"0" * 50)
    (d / "Al.md").write_text("# Al\n", encoding="utf-8")
    loose = env.tmp / "loose"
    loose.mkdir()
    _mkpdf(loose / "Dup.pdf", b"%PDF-1.4 same" + b"0" * 50)
    _mkpdf(loose / "Old.pdf", b"%PDF-1.4 old")
    _mkpdf(loose / "New.pdf", b"%PDF-1.4 new")
    os.utime(loose / "Old.pdf", (1_000_000, 1_000_000))
    _write_config(env, [_archive_root("archive", arch),
                        _folder_root("loose", loose, None, note_mode="sidecar", recursive=False, group_by="flat")])
    loose_items = [v for v in env.client.get("/api/library").json()["items"] if v["source"] == "loose"]
    assert [x["title"] for x in loose_items] == ["New", "Old"]


# --------------------------------------------------------------------------- misc endpoints
def test_validate_path_and_fs_browse(env):
    c = env.client
    good = env.tmp / "gooddir"
    good.mkdir()
    r = c.post("/api/config/validate-path", headers=HDR, json={"path": str(good), "kind": "dir"}).json()
    assert r["ok"] is True and r["exists"] is True and r["is_dir"] is True and r["writable"] is True
    r = c.post("/api/config/validate-path", headers=HDR, json={"path": str(env.tmp / "nope"), "kind": "dir"}).json()
    assert r["ok"] is False and r["exists"] is False
    md = good / "n.md"
    md.write_text("# n\n", encoding="utf-8")
    r = c.post("/api/config/validate-path", headers=HDR, json={"path": str(md), "kind": "md"}).json()
    assert r["ok"] is True and r["is_file"] is True
    r = c.post("/api/config/validate-path", headers=HDR, json={"path": "relative/path"}).json()
    assert r["ok"] is False
    # fs/browse 默认从 HOME 开始，限制在 HOME 内
    (env.home / "docs").mkdir()
    (env.home / "docs" / "a.md").write_text("# a", encoding="utf-8")
    (env.home / "docs" / "b.pdf").write_bytes(b"%PDF-1.4")
    (env.home / ".secret").mkdir()
    (env.home / "docs" / ".hidden.md").write_text("x", encoding="utf-8")
    r = c.get("/api/fs/browse").json()
    assert r["path"] == str(env.home.resolve()) and r["parent"] is None
    assert r["dirs"] == ["docs"]
    r = c.get("/api/fs/browse", params={"path": str(env.home / "docs")}).json()
    assert r["files"] == ["a.md"] and r["parent"] == str(env.home.resolve())
    r2 = c.get("/api/fs/browse", params={"path": str(env.home / "docs"), "kind": "pdf"}).json()
    assert r2["files"] == ["b.pdf"]
    r3 = c.get("/api/fs/browse", params={"path": "/etc"})
    assert r3.status_code == 403 and r3.json()["error"] == "outside_home"


def test_health_roots_warnings_and_sync_disabled(env):
    arch = env.tmp / "Arch"
    d = arch / "papers" / "Al"
    _mkpdf(d / "paper.pdf")
    (d / "Al.md").write_text("# Al\n", encoding="utf-8")
    index = {"version": 1, "entries": [{"title": "Al", "local_dir": str(d), "notion_page_id": "pid-1",
                                        "notion_url": "https://n/x", "category": "c"}]}
    (arch / "index.json").write_text(json.dumps(index), encoding="utf-8")
    missing = env.tmp / "gone"
    _write_config(env, [_archive_root("archive", arch), _folder_root("m", missing, env.tmp / "n")])
    h = env.client.get("/api/health").json()
    assert [r["id"] for r in h["roots"]] == ["archive", "m"]
    assert h["roots"][0]["count"] == 1 and h["roots"][1]["exists"] is False
    assert any("不存在" in w for w in h["warnings"])
    assert h["notion_enabled"] is False
    r = env.client.post("/api/paper/arc__Al/sync", headers=HDR)
    assert r.status_code == 400 and r.json()["error"] == "notion_disabled"
    r = env.client.post("/api/rescan", headers=HDR)
    assert r.status_code == 200 and r.json()["counts"]["archive"] == 1
