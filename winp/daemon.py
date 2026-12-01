"""Hotplug watcher -- reacts to monitors appearing and disappearing.

Subscribes to Hyprland's event stream (.socket2.sock) rather than polling.
"""

from __future__ import annotations

import errno
import fcntl
import os
import socket
import sys
import time

from . import hypr
from .mode_manager import (
    DUPLICATE,
    EXTEND,
    SECOND_ONLY,
    DisplayModeManager,
)
from .rollback import ApplyFailed

# Events that can change the output topology.
WATCHED = ("monitoradded", "monitoraddedv2", "monitorremoved", "monitorremovedv2")

# Modes that only make sense with an external monitor attached.
EXTERNAL_MODES = (DUPLICATE, EXTEND, SECOND_ONLY)


class HotplugDaemon:
    def __init__(self, manager: DisplayModeManager | None = None) -> None:
        self.manager = manager or DisplayModeManager()
        self._last_action = 0.0

    def run(self) -> int:
        detector = self.manager.detector
        ok, reason = detector.check_environment()
        if not ok:
            print(f"winp: {reason}", file=sys.stderr)
            return 1

        lock = _acquire_lock()
        if lock is None:
            print("winp: watcher already running", file=sys.stderr)
            return 0

        print("winp: watching for display changes…", flush=True)
        backoff = 1.0
        while True:
            try:
                self._listen()
                backoff = 1.0
            except (hypr.HyprError, OSError) as exc:
                print(f"winp: event stream lost ({exc}); retrying", file=sys.stderr)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def _listen(self) -> None:
        sock = hypr.event_socket()
        sock.settimeout(0.4)
        with sock:
            buffer = b""
            pending: list[tuple[str, str]] = []
            while True:
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    # Quiet period: the burst is over, act on what we saw.
                    if pending:
                        events, pending = pending, []
                        self._reconcile(events)
                    continue
                if not chunk:
                    raise OSError("event socket closed")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    name, _, payload = line.decode("utf-8", "replace").partition(">>")
                    if name in WATCHED:
                        pending.append((name, payload))

    def _reconcile(self, events: list[tuple[str, str]]) -> None:
        """Act once on a settled burst of topology changes.

        Recovery runs on *every* burst, not just removals: a failed or partial
        modeset can leave nothing lit without emitting a removal at all.
        """
        # Ignore changes we caused ourselves moments ago.
        now = time.monotonic()
        if now - self._last_action < 1.0:
            self._last_action = now
            return
        self._last_action = now
        time.sleep(0.4)  # let Hyprland finish probing

        try:
            restored = self.manager.ensure_usable()
        except hypr.HyprError as exc:
            print(f"winp: recovery check failed: {exc}", file=sys.stderr)
            restored = None
        if restored:
            print(f"winp: nothing was lit — restored {restored}", flush=True)
            return

        removed = [p for n, p in events if n.startswith("monitorremoved")]
        added = [p for n, p in events if n.startswith("monitoradded")]

        if added:
            self.on_added(added[-1])
        elif removed:
            self.on_removed(removed[-1])

    # ---- reactions ----------------------------------------------------

    def on_removed(self, payload: str) -> None:
        """A head went away while something else is still lit."""
        print(f"winp: {payload} disconnected", flush=True)

    def on_added(self, payload: str) -> None:
        """Re-apply the last external-display mode the user chose."""
        state = self.manager.read()
        if not state.has_external:
            return

        last = self.manager.memory.last_mode
        if last not in EXTERNAL_MODES:
            hypr.notify("winp: display connected — press SUPER+P to project")
            print(f"winp: {payload} connected (no saved mode)", flush=True)
            return

        try:
            summary = self.manager.apply(last, state=state)
            print(f"winp: {payload} connected — reapplied {last} ({summary})", flush=True)
        except (ApplyFailed, hypr.HyprError) as exc:
            hypr.notify(f"winp: could not restore {last}: {exc}", "rgb(ff6b6b)", 5000)
            print(f"winp: reapply failed: {exc}", file=sys.stderr)


def _acquire_lock():
    """Keep a single watcher per session.

    The start-event hook can fire again after a config reload, and two watchers
    reacting to the same hotplug would fight over the layout.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    path = os.path.join(runtime, "winp-watch.lock")
    try:
        handle = open(path, "w")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            return None
        return None
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle  # held for the process lifetime


def handle_lid(closed: bool, manager: DisplayModeManager | None = None) -> int:
    """Lid close/open handler, invoked from a `bindl` switch bind.

    Closing the lid only switches to the external screen when one is actually
    present; otherwise we leave the session alone so the machine can suspend or
    lock as the user's own config dictates.
    """
    manager = manager or DisplayModeManager()
    state = manager.read()
    internal = state.internal
    if internal is None:
        return 0

    if closed:
        if not state.has_external:
            return 0
        try:
            manager.apply(SECOND_ONLY, state=state)
            print("winp: lid closed — switched to external display", flush=True)
        except (ApplyFailed, hypr.HyprError) as exc:
            print(f"winp: lid-close handling failed: {exc}", file=sys.stderr)
            return 1
        return 0

    # Lid reopened: bring the panel back.
    if not internal.disabled:
        return 0
    target = manager.memory.last_mode
    if target not in (EXTEND, DUPLICATE) or not state.has_external:
        target = EXTEND if state.has_external else "pc-only"
    try:
        manager.apply(target, state=state)
        print(f"winp: lid opened — restored {target}", flush=True)
    except (ApplyFailed, hypr.HyprError) as exc:
        print(f"winp: lid-open handling failed: {exc}", file=sys.stderr)
        try:
            manager.ensure_usable()
        except hypr.HyprError:
            pass
        return 1
    return 0
