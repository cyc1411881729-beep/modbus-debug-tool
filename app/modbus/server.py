"""从站监听服务：一个端口一个 PortServer，TCP / RTU over TCP / both 双协议自动识别。"""
import socket
import struct
import threading
import time

from ..constants import AREA_LABEL, BIT_AREAS, EXCEPTION_TEXT
from ..logs import log
from .protocol import crc16, handle_pdu, hexs, pdu_summary, recv_exact, write_targets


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
        self.conn_info = {}  # sock -> {ip, port, connected_at, protocol, unit}
        self.lock = threading.Lock()
        self.stopped = False
        self._started = False
        # 运行数据统计（本次运行累计，重连不清零，程序重启清零）：
        # 端口级连接计数 + 按 Unit 分列的帧/字节统计
        self.accept_count = 0
        self.disconnect_count = 0
        self.last_connect_at = None
        self.last_disconnect_at = None
        self.stats_by_unit = {}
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

    def _stats(self, unit):
        return self.stats_by_unit.setdefault(unit, {
            "bytesSent": 0, "bytesRecv": 0, "framesSent": 0, "framesRecv": 0,
            "requests": 0, "responses": 0, "exceptions": 0,
            "lastSentAt": None, "lastRecvAt": None})

    def stats_snapshot(self, unit):
        """某从站（Unit）的运行数据：在线/上线时间/收发量/最近收发等。"""
        now = time.time()
        with self.lock:
            infos = [dict(v) for v in self.conn_info.values()]
            stats = dict(self._stats(unit))
        mine = [i for i in infos if i.get("unit") == unit]
        peers = mine or infos  # 还没收到该 Unit 帧时显示本端口连接
        connected_at = min((i["connected_at"] for i in peers), default=None)
        return dict(stats,
                    listening=not self.stopped,
                    online=bool(infos),
                    connections=len(infos),
                    unitConnections=len(mine),
                    connectedAt=connected_at,
                    onlineSec=int(now - connected_at) if connected_at else 0,
                    acceptCount=self.accept_count,
                    disconnects=self.disconnect_count,
                    lastConnectAt=self.last_connect_at,
                    lastDisconnectAt=self.last_disconnect_at)

    def _send(self, conn, frame, unit, resp):
        conn.sendall(frame)
        stats = self._stats(unit)
        stats["bytesSent"] += len(frame)
        stats["framesSent"] += 1
        stats["responses"] += 1
        stats["lastSentAt"] = time.time()
        if resp and resp[0] & 0x80:
            stats["exceptions"] += 1

    def _crc_check_for(self, unit):
        """该 Unit 的从站是否校验 RTU CRC。广播（0）看本端口任一从站：
        有从站关了校验就接受。未知 Unit 按校验处理（丢弃）。"""
        if unit == 0:
            return all(sl.rtu_crc_check for sl in self.slaves_by_unit.values())
        slave = self.slaves_by_unit.get(unit)
        return slave.rtu_crc_check if slave is not None else True

    def _proto_label(self):
        return {"rtu": "TCP 转 RTU", "both": "TCP+RTU 双协议（自动识别）"}.get(
            self.protocol, "标准 Modbus TCP")

    def start(self):
        self._started = True
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()
        units = ", ".join(str(u) for u in sorted(self.slaves_by_unit))
        log("system", "Modbus 监听 %s:%d（%s），从站 Unit ID: %s"
            % (self.host, self.port,
               self._proto_label(), units),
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

    def connections_snapshot(self):
        """当前在线连接列表：对方 IP/端口、连接时间、已连接时长、协议、最近 Unit。"""
        now = time.time()
        with self.lock:
            infos = [dict(v) for v in self.conn_info.values()]
        out = []
        for info in infos:
            out.append({"ip": info["ip"], "port": info["port"],
                        "peer": "%s:%d" % (info["ip"], info["port"]),
                        "connectedAt": info["connected_at"],
                        "durationSec": max(0, int(now - info["connected_at"])),
                        "protocol": info["protocol"] or self._proto_label(),
                        "unit": info["unit"]})
        out.sort(key=lambda x: x["connectedAt"])
        return out

    def _accept_loop(self):
        while not self.stopped:
            try:
                conn, addr = self.sock.accept()
            except (socket.timeout, TimeoutError):
                continue
            except OSError:
                break
            self.accept_count += 1
            self.last_connect_at = time.time()
            with self.lock:
                self.conns.add(conn)
                self.conn_info[conn] = {"ip": addr[0], "port": addr[1],
                                        "connected_at": time.time(),
                                        "protocol": "", "unit": None}
            threading.Thread(target=self._handle_client, args=(conn, addr),
                             daemon=True).start()

    def _dispatch(self, unit, pdu, peer, raw_frame, proto="", conn=None):
        fc = pdu[0] if pdu else 0
        if conn is not None:
            with self.lock:
                info = self.conn_info.get(conn)
                if info is not None:
                    info["unit"] = unit
                    if proto:
                        info["protocol"] = proto
        is_write = fc in (5, 6, 15, 16)
        stats = self._stats(unit)
        stats["bytesRecv"] += len(raw_frame)
        stats["framesRecv"] += 1
        stats["requests"] += 1
        stats["lastRecvAt"] = time.time()
        slave = self.slaves_by_unit.get(unit)
        log(["write", "frame"] if is_write else ["frame"],
            "收到请求 %s -> 端口 %d Unit %d%s [%s] %s"
            % (peer, self.port, unit,
               "「%s」" % slave.name if slave else "",
               proto or self._proto_label(), pdu_summary(pdu)),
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
               self._proto_label(), units),
            port=self.port)
        try:
            if self.protocol == "rtu":
                self._handle_rtu(conn, peer)
            elif self.protocol == "both":
                self._handle_both(conn, peer)
            else:
                self._handle_tcp(conn, peer)
        except (ConnectionError, OSError):
            pass
        finally:
            self.disconnect_count += 1
            self.last_disconnect_at = time.time()
            with self.lock:
                self.conns.discard(conn)
                self.conn_info.pop(conn, None)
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
            resp = self._dispatch(unit, pdu, peer, header + pdu, proto="TCP", conn=conn)
            if resp is None:
                continue
            frame = struct.pack(">HHHB", tid, pid, len(resp) + 1, unit) + resp
            self._send(conn, frame, unit, resp)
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
                if len(frame) < 4 or (crc16(frame[:-2]) != frame[-2:]
                                      and self._crc_check_for(unit)):
                    log("error", "收到 CRC 不对的 RTU 报文来自 %s，丢弃不回包" % peer,
                        hexs(frame), port=self.port)
                    continue
                if crc16(frame[:-2]) != frame[-2:]:
                    log("error", "收到 CRC 不对的 RTU 报文来自 %s（Unit %d 已关闭 CRC 校验，照常应答）"
                        % (peer, unit), hexs(frame), port=self.port)
                resp = self._dispatch(unit, bytes([fc]), peer, frame, proto="RTU", conn=conn)
                if resp is not None:
                    out = bytes([unit]) + resp
                    out += crc16(out)
                    self._send(conn, out, unit, resp)
                continue
            if crc16(frame[:-2]) != frame[-2:]:
                if self._crc_check_for(unit):
                    log("error", "收到 CRC 不对的 RTU 报文来自 %s，丢弃不回包" % peer,
                        hexs(frame), port=self.port)
                    continue
                slave = self.slaves_by_unit.get(unit)
                log("error", "收到 CRC 不对的 RTU 报文来自 %s（Unit %d 已关闭 CRC 校验，照常应答，应答 CRC 正常计算）"
                    % (peer, unit), hexs(frame),
                    slave_id=slave.id if slave else None, port=self.port)
            pdu = frame[1:-2]
            resp = self._dispatch(unit, pdu, peer, frame, proto="RTU", conn=conn)
            if resp is None:
                continue
            out = bytes([unit]) + resp
            out += crc16(out)
            self._send(conn, out, unit, resp)
            if not (resp[0] & 0x80):
                slave = self.slaves_by_unit.get(unit)
                log("frame", "发送响应 -> %s Unit %d FC%02d" % (peer, unit, resp[0]),
                    hexs(out), slave_id=slave.id if slave else None, port=self.port)


    def _handle_both(self, conn, peer):
        """同一端口同时接受标准 Modbus TCP 和 RTU over TCP：逐帧自动识别。
        MBAP 头（协议标识 0、长度合理）按 TCP；CRC 校验通过的按 RTU；
        都不像的字节丢弃重新对齐，不断开连接。"""
        buf = bytearray()
        conn.settimeout(0.5)
        while not self.stopped:
            parsed = self._try_parse_both(bytes(buf))
            if parsed is None:
                try:
                    chunk = conn.recv(4096)
                except (socket.timeout, TimeoutError):
                    continue
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 8192:
                    log("error", "收到无法识别的长数据来自 %s，丢弃 %d 字节" % (peer, len(buf)),
                        port=self.port)
                    buf = bytearray()
                continue
            consumed, unit, pdu, frame, proto, tid = parsed
            del buf[:consumed]
            if pdu is None:  # 垃圾字节
                continue
            resp = self._dispatch(unit, pdu, peer, frame, proto=proto, conn=conn)
            if resp is None:
                continue
            if proto == "TCP":
                out = struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp
            else:
                out = bytes([unit]) + resp
                out += crc16(out)
            self._send(conn, out, unit, resp)
            if not (resp[0] & 0x80):
                slave = self.slaves_by_unit.get(unit)
                log("frame", "发送响应 [%s] -> %s Unit %d FC%02d" % (proto, peer, unit, resp[0]),
                    hexs(out), slave_id=slave.id if slave else None, port=self.port)

    def _try_parse_both(self, buf):
        """返回 (consumed, unit, pdu, frame, proto, tid)；数据不够返回 None；
        pdu=None 表示丢弃 consumed 个垃圾字节。"""
        if len(buf) < 2:
            return None
        # RTU 优先校验：功能码已知且 CRC 对得上就是 RTU 帧
        fc = buf[1]
        rtu_len = None
        if fc in (1, 2, 3, 4, 5, 6):
            rtu_len = 8
        elif fc in (15, 16) and len(buf) >= 7:
            rtu_len = 9 + buf[6]
        if rtu_len and len(buf) >= rtu_len and crc16(buf[:rtu_len - 2]) == buf[rtu_len - 2:rtu_len]:
            frame = buf[:rtu_len]
            return rtu_len, frame[0], frame[1:-2], frame, "RTU", 0
        # 该 Unit 关闭了 CRC 校验：帧长对、功能码已知、且不像 MBAP 头时，
        # CRC 不对也按 RTU 接受（双协议端口下关校验的取舍）
        if rtu_len and len(buf) >= rtu_len and not self._crc_check_for(buf[0]):
            looks_mbap = len(buf) >= 7 and struct.unpack(">H", buf[2:4])[0] == 0 \
                and 2 <= struct.unpack(">H", buf[4:6])[0] <= 260
            if not looks_mbap:
                frame = buf[:rtu_len]
                log("error", "收到 CRC 不对的 RTU 报文（Unit %d 已关闭 CRC 校验，照常应答）"
                    % frame[0], hexs(frame), port=self.port)
                return rtu_len, frame[0], frame[1:-2], frame, "RTU", 0
        # Modbus TCP：MBAP 协议标识必须为 0，长度 2~260，PDU 功能码合理
        if len(buf) >= 7:
            tid, pid, length, unit = struct.unpack(">HHHB", buf[:7])
            if pid == 0 and 2 <= length <= 260:
                if len(buf) < 6 + length:
                    # 还没收齐；但若已构成完整 RTU 帧上面已处理，这里等更多数据
                    return None
                pdu = buf[7:6 + length]
                if pdu and (pdu[0] in (1, 2, 3, 4, 5, 6, 15, 16) or pdu[0] & 0x80):
                    return 6 + length, unit, pdu, buf[:6 + length], "TCP", tid
        # 数据还不够判断 RTU 帧长时先等（避免把半帧当垃圾）
        if rtu_len and len(buf) < rtu_len and not (
                len(buf) >= 7 and struct.unpack(">H", buf[2:4])[0] == 0):
            return None
        if fc in (15, 16) and len(buf) < 7:
            return None
        return 1, 0, None, b"", "", 0


# ------------------------------------------------------------------ manager
