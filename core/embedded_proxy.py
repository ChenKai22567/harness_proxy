"""Own one Mihomo process and transact changes against its loopback controller."""
import ctypes
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import psutil

from core.config_manager import get_resource_path
from core.node_delays import DELAY_URL, NodeDelays
from core.proxy_profiles import GROUPS, ProxyError, fetch, import_nodes, read_file

HOST = "127.0.0.1"
PORTS = {"codex": 37891, "antigravity": 37892, "control": 37893}
LOCAL = build_opener(ProxyHandler({}))


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def temporary_ports():
    with ExitStack() as stack:
        ports = {}
        for key in PORTS:
            sock = stack.enter_context(socket.socket())
            sock.bind((HOST, 0))
            ports[key] = sock.getsockname()[1]
        return ports


class MissingChoice(ProxyError):
    def __init__(self, nodes):
        super().__init__("原选节点已移除。可关闭选择框保留旧配置，或重选共用节点；失效的应用指定将恢复跟随。")
        self.nodes = nodes


def _job_for(proc):
    """Kill the child on parent crash as well as on clean exit (Windows job)."""
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("user", ctypes.c_longlong), ("job", ctypes.c_longlong), ("flags", w.DWORD),
                    ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("active", w.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("schedule", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6), ("memory", ctypes.c_size_t * 4)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.restype = w.HANDLE
    job = w.HANDLE(api.CreateJobObjectW(None, None))
    limits = Extended()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not api.AssignProcessToJobObject(job, w.HANDLE(proc._handle)):
        if job:
            api.CloseHandle(job)
        raise ProxyError("Windows 无法管理内核进程，请重新打开启动器。")
    return job


class EmbeddedProxy:
    def __init__(self, directory=None, executable=None, ports=None):
        self.directory = Path(directory or Path(os.environ["LOCALAPPDATA"]) / "HarnessProxyLauncher" / "proxy")
        self.executable = Path(executable or get_resource_path("assets", "mihomo", "mihomo.exe"))
        self.ports = dict(PORTS if ports is None else ports)
        self._dynamic_system_port = not self.ports.get("system")
        self._lock = threading.RLock()
        self._state_path = self.directory / "profile.json"
        self._runtime_path = self.directory / "runtime.json"
        self._state = {}
        self.delays = NodeDelays()
        self._shutting_down = False
        self._load_error = False
        self.proc = None
        self._job = None
        self._secret = ""
        try:
            with self._state_path.open(encoding="utf-8") as handle:
                state = json.load(handle)
                if not all(k in state for k in ("profile", "choices", "nodes", "source")):
                    raise ValueError
                self._state = state
                self.delays.reset(state.get("delays", {}))
        except FileNotFoundError:
            pass
        except (ValueError, OSError, TypeError):
            self._load_error = True

    @property
    def shared_node(self):
        return self._state.get("choices", {}).get("shared")

    @property
    def running(self):
        child = self.proc
        return child is not None and child.poll() is None

    def view(self):
        # Commits replace the entire snapshot, so the GUI never waits for network I/O.
        state = self._state
        return {"nodes": list(state.get("nodes", [])), "choices": dict(state.get("choices", {})),
                "can_update": bool(state.get("source", {}).get("url")),
                "configured": bool(state), "running": self.running}

    def _config(self, profile):
        names = [node["name"] for node in profile["proxies"]]
        providers = list(profile["proxy-providers"])
        groups = []
        listeners = [{"name": "system", "type": "http", "listen": HOST,
                      "port": self.ports.get("system", 0), "proxy": GROUPS["shared"]}]
        for key, group in GROUPS.items():
            options = ["REJECT"] if key == "shared" else [GROUPS["shared"]]
            selector = {"name": group, "type": "select", "proxies": options + names}
            if providers:
                selector["use"] = providers
            groups.append(selector)
            if key != "shared":
                listeners.append({"name": key, "type": "http", "listen": HOST,
                                  "port": self.ports[key], "proxy": group})
        return {**profile, "proxy-groups": profile["proxy-groups"] + groups,
                "mode": "rule", "rules": ["MATCH,REJECT"], "allow-lan": False,
                "external-controller": f"{HOST}:{self.ports['control']}", "secret": self._secret,
                "listeners": listeners, "profile": {"store-selected": False},
                "geodata-loader": "memconservative", "geo-auto-update": False, "log-level": "silent"}

    def _api(self, path, method="GET", data=None, timeout=4, *, probe_secret=None):
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        request = Request(f"http://{HOST}:{self.ports['control']}{path}", method=method, data=body,
                          headers={"Authorization": f"Bearer {self._secret if probe_secret is None else probe_secret}",
                                   "Content-Type": "application/json"})
        try:
            with LOCAL.open(request, timeout=timeout) as response:
                result = response.read()
            return json.loads(result) if result else None
        except HTTPError as error:
            error.close()
            if probe_secret is not None and error.code == 504:
                raise TimeoutError from None
            raise ProxyError("内核请求失败，请检查节点或重新检测内核。") from None
        except (URLError, TimeoutError) as error:
            if probe_secret is not None and isinstance(getattr(error, "reason", error), TimeoutError):
                raise TimeoutError from None
            raise ProxyError("内核暂时无法连接。") from None
        except (OSError, ValueError):
            raise ProxyError("内核请求失败，请检查节点或重新检测内核。") from None

    def _select(self, key, value):
        path = "/proxies/" + GROUPS[key]
        target = GROUPS["shared"] if value is None else value
        self._api(path, "PUT", {"name": target})
        if self._api(path)["now"] != target:
            raise ProxyError("节点选择未生效。")

    def _restore(self, choices):
        for key in GROUPS:
            self._select(key, choices[key])

    def _start(self, config):
        if not self.executable.is_file():
            raise ProxyError("缺少随包 Mihomo 内核。源码运行请先执行 python bundle_mihomo.py。")
        try:
            with ExitStack() as stack:
                for port in self.ports.values():
                    sock = stack.enter_context(socket.socket())
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    sock.bind((HOST, port))
        except OSError:
            raise ProxyError(f"内置代理端口 {port} 已被占用，请关闭占用程序后重试。") from None
        atomic_json(self._runtime_path, config)
        env = {k: v for k, v in os.environ.items() if k.upper() not in
               {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "WS_PROXY", "WSS_PROXY"}}
        self.proc = subprocess.Popen([str(self.executable), "-d", str(self.directory), "-f", str(self._runtime_path)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        self._job = _job_for(self.proc)
        until = time.monotonic() + 10
        while self.running and time.monotonic() < until:
            try:
                self._api("/version", timeout=0.25)
                listens = {c.laddr.port for c in psutil.Process(self.proc.pid).net_connections("tcp")
                           if c.status == psutil.CONN_LISTEN and c.laddr.ip == HOST}
                if set(self.ports.values()) <= listens:
                    return
            except (ProxyError, psutil.Error):
                pass
            time.sleep(0.06)
        raise ProxyError("内核未就绪，请检查配置和本地端口。")

    def _apply(self, profile):
        if not self.running:
            self.stop()
            self._secret = secrets.token_urlsafe(32)
            if self._dynamic_system_port:
                with socket.socket() as sock:
                    sock.bind((HOST, 0))
                    self.ports["system"] = sock.getsockname()[1]
        config = self._config(profile)
        if not self.running:
            self._start(config)
        else:
            # No forced listener replacement. Existing clients keep their stable endpoint.
            self._api("/configs", "PUT", {"payload": json.dumps(config, ensure_ascii=False)}, timeout=12)
        return [name for name in self._api("/proxies/" + GROUPS["shared"])["all"] if name != "REJECT"]

    def system_endpoint(self):
        with self._lock:
            self.ensure()
            group = self._api("/proxies/" + GROUPS["shared"])
            port = self.ports["system"]
            process = psutil.Process(self.proc.pid)
            if group.get("now") != self._state["choices"]["shared"] or not any(
                c.status == psutil.CONN_LISTEN and c.laddr == (HOST, port)
                for c in process.net_connections("tcp")
            ):
                raise ProxyError("系统代理入口尚未就绪。")
            return f"{HOST}:{port}", [process.pid, process.create_time()]

    def ensure(self):
        with self._lock:
            if self._shutting_down:
                raise ProxyError("启动器正在退出。")
            if self.running:
                return
            if not self._state:
                raise ProxyError("已保存的代理配置无法读取，请重新导入。" if self._load_error else "请先打开「代理配置」导入节点。")
            try:
                self._apply(self._state["profile"])
                self._restore(self._state["choices"])
            except Exception:
                self.stop()
                raise

    def install(self, *, file=None, url="", clash_root=None, preferred=(), reset_missing=False):
        with self._lock:
            # A first import works with Clash stopped. A working embedded route
            # can also bootstrap a later update if the subscription is unreachable directly.
            def load(proxy=None):
                data = read_file(file) if file else fetch(url, proxy=proxy)
                return import_nodes(data, file=file, base_url=url, clash_root=clash_root, proxy=proxy)
            try:
                profile = load()
            except ProxyError:
                if not self.running or not self._state or (file and not url):
                    raise
                profile = load(f"http://{HOST}:{self.ports['codex']}")
            prior = self._state
            was_running = self.running
            changed_live = False
            try:
                # Test the candidate before touching the active process.
                self.directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=self.directory) as scratch:
                    candidate = Path(scratch) / "candidate.json"
                    atomic_json(candidate, self._config(profile))
                    if not self.executable.is_file():
                        raise ProxyError("缺少 Mihomo 内核，请重新解压完整发布包。")
                    result = subprocess.run([str(self.executable), "-t", "-d", scratch, "-f", str(candidate)],
                                            capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
                    if result.returncode:
                        raise ProxyError("内核未通过配置检查，请核对节点协议和代理集合依赖。")
                    if prior:
                        # Inspect filtered/provider names using the actual core, away
                        # from active listeners. A rejected update never touches clients.
                        staged = EmbeddedProxy(scratch, self.executable, temporary_ports())
                        try:
                            nodes = staged._apply(profile)
                        finally:
                            staged.stop()
                if not prior:
                    changed_live = True
                    nodes = self._apply(profile)
                if not nodes or len(nodes) != len(set(nodes)) or any(n in GROUPS.values() for n in nodes):
                    raise ProxyError("节点为空或存在重名，请检查代理集合。")
                choices = dict(prior.get("choices", {}))
                missing = [k for k, v in choices.items() if v is not None and v not in nodes]
                if missing and not reset_missing:
                    raise MissingChoice(nodes)
                for key in missing:
                    choices.pop(key)
                if reset_missing and preferred and preferred[0] in nodes:
                    choices["shared"] = preferred[0]
                choices.setdefault("shared", next((n for n in preferred if n in nodes), nodes[0]))
                for key in ("codex", "antigravity"):
                    choices.setdefault(key, None)
                if prior:
                    changed_live = True
                    self._apply(profile)
                self._restore(choices)
                state = {"profile": profile, "nodes": nodes, "choices": choices, "source": {"url": url}}
                if profile == prior.get("profile"):
                    state["delays"] = self.delays.snapshot()["records"]
                atomic_json(self._state_path, state)
                self._state = state
                self.delays.reset(state.get("delays", {}))
                self._load_error = False
            except Exception:
                if not changed_live:
                    raise
                if was_running and prior:
                    try:
                        self._apply(prior["profile"])
                        self._restore(prior["choices"])
                    except Exception:
                        self.stop()
                        self.ensure()
                else:
                    self.stop()
                raise
            return self.view()

    def refresh(self, **options):
        with self._lock:
            url = self._state.get("source", {}).get("url")
            if not url:
                raise ProxyError("当前配置没有订阅链接。")
            return self.install(url=url, **options)

    def select(self, key, value):
        with self._lock:
            self.ensure()
            if key not in GROUPS or not (value in self._state["nodes"] or (value is None and key != "shared")):
                raise ProxyError("请选择当前配置中的节点。")
            old = self._state["choices"][key]
            try:
                self._select(key, value)
                state = {**self._state, "choices": {**self._state["choices"], key: value}}
                atomic_json(self._state_path, state)
                self._state = state
            except Exception:
                self._select(key, old)
                raise

    def _delay_probe(self, profile):
        with self._lock:
            if self._state.get("profile") is not profile:
                raise ProxyError("配置已更新，请重新测速。")
            self.ensure()
            secret = self._secret
        query = urlencode({"url": DELAY_URL, "timeout": 5000})

        def probe(name):
            path = "/proxies/" + quote(name, safe="") + "/delay?" + query
            value = self._api(path, timeout=7, probe_secret=secret).get("delay")
            if type(value) is not int or value <= 0:
                raise ProxyError("该节点测速失败。")
            return value
        return probe

    def start_delays(self, executor, name=None):
        state = self._state
        nodes = state.get("nodes", [])
        if not nodes or (name is not None and name not in nodes):
            return False
        profile = state["profile"]

        def save(records):
            with self._lock:
                if not self._shutting_down and self._state.get("profile") is profile:
                    updated = {**self._state, "delays": records}
                    atomic_json(self._state_path, updated)
                    self._state = updated

        return self.delays.start(nodes if name is None else [name], executor,
                                 lambda: self._delay_probe(profile), save)

    def shutdown(self):
        with self._lock:
            self._shutting_down = True
            records = self.delays.finish_for_exit()
            try:
                if self._state and records and records != self._state.get("delays"):
                    updated = {**self._state, "delays": records}
                    atomic_json(self._state_path, updated)
                    self._state = updated
            finally:
                self.stop()

    def stop(self):
        with self._lock:
            if self.proc:
                if self.running:
                    self.proc.kill()
                self.proc.wait(timeout=5)
                self.proc = None
            if self._job:
                ctypes.windll.kernel32.CloseHandle(self._job)
                self._job = None
            if self._secret:
                self._runtime_path.unlink(missing_ok=True)
            self._secret = ""
