"""把中公 MIS 的课表抓下来，生成纯静态文件（GitHub Actions 定时跑这个）。

产物全部落在 docs/ 里，由 GitHub Pages 直接托管，不需要任何服务器：
    docs/data.json              前端读的唯一数据源（今日 / 日历 / 已取消）
    docs/feed-<token>.ics       订阅用（手机日历「添加已订阅的日历」）
    docs/export-<token>.ics     导入用（每个事件带提前提醒，iOS 上最可靠）

环境变量（在仓库 Secrets 里配）：
    MIS_USER / MIS_PASS         中公 MIS 的账号密码
    ICS_TOKEN                   可选，给 .ics 网址加一段随机串，不好猜
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import offcn
import ics

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"
TZ = timezone(timedelta(hours=8))          # 固定东八区，云上跑也不会错位
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "400"))
AHEAD_DAYS = int(os.environ.get("AHEAD_DAYS", "230"))
ALARM_MINUTES = int(os.environ.get("ALARM_MINUTES", "30"))


def die(msg: str) -> None:
    print(f"::error::{msg}")
    sys.exit(1)


def course_out(c: dict[str, Any]) -> dict[str, Any]:
    """前端直接渲染的结构，字段和服务器版保持一字不差。"""
    begin = datetime.fromisoformat(c["start_at"])
    end = datetime.fromisoformat(c["end_at"])
    return {
        **{k: c.get(k) for k in
           ("uid", "title", "teacher", "room", "campus", "classes", "note", "status", "source")},
        "overridden": [],
        "start_at": c["start_at"],
        "end_at": c["end_at"],
        "date": begin.date().isoformat(),
        "start": begin.strftime("%H:%M"),
        "end": end.strftime("%H:%M"),
        "weekday": begin.isoweekday() - 1,
    }


def load_old() -> dict[str, Any]:
    path = DOCS / "data.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def diff_changes(old: dict[str, Any], new_courses: list[dict[str, Any]],
                 new_cancelled: list[dict[str, Any]], now_label: str) -> list[dict[str, Any]]:
    """和上一次的 data.json 比对，得出「最近变动」，前端直接用。"""
    old_all = {c["uid"]: c for c in old.get("courses", []) + old.get("cancelled", [])}
    if not old_all:
        return []                      # 第一次跑，别把 161 节全记成"新增"
    changes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in new_courses:
        seen.add(c["uid"])
        before = old_all.get(c["uid"])
        if not before:
            changes.append({"uid": c["uid"], "change_type": "new", "title": c["title"],
                            "detail": f"新增 · {c['date']} {c['start']}–{c['end']} · {c.get('room') or ''}".strip(" ·"),
                            "at": now_label})
            continue
        bits = []
        if (before.get("start_at"), before.get("end_at")) != (c["start_at"], c["end_at"]):
            bits.append(f"时间 {before.get('date')} {before.get('start')} → {c['date']} {c['start']}")
        if (before.get("room") or "") != (c.get("room") or ""):
            bits.append(f"教室 {before.get('room') or '－'} → {c.get('room') or '－'}")
        if (before.get("teacher") or "") != (c.get("teacher") or ""):
            bits.append(f"教师 {before.get('teacher') or '－'} → {c.get('teacher') or '－'}")
        if (before.get("title") or "") != (c.get("title") or ""):
            bits.append(f"课程 {before.get('title')} → {c.get('title')}")
        if bits:
            changes.append({"uid": c["uid"], "change_type": "changed", "title": c["title"],
                            "detail": "；".join(bits), "at": now_label})
    for c in new_cancelled:
        before = old_all.get(c["uid"])
        if before and before.get("status") != "cancelled":
            changes.append({"uid": c["uid"], "change_type": "cancelled", "title": c["title"],
                            "detail": f"停课/取消 · {c['date']} {c['start']}", "at": now_label})
        elif not before:
            changes.append({"uid": c["uid"], "change_type": "cancelled", "title": c["title"],
                            "detail": f"新增的已取消课 · {c['date']} {c['start']}", "at": now_label})
    return changes


def merge_courses(
    old: dict[str, Any],
    fresh_rows: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """把本次抓取结果和本地历史合并，未取消的历史课绝不被全量覆盖清掉。

    规则：
    - 本次抓到的课以系统最新状态为准，覆盖本地同 uid 的旧记录；
    - 旧的未取消课，源系统本次没再返回（已被 MIS 定期清掉或翻页漏出），原样保留；
    - 旧课本次出现在已取消列表 → 转入已取消；旧的已取消本次恢复为正常 → 回正常课表；
    - 旧的已取消记录同样保留，不清空历史取消台账。
    """
    fresh_active: dict[str, Any] = {}
    fresh_cancelled: dict[str, Any] = {}
    for r in fresh_rows:
        (fresh_cancelled if r["status"] == "cancelled" else fresh_active)[r["uid"]] = r

    old_active = {c["uid"]: c for c in old.get("courses", [])}
    old_cancelled = {c["uid"]: c for c in old.get("cancelled", [])}

    active: dict[str, Any] = dict(fresh_active)
    cancelled: dict[str, Any] = dict(fresh_cancelled)

    for uid, c in old_active.items():
        if uid in fresh_cancelled or uid in active:
            continue
        kept = dict(c)
        kept["persisted"] = True
        active[uid] = kept

    for uid, c in old_cancelled.items():
        if uid in fresh_active or uid in cancelled:
            continue
        kept = dict(c)
        kept["persisted"] = True
        cancelled[uid] = kept

    return active, cancelled


async def fetch_all() -> list[dict[str, Any]]:
    user = (os.environ.get("MIS_USER") or "").strip()
    pwd = (os.environ.get("MIS_PASS") or "").strip()
    if not user or not pwd:
        die("缺少 MIS_USER / MIS_PASS（去仓库 Settings → Secrets and variables → Actions 里加）")

    today = datetime.now(TZ).date()
    start = today - timedelta(days=LOOKBACK_DAYS)
    end = today + timedelta(days=AHEAD_DAYS)
    fetcher = offcn.OffcnFetcher({"username": user, "password": pwd})
    raw = await fetcher.fetch(start, end)
    print(f"抓到 {len(raw)} 节课（{start} ~ {end}），统计：{fetcher.last_stats}")
    rows = []
    for c in raw:
        item = c.to_out()
        item["source"] = "offcn"
        rows.append(item)
    if not rows:
        die("一节课都没抓到，页面结构可能变了")
    return rows


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    token = (os.environ.get("ICS_TOKEN") or "").strip()
    suffix = f"-{token}" if token else ""
    feed_name = f"feed{suffix}.ics"
    export_name = f"export{suffix}.ics"

    rows = asyncio.run(fetch_all())
    for r in rows:
        r.update(course_out(r))

    old = load_old()
    active_map, cancelled_map = merge_courses(old, rows)

    active = sorted(active_map.values(), key=lambda r: r["start_at"])
    cancelled = sorted(cancelled_map.values(), key=lambda r: r["start_at"], reverse=True)

    now = datetime.now(TZ)
    today = now.date()
    now_label = now.isoformat(timespec="seconds")

    nxt = next((c for c in active if datetime.fromisoformat(c["start_at"]) >= now), None)
    today_courses = [c for c in active if c["date"] == today.isoformat()]

    changes = diff_changes(old, active, cancelled, now_label)
    if old.get("recent_changes"):
        # 保留旧的变动记录（最多 8 条），新的排前面
        keep = [c for c in old["recent_changes"] if c.get("uid") not in {n["uid"] for n in changes}]
        changes = (changes + keep)[:8]

    # 每天至少刷新一次（保证导入版日历的滚动窗口是新的，也避免 Actions 因长期无提交被停用）
    sig_src = json.dumps([[c["uid"], c["start_at"], c["end_at"], c.get("room"), c.get("title")]
                          for c in active + cancelled], ensure_ascii=False)
    sig = hashlib.sha1(sig_src.encode("utf-8")).hexdigest()[:16]
    sig_day = hashlib.sha1(f"{sig}|{today}".encode()).hexdigest()[:16]

    payload = {
        "generated_at": now_label,
        "today": today.isoformat(),
        "next": nxt,
        "today_courses": today_courses,
        "courses": active,
        "cancelled": cancelled,
        "cancelled_count": len(cancelled),
        "recent_changes": changes,
        "stats": {"total": len(active) + len(cancelled), "active": len(active),
                  "cancelled": len(cancelled), "persisted": sum(1 for c in active if c.get("persisted"))},
        "last_sync": {
            "started_at": now_label,
            "finished_at": now_label,
            "status": "ok",
            "message": f"共 {len(active) + len(cancelled)} 节课（本次抓取 {len(rows)}）",
        },
        "adapter": "offcn",
        "reminder_minutes": ALARM_MINUTES,
        "feed_file": feed_name,
        "export_file": export_name,
        "feed_token": "",
        "vapid_public_key": "",
        "auth": False,
        "sig": sig,
    }

    # 内容没变就不动任何文件，避免 Actions 每半小时刷一条空提交
    payload["sig_day"] = sig_day
    if old.get("sig_day") == sig_day and (DOCS / "data.json").exists():
        print(f"课表没有变化（{len(active)} 节正常 / {len(cancelled)} 节已取消），不重复提交")
        print("::notice::课表无变化，本次跳过提交")
        return

    # ---------------------------------------------------------------- ICS
    feed_courses = [c for c in active
                    if today - timedelta(days=14) <= datetime.fromisoformat(c["start_at"]).date()
                    <= today + timedelta(days=180)]
    feed_body = ics.build_ics(feed_courses, calendar_name="我的课表")
    export_courses = [c for c in active
                      if today <= datetime.fromisoformat(c["start_at"]).date()
                      <= today + timedelta(weeks=26)]
    export_body = ics.build_ics(export_courses, calendar_name="我的课表（提醒版）",
                                alarm_minutes=ALARM_MINUTES)

    for stale in DOCS.glob("feed*.ics"):
        if stale.name != feed_name:
            stale.unlink()
    for stale in DOCS.glob("export*.ics"):
        if stale.name != export_name:
            stale.unlink()

    (DOCS / feed_name).write_bytes(feed_body.encode("utf-8"))
    (DOCS / export_name).write_bytes(export_body.encode("utf-8"))

    (DOCS / "data.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    (DOCS / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")

    persisted = sum(1 for c in active if c.get("persisted"))
    print(f"已生成：正常 {len(active)} 节（其中历史保留 {persisted}）/ 已取消 {len(cancelled)} 节；"
          f"订阅 {len(feed_courses)} 事件、导入 {len(export_courses)} 事件；"
          f"变动 {len(changes)} 条")


if __name__ == "__main__":
    main()
