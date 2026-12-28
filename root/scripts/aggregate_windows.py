"""Reversible single-window WeChat/QQ mode for the Openbox desktop."""

import os
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass


APPS = ("wechat", "qq")
CLASSES = {
    "wechat": {"wechat", "weixin", "com.tencent.wechat", "com.tencent.weixin"},
    "qq": {"qq", "qqnt", "qq nt", "linuxqq", "com.qq.qq", "com.tencent.qq"},
}
MAIN_TITLES = {
    "wechat": re.compile(r"(?:微信(?:[（(]测试版[)）])?|wechat(?: beta)?|weixin)", re.I),
    "qq": re.compile(r"(?:腾讯\s*)?qq(?:\s*nt)?", re.I),
}
_BADGE = r"[\[(（【]\s*\d+\s*[+＋]?\s*[\])）】]"
COUNT = re.compile(rf"^{_BADGE}\s*|\s*{_BADGE}$")
_AUX_ROLE = re.compile(
    rb"(?:^|[\s_-])(?:pop[ _-]?up|dialog|bubble|preview|viewer|image|video|media|notification|tooltip|devtools|splash)"
    rb"(?:$|[\s_-])", re.I)
MAXIMIZED = ("_NET_WM_STATE_MAXIMIZED_HORZ", "_NET_WM_STATE_MAXIMIZED_VERT")
FULLSCREEN = "_NET_WM_STATE_FULLSCREEN"
MOTIF = "_MOTIF_WM_HINTS"
HIDDEN = "_NET_WM_STATE_HIDDEN"


def titlebar_height(app, native_width):
    """Only crop a main chat with a known navigation pane, never native view."""
    if not native_width or app not in APPS:
        return 0
    default = 34 if app == "wechat" else 32
    try:
        value = int(os.environ.get(f"SELKIES_AGGREGATE_{app.upper()}_TITLEBAR", default))
    except ValueError:
        return default
    return max(0, min(value, 96))


@dataclass(frozen=True)
class OpenedPage:
    """A navigation result without a chat. Zero means the main window's pane."""
    xid: int = 0
    surface: object = None


@dataclass
class _Client:
    win: object
    key: tuple
    states: set
    fixed: tuple
    min_width: int
    min_height: int


@dataclass
class _Original:
    rect: tuple
    states: set
    decorations: tuple = ()
    size_hint: tuple = ()


