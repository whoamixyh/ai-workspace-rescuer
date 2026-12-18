/* AI 任务管家 前端逻辑 */
const $ = s => document.querySelector(s);
const APP_NAMES = { workbuddy: "WorkBuddy", qwenwork: "千问办公", dumate: "百度搭子", dsh: "DSH", doubao: "豆包PC", custom: "自定义目录" };
const STATUS_NAMES = { active: "进行中", deleted_residual: "已删对话·残留", orphan: "未登记残留", archived: "已归档", user_project: "🛡️自有项目·保护" };

let DATA = { tasks: [], notes: [], scanned_at: null };
let CACHE = { items: [], scanned_at: null };
let currentTab = "task";
let filter = "all", keyword = "";
let cfilter = "all", ckeyword = "";
const selected = new Set();
const selCache = new Set();
const unlockedDel = new Set();   // 本轮已解锁的工作区外目录（path小写）：解锁≠删除，需再点❌

async function api(path, opts) {
  const o = Object.assign({}, opts);
  if (o.method === "POST") o.signal = AbortSignal.timeout(90000); // 防服务端挂起导致按钮永远卡死
  const r = await fetch(path, o);
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}
function post(path, body) {
  return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
}
function toast(msg) {
  let t = $(".toast");
  if (!t) { t = document.createElement("div"); t.className = "toast"; document.body.appendChild(t); }
  t.textContent = msg; t.classList.add("show");
  setTimeout(() => t.classList.remove("show"), 2600);
}
function fmtSize(b) {
  if (!b) return "-";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (b >= 1024 && i < 3) { b /= 1024; i++; }
  return b.toFixed(i > 1 ? 1 : 0) + " " + u[i];
}
function fmtMs(ms) {
  if (ms == null) return "-";
  return ms >= 1000 ? (ms / 1000).toFixed(1) + "s" : ms + "ms";
}
function fmtTime(s) {
  if (!s) return "-";
  const d = new Date(s * 1000);
  if (isNaN(d)) return "-";
  return d.toLocaleDateString("zh-CN") + " " + d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

function visibleTasks() {
  return DATA.tasks.filter(t => {
    if (filter === "untitled") return t.title_src === "none" || t.title_src === "fallback" || t.title_src === "dir" || t.title_src === "subdir";
    if (filter !== "all" && t.status !== filter) return false;
    return true;
  }).filter(t => {
    if (!keyword) return true;
    const k = keyword.toLowerCase();
    return (t.title || "").toLowerCase().includes(k) || (t.path || "").toLowerCase().includes(k);
  });
}

function render() {
  if (currentTab === "cache") {
    renderCacheStats();
    renderCacheList();
    renderCacheSelBar();
  } else {
    renderStats();
    renderList();
    renderSelBar();
    $("#footerInfo").textContent = DATA.scanned_at
      ? `上次扫描 ${fmtTime(DATA.scanned_at)} · 共 ${DATA.tasks.length} 个任务`
      : "尚未扫描，点击「一键扫描」开始";
  }
  syncTopbarPad();
  const cd = (window.CONF && CONF.custom_dirs) || [];
  $("#customCount").textContent = cd.length ? `自定义目录 ×${cd.length}` : "";
  $("#cacheHint").textContent = CACHE.scanned_at
    ? `缓存体检 ${fmtTime(CACHE.scanned_at)} · ${CACHE.items.length} 项 · 👻残留 ${CACHE.items.filter(i => i.orphan).length}` : "";
}

function syncTopbarPad() {
  const tb = $(".topbar");
  if (tb) document.body.style.paddingTop = (tb.offsetHeight + 16) + "px";
}
window.addEventListener("resize", syncTopbarPad);

function renderSelBar() {
  const sel = DATA.tasks.filter(t => selected.has(t.id));
  const size = sel.reduce((a, t) => a + (t.size || 0), 0);
  const files = sel.reduce((a, t) => a + (t.files || 0), 0);
  const bar = $("#selbar");
  bar.classList.toggle("has", sel.length > 0);
  $("#selInfo").textContent = sel.length ? `已选 ${sel.length} 项 · ${files} 个文件` : "未选择任务（勾选后这里实时统计共占用大小）";
  $("#selSize").textContent = sel.length ? `共占用 ${fmtSize(size)}` : "";
  $("#btnClearSel").classList.toggle("hidden", !sel.length);
  syncSelection(sel);
}

let selTimer = null;
function syncSelection(sel) {
  clearTimeout(selTimer);
  selTimer = setTimeout(() => {
    post("/api/selection", { tasks: sel.map(t => ({ id: t.id, app: t.app, path: t.path, title: t.title, size: t.size, status: t.status })) }).catch(() => {});
  }, 400);
}

function renderStats() {
  const total = DATA.tasks.length;
  const residual = DATA.tasks.filter(t => t.status === "deleted_residual").length;
  const orphan = DATA.tasks.filter(t => t.status === "orphan").length;
  const untitled = DATA.tasks.filter(t => ["none", "fallback", "dir", "subdir"].includes(t.title_src)).length;
  const size = DATA.tasks.filter(t => ["deleted_residual", "orphan"].includes(t.status)).reduce((a, t) => a + (t.size || 0), 0);
  const protectedN = DATA.tasks.filter(t => t.external && t.exists).length;
  if (!total) { $("#stats").innerHTML = ""; return; }
  $("#stats").innerHTML = `
    <div class="stat"><b>${total}</b><span>任务总数</span></div>
    <div class="stat danger"><b>${residual}</b><span>已删对话残留</span></div>
    <div class="stat warn"><b>${orphan}</b><span>未登记残留</span></div>
    <div class="stat shield"><b>${protectedN}</b><span>🛡️工作区外·保护</span></div>
    <div class="stat ok"><b>${fmtSize(size)}</b><span>可清理残留空间</span></div>`;
}

function renderList() {
  const tasks = visibleTasks();
  const main = $("#list");
  if (!DATA.tasks.length) {
    main.innerHTML = `<div class="empty">还没有数据。点击右上「⚡ 一键扫描」，自动定位 WorkBuddy / 千问办公 / 百度搭子 / DSH / 豆包 的任务目录。</div>`;
    return;
  }
  if (!tasks.length) { main.innerHTML = `<div class="empty">没有符合条件的任务</div>`; return; }
  const byApp = {};
  tasks.forEach(t => (byApp[t.app] = byApp[t.app] || []).push(t));
  let html = "";
  for (const app of Object.keys(byApp).sort()) {
    const list = byApp[app];
    html += `<section class="group"><div class="group-head"><h2>${APP_NAMES[app] || app}</h2><span class="gcount">${list.length} 个任务</span></div>`;
    html += `<table><thead><tr>
      <th style="width:34px"><input type="checkbox" class="sel" data-all="${app}"></th>
      <th>任务</th><th>状态</th><th>文件</th><th>大小</th><th>更新时间</th><th>操作</th></tr></thead><tbody>`;
    for (const t of list) {
      const untitled = ["none", "fallback", "dir", "subdir"].includes(t.title_src);
      const prot = t.external;
      const badge = `<span class="badge ${t.status}">${STATUS_NAMES[t.status] || t.status}</span>` +
        (prot ? ` <span class="badge shield">🛡️工作区外</span>` : "") +
        (untitled ? ` <span class="badge untitled">无标题</span>` : "") +
        (t.title_src && !untitled ? ` <span class="badge src">${t.title_src}</span>` : "");
      const isUnlocked = prot && unlockedDel.has(t.path.toLowerCase());
      const delBtns = prot
        ? (isUnlocked
            ? `<button class="danger" data-del-ext='${esc(JSON.stringify({ path: t.path, app: t.app, title: t.title }))}' title="已解锁：点击才会真正删除（移入系统回收站，可还原）">❌</button>`
            : `<button class="lockbtn" data-unlock='${esc(JSON.stringify({ path: t.path, app: t.app, title: t.title, size: t.size, files: t.files, strong: t.strong_project }))}' title="该目录在 AI 软件工作区之外，疑似你的自有项目。点击仅解锁，不会删除">🔒</button>`)
        : (["deleted_residual", "orphan"].includes(t.status)
          ? `<button class="danger" data-recycle="${esc(t.path)}" title="移入回收区（可还原）">🗑️</button>
             <button class="danger" data-del="${esc(t.path)}" title="删除（移入系统回收站，可还原）">❌</button>`
          : "");
      html += `<tr class="${prot ? "row-prot" : ""}">
        <td><input type="checkbox" class="sel" data-id="${t.id}" ${selected.has(t.id) ? "checked" : ""}></td>
        <td class="title-cell"><div class="t ${untitled ? "untitled" : ""}">${esc(t.title)}</div>
          <div class="path">${esc(t.path)}${t.notes ? " · " + esc(t.notes) : ""}</div></td>
        <td>${badge}</td>
        <td class="mono">${t.files ?? "-"}</td>
        <td class="mono">${fmtSize(t.size)}</td>
        <td class="mono">${fmtTime(t.updated)}</td>
        <td class="actions">
          <button data-open="${esc(t.path)}" title="打开目录">📂</button>
          <button data-backup='${esc(JSON.stringify({ path: t.path, app: t.app, title: t.title }))}' title="备份此任务">📦</button>
          ${delBtns}
        </td></tr>`;
    }
    html += "</tbody></table></section>";
  }
  main.innerHTML = html;
}

/* ---------------- 事件 ---------------- */
$("#btnScan").addEventListener("click", async () => {
  const sources = [...document.querySelectorAll("#sourceChips input:checked")].map(i => i.dataset.src);
  if (!sources.length) { toast("请至少勾选一个来源"); return; }
  $("#progress").classList.remove("hidden");
  $("#btnScan").disabled = true;
  await post("/api/scan", { sources });
  poll();
});

let timer = null;
function poll() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      const st = await api("/api/status");
      $("#progressText").textContent = st.progress || "扫描中…";
      if (st.scanning) { poll(); return; }
      $("#progress").classList.add("hidden");
      $("#btnScan").disabled = false;
      if (st.error) { toast("扫描出错: " + st.error); return; }
      DATA = await api("/api/result");
      selected.clear();
      unlockedDel.clear();
      render();
      toast(`扫描完成，共 ${DATA.tasks.length} 个任务`);
    } catch (e) { poll(); }
  }, 700);
}

