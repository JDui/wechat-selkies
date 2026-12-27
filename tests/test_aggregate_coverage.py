"""Verify coverage claims and the native-client fallback using synthetic clients."""

import unittest
from unittest.mock import Mock, patch

import test_aggregate_index as atspi
import test_aggregate_session as session
from aggregate_accessibility import AccessibleChats
from aggregate_index import ChatIndex
from aggregate_session import AggregateSession


class CoverageTree(atspi.FakeTree):
    def __init__(self, app, labels, metadata, *, bulk_count, table):
        super().__init__(labels)
        self.app = app
        self.metadata = metadata
        self.paths = list(labels)
        self.bulk_count = bulk_count
        self.table = table

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if path == atspi.LIST:
            if method == "GetInterfaces":
                return ["org.a11y.atspi.Table"] if self.table else []
            if method == "GetChildren":
                if self.bulk_count is None:
                    return None
                return [(atspi.OWNER, item) for item in self.paths[:self.bulk_count]]
            if method == "GetChildAtIndex" and not self.table:
                index, = args
                if 0 <= index < len(self.paths):
                    return atspi.OWNER, self.paths[index]
            if iface == "org.a11y.atspi.Table" and method == "GetAccessibleAt":
                row, column = args
                if column == 0 and 0 <= row < len(self.paths):
                    return atspi.OWNER, self.paths[row]
            if self.table and method == "Get" and args[0] == "org.a11y.atspi.Table":
                return self.prop(path, args[1])
            if self.table and method == "GetRoleName":
                return "table"
        if path in self.labels and self.table and method == "GetRoleName":
            return "table cell"
        if path in self.labels and method == "GetAttributes":
            return self.metadata.get(path, {})
        return super().call(path, iface, method, signature, args, name=name)

    def prop(self, path, field):
        if not self.table and field in {"NRows", "NColumns"}:
            raise AssertionError("ordinary lists do not implement Table")
        if path == atspi.FRAME and field == "Name":
            return {"wechat": "WeChat", "qq": "QQ"}[self.app]
        if path == atspi.LIST and self.table and field == "ChildCount":
            return 0
        if path == atspi.LIST and self.table and field == "NRows":
            return len(self.paths)
        if path == atspi.LIST and self.table and field == "NColumns":
            return 1
        return super().prop(path, field)


class ChromiumTree(CoverageTree):
    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if path in self.labels and method == "GetState":
            return [1 << 25]  # AT-SPI SHOWING
        return super().call(path, iface, method, signature, args, name=name)


class ChangingChromiumTree(ChromiumTree):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.row_reads = 0

    def label(self, path):
        if path == "/row/1":
            self.row_reads += 1
            if self.row_reads == 2:
                self.labels[path] = atspi.label("New chat")
        return super().label(path)


