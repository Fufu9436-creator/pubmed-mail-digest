from __future__ import annotations

import base64
import html
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.database import (
    clear_send_logs,
    clear_sent_pmids,
    delete_subscription_record,
    get_db_backend,
    get_send_log_attachment,
    get_settings_raw,
    get_subscription,
    get_subscription_by_token,
    init_db,
    insert_send_log,
    insert_subscription,
    list_send_logs,
    list_subscriptions,
    save_settings_raw,
)
from app.docx_service import build_summary_docx
from app.mail_service import (
    PROVIDER_PRESETS,
    build_pubmed_digest_email,
    deliver_email,
    get_effective_delivery_channel,
    test_mail_connection,
)
from app.models import (
    PubMedSearchRequest,
    PubMedSearchResponse,
    SendLogResponse,
    SendTestDigestRequest,
    SmtpSettingsResponse,
    SmtpSettingsUpdate,
    SubscriptionCreateRequest,
    SubscriptionResponse,
)
from app.pubmed_service import build_pubmed_query, search_and_fetch_pubmed
from app.summarizer_service import summarize_articles
from app.scheduler_service import (
    execute_subscription,
    format_schedule_display,
    get_next_run_time,
    pause_subscription_job,
    remove_subscription_job,
    resume_subscription_job,
    run_due_subscriptions,
    schedule_subscription,
    shutdown_scheduler,
    start_scheduler,
)
from app.timezone_utils import get_app_tz_name, now_iso

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
load_dotenv(BASE_DIR / ".env")


def _now_iso() -> str:
    return now_iso()


def _admin_password() -> str:
    return (os.environ.get("ADMIN_PASSWORD") or "").strip()


def _require_admin(x_admin_password: Optional[str]) -> None:
    expected = _admin_password()
    if expected and (x_admin_password or "") != expected:
        raise HTTPException(status_code=403, detail="需要管理员密码才能执行此操作")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    start_scheduler()
    try:
        yield
    finally:
        shutdown_scheduler()


