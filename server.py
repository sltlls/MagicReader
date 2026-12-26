#!/usr/bin/env python3
"""MagicReader 本地后端（仅监听 127.0.0.1）。

提供静态前端、多根文献库扫描（归档型 / 通用型 / 旧散装兼容）、
Markdown 笔记读写、多色批注与截图资产、流式翻译与 AI 辅读（OpenAI 兼容接口）、
以及可选的 Notion 同步。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

HOME = Path.home()
# 以下旧模块常量保留作兼容（测试与启动脚本会引用）：新的根/配置以 config.json 为准。
ARCHIVE_ROOT = Path(os.environ.get("PAPER_READER_ARCHIVE", HOME / "Documents" / "ResearchNotes"))
PAPERS_DIR = ARCHIVE_ROOT / "papers"
LOOSE_DIR = Path(os.environ.get("PAPER_READER_LOOSE", HOME / "Project" / "paper_reading"))
CONFIG_DIR = Path(os.environ.get("PAPER_READER_CONFIG", HOME / ".config" / "paper-reader"))
KIMI_ENV = CONFIG_DIR / "kimi.env"
LLM_ENV = CONFIG_DIR / "llm.env"
CONFIG_FILE = CONFIG_DIR / "config.json"
CACHE_DB = CONFIG_DIR / "cache.sqlite"
SYNC_STATE = ARCHIVE_ROOT / ".paper-reader-sync.json"
NOTION_PUBLISH = Path(
    os.environ.get(
        "PAPER_READER_PUBLISH_SCRIPT",
        HOME / ".claude" / "skills" / "research-notes" / "scripts" / "notion_publish.py",
    )
)

KIMI_DEFAULT_BASE = "https://api.kimi.com/coding/v1"
KIMI_DEFAULT_MODEL = "k3.2-flash"
KIMI_DEFAULT_EFFORT = "low"
PROMPT_VERSION = "zh-academic-v1"
DEFAULT_NOTE_TEMPLATE = "# {title} 阅读笔记\n\n"
STATE_DIR_NAME = ".paper-reader"
RESERVED_ROOT_IDS = {"archive", "loose"}
ARXIV_API_BASE = "https://export.arxiv.org/api/query"
ARXIV_PDF_BASE = "https://arxiv.org/pdf"
ARXIV_UA = "MagicReader/1.0"
ARXIV_ID_RE = re.compile(r"^((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7}))(v\d+)?$")
HIGHLIGHT_COLORS = ("yellow", "green", "blue", "pink")
ANNOTATION_TYPES = ("highlight", "image")
MAX_ANNOTATION_TEXT = 4000
MAX_ANNOTATION_NOTE = 20000
MAX_ANNOTATIONS_PER_PAPER = 5000
MAX_ASSET_BYTES = 20 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

SYSTEM_PROMPT = """你是一名专业的学术论文翻译专家，精通人工智能、机器学习、计算机视觉、机器人与系统领域的英文论文和技术报告。请把用户选中的英文片段忠实翻译成简体中文。

要求：
1. 只输出译文本身，不要解释、不要标题、不要重复原文、不要加“译文：”前缀。
2. 准确、简洁、通顺，符合中文学术写作习惯，避免翻译腔；不得遗漏限定词、否定、比较级、条件与情态（如“尚未/曾/可能”），不得夸大或补充原文没有的内容。
3. 输入是从 PDF 划选的片段，可能带断行、断词连字符或跨栏残缺：先还原成完整句子再翻译；若片段本身就是不完整的句子，只翻译片段，不擅自补全。
4. 术语用领域通用中文译名；首次出现的关键术语可在括号内保留英文原词；人名、机构名、模型名、数据集名、方法名、指标名（如 LoRA、CLIP、GPT-4V）保持英文原样。
5. 公式、变量、上下标和 LaTeX 表达式原样保留；引用编号（如 [12]）和图表编号（Fig. 3 / Table 2 / Eq. (4)）保留编号，可按中文习惯写作“图 3/表 2/式 (4)”。
6. 若片段已是中文，原样输出（仅修正明显的 OCR 断行）。
7. 不要添加原文没有的解释、背景知识或评论。"""

NOT_CONFIGURED_MESSAGE = "还没有配置模型 API Key：请在「设置 → 模型」中填写（或设置环境变量 LLM_API_KEY）。"

CHAT_SYSTEM_PROMPT = """你是一名严谨的论文阅读助手，帮助用户精读一篇学术论文。
规则：
1. 只依据下面提供的论文内容回答；内容里没有的信息不要编造，直接说明「提供的论文内容中没有提到」。
2. 引用论文内容时标注页码，如「（第 3 页）」。
3. 用简体中文回答，结构清晰（可用小标题与列表）；公式用 LaTeX（$...$ 或 $$...$$）。
4. 如果用户选中了某段文字并提问，优先解释这段文字在论文中的含义与作用。"""

CHAT_NOT_CONFIGURED_MESSAGE = "还没有配置模型 API Key：请在「设置 → 模型」中填写。"
MAX_CHAT_QUESTION = 4000
MAX_CHAT_CONTEXT = 20000
MAX_CHAT_SELECTED = 4000
MAX_CHAT_HISTORY = 12
MAX_CHAT_HISTORY_ITEM = 4000
MAX_CHAT_MESSAGES = 200
MAX_CHAT_CONTENT = 50000

app = FastAPI(title="MagicReader", docs_url=None, redoc_url=None)


# --------------------------------------------------------------------------- errors
class ApiError(Exception):
    """接口层业务错误，统一以 {error, message} 返回。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@app.exception_handler(ApiError)
