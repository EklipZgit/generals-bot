import unittest

import ExpandUtils
from UnitTests.test_fix_expandutils_zerodiv import _StubPath, _StubTile


class ExpandUtilsCaptureCountsTests(unittest.TestCase):
    """Direct accounting tests for ExpandUtils._get_capture_counts."""

    def test_value_override_does_not_invent_enemy_tile_captures(self):
        friendly = _StubTile(tile_index=1, x=1, player=1, army=5, isNeutral=False)
        enemy_plain = _StubTile(tile_index=2, x=2, player=0, army=1, isNeutral=False)
        enemy_city = _StubTile(tile_index=3, x=3, player=0, army=5, isCity=True, isNeutral=False)
        neutral_plain = _StubTile(tile_index=4, x=4, player=-1, army=0)
        neutral_city = _StubTile(tile_index=5, x=5, player=-1, army=5, isCity=True)
        path = _StubPath([friendly, enemy_plain, enemy_city, neutral_plain, neutral_city], econ_value=100.0)

        result = ExpandUtils._get_capture_counts(
            searchingPlayer=1,
            friendlyPlayers=[1],
            targetPlayers=[0],
            mainPath=path,
            otherPaths=[],
            negativeTiles=set(),
            valueOverrides={path: (100.0, path.length)},
        )

        self.assertEqual(2, result.enemy_captured, 'override econ must not become phantom enemy tile captures')
        self.assertEqual(1, result.enemy_cities_captured)
        self.assertEqual(2, result.neutral_captured, 'override econ must not become phantom neutral tile captures')
        self.assertEqual(1, result.neutral_cities_captured)
        self.assertEqual(path.length, result.turns_used)
        self.assertEqual(
            49,
            result.enemy_capture_value_equivalents,
            'override econ remains available to legacy capacity heuristics without corrupting physical capture counts')
