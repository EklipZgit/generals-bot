"""Unit tests for BotModules/BotSplitRecapture.py - the committed split-recapture
planner for contested friendly cities.

Live regression fixtures (Tests/test_CityContestation.py):
  GameContinuationEntries/should_split_recapture_both_contested_cities_off_common_tile___1DYwJ6vgp---0--656.txtmap
  GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.txtmap
"""
import time
import typing

from BotModules.BotSplitRecapture import (
    CityRecapturePlan,
    build_split_recapture_plan,
    _compute_leg_needed_send,
    _estimate_junction_hold,
    _fund_leg_by_halves,
    _reconstruct_path,
    _leg_hop_preference,
)
from Tests.TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


SHARED_CORRIDOR_MAP = """
|    |    |    |    |    |    |    |    |
aG20
a100
                         bC5

               bC5
                                   bG20
|    |    |    |    |    |    |    |    |
turn=100
player_index=0
bot_target_player=1
mode=1v1
"""
"""a100 stack at (0,1); enemy cities at (5,2) and (3,4). Every shortest path to
both runs through (3,2) - the deepest common tile, sDist 4."""


DIVERGING_MAP = """
|    |    |    |    |    |    |    |    |    |
                    aG20
bC5                 a100                bC5
bG20
|    |    |    |    |    |    |    |    |    |
turn=100
player_index=0
bot_target_player=1
mode=1v1
"""
"""Source a100 at (4,1); enemy cities (0,1) and (8,1) in opposite directions -
the only common tile is the source itself, forcing an immediate split."""


MAP_656 = 'GameContinuationEntries/should_split_recapture_both_contested_cities_off_common_tile___1DYwJ6vgp---0--656.txtmap'
MAP_671 = 'GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.txtmap'


