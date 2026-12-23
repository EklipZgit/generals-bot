from types import SimpleNamespace
from unittest import TestCase

from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from Models import Move
from Strategy.CaptureLineTracker import CaptureLineTracker
from base.client.map import MapBase
from base.client.tile import Tile


class CaptureLineTrackerTests(TestCase):
    """Direct contract coverage for TilePlanInterface move lists containing None waits."""

    def test_process_plan_tolerates_none_waiting_moves(self) -> None:
        source = Tile(0, 0, tile=0, player=0, army=10, isCity=True, tileIndex=0)
        middle = Tile(1, 0, tile=0, player=1, army=1, tileIndex=1)
        end = Tile(2, 0, tile=0, player=1, army=1, tileIndex=2)
        for tile in (source, middle, end):
            tile.discovered = True
        board = MapBase(0, None, ['friendly', 'enemy'], 50, [[source, middle, end]], '')
        first = Move(source, middle)
        second = Move(middle, end)
        plan = First25ExpansionPlanOption([first, None, second], 1, 0, 10, 0.0)
        plan.econValue = 2.0
        expansion_options = SimpleNamespace(all_paths=[plan])
        tracker = CaptureLineTracker(board)

        tracker.process_plan(1, expansion_options)

        options = tracker.options_by_tile[source.tile_index]
        self.assertEqual(1, len(options))
        option = options[0]
        self.assertEqual(0, option.min_turns)
        self.assertEqual(3, option.max_turns)
        self.assertEqual(1, option.final_cap_sequence_length)
        self.assertIn(middle.tile_index, option.all_tiles)
        self.assertIn(end.tile_index, option.all_tiles)