async def _api_error_handler(request: Request, exc: ApiError):
    return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status)


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except Exception as exc:
        raise ApiError(400, "invalid_json", "请求体不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "请求体必须是 JSON 对象")
    return data


# --------------------------------------------------------------------------- helpers
def _sha256(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _sha1(data: str) -> str:
    return hashlib.sha1(data.encode("utf-8")).hexdigest()


def _etag_of_text(text: str) -> str:
    return _sha256(text)[:16]


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            out[k] = v
    except FileNotFoundError:
        pass
    return out


def _atomic_write_text(path: Path, text: str) -> None:
    """同目录临时文件 + fsync + os.replace 原子写入文本。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _set_config_dir(path: Path) -> None:
    """切换配置目录并同步派生的模块级路径（供 --config-dir 与测试使用）。"""
    global CONFIG_DIR, KIMI_ENV, LLM_ENV, CONFIG_FILE, CACHE_DB
    CONFIG_DIR = path
    KIMI_ENV = path / "kimi.env"
    LLM_ENV = path / "llm.env"
    CONFIG_FILE = path / "config.json"
    CACHE_DB = path / "cache.sqlite"


def _load_sync_state(path: Path | None = None) -> dict[str, Any]:
    try:
        return json.loads((path or SYNC_STATE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_sync_state(state: dict[str, Any], path: Path | None = None) -> None:
    target = path or SYNC_STATE
    _atomic_write_text(target, json.dumps(state, ensure_ascii=False, indent=1))


# --------------------------------------------------------------------------- config layer
_CONFIG_LOCK = threading.RLock()
_CONFIG_ERROR: str | None = None


def _empty_config() -> dict[str, Any]:
    return {
        "version": 1,
        "port": 8787,
        "roots": [],
        "note_template": DEFAULT_NOTE_TEMPLATE,
        "import": {"max_mb": 200, "arxiv_enabled": True, "default_root_id": None},
        "notion": {"enabled": False, "publish_script": None},
    }


def _read_config_quiet() -> dict[str, Any]:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _new_root_id(rtype: str, taken: set[str]) -> str:
    prefix = "arc" if rtype == "archive" else "fld"
    while True:
        rid = f"{prefix}-{secrets.token_hex(2)}"
        if rid not in taken and rid not in RESERVED_ROOT_IDS:
            return rid


def _normalize_path_text(value: Any, label: str, required: bool) -> str | None:
    if value is None:
        if required:
            raise ApiError(400, "invalid_path", f"{label}不能为空")
        return None
    if not isinstance(value, str):
        raise ApiError(400, "invalid_path", f"{label}必须是字符串")
    text = value.strip()
    if not text:
        if required:
            raise ApiError(400, "invalid_path", f"{label}不能为空")
        return None
    if not Path(text).expanduser().is_absolute():
        raise ApiError(400, "invalid_path", f"{label}必须是绝对路径：{text}")
    return text


def _root_path(root: dict[str, Any]) -> Path:
    return Path(root["path"]).expanduser()


def validate_config(raw: dict[str, Any], existing: dict[str, Any] | None = None, strict_ids: bool = True) -> tuple[dict[str, Any], list[str]]:
    """校验并规范化配置，返回 (规范化配置, 警告列表)；非法输入抛 ApiError。"""
    if not isinstance(raw, dict):
        raise ApiError(400, "invalid_config", "配置必须是 JSON 对象")
    existing = existing or {}
    warnings: list[str] = []

    port = raw.get("port", 8787)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ApiError(400, "invalid_port", "端口必须是 1–65535 的整数")
    note_template = raw.get("note_template", DEFAULT_NOTE_TEMPLATE)
    if not isinstance(note_template, str):
        raise ApiError(400, "invalid_note_template", "笔记模板必须是字符串")

    imp = raw.get("import") if isinstance(raw.get("import"), dict) else {}
    max_mb = imp.get("max_mb", 200)
    if isinstance(max_mb, bool) or not isinstance(max_mb, int) or not (1 <= max_mb <= 2048):
        raise ApiError(400, "invalid_max_mb", "单文件大小上限必须是 1–2048 的整数（MB）")
    arxiv_enabled = imp.get("arxiv_enabled", True)
    if not isinstance(arxiv_enabled, bool):
        raise ApiError(400, "invalid_config", "import.arxiv_enabled 必须是布尔值")
    default_root_id = imp.get("default_root_id")
    if isinstance(default_root_id, str) and not default_root_id.strip():
        default_root_id = None
    if default_root_id is not None and not isinstance(default_root_id, str):
        raise ApiError(400, "invalid_import_root", "默认导入根必须是通用型文件夹根的 id")

    roots_raw = raw.get("roots", [])
    if not isinstance(roots_raw, list):
        raise ApiError(400, "invalid_config", "roots 必须是数组")
    existing_root_ids = {r.get("id") for r in existing.get("roots", []) if isinstance(r, dict)}
    roots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for idx, r in enumerate(roots_raw):
        if not isinstance(r, dict):
            raise ApiError(400, "invalid_config", f"第 {idx + 1} 个根配置必须是对象")
        rtype = r.get("type")
        if rtype not in ("archive", "folder"):
            raise ApiError(400, "invalid_root_type", f"第 {idx + 1} 个根的 type 只能是 archive 或 folder")
        rid = str(r.get("id") or "").strip().lower()
        if not rid:
            rid = _new_root_id(rtype, seen_ids | existing_root_ids | RESERVED_ROOT_IDS)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", rid):
            raise ApiError(400, "invalid_root_id", f"根 id 不合法：{rid}")
        if strict_ids and rid in RESERVED_ROOT_IDS and rid not in existing_root_ids:
            raise ApiError(400, "invalid_root_id", f"根 id 不能使用保留值：{rid}")
        if rid in seen_ids:
            raise ApiError(400, "duplicate_root_id", f"根 id 重复：{rid}")
        seen_ids.add(rid)
        path_text = _normalize_path_text(r.get("path"), "目录路径", required=True)
        assert path_text is not None
        resolved = str(Path(path_text).expanduser())
        if resolved in seen_paths:
            raise ApiError(400, "duplicate_root_path", f"多个根指向同一个目录：{path_text}")
        seen_paths.add(resolved)
        name = str(r.get("name") or "").strip() or Path(path_text).expanduser().name or rid
        enabled = r.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ApiError(400, "invalid_config", "enabled 必须是布尔值")
        state_dir = _normalize_path_text(r.get("state_dir"), "状态目录", required=False)
        if rtype == "archive":
            group_by, recursive, notes_dir, note_mode = "category", True, None, None
        else:
            default_group = "flat" if rid == "loose" else "folder"
            group_by = r.get("group_by") or default_group
            if group_by not in ("folder", "flat"):
                raise ApiError(400, "invalid_group_by", f"group_by 只能是 folder 或 flat（根 {rid}）")
            recursive = r.get("recursive", rid != "loose")
            if not isinstance(recursive, bool):
                raise ApiError(400, "invalid_config", "recursive 必须是布尔值")
            default_mode = "sidecar" if rid == "loose" else "mirror"
            note_mode = r.get("note_mode") or default_mode
            if note_mode not in ("mirror", "sidecar"):
                raise ApiError(400, "invalid_note_mode", f"note_mode 只能是 mirror 或 sidecar（根 {rid}）")
            notes_dir = _normalize_path_text(r.get("notes_dir"), "笔记目录", required=False)
            if note_mode == "mirror" and not notes_dir:
                raise ApiError(400, "notes_dir_required", f"根「{name}」使用镜像笔记模式，需要填写笔记目录")
        roots.append({
            "id": rid, "type": rtype, "name": name, "path": path_text, "enabled": enabled,
            "group_by": group_by, "recursive": recursive, "notes_dir": notes_dir,
            "note_mode": note_mode, "state_dir": state_dir,
        })

    if default_root_id is not None:
        if not any(r["id"] == default_root_id and r["type"] == "folder" for r in roots):
            raise ApiError(400, "invalid_import_root", f"默认导入根不存在或不是通用型文件夹根：{default_root_id}")

    llm: dict[str, Any] | None = None
    if isinstance(raw.get("llm"), dict):
        src = raw["llm"]
        base = src.get("base_url", KIMI_DEFAULT_BASE)
        model = src.get("model", KIMI_DEFAULT_MODEL)
        effort = src.get("reasoning_effort", KIMI_DEFAULT_EFFORT)
        if not isinstance(base, str) or not base.strip():
            raise ApiError(400, "invalid_llm", "模型 base_url 不能为空")
        if not isinstance(model, str) or not model.strip():
            raise ApiError(400, "invalid_llm", "模型名不能为空")
        if not isinstance(effort, str):
            raise ApiError(400, "invalid_llm", "reasoning_effort 必须是字符串")
        llm = {"base_url": base.strip().rstrip("/"), "model": model.strip(), "reasoning_effort": effort.strip()}
    elif isinstance(existing.get("llm"), dict):
        llm = existing["llm"]

    notion_raw = raw.get("notion") if isinstance(raw.get("notion"), dict) else {}
    n_enabled = notion_raw.get("enabled", False)
    if not isinstance(n_enabled, bool):
        raise ApiError(400, "invalid_config", "notion.enabled 必须是布尔值")
    script = _normalize_path_text(notion_raw.get("publish_script"), "发布脚本路径", required=False)

    cfg: dict[str, Any] = {
        "version": 1, "port": port, "roots": roots, "note_template": note_template,
        "import": {"max_mb": max_mb, "arxiv_enabled": arxiv_enabled, "default_root_id": default_root_id},
        "notion": {"enabled": n_enabled, "publish_script": script},
    }
    if llm is not None:
        cfg["llm"] = llm
    for flag in ("legacy_seeded", "onboarding_done"):
        val = raw.get(flag, existing.get(flag))
        if isinstance(val, bool):
            cfg[flag] = val

    for root in roots:
        p = _root_path(root)
        if p.exists() and not p.is_dir():
            raise ApiError(400, "invalid_path", f"根路径不是文件夹：{root['path']}")
        if not p.exists():
            warnings.append(f"根目录不存在：{root['name']}（{root['path']}）")
        nd_text = root.get("notes_dir")
        if nd_text and root.get("note_mode") == "mirror":
            nd = Path(nd_text).expanduser()
            if nd.exists() and not nd.is_dir():
                raise ApiError(400, "invalid_path", f"笔记目录不是文件夹：{nd_text}")
            if not nd.exists():
                warnings.append(f"笔记目录不存在：{root['name']} → {nd_text}")
    active = [(r["name"], _root_path(r)) for r in roots if r.get("enabled", True)]
    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            a, b = active[i][1], active[j][1]
            if a == b or a in b.parents or b in a.parents:
                warnings.append(f"根目录嵌套：{active[i][0]} 与 {active[j][0]}")
    return cfg, warnings


def config_warnings(cfg: dict[str, Any]) -> list[str]:
    """生成当前配置的提示信息（目录缺失、嵌套、状态目录回退等）。"""
    warnings: list[str] = []
    for root in cfg.get("roots", []):
        p = _root_path(root)
        if not root.get("enabled", True):
            continue
        if not p.is_dir():
            warnings.append(f"根目录不存在：{root['name']}（{root['path']}）")
            continue
        if root.get("type") == "folder" and root.get("note_mode") == "mirror" and root.get("notes_dir"):
            nd = Path(root["notes_dir"]).expanduser()
            if not nd.is_dir():
                warnings.append(f"笔记目录不存在：{root['name']} → {root['notes_dir']}")
    active = [(r["name"], _root_path(r)) for r in cfg.get("roots", []) if r.get("enabled", True)]
    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            a, b = active[i][1], active[j][1]
            if a == b or a in b.parents or b in a.parents:
                warnings.append(f"根目录嵌套：{active[i][0]} 与 {active[j][0]}")
    return warnings


def save_config(cfg: dict[str, Any]) -> None:
    """原子写入 config.json。"""
    try:
        _atomic_write_text(CONFIG_FILE, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入配置文件：{type(exc).__name__}") from exc


def _legacy_publish_default() -> Path:
    return HOME / ".claude" / "skills" / "research-notes" / "scripts" / "notion_publish.py"


def _detect_legacy_config() -> dict[str, Any] | None:
    """检测旧的目录/环境变量约定，生成可无感兼容的初始配置；无旧痕迹时返回 None。"""
    roots: list[dict[str, Any]] = []
    arch_env = (os.environ.get("PAPER_READER_ARCHIVE") or "").strip()
    arch_path = Path(arch_env).expanduser() if arch_env else HOME / "Documents" / "ResearchNotes"
    if arch_env or arch_path.is_dir():
        roots.append({
            "id": "archive", "type": "archive", "name": arch_path.name or "ResearchNotes",
            "path": str(arch_path), "enabled": True, "group_by": "category", "recursive": True,
            "notes_dir": None, "note_mode": None, "state_dir": None,
        })
    loose_env = (os.environ.get("PAPER_READER_LOOSE") or "").strip()
    loose_path = Path(loose_env).expanduser() if loose_env else HOME / "Project" / "paper_reading"
    if loose_env or loose_path.is_dir():
        roots.append({
            "id": "loose", "type": "folder", "name": loose_path.name or "paper_reading",
            "path": str(loose_path), "enabled": True, "group_by": "flat", "recursive": False,
            "notes_dir": None, "note_mode": "sidecar", "state_dir": None,
        })
    pub_env = (os.environ.get("PAPER_READER_PUBLISH_SCRIPT") or "").strip()
    pub = Path(pub_env).expanduser() if pub_env else _legacy_publish_default()
    notion = {"enabled": False, "publish_script": None}
    if pub_env or pub.is_file():
        notion = {"enabled": True, "publish_script": str(pub)}
    if not roots and not notion["enabled"]:
        return None
    cfg = _empty_config()
    cfg["roots"] = roots
    cfg["notion"] = notion
    cfg["legacy_seeded"] = True
    return cfg


def ensure_config() -> dict[str, Any]:
    """读取配置；不存在时按旧约定自动迁移生成，全新用户返回 setup_required=True。"""
    global _CONFIG_ERROR
    with _CONFIG_LOCK:
        if CONFIG_FILE.is_file():
            raw = None
            err = None
            try:
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception as exc:
                err = f"配置文件损坏：{type(exc).__name__}"
            if raw is not None:
                try:
                    cfg, _warn = validate_config(raw, None, strict_ids=False)
                    _CONFIG_ERROR = None
                    return {"config": cfg, "setup_required": False, "error": None}
                except ApiError as exc:
                    err = f"配置无效：{exc.message}"
            try:
                bak = CONFIG_FILE.with_name(f"config.json.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
                CONFIG_FILE.replace(bak)
            except OSError:
                pass
            _CONFIG_ERROR = err
        legacy = _detect_legacy_config()
        if legacy is not None:
            save_config(legacy)
            return {"config": legacy, "setup_required": False, "error": _CONFIG_ERROR}
        return {"config": _empty_config(), "setup_required": True, "error": _CONFIG_ERROR}


def _notion_settings(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """合并 config.json 的 notion 段与旧环境变量，返回 {enabled, script, available}。"""
    if cfg is None:
        cfg = _read_config_quiet()
    n = cfg.get("notion") if isinstance(cfg.get("notion"), dict) else None
    script = ((n or {}).get("publish_script") or "").strip()
    enabled = bool((n or {}).get("enabled")) if n is not None else False
    env_pub = (os.environ.get("PAPER_READER_PUBLISH_SCRIPT") or "").strip()
    if not script and env_pub and n is None:
        script = env_pub
        enabled = True
    available = bool(enabled and script and Path(script).expanduser().is_file())
    return {"enabled": enabled, "script": script, "available": available}


def load_llm_config(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """读取通用 LLM 配置：环境变量 > config.json > llm.env > kimi.env > 默认值。"""
    if cfg is None:
        cfg = _read_config_quiet()
    env = os.environ
    llm_file = _read_env_file(LLM_ENV)
    kimi_file = _read_env_file(KIMI_ENV)
    llm_cfg = cfg.get("llm") if isinstance(cfg.get("llm"), dict) else {}

    api_key = ""
    key_source: str | None = None
    for name, source in (("LLM_API_KEY", "env"), ("KIMI_API_KEY", "env")):
        v = (env.get(name) or "").strip()
        if v:
            api_key, key_source = v, source
            break
    if not api_key:
        for table, source in ((llm_file, "llm.env"), (kimi_file, "kimi.env")):
            v = (table.get("LLM_API_KEY") or table.get("KIMI_API_KEY") or "").strip()
            if v:
                api_key, key_source = v, source
                break

    def pick(env_names: tuple[str, ...], cfg_key: str, file_key: str, kimi_key: str, default: str) -> str:
        for name in env_names:
            v = (env.get(name) or "").strip()
            if v:
                return v
        if cfg_key in llm_cfg and llm_cfg.get(cfg_key) is not None:
            return str(llm_cfg[cfg_key])
        v = (llm_file.get(file_key) or "").strip()
        if v:
            return v
        v = (kimi_file.get(kimi_key) or "").strip()
        if v:
            return v
        return default

    base_url = pick(("LLM_BASE_URL", "KIMI_BASE_URL"), "base_url", "LLM_BASE_URL", "KIMI_BASE_URL", KIMI_DEFAULT_BASE).rstrip("/")
    model = pick(("LLM_MODEL", "KIMI_MODEL"), "model", "LLM_MODEL", "KIMI_MODEL", KIMI_DEFAULT_MODEL)
    effort = pick(("LLM_REASONING_EFFORT", "KIMI_REASONING_EFFORT"), "reasoning_effort", "LLM_REASONING_EFFORT", "KIMI_REASONING_EFFORT", KIMI_DEFAULT_EFFORT)
    return {"api_key": api_key, "base_url": base_url, "model": model, "effort": effort, "key_source": key_source}


# 兼容别名：旧代码/测试仍通过 load_kimi_config() 读取模型配置。
load_kimi_config = load_llm_config


def _update_llm_env(api_key: str | None = None, clear: bool = False) -> None:
    """写入或清除 llm.env 中的 LLM_API_KEY（保持 0600 权限并保留其他行）。"""
    lines: list[str] = []
    if LLM_ENV.is_file():
        try:
            lines = LLM_ENV.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
    key = (api_key or "").strip()
    if key:
        out: list[str] = []
        replaced = False
        for line in lines:
            if line.strip().startswith("LLM_API_KEY="):
                if not replaced:
                    out.append(f"LLM_API_KEY={key}")
                    replaced = True
                continue
            out.append(line)
        if not replaced:
            out.append(f"LLM_API_KEY={key}")
        lines = out
    elif clear:
        lines = [line for line in lines if not line.strip().startswith("LLM_API_KEY=")]
    if not lines and not LLM_ENV.exists():
        return
    if not LLM_ENV.exists() and not key and not clear:
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        text = "\n".join(lines) + ("\n" if lines else "")
        fd, tmp_name = tempfile.mkstemp(prefix=".llm.env.", suffix=".tmp", dir=str(CONFIG_DIR))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, LLM_ENV)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入 llm.env：{type(exc).__name__}") from exc


# --------------------------------------------------------------------------- roots / state / notes
_META_LOCK = threading.RLock()


def _primary_state_dir(root: dict[str, Any]) -> Path:
    if root.get("state_dir"):
        return Path(root["state_dir"]).expanduser()
    return _root_path(root) / STATE_DIR_NAME


def _fallback_state_dir(root: dict[str, Any]) -> Path:
    return CONFIG_DIR / "state" / str(root.get("id") or "root")


def state_file(root: dict[str, Any], *parts: str, for_write: bool = False) -> Path:
    """返回根状态目录下的文件路径；写入时自动回退到配置目录下的 state/<root_id>。"""
    primary = _primary_state_dir(root)
    fallback = _fallback_state_dir(root)
    if for_write:
        for d in (primary, fallback):
            try:
                d.mkdir(parents=True, exist_ok=True)
                if os.access(d, os.W_OK):
                    return d.joinpath(*parts)
            except OSError:
                continue
        raise ApiError(500, "write_failed", "状态目录不可写")
    for d in (primary, fallback):
        p = d.joinpath(*parts)
        if p.exists():
            return p
    return primary.joinpath(*parts)


def load_root_meta(root: dict[str, Any]) -> dict[str, Any]:
    """读取 folder 根的本机索引 meta.json（不存在时返回空结构）。"""
    for d in (_primary_state_dir(root), _fallback_state_dir(root)):
        f = d / "meta.json"
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("papers"), dict):
                return data
        except Exception:
            return {"version": 1, "papers": {}}
    return {"version": 1, "papers": {}}


def save_root_meta(root: dict[str, Any], meta: dict[str, Any]) -> None:
    """原子写入 folder 根的 meta.json。"""
    target = state_file(root, "meta.json", for_write=True)
    try:
        _atomic_write_text(target, json.dumps(meta, ensure_ascii=False, indent=1) + "\n")
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入元数据：{type(exc).__name__}") from exc


def _archive_md(dir_path: Path) -> Path | None:
    if not dir_path.is_dir():
        return None
    preferred = dir_path / f"{dir_path.name}.md"
    if preferred.is_file():
        return preferred
    mds = sorted(
        p for p in dir_path.iterdir()
        if p.is_file() and p.suffix == ".md" and not p.name.startswith(".")
    )
    return mds[0] if mds else None


def _display_title(item: dict[str, Any]) -> str:
    return re.sub(r" 论文阅读笔记$", "", item.get("title") or "")


def _render_note_template(cfg: dict[str, Any], title: str) -> str:
    template = cfg.get("note_template")
    if not isinstance(template, str):
        template = DEFAULT_NOTE_TEMPLATE
    return template.replace("{title}", title)


def _note_meta(note: Path, has_note: bool) -> tuple[float | None, str | None]:
    if not has_note:
        return None, None
    try:
        mtime = note.stat().st_mtime
        etag = _etag_of_text(note.read_text(encoding="utf-8"))
        return mtime, etag
    except OSError:
        return None, None


def _iter_folder_pdfs(root_path: Path, recursive: bool) -> list[Path]:
    """列出 folder 根下的 PDF 文件（跳过隐藏目录、node_modules、.history 与符号链接目录）。"""
    out: list[Path] = []
    if not root_path.is_dir():
        return out
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d != "node_modules" and not (base / d).is_symlink()
            )
            for fn in sorted(filenames):
                if fn.startswith(".") or not fn.lower().endswith(".pdf"):
                    continue
                p = base / fn
                if p.is_file():
                    out.append(p)
    else:
        for p in sorted(root_path.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.name.lower().endswith(".pdf"):
                out.append(p)
    return out


def _resolve_binding(binding: str, root_path: Path, notes_dir: Path | None) -> Path | None:
    b = Path(binding).expanduser()
    if b.is_absolute():
        return b if b.is_file() else None
    bases = [root_path] + ([notes_dir] if notes_dir is not None else [])
    for base in bases:
        cand = base / b
        if cand.is_file():
            return cand
    return None


def _resolve_folder_note(root: dict[str, Any], pdf_path: Path, rel_path: str, meta_entry: dict[str, Any]) -> Path:
    """按 显式绑定 → 笔记目录镜像 → 同目录 sidecar → 预测新建路径 解析笔记路径。"""
    notes_dir = Path(root["notes_dir"]).expanduser() if root.get("notes_dir") else None
    note_mode = root.get("note_mode") or "mirror"
    binding = (meta_entry or {}).get("note_binding")
    if isinstance(binding, str) and binding.strip():
        resolved = _resolve_binding(binding, _root_path(root), notes_dir)
        if resolved is not None:
            return resolved
    mirror_target = notes_dir / Path(rel_path).with_suffix(".md") if (note_mode == "mirror" and notes_dir is not None) else None
    if mirror_target is not None and mirror_target.is_file():
        return mirror_target
    sidecar = pdf_path.with_suffix(".md")
    if sidecar.is_file():
        return sidecar
    return mirror_target if mirror_target is not None else sidecar


def _scan_archive_root(root: dict[str, Any]) -> list[dict[str, Any]]:
    root_path = _root_path(root)
    if not root_path.is_dir():
        return []
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    sync_state = _load_sync_state(root_path / ".paper-reader-sync.json")
    legacy_id = root.get("id") == "archive"

    def make_record(entry: dict[str, Any], dir_path: Path) -> dict[str, Any]:
        md = _archive_md(dir_path)
        pdf = dir_path / "paper.pdf"
        has_pdf = pdf.is_file()
        note = md if md else dir_path / f"{dir_path.name}.md"
        note_mtime, note_etag = _note_meta(md, md is not None) if md else (None, None)
        sync = None
        if md and note_etag:
            st = sync_state.get(str(md))
            if st:
                sync = {"state": "synced" if st.get("etag") == note_etag else "modified", "synced_at": st.get("synced_at")}
        pdf_mtime = pdf_size = None
        if has_pdf:
            try:
                st2 = pdf.stat()
                pdf_mtime, pdf_size = st2.st_mtime, st2.st_size
            except OSError:
                pass
        rel = dir_path.relative_to(root_path).as_posix()
        parent = Path(rel).parent.as_posix()
        dir_rel = "" if parent == "." else parent
        item_id = ("arc__" + dir_path.name) if legacy_id else f"arc__{root['id']}__{dir_path.name}"
        item = {
            "id": item_id, "source": "archive",
            "title": entry.get("title") or dir_path.name,
            "method": dir_path.name,
            "category": entry.get("category"), "section": entry.get("section"),
            "kind": entry.get("kind") or "paper",
            "arxiv_id": entry.get("arxiv_id"),
            "notion_url": entry.get("notion_url"), "notion_page_id": entry.get("notion_page_id"),
            "has_pdf": has_pdf, "has_note": md is not None,
            "note_name": md.name if md else None, "note_etag": note_etag, "note_mtime": note_mtime,
            "sync": sync,
            "root_id": root["id"], "root_type": "archive", "root_name": root.get("name") or root_path.name,
            "rel_path": rel, "dir_rel": dir_rel,
            "pdf_mtime": pdf_mtime, "pdf_size": pdf_size, "added_at": None,
        }
        return {"item": item, "root": root, "pdf": pdf, "note": note, "base": dir_path}

    index_entries: list[dict[str, Any]] = []
    try:
        index = json.loads((root_path / "index.json").read_text(encoding="utf-8"))
        index_entries = index.get("entries", [])
    except Exception:
        index_entries = []
    for entry in index_entries:
        local_dir = entry.get("local_dir") if isinstance(entry, dict) else None
        if not local_dir:
            continue
        dir_path = Path(local_dir)
        try:
            dir_path.resolve().relative_to(root_path.resolve())
        except Exception:
            continue
        if not dir_path.is_dir() or dir_path.name in seen:
            continue
        seen.add(dir_path.name)
        records.append(make_record(entry, dir_path))
    papers_dir = root_path / "papers"
    if papers_dir.is_dir():
        for dir_path in sorted(papers_dir.iterdir()):
            if dir_path.is_dir() and not dir_path.name.startswith(".") and dir_path.name not in seen:
                seen.add(dir_path.name)
                records.append(make_record({}, dir_path))
    return records


def _scan_folder_root(root: dict[str, Any], skip_sizes: set[int]) -> list[dict[str, Any]]:
    root_path = _root_path(root)
    if not root_path.is_dir():
        return []
    legacy_loose = root.get("id") == "loose"
    papers_meta: dict[str, Any] = {}
    if not legacy_loose:
        papers_meta = load_root_meta(root).get("papers", {})
    pdfs = _iter_folder_pdfs(root_path, bool(root.get("recursive", True)))
    records: list[dict[str, Any]] = []
    loose_records: list[tuple[float, dict[str, Any]]] = []
    for pdf in pdfs:
        if skip_sizes:
            try:
                if pdf.stat().st_size in skip_sizes:
                    continue
            except OSError:
                continue
        rel = pdf.relative_to(root_path).as_posix()
        try:
            st = pdf.stat()
        except OSError:
            continue
        if legacy_loose:
            md = pdf.with_suffix(".md")
            has_note = md.is_file()
            note_mtime, note_etag = _note_meta(md, has_note)
            item = {
                "id": "pdf__" + _sha256(pdf.name)[:12], "source": "loose",
                "title": pdf.stem, "method": pdf.stem, "category": "未归档 PDF", "section": None,
                "kind": "paper", "arxiv_id": None, "notion_url": None, "notion_page_id": None,
                "has_pdf": True, "has_note": has_note, "note_name": md.name if has_note else None,
                "note_etag": note_etag, "note_mtime": note_mtime, "sync": None,
                "root_id": "loose", "root_type": "folder", "root_name": root.get("name") or root_path.name,
                "rel_path": rel, "dir_rel": "", "pdf_mtime": st.st_mtime, "pdf_size": st.st_size,
                "added_at": None,
            }
            rec = {"item": item, "root": root, "pdf": pdf, "note": md, "base": pdf.parent}
            loose_records.append((st.st_mtime, rec))
            continue
        md_meta = papers_meta.get(rel) if isinstance(papers_meta.get(rel), dict) else {}
        note = _resolve_folder_note(root, pdf, rel, md_meta)
        has_note = note.is_file()
        note_mtime, note_etag = _note_meta(note, has_note)
        parent = Path(rel).parent.as_posix()
        dir_rel = "" if parent == "." else parent
        category = dir_rel.split("/")[0] if dir_rel else None
        title = md_meta.get("title_override") or md_meta.get("title") or pdf.stem
        item = {
            "id": f"fld__{root['id']}__{_sha1(rel)[:10]}", "source": "folder",
            "title": str(title), "method": pdf.stem, "category": category, "section": None,
            "kind": "paper", "arxiv_id": md_meta.get("arxiv_id"),
            "notion_url": None, "notion_page_id": None,
            "has_pdf": True, "has_note": has_note, "note_name": note.name if has_note else None,
            "note_etag": note_etag, "note_mtime": note_mtime, "sync": None,
            "root_id": root["id"], "root_type": "folder", "root_name": root.get("name") or root_path.name,
            "rel_path": rel, "dir_rel": dir_rel, "pdf_mtime": st.st_mtime, "pdf_size": st.st_size,
            "added_at": md_meta.get("added_at"),
        }
        records.append({"item": item, "root": root, "pdf": pdf, "note": note, "base": pdf.parent})
    if legacy_loose:
        loose_records.sort(key=lambda pair: pair[0], reverse=True)
        records = [rec for _mtime, rec in loose_records]
    return records


def _scan() -> list[dict[str, Any]]:
    """扫描所有启用的根，返回内部记录列表（含 item 与 pdf/note 路径）。"""
    cfg = ensure_config()["config"]
    roots = [r for r in cfg.get("roots", []) if r.get("enabled", True)]
    archive_records: dict[str, list[dict[str, Any]]] = {}
    archive_sizes: set[int] = set()
    for root in roots:
        if root.get("type") != "archive":
            continue
        recs = _scan_archive_root(root)
        archive_records[root["id"]] = recs
        for rec in recs:
            size = rec["item"].get("pdf_size")
            if rec["item"].get("has_pdf") and size:
                archive_sizes.add(size)
    records: list[dict[str, Any]] = []
    used_ids: set[str] = set()

    def add(rec: dict[str, Any]) -> None:
        base_id = rec["item"]["id"]
        new_id = base_id
        n = 2
        while new_id in used_ids:
            new_id = f"{base_id}-{n}"
            n += 1
        rec["item"]["id"] = new_id
        used_ids.add(new_id)
        records.append(rec)

    for root in roots:
        if root.get("type") == "archive":
            for rec in archive_records.get(root["id"], []):
                add(rec)
        elif root.get("type") == "folder":
            skip = archive_sizes if root.get("id") == "loose" else set()
            for rec in _scan_folder_root(root, skip):
                add(rec)
    return records


def build_library() -> list[dict[str, Any]]:
    """返回全部启用的根下的论文条目（供 /api/library）。"""
    return [rec["item"] for rec in _scan()]


def _resolve(pid: str) -> dict[str, Any]:
    for rec in _scan():
        if rec["item"]["id"] == pid:
            return rec
    raise HTTPException(404, "paper not found")


def resolve_item(pid: str) -> tuple[dict[str, Any], Path]:
    """兼容旧签名：返回 (item, PDF 所在目录)。"""
    rec = _resolve(pid)
    return rec["item"], rec["base"]


def _counts(records: list[dict[str, Any]]) -> dict[str, int]:
    items = [rec["item"] for rec in records]
    archive = sum(1 for x in items if x["source"] == "archive")
    folder = sum(1 for x in items if x["source"] == "folder")
    loose = sum(1 for x in items if x["source"] == "loose")
    return {"archive": archive, "folder": folder, "loose": loose, "total": len(items)}


# --------------------------------------------------------------------------- import helpers
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def parse_arxiv_input(text: str) -> tuple[str, str] | None:
    """解析 arXiv 链接或编号，返回 (无版本号 id, 原始 id)；无法识别返回 None。"""
    if not isinstance(text, str):
        return None
    s = re.sub(r"(?i)^arxiv:\s*", "", text.strip())
    if not s:
        return None
    url_like = re.match(r"(?i)^(?:https?://)?(?:www\.|export\.)?arxiv\.org/(abs|pdf)/(.+)$", s)
    if url_like:
        tail = re.split(r"[?#]", url_like.group(2), maxsplit=1)[0].strip().strip("/")
        if url_like.group(1) == "pdf" and tail.lower().endswith(".pdf"):
            tail = tail[:-4]
        s = tail
    elif "://" in s or "/abs/" in s or "/pdf/" in s:
        return None
    m = ARXIV_ID_RE.fullmatch(s)
    if not m:
        return None
    base = m.group(1)
    return base, s


def sanitize_pdf_filename(name: str, fallback: str = "import.pdf", max_len: int = 120) -> str:
    """把标题或文件名清洗为可用的 .pdf 文件名（非法字符转空格、限长、空则用 fallback）。"""
    raw = str(name or "")
    stem = raw[:-4] if raw.lower().endswith(".pdf") else raw
    stem = _norm_ws(_UNSAFE_FILENAME_RE.sub(" ", stem)).strip(" .")
    if len(stem) > max_len:
        stem = stem[:max_len].rstrip(" .")
    if not stem or stem in (".", ".."):
        fb = str(fallback or "import.pdf")
        fb_stem = fb[:-4] if fb.lower().endswith(".pdf") else fb
        stem = _norm_ws(_UNSAFE_FILENAME_RE.sub(" ", fb_stem)).strip(" .") or "import"
        if len(stem) > max_len:
            stem = stem[:max_len].rstrip(" .") or "import"
    return stem + ".pdf"


def _unique_pdf_target(dir_path: Path, filename: str) -> Path:
    """在目标目录中取不冲突的 PDF 路径：已存在则依次尝试 <stem> (2).pdf、(3)…（上限 99）。"""
    stem = filename[:-4] if filename.lower().endswith(".pdf") else filename
    target = dir_path / (stem + ".pdf")
    if not target.exists():
        return target
    for n in range(2, 100):
        cand = dir_path / f"{stem} ({n}).pdf"
        if not cand.exists():
            return cand
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    cand = dir_path / f"{stem}-{stamp}.pdf"
    k = 2
    while cand.exists():
        cand = dir_path / f"{stem}-{stamp}-{k}.pdf"
        k += 1
    return cand


def _importable_roots(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """返回可用于导入的根：已启用的通用型文件夹根。"""
    return [r for r in cfg.get("roots", []) if r.get("type") == "folder" and r.get("enabled", True)]


def _default_import_root(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """默认导入根：优先 import.default_root_id，否则第一个启用的通用型文件夹根。"""
    roots = _importable_roots(cfg)
    wanted = (cfg.get("import") or {}).get("default_root_id")
    for r in roots:
        if r["id"] == wanted:
            return r
    return roots[0] if roots else None


def _default_import_dir(root: dict[str, Any]) -> str:
    """根的默认导入子目录：递归且按文件夹分组的根用 inbox，否则顶层。"""
    if root.get("recursive", True) and (root.get("group_by") or "folder") == "folder":
        return "inbox"
    return ""


def _resolve_import_dir(root: dict[str, Any], dir_text: str | None) -> tuple[Path, str]:
    """校验目标子目录（相对 POSIX 路径，不得含 ..、点开头段或越出根），返回 (绝对目录, 规范化相对路径)。"""
    raw = dir_text.strip() if isinstance(dir_text, str) else ""
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        raise ApiError(400, "invalid_dir", "目标文件夹必须是相对于根的路径")
    parts = [seg for seg in raw.replace("\\", "/").split("/") if seg not in ("", ".")]
    if any(seg == ".." or seg.startswith(".") for seg in parts):
        raise ApiError(400, "invalid_dir", "目标文件夹不可用")
    root_path = _root_path(root)
    target = root_path.joinpath(*parts) if parts else root_path
    try:
        target.resolve().relative_to(root_path.resolve())
    except Exception as exc:
        raise ApiError(400, "invalid_dir", "目标文件夹不可用") from exc
    if target.exists() and not target.is_dir():
        raise ApiError(400, "invalid_dir", "目标路径不是文件夹")
    return target, "/".join(parts)


def _resolve_import_target(cfg: dict[str, Any], root_id: str | None, dir_text: str | None) -> tuple[dict[str, Any], Path, str]:
    """解析导入目标根与目录；root_id 缺省用默认导入根，dir 缺省用该根的默认导入目录。"""
    root: dict[str, Any] | None = None
    if root_id:
        root = next((r for r in _importable_roots(cfg) if r["id"] == root_id), None)
    else:
        root = _default_import_root(cfg)
    if root is None:
        raise ApiError(400, "not_importable_root", "请选择通用型文件夹根（归档型根不支持导入）")
    if dir_text is None:
        dir_text = _default_import_dir(root)
    target_dir, rel_dir = _resolve_import_dir(root, dir_text)
    return root, target_dir, rel_dir


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _new_part_path(dir_path: Path, stem: str) -> Path:
    safe = re.sub(r"[^\w.\-]", "_", stem)[:40] or "upload"
    return dir_path / f".{safe}.{secrets.token_hex(4)}.part"


def _find_record_by_pdf(root_id: str, pdf_path: Path) -> dict[str, Any] | None:
    """在扫描结果中查找 root_id 下对应 PDF 路径的记录。"""
    try:
        target = pdf_path.resolve()
    except OSError:
        return None
    for rec in _scan():
        if rec["item"].get("root_id") != root_id or not rec.get("pdf"):
            continue
        try:
            if rec["pdf"].resolve() == target:
                return rec
        except OSError:
            continue
    return None


async def _stream_upload_to_part(request: Request, target_dir: Path, stem: str, max_bytes: int, max_mb: int) -> tuple[Path, str]:
    """把上传请求体流式写入目标目录下的 .part 临时文件，校验大小上限与 %PDF- 头。"""
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise ApiError(413, "too_large", f"文件超过 {max_mb} MB 上限")
        except ValueError:
            pass
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ApiError(500, "write_failed", "目标目录不可写") from exc
    tmp = _new_part_path(target_dir, stem)
    hasher = hashlib.sha256()
    total = 0
    head = b""
    try:
        with open(tmp, "wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ApiError(413, "too_large", f"文件超过 {max_mb} MB 上限")
                if len(head) < 5:
                    head += chunk[: 5 - len(head)]
                hasher.update(chunk)
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        if head[:5] != b"%PDF-":
            raise ApiError(400, "not_pdf", "文件不是有效的 PDF（可能是网页或损坏文件）")
        return tmp, hasher.hexdigest()
    except ApiError:
        tmp.unlink(missing_ok=True)
        raise
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"写入失败：{type(exc).__name__}") from exc


def _parse_arxiv_feed(xml_bytes: bytes) -> dict[str, Any] | None:
    """解析 arXiv Atom 响应；XML 非法抛 ValueError，查无此文或标题为 Error 返回 None。"""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError("invalid atom xml") from exc
    entry = root.find(f"{_ATOM_NS}entry")
    if entry is None:
        return None
    title = _norm_ws(entry.findtext(f"{_ATOM_NS}title") or "")
    if not title or title.lower() == "error":
        return None
    authors = [_norm_ws(a.findtext(f"{_ATOM_NS}name") or "") for a in entry.findall(f"{_ATOM_NS}author")]
    authors = [a for a in authors if a]
    published = (entry.findtext(f"{_ATOM_NS}published") or "").strip()
    year = int(published[:4]) if published[:4].isdigit() else None
    cat_el = entry.find(f"{_ARXIV_NS}primary_category")
    return {
        "title": title, "authors": authors, "year": year,
        "abstract": _norm_ws(entry.findtext(f"{_ATOM_NS}summary") or ""),
        "category": cat_el.get("term") if cat_el is not None else None,
    }


async def _fetch_arxiv_metadata(base_id: str) -> dict[str, Any]:
    """请求 arXiv API 获取标题/作者/年份/摘要；失败按 arxiv_not_found / arxiv_unreachable 报错。"""
    url = f"{ARXIV_API_BASE}?id_list={base_id}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": ARXIV_UA})
    except httpx.HTTPError as exc:
        raise ApiError(502, "arxiv_unreachable", "无法连接 arXiv，请稍后重试") from exc
    if resp.status_code == 404:
        raise ApiError(404, "arxiv_not_found", "arXiv 上找不到该编号")
    if resp.status_code != 200:
        raise ApiError(502, "arxiv_unreachable", f"arXiv 返回 HTTP {resp.status_code}")
    try:
        info = _parse_arxiv_feed(resp.content)
    except ValueError as exc:
        raise ApiError(502, "arxiv_unreachable", "arXiv 返回了无法解析的内容") from exc
    if info is None:
        raise ApiError(404, "arxiv_not_found", "arXiv 上找不到该编号")
    return info


async def _download_arxiv_pdf(versioned_id: str, target_dir: Path, stem: str, max_bytes: int, max_mb: int) -> Path:
    """流式下载 arXiv PDF 到目标目录下的 .part 临时文件，校验大小上限与 %PDF- 头。"""
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ApiError(500, "write_failed", "目标目录不可写") from exc
    tmp = _new_part_path(target_dir, stem)
    timeout = httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=30.0)
    head = b""
    total = 0
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", f"{ARXIV_PDF_BASE}/{versioned_id}", headers={"User-Agent": ARXIV_UA}) as resp:
                if resp.status_code == 404:
                    raise ApiError(404, "arxiv_not_found", "arXiv 上找不到该编号的 PDF")
                if resp.status_code != 200:
                    raise ApiError(502, "arxiv_unreachable", f"arXiv 下载失败（HTTP {resp.status_code}）")
                with open(tmp, "wb") as fh:
                    async for chunk in resp.aiter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise ApiError(413, "too_large", f"文件超过 {max_mb} MB 上限")
                        if len(head) < 5:
                            head += chunk[: 5 - len(head)]
                        fh.write(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
        if head[:5] != b"%PDF-":
            raise ApiError(502, "not_pdf", "arXiv 返回的不是 PDF（可能是错误页面）")
        return tmp
    except ApiError:
        tmp.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(502, "arxiv_unreachable", "无法连接 arXiv，请稍后重试") from exc
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"写入失败：{type(exc).__name__}") from exc


# --------------------------------------------------------------------------- models


class NotePut(BaseModel):
    content: str
    base_etag: str | None = None


class TranslateReq(BaseModel):
    text: str
    paper_id: str | None = None
    title: str | None = None
    page: int | None = None


class ChatReq(BaseModel):
    paper_id: str | None = None
    title: str | None = None
    question: str = ""
    context: str = ""
    selected_text: str | None = None
    history: list[dict[str, Any]] | None = None


# --------------------------------------------------------------------------- middleware
class CsrfGuardMiddleware:
    """纯 ASGI 中间件：写请求必须带 X-Paper-Reader 头，避免 BaseHTTPMiddleware 包装流式响应。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("path", "").startswith("/api/")
            and scope.get("method", "GET") not in ("GET", "HEAD", "OPTIONS")
        ):
            headers = dict(scope.get("headers") or [])
            if headers.get(b"x-paper-reader") != b"1":
                response = JSONResponse(
                    {"error": "forbidden", "message": "missing X-Paper-Reader header"}, status_code=403
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(CsrfGuardMiddleware)


# --------------------------------------------------------------------------- api: health / library
@app.get("/api/health")
def api_health():
    st = ensure_config()
    cfg = st["config"]
    llm = load_llm_config(cfg)
    records = _scan()
    counts = _counts(records)
    per_root: dict[str, int] = {}
    for rec in records:
        rid = rec["item"].get("root_id")
        if rid:
            per_root[rid] = per_root.get(rid, 0) + 1
    roots_info = []
    archive_root = ""
    loose_root = ""
    for root in cfg.get("roots", []):
        p = _root_path(root)
        roots_info.append({
            "id": root["id"], "name": root["name"], "type": root["type"], "path": str(p),
            "exists": p.is_dir(), "enabled": bool(root.get("enabled", True)),
            "count": per_root.get(root["id"], 0),
        })
        if root.get("type") == "archive" and not archive_root:
            archive_root = str(p)
        if root.get("id") == "loose":
            loose_root = str(p)
    body: dict[str, Any] = {
        "ok": True,
        "kimi_configured": bool(llm["api_key"]),
        "kimi_model": llm["model"],
        "llm_configured": bool(llm["api_key"]),
        "llm_model": llm["model"],
        "archive_root": archive_root,
        "loose_root": loose_root,
        "counts": counts,
        "setup_required": bool(st["setup_required"]),
        "roots": roots_info,
        "warnings": config_warnings(cfg),
        "notion_enabled": _notion_settings(cfg)["available"],
        "config_dir": str(CONFIG_DIR),
    }
    if st.get("error"):
        body["config_error"] = st["error"]
    if _CONFIG_ERROR:
        body.setdefault("config_error", _CONFIG_ERROR)
    return body


@app.get("/api/library")
def api_library():
    return {"items": build_library()}


@app.post("/api/rescan")
def api_rescan():
    records = _scan()
    return {"ok": True, "counts": _counts(records)}


# --------------------------------------------------------------------------- api: import
@app.post("/api/import/upload")
async def api_import_upload(request: Request, root_id: str = "", dir: str | None = None, name: str = ""):
    cfg = ensure_config()["config"]
    root, target_dir, _rel_dir = _resolve_import_target(cfg, root_id or None, dir)
    raw_name = str(name or "").replace("\\", "/").split("/")[-1].strip()
    if not raw_name or raw_name in (".", ".."):
        raise ApiError(400, "invalid_name", "文件名无效")
    filename = sanitize_pdf_filename(raw_name, fallback="import.pdf", max_len=180)
    imp = cfg.get("import") or {}
    max_mb = int(imp.get("max_mb") or 200)
    tmp, digest = await _stream_upload_to_part(request, target_dir, Path(filename).stem, max_mb * 1024 * 1024, max_mb)
    dst = target_dir / filename
    try:
        if dst.exists():
            if _file_sha256(dst) == digest:
                tmp.unlink(missing_ok=True)
                rec = _find_record_by_pdf(root["id"], dst)
                rel = rec["item"]["rel_path"] if rec else dst.relative_to(_root_path(root)).as_posix()
                return {"ok": True, "created": False, "skipped": "same_content",
                        "item": rec["item"] if rec else None, "path": rel}
            dst = _unique_pdf_target(target_dir, filename)
        os.replace(tmp, dst)
    except ApiError:
        tmp.unlink(missing_ok=True)
        raise
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"无法写入文件：{type(exc).__name__}") from exc
    rel = dst.relative_to(_root_path(root)).as_posix()
    rec = _find_record_by_pdf(root["id"], dst)
    return {"ok": True, "created": True, "skipped": None, "item": rec["item"] if rec else None, "path": rel}


@app.post("/api/import/arxiv")
async def api_import_arxiv(request: Request):
    body = await _json_body(request)
    cfg = ensure_config()["config"]
    imp = cfg.get("import") or {}
    if imp.get("arxiv_enabled") is False:
        raise ApiError(400, "arxiv_disabled", "已关闭从 arXiv 导入（可在设置中开启）")
    parsed = parse_arxiv_input(body.get("input")) if isinstance(body.get("input"), str) else None
    if parsed is None:
        raise ApiError(400, "invalid_arxiv_id", "无法识别的 arXiv 链接或 ID")
    base_id, versioned_id = parsed
    root_id = body.get("root_id") if isinstance(body.get("root_id"), str) and body.get("root_id") else None
    dir_text = body.get("dir") if isinstance(body.get("dir"), str) else None
    root, target_dir, _rel_dir = _resolve_import_target(cfg, root_id, dir_text)
    root_path = _root_path(root)
    # 去重：同一根 meta 里已有同 arxiv_id 且 PDF 仍在 → 直接返回已有条目
    if root["id"] != "loose":
        meta = load_root_meta(root)
        for rel, entry in meta.get("papers", {}).items():
            if isinstance(entry, dict) and entry.get("arxiv_id") == base_id:
                pdf_path = root_path / rel
                if pdf_path.is_file():
                    rec = _find_record_by_pdf(root["id"], pdf_path)
                    item = rec["item"] if rec else None
                    return {"ok": True, "existing": True, "created": False, "item_id": item["id"] if item else None,
                            "item": item, "arxiv_id": base_id, "title": entry.get("title") or pdf_path.stem, "path": rel}
    info = await _fetch_arxiv_metadata(base_id)
    max_mb = int(imp.get("max_mb") or 200)
    filename = sanitize_pdf_filename(info["title"], fallback=f"arxiv-{base_id}", max_len=120)
    tmp = await _download_arxiv_pdf(versioned_id, target_dir, Path(filename).stem, max_mb * 1024 * 1024, max_mb)
    try:
        dst = target_dir / filename
        if dst.exists():
            dst = _unique_pdf_target(target_dir, filename)
        os.replace(tmp, dst)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"无法写入文件：{type(exc).__name__}") from exc
    rel = dst.relative_to(root_path).as_posix()
    if root["id"] != "loose":
        with _META_LOCK:
            meta = load_root_meta(root)
            prev = meta["papers"].get(rel) if isinstance(meta["papers"].get(rel), dict) else {}
            entry = dict(prev)
            entry.update({
                "title": info["title"], "title_override": prev.get("title_override"),
                "arxiv_id": base_id, "authors": info["authors"], "year": info["year"],
                "abstract": info["abstract"], "added_at": _now_iso(), "imported_from": "arxiv",
            })
            if info.get("category"):
                entry["arxiv_category"] = info["category"]
            meta["papers"][rel] = entry
            save_root_meta(root, meta)
    rec = _find_record_by_pdf(root["id"], dst)
    item = rec["item"] if rec else None
    return {"ok": True, "existing": False, "created": True, "item_id": item["id"] if item else None,
            "item": item, "title": info["title"], "arxiv_id": base_id, "path": rel}


