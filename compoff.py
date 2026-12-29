"""存休（调休）台账引擎。

口径（已和本人核对，2026-12-29 余额 4.5 天、2027-01 两天批完 6.5 天）：

产生
    休息日（周末 / 法定节假日，调休上班日不算）当天有未取消的课 → 产生 1 天存休。
    一天只记一次，不按节数叠加（11-21 上 4 节也是 1 天）。
    只统计 LEDGER_START 起的日子；更早的存休已另行结算，不进这本台账。
    还没到的休息日有课 → 只算「预计」，不进可用余额。

使用
    MIS 考勤申请里类别为「调休」且已审批完成的申请 → 按 0.5 / 1 天扣减。
    扣减顺序 FIFO：先消耗最早产生、且当时还没过期的那一笔。
    申请区间可能跨天（11-07 上午 至 11-08 下午），按每天覆盖的时段拆成 0.5 / 1 天。

过期
    每笔存休自产生日起保留 3 个自然月，到期日当天 24:00 作废。
    例如 2026-10-11 产生 → 2027-01-11 到期，2027-01-12 起不可用。
    到期日落在没有对应日的月份（11-29 + 3 个月 = 02-29）→ 取该月最后一天。
    过期但还没用掉的部分单独记为「已过期」，不再计入可用余额。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

LEDGER_START = "2026-10-11"      # 台账起点：此后的存休按课表自动推算
EXPIRE_MONTHS = 3

# 手工补录：台账起点之前产生、且早就过期作废的存休（本人核对，共 5 天）
# 这些不进可用余额，只在「已过期」里单独列出
LEGACY_EXPIRED = [
    ("2025-12-27", 1.0),
    ("2026-01-25", 1.0),
    ("2026-01-31", 1.0),
    ("2026-02-01", 1.0),
    ("2026-02-07", 1.0),
]

# 与前端 HOLI_RANGES / MAKEUP 保持一致（国务院办公厅节假日安排）
HOLI_RANGES = [
    ("2026-01-01", "2026-01-03", "元旦"),
    ("2026-02-15", "2026-02-23", "春节"),
    ("2026-04-04", "2026-04-06", "清明"),
    ("2026-05-01", "2026-05-05", "劳动节"),
    ("2026-06-19", "2026-06-21", "端午"),
    ("2026-09-25", "2026-09-27", "中秋"),
    ("2026-10-01", "2026-10-07", "国庆"),
    ("2027-01-01", "2027-01-03", "元旦"),
    ("2027-02-05", "2027-02-13", "春节"),
    ("2027-04-03", "2027-04-05", "清明"),
    ("2027-05-01", "2027-05-05", "劳动节"),
    ("2027-06-09", "2027-06-09", "端午"),
    ("2027-09-15", "2027-09-15", "中秋"),
    ("2027-10-01", "2027-10-07", "国庆"),
]
MAKEUP = {
    "2026-01-04", "2026-02-14", "2026-02-28", "2026-05-09", "2026-09-20", "2026-10-10",
    "2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09",
}
HOLI: dict[str, str] = {}
for _a, _b, _n in HOLI_RANGES:
    _d = date.fromisoformat(_a)
    while _d.isoformat() <= _b:
        HOLI[_d.isoformat()] = _n
        _d += timedelta(days=1)

USE_CATE = "调休"
RANGE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(上午|下午)\s*至\s*(\d{4}-\d{2}-\d{2})(上午|下午)")
MONTH_LAST = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def day_kind(key: str) -> str:
    """work 工作日 / off 周末 / holi 法定节假日 / makeup 调休上班"""
    if key in MAKEUP:
        return "makeup"
    if key in HOLI:
        return "holi"
    return "off" if date.fromisoformat(key).weekday() >= 5 else "work"


def is_rest(key: str) -> bool:
    return day_kind(key) in ("off", "holi")


def rest_label(key: str) -> str:
    return HOLI.get(key) or ("周末" if is_rest(key) else "")


def expire_on(earned: date) -> date:
    """产生日 + 3 个自然月，没有对应日取该月最后一天"""
    m = earned.month - 1 + EXPIRE_MONTHS
    y, mo = earned.year + m // 12, m % 12 + 1
    last = MONTH_LAST[mo - 1] + (1 if mo == 2 and y % 4 == 0 and (y % 100 or y % 400 == 0) else 0)
    return date(y, mo, min(earned.day, last))


def split_range(text: str) -> dict[str, float]:
    """「2026-11-07上午 至 2026-11-08下午」→ {日期: 天数}"""
    m = RANGE_RE.search(text or "")
    if not m:
        return {}
    d1s, n1, d2s, n2 = m.groups()
    d1, d2 = date.fromisoformat(d1s), date.fromisoformat(d2s)
    out: dict[str, float] = {}
    if d1 == d2:
        out[d1s] = 1.0 if (n1 == "上午" and n2 == "下午") else 0.5
        return out
    out[d1s] = 1.0 if n1 == "上午" else 0.5
    d = d1 + timedelta(days=1)
    while d < d2:
        out[d.isoformat()] = 1.0
        d += timedelta(days=1)
    out[d2s] = 1.0 if n2 == "下午" else 0.5
    return out


def build(courses: list[dict[str, Any]], attendance: list[dict[str, Any]],
          today: str, ledger_start: str = LEDGER_START) -> dict[str, Any]:
    """返回前端直接渲染的存休台账。today 为 YYYY-MM-DD。"""
    t = date.fromisoformat(today)

    # ---------- 1. 课表按天归集，休息日有课 = 一笔存休
    by_day: dict[str, list[dict[str, Any]]] = {}
    for c in courses:
        if c.get("status") == "cancelled":
            continue
        key = (c.get("date") or str(c.get("start_at") or "")[:10])
        if key:
            by_day.setdefault(key, []).append(c)

    batches: list[dict[str, Any]] = []
    planned: list[dict[str, Any]] = []
    for key in sorted(by_day):
        if key < ledger_start or not is_rest(key):
            continue
        day_courses = sorted(by_day[key], key=lambda c: str(c.get("start_at")))
        first, last = day_courses[0], day_courses[-1]
        place = ""
        for c in day_courses:
            if c.get("room") or c.get("campus"):
                place = c.get("room") or c.get("campus") or ""
                break
        info = {
            "date": key, "label": rest_label(key), "place": place,
            "sessions": len(day_courses),
            "span": f"{str(first.get('start') or first.get('start_at', '')[11:16])}–"
                    f"{str(last.get('end') or last.get('end_at', '')[11:16])}",
            "titles": sorted({c.get("title", "") for c in day_courses})[:2],
        }
        if key > today:
            planned.append({**info, "days": 1.0})
            continue
        exp = expire_on(date.fromisoformat(key))
        batches.append({
            **info,
            "id": key, "earned": 1.0, "remaining": 1.0,
            "expires_on": exp.isoformat(),
            "expired": 0.0, "uses": [], "status": "open",
        })

    # ---------- 2. 调休申请 → 使用事件（含跨天拆分）
    uses: list[dict[str, Any]] = []
    pending_use: list[dict[str, Any]] = []
    for rec in attendance or []:
        if rec.get("cate") != USE_CATE:
            continue
        parts = split_range(rec.get("range", ""))
        if not parts:
            continue
        approved = "审批完成" in (rec.get("status") or "")
        for key, days in sorted(parts.items()):
            item = {"date": key, "days": days, "reason": rec.get("reason", ""),
                    "range": rec.get("range", ""), "status": rec.get("status", "")}
            if not approved:
                pending_use.append(item)
            elif key <= today:
                uses.append(item)
    uses.sort(key=lambda u: u["date"])

    # ---------- 3. FIFO 消耗 + 到期作废（按时间顺序走一遍）
    def settle_expired(upto: str) -> None:
        """把 upto 当天之前已到期的批次剩余部分记为过期"""
        for b in batches:
            if b["remaining"] <= 0:
                continue
            if b["expires_on"] < upto:          # 到期日次日 0 点起不可用
                b["expired"] += b["remaining"]
                b["remaining"] = 0.0

    ledger: list[dict[str, Any]] = []
    for b in batches:
        ledger.append({"date": b["date"], "kind": "earn", "days": b["earned"],
                       "label": b["label"], "place": b["place"], "ref": b["id"]})
    for u in uses:
        settle_expired(u["date"])
        left = u["days"]
        taken: list[dict[str, Any]] = []
        for b in batches:                        # batches 已按日期升序 → FIFO
            if left <= 0:
                break
            if b["remaining"] <= 0 or b["expires_on"] < u["date"]:
                continue
            take = min(b["remaining"], left)
            b["remaining"] = round(b["remaining"] - take, 2)
            left = round(left - take, 2)
            taken.append({"batch": b["id"], "days": take,
                          "earned_date": b["date"], "label": b["label"]})
            b["uses"].append({"date": u["date"], "days": take, "reason": u["reason"]})
        u["taken"] = taken
        u["uncovered"] = left                    # 余额不够还硬休的部分（透支）
        ledger.append({"date": u["date"], "kind": "use", "days": u["days"],
                       "reason": u["reason"], "taken": taken, "uncovered": left})

    settle_expired(today)   # 结算到今天：到期日早于今天才算过期（到期日当天仍可用）

    for b in batches:
        b["remaining"] = round(b["remaining"], 2)
        if b["remaining"] <= 0 and b["expired"] > 0:
            b["status"] = "expired" if not b["uses"] else "used_expired"
        elif b["remaining"] <= 0:
            b["status"] = "used"
        elif b["expired"] > 0:
            b["status"] = "partial_expired"
        elif b["expires_on"] <= today:
            b["status"] = "expired"
        else:
            b["status"] = "open"
        b["used"] = round(b["earned"] - b["remaining"] - b["expired"], 2)
        b["days_to_expire"] = (date.fromisoformat(b["expires_on"]) - t).days

    # 手工补录的历史过期存休：单独一组，只计入「已过期」，不参与 FIFO、不进流水
    legacy = []
    for key, days in LEGACY_EXPIRED:
        legacy.append({
            "date": key, "label": rest_label(key), "days": days,
            "expires_on": expire_on(date.fromisoformat(key)).isoformat(),
            "legacy": True, "status": "expired",
        })

    available = round(sum(b["remaining"] for b in batches), 2)
    used_total = round(sum(u["days"] for u in uses), 2)
    legacy_expired_total = round(sum(x["days"] for x in legacy), 2)
    expired_total = round(sum(b["expired"] for b in batches) + legacy_expired_total, 2)
    earned_total = round(sum(b["earned"] for b in batches), 2)
    uncovered = round(sum(u["uncovered"] for u in uses), 2)
    soon = [b for b in batches if b["remaining"] > 0 and 0 <= b["days_to_expire"] <= 14]

    ledger.sort(key=lambda e: (e["date"], 0 if e["kind"] == "earn" else 1))
    for e in ledger:
        e.pop("ref", None)
    # 流水余额按「累计产生 − 累计使用 − 累计过期」逐日滚动，便于人读
    running = 0.0
    flow = []
    exp_events = []
    for b in batches:
        if b["expired"] > 0:
            exp_events.append({"date": b["expires_on"], "kind": "expire",
                               "days": b["expired"], "earned_date": b["date"],
                               "label": b["label"]})
    merged = sorted(ledger + exp_events, key=lambda e: (e["date"], {"earn": 0, "use": 1, "expire": 2}[e["kind"]]))
    for e in merged:
        running = round(running + (e["days"] if e["kind"] == "earn" else -e["days"]), 2)
        flow.append({**e, "balance": running})

    return {
        "as_of": today,
        "ledger_start": ledger_start,
        "expire_months": EXPIRE_MONTHS,
        "available": available,
        "earned_total": earned_total,
        "used_total": used_total,
        "expired_total": expired_total,
        "legacy_expired_total": legacy_expired_total,
        "uncovered": uncovered,
        "planned": planned,
        "planned_days": round(sum(p["days"] for p in planned), 2),
        "pending_use": pending_use,
        "expiring_soon": [{"date": b["date"], "remaining": b["remaining"],
                           "expires_on": b["expires_on"], "days_to_expire": b["days_to_expire"]}
                          for b in soon],
        "batches": batches,
        "legacy_expired": legacy,
        "uses": uses,
        "flow": flow,
        "attendance_count": len(attendance or []),
    }


if __name__ == "__main__":          # 直接跑：用 docs/data.json 试算
    root = Path(__file__).resolve().parent
    d = json.loads((root / "docs" / "data.json").read_text(encoding="utf-8"))
    out = build(d.get("courses", []), (d.get("attendance") or {}).get("records", []),
                d.get("today") or date.today().isoformat())
    (root / "docs" / "compoff.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"可用 {out['available']} 天｜产生 {out['earned_total']}｜已用 {out['used_total']}｜"
          f"过期 {out['expired_total']}｜预计 {out['planned_days']}｜透支 {out['uncovered']}")