"""Word 报告解析模块（模块 2）。

对外入口只有 ``doc_parsing(doc_id, code_id) -> dict``。内部按三层组织：

- 加载层：把 docx 完整结构读进来（不是只取纯文本）；
- 抽取层：按固定章节切块，代码标记行与占位行静默剔除；
- 校验层：格式/章节结果按规则项计数，**只记录不抛异常**。

只支持官方固定模板；不支持自由格式文档。详细契约与决策见
记忆目录的 ``doc-parsing-plan.md``。

⚠️ 与沙箱门面一样，本文件位于 ``core/`` 但会反向 import ``services`` 取
``Document`` 记录。实现时保持“入口全异常降级”，不要向上抛。
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docx import Document as DocxDocument
from docx.oxml.ns import qn
from docx.shared import Length
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from automaticgradingagentproject.core.database import SessionLocal
from automaticgradingagentproject.core.enums.format_error_enum import DocFormatCheck
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.services import marking_service

# 必需章节（宽松口径：全文至少出现一次即可，不要求每个专题都出现）。
_APPENDIX = "附录"
REQUIRED_CHAPTERS: tuple[str, ...] = (
    "1 题目与要求",
    "2 功能设计",
    "3 功能代码",
    "4 调试与测试",
    "5 总结",
    _APPENDIX,
)


def _chapter_regex(canonical: str, *, numbered: bool) -> re.Pattern[str]:
    """由章节全名生成匹配式；``numbered=False`` 时编号可省略（自动编号标题用）。"""
    match = re.match(r"^(\d+)\s+(.+)$", canonical)
    if match:
        number, name = match.groups()
        prefix = rf"{number}\s*[\.、．]?\s*" if numbered else ""
    else:
        name = canonical
        prefix = ""
    if name == _APPENDIX:
        body = r"附\s*录\s*[A-Za-z0-9一二三四五六七八九十]{0,3}"
    else:
        body = r"\s*".join(re.escape(char) for char in name)
    return re.compile(rf"^\s*{prefix}{body}\s*(?:[（(][^）)]*[）)])?\s*$")


# 固定标题匹配：允许 “5总结”“1. 题目与要求”，也允许模板自带的括号说明，
# 例如 “1 题目与要求（左对齐，宋体粗四号）”。
_CHAPTER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (canonical, _chapter_regex(canonical, numbered=True)) for canonical in REQUIRED_CHAPTERS
)
# Word 自动编号不会把编号写进 ``Paragraph.text``；样式命中时省略编号再匹配一次。
_BARE_CHAPTER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (canonical, _chapter_regex(canonical, numbered=False)) for canonical in REQUIRED_CHAPTERS
)

# 代码标记与模板占位行：仅用于静默剔除，不做代码校验。
CODE_PLACEHOLDER = "请将代码粘贴到此处"

_COMMENT_BEGIN_RE = re.compile(r"^<!--\s*CODE_BEGIN\s*-->\s*$", re.IGNORECASE)
_COMMENT_END_RE = re.compile(r"^<!--\s*CODE_END\s*-->\s*$", re.IGNORECASE)
_CODE_BEGIN_RE = re.compile(r"^\[CODE_BEGIN:([^\]]*)\]\s*$", re.IGNORECASE)
_CODE_END_RE = re.compile(r"^\[CODE_END\]\s*$", re.IGNORECASE)
# 中文输入法可能给出全角括号/冒号，识别前先归一。
_MARKER_TRANSLATION = str.maketrans({"［": "[", "］": "]", "【": "[", "】": "]", "：": ":"})

# 兜底字号：一级标题四号 14pt；任务书里的“附录”用小四 12pt。
_DEFAULT_FALLBACK_SIZES: tuple[float, ...] = (14.0,)
_FALLBACK_SIZES: dict[str, tuple[float, ...]] = {
    _APPENDIX: (12.0, 14.0),
}

# 文件体积上限：防止超大文件/压缩炸弹拖垮批阅进程。
_MAX_DOCX_BYTES = 20 * 1024 * 1024
_MAX_DOCX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
_MAX_XML_PART_BYTES = 32 * 1024 * 1024
_MAX_COMPRESSION_RATIO = 100

# 小节标题（1.1 / 2.3.1），用于行距校验时跳过标题段。
_NUMBERED_HEADING_RE = re.compile(r"^\s*\d+(?:[\.、．]\d+)+\s*\S")


@dataclass
class ChapterBlock:
    """抽取层的内部章节块。

    ``contents`` 只取 ``text``；其余字段留给校验层定位与降级提示。
    ``lines`` 保留（正文块序号, 文本），供抽取层剔除代码片段。

    坐标空间：``start_index`` / ``end_index`` 是 ``_iter_body_items`` 扁平化后
    的正文条目 0 基下标（块级内容控件已展开），闭区间；``lines`` 序号同一坐标。
    """

    title: str
    text: str
    start_index: int
    end_index: int
    via_fallback: bool = False  # True = 该章靠“格式兜底”而不是标题样式命中
    lines: list[tuple[int, str]] = field(default_factory=list)


_W_P = qn("w:p")
_W_TBL = qn("w:tbl")
_W_SDT = qn("w:sdt")
_W_SDT_CONTENT = qn("w:sdtContent")
_W_R = qn("w:r")
_W_T = qn("w:t")
_W_TAB = qn("w:tab")
_W_BR = qn("w:br")


def _iter_block_elements(container: Any) -> Iterator[Any]:
    """按文档顺序产出段落/表格元素，递归展开块级内容控件 ``w:sdt``。"""
    for child in container.iterchildren():
        if child.tag in (_W_P, _W_TBL):
            yield child
        elif child.tag == _W_SDT:
            content = child.find(_W_SDT_CONTENT)
            if content is not None:
                yield from _iter_block_elements(content)


def _iter_body_items(document: Any) -> Iterator[Any]:
    """按文档顺序产出正文里的段落和表格（不含页眉页脚）。

    块级 ``w:sdt`` 会展开成 ``w:sdtContent`` 内的条目；所有消费方必须使用
    同一个迭代器，坐标才是同一套扁平化下标。
    """
    for element in _iter_block_elements(document.element.body):
        if element.tag == _W_P:
            yield Paragraph(element, document)
        else:
            yield Table(element, document)


def _paragraph_text(paragraph: Paragraph) -> str:
    """递归收集段落内全部 ``w:t``（含超链接、内联内容控件、修订插入）。"""
    parts: list[str] = []
    for element in paragraph._p.iter():
        if element.tag == _W_T:
            parts.append(element.text or "")
        elif element.tag == _W_TAB:
            parts.append("\t")
        elif element.tag == _W_BR:
            parts.append("\n")
    return "".join(parts)


def _item_text(item: Any) -> str:
    """段落取递归文本；表格按行拼接单元格内各段落的递归文本。"""
    if isinstance(item, Paragraph):
        return _paragraph_text(item)
    if isinstance(item, Table):
        rows = []
        seen_cells: set[Any] = set()
        for row in item.rows:
            cells = []
            for cell in row.cells:
                # 合并单元格会重复返回同一个 w:tc；持有元素本身去重（不能用 id，
                # 代理对象被回收后地址会复用）。
                if cell._tc in seen_cells:
                    continue
                seen_cells.add(cell._tc)
                cells.append("\n".join(_paragraph_text(p) for p in cell.paragraphs))
            rows.append("\t".join(cells))
        return "\n".join(rows)
    return ""


def _style_chain(style: Any) -> Iterator[Any]:
    """沿 ``base_style`` 回溯；``basedOn`` 成环时安全停止。

    直接持有 ``style.element`` 去重：python-docx 每次跳转都可能新建代理，
    只存 ``id`` 会在代理回收后把合法链误判成环。
    """
    seen: set[Any] = set()
    while style is not None:
        element = style.element
        if element in seen:
            return
        seen.add(element)
        yield style
        style = style.base_style


def _iter_runs(paragraph: Paragraph) -> Iterator[Run]:
    """段落内全部 run，含超链接、``w:ins`` 等包裹层里的 run。"""
    for element in paragraph._p.iter(_W_R):
        yield Run(element, paragraph)


def _run_bold(run: Run) -> bool | None:
    """run 的有效加粗：直排 → 字符样式链；都未声明时返回 None。"""
    if run.bold is not None:
        return bool(run.bold)
    if run.style is not None:
        for style in _style_chain(run.style):
            if style.font.bold is not None:
                return bool(style.font.bold)
    return None


def _run_font_size(run: Run) -> float | None:
    """run 的有效字号（pt）：直排 → 字符样式链。"""
    if run.font.size is not None:
        return run.font.size.pt
    if run.style is not None:
        for style in _style_chain(run.style):
            if style.font.size is not None:
                return style.font.size.pt
    return None


def _paragraph_is_bold(paragraph: Paragraph) -> bool:
    """段落是否加粗：任一非空 run 有效加粗，或段落样式链声明加粗。"""
    for run in _iter_runs(paragraph):
        if run.text.strip() and _run_bold(run):
            return True
    for style in _style_chain(paragraph.style):
        if style.font.bold:
            return True
    return False


def _paragraph_font_size(paragraph: Paragraph) -> float | None:
    """段落主体字号（pt）：按非空 run 文本量取众数，其次段落样式链。"""
    weights: dict[float, int] = {}
    for run in _iter_runs(paragraph):
        text = run.text.strip()
        if not text:
            continue
        size = _run_font_size(run)
        if size is not None:
            weights[size] = weights.get(size, 0) + len(text)
    if weights:
        return max(weights, key=lambda size: (weights[size], size))
    for style in _style_chain(paragraph.style):
        if style.font.size is not None:
            return style.font.size.pt
    return None


def _outline_value(pPr: Any) -> int | None:
    """从 ``w:pPr`` 读 ``w:outlineLvl``（0 表示一级）；没有/非法返回 None。"""
    if pPr is None:
        return None
    element = pPr.find(qn("w:outlineLvl"))
    if element is None:
        return None
    try:
        return int(element.get(qn("w:val")))
    except (TypeError, ValueError):
        return None


_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*([1-9])\s*$")
_EXPLICIT_NUMBER_RE = re.compile(r"^\s*\d")


def _match_chapter(text: str) -> str | None:
    for canonical, pattern in _CHAPTER_PATTERNS:
        if pattern.match(text):
            return canonical
    return None


def _match_chapter_bare(text: str) -> str | None:
    """编号可省略的章节名匹配（自动编号标题的文本里没有编号）。"""
    for canonical, pattern in _BARE_CHAPTER_PATTERNS:
        if pattern.match(text):
            return canonical
    return None


def _heading_level(paragraph: Paragraph) -> int | None:
    """段落标题级别（1 起）：大纲级别优先，其次 Heading/标题样式；正文为 None。

    只走一遍样式链：每次 ``style.base_style`` 在 python-docx 里都是一次
    全样式表查找，分开查大纲级别和 Heading 名会让开销翻倍。
    """
    outline = _outline_value(paragraph._p.pPr)
    style_level: int | None = None
    for style in _style_chain(paragraph.style):
        if outline is None:
            outline = _outline_value(style.element.find(qn("w:pPr")))
        if style_level is None:
            match = _HEADING_STYLE_RE.match((style.name or "").strip().lower())
            if match:
                style_level = int(match.group(1))
        if outline is not None and style_level is not None:
            break
    if outline is not None and outline < 9:
        return outline + 1
    return style_level


def _is_fallback_heading(paragraph: Paragraph, canonical: str) -> bool:
    """格式兜底：固定标题文字 + 加粗 + 字号匹配。"""
    if not _paragraph_is_bold(paragraph):
        return False
    size = _paragraph_font_size(paragraph)
    if size is None:
        return False
    allowed = _FALLBACK_SIZES.get(canonical, _DEFAULT_FALLBACK_SIZES)
    return any(abs(size - expected) < 0.1 for expected in allowed)


def _is_numbered_heading(paragraph: Paragraph, text: str) -> bool:
    """形如 “2.1 数据结构定义” 的加粗小节标题。"""
    return bool(_NUMBERED_HEADING_RE.match(text)) and _paragraph_is_bold(paragraph)


def _styles_element(paragraph: Paragraph) -> Any:
    """取文档样式表元素；页脚段落也能访问（StoryPart 的 _document_part）。"""
    document_part = getattr(paragraph.part, "_document_part", None)
    if document_part is None:
        return None
    try:
        return document_part.styles.element
    except AttributeError:
        return None


def _jc_value(pPr: Any) -> str | None:
    """从 ``w:pPr`` 读原始 ``w:jc/@w:val``。"""
    if pPr is None:
        return None
    jc = pPr.find(qn("w:jc"))
    if jc is None:
        return None
    return jc.get(qn("w:val"))


def _normalize_jc(value: str | None) -> str | None:
    """把 OOXML 的 start/end 归一为 left/right。"""
    if value is None:
        return None
    lower = value.lower()
    return {"start": "left", "end": "right"}.get(lower, lower)


def _doc_defaults_line_spacing(paragraph: Paragraph) -> float | None:
    """``w:docDefaults/w:pPrDefault`` 里的行距倍数；固定值返回 None。"""
    styles_element = _styles_element(paragraph)
    if styles_element is None:
        return None
    pPr = styles_element.find(
        f"{qn('w:docDefaults')}/{qn('w:pPrDefault')}/{qn('w:pPr')}"
    )
    if pPr is None:
        return None
    spacing = pPr.find(qn("w:spacing"))
    if spacing is None:
        return None
    if spacing.get(qn("w:lineRule")) not in (None, "auto"):
        return None
    line = spacing.get(qn("w:line"))
    if line is None:
        return None
    try:
        return int(line) / 240.0
    except ValueError:
        return None


def _effective_line_spacing(paragraph: Paragraph) -> float | None:
    """段落有效行距倍数；固定值/最小值返回 None。未设置时按文档默认。"""
    spacing = paragraph.paragraph_format.line_spacing
    if spacing is None:
        for style in _style_chain(paragraph.style):
            spacing = style.paragraph_format.line_spacing
            if spacing is not None:
                break
    if spacing is None:
        return _doc_defaults_line_spacing(paragraph)
    if isinstance(spacing, Length):
        return None
    if isinstance(spacing, (int, float)):
        return float(spacing)
    return None


def _load_document(path: str) -> Any:
    """打开 docx，返回 python-docx 的完整结构对象。

    约束：
    - 必须保留段落样式、run 格式、页眉页脚、节等结构，不能只取 ``paragraph.text``。
    - 文件不存在、扩展名不对、不是合法 docx → 直接抛异常，由 ``doc_parsing``
      统一降级进 ``document_no_result``。
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError("文档不存在")
    if file_path.suffix.lower() != ".docx":
        raise ValueError("不是 .docx 文件")
    try:
        size = file_path.stat().st_size
    except OSError as exc:
        raise ValueError("文档文件无法访问") from exc
    if size > _MAX_DOCX_BYTES:
        raise ValueError("报告文件超过 20MB，请压缩图片后重新上传")
    try:
        with zipfile.ZipFile(file_path) as archive:
            uncompressed = 0
            for info in archive.infolist():
                uncompressed += info.file_size
                if (
                    info.filename.lower().endswith((".xml", ".rels"))
                    and info.file_size > _MAX_XML_PART_BYTES
                ):
                    raise ValueError(
                        "报告文件解压后单个 XML 部件过大，请压缩图片后重新上传"
                    )
                if (
                    info.compress_size > 0
                    and info.file_size > info.compress_size * _MAX_COMPRESSION_RATIO
                ):
                    raise ValueError("报告文件压缩比异常，请重新导出后上传")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("不是合法的 .docx 文件") from exc
    if uncompressed > _MAX_DOCX_UNCOMPRESSED_BYTES:
        raise ValueError("报告文件解压后超过 200MB，请压缩后重新上传")
    try:
        return DocxDocument(str(file_path))
    except Exception as exc:
        raise ValueError("不是合法的 .docx 文件") from exc


