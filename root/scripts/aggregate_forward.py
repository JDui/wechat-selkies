"""Relay one native COPY drop to a verified chat, without clipboard or keystrokes."""

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import time

from xdnd_receiver import HOVER_ATOM, TEXT_TYPES, local_files


def _allowed(path):
    # Match the download sidecar's sources. Never follow a directory symlink
    # out of an attachment tree or accept a browser-supplied file path.
    if path.resolve(strict=True) != path:
        return False
    configured = os.environ.get("SELKIES_DROP_SOURCE_ROOTS")
    if configured is not None:
        return any(Path(root) in path.parents for root in configured.split(":") if root.startswith("/"))
    home = Path("/config")
    if any(home / name in path.parents for name in ("Desktop", "Downloads", "Documents", "uploads", "xwechat_files")):
        return True
    qq = home / ".config/QQ"
    if qq not in path.parents:
        return False
    parts = path.relative_to(qq).parts
    profile = parts[0]
    if not (profile == "nt_qq" or profile.startswith("nt_qq_")):
        return False
    for index in ((1, 2) if profile == "nt_qq" else (1,)):
        if parts[index:index + 1] != ("nt_data",):
            continue
        return any(name in {"File", "Pic", "Video", "Ptt", "Emoji", "file_recv", "FileRecv"}
                   for name in parts[index + 1:-1][:2])
    return False


def prepare(mime, payload):
    if mime == "text/uri-list":
        paths = [Path(name) for name, _ in local_files(payload)]
        if not all(_allowed(path) for path in paths):
            raise ValueError("unauthorized-source")
        return {mime: "".join(path.as_uri() + "\r\n" for path in paths).encode("ascii")}
    if mime in TEXT_TYPES and 0 < len(payload) <= 65536 and b"\x00" not in payload:
        if payload.decode("utf-8").strip():
            return dict.fromkeys(TEXT_TYPES, payload)
    if mime == "image/png" and 0 < len(payload) <= 196608 and payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return {mime: payload}
    raise ValueError("unsupported-content")


def request_hover(token, window, serial, box):
    return _destination(token, hover=[window, serial, *box])


def hover_chat(session, token, hover):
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

        return session.open_drop(token, HeldDrag())
    finally:
        conn.close()


