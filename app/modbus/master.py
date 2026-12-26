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


# ------------------------------------------------------------- 长连接池
# 长连接按 IP:端口(+协议) 复用：扫描/轮询/写入/测试连接共用同一条 TCP
# 连接，不再每次请求新建。同一个网关 IP:端口下挂多个 485 从站时，可建
# 多个主站设备（不同 Unit ID）共享这条物理连接，请求在连接锁上串行排队，
# 按事务号/Unit ID 匹配响应，各设备点位/扫描/日志独立。断线后按退避
# 自动重连（后台线程 + 下次请求触发）。
# 对方是网关时，连接上会广播其他设备（A/B）的轮询响应：事务号/Unit ID/
# 功能码与当前请求不匹配的帧直接丢弃并继续等匹配响应，不断开连接。

_BACKOFF = (1, 2, 5, 10, 30)


class _LongConn:
    def __init__(self, key, conn):
        self.key = key
        self.conn = conn
        self.fingerprint = self._fp(conn)
        self.sock = None
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.state = "disconnected"  # connected / reconnecting / disconnected
        self.failures = 0
        self.next_retry = 0.0
        self.connect_count = 0
        self.dropped = 0
        self.last_error = ""
        self.closed = False
        self.manual_off = False  # 用户手动断开：不自动重连，等点「连接」
        self.master_ids = set()
        self._reconnecting = False
        self._discard_log_at = 0.0
        self._discard_suppressed = 0

    @staticmethod
    def _fp(conn):
        # 物理连接只看 IP:端口+协议；Unit ID 是设备属性，不进连接指纹，
        # 这样同网关下不同 Unit 的主站设备共享同一条长连接。
        return (conn["host"], conn["port"], conn["protocol"])

    def update(self, conn):
        """登记使用这条连接的设备。调用方须持 lock。"""
        if conn.get("id"):
            self.master_ids.add(conn["id"])
        self.conn = conn

    def _close_locked(self, reason=""):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
            self.buf = bytearray()
            log("conn", "主站长连接下线 %s:%d（%s，共 %d 个主站设备共用）%s"
                % (self.conn["host"], self.conn["port"],
                   "TCP 转 RTU" if self.conn["protocol"] == "rtu" else "标准 Modbus TCP",
                   max(1, len(self.master_ids)),
                   ("（%s）" % reason) if reason else ""),
                **_log_scope(self.conn))
        if self.state == "connected":
            self.state = "disconnected"

    def _schedule_retry_locked(self, error_text):
        self.failures += 1
        delay = _BACKOFF[min(self.failures - 1, len(_BACKOFF) - 1)]
        self.next_retry = time.monotonic() + delay
        self.state = "reconnecting"
        self.last_error = error_text
        self._start_reconnect_thread()
        return delay

    def _start_reconnect_thread(self):
        if self._reconnecting or self.closed:
            return
        self._reconnecting = True
        threading.Thread(target=self._reconnect_loop, daemon=True,
                         name="master-reconnect-%s" % self.key).start()

    def _reconnect_loop(self):
        try:
            while not self.closed:
                with self.lock:
                    if self.sock is not None or self.closed:
                        return
                    wait = self.next_retry - time.monotonic()
                if wait > 0:
                    time.sleep(min(wait, 1.0))
                    continue
                with self.lock:
                    if self.sock is not None or self.closed:
                        return
                    try:
                        self._connect_locked()
                        return
                    except ConnectionError:
                        continue  # 已排下一次退避，循环等待
        finally:
            self._reconnecting = False

    def _connect_locked(self):
        try:
            sock = _connect(self.conn)
        except ConnectionError as e:
            delay = self._schedule_retry_locked(str(e))
            log("conn", "主站长连接 %s %s:%d 连接失败：%s；%ds 后自动重连"
                % (self.conn["name"], self.conn["host"], self.conn["port"], e, delay),
                **_log_scope(self.conn))
            raise
        sock.settimeout(self.conn["timeoutSec"])
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.sock = sock
        self.buf = bytearray()
        self.state = "connected"
        self.failures = 0
        self.next_retry = 0.0
        self.last_error = ""
        self.connect_count += 1
        log("conn", "主站长连接上线 -> %s:%d（%s，第 %d 次连接，同 IP:端口的不同 Unit 设备共用）"
            % (self.conn["host"], self.conn["port"],
               "TCP 转 RTU" if self.conn["protocol"] == "rtu" else "标准 Modbus TCP",
               self.connect_count), **_log_scope(self.conn))

    def ensure_connected(self, force=False):
        """调用方须持 lock。force=True（手动操作）不等退避立即试。"""
        if self.sock is not None:
            return
        if self.manual_off:
            raise ConnectionError("长连接已手动断开，点设备详情里的「连接」重新连接")
        if not force and time.monotonic() < self.next_retry:
            wait = max(1, int(round(self.next_retry - time.monotonic())))
            raise ConnectionError("长连接断开重连中（%s），约 %ds 后自动重连"
                                  % (self.last_error or "对方无响应", wait))
        self._connect_locked()

    def drop_connection(self, reason):
        """发送/接收出错：关连接、排自动重连。调用方须持 lock。"""
        self._close_locked(reason)
        delay = self._schedule_retry_locked(reason)
        log("conn", "主站长连接 %s 已断开（%s），%ds 后自动重连"
            % (self.conn["name"], reason, delay), **_log_scope(self.conn))

    def close(self):
        with self.lock:
            self.closed = True
            self._close_locked("设备已删除或参数变更")
            self.state = "disconnected"

    def log_discard(self, reason, frame, conn=None):
        """丢弃不匹配帧立即记日志（收到消息就打印，不限流合并）。"""
        self.dropped += 1
        who = conn or self.conn
        log("frame", "主站 %s（Unit %d）收到并丢弃不匹配数据：%s（连接保持，继续等待匹配响应）"
            % (who["name"], who["unitId"], reason), hexs(frame), **_log_scope(who))

    def status(self):
        return {"state": self.state, "host": self.conn["host"],
                "port": self.conn["port"],
                "protocol": self.conn["protocol"],
                "connectCount": self.connect_count, "dropped": self.dropped,
                "manualOff": self.manual_off,
                "lastError": self.last_error}