def _locate_chapters(document: Any) -> list[ChapterBlock]:
    """按固定章节切块，保持文档顺序。

    定位规则：
    1. 优先：Heading 1/2 样式或一级/二级大纲级别（``outlineLvl``）。
       只有一级标题允许省略编号（Word 自动编号不写进文本）；二级标题必须
       自带编号，避免章内名为“总结”“附录”的小节被当成章节；
    2. 兜底：固定标题文字 + 加粗 + 字号（一级四号 ``w:sz=28``，
       二级小四 ``w:sz=24``），只对完全没有标题样式/级别的段落生效；
    3. 兜底命中时置 ``via_fallback=True``，仅作内部标记，不记错误。

    任务书确认一份报告依次写三个专题，同名章节可能多次出现：每次都要保留。
    """
    items = list(_iter_body_items(document))
    located: list[tuple[int, str, bool]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Paragraph):
            continue
        text = _paragraph_text(item).strip()
        if not text:
            continue
        canonical = _match_chapter(text)
        if canonical is None:
            # 文本不像章节名就先不解析样式（样式链查找很贵）；只有裸名命中
            # 且确实是一级标题时才认。
            canonical = _match_chapter_bare(text)
            if canonical is None or _heading_level(item) != 1:
                continue
            located.append((index, canonical, False))
            continue
        level = _heading_level(item)
        if level == 2 and not _EXPLICIT_NUMBER_RE.match(text):
            continue
        if level in (1, 2):
            located.append((index, canonical, False))
        elif level is None and _is_fallback_heading(item, canonical):
            located.append((index, canonical, True))

    blocks: list[ChapterBlock] = []
    for position, (start, canonical, via_fallback) in enumerate(located):
        if position + 1 < len(located):
            end = located[position + 1][0] - 1
        else:
            end = len(items) - 1
        lines: list[tuple[int, str]] = []
        for index in range(start, end + 1):
            text = _item_text(items[index]).strip()
            if text:
                lines.append((index, text))
        blocks.append(
            ChapterBlock(
                title=canonical,
                text="\n".join(text for _, text in lines),
                start_index=start,
                end_index=end,
                via_fallback=via_fallback,
                lines=lines,
            )
        )
    return blocks


