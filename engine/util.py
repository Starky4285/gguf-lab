import datetime as dt
import json
import os
from pathlib import Path

from .config import IST, MARKET_OPEN, MARKET_CLOSE


def now() -> dt.datetime:
    """Current time in IST. Tests can fake it with PT_NOW=2026-12-15T09:30:00."""
    fake = os.environ.get("PT_NOW")
    if fake:
        d = dt.datetime.fromisoformat(fake)
        return d if d.tzinfo else d.replace(tzinfo=IST)
    return dt.datetime.now(IST)


def today() -> dt.date:
    return now().date()


def stamp(d: dt.datetime = None) -> str:
    return (d or now()).astimezone(IST).isoformat(timespec="seconds")


def parse(s: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=IST)


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, p)


def r2(x):
    return None if x is None else round(float(x), 2)


def market_hours(t: dt.datetime = None) -> bool:
    t = (t or now()).astimezone(IST)
    return t.weekday() < 5 and MARKET_OPEN <= t.time() <= MARKET_CLOSE


def session_open(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, MARKET_OPEN, IST)
