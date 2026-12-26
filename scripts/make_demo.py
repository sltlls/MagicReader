#!/usr/bin/env python3
"""生成 MagicReader 演示库：一篇虚构的玩具论文 PDF、对应 Markdown 笔记、配图与独立配置。

用法：python scripts/make_demo.py [目标目录]（默认 <仓库>/demo）
生成后运行：python server.py --config-dir <目标目录>/config
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

PAGE_W, PAGE_H = 612, 792
FONT_SIZE = 15
LINE_STEP = 26
TITLE_SIZE = 20

PAPER_PAGES: list[list[tuple[str, str]]] = [
    [
        ("title", "Toy Attention: A Small Demo Paper for MagicReader"),
        ("meta", "Alice Example, Bob Example - Demo Institute"),
        ("h", "Abstract"),
        ("p", "We present a tiny encoder-decoder model that demonstrates"),
        ("p", "scaled dot-product attention on synthetic sequence tasks."),
        ("p", "Despite its small size, the model reaches 81.2% accuracy,"),
        ("p", "outperforming a comparable recurrent baseline by 9.9 points."),
        ("h", "1 Introduction"),
        ("p", "Attention lets a model weight every position of an input"),
        ("p", "sequence when producing each output token. In this demo"),
        ("p", "paper we keep the architecture minimal so that every step"),
        ("p", "of the computation can be traced by hand on one page."),
    ],
    [
        ("h", "2 Method"),
        ("p", "Given queries Q, keys K and values V, scaled dot-product"),
        ("p", "attention is defined as softmax(Q K^T / sqrt(d_k)) V."),
        ("p", "Each layer applies attention followed by a residual add and"),
        ("p", "layer normalization. Positional encodings are added to the"),
        ("p", "input embeddings before the first encoder block."),
        ("h", "3 Experiments"),
        ("p", "We train on a synthetic copy-and-reverse task with 100k"),
        ("p", "examples. Table 1 reports accuracy on the held-out split."),
        ("p", "The recurrent baseline reaches 71.3% and toy attention"),
        ("p", "with positional encodings reaches 81.2% accuracy."),
    ],
    [
        ("h", "4 Limitations"),
        ("p", "The main limitation is that experiments only cover"),
        ("p", "synthetic sequences. Behaviour on natural language and"),
        ("p", "long documents remains untested in this demo."),
        ("h", "5 Conclusion"),
        ("p", "Toy Attention is a compact, reproducible example of the"),
        ("p", "core ideas behind transformer models. All code and data"),
        ("p", "generation scripts are released for teaching purposes."),
        ("p", "We hope readers find it a useful starting point."),
    ],
]

DEMO_NOTE = """# Toy Attention 阅读笔记

> [!TIP] 这是一份演示笔记
> 与左侧的演示 PDF 一起由 `scripts/make_demo.py` 生成，用来体验笔记渲染、批注、截图摘录与 AI 辅读。

## 一句话总结

**Toy Attention** 用一个极简的编码器–解码器结构演示了缩放点积注意力（Scaled Dot-Product Attention）的计算流程，并在合成序列任务上给出了玩具规模的对比实验。

## 核心贡献

1. 提出可复现的玩具版注意力实现（第 2 页）。
2. 给出合成序列任务上的消融实验（第 2 页）。
3. 开源代码与数据生成脚本用于教学（第 3 页）。

## 方法

注意力权重由查询与键的点积经过缩放和 softmax 得到：

$$
\\operatorname{Attention}(Q, K, V) = \\operatorname{softmax}\\left(\\frac{QK^\\top}{\\sqrt{d_k}}\\right)V
$$

残差连接与层归一化写成：

$$ y = \\operatorname{LayerNorm}(x + \\operatorname{Attention}(x)) $$

核心伪代码：

```python
def attention(q, k, v):
    scores = q @ k.transpose(-2, -1) / math.sqrt(q.size(-1))
    weights = scores.softmax(dim=-1)
    return weights @ v
```

![演示配图：编码器-解码器示意](assets/demo-paper/demo-figure.png)

## 实验对比

| 模型 | 参数量 | 准确率 |
|---|---|---|
| LSTM baseline | 1.2M | 71.3% |
| Toy Attention | 1.1M | 78.6% |
| + 位置编码 | 1.1M | 81.2% |

- [x] 复现 baseline
- [x] 消融位置编码
- [ ] 尝试更大的隐藏维度

## 摘录与思考

> [!QUOTE] 摘录 · 第 3 页
> The main limitation is that experiments only cover synthetic sequences.

> 局限在于只验证了合成序列；真实语料上的表现仍需要进一步实验。

## 术语