$("#search").addEventListener("input", e => { keyword = e.target.value.trim(); renderList(); });

$("#filters").addEventListener("click", e => {
  const b = e.target.closest(".fbtn"); if (!b) return;
  document.querySelectorAll(".fbtn").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); filter = b.dataset.f; renderList();
});

$("#list").addEventListener("change", e => {
  const cb = e.target.closest("input.sel"); if (!cb) return;
  if (cb.dataset.all) {
    const app = cb.dataset.all;
    visibleTasks().filter(t => t.app === app).forEach(t => cb.checked ? selected.add(t.id) : selected.delete(t.id));
    renderList(); renderSelBar(); return;
  }
  cb.checked ? selected.add(cb.dataset.id) : selected.delete(cb.dataset.id);
  renderSelBar();
});

$("#btnClearSel").addEventListener("click", () => {
  if (currentTab === "cache") { selCache.clear(); renderCacheList(); renderCacheSelBar(); }
  else { selected.clear(); renderList(); renderSelBar(); }
});

$("#list").addEventListener("click", async e => {
  const btn = e.target.closest("button"); if (!btn) return;
  if (btn.dataset.open !== undefined) {
    post("/api/open", { path: btn.dataset.open });
  } else if (btn.dataset.backup) {
    const t = JSON.parse(btn.dataset.backup);
    btn.disabled = true; btn.textContent = "…";
    const r = await post("/api/backup", { tasks: [t] });
    const one = r.results[0];
    toast(one.ok ? `已备份到 ${one.dest}` : one.msg);
    btn.disabled = false; btn.textContent = "📦";
  } else if (btn.dataset.unlock) {
    const t = JSON.parse(btn.dataset.unlock);
    const warn = t.strong
      ? "🔴 该目录具有「正经项目」特征（.git / src / node_modules 或体积很大），请三思！"
      : "该目录可能是你的自有项目，删除前建议先「📦 备份」。";
    const ok = await uiConfirm({
      title: "🔓 解锁删除按钮",
      body: `这只是解锁，不会删除任何东西。\n\n任务：${t.title || "(无标题)"}\n路径：${t.path}\n体积：${fmtSize(t.size)} · ${t.files ?? "-"} 个文件\n\n${warn}\n\n解锁后该行会出现 ❌ 按钮，点击 ❌ 才会移入回收站（仍可还原）。`,
    });
    if (!ok) return;
    unlockedDel.add(t.path.toLowerCase());
    renderList();
    toast("已解锁，再点该行的 ❌ 才会删除");
  } else if (btn.dataset.delExt) {
    const t = JSON.parse(btn.dataset.delExt);
    const ok = await uiConfirm({
      title: "⚠️ 确认删除「工作区外」目录？",
      body: `最后确认！这不是软件的残留，而是工作区之外的目录。\n\n任务：${t.title || "(无标题)"}\n路径：${t.path}\n\n确认移入系统回收站？（回收站仍可还原）`,
      danger: true,
    });
    if (!ok) return;
    let r;
    try { r = await post("/api/delete", { tasks: [{ path: t.path, app: t.app }], allow_external: true }); }
    catch (e) { toast("删除请求失败：" + e.message); return; }
    const one = r.results[0];
    toast(one.ok ? `已移入回收站（${fmtMs(r.total_ms)}）` : one.msg);
    if (one.ok) { unlockedDel.delete(t.path.toLowerCase()); dropTasks([t.path]); }
  } else if (btn.dataset.recycle) {
    const ok = await uiConfirm({ title: "移入回收区", body: "将该目录移入「AI任务回收区」（不删除，可还原）？\n\n" + btn.dataset.recycle });
    if (!ok) return;
    let r;
    try { r = await post("/api/recycle", { tasks: [{ path: btn.dataset.recycle, app: "" }] }); }
    catch (e) { toast("请求失败：" + e.message); return; }
    toast(r.results[0].ok ? "已移入回收区" : r.results[0].msg);
    if (r.results[0].ok) dropTasks([btn.dataset.recycle]);
  } else if (btn.dataset.del) {
    const ok1 = await uiConfirm({ title: "确认删除？", body: "将该目录移入系统回收站（可在回收站还原）。\n\n" + btn.dataset.del, danger: true });
    if (!ok1) return;
    let r;
    try { r = await post("/api/delete", { tasks: [{ path: btn.dataset.del, app: "" }] }); }
    catch (e) { toast("删除请求失败：" + e.message); return; }
    toast(r.results[0].ok ? `已移入回收站（${fmtMs(r.total_ms)}）` : r.results[0].msg);
    dropTasks(r.results.filter(x => x.ok).map(x => x.path));
  }
});

