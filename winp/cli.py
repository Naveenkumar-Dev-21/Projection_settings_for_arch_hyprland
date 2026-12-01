"""Command line entry point."""

from __future__ import annotations

import argparse
import sys

from . import __version__, hypr
from .backup import ConfigurationBackup
from .detector import DisplayDetector
from .hotkey import DEFAULT_KEY, RELOCATE_TO, VARS_HOOK, HotkeyManager
from .mode_manager import MODE_TITLES, MODES, POSITIONS, DisplayModeManager
from .rollback import ApplyFailed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="winp",
        description="Windows-style display projection (SUPER+P) for Hyprland.",
    )
    parser.add_argument("--version", action="version", version=f"winp {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("menu", help="open the floating display mode selector (default)")
    sub.add_parser("status", help="print compositor and monitor information")
    sub.add_parser("doctor", help="check that this system is supported")

    for mode in MODES:
        mode_parser = sub.add_parser(mode, help=MODE_TITLES[mode].lower())
        if mode == "extend":
            mode_parser.add_argument(
                "--position",
                choices=POSITIONS,
                help="where the external screen sits (default: remembered)",
            )

    sub.add_parser("restore", help="restore the previous display configuration")
    hist = sub.add_parser("history", help="list saved configurations")
    hist.add_argument("-n", type=int, default=10, help="how many entries")

    sub.add_parser("watch", help="run the hotplug/disconnect watcher in the foreground")

    lid = sub.add_parser("lid-close", help="handle the lid being closed")
    lid.set_defaults(lid_closed=True)
    lid2 = sub.add_parser("lid-open", help="handle the lid being reopened")
    lid2.set_defaults(lid_closed=False)

    bind = sub.add_parser("bind", help=f"bind {DEFAULT_KEY} for this session only")
    bind.add_argument("--key", default=DEFAULT_KEY)

    install = sub.add_parser(
        "install-keybind", help="persist the keybind into your Hyprland user config"
    )
    install.add_argument("--key", default=DEFAULT_KEY)
    install.add_argument(
        "--yes", action="store_true", help="skip the confirmation prompt"
    )
    install.add_argument(
        "--dry-run", action="store_true", help="show what would be written"
    )
    install.add_argument(
        "--no-lid", action="store_true", help="skip the lid open/close handlers"
    )
    sub.add_parser("unbind", help="remove the persisted keybind block")

    return parser


def cmd_status() -> int:
    detector = DisplayDetector()
    manager = DisplayModeManager(detector)
    print(detector.describe_environment())
    state = detector.read()
    current = manager.current_mode(state)
    print(f"\nmode: {MODE_TITLES.get(current, 'custom/unknown')}")
    print(f"displays: {len(state.monitors)} ({len(state.enabled)} active)\n")
    for mon in state.monitors:
        kind = "internal" if mon.is_internal else "external"
        flags = []
        if mon.disabled:
            flags.append("disabled")
        if mon.mirror_of not in ("", "none"):
            flags.append(f"mirror-of={mon.mirror_of}")
        if mon.focused:
            flags.append("focused")
        print(
            f"  {mon.name:<10} {kind:<9} {mon.pretty_mode():<20} "
            f"@{mon.x},{mon.y} scale={mon.scale:g} {' '.join(flags)}"
        )
        print(f"  {'':<10} {mon.label}  [{mon.description}]")
        if mon.available_modes:
            best = ", ".join(m.pretty() for m in mon.available_modes[:3])
            print(f"  {'':<10} modes: {best}")
    print()
    for mode, reason in manager.available_modes(state).items():
        mark = "unavailable" if reason else "available"
        extra = f" ({reason})" if reason else ""
        print(f"  {MODE_TITLES[mode]:<22} {mark}{extra}")
    return 0


def cmd_doctor() -> int:
    detector = DisplayDetector()
    ok, reason = detector.check_environment()
    print(f"compositor : {'OK' if ok else 'FAIL'} — {reason}")
    if not ok:
        return 1

    comp = detector.compositor
    print(f"parser     : {'Lua' if comp.lua_config else 'hyprlang'}")
    if comp.lua_config:
        print("             using `hyprctl eval` (hyprctl keyword is unsupported here)")

    try:
        hypr.eval_lua("return 1")
        print("eval       : OK")
    except hypr.HyprError as exc:
        print(f"eval       : FAIL — {exc}")
        return 1

    try:
        sock = hypr.event_socket()
        sock.close()
        print("events     : OK")
    except (hypr.HyprError, OSError) as exc:
        print(f"events     : FAIL — {exc}")

    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401

        print("gtk4       : OK")
    except (ImportError, ValueError) as exc:
        print(f"gtk4       : FAIL — {exc}")
        return 1

    hk = HotkeyManager()
    conflicts = hk.existing_binds()
    print(
        f"keybind    : {'persisted' if hk.is_installed() else 'not persisted'}"
        f" ({hk.hook_path()})"
    )
    if conflicts:
        print(f"             note: {len(conflicts)} existing bind(s) already use SUPER+P")

    state = detector.read()
    print(f"displays   : {len(state.monitors)} detected, {len(state.enabled)} active")
    if not state.internal:
        print("             warning: no internal panel detected (eDP/LVDS/DSI)")
    return 0


def cmd_apply(mode: str, position: str | None) -> int:
    manager = DisplayModeManager()
    try:
        summary = manager.apply(mode, position)
    except ApplyFailed as exc:
        print(f"winp: {exc}", file=sys.stderr)
        return 1
    except hypr.HyprError as exc:
        print(f"winp: compositor error: {exc}", file=sys.stderr)
        return 1
    print(f"{MODE_TITLES[mode]}: {summary}")
    return 0


def cmd_restore() -> int:
    manager = DisplayModeManager()
    try:
        print(f"restored: {manager.restore_previous()}")
    except (ApplyFailed, hypr.HyprError) as exc:
        print(f"winp: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_history(count: int) -> int:
    for snap in ConfigurationBackup().history()[:count]:
        print(snap.describe())
    return 0


def cmd_install(key: str, yes: bool, dry_run: bool, no_lid: bool) -> int:
    hk = HotkeyManager()
    path, block, conflict = hk.preview(key, lid=not no_lid)

    if dry_run:
        print(f"would append to {path}:\n")
        print(block)
        if conflict:
            print(
                f"and would set {conflict} = \"{RELOCATE_TO}\" in "
                f"{VARS_HOOK}\n(your current {key} binding)"
            )
        return 0

    if hk.is_installed():
        print(f"winp: already installed in {path}")
        return 0

    if not yes:
        print(f"winp will append this block to {path}:\n")
        print(block)
        if conflict:
            print(
                f"{key} is currently bound to `{conflict}` by your config.\n"
                f"Hyprland runs every bind registered for a key, so winp will also\n"
                f"set `{conflict} = \"{RELOCATE_TO}\"` in {VARS_HOOK}\n"
                f"-- the override file your config already reads -- to keep that\n"
                f"action available on a different shortcut.\n"
            )
        elif hk.existing_binds(key):
            print(f"warning: {key} already has a bind that winp cannot relocate.\n")
        print(
            "hyprland.lua and every other file your dotfiles manage are left\n"
            "untouched, and anything winp edits is backed up first."
        )
        try:
            answer = input("Proceed? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            print("winp: aborted; nothing was written.")
            return 1

    for note in hk.install(key, lid=not no_lid):
        print(f"winp: {note}")
    try:
        hypr.reload()
        print("winp: reloaded Hyprland config")
    except hypr.HyprError as exc:
        print(f"winp: reload the config manually ({exc})")
    return 0


def cmd_unbind() -> int:
    for note in HotkeyManager().uninstall():
        print(f"winp: {note}")
    try:
        hypr.reload()
        print("winp: reloaded Hyprland config")
    except hypr.HyprError:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "menu"

    detector_needed = command not in ("history",)
    if detector_needed:
        ok, reason = DisplayDetector().check_environment()
        if not ok and command != "doctor":
            print(f"winp: {reason}", file=sys.stderr)
            return 1

    if command == "menu":
        from .ui import run

        manager = DisplayModeManager()
        try:
            HotkeyManager().register_runtime()
        except hypr.HyprError:
            pass
        return run(manager)
    if command == "status":
        return cmd_status()
    if command == "doctor":
        return cmd_doctor()
    if command in MODES:
        return cmd_apply(command, getattr(args, "position", None))
    if command == "restore":
        return cmd_restore()
    if command == "history":
        return cmd_history(args.n)
    if command == "watch":
        from .daemon import HotplugDaemon

        return HotplugDaemon().run()
    if command in ("lid-close", "lid-open"):
        from .daemon import handle_lid

        return handle_lid(args.lid_closed)
    if command == "bind":
        try:
            HotkeyManager().register_runtime(args.key)
        except hypr.HyprError as exc:
            print(f"winp: {exc}", file=sys.stderr)
            return 1
        print(f"winp: {args.key} bound for this session")
        return 0
    if command == "install-keybind":
        return cmd_install(args.key, args.yes, args.dry_run, args.no_lid)
    if command == "unbind":
        return cmd_unbind()

    parser.print_help()
    return 1
