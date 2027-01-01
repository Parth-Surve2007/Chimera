import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from chimera import ollama_hardware as hw
from chimera.model_hub import ModelProfile, ModelProfileStore
from chimera.ollama_diagnostics import main
from chimera.ollama_hardware import GIB, MIB, Memory, Snapshot, assess, summary
from chimera.ui import MainWindow


class SizingTests(unittest.TestCase):
    def setUp(self):
        self.ram = Memory(16 * GIB, 10 * GIB)
        self.gpu = Memory(4 * GIB, 3 * GIB)
        self.machine = Snapshot(self.ram, self.gpu, {"small:latest": {"size": 6 * GIB}}, {})

    def test_large_default_on_laptop_cannot_be_solved_by_context_alone(self):
        report = assess(self.machine, "gemma4:31b", 4096)
        self.assertEqual(report["state"], "limited")
        self.assertIsNone(report["suggested_context"])
        self.assertIn("approximate", report["weight_source"])
        self.assertIn("2048", summary(report))

    def test_smaller_installed_model_and_context(self):
        report = assess(self.machine, "small", 32768)
        self.assertEqual(report["state"], "reduce")
        self.assertEqual(report["suggested_context"], 16384)
        self.assertEqual(report["estimated_load_gib"], 15)
        self.assertIn("CPU offload", report["advice"])
        self.assertEqual(assess(self.machine, "small", 4096)["suggested_context"], 4096)
        self.assertEqual(assess(self.machine, "small:other", 4096)["state"], "unknown")

    def test_gpu_headroom_and_ram_pressure(self):
        machine = replace(self.machine, gpu=Memory(16 * GIB, 14 * GIB))
        self.assertIn("GPU memory may cover", assess(machine, "small", 4096)["advice"])
        low = replace(machine, ram=Memory(16 * GIB, GIB))
        report = assess(low, "small", 4096)
        self.assertTrue(report["low_ram"])
        self.assertIsNone(report["suggested_context"])

    def test_no_double_charge_for_running_model(self):
        live = {"small:latest": {"context_length": 4096, "size_vram": 2 * GIB}}
        machine = replace(self.machine, running=live, gpu=Memory(4 * GIB, 128 * MIB))
        report = assess(machine, "small", 32768)
        self.assertEqual(report["state"], "loaded")
        self.assertEqual(report["suggested_context"], 4096)
        self.assertIn("2.0 GiB on GPU", summary(report))
        self.assertIn("512 MiB", summary(report))
        self.assertIsNone(assess(machine, "small", 2048)["suggested_context"])

    def test_missing_or_invalid_measurements(self):
        machine = Snapshot(None, None, {"other": {"size": "bad"}}, {})
        report = assess(machine, "other", 4096)
        self.assertEqual(report["state"], "unknown")
        self.assertIn("VRAM unknown", summary(report))
        self.assertIsNone(report["suggested_context"])

    def test_gpu_uses_one_device_and_handles_driver_timeout(self):
        with patch.object(Path, "is_file", return_value=True), patch.object(subprocess, "run") as run:
            run.return_value.stdout = "4096, 3500\n8192, 1200\nN/A, 123\n123, 234\n"
            self.assertEqual(hw._gpu(), Memory(4096 * MIB, 3500 * MIB))
            self.assertTrue(Path(run.call_args.args[0][0]).is_absolute())
            run.side_effect = subprocess.TimeoutExpired("nvidia-smi", 3)
            self.assertIsNone(hw._gpu())

    def test_inventory_is_bounded_and_local(self):
        with patch.object(hw, "HTTPConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"models":[true,{"name":"small","size":12}]}'
            self.assertEqual(hw._inventory("/api/tags")["small"]["size"], 12)
            connect.assert_called_once_with("127.0.0.1", 11434, timeout=1.5)
            conn.request.assert_called_once_with("GET", "/api/tags")
            conn.close.assert_called_once()
            for body in (b"[]", b"invalid", b'{"models":null}', b" " * 2000001):
                response.read.return_value = body
                self.assertEqual(hw._inventory("/api/ps"), {})
            conn.request.side_effect = TimeoutError
            self.assertEqual(hw._inventory("/api/ps"), {})

    def test_hardware_only_cli_never_invokes_model(self):
        with patch.object(hw, "snapshot", return_value=self.machine), \
             patch("chimera.ollama_diagnostics.OllamaAdapter") as adapter, \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--hardware-only", "--model", "small", "--context", "32768"]), 0)
        adapter.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["suggested_context"], 16384)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.window = MainWindow.__new__(MainWindow)
        self.store = self.window.profile_store = ModelProfileStore(Path(tmp.name) / "profiles.json")
        self.window._show_model_hub = Mock()
        self.window._toast = Mock()
        self.store.save(ModelProfile("local", "ollama", "small", False, context_limit=32768,
                                     dialect="ollama", enabled=True, agent_capable=True))
        self.store.set_default("local")
        self.original = self.store.list()[0]

    def test_apply_changes_only_selected_context_and_rejects_stale_action(self):
        self.window._apply_local_context(self.original, 8192)
        self.assertEqual(self.store.list(), [replace(self.original, context_limit=8192)])
        self.window._apply_local_context(self.original, 4096)
        self.assertEqual(self.store.list()[0].context_limit, 8192)
        self.assertEqual(self.store.default(), "local")

    def test_hosted_profile_is_never_tuned(self):
        self.store.save(replace(self.original, hosted=True))
        profile = self.store.list()[0]
        self.window._apply_local_context(profile, 4096)
        self.assertEqual(self.store.list(), [profile])

    def test_custom_context_validation_and_save(self):
        for key, value in {"id": "custom", "provider": "ollama", "model": "small", "url": "",
                           "dialect": "", "tools": True, "secret": "", "local_context": "512"}.items():
            setattr(self.window, "hub_" + key, SimpleNamespace(value=value))
        self.window._save_model_profile(False)
        self.assertEqual(len(self.store.list()), 1)
        self.window.hub_local_context.value = "8192"
        self.window._save_model_profile(False)
        self.assertEqual(self.store.list()[-1].context_limit, 8192)


class HubRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_stages_advice_and_ignores_previous_page(self):
        window = MainWindow.__new__(MainWindow)
        window.page = Mock()
        window.profile_store = Mock()
        window._set = window._button = window._page_heading = Mock()
        window._apply_local_context = Mock()
        profile = ModelProfile("local", "ollama", "small", False, context_limit=32768)
        window.profile_store.list.return_value = [profile, replace(profile, profile_id="other", hosted=True)]
        machine = Snapshot(Memory(16 * GIB, 10 * GIB), None, {"small": {"size": 6 * GIB}}, {})
        buttons = []
        def button(title, **kw):
            control = SimpleNamespace(**kw)
            if title == "Save suggested context":
                buttons.append(control)
            return control
        with patch("chimera.ui.ft") as flet, patch.object(hw, "snapshot", return_value=machine) as probe:
            flet.TextButton.side_effect = button
            window._show_model_hub()
            first = window.page.run_task.call_args.args[0]
            window._show_model_hub()
            current = window.page.run_task.call_args.args[0]
            await first()
            probe.assert_not_called()
            await current()
            probe.assert_called_once()
            self.assertEqual(len(buttons), 2)
            self.assertFalse(buttons[0].visible)
            self.assertTrue(buttons[1].visible)
            window._apply_local_context.assert_not_called()
            buttons[1].on_click(None)
            window._apply_local_context.assert_called_once_with(profile, 8192)