def _extract_content(blocks: list[ChapterBlock]) -> dict[str, str]:
    """生成 ``contents``：章节名 → 该章文本（str），按文档顺序。

    代码标记行与模板占位行静默剔除，代码内容本身保留。同名章节（三个专题）
    按顺序用 ``\n`` 续接到同一 key，不丢文本。

    六个必需章节里，**没定位到**或**定位到但除标题外没有正文**的，统一补一条
    ``f"chapter_none_{章节名}": "none"``，让下游按章节名取值时永远拿得到键。
    """
    contents: dict[str, str] = {}
    for block in blocks:
        lines = block.lines or [(block.start_index, block.text)]
        kept: list[str] = []
        for _index, text in lines:
            cleaned = _strip_noise_lines(text)
            if cleaned.strip():
                kept.append(cleaned)
        body = [text for text in kept[1:] if text.strip()]  # 首行是章节标题
        # 只有标题、又没有正文 → 视作“没有内容”
        if not body:
            continue
        text = "\n".join(kept).strip()
        if not text:
            continue
        # 同章节名重复出现（异常情况）时按顺序续接，不丢文本
        if block.title in contents:
            contents[block.title] += "\n" + text
        else:
            contents[block.title] = text
    for required in REQUIRED_CHAPTERS:
        if required not in contents:
            contents[f"chapter_none_{required}"] = "none"
    return contents


