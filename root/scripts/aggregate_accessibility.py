"""Read the native conversation *navigation* lists over the desktop's AT-SPI bus.

The caller supplies a PID from a verified X11 main window, never a window title
or a D-Bus name from the browser. No message history, input text, screenshots
or on-disk cache are involved. Only activate() can send input. A guarded turn()
can request a scroll within a verified conversation list, without activating it.
"""

from collections import deque
from contextlib import ExitStack
import os
import re
import threading
import time
from xml.etree import ElementTree

from aggregate_labels import muted_label
from aggregate_windows import COUNT, MAIN_TITLES, OpenedPage


_ROOT = "/org/a11y/atspi/accessible/root"
_NULL = "/org/a11y/atspi/null"
_ACCESSIBLE = "org.a11y.atspi.Accessible"
_COMPONENT = "org.a11y.atspi.Component"
_ACTION = "org.a11y.atspi.Action"
_SELECTION = "org.a11y.atspi.Selection"
_TABLE = "org.a11y.atspi.Table"
_VALUE = "org.a11y.atspi.Value"
_DBUS = "org.freedesktop.DBus"
_PROPERTIES = _DBUS + ".Properties"
_LIST_ROLES = {"list", "list box", "tree", "tree table", "table"}
_ITEM_ROLES = {"list item", "table row", "tree item", "option"}
_GROUPS = {"section", "panel", "grouping", "filler", "group", "redundant object"}
_BRANCHES = _GROUPS | {
    "window", "frame", "application", "scroll pane", "viewport", "layered pane",
    "split pane", "splitter", "document web", "document frame", "document",
    "landmark", "page tab", "page tab list", "page", "root pane", "unknown",
}
_LIST_NAMES = {
    "会话", "会话列表", "聊天", "聊天列表", "聊天会话", "聊天会话列表", "最近会话",
    "最近会话列表", "最近聊天", "最近联系人", "最近联系人列表", "消息会话列表",
    "chats", "chatlist", "sessions", "sessionlist", "conversations", "conversationlist",
    "recentchats", "recentcontacts", "recentconversations", "recents",
}
_QQ_LIST = re.compile(r"(?:^|\s)(?:recent[-_]?(?:contact|chat|session|conversation)(?:s|s?[-_]?list)|"
                      r"recent[-_]?list|(?:chat|conversation|session)[-_]?list)(?:$|\s|--)")
_QQ_ITEM = re.compile(r"(?:^|\s)(?:recent(?:[-_]?(?:contact|chat|session|conversation))?|(?:chat|contact|"
                      r"conversation|session)(?:[-_]?list)?)[-_]?item(?:\s|$|--)")
_QQ_BADGE = re.compile(r"(?:^|[\s_-])(?:badge|unread(?:count|num|dot)?|red[-_]?dot|msg[-_]?(?:count|num))(?:$|[\s_-])")
_QQ_DOT = re.compile(r"(?:^|[\s_-])(?:red[-_]?dot|(?:unread|badge)[_-]*dot|has[-_]?unread|is[-_]?unread)(?:$|[\s_-])")
_QQ_RECENT = re.compile(r"(?:^|\s)recent[-_]?(?:contact|chat|session|conversation)"
                        r"(?:(?:[-_]?list)?[-_]*item)?(?:\s|$|--)")
_QQ_WRAPPERS = _GROUPS | {"landmark", "navigation", "scroll pane", "viewport"}
_QQ_ROWS = _GROUPS | {"push button", "button", "link"}
_QQ_HEADER = re.compile(r"(?:^|[\s_-])(?:head|header|title|titlebar)(?:$|[\s_-])")
_QQ_TEXT = {"label", "static", "static text"}
_QQ_PANE = _GROUPS | {"root pane", "split pane", "layered pane", "document web", "document frame",
                     "document", "landmark", "page", "heading", "header", "title bar"}
_MAX_ROWS = 8192
_PAGE = 96
_HEAD = 12
_TURN_ROWS = 48
# AT-SPI StateType flags, stored in the first 32-bit word of GetState.
_DEFUNCT, _SELECTED, _SHOWING, _MANAGES_DESCENDANTS = 1 << 6, 1 << 23, 1 << 25, 1 << 31


def _identifier(attrs):
    return " ".join(attrs.get(k, "") for k in ("id", "class", "html-id")).lower()


def _badge_number(value):
    if re.fullmatch(r"\d{1,6}\+?", value):
        return int(value.rstrip("+"))
    return None


_QQ_DOT_LABELS = {"未读", "未读消息", "有新消息", "新消息", "•", "●", "unread"}
_QQ_BADGE_ROLES = {"button", "push button", "status bar", "subscript", "superscript"}
_QQ_HIDDEN = re.compile(r"(?:^|[\s_-])(?:hidden|inactive|is-read)(?:$|[\s_-])")


def _qq_indicator(row, attrs, marker, value=""):
    """Read explicit QQNT status only. An empty badge wrapper alone is not unread."""
    for field in ("data-unread-count", "unread-count", "data-unread-num", "data-unread"):
        if field in attrs:
            raw = str(attrs[field]).strip().lower()
            count = _badge_number(raw)
            if count is not None or raw == "false":
                row.setdefault("unread", count or 0)
                return
            if raw == "true":
                row["unread_dot"] = True
    if _QQ_DOT.search(marker) or value in _QQ_DOT_LABELS:
        row["unread_dot"] = True


def _ordinal(attrs, field):
    # Chromium may compute these for the *mounted* children even if the app
    # never specified an ARIA size. They describe the exposed set only.
    value = str(attrs.get("aria-" + field, attrs.get(field, "")))
    if value.isdecimal() and len(value) < 10 and int(value) > 0:
        return int(value)
    return None


def _point(rect, bounds):
    """A point inside both the row and its viewport, away from edge buttons."""
    if not rect or not bounds:
        return None
    x, y, w, h = rect
    bx, by, bw, bh = bounds
    left, top = max(x, bx), max(y, by)
    right, bottom = min(x + w, bx + bw), min(y + h, by + bh)
    if right - left < 24 or bottom - top < 10:
        return None
    return (left + right) // 2, (top + bottom) // 2


def _current(attrs):
    return (attrs.get("selected") == "true" or attrs.get("current") == "true"
            or any(token in {"selected", "is-selected", "is-active"} or token.endswith("--selected")
                   for token in attrs.get("class", "").lower().split()))


