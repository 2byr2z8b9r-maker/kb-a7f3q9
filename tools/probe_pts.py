"""临时诊断：把 MIS 列表里「莆田 / 12-26~12-28」那几条的原始授课时间字符串原样打印。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import offcn  # noqa: E402

user = (os.environ.get("MIS_USER") or "").strip()
pwd = (os.environ.get("MIS_PASS") or "").strip()
print("MIS_USER 长度", len(user), "| MIS_PASS 长度", len(pwd))

f = offcn.OffcnFetcher({"username": user, "password": pwd})
import httpx  # noqa: E402

with httpx.Client(headers={"User-Agent": offcn.UA}, follow_redirects=True, timeout=30) as client:
    f._ensure_login(client)
    print("登录成功")
    for kind, path in offcn.LISTS.items():
        rows = f._collect(client, path)
        print(f"\n===== 列表 {kind} ({path}) 共 {len(rows)} 条 =====")
        for r in rows:
            name = r["class_name"]
            hit = ("莆田" in name) or ("联通" in name)
            if not hit:
                continue
            print(f"\n--- {kind} ---")
            print("班级：", name)
            print("人数：", r.get("people"), "| 科目：", r.get("subject"))
            print("天数：", r.get("days"), "| 地区：", r.get("region"))
            print("原始授课时间（原样）：")
            print(repr(r.get("raw_time")))
            print("解析出的时段：")
            for d, a, b in r.get("times") or []:
                print("   ", d.isoformat(), a.strftime("%H:%M"), "-", b.strftime("%H:%M"))
            print("讲师：", (r.get("teacher") or "")[:20])
