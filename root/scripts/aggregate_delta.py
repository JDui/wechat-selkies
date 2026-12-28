"""Bounded revision history. Keep old token order, never old messages or pictures."""

from collections import deque


def order_runs(previous, current):
    """Copy consecutive spans by [offset, length] and spell out new tokens."""
    offsets = {token: n for n, token in enumerate(previous)}
    result = []
    for token in current:
        pos = offsets.get(token)
        if pos is None:
            result.append(token)
        elif result and isinstance(result[-1], list) and sum(result[-1]) == pos:
            result[-1][1] += 1
        else:
            result.append([pos, 1])
    return result


class RevisionLog:
    def __init__(self):
        self.clear()

    def clear(self):
        self._history = deque(maxlen=8)
        self._order = ()
        self._changed = {}
        self._current = None
        self._group_since = 0
        self._rows = {}

    def record(self, snapshot):
        if not snapshot["enabled"]:
            self.clear()
            return
        revision = snapshot["revision"]
        entries = snapshot["conversations"]
        if self._current is None or entries is not self._current["conversations"]:
            rows = {item["id"]: item for item in entries}
            if len(rows) != len(entries):
                self.clear()
                return
            self._changed = {token: self._changed[token] if item == self._rows.get(token)
                             else revision for token, item in rows.items()}
            self._rows = rows
            order = tuple(rows)
            if self._order != order:
                self._order = order
        self._history.append((revision, self._order, entries is (self._current or {}).get("conversations")))
        if snapshot.get("group") is not (self._current or {}).get("group"):
            self._group_since = revision
        self._current = snapshot

    def patch(self, snapshot, base, portraits):
        # Called under the delivery lock. An unknown, expired or cross-session
        # base always gets a complete snapshot from the normal viewer path.
        if snapshot is not self._current or base >= snapshot["revision"]:
            return None
        previous = next((order for rev, order, _ in self._history if rev == base), None)
        if previous is None:
            return None
        updates = []
        if any(not same for rev, _, same in self._history if rev > base):
            for token, changed in self._changed.items():
                if changed <= base:
                    continue
                item = self._rows[token]
                image = portraits.get((item["app"], token))
                if image and image[1] <= base and image[0] == item.get("avatar"):
                    item = {**item, "avatar": True}
                updates.append(item)
            if len(updates) > max(16, len(self._rows) // 2):
                return None
        patch = {"base": base, "rows": updates}
        if previous != self._order:
            patch["order"] = order_runs(previous, self._order)
        result = {k: v for k, v in snapshot.items() if k != "conversations"}
        if snapshot.get("group") and self._group_since <= base:
            # A parent notification must not resend a whole unchanged group.
            result["group"] = {"id": snapshot["group"]["id"], "reuse": True}
        result["delta"] = patch
        return result
