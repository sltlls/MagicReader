"""S4 测试：截图资产上传（PNG 原始 body）与删除接口。"""
from __future__ import annotations

import re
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
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 40
NAME_RE = re.compile(r"^\d{8}-\d{6}-p3\.png$")


def _mkpdf(path: Path, content: bytes = b"%PDF-1.4 test") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _folder_root(root_id: str, path: Path, **extra) -> dict:
    root = {
        "id": root_id, "type": "folder", "name": root_id.title(), "path": str(path), "enabled": True,
        "group_by": "folder", "recursive": True, "notes_dir": None, "note_mode": "sidecar", "state_dir": None,
    }
    root.update(extra)
    return root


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
def lib(env):
    fld = env.tmp / "library"
    notes = env.tmp / "notes"
    notes.mkdir()
    _mkpdf(fld / "select.pdf", b"%PDF-1.4 select" + b"1" * 40)
    arc = env.tmp / "ResearchNotes"
    _mkpdf(arc / "papers" / "Alpha" / "paper.pdf", b"%PDF-1.4 arch" + b"2" * 40)
    (arc / "papers" / "Alpha" / "Alpha.md").write_text("# Alpha\n", encoding="utf-8")
    r = env.client.put("/api/config", headers=HDR, json=_config([
        _archive_root("arc", arc),
        _folder_root("fld", fld, notes_dir=str(notes), note_mode="mirror"),
    ]))
    assert r.status_code == 200, r.text
    items = env.client.get("/api/library").json()["items"]
    env.folder_item = next(x for x in items if x["source"] == "folder")
    env.archive_item = next(x for x in items if x["source"] == "archive")
    env.fld, env.notes, env.arc = fld, notes, arc
    return env


def _upload(env, pid: str, page="3", body: bytes = PNG, headers: dict | None = None, params: dict | None = None):
    p = dict(params) if params is not None else ({"page": page} if page is not None else {})
    return env.client.post(f"/api/paper/{pid}/assets", params=p, content=body,
                           headers={**HDR, "Content-Type": "image/png", **(headers or {})})


def _part_files(base: Path) -> list[Path]:
    return [p for p in base.rglob("*") if p.is_file() and p.name.startswith(".") and p.name.endswith(".part")]


def test_upload_png_success_and_get(lib):
    pid = lib.folder_item["id"]
    r = _upload(lib, pid)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["page"] == 3
    assert NAME_RE.fullmatch(j["filename"]), j["filename"]
    assert j["rel"] == f"assets/select/{j['filename']}"
    assert j["url"] == f"/api/paper/{pid}/asset/{j['rel']}"
    path = lib.notes / "assets" / "select" / j["filename"]
    assert path.is_file() and path.read_bytes() == PNG
    got = lib.client.get(j["url"])
    assert got.status_code == 200 and got.content == PNG
    assert _part_files(lib.notes) == []


def test_upload_png_name_conflict_suffix(lib):
    pid = lib.folder_item["id"]
    d = lib.tmp / "uniq"
    d.mkdir()
    p1 = lib.server._unique_asset_path(d, 3)
    p1.write_bytes(PNG)
    p2 = lib.server._unique_asset_path(d, 3)
    assert p2.name != p1.name and p2.name.endswith("-p3-2.png"), p2.name
    p2.write_bytes(PNG)
    p3 = lib.server._unique_asset_path(d, 3)
    assert p3.name.endswith("-p3-3.png"), p3.name
    names = set()
    for _ in range(2):
        r = _upload(lib, pid)
        assert r.status_code == 200
        names.add(r.json()["filename"])
    assert len(names) == 2


def test_upload_not_png_and_page_validation(lib):
    pid = lib.folder_item["id"]
    for body in (b"", b"GIF89a....", b"<html></html>", PNG[:7]):
        r = _upload(lib, pid, body=body)
        assert r.status_code == 400 and r.json()["error"] == "not_png", (body, r.text)
    assert _part_files(lib.notes) == []
    for params in ({}, {"page": "0"}, {"page": "-1"}, {"page": "abc"}, {"page": "1.5"}, {"page": ""}):
        r = _upload(lib, pid, params=params)
        assert r.status_code == 400 and r.json()["error"] == "invalid_page", (params, r.text)
    assert not (lib.notes / "assets").exists()


def test_upload_too_large(lib, monkeypatch):
    pid = lib.folder_item["id"]
    monkeypatch.setattr(lib.server, "MAX_ASSET_BYTES", 64)
    r = _upload(lib, pid, body=PNG + b"x" * 100)
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    assert _part_files(lib.notes) == []
    assert list((lib.notes / "assets" / "select").glob("*.png")) == [] if (lib.notes / "assets" / "select").exists() else True


def test_upload_asset_csrf_required(lib):
    pid = lib.folder_item["id"]
    r = lib.client.post(f"/api/paper/{pid}/assets", params={"page": "1"}, content=PNG)
    assert r.status_code == 403


def test_delete_asset_and_path_validation(lib):
    pid = lib.folder_item["id"]
    rel = _upload(lib, pid).json()["rel"]
    target = lib.notes / rel
    assert target.is_file()
    r = lib.client.delete(f"/api/paper/{pid}/assets/{rel}", headers=HDR)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert not target.exists()
    assert lib.client.get(f"/api/paper/{pid}/asset/{rel}").status_code == 404
    assert lib.client.delete(f"/api/paper/{pid}/assets/{rel}", headers=HDR).status_code == 404
    # 非 assets/ 路径、非 .png、隐藏目录、越界
    (lib.notes / "select.md").write_text("# note\n", encoding="utf-8")
    (lib.notes / "assets" / "select").mkdir(parents=True, exist_ok=True)
    (lib.notes / "assets" / "select" / "x.txt").write_text("txt", encoding="utf-8")
    outside = lib.tmp / "outside.png"
    outside.write_bytes(PNG)
    rel_out = "../outside.png"
    for bad in ("select.md", "assets/select/x.txt", "assets/.hidden/x.png", rel_out, "assets/select/../../outside.png"):
        r = lib.client.delete(f"/api/paper/{pid}/assets/{bad}", headers=HDR)
        assert r.status_code == 404, (bad, r.status_code)
    assert outside.is_file() and (lib.notes / "select.md").is_file()


def test_upload_asset_archive_root(lib):
    pid = lib.archive_item["id"]
    r = _upload(lib, pid, page=1)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["rel"].startswith("assets/Alpha/") and j["filename"].endswith("-p1.png"), j["rel"]
    assert (lib.arc / "papers" / "Alpha" / j["rel"]).is_file()
    assert lib.client.get(j["url"]).status_code == 200
    assert lib.client.delete(f"/api/paper/{pid}/assets/{j['rel']}", headers=HDR).status_code == 200


def test_upload_asset_sidecar_root(lib):
    pid = lib.folder_item["id"]
    r = lib.client.put("/api/config", headers=HDR, json=_config([
        _archive_root("arc", lib.arc),
        _folder_root("fld", lib.fld, notes_dir=None, note_mode="sidecar"),
    ]))
    assert r.status_code == 200, r.text
    r = _upload(lib, pid, page=2)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["rel"].startswith("assets/select/") and j["filename"].endswith("-p2.png")
    assert (lib.fld / j["rel"]).is_file()
    assert lib.server.MAX_ASSET_BYTES == 20 * 1024 * 1024
