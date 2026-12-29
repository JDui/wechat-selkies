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
import threading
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
DWELL_SECONDS = 1.2
HANDOFF_ATOM = "_AXI_CHAT_HANDOFF"
PARK_REQUEST = "_AXI_CHAT_PARK_REQUEST"
PARK_ATOM = "_AXI_CHAT_PARKED"
ANCHOR_ATOM = "_AXI_CHAT_ANCHOR"
OFFER_ATOM = "_AXI_CHAT_OFFER"
LAND_RESULTS = {1: "released-in-editor", 2: "visit-changed", 3: "no-destination",
                4: "editor-blocked", 5: "motion-unconfirmed", 6: "driver-timeout",
                7: "driver-error", 8: "button-up", 9: "rail-blocked", 10: "no-visit", 11: "rail-release"}


def drag_log(serial, mode, stage, **metrics):
    """Only static reason codes, flags and counters. Never include a row or payload."""
    fields = " ".join(f"{key}={value}" for key, value in metrics.items())
    print(f"[aggregate-drag] {time.strftime('%H:%M:%S')} visit={serial} mode={mode} stage={stage} {fields}",
          flush=True, file=sys.stderr)


def _watch_landing(serial, source, main):
    """Briefly observe XDND replies to this source only. No input or selection data."""
    from Xlib import X, display
    from Xlib.ext import record
    from Xlib.protocol import rq

    control = stream = stop = context = None
    try:
        control = display.Display()
        if not control.has_extension("RECORD"):
            drag_log(serial, "native", "no-receipts")
            return
        mask = ~control.display.info.resource_id_mask
        client = source & mask
        if not client:
            return
        stream = display.Display()
        status = control.intern_atom("XdndStatus")
        finished = control.intern_atom("XdndFinished")
        last = None
        seen = False

        def reply(packet):
            nonlocal last, seen
            if seen or packet.category != record.FromServer or packet.client_swapped:
                return
            data = packet.data
            while len(data) >= 32:
                event, data = rq.EventField(None).parse_binary_value(data, stream.display, None, None)
                if (event.type != X.ClientMessage or event.window.id != source
                        or event.client_type not in (status, finished) or event.data[0] != 32):
                    continue
                words = event.data[1]
                if (words[0] ^ main) & mask:
                    continue
                accepted = words[1] & 1
                if event.client_type == finished:
                    drag_log(serial, "native", "finished", accepted=accepted)
                    seen = True
                    stop.cancel()
                    disable()
                    return
                elif last != accepted:
                    last = accepted
                    drag_log(serial, "native", "editor-status", accepted=accepted)

        # Filter by client and event type at the server. This context has a
        # fixed lifetime and is never enabled during idle or manual dragging.
        request = dict(core_requests=(0, 0), core_replies=(0, 0), ext_requests=(0, 0, 0, 0),
                       ext_replies=(0, 0, 0, 0), delivered_events=(X.ClientMessage, X.ClientMessage),
                       device_events=(0, 0), errors=(0, 0), client_started=False, client_died=False)
        context = control.record_create_context(0, [client], [request])
        control.sync()

        def disable():
            control.record_disable_context(context)
            control.flush()

        stop = threading.Timer(1.8, disable)
        stop.start()
        stream.record_enable_context(context, reply)
        if not seen:
            drag_log(serial, "native", "finish-unobserved", status=int(last is not None))
    except Exception as exc:
        drag_log(serial, "native", "receipt-unavailable", error=type(exc).__name__)
    finally:
        if stop:
            stop.cancel()
            stop.join()
        if stream:
            stream.close()
        if control:
            if context:
                control.record_free_context(context)
            control.close()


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
        "XdndActionCopy", "XdndActionList", *OFFER_TYPES, "AXI_XDND_PROBE_DATA", "INCR")}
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
    handoff_atom = connection.intern_atom(HANDOFF_ATOM)
    anchor_atom = connection.intern_atom(ANCHOR_ATOM)
    outcome_atom = connection.intern_atom("_AXI_CHAT_RESULT")
    offers = ()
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
    park_request = connection.intern_atom(PARK_REQUEST)
    park_atom = connection.intern_atom(PARK_ATOM)
    parked = None
    landing = dwell = None
    fallback_ready = False

    def route_point(px, py):
        # Qt may query the real cursor while processing dragMove. Only
        # translate the exact private anchor of this already-fired visit.
        if hover.token and hover.due is None and drag_owner:
            anchor = target.get_property(anchor_atom, Xatom.CARDINAL, 0, 6)
            if (anchor and anchor.format == 32 and not anchor.bytes_after and len(anchor.value) == 6
                    and tuple(anchor.value[:4]) == (hover_id, drag_owner.id, px, py)):
                return tuple(anchor.value[4:])
        return px, py

    def cancel_hover():
        nonlocal landing, dwell, fallback_ready
        if hover.token:
            drag_log(hover_id, "rail", "leave", ms=round((time.monotonic() - entered) * 1000),
                     pending=int(landing is not None))
            landing = dwell = None
            fallback_ready = False
            target.delete_property(hover_atom)
            target.delete_property(anchor_atom)
            target.delete_property(offer_atom)
            target.delete_property(park_request)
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
        nonlocal source, accepted, awaiting_selection, release_grace, parked
        if parked is not None:
            connection.ungrab_pointer(X.CurrentTime)
            target.delete_property(park_atom)
            parked = None
            connection.flush()
        cancel_hover()
        source, accepted, awaiting_selection = None, False, False
        if phase in ("received", "rejected", "cancelled"):
            release_grace = 0
        emit(phase)

    def deliver(token, point, timestamp, *, epoch=None):
        nonlocal armed, release_grace
        from aggregate_forward import relay_drop
        cancel_hover()
        emit("drop")
        armed = False
        release_grace = 0
        if parked:
            connection.ungrab_pointer(X.CurrentTime)
        target.shape_rectangles(shape.SO.Set, shape.SK.Input, X.Unsorted, 0, 0, [])
        # Keep the XID until Finished, but remove the InputOnly window
        # from hit testing while the original list is being selected.
        target.unmap()
        target.change_property(handoff_atom, Xatom.CARDINAL, 32, [hover_id, drag_owner.id])
        connection.sync()
        drag_log(hover_id, "handoff", "drop", formats=len(offers), continued=int(bool(parked)))
        try:
            stage = relay_drop(token, target.id, hover_id, (*point, 1, 1), drag_owner.id,
                               source_version, offers, timestamp,
                               lambda: manager.destination(drag_lease, *point) == token,
                               expected_epoch=epoch)
        except Exception as exc:
            drag_log(hover_id, "handoff", "error", error=type(exc).__name__)
            stage = "handoff-error"
        finally:
            target.delete_property(handoff_atom)
            target.map()
        success = stage == "finished"
        send("XdndFinished", [target.id, int(success), atoms["XdndActionCopy"] if success else 0, 0, 0])
        if not success:
            manager.event("handoff-failed", reason=stage)
        reset("received" if success else "rejected")

    def park(timestamp, point):
        nonlocal parked
        proof = target.get_property(park_request, Xatom.CARDINAL, 0, 3, delete=True)
        if (not proof or proof.bytes_after or len(proof.value) != 3
                or tuple(proof.value[:2]) != (hover_id, drag_owner.id)
                or (proof.value[2] ^ drag_owner.id) & ~connection.display.info.resource_id_mask):
            return False
        # The physical button is still down after Qt has ended its own
        # drag loop. Grab only the pointer, never the keyboard or selection.
        for _ in range(5):
            if not root.query_pointer().mask & X.Button1Mask:
                return False
            result = target.grab_pointer(False, X.ButtonReleaseMask, X.GrabModeAsync, X.GrabModeAsync,
                                         X.NONE, X.NONE, X.CurrentTime)
            if result == X.GrabSuccess:
                parked = dict(time=timestamp, until=time.monotonic() + 30,
                              verified=None, point=point)
                target.change_property(park_atom, Xatom.CARDINAL, 32, [drag_owner.id])
                connection.flush()
                drag_log(hover_id, "handoff", "held", formats=len(offers))
                return True
            time.sleep(.008)
        drag_log(hover_id, "handoff", "grab-failed")
        return False

    def abort_park(reason):
        drag_log(hover_id, "handoff", reason)
        send("XdndFinished", [target.id, 0, 0, 0, 0])
        reset("cancelled")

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
                    elif parked is not None:
                        # The original Drop has already been accepted. No
                        # subsequent XDND position may replace this gesture.
                        continue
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
                        offers = list(dict.fromkeys(a for a in offers if a))
                        offered = [n for n in OFFER_TYPES if source_version >= 3 and atoms[n] in offers]
                        route = mime = None
                        accepted = False
                        deadline = time.monotonic() + 15
                        emit("enter", uri_list="text/uri-list" in offered, version=source_version)
                    elif source and data[0] == source.id:
                        if kind == atoms["XdndPosition"]:
                            stamp = data[3]
                            # Always ask for position updates; accept COPY only.
                            point = route_point(data[2] >> 16, data[2] & 0xffff)
                            route = manager.destination(drag_lease, *point)
                            mime = "text/uri-list" if route == "download" and offered else None
                            chat = bool(route and route != "download" and source_version >= 3 and offers)
                            previous = accepted
                            accepted = bool((mime or chat) and drag_owner and accepts_copy(source, data[4], atoms))
                            if route != hover.token:
                                cancel_hover()
                            elif chat and accepted != previous:
                                if accepted:
                                    target.change_property(ready_atom, Xatom.CARDINAL, 32, [hover_id, drag_owner.id, 1])
                                else:
                                    target.delete_property(ready_atom)
                            # A native COPY can be handed off without ever taking
                            # ownership or converting a format on the rail.
                            send("XdndStatus", [target.id, 3 if accepted else 2, 0, 0,
                                                atoms["XdndActionCopy"] if accepted else 0])
                            deadline = time.monotonic() + 15
                            native = bool(route and route != "download" and drag_owner and source_version >= 3)
                            emit("position", accepted=accepted or native, target=route)
                        elif kind == atoms["XdndLeave"]:
                            reset("leave")
                        elif kind == atoms["XdndDrop"]:
                            captured = hover.token
                            allow_handoff = fallback_ready
                            released = root.query_pointer()
                            drop_point = route_point(released.root_x, released.root_y)
                            ok = (accepted and route and route == manager.destination(drag_lease, *drop_point)
                                  and connection.get_selection_owner(atoms["XdndSelection"]) == drag_owner)
                            if (ok and captured == route and released.mask & X.Button1Mask
                                    and park(data[2] or stamp, drop_point)):
                                continue
                            cancel_hover()
                            if ok and route == "download":
                                awaiting_selection = True
                                deadline = time.monotonic() + 3
                                target.convert_selection(atoms["XdndSelection"], atoms[mime],
                                                         atoms["AXI_XDND_PROBE_DATA"], data[2])
                                connection.flush()
                                emit("drop")
                            elif ok and allow_handoff and captured == route and not released.mask & X.Button1Mask:
                                deliver(route, drop_point, data[2] or stamp)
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
            if parked is not None:
                # The original source still owns the selection and awaits
                # Finished. Re-evaluate the leased rows from physical motion.
                pointer = root.query_pointer()
                button_down = bool(pointer.mask & X.Button1Mask)
                actual = pointer.root_x, pointer.root_y
                proof = target.get_property(park_atom, Xatom.CARDINAL, 0, 1)
                if (not proof or tuple(proof.value) != (drag_owner.id,)
                        or not current_rect or time.monotonic() >= parked["until"]
                        or pointer.mask & (X.Button2Mask | X.Button3Mask)
                        or connection.get_selection_owner(atoms["XdndSelection"]) != drag_owner):
                    abort_park("held-cancelled")
                    continue
                if dwell is not None and dwell.done() and isinstance(dwell.result(), dict):
                    selected = dwell.result()
                    if selected.get("epoch") is not None and selected.get("frame"):
                        parked["verified"] = (hover.token, parked["point"], selected)
                hit = manager.destination(drag_lease, *actual)
                if not button_down:
                    if hit and hit != "download" and hit == hover.token:
                        deliver(hit, actual, parked["time"])
                    elif not hit and parked["verified"]:
                        token, card, selected = parked["verified"]
                        left, top, wide, high, nav = selected["frame"]
                        if (left + nav <= actual[0] < left + wide and top <= actual[1] < top + high
                                and manager.destination(drag_lease, *card) == token):
                            deliver(token, card, parked["time"], epoch=selected["epoch"])
                        else:
                            abort_park("left-chat")
                    else:
                        abort_park("no-confirmed-target")
                    continue
                if hit == "download":
                    hit = None
                if (not hit and actual[0] >= x + width and hover.token and dwell is not None
                        and not dwell.done()):
                    # The row activation can paint just before its accessibility
                    # acknowledgement. Preserve that visit briefly on the way to
                    # the right pane. Another row or a release never waits here.
                    until = parked.setdefault("settle", time.monotonic() + .28)
                    if time.monotonic() < until:
                        select.select([connection.fileno()], [], [], .012)
                        continue
                else:
                    parked.pop("settle", None)
                if hit != hover.token:
                    cancel_hover()
                    if hit:
                        parked["verified"] = None
                    emit("position", accepted=bool(hit), target=hit)
                route = hit
                if hit:
                    parked["point"] = actual
                deadline = parked["until"]
            # A stationary pointer may never generate another XdndPosition.
            # Recheck the physical button, owner and both leases every turn.
            if (source and source_version >= 3 and route and route != "download" and not awaiting_selection
                    and button_down and armed and owner and owner == drag_owner
                    and manager.destination(drag_lease, *route_point(pointer.root_x, pointer.root_y)) == route):
                now = time.monotonic()
                deadline = now + 15
                entering = hover.token != route
                fired = hover.update(route, now)
                if entering:
                    manager.event("dwell", target=route, due=hover.due)
                    hover_id = (hover_id + 1) & 0xffffffff or 1
                    entered = now
                    target.change_property(offer_atom, Xatom.CARDINAL, 32, [source_version, stamp, *offers])
                    target.change_property(hover_atom, Xatom.CARDINAL, 32, [hover_id, drag_owner.id])
                    if accepted:
                        target.change_property(ready_atom, Xatom.CARDINAL, 32, [hover_id, drag_owner.id, 1])
                    drag_log(hover_id, "rail", "enter", formats=len(offers), uri=int(bool(offered)),
                             copy=int(accepted))
                    connection.flush()
                key = (hover_id, drag_owner.id)
                if landing is None:
                    request = target.get_property(release_atom, Xatom.CARDINAL, 0, 6, delete=True)
                    at = pointer.root_x, pointer.root_y
                    if (request and request.format == 32 and not request.bytes_after
                            and len(request.value) in (4, 6) and tuple(request.value[:2]) == key
                            and (at == tuple(request.value[4:6])
                                 or tuple(request.value[2:4]) in (at, route_point(*at)))):
                        # Local button-up arrived. X Button1 remains down until
                        # the driver moves to the verified pane or times out.
                        drag_log(hover_id, "release", "request", ms=round((now - entered) * 1000))
                        fallback_ready = False
                        # Selection can already be underway with the pointer
                        # temporarily aligned to WeChat's original list. Join
                        # that visit rather than activating the row twice.
                        if dwell is not None:
                            landing = dwell
                        else:
                            landing = manager.hover(drag_lease, route, target.id, hover_id, locate=True)
                    elif fired:
                        drag_log(hover_id, "dwell", "request", ms=round((now - entered) * 1000))
                        dwell = manager.hover(drag_lease, route, target.id, hover_id)
                if landing is not None and landing is dwell and dwell.done() and dwell.result():
                    landing = manager.hover(drag_lease, route, target.id, hover_id, locate=True)
                if landing is not None and landing.done():
                    dest = landing.result()
                    response = list(key)
                    if (dest and connection.get_selection_owner(atoms["XdndSelection"]) == drag_owner
                            and all(type(n) is int and 0 < n < 32768 for n in dest["point"])):
                        response.extend([dest["xid"], dest["pid"], *dest["point"]])
                        if parked is not None:
                            parked["verified"] = (route, parked["point"], dest)
                        else:
                            threading.Thread(target=_watch_landing, name="xdnd-receipt", daemon=True,
                                             args=(hover_id, source.id, dest["xid"])).start()
                    elif not dest and accepted and manager.destination(drag_lease, *route_point(
                            pointer.root_x, pointer.root_y)) == route:
                        # Only a failed held selection may fall back to an
                        # actual COPY Drop here. Never retry a native landing.
                        fallback_ready = True
                        response.append(0)
                    else:
                        manager.event("handoff-failed", reason="unconfirmed-chat")
                    drag_log(hover_id, "release", "driver-reply", ready=int(len(response) == 6),
                             fallback=int(len(response) == 3))
                    target.change_property(ready_atom, Xatom.CARDINAL, 32, response)
                    connection.flush()
                    landing = None
                    hover.due = None
            elif hover.token and not (accepted and not button_down and time.monotonic() < release_grace):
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
