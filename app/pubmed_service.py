from __future__ import annotations

import math
import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Optional

import httpx

from app.journal_metrics import fetch_impact_factors_by_issns, lookup_curated_if
from app.models import PubMedArticle, PubMedSearchRequest, PubMedSearchResponse

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

_rate_lock = threading.Lock()
_last_request_ts = 0.0

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

ZH_MEDICAL_GLOSSARY: dict[str, str] = {
    "呼吸": "respiratory",
    "呼吸治疗": "respiratory therapy",
    "呼吸机": "ventilator",
    "机械通气": "mechanical ventilation",
    "重症": "critical care",
    "重症医学": "critical care medicine",
    "急性呼吸窘迫综合征": "acute respiratory distress syndrome",
    "肺炎": "pneumonia",
    "肺癌": "lung cancer",
    "慢阻肺": "COPD",
    "慢性阻塞性肺疾病": "chronic obstructive pulmonary disease",
    "哮喘": "asthma",
    "脓毒症": "sepsis",
    "肺纤维化": "pulmonary fibrosis",
    "肺栓塞": "pulmonary embolism",
    "气道管理": "airway management",
    "撤机": "weaning",
    "氧疗": "oxygen therapy",
    "无创通气": "noninvasive ventilation",
    "人工气道": "artificial airway",
    "人工智能": "artificial intelligence",
    "大模型": "large language model",
    "大语言模型": "large language model",
    "机器学习": "machine learning",
    "深度学习": "deep learning",
    "临床试验": "clinical trial",
    "心血管": "cardiovascular",
    "心力衰竭": "heart failure",
    "糖尿病": "diabetes",
    "高血压": "hypertension",
    "肿瘤": "neoplasm",
    "免疫治疗": "immunotherapy",
}


def _polite_wait(has_api_key: bool) -> None:
    """Enforce NCBI E-utilities rate limit (3 req/s without key, 10 req/s with key)."""
    global _last_request_ts
    min_interval = 0.12 if has_api_key else 0.36
    with _rate_lock:
        now = time.monotonic()
        elapsed = now - _last_request_ts
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        _last_request_ts = time.monotonic()


def translate_keyword_if_chinese(term: str) -> str:
    """Translate Chinese medical keywords to concise English terms for PubMed retrieval."""
    t = (term or "").strip()
    if not t or not _CJK_RE.search(t):
        return t

    if t in ZH_MEDICAL_GLOSSARY:
        return ZH_MEDICAL_GLOSSARY[t]

    # Handle legacy raw queries like 呼吸[tiab]
    tag_match = re.match(r"^([^\[]+)(\[[A-Za-z]+\])$", t)
    if tag_match:
        base_en = translate_keyword_if_chinese(tag_match.group(1).strip())
        if " " in base_en and not base_en.startswith('"'):
            base_en = f'"{base_en}"'
        return f"{base_en}{tag_match.group(2)}"

    try:
        resp = httpx.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "zh-CN", "tl": "en", "dt": "t", "q": t[:200]},
            timeout=6.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list) and data and isinstance(data[0], list):
                en = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
                en = en.strip(" .,;:\"'")
                if en:
                    return en
    except Exception:
        pass
    return t


def _translate_query_terms(keywords: list[str], raw_query: Optional[str]) -> tuple[list[str], Optional[str]]:
    if raw_query and raw_query.strip():
        rq = raw_query.strip()
        if _CJK_RE.search(rq):
            # Replace contiguous CJK segments in raw_query
            rq = re.sub(
                r"[\u4e00-\u9fff]+",
                lambda m: translate_keyword_if_chinese(m.group(0)),
                rq,
            )
        return [], rq
    return [translate_keyword_if_chinese(kw) for kw in keywords if kw.strip()], None


def build_pubmed_query(
    keywords: list[str],
    operator: str = "AND",
    field: str = "tiab",
    raw_query: Optional[str] = None,
) -> str:
    en_keywords, en_raw = _translate_query_terms(keywords, raw_query)
    if en_raw:
        return en_raw

    formatted_terms: list[str] = []
    for kw in en_keywords:
        term = kw.strip()
        if not term:
            continue
        if "[" in term or term.startswith("("):
            formatted_terms.append(term)
            continue
        if " " in term and not (term.startswith('"') and term.endswith('"')):
            term = f'"{term}"'
        if field == "tiab":
            term = f"{term}[tiab]"
        formatted_terms.append(term)

    if not formatted_terms:
        raise ValueError("请至少输入一个检索关键词")
    joiner = f" {operator.upper()} " if operator.upper() in ("AND", "OR") else " AND "
    return joiner.join(formatted_terms)


