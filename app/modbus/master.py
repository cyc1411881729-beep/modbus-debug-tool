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


# 主站每点位最后修改（成功写入）/读取（成功读到）时间：
# key=(master_id, area, unit_id, addr)——同地址不同 Unit 是不同点位
_point_times = {}
_point_times_lock = threading.Lock()


def _mark_point_time(master_id, area, addr, kind, ts=None, unit_id=1):
    if not master_id:
        return
    with _point_times_lock:
        entry = _point_times.setdefault((master_id, area, unit_id, addr),
                                        {"modified": None, "read": None})
        entry[kind] = time.time() if ts is None else ts


# 主站每点位最近一次成功读到的值（自动连接轮询在后端跑，网页打开
# 就能看到值，不用先点开始轮询）：key=(master_id, area, unit_id, addr)
_point_values = {}


def _mark_point_value(master_id, area, addr, value, unit_id=1):
    if not master_id:
        return
    with _point_times_lock:
        _point_values[(master_id, area, unit_id, addr)] = {
            "value": value, "at": time.time()}


def point_values_snapshot():
    with _point_times_lock:
        return {"%s:%s:%d:%d" % k: dict(v) for k, v in _point_values.items()}


def point_times_snapshot():
    with _point_times_lock:
        return {"%s:%s:%d:%d" % k: dict(v) for k, v in _point_times.items()}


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
        # Unit 在点位上：请求时 conn.unitId 是本次请求的站号；
        # 没带时用设备默认站号（旧配置设备 unitId 迁移来的 defaultUnitId）
        "unitId": int(round(_num(raw.get("unitId"),
                                 _num(raw.get("defaultUnitId"), 1, 0, 247), 0, 247))),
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
    """一条物理长连接 + 后台持续读线程。

    读线程一直收数据：有待响应请求且帧匹配（事务号/Unit/功能码）就交给
    请求；其余帧（网关广播的其他设备数据、空闲时收到的帧、垃圾数据）
    立即记日志并丢弃，不断开连接。这样网关一直广播时日志能实时看到，
    不会堆在缓冲区里等下次请求才被读到。
    """

    def __init__(self, key, conn):
        self.key = key
        self.conn = conn
        self.fingerprint = self._fp(conn)
        self.sock = None
        self.buf = bytearray()
        self.lock = threading.Lock()       # 请求串行锁（一次一个请求）
        self.io_lock = threading.Lock()    # 保护 sock/buf/pending
        self.pending = None                # {tid, unit, fc, conn, event, frame, pdu, error}
        self.generation = 0
        self.garbage = 0
        self.state = "disconnected"  # connected / reconnecting / disconnected
        self.failures = 0
        self.next_retry = 0.0
        self.connect_count = 0
        self.dropped = 0
        self.last_error = ""
        self.closed = False
        # 运行数据统计（本次运行累计，重连不清零，程序重启清零）
        self.bytes_sent = 0
        self.bytes_recv = 0
        self.frames_sent = 0
        self.frames_recv = 0
        self.requests = 0
        self.responses = 0
        self.exceptions = 0
        self.timeouts = 0
        self.disconnects = 0
        self.connected_at = None      # 最近一次连接建立时间
        self.last_sent_at = None
        self.last_recv_at = None
        self.last_disconnect_at = None
        self.manual_off = False  # 用户手动断开：不自动重连，等点「连接」
        self.master_ids = set()
        self._reconnecting = False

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

    def _shutdown_sock(self, sock):
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _close_locked(self, reason=""):
        """调用方须持 lock。关连接并唤醒读线程/待响应请求。"""
        with self.io_lock:
            sock, self.sock = self.sock, None
            self.buf = bytearray()
            self.generation += 1
            pending, self.pending = self.pending, None
        if pending is not None:
            pending["error"] = reason or "连接已断开"
            pending["event"].set()
        if sock is not None:
            self.disconnects += 1
            self.last_disconnect_at = time.time()
            self._shutdown_sock(sock)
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
        if self._reconnecting or self.closed or self.manual_off:
            return
        self._reconnecting = True
        threading.Thread(target=self._reconnect_loop, daemon=True,
                         name="master-reconnect-%s" % self.key).start()

    def _reconnect_loop(self):
        try:
            while not self.closed and not self.manual_off:
                with self.lock:
                    if self.sock is not None or self.closed or self.manual_off:
                        return
                    wait = self.next_retry - time.monotonic()
                if wait > 0:
                    time.sleep(min(wait, 1.0))
                    continue
                with self.lock:
                    if self.sock is not None or self.closed or self.manual_off:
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
        sock.settimeout(0.5)  # 读线程短超时轮转，及时处理断开/垃圾数据刷日志
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        with self.io_lock:
            self.sock = sock
            self.buf = bytearray()
            self.garbage = 0
            self.generation += 1
            gen = self.generation
        self.state = "connected"
        self.connected_at = time.time()
        self.failures = 0
        self.next_retry = 0.0
        self.last_error = ""
        self.connect_count += 1
        threading.Thread(target=self._reader_loop, args=(sock, gen), daemon=True,
                         name="master-reader-%s" % self.key).start()
        log("conn", "主站长连接上线 -> %s:%d（%s，第 %d 次连接，同连接下不同 Unit 的点位共用；"
                    "后台持续读取，网关广播会实时记日志）"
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
        """发送出错：关连接、排自动重连。调用方须持 lock。"""
        was = self.sock is not None
        self._close_locked(reason)
        if was or self.state != "reconnecting":
            delay = self._schedule_retry_locked(reason)
            log("conn", "主站长连接 %s 已断开（%s），%ds 后自动重连"
                % (self.conn["name"], reason, delay), **_log_scope(self.conn))

    def _reader_disconnected(self, sock, gen, reason):
        """读线程发现对方断开：关连接、通知待响应请求、排自动重连。"""
        with self.io_lock:
            if self.sock is not sock or gen != self.generation:
                return  # 已被手动断开/新连接取代
            self.sock = None
            self.buf = bytearray()
            self.generation += 1
            pending, self.pending = self.pending, None
        if pending is not None:
            pending["error"] = reason
            pending["event"].set()
        self.disconnects += 1
        self.last_disconnect_at = time.time()
        self._shutdown_sock(sock)
        if self.closed or self.manual_off:
            self.state = "disconnected"
            return
        # 排重连（退避）；重连线程会等请求锁，不与正在处理的请求抢
        self.failures += 1
        delay = _BACKOFF[min(self.failures - 1, len(_BACKOFF) - 1)]
        self.next_retry = time.monotonic() + delay
        self.state = "reconnecting"
        self.last_error = reason
        log("conn", "主站长连接下线 %s:%d（%s），%ds 后自动重连"
            % (self.conn["host"], self.conn["port"], reason, delay),
            **_log_scope(self.conn))
        self._start_reconnect_thread()

    def close(self):
        with self.lock:
            self.closed = True
            self._close_locked("设备已删除或参数变更")
            self.state = "disconnected"

    def log_discard(self, reason, frame, conn=None):
        """丢弃不匹配/广播帧立即记日志（收到消息就打印，不限流合并）。"""
        self.dropped += 1
        who = conn or self.conn
        log("frame", "主站 %s 收到广播/不匹配数据并丢弃：%s（连接保持）"
            % (who["name"], reason), hexs(frame), **_log_scope(who))

    def _flush_garbage(self):
        with self.io_lock:
            n, self.garbage = self.garbage, 0
        if n:
            self.log_discard("无法解析的垃圾数据 %d 字节（网关广播或其他协议数据）" % n, b"")

    def _extract_frames(self):
        """从 buf 提取完整帧。调用方须持 io_lock。
        返回 [(frame, pdu, tid, unit, fc), ...]，垃圾字节计入 self.garbage。"""
        frames = []
        buf = self.buf
        while True:
            if self.conn["protocol"] == "rtu":
                if len(buf) < 2:
                    break
                unit, fc = buf[0], buf[1]
                base = fc & 0x7F
                if fc & 0x80:
                    flen = 5
                elif base in (1, 2, 3, 4):
                    if len(buf) < 3:
                        break
                    if buf[2] > 250:
                        del buf[0]; self.garbage += 1; continue
                    flen = 3 + buf[2] + 2
                elif base in (5, 6, 15, 16):
                    # 响应 8 字节；广播的请求 FC15/16 更长（字节数在第 7 字节）。
                    # 先按 8 字节试 CRC，对不上且长度够再按请求帧长试。
                    flen = 8
                    if len(buf) >= 8 and crc16(bytes(buf[:6])) != bytes(buf[6:8]) \
                            and base in (15, 16) and len(buf) >= 9:
                        req_len = 9 + buf[6]
                        if len(buf) >= req_len and crc16(bytes(buf[:req_len - 2])) == bytes(buf[req_len - 2:req_len]):
                            flen = req_len
                else:
                    del buf[0]; self.garbage += 1; continue
                if len(buf) < flen:
                    break
                frame = bytes(buf[:flen])
                if crc16(frame[:-2]) != frame[-2:]:
                    del buf[0]; self.garbage += 1; continue
                del buf[:flen]
                frames.append((frame, frame[1:-2], 0, unit, fc))
            else:
                if len(buf) < 7:
                    break
                tid, pid, length, unit = struct.unpack(">HHHB", bytes(buf[:7]))
                if pid != 0 or length < 2 or length > 260:
                    del buf[0]; self.garbage += 1; continue
                if len(buf) < 6 + length:
                    break
                frame = bytes(buf[:6 + length])
                del buf[:6 + length]
                pdu = frame[7:]
                frames.append((frame, pdu, tid, unit, pdu[0] if pdu else 0))
        return frames

    def _dispatch_frame(self, frame, pdu, tid, unit, fc):
        self.frames_recv += 1
        if fc & 0x80:
            self.exceptions += 1
        with self.io_lock:
            pending = self.pending
            matched = False
            if pending is not None:
                if self.conn["protocol"] == "rtu":
                    matched = unit == pending["unit"] and fc in (pending["fc"], pending["fc"] | 0x80)
                else:
                    matched = (tid == pending["tid"] and unit == pending["unit"]
                               and fc in (pending["fc"], pending["fc"] | 0x80))
            if matched:
                self.pending = None
        if matched:
            pending["frame"] = frame
            pending["pdu"] = pdu
            pending["event"].set()
            return
        if pending is None:
            reason = ("无待响应请求（网关广播）：%s Unit %d FC%02d %s"
                      % ("RTU" if self.conn["protocol"] == "rtu" else "TCP 事务号 %d" % tid,
                         unit, fc, pdu_summary(pdu) if pdu else ""))
            self.log_discard(reason, frame)
        else:
            who = pending["conn"]
            if self.conn["protocol"] == "rtu":
                reason = ("RTU 帧 Unit %d/FC%02d 与请求 Unit %d/FC%02d 不匹配"
                          "（可能是网关广播的其他设备数据）"
                          % (unit, fc, pending["unit"], pending["fc"]))
            else:
                reason = ("TCP 帧事务号 %d/Unit %d/FC%02d 与请求事务号 %d/Unit %d/FC%02d 不匹配"
                          "（可能是网关广播的其他设备数据）"
                          % (tid, unit, fc, pending["tid"], pending["unit"], pending["fc"]))
            self.log_discard(reason, frame, who)

    def _reader_loop(self, sock, gen):
        """后台持续读：空闲时广播帧也立即解析记日志，不等下次请求。"""
        while True:
            with self.io_lock:
                if self.sock is not sock or gen != self.generation or self.closed:
                    return
            try:
                chunk = sock.recv(4096)
            except (socket.timeout, TimeoutError):
                self._flush_garbage()
                continue
            except OSError as e:
                self._reader_disconnected(sock, gen, "接收失败：%s" % e)
                return
            if not chunk:
                self._reader_disconnected(sock, gen, "对方关闭了连接")
                return
            self.bytes_recv += len(chunk)
            self.last_recv_at = time.time()
            with self.io_lock:
                if self.sock is not sock or gen != self.generation:
                    return
                self.buf += chunk
                if len(self.buf) > 65536:  # 防广播洪水撑爆缓冲
                    self.garbage += len(self.buf)
                    self.buf = bytearray()
                frames = self._extract_frames()
            if frames:
                self._flush_garbage()
            for frame, pdu, tid, unit, fc in frames:
                self._dispatch_frame(frame, pdu, tid, unit, fc)

    def status(self):
        now = time.time()
        online = self.state == "connected" and self.sock is not None
        return {"state": self.state, "host": self.conn["host"],
                "port": self.conn["port"],
                "protocol": self.conn["protocol"],
                "connectCount": self.connect_count, "dropped": self.dropped,
                "manualOff": self.manual_off,
                "lastError": self.last_error,
                # 运行数据（本次运行累计，重连不清零，重启清零）
                "online": online,
                "connectedAt": self.connected_at,
                "onlineSec": int(now - self.connected_at)
                             if online and self.connected_at else 0,
                "bytesSent": self.bytes_sent, "bytesRecv": self.bytes_recv,
                "framesSent": self.frames_sent, "framesRecv": self.frames_recv,
                "requests": self.requests, "responses": self.responses,
                "exceptions": self.exceptions, "timeouts": self.timeouts,
                "disconnects": self.disconnects,
                "lastSentAt": self.last_sent_at,
                "lastRecvAt": self.last_recv_at,
                "lastDisconnectAt": self.last_disconnect_at}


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
    """配置保存后调用：登记各主站设备用的共享连接（代表设备用于空闲
    广播日志归属），关掉已没有任何设备使用的长连接。"""
    wanted = {}  # endpoint key -> (代表 conn, {master ids})
    for m in masters or []:
        try:
            conn = sanitize_conn(m)
        except ValueError:
            continue
        key = "%s:%d:%s" % (conn["host"].lower(), conn["port"], conn["protocol"])
        if key not in wanted:
            wanted[key] = (conn, set())
        if conn.get("id"):
            wanted[key][1].add(conn["id"])
    with _pool_lock:
        stale = [k for k in _pool if k not in wanted]
        entries = [_pool.pop(k) for k in stale]
        for k, (conn, ids) in wanted.items():
            entry = _pool.get(k)
            if entry is not None:
                entry.master_ids = set(ids)
                if entry.conn.get("id") not in ids:
                    entry.conn = conn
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
    return {"text": "连接成功：%s:%d 长连接已建立并保持（%d ms）。协议 %s，"
                    "扫描/轮询/写入都复用这条连接，站号在点位上（1!10001）。"
            % (conn["host"], conn["port"], ms,
               "TCP 转 RTU" if conn["protocol"] == "rtu" else "标准 Modbus TCP"),
            "error": False, "connState": state}


def master_transact(raw_conn, fc, addr, pdu, label, poll=False, detail=""):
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
        result["text"] = "Unit ID 0 是广播地址，只能写、不能读。把点位的站号改成从站站号再读。"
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
        pending = None
        try:
            if unit != 0:
                pending = {"tid": tid, "unit": unit, "fc": fc, "conn": conn,
                           "event": threading.Event(), "frame": None, "pdu": None,
                           "error": ""}
                with entry.io_lock:
                    entry.pending = pending
            entry.sock.sendall(frame)
            entry.bytes_sent += len(frame)
            entry.frames_sent += 1
            entry.requests += 1
            entry.last_sent_at = time.time()
            if not poll:
                log(["write", "frame"] if is_write else ["frame"],
                    "%s 发送 %s %s:%d Unit %d %s%s"
                    % (label, conn["name"], conn["host"], conn["port"], unit, pdu_summary(pdu),
                       ("（%s）" % detail) if detail else ""),
                    hexs(frame), **scope)
            if unit == 0:
                now = time.time()
                for area, taddr, _v in write_targets(pdu):
                    _mark_point_time(conn.get("id"), area, taddr, "modified", now, unit)
                result["responseHex"] = "—（广播无响应）"
                result["text"] = "广播写已发送到 %s:%d（Unit ID 0 从站不回响应）" % (conn["host"], conn["port"])
                result["connState"] = entry.state
                return result
            if not pending["event"].wait(conn["timeoutSec"]):
                with entry.io_lock:
                    if entry.pending is pending:
                        entry.pending = None
                raise TimeoutError("timeout")
            if pending["error"]:
                raise ConnectionError(pending["error"])
            resp_frame, resp_pdu = pending["frame"], pending["pdu"]
            entry.responses += 1
            text, is_error, values = parse_response(fc, addr, resp_pdu)
            if not is_error:
                now = time.time()
                if fc in (1, 2, 3, 4):
                    qty = struct.unpack(">H", pdu[3:5])[0] if len(pdu) >= 5 else len(values)
                    for i in range(min(qty, len(values))):
                        _mark_point_time(conn.get("id"), FC_AREA[fc], addr + i, "read", now, unit)
                        _mark_point_value(conn.get("id"), FC_AREA[fc], addr + i,
                                          values[i], unit)
                elif is_write:
                    for area, taddr, _v in write_targets(pdu):
                        _mark_point_time(conn.get("id"), area, taddr, "modified", now, unit)
            result["responseHex"] = hexs(resp_frame)
            result["text"] = text
            result["error"] = is_error
            result["values"] = values
            # 收到消息就打印：轮询响应也立即记日志，不等下一周期
            log(["error", "frame"] if is_error else ["frame"],
                "%s 收到响应 %s FC%02d：%s%s" % (label, conn["name"], fc, text,
                                                 ("（%s）" % detail) if detail else ""),
                hexs(resp_frame), **scope)
            return result
        except (socket.timeout, TimeoutError):
            entry.timeouts += 1
            result["text"] = ("超时：%ss 内没收到匹配响应（不匹配的广播数据已丢弃；"
                              "检查 IP/端口/Unit ID/协议，标准 TCP 和 TCP 转 RTU 不能混用）"
                              % conn["timeoutSec"])
            result["error"] = True
            log("error", "%s %s %s:%d 超时无匹配响应（长连接保持，不断开）"
                % (label, conn["name"], conn["host"], conn["port"]), hexs(frame), **scope)
            return result
        except ConnectionError as e:
            reason = "对方关闭了连接" if str(e) == "closed" else str(e)
            if entry.sock is not None:
                entry.drop_connection(reason)
            # sock 已空 = 读线程已处理断开并排了重连，不重复处理
            result["text"] = reason + ("，已安排自动重连" if not entry.manual_off else "")
            result["error"] = True
            log("error", "%s %s：%s" % (label, conn["name"], result["text"]), hexs(frame), **scope)
            return result
        except OSError as e:
            with entry.io_lock:
                if pending is not None and entry.pending is pending:
                    entry.pending = None
            if entry.sock is not None:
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


def master_read_points(raw_conn, area, addresses=None, poll=False, points=None,
                       interval_sec=0):
    """一次读多个点位（同间隔轮询合并用），按 Unit 分组发请求。

    points: [{"unitId": 1, "address": 10}, ...]（新写法，点位带站号）；
    addresses: [10, 11] 旧写法，站号用 conn.unitId。
    同 Unit 同区地址排序去重后分段：相邻间隔不大（寄存器 ≤32、位 ≤256）
    且整段不超过协议上限（寄存器 125、位 2000）时合并成一次批量读，
    中间地址一并读回但只取需要的点位；间隔太大自动分段。
    返回 values 键为 "unit:address"，同时保留旧的 "address" 键兼容。
    interval_sec 是命令间隔（秒，可小数）：一条命令发完、收到响应（或超时）后，
    等待该时间再发下一条命令（分段/多 Unit 之间），不是固定周期。
    """
    if area not in AREAS:
        raise ValueError("区域不对")
    base_conn = sanitize_conn(raw_conn)
    wanted = []  # [(unit, addr)]
    if points:
        for pt in points:
            if not isinstance(pt, dict):
                raise ValueError("点位格式不对")
            unit = int(round(_num(pt.get("unitId"), base_conn["unitId"], 0, 247)))
            wanted.append((unit, int(pt.get("address", 0))))
    else:
        wanted = [(base_conn["unitId"], int(a)) for a in (addresses or [])]
    wanted = sorted(set(wanted))
    if not wanted:
        raise ValueError("没有要读的点位")
    if wanted[0][1] < 0 or wanted[-1][1] > 65535:
        raise ValueError("地址要在 0~65535")
    max_qty = 2000 if area in BIT_AREAS else 125
    max_gap = 256 if area in BIT_AREAS else 32
    by_unit = {}
    for unit, addr in wanted:
        by_unit.setdefault(unit, []).append(addr)
    fc = AREA_READ_FC[area]
    values = {}
    requests, responses, texts, errors = [], [], [], []
    segments_out = []
    jobs = []  # [(unit, start, pts)] 全部命令先排好，命令之间按间隔等待
    for unit in sorted(by_unit):
        addrs = sorted(by_unit[unit])
        segments = []
        for a in addrs:
            if segments:
                start, pts = segments[-1]
                if a - pts[-1] - 1 <= max_gap and a - start + 1 <= max_qty:
                    pts.append(a)
                    continue
            segments.append((a, [a]))
        jobs.extend((unit, start, pts) for start, pts in segments)
    wait_sec = max(0.0, min(3600.0, float(interval_sec or 0)))
    for job_idx, (unit, start, pts) in enumerate(jobs):
        if job_idx and wait_sec:
            # 命令间隔：上一条命令已收到响应/超时，等待后再发下一条
            time.sleep(wait_sec)
        conn = dict(base_conn, unitId=unit)
        if True:
            count = pts[-1] - start + 1
            pdu = struct.pack(">BHH", fc, start, count)
            detail = ("一次请求读 %d 个%s点位（Unit %d，地址 %s）"
                      % (len(pts), AREA_LABEL[area], unit,
                         ",".join(str(x) for x in pts))
                      if len(pts) > 1 else "Unit %d" % unit)
            result = master_transact(conn, fc, start, pdu,
                                     "主站合并轮询" if len(pts) > 1 else "主站读取",
                                     poll=poll, detail=detail)
            requests.append(result["requestHex"])
            responses.append(result["responseHex"])
            texts.append(result["text"])
            segments_out.append({"unitId": unit, "start": start,
                                 "count": count, "points": pts})
            if result["error"]:
                errors.append(result["text"])
            else:
                for a in pts:
                    idx = a - start
                    if idx < len(result["values"]):
                        values["%d:%d" % (unit, a)] = result["values"][idx]
                        values[str(a)] = result["values"][idx]
    return {"values": values, "area": area,
            "points": [{"unitId": u, "address": a} for u, a in wanted],
            "addresses": [a for _u, a in wanted],
            "segments": segments_out,
            "requestHex": " | ".join(r for r in requests if r),
            "responseHex": " | ".join(r for r in responses if r),
            "text": "；".join(texts), "error": bool(errors)}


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


# ------------------------------------------------------------- 自动连接轮询
# 主站设备开了 autoConnect（是否自动连接）：程序启动（或保存开启）后
# 后端自动连接该设备并开始轮询，不用打开网页点「开始轮询」。
# 指令发送间隔语义与网页一致（单位 ms）：点位间隔 >0 用点位的，
# 否则用设备间隔；都为 0 只轮询一次（启动后读一遍就停，连接保持）。
# 发送完一条指令、收到响应（或超时）后等待该时间才发送下一条，
# 不是固定周期起点。连接失败记日志、不阻塞启动，
# 后续轮询按长连接退避自动重连。

_auto_pollers = {}  # master_id -> {fingerprint, stop, thread, state, lastError}
_auto_poll_lock = threading.Lock()


def _auto_fingerprint(master):
    watch = tuple(sorted(
        (w.get("id", ""), w.get("area"), w.get("unitId", 1),
         w.get("address"), w.get("pollIntervalMs", 0))
        for w in master.get("watch", [])))
    return (master.get("host"), master.get("port"), master.get("protocol"),
            master.get("timeoutSec"), master.get("pollIntervalMs", 0), watch)


def _effective_interval_ms(master, w):
    if w and w.get("pollIntervalMs"):
        return float(w["pollIntervalMs"])
    return float(master.get("pollIntervalMs") or 0)


def _poll_groups(master):
    groups, once = {}, []
    for w in master.get("watch", []):
        interval = _effective_interval_ms(master, w)
        if not interval:
            once.append(w)
        else:
            groups.setdefault(interval, []).append(w)
    return groups, once


def _read_group(master, points, interval_ms):
    """一组点位按区分开顺序读（指令之间等 interval_ms 毫秒）。返回是否有错。"""
    by_area = {}
    for w in points:
        by_area.setdefault(w["area"], []).append(w)
    had_error = False
    areas = sorted(by_area, key=lambda a: AREAS.index(a))
    for idx, area in enumerate(areas):
        if idx and interval_ms:
            time.sleep(interval_ms / 1000.0)
        result = master_read_points(
            master, area, poll=True, interval_sec=interval_ms / 1000.0,
            points=[{"unitId": w.get("unitId", 1), "address": w["address"]}
                    for w in by_area[area]])
        if result.get("error"):
            had_error = True
    return had_error


def _auto_poll_loop(master, entry):
    stop = entry["stop"]
    name = master.get("name", "主站")
    groups, once = _poll_groups(master)
    log("conn", "主站「%s」已开启自动连接：启动自动连接 %s:%d 并开始轮询"
        "（共 %d 个点位%s）"
        % (name, master.get("host"), master.get("port"),
           len(master.get("watch", [])),
           "，间隔为 0 的 %d 个只轮询一次" % len(once) if once else ""),
        master_id=master.get("id"), port=master.get("port"))
    # 先连接（失败记日志不阻塞，后续轮询会按退避重连）
    test = master_test(master)
    if test.get("error"):
        entry["state"] = "reconnecting"
        entry["lastError"] = test.get("text", "")
        log("error", "主站「%s」自动连接失败：%s（不阻塞启动，轮询会继续重试）"
            % (name, test.get("text", "")),
            master_id=master.get("id"), port=master.get("port"))
    else:
        entry["state"] = "polling"
    if once and not stop.is_set():
        _read_group(master, once, 0)
        log("system", "主站「%s」自动轮询：间隔为 0 的 %d 个点位已只轮询一次"
            % (name, len(once)), master_id=master.get("id"),
            port=master.get("port"))
    if not groups:
        entry["state"] = "once-done"
        return
    due = {interval: 0.0 for interval in groups}  # 立即先读一遍
    while not stop.is_set():
        now = time.monotonic()
        next_due = None
        for interval in sorted(groups):
            if stop.is_set():
                break
            if now >= due[interval]:
                had_error = _read_group(master, groups[interval], interval)
                entry["state"] = "reconnecting" if had_error else "polling"
                # 指令发送间隔：这组指令全部发完/收到响应后，等 interval ms 再发
                due[interval] = time.monotonic() + interval / 1000.0
            if next_due is None or due[interval] < next_due:
                next_due = due[interval]
        wait = 0.2 if next_due is None else max(
            0.05, min(0.5, next_due - time.monotonic()))
        stop.wait(wait)
    entry["state"] = "stopped"


def sync_auto_poll(masters):
    """配置保存/启动后调用：按 autoConnect 启停各主站的自动轮询线程。
    配置没变的设备不重启线程（避免每次保存都重读一遍只轮询一次的点位）。"""
    wanted = {}
    for m in masters or []:
        if m.get("autoConnect") and m.get("id"):
            wanted[m["id"]] = m
    with _auto_poll_lock:
        for mid in list(_auto_pollers):
            entry = _auto_pollers[mid]
            master = wanted.get(mid)
            if master is None or _auto_fingerprint(master) != entry["fingerprint"]:
                entry["stop"].set()
                del _auto_pollers[mid]
        for mid, master in wanted.items():
            if mid in _auto_pollers:
                continue
            entry = {"fingerprint": _auto_fingerprint(master),
                     "stop": threading.Event(), "state": "starting",
                     "lastError": ""}
            _auto_pollers[mid] = entry
            thread = threading.Thread(
                target=_auto_poll_loop, args=(dict(master), entry),
                daemon=True, name="master-auto-poll-%s" % mid)
            entry["thread"] = thread
            thread.start()


def auto_poll_status():
    with _auto_poll_lock:
        return {mid: {"state": e.get("state", ""),
                      "lastError": e.get("lastError", "")}
                for mid, e in _auto_pollers.items()}
