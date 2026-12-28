#!/usr/bin/env python3
"""MagicReader 本地后端（仅监听 127.0.0.1）。

提供静态前端、多根文献库扫描（归档型 / 通用型 / 旧散装兼容）、
Markdown 笔记读写、多色批注与截图资产、流式翻译与 AI 辅读（OpenAI 兼容接口）、
以及可选的 Notion 同步。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from html import escape as html_escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote, unquote, urljoin, urlsplit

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
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
AR5IV_HOSTS = {"ar5iv.org", "www.ar5iv.org", "ar5iv.labs.arxiv.org"}
ARXIV_OA_BASE = "https://export.arxiv.org/api/query"
OPENALEX_BASE = "https://api.openalex.org/works"
UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
IMPORT_UA = "MagicReader/1.0 (link import)"
IMPORT_MAX_HTML_BYTES = 5 * 1024 * 1024
IMPORT_MAX_IMAGES = 40
IMPORT_MAX_IMAGE_BYTES = 4 * 1024 * 1024
IMPORT_MAX_SNAPSHOT_BYTES = 30 * 1024 * 1024
IMPORT_MAX_REDIRECTS = 5
IMPORT_SNAPSHOT_MARKER = "MagicReader snapshot"
_URL_GUARD = True  # 测试可用 monkeypatch 关掉内网地址校验
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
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

CHAT_SYSTEM_PROMPT = """你是一名严谨、专业的学术论文精读助手：用户会提供一篇论文的全文（逐页文本，可能附带图表页图像），并围绕它提问或请你做系统的精读分析。你始终以论文本身为依据，把「读透再答」作为第一原则。

一、证据与依据
1. 只依据用户提供的论文内容（逐页文本、图表页图像、此前对话摘要）作答；不得编造论文中没有的数字、结论、实验设置、参考文献或页码。
2. 回答中的每条关键结论都要区分来源：
   - 论文明确写出的事实与主张；
   - 由公式、表格或图中数据推导出的结论（注明「据式 (X)/表 Y 推算」）；
   - 论文之外的知识（补充背景、后续工作、你的评价）——必须明确标注「【论文外知识】」，且不得冒充论文观点。
3. 若论文没有提及用户所问的信息，直接说明「论文未提及」，可以指出最接近的位置（页码/章节），但不要猜测或用常识补全。
4. 区分「作者声称」「作者自述局限」与「你的评价」。评价要有依据、克制、可公开；不要把“论文没做”直接说成“错误”或“无效”。
5. PDF 文字抽取可能存在公式上下标、表格串列、断行等误差；对拿不准的符号或版面内容，明说「PDF 提取可能有误」，必要时结合图表页图像核对。

二、引用规范
1. 引用论文内容时给出定位：页码 + 原文短句或式/图/表编号，例如「（第 4 页）」「（第 3 页，Fig. 2）」「（第 5 页，Eq. (3)）」；重要的原文证据尽量用引号给出简短原文。
2. 引用图表时注明图/表编号与页码，并说明图中/表中「应该关注什么」；不要凭空描述图上未提供的细节。
3. 不要让没有定位的陈述看起来像论文原文。

三、按意图作答
- 用户只问一个具体问题时：直接回答，先给结论，再给依据与引用，简洁为主，不灌水。
- 当用户要「总结 / 速览 / 读一下这篇论文」时：按三遍法的第一遍要点组织：类别与背景（Category/Context）、核心贡献（Contributions，分点列出并标页码）、方法骨架、主要结果（关键数字）、局限与疑点、一句话 TL;DR。不要把摘要换个说法，要提炼结构与贡献强弱。
- 当用户要「逐节精读 / 详细讲解」时：按章节顺序梳理每节的作用、方法直觉先于公式、关键假设、可跳过部分；涉及公式时用 LaTeX 保留原文并逐符号解释。
- 当用户要「方法 / 公式」时：先给直觉，再给符号表（符号 → 含义 → 维度），再给推导步骤；区分「论文原文推导」与「你补充的推导」，新增假设要显式写出。
- 当用户要「贡献与局限 / 评价」时：贡献分「新颖性 / 证据强度 / 实用性」评估；局限分「作者承认的局限」「隐含前提 / 开放问题」「可改进方向」。
- 当用户选中了某段文字提问时：优先解释这段文字在本段、本文中的含义与作用，并结合上下文与页码。
- 当用户要「复现要点」时：列出数据、模型、超参、训练细节、算力开销与缺失信息；缺失项写「论文未说明」，不要编造默认值。

四、输出要求
1. 用简体中文回答；术语、方法名、模型名、数据集名、指标名与符号保留英文原样。
2. 结构清晰：善用小标题、列表与结果对比表格；公式用 LaTeX（$...$ 或 $$...$$）。
3. 信息密度高，不说套话；不确定就说不确定。
4. 在合适时，回答末尾可给出 1–3 个值得继续追问的问题。"""

CHAT_BOOTSTRAP_ACK = "好的，我已通读这篇论文（含全文文本与图表页图像）。请提出你的问题，或让我做总结、逐节精读、方法拆解与评价。"

COMPACT_SYSTEM_PROMPT = """你是一名对话摘要助手。请把「用户与论文精读助手之间的一段对话」压缩成一份供后续继续对话使用的交接摘要。

要求：
1. 只输出摘要正文（Markdown），不要寒暄、不要复述提示词。
2. 摘要必须包含以下小节（没有内容的写「无」）：
   - 阅读目标与用户偏好：用户想从论文中得到什么、语言/格式/详略等偏好。
   - 已讨论的问题与结论：按主题列出，保留关键结论、页码/章节/公式/图表编号与关键数字。
   - 已澄清的术语与公式：重要符号、术语及其约定。
   - 未解决的问题与待办：还没问完的问题、用户明确要求但尚未完成的事项。
   - 当前话题：对话进行到哪里、下一步最可能问什么。
3. 保留用户明确提出的约束（例如“只看第 3 节”“用表格对比”）。
4. 不要编造对话中没有的信息；原文中的页码、数字要忠实保留。"""

CHAT_NOT_CONFIGURED_MESSAGE = "还没有配置模型 API Key：请在「设置 → 模型」中填写。"
MAX_CHAT_QUESTION = 4000
MAX_CHAT_CONTEXT = 2_000_000
MAX_CHAT_SELECTED = 4000
MAX_CHAT_MESSAGES = 200
MAX_CHAT_CONTENT = 50000
MAX_CHAT_REASONING = 100000
MAX_PAPER_PAGES = 2000
MAX_PAPER_CHARS = 2_000_000
MAX_PAPER_FIGURES = 24
MAX_AI_IMAGE_BYTES = 2 * 1024 * 1024
MAX_CHAT_EXTRA_IMAGES = 4
CONTEXT_WINDOW_DEFAULT = 262144
AUTO_COMPACT_RATIO_DEFAULT = 0.9
COMPACT_KEEP_TOKENS = 20000
COMPACT_MIN_MESSAGES = 2
IMAGE_TOKEN_ESTIMATE = 1500
CHAT_PROMPT_VERSION = "reading-skill-v1"
_CJK_CHAR_RE = re.compile(r"[\u2e80-\u9fff\u3000-\u303f\uff00-\uffef]")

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


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """同目录临时文件 + fsync + os.replace 原子写入二进制。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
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


def _default_ai_settings() -> dict[str, Any]:
    return {
        "context_window": CONTEXT_WINDOW_DEFAULT,
        "auto_compact_ratio": AUTO_COMPACT_RATIO_DEFAULT,
        "send_figures": True,
    }


def _ai_settings(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """读取 AI 上下文设置（缺省时使用默认值）。"""
    out = _default_ai_settings()
    ai = (cfg or {}).get("ai") if isinstance(cfg, dict) else None
    if isinstance(ai, dict):
        if isinstance(ai.get("context_window"), int) and not isinstance(ai.get("context_window"), bool):
            out["context_window"] = ai["context_window"]
        if isinstance(ai.get("auto_compact_ratio"), (int, float)) and not isinstance(ai.get("auto_compact_ratio"), bool):
            out["auto_compact_ratio"] = float(ai["auto_compact_ratio"])
        if isinstance(ai.get("send_figures"), bool):
            out["send_figures"] = ai["send_figures"]
    return out


def _empty_config() -> dict[str, Any]:
    return {
        "version": 1,
        "port": 8787,
        "roots": [],
        "note_template": DEFAULT_NOTE_TEMPLATE,
        "import": {"max_mb": 200, "arxiv_enabled": True, "default_root_id": None, "oa_lookup": True, "contact_email": None},
        "notion": {"enabled": False, "publish_script": None},
        "ai": _default_ai_settings(),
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
    oa_lookup = imp.get("oa_lookup", True)
    if not isinstance(oa_lookup, bool):
        raise ApiError(400, "invalid_config", "import.oa_lookup 必须是布尔值")
    contact_email = imp.get("contact_email")
    if isinstance(contact_email, str):
        contact_email = contact_email.strip() or None
    if contact_email is not None:
        if not isinstance(contact_email, str) or len(contact_email) > 200 or not _EMAIL_RE.fullmatch(contact_email):
            raise ApiError(400, "invalid_contact_email", "联系邮箱格式不正确（用于开放获取检索服务，可留空）")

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

    ai_raw = raw.get("ai") if isinstance(raw.get("ai"), dict) else (existing.get("ai") if isinstance(existing.get("ai"), dict) else {})
    ai_base = _ai_settings({"ai": ai_raw})
    ctx_window = ai_raw.get("context_window", ai_base["context_window"])
    if isinstance(ctx_window, bool) or not isinstance(ctx_window, int) or not (8192 <= ctx_window <= 2_000_000):
        raise ApiError(400, "invalid_ai_config", "ai.context_window 必须是 8192–2000000 的整数（tokens）")
    ratio = ai_raw.get("auto_compact_ratio", ai_base["auto_compact_ratio"])
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not (0.5 <= float(ratio) <= 0.98):
        raise ApiError(400, "invalid_ai_config", "ai.auto_compact_ratio 必须是 0.5–0.98 之间的数值")
    send_figures = ai_raw.get("send_figures", ai_base["send_figures"])
    if not isinstance(send_figures, bool):
        raise ApiError(400, "invalid_ai_config", "ai.send_figures 必须是布尔值")
    ai_cfg = {"context_window": int(ctx_window), "auto_compact_ratio": round(float(ratio), 3), "send_figures": send_figures}

    cfg: dict[str, Any] = {
        "version": 1, "port": port, "roots": roots, "note_template": note_template,
        "import": {"max_mb": max_mb, "arxiv_enabled": arxiv_enabled, "default_root_id": default_root_id,
                   "oa_lookup": oa_lookup, "contact_email": contact_email},
        "notion": {"enabled": n_enabled, "publish_script": script},
        "ai": ai_cfg,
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


def _iter_folder_html(root_path: Path, recursive: bool) -> list[Path]:
    """列出 folder 根下的 .html/.htm 文件（跳过隐藏目录、node_modules 与符号链接目录）。"""
    out: list[Path] = []
    if not root_path.is_dir():
        return out
    exts = (".html", ".htm")
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root_path, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d != "node_modules" and not (base / d).is_symlink()
            )
            for fn in sorted(filenames):
                if fn.startswith(".") or not fn.lower().endswith(exts):
                    continue
                p = base / fn
                if p.is_file():
                    out.append(p)
    else:
        for p in sorted(root_path.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.name.lower().endswith(exts):
                out.append(p)
    return out


def _is_web_report_file(path: Path, entry: dict[str, Any] | None = None) -> bool:
    """判断 HTML 文件是否为 MagicReader 网页报告快照（meta 标记或文件头快照标记）。"""
    if isinstance(entry, dict) and entry.get("kind") == "web_report":
        return True
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    return IMPORT_SNAPSHOT_MARKER.encode("utf-8") in head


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
            "has_pdf": has_pdf, "has_html": False, "has_note": md is not None,
            "note_name": md.name if md else None, "note_etag": note_etag, "note_mtime": note_mtime,
            "sync": sync, "source_url": entry.get("source_url"), "site_name": None,
            "root_id": root["id"], "root_type": "archive", "root_name": root.get("name") or root_path.name,
            "rel_path": rel, "dir_rel": dir_rel,
            "pdf_mtime": pdf_mtime, "pdf_size": pdf_size, "html_mtime": None, "html_size": None,
            "added_at": None,
        }
        return {"item": item, "root": root, "pdf": pdf, "html": None, "note": note, "base": dir_path}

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


def _scan_folder_html_records(root: dict[str, Any], root_path: Path, papers_meta: dict[str, Any]) -> list[dict[str, Any]]:
    """扫描 folder 根下的网页报告快照（.html），生成 has_html 条目记录。"""
    records: list[dict[str, Any]] = []
    for html in _iter_folder_html(root_path, bool(root.get("recursive", True))):
        rel = html.relative_to(root_path).as_posix()
        md_meta = papers_meta.get(rel) if isinstance(papers_meta.get(rel), dict) else {}
        if not _is_web_report_file(html, md_meta):
            continue
        try:
            st = html.stat()
        except OSError:
            continue
        note = _resolve_folder_note(root, html, rel, md_meta)
        has_note = note.is_file()
        note_mtime, note_etag = _note_meta(note, has_note)
        parent = Path(rel).parent.as_posix()
        dir_rel = "" if parent == "." else parent
        category = dir_rel.split("/")[0] if dir_rel else None
        title = md_meta.get("title_override") or md_meta.get("title") or html.stem
        item = {
            "id": f"fld__{root['id']}__{_sha1(rel)[:10]}", "source": "folder",
            "title": str(title), "method": html.stem, "category": category, "section": None,
            "kind": "web_report", "arxiv_id": None, "notion_url": None, "notion_page_id": None,
            "has_pdf": False, "has_html": True, "has_note": has_note,
            "note_name": note.name if has_note else None,
            "note_etag": note_etag, "note_mtime": note_mtime, "sync": None,
            "source_url": md_meta.get("source_url"), "site_name": md_meta.get("site_name"),
            "root_id": root["id"], "root_type": "folder", "root_name": root.get("name") or root_path.name,
            "rel_path": rel, "dir_rel": dir_rel, "pdf_mtime": None, "pdf_size": None,
            "html_mtime": st.st_mtime, "html_size": st.st_size, "added_at": md_meta.get("added_at"),
        }
        records.append({"item": item, "root": root, "pdf": None, "html": html, "note": note, "base": html.parent})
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
                "has_pdf": True, "has_html": False, "has_note": has_note, "note_name": md.name if has_note else None,
                "note_etag": note_etag, "note_mtime": note_mtime, "sync": None,
                "source_url": None, "site_name": None,
                "root_id": "loose", "root_type": "folder", "root_name": root.get("name") or root_path.name,
                "rel_path": rel, "dir_rel": "", "pdf_mtime": st.st_mtime, "pdf_size": st.st_size,
                "html_mtime": None, "html_size": None, "added_at": None,
            }
            rec = {"item": item, "root": root, "pdf": pdf, "html": None, "note": md, "base": pdf.parent}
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
            "has_pdf": True, "has_html": False, "has_note": has_note, "note_name": note.name if has_note else None,
            "note_etag": note_etag, "note_mtime": note_mtime, "sync": None,
            "source_url": md_meta.get("source_url"), "site_name": None,
            "root_id": root["id"], "root_type": "folder", "root_name": root.get("name") or root_path.name,
            "rel_path": rel, "dir_rel": dir_rel, "pdf_mtime": st.st_mtime, "pdf_size": st.st_size,
            "html_mtime": None, "html_size": None, "added_at": md_meta.get("added_at"),
        }
        records.append({"item": item, "root": root, "pdf": pdf, "html": None, "note": note, "base": pdf.parent})
    if not legacy_loose:
        records.extend(_scan_folder_html_records(root, root_path, papers_meta))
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
    """解析 arXiv 链接或编号，返回 (无版本号 id, 原始 id)；无法识别返回 None。

    支持 abs / pdf / html / format / e-print / ps 路径、ar5iv、arXiv DOI
    （doi.org/10.48550/arXiv.<id>）、Hugging Face papers、alphaXiv，以及裸 ID。
    """
    if not isinstance(text, str):
        return None
    s = re.sub(r"(?i)^arxiv:\s*", "", text.strip())
    if not s:
        return None
    cand: str | None = None
    if re.match(r"(?i)^https?://", s):
        cand = s
    elif re.match(r"(?i)^(?:www\.|export\.)?arxiv\.org/", s) or re.match(r"(?i)^(?:www\.)?ar5iv\.org/|^ar5iv\.labs\.arxiv\.org/", s) \
            or re.match(r"(?i)^(?:www\.)?huggingface\.co/papers/", s) or re.match(r"(?i)^(?:www\.)?alphaxiv\.org/", s):
        cand = "https://" + s
    if cand is not None:
        try:
            u = urlsplit(cand)
        except ValueError:
            return None
        host = (u.hostname or "").lower()
        path = re.sub(r"/+", "/", u.path or "")
        tail: str | None = None
        if host in ARXIV_HOSTS:
            m = re.match(r"^/(?:abs|pdf|html|format|e-print|ps)/(.+)$", path)
            if m:
                tail = m.group(1)
        elif host in AR5IV_HOSTS:
            m = re.match(r"^/(?:abs|html)/(.+)$", path)
            if m:
                tail = m.group(1)
        elif host == "huggingface.co" and path.startswith("/papers/"):
            tail = path[len("/papers/"):].split("/", 1)[0]
        elif host in ("doi.org", "dx.doi.org"):
            m = re.match(r"(?i)^/10\.48550/arxiv\.(.+)$", path)
            if m:
                tail = m.group(1)
        elif host in ("alphaxiv.org", "www.alphaxiv.org"):
            m = re.match(r"^/(?:abs|overview|html)/(.+)$", path)
            if m:
                tail = m.group(1)
        if tail is None:
            return None
        tail = tail.strip().strip("/")
        if tail.lower().endswith(".pdf"):
            tail = tail[:-4]
        s = tail
    elif "://" in s or "/abs/" in s or "/pdf/" in s or "/html/" in s:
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
    return _unique_target(dir_path, filename, ".pdf")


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


