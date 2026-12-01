"""DisplayUI -- the GTK4 mode picker.

gtk4-layer-shell is not installed on this system, so this is an ordinary
toplevel that asks Hyprland to float, centre and pin it via a runtime
`hl.window_rule` (applied through `eval`, so nothing is written to disk).
"""

from __future__ import annotations

import math
import os
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import hypr  # noqa: E402
from .mode_manager import (  # noqa: E402
    DUPLICATE,
    EXTEND,
    MODE_BLURBS,
    MODE_TITLES,
    MODES,
    PC_ONLY,
    POSITIONS,
    SECOND_ONLY,
    DisplayModeManager,
)
from .rollback import ApplyFailed  # noqa: E402

APP_ID = "dev.winp.projection"

CSS = b"""
window.winp {
  background-color: #1c1c1e;
  color: #f2f2f7;
}
.winp-root {
  background-color: #1c1c1e;
  border-radius: 16px;
  border: 1px solid #333338;
  padding: 18px;
}
.winp-title {
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.2px;
}
.winp-subtitle {
  font-size: 11px;
  color: #98989f;
}
.winp-card {
  background-color: #2c2c2e;
  border: 1px solid #38383c;
  border-radius: 12px;
  padding: 10px 12px;
  transition: background-color 120ms ease-out, border-color 120ms ease-out;
}
.winp-card:hover { background-color: #343438; }
.winp-card.selected {
  background-color: #0a3f6e;
  border-color: #3b9dff;
}
.winp-card.active { border-color: #3b9dff; }
.winp-card.disabled { background-color: #232326; border-color: #2c2c30; }
.winp-card-title { font-size: 13px; font-weight: 600; }
.winp-card-sub { font-size: 10px; color: #98989f; }
.winp-card.disabled .winp-card-title,
.winp-card.disabled .winp-card-sub { color: #6a6a70; }
.winp-badge {
  font-size: 9px;
  font-weight: 700;
  color: #9fd0ff;
  background-color: rgba(59,157,255,0.16);
  border-radius: 999px;
  padding: 2px 8px;
}
.winp-monitors {
  background-color: #232326;
  border: 1px solid #2f2f33;
  border-radius: 10px;
  padding: 8px 10px;
}
.winp-mon-name { font-size: 11px; font-weight: 600; }
.winp-mon-detail { font-size: 10px; color: #98989f; font-family: monospace; }
.winp-status { font-size: 10px; color: #98989f; }
.winp-status.error { color: #ff6b6b; }
.winp-status.ok { color: #6ee7a8; }
.winp-foot button {
  background: #2c2c2e;
  border: 1px solid #38383c;
  border-radius: 8px;
  color: #d8d8dd;
  font-size: 10px;
  padding: 3px 10px;
  min-height: 0;
}
.winp-foot button:hover { background: #343438; }
.winp-pos { font-size: 10px; color: #98989f; }
"""

# Pictogram layout per mode: (left screen lit, right screen lit, joined)
GLYPHS = {
    PC_ONLY: (True, False, False),
    DUPLICATE: (True, True, False),
    EXTEND: (True, True, True),
    SECOND_ONLY: (False, True, False),
}


def _rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


class ModeIcon(Gtk.DrawingArea):
    """Two-monitor pictogram drawn with Cairo, mirroring the Windows glyphs."""

    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode
        self.set_content_width(46)
        self.set_content_height(30)
        self.set_draw_func(self._draw)

    def _draw(self, _area, cr, width, height, *_):
        left_on, right_on, joined = GLYPHS[self.mode]
        pad = 2.0
        gap = 2.0 if joined else 5.0
        sw = (width - 2 * pad - gap) / 2
        sh = sw * 0.62
        top = (height - sh) / 2 - 2

        for index, lit in enumerate((left_on, right_on)):
            x = pad + index * (sw + gap)
            _rounded(cr, x, top, sw, sh, 2.5)
            if lit:
                cr.set_source_rgb(0.35, 0.68, 1.0)
                cr.fill_preserve()
                cr.set_source_rgb(0.55, 0.80, 1.0)
            else:
                cr.set_source_rgb(0.20, 0.20, 0.22)
                cr.fill_preserve()
                cr.set_source_rgb(0.38, 0.38, 0.42)
            cr.set_line_width(1.0)
            cr.stroke()

            # Stand
            cr.set_source_rgb(*((0.45, 0.72, 1.0) if lit else (0.33, 0.33, 0.37)))
            cr.rectangle(x + sw / 2 - 3, top + sh, 6, 2.5)
            cr.fill()


