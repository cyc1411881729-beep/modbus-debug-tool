#!/usr/bin/env python3
"""Modbus 调试工具一键自检。

用法：python3 selftest.py

用隔离的临时配置和临时端口启动程序，逐项验证：
- 默认点位为空：导出只含配置里实际存在的点位（不按扫描/数量范围生成）
- 三种导入导出与替换语义（备份/恢复、单设备（包含点位）、点位；
  文件名与 export_kind 区分，选错类型报错；导入以文件为准删旧点位）
- Unit 在点位上：旧配置设备 unit_id 迁移到点位、1!10001 写法解析、
  同一连接两个 Unit 的点位分组读通
- 设备指令间隔 ms（0=不等待）与点位采集间隔 s（最小0.1，0=只采一次）分开；旧字段迁移映射
- 从站全部删除（删到零、重启不回来）、点位清空（导入空 points）
- 添加从站默认 Modbus RTU 和 TCP 双协议
- 从站 RTU CRC 校验开关（关：CRC 不对也应答；开：丢弃不回包）
- 日志分类齐全（连接/报文/写入/异常/系统/配置都有 types 字段）
- 扫描点位落盘：扫描新增点位进配置文件、重复扫描不重复/不覆盖已设
  属性、导出含扫描点位、重启后仍在（刷新不重置）
- 从站本区点位导入/导出替换、点位模板 counts 生成（126/1000/1000/1000，
  points 覆盖配置，存储不展开）+自加模板套用
- 设备指令间隔等待、点位采集间隔持续/只采一次、自动连接启动轮询
- 运行数据统计（在线/上线时间/收发字节帧数/最近收发）
- 广播帧不匹配丢弃不断开、重启保留
绝不读写项目根目录现有的 modbus_config.yaml（运行前后校验哈希），
不连接任何真实网关（广播帧用本地模拟 TCP 服务端）。
退出码：全部通过为 0，任一失败为 1。
"""
import hashlib
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("通过" if ok else "失败") + "  " + name + (("  —— " + detail) if detail else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def file_fingerprint(path):
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


class Client:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.read().decode("utf-8")

    def get_json(self, path):
        return json.loads(self.get(path))

    def get_with_headers(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.read().decode("utf-8"), {k.lower(): v for k, v in r.headers.items()}

    def post_json(self, path, body):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))


def start_program(web_port, config_path, log_path):
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "run.py"), "--host", "127.0.0.1",
         "--web-port", str(web_port), "--config", str(config_path),
         "--log-file", str(log_path)],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = Client(web_port)
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError("程序启动后立即退出，退出码 %s" % proc.returncode)
        try:
            client.get_json("/api/state")
            return proc, client
        except Exception:
            time.sleep(0.2)
    proc.kill()
    raise RuntimeError("程序 20 秒内没有起来")


