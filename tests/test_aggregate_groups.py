"""Nested navigation on synthetic Qt and Electron accessibility trees."""
import unittest
from unittest.mock import Mock, patch

import test_aggregate_index as fixture
from test_aggregate_qq_pages import PageTree
from aggregate_accessibility import AccessibleChats
from aggregate_groups import find_surface
from aggregate_labels import collection_names
from aggregate_session import AggregateSession


class GroupTree(PageTree):
    def __init__(self, app, title):
        super().__init__()
        self.app, self.title = app, title
        self.labels[self.entry] = fixture.label(title)
        if app == "wechat":
            self.labels[self.listing] = "Chats"
            self.roles[self.listing] = "list"
            self.roles.update(dict.fromkeys(self.row_paths, "list item"))
        self.visible.add(self.listing)
        self.rows = ["/first", "/second"]

    def prop(self, path, field):
        if field == "Name" and path == fixture.FRAME and self.app == "wechat":
            return "WeChat"
        return super().prop(path, field)

    def enter(self, *, left=False):
        self.show_page(self.title + "（2）")
        self.nodes["/page"].append("/group")
        self.nodes["/group"] = self.rows
        self.rects["/group"] = self.list_rect if left else (236, 84, 744, 610)
        if left:
            self.nodes["/recent/wrapper"].clear()
            self.nodes["/page"].append("/back")
            self.rects["/back"] = (56, 4, 40, 32)
            self.rects["/header"] = (106, 5, 115, 30)
            self.roles["/back"] = "push button"
            self.labels["/back"] = "返回"
            self.visible.add("/back")
        qq = self.app == "qq"
        self.roles["/group"] = "embedded" if qq else "list"
        self.labels["/group"] = "群列表"
        if qq:
            self.classes["/group"] = "group-assistant-list"
        self.visible.add("/group")
        x, y, w, _ = self.rects["/group"]
        for index, path in enumerate(self.rows):
            self.labels[path] = fixture.label(f"项目组 {index}", "[3条]会议")
            self.roles[path] = "panel" if qq else "list item"
            self.classes[path] = "group-assistant-item" if qq else "person"
            self.rects[path] = (x, y + index * 46, w, 46)
            self.visible.add(path)

    def leave(self):
        self.nodes["/document"].remove("/page")
        self.nodes["/recent/wrapper"] = [self.listing]
        self.nodes["/group"] = []
        self.visible.difference_update(("/page", "/header", "/group", "/back", *self.rows))