class ModeCard(Gtk.Button):
    """One selectable display mode."""

    def __init__(self, mode: str, on_activate) -> None:
        super().__init__()
        self.mode = mode
        self.reason = ""
        self.set_has_frame(False)
        self.add_css_class("winp-card")
        self.connect("clicked", lambda *_: on_activate(self.mode))

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.append(ModeIcon(mode))

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text.set_hexpand(True)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.title = Gtk.Label(label=MODE_TITLES[mode], xalign=0)
        self.title.add_css_class("winp-card-title")
        title_row.append(self.title)
        self.badge = Gtk.Label(label="CURRENT")
        self.badge.add_css_class("winp-badge")
        self.badge.set_visible(False)
        title_row.append(self.badge)
        text.append(title_row)

        self.sub = Gtk.Label(label=MODE_BLURBS[mode], xalign=0)
        self.sub.add_css_class("winp-card-sub")
        self.sub.set_wrap(True)
        self.sub.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        text.append(self.sub)
        row.append(text)

        self.key_hint = Gtk.Label(label="")
        self.key_hint.add_css_class("winp-card-sub")
        row.append(self.key_hint)

        self.set_child(row)

    def set_selected(self, selected: bool) -> None:
        if selected:
            self.add_css_class("selected")
        else:
            self.remove_css_class("selected")

    def set_active_mode(self, active: bool) -> None:
        self.badge.set_visible(active)
        if active:
            self.add_css_class("active")
        else:
            self.remove_css_class("active")

    def set_blocked(self, reason: str) -> None:
        self.reason = reason
        self.set_sensitive(not reason)
        if reason:
            self.add_css_class("disabled")
            self.sub.set_text(reason)
        else:
            self.remove_css_class("disabled")
            self.sub.set_text(MODE_BLURBS[self.mode])