_pool = {}
_pool_lock = threading.Lock()


def _pool_entry(conn):
    # 按 IP:端口+协议共享物理连接（网关下多个 Unit 设备共用一条）
    key = "%s:%d:%s" % (conn["host"].lower(), conn["port"], conn["protocol"])
    with _pool_lock:
        entry = _pool.get(key)
        if entry is None or entry.closed:
            entry = _LongConn(key, conn)
            _pool[key] = entry
        return entry


def sync_pool(masters):
    """配置保存后调用：登记各主站设备用的共享连接，
    关掉已没有任何设备使用的长连接。"""
    wanted = {}  # endpoint key -> {master ids}
    for m in masters or []:
        try:
            conn = sanitize_conn(m)
        except ValueError:
            continue
        key = "%s:%d:%s" % (conn["host"].lower(), conn["port"], conn["protocol"])
        wanted.setdefault(key, set())
        if conn.get("id"):
            wanted[key].add(conn["id"])
    with _pool_lock:
        stale = [k for k in _pool if k not in wanted]
        entries = [_pool.pop(k) for k in stale]
        for k, ids in wanted.items():
            entry = _pool.get(k)
            if entry is not None:
                entry.master_ids = set(ids)
    for entry in entries:
        entry.close()


def connection_status():
    """按主站设备 id 返回状态；同 IP:端口的多个设备共享同一连接状态。"""
    out = {}
    with _pool_lock:
        entries = list(_pool.values())
    for entry in entries:
        status = entry.status()
        status["sharedDevices"] = max(1, len(entry.master_ids))
        for mid in entry.master_ids:
            out[mid] = status
        if entry.conn.get("id"):
            out.setdefault(entry.conn["id"], status)
    return out


