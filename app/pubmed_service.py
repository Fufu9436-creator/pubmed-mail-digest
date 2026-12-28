from __future__ import annotations

import threading
import time
import xml.etree.ElementTree as ET
from typing import Optional

import httpx

from app.models import PubMedArticle, PubMedSearchRequest, PubMedSearchResponse

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

_rate_lock = threading.Lock()
_last_request_ts = 0.0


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


def build_pubmed_query(
    keywords: list[str],
    operator: str = "AND",
    field: str = "tiab",
    raw_query: Optional[str] = None,
) -> str:
    if raw_query and raw_query.strip():
        return raw_query.strip()

    formatted_terms: list[str] = []
    for kw in keywords:
        term = kw.strip()
        if not term:
            continue
        # If user already used explicit PubMed field tags or parentheses, keep as-is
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


def parse_pubmed_xml(xml_text: str) -> list[PubMedArticle]:
    """Parse PubMed efetch XML into structured PubMedArticle records."""
    if not xml_text or not xml_text.strip():
        return []

    root = ET.fromstring(xml_text)
    articles: list[PubMedArticle] = []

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
                pub_date=pub_date or "日期未知",
                doi=doi,
                doi_url=f"https://doi.org/{doi}" if doi else None,
                pubmed_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                abstract=abstract,
            )
        )

    return articles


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
    effective_query = build_pubmed_query(
        keywords=req.keywords,
        operator=req.operator,
        field=req.field,
        raw_query=req.raw_query,
    )
    has_key = bool(ncbi_api_key.strip())

    extra = len(exclude_pmids) if exclude_pmids else 0
    retmax = min(req.max_results + extra, 100)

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

        if exclude_pmids:
            filtered_ids = [pid for pid in raw_ids if pid not in exclude_pmids]
        else:
            filtered_ids = raw_ids

        target_ids = filtered_ids[: req.max_results]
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
        parsed = parse_pubmed_xml(f_resp.text)

    by_id = {art.pmid: art for art in parsed}
    ordered = [by_id[pid] for pid in target_ids if pid in by_id]

    return PubMedSearchResponse(
        effective_query=effective_query,
        total_count=total_count,
        returned_count=len(ordered),
        articles=ordered,
    )
