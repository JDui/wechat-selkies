"""Resolve a native destination without reading or replacing XdndSelection."""

from http.client import HTTPConnection
import json
import os

from xdnd_receiver import HOVER_ATOM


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
    conn = display.Display()
    try:
        root = conn.screen().root
        target = conn.create_resource_object("window", xid)
        atom = conn.intern_atom(HOVER_ATOM)
        selection = conn.intern_atom("XdndSelection")

        class HeldDrag:
            hover = True

            def is_set(self):
                prop = target.get_property(atom, Xatom.CARDINAL, 0, 2)
                pointer = root.query_pointer()
                owner = conn.get_selection_owner(selection)
                return not (prop and owner and tuple(prop.value) == (serial, owner.id)
                            and pointer.mask & X.Button1Mask and x <= pointer.root_x < x + width
                            and y <= pointer.root_y < y + height)

        intent = HeldDrag()
        if intent.is_set():
            return None
        # A release can race an in-flight dwell. Resolve the already-open
        # conversation first, so it never receives a second activation.
        dest = session.drop_target(token, locate=locate)
        if not dest and not intent.is_set() and session.open_drop(token, intent):
            dest = session.drop_target(token, locate=locate)
        return dest if dest and not intent.is_set() else None
    finally:
        conn.close()
