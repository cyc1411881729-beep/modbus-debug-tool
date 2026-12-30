"""内部配置 <-> YAML 文档互转，及设备/整份配置 YAML 解析。"""
import random
import re

from ..constants import AREA_LABEL, AREAS, BIT_AREAS, COUNT_KEY
from .model import AREA_ALIASES, BEHAVIOR_ALIASES, YAML_HEADER, sanitize_config, sanitize_master
from .yamlio import yaml_dump, yaml_load


def _pick(obj, *keys):
    for k in keys:
        if isinstance(obj, dict) and obj.get(k) is not None:
            return obj[k]
    return None


def _cmd_ms_from_yaml(obj):
    """设备指令发送间隔 -> ms（总线节流，0=不等待）。
    新字段 command_interval_ms；旧 poll_interval_ms 直接作 ms；
    更早 poll_interval_s 秒乘 1000 迁移（1->1000、0.1->100）。"""
    ms = _pick(obj, "command_interval_ms", "cmdIntervalMs",
               "poll_interval_ms", "pollIntervalMs", "interval_ms",
               "指令发送间隔")
    if ms is not None:
        return ms
    sec = _pick(obj, "poll_interval_s", "pollIntervalSec", "interval_s",
                "轮询间隔秒")
    if sec is not None:
        try:
            return float(sec) * 1000.0
        except (TypeError, ValueError):
            return sec  # 交给严格校验报错
    return 0


def _collect_sec_from_yaml(obj):
    """点位采集间隔 -> s（最小 0.1，0=只采集一次）。
    新字段 collect_interval_s；旧 poll_interval_s 保持秒；
    旧 poll_interval_ms 除以 1000 转秒（500->0.5）。"""
    sec = _pick(obj, "collect_interval_s", "collectIntervalSec",
                "poll_interval_s", "pollIntervalSec", "采集间隔")
    if sec is not None:
        return sec
    ms = _pick(obj, "poll_interval_ms", "pollIntervalMs", "interval_ms")
    if ms is not None:
        try:
            return float(ms) / 1000.0
        except (TypeError, ValueError):
            return ms
    return 0