# --------------------------------------------------------------------------- api: config
def _config_payload() -> dict[str, Any]:
    st = ensure_config()
    cfg = st["config"]
    llm = load_llm_config(cfg)
    out: dict[str, Any] = {
        "config": cfg,
        "config_dir": str(CONFIG_DIR),
        "setup_required": bool(st["setup_required"]),
        "warnings": config_warnings(cfg),
        "llm_key_configured": bool(llm["api_key"]),
        "llm_key_source": llm.get("key_source"),
        "effective_llm": {"base_url": llm["base_url"], "model": llm["model"], "reasoning_effort": llm["effort"]},
        "notion_enabled": _notion_settings(cfg)["available"],
    }
    err = st.get("error") or _CONFIG_ERROR
    if err:
        out["config_error"] = err
    return out


@app.get("/api/config")
def api_get_config():
    return _config_payload()


@app.put("/api/config")
async def api_put_config(request: Request):
    body = await _json_body(request)
    create_dirs = bool(body.pop("create_dirs", False))
    st = ensure_config()
    with _CONFIG_LOCK:
        cfg, _warnings = validate_config(body, st["config"])
        if create_dirs:
            for root in cfg["roots"]:
                try:
                    _root_path(root).mkdir(parents=True, exist_ok=True)
                    if root["type"] == "folder" and root.get("notes_dir") and root.get("note_mode") == "mirror":
                        Path(root["notes_dir"]).expanduser().mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
        save_config(cfg)
    warnings = config_warnings(cfg)
    return {"ok": True, "config": cfg, "warnings": warnings}


