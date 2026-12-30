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
  cfg: null, values: {}, times: {}, masterTimes: {}, masterConns: {}, slaveConns: {}, showConns: false, version: "", webPort: 0, webEngine: "", configFile: "", logFile: "",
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
var pollInFlight = {};
var writeFeedbackTimers = {};
function $(id) { return document.getElementById(id); }
function esc(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function uid() { return Math.random().toString(36).slice(2, 9) + Date.now().toString(36).slice(-4); }
function clone(o) { return JSON.parse(JSON.stringify(o)); }
function isEditingIn(el) {
  // 输入框聚焦/编辑期间不重渲染该区域，避免手机键盘被刷新收起、输入丢失。
  var ae = document.activeElement;
  if (!ae || !el || !el.contains(ae)) return false;
  var tag = (ae.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select";
}
function refAddr(area, addr) { var r = String(AREA[area].ref + addr); while (r.length < 5) r = "0" + r; return r; }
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
function masterPointTimes(master, area, addr) {
  return S.masterTimes[master.id + ":" + area + ":" + addr] || {};
}
function markMasterPointTime(master, area, addr, kind) {
  if (!master) return;
  var k = master.id + ":" + area + ":" + addr;
  var entry = S.masterTimes[k] || {modified: null, read: null};
  entry[kind] = Date.now() / 1000;
  S.masterTimes[k] = entry;
}
function setNotice(msg) {
  S.notice = msg;
  var el = $("notice");
  el.textContent = msg;
  el.className = msg ? "notice" : "notice hidden";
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
  renderAll();
  return api("/api/config", {config: next, quiet: !!quiet}).then(function (data) {
    applyServerConfig(data.config, data.warnings);
    if (msg) setNotice(msg);
    renderAll();
    pollLogs();
  }).catch(function (e) {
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
      " U" + m.unitId + " " + (m.protocol === "rtu" ? "RTU" : "TCP") + "</span></button>";
  });
  html += '<button type="button" class="btn-primary" data-action="add-device">＋ 添加设备</button>';
  $("slaveTabs").innerHTML = html;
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
      '<span class="mono" style="font-size:14px">连接 ' + esc(m.host) + ":" + m.port + " · Unit ID " + m.unitId + "</span>" +
      '<span class="meta">' + protocolLabel(m.protocol) + " · 超时 " + m.timeoutSec + "s · 轮询 " + m.pollIntervalMs + "ms</span>" +
      connBadgeHtml(m) +
      '<span style="margin-left:auto" class="flexwrap">' +
      masterConnToggleHtml(m) +
      '<button type="button" class="btn" data-action="export-device" data-type="master" data-id="' + esc(m.id) + '" title="只导出这台主站设备，含全部四个区的全部点位（与当前选中的区无关）">导出本设备 YAML（含点位）</button>' +
      '<button type="button" class="btn" data-action="edit-master-yaml">编辑设备</button></span></div>' +
      '<div class="area-grid">' + AREAS.map(function (a) {
        var range = m.scan[a];
        var watched = m.watch.filter(function (w) { return w.area === a; }).length;
        return '<button type="button" class="area-btn" aria-pressed="' + (S.area === a) +
          '" data-action="select-area" data-area="' + a + '"><b>' + AREA[a].label + "</b>" +
          "<span>扫 " + range.start + " 起 " + range.count + " 点 · " + AREA[a].readFc + "</span>" +
          "<span>已设置 " + watched + "</span></button>";
      }).join("") + "</div>";
    return;
  }
  var slave = curSlave();
  if (!slave) { $("deviceCard").innerHTML = '<p class="empty">还没有从站。</p>'; return; }
  var html = '<div class="flexwrap" style="gap:8px 16px">' +
    '<span style="font-weight:700"><span class="led' + (S.running && S.pausedSlaves.indexOf(slave.id) < 0 ? " led-on" : "") + '"></span> ' + esc(slave.name) + "</span>" +
    '<span class="mono" style="font-size:14px">Unit ID ' + slave.unitId + " · TCP 端口 " + slave.port + "</span>" +
    '<span class="meta">' + protocolLabel(slave.protocol) + " · 主站连接：电脑的局域网 IP : " + slave.port + "，站号填 " + slave.unitId + "</span>" +
    '<button type="button" class="btn" aria-expanded="' + S.showConns + '" data-action="toggle-conns">在线 ' +
    ((S.slaveConns[slave.id] || []).length) + " 个连接 " + (S.showConns ? "▾" : "▸") + "</button>" +
    '<span style="margin-left:auto" class="flexwrap">' +
    '<button type="button" class="' + (S.pausedSlaves.indexOf(slave.id) >= 0 ? "btn-primary" : "btn") +
    '" data-action="pause-slave">' + (S.pausedSlaves.indexOf(slave.id) >= 0 ? "▶ 继续模拟" : "⏸ 暂停模拟") + "</button>" +
    '<button type="button" class="btn" data-action="reset-values">重置数值</button>' +
    '<button type="button" class="btn" data-action="export-device" data-type="slave" data-id="' + esc(slave.id) + '" title="只导出这台从站设备，含全部四个区的全部点位（与当前选中的区无关）">导出本设备 YAML（含点位）</button>' +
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
    var defined = S.cfg.points.filter(function (p) { return p.slaveId === slave.id && p.area === a; }).length;
    html += '<button type="button" class="area-btn" aria-pressed="' + (S.area === a) +
      '" data-action="select-area" data-area="' + a + '"><b>' + AREA[a].label + "</b>" +
      "<span>" + areaCount(slave, a) + " 点 · " + AREA[a].readFc + "</span>" +
      "<span>已定义 " + defined + "</span></button>";
  });
  html += "</div>";
  $("deviceCard").innerHTML = html;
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
  var slaveName = p && p.name ? p.name : "点位 " + addr;
  var html = '<div class="point-card' + (p ? "" : " undef") + '">' +
    '<div class="pc-head">' + (bit ? '<span class="led' + (v ? " led-on" : "") + '"></span>' : "") +
    '<span class="pc-title" title="' + esc(slaveName) + '">' +
    esc((showArea ? AREA[area].label + " · " : "") + slaveName) +
    '（' + refAddr(area, addr) + "）</span>" +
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
    html += '<div class="pc-value"><span class="bigval">' + v + '</span>' +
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
  if (isEditingIn($("pointsBody")) || isEditingIn($("batchArea"))) return;
  var slave = curSlave();
  if (!slave) return;
  var area = S.area;
  var count = areaCount(slave, area);
  $("pointsTitle").innerHTML = AREA[area].label +
    ' <span class="mono meta" style="font-size:14px;font-weight:400">地址 0~' + Math.max(0, count - 1) +
    "（" + refAddr(area, 0) + " 起）</span>";
  $("pointsHint").textContent = (AREA[area].bit
    ? "点卡片按钮切换 ON/OFF（本地模拟改值）；带「只读」的点位，主站用 FC05/15 写会被拒绝。"
    : "数值会按行为自动变化；卡片里可直接改值。带「只读」的寄存器，主站用 FC06/16 写会被拒绝。") +
    "读取时间显示在状态后面（最后被主站读到），卡片下方是修改时间（值变化/被写入）。";
  var q = S.search.trim();
  var html = "";
  if (q) {
    var results = S.cfg.points.filter(function (p) {
      return p.slaveId === slave.id && (p.name.indexOf(q) >= 0 || String(p.address) === q);
    }).sort(function (a, b) { return a.area.localeCompare(b.area) || a.address - b.address; });
    if (!results.length) html = '<p class="empty">没找到匹配的已定义点位。</p>';
    else {
      html += '<div class="point-grid">';
      results.forEach(function (p) { html += pointCardHtml(p, true); });
      html += "</div>";
    }
    $("pointsBody").innerHTML = html;
    renderBatch();
    return;
  }
  var pageSize = 10;
  if (S.rangeStart >= count && count > 0) S.rangeStart = 0;
  var addrs = [];
  for (var i = 0; i < pageSize; i++) if (S.rangeStart + i < count) addrs.push(S.rangeStart + i);
  if (count === 0) {
    html += '<p class="empty">这个区数量是 0，在「编辑设备」里改四区数量，或新增点位时会自动扩。</p>';
  } else {
    html += '<div class="point-grid">';
    addrs.forEach(function (addr) { html += slavePointCardHtml(slave, area, addr, false); });
    html += "</div>";
    if (count > pageSize) html += pagerHtml(count, pageSize, "slave");
  }
  $("pointsBody").innerHTML = html;
  renderBatch();
}
function renderBatch() {
  var area = S.area;
  if (!S.batchOpen) {
    $("batchArea").innerHTML = '<button type="button" class="btn" style="margin-top:16px" data-action="batch-open">批量添加点位（如一次建 24 个线圈）</button>';
    return;
  }
  $("batchArea").innerHTML = '<form data-form="batch-add" class="batch-box">' +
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
    '<button type="button" class="btn" data-action="batch-close">取消</button></div></form>';
}