def _node_text(el: Optional[ET.Element]) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def parse_pubmed_xml(xml_text: str) -> tuple[list[PubMedArticle], dict[str, list[str]]]:
    """Parse PubMed efetch XML into PubMedArticle list and a map of pmid -> all journal ISSNs."""
    if not xml_text or not xml_text.strip():
        return [], {}

    root = ET.fromstring(xml_text)
    articles: list[PubMedArticle] = []
    pmid_issns: dict[str, list[str]] = {}

    for art_el in root.findall(".//PubmedArticle"):
        pmid = _node_text(art_el.find(".//MedlineCitation/PMID"))
        if not pmid:
            continue

        title = _node_text(art_el.find(".//Article/ArticleTitle")) or "(无标题)"

        authors: list[str] = []
        for au in art_el.findall(".//Article/AuthorList/Author"):
            last = _node_text(au.find("LastName"))
            fore = _node_text(au.find("ForeName"))
            initials = _node_text(au.find("Initials"))
            coll = _node_text(au.find("CollectiveName"))
            if last and fore:
                authors.append(f"{fore} {last}")
            elif last and initials:
                authors.append(f"{initials} {last}")
            elif last:
                authors.append(last)
            elif coll:
                authors.append(coll)

        journal = (
            _node_text(art_el.find(".//Article/Journal/Title"))
            or _node_text(art_el.find(".//Article/Journal/ISOAbbreviation"))
            or _node_text(art_el.find(".//MedlineJournalInfo/MedlineTA"))
            or "未知期刊"
        )

        # Extract ISSNs (Linking ISSN + Journal ISSN) for OpenAlex Impact Factor lookup
        issns_found: list[str] = []
        for issn_path in (".//MedlineJournalInfo/ISSNLinking", ".//Article/Journal/ISSN"):
            val = _node_text(art_el.find(issn_path)).upper()
            if val and val not in issns_found:
                issns_found.append(val)
        primary_issn = issns_found[0] if issns_found else None
        if issns_found:
            pmid_issns[pmid] = issns_found

        # Extract MeSH terms & Author Keywords
        mesh_terms: list[str] = []
        seen_mesh: set[str] = set()
        for el in (
            art_el.findall(".//MedlineCitation/MeshHeadingList/MeshHeading/DescriptorName")
            + art_el.findall(".//MedlineCitation/KeywordList/Keyword")
        ):
            mt = _node_text(el)
            if mt and mt.lower() not in seen_mesh:
                seen_mesh.add(mt.lower())
                mesh_terms.append(mt)
                if len(mesh_terms) >= 12:
                    break

        pub_date_el = art_el.find(".//Article/Journal/JournalIssue/PubDate")
        pub_date = ""
        if pub_date_el is not None:
            year = _node_text(pub_date_el.find("Year"))
            month = _node_text(pub_date_el.find("Month"))
            day = _node_text(pub_date_el.find("Day"))
            medline_date = _node_text(pub_date_el.find("MedlineDate"))
            if year:
                parts = [p for p in (year, month, day) if p]
                pub_date = " ".join(parts)
            elif medline_date:
                pub_date = medline_date

        doi: Optional[str] = None
        for aid in art_el.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if (aid.get("IdType") or "").lower() == "doi":
                val = _node_text(aid)
                if val:
                    doi = val
                    break
        if not doi:
            for eloc in art_el.findall(".//Article/ELocationID"):
                if (eloc.get("EIdType") or "").lower() == "doi":
                    val = _node_text(eloc)
                    if val:
                        doi = val
                        break

        abs_parts: list[str] = []
        for abs_el in art_el.findall(".//Article/Abstract/AbstractText"):
            txt = _node_text(abs_el)
            if not txt:
                continue
            label = (abs_el.get("Label") or "").strip()
            if label:
                abs_parts.append(f"{label}: {txt}")
            else:
                abs_parts.append(txt)

        abstract = "\n\n".join(abs_parts) if abs_parts else "（该文献在 PubMed 中未提供摘要）"

        articles.append(
            PubMedArticle(
                pmid=pmid,
                title=title,
                authors=authors,
                journal=journal,
                issn=primary_issn,
                pub_date=pub_date or "日期未知",
                doi=doi,
                doi_url=f"https://doi.org/{doi}" if doi else None,
                pubmed_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                abstract=abstract,
                mesh_terms=mesh_terms,
            )
        )

    return articles, pmid_issns


