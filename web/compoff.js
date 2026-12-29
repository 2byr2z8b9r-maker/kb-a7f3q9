/* ============================================================
   存休（调休）台账
   数据来自 data.json 的 compoff：后端 compoff.py 已按
   「休息日上课产生 1 天 → 调休 FIFO 扣减 → 3 个月过期」算好。
   这里只负责展示，并兜底：万一后端没算，就在浏览器里现算一份简版。
   ============================================================ */
function coData(){
  const d = state.data || {};
  if (d.compoff && d.compoff.batches) return d.compoff;
  return null;
}
function coNum(n){
  const v = Math.round((Number(n) || 0) * 100) / 100;
  return String(v).replace(/\.0+$/, "").replace(/(\.\d)0$/, "$1");
}
function coCn(day){                       // 2026-11-08 → 11月8日 周日
  const d = new Date(day + "T00:00:00");
  return `${d.getMonth()+1}月${d.getDate()}日 ${WD[d.getDay()]}`;
}
const CO_STATUS = {
  open: {text: "可用", cls: ""},
  used: {text: "已用完", cls: "gray"},
  expired: {text: "已过期", cls: "gray"},
  partial_expired: {text: "部分过期", cls: "warn"},
  used_expired: {text: "部分过期", cls: "warn"},
};

/* 今日页的小卡片 */
function compoffCard(){
  const co = coData();
  if (!co) return "";
  const soon = (co.expiring_soon || [])[0];
  const sub = soon
    ? `${coCn(soon.date)}那笔 ${coNum(soon.remaining)} 天 ${soon.expires_on.slice(5).replace("-", "月")}日到期`
    : (co.planned_days ? `未来还有 ${coNum(co.planned_days)} 天预计可产生` : "点进去看每笔存休的来龙去脉");
  return `<button class="co-mini" id="coMini">
    <span class="t">存休</span>
    <span class="v">${coNum(co.available)} 天</span>
    <span class="t" style="font-size:11.5px;color:var(--ink-3)">${esc(sub)}</span>
    <span class="arrow">›</span></button>`;
}

