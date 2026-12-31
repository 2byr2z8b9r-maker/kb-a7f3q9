// 跑法：node worker/test_worker.mjs
import worker from "./worker.js";
import assert from "node:assert";

const realFetch = globalThis.fetch;
let calls = [];
globalThis.fetch = async (url, init = {}) => {
  calls.push(String(url));
  const u = String(url);
  if (u.includes("/dispatches")) {
    if (init.headers?.Authorization !== "Bearer GOOD") return new Response("{}", { status: 401 });
    return new Response(null, { status: 204 });
  }
  if (u.includes("/runs")) {
    return new Response(JSON.stringify({
      workflow_runs: [
        { id: 9, status: "completed", conclusion: "success", created_at: new Date(Date.now()-30000).toISOString() },
        { id: 8, status: "completed", conclusion: "success", created_at: "2026-12-01T02:00:00Z" },
      ],
    }), { status: 200 });
  }
  if (u.includes("/contents/docs/data.json")) {
    return new Response(JSON.stringify({ generated_at: "x", courses: [] }), { status: 200 });
  }
  return new Response("{}", { status: 404 });
};

const env = { GH_TOKEN: "GOOD", KB_KEY: "s3cret" };
const hit = (path, method = "GET", key = "s3cret") =>
  worker.fetch(new Request("https://kb.example.workers.dev" + path, {
    method,
    headers: key ? { "X-Kb-Key": key } : {},
  }), env);

// CORS 预检
const pre = await worker.fetch(new Request("https://kb.example.workers.dev/dispatch", { method: "OPTIONS" }), env);
assert.equal(pre.status, 204);
assert.equal(pre.headers.get("Access-Control-Allow-Origin"), "*");
assert.match(pre.headers.get("Access-Control-Allow-Headers"), /X-Kb-Key/i);
console.log("[1] 预检 CORS OK");

// 口令
let r = await hit("/", "GET", "");
assert.equal(r.status, 401);
r = await hit("/", "GET", "wrong");
assert.equal(r.status, 401);
console.log("[2] 无口令/错口令 401 OK");

// 健康检查
r = await hit("/");
assert.equal(r.status, 200);
assert.equal((await r.json()).repo, "2byr2z8b9r-maker/kb-a7f3q9");
console.log("[3] 健康检查 OK");

// 触发
r = await hit("/dispatch", "POST");
assert.equal(r.status, 200);
assert.equal((await r.json()).ok, true);
console.log("[4] dispatch OK");

// 冷却
r = await hit("/dispatch", "POST");
assert.equal(r.status, 429);
console.log("[5] 45 秒冷却 OK");

// 状态
r = await hit("/status?since=" + Date.now());
const j = await r.json();
assert.equal(j.ok, true);
assert.equal(j.run.id, 9);
assert.equal(j.run.conclusion, "success");
console.log("[6] status OK", JSON.stringify(j.run));

// data
r = await hit("/data");
assert.equal(r.status, 200);
assert.equal((await r.json()).generated_at, "x");
console.log("[7] data 透传 OK");

// 令牌失效
calls = [];
globalThis.fetch = async (u, init = {}) => {
  if (String(u).includes("/dispatches")) return new Response(JSON.stringify({ message: "Bad credentials" }), { status: 401 });
  return realFetch(u, init);
};
// 上游（GitHub）挂了/令牌失效时，状态查询要如实报 502
r = await hit("/status?since=0");
assert.equal(r.status, 502);
const e2 = await r.json();
assert.match(e2.error, /查询运行状态失败/);
console.log("[8] 上游失败 → 502 OK", e2.error);

console.log("WORKER ALL PASS");
