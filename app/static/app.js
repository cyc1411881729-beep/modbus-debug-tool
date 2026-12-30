"use strict";
var AREA = {
  coil: {label: "线圈", ref: 1, readFc: "FC01", bit: true, writable: true, countKey: "coilCount"},
  discrete: {label: "离散输入", ref: 10001, readFc: "FC02", bit: true, writable: false, countKey: "discreteCount"},
  holding: {label: "保持寄存器", ref: 40001, readFc: "FC03", bit: false, writable: true, countKey: "holdingCount"},
  input: {label: "输入寄存器", ref: 30001, readFc: "FC04", bit: false, writable: false, countKey: "inputCount"}
};
var AREAS = ["coil", "discrete", "holding", "input"];
var LOG_LABEL = {conn: "连接", frame: "报文", write: "写入", error: "异常", system: "系统", config: "配置"};
var S = {
  cfg: null, values: {}, times: {}, masterTimes: {}, masterValues: {}, masterAuto: {}, masterConns: {}, slaveConns: {}, slaveStats: {}, slaveTemplates: [], showConns: false, version: "", webPort: 0, webEngine: "", configFile: "", logFile: "",
  portErrors: {}, running: true, slaveId: "", masterId: "", deviceKind: "slave", area: "coil",
  search: "", rangeStart: 0, editor: null, notice: "",
  logs: [], logSince: 0, logScope: {kind: "all", id: ""}, logFilter: "all",
  logScroll: true, showDelta: true,
  fc: 3, masterAddr: "0", masterValue: "10", masterResult: null,
  scanResults: {}, watchValues: {}, pointValues: {}, writeFeedback: {}, polling: false, writeTarget: null,
  pausedSlaves: [], masterPage: 0, fcOpen: false,
  batchOpen: false, confirmImport: false, confirmReset: false, codeShown: false,
  uiInit: false, saveTimer: null, cfgDirty: false
};
var pollDueGroups = {};  // 轮询按间隔分组：key=有效间隔ms，value=下一次到期时间
var pollOnceDone = {};   // 只轮询一次的点位 id -> 已读完（间隔为 0 的点位）
var pollInFlight = {};
var pollGroupInFlight = {};  // 间隔组 -> 正在发命令（等响应+间隔等待）
var writeFeedbackTimers = {};
function $(id) { return document.getElementById(id); }
function esc(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function uid() { return Math.random().toString(36).slice(2, 9) + Date.now().toString(36).slice(-4); }
function clone(o) { return JSON.parse(JSON.stringify(o)); }
// HTML 没变就不写 DOM：SSE 推送频繁，全量 innerHTML 重建会触发
// 浏览器强制同步布局（[Violation] Forced reflow）。缓存上次 HTML，
// 相同直接跳过（也顺带保住输入焦点/已输入内容）。
function setHtml(el, html) {
  if (!el || el._lastHtml === html) return false;
  el._lastHtml = html;
  el.innerHTML = html;
  return true;
}
// SSE 多条推送合并到下一帧只渲染一次
var _raf = window.requestAnimationFrame
  ? function (fn) { return window.requestAnimationFrame(fn); }
  : function (fn) { return setTimeout(fn, 16); };
var _renderAllQueued = false, _renderLogsQueued = false;
function scheduleRenderAll() {
  if (_renderAllQueued) return;
  _renderAllQueued = true;
  _raf(function () { _renderAllQueued = false; renderAll(); });
}
// 日志渲染不得阻塞点击：SSE 日志先累积，每 250ms 批量刷一次 DOM；
// 用户正在交互（下拉/输入聚焦、弹窗打开）或页面不可见时暂停重渲染、
// 只累积，交互结束再补刷。日志 DOM 上限 500 条（renderLogs 里删旧）。
function userInteracting() {
  var ae = document.activeElement;
  var tag = ae ? (ae.tagName || "").toLowerCase() : "";
  if (tag === "input" || tag === "textarea" || tag === "select") return true;
  if (S.editor) return true;  // 弹窗打开
  return false;
}
function scheduleRenderLogs() {
  if (_renderLogsQueued) return;
  _renderLogsQueued = true;
  setTimeout(function flushLogs() {
    if (document.hidden || userInteracting()) {
      setTimeout(flushLogs, 500);  // 暂停渲染只累积，稍后再补刷
      return;
    }
    _renderLogsQueued = false;
    renderLogs();
  }, 250);
}
function isEditingIn(el) {
  // 输入框聚焦/编辑期间不重渲染该区域，避免手机键盘被刷新收起、输入丢失。
  var ae = document.activeElement;
  if (!ae || !el || !el.contains(ae)) return false;
  var tag = (ae.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select";
}
function refAddr(area, addr) { var r = String(AREA[area].ref + addr); while (r.length < 5) r = "0" + r; return r; }
function pointRef(area, unitId, addr) { return unitId + "!" + refAddr(area, addr); }
// 解析 "1!10001"（Unit!参考地址）或纯协议地址，返回 {unitId, address} 或 null。
// 参考地址按区换算：离散 10001->0、输入 30001->0、保持 40001->0、线圈 00001->0；
// 不在参考范围的按协议地址。unitField 是单独填的站号（没写 ! 时用它）。
function parseUnitAddress(area, text, unitField) {
  text = String(text == null ? "" : text).trim();
  var m = /^(\d{1,3})\s*!\s*(\d{1,5})$/.exec(text);
  if (m) {
    var unit = Number(m[1]), addr = Number(m[2]), base = AREA[area].ref;
    if (area === "coil") {
      if ((m[2].length >= 5 || addr >= 1000) && addr >= 1 && addr <= 9999) addr = addr - 1;
    } else if (addr >= base && addr <= base + 9999) addr = addr - base;
    return {unitId: unit, address: addr};
  }
  if (/^\d{1,5}$/.test(text)) return {unitId: unitField, address: Number(text)};
  return null;
}
function connWithUnit(master, unitId) {
  var conn = clone(master);
  conn.unitId = unitId;
  return conn;
}
function protocolLabel(p) { return p === "both" ? "TCP+RTU 双协议（自动识别）" : p === "rtu" ? "TCP 转 RTU（RTU over TCP）" : "标准 Modbus TCP"; }
function areaCount(slave, area) { return slave[AREA[area].countKey]; }
function behaviorLabel(b) {
  if (!b || b.kind === "static") return "";
  if (b.kind === "increment") return "每 " + b.intervalSec + "s +" + b.step + "（" + b.min + "~" + b.max + " 循环）";
  if (b.kind === "decrement") return "每 " + b.intervalSec + "s −" + b.step + "（" + b.min + "~" + b.max + " 循环）";
  if (b.kind === "random") return "每 " + b.intervalSec + "s 随机 " + b.min + "~" + b.max;
  if (b.kind === "toggle") return "每 " + b.intervalSec + "s 翻转";
  if (b.kind === "sine") return "正弦 " + b.min + "~" + b.max + "，周期 " + b.intervalSec + "s";
  return b.kind;
}
function curSlave() {
  if (!S.cfg) return null;
  for (var i = 0; i < S.cfg.slaves.length; i++) if (S.cfg.slaves[i].id === S.slaveId) return S.cfg.slaves[i];
  return S.cfg.slaves[0] || null;
}
function curMaster() {
  if (!S.cfg) return null;
  for (var i = 0; i < S.cfg.masters.length; i++) if (S.cfg.masters[i].id === S.masterId) return S.cfg.masters[i];
  return S.cfg.masters[0] || null;
}
function pointAt(slaveId, area, addr) {
  for (var i = 0; i < S.cfg.points.length; i++) {
    var p = S.cfg.points[i];
    if (p.slaveId === slaveId && p.area === area && p.address === addr) return p;
  }
  return null;
}
function valueOf(slaveId, area, addr) {
  var k = slaveId + ":" + area + ":" + addr;
  if (k in S.values) return S.values[k];
  var p = pointAt(slaveId, area, addr);
  return p ? p.value : 0;
}
function fmtPointTime(ts) {
  if (!ts) return "—";
  var d = new Date(ts * 1000);
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  var hms = pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  var today = new Date();
  var sameDay = d.getFullYear() === today.getFullYear() && d.getMonth() === today.getMonth() &&
    d.getDate() === today.getDate();
  return sameDay ? hms : (pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + hms);
}
function fmtDuration(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 60) return sec + " 秒";
  if (sec < 3600) return Math.floor(sec / 60) + " 分 " + (sec % 60) + " 秒";
  return Math.floor(sec / 3600) + " 小时 " + Math.floor((sec % 3600) / 60) + " 分";
}
function pointTimesHtml(entry) {
  entry = entry || {};
  return '<div class="pc-foot"><span>修改 ' + fmtPointTime(entry.modified) + "</span></div>";
}
function readTimeHtml(entry) {
  entry = entry || {};
  return '<span class="pc-readtime" title="读取时间">读取 ' + fmtPointTime(entry.read) + "</span>";
}
function slavePointTimes(slaveId, area, addr) {
  return S.times[slaveId + ":" + area + ":" + addr] || {};
}
function masterPointTimes(master, area, unitId, addr) {
  return S.masterTimes[master.id + ":" + area + ":" + unitId + ":" + addr] || {};
}
function markMasterPointTime(master, area, unitId, addr, kind) {
  if (!master) return;
  var k = master.id + ":" + area + ":" + unitId + ":" + addr;
  var entry = S.masterTimes[k] || {modified: null, read: null};
  entry[kind] = Date.now() / 1000;
  S.masterTimes[k] = entry;
}
function showToast(msg, kind) {
  // 全局 toast 小弹窗：成功绿色约 2 秒自动消失，失败红色约 4 秒带关闭
  var root = $("toastRoot");
  if (!root || !msg) return;
  var isError = kind === "error" ||
    /失败|异常|看不懂|要在|不能|不存在|选错/.test(msg);
  while (root.childElementCount >= 4) root.removeChild(root.firstElementChild);
  var toast = document.createElement("div");
  toast.className = "toast" + (isError ? " toast-error" : "");
  toast.setAttribute("role", "status");
  var text = document.createElement("span");
  text.textContent = msg;
  toast.appendChild(text);
  var timer = setTimeout(function () { toast.remove(); }, isError ? 4000 : 2000);
  if (isError) {
    var close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.textContent = "✕";
    close.setAttribute("aria-label", "关闭提示");
    close.addEventListener("click", function () {
      clearTimeout(timer); toast.remove();
    });
    toast.appendChild(close);
  }
  root.appendChild(toast);
}
function setNotice(msg, kind) {
  S.notice = msg;
  var el = $("notice");
  el.textContent = msg;
  el.className = "notice hidden";  // 行内提示统一改走 toast 小弹窗
  if (msg) showToast(msg, kind);
}
function api(path, body) {
  var opts = {headers: {"Content-Type": "application/json"}};
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  return fetch(path, opts).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (data) {
      if (!r.ok) throw new Error(data.error || ("请求失败 HTTP " + r.status));
      return data;
    });
  });
}
function applyServerConfig(cfg, warnings) {
  S.cfg = cfg;
  if (warnings && warnings.length) setNotice(warnings.join("；"));
}
function saveConfig(next, msg, quiet) {
  S.cfg = next;
  S.cfgDirty = true;  // 保存期间 SSE 推来的旧状态不许覆盖刚改的配置
  renderAll();
  return api("/api/config", {config: next, quiet: !!quiet}).then(function (data) {
    S.cfgDirty = false;
    if (data.configRev) S.cfgRev = Math.max(S.cfgRev || 0, data.configRev);
    applyServerConfig(data.config, data.warnings);
    if (msg) setNotice(msg);
    renderAll();
    pollLogs();
  }).catch(function (e) {
    S.cfgDirty = false;
    setNotice("保存失败：" + e.message);
    refreshState();
  });
}
function saveQuietDebounced() {
  S.cfgDirty = true;
  if (S.saveTimer) clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(function () {
    var payload = S.cfg;
    api("/api/config", {config: payload, quiet: true}).then(function (data) {
      if (data.configRev) S.cfgRev = Math.max(S.cfgRev || 0, data.configRev);
      if (S.cfg === payload) { S.cfg = data.config; S.cfgDirty = false; }
    }).catch(function (e) { setNotice("保存设置失败：" + e.message); });
  }, 300);
}
function persistUi() {
  if (!S.cfg) return;
  S.cfg.ui = {slaveId: S.slaveId, masterId: S.masterId, area: S.area};
  saveQuietDebounced();
}
function localSet(slaveId, area, addr, value) {
  api("/api/set", {slaveId: slaveId, area: area, address: addr, value: value})
    .then(function () { refreshState(); pollLogs(); })
    .catch(function (e) { setNotice("改值失败：" + e.message); });
}
function renderControl() {
  $("saveStatus").textContent = S.cfg
    ? "配置已保存到 " + (S.configFile.split("/").pop() || "modbus_config.yaml") + " · " + S.webEngine
    : "加载中…";
  $("version").textContent = S.version || "–";
  $("versionBadge").textContent = "版本 " + (S.version || "–");
  $("webEngine").textContent = S.webEngine || "FastAPI";
  $("configPath").textContent = S.configFile || "–";
  if (S.logFile) $("logFileName").textContent = S.logFile.split("/").pop();
}
function renderSlaveTabs() {
  var slave = curSlave();
  var master = curMaster();
  var html = "";
  S.cfg.slaves.forEach(function (s) {
    var active = S.deviceKind === "slave" && slave && s.id === slave.id;
    html += '<button type="button" class="' + (active ? "btn-active" : "btn") +
      '" aria-pressed="' + active + '" data-action="select-slave" data-id="' + esc(s.id) + '">' +
      "从站 · " + esc(s.name) + ' <span class="mono" style="font-size:12px;opacity:.8">U' + s.unitId + " :" + s.port +
      (s.protocol === "rtu" ? " RTU" : s.protocol === "both" ? " TCP+RTU" : "") + "</span></button>";
  });
  S.cfg.masters.forEach(function (m) {
    var active = S.deviceKind === "master" && master && m.id === master.id;
    html += '<button type="button" class="' + (active ? "btn-active" : "btn") +
      '" aria-pressed="' + active + '" data-action="select-master-device" data-id="' + esc(m.id) + '">' +
      "主站 · " + esc(m.name) + ' <span class="mono" style="font-size:12px;opacity:.8">' + esc(m.host) + ":" + m.port +
      " " + (m.protocol === "rtu" ? "RTU" : "TCP") + "</span></button>";
  });
  html += '<button type="button" class="btn-primary" data-action="add-device">＋ 添加设备</button>';
  setHtml($("slaveTabs"), html);
  var isMaster = S.deviceKind === "master";
  $("pointsSection").className = "card" + (isMaster ? " hidden" : "");
  $("masterSection").className = "card" + (isMaster ? "" : " hidden");
}
function masterConnToggleHtml(m) {
  // 断开/连接只显示一个：已连接（或重连中）显示「断开连接」，断开显示「连接」
  var c = S.masterConns[m.id];
  var on = c && !c.manualOff && (c.state === "connected" || c.state === "reconnecting");
  return on
    ? '<button type="button" class="btn" data-action="master-disconnect">断开连接</button>'
    : '<button type="button" class="btn" data-action="master-connect">连接</button>';
}
function renderSlaveCard() {
  if (isEditingIn($("deviceCard"))) return;
  if (S.deviceKind === "master") {
    var m = curMaster();
    if (!m) { $("deviceCard").innerHTML = '<p class="empty">还没有主站设备，点「添加设备」选主站添加。</p>'; return; }
    $("deviceCard").innerHTML =
      '<div class="flexwrap" style="gap:8px 16px">' +
      '<span style="font-weight:700">主站 · ' + esc(m.name) + "</span>" +
      '<span class="mono" style="font-size:14px">连接 ' + esc(m.host) + ":" + m.port + "</span>" +
      '<span class="meta">' + protocolLabel(m.protocol) + " · 超时 " + m.timeoutSec + "s · 指令发送间隔 " +
      (m.cmdIntervalMs || 0) + "ms" + (m.cmdIntervalMs ? "（每发一条指令等待该时间才发送下一条）" : "（0=不等待）") +
      " · 自动连接" + (m.autoConnect ? "开" : "关") + " · 站号在点位上（1!10001）</span>" +
      connBadgeHtml(m) +
      '<span style="margin-left:auto" class="flexwrap">' +
      masterConnToggleHtml(m) +
      '<button type="button" class="btn" data-action="export-device" data-type="master" data-id="' + esc(m.id) + '" title="导出单设备（包含点位）：只导出这台主站设备，含配置里四个区的点位（与当前选中的区无关）">导出单设备（包含点位）</button>' +
      '<button type="button" class="btn" data-action="edit-master-yaml">编辑设备</button></span></div>' +
      '<div class="area-grid">' + AREAS.map(function (a) {
        var watched = m.watch.filter(function (w) { return w.area === a; }).length;
        return '<button type="button" class="area-btn" aria-pressed="' + (S.area === a) +
          '" data-action="select-area" data-area="' + a + '"><b>' + AREA[a].label + "</b>" +
          "<span>" + AREA[a].readFc + " · 参考地址 " + refAddr(a, 0) + " 起</span>" +
          "<span>点位 " + watched + " 个</span></button>";
      }).join("") + runtimeTabHtml() + "</div>";
    return;
  }
  var slave = curSlave();
  if (!slave) { $("deviceCard").innerHTML = '<p class="empty">还没有从站设备。点上方「＋ 添加设备」选从站添加（默认 Modbus RTU 和 TCP 双协议），或点顶部「恢复」导入备份。</p>'; return; }
  var html = '<div class="flexwrap" style="gap:8px 16px">' +
    '<span style="font-weight:700"><span class="led' + (S.running && S.pausedSlaves.indexOf(slave.id) < 0 ? " led-on" : "") + '"></span> ' + esc(slave.name) + "</span>" +
    '<span class="mono" style="font-size:14px">Unit ID ' + slave.unitId + " · TCP 端口 " + slave.port + "</span>" +
    '<span class="meta">' + protocolLabel(slave.protocol) + " · 主站连接：电脑的局域网 IP : " + slave.port + "，站号填 " + slave.unitId +
    (slave.protocol === "tcp" ? "" : " · RTU CRC 校验" + (slave.rtuCrcCheck === false ? "关（CRC 不对也应答）" : "开")) +
    " · 自动启动监听" + (slave.autoStart === false ? "关（当前不监听）" : "开") + "</span>" +
    '<button type="button" class="btn" aria-expanded="' + S.showConns + '" data-action="toggle-conns">在线 ' +
    ((S.slaveConns[slave.id] || []).length) + " 个连接 " + (S.showConns ? "▾" : "▸") + "</button>" +
    '<span style="margin-left:auto" class="flexwrap">' +
    '<button type="button" class="' + (S.pausedSlaves.indexOf(slave.id) >= 0 ? "btn-primary" : "btn") +
    '" data-action="pause-slave">' + (S.pausedSlaves.indexOf(slave.id) >= 0 ? "▶ 继续模拟" : "⏸ 暂停模拟") + "</button>" +
    '<button type="button" class="btn" data-action="reset-values">重置数值</button>' +
    '<button type="button" class="btn" data-action="export-device" data-type="slave" data-id="' + esc(slave.id) + '" title="导出单设备（包含点位）：只导出这台从站设备，含配置里四个区的点位（与当前选中的区无关）">导出单设备（包含点位）</button>' +
    '<button type="button" class="btn" data-action="edit-slave">编辑设备</button></span></div>';
  if (slave.port < 1024) {
    html += '<p class="warn-text">提示：' + slave.port + " 是特权端口，Linux/macOS 上运行可能要 sudo，或者把端口改成 1502 这类高端口（主站那边也要改一致）。</p>";
  }
  if (S.showConns) {
    var conns = S.slaveConns[slave.id] || [];
    html += '<div class="conn-list" style="margin-top:8px">';
    if (!conns.length) {
      html += '<p class="empty">当前没有主站连进来。主站连上后这里显示对方 IP:端口和连接时间。</p>';
    } else {
      html += conns.map(function (c) {
        return '<p class="mono" style="font-size:13px;margin:4px 0">● ' + esc(c.peer) +
          " · " + esc(c.protocol) + (c.unit != null ? " · 最近 Unit " + c.unit : "") +
          " · 连接于 " + fmtPointTime(c.connectedAt) + " · 已连接 " + fmtDuration(c.durationSec) + "</p>";
      }).join("");
    }
    html += "</div>";
  }
  var portErr = S.portErrors[String(slave.port)];
  if (portErr) html += '<p class="error-text" style="margin-top:8px">端口 ' + slave.port + " 监听失败：" + esc(portErr) + "</p>";
  html += '<div class="area-grid">';
  AREAS.forEach(function (a) {
    var defined = areaCount(slave, a);  // counts 生成点位总数（points 覆盖配置）
    html += '<button type="button" class="area-btn" aria-pressed="' + (S.area === a) +
      '" data-action="select-area" data-area="' + a + '"><b>' + AREA[a].label + "</b>" +
      "<span>" + AREA[a].readFc + " · 地址范围 0~" + Math.max(0, areaCount(slave, a) - 1) + "</span>" +
      "<span>点位 " + defined + " 个</span></button>";
  });
  html += runtimeTabHtml() + "</div>";
  setHtml($("deviceCard"), html);
}
function runtimeTabHtml() {
  var c = S.deviceKind === "master"
    ? S.masterConns[S.masterId] : S.slaveStats[S.slaveId];
  var online = c && c.online;
  return '<button type="button" class="area-btn" aria-pressed="' + (S.area === "runtime") +
    '" data-action="select-area" data-area="runtime"><b>运行数据</b>' +
    "<span>" + (online ? "在线" : "离线") + " · 收发统计</span>" +
    "<span>上线时间 / 数据量 / 最近收发</span></button>";
}
function fmtBytes(n) {
  n = n || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (Math.round(n / 102.4) / 10) + " KB";
  return (Math.round(n / 104857.6) / 10) + " MB";
}
function fmtDateTime(ts) {
  if (!ts) return "—";
  var d = new Date(ts * 1000);
  function pad(x) { return (x < 10 ? "0" : "") + x; }
  return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
    " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
}
function statCardHtml(label, value, sub) {
  return '<div class="point-card"><div class="pc-head"><span class="pc-title">' +
    esc(label) + '</span></div><div class="pc-value"><span class="bigval" ' +
    'style="font-size:20px">' + esc(value) + "</span></div>" +
    (sub ? '<div class="pc-foot"><span>' + esc(sub) + "</span></div>" : "") + "</div>";
}
function masterRuntimeHtml(master) {
  var c = S.masterConns[master.id] || {};
  var auto = S.masterAuto[master.id];
  var online = !!c.online;
  var html = '<p class="desc">运行数据（主站设备「' + esc(master.name) + "」连接 " +
    esc(master.host) + ":" + master.port + "）：按连接累计统计" +
    "（同 IP:端口的多个主站设备共用一条连接，统计合并；点位多 Unit 不分列），" +
    "本次运行累计、重连不清零，程序重启清零；上线时间是最近一次连接建立时间。" +
    (master.autoConnect ? "本设备已开启自动连接，启动自动连接并轮询" +
      (auto ? "（状态：" + auto.state + "）" : "") + "。" : "") + "</p>";
  html += '<div class="point-grid">' +
    statCardHtml("是否在线", online ? "在线" : "离线",
      c.manualOff ? "已手动断开" : c.state === "reconnecting" ? "重连中" : "") +
    statCardHtml("上线时间", fmtDateTime(c.connectedAt),
      online ? "已在线 " + fmtDuration(c.onlineSec) : "最近一次连接时间") +
    statCardHtml("发送数据量", fmtBytes(c.bytesSent), (c.framesSent || 0) + " 帧") +
    statCardHtml("收到数据量", fmtBytes(c.bytesRecv), (c.framesRecv || 0) + " 帧") +
    statCardHtml("最近发送", fmtDateTime(c.lastSentAt), "") +
    statCardHtml("最近收到数据", fmtDateTime(c.lastRecvAt), "") +
    statCardHtml("请求 / 响应", (c.requests || 0) + " / " + (c.responses || 0), "") +
    statCardHtml("异常响应", String(c.exceptions || 0), "超时 " + (c.timeouts || 0) + " 次") +
    statCardHtml("广播/丢弃帧", String(c.dropped || 0), "不匹配帧丢弃不断开") +
    statCardHtml("连接次数", String(c.connectCount || 0),
      "断开 " + (c.disconnects || 0) + " 次" +
      (c.lastDisconnectAt ? "，最近断开 " + fmtDateTime(c.lastDisconnectAt) : "")) +
    "</div>";
  if (c.lastError) html += '<p class="error-text">最近错误：' + esc(c.lastError) + "</p>";
  return html;
}
function slaveRuntimeHtml(slave) {
  var st = S.slaveStats[slave.id] || {};
  var conns = S.slaveConns[slave.id] || [];
  var online = !!st.online;
  var html = '<p class="desc">运行数据（从站「' + esc(slave.name) + "」Unit " +
    slave.unitId + "，端口 " + slave.port + "）：按本从站 Unit 统计帧和字节" +
    "（连接数是本端口的），本次运行累计、主站重连不清零，程序重启清零；" +
    "上线时间是当前最早一条主站连接的建立时间。" +
    (slave.autoStart === false ? "本从站已关闭自动启动监听，当前不监听端口。" : "") + "</p>";
  html += '<div class="point-grid">' +
    statCardHtml("是否在线", slave.autoStart === false ? "未监听"
      : online ? "在线（有主站连接）" : "监听中（无主站连接）",
      "当前连接 " + (st.connections || 0) + " 个") +
    statCardHtml("上线时间", fmtDateTime(st.connectedAt),
      st.connectedAt ? "已在线 " + fmtDuration(st.onlineSec) : "暂无主站连接") +
    statCardHtml("发送数据量", fmtBytes(st.bytesSent), (st.framesSent || 0) + " 帧") +
    statCardHtml("收到数据量", fmtBytes(st.bytesRecv), (st.framesRecv || 0) + " 帧") +
    statCardHtml("最近发送", fmtDateTime(st.lastSentAt), "") +
    statCardHtml("最近收到数据", fmtDateTime(st.lastRecvAt), "") +
    statCardHtml("请求 / 响应", (st.requests || 0) + " / " + (st.responses || 0), "") +
    statCardHtml("异常响应", String(st.exceptions || 0), "") +
    statCardHtml("主站连接次数", String(st.acceptCount || 0),
      "断开 " + (st.disconnects || 0) + " 次" +
      (st.lastDisconnectAt ? "，最近断开 " + fmtDateTime(st.lastDisconnectAt) : "")) +
    "</div>";
  if (conns.length) {
    html += '<div class="conn-list" style="margin-top:12px"><p style="font-weight:700;margin:4px 0">当前连接</p>' +
      conns.map(function (cn) {
        return '<p class="mono" style="font-size:13px;margin:4px 0">● ' + esc(cn.peer) +
          " · " + esc(cn.protocol) + (cn.unit != null ? " · 最近 Unit " + cn.unit : "") +
          " · 上线 " + fmtDateTime(cn.connectedAt) + " · 已在线 " + fmtDuration(cn.durationSec) + "</p>";
      }).join("") + "</div>";
  }
  return html;
}
function pointBadges(p) {
  var html = "";
  if (p && !p.writable && AREA[p.area].writable) html += '<span class="badge-ro">只读 · 主站写不进</span> ';
  if (p && !AREA[p.area].writable) html += '<span class="meta" style="font-size:12px">主站只读区</span> ';
  if (p && p.behavior.kind !== "static") html += '<span class="badge-beh">' + esc(behaviorLabel(p.behavior)) + "</span>";
  return html;
}
function slavePointCardHtml(slave, area, addr, showArea) {
  var p = pointAt(slave.id, area, addr);
  var v = valueOf(slave.id, area, addr);
  var bit = AREA[area].bit;
  // name 为空直接显示地址本身（如 40001），有 name 显示「名称（40001）」
  var slaveTitle = (p && p.name ? p.name + "（" + refAddr(area, addr) + "）"
                                : refAddr(area, addr));
  var html = '<div class="point-card' + (p ? "" : " undef") + '">' +
    '<div class="pc-head">' + (bit ? '<span class="led' + (v ? " led-on" : "") + '"></span>' : "") +
    '<span class="pc-title" title="' + esc(slaveTitle) + '">' +
    esc((showArea ? AREA[area].label + " · " : "") + slaveTitle) +
    "</span>" +
    '<button type="button" class="pc-edit" data-action="edit-point" data-area="' + area + '" data-addr="' + addr +
    '" aria-label="编辑' + AREA[area].label + " " + addr + '">' +
    (p ? "编辑" : "定义") + "</button></div>";
  if (bit) {
    html += '<div class="pc-value"><button type="button" class="btn" data-action="toggle-bit" data-slave="' +
      esc(slave.id) + '" data-area="' + area + '" data-addr="' + addr + '" aria-label="切换' + AREA[area].label +
      " " + addr + (p && p.name ? " " + esc(p.name) : "") + "，当前 " + (v ? "ON" : "OFF") + '">' +
      '<span class="led' + (v ? " led-on" : "") + '"></span> ' + (v ? "ON" : "OFF") + "</button>" +
      readTimeHtml(slavePointTimes(slave.id, area, addr)) + "</div>";
  } else {
    var hex = v.toString(16).toUpperCase();
    while (hex.length < 4) hex = "0" + hex;
    var sdec = p ? pointDecimals(p) : 0;
    html += '<div class="pc-value"><span class="bigval">' + fmtScaled(v, p) + '</span>' +
      (p && p.unit ? '<span class="meta">' + esc(p.unit) + "</span>" : "") +
      (sdec ? '<span class="mono meta" style="font-size:12px">原始 ' + v + "</span>" : "") +
      '<span class="mono meta" style="font-size:12px">0x' + hex + "</span>" +
      readTimeHtml(slavePointTimes(slave.id, area, addr)) + "</div>" +
      '<form data-form="local-set" data-slave="' + esc(slave.id) + '" data-area="' + area + '" data-addr="' + addr +
      '" class="pc-controls"><input name="v" type="number" min="0" max="65535" value="' + v +
      '" aria-label="本地改值 ' + esc(p && p.name ? p.name : addr) +
      '" class="small-input" style="width:96px;padding:6px 8px" data-setting="local-value">' +
      '<button type="submit" class="btn">改值</button></form>';
  }
  var badges = pointBadges(p);
  if (badges) html += '<div class="pc-controls" style="font-size:12px">' + badges + "</div>";
  html += pointTimesHtml(slavePointTimes(slave.id, area, addr)) + "</div>";
  return html;
}
function pointCardHtml(p, showArea) {
  var slave = null;
  S.cfg.slaves.forEach(function (x) { if (x.id === p.slaveId) slave = x; });
  return slave ? slavePointCardHtml(slave, p.area, p.address, showArea) : "";
}
function pagerHtml(count, pageSize, kind) {
  var pages = Math.max(1, Math.ceil(count / pageSize));
  var page = kind === "master" ? S.masterPage : Math.floor(S.rangeStart / pageSize);
  if (page >= pages) page = pages - 1;
  var opts = "";
  for (var i = 0; i < pages; i++) {
    opts += '<option value="' + i + '"' + (i === page ? " selected" : "") + ">第 " + (i + 1) + " 页</option>";
  }
  return '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn" data-action="page-prev" data-kind="' + kind + '"' + (page === 0 ? " disabled" : "") + ">← 上一页</button>" +
    '<label class="meta">快速选择 <select class="small-input" style="width:auto" aria-label="快速选择第几页（每页 10 个点位）" ' +
    'data-setting="page-select" data-kind="' + kind + '">' + opts + "</select></label>" +
    '<span class="mono meta">第 ' + (page + 1) + " / " + pages + " 页 · 每页 " + pageSize + " 点 · 共 " + count + "</span>" +
    '<button type="button" class="btn" data-action="page-next" data-kind="' + kind + '"' + (page >= pages - 1 ? " disabled" : "") + ">下一页 →</button></div>";
}
function renderPoints() {
  if (S.deviceKind === "master") return;
  if (S.area === "runtime") {
    var rSlave = curSlave();
    if (!rSlave) return;
    $("pointsTitle").innerHTML = "运行数据";
    $("pointsHint").textContent = "";
    setHtml($("pointsBody"), slaveRuntimeHtml(rSlave));
    setHtml($("batchArea"), "");
    return;
  }
  if (isEditingIn($("pointsBody")) || isEditingIn($("batchArea"))) return;
  var slave = curSlave();
  if (!slave) {
    $("pointsTitle").innerHTML = "点位";
    $("pointsHint").textContent = "";
    $("pointsBody").innerHTML = '<p class="empty">还没有从站设备，添加从站后在这里管理点位。</p>';
    setHtml($("batchArea"), "");
    return;
  }
  var area = S.area;
  var count = areaCount(slave, area);
  $("pointsTitle").innerHTML = AREA[area].label +
    ' <span class="mono meta" style="font-size:14px;font-weight:400">地址范围 0~' + Math.max(0, count - 1) +
    "（" + refAddr(area, 0) + " 起）· 共 " + count + " 个点位（按数量生成，配置覆盖的显示其设置）</span>";
  $("pointsHint").textContent = (AREA[area].bit
    ? "点卡片按钮切换 ON/OFF（本地模拟改值）；带「只读」的点位，主站用 FC05/15 写会被拒绝。"
    : "数值会按行为自动变化；卡片里可直接改值。带「只读」的寄存器，主站用 FC06/16 写会被拒绝。") +
    "读取时间显示在状态后面（最后被主站读到），卡片下方是修改时间（值变化/被写入）。";
  var q = S.search.trim();
  var html = "";
  // counts 决定本区生成多少个点位（地址 0 起连续），points 覆盖同地址配置；
  // 配置文件只存 counts + 覆盖点位，卡片分页展示全部地址。
  if (q) {
    var results = S.cfg.points.filter(function (pt) {
      return pt.slaveId === slave.id && (pt.name.indexOf(q) >= 0 || String(pt.address) === q);
    }).sort(function (a, b) { return a.area.localeCompare(b.area) || a.address - b.address; });
    var qAddr = /^\d+$/.test(q) ? Number(q) : null;
    if (qAddr !== null && qAddr < count &&
        !results.some(function (pt) { return pt.area === area && pt.address === qAddr; })) {
      results.push({area: area, address: qAddr, slaveId: slave.id});
    }
    if (!results.length) html = '<p class="empty">没找到匹配的点位。</p>';
    else {
      html += '<div class="point-grid">';
      results.forEach(function (pt) { html += slavePointCardHtml(slave, pt.area, pt.address, true); });
      html += "</div>";
    }
    setHtml($("pointsBody"), html);
    renderBatch();
    return;
  }
  var pageSize = 10;
  if (S.rangeStart >= count && count > 0) S.rangeStart = 0;
  if (!count) {
    html += '<p class="empty">这个区还没有点位。点右上角「＋ 新增点位」添加，或用下面的批量添加；' +
      "也可以在「编辑设备」里把本区生成数量改大。</p>";
  } else {
    html += '<div class="point-grid">';
    for (var addr = S.rangeStart; addr < Math.min(count, S.rangeStart + pageSize); addr++) {
      html += slavePointCardHtml(slave, area, addr, false);
    }
    html += "</div>";
    if (count > pageSize) html += pagerHtml(count, pageSize, "slave");
  }
  setHtml($("pointsBody"), html);
  renderBatch();
}
function renderBatch() {
  var area = S.area;
  if (!S.batchOpen) {
    setHtml($("batchArea"), '<button type="button" class="btn" style="margin-top:16px" data-action="batch-open">批量添加点位（如一次建 24 个线圈）</button>');
    return;
  }
  setHtml($("batchArea"), '<form data-form="batch-add" class="batch-box">' +
    '<p style="margin:0 0 8px;font-size:14px;font-weight:700">批量添加' + AREA[area].label + "</p>" +
    '<div class="form-grid" style="margin-top:0">' +
    '<label><span class="label">起始地址</span><input name="start" type="number" min="0" max="65535" value="0" class="input"></label>' +
    '<label><span class="label">数量</span><input name="count" type="number" min="1" max="2000" value="24" class="input"></label>' +
    '<label><span class="label">名称前缀（后接地址）</span><input name="prefix" type="text" placeholder="如 线圈" class="input"></label>' +
    (AREA[area].writable
      ? '<label style="display:flex;align-items:flex-end;gap:8px;padding-bottom:8px;font-size:14px"><input name="writable" type="checkbox" checked style="width:20px;height:20px">主站可写</label>'
      : "") +
    '</div><p class="error-text" id="batchError" style="margin-top:8px"></p>' +
    '<div class="flexwrap" style="margin-top:12px"><button type="submit" class="btn-primary">添加</button>' +
    '<button type="button" class="btn" data-action="batch-close">取消</button></div></form>');
}

