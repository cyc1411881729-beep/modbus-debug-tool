#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Modbus 本地调试工具（由「Python Modbus 从站模拟器」空间生成，FastAPI 重构版）

安装与运行：
    pip install fastapi uvicorn
    python3 modbus_sim.py

Windows 上把 python3 换成 python。网页和接口全部由 FastAPI 提供（接口文档
在 http://localhost:8080/docs ），没装依赖时程序会打印安装命令并退出，
不再有内置服务器兜底。可选装 pyyaml（pip install pyyaml）用完整 YAML 解析；
不装也能用程序内置的 YAML 子集解析器读写配置。

启动后浏览器打开 http://localhost:8080 ，界面和空间里一样：
  * 添加/编辑从站用 YAML 编辑：可粘贴、导入 .yaml 文件；单个设备可导出 YAML
  * 整份配置、主站连接都可 YAML 导入/导出；配置保存在程序旁边的
    modbus_config.yaml，下次运行自动加载（旧 modbus_config.json 自动迁移）
  * 主站调试有 slaveCard 四区扫描：线圈/离散输入/保持寄存器/输入寄存器
    各设起始地址和扫描数量；可设全局轮询间隔，指定点位（监视点位）各自
    设间隔；扫描/轮询/监视点设置随连接保存，界面选择也保存
  * 日志按从站/主站连接分开看（点哪个从站看哪个的日志），显示时间差 Δ；
    主站上下线、请求/响应报文、写入、异常、配置变更都记录，也写
    modbus_sim.log
  * 协议可选标准 Modbus TCP 或 TCP 转 RTU（RTU over TCP，带 CRC）；
    功能码 FC01/02/03/04 读，FC05/06/15/16 写；只读点位主站写不进去，
    批量写碰到只读点整批不生效；Unit ID=0 广播写不回包
  * 502 是特权端口，Linux/macOS 上若报 Permission denied，改用 1502 等高端口
    或用 sudo 运行；Windows 一般没这个问题

可选参数：
    python3 modbus_sim.py --host 0.0.0.0 --web-port 8080
    python3 modbus_sim.py --config 路径/modbus_config.yaml --log-file 路径/modbus_sim.log
    python3 modbus_sim.py --no-web        # 不开网页，只跑从站（不需要 FastAPI）

当前嵌入的从站配置（首次运行写入 modbus_config.yaml，之后以该文件为准）：
#   1号从站 · 产线  Unit ID=1  端口=502  协议=标准TCP  线圈=24 离散=16 保持=1000 输入=100
#   2号从站 · 泵站  Unit ID=2  端口=502  协议=标准TCP  线圈=16 离散=16 保持=256 输入=64
"""

import argparse
import collections
import json
import math
import os
import random
import re
import socket
import struct
import sys
import threading
import time

PROGRAM_VERSION = "2026-12-26-fastapi-yaml1"
CONFIG_JSON = "{\"version\":1,\"webPort\":8080,\"ui\":{\"slaveId\":\"slave-1\",\"masterId\":\"master-1\",\"area\":\"coil\"},\"masters\":[{\"id\":\"master-1\",\"name\":\"本机从站\",\"host\":\"127.0.0.1\",\"port\":502,\"unitId\":1,\"protocol\":\"tcp\",\"timeoutSec\":3,\"pollIntervalMs\":1000,\"scan\":{\"coil\":{\"start\":0,\"count\":24},\"discrete\":{\"start\":0,\"count\":16},\"holding\":{\"start\":0,\"count\":20},\"input\":{\"start\":0,\"count\":20}},\"watch\":[{\"id\":\"watch-1\",\"area\":\"holding\",\"address\":10,\"name\":\"产量计数器\",\"pollIntervalMs\":0},{\"id\":\"watch-2\",\"area\":\"coil\",\"address\":3,\"name\":\"报警灯\",\"pollIntervalMs\":500}]}],\"slaves\":[{\"id\":\"slave-1\",\"name\":\"1号从站 · 产线\",\"unitId\":1,\"port\":502,\"protocol\":\"tcp\",\"coilCount\":24,\"discreteCount\":16,\"holdingCount\":1000,\"inputCount\":100},{\"id\":\"slave-2\",\"name\":\"2号从站 · 泵站\",\"unitId\":2,\"port\":502,\"protocol\":\"tcp\",\"coilCount\":16,\"discreteCount\":16,\"holdingCount\":256,\"inputCount\":64}],\"points\":[{\"id\":\"tupespkm92e\",\"slaveId\":\"slave-1\",\"area\":\"coil\",\"address\":0,\"name\":\"电机启动\",\"value\":1,\"writable\":true,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"hgreeq7m92e\",\"slaveId\":\"slave-1\",\"area\":\"coil\",\"address\":1,\"name\":\"急停状态\",\"value\":0,\"writable\":false,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"b4onylcm92e\",\"slaveId\":\"slave-1\",\"area\":\"coil\",\"address\":2,\"name\":\"风机运行\",\"value\":1,\"writable\":true,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"5ok0tmrm92e\",\"slaveId\":\"slave-1\",\"area\":\"coil\",\"address\":3,\"name\":\"报警灯\",\"value\":0,\"writable\":true,\"behavior\":{\"kind\":\"toggle\",\"intervalSec\":2,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"6uuyl8rm92e\",\"slaveId\":\"slave-1\",\"area\":\"discrete\",\"address\":0,\"name\":\"上限位开关\",\"value\":0,\"writable\":false,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"2ojp66um92e\",\"slaveId\":\"slave-1\",\"area\":\"discrete\",\"address\":1,\"name\":\"下限位开关\",\"value\":1,\"writable\":false,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"4mzqe3vm92e\",\"slaveId\":\"slave-1\",\"area\":\"holding\",\"address\":0,\"name\":\"温度设定值×10\",\"value\":250,\"writable\":true,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"tq1biqjm92e\",\"slaveId\":\"slave-1\",\"area\":\"holding\",\"address\":1,\"name\":\"压力实测×100\",\"value\":320,\"writable\":false,\"behavior\":{\"kind\":\"random\",\"intervalSec\":3,\"step\":1,\"min\":300,\"max\":340}},{\"id\":\"66yf412m92e\",\"slaveId\":\"slave-1\",\"area\":\"holding\",\"address\":10,\"name\":\"产量计数器\",\"value\":0,\"writable\":true,\"behavior\":{\"kind\":\"increment\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"r35nb6dm92e\",\"slaveId\":\"slave-1\",\"area\":\"holding\",\"address\":11,\"name\":\"转速 rpm\",\"value\":1450,\"writable\":false,\"behavior\":{\"kind\":\"sine\",\"intervalSec\":20,\"step\":1,\"min\":1400,\"max\":1500}},{\"id\":\"iwtd0psm92e\",\"slaveId\":\"slave-1\",\"area\":\"input\",\"address\":0,\"name\":\"电流×10 A\",\"value\":85,\"writable\":false,\"behavior\":{\"kind\":\"random\",\"intervalSec\":2,\"step\":1,\"min\":78,\"max\":92}},{\"id\":\"9ecf0t8m92e\",\"slaveId\":\"slave-2\",\"area\":\"coil\",\"address\":0,\"name\":\"水泵启动\",\"value\":0,\"writable\":true,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}},{\"id\":\"gw486mvm92e\",\"slaveId\":\"slave-2\",\"area\":\"holding\",\"address\":0,\"name\":\"液位 mm\",\"value\":1200,\"writable\":false,\"behavior\":{\"kind\":\"decrement\",\"intervalSec\":4,\"step\":5,\"min\":800,\"max\":1600}},{\"id\":\"inmegv0m92e\",\"slaveId\":\"slave-2\",\"area\":\"holding\",\"address\":1,\"name\":\"流量设定\",\"value\":60,\"writable\":true,\"behavior\":{\"kind\":\"static\",\"intervalSec\":5,\"step\":1,\"min\":0,\"max\":100}}]}"
EMBEDDED_CONFIG = json.loads(CONFIG_JSON)

AREAS = ("coil", "discrete", "holding", "input")
COUNT_KEY = {
    "coil": "coilCount",
    "discrete": "discreteCount",
    "holding": "holdingCount",
    "input": "inputCount",
}
AREA_LABEL = {"coil": "线圈", "discrete": "离散输入", "holding": "保持寄存器", "input": "输入寄存器"}
MASTER_WRITABLE = {"coil": True, "discrete": False, "holding": True, "input": False}
BIT_AREAS = {"coil", "discrete"}
LOG_LABEL = {"conn": "连接", "frame": "报文", "write": "写入",
             "error": "异常", "system": "系统", "config": "配置"}
EXCEPTION_TEXT = {
    1: "非法功能码", 2: "非法数据地址（含写只读点位）", 3: "非法数据值",
    4: "从站设备故障", 5: "确认（处理中）", 6: "从站忙", 8: "存储奇偶校验错误",
    10: "网关路径不可用", 11: "网关目标设备无响应",
}
FC_AREA = {1: "coil", 5: "coil", 15: "coil", 2: "discrete",
           3: "holding", 6: "holding", 16: "holding", 4: "input"}
AREA_READ_FC = {"coil": 1, "discrete": 2, "holding": 3, "input": 4}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def hexs(data):
    return " ".join("%02X" % b for b in data)


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


# --------------------------------------------------------------------- logs

class Logger:
    """In-memory ring buffer for the web UI + append-only log file.
    Entries carry slaveId/masterId/port so the UI can show one slave's or
    one master connection's logs, with the time delta between entries."""

    def __init__(self, log_path):
        self.path = log_path
        self.entries = collections.deque(maxlen=3000)
        self.lock = threading.Lock()
        self.next_id = 1
        self.file = None
        if log_path:
            try:
                if os.path.exists(log_path) and os.path.getsize(log_path) > 5 * 1024 * 1024:
                    os.replace(log_path, log_path + ".1")
                self.file = open(log_path, "a", encoding="utf-8")
            except OSError as e:
                print("日志文件打开失败（%s）：%s，只保留网页日志" % (log_path, e), flush=True)

    def log(self, types, msg, hex_text=None, slave_id=None, master_id=None, port=None):
        if isinstance(types, str):
            types = [types]
        now = time.time()
        lt = time.localtime(now)
        entry = {
            "id": 0,
            "ts": int(now * 1000),
            "time": time.strftime("%H:%M:%S", lt) + ".%03d" % int((now % 1) * 1000),
            "types": types,
            "msg": msg,
            "hex": hex_text or "",
            "slaveId": slave_id or "",
            "masterId": master_id or "",
            "port": port or 0,
        }
        with self.lock:
            entry["id"] = self.next_id
            self.next_id += 1
            self.entries.append(entry)
            if self.file:
                try:
                    self.file.write("%s %s [%s] %s%s\n" % (
                        time.strftime("%Y-%m-%d", lt), entry["time"],
                        LOG_LABEL.get(types[0], types[0]), msg,
                        (" " + hex_text) if hex_text else ""))
                    self.file.flush()
                except OSError:
                    pass
        print("[%s] [%s] %s%s" % (entry["time"], LOG_LABEL.get(types[0], types[0]),
                                  msg, (" " + hex_text) if hex_text else ""), flush=True)
        return entry

    def since(self, since_id, limit=800):
        with self.lock:
            entries = list(self.entries)
            last_id = self.next_id - 1
        if since_id <= 0:
            entries = entries[-500:]
        else:
            entries = [e for e in entries if e["id"] > since_id][-limit:]
        return {"entries": entries, "lastId": last_id}

    def clear(self):
        with self.lock:
            self.entries.clear()
            return self.next_id - 1

    def export_text(self, slave_id=None, master_id=None, port=None):
        with self.lock:
            entries = list(self.entries)
        if slave_id:
            entries = [e for e in entries
                       if e["slaveId"] == slave_id or (port and e["port"] == port and not e["masterId"])]
        if master_id:
            entries = [e for e in entries if e["masterId"] == master_id]
        lines = []
        prev_ts = None
        for e in entries:
            delta = "" if prev_ts is None else " Δ+%dms" % (e["ts"] - prev_ts)
            prev_ts = e["ts"]
            lines.append("%s%s [%s] %s%s" % (
                e["time"], delta, LOG_LABEL.get(e["types"][0], e["types"][0]), e["msg"],
                (" " + e["hex"]) if e["hex"] else ""))
        return "\n".join(lines) + ("\n" if lines else "")


LOGGER = None


def log(types, msg, hex_text=None, slave_id=None, master_id=None, port=None):
    if LOGGER is not None:
        LOGGER.log(types, msg, hex_text, slave_id=slave_id, master_id=master_id, port=port)
    else:
        print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# --------------------------------------------------------------------- YAML
# PyYAML is used when installed; otherwise a built-in subset parser/emitter
# (block/flow maps and lists, quoted/plain scalars, comments) handles the
# documents this tool writes and typical hand-edited variants.

def _yaml_strip_comment(s):
    quote = ""
    for i, c in enumerate(s):
        if quote:
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _yaml_lines(text):
    out = []
    for idx, raw in enumerate(text.lstrip("\ufeff").splitlines()):
        expanded = raw.replace("\t", "  ")
        trimmed = expanded.strip()
        if not trimmed or trimmed.startswith("#") or trimmed in ("---", "..."):
            continue
        indent = len(expanded) - len(expanded.lstrip(" "))
        out.append((indent, _yaml_strip_comment(expanded[indent:]), idx + 1))
    return out


def _yaml_scalar(s):
    t = s.strip()
    if t in ("", "~") or t.lower() == "null":
        return None
    if t.lower() == "true":
        return True
    if t.lower() == "false":
        return False
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        try:
            return json.loads(t)
        except ValueError:
            return t[1:-1]
    if len(t) >= 2 and t[0] == "'" and t[-1] == "'":
        return t[1:-1].replace("''", "'")
    if re.fullmatch(r"[-+]?0x[0-9a-fA-F]+", t):
        return int(t, 16)
    if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", t):
        return float(t) if ("." in t or "e" in t or "E" in t) else int(t)
    if t[:1] in ("&", "*"):
        raise ValueError("不支持 YAML 锚点/别名（& / *），请写成普通值，或 pip install pyyaml")
    return t


def _yaml_split_flow(s):
    parts, depth, quote, cur = [], 0, "", ""
    for i, c in enumerate(s):
        if quote:
            cur += c
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
            continue
        if c in "\"'":
            quote = c
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += c
    if cur.strip():
        parts.append(cur)
    return parts


def _yaml_split_key(s):
    quote, depth = "", 0
    for i, c in enumerate(s):
        if quote:
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
            continue
        if c in "\"'":
            quote = c
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        elif c == ":" and depth == 0 and (i == len(s) - 1 or s[i + 1] == " "):
            raw_key = s[:i].strip()
            if not raw_key:
                return None
            key = str(_yaml_scalar(raw_key)) if raw_key[:1] in "\"'" else raw_key
            return key, s[i + 1:].strip()
    return None


def _yaml_flow(s):
    t = s.strip()
    if t.startswith("{") and t.endswith("}"):
        obj = {}
        inner = t[1:-1].strip()
        if not inner:
            return obj
        for part in _yaml_split_flow(inner):
            kv = _yaml_split_key(part)
            if not kv:
                raise ValueError("YAML 流式映射里有一项看不懂：%s" % part.strip())
            obj[kv[0]] = _yaml_flow(kv[1])
        return obj
    if t.startswith("[") and t.endswith("]"):
        inner = t[1:-1].strip()
        return [_yaml_flow(p) for p in _yaml_split_flow(inner)] if inner else []
    return _yaml_scalar(t)


class _YamlParser:
    def __init__(self, lines):
        self.lines = lines
        self.pos = 0

    def parse(self):
        if not self.lines:
            return None
        value = self._block(self.lines[0][0])
        if self.pos < len(self.lines):
            _indent, text, no = self.lines[self.pos]
            raise ValueError("YAML 第 %d 行缩进对不上：%s" % (no, text))
        return value

    def _peek(self):
        return self.lines[self.pos] if self.pos < len(self.lines) else None

    def _block(self, indent):
        first = self._peek()
        if not first or first[0] < indent:
            return None
        if first[1] == "-" or first[1].startswith("- "):
            return self._list(indent)
        if _yaml_split_key(first[1]):
            return self._map(indent)
        self.pos += 1
        return _yaml_flow(first[1])

    def _map(self, indent):
        obj = {}
        while True:
            line = self._peek()
            if not line or line[0] != indent:
                break
            kv = _yaml_split_key(line[1])
            if not kv:
                break
            self.pos += 1
            obj[kv[0]] = self._value(kv[1], indent)
        return obj

    def _list(self, indent):
        arr = []
        while True:
            line = self._peek()
            if not line or line[0] != indent:
                break
            if not (line[1] == "-" or line[1].startswith("- ")):
                break
            rest = "" if line[1] == "-" else line[1][2:].strip()
            self.pos += 1
            if not rest:
                nxt = self._peek()
                arr.append(self._block(nxt[0]) if nxt and nxt[0] > indent else None)
                continue
            kv = _yaml_split_key(rest)
            if kv:
                item_indent = indent + 2
                obj = {kv[0]: self._value(kv[1], item_indent)}
                nxt = self._peek()
                if nxt and nxt[0] >= item_indent and _yaml_split_key(nxt[1]):
                    obj.update(self._map(nxt[0]))
                arr.append(obj)
            else:
                arr.append(_yaml_flow(rest))
        return arr

    def _value(self, inline, indent):
        if inline in ("|", ">", "|-", ">-"):
            parts, block_indent = [], -1
            while True:
                nxt = self._peek()
                if not nxt or nxt[0] <= indent:
                    break
                if block_indent < 0:
                    block_indent = nxt[0]
                parts.append(" " * max(0, nxt[0] - block_indent) + nxt[1])
                self.pos += 1
            return " ".join(parts) if inline.startswith(">") else "\n".join(parts)
        if inline:
            return _yaml_flow(inline)
        nxt = self._peek()
        if not nxt:
            return None
        if nxt[0] > indent:
            return self._block(nxt[0])
        if nxt[0] == indent and (nxt[1] == "-" or nxt[1].startswith("- ")):
            return self._list(indent)
        return None


def yaml_load(text):
    """Parse YAML (or JSON) text. Raises ValueError with a readable message."""
    trimmed = text.strip()
    if not trimmed:
        raise ValueError("YAML 内容是空的")
    if trimmed.startswith("{"):
        try:
            return json.loads(trimmed)
        except ValueError:
            pass
    try:
        import yaml  # PyYAML, optional
    except ImportError:
        return _YamlParser(_yaml_lines(text)).parse()
    try:
        return yaml.safe_load(text)
    except Exception as e:
        raise ValueError("YAML 解析失败：%s" % e)