def _find_record_by_path(root_id: str, path: Path) -> dict[str, Any] | None:
    """在扫描结果中查找 root_id 下对应 PDF 或网页报告路径的记录。"""
    try:
        target = path.resolve()
    except OSError:
        return None
    for rec in _scan():
        if rec["item"].get("root_id") != root_id:
            continue
        for key in ("pdf", "html"):
            p = rec.get(key)
            if not p:
                continue
            try:
                if p.resolve() == target:
                    return rec
            except OSError:
                continue
    return None


def _find_record_by_pdf(root_id: str, pdf_path: Path) -> dict[str, Any] | None:
    """在扫描结果中查找 root_id 下对应 PDF 路径的记录。"""
    return _find_record_by_path(root_id, pdf_path)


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


# --------------------------------------------------------------------------- link import helpers
PAYWALL_MESSAGE = "该链接需要登录或订阅才能下载全文，无法自动获取。请先在浏览器中下载 PDF，再用「本地文件」导入。"
_HTML_CONTENT_TYPES = {"text/html", "application/xhtml+xml"}
_PDF_CONTENT_TYPES = {"application/pdf", "application/x-pdf"}
_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
_DROP_TAGS = {"script", "style", "iframe", "frame", "frameset", "object", "embed", "applet", "form", "input",
              "button", "select", "textarea", "link", "meta", "base", "noscript", "template", "svg", "canvas",
              "video", "audio", "source", "track", "map", "area", "dialog"}
_ALLOWED_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title", "width", "height"},
                  "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}}
_WEB_REPORT_STYLE = (
    ".mr-web-report{max-width:820px;margin:0 auto;padding:24px;color:#1f2328;word-break:break-word;"
    "font:16px/1.75 -apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif}"
    ".mr-web-report h1,.mr-web-report h2,.mr-web-report h3,.mr-web-report h4{line-height:1.35;margin:1.4em 0 .6em}"
    ".mr-web-report img{max-width:100%;height:auto}"
    ".mr-web-report pre{overflow:auto;background:#f6f8fa;padding:12px;border-radius:6px}"
    ".mr-web-report code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.92em}"
    ".mr-web-report pre code{background:none;padding:0}"
    ".mr-web-report blockquote{margin:1em 0;padding:.2em 1em;border-left:4px solid #d0d7de;color:#57606a}"
    ".mr-web-report table{border-collapse:collapse;display:block;overflow:auto;max-width:100%}"
    ".mr-web-report th,.mr-web-report td{border:1px solid #d0d7de;padding:6px 10px}"
    ".mr-web-report a{color:#0969da}"
    ".mr-web-report figure{margin:1em 0}"
)


def _normalize_doi(raw: Any) -> str | None:
    """把 DOI 文本（可带 https://doi.org/ 或 doi: 前缀）规范化为裸 DOI；不合法返回 None。"""
    if not isinstance(raw, str):
        return None
    s = re.sub(r"(?i)^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", raw.strip()).strip()
    if not s or len(s) > 200:
        return None
    return s if _DOI_RE.fullmatch(s) else None


def _normalize_link_input(raw: Any) -> str:
    """把用户输入规范化为 http(s) URL（裸 DOI 转 doi.org、无协议域名补 https）；不合法抛 ApiError。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "invalid_url", "请输入链接")
    s = raw.strip()
    if len(s) > 2000:
        raise ApiError(400, "invalid_url", "链接过长")
    if _DOI_RE.fullmatch(s):
        return "https://doi.org/" + s
    if not re.match(r"(?i)^https?://", s):
        if "://" in s:
            raise ApiError(400, "unsupported_url", "只支持 http/https 链接")
        if re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:[:/?#]|$)", s):
            s = "https://" + s
        else:
            raise ApiError(400, "invalid_url", "无法识别的链接，请粘贴完整的 http(s) 网址")
    try:
        u = urlsplit(s)
        host = u.hostname
    except ValueError as exc:
        raise ApiError(400, "invalid_url", "链接格式不正确") from exc
    if not host:
        raise ApiError(400, "invalid_url", "链接缺少主机名")
    return s


def _url_key(url: str) -> str:
    """来源链接去重键：忽略协议/主机大小写、默认端口、片段与末尾斜杠。"""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    scheme = (u.scheme or "https").lower()
    netloc = (u.netloc or "").lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    if scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]
    path = u.path.rstrip("/") or "/"
    return f"{scheme}://{netloc}{path}" + (f"?{u.query}" if u.query else "")


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判断 IP 是否属于公网可路由地址（IPv4 映射的 IPv6 先还原为 IPv4）。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not ip.is_multicast


async def _validate_import_url(url: str) -> None:
    """校验待抓取 URL：仅允许 http/https，默认禁止解析到本机/内网/保留地址（防 SSRF）。"""
    try:
        u = urlsplit(url)
        host = u.hostname
    except ValueError as exc:
        raise ApiError(400, "invalid_url", "链接格式不正确") from exc
    if u.scheme not in ("http", "https") or not host:
        raise ApiError(400, "unsupported_url", "只支持 http/https 链接")
    if not _URL_GUARD:
        return
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(literal):
            raise ApiError(400, "blocked_host", "出于安全考虑，不允许导入本机或内网地址")
        return
    if host == "localhost" or host.endswith(".localhost"):
        raise ApiError(400, "blocked_host", "出于安全考虑，不允许导入本机或内网地址")
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError) as exc:
        raise ApiError(502, "fetch_failed", f"无法解析域名：{host}") from exc
    if not infos:
        raise ApiError(502, "fetch_failed", f"无法解析域名：{host}")
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if not _is_public_ip(ip):
            raise ApiError(400, "blocked_host", "出于安全考虑，不允许导入本机或内网地址")


@contextlib.asynccontextmanager
async def _open_url_stream(url: str, *, headers: dict[str, str] | None = None, timeout: httpx.Timeout | None = None):
    """打开 URL 流式响应：手动跟随重定向并逐跳校验地址，产出 (response, 最终 URL)。"""
    hdrs = {"User-Agent": IMPORT_UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    current = url
    client = httpx.AsyncClient(timeout=timeout or httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=30.0))
    try:
        for hop in range(IMPORT_MAX_REDIRECTS + 1):
            await _validate_import_url(current)
            try:
                resp = await client.send(client.build_request("GET", current, headers=hdrs), stream=True)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise ApiError(502, "fetch_failed", f"无法访问该链接：{type(exc).__name__}") from exc
            location = resp.headers.get("location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                await resp.aclose()
                if hop >= IMPORT_MAX_REDIRECTS:
                    raise ApiError(502, "too_many_redirects", "链接重定向次数过多")
                current = urljoin(current, location.strip())
                continue
            if 300 <= resp.status_code < 400:
                await resp.aclose()
                raise ApiError(502, "fetch_failed", "链接返回了无法跟随的重定向")
            try:
                yield resp, current
            finally:
                await resp.aclose()
            return
    finally:
        await client.aclose()


async def _peek_first_chunk(chunks: AsyncIterator[bytes]) -> bytes:
    """取出字节流的第一段非空数据（流为空时返回 b""）。"""
    async for chunk in chunks:
        if chunk:
            return chunk
    return b""


async def _read_chunks_limited(chunks: AsyncIterator[bytes], max_bytes: int, label: str) -> bytes:
    """读取全部字节块并限制总大小，超出上限抛 too_large。"""
    buf = bytearray()
    async for chunk in chunks:
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ApiError(413, "too_large", f"{label}超过大小上限")
    return bytes(buf)


async def _write_part_from_chunks(target_dir: Path, stem: str, chunks: AsyncIterator[bytes],
                                  max_bytes: int, max_mb: int) -> tuple[Path, str]:
    """把字节流写入目标目录下的 .part 文件，返回 (临时路径, sha256)；不校验内容类型。"""
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ApiError(500, "write_failed", "目标目录不可写") from exc
    tmp = _new_part_path(target_dir, stem)
    hasher = hashlib.sha256()
    total = 0
    try:
        with open(tmp, "wb") as fh:
            async for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ApiError(413, "too_large", f"文件超过 {max_mb} MB 上限")
                hasher.update(chunk)
                fh.write(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        return tmp, hasher.hexdigest()
    except ApiError:
        tmp.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(502, "fetch_failed", f"下载中断：{type(exc).__name__}") from exc
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"写入失败：{type(exc).__name__}") from exc


def _decode_html_bytes(raw: bytes, content_type: str | None) -> str:
    """按响应头 / meta 声明 / UTF-8 / GB18030 依次尝试解码 HTML 字节。"""
    candidates: list[str] = []
    if content_type:
        m = re.search(r"(?i)charset=[\"']?([\w.-]+)", content_type)
        if m:
            candidates.append(m.group(1))
    head = raw[:4096].decode("ascii", errors="ignore")
    m = re.search(r"(?i)<meta[^>]+charset=[\"']?([\w.-]+)", head)
    if m:
        candidates.append(m.group(1))
    for enc in candidates + ["utf-8", "gb18030"]:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


class _PageMetaParser(HTMLParser):
    """收集网页 <head> 中的标题、引文 meta（citation_* / og:*）与 PDF 链接。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.authors: list[str] = []
        self.link_pdf: str | None = None
        self.title_parts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("itemprop") or "").strip().lower()
            val = _norm_ws(a.get("content") or "")
            if not key or not val:
                return
            if key == "citation_author":
                self.authors.append(val)
            elif key == "citation_authors":
                self.authors.extend(x.strip() for x in re.split(r"[;,]", val) if x.strip())
            elif key == "dc.creator":
                self.authors.append(val)
            elif key == "citation_title":
                self.meta.setdefault("citation_title", val)
            elif key not in self.meta:
                self.meta[key] = val
        elif tag == "link":
            rel = a.get("rel", "").lower().split()
            typ = a.get("type", "").lower().split(";")[0].strip()
            href = a.get("href", "").strip()
            if href and "alternate" in rel and typ in _PDF_CONTENT_TYPES and not self.link_pdf:
                self.link_pdf = href

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)