def _extract_query_phrases(keywords: list[str], raw_query: Optional[str]) -> list[str]:
    if keywords:
        phrases = [re.sub(r"\[[^\]]+\]", "", kw).strip().strip('"').lower() for kw in keywords if kw.strip()]
        return [p for p in phrases if p]
    if raw_query:
        cleaned = re.sub(r"\[[^\]]+\]", " ", raw_query)
        cleaned = re.sub(r"\b(AND|OR|NOT)\b", " ", cleaned, flags=re.IGNORECASE)
        parts = [p.strip().strip('"()').lower() for p in re.split(r"[,;\n]+|\s{2,}", cleaned) if p.strip()]
        if not parts:
            parts = [w.lower() for w in cleaned.split() if len(w) >= 2]
        return [p for p in parts if p]
    return []


def compute_relevance_score(
    article: PubMedArticle,
    query_phrases: list[str],
    pubmed_rank_idx: int = 0,
) -> int:
    """Compute keyword relevance score (0-100) using Title, MeSH/Keywords, Abstract, and PubMed rank."""
    if not query_phrases:
        return 75

    title_l = article.title.lower()
    mesh_l = " | ".join(article.mesh_terms).lower()
    abs_l = article.abstract.lower()

    # Expand individual sub-tokens too for partial phrase matches
    tokens: list[str] = []
    for ph in query_phrases:
        tokens.append(ph)
        for w in re.findall(r"[a-z0-9]{2,}", ph):
            if w not in tokens:
                tokens.append(w)

    n_phrases = max(len(query_phrases), 1)
    n_tokens = max(len(tokens), 1)

    title_phrase_hits = sum(1 for ph in query_phrases if ph in title_l)
    title_tok_hits = sum(1 for tok in tokens if tok in title_l)
    title_score = 48.0 * (0.65 * (title_phrase_hits / n_phrases) + 0.35 * (title_tok_hits / n_tokens))

    mesh_hits = sum(1 for tok in tokens if tok in mesh_l)
    mesh_score = 24.0 * (mesh_hits / n_tokens)

    abs_phrase_hits = sum(1 for ph in query_phrases if ph in abs_l)
    abs_tok_hits = sum(1 for tok in tokens if tok in abs_l)
    abs_density = min(sum(abs_l.count(ph) for ph in query_phrases), 6) / 6.0
    abs_score = 20.0 * (0.45 * (abs_phrase_hits / n_phrases) + 0.35 * (abs_tok_hits / n_tokens) + 0.20 * abs_density)

    rank_bonus = max(0.0, 8.0 - pubmed_rank_idx * 0.25)

    total = int(round(min(100.0, title_score + mesh_score + abs_score + rank_bonus)))
    return max(0, total)


def _compute_smart_score(article: PubMedArticle, rank_idx: int, total_candidates: int) -> float:
    rel = float(article.relevance_score or 0)
    if article.impact_factor is not None and article.impact_factor > 0:
        if_norm = min(math.log1p(article.impact_factor) / math.log1p(25.0), 1.0) * 100.0
    else:
        if_norm = 12.0
    recency_score = max(0.0, 100.0 * (1.0 - (rank_idx / max(total_candidates, 1))))
    return 0.62 * rel + 0.30 * if_norm + 0.08 * recency_score


