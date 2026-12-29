from __future__ import annotations

import base64
import calendar
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from app.database import (
    get_sent_pmids,
    get_settings_raw,
    get_subscription,
    insert_send_log,
    list_subscriptions,
    record_sent_pmids,
    update_subscription_fields,
)
from app.docx_service import build_summary_docx
from app.mail_service import (
    build_pubmed_digest_email,
    deliver_email,
    get_effective_delivery_channel,
)
from app.models import PubMedArticle, PubMedSearchRequest
from app.pubmed_service import search_and_fetch_pubmed
from app.summarizer_service import summarize_articles
from app.timezone_utils import get_app_tz, now_iso, now_local

DAY_LABELS = {
    "mon": "一",
    "tue": "二",
    "wed": "三",
    "thu": "四",
    "fri": "五",
    "sat": "六",
    "sun": "日",
}
WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

_scheduler: Optional[BackgroundScheduler] = None


def format_schedule_display(sub: dict[str, Any]) -> str:
    stype = sub.get("schedule_type")
    tod = sub.get("time_of_day") or "08:30"
    if stype == "daily":
        return f"每天 {tod}"
    if stype == "weekly":
        days = [DAY_LABELS.get(d, d) for d in (sub.get("days_of_week") or [])]
        return f"每周 {'、'.join(days)} {tod}"
    if stype == "monthly":
        dom = sub.get("day_of_month") or "1"
        dom_label = "月末最后一天" if dom == "last" else f"{dom} 日"
        return f"每月 {dom_label} {tod}"
    if stype == "once":
        run_at = (sub.get("run_at") or "").replace("T", " ")[:16]
        return f"单次发送 · {run_at}"
    return "未知周期"