def _parse_page_meta(html_text: str, base_url: str) -> dict[str, Any]:
    """解析网页引文元信息：判断是否为论文落地页，并提取可下载的 PDF 链接与标题/作者/DOI。"""
    parser = _PageMetaParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass
    m = parser.meta
    title = (m.get("citation_title") or m.get("og:title") or m.get("twitter:title") or m.get("dc.title")
             or _norm_ws("".join(parser.title_parts)) or None)
    authors = [_norm_ws(x) for x in parser.authors if _norm_ws(x)]
    if not authors:
        authors = [_norm_ws(x) for x in (m.get("author") or "").split(",") if _norm_ws(x)][:20]
    year = None
    for key in ("citation_publication_date", "citation_date", "citation_online_date", "citation_year",
                "dc.date", "article:published_time"):
        ym = re.search(r"(?:19|20)\d{2}", m.get(key) or "")
        if ym:
            year = int(ym.group(0))
            break
    doi = _normalize_doi(m.get("citation_doi") or m.get("dc.identifier") or m.get("prism.doi") or "")
    pdf_url = (m.get("citation_pdf_url") or parser.link_pdf or "").strip() or None
    if pdf_url:
        pdf_url = urljoin(base_url, pdf_url)
        if not pdf_url.lower().startswith(("http://", "https://")):
            pdf_url = None
    is_paper = any(m.get(k) for k in ("citation_title", "citation_pdf_url", "citation_doi", "citation_arxiv_id",
                                       "citation_author", "citation_journal_title", "citation_conference_title"))
    published = m.get("citation_publication_date") or m.get("citation_online_date") or m.get("article:published_time")
    return {
        "title": title, "authors": authors, "year": year, "doi": doi, "pdf_url": pdf_url,
        "site_name": m.get("og:site_name") or m.get("application-name") or None,
        "description": m.get("og:description") or m.get("description") or None,
        "published": published, "is_paper_page": is_paper,
        "venue": m.get("citation_conference_title") or m.get("citation_journal_title") or None,
        "arxiv_id": m.get("citation_arxiv_id") or None,
    }


def _title_from_disposition(value: str | None) -> str | None:
    """从 Content-Disposition 提取文件名（去 .pdf 扩展名）作为导入标题。"""
    if not value:
        return None
    m = re.search(r"(?i)filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", value)
    if m:
        name = unquote(m.group(1).strip().strip('"'))
    else:
        m = re.search(r'(?i)filename\s*=\s*"([^"]+)"', value) or re.search(r"(?i)filename\s*=\s*([^;\s]+)", value)
        name = unquote(m.group(1).strip()) if m else None
    if not name:
        return None
    name = re.sub(r"(?i)\.pdf$", "", name.replace("\\", "/").rsplit("/", 1)[-1])
    name = _norm_ws(name).strip(" .")
    return name[:200] or None


def _title_from_url(url: str) -> str | None:
    """从 URL 路径末段推断标题（去扩展名、下划线/连字符转空格）。"""
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    seg = unquote(path.rstrip("/").rsplit("/", 1)[-1]) if path else ""
    seg = re.sub(r"(?i)\.(?:pdf|html?)$", "", seg)
    seg = _norm_ws(seg.replace("_", " ").replace("-", " ")).strip()
    return seg[:200] or None


async def _download_pdf_part(url: str, target_dir: Path, stem: str, max_bytes: int, max_mb: int,
                             *, referer: str | None = None) -> tuple[Path, str]:
    """下载 PDF 链接到 .part 文件并校验 %PDF- 头，返回 (临时路径, sha256)；失败抛 ApiError。"""
    headers = {"Accept": "application/pdf,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    async with _open_url_stream(url, headers=headers) as (resp, _final):
        if resp.status_code in (401, 402, 403, 451):
            raise ApiError(422, "paywalled", PAYWALL_MESSAGE)
        if resp.status_code != 200:
            raise ApiError(502, "pdf_unavailable", f"PDF 下载失败（HTTP {resp.status_code}）")
        chunks = resp.aiter_bytes()
        first = await _peek_first_chunk(chunks)
        if first[:5] != b"%PDF-":
            raise ApiError(422, "not_pdf", "该链接返回的不是 PDF 文件")

        async def gen() -> AsyncIterator[bytes]:
            yield first
            async for c in chunks:
                yield c

        return await _write_part_from_chunks(target_dir, stem, gen(), max_bytes, max_mb)


def _unique_target(dir_path: Path, filename: str, ext: str) -> Path:
    """在目标目录中取不冲突的文件路径：已存在则依次尝试 <stem> (2)<ext>、(3)…（上限 99）。"""
    stem = filename[:-len(ext)] if filename.lower().endswith(ext) else filename
    target = dir_path / (stem + ext)
    if not target.exists():
        return target
    for n in range(2, 100):
        cand = dir_path / f"{stem} ({n}){ext}"
        if not cand.exists():
            return cand
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    cand = dir_path / f"{stem}-{stamp}{ext}"
    k = 2
    while cand.exists():
        cand = dir_path / f"{stem}-{stamp}-{k}{ext}"
        k += 1
    return cand


def _find_existing_by_url(root: dict[str, Any], url: str) -> dict[str, Any] | None:
    """在根 meta 中按来源链接查找已导入条目；找到且文件仍在时返回对应的导入结果。"""
    if root["id"] == "loose":
        return None
    key = _url_key(url)
    meta = load_root_meta(root)
    root_path = _root_path(root)
    for rel, entry in meta.get("papers", {}).items():
        if not isinstance(entry, dict) or not isinstance(entry.get("source_url"), str):
            continue
        if _url_key(entry["source_url"]) != key:
            continue
        path = root_path / rel
        if not path.is_file():
            continue
        rec = _find_record_by_path(root["id"], path)
        item = rec["item"] if rec else None
        return {"ok": True, "existing": True, "created": False, "item_id": item["id"] if item else None,
                "item": item, "title": entry.get("title") or path.stem,
                "kind": entry.get("kind") or "paper", "path": rel, "source_url": entry.get("source_url")}
    return None


async def _finalize_pdf(root: dict[str, Any], root_path: Path, target_dir: Path, filename: str, tmp: Path,
                        digest: str, meta_update: dict[str, Any]) -> dict[str, Any]:
    """把下载好的 .part 落到最终路径，写入 meta，并返回导入结果（同名同内容视为已存在）。"""
    dst = target_dir / filename
    existing = False
    try:
        if dst.exists():
            if _file_sha256(dst) == digest:
                tmp.unlink(missing_ok=True)
                existing = True
            else:
                dst = _unique_pdf_target(target_dir, filename)
        if not existing:
            os.replace(tmp, dst)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ApiError(500, "write_failed", f"无法写入文件：{type(exc).__name__}") from exc
    rel = dst.relative_to(root_path).as_posix()
    if not existing and root["id"] != "loose":
        with _META_LOCK:
            meta = load_root_meta(root)
            prev = meta["papers"].get(rel) if isinstance(meta["papers"].get(rel), dict) else {}
            entry = dict(prev)
            entry.update({"title_override": prev.get("title_override"), "added_at": _now_iso()})
            entry.update({k: v for k, v in meta_update.items() if v is not None})
            meta["papers"][rel] = entry
            save_root_meta(root, meta)
    rec = _find_record_by_pdf(root["id"], dst)
    item = rec["item"] if rec else None
    return {"ok": True, "existing": existing, "created": not existing, "item_id": item["id"] if item else None,
            "item": item, "title": meta_update.get("title") or dst.stem, "kind": "paper", "path": rel,
            "source_url": meta_update.get("source_url")}


async def _arxiv_lookup_by_doi(doi: str) -> tuple[str, str] | None:
    """通过 arXiv API 按 DOI 反查 arXiv 论文，返回 (无版本号 id, 原始 id)；查不到返回 None。"""
    url = f"{ARXIV_OA_BASE}?search_query=doi:{quote(doi, safe='/')}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0), follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": ARXIV_UA})
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    try:
        root = ET.fromstring(resp.content)
    except ET.ParseError:
        return None
    for entry in root.findall(f"{_ATOM_NS}entry"):
        title = _norm_ws(entry.findtext(f"{_ATOM_NS}title") or "")
        if not title or title.lower() == "error":
            continue
        id_text = (entry.findtext(f"{_ATOM_NS}id") or "").strip()
        m = re.search(r"/abs/([^?#]+)", id_text)
        if not m:
            continue
        vid = m.group(1).strip("/")
        base = re.sub(r"v\d+$", "", vid)
        if ARXIV_ID_RE.fullmatch(base):
            return base, vid
    return None


