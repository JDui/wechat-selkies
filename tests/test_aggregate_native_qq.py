"""Regression coverage for native conversation metadata on synthetic rows only."""

from contextlib import nullcontext
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_aggregate_index as atspi
import test_aggregate_session as session
from aggregate_accessibility import AccessibleChats, _ROOT
from aggregate_index import ChatIndex, Source
from aggregate_labels import parse_row
from aggregate_session import AggregateSession
from aggregate_windows import AggregateWindows


def row(key, title, clock, *, preview="最新消息", **extra):
    return {"key": key, "label": f"{title}\n{preview}\n2024/12/12 {clock}", **extra}


def replace(source, app, rows, *, avatars=None):
    source.replace(app, {"status": "ready", "rows": rows, "list_rect": atspi.LIST_RECT},
                   atspi.FRAME_RECT, avatars or {})


class NativeConversationMetadataTests(unittest.TestCase):
    def setUp(self):
        self.index = ChatIndex()
        self.index.reconcile({"available": ["wechat", "qq"], "pids": {"wechat": 11, "qq": 22}})

    def conversations(self):
        return self.index.view("qq")["conversations"]

    def test_explicit_pin_markers_sort_globally_ahead_of_newer_unpinned_rows(self):
        replace(self.index.sources["qq"], "qq", [
            row("qq-new", "QQ 最新", "12:00", preview="请把会议记录置顶"),
            row("qq-top", "QQ 置顶", "09:00", pinned=True),
        ])
        replace(self.index.sources["wechat"], "wechat", [
            {"key": "wx-top", "label": "微信置顶会话\n已置顶\n消息预览\n2024/12/12 10:00"},
            row("wx-new", "微信最新", "11:00"),
        ])
        chats = self.conversations()
        self.assertEqual([(chat["title"], chat["pinned"]) for chat in chats], [
            ("微信置顶会话", True), ("QQ 置顶", True), ("QQ 最新", False), ("微信最新", False),
        ])
        self.assertEqual(chats[0]["preview"], "消息预览")

    def test_conversation_name_and_explicit_message_preview_are_not_pin_badges(self):
        for app in ("wechat", "qq"):
            with self.subTest(app=app):
                nickname = parse_row(app, row("nickname", "已置顶", "10:00"))
                preview = parse_row(app, {
                    "key": "preview", "label": "普通联系人\n已置顶\n2024/12/12 10:00",
                    "preview": "已置顶",
                })
                self.assertFalse(nickname["pinned"])
                self.assertFalse(preview["pinned"])
                self.assertEqual(preview["preview"], "已置顶")

    def test_unpinning_reorders_live_slots_without_changing_backfill_ids(self):
        source = self.index.sources["qq"]
        earlier = row("slot-0", "同名", "09:00", preview="旧消息", pinned=True, position=1, set_size=3)
        latest = row("slot-1", "同名", "11:00", preview="新消息", position=2, set_size=3)
        older = row("slot-0", "离屏", "10:00", preview="中间消息", position=3, set_size=3)
        replace(source, "qq", [earlier, latest])
        paging_earlier = {key: value for key, value in earlier.items() if key != "pinned"}
        self.assertTrue(source.remember("qq", [paging_earlier, latest, older]))
        before = self.conversations()
        self.assertEqual([chat["preview"] for chat in before], ["旧消息", "新消息", "中间消息"])
        ids = {chat["preview"]: chat["id"] for chat in before}

        replace(source, "qq", [
            {**latest, "key": "slot-0", "position": 1},
            {**earlier, "key": "slot-1", "position": 2, "pinned": False},
        ])
        after = self.conversations()
        self.assertEqual([chat["preview"] for chat in after], ["新消息", "中间消息", "旧消息"])
        self.assertEqual({chat["preview"]: chat["id"] for chat in after}, ids)
        self.assertFalse(after[-1]["pinned"])
        self.assertTrue(after[1]["supplemental"])

    def test_avatar_reuse_requires_the_same_slot_position_and_fingerprint(self):
        for change in ({"key": "other-slot"}, {"position": 3},
                       {"label": "同名\n不同预览\n2024/12/12 10:00"}):
            with self.subTest(change=change):
                source = Source((22, 0))
                original = row("slot", "同名", "10:00", position=1, set_size=3)
                replace(source, "qq", [original], avatars={"slot": "synthetic-avatar"})
                replace(source, "qq", [original])
                self.assertEqual(list(source.entries())[0]["avatar"], "synthetic-avatar")
                replace(source, "qq", [{**original, **change}])
                self.assertNotIn("avatar", list(source.entries())[0])

    def test_verified_qq_preview_change_reuses_only_the_same_unique_mounted_contact(self):
        source = self.index.sources["qq"]
        def scan(title="乙", preview="旧", image=None, handle="list"):
            rows = [row("a", "甲", "09:01", preview=preview), row("b", title, "09:02")]
            source.replace("qq", {"handle": handle, "status": "ready", "rows": rows,
                                  "list_rect": atspi.LIST_RECT}, atspi.FRAME_RECT,
                           {"a": image} if image else {})
            return source.rows["a"].get("avatar")
        self.assertEqual(scan(image="first"), "first")
        self.assertEqual(scan(preview="新"), "first")
        self.assertEqual(scan(preview="更新", image="second"), "second")
        self.assertEqual(scan(preview="更新 2"), "second")
        self.assertIsNone(scan(preview="更新 3", handle="new-list"))
        self.assertEqual(scan("甲", image="different"), "different")
        self.assertIsNone(scan("甲", preview="同名且内容改变"))

    def test_wechat_portrait_survives_message_update_only_with_a_stable_neighbour(self):
        source = self.index.sources["wechat"]

        def scan(preview, neighbour, images):
            rows = [row("a", "甲", "10:20", preview=preview, position=1),
                    row("b", neighbour, "10:19", position=2)]
            source.replace("wechat", {"handle": "list", "status": "ready", "rows": rows,
                                      "list_rect": atspi.LIST_RECT}, atspi.FRAME_RECT, images)
            return source.rows["a"].get("avatar")

        self.assertEqual(scan("旧消息", "乙", {"a": "verified"}), "verified")
        self.assertEqual(scan("新消息", "乙", {}), "verified")
        self.assertIsNone(scan("另一条", "甲", {}))

    def test_qq_slot_shift_keeps_verified_neighbouring_portraits_only(self):
        source = self.index.sources["qq"]

        def scan(titles, images):
            rows = [row(str(i), title, "10:20", position=i + 1) for i, title in enumerate(titles)]
            source.replace("qq", {"handle": "list", "status": "ready", "rows": rows,
                                  "list_rect": atspi.LIST_RECT}, atspi.FRAME_RECT, images)

        scan("甲乙丙丁", {"0": "a", "1": "b", "2": "c", "3": "d"})
        old = source.rows["0"]["id"]
        scan("新甲乙丁", {})
        self.assertEqual([item.get("avatar") for item in source.rows.values()], [None, "a", "b", "d"])
        self.assertNotEqual(source.rows["1"]["id"], old)
        # Both occurrences of 甲 now occupy new slots. Its neighbour
        # cannot establish continuity either, because 甲 is ambiguous.
        scan("甲乙甲新", {})
        self.assertFalse(any(item.get("avatar") for item in source.rows.values()))

    def test_read_receipt_expires_on_native_zero_new_count_or_new_preview(self):
        source = self.index.sources["wechat"]
        def scan(count, preview="消息"):
            prefix = f"[{count}条]" if count else ""
            replace(source, "wechat", [row("slot", "甲", "09:01", preview=prefix + preview)])
            return self.conversations()[0]["unread"]
        self.assertEqual(scan(3), 3)
        source.acknowledge(source.rows["slot"])
        self.assertEqual(scan(3), 0)
        self.assertEqual(scan(2), 0)
        self.assertEqual(scan(3), 3)
        source.acknowledge(source.rows["slot"])
        self.assertEqual(scan(1, "另一条消息"), 1)
        source.acknowledge(source.rows["slot"])
        self.assertEqual(scan(0, "另一条消息"), 0)
        self.assertEqual(scan(1, "另一条消息"), 1)


