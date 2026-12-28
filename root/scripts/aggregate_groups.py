"""Explicit, scoped access to native collections, never to the message history."""

from collections import Counter, deque
from dataclasses import dataclass
import re
import secrets
import time

import aggregate_accessibility as ax
from aggregate_index import Source, signature
from aggregate_labels import parse_row
from aggregate_windows import COUNT


_LIST_MARK = re.compile(r"(?:^|[\s_-])(?:group[-_]?assistant|folded|subscription|official[-_]?account|"
                        r"public[-_]?account|(?:folded[-_]?)?group(?:[-_]?chat)?|contact|conversation|session|chat)"
                        r"[-_]*list(?:$|[\s_-])")
_ROW_MARK = re.compile(r"(?:^|[\s_-])(?:group[-_]?assistant|folded|subscription|official[-_]?account|"
                       r"public[-_]?account|group)[-_]*(?:list[-_]*)?item(?:$|[\s_-])")
_BODY = re.compile(r"(?:^|[\s_-])(?:msg|message|history|article|feed|timeline|editor|composer|preview)"
                   r"(?:$|[\s_-])")
_CONTAINERS = ax._QQ_PANE | {"viewport", "scroll pane", "navigation"}
_BACK = {"返回", "返回会话列表", "返回聊天列表", "返回上一级", "back"}
_LIMIT = 512


def showing(tree, path):
    flags = tree.state(path)
    return bool(flags & ax._SHOWING and not flags & ax._DEFUNCT)


def _caption(tree, path):
    return COUNT.sub("", tree.label(path)).strip()


@dataclass(frozen=True)
class Surface:
    owner: str
    main: str
    nav: str
    edge_offset: int
    root: str
    listing: str
    left: bool
    back: str
    xid: int = 0