function watchAt(master, area, unitId, addr) {
  for (var i = 0; i < master.watch.length; i++) {
    var w = master.watch[i];
    if (w.area === area && (w.unitId || 1) === unitId && w.address === addr) return w;
  }
  return null;
}
// 主站点位数 = 配置里实际存在的点位；从站点位数 = counts 生成数量
// （地址从 0 起，points 只存覆盖配置，不展开落盘）
function masterAreaPointCount(master, area) {
  return master.watch.filter(function (w) { return w.area === area; }).length;
}
function slaveAreaPointCount(slave, area) {
  return areaCount(slave, area) || 0;
}
function devicePointCountsText(dtype, device) {
  return AREAS.map(function (a) {
    return AREA[a].label + " " +
      (dtype === "master" ? masterAreaPointCount(device, a)
                          : slaveAreaPointCount(device, a)) + " 个";
  }).join("、");
}
function pointDecimals(w) { return w && w.decimals ? Math.max(0, Math.min(6, w.decimals)) : 0; }
function fmtScaled(raw, w) {
  var d = pointDecimals(w);
  return d ? (raw / Math.pow(10, d)).toFixed(d) : String(raw);
}
function connBadgeHtml(master) {
  var c = S.masterConns[master.id];
  if (!c) return '<span class="conn-badge">长连接 · 未连接</span>';
  if (c.state === "connected") {
    return '<span class="conn-badge on">长连接 · 已连接' +
      (c.sharedDevices > 1 ? "（" + c.sharedDevices + " 个设备共用）" : "") + "</span>" +
      (c.dropped ? '<span class="meta" style="font-size:12px">已丢弃不匹配数据 ' + c.dropped + " 帧</span>" : "");
  }
  if (c.state === "reconnecting") return '<span class="conn-badge retry">长连接 · 重连中</span>';
  return '<span class="conn-badge">长连接 · 已断开</span>';
}
function masterPointValue(master, w) {
  var pv = S.pointValues[w.area + ":" + (w.unitId || 1) + ":" + w.address];
  if (pv) return pv;
  var wv = S.watchValues[w.id];
  if (wv && !wv.error) return {value: wv.value};
  if (wv && wv.error) return {error: wv.error};
  var bv = S.masterValues[master.id + ":" + w.area + ":" + (w.unitId || 1) + ":" + w.address];
  if (bv && bv.value !== undefined) return {value: bv.value};
  var res = S.scanResults[w.area];
  if (res && res.unitId === (w.unitId || 1) && !res.error &&
      w.address >= res.start && w.address < res.start + res.values.length) {
    return {value: res.values[w.address - res.start]};
  }
  return null;
}
function writeFeedbackKey(master, area, unitId, addr) {
  return master.id + ":" + area + ":" + unitId + ":" + addr;
}
function pollCountdownText(master, w) {
  var interval = w.collectIntervalSec || 0;  // 点位采集间隔，单位 s
  if (!interval) {
    if (pollOnceDone[w.id]) return "已只采集一次";
    return S.polling ? "只采集一次…" : "采集间隔 0s · 只采集一次";
  }
  var intervalText = interval + "s";
  if (!S.polling) return "未开始轮询 · 采集间隔 " + intervalText;
  if (pollGroupInFlight[interval]) return "采集中…（采集间隔 " + intervalText + "）";
  var due = pollDueGroups[interval];
  if (due === undefined) return "即将采集";
  var diff = due - Date.now();
  if (diff <= 0) return "即将采集";
  if (diff < 1000) return (Math.ceil(diff / 100) / 10) + "s 后采集";
  return Math.ceil(diff / 1000) + "s 后采集";
}
function updatePollCountdowns() {
  if (S.deviceKind !== "master") return;
  var master = curMaster();
  if (!master) return;
  document.querySelectorAll("[data-poll-countdown]").forEach(function (el) {
    var w = watchAt(master, el.getAttribute("data-area"),
      Number(el.getAttribute("data-unit")), Number(el.getAttribute("data-addr")));
    if (!w) return;
    var text = pollCountdownText(master, w);
    if (el.textContent !== text) el.textContent = text;
  });
}
function masterPointCardHtml(master, w) {
  var area = w.area, addr = w.address, unitId = w.unitId || 1;
  var local = localPointForMaster(master, area, unitId, addr);
  var name = w.name ? w.name : (local && local.name ? local.name : "");
  // name 为空直接显示站号地址（如 1!40001），有 name 显示「名称（1!40001）」
  var masterTitle = name ? name + "（" + pointRef(area, unitId, addr) + "）"
                         : pointRef(area, unitId, addr);
  var got = masterPointValue(master, w);
  var bit = AREA[area].bit;
  var fb = S.writeFeedback[writeFeedbackKey(master, area, unitId, addr)];
  var pending = !!(fb && fb.state === "pending");
  var html = '<div class="point-card master-point-card" data-master-point="' +
    area + ":" + unitId + ":" + addr + '">' +
    '<div class="pc-head">' + (bit ? '<span class="led' + (got && !got.error && got.value ? " led-on" : "") + '"></span>' : "") +
    '<span class="pc-title" title="' + esc(masterTitle) + " · 协议地址 " + addr + '">' +
    esc(masterTitle) + "</span>" +
    '<button type="button" class="pc-edit" data-action="edit-master-point" data-area="' + area +
    '" data-unit="' + unitId + '" data-addr="' + addr +
    '" aria-label="编辑' + AREA[area].label + " " + pointRef(area, unitId, addr) + ' 的全部设置">编辑</button></div>';
  if (bit) {
    html += '<div class="pc-value"><span class="led' + (got && !got.error && got.value ? " led-on" : "") + '"></span>' +
      '<span class="mono" style="font-weight:700;font-size:18px">' +
      (got ? (got.error ? "—" : got.value ? "ON" : "OFF") : "未读") + "</span>" +
      readTimeHtml(masterPointTimes(master, area, unitId, addr)) + "</div>";
    if (AREA[area].writable) {
      var curBit = got && !got.error && got.value ? 1 : 0;
      html += '<form data-form="scan-write-coil" data-unit="' + unitId + '" data-addr="' + addr + '" class="pc-controls">' +
        '<select name="wv" aria-label="写入线圈 ' + pointRef(area, unitId, addr) + ' 的值" class="small-input" style="width:88px;padding:6px 8px" ' +
        'data-setting="write-value"' + (pending ? " disabled" : "") + ">" +
        '<option value="1"' + (curBit ? " selected" : "") + ">ON</option>" +
        '<option value="0"' + (curBit ? "" : " selected") + ">OFF</option></select>" +
        '<button type="submit" class="btn"' + (pending ? " disabled" : "") + ">修改</button></form>";
    }
  } else {
    var hex = got && !got.error ? got.value.toString(16).toUpperCase() : "";
    while (hex && hex.length < 4) hex = "0" + hex;
    var dec = pointDecimals(w);
    html += '<div class="pc-value"><span class="bigval">' +
      (got ? (got.error ? "—" : fmtScaled(got.value, w)) : "未读") + "</span>" +
      (w.unit ? '<span class="meta">' + esc(w.unit) + "</span>" : "") +
      (got && !got.error && dec ? '<span class="mono meta" style="font-size:12px">原始 ' + got.value + "</span>" : "") +
      (hex ? '<span class="mono meta" style="font-size:12px">0x' + hex + "</span>" : "") +
      readTimeHtml(masterPointTimes(master, area, unitId, addr)) + "</div>";
    if (AREA[area].writable) {
      html += '<form data-form="scan-write-holding" data-unit="' + unitId + '" data-addr="' + addr +
        '" data-decimals="' + dec + '" class="pc-controls">' +
        '<input name="wv" type="number" step="' + (dec ? Math.pow(10, -dec) : 1) + '" value="' +
        (got && !got.error ? fmtScaled(got.value, w) : 0) +
        '" aria-label="写入保持寄存器 ' + pointRef(area, unitId, addr) + ' 的值' + (dec ? "（按小数点 " + dec + " 位换算）" : "") +
        '" class="small-input" style="width:96px;padding:6px 8px" data-setting="write-value"' +
        (pending ? " disabled" : "") + ">" +
        '<button type="submit" class="btn"' + (pending ? " disabled" : "") + ">修改</button></form>";
    }
  }
  if (local && !local.writable && AREA[area].writable) {
    html += '<div class="pc-controls"><span class="badge-ro">只读</span></div>';
  }
  if (fb) {
    html += '<p class="pc-feedback pc-feedback-' + fb.state + '" data-write-feedback="' +
      esc(writeFeedbackKey(master, area, unitId, addr)) + '" role="status">' + esc(fb.text) + "</p>";
  } else if (got && got.error) {
    html += '<p class="error-text">读取异常：' + esc(got.error) + "</p>";
  }
  html += '<div class="pc-poll"><span data-poll-countdown data-area="' + area +
    '" data-unit="' + unitId + '" data-addr="' + addr + '">' +
    esc(pollCountdownText(master, w)) + "</span>" +
    '<button type="button" class="btn pc-read" data-action="point-read" data-area="' + area +
    '" data-unit="' + unitId + '" data-addr="' + addr + '">读一次</button></div>' +
    pointTimesHtml(masterPointTimes(master, area, unitId, addr)) + "</div>";
  return html;
}
function refreshMasterPointCard(area, unitId, addr) {
  var master = curMaster();
  if (!master || S.deviceKind !== "master") return;
  var w = watchAt(master, area, unitId, addr);
  var el = document.querySelector('[data-master-point="' + area + ":" + unitId + ":" + addr + '"]');
  if (el && w) {
    el.outerHTML = masterPointCardHtml(master, w);
  } else {
    renderMaster();
  }
}
function setWriteFeedback(master, area, unitId, addr, fb) {
  var key = writeFeedbackKey(master, area, unitId, addr);
  if (writeFeedbackTimers[key]) { clearTimeout(writeFeedbackTimers[key]); delete writeFeedbackTimers[key]; }
  if (!fb) { delete S.writeFeedback[key]; return; }
  S.writeFeedback[key] = fb;
  if (fb.state !== "pending") {
    writeFeedbackTimers[key] = setTimeout(function () {
      delete writeFeedbackTimers[key];
      delete S.writeFeedback[key];
      // 只摘掉提示节点，不整卡重渲染，避免打断正在输入的框
      document.querySelectorAll("[data-write-feedback]").forEach(function (el) {
        if (el.getAttribute("data-write-feedback") === key) el.remove();
      });
    }, fb.state === "error" ? 8000 : 4000);
  }
}
function renderMaster() {
  if (S.deviceKind !== "master") return;
  if (isEditingIn($("masterBody"))) return;
  var master = curMaster();
  if (!master) {
    $("masterBody").innerHTML = '<p class="empty">还没有主站设备，点「添加设备」选主站添加。</p>';
    renderMasterResult();
    return;
  }
  if (S.area === "runtime") {
    setHtml($("masterBody"), masterRuntimeHtml(master));
    renderMasterResult();
    return;
  }
  var area = S.area;
  var exportBtn = $("btnExportMasterPoints");
  if (exportBtn) {
    exportBtn.title = "只导出主站「" + master.name + "」" + AREA[area].label + "区配置里的 " +
      masterAreaPointCount(master, area) + " 个点位";
  }
  var range = master.scan[area];
  var res = S.scanResults[area];
  if (S.scanUnit === undefined || S.scanUnit === null) S.scanUnit = master.defaultUnitId || 1;
  var html = '<div class="flexwrap" style="align-items:center">' +
    '<button type="button" class="' + (S.polling ? "btn" : "btn-primary") + '" aria-pressed="' + S.polling +
    '" data-action="toggle-polling">' + (S.polling ? "⏸ 停止轮询" : "▶ 开始轮询") + "</button>" +
    '<span class="meta">设备指令发送间隔 ' + (master.cmdIntervalMs || 0) + "ms" +
    (master.cmdIntervalMs ? "（每发一条指令等待该时间才发送下一条）" : "（0=不等待）") +
    "，在「编辑设备」里改</span>" +
    connBadgeHtml(master) + "</div>" +
    '<div class="scan-area"><div class="flexwrap" style="align-items:flex-end">' +
    '<span style="font-weight:700;padding-bottom:8px">' + AREA[area].label +
    ' <span class="mono meta" style="font-size:12px;font-weight:400">' + AREA[area].readFc + " · " + refAddr(area, 0) + " 起</span></span>" +
    '<label><span class="label">扫描 Unit ID</span><input type="number" min="0" max="247" value="' + S.scanUnit +
    '" aria-label="扫描站号" class="small-input" style="width:80px" data-setting="scan-unit"></label>' +
    '<label><span class="label">起始地址</span><input type="number" min="0" max="65535" value="' + range.start +
    '" aria-label="' + AREA[area].label + '扫描起始地址" class="small-input" data-setting="scan-start" data-area="' + area + '"></label>' +
    '<label><span class="label">扫描数量</span><input type="number" min="1" max="' + (AREA[area].bit ? 2000 : 125) +
    '" value="' + range.count + '" aria-label="' + AREA[area].label + '扫描数量" class="small-input" data-setting="scan-count" data-area="' + area + '"></label>' +
    '<button type="button" class="btn" data-action="scan-area" data-area="' + area + '">扫描' + AREA[area].label + "</button>" +
    (res && !res.error
      ? '<span class="meta" style="font-size:12px;padding-bottom:8px">' + esc(res.atText || "") +
        " Unit " + res.unitId + " 读到 " + res.values.length + " 点</span>"
      : "") +
    '</div><p class="desc">扫描读到的地址会保存为点位写进配置文件，刷新页面/重启程序都还在，导出也包含；' +
    "已有的点位不重复添加、保留原名称/小数/单位/间隔设置。点位默认空：也可点右上角「＋ 新增点位」添加" +
    "（地址可填 1!10001 这种 Unit!参考地址），只有配置里有的点位才显示、轮询和导出。" +
    "两个间隔分清：设备「指令发送间隔」单位 ms（每发一条指令等待该毫秒才发下一条，0=不等待，在编辑设备里改）；" +
    "点位「采集间隔」单位 s（多久采集一次，最小 0.1s，0=只采集一次，点卡片编辑改）。开始轮询时采集间隔 0 的各采一次、>0 的按秒持续采集。" +
    "读取时间在状态后面，卡片下方是采集状态和修改时间。</p>";
  if (res && res.error) html += '<p class="error-text" style="margin-top:8px">' + esc(res.error) + "</p>";
  var cards = master.watch.filter(function (w) { return w.area === area; })
    .sort(function (a, b) { return (a.unitId || 1) - (b.unitId || 1) || a.address - b.address; });
  var mPageSize = 10;
  var mPages = Math.max(1, Math.ceil(cards.length / mPageSize));
  if (S.masterPage >= mPages) S.masterPage = mPages - 1;
  if (S.masterPage < 0) S.masterPage = 0;
  if (!cards.length) {
    html += '<p class="empty">这个区还没有点位。点上方「扫描」读一段地址自动保存为点位，或点右上角「＋ 新增点位」添加，如 1!' + refAddr(area, 0) + "。</p>";
  } else {
    html += '<div class="point-grid">';
    cards.slice(S.masterPage * mPageSize, S.masterPage * mPageSize + mPageSize)
      .forEach(function (w) { html += masterPointCardHtml(master, w); });
    html += "</div>" + (cards.length > mPageSize ? pagerHtml(cards.length, mPageSize, "master") : "");
  }
  html += "</div>";
  var fcOptions = [[1, "FC01 读线圈"], [2, "FC02 读离散输入"], [3, "FC03 读保持寄存器"], [4, "FC04 读输入寄存器"],
    [5, "FC05 写单个线圈"], [6, "FC06 写单个寄存器"], [15, "FC15 写多个线圈"], [16, "FC16 写多个寄存器"]];
  var isRead = S.fc <= 4;
  var isMulti = S.fc === 15 || S.fc === 16;
  var valueLabel = isRead ? "读取数量" : S.fc === 5 ? "值（1=ON，0=OFF）" : isMulti ? "值列表（逗号分开）" : "写入值";
  html += '<details id="fcDetails" style="margin-top:16px"' + (S.fcOpen ? " open" : "") +
    '><summary style="cursor:pointer;font-weight:700" data-action="toggle-fc">手动发送功能码</summary>' +
    '<form data-form="master-exec" class="form-grid">' +
    '<label><span class="label">功能码</span><select id="fcSelect" class="input" aria-label="功能码">' +
    fcOptions.map(function (o) {
      return '<option value="' + o[0] + '"' + (S.fc === o[0] ? " selected" : "") + ">" + o[1] + "</option>";
    }).join("") + "</select></label>" +
    '<label><span class="label">Unit ID（站号）</span><input name="unitId" type="number" min="0" max="247" value="' +
    (S.fcUnit === undefined || S.fcUnit === null ? (master.defaultUnitId || 1) : S.fcUnit) + '" class="input"></label>' +
    '<label><span class="label">起始地址（0 起，或 1!40001）</span><input name="addr" id="masterAddr" type="text" value="' + esc(S.masterAddr) + '" class="input"></label>' +
    '<label class="span2"><span class="label">' + valueLabel + '</span><input name="value" id="masterValue" type="text" value="' + esc(S.masterValue) + '" class="input"></label>' +
    '<div style="display:flex;align-items:flex-end"><button type="submit" class="btn-primary" style="width:100%">发送</button></div></form></details>';
  setHtml($("masterBody"), html);
  renderMasterResult();
}
function localPointForMaster(master, area, unitId, addr) {
  if (["127.0.0.1", "localhost", "::1"].indexOf(String(master.host).toLowerCase()) < 0) return null;
  var slave = null;
  S.cfg.slaves.forEach(function (x) {
    if (x.port === master.port && x.unitId === unitId) slave = x;
  });
  return slave ? pointAt(slave.id, area, addr) : null;
}
function renderMasterResult() {
  var r = S.masterResult;
  if (!r) { $("masterResult").innerHTML = ""; return; }
  $("masterResult").innerHTML = '<div class="result-box">' +
    '<p><span class="log-dim">请求 </span>' + esc(r.req) + "</p>" +
    '<p><span class="log-dim">响应 </span>' + esc(r.resp) + "</p>" +
    '<p style="font-family:inherit' + (r.error ? ";color:var(--red);font-weight:700" : "") + '">' + esc(r.text) + "</p></div>";
}
function nowText() {
  var d = new Date();
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  return pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
}
function scanArea(area, fromPoll) {
  var master = curMaster();
  if (!master) return Promise.resolve();
  var unitId = (S.scanUnit === undefined || S.scanUnit === null)
    ? (master.defaultUnitId || 1) : S.scanUnit;
  var key = "scan:" + area + ":" + unitId;
  if (pollInFlight[key]) return Promise.resolve();
  pollInFlight[key] = true;
  var range = master.scan[area];
  return api("/api/master/scan", {conn: connWithUnit(master, unitId), area: area,
      start: range.start, count: range.count, poll: !!fromPoll,
      masterId: fromPoll ? null : master.id})
    .then(function (data) {
      // 手动扫描后端已把点位保存进配置文件：同步新配置，卡片立即出现，
      // 刷新页面/重启程序都还在（以前只是临时展示，刷新就重置）。
      if (data.config) applyServerConfig(data.config, data.warnings);
      S.scanResults[area] = {
        unitId: unitId, start: range.start, values: data.values || [],
        error: data.error ? data.text : "", atText: nowText()
      };
      if (!fromPoll && !data.error && (data.addedPoints || data.existingPoints)) {
        setNotice("扫描完成：" + AREA[area].label + " Unit " + unitId + " 读到 " +
          (data.values || []).length + " 点，新增点位 " + (data.addedPoints || 0) +
          " 个已保存到配置文件（刷新不丢）" +
          (data.existingPoints
            ? "，已有 " + data.existingPoints + " 个保留原名称/小数/单位/间隔设置" : "") + "。");
      }
      if (!data.error) {
        (data.values || []).forEach(function (v, i) {
          markMasterPointTime(master, area, unitId, range.start + i, "read");
          S.pointValues[area + ":" + unitId + ":" + (range.start + i)] = {value: v};
          var w = watchAt(master, area, unitId, range.start + i);
          if (w) S.watchValues[w.id] = {value: v};
        });
      }
      if (!fromPoll) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      }
    })
    .catch(function (e) {
      S.scanResults[area] = {unitId: unitId, start: range.start, values: [], error: e.message, atText: nowText()};
    })
    .then(function () {
      pollInFlight[key] = false;
      renderMaster();
      if (!fromPoll) pollLogs();
    });
}
function readWatch(w, fromPoll) {
  var master = curMaster();
  if (!master) return Promise.resolve();
  var unitId = w.unitId || 1;
  var key = "watch:" + w.id;
  if (pollInFlight[key]) return Promise.resolve();
  pollInFlight[key] = true;
  return api("/api/master/read-points", {conn: master, area: w.area,
      points: [{unitId: unitId, address: w.address}], poll: !!fromPoll})
    .then(function (data) {
      var v = data.values ? data.values[unitId + ":" + w.address] : undefined;
      S.watchValues[w.id] = (data.error || v === undefined)
        ? {error: data.text || "读取失败"} : {value: v};
      S.pointValues[w.area + ":" + unitId + ":" + w.address] = S.watchValues[w.id];
      if (!data.error && v !== undefined) {
        markMasterPointTime(master, w.area, unitId, w.address, "read");
      }
      if (!fromPoll) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      }
    })
    .catch(function (e) {
      S.watchValues[w.id] = {error: e.message};
      S.pointValues[w.area + ":" + unitId + ":" + w.address] = S.watchValues[w.id];
    })
    .then(function () {
      pollInFlight[key] = false;
      renderMaster();
      if (!fromPoll) pollLogs();
    });
}
function writeCard(area, unitId, address, value) {
  var master = curMaster();
  if (!master) return Promise.resolve();
  var key = writeFeedbackKey(master, area, unitId, address);
  var existing = S.writeFeedback[key];
  if (existing && existing.state === "pending") return Promise.resolve();
  // 先只提示「写入中」，不改卡片上的值；等设备回复正常才改变状态
  setWriteFeedback(master, area, unitId, address, {state: "pending", text: "写入中…等待设备回复"});
  refreshMasterPointCard(area, unitId, address);
  return api("/api/master/write", {conn: connWithUnit(master, unitId), area: area,
      address: address, value: value})
    .then(function (data) {
      S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      if (!data.error) {
        markMasterPointTime(master, area, unitId, address, "modified");
        var newVal = area === "coil" ? (value ? 1 : 0) : value;
        S.pointValues[area + ":" + unitId + ":" + address] = {value: newVal};
        var w = watchAt(master, area, unitId, address);
        if (w) S.watchValues[w.id] = {value: newVal};
        setWriteFeedback(master, area, unitId, address, {state: "ok", text: "写入成功，设备已回复确认"});
        showToast("写入成功：" + pointRef(area, unitId, address) + " 设备已回复确认");
      } else {
        // 回复异常/超时：值保持原样，卡片内提示写入异常
        setWriteFeedback(master, area, unitId, address,
          {state: "error", text: "写入异常：" + (data.text || "设备回复异常")});
      }
      refreshMasterPointCard(area, unitId, address);
      renderMasterResult();
      refreshState();
      pollLogs();
    })
    .catch(function (e) {
      setWriteFeedback(master, area, unitId, address, {state: "error", text: "写入异常：" + e.message});
      showToast("写入失败：" + e.message, "error");
      refreshMasterPointCard(area, unitId, address);
      pollLogs();
    });
}
function pollGroups(master) {
  // 按点位采集间隔（s）分组：>0 持续采集（同间隔同区同 Unit 合并
  // 请求），=0 只采集一次。设备指令间隔（ms）只管指令之间的等待。
  var groups = {}, once = [];
  master.watch.forEach(function (w) {
    var interval = w.collectIntervalSec || 0;
    if (!interval) { once.push(w); return; }
    if (!groups[interval]) groups[interval] = [];
    groups[interval].push(w);
  });
  return {continuous: groups, once: once};
}
function readWatchGroup(master, points) {
  // 一组点位按区域合并顺序读；指令之间等设备指令发送间隔（ms，
  // 总线节流），后端分段命令之间同样等待。
  var intervalMs = master.cmdIntervalMs || 0;
  var byArea = {};
  points.forEach(function (w) {
    if (!byArea[w.area]) byArea[w.area] = [];
    byArea[w.area].push(w);
  });
  var areas = Object.keys(byArea).sort(function (a, b) {
    return AREAS.indexOf(a) - AREAS.indexOf(b);
  });
  var chain = Promise.resolve();
  areas.forEach(function (area, areaIdx) {
    chain = chain.then(function () {
      if (areaIdx && intervalMs) {
        return new Promise(function (resolve) { setTimeout(resolve, intervalMs); });
      }
    }).then(function () { return readWatchArea(master, area, byArea[area], intervalMs); });
  });
  return chain;
}
function readWatchArea(master, area, pts, intervalMs) {
  var jobs = [area].map(function () {
    var key = "group:" + area + ":" + pts.map(function (w) {
      return (w.unitId || 1) + "!" + w.address;
    }).join(",");
    if (pollInFlight[key]) return Promise.resolve();
    pollInFlight[key] = true;
    return api("/api/master/read-points", {conn: master, area: area,
      points: pts.map(function (w) {
        return {unitId: w.unitId || 1, address: w.address};
      }), poll: true, intervalMs: intervalMs || 0})
      .then(function (data) {
        pts.forEach(function (w) {
          var unitId = w.unitId || 1;
          var v = data.values ? data.values[unitId + ":" + w.address] : undefined;
          if (v === undefined) {
            S.watchValues[w.id] = {error: data.text || "读取失败"};
          } else {
            S.watchValues[w.id] = {value: v};
            markMasterPointTime(master, area, unitId, w.address, "read");
          }
          S.pointValues[area + ":" + unitId + ":" + w.address] = S.watchValues[w.id];
        });
      })
      .catch(function (e) {
        pts.forEach(function (w) {
          S.watchValues[w.id] = {error: e.message};
          S.pointValues[area + ":" + (w.unitId || 1) + ":" + w.address] = S.watchValues[w.id];
        });
      })
      .then(function () {
        pollInFlight[key] = false;
        renderMaster();
      });
  });
  return Promise.all(jobs);
}
function startPollGroup(master, interval, points) {
  // interval 是采集间隔（s）：下一轮到期 = 本轮开始 + interval 秒
  if (pollGroupInFlight[interval]) return;
  pollGroupInFlight[interval] = true;
  var cycleStart = Date.now();
  readWatchGroup(master, points).then(function () {
    pollGroupInFlight[interval] = false;
    if (S.polling) pollDueGroups[interval] = cycleStart + interval * 1000;
  });
}
function pollTick() {
  // 只更新倒计时文字，不重渲染卡片，不打断输入
  updatePollCountdowns();
  if (!S.polling) return;
  var master = curMaster();
  if (!master) return;
  var now = Date.now();
  var groups = pollGroups(master).continuous;
  Object.keys(groups).forEach(function (intervalKey) {
    var interval = Number(intervalKey);
    if (pollGroupInFlight[interval]) return;
    var due = pollDueGroups[interval];
    if (due === undefined || now >= due) {
      // 到期（或中途新加的组）立即发；下一次在响应后等 interval
      startPollGroup(master, interval, groups[interval]);
    }
  });
  // 清掉已不存在的间隔组，避免倒计时读到旧组
  Object.keys(pollDueGroups).forEach(function (k) {
    if (!groups[k]) delete pollDueGroups[k];
  });
  Object.keys(pollGroupInFlight).forEach(function (k) {
    if (!groups[k]) delete pollGroupInFlight[k];
  });
}
function togglePolling() {
  var master = curMaster();
  if (!master) return;
  if (S.polling) {
    S.polling = false;
    pollDueGroups = {};
    pollGroupInFlight = {};
    setNotice("主站轮询已停止。");
    renderMaster();
    return;
  }
  if (!master.watch.length) {
    setNotice("还没有点位：先点「＋ 新增点位」添加（地址可填 1!10001），再开始轮询。");
    return;
  }
  var grouped = pollGroups(master);
  var groups = grouped.continuous, once = grouped.once;
  var continuousTotal = Object.keys(groups).reduce(function (n, k) {
    return n + groups[k].length;
  }, 0);
  pollDueGroups = {};
  pollGroupInFlight = {};
  pollOnceDone = {};
  S.polling = true;
  Object.keys(groups).forEach(function (intervalKey) {
    var interval = Number(intervalKey);
    startPollGroup(master, interval, groups[interval]);  // 开始先立即读一次
  });
  var onceJob = Promise.resolve();
  if (once.length) {
    // 间隔 0 的点位全部只轮询一次
    onceJob = readWatchGroup(master, once).then(function () {
      once.forEach(function (w) { pollOnceDone[w.id] = true; });
      renderMaster();
    });
  }
  if (!continuousTotal) {
    setNotice("全部点位采集间隔为 0：只采集一次，采完自动停止。");
    onceJob.then(function () {
      if (S.polling && !Object.keys(pollGroups(master).continuous).length) {
        S.polling = false;
        pollDueGroups = {};
        setNotice("已只采集一次：全部 " + once.length + " 个点位采完，轮询已停止。再点「开始轮询」可再采一次。");
        renderMaster();
      }
    });
  } else {
    setNotice("主站轮询已开始：共 " + master.watch.length + " 个点位，" +
      (once.length ? once.length + " 个采集间隔 0 只采集一次，" : "") +
      continuousTotal + " 个按采集间隔持续采集（" +
      Object.keys(groups).map(function (k) { return k + "s×" + groups[k].length + "点"; }).join("、") +
      "），同采集间隔同区同 Unit 合并一次请求；指令之间等设备指令间隔 " +
      (master.cmdIntervalMs || 0) + "ms。");
  }
  renderMaster();
}
function formatDelta(ms) {
  if (ms < 1000) return "+" + ms + "ms";
  if (ms < 60000) return "+" + (ms / 1000).toFixed(2) + "s";
  return "+" + (ms / 1000).toFixed(1) + "s";
}
function scopedLogs() {
  return S.logs.filter(function (e) {
    // 全局日志（系统/配置/端口连接上线等没有设备归属的）在任何设备
    // 范围下都显示——以前被设备范围滤掉，点「系统/配置/连接」分类
    // 就筛不出东西，看起来像分类坏了。
    if (!e.slaveId && !e.masterId) return true;
    if (S.logScope.kind === "slave") {
      var slave = null;
      S.cfg.slaves.forEach(function (s) { if (s.id === S.logScope.id) slave = s; });
      return e.slaveId === S.logScope.id || (slave && e.port === slave.port && !e.masterId);
    }
    if (S.logScope.kind === "master") return e.masterId === S.logScope.id;
    return true;
  });
}
function renderLogScope() {
  var all = S.logScope.kind === "all";
  setHtml($("logScope"), '<button type="button" class="btn" aria-pressed="' + all +
    '" data-action="log-scope-toggle">' + (all ? "只看当前设备" : "看全部日志") + "</button>");
}
function renderLogs() {
  if (!S.cfg) return;
  renderLogScope();
  var list = scopedLogs().filter(function (e) {
    return S.logFilter === "all" || (e.types || []).indexOf(S.logFilter) >= 0;
  });
  var scopeLabel = "全部日志";
  if (S.logScope.kind === "slave") {
    var slave = S.cfg.slaves.filter(function (s) { return s.id === S.logScope.id; })[0];
    scopeLabel = "从站「" + (slave ? slave.name : "") + "」的日志";
  } else if (S.logScope.kind === "master") {
    var master = S.cfg.masters.filter(function (m) { return m.id === S.logScope.id; })[0];
    scopeLabel = "主站「" + (master ? master.name : "") + "」的日志";
  }
  $("logFilterLabel").textContent = "类型过滤（" + scopeLabel + "，共 " + list.length + " 条）";
  var filterSel = $("logFilter");
  // 下拉正被操作（聚焦/展开）时绝不碰它的选项和值：每条新日志都会
  // SSE 推过来触发 renderLogs，改选项文字会把浏览器原生下拉立刻冲关，
  // 表现为「日志选择不了分类」（网关广播时日志不断，更选不了）。
  // 条数等失焦/选完后下一次渲染再刷新；文字没变也不重复赋值。
  if (filterSel && document.activeElement !== filterSel) {
    var scoped = scopedLogs();
    Array.prototype.forEach.call(filterSel.options, function (opt) {
      var base = {all: "全部", conn: "连接", frame: "报文", write: "写入",
                  error: "异常", system: "系统", config: "配置"}[opt.value] || opt.value;
      var n = opt.value === "all" ? scoped.length
        : scoped.filter(function (e) { return (e.types || []).indexOf(opt.value) >= 0; }).length;
      var text = base + "（" + n + "）";
      if (opt.textContent !== text) opt.textContent = text;
    });
    if (filterSel.value !== S.logFilter) filterSel.value = S.logFilter;
  }
  $("btnLogDelta").textContent = S.showDelta ? "隐藏时间差 Δ" : "显示时间差 Δ";
  $("btnLogScroll").textContent = S.logScroll ? "暂停滚动" : "继续滚动";
  var box = $("logBox");
  // 日志 DOM 只保留最近 500 条；新日志增量追加（DocumentFragment），
  // 不再每条推送全量重建 1500 个节点。滚动到底用超大 scrollTop
  // 让浏览器自己钳制，不读 scrollHeight（读布局属性会强制同步布局，
  // 就是控制台 [Violation] Forced reflow 的来源）。
  var LOG_DOM_MAX = 500;
  var logKey = S.logScope.kind + ":" + S.logScope.id + "|" + S.logFilter +
               "|" + (S.showDelta ? 1 : 0);
  function logLineHtml(e, prevTs) {
    var t = (e.types && e.types[0]) || "system";
    var cls = t === "error" ? "log-err" : t === "write" ? "log-write" : (t === "conn" || t === "config") ? "log-conn" : "log-dim";
    var delta = S.showDelta
      ? ' <span class="log-delta">Δ' + (prevTs == null ? "—" : formatDelta(e.ts - prevTs)) + "</span>"
      : "";
    return '<p data-log-id="' + e.id + '"><span class="log-dim">' + esc(e.time) + "</span>" + delta +
      ' <span class="' + cls + '">[' +
      (e.types || [t]).map(function (x) { return LOG_LABEL[x] || x; }).join("·") +
      "]</span> " + esc(e.msg) +
      (e.hex ? ' <span class="log-dim">' + esc(e.hex) + "</span>" : "") + "</p>";
  }
  if (!list.length) {
    setHtml(box, '<p class="log-dim">' + esc(scopeLabel) +
      "暂无记录。在主站调试里扫描/发送一次，或改一个点位，这里就会记录；切到「全部」能看到系统和配置日志。</p>");
    box._logState = null;
    return;
  }
  var prev = box._logState;
  var canAppend = prev && prev.key === logKey && prev.lastId &&
    list.length && list[list.length - 1].id >= prev.lastId &&
    box.childElementCount > 0 &&
    box.lastElementChild &&
    box.lastElementChild.getAttribute("data-log-id") === String(prev.lastId);
  if (canAppend) {
    var fresh = list.filter(function (e) { return e.id > prev.lastId; });
    if (fresh.length) {
      var prevTs = prev.lastTs;
      var fragHtml = fresh.map(function (e) {
        var h = logLineHtml(e, prevTs); prevTs = e.ts; return h;
      }).join("");
      var tpl = document.createElement("template");
      tpl.innerHTML = fragHtml;
      box.appendChild(tpl.content);
      while (box.childElementCount > LOG_DOM_MAX) box.removeChild(box.firstElementChild);
      box._lastHtml = null;  // DOM 已增量改动，作废全量缓存
    }
  } else {
    var shown = list.slice(-LOG_DOM_MAX);
    var startIdx = list.length - shown.length;
    setHtml(box, shown.map(function (e, i) {
      return logLineHtml(e, startIdx + i === 0 ? null : list[startIdx + i - 1].ts);
    }).join(""));
  }
  box._logState = {key: logKey, lastId: list[list.length - 1].id,
                   lastTs: list[list.length - 1].ts};
  if (list.length > LOG_DOM_MAX) {
    $("logFilterLabel").textContent = "类型过滤（" + scopeLabel + "，共 " +
      list.length + " 条，显示最近 " + LOG_DOM_MAX + " 条）";
  }
  if (S.logScroll) box.scrollTop = 1000000000;
}
function pollLogs() {
  return api("/api/logs?since=" + S.logSince).then(function (data) {
    if (data.entries && data.entries.length) {
      S.logs = S.logs.concat(data.entries).slice(-1500);
    }
    S.logSince = data.lastId || S.logSince;
    renderLogs();
  }).catch(function () {});
}