/* 自绘确认框 —— 替代原生 confirm/prompt（内置 Webview 会屏蔽原生弹窗） */
function uiConfirm({ title, body, word, danger }) {
  return new Promise(resolve => {
    const dlg = $("#confirmDlg");
    $("#cfTitle").textContent = title;
    $("#cfBody").textContent = body;
    const wordWrap = $("#cfWordWrap");
    wordWrap.classList.toggle("hidden", !word);
    const input = $("#cfWord");
    input.value = "";
    $("#cfWordHint").textContent = "「" + (word || "") + "」";
    const okBtn = $("#cfOk");
    okBtn.className = danger ? "danger" : "primary";
    okBtn.disabled = !!word;
    input.oninput = () => { okBtn.disabled = input.value.trim() !== word; };
    input.onkeydown = e => { if (e.key === "Enter" && !okBtn.disabled) finish(true); };
    function finish(v) {
      dlg.close();
      $("#cfOk").onclick = null; $("#cfCancel").onclick = null;
      dlg.removeEventListener("close", onClose);
      resolve(v);
    }
    function onClose() { resolve(false); }
    okBtn.onclick = () => finish(true);
    $("#cfCancel").onclick = () => finish(false);
    dlg.addEventListener("close", onClose, { once: true });
    dlg.showModal();
    if (word) input.focus();
  });
}

