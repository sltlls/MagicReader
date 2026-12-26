"""S3 测试：批注（高亮/截图）存取接口、校验、etag 冲突与状态目录回退。"""
from __future__ import annotations

import hashlib
import json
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
    _mkpdf(fld / "papers" / "alpha.pdf", b"%PDF-1.4 alpha" + b"1" * 40)
    arc = env.tmp / "ResearchNotes"
    _mkpdf(arc / "papers" / "Alpha" / "paper.pdf", b"%PDF-1.4 arch" + b"2" * 40)
    (arc / "papers" / "Alpha" / "Alpha.md").write_text("# Alpha\n", encoding="utf-8")
    r = env.client.put("/api/config", headers=HDR, json=_config([_archive_root("arc", arc), _folder_root("fld", fld)]))
    assert r.status_code == 200, r.text
    items = env.client.get("/api/library").json()["items"]
    env.folder_item = next(x for x in items if x["source"] == "folder")
    env.archive_item = next(x for x in items if x["source"] == "archive")
    env.fld, env.arc = fld, arc
    return env


def _hl(**kw) -> dict:
    item = {
        "id": "an_20261226_101500_ab12", "type": "highlight", "color": "yellow", "page": 3,
        "rects": [[0.12345, 0.34567, 0.45123, 0.01789]], "text": "被高亮的原文",
        "note": "批注内容", "created_at": "2026-12-26T10:15:00", "updated_at": "2026-12-26T10:15:00",
    }
    item.update(kw)
    return item


def _put(env, item_id: str, items: list, base_etag=None):
    pid = item_id
    return env.client.put(f"/api/paper/{pid}/annotations", headers=HDR,
                          json={"items": items, "base_etag": base_etag})


def _get(env, item_id: str):
    return env.client.get(f"/api/paper/{item_id}/annotations")


