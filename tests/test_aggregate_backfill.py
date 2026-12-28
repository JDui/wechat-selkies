"""Exercise reversible reads of a virtual conversation list without a desktop."""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))

import test_aggregate_index as atspi
from aggregate_accessibility import AccessibleChats
from aggregate_avatars import _avatar, _looks_painted, _qq_icon_columns, AvatarCache
from aggregate_index import Source
from aggregate_paging import collect, fingerprint, locate
from aggregate_session import AggregateSession


APP = "qq"
PID = 22
HANDLE = (":1.22", "/conversations", "/window")


def conversation(number):
    return f"Conversation {number}\n12:34\nPreview {number}"


class PagingClock:
    def __init__(self):
        self.elapsed = 0

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


class VirtualViewport:
    def __init__(self, count=150, *, explicit=True, start=0, short_tail=False):
        self.labels = [conversation(i) for i in range(1, count + 1)]
        self.explicit = explicit
        self.start = start
        self.capacity = 12
        self.max_start = max(0, count - (5 if short_tail else self.capacity))
        self.handle = HANDLE
        self.allowed = True
        self.scrollable = True
        self.after_turn = None
        self.turns = []
        self.lengths = []

    def can_read(self):
        return self.allowed

    def page(self, app, pid):
        assert (app, pid) == (APP, PID)
        rows = []
        for slot, label in enumerate(self.labels[self.start:self.start + self.capacity]):
            row = {
                "key": f"slot-{slot}", "label": label, "parts": [], "selected": False,
                "showing": True, "web": True, "rect": (60, 50 + 30 * slot, 225, 30),
            }
            if self.explicit:
                row.update(position=self.start + slot + 1, set_size=len(self.labels))
            rows.append(row)
        self.lengths.append(len(rows))
        return {"status": "ready", "rows": rows, "handle": self.handle,
                "list_rect": (60, 50, 225, 360), "frame_rect": (0, 0, 1280, 720)}

    def turn(self, app, pid, page, edge, allowed):
        assert (app, pid) == (APP, PID)
        assert edge in (2, 3)
        self.turns.append((page["handle"], self.start, edge))
        if not allowed() or not self.scrollable or page["handle"] != self.handle:
            return False
        anchor = page.get("anchor", len(page["rows"]) - 1 if edge == 2 else 0)
        displacement = anchor if edge == 2 else anchor - (self.capacity - 1)
        destination = min(self.max_start, max(0, self.start + displacement))
        if destination == self.start:
            return True  # ScrollTo accepted a request already at the boundary.
        self.start = destination
        if self.after_turn:
            self.after_turn()
        return True


class RangeViewport(VirtualViewport):
    def __init__(self, *, stalls=0, range_changed=False):
        super().__init__(explicit=False)
        self.stalls = stalls
        self.range_changed = range_changed

    def row_range(self, app, pid, page):
        assert (app, pid, page["handle"]) == (APP, PID, HANDLE)
        end = self.max_start + int(self.range_changed and self.start == self.max_start)
        return self.start, end

    def turn(self, app, pid, page, edge, allowed):
        if self.start == 55 and edge == 2 and self.stalls != 0 and allowed():
            self.turns.append((page["handle"], self.start, edge))
            if self.stalls is not None:
                self.stalls -= 1
            return True  # Accepted but the viewport does not move this time.
        return super().turn(app, pid, page, edge, allowed)


class AggregateBackfillTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("aggregate_paging.time", PagingClock()))

    def collect_from(self, provider):
        initial = provider.page(APP, PID)
        return collect(provider, APP, PID, initial, provider.can_read, Mock())

    def test_qq_avatar_column_needs_two_agreeing_cells_and_a_visible_icon(self):
        listing = (60, 5, 224, 260)
        rows = [dict(qq_contact=True, showing=True, rect=(60, y, 224, 60),
                     avatar_rect=(70, y + 10, 40, 40)) for y in (0, 60, 120)]
        self.assertEqual(_avatar(rows[0], listing), (70, 10, 40, 40))
        self.assertIsNone(_avatar(rows[0], (60, 12, 224, 240)))
        self.assertFalse(_qq_icon_columns(rows[:1], listing))
        self.assertEqual(_qq_icon_columns(rows, listing), {(60, 224, 60): (10, 10, 40, 40)})
        rows[2]["avatar_rect"] = (74, 130, 40, 40)
        self.assertFalse(_qq_icon_columns(rows, listing))

    def test_qq_missing_icon_nodes_require_matching_title_gutters(self):
        listing = (60, 0, 224, 260)
        rows = [dict(qq_contact=True, showing=True, rect=(60, y, 224, 60),
                     title_rect=(120, y + 6, 82, 18)) for y in (0, 60)]
        self.assertFalse(_qq_icon_columns(rows[:1], listing))
        self.assertEqual(_qq_icon_columns(rows, listing), {(60, 224, 60): (10, 10, 39, 39)})
        rows[1]["title_rect"] = (68, 66, 82, 18)
        self.assertFalse(_qq_icon_columns(rows, listing))

    def test_painted_filter_keeps_a_two_color_icon_but_not_a_fill_or_separator(self):
        white, dark = b"\xff\xff\xff\x00", b"\x18\x18\x18\x00"
        cases = (
            ("blank", lambda x, y: False, False),
            ("single line", lambda x, y: y == 6, False),
            ("centered square", lambda x, y: 3 <= x < 9 and 3 <= y < 9, True),
        )
        for label, foreground, expected in cases:
            with self.subTest(label=label):
                pixels = b"".join(dark if foreground(x, y) else white
                                  for y in range(12) for x in range(12))
                self.assertEqual(_looks_painted(pixels, 12, 12), expected)

    def test_avatar_verification_keeps_only_rows_checked_before_the_deadline(self):
        page = VirtualViewport().page(APP, PID)
        owner, listing, frame = page["handle"]
        rows = page["rows"][:3]
        path_map = {owner + "/" + row["key"]: "/" + row["key"] for row in rows}
        for row, key in zip(rows, path_map):
            row["key"] = key
        reader = AccessibleChats()
        reader._lists[APP] = (owner, listing, frame, path_map, set(), False)
        tree = Mock()
        tree.pid.return_value = PID
        tree.is_list.return_value = True
        tree.belongs.return_value = True
        tree.state.return_value = 0
        tree.attrs.side_effect = lambda item: {"posinset": str(rows[int(item[-1])]["position"])}
        tree.rect.return_value = rows[0]["rect"]
        tree.label.side_effect = (rows[0]["label"], TimeoutError("Late native row"))
        with patch.object(reader, "_tree", return_value=tree):
            self.assertEqual(reader.verify_avatars(APP, PID, rows), {rows[0]["key"]})
        self.assertEqual(tree.label.call_count, 2)

    def test_failed_avatar_samples_back_off_until_foreground_or_explicit_invalidation(self):
        cache = AvatarCache()
        row = VirtualViewport().page(APP, PID)["rows"][0]
        identity = (APP, PID, 222, row["key"], *fingerprint(APP, row), row["position"])
        candidates = {identity: (row["rect"], row)}
        version = cache._version

        self.assertEqual(cache._batch(candidates, 10.00, version, False), candidates)
        self.assertEqual(cache._batch(candidates, 10.10, version, False), {})
        self.assertEqual(cache._batch(candidates, 10.30, version, False), candidates)
        self.assertEqual(cache._batch(candidates, 10.70, version, False), {})
        self.assertEqual(cache._batch(candidates, 10.70, version, True), candidates)
        self.assertEqual(cache._batch(candidates, 10.71, version, True), {})
        cache.invalidate()
        self.assertEqual(cache._batch(candidates, 10.71, cache._version, True), candidates)

    def test_explicit_positions_disambiguate_reused_slots_and_restore_initial_page(self):
        provider = VirtualViewport(start=44)
        result = self.collect_from(provider)
        self.assertEqual(result["status"], "supplemented")
        self.assertEqual([row["position"] for row in result["rows"]], list(range(1, 151)))
        self.assertEqual([row["label"] for row in result["rows"]], provider.labels)
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 44)

    def test_implicit_overlaps_handle_a_short_tail(self):
        provider = VirtualViewport(count=43, explicit=False, short_tail=True)
        result = self.collect_from(provider)
        self.assertEqual(result["status"], "supplemented")
        self.assertEqual([row["label"] for row in result["rows"]], provider.labels)
        self.assertTrue(any(0 < size < 12 for size in provider.lengths))
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 0)

    def test_page_callback_sees_only_stable_rows_and_can_fail_without_losing_restore(self):
        provider = VirtualViewport(count=24)
        real_page = provider.page
        shown_unstable = False
        captured = []

        def page(app, pid):
            nonlocal shown_unstable
            view = real_page(app, pid)
            if provider.start == 11 and not shown_unstable:
                shown_unstable = True
                view["rows"][3]["label"] = "Unconfirmed row\n12:34\nRendering"
            return view

        def capture(view):
            captured.append(view["rows"])
            if len(captured) == 1:
                raise RuntimeError("Optional portrait unavailable")

        provider.page = page
        result = collect(provider, APP, PID, provider.page(APP, PID), provider.can_read, Mock(),
                         on_page=capture)
        self.assertTrue(shown_unstable)
        self.assertEqual({items[0]["position"] for items in captured}, {12, 13})
        for items in captured:
            start = items[0]["position"] - 1
            self.assertEqual([item["label"] for item in items], provider.labels[start:start + len(items)])
        self.assertEqual(result["status"], "supplemented")
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 0)

    def test_catalog_portraits_match_both_fingerprint_and_position_after_slot_reuse(self):
        provider = VirtualViewport(count=24)
        provider.labels[0] = "同名\n12:34\nEarlier preview"
        provider.labels[11] = "同名\n12:34\nOther preview"
        first_page = provider.page(APP, PID)
        source = Source((11, 0))
        source.replace("wechat", first_page, None, {})

        result = self.collect_from(provider)
        provider.start = 11
        next_page = provider.page(APP, PID)
        first = first_page["rows"][0]
        reused, later = next_page["rows"][:2]
        self.assertEqual((first["key"], reused["key"]), ("slot-0", "slot-0"))
        first_id, reused_id, later_id = (fingerprint("wechat", item) for item in (first, reused, later))
        portraits = {
            (first_id, first["position"]): "verified-first",
            (first_id, reused["position"]): "wrong-fingerprint",
            (reused_id, first["position"]): "wrong-position",
            (later_id, later["position"]): "verified-later",
        }
        self.assertTrue(source.remember("wechat", result["rows"], portraits=portraits))
        source.replace("wechat", next_page, None, {})
        received = {item["preview"]: item.get("avatar") for item in source.entries()}
        self.assertEqual(received["Earlier preview"], "verified-first")
        self.assertIsNone(received["Other preview"])
        self.assertEqual(received["Preview 13"], "verified-later")

    def test_row_range_recovers_after_a_single_stall_before_the_boundary(self):
        provider = RangeViewport(stalls=1)
        result = self.collect_from(provider)
        self.assertEqual(provider.turns.count((HANDLE, 55, 2)), 2)
        self.assertEqual(result["status"], "supplemented")
        self.assertEqual([row["label"] for row in result["rows"]], provider.labels)
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 0)

    def test_row_range_does_not_confirm_a_persistent_stall_or_changed_boundary(self):
        for provider in (RangeViewport(stalls=None), RangeViewport(range_changed=True)):
            with self.subTest(range_changed=provider.range_changed):
                result = self.collect_from(provider)
                self.assertEqual(result["status"], "partial")
                self.assertEqual([row["label"] for row in result["rows"]], provider.labels[:12])
                self.assertTrue(result["restored"])
                self.assertEqual(provider.start, 0)

    def test_direct_restore_returns_to_the_verified_origin_in_one_seek(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                provider = VirtualViewport(start=44)
                requests = []

                def seek(app, pid, page, start, target, order, allowed, *, restore_start=None):
                    self.assertEqual((app, pid, page["handle"]), (APP, PID, HANDLE))
                    self.assertTrue(allowed())
                    self.assertEqual((start, target, restore_start), (provider.start, 44, 44))
                    self.assertEqual(len(order), 150)
                    requests.append(len(provider.turns))
                    provider.start = restore_start
                    if changed:
                        provider.labels[44] = "Unknown row\n12:35\nChanged during restore"
                    return True

                provider.seek = seek
                result = self.collect_from(provider)
                self.assertEqual(requests, [len(provider.turns)])
                self.assertEqual(provider.start, 44)
                self.assertEqual(result["restored"], not changed)
                self.assertEqual(result["status"], "partial" if changed else "supplemented")
                self.assertEqual(len(result["rows"]), 0 if changed else 150)

    def test_locate_leaves_viewport_on_matching_fingerprint(self):
        provider = VirtualViewport()
        provider.labels[2] = "同名会话\n12:34\nFirst preview"
        provider.labels[78] = "同名会话\n12:34\nSecond preview"
        target = fingerprint(APP, {"label": provider.labels[78]})
        page = locate(provider, APP, PID, provider.page(APP, PID), target, provider.can_read)
        self.assertIsNotNone(page)
        matches = [row for row in page["rows"] if fingerprint(APP, row) == target]
        self.assertEqual([row["position"] for row in matches], [79])
        self.assertEqual(page["rows"], provider.page(APP, PID)["rows"])

    def test_locate_rejects_identical_fingerprints_in_the_same_viewport(self):
        provider = VirtualViewport()
        provider.labels[4] = provider.labels[3]
        target = fingerprint(APP, {"label": provider.labels[3]})
        result = locate(provider, APP, PID, provider.page(APP, PID), target, provider.can_read)
        self.assertIsNone(result)

    def test_scroll_failure_restores_without_publishing_unverified_rows(self):
        provider = VirtualViewport()
        provider.scrollable = False
        result = self.collect_from(provider)
        self.assertEqual(result["status"], "partial")
        self.assertEqual([row["label"] for row in result["rows"]], provider.labels[:12])
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 0)

    def test_turn_budget_returns_only_the_verified_prefix_after_restoration(self):
        provider = VirtualViewport()
        with patch("aggregate_paging._MAX_TURNS", 6):
            result = self.collect_from(provider)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["restored"])
        self.assertEqual(provider.start, 0)
        count = len(result["rows"])
        self.assertLess(12, count)
        self.assertLess(count, len(provider.labels))
        self.assertEqual([row["label"] for row in result["rows"]], provider.labels[:count])

    def test_cancellation_or_owner_change_stops_before_another_scroll(self):
        for interruption in ("cancelled", "new owner"):
            with self.subTest(interruption=interruption):
                provider = VirtualViewport(start=22)

                def interrupt():
                    if interruption == "cancelled":
                        provider.allowed = False
                    else:
                        provider.handle = (":1.23", "/conversations", "/window")

                provider.after_turn = interrupt
                result = self.collect_from(provider)
                self.assertEqual(result["status"], "interrupted")
                self.assertFalse(result["restored"])
                self.assertEqual(len(provider.turns), 1)


