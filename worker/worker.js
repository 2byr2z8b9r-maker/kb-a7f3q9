/**
 * kb-a7f3q9 · 刷新代理（Cloudflare Worker）
 *
 * 作用：手机上点「立即更新」不再需要粘贴 GitHub 令牌。
 * 页面把请求发到这里，这里用存在 Cloudflare 上的令牌去操作 GitHub。
 *
 * 需要配置的环境变量（Worker → Settings → Variables and Secrets）：
 *   GH_TOKEN  必填（Secret）  GitHub fine-grained PAT：Actions 读写 + Contents 只读
 *   KB_KEY    必填（Secret）  页面口令，自己编一串字母数字，页面里填同一个
 *   REPO      选填            默认 2byr2z8b9r-maker/kb-a7f3q9
 *   WORKFLOW  选填            默认 sync.yml
 *
 * 路由：
 *   GET  /                      健康检查（口令对吗、仓库是哪个）
 *   POST /dispatch              触发一次抓取
 *   GET  /status?since=<毫秒>   本次触发对应的运行状态
 *   GET  /data                  直接读仓库里最新的 data.json（不等 Pages 重建）
 */

const DEF_REPO = "2byr2z8b9r-maker/kb-a7f3q9";
const DEF_WF = "sync.yml";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type,X-Kb-Key",
  "Access-Control-Max-Age": "86400",
};

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      ...CORS,
    },
  });
}

function raw(text, status = 200) {
  return new Response(text, {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      ...CORS,
    },
  });
}

/* 常时比较，避免口令被按字符试探 */
function eq(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

let lastDispatch = 0; // 秒。isolate 级冷却，够用（前端还有 2 分钟冷却）

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });

    const u = new URL(request.url);
    const repo = env.REPO || DEF_REPO;
    const wf = env.WORKFLOW || DEF_WF;

    const need = env.KB_KEY || "";
    if (!need) return json({ ok: false, error: "Worker 还没设置 KB_KEY" }, 500);

    const key = request.headers.get("X-Kb-Key") || u.searchParams.get("k") || "";
    if (!eq(key, need)) return json({ ok: false, error: "口令不对" }, 401);

    const gh = (path, init = {}) =>
      fetch("https://api.github.com" + path, {
        ...init,
        headers: {
          Authorization: "Bearer " + (env.GH_TOKEN || ""),
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "kb-sync-worker",
          ...(init.headers || {}),
        },
      });

    /* 健康检查：页面上点「测试连接」打这里 */
    if (u.pathname === "/" || u.pathname === "/ping") {
      return json({ ok: true, repo, workflow: wf, token: !!env.GH_TOKEN });
    }

    /* 触发抓取 */
    if (u.pathname === "/dispatch" && request.method === "POST") {
      const now = Math.floor(Date.now() / 1000);
      if (now - lastDispatch < 45) {
        return json({ ok: false, error: "刚触发过", retry_after: 45 - (now - lastDispatch) }, 429);
      }
      const r = await gh(`/repos/${repo}/actions/workflows/${wf}/dispatches`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ref: "main" }),
      });
      if (r.status === 204) {
        lastDispatch = now;
        return json({ ok: true });
      }
      let msg = "";
      try {
        msg = (await r.json()).message || "";
      } catch (e) {}
      /* 401/403 多半是 Worker 里的 GH_TOKEN 没权限或过期，跟页面无关 */
      const hint =
        r.status === 401 || r.status === 403
          ? "代理里的 GitHub 令牌失效或权限不足"
          : "GitHub 拒绝了这次触发";
      return json({ ok: false, status: r.status, error: hint + (msg ? "：" + msg : "") }, 502);
    }

    /* 本次触发的运行状态 */
    if (u.pathname === "/status") {
      const since = Number(u.searchParams.get("since") || 0) || 0;
      const r = await gh(`/repos/${repo}/actions/workflows/${wf}/runs?per_page=10`);
      if (!r.ok) return json({ ok: false, status: r.status, error: "查询运行状态失败" }, 502);
      const j = await r.json();
      const list = (j && j.workflow_runs) || [];
      const hit = list.find((x) => new Date(x.created_at).getTime() >= since - 60000);
      return json({
        ok: true,
        run: hit
          ? { id: hit.id, status: hit.status, conclusion: hit.conclusion, created_at: hit.created_at }
          : null,
      });
    }

    /* 仓库里最新的 data.json（比等 Pages 重新部署快） */
    if (u.pathname === "/data") {
      const r = await gh(`/repos/${repo}/contents/docs/data.json?ref=main`, {
        headers: { Accept: "application/vnd.github.raw" },
      });
      if (!r.ok) return json({ ok: false, status: r.status, error: "读 data.json 失败" }, 502);
      return raw(await r.text());
    }

    return json({ ok: false, error: "not found" }, 404);
  },
};
