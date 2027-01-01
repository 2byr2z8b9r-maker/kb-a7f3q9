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
import compoff

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"
TZ = timezone(timedelta(hours=8))          # 固定东八区，云上跑也不会错位
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "400"))
AHEAD_DAYS = int(os.environ.get("AHEAD_DAYS", "230"))
ALARM_MINUTES = int(os.environ.get("ALARM_MINUTES", "30"))
FETCH_TIMEOUT = float(os.environ.get("FETCH_TIMEOUT", "120"))   # 抓取整体上限（秒），超了就退出，绝不挂住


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


REFRESH_KEEP = 50          # 最近刷新页最多保留多少条记录
REFRESH_DETAIL_KEEP = 12   # 每条刷新记录里最多存多少条变动明细


def load_refreshes() -> list[dict[str, Any]]:
    path = DOCS / "refreshes.json"
    if not path.exists():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8")).get("items") or []
        return [x for x in items if isinstance(x, dict)]
    except Exception:  # noqa: BLE001
        return []


def save_refreshes(items: list[dict[str, Any]]) -> None:
    """每次运行都会重写这个文件：它是「最近刷新」折页的唯一数据源。

    和 data.json 不同，这里不做「内容没变就不写」的判断——手动刷新了但课表没变化，
    这件事本身也要留痕，否则用户点了刷新却看不到任何反馈。
    """
    path = DOCS / "refreshes.json"
    body = {"items": items[:REFRESH_KEEP]}
    path.write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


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


def _already_started(c: dict[str, Any], now: datetime) -> bool:
    """这节课是否已经开始（含进行中）。解析失败按“已开始”处理，宁可保留也不误删。"""
    try:
        return datetime.fromisoformat(c["start_at"]) <= now
    except (KeyError, TypeError, ValueError):
        return True


