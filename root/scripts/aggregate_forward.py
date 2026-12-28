"""Resolve a native destination without reading or replacing XdndSelection."""

from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
import time

from xdnd_receiver import HOVER_ATOM, OFFER_ATOM, drag_log


def request_hover(token, window, serial, box, *, locate=False):
    conn = HTTPConnection("127.0.0.1", int(os.environ.get("NOTIFICATION_BRIDGE_PORT", 38081)),
                          timeout=2.3 if locate else 6)
    try:
        payload = {"id": token, "hover": [window, serial, *box], "locate": locate}
        conn.request("POST", "/drop-target", body=json.dumps(payload),
                     headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        result = json.loads(response.read(1024))
        return result.get("target") if locate else result.get("ok")
    finally:
        conn.close()


def hover_chat(session, token, hover, *, locate=False):
    """Cancel queued navigation on leave, button-up, or a new drag."""
    from Xlib import X, Xatom, display
    if (not isinstance(hover, list) or len(hover) != 6 or any(type(v) is not int for v in hover)):
        return False
    xid, serial, x, y, width, height = hover
    started = time.monotonic()
    mode = "release" if locate else "dwell"

    def trace(stage, **counts):
        drag_log(serial, mode, stage, ms=round((time.monotonic() - started) * 1000), **counts)

    conn = display.Display()
    try:
        root = conn.screen().root
        target = conn.create_resource_object("window", xid)
        atom = conn.intern_atom(HOVER_ATOM)
        selection = conn.intern_atom("XdndSelection")

        class HeldDrag:
            hover = True
            stopped = False

            def is_set(self):
                if self.stopped:
                    return True
                prop = target.get_property(atom, Xatom.CARDINAL, 0, 2)
                pointer = root.query_pointer()
                owner = conn.get_selection_owner(selection)
                if not prop or len(prop.value) != 2 or prop.value[0] != serial:
                    reason = "visit-changed"
                elif not owner or prop.value[1] != owner.id:
                    reason = "owner-changed"
                elif not pointer.mask & X.Button1Mask:
                    reason = "button-up"
                elif not (x <= pointer.root_x < x + width and y <= pointer.root_y < y + height):
                    reason = "left-row"
                elif locate and time.monotonic() - started >= 2.2:
                    reason = "resolve-timeout"
                else:
                    return False
                self.stopped = True
                trace(reason)
                return True

        intent = HeldDrag()
        intent.trace = trace
        intent.native_hover = lambda pid, win, point: _native_hover(conn, target, pid, win, point, intent)
        if intent.is_set():
            return None
        # A release can race an in-flight dwell. Resolve the already-open
        # conversation first, so it never receives a second activation.
        dest = session.drop_target(token, locate=locate, trace=trace)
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


@contextmanager
def _native_hover(conn, rail, pid, xid, point, intent):
    """Relay a hover to a verified Qt row with no accessible selection.

    Use a private reply address so XdndStatus cannot confuse the real source.
    There is no Drop, selection conversion/ownership, mouse press or motion
    here. Only the original gesture can place content in a verified editor.
    """
    from Xlib import X, Xatom, protocol
    root = conn.screen().root
    main = conn.create_resource_object("window", xid)
    atoms = {k: conn.intern_atom(k) for k in (
        "_NET_ACTIVE_WINDOW", "_NET_WM_PID", "XdndAware", "XdndEnter", "XdndPosition",
        "XdndLeave", "XdndActionCopy", "XdndStatus", OFFER_ATOM)}

    def prop(win, name, kind):
        data = win.get_property(atoms[name], kind, 0, 5)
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
    if not (0 <= x < 32768 and 0 <= y < 32768):
        intent.trace("row-offscreen")
        yield None
        return
    version, stamp, *types = offer
    reply = root.create_window(0, 0, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent)

    def send(kind, data):
        main.send_event(protocol.event.ClientMessage(
            window=xid, client_type=atoms[kind], data=(32, [reply.id, *data])), event_mask=0)
        conn.flush()

    position = [0, (x << 16) | y, stamp, atoms["XdndActionCopy"]]
    last = None
    pending = True
    sent = time.monotonic()

    def poll(recheck):
        nonlocal last, pending, sent
        while conn.pending_events():
            event = conn.next_event()
            if (event.type == X.ClientMessage and event.client_type == atoms["XdndStatus"]
                    and event.window == reply and event.data[0] == 32 and event.data[1][0] == xid):
                flags = event.data[1][1] & 3
                if flags != last:
                    intent.trace("native-status", accepted=flags & 1, motion=flags >> 1)
                last, pending = flags, False
        if not pending and last & 2 and time.monotonic() - sent >= .12:
            if not valid() or not recheck():
                return False
            send("XdndPosition", position)
            pending, sent = True, time.monotonic()
        return True

    try:
        send("XdndEnter", [min(5, version, aware[0]) << 24, *(types + [0, 0])[:3]])
        send("XdndPosition", position)
        intent.trace("native-hover")
        yield poll
    finally:
        send("XdndLeave", [0, 0, 0, 0])
        reply.destroy()
        conn.flush()
        if last is None:
            intent.trace("native-no-status")
