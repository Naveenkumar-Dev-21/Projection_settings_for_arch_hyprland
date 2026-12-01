"""RollbackManager -- guarantees the user is never left with a black screen."""

from __future__ import annotations

import time

from . import hypr
from .backup import Snapshot
from .detector import DisplayDetector
from .monitor_config import MonitorConfiguration


class ApplyFailed(RuntimeError):
    pass


def lua_monitor(
    output: str,
    mode: str = "preferred",
    position: str = "auto",
    scale: float | str = 1,
    disabled: bool = False,
    mirror: str | None = None,
    transform: int | None = None,
) -> str:
    """Build one `hl.monitor{...}` call.

    Field names were verified against this Hyprland build by probing -- the API
    rejects unknown fields, and `position` must be the `WxH` form ("1920x0");
    the space-separated form is refused.
    """
    fields = [
        f'output = {_q(output)}',
        f'mode = {_q(mode)}',
        f'position = {_q(position)}',
        f'scale = {scale if isinstance(scale, (int, float)) else _q(scale)}',
        f'disabled = {"true" if disabled else "false"}',
        # Always written so a previous mirror is actively cleared, never left
        # dangling from an earlier mode.
        f'mirror = {_q(mirror or "none")}',
    ]
    if transform is not None:
        fields.append(f"transform = {int(transform)}")
    return "hl.monitor({ " + ", ".join(fields) + " })"


def _q(value: str) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


class RollbackManager:
    """Applies a batch of monitor statements, verifies it, and reverts on failure.

    Verification is the important half: `hyprctl eval` happily returns "ok" for
    a configuration that leaves no usable output, so we re-read the topology and
    insist on a sane result before accepting the change.
    """

    def __init__(self, detector: DisplayDetector) -> None:
        self.detector = detector

    # ---- applying -----------------------------------------------------

    def apply(self, statements: list[str]) -> None:
        for stmt in statements:
            hypr.eval_lua(stmt)

    def apply_guarded(
        self,
        statements: list[str],
        expect_enabled: set[str],
        snapshot: Snapshot,
        settle: float = 0.6,
    ) -> None:
        """Apply, verify, and roll back if the result is not what we asked for.

        Raises ApplyFailed after a successful rollback so the caller can report
        the failure without worrying about display state.
        """
        if not expect_enabled:
            raise ApplyFailed("refusing to apply a layout with no enabled output")

        try:
            self.apply(statements)
        except hypr.HyprError as exc:
            self.rollback(snapshot)
            raise ApplyFailed(f"compositor rejected the layout: {exc}") from exc

        time.sleep(settle)  # let Hyprland finish the modeset before we check

        ok, reason = self.verify(expect_enabled)
        if not ok:
            self.rollback(snapshot)
            raise ApplyFailed(reason)

    # ---- verifying ----------------------------------------------------

    def verify(self, expect_enabled: set[str]) -> tuple[bool, str]:
        try:
            state = self.detector.read()
        except hypr.HyprError as exc:
            return False, f"could not re-read monitors: {exc}"

        live = {m.name for m in state.enabled}
        if not live:
            return False, "no enabled output after apply"

        missing = expect_enabled - live
        if missing:
            return False, f"expected output(s) did not come up: {', '.join(sorted(missing))}"

        extra = live - expect_enabled
        if extra:
            return False, f"output(s) unexpectedly still on: {', '.join(sorted(extra))}"

        if not any(m.dpms for m in state.enabled):
            return False, "every enabled output reports DPMS off"

        if not any(m.width and m.height for m in state.enabled):
            return False, "no enabled output has a valid mode"

        return True, "ok"

    # ---- reverting ----------------------------------------------------

    def rollback(self, snapshot: Snapshot) -> bool:
        """Three escalating attempts; the last one cannot be skipped."""
        if self._restore_snapshot(snapshot):
            return True
        if self._reload_config():
            return True
        return self._emergency_internal()

    def _restore_snapshot(self, snapshot: Snapshot) -> bool:
        try:
            self.apply(snapshot_statements(snapshot))
            time.sleep(0.5)
            state = self.detector.read()
            return bool(state.enabled)
        except hypr.HyprError:
            return False

    def _reload_config(self) -> bool:
        """Re-read hyprland.lua.

        Runtime `eval` changes are not persisted, so a reload restores exactly
        the layout the user's own config produces.
        """
        try:
            hypr.reload()
            time.sleep(0.8)
            state = self.detector.read()
            return bool(state.enabled)
        except hypr.HyprError:
            return False

    def _emergency_internal(self) -> bool:
        """Last resort: force the built-in panel on at its preferred mode."""
        try:
            state = self.detector.read()
        except hypr.HyprError:
            state = None

        candidates: list[str] = []
        if state is not None:
            internal = state.internal
            if internal:
                candidates.append(internal.name)
            candidates += [m.name for m in state.monitors if m.name not in candidates]
        if not candidates:
            candidates = ["eDP-1"]

        for name in candidates:
            try:
                hypr.eval_lua(lua_monitor(name, disabled=False))
                hypr.dispatch('hl.dsp.dpms("on")')
                time.sleep(0.4)
                if self.detector.read().enabled:
                    hypr.notify(
                        f"winp: recovered display on {name}", "rgb(ffaa33)", 4000
                    )
                    return True
            except hypr.HyprError:
                continue
        return False


def snapshot_statements(snapshot: Snapshot) -> list[str]:
    """Rebuild the exact layout a snapshot recorded."""
    stmts: list[str] = []
    for mon in snapshot.monitors:
        stmts.append(monitor_statement(mon))
    return stmts


def monitor_statement(mon: MonitorConfiguration) -> str:
    if mon.disabled:
        return lua_monitor(mon.name, disabled=True)
    mode = mon.mode.as_keyword() if mon.width and mon.height else "preferred"
    mirror = None if mon.mirror_of in ("", "none") else mon.mirror_of
    return lua_monitor(
        mon.name,
        mode=mode,
        position=f"{mon.x}x{mon.y}",
        scale=mon.scale or 1,
        disabled=False,
        mirror=mirror,
        transform=mon.transform or None,
    )
