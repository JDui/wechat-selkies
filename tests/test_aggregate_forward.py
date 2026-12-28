"""Native drag routing with isolated selections and a scripted XDND client."""

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Record
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))
import aggregate_forward as relay
from container_download import DownloadError, Downloads
from xdnd_receiver import Hover, choose_type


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
        self.assertFalse(hover.update("work", 1.99))
        self.assertFalse(hover.update("friends", 2))
        self.assertFalse(hover.update("friends", 3.99))
        self.assertTrue(hover.update("friends", 4))
        self.assertFalse(hover.update("friends", 12))
        self.assertFalse(hover.update(None, 13))
        self.assertFalse(hover.update("friends", 14))
        self.assertTrue(hover.update("friends", 16))

    def test_dwell_status_reports_remaining_time_and_clears_on_leave(self):
        self.manager._sidecar_request = Mock(return_value=(200, {"ok": True}))
        with patch("container_download.time.monotonic", return_value=1) as now:
            self.manager.event("position", target="work", accepted=True)
            self.manager.event("dwell", target="work", due=3)
            for t, remaining in ((1, 2000), (1.6, 1400), (2.9, 100)):
                now.return_value = t
                state = self.manager.status(self.sid, self.client)
                self.assertEqual(state["hover_state"], "waiting")
                self.assertEqual(state["hover_ms"], remaining)
            self.manager.event("dwell", target="", due=0)
            self.assertIsNone(self.manager.status(self.sid, self.client)["hover_ms"])

    def test_only_toolbar_downloads_and_rows_forward(self):
        self.assertEqual(self.manager.geometry(), self.forward["area"])
        for y, route in [(40, None), (110, "work"), (159, "work"), (160, None), (165, "friends"),
                         (619, None), (620, "download"), (659, "download"), (660, None), (709, None)]:
            self.assertEqual(self.manager.destination(self.lease, 40, y), route)
        self.assertIsNone(choose_type("download", ["text/plain"]))
        self.assertEqual(choose_type("friends", ["text/plain"]), "text/plain")
        self.assertEqual(choose_type("work", ["text/plain", "text/uri-list"]), "text/uri-list")
        self.assertIsNone(choose_type(None, ["text/uri-list"]))
        self.manager.event("position", target="work", accepted=True)
        self.assertEqual(self.manager.phase, "forward-target")
        self.assertEqual(self.manager.target, "work")
        self.manager.event("drop")
        self.assertEqual(self.manager.phase, "receiving")
        self.assertIsNone(choose_type("work", ["application/private"]))
        self.manager.event("position", target="work", accepted=False, hover_only=True)
        self.assertEqual(self.manager.phase, "hover-target")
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

    def test_payload_accepts_only_native_bounded_types_and_authorized_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.enterContext(patch.dict(os.environ, SELKIES_DROP_SOURCE_ROOTS=str(root / "allowed")))
            (root / "allowed").mkdir()
            outside = root / "z.txt"
            outside.write_bytes(b"data")
            alias = root / "allowed" / "link"
            alias.symlink_to(root)
            good = root / "allowed" / "文件 1.txt"
            good.write_bytes(b"data")
            mime = "text/uri-list"
            self.assertEqual(relay.prepare(mime, good.as_uri().encode())[mime], (good.as_uri()+"\r\n").encode())
            for bad in [outside.as_uri(), (alias / outside.name).as_uri(), "https://example.test/remote"]:
                with self.assertRaises(ValueError):
                    relay.prepare(mime, bad.encode())
        self.assertEqual(relay.prepare("UTF8_STRING", b"sample")["text/plain"], b"sample")
        for mime, body in [("text/html", b"<a>"), ("image/png", b"bad"), ("text/plain", b"x"*65537),
                           ("text/plain", b"\x00"), ("UTF8_STRING", b"\xff")]:
            with self.assertRaises(ValueError):
                relay.prepare(mime, body)

    def test_forward_does_not_use_the_download_worker_or_http_copy(self):
        self.manager._sidecar_request = Mock()
        with patch("aggregate_forward.deliver", return_value=True) as deliver, patch(
                "container_download.threading.Thread", side_effect=lambda **opt: Record(start=opt["target"])):
            self.manager.forward(self.lease, "work", "text/plain", b"sample", 120)
            self.manager.event("received")
            self.manager.event("idle")
        self.manager._sidecar_request.assert_not_called()
        self.assertEqual(deliver.call_args.args[0], "work")
        self.assertEqual(self.manager.phase, "forwarded")