$("#btnSelAll").addEventListener("click", () => {
  DATA.tasks.filter(t => ["deleted_residual", "orphan"].includes(t.status)).forEach(t => selected.add(t.id));
  renderList(); renderSelBar(); toast("已勾选全部残留任务");
});

$("#btnDeleteSel").addEventListener("click", async () => {
  const sel = DATA.tasks.filter(t => selected.has(t.id));
  if (!sel.length) { toast("请先勾选要删除的任务"); return; }
  const prot = sel.filter(t => t.external);
  const safe = sel.filter(t => !t.external);
  if (!safe.length) { toast(`已选 ${sel.length} 项全部是「工作区外」目录，已拦截。请逐个用 🔒 解锁删除`); return; }
  const activeN = safe.filter(t => t.status === "active").length;
  const size = safe.reduce((a, t) => a + (t.size || 0), 0);
  let msg = `将 ${safe.length} 个目录移入系统回收站，共 ${fmtSize(size)}（可在回收站还原）。\n\n`;
  msg += safe.slice(0, 12).map(t => "· " + (t.title || "(无标题)") + "  →  " + t.path).join("\n");
  if (safe.length > 12) msg += `\n… 等共 ${safe.length} 项`;
  if (activeN) msg += `\n\n🔴 其中 ${activeN} 个是「进行中」任务，移走会破坏软件正在用的工作区！`;
  if (prot.length) msg += `\n\n🛡️ 另有 ${prot.length} 个「工作区之外」目录已被自动排除（疑似自有项目）：\n` +
    prot.slice(0, 6).map(t => "　⛔ " + t.path).join("\n") +
    (prot.length > 6 ? `\n　… 等 ${prot.length} 项` : "") +
    "\n如需删除这些，请对单个任务用 🔒 解锁确认。";
  const ok1 = await uiConfirm({ title: "确认批量删除？", body: msg, danger: true });
  if (!ok1) return;
  const tasks = safe.map(t => ({ path: t.path, app: t.app }));
  const bd = $("#btnDeleteSel");
  bd.disabled = true; bd.textContent = "⏳ 删除中…";
  let r;
  try { r = await post("/api/delete", { tasks }); }
  catch (e) {
    bd.disabled = false; bd.textContent = "❌ 删除(回收站)";
    showResult("删除请求失败", "服务端无响应或连接中断：\n" + e.message +
      "\n\n请关闭服务黑窗口，重新双击「启动-AI任务管家.bat」后再试。\n（若目录正被 AI 软件占用/锁定，请先退出该软件）");
    return;
  }
  finally { bd.disabled = false; bd.textContent = "❌ 删除(回收站)"; }
  const okN = r.results.filter(x => x.ok).length;
  showResult(`已移入回收站：${okN}/${tasks.length} · 用时 ${r.total_ms}ms`,
    "性能明细（每项耗时）:\n" + r.results.map(x => x.ok
      ? `✔ ${fmtMs(x.ms)} ${x.mode} ${x.path}`
      : `✘ ${x.path} — ${x.msg}`).join("\n") +
    (prot.length ? `\n\n🛡️ 已保护 ${prot.length} 个工作区外目录（未删除）。` : ""));
  // 「不存在」= 幽灵条目（早已删掉），同样从列表剪掉
  dropTasks(r.results.filter(x => x.ok || (x.msg || "").includes("目录不存在")).map(x => x.path));
});

