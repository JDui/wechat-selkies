"""Release checks for snapshots, cancellation, focus and the bounded caches."""

import json
from pathlib import Path
import random
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))

from aggregate_accessibility import _COMPONENT, _SHOWING, _Tree
from aggregate_avatars import AvatarCache
from aggregate_index import ChatIndex, Source
from aggregate_session import AggregateSession
import test_aggregate_session as session
import test_aggregate_navigation as navigation


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.mode = AggregateSession()
        self.rows = [{"app": "wechat", "id": str(i), "title": "会话" + str(i), "avatar": "img"}
                     for i in range(300)]
        self.mode._publish(enabled=True, conversations=self.rows)
        self.base = str(self.mode.status()["revision"])

    def delta(self):
        return self.mode.for_viewer(self.mode.status(), self.base, True)

    def test_only_selection_and_compatible_legacy_viewers(self):
        self.mode._publish(active_conversation="9")
        result = self.delta()
        self.assertNotIn("conversations", result)
        self.assertEqual(result["delta"], {"base": int(self.base), "rows": []})
        self.assertLess(len(json.dumps(result)), 600)
        self.assertEqual(len(self.mode.for_viewer(self.mode.status(), self.base)["conversations"]), 300)

    def test_order_runs_add_remove_change_and_avatar_reversion(self):
        first = {**self.rows[0], "avatar": "new"}
        self.mode._publish(conversations=[first, *self.rows[1:]])
        changed = {**self.rows[-1], "preview": "update"}
        new = {**self.rows[3], "id": "insert"}
        self.mode._publish(conversations=[changed, self.rows[0], new, *self.rows[2:-1]])
        delta = self.delta()["delta"]
        self.assertEqual(delta["order"], [[299, 1], [0, 1], "insert", [2, 297]])
        self.assertEqual(delta["rows"], [{**changed, "avatar": True}, self.rows[0], new])
        self.assertEqual(self.rows[-1]["avatar"], "img")

    def test_expired_base_or_leave_never_replays_a_delta(self):
        for i in range(10):
            self.mode._publish(active_conversation=str(i))
        self.assertIn("conversations", self.delta())
        self.base = str(self.mode.status()["revision"])
        self.mode._publish(enabled=False, conversations=[])
        self.mode._publish(enabled=True, conversations=self.rows)
        self.assertNotIn("delta", self.delta())
        self.assertEqual(self.delta()["conversations"][0]["avatar"], "img")

    def test_bridge_negotiates_deltas_and_skips_unchanged_rows(self):
        import notification_bridge as bridge
        self.mode._publish(active_conversation="0")
        handler = Mock(path="/pull?since=0&aggregate_revision=" + self.base,
                       headers={"X-Selkies-Delta": "2", "X-Selkies-Avatar-Revision": self.base})
        with patch.object(bridge, "AGGREGATE", self.mode), patch.object(
                self.mode, "status", return_value=self.mode.status()):
            bridge.NotificationBridgeHandler.do_GET(handler)
            body = handler._send_json.call_args.args[1]
            self.assertEqual(body["aggregate"]["delta"]["base"], int(self.base))
            self.assertIn("scans", body["metrics"])
            handler.path = "/pull?aggregate_revision=" + str(self.mode.status()["revision"])
            bridge.NotificationBridgeHandler.do_GET(handler)
            self.assertIsNone(handler._send_json.call_args.args[1]["aggregate"])
            handler.headers = {}
            handler.path = "/pull"
            bridge.NotificationBridgeHandler.do_GET(handler)
            self.assertIn("conversations", handler._send_json.call_args.args[1]["aggregate"])

    def test_snapshot_does_not_block_on_native_lock(self):
        self.mode._publish(active_conversation="22")
        with self.mode._lock:
            self.assertIn("delta", self.delta())

    def test_notification_wakes_idle_wait_and_new_scan(self):
        started = threading.Event()
        with self.mode._signal:
            self.mode._idle_scans = 6
        def waiting():
            self.mode.wait_for_change(self.base, lambda: started.set() or False)
        wait = threading.Thread(target=waiting)
        wait.start()
        self.assertTrue(started.wait(1))
        self.mode.notify()
        wait.join(.4)
        self.assertFalse(wait.is_alive())
        self.mode._next_scan = float("inf")
        self.mode._request_scan({"available": [], "active": "other", "width": 980, "height": 720})
        self.assertEqual(self.mode._idle_scans, 0)

    def test_incremental_order_agrees_with_full_stable_sort(self):
        idx = ChatIndex()
        rng = random.Random(31)
        src = idx.sources["wechat"] = Source((1, 2))
        src.rows = {t["id"]: dict(t, updated_at=i % 12, pinned=i < 3, unread=0)
                    for i, t in enumerate(self.rows)}
        for n in range(60):
            token = str(rng.randrange(len(src.rows)))
            src.rows[token] = dict(src.rows[token], updated_at=n % 14, pinned=n % 10 == 1)
            src.changed[token] = n
            src.version += 1
            actual = idx.view("wechat")["conversations"]
            expected = sorted(src.rows.values(), key=lambda x: (
                not x["pinned"], -x["updated_at"], -src.changed.get(x["id"], 0)))
            self.assertEqual(actual, expected)
            src.selected = token
            self.assertIs(actual, idx.view("wechat")["conversations"])


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = f = session.AggregateSessionTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.provider.rows["qq", 22] = [
            session.accessible_row("a", "甲\n照片\n10:30"), session.accessible_row("b", "乙\n图片\n10:25")]
        f.mode.command({"action": "enter"})
        rows = f.wait_for_chats(lambda x: len(x) == 2)
        self.a, self.b = (row["id"] for row in rows)
        self.mode = f.mode

    def command(self, token, seq, action="open"):
        return self.mode.command({"action": action, "id": token, "seq": seq,
                                  "viewer": "a" * 32, "focus_input": True})

    def test_newest_intent_preempts_native_validation(self):
        started, release = threading.Event(), threading.Event()
        def block():
            started.set()
            release.wait(2)
        self.fixture.provider.before_guard = block
        result = []
        first = threading.Thread(target=lambda: result.append(self.command(self.a, 1)))
        first.start()
        self.assertTrue(started.wait(1))
        prior = self.mode._intents["a" * 32][1]
        newer = threading.Thread(target=lambda: result.append(self.command(self.b, 2)))
        newer.start()
        try:
            self.assertTrue(prior.wait(.5))
        finally:
            release.set()
            first.join(2)
            newer.join(2)
        self.assertCountEqual([r["error"] for r in result], ["interrupted", ""])
        self.assertEqual(self.fixture.provider.activations, [("qq", 22, "b")])
        self.assertEqual(self.command(self.a, 1)["error"], "interrupted")
        self.assertEqual(self.mode.status()["active_conversation"], self.b)

    def test_cancel_before_delayed_open_and_wrong_viewer(self):
        self.command(self.a, 5, "cancel_open")
        self.assertFalse(self.command(self.a, 5)["ok"])
        self.assertTrue(self.command(self.b, 6)["ok"])
        self.assertEqual(self.fixture.provider.activations, [("qq", 22, "b")])

    def test_article_return_large_remount_reads_neighbours_only(self):
        f = navigation.NavigationTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.labels = {**{"/extra" + str(i): navigation.fixture.label(str(i)) for i in range(47)},
                    **f.labels}
        f.labels = {"/other" + key: value for key, value in f.labels.items()}
        with patch.object(_Tree, "row", autospec=True, side_effect=_Tree.row) as reads:
            self.assertTrue(f.open()["ok"])
            self.assertLessEqual(reads.call_count, 6)
        self.assertEqual(len(f.clicks), 1)


