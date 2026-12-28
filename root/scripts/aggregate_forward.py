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

            def activate_row(self, pid, main_id, point):
                return _drag_row_event(conn, pid, main_id, point, self.is_set)

        return session.open_drop(token, HeldDrag())
    finally:
        conn.close()


def _drag_row_event(conn, pid, main_id, point, cancelled):
    """Address the verified list widget directly, leaving the X grab untouched."""
    from Xlib import X, Xatom, protocol
    root = conn.screen().root
    main = conn.create_resource_object("window", main_id)
    x, y = point
    win = main
    for _ in range(12):
        local = win.translate_coords(root, x, y)
        geom = win.get_geometry()
        if not (0 <= local.x < geom.width and 0 <= local.y < geom.height):
            return False
        if not local.child:
            break
        if not _same_client(conn, main, local.child):
            return False
        win = local.child
    else:
        return False
    focus = root.get_property(conn.intern_atom("_NET_ACTIVE_WINDOW"), Xatom.WINDOW, 0, 1)
    process = main.get_property(conn.intern_atom("_NET_WM_PID"), Xatom.CARDINAL, 0, 1)
    if (not focus or tuple(focus.value) != (main_id,) or not process or tuple(process.value) != (pid,)
            or cancelled()):
        return False
    # XSendEvent is delivered only to the widget's owner. XTest would
    # release the real mouse, which belongs to the source during an XDND drag.
    fields = dict(time=X.CurrentTime, root=root, window=win, child=X.NONE, detail=1,
                  root_x=x, root_y=y, event_x=local.x, event_y=local.y, same_screen=1)
    win.send_event(protocol.event.ButtonPress(state=0, **fields), event_mask=0)
    win.send_event(protocol.event.ButtonRelease(state=X.Button1Mask, **fields), event_mask=0)
    conn.flush()
    return True


def _destination(token, activate=False, *, hover=None, selection_epoch=None):
    conn = HTTPConnection("127.0.0.1", int(os.environ.get("NOTIFICATION_BRIDGE_PORT", 38081)),
                          timeout=24 if activate or hover else 1)
    try:
        payload = {"id": token, "open": activate}
        if hover:
            payload["hover"] = hover
        if selection_epoch is not None:
            payload["selection_epoch"] = selection_epoch
        conn.request("POST", "/drop-target", body=json.dumps(payload),
                     headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        result = json.loads(response.read(1024))
        return result.get("ok") if hover else result.get("target")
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


def _requestor_allowed(conn, main, requestor, pid):
    if _same_client(conn, main, requestor):
        return True
    # A toolkit can run its selection helper on a second X connection.
    # Only the X server's own local process identity is authoritative here.
    try:
        from Xlib.ext import res
        if not conn.has_extension("X-Resource"):
            return False
        conn.res_query_version()
        for win in (main, requestor):
            reply = conn.res_query_client_ids([{"client": win.id, "mask": res.LocalClientPIDMask}])
            if len(reply.ids) != 1 or tuple(reply.ids[0].value) != (pid,):
                return False
        return True
    except Exception:
        return False


def _server_time(conn, source, action_atom, copy):
    # A real server timestamp lets Qt locate the drop transaction again
    # when converting a selection from a nested drag event loop.
    from Xlib import X, Xatom
    source.change_attributes(event_mask=X.PropertyChangeMask)
    source.change_property(action_atom, Xatom.ATOM, 32, [copy])
    conn.sync()
    while conn.pending_events():
        event = conn.next_event()
        if event.type == X.PropertyNotify and event.atom == action_atom:
            return event.time
    return X.CurrentTime


def deliver(token, content, previous, valid, report=None):
    from Xlib import X, Xatom, display, protocol
    conn = display.Display()
    root = conn.screen().root
    source = restore = None

    def fail(reason):
        if report:
            report(reason)
        return False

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
                return fail("source-changed")
            # Some toolkits retain their last XDND selection after a COPY.
            if (not owner or elapsed >= .18) and not root.query_pointer().mask & X.Button1Mask:
                break
            time.sleep(.015)
        destination = _destination(token, True) if valid() else None
        if not destination or not valid():
            return fail("unconfirmed-chat")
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
            return fail("no-receiver")
        target, version = receiver
        # The original drop happened on our rail. Native widgets may use
        # the current cursor position as well as XdndPosition for hit testing.
        # Move it only after button-up, and never override subsequent motion.
        pointer = root.query_pointer()
        if pointer.mask & X.Button1Mask:
            return fail("source-changed")
        if (pointer.root_x, pointer.root_y) != (x, y):
            restore = pointer.root_x, pointer.root_y
            root.warp_pointer(x, y)
            conn.sync()
        source = root.create_window(-2, -2, 1, 1, 0, 0, X.InputOnly, X.CopyFromParent, override_redirect=True)
        source.set_wm_name("Selkies chat drop")
        source.change_property(atoms["XdndAware"], Xatom.ATOM, 32, [5])
        stamp = _server_time(conn, source, atoms["XdndActionList"], copy)
        source.set_selection_owner(selection, stamp)
        if conn.get_selection_owner(selection) != source:
            return False
        offered = {atoms[name]: data for name, data in content.items()}

        def send(name, *words):
            values = [source.id, *words]
            target.send_event(protocol.event.ClientMessage(
                window=target.id, client_type=atoms[name], data=(32, values + [0] * (5 - len(values)))))
            conn.flush()

        def verified(*, converting=False):
            if not valid():
                return False
            live = _destination(token, selection_epoch=destination["epoch"]) if converting else _destination(token)
            # Don't walk the editor again for every MIME request. The
            # selected row, activation epoch and physical pane must still match.
            return (live and all(live.get(k) == destination.get(k) for k in ("pid", "xid", "epoch", "frame"))
                    and active() and conn.get_selection_owner(selection) == source)

        send("XdndEnter", version << 24, *offered)
        send("XdndPosition", 0, (x << 16) | y, stamp, copy)
        dropped = served = retried = False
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
                    if not data[1] & 1 and data[4] in (0, copy) and not retried and verified():
                        # Electron's first drag-over can precede the new
                        # editor mounting. Repeat motion only, never the Drop.
                        retried = True
                        time.sleep(.08)
                        if not active():
                            send("XdndLeave")
                            return fail("changed-chat")
                        send("XdndPosition", 0, ((x + 1) << 16) | y, stamp, copy)
                        continue
                    if not data[1] & 1 or data[4] != copy:
                        send("XdndLeave")
                        return fail("refused-format")
                    if not verified():
                        send("XdndLeave")
                        return fail("changed-chat")
                    dropped = True
                    send("XdndDrop", 0, stamp)
                elif event.client_type == atoms["XdndFinished"] and dropped:
                    if not served:
                        return fail("no-selection")
                    if version < 5 or (data[1] & 1 and data[2] == copy):
                        return True
                    return fail("no-confirmation")
            elif event.type == X.SelectionRequest and event.selection == selection:
                prop = event.property or event.target
                if not _requestor_allowed(conn, main, event.requestor, destination["pid"]):
                    prop = X.NONE
                elif event.target == atoms["TARGETS"]:
                    event.requestor.change_property(prop, Xatom.ATOM, 32, list(offered))
                elif event.target in offered and verified(converting=True):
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
        return fail("no-confirmation" if served else "no-selection" if dropped else "no-response")
    finally:
        try:
            if source:
                source.destroy()
            if restore:
                pointer = root.query_pointer()
                if (pointer.root_x, pointer.root_y) == (x, y) and not pointer.mask & X.Button1Mask:
                    root.warp_pointer(*restore)
                    conn.flush()
        finally:
            conn.close()
