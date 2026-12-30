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


def point_to_yaml(p):
    out = {"area": p["area"], "address": p["address"], "name": p.get("name", ""),
           "value": p.get("value", 0), "writable": bool(p.get("writable", True))}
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


def slave_all_points(slave, points):
    """从站全部点位：四区数量范围内的每个地址 + 范围外已定义点位。

    界面卡片就是这样构成的（范围内未定义的地址也是一张卡片），
    导出必须和卡片一致，不能只导出已定义的那几个。
    """
    defined = {(p["area"], p["address"]): p for p in points
               if p["slaveId"] == slave["id"]}
    out = []
    for area in AREAS:
        addrs = set(range(slave[COUNT_KEY[area]]))
        addrs.update(addr for (a, addr) in defined if a == area)
        for addr in sorted(addrs):
            p = defined.get((area, addr))
            out.append(p if p is not None else {
                "area": area, "address": addr, "name": "", "value": 0,
                "writable": True,
                "behavior": {"kind": "static", "intervalSec": 5, "step": 1,
                             "min": 0, "max": 100}})
    return out


def master_all_points(master, area=None):
    """主站全部点位设置：每区扫描范围内的每个地址 + 范围外已设置点位。

    界面卡片就是这样构成的（扫描范围内没单独设置的地址也是一张卡片），
    导出必须和卡片一致，不能只导出 watch 里已设置的那几个——
    否则看起来像只导出了当前区、且点位不全。
    area 不为 None 时只返回该区（本区点位导出）。
    """
    watch = {(w["area"], w["address"]): w for w in master.get("watch", [])}
    out = []
    for a in AREAS:
        if area is not None and a != area:
            continue
        scan = master["scan"][a]
        addrs = set(range(scan["start"], scan["start"] + scan["count"]))
        addrs.update(addr for (wa, addr) in watch if wa == a)
        for addr in sorted(addrs):
            w = watch.get((a, addr))
            out.append(w if w is not None else {
                "area": a, "address": addr, "name": "", "pollIntervalMs": 0,
                "decimals": 0, "unit": ""})
    return out


def _area_counts_text(items):
    counts = {}
    for it in items:
        counts[it["area"]] = counts.get(it["area"], 0) + 1
    return "、".join("%s %d 个" % (AREA_LABEL[a], counts.get(a, 0)) for a in AREAS)


def slave_to_yaml(slave, points, expand_points=False):
    # expand_points=True 只用于导出（全部点位）；持久化配置保持只存已定义点位，
    # 否则 counts 很大时配置文件会被未定义地址撑爆。
    own = (slave_all_points(slave, points) if expand_points
           else [p for p in points if p["slaveId"] == slave["id"]])
    own = sorted(own, key=lambda p: (AREAS.index(p["area"]), p["address"]))
    return {
        "type": "slave",
        "id": slave["id"],
        "name": slave["name"],
        "unit_id": slave["unitId"],
        "port": slave["port"],
        "protocol": slave["protocol"],
        "counts": {"coil": slave["coilCount"], "discrete": slave["discreteCount"],
                   "holding": slave["holdingCount"], "input": slave["inputCount"]},
        "points": [point_to_yaml(p) for p in own],
    }


def master_to_yaml(m, expand_points=False):
    # expand_points=True 只用于导出（四区全部点位）；持久化配置保持只存
    # watch 已设置点位，否则扫描范围内的默认点位会撑爆配置文件。
    timeout = m.get("timeoutSec", 3)
    if float(timeout).is_integer():
        timeout = int(timeout)
    return {
        "type": "master",
        "id": m["id"],
        "name": m["name"],
        "host": m["host"],
        "port": m["port"],
        "unit_id": m["unitId"],
        "protocol": m["protocol"],
        "timeout_sec": timeout,
        "poll_interval_ms": m.get("pollIntervalMs", 0),
        "scan": {a: {"start": m["scan"][a]["start"], "count": m["scan"][a]["count"]}
                 for a in AREAS},
        "watch": [{"area": w["area"], "address": w["address"], "name": w.get("name", ""),
                   "poll_interval_ms": w.get("pollIntervalMs", 0),
                   "decimals": w.get("decimals", 0),
                   "unit": w.get("unit", "")}
                  for w in (master_all_points(m) if expand_points
                            else m.get("watch", []))],
    }


