"""配置模型：默认值、清洗校验（sanitize）。"""
import math
import random
import re

from ..constants import AREAS, BIT_AREAS, COUNT_KEY, MASTER_WRITABLE


def _safe_id(v, seen):
    if isinstance(v, str):
        cleaned = re.sub(r"[^A-Za-z0-9_-]", "-", v)[:64]
    else:
        cleaned = ""
    if not cleaned:
        cleaned = "id-" + "".join(random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
    base = cleaned
    n = 2
    while cleaned in seen:
        cleaned = "%s-%d" % (base, n)
        n += 1
    seen.add(cleaned)
    return cleaned


def _safe_name(v, fallback):
    if not isinstance(v, str):
        return fallback
    cleaned = re.sub(r'[\r\n"]', " ", v).strip()[:60]
    return cleaned or fallback


def _num(v, fallback, lo, hi):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(n):
        return fallback
    return min(hi, max(lo, n))


def _cmd_ms(obj):
    """设备级指令发送间隔 ms：每发一条指令等待该毫秒才发下一条
    （总线节流），0=不等待。旧字段迁移：pollIntervalMs 直接作 ms，
    pollIntervalSec 秒乘 1000。"""
    if isinstance(obj, dict):
        for key in ("cmdIntervalMs", "commandIntervalMs", "pollIntervalMs"):
            if obj.get(key) is not None:
                return int(round(_num(obj.get(key), 0, 0, 3600000)))
        if obj.get("pollIntervalSec") is not None:
            return int(round(_num(obj.get("pollIntervalSec"), 0, 0, 3600) * 1000))
    return 0


def _collect_sec(obj):
    """点位级采集间隔 s：多久采集一次，最小 0.1s，0=只采集一次。
    旧字段迁移：pollIntervalSec 保持秒，pollIntervalMs 除以 1000 转秒。
    配置文件加载时小于 0.1 的正数按 0.1（不让旧配置打不开）；
    界面/YAML 导入严格校验报错。"""
    value = None
    if isinstance(obj, dict):
        if obj.get("collectIntervalSec") is not None:
            value = _num(obj.get("collectIntervalSec"), 0, 0, 3600)
        elif obj.get("pollIntervalSec") is not None:
            value = _num(obj.get("pollIntervalSec"), 0, 0, 3600)
        elif obj.get("pollIntervalMs") is not None:
            value = _num(obj.get("pollIntervalMs"), 0, 0, 3600000) / 1000.0
    if not value:
        return 0
    return round(max(0.1, value), 3)


def default_scan():
    return {"coil": {"start": 0, "count": 24}, "discrete": {"start": 0, "count": 16},
            "holding": {"start": 0, "count": 20}, "input": {"start": 0, "count": 20}}


def default_master():
    # 主站设备本身不带 Unit ID：Unit 在点位上（1!10001 写法），
    # defaultUnitId 只是新增点位/手动发送时的默认站号。
    return {"id": "master-1", "name": "本机从站", "host": "127.0.0.1", "port": 502,
            "defaultUnitId": 1, "protocol": "tcp", "timeoutSec": 3, "cmdIntervalMs": 0,
            "autoConnect": False,
            "scan": default_scan(),
            "watch": [{"id": "watch-1", "area": "holding", "unitId": 1, "address": 10,
                       "name": "产量计数器", "collectIntervalSec": 0},
                      {"id": "watch-2", "area": "coil", "unitId": 1, "address": 3,
                       "name": "报警灯", "collectIntervalSec": 0.5}]}


def sanitize_master(m, seen_ids):
    host = m.get("host") if isinstance(m.get("host"), str) else ""
    host = re.sub(r'[\s"\']', "", host)[:255] or "127.0.0.1"
    scan_raw = m.get("scan") if isinstance(m.get("scan"), dict) else {}
    scan = default_scan()
    for area in AREAS:
        sr = scan_raw.get(area) if isinstance(scan_raw.get(area), dict) else {}
        max_count = 2000 if area in BIT_AREAS else 125
        scan[area] = {
            "start": int(round(_num(sr.get("start"), scan[area]["start"], 0, 65535))),
            "count": int(round(_num(sr.get("count"), scan[area]["count"], 1, max_count))),
        }
    # 旧配置主站设备上的 unitId 迁移：作为点位默认站号，
    # 旧点位没写 unitId 的都归到这个站号，不丢设置。
    legacy_unit = m.get("unitId", m.get("defaultUnitId", 1))
    default_unit = int(round(_num(legacy_unit, 1, 0, 247)))
    watch = []
    seen_watch = set()
    seen_watch_ids = set()
    if isinstance(m.get("watch"), list):
        for w in m["watch"]:
            if not isinstance(w, dict) or w.get("area") not in AREAS:
                continue
            address = int(round(_num(w.get("address"), 0, 0, 65535)))
            unit_id = int(round(_num(w.get("unitId"), default_unit, 0, 247)))
            key = (unit_id, w["area"], address)
            if key in seen_watch:
                continue
            seen_watch.add(key)
            watch.append({
                "id": _safe_id(w.get("id"), seen_watch_ids),
                "area": w["area"],
                "unitId": unit_id,
                "address": address,
                "name": _safe_name(w.get("name"), ""),
                "collectIntervalSec": _collect_sec(w),
                # 小数点：显示值 = 原始值 / 10^decimals（如 250 -> 25.0），写入反算
                "decimals": int(round(_num(w.get("decimals"), 0, 0, 6))),
                "unit": _safe_name(w.get("unit"), "")[:16],
            })
    return {
        "id": _safe_id(m.get("id"), seen_ids),
        "name": _safe_name(m.get("name"), "未命名连接"),
        "host": host,
        "port": int(round(_num(m.get("port"), 502, 1, 65535))),
        # 新增点位/手动发送的默认站号（旧设备 unitId 迁移到这里）
        "defaultUnitId": default_unit,
        "protocol": "rtu" if m.get("protocol") == "rtu" else "tcp",
        "timeoutSec": _num(m.get("timeoutSec"), 3, 0.5, 30),
        # 设备指令发送间隔 ms：每发一条指令等待该毫秒才发下一条，
        # 0=不等待（与点位采集间隔是两个概念）。旧字段自动迁移。
        "cmdIntervalMs": _cmd_ms(m),
        # 是否自动连接：开启后启动系统就自动连接设备，并且开始按配置轮询（默认关）
        "autoConnect": m.get("autoConnect") is True,
        "scan": scan,
        "watch": watch,
    }


def sanitize_config(raw):
    """Validate + normalize an internal config document. Raises ValueError
    with a user-readable message. Mirrors the Space UI rules."""
    if not isinstance(raw, dict):
        raise ValueError("配置不是有效的对象")
    if not isinstance(raw.get("slaves"), list) or not isinstance(raw.get("points"), list):
        raise ValueError("配置缺少 slaves / points 数组")
    slaves = []
    id_map = {}
    seen_ids = set()
    seen_unit_port = set()
    port_protocol = {}
    for s in raw["slaves"]:
        if not isinstance(s, dict):
            continue
        unit_id = int(round(_num(s.get("unitId"), 1, 1, 247)))
        port = int(round(_num(s.get("port"), 502, 1, 65535)))
        # 添加从站默认协议：Modbus RTU 和 TCP 双协议
        protocol = s.get("protocol") if s.get("protocol") in ("tcp", "rtu", "both") else "both"
        if (port, unit_id) in seen_unit_port:
            continue
        # 同端口可混 tcp/rtu/both：端口自动按双协议识别帧格式
        seen_unit_port.add((port, unit_id))
        port_protocol[port] = protocol
        clean_id = _safe_id(s.get("id"), seen_ids)
        if isinstance(s.get("id"), str):
            id_map[s["id"]] = clean_id
        slaves.append({
            "id": clean_id,
            "name": _safe_name(s.get("name"), "未命名从站"),
            "unitId": unit_id,
            "port": port,
            "protocol": protocol,
            # RTU 是否校验 CRC（默认校验；关掉后 CRC 不对的帧也应答，
            # 应答帧 CRC 仍正常计算）。TCP 模式不受影响。
            "rtuCrcCheck": s.get("rtuCrcCheck") is not False,
            # 是否自动启动监听：默认开（保持原有行为，启动即监听）；
            # 关掉的从站不监听端口，直到改回开启并保存。
            "autoStart": s.get("autoStart") is not False,
            "coilCount": int(round(_num(s.get("coilCount"), 0, 0, 65536))),
            "discreteCount": int(round(_num(s.get("discreteCount"), 0, 0, 65536))),
            "holdingCount": int(round(_num(s.get("holdingCount"), 0, 0, 65536))),
            "inputCount": int(round(_num(s.get("inputCount"), 0, 0, 65536))),
        })
    # 允许一个从站都没有：用户可以把从站全部删除，之后再添加；
    # 点位在下面按 slaveId 过滤，没有从站时自然为空。
    slave_by_id = {s["id"]: s for s in slaves}
    kinds = ("static", "increment", "decrement", "random", "toggle", "sine")
    seen_points = set()
    seen_point_ids = set()
    points = []
    for p in raw["points"]:
        if not isinstance(p, dict):
            continue
        area = p.get("area")
        slave_id = id_map.get(p.get("slaveId"), p.get("slaveId"))
        if area not in AREAS or slave_id not in slave_by_id:
            continue
        slave = slave_by_id[slave_id]
        address = int(round(_num(p.get("address"), 0, 0, 65535)))
        # counts 只是地址范围：已定义点位超出范围时自动扩，绝不丢点位
        if slave[COUNT_KEY[area]] <= address:
            slave[COUNT_KEY[area]] = address + 1
        key = (slave_id, area, address)
        if key in seen_points:
            continue
        seen_points.add(key)
        b = p.get("behavior") if isinstance(p.get("behavior"), dict) else {}
        kind = b.get("kind") if b.get("kind") in kinds else "static"
        bit = area in BIT_AREAS
        if bit and kind not in ("static", "toggle"):
            kind = "toggle"
        value = _num(p.get("value"), 0, 0, 1 if bit else 65535)
        points.append({
            "id": _safe_id(p.get("id"), seen_point_ids),
            "slaveId": slave_id,
            "area": area,
            "address": address,
            "name": _safe_name(p.get("name"), ""),
            "value": (1 if value else 0) if bit else int(round(value)),
            "writable": (p.get("writable") is not False) if MASTER_WRITABLE[area] else False,
            # 小数点/工程单位（寄存器区）：显示值 = 原始值 / 10^decimals
            "decimals": 0 if bit else int(round(_num(p.get("decimals"), 0, 0, 6))),
            "unit": "" if bit else _safe_name(p.get("unit"), "")[:16],
            "behavior": {
                "kind": kind,
                "intervalSec": _num(b.get("intervalSec"), 5, 0.2, 86400),
                "step": max(1, int(round(_num(b.get("step"), 1, 1, 65535)))),
                "min": int(round(_num(b.get("min"), 0, 0, 65535))),
                "max": int(round(_num(b.get("max"), 100, 0, 65535))),
            },
        })
    points.sort(key=lambda p: (AREAS.index(p["area"]), p["address"]))
    if not isinstance(raw.get("masters"), list):
        masters = [default_master()]
    else:
        masters = []
        seen_master_ids = set()
        for m in raw["masters"]:
            if isinstance(m, dict):
                masters.append(sanitize_master(m, seen_master_ids))
    ui_raw = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    ui = {
        "slaveId": ui_raw.get("slaveId") if ui_raw.get("slaveId") in slave_by_id else (slaves[0]["id"] if slaves else ""),
        "masterId": ui_raw.get("masterId") if any(m["id"] == ui_raw.get("masterId") for m in masters)
                    else (masters[0]["id"] if masters else ""),
        "area": ui_raw.get("area") if ui_raw.get("area") in AREAS else "coil",
    }
    return {
        "version": 1,
        "webPort": int(round(_num(raw.get("webPort"), 8080, 1, 65535))),
        "slaves": slaves,
        "points": points,
        "masters": masters,
        "ui": ui,
    }


# ------------------------------------------------- YAML schema (snake_case)

YAML_HEADER = (
    "# Modbus 调试工具备份文件（整份配置：所有主站、从站及点位）\n"
    "# 恢复：在网页顶部点「恢复」，导入这个文件会替换当前全部配置。\n"
    "# export_kind: backup=备份 / device=单设备（包含点位）/ points=点位，三种文件不要混导。\n"
    "# protocol: tcp=标准 Modbus TCP，rtu=TCP 转 RTU，both=同一端口同时支持两种（从站）；area: coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器\n"
    "# behavior: static 固定 / increment 自增 / decrement 自减 / random 随机 / toggle 翻转 / sine 正弦\n"
)

AREA_ALIASES = {
    "coil": "coil", "coils": "coil", "线圈": "coil",
    "discrete": "discrete", "di": "discrete", "离散输入": "discrete", "离散": "discrete",
    "holding": "holding", "hr": "holding", "保持寄存器": "holding", "保持": "holding",
    "input": "input", "ir": "input", "输入寄存器": "input", "输入": "input",
}
BEHAVIOR_ALIASES = {
    "static": "static", "固定": "static", "固定值": "static",
    "increment": "increment", "inc": "increment", "自增": "increment", "自增加": "increment",
    "decrement": "decrement", "dec": "decrement", "自减": "decrement",
    "random": "random", "随机": "random",
    "toggle": "toggle", "翻转": "toggle",
    "sine": "sine", "正弦": "sine",
}
