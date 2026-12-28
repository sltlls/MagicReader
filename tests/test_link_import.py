"""链接导入测试：arXiv 家族链接、PDF 直链、论文落地页、付费墙与开放获取回退、网页报告快照。"""
from __future__ import annotations

import json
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
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2501.12345v2</id>
    <title>Attention Is All You Need</title>
    <published>2025-01-20T00:00:00Z</published>
    <summary>An abstract about attention.</summary>
    <author><name>Alice Zhang</name></author>
    <arxiv:primary_category term="cs.CL"/>
  </entry>
</feed>
"""
EMPTY_FEED = '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'

LANDING_HTML = """<!doctype html><html><head><title>Deep Paper - IEEE Xplore</title>
<meta name="citation_title" content="Deep Paper: A Study">
<meta name="citation_author" content="Alice Zhang">
<meta name="citation_author" content="Bob Li">
<meta name="citation_publication_date" content="2024/06/01">
<meta name="citation_doi" content="10.1109/CVPR.2024.00001">
<meta name="citation_pdf_url" content="/files/deep-paper.pdf">
</head><body><p>Abstract page</p></body></html>"""

PAYWALL_PAGE = """<!doctype html><html><head><title>Paywalled Paper - Journal</title>
<meta name="citation_title" content="Paywalled Paper">
<meta name="citation_author" content="Carol Wu">
<meta name="citation_doi" content="10.1145/1234567.1234568">
<meta name="citation_pdf_url" content="/files/forbidden.pdf">
</head><body><p>Subscribe to read</p></body></html>"""

BLOG_HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>Scaling Laws in Practice - Tech Blog</title>
<meta property="og:site_name" content="Tech Blog"></head>
<body><nav><a href="/">Home</a></nav>
<article>
<h1>Scaling Laws in Practice</h1>
<p>This is a long technical report about training large models efficiently. We discuss data quality,
learning rate schedules, and evaluation protocols in detail for practitioners.</p>
<h2>Method</h2>
<p>We use a simple recipe that works well across scales. The recipe combines careful data curation with a
stable optimizer configuration and thorough ablation studies over many runs. See <a href="/docs/recipe">the recipe docs</a> for details.</p>
<p><img src="/img/fig1.png" alt="Figure one"></p>
<h2>Results</h2>
<p>Our results show consistent gains at every scale we tested, including small, medium, and large
configurations. We also report failure cases and lessons learned from the experiments.</p>
<script>window.evil = 1</script>
</article>
<footer>copyright footer text</footer></body></html>"""


def _folder_root(root_id: str, path: Path) -> dict:
    return {
        "id": root_id, "type": "folder", "name": root_id.title(), "path": str(path), "enabled": True,
        "group_by": "folder", "recursive": True, "notes_dir": None, "note_mode": "sidecar", "state_dir": None,
    }


def _config(roots: list[dict], import_cfg: dict | None = None) -> dict:
    cfg = {
        "version": 1, "port": 8787, "roots": roots, "note_template": "# {title} 阅读笔记\n\n",
        "import": {"max_mb": 200, "arxiv_enabled": True},
        "notion": {"enabled": False, "publish_script": None},
    }
    if import_cfg is not None:
        cfg["import"] = import_cfg
    return cfg


