"""ICS 日历输出。

两种用途、两种参数：
1. 订阅流（/feed.ics）：给手机自带日历「订阅」用，课表一变手机自动跟；
2. 导入包（/export.ics）：生成普通事件文件，一次性导入，事件自带 VALARM 提醒
   —— 这才是手机上"必定会响"的可靠提醒通道（订阅型日历在 iOS 上不保证提醒）。

时区固定 Asia/Shanghai。中国自 1991 年后不再使用夏令时，所以用一条无 DST 的
VTIMEZONE（+0800）即可，兼容性最好。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable


CRLF = "\r\n"
TZID = "Asia/Shanghai"

VTIMEZONE = [
    "BEGIN:VTIMEZONE",
    f"TZID:{TZID}",
    "X-LIC-LOCATION:Asia/Shanghai",
    "BEGIN:STANDARD",
    "DTSTART:19700101T000000",
    "TZOFFSETFROM:+0800",
    "TZOFFSETTO:+0800",
    "TZNAME:CST",
    "END:STANDARD",
    "END:VTIMEZONE",
]


def _escape(text: Any) -> str:
    s = "" if text is None else str(text)
    return (
        s.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """RFC5545：每行不超过 75 字节，超出折行（续行以一个空格开头）。"""
    raw = line.encode("utf-8")
    if len(raw) <= 73:
        return line
    chunks: list[bytes] = []
    cur = b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > 73:
            chunks.append(cur)
            cur = b
        else:
            cur += b
    if cur:
        chunks.append(cur)
    folded = chunks[0] + b"".join(b"\r\n " + seg for seg in chunks[1:])
    return folded.decode("utf-8")


def _dt_local(value: str | datetime) -> str:
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    return dt.strftime("%Y%m%dT%H%M%S")


def _dt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sequence(course: dict[str, Any]) -> int:
    """事件版本号：内容变了就 +1，手机日历据此更新已有事件而不是重复添加。"""
    try:
        return max(0, int(course.get("seq") or 0))
    except (TypeError, ValueError):
        return 0


def build_ics(
    courses: Iterable[dict[str, Any]],
    calendar_name: str | None = None,
    alarm_minutes: int | None = None,
) -> str:
    """生成 ICS 文本。

    alarm_minutes 不为 None 时，每个事件带一个提前提醒（导入场景用）；
    订阅场景一般传 None，把提醒留给用户在日历里自己设。
    """
    cal_name = calendar_name or "我的课表"
    stamp = _dt_utc(datetime.now().astimezone())

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Doubao//Class Schedule//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(cal_name)}",
        f"X-WR-TIMEZONE:{TZID}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT30M",
        "X-PUBLISHED-TTL:PT30M",
        *VTIMEZONE,
    ]

    for c in courses:
        if c.get("status") == "cancelled":
            continue
        summary = c.get("title") or "上课"
        subject_label = "科目" if c.get("source") == "offcn" else "班级"
        desc_parts = []
        for label, key in ((subject_label, "classes"), ("教师", "teacher"), ("备注", "note")):
            if c.get(key):
                desc_parts.append(f"{label}：{c[key]}")
        if c.get("overridden"):
            desc_parts.append("（已手动调整）")

        lines += [
            "BEGIN:VEVENT",
            f"UID:{c['uid']}@class-schedule",
            f"DTSTAMP:{stamp}",
            f"SEQUENCE:{_sequence(c)}",
            f"DTSTART;TZID={TZID}:{_dt_local(c['start_at'])}",
            f"DTEND;TZID={TZID}:{_dt_local(c['end_at'])}",
            f"SUMMARY:{_escape(summary)}",
            f"LOCATION:{_escape(c.get('room') or c.get('campus') or '')}",
            f"DESCRIPTION:{_escape(CRLF.join(desc_parts))}" if desc_parts else "DESCRIPTION:",
            "TRANSP:OPAQUE",
            f"STATUS:{'CONFIRMED' if c.get('status') != 'cancelled' else 'CANCELLED'}",
        ]
        if alarm_minutes is not None:
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_escape(summary)} 即将开始",
                f"TRIGGER:-PT{int(alarm_minutes)}M",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")
    return CRLF.join(_fold(line) for line in lines) + CRLF


def build_daily_ics(courses: Iterable[dict[str, Any]], day: datetime.date) -> str:
    start = datetime.combine(day, datetime.min.time()).astimezone()
    end = start + timedelta(days=1)
    picked = []
    for c in courses:
        dt = datetime.fromisoformat(c["start_at"])
        if start <= dt < end:
            picked.append(c)
    return build_ics(picked, calendar_name=f"课表 {day.isoformat()}")
