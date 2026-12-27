"""Verify the index using the production scanner and a synthetic AT-SPI tree."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root" / "scripts"))

from aggregate_accessibility import _ROOT, _Tree, AccessibleChats
from aggregate_index import ChatIndex


APP = "wechat"
PID = 11
OWNER = ":1.10"
FRAME = "/frame"
LIST = "/list"
FRAME_RECT = (0, 0, 980, 720)
LIST_RECT = (60, 50, 230, 610)


def label(title, preview="Initial preview"):
    return f"{title}\n{preview}\n2024/12/12 09:12"


class FakeTree(_Tree):
    def __init__(self, labels):
        super().__init__(None, None, None, None)
        self.labels = labels

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        if method == "GetConnectionUnixProcessID":
            return PID if args == (OWNER,) else None
        if method == "GetChildren":
            if name == "org.a11y.atspi.Registry":
                return [(OWNER, _ROOT)]
            children = {_ROOT: [FRAME], FRAME: [LIST], LIST: self.labels}
            return [(OWNER, child) for child in children.get(path, ())]
        if method == "GetRoleName":
            return {FRAME: "frame", LIST: "list"}.get(path, "list item")
        if method == "GetExtents":
            return {FRAME: FRAME_RECT, LIST: LIST_RECT}.get(path)
        if method == "GetState":
            return [0]
        return None

    def prop(self, path, field):
        if field == "Name":
            return {FRAME: "WeChat", LIST: "Chats"}.get(path, self.labels.get(path))
        if field == "ChildCount" and path == LIST:
            return len(self.labels)
        return None


class AggregateIndexTests(unittest.TestCase):
    def setUp(self):
        self.labels = {}
        self.provider = AccessibleChats()
        tree = patch.object(self.provider, "_tree", side_effect=lambda _: FakeTree(self.labels))
        tree.start()
        self.addCleanup(tree.stop)
        self.index = ChatIndex()
        self.index.reconcile({"available": [APP], "pids": {APP: PID}})

    def scan_and_merge(self):
        read = self.provider.scan(APP, PID)
        self.assertEqual(read["status"], "ready")
        self.index.sources[APP].replace(APP, read, FRAME_RECT, {})
        return read, self.index.view(APP)["conversations"]

    def test_rotating_batches_collect_all_paths_and_drop_a_deleted_tail(self):
        self.labels.update({f"/row/{i}": label(f"Chat {i}") for i in range(245)})
        read, chats = self.scan_and_merge()
        self.assertGreater(len(read["rows"]), 0)
        self.assertLess(len(chats), 245)
        for _ in range(5):
            _, chats = self.scan_and_merge()
            if len(chats) == 245:
                break
        self.assertEqual([chat["title"] for chat in chats], [f"Chat {i}" for i in range(245)])
        tail = chats[-1]

        del self.labels["/row/244"]
        _, chats = self.scan_and_merge()
        self.assertEqual(len(chats), 244)
        self.assertNotIn(tail, chats)
        self.assertIsNone(self.index.lookup(tail["id"]))

    def test_preview_change_breaks_a_same_minute_tie_without_changing_id(self):
        self.labels.update({"/row/0": label("First"), "/row/1": label("Second")})
        _, chats = self.scan_and_merge()
        first, second = chats
        self.assertEqual((first["title"], second["title"]), ("First", "Second"))
        self.assertEqual(first["updated_at"], second["updated_at"])

        self.labels["/row/1"] = label("Second", "New preview")
        _, chats = self.scan_and_merge()
        self.assertEqual([chat["id"] for chat in chats], [second["id"], first["id"]])
        self.assertEqual(chats[0]["preview"], "New preview")
        self.assertEqual(chats[0]["updated_at"], second["updated_at"])
