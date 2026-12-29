"""Resolve a native destination without reading or replacing XdndSelection."""

from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
import select
import time

from xdnd_receiver import (ANCHOR_ATOM, HANDOFF_ATOM, HOVER_ATOM, OFFER_ATOM,
                           PARK_ATOM, PARK_REQUEST, drag_log)


def request_hover(token, window, serial, box, *, locate=False, released=False, epoch=None):
    conn = HTTPConnection("127.0.0.1", int(os.environ.get("NOTIFICATION_BRIDGE_PORT", 38081)),
                          timeout=2.3 if locate else 6)
    try:
        payload = {"id": token, "hover": [window, serial, *box], "locate": locate}
        if released:
            payload.update(released=True, epoch=epoch)
        conn.request("POST", "/drop-target", body=json.dumps(payload),
                     headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        result = json.loads(response.read(1024))
        return result.get("target") or (not locate and result.get("ok"))
    finally:
        conn.close()


def hover_chat(session, token, hover, *, locate=False, released=False, epoch=None):
    """Only a native Drop receipt can switch to normal, button-up navigation."""
    from Xlib import X, Xatom, display
    if (not isinstance(hover, list) or len(hover) != 6 or any(type(v) is not int for v in hover)):
        return False
    xid, serial, x, y, width, height = hover
    started = time.monotonic()
    if released and (not locate or (epoch is not None and type(epoch) is not int)):
        return None
    mode = "handoff" if released else "release" if locate else "dwell"

    def trace(stage, **counts):
        drag_log(serial, mode, stage, ms=round((time.monotonic() - started) * 1000), **counts)

    conn = display.Display()
    try:
        root = conn.screen().root
        target = conn.create_resource_object("window", xid)
        atom = conn.intern_atom(HANDOFF_ATOM if released else HOVER_ATOM)
        selection = conn.intern_atom("XdndSelection")

        class HeldDrag:
            hover = not released
            stopped = False
            anchor = origin = None

            def is_set(self):
                if self.stopped:
                    return True
                prop = target.get_property(atom, Xatom.CARDINAL, 0, 2)
                pointer = root.query_pointer()
                owner = conn.get_selection_owner(selection)
                if not prop or prop.bytes_after or len(prop.value) != 2 or prop.value[0] != serial:
                    reason = "visit-changed"
                elif not owner or prop.value[1] != owner.id:
                    reason = "owner-changed"
                elif released and pointer.mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask):
                    reason = "new-input"
                elif not released and not pointer.mask & X.Button1Mask:
                    reason = "button-up"
                elif (not released and (pointer.root_x, pointer.root_y) != self.anchor
                      and not (x <= pointer.root_x < x + width and y <= pointer.root_y < y + height)):
                    # The new pane may be visible just before AT-SPI publishes
                    # its selection. Permit leaving to the right only after
                    # the verified row has actually received its action.
                    if not getattr(self, "local_selected", False):
                        reason = "left-row"
                    else:
                        geom = target.get_geometry()
                        if pointer.root_x >= geom.x + geom.width:
                            return False
                        reason = "left-row"
                elif locate and time.monotonic() - started >= 2.2:
                    reason = "resolve-timeout"
                else:
                    return False
                self.stopped = True
                trace(reason)
                return True

            def align(self, point):
                # The aggregate row and original Qt row need not be at the same
                # height. Keep the real cursor under the *same* input shield.
                # No press/release is generated and a user's next move wins.
                if released or locate or self.is_set():
                    return
                px, py = point
                geom = target.get_geometry()
                if not (geom.x <= px < geom.x + geom.width and geom.y <= py < geom.y + geom.height):
                    return
                if root.translate_coords(root, px, py).child != target:
                    trace("native-shield-covered")
                    return
                pointer = root.query_pointer()
                origin = pointer.root_x, pointer.root_y
                if not (x <= origin[0] < x + width and y <= origin[1] < y + height):
                    return
                self.origin, self.anchor = origin, point
                key = target.get_property(atom, Xatom.CARDINAL, 0, 2)
                now = root.query_pointer()
                if (not key or len(key.value) != 2 or key.value[0] != serial
                        or (now.root_x, now.root_y) != origin or self.is_set()):
                    self.anchor = None
                    return
                target.change_property(conn.intern_atom(ANCHOR_ATOM), Xatom.CARDINAL, 32,
                                       [*key.value, *point, *origin])
                root.warp_pointer(*point)
                conn.sync()
                trace("native-aligned")

            def restore(self):
                if not self.anchor or self.is_set():
                    return
                pointer = root.query_pointer()
                if (pointer.root_x, pointer.root_y) == self.anchor:
                    root.warp_pointer(*self.origin)
                target.delete_property(conn.intern_atom(ANCHOR_ATOM))
                conn.flush()
                self.anchor = None

        intent = HeldDrag()
        intent.trace = trace
        intent.native_hover = lambda pid, win, point: _native_hover(conn, target, pid, win, point, intent)
        if intent.is_set():
            return None
        # A release can race an in-flight dwell. Resolve the already-open
        # conversation first, so it never receives a second activation.
        dest = session.drop_target(token, locate=locate and epoch is None, trace=trace)
        if released and epoch is not None:
            # The final check can never re-open or re-target a changed chat.
            return dest if dest and dest["epoch"] == epoch and not intent.is_set() else None
        if not dest and not intent.is_set() and session.open_drop(token, intent):
            dest = session.drop_target(token, locate=locate, trace=trace)
        if dest and not intent.is_set():
            trace("verified")
            return dest
        trace("cancelled")
        return None
    except Exception as exc:
        trace("resolve-error", error=type(exc).__name__)
        return None
    finally:
        conn.close()