class NativeGroups(unittest.TestCase):
    def prepare(self, app="qq", title="群助手", *, left=False):
        self.app = app
        self.tree = tree = GroupTree(app, title)
        self.windows = Mock()
        self.snapshot = dict(width=980, height=720, available=[app], active=app, active_id=33,
                             frames={app: fixture.FRAME_RECT}, pids={app: fixture.PID}, xids={app: 33})
        self.windows.inspect.side_effect = self.snapshot.copy
        self.windows.apply.side_effect = lambda *args, **kwargs: self.snapshot.copy()
        self.provider = AccessibleChats()
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.mode._nested_groups = True  # Exercise the optional nested navigation path.
        self.mode._observe(self.snapshot)
        self.source = self.mode._chats.sources[app]
        self.enterContext(patch.object(self.provider, "_tree", return_value=tree))
        self.scan = self.enterContext(patch.object(self.mode, "_request_scan"))
        self.focus = self.enterContext(patch.object(tree, "focus_composer"))
        self.click = self.enterContext(patch("aggregate_accessibility._click", side_effect=self.dispatch))
        self.on_parent = lambda: tree.enter(left=left)
        self.on_child = lambda path: tree.classes.update({path: "recent-contact-item is-selected"})
        read = self.provider.scan(app, fixture.PID)
        self.source.replace(app, read, fixture.FRAME_RECT, {})
        self.mode._observe(self.snapshot)
        item = self.source.rows[fixture.OWNER + tree.entry]
        self.assertTrue(item.get("collection"))
        self.token = item["id"]
        self.seq, self.inputs = 0, []

    def dispatch(self, pid, point, recheck):
        if pid != fixture.PID or not recheck():
            return False
        t = self.tree
        x, y = point
        for path in ("/back", *t.rows):
            if path in t.visible:
                l, top, w, h = t.rects[path]
                if l <= x < l + w and top <= y < top + h:
                    self.inputs.append(path)
                    if path == "/back":
                        t.leave()
                    else:
                        self.on_child(path)
                    return True
        if t.item_at(x, y) == t.entry:
            self.inputs.append(t.entry)
            self.on_parent()
            return True
        return False

    def command(self, token, action="open"):
        self.seq += 1
        return self.mode.command(dict(action=action, id=token, viewer="g" * 16, seq=self.seq, focus_input=True))

    def enter(self):
        result = self.command(self.token)
        self.assertTrue(result["ok"], result["error"])
        self.assertTrue(result.get("opened_page"))
        group = result["aggregate"].get("group")
        self.assertIsNotNone(group)
        self.assertEqual(group["parent"], self.token)
        self.assertEqual([r["title"] for r in group["rows"]], ["项目组 0", "项目组 1"])
        self.assertFalse(any("项目组" in r["title"] for r in result["aggregate"]["conversations"]))
        self.assertEqual(group["rows"][0]["unread"], 3)
        self.assertIsNone(self.mode.drop_target(self.token))
        self.focus.assert_not_called()
        return group

    def test_direct_native_collections(self):
        for app, title, left in (("qq", "群助手", False), ("wechat", "公众号", True),
                                 ("wechat", "订阅号消息", True), ("wechat", "折叠的群聊", True)):
            with self.subTest(title=title):
                self.prepare(app, title, left=left)
                self.mode._nested_groups = False
                with patch("aggregate_groups.NativeGroup.read") as reader:
                    result = self.command(self.token)
                    reader.assert_not_called()
                self.assertTrue(result["ok"], result["error"])
                self.assertTrue(result["opened_page"])
                self.assertEqual(result["aggregate"]["native"], app)
                self.assertIsNone(result["aggregate"].get("group"))
                self.assertEqual(self.inputs, [self.tree.entry])
                self.focus.assert_not_called()
                self.assertIsNone(self.mode.drop_target(self.token))
                self.assertEqual(self.command("", "resume")["aggregate"]["native"], "")

    def test_unlabelled_native_sublist_never_becomes_the_aggregate(self):
        for app, title in (("qq", "群助手"), ("wechat", "公众号")):
            with self.subTest(app=app):
                self.prepare(app, title)
                self.mode._nested_groups = False
                self.tree.selected_path = self.tree.entry
                def replace_list():
                    self.tree.enter(left=True)
                    self.tree.visible.discard("/header")
                    self.tree.labels["/header"] = ""
                self.on_parent = replace_list
                with patch("aggregate_groups.find_surface") as find, patch.object(self.tree, "qq_page_visible") as probe:
                    result = self.command(self.token)
                    find.assert_not_called()
                    probe.assert_not_called()
                self.assertEqual(self.inputs, [self.tree.entry])
                self.assertTrue(result.get("opened_page"), result["error"])
                self.assertEqual(result["aggregate"]["native"], app)
                self.assertIsNone(result["aggregate"].get("group"))
                self.focus.assert_not_called()
                self.scan.assert_not_called()

    def test_recycled_category_falls_back_to_native_without_retry(self):
        self.prepare()
        self.mode._nested_groups = False
        self.tree.labels[self.tree.entry] = fixture.label("新占位")
        result = self.command(self.token)
        self.assertTrue(result.get("native_only"), result["error"])
        self.assertNotIn("opened_page", result)
        self.assertEqual(result["aggregate"]["native"], "qq")
        self.assertFalse(self.inputs)
        self.focus.assert_not_called()
        self.scan.assert_not_called()

    def test_scope_confirmation_drop_and_return(self):
        self.prepare()
        original = self.mode._state["conversations"]
        group = self.enter()
        token = group["rows"][0]["id"]
        self.assertFalse(self.command(self.token)["ok"])
        result = self.command(token)
        self.assertTrue(result["ok"], result["error"])
        self.focus.assert_called_once()
        self.assertEqual(result["aggregate"]["active_conversation"], token)
        self.assertEqual(result["aggregate"]["group"]["rows"][0]["unread"], 0)
        self.assertEqual(group["rows"][0]["unread"], 3)
        self.assertIsNotNone(self.mode.drop_target(token))
        self.assertFalse(self.command("stale", "group_back")["ok"])
        back = self.command(group["id"], "group_back")
        self.assertTrue(back["ok"])
        self.assertIsNone(back["aggregate"]["group"])
        self.assertIs(back["aggregate"]["conversations"], original)
        self.assertIsNone(self.mode.drop_target(token))
        self.assertFalse(self.command(token)["ok"])
        self.assertEqual(self.inputs, [self.tree.entry, "/first"])
        self.assertFalse(self.tree.distractor_reads)

    def test_wechat_subscription_and_folded_chats(self):
        for title in ("公众号", "订阅号消息", "折叠的群聊", "服务号"):
            with self.subTest(title=title):
                self.prepare("wechat", title, left=True)
                group = self.enter()
                self.assertTrue(self.mode._group.surface.left)
                result = self.command(group["rows"][1]["id"])
                self.assertTrue(result["ok"], result["error"])
                self.tree.labels["/back"] = "关闭"
                self.assertFalse(self.command(group["id"], "group_back")["ok"])
                self.tree.labels["/back"] = "返回"
                back = self.command(group["id"], "group_back")
                self.assertTrue(back["ok"], back["error"])
                self.assertEqual(self.inputs, [self.tree.entry, "/second", "/back"])

    def test_refresh_recycled_slot_and_owner_change(self):
        self.prepare()
        group = self.enter()
        self.tree.labels["/first"] = fixture.label("实际对象已经变化")
        self.assertFalse(self.command(group["rows"][0]["id"])["ok"])
        refreshed = self.command(group["id"], "group_refresh")["aggregate"]["group"]
        self.assertNotEqual(group["rows"][0]["id"], refreshed["rows"][0]["id"])
        self.assertEqual(group["rows"][1]["id"], refreshed["rows"][1]["id"])
        self.snapshot["pids"]["qq"] += 1
        self.assertFalse(self.command(refreshed["rows"][0]["id"])["ok"])
        self.assertIsNone(self.mode._state["group"])
        self.assertEqual(self.inputs, [self.tree.entry])

    def test_ambiguous_children_do_not_receive_input(self):
        self.prepare()
        def page():
            self.tree.enter()
            self.tree.labels["/second"] = self.tree.labels["/first"]
        self.on_parent = page
        group = self.command(self.token)["aggregate"]["group"]
        self.assertEqual(self.command(group["rows"][0]["id"])["error"], "ambiguous")
        self.click.assert_called_once()

    def test_exclude_article_history_and_ambiguous_lists(self):
        self.prepare("wechat", "公众号")
        t = self.tree
        t.enter()
        names = collection_names("wechat", "公众号（24）")
        def find():
            return find_surface(t, fixture.FRAME, t.listing, 236, names)
        self.assertIsNotNone(find())
        for marker in ("article-list", "feed", "chat-history", "message-list"):
            t.classes["/group"] = marker
            self.assertIsNone(find())
        t.classes["/group"] = "conversation-list"
        t.nodes["/page"].append("/extra")
        t.roles["/extra"] = "list"
        t.labels["/extra"] = "群列表"
        t.visible.add("/extra")
        t.rects["/extra"] = t.rects["/group"]
        self.assertIsNone(find())
        self.assertFalse(t.distractor_reads)

    def test_ordinary_chats_never_probe_or_open_a_group(self):
        self.prepare()
        with patch("aggregate_groups.find_surface", side_effect=AssertionError) as probe:
            selected = self.source.rows[fixture.OWNER + self.tree.selected_path]
            self.assertTrue(self.command(selected["id"])["ok"])
            for _ in range(30):
                self.mode._observe(self.snapshot)
            probe.assert_not_called()
        self.click.assert_not_called()

    def test_child_replaces_page_and_next_child_gets_a_fresh_verified_slot(self):
        self.prepare()
        group = self.enter()
        def replace(path):
            self.tree.leave()
            self.tree.show_page("项目组 0")
        self.on_child = replace
        self.assertTrue(self.command(group["rows"][0]["id"])["ok"])
        def remount():
            self.tree.nodes["/document"].remove("/page")
            self.tree.rows = ["/new-slot-1", "/new-slot-2"]
            self.tree.enter()
        self.on_parent = remount
        self.on_child = lambda path: self.tree.classes.update({path: "recent-contact-item is-selected"})
        second = self.command(group["rows"][1]["id"])
        self.assertTrue(second["ok"], second["error"])
        self.assertEqual(second["aggregate"]["group"]["id"], group["id"])
        self.assertEqual(self.inputs, [self.tree.entry, "/first", self.tree.entry, "/new-slot-2"])

    def test_replacement_by_unrelated_view_never_reopens_parent(self):
        self.prepare()
        group = self.enter()
        self.assertTrue(self.command(group["rows"][0]["id"])["ok"])
        self.tree.leave()
        self.tree.show_page("其他内容")
        self.assertFalse(self.command(group["rows"][1]["id"])["ok"])
        self.assertEqual(self.inputs, [self.tree.entry, "/first"])

    def test_notification_updates_visible_group_without_idle_reads(self):
        self.prepare("wechat", "折叠的群聊", left=True)
        self.enter()
        group = self.mode._group
        with patch.object(group, "read", wraps=group.read) as reads:
            for _ in range(10):
                self.mode._next_scan = 0
                AggregateSession._request_scan(self.mode, self.snapshot)
            reads.assert_not_called()
            self.tree.labels["/first"] = fixture.label("项目组 0", "[5条]新消息")
            self.mode.notify("wechat")
            self.assertTrue(AggregateSession._request_scan(self.mode, self.snapshot).wait(2))
            self.assertEqual(reads.call_count, 1)
            self.assertEqual(self.mode._state["group"]["rows"][0]["unread"], 5)
            self.assertIn(fixture.OWNER + self.tree.entry, self.source.rows)
            self.assertNotIn(fixture.OWNER + "/first", self.source.rows)
            self.assertIsNone(self.mode._page_job)
        self.command(group.id, "group_back")

    def test_large_model_first_window_then_one_follow_up(self):
        self.prepare()
        self.tree.rows = ["/group/row" + str(i) for i in range(170)]
        first = self.command(self.token)["aggregate"]["group"]
        self.assertEqual(len(first["rows"]), 24)
        self.assertTrue(first["partial"])
        self.assertTrue(self.mode._group.pending)
        self.mode._scan_group(self.mode._group, self.mode._open_epoch)
        self.assertFalse(self.mode._group.pending)
        latest = self.mode._state["group"]
        self.assertEqual(len(latest["rows"]), 170)
        self.assertEqual(latest["rows"][:24], first["rows"])
        self.assertEqual(latest["rows"][-1]["title"], "项目组 169")

    def test_delayed_group_mount_needs_only_one_click(self):
        self.prepare()
        self.on_parent = self.tree.show_page
        calls = []
        def delayed(*args):
            calls.append(True)
            if len(calls) == 3:
                self.tree.nodes["/document"].remove("/page")
                self.tree.enter()
            return find_surface(*args)
        with patch("aggregate_groups.find_surface", side_effect=delayed):
            self.enter()
        self.assertEqual(self.inputs, [self.tree.entry])

    def test_late_scan_cannot_resurrect_closed_group(self):
        self.prepare()
        group = self.enter()
        old = self.mode._group
        epoch, data = self.mode._open_epoch, old.read()
        self.command(group["id"], "group_back")
        with patch.object(old, "read", return_value=data):
            self.mode._scan_group(old, epoch)
        self.assertIsNone(self.mode._state["group"])

    def test_delta_reuses_only_unchanged_group_for_known_base(self):
        self.prepare()
        root = str(self.mode._state["revision"])
        group = self.enter()
        initial = self.mode._state
        self.assertEqual(self.mode.for_viewer(initial, root, True)["group"], group)
        self.mode._publish(expanded=False)
        base = str(initial["revision"])
        delta = self.mode.for_viewer(self.mode._state, base, True)
        self.assertEqual(delta["group"], {"id": group["id"], "reuse": True})
        self.assertEqual(self.mode.for_viewer(self.mode._state, "1", True)["group"], group)
        self.command(group["rows"][0]["id"])
        fresh = self.mode.for_viewer(self.mode._state, base, True)
        self.assertEqual(fresh["group"]["rows"][0]["unread"], 0)
        self.command(group["id"], "group_back")
        self.assertIsNone(self.mode.for_viewer(self.mode._state, base, True)["group"])

    def test_default_selection_does_not_acknowledge_before_a_real_open(self):
        self.prepare()
        def preset():
            self.tree.enter()
            self.tree.classes["/first"] = "recent-contact-item is-selected"
        self.on_parent = preset
        group = self.enter()
        self.assertEqual(group["active"], "")
        self.assertEqual(self.mode._state["active_conversation"], "")
        self.on_child = lambda _: self.tree.labels.update({"/header": "项目组 0"})
        opened = self.command(group["rows"][0]["id"])
        self.assertTrue(opened["ok"], opened["error"])
        self.assertEqual(self.inputs, [self.tree.entry, "/first"])
        self.assertEqual(opened["aggregate"]["group"]["rows"][0]["unread"], 0)

    def test_return_cannot_click_through_an_unrelated_control(self):
        self.prepare("wechat", "公众号", left=True)
        group = self.enter()
        original = self.tree.call
        def intercept(path, iface, method, *args, **kwargs):
            if path == fixture.FRAME and method == "GetAccessibleAtPoint":
                return (fixture.OWNER, "/unrelated")
            return original(path, iface, method, *args, **kwargs)
        with patch.object(self.tree, "call", side_effect=intercept):
            result = self.command(group["id"], "group_back")
        self.assertEqual(result["error"], "group_back_failed")
        self.assertEqual(self.inputs, [self.tree.entry])
        self.assertEqual(result["aggregate"]["group"], group)

    def test_qt_separate_embedded_frame_must_align_with_native_pane(self):
        self.prepare("wechat", "订阅号")
        t = self.tree
        t.enter()
        t.nodes["/document"].remove("/page")
        t.nodes[fixture._ROOT].append("/page")
        t.roles["/page"] = "frame"
        t.labels["/page"] = t.title
        def locate():
            return find_surface(t, fixture.FRAME, t.listing, 236, ("订阅号",))
        self.assertEqual(locate().root, "/page")
        t.rects["/page"] = (112, 80, 750, 600)
        self.assertIsNone(locate())

    def test_detached_list_rejects_a_reused_slot_even_with_the_same_text(self):
        self.prepare()
        group = self.enter()
        self.tree.nodes["/document"].remove("/page")
        self.assertFalse(self.command(group["rows"][0]["id"])["ok"])
        self.assertEqual(self.inputs, [self.tree.entry])

    def test_current_group_survives_an_empty_model_and_explicit_refresh(self):
        self.prepare()
        rows, self.tree.rows = self.tree.rows, []
        group = self.command(self.token)["aggregate"]["group"]
        self.assertEqual(group["rows"], [])
        self.tree.leave()
        self.tree.rows = rows
        self.tree.enter()
        refreshed = self.command(group["id"], "group_refresh")
        self.assertTrue(refreshed["ok"], refreshed["error"])
        self.assertEqual(len(refreshed["aggregate"]["group"]["rows"]), 2)
        self.click.assert_called_once()

    def test_paused_parent_backfill_cannot_keep_group_in_fast_polling(self):
        self.prepare("wechat", "折叠的群聊", left=True)
        self.source.page["pending"] = True
        group = self.enter()
        mode = self.mode
        mode._idle_scans = 10
        mode._watch = Mock(ready=True)
        self.assertEqual(mode._quiet_period(), 12)
        self.source.interrupted_at = 1
        self.assertEqual(mode._quiet_period(), 12)
        self.assertTrue(self.command(group["id"], "group_back")["ok"])
        mode._idle_scans = 10
        self.assertEqual(mode._quiet_period(), .55)
