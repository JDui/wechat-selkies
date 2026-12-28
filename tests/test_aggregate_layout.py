"""Test client geometry without accessing a user's display or accounts."""

from contextlib import nullcontext
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))
from aggregate_windows import AggregateWindows, _Client, _Original, titlebar_height


class MainWindowGeometryTests(unittest.TestCase):
    def setUp(self):
        xlib = SimpleNamespace(X=SimpleNamespace(AnyPropertyType=0, StructureNotifyMask=1),
                               Xutil=SimpleNamespace(PMaxSize=32, PMinSize=16))
        patches = (patch.dict(sys.modules, {"Xlib": xlib}),
                   patch.dict(os.environ, SELKIES_AGGREGATE_WECHAT_TITLEBAR="34",
                              SELKIES_AGGREGATE_QQ_TITLEBAR="32"))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        windows = self.windows = AggregateWindows()
        windows._session = nullcontext
        windows._root = Mock()
        windows._conn = Mock()
        windows._first = Mock(return_value=12)
        windows._atom = lambda name: name
        windows._remove_frame = Mock()
        self.current = (30, 20, 820, 630)
        windows._geometry = lambda win: self.current
        windows._move = Mock(side_effect=lambda win, rect: setattr(self, "current", rect))
        self.win = Mock(id=12)
        self.win.get_full_property.return_value = None

    def apply(self, app, width=290, fixed=(), overlay=False, inset=300):
        client = _Client(self.win, (app, 12, 22), set(), fixed, 160, 100)
        state = {"active_id": 14 if overlay else 12, "active": "other" if overlay else app, "hidden": set()}
        self.windows._scan = Mock(return_value=(state, {app: client}, (0, 0, 1280, 720), {}, {}))
        self.windows.apply(app, focus=not overlay, left_inset=inset, native_width=width)
        return self.current

    def test_lift_chat_and_recover_full_height_on_return_to_native_list(self):
        self.assertEqual(self.apply("wechat"), (10, -34, 1270, 754))
        self.assertEqual(self.apply("wechat", width=0, inset=0), (0, 0, 1280, 720))
        self.assertEqual(self.apply("qq", inset=68), (-222, -32, 1502, 752))
        self.assertEqual(self.apply("qq", width=0, fixed=(380, 460)), (600, 130, 380, 460))
        self.assertEqual(self.apply("qq", fixed=(950, 720))[1:], (-32, 950, 720))

    def test_never_reposition_a_viewer_or_the_main_client_behind_it(self):
        self.apply("wechat", overlay=True)
        self.windows._move.assert_not_called()
        for app, title in (("wechat", "微信"), ("qq", "QQ")):
            self.win.get_wm_class.return_value = (app, app)
            self.win.get_wm_transient_for.return_value = None
            self.win.get_attributes.return_value.override_redirect = False
            self.win.get_wm_normal_hints.return_value = None
            self.windows._title = lambda win: title
            for role in (b"image-viewer", b"video_preview", b"popup", b"main"):
                self.windows._prop = lambda win, name: role if name == "WM_WINDOW_ROLE" else ()
                self.assertEqual(self.windows._client(self.win, 12) is not None, role == b"main")

    def test_restore_only_size_limits_that_are_still_ours(self):
        client = _Client(self.win, ("qq", 12, 22), set(), (), 160, 100)
        saved = _Original(self.current, set())
        original = (32, 0, 0, 0, 0, 160, 100, 1280, 720)
        prop = SimpleNamespace(format=32, property_type=11, value=original)
        self.win.get_full_property.return_value = prop
        self.win.change_property.side_effect = lambda *args: setattr(prop, "value", args[-1])
        for external in (False, True):
            self.windows._fit_size(client, saved, (1280, 720), (1450, 752))
            self.assertEqual(prop.value[-2:], (1450, 752))
            if external:
                prop.value = original[:-1] + (680,)
            self.windows._fit_size(client, saved)
            self.assertEqual(prop.value, original[:-1] + ((680 if external else 720),))
            self.assertFalse(saved.size_hint)

    def test_titlebar_is_configurable_and_requires_a_native_pane(self):
        for text, height in (("-2", 0), ("0", 0), ("42", 42), ("1000", 96), ("x", 32)):
            os.environ["SELKIES_AGGREGATE_QQ_TITLEBAR"] = text
            self.assertEqual(titlebar_height("qq", 240), height)
            self.assertEqual(titlebar_height("qq", 0), 0)
