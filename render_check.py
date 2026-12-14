"""本地验收：起一个静态服务器，用 Edge 把四个页面跑一遍，出截图、收集控制台报错。

    .venv\\Scripts\\python.exe tools\\render_check.py
"""
from __future__ import annotations

import contextlib
import http.server
import socketserver
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SHOTS = ROOT / "debug"
PORT = 8899


def serve():
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(DOCS), **k)  # noqa: E731
    socketserver.TCPServer.allow_reuse_address = True
    httpd = socketserver.TCPServer(("127.0.0.1", PORT), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main() -> None:
    SHOTS.mkdir(exist_ok=True)
    httpd = serve()
    problems: list[str] = []
    texts: dict[str, str] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 390, "height": 844},
                                device_scale_factor=3, is_mobile=True, has_touch=True)
        page.on("console", lambda m: problems.append(f"[{m.type}] {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"[pageerror] {e}"))

        page.goto(f"http://127.0.0.1:{PORT}/index.html", wait_until="networkidle")
        page.wait_for_timeout(600)
        texts["today"] = page.inner_text("#main")
        page.screenshot(path=str(SHOTS / "g-today.png"))

        page.click('nav button[data-tab="cal"]')
        page.wait_for_timeout(700)
        texts["calendar"] = page.inner_text("#main")
        page.screenshot(path=str(SHOTS / "g-calendar.png"))

        # 点 15 号看当天抽屉（找第一个有课的格子）
        cells = page.query_selector_all(".cal-grid .cell.has")
        if cells:
            cells[min(10, len(cells) - 1)].click()
            page.wait_for_timeout(500)
            texts["calendar-day"] = page.inner_text("#sheetBody")
            page.screenshot(path=str(SHOTS / "g-calendar-day.png"))
            page.evaluate("showSheet(false)")

        page.click('nav button[data-tab="cx"]')
        page.wait_for_timeout(600)
        texts["cancelled"] = page.inner_text("#main")
        page.screenshot(path=str(SHOTS / "g-cancelled.png"))

        page.click('nav button[data-tab="me"]')
        page.wait_for_timeout(500)
        texts["me"] = page.inner_text("#main")
        page.screenshot(path=str(SHOTS / "g-me.png"))

        # 详情抽屉（回今日页点第一节课）
        page.click('nav button[data-tab="today"]')
        page.wait_for_timeout(500)
        item = page.query_selector(".item")
        if item:
            item.click()
            page.wait_for_timeout(500)
            texts["detail"] = page.inner_text("#sheetBody")
            page.screenshot(path=str(SHOTS / "g-detail.png"))

        # 横向溢出检查
        overflow = page.evaluate("({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
        texts["overflow"] = f"scrollWidth={overflow['sw']} innerWidth={overflow['iw']}"
        browser.close()

    httpd.shutdown()

    for k in ("today", "calendar", "calendar-day", "cancelled", "me", "detail"):
        if k in texts:
            print(f"[{k}] {texts[k][:160].replace(chr(10), ' | ')}")
    print(texts.get("overflow", ""))
    print("控制台问题：", "无" if not problems else "")
    for p_ in problems[:10]:
        print("  ", p_)
    print("截图：", ", ".join(str(p) for p in sorted(SHOTS.glob('g-*.png'))))


if __name__ == "__main__":
    main()
