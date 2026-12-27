"""Bounded AT-SPI paging. Only the provider may issue a targeted ScrollTo.

Native object paths identify mounted slots, which are often recycled on scroll.
Page overlap and fresh row fingerprints establish continuity instead. No path
from the collected history can be used as an activation target.
"""

import time

from aggregate_labels import parse_row


_NEXT, _PREVIOUS = 2, 3  # Last row to top, first row to bottom.
_MAX_TURNS = 100


def fingerprint(app, row):
    if not isinstance(row, dict):
        return None
    data = parse_row(app, row)
    if data and data["title"]:
        return data["title"], data["preview"][:320], data["time"]
    return None


class _Stop(Exception):
    def __init__(self, reason="partial"):
        self.reason = reason


class _Page:
    """One ordered, internally consistent view. Position is optional."""

    def __init__(self, app, raw):
        self.raw = raw
        self.rows = raw.get("rows") or ()
        if (raw.get("status") not in ("ready", "partial") or not 1 <= len(self.rows) <= 48
                or any(raw.get(flag) for flag in ("capped", "unstable", "pending"))):
            raise _Stop()
        self.keys = tuple(fingerprint(app, row) for row in self.rows)
        if None in self.keys or len(set(self.keys)) != len(self.keys):
            raise _Stop()
        sizes = {raw.get("declared"), *(row.get("set_size") for row in self.rows)} - {None, 0}
        positions = tuple(row.get("position") for row in self.rows)
        if len(sizes) > 1:
            raise _Stop()
        size = next(iter(sizes), None)
        if size and size < len(self.rows):
            raise _Stop()
        if any(positions) and (not all(positions) or positions[0] < 1
                              or any(b != a + 1 for a, b in zip(positions, positions[1:]))
                              or size and positions[-1] > size):
            raise _Stop()
        # A browser may synthesize 1..N of N on *every* virtual page.
        self.total = size if size and size > len(self.rows) else None
        self.start = positions[0] if self.total else None
        self.signature = self.keys, positions, size

    def boundary(self, edge):
        if not self.start:
            return False
        return self.start == 1 if edge == _PREVIOUS else self.start + len(self.rows) - 1 == self.total


def _shift(before, after, edge):
    """Find one unambiguous suffix/prefix join, including short last steps."""
    if before.signature == after.signature:
        return 0
    left, right = (before, after) if edge == _NEXT else (after, before)
    if left.total != right.total or bool(left.start) != bool(right.start):
        raise _Stop()
    try:
        distance = left.keys.index(right.keys[0])
    except ValueError:
        raise _Stop() from None
    overlap = len(left.keys) - distance
    if (not distance or left.keys[distance:] != right.keys[:overlap]
            or left.start and right.start - left.start != distance):
        raise _Stop()
    return distance if edge == _NEXT else -distance


