"""Planner tests against synthetic topologies.

These never touch the compositor: they build DisplayState objects directly and
assert on the generated Lua, which is what makes multi-monitor behaviour
testable on a laptop with nothing plugged in.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from winp.detector import DisplayState
from winp.mode_manager import (
    DUPLICATE,
    EXTEND,
    PC_ONLY,
    SECOND_ONLY,
    DisplayModeManager,
)
from winp.monitor_config import (
    MonitorConfiguration,
    best_common_resolution,
    best_mode_at,
    parse_modes,
)
from winp.rollback import ApplyFailed
from winp.state import MonitorMemory


def mon(name, w, h, r, modes=None, **kw):
    cfg = MonitorConfiguration(
        name=name,
        width=w,
        height=h,
        refresh=r,
        available_modes=parse_modes(modes or [f"{w}x{h}@{r:.2f}Hz"]),
        **kw,
    )
    return cfg


LAPTOP_MODES = ["1920x1080@144.00Hz", "1920x1080@60.00Hz", "1280x720@144.00Hz"]
QHD_MODES = ["2560x1440@60.00Hz", "1920x1080@60.00Hz", "1920x1080@75.00Hz"]


def manager_with_temp_state():
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    tmp.close()
    mgr = DisplayModeManager.__new__(DisplayModeManager)
    mgr.memory = MonitorMemory(tmp.name)
    mgr.detector = None
    mgr.backup = None
    mgr.rollback = None
    return mgr


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.mgr = manager_with_temp_state()
        self.internal = mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES)
        self.external = mon("DP-1", 2560, 1440, 60.0, QHD_MODES, x=1920)
        self.state = DisplayState([self.internal, self.external])

    # ---- extend -------------------------------------------------------

    def test_extend_right_places_external_after_internal(self):
        plan = self.mgr.plan(EXTEND, self.state, "right")
        joined = "\n".join(plan.statements)
        self.assertIn('output = "eDP-1"', joined)
        self.assertIn('position = "0x0"', joined)
        self.assertIn('position = "1920x0"', joined)
        self.assertEqual(plan.expect_enabled, {"eDP-1", "DP-1"})

    def test_extend_left_keeps_coordinates_non_negative(self):
        plan = self.mgr.plan(EXTEND, self.state, "left")
        joined = "\n".join(plan.statements)
        self.assertIn('position = "0x0"', joined)      # external at origin
        self.assertIn('position = "2560x0"', joined)   # internal shifted right
        self.assertNotIn("-", joined.split("position")[1][:12])

    def test_extend_above_stacks_vertically(self):
        plan = self.mgr.plan(EXTEND, self.state, "above")
        joined = "\n".join(plan.statements)
        self.assertIn('position = "0x1440"', joined)   # internal below external

    def test_extend_below_stacks_vertically(self):
        plan = self.mgr.plan(EXTEND, self.state, "below")
        joined = "\n".join(plan.statements)
        self.assertIn('position = "0x1080"', joined)   # external below internal

    def test_extend_honours_scale_for_logical_offset(self):
        scaled = mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES, scale=2.0)
        state = DisplayState([scaled, self.external])
        plan = self.mgr.plan(EXTEND, state, "right")
        # 1920 / 2 == 960 logical pixels wide
        self.assertIn('position = "960x0"', "\n".join(plan.statements))

    def test_extend_uses_native_modes_per_monitor(self):
        joined = "\n".join(self.mgr.plan(EXTEND, self.state, "right").statements)
        self.assertIn('mode = "1920x1080@144.00"', joined)
        self.assertIn('mode = "2560x1440@60.00"', joined)

    # ---- duplicate ----------------------------------------------------

    def test_duplicate_picks_highest_common_resolution(self):
        self.assertEqual(
            best_common_resolution([self.internal, self.external]), (1920, 1080)
        )

    def test_duplicate_gives_each_head_a_mode_it_supports(self):
        plan = self.mgr.plan(DUPLICATE, self.state, "right")
        joined = "\n".join(plan.statements)
        # Laptop can do 144 at 1080p; the QHD panel can only do 75 there.
        self.assertIn('mode = "1920x1080@144.00"', joined)
        self.assertIn('mode = "1920x1080@75.00"', joined)
        self.assertIn('mirror = "eDP-1"', joined)
        self.assertIn("1920x1080", plan.summary)

    def test_duplicate_without_shared_resolution_falls_back_to_scaling(self):
        odd = mon("DP-1", 1366, 768, 60.0, ["1366x768@60.00Hz"])
        state = DisplayState([self.internal, odd])
        plan = self.mgr.plan(DUPLICATE, state, "right")
        joined = "\n".join(plan.statements)
        self.assertIn('mirror = "eDP-1"', joined)
        self.assertIn('mode = "preferred"', joined)
        self.assertEqual(plan.summary, "Mirrored at scaled")

    def test_duplicate_mirrors_every_external(self):
        third = mon("HDMI-A-1", 1920, 1080, 60.0, ["1920x1080@60.00Hz"])
        state = DisplayState([self.internal, self.external, third])
        plan = self.mgr.plan(DUPLICATE, state, "right")
        self.assertEqual(
            "\n".join(plan.statements).count('mirror = "eDP-1"'), 2
        )
        self.assertEqual(plan.expect_enabled, {"eDP-1", "DP-1", "HDMI-A-1"})

    # ---- pc only / second only ----------------------------------------

    def test_pc_only_disables_all_externals(self):
        plan = self.mgr.plan(PC_ONLY, self.state, "right")
        joined = "\n".join(plan.statements)
        self.assertIn('output = "DP-1", mode = "preferred", position = "auto", '
                      'scale = 1, disabled = true', joined)
        self.assertEqual(plan.expect_enabled, {"eDP-1"})

    def test_second_only_disables_internal_and_promotes_external(self):
        plan = self.mgr.plan(SECOND_ONLY, self.state, "right")
        joined = "\n".join(plan.statements)
        self.assertIn('output = "DP-1"', joined)
        self.assertIn('position = "0x0"', joined)
        self.assertIn('output = "eDP-1"', joined)
        self.assertIn("disabled = true", joined)
        self.assertEqual(plan.expect_enabled, {"DP-1"})

    def test_mirror_is_always_cleared_when_not_duplicating(self):
        """A stale mirror from Duplicate must not survive a mode switch."""
        for mode in (PC_ONLY, EXTEND, SECOND_ONLY):
            joined = "\n".join(self.mgr.plan(mode, self.state, "right").statements)
            self.assertIn('mirror = "none"', joined, mode)

    # ---- guards -------------------------------------------------------

    def test_modes_needing_external_are_refused_when_alone(self):
        alone = DisplayState([self.internal])
        for mode in (DUPLICATE, EXTEND, SECOND_ONLY):
            with self.assertRaises(ApplyFailed):
                self.mgr.plan(mode, alone, "right")

    def test_pc_only_refused_without_internal_panel(self):
        desktop = DisplayState([mon("DP-1", 2560, 1440, 60.0, QHD_MODES)])
        with self.assertRaises(ApplyFailed):
            self.mgr.plan(PC_ONLY, desktop, "right")

    def test_second_only_works_on_a_desktop_with_no_panel(self):
        desktop = DisplayState([mon("DP-1", 2560, 1440, 60.0, QHD_MODES)])
        plan = self.mgr.plan(SECOND_ONLY, desktop, "right")
        self.assertEqual(plan.expect_enabled, {"DP-1"})

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ValueError):
            self.mgr.plan("sideways", self.state, "right")


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.mgr = manager_with_temp_state()

    def test_detects_pc_only(self):
        state = DisplayState([
            mon("eDP-1", 1920, 1080, 144.0),
            mon("DP-1", 2560, 1440, 60.0, disabled=True),
        ])
        self.assertEqual(self.mgr.current_mode(state), PC_ONLY)

    def test_detects_extend(self):
        state = DisplayState([
            mon("eDP-1", 1920, 1080, 144.0),
            mon("DP-1", 2560, 1440, 60.0, x=1920),
        ])
        self.assertEqual(self.mgr.current_mode(state), EXTEND)

    def test_detects_duplicate_via_mirror_field(self):
        state = DisplayState([
            mon("eDP-1", 1920, 1080, 144.0),
            mon("DP-1", 1920, 1080, 60.0, mirror_of="eDP-1"),
        ])
        self.assertEqual(self.mgr.current_mode(state), DUPLICATE)

    def test_detects_second_only(self):
        state = DisplayState([
            mon("eDP-1", 1920, 1080, 144.0, disabled=True),
            mon("DP-1", 2560, 1440, 60.0),
        ])
        self.assertEqual(self.mgr.current_mode(state), SECOND_ONLY)

    def test_internal_detection_covers_edp_lvds_dsi(self):
        for name in ("eDP-1", "LVDS-1", "DSI-1"):
            self.assertTrue(mon(name, 800, 600, 60.0).is_internal, name)
        for name in ("DP-1", "HDMI-A-1", "DP-2"):
            self.assertFalse(mon(name, 800, 600, 60.0).is_internal, name)

    def test_primary_external_prefers_enabled_then_largest(self):
        state = DisplayState([
            mon("eDP-1", 1920, 1080, 144.0),
            mon("DP-1", 3840, 2160, 60.0, ["3840x2160@60.00Hz"], disabled=True),
            mon("HDMI-A-1", 1920, 1080, 60.0, ["1920x1080@60.00Hz"]),
        ])
        self.assertEqual(state.primary_external.name, "HDMI-A-1")


class MemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        tmp.close()
        self.mem = MonitorMemory(tmp.name)

    def test_recall_requires_the_mode_to_still_exist(self):
        screen = mon("DP-1", 2560, 1440, 60.0, QHD_MODES, serial="ABC123")
        self.mem.remember(screen)
        self.assertEqual(self.mem.recall_mode(screen), "2560x1440@60.00")

        # Same physical panel, but now only advertising a lower mode.
        degraded = mon("DP-1", 1920, 1080, 60.0, ["1920x1080@60.00Hz"],
                       serial="ABC123")
        self.assertIsNone(self.mem.recall_mode(degraded))

    def test_identity_survives_a_connector_change(self):
        a = mon("DP-1", 2560, 1440, 60.0, QHD_MODES, serial="S1", make="Dell")
        b = mon("HDMI-A-1", 2560, 1440, 60.0, QHD_MODES, serial="S1", make="Dell")
        self.assertEqual(a.key, b.key)

    def test_disabled_monitors_are_not_remembered(self):
        off = mon("DP-1", 0, 0, 0.0, [], serial="S2", disabled=True)
        self.mem.remember(off)
        self.assertIsNone(self.mem.recall(off))


class ModeMathTests(unittest.TestCase):
    def test_best_mode_at_picks_fastest_refresh(self):
        screen = mon("DP-1", 1920, 1080, 60.0,
                     ["1920x1080@60.00Hz", "1920x1080@120.00Hz"])
        self.assertEqual(best_mode_at(screen, 1920, 1080).refresh, 120.0)

    def test_best_mode_at_returns_none_for_unsupported_resolution(self):
        screen = mon("DP-1", 1920, 1080, 60.0, ["1920x1080@60.00Hz"])
        self.assertIsNone(best_mode_at(screen, 3840, 2160))

    def test_no_common_resolution_returns_none(self):
        a = mon("eDP-1", 1920, 1080, 60.0, ["1920x1080@60.00Hz"])
        b = mon("DP-1", 1366, 768, 60.0, ["1366x768@60.00Hz"])
        self.assertIsNone(best_common_resolution([a, b]))

    def test_modes_parse_sorted_best_first(self):
        modes = parse_modes(["1280x720@60.00Hz", "1920x1080@60.00Hz",
                             "1920x1080@144.00Hz"])
        self.assertEqual(modes[0].as_keyword(), "1920x1080@144.00")

    def test_garbage_modes_are_dropped(self):
        self.assertEqual(parse_modes(["", "not-a-mode", "junk@x"]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