def stop_program(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def master_of(client, master_id):
    state = client.get_json("/api/state")
    return next(m for m in state["config"]["masters"] if m["id"] == master_id)


def watch_of(client, master_id):
    return master_of(client, master_id)["watch"]


def fake_gateway(port, ready):
    """本地模拟网关：先发不匹配 Unit 和不匹配事务的帧，再发正常响应。"""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    ready.set()
    conn, _ = srv.accept()
    conn.settimeout(15)
    try:
        while True:
            header = b""
            while len(header) < 7:
                chunk = conn.recv(7 - len(header))
                if not chunk:
                    return
                header += chunk
            tid, _pid, length, unit = struct.unpack(">HHHB", header)
            pdu = b""
            while len(pdu) < length - 1:
                chunk = conn.recv(length - 1 - len(pdu))
                if not chunk:
                    return
                pdu += chunk
            fc, _addr, qty = struct.unpack(">BHH", pdu[:5])
            values = [4242] * qty
            resp_pdu = struct.pack(">BB", fc, qty * 2) + b"".join(
                struct.pack(">H", v) for v in values)
            bad_unit = struct.pack(">HHHB", tid, 0, len(resp_pdu) + 1, unit + 40) + resp_pdu
            bad_tid = struct.pack(">HHHB", (tid + 99) & 0xFFFF, 0, len(resp_pdu) + 1, unit) + resp_pdu
            good = struct.pack(">HHHB", tid, 0, len(resp_pdu) + 1, unit) + resp_pdu
            conn.sendall(bad_unit + bad_tid + good)
    except (OSError, struct.error):
        pass
    finally:
        conn.close()
        srv.close()


def rtu_exchange(port, frame, wait=2.0):
    """发一帧 RTU，收响应（超时返回 b''）。"""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(wait)
        sock.sendall(frame)
        try:
            data = b""
            while len(data) < 7:
                chunk = sock.recv(64)
                if not chunk:
                    break
                data += chunk
            return data
        except (socket.timeout, TimeoutError):
            return b""


def main():
    real_config = ROOT / "modbus_config.yaml"
    before = file_fingerprint(real_config)
    tmp = Path(tempfile.mkdtemp(prefix="modbus-selftest-"))
    config_path = tmp / "selftest_config.yaml"
    log_path = tmp / "selftest.log"
    web_port, slave_port, gateway_port, rtu_port = (free_port() for _ in range(4))
    # 故意用旧版格式写初始配置：主站设备带 unit_id、点位没站号、带 scan，
    # 验证旧配置迁移（unit_id -> 点位站号）且不丢点位。
    config_path.write_text(
        "web_port: %d\n"
        "slaves:\n"
        "  - type: slave\n"
        "    name: 自检从站\n"
        "    unit_id: 1\n"
        "    port: %d\n"
        "    protocol: tcp\n"
        "    counts: {coil: 4, discrete: 3, holding: 5, input: 2}\n"
        "    points:\n"
        "      - {area: holding, address: 10, name: 自检从站点位, value: 123, writable: true, behavior: static}\n"
        "masters:\n"
        "  - type: master\n"
        "    name: 自检主站\n"
        "    host: 127.0.0.1\n"
        "    port: %d\n"
        "    unit_id: 1\n"
        "    protocol: tcp\n"
        "    timeout_sec: 3\n"
        "    poll_interval_s: 0\n"
        "    scan:\n"
        "      coil: {start: 0, count: 4}\n"
        "      discrete: {start: 0, count: 3}\n"
        "      holding: {start: 0, count: 5}\n"
        "      input: {start: 0, count: 2}\n"
        "    watch:\n"
        "      - {area: holding, address: 10, name: 保持点位甲, poll_interval_s: 0, decimals: 1, unit: 个}\n"
        "      - {area: coil, address: 3, name: 线圈点位乙, poll_interval_s: 0}\n"
        "      - {area: input, address: 1, name: 输入点位丙, poll_interval_s: 0}\n"
        "ui: {slave_id: slave-1, master_id: master-1, area: holding}\n"
        % (web_port, slave_port, slave_port), encoding="utf-8")

    proc = None
    try:
        proc, client = start_program(web_port, config_path, log_path)
        state = client.get_json("/api/state")
        master_id = state["config"]["masters"][0]["id"]
        slave_id = state["config"]["slaves"][0]["id"]
        check("程序以隔离配置启动", "自检主站" in json.dumps(state, ensure_ascii=False),
              "版本 " + state.get("version", "?"))

        master = master_of(client, master_id)
        check("旧配置迁移：设备 unit_id 移到点位、设备不再带 Unit",
              "unitId" not in master and master.get("defaultUnitId") == 1
              and len(master["watch"]) == 3
              and all(w.get("unitId") == 1 for w in master["watch"]),
              "defaultUnitId=%s watch=%s" % (master.get("defaultUnitId"),
                                             [(w.get("unitId"), w["area"], w["address"])
                                              for w in master["watch"]]))
        check("设备指令发送间隔字段 ms：默认 0（不等待）",
              master.get("cmdIntervalMs") == 0)
        app_js = client.get("/static/app.js")
        index_html = client.get("/")
        check("前端文案：备份/恢复、单设备、点位、两间隔文案、自动连接新文案",
              "只采集一次" in app_js and "不轮询的点位" not in app_js
              and "每发一条指令等待" in app_js and "运行数据" in app_js
              and "是否自动连接（开启后启动系统就自动连接设备，并且开始按配置轮询）" in app_js
              and "点位模板" in app_js and "指令发送间隔 ms（每发一条指令等待该时间才发送下一条，0=不等待）" in app_js
              and "采集间隔 s（最小 0.1，0=只采集一次" in app_js
              and "导出单设备（包含点位）" in app_js
              and "清空本区点位" in index_html
              and "⬇ 备份" in index_html and "⬆ 恢复" in index_html
              and "导出点位" in index_html and "导入点位" in index_html
              and "轮询间隔 s 秒" not in app_js
              and "name 为空直接显示地址本身" in app_js
              and "name 为空直接显示站号地址" in app_js
              and "点位 \" + addr" not in app_js)

        # 全部设备层：导出只含配置点位（主站 3 + 从站 1），不按范围生成
        exported_all = client.get("/api/config.yaml")
        check("全部设备层：导出只含配置里有的点位",
              exported_all.count("- {area: coil") == 1
              and exported_all.count("- {area: discrete") == 0
              and exported_all.count("- {area: holding") == 2
              and exported_all.count("- {area: input") == 1
              and "unit_id: 1" in exported_all,
              "coil=%d discrete=%d holding=%d input=%d" % (
                  exported_all.count("- {area: coil"),
                  exported_all.count("- {area: discrete"),
                  exported_all.count("- {area: holding"),
                  exported_all.count("- {area: input")))
        check("备份文件带 export_kind: backup 标记",
              "export_kind: backup" in exported_all)
        _t, backup_headers = client.get_with_headers("/api/config.yaml")
        check("备份导出文件名 modbus-backup-时间.yaml",
              "modbus-backup-" in backup_headers.get("content-disposition", ""),
              backup_headers.get("content-disposition", ""))
        resp = client.post_json("/api/import", {"text": exported_all})
        check("全部设备层：导入导出的整份配置（点位不增不减）",
              resp.get("ok") and len(resp["config"]["masters"][0]["watch"]) == 3
              and len(resp["config"]["points"]) == 1)
        state = client.get_json("/api/state")
        master_id = state["config"]["masters"][0]["id"]
        slave_id = state["config"]["slaves"][0]["id"]

        # 本设备层
        master_yaml = client.get("/api/devices/master/%s.yaml" % master_id)
        check("本设备层：主站 YAML 只含配置点位且带 unit_id",
              master_yaml.count("- {area: coil") == 1
              and master_yaml.count("- {area: holding") == 1
              and master_yaml.count("- {area: input") == 1
              and "unit_id: 1" in master_yaml and "保持点位甲" in master_yaml)
        _t, device_headers = client.get_with_headers(
            "/api/devices/master/%s.yaml" % master_id)
        check("单设备文件带 export_kind: device、文件名 modbus-device-设备名-时间.yaml",
              "export_kind: device" in master_yaml
              and "modbus-device-" in device_headers.get("content-disposition", ""),
              device_headers.get("content-disposition", ""))
        slave_yaml = client.get("/api/devices/slave/%s.yaml" % slave_id)
        check("本设备层：从站 YAML 只含已定义点位（counts 范围不生成）",
              slave_yaml.count("- {area: holding") == 1
              and slave_yaml.count("- {area: coil") == 0
              and "自检从站点位" in slave_yaml
              and "rtu_crc_check: true" in slave_yaml)
        resp = client.post_json("/api/device-yaml",
                                {"type": "master", "yaml": master_yaml,
                                 "existing_id": master_id})
        check("本设备层：主站 YAML 导入回本设备（点位不变）",
              resp.get("ok") is True and resp.get("deleted") == 0
              and len(watch_of(client, master_id)) == 3,
              "deleted=%s summary=%s" % (resp.get("deleted"), resp.get("summary")))

        # 设备导入替换 + 1!40011 写法 + 多 Unit 点位
        resp = client.post_json("/api/device-yaml", {
            "type": "master", "existing_id": master_id,
            "yaml": "device:\n  type: master\n  name: 自检主站\n"
                    "  host: 127.0.0.1\n  port: %d\n  protocol: tcp\n"
                    "  poll_interval_s: 0\n  watch:\n"
                    "    - {area: holding, address: \"1!40011\", name: 保持点位甲, decimals: 1, unit: 个}\n"
                    "    - {area: holding, unit_id: 2, address: 10, name: 二号站保持}\n"
                    "    - {area: coil, address: \"1!00004\", name: 线圈点位乙}\n"
                    "    - {area: discrete, address: \"1!10001\", name: 离散点位丁}\n"
                    % slave_port})
        watch = watch_of(client, master_id)
        keys = {(w["unitId"], w["area"], w["address"]) for w in watch}
        check("设备导入替换 + Unit!参考地址解析（1!40011/1!00004/1!10001）",
              resp.get("deleted") == 1 and keys == {(1, "holding", 10),
              (2, "holding", 10), (1, "coil", 3), (1, "discrete", 0)},
              "deleted=%s keys=%s" % (resp.get("deleted"), sorted(keys)))

        # 本区点位层：导出只含本区配置点位（holding 两个 Unit 共 2 个）
        holding_yaml = client.get("/api/masters/%s/points.yaml?area=holding" % master_id)
        check("本区点位层：holding 导出只含本区配置点位（双 Unit）",
              holding_yaml.count("- {unit_id:") == 2
              and "保持点位甲" in holding_yaml and "线圈点位乙" not in holding_yaml,
              "holding 点位数=%d" % holding_yaml.count("- {unit_id:"))
        _t, points_headers = client.get_with_headers(
            "/api/masters/%s/points.yaml?area=holding" % master_id)
        check("点位文件带 export_kind: points、文件名 modbus-points-设备名-区名-时间.yaml",
              "export_kind: points" in holding_yaml
              and "modbus-points-" in points_headers.get("content-disposition", "")
              and "%E4%BF%9D%E6%8C%81%E5%AF%84%E5%AD%98%E5%99%A8"
              in points_headers.get("content-disposition", ""),
              points_headers.get("content-disposition", ""))
        coil_yaml = client.get("/api/masters/%s/points.yaml?area=coil" % master_id)
        check("本区点位换区：coil 导出只含本区点位",
              coil_yaml.count("- {unit_id:") == 1 and "线圈点位乙" in coil_yaml)
        # 本区替换导入：临时点位 55 先加后删，其他区不动
        client.post_json("/api/masters/%s/points-yaml" % master_id,
                         {"area": "holding",
                          "yaml": "area: holding\npoints:\n"
                                  "  - {unit_id: 1, address: 10, name: 保持点位甲, decimals: 1, unit: 个}\n"
                                  "  - {unit_id: 2, address: 10, name: 二号站保持}\n"
                                  "  - {address: \"1!40056\", name: 临时点位}\n"})
        resp = client.post_json(
            "/api/masters/%s/points-yaml" % master_id,
            {"area": "holding",
             "yaml": "area: holding\npoints:\n"
                     "  - {unit_id: 1, address: 10, name: 保持点位甲改名, poll_interval_s: 0, decimals: 1, unit: 个}\n"
                     "  - {unit_id: 2, address: 10, name: 二号站保持, poll_interval_s: 0}\n"
                     "  - {unit_id: 1, address: 100, name: 范围外点位, poll_interval_s: 0}\n"})
        watch = watch_of(client, master_id)
        check("本区点位导入替换：旧点位 55 删除、文件点位为准",
              resp.get("deleted") == 1
              and not any(w["address"] == 55 for w in watch)
              and any(w["name"] == "保持点位甲改名" for w in watch),
              "deleted=%s summary=%s" % (resp.get("deleted"), resp.get("summary")))
        check("本区点位导入替换：其他区不动",
              any(w["area"] == "coil" and w["name"] == "线圈点位乙" for w in watch)
              and any(w["area"] == "discrete" for w in watch))

        # 校验失败不改配置
        before_watch = json.dumps(watch_of(client, master_id), sort_keys=True)
        failed = 0
        for path, body in [
                ("/api/masters/%s/points-yaml" % master_id,
                 {"area": "holding",
                  "yaml": "area: holding\npoints:\n  - {unit_id: 1, address: 10}\n"
                          "  - {address: \"1!40011\"}\n"}),
                ("/api/device-yaml",
                 {"type": "master", "existing_id": master_id,
                  "yaml": "device: {type: master, name: 自检主站, host: 127.0.0.1, "
                          "port: %d, watch: [{area: holding, unit_id: 1, address: 10}, "
                          "{area: holding, address: \"1!40011\"}]}\n" % slave_port})]:
            try:
                client.post_json(path, body)
            except urllib.error.HTTPError:
                failed += 1
        check("校验失败不改配置：重复点位（同 Unit 同地址）被拒",
              failed == 2
              and json.dumps(watch_of(client, master_id), sort_keys=True) == before_watch)

        # 第二个从站 Unit 2 同端口，验证同连接双 Unit 分组读
        resp = client.post_json("/api/device-yaml", {
            "type": "slave",
            "yaml": "device:\n  type: slave\n  name: 自检从站二\n  unit_id: 2\n"
                    "  port: %d\n  protocol: tcp\n"
                    "  points:\n"
                    "    - {area: holding, address: 10, name: 二号保持, value: 222}\n"
                    % slave_port})
        check("新增 Unit 2 从站（同端口）", resp.get("ok") is True)
        master = master_of(client, master_id)
        r = client.post_json("/api/master/read-points",
                             {"conn": master, "area": "holding",
                              "points": [{"unitId": 1, "address": 10},
                                         {"unitId": 2, "address": 10}]})
        check("同连接双 Unit 点位分组读通（1!40011=123，2!40011=222）",
              not r.get("error") and r.get("values", {}).get("1:10") == 123
              and r.get("values", {}).get("2:10") == 222,
              "values=%s text=%s" % (r.get("values"), r.get("text", "")[:60]))

        # 写入（产生写入日志）后改回
        conn1 = dict(master, unitId=1)
        w = client.post_json("/api/master/write",
                             {"conn": conn1, "area": "holding", "address": 10, "value": 124})
        client.post_json("/api/master/write",
                         {"conn": conn1, "area": "holding", "address": 10, "value": 123})
        check("主站写入 Unit 1 保持寄存器", not w.get("error"), w.get("text", "")[:60])

        # 从站 RTU CRC 开关：先关校验
        resp = client.post_json("/api/device-yaml", {
            "type": "slave",
            "yaml": "device:\n  type: slave\n  name: 自检RTU从站\n  unit_id: 5\n"
                    "  port: %d\n  protocol: rtu\n  rtu_crc_check: false\n"
                    "  points:\n"
                    "    - {area: holding, address: 0, name: RTU保持, value: 99}\n"
                    % rtu_port})
        rtu_slave_id = resp.get("slaveId")
        check("新增 RTU 从站（CRC 校验关）", resp.get("ok") is True)
        time.sleep(0.3)
        req = bytes([5, 3, 0, 0, 0, 1])
        bad = req + b"\x00\x00"
        resp_frame = rtu_exchange(rtu_port, bad)
        ok_bad = (len(resp_frame) == 7 and resp_frame[0] == 5
                  and resp_frame[3:5] == struct.pack(">H", 99)
                  and crc16(resp_frame[:-2]) == resp_frame[-2:])
        check("RTU CRC 关：CRC 不对的帧也应答且应答 CRC 正确", ok_bad,
              "resp=%s" % resp_frame.hex())
        # 打开校验后坏 CRC 不回包、好 CRC 正常
        client.post_json("/api/device-yaml", {
            "type": "slave", "existing_id": rtu_slave_id,
            "yaml": "device:\n  type: slave\n  name: 自检RTU从站\n  unit_id: 5\n"
                    "  port: %d\n  protocol: rtu\n  rtu_crc_check: true\n"
                    "  points:\n"
                    "    - {area: holding, address: 0, name: RTU保持, value: 99}\n"
                    % rtu_port})
        time.sleep(0.3)
        resp_bad = rtu_exchange(rtu_port, bad, wait=1.0)
        resp_good = rtu_exchange(rtu_port, req + crc16(req))
        check("RTU CRC 开：坏 CRC 丢弃不回包、好 CRC 正常应答",
              resp_bad == b"" and len(resp_good) == 7
              and resp_good[3:5] == struct.pack(">H", 99),
              "bad=%s good=%s" % (resp_bad.hex(), resp_good.hex()))

        # 日志分类齐全
        logs = client.get_json("/api/logs?since=0")["entries"]
        cats = set()
        for e in logs:
            cats.update(e.get("types") or [])
        check("日志分类齐全（连接/报文/写入/异常/系统/配置）",
              {"conn", "frame", "write", "error", "system", "config"} <= cats,
              "已有分类=%s 共 %d 条" % (sorted(cats), len(logs)))

        # 扫描点位落盘：holding Unit 1 地址 8 起 3 点（从站 counts 范围内），
        # 其中 10 已有（保持点位甲改名，decimals=1、unit=个），应新增 2、已有 1
        master = master_of(client, master_id)
        scan_conn = dict(master, unitId=1)
        r = client.post_json("/api/master/scan",
                             {"conn": scan_conn, "area": "holding", "start": 8,
                              "count": 3, "masterId": master_id})
        watch = watch_of(client, master_id)
        scan_keys = {(w["unitId"], w["area"], w["address"]) for w in watch}
        kept = next((w for w in watch if w["unitId"] == 1
                     and w["area"] == "holding" and w["address"] == 10), {})
        check("扫描落盘：新增 2 点进配置、已有 1 点保留名称/小数/单位",
              not r.get("error") and r.get("addedPoints") == 2
              and r.get("existingPoints") == 1
              and {(1, "holding", a) for a in (8, 9, 10)} <= scan_keys
              and kept.get("name") == "保持点位甲改名"
              and kept.get("decimals") == 1 and kept.get("unit") == "个",
              "added=%s existing=%s values=%s" % (
                  r.get("addedPoints"), r.get("existingPoints"), r.get("values")))
        check("扫描落盘：配置文件已写入扫描点位与扫描范围",
              "address: 8" in config_path.read_text(encoding="utf-8")
              and master_of(client, master_id)["scan"]["holding"]
              == {"start": 8, "count": 3})
        r = client.post_json("/api/master/scan",
                             {"conn": scan_conn, "area": "holding", "start": 8,
                              "count": 3, "masterId": master_id})
        check("重复扫描不重复添加、不覆盖已设属性",
              r.get("addedPoints") == 0 and r.get("existingPoints") == 3
              and len([w for w in watch_of(client, master_id)
                       if w["area"] == "holding" and w["unitId"] == 1
                       and 8 <= w["address"] <= 10]) == 3
              and next(w for w in watch_of(client, master_id)
                       if w["address"] == 10 and w["unitId"] == 1)["name"]
              == "保持点位甲改名",
              "added=%s existing=%s" % (r.get("addedPoints"),
                                         r.get("existingPoints")))
        holding_yaml = client.get("/api/masters/%s/points.yaml?area=holding"
                                  % master_id)
        check("导出含扫描点位（本区 YAML 有地址 8/9）",
              "address: 8" in holding_yaml and "address: 9" in holding_yaml)

        # 从站本区点位导出/导入替换（与主站对称）
        slave_holding_yaml = client.get(
            "/api/slaves/%s/points.yaml?area=holding" % slave_id)
        check("从站本区导出：只含本区已定义点位",
              "自检从站点位" in slave_holding_yaml
              and slave_holding_yaml.count("- {area: holding") == 1,
              slave_holding_yaml[:80].replace("\n", " "))
        resp = client.post_json(
            "/api/slaves/%s/points-yaml" % slave_id,
            {"area": "coil",
             "yaml": "area: coil\npoints:\n"
                     "  - {address: 0, name: 临时线圈, value: 1, writable: true, behavior: static}\n"
                     "  - {address: 1, name: 临时线圈二, value: 0, behavior: {kind: toggle, interval_sec: 2, step: 1, min: 0, max: 1}}\n"})
        resp2 = client.post_json(
            "/api/slaves/%s/points-yaml" % slave_id,
            {"area": "coil",
             "yaml": "area: coil\npoints:\n"
                     "  - {address: 0, name: 线圈甲, value: 1, writable: false, behavior: static}\n"})
        state = client.get_json("/api/state")
        slave_points = [pt for pt in state["config"]["points"]
                        if pt["slaveId"] == slave_id]
        check("从站本区导入替换：旧点位删除、其他区不动",
              resp.get("imported") == 2 and resp2.get("deleted") == 1
              and [pt["name"] for pt in slave_points if pt["area"] == "coil"] == ["线圈甲"]
              and any(pt["name"] == "自检从站点位" for pt in slave_points),
              "deleted=%s points=%s" % (resp2.get("deleted"),
                                        [(pt["area"], pt["name"]) for pt in slave_points]))
        before_points = json.dumps(state["config"]["points"], sort_keys=True)
        try:
            client.post_json("/api/slaves/%s/points-yaml" % slave_id,
                             {"area": "coil",
                              "yaml": "area: coil\npoints:\n  - {address: 0}\n  - {address: 0}\n"})
            slave_import_failed = False
        except urllib.error.HTTPError:
            slave_import_failed = True
        check("从站导入校验失败不改配置",
              slave_import_failed and json.dumps(
                  client.get_json("/api/state")["config"]["points"],
                  sort_keys=True) == before_points)

        # 点位模板：默认模板在列表里且为默认，套用生成四区示例点位
        templates = client.get_json("/api/slave-templates")["templates"]
        check("模板列表：默认从站模板存在且为默认",
              any(t["default"] and t["file"] == "默认从站模板.yaml" for t in templates),
              "templates=%s" % templates)
        resp = client.post_json("/api/slaves/from-template", {
            "slave": {"name": "模板从站", "unitId": 7, "port": slave_port,
                      "protocol": "tcp",  # 同端口已有 tcp 从站，避免协议切换断开主站 "rtuCrcCheck": True, "autoStart": True,
                      "coilCount": 0, "discreteCount": 0,
                      "holdingCount": 0, "inputCount": 0},
            "template": "默认从站模板.yaml"})
        state = client.get_json("/api/state")
        tpl_slave = next(x for x in state["config"]["slaves"]
                         if x["id"] == resp.get("slaveId"))
        tpl_points = [pt for pt in state["config"]["points"]
                      if pt["slaveId"] == resp.get("slaveId")]
        tpl_counts = {"coil": tpl_slave["coilCount"],
                      "discrete": tpl_slave["discreteCount"],
                      "holding": tpl_slave["holdingCount"],
                      "input": tpl_slave["inputCount"]}
        tpl_kinds = {pt["behavior"]["kind"] for pt in tpl_points}
        check("模板 counts 生成：线圈126/其余各1000，points 覆盖配置（只存12条覆盖）",
              resp.get("ok") is True and tpl_counts == {
                  "coil": 126, "discrete": 1000, "holding": 1000, "input": 1000}
              and resp.get("pointCounts") == tpl_counts
              and len(tpl_points) == 12
              and tpl_kinds == {"static", "toggle", "increment",
                                "decrement", "random", "sine"}
              and any(pt["area"] == "holding" and pt["address"] == 0
                      and pt.get("decimals") == 1 and pt.get("unit") == "℃"
                      and pt["name"] == "温度设定值" for pt in tpl_points),
              "counts=%s overrides=%d kinds=%s" % (
                  tpl_counts, len(tpl_points), sorted(tpl_kinds)))
        # 导出单设备（含 counts+覆盖）导入新设备，计数不变
        tpl_yaml = client.get("/api/devices/slave/%s.yaml" % resp.get("slaveId"))
        check("模板从站导出含 counts 与覆盖点位（不展开3126条）",
              "counts: {coil: 126, discrete: 1000, holding: 1000, input: 1000}"
              in tpl_yaml and tpl_yaml.count("area: ") == 12)
        resp2 = client.post_json("/api/device-yaml", {
            "type": "slave",
            "yaml": tpl_yaml.replace("name: 模板从站", "name: 模板从站副本")
                            .replace("unit_id: 7", "unit_id: 17")})
        state = client.get_json("/api/state")
        copy_slave = next((x for x in state["config"]["slaves"]
                           if x["id"] == resp2.get("slaveId")), {})
        check("模板从站导出导入往返：四区计数不变",
              resp2.get("ok") is True
              and (copy_slave.get("coilCount"), copy_slave.get("discreteCount"),
                   copy_slave.get("holdingCount"), copy_slave.get("inputCount"))
              == (126, 1000, 1000, 1000),
              "copy=%s" % copy_slave)
        # 点位文件 count 往返：导出 holding（count 1000+5条覆盖）导入回本区
        tpl_points_yaml = client.get(
            "/api/slaves/%s/points.yaml?area=holding" % resp.get("slaveId"))
        resp3 = client.post_json(
            "/api/slaves/%s/points-yaml" % resp.get("slaveId"),
            {"area": "holding", "yaml": tpl_points_yaml})
        state = client.get_json("/api/state")
        tpl_slave = next(x for x in state["config"]["slaves"]
                         if x["id"] == resp.get("slaveId"))
        check("点位文件 count 往返：holding 仍 1000",
              "count: 1000" in tpl_points_yaml
              and tpl_slave["holdingCount"] == 1000
              and resp3.get("areaCounts", {}).get("holding") == 1000)
        # 自加模板：往 templates/ 放一个文件，刷新列表能选到并套用
        custom_tpl = ROOT / "templates" / "自检模板.yaml"
        try:
            custom_tpl.write_text(
                "points:\n  - {area: holding, address: 5, name: 自加模板点位, "
                "value: 66, writable: true, behavior: static}\n",
                encoding="utf-8")
            templates = client.get_json("/api/slave-templates")["templates"]
            resp = client.post_json("/api/slaves/from-template", {
                "slave": {"name": "自加模板从站", "unitId": 8, "port": slave_port,
                          "protocol": "tcp", "rtuCrcCheck": True,
                          "autoStart": False,
                          "coilCount": 0, "discreteCount": 0,
                          "holdingCount": 0, "inputCount": 0},
                "template": "自检模板.yaml"})
            state = client.get_json("/api/state")
            custom_points = [pt for pt in state["config"]["points"]
                             if pt["slaveId"] == resp.get("slaveId")]
            custom_stats = state.get("slaveStats", {}).get(resp.get("slaveId"), {})
            check("自加模板可选可套用；autoStart 关的从站不监听",
                  any(t["file"] == "自检模板.yaml" for t in templates)
                  and len(custom_points) == 1
                  and custom_points[0]["name"] == "自加模板点位"
                  and custom_stats.get("listening") is False,
                  "points=%s stats=%s" % (custom_points, custom_stats))
        finally:
            custom_tpl.unlink(missing_ok=True)

        # 指令发送间隔 ms：两段指令之间等待 intervalMs=400（地址 10 与 50 分段）
        master = master_of(client, master_id)
        t0 = time.monotonic()
        r = client.post_json("/api/master/read-points",
                             {"conn": master, "area": "holding",
                              "points": [{"unitId": 1, "address": 10},
                                         {"unitId": 1, "address": 50}],
                              "poll": True, "intervalMs": 400})
        elapsed = time.monotonic() - t0
        check("指令发送间隔等待：两条指令间隔>=设定值（400ms）",
              elapsed >= 0.38 and len(r.get("segments", [])) == 2,
              "elapsed=%.2fs segments=%s" % (elapsed, r.get("segments")))

        # 运行数据：主站在线/上线时间/收发量，从站收发量
        state = client.get_json("/api/state")
        mstats = state.get("masterConns", {}).get(master_id, {})
        sstats = state.get("slaveStats", {}).get(slave_id, {})
        check("运行数据（主站）：在线、上线时间、收发字节/帧>0、最近收发",
              mstats.get("online") is True and mstats.get("connectedAt")
              and mstats.get("bytesSent", 0) > 0
              and mstats.get("bytesRecv", 0) > 0
              and mstats.get("framesSent", 0) > 0
              and mstats.get("lastRecvAt") and mstats.get("lastSentAt"),
              "master=%s" % {k: mstats.get(k) for k in (
                  "online", "bytesSent", "bytesRecv", "framesSent", "framesRecv")})
        check("运行数据（从站）：在线、收发字节/帧>0、最近收到",
              sstats.get("online") is True
              and sstats.get("bytesRecv", 0) > 0
              and sstats.get("bytesSent", 0) > 0
              and sstats.get("lastRecvAt"),
              "slave=%s" % {k: sstats.get(k) for k in (
                  "online", "bytesSent", "bytesRecv", "connections")})

        # 广播帧丢弃不断开
        ready = threading.Event()
        gw = threading.Thread(target=fake_gateway, args=(gateway_port, ready), daemon=True)
        gw.start()
        ready.wait(timeout=5)
        conn = {"id": master_id, "name": "自检主站", "host": "127.0.0.1",
                "port": gateway_port, "unitId": 1, "protocol": "tcp", "timeoutSec": 5}
        r1 = client.post_json("/api/master/read-points",
                              {"conn": conn, "area": "holding",
                               "points": [{"unitId": 1, "address": 10}]})
        check("广播帧丢弃：不匹配帧后仍读到正常值",
              not r1.get("error") and r1.get("values", {}).get("1:10") == 4242,
              r1.get("text", "")[:80])
        r2 = client.post_json("/api/master/read-points",
                              {"conn": conn, "area": "holding",
                               "points": [{"unitId": 1, "address": 11}]})
        check("广播帧丢弃：连接未断，第二次读取正常",
              not r2.get("error") and r2.get("values", {}).get("1:11") == 4242,
              r2.get("text", "")[:80])

        # 重启保留
        stop_program(proc)
        proc, client = start_program(web_port, config_path, log_path)
        state = client.get_json("/api/state")
        master_id = state["config"]["masters"][0]["id"]
        watch = watch_of(client, master_id)
        check("重启保留：双 Unit 点位与改名仍在",
              any(w["unitId"] == 2 and w["area"] == "holding" and w["address"] == 10
                  for w in watch)
              and any(w["name"] == "保持点位甲改名" for w in watch)
              and any(w["address"] == 100 for w in watch))
        rtu_slave = next((x for x in state["config"]["slaves"]
                          if x["name"] == "自检RTU从站"), {})
        check("重启保留：RTU CRC 校验开关仍为开",
              rtu_slave.get("rtuCrcCheck") is True)
        check("重启保留：扫描点位与扫描范围仍在（刷新不重置）",
              {(1, "holding", a) for a in (8, 9)}
              <= {(w["unitId"], w["area"], w["address"]) for w in watch}
              and master_of(client, master_id)["scan"]["holding"]
              == {"start": 8, "count": 3})
        # 自动连接：开启后不用点开始轮询，后端自动连接并采集（采集间隔 0 只采一次）
        state = client.get_json("/api/state")
        cfg = state["config"]
        cfg["masters"][0]["autoConnect"] = True
        cfg["masters"][0]["cmdIntervalMs"] = 0
        client.post_json("/api/config", {"config": cfg, "quiet": True})
        auto_ok = False
        for _ in range(25):
            time.sleep(0.2)
            state = client.get_json("/api/state")
            mstats = state.get("masterConns", {}).get(master_id, {})
            mvalues = state.get("masterValues", {})
            if mstats.get("online") and any(
                    k.endswith(":holding:1:10") and v.get("value") == 123
                    for k, v in mvalues.items()):
                auto_ok = True
                break
        check("自动连接：开启后自动连接并轮询读到值（无需网页操作）",
              auto_ok and master_of(client, master_id).get("autoConnect") is True,
              "online=%s values=%s" % (mstats.get("online"), mvalues))
        exported = client.get("/api/devices/master/%s.yaml" % master_id)
        check("自动连接字段进 YAML 导出（auto_connect: true）",
              "auto_connect: true" in exported)
        # 旧字段迁移映射：设备 poll_interval_s 1->指令间隔1000ms；
        # 点位 poll_interval_s 0.5->采集0.5s；点位 poll_interval_ms 100->采集0.1s
        client.post_json("/api/device-yaml",
                         {"type": "master", "existing_id": master_id,
                          "yaml": "device:\n  type: master\n  name: 迁移测试\n"
                                  "  host: 127.0.0.1\n  port: %d\n  protocol: tcp\n"
                                  "  poll_interval_s: 1\n  watch:\n"
                                  "    - {area: holding, unit_id: 1, address: 10, "
                                  "name: 迁移点位, poll_interval_s: 0.5}\n"
                                  "    - {area: coil, unit_id: 1, address: 1, "
                                  "name: 毫秒点位, poll_interval_ms: 100}\n" % slave_port})
        mm = master_of(client, master_id)
        check("旧字段迁移：设备秒->指令ms、点位秒保持采集s、点位ms->采集s",
              mm.get("cmdIntervalMs") == 1000 and
              any(w["area"] == "holding" and w.get("collectIntervalSec") == 0.5
                  for w in mm["watch"]) and
              any(w["area"] == "coil" and w.get("collectIntervalSec") == 0.1
                  for w in mm["watch"]),
              "device=%s watch=%s" % (mm.get("cmdIntervalMs"),
                  [(w["area"], w.get("collectIntervalSec")) for w in mm["watch"]]))
        exported2 = client.get("/api/devices/master/%s.yaml" % master_id)
        check("导出只写新字段 command_interval_ms/collect_interval_s",
              "command_interval_ms: 1000" in exported2
              and "collect_interval_s: 0.5" in exported2
              and "poll_interval" not in exported2)
        # 采集间隔小于 0.1 的正数报错不保存
        try:
            client.post_json("/api/masters/%s/points-yaml" % master_id,
                             {"area": "holding",
                              "yaml": "area: holding\npoints:\n"
                                      "  - {unit_id: 1, address: 10, "
                                      "collect_interval_s: 0.05}\n"})
            collect_err = ""
        except urllib.error.HTTPError as e:
            collect_err = e.read().decode("utf-8", "ignore")
        check("采集间隔 0.05s 报错（最小 0.1）", "最小 0.1" in collect_err,
              collect_err[:120])
        # 采集间隔 0.1s 持续采集：自动连接后约每 0.1s 一次
        state = client.get_json("/api/state")
        cfg = state["config"]
        cfg["masters"][0]["autoConnect"] = True
        cfg["masters"][0]["cmdIntervalMs"] = 0
        cfg["masters"][0]["watch"] = [
            w for w in cfg["masters"][0]["watch"] if w["area"] == "holding"]
        cfg["masters"][0]["watch"][0]["collectIntervalSec"] = 0.1
        client.post_json("/api/config", {"config": cfg, "quiet": True})
        time.sleep(0.3)
        req0 = client.get_json("/api/state").get(
            "masterConns", {}).get(master_id, {}).get("requests", 0)
        time.sleep(0.65)
        req1 = client.get_json("/api/state").get(
            "masterConns", {}).get(master_id, {}).get("requests", 0)
        check("采集间隔 0.1s 持续采集（0.65s 内多次请求）",
              req1 - req0 >= 3, "requests %s->%s" % (req0, req1))
        # 关掉自动连接，避免后续检查被持续采集干扰
        state = client.get_json("/api/state")
        cfg = state["config"]
        cfg["masters"][0]["autoConnect"] = False
        client.post_json("/api/config", {"config": cfg, "quiet": True})

        # 三种文件选错类型明确报错、配置不变
        backup_text = client.get("/api/config.yaml")
        points_text = client.get("/api/masters/%s/points.yaml?area=holding"
                                 % master_id)
        device_text = client.get("/api/devices/master/%s.yaml" % master_id)
        before_cfg = json.dumps(client.get_json("/api/state")["config"],
                                sort_keys=True)
        wrong = 0
        for path, body in [
                ("/api/masters/%s/points-yaml" % master_id,
                 {"area": "holding", "yaml": backup_text}),
                ("/api/masters/%s/points-yaml" % master_id,
                 {"area": "holding", "yaml": device_text}),
                ("/api/import", {"text": points_text}),
                ("/api/import", {"text": device_text}),
                ("/api/device-yaml",
                 {"type": "master", "existing_id": master_id,
                  "yaml": backup_text}),
                ("/api/device-yaml",
                 {"type": "master", "existing_id": master_id,
                  "yaml": points_text})]:
            try:
                client.post_json(path, body)
            except urllib.error.HTTPError as e:
                if "选错文件类型" in e.read().decode("utf-8", "ignore"):
                    wrong += 1
        check("选错文件类型报错（备份/单设备/点位互导 6 种）且配置不变",
              wrong == 6 and json.dumps(
                  client.get_json("/api/state")["config"],
                  sort_keys=True) == before_cfg,
              "wrong=%d" % wrong)

        # 单设备导入为新设备（不存在时新建），再删掉
        resp = client.post_json("/api/device-yaml", {
            "type": "master",
            "yaml": device_text.replace("name: 迁移测试", "name: 新导入主站")})
        state = client.get_json("/api/state")
        check("导入单设备：设备不存在时新建（含点位）",
              resp.get("ok") is True
              and any(m["name"] == "新导入主站" and len(m["watch"]) >= 1
                      for m in state["config"]["masters"]))
        cfg = state["config"]
        cfg["masters"] = [m for m in cfg["masters"]
                          if m["name"] != "新导入主站"]
        client.post_json("/api/config", {"config": cfg, "quiet": True})

        # 从站点位导入空 points 清空本区、其他区不动
        state = client.get_json("/api/state")
        first_slave = state["config"]["slaves"][0]
        client.post_json("/api/slaves/%s/points-yaml" % first_slave["id"],
                         {"area": "coil",
                          "yaml": "area: coil\npoints:\n"
                                  "  - {address: 0, name: 待清空线圈, value: 1}\n"})
        resp = client.post_json("/api/slaves/%s/points-yaml" % first_slave["id"],
                                {"area": "coil",
                                 "yaml": "export_kind: points\narea: coil\npoints: []\n"})
        state = client.get_json("/api/state")
        own = [pt for pt in state["config"]["points"]
               if pt["slaveId"] == first_slave["id"]]
        check("从站导入空 points 清空本区点位、其他区不动",
              resp.get("imported") == 0
              and not any(pt["area"] == "coil" for pt in own)
              and any(pt["area"] == "holding" for pt in own),
              "own=%s" % [(pt["area"], pt["name"]) for pt in own])

        # 添加从站默认双协议：YAML 模板与不写 protocol 的导入
        tpl = client.get_json("/api/device-template?type=slave")["yaml"]
        check("添加从站 YAML 模板默认 protocol: both（RTU+TCP 双协议）",
              "protocol: both" in tpl)
        resp = client.post_json("/api/device-yaml", {
            "type": "slave",
            "yaml": "device:\n  type: slave\n  name: 默认协议从站\n"
                    "  unit_id: 9\n  port: %d\n  points: []\n" % slave_port})
        state = client.get_json("/api/state")
        check("导入单设备从站没写 protocol 时默认双协议",
              any(x["name"] == "默认协议从站" and x["protocol"] == "both"
                  for x in state["config"]["slaves"]))

        # 从站全部删除：删到零、落盘、重启不回来、之后能再添加
        cfg = state["config"]
        cfg["slaves"] = []
        cfg["points"] = []
        resp = client.post_json("/api/config", {"config": cfg, "quiet": True})
        state = client.get_json("/api/state")
        check("从站全部删除：零从站保存成功",
              resp.get("ok") is True and state["config"]["slaves"] == []
              and state["config"]["points"] == [])
        stop_program(proc)
        proc, client = start_program(web_port, config_path, log_path)
        state = client.get_json("/api/state")
        check("从站全部删除：重启后仍为零（不回来）",
              state["config"]["slaves"] == []
              and state["config"]["points"] == [])
        resp = client.post_json("/api/slaves/from-template", {
            "slave": {"name": "删后新从站", "unitId": 1, "port": slave_port,
                      "protocol": "both", "rtuCrcCheck": True,
                      "autoStart": True, "coilCount": 0, "discreteCount": 0,
                      "holdingCount": 0, "inputCount": 0},
            "template": ""})
        state = client.get_json("/api/state")
        check("从站全部删除后能再添加（双协议、空点位）",
              resp.get("ok") is True
              and len(state["config"]["slaves"]) == 1
              and state["config"]["slaves"][0]["protocol"] == "both"
              and state["config"]["points"] == [])
    except Exception as e:
        check("自检执行", False, "%s: %s" % (type(e).__name__, e))
    finally:
        if proc is not None and proc.poll() is None:
            stop_program(proc)

    after = file_fingerprint(real_config)
    check("现有配置未改动：根目录 modbus_config.yaml 哈希不变",
          before == after,
          "运行前 %s，运行后 %s" % ("不存在" if before is None else before[:12],
                                  "不存在" if after is None else after[:12]))

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print("\n汇总：%d/%d 通过" % (passed, len(RESULTS)))
    for name, ok, detail in RESULTS:
        if not ok:
            print("  失败项：%s —— %s" % (name, detail))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
