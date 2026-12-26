"""协议编解码：CRC、PDU 处理、报文摘要。"""
import struct
import time

from ..constants import AREA_LABEL, FC_AREA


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
            now = time.time()
            for i in range(qty):
                slave.mark_read(area, addr + i, now)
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
            now = time.time()
            for i in range(qty):
                slave.mark_read(area, addr + i, now)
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
            slave.mark_modified("coil", addr)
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
            slave.mark_modified("holding", addr)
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
            now = time.time()
            for i in range(qty):
                store["coil"][addr + i] = (pdu[6 + i // 8] >> (i % 8)) & 1
                slave.mark_modified("coil", addr + i, now)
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
            now = time.time()
            for i in range(qty):
                store["holding"][addr + i] = struct.unpack(
                    ">H", pdu[6 + i * 2:8 + i * 2])[0]
                slave.mark_modified("holding", addr + i, now)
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
