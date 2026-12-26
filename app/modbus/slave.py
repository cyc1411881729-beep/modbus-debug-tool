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
        self.lock = threading.Lock()
        self.store = {}
        for area in AREAS:
            self.store[area] = [0] * int(cfg.get(COUNT_KEY[area], 0))
        self.points = {}
        self.behaviors = []
        for p in points:
            area = p["area"]
            addr = int(p["address"])
            if area not in self.store or not (0 <= addr < len(self.store[area])):
                continue
            self.points[(area, addr)] = p
            self.store[area][addr] = int(p.get("value", 0))
            if p.get("behavior", {}).get("kind", "static") != "static":
                interval = float(p["behavior"].get("intervalSec", 5))
                self.behaviors.append([p, time.monotonic() + interval])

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
                    self.store[area][addr] = int(round(
                        mid + amp * math.sin(2 * math.pi * time.time() / interval)))
                    continue
                if now < due:
                    continue
                item[1] = now + interval
                cur = self.store[area][addr]
                lo, hi = int(b.get("min", 0)), int(b.get("max", 100))
                step = int(b.get("step", 1))
                if kind == "increment":
                    v = cur + step
                    self.store[area][addr] = lo if v > hi else v
                elif kind == "decrement":
                    v = cur - step
                    self.store[area][addr] = hi if v < lo else v
                elif kind == "random":
                    self.store[area][addr] = random.randint(lo, max(lo, hi))
                elif kind == "toggle":
                    self.store[area][addr] = 0 if cur else 1
