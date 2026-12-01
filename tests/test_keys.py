"""Keyboard navigation tests driven against a real (unmapped) GTK window.

ydotoold is not running on this machine, so instead of synthesising input we
construct the actual window and call its key handler, which is the code a real
keypress reaches.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from winp.mode_manager import (  # noqa: E402
    DUPLICATE,
    EXTEND,
    PC_ONLY,
    SECOND_ONLY,
)
from winp.ui import APP_ID, DisplayWindow  # noqa: E402

from test_plans import LAPTOP_MODES, QHD_MODES, manager_with_temp_state, mon  # noqa: E402
from winp.detector import DisplayState  # noqa: E402


class FakeManager:
    """A DisplayModeManager stand-in with a scripted topology."""

    def __init__(self, state):
        self.state = state
        self.applied = []
        real = manager_with_temp_state()
        self.memory = real.memory
        self._real = real

    def read(self):
        return self.state

    def current_mode(self, state=None):
        return self._real.current_mode(state or self.state)

    def available_modes(self, state=None):
        return self._real.available_modes(state or self.state)

    def apply(self, mode, position=None, state=None):
        self.applied.append((mode, position))
        return "applied"

    def restore_previous(self):
        self.applied.append(("restore", None))
        return "restored"


def press(window, keyval):
    return window.on_key(None, keyval, 0, 0)


class KeyNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Gtk.Application(
            application_id=APP_ID + ".test",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        cls.app.register(None)

    def make_window(self, state):
        manager = FakeManager(state)
        window = DisplayWindow(self.app, manager)
        return window, manager

    def dual_state(self):
        return DisplayState([
            mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES),
            mon("DP-1", 2560, 1440, 60.0, QHD_MODES, x=1920),
        ])

    # ---- navigation ---------------------------------------------------

    def test_down_and_up_move_the_selection(self):
        window, _ = self.make_window(self.dual_state())
        window.select(0)
        press(window, Gdk.KEY_Down)
        self.assertEqual(window.selected, 1)
        press(window, Gdk.KEY_Up)
        self.assertEqual(window.selected, 0)

    def test_selection_wraps_around(self):
        window, _ = self.make_window(self.dual_state())
        window.select(3)
        press(window, Gdk.KEY_Down)
        self.assertEqual(window.selected, 0)

    def test_navigation_skips_unavailable_modes(self):
        """With no external monitor only PC-screen-only is selectable."""
        solo = DisplayState([mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES)])
        window, _ = self.make_window(solo)
        window.select(0)
        press(window, Gdk.KEY_Down)
        self.assertEqual(window.cards[window.selected].mode, PC_ONLY)

    def test_arrows_cycle_position_only_on_extend(self):
        window, _ = self.make_window(self.dual_state())
        extend_index = [c.mode for c in window.cards].index(EXTEND)
        window.select(extend_index)
        start = window.position
        press(window, Gdk.KEY_Right)
        self.assertNotEqual(window.position, start)
        self.assertEqual(window.selected, extend_index)  # selection unchanged

        pc_index = [c.mode for c in window.cards].index(PC_ONLY)
        window.select(pc_index)
        held = window.position
        press(window, Gdk.KEY_Right)
        self.assertEqual(window.position, held)          # position unchanged
        self.assertNotEqual(window.selected, pc_index)   # moved instead

    def test_position_cycles_through_all_four_sides(self):
        window, _ = self.make_window(self.dual_state())
        window.select([c.mode for c in window.cards].index(EXTEND))
        seen = {window.position}
        for _ in range(4):
            press(window, Gdk.KEY_Right)
            seen.add(window.position)
        self.assertEqual(seen, {"right", "left", "above", "below"})

    # ---- activation ---------------------------------------------------

    def test_enter_applies_the_selected_mode(self):
        window, manager = self.make_window(self.dual_state())
        window.select([c.mode for c in window.cards].index(DUPLICATE))
        press(window, Gdk.KEY_Return)
        self.assertEqual(manager.applied[0][0], DUPLICATE)

    def test_number_keys_apply_directly(self):
        window, manager = self.make_window(self.dual_state())
        press(window, Gdk.KEY_4)
        self.assertEqual(manager.applied[0][0], SECOND_ONLY)

    def test_number_key_for_an_unavailable_mode_does_nothing(self):
        solo = DisplayState([mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES)])
        window, manager = self.make_window(solo)
        press(window, Gdk.KEY_2)
        self.assertEqual(manager.applied, [])

    def test_extend_passes_the_chosen_position(self):
        window, manager = self.make_window(self.dual_state())
        window.select([c.mode for c in window.cards].index(EXTEND))
        window.position = "below"
        press(window, Gdk.KEY_Return)
        self.assertEqual(manager.applied[0], (EXTEND, "below"))

    def test_r_restores_the_previous_configuration(self):
        window, manager = self.make_window(self.dual_state())
        press(window, Gdk.KEY_r)
        self.assertEqual(manager.applied[0][0], "restore")

    def test_escape_is_handled(self):
        window, _ = self.make_window(self.dual_state())
        self.assertTrue(press(window, Gdk.KEY_Escape))

    def test_keys_are_ignored_while_an_apply_is_in_flight(self):
        """Double-presses must not queue a second modeset."""
        window, manager = self.make_window(self.dual_state())
        window.busy = True
        press(window, Gdk.KEY_Return)
        self.assertEqual(manager.applied, [])

    def test_unhandled_key_is_passed_through(self):
        window, _ = self.make_window(self.dual_state())
        self.assertFalse(press(window, Gdk.KEY_F7))

    # ---- presentation -------------------------------------------------

    def test_current_mode_is_badged(self):
        window, _ = self.make_window(self.dual_state())
        badged = [c.mode for c in window.cards if c.badge.get_visible()]
        self.assertEqual(badged, [EXTEND])

    def test_unavailable_cards_are_insensitive_and_explain_why(self):
        solo = DisplayState([mon("eDP-1", 1920, 1080, 144.0, LAPTOP_MODES)])
        window, _ = self.make_window(solo)
        for card in window.cards:
            if card.mode == PC_ONLY:
                self.assertTrue(card.get_sensitive())
            else:
                self.assertFalse(card.get_sensitive())
                self.assertIn("No external monitor", card.sub.get_text())

    def test_monitor_rows_show_name_mode_and_position(self):
        window, _ = self.make_window(self.dual_state())
        texts = []
        row = window.monitor_box.get_first_child()
        while row is not None:
            child = row.get_first_child()
            while child is not None:
                texts.append(child.get_text())
                child = child.get_next_sibling()
            row = row.get_next_sibling()
        joined = " | ".join(texts)
        self.assertIn("Built-in display", joined)
        self.assertIn("1920x1080 @ 144 Hz", joined)
        self.assertIn("DP-1", joined)
        self.assertIn("2560x1440 @ 60 Hz", joined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
