#!/usr/bin/env python3
"""Native receiver used by the session auth bridge.

The authenticated manager supplies a short-lived browser geometry lease and
accepts local COPY selections. Idle InputOnly windows have empty input shapes.
"""
import argparse
import json
import os
import select
import stat
import sys
import time
from urllib.parse import unquote, urlsplit


def accepts_copy(source, action, atoms):
    if action == atoms["XdndActionCopy"]:
        return True
    # The source may prefer MOVE while also offering COPY. Negotiate COPY
    # explicitly; never send a MOVE status or delete the source.
    from Xlib import Xatom
    actions = source.get_property(atoms["XdndActionList"], Xatom.ATOM, 0, 32)
    return bool(actions and actions.format == 32 and not actions.bytes_after
                and atoms["XdndActionCopy"] in actions.value)


def local_files(payload):
    if len(payload) > 65536:
        raise ValueError("uri-list-too-large")
    result = []
    for line in payload.decode("utf-8", errors="strict").splitlines():
        if not line or line.startswith("#"):
            continue
        uri = urlsplit(line)
        if (uri.scheme != "file" or uri.netloc not in ("", "localhost")
                or uri.query or uri.fragment):
            raise ValueError("local-file-uri-required")
        path = unquote(uri.path, errors="strict")
        if (not path.startswith("/") or "\x00" in path
                or ".." in path.split("/")):
            raise ValueError("invalid-path")
        # Probe only. Production must open with O_NOFOLLOW and check fstat,
        # enforce allowed roots, limits and session identity before copying.
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or not os.access(path, os.R_OK):
            raise ValueError("readable-regular-file-required")
        result.append((path, info.st_size))
        if len(result) > 16:
            raise ValueError("too-many-files")
    if not result:
        raise ValueError("empty-uri-list")
    return result


def map_rect(dock, surface, remote):
    """DOM CSS pixels -> backing pixels, clipped to the streamed surface.

    surface must be the actual rendered canvas, excluding letterboxes. DPR
    is already represented by remote / surface and must not be applied again.
    """
    import math
    x, y, width, height = dock
    sx, sy, sw, sh = surface
    rw, rh = remote
    if min(width, height, sw, sh, rw, rh) <= 0:
        raise ValueError("invalid-geometry")
    left, top = max(x, sx), max(y, sy)
    right, bottom = min(x + width, sx + sw), min(y + height, sy + sh)
    if right <= left or bottom <= top:
        return None
    x0, y0 = math.floor((left - sx) * rw / sw), math.floor((top - sy) * rh / sh)
    x1, y1 = math.ceil((right - sx) * rw / sw), math.ceil((bottom - sy) * rh / sh)
    return x0, y0, x1 - x0, y1 - y0


HOVER_ATOM = "_AXI_CHAT_HOVER"
DWELL_SECONDS = 1.5
OFFER_ATOM = "_AXI_CHAT_OFFER"
# Only advertise formats actually offered by this drag. The original
# source negotiates the full, unmodified list with the editor at release.
HOVER_TYPES = ("text/uri-list", "image/png", "image/jpeg", "text/plain;charset=utf-8",
               "UTF8_STRING", "text/plain")
LAND_RESULTS = {1: "released-in-editor", 2: "visit-changed", 3: "no-destination",
                4: "editor-blocked", 5: "motion-unconfirmed", 6: "driver-timeout",
                7: "driver-error", 8: "button-up", 9: "rail-blocked", 10: "no-visit"}


def drag_log(serial, mode, stage, **metrics):
    """Only static reason codes, flags and counters. Never include a row or payload."""
    fields = " ".join(f"{key}={value}" for key, value in metrics.items())
    print(f"[aggregate-drag] {time.strftime('%H:%M:%S')} visit={serial} mode={mode} stage={stage} {fields}",
          flush=True, file=sys.stderr)



class Hover:
    """A single dwell per continuous visit, even with no Position events."""
    def __init__(self):
        self.token = self.due = None

    def update(self, token, now):
        if token != self.token:
            self.token = token
            self.due = now + DWELL_SECONDS if token else None
        if self.due is not None and now >= self.due:
            self.due = None
            return True
        return False


# Only the download lane consumes data. A conversation is a waypoint
# during the original drag, never a recipient of a converted selection.
OFFER_TYPES = ("text/uri-list",)


