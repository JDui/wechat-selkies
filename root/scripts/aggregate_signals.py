"""Wake passive aggregate reads on X11 changes. No pixel or text access."""

from contextlib import closing
import select
import socket
import threading
import time


class DesktopSignals:
    """Separate X connection. Only the worker touches its event queue."""

    def __init__(self, targets, changed):
        self.targets = targets
        self.changed = changed
        self.ready = False
        self.failed = False
        self.properties = threading.Event()
        self.extend()
        self._reader, self._stop = socket.socketpair()
        self._thread = threading.Thread(target=self._run, daemon=True, name="aggregate-events")
        self._thread.start()

    def extend(self):
        # No permanent monitor if the browser vanishes without a close event.
        self.expires = time.monotonic() + 25

    def close(self):
        self.ready = False
        self.properties.set()
        self._stop.close()

    def _run(self):
        try:
            with self._reader:
                from Xlib import display
                with closing(display.Display()) as connection:
                    self._listen(connection)
        except Exception:
            # Closed X connection, unavailable extension or a window that
            # disappeared during subscription. Poll until the next retry.
            self.failed = True
        finally:
            self.ready = False
            self._stop.close()
            self.expires = 0
            self.properties.set()
            if self.failed:
                self.changed(None)

    def _listen(self, conn):
        from Xlib import X
        from Xlib.ext import damage

        if not conn.has_extension("DAMAGE"):
            self.failed = True
            return
        conn.damage_query_version()
        conn.set_error_handler(lambda *_: setattr(self, "failed", True))
        root = conn.screen().root
        mask = X.PropertyChangeMask | X.StructureNotifyMask
        root.change_attributes(event_mask=mask)
        layout = {conn.intern_atom(n) for n in (
            "_NET_ACTIVE_WINDOW", "_NET_CLIENT_LIST", "_NET_CURRENT_DESKTOP", "_NET_WORKAREA")}
        titles = {conn.intern_atom(n) for n in ("_NET_WM_NAME", "WM_NAME", "WM_HINTS")}
        details = {conn.intern_atom(n) for n in (
            "_NET_WM_STATE", "_NET_WM_PID", "WM_NORMAL_HINTS", "_NET_WM_WINDOW_TYPE", "WM_CLASS")}
        apps, watches = {}, {}
        for app, xid, width in self.targets:
            window = conn.create_resource_object("window", xid)
            window.change_attributes(event_mask=mask)
            apps[xid] = app
            if app and width:
                watches[window.damage_create(damage.DamageReportDeltaRectangles)] = (app, width)
        conn.sync()
        # Each newly created damage region includes the original contents.
        # The first real scan already covers these. Always empty it once.
        for _ in range(conn.pending_events()):
            conn.next_event()
        for key in watches:
            conn.damage_subtract(key)
        conn.sync()
        if self.failed:
            return
        damage_code = conn.extension_event.DamageNotify
        self.ready = True
        # Recheck any geometry changes that raced initial subscription.
        self.changed(None)
        pending = {}
        while not self.failed:
            now = time.monotonic()
            if now >= self.expires:
                return
            for key, deadline in tuple(pending.items()):
                if now >= deadline:
                    del pending[key]
                    conn.damage_subtract(key)
                    conn.flush()
                    self.changed(watches[key][0])
            # Keep damage outside the list accumulated server-side. Repeated
            # caret blinks and video repainting the same area generate no
            # additional delta until a list update starts a fresh region.
            deadline = min(pending.values(), default=self.expires)
            delay = 0 if conn.pending_events() else max(0, deadline - time.monotonic())
            readable, _, _ = select.select([self._reader, conn], [], [], delay)
            if self._reader in readable:
                return
            for _ in range(256):
                if not conn.pending_events():
                    break
                event = conn.next_event()
                if event.type == damage_code:
                    key = event.damage
                    if key in watches and event.area.x < watches[key][1]:
                        pending.setdefault(key, time.monotonic() + .075)
                elif event.type == X.PropertyNotify:
                    if event.window.id == root.id:
                        if event.atom not in layout:
                            continue
                        self.changed(None)
                    elif event.atom in details:
                        self.changed(None)
                    elif event.atom in titles:
                        self.changed(apps.get(event.window.id))
                    else:
                        continue
                    self.properties.set()
                elif event.type in (X.ConfigureNotify, X.MapNotify, X.UnmapNotify, X.DestroyNotify):
                    self.changed(None)
