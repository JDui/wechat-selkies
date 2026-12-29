"""Conversation waypoints never consume or recreate the native selection."""

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as Record
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))
from aggregate_forward import _next_motion
from container_download import DownloadError, Downloads
from xdnd_receiver import Hover


class DropRoutingTests(unittest.TestCase):
    def setUp(self):
        self.sid = ("sid", 19)
        self.manager = Downloads(lambda: self.sid)
        self.client = "c" * 32
        self.download = [10, 620, 260, 40]
        self.forward = dict(area=[0, 0, 300, 720],
                            rows=[[10, 110, 260, 50, "work"], [10, 165, 260, 50, "friends"]])
        self.manager.configure(self.sid, self.client, self.download, self.forward)
        self.lease = self.manager.current()

    def test_dwell_is_once_per_uninterrupted_visit_even_without_pointer_motion(self):
        hover = Hover()
        self.assertFalse(hover.update("work", 0))
        self.assertFalse(hover.update("work", 1.19))
        self.assertFalse(hover.update("friends", 2))
        self.assertFalse(hover.update("friends", 3.19))
        self.assertTrue(hover.update("friends", 3.2))
        self.assertFalse(hover.update("friends", 12))
        self.assertFalse(hover.update(None, 13))
        self.assertFalse(hover.update("friends", 14))
        self.assertTrue(hover.update("friends", 15.2))

    def test_dwell_status_reports_remaining_time_and_clears_on_leave(self):
        self.manager._sidecar_request = Mock(return_value=(200, {"ok": True}))
        with patch("container_download.time.monotonic", return_value=1) as now:
            self.manager.event("position", target="work", accepted=True)
            self.manager.event("dwell", target="work", due=2.2)
            for t, remaining in ((1, 1200), (1.6, 600), (2.1, 100)):
                now.return_value = t
                state = self.manager.status(self.sid, self.client)
                self.assertEqual(state["hover_state"], "waiting")
                self.assertEqual(state["hover_ms"], remaining)
                self.assertEqual(state["hover_total_ms"], 1200)
            self.manager.event("dwell", target="", due=0)
            self.assertIsNone(self.manager.status(self.sid, self.client)["hover_ms"])

    def test_qt_status_suppresses_only_the_requested_rectangle(self):
        # Native WeChat replies with accepted=1, motion=0. Only the
        # rectangle, not the entire row, can suppress the next movement.
        quiet = (1, (100 << 16) | 40, (2 << 16) | 2)
        self.assertEqual(_next_motion((100, 40), quiet, iter((0, 1, 3))), (103, 40))
        self.assertEqual(_next_motion((100, 40), (1, 0, 0), iter((1,))), (101, 40))
        self.assertIsNone(_next_motion((100, 40), quiet, iter((0, 1))))
        self.assertEqual(_next_motion((100, 40), (3, *quiet[1:]), iter((0,))), (100, 40))

    def test_handoff_failure_survives_late_idle_and_clears_on_next_drag(self):
        self.manager.event("handoff-failed", reason="finish-timeout")
        self.manager.event("idle")
        self.assertEqual(self.manager.phase, "error")
        self.assertIn("检查输入框", self.manager.error)
        self.manager.event("enter")
        self.assertEqual(self.manager.phase, "dragging")

    def test_only_toolbar_downloads_and_rows_forward(self):
        self.assertEqual(self.manager.geometry(), self.forward["area"])
        for y, route in [(40, None), (110, "work"), (159, "work"), (160, None), (165, "friends"),
                         (619, None), (620, "download"), (659, "download"), (660, None), (709, None)]:
            self.assertEqual(self.manager.destination(self.lease, 40, y), route)
        self.manager.event("position", target="work", accepted=True)
        self.assertEqual(self.manager.phase, "forward-target")
        self.assertEqual(self.manager.target, "work")
        self.manager.event("drop")
        self.assertEqual(self.manager.phase, "receiving")
        self.manager.event("leave")
        self.assertEqual(self.manager.phase, "idle")

    def test_reflow_replacement_and_logout_invalidate_a_pending_drop(self):
        self.forward["rows"][0][-1] = "other"
        self.manager.configure(self.sid, self.client, self.download, self.forward)
        self.assertIsNone(self.manager.destination(self.lease, 40, 111))
        self.assertEqual(self.manager.destination(self.lease, 40, 200), "friends")
        self.sid = ("sid", 20)
        self.assertIsNone(self.manager.destination(self.lease, 40, 200))
        self.assertIsNone(self.manager.destination(self.lease, 40, 650))

    def test_malformed_or_overlapping_routes_never_replace_a_valid_lease(self):
        for extra in [[-1, 0, 30, 20, "bad"], [10, 140, 100, 80, "overlap"], [0, 625, 25, 8, "toolbar"],
                      [0, 0, 302, 6, "outside"], [2, 4, 45, 12, "file:///etc"], [10, 2, 33, 5, "work"]]:
            with self.assertRaises(DownloadError):
                self.manager.configure(self.sid, self.client, self.download,
                                       dict(self.forward, rows=self.forward["rows"] + [extra]))
        self.assertIs(self.manager.current(), self.lease)
        self.manager.configure(self.sid, self.client, None)
        self.assertIsNone(self.manager.geometry())

    def test_release_resolves_only_coordinates_and_never_downloads(self):
        self.manager.event("dwell", target="work", due=10)
        dest = {"xid": 25, "pid": 46, "point": [700, 550]}
        with patch("aggregate_forward.request_hover", return_value=dest) as resolve, patch.object(
                self.manager, "submit", side_effect=AssertionError("must not fetch the selection")):
            result = self.manager.hover(self.lease, "work", 71, 5, locate=True)
            self.assertEqual(result.result(1), dest)
            resolve.assert_called_once_with("work", 71, 5, (10, 110, 260, 50), locate=True)
            self.assertEqual(self.manager.phase, "receiving")

    def test_release_discards_delayed_result_on_leave_or_logout(self):
        for cancel in (lambda: self.manager.event("dwell", target="", due=0),
                       lambda: self.manager.configure(self.sid, self.client, None)):
            self.manager.event("dwell", target="work", due=10)
            def slow(*args, **kwargs):
                cancel()
                return dict(xid=25, pid=46, point=[700, 550])
            with patch("aggregate_forward.request_hover", side_effect=slow):
                result = self.manager.hover(self.lease, "work", 71, 5, locate=True)
                self.assertIsNone(result.result(1))


class HeldInputTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Exercise the shipped driver without importing the desktop stack.
        path = Path(__file__).resolve().parents[1] / "root/lsiopy/lib/python3.12/site-packages/selkies/input_handler.py"
        method = next(n for n in ast.walk(ast.parse(path.read_text(encoding="utf8")))
                      if isinstance(n, ast.AsyncFunctionDef) and n.name == "_land_chat_drag")
        scope = dict(asyncio=asyncio, Xlib=Record(X=Record(Button1Mask=256)), MOUSE_POSITION="move")
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), scope)
        self.land = scope["_land_chat_drag"]
        self.conn, root, self.rail, main, self.icon = (Mock() for _ in range(5))
        self.conn.screen.return_value.root = root
        self.conn.intern_atom.side_effect = lambda name: name
        self.conn.create_resource_object.return_value = main
        self.owner = Record(id=54)
        self.conn.get_selection_owner.return_value = self.owner
        self.coords = (120, 190)
        self.icon.get_attributes.return_value.override_redirect = True
        root.query_pointer.side_effect = lambda: Record(
            child=self.icon, mask=256, root_x=self.coords[0], root_y=self.coords[1])
        root.translate_coords.side_effect = lambda *args: Record(
            child=main if self.coords == (120, 190) else self.icon)
        self.values = {"_AXI_CHAT_HOVER": (1, 54), "_AXI_CHAT_ANCHOR": (),
                       "_AXI_CHAT_READY": (1, 54, 91, 25, 700, 540),
                       "_NET_ACTIVE_WINDOW": (91,), "_NET_WM_PID": (25,)}
        for win in (self.rail, main, root):
            win.get_property.side_effect = lambda atom, *args: Record(
                value=self.values[atom], format=32, bytes_after=0)

        def motion(action, coords):
            self.assertEqual(action, "move")
            self.coords = coords

        self.driver = Record(xdisplay=self.conn, send_mouse=Mock(side_effect=motion))

    async def test_drag_icon_does_not_block_motion_and_driver_keeps_button_held(self):
        self.assertEqual(await self.land(self.driver, self.rail, self.owner), (1, 1))
        self.assertEqual([c.args[1] for c in self.driver.send_mouse.call_args_list],
                         [(682, 540), (693, 540), (698, 540), (700, 540)])
        self.rail.change_property.assert_called_once_with("_AXI_CHAT_RELEASE", "CARDINAL", 32, [1, 54, 120, 190])

    async def test_copy_still_enters_editor_with_original_drag(self):
        self.values["_AXI_CHAT_READY"] = (1, 54, 1)
        asyncio.get_running_loop().call_later(.03, self.values.update,
                                              {"_AXI_CHAT_READY": (1, 54, 91, 25, 700, 540)})
        self.assertEqual(await self.land(self.driver, self.rail, self.owner), (1, 1))
        self.assertEqual(self.coords, (700, 540))
        self.rail.change_property.assert_called_once()

    async def test_copy_handoff_requires_explicit_failed_held_selection(self):
        self.values["_AXI_CHAT_READY"] = (1, 54, 0)
        self.assertEqual(await self.land(self.driver, self.rail, self.owner), (1, 11))
        self.driver.send_mouse.assert_not_called()
        self.rail.change_property.assert_called_once()

    async def test_release_during_native_alignment_accepts_only_same_visit_restoration(self):
        self.coords = (135, 260)
        self.values["_AXI_CHAT_ANCHOR"] = (1, 54, 135, 260, 120, 190)
        self.rail.change_property.side_effect = lambda *args: setattr(self, "coords", (120, 190))
        self.assertEqual(await self.land(self.driver, self.rail, self.owner), (1, 1))
        self.assertEqual(self.coords, (700, 540))
        self.assertEqual(self.rail.change_property.call_args.args[-1], [1, 54, 135, 260, 120, 190])
        self.coords = (135, 260)
        self.values["_AXI_CHAT_ANCHOR"] = (2, 54, 135, 260, 120, 190)
        self.driver.send_mouse.reset_mock()
        self.assertEqual(await self.land(self.driver, self.rail, self.owner), (1, 4))
        self.driver.send_mouse.assert_not_called()

    async def test_changed_owner_or_foreground_cancels_before_motion(self):
        self.conn.get_selection_owner.return_value = Record(id=91)
        await self.land(self.driver, self.rail, self.owner)
        self.conn.get_selection_owner.return_value = self.owner
        self.values["_NET_ACTIVE_WINDOW"] = (99,)
        await self.land(self.driver, self.rail, self.owner)
        self.driver.send_mouse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
