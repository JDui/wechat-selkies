"""Decode conversation-list accessibility labels without consulting message history."""

import re
from datetime import datetime, timedelta


_CLOCK = re.compile(
    r"(?:(.+?)(?:\s+|(?<=[天日一二三四五六])))??(凌晨|早上|上午|中午|下午|晚上|AM|PM)?\s*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?", re.I,
)
_RELATIVE = {"今天": 0, "today": 0, "昨天": 1, "yesterday": 1, "前天": 2}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MUTED = re.compile(
    r"(?:已开启)?(?:消息)?免打扰(?:已开启|模式)?|(?:已)?静音|(?:消息)?通知已关闭|"
    r"muted|notifications (?:off|muted)|do not disturb|dnd", re.I,
)


def muted_label(value):
    return bool(_MUTED.fullmatch(str(value or "").strip(" []【】")))

_PINNED = re.compile(
    r"(?:已)?置顶(?:聊天|会话)?|(?:聊天|会话)已置顶|pinned(?: chat| conversation| to top)?", re.I,
)
_BADGE = re.compile(
    r"(\d{1,6})\+?\s*(?:条\s*(?:未读(?:消息)?|新?消息)|(?:new|unread)(?: messages?)?)"
    r"|(?:未读(?:消息)?|unread)\s*[:：]?\s*(\d{1,6})\+?(?:\s*条)?", re.I,
)
_PREFIX = re.compile(r"^[\[【](\d{1,6})\+?\s*条(?:未读(?:消息)?|新?消息)?[\]】]\s*")


def _day(text, today):
    text = text.casefold().strip()
    if not text:
        return today
    if text in _RELATIVE:
        return today - timedelta(days=_RELATIVE[text])
    week = re.fullmatch(r"(上)?(?:星期|周|礼拜)([一二三四五六日天])", text)
    if week:
        weekday = "一二三四五六日".index(week[2].replace("天", "日"))
        if week[1]:
            return today - timedelta(days=today.weekday() + 7 - weekday)
    else:
        weekday = next((i for i, name in enumerate(_WEEKDAYS)
                        if text.rstrip(".") in (name, name[:3])), None)
    if weekday is not None:
        return today - timedelta(days=(today.weekday() - weekday) % 7)
    match = re.fullmatch(r"(?:(\d{4}|\d{2})[-./年])?(\d{1,2})[-./月](\d{1,2})日?", text)
    if not match:
        return None
    year, month, day = match[1], int(match[2]), int(match[3])
    # A month/day shown in January can refer to last December.
    if year:
        year = int(year) + (2000 if len(year) == 2 else 0)
    else:
        year = today.year - int((month, day) > (today.month, today.day))
    return today.replace(year=year, month=month, day=day)


def _timestamp(text, now):
    """Return the local start of the displayed unit, preserving its precision."""
    if not text or len(text) > 48:
        return None
    text = text.replace("：", ":")
    clock = _CLOCK.fullmatch(text)
    try:
        hour = minute = second = 0
        precision = "day"
        if clock:
            text, prefix, hours, minutes, seconds, suffix = clock.groups()
            hour, minute, second = int(hours), int(minutes), int(seconds or 0)
            if prefix and suffix:
                return None
            period = (prefix or suffix or "").lower()
            if period:
                if not 1 <= hour <= 12:
                    return None
                hour %= 12
                if period in ("pm", "下午", "晚上") or (period == "中午" and hour <= 4):
                    hour += 12
            precision = "second" if seconds else "minute"
        day = _day(text or "", now.date())
        if day is None:
            return None
        dt = now.replace(year=day.year, month=day.month, day=day.day, hour=hour,
                         minute=minute, second=second, microsecond=0, fold=0)
        return int(dt.timestamp() * 1000), precision
    except (ValueError, OverflowError, OSError):
        return None


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _lines(text):
    return [part.strip() for part in re.split(r"[\r\n\t\u2028\u2029]", _text(text)) if part.strip()]


def _fields(row):
    # Qt usually puts the whole row in Name. Chromium often exposes both a
    # flattened accessible name and the same content as separate descendants.
    label = _lines(row.get("label"))
    parts = [line for part in row.get("parts") or [] for line in _lines(part)]
    if not parts:
        return label
    if len(label) > 1:
        # Some peers supply the preview and time in Name but the pin only
        # as a separate descendant. Don't duplicate the title or preview.
        return label + [p for p in parts if p not in label and (_PINNED.fullmatch(p.strip("[]【】")) or muted_label(p))]
    if not label:
        return parts
    if label[0] in parts:
        parts.remove(label[0])
    elif label[0].startswith(parts[0] + " "):
        return parts
    return label + parts


