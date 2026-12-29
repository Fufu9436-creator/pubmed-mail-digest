from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from app.timezone_utils import now_iso

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "app.db"


def get_database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def is_postgres() -> bool:
    url = get_database_url()
    return url.startswith("postgresql://")


def get_db_backend() -> str:
    return "postgresql" if is_postgres() else "sqlite"


def get_db_path() -> Path:
    env_path = os.environ.get("APP_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _infer_provider(smtp_host: str) -> str:
    h = smtp_host.lower()
    if "163.com" in h:
        return "163"
    if "gmail.com" in h:
        return "gmail"
    if "office365" in h or "outlook" in h:
        return "outlook"
    if "qq.com" in h:
        return "qq"
    return "custom"


def _default_settings_from_env() -> dict[str, Any]:
    smtp_host = os.environ.get("SMTP_HOST", "smtp.qq.com")
    brevo_key = (os.environ.get("BREVO_API_KEY") or "").strip()
    resend_key = (os.environ.get("RESEND_API_KEY") or "").strip()
    use_smtp_env = _env_bool("USE_REAL_SMTP", False)

    explicit_channel = (os.environ.get("MAIL_DELIVERY_CHANNEL") or "").strip().lower()
    if explicit_channel in {"mock", "brevo", "resend", "smtp"}:
        channel = explicit_channel
    elif brevo_key:
        channel = "brevo"
    elif resend_key:
        channel = "resend"
    elif use_smtp_env:
        channel = "smtp"
    else:
        channel = "mock"

    return {
        "configured_via_ui": False,
        "delivery_channel": channel,
        "use_real_smtp": channel == "smtp",
        "provider": _infer_provider(smtp_host),
        "smtp_host": smtp_host,
        "smtp_port": int(os.environ.get("SMTP_PORT", "465") or "465"),
        "smtp_ssl": _env_bool("SMTP_SSL", True),
        "smtp_starttls": _env_bool("SMTP_STARTTLS", False),
        "smtp_username": os.environ.get("SMTP_USERNAME", ""),
        "smtp_password": os.environ.get("SMTP_PASSWORD", ""),
        "brevo_api_key": brevo_key,
        "resend_api_key": resend_key,
        "sender_name": os.environ.get("SENDER_NAME", "PubMed 文献速递"),
        "sender_email": os.environ.get("SENDER_EMAIL", ""),
        "ncbi_api_key": os.environ.get("NCBI_API_KEY", ""),
        "ncbi_email": os.environ.get("NCBI_EMAIL", ""),
        "llm_api_key": os.environ.get("LLM_API_KEY", ""),
        "llm_base_url": os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1"),
        "llm_model": os.environ.get("LLM_MODEL", "deepseek-chat"),
        "public_base_url": os.environ.get("PUBLIC_BASE_URL", ""),
        "updated_at": now_iso(),
    }


def _adapt_sql(sql: str) -> str:
    if is_postgres():
        return sql.replace("?", "%s")
    return sql


class _DBSession:
    def __init__(self, conn: Any, pg: bool) -> None:
        self.conn = conn
        self.pg = pg

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        q = _adapt_sql(sql)
        if self.pg:
            cur = self.conn.cursor()
            cur.execute(q, params)
            return cur
        return self.conn.execute(q, params)


@contextmanager
def get_conn() -> Iterator[_DBSession]:
    if is_postgres():
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(get_database_url(), row_factory=dict_row)
        try:
            yield _DBSession(conn, pg=True)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        db_path = get_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield _DBSession(conn, pg=False)
            conn.commit()
        finally:
            conn.close()


DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        config_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS subscriptions (
        id TEXT PRIMARY KEY,
        unsubscribe_token TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        keywords_json TEXT NOT NULL,
        operator TEXT NOT NULL,
        field TEXT NOT NULL,
        raw_query TEXT,
        effective_query TEXT NOT NULL,
        days_back INTEGER,
        max_results INTEGER NOT NULL,
        sort_by TEXT NOT NULL,
        min_impact_factor REAL,
        recipients_json TEXT NOT NULL,
        subject TEXT NOT NULL,
        custom_note TEXT NOT NULL,
        dedupe_sent INTEGER NOT NULL DEFAULT 1,
        skip_if_empty INTEGER NOT NULL DEFAULT 1,
        attach_docx INTEGER NOT NULL DEFAULT 1,
        schedule_type TEXT NOT NULL,
        run_at TEXT,
        time_of_day TEXT,
        days_of_week_json TEXT NOT NULL,
        day_of_month TEXT,
        status TEXT NOT NULL,
        last_slot_key TEXT,
        last_run_at TEXT,
        last_status TEXT,
        last_error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sent_pmids (
        subscription_id TEXT NOT NULL,
        pmid TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        PRIMARY KEY (subscription_id, pmid)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS send_logs (
        id TEXT PRIMARY KEY,
        subscription_id TEXT,
        subscription_name TEXT NOT NULL,
        triggered_by TEXT NOT NULL,
        delivery_mode TEXT NOT NULL,
        recipients_json TEXT NOT NULL,
        subject TEXT NOT NULL,
        effective_query TEXT NOT NULL,
        article_count INTEGER NOT NULL,
        status TEXT NOT NULL,
        error_message TEXT,
        html_preview TEXT NOT NULL,
        attachment_filename TEXT,
        attachment_b64 TEXT,
        created_at TEXT NOT NULL
    )
    """,
]


def init_db() -> None:
    pg = is_postgres()
    db_path = get_db_path()
    is_new_sqlite = (not pg) and (not db_path.exists())

    with get_conn() as db:
        for stmt in DDL_STATEMENTS:
            db.execute(stmt)

        # Safe schema migration for existing SQLite or Postgres tables
        if pg:
            db.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS last_slot_key TEXT")
            db.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS attach_docx INTEGER NOT NULL DEFAULT 1")
            db.execute("ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS min_impact_factor REAL")
            db.execute("ALTER TABLE send_logs ADD COLUMN IF NOT EXISTS attachment_filename TEXT")
            db.execute("ALTER TABLE send_logs ADD COLUMN IF NOT EXISTS attachment_b64 TEXT")
        else:
            sub_cols = [r["name"] for r in db.execute("PRAGMA table_info(subscriptions)").fetchall()]
            if "last_slot_key" not in sub_cols:
                db.execute("ALTER TABLE subscriptions ADD COLUMN last_slot_key TEXT")
            if "attach_docx" not in sub_cols:
                db.execute("ALTER TABLE subscriptions ADD COLUMN attach_docx INTEGER NOT NULL DEFAULT 1")
            if "min_impact_factor" not in sub_cols:
                db.execute("ALTER TABLE subscriptions ADD COLUMN min_impact_factor REAL")
            log_cols = [r["name"] for r in db.execute("PRAGMA table_info(send_logs)").fetchall()]
            if "attachment_filename" not in log_cols:
                db.execute("ALTER TABLE send_logs ADD COLUMN attachment_filename TEXT")
            if "attachment_b64" not in log_cols:
                db.execute("ALTER TABLE send_logs ADD COLUMN attachment_b64 TEXT")

        row = db.execute("SELECT COUNT(*) AS cnt FROM settings WHERE id = 1").fetchone()
        cnt = row["cnt"] if isinstance(row, dict) else row[0]
        if cnt == 0:
            cfg = _default_settings_from_env()
            db.execute(
                "INSERT INTO settings (id, config_json, updated_at) VALUES (1, ?, ?)",
                (json.dumps(cfg, ensure_ascii=False), cfg["updated_at"]),
            )

    if is_new_sqlite and os.name == "posix" and db_path.exists():
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass


def get_settings_raw() -> dict[str, Any]:
    with get_conn() as db:
        row = db.execute("SELECT config_json, updated_at FROM settings WHERE id = 1").fetchone()
        defaults = _default_settings_from_env()
        if not row:
            return defaults
        cfg = json.loads(row["config_json"])
        if not cfg.get("configured_via_ui"):
            defaults["updated_at"] = row["updated_at"]
            return defaults
        defaults.update(cfg)
        defaults["updated_at"] = row["updated_at"]
        return defaults


def save_settings_raw(new_cfg: dict[str, Any]) -> dict[str, Any]:
    now = now_iso()
    new_cfg["configured_via_ui"] = True
    new_cfg["updated_at"] = now
    with get_conn() as db:
        db.execute(
            """
            INSERT INTO settings (id, config_json, updated_at) VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET config_json = excluded.config_json, updated_at = excluded.updated_at
            """,
            (json.dumps(new_cfg, ensure_ascii=False), now),
        )
    return new_cfg


def _row_to_subscription(r: Any, pmid_count: int = 0) -> dict[str, Any]:
    return {
        "id": r["id"],
        "unsubscribe_token": r["unsubscribe_token"],
        "name": r["name"],
        "keywords": json.loads(r["keywords_json"]),
        "operator": r["operator"],
        "field": r["field"],
        "raw_query": r["raw_query"],
        "effective_query": r["effective_query"],
        "days_back": r["days_back"],
        "max_results": r["max_results"],
        "sort_by": r["sort_by"],
        "min_impact_factor": r["min_impact_factor"],
        "recipients": json.loads(r["recipients_json"]),
        "subject": r["subject"],
        "custom_note": r["custom_note"],
        "dedupe_sent": bool(r["dedupe_sent"]),
        "skip_if_empty": bool(r["skip_if_empty"]),
        "attach_docx": bool(r["attach_docx"]) if r["attach_docx"] is not None else True,
        "schedule_type": r["schedule_type"],
        "run_at": r["run_at"],
        "time_of_day": r["time_of_day"],
        "days_of_week": json.loads(r["days_of_week_json"]),
        "day_of_month": r["day_of_month"],
        "status": r["status"],
        "last_slot_key": r["last_slot_key"],
        "sent_pmid_count": pmid_count,
        "last_run_at": r["last_run_at"],
        "last_status": r["last_status"],
        "last_error": r["last_error"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def insert_subscription(sub: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as db:
        db.execute(
            """
            INSERT INTO subscriptions (
                id, unsubscribe_token, name, keywords_json, operator, field, raw_query,
                effective_query, days_back, max_results, sort_by, min_impact_factor, recipients_json,
                subject, custom_note, dedupe_sent, skip_if_empty, attach_docx, schedule_type,
                run_at, time_of_day, days_of_week_json, day_of_month, status,
                last_slot_key, last_run_at, last_status, last_error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sub["id"],
                sub["unsubscribe_token"],
                sub["name"],
                json.dumps(sub["keywords"], ensure_ascii=False),
                sub["operator"],
                sub["field"],
                sub.get("raw_query"),
                sub["effective_query"],
                sub.get("days_back"),
                sub["max_results"],
                sub["sort_by"],
                sub.get("min_impact_factor"),
                json.dumps(sub["recipients"], ensure_ascii=False),
                sub["subject"],
                sub["custom_note"],
                1 if sub["dedupe_sent"] else 0,
                1 if sub["skip_if_empty"] else 0,
                1 if sub.get("attach_docx", True) else 0,
                sub["schedule_type"],
                sub.get("run_at"),
                sub.get("time_of_day"),
                json.dumps(sub["days_of_week"], ensure_ascii=False),
                sub.get("day_of_month"),
                sub["status"],
                sub.get("last_slot_key"),
                sub.get("last_run_at"),
                sub.get("last_status"),
                sub.get("last_error"),
                sub["created_at"],
                sub["updated_at"],
            ),
        )
    sub["sent_pmid_count"] = 0
    return sub


def get_subscription(sub_id: str) -> Optional[dict[str, Any]]:
    with get_conn() as db:
        row = db.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if not row:
            return None
        cnt_row = db.execute(
            "SELECT COUNT(*) AS cnt FROM sent_pmids WHERE subscription_id = ?", (sub_id,)
        ).fetchone()
        cnt = cnt_row["cnt"] if isinstance(cnt_row, dict) else cnt_row[0]
        return _row_to_subscription(row, cnt)


def get_subscription_by_token(token: str) -> Optional[dict[str, Any]]:
    with get_conn() as db:
        row = db.execute(
            "SELECT * FROM subscriptions WHERE unsubscribe_token = ?", (token,)
        ).fetchone()
        if not row:
            return None
        cnt_row = db.execute(
            "SELECT COUNT(*) AS cnt FROM sent_pmids WHERE subscription_id = ?", (row["id"],)
        ).fetchone()
        cnt = cnt_row["cnt"] if isinstance(cnt_row, dict) else cnt_row[0]
        return _row_to_subscription(row, cnt)


def list_subscriptions(email_filter: Optional[str] = None) -> list[dict[str, Any]]:
    with get_conn() as db:
        rows = db.execute("SELECT * FROM subscriptions ORDER BY created_at DESC").fetchall()
        counts_rows = db.execute(
            "SELECT subscription_id, COUNT(*) AS cnt FROM sent_pmids GROUP BY subscription_id"
        ).fetchall()
        counts = {r["subscription_id"]: r["cnt"] for r in counts_rows}

        items = [_row_to_subscription(r, counts.get(r["id"], 0)) for r in rows]
        if email_filter and email_filter.strip():
            q = email_filter.strip().lower()
            items = [
                it
                for it in items
                if any(q in rec.lower() for rec in it.get("recipients", []))
            ]
        return items


def update_subscription_fields(sub_id: str, **fields: Any) -> Optional[dict[str, Any]]:
    if not fields:
        return get_subscription(sub_id)
    fields["updated_at"] = now_iso()
    cols = ", ".join(f"{k} = ?" for k in fields.keys())
    vals = list(fields.values()) + [sub_id]
    with get_conn() as db:
        db.execute(f"UPDATE subscriptions SET {cols} WHERE id = ?", vals)
    return get_subscription(sub_id)


def delete_subscription_record(sub_id: str) -> bool:
    with get_conn() as db:
        db.execute("DELETE FROM sent_pmids WHERE subscription_id = ?", (sub_id,))
        cur = db.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
        return cur.rowcount > 0


def get_sent_pmids(sub_id: str) -> set[str]:
    with get_conn() as db:
        rows = db.execute(
            "SELECT pmid FROM sent_pmids WHERE subscription_id = ?", (sub_id,)
        ).fetchall()
        return {r["pmid"] for r in rows}


def record_sent_pmids(sub_id: str, pmids: list[str]) -> None:
    if not pmids:
        return
    now = now_iso()
    with get_conn() as db:
        for pmid in pmids:
            db.execute(
                """
                INSERT INTO sent_pmids (subscription_id, pmid, sent_at)
                VALUES (?, ?, ?)
                ON CONFLICT (subscription_id, pmid) DO NOTHING
                """,
                (sub_id, pmid, now),
            )


def clear_sent_pmids(sub_id: str) -> int:
    with get_conn() as db:
        cur = db.execute("DELETE FROM sent_pmids WHERE subscription_id = ?", (sub_id,))
        return cur.rowcount


def insert_send_log(log: dict[str, Any]) -> dict[str, Any]:
    with get_conn() as db:
        db.execute(
            """
            INSERT INTO send_logs (
                id, subscription_id, subscription_name, triggered_by, delivery_mode,
                recipients_json, subject, effective_query, article_count, status,
                error_message, html_preview, attachment_filename, attachment_b64, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log["id"],
                log.get("subscription_id"),
                log["subscription_name"],
                log["triggered_by"],
                log["delivery_mode"],
                json.dumps(log["recipients"], ensure_ascii=False),
                log["subject"],
                log["effective_query"],
                log["article_count"],
                log["status"],
                log.get("error_message"),
                log["html_preview"],
                log.get("attachment_filename"),
                log.get("attachment_b64"),
                log["created_at"],
            ),
        )
    return {
        **log,
        "has_attachment": bool(log.get("attachment_b64")),
    }


def get_send_log_attachment(log_id: str) -> Optional[tuple[str, bytes]]:
    import base64

    with get_conn() as db:
        row = db.execute(
            "SELECT attachment_filename, attachment_b64 FROM send_logs WHERE id = ?",
            (log_id,),
        ).fetchone()
        if not row or not row["attachment_b64"]:
            return None
        fname = row["attachment_filename"] or "PubMed文献中文总结.docx"
        return fname, base64.b64decode(row["attachment_b64"])


def list_send_logs(
    limit: int = 50,
    email_filter: Optional[str] = None,
    subscription_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    with get_conn() as db:
        rows = db.execute(
            "SELECT id, subscription_id, subscription_name, triggered_by, delivery_mode, "
            "recipients_json, subject, effective_query, article_count, status, error_message, "
            "html_preview, attachment_filename, (attachment_b64 IS NOT NULL AND attachment_b64 != '') AS has_att, "
            "created_at FROM send_logs ORDER BY created_at DESC LIMIT ?",
            (limit * 3,),
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            recs = json.loads(r["recipients_json"])
            if subscription_id and r["subscription_id"] != subscription_id:
                continue
            if email_filter and email_filter.strip():
                q = email_filter.strip().lower()
                if not any(q in rec.lower() for rec in recs):
                    continue
            result.append(
                {
                    "id": r["id"],
                    "subscription_id": r["subscription_id"],
                    "subscription_name": r["subscription_name"],
                    "triggered_by": r["triggered_by"],
                    "delivery_mode": r["delivery_mode"],
                    "recipients": recs,
                    "subject": r["subject"],
                    "effective_query": r["effective_query"],
                    "article_count": r["article_count"],
                    "status": r["status"],
                    "error_message": r["error_message"],
                    "html_preview": r["html_preview"],
                    "attachment_filename": r["attachment_filename"],
                    "has_attachment": bool(r["has_att"]),
                    "created_at": r["created_at"],
                }
            )
            if len(result) >= limit:
                break
        return result


def clear_send_logs() -> int:
    with get_conn() as db:
        cur = db.execute("DELETE FROM send_logs")
        return cur.rowcount