def _match_begin_marker(text: str) -> str | None:
    """识别 BEGIN 哨兵；返回文件名（模板写法没有文件名，返回空串）。"""
    if _COMMENT_BEGIN_RE.match(text):
        return ""
    match = _CODE_BEGIN_RE.match(text)
    if match:
        return match.group(1).strip()
    return None


def _is_end_marker(text: str) -> bool:
    return bool(_COMMENT_END_RE.match(text) or _CODE_END_RE.match(text))


def _full_text_line(raw_line: str) -> str | None:
    """过滤空行、代码标记行、占位行；保留原始行（含代码缩进）。"""
    text = raw_line.strip()
    if not text or text == CODE_PLACEHOLDER:
        return None
    marker_text = text.translate(_MARKER_TRANSLATION)
    if _match_begin_marker(marker_text) is not None or _is_end_marker(marker_text):
        return None
    return raw_line


def _is_noise_text(text: str) -> bool:
    """整段文本是否只有代码标记行/模板占位行。"""
    stripped = text.strip()
    if not stripped:
        return False
    marker_text = stripped.translate(_MARKER_TRANSLATION)
    return (
        marker_text == CODE_PLACEHOLDER
        or _match_begin_marker(marker_text) is not None
        or _is_end_marker(marker_text)
    )


def _strip_noise_lines(text: str) -> str:
    """去掉代码标记行/占位行与空行，其余行原样保留。"""
    return "\n".join(
        raw for raw in text.splitlines() if _full_text_line(raw) is not None
    )


def _table_full_text_lines(table: Table) -> list[str]:
    """表格按行输出：单元格以制表符分隔，单元格内段落以换行分隔。"""
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        seen_cells: set[Any] = set()
        for cell in row.cells:
            if cell._tc in seen_cells:
                continue
            seen_cells.add(cell._tc)
            cell_lines: list[str] = []
            for paragraph in cell.paragraphs:
                for raw_line in _paragraph_text(paragraph).splitlines():
                    line = _full_text_line(raw_line)
                    if line is not None:
                        cell_lines.append(line)
            cells.append("\n".join(cell_lines))
        row_text = "\t".join(cells)
        if row_text.strip():
            rows.append(row_text)
    return rows


