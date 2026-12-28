"""A QQ category can open without selecting a recent-contact row."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_aggregate_index as fixture
from test_aggregate_native_qq import EmbeddedQQTree
from aggregate_accessibility import AccessibleChats, _SHOWING
from aggregate_session import AggregateSession
from aggregate_windows import AggregateWindows


class PageTree(EmbeddedQQTree):
    def __init__(self):
        super().__init__(has_conversations=True)
        self.entry = self.row_paths[7]
        self.labels[self.entry] = "群助手\n2024/12/12 09:12\n预览 7"
        self.classes = {}
        self.visible = set()

    def show_page(self, title="群助手", parent="/document"):
        self.nodes[parent].append("/page")
        self.nodes["/page"] = ["/header"]
        self.roles["/header"] = "heading"
        self.labels["/header"] = title
        self.rects["/page"] = (236, 32, 744, 688)
        self.rects["/header"] = (258, 46, 120, 28)
        self.visible.update(("/page", "/header"))

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if method == "GetState" and path in self.visible:
            return [_SHOWING]
        if method == "GetAttributes" and path in self.classes:
            return {"class": self.classes[path], "tag": "div"}
        return super().call(path, iface, method, signature, args, name=name)


class QQPageTests(unittest.TestCase):
    def setUp(self):
        self.tree = PageTree()
        self.windows = Mock()
        self.snapshot = dict(width=980, height=720, available=["qq"], active="qq", active_id=33,
                             frames={"qq": fixture.FRAME_RECT}, pids={"qq": fixture.PID}, xids={"qq": 33})
        self.windows.inspect.side_effect = self.snapshot.copy
        self.windows.apply.side_effect = lambda *args, **kwargs: self.snapshot.copy()
        self.provider = AccessibleChats()
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.mode._nested_groups = True  # Exercise the optional nested navigation path.
        self.mode._observe(self.snapshot)
        self.source = self.mode._chats.sources["qq"]
        self.enterContext(patch.object(self.provider, "_tree", return_value=self.tree))
        self.scan = self.enterContext(patch.object(self.mode, "_request_scan"))
        self.focus = self.enterContext(patch.object(self.tree, "focus_composer", create=True))
        self.ack = self.enterContext(patch.object(self.source, "acknowledge"))
        self.click = self.enterContext(patch("aggregate_accessibility._click", side_effect=self.dispatch))
        self.after_click = self.tree.show_page

    def dispatch(self, pid, point, recheck):
        if pid != fixture.PID or not recheck() or self.tree.item_at(*point) != self.tree.entry:
            return False
        self.after_click()
        return True

    def open(self, seq=1):
        read = self.provider.scan("qq", fixture.PID)
        self.source.replace("qq", read, fixture.FRAME_RECT, {})
        self.mode._observe(self.snapshot)
        self.token = self.source.rows[fixture.OWNER + self.tree.entry]["id"]
        return self.mode.command(dict(action="open", id=self.token, viewer="v" * 16, seq=seq, focus_input=True))

    def test_native_header_without_child_list(self):
        self.mode._nested_groups = False
        result = self.open()
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["aggregate"]["native"], "qq")
        self.click.assert_called_once()
        self.ack.assert_not_called()

    def test_group_assistant_opened_without_a_selected_row(self):
        result = self.open()
        self.click.assert_called_once()
        self.assertTrue(result["ok"], result["error"])
        self.assertTrue(result["opened_page"])
        self.assertEqual(result["aggregate"]["active_conversation"], "")
        self.ack.assert_not_called()
        self.focus.assert_not_called()
        self.scan.assert_not_called()
        self.assertIsNone(self.mode.drop_target(self.token))
        self.assertFalse(self.tree.distractor_reads)

    def test_delayed_category_header_after_list_is_unmounted(self):
        self.tree.labels[self.tree.entry] = "群通知\n10:12\n新动态"
        def unmount():
            self.tree.nodes["/recent/wrapper"].clear()
            self.tree.nodes.pop(self.tree.listing)
            self.tree.roles.pop(self.tree.entry)
            self.tree.labels.pop(self.tree.entry)

        self.after_click = unmount
        visible = self.tree.qq_page_visible
        checks = []

        def animate(*args):
            checks.append(True)
            if len(checks) == 3:
                self.tree.show_page("群通知（2）")
                self.tree.classes["/page"] = "group-notice__header"
                self.tree.roles["/header"] = "static text"
            return visible(*args)

        with patch.object(self.tree, "qq_page_visible", side_effect=animate):
            result = self.open()
        self.assertTrue(result.get("opened_page"), result)
        self.click.assert_called_once()
        self.focus.assert_not_called()
        self.ack.assert_not_called()
        self.assertIsNone(self.mode.drop_target(self.token))

    def test_header_must_be_visible_in_the_right_pane_and_outside_other_content(self):
        tree = self.tree
        tree.name = fixture.OWNER
        def visible():
            return tree.qq_page_visible(tree.listing, fixture.FRAME, 236, "群助手")
        tree.show_page("群助手（12）")
        self.assertTrue(visible())
        tree.roles["/header"] = "static text"
        with patch.object(tree, "label", wraps=tree.label) as label:
            self.assertFalse(visible())
            label.assert_not_called()
        tree.classes["/header"] = "group-assistant__title"
        self.assertTrue(visible())
        tree.roles["/header"] = "heading"
        tree.classes.clear()
        tree.visible.remove("/header")
        self.assertFalse(visible())
        tree.visible.add("/header")
        tree.labels["/header"] = "群助手的聊天"
        self.assertFalse(visible())
        tree.labels["/header"] = "群助手"
        for bounds in [(60, 40, 120, 28), (300, 230, 120, 28), (920, 40, 120, 28)]:
            tree.rects["/header"] = bounds
            self.assertFalse(visible())
        tree.rects["/header"] = (258, 46, 120, 28)
        for role in ("list", "log", "dialog", "text", "entry", "embedded", "frame"):
            with self.subTest(role=role):
                tree.roles["/page"] = role
                with patch.object(tree, "label", wraps=tree.label) as label:
                    self.assertFalse(visible())
                    label.assert_not_called()
        self.assertFalse(tree.distractor_reads)

    def test_existing_page_or_ignored_click_is_not_fresh_confirmation(self):
        self.tree.show_page()
        self.after_click = lambda: None
        result = self.open()
        self.assertEqual(result["error"], "open_failed")
        self.assertNotIn("opened_page", result)
        self.click.assert_called_once()
        self.scan.assert_called_once()
        self.ack.assert_not_called()
        self.focus.assert_not_called()

    def test_failed_click_does_not_accept_a_different_header(self):
        self.after_click = lambda: self.tree.show_page("群通知")
        result = self.open()
        self.assertEqual(result["error"], "open_failed")
        self.click.assert_called_once()
        self.ack.assert_not_called()
        self.focus.assert_not_called()

    def test_a_modal_appearing_over_the_new_header_still_blocks_confirmation(self):
        def dialog():
            self.tree.show_page()
            self.snapshot.update(active="other", active_id=54, blocking=True, overlay=(100, 80, 500, 300))
        self.after_click = dialog
        result = self.open()
        self.assertEqual(result["error"], "open_failed")
        self.assertNotIn("opened_page", result)
        self.ack.assert_not_called()
        self.focus.assert_not_called()

    def test_a_real_chat_named_group_assistant_can_still_be_selected(self):
        self.after_click = lambda: setattr(self.tree, "selected_path", self.tree.entry)
        result = self.open()
        self.assertTrue(result["ok"], result["error"])
        self.assertNotIn("opened_page", result)
        self.assertEqual(result["aggregate"]["active_conversation"], self.token)
        self.click.assert_called_once()
        self.focus.assert_called_once()
        self.ack.assert_called_once()

    def test_repeat_is_idempotent_but_previous_highlight_must_really_reopen(self):
        self.assertTrue(self.open().get("opened_page"))
        self.assertTrue(self.open(2).get("opened_page"))
        self.click.assert_called_once()
        self.ack.assert_not_called()
        self.tree.entry = self.tree.selected_path
        self.after_click = lambda: self.tree.nodes["/document"].remove("/page")
        result = self.open(3)
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["aggregate"]["active_conversation"], self.token)
        self.assertEqual(self.click.call_count, 2)
        self.focus.assert_called_once()
        self.ack.assert_called_once()

    def test_same_name_rows_do_not_confirm_a_page_by_title(self):
        self.tree.labels[self.tree.row_paths[0]] = "群助手\n09:10\n另一个会话"
        with patch.object(self.tree, "qq_page_visible") as visible:
            result = self.open()
            visible.assert_not_called()
        self.assertEqual(result["error"], "open_failed")
        self.click.assert_called_once()
        self.ack.assert_not_called()

    def test_regular_chats_and_passive_scans_never_search_for_a_page(self):
        self.tree.entry = self.tree.row_paths[8]
        self.after_click = lambda: setattr(self.tree, "selected_path", self.tree.entry)
        with patch.object(self.tree, "qq_page_visible") as visible:
            result = self.open()
            visible.assert_not_called()
        self.assertTrue(result["ok"], result["error"])
        self.focus.assert_called_once()

    def test_slow_header_check_cannot_confirm_a_chat_behind_a_page(self):
        self.assertTrue(self.open().get("opened_page"))
        self.after_click = lambda: None
        with patch.object(self.tree, "_qq_heading", side_effect=TimeoutError):
            prior = self.tree.selected_path
            self.tree.selected_path = self.tree.entry
            self.assertEqual(self.open(2)["error"], "open_failed")
            self.tree.entry = self.tree.selected_path = prior
            self.assertEqual(self.open(3)["error"], "open_failed")
        self.assertIsNone(self.mode.drop_target(self.token))
        self.focus.assert_not_called()
        self.ack.assert_not_called()

    def test_page_does_not_override_a_newer_intent(self):
        def cancel():
            self.tree.show_page()
            self.mode.command(dict(action="cancel_open", id=self.token, viewer="v" * 16, seq=1))
        self.after_click = cancel
        result = self.open()
        self.assertEqual(result["error"], "interrupted")
        self.assertNotIn("opened_page", result)
        self.click.assert_called_once()
        self.ack.assert_not_called()
        self.focus.assert_not_called()

    def test_confirmation_requires_the_same_foreground_qq_window(self):
        def switch_owner():
            self.tree.show_page()
            self.snapshot.update(active_id=77, xids={"qq": 77})
        self.after_click = switch_owner
        result = self.open()
        self.assertEqual(result["error"], "open_failed")
        self.assertNotIn("opened_page", result)
        self.assertIsNone(self.mode.drop_target(self.token))
        self.ack.assert_not_called()
        self.focus.assert_not_called()

    def test_independent_page_stays_in_front_without_layout_or_input(self):
        def popup():
            self.snapshot.update(active="other", active_id=67, overlay=(100, 80, 450, 620))
            self.windows.apply.reset_mock()

        self.after_click = popup
        with patch.object(type(self.windows), "qq_page_window", create=True, return_value=67) as page:
            result = self.open()
            page.assert_called_once_with((fixture.PID, 33), "群助手")
        self.assertTrue(result.get("opened_page"))
        self.assertEqual(result["aggregate"]["active"], "other")
        self.windows.apply.assert_not_called()
        self.focus.assert_not_called()
        self.ack.assert_not_called()
        self.assertIsNone(self.mode.drop_target(self.token))

    def test_auxiliary_window_requires_exact_title_owner_and_normal_role(self):
        windows = AggregateWindows()
        windows._root = Mock()
        windows._conn = Mock()
        front = windows._conn.create_resource_object.return_value
        front.get_attributes.return_value = SimpleNamespace(map_state=2, override_redirect=False)
        front.get_wm_class.return_value = ("QQ",)
        front.get_wm_transient_for.return_value = None
        props = {"_NET_ACTIVE_WINDOW": [67], "_NET_WM_PID": [fixture.PID],
                 "_NET_WM_NAME": "群助手 (3)", "_NET_WM_WINDOW_TYPE": ["_NET_WM_WINDOW_TYPE_NORMAL"]}
        windows._atom = lambda name: name
        windows._prop = lambda win, name: props.get(name, ())
        xlib = SimpleNamespace(X=SimpleNamespace(IsViewable=2), error=SimpleNamespace(BadWindow=RuntimeError))
        def active():
            return windows.qq_page_window((fixture.PID, 33), "群助手")
        with patch.dict("sys.modules", Xlib=xlib):
            self.assertEqual(active(), 67)
            for key, value in (("_NET_ACTIVE_WINDOW", [33]), ("_NET_WM_PID", [99]),
                               ("_NET_WM_NAME", "群助手截图"), ("WM_WINDOW_ROLE", b"image-viewer"),
                               ("_NET_WM_WINDOW_TYPE", ["_NET_WM_WINDOW_TYPE_DIALOG"]),
                               ("_NET_WM_STATE", ["_NET_WM_STATE_MODAL"])):
                with self.subTest(key=key), patch.dict(props, {key: value}):
                    self.assertFalse(active())
            front.get_wm_transient_for.return_value = windows._root
            self.assertFalse(active())