class _LinkMock:
    """本地模拟 HTTP 上游：PDF、落地页、付费墙、博客、图片、重定向与开放获取接口。"""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.queries: list[dict] = []
        self.oa_feed = EMPTY_FEED
        self.openalex: dict | None = None
        self.unpaywall: dict | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                outer.requests.append(path)
                if path == "/paper.pdf":
                    self._send(200, PDF_BYTES, "application/pdf",
                               {"Content-Disposition": 'attachment; filename="direct-paper.pdf"'})
                elif path == "/files/deep-paper.pdf":
                    self._send(200, PDF_BYTES + b"%deep", "application/pdf")
                elif path == "/files/oa.pdf":
                    self._send(200, PDF_BYTES + b"%oa", "application/pdf")
                elif path == "/files/forbidden.pdf":
                    self._send(403, b"forbidden", "text/plain")
                elif path == "/landing":
                    self._send(200, LANDING_HTML.encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/paywall":
                    self._send(200, PAYWALL_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/forbidden":
                    self._send(403, b"login required", "text/html")
                elif path == "/blog/scaling-laws":
                    self._send(200, BLOG_HTML.encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/img/fig1.png":
                    self._send(200, PNG_BYTES, "image/png")
                elif path == "/redirect":
                    self._send(302, b"", "text/html", {"Location": "/landing"})
                elif path == "/loop":
                    self._send(302, b"", "text/html", {"Location": "/loop"})
                elif path == "/api/query":
                    outer.queries.append(parse_qs(parsed.query))
                    self._send(200, outer.oa_feed.encode("utf-8"), "application/atom+xml")
                elif path.startswith("/arxiv/pdf/"):
                    outer.arxiv_pdf_requests = getattr(outer, "arxiv_pdf_requests", []) + [path[len("/arxiv/pdf/"):]]
                    self._send(200, PDF_BYTES + b"%arxiv", "application/pdf")
                elif path.startswith("/openalex/works/"):
                    if outer.openalex is None:
                        self._send(404, b"{}", "application/json")
                    else:
                        self._send(200, json.dumps(outer.openalex).encode("utf-8"), "application/json")
                elif path.startswith("/unpaywall/"):
                    if outer.unpaywall is None:
                        self._send(404, b"{}", "application/json")
                    else:
                        self._send(200, json.dumps(outer.unpaywall).encode("utf-8"), "application/json")
                else:
                    self._send(404, b"not found", "text/plain")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import server

    orig = (server.CONFIG_DIR, server.KIMI_ENV, server.LLM_ENV, server.CONFIG_FILE, server.CACHE_DB, server._CONFIG_ERROR,
            server.ARXIV_API_BASE, server.ARXIV_PDF_BASE, server.ARXIV_OA_BASE, server.OPENALEX_BASE,
            server.UNPAYWALL_BASE, server._URL_GUARD)
    home = tmp_path / "home"
    home.mkdir()
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    monkeypatch.setattr(server, "HOME", home)
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    server._set_config_dir(cfg_dir)
    server._CONFIG_ERROR = None
    mock = _LinkMock()
    monkeypatch.setattr(server, "ARXIV_API_BASE", mock.url("/api/query"))
    monkeypatch.setattr(server, "ARXIV_PDF_BASE", mock.url("/arxiv/pdf"))
    monkeypatch.setattr(server, "ARXIV_OA_BASE", mock.url("/api/query"))
    monkeypatch.setattr(server, "OPENALEX_BASE", mock.url("/openalex/works"))
    monkeypatch.setattr(server, "UNPAYWALL_BASE", mock.url("/unpaywall"))
    monkeypatch.setattr(server, "_URL_GUARD", False)
    fld = tmp_path / "library"
    fld.mkdir()
    client = TestClient(server.app)
    r = client.put("/api/config", headers=HDR, json=_config([_folder_root("fld", fld)]))
    assert r.status_code == 200, r.text
    try:
        yield SimpleNamespace(server=server, client=client, fld=fld, mock=mock, tmp=tmp_path)
    finally:
        mock.close()
        (server.CONFIG_DIR, server.KIMI_ENV, server.LLM_ENV, server.CONFIG_FILE, server.CACHE_DB,
         server._CONFIG_ERROR, server.ARXIV_API_BASE, server.ARXIV_PDF_BASE, server.ARXIV_OA_BASE,
         server.OPENALEX_BASE, server.UNPAYWALL_BASE, server._URL_GUARD) = orig


def _import(env, payload: dict):
    return env.client.post("/api/import/url", headers=HDR, json=payload)


def _lib(env) -> dict[str, dict]:
    r = env.client.get("/api/library")
    assert r.status_code == 200
    return {x["id"]: x for x in r.json()["items"]}


def _meta(env) -> dict:
    return json.loads((env.fld / ".paper-reader" / "meta.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- parse_arxiv_input
def test_parse_arxiv_input_html_family(env):
    parse = env.server.parse_arxiv_input
    ok = {
        "https://arxiv.org/html/2501.12345v2": ("2501.12345", "2501.12345v2"),
        "https://arxiv.org/html/2501.12345": ("2501.12345", "2501.12345"),
        "arxiv.org/html/2501.12345": ("2501.12345", "2501.12345"),
        "https://ar5iv.labs.arxiv.org/html/2501.12345": ("2501.12345", "2501.12345"),
        "https://ar5iv.org/abs/2501.12345": ("2501.12345", "2501.12345"),
        "https://arxiv.org/format/2501.12345": ("2501.12345", "2501.12345"),
        "https://doi.org/10.48550/arXiv.2501.12345": ("2501.12345", "2501.12345"),
        "https://doi.org/10.48550/arXiv.2501.12345v3": ("2501.12345", "2501.12345v3"),
        "https://huggingface.co/papers/2501.12345": ("2501.12345", "2501.12345"),
        "https://www.alphaxiv.org/abs/2501.12345": ("2501.12345", "2501.12345"),
    }
    for text, expect in ok.items():
        assert parse(text) == expect, text
    for bad in ["https://evil.com/html/2501.12345", "https://arxiv.org/html/", "https://arxiv.org/abs/2501.12345.6",
                "https://example.com/abs/2501.12345"]:
        assert parse(bad) is None, bad


# --------------------------------------------------------------------------- arXiv family via /api/import/url
def test_link_import_arxiv_html_converts_to_pdf(env):
    env.mock.oa_feed = ATOM_FEED
    r = _import(env, {"input": "https://arxiv.org/html/2501.12345v2"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] is True and j["arxiv_id"] == "2501.12345" and j["kind"] == "paper"
    assert env.mock.arxiv_pdf_requests == ["2501.12345v2"]
    entry = next(iter(_meta(env)["papers"].values()))
    assert entry["arxiv_id"] == "2501.12345"
    assert entry["source_url"] == "https://arxiv.org/html/2501.12345v2"
    assert j["item"]["has_pdf"] is True and j["item"]["has_html"] is False


def test_link_import_bare_doi_redirects_to_arxiv(env):
    env.mock.oa_feed = ATOM_FEED
    r = _import(env, {"input": "10.48550/arXiv.2501.12345"})
    assert r.status_code == 200, r.text
    assert r.json()["arxiv_id"] == "2501.12345"
    assert env.mock.arxiv_pdf_requests == ["2501.12345"]


# --------------------------------------------------------------------------- direct PDF / landing page
def test_link_import_direct_pdf_and_dedupe(env):
    url = env.mock.url("/paper.pdf")
    r = _import(env, {"input": url})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] is True and j["kind"] == "paper"
    pdf = env.fld / "inbox" / "direct-paper.pdf"
    assert pdf.is_file() and pdf.read_bytes() == PDF_BYTES
    entry = _meta(env)["papers"]["inbox/direct-paper.pdf"]
    assert entry["source_url"] == url and entry["imported_from"] == "link"
    assert j["item"]["has_pdf"] is True
    r2 = _import(env, {"input": url})
    assert r2.status_code == 200
    assert r2.json()["existing"] is True and r2.json()["item_id"] == j["item_id"]


def test_link_import_landing_citation_pdf(env):
    r = _import(env, {"input": env.mock.url("/landing")})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] is True and j["title"] == "Deep Paper: A Study"
    pdf = env.fld / "inbox" / "Deep Paper A Study.pdf"
    assert pdf.is_file() and pdf.read_bytes() == PDF_BYTES + b"%deep"
    entry = _meta(env)["papers"]["inbox/Deep Paper A Study.pdf"]
    assert entry["title"] == "Deep Paper: A Study" and entry["doi"] == "10.1109/CVPR.2024.00001"
    assert entry["authors"] == ["Alice Zhang", "Bob Li"] and entry["year"] == 2024
    assert entry["source_url"] == env.mock.url("/landing") and entry["imported_from"] == "link"


def test_link_import_redirect_followed(env):
    r = _import(env, {"input": env.mock.url("/redirect")})
    assert r.status_code == 200, r.text
    entry = next(iter(_meta(env)["papers"].values()))
    assert entry["source_url"] == env.mock.url("/landing")


def test_link_import_too_many_redirects(env):
    r = _import(env, {"input": env.mock.url("/loop")})
    assert r.status_code == 502 and r.json()["error"] == "too_many_redirects"


# --------------------------------------------------------------------------- paywall / OA fallback
def test_link_import_paywalled_without_oa(env):
    r = _import(env, {"input": env.mock.url("/paywall")})
    assert r.status_code == 422 and r.json()["error"] == "paywalled"
    assert "本地文件" in r.json()["message"]
    assert list(env.fld.rglob("*.pdf")) == []
    r2 = _import(env, {"input": env.mock.url("/forbidden")})
    assert r2.status_code == 422 and r2.json()["error"] == "paywalled"


def test_link_import_oa_fallback_arxiv_doi(env):
    env.mock.oa_feed = ATOM_FEED
    r = _import(env, {"input": env.mock.url("/paywall")})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["via"] == "oa_arxiv" and j["arxiv_id"] == "2501.12345"
    assert any(q.get("search_query") == ["doi:10.1145/1234567.1234568"] for q in env.mock.queries)
    entry = next(iter(_meta(env)["papers"].values()))
    assert entry["source_url"] == env.mock.url("/paywall")


def test_link_import_oa_fallback_openalex(env):
    env.mock.oa_feed = EMPTY_FEED
    env.mock.openalex = {"best_oa_location": {"pdf_url": env.mock.url("/files/oa.pdf")}}
    r = _import(env, {"input": env.mock.url("/paywall")})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["title"] == "Paywalled Paper" and j["kind"] == "paper"
    pdf = env.fld / "inbox" / "Paywalled Paper.pdf"
    assert pdf.is_file() and pdf.read_bytes() == PDF_BYTES + b"%oa"
    entry = _meta(env)["papers"]["inbox/Paywalled Paper.pdf"]
    assert entry["doi"] == "10.1145/1234567.1234568" and entry["source_url"] == env.mock.url("/paywall")


def test_link_import_oa_lookup_disabled(env):
    r = env.client.put("/api/config", headers=HDR, json=_config(
        [_folder_root("fld", env.fld)], import_cfg={"max_mb": 200, "arxiv_enabled": True, "oa_lookup": False}))
    assert r.status_code == 200, r.text
    env.mock.oa_feed = ATOM_FEED
    r = _import(env, {"input": env.mock.url("/paywall")})
    assert r.status_code == 422 and r.json()["error"] == "paywalled"
    assert env.mock.requests.count("/api/query") == 0


def test_link_import_paper_page_without_pdf(env):
    html = "<html><head><meta name=\"citation_title\" content=\"No PDF\"></head><body></body></html>"
    env.mock.openalex = None
    # 复用 /paywall 但去掉 DOI 与 PDF 链接的页面：用 /landing 的变体不方便，直接测解析函数
    meta = env.server._parse_page_meta(html, "https://example.com/x")
    assert meta["is_paper_page"] is True and meta["pdf_url"] is None and meta["doi"] is None


# --------------------------------------------------------------------------- web report snapshot
def test_link_import_web_report_snapshot(env):
    url = env.mock.url("/blog/scaling-laws")
    r = _import(env, {"input": url})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["created"] is True and j["kind"] == "web_report"
    html_path = env.fld / "inbox" / "Scaling Laws in Practice - Tech Blog.html"
    assert html_path.is_file()
    text = html_path.read_text(encoding="utf-8")
    assert 'name="generator" content="MagicReader snapshot"' in text
    assert "<script" not in text and "window.evil" not in text
    assert "data:image/png;base64," in text
    assert 'target="_blank"' in text and 'rel="noopener noreferrer"' in text
    assert "copyright footer" not in text
    entry = _meta(env)["papers"]["inbox/Scaling Laws in Practice - Tech Blog.html"]
    assert entry["kind"] == "web_report" and entry["source_url"] == url
    assert entry["imported_from"] == "web" and entry["site_name"] == "Tech Blog"
    item = j["item"]
    assert item["kind"] == "web_report" and item["has_html"] is True and item["has_pdf"] is False
    assert item["source_url"] == url
    lib = _lib(env)
    assert lib[item["id"]]["has_html"] is True
    # 快照接口带 CSP；PDF 接口 404
    h = env.client.get(f"/api/paper/{item['id']}/html")
    assert h.status_code == 200 and "MagicReader snapshot" in h.text
    assert "default-src 'none'" in h.headers["content-security-policy"]
    assert h.headers["x-content-type-options"] == "nosniff"
    assert env.client.get(f"/api/paper/{item['id']}/pdf").status_code == 404
    # AI 上下文：按小标题拆伪页，无图像
    ai = env.client.get(f"/api/paper/{item['id']}/ai-context")
    assert ai.status_code == 200
    info = ai.json()
    assert info["ready"] is True and info["page_count"] >= 2 and info["has_text"] is True
    assert info["figure_pages"] == [] and info["chars"] > 100
    # 同链接再次导入 → 已存在
    r2 = _import(env, {"input": url})
    assert r2.status_code == 200 and r2.json()["existing"] is True and r2.json()["item_id"] == item["id"]


def test_web_report_pages_split_by_heading(env):
    p = env.fld / "sample.html"
    p.write_text(
        '<!doctype html><html><head><meta name="generator" content="MagicReader snapshot"></head><body>'
        '<article class="mr-web-report"><h1>Title</h1><p>Intro text.</p>'
        '<h2>Section A</h2><p>Alpha body.</p><ul><li>one</li><li>two</li></ul>'
        '<h2>Section B</h2><p>Beta body.</p><p><img src="data:image/png;base64,AA==" alt="fig alt"></p>'
        '</article></body></html>', encoding="utf-8")
    pages = env.server._web_report_pages(p)
    assert [x["n"] for x in pages] == [1, 2, 3]
    assert "Intro text." in pages[0]["text"]
    assert "Alpha body." in pages[1]["text"] and "- one" in pages[1]["text"]
    assert "Beta body." in pages[2]["text"] and "[图片] fig alt" in pages[2]["text"]


def test_plain_html_not_listed_as_web_report(env):
    (env.fld / "random.html").write_text("<html><body>not ours</body></html>", encoding="utf-8")
    items = _lib(env)
    assert all(x["kind"] != "web_report" for x in items.values())
    assert list(items) == []


# --------------------------------------------------------------------------- validation / guard
def test_link_import_invalid_inputs(env):
    r = _import(env, {"input": "   "})
    assert r.status_code == 400 and r.json()["error"] == "invalid_url"
    r = _import(env, {"input": "not a url"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_url"
    r = _import(env, {"input": "ftp://example.com/a.pdf"})
    assert r.status_code == 400 and r.json()["error"] == "unsupported_url"
    r = _import(env, {"input": "javascript:alert(1)"})
    assert r.status_code == 400 and r.json()["error"] in ("invalid_url", "unsupported_url")


def test_link_import_ssrf_guard_blocks_private_hosts(env, monkeypatch):
    monkeypatch.setattr(env.server, "_URL_GUARD", True)
    for bad in [env.mock.url("/paper.pdf"), env.mock.url("/landing"), "http://localhost:1/x",
                "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/a", "http://[::1]/x"]:
        r = _import(env, {"input": bad})
        assert r.status_code == 400 and r.json()["error"] == "blocked_host", bad
    assert env.mock.requests == []


def test_config_oa_lookup_and_contact_email_validation(env):
    cfg = _config([_folder_root("fld", env.fld)],
                  import_cfg={"max_mb": 200, "arxiv_enabled": True, "oa_lookup": False,
                              "contact_email": "user@example.com"})
    r = env.client.put("/api/config", headers=HDR, json=cfg)
    assert r.status_code == 200, r.text
    imp = r.json()["config"]["import"]
    assert imp["oa_lookup"] is False and imp["contact_email"] == "user@example.com"
    cfg["import"]["contact_email"] = "not-an-email"
    r = env.client.put("/api/config", headers=HDR, json=cfg)
    assert r.status_code == 400 and r.json()["error"] == "invalid_contact_email"
    cfg["import"]["contact_email"] = ""
    cfg["import"]["oa_lookup"] = "yes"
    r = env.client.put("/api/config", headers=HDR, json=cfg)
    assert r.status_code == 400 and r.json()["error"] == "invalid_config"