@app.put("/api/config/llm")
async def api_put_config_llm(request: Request):
    body = await _json_body(request)
    with _CONFIG_LOCK:
        st = ensure_config()
        existing = st["config"]
        cfg = json.loads(json.dumps(existing))
        llm = dict(cfg.get("llm") or {})
        for key in ("base_url", "model", "reasoning_effort"):
            if key in body and body[key] is not None:
                val = body[key]
                if not isinstance(val, str):
                    raise ApiError(400, "invalid_llm", f"{key} 必须是字符串")
                val = val.strip()
                if key == "base_url":
                    val = val.rstrip("/")
                    if not val:
                        raise ApiError(400, "invalid_llm", "模型 base_url 不能为空")
                elif key == "model" and not val:
                    raise ApiError(400, "invalid_llm", "模型名不能为空")
                llm[key] = val
        api_key = body.get("api_key")
        if api_key is not None and not isinstance(api_key, str):
            raise ApiError(400, "invalid_key", "api_key 必须是字符串")
        api_key = (api_key or "").strip()
        if "\n" in api_key or "\r" in api_key:
            raise ApiError(400, "invalid_key", "api_key 不能包含换行符")
        clear_key = bool(body.get("clear_key"))
        if llm:
            cfg["llm"] = llm
        if not CONFIG_FILE.exists():
            cfg.setdefault("onboarding_done", True)
        save_config(cfg)
        _update_llm_env(api_key=api_key or None, clear=clear_key)
    return _config_payload()