class AggregateCoverageTests(unittest.TestCase):
    def scan_source(self, app, labels, *, metadata=None, bulk_count=1000, table=False,
                    tree_type=CoverageTree):
        provider = AccessibleChats()
        index = ChatIndex()
        index.reconcile({"available": [app], "pids": {app: atspi.PID}})
        self.enterContext(patch.object(provider, "_tree", side_effect=lambda _: tree_type(
            app, labels, metadata or {}, bulk_count=bulk_count, table=table
        )))

        def scan():
            read = provider.scan(app, atspi.PID)
            index.sources[app].replace(app, read, atspi.FRAME_RECT, {})
            return index.view(app)

        return scan

    def scan(self, app, count, *, cycles=1, **options):
        labels = {f"/row/{i}": atspi.label(f"Chat {i}") for i in range(count)}
        scan = self.scan_source(app, labels, **options)
        for _ in range(cycles):
            state = scan()
        return state

    def chromium_source(self, labels, tree_type=ChromiumTree):
        metadata = {path: {"tag": "div", "setsize": str(len(labels)), "posinset": str(position)}
                    for position, path in enumerate(labels, 1)}
        return self.scan_source("qq", labels, tree_type=tree_type, metadata=metadata)

    def assert_coverage(self, state, app, kind, read, total):
        coverage = state["coverage"][app]
        self.assertEqual((coverage["kind"], coverage["read"], coverage["total"]),
                         (kind, read, total))
        self.assertIsInstance(coverage["reason"], str)

    def test_coverage_requires_explicit_total_and_all_positions(self):
        for app, prefix in (("wechat", ""), ("qq", "aria-")):
            for total, kind in ((None, "unknown"), (70, "partial"), (8, "reported")):
                with self.subTest(app=app, total=total):
                    metadata = {} if total is None else {
                        f"/row/{i}": {f"{prefix}setsize": str(total),
                                     f"{prefix}posinset": str(i + 1)}
                        for i in range(8)
                    }
                    state = self.scan(app, 8, metadata=metadata)
                    self.assert_coverage(state, app, kind, 8, total)

    def test_conflicting_totals_and_invalid_positions_never_report_complete(self):
        cases = {
            "conflicting total": {"setsize": "9", "posinset": "8"},
            "missing position": {"setsize": "8"},
            "duplicate position": {"setsize": "8", "posinset": "7"},
        }
        for name, last in cases.items():
            with self.subTest(name=name):
                metadata = {f"/row/{i}": {"setsize": "8", "posinset": str(i + 1)}
                            for i in range(7)}
                metadata["/row/7"] = last
                state = self.scan("wechat", 8, metadata=metadata)
                self.assertEqual(state["coverage"]["wechat"]["read"], 8)
                self.assertNotEqual(state["coverage"]["wechat"]["kind"], "reported")

    def test_indexed_children_fill_a_short_or_absent_bulk_reply(self):
        for count, bulk_count, cycles in ((8, 4, 1), (245, None, 8)):
            with self.subTest(count=count, bulk_count=bulk_count):
                state = self.scan("qq", count, bulk_count=bulk_count, cycles=cycles)
                self.assertEqual([chat["title"] for chat in state["conversations"]],
                                 [f"Chat {i}" for i in range(count)])
                self.assertEqual(state["coverage"]["qq"]["read"], count)

    def test_single_column_table_reads_cells_without_screen_coordinates(self):
        state = self.scan("wechat", 8, bulk_count=None, table=True)
        self.assert_coverage(state, "wechat", "reported", 8, 8)
        self.assertEqual([chat["title"] for chat in state["conversations"]],
                         [f"Chat {i}" for i in range(8)])

    def test_computed_chromium_viewport_total_and_recycled_paths(self):
        labels = {f"/row/{i}": atspi.label(f"Chat {i + 1}") for i in range(12)}
        scan = self.chromium_source(labels)
        first = scan()
        self.assert_coverage(first, "qq", "unknown", 12, None)
        old_ids = {chat["id"] for chat in first["conversations"]}

        for i, path in enumerate(labels):
            labels[path] = atspi.label(f"Chat {139 + i}")
        recycled = scan()
        self.assert_coverage(recycled, "qq", "partial", 12, None)
        chats = recycled["conversations"]
        self.assertEqual([chat["title"] for chat in chats], [f"Chat {i}" for i in range(139, 151)])
        self.assertTrue(old_ids.isdisjoint(chat["id"] for chat in chats))

    def test_name_change_during_read_discards_the_viewport_until_stable(self):
        labels = {"/row/0": atspi.label("First"), "/row/1": atspi.label("Old chat")}
        scan = self.chromium_source(labels, ChangingChromiumTree)
        self.assertEqual(scan()["conversations"], [])
        recovered = scan()
        self.assertEqual([chat["title"] for chat in recovered["conversations"]],
                         ["First", "New chat"])