class DisplayWindow(Gtk.ApplicationWindow):
    def __init__(self, app, manager: DisplayModeManager) -> None:
        super().__init__(application=app, title="Project")
        self.manager = manager
        self.busy = False
        self.selected = 0
        self.position = manager.memory.extend_position

        self.add_css_class("winp")
        # -1 height: let GTK size the window to its content so the panel
        # shrinks and grows with the number of monitors listed.
        self.set_default_size(380, -1)
        self.set_resizable(False)
        self.set_decorated(False)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.add_css_class("winp-root")
        self.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label="Project", xalign=0)
        title.add_css_class("winp-title")
        header.append(title)
        self.header_sub = Gtk.Label(label="", xalign=0)
        self.header_sub.add_css_class("winp-subtitle")
        header.append(self.header_sub)
        root.append(header)

        self.cards: list[ModeCard] = []
        card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for index, mode in enumerate(MODES):
            card = ModeCard(mode, self.activate_mode)
            card.key_hint.set_text(str(index + 1))
            self.cards.append(card)
            card_box.append(card)
        root.append(card_box)

        self.pos_label = Gtk.Label(label="", xalign=0)
        self.pos_label.add_css_class("winp-pos")
        root.append(self.pos_label)

        self.monitor_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.monitor_box.add_css_class("winp-monitors")
        root.append(self.monitor_box)

        self.status = Gtk.Label(label="", xalign=0)
        self.status.add_css_class("winp-status")
        self.status.set_wrap(True)
        root.append(self.status)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        foot.add_css_class("winp-foot")
        restore = Gtk.Button(label="Restore previous")
        restore.connect("clicked", lambda *_: self.restore_previous())
        foot.append(restore)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        foot.append(spacer)
        hint = Gtk.Label(label="↑↓ select · ←→ position · Enter apply · Esc close")
        hint.add_css_class("winp-status")
        foot.append(hint)
        root.append(foot)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)

        self.refresh()

    # ---- data ---------------------------------------------------------

    def refresh(self) -> None:
        try:
            state = self.manager.read()
        except hypr.HyprError as exc:
            self.set_status(f"Could not read monitors: {exc}", "error")
            return

        self.state = state
        current = self.manager.current_mode(state)
        blocked = self.manager.available_modes(state)

        count = len(state.monitors)
        live = len(state.enabled)
        self.header_sub.set_text(
            f"{count} display{'s' if count != 1 else ''} detected · {live} active"
        )

        for index, card in enumerate(self.cards):
            card.set_blocked(blocked.get(card.mode, ""))
            card.set_active_mode(card.mode == current)
            card.set_selected(index == self.selected)

        # Start on the active mode, or the first selectable one.
        if current and not getattr(self, "_initialised", False):
            for index, card in enumerate(self.cards):
                if card.mode == current:
                    self.select(index)
                    break
            self._initialised = True

        self.update_position_label()
        self.populate_monitors(state)

    def populate_monitors(self, state) -> None:
        child = self.monitor_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.monitor_box.remove(child)
            child = nxt

        if not state.monitors:
            empty = Gtk.Label(label="No displays reported by the compositor.", xalign=0)
            empty.add_css_class("winp-mon-detail")
            self.monitor_box.append(empty)
            return

        for mon in state.monitors:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            kind = "internal" if mon.is_internal else "external"
            name = Gtk.Label(label=f"{mon.label}", xalign=0)
            name.add_css_class("winp-mon-name")
            name.set_hexpand(True)
            name.set_ellipsize(Pango.EllipsizeMode.END)
            row.append(name)

            if mon.disabled:
                detail = f"{mon.name} · off"
            else:
                mirror = (
                    f" · mirror of {mon.mirror_of}"
                    if mon.mirror_of not in ("", "none")
                    else ""
                )
                scale = f" · {mon.scale:g}x" if mon.scale != 1 else ""
                detail = (
                    f"{mon.name} · {mon.pretty_mode()}"
                    f" · {mon.x},{mon.y}{scale}{mirror}"
                )
            label = Gtk.Label(label=detail, xalign=1)
            label.add_css_class("winp-mon-detail")
            label.set_tooltip_text(f"{kind} · {mon.description or mon.name}")
            row.append(label)
            self.monitor_box.append(row)

    def update_position_label(self) -> None:
        selected_mode = self.cards[self.selected].mode if self.cards else None
        if selected_mode == EXTEND:
            self.pos_label.set_visible(True)
            options = " ".join(
                f"[{p}]" if p == self.position else p for p in POSITIONS
            )
            self.pos_label.set_text(f"Second screen position:  {options}")
        else:
            self.pos_label.set_visible(False)

    def set_status(self, text: str, kind: str = "") -> None:
        for cls in ("error", "ok"):
            self.status.remove_css_class(cls)
        if kind:
            self.status.add_css_class(kind)
        self.status.set_text(text)

    # ---- interaction --------------------------------------------------

    def select(self, index: int) -> None:
        self.selected = index % len(self.cards)
        for i, card in enumerate(self.cards):
            card.set_selected(i == self.selected)
        self.cards[self.selected].grab_focus()
        self.update_position_label()

    def move_selection(self, delta: int) -> None:
        index = self.selected
        for _ in range(len(self.cards)):
            index = (index + delta) % len(self.cards)
            if self.cards[index].get_sensitive():
                self.select(index)
                return

    def cycle_position(self, delta: int) -> None:
        idx = (POSITIONS.index(self.position) + delta) % len(POSITIONS)
        self.position = POSITIONS[idx]
        self.update_position_label()

    def on_key(self, _ctrl, keyval, _code, _mods) -> bool:
        if self.busy:
            return True
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_q):
            self.close()
            return True
        if keyval in (Gdk.KEY_Down, Gdk.KEY_Tab, Gdk.KEY_j):
            self.move_selection(1)
            return True
        if keyval in (Gdk.KEY_Up, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_k):
            self.move_selection(-1)
            return True
        if keyval in (Gdk.KEY_Right, Gdk.KEY_l):
            if self.cards[self.selected].mode == EXTEND:
                self.cycle_position(1)
            else:
                self.move_selection(1)
            return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_h):
            if self.cards[self.selected].mode == EXTEND:
                self.cycle_position(-1)
            else:
                self.move_selection(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.activate_mode(self.cards[self.selected].mode)
            return True
        if keyval in (Gdk.KEY_r, Gdk.KEY_BackSpace):
            self.restore_previous()
            return True
        for offset, key in enumerate(
            (Gdk.KEY_1, Gdk.KEY_2, Gdk.KEY_3, Gdk.KEY_4)
        ):
            if keyval == key:
                card = self.cards[offset]
                if card.get_sensitive():
                    self.select(offset)
                    self.activate_mode(card.mode)
                return True
        return False

    # ---- actions ------------------------------------------------------

    def activate_mode(self, mode: str) -> None:
        if self.busy:
            return
        card = next(c for c in self.cards if c.mode == mode)
        if card.reason:
            self.set_status(card.reason, "error")
            return
        self.run_async(
            lambda: self.manager.apply(mode, self.position),
            f"Applying {MODE_TITLES[mode]}…",
        )

    def restore_previous(self) -> None:
        if self.busy:
            return
        self.run_async(self.manager.restore_previous, "Restoring previous layout…")

    def run_async(self, work, pending: str) -> None:
        """Run a compositor change off the main loop.

        Applying a layout sleeps while the modeset settles, which would
        otherwise freeze the window mid-switch.
        """
        self.busy = True
        self.set_status(pending)

        def worker():
            try:
                summary = work()
                GLib.idle_add(self.on_done, True, summary)
            except (ApplyFailed, hypr.HyprError, ValueError) as exc:
                GLib.idle_add(self.on_done, False, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def on_done(self, ok: bool, message: str) -> bool:
        self.busy = False
        if ok:
            self.set_status(f"Applied — {message}", "ok")
            self.refresh()
            GLib.timeout_add(700, self.close)
        else:
            self.set_status(f"Failed, rolled back — {message}", "error")
            self.refresh()
        return False


class DisplayApp(Gtk.Application):
    def __init__(self, manager: DisplayModeManager) -> None:
        # NON_UNIQUE: a transient popup must not depend on a D-Bus name
        # handshake, which fails while a previous instance is still shutting
        # down. Duplicate launches are kept out by a lock file instead.
        super().__init__(
            application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE
        )
        self.manager = manager
        self.window: DisplayWindow | None = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        _prefer_dark()
        apply_window_rules()

    def do_activate(self):
        if self.window is None:
            self.window = DisplayWindow(self, self.manager)
        self.window.present()


def _prefer_dark() -> None:
    """Ask for the dark variant without tripping the deprecation warning.

    GTK 4.24 renamed the setting; every colour the window uses is defined in
    CSS anyway, so this only affects stock widgets.
    """
    settings = Gtk.Settings.get_default()
    if settings is None:
        return
    for prop, value in (
        ("gtk-interface-color-scheme", 1),          # 1 == prefer dark
        ("gtk-application-prefer-dark-theme", True),
    ):
        try:
            settings.set_property(prop, value)
            return
        except TypeError:
            continue


def apply_window_rules() -> None:
    """Ask Hyprland to float/centre/pin our window.

    Registered at runtime through `eval`, so the user's rules.lua is untouched.
    `hyprctl keyword` cannot be used here: it is rejected under the Lua parser.
    """
    rule = (
        'hl.window_rule({ match = { class = "%s" }, float = true, '
        'center = true, pin = true, opaque = true })' % APP_ID
    )
    try:
        hypr.eval_lua(rule)
    except hypr.HyprError:
        # Cosmetic only -- a tiled window still works.
        try:
            hypr.eval_lua(
                'hl.window_rule({ match = { class = "%s" }, float = true, '
                "center = true })" % APP_ID
            )
        except hypr.HyprError:
            pass


def _single_instance():
    """Return a held lock, or None when a menu is already open."""
    import errno
    import fcntl

    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        handle = open(os.path.join(runtime, "winp-menu.lock"), "w")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            return None
        return None
    return handle


def run(manager: DisplayModeManager | None = None) -> int:
    lock = _single_instance()
    if lock is None:
        # Already open -- a second SUPER+P must not stack windows.
        return 0

    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Project")
    app = DisplayApp(manager or DisplayModeManager())
    try:
        return app.run([])
    finally:
        lock.close()
