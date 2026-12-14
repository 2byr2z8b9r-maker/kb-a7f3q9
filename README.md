# 课表（GitHub 全托管版）

把公司排课系统（中公 MIS）里的课表，变成手机上随时能看的独立 App + 系统日历订阅。
**不需要服务器、不需要电脑开机、不需要花一分钱。**

- 电脑关机后照样能看；
- 每 30 分钟自动去公司系统抓一次，课表一变就更新；
- 未取消的课进「今日 / 日历」，已取消的课单独一个页面，角标显示数量；
- 手机上「添加到主屏幕」后是独立 App（全屏、有图标、有启动图、断网也能打开）；
- 一键订阅到 iPhone 系统日历，或者导入带提醒的版本。

---

## 这套东西是怎么跑起来的

```
GitHub Actions（每 30 分钟）
   └─ sync.py  → 登录 MIS → 解析四个课程列表
                 └─ docs/data.json        页面读这一个文件
                 └─ docs/feed-xxx.ics     日历订阅用
                 └─ docs/export-xxx.ics   导入提醒用
GitHub Pages（免费静态托管）
   └─ docs/  →  https://<用户名>.github.io/<仓库名>/
```

没有数据库、没有后台进程。课表变了才提交一次，没变就不提交（不会刷屏）。

---

## 一次性配置（约 15 分钟，全在网页上点）

### 1. 建仓库

GitHub 右上角 **+ → New repository**

- Repository name：随便起，**建议带一串随机字符**（例如 `kb-a7f3q9`），别叫 `my-schedule`，因为公开仓库谁都能翻到
- 可见性：**Public**（免费版 Pages 只支持公开仓库；私有页面要付费）
- 勾上 **Add a README file**
- 点 Create

### 2. 把代码传上去

**方式 A：网页上传（不用装任何软件）**

1. 在本机把 `scheduler-github.zip` 解压
2. 仓库首页 → **Add file → Upload files**
3. 把解压出来的这些拖进去：`docs` 文件夹、`sync.py`、`offcn.py`、`ics.py`、`requirements.txt`、`tools` 文件夹
4. Commit changes
5. **`.github` 这个文件夹网页上传可能传不上去**，手动补一个：
   仓库 → **Add file → Create new file** → 文件名填 `.github/workflows/sync.yml`
   → 把 `tools/sync.yml` 的内容整段粘进去 → Commit

**方式 B：GitHub Desktop**（能一次带上 `.github`，省掉第 5 步）
装好后 Add local repository 指向解压目录 → Publish repository（**取消勾 Keep this code private**）。

### 3. 填三个密钥（账号密码不进代码）

仓库 → **Settings → Secrets and variables → Actions → New repository secret**，一个个加：

| Name | Secret | 说明 |
|---|---|---|
| `MIS_USER` | `18065181076` | 中公 MIS 登录账号 |
| `MIS_PASS` | 你的密码 | 中公 MIS 登录密码 |
| `ICS_TOKEN` | 比如 `k7f3q9x2` | 随便一串，决定日历订阅文件的文件名，防止被猜 |

### 4. 手动跑一次

仓库 → **Actions** → 左边「同步课表」→ 右边 **Run workflow** → 绿色按钮。

第一次进来如果提示 *Workflows aren't being run on this repository*，点 **I understand my workflows, go ahead and enable them**。

跑完点进这次运行，日志最后应该看到：

```
抓到 161 节课（…），统计：{'records': 38, 'sessions': 161, 'cancelled': 22}
已生成：正常 139 节 / 已取消 22 节；订阅 43 事件、导入 12 事件；变动 0 条
```

看到这个数字就说明登录、解析、生成全对了。

### 5. 打开 Pages

仓库 → **Settings → Pages**

- Source：**Deploy from a branch**
- Branch：**main**，文件夹选 **/docs**
- Save

等 1–2 分钟，页面顶部会出现网址，形如：

```
https://<用户名>.github.io/<仓库名>/
```

**先在电脑浏览器打开这个网址**，能进就说明线上部分通了。

### 6. 手机上装成 App