app = FastAPI(title="PubMedPulse · 文献关键词定时推送台", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _mask_settings(cfg: dict[str, Any]) -> SmtpSettingsResponse:
    channel = get_effective_delivery_channel(cfg)
    return SmtpSettingsResponse(
        delivery_channel=channel,  # type: ignore[arg-type]
        use_real_smtp=(channel == "smtp"),
        provider=cfg.get("provider", "qq"),
        smtp_host=cfg.get("smtp_host", ""),
        smtp_port=int(cfg.get("smtp_port", 465)),
        smtp_ssl=bool(cfg.get("smtp_ssl", True)),
        smtp_starttls=bool(cfg.get("smtp_starttls", False)),
        smtp_username=cfg.get("smtp_username", ""),
        has_smtp_password=bool(cfg.get("smtp_password")),
        has_brevo_api_key=bool(cfg.get("brevo_api_key")),
        has_resend_api_key=bool(cfg.get("resend_api_key")),
        sender_name=cfg.get("sender_name", "PubMed 文献速递"),
        sender_email=cfg.get("sender_email", ""),
        has_ncbi_api_key=bool(cfg.get("ncbi_api_key")),
        ncbi_email=cfg.get("ncbi_email", ""),
        has_llm_api_key=bool(cfg.get("llm_api_key")),
        llm_base_url=cfg.get("llm_base_url", "https://api.deepseek.com/v1"),
        llm_model=cfg.get("llm_model", "deepseek-chat"),
        public_base_url=cfg.get("public_base_url", ""),
        admin_protected=bool(_admin_password()),
        updated_at=cfg.get("updated_at", ""),
    )


def _merge_settings(existing: dict[str, Any], payload: SmtpSettingsUpdate) -> dict[str, Any]:
    merged = dict(existing)
    data = payload.model_dump()

    if payload.clear_smtp_password:
        merged["smtp_password"] = ""
    elif payload.smtp_password:
        merged["smtp_password"] = payload.smtp_password

    if payload.clear_brevo_api_key:
        merged["brevo_api_key"] = ""
    elif payload.brevo_api_key:
        merged["brevo_api_key"] = payload.brevo_api_key

    if payload.clear_resend_api_key:
        merged["resend_api_key"] = ""
    elif payload.resend_api_key:
        merged["resend_api_key"] = payload.resend_api_key

    if payload.clear_ncbi_api_key:
        merged["ncbi_api_key"] = ""
    elif payload.ncbi_api_key:
        merged["ncbi_api_key"] = payload.ncbi_api_key

    if payload.clear_llm_api_key:
        merged["llm_api_key"] = ""
    elif payload.llm_api_key:
        merged["llm_api_key"] = payload.llm_api_key

    skip_keys = {
        "smtp_password",
        "clear_smtp_password",
        "brevo_api_key",
        "clear_brevo_api_key",
        "resend_api_key",
        "clear_resend_api_key",
        "ncbi_api_key",
        "clear_ncbi_api_key",
        "llm_api_key",
        "clear_llm_api_key",
        "delivery_channel",
    }
    for k, v in data.items():
        if k in skip_keys:
            continue
        merged[k] = v

    if payload.delivery_channel is not None:
        merged["delivery_channel"] = payload.delivery_channel
    else:
        merged["delivery_channel"] = "smtp" if payload.use_real_smtp else "mock"
    merged["use_real_smtp"] = merged["delivery_channel"] == "smtp"

    return merged


def _to_sub_response(sub: dict[str, Any]) -> SubscriptionResponse:
    next_run = get_next_run_time(sub["id"]) if sub["status"] == "active" else None
    return SubscriptionResponse(
        id=sub["id"],
        name=sub["name"],
        keywords=sub["keywords"],
        operator=sub["operator"],
        field=sub["field"],
        raw_query=sub.get("raw_query"),
        effective_query=sub["effective_query"],
        days_back=sub.get("days_back"),
        max_results=sub["max_results"],
        sort_by=sub["sort_by"],
        min_impact_factor=sub.get("min_impact_factor"),
        recipients=sub["recipients"],
        subject=sub["subject"],
        custom_note=sub["custom_note"],
        dedupe_sent=bool(sub.get("dedupe_sent", True)),
        skip_if_empty=bool(sub.get("skip_if_empty", True)),
        attach_docx=bool(sub.get("attach_docx", True)),
        schedule_type=sub["schedule_type"],
        run_at=sub.get("run_at"),
        time_of_day=sub.get("time_of_day"),
        days_of_week=sub.get("days_of_week", []),
        day_of_month=sub.get("day_of_month"),
        status=sub["status"],
        next_run_at=next_run,
        schedule_display=format_schedule_display(sub),
        sent_pmid_count=int(sub.get("sent_pmid_count", 0)),
        last_run_at=sub.get("last_run_at"),
        last_status=sub.get("last_status"),
        last_error=sub.get("last_error"),
        created_at=sub["created_at"],
        updated_at=sub["updated_at"],
    )


@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_by_token(token: str):
    sub = get_subscription_by_token(token)
    if not sub:
        return HTMLResponse(
            "<html><body style='font-family:sans-serif;text-align:center;padding:60px;'>"
            "<h2>退订链接无效或订阅已被删除</h2></body></html>",
            status_code=404,
        )
    pause_subscription_job(sub["id"])
    name_esc = html.escape(sub["name"])
    return HTMLResponse(
        f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>退订成功 · PubMedPulse</title></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:#f8fafc;padding:60px 20px;">
  <div style="max-width:480px;margin:0 auto;background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:32px;text-align:center;">
    <div style="font-size:36px;margin-bottom:12px;">✅</div>
    <h2 style="margin:0 0 10px;color:#0f172a;">已暂停该文献推送订阅</h2>
    <p style="color:#475569;font-size:14px;line-height:1.6;">订阅任务「<strong>{name_esc}</strong>」已停止自动发送。<br>如需重新启用，可随时返回网页在「订阅管理」中恢复。</p>
    <a href="/" style="display:inline-block;margin-top:16px;padding:10px 20px;background:#2563eb;color:#fff;border-radius:8px;text-decoration:none;font-size:14px;">返回 PubMedPulse 首页</a>
  </div>
</body>
</html>"""
    )


@app.get("/api/health")
def health_check():
    cfg = get_settings_raw()
    channel = get_effective_delivery_channel(cfg)
    return {
        "status": "ok",
        "local_time": _now_iso(),
        "timezone": get_app_tz_name(),
        "db_backend": get_db_backend(),
        "delivery_channel": channel,
        "real_delivery_enabled": channel != "mock",
        "use_real_smtp": channel == "smtp",
        "admin_protected": bool(_admin_password()),
    }


def _verify_cron_secret(
    x_cron_secret: Optional[str],
    authorization: Optional[str],
    secret: Optional[str],
) -> None:
    expected = (os.environ.get("CRON_SECRET") or "").strip()
    if not expected:
        return
    bearer = ""
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    provided = x_cron_secret or bearer or secret or ""
    if provided != expected:
        raise HTTPException(status_code=403, detail="Cron 密钥验证失败")


@app.post("/api/cron/tick")
@app.get("/api/cron/tick")
def api_cron_tick(
    secret: Optional[str] = Query(default=None),
    x_cron_secret: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
):
    _verify_cron_secret(x_cron_secret, authorization, secret)
    return run_due_subscriptions()


@app.get("/api/presets")
def get_presets():
    return PROVIDER_PRESETS


@app.get("/api/settings", response_model=SmtpSettingsResponse)
def get_settings():
    return _mask_settings(get_settings_raw())


@app.put("/api/settings", response_model=SmtpSettingsResponse)
def update_settings(
    payload: SmtpSettingsUpdate,
    x_admin_password: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_password)
    merged = _merge_settings(get_settings_raw(), payload)
    saved = save_settings_raw(merged)
    return _mask_settings(saved)


@app.post("/api/settings/test-smtp")
def api_test_smtp(
    payload: SmtpSettingsUpdate,
    x_admin_password: Optional[str] = Header(default=None),
):
    _require_admin(x_admin_password)
    merged = _merge_settings(get_settings_raw(), payload)
    ok, message = test_mail_connection(merged)
    return {"ok": ok, "message": message}


@app.post("/api/pubmed/search", response_model=PubMedSearchResponse)
def api_search_pubmed(req: PubMedSearchRequest):
    cfg = get_settings_raw()
    try:
        return search_and_fetch_pubmed(
            req,
            ncbi_api_key=cfg.get("ncbi_api_key") or "",
            ncbi_email=cfg.get("ncbi_email") or "",
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"检索 PubMed 失败: {exc}") from exc


@app.post("/api/pubmed/send-test", response_model=SendLogResponse)
def api_send_test_digest(req: SendTestDigestRequest):
    cfg = get_settings_raw()
    delivery_mode = get_effective_delivery_channel(cfg)

    search_req = PubMedSearchRequest(
        keywords=req.keywords,
        operator=req.operator,
        field=req.field,
        raw_query=req.raw_query,
        days_back=req.days_back,
        max_results=req.max_results,
        sort_by=req.sort_by,
        min_impact_factor=req.min_impact_factor,
    )
    try:
        res = search_and_fetch_pubmed(
            search_req,
            ncbi_api_key=cfg.get("ncbi_api_key") or "",
            ncbi_email=cfg.get("ncbi_email") or "",
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"检索 PubMed 失败: {exc}") from exc

    kw_label = " ".join(req.keywords) if req.keywords else (req.raw_query or "PubMed 文献")
    subject = (req.subject or "").strip() or f"【PubMed 文献速递】{kw_label}"

    summaries = None
    attachments: list[dict[str, Any]] = []
    att_filename: Optional[str] = None
    att_b64: Optional[str] = None
    if req.attach_docx and res.articles:
        summaries = summarize_articles(res.articles, cfg)
        att_filename, docx_bytes = build_summary_docx(
            subject=subject,
            effective_query=res.effective_query,
            articles=res.articles,
            summaries=summaries,
            custom_note=req.custom_note,
        )
        att_b64 = base64.b64encode(docx_bytes).decode("ascii")
        attachments.append({"filename": att_filename, "content": docx_bytes})

    html_body, text_body = build_pubmed_digest_email(
        subject=subject,
        effective_query=res.effective_query,
        articles=res.articles,
        custom_note=req.custom_note,
        summaries=summaries,
        attachment_filename=att_filename,
    )

    status = "simulated"
    error_message = None
    try:
        delivery_mode, status = deliver_email(
            cfg=cfg,
            recipients=req.recipients,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            attachments=attachments,
        )
    except Exception as exc:
        status = "failed"
        error_message = str(exc)

    log = insert_send_log(
        {
            "id": f"log-{uuid.uuid4().hex[:10]}",
            "subscription_id": None,
            "subscription_name": "立即试发",
            "triggered_by": "test",
            "delivery_mode": delivery_mode,
            "recipients": req.recipients,
            "subject": subject,
            "effective_query": res.effective_query,
            "article_count": len(res.articles),
            "status": status,
            "error_message": error_message,
            "html_preview": html_body,
            "attachment_filename": att_filename,
            "attachment_b64": att_b64,
            "created_at": _now_iso(),
        }
    )

    if status == "failed":
        raise HTTPException(status_code=400, detail=f"SMTP 发送失败: {error_message}")
    return SendLogResponse(**log)


@app.get("/api/subscriptions", response_model=list[SubscriptionResponse])
def api_list_subscriptions(
    email: Optional[str] = Query(default=None),
    scope: Literal["mine", "all"] = Query(default="all"),
    x_admin_password: Optional[str] = Header(default=None),
):
    if _admin_password() and (scope == "all" or not (email and email.strip())):
        _require_admin(x_admin_password)
    subs = list_subscriptions(email_filter=email)
    return [_to_sub_response(s) for s in subs]


@app.post("/api/subscriptions", response_model=SubscriptionResponse)
def api_create_subscription(req: SubscriptionCreateRequest):
    effective_query = build_pubmed_query(
        keywords=req.keywords,
        operator=req.operator,
        field=req.field,
        raw_query=req.raw_query,
    )
    kw_label = " / ".join(req.keywords) if req.keywords else (req.raw_query or "PubMed")
    name = (req.name or "").strip() or f"PubMed：{kw_label[:48]}"
    subject = (req.subject or "").strip() or f"【PubMed 文献速递】{kw_label[:60]}"
    now = _now_iso()

    sub_dict = {
        "id": f"sub-{uuid.uuid4().hex[:10]}",
        "unsubscribe_token": secrets.token_urlsafe(16),
        "name": name,
        "keywords": req.keywords,
        "operator": req.operator,
        "field": req.field,
        "raw_query": req.raw_query.strip() if req.raw_query else None,
        "effective_query": effective_query,
        "days_back": req.days_back,
        "max_results": req.max_results,
        "sort_by": req.sort_by,
        "min_impact_factor": req.min_impact_factor,
        "recipients": req.recipients,
        "subject": subject,
        "custom_note": req.custom_note.strip(),
        "dedupe_sent": req.dedupe_sent,
        "skip_if_empty": req.skip_if_empty,
        "attach_docx": req.attach_docx,
        "schedule_type": req.schedule_type,
        "run_at": req.run_at,
        "time_of_day": req.time_of_day,
        "days_of_week": req.days_of_week,
        "day_of_month": req.day_of_month,
        "status": "active",
        "last_run_at": None,
        "last_status": None,
        "last_error": None,
        "created_at": now,
        "updated_at": now,
    }
    saved = insert_subscription(sub_dict)
    schedule_subscription(saved)
    return _to_sub_response(saved)


@app.post("/api/subscriptions/{sub_id}/pause", response_model=SubscriptionResponse)
def api_pause_subscription(sub_id: str):
    if not get_subscription(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    pause_subscription_job(sub_id)
    updated = get_subscription(sub_id)
    assert updated is not None
    return _to_sub_response(updated)


@app.post("/api/subscriptions/{sub_id}/resume", response_model=SubscriptionResponse)
def api_resume_subscription(sub_id: str):
    if not get_subscription(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    try:
        updated = resume_subscription_job(sub_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    assert updated is not None
    return _to_sub_response(updated)


@app.post("/api/subscriptions/{sub_id}/run-now", response_model=SendLogResponse)
def api_run_subscription_now(sub_id: str):
    if not get_subscription(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    log = execute_subscription(sub_id, triggered_by="manual")
    return SendLogResponse(**log)


@app.post("/api/subscriptions/{sub_id}/reset-dedupe", response_model=SubscriptionResponse)
def api_reset_dedupe(sub_id: str):
    if not get_subscription(sub_id):
        raise HTTPException(status_code=404, detail="订阅不存在")
    clear_sent_pmids(sub_id)
    updated = get_subscription(sub_id)
    assert updated is not None
    return _to_sub_response(updated)


@app.delete("/api/subscriptions/{sub_id}")
def api_delete_subscription(sub_id: str):
    remove_subscription_job(sub_id)
    deleted = delete_subscription_record(sub_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="订阅不存在")
    return {"ok": True}


@app.get("/api/logs", response_model=list[SendLogResponse])
def api_list_logs(
    limit: int = Query(default=50, ge=1, le=200),
    email: Optional[str] = Query(default=None),
    subscription_id: Optional[str] = Query(default=None),
):
    return [
        SendLogResponse(**log)
        for log in list_send_logs(limit=limit, email_filter=email, subscription_id=subscription_id)
    ]


@app.get("/api/logs/{log_id}/docx")
def api_download_log_docx(log_id: str):
    att = get_send_log_attachment(log_id)
    if not att:
        raise HTTPException(status_code=404, detail="该推送记录没有 Word 附件")
    filename, content = att
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
        },
    )


@app.delete("/api/logs")
def api_clear_logs(x_admin_password: Optional[str] = Header(default=None)):
    _require_admin(x_admin_password)
    count = clear_send_logs()
    return {"ok": True, "deleted": count}