class AggregateNativeModeTests(unittest.TestCase):
    apply_window = session.AggregateSessionTests.apply_window
    wait_for_status = session.AggregateSessionTests.wait_for_status

    def setUp(self):
        self.windows = Mock()
        self.snapshot = {
            "width": 1280, "height": 720, "available": ["wechat", "qq"],
            "active": "qq", "active_id": 22, "pids": {"wechat": 11, "qq": 22},
            "frames": {"wechat": session.FRAME, "qq": session.FRAME},
        }
        self.windows.inspect.side_effect = self.snapshot.copy
        self.windows.apply.side_effect = self.apply_window
        self.provider = session.FakeChats()
        for app, pid in self.snapshot["pids"].items():
            self.provider.rows[app, pid] = [session.accessible_row(f"{app}-1", atspi.label(app))]
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.addCleanup(self.mode.command, {"action": "leave"})
        self.command("enter")
        self.wait_for_status(lambda state: len(state["conversations"]) == 2)

    def command(self, action, **values):
        result = self.mode.command({"action": action, **values})
        self.assertTrue(result["ok"], result["error"])
        return result["aggregate"]

    def test_native_view_survives_refresh_then_resumes_the_collapsed_sidebar(self):
        self.command("sidebar", expanded=False)
        native = self.command("native", app="qq")
        self.assertTrue(native["enabled"])
        self.assertEqual(native["native"], "qq")
        self.assertEqual(native["inset"], 0)
        self.windows.apply.assert_called_with("qq", focus=True, left_inset=0, native_width=0)

        self.windows.apply.reset_mock()
        self.command("refresh")
        refreshed = self.mode.status(refresh=True)
        self.assertEqual(refreshed["native"], "qq")
        self.assertEqual(refreshed["inset"], 0)
        for call in self.windows.apply.call_args_list:
            self.assertFalse(call.kwargs["focus"])
            self.assertEqual(call.kwargs["left_inset"], 0)

        resumed = self.command("resume")
        self.assertEqual(resumed["native"], "")
        self.assertFalse(resumed["expanded"])
        self.assertEqual(resumed["inset"], 88 / 1280)

        self.command("native", app="wechat")
        left = self.command("leave")
        self.assertFalse(left["enabled"])
        self.assertEqual(left["native"], "")
        self.assertEqual(left["coverage"], {})
        self.assertEqual(left["conversations"], [])

    def test_native_mode_rejects_absent_clients_and_blocking_popups(self):
        self.snapshot.update(available=["qq"], pids={"qq": 22}, frames={"qq": session.FRAME})
        absent = self.mode.command({"action": "native", "app": "wechat"})
        self.assertFalse(absent["ok"])
        self.assertEqual(absent["aggregate"]["native"], "")

        self.snapshot.update(active="other", active_id=99, blocking=True)
        self.windows.apply.reset_mock()
        blocked = self.mode.command({"action": "native", "app": "qq"})
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["aggregate"]["native"], "")
        self.assertEqual(self.snapshot["active"], "other")
        self.windows.apply.assert_not_called()

    def test_closing_native_client_rejoins_aggregate_layout(self):
        self.command("native", app="qq")
        self.snapshot.update(available=["wechat"], active="wechat", active_id=11,
                             pids={"wechat": 11}, frames={"wechat": session.FRAME})
        recovered = self.wait_for_status(lambda state: state["native"] == "")
        self.assertTrue(recovered["enabled"])
        self.assertEqual(recovered["active"], "wechat")
        self.assertGreater(recovered["inset"], 0)

    def test_same_name_replacement_with_changed_preview_and_time_cannot_open(self):
        state = self.mode.status()
        self.assertEqual(state["coverage"]["qq"]["kind"], "unknown")
        original = next(chat for chat in state["conversations"] if chat["app"] == "qq")
        replacement = session.accessible_row("qq-1", "qq\nDifferent preview\n2024/12/12 09:13")

        def recycle_before_selection():
            self.provider.rows["qq", 22] = [replacement]

        self.provider.before_guard = recycle_before_selection
        rejected = self.mode.command({"action": "open", "id": original["id"]})
        self.assertEqual(rejected["error"], "open_failed")
        self.assertIs(self.provider.rows["qq", 22][0], replacement)
        self.assertFalse(replacement["selected"])
        self.assertEqual(self.provider.activations, [])
