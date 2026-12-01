"""DisplayModeManager -- the four Win+P display modes."""

from __future__ import annotations

from dataclasses import dataclass

from . import hypr
from .backup import ConfigurationBackup, Snapshot
from .detector import DisplayDetector, DisplayState
from .monitor_config import (
    Mode,
    MonitorConfiguration,
    best_common_resolution,
    best_mode_at,
)
from .rollback import (
    ApplyFailed,
    RollbackManager,
    lua_monitor,
    snapshot_statements,
)
from .state import MonitorMemory

PC_ONLY = "pc-only"
DUPLICATE = "duplicate"
EXTEND = "extend"
SECOND_ONLY = "second-only"

MODES = (PC_ONLY, DUPLICATE, EXTEND, SECOND_ONLY)

MODE_TITLES = {
    PC_ONLY: "PC screen only",
    DUPLICATE: "Duplicate",
    EXTEND: "Extend",
    SECOND_ONLY: "Second screen only",
}

MODE_BLURBS = {
    PC_ONLY: "Use the built-in display and turn off external monitors.",
    DUPLICATE: "Show the same picture on every display.",
    EXTEND: "One desktop spread across all displays.",
    SECOND_ONLY: "Use the external monitor and turn off the built-in display.",
}

POSITIONS = ("right", "left", "above", "below")


def _logical(mon: MonitorConfiguration, mode_keyword: str) -> tuple[int, int]:
    """Layout-space size of a monitor once a mode and scale are applied.

    Hyprland positions monitors in logical (scaled) coordinates, so a 4K panel
    at scale 2 occupies 1920x1080 of layout space -- using pixel sizes here
    would leave gaps or overlaps between heads.
    """
    parsed = Mode.parse(mode_keyword) if mode_keyword != "preferred" else None
    if parsed is None:
        parsed = mon.preferred_mode() or mon.mode
    scale = mon.scale or 1.0
    return int(round(parsed.width / scale)), int(round(parsed.height / scale))


@dataclass
class Plan:
    """A fully resolved, not-yet-applied layout."""

    mode: str
    statements: list[str]
    expect_enabled: set[str]
    summary: str


