from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, Optional

import httpx

from app.models import PubMedArticle

SummaryMethod = Literal["llm", "auto_zh", "fallback"]

_SECTION_MAP: list[tuple[tuple[str, ...], str]] = [
    (("OBJECTIVE", "OBJECTIVES", "PURPOSE", "AIM", "AIMS", "BACKGROUND", "INTRODUCTION", "CONTEXT"), "研究背景与目的"),
    (("METHODS", "METHOD", "MATERIALS AND METHODS", "PATIENTS AND METHODS", "DESIGN", "SETTING", "PARTICIPANTS", "INTERVENTION", "INTERVENTIONS"), "研究方法"),
    (("RESULTS", "FINDINGS", "MAIN OUTCOMES", "OUTCOMES", "MEASURES AND MAIN RESULTS"), "主要结果"),
    (("CONCLUSIONS", "CONCLUSION", "INTERPRETATION", "IMPLICATIONS", "CLINICAL RELEVANCE"), "研究结论"),
]


@dataclass
class ArticleSummary:
    pmid: str
    zh_title: str
    zh_summary: str
    method: SummaryMethod


def _clip_at_sentence(text: str, max_chars: int) -> str:
    t = re.sub(r"\s+", " ", (text or "")).strip()
    if len(t) <= max_chars:
        return t
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", t) if s.strip()]
    kept: list[str] = []
    total = 0
    for s in sentences:
        if total + len(s) + (1 if kept else 0) > max_chars:
            break
        kept.append(s)
        total += len(s) + 1
    if kept:
        return " ".join(kept)
    return t[: max_chars - 3].rstrip() + "..."


def extract_structured_sections(abstract: str, max_per_section: int = 580) -> list[tuple[str, str]]:
    """Extract labeled sections from structured PubMed abstracts, or return [('摘要精要', text)]."""
    clean = (abstract or "").strip()
    if not clean or "未提供摘要" in clean:
        return []

    raw_sections: dict[str, str] = {}
    for para in clean.split("\n\n"):
        m = re.match(r"^([A-Z][A-Z /_-]{2,32}):\s*(.+)$", para.strip(), re.DOTALL)
        if m:
            raw_sections[m.group(1).strip().upper()] = m.group(2).strip()

    if raw_sections:
        ordered: list[tuple[str, str]] = []
        used_labels: set[str] = set()
        for aliases, zh_label in _SECTION_MAP:
            merged_parts: list[str] = []
            for alias in aliases:
                if alias in raw_sections:
                    merged_parts.append(raw_sections[alias])
            if merged_parts and zh_label not in used_labels:
                used_labels.add(zh_label)
                ordered.append((zh_label, _clip_at_sentence(" ".join(merged_parts), max_per_section)))
        if ordered:
            return ordered

    # Unstructured abstract: keep up to 1500 chars on clean sentence boundaries
    return [("", _clip_at_sentence(clean, 1500))]


def extract_key_abstract_text(abstract: str, max_chars: int = 1500) -> str:
    """Backward-compatible helper returning combined key abstract text."""
    secs = extract_structured_sections(abstract)
    if not secs:
        return ""
    joined = "\n".join(f"{lbl}：{txt}" if lbl else txt for lbl, txt in secs)
    return joined[:max_chars]


def _polish_academic_zh(text: str) -> str:
    """Convert literal/first-person machine translations into objective Chinese academic prose."""
    t = (text or "").strip()
    if not t:
        return ""

    # Replace stiff first-person literalisms with objective third-person medical-journal phrasing
    replacements = [
        ("在本研究中，我们", "该研究"),
        ("在这项研究中，我们", "该研究"),
        ("在此研究中，我们", "该研究"),
        ("本研究中，我们", "该研究"),
        ("我们评估了", "该研究评估了"),
        ("我们评价了", "该研究评价了"),
        ("我们调查了", "该研究探讨了"),
        ("我们研究了", "该研究探讨了"),
        ("我们分析了", "该研究分析了"),
        ("我们比较了", "该研究比较了"),
        ("我们回顾了", "该研究回顾性分析了"),
        ("我们纳入了", "研究纳入了"),
        ("我们收集了", "研究收集了"),
        ("我们的结果表明", "研究结果显示"),
        ("我们的研究结果表明", "研究结果显示"),
        ("我们的发现表明", "研究结果显示"),
        ("我们的研究", "该研究"),
        ("我们得出结论", "研究者指出"),
        ("我们认为", "研究者认为"),
        ("我们发现", "研究发现"),
        ("客观的：", ""),
        ("客观：", ""),
        ("背景与目的：", ""),
        ("；", "；"),
    ]
    for src, dst in replacements:
        t = t.replace(src, dst)

    # Clean redundant whitespace between Chinese characters while keeping English/number spacing
    t = re.sub(r"([\u4e00-\u9fff])\s+([\u4e00-\u9fff])", r"\1\2", t)
    t = re.sub(r"\s*([，。；：！？（）])\s*", r"\1", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip()


def _translate_to_zh_free(text: str) -> Optional[str]:
    q = (text or "").strip()
    if not q:
        return None
    try:
        resp = httpx.get(
            "https://translate.googleapis.com/translate_a/single",
            params={
                "client": "gtx",
                "sl": "en",
                "tl": "zh-CN",
                "dt": "t",
                "q": q[:1800],
            },
            timeout=12.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, list) or not data or not isinstance(data[0], list):
            return None
        translated = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0])
        return _polish_academic_zh(translated) or None
    except Exception:
        return None


