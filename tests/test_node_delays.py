import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from core.embedded_proxy import EmbeddedProxy
from core.node_delays import PARALLEL_PROBES
from core.proxy_profiles import ProxyError


class NodeDelayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.names = [f"Node {n}" for n in range(12)]
        self.state = {"profile": {"proxies": [{"name": n} for n in self.names]}, "nodes": self.names,
                      "choices": {"shared": self.names[0], "codex": None, "antigravity": None}, "source": {}}
        (self.root / "profile.json").write_text(json.dumps(self.state), encoding="utf-8")
        self.core = EmbeddedProxy(self.root)
        self.pool = ThreadPoolExecutor(2)
        self.addCleanup(self.pool.shutdown)

    def wait(self, predicate):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if predicate():
                return
            time.sleep(.015)
        self.fail("Timed out waiting for node measurements")

    def test_all_progress_types_single_retry_and_restart(self):
        gate = threading.Event()
        def probe(name):
            if name == self.names[0]:
                return 95
            gate.wait(2)
            if name == self.names[1]:
                raise TimeoutError
            if name == self.names[2]:
                raise ProxyError("failed")
            return 42
        with patch.object(self.core, "_delay_probe", return_value=probe):
            self.assertTrue(self.core.start_delays(self.pool))
            self.wait(lambda: self.core.delays.snapshot()["completed"] == 1)
            p = self.core.delays.snapshot()
            self.assertTrue(p["busy"])
            self.assertLessEqual(len(p["active"]), PARALLEL_PROBES)
            self.assertFalse(self.core.start_delays(self.pool))
            gate.set()
            self.wait(lambda: not self.core.delays.snapshot()["busy"])
        before = self.core.delays.snapshot()["records"]
        self.assertEqual(set(before), set(self.names))
        self.assertEqual(before[self.names[1]][0], "timeout")
        self.assertEqual(before[self.names[2]][0], "failed")
        restored = EmbeddedProxy(self.root)
        self.assertEqual(restored.delays.snapshot()["records"], before)
        with patch.object(restored, "_delay_probe", return_value=lambda name: 23):
            restored.start_delays(self.pool, self.names[1])
            self.wait(lambda: not restored.delays.snapshot()["busy"])
        after = restored.delays.snapshot()["records"]
        self.assertEqual(after[self.names[1]][0], 23)
        self.assertEqual(after[self.names[2]], before[self.names[2]])
        self.assertEqual(restored.view()["choices"], self.state["choices"])

    def test_cancel_and_profile_change_discard_stale_results(self):
        gate = threading.Event()
        def probe(name):
            gate.wait(2)
            return 34
        with patch.object(self.core, "_delay_probe", return_value=probe):
            self.core.start_delays(self.pool)
            self.wait(lambda: len(self.core.delays.snapshot()["active"]) == PARALLEL_PROBES)
            self.core.delays.cancel()
            gate.set()
            self.wait(lambda: not self.core.delays.snapshot()["busy"])
            self.assertEqual(self.core.delays.snapshot()["completed"], PARALLEL_PROBES)
            gate.clear()
            self.core.start_delays(self.pool)
            self.wait(lambda: bool(self.core.delays.snapshot()["active"]))
            self.core.delays.reset({})
            gate.set()
        self.pool.shutdown()
        self.assertEqual(self.core.delays.snapshot()["records"], {})

    def test_picker_with_filter_tests_every_node_and_restores_rows(self):
        from core.config_manager import ConfigManager
        from gui.main_window import MainWindow

        cfg = ConfigManager(self.root / "config.json")
        gate = threading.Event()
        measured = []
        def probe(name):
            gate.wait(2)
            measured.append(name)
            return 87
        with patch("gui.main_window.ConfigManager", return_value=cfg):
            app = MainWindow(start_services=False, allow_process_control=False)
        app.engine.embedded = self.core
        try:
            app.update()
            with patch.object(self.core, "_delay_probe", return_value=probe):
                app._choose_node("shared")
                picker = app._picker
                picker.geometry("432x325")
                app.update()
                for button in (picker.batch, picker.single, picker.apply_btn):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                         picker.winfo_rooty() + picker.winfo_height() + 1)
                picker.search.insert(0, "Node 11")
                picker._filter()
                self.assertEqual(len(picker.table.get_children()), 1)
                picker.batch.invoke()
                self.wait(lambda: self.core.delays.snapshot()["busy"])
                picker.close()
                gate.set()
                self.wait(lambda: not self.core.delays.snapshot()["busy"])
            app._choose_node("codex")
            picker = app._picker
            self.assertEqual(set(measured), set(self.names))
            self.assertEqual(len(picker.table.get_children()), len(self.names) + 1)
            for iid in picker.table.get_children():
                self.assertEqual(picker.table.set(iid, "delay"), "87 ms")
            self.assertEqual(picker.table.selection(), ("follow",))
            self.assertTrue(all(picker.table.set(iid, "time") != "—" for iid in picker.table.get_children()))
        finally:
            gate.set()
            app._force_exit_app()