class SplitRecaptureUnitTests(TestBase):
    """Planner-geometry and army-accounting tests for build_split_recapture_plan."""

    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        super().__init__(methodName)

    def _load_str(self, mapData: str) -> typing.Tuple[MapBase, Tile, Tile]:
        return self.load_map_and_generals_from_string(mapData, 100, fill_out_tiles=False)

    def _build(self, map: MapBase, source: Tile, targets: typing.List[Tile], hold_by_tile: typing.Dict[Tile, int] | None = None) -> CityRecapturePlan | None:
        return build_split_recapture_plan(map, 0, source, targets, hold_by_tile or {})

    # ------------------------------------------------------------------
    # Pure math helpers
    # ------------------------------------------------------------------

    def test_compute_leg_needed_send__accounts_hops_garrisons_and_merges(self):
        mapData = """
|    |    |    |    |    |    |    |    |
aG20
a1   a1   a1   bC5
bG20
|    |    |    |    |    |    |    |    |
turn=100
player_index=0
bot_target_player=1
mode=1v1
"""
        map, general, enemyGeneral = self._load_str(mapData)
        junction = map.At(0, 1)
        target = map.At(3, 1)
        tmat = map.distance_mapper.get_tile_dist_matrix(target)
        leg_path = _reconstruct_path(map, 0, junction, tmat, _leg_hop_preference)
        self.assertEqual([map.At(1, 1), map.At(2, 1), map.At(3, 1)], leg_path)
        # needed = margin 2 + (1 - 1 a1) + (1 - 1 a1) + (1 + 5 city) = 8
        self.assertEqual(8, _compute_leg_needed_send(map, 0, leg_path))

    def test_fund_leg_by_halves__single_half_funds(self):
        result = _fund_leg_by_halves(needed_send=10, remaining=100, hold=0, first_hop_hostile_army=0)
        self.assertEqual((1, 50, 50), result)

    def test_fund_leg_by_halves__accumulates_when_one_half_insufficient(self):
        # halves: 50 -> pool 50, rem 50; 25 -> pool 75 >= 60
        result = _fund_leg_by_halves(needed_send=60, remaining=100, hold=0, first_hop_hostile_army=0)
        self.assertEqual((2, 75, 25), result)

    def test_fund_leg_by_halves__respects_hold_floor(self):
        # second half would drop the junction below hold 30 -> unfundable
        result = _fund_leg_by_halves(needed_send=60, remaining=100, hold=30, first_hop_hostile_army=0)
        self.assertIsNone(result)

    def test_fund_leg_by_halves__hostile_first_hop_must_be_taken_by_first_half(self):
        # first half 25 cannot take the 30 garrison -> dies, no accumulation
        result = _fund_leg_by_halves(needed_send=10, remaining=50, hold=0, first_hop_hostile_army=30)
        self.assertIsNone(result)
        # first half 40 takes it: pool = 40 - 30 = 10
        result = _fund_leg_by_halves(needed_send=10, remaining=80, hold=0, first_hop_hostile_army=30)
        self.assertEqual((1, 10, 40), result)

    # ------------------------------------------------------------------
    # Junction detection
    # ------------------------------------------------------------------

    def test_junction__deepest_common_tile_on_shared_corridor(self):
        map, general, enemyGeneral = self._load_str(SHARED_CORRIDOR_MAP)
        source = map.At(0, 1)
        targets = [map.At(5, 2), map.At(3, 4)]
        plan = self._build(map, source, targets)
        self.assertIsNotNone(plan)
        self.assertEqual(map.At(3, 2), plan.junction)
        self.assertEqual(4, len(plan.march_tiles))
        self.assertEqual(map.At(3, 2), plan.march_tiles[-1])
        self.assertEqual(2, len(plan.legs))

    def test_junction__diverging_paths_split_at_source(self):
        map, general, enemyGeneral = self._load_str(DIVERGING_MAP)
        source = map.At(4, 1)
        targets = [map.At(0, 1), map.At(8, 1)]
        plan = self._build(map, source, targets)
        self.assertIsNotNone(plan)
        self.assertEqual(source, plan.junction)
        self.assertEqual(0, len(plan.march_tiles))
        self.assertEqual(2, len(plan.legs))

    def test_junction__single_target_junction_is_target_itself(self):
        map, general, enemyGeneral = self._load_str(DIVERGING_MAP)
        source = map.At(4, 1)
        plan = self._build(map, source, [map.At(0, 1)])
        self.assertIsNotNone(plan)
        # single target: the deepest common tile is the city itself - the march
        # lands the capture directly
        self.assertEqual(map.At(0, 1), plan.junction)
        self.assertEqual(map.At(3, 1), plan.next_move.dest)
        self.assertFalse(plan.next_move.move_half)

    # ------------------------------------------------------------------
    # Move emission
    # ------------------------------------------------------------------

    def test_next_move__marches_toward_junction(self):
        map, general, enemyGeneral = self._load_str(SHARED_CORRIDOR_MAP)
        source = map.At(0, 1)
        plan = self._build(map, source, [map.At(5, 2), map.At(3, 4)])
        self.assertIsNotNone(plan)
        self.assertEqual(source, plan.next_move.source)
        self.assertFalse(plan.next_move.move_half)

    def test_next_move__at_junction_emits_half_toward_nearest_leg(self):
        map, general, enemyGeneral = self._load_str(DIVERGING_MAP)
        source = map.At(4, 1)
        plan = self._build(map, source, [map.At(0, 1), map.At(8, 1)])
        self.assertIsNotNone(plan)
        self.assertEqual(source, plan.next_move.source)
        # legs tie on length and need; the first-listed target's leg gets the
        # half - its first hop is (3,1) toward city (0,1)
        self.assertEqual(map.At(3, 1), plan.next_move.dest)
        self.assertTrue(plan.next_move.move_half)

    # ------------------------------------------------------------------
    # Feasibility / negatives
    # ------------------------------------------------------------------

    def test_infeasible__insufficient_army_returns_none(self):
        mapData = """
|    |    |    |    |    |    |    |    |
aG20
a10
                         bC5

               bC5
                                   bG20
|    |    |    |    |    |    |    |    |
turn=100
player_index=0
bot_target_player=1
mode=1v1
"""
        map, general, enemyGeneral = self._load_str(mapData)
        plan = self._build(map, map.At(0, 1), [map.At(5, 2), map.At(3, 4)])
        self.assertIsNone(plan)

    def test_infeasible__unreachable_targets_filtered(self):
        mapData = """
|    |    |    |    |    |    |    |    |
aG20                               M
a100 M    M    M    M    M    M    bC5  M
                    bC5            M
               bG20
|    |    |    |    |    |    |    |    |
turn=100
player_index=0
bot_target_player=1
mode=1v1
"""
        map, general, enemyGeneral = self._load_str(mapData)
        source = map.At(0, 1)
        # (7,1) is pocketed by mountains on all sides -> unreachable
        plan = self._build(map, source, [map.At(7, 1), map.At(4, 2)])
        self.assertIsNotNone(plan)
        self.assertEqual(1, len(plan.legs))
        self.assertEqual(map.At(4, 2), plan.legs[0].target)

    def test_infeasible__enemy_source_returns_none(self):
        map, general, enemyGeneral = self._load_str(DIVERGING_MAP)
        plan = self._build(map, map.At(0, 1), [map.At(8, 1)])
        self.assertIsNone(plan)

    def test_infeasible__hold_garrison_can_block_every_send(self):
        map, general, enemyGeneral = self._load_str(DIVERGING_MAP)
        source = map.At(4, 1)
        source.isCity = True
        source._recalc_derived()
        targets = [map.At(0, 1), map.At(8, 1)]
        # hold 90: the first half (50) already breaches it -> no leg funds
        plan = self._build(map, source, targets, hold_by_tile={source: 90})
        self.assertIsNone(plan)
        # hold 5: junction==source split goes through as a half send
        plan = self._build(map, source, targets, hold_by_tile={source: 5})
        self.assertIsNotNone(plan)
        self.assertTrue(plan.next_move.move_half)

    # ------------------------------------------------------------------
    # Live-fixture geometry
    # ------------------------------------------------------------------

    def test_656__junction_is_13_16_and_march_heads_down_the_corridor(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_656, 656, fill_out_tiles=True)
        source = map.At(15, 15)
        targets = [map.At(11, 16), map.At(13, 17)]
        plan = self._build(map, source, targets)
        self.assertIsNotNone(plan)
        self.assertEqual(map.At(13, 16), plan.junction)
        self.assertEqual(2, len(plan.legs))
        self.assertEqual(map.At(15, 16), plan.next_move.dest)
        self.assertFalse(plan.next_move.move_half)
        self.assertEqual([map.At(15, 16), map.At(14, 16), map.At(13, 16)], plan.march_tiles)

    def test_656__junction_army_accounts_the_b19_garrison(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_656, 656, fill_out_tiles=True)
        source = map.At(15, 15)
        plan = self._build(map, source, [map.At(11, 16), map.At(13, 17)])
        self.assertIsNotNone(plan)
        # send 136 -> 15,16(b1): 135 -> 14,16(b1): 133 -> 13,16(b19): 113
        self.assertEqual(113, plan.army_at_junction)
        leg_targets = {leg.target for leg in plan.legs}
        self.assertEqual({map.At(11, 16), map.At(13, 17)}, leg_targets)

    def test_671__threatened_source_city_emits_half_toward_city_leg(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_671, 671, fill_out_tiles=True)
        source = map.At(11, 16)
        targets = [map.At(13, 17), map.At(11, 10)]
        hold = _estimate_junction_hold(map, 0, source, set(targets))
        plan = self._build(map, source, targets, hold_by_tile={source: hold})
        self.assertIsNotNone(plan)
        self.assertEqual(source, plan.junction)
        self.assertGreaterEqual(hold, 5)
        self.assertTrue(plan.next_move.move_half)
        self.assertEqual(map.At(12, 16), plan.next_move.dest)
        self.assertEqual(map.At(13, 17), plan.legs[0].target)
        self.assertEqual(1, plan.legs[0].halves_used)

    def test_671__double_half_funds_oversized_garrison(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_671, 671, fill_out_tiles=True)
        source = map.At(11, 16)
        target = map.At(13, 17)
        target.army = 70
        target._recalc_derived()
        targets = [target, map.At(11, 10)]
        # the recapture targets' own garrisons are excluded from the hold scan -
        # a 70-army target city is the objective, not a threat to the garrison
        hold = _estimate_junction_hold(map, 0, source, set(targets))
        plan = self._build(map, source, targets, hold_by_tile={source: hold})
        self.assertIsNotNone(plan)
        self.assertTrue(plan.next_move.move_half)
        self.assertEqual(map.At(12, 16), plan.next_move.dest)
        self.assertEqual(target, plan.legs[0].target)
        self.assertEqual(2, plan.legs[0].halves_used)

    def test_671__single_target_double_half_via_source_junction_fallback(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_671, 671, fill_out_tiles=True)
        source = map.At(11, 16)
        target = map.At(13, 17)
        target.army = 70
        target._recalc_derived()
        hold = _estimate_junction_hold(map, 0, source, {target})
        # single target: the deep junction IS the city - a lone half-march dies
        # against 70, so the plan must fall back to repeated halves off the source
        plan = self._build(map, source, [target], hold_by_tile={source: hold})
        self.assertIsNotNone(plan)
        self.assertEqual(source, plan.junction)
        self.assertTrue(plan.next_move.move_half)
        self.assertEqual(2, plan.legs[0].halves_used)

    def test_671__hold_estimate_sees_inbound_b4(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_671, 671, fill_out_tiles=True)
        hold = _estimate_junction_hold(map, 0, map.At(11, 16))
        # b4 at (12,15) is 2 hops out -> arrival estimate 3, + buffer 3 -> 6
        self.assertEqual(6, hold)

    # ------------------------------------------------------------------
    # Efficiency
    # ------------------------------------------------------------------

    def test_efficiency__plan_search_is_cheap_on_real_map(self):
        map, general, enemyGeneral = self.load_map_and_generals(MAP_656, 656, fill_out_tiles=True)
        source = map.At(15, 15)
        targets = [map.At(11, 16), map.At(13, 17)]
        # warm the distance-mapper cache
        self._build(map, source, targets)
        start = time.perf_counter()
        iterations = 50
        for _ in range(iterations):
            self._build(map, source, targets)
        elapsed = (time.perf_counter() - start) / iterations
        self.assertLess(elapsed, 0.010, f'plan build took {elapsed * 1000:.1f}ms avg - too slow for the funnel')
