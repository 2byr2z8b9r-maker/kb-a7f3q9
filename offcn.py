"""中公 MIS 排课系统适配器（mis.offcn.com）。

侦察结论：
- 登录：POST /index/login，需要 `_csrf`（从登录页 hidden input 取）+ username/password，
  还必须带 `submit=Log In`，否则会静默失败停留在登录页；
- 登录成功后下发 MisSession / MISSESSID cookie，无验证码；
- 课程分四个列表，都是 HTML 表格：
    未结课程 /Teach/course/list         （待上 + 进行中）
    已结课程 /Teach/course/overlist     （已结束）
    无法授课 /Teach/course/unlist       （讲师拒绝/排不了）
    已取消   /Teach/course/cancellist   （被取消）
  分页用 ?page=N，直到某页没有数据为止；
- 一条排课记录含多天多时段，例如
    "2026-12-22 09:00-12:00 / 14:00-17:00 / 18:00-21:00 ..."
  → 每个时段拆成一节课，才能进日历。

约定：
- 已取消 / 无法授课 → status=cancelled，只在「已取消」视图里出现；
- 其余（未结 + 已结）→ status=active，正常进入日历。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup


class FetchError(RuntimeError):
    """抓取失败（登录失败、页面结构变化、网络异常等）。"""


@dataclass
class RawCourse:
    title: str
    start_at: datetime
    end_at: datetime
    ext_id: str = ""
    teacher: str = ""
    room: str = ""
    campus: str = ""
    classes: str = ""
    note: str = ""
    status: str = "active"
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def uid(self) -> str:
        if self.ext_id:
            return f"ext_{self.ext_id}"
        base = f"{self.title}|{self.teacher}|{self.start_at.strftime('%a')}|{self.start_at.strftime('%H:%M')}"
        return "h_" + hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]

    def to_out(self) -> dict[str, Any]:
        d = asdict(self)
        d["uid"] = self.uid
        d["start_at"] = self.start_at.isoformat(timespec="seconds")
        d["end_at"] = self.end_at.isoformat(timespec="seconds")
        d["raw"] = ""
        return d


class BaseFetcher(ABC):
    name = "base"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg

    @abstractmethod
    async def fetch(self, start: date, end: date) -> list[RawCourse]:
        ...


# GitHub Actions 里没有持久磁盘，也不该把登录 cookie 落盘
COOKIE_FILE = None
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

LISTS = {
    "open": "/Teach/course/list",
    "over": "/Teach/course/overlist",
    "cancel": "/Teach/course/cancellist",
    "unable": "/Teach/course/unlist",
}

TIME_RE = re.compile(
    r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
    r"(?:[\sT]*(\d{1,2}):(\d{2})\s*[-~—－至到]\s*(\d{1,2}):(\d{2}))?"
)
BADGE_RE = re.compile(r"^(已领|未领|已取消|已结|待领)\s+")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _tidy_place(text: str) -> str:
    """上课地区单元格是"省+市+校区"直接拼起来的，系统偶尔把校区重复两遍。

    "福建 福建省级销售中心 福建省级销售中心" → "福建省级销售中心"
    正常的 "福建 福州市 福州大学城学习中心" 保持原样。
    """
    s = _clean(text)
    m = re.match(r"^(.*?)(.{4,})\2$", s)          # 尾巴整段重复
    if m:
        s = m.group(1) + m.group(2)
    if len(s) >= 4 and s[2:].startswith(s[:2]):   # 省名与市名开头相同，去掉重复的那截
        s = s[2:]
    return s


class OffcnFetcher(BaseFetcher):
    name = "offcn"

    def __init__(self, cfg: dict[str, Any]):
        super().__init__(cfg)
        self.base = (cfg.get("base_url") or "http://mis.offcn.com").rstrip("/")
        self.username = cfg.get("username") or ""
        self.password = cfg.get("password") or ""
        self.max_pages = int(cfg.get("max_pages") or 20)

    # ---------------------------------------------------------------- 入口
    async def fetch(self, start: date, end: date) -> list[RawCourse]:
        return await asyncio.to_thread(self._fetch_sync, start, end)

    async def probe(self) -> dict[str, Any]:  # 与 web 适配器的诊断接口保持一致
        return await asyncio.to_thread(self._probe_sync)

    # ---------------------------------------------------------------- 同步实现
    def _fetch_sync(self, start: date, end: date) -> list[RawCourse]:
        with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as client:
            self._restore_session(client)
            self._ensure_login(client)

            records: list[dict[str, Any]] = []
            for kind, path in LISTS.items():
                rows = self._collect(client, path)
                for row in rows:
                    row["kind"] = kind
                records.extend(rows)

            # 考勤申请（算存休的扣减要用）。考勤页偶尔抽风，抓不到不拖累课表
            self.attendance = []
            self.attendance_error = ""
            try:
                self.attendance = self._collect_attendance(client)
            except Exception as exc:  # noqa: BLE001
                self.attendance_error = str(exc)

            self._save_session(client)

        if not records:
            raise FetchError("登录成功但没解析到任何课程，可能是页面结构变了")

        courses: list[RawCourse] = []
        for rec in records:
            sessions = self._explode(rec)
            for s in sessions:
                if not (start <= s.start_at.date() <= end):
                    continue
                courses.append(s)
        courses.sort(key=lambda c: c.start_at)
        self.last_stats = {
            "records": len(records),
            "sessions": len(courses),
            "cancelled": sum(1 for c in courses if c.status == "cancelled"),
        }
        return courses

    def _probe_sync(self) -> dict[str, Any]:
        report: dict[str, Any] = {"base": self.base, "lists": {}}
        with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True, timeout=30) as client:
            r = client.get(self.base + "/index/login")
            report["has_csrf"] = bool(re.search(r"name='_csrf'", r.text))
            report["has_captcha"] = bool(re.search(r"captcha|验证码", r.text, re.I))
            self._ensure_login(client)
            report["login"] = "ok"
            for kind, path in LISTS.items():
                rows = self._collect(client, path)
                report["lists"][kind] = {
                    "path": path,
                    "records": len(rows),
                    "sample": rows[0]["class_name"][:40] if rows else "",
                }
        return report

    # ---------------------------------------------------------------- 登录
    def _restore_session(self, client: httpx.Client) -> None:
        if not COOKIE_FILE or not COOKIE_FILE.exists():
            return
        try:
            data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
            for k, v in data.items():
                client.cookies.set(k, v)
        except Exception:  # noqa: BLE001
            pass

    def _save_session(self, client: httpx.Client) -> None:
        if not COOKIE_FILE:
            return
        try:
            COOKIE_FILE.write_text(
                json.dumps({c.name: c.value for c in client.cookies.jar}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            pass

    def _logged_in(self, client: httpx.Client) -> bool:
        try:
            r = client.get(self.base + "/Teach/course/list")
        except httpx.HTTPError:
            return False
        text = r.text
        if "login_form" in text or "id='pwd'" in text:
            return False
        if "您目前不是师资" in text and "zg_tb1" not in text:
            return False
        return "zg_tb1" in text or "我的课程" in text

    def _ensure_login(self, client: httpx.Client) -> None:
        if self._logged_in(client):
            return
        if not self.username or not self.password:
            raise FetchError("config.json 里 school.username / password 为空")

        # 关键：带着过期 cookie 去拿登录页，服务端会返回一个 2KB 的残缺页（没有 _csrf，
        # 也刷不出新 token）。所以先清空旧会话，用干净身份取 token。
        client.cookies.clear()
        page = client.get(self.base + "/index/login")
        token = self._find_csrf(page.text)
        if not token:
            # 再试一次：有些网关第一次会给一张中间页
            page = client.get(self.base + "/index/login")
            token = self._find_csrf(page.text)
        if not token:
            raise FetchError(
                f"登录页结构变化：找不到 _csrf（返回 {len(page.text)} 字节，"
                f"final_url={page.url}），可能系统改版"
            )
        client.post(
            self.base + "/index/login",
            data={"_csrf": token, "username": self.username,
                  "password": self.password, "submit": "Log In"},
        )
        if not self._logged_in(client):
            raise FetchError("登录失败：账号或密码可能已变更，也可能被风控拦截")
        self._save_session(client)

    @staticmethod
    def _find_csrf(html: str) -> str:
        """兼容单/双引号、属性顺序被打乱等写法。"""
        for pattern in (
            r"name=['\"]_csrf['\"][^>]*?value=['\"]([^'\"]+)['\"]",
            r"value=['\"]([^'\"]+)['\"][^>]*?name=['\"]_csrf['\"]",
            r"_csrf['\"]?\s*[:=]\s*['\"]([A-Za-z0-9_\-]{8,})['\"]",
        ):
            m = re.search(pattern, html)
            if m:
                return m.group(1)
        return ""

    # ---------------------------------------------------------------- 抓列表
    def _collect(self, client: httpx.Client, path: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in range(1, self.max_pages + 1):
            url = f"{self.base}{path}?page={page}"
            try:
                r = client.get(url)
            except httpx.HTTPError as exc:
                raise FetchError(f"打开 {path} 第 {page} 页失败：{exc}") from exc
            parsed = self._parse_table(r.text)
            fresh = [p for p in parsed if self._row_key(p) not in seen]
            if not fresh:
                break
            for p in fresh:
                seen.add(self._row_key(p))
            rows.extend(fresh)
        return rows

    @staticmethod
    def _row_key(row: dict[str, Any]) -> str:
        return f"{row['class_name']}|{row['subject']}|{row['times']}|{row['region']}"

    def _parse_table(self, html: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        table = soup.select_one("table.zg_tb1")
        if not table:
            return []
        out: list[dict[str, Any]] = []
        for tr in table.select("tr"):
            cells = tr.find_all(["td", "th"])
            if len(cells) < 6:
                continue
            texts = [_clean(c.get_text(" ", strip=True)) for c in cells]
            if texts[0] in ("序号", "") or "暂无数据" in " ".join(texts):
                continue

            # 上课时间：优先取 timeListA（页面上可见的那份），避免重复
            time_cell = cells[4]
            anchor = time_cell.find(class_="timeListA")
            raw_time = (anchor.get_text("\n", strip=True) if anchor
                        else time_cell.get_text("\n", strip=True))
            times = self._parse_times(raw_time)

            class_name = BADGE_RE.sub("", texts[1]).strip()
            schedule_id = tr.get("id") or ""
            if not schedule_id:
                for btn in tr.find_all("input", onclick=True):
                    m = re.search(r'\(\s*"(\d{10,})"', btn["onclick"])
                    if m:
                        schedule_id = m.group(1)
                        break

            out.append({
                "schedule_id": schedule_id,
                "class_name": class_name,
                "people": texts[2],
                "subject": texts[3],
                "times": times,
                "raw_time": raw_time.strip(),
                "days": texts[5],
                "region": _tidy_place(texts[6]) if len(texts) > 6 else "",
                "teacher": texts[7] if len(texts) > 7 else "",
            })
        return out

    @staticmethod
    def _parse_times(raw: str) -> list[tuple[date, time, time]]:
        out: list[tuple[date, time, time]] = []
        for m in TIME_RE.finditer(raw or ""):
            y, mo, d, h1, m1, h2, m2 = m.groups()
            try:
                day = date(int(y), int(mo), int(d))
            except ValueError:
                continue
            if h1 and h2:
                t1 = time(int(h1), int(m1))
                t2 = time(int(h2), int(m2))
                if t2 <= t1:
                    t2 = (datetime.combine(day, t1) + timedelta(hours=2)).time()
            else:
                t1, t2 = time(9, 0), time(12, 0)  # 只给日期没给时间时的兜底
            if (day, t1, t2) not in out:
                out.append((day, t1, t2))
        return out

    # ---------------------------------------------------------------- 展开成课
    def _explode(self, rec: dict[str, Any]) -> list[RawCourse]:
        # 固定东八区，不依赖运行机器的系统时区（本地 Windows 与 Actions 容器可能不一致）
        tz = timezone(timedelta(hours=8))
        cancelled = rec["kind"] in ("cancel", "unable")
        note_bits = []
        if rec.get("people"):
            note_bits.append(f"人数 {rec['people']}")
        if rec.get("days"):
            note_bits.append(f"共 {rec['days']} 天")
        if rec["kind"] == "cancel":
            note_bits.append("系统标记：已取消")
        elif rec["kind"] == "unable":
            note_bits.append("系统标记：无法授课")
        elif rec["kind"] == "over":
            note_bits.append("已结课")

        out: list[RawCourse] = []
        for day, t1, t2 in rec["times"]:
            begin = datetime.combine(day, t1, tzinfo=tz)
            finish = datetime.combine(day, t2, tzinfo=tz)
            raw_id = f"{rec['schedule_id']}|{rec['class_name']}|{rec['subject']}|{day}|{t1}"
            ext = hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:20]
            out.append(RawCourse(
                title=rec["class_name"] or "课程",
                start_at=begin,
                end_at=finish,
                ext_id=ext,
                teacher=rec.get("teacher", ""),
                room=rec.get("region", ""),
                classes=rec.get("subject", ""),
                note="；".join(note_bits),
                status="cancelled" if cancelled else "active",
                raw={"kind": rec["kind"], "schedule_id": rec["schedule_id"],
                     "subject": rec["subject"], "raw_time": rec["raw_time"]},
            ))
        return out

    # ---------------------------------------------------------------- 考勤申请
    def _collect_attendance(self, client: httpx.Client) -> list[dict[str, Any]]:
        """MIS「考勤 → 考勤申请」列表：/Attendance/report-main/list?page=N

        表格列：姓名 / 申请类别 / 起止日期 / 总天数 / 申请时间 / 申请原因 / 审批状态 / 操作
        起止日期形如「2026-11-07上午 至 2026-11-08下午」，存休引擎靠这个区间算天数。
        只抓列表（只读），不发起、不修改任何申请。
        """
        path = "/Attendance/report-main/list"
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for page in range(1, self.max_pages + 1):
            try:
                r = client.get(f"{self.base}{path}?page={page}")
            except httpx.HTTPError as exc:
                raise FetchError(f"打开考勤申请第 {page} 页失败：{exc}") from exc
            soup = BeautifulSoup(r.text, "lxml")
            table = soup.select_one("table.zg_tb1")
            if not table:
                break
            got = 0
            for tr in table.select("tr"):
                cells = [_clean(td.get_text(" ", strip=True)) for td in tr.find_all("td")]
                if len(cells) < 7 or not cells[0]:
                    continue
                rec = {
                    "who": cells[0], "cate": cells[1], "range": cells[2],
                    "days": cells[3], "apply_at": cells[4],
                    "reason": cells[5], "status": cells[6],
                }
                key = "|".join(rec.values())
                if key in seen:
                    continue
                seen.add(key)
                rows.append(rec)
                got += 1
            if not got:
                break
        return rows
