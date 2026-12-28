"""Run only under the integration job's private Xvfb and D-Bus session."""

import os
from pathlib import Path
import select
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "root/scripts"))
from aggregate_accessibility import AccessibleChats, _ROOT
from aggregate_groups import NativeGroup, find_surface


def fixture():
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("GdkX11", "3.0")
    from gi.repository import Atk, GdkX11, Gtk

    window = Gtk.Window(title="Aggregate test")
    window.set_default_size(960, 680)
    box = Gtk.Fixed()
    window.add(box)
    nav = Gtk.Button(label="Conversation")
    nav.set_size_request(240, 100)
    box.put(nav, 0, 40)
    heading = Gtk.Label(label="普通会话")
    heading.get_accessible().set_role(Atk.Role.HEADING)
    box.put(heading, 270, 40)
    def show_members(_button):
        heading.set_text("群助手（3）")
        members = Gtk.ListBox()
        members.get_accessible().set_name("群助手")
        members.set_size_request(450, 280)
        for title in ("测试甲", "测试乙", "测试丙"):
            row = Gtk.ListBoxRow()
            row.add(Gtk.Label(label=title))
            row.get_accessible().set_name(title + "\n预览\n10:20")
            members.add(row)
        box.put(members, 270, 90)
        members.show_all()
    nav.connect("clicked", show_members)
    search = Gtk.Entry()
    search.set_size_request(240, 32)
    box.put(search, 0, 0)
    composer = Gtk.TextView()
    composer.set_size_request(680, 144)
    box.put(composer, 270, 520)
    search.connect("changed", lambda _: print("search", flush=True))
    composer.get_buffer().connect("changed", lambda _: print("editor", flush=True))
    window.show_all()
    search.grab_focus()
    print(GdkX11.X11Window.get_xid(window.get_window()), flush=True)
    Gtk.main()


def read_line(child):
    if not select.select([child.stdout], [], [], 5)[0]:
        raise TimeoutError("No response from the GTK window")
    return child.stdout.readline().strip()


def check(app, child):
    window = str(int(read_line(child)))
    subprocess.run(["xdotool", "windowfocus", "--sync", window], timeout=3, check=True)
    reader = AccessibleChats()
    tree = reader._tree(5)
    while not tree.attach(child.pid):
        time.sleep(.03)
    frame, = tree.children(_ROOT)
    box, = tree.children(frame)
    views = tree.children(box)
    nav = next(p for p in views if tree.role(p) in {"push button", "button"})
    search = next(p for p in views if tree.rect(p)[0] < 250 and p != nav)
    while not tree.state(search) & (1 << 12):
        time.sleep(.01)
    tree.focus_composer(app, nav, frame, lambda: False)
    assert tree.state(search) & (1 << 12), "lost focus on stale selection"
    start = time.monotonic()
    tree.deadline = start + .085
    tree.call_limit_ms = 35
    tree.focus_composer(app, nav, frame, lambda: True)
    elapsed = (time.monotonic() - start) * 1000
    if subprocess.check_output(["xdotool", "getwindowfocus"], text=True).strip() != window:
        raise RuntimeError("Unexpected foreground window in isolated display")
    subprocess.run(["xdotool", "key", "a"], timeout=3, check=True)
    target = read_line(child)
    assert target == "editor", (app, target, tree.role(box), [tree.role(p) for p in views])
    print(f"{app} GTK editor received first key after AT-SPI focus in {elapsed:.1f} ms", flush=True)
    if app == "qq":
        tree.deadline = time.monotonic() + 2
        tree.call_limit_ms = 250
        left, _, width, _ = tree.rect(nav)
        assert tree.qq_page_visible(nav, frame, left + width, "群助手") is False
        subprocess.run(["xdotool", "mousemove", "--window", window, "120", "70", "click", "1"],
                       timeout=3, check=True)
        while not tree.qq_page_visible(nav, frame, left + width, "群助手"):
            if time.monotonic() >= tree.deadline:
                raise AssertionError("The GTK category heading was not visible on AT-SPI")
            time.sleep(.02)
        assert not tree.selected(box, nav), "the category test must not depend on row selection"
        print("QQ category heading verified over AT-SPI without a selected row", flush=True)
        offset = left + width - tree.rect(frame)[0]
        names = ("群助手",)
        surface = find_surface(tree, frame, nav, offset, names)
        assert surface and not surface.left, "Expected a headed child list on the right"
        group = NativeGroup(reader, app, (child.pid, int(window)), {"id": "parent", "title": names[0]},
                            names, surface)
        data = group.read()
        assert data, "Lost the verified child list"
        group.update(data, width)
        assert [row["title"] for row in group.view["rows"]] == ["测试甲", "测试乙", "测试丙"]
        print("GTK group verified over AT-SPI with three child conversations", flush=True)


if __name__ == "__main__":
    if os.environ.get("AXI_AGGREGATE_NATIVE") != "1" or os.environ.get("DISPLAY") != ":96":
        raise SystemExit("Requires the isolated integration display")
    if "--fixture" in sys.argv:
        fixture()
    else:
        for platform in ("wechat", "qq"):
            with subprocess.Popen([sys.executable, __file__, "--fixture"],
                                  stdout=subprocess.PIPE, text=True) as widget:
                try:
                    check(platform, widget)
                finally:
                    widget.terminate()