def _next_motion(point, status, offsets):
    """Bit 1 requests all motion; otherwise only the reported rectangle is quiet."""
    x, y = point
    flags, origin, size = status
    left, top = origin >> 16, origin & 0xffff
    width, height = size >> 16, size & 0xffff
    for offset in offsets:
        px = x + offset
        if not 0 <= px < 32768:
            continue
        if flags & 2 or not (left <= px < left + width and top <= y < top + height):
            return px, y
    return None


def _rail_at(conn, rail, point):
    """Allow only the rail or the current source's drag icon at the hotspot."""
    from Xlib import X
    root = conn.screen().root
    hit = root.translate_coords(root, *point).child
    if hit == rail:
        return True
    owner = conn.get_selection_owner(conn.intern_atom("XdndSelection"))
    if not owner or not hit or (hit.id ^ owner.id) & ~conn.display.info.resource_id_mask:
        return False
    pointer = root.query_pointer()
    if ((pointer.root_x, pointer.root_y) != point or not pointer.mask & X.Button1Mask
            or not hit.get_attributes().override_redirect or rail.get_attributes().map_state != X.IsViewable):
        return False
    local = rail.translate_coords(root, *point)
    box = rail.get_geometry()
    return 0 <= local.x < box.width and 0 <= local.y < box.height


