"""本地预览存休页：起 http.server，截今日页 / 存休页 / 日历页。"""
from __future__ import annotations

import http.server
import json
import socketserver
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1] / "docs"
OUT = Path(__file__).resolve().parents[1] / "debug"
OUT.mkdir(exist_ok=True)
PORT = 8917


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def log_message(self, *a):
        pass


srv = socketserver.TCPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{PORT}/index.html"

with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path="/usr/local/bin/chromium", args=["--no-sandbox"])
    page = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base)
    page.wait_for_timeout(900)

    # 今日页
    page.screenshot(path=str(OUT / "co-today.png"), full_page=True)

    # 存休页
    page.click('nav button[data-tab="co"]')
    page.wait_for_timeout(400)
    page.screenshot(path=str(OUT / "co-main.png"), full_page=True)
    text = page.inner_text("#main")
    print("== 存休页文本前 1500 字 ==")
    print(text[:1500])

    # 批次展开检查（DOM 级）
    summary = page.evaluate("""() => {
      const co = JSON.parse(document.querySelector('#main') ? 'null' : 'null');
      return null;
    }""")
    counts = page.evaluate("""() => ({
      batches: document.querySelectorAll('.co-item').length,
      hero: document.querySelector('.co-hero .num b')?.textContent,
      headSub: document.querySelector('#headSub')?.textContent,
    })""")
    print("\n== DOM 统计 ==", counts)

    # 日历页
    page.click('nav button[data-tab="cal"]')
    page.wait_for_timeout(500)
    page.screenshot(path=str(OUT / "co-cal.png"), full_page=True)
    dots = page.evaluate("() => document.querySelectorAll('.co-dots').length")
    print("日历里的存休标记格数:", dots)

    # 11 月日历
    page.evaluate("""() => {
      const b = document.querySelector('[data-mv="-1"]');
      b.click();
    }""")
    page.wait_for_timeout(400)
    page.screenshot(path=str(OUT / "co-cal-nov.png"), full_page=True)
    print("11 月标记格数:", page.evaluate("() => document.querySelectorAll('.co-dots').length"))

    # 点一个产生存休的日子
    page.evaluate("""() => {
      const c = document.querySelector('[data-day="2026-11-08"]');
      if (c) c.click();
    }""")
    page.wait_for_timeout(400)
    print("日详情:", page.inner_text("#sheetBody")[:400])
    page.screenshot(path=str(OUT / "co-day.png"))

    print("\nJS 错误:", errors)
    browser.close()
srv.shutdown()
print("截图已存到", OUT)