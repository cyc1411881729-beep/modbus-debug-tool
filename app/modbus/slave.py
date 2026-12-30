"""从站数据模型与点位模拟行为。"""
import math
import random
import threading
import time

from ..constants import AREAS, COUNT_KEY, MASTER_WRITABLE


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
        self.rtu_crc_check = cfg.get("rtuCrcCheck", True) is not False
        self.lock = threading.Lock()
        self.store = {}
        for area in AREAS:
            self.store[area] = [0] * int(cfg.get(COUNT_KEY[area], 0))
        self.points = {}
        self.behaviors = []
        # 每点位最后修改/被读取时间（epoch 秒，None=还没有）；重启重置，不持久化
        self.modified = {area: [None] * len(self.store[area]) for area in AREAS}
        self.last_read = {area: [None] * len(self.store[area]) for area in AREAS}
        for p in points:
            area = p["area"]
            addr = int(p["address"])
            if area not in self.store or not (0 <= addr < len(self.store[area])):
                continue
            self.points[(area, addr)] = p
            self.store[area][addr] = int(p.get("value", 0))
            self.modified[area][addr] = time.time()
            if p.get("behavior", {}).get("kind", "static") != "static":
                interval = float(p["behavior"].get("intervalSec", 5))
                self.behaviors.append([p, time.monotonic() + interval])

    def mark_modified(self, area, addr, ts=None):
        # 调用方需持有 self.lock
        if 0 <= addr < len(self.modified[area]):
            self.modified[area][addr] = time.time() if ts is None else ts

    def mark_read(self, area, addr, ts=None):
        if 0 <= addr < len(self.last_read[area]):
            self.last_read[area][addr] = time.time() if ts is None else ts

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
                    new_v = int(round(
                        mid + amp * math.sin(2 * math.pi * time.time() / interval)))
                    if new_v != self.store[area][addr]:
                        self.store[area][addr] = new_v
                        self.mark_modified(area, addr)
                    continue
                if now < due:
                    continue
                item[1] = now + interval
                cur = self.store[area][addr]
                lo, hi = int(b.get("min", 0)), int(b.get("max", 100))
                step = int(b.get("step", 1))
                if kind == "increment":
                    v = cur + step
                    new_v = lo if v > hi else v
                elif kind == "decrement":
                    v = cur - step
                    new_v = hi if v < lo else v
                elif kind == "random":
                    new_v = random.randint(lo, max(lo, hi))
                elif kind == "toggle":
                    new_v = 0 if cur else 1
                else:
                    continue
                if new_v != cur:
                    self.store[area][addr] = new_v
                    self.mark_modified(area, addr)