@app.post("/api/config/test-llm")
async def api_test_llm(request: Request):
    body: dict[str, Any] = {}
    try:
        raw = await request.body()
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                body = parsed
    except Exception:
        body = {}
    cfg = load_llm_config()
    api_key = str(body.get("api_key") or "").strip() or cfg["api_key"]
    base_url = (str(body.get("base_url") or "").strip() or cfg["base_url"]).rstrip("/")
    model = str(body.get("model") or "").strip() or cfg["model"]
    if not api_key:
        return {"ok": False, "message": "还没有配置 API Key"}
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 16, "stream": False}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "MagicReader/1.0"}
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            resp = await client.post(base_url + "/chat/completions", headers=headers, json=payload)
        latency = int((time.perf_counter() - t0) * 1000)
        ok = resp.status_code == 200
        return {"ok": ok, "status": resp.status_code, "latency_ms": latency,
                "message": ("连接成功" if ok else f"服务返回 HTTP {resp.status_code}")}
    except Exception as exc:
        latency = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": latency, "message": f"连接失败：{type(exc).__name__}"}


@app.post("/api/config/validate-path")
async def api_validate_path(request: Request):
    body = await _json_body(request)
    kind = body.get("kind") or "dir"
    raw = body.get("path")
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "exists": False, "is_dir": False, "is_file": False, "writable": False,
                "resolved": "", "message": "请输入路径"}
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        return {"ok": False, "exists": False, "is_dir": False, "is_file": False, "writable": False,
                "resolved": "", "message": "请输入绝对路径（可以用 ~ 开头）"}
    exists = p.exists()
    is_dir = p.is_dir()
    is_file = p.is_file()
    probe = p if exists else p.parent
    writable = bool(probe.exists() and os.access(probe, os.W_OK))
    if kind == "dir":
        if not exists:
            msg = "目录不存在（保存时可自动创建）" if writable else "目录不存在，且上级目录不可写"
            ok = False
        elif is_dir:
            msg = "目录可用" if writable else "目录存在但不可写"
            ok = writable
        else:
            msg = "该路径不是文件夹"
            ok = False
    else:
        suffix = ".md" if kind == "md" else ".pdf"
        if not exists:
            msg = "文件不存在"
            ok = False
        elif not is_file:
            msg = "该路径不是文件"
            ok = False
        elif p.suffix.lower() != suffix:
            msg = f"需要 {suffix} 文件"
            ok = False
        else:
            msg = "文件可用"
            ok = True
    return {"ok": ok, "exists": exists, "is_dir": is_dir, "is_file": is_file, "writable": writable,
            "resolved": str(p.resolve()) if exists else str(p), "message": msg}


