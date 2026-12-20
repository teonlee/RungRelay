"""Convert provider messages into Unix deadlines."""
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LIMIT = re.compile(
    r"rate[ _-]?limit|too many requests|insufficient[_ ]quota|quota.{0,25}"
    r"(?:exhaust|exceed|limit|reached|deplet)|(?:exceed|hit|reached|out of).{0,35}"
    r"(?:quota|limit|credits)|(?:usage|weekly|daily|session|message|token|spending)"
    r"[ _-]+limit|limit (?:reached|exceeded)|\b429\b", re.I)
CLOCK = r"(\d{1,2})(?::(\d{2}))?\s*([ap]m)?\b"
ZONE = r"(?:\s*\(?(UTC|GMT|[A-Za-z_]+/[A-Za-z_/+-]+)\)?)?"


def deadline(message, now, retry=None):
    if retry:
        if retry.isdigit():
            return now + int(retry)
        try:
            return parsedate_to_datetime(retry).timestamp()
        except (ValueError, TypeError, OverflowError):
            pass
    fallback = now + (21600 if re.search(r"week|7.day", message, re.I) else 1800)
    text = re.split(r"\bresets?(?:[_ ](?:at|time|on))?\b", message, flags=re.I)[-1]
    text = text.strip(" :\"'=")
    epoch = re.search(r"\b(\d{10}(?:\d{3})?)\b", text)
    if epoch:
        return int(epoch[1]) / (1000 if len(epoch[1]) == 13 else 1)
    duration = re.search(r"\bin\s+((?:\d+\s*(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|days?|d)\s*)+)", text, re.I)
    if duration:
        return now + sum(int(n) * dict(d=86400, h=3600, m=60, s=1)[u]
                         for n, u in re.findall(r"(\d+)\s*([dhms])", duration[1].lower()))
    iso = re.search(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?", text)
    try:
        if iso:
            return datetime.fromisoformat(iso[0].replace("Z", "+00:00")).timestamp()
        month = re.search(r"\b([A-Za-z]{3,9}) (\d{1,2})(?:,? (\d{4}))?\b", text)
        date = None
        if month:
            try:
                date = datetime.strptime(month[1][:3] + " " + month[2] + " 2000", "%b %d %Y")
                text = text[month.end():]
            except ValueError:
                pass
        weekday = re.search(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|sday|nesday|rsday)?\b", text, re.I)
        clock = re.search(r"\b" + CLOCK + ZONE, text, re.I)
        if not date and not weekday and (not clock or not (clock[2] or clock[3])):
            return fallback
        zone = clock[4] if clock else None
        tz = ZoneInfo(zone) if zone else None
        current = datetime.fromtimestamp(now, tz)
        hour = int(clock[1]) if clock else 0
        if clock and clock[3]:
            if not 1 <= hour <= 12:
                return fallback
            hour = hour % 12 + 12 * (clock[3].lower() == "pm")
        target = current.replace(hour=hour, minute=int(clock[2] or 0) if clock else 0,
                                 second=0, microsecond=0)
        if date:
            target = target.replace(year=int(month[3] or current.year),
                                    month=date.month, day=date.day)
            if not month[3] and target <= current:
                target = target.replace(year=current.year + 1)
        elif weekday:
            index = "mon tue wed thu fri sat sun".split().index(weekday[1].lower())
            target += timedelta(days=(index - current.weekday()) % 7)
            if target <= current:
                target += timedelta(days=7)
        elif target <= current:
            target += timedelta(days=1)
        return target.timestamp()
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return fallback
