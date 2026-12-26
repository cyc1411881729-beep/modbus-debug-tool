"""主站客户端：连接从站、扫描、写入、报文日志。"""
import re
import socket
import struct
import threading
import time

from ..config.model import _num, _safe_name
from ..constants import AREA_LABEL, AREA_READ_FC, AREAS, BIT_AREAS, EXCEPTION_TEXT, FC_AREA
from ..logs import log
from .protocol import crc16, hexs, pdu_summary, write_targets

_manager = None


def set_manager(manager):
    """注入管理器，用于把主站日志归属到本机从站。"""
    global _manager
    _manager = manager


# 主站每点位最后修改（成功写入）/读取（成功读到）时间：key=(master_id, area, addr)
_point_times = {}
_point_times_lock = threading.Lock()


def _mark_point_time(master_id, area, addr, kind, ts=None):
    if not master_id:
        return
    with _point_times_lock:
        entry = _point_times.setdefault((master_id, area, addr),
                                        {"modified": None, "read": None})
        entry[kind] = time.time() if ts is None else ts


def point_times_snapshot():
    with _point_times_lock:
        return {"%s:%s:%d" % k: dict(v) for k, v in _point_times.items()}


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
    slave = _manager.local_slave_for(conn) if _manager is not None else None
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
            now = time.time()
            for area, taddr, _v in write_targets(pdu):
                _mark_point_time(conn.get("id"), area, taddr, "modified", now)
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
        if not is_error:
            now = time.time()
            if fc in (1, 2, 3, 4):
                qty = struct.unpack(">H", pdu[3:5])[0] if len(pdu) >= 5 else len(values)
                for i in range(min(qty, len(values))):
                    _mark_point_time(conn.get("id"), FC_AREA[fc], addr + i, "read", now)
            elif is_write:
                for area, taddr, _v in write_targets(pdu):
                    _mark_point_time(conn.get("id"), area, taddr, "modified", now)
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
