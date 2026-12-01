"""Rollback and verification tests with a stubbed compositor."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from winp import hypr
from winp.backup import ConfigurationBackup, Snapshot
from winp.detector import DisplayState
from winp.monitor_config import MonitorConfiguration, parse_modes
from winp.rollback import ApplyFailed, RollbackManager, lua_monitor, monitor_statement


def mon(name, w=1920, h=1080, r=144.0, **kw):
    return MonitorConfiguration(
        name=name, width=w, height=h, refresh=r,
        available_modes=parse_modes([f"{w}x{h}@{r:.2f}Hz"]), **kw
    )


class FakeDetector:
    """Returns a scripted sequence of topologies."""

    def __init__(self, *states):
        self.states = list(states)
        self.reads = 0

    def read(self, include_disabled=True):
        self.reads += 1
        if len(self.states) > 1:
            return self.states.pop(0)
        return self.states[0]


class VerifyTests(unittest.TestCase):
    def test_rejects_topology_with_nothing_enabled(self):
        rb = RollbackManager(FakeDetector(DisplayState([mon("eDP-1", disabled=True)])))
        ok, reason = rb.verify({"eDP-1"})
        self.assertFalse(ok)
        self.assertIn("no enabled output", reason)

    def test_rejects_when_expected_output_did_not_come_up(self):
        rb = RollbackManager(FakeDetector(DisplayState([mon("eDP-1")])))
        ok, reason = rb.verify({"eDP-1", "DP-1"})
        self.assertFalse(ok)
        self.assertIn("DP-1", reason)

    def test_rejects_when_an_output_should_have_been_off(self):
        rb = RollbackManager(
            FakeDetector(DisplayState([mon("eDP-1"), mon("DP-1")]))
        )
        ok, reason = rb.verify({"eDP-1"})
        self.assertFalse(ok)
        self.assertIn("unexpectedly still on", reason)

    def test_rejects_when_every_output_has_dpms_off(self):
        rb = RollbackManager(
            FakeDetector(DisplayState([mon("eDP-1", dpms=False)]))
        )
        ok, reason = rb.verify({"eDP-1"})
        self.assertFalse(ok)
        self.assertIn("DPMS", reason)

    def test_rejects_enabled_output_with_no_valid_mode(self):
        rb = RollbackManager(FakeDetector(DisplayState([mon("eDP-1", 0, 0, 0.0)])))
        ok, reason = rb.verify({"eDP-1"})
        self.assertFalse(ok)
        self.assertIn("valid mode", reason)

    def test_accepts_a_matching_topology(self):
        rb = RollbackManager(
            FakeDetector(DisplayState([mon("eDP-1"), mon("DP-1", 2560, 1440, 60.0)]))
        )
        self.assertEqual(rb.verify({"eDP-1", "DP-1"}), (True, "ok"))


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.applied = []
        self.snapshot = Snapshot(0.0, "pc-only", [mon("eDP-1")])

    def make(self, detector):
        rb = RollbackManager(detector)
        rb.apply = lambda stmts: self.applied.extend(stmts)
        return rb

    def test_refuses_a_plan_that_would_enable_nothing(self):
        rb = self.make(FakeDetector(DisplayState([mon("eDP-1")])))
        with self.assertRaises(ApplyFailed) as ctx:
            rb.apply_guarded(["x"], set(), self.snapshot)
        self.assertIn("no enabled output", str(ctx.exception))
        self.assertEqual(self.applied, [])  # nothing was sent to the compositor

    def test_rolls_back_when_verification_fails(self):
        # First read: bad topology. Later reads: snapshot restored fine.
        detector = FakeDetector(
            DisplayState([mon("eDP-1", disabled=True)]),
            DisplayState([mon("eDP-1")]),
        )
        rb = self.make(detector)
        with self.assertRaises(ApplyFailed):
            rb.apply_guarded(["stmt"], {"eDP-1"}, self.snapshot, settle=0.0)
        # The snapshot statements were replayed after the bad apply.
        self.assertIn("stmt", self.applied)
        self.assertTrue(any("eDP-1" in a for a in self.applied[1:]))

    def test_rolls_back_when_the_compositor_rejects_the_plan(self):
        detector = FakeDetector(DisplayState([mon("eDP-1")]))
        rb = RollbackManager(detector)
        calls = []

        def flaky(stmts):
            calls.append(stmts)
            if len(calls) == 1:
                raise hypr.HyprError("unknown field 'bogus'")

        rb.apply = flaky
        with self.assertRaises(ApplyFailed) as ctx:
            rb.apply_guarded(["bad"], {"eDP-1"}, self.snapshot, settle=0.0)
        self.assertIn("rejected", str(ctx.exception))
        self.assertEqual(len(calls), 2)  # failed apply, then the restore

    def test_accepts_a_good_apply_without_rolling_back(self):
        detector = FakeDetector(DisplayState([mon("eDP-1")]))
        rb = self.make(detector)
        rb.apply_guarded(["good"], {"eDP-1"}, self.snapshot, settle=0.0)
        self.assertEqual(self.applied, ["good"])


class StatementTests(unittest.TestCase):
    def test_mirror_is_written_even_when_absent(self):
        """An omitted mirror field would leave a previous mirror in place."""
        self.assertIn('mirror = "none"', lua_monitor("DP-1"))

    def test_disabled_statement_is_minimal_and_explicit(self):
        self.assertIn("disabled = true", lua_monitor("DP-1", disabled=True))

    def test_quotes_are_escaped(self):
        self.assertIn(r'\"', lua_monitor('DP"1'))

    def test_position_uses_the_x_separated_form(self):
        """Hyprland rejects the space-separated form under the Lua parser."""
        stmt = monitor_statement(mon("DP-1", x=1920, y=0))
        self.assertIn('position = "1920x0"', stmt)

    def test_round_trip_of_a_mirrored_monitor(self):
        stmt = monitor_statement(mon("DP-1", mirror_of="eDP-1"))
        self.assertIn('mirror = "eDP-1"', stmt)

    def test_snapshot_round_trips_through_json(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        tmp.close()
        backup = ConfigurationBackup(tmp.name)
        state = DisplayState([mon("eDP-1"), mon("DP-1", 2560, 1440, 60.0, x=1920)])
        backup.capture(state, "extend")
        restored = backup.latest()
        self.assertEqual(restored.mode, "extend")
        self.assertEqual([m.name for m in restored.monitors], ["eDP-1", "DP-1"])
        self.assertEqual(restored.monitors[1].x, 1920)

    def test_previous_returns_the_layout_before_the_last_change(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        tmp.close()
        backup = ConfigurationBackup(tmp.name)
        backup.capture(DisplayState([mon("eDP-1")]), "pc-only")
        backup.capture(DisplayState([mon("eDP-1"), mon("DP-1")]), "extend")
        self.assertEqual(backup.latest().mode, "extend")
        self.assertEqual(backup.previous().mode, "pc-only")

    def test_corrupt_snapshot_file_is_tolerated(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w")
        tmp.write("{not json")
        tmp.close()
        self.assertEqual(ConfigurationBackup(tmp.name).history(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class FallbackOutputTests(unittest.TestCase):
    """Regression: Hyprland's dummy FALLBACK output is not a visible screen.

    Observed live: with the laptop panel disabled, unplugging the external left
    `hyprctl monitors` reporting a single enabled monitor named FALLBACK. Code
    that trusted that count concluded a screen was lit and skipped recovery,
    leaving a black display.
    """

    def test_placeholder_is_recognised(self):
        from winp.monitor_config import is_placeholder_name

        self.assertTrue(is_placeholder_name("FALLBACK"))
        self.assertTrue(is_placeholder_name(""))
        self.assertFalse(is_placeholder_name("eDP-1"))
        self.assertFalse(is_placeholder_name("DP-1"))

    def test_detector_drops_the_placeholder(self):
        from winp.detector import DisplayDetector

        raw = [
            {"name": "eDP-1", "width": 1920, "height": 1080,
             "refreshRate": 144.0, "disabled": True},
            {"name": "FALLBACK", "width": 1920, "height": 1080,
             "refreshRate": 60.0, "disabled": False},
        ]
        detector = DisplayDetector.__new__(DisplayDetector)
        import winp.detector as det

        original = det.hypr.monitors
        det.hypr.monitors = lambda include_disabled=True: raw
        try:
            state = detector.read()
        finally:
            det.hypr.monitors = original

        self.assertEqual([m.name for m in state.monitors], ["eDP-1"])
        self.assertEqual(state.enabled, [])
        self.assertTrue(state.blacked_out)

    def test_verify_rejects_a_layout_that_only_left_the_placeholder(self):
        rb = RollbackManager(FakeDetector(DisplayState([mon("eDP-1", disabled=True)])))
        ok, reason = rb.verify({"eDP-1"})
        self.assertFalse(ok)
        self.assertIn("no enabled output", reason)