class NavigationTree(atspi.FakeTree):
    def __init__(self, *, dedicated):
        super().__init__({"/row/0": atspi.label("Conversation 1")})
        self.dedicated = dedicated

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if method == "GetChildren" and path in {atspi.FRAME, "/rail"}:
            children = ["/rail"] if path == atspi.FRAME else [atspi.LIST, "/gutter"]
            return [(atspi.OWNER, child) for child in children]
        if method == "GetRoleName" and path in {"/rail", "/gutter"}:
            return "scroll bar" if path == "/gutter" and self.dedicated else "panel"
        if method == "GetExtents" and path in {"/rail", "/gutter"}:
            x, y, width, height = atspi.LIST_RECT
            return (x, y, width + 14, height) if path == "/rail" else (x + width, y, 14, height)
        return super().call(path, iface, method, signature, args, name=name)

    def prop(self, path, field):
        if field == "Parent" and path in {atspi.LIST, "/rail"}:
            return atspi.OWNER, "/rail" if path == atspi.LIST else atspi.FRAME
        return super().prop(path, field)


class AggregateNavigationWidthTests(unittest.TestCase):
    def test_only_a_dedicated_scrollbar_extends_the_navigation_width(self):
        for dedicated in (True, False):
            with self.subTest(dedicated=dedicated):
                provider = AccessibleChats()
                tree = NavigationTree(dedicated=dedicated)
                with patch.object(provider, "_tree", return_value=tree):
                    read = provider.scan(atspi.APP, atspi.PID)
                self.assertEqual(read["list_rect"], atspi.LIST_RECT)
                source = Source((atspi.PID, 0))
                source.replace(atspi.APP, read, atspi.FRAME_RECT, {})
                self.assertEqual(source.width, 304 if dedicated else 290)