def _extract_full_text(document: Any) -> str:
    """按文档顺序拼接正文全部文本，供下游大模型使用。

    段落与表格都算；表格按行保留（单元格以制表符分隔）。只过滤空行、代码
    哨兵行与模板占位行；代码片段本身与行首缩进保留。
    """
    lines: list[str] = []
    for item in _iter_body_items(document):
        if isinstance(item, Paragraph):
            for raw_line in _paragraph_text(item).splitlines():
                line = _full_text_line(raw_line)
                if line is not None:
                    lines.append(line)
        else:
            lines.extend(_table_full_text_lines(item))
    return "\n".join(lines)


def _check_line_spacing(document: Any) -> list[str]:
    """检查正文非空段落的行距是否为 1.25 倍（``w:line=300`` + ``auto``）。

    范围从首个「文本命中章节名」的段落一直到文末；一个标题都识别不出时跳过
    检查（缺失由 ``chapter_missing`` 体现，不再回退整篇）。章节标题、任意级别
    标题样式、编号小节标题、代码标记行与占位行、表格、页眉页脚跳过。
    消息按“汇总一条 + 首个位置”粒度，位置同时给正文段落序号与正文条目序号。
    段落文本与标题级别只算一次，两个循环共用。
    """
    items = list(_iter_body_items(document))
    texts: dict[int, str] = {}
    levels: dict[int, int | None] = {}
    title_indices: set[int] = set()
    for index, item in enumerate(items):
        if not isinstance(item, Paragraph):
            continue
        text = _paragraph_text(item).strip()
        if not text:
            continue
        texts[index] = text
        if _match_chapter(text) is not None:
            title_indices.add(index)
        elif _match_chapter_bare(text) is not None:
            level = levels[index] = _heading_level(item)
            if level in (1, 2):
                title_indices.add(index)
    if not title_indices:
        return []
    scope_start, scope_end = min(title_indices), len(items) - 1

    bad: list[int] = []
    for index, item in enumerate(items):
        if not isinstance(item, Paragraph):
            continue
        if not (scope_start <= index <= scope_end):
            continue
        text = texts.get(index)
        if not text:
            continue
        if index in title_indices or _is_noise_text(text):
            continue
        if index in levels:
            level = levels[index]
        else:
            level = levels[index] = _heading_level(item)
        if level is not None or _is_numbered_heading(item, text):
            continue
        spacing = _effective_line_spacing(item)
        if spacing is None or abs(spacing - 1.25) > 0.01:
            bad.append(index)

    if not bad:
        return []
    first = bad[0]
    paragraph_no = sum(
        1
        for index, item in enumerate(items)
        if isinstance(item, Paragraph) and index <= first
    )
    return [
        f"共 {len(bad)} 段行距不是 1.25 倍"
        f"（首个为正文第 {paragraph_no} 段，即第 {first + 1} 个内容块）"
    ]


_PAGE_INSTR_RE = re.compile(r"\bPAGE\b", re.IGNORECASE)
_EXPECTED_PAGE_FONT = "times new roman"
_EXPECTED_PAGE_SIZE_PT = 9.0  # 小五

_JC_LABELS: dict[str, str] = {
    "left": "左对齐",
    "center": "居中",
    "right": "靠右",
    "both": "两端对齐",
    "distribute": "分散对齐",
    "start": "左对齐",
    "end": "右对齐",
}


def _doc_defaults_rpr(paragraph: Paragraph) -> Any:
    """``w:docDefaults/w:rPrDefault/w:rPr``；取不到时返回 None。"""
    styles_element = _styles_element(paragraph)
    if styles_element is None:
        return None
    return styles_element.find(
        f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}"
    )


def _effective_font_name(run: Run | None, paragraph: Paragraph) -> str | None:
    """有效西文字体：run 直排 → 字符样式链 → 段落样式链 → docDefaults。"""
    if run is not None:
        if run.font.name:
            return run.font.name
        if run.style is not None:
            for style in _style_chain(run.style):
                if style.font.name:
                    return style.font.name
    for style in _style_chain(paragraph.style):
        if style.font.name:
            return style.font.name
    rPr = _doc_defaults_rpr(paragraph)
    if rPr is not None:
        fonts = rPr.find(qn("w:rFonts"))
        if fonts is not None:
            return fonts.get(qn("w:ascii")) or fonts.get(qn("w:hAnsi"))
    return None


def _effective_font_size_pt(run: Run | None, paragraph: Paragraph) -> float | None:
    """有效字号（pt）：run 直排 → 字符样式链 → 段落样式链 → docDefaults。"""
    size = _run_font_size(run) if run is not None else None
    if size is not None:
        return size
    for style in _style_chain(paragraph.style):
        if style.font.size is not None:
            return style.font.size.pt
    rPr = _doc_defaults_rpr(paragraph)
    if rPr is not None:
        sz = rPr.find(qn("w:sz"))
        if sz is not None and sz.get(qn("w:val")):
            try:
                return int(sz.get(qn("w:val"))) / 2.0
            except ValueError:
                return None
    return None


