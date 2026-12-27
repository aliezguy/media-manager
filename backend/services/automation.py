"""Shared configuration and persistent scheduling state for the two opt-in workers."""
from copy import deepcopy
import hashlib
import os
from datetime import datetime
from pathlib import Path
from threading import RLock
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator

from models import AutomationState

ZONE = ZoneInfo("Asia/Shanghai")
delivery_lock = RLock()
job_lock = RLock()


def now():
    return datetime.now(ZONE).replace(tzinfo=None)


def digest(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def secret(name):
    if os.getenv(name):
        return os.environ[name].strip()
    try:
        return Path("/run/secrets", name.lower()).read_text().strip()
    except OSError:
        return ""


def read(db, key):
    row = db.get(AutomationState, key)
    return deepcopy(row.data) if row else {}


def write(db, key, data):
    db.merge(AutomationState(key=key, data=data))
    db.flush()


EVENTS = dict(rss_ok=False, rss_error=True, cd2_ok=True, cd2_move=False,
              cd2_error=True, monitor=True, danmu_ok=True, danmu_error=True,
              organize_error=False, organize_daily=False,
              cleanup_error=True, cleanup_done=True, cleanup_summary=False)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Telegram(Settings):
    enabled: bool = False
    chat: str = Field("", pattern=r"^(-?[1-9]\d{0,19})?$")
    proxy: str = Field("", pattern=r"^(https?://[a-zA-Z0-9.\-]+:[0-9]{1,5})?$")
    events: dict[str, bool] = EVENTS
    muted: list[str] = []


class Variety(Settings):
    enabled: bool = False
    libraries: list[str] = []
    providers: list[str] = []
    exclude: str = "预告,先导,花絮,加更,会员版,纯享,幕后,彩蛋,精编,片段,抢先看,衍生,直播回放"
    auto_bind: bool = True
    delay: int = Field(2, ge=0, le=1440)
    retry: int = Field(30, ge=1, le=1440)
    limit: int = Field(8, ge=1, le=100)
    missing: str = "0 */2 * * *"
    refresh_hours: int = Field(6, ge=1, le=168)
    refresh_days: int = Field(3, ge=0, le=90)
    history: bool = False
    history_cron: str = "0 4 * * *"
    xml: bool = False
    ass: bool = False
    prefix: str = ""
    directory: str = ""

    @field_validator("missing", "history_cron")
    @classmethod
    def cron(cls, value):
        CronTrigger.from_crontab(value, timezone=ZONE)
        return value


def next_time(expression, at):
    return CronTrigger.from_crontab(expression, timezone=ZONE).get_next_fire_time(
        None, at.replace(tzinfo=ZONE)).replace(tzinfo=None)