def _recv_more(entry, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("timeout")
    entry.sock.settimeout(remaining)
    chunk = entry.sock.recv(4096)
    if not chunk:
        raise ConnectionError("closed")
    entry.buf += chunk


def _read_matching_frame(entry, conn, fc, tid, deadline):
    """在长连接上读帧直到匹配当前请求；不匹配/垃圾帧丢弃继续等。
    返回 (resp_frame, resp_pdu)。超时抛 TimeoutError（连接保持）。"""
    unit = conn["unitId"]
    garbage = 0

    def flush_garbage():
        nonlocal garbage
        if garbage:
            entry.log_discard("无法解析的垃圾数据 %d 字节（网关广播或其他协议数据）" % garbage,
                              b"", conn)
            garbage = 0

    while True:
        if conn["protocol"] == "rtu":
            if len(entry.buf) < 2:
                _recv_more(entry, deadline)
                continue
            runit, rfc = entry.buf[0], entry.buf[1]
            base = rfc & 0x7F
            if rfc & 0x80:
                flen = 5
            elif base in (1, 2, 3, 4):
                if len(entry.buf) < 3:
                    _recv_more(entry, deadline)
                    continue
                if entry.buf[2] > 250:
                    del entry.buf[0]
                    garbage += 1
                    continue
                flen = 3 + entry.buf[2] + 2
            elif base in (5, 6, 15, 16):
                flen = 8
            else:
                del entry.buf[0]
                garbage += 1
                continue
            if len(entry.buf) < flen:
                _recv_more(entry, deadline)
                continue
            frame = bytes(entry.buf[:flen])
            if crc16(frame[:-2]) != frame[-2:]:
                # CRC 不对：可能是广播帧错位，逐字节重新对齐，不动连接
                del entry.buf[0]
                garbage += 1
                continue
            del entry.buf[:flen]
            flush_garbage()
            if runit != unit or rfc not in (fc, fc | 0x80):
                entry.log_discard(
                    "RTU 帧 Unit %d/FC%02d 与请求 Unit %d/FC%02d 不匹配（可能是网关广播的其他设备数据）"
                    % (runit, rfc, unit, fc), frame, conn)
                continue
            return frame, frame[1:-2]
        else:
            if len(entry.buf) < 7:
                _recv_more(entry, deadline)
                continue
            rtid, pid, length, runit = struct.unpack(">HHHB", bytes(entry.buf[:7]))
            if pid != 0 or length < 2 or length > 260:
                del entry.buf[0]
                garbage += 1
                continue
            if len(entry.buf) < 6 + length:
                _recv_more(entry, deadline)
                continue
            frame = bytes(entry.buf[:6 + length])
            del entry.buf[:6 + length]
            flush_garbage()
            resp_pdu = frame[7:]
            rfc = resp_pdu[0] if resp_pdu else 0
            if rtid != tid or runit != unit or rfc not in (fc, fc | 0x80):
                entry.log_discard(
                    "TCP 帧事务号 %d/Unit %d/FC%02d 与请求事务号 %d/Unit %d/FC%02d 不匹配"
                    "（可能是网关广播的其他设备数据）"
                    % (rtid, runit, rfc, tid, unit, fc), frame, conn)
                continue
            return frame, resp_pdu


def master_test(raw_conn):
    conn = sanitize_conn(raw_conn)
    entry = _pool_entry(conn)
    started = time.monotonic()
    with entry.lock:
        entry.update(conn)
        try:
            entry.ensure_connected(force=True)
        except ConnectionError as e:
            return {"text": str(e), "error": True, "connState": entry.state}
        ms = int((time.monotonic() - started) * 1000)
        state = entry.state
    log("conn", "主站调试 测试连接 %s %s:%d 成功（长连接保持，%d ms）"
        % (conn["name"], conn["host"], conn["port"], ms), **_log_scope(conn))
    return {"text": "连接成功：%s:%d 长连接已建立并保持（%d ms）。协议 %s，Unit ID %d，"
                    "扫描/轮询/写入都复用这条连接。"
            % (conn["host"], conn["port"], ms,
               "TCP 转 RTU" if conn["protocol"] == "rtu" else "标准 Modbus TCP",
               conn["unitId"]),
            "error": False, "connState": state}


def master_transact(raw_conn, fc, addr, pdu, label, poll=False):
    """在长连接上发送一帧并等匹配响应。不匹配的广播/垃圾帧丢弃继续等；
    超时只算本次请求失败、连接保持；连接断开则自动重连（退避）。
    返回 requestHex/responseHex/text/error/values/connState/dropped。"""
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
              "error": False, "values": [], "connState": "disconnected", "dropped": 0}
    is_write = fc in (5, 6, 15, 16)
    if unit == 0 and not is_write:
        result["requestHex"] = ""
        result["text"] = "Unit ID 0 是广播地址，只能写、不能读。把连接的 Unit ID 改成从站站号再读。"
        result["error"] = True
        log("error", "%s %s：%s" % (label, conn["name"], result["text"]), **scope)
        return result
    entry = _pool_entry(conn)
    with entry.lock:
        entry.update(conn)
        try:
            entry.ensure_connected(force=not poll)
        except ConnectionError as e:
            result["text"] = str(e)
            result["error"] = True
            result["connState"] = entry.state
            result["dropped"] = entry.dropped
            if not poll:
                log("error", "%s 连接 %s %s:%d 失败：%s"
                    % (label, conn["name"], conn["host"], conn["port"], e), **scope)
            return result
        dropped_before = entry.dropped
        try:
            entry.sock.sendall(frame)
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
                result["connState"] = entry.state
                return result
            deadline = time.monotonic() + conn["timeoutSec"]
            resp_frame, resp_pdu = _read_matching_frame(entry, conn, fc, tid, deadline)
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
            result["responseHex"] = hexs(resp_frame)
            result["text"] = text
            result["error"] = is_error
            result["values"] = values
            # 收到消息就打印：轮询响应也立即记日志，不等下一周期
            log(["error", "frame"] if is_error else ["frame"],
                "%s 收到响应 %s FC%02d：%s" % (label, conn["name"], fc, text),
                hexs(resp_frame), **scope)
            return result
        except (socket.timeout, TimeoutError):
            result["text"] = ("超时：%ss 内没收到匹配响应（不匹配的广播数据已丢弃；"
                              "检查 IP/端口/Unit ID/协议，标准 TCP 和 TCP 转 RTU 不能混用）"
                              % conn["timeoutSec"])
            result["error"] = True
            log("error", "%s %s %s:%d 超时无匹配响应（长连接保持，不断开）"
                % (label, conn["name"], conn["host"], conn["port"]), hexs(frame), **scope)
            return result
        except ConnectionError as e:
            reason = "对方关闭了连接" if str(e) == "closed" else str(e)
            entry.drop_connection(reason)
            result["text"] = reason + "，已安排自动重连"
            result["error"] = True
            log("error", "%s %s：%s" % (label, conn["name"], result["text"]), hexs(frame), **scope)
            return result
        except OSError as e:
            entry.drop_connection("发送/接收失败：%s" % e)
            result["text"] = "发送/接收失败：%s，已安排自动重连" % e
            result["error"] = True
            log("error", "%s %s：%s" % (label, conn["name"], result["text"]), hexs(frame), **scope)
            return result
        finally:
            result["connState"] = entry.state
            result["dropped"] = entry.dropped - dropped_before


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