class AggregateAvatarDeltaTests(unittest.TestCase):
    def setUp(self):
        self.mode = AggregateSession()
        self.original = {"app": "wechat", "id": "first", "title": "同名",
                         "preview": "Earlier", "avatar": "data:image/png;base64,AAAA"}

    def publish(self, *chats):
        self.mode._publish(conversations=list(chats))
        return self.mode.status()

    def test_same_portrait_is_omitted_by_identity_without_mutating_the_snapshot(self):
        previous = self.publish(self.original)
        new_title = {**self.original, "title": "已改名", "preview": "New message"}
        same_name = {**self.original, "id": "second", "title": new_title["title"]}
        current = self.publish(new_title, same_name)
        delta = self.mode.for_viewer(current, str(previous["revision"]))

        self.assertEqual(delta["conversations"], [{**new_title, "avatar": True}, same_name])
        self.assertEqual(current["conversations"], [new_title, same_name])
        self.assertEqual(previous["conversations"], [self.original])
        for unknown in (None, "", "unknown", "1", str(current["revision"] + 1)):
            with self.subTest(unknown=unknown):
                self.assertEqual(self.mode.for_viewer(current, unknown), current)

    def test_changed_and_returned_portraits_are_sent_in_full(self):
        first = self.publish(self.original)
        different = {**self.original, "avatar": "data:image/png;base64,BBBB"}
        replaced = self.publish(different)
        self.assertEqual(self.mode.for_viewer(replaced, str(first["revision"]))["conversations"], [different])

        no_portrait = {key: value for key, value in different.items() if key != "avatar"}
        removed = self.publish(no_portrait)
        self.assertEqual(self.mode.for_viewer(removed, str(replaced["revision"]))["conversations"],
                         [no_portrait])
        returned = self.publish(different)
        for prior in (replaced, removed):
            self.assertEqual(self.mode.for_viewer(returned, str(prior["revision"]))["conversations"],
                             [different])


