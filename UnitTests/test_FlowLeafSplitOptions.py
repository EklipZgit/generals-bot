import unittest

from BehaviorAlgorithms.ExpansionPlanPersistence import (
    advance_and_prune_cached_flow_options,
    advance_and_revalue_options,
    deserialize_persisted_options,
    extract_persisted_option,
    serialize_persisted_options,
)
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2, get_tile_army_mapmatrix
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL
from BotModules.BotExpansionOps import BotExpansionOps
from MapMatrix import MapMatrix
from Models.Move import Move
from Path import MoveListPath, Path
from base.client.map import MapBase, Tile


class FlowLeafSplitOptionsTests(unittest.TestCase):
    __slots__ = ('map', 'source', 'enemy', 'neutral', 'bonus')

    def setUp(self) -> None:
        """A friendly 4 can send 2 into an enemy 1, then 1 into a neutral 0."""
        rows = [[Tile(x, y, tileIndex=y * 3 + x) for x in range(3)] for y in range(3)]
        self.source = rows[1][1]
        self.source.player = 0
        self.source.army = 4
        self.enemy = rows[2][1]
        self.enemy.player = 1
        self.enemy.army = 1
        self.neutral = rows[0][1]
        self.map = MapBase(0, None, ['a', 'b'], 89, rows, '')
        self.bonus = MapMatrix(self.map, 0.0)
        self.bonus.raw[self.enemy.tile_index] = 0.1
        self.bonus.raw[self.neutral.tile_index] = 0.05

    def _build_options(self, turns: int = 2, blocked: frozenset[Tile] = frozenset()) -> list[Path]:
        """Deliberately supply neutral first; reverse split order is unaffordable."""
        return BotExpansionOps._build_flow_leaf_capture_options(
            self.map, [Move(self.source, self.neutral, True), Move(self.source, self.enemy, True)],
            turns, blocked, frozenset(), self.bonus, get_tile_army_mapmatrix(self.map), allowHalf=True)

    def test_knapsacks_ordered_split_and_keeps_both_single_captures(self) -> None:
        """Only the bundle can take both captures without double-spending the stack."""
        options = self._build_options()
        singles = {p.get_first_move().dest: p for p in options if p.length == 1}
        self.assertEqual({self.enemy, self.neutral}, singles.keys())
        self.assertTrue(singles[self.enemy].get_first_move().move_half)
        self.assertEqual(1, singles[self.enemy].value)
        split, = [p for p in options if p.length == 2]
        self.assertIsInstance(split, MoveListPath)
        moves = split.get_move_list()
        self.assertEqual([Move(self.source, self.enemy, True), Move(self.source, self.neutral)], moves)
        self.assertEqual([2, 1], [m.army_moved for m in moves])
        self.assertEqual({self.source, self.enemy, self.neutral}, split.tileSet)
        self.assertAlmostEqual(ITERATIVE_EXPANSION_EN_CAP_VAL + 1.15, split.econValue)

        expander = ArmyFlowExpanderV2(self.map)
        externals = expander._convert_additional_options_to_external(options, 2)
        result = expander._solve_grouped_knapsack([], 2, externals, freed_turn_price=0.0)
        self.assertEqual([split], [item.plan for item in result.values()])

    def test_rejects_unaffordable_or_blocked_followup_before_knapsacking(self) -> None:
        """Retain the legal solo bids when the pair cannot be played."""
        self.neutral.army = 1
        options = self._build_options()
        self.assertEqual([1, 1], [p.length for p in options])
        self.neutral.army = 0
        blocked = self._build_options(blocked=frozenset({self.neutral}))
        self.assertEqual([Move(self.source, self.enemy, True)], [p.get_first_move() for p in blocked])
        self.assertEqual([1, 1], [p.length for p in self._build_options(turns=1)])

    def test_ordered_leaf_split_round_trips_and_advances_only_the_executed_head(self) -> None:
        """A dropped, wrong-size, or out-of-order submission cannot eat the half step."""
        split, = [p for p in self._build_options() if p.length == 2]
        record = extract_persisted_option(split, 89)
        restored = deserialize_persisted_options(serialize_persisted_options([record]))
        self.assertEqual((0,), restored[0].segment_starts)
        self.assertEqual(frozenset({0}), restored[0].half_move_indices)
        pending = advance_and_revalue_options(self.map, restored, None, 0, self.bonus, ITERATIVE_EXPANSION_EN_CAP_VAL)
        self.assertEqual(split.get_move_list(), pending[0].get_move_list())
        self.assertEqual(1, len(pending[0].flow_paths))
        for wrongMove in (Move(self.source, self.enemy), Move(self.source, self.neutral)):
            with self.subTest(move=wrongMove):
                self.assertEqual([], advance_and_revalue_options(
                    self.map, restored, wrongMove, 0, self.bonus, ITERATIVE_EXPANSION_EN_CAP_VAL))

        # Feed the same half-send through the map delta path, first with no
        # board change (dropped), then with the actual two-army capture.
        general = self.map.At(0, 0)
        general.player = 0
        general.isGeneral = True
        self.map.generals[0] = general
        self.map.army_moved_grid = [[False] * self.map.cols for _ in range(self.map.rows)]
        for tile in (self.source, self.enemy):
            tile.visible = True
            tile.delta.oldArmy = tile.army
            tile.delta.oldOwner = tile.delta.newOwner = tile.player
        self.map.turn = 90
        self.map.general_trade = None
        self.map.general_trades = []
        submitted = (self.source, self.enemy, True)
        self.map.last_player_index_submitted_move = submitted
        self.map.detect_movement_and_populate_unexplained_diffs()
        self.assertIsNone(self.map.players[0].last_move)
        self.assertIsNone(self.map.last_player_index_submitted_move)

        self.map.last_player_index_submitted_move = submitted
        self.source.army = 2
        self.source.delta.armyDelta = self.source.delta.unexplainedDelta = -2
        self.enemy.player = self.enemy.delta.newOwner = 0
        self.enemy.delta.armyDelta = self.enemy.delta.unexplainedDelta = -2
        self.map.detect_movement_and_populate_unexplained_diffs()
        confirmed = self.map.players[0].last_move
        self.assertEqual(submitted, confirmed)
        head = Move(*confirmed)

        resumed = advance_and_revalue_options(self.map, restored, head, 0, self.bonus, ITERATIVE_EXPANSION_EN_CAP_VAL)
        self.assertEqual([Move(self.source, self.neutral)], resumed[0].get_move_list())
        self.assertAlmostEqual(1.05, resumed[0].econValue)
        cached = [split]
        advance_and_prune_cached_flow_options(cached, {self.source, self.enemy}, head, self.map, 0, self.bonus)
        self.assertEqual(resumed[0].get_move_list(), cached[0].get_move_list())
        self.assertAlmostEqual(resumed[0].econValue, cached[0].econValue)