def config_to_yaml(cfg, expand_points=False):
    # 导出全部设备时 expand_points=True（每台设备四区全部点位）；
    # 写持久化配置文件时保持 False，只存已定义/已设置点位。
    doc = {
        "web_port": cfg["webPort"],
        "slaves": [slave_to_yaml(s, cfg["points"], expand_points)
                   for s in cfg["slaves"]],
        "masters": [master_to_yaml(m, expand_points) for m in cfg["masters"]],
        "ui": {"slave_id": cfg["ui"]["slaveId"], "master_id": cfg["ui"]["masterId"],
               "area": cfg["ui"]["area"]},
    }
    return YAML_HEADER + yaml_dump(doc)


def device_to_yaml(slave, points):
    own = slave_all_points(slave, points)
    header = ("# 设备导出：%s（Unit ID %d，端口 %d），含全部四个区的全部点位（%s）\n"
              "# 在「添加设备」里选从站，粘贴或导入这个文件，就能把这台设备加回来；\n"
              "# 导入到已有设备时点位以导入文件为准，文件里没有的点位会被删除。\n"
              % (slave["name"], slave["unitId"], slave["port"],
                 _area_counts_text(own)))
    return header + yaml_dump({"device": slave_to_yaml(slave, points, True)})


def masters_to_yaml(masters):
    header = ("# 主站调试连接导出（YAML）：含扫描范围、轮询间隔和点位设置\n"
              "# poll_interval_ms: 开始轮询间隔（毫秒，默认 0）；点位 poll_interval_ms 没设/为 0 时按它，两者都为 0 该点位不轮询\n")
    return header + yaml_dump({"masters": [master_to_yaml(m, True)
                                            for m in masters]})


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
        "protocol": s.get("protocol", "tcp"),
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
    watch = []
    if isinstance(m.get("watch"), list):
        for w in m["watch"]:
            if not isinstance(w, dict):
                continue
            area_raw = str(w.get("area", ""))
            area = AREA_ALIASES.get(area_raw.lower()) or AREA_ALIASES.get(area_raw)
            if not area:
                continue
            watch.append({"id": w["id"] if isinstance(w.get("id"), str) else "watch-" + "".join(
                              random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
                          "area": area, "address": w.get("address", 0),
                          "name": w.get("name", ""),
                          "pollIntervalMs": _pick(w, "poll_interval_ms", "pollIntervalMs") or 0,
                          # 旧配置的 enabled/watch_enabled 兼容读取但忽略：不再有监视开关
                          "decimals": _pick(w, "decimals", "decimal_places", "小数点") or 0,
                          "unit": w.get("unit", "")})
    return {
        "id": m["id"] if isinstance(m.get("id"), str) and m["id"] else "master-" + "".join(
            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
        "name": m.get("name", "未命名连接"),
        "host": m.get("host", "127.0.0.1"),
        "port": m.get("port", 502),
        "unitId": _pick(m, "unit_id", "unitId", "unit") if _pick(m, "unit_id", "unitId", "unit") is not None else 1,
        "protocol": m.get("protocol", "tcp"),
        "timeoutSec": _pick(m, "timeout_sec", "timeoutSec") or 3,
        "pollIntervalMs": (_pick(m, "poll_interval_ms", "pollIntervalMs")
                           if _pick(m, "poll_interval_ms", "pollIntervalMs") is not None else 0),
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
    slave_raw = _pick(root, "device", "slave")
    if slave_raw is None and isinstance(root.get("slaves"), list):
        if len(root["slaves"]) != 1:
            raise ValueError("这个 YAML 里有 %d 个从站；添加单个设备请只保留一个，或用顶部「导入」整份配置。"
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
        raise ValueError("没找到连接定义。YAML 应该有 masters: 列表，或单个连接的 name / host / port / unit_id。")
    for m in items:
        mr = m if isinstance(m, dict) else {}
        host = str(mr.get("host", "")).strip()
        if not host or re.search(r"\s", host):
            raise ValueError("每个连接都要有 host（IP/主机名，不能带空格）。")
        port = mr.get("port", 502)
        if not isinstance(port, (int, float)) or not (1 <= port <= 65535):
            raise ValueError("连接 port 要在 1~65535。")
        unit_id = _pick(mr, "unit_id", "unitId", "unit")
        unit_id = 1 if unit_id is None else unit_id
        if not isinstance(unit_id, (int, float)) or not (0 <= unit_id <= 247):
            raise ValueError("连接 unit_id 要在 0~247。")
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
        return config_from_document(yaml_load(trimmed))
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
        raise ValueError("没读到有效内容。整份配置请用 YAML（slaves: 列表）；CSV 每行至少要有 area,address,name,value。")
    return sanitize_config({"version": 1, "webPort": 8080,
                            "slaves": list(slave_map.values()), "points": points})


def master_device_to_yaml(master):
    """单个主站设备导出 YAML（添加设备选主站时可粘贴/导入回来）。

    watch 含全部四个区的全部点位（每区扫描范围内每个地址 + 范围外
    已设置点位），与当前选中的区无关。
    """
    own = master_all_points(master)
    header = ("# 主站设备导出：%s（%s:%d，Unit ID %d），含全部四个区的全部点位（%s）\n"
              "# 在「添加设备」里选主站，粘贴或导入这个文件，就能把这台设备加回来；\n"
              "# 导入到已有设备时点位以导入文件为准，文件里没有的区/点位会被删除。\n"
              % (master["name"], master["host"], master["port"], master["unitId"],
                 _area_counts_text(own)))
    return header + yaml_dump({"device": master_to_yaml(master, True)})


def parse_master_yaml(text):
    """Single master-device YAML -> master dict. Strict range checks."""
    doc = yaml_load(text)
    root = doc if isinstance(doc, dict) else {}
    raw = _pick(root, "device", "master")
    if raw is None and isinstance(root.get("masters"), list):
        if len(root["masters"]) != 1:
            raise ValueError("这个 YAML 里有 %d 个主站；添加单个设备请只保留一个，或用顶部「导入全部设备」导入整份配置。"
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
    unit_id = _pick(m, "unit_id", "unitId", "unit")
    unit_id = 1 if unit_id is None else unit_id
    if not isinstance(unit_id, (int, float)) or int(unit_id) != unit_id or not (0 <= unit_id <= 247):
        raise ValueError("unit_id（要连接的站号）要在 0~247。")
    if m.get("protocol", "tcp") not in ("tcp", "rtu"):
        raise ValueError("protocol 只能是 tcp（标准 Modbus TCP）或 rtu（TCP 转 RTU）。")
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
        address = _strict_int(address_raw, "watch 第 %d 条点位 address" % idx,
                              0, 65535)
        if (area, address) in seen:
            raise ValueError("点位重复：%s 地址 %d 写了两次。"
                             % (AREA_LABEL[area], address))
        seen.add((area, address))
        poll_raw = _pick(w, "poll_interval_ms", "pollIntervalMs")
        if poll_raw is not None:
            _strict_int(poll_raw, "watch 第 %d 条点位 poll_interval_ms" % idx,
                        0, 3600000)
        dec_raw = _pick(w, "decimals", "decimal_places", "小数点")
        if dec_raw is not None:
            _strict_int(dec_raw, "watch 第 %d 条点位 decimals" % idx, 0, 6)
    return sanitize_master(_master_from_yaml(m), set())


def master_area_points_to_yaml(master, area):
    """只导出一台主站设备、一个区的全部点位（扫描范围 + 范围外已设置）。

    导入导出层级：顶部=全部设备，设备详情=本设备（含四区全部点位），
    主站调试=当前主站当前选中区的全部点位。
    """
    if area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    # 本区全部点位：扫描范围内每个地址 + 范围外已设置点位，和卡片一致
    own = master_all_points(master, area)
    header = (
        "# 主站本区点位导出：设备「%s」（%s:%d，Unit ID %d），%s区（area: %s），共 %d 个点位\n"
        "# 只含这个区的全部点位，不含设备连接参数、扫描范围和其他区的点位。\n"
        "# 导入：在主站调试点「导入点位 YAML」，导入到当前主站设备；这个区的点位\n"
        "# 以导入文件为准（先删现有本区点位再导入），其他区点位不动。\n"
        "# poll_interval_ms 轮询间隔（0=按开始轮询间隔，都为 0 不轮询）；decimals 小数点位数；unit 单位\n"
        % (master["name"], master["host"], master["port"], master["unitId"],
           AREA_LABEL[area], area, len(own)))
    doc = {
        "device_name": master["name"],
        "area": area,
        "points": [{"address": w["address"], "name": w.get("name", ""),
                    "poll_interval_ms": w.get("pollIntervalMs", 0),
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


def parse_master_points_yaml(text, default_area=None):
    entries, _areas = parse_master_points_yaml_full(text, default_area)
    return entries


def parse_master_points_yaml_full(text, default_area=None):
    """主站本区点位 YAML -> (点位设置列表, 文件涉及的区集合)。

    区集合含顶层 area（即使 points 为空），导入替换时据此清空该区；
    每条点位自带的 area 也计入。内部 watch 字段，无 id。

    容忍别名：points/watch、address/addr、poll_interval_ms/pollIntervalMs/
    interval_ms、decimals/decimal_places、中文区名等。每条点位可自带 area，
    没写用顶层 area，再没写用 default_area（当前选中区）。
    校验失败抛 ValueError，调用方不得写配置。
    """
    if default_area is not None and default_area not in AREAS:
        raise ValueError("area 只能是 coil / discrete / holding / input。")
    doc = yaml_load(text)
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
                         "每条写 address / name / poll_interval_ms / decimals / unit。")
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
        address = _strict_int(address_raw, "第 %d 条点位 address" % idx, 0, 65535)
        key = (area, address)
        if key in seen:
            raise ValueError("点位重复：%s 地址 %d 写了两次。" % (AREA_LABEL[area], address))
        seen.add(key)
        poll_raw = _pick(raw, "poll_interval_ms", "pollIntervalMs", "interval_ms",
                         "interval", "轮询间隔")
        poll = 0 if poll_raw is None else _strict_int(
            poll_raw, "第 %d 条点位 poll_interval_ms" % idx, 0, 3600000)
        dec_raw = _pick(raw, "decimals", "decimal_places", "decimal", "小数点")
        decimals = 0 if dec_raw is None else _strict_int(
            dec_raw, "第 %d 条点位 decimals" % idx, 0, 6)
        name_raw = _pick(raw, "name", "名称")
        unit_raw = _pick(raw, "unit", "单位")
        name = "" if name_raw is None else str(name_raw).strip()[:60]
        unit = "" if unit_raw is None else str(unit_raw).strip()[:16]
        if area in BIT_AREAS:
            # 位区（线圈/离散输入）没有小数点和单位，和编辑弹窗一致
            decimals, unit = 0, ""
        areas.add(area)
        entries.append({"area": area, "address": address, "name": name,
                        "pollIntervalMs": poll, "decimals": decimals, "unit": unit})
    return entries, areas