def _effective_alignment(paragraph: Paragraph) -> str | None:
    """有效对齐（小写 jc 值）：段落直接设置 → 段落样式链 → docDefaults。

    直接读 ``w:jc/@w:val``，避免 python-docx 对 start/end 抛 ValueError；
    start/end 归一为 left/right。
    """
    value = _jc_value(paragraph._p.pPr)
    if value is None:
        for style in _style_chain(paragraph.style):
            value = _jc_value(style.element.find(qn("w:pPr")))
            if value is not None:
                break
    if value is None:
        styles_element = _styles_element(paragraph)
        if styles_element is not None:
            pPr = styles_element.find(
                f"{qn('w:docDefaults')}/{qn('w:pPrDefault')}/{qn('w:pPr')}"
            )
            value = _jc_value(pPr)
    return _normalize_jc(value)


def _jc_label(value: str | None) -> str:
    if not value:
        return "未设置"
    return _JC_LABELS.get(value.lower(), value)


def _page_field_state(paragraph: Paragraph) -> tuple[bool, list[Run], list[Run]]:
    """返回 (是否含 PAGE 域, PAGE 结果 run, PAGE 域自身 run)。

    复杂域用栈跟踪嵌套；``instrText`` 可被拆成多段，累积到 ``separate`` 再判定。
    fldSimple 的 run 同时算结果 run 与域 run。
    """
    has_page = False
    result_runs: list[Run] = []
    code_runs: list[Run] = []

    for simple in paragraph._p.iter(qn("w:fldSimple")):
        if _PAGE_INSTR_RE.search(simple.get(qn("w:instr")) or ""):
            has_page = True
            for element in simple.iter(qn("w:r")):
                run = Run(element, paragraph)
                code_runs.append(run)
                result_runs.append(run)

    fields: list[dict[str, Any]] = []
    for run in _iter_runs(paragraph):
        touched = False
        for child in run._r.iterchildren():
            tag = child.tag
            if tag == qn("w:fldChar"):
                touched = True
                fld_type = child.get(qn("w:fldCharType"))
                if fld_type == "begin":
                    fields.append(
                        {"instr": "", "is_page": False, "phase": "instr", "runs": [run]}
                    )
                elif fields:
                    field = fields[-1]
                    if run not in field["runs"]:
                        field["runs"].append(run)
                    if fld_type == "separate":
                        is_page = _PAGE_INSTR_RE.search(field["instr"]) is not None
                        field["is_page"] = is_page
                        field["phase"] = "result" if is_page else "skip"
                        has_page = has_page or is_page
                    elif fld_type == "end":
                        fields.pop()
                        if not field["is_page"] and _PAGE_INSTR_RE.search(field["instr"]):
                            field["is_page"] = True
                            has_page = True
                        if field["is_page"]:
                            code_runs.extend(field["runs"])
            elif tag == qn("w:instrText"):
                touched = True
                if fields:
                    field = fields[-1]
                    if run not in field["runs"]:
                        field["runs"].append(run)
                    if field["phase"] == "instr":
                        field["instr"] += child.text or ""
            elif tag in (_W_T, _W_TAB, _W_BR):
                touched = True
                if fields:
                    field = fields[-1]
                    if run not in field["runs"]:
                        field["runs"].append(run)
                    if field["phase"] == "result" and field["is_page"]:
                        if run not in result_runs:
                            result_runs.append(run)
        if fields and not touched:
            field = fields[-1]
            if run not in field["runs"]:
                field["runs"].append(run)
            if field["phase"] == "result" and field["is_page"]:
                if run not in result_runs:
                    result_runs.append(run)

    for field in fields:  # 未闭合域
        if _PAGE_INSTR_RE.search(field["instr"]):
            field["is_page"] = True
            has_page = True
        if field["is_page"]:
            code_runs.extend(field["runs"])

    return has_page, result_runs, code_runs


def _paragraph_has_page_field(paragraph: Paragraph) -> bool:
    """段落里是否含 PAGE 域（``NUMPAGES`` / ``PAGEREF`` 不算）。"""
    return _page_field_state(paragraph)[0]


def _page_field_run(paragraph: Paragraph) -> Run | None:
    """承载页码显示的 run：结果 run 优先，其次 PAGE 域自身的域代码 run。

    Word 常把字体/字号只写在显示结果的 run 上；结果 run 即使为空也可能带
    rPr（域未刷新），同样优先于域代码 run。真实样本里也有结果为空、格式挂
    在 instrText run 上的情况，故域代码 run 仅作回退。
    """
    _, result_runs, code_runs = _page_field_state(paragraph)
    for run in result_runs:
        if run.text.strip():
            return run
    for run in result_runs:
        if run._r.find(qn("w:rPr")) is not None:
            return run
    for run in code_runs:
        if run._r.find(qn("w:instrText")) is not None:
            return run
    for run in code_runs:
        if run._r.find(qn("w:fldChar")) is not None:
            return run
    return result_runs[0] if result_runs else (code_runs[0] if code_runs else None)


_FOOTER_ATTRS: dict[str, str] = {
    "default": "footer",
    "first_page": "first_page_footer",
    "even_page": "even_page_footer",
}
_FOOTER_LABELS: dict[str, str] = {
    "default": "默认页脚",
    "first_page": "首页页脚",
    "even_page": "偶数页页脚",
}


def _even_and_odd_headers(document: Any) -> bool:
    """文档是否启用奇偶页不同页脚；settings 异常按未启用处理。"""
    try:
        return bool(document.settings.odd_and_even_pages_header_footer)
    except Exception:
        return False


