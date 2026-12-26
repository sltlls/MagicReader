"""S2 测试：PDF 上传/导入、arXiv 导入、冲突命名、去重与根级元数据索引。"""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

HDR = {"X-Paper-Reader": "1"}
ENV_NAMES = (
    "PAPER_READER_ARCHIVE", "PAPER_READER_LOOSE", "PAPER_READER_PUBLISH_SCRIPT", "PAPER_READER_PORT",
    "KIMI_API_KEY", "KIMI_BASE_URL", "KIMI_MODEL", "KIMI_REASONING_EFFORT",
    "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_REASONING_EFFORT",
)
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2501.12345v2</id>
    <title>Attention Is All You Need: A  Very Long
      Title/With: Bad*Chars?</title>
    <published>2025-01-20T00:00:00Z</published>
    <summary>
      An abstract about attention.
    </summary>
    <author><name>Alice Zhang</name></author>
    <author><name>Bob Li</name></author>
    <arxiv:primary_category term="cs.CL"/>
  </entry>
</feed>
"""
EMPTY_FEED = '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'
ATOM_TITLE = "Attention Is All You Need A Very Long Title With Bad Chars"
ATOM_RAW_TITLE = "Attention Is All You Need: A Very Long Title/With: Bad*Chars?"


def _folder_root(root_id: str, path: Path, notes_dir: Path | None = None, note_mode: str = "mirror",
                 recursive: bool = True, group_by: str = "folder") -> dict:
    if notes_dir is None and note_mode == "mirror":
        note_mode = "sidecar"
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


def _config(roots: list[dict], import_cfg: dict | None = None, **extra) -> dict:
    cfg = {
        "version": 1, "port": 8787, "roots": roots, "note_template": "# {title} 阅读笔记\n\n",
        "import": {"max_mb": 200, "arxiv_enabled": True},
        "notion": {"enabled": False, "publish_script": None},
    }
    if import_cfg is not None:
        cfg["import"] = import_cfg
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


@pytest.fixture()
def library(env):
    """配置一个通用型文件夹根 fld 和一个归档型根 arc，返回各自目录。"""
    fld = env.tmp / "library"
    fld.mkdir()
    arc = env.tmp / "ResearchNotes"
    (arc / "papers").mkdir(parents=True)
    _put_config(env, [_archive_root("arc", arc), _folder_root("fld", fld)])
    env.fld, env.arc = fld, arc
    return env


def _put_config(env, roots, **extra) -> dict:
    r = env.client.put("/api/config", headers=HDR, json=_config(roots, **extra))
    assert r.status_code == 200, r.text
    return r.json()


def _lib(env) -> dict[str, dict]:
    r = env.client.get("/api/library")
    assert r.status_code == 200
    return {x["id"]: x for x in r.json()["items"]}


def _upload(env, body: bytes, root_id: str = "fld", dir_: str = "inbox", name: str = "paper.pdf"):
    params = {"root_id": root_id, "name": name}
    if dir_ is not None:
        params["dir"] = dir_
    return env.client.post("/api/import/upload", params=params, content=body,
                           headers={**HDR, "Content-Type": "application/pdf"})


def _part_files(base: Path) -> list[Path]:
    return [p for p in base.rglob("*") if p.is_file() and (p.name.startswith(".") and p.name.endswith(".part"))]


# --------------------------------------------------------------------------- helpers
def test_parse_arxiv_input_variants(env):
    parse = env.server.parse_arxiv_input
    ok = {
        "https://arxiv.org/abs/2501.12345": ("2501.12345", "2501.12345"),
        "https://arxiv.org/abs/2501.12345v2": ("2501.12345", "2501.12345v2"),
        "https://arxiv.org/pdf/2501.12345": ("2501.12345", "2501.12345"),
        "https://arxiv.org/pdf/2501.12345v2.pdf": ("2501.12345", "2501.12345v2"),
        "arxiv.org/abs/2501.12345": ("2501.12345", "2501.12345"),
        "arXiv:2501.12345v2": ("2501.12345", "2501.12345v2"),
        "2501.12345": ("2501.12345", "2501.12345"),
        "  2501.12345v1  ": ("2501.12345", "2501.12345v1"),
        "hep-th/9901001": ("hep-th/9901001", "hep-th/9901001"),
        "math.GT/0309136v2": ("math.GT/0309136", "math.GT/0309136v2"),
        "http://export.arxiv.org/abs/2501.12345?context=cs": ("2501.12345", "2501.12345"),
        "www.arxiv.org/pdf/2501.12345.pdf": ("2501.12345", "2501.12345"),
    }
    for text, expect in ok.items():
        assert parse(text) == expect, text
    for bad in ["", "hello", "2501.123", "2501.12345.6", "../etc/passwd", "https://evil.com/abs/2501.12345",
                "https://arxiv.org/abs/", "hep-th/99010", "2501.12345vx"]:
        assert parse(bad) is None, bad


def test_sanitize_pdf_filename(env):
    s = env.server.sanitize_pdf_filename
    assert s("My Paper.pdf") == "My Paper.pdf"
    assert s("My Paper.PDF") == "My Paper.pdf"
    assert s("dir/sub/My Paper.pdf") == "dir sub My Paper.pdf"
    assert s(r"C:\tmp\My Paper.pdf") == "C tmp My Paper.pdf"
    assert s('a/b:c*d?e"f<g>h|i.pdf') == "a b c d e f g h i.pdf"
    assert s("  ..Title..  .pdf") == "Title.pdf"
    assert s("   \n\t ") == "import.pdf"
    assert s("论文：中文标题（2025）.pdf") == "论文：中文标题（2025）.pdf"
    long_name = "x" * 300 + ".pdf"
    out = s(long_name, max_len=120)
    assert len(out) == 124 and out.endswith(".pdf")
    assert s("???", fallback="arxiv-2501.12345") == "arxiv-2501.12345.pdf"
    assert s("   ", fallback="arxiv-2501.12345") == "arxiv-2501.12345.pdf"


def test_default_import_target(env):
    server = env.server
    fld = env.tmp / "library"
    fld.mkdir()
    flat = env.tmp / "loose"
    flat.mkdir()
    cfg = _config([
        _archive_root("arc", env.tmp / "ResearchNotes"),
        _folder_root("fld", fld),
        _folder_root("loose", flat, note_mode="sidecar", recursive=False, group_by="flat"),
    ])
    root = server._default_import_root(cfg)
    assert root["id"] == "fld"
    assert server._default_import_dir(root) == "inbox"
    loose = next(r for r in cfg["roots"] if r["id"] == "loose")
    assert server._default_import_dir(loose) == ""
    cfg2 = _config(cfg["roots"], import_cfg={"max_mb": 200, "arxiv_enabled": True, "default_root_id": "loose"})
    assert server._default_import_root(cfg2)["id"] == "loose"
    cfg3 = _config(cfg["roots"], import_cfg={"max_mb": 200, "arxiv_enabled": True, "default_root_id": "gone"})
    assert server._default_import_root(cfg3)["id"] == "fld"
    cfg4 = _config([_archive_root("arc", env.tmp / "ResearchNotes")])
    assert server._default_import_root(cfg4) is None


# --------------------------------------------------------------------------- upload
def test_upload_pdf_success_and_library(library):
    r = _upload(library, PDF_BYTES, dir_="inbox/sub", name="My Paper.pdf")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True and j["created"] is True and j["skipped"] is None
    assert j["path"] == "inbox/sub/My Paper.pdf"
    dst = library.fld / "inbox" / "sub" / "My Paper.pdf"
    assert dst.is_file() and dst.read_bytes() == PDF_BYTES
    assert j["item"]["id"] == "fld__fld__" + __import__("hashlib").sha1(b"inbox/sub/My Paper.pdf").hexdigest()[:10]
    assert j["item"]["source"] == "folder" and j["item"]["root_id"] == "fld"
    assert j["item"]["rel_path"] == "inbox/sub/My Paper.pdf" and j["item"]["dir_rel"] == "inbox/sub"
    assert j["item"]["title"] == "My Paper" and j["item"]["has_pdf"] is True and j["item"]["has_note"] is False
    lib = _lib(library)
    assert j["item"]["id"] in lib
    assert _part_files(library.fld) == []


def test_upload_not_pdf_leaves_nothing(library):
    r = _upload(library, b"<html>not a pdf</html>")
    assert r.status_code == 400 and r.json()["error"] == "not_pdf"
    assert list(library.fld.rglob("*.pdf")) == []
    assert _part_files(library.fld) == []


def test_upload_too_large(library):
    _put_config(library, [
        _archive_root("arc", library.arc),
        _folder_root("fld", library.fld),
    ], import_cfg={"max_mb": 1, "arxiv_enabled": True})
    big = PDF_BYTES + b"x" * (1024 * 1024 + 16)
    r = _upload(library, big)
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    assert list(library.fld.rglob("*.pdf")) == []
    assert _part_files(library.fld) == []


def test_upload_conflict_same_content_and_different(library):
    r1 = _upload(library, PDF_BYTES, name="dup.pdf")
    assert r1.status_code == 200 and r1.json()["created"] is True
    r2 = _upload(library, PDF_BYTES, name="dup.pdf")
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["created"] is False and j2["skipped"] == "same_content"
    assert j2["item"]["id"] == r1.json()["item"]["id"]
    assert j2["path"] == "inbox/dup.pdf"
    assert len(list(library.fld.rglob("*.pdf"))) == 1
    r3 = _upload(library, PDF_BYTES + b"%different", name="dup.pdf")
    assert r3.status_code == 200
    j3 = r3.json()
    assert j3["created"] is True and j3["path"] == "inbox/dup (2).pdf"
    assert (library.fld / "inbox" / "dup (2).pdf").is_file()
    r4 = _upload(library, PDF_BYTES + b"%third", name="dup.pdf")
    assert r4.json()["path"] == "inbox/dup (3).pdf"


def test_upload_target_validation(library, env):
    j = lambda r: (r.status_code, r.json().get("error"))
    assert j(_upload(library, PDF_BYTES, root_id="arc")) == (400, "not_importable_root")
    assert j(_upload(library, PDF_BYTES, root_id="nope")) == (400, "not_importable_root")
    assert j(_upload(library, PDF_BYTES, dir_="../outside")) == (400, "invalid_dir")
    assert j(_upload(library, PDF_BYTES, dir_="inbox/../../outside")) == (400, "invalid_dir")
    assert j(_upload(library, PDF_BYTES, dir_=".hidden")) == (400, "invalid_dir")
    assert j(_upload(library, PDF_BYTES, dir_="inbox/.cache")) == (400, "invalid_dir")
    assert j(_upload(library, PDF_BYTES, dir_=str(env.tmp))) == (400, "invalid_dir")
    assert not (env.tmp / "outside").exists()
    # 禁用根不可导入
    _put_config(library, [
        _archive_root("arc", library.arc),
        {**_folder_root("fld", library.fld), "enabled": False},
    ])
    assert j(_upload(library, PDF_BYTES)) == (400, "not_importable_root")
    # 空文件名 → 使用默认文件名
    _put_config(library, [_archive_root("arc", library.arc), _folder_root("fld", library.fld)])
    r = _upload(library, PDF_BYTES, name="   ")
    assert r.status_code == 400 and r.json()["error"] == "invalid_name"
    r = _upload(library, PDF_BYTES, name="   .pdf")
    assert r.status_code == 200 and r.json()["path"] == "inbox/import.pdf"
    r = _upload(library, PDF_BYTES, name="研究 论文.pdf")
    assert r.status_code == 200 and r.json()["path"] == "inbox/研究 论文.pdf"
    r = _upload(library, PDF_BYTES, name="some/dir/Path Name.PDF")
    assert r.status_code == 200 and r.json()["path"] == "inbox/Path Name.pdf"


def test_upload_requires_csrf_header(library):
    r = library.client.post("/api/import/upload", params={"root_id": "fld", "name": "a.pdf"}, content=PDF_BYTES)
    assert r.status_code == 403


# --------------------------------------------------------------------------- arxiv mock
class _ArxivMock:
    def __init__(self) -> None:
        self.api_requests: list[dict] = []
        self.pdf_requests: list[str] = []
        self.feed = ATOM_FEED
        self.api_status = 200
        self.pdf = PDF_BYTES + b"%arxiv"
        self.pdf_status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401
                pass

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path == "/api/query":
                    outer.api_requests.append(parse_qs(parsed.query))
                    body = outer.feed.encode("utf-8")
                    self.send_response(outer.api_status)
                    self.send_header("Content-Type", "application/atom+xml")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path.startswith("/pdf/"):
                    outer.pdf_requests.append(parsed.path[len("/pdf/"):])
                    body = outer.pdf
                    self.send_response(outer.pdf_status)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/query"

    @property
    def pdf_base(self) -> str:
        return f"http://127.0.0.1:{self.port}/pdf"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def arxiv(env):
    mock = _ArxivMock()
    env.server.ARXIV_API_BASE = mock.api_base
    env.server.ARXIV_PDF_BASE = mock.pdf_base
    env.arxiv = mock
    try:
        yield mock
    finally:
        mock.close()


def _import_arxiv(env, payload: dict):
    return env.client.post("/api/import/arxiv", headers=HDR, json=payload)


# --------------------------------------------------------------------------- arxiv
def test_arxiv_import_success_and_meta(library, arxiv):
    r = _import_arxiv(library, {"input": "https://arxiv.org/abs/2501.12345v2"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True and j["created"] is True and j.get("existing") is False
    assert j["arxiv_id"] == "2501.12345" and j["title"] == ATOM_RAW_TITLE
    assert j["path"] == f"inbox/{ATOM_TITLE}.pdf"
    pdf = library.fld / "inbox" / f"{ATOM_TITLE}.pdf"
    assert pdf.is_file() and pdf.read_bytes() == arxiv.pdf
    assert arxiv.pdf_requests == ["2501.12345v2"]
    assert arxiv.api_requests and arxiv.api_requests[0]["id_list"] == ["2501.12345"]
    item = j["item"]
    assert item["title"] == ATOM_RAW_TITLE and item["arxiv_id"] == "2501.12345"
    assert item["has_note"] is False and item["added_at"]
    meta_file = library.fld / ".paper-reader" / "meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    entry = meta["papers"][f"inbox/{ATOM_TITLE}.pdf"]
    assert entry["title"] == ATOM_RAW_TITLE and entry["arxiv_id"] == "2501.12345"
    assert entry["authors"] == ["Alice Zhang", "Bob Li"] and entry["year"] == 2025
    assert "attention" in entry["abstract"]
    assert entry["imported_from"] == "arxiv" and entry["title_override"] is None
    assert entry["added_at"]
    # 库中标题来自 meta
    lib = _lib(library)
    assert lib[item["id"]]["title"] == ATOM_RAW_TITLE
    assert _part_files(library.fld) == []


def test_arxiv_existing_dedup(library, arxiv):
    r1 = _import_arxiv(library, {"input": "2501.12345"})
    assert r1.status_code == 200 and r1.json()["created"] is True
    r2 = _import_arxiv(library, {"input": "https://arxiv.org/pdf/2501.12345v3.pdf"})
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["ok"] is True and j2["existing"] is True and j2["created"] is False
    assert j2["item_id"] == r1.json()["item"]["id"]
    assert j2["item"]["id"] == r1.json()["item"]["id"]
    assert len(arxiv.pdf_requests) == 1 and len(arxiv.api_requests) == 1
    assert len(list(library.fld.rglob("*.pdf"))) == 1


def test_arxiv_invalid_input_and_disabled(library, arxiv):
    r = _import_arxiv(library, {"input": "not-an-id"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_arxiv_id"
    _put_config(library, [
        _archive_root("arc", library.arc),
        _folder_root("fld", library.fld),
    ], import_cfg={"max_mb": 200, "arxiv_enabled": False})
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 400 and r.json()["error"] == "arxiv_disabled"
    assert arxiv.api_requests == []


def test_arxiv_not_found(library, arxiv):
    arxiv.feed = EMPTY_FEED
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 404 and r.json()["error"] == "arxiv_not_found"
    arxiv.feed = ATOM_FEED.replace("Attention Is All You Need: A  Very Long", "Error")
    arxiv.feed = ATOM_FEED.replace(ATOM_FEED[ATOM_FEED.index("<title>"):ATOM_FEED.index("</title>") + 8], "<title>Error</title>")
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 404 and r.json()["error"] == "arxiv_not_found"
    assert list(library.fld.rglob("*.pdf")) == []


def test_arxiv_returns_html_not_pdf(library, arxiv):
    arxiv.pdf = b"<!DOCTYPE html><html>error</html>"
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 502 and r.json()["error"] == "not_pdf"
    assert list(library.fld.rglob("*.pdf")) == []
    assert _part_files(library.fld) == []
    assert not (library.fld / ".paper-reader" / "meta.json").exists()


def test_arxiv_unreachable(library, env):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    env.server.ARXIV_API_BASE = f"http://127.0.0.1:{port}/api/query"
    env.server.ARXIV_PDF_BASE = f"http://127.0.0.1:{port}/pdf"
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 502 and r.json()["error"] == "arxiv_unreachable"
    assert list(library.fld.rglob("*.pdf")) == []


def test_arxiv_too_large(library, arxiv):
    _put_config(library, [
        _archive_root("arc", library.arc),
        _folder_root("fld", library.fld),
    ], import_cfg={"max_mb": 1, "arxiv_enabled": True})
    arxiv.pdf = PDF_BYTES + b"x" * (1024 * 1024 + 16)
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    assert list(library.fld.rglob("*.pdf")) == []
    assert _part_files(library.fld) == []


def test_arxiv_filename_conflict_suffix(library, arxiv):
    existing = library.fld / "inbox" / f"{ATOM_TITLE}.pdf"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(PDF_BYTES + b"%someone else")
    r = _import_arxiv(library, {"input": "2501.12345"})
    assert r.status_code == 200
    j = r.json()
    assert j["path"] == f"inbox/{ATOM_TITLE} (2).pdf"
    assert existing.read_bytes() == PDF_BYTES + b"%someone else"
    assert (library.fld / "inbox" / f"{ATOM_TITLE} (2).pdf").read_bytes() == arxiv.pdf


def test_arxiv_target_overrides_and_loose_flat(env, monkeypatch):
    server = env.server
    mock = _ArxivMock()
    server.ARXIV_API_BASE = mock.api_base
    server.ARXIV_PDF_BASE = mock.pdf_base
    try:
        loose = env.tmp / "paper_reading"
        loose.mkdir()
        sub = env.tmp / "other"
        sub.mkdir()
        (env.cfg_dir / "config.json").write_text(json.dumps(_config([
            {"id": "loose", "type": "folder", "name": "loose", "path": str(loose), "enabled": True,
             "group_by": "flat", "recursive": False, "notes_dir": None, "note_mode": "sidecar", "state_dir": None},
            _folder_root("other", sub),
        ]), ensure_ascii=False), encoding="utf-8")
        # 默认根优选第一个文件夹根 loose → 顶层（无 inbox）
        r = _import_arxiv(env, {"input": "2501.12345"})
        assert r.status_code == 200, r.text
        assert r.json()["path"] == f"{ATOM_TITLE}.pdf"
        assert (loose / f"{ATOM_TITLE}.pdf").is_file()
        lib = _lib(env)
        assert any(x["source"] == "loose" and x["has_pdf"] for x in lib.values())
        # 显式指定另一个根 + 自定义子目录
        r2 = _import_arxiv(env, {"input": "2501.12345", "root_id": "other", "dir": "papers/2025"})
        assert r2.status_code == 200 and r2.json()["path"] == f"papers/2025/{ATOM_TITLE}.pdf"
        assert (sub / "papers" / "2025" / f"{ATOM_TITLE}.pdf").is_file()
        # 显式 root_id 但显式非法 dir
        r3 = _import_arxiv(env, {"input": "2501.12345", "root_id": "other", "dir": "../bad"})
        assert r3.status_code == 400 and r3.json()["error"] == "invalid_dir"
        r4 = _import_arxiv(env, {"input": "2501.12345", "root_id": "loose", "dir": "sub"})
        assert r4.status_code == 200, r4.text
    finally:
        mock.close()


def test_config_default_root_id_validation(library):
    r = library.client.put("/api/config", headers=HDR, json=_config(
        [_archive_root("arc", library.arc), _folder_root("fld", library.fld)],
        import_cfg={"max_mb": 200, "arxiv_enabled": True, "default_root_id": "fld"},
    ))
    assert r.status_code == 200
    assert r.json()["config"]["import"]["default_root_id"] == "fld"
    r = library.client.put("/api/config", headers=HDR, json=_config(
        [_archive_root("arc", library.arc), _folder_root("fld", library.fld)],
        import_cfg={"max_mb": 200, "arxiv_enabled": True, "default_root_id": "arc"},
    ))
    assert r.status_code == 400 and r.json()["error"] == "invalid_import_root"
    r = library.client.put("/api/config", headers=HDR, json=_config(
        [_archive_root("arc", library.arc), _folder_root("fld", library.fld)],
        import_cfg={"max_mb": 200, "arxiv_enabled": True},
    ))
    assert r.status_code == 200
    assert r.json()["config"]["import"]["default_root_id"] is None
