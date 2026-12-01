"""MonitorConfiguration -- a serialisable snapshot of one output's state."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict

# "1920x1080@144.00Hz" as reported in availableModes
_MODE_RE = re.compile(r"^(\d+)x(\d+)@([\d.]+)")


@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    refresh: float

    @property
    def pixels(self) -> int:
        return self.width * self.height

    def as_keyword(self) -> str:
        """Format for hl.monitor{ mode = ... }."""
        return f"{self.width}x{self.height}@{self.refresh:.2f}"

    def pretty(self) -> str:
        return f"{self.width}x{self.height} @ {self.refresh:.0f} Hz"

    @classmethod
    def parse(cls, text: str) -> "Mode | None":
        m = _MODE_RE.match(text.strip())
        if not m:
            return None
        return cls(int(m.group(1)), int(m.group(2)), float(m.group(3)))


def parse_modes(entries: list[str]) -> list[Mode]:
    """Parse availableModes, best (largest, then fastest) first."""
    modes = [m for m in (Mode.parse(e) for e in entries or []) if m]
    modes.sort(key=lambda m: (m.pixels, m.refresh), reverse=True)
    return modes


@dataclass
class MonitorConfiguration:
    """One output, as both current state and desired state."""

    name: str
    description: str = ""
    make: str = ""
    model: str = ""
    serial: str = ""
    width: int = 0
    height: int = 0
    refresh: float = 0.0
    x: int = 0
    y: int = 0
    scale: float = 1.0
    transform: int = 0
    vrr: bool = False
    disabled: bool = False
    mirror_of: str = "none"
    dpms: bool = True
    focused: bool = False
    available_modes: list[Mode] = field(default_factory=list)

    # ---- construction -------------------------------------------------

    @classmethod
    def from_hypr(cls, data: dict) -> "MonitorConfiguration":
        return cls(
            name=data.get("name", ""),
            description=data.get("description", ""),
            make=data.get("make", ""),
            model=data.get("model", ""),
            serial=data.get("serial", ""),
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            refresh=float(data.get("refreshRate") or 0.0),
            x=int(data.get("x") or 0),
            y=int(data.get("y") or 0),
            scale=float(data.get("scale") or 1.0),
            transform=int(data.get("transform") or 0),
            vrr=bool(data.get("vrr")),
            disabled=bool(data.get("disabled")),
            mirror_of=data.get("mirrorOf") or "none",
            dpms=bool(data.get("dpmsStatus", True)),
            focused=bool(data.get("focused")),
            available_modes=parse_modes(data.get("availableModes") or []),
        )

    # ---- identity -----------------------------------------------------

    @property
    def is_placeholder(self) -> bool:
        """True for Hyprland's dummy output.

        When every real head is off, Hyprland synthesises a monitor named
        FALLBACK so the session keeps running. It is not a screen anybody can
        see, so it must never satisfy a "something is lit" check.
        """
        return is_placeholder_name(self.name)

    @property
    def is_internal(self) -> bool:
        """Internal panels are eDP/LVDS/DSI; everything else is external."""
        return is_internal_name(self.name)

    @property
    def key(self) -> str:
        """Stable identity for remembering settings across replugs.

        Serial is preferred because connector names can be reused; we fall back
        to make+model, then to the connector name.
        """
        if self.serial:
            return f"{self.make}|{self.model}|{self.serial}".strip("|")
        if self.model or self.make:
            return f"{self.make}|{self.model}".strip("|")
        return self.name

    @property
    def label(self) -> str:
        """Human-facing monitor name."""
        if self.is_internal:
            return "Built-in display"
        if self.model and not self.model.startswith("0x"):
            return f"{self.make} {self.model}".strip()
        if self.description:
            return self.description.split(" (")[0]
        return self.name

    # ---- geometry -----------------------------------------------------

    @property
    def mode(self) -> Mode:
        return Mode(self.width, self.height, self.refresh)

    @property
    def logical_width(self) -> int:
        return int(round(self.width / (self.scale or 1.0)))

    @property
    def logical_height(self) -> int:
        return int(round(self.height / (self.scale or 1.0)))

    def preferred_mode(self) -> Mode | None:
        return self.available_modes[0] if self.available_modes else None

    def pretty_mode(self) -> str:
        if self.disabled or not self.width:
            return "disabled"
        return self.mode.pretty()

    # ---- persistence --------------------------------------------------

    def to_dict(self) -> dict:
        data = asdict(self)
        data["available_modes"] = [
            [m.width, m.height, m.refresh] for m in self.available_modes
        ]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "MonitorConfiguration":
        data = dict(data)
        data["available_modes"] = [
            Mode(int(w), int(h), float(r))
            for w, h, r in data.get("available_modes", [])
        ]
        known = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in data.items() if k in known})


def is_internal_name(name: str) -> bool:
    upper = name.upper()
    return upper.startswith(("EDP", "LVDS", "DSI"))


def is_placeholder_name(name: str) -> bool:
    return not name or name.upper().startswith("FALLBACK")


def best_common_mode(
    monitors: list[MonitorConfiguration],
) -> Mode | None:
    """Highest practical resolution+refresh that every monitor supports.

    Used by Duplicate so that mirroring does not break on mismatched panels.
    Resolutions are matched exactly; refresh is the highest value all heads can
    do at that resolution. If there is no exact common resolution we fall back
    to the largest resolution that fits inside every panel, which Hyprland can
    then scale when mirroring.
    """
    usable = [m for m in monitors if m.available_modes]
    if not usable:
        return None
    if len(usable) == 1:
        return usable[0].preferred_mode()

    # Exact shared resolutions.
    shared: set[tuple[int, int]] | None = None
    for mon in usable:
        res = {(m.width, m.height) for m in mon.available_modes}
        shared = res if shared is None else (shared & res)

    if shared:
        best_res = max(shared, key=lambda r: r[0] * r[1])
        refresh = min(
            max(
                m.refresh
                for m in mon.available_modes
                if (m.width, m.height) == best_res
            )
            for mon in usable
        )
        return Mode(best_res[0], best_res[1], refresh)

    # No exact match: largest mode of the smallest panel.
    smallest = min(usable, key=lambda m: (m.preferred_mode() or Mode(0, 0, 0)).pixels)
    return smallest.preferred_mode()


def best_mode_at(mon: MonitorConfiguration, width: int, height: int) -> Mode | None:
    """The monitor's fastest mode at an exact resolution, if it has one.

    Duplicate needs this: picking min(max refresh) across panels can name a
    refresh rate one of them does not actually advertise, so each head gets its
    own best refresh at the shared resolution instead.
    """
    candidates = [
        m for m in mon.available_modes if m.width == width and m.height == height
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda m: m.refresh)


def best_common_resolution(
    monitors: list[MonitorConfiguration],
) -> tuple[int, int] | None:
    """Highest resolution every monitor advertises; None if they share none."""
    usable = [m for m in monitors if m.available_modes]
    if not usable:
        return None
    shared: set[tuple[int, int]] | None = None
    for mon in usable:
        res = {(m.width, m.height) for m in mon.available_modes}
        shared = res if shared is None else (shared & res)
    if not shared:
        return None
    return max(shared, key=lambda r: r[0] * r[1])
