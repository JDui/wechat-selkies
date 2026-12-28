"""Short-lived native chat index. Never use notification arrival or titles as IDs."""

from collections import Counter
from heapq import merge
import secrets
import time
from dataclasses import dataclass, field

from aggregate_labels import collection_names, parse_row


def identity(snapshot, app):
    return snapshot.get("pids", {}).get(app, 0), snapshot.get("xids", {}).get(app, 0)


def _coverage(kind, reason, read=0, total=None):
    # Deliberately no account-level "complete" state. Even a perfect sequence
    # of posinset values may be synthesized for one rendered viewport.
    return {"kind": kind, "reason": reason, "read": read, "total": total}


def signature(item):
    # A pin/unpin changes display order, not conversation identity. This must
    # stay identical to aggregate_paging.fingerprint for off-screen activation.
    return item["title"], item["preview"], item["time"]


@dataclass
class Source:
    identity: tuple
    status: str = "loading"
    width: int = 0
    rows: dict = field(default_factory=dict)
    selected: str = ""
    changed: dict = field(default_factory=dict)
    ordinals: dict = field(default_factory=dict)
    recycled: bool = False
    coverage: dict = field(default_factory=lambda: _coverage("loading", "pending"))
    page: dict = field(default_factory=dict)
    catalog: dict = field(default_factory=dict)
    catalog_positions: dict = field(default_factory=dict)
    expires: float = 0
    retry: float = 0
    last_fill: str = ""
    interrupted_at: float = 0
    receipts: dict = field(default_factory=dict)
    version: int = 0
    # A page may leave the previous conversation highlighted in the client.
    # This is only a hint for the next explicit open, never a selection.
    opened_page: str = ""

    def acknowledge(self, item):
        # Activation was verified against the live client. Keep the native
        # value for paging, sorting and detecting a new arrival in this minute.
        if item["unread"]:
            receipt = signature(item), item["unread"]
            if self.receipts.get(item["id"]) != receipt:
                self.receipts[item["id"]] = receipt
                self.version += 1

    def display_entries(self):
        if not self.receipts:
            return self.entries()
        visible, retained = [], {}
        for item in self.entries():
            token = item["id"]
            receipt = self.receipts.get(token)
            if receipt and signature(item) == receipt[0] and 0 < item["unread"] <= receipt[1]:
                retained[token] = receipt[0], item["unread"]
                item = {**item, "unread": 0}
            visible.append(item)
        # A native zero, a new preview, an increased count or a vanished row
        # retires the receipt. Do not change previously published snapshots.
        self.receipts = retained
        return visible

    def remember(self, app, rows, *, portraits=None):
        # Only retain display data. Paths and coordinates from other pages
        # have no meaning once a client has recycled its visible slots.
        existing = {signature(item): item for item in self.entries()}
        previous_positions = self.catalog_positions.copy()
        previous_positions.update((signature(item), self.ordinals[key][1])
                                  for key, item in self.rows.items())
        catalog = {}
        positions = {}
        for row in rows:
            data = parse_row(app, row)
            if not data:
                return False
            data["preview"] = data["preview"][:320]
            key = signature(data)
            if key in catalog:
                return False
            prior = existing.get(key)
            positions[key] = row.get("position")
            if prior:
                # A paging scan can omit decorative nodes. Reuse only a
                # previously verified picture with the exact same fingerprint
                # and ordinal. Never trust an image supplied by a row label.
                if prior.get("avatar") and previous_positions.get(key) == positions[key]:
                    data["avatar"] = prior["avatar"]
                if row.get("pinned") is None and prior.get("pinned"):
                    data["pinned"] = True
            # Only scanner-verified images from this successful walk can
            # replace a picture. A virtual slot by itself is not an identity.
            if portraits and (picture := portraits.get((key, positions[key]))):
                data["avatar"] = picture
            if collection_names(app, data["title"]):
                data["collection"] = True
            catalog[key] = {**data, "app": app, "supplemental": True,
                            "id": prior["id"] if prior else secrets.token_urlsafe(16)}
        visible = [signature(item) for item in self.rows.values()]
        if not visible or len(catalog) <= len(visible) or not self._matches(catalog, visible):
            return False
        self.catalog = catalog
        self.version += 1
        self.catalog_positions = positions
        self.expires = time.monotonic() + 180
        return True

    @staticmethod
    def _matches(catalog, visible):
        if not visible or visible[0] not in catalog:
            return False
        keys = list(catalog)
        start = keys.index(visible[0])
        return keys[start:start + len(visible)] == visible

    def entries(self):
        if not self.catalog:
            return self.rows.values()
        live = {signature(x): x for x in self.rows.values()}
        return [live.get(k, v) for k, v in self.catalog.items()]

    def summary(self):
        result = self.coverage.copy()
        if self.last_fill:
            result["backfill"] = self.last_fill
        if self.catalog:
            total = result["total"]
            result.update(read=len(self.catalog), found=len(self.catalog),
                          total=total if total and total >= len(self.catalog) else None,
                          kind="partial" if self.last_fill == "partial" else "unknown",
                          reason="observed_pages")
        return result

    def _refresh_block(self, visible):
        # A new message can change a preview or reorder the mounted rows
        # without invalidating hundreds of off-screen rows. Only splice a
        # block when several exact matches still identify the same range.
        if len(visible) < 2 or len(set(visible)) != len(visible):
            return False
        keys = list(self.catalog)
        # Pinning can reorder even a two-row viewport. An exact permutation
        # of a contiguous range is unambiguous, including same-name contacts.
        exact = set(visible)
        offsets = [i for i, key in enumerate(keys) if key in exact]
        if len(offsets) == len(visible) and offsets[-1] - offsets[0] + 1 == len(visible):
            keys[offsets[0]:offsets[-1] + 1] = visible
            self.catalog = {key: self.catalog[key] for key in keys}
            return True
        if len(visible) < 3:
            return False
        titles = {key[0] for key in visible}
        if len(titles) != len(visible):
            return False
        indices = [i for i, key in enumerate(keys) if key[0] in titles]
        if (len(indices) != len(visible) or indices[-1] - indices[0] + 1 != len(visible)
                or {keys[i][0] for i in indices} != titles
                or sum(key in self.catalog for key in visible) < max(2, len(visible) // 2)):
            return False
        # Reuse a historical ID only on a full fingerprint match. A changed
        # row gets its current mounted identity, never a title-only lookup.
        block = {}
        for key, item in zip(visible, self.rows.values()):
            block[key] = self.catalog.get(key) or {**item, "supplemental": True}
        if len({item["id"] for item in block.values()}) != len(block):
            return False
        start, end = indices[0], indices[-1] + 1
        self.catalog = {**{k: self.catalog[k] for k in keys[:start]}, **block,
                        **{k: self.catalog[k] for k in keys[end:]}}
        for key in keys[start:end]:
            if key not in block:
                self.catalog_positions.pop(key, None)
        return True

    def _reconcile_catalog(self, selected):
        if not self.catalog:
            return
        visible = [signature(item) for item in self.rows.values()]
        total = self.coverage["total"]
        if (time.monotonic() >= self.expires
                or (total and total > len(visible) and self.last_fill == "supplemented"
                    and total != len(self.catalog))
                or not (self._matches(self.catalog, visible) or self._refresh_block(visible))):
            self.catalog.clear()
            self.catalog_positions.clear()
            self.last_fill = ""
            self.retry = time.monotonic() + 2
            return
        remapped = {}
        for native, item in self.rows.items():
            key = signature(item)
            prior = self.catalog[key]
            old, new = item["id"], prior["id"]
            position = self.ordinals[native][1]
            if not item.get("avatar") and prior.get("avatar") and self.catalog_positions.get(key) == position:
                item["avatar"] = prior["avatar"]
            self.catalog_positions[key] = position
            if old != new:
                item["id"] = new
                remapped[old] = new
                self.changed.pop(old, None)
            self.catalog[key] = {**item, "supplemental": True}
        # Two same-name rows can trade native slots when one is pinned.
        # Resolve each original selection once, not transitively through a swap.
        selected[:] = [remapped.get(token, token) for token in selected]

    def _measure(self, scanned, status):
        count = len(self.rows)
        if status in {"unavailable", "no_list", "timeout"}:
            return _coverage("unavailable", status)
        totals = {n for n, _ in self.ordinals.values() if n}
        if scanned.get("declared"):
            totals.add(scanned["declared"])
        if len(totals) > 1:
            return _coverage("partial", "conflicting_totals", count)
        total = next(iter(totals), None)
        if total and total < count:
            return _coverage("partial", "invalid_total", count)
        if scanned.get("capped"):
            return _coverage("partial", "limit", count, total)
        if scanned.get("pending"):
            return _coverage("partial", "scanning", count, total)
        if total and total > count:
            return _coverage("partial", "missing", count, total)
        if self.recycled:
            return _coverage("partial", "recycled", count)
        if status == "partial":
            return _coverage("partial", "incomplete", count, total)
        positions = {position for _, position in self.ordinals.values() if position}
        if not total:
            if positions and max(positions) > count:
                return _coverage("partial", "position_gap", count)
            return _coverage("unknown", "no_total", count)
        if len(positions) != count or min(positions) != 1 or max(positions) != count:
            return _coverage("partial", "position_gap", count, total)
        if scanned.get("viewport_only"):
            return _coverage("unknown", "viewport", count)
        return _coverage("reported", "exposed_set", count, total)

    def replace(self, app, scanned, fallback_frame, avatars):
        # A transient remount can yield one empty or torn viewport. Keep
        # the last paint briefly. Every activation still validates live rows.
        if (self.rows and not scanned.get("rows") and self.page.get("handle")
                and (not scanned.get("handle") or scanned["handle"] == self.page["handle"])
                and (scanned["status"] == "timeout" or scanned.get("unstable"))):
            now = time.monotonic()
            self.interrupted_at = self.interrupted_at or now
            if now - self.interrupted_at < 1.6:
                return
        previous = self.rows, self.changed, self.catalog, len(self.catalog)
        self.interrupted_at = 0
        if self.page.get("handle") != scanned.get("handle"):
            self.receipts.clear()
            self.catalog.clear()
            self.catalog_positions.clear()
            self.retry, self.last_fill = 0, ""
            self.rows, self.changed, self.ordinals = {}, {}, {}
            self.recycled = False
        self.page = scanned if len(scanned.get("rows", ())) <= 48 else {"handle": scanned.get("handle")}
        status = scanned["status"]
        listing = scanned.get("list_rect")
        frame = scanned.get("frame_rect") or fallback_frame
        if listing and frame:
            # The list can start after the app's own vertical menu. Measure
            # its entire left pane, including that menu and any scroll bar.
            width = scanned.get("navigation_width") or listing[0] + listing[2] - frame[0]
            if 60 <= width <= frame[2] - 160 and listing[0] >= frame[0] - 2:
                self.width = width
            else:
                status = "partial"
        elif status in ("ready", "partial") and not self.width:
            status = "partial"
        if status in ("unavailable", "no_list"):
            self.width = 0
        parsed = {}
        ordinals = {}
        replaced = 0
        visited = set()
        selected = []
        order = scanned.get("order", ())
        # Resolve a tie in the same displayed minute using changes actually
        # observed in this session. Do not manufacture message timestamps.
        now = time.monotonic_ns()
        activity = {}
        for row in scanned.get("rows", ()):
            data = parse_row(app, row)
            key = row.get("key")
            visited.add(key)
            if not data or not key or key in parsed:
                status = "partial"
                continue
            old = self.rows.get(key, {})
            # A recycled accessible object may occupy the exact same slot.
            # Invalidate its old browser token before displaying a new title.
            size, position = row.get("set_size"), row.get("position")
            ordinals[key] = (size, position)
            old_position = self.ordinals.get(key, (None, None))[1]
            moved = position and old_position and position != old_position
            volatile = self.recycled or self.coverage["reason"] in {"viewport", "missing", "position_gap"}
            same = data["title"] == old.get("title") and not (volatile and moved)
            if old and not same:
                replaced += 1
            token = old["id"] if same else secrets.token_urlsafe(16)
            item = {**data, "id": token, "app": app}
            if not scanned.get("group") and collection_names(app, item["title"]):
                item["collection"] = True
            item["preview"] = item["preview"][:320]
            if data["precision"] in ("minute", "second"):
                if same and (item["preview"] != old["preview"] or item["unread"] > old["unread"]
                             or item["updated_at"] > old["updated_at"]):
                    activity[token] = now
                elif same:
                    activity[token] = self.changed.get(token, 0)
                elif self.rows and not order:
                    activity[token] = now
            avatar = avatars.get(key)
            if (not avatar and same and position == old_position
                    and signature(item) == signature(old)):
                avatar = old.get("avatar")
            if avatar:
                item["avatar"] = avatar
            if row.get("selected"):
                selected.append(token)
            if data["precision"] == "unknown":
                status = "partial"
            parsed[key] = item
        if order:
            # Drop removed nodes even when their page hasn't been rescanned.
            # Keep native order for ties. Nested Electron groups are read as
            # a whole and do not inherit a parent's stale list of children.
            merged = {}
            for key in order:
                item = parsed.get(key) if key in visited else self.rows.get(key)
                if item:
                    merged[key] = item if key in parsed else item.copy()
                    if key not in parsed:
                        activity[item["id"]] = self.changed.get(item["id"], 0)
                        ordinals[key] = self.ordinals.get(key, (None, None))
                else:
                    status = "partial"
            merged.update(parsed)
            parsed = merged
        if app in ("qq", "wechat") and self.rows and parsed and scanned.get("handle") and not scanned.get("unstable"):
            self._retain_portraits(parsed, ordinals, stable=not self.recycled and not replaced)
        self.changed = activity
        # When the same viewport's object slots all change identities on a
        # scroll, neither the slot count nor its computed setsize is global.
        if not parsed or self.rows.keys().isdisjoint(parsed):
            self.recycled = False
        elif replaced >= 2 and replaced * 2 >= len(parsed):
            self.recycled = True
        self.rows = parsed
        self.ordinals = ordinals
        self.coverage = self._measure(scanned, status)
        self.status = "partial" if self.coverage["kind"] == "partial" else status
        self._reconcile_catalog(selected)
        self.selected = selected[0] if len(selected) == 1 else ""
        old_rows, old_changes, old_catalog, old_count = previous
        if (old_catalog is not self.catalog or old_count != len(self.catalog)
                or self.rows != old_rows or self.changed != old_changes
                or tuple(self.rows) != tuple(old_rows)):
            self.version += 1
        elif not self.catalog:
            self.rows = old_rows

    def _retain_portraits(self, parsed, ordinals, *, stable):
        # A new message at the top of a virtual list can shift every slot.
        # Preserve only the picture, never a token or an activation binding.
        old_titles = Counter(row["title"] for row in self.entries())
        new_titles = Counter(row["title"] for row in parsed.values())
        keys, old_keys = list(parsed), list(self.rows)
        previous = {signature(row): i for i, row in enumerate(self.rows.values())}
        for i, key in enumerate(keys):
            row = parsed[key]
            if (row.get("avatar") or old_titles[row["title"]] != 1 or new_titles[row["title"]] != 1):
                continue
            j = previous.get(signature(row))
            if j is None:
                # A changed preview requires the same verified slot and ordinal.
                if (not stable or i >= len(old_keys) or old_keys[i] != key
                        or self.rows[key]["id"] != row["id"] or ordinals[key][1] != self.ordinals[key][1]):
                    continue
                j = i
            old = self.rows[old_keys[j]]
            if not old.get("avatar"):
                continue
            # A remount must keep an adjacent, distinct full fingerprint on
            # the same side. Never join isolated names or ambiguous contacts.
            for d in (-1, 1):
                if not (0 <= i + d < len(keys) and 0 <= j + d < len(old_keys)):
                    continue
                neighbour = parsed[keys[i + d]]
                if (signature(neighbour) == signature(self.rows[old_keys[j + d]])
                        and old_titles[neighbour["title"]] == new_titles[neighbour["title"]] == 1
                        and (keys[i + d] == old_keys[j + d] or signature(row) == signature(old))):
                    row["avatar"] = old["avatar"]
                    break


class ChatIndex:
    """Mutated exclusively under the session lock, not by the scan itself."""

    def __init__(self):
        self.sources = {}
        self._stamp = ()
        self._entries = []
        self._keys = {}

    def reconcile(self, snapshot):
        current = {}
        for app in snapshot["available"]:
            owner = identity(snapshot, app)
            source = self.sources.get(app)
            if not source or source.identity != owner:
                source = Source(owner)
            current[app] = source
        self.sources = current

    def width(self, app):
        return self.sources[app].width if app in self.sources else 0

    def _ordered(self):
        # A focus, coverage or layout change can reuse the immutable list.
        # Preserve native enumeration as a stable final tie-breaker. Moving
        # an item must not change pagination fingerprints or native order.
        stamp = tuple((app, source.identity, source.version, id(source), len(source.rows),
                       len(source.catalog)) for app, source in self.sources.items())
        if stamp == self._stamp:
            return self._entries
        entries = [item for source in self.sources.values() for item in source.display_entries()]
        keys = {item["id"]: (not item.get("pinned"), -item["updated_at"],
                             -self.sources[item["app"]].changed.get(item["id"], 0), i)
                for i, item in enumerate(entries)}
        # Merge changed sort keys into the existing order. On a large
        # reorder Timsort is faster than maintaining individual insertions.
        def key(item):
            return keys[item["id"]]
        if len(entries) >= 96 and self._entries:
            changed = [item for item in entries if self._keys.get(item["id"]) != key(item)]
            if len(changed) <= len(entries) // 8:
                stable = (entries[key(old)[-1]] for old in self._entries
                          if old["id"] in keys and self._keys[old["id"]] == key(old))
                entries = (list(merge(stable, sorted(changed, key=key), key=key))
                           if changed else list(stable))
            else:
                entries.sort(key=key)
        else:
            entries.sort(key=key)
        self._stamp, self._keys = stamp, keys
        if entries != self._entries:
            self._entries = entries
        return self._entries

    def view(self, active):
        entries = self._ordered()
        selected = self.sources[active].selected if active in self.sources else ""
        return {
            "conversations": entries, "active_conversation": selected,
            "sources": {app: self.sources[app].status if app in self.sources else "absent"
                        for app in ("wechat", "qq")},
            "coverage": {app: self.sources[app].summary() if app in self.sources else
                         _coverage("unavailable", "absent") for app in ("wechat", "qq")},
        }

    def lookup(self, token):
        for app, source in self.sources.items():
            for key, item in source.rows.items():
                if token == item["id"]:
                    return app, source, key, item
            for key, item in source.catalog.items():
                if token == item["id"]:
                    return app, source, key, item
        return None