class _Walk:
    def __init__(self, provider, app, pid, initial, allowed, seconds):
        self.provider, self.app, self.pid = provider, app, pid
        self.handle = initial.get("handle")
        if not self.handle:
            raise _Stop("unsupported")
        self.allowed = allowed
        self.end = time.monotonic() + seconds
        self.limit = self.end
        self.origin = self.current = _Page(app, initial)
        self.offset = self.turns = 0
        self.confirmed = False
        self.acknowledged = False
        self.restoring = False
        self.rows = {}
        self.positions = {}

    def check(self):
        if not self.allowed():
            raise _Stop("interrupted")
        if time.monotonic() >= self.limit:
            raise _Stop()

    def pause(self, seconds):
        self.check()
        time.sleep(seconds)
        self.check()

    def sample(self, edge=None):
        """Require consecutive equal snapshots and a contiguous page join."""
        began = time.monotonic()
        previous = None
        for _ in range(12):
            self.check()
            try:
                raw = self.provider.page(self.app, self.pid)
            except TimeoutError:
                raw = {}
            self.check()
            if raw.get("handle") and raw["handle"] != self.handle:
                raise _Stop("interrupted")
            try:
                if raw.get("handle") != self.handle:
                    raise _Stop()
                candidate = _Page(self.app, raw)
                delta = _shift(self.current, candidate, edge) if edge else 0
            except _Stop:
                previous = None
            else:
                # Chromium acknowledges ScrollTo before a virtual list has
                # published its new labels. An unchanged boundary needs time.
                if previous == candidate.signature and (not edge or delta or time.monotonic() - began >= .45):
                    return candidate, delta
                previous = candidate.signature
            # A slow D-Bus reply must leave time for the independent second
            # observation. Recovery can spend more of the reserved budget.
            if time.monotonic() - began > (5.0 if self.restoring else 3.2):
                break
            self.pause(.055)
        raise _Stop()

    def accept(self, page, offset):
        # A reused key outside the seam, or a change to any already visited
        # position, invalidates the traversal. Never join two such snapshots.
        for i, key in enumerate(page.keys, offset):
            if self.positions.get(key, i) != i or (i in self.rows and self.positions.get(key) != i):
                raise _Stop()
        for i, (key, row) in enumerate(zip(page.keys, page.rows), offset):
            self.rows[i] = row
            self.positions[key] = i
        self.current, self.offset, self.confirmed = page, offset, True

    def begin(self):
        first, _ = self.sample()
        if first.signature != self.origin.signature:
            raise _Stop("interrupted")
        self.accept(first, 0)

    def directions(self, hint):
        # Last known native order can save a round trip when the client
        # opens in the middle. It is never used to address a row.
        if hint in (-1, 1):
            backwards = hint == -1
        elif self.origin.start:
            before = self.origin.start - 1
            after = self.origin.total - before - len(self.origin.rows)
            backwards = before < after
        else:
            backwards = False
        return (_PREVIOUS, _NEXT) if backwards else (_NEXT, _PREVIOUS)

    def step(self, edge, anchor=None):
        self.check()
        if self.turns >= _MAX_TURNS:
            raise _Stop()
        page = self.current.raw
        if anchor is not None:
            page = {**page, "anchor": anchor}
        self.turns += 1
        self.confirmed = False
        acknowledged = self.provider.turn(self.app, self.pid, page, edge,
                                          lambda: self.allowed() and time.monotonic() < self.limit)
        self.check()
        self.pause(.08)
        candidate, delta = self.sample(edge)
        self.accept(candidate, self.offset + delta)
        self.acknowledged = acknowledged
        # Some implementations return False at an already reached edge.
        # A changed page after a negative acknowledgement is not trustworthy.
        if not acknowledged and delta:
            raise _Stop()
        return bool(delta)

    def _return_to_origin(self):
        # After collection the whole interval back to the user's first page
        # is already known. A single verified scroll avoids replaying every
        # intermediate page (and a second chance for each one to time out).
        seek = getattr(self.provider, "seek", None)
        if not self.offset or not callable(seek) or self.turns >= _MAX_TURNS:
            return
        self.check()
        base = min(self.rows)
        order = tuple(sorted(self.positions, key=self.positions.get))
        if not seek(self.app, self.pid, self.current.raw, self.offset - base, -base, order,
                    lambda: self.allowed() and time.monotonic() < self.limit, restore_start=-base):
            return
        self.turns += 1
        self.confirmed = False
        # Allow a delayed virtual model to catch up. Never send a second
        # write until a pair of reads confirms the actual new position.
        self.pause(.045)
        for _ in range(3):
            page, _ = self.sample()
            offset = self.positions.get(page.keys[0])
            if offset == self.offset:
                continue
            if offset is None or abs(offset) >= abs(self.offset):
                raise _Stop()
            if any(self.positions.get(key) != i for i, key in enumerate(page.keys, offset)):
                raise _Stop()
            self.accept(page, offset)
            return
        raise _Stop()

    def restore(self, *, collected=False):
        """Re-find the original first/last row, including mid-page starts."""
        self.limit = self.end
        self.restoring = True
        try:
            if not self.confirmed:
                if not self.turns:
                    return True
                page, _ = self.sample()
                # After an interrupted backward read only the *last* row
                # might overlap the trusted range. Every shared row must
                # imply the same offset before any restorative turn.
                offsets = {self.positions[key] - i for i, key in enumerate(page.keys)
                           if key in self.positions}
                if len(offsets) != 1:
                    return False
                self.accept(page, offsets.pop())
            if collected:
                self._return_to_origin()
            while self.offset:
                old = self.offset
                # On the last step the original first or last item can be
                # *inside* this viewport, not necessarily one of its edges.
                anchor = -old if old < 0 else len(self.origin.rows) - 1 - old
                if not 0 <= anchor < len(self.current.rows):
                    anchor = None
                self.step(_NEXT if old < 0 else _PREVIOUS, anchor)
                if abs(self.offset) >= abs(old):
                    return False
            return self.current.signature == self.origin.signature
        except Exception:
            return False


