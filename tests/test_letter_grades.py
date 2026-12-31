"""Tests for letter-grade helpers in core."""

import pytest

from canvas_sak.core import points_to_letter


class TestPointsToLetter:
    def test_zero_returns_F_not_WU(self):
        """Bug repro: a literal 0 used to return 'WU' (withdrew unauthorized)
        because of the `if not points` early return. A real failing student
        with 0 points should be an F."""
        assert points_to_letter(0, 0) == "F"
        assert points_to_letter(0.0, 0) == "F"

    def test_none_returns_WU(self):
        """Missing/None grades still indicate no submission."""
        assert points_to_letter(None, 0) == "WU"

    def test_letter_thresholds_match_table(self):
        assert points_to_letter(96, 0) == "A+"
        assert points_to_letter(93, 0) == "A"
        assert points_to_letter(90, 0) == "A-"
        assert points_to_letter(86, 0) == "B+"
        assert points_to_letter(83, 0) == "B"
        assert points_to_letter(80, 0) == "B-"
        assert points_to_letter(76, 0) == "C+"
        assert points_to_letter(73, 0) == "C"
        assert points_to_letter(70, 0) == "C-"
        assert points_to_letter(60, 0) == "D-"
        assert points_to_letter(59, 0) == "F"

    def test_round_is_added(self):
        assert points_to_letter(89, 1) == "A-"