def _yaml_needs_quote(s):
    if s == "":
        return True
    if s.lower() in ("true", "false", "null", "~", "yes", "no", "on", "off"):
        return True
    if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", s):
        return True
    if s != s.strip() or re.search(r"[:#{}[\],&*!|>'\"%@]", s):
        return True
    return s[:1] in "-?:"


def _yaml_scalar_text(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) and not v.is_integer() else str(int(v)) if isinstance(v, float) else str(v)
    s = str(v)
    return json.dumps(s, ensure_ascii=False) if _yaml_needs_quote(s) else s


def _yaml_is_scalar(v):
    return v is None or isinstance(v, (str, int, float, bool))


def _yaml_flow_text(v):
    if isinstance(v, list):
        return "[" + ", ".join(_yaml_flow_text(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (k, _yaml_flow_text(val)) for k, val in v.items()) + "}"
    return _yaml_scalar_text(v)


def _yaml_flowable(v):
    if isinstance(v, list):
        return bool(v) and all(_yaml_is_scalar(x) for x in v)
    if isinstance(v, dict):
        return 0 < len(v) <= 8 and all(_yaml_is_scalar(val) for val in v.values())
    return False


def _yaml_emit(v, indent, lines):
    pad = " " * indent
    if isinstance(v, list):
        if not v:
            lines.append(pad + "[]")
            return
        for item in v:
            if _yaml_is_scalar(item) or _yaml_flowable(item):
                lines.append("%s- %s" % (pad, _yaml_flow_text(item)))
            elif isinstance(item, dict):
                sub = []
                _yaml_emit(item, indent + 2, sub)
                lines.append("%s- %s" % (pad, sub[0][indent + 2:]))
                lines.extend(sub[1:])
            else:
                lines.append("%s- %s" % (pad, _yaml_flow_text(item)))
        return
    if isinstance(v, dict):
        if not v:
            lines.append(pad + "{}")
            return
        for key, val in v.items():
            if _yaml_is_scalar(val) or _yaml_flowable(val) or (isinstance(val, list) and not val):
                lines.append("%s%s: %s" % (pad, key, _yaml_flow_text(val)))
            else:
                lines.append("%s%s:" % (pad, key))
                _yaml_emit(val, indent + 2, lines)
        return
    lines.append(pad + _yaml_scalar_text(v))


def yaml_dump(value):
    lines = []
    _yaml_emit(value, 0, lines)
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------- config model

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


def default_scan():
    return {"coil": {"start": 0, "count": 24}, "discrete": {"start": 0, "count": 16},
            "holding": {"start": 0, "count": 20}, "input": {"start": 0, "count": 20}}


def default_master():
    return {"id": "master-1", "name": "本机从站", "host": "127.0.0.1", "port": 502,
            "unitId": 1, "protocol": "tcp", "timeoutSec": 3, "pollIntervalMs": 1000,
            "scan": default_scan(),
            "watch": [{"id": "watch-1", "area": "holding", "address": 10,
                       "name": "产量计数器", "pollIntervalMs": 0},
                      {"id": "watch-2", "area": "coil", "address": 3,
                       "name": "报警灯", "pollIntervalMs": 500}]}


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
    watch = []
    seen_watch = set()
    seen_watch_ids = set()
    if isinstance(m.get("watch"), list):
        for w in m["watch"]:
            if not isinstance(w, dict) or w.get("area") not in AREAS:
                continue
            address = int(round(_num(w.get("address"), 0, 0, 65535)))
            key = (w["area"], address)
            if key in seen_watch:
                continue
            seen_watch.add(key)
            watch.append({
                "id": _safe_id(w.get("id"), seen_watch_ids),
                "area": w["area"],
                "address": address,
                "name": _safe_name(w.get("name"), ""),
                "pollIntervalMs": int(round(_num(w.get("pollIntervalMs"), 0, 0, 3600000))),
            })
    return {
        "id": _safe_id(m.get("id"), seen_ids),
        "name": _safe_name(m.get("name"), "未命名连接"),
        "host": host,
        "port": int(round(_num(m.get("port"), 502, 1, 65535))),
        "unitId": int(round(_num(m.get("unitId"), 1, 0, 247))),
        "protocol": "rtu" if m.get("protocol") == "rtu" else "tcp",
        "timeoutSec": _num(m.get("timeoutSec"), 3, 0.5, 30),
        "pollIntervalMs": int(round(_num(m.get("pollIntervalMs"), 1000, 200, 3600000))),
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
        protocol = "rtu" if s.get("protocol") == "rtu" else "tcp"
        if (port, unit_id) in seen_unit_port:
            continue
        if port in port_protocol and port_protocol[port] != protocol:
            raise ValueError(
                "端口 %d 上从站监听协议不一致（%s 和 %s），同端口要一致，换端口或改协议"
                % (port, port_protocol[port], protocol))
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
            "coilCount": int(round(_num(s.get("coilCount"), 0, 0, 65536))),
            "discreteCount": int(round(_num(s.get("discreteCount"), 0, 0, 65536))),
            "holdingCount": int(round(_num(s.get("holdingCount"), 0, 0, 65536))),
            "inputCount": int(round(_num(s.get("inputCount"), 0, 0, 65536))),
        })
    if not slaves:
        raise ValueError("至少要有一个从站")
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
        if address >= max(1, slave[COUNT_KEY[area]]):
            continue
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
        "slaveId": ui_raw.get("slaveId") if ui_raw.get("slaveId") in slave_by_id else slaves[0]["id"],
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
    "# Modbus 调试工具配置（YAML）\n"
    "# protocol: tcp=标准 Modbus TCP，rtu=TCP 转 RTU；area: coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器\n"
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


def slave_to_yaml(slave, points):
    own = [p for p in points if p["slaveId"] == slave["id"]]
    own.sort(key=lambda p: (AREAS.index(p["area"]), p["address"]))
    return {
        "id": slave["id"],
        "name": slave["name"],
        "unit_id": slave["unitId"],
        "port": slave["port"],
        "protocol": slave["protocol"],
        "counts": {"coil": slave["coilCount"], "discrete": slave["discreteCount"],
                   "holding": slave["holdingCount"], "input": slave["inputCount"]},
        "points": [point_to_yaml(p) for p in own],
    }


def master_to_yaml(m):
    timeout = m.get("timeoutSec", 3)
    if float(timeout).is_integer():
        timeout = int(timeout)
    return {
        "id": m["id"],
        "name": m["name"],
        "host": m["host"],
        "port": m["port"],
        "unit_id": m["unitId"],
        "protocol": m["protocol"],
        "timeout_sec": timeout,
        "poll_interval_ms": m.get("pollIntervalMs", 1000),
        "scan": {a: {"start": m["scan"][a]["start"], "count": m["scan"][a]["count"]}
                 for a in AREAS},
        "watch": [{"area": w["area"], "address": w["address"], "name": w.get("name", ""),
                   "poll_interval_ms": w.get("pollIntervalMs", 0)} for w in m.get("watch", [])],
    }


def config_to_yaml(cfg):
    doc = {
        "web_port": cfg["webPort"],
        "slaves": [slave_to_yaml(s, cfg["points"]) for s in cfg["slaves"]],
        "masters": [master_to_yaml(m) for m in cfg["masters"]],
        "ui": {"slave_id": cfg["ui"]["slaveId"], "master_id": cfg["ui"]["masterId"],
               "area": cfg["ui"]["area"]},
    }
    return YAML_HEADER + yaml_dump(doc)


def device_to_yaml(slave, points):
    header = ("# 设备导出：%s（Unit ID %d，端口 %d）\n"
              "# 在「添加从站（YAML）」里粘贴或导入这个文件，就能把这台设备加回来。\n"
              % (slave["name"], slave["unitId"], slave["port"]))
    return header + yaml_dump({"device": slave_to_yaml(slave, points)})


def masters_to_yaml(masters):
    header = ("# 主站调试连接导出（YAML）：含扫描范围、轮询间隔和监视点位\n"
              "# poll_interval_ms: 全局轮询间隔（毫秒）；监视点位的 poll_interval_ms 为 0 表示跟随全局\n")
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
                          "pollIntervalMs": _pick(w, "poll_interval_ms", "pollIntervalMs") or 0})
    return {
        "id": m["id"] if isinstance(m.get("id"), str) and m["id"] else "master-" + "".join(
            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8)),
        "name": m.get("name", "未命名连接"),
        "host": m.get("host", "127.0.0.1"),
        "port": m.get("port", 502),
        "unitId": _pick(m, "unit_id", "unitId", "unit") if _pick(m, "unit_id", "unitId", "unit") is not None else 1,
        "protocol": m.get("protocol", "tcp"),
        "timeoutSec": _pick(m, "timeout_sec", "timeoutSec") or 3,
        "pollIntervalMs": _pick(m, "poll_interval_ms", "pollIntervalMs") or 1000,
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
            raise ValueError("这个 YAML 里有 %d 个从站；添加单个设备请只保留一个，或去下面「导入」整份配置。"
                             % len(root["slaves"]))
        slave_raw = root["slaves"][0]
    if slave_raw is None:
        slave_raw = root
    s = slave_raw if isinstance(slave_raw, dict) else {}
    if _pick(s, "unit_id", "unitId", "unit") is None and s.get("port") is None and s.get("name") is None:
        raise ValueError("没找到设备定义。YAML 应该像模板那样有 device:，下面写 name / unit_id / port / counts / points。")
    slave, points = _slave_from_yaml(slave_raw)
    unit_id, port = slave["unitId"], slave["port"]
    if not isinstance(unit_id, (int, float)) or int(unit_id) != unit_id or not (1 <= unit_id <= 247):
        raise ValueError("unit_id（站号）要在 1~247。")
    if not isinstance(port, (int, float)) or int(port) != port or not (1 <= port <= 65535):
        raise ValueError("port 要在 1~65535。")
    if slave["protocol"] not in ("tcp", "rtu"):
        raise ValueError("protocol 只能是 tcp（标准 Modbus TCP）或 rtu（TCP 转 RTU）。")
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


def behavior_label(p):
    b = p.get("behavior", {}) or {}
    kind = b.get("kind", "static")
    if kind == "static":
        return ""
    interval = b.get("intervalSec", 5)
    interval = int(interval) if float(interval).is_integer() else interval
    if kind == "increment":
        return "每 %ss +%s（%s~%s 循环）" % (interval, b.get("step", 1), b.get("min", 0), b.get("max", 100))
    if kind == "decrement":
        return "每 %ss -%s（%s~%s 循环）" % (interval, b.get("step", 1), b.get("min", 0), b.get("max", 100))
    if kind == "random":
        return "每 %ss 随机 %s~%s" % (interval, b.get("min", 0), b.get("max", 100))
    if kind == "toggle":
        return "每 %ss 翻转" % interval
    if kind == "sine":
        return "正弦 %s~%s，周期 %ss" % (b.get("min", 0), b.get("max", 100), interval)
    return kind


# ------------------------------------------------------------------- slaves

class Slave:
    def __init__(self, cfg, points):
        self.cfg = cfg
        self.id = cfg["id"]
        self.name = cfg.get("name", "slave")
        self.unit_id = int(cfg["unitId"])
        self.port = int(cfg["port"])
        self.protocol = cfg.get("protocol", "tcp")
        self.lock = threading.Lock()
        self.store = {}
        for area in AREAS:
            self.store[area] = [0] * int(cfg.get(COUNT_KEY[area], 0))
        self.points = {}
        self.behaviors = []
        for p in points:
            area = p["area"]
            addr = int(p["address"])
            if area not in self.store or not (0 <= addr < len(self.store[area])):
                continue
            self.points[(area, addr)] = p
            self.store[area][addr] = int(p.get("value", 0))
            if p.get("behavior", {}).get("kind", "static") != "static":
                interval = float(p["behavior"].get("intervalSec", 5))
                self.behaviors.append([p, time.monotonic() + interval])

    def is_writable(self, area, addr):
        if not MASTER_WRITABLE[area]:
            return False
        p = self.points.get((area, addr))
        if p is not None and not p.get("writable", True):
            return False
        return True

    def tick(self, now):
        with self.lock:
            for item in self.behaviors:
                p, due = item
                b = p["behavior"]
                kind = b["kind"]
                interval = max(0.2, float(b.get("intervalSec", 5)))
                area, addr = p["area"], int(p["address"])
                if addr >= len(self.store[area]):
                    continue
                if kind == "sine":
                    lo, hi = int(b.get("min", 0)), int(b.get("max", 100))
                    mid, amp = (lo + hi) / 2.0, (hi - lo) / 2.0
                    self.store[area][addr] = int(round(
                        mid + amp * math.sin(2 * math.pi * time.time() / interval)))
                    continue
                if now < due:
                    continue
                item[1] = now + interval
                cur = self.store[area][addr]
                lo, hi = int(b.get("min", 0)), int(b.get("max", 100))
                step = int(b.get("step", 1))
                if kind == "increment":
                    v = cur + step
                    self.store[area][addr] = lo if v > hi else v
                elif kind == "decrement":
                    v = cur - step
                    self.store[area][addr] = hi if v < lo else v
                elif kind == "random":
                    self.store[area][addr] = random.randint(lo, max(lo, hi))
                elif kind == "toggle":
                    self.store[area][addr] = 0 if cur else 1


def exception_pdu(fc, code):
    return bytes([fc | 0x80, code])