class FocusAndCacheTests(unittest.TestCase):
    def test_focus_is_unique_verified_and_does_not_read_input(self):
        for app in ("qq", "wechat"):
            tree = _Tree(None, None, None, None)
            tree._wechat_frame = Mock(return_value=None)
            tree.role = lambda p: "frame" if p == "frame" else "entry"
            tree.state = lambda p: _SHOWING | (1 << 7)
            tree.rect = lambda p: {"frame": (0, 0, 1000, 800), "nav": (60, 0, 220, 800),
                                   "search": (70, 12, 160, 30)}.get(p, (300, 622, 670, 150))
            tree.belongs = Mock(return_value=True)
            tree.call = Mock()
            tree.label = Mock(side_effect=AssertionError("must not read editor content"))
            tree.children = lambda *args: ["nav", "search", "editor", "duplicate"]
            tree.focus_composer(app, "nav", "frame", lambda: True)
            tree.call.assert_not_called()
            tree.children = lambda *args: ["nav", "search", "editor"]
            tree.focus_composer(app, "nav", "frame", lambda: False)
            tree.call.assert_not_called()
            tree.focus_composer(app, "nav", "frame", lambda: True)
            tree.call.assert_called_once_with("editor", _COMPONENT, "GrabFocus")

    def test_qq_embedded_editor_ignores_a_separate_dialog(self):
        tree = _Tree(None, None, None, None)
        roles = {"frame": "frame", "page": "embedded", "popup": "dialog", "edit": "text"}
        tree.role = roles.__getitem__
        tree.state = lambda p: _SHOWING | (1 << 7)
        tree.rect = lambda p: {"frame": (0, 0, 1000, 800), "nav": (60, 0, 220, 800),
                               "page": (280, 20, 720, 780)}.get(p, (300, 622, 670, 150))
        tree.children = lambda p, limit: {"frame": ["nav", "page", "popup"], "page": ["edit"]}[p]
        tree.belongs = Mock(return_value=True)
        tree.call = Mock()
        tree.focus_composer("qq", "nav", "frame", lambda: True)
        tree.call.assert_called_once_with("edit", _COMPONENT, "GrabFocus")

    def test_stable_images_back_off_and_encoded_tier_is_bounded(self):
        cache = AvatarCache()
        for n in range(5):
            cache._remember("verified", n, "image", 0, b"pixels")
        self.assertTrue(cache._fresh("verified", cache._cache["verified"], 0, 16, False))
        self.assertFalse(cache._fresh("verified", cache._cache["verified"], 0, 16, True))
        cache.invalidate()
        self.assertFalse(cache._fresh("verified", cache._cache["verified"], cache._version, 5, False))
        for n in range(96):
            cache._remember(n, n, "img", 0, b"pixels")
        self.assertEqual(cache._warm["verified"], (4, "image", 0))
        for n in range(96, 400):
            cache._remember(n, n, "img", 0, b"pixels")
        self.assertEqual((len(cache._cache), len(cache._warm)), (96, 192))
        self.assertFalse(cache._stable)
        cache.clear()
        self.assertFalse(cache._warm)
