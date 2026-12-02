"""Shared progress for a bounded set of node probes; measurements outlive a picker."""
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from core.proxy_profiles import ProxyError

PARALLEL_PROBES = 6
DELAY_URL = "https://www.gstatic.com/generate_204"


class NodeDelays:
    def __init__(self):
        self._lock = threading.RLock()
        self._generation = 0
        self._revision = 0
        self.reset({})

    def reset(self, records):
        with self._lock:
            self._generation += 1
            self._revision += 1
            self._records = {}
            for name, record in (records.items() if isinstance(records, dict) else ()):
                if not isinstance(record, (list, tuple)) or len(record) != 2:
                    continue
                value, stamp = record
                if (type(value) is int and value > 0 or value in ("failed", "timeout")) and (
                    type(stamp) is int and 1 <= stamp <= 4_102_444_800
                ):
                    self._records[name] = (value, stamp)
            self._busy = False
            self._waiting = set()
            self._active = set()
            self._unavailable = set()
            self._completed = self._total = 0
            self._message = ""

    def snapshot(self, since=None):
        with self._lock:
            if self._revision == since:
                return None
            return dict(revision=self._revision, records=dict(self._records), busy=self._busy,
                        unavailable=set(self._unavailable),
                        waiting=set(self._waiting), active=set(self._active), completed=self._completed,
                        total=self._total, message=self._message)

    def cancel(self):
        with self._lock:
            if self._busy:
                self._waiting.clear()
                self._message = "已停止排队"
                self._revision += 1

    def finish_for_exit(self):
        """Keep completed measurements and ignore replies caused by stopping the core."""
        with self._lock:
            records = dict(self._records)
            self.reset(records)
            return records

    def start(self, names, executor, prepare, save):
        with self._lock:
            queue = deque(dict.fromkeys(names))
            if self._busy or not queue:
                return False
            self._generation += 1
            generation = self._generation
            self._busy = True
            self._waiting = set(queue)
            self._unavailable.clear()
            self._active = set()
            self._total, self._completed = len(queue), 0
            self._message = ""
            self._revision += 1

        def worker(probe):
            while True:
                with self._lock:
                    if generation != self._generation or not self._waiting:
                        return
                    name = queue.popleft()
                    self._waiting.remove(name)
                    self._active.add(name)
                    self._revision += 1
                try:
                    value = probe(name)
                except TimeoutError:
                    value = "timeout"
                except (ProxyError, OSError, ValueError):
                    value = "failed"
                with self._lock:
                    if generation != self._generation:
                        return
                    self._records[name] = (value, int(time.time()))
                    self._completed += 1
                    self._active.remove(name)
                    self._revision += 1

        def run():
            message = ""
            try:
                probe = prepare()
                count = min(PARALLEL_PROBES, len(queue))
                with ThreadPoolExecutor(max_workers=count, thread_name_prefix="node-delay") as pool:
                    futures = [pool.submit(worker, probe) for _ in range(count)]
                    for future in futures:
                        future.result()
                with self._lock:
                    if generation != self._generation:
                        return
                    records = dict(self._records)
                save(records)
            except ProxyError as error:
                message = str(error)
            except OSError:
                message = "测速记录未能保存到磁盘"
            except Exception:
                message = "测速中断，请重试"
            finally:
                with self._lock:
                    if generation == self._generation:
                        if message:
                            self._unavailable.update(self._waiting)
                        self._busy = False
                        self._active.clear()
                        self._waiting.clear()
                        self._message = message or self._message
                        self._revision += 1

        try:
            executor.submit(run)
        except RuntimeError:
            with self._lock:
                self._busy = False
                self._waiting.clear()
                self._revision += 1
            return False
        return True
