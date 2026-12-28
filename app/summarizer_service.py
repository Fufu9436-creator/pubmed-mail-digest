from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, Optional

import httpx

from app.models import PubMedArticle

SummaryMethod = Literal["llm", "auto_zh", "fallback"]


@dataclass
class ArticleSummary:
    pmid: str
    zh_title: str
    zh_summary: str
    method: SummaryMethod


def extract_key_abstract_text(abstract: str, max_chars: int = 650) -> str:
    """Extract key sentences (Objective/Results/Conclusions) from structured or plain abstracts."""
    clean = (abstract or "").strip()
    if not clean or "未提供摘要" in clean:
        return ""

    # Check for structured sections like BACKGROUND:, OBJECTIVE:, RESULTS:, CONCLUSIONS:
    sections: dict[str, str] = {}
    for para in clean.split("\n\n"):
        m = re.match(r"^([A-Z][A-Z /_-]{2,28}):\s*(.+)$", para.strip(), re.DOTALL)
        if m:
            sections[m.group(1).strip().upper()] = m.group(2).strip()

    if sections:
        chosen: list[str] = []
        for target_keys in (
            ("OBJECTIVE", "OBJECTIVES", "PURPOSE", "AIM", "BACKGROUND"),
            ("METHODS", "METHODOLOGY"),
            ("RESULTS", "FINDINGS"),
            ("CONCLUSIONS", "CONCLUSION", "INTERPRETATION"),
        ):
            for k in target_keys:
                if k in sections:
                    txt = sections[k]
                    first_sent = re.split(r"(?<=[.!?])\s+", txt, maxsplit=1)[0]
                    chosen.append(f"{k}: {first_sent}")
                    break
        combined = " ".join(chosen).strip()
        if combined:
            return combined[:max_chars]

    # Plain abstract: take first sentence + last 2 sentences
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    if len(sentences) <= 3:
        return clean[:max_chars]

    picked = [sentences[0], sentences[-2], sentences[-1]]
    combined = " ".join(picked)
    if len(combined) > max_chars:
        return combined[: max_chars - 3].rstrip() + "..."
    return combined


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
                "q": q[:1500],
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, list) or not data or not isinstance(data[0], list):
            return None
        translated = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0])
        return translated.strip() or None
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
        "请阅读以下 PubMed 医学文献的标题和摘要，输出严格的 JSON（不要 Markdown 代码块），"
        '格式为 {"zh_title": "中文标题", "zh_summary": "100~160字的中文核心总结（包含研究目的、方法与主要结论）"}。\n\n'
        f"Title: {article.title}\n"
        f"Abstract: {article.abstract[:2500]}"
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
                    {"role": "system", "content": "你是一位严谨的生物医学文献编辑，擅长用简明准确的中文提炼论文核心。"},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
            },
            timeout=25.0,
        )
        if resp.status_code != 200:
            return None
        content = resp.json()["choices"][0]["message"]["content"].strip()
        # Strip optional ```json ... ``` fences
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed = json.loads(content)
        zh_title = str(parsed.get("zh_title") or "").strip()
        zh_summary = str(parsed.get("zh_summary") or "").strip()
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

    key_excerpt = extract_key_abstract_text(article.abstract)
    zh_title = _translate_to_zh_free(article.title) or article.title

    if not key_excerpt:
        return ArticleSummary(
            pmid=article.pmid,
            zh_title=zh_title,
            zh_summary="该文献在 PubMed 中暂无摘要，请点击 DOI 或 PubMed 链接查看全文详情。",
            method="auto_zh",
        )

    zh_summary = _translate_to_zh_free(key_excerpt)
    if zh_summary:
        return ArticleSummary(
            pmid=article.pmid,
            zh_title=zh_title,
            zh_summary=zh_summary,
            method="auto_zh",
        )

    return ArticleSummary(
        pmid=article.pmid,
        zh_title=article.title,
        zh_summary=f"【英文要点摘录】{key_excerpt}",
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