def _wechat_row_event(conn, rail, main, pid, point, stamp, recheck, trace, *, parked=False):
    """Select a native Qt row without injecting a system-wide mouse event.

    Allow only an external drag or an acknowledged upstream Drop. A live
    same-process Qt drag filter would consume the release and end the drag.
    """
    from Xlib import X, protocol
    from Xlib.ext import res
    root = conn.screen().root
    owner = conn.get_selection_owner(conn.intern_atom("XdndSelection"))
    if not owner:
        return False
    if not parked:
        try:
            ids = conn.res_query_client_ids([{"client": owner.id, "mask": res.LocalClientPIDMask}]).ids
            pids = {int(entry.value[0]) for entry in ids if entry.spec.mask == res.LocalClientPIDMask and entry.value}
        except Exception:
            pids = set()
        if len(pids) != 1 or min(pids) <= 0 or pid in pids:
            trace("row-source-unverified")
            return False
    x, y = point
    local = main.translate_coords(root, x, y)
    bounds = main.get_geometry()
    if (not 0 <= local.x < bounds.width or not 0 <= local.y < bounds.height
            or not _rail_at(conn, rail, point) or not recheck()):
        trace("row-route-changed")
        return False
    # Direct delivery to the verified window owner only, at a single
    # position. No XTest, motion, propagation, or keyboard shortcuts.
    args = dict(window=main.id, root=root.id, child=X.NONE, detail=1, same_screen=1,
                root_x=x, root_y=y, event_x=local.x, event_y=local.y)
    press = protocol.event.ButtonPress(time=stamp, state=0, **args)
    release = protocol.event.ButtonRelease(time=(stamp + 1) & 0xffffffff, state=X.Button1Mask, **args)
    main.send_event(press, event_mask=0, propagate=False)
    main.send_event(release, event_mask=0, propagate=False)
    conn.flush()
    trace("row-window-event")
    return True


def _park_local_drag(conn, rail, main, stamp, valid, intent):
    """Ask Qt to finish its drag loop on the rail, keeping its data transaction open."""
    from Xlib import X, Xatom, protocol
    root = conn.screen().root
    owner = conn.get_selection_owner(conn.intern_atom("XdndSelection"))
    if not owner:
        return False

    def values(name):
        item = rail.get_property(conn.intern_atom(name), Xatom.CARDINAL, 0, 3)
        return tuple(item.value) if item and item.format == 32 and not item.bytes_after else ()

    if values(PARK_ATOM) == (owner.id,):
        return True
    # The input driver keeps Button1 held during an immediate release too.
    # Use the same path for both cases, without starting a second Qt drag.
    key = values(HOVER_ATOM)
    mouse = root.query_pointer()
    at = mouse.root_x, mouse.root_y
    if (len(key) != 2 or key[1] != owner.id or values("_AXI_CHAT_READY") != (*key, 1)
            or not _rail_at(conn, rail, at) or not valid()):
        return False
    local = main.translate_coords(root, *at)
    # No XTest release. Qt receives its own release while its current
    # XDND target is still the rail. Only a matching XdndDrop can arm
    # the continued physical gesture. Qt remains the selection owner.
    rail.change_property(conn.intern_atom(PARK_REQUEST), Xatom.CARDINAL, 32, [*key, main.id])
    main.send_event(protocol.event.ButtonRelease(
        window=main.id, root=root.id, child=X.NONE, detail=1, same_screen=1,
        root_x=at[0], root_y=at[1], event_x=local.x, event_y=local.y,
        state=X.Button1Mask, time=stamp), event_mask=0, propagate=False)
    conn.flush()
    intent.trace("local-request")
    until = time.monotonic() + .35
    while time.monotonic() < until and valid():
        if values(PARK_ATOM) == (owner.id,):
            return True
        time.sleep(.012)
    intent.trace("local-not-acknowledged")
    return False


