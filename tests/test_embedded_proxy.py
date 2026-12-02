"""Exercise real Mihomo listeners against two independently observable HTTP proxies."""
import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from core.config_manager import ConfigManager, get_resource_path
from core.embedded_proxy import EmbeddedProxy, MissingChoice, temporary_ports
from core.launcher_engine import LauncherEngine
from core.proxy_profiles import ProxyError, clash_profiles, import_nodes

EXE = Path(os.environ.get("HARNESS_TEST_MIHOMO", get_resource_path("assets", "mihomo", "mihomo.exe")))


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.flush()
        self.handle_one_request()

    def do_GET(self):
        self.server.requests.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.body)))
        self.end_headers()
        self.wfile.write(self.server.body)


def server(stack, body):
    instance = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    instance.body = body
    instance.requests = []
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    stack.callback(instance.server_close)
    stack.callback(instance.shutdown)
    return instance


class ImportTests(unittest.TestCase):
    def test_legacy_config_and_clean_install(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            self.assertEqual(ConfigManager(path).config["proxy"]["mode"], "builtin")
            path.write_text('{"proxy":{"host":"localhost","port":8765}}')
            cfg = ConfigManager(path)
            self.assertEqual(cfg.config["proxy"]["mode"], "external")
            self.assertEqual(cfg.get_proxy_url(), "http://localhost:8765")

    def test_cfw_index_points_at_current_file_and_local_provider(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / "profiles"
            d.mkdir()
            (d / "10.yml").touch()
            (d / "20.yml").touch()
            (d / "list.yml").write_text(json.dumps({"index": 1, "files": [
                {"time": "10.yml", "name": "One"}, {"time": "20.yml", "name": "Two",
                "selected": [{"name": "Proxy", "now": "A"}], "url": "https://example.invalid/private"}]}))
            entries, active = clash_profiles(root)
            self.assertEqual((entries[active].path.name, entries[active].preferred), ("20.yml", ("A",)))
            p = {"name": "A", "type": "http", "server": "127.0.0.1", "port": 1234}
            (Path(root) / "pool.yml").write_text(json.dumps({"proxies": [p]}))
            data = {"proxy-providers": {"pool": {"type": "file", "path": "pool.yml"}},
                    "mixed-port": 7890, "tun": {"enable": True}, "external-controller": "0.0.0.0:9999"}
            profile = import_nodes(data, file=entries[active].path, clash_root=root)
            self.assertEqual(profile["proxy-providers"]["pool"], {"type": "inline", "payload": [p]})
            self.assertNotIn("tun", profile)
            self.assertNotIn("external-controller", profile)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(), "Run python bundle_mihomo.py to test the Windows core")
class RealCoreTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.core = EmbeddedProxy(self.root / "state", EXE, temporary_ports())
        self.stack.callback(self.core.stop)
        self.file = self.root / "source.yml"
        self.servers = [server(self.stack, letter.encode()) for letter in ("A", "B")]
        self.nodes = [dict(type="http", name=n, server="127.0.0.1", port=s.server_port)
                      for n, s in zip(("A", "B"), self.servers)]
        self.file.write_text(json.dumps({"proxies": self.nodes}))

    def route(self, app):
        conn = http.client.HTTPConnection("127.0.0.1", self.core.ports[app], timeout=4)
        try:
            conn.request("GET", f"http://harness-test.invalid/{app}", headers={"Connection": "close"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            return response.read().decode()
        finally:
            conn.close()

    def routes(self):
        return (self.route("codex"), self.route("antigravity"))

    def test_switch_and_persist_on_stable_listeners(self):
        self.core.install(file=self.file)
        pid = self.core.proc.pid
        self.assertEqual(self.routes(), ("A", "A"))
        self.core.select("codex", "B")
        self.assertEqual(self.routes(), ("B", "A"))
        self.assertEqual(self.route("system"), "A")
        self.core.select("shared", "B")
        self.core.select("antigravity", "A")
        self.assertEqual(self.routes(), ("B", "A"))
        self.assertEqual(self.route("system"), "B")
        self.assertEqual(self.core.system_endpoint()[0], f"127.0.0.1:{self.core.ports['system']}")
        self.core.select("antigravity", None)
        self.assertEqual(self.routes(), ("B", "B"))
        self.assertEqual(self.core.proc.pid, pid)
        self.assertTrue(all(s.requests for s in self.servers))
        self.core.stop()
        restored = EmbeddedProxy(self.core.directory, EXE, self.core.ports)
        self.stack.callback(restored.stop)
        self.core = restored
        restored.ensure()
        self.assertEqual(self.routes(), ("B", "B"))

    def test_subscribe_update_removal_and_failed_update_preserve_route(self):
        feed = server(self.stack, self.file.read_bytes())
        url = f"http://127.0.0.1:{feed.server_port}/secret"
        self.core.install(url=url)
        self.core.select("codex", "B")
        pid = self.core.proc.pid
        saved = (self.core.directory / "profile.json").read_bytes()
        feed.body = b"error"
        with self.assertRaises(ProxyError):
            self.core.refresh()
        feed.body = json.dumps({"proxies": self.nodes[:1]}).encode()
        with self.assertRaises(MissingChoice):
            self.core.refresh()
        self.assertEqual(self.routes(), ("B", "A"))
        self.assertEqual(saved, (self.core.directory / "profile.json").read_bytes())
        self.core.refresh(reset_missing=True, preferred=("A",))
        self.assertEqual(self.core.proc.pid, pid)
        self.assertEqual(self.routes(), ("A", "A"))
        self.assertTrue(self.core.view()["can_update"])

    def test_provider_only_and_conflict(self):
        cfg = {"proxy-providers": {"pool": {"type": "inline", "payload": self.nodes}}}
        self.file.write_text(json.dumps(cfg))
        with socket.socket() as blocker:
            blocker.bind(("127.0.0.1", self.core.ports["codex"]))
            blocker.listen()
            with self.assertRaisesRegex(ProxyError, "已被占用"):
                self.core.install(file=self.file)
            self.assertFalse(self.core.running)
        self.core.install(file=self.file)
        self.assertEqual(self.routes(), ("A", "A"))
        config = ConfigManager(self.root / "config.json")
        engine = LauncherEngine(config, allow_process_control=False, log_file=str(self.root / "engine.log"))
        engine.embedded = self.core
        for key in ("codex", "antigravity"):
            env, url, _, bypass = engine._build_proxy_environment(app_id=key, include_runtime_extensions=key == "antigravity")
            self.assertEqual(url, f"http://127.0.0.1:{self.core.ports[key]}")
            self.assertEqual(url, env["HTTPS_PROXY"])
            self.assertIn("localhost", bypass)
            self.assertTrue(engine.preflight_proxy(key, start=False)["reachable"])



    def test_tray_exit_waits_for_owned_process_then_wake_and_cleanup(self):
        import shutil
        import subprocess
        import time
        from gui.main_window import MainWindow

        app_dir = self.root / "app"
        app_dir.mkdir()
        # A disposable Windows process exercises real PID, path and creation-time
        # validation without taking over the user's running desktop sessions.
        exe = app_dir / "ChatGPT.exe"
        shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", exe)
        proc = subprocess.Popen([str(exe), "-t", "127.0.0.1"], stdout=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.stack.callback(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        cfg = ConfigManager(self.root / "config.json")
        engine = LauncherEngine(cfg, session_state_file=str(self.root / "sessions.json"), log_file=str(self.root / "log"))
        engine.embedded = self.core
        self.core.install(file=self.file)
        pid = self.core.proc.pid
        self.assertTrue(engine.supervisor.register_launch("codex", proc.pid, str(exe), engine.proxy_url("codex")))
        # Use a disposable lease directory even when the developer's real
        # launcher is running or has left a recovery journal.
        self.stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(self.root / "user")))
        with patch("gui.main_window.ConfigManager", return_value=cfg), patch("gui.main_window.LauncherEngine", return_value=engine):
            app = MainWindow(start_services=False)
        try:
            app.update()
            app._force_exit_app()
            self.assertEqual(app.state(), "withdrawn")
            self.assertEqual(self.route("codex"), "A")
            app._restore_from_tray()
            until = time.monotonic() + 3
            while not app.is_window_visible and time.monotonic() < until:
                app.update()
                time.sleep(.02)
            self.assertTrue(app.is_window_visible)
            self.assertEqual(self.core.proc.pid, pid)
            app._force_exit_app()
            proc.terminate()
            proc.wait(4)
            until = time.monotonic() + 5
            while app.is_running and time.monotonic() < until:
                app.update()
                time.sleep(.03)
            self.assertFalse(app.is_running)
            self.assertFalse(self.core.running)
        finally:
            if app.is_running:
                proc.kill()
                proc.wait()
                app._force_exit_app()


if __name__ == "__main__":
    unittest.main()