def _different_first_page_header_footer(section: Any) -> bool:
    """首页页脚开关；非法 titlePg 按关闭处理。"""
    try:
        return bool(section.different_first_page_header_footer)
    except Exception:
        return False


def _section_footers(document: Any, index: int) -> list[str]:
    """本节可能生效的页脚类型：default / first_page / even_page。"""
    section = document.sections[index]
    kinds = ["default"]
    if _different_first_page_header_footer(section):
        kinds.append("first_page")
    if _even_and_odd_headers(document):
        kinds.append("even_page")
    return kinds


def _effective_footer(document: Any, index: int, kind: str) -> Any:
    """沿“链接到上一节”回溯，返回该类型实际生效的页脚；全无定义时返回 None。"""
    attr = _FOOTER_ATTRS[kind]
    for position in range(index, -1, -1):
        footer = getattr(document.sections[position], attr)
        if not footer.is_linked_to_previous:
            return footer
    return None


def _footer_key(footer: Any) -> str:
    """同一页脚定义只校验一次；partname 在同一包内唯一。"""
    try:
        return str(footer.part.partname)
    except (AttributeError, KeyError):
        return str(id(footer._element))


def _check_page_number(document: Any) -> list[str]:
    """页码校验：页脚要有 PAGE 域，且 Times New Roman / 小五（9pt）/ 靠右。

    只校验实际生效的页脚（default；首页不同时含 first_page；奇偶页不同时含
    even_page）。同一页脚定义只报一次（取首个节号）；无页脚的前置节不单独报
    “没有页码”，全文没有任何页脚时记一条。
    """
    messages: list[str] = []
    seen_footers: set[str] = set()
    has_page_number = False
    has_footer = False

    for index in range(len(document.sections)):
        section_no = index + 1
        for kind in _section_footers(document, index):
            footer = _effective_footer(document, index, kind)
            if footer is None:
                continue
            has_footer = True
            key = _footer_key(footer)
            if key in seen_footers:
                continue
            seen_footers.add(key)

            label = _FOOTER_LABELS[kind]
            field_paragraphs: list[Paragraph] = []
            for element in footer._element.iter(qn("w:p")):
                paragraph = Paragraph(element, footer)
                if _paragraph_has_page_field(paragraph):
                    field_paragraphs.append(paragraph)
            if not field_paragraphs:
                messages.append(f"第 {section_no} 节{label}：没有页码")
                continue

            has_page_number = True
            font_message: str | None = None
            size_message: str | None = None
            align_message: str | None = None
            parse_error = False
            for paragraph in field_paragraphs:
                try:
                    run = _page_field_run(paragraph)

                    if font_message is None:
                        font = _effective_font_name(run, paragraph)
                        if font is None or font.strip().lower() != _EXPECTED_PAGE_FONT:
                            font_message = (
                                f"第 {section_no} 节{label}：页码字体不是 Times New Roman"
                                f"（实际 {font or '未设置'}）"
                            )

                    if size_message is None:
                        size = _effective_font_size_pt(run, paragraph)
                        if size is None or abs(size - _EXPECTED_PAGE_SIZE_PT) > 0.01:
                            actual = "未设置" if size is None else f"{size:g} 磅"
                            size_message = (
                                f"第 {section_no} 节{label}：页码字号不是小五 9 磅"
                                f"（实际 {actual}）"
                            )

                    if align_message is None:
                        align = _effective_alignment(paragraph)
                        if (align or "").lower() != "right":
                            align_message = (
                                f"第 {section_no} 节{label}：页码没有靠右"
                                f"（实际 {_jc_label(align)}）"
                            )
                except Exception:
                    parse_error = True
                    continue

                if font_message and size_message and align_message:
                    break

            for message in (font_message, size_message, align_message):
                if message is not None:
                    messages.append(message)
            if parse_error:
                messages.append(f"第 {section_no} 节{label}：页码格式无法解析")

    if not has_page_number and not has_footer:
        messages.append("页脚：没有页码")
    return messages


def _resolve_doc_path(doc_id: int) -> str:
    """取文档记录里的路径。

    内部自建 ``SessionLocal`` 并负责关闭；查不到时抛 ``ValueError``，
    由 ``doc_parsing`` 统一降级。
    """
    db = SessionLocal()
    try:
        document = marking_service.get_document(db, doc_id)
        return str(document.word_doc)
    finally:
        db.close()

def _missing_contents() -> dict[str, str]:
    """六个必需章节都标成缺失（加载失败等早期返回用）。"""
    return {f"chapter_none_{required}": "none" for required in REQUIRED_CHAPTERS}


def _record_failure(no_result: dict, stage: str, exc: Exception) -> None:
    """把某个检查阶段的异常记进 ``document_no_result``，不中断其余阶段。"""
    no_result["count"] += 1
    no_result["messages"].append(f"{stage}失败：{exc}")


def _answer(result: dict, full_text: str) -> dict:
    """模块 2 的最终返回：全文与大模型材料分开。"""
    return {"full_text": full_text, "word_parsing_return": result}