$("#btnBackupSel").addEventListener("click", async () => {
  const tasks = DATA.tasks.filter(t => selected.has(t.id)).map(t => ({ path: t.path, app: t.app, title: t.title }));
  if (!tasks.length) { toast("请先勾选要备份的任务"); return; }
  const ok = await uiConfirm({ title: "备份所选", body: `将备份 ${tasks.length} 个任务目录到「~/AI任务备份」，继续？\n\n` + tasks.slice(0, 12).map(t => "· " + t.title).join("\n") + (tasks.length > 12 ? `\n… 等共 ${tasks.length} 项` : "") });
  if (!ok) return;
  $("#btnBackupSel").disabled = true; $("#btnBackupSel").textContent = "备份中…";
  try {
    const r = await post("/api/backup", { tasks });
    const okN = r.results.filter(x => x.ok).length;
    showResult(`备份完成：${okN}/${tasks.length}`, r.results.map(x => x.ok ? "✔ " + x.path + "\n   → " + x.dest + " (" + fmtSize(x.size) + ")" : "✘ " + x.path + " — " + x.msg).join("\n"));
  } finally {
    $("#btnBackupSel").disabled = false; $("#btnBackupSel").textContent = "📦 备份所选";
  }
});

$("#btnRecycleSel").addEventListener("click", async () => {
  const sel = DATA.tasks.filter(t => selected.has(t.id));
  const prot = sel.filter(t => t.external);
  const safe = sel.filter(t => !t.external);
  if (!safe.length) { toast(`已选 ${sel.length} 项全部是「工作区外」目录，已拦截`); return; }
  const risky = safe.filter(t => t.status === "active");
  let msg = `将 ${safe.length} 个目录移入「AI任务回收区」（可还原，不删除）。` +
    (prot.length ? `\n\n🛡️ 另有 ${prot.length} 个「工作区之外」目录已被自动排除。` : "") + "\n\n";
  msg += safe.slice(0, 12).map(t => "· " + (t.title || "(无标题)")).join("\n");
  if (safe.length > 12) msg += `\n… 等共 ${safe.length} 项`;
  if (risky.length) msg += `\n\n⚠ 其中 ${risky.length} 个是「进行中」任务，移走可能影响软件使用！`;
  const ok = await uiConfirm({ title: "移入回收区", body: msg, danger: risky.length > 0 });
  if (!ok) return;
  const tasks = safe.map(t => ({ path: t.path, app: t.app }));
  const r = await post("/api/recycle", { tasks });
  const okN = r.results.filter(x => x.ok).length;
  showResult(`已移入回收区：${okN}/${tasks.length}`, "位置: " + r.quarantine + "\n每个目录都在 manifest.json 中登记了原路径，可随时还原。" +
    (prot.length ? `\n🛡️ 另有 ${prot.length} 个工作区外目录已保护（未处理）。` : "") + "\n\n" + r.results.map(x => (x.ok ? "✔ " : "✘ ") + x.path + (x.ok ? "" : " — " + x.msg)).join("\n"));
  selected.clear();
  dropTasks(r.results.filter(x => x.ok).map(x => x.path));
});