class AggregateWindows:
    """Own a single layout transaction until the user returns to the desktop.

    Xlib is optional for non-desktop users of the notification bridge. Keep a
    connection across polls. Only the accessibility reader knows about
    individual chats. This layer owns the two *main* windows exclusively.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._conn = None
        self._saved = {}
        self._old_focus = None

    @contextmanager
    def _session(self):
        with self._lock:
            try:
                if self._conn is None:
                    from Xlib import display
                    self._conn = display.Display()
                    self._root = self._conn.screen().root
                    self._atoms = {}
                yield
            except RuntimeError:
                raise
            except Exception as exc:
                if self._conn is not None:
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                raise RuntimeError("X11 desktop unavailable") from exc

    def _atom(self, name):
        if name not in self._atoms:
            self._atoms[name] = self._conn.intern_atom(name)
        return self._atoms[name]

    def _prop(self, win, name):
        from Xlib import X
        prop = win.get_full_property(self._atom(name), X.AnyPropertyType)
        return prop.value if prop is not None else ()

    def _first(self, win, name, default=0):
        values = self._prop(win, name)
        return int(values[0]) if len(values) else default

    def _title(self, win):
        title = self._prop(win, "_NET_WM_NAME") or win.get_wm_name() or ""
        if isinstance(title, bytes):
            title = title.decode("utf-8", "replace")
        return " ".join(str(title).rstrip("\x00").split()).strip()

    def _client(self, win, desktop):
        from Xlib import Xutil
        classes = {token.strip().casefold() for token in win.get_wm_class() or ()}
        owners = [name for name in APPS if classes & CLASSES[name]]
        if len(owners) != 1 or win.get_wm_transient_for():
            return None
        app = owners[0]
        if self._first(win, "_NET_WM_DESKTOP", desktop) not in (desktop, 0xFFFFFFFF):
            return None
        types = tuple(self._prop(win, "_NET_WM_WINDOW_TYPE"))
        normal = self._atom("_NET_WM_WINDOW_TYPE_NORMAL")
        # Linux Weixin 4.1 advertises a KDE-specific override before NORMAL.
        # Only accept that exact fallback pair, never DIALOG followed by NORMAL.
        if types and types != (normal,):
            if app != "wechat" or types != (self._atom("_KDE_NET_WM_WINDOW_TYPE_OVERRIDE"), normal):
                return None
        states = set(self._prop(win, "_NET_WM_STATE"))
        if self._atom("_NET_WM_STATE_MODAL") in states:
            return None
        key = (app, win.id, self._first(win, "_NET_WM_PID"))
        # A separate image viewer, chat or file picker can have exactly the
        # same WM_CLASS. Only bind a canonical main title. Once bound, allow
        # the same process/window to change its title on new messages.
        if key not in self._saved:
            if not MAIN_TITLES[app].fullmatch(COUNT.sub("", self._title(win))):
                return None
            # Electron auxiliary windows can also use the app's exact main
            # title and NORMAL type. Never promote a popup just by its size.
            role = self._prop(win, "WM_WINDOW_ROLE")
            if (win.get_attributes().override_redirect or
                    (role and _AUX_ROLE.search(bytes(role).rstrip(b"\x00")))):
                return None
        hints = win.get_wm_normal_hints()
        fixed = ()
        if hints and hints["flags"] & Xutil.PMinSize and hints["flags"] & Xutil.PMaxSize:
            size = (hints["min_width"], hints["min_height"])
            if min(size) > 0 and size == (hints["max_width"], hints["max_height"]):
                fixed = size
        minimum = hints and hints["flags"] & Xutil.PMinSize
        min_width = hints["min_width"] if minimum else 0
        min_height = hints["min_height"] if minimum else 0
        return _Client(win, key, states, fixed, max(160, min_width), max(1, min_height))

    def _prune(self, ids):
        # A client may recycle an XID even before the next poll.
        from Xlib import X
        destroyed = set()
        for _ in range(self._conn.pending_events()):
            event = self._conn.next_event()
            if event.type == X.DestroyNotify:
                destroyed.add(event.window.id)
        for key in tuple(self._saved):
            if key[1] in destroyed or key[1] not in ids:
                del self._saved[key]
        if self._old_focus in destroyed:
            self._old_focus = 0

    @staticmethod
    def _contains(outer, inner):
        x, y, w, h = outer
        a, b, width, height = inner
        return (width > 0 and height > 0 and x <= a and y <= b and
                a + width <= x + w and b + height <= y + h)

    def _frame(self, win):
        # Openbox reparents clients. The root's stacking order and the
        # complete frame bounds (including borders) are authoritative.
        for _ in range(8):
            parent = win.query_tree().parent
            if parent == self._root:
                return win
            if not parent:
                return None
            win = parent
        return None

    def _covered_by(self, front, back, bounds, area):
        from Xlib import X, error
        if front.fixed or back.fixed or self._atom("_NET_WM_STATE_SHADED") in front.states:
            return False
        try:
            if (front.win.get_attributes().map_state != X.IsViewable or
                    back.win.get_attributes().map_state != X.IsViewable or
                    self._first(front.win, "_NET_WM_WINDOW_OPACITY", 0xffffffff) != 0xffffffff):
                return False
            top, lower = self._frame(front.win), self._frame(back.win)
            if not top or not lower or top == lower:
                return False
            g = lower.get_geometry()
            rect = (g.x, g.y, g.width + 2 * g.border_width, g.height + 2 * g.border_width)
            if not self._contains(bounds, rect) or not self._contains(area, rect):
                return False
            # XQueryTree orders children bottom to top. A transient opening,
            # a restack or a user switch invalidates permission to backfill.
            stack = self._root.query_tree().children
            return (stack.index(lower) < stack.index(top)
                    and self._first(self._root, "_NET_ACTIVE_WINDOW") == front.win.id)
        except (error.BadWindow, ValueError):
            return False

    def _article_window(self, front, wechat):
        """A click can raise a chat over an article, never over a modal or viewer."""
        if not wechat or front.get_attributes().override_redirect:
            return False
        normal = self._atom("_NET_WM_WINDOW_TYPE_NORMAL")
        types = tuple(self._prop(front, "_NET_WM_WINDOW_TYPE"))
        if types and types not in ((normal,), (self._atom("_KDE_NET_WM_WINDOW_TYPE_OVERRIDE"), normal)):
            return False
        role = bytes(self._prop(front, "WM_WINDOW_ROLE")).rstrip(b"\x00")
        classes = {token.strip().casefold() for token in front.get_wm_class() or ()}
        title = self._title(front)
        if (_AUX_ROLE.search(role) or not title
                or re.search(r"图片查看|视频播放|文件预览|登录|通话|image viewer|video player", title, re.I)):
            return False
        if classes & {"wechatappex", "weixinappex", "wechatwebview", "weixinwebview"}:
            return True
        return bool(classes & CLASSES["wechat"] and wechat.key[2]
                    and self._first(front, "_NET_WM_PID") == wechat.key[2]
                    and (re.search(rb"web|browser|article", role, re.I)
                         or re.search(r"公众号|微信公众平台|微信读书|WeChat (?:Articles|Browser)", title, re.I)))

    def _scan(self):
        from Xlib import error
        desktop = self._first(self._root, "_NET_CURRENT_DESKTOP")
        coords = self._prop(self._root, "_NET_WORKAREA")[desktop * 4:desktop * 4 + 4]
        if len(coords) == 4 and min(coords[2:]) > 0:
            area = tuple(map(int, coords))
        else:
            geom = self._root.get_geometry()
            area = (0, 0, geom.width, geom.height)
        active = self._first(self._root, "_NET_ACTIVE_WINDOW")
        ids = self._prop(self._root, "_NET_CLIENT_LIST")
        self._prune(ids)
        windows = {}
        managed = {}
        for wid in ids:
            try:
                client = self._client(self._conn.create_resource_object("window", int(wid)), desktop)
            except error.BadWindow:
                continue
            if client is None:
                continue
            app = client.key[0]
            # Some clients publish _NET_WM_PID after their first map. The
            # original saved rectangle still belongs to this same live XID:
            # _prune already discarded every destroyed window above.
            pending = (app, client.key[1], 0)
            if client.key[2] and pending in self._saved and client.key not in self._saved:
                self._saved[client.key] = self._saved.pop(pending)
            if client.key in self._saved:
                managed[client.key] = client
            # Prefer a resizable main window over an old fixed-size login
            # screen. A launcher with no PID cannot own an AT-SPI session.
            # Keep the original choice across focus changes when ranks tie.
            previous = windows.get(app)
            if previous is None or (
                    not client.fixed, bool(client.key[2]), client.key in self._saved
            ) > (
                    not previous.fixed, bool(previous.key[2]), previous.key in self._saved
            ):
                windows[app] = client
        available = [app for app in APPS if app in windows]
        active_token = next((name for name, client in windows.items() if client.win.id == active), "")
        inset_limit = max(0, area[2] - windows[active_token].min_width) if active_token else area[2]
        overlay = None
        blocking = article = False
        if active and not active_token and active in ids:
            try:
                front = self._conn.create_resource_object("window", active)
                blocking = bool(front.get_wm_transient_for() or
                                self._atom("_NET_WM_STATE_MODAL") in self._prop(front, "_NET_WM_STATE"))
                overlay = self._geometry(front)
                article = not blocking and self._article_window(front, windows.get("wechat"))
            except error.BadWindow:
                pass
        frames = {name: self._geometry(c.win) for name, c in windows.items()}
        hidden = {name for name, c in windows.items() if self._atom(HIDDEN) in c.states}
        covered = set()
        if active_token and active_token not in hidden:
            front = windows[active_token]
            for name, client in windows.items():
                if (name != active_token and name not in hidden
                        and self._covered_by(front, client, frames[active_token], area)):
                    covered.add(name)
        clients = tuple(sorted((name, c.key, c.fixed, c.min_width, c.min_height)
                               for name, c in windows.items()))
        result = {
            "available": available,
            "active": windows[active_token].key[0] if active_token else "other",
            "pids": {app: client.key[2] for app, client in windows.items()},
            "xids": {app: client.key[1] for app, client in windows.items()},
            "frames": frames, "hidden": hidden, "covered": covered,
            "fixed": {app for app, client in windows.items() if client.fixed},
            "article": article, "overlay": overlay, "blocking": blocking, "origin": area[0], "top": area[1],
            "inset_limit": inset_limit,
            "active_id": active,
            "width": area[2], "height": area[3],
            "signature": (area, clients, bool(active and not active_token),
                          tuple(sorted(hidden)), tuple(sorted(covered))),
        }
        return result, windows, area, managed, ids

    def inspect(self):
        with self._session():
            return self._scan()[0]

    def qq_page_window(self, owner, title):
        """Only an explicit page open may check a newly focused QQ window."""
        pid, main = owner
        if not pid or not main:
            return 0
        try:
            with self._session():
                from Xlib import X, error
                xid = self._first(self._root, "_NET_ACTIVE_WINDOW")
                if not xid or xid == main:
                    return 0
                front = self._conn.create_resource_object("window", xid)
                try:
                    attr = front.get_attributes()
                    if (attr.override_redirect or attr.map_state != X.IsViewable or front.get_wm_transient_for()
                            or self._first(front, "_NET_WM_PID") != pid
                            or self._atom("_NET_WM_STATE_MODAL") in self._prop(front, "_NET_WM_STATE")):
                        return 0
                    types = tuple(self._prop(front, "_NET_WM_WINDOW_TYPE"))
                    classes = {token.strip().casefold() for token in front.get_wm_class() or ()}
                    role = bytes(self._prop(front, "WM_WINDOW_ROLE")).rstrip(b"\x00")
                    if (not classes & CLASSES["qq"] or _AUX_ROLE.search(role)
                            or types and types != (self._atom("_NET_WM_WINDOW_TYPE_NORMAL"),)
                            or COUNT.sub("", self._title(front)) != title):
                        return 0
                    return xid if self._first(self._root, "_NET_ACTIVE_WINDOW") == xid else 0
                except error.BadWindow:
                    return 0
        except RuntimeError:
            return 0

    def navigation_valid(self, app, pid, xid, foreground_xid):
        """Recheck an explicit navigation without a desktop-wide layout scan.

        Locating a row can start in a covered client while the *other* main
        window still owns focus. The actual click requires the target's own
        foreground XID. Neither case authorizes passive background scrolling.
        """
        if app not in APPS or not pid or not xid or not foreground_xid:
            return False
        try:
            with self._session():
                from Xlib import X, error
                if self._first(self._root, "_NET_ACTIVE_WINDOW") != foreground_xid:
                    return False
                keys = [(app, xid, pid)]
                if foreground_xid != xid:
                    owner = next((k for k in self._saved if k[1] == foreground_xid), None)
                    if not owner or owner[0] == app:
                        return False
                    keys.append(owner)
                desktop = self._first(self._root, "_NET_CURRENT_DESKTOP")
                for key in keys:
                    if key not in self._saved:
                        return False
                    win = self._conn.create_resource_object("window", key[1])
                    try:
                        client = self._client(win, desktop)
                        if (not client or client.key != key or self._atom(HIDDEN) in client.states
                                or (key[1] == xid and client.fixed)
                                or win.get_attributes().map_state != X.IsViewable):
                            return False
                    except error.BadWindow:
                        return False
                # Drain DestroyNotify *after* the round trips. Reused XIDs,
                # even within the same process, lose the saved window record.
                ids = self._prop(self._root, "_NET_CLIENT_LIST")
                active = self._first(self._root, "_NET_ACTIVE_WINDOW")
                self._prune(ids)
                return active == foreground_xid and all(key in self._saved for key in keys)
        except RuntimeError:
            return False

    def _send(self, win, kind, *data):
        from Xlib import X
        from Xlib.protocol.event import ClientMessage
        # Coordinates can be negative when restoring a partially offscreen window.
        words = [int(value) & 0xFFFFFFFF for value in data]
        message = ClientMessage(window=win, client_type=self._atom(kind),
                                data=(32, words + [0] * (5 - len(words))))
        self._root.send_event(message, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)

    def _state(self, win, enabled, *names):
        first = self._atom(names[0])
        second = self._atom(names[1]) if len(names) > 1 else 0
        self._send(win, "_NET_WM_STATE", enabled, first, second, 2)

    def _wait(self, predicate):
        # An XSync round-trip does not imply that Openbox consumed our events.
        deadline = time.monotonic() + 0.24
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.012)

    def _geometry(self, win):
        pos = self._root.translate_coords(win, 0, 0)
        geom = win.get_geometry()
        return pos.x, pos.y, geom.width, geom.height

    def _move(self, win, rect):
        from Xlib import X
        # StaticGravity uses client coordinates, even on reparenting WMs.
        self._send(win, "_NET_MOVERESIZE_WINDOW", X.StaticGravity | (15 << 8) | (2 << 12), *rect)

    def _fit_size(self, client, saved, desktop=(0, 0), requested=(0, 0)):
        """Allow a screen-sized client to extend under the rail and above the desktop."""
        from Xlib import X, Xutil
        if not saved.size_hint and (client.fixed or all(r <= d for r, d in zip(requested, desktop))):
            return
        win = client.win
        atom = self._atom("WM_NORMAL_HINTS")
        prop = win.get_full_property(atom, X.AnyPropertyType)
        if not prop or prop.format != 32 or len(prop.value) < 9:
            return
        current = tuple(prop.value)
        original = current
        if saved.size_hint:
            before, applied = saved.size_hint
            # Do not overwrite a newer constraint set by the application.
            if current == applied:
                original = before
            saved.size_hint = ()
        # ICCCM XSizeHints words 7 and 8 are max_width and max_height.
        # Preserve the application's own more restrictive limits.
        desired = list(original)
        if not client.fixed and original[0] & Xutil.PMaxSize:
            for index, (size, wanted) in enumerate(zip(desktop, requested), 7):
                if size <= original[index] < wanted:
                    desired[index] = wanted
        desired = tuple(desired)
        if desired != original:
            saved.size_hint = original, desired
        if desired != current:
            win.change_property(atom, prop.property_type, 32, desired)

    def _activate(self, win):
        self._send(win, "_NET_ACTIVE_WINDOW", 2, 0)
        self._wait(lambda: self._first(self._root, "_NET_ACTIVE_WINDOW") == win.id)

    def _remove_frame(self, client, saved):
        # Openbox's "undecorated" state may leave a theme border, shifting
        # full-width/height windows by a pixel. A per-client Motif decoration
        # hint avoids that without changing the theme or the other windows.
        from Xlib import X
        win = client.win
        atom = self._atom(MOTIF)
        prop = win.get_full_property(atom, X.AnyPropertyType)
        if prop is not None and (prop.format != 32 or prop.property_type != atom):
            return
        before = tuple(prop.value) if prop is not None else None
        hints = list(before or ())
        hints.extend([0] * (5 - len(hints)))
        hints[0] |= 2  # MWM_HINTS_DECORATIONS
        hints[2] = 0
        if before == tuple(hints):
            return  # Already frameless, including most Qt/Electron clients.
        saved.decorations = before, tuple(hints)
        win.change_property(atom, atom, 32, hints)
        self._wait(lambda: not any(self._prop(win, "_NET_FRAME_EXTENTS")))

    def _restore_frame(self, win, saved):
        if not saved.decorations:
            return
        before, applied = saved.decorations
        if tuple(self._prop(win, MOTIF)) != applied:
            return  # The native client has since supplied its own new hints.
        atom = self._atom(MOTIF)
        if before is None:
            win.delete_property(atom)
        else:
            win.change_property(atom, atom, 32, before)

    def _normal(self, client):
        """Expose the normal geometry *before* removing Openbox decorations."""
        # Some fixed-size login windows carry a maximized hint on startup.
        # Openbox refuses to reapply that hint after it has been removed.
        if client.fixed:
            return
        win = client.win
        if self._atom(FULLSCREEN) in client.states:
            self._state(win, False, FULLSCREEN)
        if any(self._atom(name) in client.states for name in MAXIMIZED):
            self._state(win, False, *MAXIMIZED)
        if any(self._atom(name) in client.states for name in (*MAXIMIZED, FULLSCREEN)):
            busy = {self._atom(name) for name in (*MAXIMIZED, FULLSCREEN)}
            self._wait(lambda: busy.isdisjoint(self._prop(win, "_NET_WM_STATE")))

    def _prepare(self, client):
        from Xlib import X
        self._normal(client)
        if client.key not in self._saved:
            client.win.change_attributes(event_mask=X.StructureNotifyMask)
            self._saved[client.key] = _Original(self._geometry(client.win), client.states)
        return self._saved[client.key]

    def _keep_behind(self, target, original, current, live, area, expected):
        """Leave an already mapped second main window usable by AT-SPI.

        Electron may stop updating virtual rows when iconified. Never map or
        focus a background client to work around that. Work only within the
        physical foreground window, independent of any local browser overlay.
        """
        from Xlib import X
        if current["active"] != target or live[target].key != original[target].key:
            return current
        front = live[target]
        for name, back in live.items():
            if (name == target or name in current["hidden"] or name not in original
                    or original[name].key != back.key
                    or back.win.get_attributes().map_state != X.IsViewable):
                continue
            # Restrict positioning to the on-screen part of the requested
            # native client. The left edge can be negative in avatar mode.
            x, y, width, height = area
            left = max(x, expected[0])
            width -= left - x
            bounds = (left, y, width, height)
            fits = (not front.fixed and not back.fixed and width >= back.min_width
                    and height >= back.min_height and self._atom(HIDDEN) not in original[name].states
                    and self._atom("_NET_WM_STATE_ABOVE") not in back.states)
            # No reason to resize a client just to change its parking margin.
            # Only trust coverage at the final foreground geometry: Openbox
            # may still be handling a request that will make it narrower.
            if (fits and name in current["covered"] and current["frames"][target] == expected
                    and not any(self._atom(state) in back.states for state in (*MAXIMIZED, FULLSCREEN))):
                # Even the first enter can find two already-overlapping
                # windows. Save the covered client's original layout too.
                self._prepare(back)
                return current
            if fits:
                self._wait(lambda: self._contains(self._geometry(front.win), bounds))
                fits = self._contains(self._geometry(front.win), bounds)
            if self._first(self._root, "_NET_ACTIVE_WINDOW") != front.win.id:
                return self._scan()[0]
            saved = self._prepare(back)
            if fits:
                # Keep a small margin at rounded corners where possible.
                dx, dy = min(12, (width - back.min_width) // 2), min(12, (height - back.min_height) // 2)
                rect = (left + dx, y + dy, width - 2 * dx, height - 2 * dy)
                self._remove_frame(back, saved)
                self._fit_size(back, saved)
                if self._first(self._root, "_NET_ACTIVE_WINDOW") != front.win.id:
                    return self._scan()[0]
                if name not in current["covered"]:
                    self._send(back.win, "_NET_RESTACK_WINDOW", 2, front.win.id, X.Below)
                if self._geometry(back.win) != rect:
                    self._move(back.win, rect)
                    self._wait(lambda: self._geometry(back.win) == rect)
                self._conn.sync()
                checked, windows, _, _, _ = self._scan()
                if (checked["active"] != target or windows[target].key != front.key or
                        name not in windows or windows[name].key != back.key or
                        name in checked["hidden"] or name in checked["covered"]):
                    return checked
            # A fixed-size front, a WM constraint or a failed restack can
            # expose part of the second client. Fall back to normal hiding.
            if self._first(self._root, "_NET_ACTIVE_WINDOW") == front.win.id:
                self._send(back.win, "WM_CHANGE_STATE", 3)
                self._wait(lambda: self._atom(HIDDEN) in self._prop(back.win, "_NET_WM_STATE"))
            return self._scan()[0]
        return current

    def apply(self, app, *, focus=True, left_inset=0, native_width=0, keep_mapped=False):
        if app not in APPS:
            raise RuntimeError("Invalid aggregate app")
        with self._session():
            from Xlib import X
            result, windows, area, _, _ = self._scan()
            if not windows:
                return result
            if not focus and (result["active_id"] or keep_mapped) and result["active"] == "other":
                # Do not deiconify a main window over an attachment or call.
                return result
            target = app if focus or result["active"] not in APPS else result["active"]
            if target not in windows:
                return result
            if self._old_focus is None:
                self._old_focus = result["active_id"]
            # Present the requested client before hiding the old one. Position
            # minimized windows before making them visible, so a switch doesn't
            # briefly show the desktop or the client's original floating size.
            for name in sorted(windows, key=lambda name: name != target):
                client = windows[name]
                win = client.win
                hide = name != target
                if hide and (keep_mapped or not focus and result["active"] == "other"):
                    continue  # Delay parking until the new foreground is confirmed.
                self._prepare(client)
                hidden = self._atom(HIDDEN) in client.states
                if hide:
                    if not hidden:
                        self._send(win, "WM_CHANGE_STATE", 3)
                    continue
                x, y, w, h = area
                # The browser rail covers the native navigation area. Move
                # the window, not the video canvas: mouse, IME, menus and
                # file drags keep the exact X11 coordinates of the chat.
                covered = 0 if client.fixed else min(max(0, int(native_width)), w - 1)
                inset = max(0, min(int(left_inset), w + covered - client.min_width))
                x, w = x + inset - covered, w - inset + covered
                if client.fixed:
                    # Native QR/login windows cannot be stretched.
                    fw, fh = client.fixed
                    x, y, w, h = x + max(0, (w - fw) // 2), y + max(0, (h - fh) // 2), fw, fh
                    # QQ sometimes locks the size even after login. A verified
                    # session list distinguishes that case from the QR window.
                    trim = titlebar_height(target, native_width) if target == "qq" else 0
                    if trim:
                        y = area[1] - trim
                else:
                    trim = titlebar_height(target, covered)
                    y, h = y - trim, h + trim
                    self._remove_frame(client, self._saved[client.key])
                    self._fit_size(client, self._saved[client.key], area[2:], (w, h))
                # Preparing an initially maximized/decorated window can
                # change its geometry, so compare after saving and unframing.
                rect = (x, y, max(1, w), max(1, h))
                reposition = self._geometry(win) != rect
                if reposition:
                    self._move(win, rect)
                if focus:
                    # Check before hiding the former client: the WM can
                    # transfer focus to another window on iconification.
                    active = self._first(self._root, "_NET_ACTIVE_WINDOW")
                    if active and active not in (win.id, result["active_id"]):
                        return self._scan()[0]  # A dialog or user got there first.
                if hidden:
                    self._send(win, "WM_CHANGE_STATE", 1)
                if focus and (hidden or active != win.id):
                    self._activate(win)
            self._conn.sync()
            if (x < area[0] or y < area[1]) and (reposition or target in result["hidden"]):
                # Openbox sometimes clamps the origin when a larger size and
                # negative origin arrive together. Wait for the size first,
                # then issue a position-only request on the managed client.
                win = windows[target].win
                self._wait(lambda: self._geometry(win)[2:] == (w, h))
                if self._geometry(win)[:2] != (x, y):
                    win.configure(x=x, y=y)
                    self._wait(lambda: self._geometry(win)[:2] == (x, y))
            current, live, _, _, _ = self._scan()
            # A client can finish its map after the first activation request.
            # Retry only a confirmed, still-live target on an unfocused desktop.
            # Never override an intervening dialog or a different active window.
            if (focus and not current["active_id"] and target in live
                    and live[target].key == windows[target].key):
                win = live[target].win
                if win.get_attributes().map_state != X.IsViewable:
                    win.map()
                self._activate(win)
                current, live, _, _, _ = self._scan()
            if keep_mapped:
                return self._keep_behind(target, windows, current, live, area, rect)
            return current

    def _restore_client(self, client):
        saved = self._saved.get(client.key)
        if saved is None:
            return
        states = saved.states
        win = client.win
        self._normal(client)
        # Restoring hints can move a window even if its rectangle matches now.
        reposition = bool(saved.decorations or saved.size_hint) or self._geometry(win) != saved.rect
        self._fit_size(client, saved)
        self._restore_frame(win, saved)
        if reposition:
            self._move(win, saved.rect)
        maximized = [name for name in MAXIMIZED if self._atom(name) in states]
        if maximized and not client.fixed:
            self._state(win, True, *maximized)
        if self._atom(FULLSCREEN) in states and not client.fixed:
            self._state(win, True, FULLSCREEN)
        hidden = self._atom(HIDDEN) in states
        if hidden != (self._atom(HIDDEN) in client.states):
            self._send(win, "WM_CHANGE_STATE", 3 if hidden else 1)

    def restore(self):
        with self._session():
            from Xlib import X, error
            before, _, _, managed, ids = self._scan()
            mains = {client.win.id for client in managed.values()}
            # A file chooser, media viewer or call opened during aggregation
            # takes precedence over the focus saved on entry.
            focus = before["active_id"]
            if not focus or focus in mains:
                focus = self._old_focus
            for client in managed.values():
                self._restore_client(client)
                client.win.change_attributes(event_mask=0)
            if focus and focus in ids:
                # Restoring a main window can change focus. Only correct that
                # change if no other native window has taken over meanwhile.
                active = self._first(self._root, "_NET_ACTIVE_WINDOW")
                if active != focus and (not active or active in mains):
                    win = self._conn.create_resource_object("window", focus)
                    try:
                        eligible = focus in mains or win.get_attributes().map_state == X.IsViewable
                        if eligible and self._first(self._root, "_NET_ACTIVE_WINDOW") == active:
                            self._activate(win)
                    except error.BadWindow:
                        pass  # The dialog closed while the layout was restored.
            self._conn.sync()
            self._saved.clear()
            self._old_focus = None
            return self._scan()[0]