function renderCompoff(){
  const co = coData();
  if (!co) {
    $("#main").innerHTML = `<div class="empty">还没有存休数据。<br>点右上角刷新，让后台抓一次课表和考勤就有了。</div>`;
    $("#headTitle").textContent = "存休";
    $("#headSub").textContent = "—";
    return;
  }
  const batches = co.batches || [];
  const uses = co.uses || [];
  const soon = co.expiring_soon || [];
  const pending = co.pending_use || [];

  const hero = `<div class="co-hero">
    <div class="lab">当前可用存休</div>
    <div class="num"><b>${coNum(co.available)}</b><span>天</span></div>
    <div class="sub">截至 ${coCn(co.as_of)}${co.planned_days ? ` · 之后预计再产生 ${coNum(co.planned_days)} 天` : ""}</div>
  </div>
  <div class="co-stats">
    <div class="co-stat"><b>${coNum(co.earned_total)}</b><span>累计产生</span></div>
    <div class="co-stat use"><b>${coNum(co.used_total)}</b><span>已使用</span></div>
    <div class="co-stat exp"><b>${coNum(co.expired_total)}</b><span>已过期</span></div>
  </div>`;

  const noAtt = !co.attendance_count
    ? `<div class="co-warn">这次没抓到考勤申请，「已使用」可能不全。点右上角刷新重试，余额以抓全考勤后为准。</div>` : "";
  const warn = noAtt + soon.map(b => `<div class="co-warn">⏰ ${coCn(b.date)} 产生的存休还剩 <b>${coNum(b.remaining)} 天</b>，
    ${coCn(b.expires_on)} 到期（还有 ${b.days_to_expire} 天），不用就作废了。</div>`).join("")
    + (co.uncovered > 0 ? `<div class="co-warn">有 ${coNum(co.uncovered)} 天调休当时余额不足，已按透支记录。</div>` : "");

  /* ---- 每笔存休：哪天产生、哪天到期、被哪天用掉 ---- */
  const batchHtml = batches.slice().reverse().map(b => {
    const st = CO_STATUS[b.status] || CO_STATUS.open;
    const right = b.remaining > 0
      ? `<span class="co-right open">剩 ${coNum(b.remaining)} 天</span>` : "";
    const usesHtml = (b.uses || []).length
      ? `<div class="co-uses">${b.uses.map(u =>
          `<div class="co-use">${coCn(u.date)} 用了 <b>${coNum(u.days)} 天</b>${u.reason ? ` · ${esc(u.reason)}` : ""}</div>`
        ).join("")}</div>`
      : "";
    const expiredNote = b.expired > 0
      ? `<div class="co-sub" style="color:var(--warn)">其中 ${coNum(b.expired)} 天到 ${b.expires_on} 没用完，已过期</div>` : "";
    return `<div class="co-item" data-co="${b.date}">
      <div class="co-line1">
        <span class="co-date">${coCn(b.date)}</span>
        <span class="tag">${esc(b.label || "周末")}</span>
        <span class="tag ${st.cls}">${st.text}</span>${right}
      </div>
      <div class="co-meta">产生 ${coNum(b.earned)} 天 · ${esc(b.place || "")}${b.sessions ? ` · ${b.sessions} 节课` : ""}</div>
      <div class="co-sub">${esc(b.span || "")}${b.titles && b.titles[0] ? ` · ${esc(b.titles[0])}` : ""}</div>
      <div class="co-sub">到期日 ${coCn(b.expires_on)}（产生后 ${co.expire_months} 个月）</div>
      ${expiredNote}${usesHtml}
    </div>`;
  }).join("");

  /* ---- 使用记录：哪天休的、扣的是哪天产生的 ---- */
  const useHtml = uses.slice().reverse().map(u => {
    const src = (u.taken || []).map(t =>
      `${coCn(t.earned_date)}的 ${coNum(t.days)} 天`).join(" + ");
    return `<div class="co-item">
      <div class="co-line1"><span class="co-date">${coCn(u.date)}</span>
        <span class="tag warn">调休</span>
        <span class="co-right" style="color:var(--warn)">− ${coNum(u.days)} 天</span></div>
      <div class="co-meta">${esc(u.reason || "")}</div>
      <div class="co-sub">消耗：${src ? esc(src) : "当时没有可用存休"}${u.uncovered > 0 ? `（透支 ${coNum(u.uncovered)} 天）` : ""}</div>
    </div>`;
  }).join("");

  const planHtml = (co.planned || []).length ? `
    <div class="sec-title">预计产生（还没到，先不算进余额）</div>
    ${co.planned.map(p => `<div class="co-item">
      <div class="co-line1"><span class="co-date">${coCn(p.date)}</span>
        <span class="tag">${esc(p.label || "周末")}</span><span class="tag gray">预计</span>
        <span class="co-right open">+ ${coNum(p.days)} 天</span></div>
      <div class="co-meta">${esc(p.place || "")} · ${p.sessions} 节课 ${esc(p.span || "")}</div>
    </div>`).join("")}` : "";

  const pendingHtml = pending.length ? `
    <div class="sec-title">待审批的调休（批了才扣）</div>
    ${pending.map(u => `<div class="co-item">
      <div class="co-line1"><span class="co-date">${coCn(u.date)}</span>
        <span class="tag gray">${esc(u.status)}</span>
        <span class="co-right">${coNum(u.days)} 天</span></div>
      <div class="co-meta">${esc(u.reason || "")}</div></div>`).join("")}` : "";

  $("#main").innerHTML = `${hero}${warn}
    <div class="sec-title">存休明细 · ${batches.length} 笔（新的在前）</div>
    <div class="list">${batchHtml || '<div class="empty">还没有存休</div>'}</div>
    <div class="sec-title">使用记录 · ${uses.length} 次</div>
    <div class="list">${useHtml || '<div class="empty">还没用过调休</div>'}</div>
    ${planHtml}${pendingHtml}
    <div class="co-rule">
      规则：① 周末或法定节假日有课 → 产生 1 天存休，一天只算一次，不按节数叠加；<br>
      ② 调休申请审批通过后扣减，<b>优先消耗最早产生</b>的那一笔；<br>
      ③ 每笔存休产生后 ${co.expire_months} 个月到期，到期没用完的部分单独标为「已过期」；<br>
      ④ 台账自 ${co.ledger_start} 起算，更早的存休已另行结算。
    </div>
    ${syncStrip()}`;
  $("#headTitle").textContent = "存休";
  $("#headSub").textContent = `可用 ${coNum(co.available)} 天 · 已用 ${coNum(co.used_total)} · 过期 ${coNum(co.expired_total)}`;
}

/* 日历格子上的小圆点：绿=产生 橙=使用 灰=过期 */
function coDayMarks(key){
  const co = coData();
  if (!co) return {dots: "", text: ""};
  let earn = 0, use = 0, exp = 0;
  (co.batches || []).forEach(b => { if (b.date === key) earn += b.earned; });
  (co.uses || []).forEach(u => { if (u.date === key) use += u.days; });
  (co.batches || []).forEach(b => {
    if (b.expired > 0 && b.expires_on === key) exp += b.expired;
  });
  (co.planned || []).forEach(p => { /* 未来的不标点，避免误以为已产生 */ });
  let dots = "";
  if (earn) dots += '<i class="earn"></i>';
  if (use) dots += '<i class="use"></i>';
  if (exp) dots += '<i class="exp"></i>';
  const bits = [];
  if (earn) bits.push(`这天休息日上课产生 ${coNum(earn)} 天存休`);
  if (use) bits.push(`这天调休 ${coNum(use)} 天`);
  if (exp) bits.push(`有 ${coNum(exp)} 天存休在这天到期作废`);
  return {dots: dots ? `<span class="co-dots">${dots}</span>` : "", text: bits.join("；")};
}