function showResult(title, body) {
  $("#resultTitle").textContent = title;
  $("#resultBody").textContent = body;
  $("#resultDlg").showModal();
}
$("#resultClose").addEventListener("click", () => $("#resultDlg").close());

/* 自定义目录管理 */
let CONF = { sources: [], custom_dirs: [] };
$("#btnCustom").addEventListener("click", async () => {
  $("#customInput").value = "";
  renderCustomList();
  $("#customDlg").showModal();
});
function renderCustomList() {
  $("#customList").innerHTML = CONF.custom_dirs.length
    ? CONF.custom_dirs.map((d, i) => `<div>${esc(d)} <button class="small ghost" data-rm="${i}">移除</button></div>`).join("")
    : '<div>（暂无自定义目录）</div>';
}
$("#customList").addEventListener("click", e => {
  const b = e.target.closest("button[data-rm]"); if (!b) return;
  CONF.custom_dirs.splice(+b.dataset.rm, 1);
  post("/api/config", { custom_dirs: CONF.custom_dirs }).then(renderCustomList);
});
$("#customSave").addEventListener("click", async () => {
  const lines = $("#customInput").value.split(/\n+/).map(s => s.trim()).filter(Boolean);
  if (lines.length) {
    CONF.custom_dirs = [...new Set([...CONF.custom_dirs, ...lines])];
    await post("/api/config", { custom_dirs: CONF.custom_dirs });
    $("#customInput").value = "";
    renderCustomList(); render();
    toast("已保存，下次扫描将包含这些目录");
  }
  $("#customDlg").close();
});
$("#customClose").addEventListener("click", () => $("#customDlg").close());

async function refreshData() {
  DATA = await api("/api/result");
  render();
}

/* ================= 缓存体检页 ================= */
const LV = { safe: ["✅ 可安全清理", "lv-safe"], caution: ["⚠️ 谨慎", "lv-caution"], never: ["⛔ 别碰", "lv-never"] };

function switchTab(tab) {
  currentTab = tab;
  $("#tabTask").classList.toggle("on", tab === "task");
  $("#tabCache").classList.toggle("on", tab === "cache");
  $("#taskToolbar").classList.toggle("hidden", tab !== "task");
  $("#cacheToolbar").classList.toggle("hidden", tab !== "task" ? false : true);
  $("#stats").classList.toggle("hidden", false);
  render();
}
$("#tabTask").addEventListener("click", () => switchTab("task"));
$("#tabCache").addEventListener("click", () => switchTab("cache"));

$("#btnCacheScan").addEventListener("click", async () => {
  $("#progress").classList.remove("hidden");
  $("#progressText").textContent = "缓存体检中…";
  try {
    CACHE = await api("/api/caches");
    selCache.clear();
    const hint = $("#cacheHint");
    if (hint) hint.textContent = `👻 ${CACHE.items.filter(i => i.orphan).length}`;
    switchTab("cache");
    toast(`缓存体检完成，${CACHE.items.length} 项`);
  } catch (e) { toast("体检失败: " + e.message); }
  finally { $("#progress").classList.add("hidden"); }
});

function visibleCaches() {
  return CACHE.items.filter(it => {
    if (cfilter === "orphan") return it.orphan;
    if (cfilter !== "all" && it.level !== cfilter) return false;
    return true;
  }).filter(it => {
    if (!ckeyword) return true;
    const k = ckeyword.toLowerCase();
    return (it.label || "").toLowerCase().includes(k) || (it.path || "").toLowerCase().includes(k) || (it.task_title || "").toLowerCase().includes(k);
  });
}

