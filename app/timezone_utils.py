from __future__ import annotations

import os
from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def get_app_tz_name() -> str:
    return (os.environ.get("APP_TIMEZONE") or "Asia/Shanghai").strip() or "Asia/Shanghai"


def get_app_tz() -> tzinfo:
    name = get_app_tz_name()
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def now_local() -> datetime:
    return datetime.now(get_app_tz())


def now_iso() -> str:
    return now_local().isoformat()
