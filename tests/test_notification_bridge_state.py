import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


BRIDGE_PATH = Path(__file__).resolve().parents[1] / "root" / "scripts" / "notification_bridge.py"
RUNTIME_PATH = (
    Path(__file__).resolve().parents[1]
    / "root"
    / "usr"
    / "share"
    / "selkies"
    / "selkies-dashboard"
    / "src"
    / "selkies-runtime-overrides.js"
)
sys.path.insert(0, str(BRIDGE_PATH.parent))


class NotificationBridgeStateTests(unittest.TestCase):
    def load_bridge(self, temporary, auto_split="false"):
        state_path = Path(temporary) / "notification-bridge.json"
        environment = {
            "NOTIFICATION_BRIDGE_MODE_PATH": str(state_path),
            "SELKIES_AUTO_SPLIT": auto_split,
        }
        with mock.patch.dict(os.environ, environment, clear=False):
            spec = importlib.util.spec_from_file_location("notification_bridge_state_test", BRIDGE_PATH)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        return module, state_path

    def test_native_forward_requires_a_loopback_request_and_live_confirmation(self):
        with tempfile.TemporaryDirectory() as temporary:
            bridge, _ = self.load_bridge(temporary)
            bridge.AGGREGATE = mock.Mock()
            bridge.AGGREGATE.command.return_value = {"ok": True}
            bridge.AGGREGATE.drop_target.return_value = {"xid": 5, "pid": 8}
            handler = mock.Mock(path="/drop-target", client_address=("127.0.0.1", 5000),
                                headers={"Content-Type": "application/json", "Host": f"127.0.0.1:{bridge.PORT}",
                                         "X-Requested-With": "XMLHttpRequest"})
            handler._read_body.return_value = b'{"open":true,"id":"sample"}'
            for header in ("Origin", "X-Forwarded-For"):
                with mock.patch.dict(handler.headers, {header: "https://example.org"}):
                    bridge.NotificationBridgeHandler.do_POST(handler)
                    handler._send_json.assert_called_with(403, {"ok": False})
            bridge.AGGREGATE.command.assert_not_called()
            bridge.NotificationBridgeHandler.do_POST(handler)
            bridge.AGGREGATE.command.assert_called_once_with({"action": "open", "id": "sample"})
            handler._send_json.assert_called_with(200, {"ok": True, "target": {"xid": 5, "pid": 8}})
            bridge.AGGREGATE.drop_target.return_value = None
            handler._read_body.return_value = b'{"id":"sample"}'
            bridge.NotificationBridgeHandler.do_POST(handler)
            handler._send_json.assert_called_with(409, {"ok": False, "target": None})
            self.assertEqual(bridge.AGGREGATE.command.call_count, 1)

    def test_open_acknowledges_only_events_queued_before_verified_navigation(self):
        with tempfile.TemporaryDirectory() as temporary:
            bridge, _ = self.load_bridge(temporary)
            bridge.QUEUE = bridge.EventQueue(5)
            handler = mock.Mock(path="/aggregate", headers={"Content-Type": "application/json",
                                                            "X-Requested-With": "XMLHttpRequest"})
            handler._read_body.return_value = b'{"action":"open","id":"test"}'
            bridge.QUEUE.push({"app": "qq", "title": "one"})
            def activate(_):
                bridge.QUEUE.push({"app": "qq", "title": "two"})
                return {"ok": True, "error": "", "aggregate": {}}
            with mock.patch.object(bridge.AGGREGATE, "command", side_effect=activate):
                bridge.NotificationBridgeHandler.do_POST(handler)
            result = handler._send_json.call_args.args[1]
            self.assertEqual(result["read_through"], 1)
            self.assertEqual(bridge.QUEUE.latest_id(), 2)
            page = {"ok": True, "error": "", "opened_page": True, "aggregate": {}}
            with mock.patch.object(bridge.AGGREGATE, "command", return_value=page):
                bridge.NotificationBridgeHandler.do_POST(handler)
            self.assertNotIn("read_through", handler._send_json.call_args.args[1])
            failed = {"ok": False, "error": "open_failed", "aggregate": {}}
            with mock.patch.object(bridge.AGGREGATE, "command", return_value=failed):
                bridge.NotificationBridgeHandler.do_POST(handler)
            self.assertNotIn("read_through", handler._send_json.call_args.args[1])

    def test_environment_sets_initial_auto_split_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            bridge, _ = self.load_bridge(temporary, auto_split="true")
            self.assertTrue(bridge.current_state_payload()["auto_split_enabled"])

    def test_auto_split_setting_persists_to_config_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            bridge, state_path = self.load_bridge(temporary)
            updated = bridge.write_mode_state(auto_split_enabled=True)

            self.assertTrue(updated["auto_split_enabled"])
            self.assertTrue(json.loads(state_path.read_text(encoding="utf-8"))["auto_split_enabled"])
            self.assertTrue(bridge.read_mode_state()["auto_split_enabled"])

    def test_auto_split_uses_strict_four_to_three_thresholds(self):
        source = RUNTIME_PATH.read_text(encoding="utf-8")

        self.assertIn("function selectAutoSplitLayout(pageWidth, pageHeight)", source)
        self.assertIn("width * 3 > height * 4", source)
        self.assertIn("height * 3 > width * 4", source)
        self.assertIn('mode: "fullscreen"', source)

    def test_bottom_bar_split_button_runs_auto_layout_directly_when_enabled(self):
        source = RUNTIME_PATH.read_text(encoding="utf-8")
        handler = source[source.index('if (action === "split-toggle")') :]
        handler = handler[: handler.index('if (action === "split-lr")')]

        self.assertIn("if (autoSplitEnabled)", handler)
        self.assertIn("getCurrentPageSize()", handler)
        self.assertIn("selectAutoSplitLayout(pageSize.width, pageSize.height)", handler)
        self.assertIn('"python3 /scripts/window_tiler.py split --mode " + layout.mode', handler)
        self.assertLess(handler.index("if (autoSplitEnabled)"), handler.index("setBottomActionSplitOpen(!bottomActionSplitOpen)"))

    def test_collapsed_bottom_bar_only_keeps_toggle_hit_area(self):
        source = RUNTIME_PATH.read_text(encoding="utf-8")

        def rule_body(selector):
            match = re.search(re.escape(selector) + r"\{([^}]*)\}", source)
            self.assertIsNotNone(match, "missing rule: %s" % selector)
            return match.group(1)

        # 折叠态外壳收窄到仅容纳展开按钮，且外壳自身不再接收指针事件。
        shell_style = rule_body("#selkies-bottom-action-dock-shell[data-collapsed='1']")
        self.assertIn("pointer-events:none", shell_style)
        self.assertRegex(shell_style, r"width:\s*\d+px")

        # 折叠后工具栏本体退出交互，避免折叠区域仍可点到底部按钮。
        dock_style = rule_body(
            "#selkies-bottom-action-dock-shell[data-collapsed='1'] #selkies-bottom-action-dock"
        )
        self.assertIn("pointer-events:none", dock_style)

        # 只有展开按钮在折叠态恢复可见与可点击。
        toggle_style = rule_body(
            "#selkies-bottom-action-dock-shell[data-collapsed='1'] #selkies-bottom-dock-collapsed-toggle"
        )
        self.assertIn("opacity:1", toggle_style)
        self.assertIn("pointer-events:auto", toggle_style)


if __name__ == "__main__":
    unittest.main()
