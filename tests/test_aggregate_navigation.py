"""Exercise article return and selection without a display or a logged-in client."""
from contextlib import contextmanager
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))
from aggregate_accessibility import _Tree, AccessibleChats, _SHOWING
from aggregate_index import Source
from aggregate_labels import parse_row
from aggregate_session import AggregateSession
from aggregate_windows import AggregateWindows
import test_aggregate_index as fixture


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.app = "wechat"
        self.labels = {"/news": fixture.label("公众号"), "/work": fixture.label("协作组", "[有人@我] 新消息")}
        self.windows = Mock()
        self.snapshot = dict(width=980, height=720, available=["wechat"], active="wechat", active_id=33,
                             frames={"wechat": (10, 0, 970, 720)}, pids={"wechat": 11}, xids={"wechat": 33})
        self.windows.inspect.side_effect = self.snapshot.copy
        self.provider = AccessibleChats()
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.mode._observe(self.snapshot)
        self.source = self.mode._chats.sources[self.app]
        self.chosen = ""
        self.clicks = []
        self.enterContext(patch.object(self.provider, "_tree", side_effect=self.tree))
        self.enterContext(patch("aggregate_accessibility._click", side_effect=self.click))
        self.enterContext(patch.object(self.mode, "_request_scan"))
        self.read = self.provider.scan(self.app, 11)
        self.source.replace(self.app, self.read, fixture.FRAME_RECT, {})
        self.mode._observe(self.snapshot)
        self.token = self.source.rows[fixture.OWNER + "/work"]["id"]

    def tree(self, seconds):
        tree = fixture.FakeTree(self.labels)
        tree.belongs = lambda item, parent: parent == fixture.LIST and item in self.labels
        tree.viewport = lambda *args: fixture.LIST_RECT
        tree.selected = lambda listing, item: item == self.chosen
        original = tree.rect
        tree.rect = lambda item: (60, 110, 230, 60) if item in self.labels else original(item)
        return tree

    def click(self, pid, point, recheck):
        if not recheck():
            return False
        self.clicks.append(point)
        self.chosen = list(self.labels)[-1]
        self.labels[self.chosen] = fixture.label("协作组", "新消息")
        return True

    def open(self):
        return self.mode.command(dict(action="open", id=self.token))

    def test_article_remount_preempts_enumeration_and_only_clicks_once(self):
        self.labels = {"/new-news": self.labels["/news"], "/new-work": self.labels["/work"]}
        self.snapshot.update(active="other", active_id=45, article=True, overlay=(0, 0, 800, 600))

        def take_focus(app, **options):
            self.assertTrue(options["focus"])
            self.snapshot.update(active=app, active_id=33, article=False, overlay=None)
            return self.snapshot.copy()

        self.windows.apply.side_effect = take_focus
        # Fail immediately if activation tries to use the passive scan lock.
        self.provider._lock = None
        result = self.open()
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["aggregate"]["active_conversation"], self.token)
        self.assertEqual(len(self.clicks), 1)

    def test_stale_or_ambiguous_replacements_never_receive_an_input(self):
        first, second = self.labels.values()
        for labels in [{"/one": "Other", "/two": second},
                       {"/one": first, "/two": fixture.label("协作组", "已变化")},
                       {"/one": first, "/two": second, "/three": second}]:
            with self.subTest(paths=list(labels)):
                self.labels = labels
                self.assertFalse(self.open()["ok"])
                self.assertFalse(self.clicks)

    def test_viewer_and_modal_overlays_do_not_move(self):
        for article, blocking in [(False, False), (True, True)]:
            self.snapshot.update(active="other", active_id=55, overlay=(0, 0, 400, 420),
                                 article=article, blocking=blocking)
            self.assertEqual(self.open()["error"], "focus_failed")
        self.windows.apply.assert_not_called()
        self.assertFalse(self.clicks)

    def test_held_drag_switch_selects_without_click_or_editor_focus(self):
        create = self.tree

        def access(seconds):
            tree = create(seconds)
            original = tree.call

            def call(path, iface, method, *args, **kwargs):
                if method == "GetInterfaces":
                    return ["org.a11y.atspi.Selection"]
                if method == "GetIndexInParent":
                    return 1
                if method == "GetChildAtIndex":
                    return fixture.OWNER, "/work"
                if method == "SelectChild":
                    self.chosen = "/work"
                    return True
                if method == "GrabFocus":
                    self.fail("dwell must leave the source's drag alone")
                return original(path, iface, method, *args, **kwargs)

            tree.call = call
            tree.composer = lambda *args: ("/editor", (390, 500, 520, 120), 0)
            return tree

        with patch.object(self.provider, "_tree", side_effect=access):
            intent = SimpleNamespace(hover=True, is_set=lambda: False)
            self.assertTrue(self.mode.open_drop(self.token, intent))
            self.assertFalse(self.clicks)
            self.assertEqual(self.mode.drop_target(self.token, locate=True)["point"], [650, 560])
            self.assertFalse(self.mode.open_drop(self.source.rows[fixture.OWNER + "/news"]["id"], intent))
            self.assertFalse(self.clicks)

    def test_interrupted_click_can_settle_before_return_to_same_window(self):
        self.mode._pending_click = ((11, 33), 100)
        with patch("aggregate_session.time.monotonic", return_value=100.04), patch(
                "aggregate_session.time.sleep") as sleep:
            self.assertTrue(self.open()["ok"])
            self.assertAlmostEqual(sleep.call_args_list[0].args[0], .08)
        self.assertIsNone(self.mode._pending_click)
        self.assertEqual(len(self.clicks), 1)

    def test_table_without_child_index_selects_verified_model_row(self):
        from aggregate_accessibility import _select_drag_row, _TABLE
        tree = Mock()
        tree.supports.side_effect = lambda _, iface: iface == _TABLE
        tree.prop.return_value = 1
        tree.local.side_effect = lambda obj: obj
        tree.call.side_effect = [-1, "/work", True]
        self.assertTrue(_select_drag_row(tree, "/list", "/work", lambda: True, 3))
        tree.call.assert_called_with("/list", _TABLE, "AddRowSelection", "(i)", (2,))
        tree.call.side_effect = [-1, "/different"]
        self.assertFalse(_select_drag_row(tree, "/list", "/work", lambda: True, 3))

    def test_chromium_uses_individual_action_names_and_rejects_ancestor_or_menu(self):
        from aggregate_accessibility import _ACTION, _open_action
        tree = Mock()
        empty = [("", "", ""), ("", "", "")]
        tree.call.side_effect = [empty, "click"]
        self.assertEqual(_open_action(tree, "/work", True), 0)
        tree.call.assert_called_with("/work", _ACTION, "GetName", "(i)", (0,))
        tree.call.side_effect = [empty, "clickAncestor", "showContextMenu"]
        self.assertIsNone(_open_action(tree, "/work", True))

    def test_qt_hover_without_selection_closes_before_resolving_editor(self):
        visits = []

        @contextmanager
        def native(pid, xid, point):
            visits.append((pid, xid, point))
            self.chosen = "/work"
            try:
                yield lambda recheck: True
            finally:
                visits.append("left")

        intent = SimpleNamespace(hover=True, is_set=lambda: False, native_hover=native)
        self.assertTrue(self.mode.open_drop(self.token, intent))
        self.assertEqual(visits, [(11, 33, (175, 140)), "left"])
        self.assertFalse(self.clicks)
        self.assertTrue(self.mode.drop_target(self.token, locate=True))

    def test_held_drag_never_presses_a_row_without_selection_support(self):
        intent = SimpleNamespace(hover=True, is_set=lambda: False,
                                 activate_row=lambda *args: self.fail("a press can drag the chat card"))
        self.assertFalse(self.mode.open_drop(self.token, intent))
        self.assertFalse(self.clicks)

    def test_completed_native_drop_opens_a_cold_wechat_chat_with_button_up(self):
        intent = SimpleNamespace(hover=False, is_set=lambda: False, trace=Mock())
        self.assertEqual(self.chosen, "")
        self.assertTrue(self.mode.open_drop(self.token, intent))
        self.assertEqual(len(self.clicks), 1)
        self.assertIsNotNone(self.mode.drop_target(self.token, locate=True))
        intent.trace.assert_any_call("row-clicked")

    def test_drop_editor_hit_test_only_accepts_verified_editable_bounds(self):
        tree = _Tree(None, None, None, None)
        tree.rect = lambda p: {"frame": (0, 0, 1000, 800), "nav": (60, 0, 220, 800),
                               "edit": (312, 685, 639, 80)}.get(p)
        tree.call = Mock(side_effect=lambda path, *_: ("", "web" if path == "frame" else "edit"))
        tree.role = lambda p: "document web" if p == "web" else "section"
        tree.state = lambda p: _SHOWING | ((1 << 7) if p == "edit" else 0)
        tree.belongs = Mock(return_value=True)
        tree.label = Mock(side_effect=AssertionError("must not read the draft"))
        self.assertEqual(tree.drop_editor("qq", "nav", "frame"), (312, 685, 639, 80))
        tree.belongs.return_value = False
        self.assertIsNone(tree.drop_editor("qq", "nav", "frame"))

    def test_release_always_rechecks_the_selected_chat(self):
        self.assertTrue(self.open()["ok"])
        self.assertTrue(self.mode.drop_target(self.token))
        with patch.object(self.provider, "selected_row", return_value=None) as gui:
            self.assertIsNone(self.mode.drop_target(self.token, locate=True))
            gui.assert_called_once()

    def test_drop_requires_live_selected_row_foreground_owner_and_epoch(self):
        self.assertTrue(self.open()["ok"])
        dest = self.mode.drop_target(self.token)
        self.assertEqual(dest["pid"], 11)
        self.assertTrue(300 < dest["point"][0] < 980)
        self.chosen = "/news"
        self.assertIsNone(self.mode.drop_target(self.token))
        self.chosen = "/work"
        self.snapshot["active_id"] = 500
        self.assertIsNone(self.mode.drop_target(self.token))
        self.snapshot["active_id"] = 33
        self.mode._open_epoch += 1
        self.assertIsNone(self.mode.drop_target(self.token))

    def test_empty_torn_frame_is_bounded_and_does_not_mask_logout(self):
        transient = dict(status="partial", unstable=True, rows=[], handle=self.read["handle"])
        with patch("aggregate_index.time.monotonic", side_effect=[10, 12]):
            self.source.replace("wechat", transient, fixture.FRAME_RECT, {})
            self.assertTrue(self.source.rows)
            self.source.replace("wechat", transient, fixture.FRAME_RECT, {})
            self.assertFalse(self.source.rows)
        source = Source((11, 33))
        source.replace("wechat", self.read, fixture.FRAME_RECT, {})
        source.replace("wechat", {"status": "no_list"}, fixture.FRAME_RECT, {})
        self.assertFalse(source.rows)

    def test_article_detection_rejects_viewers_unrelated_apps_and_dialogs(self):
        windows = AggregateWindows()
        windows._atom = lambda name: name
        windows._first = lambda *args: 11
        windows._title = lambda win: "公众号文章"
        main = SimpleNamespace(key=("wechat", 33, 11))
        front = Mock()
        front.get_attributes.return_value.override_redirect = False
        for app, role, kind, expected in (
                ("wechat", b"browser", "NORMAL", True), ("WeChatAppEx", b"", "NORMAL", True),
                ("wechat", b"image-viewer", "NORMAL", False), ("Other", b"browser", "NORMAL", False),
                ("wechat", b"browser", "DIALOG", False)):
            front.get_wm_class.return_value = (app,)
            windows._prop = lambda win, name: role if name == "WM_WINDOW_ROLE" else ("_NET_WM_WINDOW_TYPE_" + kind,)
            self.assertEqual(windows._article_window(front, main), expected)

    def test_multiple_panes_must_have_one_unambiguous_active_frame(self):
        tree = fixture.FakeTree({})
        tree.state = lambda item: _SHOWING | (2 if item == "current" else 0)
        tree.role = lambda _: "frame"
        tree.children = lambda _: ["old", "current"]
        tree.rect = lambda item: {"frame": fixture.FRAME_RECT, "list": fixture.LIST_RECT}.get(item, (290, 0, 690, 720))
        tree.label = lambda item: item
        self.assertEqual(tree.wechat_pane("list", "frame"), "current")
        tree.state = lambda _: _SHOWING
        self.assertIsNone(tree.wechat_pane("list", "frame"))

    def test_group_member_suffix_only_confirms_a_unique_verified_row(self):
        tree = fixture.FakeTree({"/work": fixture.label("协作组")})
        tree.wechat_pane = lambda *_: "协作组 (7)"
        tree.items = lambda *_: iter(tree.labels)
        self.assertTrue(tree.wechat_confirm("/list", "/frame", "/work"))
        tree.labels["/another"] = fixture.label("协作组 (7)")
        self.assertFalse(tree.wechat_confirm("/list", "/frame", "/work"))

    def test_muted_status_is_distinct_from_the_preview(self):
        for meta in [{"data-muted": "1"}, {"class": "item item--muted"}, {"class": "icon-bell-off"}]:
            self.assertTrue(_Tree._row_mute(meta))
        self.assertFalse(_Tree._row_mute({"aria-muted": "false"}))
        self.assertIsNone(_Tree._row_mute({"class": "mute-button"}))
        self.assertTrue(_Tree._row_mute({}, "消息免打扰"))
        for app in ("qq", "wechat"):
            row = dict(label="团队\n10:30\n通知", parts=["免打扰已开启"])
            self.assertTrue(parse_row(app, row)["muted"])
            self.assertFalse(parse_row(app, dict(row, muted=False))["muted"])
            row = dict(label="团队\n10:30\n免打扰", preview="免打扰")
            self.assertFalse(parse_row(app, row)["muted"])