@contextmanager
def _native_hover(conn, rail, pid, xid, point, intent):
    """Relay a hover to a verified Qt row with no accessible selection.

    Use a private reply address so XdndStatus cannot confuse the real source.
    Never send a Drop to the list or request the original payload.
    The real cursor can only be aligned within the leased input shield.
    """
    from Xlib import X, Xatom, protocol
    root = conn.screen().root
    main = conn.create_resource_object("window", xid)
    atoms = {k: conn.intern_atom(k) for k in (
        "_NET_ACTIVE_WINDOW", "_NET_WM_PID", "XdndAware", "XdndEnter", "XdndPosition",
        "XdndLeave", "XdndActionCopy", "XdndActionList", "XdndTypeList", "XdndStatus", OFFER_ATOM)}

    def prop(win, name, kind):
        data = win.get_property(atoms[name], kind, 0, 258 if name == OFFER_ATOM else 1)
        return tuple(data.value) if data and data.format == 32 and not data.bytes_after else ()

    def valid():
        return (not intent.is_set() and prop(root, "_NET_ACTIVE_WINDOW", Xatom.WINDOW) == (xid,)
                and prop(main, "_NET_WM_PID", Xatom.CARDINAL) == (pid,))

    offer = prop(rail, OFFER_ATOM, Xatom.CARDINAL)
    aware = prop(main, "XdndAware", Xatom.ATOM)
    if len(offer) < 3 or not aware or min(offer[0], aware[0]) < 3 or not valid():
        intent.trace("native-unavailable", aware=int(bool(aware)), formats=max(0, len(offer) - 2))
        yield None
        return
    x, y = point
    if not (4 <= x < 32765 and 0 <= y < 32768):
        intent.trace("row-offscreen")
        yield None
        return
    version, stamp, *types = offer
    owner = conn.get_selection_owner(conn.intern_atom("XdndSelection"))
    if owner and ((owner.id ^ xid) & ~conn.display.info.resource_id_mask) == 0:
        # Sending a second XdndEnter to the dragging Qt connection would
        # overwrite its own current target and prevent even a normal Drop.
        if not _park_local_drag(conn, rail, main, stamp, valid, intent):
            yield None
            return
        def select_local(recheck):
            if not getattr(intent, "local_selected", False):
                def current():
                    parked = rail.get_property(conn.intern_atom(PARK_ATOM), Xatom.CARDINAL, 0, 1)
                    return (parked and tuple(parked.value) == (owner.id,) and recheck() and valid())
                if not _wechat_row_event(conn, rail, main, pid, point, stamp, current, intent.trace, parked=True):
                    return False
                intent.local_selected = True
            return valid()
        yield select_local
        return
    reply = root.create_window(0, 0, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent,
                               event_mask=X.PropertyChangeMask)

    def send(kind, data):
        main.send_event(protocol.event.ClientMessage(
            window=xid, client_type=atoms[kind], data=(32, [reply.id, *data])), event_mask=0)
        conn.flush()

    # Qt often returns accepted=1 with the motion bit clear and a tiny
    # answer rectangle. It still needs a transition *outside* that rectangle.
    # All samples stay in the verified centre of a row at least 24 px wide.
    started = time.monotonic()
    sent = 0
    status = None
    pending = False
    tried_row = left = False
    offsets = iter((-4, 3, 0, -2, 1, 0))
    intervals = (0, .045, .105, .32, .64, .95)

    def position(at):
        nonlocal sent, pending
        px, py = at
        event_time = (stamp + round(1000 * (time.monotonic() - started))) & 0xffffffff if stamp else 0
        send("XdndPosition", [0, (px << 16) | py, event_time, atoms["XdndActionCopy"]])
        pending = True
        sent += 1

    def poll(recheck):
        nonlocal status, pending, tried_row, left
        if left:
            return valid()
        while conn.pending_events():
            event = conn.next_event()
            if (event.type == X.ClientMessage and event.client_type == atoms["XdndStatus"]
                    and event.window == reply and event.data[0] == 32 and event.data[1][0] == xid):
                data = event.data[1]
                flags = data[1] & 3
                if not status or flags != status[0]:
                    intent.trace("native-status", accepted=flags & 1, motion=flags >> 1,
                                 quiet_w=data[3] >> 16, quiet_h=data[3] & 0xffff)
                status, pending = (flags, data[2], data[3]), False
        elapsed = time.monotonic() - started
        if not tried_row and elapsed >= .45:
            # A positive XdndStatus only admits the file format. It does
            # not mean the cold WeChat conversation was actually opened.
            tried_row = True
            if not valid() or not recheck():
                return False
            def still_current():
                nonlocal left
                if not recheck() or not valid():
                    return False
                send("XdndLeave", [0, 0, 0, 0])
                left = True
                return True
            when = (stamp + round(elapsed * 1000)) & 0xffffffff
            if _wechat_row_event(conn, rail, main, pid, point, when, still_current, intent.trace):
                return True
        if not pending and sent < len(intervals) and elapsed >= intervals[sent]:
            at = _next_motion(point, status, offsets)
            if at:
                if not valid() or not recheck():
                    return False
                position(at)
        return True

    try:
        intent.align(point)
        reply.change_property(atoms["XdndActionList"], Xatom.ATOM, 32, [atoms["XdndActionCopy"]])
        # The rail entry can be over a second old. Start native motion on
        # the X server's clock, never a wall clock or the original Drop time.
        conn.sync()
        while conn.pending_events():
            event = conn.next_event()
            if event.type == X.PropertyNotify and event.atom == atoms["XdndActionList"]:
                stamp, started = event.time, time.monotonic()
        if len(types) > 3:
            reply.change_property(atoms["XdndTypeList"], Xatom.ATOM, 32, types)
        send("XdndEnter", [(min(5, version, aware[0]) << 24) | int(len(types) > 3), *(types + [0, 0])[:3]])
        position((x + next(offsets), y))
        intent.trace("native-hover", formats=len(types))
        yield poll
    finally:
        if not left:
            send("XdndLeave", [0, 0, 0, 0])
        intent.restore()
        reply.destroy()
        conn.flush()
        intent.trace("native-leave", positions=sent, acknowledged=int(status is not None))