class SessionViewport(VirtualViewport):
    def __init__(self):
        super().__init__()
        self.activations = []

    def scan(self, app, pid):
        if (app, pid) != (APP, PID):
            return {"status": "no_list", "rows": [], "list_rect": None, "frame_rect": None}
        return {**self.page(app, pid), "status": "partial", "viewport_only": True}

    def activate(self, app, pid, key, guard):
        for row in self.page(app, pid)["rows"]:
            if row["key"] == key and guard(row):
                self.activations.append(fingerprint(app, row))
                return True
        return False


class AggregateBackfillSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("aggregate_paging.time", PagingClock()))
        self.provider = SessionViewport()
        self.windows = Mock()
        self.snapshot = {
            "width": 1280, "height": 720, "available": ["wechat", "qq"],
            "pids": {"wechat": 11, "qq": 22}, "xids": {"wechat": 111, "qq": 222},
            "frames": {app: (0, 0, 1280, 720) for app in ("wechat", "qq")},
            "active": "wechat", "active_id": 111, "hidden": set(), "covered": {"qq"},
        }
        self.windows.inspect.side_effect = self.snapshot.copy
        self.windows.apply.side_effect = self.apply_window
        avatar_cache = self.enterContext(patch("aggregate_avatars.AvatarCache"))
        self.avatars = avatar_cache.return_value
        self.avatars.augment.return_value = {}
        self.started = threading.Event()
        self.resume = threading.Event()
        self.provider.after_turn = self.pause_first_scroll
        self.mode = AggregateSession(self.windows, provider=self.provider)
        self.addCleanup(self.mode.command, {"action": "leave"})
        self.addCleanup(self.resume.set)

    def apply_window(self, app, *, focus, left_inset=0, native_width=0, keep_mapped=False):
        if focus:
            covered = set(self.snapshot["available"]) - {app} if keep_mapped else set()
            self.snapshot.update(active=app, active_id=self.snapshot["xids"][app], covered=covered)
        x = left_inset - native_width
        self.snapshot["frames"] = {**self.snapshot["frames"], app: (x, 0, 1280 - x, 720)}
        return self.snapshot.copy()

    def pause_first_scroll(self):
        if not self.started.is_set():
            self.started.set()
            self.resume.wait(3)

    def wait_for(self, predicate, *, covered=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            options = {"covered": covered} if covered is not None else {}
            state = self.mode.status(refresh=True, **options)
            if predicate(state):
                return state
            time.sleep(0.01)
        self.fail(f"Aggregate state did not reach the expected condition: {self.mode.status()!r}")

    def start_backfill(self):
        self.assertTrue(self.mode.command({"action": "enter"})["ok"])
        first = self.wait_for(lambda state: len(state["conversations"]) == 12)
        self.wait_for(lambda state: self.started.is_set(), covered="wechat")
        return first

    def finish_backfill(self):
        self.resume.set()
        return self.wait_for(
            lambda state: state["coverage"][APP].get("backfill") == "supplemented",
            covered="wechat",
        )

    def test_qq_backfill_includes_verified_supplementary_portraits(self):
        self.provider.verify_avatars = lambda app, pid, rows: {row["key"] for row in rows}
        def capture(app, pid, xid, rows, rect, **kwargs):
            if app == APP and rows[0]["position"] > 1:
                return {rows[-1]["key"]: "picture-" + str(rows[-1]["position"])}
            return {}
        self.avatars.augment.side_effect = capture
        self.start_backfill()
        result = self.finish_backfill()
        photos = {row["title"]: row.get("avatar") for row in result["conversations"]}
        self.assertEqual(photos["Conversation 23"], "picture-23")
        self.assertIsNone(photos["Conversation 12"])
        self.assertEqual(self.provider.start, 0)

    def test_only_explicit_refresh_invalidates_the_avatar_cache(self):
        self.assertTrue(self.mode.command({"action": "enter"})["ok"])
        self.wait_for(lambda state: len(state["conversations"]) == 12)
        self.avatars.invalidate.assert_not_called()
        self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
        self.avatars.invalidate.assert_called_once_with()

    def test_covered_backfill_preserves_existing_token_and_rows_after_refresh(self):
        starting = self.start_backfill()
        old_id = next(row["id"] for row in starting["conversations"]
                      if row["title"] == "Conversation 1")
        turns = len(self.provider.turns)
        self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
        self.mode.status(refresh=True, covered="wechat")
        self.assertEqual(len(self.provider.turns), turns)
        completed = self.finish_backfill()
        self.assertEqual(completed["coverage"][APP]["read"], 150)
        self.assertEqual(completed["active"], "wechat")
        self.assertEqual(self.provider.start, 0)
        self.assertEqual(self.provider.activations, [])
        for state in (completed, self.mode.status(refresh=True, covered="wechat")):
            chats = {chat["title"]: chat for chat in state["conversations"]}
            self.assertEqual(len(chats), 150)
            self.assertEqual(chats["Conversation 1"]["id"], old_id)
            self.assertTrue(chats["Conversation 150"]["supplemental"])

        result = self.mode.command({"action": "open", "id": chats["Conversation 150"]["id"]})
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["aggregate"]["active"], "qq")
        self.assertEqual(self.provider.activations, [
            fingerprint(APP, {"label": self.provider.labels[-1]}),
        ])

    def test_new_message_reorders_visible_rows_without_losing_the_catalog(self):
        self.start_backfill()
        initial = self.finish_backfill()
        old_ids = {chat["title"]: chat["id"] for chat in initial["conversations"]}

        self.provider.labels[:4] = [
            "Conversation 4\n12:35\nFresh message", *self.provider.labels[:3],
        ]
        self.assertTrue(self.mode.command({"action": "refresh"})["ok"])
        updated = self.wait_for(lambda state: any(
            row["preview"] == "Fresh message" for row in state["conversations"]
        ))

        self.assertEqual(updated["coverage"][APP]["read"], 150)
        self.assertEqual(updated["conversations"][0]["title"], "Conversation 4")
        stable_ids = {chat["title"]: chat["id"] for chat in updated["conversations"]
                      if chat["title"] != "Conversation 4"}
        del old_ids["Conversation 4"]
        self.assertEqual(stable_ids, old_ids)

    def test_cancel_open_stops_locating_a_supplemental_conversation(self):
        self.start_backfill()
        completed = self.finish_backfill()
        token = next(chat["id"] for chat in completed["conversations"]
                     if chat["title"] == "Conversation 140")
        self.resume.clear()
        self.started.clear()
        opened = []
        worker = threading.Thread(target=lambda: opened.append(
            self.mode.command({"action": "open", "id": token})), daemon=True)
        worker.start()
        try:
            self.assertTrue(self.started.wait(1), "Explicit navigation did not begin scrolling")
            turns = len(self.provider.turns)
            self.assertTrue(self.mode.command({"action": "cancel_open", "id": token})["ok"])
        finally:
            self.resume.set()
            worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(opened[0]["error"], "interrupted")
        self.assertEqual(len(self.provider.turns), turns)
        self.assertEqual(self.provider.activations, [])
        self.assertEqual(self.mode.status()["active"], "wechat")

    def test_uncovered_or_recently_used_foreground_client_does_not_scroll(self):
        self.snapshot.update(active="qq", active_id=222, covered=set())
        self.assertTrue(self.mode.command({"action": "enter"})["ok"])
        self.wait_for(lambda state: len(state["conversations"]) == 12)
        self.assertFalse(self.started.wait(0.08))
        for _ in range(3):
            self.mode.status(refresh=True, covered="qq", interacted_at=time.time())
        self.assertFalse(self.started.wait(0.08))
        self.assertEqual(self.provider.turns, [])

    def test_leave_finishes_while_background_scroll_is_waiting(self):
        self.start_backfill()
        left = []
        worker = threading.Thread(target=lambda: left.append(
            self.mode.command({"action": "leave"})), daemon=True)
        worker.start()
        try:
            worker.join(1)
            self.assertFalse(worker.is_alive(), "Leaving waited for the background read")
            self.assertTrue(left[0]["ok"])
            self.assertFalse(left[0]["aggregate"]["enabled"])
            self.assertEqual(left[0]["aggregate"]["conversations"], [])
        finally:
            self.resume.set()
            worker.join(1)
