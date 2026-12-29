"""存休引擎自测：python3 tools/test_compoff.py（只用标准库）。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import compoff  # noqa: E402


def course(day: str, title: str = "申论") -> dict:
    return {"uid": f"u{day}{title}", "title": title, "date": day,
            "start_at": f"{day}T09:00:00+08:00", "end_at": f"{day}T17:00:00+08:00",
            "start": "09:00", "end": "17:00", "room": "福建厦门市厦门", "status": "active"}


def use(day: str, days: str = "1 天", node: str = "下午", status: str = "审批完成") -> dict:
    return {"cate": "调休", "range": f"{day}上午 至 {day}{node}", "days": days,
            "reason": "无课休息", "status": status, "who": "黄文炜", "apply_at": day}


class TestCompoff(unittest.TestCase):
    def test_expire_three_months(self):
        """10-11 产生、1-11 到期；1-12 看就过期"""
        out = compoff.build([course("2026-10-11")], [], "2027-01-12")
        self.assertEqual(out["available"], 0)
        # expired_total 含手工补录的 5 天历史过期，这里只看课表推出的部分
        self.assertEqual(out["expired_total"] - out["legacy_expired_total"], 1)
        self.assertEqual(out["batches"][0]["expires_on"], "2027-01-11")
        self.assertEqual(out["batches"][0]["status"], "expired")

    def test_not_expired_on_due_day(self):
        """到期日当天仍可用"""
        out = compoff.build([course("2026-10-11")], [], "2027-01-11")
        self.assertEqual(out["available"], 1)
        self.assertEqual(out["expired_total"] - out["legacy_expired_total"], 0)

    def test_fifo_and_expiry_together(self):
        """老批次过期后，新的调休只能扣新批次"""
        courses = [course("2026-10-11"), course("2026-12-05")]
        out = compoff.build(courses, [use("2027-01-12")], "2027-01-13")
        self.assertEqual(out["available"], 0)
        self.assertEqual(out["expired_total"] - out["legacy_expired_total"], 1)
        old, new = out["batches"]
        self.assertEqual(old["status"], "expired")
        self.assertEqual(old["used"], 0)
        self.assertEqual(new["used"], 1)

    def test_month_end_expiry(self):
        """11-29 + 3 个月 → 次年 2 月最后一天"""
        self.assertEqual(compoff.expire_on(compoff.date(2026, 11, 29)).isoformat(), "2027-02-28")
        self.assertEqual(compoff.expire_on(compoff.date(2026, 11, 30)).isoformat(), "2027-02-28")
        self.assertEqual(compoff.expire_on(compoff.date(2027, 11, 29)).isoformat(), "2028-02-29")

    def test_fifo_order(self):
        """先消耗最早产生的那一笔，一笔不够就接着扣下一笔"""
        courses = [course("2026-10-11"), course("2026-10-17"), course("2026-12-05")]
        att = [use("2026-11-16"), use("2026-11-17", days="0.5 天", node="上午")]
        out = compoff.build(courses, att, "2026-11-18")
        self.assertEqual(out["available"], 0.5)   # 12-05 还没到，只算「预计」
        self.assertEqual(out["batches"][0]["remaining"], 0)
        self.assertEqual(out["batches"][1]["remaining"], 0.5)
        self.assertEqual(out["uses"][0]["taken"],
                         [{"batch": "2026-10-11", "days": 1.0, "earned_date": "2026-10-11", "label": "周末"}])
        self.assertEqual(out["uses"][1]["taken"][0]["batch"], "2026-10-17")
        self.assertEqual(out["uses"][1]["taken"][0]["days"], 0.5)

    def test_fifo_across_batches(self):
        """一次用 1.5 天：先扣光最早那笔，再扣下一笔半天"""
        courses = [course("2026-10-11"), course("2026-10-17")]
        att = [{"cate": "调休", "range": "2026-11-16上午 至 2026-11-17上午", "days": "1.5 天",
                "reason": "无课休息", "status": "审批完成", "who": "x", "apply_at": "x"}]
        out = compoff.build(courses, att, "2026-11-18")
        self.assertEqual(out["available"], 0.5)
        self.assertEqual(out["used_total"], 1.5)
        self.assertEqual(out["batches"][0]["remaining"], 0)
        self.assertEqual(out["batches"][1]["remaining"], 0.5)
        self.assertEqual(out["batches"][1]["uses"][0]["days"], 0.5)

    def test_workday_no_earn(self):
        """工作日上课不产生存休；调休上班的周末也不算"""
        out = compoff.build([course("2026-12-29"), course("2026-10-10")], [], "2026-12-29")
        self.assertEqual(out["earned_total"], 0)
        self.assertEqual(out["available"], 0)

    def test_one_day_one_batch(self):
        """同一天上 4 节也只算 1 天"""
        cs = [dict(course("2026-11-21"), uid=f"u{i}") for i in range(4)]
        out = compoff.build(cs, [], "2026-11-22")
        self.assertEqual(out["earned_total"], 1)
        self.assertEqual(out["batches"][0]["sessions"], 4)

    def test_pending_use_not_counted(self):
        """待审批的调休不扣余额"""
        out = compoff.build([course("2026-12-05")], [use("2026-12-18", status="林豪妹 待审")], "2026-12-29")
        self.assertEqual(out["available"], 1)
        self.assertEqual(out["used_total"], 0)
        self.assertEqual(len(out["pending_use"]), 1)

    def test_cancelled_course_no_earn(self):
        c = dict(course("2026-12-05"), status="cancelled")
        out = compoff.build([c], [], "2026-12-29")
        self.assertEqual(out["earned_total"], 0)

    def test_future_rest_day_is_planned(self):
        """未来的休息日有课 → 预计，不进余额"""
        out = compoff.build([course("2027-01-09"), course("2027-01-10")], [], "2026-12-29")
        self.assertEqual(out["available"], 0)
        self.assertEqual(out["planned_days"], 2)

    def test_split_range(self):
        self.assertEqual(compoff.split_range("2026-11-07上午 至 2026-11-08下午"),
                         {"2026-11-07": 1.0, "2026-11-08": 1.0})
        self.assertEqual(compoff.split_range("2026-12-07上午 至 2026-12-10上午"),
                         {"2026-12-07": 1.0, "2026-12-08": 1.0, "2026-12-09": 1.0, "2026-12-10": 0.5})
        self.assertEqual(compoff.split_range("2026-12-10下午 至 2026-12-10下午"), {"2026-12-10": 0.5})

    def test_holiday_earn(self):
        """法定节假日有课也产生存休"""
        out = compoff.build([course("2027-01-01")], [], "2027-01-02")
        self.assertEqual(out["earned_total"], 1)
        self.assertEqual(out["batches"][0]["label"], "元旦")

    def test_overdraft_flag(self):
        """余额不够还休了 → 记透支，余额不为负"""
        out = compoff.build([course("2026-12-05")], [use("2026-12-18"), use("2026-12-21")], "2026-12-29")
        self.assertEqual(out["available"], 0)
        self.assertEqual(out["uncovered"], 1)

    def test_real_data_balance(self):
        """真实快照：2026-12-29 可用 4.5 天，1 月两天预计 2 天"""
        live = Path("/tmp/live-data.json")
        fixture = ROOT.parent / "fixture_attendance.json"
        if not live.exists() or not fixture.exists():
            self.skipTest("没有真实快照")
        d = json.loads(live.read_text(encoding="utf-8"))
        att = json.loads(fixture.read_text(encoding="utf-8"))["records"]
        out = compoff.build(d["courses"], att, "2026-12-29")
        self.assertEqual(out["available"], 4.5)
        self.assertEqual(out["earned_total"], 12)
        self.assertEqual(out["used_total"], 7.5)
        self.assertEqual(out["planned_days"], 2)
        # 11-08 用完、11-21 用完、11-22 剩 0.5（与本人最初口述一致）
        b = {x["date"]: x for x in out["batches"]}
        self.assertEqual(b["2026-11-08"]["remaining"], 0)
        self.assertEqual(b["2026-11-21"]["remaining"], 0)
        self.assertEqual(b["2026-11-22"]["remaining"], 0.5)


    def test_legacy_expired_five_days(self):
        """手工补录的 5 天历史存休：只进「已过期」，不占可用余额"""
        out = compoff.build([], [], "2026-12-29")
        self.assertEqual(out["legacy_expired_total"], 5)
        self.assertEqual(out["expired_total"], 5)
        self.assertEqual(out["available"], 0)
        self.assertEqual([x["date"] for x in out["legacy_expired"]],
                         ["2025-12-27", "2026-01-25", "2026-01-31", "2026-02-01", "2026-02-07"])
        self.assertFalse(any(f["kind"] == "expire" for f in out["flow"]))

if __name__ == "__main__":
    unittest.main(verbosity=2)