@app.get("/api/fs/browse")
def api_fs_browse(path: str | None = None, kind: str = "md"):
    home = HOME.resolve()
    raw = (path or "").strip() or str(home)
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ApiError(400, "invalid_path", "请输入绝对路径")
    target = p.resolve()
    if not target.is_relative_to(home):
        raise ApiError(403, "outside_home", "只能浏览主目录下的路径")
    if not target.is_dir():
        raise ApiError(404, "not_found", "目录不存在")
    if kind not in ("md", "pdf", "any"):
        raise ApiError(400, "invalid_kind", "kind 只能是 md、pdf 或 any")
    suffix = {"md": ".md", "pdf": ".pdf"}.get(kind)
    dirs = sorted(
        d.name for d in target.iterdir()
        if d.is_dir() and not d.name.startswith(".") and not d.is_symlink()
    )
    files = sorted(
        f.name for f in target.iterdir()
        if f.is_file() and not f.name.startswith(".")
        and (suffix is None or f.suffix.lower() == suffix)
    )
    parent = str(target.parent) if target != home else None
    return {"path": str(target), "parent": parent, "dirs": dirs, "files": files}


# --------------------------------------------------------------------------- api: notes / pdf / assets
@app.get("/api/paper/{pid}/note")
def api_get_note(pid: str):
    rec = _resolve(pid)
    item, md = rec["item"], rec["note"]
    cfg = ensure_config()["config"]
    if not md.is_file():
        return {
            "exists": False, "content": "", "etag": None, "mtime": None, "path": str(md),
            "note_dir": str(md.parent), "blank_content": _render_note_template(cfg, _display_title(item)),
        }
    text = md.read_text(encoding="utf-8")
    return {
        "exists": True, "content": text, "etag": _etag_of_text(text),
        "mtime": md.stat().st_mtime, "path": str(md), "note_dir": str(md.parent),
    }


def _backup_note(md: Path) -> None:
    if not md.is_file():
        return
    hist = md.parent / ".history"
    hist.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = hist / f"{md.name}.{stamp}.md"
    try:
        dst.write_bytes(md.read_bytes())
        backups = sorted(hist.glob(f"{md.name}.*.md"))
        for old in backups[:-30]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


@app.put("/api/paper/{pid}/note")
def api_put_note(pid: str, body: NotePut):
    rec = _resolve(pid)
    md = rec["note"]
    exists = md.is_file()
    current = md.read_text(encoding="utf-8") if exists else ""
    cur_etag = _etag_of_text(current) if exists else None
    if body.base_etag != cur_etag:
        return JSONResponse(
            {"error": "conflict", "etag": cur_etag, "content": current,
             "mtime": md.stat().st_mtime if exists else None},
            status_code=409,
        )
    if exists and body.content == current:
        return {"exists": True, "etag": cur_etag, "mtime": md.stat().st_mtime, "unchanged": True}
    _backup_note(md)
    try:
        md.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(md, body.content)
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入笔记：{type(exc).__name__}") from exc
    new_etag = _etag_of_text(body.content)
    return {"exists": True, "etag": new_etag, "mtime": md.stat().st_mtime}


@app.put("/api/paper/{pid}/note-binding")
async def api_put_note_binding(pid: str, request: Request):
    rec = _resolve(pid)
    item, root = rec["item"], rec["root"]
    if item["source"] != "folder":
        raise ApiError(400, "not_supported", "归档型根的笔记路径固定，不支持绑定")
    body = await _json_body(request)
    binding = body.get("path")
    root_path = _root_path(root)
    with _META_LOCK:
        meta = load_root_meta(root)
        entry = meta["papers"].setdefault(item["rel_path"], {})
        if binding is None or (isinstance(binding, str) and not binding.strip()):
            entry.pop("note_binding", None)
            stored = None
        else:
            if not isinstance(binding, str):
                raise ApiError(400, "invalid_path", "path 必须是字符串或 null")
            p = Path(binding.strip()).expanduser()
            if not p.is_absolute():
                raise ApiError(400, "invalid_path", "请输入绝对路径（可以用 ~ 开头）")
            if p.suffix.lower() != ".md":
                raise ApiError(400, "not_markdown", "只能关联 .md 文件")
            if not p.is_file():
                raise ApiError(404, "not_found", "笔记文件不存在")
            stored = _binding_value(p.resolve(), root, root_path)
            entry["note_binding"] = stored
        entry["updated_at"] = _now_iso()
        save_root_meta(root, meta)
    return {"ok": True, "note_binding": stored}


