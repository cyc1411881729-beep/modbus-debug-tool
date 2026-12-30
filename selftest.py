#!/usr/bin/env python3
"""Modbus 调试工具一键自检。

用法：python3 selftest.py

用隔离的临时配置和临时端口启动程序，逐项验证三层导入导出
（本设备导出含四区全部点位、导入以文件为准替换删除旧点位、
本区导入不影响其他区、校验失败不改配置）、重启保留、
广播帧不匹配丢弃不断开。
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


class Client:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.read().decode("utf-8")

    def get_json(self, path):
        return json.loads(self.get(path))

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


def watch_of(client, master_id):
    state = client.get_json("/api/state")
    master = next(m for m in state["config"]["masters"] if m["id"] == master_id)
    return master["watch"]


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
            # 1) 广播帧：Unit 不匹配
            bad_unit = struct.pack(">HHHB", tid, 0, len(resp_pdu) + 1, unit + 40) + resp_pdu
            # 2) 事务不匹配
            bad_tid = struct.pack(">HHHB", (tid + 99) & 0xFFFF, 0, len(resp_pdu) + 1, unit) + resp_pdu
            good = struct.pack(">HHHB", tid, 0, len(resp_pdu) + 1, unit) + resp_pdu
            conn.sendall(bad_unit + bad_tid + good)
    except (OSError, struct.error):
        pass
    finally:
        conn.close()
        srv.close()


def main():
    real_config = ROOT / "modbus_config.yaml"
    before = file_fingerprint(real_config)
    tmp = Path(tempfile.mkdtemp(prefix="modbus-selftest-"))
    config_path = tmp / "selftest_config.yaml"
    log_path = tmp / "selftest.log"
    web_port, slave_port, gateway_port = free_port(), free_port(), free_port()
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
        "    poll_interval_ms: 0\n"
        "    scan:\n"
        "      coil: {start: 0, count: 4}\n"
        "      discrete: {start: 0, count: 3}\n"
        "      holding: {start: 0, count: 5}\n"
        "      input: {start: 0, count: 2}\n"
        "    watch:\n"
        "      - {area: holding, address: 10, name: 保持点位甲, poll_interval_ms: 0, decimals: 1, unit: 个}\n"
        "      - {area: coil, address: 3, name: 线圈点位乙, poll_interval_ms: 0}\n"
        "      - {area: input, address: 1, name: 输入点位丙, poll_interval_ms: 0}\n"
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

        # a1 全部设备层：导出每台设备四区全部点位（扫描/数量范围+范围外）
        # 主站四区卡片数：线圈4 离散3 保持6(0~4+范围外10) 输入2；
        # 从站保持 counts 扩到范围外点位10 -> 11，其余同主站
        exported_all = client.get("/api/config.yaml")
        check("全部设备层：导出含主站和从站",
              "自检主站" in exported_all and "自检从站" in exported_all)
        check("全部设备层：导出含四区全部点位（主站+从站）",
              exported_all.count("- {area: coil") == 8
              and exported_all.count("- {area: discrete") == 6
              and exported_all.count("- {area: holding") == 17
              and exported_all.count("- {area: input") == 4,
              "coil=%d discrete=%d holding=%d input=%d" % (
                  exported_all.count("- {area: coil"),
                  exported_all.count("- {area: discrete"),
                  exported_all.count("- {area: holding"),
                  exported_all.count("- {area: input")))
        resp = client.post_json("/api/import", {"text": exported_all})
        names = [m["name"] for m in resp["config"]["masters"]]
        check("全部设备层：导入导出的整份配置", resp.get("ok") and "自检主站" in names)
        state = client.get_json("/api/state")
        master_id = state["config"]["masters"][0]["id"]
        slave_id = state["config"]["slaves"][0]["id"]

        # a2 本设备层：导出含四区全部点位，与当前区无关
        master_yaml = client.get("/api/devices/master/%s.yaml" % master_id)
        check("本设备层：主站 YAML 含四区全部点位",
              master_yaml.count("- {area: coil") == 4
              and master_yaml.count("- {area: discrete") == 3
              and master_yaml.count("- {area: holding") == 6
              and master_yaml.count("- {area: input") == 2
              and "保持点位甲" in master_yaml and "线圈点位乙" in master_yaml
              and "输入点位丙" in master_yaml,
              "coil=%d discrete=%d holding=%d input=%d" % (
                  master_yaml.count("- {area: coil"),
                  master_yaml.count("- {area: discrete"),
                  master_yaml.count("- {area: holding"),
                  master_yaml.count("- {area: input")))
        slave_yaml = client.get("/api/devices/slave/%s.yaml" % slave_id)
        # 从站导入时 counts 会扩到范围外已定义点位（holding 10 -> 数量 11）
        check("本设备层：从站 YAML 含四区全部点位",
              slave_yaml.count("- {area: coil") == 4
              and slave_yaml.count("- {area: discrete") == 3
              and slave_yaml.count("- {area: holding") == 11
              and slave_yaml.count("- {area: input") == 2
              and "自检从站点位" in slave_yaml,
              "coil=%d discrete=%d holding=%d input=%d" % (
                  slave_yaml.count("- {area: coil"),
                  slave_yaml.count("- {area: discrete"),
                  slave_yaml.count("- {area: holding"),
                  slave_yaml.count("- {area: input")))
        resp = client.post_json("/api/device-yaml",
                                {"type": "master", "yaml": master_yaml,
                                 "existing_id": master_id})
        check("本设备层：主站 YAML 导入回本设备（点位不变）",
              resp.get("ok") is True and resp.get("deleted") == 0
              and len(watch_of(client, master_id)) == 15,
              "deleted=%s summary=%s" % (resp.get("deleted"), resp.get("summary")))

        # a2b 设备导入替换：文件里只有 holding 10 + coil 3，其余旧点位全删
        resp = client.post_json("/api/device-yaml", {
            "type": "master", "existing_id": master_id,
            "yaml": "device:\n  type: master\n  name: 自检主站\n"
                    "  host: 127.0.0.1\n  port: %d\n  unit_id: 1\n"
                    "  protocol: tcp\n  watch:\n"
                    "    - {area: holding, address: 10, name: 保持点位甲, decimals: 1, unit: 个}\n"
                    "    - {area: coil, address: 3, name: 线圈点位乙}\n"
                    % slave_port})
        watch = watch_of(client, master_id)
        check("设备导入替换：旧点位删除、以导入为准",
              resp.get("deleted") == 13 and len(watch) == 2
              and not any(w["area"] == "input" for w in watch)
              and not any(w["area"] == "discrete" for w in watch),
              "deleted=%s 现有点位=%d summary=%s"
              % (resp.get("deleted"), len(watch), resp.get("summary")))

        # a3+b 本区点位层：导出本区全部点位、换区、替换导入
        holding_yaml = client.get("/api/masters/%s/points.yaml?area=holding" % master_id)
        check("本区点位层：holding 导出含本区全部点位（扫描范围+范围外）",
              holding_yaml.count("- {address:") == 6
              and "保持点位甲" in holding_yaml and "线圈点位乙" not in holding_yaml,
              "holding 点位数=%d" % holding_yaml.count("- {address:"))
        coil_yaml = client.get("/api/masters/%s/points.yaml?area=coil" % master_id)
        check("本区点位换区：coil 导出含本区全部点位",
              coil_yaml.count("- {address:") == 4
              and "线圈点位乙" in coil_yaml and "保持点位甲" not in coil_yaml)
        # 先给 holding 加一个临时点位 55，再导入不含 55 的文件验证删除
        client.post_json("/api/masters/%s/points-yaml" % master_id,
                         {"area": "holding",
                          "yaml": "area: holding\npoints:\n"
                                  "  - {address: 10, name: 保持点位甲, decimals: 1, unit: 个}\n"
                                  "  - {address: 55, name: 临时点位}\n"
                                  "  - {address: 100, name: 范围外点位}\n"})
        resp = client.post_json(
            "/api/masters/%s/points-yaml" % master_id,
            {"area": "holding",
             "yaml": "area: holding\npoints:\n"
                     "  - {address: 10, name: 保持点位甲改名, poll_interval_ms: 0, decimals: 1, unit: 个}\n"
                     "  - {address: 100, name: 范围外点位, poll_interval_ms: 0}\n"})
        watch = watch_of(client, master_id)
        holding10 = next((w for w in watch if w["area"] == "holding" and w["address"] == 10), {})
        coil3 = next((w for w in watch if w["area"] == "coil" and w["address"] == 3), {})
        check("本区点位导入替换：旧点位 55 删除、文件点位为准",
              resp.get("deleted") == 1 and holding10.get("name") == "保持点位甲改名"
              and not any(w["area"] == "holding" and w["address"] == 55 for w in watch),
              "deleted=%s summary=%s" % (resp.get("deleted"), resp.get("summary")))
        check("本区点位导入替换：其他区不动", coil3.get("name") == "线圈点位乙")
        check("新增范围外点位 holding 100",
              any(w["area"] == "holding" and w["address"] == 100 for w in watch))

        # 校验失败不改配置：重复地址的本区文件 + 重复 watch 的设备文件
        import urllib.error
        before_watch = json.dumps(watch_of(client, master_id), sort_keys=True)
        failed = 0
        for path, body in [
                ("/api/masters/%s/points-yaml" % master_id,
                 {"area": "holding",
                  "yaml": "area: holding\npoints:\n  - {address: 10}\n  - {address: 10}\n"}),
                ("/api/device-yaml",
                 {"type": "master", "existing_id": master_id,
                  "yaml": "device: {type: master, name: 自检主站, host: 127.0.0.1, "
                          "port: %d, unit_id: 1, watch: [{area: holding, address: 10}, "
                          "{area: holding, address: 10}]}\n" % slave_port})]:
            try:
                client.post_json(path, body)
            except urllib.error.HTTPError:
                failed += 1
        check("校验失败不改配置：重复点位文件被拒、现有点位不变",
              failed == 2
              and json.dumps(watch_of(client, master_id), sort_keys=True) == before_watch)

        # 从站设备导入替换：文件只有 holding 10，其余旧点位全删
        resp = client.post_json("/api/device-yaml", {
            "type": "slave", "existing_id": slave_id,
            "yaml": "device:\n  type: slave\n  name: 自检从站\n  unit_id: 1\n"
                    "  port: %d\n  protocol: tcp\n"
                    "  counts: {coil: 4, discrete: 3, holding: 5, input: 2}\n"
                    "  points:\n"
                    "    - {area: holding, address: 10, name: 自检从站点位, value: 123}\n"
                    % slave_port})
        state = client.get_json("/api/state")
        slave_points = [pt for pt in state["config"]["points"]
                        if pt["slaveId"] == slave_id]
        check("从站设备导入替换：旧点位删除、以导入为准",
              resp.get("deleted") == 19 and len(slave_points) == 1,
              "deleted=%s 现有点位=%d" % (resp.get("deleted"), len(slave_points)))

        # d 广播帧丢弃不断开
        ready = threading.Event()
        gw = threading.Thread(target=fake_gateway, args=(gateway_port, ready), daemon=True)
        gw.start()
        ready.wait(timeout=5)
        conn = {"id": master_id, "name": "自检主站", "host": "127.0.0.1",
                "port": gateway_port, "unitId": 1, "protocol": "tcp", "timeoutSec": 5}
        r1 = client.post_json("/api/master/read-points",
                              {"conn": conn, "area": "holding", "addresses": [10]})
        check("广播帧丢弃：不匹配帧后仍读到正常值",
              not r1.get("error") and r1.get("values", {}).get("10") == 4242,
              r1.get("text", "")[:80])
        r2 = client.post_json("/api/master/read-points",
                              {"conn": conn, "area": "holding", "addresses": [11]})
        check("广播帧丢弃：连接未断，第二次读取正常",
              not r2.get("error") and r2.get("values", {}).get("11") == 4242,
              r2.get("text", "")[:80])

        # c 重启保留
        stop_program(proc)
        proc, client = start_program(web_port, config_path, log_path)
        state = client.get_json("/api/state")
        master_id = state["config"]["masters"][0]["id"]
        watch = watch_of(client, master_id)
        check("重启保留：holding 100 点位重启后仍在",
              any(w["area"] == "holding" and w["address"] == 100
                  and w.get("name") == "范围外点位" for w in watch))
        check("重启保留：替换导入后的点位名仍在",
              any(w["area"] == "holding" and w["address"] == 10
                  and w.get("name") == "保持点位甲改名" for w in watch))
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
