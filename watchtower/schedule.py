"""Per-case schedules. Persist the next UTC deadline, display windows in Beijing time."""
import re
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def utcstamp(t):
    return t.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def bounds(case, at):
    local = at.astimezone(BJ)
    def clock(key):
        hour, minute = map(int, case.get(key, "00:00").split(":"))
        return local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    start, end = clock("windowStart"), clock("windowEnd")
    if start == end:
        return None
    day = timedelta(days=1)
    if end < start:
        end += day
    if local >= end:
        return start + day, end + day
    if local < start and local < end - day:
        return start - day, end - day
    return start, end


def in_window(case, at):
    pair = bounds(case, at)
    return pair is None or pair[0] <= at < pair[1]


def deadline(case, at, interval, first=False):
    """Align scheduled windows to their opening, skip missed slots and never replay a backlog."""
    pair = bounds(case, at)
    step = timedelta(seconds=interval)
    if pair is None:
        return at if first else at + step
    start, end = pair
    if at < start:
        return start
    elapsed = (at - start) // step
    slot = start + elapsed * step
    if not first or slot < at:
        slot += step
    return slot if slot < end else start + timedelta(days=1)


def prepare(case, old, default, instant):
    for key in ("windowStart", "windowEnd"):
        if not CLOCK.fullmatch(str(case.setdefault(key, "00:00"))):
            raise ValueError("时间必须使用 HH:mm")
    seconds = case.setdefault("intervalSeconds", default)
    if type(seconds) not in (int, float) or not 1 <= seconds <= 86400 or seconds != int(seconds):
        if not (type(seconds) is float and seconds == default):
            raise ValueError("执行间隔应为 1 到 86400 秒")
    previous = old or {}
    case["createdAt"] = previous.get("createdAt") or utcstamp(instant)
    case["updatedAt"] = utcstamp(instant)
    case["nextRunAt"] = None
    if case.get("enabled"):
        if previous.get("nextRunAt") and all(case.get(k) == previous.get(k)
                for k in ("enabled", "intervalSeconds", "windowStart", "windowEnd")):
            case["nextRunAt"] = previous["nextRunAt"]
        else:
            case["nextRunAt"] = utcstamp(deadline(case, instant, seconds, first=True))


def due(case, instant):
    if not case.get("enabled") or not in_window(case, instant):
        return False
    return not case.get("nextRunAt") or instant >= datetime.fromisoformat(case["nextRunAt"])