def _inspect(tree, main, nav, edge_offset, names, xid):
    """Find one named or headed navigation list, using structure before names.

    A Qt client can swap its own left column, expose a second frame aligned
    with the right pane, or put a list in the main frame. QQ may also use
    an independently verified, foreground window. Never enter a list to
    decide what it contains.
    """
    frame = tree.rect(main)
    if not frame or tree.state(main) & ax._DEFUNCT or not 60 <= edge_offset <= frame[2] - 150:
        return None
    x, y, w, h = frame
    edge = x + edge_offset
    roots = [] if xid else [(main, frame, False)]
    for path in tree.children(ax._ROOT, 32):
        if path == main or tree.role(path) != "frame" or not showing(tree, path):
            continue
        box = tree.rect(path)
        if not box:
            continue
        l, t, width, height = box
        if not xid and (abs(l - edge) > 12 or abs(l + width - x - w) > 12
                        or abs(t - y) > 65 or abs(t + height - y - h) > 12):
            continue
        if _caption(tree, path) in names:
            roots.append((path, box, True))

    choices = []
    for root, bounds, titled in roots:
        fx, fy, fw, fh = bounds
        headers, controls, lists = [], [], []
        pending = deque([(root, 0, False)])
        seen = set()
        while pending:
            path, depth, in_header = pending.popleft()
            if path in seen:
                continue
            if len(seen) >= 128 or depth > 18:
                return None
            seen.add(path)
            if path != root:
                role = tree.role(path)
                control = role in {"button", "push button"}
                text = role in ax._QQ_TEXT
                if not (control or text or role in _CONTAINERS or role in ax._LIST_ROLES or role == "embedded"):
                    continue
                rect = tree.rect(path)
                if rect:
                    l, t, width, height = rect
                    if l + width <= fx or l >= fx + fw or t >= fy + fh or t + height <= fy:
                        continue
                attrs = tree.attrs(path)
                marker = ax._identifier(attrs)
                if _BODY.search(marker) or ax._QQ_ITEM.search(marker):
                    continue
                is_list = role in ax._LIST_ROLES
                marked = bool(_LIST_MARK.search(marker) or ax._QQ_LIST.search(marker))
                if is_list or role == "embedded" or marked:
                    if (not rect or not (is_list or marked) or not showing(tree, path)
                            or width < 70 or height < 40 or l < fx - 5 or l + width > fx + fw + 8):
                        continue
                    left = root == main and l + width <= edge + 28
                    if not left and root == main and l < edge - 12:
                        continue
                    caption = _caption(tree, path)
                    named = caption in names or any(caption == name + "列表" for name in names)
                    if not named and caption and caption.lower() not in ax._LIST_NAMES | {"群聊列表", "群列表", "联系人列表"}:
                        continue
                    # A heading alone over an unnamed feed or list of
                    # messages is not enough to authorize reading its rows.
                    if not left and not (marked or named or caption):
                        continue
                    lists.append((path, rect, left, named))
                    continue
                if rect and t >= fy + min(144, fh // 3) and (text or control):
                    continue
                if control:
                    if (root == main and rect and fx <= l and l + width <= edge and showing(tree, path)
                            and _caption(tree, path).casefold() in _BACK and tree.belongs(path, main, 18)):
                        controls.append((path, rect))
                    continue
                in_header = (in_header or role in {"heading", "header", "title bar"}
                             or bool(ax._QQ_HEADER.search(marker))
                             or (attrs.get("tag") or attrs.get("html-tag")) in {"header", "h1", "h2"})
                # Qt uses plain labels for navigation bars. Only inspect
                # those in the top strip, never a message or input subtree.
                if ((in_header or role == "label") and rect and fy <= t and t + height <= fy + min(144, fh // 3)
                        and showing(tree, path) and _caption(tree, path) in names):
                    headers.append(rect)
                if text:
                    continue
            pending.extend((child, depth + 1, in_header) for child in tree.children(path, 40))

        for listing, box, left, named in lists:
            l, t, width, _ = box
            headed = any(l - 30 <= label[0] < l + width and label[1] < t + 12 for label in headers)
            if not (named or titled or headed):
                continue
            # A normal contact with the same name must never turn the main
            # recent list into its own children. A replaced column must have
            # a verified, reachable way back beside its heading.
            if left and (len(controls) != 1 or controls[0][1][1] >= t + 12 or not (headed or named)):
                continue
            if not tree.belongs(listing, root, 18):
                continue
            choices.append(Surface(tree.name, main, nav, edge_offset, root, listing, left,
                                   controls[0][0] if left else "", xid))
    return choices[0] if len(choices) == 1 and not tree.partial else None


def find_surface(tree, main, nav, offset, names, xid=0):
    deadline, partial = tree.deadline, tree.partial
    limit = time.monotonic() + .18
    tree.deadline, tree.partial = min(limit, deadline) if deadline else limit, False
    try:
        return _inspect(tree, main, nav, offset, names, xid)
    except TimeoutError:
        return None
    finally:
        tree.deadline, tree.partial = deadline, partial


def item_role(tree, role, path):
    return (role in ax._ITEM_ROLES or role == "list box row"
            or role in ax._QQ_ROWS and bool(_ROW_MARK.search(ax._identifier(tree.attrs(path)))))


class NativeGroup:
    """One short-lived navigation scope. Its child IDs never enter the root index."""

    item_role = staticmethod(item_role)

    def __init__(self, reader, app, identity, parent, names, surface):
        self.reader, self.app, self.identity = reader, app, identity
        self.parent, self.title = parent["id"], parent["title"]
        self.names, self.surface = names, surface
        self.id = secrets.token_urlsafe(16)
        self.source = Source(identity)
        self.partial = self.pending = False
        self.paths, self.cells = {}, set()
        self.view = None

    def tree(self, budget):
        tree = self.reader._tree(budget)
        if not tree or tree.pid(self.surface.owner) != self.identity[0]:
            return None
        tree.name = self.surface.owner
        return tree

    def locate(self, tree):
        s = self.surface
        return find_surface(tree, s.main, s.nav, s.edge_offset, self.names, s.xid)

    def bound(self, tree):
        return tree.name == self.surface.owner and self.locate(tree) == self.surface

    def read(self, *, initial=False):
        tree = self.tree(.42 if initial else 1.35)
        if not tree:
            return None
        surface = self.locate(tree)
        if not surface:
            return None
        listing = surface.listing
        page = ax._NavigationPage(tree, listing, None)
        selected = tree.selected_child(listing)
        paths, cells, rows = {}, set(), []
        tree.read_decorations = True
        # Render the first window promptly. Larger models get one bounded
        # follow-up on the existing scan worker, never an idle polling loop.
        limit = 24 if initial else _LIMIT
        seen, visited = set(), set()
        more = False
        try:
            for cursor in range(0, max(1, page.size - ax._HEAD), ax._PAGE):
                batch = []
                for pos, root in page.batch(cursor, selected):
                    if pos in visited:
                        continue
                    if len(seen) + len(batch) >= limit:
                        more = True
                        break
                    visited.add(pos)
                    if root:
                        batch.append(root)
                    else:
                        tree.partial = True
                for start in range(0, len(batch), 24):
                    chunk = batch[start:start + 24]
                    tree.prefetch_rows(chunk)
                    for root in chunk:
                        if item_role(tree, tree.role(root), root):
                            items = (root,)
                        else:
                            items = tree.items(self.app, listing, [root], cells=root in page.table_positions)
                        for path in items:
                            if path in seen:
                                return None
                            if len(seen) >= limit:
                                more = True
                                break
                            seen.add(path)
                            row = tree.row(self.app, path)
                            if not row or not parse_row(self.app, row):
                                tree.partial = True
                                continue
                            row["selected"] |= selected == path
                            if path in page.table_positions:
                                cells.add(path)
                                row["position"] = page.table_positions[path]
                            paths[row["key"]] = path
                            rows.append(row)
                if more:
                    break
        except TimeoutError:
            if not rows:
                return None
            more = True
        # Re-resolve after enumeration. Virtual slots can disappear or be
        # repurposed while the client is animating a list into place.
        check = self.tree(.35)
        if not check or self.locate(check) != surface:
            return None
        for start in range(0, len(rows), 96):
            chunk = rows[start:start + 96]
            check.prefetch_rows([paths[r["key"]] for r in chunk], labels_only=True)
            if any(check.label(paths[r["key"]]) != r["label"] for r in chunk):
                return None
        partial = (more or tree.partial or page.capped or (page.total or 0) > len(rows)
                   or any((r.get("set_size") or 0) > len(rows) for r in rows))
        return surface, paths, cells, rows, partial, initial and (more or not rows)

    def update(self, data, width, *, remounted=False):
        surface, paths, cells, rows, partial, pending = data
        if not rows and partial and self.source.rows and not remounted:
            return
        selected = self.source.selected
        if remounted:
            # The old page was destroyed. Never trust a recycled slot, even
            # under the same object path. Keep IDs only for one-to-one matches.
            old = {signature(item): item["id"] for item in self.source.rows.values()}
            counts = Counter(signature(item) for item in self.source.rows.values())
            self.source = Source(self.identity)
        self.surface, self.paths, self.cells = surface, paths, cells
        self.partial, self.pending = partial, pending
        self.source.width = width
        self.source.replace(self.app, {"handle": (surface.owner, surface.listing, surface.root),
                            "rows": rows, "group": True, "status": "partial" if partial else "ready"}, None, {})
        if remounted:
            current = Counter(signature(item) for item in self.source.rows.values())
            for item in self.source.rows.values():
                sig = signature(item)
                if current[sig] == counts[sig] == 1:
                    item["id"] = old[sig]
        # Some list models select their first child as soon as they mount.
        # Retain only a selection previously confirmed by a chat activation.
        if remounted or self.source.selected != selected:
            self.source.selected = ""
        self.publish()

    def publish(self):
        view = {"id": self.id, "app": self.app, "parent": self.parent, "title": self.title,
                "active": self.source.selected, "partial": self.partial, "loading": self.pending and not self.source.rows,
                "rows": list(self.source.display_entries())}
        if self.view != view:
            self.view = view

    def lookup(self, token):
        for key, item in self.source.rows.items():
            if item["id"] == token:
                return self.app, self.source, key, item
        return None

    def chat_visible(self, tree, key):
        # A group page can unmount on activation. Accept a newly presented
        # *unique* chat header only after the live slot and hit test passed.
        s = self.surface
        item = self.source.rows.get(key)
        if s.xid or not item or sum(c["title"] == item["title"] for c in self.source.rows.values()) != 1:
            return False
        if item["title"] in self.names:
            return False
        if self.app == "wechat":
            caption = tree.wechat_pane(s.listing if s.left else s.nav, s.main)
            if caption and item["title"] in tree._pane_titles(caption):
                return True
        outer = tree.rect(s.main)
        return outer and tree.qq_page_visible(s.nav, s.main, outer[0] + s.edge_offset, item["title"])

    def selected_row(self, app, pid, key):
        if app != self.app or pid != self.identity[0]:
            return None
        s = self.surface
        tree = self.tree(.45)
        item = self.paths.get(key)
        if (tree and item and not s.xid and self.bound(tree) and tree.belongs(item, s.listing)
                and tree.selected(s.listing, item)):
            return tree.row(app, item)
        return None

    def back(self, valid):
        s = self.surface
        if not s.left:
            return True
        tree = self.tree(.65)
        if not tree or not valid():
            return False

        def at_home():
            listing, frame = tree.locate(self.app)
            return bool(listing and frame == s.main and tree.belongs(listing, frame, 30)
                        and (listing != s.listing or not showing(tree, s.back)))

        if not self.bound(tree):
            return at_home() and not self.locate(tree)
        point = ax._point(tree.rect(s.back), tree.rect(s.main))
        if not point:
            return False

        def verify():
            parent = s.main
            for _ in range(18):
                hit = tree.local(tree.call(parent, ax._COMPONENT, "GetAccessibleAtPoint", "(iiu)", (*point, 0)))
                if not hit or hit in {parent, s.back} or tree.belongs(hit, s.back):
                    break
                if not tree.belongs(s.back, hit, 18):
                    return False
                parent = hit
            else:
                return False
            return (self.bound(tree) and valid()
                    and ax._point(tree.rect(s.back), tree.rect(s.main)) == point)

        if not ax._click(self.identity[0], point, verify):
            return False
        tree.deadline = time.monotonic() + .65
        while valid() and time.monotonic() < tree.deadline:
            time.sleep(.035)
            if not self.locate(tree) and at_home():
                return True
        return False