def handle_pdu(slave, pdu):
    """One Modbus PDU in, response PDU out. Exception codes: 01 非法功能码,
    02 非法数据地址（含写只读点位）, 03 非法数据值。"""
    if len(pdu) < 1:
        return None
    fc = pdu[0]
    with slave.lock:
        store = slave.store
        if fc in (1, 2):
            if len(pdu) != 5:
                return exception_pdu(fc, 3)
            addr, qty = struct.unpack(">HH", pdu[1:5])
            area = "coil" if fc == 1 else "discrete"
            if qty < 1 or qty > 2000 or addr + qty > len(store[area]):
                return exception_pdu(fc, 2)
            data = bytearray((qty + 7) // 8)
            for i in range(qty):
                if store[area][addr + i]:
                    data[i // 8] |= 1 << (i % 8)
            return bytes([fc, len(data)]) + bytes(data)
        if fc in (3, 4):
            if len(pdu) != 5:
                return exception_pdu(fc, 3)
            addr, qty = struct.unpack(">HH", pdu[1:5])
            area = "holding" if fc == 3 else "input"
            if qty < 1 or qty > 125 or addr + qty > len(store[area]):
                return exception_pdu(fc, 2)
            body = b"".join(struct.pack(">H", store[area][addr + i] & 0xFFFF)
                            for i in range(qty))
            return bytes([fc, len(body)]) + body
        if fc == 5:
            if len(pdu) != 5:
                return exception_pdu(fc, 3)
            addr, raw = struct.unpack(">HH", pdu[1:5])
            if addr >= len(store["coil"]):
                return exception_pdu(fc, 2)
            if raw not in (0xFF00, 0x0000):
                return exception_pdu(fc, 3)
            if not slave.is_writable("coil", addr):
                return exception_pdu(fc, 2)
            store["coil"][addr] = 1 if raw == 0xFF00 else 0
            return pdu[:5]
        if fc == 6:
            if len(pdu) != 5:
                return exception_pdu(fc, 3)
            addr, value = struct.unpack(">HH", pdu[1:5])
            if addr >= len(store["holding"]):
                return exception_pdu(fc, 2)
            if not slave.is_writable("holding", addr):
                return exception_pdu(fc, 2)
            store["holding"][addr] = value
            return pdu[:5]
        if fc == 15:
            if len(pdu) < 6:
                return exception_pdu(fc, 3)
            addr, qty = struct.unpack(">HH", pdu[1:5])
            byte_count = pdu[5]
            if qty < 1 or qty > 1968 or byte_count != (qty + 7) // 8 \
                    or len(pdu) < 6 + byte_count:
                return exception_pdu(fc, 3)
            if addr + qty > len(store["coil"]):
                return exception_pdu(fc, 2)
            for i in range(qty):
                if not slave.is_writable("coil", addr + i):
                    return exception_pdu(fc, 2)
            for i in range(qty):
                store["coil"][addr + i] = (pdu[6 + i // 8] >> (i % 8)) & 1
            return bytes([fc]) + pdu[1:5]
        if fc == 16:
            if len(pdu) < 6:
                return exception_pdu(fc, 3)
            addr, qty = struct.unpack(">HH", pdu[1:5])
            byte_count = pdu[5]
            if qty < 1 or qty > 123 or byte_count != qty * 2 \
                    or len(pdu) < 6 + byte_count:
                return exception_pdu(fc, 3)
            if addr + qty > len(store["holding"]):
                return exception_pdu(fc, 2)
            for i in range(qty):
                if not slave.is_writable("holding", addr + i):
                    return exception_pdu(fc, 2)
            for i in range(qty):
                store["holding"][addr + i] = struct.unpack(
                    ">H", pdu[6 + i * 2:8 + i * 2])[0]
            return bytes([fc]) + pdu[1:5]
        return exception_pdu(fc, 1)


def pdu_summary(pdu):
    if not pdu:
        return "空报文"
    fc = pdu[0]
    area = FC_AREA.get(fc)
    label = AREA_LABEL.get(area, "") if area else ""
    if fc in (1, 2, 3, 4) and len(pdu) >= 5:
        addr, qty = struct.unpack(">HH", pdu[1:5])
        return "FC%02d 读%s 地址 %d 数量 %d" % (fc, label, addr, qty)
    if fc == 5 and len(pdu) >= 5:
        addr, raw = struct.unpack(">HH", pdu[1:5])
        return "FC05 写线圈 地址 %d = %s" % (addr, "ON" if raw == 0xFF00 else "OFF" if raw == 0 else hex(raw))
    if fc == 6 and len(pdu) >= 5:
        addr, value = struct.unpack(">HH", pdu[1:5])
        return "FC06 写保持寄存器 地址 %d = %d" % (addr, value)
    if fc in (15, 16) and len(pdu) >= 5:
        addr, qty = struct.unpack(">HH", pdu[1:5])
        return "FC%02d 写%s 地址 %d 数量 %d" % (fc, label, addr, qty)
    return "FC%02d" % fc


def write_targets(pdu):
    if not pdu:
        return []
    fc = pdu[0]
    try:
        if fc == 5 and len(pdu) >= 5:
            addr, raw = struct.unpack(">HH", pdu[1:5])
            return [("coil", addr, 1 if raw == 0xFF00 else 0)]
        if fc == 6 and len(pdu) >= 5:
            addr, value = struct.unpack(">HH", pdu[1:5])
            return [("holding", addr, value)]
        if fc == 15 and len(pdu) >= 6:
            addr, qty = struct.unpack(">HH", pdu[1:5])
            return [("coil", addr + i, (pdu[6 + i // 8] >> (i % 8)) & 1)
                    for i in range(min(qty, 1968)) if 6 + i // 8 < len(pdu)]
        if fc == 16 and len(pdu) >= 6:
            addr, qty = struct.unpack(">HH", pdu[1:5])
            return [("holding", addr + i, struct.unpack(">H", pdu[6 + i * 2:8 + i * 2])[0])
                    for i in range(min(qty, 123)) if 8 + i * 2 <= len(pdu)]
    except (struct.error, IndexError):
        return []
    return []


def recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


class PortServer:
    """One listening TCP port. Slaves on it share the framing protocol and
    are distinguished by Unit ID. The slave map can be swapped live when
    the config is edited in the web UI. Log entries are tagged with the
    slave id (and port) so each slave has its own log view."""

    def __init__(self, host, port, protocol):
        self.host = host
        self.port = port
        self.protocol = protocol
        self.slaves_by_unit = {}
        self.conns = set()
        self.lock = threading.Lock()
        self.stopped = False
        self._started = False
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((host, port))
        except PermissionError:
            srv.close()
            raise PermissionError("需要管理员权限（特权端口），换 1502 等高端口或用 sudo 运行")
        except OSError as e:
            srv.close()
            raise OSError("绑定失败：%s（是不是已有程序在用这个端口？）" % e)
        srv.listen(32)
        srv.settimeout(0.5)
        self.sock = srv
        self.thread = None

    def start(self):
        self._started = True
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()
        units = ", ".join(str(u) for u in sorted(self.slaves_by_unit))
        log("system", "Modbus 监听 %s:%d（%s），从站 Unit ID: %s"
            % (self.host, self.port,
               "TCP 转 RTU" if self.protocol == "rtu" else "标准 Modbus TCP", units),
            port=self.port)

    def stop(self):
        self.stopped = True
        try:
            self.sock.close()
        except OSError:
            pass
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        with self.lock:
            conns = list(self.conns)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        log("system", "Modbus 端口 %d 已停止监听" % self.port, port=self.port)

    def _accept_loop(self):
        while not self.stopped:
            try:
                conn, addr = self.sock.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                break
            with self.lock:
                self.conns.add(conn)
            threading.Thread(target=self._handle_client, args=(conn, addr),
                             daemon=True).start()

    def _dispatch(self, unit, pdu, peer, raw_frame):
        fc = pdu[0] if pdu else 0
        is_write = fc in (5, 6, 15, 16)
        slave = self.slaves_by_unit.get(unit)
        log(["write", "frame"] if is_write else ["frame"],
            "收到请求 %s -> 端口 %d Unit %d%s %s"
            % (peer, self.port, unit,
               "「%s」" % slave.name if slave else "", pdu_summary(pdu)),
            hexs(raw_frame), slave_id=slave.id if slave else None, port=self.port)
        if unit == 0:
            if is_write:
                targets = write_targets(pdu)
                for each in list(self.slaves_by_unit.values()):
                    old = self._old_values(each, targets)
                    resp = handle_pdu(each, pdu)
                    if resp is not None and not (resp[0] & 0x80):
                        self._log_write(each, targets, old, peer, "广播")
                    else:
                        log("error", "广播写被从站「%s」拒绝（只读点位或地址超范围），该从站未生效"
                            % each.name, slave_id=each.id, port=self.port)
                log("system", "广播写已处理（Unit ID 0 不回包）", port=self.port)
            else:
                log("error", "收到 Unit ID=0 的读请求，广播只能写，不回包", port=self.port)
            return None
        if slave is None:
            log("error", "收到 Unit ID=%d 的请求，端口 %d 没有这个从站，不回包" % (unit, self.port),
                port=self.port)
            return None
        targets = write_targets(pdu) if is_write else []
        old = self._old_values(slave, targets)
        resp = handle_pdu(slave, pdu)
        if resp is None:
            return None
        if resp[0] & 0x80:
            code = resp[1] if len(resp) > 1 else 0
            log(["error", "frame"],
                "异常响应 从站「%s」Unit %d %s -> 异常码 %02X %s"
                % (slave.name, unit, pdu_summary(pdu), code, EXCEPTION_TEXT.get(code, "")),
                slave_id=slave.id, port=self.port)
        elif is_write:
            self._log_write(slave, targets, old, peer, "FC%02d" % fc)
        return resp

    def _old_values(self, slave, targets):
        old = {}
        with slave.lock:
            for area, addr, _v in targets:
                if 0 <= addr < len(slave.store[area]):
                    old[(area, addr)] = slave.store[area][addr]
        return old

    def _log_write(self, slave, targets, old, peer, how):
        parts = []
        for area, addr, value in targets[:16]:
            point = slave.points.get((area, addr))
            name = "（%s）" % point["name"] if point and point.get("name") else ""
            fmt = (lambda v: "ON" if v else "OFF") if area in BIT_AREAS else str
            parts.append("%s %d%s: %s -> %s" % (
                AREA_LABEL[area], addr, name, fmt(old.get((area, addr), 0)), fmt(value)))
        if len(targets) > 16:
            parts.append("…共 %d 个" % len(targets))
        log("write", "写入 从站「%s」Unit %d %s，来自 %s：%s"
            % (slave.name, slave.unit_id, how, peer, "，".join(parts)),
            slave_id=slave.id, port=self.port)

    def _handle_client(self, conn, addr):
        peer = "%s:%d" % addr
        units = ", ".join(str(u) for u in sorted(self.slaves_by_unit)) or "无"
        log("conn", "主站上线 %s -> 端口 %d（%s，本端口 Unit ID: %s）"
            % (peer, self.port,
               "TCP 转 RTU" if self.protocol == "rtu" else "标准 Modbus TCP", units),
            port=self.port)
        try:
            if self.protocol == "rtu":
                self._handle_rtu(conn, peer)
            else:
                self._handle_tcp(conn, peer)
        except (ConnectionError, OSError):
            pass
        finally:
            with self.lock:
                self.conns.discard(conn)
            try:
                conn.close()
            except OSError:
                pass
            log("conn", "主站下线 %s（端口 %d）" % (peer, self.port), port=self.port)

    def _handle_tcp(self, conn, peer):
        while not self.stopped:
            header = recv_exact(conn, 7)
            if header is None:
                break
            tid, pid, length, unit = struct.unpack(">HHHB", header)
            if length < 2 or length > 260:
                log("error", "收到长度异常的 MBAP 报文（len=%d）来自 %s，断开连接" % (length, peer),
                    hexs(header), port=self.port)
                break
            pdu = recv_exact(conn, length - 1)
            if pdu is None:
                break
            resp = self._dispatch(unit, pdu, peer, header + pdu)
            if resp is None:
                continue
            frame = struct.pack(">HHHB", tid, pid, len(resp) + 1, unit) + resp
            conn.sendall(frame)
            if not (resp[0] & 0x80):
                slave = self.slaves_by_unit.get(unit)
                log("frame", "发送响应 -> %s Unit %d FC%02d" % (peer, unit, resp[0]),
                    hexs(frame), slave_id=slave.id if slave else None, port=self.port)

    def _handle_rtu(self, conn, peer):
        while not self.stopped:
            head = recv_exact(conn, 2)
            if head is None:
                break
            unit, fc = head[0], head[1]
            if fc in (1, 2, 3, 4, 5, 6):
                rest = recv_exact(conn, 6)
                if rest is None:
                    break
                frame = head + rest
            elif fc in (15, 16):
                mid = recv_exact(conn, 5)
                if mid is None:
                    break
                byte_count = mid[4]
                tail = recv_exact(conn, byte_count + 2)
                if tail is None:
                    break
                frame = head + mid + tail
            else:
                conn.settimeout(0.3)
                extra = b""
                try:
                    while len(extra) < 256:
                        chunk = conn.recv(256 - len(extra))
                        if not chunk:
                            break
                        extra += chunk
                except (socket.timeout, TimeoutError, OSError):
                    pass
                conn.settimeout(None)
                frame = head + extra
                if len(frame) < 4 or crc16(frame[:-2]) != frame[-2:]:
                    log("error", "收到 CRC 不对的 RTU 报文来自 %s，丢弃不回包" % peer,
                        hexs(frame), port=self.port)
                    continue
                resp = self._dispatch(unit, bytes([fc]), peer, frame)
                if resp is not None:
                    out = bytes([unit]) + resp
                    out += crc16(out)
                    conn.sendall(out)
                continue
            if crc16(frame[:-2]) != frame[-2:]:
                log("error", "收到 CRC 不对的 RTU 报文来自 %s，丢弃不回包" % peer,
                    hexs(frame), port=self.port)
                continue
            pdu = frame[1:-2]
            resp = self._dispatch(unit, pdu, peer, frame)
            if resp is None:
                continue
            out = bytes([unit]) + resp
            out += crc16(out)
            conn.sendall(out)
            if not (resp[0] & 0x80):
                slave = self.slaves_by_unit.get(unit)
                log("frame", "发送响应 -> %s Unit %d FC%02d" % (peer, unit, resp[0]),
                    hexs(out), slave_id=slave.id if slave else None, port=self.port)


# ------------------------------------------------------------------ manager

class Manager:
    def __init__(self, host, config_path):
        self.host = host
        self.config_path = config_path
        self.lock = threading.RLock()
        self.config = None
        self.slaves = {}
        self.port_servers = {}
        self.port_errors = {}
        self.running = True
        self.web_port = None
        self.web_engine = ""

    def _load_file(self, path):
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        if path.lower().endswith(".json"):
            return sanitize_config(json.loads(text))
        return config_from_document(yaml_load(text))

    def load_initial(self):
        cfg = None
        legacy_json = None
        if self.config_path.lower().endswith((".yaml", ".yml")):
            candidate = re.sub(r"\.ya?ml$", ".json", self.config_path, flags=re.I)
            if candidate != self.config_path and os.path.exists(candidate):
                legacy_json = candidate
        if os.path.exists(self.config_path):
            try:
                cfg = self._load_file(self.config_path)
                log("config", "已加载配置文件 %s（%d 个从站、%d 个点位、%d 个主站连接）"
                    % (self.config_path, len(cfg["slaves"]), len(cfg["points"]), len(cfg["masters"])))
            except Exception as e:
                backup = self.config_path + ".bak-" + time.strftime("%Y%m%d%H%M%S")
                try:
                    os.replace(self.config_path, backup)
                except OSError:
                    backup = "（备份失败）"
                log("error", "配置文件 %s 读取失败：%s。已改名为 %s，改用程序内嵌配置"
                    % (self.config_path, e, backup))
                cfg = None
        if cfg is None and legacy_json:
            try:
                cfg = self._load_file(legacy_json)
                log("config", "已把旧配置 %s 迁移到 %s（YAML），旧文件保留不动"
                    % (legacy_json, self.config_path))
                self.apply_config(cfg, persist=True, initial=True)
                return self.config
            except Exception as e:
                log("error", "旧配置文件 %s 读取失败：%s，改用程序内嵌配置" % (legacy_json, e))
                cfg = None
        if cfg is None:
            cfg = sanitize_config(json.loads(json.dumps(EMBEDDED_CONFIG)))
            log("config", "使用程序内嵌配置（%d 个从站、%d 个点位），将写入 %s"
                % (len(cfg["slaves"]), len(cfg["points"]), self.config_path))
            self.apply_config(cfg, persist=True, initial=True)
        else:
            self.apply_config(cfg, persist=False, initial=True)
        return self.config

    def apply_config(self, raw, persist=True, initial=False, quiet=False):
        """Sanitize, bind any new ports, swap slaves live, persist as YAML.
        Returns (config, warnings). Raises ValueError/OSError on rejection,
        leaving the previous config running. quiet skips the config log
        (interface-state and scan-setting saves)."""
        cfg = sanitize_config(raw)
        warnings = []
        with self.lock:
            old_cfg = self.config
            wanted = {}
            for s in cfg["slaves"]:
                wanted[s["port"]] = s["protocol"]
            created = {}
            for port, protocol in sorted(wanted.items()):
                existing = self.port_servers.get(port)
                if existing is not None:
                    continue
                try:
                    created[port] = PortServer(self.host, port, protocol)
                except (PermissionError, OSError) as e:
                    for srv in created.values():
                        try:
                            srv.sock.close()
                        except OSError:
                            pass
                    if initial or port in self.port_errors:
                        self.port_errors[port] = str(e)
                        warnings.append("端口 %d 监听失败：%s" % (port, e))
                        log("error", "端口 %d 监听失败：%s" % (port, e), port=port)
                    else:
                        raise OSError("端口 %d %s，配置未保存" % (port, e))
            old_slaves = self.slaves
            new_slaves = {}
            for scfg in cfg["slaves"]:
                points = [p for p in cfg["points"] if p["slaveId"] == scfg["id"]]
                slave = Slave(scfg, points)
                old = old_slaves.get(scfg["id"])
                if old is not None:
                    with old.lock, slave.lock:
                        for area in AREAS:
                            n = min(len(old.store[area]), len(slave.store[area]))
                            slave.store[area][:n] = old.store[area][:n]
                        for (area, addr), p in old.points.items():
                            if (area, addr) not in slave.points and addr < len(slave.store[area]):
                                slave.store[area][addr] = 0
                        for (area, addr), p in slave.points.items():
                            old_p = old.points.get((area, addr))
                            if old_p is None or old_p.get("value") != p.get("value"):
                                slave.store[area][addr] = int(p.get("value", 0))
                    old_due = {}
                    for p, due in old.behaviors:
                        old_due[p["id"]] = (p.get("behavior"), due)
                    for item in slave.behaviors:
                        prev = old_due.get(item[0]["id"])
                        if prev is not None and prev[0] == item[0].get("behavior"):
                            item[1] = prev[1]
                new_slaves[scfg["id"]] = slave
            for port, srv in created.items():
                self.port_servers[port] = srv
                self.port_errors.pop(port, None)
            for port in list(self.port_servers.keys()):
                srv = self.port_servers[port]
                if port not in wanted:
                    srv.stop()
                    del self.port_servers[port]
                    self.port_errors.pop(port, None)
                elif srv.protocol != wanted[port]:
                    srv.stop()
                    del self.port_servers[port]
                    try:
                        self.port_servers[port] = PortServer(self.host, port, wanted[port])
                        self.port_errors.pop(port, None)
                    except (PermissionError, OSError) as e:
                        self.port_errors[port] = str(e)
                        warnings.append("端口 %d 切换协议后监听失败：%s" % (port, e))
                        log("error", "端口 %d 切换协议后监听失败：%s" % (port, e), port=port)
            by_port = {}
            for slave in new_slaves.values():
                by_port.setdefault(slave.port, {})[slave.unit_id] = slave
            for port, srv in self.port_servers.items():
                srv.slaves_by_unit = by_port.get(port, {})
            for port, srv in list(self.port_servers.items()):
                if not getattr(srv, "_started", False):
                    srv.start()
            self.slaves = new_slaves
            self.config = cfg
            if persist:
                try:
                    tmp = self.config_path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        if self.config_path.lower().endswith(".json"):
                            json.dump(cfg, f, ensure_ascii=False, indent=2)
                            f.write("\n")
                        else:
                            f.write(config_to_yaml(cfg))
                    os.replace(tmp, self.config_path)
                except OSError as e:
                    warnings.append("配置已生效，但写入 %s 失败：%s（重启后会丢失本次修改）"
                                    % (self.config_path, e))
                    log("error", "配置文件写入失败：%s" % e)
            if not initial and not quiet:
                summary = self._config_diff_summary(old_cfg, cfg)
                log("config", "配置已保存并立即生效：%d 个从站、%d 个点位、%d 个主站连接%s"
                    % (len(cfg["slaves"]), len(cfg["points"]), len(cfg["masters"]), summary))
            return cfg, warnings

    def _config_diff_summary(self, old, new):
        if not old:
            return ""
        parts = []
        old_slaves = {s["id"]: s for s in old["slaves"]}
        new_slaves = {s["id"]: s for s in new["slaves"]}
        for sid, s in new_slaves.items():
            if sid not in old_slaves:
                parts.append("新增从站「%s」Unit %d 端口 %d" % (s["name"], s["unitId"], s["port"]))
        for sid, s in old_slaves.items():
            if sid not in new_slaves:
                parts.append("删除从站「%s」" % s["name"])
        if len(new["points"]) != len(old["points"]):
            parts.append("点位 %d -> %d" % (len(old["points"]), len(new["points"])))
        if len(new["masters"]) != len(old["masters"]):
            parts.append("主站连接 %d -> %d" % (len(old["masters"]), len(new["masters"])))
        return "（" + "，".join(parts) + "）" if parts else ""

    def state(self):
        with self.lock:
            values = {}
            total = 0
            for slave in self.slaves.values():
                with slave.lock:
                    for (area, addr) in slave.points:
                        values["%s:%s:%d" % (slave.id, area, addr)] = slave.store[area][addr]
                    for area in AREAS:
                        for addr, v in enumerate(slave.store[area]):
                            if v and (area, addr) not in slave.points and total < 10000:
                                values["%s:%s:%d" % (slave.id, area, addr)] = v
                                total += 1
            return {
                "version": PROGRAM_VERSION,
                "webPort": self.web_port,
                "webEngine": self.web_engine,
                "running": self.running,
                "config": self.config,
                "values": values,
                "configFile": self.config_path,
                "logFile": LOGGER.path if LOGGER else "",
                "portErrors": {str(k): v for k, v in self.port_errors.items()},
            }

    def set_value(self, slave_id, area, addr, value):
        slave = self.slaves.get(slave_id)
        if slave is None:
            raise ValueError("从站不存在")
        if area not in AREAS:
            raise ValueError("区域不对")
        with slave.lock:
            if not (0 <= addr < len(slave.store[area])):
                raise ValueError("地址超出范围：%s只有 %d 点" % (AREA_LABEL[area], len(slave.store[area])))
            old = slave.store[area][addr]
            value = (1 if value else 0) if area in BIT_AREAS else max(0, min(65535, int(value)))
            slave.store[area][addr] = value
        point = slave.points.get((area, addr))
        name = "（%s）" % point["name"] if point and point.get("name") else ""
        fmt = (lambda v: "ON" if v else "OFF") if area in BIT_AREAS else str
        log("write", "本地网页改值 从站「%s」%s %d%s: %s -> %s"
            % (slave.name, AREA_LABEL[area], addr, name, fmt(old), fmt(value)),
            slave_id=slave.id, port=slave.port)
        return value

    def reset_values(self):
        with self.lock:
            for slave in self.slaves.values():
                with slave.lock:
                    for area in AREAS:
                        slave.store[area] = [0] * len(slave.store[area])
                    for (area, addr), p in slave.points.items():
                        slave.store[area][addr] = int(p.get("value", 0))
                    now = time.monotonic()
                    for item in slave.behaviors:
                        item[1] = now + max(0.2, float(item[0]["behavior"].get("intervalSec", 5)))
        log("system", "数值已重置为各点位的初始值")

    def behavior_loop(self):
        while True:
            if self.running:
                now = time.monotonic()
                for slave in list(self.slaves.values()):
                    slave.tick(now)
            time.sleep(0.1)

    def local_slave_for(self, conn):
        """The simulated slave a master connection points at, if local."""
        if conn["host"].lower() not in LOCAL_HOSTS:
            return None
        for slave in self.slaves.values():
            if slave.port == conn["port"] and slave.unit_id == conn["unitId"]:
                return slave
        return None

    def source_with_current_config(self):
        path = os.path.abspath(__file__)
        with open(path, "r", encoding="utf-8") as f:
            source = f.read()
        literal = json.dumps(json.dumps(self.config, ensure_ascii=False), ensure_ascii=False)
        new_source, n = re.subn(r"^CONFIG_JSON = .*$",
                                "CONFIG_JSON = " + literal.replace("\\", "\\\\"),
                                source, count=1, flags=re.M)
        if n == 0:
            raise ValueError("程序文件里找不到 CONFIG_JSON，无法生成带当前配置的副本")
        return new_source


# ---------------------------------------------------------------- master debug

_tid_counter = [0]
_tid_lock = threading.Lock()


def next_tid():
    with _tid_lock:
        _tid_counter[0] = (_tid_counter[0] + 1) & 0xFFFF
        return _tid_counter[0]


def sanitize_conn(raw):
    if not isinstance(raw, dict):
        raise ValueError("连接参数不对")
    host = raw.get("host") if isinstance(raw.get("host"), str) else ""
    host = re.sub(r'[\s"\']', "", host)[:255]
    if not host:
        raise ValueError("IP / 主机名不能为空")
    return {
        "id": raw.get("id") if isinstance(raw.get("id"), str) else "",
        "name": _safe_name(raw.get("name"), "连接"),
        "host": host,
        "port": int(round(_num(raw.get("port"), 502, 1, 65535))),
        "unitId": int(round(_num(raw.get("unitId"), 1, 0, 247))),
        "protocol": "rtu" if raw.get("protocol") == "rtu" else "tcp",
        "timeoutSec": _num(raw.get("timeoutSec"), 3, 0.5, 30),
    }


def build_pdu(fc, addr, raw):
    """Build a request PDU exactly as typed (out-of-range quantities are
    sent so the slave exception response stays visible while debugging)."""
    raw = "" if raw is None else str(raw).strip()
    if fc in (1, 2, 3, 4):
        try:
            qty = int(raw)
        except ValueError:
            raise ValueError("读取数量要填整数")
        if qty < 0 or qty > 65535:
            raise ValueError("读取数量要在 0~65535")
        return struct.pack(">BHH", fc, addr, qty)
    if fc == 5:
        v = 1 if raw.lower() in ("1", "on", "true") else 0
        return struct.pack(">BHH", fc, addr, 0xFF00 if v else 0x0000)
    if fc == 6:
        try:
            v = int(raw)
        except ValueError:
            raise ValueError("寄存器值要填整数")
        if v < 0 or v > 65535:
            raise ValueError("寄存器值要在 0~65535")
        return struct.pack(">BHH", fc, addr, v)
    if fc in (15, 16):
        parts = [p for p in re.split(r"[,，\s]+", raw) if p]
        try:
            vals = [int(p) for p in parts]
        except ValueError:
            raise ValueError("值列表要填整数，用逗号分开，如 100,200,300")
        max_qty = 1968 if fc == 15 else 123
        if not vals or len(vals) > max_qty:
            raise ValueError("填要写的值，用逗号分开，如 %s（最多 %d 个）"
                             % ("1,0,1" if fc == 15 else "100,200,300", max_qty))
        if fc == 16 and any(v < 0 or v > 65535 for v in vals):
            raise ValueError("每个寄存器值要在 0~65535")
        if fc == 15:
            data = bytearray((len(vals) + 7) // 8)
            for i, v in enumerate(vals):
                if v:
                    data[i // 8] |= 1 << (i % 8)
            return struct.pack(">BHHB", fc, addr, len(vals), len(data)) + bytes(data)
        body = b"".join(struct.pack(">H", v) for v in vals)
        return struct.pack(">BHHB", fc, addr, len(vals), len(body)) + body
    raise ValueError("不支持的功能码 FC%02d" % fc)


def parse_response(fc, addr, pdu):
    """(text, is_error, values) describing a response PDU."""
    if not pdu:
        return "响应为空", True, []
    rfc = pdu[0]
    if rfc & 0x80:
        code = pdu[1] if len(pdu) > 1 else 0
        return ("异常响应 %02X：%s" % (code, EXCEPTION_TEXT.get(code, "未知异常"))), True, []
    if rfc != fc:
        return "响应功能码 FC%02d 和请求 FC%02d 不一致" % (rfc, fc), True, []
    area = FC_AREA.get(fc, "holding")
    if fc in (1, 2):
        if len(pdu) < 2:
            return "响应太短", True, []
        byte_count = pdu[1]
        data = pdu[2:2 + byte_count]
        values = [((data[i // 8] >> (i % 8)) & 1) if i // 8 < len(data) else 0
                  for i in range(byte_count * 8)]
        shown = ["%d:%s" % (addr + i, "ON" if v else "OFF") for i, v in enumerate(values[:64])]
        suffix = "，…共 %d 位" % len(values) if len(values) > 64 else ""
        return "读到 " + "，".join(shown) + suffix, False, values
    if fc in (3, 4):
        if len(pdu) < 2:
            return "响应太短", True, []
        byte_count = pdu[1]
        values = []
        for i in range(byte_count // 2):
            if 4 + i * 2 <= len(pdu):
                values.append(struct.unpack(">H", pdu[2 + i * 2:4 + i * 2])[0])
        shown = ["%d=%d" % (addr + i, v) for i, v in enumerate(values[:64])]
        suffix = "，…共 %d 个" % len(values) if len(values) > 64 else ""
        return "读到 " + "，".join(shown) + suffix, False, values
    if fc == 5 and len(pdu) >= 5:
        raddr, raw = struct.unpack(">HH", pdu[1:5])
        return "线圈 %d 已%s" % (raddr, "打开" if raw == 0xFF00 else "关闭"), False, []
    if fc == 6 and len(pdu) >= 5:
        raddr, value = struct.unpack(">HH", pdu[1:5])
        return "保持寄存器 %d 已写成 %d" % (raddr, value), False, []
    if fc in (15, 16) and len(pdu) >= 5:
        raddr, qty = struct.unpack(">HH", pdu[1:5])
        return "已写入 %d 个%s（%d 起）" % (qty, AREA_LABEL[area], raddr), False, []
    return "响应已收到（%d 字节）" % len(pdu), False, []


class _Reader:
    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline
        self.buf = bytearray()

    def read_exact(self, n):
        while len(self.buf) < n:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timeout")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(n - len(self.buf))
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


def _connect(conn):
    try:
        return socket.create_connection((conn["host"], conn["port"]),
                                        timeout=conn["timeoutSec"])
    except socket.gaierror:
        raise ConnectionError("主机名解析失败：%s，检查 IP/主机名" % conn["host"])
    except ConnectionRefusedError:
        raise ConnectionError("连接被拒绝：%s:%d 没开或 IP 不对" % (conn["host"], conn["port"]))
    except (socket.timeout, TimeoutError):
        raise ConnectionError("连接超时：%s:%d 在 %ss 内连不上（检查 IP、端口、防火墙）"
                              % (conn["host"], conn["port"], conn["timeoutSec"]))
    except OSError as e:
        raise ConnectionError("连接失败：%s" % e)


def _log_scope(conn):
    slave = MANAGER.local_slave_for(conn) if MANAGER is not None else None
    return {"master_id": conn.get("id") or None,
            "slave_id": slave.id if slave else None,
            "port": conn["port"]}


def master_test(raw_conn):
    conn = sanitize_conn(raw_conn)
    scope = _log_scope(conn)
    started = time.monotonic()
    try:
        sock = _connect(conn)
    except ConnectionError as e:
        log("error", "主站调试 测试连接 %s %s:%d 失败：%s"
            % (conn["name"], conn["host"], conn["port"], e), **scope)
        return {"text": str(e), "error": True}
    ms = int((time.monotonic() - started) * 1000)
    sock.close()
    log("conn", "主站调试 测试连接 %s %s:%d 成功（%d ms）"
        % (conn["name"], conn["host"], conn["port"], ms), **scope)
    return {"text": "连接成功：%s:%d 可以连通（%d ms）。协议 %s，Unit ID %d，发送读写再确认从站响应。"
            % (conn["host"], conn["port"], ms,
               "TCP 转 RTU" if conn["protocol"] == "rtu" else "标准 Modbus TCP",
               conn["unitId"]),
            "error": False}


def master_transact(raw_conn, fc, addr, pdu, label, poll=False):
    """Send one PDU and read the response. Returns a result dict with
    requestHex/responseHex/text/error/values. Polling successes stay out
    of the log; errors always log, tagged with master/slave ids."""
    conn = sanitize_conn(raw_conn)
    scope = _log_scope(conn)
    unit = conn["unitId"]
    tid = next_tid()
    if conn["protocol"] == "rtu":
        frame = bytes([unit]) + pdu
        frame += crc16(frame)
    else:
        frame = struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu
    result = {"requestHex": hexs(frame), "responseHex": "", "text": "",
              "error": False, "values": []}
    is_write = fc in (5, 6, 15, 16)
    if unit == 0 and not is_write:
        result["requestHex"] = ""
        result["text"] = "Unit ID 0 是广播地址，只能写、不能读。把连接的 Unit ID 改成从站站号再读。"
        result["error"] = True
        log("error", "%s %s：%s" % (label, conn["name"], result["text"]), **scope)
        return result
    try:
        sock = _connect(conn)
    except ConnectionError as e:
        result["text"] = str(e)
        result["error"] = True
        log("error", "%s 连接 %s %s:%d 失败：%s"
            % (label, conn["name"], conn["host"], conn["port"], e), **scope)
        return result
    if not poll:
        log("conn", "%s 上线 %s -> %s:%d Unit %d（%s）"
            % (label, conn["name"], conn["host"], conn["port"], unit,
               "TCP 转 RTU" if conn["protocol"] == "rtu" else "标准 Modbus TCP"), **scope)
    try:
        sock.sendall(frame)
        if not poll:
            log(["write", "frame"] if is_write else ["frame"],
                "%s 发送 %s %s:%d Unit %d %s"
                % (label, conn["name"], conn["host"], conn["port"], unit, pdu_summary(pdu)),
                hexs(frame), **scope)
        if unit == 0:
            result["responseHex"] = "—（广播无响应）"
            result["text"] = "广播写已发送到 %s:%d（Unit ID 0 从站不回响应）" % (conn["host"], conn["port"])
            return result
        deadline = time.monotonic() + conn["timeoutSec"]
        reader = _Reader(sock, deadline)
        notes = []
        if conn["protocol"] == "rtu":
            head = reader.read_exact(2)
            runit, rfc = head[0], head[1]
            if rfc & 0x80:
                rest = reader.read_exact(3)
                resp_frame = head + rest
                resp_pdu = resp_frame[1:-2]
            elif rfc in (1, 2, 3, 4):
                bc = reader.read_exact(1)
                rest = reader.read_exact(bc[0] + 2)
                resp_frame = head + bc + rest
                resp_pdu = resp_frame[1:-2]
            elif rfc in (5, 6, 15, 16):
                rest = reader.read_exact(6)
                resp_frame = head + rest
                resp_pdu = resp_frame[1:-2]
            else:
                resp_frame = head + bytes(reader.buf)
                resp_pdu = resp_frame[1:]
                notes.append("响应功能码 FC%02d 不认识" % rfc)
            if len(resp_frame) >= 4 and crc16(resp_frame[:-2]) != resp_frame[-2:]:
                notes.append("响应 CRC 校验不对")
            if runit != unit:
                notes.append("响应 Unit ID %d 和请求 %d 不一致" % (runit, unit))
        else:
            header = reader.read_exact(7)
            rtid, _pid, length, runit = struct.unpack(">HHHB", header)
            if length < 2 or length > 260:
                raise ConnectionError("响应 MBAP 长度异常（len=%d），对方可能不是标准 Modbus TCP，检查协议选择" % length)
            resp_pdu = reader.read_exact(length - 1)
            resp_frame = header + resp_pdu
            if rtid != tid:
                notes.append("响应事务 ID %d 和请求 %d 不一致" % (rtid, tid))
            if runit != unit:
                notes.append("响应 Unit ID %d 和请求 %d 不一致" % (runit, unit))
        text, is_error, values = parse_response(fc, addr, resp_pdu)
        if notes:
            text += "（" + "；".join(notes) + "）"
            is_error = True
        result["responseHex"] = hexs(resp_frame)
        result["text"] = text
        result["error"] = is_error
        result["values"] = values
        if is_error or not poll:
            log(["error", "frame"] if is_error else ["frame"],
                "%s 响应 %s FC%02d：%s" % (label, conn["name"], fc, text),
                hexs(resp_frame), **scope)
        return result
    except (socket.timeout, TimeoutError):
        result["text"] = ("超时：%ss 内没收到响应（检查 IP/端口/Unit ID/协议是否选对，"
                          "标准 TCP 和 TCP 转 RTU 不能混用）" % conn["timeoutSec"])
        result["error"] = True
        log("error", "%s %s %s:%d 超时无响应" % (label, conn["name"], conn["host"], conn["port"]),
            hexs(frame), **scope)
        return result
    except ConnectionError as e:
        result["text"] = str(e) if str(e) != "closed" else "对方关闭了连接，没收到完整响应"
        result["error"] = True
        log("error", "%s %s：%s" % (label, conn["name"], result["text"]), hexs(frame), **scope)
        return result
    except OSError as e:
        result["text"] = "发送/接收失败：%s" % e
        result["error"] = True
        log("error", "%s %s：%s" % (label, conn["name"], result["text"]), hexs(frame), **scope)
        return result
    finally:
        try:
            sock.close()
        except OSError:
            pass
        if not poll:
            log("conn", "%s 下线 %s（%s:%d）" % (label, conn["name"], conn["host"], conn["port"]),
                **scope)


def master_exchange(raw_conn, fc, addr, raw_value):
    fc = int(fc)
    addr = int(addr)
    if not (0 <= addr <= 65535):
        raise ValueError("地址要在 0~65535")
    pdu = build_pdu(fc, addr, raw_value)
    return master_transact(raw_conn, fc, addr, pdu, "主站调试")


def master_scan(raw_conn, area, start, count, poll=False):
    if area not in AREAS:
        raise ValueError("区域不对")
    start, count = int(start), int(count)
    if not (0 <= start <= 65535):
        raise ValueError("扫描起始地址要在 0~65535")
    max_qty = 2000 if area in BIT_AREAS else 125
    if not (1 <= count <= max_qty):
        raise ValueError("扫描数量要在 1~%d" % max_qty)
    fc = AREA_READ_FC[area]
    pdu = struct.pack(">BHH", fc, start, count)
    result = master_transact(raw_conn, fc, start, pdu, "主站扫描", poll=poll)
    result["values"] = result["values"][:count]
    result["area"] = area
    result["start"] = start
    result["count"] = count
    return result


def master_write(raw_conn, area, address, value):
    if area not in ("coil", "holding"):
        raise ValueError("只有线圈和保持寄存器能写")
    address = int(address)
    if not (0 <= address <= 65535):
        raise ValueError("地址要在 0~65535")
    if area == "coil":
        v = 1 if value else 0
        pdu = struct.pack(">BHH", 5, address, 0xFF00 if v else 0x0000)
        return master_transact(raw_conn, 5, address, pdu, "主站写入")
    v = int(value)
    if not (0 <= v <= 65535):
        raise ValueError("寄存器值要在 0~65535")
    pdu = struct.pack(">BHH", 6, address, v)
    return master_transact(raw_conn, 6, address, pdu, "主站写入")


# ---------------------------------------------------------------- web layer
# FastAPI only: every page/API route below is a FastAPI route with Pydantic
# request models. Sync handlers run in FastAPI's threadpool, so blocking
# Modbus socket work never stalls the event loop.

PAGE = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Modbus 本地调试工具</title>
<style>
:root{color-scheme:light dark;--bg:#dfe5ee;--surface:#f4f7fb;--surface2:#e6ecf5;--text:#16202e;--dim:#5b6b80;--border:#b9c6d8;--accent:#128a43;--on-accent:#ffffff;--amber:#b97a08;--red:#c62f2f;--led-off:#9fb0c4}
@media (prefers-color-scheme:dark){:root{--bg:#10151d;--surface:#1a2230;--surface2:#232f42;--text:#e8eef7;--dim:#93a4bb;--border:#2f3e55;--accent:#2ee06f;--on-accent:#062b16;--amber:#ffb224;--red:#ff7a7a;--led-off:#43536b}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--text);font-family:system-ui,"PingFang SC","Microsoft YaHei",sans-serif;margin:0}
.wrap{max-width:1024px;margin:0 auto;padding:16px 12px 40px}
@media (min-width:640px){.wrap{padding:16px 20px 40px}}
h2{font-size:18px;margin:0}
h3{font-size:16px;margin:0}
h4{font-size:15px;margin:0}
button,select,input,textarea{font:inherit;color:var(--text)}
button,select,input:not([type=checkbox],[type=radio]){min-height:36px}
.btn{border:1px solid var(--border);background:var(--surface2);border-radius:8px;padding:8px 12px;font-size:14px;font-weight:500;cursor:pointer}
.btn:disabled{opacity:.5;cursor:default}
.btn-primary{border:0;background:var(--accent);color:var(--on-accent);border-radius:8px;padding:8px 16px;font-size:14px;font-weight:700;cursor:pointer}
.btn-active{border:0;background:var(--accent);color:var(--on-accent);border-radius:8px;padding:8px 12px;font-size:14px;font-weight:700;cursor:pointer}
.btn-danger{border:1px solid var(--red);background:transparent;color:var(--red);border-radius:8px;padding:8px 12px;font-size:14px;font-weight:500;cursor:pointer}
.input{width:100%;border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:8px 12px;font-size:16px}
.label{display:block;font-size:14px;color:var(--dim);margin-bottom:4px}
.card{border:1px solid var(--border);background:var(--surface);border-radius:12px;padding:12px;margin-top:16px}
@media (min-width:640px){.card{padding:16px}}
.desc{font-size:14px;line-height:1.6;color:var(--dim);margin:8px 0 0}
.meta{font-size:14px;color:var(--dim)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.flexwrap{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.notice{background:var(--surface2);border-radius:8px;padding:8px 12px;font-size:14px;margin:8px 0 0}
.hidden{display:none!important}
.led{width:14px;height:14px;border-radius:9999px;background:var(--led-off);box-shadow:inset 0 1px 2px rgba(0,0,0,.45);flex:none;display:inline-block;vertical-align:middle}
.led-on{background:var(--accent);box-shadow:0 0 10px var(--accent),inset 0 1px 2px rgba(255,255,255,.5)}
.area-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:12px;text-align:center}
.area-btn{border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:8px 4px;cursor:pointer}
.area-btn[aria-pressed=true]{border-color:var(--accent);background:var(--surface2)}
.area-btn b{display:block;font-size:14px}
.area-btn span{display:block;font-size:12px;color:var(--dim)}
.bit-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:12px}
@media (min-width:640px){.bit-grid{grid-template-columns:repeat(4,1fr)}}
@media (min-width:1024px){.bit-grid{grid-template-columns:repeat(6,1fr)}}
.bit-cell{border:1px solid var(--border);border-radius:8px;padding:8px;background:var(--surface2)}
.bit-cell.undef{border-style:dashed;background:transparent}
.bit-main{display:block;width:100%;text-align:left;background:none;border:0;padding:0;cursor:pointer;color:var(--text)}
.reg-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px;margin-top:8px}
@media (min-width:640px){.reg-grid{grid-template-columns:repeat(5,1fr)}}
@media (min-width:1024px){.reg-grid{grid-template-columns:repeat(10,1fr)}}
.reg-cell{border:1px solid var(--border);border-radius:6px;padding:6px 4px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;color:var(--dim);background:transparent;cursor:pointer}
.reg-cell.defined{border-color:var(--accent);background:var(--surface2)}
.reg-cell b{display:block;font-size:14px;color:var(--text)}
.point-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:10px 0;border-bottom:1px solid var(--border)}
.point-row:last-child{border-bottom:0}
.bigval{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:24px;font-weight:700}
.badge-ro{color:var(--red);font-weight:700;font-size:12px}
.badge-beh{color:var(--amber);font-size:12px;font-weight:500}
.search{width:144px;border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:8px 12px;font-size:14px}
.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px}
@media (min-width:640px){.form-grid{grid-template-columns:repeat(4,1fr)}}
.form-grid .span2{grid-column:span 2}
@media (min-width:640px){.form-grid .span2{grid-column:span 1}}
.result-box{background:var(--surface2);border-radius:8px;padding:12px;margin-top:12px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:14px;line-height:1.6;word-break:break-all}
.result-box p{margin:0}
.log-box{height:320px;overflow-y:auto;border:1px solid var(--border);background:var(--surface2);border-radius:8px;padding:10px 12px;margin-top:12px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;line-height:1.5}
.log-box p{margin:0;padding:1px 0;word-break:break-all}
.log-dim{color:var(--dim)}
.log-err{color:var(--red);font-weight:700}
.log-write{color:var(--amber);font-weight:700}
.log-conn{color:var(--accent);font-weight:700}
.log-delta{color:var(--amber)}
.log-filter{width:auto}
ol.steps{margin:8px 0 0;padding-left:20px;font-size:14px;line-height:1.6;color:var(--dim)}
ol.steps code{font-family:ui-monospace,Menlo,Consolas,monospace;color:var(--text)}
.code-view{max-height:384px;overflow:auto;background:var(--surface2);border-radius:8px;padding:12px;margin-top:12px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11px;line-height:1.5;white-space:pre}
.import-text{width:100%;height:128px;border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:12px;margin-top:8px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:14px}
.yaml-text{width:100%;height:46dvh;border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:12px;margin-top:8px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:14px;line-height:1.6}
.webport-form{display:flex;flex-wrap:wrap;align-items:flex-end;gap:8px;margin-top:16px}
.webport-input{width:128px}
.modal-bg{position:fixed;inset:0;z-index:50;display:flex;align-items:flex-end;background:rgba(0,0,0,.6)}
@media (min-width:640px){.modal-bg{align-items:center;justify-content:center}}
.modal{max-height:92dvh;width:100%;overflow-y:auto;border-radius:16px 16px 0 0;background:var(--surface);padding:16px;padding-bottom:max(16px,env(safe-area-inset-bottom))}
@media (min-width:640px){.modal{max-width:512px;border-radius:16px}.modal.wide{max-width:768px}}
.modal-head{display:flex;align-items:center;margin-bottom:12px}
.modal-head h2{font-size:18px}
.modal-form{display:grid;gap:12px}
.modal-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.modal-grid .span2{grid-column:span 2}
.error-text{color:var(--red);font-size:14px;font-weight:500;margin:0}
.warn-text{color:var(--amber);font-size:14px;margin:8px 0 0}
.empty{font-size:14px;color:var(--dim);padding:12px 0;margin:0}
footer{margin-top:20px;font-size:13px;color:var(--dim);line-height:1.6}
.batch-box{background:var(--surface2);border-radius:8px;padding:12px;margin-top:16px}
.scan-card{border:1px solid var(--border);background:var(--surface2);border-radius:12px;padding:12px;margin-top:16px}
.scan-area{border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:12px;margin-top:12px}
.scan-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin-top:8px}
@media (min-width:640px){.scan-grid{grid-template-columns:repeat(4,1fr)}}
@media (min-width:1024px){.scan-grid{grid-template-columns:repeat(6,1fr)}}
.scan-cell{border:1px solid var(--border);border-radius:6px;padding:6px 8px;background:var(--surface2);text-align:left;width:100%;color:var(--text)}
button.scan-cell{cursor:pointer}
.scan-cell.selected{border-color:var(--accent)}
.scan-cell .addr{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;color:var(--dim)}
.scan-cell .val{float:right;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:14px;font-weight:700}
.scan-cell .nm{display:block;min-height:16px;font-size:12px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.small-input{width:96px;border:1px solid var(--border);background:var(--surface);border-radius:8px;padding:8px 12px}
.watch-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;padding:8px 0;border-bottom:1px solid var(--border)}
.watch-row:last-child{border-bottom:0}
</style></head>
<body>
<div class="wrap">
  <section>
    <div class="flexwrap">
      <button type="button" id="btnPause" class="btn">⏸ 暂停模拟</button>
      <button type="button" id="btnResetValues" class="btn">重置数值</button>
      <button type="button" id="btnDownload" class="btn-primary">⬇ 下载 Python 程序</button>
      <span class="meta" id="saveStatus" role="status">加载中…</span>
    </div>
    <p class="desc">本地 Modbus 调试工具（FastAPI）：添加/编辑从站用 YAML（可粘贴或导入 .yaml 文件），设备、整份配置、主站连接都能导出 YAML；保存立即生效并存到程序旁边的 modbus_config.yaml。主站调试有 slaveCard 四区扫描、全局轮询间隔和指定点位各自的轮询间隔，设置随连接保存。日志按从站/连接分开看并显示时间差 Δ。</p>
    <p id="notice" class="notice hidden" role="status"></p>
  </section>

  <section aria-label="从站列表" style="margin-top:16px">
    <div id="slaveTabs" class="flexwrap"></div>
    <div id="simSlaveCard" class="card" style="margin-top:12px"><p class="empty">加载中…</p></div>
  </section>

  <section aria-label="点位" class="card">
    <div class="flexwrap">
      <h2 id="pointsTitle">点位</h2>
      <span style="margin-left:auto" class="flexwrap">
        <input id="search" class="search" aria-label="搜索点位名称或地址" placeholder="搜名称/地址">
        <button type="button" id="btnAddPoint" class="btn-primary">＋ 新增点位</button>
      </span>
    </div>
    <p id="pointsHint" class="desc"></p>
    <div id="pointsBody"></div>
    <div id="batchArea"></div>
  </section>

  <section aria-label="主站调试" class="card">
    <h2>主站调试（连接从站）</h2>
    <p class="desc">创建连接去连 Modbus 从站，协议可选标准 Modbus TCP，或 TCP 转 RTU（RTU over TCP，带 CRC，适合串口服务器/网关）。下面 slaveCard 四区都能扫描（起始地址+扫描数量），可设全局轮询间隔，指定点位还能各自设间隔；扫描范围、轮询和监视点都随连接保存，也可 YAML 导入/导出。这里发送是真连接。</p>
    <div id="masterTabs" class="flexwrap" style="margin-top:12px"></div>
    <div id="masterBody"></div>
    <div id="masterResult"></div>
  </section>

  <section aria-label="日志" class="card">
    <div class="flexwrap">
      <h2>日志</h2>
      <span class="meta">点上面的从站或主站连接，这里就只显示它自己的日志；Δ 是和上一条日志的时间差。主站上下线、报文、写入、异常、配置变更都记在这里，也写到日志文件 <span class="mono" id="logFileName">modbus_sim.log</span></span>
    </div>
    <div id="logScope" class="flexwrap" style="margin-top:12px" role="group" aria-label="日志范围"></div>
    <div class="flexwrap" style="margin-top:12px;align-items:flex-end">
      <label><span class="label" id="logFilterLabel">类型过滤</span>
        <select id="logFilter" class="input log-filter" aria-label="日志类型过滤">
          <option value="all">全部</option>
          <option value="conn">连接（上下线）</option>
          <option value="frame">报文</option>
          <option value="write">写入</option>
          <option value="error">异常</option>
          <option value="system">系统</option>
          <option value="config">配置</option>
        </select>
      </label>
      <button type="button" class="btn" id="btnLogDelta">隐藏时间差 Δ</button>
      <button type="button" class="btn" id="btnLogScroll">暂停滚动</button>
      <button type="button" class="btn" id="btnLogClear">清空日志</button>
      <button type="button" class="btn" id="btnLogExport">导出日志</button>
    </div>
    <div id="logBox" class="log-box" aria-label="日志内容"></div>
  </section>

  <section aria-label="程序与导入导出" class="card">
    <h2>Python 程序与导入 / 导出</h2>
    <ol class="steps">
      <li>当前程序版本 <code id="stepVersion">–</code>（FastAPI 重构），配置保存在 <code id="stepConfigPath">modbus_config.yaml</code>，在这个网页里改完保存立即生效，下次运行自动加载；接口文档在 <code>/docs</code>。</li>
      <li>添加/编辑从站用 YAML：粘贴或导入 .yaml 文件；单个设备、整份配置、主站连接都能导出 YAML 再导入回来。</li>
      <li>上位机/ESP32 连电脑的局域网 IP + 从站端口 + Unit ID，就是标准 Modbus TCP 从站（或 TCP 转 RTU，取决于从站监听协议）。</li>
    </ol>
    <div class="flexwrap" style="margin-top:12px">
      <button type="button" class="btn-primary" id="btnDownload2">⬇ 下载 modbus_sim.py</button>
      <button type="button" class="btn" id="btnCopyCode">复制代码</button>
      <button type="button" class="btn" id="btnViewCode">查看代码</button>
      <button type="button" class="btn" id="btnExportYaml">导出配置 YAML</button>
      <button type="button" class="btn" id="btnExportMasters">导出连接 YAML</button>
      <button type="button" class="btn" id="btnExportJson">导出配置 JSON</button>
      <button type="button" class="btn" id="btnExportCsv">导出点位 CSV</button>
    </div>
    <pre id="codeView" class="code-view hidden"></pre>
    <form id="webPortForm" class="webport-form">
      <label><span class="label">网页端口（重启程序后生效）</span>
        <input name="webPort" id="webPortInput" type="number" min="1" max="65535" class="input webport-input">
      </label>
      <button type="submit" class="btn">保存端口</button>
    </form>
    <h3 style="margin-top:20px">导入配置（替换当前配置）</h3>
    <p class="desc">支持整份配置 YAML（推荐，含主站扫描/轮询设置）、旧 JSON，或 CSV。CSV 每行一个点位：<span class="mono" style="font-size:12px">area,address,name,value,writable,behavior,interval,step,min,max</span>，area 可写 coil / discrete / holding / input 或中文。</p>
    <div class="flexwrap" style="margin-top:8px">
      <label class="btn" style="cursor:pointer">选择 YAML / JSON / CSV 文件
        <input type="file" id="importFile" accept=".yaml,.yml,.json,.csv,.txt" aria-label="选择要导入的 YAML、JSON 或 CSV 文件" class="hidden">
      </label>
    </div>
    <textarea id="importText" class="import-text" aria-label="粘贴要导入的 YAML、JSON 或 CSV" placeholder="slaves:&#10;  - name: 1号从站&#10;    unit_id: 1&#10;    port: 502&#10;    counts: {coil: 24, discrete: 16, holding: 1000, input: 100}"></textarea>
    <div class="flexwrap" style="margin-top:8px">
      <button type="button" id="btnImport" class="btn-primary">导入</button>
      <button type="button" id="btnResetExample" class="btn">恢复示例配置</button>
    </div>
  </section>
  <footer>程序版本 <span id="version">–</span> · 网页引擎 <span id="webEngine">FastAPI</span> · 配置文件 <span id="configPath">–</span> · 在这个网页里改的从站、点位、连接和界面状态都会保存到 YAML，重启程序不丢失。</footer>
</div>
<div id="modalRoot"></div>
<script>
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
  cfg: null, values: {}, version: "", webPort: 0, webEngine: "", configFile: "", logFile: "",
  portErrors: {}, running: true, slaveId: "", masterId: "", area: "coil",
  search: "", rangeStart: 0, editor: null, notice: "",
  logs: [], logSince: 0, logScope: {kind: "all", id: ""}, logFilter: "all",
  logScroll: true, showDelta: true,
  fc: 3, masterAddr: "0", masterValue: "10", masterResult: null,
  scanResults: {}, watchValues: {}, polling: false, writeTarget: null,
  batchOpen: false, confirmImport: false, confirmReset: false, codeShown: false,
  uiInit: false, saveTimer: null
};
var pollDue = {};
var pollInFlight = {};
function $(id) { return document.getElementById(id); }
function esc(s) {
  return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function uid() { return Math.random().toString(36).slice(2, 9) + Date.now().toString(36).slice(-4); }
function clone(o) { return JSON.parse(JSON.stringify(o)); }
function refAddr(area, addr) { var r = String(AREA[area].ref + addr); while (r.length < 5) r = "0" + r; return r; }
function protocolLabel(p) { return p === "rtu" ? "TCP 转 RTU（RTU over TCP）" : "标准 Modbus TCP"; }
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
  if (S.saveTimer) clearTimeout(S.saveTimer);
  S.saveTimer = setTimeout(function () {
    api("/api/config", {config: S.cfg, quiet: true}).then(function (data) {
      S.cfg = data.config;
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
  $("btnPause").textContent = S.running ? "⏸ 暂停模拟" : "▶ 继续模拟";
  $("btnPause").className = S.running ? "btn" : "btn-primary";
  $("saveStatus").textContent = S.cfg
    ? "配置已保存到 " + (S.configFile.split("/").pop() || "modbus_config.yaml") + " · " + S.webEngine
    : "加载中…";
  $("version").textContent = S.version || "–";
  $("stepVersion").textContent = S.version || "–";
  $("webEngine").textContent = S.webEngine || "FastAPI";
  $("configPath").textContent = S.configFile || "–";
  $("stepConfigPath").textContent = S.configFile || "modbus_config.yaml";
  if (S.logFile) $("logFileName").textContent = S.logFile.split("/").pop();
  var wp = $("webPortInput");
  if (document.activeElement !== wp && S.cfg) wp.value = S.cfg.webPort;
}
function renderSlaveTabs() {
  var slave = curSlave();
  var html = "";
  S.cfg.slaves.forEach(function (s) {
    html += '<button type="button" class="' + (slave && s.id === slave.id ? "btn-active" : "btn") +
      '" aria-pressed="' + (slave && s.id === slave.id) + '" data-action="select-slave" data-id="' + esc(s.id) + '">' +
      esc(s.name) + ' <span class="mono" style="font-size:12px;opacity:.8">U' + s.unitId + " :" + s.port +
      (s.protocol === "rtu" ? " RTU" : "") + "</span></button>";
  });
  html += '<button type="button" class="btn" data-action="add-slave">＋ 添加从站（YAML）</button>';
  $("slaveTabs").innerHTML = html;
}
function renderSlaveCard() {
  var slave = curSlave();
  if (!slave) { $("simSlaveCard").innerHTML = '<p class="empty">还没有从站。</p>'; return; }
  var html = '<div class="flexwrap" style="gap:8px 16px">' +
    '<span style="font-weight:700"><span class="led' + (S.running ? " led-on" : "") + '"></span> ' + esc(slave.name) + "</span>" +
    '<span class="mono" style="font-size:14px">Unit ID ' + slave.unitId + " · TCP 端口 " + slave.port + "</span>" +
    '<span class="meta">' + protocolLabel(slave.protocol) + " · 主站连接：电脑的局域网 IP : " + slave.port + "，站号填 " + slave.unitId + "</span>" +
    '<span style="margin-left:auto" class="flexwrap">' +
    '<button type="button" class="btn" data-action="export-device" data-id="' + esc(slave.id) + '">导出设备 YAML</button>' +
    '<button type="button" class="btn" data-action="edit-slave">编辑从站（YAML）</button></span></div>';
  if (slave.port < 1024) {
    html += '<p class="warn-text">提示：' + slave.port + " 是特权端口，Linux/macOS 上运行可能要 sudo，或者把端口改成 1502 这类高端口（主站那边也要改一致）。</p>";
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
  $("simSlaveCard").innerHTML = html;
}
function pointBadges(p) {
  var html = "";
  if (p && !p.writable && AREA[p.area].writable) html += '<span class="badge-ro">只读 · 主站写不进</span> ';
  if (p && !AREA[p.area].writable) html += '<span class="meta" style="font-size:12px">主站只读区</span> ';
  if (p && p.behavior.kind !== "static") html += '<span class="badge-beh">' + esc(behaviorLabel(p.behavior)) + "</span>";
  return html;
}
function pointRowHtml(p, showArea) {
  var v = valueOf(p.slaveId, p.area, p.address);
  var bit = AREA[p.area].bit;
  var html = '<div class="point-row"><span class="mono meta" style="font-size:14px">' +
    (showArea ? AREA[p.area].label + " " : "") + p.address +
    ' <span style="font-size:12px">(' + refAddr(p.area, p.address) + ')</span></span>' +
    '<span style="min-width:96px;font-weight:500">' + esc(p.name || "未命名") + "</span>";
  if (bit) {
    html += '<button type="button" class="btn" data-action="toggle-bit" data-slave="' + esc(p.slaveId) +
      '" data-area="' + p.area + '" data-addr="' + p.address + '" aria-label="切换 ' + esc(p.name || p.address) +
      "，当前 " + (v ? "ON" : "OFF") + '"><span class="led' + (v ? " led-on" : "") + '"></span> ' + (v ? "ON" : "OFF") + "</button>";
  } else {
    var hex = v.toString(16).toUpperCase();
    while (hex.length < 4) hex = "0" + hex;
    html += '<span class="bigval">' + v + '</span><span class="mono meta" style="font-size:12px">0x' + hex + "</span>" +
      '<form data-form="local-set" data-slave="' + esc(p.slaveId) + '" data-area="' + p.area + '" data-addr="' + p.address +
      '" class="flexwrap" style="gap:4px"><input name="v" type="number" min="0" max="65535" value="' + v +
      '" aria-label="本地改值 ' + esc(p.name || p.address) + '" class="small-input" style="width:96px;padding:6px 8px">' +
      '<button type="submit" class="btn">改值</button></form>';
  }
  html += "<span>" + pointBadges(p) + '</span>' +
    '<button type="button" class="btn" style="margin-left:auto" data-action="edit-point" data-area="' + p.area +
    '" data-addr="' + p.address + '">编辑</button></div>';
  return html;
}
function pagerHtml(count, pageSize) {
  var start = S.rangeStart;
  return '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn" data-action="page-prev" data-size="' + pageSize + '"' + (start === 0 ? " disabled" : "") + ">← 上一页</button>" +
    '<span class="mono meta">' + start + " ~ " + Math.min(count - 1, start + pageSize - 1) + " / 共 " + count + "</span>" +
    '<button type="button" class="btn" data-action="page-next" data-size="' + pageSize + '"' + (start + pageSize >= count ? " disabled" : "") + ">下一页 →</button>" +
    '<form data-form="page-jump" class="flexwrap" style="gap:4px"><input name="jump" type="number" min="0" max="' + (count - 1) +
    '" aria-label="跳转到地址" placeholder="跳到地址" class="small-input"><button type="submit" class="btn">跳转</button></form></div>';
}
function renderPoints() {
  var slave = curSlave();
  if (!slave) return;
  var area = S.area;
  var count = areaCount(slave, area);
  $("pointsTitle").innerHTML = AREA[area].label +
    ' <span class="mono meta" style="font-size:14px;font-weight:400">地址 0~' + Math.max(0, count - 1) +
    "（" + refAddr(area, 0) + " 起）</span>";
  $("pointsHint").textContent = AREA[area].bit
    ? "点格子切换 ON/OFF（这是本地模拟改值）；带「只读」的点位，主站用 FC05/15 写会被拒绝。"
    : "数值会按行为自动变化；本地可直接改值。带「只读」的寄存器，主站用 FC06/16 写会被拒绝。";
  var q = S.search.trim();
  var html = "";
  if (q) {
    var results = S.cfg.points.filter(function (p) {
      return p.slaveId === slave.id && (p.name.indexOf(q) >= 0 || String(p.address) === q);
    }).sort(function (a, b) { return a.area.localeCompare(b.area) || a.address - b.address; });
    if (!results.length) html = '<p class="empty">没找到匹配的已定义点位。</p>';
    results.forEach(function (p) { html += pointRowHtml(p, true); });
    $("pointsBody").innerHTML = html;
    renderBatch();
    return;
  }
  var pageSize = AREA[area].bit ? (count <= 48 ? Math.max(count, 1) : 24) : 20;
  if (S.rangeStart >= count && count > 0) S.rangeStart = 0;
  var addrs = [];
  for (var i = 0; i < pageSize; i++) if (S.rangeStart + i < count) addrs.push(S.rangeStart + i);
  if (AREA[area].bit) {
    html += '<div class="bit-grid">';
    addrs.forEach(function (addr) {
      var p = pointAt(slave.id, area, addr);
      var v = valueOf(slave.id, area, addr);
      html += '<div class="bit-cell' + (p ? "" : " undef") + '">' +
        '<button type="button" class="bit-main" data-action="toggle-bit" data-slave="' + esc(slave.id) +
        '" data-area="' + area + '" data-addr="' + addr + '" aria-label="切换' + AREA[area].label + " " + addr +
        (p && p.name ? " " + esc(p.name) : "") + "，当前 " + (v ? "ON" : "OFF") + '">' +
        '<span class="led' + (v ? " led-on" : "") + '"></span> <span class="mono" style="font-weight:700">' + addr + "</span>" +
        '<span class="mono" style="float:right;font-weight:700;color:' + (v ? "var(--accent)" : "var(--dim)") + '">' + (v ? "ON" : "OFF") + "</span>" +
        '<span style="display:block;min-height:20px;margin-top:4px;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' +
        esc(p && p.name ? p.name : "未定义") + "</span></button>" +
        '<span style="display:flex;align-items:center;gap:4px;font-size:12px;margin-top:4px">' + pointBadges(p) +
        '<button type="button" data-action="edit-point" data-area="' + area + '" data-addr="' + addr +
        '" aria-label="编辑' + AREA[area].label + " " + addr +
        '" style="margin-left:auto;background:none;border:0;color:var(--dim);text-decoration:underline;cursor:pointer;font-size:12px;padding:4px 8px">' +
        (p ? "编辑" : "定义") + "</button></span></div>";
    });
    html += "</div>";
    if (count === 0) html += '<p class="empty">这个区数量是 0，在「编辑从站（YAML）」里改 counts，或新增点位时会自动扩。</p>';
    if (count > pageSize) html += pagerHtml(count, pageSize);
  } else {
    var defined = S.cfg.points.filter(function (p) { return p.slaveId === slave.id && p.area === area; })
      .sort(function (a, b) { return a.address - b.address; });
    if (!defined.length) {
      html += '<p class="empty">还没有定义' + AREA[area].label + "点位。未定义地址读出来都是 0；点「新增点位」或在下面地址一览里点一个地址来定义。</p>";
    }
    defined.forEach(function (p) { html += pointRowHtml(p, false); });
    html += '<h3 style="margin-top:16px;font-size:14px;color:var(--dim)">地址一览（点任意地址定义/编辑，未定义读 0）</h3><div class="reg-grid">';
    addrs.forEach(function (addr) {
      var p = pointAt(slave.id, area, addr);
      var v = valueOf(slave.id, area, addr);
      html += '<button type="button" class="reg-cell' + (p ? " defined" : "") + '" data-action="edit-point" data-area="' +
        area + '" data-addr="' + addr + '" aria-label="地址 ' + addr + "，当前值 " + v + (p ? "，" + esc(p.name) : "，未定义") +
        '">' + addr + "<b>" + v + "</b></button>";
    });
    html += "</div>";
    if (count > pageSize) html += pagerHtml(count, pageSize);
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

function renderMaster() {
  var master = curMaster();
  var html = "";
  S.cfg.masters.forEach(function (m) {
    html += '<button type="button" class="' + (master && m.id === master.id ? "btn-active" : "btn") +
      '" aria-pressed="' + (master && m.id === master.id) + '" data-action="select-master" data-id="' + esc(m.id) + '">' +
      esc(m.name) + ' <span class="mono" style="font-size:12px;opacity:.8">' + esc(m.host) + ":" + m.port +
      " U" + m.unitId + " " + (m.protocol === "rtu" ? "RTU" : "TCP") + "</span></button>";
  });
  html += '<button type="button" class="btn" data-action="add-master">＋ 添加连接</button>';
  $("masterTabs").innerHTML = html;
  if (!master) {
    $("masterBody").innerHTML = '<p class="empty">还没有连接，点「添加连接」填从站的 IP、端口和 Unit ID。</p>';
    renderMasterResult();
    return;
  }
  var fcOptions = [[1, "FC01 读线圈"], [2, "FC02 读离散输入"], [3, "FC03 读保持寄存器"], [4, "FC04 读输入寄存器"],
    [5, "FC05 写单个线圈"], [6, "FC06 写单个寄存器"], [15, "FC15 写多个线圈"], [16, "FC16 写多个寄存器"]];
  var isRead = S.fc <= 4;
  var isMulti = S.fc === 15 || S.fc === 16;
  var valueLabel = isRead ? "读取数量" : S.fc === 5 ? "值（1=ON，0=OFF）" : isMulti ? "值列表（逗号分开）" : "写入值";
  html = '<div class="flexwrap" style="margin-top:12px;gap:4px 16px">' +
    '<span class="mono" style="font-size:14px">' + esc(master.host) + ":" + master.port + " · Unit ID " + master.unitId + "</span>" +
    '<span class="meta">' + protocolLabel(master.protocol) + " · 超时 " + master.timeoutSec + "s</span>" +
    '<span style="margin-left:auto" class="flexwrap">' +
    '<button type="button" class="btn" data-action="master-test">测试连接</button>' +
    '<button type="button" class="btn" data-action="export-masters">导出连接 YAML</button>' +
    '<button type="button" class="btn" data-action="import-masters">导入连接 YAML</button>' +
    '<button type="button" class="btn" data-action="edit-master">编辑连接</button></span></div>' +
    '<form data-form="master-exec" class="form-grid">' +
    '<label><span class="label">功能码</span><select id="fcSelect" class="input" aria-label="功能码">' +
    fcOptions.map(function (o) {
      return '<option value="' + o[0] + '"' + (S.fc === o[0] ? " selected" : "") + ">" + o[1] + "</option>";
    }).join("") + "</select></label>" +
    '<label><span class="label">起始地址（0 起）</span><input name="addr" id="masterAddr" type="number" min="0" max="65535" value="' + esc(S.masterAddr) + '" class="input"></label>' +
    '<label class="span2"><span class="label">' + valueLabel + '</span><input name="value" id="masterValue" type="text" value="' + esc(S.masterValue) + '" class="input"></label>' +
    '<div style="display:flex;align-items:flex-end"><button type="submit" class="btn-primary" style="width:100%">发送</button></div></form>';
  html += slaveCardHtml(master);
  $("masterBody").innerHTML = html;
  renderMasterResult();
}
function slaveCardHtml(master) {
  var html = '<div id="slaveCard" class="scan-card">' +
    '<div class="flexwrap"><h3>从站卡片 slaveCard · ' + esc(master.name) +
    ' <span class="mono meta" style="font-size:14px;font-weight:400">' + esc(master.host) + ":" + master.port +
    " Unit " + master.unitId + "</span></h3>" +
    '<span style="margin-left:auto" class="flexwrap" >' +
    '<label><span class="label">全局轮询间隔（毫秒）</span>' +
    '<input type="number" min="200" max="3600000" step="100" value="' + master.pollIntervalMs +
    '" aria-label="全局轮询间隔毫秒" class="small-input" style="width:112px" data-setting="poll-interval"></label>' +
    '<button type="button" class="btn" data-action="scan-all" style="align-self:flex-end">全部扫描</button>' +
    '<button type="button" class="' + (S.polling ? "btn" : "btn-primary") + '" aria-pressed="' + S.polling +
    '" data-action="toggle-polling" style="align-self:flex-end">' + (S.polling ? "⏸ 停止轮询" : "▶ 开始轮询") + "</button>" +
    "</span></div>" +
    '<p class="desc">四区各设起始地址和扫描数量，点扫描读一遍；开始轮询后按全局间隔自动刷新四区，监视点位按各自间隔刷新。线圈点格子直接写 ON/OFF，保持寄存器点格子后在下方改值写入。扫描设置和轮询间隔都会保存到 YAML。</p>';
  AREAS.forEach(function (a) {
    var range = master.scan[a];
    var res = S.scanResults[a];
    html += '<div class="scan-area"><div class="flexwrap" style="align-items:flex-end">' +
      '<span style="font-weight:700;padding-bottom:8px">' + AREA[a].label +
      ' <span class="mono meta" style="font-size:12px;font-weight:400">' + AREA[a].readFc + " · " + refAddr(a, 0) + " 起</span></span>" +
      '<label><span class="label">起始地址</span><input type="number" min="0" max="65535" value="' + range.start +
      '" aria-label="' + AREA[a].label + '扫描起始地址" class="small-input" data-setting="scan-start" data-area="' + a + '"></label>' +
      '<label><span class="label">扫描数量</span><input type="number" min="1" max="' + (AREA[a].bit ? 2000 : 125) +
      '" value="' + range.count + '" aria-label="' + AREA[a].label + '扫描数量" class="small-input" data-setting="scan-count" data-area="' + a + '"></label>' +
      '<button type="button" class="btn-primary" data-action="scan-area" data-area="' + a + '">扫描' + AREA[a].label + "</button>" +
      (res && !res.error
        ? '<span class="meta" style="font-size:12px;padding-bottom:8px">' + esc(res.atText || "") + " 读到 " + res.values.length + " 点</span>"
        : "") +
      "</div>";
    if (res && res.error) {
      html += '<p class="error-text" style="margin-top:8px">' + esc(res.error) + "</p>";
    } else if (res) {
      html += '<div class="scan-grid">';
      res.values.forEach(function (v, i) {
        var addr = res.start + i;
        var point = localPointForMaster(master, a, addr);
        var inner = (AREA[a].bit ? '<span class="led' + (v ? " led-on" : "") + '"></span> ' : "") +
          '<span class="addr">' + addr + '</span><span class="val">' + (AREA[a].bit ? (v ? "ON" : "OFF") : v) + "</span>" +
          '<span class="nm">' + esc(point && point.name ? point.name : "") +
          (point && !point.writable && AREA[a].writable ? " · 只读" : "") + "</span>";
        if (a === "coil") {
          html += '<button type="button" class="scan-cell" data-action="scan-write-coil" data-addr="' + addr +
            '" data-value="' + (v ? 0 : 1) + '" aria-label="写线圈 ' + addr + "，当前 " + (v ? "ON" : "OFF") + '，点击切换">' + inner + "</button>";
        } else if (a === "holding") {
          var sel = S.writeTarget && S.writeTarget.area === a && S.writeTarget.address === addr;
          html += '<button type="button" class="scan-cell' + (sel ? " selected" : "") +
            '" data-action="scan-select-holding" data-addr="' + addr + '" aria-label="写保持寄存器 ' + addr + "，当前 " + v + '">' + inner + "</button>";
        } else {
          html += '<div class="scan-cell">' + inner + "</div>";
        }
      });
      html += "</div>";
    } else {
      html += '<p class="empty">还没扫描，点「扫描' + AREA[a].label + '」或开始轮询。</p>';
    }
    if (S.writeTarget && S.writeTarget.area === a) {
      var cur = res && S.writeTarget.address >= res.start && S.writeTarget.address < res.start + res.values.length
        ? res.values[S.writeTarget.address - res.start] : 0;
      html += '<form data-form="scan-write-holding" class="flexwrap" style="margin-top:8px;align-items:flex-end">' +
        '<label><span class="label">写保持寄存器 ' + S.writeTarget.address + '（FC06）</span>' +
        '<input name="wv" type="number" min="0" max="65535" value="' + cur + '" aria-label="写入保持寄存器 ' +
        S.writeTarget.address + ' 的值" class="small-input" style="width:128px"></label>' +
        '<button type="submit" class="btn-primary">写入</button>' +
        '<button type="button" class="btn" data-action="scan-write-cancel">取消</button></form>';
    }
    html += "</div>";
  });
  html += '<div class="scan-area"><h4>指定点位轮询（监视点位）</h4>' +
    '<p class="desc">每个点位可单独设轮询间隔（毫秒），填 0 表示跟随全局间隔。点位列表随连接保存，导入/导出 YAML 也带上。</p>';
  if (!master.watch.length) {
    html += '<p class="empty">还没有监视点位，在下面添加。</p>';
  } else {
    master.watch.forEach(function (w) {
      var wv = S.watchValues[w.id];
      var shown = !wv ? "未读" : wv.error ? "—" : AREA[w.area].bit ? (wv.value ? "ON" : "OFF") : wv.value;
      html += '<div class="watch-row"><span class="mono meta" style="font-size:14px">' + AREA[w.area].label + " " + w.address + "</span>" +
        '<span style="min-width:80px;font-weight:500">' + esc(w.name || "未命名") + "</span>" +
        '<span class="mono" style="font-size:20px;font-weight:700">' + shown + "</span>" +
        (wv && wv.error ? '<span class="error-text">' + esc(wv.error) + "</span>" : "") +
        '<label class="meta" style="display:flex;align-items:center;gap:4px;font-size:14px">间隔 ms' +
        '<input type="number" min="0" max="3600000" step="100" value="' + w.pollIntervalMs +
        '" aria-label="监视点位 ' + AREA[w.area].label + " " + w.address + ' 轮询间隔毫秒" class="small-input" style="padding:6px 8px" data-setting="watch-interval" data-id="' + esc(w.id) + '"></label>' +
        '<span style="margin-left:auto" class="flexwrap">' +
        '<button type="button" class="btn" data-action="watch-read" data-id="' + esc(w.id) + '">读一次</button>' +
        '<button type="button" class="btn" data-action="watch-delete" data-id="' + esc(w.id) +
        '" aria-label="删除监视点位 ' + AREA[w.area].label + " " + w.address + '">删除</button></span></div>';
    });
  }
  html += '<form data-form="watch-add" class="form-grid" style="grid-template-columns:repeat(2,1fr)">' +
    '<label><span class="label">区域</span><select name="warea" class="input" aria-label="监视点位区域">' +
    AREAS.map(function (a) { return '<option value="' + a + '">' + AREA[a].label + "</option>"; }).join("") +
    "</select></label>" +
    '<label><span class="label">地址</span><input name="waddr" type="number" min="0" max="65535" value="0" class="input"></label>' +
    '<label><span class="label">名称</span><input name="wname" type="text" maxlength="60" placeholder="如 产量" class="input"></label>' +
    '<label><span class="label">间隔 ms（0=全局）</span><input name="winterval" type="number" min="0" max="3600000" step="100" value="0" class="input"></label>' +
    '<div style="display:flex;align-items:flex-end"><button type="submit" class="btn-primary" style="width:100%">添加监视点位</button></div></form>';
  html += "</div></div>";
  return html;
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
      S.watchValues[w.id] = {
        value: data.values && data.values.length ? data.values[0] : undefined,
        error: data.error ? data.text : ""
      };
      if (!fromPoll) {
        S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      }
    })
    .catch(function (e) { S.watchValues[w.id] = {error: e.message}; })
    .then(function () {
      pollInFlight[key] = false;
      renderMaster();
      if (!fromPoll) pollLogs();
    });
}
function writeCard(area, address, value) {
  var master = curMaster();
  if (!master) return;
  api("/api/master/write", {conn: master, area: area, address: address, value: value})
    .then(function (data) {
      S.masterResult = {req: data.requestHex || "—", resp: data.responseHex || "—", text: data.text, error: data.error};
      if (!data.error) {
        var res = S.scanResults[area];
        if (res && address >= res.start && address < res.start + res.values.length) {
          res.values[address - res.start] = area === "coil" ? (value ? 1 : 0) : value;
        }
        master.watch.forEach(function (w) {
          if (w.area === area && w.address === address) {
            S.watchValues[w.id] = {value: area === "coil" ? (value ? 1 : 0) : value};
          }
        });
      }
      renderMaster();
      refreshState();
      pollLogs();
    })
    .catch(function (e) { setNotice("写入失败：" + e.message); });
}
function pollTick() {
  if (!S.polling) return;
  var master = curMaster();
  if (!master) return;
  var now = Date.now();
  if (pollDue.scan !== undefined && now >= pollDue.scan) {
    pollDue.scan = now + master.pollIntervalMs;
    AREAS.forEach(function (a) { scanArea(a, true); });
  }
  master.watch.forEach(function (w) {
    var due = pollDue["watch:" + w.id];
    if (due !== undefined && now >= due) {
      pollDue["watch:" + w.id] = now + (w.pollIntervalMs || master.pollIntervalMs);
      readWatch(w, true);
    }
  });
}
function togglePolling() {
  var master = curMaster();
  if (!master) return;
  if (S.polling) {
    S.polling = false;
    setNotice("主站轮询已停止。");
    renderMaster();
    return;
  }
  var now = Date.now();
  pollDue = {scan: now + master.pollIntervalMs};
  master.watch.forEach(function (w) {
    pollDue["watch:" + w.id] = now + (w.pollIntervalMs || master.pollIntervalMs);
  });
  AREAS.forEach(function (a) { scanArea(a, true); });
  master.watch.forEach(function (w) { readWatch(w, true); });
  S.polling = true;
  setNotice("主站轮询已开始：四区扫描每 " + master.pollIntervalMs + " ms，监视点位 " + master.watch.length + " 个（各自间隔，0=跟随全局）。");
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
  var html = '<button type="button" class="' + (S.logScope.kind === "all" ? "btn-active" : "btn") +
    '" aria-pressed="' + (S.logScope.kind === "all") + '" data-action="log-scope" data-kind="all" data-id="">全部</button>';
  S.cfg.slaves.forEach(function (s) {
    var active = S.logScope.kind === "slave" && S.logScope.id === s.id;
    html += '<button type="button" class="' + (active ? "btn-active" : "btn") + '" aria-pressed="' + active +
      '" data-action="log-scope" data-kind="slave" data-id="' + esc(s.id) + '">' + esc(s.name) + "</button>";
  });
  S.cfg.masters.forEach(function (m) {
    var active = S.logScope.kind === "master" && S.logScope.id === m.id;
    html += '<button type="button" class="' + (active ? "btn-active" : "btn") + '" aria-pressed="' + active +
      '" data-action="log-scope" data-kind="master" data-id="' + esc(m.id) + '">连接 · ' + esc(m.name) + "</button>";
  });
  $("logScope").innerHTML = html;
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
    scopeLabel = "连接「" + (master ? master.name : "") + "」的日志";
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
function openSlaveEditor(slave) {
  S.editor = {type: "slave", slave: slave, yaml: "", error: "", confirmDelete: false, loaded: false};
  renderSlaveEditor();
  var url = slave
    ? "/api/slaves/" + encodeURIComponent(slave.id) + ".yaml"
    : "/api/slave-template?unit_id=" + Math.min(247, Math.max.apply(null, S.cfg.slaves.map(function (s) { return s.unitId; }).concat([0])) + 1) +
      "&port=" + (S.cfg.slaves[0] ? S.cfg.slaves[0].port : 502);
  fetch(url).then(function (r) { return r.text(); }).then(function (text) {
    if (S.editor && S.editor.type === "slave") {
      S.editor.yaml = text;
      S.editor.loaded = true;
      renderSlaveEditor();
    }
  }).catch(function (e) {
    if (S.editor && S.editor.type === "slave") { S.editor.error = "YAML 加载失败：" + e.message; renderSlaveEditor(); }
  });
}
function renderSlaveEditor() {
  var ed = S.editor;
  var slave = ed.slave;
  var html = '<p class="desc">直接改下面的 YAML，或粘贴导出的设备 YAML，或导入 .yaml 文件。' +
    (slave
      ? "保存后从站和它的点位会按 YAML 整体替换（点位没写进 YAML 的会被删掉），保存立即生效。"
      : "模板里已经带了几个示例点位，改成你的设备后点校验并添加。") +
    "counts 是四区点位数量，未定义地址读出来是 0；points 里写了超出 counts 的地址会自动把 counts 扩到够用。</p>" +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">导入 YAML 文件' +
    '<input type="file" id="slaveYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的设备 YAML 文件" class="hidden"></label>' +
    '<button type="button" class="btn" data-action="export-slave-yaml-text">导出设备 YAML</button></div>' +
    '<textarea id="slaveYamlText" class="yaml-text" aria-label="从站 YAML" spellcheck="false" placeholder="加载 YAML 中…">' +
    esc(ed.yaml) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="save-slave-yaml">' + (slave ? "校验并保存" : "校验并添加") + "</button>" +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (slave && S.cfg.slaves.length > 1
      ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="delete-slave">' +
        (ed.confirmDelete ? "确认删除（含点位）" : "删除从站") + "</button>"
      : "") +
    "</div>";
  $("modalRoot").innerHTML = modalHtml(
    slave ? "编辑从站（YAML）· " + slave.name : "添加从站（YAML）", html, true);
  var fileInput = $("slaveYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) {
        ed.yaml = text;
        ed.error = "";
        renderSlaveEditor();
      });
    });
  }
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
    '<p class="desc">扫描范围、轮询间隔和监视点位在 slaveCard 里改，会随连接一起保存；这里改连接参数不会清掉它们。</p>' +
    (ed.error ? '<p class="error-text">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap"><button type="submit" class="btn-primary">保存连接</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button>' +
    (m ? '<button type="button" class="btn-danger" style="margin-left:auto" data-action="delete-master">' +
      (ed.confirmDelete ? "确认删除" : "删除连接") + "</button>" : "") +
    "</div></form>";
  $("modalRoot").innerHTML = modalHtml(m ? "编辑连接 · " + m.name : "添加连接", html);
}
function openImportMasters() {
  S.editor = {type: "import-masters", text: "", mode: "append", error: ""};
  renderImportMasters();
}
function renderImportMasters() {
  var ed = S.editor;
  var html = '<p class="desc">粘贴导出的连接 YAML，或选择 .yaml 文件。扫描范围、全局轮询间隔、监视点位都会一起导入并保存。</p>' +
    '<div class="flexwrap" style="margin-top:8px">' +
    '<label class="btn" style="cursor:pointer">选择 YAML 文件' +
    '<input type="file" id="masterYamlFile" accept=".yaml,.yml,.json,.txt" aria-label="选择要导入的连接 YAML 文件" class="hidden"></label>' +
    '<label style="display:flex;align-items:center;gap:4px;font-size:14px"><input type="radio" name="masterImportMode" value="append"' +
    (ed.mode === "append" ? " checked" : "") + ">追加到现有连接</label>" +
    '<label style="display:flex;align-items:center;gap:4px;font-size:14px"><input type="radio" name="masterImportMode" value="replace"' +
    (ed.mode === "replace" ? " checked" : "") + ">替换全部连接</label></div>" +
    '<textarea id="masterYamlText" class="yaml-text" style="height:224px" aria-label="粘贴要导入的连接 YAML" spellcheck="false" ' +
    'placeholder="masters:&#10;  - name: PLC&#10;    host: 192.168.1.10&#10;    port: 502&#10;    unit_id: 1">' +
    esc(ed.text) + "</textarea>" +
    (ed.error ? '<p class="error-text" style="margin-top:8px">' + esc(ed.error) + "</p>" : "") +
    '<div class="flexwrap" style="margin-top:12px">' +
    '<button type="button" class="btn-primary" data-action="do-import-masters">导入连接</button>' +
    '<button type="button" class="btn" data-action="close-editor">取消</button></div>';
  $("modalRoot").innerHTML = modalHtml("导入主站连接 YAML", html, true);
  var fileInput = $("masterYamlFile");
  if (fileInput) {
    fileInput.addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      file.text().then(function (text) { ed.text = text; renderImportMasters(); });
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
    S.slaveId = btn.getAttribute("data-id");
    S.rangeStart = 0;
    S.search = "";
    $("search").value = "";
    S.logScope = {kind: "slave", id: S.slaveId};
    persistUi();
    renderAll();
  } else if (action === "add-slave") {
    openSlaveEditor(null);
  } else if (action === "edit-slave") {
    openSlaveEditor(slave);
  } else if (action === "export-device") {
    downloadUrl("/api/slaves/" + encodeURIComponent(btn.getAttribute("data-id")) + ".yaml");
    setNotice("已导出设备 YAML（含点位），在「添加从站（YAML）」里导入就能加回来。");
  } else if (action === "select-area") {
    S.area = btn.getAttribute("data-area");
    S.rangeStart = 0;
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
    S.rangeStart = Math.max(0, S.rangeStart - Number(btn.getAttribute("data-size")));
    renderPoints();
  } else if (action === "page-next") {
    S.rangeStart += Number(btn.getAttribute("data-size"));
    renderPoints();
  } else if (action === "batch-open") {
    S.batchOpen = true;
    renderBatch();
  } else if (action === "batch-close") {
    S.batchOpen = false;
    renderBatch();
  } else if (action === "select-master") {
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
  } else if (action === "export-masters") {
    downloadUrl("/api/masters.yaml");
    setNotice("已导出全部主站连接 YAML（含扫描范围、轮询间隔、监视点位）。");
  } else if (action === "import-masters") {
    openImportMasters();
  } else if (action === "do-import-masters") {
    var ed = S.editor;
    var text = $("masterYamlText").value;
    var modeEl = document.querySelector('input[name="masterImportMode"]:checked');
    var mode = modeEl ? modeEl.value : "append";
    api("/api/masters-yaml", {yaml: text, mode: mode}).then(function (data) {
      applyServerConfig(data.config, data.warnings);
      S.masterId = S.cfg.ui.masterId || S.masterId;
      S.logScope = {kind: "master", id: S.masterId};
      closeEditor();
      setNotice("主站连接已导入并保存（含扫描/轮询/监视点设置）。");
      renderAll();
      pollLogs();
    }).catch(function (e) {
      ed.error = e.message;
      ed.text = text;
      renderImportMasters();
    });
  } else if (action === "master-test") {
    api("/api/master-test", {conn: master}).then(function (data) {
      S.masterResult = {req: "—", resp: "—", text: data.text, error: data.error};
      renderMasterResult();
      pollLogs();
    }).catch(function (e) { setNotice("测试连接失败：" + e.message); });
  } else if (action === "scan-area") {
    scanArea(btn.getAttribute("data-area"), false);
  } else if (action === "scan-all") {
    AREAS.forEach(function (a) { scanArea(a, false); });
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
  } else if (action === "watch-read") {
    var w = master.watch.filter(function (x) { return x.id === btn.getAttribute("data-id"); })[0];
    if (w) readWatch(w, false);
  } else if (action === "watch-delete") {
    var next = clone(S.cfg);
    next.masters.forEach(function (m) {
      if (m.id === master.id) m.watch = m.watch.filter(function (x) { return x.id !== btn.getAttribute("data-id"); });
    });
    saveConfig(next, "监视点位已删除。", true);
  } else if (action === "log-scope") {
    S.logScope = {kind: btn.getAttribute("data-kind"), id: btn.getAttribute("data-id")};
    renderLogs();
  } else if (action === "close-editor") {
    closeEditor();
  } else if (action === "delete-point") {
    var edp = S.editor;
    if (!edp.confirmDelete) { edp.confirmDelete = true; renderPointEditor(); return; }
    var nextCfg = clone(S.cfg);
    nextCfg.points = nextCfg.points.filter(function (p) { return p.id !== edp.point.id; });
    closeEditor();
    saveConfig(nextCfg, "已删除点位「" + (edp.point.name || edp.point.address) + "」。");
  } else if (action === "export-slave-yaml-text") {
    var yamlText = $("slaveYamlText").value;
    downloadText(slave && S.editor.slave ? "device_unit" + S.editor.slave.unitId + "_" + S.editor.slave.port + ".yaml" : "device.yaml",
      yamlText, "text/yaml;charset=utf-8");
  } else if (action === "save-slave-yaml") {
    var eds = S.editor;
    var text2 = $("slaveYamlText").value;
    api("/api/slave-yaml", {yaml: text2, existing_id: eds.slave ? eds.slave.id : null})
      .then(function (data) {
        applyServerConfig(data.config, data.warnings);
        S.slaveId = data.slaveId;
        S.logScope = {kind: "slave", id: data.slaveId};
        closeEditor();
        setNotice(eds.slave ? "从站已按 YAML 保存，立即生效。" : "已添加从站，立即生效。");
        renderAll();
        refreshState();
        pollLogs();
      })
      .catch(function (e) {
        eds.error = e.message;
        eds.yaml = text2;
        renderSlaveEditor();
      });
  } else if (action === "delete-slave") {
    var edd = S.editor;
    if (!edd.confirmDelete) { edd.confirmDelete = true; renderSlaveEditor(); return; }
    var nextCfg2 = clone(S.cfg);
    nextCfg2.slaves = nextCfg2.slaves.filter(function (s) { return s.id !== edd.slave.id; });
    nextCfg2.points = nextCfg2.points.filter(function (p) { return p.slaveId !== edd.slave.id; });
    S.slaveId = nextCfg2.slaves[0] ? nextCfg2.slaves[0].id : "";
    S.logScope = S.slaveId ? {kind: "slave", id: S.slaveId} : {kind: "all", id: ""};
    closeEditor();
    saveConfig(nextCfg2, "已删除从站「" + edd.slave.name + "」及其点位。");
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
  } else if (el.getAttribute && el.getAttribute("data-setting")) {
    var master = curMaster();
    if (!master) return;
    var setting = el.getAttribute("data-setting");
    var v = Number(el.value);
    var next = clone(S.cfg);
    var target = null;
    next.masters.forEach(function (m) { if (m.id === master.id) target = m; });
    if (!target || !isFinite(v)) return;
    if (setting === "poll-interval") {
      if (!Number.isInteger(v) || v < 200) { setNotice("全局轮询间隔至少 200 ms。"); renderMaster(); return; }
      target.pollIntervalMs = Math.min(3600000, v);
      setNotice("轮询间隔已设为 " + target.pollIntervalMs + " ms 并保存。");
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
    var wv = Number(fd.wv);
    if (S.writeTarget && Number.isInteger(wv) && wv >= 0 && wv <= 65535) {
      writeCard("holding", S.writeTarget.address, wv);
    } else {
      setNotice("寄存器值要在 0~65535。");
    }
  } else if (kind === "watch-add") {
    var warea = fd.warea;
    var waddr = Number(fd.waddr);
    var winterval = Number(fd.winterval);
    if (!Number.isInteger(waddr) || waddr < 0 || waddr > 65535) {
      setNotice("监视点位地址要在 0~65535。");
      return;
    }
    if (master.watch.some(function (x) { return x.area === warea && x.address === waddr; })) {
      setNotice("已经有监视点位 " + AREA[warea].label + " " + waddr + " 了。");
      return;
    }
    var nextW = clone(S.cfg);
    nextW.masters.forEach(function (m) {
      if (m.id === master.id) {
        m.watch.push({id: uid(), area: warea, address: waddr, name: String(fd.wname || "").trim(),
          pollIntervalMs: Number.isInteger(winterval) && winterval >= 0 ? winterval : 0});
      }
    });
    saveConfig(nextW, "监视点位已添加并保存。", true);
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
      pollIntervalMs: old ? old.pollIntervalMs : 1000,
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
function downloadProgram() {
  downloadUrl("/api/source");
  setNotice("已下载带当前配置的 modbus_sim.py。先装依赖 pip install fastapi uvicorn，再运行新文件；配置文件 modbus_config.yaml 不会被覆盖。");
}
$("btnPause").addEventListener("click", function () {
  api("/api/pause", {running: !S.running}).then(function (data) {
    S.running = data.running;
    renderAll();
    pollLogs();
  }).catch(function (e) { setNotice("操作失败：" + e.message); });
});
$("btnResetValues").addEventListener("click", function () {
  api("/api/reset-values", {}).then(function () {
    setNotice("数值已重置为各点位的初始值。");
    refreshState();
    pollLogs();
  }).catch(function (e) { setNotice("重置失败：" + e.message); });
});
$("btnDownload").addEventListener("click", downloadProgram);
$("btnDownload2").addEventListener("click", downloadProgram);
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
$("webPortForm").addEventListener("submit", function (ev) {
  ev.preventDefault();
  var v = Number(formData(ev.target).webPort);
  if (!Number.isInteger(v) || v < 1 || v > 65535) { setNotice("网页端口要在 1~65535。"); return; }
  var next = clone(S.cfg);
  next.webPort = v;
  saveConfig(next, "网页端口已设为 " + v + "，重启程序后生效（当前页面端口不变）。");
});
$("importFile").addEventListener("change", function (ev) {
  var file = ev.target.files && ev.target.files[0];
  if (!file) return;
  file.text().then(function (text) {
    $("importText").value = text;
    S.confirmImport = false;
    $("btnImport").textContent = "导入";
    setNotice("已读入文件「" + file.name + "」，确认无误后点下面的导入按钮。");
  });
});
$("importText").addEventListener("input", function () {
  S.confirmImport = false;
  $("btnImport").textContent = "导入";
});
$("btnImport").addEventListener("click", function () {
  var text = $("importText").value;
  if (!text.trim()) { setNotice("内容是空的，先粘贴或选择文件。"); return; }
  if (!S.confirmImport) {
    S.confirmImport = true;
    $("btnImport").textContent = "确认替换当前配置";
    setNotice("导入会替换当前全部从站、点位和主站连接。再点一次确认。");
    return;
  }
  S.confirmImport = false;
  $("btnImport").textContent = "导入";
  api("/api/import", {text: text}).then(function (data) {
    applyServerConfig(data.config, data.warnings);
    S.slaveId = S.cfg.ui.slaveId;
    S.masterId = S.cfg.ui.masterId;
    S.area = S.cfg.ui.area;
    S.logScope = {kind: "all", id: ""};
    S.scanResults = {};
    S.watchValues = {};
    setNotice("导入完成：" + S.cfg.slaves.length + " 个从站、" + S.cfg.points.length + " 个点位、" + S.cfg.masters.length + " 个主站连接。");
    renderAll();
    refreshState();
    pollLogs();
  }).catch(function (e) { setNotice("导入失败：" + e.message); });
});
$("btnResetExample").addEventListener("click", function () {
  if (!S.confirmReset) {
    S.confirmReset = true;
    $("btnResetExample").textContent = "确认恢复示例";
    setNotice("恢复示例会清掉当前保存的配置，再点一次确认。先导出 YAML 可以留底。");
    return;
  }
  S.confirmReset = false;
  $("btnResetExample").textContent = "恢复示例配置";
  api("/api/reset", {}).then(function (data) {
    applyServerConfig(data.config, data.warnings);
    S.slaveId = S.cfg.ui.slaveId;
    S.masterId = S.cfg.ui.masterId;
    S.area = S.cfg.ui.area;
    S.logScope = {kind: "all", id: ""};
    setNotice("已恢复示例配置。");
    renderAll();
    refreshState();
    pollLogs();
  }).catch(function (e) { setNotice("恢复示例失败：" + e.message); });
});
$("btnExportYaml").addEventListener("click", function () { downloadUrl("/api/config.yaml"); });
$("btnExportMasters").addEventListener("click", function () { downloadUrl("/api/masters.yaml"); });
$("btnExportJson").addEventListener("click", function () {
  downloadText("modbus_config.json", JSON.stringify(S.cfg, null, 2), "application/json");
});
$("btnExportCsv").addEventListener("click", function () {
  downloadText("modbus_points.csv", configToCsv(S.cfg), "text/csv;charset=utf-8");
});
$("btnCopyCode").addEventListener("click", function () {
  fetch("/api/source").then(function (r) { return r.text(); }).then(function (code) {
    return navigator.clipboard.writeText(code);
  }).then(function () {
    setNotice("Python 代码已复制，粘贴到 modbus_sim.py 里就能运行。");
  }).catch(function () {
    setNotice("复制没成功，点「查看代码」手动全选复制。");
  });
});
$("btnViewCode").addEventListener("click", function () {
  var el = $("codeView");
  if (S.codeShown) {
    S.codeShown = false;
    el.className = "code-view hidden";
    $("btnViewCode").textContent = "查看代码";
    return;
  }
  fetch("/api/source").then(function (r) { return r.text(); }).then(function (code) {
    el.textContent = code;
    el.className = "code-view";
    S.codeShown = true;
    $("btnViewCode").textContent = "收起代码";
  }).catch(function (e) { setNotice("代码加载失败：" + e.message); });
});
function refreshState() {
  return api("/api/state").then(function (data) {
    S.cfg = data.config;
    S.values = data.values || {};
    S.version = data.version;
    S.webPort = data.webPort;
    S.webEngine = data.webEngine;
    S.configFile = data.configFile;
    S.logFile = data.logFile;
    S.portErrors = data.portErrors || {};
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
  }).catch(function (e) {
    $("saveStatus").textContent = "连接程序失败：" + e.message;
  });
}
refreshState().then(pollLogs);
setInterval(refreshState, 1000);
setInterval(pollLogs, 1000);
setInterval(pollTick, 100);

</script>
</body></html>
"""

MANAGER = None


def slave_template_yaml(unit_id, port):
    header = (
        "# 用 YAML 添加从站：改下面的值，点「校验并添加」即可。也可以粘贴导出的设备 YAML，或导入 .yaml 文件。\n"
        "# protocol: tcp=标准 Modbus TCP，rtu=TCP 转 RTU\n"
        "# area: coil 线圈 / discrete 离散输入 / holding 保持寄存器 / input 输入寄存器\n"
        "# behavior: static 固定，或 {kind: increment, interval_sec: 5, step: 1, min: 0, max: 100} 自增（还有 decrement/random/toggle/sine）\n"
    )
    return header + yaml_dump({"device": {
        "name": "新从站",
        "unit_id": unit_id,
        "port": port,
        "protocol": "tcp",
        "counts": {"coil": 24, "discrete": 16, "holding": 1000, "input": 100},
        "points": [
            {"area": "coil", "address": 0, "name": "电机启动", "value": 1,
             "writable": True, "behavior": "static"},
            {"area": "coil", "address": 1, "name": "急停状态", "value": 0,
             "writable": False, "behavior": "static"},
            {"area": "holding", "address": 10, "name": "产量计数器", "value": 0,
             "writable": True,
             "behavior": {"kind": "increment", "interval_sec": 5, "step": 1, "min": 0, "max": 100}},
        ],
    }})


def create_app(manager):
    from fastapi import FastAPI, Query
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
    from pydantic import BaseModel, Field
    from typing import Any, Optional

    app = FastAPI(title="Modbus 本地调试工具", version=PROGRAM_VERSION)

    class ConfigRequest(BaseModel):
        config: dict[str, Any]
        quiet: bool = False

    class ImportRequest(BaseModel):
        text: str = Field(max_length=5_000_000)

    class SlaveYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000)
        existing_id: Optional[str] = None

    class MastersYamlRequest(BaseModel):
        yaml: str = Field(max_length=5_000_000)
        mode: str = "append"

    class SetValueRequest(BaseModel):
        slaveId: str
        area: str
        address: int
        value: float = 0

    class PauseRequest(BaseModel):
        running: bool = True

    class MasterRequest(BaseModel):
        conn: dict[str, Any]
        fc: int = 3
        address: int = 0
        value: Any = ""

    class MasterTestRequest(BaseModel):
        conn: dict[str, Any]

    class MasterScanRequest(BaseModel):
        conn: dict[str, Any]
        area: str
        start: int = 0
        count: int = 10
        poll: bool = False

    class MasterWriteRequest(BaseModel):
        conn: dict[str, Any]
        area: str
        address: int
        value: float = 0

    def fail(e, status=400):
        return JSONResponse({"error": str(e)}, status_code=status)

    @app.exception_handler(ValueError)
    async def value_error_handler(_request, exc):
        return fail(exc)

    @app.exception_handler(OSError)
    async def os_error_handler(_request, exc):
        return fail(exc)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-store"})

    @app.get("/index.html", response_class=HTMLResponse, include_in_schema=False)
    def index_html():
        return index()

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    @app.get("/api/state", summary="当前配置、实时数值和运行状态")
    def api_state():
        return manager.state()

    @app.get("/api/source", summary="下载带当前配置的 modbus_sim.py")
    def api_source():
        return PlainTextResponse(
            manager.source_with_current_config(),
            media_type="text/x-python; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modbus_sim.py"'})

    @app.get("/api/config.yaml", summary="导出整份配置 YAML")
    def api_config_yaml():
        return PlainTextResponse(
            config_to_yaml(manager.config), media_type="text/yaml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modbus_config.yaml"'})

    @app.get("/api/masters.yaml", summary="导出主站连接 YAML（含扫描/轮询/监视点）")
    def api_masters_yaml():
        return PlainTextResponse(
            masters_to_yaml(manager.config["masters"]),
            media_type="text/yaml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modbus_masters.yaml"'})

    @app.get("/api/slaves/{slave_id}.yaml", summary="导出单个设备 YAML")
    def api_slave_yaml(slave_id: str):
        slave = next((s for s in manager.config["slaves"] if s["id"] == slave_id), None)
        if slave is None:
            return fail("从站不存在", 404)
        return PlainTextResponse(
            device_to_yaml(slave, manager.config["points"]),
            media_type="text/yaml; charset=utf-8",
            headers={"Content-Disposition":
                     'attachment; filename="device_unit%d_%d.yaml"' % (slave["unitId"], slave["port"])})

    @app.get("/api/slave-template", summary="添加从站的 YAML 模板")
    def api_slave_template(unit_id: int = Query(1, ge=1, le=247),
                           port: int = Query(502, ge=1, le=65535)):
        return {"yaml": slave_template_yaml(unit_id, port)}

    @app.get("/api/logs", summary="增量拉取日志（带 slaveId/masterId 和时间戳）")
    def api_logs(since: int = 0):
        return LOGGER.since(since)

    @app.get("/api/logs/export", summary="导出日志文本（可按从站/连接过滤，带 Δ 时间差）")
    def api_logs_export(slave_id: str = "", master_id: str = ""):
        port = None
        if slave_id:
            slave = next((s for s in manager.config["slaves"] if s["id"] == slave_id), None)
            port = slave["port"] if slave else None
        return PlainTextResponse(
            LOGGER.export_text(slave_id=slave_id or None,
                               master_id=master_id or None, port=port),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="modbus_log.txt"'})

    @app.post("/api/config", summary="保存整份配置（立即生效并写 YAML 文件）")
    def api_save_config(req: ConfigRequest):
        cfg, warnings = manager.apply_config(req.config, quiet=req.quiet)
        return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/reset", summary="恢复程序内嵌的示例配置")
    def api_reset():
        cfg, warnings = manager.apply_config(json.loads(json.dumps(EMBEDDED_CONFIG)))
        log("config", "已恢复示例配置")
        return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/import", summary="导入整份配置（YAML/JSON/CSV，替换当前配置）")
    def api_import(req: ImportRequest):
        cfg = parse_import_text(req.text)
        cfg, warnings = manager.apply_config(cfg)
        log("config", "导入完成：%d 个从站、%d 个点位、%d 个主站连接"
            % (len(cfg["slaves"]), len(cfg["points"]), len(cfg["masters"])))
        return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/slave-yaml", summary="用 YAML 添加/编辑单个从站（含点位）")
    def api_slave_yaml(req: SlaveYamlRequest):
        slave, points = parse_slave_yaml(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            existing = None
            if req.existing_id:
                existing = next((s for s in current["slaves"] if s["id"] == req.existing_id), None)
                if existing is None:
                    raise ValueError("要编辑的从站不存在了，刷新页面再试")
            if existing is not None:
                slave["id"] = existing["id"]
            else:
                slave["id"] = "slave-" + "".join(
                    random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
            for p in points:
                p["slaveId"] = slave["id"]
            dup = next((s for s in current["slaves"]
                        if s["id"] != slave["id"] and s["unitId"] == slave["unitId"]
                        and s["port"] == slave["port"]), None)
            if dup:
                raise ValueError("端口 %d 上已经有 Unit ID %d 的从站「%s」。同端口换 unit_id，或换 port。"
                                 % (slave["port"], slave["unitId"], dup["name"]))
            conflict = next((s for s in current["slaves"]
                             if s["id"] != slave["id"] and s["port"] == slave["port"]
                             and s["protocol"] != slave["protocol"]), None)
            if conflict:
                raise ValueError("端口 %d 上已有%s的从站「%s」，同端口监听协议要一致。换 port，或把 protocol 改成一致。"
                                 % (slave["port"],
                                    "TCP 转 RTU" if conflict["protocol"] == "rtu" else "标准 Modbus TCP",
                                    conflict["name"]))
            if existing is not None:
                current["slaves"] = [slave if s["id"] == slave["id"] else s
                                     for s in current["slaves"]]
            else:
                current["slaves"].append(slave)
            current["points"] = [p for p in current["points"] if p["slaveId"] != slave["id"]] + points
            current["ui"]["slaveId"] = slave["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            log("config", "%s从站「%s」Unit %d 端口 %d（YAML，%d 个点位）"
                % ("已按 YAML 保存" if existing else "已添加", slave["name"],
                   slave["unitId"], slave["port"], len(points)),
                slave_id=slave["id"], port=slave["port"])
            return {"ok": True, "config": cfg, "warnings": warnings, "slaveId": slave["id"]}

    @app.post("/api/masters-yaml", summary="导入主站连接 YAML（追加或替换）")
    def api_masters_yaml(req: MastersYamlRequest):
        imported = parse_masters_yaml(req.yaml)
        with manager.lock:
            current = json.loads(json.dumps(manager.config))
            if req.mode == "replace":
                current["masters"] = imported
            else:
                existing_ids = {m["id"] for m in current["masters"]}
                for m in imported:
                    if m["id"] in existing_ids:
                        m["id"] = "master-" + "".join(
                            random.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
                    current["masters"].append(m)
            if imported:
                current["ui"]["masterId"] = imported[0]["id"]
            cfg, warnings = manager.apply_config(current, quiet=True)
            log("config", "已%s导入 %d 个主站连接（含扫描/轮询/监视点设置）"
                % ("替换" if req.mode == "replace" else "追加", len(imported)),
                master_id=imported[0]["id"] if imported else None)
            return {"ok": True, "config": cfg, "warnings": warnings}

    @app.post("/api/set", summary="本地网页改值")
    def api_set(req: SetValueRequest):
        return {"ok": True, "value": manager.set_value(req.slaveId, req.area, req.address, req.value)}

    @app.post("/api/pause", summary="暂停/继续模拟数据变化")
    def api_pause(req: PauseRequest):
        manager.running = req.running
        log("system", "模拟已继续" if manager.running else "模拟已暂停（从站仍在监听）")
        return {"ok": True, "running": manager.running}

    @app.post("/api/reset-values", summary="数值重置为点位初始值")
    def api_reset_values():
        manager.reset_values()
        return {"ok": True}

    @app.post("/api/logs/clear", summary="清空网页日志（日志文件历史保留）")
    def api_logs_clear():
        last_id = LOGGER.clear()
        log("system", "日志已清空（日志文件历史保留）")
        return {"ok": True, "lastId": last_id}

    @app.post("/api/master", summary="主站调试：发送一帧任意功能码")
    def api_master(req: MasterRequest):
        return master_exchange(req.conn, req.fc, req.address, req.value)

    @app.post("/api/master-test", summary="主站调试：测试连接")
    def api_master_test(req: MasterTestRequest):
        return master_test(req.conn)

    @app.post("/api/master/scan", summary="主站调试 slaveCard：扫描一个区域")
    def api_master_scan(req: MasterScanRequest):
        return master_scan(req.conn, req.area, req.start, req.count, poll=req.poll)

    @app.post("/api/master/write", summary="主站调试 slaveCard：写线圈/保持寄存器")
    def api_master_write(req: MasterWriteRequest):
        return master_write(req.conn, req.area, req.address, req.value)

    return app


def start_web_fastapi(manager, host, port):
    """Start uvicorn serving the FastAPI app. Returns True when listening.
    Raises ImportError when fastapi/uvicorn are missing."""
    import uvicorn

    app = create_app(manager)
    manager.web_engine = "FastAPI"
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            return True
        if not thread.is_alive():
            return False
        time.sleep(0.1)
    return bool(server.started)


def main():
    global LOGGER, MANAGER
    script_dir = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Modbus 本地调试工具（FastAPI：从站模拟 + 主站调试 + 日志）")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0")
    ap.add_argument("--web-port", type=int, default=None,
                    help="网页端口（默认用配置里的 web_port）")
    ap.add_argument("--no-web", action="store_true", help="不开网页，只跑从站（不需要 FastAPI）")
    ap.add_argument("--config", default=os.path.join(script_dir, "modbus_config.yaml"),
                    help="配置文件路径，默认程序旁边的 modbus_config.yaml")
    ap.add_argument("--log-file", default=os.path.join(script_dir, "modbus_sim.log"),
                    help="日志文件路径，默认程序旁边的 modbus_sim.log")
    args = ap.parse_args()

    LOGGER = Logger(args.log_file)
    log("system", "Modbus 本地调试工具启动，程序版本 %s" % PROGRAM_VERSION)
    MANAGER = Manager(args.host, args.config)
    cfg = MANAGER.load_initial()
    threading.Thread(target=MANAGER.behavior_loop, daemon=True).start()

    web_port = args.web_port if args.web_port is not None else int(cfg.get("webPort", 8080))
    MANAGER.web_port = web_port
    if not args.no_web:
        try:
            started = start_web_fastapi(MANAGER, args.host, web_port)
        except ImportError:
            print("", flush=True)
            print("还没装 FastAPI / uvicorn，网页和接口没法启动。先运行这条命令装好，再重新运行本程序：", flush=True)
            print("    pip install fastapi uvicorn", flush=True)
            print("（只想跑从站不要网页：python3 modbus_sim.py --no-web）", flush=True)
            log("error", "未检测到 FastAPI/uvicorn，网页未启动（安装命令：pip install fastapi uvicorn）")
            return 2
        if started:
            log("system", "网页已启动（FastAPI）：http://localhost:%d ，接口文档 http://localhost:%d/docs"
                % (web_port, web_port))
        else:
            log("error", "FastAPI 网页端口 %d 启动失败（可能已被占用，换 --web-port 试试，或停掉占用端口的程序）"
                % web_port)
            return 2
    else:
        log("system", "已按 --no-web 跳过网页，只跑从站")

    log("system", "已启动，按 Ctrl+C 停止。配置文件 %s，日志文件 %s"
        % (args.config, args.log_file))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log("system", "已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
