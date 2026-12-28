"""Exercise aggregate layout and automatic conversation routing with fake clients."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))

from aggregate_session import AggregateSession


FRAME = (300, 0, 980, 720)
CHAT_LIST = (360, 50, 230, 610)


def accessible_row(key, label):
    return {
        "key": key, "label": label, "parts": [], "selected": False,
        "rect": (360, 50, 230, 60),
    }


class FakeChats:
    def __init__(self):
        self.rows = {}
        self.activations = []
        self.before_guard = None

    def scan(self, app, pid):
        rows = self.rows.get((app, pid), [])
        return {
            "status": "ready" if rows else "no_list",
            "rows": [row.copy() for row in rows],
            "list_rect": CHAT_LIST if rows else None,
            "frame_rect": FRAME if rows else None,
        }

    def activate(self, app, pid, key, guard):
        if self.before_guard:
            self.before_guard()
        for row in self.rows.get((app, pid), []):
            if row["key"] == key and guard(row.copy()):
                self.activations.append((app, pid, key))
                for sibling in self.rows[(app, pid)]:
                    sibling["selected"] = sibling is row
                return True
        return False


class AggregateSessionTests(unittest.TestCase):
    def setUp(self):
        self.windows = Mock()
        self.snapshot = {
            "width": 1280, "height": 720, "available": ["wechat", "qq"], "active": "qq",
            "pids": {"wechat": 11, "qq": 22}, "frames": {"wechat": FRAME, "qq": FRAME},
        }
        self.windows.inspect.side_effect = self.snapshot.copy
        self.windows.apply.side_effect = self.apply_window
        self.provider = FakeChats()
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.addCleanup(self.mode.command, {"action": "leave"})

    def apply_window(self, app, *, focus, left_inset=0, native_width=0):
        if focus:
            self.snapshot["active"] = app
        return self.snapshot.copy()

    def wait_for_status(self, predicate):
        deadline = time.monotonic() + 3
        while True:
            status = self.mode.status(refresh=True)
            if predicate(status):
                return status
            if time.monotonic() >= deadline:
                self.fail(f"Aggregate mode did not publish the expected state: {status!r}")
            time.sleep(0.01)

    def wait_for_chats(self, predicate):
        return self.wait_for_status(lambda status: predicate(status["conversations"]))["conversations"]

    def assert_layout(self, app, *, focus, inset):
        call = self.windows.apply.call_args
        self.assertEqual(call.args, (app,))
        self.assertEqual(call.kwargs["focus"], focus)
        self.assertEqual(call.kwargs["left_inset"], inset)

    def test_toggle_preserves_desktop_and_never_accepts_split(self):
        self.assertFalse(self.mode.status(refresh=True)["enabled"])
        self.windows.inspect.assert_not_called()
        before = self.mode.command({"action": "enter"})["aggregate"]
        self.assertEqual(before["active"], "qq")
        self.assertFalse(self.mode.command({"action": "layout", "layout": "lr"})["ok"])
        self.assertIsNone(self.mode.desktop_focus(lambda: "desktop"))
        after = self.mode.command({"action": "focus", "app": "wechat"})["aggregate"]
        self.assertGreater(after["revision"], before["revision"])
        self.assertEqual(after["active"], "wechat")
        self.assertFalse(self.mode.command({"action": "leave"})["aggregate"]["enabled"])
        self.assertEqual(self.mode.desktop_focus(lambda: "desktop"), "desktop")
        self.windows.restore.assert_called_once_with()

    def test_resize_does_not_steal_popup_focus(self):
        self.mode.command({"action": "enter"})
        self.snapshot.update(active="other", width=720, height=1280)
        self.wait_for_status(lambda status: status["active"] == "other")
        self.assert_layout("qq", focus=False, inset=68)
        call_count = self.windows.apply.call_count
        self.mode.status(refresh=True)
        self.assertEqual(self.windows.apply.call_count, call_count)
        self.assertEqual(self.mode.active_app(), "other")

    def test_failed_restore_keeps_exit_action_available(self):
        self.mode.command({"action": "enter"})
        self.windows.restore.side_effect = [RuntimeError("X11 restarting"), None]
        result = self.mode.command({"action": "leave"})
        self.assertEqual(result["error"], "restore_failed")
        self.assertTrue(result["aggregate"]["enabled"])
        self.assertTrue(self.mode.command({"action": "leave"})["ok"])

    def test_sidebar_starts_expanded_and_can_collapse_without_focusing(self):
        self.mode.command({"action": "enter"})
        self.assert_layout("qq", focus=True, inset=300)
        result = self.mode.command({"action": "sidebar", "expanded": False})
        self.assert_layout("qq", focus=False, inset=68)
        self.assertEqual(result["aggregate"]["inset"], 68 / 1280)
        self.mode.command({"action": "sidebar", "expanded": True})
        self.assert_layout("qq", focus=False, inset=300)
        self.assertFalse(self.mode.command({"action": "sidebar", "expanded": "false"})["ok"])

    def test_automatically_merges_same_name_chats_by_displayed_time(self):
        self.provider.rows[("wechat", 11)] = [
            accessible_row("wx-1", "同名\n[2条]例会变更\n09:12"),
        ]
        self.provider.rows[("qq", 22)] = [
            accessible_row("qq-1", "同名\n10:35\n已收到\n3条未读消息"),
        ]
        self.mode.command({"action": "enter"})
        qq, wechat = self.wait_for_chats(lambda chats: len(chats) == 2)
        self.assertEqual((qq["app"], wechat["app"]), ("qq", "wechat"))
        self.assertEqual(qq["title"], "同名")
        self.assertEqual(wechat["title"], "同名")
        self.assertNotEqual(qq["id"], wechat["id"])
        self.assertEqual((qq["time"], qq["preview"], qq["unread"]), ("10:35", "已收到", 3))
        self.assertEqual((wechat["time"], wechat["preview"], wechat["unread"]),
                         ("09:12", "例会变更", 2))

        for chat in (wechat, qq):
            result = self.mode.command({"action": "open", "id": chat["id"]})
            self.assertTrue(result["ok"], result["error"])
            self.assertEqual(result["aggregate"]["active"], chat["app"])
            self.assertEqual(result["aggregate"]["active_conversation"], chat["id"])
            counts = {row["app"]: row["unread"] for row in result["aggregate"]["conversations"]}
            self.assertEqual(counts, {"wechat": 0, "qq": 3 if chat is wechat else 0})
        self.assertEqual((wechat["unread"], qq["unread"]), (2, 3))
        self.assertEqual(self.provider.activations, [("wechat", 11, "wx-1"), ("qq", 22, "qq-1")])
        state = self.mode.command({"action": "leave"})["aggregate"]
        self.assertEqual(state["conversations"], [])
        self.assertEqual(state["active_conversation"], "")

    def test_closed_client_and_rebuilt_rows_invalidate_old_id(self):
        self.provider.rows[("wechat", 11)] = [accessible_row("row-1", "会话\n09:12")]
        self.mode.command({"action": "enter"})
        [original] = self.wait_for_chats(lambda chats: len(chats) == 1)

        self.snapshot.update(available=["qq"], pids={"qq": 22}, frames={"qq": FRAME})
        self.wait_for_chats(lambda chats: not chats)

        self.snapshot.update(available=["wechat", "qq"], pids={"wechat": 33, "qq": 22},
                             frames={"wechat": FRAME, "qq": FRAME})
        self.provider.rows[("wechat", 33)] = [accessible_row("row-1", "会话\n09:12")]
        self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
        [rebuilt] = self.wait_for_chats(lambda chats: len(chats) == 1)
        self.assertNotEqual(rebuilt["id"], original["id"])

        self.windows.apply.reset_mock()
        result = self.mode.command({"action": "open", "id": original["id"]})
        self.assertEqual(result["error"], "conversation_gone")
        self.windows.apply.assert_not_called()
        self.assertEqual(self.provider.activations, [])

    def test_open_does_not_select_a_replacement_at_the_same_position(self):
        self.provider.rows[("qq", 22)] = [accessible_row("row-1", "原会话\n09:12")]
        self.mode.command({"action": "enter"})
        [original] = self.wait_for_chats(lambda chats: len(chats) == 1)

        def replace_row():
            self.provider.rows[("qq", 22)] = [accessible_row("row-1", "另一会话\n09:12")]

        self.provider.before_guard = replace_row
        result = self.mode.command({"action": "open", "id": original["id"]})
        self.assertFalse(result["ok"])
        self.assertEqual(self.provider.activations, [])
        self.assertFalse(self.provider.rows[("qq", 22)][0]["selected"])
        self.provider.before_guard = None

        self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
        [replacement] = self.wait_for_chats(lambda chats: any(
            chat["title"] == "另一会话" for chat in chats
        ))
        self.assertNotEqual(replacement["id"], original["id"])
        self.assertEqual(self.mode.command({"action": "open", "id": original["id"]})["error"],
                         "conversation_gone")
        self.assertEqual(self.provider.activations, [])

    def test_open_rejects_indistinguishable_same_app_chats(self):
        label = "同名\n09:12\n收到"
        self.provider.rows[("qq", 22)] = [
            accessible_row("row-1", label), accessible_row("row-2", label),
        ]
        self.mode.command({"action": "enter"})
        chats = self.wait_for_chats(lambda chats: len(chats) == 2)
        for chat in chats:
            result = self.mode.command({"action": "open", "id": chat["id"]})
            self.assertEqual(result["error"], "ambiguous")
        self.assertEqual(self.provider.activations, [])

    def mode_with_preference(self, preference):
        mode = AggregateSession(self.windows, provider=self.provider, preference_path=preference)
        self.addCleanup(mode.command, {"action": "leave"})
        return mode

    def preference_path(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(
            dir=os.environ.get("SELKIES_TEST_TEMP_DIR"),
        ))
        return Path(temporary) / "aggregate-mode.json"

    def test_mode_restarts_with_only_the_saved_preference_and_reflows_passively(self):
        path = self.preference_path()
        mode = self.mode_with_preference(path)
        self.assertFalse(mode.status(refresh=True)["enabled"])
        self.assertFalse(path.exists())
        self.windows.inspect.assert_not_called()

        self.assertTrue(mode.command({"action": "enter"})["ok"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"mode": "aggregate"})

        self.windows.apply.reset_mock()
        restarted = self.mode_with_preference(path)
        self.assertTrue(restarted.status()["enabled"])
        self.windows.apply.assert_not_called()
        self.assertTrue(restarted.status(refresh=True)["enabled"])
        self.assert_layout("qq", focus=False, inset=300)
        self.assertTrue(restarted.command({"action": "leave"})["ok"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"mode": "desktop"})
        self.assertFalse(self.mode_with_preference(path).status()["enabled"])

    def test_failed_mode_switches_preserve_existing_file(self):
        path = self.preference_path()
        desktop = '{ "mode": "desktop" }\n'
        path.write_text(desktop, encoding="utf-8")
        mode = self.mode_with_preference(path)

        self.windows.apply.side_effect = RuntimeError("Layout failed")
        entered = mode.command({"action": "enter"})
        self.assertFalse(entered["ok"])
        self.assertFalse(entered["aggregate"]["enabled"])
        self.assertEqual(path.read_text(encoding="utf-8"), desktop)

        self.windows.apply.side_effect = self.apply_window
        self.assertTrue(mode.command({"action": "enter"})["ok"])
        aggregate = '{ "mode": "aggregate" }\n'
        path.write_text(aggregate, encoding="utf-8")
        self.windows.restore.side_effect = RuntimeError("Restore failed")
        left = mode.command({"action": "leave"})
        self.assertFalse(left["ok"])
        self.assertTrue(left["aggregate"]["enabled"])
        self.assertEqual(path.read_text(encoding="utf-8"), aggregate)
        self.windows.restore.side_effect = None

    def test_unwritable_preference_warns_without_rolling_back_the_mode(self):
        path = self.preference_path()
        path.mkdir()
        mode = self.mode_with_preference(path)
        entered = mode.command({"action": "enter"})
        self.assertTrue(entered["ok"])
        self.assertTrue(entered["aggregate"]["enabled"])
        self.assertTrue(entered["aggregate"]["persistence_error"])
        self.assertEqual(list(path.parent.iterdir()), [path])

        path.rmdir()
        left = mode.command({"action": "leave"})
        self.assertTrue(left["ok"])
        self.assertFalse(left["aggregate"]["enabled"])
        self.assertFalse(left["aggregate"]["persistence_error"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"mode": "desktop"})


if __name__ == "__main__":
    unittest.main()
