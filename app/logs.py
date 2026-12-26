"""日志：内存环形缓冲（网页）+ 本地日志文件，带设备归属和时间差导出。"""
import collections
import queue
import os
import threading
import time

from .constants import LOG_LABEL


class Logger:
    """In-memory ring buffer for the web UI + append-only log file.
    Entries carry slaveId/masterId/port so the UI can show one slave's or
    one master connection's logs, with the time delta between entries."""

    def __init__(self, log_path):
        self.path = log_path
        self.entries = collections.deque(maxlen=3000)
        self.lock = threading.Lock()
        self.next_id = 1
        self._subscribers = set()  # SSE 订阅队列，日志产生即推送
        self.file = None
        if log_path:
            try:
                if os.path.exists(log_path) and os.path.getsize(log_path) > 5 * 1024 * 1024:
                    os.replace(log_path, log_path + ".1")
                self.file = open(log_path, "a", encoding="utf-8")
            except OSError as e:
                print("日志文件打开失败（%s）：%s，只保留网页日志" % (log_path, e), flush=True)

    def log(self, types, msg, hex_text=None, slave_id=None, master_id=None, port=None):
        if isinstance(types, str):
            types = [types]
        now = time.time()
        lt = time.localtime(now)
        entry = {
            "id": 0,
            "ts": int(now * 1000),
            "time": time.strftime("%H:%M:%S", lt) + ".%03d" % int((now % 1) * 1000),
            "types": types,
            "msg": msg,
            "hex": hex_text or "",
            "slaveId": slave_id or "",
            "masterId": master_id or "",
            "port": port or 0,
        }
        with self.lock:
            entry["id"] = self.next_id
            self.next_id += 1
            self.entries.append(entry)
            for q in list(self._subscribers):
                try:
                    q.put_nowait(entry)
                except queue.Full:
                    pass  # 慢消费者丢弃，前端重连时会补拉
            if self.file:
                try:
                    self.file.write("%s %s [%s] %s%s\n" % (
                        time.strftime("%Y-%m-%d", lt), entry["time"],
                        LOG_LABEL.get(types[0], types[0]), msg,
                        (" " + hex_text) if hex_text else ""))
                    self.file.flush()
                except OSError:
                    pass
        print("[%s] [%s] %s%s" % (entry["time"], LOG_LABEL.get(types[0], types[0]),
                                  msg, (" " + hex_text) if hex_text else ""), flush=True)
        return entry

    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self._subscribers.discard(q)

    def since(self, since_id, limit=800):
        with self.lock:
            entries = list(self.entries)
            last_id = self.next_id - 1
        if since_id <= 0:
            entries = entries[-500:]
        else:
            entries = [e for e in entries if e["id"] > since_id][-limit:]
        return {"entries": entries, "lastId": last_id}

    def clear(self):
        with self.lock:
            self.entries.clear()
            return self.next_id - 1

    def export_text(self, slave_id=None, master_id=None, port=None):
        with self.lock:
            entries = list(self.entries)
        if slave_id:
            entries = [e for e in entries
                       if e["slaveId"] == slave_id or (port and e["port"] == port and not e["masterId"])]
        if master_id:
            entries = [e for e in entries if e["masterId"] == master_id]
        lines = []
        prev_ts = None
        for e in entries:
            delta = "" if prev_ts is None else " Δ+%dms" % (e["ts"] - prev_ts)
            prev_ts = e["ts"]
            lines.append("%s%s [%s] %s%s" % (
                e["time"], delta, LOG_LABEL.get(e["types"][0], e["types"][0]), e["msg"],
                (" " + e["hex"]) if e["hex"] else ""))
        return "\n".join(lines) + ("\n" if lines else "")


LOGGER = None


def log(types, msg, hex_text=None, slave_id=None, master_id=None, port=None):
    if LOGGER is not None:
        LOGGER.log(types, msg, hex_text, slave_id=slave_id, master_id=master_id, port=port)
    else:
        print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def set_logger(logger):
    global LOGGER
    LOGGER = logger
