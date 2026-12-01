"""DisplayDetector -- discovers the compositor and the attached outputs."""

from __future__ import annotations

from dataclasses import dataclass

from . import hypr
from .monitor_config import (
    MonitorConfiguration,
    is_internal_name,
    is_placeholder_name,
)


@dataclass
class DisplayState:
    """Everything we know about the outputs right now."""

    monitors: list[MonitorConfiguration]

    @property
    def internal(self) -> MonitorConfiguration | None:
        for mon in self.monitors:
            if mon.is_internal:
                return mon
        return None

    @property
    def externals(self) -> list[MonitorConfiguration]:
        return [m for m in self.monitors if not m.is_internal]

    @property
    def enabled(self) -> list[MonitorConfiguration]:
        return [m for m in self.monitors if not m.disabled]

    @property
    def blacked_out(self) -> bool:
        """No real output is lit -- the user is staring at a dark screen."""
        return not self.enabled

    @property
    def has_external(self) -> bool:
        return bool(self.externals)

    @property
    def primary_external(self) -> MonitorConfiguration | None:
        """The external we treat as 'the second screen'.

        Prefer an already-enabled one, then the highest-resolution head, so the
        choice is stable rather than connector-order dependent.
        """
        ext = self.externals
        if not ext:
            return None
        live = [m for m in ext if not m.disabled]
        pool = live or ext
        return max(
            pool,
            key=lambda m: (
                (m.preferred_mode().pixels if m.preferred_mode() else 0),
                m.name,
            ),
        )

    def by_name(self, name: str) -> MonitorConfiguration | None:
        for mon in self.monitors:
            if mon.name == name:
                return mon
        return None


def _resolve_mirror_names(raw: list[dict], mons: list[MonitorConfiguration]) -> None:
    """Rewrite `mirrorOf` from a monitor id to a connector name.

    Hyprland reports the mirror source as its numeric id, but those ids are
    assigned per session. A snapshot written to disk holding "0" could restore
    a mirror of a different monitor entirely after a replug, so names are
    stored instead.
    """
    by_id = {str(entry.get("id")): entry.get("name", "") for entry in raw}
    for mon in mons:
        source = mon.mirror_of
        if source in ("", "none"):
            continue
        if source.isdigit():
            mon.mirror_of = by_id.get(source) or "none"


class DisplayDetector:
    """Reads compositor + monitor topology. Performs no mutations."""

    def __init__(self) -> None:
        self.compositor = hypr.detect_compositor()

    # ---- environment --------------------------------------------------

    def check_environment(self) -> tuple[bool, str]:
        """Return (ok, human readable reason)."""
        comp = self.compositor
        if not hypr.HYPRCTL:
            return False, "hyprctl was not found in PATH."
        if not comp.supported:
            return (
                False,
                f"Unsupported compositor: {comp.name or 'unknown'}. "
                "winp drives Hyprland only.",
            )
        if comp.session_type != "wayland":
            return (
                False,
                f"Session type is '{comp.session_type}', expected 'wayland'.",
            )
        if not comp.instance:
            return False, "No Hyprland instance signature; is Hyprland running?"
        return True, comp.version

    def describe_environment(self) -> str:
        comp = self.compositor
        parser = "Lua" if comp.lua_config else "hyprlang"
        return (
            f"{comp.version or comp.name}\n"
            f"session={comp.session_type} parser={parser} instance={comp.instance[:16]}"
        )

    # ---- outputs ------------------------------------------------------

    def read(self, include_disabled: bool = True) -> DisplayState:
        """Snapshot every head, including ones currently disabled.

        `hyprctl monitors` hides disabled outputs, so `monitors all` is required
        to notice a head we previously switched off.
        """
        raw = hypr.monitors(include_disabled=include_disabled)
        mons = [
            MonitorConfiguration.from_hypr(d)
            for d in raw
            if not is_placeholder_name(d.get("name", ""))
        ]
        _resolve_mirror_names(raw, mons)
        # Internal first, then by connector name: stable UI ordering.
        mons.sort(key=lambda m: (not m.is_internal, m.name))
        return DisplayState(mons)

    def connected_names(self) -> list[str]:
        return [m.name for m in self.read().monitors]

    @staticmethod
    def is_internal(name: str) -> bool:
        return is_internal_name(name)