def merge_courses(
    old: dict[str, Any],
    fresh_rows: list[dict[str, Any]],
    now: datetime | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """把本次抓取结果和本地历史合并，未取消的历史课绝不被全量覆盖清掉。

    规则：
    - 本次抓到的课以系统最新状态为准，覆盖本地同 uid 的旧记录；
    - 旧的未取消课，源系统本次没再返回 → 只有“已经开始”的才原样保留（MIS 会定期清历史，
      不保留就丢了历史台账）；**还没开始的课不保留**，因为 MIS 里查不到就意味着这节课被撤排 /
      改排（典型：一条排课记录里删掉某个时段），继续留着会让课表凭空多出时段；
    - 旧课本次出现在已取消列表 → 转入已取消；旧的已取消本次恢复为正常 → 回正常课表；
    - 旧的已取消记录同样保留，不清空历史取消台账。
    """
    now = now or datetime.now(TZ)
    fresh_active: dict[str, Any] = {}
    fresh_cancelled: dict[str, Any] = {}
    for r in fresh_rows:
        (fresh_cancelled if r["status"] == "cancelled" else fresh_active)[r["uid"]] = r

    old_active = {c["uid"]: c for c in old.get("courses", [])}
    old_cancelled = {c["uid"]: c for c in old.get("cancelled", [])}

    active: dict[str, Any] = dict(fresh_active)
    cancelled: dict[str, Any] = dict(fresh_cancelled)

    dropped_future: list[dict[str, Any]] = []
    for uid, c in old_active.items():
        if uid in fresh_cancelled or uid in active:
            continue
        if not _already_started(c, now):
            dropped_future.append(c)
            print(f"::notice::MIS 已不再返回这节课，且它还没开始，按撤排处理移出课表："
                  f"{c.get('date')} {c.get('start')}–{c.get('end')} · {(c.get('title') or '')[:28]} · {uid}")
            continue
        kept = dict(c)
        kept["persisted"] = True
        active[uid] = kept
    if dropped_future:
        print(f"::notice::本次有 {len(dropped_future)} 节未开始却被撤排，已从课表移除")

    for uid, c in old_cancelled.items():
        if uid in fresh_active or uid in cancelled:
            continue
        kept = dict(c)
        kept["persisted"] = True
        cancelled[uid] = kept

    return active, cancelled, dropped_future


DEDUPE_FIELDS = ("title", "start_at", "end_at", "room")


def _dedupe_key(c: dict[str, Any]) -> tuple[str, str, str, str]:
    """内容键：同一节课换个 ext_id 也算同一节。时间统一到东八区再比，避免 +00:00/+08:00 写法差异。"""
    def norm_t(v: Any) -> str:
        try:
            return datetime.fromisoformat(str(v)).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")
        except (TypeError, ValueError):
            return str(v or "")

    return (
        (c.get("title") or "").strip(),
        norm_t(c.get("start_at")),
        norm_t(c.get("end_at")),
        (c.get("room") or "").strip(),
    )


def dedupe_courses(
    items: dict[str, dict[str, Any]], label: str
) -> tuple[dict[str, dict[str, Any]], int]:
    """uid 之外的兜底去重：MIS 用新 ext_id 重新返回同一节课时，折叠成一条。

    保守原则：
    - 只有「persisted 历史记录」与「本次新抓到的记录」撞同一内容键时才合并，
      保留本次新抓的那条（状态、备注更新），丢掉 persisted 那条；
    - 两条都是本次同一批抓到的（ext_id 不同）→ 不自动合并，只打印警告，避免误删真正并行的课；
    - 两条都是 persisted → 属于历史遗留重复，同样折叠成一条。

    未与任何新记录撞键的 persisted 课不受影响，历史保留逻辑照旧生效。
    """
    groups: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for c in items.values():
        groups.setdefault(_dedupe_key(c), []).append(c)

    out: dict[str, dict[str, Any]] = {}
    dropped = 0
    for key, group in groups.items():
        if len(group) == 1:
            out[group[0]["uid"]] = group[0]
            continue

        fresh = [c for c in group if not c.get("persisted")]
        kept = [c for c in group if c.get("persisted")]

        if fresh and kept:
            winner = fresh[0]
            out[winner["uid"]] = winner
            for c in group:
                if c["uid"] != winner["uid"]:
                    dropped += 1
                    print(f"::notice::[{label}] 同一节课换了 id，折叠重复："
                          f"丢 {c['uid']}（persisted）· 留 {winner['uid']} · "
                          f"{key[0][:30]} {key[1]} · {key[3][:20]}")
        elif len(fresh) > 1:
            # 同一批抓到的重复：不自动合并，只提示，避免误删真正并行的课
            for c in group:
                out[c["uid"]] = c
            print(f"::warning::[{label}] 本次抓取内部出现内容相同的 {len(fresh)} 条（未自动合并，请人工确认）："
                  f"{key[0][:30]} {key[1]} · {[c['uid'] for c in fresh]}")
        else:
            # 全是历史保留的重复：折叠成一条
            winner = kept[0]
            out[winner["uid"]] = winner
            for c in group:
                if c["uid"] != winner["uid"]:
                    dropped += 1
                    print(f"::notice::[{label}] 历史保留课重复，折叠：丢 {c['uid']} · 留 {winner['uid']} · "
                          f"{key[0][:30]} {key[1]}")

    return out, dropped


async def fetch_all() -> list[dict[str, Any]]:
    user = (os.environ.get("MIS_USER") or "").strip()
    pwd = (os.environ.get("MIS_PASS") or "").strip()
    if not user or not pwd:
        die("缺少 MIS_USER / MIS_PASS（去仓库 Settings → Secrets and variables → Actions 里加）")

    today = datetime.now(TZ).date()
    start = today - timedelta(days=LOOKBACK_DAYS)
    end = today + timedelta(days=AHEAD_DAYS)
    fetcher = offcn.OffcnFetcher({"username": user, "password": pwd})
    try:
        raw = await asyncio.wait_for(fetcher.fetch(start, end), timeout=FETCH_TIMEOUT)
    except asyncio.TimeoutError:
        die(f"抓取超过 {FETCH_TIMEOUT:.0f} 秒没结束，已中止（MIS 太慢或网络卡住）")
    print(f"抓到 {len(raw)} 节课（{start} ~ {end}），统计：{fetcher.last_stats}")
    attendance = getattr(fetcher, "attendance", []) or []
    att_err = getattr(fetcher, "attendance_error", "")
    print(f"考勤申请 {len(attendance)} 条" + (f"（抓取失败：{att_err}）" if att_err else ""))
    rows = []
    for c in raw:
        item = c.to_out()
        item["source"] = "offcn"
        item["persisted"] = False          # 本次新抓到的，供去重区分历史保留课
        rows.append(item)
    if not rows:
        die("一节课都没抓到，页面结构可能变了")
    return rows, attendance, att_err


def merge_attendance(old: list[dict], new: list[dict]) -> list[dict]:
    """把考勤申请按「申请本身」累积起来。

    MIS 的考勤申请列表只回最近一段（今天只回了 17 条，昨天还有 32 条），
    早先那几笔「调休」被挤出列表后，存休台账就找不到这笔扣减，余额会凭空变大。
    所以每次抓到的都并进历史里：同一条新的覆盖旧的（审批状态会推进），撤销的剔掉。
    """
    def key(x: dict) -> str:
        return "|".join(str(x.get(k, "")) for k in
                        ("who", "cate", "range", "days", "apply_at", "reason"))
    pool: dict[str, dict] = {}
    for x in old:
        pool[key(x)] = x
    for x in new:
        pool[key(x)] = x
    rows = [x for x in pool.values()
            if not any(w in (x.get("status") or "") for w in ("撤销", "作废", "驳回"))]
    rows.sort(key=lambda x: x.get("apply_at") or "", reverse=True)
    return rows


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    token = (os.environ.get("ICS_TOKEN") or "").strip()
    suffix = f"-{token}" if token else ""
    feed_name = f"feed{suffix}.ics"
    export_name = f"export{suffix}.ics"

    rows, attendance, att_err = asyncio.run(fetch_all())
    for r in rows:
        r.update(course_out(r))

    old = load_old()
    old_att = (old.get("attendance") or {}).get("records") or []
    if not attendance:
        attendance = old_att
        att_err = att_err or "本次未取到，沿用上次数据"
        print(f"::warning::考勤本次没抓到，沿用 data.json 里上次的 {len(attendance)} 条")
    else:
        before = len(attendance)
        attendance = merge_attendance(old_att, attendance)
        if len(attendance) > before:
            print(f"考勤历史合并：本次抓到 {before} 条，并入旧记录后 {len(attendance)} 条")
    active_map, cancelled_map, removed_future = merge_courses(old, rows, datetime.now(TZ))
    active_map, dropped_active = dedupe_courses(active_map, "正常课表")
    cancelled_map, dropped_cancelled = dedupe_courses(cancelled_map, "已取消")

    active = sorted(active_map.values(), key=lambda r: r["start_at"])
    cancelled = sorted(cancelled_map.values(), key=lambda r: r["start_at"], reverse=True)

    now = datetime.now(TZ)
    today = now.date()
    now_label = now.isoformat(timespec="seconds")

    # 安全阀：一次要撤掉大量未来课，多半是这次抓取没抓全（翻页断了/页面异常），
    # 宁可这次不写数据、报错等人看日志，也不要一次把日历清空。
    if removed_future:
        still_future = sum(1 for c in active_map.values() if not _already_started(c, now))
        if len(removed_future) >= 12 and len(removed_future) > 0.3 * (len(removed_future) + still_future):
            die(f"本次要移除 {len(removed_future)} 节「还没开始、MIS 又查不到」的课，"
                f"占未来课比例过高，疑似抓取不完整，已中止不写数据；请看日志确认")

    nxt = next((c for c in active if datetime.fromisoformat(c["start_at"]) >= now), None)
    today_courses = [c for c in active if c["date"] == today.isoformat()]

    changes = diff_changes(old, active, cancelled, now_label)
    for r in removed_future:
        changes.insert(0, {"uid": r["uid"], "change_type": "removed", "title": r.get("title") or "",
                           "detail": f"MIS 撤排 · {r.get('date')} {r.get('start')}–{r.get('end')}",
                           "at": now_label})
    if old.get("recent_changes"):
        # 保留旧的变动记录（最多 8 条），新的排前面
        keep = [c for c in old["recent_changes"] if c.get("uid") not in {n["uid"] for n in changes}]
        changes = (changes + keep)[:8]

    # 存休台账：课表产生 + 考勤调休扣减 + FIFO + 3 个月过期
    leave = compoff.build(active, attendance, today.isoformat())
    print(f"存休：可用 {leave['available']} 天｜产生 {leave['earned_total']}｜"
          f"已用 {leave['used_total']}｜过期 {leave['expired_total']}｜预计 {leave['planned_days']}")

    # 每天至少刷新一次（保证导入版日历的滚动窗口是新的，也避免 Actions 因长期无提交被停用）
    sig_src = json.dumps([[c["uid"], c["start_at"], c["end_at"], c.get("room"), c.get("title")]
                          for c in active + cancelled], ensure_ascii=False)
    sig_src += json.dumps(attendance, ensure_ascii=False, sort_keys=True)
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
        "attendance": {"records": attendance, "count": len(attendance),
                       "fetched_at": now_label, "error": att_err},
        "compoff": leave,
        "recent_changes": changes,
        "stats": {"total": len(active) + len(cancelled), "active": len(active),
                  "cancelled": len(cancelled), "persisted": sum(1 for c in active if c.get("persisted")),
                  "deduped": dropped_active + dropped_cancelled},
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

    payload["sig_day"] = sig_day
    # 存休余额会随「今天」变化（到期/新产生），所以把余额也纳入指纹，保证每天一定会重写
    unchanged = (old.get("sig_day") == sig_day
                 and (old.get("compoff") or {}).get("available") == leave["available"]
                 and (DOCS / "data.json").exists())

    # 最近刷新记录：不管有没有变化都记一条，供「我的 → 最近刷新」折页使用
    trigger = "manual" if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else "auto"
    log = load_refreshes()
    this_time = [c for c in changes if c.get("at") == now_label]
    if not log or log[0].get("at") != now_label:
        log.insert(0, {
            "at": now_label,
            "trigger": trigger,
            # 「有更新」只指课程真的增删改了；存休余额跨天导致的 sig 变化不算，
            # 否则点开这条却没有任何课可看。
            "changed": bool(this_time),
            "new_changes": len(this_time),
            # 这一次刷新具体改了哪几节：前端点开「有更新」那条就能看到，
            # 不用再去「最近变动」里翻。只留类型/标题/说明，最多 REFRESH_DETAIL_KEEP 条。
            "changes": [{"type": c.get("change_type") or "changed",
                         "title": c.get("title") or "",
                         "detail": c.get("detail") or ""} for c in this_time[:REFRESH_DETAIL_KEEP]],
            "courses": len(active),
            "cancelled": len(cancelled),
        })
    save_refreshes(log)
    print(f"刷新记录：{'手动' if trigger == 'manual' else '自动'}｜"
          f"{'课表有更新' if not unchanged else '课表无变化'}｜累计 {len(log)} 条")

    # 内容没变就不动其他文件，避免 Actions 刷空提交
    if unchanged:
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
          f"变动 {len(changes)} 条；内容重复折叠 {dropped_active + dropped_cancelled} 条")


if __name__ == "__main__":
    main()