def _strict_cmd_ms(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not (0 <= value <= 3600000):
        raise ValueError("%s 要在 0~3600000 ms（每发一条指令等待该时间"
                         "才发送下一条，0=不等待），写的是 %s。"
                         % (label, value))
    return int(round(value))


def _strict_collect_sec(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not (value == 0 or 0.1 <= value <= 3600):
        raise ValueError("%s 要么 0（只采集一次）要么 0.1~3600 s"
                         "（最小 0.1s），写的是 %s。" % (label, value))
    return round(float(value), 3) if value else 0


# 三种导出文件靠顶层 export_kind 区分，导入选错类型明确报错：
# backup=备份（全部设备，顶部「恢复」导入）、device=单设备（包含点位，
# 添加/编辑设备里导入）、points=点位（点位区「导入点位」）。
_KIND_LABEL = {"backup": "备份文件（全部设备）",
               "device": "单设备文件（包含点位）",
               "points": "点位文件"}
_KIND_ENTRY = {"backup": "网页顶部「恢复」",
               "device": "「添加设备 / 编辑设备」里的导入单设备",
               "points": "点位区的「导入点位」"}


def _doc_export_kind(doc):
    """识别导出文件类型：先看 export_kind 标记，老文件按结构推断。"""
    if not isinstance(doc, dict):
        return None
    kind = doc.get("export_kind") or doc.get("exportKind")
    if kind in _KIND_LABEL:
        return kind
    if isinstance(doc.get("device"), dict):
        return "device"
    if isinstance(doc.get("slaves"), list) or isinstance(doc.get("masters"), list):
        return "backup"
    if isinstance(doc.get("points"), list) and _pick(doc, "area", "区") is not None:
        return "points"
    return None


def _reject_wrong_kind(doc, expected):
    kind = _doc_export_kind(doc)
    if kind is not None and kind != expected:
        raise ValueError(
            "选错文件类型：这是%s，不能在这里导入。请用%s导入；"
            "这里要的是%s。" % (_KIND_LABEL[kind], _KIND_ENTRY[kind],
                                _KIND_LABEL[expected]))


# 参考地址基准：线圈 00001、离散输入 10001、输入寄存器 30001、保持寄存器 40001
REF_BASE = {"coil": 1, "discrete": 10001, "input": 30001, "holding": 40001}


def parse_unit_address(raw, area, default_unit=1):
    """解析点位地址，返回 (unit_id, protocol_address) 或 (None, None)。

    支持三种写法：
    - 整数/数字字符串：协议地址（0 起），unit 用 default_unit
    - "1!10001"：Unit!参考地址，按区换算（离散 10001->0、保持 40001->0、
      输入 30001->0、线圈 00001->0）；不在参考地址范围内的按协议地址
    - "1!10"：Unit!协议地址
    """
    if isinstance(raw, bool):
        return None, None
    if isinstance(raw, (int, float)):
        return default_unit, raw
    text = str(raw).strip()
    m = re.fullmatch(r"(\d{1,3})\s*!\s*(\d{1,5})", text)
    if m:
        unit, addr = int(m.group(1)), int(m.group(2))
        base = REF_BASE.get(area, 0)
        # 参考地址范围：base ~ base+9999（线圈 1~9999 写作 00001~09999，
        # 但 1!1 这种小数字更像协议地址，只认带前导零或 >=1000 的线圈参考地址）
        if area == "coil":
            if len(m.group(2)) >= 5 or addr >= 1000:
                if 1 <= addr <= 9999:
                    addr = addr - 1
        elif base <= addr <= base + 9999:
            addr = addr - base
        return unit, addr
    if re.fullmatch(r"\d{1,5}", text):
        return default_unit, int(text)
    return None, None


def point_to_yaml(p):
    out = {"area": p["area"], "address": p["address"], "name": p.get("name", ""),
           "value": p.get("value", 0), "writable": bool(p.get("writable", True)),
           "decimals": p.get("decimals", 0), "unit": p.get("unit", "")}
    b = p.get("behavior", {}) or {}
    if b.get("kind", "static") == "static":
        out["behavior"] = "static"
    else:
        interval = b.get("intervalSec", 5)
        if float(interval).is_integer():
            interval = int(interval)
        out["behavior"] = {"kind": b["kind"], "interval_sec": interval,
                           "step": b.get("step", 1), "min": b.get("min", 0),
                           "max": b.get("max", 100)}
    return out


def _area_counts_text(items):
    counts = {}
    for it in items:
        counts[it["area"]] = counts.get(it["area"], 0) + 1
    return "、".join("%s %d 个" % (AREA_LABEL[a], counts.get(a, 0)) for a in AREAS)


def slave_to_yaml(slave, points):
    # 只导出配置里实际定义的点位：默认点位为空，不按 counts 范围生成。
    own = [p for p in points if p["slaveId"] == slave["id"]]
    own = sorted(own, key=lambda p: (AREAS.index(p["area"]), p["address"]))
    return {
        "type": "slave",
        "id": slave["id"],
        "name": slave["name"],
        "unit_id": slave["unitId"],
        "port": slave["port"],
        "protocol": slave["protocol"],
        "rtu_crc_check": slave.get("rtuCrcCheck", True),
        "auto_start": slave.get("autoStart", True),
        "counts": {"coil": slave["coilCount"], "discrete": slave["discreteCount"],
                   "holding": slave["holdingCount"], "input": slave["inputCount"]},
        "points": [point_to_yaml(p) for p in own],
    }


def master_to_yaml(m):
    # 只导出配置里实际存在的点位（watch），不按扫描范围生成默认点位。
    # 点位站号写 unit_id，工程单位写 unit，两者分开；地址是协议地址（0 起），
    # 界面显示 1!40011 这种 Unit!参考地址写法，导入两种都认。
    timeout = m.get("timeoutSec", 3)
    if float(timeout).is_integer():
        timeout = int(timeout)
    return {
        "type": "master",
        "id": m["id"],
        "name": m["name"],
        "host": m["host"],
        "port": m["port"],
        "default_unit_id": m.get("defaultUnitId", 1),
        "protocol": m["protocol"],
        "timeout_sec": timeout,
        "command_interval_ms": m.get("cmdIntervalMs", 0),
        "auto_connect": bool(m.get("autoConnect", False)),
        "scan": {a: {"start": m["scan"][a]["start"], "count": m["scan"][a]["count"]}
                 for a in AREAS},
        "watch": [{"area": w["area"], "unit_id": w.get("unitId", 1),
                   "address": w["address"], "name": w.get("name", ""),
                   "collect_interval_s": w.get("collectIntervalSec", 0),
                   "decimals": w.get("decimals", 0),
                   "unit": w.get("unit", "")}
                  for w in m.get("watch", [])],
    }


def config_to_yaml(cfg):
    # 导出和持久化一致：只写配置里实际存在的点位。
    doc = {
        "export_kind": "backup",
        "web_port": cfg["webPort"],
        "slaves": [slave_to_yaml(s, cfg["points"]) for s in cfg["slaves"]],
        "masters": [master_to_yaml(m) for m in cfg["masters"]],
        "ui": {"slave_id": cfg["ui"]["slaveId"], "master_id": cfg["ui"]["masterId"],
               "area": cfg["ui"]["area"]},
    }
    return YAML_HEADER + yaml_dump(doc)


def device_to_yaml(slave, points):
    own = [pt for pt in points if pt["slaveId"] == slave["id"]]
    # 点位总数按 counts（生成点位），points 只存覆盖配置，不展开落盘
    totals = "、".join("%s %d 个" % (AREA_LABEL[a], slave[COUNT_KEY[a]])
                       for a in AREAS)
    header = ("# 单设备导出（包含点位）：%s（Unit ID %d，端口 %d），含配置里全部四个区的点位（%s）\n"
              "# 导入单设备：在「添加设备」里选从站，或在已有从站「编辑设备」里导入这个文件；\n"
              "# 导入到已有设备时点位以导入文件为准，文件里没有的点位会被删除。\n"
              % (slave["name"], slave["unitId"], slave["port"], totals))
    return header + yaml_dump({"export_kind": "device",
                              "device": slave_to_yaml(slave, points)})


def masters_to_yaml(masters):
    header = ("# 主站连接导出（YAML）：含设备指令发送间隔和点位采集间隔（只含配置里有的点位）\n"
              "# command_interval_ms: 设备指令发送间隔 ms（每发一条指令等待该时间才发送下一条，0=不等待）；\n"
              "# 点位 collect_interval_s: 采集间隔 s（最小 0.1，0=只采集一次）；auto_connect: 是否自动连接\n"
              "# 点位 unit_id 是站号（界面显示 1!40011），unit 是工程单位\n")
    return header + yaml_dump({"masters": [master_to_yaml(m) for m in masters]})


def _behavior_from_yaml(v):
    if isinstance(v, str):
        return {"kind": v, "intervalSec": 5, "step": 1, "min": 0, "max": 100}
    b = v if isinstance(v, dict) else {}
    return {"kind": _pick(b, "kind", "type") or "static",
            "intervalSec": _pick(b, "interval_sec", "intervalSec", "interval") or 5,
            "step": b.get("step", 1), "min": b.get("min", 0), "max": b.get("max", 100)}


def _point_from_yaml(raw, slave_id):
    if not isinstance(raw, dict):
        return None
    area_raw = str(raw.get("area", ""))
    area = AREA_ALIASES.get(area_raw.lower()) or AREA_ALIASES.get(area_raw)
    if not area:
        return None
    behavior = _behavior_from_yaml(raw.get("behavior"))
    kind_raw = str(behavior.get("kind", "static"))
    behavior["kind"] = BEHAVIOR_ALIASES.get(kind_raw.lower()) or BEHAVIOR_ALIASES.get(kind_raw) or "static"
    writable = raw.get("writable", True)
    return {
        "id": raw["id"] if isinstance(raw.get("id"), str) else "pt-" + "".join(
            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
        "slaveId": slave_id,
        "area": area,
        "address": raw.get("address", 0),
        "name": raw.get("name", ""),
        "value": raw.get("value", 0),
        "writable": writable is not False and writable != 0 and writable != "false",
        "decimals": _pick(raw, "decimals", "decimal_places", "小数点") or 0,
        "unit": raw.get("unit", "") if isinstance(raw.get("unit"), str) else "",
        "behavior": behavior,
    }


def _slave_from_yaml(raw):
    s = raw if isinstance(raw, dict) else {}
    counts = s.get("counts") if isinstance(s.get("counts"), dict) else {}
    slave_id = s["id"] if isinstance(s.get("id"), str) and s["id"] else "slave-" + "".join(
        random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
    slave = {
        "id": slave_id,
        "name": s.get("name", "未命名从站"),
        "unitId": _pick(s, "unit_id", "unitId", "unit") or 1,
        "port": s.get("port", 502),
        "protocol": s.get("protocol", "both"),
        "rtuCrcCheck": _pick(s, "rtu_crc_check", "rtuCrcCheck", "crc_check") is not False
                       and _pick(s, "rtu_crc_check", "rtuCrcCheck", "crc_check") != "false",
        "autoStart": _pick(s, "auto_start", "autoStart") is not False
                     and _pick(s, "auto_start", "autoStart") != "false",
        "coilCount": _pick(counts, "coil") if _pick(counts, "coil") is not None else _pick(s, "coil_count", "coilCount") or 0,
        "discreteCount": _pick(counts, "discrete") if _pick(counts, "discrete") is not None else _pick(s, "discrete_count", "discreteCount") or 0,
        "holdingCount": _pick(counts, "holding") if _pick(counts, "holding") is not None else _pick(s, "holding_count", "holdingCount") or 0,
        "inputCount": _pick(counts, "input") if _pick(counts, "input") is not None else _pick(s, "input_count", "inputCount") or 0,
    }
    points = []
    if isinstance(s.get("points"), list):
        for p in s["points"]:
            converted = _point_from_yaml(p, slave_id)
            if converted:
                points.append(converted)
                # counts 扩到范围外已定义点位，否则 sanitize 会把该点位丢掉
                addr = converted["address"]
                if isinstance(addr, (int, float)) and int(addr) == addr \
                        and 0 <= addr <= 65535:
                    ck = COUNT_KEY[converted["area"]]
                    if slave[ck] <= int(addr):
                        slave[ck] = int(addr) + 1
    return slave, points


def _master_from_yaml(raw):
    m = raw if isinstance(raw, dict) else {}
    scan_raw = m.get("scan") if isinstance(m.get("scan"), dict) else {}
    scan = {}
    for area in AREAS:
        sr = scan_raw.get(area) if isinstance(scan_raw.get(area), dict) else {}
        scan[area] = {"start": sr.get("start", 0),
                      "count": sr.get("count", 24 if area == "coil" else 16 if area == "discrete" else 20)}
    # 旧版设备级 unit_id 迁移为点位默认站号；新版写 default_unit_id
    legacy_unit = _pick(m, "unit_id", "unitId", "default_unit_id", "defaultUnitId")
    default_unit = 1 if legacy_unit is None else legacy_unit
    watch = []
    if isinstance(m.get("watch"), list):
        for w in m["watch"]:
            if not isinstance(w, dict):
                continue
            area_raw = str(w.get("area", ""))
            area = AREA_ALIASES.get(area_raw.lower()) or AREA_ALIASES.get(area_raw)
            if not area:
                continue
            unit_raw = _pick(w, "unit_id", "unitId", "站号")
            if unit_raw is None and isinstance(w.get("unit"), (int, float)) \
                    and not isinstance(w.get("unit"), bool):
                unit_raw = w["unit"]  # unit 写成数字时当站号（工程单位是字符串）
            parsed_unit, parsed_addr = parse_unit_address(
                w.get("address", 0), area,
                unit_raw if unit_raw is not None else default_unit)
            watch.append({"id": w["id"] if isinstance(w.get("id"), str) else "watch-" + "".join(
                              random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
                          "area": area,
                          "unitId": parsed_unit if parsed_unit is not None else default_unit,
                          "address": parsed_addr if parsed_addr is not None else w.get("address", 0),
                          "name": w.get("name", ""),
                          "collectIntervalSec": _collect_sec_from_yaml(w),
                          # 旧配置的 enabled/watch_enabled 兼容读取但忽略：不再有监视开关
                          "decimals": _pick(w, "decimals", "decimal_places", "小数点") or 0,
                          "unit": w.get("unit", "") if isinstance(w.get("unit"), str) else ""})
    return {
        "id": m["id"] if isinstance(m.get("id"), str) and m["id"] else "master-" + "".join(
            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
        "name": m.get("name", "未命名连接"),
        "host": m.get("host", "127.0.0.1"),
        "port": m.get("port", 502),
        "defaultUnitId": default_unit,
        "protocol": m.get("protocol", "tcp"),
        "timeoutSec": _pick(m, "timeout_sec", "timeoutSec") or 3,
        "cmdIntervalMs": _cmd_ms_from_yaml(m),
        "autoConnect": _pick(m, "auto_connect", "autoConnect") is True
                       or _pick(m, "auto_connect", "autoConnect") == "true",
        "scan": scan,
        "watch": watch,
    }


def config_from_document(doc):
    """YAML/JSON document (snake_case or internal) -> sanitized config."""
    if not isinstance(doc, dict):
        raise ValueError("配置文档不是有效的 YAML 对象")
    if isinstance(doc.get("slaves"), list) and isinstance(doc.get("points"), list):
        try:
            return sanitize_config(doc)
        except ValueError:
            pass
    slaves, points = [], []
    if isinstance(doc.get("slaves"), list):
        for s in doc["slaves"]:
            slave, own_points = _slave_from_yaml(s)
            slaves.append(slave)
            points.extend(own_points)
    if isinstance(doc.get("points"), list):
        for p in doc["points"]:
            if isinstance(p, dict):
                slave_id = str(_pick(p, "slave_id", "slaveId") or (slaves[0]["id"] if slaves else ""))
                converted = _point_from_yaml(p, slave_id)
                if converted:
                    points.append(converted)
    masters = None
    if isinstance(doc.get("masters"), list):
        masters = [_master_from_yaml(m) for m in doc["masters"]]
    ui_raw = doc.get("ui") if isinstance(doc.get("ui"), dict) else {}
    return sanitize_config({
        "version": 1,
        "webPort": _pick(doc, "web_port", "webPort") or 8080,
        "slaves": slaves,
        "points": points,
        "masters": masters,
        "ui": {"slaveId": _pick(ui_raw, "slave_id", "slaveId"),
               "masterId": _pick(ui_raw, "master_id", "masterId"),
               "area": ui_raw.get("area")},
    })


def parse_slave_yaml(text):
    """Single-device YAML -> (slave, points). Strict range checks."""
    doc = yaml_load(text)
    root = doc if isinstance(doc, dict) else {}
    _reject_wrong_kind(root, "device")
    slave_raw = _pick(root, "device", "slave")
    if slave_raw is None and isinstance(root.get("slaves"), list):
        if len(root["slaves"]) != 1:
            raise ValueError("这个 YAML 里有 %d 个从站；导入单设备请只保留一个，或用顶部「恢复」导入备份。"
                             % len(root["slaves"]))
        slave_raw = root["slaves"][0]
    if slave_raw is None:
        slave_raw = root
    s = slave_raw if isinstance(slave_raw, dict) else {}
    if s.get("type") not in (None, "slave"):
        raise ValueError("这个 YAML 的 type 是 %s，不是从站（slave）。添加主站请在「添加设备」里选主站。" % s.get("type"))
    if _pick(s, "unit_id", "unitId", "unit") is None and s.get("port") is None and s.get("name") is None:
        raise ValueError("没找到设备定义。YAML 应该像模板那样有 device:，下面写 name / unit_id / port / counts / points。")
    slave, points = _slave_from_yaml(slave_raw)
    unit_id, port = slave["unitId"], slave["port"]
    if not isinstance(unit_id, (int, float)) or int(unit_id) != unit_id or not (1 <= unit_id <= 247):
        raise ValueError("unit_id（站号）要在 1~247。")
    if not isinstance(port, (int, float)) or int(port) != port or not (1 <= port <= 65535):
        raise ValueError("port 要在 1~65535。")
    if slave["protocol"] not in ("tcp", "rtu", "both"):
        raise ValueError("protocol 只能是 tcp（标准 Modbus TCP）、rtu（TCP 转 RTU）或 both（同时支持两种）。")
    for area in AREAS:
        v = slave[COUNT_KEY[area]]
        if not isinstance(v, (int, float)) or int(v) != v or not (0 <= v <= 65536):
            raise ValueError("counts.%s 要在 0~65536。" % area)
        slave[COUNT_KEY[area]] = int(v)
    seen = set()
    for p in points:
        addr = p["address"]
        if not isinstance(addr, (int, float)) or int(addr) != addr or not (0 <= addr <= 65535):
            raise ValueError("点位地址要在 0~65535，有一个写的是 %s。" % addr)
        key = (p["area"], int(addr))
        if key in seen:
            raise ValueError("点位重复：%s 地址 %d 写了两次。" % (p["area"], int(addr)))
        seen.add(key)
        ck = COUNT_KEY[p["area"]]
        if slave[ck] <= int(addr):
            slave[ck] = int(addr) + 1
    cfg = sanitize_config({"version": 1, "webPort": 8080, "slaves": [slave],
                           "points": points, "masters": []})
    return cfg["slaves"][0], cfg["points"]


def parse_masters_yaml(text):
    doc = yaml_load(text)
    root = doc if isinstance(doc, dict) else {}
    if isinstance(root.get("masters"), list):
        items = root["masters"]
    elif root.get("master") is not None:
        items = [root["master"]]
    elif root.get("host") is not None:
        items = [root]
    else:
        items = []
    if not items:
        raise ValueError("没找到连接定义。YAML 应该有 masters: 列表，或单个连接的 name / host / port。")
    for m in items:
        mr = m if isinstance(m, dict) else {}
        host = str(mr.get("host", "")).strip()
        if not host or re.search(r"\s", host):
            raise ValueError("每个连接都要有 host（IP/主机名，不能带空格）。")
        port = mr.get("port", 502)
        if not isinstance(port, (int, float)) or not (1 <= port <= 65535):
            raise ValueError("连接 port 要在 1~65535。")
        unit_id = _pick(mr, "unit_id", "unitId", "default_unit_id", "defaultUnitId")
        unit_id = 1 if unit_id is None else unit_id
        if not isinstance(unit_id, (int, float)) or not (0 <= unit_id <= 247):
            raise ValueError("default_unit_id（默认站号）要在 0~247。")
    seen = set()
    return [sanitize_master(_master_from_yaml(m), seen) for m in items]


def parse_import_text(text):
    """Whole-config import: YAML / JSON / CSV."""
    trimmed = text.strip()
    if not trimmed:
        raise ValueError("内容是空的，先粘贴或选择文件。")
    looks_yaml = (trimmed.startswith("{")
                  or re.search(r"^(web_port|slaves|masters|device|slave|ui)\s*:", trimmed, re.M)
                  or "\n  - " in trimmed or "\n- " in trimmed)
    if looks_yaml:
        doc = yaml_load(trimmed)
        _reject_wrong_kind(doc, "backup")
        return config_from_document(doc)
    # CSV: one point per row.
    lines = [l for l in trimmed.splitlines() if l.strip() and not l.strip().startswith("#")]
    if lines and re.search(r"area|slave|unit", lines[0], re.I):
        lines = lines[1:]
    slave_map = {}
    points = []
    for line in lines:
        cells = [c.strip() for c in re.split(r"[,\t]", line)]
        slave_name, unit_id, port = "导入从站", 1, 502
        counts = [64, 64, 1000, 100]
        if len(cells) >= 12:
            slave_name = cells[0] or slave_name
            unit_id = int(float(cells[1])) if cells[1] else 1
            port = int(float(cells[2])) if cells[2] else 502
            counts = [int(float(cells[i])) if cells[i] else 0 for i in range(3, 7)]
            rest = cells[7:]
        else:
            rest = cells
        if len(rest) < 2:
            continue
        area = AREA_ALIASES.get(rest[0].lower()) or AREA_ALIASES.get(rest[0])
        try:
            address = int(float(rest[1]))
        except ValueError:
            continue
        if not area or address < 0:
            continue
        key = (port, unit_id)
        if key not in slave_map:
            slave_map[key] = {"id": "slave-%d-%d" % (port, unit_id), "name": slave_name,
                              "unitId": unit_id, "port": port, "protocol": "tcp",
                              "coilCount": counts[0], "discreteCount": counts[1],
                              "holdingCount": counts[2], "inputCount": counts[3]}
        slave = slave_map[key]
        if slave[COUNT_KEY[area]] <= address:
            slave[COUNT_KEY[area]] = address + 1
        kind_raw = rest[5] if len(rest) > 5 else "static"
        kind = BEHAVIOR_ALIASES.get(kind_raw.lower()) or BEHAVIOR_ALIASES.get(kind_raw) or "static"
        def _f(i, default):
            try:
                return float(rest[i]) if len(rest) > i and rest[i] != "" else default
            except ValueError:
                return default
        points.append({
            "id": "pt-" + "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
            "slaveId": slave["id"], "area": area, "address": address,
            "name": rest[2] if len(rest) > 2 else "",
            "value": _f(3, 0),
            "writable": not re.fullmatch(r"0|false|no|只读|不可写", rest[4] if len(rest) > 4 else "1", re.I),
            "behavior": {"kind": kind, "intervalSec": _f(6, 5), "step": _f(7, 1),
                         "min": _f(8, 0), "max": _f(9, 100)},
        })
    if not slave_map or not points:
        raise ValueError("没读到有效内容。恢复请用备份 YAML（slaves: 列表）；CSV 每行至少要有 area,address,name,value。")
    return sanitize_config({"version": 1, "webPort": 8080,
                            "slaves": list(slave_map.values()), "points": points})


def master_device_to_yaml(master):
    """单个主站设备导出 YAML（添加设备选主站时可粘贴/导入回来）。

    watch 只含配置里实际存在的点位（四区都在，与当前选中的区无关）；
    点位站号在每条点位的 unit_id 上，设备本身没有 Unit ID。
    """
    own = master.get("watch", [])
    header = ("# 单设备导出（包含点位）：%s（%s:%d），含配置里全部四个区的点位（%s）\n"
              "# 点位 unit_id 是站号（界面显示 1!40011），address 是协议地址（0 起），unit 是工程单位；\n"
              "# 导入也认 address: \"1!40011\" 这种 Unit!参考地址写法。command_interval_ms 设备指令发送间隔 ms（0=不等待），点位 collect_interval_s 采集间隔 s（0=只采集一次）。\n"
              "# 导入单设备：在「添加设备」里选主站，或在已有主站「编辑设备」里导入这个文件；\n"
              "# 导入到已有设备时点位以导入文件为准，文件里没有的区/点位会被删除。\n"
              % (master["name"], master["host"], master["port"],
                 _area_counts_text(own)))
    return header + yaml_dump({"export_kind": "device",
                              "device": master_to_yaml(master)})


def parse_master_yaml(text):
    """Single master-device YAML -> master dict. Strict range checks."""
    doc = yaml_load(text)
    root = doc if isinstance(doc, dict) else {}
    _reject_wrong_kind(root, "device")
    raw = _pick(root, "device", "master")
    if raw is None and isinstance(root.get("masters"), list):
        if len(root["masters"]) != 1:
            raise ValueError("这个 YAML 里有 %d 个主站；导入单设备请只保留一个，或用顶部「恢复」导入备份。"
                             % len(root["masters"]))
        raw = root["masters"][0]
    if raw is None:
        raw = root
    m = raw if isinstance(raw, dict) else {}
    if m.get("type") not in (None, "master"):
        raise ValueError("这个 YAML 的 type 是 %s，不是主站（master）。添加从站请在「添加设备」里选从站。" % m.get("type"))
    host = str(m.get("host", "")).strip()
    if not host or re.search(r"\s", host):
        raise ValueError("主站设备要有 host（要连接的从站 IP/主机名，不能带空格）。")
    port = m.get("port", 502)
    if not isinstance(port, (int, float)) or int(port) != port or not (1 <= port <= 65535):
        raise ValueError("port 要在 1~65535。")
    unit_id = _pick(m, "unit_id", "unitId", "default_unit_id", "defaultUnitId")
    unit_id = 1 if unit_id is None else unit_id
    if not isinstance(unit_id, (int, float)) or int(unit_id) != unit_id or not (0 <= unit_id <= 247):
        raise ValueError("default_unit_id（默认站号）要在 0~247。")
    if m.get("protocol", "tcp") not in ("tcp", "rtu"):
        raise ValueError("protocol 只能是 tcp（标准 Modbus TCP）或 rtu（TCP 转 RTU）。")
    _strict_cmd_ms(_cmd_ms_from_yaml(m), "command_interval_ms（设备指令发送间隔 ms）")
    # 点位整文件校验：替换导入前先全部验完，非法不写配置、不静默丢点位
    watch_raw = m.get("watch")
    if watch_raw is not None and not isinstance(watch_raw, list):
        raise ValueError("watch 应该是点位列表。")
    seen = set()
    for idx, w in enumerate(watch_raw or [], 1):
        if not isinstance(w, dict):
            raise ValueError("watch 第 %d 条点位不是对象。" % idx)
        area = _area_from_raw(_pick(w, "area", "区"), None)
        if not area:
            raise ValueError("watch 第 %d 条点位没写 area（coil/discrete/holding/input）。" % idx)
        address_raw = _pick(w, "address", "addr", "地址")
        if address_raw is None:
            raise ValueError("watch 第 %d 条点位缺 address（地址）。" % idx)
        unit_raw = _pick(w, "unit_id", "unitId", "站号")
        if unit_raw is None and isinstance(w.get("unit"), (int, float)) \
                and not isinstance(w.get("unit"), bool):
            unit_raw = w["unit"]
        parsed_unit, parsed_addr = parse_unit_address(
            address_raw, area, unit_raw if unit_raw is not None else unit_id)
        if parsed_addr is None:
            raise ValueError("watch 第 %d 条点位 address 看不懂：%s"
                             "（写协议地址如 10，或 Unit!参考地址如 \"1!40011\"）"
                             % (idx, address_raw))
        address = _strict_int(parsed_addr, "watch 第 %d 条点位 address" % idx,
                              0, 65535)
        point_unit = _strict_int(parsed_unit, "watch 第 %d 条点位 unit_id" % idx,
                                 0, 247)
        if (point_unit, area, address) in seen:
            raise ValueError("点位重复：Unit %d %s 地址 %d 写了两次。"
                             % (point_unit, AREA_LABEL[area], address))
        seen.add((point_unit, area, address))
        _strict_collect_sec(_collect_sec_from_yaml(w),
                            "watch 第 %d 条点位 collect_interval_s（采集间隔 s）" % idx)
        dec_raw = _pick(w, "decimals", "decimal_places", "小数点")
        if dec_raw is not None:
            _strict_int(dec_raw, "watch 第 %d 条点位 decimals" % idx, 0, 6)
    return sanitize_master(_master_from_yaml(m), set())


def master_area_points_to_yaml(master, area):
    """只导出一台主站设备、一个区配置里实际存在的点位。

    导入导出层级：顶部=全部设备，设备详情=本设备（含四区点位），
    主站调试=当前主站当前选中区的点位。默认点位为空，不按扫描范围生成。
    """
    if area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    own = [w for w in master.get("watch", []) if w["area"] == area]
    header = (
        "# 点位导出：主站设备「%s」（%s:%d），%s区（area: %s），共 %d 个点位\n"
        "# 只含这个区配置里有的点位，不含设备连接参数和其他区的点位。\n"
        "# 导入点位：在主站调试点「导入点位」，导入到当前主站设备；这个区的点位\n"
        "# 以导入文件为准（先删现有本区点位再导入），其他区点位不动。\n"
        "# unit_id 站号（界面显示 1!40011，也可写 address: \"1!40011\"）；address 协议地址（0 起）；\n"
        "# collect_interval_s 采集间隔 s（最小 0.1，0=只采集一次；旧 poll_interval_s 保持秒、旧 poll_interval_ms 除以1000转秒）；decimals 小数点；unit 工程单位\n"
        % (master["name"], master["host"], master["port"],
           AREA_LABEL[area], area, len(own)))
    doc = {
        "export_kind": "points",
        "device_name": master["name"],
        "area": area,
        "points": [{"unit_id": w.get("unitId", 1), "address": w["address"],
                    "name": w.get("name", ""),
                    "collect_interval_s": w.get("collectIntervalSec", 0),
                    "decimals": w.get("decimals", 0),
                    "unit": w.get("unit", "")} for w in own],
    }
    return header + yaml_dump(doc)


def _strict_int(value, label, lo, hi):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or int(value) != value or not (lo <= value <= hi):
        raise ValueError("%s 要在 %d~%d，写的是 %s。" % (label, lo, hi, value))
    return int(value)


def _area_from_raw(raw, default_area):
    if raw is None or raw == "":
        return default_area
    text = str(raw).strip()
    area = AREA_ALIASES.get(text.lower()) or AREA_ALIASES.get(text)
    if not area:
        raise ValueError("area「%s」看不懂，只能是 coil 线圈 / discrete 离散输入 / "
                         "holding 保持寄存器 / input 输入寄存器。" % text)
    return area


def parse_master_points_yaml(text, default_area=None, default_unit=1):
    entries, _areas = parse_master_points_yaml_full(text, default_area, default_unit)
    return entries


def parse_master_points_yaml_full(text, default_area=None, default_unit=1):
    """主站本区点位 YAML -> (点位设置列表, 文件涉及的区集合)。

    区集合含顶层 area（即使 points 为空），导入替换时据此清空该区；
    每条点位自带的 area 也计入。内部 watch 字段，无 id。

    容忍别名：points/watch、address/addr、collect_interval_s（旧 poll_interval_s 保持秒、旧 poll_interval_ms 除以1000）、decimals/decimal_places、中文区名等。每条点位可自带 area，
    没写用顶层 area，再没写用 default_area（当前选中区）。
    校验失败抛 ValueError，调用方不得写配置。
    """
    if default_area is not None and default_area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    doc = yaml_load(text)
    _reject_wrong_kind(doc, "points")
    items = None
    doc_area = None
    if isinstance(doc, list):
        items = doc
    elif isinstance(doc, dict):
        doc_area = _pick(doc, "area", "区")
        for key in ("points", "watch", "items", "点位"):
            if isinstance(doc.get(key), list):
                items = doc[key]
                break
        if items is None and isinstance(doc.get("device"), dict):
            device = doc["device"]
            doc_area = doc_area if doc_area is not None else _pick(device, "area", "区")
            for key in ("watch", "points"):
                if isinstance(device.get(key), list):
                    items = device[key]
                    break
        if items is None and _pick(doc, "address", "addr", "地址") is not None:
            items = [doc]
    if items is None:
        raise ValueError("没找到点位列表。YAML 应该像导出的那样有 points: 列表，"
                         "每条写 unit_id / address / name / collect_interval_s / decimals / unit。")
    top_area = _area_from_raw(doc_area, default_area)
    entries = []
    areas = {top_area} if top_area else set()
    seen = set()
    for idx, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise ValueError("第 %d 条点位不是对象，应该写 address / name 等字段。" % idx)
        area = _area_from_raw(_pick(raw, "area", "区"), top_area)
        if not area:
            raise ValueError("第 %d 条点位没写 area，也没有当前区可套用。" % idx)
        address_raw = _pick(raw, "address", "addr", "地址")
        if address_raw is None:
            raise ValueError("第 %d 条点位缺 address（地址）。" % idx)
        unit_raw = _pick(raw, "unit_id", "unitId", "站号")
        if unit_raw is None and isinstance(raw.get("unit"), (int, float)) \
                and not isinstance(raw.get("unit"), bool):
            unit_raw = raw["unit"]
        parsed_unit, parsed_addr = parse_unit_address(
            address_raw, area, unit_raw if unit_raw is not None else default_unit)
        if parsed_addr is None:
            raise ValueError("第 %d 条点位 address 看不懂：%s"
                             "（写协议地址如 10，或 Unit!参考地址如 \"1!40011\"）"
                             % (idx, address_raw))
        address = _strict_int(parsed_addr, "第 %d 条点位 address" % idx, 0, 65535)
        point_unit = _strict_int(parsed_unit, "第 %d 条点位 unit_id" % idx, 0, 247)
        key = (point_unit, area, address)
        if key in seen:
            raise ValueError("点位重复：Unit %d %s 地址 %d 写了两次。"
                             % (point_unit, AREA_LABEL[area], address))
        seen.add(key)
        poll = _strict_collect_sec(_collect_sec_from_yaml(raw),
                                   "第 %d 条点位 collect_interval_s（采集间隔 s）" % idx)
        dec_raw = _pick(raw, "decimals", "decimal_places", "decimal", "小数点")
        decimals = 0 if dec_raw is None else _strict_int(
            dec_raw, "第 %d 条点位 decimals" % idx, 0, 6)
        name_raw = _pick(raw, "name", "名称")
        eng_unit_raw = _pick(raw, "unit", "单位")
        name = "" if name_raw is None else str(name_raw).strip()[:60]
        unit = eng_unit_raw.strip()[:16] if isinstance(eng_unit_raw, str) else ""
        if area in BIT_AREAS:
            # 位区（线圈/离散输入）没有小数点和单位，和编辑弹窗一致
            decimals, unit = 0, ""
        areas.add(area)
        entries.append({"area": area, "unitId": point_unit, "address": address,
                        "name": name, "collectIntervalSec": poll,
                        "decimals": decimals, "unit": unit})
    return entries, areas


def slave_area_points_to_yaml(slave, points, area):
    """只导出一台从站、一个区配置里实际定义的点位（与主站本区对称）。"""
    if area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    own = sorted([p for p in points
                  if p["slaveId"] == slave["id"] and p["area"] == area],
                 key=lambda p: p["address"])
    header = (
        "# 点位导出：从站设备「%s」（Unit ID %d，端口 %d），%s区（area: %s），共 %d 个点位\n"
        "# count 是本区生成点位数量（地址从 0 起），points 只写覆盖配置的点位；\n"
        "# 不含设备参数和其他区的点位。\n"
        "# 导入点位：在从站点位区点「导入点位」，导入到当前从站；这个区的点位\n"
        "# 以导入文件为准（先删现有本区点位再导入），其他区点位不动。\n"
        "# value 初始值；writable 主站可写（false=只读）；decimals 小数点；unit 工程单位；\n"
        "# behavior: static 固定 / toggle 翻转 / increment 自增 / decrement 自减 /\n"
        "#   random 随机 / sine 正弦，非固定写 {kind, interval_sec, step, min, max}\n"
        % (slave["name"], slave["unitId"], slave["port"],
           AREA_LABEL[area], area, slave[COUNT_KEY[area]]))
    doc = {"export_kind": "points", "device_name": slave["name"], "area": area,
           "count": slave[COUNT_KEY[area]],
           "points": [point_to_yaml(p) for p in own]}
    return header + yaml_dump(doc)


def parse_slave_points_yaml_full(text, default_area=None, allow_device=False):
    """从站本区点位 YAML -> (点位列表, 文件涉及的区集合)。

    语义与主站本区导入一致：区集合含顶层 area（points 为空也可清空该区），
    每条点位自带 area 也计入。整文件严格校验，失败抛 ValueError，
    调用方不得写配置。点位字段：area/address/name/value/writable/
    decimals/unit/behavior（kind/interval_sec/step/min/max）。
    返回的点位不带 id/slaveId，由调用方补。
    """
    if default_area is not None and default_area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    doc = yaml_load(text)
    if not allow_device:
        _reject_wrong_kind(doc, "points")
    items = None
    doc_area = None
    if isinstance(doc, list):
        items = doc
    elif isinstance(doc, dict):
        doc_area = _pick(doc, "area", "区")
        for key in ("points", "items", "点位"):
            if isinstance(doc.get(key), list):
                items = doc[key]
                break
        if items is None and isinstance(doc.get("device"), dict):
            device = doc["device"]
            doc_area = doc_area if doc_area is not None else _pick(device, "area", "区")
            if isinstance(device.get("points"), list):
                items = device["points"]
        if items is None and _pick(doc, "address", "addr", "地址") is not None:
            items = [doc]
    if items is None:
        raise ValueError("没找到点位列表。YAML 应该像导出的那样有 points: 列表，"
                         "每条写 area / address / name / value / writable / behavior。")
    top_area = _area_from_raw(doc_area, default_area)
    entries = []
    areas = {top_area} if top_area else set()
    seen = set()
    kinds = ("static", "increment", "decrement", "random", "toggle", "sine")
    for idx, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise ValueError("第 %d 条点位不是对象，应该写 address / name 等字段。" % idx)
        area = _area_from_raw(_pick(raw, "area", "区"), top_area)
        if not area:
            raise ValueError("第 %d 条点位没写 area，也没有当前区可套用。" % idx)
        address_raw = _pick(raw, "address", "addr", "地址")
        if address_raw is None:
            raise ValueError("第 %d 条点位缺 address（地址）。" % idx)
        address = _strict_int(address_raw, "第 %d 条点位 address" % idx, 0, 65535)
        if (area, address) in seen:
            raise ValueError("点位重复：%s 地址 %d 写了两次。"
                             % (AREA_LABEL[area], address))
        seen.add((area, address))
        bit = area in BIT_AREAS
        value_raw = _pick(raw, "value", "值")
        value = 0 if value_raw is None else _strict_int(
            value_raw, "第 %d 条点位 value" % idx, 0, 1 if bit else 65535)
        writable_raw = raw.get("writable", True)
        if isinstance(writable_raw, str):
            writable = writable_raw.strip().lower() not in ("false", "0", "no", "只读")
        else:
            writable = writable_raw is not False and writable_raw != 0
        dec_raw = _pick(raw, "decimals", "decimal_places", "小数点")
        decimals = 0 if dec_raw is None else _strict_int(
            dec_raw, "第 %d 条点位 decimals" % idx, 0, 6)
        unit_raw = _pick(raw, "unit", "单位")
        unit = unit_raw.strip()[:16] if isinstance(unit_raw, str) else ""
        if bit:
            decimals, unit = 0, ""
        behavior = _behavior_from_yaml(raw.get("behavior"))
        kind_raw = str(behavior.get("kind", "static"))
        kind = (BEHAVIOR_ALIASES.get(kind_raw.lower())
                or BEHAVIOR_ALIASES.get(kind_raw))
        if kind not in kinds:
            raise ValueError("第 %d 条点位 behavior.kind「%s」看不懂，只能是 static 固定 / "
                             "toggle 翻转 / increment 自增 / decrement 自减 / "
                             "random 随机 / sine 正弦。" % (idx, kind_raw))
        if bit and kind not in ("static", "toggle"):
            raise ValueError("第 %d 条点位是%s（位区），behavior 只能是 static 固定或 "
                             "toggle 翻转。" % (idx, AREA_LABEL[area]))
        interval_raw = behavior.get("intervalSec", 5)
        if isinstance(interval_raw, bool) or not isinstance(interval_raw, (int, float)) \
                or not (0.2 <= interval_raw <= 86400):
            raise ValueError("第 %d 条点位 behavior.interval_sec 要在 0.2~86400。" % idx)
        step = _strict_int(behavior.get("step", 1),
                           "第 %d 条点位 behavior.step" % idx, 1, 65535)
        bmin = _strict_int(behavior.get("min", 0),
                           "第 %d 条点位 behavior.min" % idx, 0, 65535)
        bmax = _strict_int(behavior.get("max", 100),
                           "第 %d 条点位 behavior.max" % idx, 0, 65535)
        if bmin > bmax:
            raise ValueError("第 %d 条点位 behavior.min 不能大于 max。" % idx)
        name_raw = _pick(raw, "name", "名称")
        name = "" if name_raw is None else str(name_raw).strip()[:60]
        areas.add(area)
        entries.append({
            "area": area, "address": address, "name": name, "value": value,
            "writable": writable, "decimals": decimals, "unit": unit,
            "behavior": {"kind": kind, "intervalSec": interval_raw,
                         "step": step, "min": bmin, "max": bmax},
        })
    return entries, areas


def parse_slave_template_points(text):
    """点位模板 YAML -> (覆盖点位列表, counts 生成数量)。

    模板两种写法都认：整台从站设备 YAML（device: 下带 counts + points，
    设备名/Unit/端口/协议以新建表单为准），或只有 points: 列表。
    counts 决定每区生成多少个点位（地址从 0 起连续、默认属性），
    points 覆盖同区同地址点位的名称/模拟行为/小数/单位等配置。
    存储不展开：配置只存 counts + 覆盖点位，界面按 counts 展示全部地址。
    """
    entries, _areas = parse_slave_points_yaml_full(text, default_area=None,
                                                   allow_device=True)
    doc = yaml_load(text)
    root = doc if isinstance(doc, dict) else {}
    device = root.get("device") if isinstance(root.get("device"), dict) else root
    counts_raw = device.get("counts") if isinstance(device.get("counts"), dict) else {}
    counts = {}
    for area in AREAS:
        v = counts_raw.get(area, 0)
        counts[area] = _strict_int(v, "模板 counts.%s" % area, 0, 65536)
    if not entries and not any(counts.values()):
        raise ValueError("模板里没有点位（counts 全为 0 且 points 为空）。")
    return entries, counts


def slave_points_yaml_count(text):
    """从站点位文件顶层 count（本区生成数量）；没写返回 None。"""
    doc = yaml_load(text)
    if isinstance(doc, dict) and doc.get("count") is not None:
        return _strict_int(doc["count"], "count（本区生成点位数量）", 0, 65536)
    return None