def _summarize_with_llm(
    article: PubMedArticle,
    api_key: str,
    base_url: str,
    model: str,
) -> Optional[ArticleSummary]:
    url = f"{base_url.rstrip('/')}/chat/completions"
    prompt = (
        "请以《中华医学杂志》或《新英格兰医学杂志》中文精要的客观学术口吻，阅读以下 PubMed 文献标题与摘要，"
        "输出严格的 JSON（不要 Markdown 代码块）：\n"
        '{"zh_title": "准确规范的中文学术标题", "zh_summary": "250~400字的中文学术精要"}\n\n'
        "写作要求：\n"
        "1. 采用客观第三人称（如“该研究……”“队列纳入……”），禁止使用“我们”。\n"
        "2. 需完整交代研究背景/目的、研究设计与方法（含样本量、分组或模型）、核心量化结果（保留具体 P 值、95% CI、OR/HR、AUROC 等数据）及主要结论。\n"
        "3. 若原文为分段式摘要，请用换行分点写出“研究背景与目的：”“研究方法：”“主要结果：”“研究结论：”。\n"
        '4. 严禁出现空泛的“AI味”套话（如“综上所述”“值得注意的是”“不难发现”“具有重要临床意义”“广阔的应用前景”“赋能”“凸显了”“总而言之”“深入剖析”等），直接陈述研究事实与数据。\n\n'
        f"Title: {article.title}\n"
        f"Abstract: {article.abstract[:3200]}"
    )
    try:
        resp = httpx.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key.strip()}",
                "Content-Type": "application/json",
            },
            json={
                "model": model.strip() or "deepseek-chat",
                "messages": [
                    {
                        "role": "system",
                        "content": "你是一位资深临床医学期刊编辑，行文克制、严谨、重数据，杜绝套话和空泛赞美。",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.15,
            },
            timeout=30.0,
        )
        if resp.status_code != 200:
            return None
        content = resp.json()["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed = json.loads(content)
        zh_title = _polish_academic_zh(str(parsed.get("zh_title") or ""))
        zh_summary = _polish_academic_zh(str(parsed.get("zh_summary") or ""))
        if zh_title and zh_summary:
            return ArticleSummary(
                pmid=article.pmid,
                zh_title=zh_title,
                zh_summary=zh_summary,
                method="llm",
            )
    except Exception:
        return None
    return None


def summarize_article(article: PubMedArticle, cfg: dict[str, Any]) -> ArticleSummary:
    llm_key = (cfg.get("llm_api_key") or "").strip()
    if llm_key:
        res = _summarize_with_llm(
            article,
            api_key=llm_key,
            base_url=cfg.get("llm_base_url") or "https://api.deepseek.com/v1",
            model=cfg.get("llm_model") or "deepseek-chat",
        )
        if res is not None:
            return res

    sections = extract_structured_sections(article.abstract)
    zh_title = _translate_to_zh_free(article.title) or article.title

    if not sections:
        return ArticleSummary(
            pmid=article.pmid,
            zh_title=zh_title,
            zh_summary="该文献在 PubMed 数据库中未收录摘要正文，具体研究设计与结果数据需参阅原文。",
            method="auto_zh",
        )

    translated_lines: list[str] = []
    any_translated = False
    for zh_label, en_body in sections:
        zh_body = _translate_to_zh_free(en_body)
        if zh_body:
            any_translated = True
            if zh_label:
                translated_lines.append(f"{zh_label}：{zh_body}")
            else:
                translated_lines.append(zh_body)
        else:
            if zh_label:
                translated_lines.append(f"{zh_label}：{en_body}")
            else:
                translated_lines.append(en_body)

    if any_translated:
        return ArticleSummary(
            pmid=article.pmid,
            zh_title=zh_title,
            zh_summary="\n".join(translated_lines),
            method="auto_zh",
        )

    fallback_text = "\n".join(f"{lbl}：{txt}" if lbl else txt for lbl, txt in sections)
    return ArticleSummary(
        pmid=article.pmid,
        zh_title=article.title,
        zh_summary=f"英文原文要点摘录：\n{fallback_text}",
        method="fallback",
    )


def summarize_articles(articles: list[PubMedArticle], cfg: dict[str, Any]) -> dict[str, ArticleSummary]:
    if not articles:
        return {}
    workers = min(4, len(articles))
    results: dict[str, ArticleSummary] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(summarize_article, art, cfg) for art in articles]
        for fut in futures:
            summary = fut.result()
            results[summary.pmid] = summary
    return results