function firstFree(slave, area) {
  var used = {};
  S.cfg.points.forEach(function (p) {
    if (p.slaveId === slave.id && p.area === area) used[p.address] = true;
  });
  var a = 0;
  while (used[a]) a++;
  return a;
}
function closeEditor() { S.editor = null; $("modalRoot").innerHTML = ""; }
function modalHtml(title, inner, wide) {
  return '<div class="modal-bg" role="dialog" aria-modal="true" aria-label="' + esc(title) + '">' +
    '<div class="modal' + (wide ? " wide" : "") + '"><div class="modal-head"><h2>' + esc(title) + "</h2>" +
    '<button type="button" class="btn" style="margin-left:auto" data-action="close-editor" aria-label="关闭">✕</button></div>' +
    inner + "</div></div>";
}
function openPointEditor(area, addr) {
  var slave = curSlave();
  S.editor = {type: "point", area: area, address: addr, point: pointAt(slave.id, area, addr), kind: null, error: "", confirmDelete: false};
  S.editor.kind = S.editor.point ? S.editor.point.behavior.kind : "static";
  renderPointEditor();
}
function renderPointEditor() {
  var ed = S.editor;
  var slave = curSlave();
  var area = ed.area;
  var p = ed.point;
  var bit = AREA[area].bit;
  var kindOptions = bit
    ? [["static", "固定值"], ["toggle", "定时翻转 ON/OFF"]]
    : [["static", "固定值"], ["increment", "定时自增（到上限回绕）"], ["decrement", "定时自减（到下限回绕）"],
       ["random", "定时随机"], ["sine", "正弦变化"]];
  var b = p ? p.behavior : {intervalSec: 5, step: 1, min: 0, max: 100};
  var html = '<form data-form="point-save" class="modal-form"><div class="modal-grid">' +
    '<label><span class="label">地址（0 起，' + refAddr(area, 0) + ' 对应 0）</span>' +
    '<input name="address" type="number" min="0" max="65535" value="' + (p ? p.address : ed.address) + '" class="input"></label>' +
    '<label><span class="label">名称</span><input name="name" type="text" maxlength="60" value="' + esc(p ? p.name : "") + '" placeholder="如 电机启动" class="input"></label>' +
    '<label><span class="label">' + (bit ? "初始值（0=OFF，1=ON）" : "初始值（0~65535）") + '</span>' +
    '<input name="value" type="number" min="0" max="' + (bit ? 1 : 65535) + '" value="' + (p ? p.value : 0) + '" class="input"></label>' +
    '<label><span class="label">数值行为</span><select id="kindSelect" class="input" aria-label="数值行为">' +
    kindOptions.map(function (o) {
      return '<option value="' + o[0] + '"' + (ed.kind === o[0] ? " selected" : "") + ">" + o[1] + "</option>";
    }).join("") + "</select></label>" +
    (bit ? "" :
      '<label><span class="label">小数点位数（0~6）</span>' +
      '<input name="decimals" type="number" min="0" max="6" step="1" value="' +
      (p ? pointDecimals(p) : 0) + '" class="input"></label>' +
      '<label><span class="label">单位</span>' +
      '<input name="unit" type="text" maxlength="16" value="' + esc(p && p.unit ? p.unit : "") +
      '" placeholder="如 ℃" class="input"></label>') + "</div>";
  if (AREA[area].writable) {
    html += '<label style="display:flex;align-items:center;gap:8px;font-size:14px">' +
      '<input name="writable" type="checkbox"' + (!p || p.writable ? " checked" : "") +
      ' style="width:20px;height:20px">主站可写（取消勾选 = 只读，主站写入会被拒绝）</label>';
  } else {
    html += '<p class="desc">' + AREA[area].label + "按 Modbus 规则主站本来就只能读；数值靠这里的初始值和行为、或网页本地改值来模拟。</p>";
  }
  if (ed.kind !== "static") {
    html += '<div class="modal-grid" style="background:var(--surface2);border-radius:8px;padding:12px">' +
      '<label><span class="label">' + (ed.kind === "sine" ? "周期（秒）" : "每隔多少秒变化") + '</span>' +
      '<input name="intervalSec" type="number" min="0.2" step="0.1" value="' + b.intervalSec + '" class="input"></label>';
    if (!bit && (ed.kind === "increment" || ed.kind === "decrement")) {
      html += '<label><span class="label">每次变化量</span><input name="step" type="number" min="1" max="65535" value="' + b.step + '" class="input"></label>';
    }
    if (!bit) {
      html += '<label><span class="label">下限</span><input name="min" type="number" min="0" max="65535" value="' + b.min + '" class="input"></label>' +
        '<label><span class="label">上限</span><input name="max" type="number" min="0" max="65535" value="' + b.max + '" class="input"></label>';
    }
    html += "</div>";
  }
  if (ed.error) html += '<p class="error-text">' + esc(ed.error) + "</p>";
  html += '<div class="flexwrap"><button type="submit" class="btn-primary">保存点位</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (p ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="delete-point">' +
      (ed.confirmDelete ? "确认删除" : "删除点位") + "</button>" : "") +
    "</div></form>";
  $("modalRoot").innerHTML = modalHtml((p ? "编辑" : "新增") + AREA[area].label + "点位 · " + slave.name, html);
}
function openMasterPointEditor(area, unitId, addr, isNew) {
  S.editor = {type: "master-point", area: area, unitId: unitId, address: addr,
    isNew: !!isNew, form: null, error: "", confirmClear: false};
  renderMasterPointEditor();
}
function openAddMasterPoint() {
  var master = curMaster();
  if (!master) { setNotice("还没有主站设备，点「添加设备」选主站添加。"); return; }
  var area = S.area;
  var unitId = (S.lastUnitId === undefined || S.lastUnitId === null)
    ? (master.defaultUnitId || 1) : S.lastUnitId;
  var addr = 0;
  while (watchAt(master, area, unitId, addr)) addr++;
  openMasterPointEditor(area, unitId, addr, true);
}
function renderMasterPointEditor() {
  var ed = S.editor;
  var master = curMaster();
  var area = ed.area, addr = ed.address, unitId = ed.unitId;
  var w = ed.isNew ? null : watchAt(master, area, unitId, addr);
  var local = localPointForMaster(master, area, unitId, addr);
  var bit = AREA[area].bit;
  var f = ed.form || {};  // 校验失败重渲染时保留刚填的值
  function val(key, fallback) { return f[key] !== undefined ? f[key] : fallback; }
  var html = '<form data-form="master-point-save" class="modal-form">' +
    '<p class="desc" style="margin:0">' + AREA[area].label + "区" +
    (ed.isNew ? " · 新增点位（站号和地址已有同点位时，保存即修改那个点位）"
              : " · " + pointRef(area, unitId, addr) + "（协议地址 " + addr + "）") +
    (AREA[area].writable ? "" : " · 只读区") + "</p>" +
    '<div class="modal-grid">' +
    '<label><span class="label">Unit ID（站号 0~247）</span>' +
    '<input name="unitId" type="number" min="0" max="247" value="' +
    esc(val("unitId", unitId)) + '" class="input"></label>' +
    '<label><span class="label">地址（协议地址 0 起，或填 ' + unitId + "!" + refAddr(area, 0) + '）</span>' +
    '<input name="address" type="text" value="' +
    esc(val("address", addr)) + '" placeholder="如 10 或 1!' + refAddr(area, 10) + '" class="input"></label>' +
    '<label class="span2"><span class="label">名称</span>' +
    '<input name="name" type="text" maxlength="60" value="' +
    esc(val("name", w && w.name ? w.name : "")) +
    '" placeholder="' + esc(local && local.name ? local.name : "如 产量计数器") + '" class="input"></label>';
  if (!bit) {
    html += '<label><span class="label">小数点位数（0~6）</span>' +
      '<input name="decimals" type="number" min="0" max="6" step="1" value="' +
      esc(val("decimals", pointDecimals(w))) + '" class="input"></label>' +
      '<label><span class="label">单位</span>' +
      '<input name="unit" type="text" maxlength="16" value="' +
      esc(val("unit", w && w.unit ? w.unit : "")) +
      '" placeholder="如 ℃" class="input"></label>';
  }
  html += '<label><span class="label">采集间隔 s（最小 0.1，0=只采集一次；如 0.1/1/10）</span>' +
    '<input name="collectIntervalSec" type="number" min="0" max="3600" step="0.1" value="' +
    esc(val("collectIntervalSec", w ? (w.collectIntervalSec || 0) : 0)) + '" class="input"></label>' +
    '</div>' +
    '<p class="desc">地址可填协议地址（如 10，站号用左边 Unit ID），也可直接填 1!' + refAddr(area, 10) +
    " 这种 Unit!参考地址，站号以 ! 前面的为准。" +
    (bit ? "" : "显示值 = 原始值 / 10^小数点（如原始 250、小数点 1 显示 25.0），写入时反算。") + "</p>" +
    (ed.error ? '<p class="error-text">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap"><button type="submit" class="btn-primary">' +
    (ed.isNew ? "保存点位" : "保存设置") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (w ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="clear-master-point">' +
      (ed.confirmClear ? "确认删除点位" : "删除点位") + "</button>" : "") +
    "</div></form>";
  var titleName = w && w.name ? w.name : (local && local.name ? local.name : "");
  $("modalRoot").innerHTML = modalHtml(ed.isNew
    ? "新增" + AREA[area].label + "点位 · " + master.name
    : "编辑点位 · " + (titleName ? titleName + "（" + pointRef(area, unitId, addr) + "）"
                                 : pointRef(area, unitId, addr)), html);
}
function deviceFormDefaults(deviceType, device) {
  if (device) return clone(device);
  if (deviceType === "master") {
    // 主站不填 Unit ID（站号在点位上）；设备指令发送间隔默认 0ms = 不等待
    return {name: "新主站", host: "127.0.0.1",
      port: S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502,
      protocol: "tcp", timeoutSec: 3, cmdIntervalMs: 0, autoConnect: false};
  }
  var nextUnit = Math.min(247, Math.max.apply(null, S.cfg.slaves.map(function (x) { return x.unitId; }).concat([0])) + 1);
  return {name: "新从站", unitId: nextUnit,
    port: S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502, protocol: "both",
    rtuCrcCheck: true, autoStart: true,
    coilCount: 0, discreteCount: 0, holdingCount: 0, inputCount: 0};
}
function defaultTemplateFile() {
  var t = (S.slaveTemplates || []).filter(function (x) { return x.default; })[0]
    || (S.slaveTemplates || [])[0];
  return t ? t.file : "";
}
function openDeviceEditor(deviceType, device) {
  S.editor = {type: "device", deviceType: deviceType, device: device, mode: "form",
    form: deviceFormDefaults(deviceType, device),
    template: device ? "" : defaultTemplateFile(),
    yaml: "", error: "", confirmDelete: false, loaded: false, testResult: ""};
  renderDeviceEditor();
}
function openSlaveEditor(slave) { openDeviceEditor("slave", slave); }
function loadDeviceYaml() {
  var ed = S.editor;
  if (!ed || ed.type !== "device" || ed.loaded) return;
  var url;
  if (ed.device) {
    url = "/api/devices/" + ed.deviceType + "/" + encodeURIComponent(ed.device.id) + ".yaml";
  } else if (ed.deviceType === "master") {
    url = "/api/device-template?type=master&port=" + (S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502);
  } else {
    url = "/api/device-template?type=slave&unit_id=" + Math.min(247, Math.max.apply(null, S.cfg.slaves.map(function (x) { return x.unitId; }).concat([0])) + 1) +
      "&port=" + (S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502);
  }
  fetch(url).then(function (r) { return r.text(); }).then(function (text) {
    if (S.editor === ed) { ed.yaml = text; ed.loaded = true; if (ed.mode === "yaml") renderDeviceEditor(); }
  }).catch(function (e) {
    if (S.editor === ed) { ed.error = "YAML 加载失败：" + e.message; renderDeviceEditor(); }
  });
}
function captureDeviceForm() {
  var ed = S.editor;
  var form = $("deviceForm");
  if (!ed || !form) return;
  var fd = formData(form);
  Object.keys(fd).forEach(function (k) { ed.form[k] = fd[k]; });
  ["rtuCrcCheck", "autoStart", "autoConnect"].forEach(function (name) {
    var box = form.querySelector('[name="' + name + '"]');
    if (box) ed.form[name] = box.checked;
  });
  var tpl = form.querySelector('[name="template"]');
  if (tpl) ed.template = tpl.value;
}
function deviceFormHtml(ed) {
  var f = ed.form;
  var isMaster = ed.deviceType === "master";
  function num(name, label, val, min, max, step) {
    return '<label><span class="label">' + label + '</span><input name="' + name +
      '" type="number" min="' + min + '" max="' + max + '"' + (step ? ' step="' + step + '"' : "") +
      ' value="' + esc(val) + '" class="input"></label>';
  }
  var html = '<form id="deviceForm" class="modal-form"><div class="modal-grid">' +
    '<label class="span2"><span class="label">名称</span><input name="name" type="text" maxlength="60" value="' +
    esc(f.name || "") + '" class="input"></label>';
  if (isMaster) {
    html += '<label><span class="label">要连接的 IP / 主机名</span><input name="host" type="text" maxlength="255" value="' +
      esc(f.host || "127.0.0.1") + '" placeholder="192.168.1.10" class="input"></label>' +
      num("port", "端口", f.port, 1, 65535) +
      num("cmdIntervalMs", "指令发送间隔 ms（每发一条指令等待该时间才发送下一条，0=不等待）",
          f.cmdIntervalMs === undefined ? 0 : f.cmdIntervalMs, 0, 3600000, 1) +
      num("timeoutSec", "超时（秒）", f.timeoutSec, 0.5, 30, 0.5) +
      '<label style="display:flex;align-items:center;gap:8px;font-size:14px">' +
      '<input name="autoConnect" type="checkbox"' + (f.autoConnect ? " checked" : "") +
      ' style="width:20px;height:20px">是否自动连接（开启后启动系统就自动连接设备，并且开始按配置轮询）</label>';
  } else {
    html += num("unitId", "Unit ID（站号 1~247）", f.unitId, 1, 247) +
      num("port", "监听端口", f.port, 1, 65535) +
      num("coilCount", "线圈生成点位数量", f.coilCount, 0, 65536) +
      num("discreteCount", "离散输入生成点位数量", f.discreteCount, 0, 65536) +
      num("holdingCount", "保持寄存器生成点位数量", f.holdingCount, 0, 65536) +
      num("inputCount", "输入寄存器生成点位数量", f.inputCount, 0, 65536) +
      '<label style="display:flex;align-items:center;gap:8px;font-size:14px">' +
      '<input name="rtuCrcCheck" type="checkbox"' + (f.rtuCrcCheck === false ? "" : " checked") +
      ' style="width:20px;height:20px">RTU 校验 CRC（取消勾选后 CRC 不对的 RTU 帧也应答，TCP 不受影响）</label>' +
      '<label style="display:flex;align-items:center;gap:8px;font-size:14px">' +
      '<input name="autoStart" type="checkbox"' + (f.autoStart === false ? "" : " checked") +
      ' style="width:20px;height:20px">是否自动启动监听（默认开，程序启动就监听；关掉则不监听端口）</label>' +
      (ed.device ? "" :
        '<label class="span2"><span class="label">点位模板（templates/ 目录，默认模板已选中；选「不使用模板」则空点位）</span>' +
        '<select name="template" class="input" aria-label="点位模板">' +
        '<option value=""' + (!ed.template ? " selected" : "") + ">不使用模板（空点位）</option>" +
        (S.slaveTemplates || []).map(function (t) {
          return '<option value="' + esc(t.file) + '"' +
            (ed.template === t.file ? " selected" : "") + ">" + esc(t.name) +
            (t.default ? "（默认）" : "") + "</option>";
        }).join("") + "</select></label>");
  }
  html += '<label class="span2"><span class="label">协议</span><select name="protocol" class="input" aria-label="协议">' +
    (isMaster ? "" : '<option value="both"' + (f.protocol === "both" ? " selected" : "") +
      ">Modbus RTU 和 TCP 双协议（默认，同一端口自动识别）</option>") +
    '<option value="tcp"' + (f.protocol === "tcp" ? " selected" : "") + ">标准 Modbus TCP</option>" +
    '<option value="rtu"' + (f.protocol === "rtu" ? " selected" : "") + ">TCP 转 RTU（RTU over TCP，带 CRC）</option>" +
    "</select></label></div></form>" +
    '<p class="desc">' + (isMaster
      ? "主站（连接从站设备调试）不填 Unit ID，站号在点位上（如 1!10001）。设备指令发送间隔默认 0ms（不等待）：每发一条指令等待该毫秒才发下一条；点位采集间隔在点位编辑里设（单位 s）。保存后在主站调试里新增点位；默认没有点位。"
      : "四区数量是生成点位数量（地址从 0 起；套用模板时按模板 counts 生成，如默认模板线圈 126、其余三区各 1000，points 覆盖具体点位配置）。新建从站默认协议为 Modbus RTU 和 TCP 双协议，并默认套用默认点位模板（可改选其他模板或不使用）；模板只在新建时套用，不影响已有设备。自己加模板：把 .yaml 放进项目根 templates/ 目录，刷新页面即可选。") + "</p>";
  return html;
}
function renderDeviceEditor() {
  var ed = S.editor;
  var device = ed.device;
  var isMaster = ed.deviceType === "master";
  var html = "";
  if (!device) {
    html += '<div class="flexwrap" style="margin-bottom:12px" role="radiogroup" aria-label="设备类型">' +
      '<span class="label" style="align-self:center;margin:0">设备类型：</span>' +
      '<label style="display:flex;align-items:center;gap:4px;font-size:14px"><input type="radio" name="deviceType" value="slave"' +
      (!isMaster ? " checked" : "") + '>从站（模拟设备）</label>' +
      '<label style="display:flex;align-items:center;gap:4px;font-size:14px"><input type="radio" name="deviceType" value="master"' +
      (isMaster ? " checked" : "") + '>主站（连接从站调试）</label></div>';
  }
  html += '<div class="flexwrap" style="margin-bottom:12px" role="group" aria-label="添加方式">' +
    '<button type="button" class="' + (ed.mode === "form" ? "btn-active" : "btn") +
    '" aria-pressed="' + (ed.mode === "form") + '" data-action="device-mode" data-mode="form">图形填写</button>' +
    '<button type="button" class="' + (ed.mode === "yaml" ? "btn-active" : "btn") +
    '" aria-pressed="' + (ed.mode === "yaml") + '" data-action="device-mode" data-mode="yaml">导入单设备（包含点位）/ YAML 编辑</button></div>';
  if (ed.mode === "form") {
    html += deviceFormHtml(ed);
  } else {
    html += '<p class="desc">导入单设备（包含点位）：直接改 YAML、粘贴「导出单设备（包含点位）」导出的内容，或导入单设备 .yaml 文件。备份文件请用顶部「恢复」，点位文件请用点位区「导入点位」，选错会报错。' +
      (isMaster ? "host/port 是要连接的地址，站号在点位 unit_id 上（也可写 address: \"1!40011\"），watch 只写配置里有的点位。"
                : "counts 是四区地址范围，points 只写配置里有的点位，rtu_crc_check 控制 RTU 是否校验 CRC。") +
      (device ? "保存时点位以这里的 YAML 为准：文件里没有的区/点位会被删除。" : "") + "</p>" +
      '<div class="flexwrap" style="margin-top:8px">' +
      '<label class="btn" style="cursor:pointer">导入单设备文件' +
      '<input type="file" id="deviceYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的单设备文件（包含点位）" class="hidden"></label>' +
      '<button type="button" class="btn" data-action="export-device-yaml-text">导出单设备（包含点位）</button></div>' +
      '<textarea id="deviceYamlText" class="yaml-text" aria-label="设备 YAML" spellcheck="false" placeholder="加载 YAML 中…">' +
      esc(ed.yaml) + "</textarea>";
  }
  if (ed.error) html += '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>";
  if (ed.testResult) html += '<p class="' + (ed.testOk ? "desc" : "error-text") +
    '" style="margin-top:8px" role="status">' + esc(ed.testResult) + "</p>";
  html += '<div class="flexwrap" style="margin-top:12px">' +
    (!isMaster ? '<button type="button" class="btn" data-action="slave-test">测试连接（端口）</button>' : "") +
    '<button type="button" class="btn-primary" data-action="' + (ed.mode === "form" ? "save-device-form" : "save-device-yaml") + '">' +
    (device ? "保存设备" : "添加设备") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (device
      ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="delete-device">' +
        (ed.confirmDelete ? "确认删除" + (isMaster ? "" : "（含点位）") : "删除设备") + "</button>"
      : "") +
    "</div>";
  $("modalRoot").innerHTML = modalHtml(
    device ? "编辑" + (isMaster ? "主站" : "从站") + "设备 · " + device.name : "添加设备", html, true);
  var fileInput = $("deviceYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) { ed.yaml = text; ed.loaded = true; ed.error = ""; renderDeviceEditor(); });
    });
  }
  document.querySelectorAll('input[name="deviceType"]').forEach(function (radio) {
    radio.addEventListener("change", function () {
      if (radio.checked && ed.deviceType !== radio.value) {
        ed.deviceType = radio.value;
        ed.form = deviceFormDefaults(ed.deviceType, null);
        ed.template = defaultTemplateFile();
        ed.yaml = ""; ed.error = ""; ed.loaded = false;
        renderDeviceEditor();
        if (ed.mode === "yaml") loadDeviceYaml();
      }
    });
  });
}
function saveDeviceForm() {
  var ed = S.editor;
  captureDeviceForm();
  var f = ed.form;
  var isMaster = ed.deviceType === "master";
  function fail(msg) { ed.error = msg; renderDeviceEditor(); }
  var name = String(f.name || "").trim();
  var port = Number(f.port), unitId = Number(f.unitId);
  if (!name) { fail("给设备起个名字。"); return; }
  if (!Number.isInteger(port) || port < 1 || port > 65535) { fail("端口要在 1~65535。"); return; }
  if (!isMaster && (!Number.isInteger(unitId) || unitId < 1 || unitId > 247)) {
    fail("Unit ID（站号）要在 1~247。"); return;
  }
  var next = clone(S.cfg);
  var deviceId;
  if (isMaster) {
    var host = String(f.host || "").trim();
    var timeoutSec = Number(f.timeoutSec);
    if (!host || /\s/.test(host)) { fail("IP / 主机名不能为空，也不能带空格，如 192.168.1.10。"); return; }
    if (!isFinite(timeoutSec) || timeoutSec < 0.5 || timeoutSec > 30) { fail("超时要在 0.5~30 秒。"); return; }
    var pollMs = Number(f.cmdIntervalMs);
    if (!isFinite(pollMs) || pollMs < 0 || pollMs > 3600000) {
      fail("指令发送间隔填 0ms（不等待）或正数 ms，如 100、1000。"); return;
    }
    var oldM = ed.device;
    deviceId = oldM ? oldM.id : uid();
    var master = {id: deviceId, name: name, host: host, port: port,
      defaultUnitId: oldM ? (oldM.defaultUnitId || 1) : 1,
      protocol: f.protocol === "rtu" ? "rtu" : "tcp", timeoutSec: timeoutSec,
      cmdIntervalMs: Math.round(pollMs), autoConnect: f.autoConnect === true,
      scan: oldM ? oldM.scan : {coil: {start: 0, count: 24}, discrete: {start: 0, count: 16},
        holding: {start: 0, count: 20}, input: {start: 0, count: 20}},
      watch: oldM ? oldM.watch : []};
    var foundM = false;
    next.masters = next.masters.map(function (m) {
      if (m.id === deviceId) { foundM = true; return master; }
      return m;
    });
    if (!foundM) next.masters.push(master);
    S.deviceKind = "master"; S.masterId = deviceId;
    S.logScope = {kind: "master", id: deviceId};
    S.scanResults = {}; S.watchValues = {}; S.pointValues = {}; S.writeFeedback = {}; S.writeTarget = null; S.masterPage = 0;
  } else {
    var counts = {};
    var keys = ["coilCount", "discreteCount", "holdingCount", "inputCount"];
    for (var i = 0; i < keys.length; i++) {
      var v = Number(f[keys[i]]);
      if (!Number.isInteger(v) || v < 0 || v > 65536) { fail("四区点位数量要在 0~65536。"); return; }
      counts[keys[i]] = v;
    }
    var oldS = ed.device;
    deviceId = oldS ? oldS.id : uid();
    var slave = {id: deviceId, name: name, unitId: unitId, port: port,
      protocol: ["rtu", "both"].indexOf(f.protocol) >= 0 ? f.protocol : "tcp",
      rtuCrcCheck: f.rtuCrcCheck !== false, autoStart: f.autoStart !== false,
      coilCount: counts.coilCount, discreteCount: counts.discreteCount,
      holdingCount: counts.holdingCount, inputCount: counts.inputCount};
    var foundS = false;
    next.slaves = next.slaves.map(function (x) {
      if (x.id === deviceId) { foundS = true; return slave; }
      return x;
    });
    if (!foundS) next.slaves.push(slave);
    S.deviceKind = "slave"; S.slaveId = deviceId;
    S.logScope = {kind: "slave", id: deviceId};
  }
  var wasEdit = !!ed.device;
  if (!isMaster && !wasEdit && ed.template) {
    // 新建从站套用模板：后端按模板生成点位进配置文件
    var tplFile = ed.template;
    var slavePayload = next.slaves.filter(function (x) { return x.id === deviceId; })[0];
    closeEditor();
    api("/api/slaves/from-template", {slave: slavePayload, template: tplFile})
      .then(function (data) {
        applyServerConfig(data.config, data.warnings);
        S.deviceKind = "slave"; S.slaveId = data.slaveId;
        S.logScope = {kind: "slave", id: data.slaveId};
        setNotice("已添加从站设备「" + name + "」，套用模板 " + tplFile +
          " 生成点位（" + data.summary + "），已保存到配置文件。");
        renderAll(); pollLogs();
      }).catch(function (e) {
        setNotice("添加从站失败：" + e.message);
        refreshState();
      });
    return;
  }
  closeEditor();
  saveConfig(next, wasEdit ? "设备已保存，立即生效。"
    : "已添加" + (isMaster ? "主站" : "从站") + "设备「" + name + "」。");
}
function openMasterEditor(master) {
  S.editor = {type: "master", master: master, protocol: master ? master.protocol : "tcp", error: "", confirmDelete: false};
  renderMasterEditor();
}
function renderMasterEditor() {
  var ed = S.editor;
  var m = ed.master;
  var html = '<form data-form="master-save" class="modal-form">' +
    '<label><span class="label">连接名称</span><input name="name" type="text" maxlength="60" value="' +
    esc(m ? m.name : "") + '" placeholder="如 本机从站 / PLC / 串口服务器" class="input"></label>' +
    '<div class="modal-grid">' +
    '<label><span class="label">IP / 主机名</span><input name="host" type="text" maxlength="255" value="' +
    esc(m ? m.host : "127.0.0.1") + '" placeholder="192.168.1.10" class="input"></label>' +
    '<label><span class="label">端口</span><input name="port" type="number" min="1" max="65535" value="' + (m ? m.port : 502) + '" class="input"></label>' +
    '<label><span class="label">指令发送间隔 ms（每发一条指令等待该时间才发送下一条，0=不等待）</span><input name="cmdIntervalMs" type="number" min="0" max="3600000" step="1" value="' + (m ? (m.cmdIntervalMs || 0) : 0) + '" class="input"></label>' +
    '<label><span class="label">超时（秒）</span><input name="timeoutSec" type="number" min="0.5" max="30" step="0.5" value="' + (m ? m.timeoutSec : 3) + '" class="input"></label>' +
    '<label class="span2"><span class="label">协议</span><select id="masterProtocol" class="input" aria-label="协议">' +
    '<option value="tcp"' + (ed.protocol === "tcp" ? " selected" : "") + ">标准 Modbus TCP（MBAP 头）</option>" +
    '<option value="rtu"' + (ed.protocol === "rtu" ? " selected" : "") + ">TCP 转 RTU（RTU over TCP，带 CRC）</option>" +
    "</select></label></div>" +
    '<label style="display:flex;align-items:center;gap:8px;font-size:14px">' +
    '<input name="autoConnect" type="checkbox"' + (m && m.autoConnect ? " checked" : "") +
    ' style="width:20px;height:20px">是否自动连接（开启后启动系统就自动连接设备，并且开始按配置轮询）</label>' +
    '<p class="desc">站号在点位上（如 1!10001），这里不填 Unit ID；改连接参数不会清掉点位。设备指令发送间隔是每发一条指令后等待的时间（ms，0=不等待）；点位采集间隔（s）在点位编辑里设。</p>' +
    (ed.error ? '<p class="error-text">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap"><button type="submit" class="btn-primary">保存连接</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (m ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="delete-master">' +
      (ed.confirmDelete ? "确认删除" : "删除连接") + "</button>" : "") +
    "</div></form>";
  $("modalRoot").innerHTML = modalHtml(m ? "编辑连接 · " + m.name : "添加连接", html);
}
function openImportMasterPoints() {
  var master = curMaster();
  if (!master) { setNotice("还没有主站设备，点「添加设备」选主站添加。"); return; }
  S.editor = {type: "import-master-points", text: "", error: ""};
  renderImportMasterPoints();
}
function renderImportMasterPoints() {
  var ed = S.editor;
  var master = curMaster();
  var html = '<p class="desc">导入点位到当前主站设备「' + esc(master.name) +
    "」。粘贴「导出点位」导出的内容（备份/单设备文件选错会报错），或选择 .yaml 文件；" +
    "这个区的点位以导入文件为准：先删除现有本区点位再导入，文件里没有的" +
    "本区点位会被删掉，其他区的点位不动。当前选中区是" + AREA[S.area].label +
    "，YAML 里没写 area 的点位按这个区导入。</p>" +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML 文件' +
    '<input type="file" id="masterPointsYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的点位 YAML 文件" class="hidden"></label></div>' +
    '<textarea id="masterPointsYamlText" class="yaml-text" style="height:224px" aria-label="粘贴要导入的点位 YAML" spellcheck="false" ' +
    'placeholder="area: holding&#10;points:&#10;  - unit_id: 1&#10;    address: 10&#10;    name: 产量计数器&#10;    collect_interval_s: 1&#10;    decimals: 1&#10;    unit: 个">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-master-points">导入点位</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button></div>';
  $("modalRoot").innerHTML = modalHtml("导入点位 · " + master.name, html, true);
  var fileInput = $("masterPointsYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) { ed.text = text; ed.error = ""; renderImportMasterPoints(); });
    });
  }
}
function openImportSlavePoints() {
  var slave = curSlave();
  if (!slave) { setNotice("还没有从站设备。"); return; }
  if (S.area === "runtime") { setNotice("先选线圈/离散输入/保持寄存器/输入寄存器区，再导入本区点位。"); return; }
  S.editor = {type: "import-slave-points", text: "", error: ""};
  renderImportSlavePoints();
}
function renderImportSlavePoints() {
  var ed = S.editor;
  var slave = curSlave();
  var html = '<p class="desc">导入点位到当前从站「' + esc(slave.name) +
    "」。粘贴「导出点位」导出的内容（备份/单设备文件选错会报错），或选择 .yaml 文件；" +
    "这个区的点位以导入文件为准：先删除现有本区点位再导入，文件里没有的" +
    "本区点位会被删掉，其他区的点位不动。当前选中区是" + AREA[S.area].label +
    "，YAML 里没写 area 的点位按这个区导入。字段：address/name/value/writable/" +
    "decimals/unit/behavior。</p>" +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML 文件' +
    '<input type="file" id="slavePointsYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的从站点位 YAML 文件" class="hidden"></label></div>' +
    '<textarea id="slavePointsYamlText" class="yaml-text" style="height:224px" aria-label="粘贴要导入的从站点位 YAML" spellcheck="false" ' +
    'placeholder="area: holding&#10;points:&#10;  - address: 10&#10;    name: 产量计数器&#10;    value: 0&#10;    writable: true&#10;    decimals: 0&#10;    unit: 个&#10;    behavior: {kind: increment, interval_sec: 5, step: 1, min: 0, max: 100}">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-slave-points">导入点位</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button></div>';
  $("modalRoot").innerHTML = modalHtml("导入点位 · " + slave.name, html, true);
  var fileInput = $("slavePointsYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) { ed.text = text; ed.error = ""; renderImportSlavePoints(); });
    });
  }
}
function renderAll() {
  if (!S.cfg) return;
  renderControl();
  renderSlaveTabs();
  renderSlaveCard();
  renderPoints();
  renderMaster();
  renderLogs();
}
function downloadText(filename, text, mime) {
  var blob = new Blob([text], {type: mime || "text/plain;charset=utf-8"});
  var url = URL.createObjectURL(blob);
  var a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
}
function downloadUrl(url) {
  var a = document.createElement("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
function configToCsv(cfg) {
  var rows = ["slave_name,unit_id,port,coil_count,discrete_count,holding_count,input_count,area,address,name,value,writable,behavior,interval_sec,step,min,max"];
  cfg.points.forEach(function (p) {
    var s = null;
    cfg.slaves.forEach(function (x) { if (x.id === p.slaveId) s = x; });
    if (!s) return;
    var cells = [s.name, s.unitId, s.port, s.coilCount, s.discreteCount, s.holdingCount, s.inputCount,
      p.area, p.address, p.name, p.value, p.writable ? 1 : 0,
      p.behavior.kind, p.behavior.intervalSec, p.behavior.step, p.behavior.min, p.behavior.max];
    rows.push(cells.map(function (c) { return String(c).replace(/,/g, "，"); }).join(","));
  });
  return rows.join("\n") + "\n";
}

function formData(form) {
  var out = {};
  var fd = new FormData(form);
  fd.forEach(function (v, k) { out[k] = v; });
  return out;
}
document.addEventListener("click", function (ev) {
  var btn = ev.target.closest ? ev.target.closest("[data-action]") : null;
  if (!btn || !S.cfg) return;
  var action = btn.getAttribute("data-action");
  var slave = curSlave();
  var master = curMaster();
  if (action === "select-slave") {
    S.deviceKind = "slave";
    S.slaveId = btn.getAttribute("data-id");
    S.rangeStart = 0;
    S.search = "";
    $("search").value = "";
    S.logScope = {kind: "slave", id: S.slaveId};
    persistUi();
    renderAll();
  } else if (action === "add-device" || action === "add-slave") {
    openDeviceEditor("slave", null);
  } else if (action === "add-master-device") {
    openDeviceEditor("master", null);
  } else if (action === "edit-slave") {
    openDeviceEditor("slave", slave);
  } else if (action === "edit-master-yaml") {
    openDeviceEditor("master", master);
  } else if (action === "select-master-device") {
    S.deviceKind = "master";
    S.masterId = btn.getAttribute("data-id");
    S.logScope = {kind: "master", id: S.masterId};
    S.scanResults = {}; S.watchValues = {}; S.pointValues = {}; S.writeFeedback = {}; S.writeTarget = null; S.masterPage = 0;
    persistUi();
    renderAll();
  } else if (action === "export-device") {
    var dtype = btn.getAttribute("data-type") || "slave";
    downloadUrl("/api/devices/" + dtype + "/" + encodeURIComponent(btn.getAttribute("data-id")) + ".yaml");
    var expDevice = dtype === "master" ? master : slave;
    setNotice("已导出单设备（包含点位）：这台设备配置里四个区的点位都在里面（" +
      (expDevice ? devicePointCountsText(dtype, expDevice) : "") +
      "），与当前选中的区无关。在「添加设备」里选" + (dtype === "master" ? "主站" : "从站") + "导入就能加回来。");
  } else if (action === "select-area") {
    S.area = btn.getAttribute("data-area");
    S.rangeStart = 0;
    S.masterPage = 0;
    S.search = "";
    $("search").value = "";
    persistUi();
    renderAll();
  } else if (action === "toggle-bit") {
    var sid = btn.getAttribute("data-slave"), ar = btn.getAttribute("data-area"), ad = Number(btn.getAttribute("data-addr"));
    localSet(sid, ar, ad, valueOf(sid, ar, ad) ? 0 : 1);
  } else if (action === "edit-point") {
    openPointEditor(btn.getAttribute("data-area"), Number(btn.getAttribute("data-addr")));
  } else if (action === "page-prev") {
    if (btn.getAttribute("data-kind") === "master") { S.masterPage = Math.max(0, S.masterPage - 1); renderMaster(); }
    else { S.rangeStart = Math.max(0, S.rangeStart - 10); renderPoints(); }
  } else if (action === "page-next") {
    if (btn.getAttribute("data-kind") === "master") { S.masterPage += 1; renderMaster(); }
    else { S.rangeStart += 10; renderPoints(); }
  } else if (action === "toggle-conns") {
    S.showConns = !S.showConns;
    renderSlaveCard();
  } else if (action === "pause-slave") {
    var paused = S.pausedSlaves.indexOf(slave.id) >= 0;
    api("/api/pause", {running: paused, slaveId: slave.id}).then(function (data) {
      S.pausedSlaves = data.pausedSlaves || [];
      setNotice("从站「" + slave.name + "」模拟已" + (paused ? "继续" : "暂停") + "（仍在监听）。");
      renderAll();
      pollLogs();
    }).catch(function (e) { setNotice("操作失败：" + e.message); });
  } else if (action === "reset-values") {
    api("/api/reset-values", {}).then(function () {
      setNotice("数值已重置为各点位的初始值。");
      refreshState();
      pollLogs();
    }).catch(function (e) { setNotice("重置失败：" + e.message); });
  } else if (action === "master-disconnect" || action === "master-connect") {
    var connAction = action === "master-connect" ? "connect" : "disconnect";
    api("/api/master/connection", {conn: master, action: connAction}).then(function (data) {
      setNotice(data.text || "");
      refreshState();
      pollLogs();
    }).catch(function (e) { setNotice("操作失败：" + e.message); });
  } else if (action === "toggle-fc") {
    S.fcOpen = !S.fcOpen;
  } else if (action === "batch-open") {
    S.batchOpen = true;
    renderBatch();
  } else if (action === "batch-close") {
    S.batchOpen = false;
    renderBatch();
  } else if (action === "select-master") {
    S.deviceKind = "master";
    S.masterId = btn.getAttribute("data-id");
    S.logScope = {kind: "master", id: S.masterId};
    S.scanResults = {};
    S.watchValues = {};
    S.writeTarget = null;
    persistUi();
    renderAll();
  } else if (action === "add-master") {
    openMasterEditor(null);
  } else if (action === "edit-master") {
    openMasterEditor(master);
  } else if (action === "export-master-points") {
    if (!master) { setNotice("还没有主站设备，点「添加设备」选主站添加。"); return; }
    var exportCount = masterAreaPointCount(master, S.area);
    downloadUrl("/api/masters/" + encodeURIComponent(master.id) +
      "/points.yaml?area=" + encodeURIComponent(S.area));
    setNotice("已导出点位：主站「" + master.name + "」" + AREA[S.area].label +
      "区共 " + exportCount + " 个点位（只含这个区配置里有的点位，不含其他区和连接参数）。");
  } else if (action === "export-slave-points") {
    if (!slave) { setNotice("还没有从站设备。"); return; }
    if (S.area === "runtime") { setNotice("先选线圈/离散输入/保持寄存器/输入寄存器区，再导出本区点位。"); return; }
    downloadUrl("/api/slaves/" + encodeURIComponent(slave.id) +
      "/points.yaml?area=" + encodeURIComponent(S.area));
    setNotice("已导出点位：从站「" + slave.name + "」" + AREA[S.area].label +
      "区共 " + slaveAreaPointCount(slave, S.area) + " 个点位（count 生成数量 + 覆盖配置）。");
  } else if (action === "clear-slave-points" || action === "clear-master-points") {
    // 清空本区点位：点两次确认，删完落盘（刷新/重启不回来）
    var isMasterClear = action === "clear-master-points";
    var clearDevice = isMasterClear ? master : slave;
    if (!clearDevice) { setNotice(isMasterClear ? "还没有主站设备。" : "还没有从站设备。"); return; }
    if (S.area === "runtime") { setNotice("先选线圈/离散输入/保持寄存器/输入寄存器区，再清空本区点位。"); return; }
    var clearCount = isMasterClear ? masterAreaPointCount(master, S.area)
                                   : slaveAreaPointCount(slave, S.area);
    if (!clearCount) { setNotice(AREA[S.area].label + "区已经没有点位了。"); return; }
    var clearKey = action + ":" + clearDevice.id + ":" + S.area;
    if (S.confirmClearPoints !== clearKey) {
      S.confirmClearPoints = clearKey;
      btn.textContent = "确认清空本区 " + clearCount + " 个点位";
      setNotice("再点一次「确认清空」删除" + (isMasterClear ? "主站" : "从站") + "「" +
        clearDevice.name + "」" + AREA[S.area].label + "区全部 " + clearCount +
        " 个点位，其他区不动。");
      setTimeout(function () {
        if (S.confirmClearPoints === clearKey) {
          S.confirmClearPoints = "";
          btn.textContent = "清空本区点位";
        }
      }, 5000);
      return;
    }
    S.confirmClearPoints = "";
    var nextClear = clone(S.cfg);
    if (isMasterClear) {
      nextClear.masters.forEach(function (m) {
        if (m.id === master.id) m.watch = m.watch.filter(function (w) { return w.area !== S.area; });
      });
    } else {
      nextClear.points = nextClear.points.filter(function (pt) {
        return !(pt.slaveId === slave.id && pt.area === S.area);
      });
      nextClear.slaves.forEach(function (x) {
        if (x.id === slave.id) x[AREA[S.area].countKey] = 0;  // 生成数量归 0 才算清空
      });
    }
    saveConfig(nextClear, "已清空" + (isMasterClear ? "主站" : "从站") + "「" +
      clearDevice.name + "」" + AREA[S.area].label + "区全部 " + clearCount +
      " 个点位，其他区不动。", true);
  } else if (action === "import-slave-points") {
    openImportSlavePoints();
  } else if (action === "do-import-slave-points") {
    var eds2 = S.editor;
    var textS = $("slavePointsYamlText").value;
    if (!textS.trim()) {
      eds2.error = "内容是空的，先粘贴或选择文件。"; eds2.text = textS;
      renderImportSlavePoints(); return;
    }
    api("/api/slaves/" + encodeURIComponent(slave.id) + "/points-yaml",
        {yaml: textS, area: S.area}).then(function (data) {
      applyServerConfig(data.config, data.warnings);
      closeEditor();
      setNotice("点位已导入从站「" + slave.name + "」并保存：" + data.summary +
        "（以导入文件为准替换，删除旧点位 " + data.deleted + " 个，其他区不动）。");
      renderAll();
      pollLogs();
    }).catch(function (e) {
      eds2.error = "导入失败：" + e.message;
      eds2.text = textS;
      renderImportSlavePoints();
    });
  } else if (action === "import-master-points") {
    openImportMasterPoints();
  } else if (action === "add-master-point") {
    openAddMasterPoint();
  } else if (action === "do-import-master-points") {
    var ed = S.editor;
    var text = $("masterPointsYamlText").value;
    if (!text.trim()) {
      ed.error = "内容是空的，先粘贴或选择文件。"; ed.text = text;
      renderImportMasterPoints(); return;
    }
    api("/api/masters/" + encodeURIComponent(master.id) + "/points-yaml",
        {yaml: text, area: S.area}).then(function (data) {
      applyServerConfig(data.config, data.warnings);
      closeEditor();
      setNotice("点位已导入主站「" + master.name + "」并保存：" + data.summary +
        "（以导入文件为准替换，删除旧点位 " + data.deleted + " 个，其他区不动）。");
      renderAll();
      pollLogs();
    }).catch(function (e) {
      ed.error = "导入失败：" + e.message;
      ed.text = text;
      renderImportMasterPoints();
    });
  } else if (action === "scan-area") {
    scanArea(btn.getAttribute("data-area"), false);
  } else if (action === "toggle-polling") {
    togglePolling();
  } else if (action === "scan-write-coil") {
    writeCard("coil", Number(btn.getAttribute("data-unit") || 1),
      Number(btn.getAttribute("data-addr")), Number(btn.getAttribute("data-value")));
  } else if (action === "scan-select-holding") {
    S.writeTarget = {area: "holding", address: Number(btn.getAttribute("data-addr"))};
    renderMaster();
  } else if (action === "scan-write-cancel") {
    S.writeTarget = null;
    renderMaster();
  } else if (action === "edit-master-point") {
    openMasterPointEditor(btn.getAttribute("data-area"),
      Number(btn.getAttribute("data-unit") || 1), Number(btn.getAttribute("data-addr")));
  } else if (action === "clear-master-point") {
    var edc = S.editor;
    if (!edc.confirmClear) { edc.confirmClear = true; renderMasterPointEditor(); return; }
    var nextC = clone(S.cfg);
    nextC.masters.forEach(function (m) {
      if (m.id === master.id) {
        m.watch = m.watch.filter(function (x) {
          return !(x.area === edc.area && (x.unitId || 1) === edc.unitId &&
                   x.address === edc.address);
        });
      }
    });
    closeEditor();
    saveConfig(nextC, AREA[edc.area].label + " " + pointRef(edc.area, edc.unitId, edc.address) + " 点位已删除。", true);
  } else if (action === "point-read") {
    var prUnit = Number(btn.getAttribute("data-unit") || 1);
    setWriteFeedback(master, btn.getAttribute("data-area"), prUnit,
      Number(btn.getAttribute("data-addr")), null);
    var prWatch = watchAt(master, btn.getAttribute("data-area"), prUnit,
      Number(btn.getAttribute("data-addr")));
    if (prWatch) readWatch(prWatch, false);
  } else if (action === "watch-read") {
    var w = master.watch.filter(function (x) { return x.id === btn.getAttribute("data-id"); })[0];
    if (w) readWatch(w, false);
  } else if (action === "watch-delete") {
    var next = clone(S.cfg);
    next.masters.forEach(function (m) {
      if (m.id === master.id) m.watch = m.watch.filter(function (x) { return x.id !== btn.getAttribute("data-id"); });
    });
    saveConfig(next, "点位设置已删除。", true);
  } else if (action === "log-scope-toggle") {
    if (S.logScope.kind === "all") {
      S.logScope = S.deviceKind === "master"
        ? {kind: "master", id: S.masterId} : {kind: "slave", id: S.slaveId};
    } else {
      S.logScope = {kind: "all", id: ""};
    }
    renderLogs();
  } else if (action === "do-import-all") {
    var edImp = S.editor;
    var impText = $("importAllText") ? $("importAllText").value : edImp.text;
    if (!impText.trim()) { edImp.error = "内容是空的，先粘贴或选择文件。"; edImp.text = impText; renderImportAll(); return; }
    if (!edImp.confirm) {
      edImp.confirm = true; edImp.text = impText; edImp.error = "";
      renderImportAll();
      setNotice("恢复会替换当前全部从站、点位和主站连接。再点一次确认。");
      return;
    }
    api("/api/import", {text: impText}).then(function (data) {
      applyServerConfig(data.config, data.warnings);
      S.slaveId = S.cfg.ui.slaveId;
      S.masterId = S.cfg.ui.masterId;
      S.area = S.cfg.ui.area;
      S.deviceKind = "slave";
      S.logScope = {kind: "all", id: ""};
      S.scanResults = {}; S.watchValues = {}; S.pointValues = {}; S.writeFeedback = {}; S.masterPage = 0; S.rangeStart = 0;
      closeEditor();
      setNotice("恢复完成：" + S.cfg.slaves.length + " 个从站、" + S.cfg.points.length + " 个点位、" + S.cfg.masters.length + " 个主站连接。");
      renderAll();
      refreshState();
      pollLogs();
    }).catch(function (e) {
      edImp.error = "恢复失败：" + e.message; edImp.text = impText; edImp.confirm = false;
      renderImportAll();
    });
  } else if (action === "reset-example") {
    var edReset = S.editor;
    if (!edReset.confirmReset) {
      edReset.confirmReset = true;
      if ($("importAllText")) edReset.text = $("importAllText").value;
      renderImportAll();
      setNotice("恢复示例会清掉当前保存的配置，再点一次确认。先导出可以留底。");
      return;
    }
    api("/api/reset", {}).then(function (data) {
      applyServerConfig(data.config, data.warnings);
      S.slaveId = S.cfg.ui.slaveId;
      S.masterId = S.cfg.ui.masterId;
      S.area = S.cfg.ui.area;
      S.deviceKind = "slave";
      S.logScope = {kind: "all", id: ""};
      S.scanResults = {}; S.watchValues = {}; S.pointValues = {}; S.writeFeedback = {};
      closeEditor();
      setNotice("已恢复示例配置。");
      renderAll();
      refreshState();
      pollLogs();
    }).catch(function (e) { setNotice("恢复示例失败：" + e.message); });
  } else if (action === "close-editor") {
    closeEditor();
  } else if (action === "delete-point") {
    var edp = S.editor;
    if (!edp.confirmDelete) { edp.confirmDelete = true; renderPointEditor(); return; }
    var nextCfg = clone(S.cfg);
    nextCfg.points = nextCfg.points.filter(function (p) { return p.id !== edp.point.id; });
    closeEditor();
    saveConfig(nextCfg, "已删除点位「" + (edp.point.name || edp.point.address) + "」。");
  } else if (action === "device-mode") {
    var edMode = S.editor;
    if (edMode.mode === "form") captureDeviceForm();
    if (edMode.mode === "yaml" && $("deviceYamlText")) edMode.yaml = $("deviceYamlText").value;
    edMode.mode = btn.getAttribute("data-mode");
    edMode.error = "";
    renderDeviceEditor();
    if (edMode.mode === "yaml") loadDeviceYaml();
  } else if (action === "slave-test") {
    var edTest = S.editor;
    var testPort = null;
    if (edTest.mode === "form") {
      captureDeviceForm();
      testPort = Number(edTest.form.port);
    } else {
      if ($("deviceYamlText")) edTest.yaml = $("deviceYamlText").value;
      var mPort = /port\s*:\s*(\d+)/.exec(edTest.yaml || "");
      testPort = mPort ? Number(mPort[1]) : null;
    }
    if (!testPort) { edTest.testOk = false; edTest.testResult = "先填监听端口再测试。"; renderDeviceEditor(); return; }
    edTest.testResult = "正在测试端口 " + testPort + " …"; edTest.testOk = true;
    renderDeviceEditor();
    api("/api/slave-test", {port: testPort, existing_id: edTest.device ? edTest.device.id : null})
      .then(function (data) {
        if (S.editor !== edTest) return;
        edTest.testOk = !!data.ok;
        edTest.testResult = data.text;
        renderDeviceEditor();
      }).catch(function (e) {
        if (S.editor !== edTest) return;
        edTest.testOk = false;
        edTest.testResult = "测试失败：" + e.message;
        renderDeviceEditor();
      });
  } else if (action === "save-device-form") {
    saveDeviceForm();
  } else if (action === "export-device-yaml-text" || action === "export-slave-yaml-text") {
    var yamlText = $("deviceYamlText").value;
    downloadText("modbus-device-" + ((S.editor.device && S.editor.device.name) || "device").replace(/[\\/:*?"<>|\s]+/g, "-") + ".yaml",
      yamlText, "text/yaml;charset=utf-8");
  } else if (action === "save-device-yaml" || action === "save-slave-yaml") {
    var eds = S.editor;
    var text2 = $("deviceYamlText").value;
    api("/api/device-yaml", {type: eds.deviceType, yaml: text2, existing_id: eds.device ? eds.device.id : null})
      .then(function (data) {
        applyServerConfig(data.config, data.warnings);
        S.deviceKind = data.deviceType;
        if (data.deviceType === "master") {
          S.masterId = data.deviceId;
          S.logScope = {kind: "master", id: data.deviceId};
        } else {
          S.slaveId = data.deviceId;
          S.logScope = {kind: "slave", id: data.deviceId};
        }
        closeEditor();
        setNotice((eds.device ? "设备已按 YAML 保存" : "已添加" + (data.deviceType === "master" ? "主站" : "从站") + "设备") +
          "，点位以导入文件为准（" + (data.summary || "") + "，删除旧点位 " +
          (data.deleted || 0) + " 个），立即生效。");
        renderAll();
        refreshState();
        pollLogs();
      })
      .catch(function (e) {
        eds.error = e.message;
        eds.yaml = text2;
        renderDeviceEditor();
      });
  } else if (action === "delete-device" || action === "delete-slave") {
    var edd = S.editor;
    if (!edd.confirmDelete) { edd.confirmDelete = true; renderDeviceEditor(); return; }
    var nextCfg2 = clone(S.cfg);
    if (edd.deviceType === "master") {
      nextCfg2.masters = nextCfg2.masters.filter(function (x) { return x.id !== edd.device.id; });
      S.masterId = nextCfg2.masters[0] ? nextCfg2.masters[0].id : "";
      S.deviceKind = S.masterId ? "master" : "slave";
      S.logScope = S.masterId ? {kind: "master", id: S.masterId} : {kind: "all", id: ""};
    } else {
      nextCfg2.slaves = nextCfg2.slaves.filter(function (s) { return s.id !== edd.device.id; });
      nextCfg2.points = nextCfg2.points.filter(function (pt) { return pt.slaveId !== edd.device.id; });
      S.slaveId = nextCfg2.slaves[0] ? nextCfg2.slaves[0].id : "";
      S.logScope = S.slaveId ? {kind: "slave", id: S.slaveId} : {kind: "all", id: ""};
    }
    var deletedName = edd.device.name;
    closeEditor();
    saveConfig(nextCfg2, "已删除设备「" + deletedName + "」。");
  } else if (action === "delete-master") {
    var edm = S.editor;
    if (!edm.confirmDelete) { edm.confirmDelete = true; renderMasterEditor(); return; }
    var nextCfg3 = clone(S.cfg);
    nextCfg3.masters = nextCfg3.masters.filter(function (m) { return m.id !== edm.master.id; });
    S.masterId = nextCfg3.masters[0] ? nextCfg3.masters[0].id : "";
    closeEditor();
    saveConfig(nextCfg3, "已删除连接「" + edm.master.name + "」。");
  }
});
document.addEventListener("change", function (ev) {
  var el = ev.target;
  if (el.id === "fcSelect") {
    S.fc = Number(el.value);
    S.masterValue = S.fc <= 4 ? "10" : (S.fc === 15 || S.fc === 16) ? "100,200" : "1";
    renderMaster();
  } else if (el.id === "kindSelect" && S.editor && S.editor.type === "point") {
    S.editor.kind = el.value;
    renderPointEditor();
  } else if (el.id === "masterProtocol" && S.editor) {
    S.editor.protocol = el.value;
  } else if (el.getAttribute && el.getAttribute("data-setting") === "page-select") {
    var pageNo = Number(el.value) || 0;
    if (el.getAttribute("data-kind") === "master") { S.masterPage = pageNo; renderMaster(); }
    else { S.rangeStart = pageNo * 10; renderPoints(); }
  } else if (el.getAttribute && el.getAttribute("data-setting")) {
    var setting = el.getAttribute("data-setting");
    // 写入框/本地改值框不是设置项：忽略其 change。以前这里无条件
    // renderMaster()，保持寄存器输入失焦触发 change 时整区重渲染把
    // 表单销毁，点「修改」的提交就丢了——表现为保存寄存器无法写入。
    if (["scan-start", "scan-count", "scan-unit"].indexOf(setting) < 0) return;
    var master = curMaster();
    if (!master) return;
    var v = Number(el.value);
    if (!isFinite(v)) return;
    if (setting === "scan-unit") {
      S.scanUnit = Math.max(0, Math.min(247, Math.round(v)));
      // 扫描 Unit 也保存（存为设备默认站号），刷新页面后恢复，
      // 不再只存在页面内存里一刷新就重置。
      var nextU = clone(S.cfg);
      nextU.masters.forEach(function (m) {
        if (m.id === master.id) m.defaultUnitId = S.scanUnit;
      });
      S.cfg = nextU;
      saveQuietDebounced();
      return;
    }
    var next = clone(S.cfg);
    var target = null;
    next.masters.forEach(function (m) { if (m.id === master.id) target = m; });
    if (!target) return;
    if (setting === "scan-start") {
      var a1 = el.getAttribute("data-area");
      target.scan[a1].start = Math.max(0, Math.min(65535, Math.round(v)));
    } else if (setting === "scan-count") {
      var a2 = el.getAttribute("data-area");
      target.scan[a2].count = Math.max(1, Math.min(AREA[a2].bit ? 2000 : 125, Math.round(v)));
    }
    S.cfg = next;
    saveQuietDebounced();
    renderMaster();
  }
});
document.addEventListener("input", function (ev) {
  if (ev.target.id === "masterAddr") S.masterAddr = ev.target.value;
  if (ev.target.id === "masterValue") S.masterValue = ev.target.value;
});
document.addEventListener("submit", function (ev) {
  var form = ev.target;
  var kind = form.getAttribute("data-form");
  if (!kind) return;
  ev.preventDefault();
  var fd = formData(form);
  var slave = curSlave();
  var master = curMaster();
  if (kind === "local-set") {
    var v = Number(fd.v);
    if (isFinite(v)) localSet(form.getAttribute("data-slave"), form.getAttribute("data-area"),
      Number(form.getAttribute("data-addr")), v);
  } else if (kind === "page-jump") {
    var jump = Number(fd.jump);
    var count = areaCount(slave, S.area);
    if (Number.isInteger(jump) && jump >= 0 && jump < count) {
      S.rangeStart = jump;
      renderPoints();
    }
  } else if (kind === "batch-add") {
    var start = Number(fd.start), n = Number(fd.count);
    var prefix = String(fd.prefix || "").trim();
    var writable = fd.writable === "on";
    var errEl = $("batchError");
    if (!Number.isInteger(start) || start < 0 || start > 65535) { errEl.textContent = "起始地址要在 0~65535。"; return; }
    if (!Number.isInteger(n) || n < 1 || n > 2000 || start + n > 65536) {
      errEl.textContent = "数量要在 1~2000，且起始+数量不超过 65536。";
      return;
    }
    var area = S.area;
    var existing = {};
    S.cfg.points.forEach(function (p) {
      if (p.slaveId === slave.id && p.area === area) existing[p.address] = true;
    });
    var next = clone(S.cfg);
    var added = 0;
    for (var i = 0; i < n; i++) {
      var addr = start + i;
      if (existing[addr]) continue;
      added++;
      next.points.push({
        id: uid(), slaveId: slave.id, area: area, address: addr,
        name: prefix ? prefix + addr : "", value: 0,
        writable: AREA[area].writable ? writable : false,
        decimals: 0, unit: "",
        behavior: {kind: "static", intervalSec: 5, step: 1, min: 0, max: 100}
      });
    }
    next.slaves.forEach(function (s) {
      if (s.id === slave.id && s[AREA[area].countKey] < start + n) s[AREA[area].countKey] = start + n;
    });
    S.batchOpen = false;
    saveConfig(next, "批量添加完成：新增 " + added + " 个" + AREA[area].label + "点位" +
      (n - added ? "，跳过已存在的 " + (n - added) + " 个" : "") + "。");
  } else if (kind === "master-exec") {
    S.fcOpen = false;
    var fcDetails = $("fcDetails");
    if (fcDetails) fcDetails.removeAttribute("open");
    var fcArea = {1: "coil", 2: "discrete", 3: "holding", 4: "input",
                  5: "coil", 6: "holding", 15: "coil", 16: "holding"}[S.fc] || "holding";
    var fcParsed = parseUnitAddress(fcArea, fd.addr, Number(fd.unitId));
    if (!fcParsed || !Number.isInteger(fcParsed.unitId) ||
        fcParsed.unitId < 0 || fcParsed.unitId > 247 ||
        fcParsed.address < 0 || fcParsed.address > 65535) {
      setNotice("地址看不懂：填协议地址（如 10）加 Unit ID，或填 1!40011 这种 Unit!参考地址。");
      return;
    }
    S.fcUnit = fcParsed.unitId;
    api("/api/master", {conn: connWithUnit(master, fcParsed.unitId), fc: S.fc,
        address: fcParsed.address, value: String(fd.value || "")})
      .then(function (data) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
        renderMasterResult();
        refreshState();
        pollLogs();
      })
      .catch(function (e) {
        S.masterResult = {req: "—", resp: "—", text: e.message, error: true};
        renderMasterResult();
      });
  } else if (kind === "scan-write-holding") {
    var wdec = Number(form.getAttribute("data-decimals") || 0);
    var wv = Math.round(Number(fd.wv) * Math.pow(10, wdec));
    var waddr2 = Number(form.getAttribute("data-addr"));
    if (Number.isInteger(waddr2) && isFinite(wv) && wv >= 0 && wv <= 65535) {
      writeCard("holding", Number(form.getAttribute("data-unit") || 1), waddr2, wv);
    } else {
      setNotice(wdec ? "写入值换算成原始值后要在 0~65535（当前小数点 " + wdec + " 位）。" : "寄存器值要在 0~65535。");
    }
  } else if (kind === "scan-write-coil") {
    writeCard("coil", Number(form.getAttribute("data-unit") || 1),
      Number(form.getAttribute("data-addr")), Number(fd.wv) ? 1 : 0);
  } else if (kind === "master-point-save") {
    var edm2 = S.editor;
    var mArea = edm2.area;
    var parsed = parseUnitAddress(mArea, fd.address, Number(fd.unitId));
    var mName = String(fd.name || "").trim().slice(0, 60);
    var mDec = AREA[mArea].bit ? 0 : Number(fd.decimals);
    var mEngUnit = AREA[mArea].bit ? "" : String(fd.unit || "").trim().slice(0, 16);
    var mInterval = Number(fd.collectIntervalSec);
    function failMp(msg) {
      edm2.error = msg;
      edm2.form = {unitId: fd.unitId, address: fd.address, name: fd.name,
        decimals: fd.decimals, unit: fd.unit, collectIntervalSec: fd.collectIntervalSec};
      renderMasterPointEditor();
    }
    if (!parsed) {
      failMp("地址看不懂：填协议地址（如 10）加 Unit ID，或填 1!" + refAddr(mArea, 10) + " 这种 Unit!参考地址。");
      return;
    }
    var mUnitId = parsed.unitId, mAddr = parsed.address;
    if (!Number.isInteger(mUnitId) || mUnitId < 0 || mUnitId > 247) {
      failMp("Unit ID（站号）要在 0~247。"); return;
    }
    if (!Number.isInteger(mAddr) || mAddr < 0 || mAddr > 65535) {
      failMp("地址要在 0~65535（协议地址，0 起）。"); return;
    }
    if (!Number.isInteger(mDec) || mDec < 0 || mDec > 6) { failMp("小数点位数要在 0~6。"); return; }
    if (!isFinite(mInterval) || !(mInterval === 0 || (mInterval >= 0.1 && mInterval <= 3600))) {
      failMp("采集间隔要么 0（只采集一次）要么 0.1~3600 s（最小 0.1s，如 0.1/1/10）。"); return;
    }
    var existedBefore = !!watchAt(master, mArea, mUnitId, mAddr);
    var editingSame = !edm2.isNew && edm2.unitId === mUnitId && edm2.address === mAddr;
    if (!edm2.isNew && !editingSame && existedBefore) {
      failMp(pointRef(mArea, mUnitId, mAddr) + " 已经有点位了，换个站号/地址，或去编辑那个点位。");
      return;
    }
    var nextMp = clone(S.cfg);
    var savedEntry = null;
    nextMp.masters.forEach(function (m) {
      if (m.id !== master.id) return;
      var entry = null;
      m.watch.forEach(function (x) {
        if (!edm2.isNew && x.area === mArea && (x.unitId || 1) === edm2.unitId &&
            x.address === edm2.address) entry = x;
      });
      if (!entry) {
        m.watch.forEach(function (x) {
          if (x.area === mArea && (x.unitId || 1) === mUnitId && x.address === mAddr) entry = x;
        });
      }
      if (!entry) {
        entry = {id: uid(), area: mArea, unitId: mUnitId, address: mAddr, name: "",
          collectIntervalSec: 0, decimals: 0, unit: ""};
        m.watch.push(entry);
      }
      entry.unitId = mUnitId;
      entry.address = mAddr;
      entry.name = mName;
      entry.decimals = mDec;
      entry.unit = mEngUnit;
      entry.collectIntervalSec = mInterval ? Math.round(mInterval * 1000) / 1000 : 0;
      m.defaultUnitId = mUnitId;  // 下次新增点位默认沿用这个站号
      savedEntry = entry;
      var cards = m.watch.filter(function (x) { return x.area === mArea; })
        .sort(function (a, b) { return (a.unitId || 1) - (b.unitId || 1) || a.address - b.address; });
      var pos = cards.indexOf(entry);
      if (pos >= 0) S.masterPage = Math.floor(pos / 10);
    });
    S.lastUnitId = mUnitId;
    S.scanUnit = mUnitId;
    delete pollOnceDone[savedEntry.id];
    closeEditor();
    var ref = pointRef(mArea, mUnitId, mAddr);
    var saveMsg = edm2.isNew
      ? (existedBefore
          ? AREA[mArea].label + " " + ref + " 已有点位，已修改该点位并保存。"
          : "已新增" + AREA[mArea].label + "点位 " + ref +
            (mName ? "「" + mName + "」" : "") + "并保存。")
      : AREA[mArea].label + " " + ref + " 设置已保存" +
        (mInterval ? "，采集间隔 " + mInterval + " s。"
                   : "，采集间隔 0（只采集一次）。");
    saveConfig(nextMp, saveMsg, true)
      .then(function () {
        if (S.polling && savedEntry) {
          var iv = savedEntry.collectIntervalSec || 0;
          if (iv) pollDueGroups[iv] = Date.now() + iv * 1000;
        }
        renderMaster();
      });
  } else if (kind === "point-save") {
    var ed = S.editor;
    var areaP = ed.area;
    var bit = AREA[areaP].bit;
    var address = Number(fd.address);
    var name = String(fd.name || "").trim();
    var value = Number(fd.value);
    var intervalSec = Number(fd.intervalSec);
    var step = Number(fd.step);
    var min = Number(fd.min), max = Number(fd.max);
    function fail(msg) { ed.error = msg; renderPointEditor(); }
    if (!Number.isInteger(address) || address < 0 || address > 65535) { fail("地址要在 0~65535（协议地址，0 起）。"); return; }
    var dup = null;
    S.cfg.points.forEach(function (p) {
      if (p.slaveId === slave.id && p.area === areaP && p.address === address && (!ed.point || p.id !== ed.point.id)) dup = p;
    });
    if (dup) { fail("地址 " + address + " 已经定义了点位「" + (dup.name || "未命名") + "」，换一个地址或去编辑它。"); return; }
    if (!Number.isInteger(value) || value < 0 || value > (bit ? 1 : 65535)) { fail(bit ? "初始值填 0 或 1。" : "初始值要在 0~65535。"); return; }
    if (ed.kind !== "static" && (!isFinite(intervalSec) || intervalSec < 0.2)) { fail("变化周期至少 0.2 秒。"); return; }
    if (!bit && ed.kind !== "static" && (min < 0 || max > 65535 || min >= max)) { fail("范围要满足 0 ≤ 下限 < 上限 ≤ 65535。"); return; }
    var point = {
      id: ed.point ? ed.point.id : uid(), slaveId: slave.id, area: areaP, address: address,
      name: name, value: value,
      writable: AREA[areaP].writable ? fd.writable === "on" : false,
      decimals: bit ? 0 : Math.max(0, Math.min(6, Math.round(Number(fd.decimals)) || 0)),
      unit: bit ? "" : String(fd.unit || "").trim().slice(0, 16),
      behavior: {
        kind: ed.kind,
        intervalSec: isFinite(intervalSec) && intervalSec > 0 ? intervalSec : 5,
        step: Math.max(1, Math.round(step) || 1),
        min: Math.round(min) || 0,
        max: isFinite(max) ? Math.round(max) : 100
      }
    };
    var nextP = clone(S.cfg);
    var expanded = false;
    nextP.slaves.forEach(function (s) {
      if (s.id === slave.id && s[AREA[areaP].countKey] <= address) {
        s[AREA[areaP].countKey] = address + 1;
        expanded = true;
      }
    });
    var exists = false;
    nextP.points = nextP.points.map(function (p) {
      if (p.id === point.id) { exists = true; return point; }
      return p;
    });
    if (!exists) nextP.points.push(point);
    closeEditor();
    saveConfig(nextP, expanded
      ? "已保存点位，并把" + AREA[areaP].label + "地址范围扩到 " + (address + 1) + "。"
      : "点位已保存。").then(function () { localSet(point.slaveId, point.area, point.address, point.value); });
  } else if (kind === "master-save") {
    var edm = S.editor;
    var mname = String(fd.name || "").trim();
    var host = String(fd.host || "").trim();
    var port = Number(fd.port);
    var pollMs2 = Number(fd.cmdIntervalMs);
    var timeoutSec = Number(fd.timeoutSec);
    function failM(msg) { edm.error = msg; renderMasterEditor(); }
    if (!mname) { failM("给连接起个名字。"); return; }
    if (!host || /\s/.test(host)) { failM("IP / 主机名不能为空，也不能带空格，如 192.168.1.10 或 127.0.0.1。"); return; }
    if (!Number.isInteger(port) || port < 1 || port > 65535) { failM("端口要在 1~65535。"); return; }
    if (!isFinite(pollMs2) || pollMs2 < 0 || pollMs2 > 3600000) { failM("指令发送间隔填 0ms（不等待）或正数 ms，如 100、1000。"); return; }
    if (!isFinite(timeoutSec) || timeoutSec < 0.5 || timeoutSec > 30) { failM("超时要在 0.5~30 秒。"); return; }
    var old = edm.master;
    var newMaster = {
      id: old ? old.id : uid(), name: mname, host: host, port: port,
      defaultUnitId: old ? (old.defaultUnitId || 1) : 1,
      protocol: edm.protocol, timeoutSec: timeoutSec,
      cmdIntervalMs: Math.round(pollMs2), autoConnect: fd.autoConnect === "on",
      scan: old ? old.scan : {coil: {start: 0, count: 24}, discrete: {start: 0, count: 16},
        holding: {start: 0, count: 20}, input: {start: 0, count: 20}},
      watch: old ? old.watch : []
    };
    var nextM = clone(S.cfg);
    var existsM = false;
    nextM.masters = nextM.masters.map(function (m) {
      if (m.id === newMaster.id) { existsM = true; return newMaster; }
      return m;
    });
    if (!existsM) nextM.masters.push(newMaster);
    S.masterId = newMaster.id;
    S.logScope = {kind: "master", id: newMaster.id};
    closeEditor();
    saveConfig(nextM, existsM ? "连接已保存。" : "已添加连接「" + mname + "」。");
  }
});
$("btnAddPoint").addEventListener("click", function () {
  var slave = curSlave();
  if (!slave) return;
  if (S.area === "runtime") { setNotice("运行数据页没有点位，先选线圈/离散输入/保持寄存器/输入寄存器区再新增。"); return; }
  openPointEditor(S.area, firstFree(slave, S.area));
});
$("search").addEventListener("input", function (ev) {
  S.search = ev.target.value;
  renderPoints();
});
$("logFilter").addEventListener("change", function (ev) {
  S.logFilter = ev.target.value;
  renderLogs();
});
$("logFilter").addEventListener("blur", function () {
  // 操作期间跳过的选项条数，失焦后补刷新一次
  renderLogs();
});
$("btnLogDelta").addEventListener("click", function () {
  S.showDelta = !S.showDelta;
  renderLogs();
});
$("btnLogScroll").addEventListener("click", function () {
  S.logScroll = !S.logScroll;
  renderLogs();
});
$("btnLogClear").addEventListener("click", function () {
  api("/api/logs/clear", {}).then(function () {
    S.logs = [];
    S.logSince = 0;
    return pollLogs();
  }).catch(function (e) { setNotice("清空日志失败：" + e.message); });
});
$("btnLogExport").addEventListener("click", function () {
  var url = "/api/logs/export";
  if (S.logScope.kind === "slave") url += "?slave_id=" + encodeURIComponent(S.logScope.id);
  else if (S.logScope.kind === "master") url += "?master_id=" + encodeURIComponent(S.logScope.id);
  downloadUrl(url);
});
function openImportAll() {
  S.editor = {type: "import-all", text: "", error: "", confirm: false, confirmReset: false};
  renderImportAll();
}
function renderImportAll() {
  var ed = S.editor;
  var html = '<p class="desc">恢复：导入备份文件（全部设备整份配置：所有主从站及点位），会替换当前配置。支持备份 YAML（推荐）、旧 JSON，或点位 CSV。单设备文件请用「添加设备 / 编辑设备」导入，点位文件请用点位区「导入点位」，选错会报错。' +
    '配置保存在 <code>' + esc(S.configFile || "modbus_config.yaml") + '</code>，接口文档在 <code>/docs</code>。</p>' +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML / JSON / CSV 文件' +
    '<input type="file" id="importAllFile" accept=".yaml,.yml,.json,.csv,.txt" aria-label="选择要恢复的备份文件" class="hidden"></label></div>' +
    '<textarea id="importAllText" class="import-text" aria-label="粘贴要恢复的备份内容" spellcheck="false" ' +
    'placeholder="slaves:&#10;  - name: 1号从站&#10;    unit_id: 1&#10;    port: 502&#10;    counts: {coil: 24, discrete: 16, holding: 1000, input: 100}">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-all">' +
    (ed.confirm ? "确认恢复（替换当前配置）" : "恢复") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    '<button type="button" class="btn-danger" style="margin-left:auto" data-action="reset-example">' +
    (ed.confirmReset ? "确认恢复示例" : "恢复示例配置") + "</button></div>" +
    '<form id="webPortForm" class="webport-form">' +
    '<label><span class="label">网页端口（重启程序后生效）</span>' +
    '<input name="webPort" type="number" min="1" max="65535" value="' + (S.cfg ? S.cfg.webPort : 8080) +
    '" class="input webport-input"></label>' +
    '<button type="submit" class="btn">保存端口</button></form>';
  $("modalRoot").innerHTML = modalHtml("恢复（导入备份）", html, true);
  var fileInput = $("importAllFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) {
        ed.text = text; ed.confirm = false; ed.error = "";
        renderImportAll();
        setNotice("已读入备份文件「" + file.name + "」，确认无误后点恢复。");
      });
    });
  }
  var textEl = $("importAllText");
  if (textEl) textEl.addEventListener("input", function () {
    ed.text = textEl.value;
    if (ed.confirm) { ed.confirm = false; renderImportAll(); }
  });
  var wpForm = $("webPortForm");
  if (wpForm) wpForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var v = Number(formData(ev.target).webPort);
    if (!Number.isInteger(v) || v < 1 || v > 65535) { setNotice("网页端口要在 1~65535。"); return; }
    var next = clone(S.cfg);
    next.webPort = v;
    closeEditor();
    saveConfig(next, "网页端口已设为 " + v + "，重启程序后生效（当前页面端口不变）。");
  });
}
$("btnExportAll").addEventListener("click", function () {
  downloadUrl("/api/config.yaml");
  setNotice("已备份：全部设备整份配置已导出（文件名 modbus-backup-时间.yaml），恢复时点顶部「恢复」导入。");
});
$("btnImportAll").addEventListener("click", openImportAll);
function applyState(data) {
    // 配置修订号防旧覆盖：SSE 里迟到的旧状态（删除设备前生成的）
    // 不能把刚保存的新配置盖回去，更不能被防抖保存复活已删设备。
    var rev = data.configRev || 0;
    if (!S.cfgDirty && rev >= (S.cfgRev || 0)) {
      S.cfg = data.config;
      S.cfgRev = rev;
    }
    S.values = data.values || {};
    S.times = data.times || {};
    var serverMasterTimes = data.masterTimes || {};
    Object.keys(serverMasterTimes).forEach(function (k) {
      var local = S.masterTimes[k] || {modified: null, read: null};
      var remote = serverMasterTimes[k] || {};
      S.masterTimes[k] = {
        modified: Math.max(local.modified || 0, remote.modified || 0) || null,
        read: Math.max(local.read || 0, remote.read || 0) || null
      };
    });
    S.version = data.version;
    S.webPort = data.webPort;
    S.webEngine = data.webEngine;
    S.configFile = data.configFile;
    S.logFile = data.logFile;
    S.portErrors = data.portErrors || {};
    S.masterConns = data.masterConns || {};
    S.masterValues = data.masterValues || {};
    S.masterAuto = data.masterAuto || {};
    S.slaveConns = data.slaveConns || {};
    S.slaveStats = data.slaveStats || {};
    S.slaveTemplates = data.slaveTemplates || [];
    S.running = data.running;
    if (!S.uiInit) {
      S.uiInit = true;
      S.slaveId = S.cfg.ui.slaveId;
      S.masterId = S.cfg.ui.masterId;
      S.area = S.cfg.ui.area;
      if (S.slaveId) S.logScope = {kind: "slave", id: S.slaveId};
    }
    if (!curSlave() && S.cfg.slaves[0]) S.slaveId = S.cfg.slaves[0].id;
    if (!curMaster() && S.cfg.masters[0]) S.masterId = S.cfg.masters[0].id;
    scheduleRenderAll();  // SSE 推送合并到下一帧，避免逐条全量重渲染
}
function refreshState() {
  return api("/api/state").then(applyState).catch(function (e) {
    $("saveStatus").textContent = "连接程序失败：" + e.message;
  });
}
// 通讯方式：SSE 推送（/api/events）。后端状态变化/新日志主动推过来，
// 前端不再定时轮询刷新整页；操作（保存/扫描/写入等）仍走 REST。
// EventSource 断线会自动重连，重连后后端先推当前状态和最近日志补齐。
function connectEvents() {
  if (!window.EventSource) { refreshState().then(pollLogs); return; }
  var es = new EventSource("/api/events");
  es.addEventListener("state", function (ev) {
    try { applyState(JSON.parse(ev.data)); } catch (e) {}
  });
  es.addEventListener("logs", function (ev) {
    try {
      var data = JSON.parse(ev.data);
      S.logs = (data.entries || []).slice(-1500);
      S.logSince = data.lastId || S.logSince;
      scheduleRenderLogs();
    } catch (e) {}
  });
  es.addEventListener("log", function (ev) {
    try {
      var entry = JSON.parse(ev.data);
      if (entry.id > S.logSince) {
        S.logs = S.logs.concat([entry]).slice(-1500);
        S.logSince = entry.id;
        scheduleRenderLogs();
      }
    } catch (e) {}
  });
}
refreshState().then(function () { pollLogs(); connectEvents(); });
setInterval(pollTick, 100);