class NestedQQTree(atspi.FakeTree):
    def __init__(self, *, left):
        super().__init__({
            "/one": "甲\n2024/12/12 09:12\n甲的预览",
            "/two": "乙\n2024/12/12 09:13\n乙的预览",
            "/body-text": "Synthetic chat body",
        })
        self.nodes = {
            _ROOT: [atspi.FRAME],
            atspi.FRAME: ["/right", "/shell"],
            "/right": ["/body"],
            "/body": ["/body-text"],
            "/shell": ["/nav"],
            "/nav": ["/contacts"] if left else [],
            "/contacts": ["/one", "/two"],
        }
        self.body_text_read = False

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if method == "GetChildren" and name != "org.a11y.atspi.Registry":
            return [(atspi.OWNER, child) for child in self.nodes.get(path, ())]
        if method == "GetRoleName":
            return {atspi.FRAME: "frame", "/right": "list", "/body": "document web",
                    "/body-text": "static text"}.get(path, "grouping")
        if method == "GetAttributes":
            if path in ("/one", "/two"):
                return {"class": "recent-contact-item", "tag": "div"}
            if path in ("/right", "/body"):
                return {"class": "chat-list", "tag": "div"}
            return {}
        if method == "GetExtents":
            return {
                atspi.FRAME: atspi.FRAME_RECT,
                "/right": (450, 45, 500, 610), "/body": (450, 80, 490, 500),
                "/shell": (0, 0, 950, 700), "/nav": (35, 38, 280, 630),
                "/contacts": atspi.LIST_RECT,
                "/one": (60, 50, 230, 48), "/two": (60, 98, 230, 48),
            }.get(path)
        return super().call(path, iface, method, signature, args, name=name)

    def prop(self, path, field):
        if field == "Name":
            if path == "/body-text":
                self.body_text_read = True
            return {atspi.FRAME: "QQ", "/right": "Chat List"}.get(path, self.labels.get(path))
        if field == "Parent":
            return next(((atspi.OWNER, parent) for parent, children in self.nodes.items()
                         if path in children), None)
        if field == "ChildCount":
            return len(self.nodes.get(path, ()))
        return None