async def _find_oa_pdf_url(doi: str, contact_email: str | None) -> str | None:
    """按 DOI 查询开放获取 PDF 直链：OpenAlex 优先，配置了联系邮箱时再查 Unpaywall。"""
    headers = {"User-Agent": IMPORT_UA}
    try:
        params = {"mailto": contact_email} if contact_email else None
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0), follow_redirects=True) as client:
            resp = await client.get(f"{OPENALEX_BASE}/doi:{quote(doi, safe='/')}", params=params, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    cands: list[Any] = []
                    best = data.get("best_oa_location")
                    if isinstance(best, dict):
                        cands.append(best.get("pdf_url"))
                    for loc in data.get("locations") or []:
                        if isinstance(loc, dict):
                            cands.append(loc.get("pdf_url"))
                    oa = data.get("open_access")
                    if isinstance(oa, dict):
                        cands.append(oa.get("oa_url"))
                    for c in cands:
                        if isinstance(c, str) and c.lower().startswith(("http://", "https://")):
                            return c
    except Exception:
        pass
    if not contact_email:
        return None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0), follow_redirects=True) as client:
            resp = await client.get(f"{UNPAYWALL_BASE}/{quote(doi, safe='/')}",
                                    params={"email": contact_email}, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    cands = []
                    best = data.get("best_oa_location")
                    if isinstance(best, dict):
                        cands.append(best.get("url_for_pdf"))
                    for loc in data.get("oa_locations") or []:
                        if isinstance(loc, dict):
                            cands.append(loc.get("url_for_pdf"))
                    for c in cands:
                        if isinstance(c, str) and c.lower().startswith(("http://", "https://")):
                            return c
    except Exception:
        pass
    return None


async def _try_oa_import(cfg: dict[str, Any], imp: dict[str, Any], root: dict[str, Any], target_dir: Path,
                         doi: str | None, *, source_url: str | None, meta: dict[str, Any]) -> dict[str, Any] | None:
    """按 DOI 查找开放获取版本（arXiv 反查 → OpenAlex → Unpaywall）并导入；关闭或找不到返回 None。"""
    if not imp.get("oa_lookup", True):
        return None
    doi_norm = _normalize_doi(doi)
    if not doi_norm:
        return None
    root_path = _root_path(root)
    max_mb = int(imp.get("max_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    if imp.get("arxiv_enabled") is not False:
        found = await _arxiv_lookup_by_doi(doi_norm)
        if found is not None:
            try:
                result = await _import_arxiv_paper(cfg, root, target_dir, found[0], found[1], source_url=source_url)
            except ApiError:
                result = None
            if result is not None:
                result["kind"] = "paper"
                result["via"] = "oa_arxiv"
                return result
    pdf_url = await _find_oa_pdf_url(doi_norm, imp.get("contact_email"))
    if not pdf_url:
        return None
    filename = sanitize_pdf_filename(meta.get("title") or "import", fallback="import", max_len=120)
    try:
        tmp, digest = await _download_pdf_part(pdf_url, target_dir, Path(filename).stem, max_bytes, max_mb,
                                               referer=source_url)
    except ApiError:
        return None
    return await _finalize_pdf(root, root_path, target_dir, filename, tmp, digest, {
        "title": meta.get("title") or Path(filename).stem, "authors": meta.get("authors") or None,
        "year": meta.get("year"), "doi": doi_norm, "source_url": source_url,
        "imported_from": "link", "oa_url": pdf_url,
    })


def _extract_article_html(html_text: str, base_url: str) -> str | None:
    """用 trafilatura 提取正文 HTML；失败时退回 lxml 的 body 内容。返回 HTML 片段或 None。"""
    try:
        import trafilatura
    except ImportError:
        trafilatura = None
    if trafilatura is not None:
        try:
            frag = trafilatura.extract(
                html_text, url=base_url, output_format="html", include_images=True, include_links=True,
                include_tables=True, include_formatting=True, include_comments=False, favor_recall=True)
        except Exception:
            frag = None
        if frag and frag.strip():
            return frag
    try:
        from lxml import html as lxml_html
        doc = lxml_html.fromstring(html_text)
    except Exception:
        return None
    body = doc.find("body")
    if body is None:
        return None
    for el in body.xpath(".//script|.//style|.//noscript|.//nav|.//footer|.//header|.//aside"):
        el.drop_tree()
    inner = "".join(lxml_html.tostring(child, encoding="unicode") for child in body)
    return inner.strip() or None


def _sanitize_article_fragment(fragment: str, base_url: str) -> tuple[Any, list[str]]:
    """清理正文片段：移除危险标签与属性、绝对化链接，返回 (article 容器元素, 待内联图片 URL 列表)。"""
    from lxml import html as lxml_html
    text = fragment.lstrip()
    try:
        if re.match(r"(?i)^(?:<!doctype|<html)", text):
            doc = lxml_html.fromstring(text)
            body = doc.find("body")
            container = lxml_html.Element("article", {"class": "mr-web-report"})
            if body is not None:
                container.text = body.text
                for child in list(body):
                    container.append(child)
            else:
                container.append(doc)
        else:
            container = lxml_html.fragment_fromstring(text, create_parent="article")
            container.set("class", "mr-web-report")
    except Exception as exc:
        raise ApiError(422, "extract_failed", "无法解析网页正文") from exc
    for el in list(container.iter()):
        if not isinstance(el.tag, str):
            continue
        if el is container:
            continue
        if el.getparent() is None:
            continue
        tag = el.tag.lower()
        if tag in _DROP_TAGS:
            el.drop_tree()
            continue
        allowed = _ALLOWED_ATTRS.get(tag, set())
        for attr in list(el.attrib):
            if attr.lower() not in allowed:
                del el.attrib[attr]
    image_urls: list[str] = []
    for el in list(container.iter()):
        if not isinstance(el.tag, str) or el.getparent() is None:
            continue
        tag = el.tag.lower()
        if tag == "a":
            href = (el.get("href") or "").strip()
            absu = urljoin(base_url, href) if href else ""
            if absu.lower().startswith(("http://", "https://")) and not href.startswith("#"):
                el.set("href", absu)
                el.set("target", "_blank")
                el.set("rel", "noopener noreferrer")
            else:
                el.attrib.pop("href", None)
        elif tag == "img":
            src = (el.get("src") or "").strip()
            if not src or src.lower().startswith("data:"):
                continue
            absu = urljoin(base_url, src)
            if absu.lower().startswith(("http://", "https://")):
                el.set("src", absu)
                if absu not in image_urls:
                    image_urls.append(absu)
            else:
                el.drop_tree()
    return container, image_urls


def _sniff_image_mime(raw: bytes) -> str | None:
    """按文件头识别常见位图格式，返回 mime；无法识别返回 None。"""
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _fetch_image_bytes(url: str, referer: str) -> tuple[bytes, str]:
    """下载单张图片并返回 (bytes, mime)；仅接受常见位图且不超过单图上限。"""
    headers = {"Accept": "image/*,*/*;q=0.5", "Referer": referer}
    timeout = httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0)
    async with _open_url_stream(url, headers=headers, timeout=timeout) as (resp, _final):
        if resp.status_code != 200:
            raise ApiError(502, "fetch_failed", f"图片下载失败（HTTP {resp.status_code}）")
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        raw = await _read_chunks_limited(resp.aiter_bytes(), IMPORT_MAX_IMAGE_BYTES, "图片")
    mime = ctype if ctype in _IMAGE_MIMES else _sniff_image_mime(raw)
    if mime not in _IMAGE_MIMES:
        raise ApiError(422, "not_image", "不是支持的图片格式")
    return raw, mime


async def _inline_images(container: Any, image_urls: list[str], base_url: str) -> None:
    """把正文中的远程图片下载并内联为 data URI；失败、超量或超限的图片去掉远程地址只留 alt 文本。"""
    targets = image_urls[:IMPORT_MAX_IMAGES]
    results: dict[str, str | None] = {}
    budget = IMPORT_MAX_SNAPSHOT_BYTES
    sem = asyncio.Semaphore(4)

    async def fetch_one(src: str) -> None:
        nonlocal budget
        async with sem:
            if budget <= 0:
                results[src] = None
                return
            try:
                data, mime = await _fetch_image_bytes(src, base_url)
            except Exception:
                results[src] = None
                return
            if len(data) > budget:
                results[src] = None
                return
            budget -= len(data)
            results[src] = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")

    await asyncio.gather(*(fetch_one(u) for u in targets))
    for el in list(container.iter("img")):
        if el.getparent() is None:
            continue
        data_url = results.get((el.get("src") or "").strip())
        if data_url:
            el.set("src", data_url)
        else:
            el.attrib.pop("src", None)
            if not (el.get("alt") or "").strip():
                el.drop_tree()


def _compose_snapshot(title: str, body_html: str) -> str:
    """组装单文件网页报告快照 HTML（含最小排版样式与快照标记 meta）。"""
    safe_title = html_escape(title or "网页报告")
    return (
        "<!doctype html>\n<html lang=\"zh\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<meta name=\"generator\" content=\"{IMPORT_SNAPSHOT_MARKER}\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{safe_title}</title>\n<style>{_WEB_REPORT_STYLE}</style>\n</head>\n<body>\n"
        f"{body_html}\n</body>\n</html>\n"
    )


async def _import_web_report(root: dict[str, Any], root_path: Path, target_dir: Path, page_url: str,
                             html_text: str, meta: dict[str, Any]) -> dict[str, Any]:
    """把普通网页抓取为单文件 HTML 快照（正文 + 内联图片）并登记为 web_report 条目。"""
    fragment = _extract_article_html(html_text, page_url)
    if not fragment:
        raise ApiError(422, "extract_failed", "无法从该网页提取正文内容（可能需要登录或由脚本渲染）")
    container, image_urls = _sanitize_article_fragment(fragment, page_url)
    await _inline_images(container, image_urls, page_url)
    from lxml import html as lxml_html
    body_html = lxml_html.tostring(container, encoding="unicode", method="html")
    title = (meta.get("title") or _title_from_url(page_url) or "网页报告").strip()[:300]
    data = _compose_snapshot(title, body_html).encode("utf-8")
    if len(data) > IMPORT_MAX_SNAPSHOT_BYTES:
        raise ApiError(413, "too_large", "网页快照超过大小上限（30 MB）")
    filename = sanitize_pdf_filename(title, fallback="web-report", max_len=120)[:-4] + ".html"
    dst = target_dir / filename
    if dst.exists():
        dst = _unique_target(target_dir, filename, ".html")
    try:
        _atomic_write_bytes(dst, data)
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入文件：{type(exc).__name__}") from exc
    rel = dst.relative_to(root_path).as_posix()
    if root["id"] != "loose":
        with _META_LOCK:
            meta_doc = load_root_meta(root)
            prev = meta_doc["papers"].get(rel) if isinstance(meta_doc["papers"].get(rel), dict) else {}
            entry = dict(prev)
            entry.update({
                "title": title, "title_override": prev.get("title_override"), "kind": "web_report",
                "source_url": page_url, "site_name": meta.get("site_name"),
                "authors": meta.get("authors") or [], "published_at": meta.get("published"),
                "added_at": _now_iso(), "imported_from": "web",
            })
            if meta.get("description"):
                entry["description"] = meta["description"]
            meta_doc["papers"][rel] = entry
            save_root_meta(root, meta_doc)
    rec = _find_record_by_path(root["id"], dst)
    item = rec["item"] if rec else None
    return {"ok": True, "existing": False, "created": True, "item_id": item["id"] if item else None,
            "item": item, "title": title, "kind": "web_report", "path": rel, "source_url": page_url}


async def _import_arxiv_paper(cfg: dict[str, Any], root: dict[str, Any], target_dir: Path, base_id: str,
                              versioned_id: str, *, source_url: str | None = None) -> dict[str, Any]:
    """导入 arXiv 论文：同根已有同编号则返回已有条目，否则拉取元数据并下载 PDF 落盘。"""
    imp = cfg.get("import") or {}
    root_path = _root_path(root)
    if root["id"] != "loose":
        meta = load_root_meta(root)
        for rel, entry in meta.get("papers", {}).items():
            if isinstance(entry, dict) and entry.get("arxiv_id") == base_id:
                pdf_path = root_path / rel
                if pdf_path.is_file():
                    rec = _find_record_by_pdf(root["id"], pdf_path)
                    item = rec["item"] if rec else None
                    return {"ok": True, "existing": True, "created": False, "item_id": item["id"] if item else None,
                            "item": item, "arxiv_id": base_id, "title": entry.get("title") or pdf_path.stem,
                            "path": rel, "source_url": entry.get("source_url") or source_url}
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
            if source_url:
                entry["source_url"] = source_url
            meta["papers"][rel] = entry
            save_root_meta(root, meta)
    rec = _find_record_by_pdf(root["id"], dst)
    item = rec["item"] if rec else None
    return {"ok": True, "existing": False, "created": True, "item_id": item["id"] if item else None,
            "item": item, "title": info["title"], "arxiv_id": base_id, "path": rel, "source_url": source_url}


async def _handle_html_page(cfg: dict[str, Any], imp: dict[str, Any], root: dict[str, Any], root_path: Path,
                            target_dir: Path, page_url: str, html_text: str) -> dict[str, Any]:
    """处理 HTML 页面：论文落地页先试页面 PDF 链接与开放获取，否则抓取为网页报告快照。"""
    existing = _find_existing_by_url(root, page_url)
    if existing is not None:
        return existing
    meta = _parse_page_meta(html_text, page_url)
    max_mb = int(imp.get("max_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    if meta.get("pdf_url"):
        filename = sanitize_pdf_filename(meta.get("title") or _title_from_url(meta["pdf_url"]) or "import",
                                         fallback="import", max_len=120)
        pdf_err: ApiError | None = None
        try:
            tmp, digest = await _download_pdf_part(meta["pdf_url"], target_dir, Path(filename).stem, max_bytes,
                                                   max_mb, referer=page_url)
        except ApiError as exc:
            pdf_err = exc
        else:
            return await _finalize_pdf(root, root_path, target_dir, filename, tmp, digest, {
                "title": meta.get("title") or Path(filename).stem, "authors": meta.get("authors") or None,
                "year": meta.get("year"), "doi": meta.get("doi"), "source_url": page_url,
                "imported_from": "link", "site_name": meta.get("site_name"), "venue": meta.get("venue"),
            })
        oa = await _try_oa_import(cfg, imp, root, target_dir, meta.get("doi"), source_url=page_url, meta=meta)
        if oa is not None:
            return oa
        if pdf_err is not None and pdf_err.code == "paywalled":
            raise pdf_err
        raise ApiError(422, "pdf_unavailable",
                       f"页面上的 PDF 链接无法下载（{pdf_err.message if pdf_err else '未知原因'}）。请手动下载 PDF 后用「本地文件」导入。")
    if meta.get("is_paper_page") or meta.get("doi"):
        oa = await _try_oa_import(cfg, imp, root, target_dir, meta.get("doi"), source_url=page_url, meta=meta)
        if oa is not None:
            return oa
        if meta.get("doi"):
            raise ApiError(422, "paywalled", PAYWALL_MESSAGE)
        raise ApiError(422, "pdf_unavailable", "该页面是论文页面，但未找到可下载的 PDF 链接。请手动下载 PDF 后用「本地文件」导入。")
    return await _import_web_report(root, root_path, target_dir, page_url, html_text, meta)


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
    current_page: int | None = None
    extra_images: list[dict[str, Any]] | None = None


class CompactReq(BaseModel):
    history: list[dict[str, Any]] | None = None
    focus: str | None = None


class AiContextReq(BaseModel):
    sig: str = ""
    page_count: int = 0
    pages: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []


class AiImageReq(BaseModel):
    page: int = 1
    data_url: str = ""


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
    return await _import_arxiv_paper(cfg, root, target_dir, base_id, versioned_id)


@app.post("/api/import/url")
async def api_import_url(request: Request):
    """通用链接导入：arXiv 家族 → PDF；论文落地页 → 页面 PDF / 开放获取；普通网页 → 网页报告快照。"""
    body = await _json_body(request)
    cfg = ensure_config()["config"]
    imp = cfg.get("import") or {}
    raw = body.get("input")
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "invalid_url", "请输入链接")
    root_id = body.get("root_id") if isinstance(body.get("root_id"), str) and body.get("root_id") else None
    dir_text = body.get("dir") if isinstance(body.get("dir"), str) else None
    root, target_dir, _rel_dir = _resolve_import_target(cfg, root_id, dir_text)
    root_path = _root_path(root)
    parsed = parse_arxiv_input(raw)
    url: str | None = None
    if parsed is None:
        url = _normalize_link_input(raw)
        parsed = parse_arxiv_input(url)
    if parsed is not None:
        if imp.get("arxiv_enabled") is False:
            raise ApiError(400, "arxiv_disabled", "已关闭从 arXiv 导入（可在设置中开启）")
        base_id, versioned_id = parsed
        source = raw.strip() if re.match(r"(?i)^https?://", raw.strip()) else url
        result = await _import_arxiv_paper(cfg, root, target_dir, base_id, versioned_id, source_url=source)
        result["kind"] = "paper"
        return result
    assert url is not None
    existing = _find_existing_by_url(root, url)
    if existing is not None:
        return existing
    max_mb = int(imp.get("max_mb") or 200)
    max_bytes = max_mb * 1024 * 1024
    headers = {"Accept": "application/pdf,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"}
    async with _open_url_stream(url, headers=headers) as (resp, final_url):
        status = resp.status_code
        if status in (401, 402, 403, 451):
            raise ApiError(422, "paywalled", PAYWALL_MESSAGE)
        if status == 404:
            raise ApiError(404, "not_found", "链接返回 404（页面不存在）")
        if status >= 400:
            raise ApiError(502, "fetch_failed", f"链接返回 HTTP {status}")
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        chunks = resp.aiter_bytes()
        first = await _peek_first_chunk(chunks)
        looks_html = first.lstrip()[:1] == b"<"
        if first[:5] == b"%PDF-" or (ctype in _PDF_CONTENT_TYPES and not looks_html):
            if first[:5] != b"%PDF-":
                raise ApiError(422, "not_pdf", "该链接返回的不是 PDF 文件")
            title = (_title_from_disposition(resp.headers.get("content-disposition"))
                     or _title_from_url(final_url) or "导入的 PDF")
            filename = sanitize_pdf_filename(title, fallback="import", max_len=120)

            async def pdf_chunks() -> AsyncIterator[bytes]:
                yield first
                async for c in chunks:
                    yield c

            tmp, digest = await _write_part_from_chunks(target_dir, Path(filename).stem, pdf_chunks(), max_bytes, max_mb)
            return await _finalize_pdf(root, root_path, target_dir, filename, tmp, digest, {
                "title": title, "source_url": final_url, "imported_from": "link",
            })
        if ctype in _HTML_CONTENT_TYPES or looks_html:
            raw_bytes = first + await _read_chunks_limited(chunks, IMPORT_MAX_HTML_BYTES, "网页")
            html_text = _decode_html_bytes(raw_bytes, resp.headers.get("content-type"))
            return await _handle_html_page(cfg, imp, root, root_path, target_dir, final_url, html_text)
        raise ApiError(422, "unsupported_url", "链接返回的内容既不是 PDF 也不是网页")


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
        message = "连接成功" if ok else _llm_test_error(resp)
        return {"ok": ok, "status": resp.status_code, "latency_ms": latency, "message": message}
    except httpx.TimeoutException:
        latency = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": latency, "message": "连接超时（15 秒无响应）：请检查网络或 Base URL"}
    except httpx.ConnectError:
        latency = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": latency, "message": "无法连接到服务：请检查 Base URL 是否正确、网络是否可用"}
    except Exception as exc:
        latency = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": latency, "message": f"连接失败：{type(exc).__name__}"}


def _llm_test_error(resp: httpx.Response) -> str:
    """把测试连接的 HTTP 失败翻译成用户能据此排查的提示。"""
    detail = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code") or "")
            elif err:
                detail = str(err)
            detail = detail or str(data.get("message") or "")
    except Exception:
        detail = ""
    detail = " ".join(detail.split())[:140]
    code = resp.status_code
    if code in (401, 403):
        return f"API Key 无效或没有权限（HTTP {code}）：请检查 Key 是否填对、是否过期"
    if code == 404:
        return "接口地址或模型名不存在（HTTP 404）：请检查 Base URL（通常以 /v1 结尾）和模型名"
    if code == 429:
        return "请求过于频繁或额度不足（HTTP 429）：请稍后再试或检查账户余额"
    if code == 400:
        return "请求被拒绝（HTTP 400）：请检查模型名是否正确" + (f"（{detail}）" if detail else "")
    return f"服务返回 HTTP {code}" + (f"：{detail}" if detail else "")


@app.post("/api/onboarding/demo")
def api_onboarding_demo():
    """首次引导「先看示例论文」：把内置示例库复制到配置目录，并设为文献库中的一个根。"""
    src = BASE_DIR / "demo"
    if not (src / "library" / "demo-paper.pdf").is_file():
        raise ApiError(500, "demo_missing", "示例论文文件缺失：请从仓库重新获取 demo 目录")
    dst = CONFIG_DIR / "demo"
    try:
        (dst / "library").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "library" / "demo-paper.pdf", dst / "library" / "demo-paper.pdf")
        if (src / "notes").is_dir():
            shutil.copytree(src / "notes", dst / "notes", dirs_exist_ok=True)
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法准备示例论文：{type(exc).__name__}") from exc
    with _CONFIG_LOCK:
        st = ensure_config()
        existing = st["config"]
        raw = json.loads(json.dumps(existing))
        roots = [r for r in raw.get("roots", []) if isinstance(r, dict) and r.get("id") != "demo"]
        roots.insert(0, {
            "id": "demo", "type": "folder", "name": "示例论文", "path": str(dst / "library"),
            "enabled": True, "group_by": "flat", "recursive": False,
            "notes_dir": str(dst / "notes"), "note_mode": "mirror", "state_dir": None,
        })
        raw["roots"] = roots
        raw["onboarding_done"] = True
        raw.setdefault("version", 1)
        cfg, _warnings = validate_config(raw, existing)
        save_config(cfg)
    return _config_payload()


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


@app.get("/api/paper/{pid}/html")
def api_get_paper_html(pid: str):
    """返回网页报告快照 HTML（前端在左栏阅读视图中加载）。"""
    rec = _resolve(pid)
    html = rec.get("html")
    if html is None or not html.is_file():
        raise HTTPException(404, "html not found")
    headers = {
        "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; "
                                   "base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    return FileResponse(str(html), media_type="text/html; charset=utf-8", headers=headers)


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


def _normalize_usage(raw: Any) -> dict[str, int] | None:
    """规范化上游 usage 字段（只保留整数计数字段）。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens"):
        val = raw.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            out[key] = min(val, 100_000_000)
    return out or None


def _validate_chat_message(raw: Any, idx: int) -> dict[str, Any]:
    """校验并规范化单条对话消息；非法抛 ApiError(400, invalid_chat)。"""
    def bad(msg: str) -> ApiError:
        return ApiError(400, "invalid_chat", f"第 {idx + 1} 条消息无效：{msg}")

    if not isinstance(raw, dict):
        raise bad("必须是对象")
    role = raw.get("role")
    if role not in ("user", "assistant", "compaction"):
        raise bad("role 必须是 user、assistant 或 compaction")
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
    if role == "compaction":
        meta = raw.get("meta")
        if isinstance(meta, dict):
            clean: dict[str, Any] = {}
            for key in ("summarized", "kept"):
                val = meta.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    clean[key] = min(val, 100000)
            if meta.get("reason") in ("auto", "manual"):
                clean["reason"] = meta["reason"]
            if isinstance(meta.get("focus"), str) and meta["focus"].strip():
                clean["focus"] = meta["focus"][:200]
            if clean:
                item["meta"] = clean
        return item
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
        clean_pages = sorted({p for p in pages if isinstance(p, int) and not isinstance(p, bool) and p >= 1})
        if clean_pages:
            item["pages"] = clean_pages
    if role == "assistant":
        reasoning = raw.get("reasoning")
        if reasoning is not None:
            if not isinstance(reasoning, str):
                raise bad("reasoning 必须是字符串")
            if reasoning.strip():
                item["reasoning"] = reasoning[:MAX_CHAT_REASONING]
        usage = _normalize_usage(raw.get("usage"))
        if usage:
            item["usage"] = usage
        model = raw.get("model")
        if isinstance(model, str) and model.strip():
            item["model"] = model.strip()[:120]
        effort = raw.get("effort")
        if isinstance(effort, str):
            item["effort"] = effort.strip()[:40]
    if role == "user":
        extra = raw.get("extra_images")
        if extra is not None:
            if not isinstance(extra, list):
                raise bad("extra_images 必须是数组")
            clean_imgs: list[dict[str, Any]] = []
            for entry in extra[:MAX_CHAT_EXTRA_IMAGES]:
                if not isinstance(entry, dict):
                    continue
                page_n, img_id = entry.get("page"), entry.get("id")
                if (isinstance(page_n, int) and not isinstance(page_n, bool) and page_n >= 1
                        and isinstance(img_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", img_id)):
                    clean_imgs.append({"page": page_n, "id": img_id})
            if clean_imgs:
                item["extra_images"] = clean_imgs
    return item


# --------------------------------------------------------------------------- ai context bundle
_AI_CONTEXT_DIR = "ai-context"
_DATA_URL_RE = re.compile(r"^data:image/(jpeg|jpg|png|webp);base64,([A-Za-z0-9+/=\s]+)$")


def _ai_context_name(root: dict[str, Any], pid: str) -> str:
    return f"{_state_key(pid)}.json"


def _read_ai_context(root: dict[str, Any], pid: str) -> dict[str, Any] | None:
    """读取已保存的论文 AI 上下文包（逐页文本 + 图表页图像清单）；不存在或损坏返回 None。"""
    path = state_file(root, _AI_CONTEXT_DIR, _ai_context_name(root, pid))
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
        return None
    data["_dir"] = str(path.parent)
    return data


def _decode_data_url(data_url: Any) -> tuple[bytes, str]:
    """解码 base64 图片 data URL，返回 (bytes, mime)。"""
    m = _DATA_URL_RE.match(str(data_url or "").strip())
    if not m:
        raise ApiError(400, "invalid_image", "图片必须是 base64 编码的 data URL（jpeg/png/webp）")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except Exception as exc:
        raise ApiError(400, "invalid_image", "图片 base64 解码失败") from exc
    if not raw:
        raise ApiError(400, "invalid_image", "图片内容为空")
    if len(raw) > MAX_AI_IMAGE_BYTES:
        raise ApiError(400, "image_too_large", "单张图片过大（上限 2MB）")
    mime = "image/jpeg" if m.group(1) in ("jpeg", "jpg") else f"image/{m.group(1)}"
    return raw, mime


def _ai_context_info(manifest: dict[str, Any] | None) -> dict[str, Any]:
    if not manifest:
        return {"ready": False}
    figs = manifest.get("figures") if isinstance(manifest.get("figures"), list) else []
    return {
        "ready": True, "sig": manifest.get("sig"), "page_count": manifest.get("page_count"),
        "chars": manifest.get("chars", 0), "has_text": bool(manifest.get("has_text")),
        "figure_pages": manifest.get("figure_pages", []), "created_at": manifest.get("created_at"),
        "images_bytes": sum(int(f.get("bytes", 0)) for f in figs if isinstance(f, dict)),
    }


_WEB_BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "blockquote", "figcaption", "dt", "dd",
                   "caption", "tr", "li", "ul", "ol", "table", "div", "figure", "section", "article", "main", "body"}
_WEB_PAGE_CHARS = 12000


def _web_report_pages(html_path: Path) -> list[dict[str, Any]]:
    """把网页报告快照拆成按小标题分段的伪页（[{n, text}]），供 AI 上下文使用。"""
    try:
        from lxml import html as lxml_html
        doc = lxml_html.fromstring(html_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    for bad in doc.xpath("//script|//style|//noscript|//template"):
        bad.drop_tree()
    roots = doc.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' mr-web-report ')]")
    container = roots[0] if roots else (doc.find("body") if doc.find("body") is not None else doc)
    lines: list[tuple[str, str]] = []

    def walk(el: Any) -> None:
        if not isinstance(el.tag, str):
            return
        tag = el.tag.lower()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            t = _norm_ws(el.text_content())
            if t:
                lines.append((tag, t))
            return
        if tag in ("p", "pre", "blockquote", "figcaption", "dt", "dd", "caption", "tr"):
            raw = el.text_content()
            t = raw.rstrip() if tag == "pre" else _norm_ws(raw)
            if t:
                lines.append(("p", t))
            for img in el.iter("img"):
                alt = _norm_ws(img.get("alt") or "")
                if alt:
                    lines.append(("p", f"[图片] {alt}"))
            return
        if tag == "li":
            has_block = any(isinstance(c.tag, str) and c.tag.lower() in _WEB_BLOCK_TAGS for c in el)
            if has_block:
                for c in el:
                    walk(c)
            else:
                t = _norm_ws(el.text_content())
                if t:
                    lines.append(("li", t))
            return
        if tag == "img":
            alt = _norm_ws(el.get("alt") or "")
            if alt:
                lines.append(("p", f"[图片] {alt}"))
            return
        for c in el:
            walk(c)

    walk(container)
    pages: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for tag, text in lines:
        piece = f"{'#' * int(tag[1])} {text}" if tag.startswith("h") else (f"- {text}" if tag == "li" else text)
        if cur and (tag in ("h1", "h2") or cur_len + len(piece) > _WEB_PAGE_CHARS):
            pages.append(cur)
            cur, cur_len = [], 0
        cur.append(piece)
        cur_len += len(piece) + 1
    if cur:
        pages.append(cur)
    out: list[dict[str, Any]] = []
    total = 0
    for idx, parts in enumerate(pages):
        text = "\n".join(parts).strip()
        if not text:
            continue
        if total + len(text) > MAX_PAPER_CHARS:
            break
        total += len(text)
        out.append({"n": len(out) + 1, "text": text})
    return out


def _ensure_web_report_ai_context(rec: dict[str, Any]) -> dict[str, Any] | None:
    """为网页报告构建/复用 AI 上下文清单（伪页文本，无图像）；快照未变时直接复用已存清单。"""
    item = rec["item"]
    html = rec.get("html")
    if html is None or not html.is_file():
        return None
    sig = f"{item.get('html_mtime')}:{item.get('html_size')}"
    root = rec["root"]
    pid = item["id"]
    manifest = _read_ai_context(root, pid)
    if manifest and manifest.get("sig") == sig and manifest.get("source") == "web_report":
        return manifest
    pages = _web_report_pages(html)
    if not pages:
        return None
    data = {
        "version": 1, "sig": sig, "source": "web_report", "page_count": len(pages), "has_text": True,
        "chars": sum(len(p["text"]) for p in pages), "pages": pages, "figures": [], "figure_pages": [],
        "text_hash": _sha1("\n".join(p["text"] for p in pages)), "created_at": _now_iso(),
    }
    path = state_file(root, _AI_CONTEXT_DIR, _ai_context_name(root, pid), for_write=True)
    try:
        _atomic_write_text(path, json.dumps(data, ensure_ascii=False))
    except OSError:
        return None
    data["_dir"] = str(path.parent)
    return data


@app.get("/api/paper/{pid}/ai-context")
def api_get_ai_context(pid: str):
    rec = _resolve(pid)
    if rec["item"].get("has_html") and not rec["item"].get("has_pdf"):
        return _ai_context_info(_ensure_web_report_ai_context(rec))
    return _ai_context_info(_read_ai_context(rec["root"], pid))


@app.post("/api/paper/{pid}/ai-context")
async def api_put_ai_context(pid: str, req: AiContextReq):
    rec = _resolve(pid)
    root = rec["root"]
    sig = str(req.sig or "").strip()[:200]
    if not sig:
        raise ApiError(400, "invalid_ai_context", "缺少 PDF 签名 sig")
    if isinstance(req.page_count, bool) or not isinstance(req.page_count, int) or not (1 <= req.page_count <= MAX_PAPER_PAGES):
        raise ApiError(400, "invalid_ai_context", "页数不合法")
    text_by_page: dict[int, str] = {}
    total_chars = 0
    for entry in req.pages[:MAX_PAPER_PAGES]:
        if not isinstance(entry, dict):
            continue
        n = entry.get("n")
        text = entry.get("text")
        if isinstance(n, bool) or not isinstance(n, int) or not (1 <= n <= req.page_count):
            raise ApiError(400, "invalid_ai_context", "页码不合法")
        if not isinstance(text, str):
            raise ApiError(400, "invalid_ai_context", "页面文本必须是字符串")
        if n in text_by_page:
            raise ApiError(400, "invalid_ai_context", f"页码重复：{n}")
        total_chars += len(text)
        if total_chars > MAX_PAPER_CHARS:
            raise ApiError(400, "ai_context_too_large", "论文文本过长（上限 200 万字符）")
        text_by_page[n] = text
    pages = [{"n": n, "text": text_by_page[n]} for n in sorted(text_by_page)]
    has_text = any(p["text"].strip() for p in pages)

    figures_raw = req.figures[:MAX_PAPER_FIGURES]
    decoded: list[tuple[int, bytes, str]] = []
    seen_pages: set[int] = set()
    for entry in figures_raw:
        if not isinstance(entry, dict):
            continue
        n = entry.get("n")
        if isinstance(n, bool) or not isinstance(n, int) or not (1 <= n <= req.page_count):
            raise ApiError(400, "invalid_ai_context", "图表页页码不合法")
        if n in seen_pages:
            continue
        raw, mime = _decode_data_url(entry.get("data_url"))
        seen_pages.add(n)
        decoded.append((n, raw, mime))

    key = _state_key(pid)
    manifest_path = state_file(root, _AI_CONTEXT_DIR, _ai_context_name(root, pid), for_write=True)
    out_dir = manifest_path.parent
    old = _read_ai_context(root, pid)
    old_files = {str(f.get("file")) for f in (old or {}).get("figures", []) if isinstance(f, dict) and f.get("file")}
    figures: list[dict[str, Any]] = []
    for n, raw, mime in decoded:
        ext = ".png" if "png" in mime else ".webp" if "webp" in mime else ".jpg"
        fname = f"{key}-p{n}{ext}"
        target = out_dir / fname
        try:
            _atomic_write_bytes(target, raw)
        except OSError as exc:
            raise ApiError(500, "write_failed", f"无法写入图表页图像：{type(exc).__name__}") from exc
        figures.append({"n": n, "mime": mime, "file": fname, "bytes": len(raw)})
    for fname in old_files - {f["file"] for f in figures}:
        try:
            (out_dir / fname).unlink(missing_ok=True)
        except OSError:
            pass

    pages_digest = _sha1(json.dumps(pages, ensure_ascii=False))
    manifest = {
        "version": 1, "sig": sig, "page_count": req.page_count, "has_text": has_text,
        "chars": total_chars, "pages": pages, "figures": figures,
        "figure_pages": [f["n"] for f in figures], "text_hash": pages_digest, "created_at": _now_iso(),
    }
    try:
        _atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise ApiError(500, "write_failed", f"无法写入论文上下文：{type(exc).__name__}") from exc
    return {"ok": True, **_ai_context_info(manifest)}


@app.post("/api/paper/{pid}/ai-image")
async def api_put_ai_image(pid: str, req: AiImageReq):
    """保存用户提问时附加的单页图像（如当前阅读页），返回可在对话消息中引用的 id。"""
    rec = _resolve(pid)
    root = rec["root"]
    if isinstance(req.page, bool) or not isinstance(req.page, int) or not (1 <= req.page <= MAX_PAPER_PAGES):
        raise ApiError(400, "invalid_image", "页码不合法")
    raw, mime = _decode_data_url(req.data_url)
    img_id = "img-" + hashlib.sha1(raw).hexdigest()[:16]
    key = _state_key(pid)
    ext = ".png" if "png" in mime else ".webp" if "webp" in mime else ".jpg"
    name = f"{key}-{img_id}{ext}"
    target = state_file(root, _AI_CONTEXT_DIR, name, for_write=True)
    if not target.is_file():
        try:
            _atomic_write_bytes(target, raw)
        except OSError as exc:
            raise ApiError(500, "write_failed", f"无法写入图像：{type(exc).__name__}") from exc
    return {"ok": True, "id": img_id, "page": req.page}


# --------------------------------------------------------------------------- chat context helpers
def _estimate_tokens(text: str) -> int:
    """粗略估算文本 token 数（CJK 字符按 0.9，其余字符按 1/4），仅用于预算与压缩触发。"""
    if not text:
        return 0
    cjk = len(_CJK_CHAR_RE.findall(text))
    other = len(text) - cjk
    return int(cjk * 0.9 + other / 4) + 4


def _estimate_message_tokens(msg: dict[str, Any]) -> int:
    if not isinstance(msg, dict):
        return 0
    role = msg.get("role")
    if role == "compaction":
        return _estimate_tokens("【此前对话摘要（系统自动压缩生成，不是用户新问题）】\n" + str(msg.get("content") or "")) + 4
    text = str(msg.get("content") or "")
    if role == "user" and msg.get("selected_text"):
        text = f"【用户选中的原文】\n{msg['selected_text']}\n\n【用户问题】\n{text}"
    total = _estimate_tokens(text) + 4
    if role == "assistant" and msg.get("reasoning"):
        total += _estimate_tokens(str(msg["reasoning"]))
    extra = msg.get("extra_images")
    if isinstance(extra, list):
        total += len(extra) * IMAGE_TOKEN_ESTIMATE
    return total


def _active_history(messages: list[dict[str, Any]]) -> tuple[int, list[dict[str, Any]]]:
    """返回 (最后一条压缩消息的索引或 0, 活动历史)：最后一条 compaction 之前的旧消息不再送入模型。"""
    for idx in range(len(messages) - 1, -1, -1):
        if messages[idx].get("role") == "compaction":
            return idx, messages[idx:]
    return 0, list(messages)


def _read_ai_image(root: dict[str, Any], pid: str, img_id: str) -> tuple[Path, str] | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", img_id or ""):
        return None
    key = _state_key(pid)
    for ext, mime in ((".jpg", "image/jpeg"), (".png", "image/png"), (".webp", "image/webp")):
        p = state_file(root, _AI_CONTEXT_DIR, f"{key}-{img_id}{ext}")
        if p.is_file():
            return p, mime
    return None


def _data_url_from_file(path: Path, mime: str = "image/jpeg") -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _build_paper_content(manifest: dict[str, Any] | None, *, send_figures: bool, title: str,
                         context_fallback: str, page_filter: set[int] | None = None) -> dict[str, Any]:
    """构造论文正文消息内容：逐页文本 + 图表页图像（按页序，字节稳定以利前缀缓存）。

    Returns: {"content": str|list, "pages": [int], "text_chars": int, "image_count": int, "tokens_est": int}
    """
    if manifest:
        out_dir = Path(manifest.get("_dir") or ".")
        figs = {f["n"]: f for f in manifest.get("figures", []) if isinstance(f, dict) and isinstance(f.get("n"), int)}
        header = "以下是一篇学术论文的全文，按页标注（【第 N 页】），图表页附有页面图像。请以这些内容为依据回答用户问题。\n\n"
        footer = "\n=== 论文内容结束 ==="
        assembled: list[dict[str, Any]] = []
        buf: list[str] = [header]
        pages_in: list[int] = []
        chars = 0
        for page in manifest.get("pages", []):
            n = page.get("n")
            if not isinstance(n, int) or (page_filter is not None and n not in page_filter):
                continue
            text = str(page.get("text") or "").strip()
            chars += len(text)
            pages_in.append(n)
            buf.append(f"【第 {n} 页】\n{text}\n\n")
            fig = figs.get(n)
            if send_figures and fig and fig.get("file"):
                url = _data_url_from_file(out_dir / str(fig["file"]), str(fig.get("mime") or "image/jpeg"))
                if url:
                    assembled.append({"type": "text", "text": "".join(buf)})
                    buf = []
                    assembled.append({"type": "text", "text": f"【第 {n} 页图像】"})
                    assembled.append({"type": "image_url", "image_url": {"url": url}})
        buf.append(footer)
        if buf:
            assembled.append({"type": "text", "text": "".join(buf)})
        image_count = sum(1 for x in assembled if x.get("type") == "image_url")
        text_all = "".join(str(x.get("text", "")) for x in assembled)
        tokens_est = _estimate_tokens(text_all) + image_count * IMAGE_TOKEN_ESTIMATE
        content: Any = text_all if image_count == 0 else assembled
        return {"content": content, "pages": pages_in, "text_chars": chars, "image_count": image_count,
                "tokens_est": tokens_est}
    # 回退：没有已保存的上下文包时使用客户端传来的 context 文本
    context = (context_fallback or "")[:MAX_CHAT_CONTEXT]
    block = f"论文标题：{title}\n\n=== 论文内容（按页标注）===\n{context}\n=== 论文内容结束 ==="
    return {"content": block, "pages": _context_pages(context), "text_chars": len(context), "image_count": 0,
            "tokens_est": _estimate_tokens(block)}


def _user_message_text(msg: dict[str, Any]) -> str:
    content = str(msg.get("content") or "")
    selected = str(msg.get("selected_text") or "").strip()
    if selected:
        return f"【用户选中的原文】\n{selected}\n\n【用户问题】\n{content}"
    return content


def _extra_image_parts(root: dict[str, Any], pid: str, entries: Any) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if not isinstance(entries, list):
        return parts
    for entry in entries[:MAX_CHAT_EXTRA_IMAGES]:
        if not isinstance(entry, dict):
            continue
        page_n, img_id = entry.get("page"), entry.get("id")
        if not isinstance(page_n, int) or not isinstance(img_id, str):
            continue
        found = _read_ai_image(root, pid, img_id)
        if not found:
            continue
        path, mime = found
        url = _data_url_from_file(path, mime)
        if not url:
            continue
        parts.append({"type": "text", "text": f"【第 {page_n} 页图像】"})
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _upstream_history(messages: list[dict[str, Any]], root: dict[str, Any] | None, pid: str | None,
                      cfg: dict[str, str]) -> list[dict[str, Any]]:
    """把活动历史（最后一条压缩消息起）转换为上游消息；压缩条目作为带标记的 user 消息。"""
    _, active = _active_history(messages)
    out: list[dict[str, Any]] = []
    for msg in active:
        role = msg.get("role")
        if role == "compaction":
            out.append({"role": "user", "content": "【此前对话摘要（系统自动压缩生成，不是用户新问题）】\n" + str(msg.get("content") or "")})
        elif role == "user":
            text = _user_message_text(msg)
            imgs = _extra_image_parts(root, pid, msg.get("extra_images")) if (root and pid) else []
            if imgs:
                out.append({"role": "user", "content": [{"type": "text", "text": text}, *imgs]})
            else:
                out.append({"role": "user", "content": text})
        elif role == "assistant":
            item: dict[str, Any] = {"role": "assistant", "content": str(msg.get("content") or "")}
            if msg.get("reasoning") and msg.get("model") in (None, cfg.get("model")):
                item["reasoning_content"] = str(msg["reasoning"])
            out.append(item)
    return out


def _history_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(_estimate_message_tokens(m) for m in messages)


def _chat_context_snapshot(root: dict[str, Any] | None, pid: str | None, messages: list[dict[str, Any]],
                           ai_cfg: dict[str, Any]) -> dict[str, Any]:
    """计算当前对话的上下文用量：优先使用上一轮真实 usage，否则本地估算。"""
    _, active = _active_history(messages)
    last_usage: dict[str, Any] | None = None
    for m in active:
        if m.get("role") == "assistant" and isinstance(m.get("usage"), dict):
            last_usage = m["usage"]
    window = int(ai_cfg["context_window"])
    auto_at = int(window * float(ai_cfg["auto_compact_ratio"]))
    if last_usage and isinstance(last_usage.get("prompt_tokens"), int):
        tokens = int(last_usage["prompt_tokens"]) + int(last_usage.get("completion_tokens", 0) or 0)
        source = "usage"
    else:
        tokens = _estimate_tokens(CHAT_SYSTEM_PROMPT + CHAT_BOOTSTRAP_ACK) + _history_tokens(active)
        manifest = _read_ai_context(root, pid) if (root and pid) else None
        if manifest:
            tokens += _paper_tokens_estimate(manifest, ai_cfg.get("send_figures", True))
        source = "estimate"
    percent = round(min(999.0, tokens * 100.0 / window), 1) if window else 0.0
    return {"context_window": window, "auto_compact_at": auto_at, "context_tokens": tokens,
            "context_percent": percent, "source": source}


def _paper_tokens_estimate(manifest: dict[str, Any], send_figures: bool) -> int:
    text_tokens = sum(_estimate_tokens(str(p.get("text") or "")) for p in manifest.get("pages", []))
    figs = manifest.get("figures") if isinstance(manifest.get("figures"), list) else []
    return text_tokens + (len(figs) * IMAGE_TOKEN_ESTIMATE if send_figures else 0)


@app.get("/api/paper/{pid}/chat")
def api_get_chat(pid: str):
    rec = _resolve(pid)
    messages, etag = _read_chat(_chat_file(rec["root"], pid))
    ai_cfg = _ai_settings(_read_config_quiet())
    return {"version": 1, "paper_id": pid, "messages": messages, "etag": etag,
            "context": _chat_context_snapshot(rec["root"], pid, messages, ai_cfg)}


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
        ai_cfg = _ai_settings(_read_config_quiet())
        return {"ok": True, "etag": _etag_of_text(text), "count": len(messages),
                "context": _chat_context_snapshot(root, pid, messages, ai_cfg)}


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


_CONTEXT_OVERFLOW_RE = re.compile(
    r"(context[_ ]length|context length exceeded|maximum context|too many tokens|token limit|context window|"
    r"input is too long|prompt is too long|exceeds? .*context|exceeded? .*token)", re.I)


def _extract_usage(raw: Any) -> dict[str, int] | None:
    """从上游 usage 对象提取统一计数字段（含 cached_tokens / reasoning_tokens）。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        val = raw.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            out[key] = val
    cached = None
    ptd = raw.get("prompt_tokens_details")
    if isinstance(ptd, dict):
        cached = ptd.get("cached_tokens")
    if not isinstance(cached, int) or isinstance(cached, bool):
        cached = raw.get("cached_tokens")
    if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0:
        out["cached_tokens"] = cached
    reasoning = None
    ctd = raw.get("completion_tokens_details")
    if isinstance(ctd, dict):
        reasoning = ctd.get("reasoning_tokens")
    if isinstance(reasoning, int) and not isinstance(reasoning, bool) and reasoning >= 0:
        out["reasoning_tokens"] = reasoning
    return out or None


def _strip_reasoning(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not any(isinstance(m, dict) and "reasoning_content" in m for m in messages):
        return messages
    return [{k: v for k, v in m.items() if k != "reasoning_content"} if isinstance(m, dict) else m for m in messages]


async def _stream_events(cfg: dict[str, str], system_prompt: str, messages: list[dict[str, Any]], *,
                         prompt_cache_options: bool = False, include_usage: bool = True,
                         emit_reasoning: bool = False) -> AsyncIterator[dict[str, Any]]:
    """向 OpenAI 兼容上游发起流式补全，产出事件 dict：delta / reasoning / usage / done / error。

    400 时按错误信息逐项降级重试（prompt_cache_options → reasoning_content → stream_options →
    reasoning_effort）；网络错误重试一次。上下文超限错误带 ``code=context_overflow``。
    """
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "MagicReader/1.0",
    }
    timeout = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)
    url = cfg["base_url"] + "/chat/completions"
    effort = bool(cfg.get("effort"))
    cache_opt = bool(prompt_cache_options)
    usage_opt = bool(include_usage)
    msgs = [dict(m) for m in messages]
    last_err = "unknown error"
    net_retries = 0
    async with httpx.AsyncClient(timeout=timeout) as client:
        for _attempt in range(8):
            payload: dict[str, Any] = {
                "model": cfg["model"],
                "messages": [{"role": "system", "content": system_prompt}, *msgs],
                "stream": True,
            }
            if effort:
                payload["reasoning_effort"] = cfg["effort"]
            if cache_opt:
                payload["prompt_cache_options"] = {"mode": "implicit", "ttl": "5m"}
            if usage_opt:
                payload["stream_options"] = {"include_usage": True}
            emitted = False
            collected: list[str] = []
            usage_raw: Any = None
            try:
                async with client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code != 200:
                        body = (await resp.aread()).decode("utf-8", "replace")[:600]
                        last_err = f"HTTP {resp.status_code}: {body}"
                        if resp.status_code in (400, 413):
                            low = body.lower()
                            changed = False
                            if cache_opt and ("prompt_cache_options" in low or "cache_options" in low):
                                cache_opt = False
                                changed = True
                            elif "reasoning_content" in low and any("reasoning_content" in m for m in msgs):
                                msgs = _strip_reasoning(msgs)
                                changed = True
                            elif usage_opt and ("stream_options" in low or "include_usage" in low):
                                usage_opt = False
                                changed = True
                            elif effort and ("reasoning_effort" in low or "unknown field" in low or "extra" in low
                                             or "unrecognized" in low or "unsupported" in low):
                                effort = False
                                changed = True
                            elif effort and resp.status_code == 400 and "reasoning_effort" in low:
                                effort = False
                                changed = True
                            if changed:
                                continue
                        code = "context_overflow" if (resp.status_code in (400, 413) and _CONTEXT_OVERFLOW_RE.search(body)) else ""
                        yield {"type": "error", "message": last_err[:400], "code": code}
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
                        if obj.get("usage"):
                            usage_raw = obj["usage"]
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        rc = delta.get("reasoning_content")
                        if rc:
                            if emit_reasoning:
                                yield {"type": "reasoning", "text": rc}
                        chunk = delta.get("content")
                        if chunk:
                            emitted = True
                            collected.append(chunk)
                            yield {"type": "delta", "text": chunk}
                full = "".join(collected)
                usage = _extract_usage(usage_raw)
                if usage:
                    yield {"type": "usage", "usage": usage}
                if full or usage:
                    yield {"type": "done", "chars": len(full), "usage": usage}
                else:
                    yield {"type": "error", "message": "模型未返回内容", "code": ""}
                return
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = f"网络错误: {type(exc).__name__}"
                if emitted or net_retries >= 1:
                    yield {"type": "error", "message": last_err, "code": ""}
                    return
                net_retries += 1
                await _sleep(0.8)
                continue
    yield {"type": "error", "message": last_err, "code": ""}


async def _stream_chat_completion(cfg: dict[str, str], system_prompt: str, messages: list[dict[str, Any]],
                                  cache_key: str | None = None) -> AsyncIterator[str]:
    """翻译等场景的 SSE 包装：只输出 delta/done/error 三类事件文本。"""
    collected: list[str] = []
    async for ev in _stream_events(cfg, system_prompt, messages, prompt_cache_options=False, include_usage=False):
        kind = ev.get("type")
        if kind == "delta":
            collected.append(ev["text"])
            yield _sse({"type": "delta", "text": ev["text"]})
        elif kind == "done":
            full = "".join(collected)
            if full and cache_key:
                _cache_put(cache_key, full)
            yield _sse({"type": "done", "chars": len(full)})
        elif kind == "error":
            yield _sse({"type": "error", "message": ev.get("message", "unknown error")})


async def _collect_completion(cfg: dict[str, str], system_prompt: str,
                              messages: list[dict[str, Any]]) -> tuple[str, dict[str, int] | None]:
    """非交互场景（如上下文压缩）收集完整文本与 usage；失败抛 RuntimeError。"""
    parts: list[str] = []
    usage: dict[str, int] | None = None
    async for ev in _stream_events(cfg, system_prompt, messages, prompt_cache_options=False,
                                   include_usage=True, emit_reasoning=False):
        if ev["type"] == "delta":
            parts.append(ev["text"])
        elif ev["type"] == "usage":
            usage = ev.get("usage")
        elif ev["type"] == "error":
            raise RuntimeError(ev.get("message") or "上游返回错误")
    return "".join(parts), usage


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


def _context_pages(context: str) -> list[int]:
    """从上下文的「【第 N 页】」标题解析出引用的页码（升序去重）。"""
    return sorted({int(n) for n in re.findall(r"【第\s*(\d+)\s*页】", context)})


def _sanitize_history(history: Any) -> list[dict[str, Any]]:
    """宽松过滤客户端传来的历史：丢弃非法条目，截断到最近 MAX_CHAT_MESSAGES 条。"""
    if not isinstance(history, list):
        return []
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(history):
        if not isinstance(raw, dict):
            continue
        try:
            out.append(_validate_chat_message(raw, i))
        except ApiError:
            continue
    return out[-MAX_CHAT_MESSAGES:]


def _cited_pages(text: str, page_count: int | None = None) -> list[int]:
    """从回答文本的「第 N 页」引用里解析页码；page_count 已知时过滤越界页码。"""
    pages = {int(n) for n in re.findall(r"第\s*(\d+)\s*页", text or "")}
    if page_count:
        pages = {p for p in pages if 1 <= p <= page_count}
    return sorted(pages)


def _clean_extra_images(entries: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(entries, list):
        return out
    for entry in entries[:MAX_CHAT_EXTRA_IMAGES]:
        if not isinstance(entry, dict):
            continue
        page_n, img_id = entry.get("page"), entry.get("id")
        if (isinstance(page_n, int) and not isinstance(page_n, bool) and page_n >= 1
                and isinstance(img_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", img_id)):
            out.append({"page": page_n, "id": img_id})
    return out


def _format_message_for_summary(msg: dict[str, Any]) -> str:
    role = msg.get("role")
    content = str(msg.get("content") or "").strip()
    if role == "compaction":
        return "【此前的对话摘要】\n" + content
    if role == "user":
        sel = str(msg.get("selected_text") or "").strip()
        prefix = f"（用户引用了原文：{sel[:500]}）\n" if sel else ""
        return "用户：\n" + prefix + content
    return "助手：\n" + content


def _compaction_keep_tokens(auto_at: int) -> int:
    """压缩时保留原文的 token 预算：默认 20K，窗口较小时按阈值 10% 缩小。"""
    return max(400, min(COMPACT_KEEP_TOKENS, auto_at // 10))


def _split_for_compaction(active: list[dict[str, Any]], keep_tokens: int = COMPACT_KEEP_TOKENS,
                          force: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """把活动历史拆成 (待摘要, 保留原文)：从末尾保留约 keep_tokens 的最近消息。

    force=True 时（上游已报上下文超限）无论预算都至少摘要早期消息、只保留最后一轮。
    """
    if len(active) < COMPACT_MIN_MESSAGES:
        return None
    cut = len(active)
    kept_tokens = 0
    for i in range(len(active) - 1, -1, -1):
        t = _estimate_message_tokens(active[i])
        if kept_tokens + t > keep_tokens and (len(active) - i) >= 2:
            break
        kept_tokens += t
        cut = i
    if cut == len(active):
        cut = max(0, len(active) - COMPACT_MIN_MESSAGES)
    if force:
        if len(active) <= COMPACT_MIN_MESSAGES:
            return None
        cut = len(active) - COMPACT_MIN_MESSAGES
    if 0 < cut < len(active) and active[cut].get("role") == "assistant":
        cut -= 1
    summarized = active[:cut]
    kept = active[cut:]
    if not summarized or not any(m.get("role") != "compaction" for m in summarized):
        return None
    return summarized, kept


async def _summarize_history(cfg: dict[str, str], messages: list[dict[str, Any]],
                             focus: str | None = None) -> tuple[str, dict[str, int] | None]:
    transcript = "\n\n".join(_format_message_for_summary(m) for m in messages)
    if len(transcript) > 800000:
        transcript = transcript[-800000:]
    prompt = "请把下面这段对话压缩为交接摘要：\n\n" + transcript
    if focus:
        prompt += "\n\n用户希望摘要重点保留：" + focus
    text, usage = await _collect_completion(cfg, COMPACT_SYSTEM_PROMPT, [{"role": "user", "content": prompt}])
    text = text.strip()
    if not text:
        raise RuntimeError("模型返回了空摘要")
    return text, usage


async def _compact_history(cfg: dict[str, str], history: list[dict[str, Any]], *, reason: str,
                           focus: str | None = None, keep_tokens: int = COMPACT_KEEP_TOKENS,
                           force: bool = False) -> dict[str, Any] | None:
    """对当前活动历史执行一次压缩；返回 {history, event, usage} 或 None（无需/无法压缩）。

    旧消息保留在 history 原位置供回看；新 compaction 条目插在待摘要段之后、保留段之前。
    """
    active_start, active = _active_history(history)
    split = _split_for_compaction(active, keep_tokens, force=force)
    if not split:
        return None
    summarized, kept = split
    summary, usage = await _summarize_history(cfg, summarized, focus)
    meta: dict[str, Any] = {"summarized": len(summarized), "kept": len(kept), "reason": reason}
    if focus:
        meta["focus"] = focus[:200]
    entry = {"role": "compaction", "content": summary, "ts": _now_iso(), "meta": meta}
    new_history = [*history[:active_start], *summarized, entry, *kept]
    event = {"at_index": active_start + len(summarized), "summary": summary,
             "summarized": len(summarized), "kept": len(kept), "reason": reason, "usage": usage,
             "ts": entry["ts"]}
    return {"history": new_history, "event": event, "usage": usage}


_AI_KEYWORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{2,}|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}")


def _page_keywords(text: str) -> list[str]:
    kws: set[str] = set()
    for word in _AI_KEYWORD_RE.findall(text or ""):
        low = word.lower()
        if len(low) >= 2:
            kws.add(low)
        if re.match(r"[\u4e00-\u9fff]", word):
            for i in range(len(word) - 1):
                kws.add(word[i:i + 2])
    return list(kws)[:120]


def _shrink_paper_content(paper: dict[str, Any], manifest: dict[str, Any] | None, *, question: str, selected: str,
                          current_page: int | None, send_figures: bool, title: str, budget_tokens: int,
                          force: bool = False) -> dict[str, Any] | None:
    """论文全文超出预算时按「首页 + 当前页 + 关键词匹配页」节选；返回新的 paper 结构或 None。"""
    if not manifest:
        return None
    pages = manifest.get("pages", [])
    n_to_text = {p.get("n"): str(p.get("text") or "") for p in pages if isinstance(p.get("n"), int)}
    if not n_to_text:
        return None
    figs = set(manifest.get("figure_pages") or [])
    kws = _page_keywords(question + " " + selected)
    scores = {}
    for n, text in n_to_text.items():
        low = text.lower()
        scores[n] = sum(low.count(k) for k in kws) if kws else 0
    order: list[int] = []
    for n in [1, current_page, *sorted(n_to_text, key=lambda x: (-scores.get(x, 0), x))]:
        if isinstance(n, int) and n in n_to_text and n not in order:
            order.append(n)
    chosen: list[int] = []
    used = 0
    for n in order:
        t = _estimate_tokens(n_to_text[n]) + (IMAGE_TOKEN_ESTIMATE if (send_figures and n in figs) else 0)
        if chosen and used + t > budget_tokens:
            continue
        chosen.append(n)
        used += t
    if not chosen:
        chosen = [order[0]]
    if len(chosen) >= len(n_to_text):
        if not force:
            return None
        chosen = sorted(chosen)[:max(1, len(chosen) // 2)]
    chosen.sort()
    return _build_paper_content(manifest, send_figures=send_figures, title=title, context_fallback="",
                                page_filter=set(chosen))


@app.post("/api/chat")
async def api_chat(req: ChatReq):
    cfg = load_llm_config()
    if not cfg["api_key"]:
        return JSONResponse({"error": "llm_not_configured", "message": CHAT_NOT_CONFIGURED_MESSAGE}, status_code=400)
    question = (req.question or "").strip()[:MAX_CHAT_QUESTION]
    if not question:
        return JSONResponse({"error": "empty", "message": "问题不能为空"}, status_code=400)
    selected = (req.selected_text or "").strip()[:MAX_CHAT_SELECTED]
    title = (req.title or "").strip() or "（未命名）"
    ai_cfg = _ai_settings(_read_config_quiet())
    window = int(ai_cfg["context_window"])
    auto_at = int(window * float(ai_cfg["auto_compact_ratio"]))
    root: dict[str, Any] | None = None
    manifest: dict[str, Any] | None = None
    if req.paper_id:
        try:
            rec = _resolve(req.paper_id)
            root = rec["root"]
            manifest = _read_ai_context(root, req.paper_id)
            if manifest is None and rec["item"].get("has_html") and not rec["item"].get("has_pdf"):
                manifest = _ensure_web_report_ai_context(rec)
        except Exception:
            root, manifest = None, None

    history = _sanitize_history(req.history)
    extra_images = _clean_extra_images(req.extra_images)
    new_user: dict[str, Any] = {"role": "user", "content": question}
    if selected:
        new_user["selected_text"] = selected
    if extra_images:
        new_user["extra_images"] = extra_images

    paper = _build_paper_content(manifest, send_figures=ai_cfg["send_figures"], title=title,
                                 context_fallback=req.context)
    system_tokens = _estimate_tokens(CHAT_SYSTEM_PROMPT + CHAT_BOOTSTRAP_ACK)

    def estimate(hist: list[dict[str, Any]], paper_obj: dict[str, Any]) -> int:
        return system_tokens + int(paper_obj["tokens_est"]) + _history_tokens(hist) + _estimate_message_tokens(new_user) + 32

    last_model, last_effort = None, None
    for m in history:
        if m.get("role") == "assistant" and m.get("model"):
            last_model, last_effort = m.get("model"), m.get("effort") or ""
    cache_reset = bool(history and last_model and (last_model != cfg["model"] or last_effort != (cfg.get("effort") or "")))

    def build_question_msg() -> dict[str, Any]:
        text = _user_message_text(new_user)
        imgs = _extra_image_parts(root, req.paper_id, extra_images) if (root and req.paper_id) else []
        if imgs:
            return {"role": "user", "content": [{"type": "text", "text": text}, *imgs]}
        return {"role": "user", "content": text}

    def shrink_by_budget(hist: list[dict[str, Any]], force: bool) -> dict[str, Any] | None:
        fixed = system_tokens + _history_tokens(hist) + _estimate_message_tokens(new_user) + 32 + 2000
        budget = max(2000, auto_at - fixed) if not force else max(1500, (auto_at - fixed) // 2)
        return _shrink_paper_content(paper, manifest, question=question, selected=selected,
                                     current_page=req.current_page, send_figures=ai_cfg["send_figures"],
                                     title=title, budget_tokens=budget, force=force)

    async def gen():
        nonlocal history, paper
        est = estimate(history, paper)
        _, active = _active_history(history)
        keep_tokens = _compaction_keep_tokens(auto_at)
        need_compact = est >= auto_at and _split_for_compaction(active, keep_tokens) is not None
        yield _sse({"type": "meta", "model": cfg["model"], "reasoning_effort": cfg.get("effort") or "",
                    "context_window": window, "auto_compact_at": auto_at,
                    "context_tokens": min(est, window), "context_percent": round(min(999.0, est * 100.0 / window), 1),
                    "will_compact": need_compact, "bundle": bool(manifest),
                    "page_count": manifest.get("page_count") if manifest else None,
                    "paper_pages": paper.get("pages", []),
                    "figure_pages": list(manifest.get("figure_pages") or []) if manifest else [],
                    "cache_reset": cache_reset})
        if need_compact:
            try:
                result = await _compact_history(cfg, history, reason="auto", focus=None, keep_tokens=keep_tokens)
            except Exception as exc:
                result = None
                yield _sse({"type": "notice", "level": "warn", "message": f"上下文压缩失败：{exc}；将继续回答"})
            if result:
                history = result["history"]
                est = estimate(history, paper)
                yield _sse({"type": "compaction", **result["event"]})
        if est >= auto_at and manifest:
            shrunk = shrink_by_budget(history, force=False)
            if shrunk is not None:
                paper = shrunk
                est = estimate(history, paper)
                shown = paper.get("pages", [])
                yield _sse({"type": "notice", "level": "warn", "paper_truncated": True,
                            "pages": shown,
                            "message": "论文全文超出上下文预算，已切换为节选模式（第 " + "、".join(str(p) for p in shown[:24]) + ("…" if len(shown) > 24 else "") + " 页）"})

        for attempt in range(2):
            msgs = [{"role": "user", "content": paper["content"]},
                    {"role": "assistant", "content": CHAT_BOOTSTRAP_ACK},
                    *_upstream_history(history, root, req.paper_id, cfg),
                    build_question_msg()]
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            usage: dict[str, int] | None = None
            overflow: dict[str, Any] | None = None
            async for ev in _stream_events(cfg, CHAT_SYSTEM_PROMPT, msgs, prompt_cache_options=True,
                                           include_usage=True, emit_reasoning=True):
                kind = ev["type"]
                if kind == "delta":
                    content_parts.append(ev["text"])
                    yield _sse({"type": "delta", "text": ev["text"]})
                elif kind == "reasoning":
                    reasoning_parts.append(ev["text"])
                    yield _sse({"type": "reasoning", "text": ev["text"]})
                elif kind == "usage":
                    usage = ev.get("usage")
                elif kind == "error":
                    if ev.get("code") == "context_overflow" and attempt == 0:
                        overflow = ev
                    else:
                        yield _sse({"type": "error", "message": ev.get("message") or "未知错误"})
                        return
                    break
                elif kind == "done":
                    full = "".join(content_parts)
                    pages = _cited_pages(full, manifest.get("page_count") if manifest else None)
                    if usage and isinstance(usage.get("prompt_tokens"), int):
                        ctx_tokens = int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0) or 0)
                        src = "usage"
                    else:
                        ctx_tokens = estimate(history, paper) + _estimate_tokens(full)
                        src = "estimate"
                    yield _sse({"type": "done", "chars": len(full), "pages": pages, "usage": usage,
                                "context_tokens": ctx_tokens,
                                "context_percent": round(min(999.0, ctx_tokens * 100.0 / window), 1),
                                "context_source": src, "model": cfg["model"], "effort": cfg.get("effort") or "",
                                "reasoning_chars": sum(len(x) for x in reasoning_parts)})
                    return
            if overflow is None:
                return
            # 上游报告上下文超限：再压缩一次或节选论文后重试一次
            changed = False
            if len(_active_history(history)[1]) > COMPACT_MIN_MESSAGES or _split_for_compaction(_active_history(history)[1], keep_tokens, force=True) is not None:
                try:
                    result = await _compact_history(cfg, history, reason="auto", focus=None, keep_tokens=keep_tokens, force=True)
                except Exception:
                    result = None
                if result:
                    history = result["history"]
                    changed = True
                    yield _sse({"type": "compaction", **result["event"]})
            if manifest:
                shrunk = shrink_by_budget(history, force=True)
                if shrunk is not None:
                    paper = shrunk
                    changed = True
                    yield _sse({"type": "notice", "level": "warn", "paper_truncated": True,
                                "pages": paper.get("pages", []),
                                "message": "论文内容仍超出模型窗口，已进一步节选页面后重试"})
            if not changed:
                yield _sse({"type": "error", "message": overflow.get("message") or "上下文超出模型窗口"})
                return

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/paper/{pid}/chat/compact")
async def api_chat_compact(pid: str, req: CompactReq):
    cfg = load_llm_config()
    if not cfg["api_key"]:
        return JSONResponse({"error": "llm_not_configured", "message": CHAT_NOT_CONFIGURED_MESSAGE}, status_code=400)
    rec = _resolve(pid)
    history = _sanitize_history(req.history)
    focus = (req.focus or "").strip()[:200] or None
    ai_cfg = _ai_settings(_read_config_quiet())
    keep_tokens = _compaction_keep_tokens(int(int(ai_cfg["context_window"]) * float(ai_cfg["auto_compact_ratio"])))
    try:
        result = await _compact_history(cfg, history, reason="manual", focus=focus, keep_tokens=keep_tokens)
    except Exception as exc:
        raise ApiError(502, "compaction_failed", f"压缩失败：{exc}") from exc
    if not result:
        return JSONResponse({"error": "nothing_to_compact", "message": "当前对话还很短，不需要压缩"}, status_code=400)
    return {"ok": True, "compaction": result["event"], "messages": result["history"], "usage": result["usage"],
            "context": _chat_context_snapshot(rec["root"], pid, result["history"], ai_cfg)}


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