def _binding_value(path: Path, root: dict[str, Any], root_path: Path) -> str:
    try:
        return path.relative_to(root_path.resolve()).as_posix()
    except ValueError:
        pass
    if root.get("notes_dir"):
        try:
            return path.relative_to(Path(root["notes_dir"]).expanduser().resolve()).as_posix()
        except ValueError:
            pass
    return str(path)


@app.get("/api/paper/{pid}/pdf")
def api_get_pdf(pid: str):
    rec = _resolve(pid)
    pdf = rec["pdf"]
    if pdf is None or not pdf.is_file():
        raise HTTPException(404, "pdf not found")
    return FileResponse(str(pdf), media_type="application/pdf", filename=pdf.name)


def _asset_base(rec: dict[str, Any]) -> Path:
    return rec["note"].parent


@app.get("/api/paper/{pid}/asset/{rel:path}")
def api_get_asset(pid: str, rel: str):
    rec = _resolve(pid)
    base = _asset_base(rec)
    parts = Path(rel).parts
    if any(p.startswith(".") or p in ("..", "") for p in parts):
        raise HTTPException(404, "asset not found")
    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()) or not target.is_file():
        raise HTTPException(404, "asset not found")
    return FileResponse(str(target))


def _unique_asset_path(dir_path: Path, page: int) -> Path:
    """生成不冲突的截图文件名：<YYYYMMDD-HHMMSS>-p<page>.png（同秒冲突加 -2、-3…）。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = dir_path / f"{stamp}-p{page}.png"
    if not target.exists():
        return target
    n = 2
    while True:
        cand = dir_path / f"{stamp}-p{page}-{n}.png"
        if not cand.exists():
            return cand
        n += 1


@app.post("/api/paper/{pid}/assets")
async def api_upload_asset(pid: str, request: Request, page: str | None = None):
    rec = _resolve(pid)
    raw_page = (page or "").strip()
    if not re.fullmatch(r"\d{1,6}", raw_page) or int(raw_page) < 1:
        raise ApiError(400, "invalid_page", "page 必须是正整数")
    page_num = int(raw_page)
    note = rec["note"]
    asset_dir = _asset_base(rec) / "assets" / note.stem
    max_mb_text = str(MAX_ASSET_BYTES // (1024 * 1024))
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_ASSET_BYTES:
                raise ApiError(413, "too_large", f"图片超过 {max_mb_text} MB 上限")
        except ValueError:
            pass
    assets_parent = asset_dir.parent
    created_dirs = [d for d in (assets_parent, asset_dir) if not d.exists()]
    try:
        asset_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ApiError(500, "write_failed", "资产目录不可写") from exc
    tmp = asset_dir / f".{note.stem}.{secrets.token_hex(4)}.part"

    def cleanup() -> None:
        tmp.unlink(missing_ok=True)
        for d in reversed(created_dirs):
            try:
                d.rmdir()
            except OSError:
                pass

    total = 0
    head = b""
    try:
        with open(tmp, "wb") as fh:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_ASSET_BYTES:
                    raise ApiError(413, "too_large", f"图片超过 {max_mb_text} MB 上限")
                if len(head) < 8:
                    head += chunk[: 8 - len(head)]
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        if head[:8] != PNG_MAGIC:
            raise ApiError(400, "not_png", "文件不是有效的 PNG 图片")
        dst = _unique_asset_path(asset_dir, page_num)
        os.replace(tmp, dst)
    except ApiError:
        cleanup()
        raise
    except OSError as exc:
        cleanup()
        raise ApiError(500, "write_failed", f"写入失败：{type(exc).__name__}") from exc
    rel = f"assets/{note.stem}/{dst.name}"
    return {"ok": True, "rel": rel, "url": f"/api/paper/{quote(pid, safe='')}/asset/{rel}",
            "filename": dst.name, "page": page_num}


@app.delete("/api/paper/{pid}/assets/{rel:path}")
def api_delete_asset(pid: str, rel: str):
    rec = _resolve(pid)
    base = _asset_base(rec)
    parts = Path(rel).parts
    if (len(parts) < 2 or parts[0] != "assets"
            or any(p.startswith(".") or p in ("..", "") for p in parts)
            or not parts[-1].lower().endswith(".png")):
        raise HTTPException(404, "asset not found")
    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()) or not target.is_file():
        raise HTTPException(404, "asset not found")
    try:
        target.unlink()
    except OSError as exc:
        raise ApiError(500, "write_failed", f"删除失败：{type(exc).__name__}") from exc
    return {"ok": True}


# --------------------------------------------------------------------------- annotations
_ANN_LOCK = threading.RLock()
CHAT_LOCK = threading.RLock()


def _state_key(pid: str) -> str:
    """把论文 id 转成可安全用作文件名的 key；被转义过的 id 追加短哈希防重名。"""
    key = re.sub(r"[^A-Za-z0-9._-]", "_", pid)
    if key != pid:
        key = f"{key}_{_sha1(pid)[:8]}"
    return key


def _annotations_file(root: dict[str, Any], pid: str, for_write: bool = False) -> Path:
    return state_file(root, "annotations", f"{_state_key(pid)}.json", for_write=for_write)


def _read_annotations(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    """读取批注文件；不存在或损坏时返回 ([], None)。"""
    if not path.is_file():
        return [], None
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except Exception:
        return [], None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = []
    return items, _etag_of_text(text)


def _validate_annotation_item(raw: Any, idx: int) -> dict[str, Any]:
    """校验并规范化单条批注；非法抛 ApiError(400, invalid_annotation)。"""
    def bad(msg: str) -> ApiError:
        return ApiError(400, "invalid_annotation", f"第 {idx + 1} 条批注无效：{msg}")

    if not isinstance(raw, dict):
        raise bad("必须是对象")
    aid = raw.get("id")
    if not isinstance(aid, str) or not aid.strip() or len(aid) > 80 or re.search(r"\s", aid):
        raise bad("id 无效")
    atype = raw.get("type")
    if atype not in ANNOTATION_TYPES:
        raise bad("type 只能是 highlight 或 image")
    color = raw.get("color")
    if color is not None and color not in HIGHLIGHT_COLORS:
        raise bad("color 不合法")
    if atype == "highlight" and color is None:
        raise bad("高亮必须指定颜色")
    page = raw.get("page")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise bad("page 必须是 ≥1 的整数")
    rects_raw = raw.get("rects")
    if not isinstance(rects_raw, list) or not rects_raw or len(rects_raw) > 200:
        raise bad("rects 必须是非空数组")
    rects: list[list[float]] = []
    for rect in rects_raw:
        if not isinstance(rect, list) or len(rect) != 4:
            raise bad("rects 每项必须是 4 个数字")
        vals: list[float] = []
        for v in rect:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not (0 <= v <= 1):
                raise bad("rects 坐标必须在 0..1 之间")
            vals.append(round(float(v), 5))
        if vals[2] <= 0 or vals[3] <= 0 or vals[0] + vals[2] > 1.00001 or vals[1] + vals[3] > 1.00001:
            raise bad("rects 宽高必须为正且不能越出页面")
        rects.append(vals)
    text = raw.get("text", "")
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise bad("text 必须是字符串")
    note = raw.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise bad("note 必须是字符串")
    now = _now_iso()
    times: dict[str, str] = {}
    for key in ("created_at", "updated_at"):
        val = raw.get(key)
        if val is None:
            val = now
        elif not isinstance(val, str) or not val.strip():
            raise bad(f"{key} 必须是字符串")
        times[key] = val[:40]
    item: dict[str, Any] = {
        "id": aid.strip(), "type": atype, "color": color, "page": page, "rects": rects,
        "text": text[:MAX_ANNOTATION_TEXT], "note": note[:MAX_ANNOTATION_NOTE],
    }
    if atype == "image":
        asset = raw.get("asset")
        if not isinstance(asset, str) or not asset.strip():
            raise bad("截图批注必须带 asset")
        if "\\" in asset:
            raise bad("asset 必须是 assets/ 下的相对路径")
        a = asset.strip()
        parts = a.split("/")
        if a.startswith("/") or any(p in ("", ".", "..") for p in parts) or parts[0] != "assets" or len(parts) < 2:
            raise bad("asset 必须是 assets/ 下的相对路径")
        item["asset"] = a
    elif raw.get("asset") is not None:
        raise bad("高亮批注不能带 asset")
    item["created_at"] = times["created_at"]
    item["updated_at"] = times["updated_at"]
    return item


@app.get("/api/paper/{pid}/annotations")
def api_get_annotations(pid: str):
    rec = _resolve(pid)
    path = state_file(rec["root"], "annotations", f"{_state_key(pid)}.json")
    items, etag = _read_annotations(path)
    return {"version": 1, "paper_id": pid, "items": items, "etag": etag}


@app.put("/api/paper/{pid}/annotations")
async def api_put_annotations(pid: str, request: Request):
    rec = _resolve(pid)
    root = rec["root"]
    body = await _json_body(request)
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        raise ApiError(400, "invalid_annotation", "items 必须是数组")
    if len(raw_items) > MAX_ANNOTATIONS_PER_PAPER:
        raise ApiError(400, "invalid_annotation", "批注数量过多")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(raw_items):
        item = _validate_annotation_item(raw, idx)
        if item["id"] in seen:
            raise ApiError(400, "invalid_annotation", f"批注 id 重复：{item['id']}")
        seen.add(item["id"])
        items.append(item)
    base_etag = body.get("base_etag")
    with _ANN_LOCK:
        cur_items, cur_etag = _read_annotations(state_file(root, "annotations", f"{_state_key(pid)}.json"))
        if base_etag != cur_etag:
            return JSONResponse({"error": "conflict", "etag": cur_etag, "items": cur_items,
                                 "message": "批注已在别处更新"}, status_code=409)
        text = json.dumps({"version": 1, "paper_id": pid, "items": items}, ensure_ascii=False, indent=1) + "\n"
        target = state_file(root, "annotations", f"{_state_key(pid)}.json", for_write=True)
        try:
            _atomic_write_text(target, text)
        except OSError as exc:
            raise ApiError(500, "write_failed", f"无法写入批注：{type(exc).__name__}") from exc
        return {"ok": True, "etag": _etag_of_text(text), "count": len(items)}


def _chat_file(root: dict[str, Any], pid: str, for_write: bool = False) -> Path:
    return state_file(root, "chats", f"{_state_key(pid)}.json", for_write=for_write)


def _read_chat(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    """读取对话历史；不存在或损坏时返回 ([], None)。"""
    if not path.is_file():
        return [], None
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except Exception:
        return [], None
    msgs = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(msgs, list):
        msgs = []
    return msgs, _etag_of_text(text)


def _validate_chat_message(raw: Any, idx: int) -> dict[str, Any]:
    """校验并规范化单条对话消息；非法抛 ApiError(400, invalid_chat)。"""
    def bad(msg: str) -> ApiError:
        return ApiError(400, "invalid_chat", f"第 {idx + 1} 条消息无效：{msg}")

    if not isinstance(raw, dict):
        raise bad("必须是对象")
    role = raw.get("role")
    if role not in ("user", "assistant"):
        raise bad("role 必须是 user 或 assistant")
    content = raw.get("content")
    if not isinstance(content, str):
        raise bad("content 必须是字符串")
    item: dict[str, Any] = {"role": role, "content": content[:MAX_CHAT_CONTENT]}
    ts = raw.get("ts")
    if ts is None or (isinstance(ts, str) and not ts.strip()):
        ts = _now_iso()
    elif not isinstance(ts, str):
        raise bad("ts 必须是字符串")
    item["ts"] = ts[:40]
    selected = raw.get("selected_text")
    if selected is not None:
        if not isinstance(selected, str):
            raise bad("selected_text 必须是字符串")
        if selected.strip():
            item["selected_text"] = selected[:MAX_CHAT_SELECTED]
    pages = raw.get("pages")
    if pages is not None:
        if not isinstance(pages, list):
            raise bad("pages 必须是数组")
        clean = sorted({p for p in pages if isinstance(p, int) and not isinstance(p, bool) and p >= 1})
        if clean:
            item["pages"] = clean
    return item


@app.get("/api/paper/{pid}/chat")
def api_get_chat(pid: str):
    rec = _resolve(pid)
    messages, etag = _read_chat(_chat_file(rec["root"], pid))
    return {"version": 1, "paper_id": pid, "messages": messages, "etag": etag}


@app.put("/api/paper/{pid}/chat")
async def api_put_chat(pid: str, request: Request):
    rec = _resolve(pid)
    root = rec["root"]
    body = await _json_body(request)
    raw_msgs = body.get("messages")
    if not isinstance(raw_msgs, list):
        raise ApiError(400, "invalid_chat", "messages 必须是数组")
    messages = [_validate_chat_message(m, i) for i, m in enumerate(raw_msgs)][-MAX_CHAT_MESSAGES:]
    base_etag = body.get("base_etag")
    with CHAT_LOCK:
        cur_msgs, cur_etag = _read_chat(_chat_file(root, pid))
        if base_etag != cur_etag:
            return JSONResponse({"error": "conflict", "etag": cur_etag, "messages": cur_msgs,
                                 "message": "对话已在别处更新"}, status_code=409)
        text = json.dumps({"version": 1, "paper_id": pid, "messages": messages}, ensure_ascii=False, indent=1) + "\n"
        target = _chat_file(root, pid, for_write=True)
        try:
            _atomic_write_text(target, text)
        except OSError as exc:
            raise ApiError(500, "write_failed", f"无法写入对话：{type(exc).__name__}") from exc
        return {"ok": True, "etag": _etag_of_text(text), "count": len(messages)}


@app.post("/api/paper/{pid}/sync")
def api_sync_notion(pid: str):
    rec = _resolve(pid)
    item, md, root = rec["item"], rec["note"], rec["root"]
    notion = _notion_settings()
    if not notion["available"]:
        raise ApiError(400, "notion_disabled", "未启用 Notion 同步：请在「设置 → Notion 同步」中配置发布脚本")
    if item["source"] != "archive" or not item.get("notion_page_id"):
        raise HTTPException(400, "该论文没有对应的 Notion 页面，无法同步")
    if not md.is_file():
        raise HTTPException(400, "没有笔记文件")
    page_id = item["notion_page_id"]
    script = str(Path(notion["script"]).expanduser())
    sync_path = _root_path(root) / ".paper-reader-sync.json"

    def gen():
        cmd = [sys.executable, script, "publish", str(md), "--replace", page_id]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                yield json.dumps({"type": "log", "text": line.rstrip("\n")}, ensure_ascii=False) + "\n"
        finally:
            proc.wait()
        code = proc.returncode
        if code == 0:
            try:
                text = md.read_text(encoding="utf-8")
                state = _load_sync_state(sync_path)
                state[str(md)] = {"etag": _etag_of_text(text), "synced_at": _now_iso()}
                _save_sync_state(state, sync_path)
            except Exception:
                pass
        yield json.dumps({"type": "exit", "code": code}, ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


# --------------------------------------------------------------------------- translation
def _cache_conn() -> sqlite3.Connection:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(CACHE_DB), timeout=5)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translations ("
        "key TEXT PRIMARY KEY, translation TEXT NOT NULL, created REAL NOT NULL)"
    )
    return conn


def _cache_get(key: str) -> str | None:
    try:
        with _cache_conn() as conn:
            row = conn.execute("SELECT translation FROM translations WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _cache_put(key: str, translation: str) -> None:
    try:
        with _cache_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO translations (key, translation, created) VALUES (?,?,?)",
                (key, translation, time.time()),
            )
    except Exception:
        pass


def _clean_selection(text: str) -> str:
    text = text.replace("\u00ad", "")
    text = re.sub(r"-\s*\n\s*", "", text)  # de-hyphenate line breaks
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def _sse(payload: dict[str, Any]) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


async def _stream_chat_completion(cfg: dict[str, str], system_prompt: str, messages: list[dict[str, Any]],
                                  cache_key: str | None = None) -> AsyncIterator[str]:
    """向 OpenAI 兼容上游发起流式补全，产出 delta/done/error 三类 SSE 事件文本。

    ``messages`` 为除 system 以外的消息；``cache_key`` 非空时仅在完整返回后写入翻译缓存。
    reasoning_effort 被上游以 400 拒绝时去掉该字段重试一次；网络错误重试一次。
    """
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "MagicReader/1.0",
    }
    base_payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [{"role": "system", "content": system_prompt}, *messages],
        "stream": True,
    }
    payloads = [{**base_payload, "reasoning_effort": cfg["effort"]}, base_payload] if cfg.get("effort") else [base_payload]
    timeout = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
    url = cfg["base_url"] + "/chat/completions"
    last_err = "unknown error"
    async with httpx.AsyncClient(timeout=timeout) as client:
        for payload in payloads:
            collected: list[str] = []
            try:
                async with client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "replace")[:400]
                        last_err = f"HTTP {resp.status_code}: {body}"
                        if resp.status_code == 400 and "reasoning_effort" in payload:
                            continue
                        yield _sse({"type": "error", "message": last_err})
                        return
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except Exception:
                            continue
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        chunk = delta.get("content")
                        if chunk:
                            collected.append(chunk)
                            yield _sse({"type": "delta", "text": chunk})
                full = "".join(collected)
                if full:
                    if cache_key:
                        _cache_put(cache_key, full)
                    yield _sse({"type": "done", "chars": len(full)})
                else:
                    yield _sse({"type": "error", "message": "模型未返回内容"})
                return
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = f"网络错误: {type(exc).__name__}"
                await _sleep(0.8)
                continue
    yield _sse({"type": "error", "message": last_err})


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)


@app.post("/api/translate")
async def api_translate(req: TranslateReq):
    cfg = load_llm_config()
    if not cfg["api_key"]:
        return JSONResponse({"error": "kimi_not_configured", "message": NOT_CONFIGURED_MESSAGE}, status_code=503)
    text = _clean_selection(req.text or "")
    if not text:
        return JSONResponse({"error": "empty", "message": "选中的文本为空"}, status_code=400)
    if len(text) > 8000:
        return JSONResponse({"error": "too_long", "message": "选段过长（>8000 字符），请分段翻译"}, status_code=400)

    title = (req.title or "").strip() or "（未知）"
    if not req.title and req.paper_id:
        try:
            rec = _resolve(req.paper_id)
            title = rec["item"].get("title") or title
        except Exception:
            pass
    user_msg = f"论文标题（仅作背景参考，不要翻译）：{title}\n\n待翻译片段（只翻译 <text> 内的内容）：\n<text>\n{text}\n</text>"
    cache_key = _sha256(f"{cfg['model']}|{cfg['effort']}|{PROMPT_VERSION}|{title}|{text}")
    cached = _cache_get(cache_key)
    if cached is not None:
        async def gen_cached():
            yield _sse({"type": "meta", "cached": True, "model": cfg["model"]})
            yield _sse({"type": "delta", "text": cached})
            yield _sse({"type": "done", "chars": len(cached)})

        return StreamingResponse(gen_cached(), media_type="text/event-stream")

    async def gen():
        yield _sse({"type": "meta", "cached": False, "model": cfg["model"]})
        async for chunk in _stream_chat_completion(cfg, SYSTEM_PROMPT, [{"role": "user", "content": user_msg}], cache_key):
            yield chunk

    return StreamingResponse(gen(), media_type="text/event-stream")


def _chat_history_for_upstream(history: Any) -> list[dict[str, str]]:
    """过滤并截断客户端传来的历史：仅 user/assistant、最多 12 条、每条 ≤ 4000 字符。"""
    out: list[dict[str, str]] = []
    if not isinstance(history, list):
        return out
    for raw in history:
        if not isinstance(raw, dict):
            continue
        role, content = raw.get("role"), raw.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        out.append({"role": role, "content": content[:MAX_CHAT_HISTORY_ITEM]})
    return out[-MAX_CHAT_HISTORY:]


def _context_pages(context: str) -> list[int]:
    """从上下文的「【第 N 页】」标题解析出引用的页码（升序去重）。"""
    return sorted({int(n) for n in re.findall(r"【第\s*(\d+)\s*页】", context)})


@app.post("/api/chat")
async def api_chat(req: ChatReq):
    cfg = load_llm_config()
    if not cfg["api_key"]:
        return JSONResponse({"error": "llm_not_configured", "message": CHAT_NOT_CONFIGURED_MESSAGE}, status_code=400)
    question = (req.question or "").strip()[:MAX_CHAT_QUESTION]
    if not question:
        return JSONResponse({"error": "empty", "message": "问题不能为空"}, status_code=400)
    context = (req.context or "")[:MAX_CHAT_CONTEXT]
    selected = (req.selected_text or "").strip()[:MAX_CHAT_SELECTED]
    title = (req.title or "").strip() or "（未命名）"
    pages = _context_pages(context)
    parts = [f"论文标题：{title}", "", "=== 论文内容（按页标注）===", context, "=== 论文内容结束 ===", ""]
    if selected:
        parts.extend([f"用户选中的原文：\n{selected}", ""])
    parts.append(f"用户问题：{question}")
    messages = [*_chat_history_for_upstream(req.history), {"role": "user", "content": "\n".join(parts)}]

    async def gen():
        yield _sse({"type": "meta", "model": cfg["model"], "context_chars": len(context), "pages": pages})
        async for chunk in _stream_chat_completion(cfg, CHAT_SYSTEM_PROMPT, messages):
            yield chunk

    return StreamingResponse(gen(), media_type="text/event-stream")


# --------------------------------------------------------------------------- static
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


def _env_port() -> int | None:
    raw = (os.environ.get("PAPER_READER_PORT") or "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def main() -> None:
    parser = argparse.ArgumentParser(description="MagicReader local server")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--config-dir", default=None)
    args = parser.parse_args()
    if args.config_dir:
        _set_config_dir(Path(args.config_dir).expanduser())
    st = ensure_config()
    port = args.port or _env_port() or int(st["config"].get("port") or 8787)
    import uvicorn

    uvicorn.run(app, host=args.host, port=port, log_level="info")


if __name__ == "__main__":
    main()