function renderCacheStats() {
  const items = CACHE.items;
  if (!items.length) { $("#stats").innerHTML = ""; return; }
  const sz = lv => items.filter(i => i.level === lv).reduce((a, i) => a + i.size, 0);
  const orphan = items.filter(i => i.orphan);
  $("#stats").innerHTML = `
    <div class="stat"><b>${items.length}</b><span>缓存项</span></div>
    <div class="stat lvl-ok"><b>${fmtSize(sz("safe"))}</b><span>✅ 可安全清理</span></div>
    <div class="stat danger"><b>${fmtSize(orphan.reduce((a, i) => a + i.size, 0))}</b><span>👻 任务已删的残留</span></div>
    <div class="stat lvl-warn"><b>${fmtSize(sz("caution"))}</b><span>⚠️ 谨慎</span></div>
    <div class="stat lvl-never"><b>${fmtSize(sz("never"))}</b><span>⛔ 别碰</span></div>`;
}

function renderCacheList() {
  const main = $("#list");
  if (!CACHE.items.length) {
    main.innerHTML = `<div class="empty">还没有缓存数据。点击右上「🧹 缓存体检」扫描 WorkBuddy / 千问 / 搭子 / DSH / 豆包 的缓存与派生数据。</div>`;
    return;
  }
  const items = visibleCaches();
  if (!items.length) { main.innerHTML = `<div class="empty">没有符合条件的缓存项</div>`; return; }
  const byApp = {};
  items.forEach(it => (byApp[it.app] = byApp[it.app] || []).push(it));
  let html = "";
  for (const app of Object.keys(byApp).sort()) {
    const list = byApp[app];
    const asz = list.reduce((a, i) => a + i.size, 0);
    html += `<section class="group"><div class="group-head"><h2>${APP_NAMES[app] || app}</h2><span class="gcount">${list.length} 项 · ${fmtSize(asz)}</span></div>`;
    html += `<table><thead><tr>
      <th style="width:34px"><input type="checkbox" class="csel-all" data-all="${app}"></th>
      <th>缓存项 / 关联任务</th><th>级别</th><th>清理后果</th><th>大小</th><th>操作</th></tr></thead><tbody>`;
    for (const it of list) {
      const lv = LV[it.level] || ["?", ""];
      const cleanable = it.level !== "never";
      const cons = it.level === "safe" ? "自动重生成，无损失" : it.level === "caution" ? (it.note || "有代价但可恢复") : (it.note || "删除会丢失历史/功能");
      html += `<tr>
        <td>${cleanable ? `<input type="checkbox" class="csel" data-id="${it.id}" ${selCache.has(it.id) ? "checked" : ""}>` : `<span title="别碰">🚫</span>`}</td>
        <td class="title-cell"><div class="t">${it.orphan ? "👻 " : ""}${esc(it.label)}</div>
          ${it.task_title ? `<div class="path" style="color:var(--purple)">↳ 任务：${esc(it.task_title)}${it.task_exists === false ? "（已删除）" : ""}</div>` : ""}
          <div class="path">${esc(it.path)}</div></td>
        <td><span class="badge ${lv[1]}">${lv[0]}</span>${it.orphan ? ` <span class="badge orphan-tag">残留</span>` : ""}</td>
        <td class="cons-cell">${esc(cons)}</td>
        <td class="mono">${fmtSize(it.size)}</td>
        <td class="actions">
          <button data-copen="${esc(it.path)}" title="打开目录">📂</button>
        </td></tr>`;
    }
    html += "</tbody></table></section>";
  }
  main.innerHTML = html;
}

function renderCacheSelBar() {
  const sel = CACHE.items.filter(i => selCache.has(i.id));
  const size = sel.reduce((a, i) => a + i.size, 0);
  const bar = $("#selbar");
  bar.classList.toggle("has", sel.length > 0);
  $("#selInfo").textContent = sel.length ? `已选 ${sel.length} 个缓存项` : "勾选要清理的缓存（🚫 别碰项不可选）";
  $("#selSize").textContent = sel.length ? `共 ${fmtSize(size)}` : "";
  $("#btnClearSel").classList.toggle("hidden", !sel.length);
}

$("#csearch").addEventListener("input", e => { ckeyword = e.target.value.trim(); renderCacheList(); });
$("#cfilters").addEventListener("click", e => {
  const b = e.target.closest(".cbtn"); if (!b) return;
  document.querySelectorAll(".cbtn").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); cfilter = b.dataset.cf; renderCacheList();
});