def doc_parsing(doc_id: int, code_id: int) -> dict:
    """模块 2 的对外入口。

    返回结构::

        {
            "full_text": str,          # 正文全部文本；加载失败为 ""
            "word_parsing_return": {
                RuleTypeEnum.FORMAT_ERROR: {
                    "count": int,                        # = 有错误的子项个数（种类）
                    DocFormatCheck.LINE_SPACING: {"count": int, "messages": list[str]},
                    DocFormatCheck.PAGE_NUMBER_FORMAT: {"count": int, "messages": list[str]},
                },
                RuleTypeEnum.CHAPTER_MISSING: {"count": int, "messages": list[str]},
                "contents": {                            # 章节名 → 文本（str）
                    "5 总结": "...",
                    "chapter_none_附录": "none",          # 缺失或只有标题、没有正文
                },
                "document_no_result": {"count": int, "messages": list[str]},
            },
        }

    契约：
    - 顶层只有 ``full_text`` 与 ``word_parsing_return`` 两个键；``full_text`` 恒在。
    - 规则项平铺在 ``word_parsing_return`` 里，键直接用枚举成员；枚举继承 ``str``，
      JSON 序列化后就是 ``format_error`` 等小写字符串，按枚举或字符串查找均可。
    - 叶子规则项的 ``count`` 恒等于 ``len(messages)``（该类错误的出现次数）；
      聚合项 ``format_error.count`` 是有错误的子项个数（错误种类），不是消息总数。
      ``chapter_missing.count`` 是缺失章节数（每章一种）。``document_no_result`` 是
      基础设施失败的消息条数，不属于学生错误。
    - ``contents`` 是 ``dict[str, str]``（章节名 → 该章文本，段间 ``\n``）；六个必需
      章节键总在：没定位到、或定位到但除标题外没有正文的，补
      ``"chapter_none_章节名": "none"``。同名章节重复出现时按顺序用 ``\n`` 续接。
      代码标记行与模板占位行静默剔除，代码内容本身保留。
    - ``full_text``：正文全部文本（段落与表格按文档顺序，表格保留行结构），
      保留代码内容与行首缩进，只过滤空行、代码标记行与模板占位行；加载失败时为 ``""``。
    - **任何异常都不外抛**：加载/阶段失败 → ``document_no_result``；
      学生问题 → 对应规则项的 ``count``。
    - 加载失败时 ``contents`` 只剩六个 ``chapter_none_*``、``full_text`` 为 ``""``、
      各规则项 count 为 0、``document_no_result.count=1``。
    - 不做代码校验：``code_id`` 仅保留形参兼容调用方，不读取 Code 记录，也不比对源码；
      ``report_code_match`` 规则项不再产出。
    - 不做文件名校验：输出不含 ``DocFormatCheck.FILE_NAMING`` 字段
      （枚举成员保留给评分/提示词配置沿用）。
    - 各检查阶段独立降级：某阶段异常只往 ``document_no_result`` 记一条带阶段名的消息，
      其余阶段的结果照常返回。页码校验真跑（页脚 PAGE 域 + Times New Roman + 小五 9 磅 + 靠右），
      同一有效页脚最多三条消息，全文没有页脚记一条。
    """
    result: dict = {
        RuleTypeEnum.FORMAT_ERROR: {
            "count": 0,
            **{
                check: {"count": 0, "messages": []}
                for check in DocFormatCheck
                if check is not DocFormatCheck.FILE_NAMING
            },
        },
        RuleTypeEnum.CHAPTER_MISSING: {"count": 0, "messages": []},
        "contents": {},
        "document_no_result": {"count": 0, "messages": []},
    }
    full_text = ""
    contents = result["contents"]
    format_error = result[RuleTypeEnum.FORMAT_ERROR]
    no_result = result["document_no_result"]

    try:
        doc_path = _resolve_doc_path(doc_id)
    except Exception as exc:
        no_result["count"] = 1
        no_result["messages"].append(f"读取文档记录失败：{exc}")
        contents.update(_missing_contents())
        return _answer(result, "")

    try:
        document = _load_document(doc_path)
    except Exception as exc:
        no_result["count"] = 1
        no_result["messages"].append(f"加载 Word 文档失败：{exc}")
        contents.update(_missing_contents())
        return _answer(result, "")

    blocks: list[ChapterBlock] = []
    blocks_ok = True
    try:
        blocks = _locate_chapters(document)
    except Exception as exc:
        blocks_ok = False
        _record_failure(no_result, "章节定位", exc)

    try:
        contents.update(_extract_content(blocks))
    except Exception as exc:
        _record_failure(no_result, "内容抽取", exc)
        contents.update(_missing_contents())

    try:
        full_text = _extract_full_text(document)
    except Exception as exc:
        _record_failure(no_result, "全文抽取", exc)

    if blocks_ok:
        present = {block.title for block in blocks}
        missing = [required for required in REQUIRED_CHAPTERS if required not in present]
        result[RuleTypeEnum.CHAPTER_MISSING] = {
            "count": len(missing),
            "messages": [f"缺少章节：{required}" for required in missing],
        }

    try:
        line_spacing = _check_line_spacing(document)
        format_error[DocFormatCheck.LINE_SPACING] = {
            "count": len(line_spacing),
            "messages": line_spacing,
        }
    except Exception as exc:
        _record_failure(no_result, "行距校验", exc)

    try:
        page_number = _check_page_number(document)
        format_error[DocFormatCheck.PAGE_NUMBER_FORMAT] = {
            "count": len(page_number),
            "messages": page_number,
        }
    except Exception as exc:
        _record_failure(no_result, "页码校验", exc)

    format_error["count"] = sum(
        1
        for check in DocFormatCheck
        if check is not DocFormatCheck.FILE_NAMING
        and format_error[check]["count"] > 0
    )
    return _answer(result, full_text)


__all__ = ["doc_parsing"]
