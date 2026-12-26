"""从站监听服务：一个端口一个 PortServer，TCP / RTU over TCP。"""
import socket
import struct
import threading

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