def collect(provider, app, pid, initial, allowed, progress, *, on_page=None):
    """Collect a bounded range; publish it only after verified restoration."""
    walk = None
    status = "partial"
    verified = ()
    try:
        walk = _Walk(provider, app, pid, initial, allowed, 60)
        walk.begin()
        progress(len(walk.rows))
        # Some Qt models only expose the mounted slots as their table size.
        # A verified row scrollbar gives independent limits even when that
        # table advertises the same 1..N on every page.
        read_range = getattr(provider, "row_range", None)
        bounds = read_range(app, pid, walk.current.raw) if callable(read_range) else None
        if bounds:
            first, last = -bounds[0], bounds[1] - bounds[0]
        # Reserve a return path even when a list keeps growing at its tail.
        for edge in (_PREVIOUS, _NEXT):
            stalled = False
            while not walk.current.boundary(edge):
                if bounds:
                    if not first <= walk.offset <= last:
                        raise _Stop()
                    if walk.offset == (first if edge == _PREVIOUS else last):
                        break
                if walk.turns >= _MAX_TURNS // 2 or time.monotonic() >= walk.end - 28:
                    # The sole partial result allowed to contain extra rows:
                    # a clean, contiguous traversal cut short by our budget.
                    # Do not include any new slots seen during restoration.
                    verified = sorted(walk.rows)
                    raise _Stop()
                if not walk.step(edge):
                    # A timed-out request or a lagging view is not an end
                    # marker. Only retry a scroll after stable re-observation.
                    if bounds or walk.current.start or not walk.acknowledged:
                        if stalled:
                            raise _Stop()
                        stalled = True
                        continue
                    break
                stalled = False
                progress(len(walk.rows))
                # Only an already confirmed page is eligible. Do not request
                # any extra movement, or spend the return budget on pictures.
                if on_page and time.monotonic() < walk.end - 30:
                    walk.check()
                    try:
                        on_page(walk.current.raw)
                    except Exception:
                        pass  # Decorations are optional, restoration is not.
        if bounds and (len(walk.rows) != bounds[1] + len(walk.origin.rows)
                       or read_range(app, pid, walk.current.raw) != (bounds[1], bounds[1])):
            raise _Stop()
        if walk.origin.total and len(walk.rows) != walk.origin.total:
            raise _Stop()
        verified = sorted(walk.rows)
        status = "supplemented" if len(walk.rows) > len(walk.origin.rows) else "unsupported"
    except _Stop as stop:
        status = stop.reason
    except Exception:
        pass  # Disconnected clients must not expose any cached row data.
    restored = walk.restore(collected=True) if walk and status != "interrupted" else bool(walk and not walk.turns)
    if not allowed():
        status = "interrupted"
    elif not restored and status == "supplemented":
        status = "partial"
    rows = []
    if restored and status != "interrupted" and walk.confirmed:
        rows = [walk.rows[i] for i in verified] if verified else list(walk.current.rows)
    return {"status": status, "rows": rows, "restored": restored}


def _offset(page, offsets, order):
    """Only a contiguous live page can confirm a cached position."""
    start = offsets.get(page.keys[0])
    if (start is None or page.keys != order[start:start + len(page.keys)]
            or (page.start and page.start != start + 1)
            or (page.total and page.total != len(order))):
        raise _Stop()
    return start


def _seek(provider, app, pid, initial, target, order, allowed):
    """NotImplemented means no scroll was dispatched and a normal walk is safe."""
    order = tuple(order)
    offsets = {key: i for i, key in enumerate(order)}
    if len(offsets) != len(order) or target not in offsets or not initial.get("handle"):
        return None
    origin = _Page(app, initial)
    start = _offset(origin, offsets, order)
    index = offsets[target]
    if not allowed():
        return None
    if target not in origin.keys:
        current = provider.page(app, pid)
        if (not allowed() or current.get("handle") != initial["handle"]
                or _Page(app, current).signature != origin.signature):
            return None
        if not provider.seek(app, pid, current, start, index, order, allowed):
            return NotImplemented if allowed() else None
    # Acknowledgement can precede rendering. Verify the target, neighbours
    # and mounted order twice, independently of the later click checks.
    previous = None
    deadline = time.monotonic() + .85
    while time.monotonic() < deadline and allowed():
        raw = provider.page(app, pid)
        if not allowed() or raw.get("handle") != initial["handle"]:
            return None
        try:
            page = _Page(app, raw)
            offset = _offset(page, offsets, order)
        except _Stop:
            previous = None
        else:
            if target in page.keys and len(page.keys) > 1:
                if previous == page.signature:
                    return raw if allowed() else None
                confirm = getattr(provider, "confirm_destination", None)
                if app == "qq" and callable(confirm):
                    time.sleep(.010)
                    if not allowed():
                        return None
                    checked = confirm(app, pid, raw, index - offset)
                    if checked is True:
                        return raw if allowed() else None
                    if checked is not NotImplemented:
                        previous = None
                        continue
                previous = page.signature
            elif offset != start and previous == page.signature:
                if app == "wechat" and allowed():
                    provider.seek(app, pid, raw, offset, index, order, allowed, restore_start=start)
                return None
            else:
                previous = page.signature
        time.sleep(.008)
    return None


def locate(provider, app, pid, initial, target, allowed, *, catalog=()):
    """Find a fresh page for an explicit click. Never activate a slot here."""
    walk = None
    try:
        if catalog and callable(getattr(provider, "seek", None)):
            result = _seek(provider, app, pid, initial, target, catalog, allowed)
            if result is not NotImplemented:
                return result
        walk = _Walk(provider, app, pid, initial, allowed, 18)
        walk.limit -= 2
        walk.begin()
        neighbors = initial.get("neighbors")
        for edge in walk.directions(initial.get("direction")):
            while True:
                keys = walk.current.keys
                if target in keys:
                    i = keys.index(target)
                    if neighbors and (len(keys) < 2 or (i and keys[i - 1] != neighbors[0])
                                      or (i + 1 < len(keys) and keys[i + 1] != neighbors[1])):
                        raise _Stop()
                    walk.check()
                    return walk.current.raw
                if walk.current.boundary(edge) or not walk.step(edge):
                    break
    except Exception:
        pass
    if walk:
        walk.restore()
    return None