class DisplayModeManager:
    """Builds and applies layouts, always through a backup + rollback guard."""

    def __init__(
        self,
        detector: DisplayDetector | None = None,
        backup: ConfigurationBackup | None = None,
        memory: MonitorMemory | None = None,
    ) -> None:
        self.detector = detector or DisplayDetector()
        self.backup = backup or ConfigurationBackup()
        self.memory = memory or MonitorMemory()
        self.rollback = RollbackManager(self.detector)

    # ---- introspection ------------------------------------------------

    def read(self) -> DisplayState:
        return self.detector.read()

    def current_mode(self, state: DisplayState | None = None) -> str | None:
        """Infer which of the four modes the live topology corresponds to."""
        state = state or self.read()
        internal = state.internal
        externals = state.externals

        if not externals:
            return PC_ONLY if internal and not internal.disabled else None

        ext_on = [m for m in externals if not m.disabled]
        internal_on = bool(internal and not internal.disabled)

        if any(m.mirror_of not in ("", "none") for m in state.enabled):
            return DUPLICATE
        if internal_on and not ext_on:
            return PC_ONLY
        if internal_on and ext_on:
            return EXTEND
        if ext_on and not internal_on:
            return SECOND_ONLY
        return None

    def available_modes(self, state: DisplayState | None = None) -> dict[str, str]:
        """Map mode -> "" if selectable, else the reason it is not.

        Modes needing a second screen stay visible but disabled, matching the
        Windows panel, rather than silently vanishing.
        """
        state = state or self.read()
        out: dict[str, str] = {}
        for mode in MODES:
            if mode == PC_ONLY:
                out[mode] = (
                    "" if state.internal else "No built-in display detected"
                )
            elif mode in (DUPLICATE, EXTEND, SECOND_ONLY):
                if not state.has_external:
                    out[mode] = "No external monitor connected"
                elif mode != SECOND_ONLY and not state.internal:
                    out[mode] = "No built-in display detected"
                else:
                    out[mode] = ""
        return out

    # ---- planning -----------------------------------------------------

    def plan(
        self,
        mode: str,
        state: DisplayState | None = None,
        position: str | None = None,
    ) -> Plan:
        state = state or self.read()
        if mode not in MODES:
            raise ValueError(f"unknown mode: {mode}")

        blocked = self.available_modes(state).get(mode, "")
        if blocked:
            raise ApplyFailed(blocked)

        position = position or self.memory.extend_position
        if position not in POSITIONS:
            position = "right"

        builder = {
            PC_ONLY: self._plan_pc_only,
            DUPLICATE: self._plan_duplicate,
            EXTEND: self._plan_extend,
            SECOND_ONLY: self._plan_second_only,
        }[mode]
        return builder(state, position)

    def _mode_for(self, mon: MonitorConfiguration) -> str:
        """Remembered mode if the panel still offers it, else preferred."""
        return self.memory.recall_mode(mon) or "preferred"

    def _plan_pc_only(self, state: DisplayState, _position: str) -> Plan:
        internal = state.internal
        assert internal is not None
        stmts = [
            lua_monitor(
                internal.name,
                mode=self._mode_for(internal),
                position="0x0",
                scale=internal.scale or 1,
            )
        ]
        stmts += [lua_monitor(m.name, disabled=True) for m in state.externals]
        return Plan(
            PC_ONLY,
            stmts,
            {internal.name},
            f"{internal.label} only",
        )

    def _plan_duplicate(self, state: DisplayState, _position: str) -> Plan:
        internal = state.internal
        assert internal is not None
        heads = [internal] + state.externals

        res = best_common_resolution(heads)
        stmts: list[str] = []
        expect = {internal.name}

        if res:
            src_mode = best_mode_at(internal, *res)
            stmts.append(
                lua_monitor(
                    internal.name,
                    mode=src_mode.as_keyword() if src_mode else "preferred",
                    position="0x0",
                    scale=1,
                )
            )
            detail = f"{res[0]}x{res[1]}"
        else:
            # No shared resolution: keep the source native and let Hyprland
            # scale the mirrored output to fit.
            stmts.append(
                lua_monitor(internal.name, mode="preferred", position="0x0", scale=1)
            )
            detail = "scaled"

        for ext in state.externals:
            ext_mode = best_mode_at(ext, *res) if res else None
            stmts.append(
                lua_monitor(
                    ext.name,
                    mode=ext_mode.as_keyword() if ext_mode else "preferred",
                    position="auto",
                    scale=1,
                    mirror=internal.name,
                )
            )
            expect.add(ext.name)

        return Plan(DUPLICATE, stmts, expect, f"Mirrored at {detail}")

    def _plan_extend(self, state: DisplayState, position: str) -> Plan:
        internal = state.internal
        assert internal is not None
        externals = state.externals

        int_mode = self._resolved_mode(internal)
        ext_modes = [self._resolved_mode(e) for e in externals]

        iw, ih = _logical(internal, int_mode)
        sizes = [_logical(e, m) for e, m in zip(externals, ext_modes)]

        # Coordinates are kept non-negative: for "left"/"above" the built-in
        # panel is shifted instead of placing externals at negative offsets.
        coords: dict[str, tuple[int, int]] = {}
        if position == "right":
            coords[internal.name] = (0, 0)
            cursor = iw
            for ext, (w, _h) in zip(externals, sizes):
                coords[ext.name] = (cursor, 0)
                cursor += w
        elif position == "left":
            cursor = 0
            for ext, (w, _h) in zip(externals, sizes):
                coords[ext.name] = (cursor, 0)
                cursor += w
            coords[internal.name] = (cursor, 0)
        elif position == "above":
            cursor = 0
            for ext, (_w, h) in zip(externals, sizes):
                coords[ext.name] = (0, cursor)
                cursor += h
            coords[internal.name] = (0, cursor)
        else:  # below
            coords[internal.name] = (0, 0)
            cursor = ih
            for ext, (_w, h) in zip(externals, sizes):
                coords[ext.name] = (0, cursor)
                cursor += h

        stmts = [
            lua_monitor(
                internal.name,
                mode=int_mode,
                position="{}x{}".format(*coords[internal.name]),
                scale=internal.scale or 1,
            )
        ]
        expect = {internal.name}
        for ext, mode in zip(externals, ext_modes):
            stmts.append(
                lua_monitor(
                    ext.name,
                    mode=mode,
                    position="{}x{}".format(*coords[ext.name]),
                    scale=ext.scale or 1,
                )
            )
            expect.add(ext.name)

        names = ", ".join(e.label for e in externals)
        phrasing = {
            "right": f"{names} to the right",
            "left": f"{names} to the left",
            "above": f"{names} above the built-in display",
            "below": f"{names} below the built-in display",
        }
        return Plan(EXTEND, stmts, expect, phrasing[position])

    def _plan_second_only(self, state: DisplayState, position: str) -> Plan:
        externals = state.externals
        assert externals

        # Lay the externals out side by side; the primary sits at the origin so
        # it becomes the main screen.
        primary = state.primary_external
        assert primary is not None
        ordered = [primary] + [e for e in externals if e.name != primary.name]

        stmts: list[str] = []
        expect: set[str] = set()
        cursor = 0
        for ext in ordered:
            mode = self._resolved_mode(ext)
            stmts.append(
                lua_monitor(
                    ext.name,
                    mode=mode,
                    position=f"{cursor}x0",
                    scale=ext.scale or 1,
                )
            )
            expect.add(ext.name)
            cursor += _logical(ext, mode)[0]

        if state.internal:
            stmts.append(lua_monitor(state.internal.name, disabled=True))

        return Plan(SECOND_ONLY, stmts, expect, f"{primary.label} only")

    def _resolved_mode(self, mon: MonitorConfiguration) -> str:
        remembered = self.memory.recall_mode(mon)
        if remembered:
            return remembered
        preferred = mon.preferred_mode()
        return preferred.as_keyword() if preferred else "preferred"

    # ---- applying -----------------------------------------------------

    def apply(
        self,
        mode: str,
        position: str | None = None,
        state: DisplayState | None = None,
    ) -> str:
        """Snapshot, apply under guard, remember. Returns a summary string."""
        state = state or self.read()
        plan = self.plan(mode, state, position)

        snapshot = self.backup.capture(
            state, self.current_mode(state) or "unknown", label="pre-apply"
        )

        self.rollback.apply_guarded(plan.statements, plan.expect_enabled, snapshot)

        # Only persist preferences once the layout actually came up.
        self.memory.last_mode = mode
        if mode == EXTEND and position:
            self.memory.extend_position = position
        for mon in self.read().monitors:
            self.memory.remember(mon)
        self.memory.save()

        hypr.notify(f"winp: {MODE_TITLES[mode]} — {plan.summary}")
        return plan.summary

    def restore_previous(self) -> str:
        """Re-apply the layout that was active before the last change."""
        snapshot = self.backup.previous() or self.backup.latest()
        if snapshot is None:
            raise ApplyFailed("no saved configuration to restore")

        live = {m.name for m in self.detector.read().monitors}
        wanted = {m.name for m in snapshot.monitors if not m.disabled}
        if not wanted & live:
            raise ApplyFailed(
                "the saved configuration refers to monitors that are not connected"
            )

        current = self.read()
        guard_snapshot = self.backup.capture(
            current, self.current_mode(current) or "unknown", label="pre-restore"
        )
        self.rollback.apply_guarded(
            snapshot_statements(snapshot), wanted & live, guard_snapshot
        )
        hypr.notify("winp: restored previous display configuration")
        return snapshot.describe()

    # ---- hotplug / lid reactions --------------------------------------

    def ensure_usable(self) -> str | None:
        """Make sure at least one output is on; used by the hotplug watcher.

        This is the rule that makes "Second screen only" safe: unplugging the
        external must bring the built-in panel back rather than go dark.
        """
        state = self.read()
        if state.enabled:
            return None

        internal = state.internal
        if internal:
            hypr.eval_lua(
                lua_monitor(
                    internal.name,
                    mode=self._resolved_mode(internal),
                    position="0x0",
                    scale=internal.scale or 1,
                )
            )
            hypr.notify(
                "winp: external display disconnected — built-in display restored",
                "rgb(ffaa33)",
                4000,
            )
            return internal.name

        for mon in state.monitors:
            try:
                hypr.eval_lua(lua_monitor(mon.name, disabled=False))
                return mon.name
            except hypr.HyprError:
                continue
        return None