def _drop_window(conn, main, x, y, aware):
    """Resolve the deepest native receiver at an unobstructed composer point."""
    from Xlib import X
    root = conn.screen().root
    win = root
    inside = False
    result = None
    for _ in range(16):
        win = win.translate_coords(root, x, y).child
        if not win:
            return result
        if win == main:
            inside = True
        if not inside:
            continue
        if (win.id ^ main.id) & ~conn.display.info.resource_id_mask:
            return None
        prop = win.get_property(aware, X.AnyPropertyType, 0, 1)
        if prop and prop.format == 32 and len(prop.value) and prop.value[0] >= 3:
            result = win, min(5, prop.value[0])
    return None


def relay_drop(token, rail, serial, box, owner, version, types, stamp, valid, *, expected_epoch=None):
    """Forward only XDND control messages. The editor asks the original owner for data.

    The user has already released on the rail. Keep the upstream transaction
    open until the selected editor replies, and never replay a Drop on timeout.
    """
    from Xlib import X, Xatom, display, protocol
    conn = display.Display()
    root = conn.screen().root
    started = time.monotonic()
    sender = restore = None
    entered = dropped = False
    atoms = {name: conn.intern_atom(name) for name in (
        "XdndAware", "XdndEnter", "XdndPosition", "XdndStatus", "XdndTypeList", "XdndActionList",
        "XdndDrop", "XdndFinished", "XdndLeave", "XdndSelection", "XdndActionCopy",
        "_NET_ACTIVE_WINDOW", "_NET_WM_PID")}
    copy = atoms["XdndActionCopy"]

    def result(stage):
        drag_log(serial, "handoff", stage, ms=round((time.monotonic() - started) * 1000))
        return stage

    def live():
        selection = conn.get_selection_owner(atoms["XdndSelection"])
        return (selection and selection.id == owner and valid()
                and not root.query_pointer().mask & (X.Button1Mask | X.Button2Mask | X.Button3Mask))

    def focused():
        focus = root.get_property(atoms["_NET_ACTIVE_WINDOW"], Xatom.WINDOW, 0, 1)
        pid = main.get_property(atoms["_NET_WM_PID"], Xatom.CARDINAL, 0, 1)
        return (focus and tuple(focus.value) == (main.id,) and pid and tuple(pid.value) == (dest["pid"],))

    def send(kind, *data):
        words = [sender.id, *data] + [0] * (4 - len(data))
        target.send_event(protocol.event.ClientMessage(
            window=target.id, client_type=atoms[kind], data=(32, words)), event_mask=0)
        conn.flush()

    try:
        if not types or not live():
            return result("source-changed")
        before = root.query_pointer()
        origin = before.root_x, before.root_y
        dest = request_hover(token, rail, serial, box, locate=True, released=True, epoch=expected_epoch)
        if not dest or not live():
            return result("unconfirmed-chat")
        main = conn.create_resource_object("window", dest["xid"])
        x, y = dest["point"]
        if not (0 < x < 32768 and 0 < y < 32768 and focused()):
            return result("window-changed")
        receiver = _drop_window(conn, main, x, y, atoms["XdndAware"])
        if not receiver:
            return result("editor-blocked")
        target, supported = receiver
        version = min(version, supported)
        # Some editors consult the real cursor as well as XdndPosition. Do
        # not take the pointer back if the user has moved on since release.
        pointer = root.query_pointer()
        if (pointer.root_x, pointer.root_y) == origin and live() and focused():
            restore = origin
            root.warp_pointer(x, y)
            conn.sync()
        sender = root.create_window(0, 0, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent)
        sender.change_property(atoms["XdndActionList"], Xatom.ATOM, 32, [copy])
        if len(types) > 3:
            sender.change_property(atoms["XdndTypeList"], Xatom.ATOM, 32, types)
        send("XdndEnter", (version << 24) | int(len(types) > 3), *types[:3])
        entered = True
        # Wait for a real drag-over decision. A newly mounted web editor
        # may reject the first position while switching documents.
        send("XdndPosition", 0, (x << 16) | y, stamp, copy)
        tries = 1
        until = min(started + 2.75, time.monotonic() + .75)
        while time.monotonic() < until:
            if not conn.pending_events():
                select.select([conn.fileno()], [], [], .025)
                continue
            event = conn.next_event()
            if (event.type != X.ClientMessage or event.window != sender or event.data[0] != 32
                    or event.data[1][0] != target.id):
                continue
            data = event.data[1]
            if event.client_type == atoms["XdndStatus"] and not dropped:
                if not live() or not focused():
                    return result("source-changed")
                if not data[1] & 1 or data[4] != copy:
                    if tries >= 3 or data[4] not in (0, copy):
                        return result("editor-refused")
                    time.sleep(.07)
                    if not live() or not focused():
                        return result("source-changed")
                    send("XdndPosition", 0, ((x + tries) << 16) | y, stamp, copy)
                    tries += 1
                    continue
                current = request_hover(token, rail, serial, box, locate=True, released=True, epoch=dest["epoch"])
                if (not current or any(current.get(k) != dest.get(k) for k in ("epoch", "xid", "pid", "frame"))
                        or not live() or not focused() or time.monotonic() >= until
                        or _drop_window(conn, main, x, y, atoms["XdndAware"]) != receiver):
                    return result("target-changed")
                result("editor-accepted")
                send("XdndDrop", 0, stamp)
                dropped = True
                until = time.monotonic() + 1.6
            elif event.client_type == atoms["XdndFinished"] and dropped:
                if version < 5 or (data[1] & 1 and data[2] == copy):
                    return result("finished")
                return result("editor-declined")
        return result("finish-timeout" if dropped else "status-timeout")
    except Exception as exc:
        drag_log(serial, "handoff", "exception", error=type(exc).__name__)
        return "handoff-error"
    finally:
        if entered and not dropped:
            send("XdndLeave")
        if sender:
            sender.destroy()
        if restore:
            pointer = root.query_pointer()
            if not pointer.mask & X.Button1Mask and (pointer.root_x, pointer.root_y) == (x, y):
                root.warp_pointer(*restore)
        conn.flush()
        conn.close()