def test_annotations_empty_and_roundtrip(lib):
    pid = lib.folder_item["id"]
    r = _get(lib, pid)
    assert r.status_code == 200
    j = r.json()
    assert j == {"version": 1, "paper_id": pid, "items": [], "etag": None}
    item = _hl(rects=[[0.123456, 0.345678, 0.451234, 0.017891]], extra_field="x")
    r = _put(lib, pid, [item], None)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["count"] == 1 and j["etag"]
    r2 = _get(lib, pid)
    j2 = r2.json()
    assert j2["etag"] == j["etag"]
    got = j2["items"][0]
    assert got["id"] == item["id"] and got["color"] == "yellow" and got["page"] == 3
    assert got["text"] == "被高亮的原文" and got["note"] == "批注内容"
    assert got["rects"] == [[0.12346, 0.34568, 0.45123, 0.01789]]
    assert "extra_field" not in got and "asset" not in got
    from urllib.parse import quote
    path = lib.fld / ".paper-reader" / "annotations" / (pid + ".json")
    assert path.is_file(), str(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1 and raw["paper_id"] == pid and len(raw["items"]) == 1
    assert _get(lib, quote(pid, safe="")).status_code == 200


def test_annotations_etag_conflict(lib):
    pid = lib.folder_item["id"]
    e1 = _put(lib, pid, [_hl()], None).json()["etag"]
    it2 = _hl(id="an_20261226_101501_cd34")
    r = _put(lib, pid, [_hl(), it2], e1)
    assert r.status_code == 200
    e2 = r.json()["etag"]
    assert e2 != e1
    # 旧 etag 再写 → 409，返回当前 etag 与 items
    stale = _hl(id="an_20261226_101502_ef56")
    r = _put(lib, pid, [stale], e1)
    assert r.status_code == 409
    j = r.json()
    assert j["error"] == "conflict" and j["etag"] == e2
    assert [x["id"] for x in j["items"]] == [_hl()["id"], it2["id"]]
    # 首次已存在文件时用 null base_etag 也是冲突
    assert _put(lib, pid, [stale], None).status_code == 409
    # 用最新 etag 写入空列表 → 清空
    r = _put(lib, pid, [], e2)
    assert r.status_code == 200 and r.json()["count"] == 0
    assert _get(lib, pid).json()["items"] == []


def test_annotations_validation_errors(lib):
    pid = lib.folder_item["id"]
    good = _hl()
    base = _put(lib, pid, [good], None)
    etag = base.json()["etag"]
    cases = [
        {"items": "not-a-list", "base_etag": etag},
        {"items": [{"type": "highlight"}], "base_etag": etag},
        {"items": [_hl(page=0)], "base_etag": etag},
        {"items": [_hl(page="3")], "base_etag": etag},
        {"items": [_hl(page=True)], "base_etag": etag},
        {"items": [_hl(color="red")], "base_etag": etag},
        {"items": [_hl(color=None)], "base_etag": etag},
        {"items": [_hl(type="drawing")], "base_etag": etag},
        {"items": [_hl(rects=[])], "base_etag": etag},
        {"items": [_hl(rects=[[0.1, 0.2, 0.3]])], "base_etag": etag},
        {"items": [_hl(rects=[[0.9, 0.2, 0.3, 0.1]])], "base_etag": etag},
        {"items": [_hl(rects=[[-0.1, 0.2, 0.3, 0.1]])], "base_etag": etag},
        {"items": [_hl(rects=[[0.1, 0.2, 0, 0.1]])], "base_etag": etag},
        {"items": [_hl(rects=[[0.1, 0.2, "0.3", 0.1]])], "base_etag": etag},
        {"items": [_hl(text=123)], "base_etag": etag},
        {"items": [_hl(note=["x"])], "base_etag": etag},
        {"items": [_hl(id="")], "base_etag": etag},
        {"items": [_hl(), _hl()], "base_etag": etag},
        {"items": [_hl(asset="assets/a/b.png")], "base_etag": etag},
        {"items": [_hl(type="image", asset=None)], "base_etag": etag},
        {"items": [_hl(type="image", color=None, asset="/etc/passwd")], "base_etag": etag},
        {"items": [_hl(type="image", color=None, asset="assets/../secret.png")], "base_etag": etag},
        {"items": [_hl(type="image", color=None, asset="assets/a/../b.png")], "base_etag": etag},
        {"items": [_hl(type="image", color=None, asset="assets\\a.png")], "base_etag": etag},
        {"items": [_hl(created_at=123)], "base_etag": etag},
    ]
    for body in cases:
        r = lib.client.put(f"/api/paper/{pid}/annotations", headers=HDR, json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
        assert r.json()["error"] == "invalid_annotation", body
    # 校验失败不改动已有文件
    after = _get(lib, pid).json()
    assert after["etag"] == etag and [x["id"] for x in after["items"]] == [good["id"]]


def test_annotations_image_and_truncation(lib):
    pid = lib.folder_item["id"]
    img = {
        "id": "an_20261226_102000_cd34", "type": "image", "color": None, "page": 3,
        "rects": [[0.1, 0.2, 0.5, 0.3]], "text": "", "note": "",
        "asset": "assets/alpha/20261226-102000-p3.png",
    }
    hl = _hl(id="an_20261226_102001_ffff", text="字" * 5000, note="注" * 25000)
    r = _put(lib, pid, [img, hl], None)
    assert r.status_code == 200, r.text
    items = _get(lib, pid).json()["items"]
    by_id = {x["id"]: x for x in items}
    assert by_id[img["id"]]["asset"] == img["asset"] and by_id[img["id"]]["color"] is None
    assert by_id[img["id"]]["created_at"] and by_id[img["id"]]["updated_at"]
    assert len(by_id[hl["id"]]["text"]) == 4000 and len(by_id[hl["id"]]["note"]) == 20000


def test_annotations_archive_root(lib):
    pid = lib.archive_item["id"]
    assert pid == "arc__arc__Alpha"
    r = _put(lib, pid, [_hl()], None)
    assert r.status_code == 200, r.text
    assert (lib.arc / ".paper-reader" / "annotations" / f"{pid}.json").is_file()
    assert _get(lib, pid).json()["items"][0]["id"] == _hl()["id"]


def test_annotations_state_dir_override(lib):
    custom = lib.tmp / "custom-state"
    r = lib.client.put("/api/config", headers=HDR, json=_config([
        _archive_root("arc", lib.arc),
        _folder_root("fld", lib.fld, state_dir=str(custom)),
    ]))
    assert r.status_code == 200, r.text
    pid = lib.folder_item["id"]
    assert _put(lib, pid, [_hl()], None).status_code == 200
    assert (custom / "annotations" / f"{pid}.json").is_file()
    assert not (lib.fld / ".paper-reader" / "annotations").exists()
    assert _get(lib, pid).json()["items"][0]["id"] == _hl()["id"]


def test_annotations_fallback_when_primary_unwritable(lib):
    # 根目录下的 .paper-reader 是普通文件 → mkdir 失败，回退到 <config_dir>/state/<root_id>/
    (lib.fld / ".paper-reader").write_text("not a dir", encoding="utf-8")
    pid = lib.folder_item["id"]
    r = _put(lib, pid, [_hl()], None)
    assert r.status_code == 200, r.text
    fb = lib.cfg_dir / "state" / "fld" / "annotations" / f"{pid}.json"
    assert fb.is_file()
    assert _get(lib, pid).json()["items"][0]["id"] == _hl()["id"]


def test_annotations_errors_and_csrf(lib):
    assert _get(lib, "nope__missing").status_code == 404
    r = lib.client.put("/api/paper/nope__missing/annotations", headers=HDR, json={"items": []})
    assert r.status_code == 404
    pid = lib.folder_item["id"]
    r = lib.client.put(f"/api/paper/{pid}/annotations", json={"items": []})
    assert r.status_code == 403
    r = lib.client.put(f"/api/paper/{pid}/annotations", headers=HDR, content=b"not json",
                       )
    assert r.status_code == 400
    r = lib.client.put(f"/api/paper/{pid}/annotations", headers=HDR, json={"etag": None})
    assert r.status_code == 400 and r.json()["error"] == "invalid_annotation"


def test_state_key_sanitization(env):
    sk = env.server._state_key
    assert sk("arc__Alpha") == "arc__Alpha"
    assert sk("fld__fld__3f9c0a1b2c") == "fld__fld__3f9c0a1b2c"
    weird = "fld__a/b c"
    key = sk(weird)
    assert key.startswith("fld__a_b_c_")
    assert key == "fld__a_b_c_" + hashlib.sha1(weird.encode("utf-8")).hexdigest()[:8]