def compute_due_slot(sub: dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """Return a deterministic slot key if the subscription is currently due for today/this run."""
    tz = get_app_tz()
    current = (now.astimezone(tz) if now and now.tzinfo else (now.replace(tzinfo=tz) if now else now_local()))
    stype = sub.get("schedule_type")

    if stype == "once":
        run_at = sub.get("run_at")
        if not run_at:
            return None
        run_dt = datetime.fromisoformat(run_at)
        if run_dt.tzinfo is None:
            run_dt = run_dt.replace(tzinfo=tz)
        if run_dt <= current:
            return f"once:{run_at[:16]}"
        return None

    tod = sub.get("time_of_day") or "08:30"
    hour_str, min_str = tod.split(":")
    scheduled_today = current.replace(hour=int(hour_str), minute=int(min_str), second=0, microsecond=0)
    if current < scheduled_today:
        return None

    date_key = current.strftime("%Y-%m-%d")
    if stype == "daily":
        return f"daily:{date_key}:{tod}"

    if stype == "weekly":
        today_key = WEEKDAY_KEYS[current.weekday()]
        if today_key in (sub.get("days_of_week") or []):
            return f"weekly:{date_key}:{tod}"
        return None

    if stype == "monthly":
        dom = (sub.get("day_of_month") or "1").strip().lower()
        target_day = calendar.monthrange(current.year, current.month)[1] if dom == "last" else int(dom)
        if current.day == target_day:
            return f"monthly:{date_key}:{tod}"
        return None

    return None


def _build_trigger(sub: dict[str, Any]):
    tz = get_app_tz()
    stype = sub["schedule_type"]
    if stype == "once":
        run_dt = datetime.fromisoformat(sub["run_at"])
        if run_dt.tzinfo is None:
            run_dt = run_dt.replace(tzinfo=tz)
        return DateTrigger(run_date=run_dt, timezone=tz)

    hour_str, min_str = (sub.get("time_of_day") or "08:30").split(":")
    hour, minute = int(hour_str), int(min_str)
    if stype == "daily":
        return CronTrigger(hour=hour, minute=minute, timezone=tz)
    if stype == "weekly":
        days_expr = ",".join(sub["days_of_week"])
        return CronTrigger(day_of_week=days_expr, hour=hour, minute=minute, timezone=tz)
    if stype == "monthly":
        dom = (sub.get("day_of_month") or "1").strip().lower()
        day_expr: Any = "last" if dom == "last" else int(dom)
        return CronTrigger(day=day_expr, hour=hour, minute=minute, timezone=tz)
    raise ValueError(f"不支持的调度周期: {stype}")


def execute_subscription(
    sub_id: str,
    triggered_by: str = "schedule",
    slot_key: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    sub = get_subscription(sub_id)
    if not sub:
        raise ValueError(f"订阅不存在: {sub_id}")

    effective_slot = slot_key
    if triggered_by in ("schedule", "cron"):
        effective_slot = effective_slot or compute_due_slot(sub)
        if effective_slot and sub.get("last_slot_key") == effective_slot:
            return None

    settings = get_settings_raw()
    delivery_mode = get_effective_delivery_channel(settings)
    now_str = now_iso()

    articles: list[PubMedArticle] = []
    status = "simulated"
    error_message: Optional[str] = None
    html_preview = ""

    base_url = (settings.get("public_base_url") or "").rstrip("/")
    unsubscribe_url = f"{base_url}/unsubscribe/{sub['unsubscribe_token']}" if base_url else None
    att_filename: Optional[str] = None
    att_b64: Optional[str] = None

    try:
        exclude_pmids = get_sent_pmids(sub_id) if sub.get("dedupe_sent") else set()
        search_req = PubMedSearchRequest(
            keywords=sub["keywords"],
            operator=sub["operator"],
            field=sub["field"],
            raw_query=sub.get("raw_query"),
            days_back=sub.get("days_back"),
            max_results=sub["max_results"],
            sort_by=sub["sort_by"],
            min_impact_factor=sub.get("min_impact_factor"),
        )
        res = search_and_fetch_pubmed(
            search_req,
            ncbi_api_key=settings.get("ncbi_api_key") or "",
            ncbi_email=settings.get("ncbi_email") or "",
            exclude_pmids=exclude_pmids,
        )
        articles = res.articles

        if len(articles) == 0 and sub.get("skip_if_empty"):
            html_preview, _ = build_pubmed_digest_email(
                subject=sub["subject"],
                effective_query=sub["effective_query"],
                articles=[],
                custom_note=sub.get("custom_note") or "",
                unsubscribe_url=unsubscribe_url,
            )
            status = "skipped"
            log = insert_send_log(
                {
                    "id": f"log-{uuid.uuid4().hex[:10]}",
                    "subscription_id": sub["id"],
                    "subscription_name": sub["name"],
                    "triggered_by": triggered_by,
                    "delivery_mode": delivery_mode,
                    "recipients": sub["recipients"],
                    "subject": sub["subject"],
                    "effective_query": sub["effective_query"],
                    "article_count": 0,
                    "status": "skipped",
                    "error_message": "PubMed 暂无新增匹配文献，已按设置跳过发送",
                    "html_preview": html_preview,
                    "created_at": now_str,
                }
            )
            fields: dict[str, Any] = {
                "last_run_at": now_str,
                "last_status": "skipped",
                "last_error": None,
            }
            if effective_slot:
                fields["last_slot_key"] = effective_slot
            if triggered_by in ("schedule", "cron") and sub["schedule_type"] == "once":
                fields["status"] = "completed"
            update_subscription_fields(sub_id, **fields)
            return log

        summaries = None
        attachments: list[dict[str, Any]] = []
        if sub.get("attach_docx", True) and articles:
            summaries = summarize_articles(articles, settings)
            att_filename, docx_bytes = build_summary_docx(
                subject=sub["subject"],
                effective_query=sub["effective_query"],
                articles=articles,
                summaries=summaries,
                custom_note=sub.get("custom_note") or "",
            )
            att_b64 = base64.b64encode(docx_bytes).decode("ascii")
            attachments.append({"filename": att_filename, "content": docx_bytes})

        html_preview, text_body = build_pubmed_digest_email(
            subject=sub["subject"],
            effective_query=sub["effective_query"],
            articles=articles,
            custom_note=sub.get("custom_note") or "",
            unsubscribe_url=unsubscribe_url,
            summaries=summaries,
            attachment_filename=att_filename,
        )

        delivery_mode, status = deliver_email(
            cfg=settings,
            recipients=sub["recipients"],
            subject=sub["subject"],
            html_body=html_preview,
            text_body=text_body,
            attachments=attachments,
        )

        if sub.get("dedupe_sent") and articles:
            record_sent_pmids(sub_id, [a.pmid for a in articles])

    except Exception as exc:
        status = "failed"
        error_message = str(exc)

    log = insert_send_log(
        {
            "id": f"log-{uuid.uuid4().hex[:10]}",
            "subscription_id": sub["id"],
            "subscription_name": sub["name"],
            "triggered_by": triggered_by,
            "delivery_mode": delivery_mode,
            "recipients": sub["recipients"],
            "subject": sub["subject"],
            "effective_query": sub["effective_query"],
            "article_count": len(articles),
            "status": status,
            "error_message": error_message,
            "html_preview": html_preview,
            "attachment_filename": att_filename,
            "attachment_b64": att_b64,
            "created_at": now_str,
        }
    )

    update_fields: dict[str, Any] = {
        "last_run_at": now_str,
        "last_status": status,
        "last_error": error_message,
    }
    if status in ("sent", "simulated", "skipped") and effective_slot:
        update_fields["last_slot_key"] = effective_slot
    if triggered_by in ("schedule", "cron") and sub["schedule_type"] == "once":
        update_fields["status"] = "completed"
    update_subscription_fields(sub_id, **update_fields)
    return log


def run_due_subscriptions(now: Optional[datetime] = None) -> dict[str, Any]:
    """Check all active subscriptions and execute any that are due for the current slot."""
    subs = [s for s in list_subscriptions() if s["status"] == "active"]
    executed = 0
    results: list[dict[str, Any]] = []

    for sub in subs:
        slot = compute_due_slot(sub, now=now)
        if not slot or sub.get("last_slot_key") == slot:
            continue
        log = execute_subscription(sub["id"], triggered_by="cron", slot_key=slot)
        if log is not None:
            executed += 1
            results.append(
                {
                    "subscription_id": sub["id"],
                    "status": log["status"],
                    "article_count": log["article_count"],
                    "slot": slot,
                }
            )

    return {"checked": len(subs), "executed": executed, "results": results}


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return
    tz = get_app_tz()
    _scheduler = BackgroundScheduler(timezone=tz)
    _scheduler.start()

    now = now_local()
    for sub in list_subscriptions():
        if sub["status"] != "active":
            continue
        if sub["schedule_type"] == "once" and sub.get("run_at"):
            run_dt = datetime.fromisoformat(sub["run_at"])
            if run_dt.tzinfo is None:
                run_dt = run_dt.replace(tzinfo=tz)
            if run_dt <= now:
                update_subscription_fields(
                    sub["id"],
                    status="missed",
                    last_status="missed",
                    last_error="服务重启时该单次任务已过预定时间",
                )
                continue
        schedule_subscription(sub)

    if os.environ.get("DISABLE_STARTUP_CATCHUP") != "1":
        def _startup_catchup() -> None:
            time.sleep(2.0)
            try:
                run_due_subscriptions()
            except Exception:
                pass

        threading.Thread(target=_startup_catchup, daemon=True, name="startup-catchup").start()


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        if _scheduler.running:
            _scheduler.shutdown(wait=False)
        _scheduler = None


def schedule_subscription(sub: dict[str, Any]) -> None:
    if _scheduler is None:
        return
    trigger = _build_trigger(sub)
    _scheduler.add_job(
        execute_subscription,
        trigger=trigger,
        args=[sub["id"], "schedule"],
        id=sub["id"],
        replace_existing=True,
        misfire_grace_time=300,
    )


def remove_subscription_job(sub_id: str) -> None:
    if _scheduler is None:
        return
    try:
        _scheduler.remove_job(sub_id)
    except Exception:
        pass


def pause_subscription_job(sub_id: str) -> None:
    remove_subscription_job(sub_id)
    update_subscription_fields(sub_id, status="paused")


def resume_subscription_job(sub_id: str) -> Optional[dict[str, Any]]:
    sub = get_subscription(sub_id)
    if not sub:
        return None
    if sub["schedule_type"] == "once" and sub.get("run_at"):
        tz = get_app_tz()
        run_dt = datetime.fromisoformat(sub["run_at"])
        if run_dt.tzinfo is None:
            run_dt = run_dt.replace(tzinfo=tz)
        if run_dt <= now_local():
            raise ValueError("该单次任务时间已过期，无法恢复")
    updated = update_subscription_fields(sub_id, status="active")
    if updated:
        schedule_subscription(updated)
    return updated


def get_next_run_time(sub_id: str) -> Optional[str]:
    if _scheduler is None:
        return None
    ap_job = _scheduler.get_job(sub_id)
    if ap_job and ap_job.next_run_time:
        return ap_job.next_run_time.isoformat()
    return None