def run(manager):
    rect = manager.geometry() or [0, 0, 1, 1]
    from Xlib import X, Xatom, display, protocol
    from Xlib.ext import shape, xfixes

    connection = display.Display()
    root = connection.screen().root
    if not connection.has_extension("SHAPE"):
        raise RuntimeError("X Shape extension required for idle input transparency")
    atoms = {name: connection.intern_atom(name) for name in (
        "XdndAware", "XdndEnter", "XdndPosition", "XdndStatus", "XdndLeave",
        "XdndDrop", "XdndFinished", "XdndSelection", "XdndTypeList",
        "XdndActionCopy", "XdndActionList", *HOVER_TYPES, "AXI_XDND_PROBE_DATA", "INCR")}
    x, y, width, height = rect
    target = root.create_window(x, y, width, height, 0, 0, X.InputOnly,
                                X.CopyFromParent, override_redirect=True)
    # Chromium/Electron's window cache only returns hit-tested windows with
    # WM_NAME. Without this, it skips our otherwise valid InputOnly target.
    target.set_wm_name("Selkies container download target")
    target.change_property(atoms["XdndAware"], Xatom.ATOM, 32, [5])
    target.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
    target.change_property(connection.intern_atom("_AXI_DOWNLOAD_TARGET"), Xatom.CARDINAL, 32, [1])
    target.map()
    connection.sync()
    selection_events = False
    cached_owner = None
    if connection.has_extension("XFIXES"):
        try:
            connection.xfixes_query_version()
            connection.xfixes_select_selection_input(
                target, atoms["XdndSelection"],
                xfixes.XFixesSetSelectionOwnerNotifyMask |
                xfixes.XFixesSelectionWindowDestroyNotifyMask |
                xfixes.XFixesSelectionClientCloseNotifyMask)
            connection.sync()
            cached_owner = connection.get_selection_owner(atoms["XdndSelection"])
            selection_events = True
        except Exception:
            pass  # Keep the original 20 ms polling on older X servers.
    source = None
    source_version = 0
    accepted = False
    armed = False
    awaiting_selection = False
    deadline = 0
    release_grace = 0
    drag_lease = None
    offered = ()
    route = mime = drop_point = drag_owner = None
    hover = Hover()
    hover_atom = connection.intern_atom(HOVER_ATOM)
    offer_atom = connection.intern_atom(OFFER_ATOM)
    outcome_atom = connection.intern_atom("_AXI_CHAT_RESULT")
    formats = ()
    stamp = 0
    entered = 0
    # XQueryPointer can report the source's drag icon instead of the
    # InputOnly receiver underneath it. Publish our XID, never the payload.
    rail_atom = connection.intern_atom("_AXI_DRAG_RAIL")
    root.change_property(rail_atom, Xatom.WINDOW, 32, [target.id])
    connection.flush()
    hover_id = 0
    release_atom = connection.intern_atom("_AXI_CHAT_RELEASE")
    ready_atom = connection.intern_atom("_AXI_CHAT_READY")
    landing = None

    def cancel_hover():
        nonlocal landing
        if hover.token:
            drag_log(hover_id, "rail", "leave", ms=round((time.monotonic() - entered) * 1000),
                     pending=int(landing is not None))
            landing = None
            target.delete_property(hover_atom)
            target.delete_property(offer_atom)
            target.delete_property(release_atom)
            target.delete_property(ready_atom)
            connection.flush()
            manager.event("dwell", target="", due=0)
        hover.update(None, 0)

    def emit(phase, **fields):
        manager.event(phase, **fields)
        if phase in ("armed", "enter", "drop", "received", "rejected", "cancelled"):
            print("[dock-download] xdnd", phase,
                  "uri-list", fields.get("uri_list", "-"), "version", fields.get("version", "-"),
                  flush=True, file=sys.stderr)

    def send(name, data):
        if source:
            source.send_event(protocol.event.ClientMessage(
                window=source.id, client_type=atoms[name], data=(32, data)),
                event_mask=0)
            connection.flush()

    def reset(phase):
        nonlocal source, accepted, awaiting_selection, release_grace
        cancel_hover()
        source, accepted, awaiting_selection = None, False, False
        if phase in ("received", "rejected", "cancelled"):
            release_grace = 0
        emit(phase)

    emit("ready", window=target.id, rect=rect)
    try:
        while True:
            current_rect = manager.geometry()
            if not current_rect and not armed and not source and not connection.pending_events():
                # No browser has leased the target. Avoid 100 X11 round trips/s
                # for pointer/selection queries while nobody can use downloads.
                select.select([connection.fileno()], [], [], 0.5)
                continue
            resized = bool(current_rect and list(current_rect) != list(rect))
            if resized:
                rect = current_rect
                x, y, width, height = rect
                target.configure(x=x, y=y, width=width, height=height)
            pointer = root.query_pointer()
            button_down = bool(pointer.mask & X.Button1Mask)
            owner = cached_owner if selection_events else (
                connection.get_selection_owner(atoms["XdndSelection"]) if button_down else None)
            # Arm at drag start, before the first crossing of the rectangle.
            # Arming only after a pointer enters races a fast button release.
            should_arm = bool(current_rect and owner and pointer.mask & X.Button1Mask)
            if should_arm:
                release_grace = time.monotonic() + .35
            # The source's queued Drop/Position may arrive after ButtonRelease.
            # Removing the input shape in that gap synthesizes a premature Leave.
            should_arm = should_arm or (current_rect and armed and time.monotonic() < release_grace)
            # Retain the target until SelectionNotify after button release.
            should_arm = bool(current_rect and (should_arm or awaiting_selection))
            if should_arm != armed or resized:
                changed = should_arm != armed
                armed = should_arm
                target.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted,
                                        0, 0, [(0, 0, width, height)] if armed else [])
                if armed:
                    target.configure(stack_mode=X.Above)
                connection.flush()
                if changed:
                    emit("armed" if armed else "idle")
            selection_changed = False
            while connection.pending_events():
                event = connection.next_event()
                if selection_events and isinstance(event, xfixes.SelectionNotify):
                    cached_owner = event.owner
                    selection_changed = True
                elif event.type == X.ClientMessage and event.data[0] == 32:
                    data = event.data[1]
                    kind = event.client_type
                    if kind == outcome_atom:
                        if data[0] in (hover_id, 0) and data[1] in LAND_RESULTS:
                            drag_log(data[0], "release", LAND_RESULTS[data[1]], ms=data[2])
                    elif kind == atoms["XdndEnter"]:
                        cancel_hover()
                        drag_lease = manager.current()
                        source = connection.create_resource_object("window", data[0])
                        source_version = min(5, data[1] >> 24)
                        offers = list(data[2:5])
                        if data[1] & 1:
                            prop = source.get_property(atoms["XdndTypeList"], Xatom.ATOM, 0, 256)
                            offers = list(prop.value) if prop and not prop.bytes_after else []
                        drag_owner = connection.get_selection_owner(atoms["XdndSelection"])
                        formats = [atoms[n] for n in HOVER_TYPES if atoms[n] in offers][:3]
                        offered = [n for n in OFFER_TYPES if source_version >= 3 and atoms[n] in offers]
                        route = mime = None
                        accepted = False
                        deadline = time.monotonic() + 15
                        emit("enter", uri_list="text/uri-list" in offered, version=source_version)
                    elif source and data[0] == source.id:
                        if kind == atoms["XdndPosition"]:
                            stamp = data[3]
                            # Always ask for position updates; accept COPY only.
                            route = manager.destination(drag_lease, data[2] >> 16, data[2] & 0xffff)
                            mime = "text/uri-list" if route == "download" and offered else None
                            accepted = bool(mime and drag_owner and accepts_copy(source, data[4], atoms))
                            if route != hover.token:
                                cancel_hover()
                            # Request motion updates, but never invite a drop on
                            # a row. The input driver lands it in the native pane.
                            send("XdndStatus", [target.id, 3 if accepted else 2, 0, 0,
                                                atoms["XdndActionCopy"] if accepted else 0])
                            deadline = time.monotonic() + 15
                            native = bool(route and route != "download" and drag_owner and source_version >= 3)
                            emit("position", accepted=accepted or native, target=route)
                        elif kind == atoms["XdndLeave"]:
                            reset("leave")
                        elif kind == atoms["XdndDrop"]:
                            cancel_hover()
                            released = root.query_pointer()
                            drop_point = released.root_x, released.root_y
                            if (accepted and route == "download" and route == manager.destination(drag_lease, *drop_point)
                                    and connection.get_selection_owner(atoms["XdndSelection"]) == drag_owner):
                                awaiting_selection = True
                                deadline = time.monotonic() + 3
                                target.convert_selection(atoms["XdndSelection"], atoms[mime],
                                                         atoms["AXI_XDND_PROBE_DATA"], data[2])
                                connection.flush()
                                emit("drop")
                            else:
                                send("XdndFinished", [target.id, 0, 0, 0, 0])
                                reset("rejected")
                elif event.type == X.SelectionNotify and awaiting_selection:
                    try:
                        if (event.property != atoms["AXI_XDND_PROBE_DATA"] or event.target != atoms[mime]
                                or event.selection != atoms["XdndSelection"]
                                or route != manager.destination(drag_lease, *drop_point)):
                            raise ValueError("selection-conversion-failed")
                        prop = target.get_property(event.property, X.AnyPropertyType, 0, 16384, delete=True)
                        if (not prop or prop.property_type != atoms[mime]
                                or prop.format != 8 or prop.bytes_after or route != "download"):
                            raise ValueError("unsupported-selection-transfer")
                        manager.submit(local_files(bytes(prop.value)), drag_lease)
                        # Probe has consumed a COPY only; never signal a move.
                        send("XdndFinished", [target.id, 1, atoms["XdndActionCopy"], 0, 0])
                        reset("received")
                    except (ValueError, OSError, UnicodeError) as error:
                        manager.phase, manager.error = "error", "内容来源或格式不受支持、任务已满或会话已失效"
                        manager.error_id = str(time.monotonic_ns())
                        send("XdndFinished", [target.id, 0, 0, 0, 0])
                        reset("rejected")
            # A stationary pointer may never generate another XdndPosition.
            # Recheck the physical button, owner and both leases every turn.
            if (source and source_version >= 3 and route and route != "download" and not awaiting_selection
                    and button_down and armed and owner and owner == drag_owner
                    and manager.destination(drag_lease, pointer.root_x, pointer.root_y) == route):
                now = time.monotonic()
                deadline = now + 15
                entering = hover.token != route
                fired = hover.update(route, now)
                if entering:
                    manager.event("dwell", target=route, due=hover.due)
                    hover_id = (hover_id + 1) & 0xffffffff or 1
                    entered = now
                    target.change_property(offer_atom, Xatom.CARDINAL, 32, [source_version, stamp, *formats])
                    target.change_property(hover_atom, Xatom.CARDINAL, 32, [hover_id, drag_owner.id])
                    drag_log(hover_id, "rail", "enter", formats=len(formats), uri=int(bool(offered)))
                    connection.flush()
                key = (hover_id, drag_owner.id)
                if landing is None:
                    request = target.get_property(release_atom, Xatom.CARDINAL, 0, 4, delete=True)
                    if (request and request.format == 32 and not request.bytes_after
                            and tuple(request.value) == (*key, pointer.root_x, pointer.root_y)):
                        # Local button-up arrived. X Button1 remains down until
                        # the driver moves to the verified pane or times out.
                        drag_log(hover_id, "release", "request", ms=round((now - entered) * 1000))
                        landing = manager.hover(drag_lease, route, target.id, hover_id, locate=True)
                    elif fired:
                        drag_log(hover_id, "dwell", "request", ms=round((now - entered) * 1000))
                        manager.hover(drag_lease, route, target.id, hover_id)
                if landing is not None and landing.done():
                    dest = landing.result()
                    response = list(key)
                    if (dest and connection.get_selection_owner(atoms["XdndSelection"]) == drag_owner
                            and all(type(n) is int and 0 < n < 32768 for n in dest["point"])):
                        response.extend([dest["xid"], dest["pid"], *dest["point"]])
                    drag_log(hover_id, "release", "driver-reply", ready=int(len(response) == 6))
                    target.change_property(ready_atom, Xatom.CARDINAL, 32, response)
                    connection.flush()
                    landing = None
                    hover.due = None
            elif hover.token:
                cancel_hover()
            if source and (time.monotonic() > deadline or (not awaiting_selection and
                          not pointer.mask & X.Button1Mask and time.monotonic() > release_grace)):
                if awaiting_selection:
                    send("XdndFinished", [target.id, 0, 0, 0, 0])
                reset("cancelled")
            # Selection ownership changes wake select immediately at drag start.
            # Idle pages need only a low-rate lease/geometry refresh; keep the
            # original fast path throughout actual dragging and conversion.
            interval = 0.02 if (not selection_events or button_down or armed or source or cached_owner) else 0.5
            select.select([connection.fileno()], [], [], 0 if selection_changed else interval)
    finally:
        current = root.get_property(rail_atom, Xatom.WINDOW, 0, 1)
        if current and tuple(current.value) == (target.id,):
            root.delete_property(rail_atom)
        target.destroy()
        connection.flush()
        connection.close()