def _destination(token, activate=False, *, hover=None):
    conn = HTTPConnection("127.0.0.1", int(os.environ.get("NOTIFICATION_BRIDGE_PORT", 38081)),
                          timeout=24 if activate or hover else 1)
    try:
        payload = {"id": token, "open": activate}
        if hover:
            payload["hover"] = hover
        conn.request("POST", "/drop-target", body=json.dumps(payload),
                     headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
        response = conn.getresponse()
        return json.loads(response.read(1024)).get("target") if response.status == 200 else None
    finally:
        conn.close()


def _recipient(conn, root, main, x, y, aware):
    # GTK and Qt can advertise XDND on a child of the main client.
    from Xlib import X
    win = main
    result = None
    for _ in range(12):
        prop = win.get_property(aware, X.AnyPropertyType, 0, 1)
        if prop and prop.format == 32 and len(prop.value) and prop.value[0] >= 3:
            result = win, min(5, prop.value[0])
        child = win.translate_coords(root, x, y).child
        if not child or not _same_client(conn, main, child):
            break
        win = child
    return result


def _same_client(conn, main, win):
    # Qt may request the selection from a hidden helper on its X connection.
    mask = conn.display.info.resource_id_mask
    return not ((main.id ^ win.id) & ~mask)


def deliver(token, content, previous, valid):
    from Xlib import X, Xatom, display, protocol
    conn = display.Display()
    root = conn.screen().root
    source = None
    try:
        atoms = {name: conn.intern_atom(name) for name in (
            "XdndAware", "XdndSelection", "XdndEnter", "XdndLeave", "XdndPosition",
            "XdndStatus", "XdndActionCopy", "XdndActionList", "XdndDrop", "XdndFinished",
            "TARGETS", "_NET_ACTIVE_WINDOW", "_NET_WM_PID", *content)}
        selection = atoms["XdndSelection"]
        copy = atoms["XdndActionCopy"]
        # The source still owns the initial selection until XdndFinished.
        # Never take ownership away from a second physical drag.
        started = time.monotonic()
        while True:
            owner = conn.get_selection_owner(selection)
            elapsed = time.monotonic() - started
            if (owner and owner.id != previous) or elapsed > .7 or not valid():
                return False
            # Some toolkits retain their last XDND selection after a COPY.
            if (not owner or elapsed >= .18) and not root.query_pointer().mask & X.Button1Mask:
                break
            time.sleep(.015)
        destination = _destination(token, True) if valid() else None
        if not destination or not valid():
            return False
        main = conn.create_resource_object("window", destination["xid"])
        x, y = destination["point"]
        if not (0 <= x <= 32767 and 0 <= y <= 32767):
            return False

        def active():
            focused = root.get_property(atoms["_NET_ACTIVE_WINDOW"], Xatom.WINDOW, 0, 1)
            pid = main.get_property(atoms["_NET_WM_PID"], Xatom.CARDINAL, 0, 1)
            return (focused and focused.value[0] == main.id and pid and pid.value[0] == destination["pid"]
                    and not root.query_pointer().mask & X.Button1Mask and valid())

        receiver = _recipient(conn, root, main, x, y, atoms["XdndAware"])
        owner = conn.get_selection_owner(selection)
        if not receiver or not active() or (owner and owner.id != previous):
            return False
        target, version = receiver
        source = root.create_window(-2, -2, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent, override_redirect=True)
        source.set_wm_name("Selkies chat drop")
        source.change_property(atoms["XdndActionList"], Xatom.ATOM, 32, [copy])
        source.set_selection_owner(selection, X.CurrentTime)
        if conn.get_selection_owner(selection) != source:
            return False
        offered = {atoms[name]: data for name, data in content.items()}

        def send(name, *words):
            values = [source.id, *words]
            target.send_event(protocol.event.ClientMessage(
                window=target.id, client_type=atoms[name], data=(32, values + [0] * (5 - len(values)))))
            conn.flush()

        def verified():
            live = _destination(token) if valid() else None
            # Don't walk the editor again for every MIME request. The
            # selected row, activation epoch and physical pane must still match.
            return (live and all(live.get(k) == destination.get(k) for k in ("pid", "xid", "epoch", "frame"))
                    and active() and conn.get_selection_owner(selection) == source)

        send("XdndEnter", version << 24, *offered)
        send("XdndPosition", 0, (x << 16) | y, X.CurrentTime, copy)
        dropped = served = False
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and valid():
            if not conn.pending_events():
                select.select([conn.fileno()], [], [], .05)
                continue
            event = conn.next_event()
            if event.type == X.SelectionClear:
                return False
            if event.type == X.ClientMessage and event.data[0] == 32:
                data = event.data[1]
                if data[0] != target.id:
                    continue
                if event.client_type == atoms["XdndStatus"] and not dropped:
                    if not data[1] & 1 or data[4] != copy or not verified():
                        send("XdndLeave")
                        return False
                    dropped = True
                    send("XdndDrop", 0, X.CurrentTime)
                elif event.client_type == atoms["XdndFinished"] and dropped:
                    return bool(served and (version < 5 or (data[1] & 1 and data[2] == copy)))
            elif event.type == X.SelectionRequest and event.selection == selection:
                prop = event.property or event.target
                if not _same_client(conn, main, event.requestor):
                    prop = X.NONE
                elif event.target == atoms["TARGETS"]:
                    event.requestor.change_property(prop, Xatom.ATOM, 32, list(offered))
                elif event.target in offered and verified():
                    data = offered[event.target]
                    if "text/uri-list" in content:
                        prepare("text/uri-list", data)
                    event.requestor.change_property(prop, event.target, 8, data)
                    served = True
                else:
                    prop = X.NONE
                event.requestor.send_event(protocol.event.SelectionNotify(
                    time=event.time, requestor=event.requestor, selection=selection,
                    target=event.target, property=prop))
                conn.flush()
        if not dropped:
            send("XdndLeave")
        return False
    finally:
        if source:
            source.destroy()
        conn.close()
