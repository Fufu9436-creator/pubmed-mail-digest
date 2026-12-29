from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from app.timezone_utils import get_app_tz, now_local

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
TIME_REGEX = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}

ScheduleType = Literal["daily", "weekly", "monthly", "once"]
ProviderPreset = Literal["qq", "163", "gmail", "outlook", "custom"]
DeliveryChannel = Literal["mock", "brevo", "resend", "smtp"]


def parse_recipients(value: Any) -> list[str]:
    """Normalize and validate recipient email addresses from list or delimited string."""
    if isinstance(value, str):
        raw_items = re.split(r"[,;，；\s]+", value.strip())
    elif isinstance(value, list):
        raw_items = []
        for item in value:
            if isinstance(item, str):
                raw_items.extend(re.split(r"[,;，；\s]+", item.strip()))
    else:
        raise ValueError("收件人格式无效")

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        addr = item.strip()
        if not addr:
            continue
        if not EMAIL_REGEX.match(addr):
            raise ValueError(f"邮箱格式不正确: {addr}")
        lowered = addr.lower()
        if lowered not in seen:
            seen.add(lowered)
            cleaned.append(addr)

    if not cleaned:
        raise ValueError("请至少填写一个有效的收件人邮箱")
    return cleaned


def parse_keywords(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[,;，；\n]+", value.strip())
        return [p.strip() for p in parts if p.strip()]
    if isinstance(value, list):
        return [str(p).strip() for p in value if str(p).strip()]
    return []


class PubMedArticle(BaseModel):
    pmid: str
    title: str
    authors: list[str] = Field(default_factory=list)
    journal: str = ""
    issn: Optional[str] = None
    impact_factor: Optional[float] = None
    relevance_score: Optional[int] = None
    pub_date: str = ""
    doi: Optional[str] = None
    doi_url: Optional[str] = None
    pubmed_url: str
    abstract: str
    mesh_terms: list[str] = Field(default_factory=list)


class PubMedSearchRequest(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    operator: Literal["AND", "OR"] = "AND"
    field: Literal["tiab", "all"] = "tiab"
    raw_query: Optional[str] = None
    days_back: Optional[int] = Field(default=30, ge=0, le=3650)
    max_results: int = Field(default=10, ge=1, le=50)
    sort_by: Literal["smart", "relevance", "impact_factor", "pub_date"] = "smart"
    min_impact_factor: Optional[float] = Field(default=None, ge=0.0, le=200.0)

    @field_validator("keywords", mode="before")
    @classmethod
    def _clean_keywords(cls, v: Any) -> list[str]:
        return parse_keywords(v)

    @model_validator(mode="after")
    def _check_query(self) -> "PubMedSearchRequest":
        if not self.keywords and not (self.raw_query and self.raw_query.strip()):
            raise ValueError("请至少输入一个检索关键词或高级 PubMed 检索式")
        return self


class PubMedSearchResponse(BaseModel):
    effective_query: str
    total_count: int
    returned_count: int
    articles: list[PubMedArticle]


class SubscriptionCreateRequest(BaseModel):
    name: Optional[str] = None
    keywords: list[str] = Field(default_factory=list)
    operator: Literal["AND", "OR"] = "AND"
    field: Literal["tiab", "all"] = "tiab"
    raw_query: Optional[str] = None
    days_back: Optional[int] = Field(default=7, ge=0, le=3650)
    max_results: int = Field(default=10, ge=1, le=50)
    sort_by: Literal["smart", "relevance", "impact_factor", "pub_date"] = "smart"
    min_impact_factor: Optional[float] = Field(default=None, ge=0.0, le=200.0)
    recipients: list[str]
    subject: Optional[str] = None
    custom_note: str = ""
    attach_docx: bool = True
    dedupe_sent: bool = True
    skip_if_empty: bool = True
    attach_docx: bool = True
    schedule_type: ScheduleType
    run_at: Optional[str] = None
    time_of_day: Optional[str] = "08:30"
    days_of_week: list[str] = Field(default_factory=list)
    day_of_month: Optional[str] = None

    @field_validator("keywords", mode="before")
    @classmethod
    def _clean_keywords(cls, v: Any) -> list[str]:
        return parse_keywords(v)

    @field_validator("recipients", mode="before")
    @classmethod
    def _clean_recipients(cls, v: Any) -> list[str]:
        return parse_recipients(v)

    @field_validator("days_of_week")
    @classmethod
    def _clean_days(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for d in v:
            dl = d.strip().lower()
            if dl not in VALID_DAYS:
                raise ValueError(f"无效的星期参数: {d}")
            if dl not in cleaned:
                cleaned.append(dl)
        return cleaned

    @model_validator(mode="after")
    def _validate_all(self) -> "SubscriptionCreateRequest":
        if not self.keywords and not (self.raw_query and self.raw_query.strip()):
            raise ValueError("请至少输入一个检索关键词或高级 PubMed 检索式")

        if self.schedule_type == "once":
            if not self.run_at:
                raise ValueError("单次定时订阅必须指定发送日期和时间")
            try:
                parsed = datetime.fromisoformat(self.run_at)
            except ValueError as exc:
                raise ValueError("发送时间格式无效，请使用 YYYY-MM-DDTHH:MM") from exc
            tz = get_app_tz()
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=tz)
            if parsed <= now_local():
                raise ValueError("单次发送时间必须晚于当前时间")
        else:
            if not self.time_of_day or not TIME_REGEX.match(self.time_of_day):
                raise ValueError("请输入有效的发送时间（HH:MM）")
            if self.schedule_type == "weekly" and not self.days_of_week:
                raise ValueError("每周推送请至少选择一天")
            if self.schedule_type == "monthly":
                dom = (self.day_of_month or "").strip().lower()
                if dom != "last":
                    if not dom.isdigit() or not (1 <= int(dom) <= 28):
                        raise ValueError("每月推送日期请选择 1~28 日或「月末最后一天」")
                self.day_of_month = dom

        return self


class SendTestDigestRequest(BaseModel):
    keywords: list[str] = Field(default_factory=list)
    operator: Literal["AND", "OR"] = "AND"
    field: Literal["tiab", "all"] = "tiab"
    raw_query: Optional[str] = None
    days_back: Optional[int] = Field(default=30, ge=0, le=3650)
    max_results: int = Field(default=10, ge=1, le=50)
    sort_by: Literal["smart", "relevance", "impact_factor", "pub_date"] = "smart"
    min_impact_factor: Optional[float] = Field(default=None, ge=0.0, le=200.0)
    recipients: list[str]
    subject: Optional[str] = None
    custom_note: str = ""
    attach_docx: bool = True

    @field_validator("keywords", mode="before")
    @classmethod
    def _clean_keywords(cls, v: Any) -> list[str]:
        return parse_keywords(v)

    @field_validator("recipients", mode="before")
    @classmethod
    def _clean_recipients(cls, v: Any) -> list[str]:
        return parse_recipients(v)

    @model_validator(mode="after")
    def _check_query(self) -> "SendTestDigestRequest":
        if not self.keywords and not (self.raw_query and self.raw_query.strip()):
            raise ValueError("请至少输入一个检索关键词或高级 PubMed 检索式")
        return self


class SmtpSettingsUpdate(BaseModel):
    delivery_channel: Optional[DeliveryChannel] = None
    use_real_smtp: bool = False
    provider: ProviderPreset = "qq"
    smtp_host: str = "smtp.qq.com"
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_ssl: bool = True
    smtp_starttls: bool = False
    smtp_username: str = ""
    smtp_password: Optional[str] = None
    clear_smtp_password: bool = False
    brevo_api_key: Optional[str] = None
    clear_brevo_api_key: bool = False
    resend_api_key: Optional[str] = None
    clear_resend_api_key: bool = False
    sender_name: str = "PubMed 文献速递"
    sender_email: str = ""
    ncbi_api_key: Optional[str] = None
    clear_ncbi_api_key: bool = False
    ncbi_email: str = ""
    llm_api_key: Optional[str] = None
    clear_llm_api_key: bool = False
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    public_base_url: str = ""


class SmtpSettingsResponse(BaseModel):
    delivery_channel: DeliveryChannel
    use_real_smtp: bool
    provider: ProviderPreset
    smtp_host: str
    smtp_port: int
    smtp_ssl: bool
    smtp_starttls: bool
    smtp_username: str
    has_smtp_password: bool
    has_brevo_api_key: bool
    has_resend_api_key: bool
    sender_name: str
    sender_email: str
    has_ncbi_api_key: bool
    ncbi_email: str
    has_llm_api_key: bool
    llm_base_url: str
    llm_model: str
    public_base_url: str
    admin_protected: bool
    updated_at: str


class SubscriptionResponse(BaseModel):
    id: str
    name: str
    keywords: list[str]
    operator: str
    field: str
    raw_query: Optional[str]
    effective_query: str
    days_back: Optional[int]
    max_results: int
    sort_by: str
    min_impact_factor: Optional[float] = None
    recipients: list[str]
    subject: str
    custom_note: str
    dedupe_sent: bool
    skip_if_empty: bool
    attach_docx: bool
    schedule_type: ScheduleType
    run_at: Optional[str]
    time_of_day: Optional[str]
    days_of_week: list[str]
    day_of_month: Optional[str]
    status: str
    next_run_at: Optional[str]
    schedule_display: str
    sent_pmid_count: int
    last_run_at: Optional[str]
    last_status: Optional[str]
    last_error: Optional[str]
    created_at: str
    updated_at: str


class SendLogResponse(BaseModel):
    id: str
    subscription_id: Optional[str]
    subscription_name: str
    triggered_by: str
    delivery_mode: str
    recipients: list[str]
    subject: str
    effective_query: str
    article_count: int
    status: str
    error_message: Optional[str]
    html_preview: str
    attachment_filename: Optional[str] = None
    has_attachment: bool = False
    created_at: str
