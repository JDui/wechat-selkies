"""Seek within an already verified Qt navigation model, without selecting a row."""


def seek_qt(tree, listing, frame, paths, initial, start, target, count, allowed, *, restore_start=None):
    """Write one absolute row offset, or return False without any write.

    The caller holds the provider lock and has just verified the native page
    against the ordered catalog. A successful reply still requires the caller
    to re-read the destination before it can be used for navigation.
    """
    rows = initial.get("rows") or ()
    size = len(rows)
    if (any(type(n) is not int for n in (start, target, count))
            or not 2 <= size <= 48 or len(paths) != size or len(set(paths)) != size
            or not 0 <= target < count or not 0 <= start <= count - size or count <= size
            or initial.get("status") not in ("ready", "partial")
            or any(initial.get(flag) for flag in ("capped", "pending", "unstable"))
            or tree.partial or not frame or not listing):
        return False

    last = count - size
    if restore_start is not None:
        if type(restore_start) is not int or not 0 <= restore_start <= last:
            return False
        destination = restore_start
    else:
        if start <= target < start + size:
            return False
        destination = max(0, min(target - size // 2, last))
    if destination == start:
        return False

    # Qt Table may only count the mounted slots. A larger advertised count
    # must agree with the verified catalog, never a partially observed range.
    totals = {initial.get("declared"), *(row.get("set_size") for row in rows)} - {None}
    if totals - {size, count} or len(totals) > 1:
        return False
    origin = start if count in totals else 0
    for i, (path, row) in enumerate(zip(paths, rows)):
        if (row.get("key") != tree.name + path or row.get("web")
                or row.get("position") not in (None, origin + i + 1)):
            return False

    box, window = tree.rect(listing), tree.rect(frame)
    if not box or not window or not -4 <= box[0] - window[0] <= window[2] * .4:
        return False
    verified = tree.row_scrollbar(listing, paths, box, window)
    if not verified or tree.partial:
        return False
    bar, offset, maximum = verified
    if offset != start or maximum != last:
        return False

    # The model can change while the geometry and direct parent links are
    # being inspected. Check the bounds and current offset again at dispatch.
    for field, expected in (("MinimumValue", 0), ("MaximumValue", last),
                            ("MinimumIncrement", 1), ("CurrentValue", start)):
        value = tree.value(bar, field)
        if not isinstance(value, float) or value != expected:
            return False
    if not allowed():
        return False
    args = ("org.a11y.atspi.Value", "CurrentValue", tree.glib.Variant("d", float(destination)))
    if tree.call(bar, "org.freedesktop.DBus.Properties", "Set", "(ssv)", args) is not True:
        # A request was dispatched. Do not let the caller treat an uncertain
        # outcome as permission to issue another, relative scroll.
        raise RuntimeError("Qt navigation offset was not acknowledged")
    return True