class TransferTests(unittest.TestCase):
    """Model toolkit Status, SelectionRequest and Finished on a private display."""
    def setUp(self):
        self.main, self.source = Mock(id=0x1401), Mock(id=0x2501)
        self.root, self.conn = Mock(), Mock()
        self.conn.display.info.resource_id_mask = 0xff
        self.conn.screen.return_value.root = self.root
        self.conn.intern_atom.side_effect = lambda name: name
        self.conn.create_resource_object.return_value = self.main
        self.root.create_window.return_value = self.source
        self.root.query_pointer.return_value = Record(mask=0, root_x=33, root_y=143)
        def warp(x, y):
            self.root.query_pointer.return_value = Record(mask=0, root_x=x, root_y=y)
        self.root.warp_pointer.side_effect = warp
        self.conn.get_selection_owner.side_effect = lambda _: self.source if self.source.set_selection_owner.called else 0
        self.main.get_property.side_effect = lambda atom, *_: Record(
            value=[5 if atom == "XdndAware" else 11], format=32)
        self.main.translate_coords.return_value.child = 0
        self.root.get_property.return_value.value = [self.main.id]
        self.recipient = Mock(id=self.main.id + 3)
        self.events = [
            Record(type=33, client_type="XdndStatus", data=(32, [self.main.id, 1, 0, 0, "XdndActionCopy"])),
            Record(type=30, requestor=self.recipient, selection="XdndSelection", target="text/plain", property=40, time=5),
            Record(type=33, client_type="XdndFinished", data=(32, [self.main.id, 1, "XdndActionCopy"])),
        ]
        self.conn.pending_events.side_effect = lambda: len(self.events)
        self.conn.next_event.side_effect = lambda: self.events.pop(0)
        lib = Record(X=Record(Button1Mask=256, AnyPropertyType=0, InputOnly=2, CopyFromParent=0,
                              CurrentTime=0, SelectionClear=29, ClientMessage=33, SelectionRequest=30, NONE=0),
                     Xatom=Record(WINDOW=33, CARDINAL=6, ATOM=4), display=Record(Display=lambda: self.conn),
                     protocol=Record(event=Record(ClientMessage=Record, SelectionNotify=Record)))
        self.enterContext(patch.dict(sys.modules, {"Xlib": lib}))
        self.enterContext(patch("aggregate_forward._server_time", return_value=12345))
        self.destination = dict(pid=11, xid=self.main.id, epoch=15, point=[710, 620])
        self.verify = self.enterContext(patch("aggregate_forward._destination", return_value=self.destination))

    def transfer(self):
        return relay.deliver("work", {"text/plain": b"sample"}, 76, lambda: True)

    def test_copy_requires_native_acceptance_and_receipt(self):
        self.assertTrue(self.transfer())
        self.recipient.change_property.assert_called_once_with(40, "text/plain", 8, b"sample")
        sequence = [call.args[0].client_type for call in self.main.send_event.call_args_list]
        self.assertEqual(sequence, ["XdndEnter", "XdndPosition", "XdndDrop"])
        self.assertEqual(self.verify.call_count, 3)
        self.assertEqual([c.args for c in self.root.warp_pointer.call_args_list], [(710, 620), (33, 143)])
        self.source.destroy.assert_called_once()

    def test_drop_uses_actual_editor_center_and_rejects_a_moved_window(self):
        self.destination.update(point=[651, 591], frame=[0, 0, 1000, 700, 300])
        self.verify.side_effect = [self.destination, {**self.destination, "point": [650, 638]},
                                   {**self.destination, "frame": [20, 0, 1000, 700, 300]}]
        self.assertFalse(self.transfer())
        position = self.main.send_event.call_args_list[1].args[0]
        self.assertEqual(position.data[1][2], (651 << 16) | 591)
        self.recipient.change_property.assert_not_called()

    def test_chat_switch_before_selection_request_withholds_payload(self):
        self.verify.side_effect = [self.destination, self.destination, None]
        self.assertFalse(self.transfer())
        self.recipient.change_property.assert_not_called()

    def test_unrelated_requestor_cannot_receive_selection(self):
        self.recipient.id = 0x1501
        self.assertFalse(self.transfer())
        self.recipient.change_property.assert_not_called()

    def test_early_rejection_allows_another_motion_but_only_one_drop(self):
        self.events.insert(0, Record(type=33, client_type="XdndStatus",
                                     data=(32, [self.main.id, 0, 0, 0, 0])))
        self.assertTrue(self.transfer())
        messages = [call.args[0] for call in self.main.send_event.call_args_list]
        self.assertEqual([event.client_type for event in messages],
                         ["XdndEnter", "XdndPosition", "XdndPosition", "XdndDrop"])
        self.assertEqual(messages[1].data[1][3], 12345)
        self.assertEqual(messages[-1].data[1][2], 12345)
        self.recipient.change_property.assert_called_once()

    def test_reject_move_action_and_do_not_release_data(self):
        self.events[0].data[1][-1] = "XdndActionMove"
        self.assertFalse(self.transfer())
        self.assertEqual(self.main.send_event.call_args.args[0].client_type, "XdndLeave")
        self.recipient.change_property.assert_not_called()
