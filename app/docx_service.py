from __future__ import annotations

import io
from typing import Optional

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from app.models import PubMedArticle
from app.summarizer_service import ArticleSummary
from app.timezone_utils import now_local


def _set_run_font(
    run,
    font_name: str = "微软雅黑",
    size_pt: float = 10.5,
    bold: bool = False,
    italic: bool = False,
    color_rgb: Optional[tuple[int, int, int]] = None,
) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    if color_rgb:
        run.font.color.rgb = RGBColor(*color_rgb)
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)


def _shade_element(el, fill_hex: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    el.get_or_add_pPr() if el.tag.endswith("p") else el.get_or_add_tcPr()
    target = el.pPr if el.tag.endswith("p") else el.tcPr
    target.append(shd)


def _add_hyperlink(paragraph, text: str, url: str) -> None:
    part = paragraph.part
    r_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    new_run = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    rstyle = OxmlElement("w:rStyle")
    rstyle.set(qn("w:val"), "Hyperlink")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), "1D4ED8")
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "19")
    rpr.extend([rstyle, color, u, sz])
    new_run.append(rpr)

    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def build_summary_docx(
    subject: str,
    effective_query: str,
    articles: list[PubMedArticle],
    summaries: dict[str, ArticleSummary],
    custom_note: str = "",
) -> tuple[str, bytes]:
    """Build an A4 Chinese-summarized Word (.docx) report and return (filename, bytes)."""
    now = now_local()
    filename = f"PubMed文献中文总结_{now.strftime('%Y%m%d_%H%M')}.docx"

    doc = Document()
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.0)
        section.right_margin = Cm(2.0)

    # Document Title
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    title_p.paragraph_format.space_after = Pt(4)
    r_title = title_p.add_run(subject or "PubMed 文献中文总结报告")
    _set_run_font(r_title, size_pt=17, bold=True, color_rgb=(29, 78, 216))

    # Meta info block
    meta_p = doc.add_paragraph()
    meta_p.paragraph_format.space_after = Pt(10)
    _shade_element(meta_p._p, "F8FAFC")
    r_meta = meta_p.add_run(
        f"PubMed 检索式：{effective_query}\n"
        f"本期收录文献：{len(articles)} 篇    |    生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')}"
    )
    _set_run_font(r_meta, size_pt=9.5, color_rgb=(71, 85, 105))

    if custom_note.strip():
        note_p = doc.add_paragraph()
        note_p.paragraph_format.space_after = Pt(10)
        _shade_element(note_p._p, "EEF2FF")
        r_nl = note_p.add_run("订阅备注：")
        _set_run_font(r_nl, size_pt=10, bold=True, color_rgb=(55, 48, 163))
        r_nv = note_p.add_run(custom_note.strip())
        _set_run_font(r_nv, size_pt=10, color_rgb=(30, 41, 59))

    # Overview Table
    if articles:
        h_tbl = doc.add_paragraph()
        h_tbl.paragraph_format.space_before = Pt(4)
        h_tbl.paragraph_format.space_after = Pt(6)
        _set_run_font(h_tbl.add_run("一、文献速览目录"), size_pt=13, bold=True, color_rgb=(15, 23, 42))

        table = doc.add_table(rows=1, cols=4)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"
        headers = ["序号", "中文标题", "期刊 / 发表时间", "DOI"]
        col_widths = [Cm(1.3), Cm(8.2), Cm(4.0), Cm(3.5)]
        hdr_cells = table.rows[0].cells
        for i, h_text in enumerate(headers):
            hdr_cells[i].width = col_widths[i]
            _shade_element(hdr_cells[i]._tc, "EFF6FF")
            p = hdr_cells[i].paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            _set_run_font(p.add_run(h_text), size_pt=9.5, bold=True, color_rgb=(30, 64, 175))

        for idx, art in enumerate(articles, start=1):
            sm = summaries.get(art.pmid)
            zh_title = sm.zh_title if sm else art.title
            if_str = f" | IF ≈ {art.impact_factor:.2f}" if art.impact_factor is not None else ""
            rel_str = f" | 相关度 {art.relevance_score}%" if art.relevance_score is not None else ""
            row_cells = table.add_row().cells
            vals = [
                str(idx),
                zh_title,
                f"{art.journal}{if_str}\n{art.pub_date}{rel_str}",
                art.doi or "暂无 DOI",
            ]
            for i, val in enumerate(vals):
                row_cells[i].width = col_widths[i]
                p = row_cells[i].paragraphs[0]
                p.paragraph_format.space_after = Pt(2)
                _set_run_font(p.add_run(val), size_pt=9.0, color_rgb=(51, 65, 85))

    # Detailed Summaries
    h_det = doc.add_paragraph()
    h_det.paragraph_format.space_before = Pt(14)
    h_det.paragraph_format.space_after = Pt(6)
    _set_run_font(h_det.add_run("二、逐篇文献中文总结与原文摘要"), size_pt=13, bold=True, color_rgb=(15, 23, 42))

    for idx, art in enumerate(articles, start=1):
        sm = summaries.get(art.pmid)
        zh_title = sm.zh_title if sm else art.title
        zh_summary = sm.zh_summary if sm else "暂无中文总结。"

        # Chinese Title
        p_zh = doc.add_paragraph()
        p_zh.paragraph_format.space_before = Pt(8)
        p_zh.paragraph_format.space_after = Pt(2)
        _set_run_font(p_zh.add_run(f"{idx}. {zh_title}"), size_pt=12, bold=True, color_rgb=(15, 23, 42))

        # English Title
        p_en = doc.add_paragraph()
        p_en.paragraph_format.space_after = Pt(3)
        _set_run_font(p_en.add_run(f"英文原题：{art.title}"), size_pt=9.5, italic=True, color_rgb=(100, 116, 139))

        # Metadata + Links
        authors_str = ", ".join(art.authors[:6]) + (", et al." if len(art.authors) > 6 else "")
        if not authors_str:
            authors_str = "未知作者"
        p_meta = doc.add_paragraph()
        p_meta.paragraph_format.space_after = Pt(5)
        if_part = f"  |  影响因子：IF ≈ {art.impact_factor:.2f}" if art.impact_factor is not None else ""
        rel_part = f"  |  关键词相关度：{art.relevance_score}%" if art.relevance_score is not None else ""
        _set_run_font(
            p_meta.add_run(f"作者：{authors_str}  |  期刊：{art.journal}{if_part}  |  日期：{art.pub_date}{rel_part}\n"),
            size_pt=9.0,
            color_rgb=(71, 85, 105),
        )
        if art.doi and art.doi_url:
            _set_run_font(p_meta.add_run("DOI："), size_pt=9.0, bold=True, color_rgb=(14, 116, 144))
            _add_hyperlink(p_meta, art.doi, art.doi_url)
            _set_run_font(p_meta.add_run("    "), size_pt=9.0)
        _set_run_font(p_meta.add_run("PubMed："), size_pt=9.0, bold=True, color_rgb=(29, 78, 216))
        _add_hyperlink(p_meta, f"PMID {art.pmid}", art.pubmed_url)

        # Chinese Academic Summary Box
        p_sum_hdr = doc.add_paragraph()
        p_sum_hdr.paragraph_format.space_before = Pt(2)
        p_sum_hdr.paragraph_format.space_after = Pt(2)
        _shade_element(p_sum_hdr._p, "EFF6FF")
        _set_run_font(p_sum_hdr.add_run("中文学术精要"), size_pt=10.5, bold=True, color_rgb=(29, 78, 216))

        sum_lines = [ln.strip() for ln in zh_summary.split("\n") if ln.strip()] or [zh_summary]
        for l_idx, line in enumerate(sum_lines):
            p_line = doc.add_paragraph()
            p_line.paragraph_format.line_spacing = 1.35
            p_line.paragraph_format.space_after = Pt(6 if l_idx == len(sum_lines) - 1 else 2)
            _shade_element(p_line._p, "EFF6FF")
            matched_label = False
            for lbl in ("研究背景与目的：", "研究方法：", "主要结果：", "研究结论："):
                if line.startswith(lbl):
                    _set_run_font(p_line.add_run(lbl), size_pt=10.0, bold=True, color_rgb=(30, 64, 175))
                    _set_run_font(p_line.add_run(line[len(lbl) :]), size_pt=10.0, color_rgb=(15, 23, 42))
                    matched_label = True
                    break
            if not matched_label:
                _set_run_font(p_line.add_run(line), size_pt=10.0, color_rgb=(15, 23, 42))

        # Original Abstract
        p_abs = doc.add_paragraph()
        p_abs.paragraph_format.space_after = Pt(10)
        _shade_element(p_abs._p, "F8FAFC")
        _set_run_font(p_abs.add_run("【英文摘要】\n"), size_pt=9.0, bold=True, color_rgb=(100, 116, 139))
        _set_run_font(p_abs.add_run(art.abstract), size_pt=9.0, color_rgb=(71, 85, 105))

    # Footer note
    p_foot = doc.add_paragraph()
    p_foot.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_foot.paragraph_format.space_before = Pt(12)
    _set_run_font(
        p_foot.add_run("由 PubMedPulse 自动检索并整理生成 · 数据来源：NCBI PubMed E-utilities"),
        size_pt=8.5,
        color_rgb=(148, 163, 184),
    )

    buf = io.BytesIO()
    doc.save(buf)
    return filename, buf.getvalue()
