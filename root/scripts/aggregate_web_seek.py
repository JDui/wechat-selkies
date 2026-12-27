"""Locate an already indexed conversation in a virtual Chromium list.

Screen coordinates below are AT-SPI scroll destinations for a live component.
They are never used as mouse coordinates. Activation uses a new page read.
"""

import time

from aggregate_paging import fingerprint

_COMPONENT = "org.a11y.atspi.Component"


def _pitch(rows):
    # Clipped first/last rows and alternating heights are unsuitable for a
    # single absolute displacement. Keep the native step-by-step route.
    rects = [row.get("rect") for row in rows]
    if not all(rects) or len(rects) < 3:
        return None
    x, y, width, height = rects[0]
    step = rects[1][1] - y
    if not 16 <= height <= step <= 256 or width < 65:
        return None
    for i, rect in enumerate(rects):
        if rect != (x, y + i * step, width, height):
            return None
    return step


def _edge_walk(tree, listing, paths, order, start, target, allowed):
    # Use only the two endpoints of each intermediate viewport. Each anchor
    # must still be a child of this list and correspond to a known item.
    # Only an independently verified full destination can be clicked.
    size = len(paths)
    offsets = {key: i for i, key in enumerate(order)}
    forward = target >= start + size
    edge, anchor = (2, -1) if forward else (3, 0)
    moved = False
    for _ in range(48):
        if start <= target < start + size:
            return moved
        if not (target >= start + size if forward else target < start):
            break
        if (tree.children(listing, size, check_count=True) != paths or tree.partial
                or not tree.belongs(paths[anchor], listing)):
            break
        item = paths[anchor]
        row = tree.row("qq", item)
        boundary = start + size - 1 if forward else start
        if (not row or fingerprint("qq", row) != order[boundary] or not row.get("showing")
                or not row.get("label") or tree.partial or not allowed()):
            break
        if not tree.call(item, _COMPONENT, "ScrollTo", "(u)", (edge,)):
            raise RuntimeError("Unconfirmed navigation step")
        moved = True
        until = time.monotonic() + .16
        while time.monotonic() < until:
            time.sleep(.003)
            if tree.label(item) != row["label"]:
                break
        else:
            break
        first, last = (tree.row("qq", p) for p in (paths[0], paths[-1]))
        next_start = offsets.get(fingerprint("qq", first))
        if (next_start is None or not 0 < (next_start - start) * (1 if forward else -1) < size
                or offsets.get(fingerprint("qq", last)) != next_start + size - 1):
            break
        start = next_start
    if moved:
        raise RuntimeError("Unable to confirm intermediate page")
    return False


def seek_web(tree, listing, frame, paths, initial, start, target, order, allowed, *, restore_start=None):
    rows = initial["rows"]
    size = len(rows)
    if (size != len(paths) or not all(row.get("web") and row.get("showing") for row in rows)
            or tree.children(listing, size, check_count=True) != paths or tree.partial):
        return False
    box, window = tree.rect(listing), tree.rect(frame)
    if (not box or not window or not -4 <= box[0] - window[0] <= window[2] * .4
            or box[0] + box[2] > window[0] + window[2] - 100):
        return False
    for i in (0, -1):
        if (not tree.belongs(paths[i], listing) or not tree.supports(paths[i], _COMPONENT)
                or tree.rect(paths[i]) != rows[i].get("rect")
                or fingerprint("qq", tree.row("qq", paths[i])) != fingerprint("qq", rows[i])):
            raise RuntimeError("Conversation boundary changed")
    pitch = _pitch(rows)
    destination = max(0, min(target - size // 2, len(order) - size))
    if restore_start is not None:
        if not 0 <= restore_start <= len(order) - size:
            return False
        destination = restore_start
    anchor = 0 if destination < start else -1
    item = paths[anchor]
    interface = tree.interface(item, _COMPONENT) if pitch else None
    if interface is None or interface.find("./method[@name='ScrollToPoint']") is None:
        if restore_start is not None or tree.partial:
            return False
        return _edge_walk(tree, listing, paths, order, start, target, allowed)
    x, y, _, _ = rows[anchor]["rect"]
    requested = y - (destination - start) * pitch
    if (tree.partial or tree.rect(item) != rows[anchor]["rect"]
            or destination == start or not allowed()):
        return False
    if tree.call(item, _COMPONENT, "ScrollToPoint", "(uii)", (0, x, requested)) is not True:
        raise RuntimeError("Unconfirmed component scroll")
    return True