iPhone Safari 打开上面那个网址：

1. 底部 **分享 → 添加到主屏幕**，名字写「课表」
2. 以后从桌面图标进：全屏、无地址栏、打开就拉最新数据

### 7. 让系统日历也有课表（推荐两条都做）

- **订阅**（会自动跟着变）：App 里「我的 → 订阅日历链接」复制 →
  iPhone「设置 → 日历 → 账户 → 添加账户 → 其他 → 添加已订阅的日历」→ 粘贴地址
- **导入**（提醒最可靠）：App 里「我的 → 导入提醒版日历」下载 `.ics` →
  分享到「日历」导入。每个事件自带提前 30 分钟提醒

> iOS 上订阅型日历不保证弹提醒，所以想要响铃就用导入版；两个可以同时用。

---

## 日常

- **不用你管**：每 30 分钟自动同步；课表没变化就不会产生提交
- **想立刻更新**：仓库 → Actions → 同步课表 → Run workflow；或 App 里点「刷新」
- **改了 MIS 密码**：改 `MIS_PASS` 这个 Secret 即可，代码不用动
- **换订阅文件名**：改 `ICS_TOKEN`，跑一次，手机上重新添加订阅

---

## 关于隐私（重要，别跳过）

公开仓库意味着：**你的课表内容（课程名、校区、时间、教师）在 GitHub 上是公开可读的**。
本项目已经做了三件事降低暴露：

1. `docs/robots.txt` 禁止搜索引擎抓取；
2. 建议仓库名带随机串，不叫「XX的课表」；
3. `.ics` 文件名带 `ICS_TOKEN`，不用 token 猜不到具体文件。

但**不要把这个网址发给同事或群里**。如果你完全不能接受公开，就别用这套，
只能回到「自己电脑 + 内网穿透」或「自己的服务器 + 密码保护」的方案。

---

## 文件说明

| 文件 | 作用 |
|---|---|
| `sync.py` | 主脚本：登录 → 抓四个列表 → 写 `docs/` 下的静态文件 |
| `offcn.py` | 中公 MIS 适配器（登录拿 `_csrf`、分页、把一条排课拆成多节课） |
| `ics.py` | 生成 iCalendar 文本（含 +0800 时区、导入版带 VALARM 提醒） |
| `docs/index.html` | 单文件 PWA：今日 / 日历 / 已取消 / 我的 |
| `docs/data.json` | 自动生成，前端唯一数据源 |
| `docs/feed-*.ics` | 自动生成，订阅用 |
| `docs/export-*.ics` | 自动生成，导入提醒用 |
| `.github/workflows/sync.yml` | 定时任务（`tools/sync.yml` 是同一份，方便网页里复制） |
| `tools/render_check.py` | 本地验收：起静态服务器 + 无头浏览器把四页跑一遍出截图 |

---

## 出问题了看这里

| 现象 | 原因 / 处理 |
|---|---|
| Actions 红叉，日志写「登录失败」 | MIS 密码改了，或账号被风控；先在浏览器手动登一次确认 |
| 日志写「找不到 _csrf」 | MIS 改版了，得更新 `offcn.py` 的解析规则 |
| 页面 404 | Pages 没配对：确认 Branch=main、Folder=/docs，且 `docs/index.html` 在仓库里 |
| 页面能开但「还没取到课表数据」 | Actions 还没成功跑过一次；先去 Actions 手动 Run |
| 手机日历里的课不更新 | 订阅型日历由 iOS 决定刷新频率（几小时到一天）；急的话删掉重新订阅 |
| 手机打不开 github.io | 国内网络偶尔抽风，换 Wi-Fi/蜂窝再试；长期不稳就改用「自己电脑+穿透」 |
| Actions 被自动停用 | 仓库长期无提交会被 GitHub 暂停定时任务；点一下 Enable 即可（本项目每天都会刷新，一般不会遇到） |

---

## 成本

¥0。公开仓库的 Actions 分钟数不限、Pages 托管免费。
唯一成本是你的 GitHub 账号和 15 分钟一次性配置。