def master_connection(raw_conn, action):
    """手动断开/连接主站长连接（同 IP:端口共享连接的设备一起受影响）。"""
    conn = sanitize_conn(raw_conn)
    entry = _pool_entry(conn)
    with entry.lock:
        entry.update(conn)
        if action == "disconnect":
            entry.manual_off = True
            entry._close_locked("用户手动断开")
            entry.state = "disconnected"
            log("conn", "主站 %s 长连接已手动断开 %s:%d（点「连接」恢复，自动重连已停）"
                % (conn["name"], conn["host"], conn["port"]), **_log_scope(conn))
            return {"ok": True, "connState": entry.state,
                    "text": "已断开与 %s:%d 的长连接。" % (conn["host"], conn["port"])}
        if action == "connect":
            entry.manual_off = False
            try:
                entry.ensure_connected(force=True)
            except ConnectionError as e:
                return {"ok": False, "connState": entry.state, "text": str(e)}
            log("conn", "主站 %s 已手动连接 %s:%d（长连接保持）"
                % (conn["name"], conn["host"], conn["port"]), **_log_scope(conn))
            return {"ok": True, "connState": entry.state,
                    "text": "已连接 %s:%d，长连接保持。" % (conn["host"], conn["port"])}
    raise ValueError("action 只能是 connect 或 disconnect")