def _request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    params: dict[str, str],
    has_api_key: bool,
) -> httpx.Response:
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        _polite_wait(has_api_key)
        try:
            resp = client.request(method, url, params=params)
            if resp.status_code in (429, 500, 502, 503, 504):
                last_exc = httpx.HTTPStatusError(
                    f"PubMed 返回状态码 {resp.status_code}",
                    request=resp.request,
                    response=resp,
                )
                time.sleep(0.6 * (attempt + 1))
                continue
            resp.raise_for_status()
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def search_and_fetch_pubmed(
    req: PubMedSearchRequest,
    ncbi_api_key: str = "",
    ncbi_email: str = "",
    exclude_pmids: Optional[set[str]] = None,
) -> PubMedSearchResponse:
    en_keywords, en_raw = _translate_query_terms(req.keywords, req.raw_query)
    effective_query = build_pubmed_query(
        keywords=en_keywords,
        operator=req.operator,
        field=req.field,
        raw_query=en_raw,
    )
    has_key = bool(ncbi_api_key.strip())

    extra = len(exclude_pmids) if exclude_pmids else 0
    needs_rerank = req.sort_by in ("smart", "impact_factor", "relevance") or (
        req.min_impact_factor is not None and req.min_impact_factor > 0
    )
    pool_target = min(max(req.max_results * 5, 35), 60) if needs_rerank else req.max_results
    retmax = min(pool_target + extra, 100)

    esearch_params: dict[str, str] = {
        "db": "pubmed",
        "retmode": "json",
        "term": effective_query,
        "retmax": str(retmax),
        "sort": "pub date" if req.sort_by == "pub_date" else "relevance",
        "tool": "PubMedPulseWeb",
    }
    if req.days_back and req.days_back > 0:
        esearch_params["datetype"] = "edat"
        esearch_params["reldate"] = str(req.days_back)
    if has_key:
        esearch_params["api_key"] = ncbi_api_key.strip()
    if ncbi_email.strip():
        esearch_params["email"] = ncbi_email.strip()

    with httpx.Client(timeout=20.0) as client:
        s_resp = _request_with_retry(client, "GET", ESEARCH_URL, esearch_params, has_key)
        s_data = s_resp.json().get("esearchresult", {})
        total_count = int(s_data.get("count", "0") or "0")
        raw_ids: list[str] = [str(pid) for pid in (s_data.get("idlist") or [])]

        filtered_ids = [pid for pid in raw_ids if not exclude_pmids or pid not in exclude_pmids]
        target_ids = filtered_ids[:pool_target]
        if not target_ids:
            return PubMedSearchResponse(
                effective_query=effective_query,
                total_count=total_count,
                returned_count=0,
                articles=[],
            )

        efetch_params: dict[str, str] = {
            "db": "pubmed",
            "retmode": "xml",
            "id": ",".join(target_ids),
            "tool": "PubMedPulseWeb",
        }
        if has_key:
            efetch_params["api_key"] = ncbi_api_key.strip()
        if ncbi_email.strip():
            efetch_params["email"] = ncbi_email.strip()

        f_resp = _request_with_retry(client, "GET", EFETCH_URL, efetch_params, has_key)
        parsed, pmid_issns = parse_pubmed_xml(f_resp.text)

    # Batch-fetch OpenAlex approximate Impact Factors
    all_issns: list[str] = []
    for issn_list in pmid_issns.values():
        all_issns.extend(issn_list)
    if_map = fetch_impact_factors_by_issns(all_issns, email=ncbi_email)

    by_id = {art.pmid: art for art in parsed}
    ordered = [by_id[pid] for pid in target_ids if pid in by_id]

    query_phrases = _extract_query_phrases(en_keywords, en_raw)
    for idx, art in enumerate(ordered):
        art_issns = pmid_issns.get(art.pmid, [])
        for issn_cand in art_issns:
            if if_map.get(issn_cand) is not None:
                art.impact_factor = if_map[issn_cand]
                break
        if art.impact_factor is None:
            art.impact_factor = lookup_curated_if(art_issns, art.journal)
        art.relevance_score = compute_relevance_score(art, query_phrases, pubmed_rank_idx=idx)

    if req.min_impact_factor is not None and req.min_impact_factor > 0:
        ordered = [
            art
            for art in ordered
            if art.impact_factor is not None and art.impact_factor >= req.min_impact_factor
        ]

    if req.sort_by == "smart":
        high_rel = [a for a in ordered if (a.relevance_score or 0) >= 30]
        pool = high_rel if len(high_rel) >= req.max_results else ordered
        n_total = len(ordered)
        rank_lookup = {a.pmid: i for i, a in enumerate(ordered)}
        pool.sort(
            key=lambda a: _compute_smart_score(a, rank_lookup.get(a.pmid, 0), n_total),
            reverse=True,
        )
        ordered = pool
    elif req.sort_by == "impact_factor":
        ordered.sort(
            key=lambda a: (a.impact_factor if a.impact_factor is not None else -1.0, a.relevance_score or 0),
            reverse=True,
        )
    elif req.sort_by == "relevance":
        ordered.sort(
            key=lambda a: (a.relevance_score or 0, a.impact_factor if a.impact_factor is not None else 0.0),
            reverse=True,
        )

    final_articles = ordered[: req.max_results]
    return PubMedSearchResponse(
        effective_query=effective_query,
        total_count=total_count,
        returned_count=len(final_articles),
        articles=final_articles,
    )
