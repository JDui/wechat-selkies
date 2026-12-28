"""Read small verified navigation avatars from their owning X11 client."""

import base64
from collections import Counter
import struct
import threading
import time
import zlib

from aggregate_labels import parse_row
from aggregate_windows import CLASSES, COUNT, MAIN_TITLES

_RECHECK = 4.0
_KEEP = 45.0
_BATCH = 12


def _box(value):
    if (isinstance(value, (list, tuple)) and len(value) == 4
            and all(isinstance(n, int) for n in value) and min(value[2:]) > 0):
        return tuple(value)
    return None


def _inside(rect, parent):
    x, y, w, h = rect
    a, b, width, height = parent
    return a <= x and b <= y and x + w <= a + width and y + h <= b + height


def _avatar(row, listing, *, painted=False):
    cell = _box(row.get("rect"))
    if not cell:
        return None
    if not painted and not _inside(cell, listing):
        # Chromium clips the outer row at the scroll boundary. Only use
        # an explicit contact icon that is itself fully inside the viewport.
        explicit = _box(row.get("avatar_rect"))
        if not row.get("qq_contact") or not explicit or not _inside(explicit, listing):
            return None
    x, y, w, h = cell
    if not 40 <= h <= 128 or w < 120 or x - listing[0] > 48:
        return None
    image = _box(row.get("avatar_rect"))
    text = _box(row.get("title_rect"))
    if row.get("avatar_rect") is not None and not image:
        return None
    # Qt may report a row-relative coordinate as a screen position, or
    # return the entire delegate / its origin for GetCharacterExtents(0).
    # Such values give no text boundary. A genuine in-row label remains a
    # hard upper bound, even when another row corroborates the icon layout.
    if painted and text and (not _inside(text, cell) or text == cell
                             or (text[0] <= x + 1 and text[1:] == (y, 1, h))):
        text = None
    if not painted and row.get("title_rect") is not None and not text:
        return None
    gutter = text[0] - x if text and _inside(text, cell) else 0
    if not image and painted and not (50 <= h <= 100 and 0.78 * h <= gutter <= 1.25 * h):
        # Qt's accessible delegate can be one multiline ListItem with no
        # descendants. Keep to the inner square of the leading icon cell,
        # leaving its gutters and the unread badge untouched.
        size = min(56, round(h * 0.52))
        if text:
            size = min(size, 2 * gutter - h - 4)
            if size < 24:
                return None
        image = (x + (h - size) // 2, y + (h - size) // 2, size, size)
    elif not image:
        # Some clients draw avatars themselves. Only infer a square when a
        # separate title control proves the presence of a leading gutter.
        if not text or not _inside(text, cell) or not 50 <= h <= 100:
            return None
        if not 0.78 * h <= gutter <= 1.25 * h:
            return None
        size = min(56, int(h * 0.65), gutter - 16)
        image = (x + (gutter - size) // 2, y + (h - size) // 2, size, size)
    a, b, width, height = image
    if (not _inside(image, cell) or not _inside(image, listing) or not 24 <= min(width, height) <= max(width, height) <= 72
            or abs(width - height) > 3 or width > w * 0.44 or a - x > min(32, h * 0.45)
            or abs(b + height / 2 - y - h / 2) > h * 0.2
            or (text and a + width > text[0])):
        return None
    return image


def _qq_icon_columns(rows, listing):
    """Calibrate a missing QQ icon node only from matching contact cells."""
    templates, gutters = {}, {}
    for row in rows:
        if not row.get("qq_contact") or not row.get("showing"):
            continue
        # Even when Chromium omits every image node, a pair of matching
        # title gutters proves the icon column on other rows of this layout.
        rect = _avatar(row, listing)
        if not rect:
            continue
        x, y, w, h = row["rect"]
        offset = rect[0] - x, rect[1] - y, rect[2], rect[3]
        source = templates if row.get("avatar_rect") else gutters
        source.setdefault((x, w, h), {}).setdefault(offset, set()).add(y)
    return {size: offset for size, patterns in {**gutters, **templates}.items() if len(patterns) == 1
            for offset, positions in patterns.items() if len(positions) >= 2}


def _painted_cells(app, rows, listing):
    """Require matching Qt rows, allowing a clipped margin outside the icon."""
    if app != "wechat":
        return set()
    cells, dated = {}, set()
    for row in rows:
        box = _box(row.get("rect"))
        if (not box or row.get("web") or box[0] < listing[0]
                or box[0] + box[2] > listing[0] + listing[2]
                or box[1] + box[3] <= listing[1] or box[1] >= listing[1] + listing[3]
                or row.get("showing") is False or not row.get("key")):
            continue
        x, y, w, h = box
        if (not 48 <= h <= 104 or w < max(142, h * 2.2)
                or x - listing[0] > 6 or listing[2] - w > 24
                or len((row.get("label") or "").strip().splitlines()) < 2):
            continue
        data = parse_row(app, row)
        if data:
            cells[box] = row["key"]
            if data["precision"] != "unknown":
                dated.add(box)
    # Never infer from an arbitrary isolated text control or a section header.
    # A draft or older chat may have no parseable clock. It still needs an
    # adjacent dated conversation with exactly the same column and row size.
    result = set()
    for box, key in cells.items():
        x, y, w, h = box
        neighbours = cells if box in dated else dated
        if any((x, y + d * (h + gap), w, h) in neighbours
               for d in (-1, 1) for gap in range(3)):
            result.add(key)
    return result


def _looks_painted(raw, w, h):
    """Reject unpainted areas, flat backgrounds and isolated text strokes."""
    if len(raw) != 4 * w * h:
        return False
    samples = []
    for j in range(12):
        for i in range(12):
            p = 4 * (((2 * j + 1) * h // 24) * w + (2 * i + 1) * w // 24)
            samples.append(tuple(c // 16 for c in raw[p:p + 3]))
    colors = Counter(samples)
    dominant = colors.most_common(1)[0][1]
    if len(colors) == 1 or dominant > 110:
        return False
    if len(colors) >= 4 and all(len(set(samples[start:start + 36])) >= 3 for start in (0, 108)):
        return True
    # Logos on a flat background may have just two colours or blank top
    # and bottom margins. Require a substantial shape in both directions,
    # excluding blank placeholders, borders and single separators.
    grid = [samples[i:i + 12] for i in range(0, 144, 12)]
    def spans(lines):
        return sum(len(set(line)) > 1 for line in lines) >= 5
    return (max(max(channel) - min(channel) for channel in zip(*colors)) >= 4
            and spans(grid) and spans(zip(*grid)))


def _png(reply, width, height):
    # Standard 32 bpp little-endian TrueColor, checked before requesting pixels.
    raw = reply.data
    if len(raw) != width * height * 4:
        return None
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = raw[2::4], raw[1::4], raw[0::4]
    stride = width * 3
    data = b"".join(b"\0" + rgb[i:i + stride] for i in range(0, len(rgb), stride))

    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(data, 2)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


class AvatarCache:
    """Single scanner-owned cache. No files, root image requests or history."""

    def __init__(self):
        self._cache = {}
        # Encoded-only second tier. Evicting a hot pixel buffer need not
        # make a previously verified portrait disappear during resampling.
        self._warm = {}
        self._stable = {}
        self._attempts = {}
        self._retry = {}
        self._round = 0
        self._version_lock = threading.Lock()
        self._version = 0
        self._display = None
        self._atoms = {}
        self._redirected = {}
        self.retry_missing = False

    def invalidate(self):
        """A user refresh requests resampling without touching the scanner's X11 state."""
        # Never wait for D-Bus or X11 here. An in-flight read keeps its old
        # version and cannot mark a later refresh as already satisfied.
        with self._version_lock:
            self._version += 1

    def clear(self):
        self._cache.clear()
        self._warm.clear()
        self._stable.clear()
        self._attempts.clear()
        self._retry.clear()
        self.release_display()

    def release_display(self):
        self._redirected.clear()  # Closing this connection releases all owned redirections.
        self._atoms.clear()
        if self._display is not None:
            try:
                self._display.close()
            except Exception:
                pass
            self._display = None

    def _property(self, win, name):
        from Xlib import X
        if name not in self._atoms:
            self._atoms[name] = self._display.intern_atom(name)
        prop = win.get_full_property(self._atoms[name], X.AnyPropertyType)
        return prop.value if prop is not None else ()

    def _target(self, win, app, pid):
        from Xlib import X
        geom = win.get_geometry()
        root = geom.root
        attrs = win.get_attributes()
        if (attrs.map_state != X.IsViewable or attrs.override_redirect or win.get_wm_transient_for()
                or tuple(self._property(win, "_NET_WM_PID")) != (pid,)
                or not CLASSES[app].intersection(s.casefold() for s in win.get_wm_class() or ())):
            return None
        title = self._property(win, "_NET_WM_NAME") or win.get_wm_name() or ""
        if isinstance(title, bytes):
            title = title.decode("utf-8", "replace")
        if not MAIN_TITLES[app].fullmatch(COUNT.sub("", title.strip())):
            return None
        info = self._display.display.info
        screen = next(s for s in info.roots if s.root.id == root.id)
        if (info.image_byte_order != X.LSBFirst or geom.depth not in (24, 32)
                or not any(f.depth == geom.depth and f.bits_per_pixel == 32 for f in info.pixmap_formats)
                or not any(v.visual_id == attrs.visual and v.visual_class == X.TrueColor
                           and (v.red_mask, v.green_mask, v.blue_mask) == (0xff0000, 0xff00, 0xff)
                           for d in screen.allowed_depths if d.depth == geom.depth for v in d.visuals)):
            return None
        origin = root.translate_coords(win, 0, 0)
        bounds = (origin.x, origin.y, geom.width, geom.height)
        desktop = root.get_geometry()
        active = tuple(self._property(root, "_NET_ACTIVE_WINDOW")) == (win.id,)
        return root, bounds, (0, 0, desktop.width, desktop.height), title, active, geom.border_width

    def _unredirect(self, app):
        # The two clients share one display. Free only the surface we own.
        from Xlib import error
        from Xlib.ext import composite
        win = self._redirected.pop(app, None)
        if win:
            win.composite_unredirect_window(composite.RedirectAutomatic, onerror=error.CatchError())
            self._display.flush()

    def _backing(self, win, bounds, border, app):
        """Only called after checking both the main window and its mounted rows."""
        from Xlib import error
        if not self._display.has_extension("Composite"):
            return None
        self._display.composite_query_version()
        errors = error.CatchError()
        pixmap = win.composite_name_window_pixmap(onerror=errors)
        self._display.sync()
        if errors.get_error():
            # BadMatch is ordinary on an uncomposited Openbox desktop.
            pixmap.display.free_resource_id(pixmap.id)
            if isinstance(errors.get_error(), error.BadMatch) and app not in self._redirected:
                # The list can be behind its sibling or left of x=0. Ask
                # X to maintain just this client's pixels; automatic mode
                # preserves normal display, stacking, focus and input.
                from Xlib.ext import composite
                redirect = error.CatchError()
                win.composite_redirect_window(composite.RedirectAutomatic, onerror=redirect)
                self._display.sync()
                if not redirect.get_error():
                    self._redirected[app] = win
                    # Do not sample the initial surface during allocation.
                    # Allow the client to repaint on its own event loop.
            return None
        geom = pixmap.get_geometry()
        if (geom.width, geom.height) != (bounds[2] + 2 * border, bounds[3] + 2 * border):
            pixmap.free()
            return None
        return pixmap

    @staticmethod
    def _obstructions(win, root):
        # Examine the window manager's frame and any override-redirect popups,
        # which are missing from _NET_CLIENT_LIST_STACKING. Never read pixels
        # from an occluded drawable (XGetImage leaves those pixels undefined).
        from Xlib import X
        frame = win
        for _ in range(8):
            parent = frame.query_tree().parent
            if parent == root:
                break
            frame = parent
        else:
            return None
        stack = root.query_tree().children
        above = stack[stack.index(frame) + 1:]
        if len(above) > 48:
            return None
        obstacles = []
        for other in above:
            attributes = other.get_attributes()
            if attributes.map_state != X.IsViewable or attributes.win_class == X.InputOnly:
                continue
            g = other.get_geometry()
            obstacles.append((g.x, g.y, g.width + 2 * g.border_width, g.height + 2 * g.border_width))
        return obstacles

    @staticmethod
    def _visible(rect, obstacles):
        if obstacles is None:
            return False
        x, y, w, h = rect
        return not any(a < x + w and a + width > x and b < y + h and b + height > y
                       for a, b, width, height in obstacles)

    def _batch(self, candidates, now, version, active):
        # Remember even failed reads, or a blank/unverifiable first page can
        # permanently starve later rows. Keep part of the budget for updates.
        missing, due = [], []
        # A slot is useful for scheduling only. Never use it on its own to
        # identify someone or return an image after a list reorder.
        for identity in sorted(candidates, key=lambda key: self._attempts.get(key[:4], 0)):
            retry = self._retry.get(identity)
            if retry and retry[0] > now and retry[2:] == (version, active):
                continue
            (due if identity in self._cache else missing).append(identity)
        chosen = missing[:_BATCH - min(_BATCH // 3, len(due))]
        chosen += due[:_BATCH - len(chosen)]
        for identity in chosen:
            slot = identity[:4]
            self._round += 1
            self._attempts.pop(slot, None)
            self._attempts[slot] = self._round
            # A late paint gets a fast second look. Persistently blank or
            # covered cells should not consume every poll's X11/AT-SPI budget.
            previous = self._retry.pop(identity, None)
            delay = min(3.0, previous[1] * 2) if previous and previous[2:] == (version, active) else .25
            self._retry[identity] = (now + delay, delay, version, active)
        while len(self._attempts) > 192:
            del self._attempts[next(iter(self._attempts))]
        while len(self._retry) > 192:
            del self._retry[next(iter(self._retry))]
        return {i: candidates[i] for i in chosen}

    def _remember(self, identity, now, data, version, pixels):
        previous = self._cache.pop(identity, None)
        if previous and previous[1] == data and previous[2] == version:
            self._stable[identity] = min(3, self._stable.get(identity, 0) + 1)
        else:
            self._stable.pop(identity, None)
        self._warm.pop(identity, None)
        self._cache[identity] = (now, data, version, pixels)
        while len(self._cache) > 96:
            key = next(iter(self._cache))
            self._stable.pop(key, None)
            self._warm[key] = self._cache.pop(key)[:3]
        while len(self._warm) > 192:
            del self._warm[next(iter(self._warm))]

    def _fresh(self, identity, cached, version, now, foreground):
        if cached[2] != version:
            return False
        # New or changing pictures keep the fast cadence. Stable pictures
        # verified repeatedly need fewer X11 reads, especially in the back.
        backoff = self._stable.get(identity, 0) * (2 if foreground else 5)
        return now - cached[0] < _RECHECK + backoff

    def augment(self, app, pid, xid, rows, list_rect, *, verify=None, foreground=True):
        self.retry_missing = False
        listing = _box(list_rect)
        if not listing or app not in CLASSES or not pid or not xid:
            return {}
        result, pending = {}, {}
        try:
            from Xlib import X, display
            if app in self._redirected and self._redirected[app].id != xid:
                self._unredirect(app)
            with self._version_lock:
                version = self._version
            now = time.monotonic()
            for cache in (self._cache, self._warm):
                for identity, value in tuple(cache.items()):
                    if now - value[0] >= _KEEP:
                        del cache[identity]
                        self._stable.pop(identity, None)
            keys = Counter(row.get("key") for row in rows)
            painted = _painted_cells(app, rows, listing) if verify else set()
            columns = _qq_icon_columns(rows, listing) if verify and app == "qq" else {}
            for row in rows:
                key = row.get("key")
                if not key or keys[key] != 1:
                    continue
                data = parse_row(app, row)
                if not data:
                    continue
                # Qt and Chromium can both recycle a path for a different chat.
                # An unrelated arrival changes the total size for every row.
                # Keep the actual slot, position and full conversation fingerprint.
                identity = (app, pid, xid, key, data["title"], data["preview"], data["time"],
                            row.get("position"))
                cached = self._cache.get(identity) or self._warm.get(identity)
                if cached:
                    # Keep the last verified image during short occlusions and
                    # while a fresh avatar is still being decoded by the app.
                    result[key] = cached[1]
                    if self._fresh(identity, cached, version, now, foreground):
                        continue
                if row.get("showing") is not False and (verify or row.get("avatar_rect")):
                    rect = _avatar(row, listing, painted=key in painted)
                    if (not rect and columns and row.get("qq_contact") and row.get("showing")
                            and row.get("avatar_rect") is None and _box(row.get("rect"))
                            and _inside(row["rect"], listing)):
                        x, y, w, h = row["rect"]
                        offset = columns.get((x, w, h))
                        if offset:
                            dx, dy, iw, ih = offset
                            rect = _avatar({**row, "avatar_rect": (x + dx, y + dy, iw, ih)}, listing)
                    if rect:
                        pending[identity] = (rect, row)
            if not pending:
                return result
            if self._display is None:
                self._display = display.Display()
            win = self._display.create_resource_object("window", int(xid))
            target = self._target(win, app, pid)
            if not target:
                return result
            root, bounds, desktop, _, active, border = target
            if (not _inside(listing, bounds) or listing[0] + listing[2] > bounds[0] + 0.7 * bounds[2]
                    or (not active and not verify)):
                return result
            missing = {i for i in pending if i[3] not in result}
            pending = self._batch(pending, now, version, active)
            if not pending:
                return result
            # A cached window ID alone is insufficient to start redirection.
            # Confirm the mounted rows before touching any backing surface.
            if missing:
                self.retry_missing = any(self._retry.get(i, (0, 0))[1] <= .5 for i in missing)
            if verify:
                live = verify([row for _, row in pending.values()])
                pending = {i: pair for i, pair in pending.items() if i[3] in live}
                if not pending:
                    return result
            obstacles = self._obstructions(win, root) if active else None
            direct = {i for i, (rect, _) in pending.items()
                      if _inside(rect, desktop) and self._visible(rect, obstacles)}
            pixmap = None
            if verify and len(direct) < len(pending):
                # Never fall back to visible screen pixels for covered rows.
                # A window-specific backing can work even under a popup.
                try:
                    pixmap = self._backing(win, bounds, border, app)
                except Exception:
                    pass  # Other, unobstructed rows remain readable.
            fresh = {}
            try:
                pending = {i: pair for i, pair in pending.items() if i in direct or pixmap}
                for identity, (rect, row) in pending.items():
                    surface, offset = (win, 0) if identity in direct else (pixmap, border)
                    x, y, w, h = rect
                    image = surface.get_image(x - bounds[0] + offset, y - bounds[1] + offset,
                                              w, h, X.ZPixmap, 0xffffffff)
                    if not image:
                        continue
                    pixels = (w, h, image.data)
                    cached = self._cache.get(identity)
                    if cached and cached[3] == pixels:
                        fresh[identity] = cached[1], pixels
                    # An explicit QQ avatar container exists even before
                    # Chromium has painted it. Never commit a flat placeholder.
                    elif (app != "qq" and row.get("avatar_rect")) or _looks_painted(image.data, w, h):
                        fresh[identity] = _png(image, w, h), pixels
            finally:
                if pixmap:
                    pixmap.free()
            if fresh and self._target(win, app, pid) == target:
                if direct:
                    after = self._obstructions(win, root)
                    fresh = {i: data for i, data in fresh.items()
                             if i not in direct or self._visible(pending[i][0], after)}
                if not fresh:
                    return result
                live = verify([pending[i][1] for i in fresh]) if verify else set(keys)
                for identity, (data, pixels) in fresh.items():
                    if data and identity[3] in live:
                        self._retry.pop(identity, None)
                        result[identity[3]] = data
                        self._remember(identity, now, data, version, pixels)
            if self.retry_missing and all(i[3] in result for i in missing):
                self.retry_missing = False
            if (app in self._redirected and active and _inside(listing, desktop)
                    and self._visible(listing, obstacles)):
                self._unredirect(app)
            return result
        except Exception:
            # A transient X11 failure must not erase both clients' verified
            # pictures. They still expire and require an exact identity match.
            self.release_display()
            return result