def _integer(value):
    try:
        return max(0, int(str(value).rstrip("+")))
    except (ValueError, TypeError):
        return 0


def parse_row(app, row, now=None):
    """Parse a single AT-SPI item. Identity always comes from the caller's key."""
    now = now or datetime.now()
    fields = _fields(row)
    title = _text(row.get("title"))
    header_time = ""
    if app == "qq" and not title and row.get("qq_header"):
        # On QQNT the first static child of item__info can be a timestamp.
        # Only reorder fields proven to belong to the header. A clock-like
        # preview must never displace a contact whose nickname is a date.
        header = [field for part in row["qq_header"] for field in _lines(part)]
        if len(header) >= 2:
            first, second = header[:2]
            if _timestamp(first, now) and not _timestamp(second, now):
                title, header_time = second, first
            else:
                title = first
                if _timestamp(second, now):
                    header_time = second
            # The accessible Name may concatenate the clock, title and
            # preview without delimiters. Prefer the actual child fields.
            fields = [field for part in row.get("parts", ()) for field in _lines(part)]
    if not title:
        for index, field in enumerate(fields):
            token = field.strip("[]【】")
            if not (_BADGE.fullmatch(token) or _MUTED.fullmatch(token)):
                title = fields.pop(index)
                break
    elif title in fields:
        fields.remove(title)
    if not title:
        return None

    muted, pinned, unread, content = False, False, 0, []
    for field in fields:
        token = field.strip("[]【】")
        badge = _BADGE.fullmatch(token)
        if _MUTED.fullmatch(token) and field != row.get("preview"):
            muted = True
        elif badge:
            unread = int(badge[1] or badge[2])
        elif _PINNED.fullmatch(token) and field != row.get("preview"):
            # Only a standalone status field counts. Never search the
            # conversation's name or the text of its latest message.
            pinned = True
        else:
            content.append(field)

    # Only whole fields are clock candidates. A preview such as "见面 10:30"
    # must never determine the order. WeChat puts time last, QQ often first.
    time = _text(row.get("time")) or header_time
    parsed = _timestamp(time, now)
    if time in content:
        content.remove(time)
    if not time and content:
        positions = (0, -1) if app == "qq" else (-1, 0)
        for pos in positions:
            parsed = _timestamp(content[pos], now)
            if parsed:
                time = content.pop(pos)
                break
    preview = " ".join(content)
    prefix = _PREFIX.match(preview)
    if prefix:
        unread = int(prefix[1])
        preview = preview[prefix.end():]
    if "preview" in row:
        preview = _text(row["preview"])
    if isinstance(row.get("pinned"), bool):
        pinned = row["pinned"]
    unread = _integer(row.get("unread", unread))
    # A dot is a lower bound, not an exact count. Keep the existing numeric
    # acknowledgement and sorting paths, but never present it as "1".
    dot = app == "qq" and row.get("unread_dot") and not unread and "unread" not in row

    updated_at, precision = parsed or (0, "unknown")
    explicit = _integer(row.get("updated_at"))
    if explicit:
        try:
            dt = datetime.fromtimestamp(explicit / 1000, now.tzinfo)
            updated_at, precision = explicit, "second"
            if not time:
                time = dt.strftime("%H:%M" if dt.date() == now.date() else "%Y/%m/%d")
        except (ValueError, OverflowError, OSError):
            pass
    return {
        "title": title, "preview": preview, "time": time, "updated_at": updated_at,
        "precision": precision, "unread": 1 if dot else unread,
        **({"unread_dot": True} if dot else {}),
        **({"unread_plus": True} if unread and row.get("unread_plus") else {}),
        "muted": row["muted"] if isinstance(row.get("muted"), bool) else muted, "pinned": pinned,
    }


# A name authorizes a read-only probe, never an activation by title. Some
# clients use a shorter caption on the destination than on the entry.
_COLLECTIONS = {
    "qq": (("群助手", "群聊助手", "群消息助手"), ("消息盒子",), ("订阅号", "订阅号消息")),
    "wechat": (("公众号", "公众号消息", "订阅号", "订阅号消息"),
               ("折叠的群聊", "折叠群聊", "已折叠的群聊", "折叠的聊天", "收纳的群聊"),
               ("服务号", "服务号消息")),
}
_COLLECTION_NAMES = {(app, name): names for app, sets in _COLLECTIONS.items() for names in sets for name in names}


def collection_names(app, title):
    names = _COLLECTION_NAMES.get((app, title))
    if names or not title.endswith((")", "）")):
        return names
    return _COLLECTION_NAMES.get((app, re.sub(r"\s*[（(]\d{1,6}[+＋]?[)）]$", "", title)))