function watchAt(master, area, addr) {
  for (var i = 0; i < master.watch.length; i++) {
    if (master.watch[i].area === area && master.watch[i].address === addr) return master.watch[i];
  }
  return null;
}
// 导出点位数和卡片一致：主站=扫描范围内每个地址+范围外已设置点位，
// 从站=四区数量范围内每个地址+范围外已定义点位（不是只数已设置/已定义的）
function masterAreaPointCount(master, area) {
  var range = master.scan[area];
  var outside = master.watch.filter(function (w) {
    return w.area === area && (w.address < range.start || w.address >= range.start + range.count);
  }).length;
  return range.count + outside;
}
function slaveAreaPointCount(slave, area) {
  var count = areaCount(slave, area);
  var outside = S.cfg.points.filter(function (pt) {
    return pt.slaveId === slave.id && pt.area === area && pt.address >= count;
  }).length;
  return count + outside;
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
function masterPointValue(master, area, addr) {
  var pv = S.pointValues[area + ":" + addr];
  if (pv) return pv;
  var res = S.scanResults[area];
  if (res && !res.error && addr >= res.start && addr < res.start + res.values.length) {
    return {value: res.values[addr - res.start]};
  }
  var w = watchAt(master, area, addr);
  var wv = w ? S.watchValues[w.id] : null;
  if (wv && !wv.error) return {value: wv.value};
  if (wv && wv.error) return {error: wv.error};
  if (res && res.error && addr >= res.start && addr < res.start + master.scan[area].count) return {error: res.error};
  return null;
}
function writeFeedbackKey(master, area, addr) { return master.id + ":" + area + ":" + addr; }
function pollCountdownText(master, area, addr) {
  var w = watchAt(master, area, addr);
  var interval = effectiveInterval(master, w);
  if (!interval) return "不轮询";
  var intervalText = interval >= 1000
    ? (Math.round(interval / 100) / 10) + "s" : interval + "ms";
  if (!S.polling) return "未开始轮询 · 间隔 " + intervalText;
  var due = pollDueGroups[interval];
  if (due === undefined) return "未开始轮询 · 间隔 " + intervalText;
  var diff = due - Date.now();
  if (diff <= 0) return "即将轮询";
  if (diff < 1000) return (Math.ceil(diff / 100) / 10) + "s 后轮询";
  return Math.ceil(diff / 1000) + "s 后轮询";
}
function updatePollCountdowns() {
  if (S.deviceKind !== "master") return;
  var master = curMaster();
  if (!master) return;
  document.querySelectorAll("[data-poll-countdown]").forEach(function (el) {
    var text = pollCountdownText(master, el.getAttribute("data-area"),
      Number(el.getAttribute("data-addr")));
    if (el.textContent !== text) el.textContent = text;
  });
}
function masterPointCardHtml(master, area, addr, outside) {
  var w = watchAt(master, area, addr);
  var local = localPointForMaster(master, area, addr);
  var name = w && w.name ? w.name : (local && local.name ? local.name : "点位 " + addr);
  var got = masterPointValue(master, area, addr);
  var bit = AREA[area].bit;
  var fb = S.writeFeedback[writeFeedbackKey(master, area, addr)];
  var pending = !!(fb && fb.state === "pending");
  var html = '<div class="point-card master-point-card" data-master-point="' + area + ":" + addr +
    '" data-outside="' + (outside ? "1" : "") + '">' +
    '<div class="pc-head">' + (bit ? '<span class="led' + (got && !got.error && got.value ? " led-on" : "") + '"></span>' : "") +
    '<span class="pc-title" title="' + esc(name) + '">' + esc(name) + "（" + refAddr(area, addr) + "）</span>" +
    (outside ? '<span class="badge-beh">范围外</span>' : "") +
    '<button type="button" class="pc-edit" data-action="edit-master-point" data-area="' + area +
    '" data-addr="' + addr + '" aria-label="编辑' + AREA[area].label + " " + addr + ' 的全部设置">编辑</button></div>';
  if (bit) {
    html += '<div class="pc-value"><span class="led' + (got && !got.error && got.value ? " led-on" : "") + '"></span>' +
      '<span class="mono" style="font-weight:700;font-size:18px">' +
      (got ? (got.error ? "—" : got.value ? "ON" : "OFF") : "未读") + "</span>" +
      readTimeHtml(masterPointTimes(master, area, addr)) + "</div>";
    if (AREA[area].writable) {
      var curBit = got && !got.error && got.value ? 1 : 0;
      html += '<form data-form="scan-write-coil" data-addr="' + addr + '" class="pc-controls">' +
        '<select name="wv" aria-label="写入线圈 ' + addr + ' 的值" class="small-input" style="width:88px;padding:6px 8px" ' +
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
      (w && w.unit ? '<span class="meta">' + esc(w.unit) + "</span>" : "") +
      (got && !got.error && dec ? '<span class="mono meta" style="font-size:12px">原始 ' + got.value + "</span>" : "") +
      (hex ? '<span class="mono meta" style="font-size:12px">0x' + hex + "</span>" : "") +
      readTimeHtml(masterPointTimes(master, area, addr)) + "</div>";
    if (AREA[area].writable) {
      html += '<form data-form="scan-write-holding" data-addr="' + addr + '" data-decimals="' + dec + '" class="pc-controls">' +
        '<input name="wv" type="number" step="' + (dec ? Math.pow(10, -dec) : 1) + '" value="' +
        (got && !got.error ? fmtScaled(got.value, w) : 0) +
        '" aria-label="写入保持寄存器 ' + addr + ' 的值' + (dec ? "（按小数点 " + dec + " 位换算）" : "") +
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
      esc(writeFeedbackKey(master, area, addr)) + '" role="status">' + esc(fb.text) + "</p>";
  } else if (got && got.error) {
    html += '<p class="error-text">读取异常：' + esc(got.error) + "</p>";
  }
  html += '<div class="pc-poll"><span data-poll-countdown data-area="' + area + '" data-addr="' + addr + '">' +
    esc(pollCountdownText(master, area, addr)) + "</span>" +
    '<button type="button" class="btn pc-read" data-action="point-read" data-area="' + area +
    '" data-addr="' + addr + '">读一次</button></div>' +
    pointTimesHtml(masterPointTimes(master, area, addr)) + "</div>";
  return html;
}
function refreshMasterPointCard(area, addr) {
  var master = curMaster();
  if (!master || S.deviceKind !== "master") return;
  var el = document.querySelector('[data-master-point="' + area + ":" + addr + '"]');
  if (el) {
    el.outerHTML = masterPointCardHtml(master, area, addr, el.getAttribute("data-outside") === "1");
  } else {
    renderMaster();
  }
}
function setWriteFeedback(master, area, addr, fb) {
  var key = writeFeedbackKey(master, area, addr);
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
  var area = S.area;
  var exportBtn = $("btnExportMasterPoints");
  if (exportBtn) {
    exportBtn.title = "只导出主站「" + master.name + "」" + AREA[area].label + "区的全部 " +
      masterAreaPointCount(master, area) + " 个点位";
  }
  var range = master.scan[area];
  var res = S.scanResults[area];
  var html = '<div class="flexwrap" style="align-items:flex-end">' +
    '<label><span class="label">开始轮询间隔 ms（0=只按点位）</span>' +
    '<input type="number" min="0" max="3600000" step="100" value="' + master.pollIntervalMs +
    '" aria-label="开始轮询间隔毫秒" class="small-input" style="width:112px" data-setting="poll-interval"></label>' +
    '<button type="button" class="' + (S.polling ? "btn" : "btn-primary") + '" aria-pressed="' + S.polling +
    '" data-action="toggle-polling">' + (S.polling ? "⏸ 停止轮询" : "▶ 开始轮询") + "</button>" +
    connBadgeHtml(master) + "</div>" +
    '<div class="scan-area"><div class="flexwrap" style="align-items:flex-end">' +
    '<span style="font-weight:700;padding-bottom:8px">' + AREA[area].label +
    ' <span class="mono meta" style="font-size:12px;font-weight:400">' + AREA[area].readFc + " · " + refAddr(area, 0) + " 起</span></span>" +
    '<label><span class="label">起始地址</span><input type="number" min="0" max="65535" value="' + range.start +
    '" aria-label="' + AREA[area].label + '扫描起始地址" class="small-input" data-setting="scan-start" data-area="' + area + '"></label>' +
    '<label><span class="label">扫描数量</span><input type="number" min="1" max="' + (AREA[area].bit ? 2000 : 125) +
    '" value="' + range.count + '" aria-label="' + AREA[area].label + '扫描数量" class="small-input" data-setting="scan-count" data-area="' + area + '"></label>' +
    '<button type="button" class="btn-primary" data-action="scan-area" data-area="' + area + '">扫描' + AREA[area].label + "</button>" +
    (res && !res.error
      ? '<span class="meta" style="font-size:12px;padding-bottom:8px">' + esc(res.atText || "") + " 读到 " + res.values.length + " 点</span>"
      : "") +
    '</div><p class="desc">' + (AREA[area].writable
      ? "卡片显示名称（参考地址）、值和单位；点「编辑」设置该点位的名称/小数点/单位/轮询间隔。输入框点「修改」后等设备回复，回复正常才改变状态，异常会在卡片内提示。读取时间在状态后面，卡片下方是下一次轮询倒计时和修改时间。"
      : "只读区：卡片显示名称（参考地址）和值；点「编辑」设置名称/小数点/单位/轮询间隔。读取时间在状态后面，卡片下方是下一次轮询倒计时和修改时间。") + "</p>";
  if (res && res.error) html += '<p class="error-text" style="margin-top:8px">' + esc(res.error) + "</p>";
  var cardAddrs = [];
  for (var i = 0; i < range.count; i++) cardAddrs.push({addr: range.start + i, outside: false});
  master.watch.forEach(function (w) {
    if (w.area === area && (w.address < range.start || w.address >= range.start + range.count)) {
      cardAddrs.push({addr: w.address, outside: true});
    }
  });
  var mPageSize = 10;
  var mPages = Math.max(1, Math.ceil(cardAddrs.length / mPageSize));
  if (S.masterPage >= mPages) S.masterPage = mPages - 1;
  if (S.masterPage < 0) S.masterPage = 0;
  html += '<div class="point-grid">';
  cardAddrs.slice(S.masterPage * mPageSize, S.masterPage * mPageSize + mPageSize)
    .forEach(function (c) { html += masterPointCardHtml(master, area, c.addr, c.outside); });
  html += "</div>" + (cardAddrs.length > mPageSize ? pagerHtml(cardAddrs.length, mPageSize, "master") : "") +
    "</div>";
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
    '<label><span class="label">起始地址（0 起）</span><input name="addr" id="masterAddr" type="number" min="0" max="65535" value="' + esc(S.masterAddr) + '" class="input"></label>' +
    '<label class="span2"><span class="label">' + valueLabel + '</span><input name="value" id="masterValue" type="text" value="' + esc(S.masterValue) + '" class="input"></label>' +
    '<div style="display:flex;align-items:flex-end"><button type="submit" class="btn-primary" style="width:100%">发送</button></div></form></details>';
  $("masterBody").innerHTML = html;
  renderMasterResult();
}
function localPointForMaster(master, area, addr) {
  if (["127.0.0.1", "localhost", "::1"].indexOf(String(master.host).toLowerCase()) < 0) return null;
  var slave = null;
  S.cfg.slaves.forEach(function (s) {
    if (s.port === master.port && s.unitId === master.unitId) slave = s;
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
  var key = "scan:" + area;
  if (pollInFlight[key]) return Promise.resolve();
  pollInFlight[key] = true;
  var range = master.scan[area];
  return api("/api/master/scan", {conn: master, area: area, start: range.start, count: range.count, poll: !!fromPoll})
    .then(function (data) {
      S.scanResults[area] = {
        start: range.start, values: data.values || [],
        error: data.error ? data.text : "", atText: nowText()
      };
      if (!data.error) {
        (data.values || []).forEach(function (v, i) {
          markMasterPointTime(master, area, range.start + i, "read");
          S.pointValues[area + ":" + (range.start + i)] = {value: v};
        });
      }
      if (!fromPoll) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      }
    })
    .catch(function (e) {
      S.scanResults[area] = {start: range.start, values: [], error: e.message, atText: nowText()};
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
  var key = "watch:" + w.id;
  if (pollInFlight[key]) return Promise.resolve();
  pollInFlight[key] = true;
  return api("/api/master/scan", {conn: master, area: w.area, start: w.address, count: 1, poll: !!fromPoll})
    .then(function (data) {
      S.watchValues[w.id] = data.error
        ? {error: data.text || "读取失败"}
        : {value: data.values && data.values.length ? data.values[0] : 0};
      // 单独读取结果按 区域:地址 存，卡片直接取（不依赖点位设置/扫描范围）
      S.pointValues[w.area + ":" + w.address] = S.watchValues[w.id];
      if (!data.error) {
        markMasterPointTime(master, w.area, w.address, "read");
        var res = S.scanResults[w.area];
        if (res && !res.error && w.address >= res.start && w.address < res.start + res.values.length) {
          res.values[w.address - res.start] = S.watchValues[w.id].value;
        }
        var realWatch = watchAt(master, w.area, w.address);
        if (realWatch) S.watchValues[realWatch.id] = S.watchValues[w.id];
      }
      if (!fromPoll) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      }
    })
    .catch(function (e) {
      S.watchValues[w.id] = {error: e.message};
      S.pointValues[w.area + ":" + w.address] = S.watchValues[w.id];
    })
    .then(function () {
      pollInFlight[key] = false;
      renderMaster();
      if (!fromPoll) pollLogs();
    });
}
function writeCard(area, address, value) {
  var master = curMaster();
  if (!master) return Promise.resolve();
  var key = writeFeedbackKey(master, area, address);
  var existing = S.writeFeedback[key];
  if (existing && existing.state === "pending") return Promise.resolve();
  // 先只提示「写入中」，不改卡片上的值；等设备回复正常才改变状态
  setWriteFeedback(master, area, address, {state: "pending", text: "写入中…等待设备回复"});
  refreshMasterPointCard(area, address);
  return api("/api/master/write", {conn: master, area: area, address: address, value: value})
    .then(function (data) {
      S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      if (!data.error) {
        markMasterPointTime(master, area, address, "modified");
        var newVal = area === "coil" ? (value ? 1 : 0) : value;
        S.pointValues[area + ":" + address] = {value: newVal};
        var res = S.scanResults[area];
        if (res && !res.error && address >= res.start && address < res.start + res.values.length) {
          res.values[address - res.start] = newVal;
        }
        master.watch.forEach(function (w) {
          if (w.area === area && w.address === address) S.watchValues[w.id] = {value: newVal};
        });
        setWriteFeedback(master, area, address, {state: "ok", text: "写入成功，设备已回复确认"});
      } else {
        // 回复异常/超时：值保持原样，卡片内提示写入异常
        setWriteFeedback(master, area, address,
          {state: "error", text: "写入异常：" + (data.text || "设备回复异常")});
      }
      refreshMasterPointCard(area, address);
      renderMasterResult();
      refreshState();
      pollLogs();
    })
    .catch(function (e) {
      setWriteFeedback(master, area, address, {state: "error", text: "写入异常：" + e.message});
      refreshMasterPointCard(area, address);
      pollLogs();
    });
}
function effectiveInterval(master, w) {
  // 点位自己设了间隔按自己的；没设（0/无设置）按开始轮询间隔；
  // 两者都为 0 则不轮询。没有监视开关，轮询与否只看时间规则。
  if (w && w.pollIntervalMs) return w.pollIntervalMs;
  return master.pollIntervalMs || 0;
}
function pollUniverse(master) {
  // 参与轮询的点位：四区扫描范围内的点位 + 范围外有点位设置的点位
  var points = [];
  var seen = {};
  AREAS.forEach(function (area) {
    var range = master.scan[area];
    for (var i = 0; i < range.count; i++) {
      var addr = range.start + i;
      var w = watchAt(master, area, addr);
      points.push(w || {id: "pt:" + area + ":" + addr, area: area, address: addr,
                        pollIntervalMs: 0});
      seen[area + ":" + addr] = true;
    }
  });
  master.watch.forEach(function (w) {
    if (!seen[w.area + ":" + w.address]) points.push(w);
  });
  return points;
}
function pollGroups(master) {
  // 按实际间隔分组：同间隔同区的点位合并成一次请求读多个点位；
  // 不同间隔各按各的节奏；实际间隔为 0 的点位不轮询。
  var groups = {};
  pollUniverse(master).forEach(function (w) {
    var interval = effectiveInterval(master, w);
    if (!interval) return;
    if (!groups[interval]) groups[interval] = [];
    groups[interval].push(w);
  });
  return groups;
}
function readWatchGroup(master, points) {
  // 同间隔的一组点位：按区域合并，一区一次请求读多个点位
  var byArea = {};
  points.forEach(function (w) {
    if (!byArea[w.area]) byArea[w.area] = [];
    byArea[w.area].push(w);
  });
  Object.keys(byArea).forEach(function (area) {
    var pts = byArea[area];
    var key = "group:" + area + ":" + pts.map(function (w) { return w.address; }).join(",");
    if (pollInFlight[key]) return;
    pollInFlight[key] = true;
    api("/api/master/read-points", {conn: master, area: area,
      addresses: pts.map(function (w) { return w.address; }), poll: true})
      .then(function (data) {
        pts.forEach(function (w) {
          var v = data.values ? data.values[String(w.address)] : undefined;
          if (v === undefined) {
            S.watchValues[w.id] = {error: data.text || "读取失败"};
          } else {
            S.watchValues[w.id] = {value: v};
            markMasterPointTime(master, area, w.address, "read");
            var res = S.scanResults[area];
            if (res && !res.error && w.address >= res.start &&
                w.address < res.start + res.values.length) {
              res.values[w.address - res.start] = v;
            }
          }
          S.pointValues[area + ":" + w.address] = S.watchValues[w.id];
        });
      })
      .catch(function (e) {
        pts.forEach(function (w) {
          S.watchValues[w.id] = {error: e.message};
          S.pointValues[area + ":" + w.address] = S.watchValues[w.id];
        });
      })
      .then(function () {
        pollInFlight[key] = false;
        renderMaster();
      });
  });
}
function pollTick() {
  // 只更新倒计时文字，不重渲染卡片，不打断输入
  updatePollCountdowns();
  if (!S.polling) return;
  var master = curMaster();
  if (!master) return;
  var now = Date.now();
  var groups = pollGroups(master);
  Object.keys(groups).forEach(function (intervalKey) {
    var interval = Number(intervalKey);
    var due = pollDueGroups[interval];
    if (due === undefined) {
      // 轮询中途新加/改间隔的组：从现在起按新间隔排下一次
      pollDueGroups[interval] = now + interval;
      return;
    }
    if (now >= due) {
      pollDueGroups[interval] = now + interval;
      readWatchGroup(master, groups[interval]);
    }
  });
  // 清掉已不存在的间隔组，避免倒计时读到旧组
  Object.keys(pollDueGroups).forEach(function (k) {
    if (!groups[k]) delete pollDueGroups[k];
  });
}
function togglePolling() {
  var master = curMaster();
  if (!master) return;
  if (S.polling) {
    S.polling = false;
    pollDueGroups = {};
    setNotice("主站轮询已停止。");
    renderMaster();
    return;
  }
  var groups = pollGroups(master);
  var total = Object.keys(groups).reduce(function (n, k) { return n + groups[k].length; }, 0);
  if (!total) {
    setNotice("没有要轮询的点位：开始轮询间隔是 0，点位也没设间隔。给点位设间隔，或把开始轮询间隔填大于 0。");
    return;
  }
  var now = Date.now();
  pollDueGroups = {};
  Object.keys(groups).forEach(function (intervalKey) {
    var interval = Number(intervalKey);
    pollDueGroups[interval] = now + interval;
    readWatchGroup(master, groups[interval]);  // 开始先立即读一次
  });
  S.polling = true;
  setNotice("主站轮询已开始：共 " + total + " 个点位，按实际间隔分组（" +
    Object.keys(groups).map(function (k) { return k + "ms×" + groups[k].length + "点"; }).join("、") +
    "），同间隔同区合并一次请求读多个点位；点位没设间隔按开始间隔 " + master.pollIntervalMs + " ms。");
  renderMaster();
}
function formatDelta(ms) {
  if (ms < 1000) return "+" + ms + "ms";
  if (ms < 60000) return "+" + (ms / 1000).toFixed(2) + "s";
  return "+" + (ms / 1000).toFixed(1) + "s";
}
function scopedLogs() {
  return S.logs.filter(function (e) {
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
  $("logScope").innerHTML = '<button type="button" class="btn" aria-pressed="' + all +
    '" data-action="log-scope-toggle">' + (all ? "只看当前设备" : "看全部日志") + "</button>";
}
function renderLogs() {
  if (!S.cfg) return;
  renderLogScope();
  var list = scopedLogs().filter(function (e) {
    return S.logFilter === "all" || e.types.indexOf(S.logFilter) >= 0;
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
  $("btnLogDelta").textContent = S.showDelta ? "隐藏时间差 Δ" : "显示时间差 Δ";
  $("btnLogScroll").textContent = S.logScroll ? "暂停滚动" : "继续滚动";
  var box = $("logBox");
  if (!list.length) {
    box.innerHTML = '<p class="log-dim">' + esc(scopeLabel) +
      "暂无记录。在主站调试里扫描/发送一次，或改一个点位，这里就会记录；切到「全部」能看到系统和配置日志。</p>";
    return;
  }
  box.innerHTML = list.map(function (e, i) {
    var t = e.types[0] || "system";
    var cls = t === "error" ? "log-err" : t === "write" ? "log-write" : (t === "conn" || t === "config") ? "log-conn" : "log-dim";
    var delta = S.showDelta
      ? ' <span class="log-delta">Δ' + (i === 0 ? "—" : formatDelta(e.ts - list[i - 1].ts)) + "</span>"
      : "";
    return '<p><span class="log-dim">' + esc(e.time) + "</span>" + delta +
      ' <span class="' + cls + '">[' + (LOG_LABEL[t] || t) + "]</span> " + esc(e.msg) +
      (e.hex ? ' <span class="log-dim">' + esc(e.hex) + "</span>" : "") + "</p>";
  }).join("");
  if (S.logScroll) box.scrollTop = box.scrollHeight;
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
    }).join("") + "</select></label></div>";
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
function openMasterPointEditor(area, addr, isNew) {
  S.editor = {type: "master-point", area: area, address: addr, isNew: !!isNew,
    form: null, error: "", confirmClear: false};
  renderMasterPointEditor();
}
function openAddMasterPoint() {
  var master = curMaster();
  if (!master) { setNotice("还没有主站设备，点「添加设备」选主站添加。"); return; }
  var area = S.area, range = master.scan[area], addr = range.start;
  // 默认填扫描范围内第一个还没有点位设置的地址
  for (var i = 0; i < range.count; i++) {
    if (!watchAt(master, area, range.start + i)) { addr = range.start + i; break; }
  }
  openMasterPointEditor(area, addr, true);
}
function renderMasterPointEditor() {
  var ed = S.editor;
  var master = curMaster();
  var area = ed.area, addr = ed.address;
  var w = ed.isNew ? null : watchAt(master, area, addr);
  var local = localPointForMaster(master, area, addr);
  var bit = AREA[area].bit;
  var f = ed.form || {};  // 校验失败重渲染时保留刚填的值
  function val(key, fallback) { return f[key] !== undefined ? f[key] : fallback; }
  var html = '<form data-form="master-point-save" class="modal-form">' +
    '<p class="desc" style="margin:0">' + AREA[area].label + "区" +
    (ed.isNew ? " · 新增点位设置（地址已有设置时，保存即修改那个点位）"
              : " · 地址 " + addr + "（参考地址 " + refAddr(area, addr) + "）") +
    (AREA[area].writable ? "" : " · 只读区") + "</p>" +
    '<div class="modal-grid">';
  if (ed.isNew) {
    html += '<label><span class="label">地址（0 起，' + refAddr(area, 0) + ' 对应 0）</span>' +
      '<input name="address" type="number" min="0" max="65535" value="' +
      esc(val("address", addr)) + '" class="input"></label>';
  }
  html += '<label' + (ed.isNew ? "" : ' class="span2"') + '><span class="label">名称</span>' +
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
  html += '<label><span class="label">轮询间隔 ms（0=按开始轮询间隔 ' + master.pollIntervalMs + '，都为 0 不轮询）</span>' +
    '<input name="pollIntervalMs" type="number" min="0" max="3600000" step="100" value="' +
    esc(val("pollIntervalMs", w ? w.pollIntervalMs : 0)) + '" class="input"></label>' +
    '</div>' +
    (bit ? "" : '<p class="desc">显示值 = 原始值 / 10^小数点（如原始 250、小数点 1 显示 25.0），写入时按显示值反算回原始整数。</p>') +
    (ed.error ? '<p class="error-text">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap"><button type="submit" class="btn-primary">' +
    (ed.isNew ? "保存点位" : "保存设置") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (w ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="clear-master-point">' +
      (ed.confirmClear ? "确认清除设定" : "清除设定") + "</button>" : "") +
    "</div></form>";
  var titleName = w && w.name ? w.name : (local && local.name ? local.name : "点位 " + addr);
  $("modalRoot").innerHTML = modalHtml(ed.isNew
    ? "新增" + AREA[area].label + "点位 · " + master.name
    : "编辑点位 · " + titleName + "（" + refAddr(area, addr) + "）", html);
}
function deviceFormDefaults(deviceType, device) {
  if (device) return clone(device);
  if (deviceType === "master") {
    return {name: "新主站", host: "127.0.0.1",
      port: S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502,
      unitId: S.cfg.slaves[0] ? S.cfg.slaves[0].unitId : 1,
      protocol: "tcp", timeoutSec: 3};
  }
  var nextUnit = Math.min(247, Math.max.apply(null, S.cfg.slaves.map(function (x) { return x.unitId; }).concat([0])) + 1);
  return {name: "新从站", unitId: nextUnit,
    port: S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502, protocol: "tcp",
    coilCount: 24, discreteCount: 16, holdingCount: 1000, inputCount: 100};
}
function openDeviceEditor(deviceType, device) {
  S.editor = {type: "device", deviceType: deviceType, device: device, mode: "form",
    form: deviceFormDefaults(deviceType, device),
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
      num("unitId", "Unit ID（站号 0~247）", f.unitId, 0, 247) +
      num("timeoutSec", "超时（秒）", f.timeoutSec, 0.5, 30, 0.5);
  } else {
    html += num("unitId", "Unit ID（站号 1~247）", f.unitId, 1, 247) +
      num("port", "监听端口", f.port, 1, 65535) +
      num("coilCount", "线圈数量", f.coilCount, 0, 65536) +
      num("discreteCount", "离散输入数量", f.discreteCount, 0, 65536) +
      num("holdingCount", "保持寄存器数量", f.holdingCount, 0, 65536) +
      num("inputCount", "输入寄存器数量", f.inputCount, 0, 65536);
  }
  html += '<label class="span2"><span class="label">协议</span><select name="protocol" class="input" aria-label="协议">' +
    '<option value="tcp"' + (f.protocol === "tcp" ? " selected" : "") + ">标准 Modbus TCP</option>" +
    '<option value="rtu"' + (f.protocol === "rtu" ? " selected" : "") + ">TCP 转 RTU（RTU over TCP，带 CRC）</option>" +
    (isMaster ? "" : '<option value="both"' + (f.protocol === "both" ? " selected" : "") +
      ">同时支持 TCP 和 RTU（同一端口自动识别）</option>") +
    "</select></label></div></form>" +
    '<p class="desc">' + (isMaster
      ? "保存后选中这台主站，下方就会出现主站调试（扫描/轮询/写入）。扫描范围和点位设置在调试区里改。"
      : "保存后在点位区定义点位和模拟数据；需要带点位一起导入时用上面的 YAML 方式。") + "</p>";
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
    '" aria-pressed="' + (ed.mode === "yaml") + '" data-action="device-mode" data-mode="yaml">YAML 导入 / 编辑</button></div>';
  if (ed.mode === "form") {
    html += deviceFormHtml(ed);
  } else {
    html += '<p class="desc">直接改 YAML、粘贴导出的设备 YAML，或导入 .yaml 文件。' +
      (isMaster ? "host/port/unit_id 是要连接的从站地址，scan 是四区扫描范围，watch 是四区全部点位。"
                : "counts 是四区点位数量，points 是四区全部点位。") +
      (device ? "保存时点位以这里的 YAML 为准：文件里没有的区/点位会被删除。" : "") + "</p>" +
      '<div class="flexwrap" style="margin-top:8px">' +
      '<label class="btn" style="cursor:pointer">导入 YAML 文件' +
      '<input type="file" id="deviceYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的设备 YAML 文件" class="hidden"></label>' +
      '<button type="button" class="btn" data-action="export-device-yaml-text">导出本设备 YAML（含点位）</button></div>' +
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
    (device && (isMaster || S.cfg.slaves.length > 1)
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
  if (!Number.isInteger(unitId) || unitId < (isMaster ? 0 : 1) || unitId > 247) {
    fail("Unit ID（站号）要在 " + (isMaster ? "0" : "1") + "~247。"); return;
  }
  var next = clone(S.cfg);
  var deviceId;
  if (isMaster) {
    var host = String(f.host || "").trim();
    var timeoutSec = Number(f.timeoutSec);
    if (!host || /\s/.test(host)) { fail("IP / 主机名不能为空，也不能带空格，如 192.168.1.10。"); return; }
    if (!isFinite(timeoutSec) || timeoutSec < 0.5 || timeoutSec > 30) { fail("超时要在 0.5~30 秒。"); return; }
    var oldM = ed.device;
    deviceId = oldM ? oldM.id : uid();
    var master = {id: deviceId, name: name, host: host, port: port, unitId: unitId,
      protocol: f.protocol === "rtu" ? "rtu" : "tcp", timeoutSec: timeoutSec,
      pollIntervalMs: oldM ? oldM.pollIntervalMs : 0,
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
    '<label><span class="label">Unit ID（站号 0~247）</span><input name="unitId" type="number" min="0" max="247" value="' + (m ? m.unitId : 1) + '" class="input"></label>' +
    '<label><span class="label">超时（秒）</span><input name="timeoutSec" type="number" min="0.5" max="30" step="0.5" value="' + (m ? m.timeoutSec : 3) + '" class="input"></label>' +
    '<label class="span2"><span class="label">协议</span><select id="masterProtocol" class="input" aria-label="协议">' +
    '<option value="tcp"' + (ed.protocol === "tcp" ? " selected" : "") + ">标准 Modbus TCP（MBAP 头）</option>" +
    '<option value="rtu"' + (ed.protocol === "rtu" ? " selected" : "") + ">TCP 转 RTU（RTU over TCP，带 CRC）</option>" +
    "</select></label></div>" +
    '<p class="desc">扫描范围、轮询间隔和点位设置在主站卡片下的调试区改，会随连接一起保存；这里改连接参数不会清掉它们。</p>' +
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
  var html = '<p class="desc">把点位 YAML 导入当前主站设备「' + esc(master.name) +
    "」。粘贴「导出本区点位 YAML」导出的内容，或选择 .yaml 文件；" +
    "这个区的点位以导入文件为准：先删除现有本区点位再导入，文件里没有的" +
    "本区点位会被删掉，其他区的点位不动。当前选中区是" + AREA[S.area].label +
    "，YAML 里没写 area 的点位按这个区导入。</p>" +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML 文件' +
    '<input type="file" id="masterPointsYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的点位 YAML 文件" class="hidden"></label></div>' +
    '<textarea id="masterPointsYamlText" class="yaml-text" style="height:224px" aria-label="粘贴要导入的点位 YAML" spellcheck="false" ' +
    'placeholder="area: holding&#10;points:&#10;  - address: 10&#10;    name: 产量计数器&#10;    poll_interval_ms: 1000&#10;    decimals: 1&#10;    unit: 个">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-master-points">导入点位</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button></div>';
  $("modalRoot").innerHTML = modalHtml("导入点位 YAML · " + master.name, html, true);
  var fileInput = $("masterPointsYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) { ed.text = text; ed.error = ""; renderImportMasterPoints(); });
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
    setNotice("已导出本设备 YAML（含点位）：这台设备全部四个区的全部点位都在里面（" +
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
    setNotice("已导出本区点位 YAML：主站「" + master.name + "」" + AREA[S.area].label +
      "区全部共 " + exportCount + " 个点位（只含这个区，不含其他区和连接参数）。");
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
    writeCard("coil", Number(btn.getAttribute("data-addr")), Number(btn.getAttribute("data-value")));
  } else if (action === "scan-select-holding") {
    S.writeTarget = {area: "holding", address: Number(btn.getAttribute("data-addr"))};
    renderMaster();
  } else if (action === "scan-write-cancel") {
    S.writeTarget = null;
    renderMaster();
  } else if (action === "edit-master-point") {
    openMasterPointEditor(btn.getAttribute("data-area"), Number(btn.getAttribute("data-addr")));
  } else if (action === "clear-master-point") {
    var edc = S.editor;
    if (!edc.confirmClear) { edc.confirmClear = true; renderMasterPointEditor(); return; }
    var nextC = clone(S.cfg);
    nextC.masters.forEach(function (m) {
      if (m.id === master.id) {
        m.watch = m.watch.filter(function (x) {
          return !(x.area === edc.area && x.address === edc.address);
        });
      }
    });
    closeEditor();
    saveConfig(nextC, AREA[edc.area].label + " " + edc.address + " 的设定已清除。", true);
  } else if (action === "point-read") {
    setWriteFeedback(master, btn.getAttribute("data-area"), Number(btn.getAttribute("data-addr")), null);
    readWatch({id: "point:" + btn.getAttribute("data-area") + ":" + btn.getAttribute("data-addr"),
      area: btn.getAttribute("data-area"), address: Number(btn.getAttribute("data-addr"))}, false);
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
      setNotice("导入会替换当前全部从站、点位和主站连接。再点一次确认。");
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
      setNotice("导入完成：" + S.cfg.slaves.length + " 个从站、" + S.cfg.points.length + " 个点位、" + S.cfg.masters.length + " 个主站连接。");
      renderAll();
      refreshState();
      pollLogs();
    }).catch(function (e) {
      edImp.error = "导入失败：" + e.message; edImp.text = impText; edImp.confirm = false;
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
    downloadText((S.editor.deviceType === "master" ? "master_device.yaml" : "slave_device.yaml"),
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
    if (["poll-interval", "scan-start", "scan-count", "watch-interval",
         "point-name", "point-interval", "point-decimals",
         "point-unit"].indexOf(setting) < 0) return;
    var master = curMaster();
    if (!master) return;
    var v = Number(el.value);
    var next = clone(S.cfg);
    var target = null;
    next.masters.forEach(function (m) { if (m.id === master.id) target = m; });
    if (!target) return;
    if (setting !== "point-name" && setting !== "point-unit" && !isFinite(v)) return;
    if (setting === "poll-interval") {
      if (!Number.isInteger(v) || v < 0 || (v > 0 && v < 200)) {
        setNotice("开始轮询间隔填 0（只按点位间隔）或至少 200 ms。"); renderMaster(); return;
      }
      target.pollIntervalMs = Math.min(3600000, v);
      setNotice("开始轮询间隔已设为 " + target.pollIntervalMs + " ms 并保存" +
        (target.pollIntervalMs ? "（点位没设间隔的按这个）。" : "（只按点位自己的间隔，没设的不轮询）。"));
    } else if (setting === "scan-start") {
      var a1 = el.getAttribute("data-area");
      target.scan[a1].start = Math.max(0, Math.min(65535, Math.round(v)));
    } else if (setting === "scan-count") {
      var a2 = el.getAttribute("data-area");
      target.scan[a2].count = Math.max(1, Math.min(AREA[a2].bit ? 2000 : 125, Math.round(v)));
    } else if (setting === "watch-interval") {
      target.watch.forEach(function (w) {
        if (w.id === el.getAttribute("data-id")) w.pollIntervalMs = Math.max(0, Math.min(3600000, Math.round(v)));
      });
    } else if (setting === "point-name" || setting === "point-interval" ||
               setting === "point-decimals" || setting === "point-unit") {
      var pa = el.getAttribute("data-area");
      var paddr = Number(el.getAttribute("data-addr"));
      var entry = null;
      target.watch.forEach(function (w) { if (w.area === pa && w.address === paddr) entry = w; });
      if (!entry) {
        entry = {id: uid(), area: pa, address: paddr, name: "", pollIntervalMs: 0, decimals: 0, unit: ""};
        target.watch.push(entry);
      }
      if (setting === "point-name") entry.name = String(el.value || "").trim().slice(0, 60);
      if (setting === "point-interval") {
        entry.pollIntervalMs = isFinite(v) ? Math.max(0, Math.min(3600000, Math.round(v))) : 0;
      }
      if (setting === "point-decimals") {
        entry.decimals = isFinite(v) ? Math.max(0, Math.min(6, Math.round(v))) : 0;
      }
      if (setting === "point-unit") entry.unit = String(el.value || "").trim().slice(0, 16);
      if (!entry.name && !entry.pollIntervalMs && !entry.decimals && !entry.unit) {
        target.watch = target.watch.filter(function (w) { return w.id !== entry.id; });
      }
      setNotice(AREA[pa].label + " " + paddr + " 设定已保存" +
        (entry.pollIntervalMs ? "，轮询间隔 " + entry.pollIntervalMs + " ms。" : "。"));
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
    api("/api/master", {conn: master, fc: S.fc, address: Number(fd.addr), value: String(fd.value || "")})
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
      writeCard("holding", waddr2, wv);
    } else {
      setNotice(wdec ? "写入值换算成原始值后要在 0~65535（当前小数点 " + wdec + " 位）。" : "寄存器值要在 0~65535。");
    }
  } else if (kind === "scan-write-coil") {
    writeCard("coil", Number(form.getAttribute("data-addr")), Number(fd.wv) ? 1 : 0);
  } else if (kind === "master-point-save") {
    var edm2 = S.editor;
    var mArea = edm2.area;
    var mAddr = edm2.isNew ? Number(fd.address) : edm2.address;
    var mName = String(fd.name || "").trim().slice(0, 60);
    var mDec = AREA[mArea].bit ? 0 : Number(fd.decimals);
    var mUnit = AREA[mArea].bit ? "" : String(fd.unit || "").trim().slice(0, 16);
    var mInterval = Number(fd.pollIntervalMs);
    function failMp(msg) {
      edm2.error = msg;
      edm2.form = {address: fd.address, name: fd.name, decimals: fd.decimals,
        unit: fd.unit, pollIntervalMs: fd.pollIntervalMs};
      renderMasterPointEditor();
    }
    if (!Number.isInteger(mAddr) || mAddr < 0 || mAddr > 65535) {
      failMp("地址要在 0~65535（协议地址，0 起）。"); return;
    }
    if (!Number.isInteger(mDec) || mDec < 0 || mDec > 6) { failMp("小数点位数要在 0~6。"); return; }
    if (!Number.isInteger(mInterval) || mInterval < 0 || mInterval > 3600000) {
      failMp("轮询间隔要在 0~3600000 ms（0=按开始轮询间隔，都为 0 不轮询）。"); return;
    }
    var existedBefore = !!watchAt(master, mArea, mAddr);
    var nextMp = clone(S.cfg);
    var savedEntry = null;
    nextMp.masters.forEach(function (m) {
      if (m.id !== master.id) return;
      var entry = null;
      m.watch.forEach(function (x) { if (x.area === mArea && x.address === mAddr) entry = x; });
      if (!entry) {
        entry = {id: uid(), area: mArea, address: mAddr, name: "", pollIntervalMs: 0,
          decimals: 0, unit: ""};
        m.watch.push(entry);
      }
      entry.name = mName;
      entry.decimals = mDec;
      entry.unit = mUnit;
      entry.pollIntervalMs = mInterval;
      // 编辑已有卡片时全部清空 = 清除设定；新增点位即使全空也保留，
      // 这样范围外地址的卡片会出现、导出本区点位也能带上它
      if (!edm2.isNew && !entry.name && !entry.pollIntervalMs && !entry.decimals && !entry.unit) {
        m.watch = m.watch.filter(function (x) { return x.id !== entry.id; });
        entry = null;
      }
      savedEntry = entry;
      // 跳到这张卡片所在页（扫描范围内按地址，范围外在卡片列表末尾）
      var range = m.scan[mArea];
      if (mAddr >= range.start && mAddr < range.start + range.count) {
        S.masterPage = Math.floor((mAddr - range.start) / 10);
      } else {
        var outsideIdx = 0, pos = -1;
        m.watch.forEach(function (x) {
          if (x.area === mArea && (x.address < range.start || x.address >= range.start + range.count)) {
            if (x.address === mAddr) pos = outsideIdx;
            outsideIdx++;
          }
        });
        if (pos >= 0) S.masterPage = Math.floor((range.count + pos) / 10);
      }
    });
    closeEditor();
    var saveMsg = edm2.isNew
      ? (existedBefore
          ? AREA[mArea].label + "地址 " + mAddr + " 已有点位设置，已修改该点位并保存。"
          : "已新增" + AREA[mArea].label + "点位 " + mAddr +
            (mName ? "「" + mName + "」" : "") + "并保存。")
      : AREA[mArea].label + " " + mAddr + " 设置已保存" +
        (mInterval ? "，轮询间隔 " + mInterval + " ms。" : "，间隔按开始轮询设置。");
    saveConfig(nextMp, saveMsg, true)
      .then(function () {
        if (S.polling && savedEntry) {
          // 改了间隔就按新间隔重新排该组下一次（保存后立即生效）
          var iv = savedEntry.pollIntervalMs || master.pollIntervalMs;
          pollDueGroups[iv] = Date.now() + iv;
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
      ? "已保存点位，并把" + AREA[areaP].label + "数量扩到 " + (address + 1) + "。"
      : "点位已保存。").then(function () { localSet(point.slaveId, point.area, point.address, point.value); });
  } else if (kind === "master-save") {
    var edm = S.editor;
    var mname = String(fd.name || "").trim();
    var host = String(fd.host || "").trim();
    var port = Number(fd.port);
    var unitId = Number(fd.unitId);
    var timeoutSec = Number(fd.timeoutSec);
    function failM(msg) { edm.error = msg; renderMasterEditor(); }
    if (!mname) { failM("给连接起个名字。"); return; }
    if (!host || /\s/.test(host)) { failM("IP / 主机名不能为空，也不能带空格，如 192.168.1.10 或 127.0.0.1。"); return; }
    if (!Number.isInteger(port) || port < 1 || port > 65535) { failM("端口要在 1~65535。"); return; }
    if (!Number.isInteger(unitId) || unitId < 0 || unitId > 247) { failM("Unit ID（站号）要在 0~247（0 是广播，只能写）。"); return; }
    if (!isFinite(timeoutSec) || timeoutSec < 0.5 || timeoutSec > 30) { failM("超时要在 0.5~30 秒。"); return; }
    var old = edm.master;
    var newMaster = {
      id: old ? old.id : uid(), name: mname, host: host, port: port, unitId: unitId,
      protocol: edm.protocol, timeoutSec: timeoutSec,
      pollIntervalMs: old ? old.pollIntervalMs : 0,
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
  if (slave) openPointEditor(S.area, firstFree(slave, S.area));
});
$("search").addEventListener("input", function (ev) {
  S.search = ev.target.value;
  renderPoints();
});
$("logFilter").addEventListener("change", function (ev) {
  S.logFilter = ev.target.value;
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
  var html = '<p class="desc">导入全部设备（整份配置：所有主从站及点位），会替换当前配置。支持 YAML（推荐）、旧 JSON，或点位 CSV。' +
    '配置保存在 <code>' + esc(S.configFile || "modbus_config.yaml") + '</code>，接口文档在 <code>/docs</code>。</p>' +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML / JSON / CSV 文件' +
    '<input type="file" id="importAllFile" accept=".yaml,.yml,.json,.csv,.txt" aria-label="选择要导入的配置文件" class="hidden"></label></div>' +
    '<textarea id="importAllText" class="import-text" aria-label="粘贴要导入的整份配置" spellcheck="false" ' +
    'placeholder="slaves:&#10;  - name: 1号从站&#10;    unit_id: 1&#10;    port: 502&#10;    counts: {coil: 24, discrete: 16, holding: 1000, input: 100}">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-all">' +
    (ed.confirm ? "确认替换当前配置" : "导入") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    '<button type="button" class="btn-danger" style="margin-left:auto" data-action="reset-example">' +
    (ed.confirmReset ? "确认恢复示例" : "恢复示例配置") + "</button></div>" +
    '<form id="webPortForm" class="webport-form">' +
    '<label><span class="label">网页端口（重启程序后生效）</span>' +
    '<input name="webPort" type="number" min="1" max="65535" value="' + (S.cfg ? S.cfg.webPort : 8080) +
    '" class="input webport-input"></label>' +
    '<button type="submit" class="btn">保存端口</button></form>';
  $("modalRoot").innerHTML = modalHtml("导入全部设备（整份配置）", html, true);
  var fileInput = $("importAllFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) {
        ed.text = text; ed.confirm = false; ed.error = "";
        renderImportAll();
        setNotice("已读入文件「" + file.name + "」，确认无误后点导入。");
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
  setNotice("已导出全部设备 YAML（整份配置：所有主站、从站及点位）。");
});
$("btnImportAll").addEventListener("click", openImportAll);
function applyState(data) {
    if (!S.cfgDirty) S.cfg = data.config;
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
    S.slaveConns = data.slaveConns || {};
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
    renderAll();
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
      renderLogs();
    } catch (e) {}
  });
  es.addEventListener("log", function (ev) {
    try {
      var entry = JSON.parse(ev.data);
      if (entry.id > S.logSince) {
        S.logs = S.logs.concat([entry]).slice(-1500);
        S.logSince = entry.id;
        renderLogs();
      }
    } catch (e) {}
  });
}
refreshState().then(function () { pollLogs(); connectEvents(); });
setInterval(pollTick, 100);