- **Scaled Dot-Product Attention**：缩放点积注意力
- **Multi-Head**：多头注意力，把 Q / K / V 投影到多个子空间
"""


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _page_content(lines: list[tuple[str, str]]) -> bytes:
    parts: list[str] = []
    y = 730
    for kind, text in lines:
        if kind == "title":
            parts.append(f"BT /F2 {TITLE_SIZE} Tf 60 {y} Td ({_pdf_escape(text)}) Tj ET")
            y -= 34
        elif kind == "h":
            y -= 8
            parts.append(f"BT /F2 {FONT_SIZE + 2} Tf 60 {y} Td ({_pdf_escape(text)}) Tj ET")
            y -= LINE_STEP
        elif kind == "meta":
            parts.append(f"BT /F1 {FONT_SIZE - 1} Tf 60 {y} Td ({_pdf_escape(text)}) Tj ET")
            y -= LINE_STEP
        else:
            parts.append(f"BT /F1 {FONT_SIZE} Tf 60 {y} Td ({_pdf_escape(text)}) Tj ET")
            y -= LINE_STEP
    return "\n".join(parts).encode("latin-1")


def make_pdf(pages: list[list[tuple[str, str]]]) -> bytes:
    n = len(pages)
    page_ids = [3 + 2 * i for i in range(n)]
    content_ids = [4 + 2 * i for i in range(n)]
    font1, font2 = 3 + 2 * n, 4 + 2 * n
    objs: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] /Count {n} >>".encode(),
    }
    for i in range(n):
        objs[page_ids[i]] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                             f"/Resources << /Font << /F1 {font1} 0 R /F2 {font2} 0 R >> >> "
                             f"/Contents {content_ids[i]} 0 R >>").encode()
        stream = _page_content(pages[i])
        objs[content_ids[i]] = b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
    objs[font1] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objs[font2] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for oid in sorted(objs):
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + objs[oid] + b"\nendobj\n"
    size = max(objs) + 1
    xref = len(out)
    out += f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n"
    for oid in range(1, size):
        out += f"{offsets[oid]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _write_png(path: Path, width: int, height: int, pixel) -> None:
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(pixel(x, y))
    png = (b"\x89PNG\r\n\x1a\n"
           + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + _png_chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def make_figure_png(path: Path) -> None:
    """画一张极简的编码器-解码器方块示意图（无文字，纯几何）。"""
    w, h = 640, 200
    bg = (250, 249, 246)
    boxes = [
        (40, 70, 120, 60, (47, 91, 216)),     # encoder
        (250, 70, 140, 60, (31, 122, 77)),    # attention
        (440, 70, 150, 60, (179, 48, 44)),    # decoder
    ]
    lines = [(160, 100, 250, 100), (390, 100, 440, 100)]

    def in_box(x: int, y: int, bx: int, by: int, bw: int, bh: int, pad: int = 0) -> bool:
        return bx + pad <= x <= bx + bw - pad and by + pad <= y <= by + bh - pad

    def pixel(x: int, y: int) -> tuple[int, int, int]:
        for lx1, ly1, lx2, ly2 in lines:
            if ly1 - 2 <= y <= ly1 + 2 and lx1 <= x <= lx2:
                return (120, 126, 135)
        for bx, by, bw, bh, color in boxes:
            if in_box(x, y, bx, by, bw, bh):
                if in_box(x, y, bx, by, bw, bh, 5):
                    return (255, 255, 255) if (x + y) % 23 else (236, 240, 250)
                return color
        if y < 6 or y > h - 7 or x < 6 or x > w - 7:
            return (228, 225, 216)
        return bg

    _write_png(path, w, h, pixel)


def make_demo(target: Path) -> None:
    lib = target / "library"
    notes = target / "notes"
    cfg_dir = target / "config"
    lib.mkdir(parents=True, exist_ok=True)
    (notes / "assets" / "demo-paper").mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    (lib / "demo-paper.pdf").write_bytes(make_pdf(PAPER_PAGES))
    make_figure_png(notes / "assets" / "demo-paper" / "demo-figure.png")
    (notes / "demo-paper.md").write_text(DEMO_NOTE, encoding="utf-8")

    config = {
        "version": 1,
        "port": 8787,
        "roots": [{
            "id": "demo", "type": "folder", "name": "Demo Library", "path": str(lib.resolve()), "enabled": True,
            "group_by": "folder", "recursive": True, "notes_dir": str(notes.resolve()),
            "note_mode": "mirror", "state_dir": None,
        }],
        "note_template": "# {title} 阅读笔记\n\n",
        "import": {"max_mb": 200, "arxiv_enabled": True, "default_root_id": None},
        "notion": {"enabled": False, "publish_script": None},
    }
    (cfg_dir / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pid = f"fld__demo__{hashlib.sha1(b'demo-paper.pdf').hexdigest()[:10]}"
    (cfg_dir / "README.md").write_text(
        "# 演示配置\n\n本目录由 `python scripts/make_demo.py` 生成，`config.json` 指向同级的 `library/` 与 `notes/`。\n\n"
        "```bash\npython server.py --config-dir demo/config\n```\n\n"
        "启动后在浏览器打开 http://127.0.0.1:8787/ ；模型 API Key 可在「设置 → 模型」中填写（不配置也能使用阅读、笔记、批注与截图摘录）。\n\n"
        f"演示论文条目的内部 id：`{pid}`\n",
        encoding="utf-8",
    )


def main() -> None:
    here = Path(__file__).resolve().parent.parent
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else here / "demo"
    make_demo(target)
    print(f"[make_demo] 已生成演示库：{target}")
    print(f"[make_demo] 启动：python server.py --config-dir {target / 'config'}")


if __name__ == "__main__":
    main()