$("#btnSelSafe").addEventListener("click", () => {
  visibleCaches().filter(i => i.level === "safe").forEach(i => selCache.add(i.id));
  renderCacheList(); renderCacheSelBar(); toast("已勾选全部「可安全清理」项");
});
$("#btnCleanSel").addEventListener("click", async () => {
  const sel = CACHE.items.filter(i => selCache.has(i.id));
  if (!sel.length) { toast("请先勾选要清理的缓存"); return; }
  const size = sel.reduce((a, i) => a + i.size, 0);
  const orphanN = sel.filter(i => i.orphan).length;
  let msg = `将 ${sel.length} 个缓存项移入系统回收站，共 ${fmtSize(size)}。`;
  if (orphanN) msg += `\n其中 ${orphanN} 个是「任务已删除」的残留，纯白捡空间。`;
  msg += "\n\n⚠ 清理前请先退出对应 AI 软件，否则被占用的文件删不掉、还可能影响正在运行的程序。\n（回收项均为「可安全清理/谨慎」级，「别碰」不会被选中）";
  const ok = await uiConfirm({ title: "确认清理缓存？", body: msg, danger: true });
  if (!ok) return;
  const bd = $("#btnCleanSel");
  bd.disabled = true; bd.textContent = "⏳ 清理中…";
  let r;
  try {
    r = await post("/api/delete", { tasks: sel.map(i => ({ path: i.path, app: "__cache__", level: i.level })) });
  } catch (e) {
    bd.disabled = false; bd.textContent = "🧹 清理所选";
    showResult("清理请求失败", "服务端无响应或连接中断：\n" + e.message + "\n\n请重启「启动-AI任务管家.bat」后再试（清理前建议先退出对应 AI 软件）。");
    return;
  } finally { bd.disabled = false; bd.textContent = "🧹 清理所选"; }
  const okN = r.results.filter(x => x.ok).length;
  showResult(`已清理 ${okN}/${sel.length} 项 · 释放约 ${fmtSize(size)} · 用时 ${r.total_ms}ms`,
    "性能明细:\n" + r.results.map(x => x.ok ? `✔ ${fmtMs(x.ms)} ${x.path}` : `✘ ${x.path} — ${x.msg}`).join("\n"));
  const gone = new Set(r.results.filter(x => x.ok).map(x => x.path));
  CACHE.items = CACHE.items.filter(i => !gone.has(i.path));
  gone.forEach(p => { const it = CACHE.items.find(x => x.path === p); if (it) selCache.delete(it.id); });
  selCache.clear();
  renderCacheStats(); renderCacheList(); renderCacheSelBar();
});

$("#list").addEventListener("click", e => {
  if (currentTab !== "cache") return;
  const b = e.target.closest("button[data-copen]"); if (b) post("/api/open", { path: b.dataset.copen });
});
$("#list").addEventListener("change", e => {
  if (currentTab !== "cache") return;
  const cb = e.target.closest(".csel");
  if (cb) { cb.checked ? selCache.add(cb.dataset.id) : selCache.delete(cb.dataset.id); renderCacheSelBar(); return; }
  const all = e.target.closest(".csel-all");
  if (all) {
    const app = all.dataset.all;
    visibleCaches().filter(i => i.app === app && i.level !== "never").forEach(i => all.checked ? selCache.add(i.id) : selCache.delete(i.id));
    renderCacheList(); renderCacheSelBar();
  }
});

/* 删除/回收后即时更新：从本地结果中移除已处理目录，重渲染并同步选择 */
function dropTasks(paths) {
  const gone = new Set(paths.map(p => p.replace(/\//g, "\\").toLowerCase()));
  const removed = DATA.tasks.filter(t => gone.has(t.path.replace(/\//g, "\\").toLowerCase()));
  DATA.tasks = DATA.tasks.filter(t => !gone.has(t.path.replace(/\//g, "\\").toLowerCase()));
  removed.forEach(t => selected.delete(t.id));
  render();
  toast(`已移除 ${removed.length} 项，剩余 ${DATA.tasks.length} 个任务`);
}

(async function init() {
  try {
    CONF = await api("/api/config");
    document.querySelectorAll("#sourceChips input").forEach(i => { i.checked = CONF.sources.includes(i.dataset.src); });
    DATA = await api("/api/result");
    render();
    try {
      const c = await api("/api/caches?cached=1");
      if (c && c.items && c.items.length) {
        CACHE = c;
        const hint = $("#cacheHint");
        if (hint) hint.textContent = `👻 ${c.items.filter(i => i.orphan).length}`;
        if (currentTab === "cache") render();
      }
    } catch (_) {}
    const st = await api("/api/status");
    if (st.scanning) { $("#progress").classList.remove("hidden"); poll(); }
    else if (DATA.tasks.length) toast(`已加载上次扫描结果（${DATA.tasks.length} 个任务）`);
  } catch (e) { console.error(e); }
})();
