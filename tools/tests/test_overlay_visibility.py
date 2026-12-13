"""Regression: Tempest paints overlay roots even when the root is hidden."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2] / "engine" / "integration"


class OverlayVisibilityTests(unittest.TestCase):
    def test_input_child_is_hidden_on_close_and_shown_on_open(self):
        src = (ROOT / "player_input.cpp").read_text(encoding="utf-8")
        opened = src.split("bool PlayerInput::open(", 1)[1].split("void PlayerInput::setAutoSubmit", 1)[0]
        closed = src.split("void PlayerInput::close()", 1)[1].split("void PlayerInput::release()", 1)[0]
        self.assertIn("panel->setVisible(true)", opened)
        self.assertIn("panel->setVisible(false)", closed)
        self.assertIn("line->setFocus(false)", closed)

    def test_journal_child_tracks_visibility(self):
        src = (ROOT / "line_board.cpp").read_text(encoding="utf-8")
        show = src.split("void LineBoard::show(", 1)[1].split("void LineBoard::hide()", 1)[0]
        hide = src.split("void LineBoard::hide()", 1)[1].split("void LineBoard::relayoutIfNeeded()", 1)[0]
        self.assertIn("panel->setVisible(true)", show)
        self.assertIn("panel->setVisible(false)", hide)


if __name__ == "__main__":
    unittest.main()
