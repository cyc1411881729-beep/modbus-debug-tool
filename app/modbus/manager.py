"""管理器：配置加载/保存、从站生命周期、模拟行为循环、状态汇总。"""
import json
import os
import re
import socket
import threading
import time

from .. import PROGRAM_VERSION
from ..config.convert import config_from_document, config_to_yaml
from ..config.model import sanitize_config
from ..config.yamlio import yaml_load
from ..constants import AREA_LABEL, AREAS, BIT_AREAS, LOCAL_HOSTS
from ..default_config import EMBEDDED_CONFIG
from .. import logs as logs_module
from ..logs import log
from .server import PortServer
from .slave import Slave


def _slave_templates():
    from ..config.templates import list_slave_templates
    try:
        return list_slave_templates()
    except OSError:
        return []


class Manager:
    def __init__(self, host, config_path):
        self.host = host
        self.config_path = config_path
        self.lock = threading.RLock()
        self.config = None
        self.config_rev = 0  # 配置修订号：前端用它拒绝 SSE 旧状态覆盖新配置
        self.slaves = {}
        self.port_servers = {}
        self.port_errors = {}
        self.running = True
        self.paused_slaves = set()  # 单独暂停模拟的从站 id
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
                if s.get("autoStart") is False:
                    continue  # 不自动启动监听的从站不占端口
                prev = wanted.get(s["port"])
                # 同端口混 tcp/rtu 或任一 both -> 端口双协议自动识别
                wanted[s["port"]] = s["protocol"] if prev in (None, s["protocol"]) else "both"
                if s["protocol"] == "both":
                    wanted[s["port"]] = "both"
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
                        # 修改/读取时间随从站保留（配置保存不重置），新点位以创建时间计
                        for area in AREAS:
                            n = min(len(old.modified[area]), len(slave.modified[area]))
                            slave.modified[area][:n] = old.modified[area][:n]
                            slave.last_read[area][:n] = old.last_read[area][:n]
                        for (area, addr), p in slave.points.items():
                            old_p = old.points.get((area, addr))
                            if old_p is None or old_p.get("value") != p.get("value"):
                                slave.mark_modified(area, addr)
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
                if slave.cfg.get("autoStart") is False:
                    continue  # 关了自动启动监听：同端口也不应答
                by_port.setdefault(slave.port, {})[slave.unit_id] = slave
            for port, srv in self.port_servers.items():
                srv.slaves_by_unit = by_port.get(port, {})
            for port, srv in list(self.port_servers.items()):
                if not getattr(srv, "_started", False):
                    srv.start()
            self.slaves = new_slaves
            self.config = cfg
            self.config_rev += 1
            # 主站长连接：关掉已删除/参数已变的连接，其余保持不断开
            from .master import sync_auto_poll, sync_pool
            sync_pool(cfg["masters"])
            # 自动连接：开了 autoConnect 的主站启动/保存后自动连接并轮询
            sync_auto_poll(cfg["masters"])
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
            times = {}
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
                            modified = slave.modified[area][addr]
                            last_read = slave.last_read[area][addr]
                            if modified is not None or last_read is not None:
                                times["%s:%s:%d" % (slave.id, area, addr)] = {
                                    "modified": modified, "read": last_read}
            from .master import (auto_poll_status, connection_status,
                                 point_times_snapshot, point_values_snapshot)
            slave_conns = {}
            slave_stats = {}
            for slave in self.slaves.values():
                srv = self.port_servers.get(slave.port)
                slave_conns[slave.id] = srv.connections_snapshot() if srv else []
                if slave.cfg.get("autoStart") is False:
                    base = srv.stats_snapshot(slave.unit_id) if srv else {}
                    slave_stats[slave.id] = dict(
                        base, listening=False, online=False, connections=0,
                        connectedAt=None, onlineSec=0)
                else:
                    slave_stats[slave.id] = (srv.stats_snapshot(slave.unit_id)
                                             if srv else {"listening": False,
                                                          "online": False})
            return {
                "version": PROGRAM_VERSION,
                "webPort": self.web_port,
                "webEngine": self.web_engine,
                "running": self.running,
                "pausedSlaves": sorted(self.paused_slaves),
                "config": self.config,
                "configRev": self.config_rev,
                "values": values,
                "times": times,
                "masterTimes": point_times_snapshot(),
                "masterValues": point_values_snapshot(),
                "masterAuto": auto_poll_status(),
                "masterConns": connection_status(),
                "slaveConns": slave_conns,
                "slaveStats": slave_stats,
                "configFile": self.config_path,
                "logFile": logs_module.LOGGER.path if logs_module.LOGGER else "",
                "portErrors": {str(k): v for k, v in self.port_errors.items()},
                "slaveTemplates": _slave_templates(),
            }

    def test_slave_port(self, port, existing_id=None):
        """添加/编辑从站时测试监听端口：可用 / 已被本程序从站占用 /
        被其他程序占用 / 无权限。只试绑定后立即释放，不真正监听。"""
        try:
            port = int(port)
        except (TypeError, ValueError):
            raise ValueError("端口要填整数")
        if not (1 <= port <= 65535):
            raise ValueError("端口要在 1~65535")
        with self.lock:
            srv = self.port_servers.get(port)
            occupants = [s for s in self.config["slaves"] if s["port"] == port] if self.config else []
        if srv is not None:
            names = "、".join("「%s」Unit %d" % (s["name"], s["unitId"]) for s in occupants) or "已有从站"
            mine = existing_id and any(s["id"] == existing_id for s in occupants)
            return {"ok": True, "available": False, "port": port,
                    "text": ("端口 %d 已在本程序监听（%s）%s。同端口可再加不同 Unit ID 的从站，"
                             "协议不同会自动双协议识别。"
                             % (port, names, "，就是当前编辑的设备" if mine else ""))}
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((self.host, port))
        except PermissionError:
            return {"ok": False, "available": False, "port": port,
                    "text": "端口 %d 无权限监听（特权端口）：换 1502 等高端口，或用 sudo 运行程序。" % port}
        except OSError as e:
            return {"ok": False, "available": False, "port": port,
                    "text": "端口 %d 已被其他程序占用，无法监听：%s。换个端口，或关掉占用它的程序。" % (port, e)}
        finally:
            probe.close()
        return {"ok": True, "available": True, "port": port,
                "text": "端口 %d 可用：当前没人监听，添加从站后会开始监听。" % port}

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
            slave.mark_modified(area, addr)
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
                    now_ts = time.time()
                    for area in AREAS:
                        for addr, v in enumerate(slave.store[area]):
                            if v:
                                slave.mark_modified(area, addr, now_ts)
                        slave.store[area] = [0] * len(slave.store[area])
                    for (area, addr), p in slave.points.items():
                        if slave.store[area][addr] != int(p.get("value", 0)):
                            slave.mark_modified(area, addr, now_ts)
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
                    if slave.id not in self.paused_slaves \
                            and slave.cfg.get("autoStart") is not False:
                        slave.tick(now)
            time.sleep(0.1)

    def local_slave_for(self, conn):
        """The simulated slave a master connection points at, if local."""
        if conn["host"].lower() not in LOCAL_HOSTS:
            return None
        unit = conn.get("unitId", conn.get("defaultUnitId", 1))
        for slave in self.slaves.values():
            if slave.port == conn["port"] and slave.unit_id == unit:
                return slave
        return None