class _Tree:
    """One bounded operation on one application's unique bus connection."""

    def __init__(self, bus, gio, glib, deadline):
        self.bus, self.gio, self.glib = bus, gio, glib
        self.deadline = deadline
        self.name = None
        self.partial = False
        self._interfaces = {}
        self.call_limit_ms = 250
        self.read_decorations = False
        self._prefetched = {}
        self._pin_group = set()

    def call(self, path, iface, method, signature=None, args=(), *, name=None):
        ms = int(1000 * (self.deadline - time.monotonic()))
        if ms < 1:
            raise TimeoutError()
        if self._prefetched and not name:
            key = path, iface, method, args
            if key in self._prefetched:
                return self._prefetched.pop(key)
        params = self.glib.Variant(signature, args) if signature else None
        try:
            reply = self.bus.call_sync(name or self.name, path, iface, method, params,
                                       None, self.gio.DBusCallFlags.NONE, min(ms, self.call_limit_ms), None)
            values = reply.unpack()
            if iface == _PROPERTIES and method == "Set":
                return values == ()  # Properties.Set has an empty success reply.
            return values[0]
        except self.glib.Error as error:
            if (error.matches(self.gio.io_error_quark(), self.gio.IOErrorEnum.TIMED_OUT)
                    or time.monotonic() >= self.deadline):
                raise TimeoutError() from None
            # Missing interfaces and objects disappearing mid-scan are normal.
            return None

    def prefetch_rows(self, items, *, labels_only=False):
        """Pipeline read-only queries within one flat page or a Qt remount.

        No main-loop or thread pool is shared with the desktop. Each reply
        is consumed at most once. Stability checks always bypass this batch.
        """
        if not self.bus or not 2 <= len(items) <= (96 if labels_only else 24) or not all(items) or len(set(items)) != len(items):
            return
        context = self.glib.MainContext.new()
        replies = {}
        pending = set()

        def receive(bus, result, key):
            try:
                replies[key] = bus.call_finish(result).unpack()[0]
            except Exception:
                # An unsupported attribute keeps the normal synchronous path.
                pass
            finally:
                pending.discard(key)

        def batch(paths, fields):
            requests = [(p, *field) for p in paths for field in fields]
            for i in range(0, len(requests), 24):
                ms = min(self.call_limit_ms, int(1000 * (self.deadline - time.monotonic())))
                if ms < 1:
                    raise TimeoutError()
                for path, iface, method, sig, args in requests[i:i + 24]:
                    key = path, iface, method, args
                    params = self.glib.Variant(sig, args) if sig else None
                    self.bus.call(self.name, path, iface, method, params, None,
                                  self.gio.DBusCallFlags.NONE, ms, None, receive, key)
                    pending.add(key)
                while pending:
                    context.iteration(True)

        role = (_ACCESSIBLE, "GetRoleName", None, ())
        label = (_PROPERTIES, "Get", "(ss)", (_ACCESSIBLE, "Name"))
        context.push_thread_default()
        try:
            if labels_only:
                batch(items, [role, label])
                self._prefetched = replies
                return
            batch(items, [role])
            if any(str(replies.get((p, _ACCESSIBLE, "GetRoleName", ()))).lower()
                   not in _ITEM_ROLES for p in items):
                return
            batch(items, [label, (_ACCESSIBLE, "GetState", None, ()),
                          (_ACCESSIBLE, "GetAttributes", None, ()),
                          (_COMPONENT, "GetExtents", "(u)", (0,)),
                          (_ACCESSIBLE, "GetChildren", None, ())])
            children = [self.local(ref) for p in items
                        for ref in replies.get((p, _ACCESSIBLE, "GetChildren", ()), ())[:32]]
            if (0 < len(children) <= 96 and all(children) and len(set(children)) == len(children)
                    and not set(children).intersection(items)):
                batch(children, [role])
                texts = [p for p in children if str(replies.get((p, _ACCESSIBLE, "GetRoleName", ()))).lower()
                         in {"label", "static", "static text", "heading"}]
                batch(texts, [label])
            self._prefetched = replies
        except (AttributeError, TypeError, self.glib.Error):
            # Older Gio versions can still read the list synchronously.
            self._prefetched.clear()
        finally:
            context.pop_thread_default()

    def pid(self, name):
        return self.call("/org/freedesktop/DBus", _DBUS, "GetConnectionUnixProcessID",
                         "(s)", (name,), name=_DBUS)

    def _owners(self, pid):
        refs = self.call(_ROOT, _ACCESSIBLE, "GetChildren", name="org.a11y.atspi.Registry")
        names = [ref[0] for ref in refs] if refs else self.call(
            "/org/freedesktop/DBus", _DBUS, "ListNames", name=_DBUS)
        for name in dict.fromkeys((names or [])[:128]):
            if name.startswith(":") and self.pid(name) == pid:
                yield name

    def attach(self, pid):
        self.name = next(self._owners(pid), None)
        return self.name is not None

    def find_list(self, app, pid, *, owner=None):
        # The GTK host and Chromium can both register accessibility roots
        # for the same PID. A host-only root must not mask the renderer.
        for name in self._owners(pid):
            if owner is not None and name != owner:
                continue
            self.name = name
            self.partial = False
            self._interfaces.clear()
            self._pin_group.clear()
            listing, frame = self.locate(app)
            if listing:
                return listing, frame
        return None, None

    def prop(self, path, field):
        iface = _TABLE if field in {"NRows", "NColumns"} else _ACCESSIBLE
        return self.call(path, _DBUS + ".Properties", "Get", "(ss)", (iface, field))

    def label(self, path):
        return (self.prop(path, "Name") or "")[:2048].strip()

    def role(self, path):
        return (self.call(path, _ACCESSIBLE, "GetRoleName") or "").lower()

    def attrs(self, path):
        return self.call(path, _ACCESSIBLE, "GetAttributes") or {}

    def supports(self, path, interface):
        if path not in self._interfaces:
            self._interfaces[path] = self.call(path, _ACCESSIBLE, "GetInterfaces") or ()
        return interface in self._interfaces[path]

    def interface(self, path, name):
        xml = self.call(path, _DBUS + ".Introspectable", "Introspect")
        if xml and len(xml) <= 262144:
            return ElementTree.fromstring(xml).find(f"./interface[@name='{name}']")
        return None

    def value(self, path, key):
        return self.call(path, _PROPERTIES, "Get", "(ss)", (_VALUE, key))

    def row_scrollbar(self, listing, items, box, window):
        """Identify a dedicated external vertical scrollbar for a Qt row model.

        A generic QAbstractScrollArea can have a pixel range, and a nearby
        scrollbar can belong to the conversation body. Never search the frame
        for candidates. Require a two-child navigation container, strict
        adjacency and one complete mounted set of uniformly sized rows.
        """
        if not box or not window or len(items) < 2 or self.role(listing) != "list":
            return None
        parent = self.local(self.prop(listing, "Parent"))
        if not parent or self.role(parent) not in _GROUPS or self.prop(parent, "ChildCount") != 2:
            return None
        siblings = self.children(parent, 2, check_count=True)
        if self.partial or len(siblings) != 2 or siblings.count(listing) != 1:
            return None
        bar = next(node for node in siblings if node != listing)
        if (self.role(bar) != "scroll bar" or self.local(self.prop(bar, "Parent")) != parent
                or not self.supports(bar, _VALUE)):
            return None
        # Qt 5 can omit both orientation bits. Reject horizontal explicitly
        # and require an independently verifiable, tall and narrow geometry.
        flags = self.state(bar)
        bar_box, parent_box = self.rect(bar), self.rect(parent)
        if flags & (_DEFUNCT | (1 << 14)) or not bar_box or not parent_box:
            return None
        x, y, w, h = box
        bx, by, bw, bh = bar_box
        if (not 5 <= bw <= 30 or bh < bw * 6 or abs(bx - x - w) > 2
                or abs(by - y) > 2 or abs(bh - h) > 2
                or any(abs(a - b) > 2 for a, b in zip(parent_box, (x, y, w + bw, h)))
                or bx + bw > window[0] + window[2] - 100):
            return None
        height = None
        for i, item in enumerate(items):
            rect = self.rect(item)
            if not rect or self.local(self.prop(item, "Parent")) != listing:
                return None
            left, top, width, size = rect
            height = height or size
            if (size != height or size < 16 or abs(left - x) > 2 or abs(width - w) > 4
                    or abs(top - y - i * height) > 2):
                return None
        if abs(h - len(items) * height) > 4:
            return None
        interface = self.interface(bar, _VALUE)
        if interface is None or interface.find(
                "./property[@name='CurrentValue'][@type='d'][@access='readwrite']") is None:
            return None
        low, high, increment, current = (
            self.value(bar, field) for field in
            ("MinimumValue", "MaximumValue", "MinimumIncrement", "CurrentValue"))
        if (not all(isinstance(n, float) and n.is_integer() for n in (low, high, increment, current))
                or low != 0 or increment != 1 or not low <= current <= high
                or not 0 < high <= _MAX_ROWS - len(items)):
            return None
        return bar, current, high

    def selected_child(self, listing):
        if self.supports(listing, _SELECTION):
            return self.local(self.call(listing, _SELECTION, "GetSelectedChild", "(i)", (0,)))
        return None

    def state(self, path):
        return (self.call(path, _ACCESSIBLE, "GetState") or [0])[0]

    def rect(self, path):
        value = self.call(path, _COMPONENT, "GetExtents", "(u)", (0,))
        # GTK uses INT_MIN for the position of an off-screen element.
        if value and max(map(abs, value)) < 131072 and min(value[2:]) > 0:
            return tuple(value)
        return None

    def navigation_width(self, listing, frame, box, window):
        """Include a proven navigation gutter, never pad into the chat pane."""
        if not box or not window:
            return None
        x, y, w, h = box
        child = listing
        for _ in range(4):
            parent = self.local(self.prop(child, "Parent"))
            if not parent or parent == frame or parent == _ROOT:
                break
            bounds = self.rect(parent)
            if bounds:
                px, py, pw, ph = bounds
                gap = px + pw - x - w
                if (abs(px - x) <= 2 and 4 <= gap <= 30 and abs(py - y) <= 3
                        and abs(ph - h) <= 4 and px + pw <= window[0] + window[2] - 160):
                    role = self.role(parent)
                    attrs = self.attrs(parent)
                    if (role in {"viewport", "scroll pane", "landmark", "navigation"}
                            or (attrs.get("tag") or attrs.get("html-tag")) == "nav"):
                        return px + pw - window[0]
                    children = self.children(parent)
                    if len(children) == 2 and child in children:
                        other = next((p for p in children if p != child), None)
                        if other and self.role(other) == "scroll bar":
                            bar = self.rect(other)
                            if bar and all(abs(a - b) <= 2 for a, b in zip(bar, (x + w, y, gap, h))):
                                return px + pw - window[0]
            child = parent
        return None

    def viewport(self, listing, frame):
        # A scrolled GtkListBox can report its full virtual height. Clip it to
        # the actual scroll pane before deciding whether a row can be clicked.
        box = self.rect(listing)
        path = listing
        for _ in range(6):
            path = self.local(self.prop(path, "Parent"))
            if not box or not path or path == _ROOT:
                break
            if path == frame or self.role(path) in {"viewport", "scroll pane"}:
                bounds = self.rect(path)
                if bounds:
                    x, y, w, h = box
                    bx, by, bw, bh = bounds
                    left, top = max(bx, x), max(by, y)
                    box = left, top, min(x + w, bx + bw) - left, min(y + h, by + bh) - top
                if path == frame:
                    break
        return box

    def local(self, ref):
        if ref and ref[0] in ("", self.name) and ref[1] not in ("/", _NULL):
            return ref[1]
        return None

    def children(self, path, limit=256, *, check_count=False):
        refs = self.call(path, _ACCESSIBLE, "GetChildren")
        if refs is None or check_count:
            count = self.prop(path, "ChildCount")
            if refs is None and (count is None or count < 0):
                self.partial = True
                return []
            refs = refs or []
            if count is not None and count > len(refs):
                self.partial |= count > limit
                refs.extend(self.call(path, _ACCESSIBLE, "GetChildAtIndex", "(i)", (i,))
                            for i in range(len(refs), min(count, limit)))
        self.partial |= len(refs) > limit
        children = [child for ref in refs[:limit] if (child := self.local(ref))]
        if check_count and len(children) < len(refs):
            self.partial = True
        return children

    def _qq_navigation(self, path, frame, role, name):
        """Prove a QQ session column even if its renderer exports only divs."""
        if not frame or role not in _LIST_ROLES | _QQ_WRAPPERS | {"embedded"}:
            return False
        box, window = self.rect(path), self.rect(frame)
        if box and window:
            x, y, w, h = box
            fx, fy, fw, fh = window
            if (not -5 <= x - fx <= min(195, fw * .32) or w < 70
                    or x + w - fx > min(fw - 100, fw * .68)
                    or y >= fy + fh or y + h <= fy):
                return False
        if role == "embedded":
            # Linux QQ's Chromium scroll view is an AT-SPI EMBEDDED, not a
            # list or a group. Also used for arbitrary web content. Only
            # accept the actual left-hand contact viewport, never walk into
            # a different embedded document to guess from its descendants.
            if not box or not window or h < 65:
                return False
            return "recent-contact-list" in self.attrs(path).get("class", "").lower().split()
        if role in _LIST_ROLES and name in _LIST_NAMES:
            return True
        identifiers = _identifier(self.attrs(path))
        if _QQ_LIST.search(identifiers):
            return True
        if not (box and window):
            return False
        if (role in _LIST_ROLES and name in {"消息", "消息列表", "messages", "messagelist"}
                and x - fx <= min(150, fw * .25) and y - fy < fh * .4
                and x + w - fx < fw * .58 and h >= fh * .45):
            return True
        if h < 65 or name in {"消息记录", "聊天记录", "history", "messagehistory"}:
            return False
        # A renderer may export the viewport as section > section > group.
        # Look for repeated session classes on siblings. Never discover a
        # navigation list by sampling messages, names or input contents.
        refs = self.call(path, _ACCESSIBLE, "GetChildren") or ()
        if not 2 <= len(refs) <= _MAX_ROWS:
            return False
        matched = set()
        for ref in refs[:12]:
            item = self.local(ref)
            if not item or not _QQ_RECENT.search(_identifier(self.attrs(item))):
                continue
            if self.role(item) in _ITEM_ROLES | _QQ_ROWS:
                matched.add(item)
                if len(matched) == 2:
                    return True
        return False

    def is_list(self, app, path, role, frame):
        # WeChat also exposes a sibling list "消息" containing the open chat.
        # Never descend into that list, even when navigation is missing.
        name = ""
        if role in _LIST_ROLES:
            name = re.sub(r"\s+", "", COUNT.sub("", self.label(path).casefold()))
        if app == "qq":
            return self._qq_navigation(path, frame, role, name)
        return role in _LIST_ROLES and name in _LIST_NAMES

    def qq_row(self, path):
        attrs = _identifier(self.attrs(path))
        return bool(_QQ_ITEM.search(attrs) or _QQ_RECENT.search(attrs))

    def locate(self, app):
        # Only traverse structural containers. Never descend into chat logs,
        # arbitrary lists, text, inputs, menus, popups or non-main frames.
        pending = deque([(path, 0, None) for path in self.children(_ROOT)])
        visited = set()
        while pending and len(visited) < 700:
            path, depth, frame = pending.popleft()
            if depth > 30 or path in visited:
                continue
            visited.add(path)
            role = self.role(path)
            if role in {"frame", "window"} and not frame:
                title = COUNT.sub("", self.label(path).strip())
                if not MAIN_TITLES[app].fullmatch(title):
                    continue
                frame = path
            if app == "qq" and frame and role in _QQ_WRAPPERS | _LIST_ROLES:
                box, window = self.rect(path), self.rect(frame)
                if box and window and box[0] - window[0] > min(195, window[2] * .32):
                    continue
            if self.is_list(app, path, role, frame) and not self.state(path) & _DEFUNCT:
                return path, frame
            if role in _BRANCHES or (app == "qq" and role in _QQ_WRAPPERS):
                pending.extend((child, depth + 1, frame) for child in self.children(path))
        return None, None

    def items(self, app, path, roots=None, *, cells=False):
        if roots is None:
            roots = self.children(path, _MAX_ROWS, check_count=True)
        pending = deque((child, 0, False) for child in roots)
        visited = set()
        while pending:
            item, depth, pinned = pending.popleft()
            if item in visited:
                continue
            if len(visited) >= _MAX_ROWS:
                self.partial = True
                break
            visited.add(item)
            role = self.role(item)
            if pinned:
                self._pin_group.add(item)
            if role in _ITEM_ROLES or (cells and role == "table cell" and depth == 0):
                yield item
            elif role in _GROUPS or app == "qq" and role in _QQ_ROWS:
                attrs = self.attrs(item)
                classes = _identifier(attrs)
                if app == "qq" and (_QQ_ITEM.search(classes) or _QQ_RECENT.search(classes)):
                    yield item
                elif depth < 7 and role in _GROUPS:
                    # A pinned section can be a separate accessible group.
                    # Do not infer a pin from row order, hover colour or age.
                    group = bool(re.search(r"(?:^|\s)(?:pinned|stick-top|top)[-_](?:section|group|list)(?:$|\s)", classes))
                    if not group and (not classes.strip() or app == "wechat"):
                        group = bool(re.fullmatch(
                            r"(?:已)?置顶(?:聊天|会话)?|pinned(?: chats?| conversations?)?",
                            self.label(item).strip(), re.I))
                    if app == "qq" or group or pinned:
                        pending.extend((child, depth + 1, pinned or group)
                                       for child in self.children(item, _MAX_ROWS))
                    else:
                        self.partial = True
                else:
                    self.partial = True
            elif role not in {"separator", "scroll bar", "heading"}:
                self.partial = True

    @staticmethod
    def _row_pin(attrs, icon=None):
        """Read state, never infer a pin from the contact's name or an action."""
        if icon is not None:
            icon = (icon or attrs.get("aria-label") or attrs.get("title") or "").strip(" []【】")
            if re.search(r"取消置顶|置顶按钮|(?:^|\s)(?:unpin|button)\b", icon, re.I):
                return None
        for key, value in attrs.items():
            field = key.lower().replace("_", "-").removeprefix("data-").removeprefix("aria-")
            if field in {"pinned", "is-pinned", "ispinned", "is-top", "istop", "pin-to-top",
                         "is-stick-top", "stick-top"}:
                state = str(value).lower()
                if state in {"true", "1", "false", "0"}:
                    return state in {"true", "1"}
        classes = attrs.get("class", "").lower().replace("_", "-").split()
        if any(token in {"unpinned", "is-unpinned"} or token.endswith("--unpinned")
               for token in classes):
            return False
        if any(token in {"pinned", "is-pinned", "ispinned", "is-top", "istop",
                         "pinned-chat", "pinned-session", "pinned-contact", "stick-top"}
               or token.endswith(("--pinned", "-item--top")) for token in classes):
            return True
        if icon is not None:
            # An image in the row can be an accessible status glyph. Buttons
            # and links named "Pin" or "取消置顶" are never passed in here.
            if re.fullmatch(r"(?:已)?置顶(?:聊天|会话|标记|图标)?|(?:聊天|会话)已置顶"
                            r"|pin(?:ned)?(?: chat| conversation| to top| icon)?",
                            icon, re.I):
                return True
            if not icon and any(token in {"pin", "pin-icon", "icon-pin", "icon-pinned",
                                           "pinned-icon", "icon-stick-top"}
                                for token in classes):
                return True
        return None

    @staticmethod
    def _row_mute(attrs, icon=None):
        # Only explicit state fields and status glyphs. A button offering
        # "mute" or a chat preview mentioning the setting is not state.
        for key, value in attrs.items():
            field = key.lower().replace("_", "-").removeprefix("data-").removeprefix("aria-")
            if field in {"muted", "mute", "is-muted", "ismuted", "is-mute", "dnd",
                         "do-not-disturb", "no-disturb", "notifications-muted", "silent"}:
                flag = str(value).lower()
                if flag in {"1", "0", "true", "false"}:
                    return flag in {"1", "true"}
        tokens = attrs.get("class", "").lower().replace("_", "-").split()
        if any(t in {"unmuted", "is-unmuted", "notifications-on"} or t.endswith("--unmuted")
               for t in tokens):
            return False
        if any(t in {"muted", "is-muted", "is-mute", "no-disturb", "do-not-disturb", "dnd",
                     "notifications-off", "icon-mute", "icon-muted", "mute-icon", "icon-not-disturb",
                     "icon-no-disturb", "no-disturb-icon", "icon-dnd", "bell-off", "icon-bell-off"}
               or t.endswith(("--muted", "--mute", "--no-disturb", "--dnd")) for t in tokens):
            return True
        if icon is not None and muted_label(icon or attrs.get("aria-label") or attrs.get("title")):
            return True
        return None

    @staticmethod
    def _row_avatar(attrs):
        return bool(re.search(r"(?:^|[\s_-])(?:avatar|user-head|contact-head)(?:$|[\s_-])",
                              _identifier(attrs)))

    def _row_character(self, path, box):
        """Qt delegates sometimes supply only the first character's left edge."""
        interface = "org.a11y.atspi.Text"
        if not box or not self.supports(path, interface):
            return None
        # GetCharacterExtents has four out parameters. call() returns only
        # the first (screen x). Expose a one-pixel boundary inside this row.
        left = self.call(path, interface, "GetCharacterExtents", "(iu)", (0, 0))
        if isinstance(left, (tuple, list)) and len(left) == 4:
            left = left[0]
        x, y, w, h = box
        if type(left) is int and x <= left < x + w:
            return left, y, 1, h
        return None

    def row(self, app, path):
        flags = self.state(path)
        if flags & _DEFUNCT:
            return None
        label = self.label(path)
        parts = []
        row = {"key": self.name + path, "label": label, "parts": parts,
               "selected": bool(flags & _SELECTED), "rect": self.rect(path)}
        children = self.children(path, 32)
        attrs = self.attrs(path)
        muted = self._row_mute(attrs)
        if muted is not None:
            row["muted"] = muted
        pinned = self._row_pin(attrs)
        if pinned is not None:
            row["pinned"] = pinned
        elif path in self._pin_group:
            row["pinned"] = True
        if _current(attrs):
            row["selected"] = True
        # On Chromium, computed setsize can equal the viewport length.
        # Rectangles can also exist outside a clipped CSS scrolling region.
        row["web"] = bool(attrs.get("tag") or attrs.get("html-tag"))
        row["showing"] = bool(flags & _SHOWING)
        row["set_size"] = _ordinal(attrs, "setsize")
        row["position"] = _ordinal(attrs, "posinset")
        # Electron can separate a row's accessible text into static descendants.
        # Only inspect names inside the positively identified navigation item.
        first = label.splitlines()[0] if label else ""
        pin_icon = None
        # QQ's item__info can put the clock before the name. Remember which
        # text is in the header, separately from the summary and avatar.
        qq_item = app == "qq" and bool(_QQ_ITEM.search(_identifier(attrs)))
        if qq_item:
            row["qq_contact"] = True
        if app == "qq":
            _qq_indicator(row, attrs, _identifier(attrs))
        todo = [(p, 0, False, False, False, False) for p in reversed(children)]
        seen = set()
        while todo and len(seen) < 48 and len(parts) < 20:
            child, depth, avatar, content, info, badge = todo.pop()
            if child in seen or depth > 6:
                continue
            seen.add(child)
            role = self.role(child)
            meta = None
            if role in {"image", "icon"}:
                if content and app != "qq":
                    continue
                meta = self.attrs(child)
                if content and not _QQ_BADGE.search(_identifier(meta)):
                    continue
                name = self.label(child)
                if app == "qq" and (badge or _QQ_BADGE.search(_identifier(meta))):
                    if meta.get("aria-hidden") == "true" or _QQ_HIDDEN.search(_identifier(meta)):
                        continue
                    _qq_indicator(row, meta, _identifier(meta), name)
                    count = _badge_number(name)
                    if count is not None:
                        row["unread"] = count
                    continue
                if avatar or self._row_avatar(meta) or re.search(r"头像|\bavatar\b", name, re.I):
                    if self.read_decorations:
                        image = self.rect(child)
                        if image and 24 <= min(image[2:]) and abs(image[2] - image[3]) <= 3:
                            row["avatar_rect"] = image
                elif self._row_mute(meta, name) is not None and (not name or name != first):
                    row.setdefault("muted", self._row_mute(meta, name))
                elif "pinned" not in row:
                    pin = self._row_pin(meta, name)
                    if pin is not None:
                        pin_icon = pin, name
                continue
            if role in _GROUPS | {"paragraph", "table cell", "link"} or (
                    app == "qq" and role in _QQ_BADGE_ROLES):
                meta = self.attrs(child)
                marker = _identifier(meta)
                info |= qq_item and "item__info" in marker.split()
                content |= bool(re.search(
                    r"(?:^|[\s_-])(?:preview|summary|last-msg|last-message|snippet)(?:$|[\s_-])", marker))
                # QQNT often puts the class on a wrapper and only the
                # number on its static text child. Keep scope within that subtree.
                # A summary line can contain both preview text and a separate
                # badge. Only the explicitly marked child starts a badge scope.
                badge = app == "qq" and ((badge and not content) or bool(_QQ_BADGE.search(marker)))
                if badge:
                    if meta.get("aria-hidden") == "true" or _QQ_HIDDEN.search(marker):
                        continue
                    content = False
                    _qq_indicator(row, meta, marker)
                    # QQNT exposes the muted count as <sub class="q-badge-sub
                    # q-badge-num q-badge__grey">, with a nested static number.
                    if "q-badge__grey" in marker.split():
                        row.setdefault("muted", True)
                elif app == "qq" and role in _QQ_BADGE_ROLES:
                    continue
                if role == "link" and not badge and not self._row_avatar(meta):
                    content = True
                if not content and self._row_avatar(meta):
                    avatar = True
                    if self.read_decorations and "avatar_rect" not in row:
                        image = self.rect(child)
                        if image and 24 <= min(image[2:]) and abs(image[2] - image[3]) <= 3:
                            row["avatar_rect"] = image
                if not avatar and not content:
                    quiet = self._row_mute(meta)
                    if quiet is not None:
                        row.setdefault("muted", quiet)
                descendants = self.children(child, 32)
                if descendants:
                    todo.extend((p, depth + 1, avatar, content, info, badge) for p in reversed(descendants))
                    continue
            elif role not in {"label", "static", "static text", "heading"}:
                continue
            value = self.label(child)
            if app == "qq" and value in _QQ_DOT_LABELS:
                attrs = self.attrs(child) if meta is None else meta
                if badge or _QQ_BADGE.search(_identifier(attrs)):
                    if attrs.get("aria-hidden") != "true" and not _QQ_HIDDEN.search(_identifier(attrs)):
                        row["unread_dot"] = True
                    continue
            if not value:
                continue
            count = _badge_number(value)
            if count is not None:
                if not badge:
                    marker = _identifier(self.attrs(child) if meta is None else meta)
                    badge = (not content and _QQ_BADGE.search(marker) if app == "qq"
                             else re.search(r"badge|unread", marker))
                if badge:
                    row["unread"] = count
                    if app == "qq" and value.endswith("+"):
                        row["unread_plus"] = True
                    continue
            if avatar:
                continue
            if info and not content:
                row.setdefault("qq_header", []).append(value)
            if muted_label(value) and content:
                row["preview"] = value
            if self._row_pin({}, value):
                # Text can also literally be "置顶". A semantic preview
                # must remain a preview even when its value looks like a pin.
                meta = self.attrs(child) if meta is None else meta
                if content or re.search(r"preview|summary|last[-_](?:msg|message)|snippet", _identifier(meta)):
                    row["preview"] = value
                elif self._row_pin(meta) is True or re.search(
                        r"(?:^|[\s_-])(?:pin-icon|icon-pin|pin-status)(?:$|[\s_-])", _identifier(meta)):
                    row.setdefault("pinned", True)
                    continue
            exact = bool(first and value == first)
            leading = not parts and (not first or first.startswith(value + " "))
            if leading and not exact and re.fullmatch(
                    r"\d{1,2}:\d{2}|(?:昨天|今天|前天)|消息免打扰|\d+\+|(?:已)?置顶(?:聊天|会话)?", value):
                leading = False
            # QQ may export a clock before the name. Use the real header
            # label to bound the avatar when the image node itself is absent.
            header_name = (info and not re.fullmatch(
                r"\d{1,2}:\d{2}|昨天|今天|前天|星期[一二三四五六日]|\d{1,2}[-/]\d{1,2}", value))
            if not content and (exact or leading or header_name):
                # A generated avatar can be an AT-SPI label (one initial).
                # Do not prepend its glyph to the conversation preview.
                if exact and len(parts) == 1 and len(parts[0]) == 1 and parts[0] in value:
                    parts.clear()
                if self.read_decorations and "title_rect" not in row:
                    text = self.rect(child)
                    if text:
                        row["title_rect"] = text
            parts.append(value)
        if pin_icon:
            pin, name = pin_icon
            # An unnamed avatar container can expose the contact's actual
            # nickname as the image's Name. Do not mistake it for a status.
            if not name or (name != first and not first.startswith(name + " ")
                            and (not parts or parts[0] != name)):
                row.setdefault("pinned", pin)
        if (app == "wechat" and self.read_decorations and label and row["showing"]
                and "title_rect" not in row and "avatar_rect" not in row):
            text = self._row_character(path, row["rect"])
            if text:
                row["title_rect"] = text
        return row if label or parts else None

    def belongs(self, item, parent, depth=10):
        for _ in range(depth):
            item = self.local(self.prop(item, "Parent"))
            if not item:
                return False
            if item == parent:
                return True
        return False

    def selected(self, listing, item):
        if self.state(item) & _SELECTED:
            return True
        attrs = self.attrs(item)
        if _current(attrs):
            return True
        return self.selected_child(listing) == item

    def _wechat_frame(self, listing, frame):
        # Some Qt builds do not expose selected state but export the embedded
        # chat as a second AT-SPI frame. Only accept one that exactly occupies
        # the main window's right pane. An independent chat is not evidence.
        if not frame or self.partial or self.state(listing) & _MANAGES_DESCENDANTS:
            return None
        outer, nav = self.rect(frame), self.rect(listing)
        if not outer or not nav:
            return None
        x, y, w, h = outer
        edge = nav[0] + nav[2]
        if not x + 60 <= edge <= x + w - 160:
            return None
        matches = []
        for child in self.children(_ROOT):
            if child == frame or self.role(child) != "frame":
                continue
            bounds = self.rect(child)
            flags = self.state(child)
            if not bounds or not flags & _SHOWING or flags & _DEFUNCT:
                continue
            left, top, width, height = bounds
            if (abs(left - edge) <= 12 and abs(left + width - x - w) <= 12
                    and abs(top - y) <= 60 and abs(top + height - y - h) <= 12):
                matches.append(child)
        if len(matches) > 1:
            # Qt can leave an inactive web frame mapped behind the conversation.
            matches = [p for p in matches if self.state(p) & ((1 << 1) | (1 << 12))]
        if len(matches) == 1 and not self.partial:
            return matches[0]
        return None

    def wechat_pane(self, listing, frame):
        child = self._wechat_frame(listing, frame)
        return (self.label(child) or None) if child else None

    def qq_page_visible(self, listing, frame, edge, title):
        """A partial or slow probe cannot establish that a header was absent."""
        deadline, partial = self.deadline, self.partial
        limit = time.monotonic() + .12
        self.deadline = min(deadline, limit) if deadline else limit
        self.partial = False
        try:
            return self._qq_heading(listing, frame, edge, title)
        except TimeoutError:
            return None
        finally:
            self.deadline, self.partial = deadline, partial

    def _qq_heading(self, listing, frame, edge, title):
        """Look for a visible page heading outside the verified contact column."""
        outer = self.rect(frame)
        if not outer or edge is None or self.state(frame) & _DEFUNCT:
            return None
        x, y, w, h = outer
        if not x + 60 <= edge <= x + w - 160:
            return None
        bottom = y + min(128, h // 3)
        pending = deque([(frame, 0, False)])
        seen = set()
        while pending and len(seen) < 96:
            path, depth, header = pending.popleft()
            if path == listing or path in seen:
                continue
            if depth > 16:
                self.partial = True
                continue
            seen.add(path)
            if path != frame:
                role = self.role(path)
                # Chromium can expose a div header with a static text child.
                # Never enumerate lists, embedded content, dialogs or editors.
                if role not in _QQ_PANE and role not in _QQ_TEXT:
                    continue
                box = self.rect(path)
                if box and (box[0] + box[2] <= edge or box[1] >= bottom or box[1] + box[3] <= y):
                    continue
                attrs = self.attrs(path)
                marker = _identifier(attrs)
                if _QQ_ITEM.search(marker) or _QQ_LIST.search(marker):
                    continue
                tag = attrs.get("tag") or attrs.get("html-tag")
                header = (header or role in {"heading", "header", "title bar"}
                          or tag in {"header", "h1", "h2"} or bool(_QQ_HEADER.search(marker)))
                if (header and box and edge <= box[0] and box[0] + box[2] <= x + w
                        and y <= box[1] and box[1] + box[3] <= bottom):
                    flags = self.state(path)
                    if (flags & _SHOWING and not flags & _DEFUNCT and COUNT.sub("", self.label(path)) == title
                            and self.belongs(path, frame, 16)):
                        return True
                if role in _QQ_TEXT:
                    continue
            pending.extend((child, depth + 1, header) for child in self.children(path, 32))
        return None if pending or self.partial else False

    def drop_editor(self, app, listing, frame):
        """Resolve the editor below the toolbar, including nested web textboxes.

        Hit testing only looks at the lower pane and never enumerates or reads
        the message history, the accessible name or the contents of a draft.
        """
        outer, nav = self.rect(frame), self.rect(listing)
        if not outer or not nav:
            return None
        x, y, w, h = outer
        edge = nav[0] + nav[2]
        if not x + 40 <= edge <= x + w - 160 or h < 270:
            return None
        px, py = (edge + x + w) // 2, y + h - 62
        pane = (self._wechat_frame(listing, frame) if app == "wechat" else None) or frame
        path, visited = pane, set()
        for _ in range(14):
            child = self.local(self.call(path, _COMPONENT, "GetAccessibleAtPoint", "(iiu)", (px, py, 0)))
            if not child or child in visited or child in (listing, frame, pane):
                break
            visited.add(child)
            role = self.role(child)
            if role in ("password text", "dialog", "list", "table", "log", "menu", "push button"):
                break
            flags = self.state(child)
            if flags & _DEFUNCT:
                break
            if flags & _SHOWING and flags & (1 << 7):
                rect = self.rect(child)
                if rect:
                    left, top, width, height = rect
                    if (edge - 8 <= left <= px < left + width <= x + w + 8
                            and y + h * .45 <= top <= py < top + height <= y + h + 8
                            and width >= (x + w - edge) * .35 and height >= 16
                            and self.belongs(child, pane, 14) and self.rect(child) == rect):
                        return rect
            path = child
        return None

    def composer(self, app, listing, frame):
        # Read structure and geometry only. Never read editor contents, click
        # guessed coordinates, traverse chat logs or change the user's draft.
        outer, nav = self.rect(frame), self.rect(listing)
        if not outer or not nav:
            return
        x, y, w, h = outer
        edge = nav[0] + nav[2]
        if not x + 40 <= edge <= x + w - 160:
            return
        pane = self._wechat_frame(listing, frame) if app == "wechat" else None
        pending = deque([(pane or frame, 0)])
        seen, editors = set(), []
        while pending and len(seen) < 96:
            path, depth = pending.popleft()
            if path in seen or path == listing:
                continue
            seen.add(path)
            role = self.role(path)
            if role in {"entry", "text", "paragraph", "editable text", "password text"}:
                if role == "password text":
                    continue
                flags = self.state(path)
                if not flags & (1 << 7) or not flags & _SHOWING or flags & _DEFUNCT:
                    continue
                bounds = self.rect(path)
                if not bounds:
                    continue
                left, top, width, height = bounds
                if (left >= edge - 8 and left + width <= x + w + 8
                        and width >= (x + w - edge) * .35 and height >= 16
                        and top >= y + h * .45 and y + h * .73 <= top + height <= y + h + 8):
                    editors.append((path, bounds))
            elif depth < 12 and (role in _BRANCHES or (app == "qq" and role == "embedded")):
                if path != (pane or frame) and role in {"window", "frame", "dialog"}:
                    continue
                if depth and (box := self.rect(path)):
                    if box[0] + box[2] <= edge or box[1] + box[3] < y + h * .45:
                        continue
                pending.extend((child, depth + 1) for child in self.children(path, 40))
        if pending or self.partial or len(editors) != 1:
            return
        path, bounds = editors[0]
        flags = self.state(path)
        if (flags & _DEFUNCT or not flags & _SHOWING or not flags & (1 << 7)
                or self.rect(path) != bounds or not self.belongs(path, pane or frame, 14)):
            return
        return path, bounds, flags

    def focus_composer(self, app, listing, frame, verify):
        editor = self.composer(app, listing, frame)
        if editor and not editor[2] & (1 << 12) and verify():
            self.call(editor[0], _COMPONENT, "GrabFocus")

    def rebind(self, app, listing, guard):
        # Qt often exports a complete label at the top level. Batch those
        # names first and avoid fetching state/geometry/children for every
        # unrelated row. Identity and both click guards still use live data.
        roots = self.children(listing, _PAGE, check_count=True)
        if self.partial or not roots:
            return None
        self.prefetch_rows(roots, labels_only=True)
        paths = []
        for path in self.items(app, listing, roots):
            if len(paths) >= _PAGE or guard.cancelled():
                return None
            paths.append(path)
        if self.partial or len(set(paths)) != len(paths):
            return None
        labels = [{"key": self.name + path, "label": self.label(path)} for path in paths]
        self._prefetched.clear()
        if all("\n" in row["label"] for row in labels):
            chosen = guard.recover(labels)
            if chosen:
                pos = next(i for i, row in enumerate(labels) if row["key"] == chosen)
                # A compact label may omit decorations or secondary text.
                # Revalidate the complete target and its neighbours.
                for i in range(max(0, pos - 1), min(len(paths), pos + 2)):
                    labels[i] = self.row(app, paths[i])
                    if not labels[i]:
                        return None
                if not self.partial and guard.recover(labels) == chosen:
                    return paths[pos]
        candidates = []
        for path in paths:
            if guard.cancelled():
                return None
            candidate = self.row(app, path)
            if not candidate:
                return None
            candidates.append(candidate)
        if self.partial:
            return None
        chosen = guard.recover(candidates)
        return next((p for p, row in zip(paths, candidates) if row["key"] == chosen), None)

    @staticmethod
    def _pane_titles(title):
        # The embedded group header may append a member count. If both
        # spellings exist as real names the caller must reject the ambiguity.
        return {title, re.sub(r"\s*[(（]\s*\d{1,6}\s*[)）]$", "", title).strip()} - {""}

    def wechat_confirm(self, listing, frame, target):
        title = self.wechat_pane(listing, frame)
        if not title:
            return False
        # Recheck uniqueness against current rows rather than the browser's
        # last snapshot. Never use titles to *address* a row.
        matches = []
        titles = self._pane_titles(title)
        for item in self.items("wechat", listing):
            label = self.label(item)
            if not label:
                return False
            if label.splitlines()[0].strip() in titles:
                matches.append(item)
        return not self.partial and matches == [target]


def _open_action(tree, item, hover):
    # Chromium on Linux can return empty names for every GetActions entry
    # while GetName(0) on the same object correctly returns "click".
    allowed = {"click", "activate", "open", "点击", "打开"}
    if hover:
        allowed.update({"press", "select", "选择"})
    for index, info in enumerate((tree.call(item, _ACTION, "GetActions") or [])[:8]):
        name = (info[0] if info else "") or tree.call(item, _ACTION, "GetName", "(i)", (index,))
        if isinstance(name, str) and name.strip().casefold() in allowed:
            return index
    return None


def _select_drag_row(tree, listing, item, validated, position=None):
    """Only use a semantic selection. A mouse press here can drag the row."""
    index = tree.call(item, _ACCESSIBLE, "GetIndexInParent")
    if (type(index) is int and index >= 0 and tree.supports(listing, _SELECTION)
            and tree.local(tree.call(listing, _ACCESSIBLE, "GetChildAtIndex", "(i)", (index,))) == item
            and validated() and tree.call(listing, _SELECTION, "SelectChild", "(i)", (index,))):
        return True
    # A Qt table cell can have no child index, or one offset by a header.
    # Resolve the model row independently and verify it still owns this cell.
    if tree.supports(listing, _TABLE) and tree.prop(listing, "NColumns") == 1:
        row = position - 1 if type(position) is int and position > 0 else index
        if (type(row) is int and row >= 0
                and tree.local(tree.call(listing, _TABLE, "GetAccessibleAt", "(ii)", (row, 0))) == item
                and validated()):
            return tree.call(listing, _TABLE, "AddRowSelection", "(i)", (row,))
    return False


def _click(pid, point, recheck):
    """Validate X11 ownership, hit-test and pointer state immediately before input."""
    from Xlib import X, display
    from Xlib.ext import xtest

    conn = display.Display()
    root = conn.screen().root
    x, y = point
    trace = getattr(recheck, "trace", lambda *args, **kwargs: None)
    # LockMask and Mod2Mask are Caps Lock and Num Lock on the desktop image.
    blocked = (X.Button1Mask | X.Button2Mask | X.Button3Mask | X.Button4Mask | X.Button5Mask |
               X.ShiftMask | X.ControlMask | X.Mod1Mask | X.Mod3Mask | X.Mod4Mask | X.Mod5Mask)

    def value(win, atom):
        prop = win.get_full_property(conn.intern_atom(atom), X.AnyPropertyType)
        return int(prop.value[0]) if prop and len(prop.value) else 0

    active = 0

    def hit():
        nonlocal active
        current_id = value(root, "_NET_ACTIVE_WINDOW")
        if not current_id or (active and current_id != active):
            return False
        active = current_id
        win = conn.create_resource_object("window", active)
        if value(win, "_NET_WM_PID") != pid:
            return False
        # Walk down through the WM's frame. Reject overlays and other windows
        # belonging to the same process (a chooser, popup, call, etc.).
        current = root
        for _ in range(10):
            child = current.translate_coords(root, x, y).child
            if not child:
                return False
            if child.id == active:
                return True
            current = child
        return False

    try:
        # Do the expensive live accessibility hit test *before* warping.
        # Never park the physical pointer over a row during a D-Bus round trip.
        if root.query_pointer().mask & blocked:
            trace("click-input-busy")
            return False
        if not hit():
            # A recently released XDND visit can retain the sidebar's input
            # shield until its pending Drop has drained. Retry only while
            # our own marked window blocks this exact point. No input yet.
            until = time.monotonic() + .38
            while True:
                top = root.translate_coords(root, x, y).child
                if (not top or top.id != value(root, "_AXI_DRAG_RAIL")
                        or value(top, "_AXI_DOWNLOAD_TARGET") != 1
                        or root.query_pointer().mask & blocked or time.monotonic() >= until):
                    trace("click-window-covered")
                    return False
                time.sleep(.025)
                if hit():
                    trace("click-rail-cleared")
                    break
        if not recheck():
            trace("click-row-changed")
            return False
        initial = root.query_pointer()
        if initial.mask & blocked:
            trace("click-input-changed")
            return False
        xtest.fake_input(conn, X.MotionNotify, root=root, x=x, y=y)
        released = False
        try:
            if not hit():
                trace("click-window-changed")
                return False
            now = root.query_pointer()
            if now.mask & blocked or (now.root_x, now.root_y) != point:
                trace("click-pointer-changed")
                return False
            xtest.fake_input(conn, X.ButtonPress, 1)
            xtest.fake_input(conn, X.ButtonRelease, 1)
            released = True
            conn.sync()
            return True
        finally:
            now = root.query_pointer()
            # Openbox can hold a synchronous pointer grab past XSync. Wait
            # briefly for our own release, but never follow a moving pointer
            # or override a real drag, another button or a modifier change.
            deadline = time.monotonic() + 0.08
            while (released and (now.root_x, now.root_y) == point
                   and (now.mask & blocked) == X.Button1Mask and time.monotonic() < deadline):
                time.sleep(0.005)
                now = root.query_pointer()
            if (now.root_x, now.root_y) == point and not now.mask & blocked:
                xtest.fake_input(conn, X.MotionNotify, root=root, x=initial.root_x, y=initial.root_y)
                conn.sync()
    finally:
        conn.close()


class _NavigationPage:
    """Bound indexed reads per poll, even if GetChildren itself is unavailable.

    A ChildCount is never a conversation total. It can include separators,
    contain just one virtual viewport, or describe an intermediate group.
    Only object paths are cached here. A changed shape discards old slots.
    """

    def __init__(self, tree, listing, previous):
        self.listing = listing
        self.tree = tree
        self.table = False
        self.total = _ordinal(tree.attrs(listing), "setsize")
        refs = tree.call(listing, _ACCESSIBLE, "GetChildren")
        count = tree.prop(listing, "ChildCount")
        if not isinstance(count, int) or count < 0:
            tree.partial |= refs is None
            count = len(refs or ())
        refs = refs or ()
        # Some bridges log an ATK assertion for *every* NRows property
        # request on an ordinary list. Do not even probe an absent interface.
        if tree.supports(listing, _TABLE):
            # A Qt model can supply Table without enumerating any direct
            # children. Restrict this alternate route to one-column lists.
            nrows = tree.prop(listing, "NRows")
            if (isinstance(nrows, int) and nrows > 0 and nrows >= len(refs)
                    and tree.prop(listing, "NColumns") == 1):
                self.total = nrows
                self.table = True
        self.indexed = len(refs) < count or self.table
        if len(refs) > count and not self.table:
            tree.partial = True  # Changed between the two calls.
        size = self.total if self.table else max(count, len(refs))
        self.capped = size > _MAX_ROWS
        self.size = min(size, _MAX_ROWS)
        self.bulk = [tree.local(ref) for ref in refs[:self.size]]
        self.shape = (self.size, self.table, self.indexed)
        if not self.indexed:
            self.slots = self.bulk.copy()
        elif previous and previous[0] == self.shape:
            self.slots = previous[1].copy()
        else:
            self.slots = [None] * self.size
        # Use native child order for known direct objects. Indexed reads
        # below replace these hints; APIs can return a non-prefix viewport.
        if self.indexed and not self.table:
            for i, path in enumerate(self.bulk):
                self.slots[i] = path
        self.table_positions = {}

    def batch(self, cursor, selected):
        head = min(_HEAD, self.size)
        tail = self.size - head
        indices = list(range(head))
        indices.extend(head + (cursor + i) % tail for i in range(min(tail, _PAGE)))
        if selected and selected in self.slots:
            pos = self.slots.index(selected)
            if pos not in indices:
                indices.insert(0, pos)
        for i in indices:
            path = self.slots[i]
            if self.indexed:
                if self.table:
                    ref = self.tree.call(self.listing, _TABLE, "GetAccessibleAt", "(ii)", (i, 0))
                else:
                    ref = self.tree.call(self.listing, _ACCESSIBLE, "GetChildAtIndex", "(i)", (i,))
                path = self.tree.local(ref)
                if not path:
                    self.tree.partial = True
                    path = self.bulk[i] if i < len(self.bulk) else None
                elif self.table:
                    self.table_positions[path] = i + 1
                self.slots[i] = path
            yield i, path


class AccessibleChats:
    """Lazy, serialized AT-SPI client. Cache only live object references."""

    def __init__(self):
        self._bus = None
        self._lists = {}
        self._pages = {}
        self._cursors = {}
        self._lock = threading.Lock()
        self._activation_lock = threading.Lock()
        self._connection_lock = threading.Lock()

    def _tree(self, seconds):
        if os.environ.get("SELKIES_AGGREGATE_ACCESSIBILITY", "true").lower() in {"0", "no", "off", "false"}:
            return None
        from gi.repository import Gio, GLib
        deadline = time.monotonic() + seconds
        with self._connection_lock:
            return self._connect(Gio, GLib, deadline)

    def _connect(self, Gio, GLib, deadline):
        if self._bus is None or self._bus.is_closed():
            self._lists.clear()
            self._pages.clear()
            address = os.environ.get("AT_SPI_BUS_ADDRESS")
            if not address:
                session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                address = session.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus",
                                            "GetAddress", None, None, Gio.DBusCallFlags.NONE,
                                            500, None).unpack()[0]
            if not address.startswith("unix:"):
                return None
            flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                     Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
            self._bus = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
            self._bus.set_exit_on_close(False)
        return _Tree(self._bus, Gio, GLib, deadline)

    def scan(self, app, pid):
        return self._read(app, pid, paging=False)

    def verify_avatars(self, app, pid, rows):
        """Return keys still identifying the same cells after a small avatar read."""
        if app not in {"wechat", "qq"} or type(pid) is not int or pid <= 0 or not rows:
            return set()
        with self._lock:
            verified = set()
            try:
                budget = 0.35
                stop_at = time.monotonic() + budget
                tree = self._tree(budget)
                cached = self._lists.get(app)
                if not tree or not cached or tree.pid(cached[0]) != pid:
                    return set()
                tree.name, listing, frame, paths, table_cells, _ = cached
                if (not tree.is_list(app, listing, tree.role(listing), frame)
                        or tree.state(listing) & _DEFUNCT):
                    return set()
                for index, row in enumerate(rows):
                    if index >= 24 or time.monotonic() >= stop_at:
                        break
                    key = row.get("key")
                    item = paths.get(key)
                    box = row.get("rect")
                    label = row.get("label")
                    parts = row.get("parts") or []
                    if (not item or not box or key != tree.name + item
                            or not (label or parts) or not tree.belongs(item, listing)):
                        continue
                    position = row.get("position")
                    if item in table_cells:
                        if (not position or tree.local(tree.call(
                                listing, _TABLE, "GetAccessibleAt", "(ii)", (position - 1, 0))) != item):
                            continue
                    if label and all(part in label for part in parts):
                        if (tree.state(item) & _DEFUNCT
                                or (position and item not in table_cells
                                    and _ordinal(tree.attrs(item), "posinset") != position)
                                or tree.label(item) != label or tree.rect(item) != tuple(box)):
                            continue
                    else:
                        # Chromium can recycle a slot without changing its
                        # path, ARIA position or a blank/title-only Name.
                        # row() already rejects defunct items and reads their
                        # ordinals. Isolate a clipped subtree to its own row.
                        tree.partial = False
                        current = tree.row(app, item)
                        if (not current or tree.partial or current["label"] != label
                                or (position and item not in table_cells and current.get("position") != position)
                                or current["parts"] != parts or current["rect"] != tuple(box)):
                            continue
                    verified.add(key)
                return verified
            except TimeoutError:
                # The batch shares a single deadline. Only completed rows
                # survive, and the caller intersects pre/post-capture checks.
                return verified
            except Exception:
                # An unresponsive client or stale page can only drop avatars.
                return set()

    def page(self, app, pid):
        """Read one complete mounted page, including minimized clients.

        Unlike scan(), this never rotates batches or retains prior slots.
        A partial *declared set* can still contain a complete mounted page.
        A truncated, inconsistent or timed-out page cannot be turned.
        """
        return self._read(app, pid, paging=True)

    def _read(self, app, pid, *, paging):
        result = {"status": "unavailable", "rows": [], "list_rect": None,
                  "frame_rect": None, "handle": None}
        if app not in {"wechat", "qq"} or not isinstance(pid, int) or pid <= 0:
            return result
        with self._lock:
            try:
                tree = self._tree(1.5 if paging else 2.0)
                if not tree:
                    return result
                # Chromium sometimes spends well over 250 ms materializing
                # its first accessible tree. Let a *passive* read spend more
                # of its existing 2 s budget on a slow call. Activations keep
                # their short per-call deadline and never retry an action.
                tree.call_limit_ms = 800 if paging else 1200
                # QQ's virtual web rows expose the avatar only while mounted.
                # Keep those bounds for the verified page capture callback.
                tree.read_decorations = not paging or app == "qq"
                # Publish only complete immutable path maps. Interactive reads
                # can still revalidate the previous map on a separate _Tree.
                old = self._lists.get(app)
                listing = None
                if old and tree.pid(old[0]) == pid:
                    tree.name = old[0]
                    if (tree.is_list(app, old[1], tree.role(old[1]), old[2])
                            and not tree.state(old[1]) & _DEFUNCT):
                        listing, frame = old[1:3]
                if not listing:
                    tree.name = None
                    listing, frame = tree.find_list(app, pid)
                    if not tree.name:
                        return result
                if not listing:
                    result["status"] = "no_list"
                    return result
                result["handle"] = (tree.name, listing, frame)
                result["list_rect"] = tree.rect(listing)
                result["frame_rect"] = tree.rect(frame) if frame else None
                if (tree.read_decorations and result["list_rect"] and result["frame_rect"]
                        and (app == "qq" or result["list_rect"][3] > result["frame_rect"][3])):
                    result["avatar_viewport"] = tree.viewport(listing, frame)
                result["navigation_width"] = tree.navigation_width(
                    listing, frame, result["list_rect"], result["frame_rect"])
                selected = tree.selected_child(listing)
                rows = result["rows"]
                same = not paging and old and old[:3] == result["handle"]
                page = _NavigationPage(tree, listing, self._pages.get(app) if same else None)
                result["declared"] = page.total
                result["route"] = "table" if page.table else ("index" if page.indexed else "children")
                result["capped"] = page.capped
                if paging and page.size > _TURN_ROWS:
                    result.update(status="partial", capped=True)
                    return result
                cursor = self._cursors.get(app, 0) if same else 0
                seen = set()
                fetched = set()
                paths = {}
                table_cells = set()
                if app == "qq" and not page.indexed:
                    tree.prefetch_rows(page.slots)
                try:
                    for pos, root in page.batch(cursor, selected):
                        if pos >= _HEAD:
                            self._cursors[app] = pos - _HEAD + 1
                        if not root or root in seen:
                            tree.partial = True
                            continue
                        seen.add(root)
                        for item in tree.items(app, listing, [root], cells=root in page.table_positions):
                            if paging and len(fetched) >= _TURN_ROWS:
                                result.update(status="partial", capped=True, rows=[])
                                return result
                            if item in fetched:
                                tree.partial = True
                                continue
                            fetched.add(item)
                            row = tree.row(app, item)
                            if row is None:
                                tree.partial = True
                                continue
                            if item in page.table_positions:
                                table_cells.add(item)
                                row["set_size"] = page.total
                                row["position"] = page.table_positions[item]
                            row["selected"] |= selected == item
                            rows.append(row)
                            paths[row["key"]] = item
                except TimeoutError:
                    if paging or not rows:
                        raise
                    tree.partial = True
                finally:
                    tree._prefetched.clear()
                # A scroller can recycle all its accessible nodes while
                # they are being enumerated. Reject torn viewport snapshots
                # instead of publishing a mix of old and new destinations.
                viewport = bool(rows and page.size == len(rows) and all(r["showing"] for r in rows))
                if (paging or viewport) and len(rows) <= _TURN_ROWS:
                    try:
                        stable = all(tree.label(paths[r["key"]]) == r["label"] for r in rows)
                    except TimeoutError:
                        if paging:
                            raise
                        stable = False
                    if not stable or (paging and tree.partial):
                        result.update(status="partial", unstable=True, rows=[])
                        return result
                self._pages[app] = page.shape, page.slots
                direct = set(page.slots)
                if None in direct or len(direct) != page.size or page.capped:
                    tree.partial = True
                if same:
                    # A failed re-read must drop that row. Never keep a
                    # cached coordinate, removed node or stale group member.
                    kept = direct - seen
                    paths.update((key, path) for key, path in old[3].items() if path in kept)
                    if page.table:
                        table_cells.update(old[4].intersection(kept))
                self._lists[app] = tree.name, listing, frame, paths, table_cells, paging
                if page.size > _HEAD + _PAGE or tree.partial:
                    result["order"] = [tree.name + path for path in page.slots
                                       if path and tree.name + path in paths]
                result["pending"] = bool(direct - seen - {None} - set(paths.values()))
                result["viewport_only"] = viewport
                if any((row.get("set_size") or 0) > len(paths) for row in rows):
                    tree.partial = True
                if not paging and app == "wechat" and rows and not any(row["selected"] for row in rows):
                    title = tree.wechat_pane(listing, frame)
                    if title and all(row["label"] for row in rows):
                        titles = tree._pane_titles(title)
                        matched = [row for row in rows if row["label"].splitlines()[0].strip() in titles]
                        if len(matched) == 1:
                            matched[0]["selected"] = True
                result["status"] = "partial" if tree.partial else ("ready" if rows else "empty")
            except TimeoutError:
                if paging:
                    result.update(status="timeout", rows=[], unstable=True)
                else:
                    result["status"] = "partial" if result["rows"] else "timeout"
            except Exception:
                # Do not leak names, preview text or private bus addresses to logs.
                self._lists.pop(app, None)
                result.update(status="unavailable", rows=[], list_rect=None, frame_rect=None)
            return result

    def confirm_destination(self, app, pid, page, index):
        """Second observation for a flat web viewport after a complete read.

        Check every native slot and label again, then read the target and
        immediate neighbours in full. Nested rows and other toolkits keep
        the two complete reads. The actual click is separately revalidated.
        """
        rows = page["rows"]
        if app != "qq" or not all(row.get("web") and row.get("label") for row in rows):
            return NotImplemented
        with self._lock:
            tree = self._tree(.65)
            cached = self._lists.get(app)
            if not tree or not cached or cached[:3] != page.get("handle") or not cached[5]:
                return False
            tree.name, listing, frame, paths, _, _ = cached
            if (tree.pid(tree.name) != pid or not tree.is_list(app, listing, tree.role(listing), frame)
                    or not tree.belongs(listing, frame, depth=32)):
                return False
            items = [paths.get(row["key"]) for row in rows]
            if not all(items) or tree.children(listing, len(rows), check_count=True) != items:
                return NotImplemented
            if tree.partial or any(tree.label(p) != row["label"] for p, row in zip(items, rows)):
                return False
            for i in range(max(0, index - 1), min(index + 2, len(rows))):
                current = tree.row(app, items[i])
                if (not current or tree.partial or not current["showing"]
                        or any(current.get(k) != rows[i].get(k) for k in
                               ("key", "label", "parts", "position", "set_size", "rect"))):
                    return False
            return True

    def row_range(self, app, pid, page):
        """Read the bounds of a verified, one-step-per-row Qt scrollbar."""
        if app != "wechat":
            return None
        with self._lock:
            cached = self._lists.get(app)
            if not cached or cached[:3] != page.get("handle") or not cached[5]:
                return None
            tree = self._tree(1.1)
            if not tree:
                return None
            tree.name, listing, frame, paths, _, _ = cached
            items = [paths.get(row["key"]) for row in page["rows"]]
            if not frame or not all(items) or tree.pid(tree.name) != pid:
                return None
            bounds = tree.row_scrollbar(listing, items, tree.rect(listing), tree.rect(frame))
            if bounds and not tree.partial:
                return int(bounds[1]), int(bounds[2])
        return None

    def seek(self, app, pid, initial, start, target, order, allowed, *, restore_start=None):
        """Scroll the verified list to an estimated page. Never click here.

        False is reserved for unsupported controls, before any write. All
        navigation errors after a write stop the operation without replay.
        """
        rows = initial.get("rows", ())
        if (app not in {"qq", "wechat"} or not 2 <= len(rows) <= _TURN_ROWS
                or not 0 <= start <= len(order) - len(rows) or not 0 <= target < len(order)):
            return False
        with self._lock:
            tree = self._tree(1.5)
            cached = self._lists.get(app)
            if not tree or not cached or cached[:3] != initial.get("handle") or not cached[5]:
                raise RuntimeError("Navigation owner changed")
            tree.name, listing, frame, paths, _, _ = cached
            if (not frame or tree.pid(tree.name) != pid
                    or not tree.is_list(app, listing, tree.role(listing), frame)
                    or not tree.belongs(listing, frame, depth=32) or tree.state(listing) & _DEFUNCT):
                raise RuntimeError("Navigation list changed")
            items = [paths.get(row["key"]) for row in rows]
            if not all(items) or len(set(items)) != len(rows) or not allowed():
                raise RuntimeError("Navigation interrupted")
            if app == "wechat":
                from aggregate_qt_seek import seek_qt
                return seek_qt(tree, listing, frame, items, initial, start, target, len(order),
                               allowed, restore_start=restore_start)
            from aggregate_web_seek import seek_web
            return seek_web(tree, listing, frame, items, initial, start, target, order,
                            allowed, restore_start=restore_start)

    def turn(self, app, pid, page, edge, allowed):
        """Scroll a verified native row to TOP_EDGE (2) or BOTTOM_EDGE (3).

        Callers can use a zero-based anchor within this page to restore an
        earlier position. A true reply only acknowledges the scroll request.
        The caller still needs to read a stable page to verify any movement.
        """
        if (app not in {"wechat", "qq"} or type(pid) is not int or pid <= 0
                or type(edge) is not int or edge not in (2, 3) or not callable(allowed)
                or not isinstance(page, dict) or page.get("status") not in ("ready", "partial")
                or any(page.get(flag) for flag in ("capped", "unstable", "pending"))):
            return False
        rows = page.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= _TURN_ROWS:
            return False
        anchor = page.get("anchor", len(rows) - 1 if edge == 2 else 0)
        if type(anchor) is not int or not 0 <= anchor < len(rows):
            return False
        with self._lock:
            try:
                tree = self._tree(0.85)
                handle = page.get("handle")
                if not tree or not handle:
                    return False
                listing, frame = tree.find_list(app, pid, owner=handle[0])
                if (not listing or not frame or page.get("handle") != (tree.name, listing, frame)
                        or not tree.belongs(listing, frame, depth=32)):
                    return False
                # Minimized clients may report no sensible screen coordinates.
                # Positive geometry contradicting a left pane is still a veto.
                box, window = tree.rect(listing), tree.rect(frame)
                if box and window:
                    offset = box[0] - window[0]
                    if offset < -4 or offset + box[2] > window[2] - 100 or offset > window[2] * .4:
                        return False
                native = _NavigationPage(tree, listing, None)
                if native.size > _TURN_ROWS or native.total != page.get("declared"):
                    return False
                # Re-enumerate the small mounted set in native order. A stale
                # child index must not address a different item after a reorder.
                items = []
                for _, root in native.batch(0, None):
                    if not root:
                        return False
                    for item in tree.items(app, listing, [root], cells=root in native.table_positions):
                        if len(items) >= len(rows) or rows[len(items)]["key"] != tree.name + item:
                            return False
                        items.append(item)
                if len(items) != len(rows) or len(set(items)) != len(items) or tree.partial:
                    return False
                item, expected = items[anchor], rows[anchor]
                if not tree.belongs(item, listing) or not tree.supports(item, _COMPONENT):
                    return False
                fallback = None
                if app == "wechat":
                    # Only use Value when the target explicitly lacks ScrollTo.
                    # Never issue a second action after an ambiguous timeout.
                    interface = tree.interface(item, _COMPONENT)
                    if interface is not None and interface.find("./method[@name='ScrollTo']") is None:
                        fallback = tree.row_scrollbar(listing, items, box, window)
                        if not fallback:
                            return False
                current = tree.row(app, item)
                if not current or tree.partial:
                    return False
                if item in native.table_positions:
                    current.update(position=native.table_positions[item], set_size=native.total)
                if any(current.get(k) != expected.get(k)
                       for k in ("key", "label", "parts", "position", "set_size")):
                    return False
                if fallback:
                    bar, start, maximum = fallback
                    delta = anchor if edge == 2 else anchor - (len(items) - 1)
                    target = max(0.0, min(maximum, start + delta))
                    if start == target or tree.value(bar, "CurrentValue") != start or not allowed():
                        return False
                    return tree.call(bar, _PROPERTIES, "Set", "(ssv)",
                                     (_VALUE, "CurrentValue", tree.glib.Variant("d", target))) is True
                if not allowed():
                    return False
                return tree.call(item, _COMPONENT, "ScrollTo", "(u)", (edge,)) is True
            except Exception:
                return False

    def selected_row(self, app, pid, key, *, locate_editor=False):
        """Live confirmation for a pending native drop. Never generate input."""
        with self._activation_lock:
            tree = self._tree(.45)
            cached = self._lists.get(app)
            if not tree or not cached or tree.pid(cached[0]) != pid:
                return None
            tree.name, listing, frame, paths = cached[:4]
            item = paths.get(key)
            if (not item or not tree.is_list(app, listing, tree.role(listing), frame)
                    or not tree.belongs(item, listing)):
                return None
            if tree.selected(listing, item) or (app == "wechat" and tree.wechat_confirm(listing, frame, item)):
                tree.read_decorations = False
                row = tree.row(app, item)
                if row and locate_editor:
                    until = time.monotonic() + .20
                    tree.call_limit_ms = 40
                    tree.deadline = until - .13
                    try:
                        bounds = tree.drop_editor(app, listing, frame)
                    except TimeoutError:
                        bounds = None
                    if bounds:
                        row["composer"] = bounds
                    else:
                        tree.deadline = until
                        try:
                            editor = tree.composer(app, listing, frame)
                            if editor:
                                row["composer"] = editor[1]
                        except TimeoutError:
                            pass
                return row
        return None

    def activate(self, app, pid, key, guard):
        """Return True for a chat, OpenedPage for a verified category, or False."""
        # GDBusConnection permits concurrent calls. Renderer enumeration,
        # thumbnails and paging must not queue a visible click behind a scan.
        trace = getattr(guard, "trace", lambda *args, **kwargs: None)
        with self._activation_lock, ExitStack() as cleanup:
            try:
                cancelled = getattr(guard, "cancelled", lambda: False)
                if cancelled():
                    return False
                tree = self._tree(1.5)
                scope = getattr(guard, "scope", None)
                if scope:
                    s = scope.surface
                    cached = (s.owner, s.listing, s.root, scope.paths, scope.cells, False)
                else:
                    cached = self._lists.get(app)
                if not tree or not cached or tree.pid(cached[0]) != pid:
                    trace("tree-unavailable")
                    return False
                tree.name, listing, frame, paths, table_cells, paged = cached
                item = paths.get(key)
                tree.read_decorations = False

                def validated(confirm=False):
                    if cancelled() or not item or not tree.belongs(item, listing):
                        return None
                    role = tree.role(item)
                    cell = role == "table cell" and item in table_cells
                    if not cell and role not in _ITEM_ROLES and not (app == "qq" and
                            role in _QQ_ROWS and tree.qq_row(item)):
                        if not scope or not scope.item_role(tree, role, item):
                            return None
                    if scope and not scope.bound(tree):
                        return None
                    row = tree.row(app, item)
                    check = getattr(guard, "confirm", guard) if confirm else guard
                    return row if row and check(row) else None

                row = validated() if item and (scope or tree.is_list(app, listing, tree.role(listing), frame)) else None
                if not row and not cancelled() and not paged and app == "wechat" and hasattr(guard, "recover"):
                    # A WeChat web page can replace the Qt list and its paths.
                    # Rebind once, on the same bus owner, before any input.
                    fresh = self._tree(.55)
                    if not fresh or fresh.pid(cached[0]) != pid:
                        return False
                    fresh.read_decorations = False
                    fresh.name = cached[0]
                    listing, frame = fresh.locate(app)
                    if not listing or not frame or fresh.name != cached[0]:
                        return False
                    item = fresh.rebind(app, listing, guard)
                    if not item:
                        return False
                    tree, table_cells = fresh, set()
                    row = validated()
                if not row:
                    trace("row-unverified")
                    return False

                def confirmed(pane_check=None):
                    trace("row-confirmed")
                    if getattr(guard, "focus_input", False) and not cancelled():
                        # Focus is best effort. Its failure must never retry an
                        # activation or cause a second click in another pane.
                        tree.deadline = time.monotonic() + .085
                        tree.call_limit_ms = 35

                        def verify():
                            if pane_check:
                                return not cancelled() and pane_check()
                            selected = tree.selected(listing, item) or (
                                app == "wechat" and tree.wechat_confirm(listing, frame, item))
                            return selected and validated(confirm=True) and not cancelled()
                        try:
                            if scope and not scope.surface.left:
                                tree.focus_composer(app, scope.surface.nav, scope.surface.main, verify)
                            else:
                                tree.focus_composer(app, listing, frame, verify)
                        except Exception:
                            pass
                    return not cancelled()

                # Some virtual Qt models retain selection on the same slot
                # when its label changes. An explicit off-page navigation
                # must actually activate the freshly validated destination.
                selected = not paged and (row["selected"] or tree.selected_child(listing) == item)
                preset = scope and selected and scope.source.rows[key]["id"] != scope.source.selected
                # A QQ category can leave the old chat highlighted or unmount
                # the list. Retain the boundary, never a point to click again.
                page_title = getattr(guard, "page_title", "") if app == "qq" else ""
                page_window = getattr(guard, "page_window", None) if page_title else None
                previous = getattr(guard, "previous_page", "")
                leaving = ""
                names = getattr(guard, "collection", None)
                # A native handoff validates the parent and sends one action.
                # Never inspect the sublist, treat a stale selection as success,
                # or wait for a heading which some builds never expose.
                native_page = getattr(guard, "native_page", False)
                if native_page:
                    names = page_title = previous = ""
                if names:
                    from aggregate_groups import find_surface
                    box, outer = tree.rect(listing), tree.rect(frame)
                    offset = box[0] + box[2] - outer[0] if box and outer else 0

                    def collection(xid=0):
                        return find_surface(tree, frame, listing, offset, names, xid)

                    surface = collection()
                    if surface and not cancelled():
                        return OpenedPage(surface=surface)
                if page_title or (app == "qq" and selected and previous):
                    nav = tree.rect(listing)
                    edge = nav[0] + nav[2] if nav else None
                    visible = tree.qq_page_visible(listing, frame, edge, page_title or previous)
                    if page_title == previous and visible is not False:
                        return OpenedPage() if visible and not cancelled() else False
                    if selected and previous and not page_title and visible is not False:
                        leaving = previous
                    if visible is not False:
                        page_title = ""
                if (selected and not native_page and not preset and not leaving and not getattr(guard, "reopen", False)
                        and not (names and previous in names)):
                    return confirmed()

                check_chat = scope and scope.chat_visible(tree, key) is False

                def live_point(current):
                    if current.get("web") and not current.get("showing"):
                        return None
                    bounds = tree.viewport(listing, frame)
                    if bounds and hover and bounds[0] < 0:
                        # The folded rail can leave only the right edge on screen.
                        bounds = (0, bounds[1], bounds[0] + bounds[2], bounds[3])
                    return _point(current["rect"], bounds)

                # Only a completed rail drop may use regular navigation.
                # Keep button state and editor focus untouched during dwell.
                hover = getattr(guard, "hover", False)
                point = None if hover else live_point(row)
                if not hover and not point and tree.supports(item, _COMPONENT):
                    # ATSPI_SCROLL_ANYWHERE. Never scroll as part of passive scans.
                    tree.call(item, _COMPONENT, "ScrollTo", "(u)", (6,))
                    time.sleep(0.045)
                    row = validated()
                    if not row:
                        return False
                    point = live_point(row)
                def recheck(at):
                    hit = tree.local(tree.call(listing, _COMPONENT, "GetAccessibleAtPoint",
                                               "(iiu)", (*at, 0)))
                    if hit and hit != item and hit != listing and not tree.belongs(hit, item):
                        return False
                    latest = validated()
                    return latest and live_point(latest) == at

                native_poll = native_point = None

                def drag_select():
                    nonlocal native_poll, native_point
                    if not hover or native_page or names or page_title:
                        return False
                    position = row.get("position") or getattr(guard, "position", None)
                    if _select_drag_row(tree, listing, item, validated, position):
                        trace("row-selection")
                        return True
                    # Some WeChat delegates publish a real open action but no
                    # Selection interface. Never use Toggle (which can merely
                    # highlight or deselect a cell), a menu or an ancestor.
                    if app == "wechat" and not scope and tree.supports(item, _ACTION):
                        index = _open_action(tree, item, True)
                        if index is not None:
                            if not validated():
                                return False
                            ack = tree.call(item, _ACTION, "DoAction", "(i)", (index,))
                            trace("wechat-action", ack=int(bool(ack)))
                            if ack:
                                return True
                    native = getattr(guard, "native_hover", None)
                    if not native or app != "wechat" or scope:
                        trace("no-selection-interface")
                        return False
                    native_point = live_point(row)
                    if not native_point or not recheck(native_point):
                        trace("native-point-unverified")
                        return False
                    native_poll = cleanup.enter_context(native(pid, guard.xid, native_point))
                    return bool(native_poll)

                if point:
                    def check_point():
                        return recheck(point)
                    check_point.trace = trace
                    if not _click(pid, point, check_point):
                        trace("click-blocked")
                        return False
                    trace("row-clicked")
                    # A second request may supersede this one while the
                    # native event is queued. It cannot undo a delivered click.
                    if hasattr(guard, "dispatched"):
                        guard.dispatched()
                elif app == "qq" and tree.supports(item, _ACTION):
                    # Ordinary pointer-free navigation here is QQ-specific.
                    index = _open_action(tree, item, hover)
                    if index is not None:
                        if not validated():
                            trace("action-row-changed")
                            return False
                        ack = tree.call(item, _ACTION, "DoAction", "(i)", (index,))
                        trace("row-action", ack=int(bool(ack)))
                        if not ack and not drag_select():
                            return False
                    elif not drag_select():
                        return False
                elif not drag_select():
                    return False
                if native_page:
                    return OpenedPage() if not cancelled() else False
                until = tree.deadline = time.monotonic() + (1.35 if native_poll or app == "wechat" else .80)
                check_pane = time.monotonic() + .065
                settle = time.monotonic() + .20 if names else 0
                while not cancelled() and time.monotonic() < until:
                    try:
                        if names or page_title or page_window or leaving:
                            if time.monotonic() < check_pane:
                                time.sleep(.025)
                                continue
                            check_pane = time.monotonic() + .15
                            xid = (page_window and page_window()) or 0
                            surface = collection(xid) if names else None
                            if xid or surface:
                                return OpenedPage(xid, surface) if not cancelled() else False
                            if time.monotonic() < settle:
                                continue
                            if page_title and tree.qq_page_visible(listing, frame, edge, page_title):
                                return OpenedPage() if not cancelled() else False
                            if leaving and tree.qq_page_visible(listing, frame, edge, leaving) is not False:
                                continue
                        if not preset and tree.selected(listing, item) and validated(confirm=True):
                            return confirmed()
                        if native_poll and not native_poll(lambda: recheck(native_point)):
                            trace("native-point-changed")
                            return False
                        if check_chat and time.monotonic() >= check_pane:
                            check_pane = time.monotonic() + .15
                            def pane_check():
                                return guard.pane_valid() and scope.chat_visible(tree, key)
                            if pane_check():
                                return confirmed(pane_check)
                        if (app == "wechat" and (not scope or scope.surface.left)
                                and (names or time.monotonic() >= check_pane)):
                            check_pane = time.monotonic() + .15
                            if tree.wechat_confirm(listing, frame, item) and validated(confirm=True):
                                return confirmed()
                    except TimeoutError:
                        pass
                    time.sleep(0.025)
                trace("selection-cancelled" if cancelled() else "selection-timeout")
                return False
            except Exception as exc:
                trace("activation-error", error=type(exc).__name__)
                return False