class EmbeddedQQTree(atspi.FakeTree):
    listing = "/recent/wrapper/list"
    row_paths = tuple(f"/contact/{index}" for index in range(20))
    list_class = "q-scroll-view scroll-view--hidden recent-contact-list recent-contact-default-x-list"
    list_rect = (56, 40, 180, 600)

    def __init__(self, *, has_conversations):
        super().__init__({
            path: f"联系人 {index}\n2024/12/12 09:12\n预览 {index}"
            for index, path in enumerate(self.row_paths)
        })
        self.nodes = {
            _ROOT: [atspi.FRAME],
            atspi.FRAME: ["/outer"],
            "/outer": ["/inner"],
            "/inner": ["/document"],
            "/document": ["/right", "/bare", "/other", "/section"],
            "/section": ["/section/inner"],
            "/section/inner": ["/recent"] if has_conversations else [],
            "/recent": ["/recent/wrapper"],
            "/recent/wrapper": [self.listing],
            self.listing: self.row_paths,
            "/right": ["/right/content"],
            "/bare": ["/bare/contact-a", "/bare/contact-b"],
            "/other": ["/other/wrapper"],
            "/other/wrapper": ["/other/list"],
            "/other/list": ["/other/content"],
        }
        self.tempting_rows = {"/right/content", "/bare/contact-a", "/bare/contact-b", "/other/content"}
        self.roles = {
            atspi.FRAME: "frame", "/outer": "panel", "/inner": "panel", "/document": "document web",
            self.listing: "embedded", "/right": "embedded", "/bare": "embedded",
            "/other/list": "embedded", **dict.fromkeys(self.row_paths, "panel"),
            **dict.fromkeys(self.tempting_rows, "panel"),
        }
        self.rects = {
            atspi.FRAME: atspi.FRAME_RECT, self.listing: self.list_rect,
            "/recent": (45, 20, 210, 640), "/recent/wrapper": (54, 40, 184, 600),
            "/right": (400, 40, 500, 600), "/bare": (56, 40, 180, 600),
            "/other/list": (56, 40, 180, 600),
        }
        self.rects.update({path: (56, 40 + index * 30, 180, 30)
                           for index, path in enumerate(self.row_paths)})
        self.selected_path = self.row_paths[2]
        self.distractor_reads = []

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if method == "GetChildren" and name != "org.a11y.atspi.Registry":
            return [(atspi.OWNER, child) for child in self.nodes.get(path, ())]
        if method == "GetRoleName":
            return self.roles.get(path, "section")
        if method == "GetAttributes":
            if path in self.row_paths:
                index = self.row_paths.index(path)
                classes = "recent-contact-item"
                if index == 0:
                    classes += " recent-contact-item--top"
                if path == self.selected_path:
                    classes += " recent-contact-item--selected"
                return {"class": classes, "tag": "div", "setsize": "150", "posinset": str(index + 1)}
            classes = {
                "/recent": "recent-contact", "/recent/wrapper": "list-wrapper",
                self.listing: self.list_class, "/right": self.list_class,
                "/other/list": "q-scroll-view scroll-view--hidden file-list",
            }
            if path in classes or path in self.tempting_rows:
                return {"class": classes.get(path, "recent-contact-item"), "tag": "div"}
            return {}
        if method == "GetExtents":
            return self.rects.get(path)
        if method == "GetState" and path in self.row_paths:
            return [1 << 25]  # SHOWING
        if method == "GetAccessibleAtPoint" and path == self.listing:
            x, y, _ = args
            item = self.item_at(x, y)
            return (atspi.OWNER, item) if item else None
        return super().call(path, iface, method, signature, args, name=name)

    def prop(self, path, field):
        if field == "Name":
            if path in self.tempting_rows:
                self.distractor_reads.append(path)
                return "合成非会话文本"
            return "QQ" if path == atspi.FRAME else self.labels.get(path)
        if field == "Parent":
            return next(((atspi.OWNER, parent) for parent, children in self.nodes.items()
                         if path in children), None)
        if field == "ChildCount":
            return len(self.nodes.get(path, ()))
        return None

    def item_at(self, x, y):
        left, top, width, height = self.list_rect
        if left <= x < left + width and top <= y < top + height:
            return self.row_paths[(y - top) // 30]
        return None


class NativeQQNavigationTests(unittest.TestCase):
    def scan(self, tree):
        provider = AccessibleChats()
        with patch.object(provider, "_tree", return_value=tree):
            return provider.scan("qq", atspi.PID)

    def test_only_the_left_nested_contact_list_is_recognized(self):
        for left in (True, False):
            with self.subTest(left=left):
                tree = NestedQQTree(left=left)
                scan = self.scan(tree)
                self.assertFalse(tree.body_text_read)
                if left:
                    self.assertEqual([parse_row("qq", row)["title"] for row in scan["rows"]],
                                     ["甲", "乙"])
                    self.assertEqual(scan["list_rect"], atspi.LIST_RECT)
                else:
                    self.assertEqual(scan["status"], "no_list")
                    self.assertEqual(scan["rows"], [])

    def test_same_pid_host_root_does_not_hide_renderer_conversations(self):
        host = ":1.9"
        tree = NestedQQTree(left=True)
        original_call = tree.call

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetConnectionUnixProcessID" and args == (host,):
                return atspi.PID
            if method == "GetChildren":
                if name == "org.a11y.atspi.Registry":
                    return [(host, _ROOT), (atspi.OWNER, _ROOT)]
                if tree.name == host:
                    return [(host, atspi.FRAME)] if path == _ROOT else []
            return original_call(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            scan = self.scan(tree)
        self.assertEqual(scan["handle"][0], atspi.OWNER)
        self.assertEqual([parse_row("qq", row)["title"] for row in scan["rows"]], ["甲", "乙"])

    def test_rows_in_an_explicit_pin_group_inherit_pin_state(self):
        tree = NestedQQTree(left=True)
        tree.nodes["/contacts"] = ["/pins", "/two"]
        tree.nodes["/pins"] = ["/one"]
        original_call = tree.call

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetAttributes":
                if path == "/contacts":
                    return {"class": "recent-contact-list"}
                if path == "/pins":
                    return {"class": "pinned-group"}
            return original_call(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            scan = self.scan(tree)
        chats = [parse_row("qq", raw) for raw in scan["rows"]]
        self.assertEqual({chat["title"]: chat["pinned"] for chat in chats},
                         {"甲": True, "乙": False})

    def test_reads_embedded_virtual_list_and_clicks_only_the_verified_contact(self):
        tree = EmbeddedQQTree(has_conversations=True)
        reader = AccessibleChats()
        with patch.object(reader, "_tree", return_value=tree):
            scan = reader.scan("qq", atspi.PID)
            self.assertEqual(scan["handle"], (atspi.OWNER, tree.listing, atspi.FRAME))
            self.assertEqual(scan["list_rect"], tree.list_rect)
            self.assertEqual(scan["status"], "partial")
            self.assertEqual(len(scan["rows"]), 20)
            self.assertEqual([item["key"] for item in scan["rows"] if item.get("pinned")],
                             [atspi.OWNER + tree.row_paths[0]])
            self.assertEqual([item["key"] for item in scan["rows"] if item["selected"]],
                             [atspi.OWNER + tree.row_paths[2]])

            wanted = tree.row_paths[7]
            key = atspi.OWNER + wanted

            def click(pid, point, recheck):
                if pid != atspi.PID or tree.item_at(*point) != wanted or not recheck():
                    return False
                tree.selected_path = wanted
                return True

            with patch("aggregate_accessibility._click", side_effect=click) as dispatch:
                self.assertTrue(reader.activate("qq", atspi.PID, key, lambda item: item["key"] == key))
            dispatch.assert_called_once()
            self.assertEqual(tree.selected_path, wanted)
            self.assertEqual(tree.distractor_reads, [])

    def test_embedded_distractors_are_not_read_as_sessions_without_the_recent_list(self):
        tree = EmbeddedQQTree(has_conversations=False)
        scan = self.scan(tree)
        self.assertEqual(scan["status"], "no_list")
        self.assertEqual(scan["rows"], [])
        self.assertEqual(tree.distractor_reads, [])

    def test_qq_nested_badge_is_scoped_to_the_count(self):
        tree = EmbeddedQQTree(has_conversations=True)
        original = tree.call
        classes = {}
        for i in (4, 5, 6):
            item = tree.row_paths[i]
            wrap, count, name, summary, text = [item + "/" + k for k in ("wrap", "count", "name", "summary", "text")]
            tree.nodes.update({item: [wrap, name, summary], wrap: [count], summary: [text]})
            tree.roles.update(dict.fromkeys((name, count, text), "static text"))
            classes.update({wrap: "q-badge" if i == 4 else "avatar", summary: "summary-main"})
            tree.labels.update({item: "123", name: "123", count: "99+" if i == 4 else "8", text: "456"})

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetAttributes" and path == tree.row_paths[6]:
                return {**original(path, iface, method, signature, args, name=name), "data-unread-count": "7"}
            if method == "GetAttributes" and path in classes:
                return {"class": classes[path]}
            return original(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            scan = self.scan(tree)
        for i, expected in ((4, 99), (5, 0), (6, 7)):
            parsed = parse_row("qq", scan["rows"][i])
            self.assertEqual((parsed["title"], parsed["preview"], parsed["unread"]), ("123", "456", expected))

    def test_qqnt_summary_subscript_counts(self):
        tree = EmbeddedQQTree(has_conversations=True)
        original = tree.call
        classes = {}
        for i, (value, style) in enumerate((("9", "q-badge__grey"), ("99+", "q-badge__grey"),
                                             ("4", ""), ("42", None))):
            item = tree.row_paths[i]
            tree.labels[item] = "示例"
            parent = item
            for n, marker in enumerate(("item__content", "item__info", "item__summary", "",
                                        "q-badge-sub q-badge-num " + style if style is not None else "",
                                        "", "")):
                child = item + "/part" + str(n)
                tree.nodes[parent] = [child]
                tree.roles[child] = "subscript" if n == 4 else "static" if n == 6 else "section"
                classes[child] = marker
                if n == 2:
                    preview = item + "/preview"
                    tree.nodes[parent].insert(0, preview)
                    tree.roles[preview] = "static"
                    tree.labels[preview] = "123"
                parent = child
            tree.labels[parent] = value

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetAttributes" and path in classes:
                return {"class": classes[path]}
            return original(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            rows = self.scan(tree)["rows"]
        for i, expected in enumerate(((9, True, False), (99, True, True), (4, False, False), (0, False, False))):
            item = parse_row("qq", rows[i])
            self.assertEqual((item["unread"], item["muted"], bool(item.get("unread_plus"))), expected)
            self.assertEqual(item["preview"], "123")

    def test_qq_dot_only_and_numeric_badges_in_summary(self):
        tree = EmbeddedQQTree(has_conversations=True)
        original = tree.call
        classes = {}
        for i, (marker, value) in enumerate((
            ("q-badge--dot", ""), ("red-dot hidden", ""), ("q-badge", ""),
            ("q-badge", "12"), ("preview", "新消息"), ("q-badge", "未读"),
        )):
            item = tree.row_paths[i]
            summary, wrap, text = (item + "/" + k for k in ("summary", "wrap", "text"))
            tree.nodes.update({item: [summary], summary: [wrap], wrap: [text] if value else []})
            tree.roles[text] = "static text"
            classes.update({summary: "summary-main", wrap: marker})
            tree.labels.update({item: "联系人", text: value})

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetAttributes" and path in classes:
                return {"class": classes[path]}
            return original(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            rows = self.scan(tree)["rows"]
        for i, (count, dot) in enumerate(((1, True), (0, False), (0, False), (12, False), (0, False), (1, True))):
            parsed = parse_row("qq", rows[i])
            self.assertEqual((parsed["unread"], bool(parsed.get("unread_dot"))), (count, dot), i)

    def test_inline_clock_and_preview_do_not_displace_the_qq_contact_name(self):
        tree = EmbeddedQQTree(has_conversations=True)
        original_call = tree.call
        classes = {}
        cases = (("08:06", "联系人甲", "16:28", True),
                 ("09:07", "联系人乙", "17:29", False),
                 ("10:08", "联系人丙", "已置顶", False))
        for index, (clock, title, preview, clock_first) in enumerate(cases, 4):
            item = tree.row_paths[index]
            content, info, name, summary = (f"{item}/{part}" for part in ("content", "info", "name", "summary"))
            time_text, name_text, preview_text = (f"{item}/{part}" for part in ("clock", "title", "preview"))
            tree.nodes.update({
                item: [content], content: [info],
                info: [time_text, name, summary] if clock_first else [name, summary, time_text],
                name: [name_text], summary: [preview_text],
            })
            tree.roles.update(dict.fromkeys((time_text, name_text, preview_text), "static text"))
            classes.update({content: "item__content", info: "item__info",
                            name: "item__name-info text-ellipsis", summary: "summary-main text-ellipsis"})
            tree.labels.update({
                item: " ".join((clock, title, preview) if clock_first else (title, preview, clock)),
                time_text: clock, name_text: title, preview_text: preview,
            })

        def call(path, iface, method, signature=None, args=(), *, name=None):
            if method == "GetAttributes" and path in classes:
                return {"class": classes[path]}
            return original_call(path, iface, method, signature, args, name=name)

        with patch.object(tree, "call", side_effect=call):
            scan = self.scan(tree)
        for index, (clock, title, preview, _) in enumerate(cases, 4):
            with self.subTest(title=title):
                parsed = parse_row("qq", scan["rows"][index])
                self.assertEqual((parsed["title"], parsed["time"], parsed["preview"], parsed["pinned"]),
                                 (title, clock, preview, False))


class FixedQQSessionTests(unittest.TestCase):
    wait_for_status = session.AggregateSessionTests.wait_for_status

    def test_fixed_qq_opens_a_verified_live_list_and_rejects_a_login_page(self):
        snapshot = {
            "width": 1280, "height": 720, "available": ["qq"], "active": "qq",
            "pids": {"qq": 22}, "frames": {"qq": session.FRAME}, "fixed": {"qq"},
        }
        windows = Mock()
        windows.inspect.side_effect = snapshot.copy
        windows.apply.side_effect = lambda *args, **kwargs: snapshot.copy()
        provider = session.FakeChats()
        native = session.accessible_row("slot", "聊天\n12:34\n预览")
        provider.rows["qq", 22] = [native]
        verified = False
        original_scan = provider.scan

        def scan(app, pid):
            result = original_scan(app, pid)
            if result["rows"] and verified:
                result["handle"] = (":1.22", "/list", "/frame")
            return result

        with patch.object(provider, "scan", side_effect=scan):
            self.mode = AggregateSession(windows, provider=provider)
            self.addCleanup(self.mode.command, {"action": "leave"})
            self.assertTrue(self.mode.command({"action": "enter"})["ok"])
            state = self.wait_for_status(lambda state: len(state["conversations"]) == 1)
            token = state["conversations"][0]["id"]
            open_chat = {"action": "open", "id": token}
            self.assertEqual(self.mode.command(open_chat)["error"], "not_ready")
            self.assertEqual(provider.activations, [])

            verified = True
            self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
            updated = self.wait_for_status(lambda state: any(
                chat["id"] != token for chat in state["conversations"]
            ))
            self.assertEqual(self.mode.command(open_chat)["error"], "conversation_gone")
            [verified_chat] = updated["conversations"]
            token = verified_chat["id"]
            open_chat = {"action": "open", "id": token}
            opened = self.mode.command(open_chat)
            self.assertTrue(opened["ok"], opened["error"])
            self.assertEqual(opened["aggregate"]["active_conversation"], token)
            self.assertEqual(provider.activations, [("qq", 22, "slot")])

            provider.rows.clear()
            self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
            login = self.wait_for_status(lambda state: state["sources"].get("qq") == "no_list")
            self.assertEqual(login["conversations"], [])
            self.assertEqual(self.mode.command(open_chat)["error"], "conversation_gone")
            self.assertEqual(provider.activations, [("qq", 22, "slot")])


class NativeWindowRestoreTests(unittest.TestCase):
    def test_restore_only_reclaims_the_dialog_focus_when_no_other_dialog_took_it(self):
        xlib = SimpleNamespace(X=SimpleNamespace(IsViewable=2),
                               error=SimpleNamespace(BadWindow=RuntimeError))
        main, dialog, new_dialog = 111, 333, 444
        for observed, refocus in (((main, main), True), ((new_dialog,), False),
                                  ((main, new_dialog), False)):
            with self.subTest(observed=observed):
                windows = AggregateWindows()
                client = SimpleNamespace(win=Mock(id=main))
                dialog_window = Mock()
                dialog_window.get_attributes.return_value.map_state = xlib.X.IsViewable
                windows._session = nullcontext
                windows._root = Mock()
                windows._conn = Mock()
                windows._conn.create_resource_object.return_value = dialog_window
                windows._old_focus = main
                windows._scan = Mock(return_value=({"active_id": dialog}, {}, None,
                                                   {"qq": client}, {main, dialog, new_dialog}))
                windows._restore_client = Mock()
                windows._first = Mock(side_effect=observed)
                windows._activate = Mock()
                with patch.dict(sys.modules, {"Xlib": xlib}):
                    windows.restore()
                if refocus:
                    windows._conn.create_resource_object.assert_called_once_with("window", dialog)
                    windows._activate.assert_called_once_with(dialog_window)
                else:
                    windows._activate.assert_not_called()
