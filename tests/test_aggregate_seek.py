"""Exercise direct navigation with a synthetic ordered conversation catalog."""

import unittest
from unittest.mock import Mock, patch

import test_aggregate_backfill as backfill
from aggregate_accessibility import _ACCESSIBLE, _Tree, AccessibleChats
from aggregate_paging import fingerprint, locate
from aggregate_web_seek import seek_web


APP, PID = backfill.APP, backfill.PID


class SeekViewport(backfill.VirtualViewport):
    def __init__(self, *, explicit=True, start=0):
        super().__init__(explicit=explicit, start=start, short_tail=True)
        self.requests = []
        self.seek_supported = True
        self.after_seek = None

    def seek(self, app, pid, initial, start, target, order, allowed, *, restore_start=None):
        assert (app, pid) == (APP, PID)
        self.requests.append((start, target, order, restore_start))
        if not self.seek_supported or not allowed() or initial["handle"] != self.handle:
            return False
        # Keep neighbors visible when the target is near an interior edge.
        self.start = min(self.max_start, max(0, target - 1))
        if self.after_seek:
            self.after_seek(target)
        return True


class AggregateSeekTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("aggregate_paging.time", backfill.PagingClock()))

    @staticmethod
    def catalog(provider):
        return tuple(fingerprint(APP, {"label": label}) for label in provider.labels)

    def locate(self, provider, target, *, initial=None, order=None):
        order = self.catalog(provider) if order is None else order
        initial = provider.page(APP, PID) if initial is None else initial
        return locate(provider, APP, PID, initial, order[target], provider.can_read, catalog=order)

    def test_seeks_forward_and_backward_with_or_without_declared_positions(self):
        for explicit in (True, False):
            for start, target in ((0, 139), (139, 0)):
                with self.subTest(explicit=explicit, start=start, target=target):
                    provider = SeekViewport(explicit=explicit, start=start)
                    order = self.catalog(provider)
                    page = self.locate(provider, target, order=order)
                    self.assertIsNotNone(page)
                    self.assertEqual([row["label"] for row in page["rows"]].count(
                        provider.labels[target]), 1)
                    self.assertEqual([request[:3] for request in provider.requests],
                                     [(start, target, order)])
                    self.assertEqual(provider.turns, [])

    def test_initial_page_must_match_live_rows_and_catalog_before_moving(self):
        for live_snapshot in (True, False):
            with self.subTest(live_snapshot=live_snapshot):
                provider = SeekViewport()
                old_page = provider.page(APP, PID)
                order = self.catalog(provider)
                provider.labels[0] = "A changed first row\n12:35\nDifferent preview"
                page = provider.page(APP, PID) if live_snapshot else old_page
                self.assertIsNone(self.locate(provider, 139, initial=page, order=order))
                self.assertEqual(provider.requests, [])
                self.assertEqual(provider.turns, [])

    def test_seek_that_did_not_move_can_fall_back_to_page_turns(self):
        provider = SeekViewport()
        provider.seek_supported = False
        order = self.catalog(provider)
        page = self.locate(provider, 139, order=order)
        self.assertIsNotNone(page)
        self.assertIn(provider.labels[139], [row["label"] for row in page["rows"]])
        self.assertEqual([request[:3] for request in provider.requests], [(0, 139, order)])
        self.assertTrue(provider.turns)

    def test_rejects_unverified_page_after_a_seek_moved(self):
        for problem in ("neighbor", "owner", "cancelled", "exception"):
            with self.subTest(problem=problem):
                provider = SeekViewport()

                def change_after_seek(target):
                    if problem == "neighbor":
                        provider.labels[target - 1] = "Unexpected neighbor\n12:35\nDifferent preview"
                    elif problem == "owner":
                        provider.handle = (":1.23", "/conversations", "/window")
                    elif problem == "cancelled":
                        provider.allowed = False
                    else:
                        raise RuntimeError("Client disappeared after accepting scroll")

                provider.after_seek = change_after_seek
                self.assertIsNone(self.locate(provider, 139))
                self.assertTrue(provider.requests)
                self.assertEqual(provider.turns, [])
                if problem == "cancelled":
                    self.assertEqual(len(provider.requests), 1)

    def test_web_seek_with_variable_heights_stops_on_an_unrecognized_page(self):
        self.enterContext(patch("aggregate_web_seek.time", backfill.PagingClock()))
        provider = SeekViewport()
        order = self.catalog(provider)
        initial = provider.page(APP, PID)
        rows = initial["rows"]
        rows[4]["rect"] = (60, 170, 225, 24)
        listing, frame = initial["handle"][1:]
        paths = [row["key"] for row in rows]
        rects = {listing: initial["list_rect"], frame: initial["frame_rect"]}
        rects.update({row["key"]: row["rect"] for row in rows})
        live = dict(zip(paths, rows))
        tree = Mock(partial=False)
        tree.children.return_value = paths
        tree.rect.side_effect = rects.__getitem__
        tree.belongs.return_value = True
        tree.supports.return_value = True
        tree.row.side_effect = lambda app, path: live[path]
        tree.label.side_effect = lambda path: live[path]["label"]

        def change_labels_after_scroll(*args):
            provider.start = 11
            live.update(zip(paths, provider.page(APP, PID)["rows"]))
            live[paths[0]]["label"] = "Unknown first row\n12:35\nChanged preview"
            return True

        tree.call.side_effect = change_labels_after_scroll
        with self.assertRaises(RuntimeError):
            seek_web(tree, listing, frame, paths, initial, 0, 139, order, provider.can_read)
        tree.call.assert_called_once_with(
            paths[-1], "org.a11y.atspi.Component", "ScrollTo", "(u)", (2,),
        )
        tree.interface.assert_not_called()


class AggregateActivationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("aggregate_accessibility.time", backfill.PagingClock()))

    def test_late_selection_confirmation_retries_reading_but_does_not_click_again(self):
        page = backfill.VirtualViewport().page(APP, PID)
        owner, listing, frame = page["handle"]
        row = page["rows"][0]
        item = "/row/0"
        provider = AccessibleChats()
        provider._lists[APP] = (owner, listing, frame, {row["key"]: item}, set(), True)
        tree = Mock(deadline=0.001)
        tree.pid.return_value = PID
        tree.role.return_value = "list item"
        tree.is_list.return_value = True
        tree.belongs.return_value = True
        tree.row.return_value = row
        tree.local.return_value = None
        tree.viewport.return_value = page["list_rect"]
        tree.selected.side_effect = (TimeoutError("Selection reply delayed"), True)

        def click(pid, point, recheck):
            return bool(recheck())

        with patch.object(provider, "_tree", return_value=tree), patch(
                "aggregate_accessibility._click", side_effect=click) as send_click:
            self.assertTrue(provider.activate(APP, PID, row["key"], lambda live: live == row))

        send_click.assert_called_once()
        self.assertEqual(tree.selected.call_count, 2)
        self.assertGreater(tree.deadline, 0.001)

    def test_prefetched_read_is_consumed_once_then_reads_live_bus(self):
        bus, gio = Mock(), Mock()
        bus.call_sync.return_value.unpack.return_value = ("live role",)
        tree = _Tree(bus, gio, None, deadline=1)
        path = "/row/0"
        query = (path, _ACCESSIBLE, "GetRoleName")
        tree._prefetched[(*query, ())] = "list item"

        self.assertEqual(tree.call(*query), "list item")
        bus.call_sync.assert_not_called()
        self.assertEqual(tree._prefetched, {})
        self.assertEqual(tree.call(*query), "live role")
        bus.call_sync.assert_called_once()
