"""Behavioral tests for BehaviorAlgorithms/FlowExpansionCaptureOptimizer.py.

Every optimizer result is replayed through GameSimulatorHost on a fresh
authoritative map via FlowExpansionProof.replay_flow_moves, so submitted
source/dest/half flags and exact end (owner, army) are verified by the real
simulator - no mocks. Fixtures use the same 5-char txtmap builder style as
Tests/test_FlowExpansionGatherCapturePlanConverter.py.
"""

import unittest

from Algorithms.TileIslandBuilder import TileIsland, TileIslandBuilder
from BehaviorAlgorithms.ExpansionPlanPersistence import (
    PersistedExpansionPlanOption,
    ReinjectedPlanOption,
    advance_and_revalue_options,
    deserialize_persisted_options,
    extract_persisted_option,
    serialize_persisted_options,
)
from BehaviorAlgorithms.Flow.FlowGraphModels import IslandFlowNode
from BehaviorAlgorithms.FlowExpansion import (
    ArmyFlowExpanderV2,
    EnrichedFlowTurnsEntry,
    FlowBorderPairKey,
    FlowTurnsEntry,
)
from BehaviorAlgorithms.FlowExpansionCaptureOptimizer import (
    FlowExpansionCapturePlan,
    _bfs_candidates,
    optimize_flow_expansion_capture,
)
from BehaviorAlgorithms.IterativeExpansion import (
    ITERATIVE_EXPANSION_EN_CAP_VAL,
    FlowGraphMethod,
)
from BoardAnalyzer import BoardAnalyzer
from FlowExpansionProof import ProofCoord, replay_flow_moves
from Gather.GatherCapturePlan import GatherCapturePlan
from MapMatrix import MapMatrix
from Models import Move
from Models.GatherTreeNode import GatherTreeNode
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


class FlowExpansionCaptureOptimizerTests(TestBase):
    """Direct optimize_flow_expansion_capture calls on real txtmap fixtures."""

    @staticmethod
    def _map_data(width: int, height: int, cells: dict[tuple[int, int], str]) -> str:
        """Build map text from typed (x, y) -> token cells on a 5-char pitch."""
        cells = dict(cells)
        free = [(x, y) for y in range(height) for x in range(width) if (x, y) not in cells]
        assert len(free) >= 2, 'fixture map needs two free cells for generals'
        cells[free[0]] = 'aG1'
        cells[free[1]] = 'bG1'
        border = '|' + '    |' * width
        rows = [border]
        for y in range(height):
            rows.append(''.join(cells.get((x, y), '').ljust(5) for x in range(width)))
        rows.append(border)
        return '\n'.join(rows) + '\nbot_target_player=1\n'

    def _load(self, mapData: str):
        return self.load_map_and_generals_from_string(mapData, turn=100, fill_out_tiles=False)

    @staticmethod
    def _can_enter_all(_src: Tile, _dst: Tile) -> bool:
        return True

    @staticmethod
    def _tiles(map, coords) -> set[Tile]:
        return {map.GetTile(x, y) for x, y in coords}

    def _materialize_case(
            self, mapData: str,
            friendly_islands: tuple[tuple[ProofCoord, ...], ...],
            target_islands: tuple[tuple[ProofCoord, ...], ...],
            turns: int, expected_overkill: int,
            pass_through_islands: tuple[tuple[ProofCoord, ...], ...] = (),
            econ_value: float = 0.0,
            gathered_army: int = 20):
        """Run the real ArmyFlowExpanderV2._materialize_plans on synthetic islands.

        Mirrors Tests/test_FlowExpansionGatherCapturePlanConverter.py::
        test_materialize_produces_three_disjoint_plans: a BoardAnalyzer +
        TileIslandBuilder are rebuilt so _materialize_plans sees the same
        intergeneral analysis the production path provides, then hand-built
        TileIslands/FlowTurnsEntry/EnrichedFlowTurnsEntry feed one
        FlowBorderPairKey solution. expected_overkill is expressed through
        the real inputs _get_effective_gathered_army_for_capture_entry reads:
        gather_entry.gathered_army minus capture_entry.required_army (no
        enemy cities in these fixtures, so no growth penalty applies).
        pass_through_islands become capture-side nodes whose island.team ==
        expander.team, i.e. originally-owned target pass-throughs.
        Returns (map, plans, capture_entry).
        """
        map, general, enemy_general = self._load(mapData)
        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemy_general, possibleSpawns=None)
        builder = TileIslandBuilder(
            map, analysis.intergeneral_analysis, averageTileIslandSize=5)
        builder.recalculate_tile_islands(enemy_general)

        expander = ArmyFlowExpanderV2(map)
        expander.method = FlowGraphMethod.OrToolsSimpleMinCost
        expander.friendlyGeneral = general
        expander.target_team = map.team_ids_by_player_index[enemy_general.player]
        expander.enemyGeneral = enemy_general
        expander.island_builder = builder

        friendly = [TileIsland(self._tiles(map, coords), expander.team)
                    for coords in friendly_islands]
        hostile = [TileIsland(self._tiles(map, coords), -1)
                   for coords in target_islands]
        pass_through = [TileIsland(self._tiles(map, coords), expander.team)
                        for coords in pass_through_islands]
        # Selected tiles must read visible/raw army exactly like the
        # converter fixtures so fog allowance stays 0 and _get_tile_army is
        # the file value.
        for island in friendly + hostile + pass_through:
            for t in island.tile_set:
                t.visible = True

        required_army = gathered_army - expected_overkill
        gather_entry = FlowTurnsEntry(
            turns=1, required_army=0, econ_value=0.0, army_remaining=0,
            gathered_army=gathered_army,
            included_friendly_flow_nodes=tuple(
                IslandFlowNode(i, 0) for i in friendly),
            included_target_flow_nodes=(),
            incomplete_friendly_island_id=None, incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None, incomplete_target_tile_count=0)
        capture_entry = FlowTurnsEntry(
            turns=max(1, turns - 1), required_army=required_army,
            econ_value=econ_value, army_remaining=0, gathered_army=gathered_army,
            included_friendly_flow_nodes=(),
            included_target_flow_nodes=tuple(
                IslandFlowNode(i, 0) for i in hostile + pass_through),
            incomplete_friendly_island_id=None, incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None, incomplete_target_tile_count=0)
        enriched = EnrichedFlowTurnsEntry(
            capture_entry=capture_entry, gather_entry=gather_entry,
            gather_index=0, turns=turns, combined_value_density=1.0)
        key = FlowBorderPairKey(friendly[0].unique_id, hostile[0].unique_id)
        plans = expander._materialize_plans({key: enriched})
        return map, list(plans), capture_entry

    def _optimize(
            self, mapData: str, trunk_coords, first_eligible: int,
            friendly_coords, target_coords,
            turn_budget: int = 30, overkill_budget: int = 0,
            orphan_friendly_coords=None):
        """Run the optimizer on a fresh map; returns (map, player, route)."""
        map, general, _enemy = self._load(mapData)
        player = general.player
        trunk = tuple(map.GetTile(x, y) for x, y in trunk_coords)
        unused_friendly = {map.GetTile(x, y) for x, y in friendly_coords}
        unused_target = {map.GetTile(x, y) for x, y in target_coords}
        orphan_friendly = (None if orphan_friendly_coords is None
                           else {map.GetTile(x, y)
                                 for x, y in orphan_friendly_coords})
        for t in set(trunk) | unused_friendly | unused_target:
            t.visible = True
        route = optimize_flow_expansion_capture(
            map, player, trunk, first_eligible, unused_friendly, unused_target,
            lambda _fs: {}, lambda t: t.army, self._can_enter_all,
            turn_budget, overkill_budget, orphan_friendly=orphan_friendly)
        return map, player, route, mapData

    def _replay_route(self, mapData: str, route, expected: dict[ProofCoord, tuple[int, int]]):
        """Replay route.ordered_moves on a fresh truth map, half flags intact."""
        truth, general, _enemy = self._load(mapData)
        player = general.player
        moves = [Move(truth.At(m.source.x, m.source.y), truth.At(m.dest.x, m.dest.y),
                      m.move_half)
                 for m in route.ordered_moves]
        replay_flow_moves(self, truth, player, moves, expected)

    # ------------------------------------------------------------------
    # Fork splits: half main departure + full side departure
    # ------------------------------------------------------------------

    def test_odd_army_split_half_main_full_side(self):
        # (8,6)a5 -> (7,6)b1 with side (8,7)b1: half sends 2 (a1 lands),
        # retained 3 full-sends 2 into the side b1 (a1 lands), both a1.
        cells = {(8, 6): 'a5', (7, 6): 'b1', (8, 7): 'b1'}
        mapData = self._map_data(10, 9, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(8, 6), (7, 6)], 0, set(), {(8, 7)})
        self.assertIsNotNone(route)
        self.assertEqual(2, len(route.capture_paths))
        self.assertEqual(1, len(route.capture_paths[0]))
        self.assertTrue(route.capture_paths[0][0].move_half)
        self.assertEqual(1, len(route.capture_paths[1]))
        self.assertFalse(route.capture_paths[1][0].move_half)
        self._replay_route(mapData, route, {
            (8, 6): (_p, 1), (7, 6): (_p, 1), (8, 7): (_p, 1)})

    def test_even_army_split_half_main_full_side(self):
        # Even-army regression: 60 half-sends 30 vs b29 -> a1; retained 30
        # full-sends 29 vs b28 -> a1 (floor-split mechanic, not off-by-one).
        cells = {(8, 6): 'a60', (7, 6): 'b29', (8, 7): 'b28'}
        mapData = self._map_data(10, 9, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(8, 6), (7, 6)], 0, set(), {(8, 7)})
        self.assertIsNotNone(route)
        self.assertEqual(2, len(route.ordered_moves))
        self.assertTrue(route.ordered_moves[0].move_half)
        self.assertFalse(route.ordered_moves[1].move_half)
        self._replay_route(mapData, route, {
            (8, 6): (_p, 1), (7, 6): (_p, 1), (8, 7): (_p, 1)})

    # ------------------------------------------------------------------
    # Nested split on a side branch
    # ------------------------------------------------------------------

    def test_nested_split_on_side_branch(self):
        # src(3,3)a25, main (4,3)b1 -> (5,3)b1. X side (3,4)b1,(3,5)b4,(2,4)b4.
        # Initial split picks side ending (2,4) (lower tile_index at equal
        # rank); the nested fork on 3,4->2,4 re-splits into (3,5): half 5 vs
        # b4 -> a1, retained 6 full 5 vs b4 -> a1. Total terminal waste 0.
        cells = {
            (3, 3): 'a25', (4, 3): 'b1', (5, 3): 'b1',
            (3, 4): 'b1', (3, 5): 'b4', (2, 4): 'b4',
        }
        mapData = self._map_data(8, 8, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(3, 3), (4, 3), (5, 3)], 0, set(),
            {(3, 4), (3, 5), (2, 4)}, overkill_budget=5)
        self.assertIsNotNone(route)
        # Expected flat: half main, full into 3,4, half 3,4->2,4, full 3,4->3,5,
        # full main tail.
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (3, 3, 4, 3, True),
            (3, 3, 3, 4, False),
            (3, 4, 2, 4, True),
            (3, 4, 3, 5, False),
            (4, 3, 5, 3, False),
        ], sig)
        # Full moves drain every intermediate source to a1; only branch
        # terminals keep the remainder: main ends (5,3):a9.
        self._replay_route(mapData, route, {
            (3, 3): (_p, 1), (4, 3): (_p, 1), (3, 4): (_p, 1),
            (2, 4): (_p, 1), (3, 5): (_p, 1), (5, 3): (_p, 9)})

    # ------------------------------------------------------------------
    # Long mountain loop: one big split, later (8,7) split rejected by quota
    # ------------------------------------------------------------------

    def test_long_mountain_loop_split(self):
        # Trunk 12,6->11,6->10,6->9,6->8,6->7,6->6,6->6,7->5,7->5,6.
        # At edge 11,6->10,6 the winning split side runs
        # 11,7->10,7->9,7->9,8->9,9->10,9 (the shortest equal-excess loop
        # around mountain (10,8); the up-and-over variant loses on move
        # count at equal terminal excess). Side-end excess is 11, so
        # overkill_budget=12 accepts it but rejects the later (8,7)b30
        # nested fork whose capture cannot be afforded - (8,7) stays b30.
        cells = {
            (12, 6): 'a2', (11, 6): 'a42',
            (11, 7): 'a1', (11, 8): 'a1', (11, 9): 'a1',
            (10, 8): 'M',
            (10, 6): 'b1', (9, 6): 'b1', (8, 6): 'b1', (7, 6): 'b1',
            (6, 6): 'b1', (6, 7): 'b1', (5, 7): 'b1', (5, 6): 'b1',
            (10, 9): 'b1', (9, 9): 'b1', (9, 8): 'b1', (9, 7): 'b1',
            (10, 7): 'b1', (8, 7): 'b30',
        }
        mapData = self._map_data(14, 12, cells)
        _map, _p, route, _md = self._optimize(
            mapData,
            [(12, 6), (11, 6), (10, 6), (9, 6), (8, 6), (7, 6),
             (6, 6), (6, 7), (5, 7), (5, 6)],
            0, {(11, 7), (11, 8), (11, 9)},
            {(10, 9), (9, 9), (9, 8), (9, 7), (10, 7), (8, 7)},
            turn_budget=30, overkill_budget=12)
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        # head edge + half fork + 6-move side + 7-move main tail = 15.
        self.assertEqual(15, len(sig))
        self.assertEqual((11, 6, 10, 6, True), sig[1])
        self.assertEqual((11, 6, 11, 7, False), sig[2])
        self.assertEqual((9, 9, 10, 9, False), sig[7])
        self.assertEqual((10, 6, 9, 6, False), sig[8])
        self.assertFalse(any(m[4] for m in sig[2:]))
        # Full moves drain every intermediate source to a1; only branch
        # terminals keep remainders: main ends (5,6):a6, side ends (10,9):a12.
        self._replay_route(mapData, route, {
            (12, 6): (_p, 1), (11, 6): (_p, 1),
            (10, 6): (_p, 1), (9, 6): (_p, 1), (8, 6): (_p, 1),
            (7, 6): (_p, 1), (6, 6): (_p, 1), (6, 7): (_p, 1),
            (5, 7): (_p, 1), (5, 6): (_p, 6),
            (11, 7): (_p, 1), (10, 7): (_p, 1), (9, 7): (_p, 1),
            (9, 8): (_p, 1), (9, 9): (_p, 1), (10, 9): (_p, 12),
            (11, 8): (_p, 1), (11, 9): (_p, 1), (8, 7): (1, 30),
        })

    def test_no_dead_end_half_split_stranding_excess_army(self):
        # jHDEUAhRQ t142 regression: a 27-army trunk head at (18,15) half-split
        # onto the single neutral dead end (18,14), stranding 12-13 excess army
        # that captured almost nothing. The side branch's terminal excess (~12)
        # dwarfs its one hostile capture (cost 1), so the split must be rejected.
        cells = {
            (18, 15): 'a27',
            (17, 15): 'b1', (17, 14): 'b1', (17, 13): 'b1', (17, 12): 'b1',
        }
        mapData = self._map_data(20, 17, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(18, 15), (17, 15), (17, 14), (17, 13), (17, 12)],
            0, set(), {(18, 14)}, overkill_budget=15)
        if route is not None:
            sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                   for m in route.ordered_moves]
            self.assertFalse(any(
                m.move_half and m.source.x == 18 and m.source.y == 15
                for m in route.ordered_moves),
                f'dead-end half split survived: {sig}')
            self.assertFalse(any(
                m.dest.x == 18 and m.dest.y == 14 for m in route.ordered_moves),
                f'dead-end capture survived: {sig}')

    # ------------------------------------------------------------------
    # Reconnect detour through hostile X (strict, no splits needed)
    # ------------------------------------------------------------------

    def test_reconnect_detour_captures_extra_tiles(self):
        # a20 makes every split candidate's side-end excess exceed
        # overkill_budget=0, so only the zero-excess Hamilton reconnect
        # 5,5->5,6->4,6->4,5 is legal: three b1 captures, main ends a14.
        cells = {
            (5, 5): 'a20', (4, 5): 'b1', (5, 6): 'b1', (4, 6): 'b1',
        }
        mapData = self._map_data(8, 9, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(5, 5), (4, 5)], 0, set(), {(5, 6), (4, 6)})
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (5, 5, 5, 6, False), (5, 6, 4, 6, False), (4, 6, 4, 5, False),
        ], sig)
        self._replay_route(mapData, route, {
            (5, 5): (_p, 1), (5, 6): (_p, 1), (4, 6): (_p, 1), (4, 5): (_p, 14)})

    # ------------------------------------------------------------------
    # Orphan accounting + forbidden friendly-only bypass
    # ------------------------------------------------------------------

    def test_orphan_candidate_rejected_baseline_replayed(self):
        # Detour 5,5->5,6->4,6->4,5 would strand friendly (5,7)a4 behind the
        # consumed (5,6): orphan charge 3 exceeds overkill_budget=0, so the
        # optimizer must return None and the baseline trunk is what plays.
        cells = {
            (5, 5): 'a11', (4, 5): 'b1', (3, 5): 'b1',
            (5, 6): 'a1', (5, 7): 'a4', (4, 6): 'b1',
        }
        mapData = self._map_data(8, 9, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(5, 5), (4, 5), (3, 5)], 0,
            {(5, 6), (5, 7)}, {(4, 6)})
        self.assertIsNone(route)
        # Baseline trunk replay: full sends only, donor stays a4.
        truth, general, _enemy = self._load(mapData)
        moves = [Move(truth.At(5, 5), truth.At(4, 5)),
                 Move(truth.At(4, 5), truth.At(3, 5))]
        replay_flow_moves(self, truth, general.player, moves, {
            (5, 5): (general.player, 1), (4, 5): (general.player, 1),
            (3, 5): (general.player, 7), (5, 6): (general.player, 1),
            (5, 7): (general.player, 4), (4, 6): (1, 1)})

    def test_orphan_friendly_donor_outside_window(self):
        # Same strand geometry as test_orphan_candidate_rejected_baseline_
        # replayed, parameterized on WHERE the (5,7)a4 donor is declared.
        # The detour 5,5->5,6->4,6->4,5 is legal and zero-excess, so orphan
        # accounting is the only thing that can reject it: with the donor
        # declared (via orphan_friendly only, or in both pools) the charge
        # is 3 > budget and the route is None; undeclared, the route is
        # accepted and captures (4,6) for free.
        cells = {
            (5, 5): 'a11', (4, 5): 'b1', (3, 5): 'b1',
            (5, 6): 'a1', (5, 7): 'a4', (4, 6): 'b1',
        }
        mapData = self._map_data(8, 9, cells)

        # Donor declared ONLY through orphan_friendly (absent from the BFS
        # friendly pool): still strands behind consumed (5,6) -> reject.
        _m, _p, route_a, _md = self._optimize(
            mapData, [(5, 5), (4, 5), (3, 5)], 0,
            {(5, 6)}, {(4, 6)}, orphan_friendly_coords={(5, 7)})
        self.assertIsNone(route_a)

        # Donor in BOTH the friendly pool and orphan_friendly: same reject.
        _m, _p, route_b, _md = self._optimize(
            mapData, [(5, 5), (4, 5), (3, 5)], 0,
            {(5, 6), (5, 7)}, {(4, 6)},
            orphan_friendly_coords={(5, 7)})
        self.assertIsNone(route_b)

        # Donor nowhere: orphan_pool excludes (5,7) -> no charge -> the
        # zero-excess detour is accepted.
        _m, _p, route_c, _md = self._optimize(
            mapData, [(5, 5), (4, 5), (3, 5)], 0,
            {(5, 6)}, {(4, 6)})
        self.assertIsNotNone(route_c)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route_c.ordered_moves]
        self.assertEqual([
            (5, 5, 5, 6, False), (5, 6, 4, 6, False),
            (4, 6, 4, 5, False), (4, 5, 3, 5, False),
        ], sig)
        self._replay_route(mapData, route_c, {
            (5, 5): (_p, 1), (5, 6): (_p, 1), (4, 6): (_p, 1),
            (4, 5): (_p, 1), (3, 5): (_p, 5), (5, 7): (_p, 4)})

    def test_friendly_only_x_bypass_forbidden(self):
        # A path through friendly X with no hostile tile before returning to
        # the original next is not a legal candidate even when unrelated
        # enemy tiles exist elsewhere on the board.
        cells = {
            (5, 5): 'a10', (4, 5): 'b1',
            (5, 6): 'a1', (5, 7): 'a1', (8, 8): 'b9',
        }
        mapData = self._map_data(10, 10, cells)
        _map, _p, route, _md = self._optimize(
            mapData, [(5, 5), (4, 5)], 0, {(5, 6), (5, 7)}, {(8, 8)})
        self.assertIsNone(route)
        # Baseline spine playback: the straight trunk edge still captures.
        truth, general, _enemy = self._load(mapData)
        moves = [Move(truth.At(5, 5), truth.At(4, 5))]
        replay_flow_moves(self, truth, general.player, moves, {
            (5, 5): (general.player, 1), (4, 5): (general.player, 8),
            (5, 6): (general.player, 1), (5, 7): (general.player, 1),
            (8, 8): (1, 9)})

    # ------------------------------------------------------------------
    # BFS depth cap: no candidate path may exceed 9 hops
    # ------------------------------------------------------------------

    def test_bfs_candidates_cap_at_nine_hops(self):
        # An 18-tile hostile snake: the only X adjacent to nxt=(4,5) sits at
        # hop 18, beyond the 9-hop cap, so no reconnect can be produced while
        # every emitted split path still respects the cap.
        cells = {(5, 5): 'a20', (4, 5): 'b1'}
        corridor = [(5, y) for y in range(6, 14)] + [(4, 13), (3, 13)] + \
            [(3, y) for y in range(12, 4, -1)] + [(3, 5)]
        for x, y in corridor:
            cells[(x, y)] = 'b1'
        mapData = self._map_data(8, 15, cells)
        map, general, _enemy = self._load(mapData)
        player = general.player
        src, nxt = map.GetTile(5, 5), map.GetTile(4, 5)
        pool = {map.GetTile(x, y) for x, y in corridor}
        team_ids = map.team_ids_by_player_index
        splits, reconnects = _bfs_candidates(
            src, nxt, pool, set(), {src, nxt}, self._can_enter_all,
            player, team_ids)
        for path in splits + reconnects:
            self.assertLessEqual(len(path), 9)
        self.assertEqual([], reconnects)
        # Baseline spine playback on the same fixture: the straight trunk
        # edge captures (4,5) while every corridor tile stays b1.
        truth, general, _enemy = self._load(mapData)
        moves = [Move(truth.At(5, 5), truth.At(4, 5))]
        replay_flow_moves(self, truth, general.player, moves, {
            (5, 5): (general.player, 1), (4, 5): (general.player, 18),
            (3, 5): (1, 1), (5, 6): (1, 1)})

    def test_reconnect_hop_cap_boundary_nine_vs_eleven(self):
        # Orthogonal detours have odd move counts (X hops + the nxt hop), so
        # the true cap boundary is exercised at a 9-move detour (8 X, legal)
        # and an 11-move detour (10 X, denied). A 9-X path remains a legal
        # SPLIT terminal - emitted but never expanded - which is the 9-X
        # cutoff assertion on the denied fixture.
        # a32 keeps every corridor-prefix split non-exact (retained 16
        # drains post_j = 16-2j, never 1, and the full-length split cannot
        # complete), so the reconnect is the only legal improvement.
        cells = {(5, 5): 'a32', (4, 5): 'b1'}
        corridor9 = [(5, 6), (5, 7), (5, 8), (4, 8), (3, 8),
                     (3, 7), (3, 6), (3, 5)]
        for x, y in corridor9:
            cells[(x, y)] = 'b1'
        mapData9 = self._map_data(8, 10, cells)
        _map, _p, route9, _md9 = self._optimize(
            mapData9, [(5, 5), (4, 5)], 0, set(), set(corridor9))
        self.assertIsNotNone(route9)
        sig9 = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                for m in route9.ordered_moves]
        self.assertEqual([
            (5, 5, 5, 6, False), (5, 6, 5, 7, False), (5, 7, 5, 8, False),
            (5, 8, 4, 8, False), (4, 8, 3, 8, False), (3, 8, 3, 7, False),
            (3, 7, 3, 6, False), (3, 6, 3, 5, False), (3, 5, 4, 5, False),
        ], sig9)
        self.assertEqual(1, len(route9.capture_paths))
        self.assertEqual(9, len(route9.capture_paths[0]))
        expected9 = {(5, 5): (_p, 1), (4, 5): (_p, 14)}
        for x, y in corridor9:
            expected9[(x, y)] = (_p, 1)
        self._replay_route(mapData9, route9, expected9)

        # 10-X corridor: the only reconnect needs 10 X + nxt = 11 hops,
        # beyond the cap, so the public solver returns None...
        cells10 = {(5, 5): 'a32', (4, 5): 'b1'}
        corridor10 = [(5, 6), (5, 7), (5, 8), (5, 9), (4, 9), (3, 9),
                      (3, 8), (3, 7), (3, 6), (3, 5)]
        for x, y in corridor10:
            cells10[(x, y)] = 'b1'
        mapData10 = self._map_data(8, 11, cells10)
        _map10, _p10, route10, _md10 = self._optimize(
            mapData10, [(5, 5), (4, 5)], 0, set(), set(corridor10))
        self.assertIsNone(route10)
        # ...and the raw BFS shows why: splits stop at exactly 9 X (the
        # cutoff - a 9-path is emitted but never expanded) while no
        # reconnect can close within the cap.
        map10, general10, _e10 = self._load(mapData10)
        player10 = general10.player
        src10, nxt10 = map10.GetTile(5, 5), map10.GetTile(4, 5)
        pool10 = {map10.GetTile(x, y) for x, y in corridor10}
        splits10, reconnects10 = _bfs_candidates(
            src10, nxt10, pool10, set(), {src10, nxt10},
            self._can_enter_all, player10, map10.team_ids_by_player_index)
        self.assertEqual([], reconnects10)
        self.assertEqual(9, max(len(p) for p in splits10))
        self.assertTrue(all(len(p) <= 9 for p in splits10))
        # Baseline spine playback on the denied fixture.
        truth10, general10b, _e10b = self._load(mapData10)
        moves10 = [Move(truth10.At(5, 5), truth10.At(4, 5))]
        replay_flow_moves(self, truth10, general10b.player, moves10, {
            (5, 5): (general10b.player, 1), (4, 5): (general10b.player, 30),
            (3, 5): (1, 1), (5, 9): (1, 1)})

    # ------------------------------------------------------------------
    # Upper split + later Hamilton reconnect (direct optimizer)
    # ------------------------------------------------------------------

    def test_upper_split_then_hamilton_reconnect(self):
        # a38 at (5,1), trunk (5,0),(4,0),(3,0),(2,0),(1,0),(0,0),(0,1) all
        # b1, X side (4,1)b17 then (3,1),(2,1)b1. First fork: half 19 into
        # (5,0) lands a18, retained 19 full-sends 18 into b17 -> exact a1
        # (zero side-end excess). Later the edge 3,0->2,0 reconnects through
        # (3,1),(2,1) capturing two extra b1s; 9 total captures cost the
        # main thread 18 -> final (0,1):a2.
        cells = {
            (5, 1): 'a38', (4, 1): 'b17',
            (5, 0): 'b1', (4, 0): 'b1', (3, 0): 'b1', (2, 0): 'b1',
            (1, 0): 'b1', (0, 0): 'b1', (0, 1): 'b1',
            (3, 1): 'b1', (2, 1): 'b1',
        }
        mapData = self._map_data(7, 3, cells)
        _map, _p, route, _md = self._optimize(
            mapData,
            [(5, 1), (5, 0), (4, 0), (3, 0), (2, 0), (1, 0), (0, 0), (0, 1)],
            0, set(), {(4, 1), (3, 1), (2, 1)},
            turn_budget=20, overkill_budget=0)
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (5, 1, 5, 0, True),
            (5, 1, 4, 1, False),
            (5, 0, 4, 0, False),
            (4, 0, 3, 0, False),
            (3, 0, 3, 1, False),
            (3, 1, 2, 1, False),
            (2, 1, 2, 0, False),
            (2, 0, 1, 0, False),
            (1, 0, 0, 0, False),
            (0, 0, 0, 1, False),
        ], sig)
        # Three capture-path segments: fork head (half main), the (4,1)
        # side branch, and the main tail carrying the (3,1),(2,1) detour.
        self.assertEqual(3, len(route.capture_paths))
        self.assertEqual(1, len(route.capture_paths[0]))
        self.assertTrue(route.capture_paths[0][0].move_half)
        self.assertEqual(1, len(route.capture_paths[1]))
        self.assertFalse(route.capture_paths[1][0].move_half)
        self.assertEqual(8, len(route.capture_paths[2]))
        self._replay_route(mapData, route, {
            (5, 1): (_p, 1), (4, 1): (_p, 1),
            (5, 0): (_p, 1), (4, 0): (_p, 1), (3, 0): (_p, 1),
            (3, 1): (_p, 1), (2, 1): (_p, 1), (2, 0): (_p, 1),
            (1, 0): (_p, 1), (0, 0): (_p, 1), (0, 1): (_p, 2)})

    # ------------------------------------------------------------------
    # Long fixture: iterative reconnects around the mountain and the bend
    # ------------------------------------------------------------------

    def _long_loop_case(self, turn_budget: int):
        """Shared fixture/call for the iterative-reconnect proofs."""
        cells = {
            (12, 6): 'a2', (11, 6): 'a42',
            (11, 7): 'a1', (11, 8): 'a1', (11, 9): 'a1',
            (10, 8): 'M',
            (10, 6): 'b1', (9, 6): 'b1', (8, 6): 'b1', (7, 6): 'b1',
            (6, 6): 'b1', (5, 6): 'b1',
            (10, 9): 'b1', (9, 9): 'b1', (9, 8): 'b1', (9, 7): 'b1',
            (10, 7): 'b1', (8, 7): 'b1', (6, 7): 'b1', (5, 7): 'b1',
        }
        mapData = self._map_data(14, 11, cells)
        return self._optimize(
            mapData,
            [(12, 6), (11, 6), (10, 6), (9, 6), (8, 6), (7, 6),
             (6, 6), (5, 6)],
            0, {(11, 7), (11, 8), (11, 9)},
            {(10, 9), (9, 9), (9, 8), (9, 7), (10, 7), (8, 7),
             (6, 7), (5, 7)},
            turn_budget=turn_budget, overkill_budget=0) + (mapData,)

    def test_long_fixture_iterative_reconnect(self):
        # overkill_budget=0 rejects every split (each side-end excess is
        # large), so the route is built purely by reconnects: first the short
        # hop 11,6->11,7->10,7->10,6, then - scanning inside that inserted
        # detour - the edge 11,7->10,7 is itself re-routed around mountain
        # (10,8) through the 6-tile loop, and finally 6,6->5,6 bends through
        # (6,7),(5,7). 13 b1 captures cost the a43 crossover 26 -> a17.
        _map, _p, route, _md, mapData = self._long_loop_case(30)
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (12, 6, 11, 6, False), (11, 6, 11, 7, False),
            (11, 7, 11, 8, False), (11, 8, 11, 9, False),
            (11, 9, 10, 9, False), (10, 9, 9, 9, False),
            (9, 9, 9, 8, False), (9, 8, 9, 7, False),
            (9, 7, 10, 7, False), (10, 7, 10, 6, False),
            (10, 6, 9, 6, False), (9, 6, 8, 6, False),
            (8, 6, 7, 6, False), (7, 6, 6, 6, False),
            (6, 6, 6, 7, False), (6, 7, 5, 7, False),
            (5, 7, 5, 6, False),
        ], sig)
        self.assertFalse(any(m[4] for m in sig))
        # Every consumed tile drains to a1; only the terminal keeps a17 and
        # the never-legal (8,7) split stays enemy.
        self._replay_route(mapData, route, {
            (12, 6): (_p, 1), (11, 6): (_p, 1),
            (11, 7): (_p, 1), (11, 8): (_p, 1), (11, 9): (_p, 1),
            (10, 9): (_p, 1), (9, 9): (_p, 1), (9, 8): (_p, 1),
            (9, 7): (_p, 1), (10, 7): (_p, 1),
            (10, 6): (_p, 1), (9, 6): (_p, 1), (8, 6): (_p, 1),
            (7, 6): (_p, 1), (6, 6): (_p, 1),
            (6, 7): (_p, 1), (5, 7): (_p, 1), (5, 6): (_p, 17),
            (8, 7): (1, 1)})

    def test_long_fixture_tight_budget_keeps_first_detour_only(self):
        # turn_budget=10 admits the first 9-move reconnect but neither the
        # 15-move mountain loop nor the 11-move bend detour, so the route is
        # exactly the short hop and the remaining X tiles stay put.
        _map, _p, route, _md, mapData = self._long_loop_case(10)
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (12, 6, 11, 6, False), (11, 6, 11, 7, False),
            (11, 7, 10, 7, False), (10, 7, 10, 6, False),
            (10, 6, 9, 6, False), (9, 6, 8, 6, False),
            (8, 6, 7, 6, False), (7, 6, 6, 6, False),
            (6, 6, 5, 6, False),
        ], sig)
        # 7 captures (6 trunk + (10,7)) cost the a43 crossover 14 -> a29.
        self._replay_route(mapData, route, {
            (12, 6): (_p, 1), (11, 6): (_p, 1),
            (11, 7): (_p, 1), (10, 7): (_p, 1),
            (10, 6): (_p, 1), (9, 6): (_p, 1), (8, 6): (_p, 1),
            (7, 6): (_p, 1), (6, 6): (_p, 1), (5, 6): (_p, 29),
            (11, 8): (_p, 1), (11, 9): (_p, 1),
            (10, 9): (1, 1), (9, 9): (1, 1), (9, 8): (1, 1), (9, 7): (1, 1),
            (8, 7): (1, 1), (6, 7): (1, 1), (5, 7): (1, 1)})

    def test_shortened_trunk_eight_seven_fork(self):
        # Shortened mountain-loop variant proving the exact
        # 8,6->7,6z + 8,6->8,7 fork: trunk terminates at (7,6), bend X
        # omitted. With b2 on (9,7) and b1 on (10,7) the summed loop cost is
        # still 11 but no early split can spend it exactly - every side
        # route through (9,7) starves before reaching (8,7) - so the scanner
        # takes the short hop 11,7->10,7, re-routes that inserted edge
        # around mountain (10,8) through the full 6-loop, and finally forks
        # the a5 at (8,6) into half (7,6) + full (8,7), both landing a1.
        # proof: (12,6)->(11,6) (11,6)->(11,7) (11,7)->(11,8) (11,8)->(11,9)
        #        (11,9)->(10,9) (10,9)->(9,9) (9,9)->(9,8) (9,8)->(9,7)
        #        (9,7)->(10,7) (10,7)->(10,6) (10,6)->(9,6) (9,6)->(8,6)
        #        (8,6)->(7,6)z (8,6)->(8,7)
        cells = {
            (12, 6): 'a2', (11, 6): 'a21',
            (11, 7): 'a1', (11, 8): 'a1', (11, 9): 'a1',
            (10, 8): 'M',
            (10, 6): 'b1', (9, 6): 'b1', (8, 6): 'b1', (7, 6): 'b1',
            (10, 9): 'b1', (9, 9): 'b1', (9, 8): 'b1', (9, 7): 'b2',
            (10, 7): 'b1', (8, 7): 'b1',
        }
        mapData = self._map_data(14, 11, cells)
        _map, _p, route, _md = self._optimize(
            mapData,
            [(12, 6), (11, 6), (10, 6), (9, 6), (8, 6), (7, 6)],
            0, {(11, 7), (11, 8), (11, 9)},
            {(10, 9), (9, 9), (9, 8), (9, 7), (10, 7), (8, 7)},
            turn_budget=20, overkill_budget=0)
        self.assertIsNotNone(route)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in route.ordered_moves]
        self.assertEqual([
            (12, 6, 11, 6, False), (11, 6, 11, 7, False),
            (11, 7, 11, 8, False), (11, 8, 11, 9, False),
            (11, 9, 10, 9, False), (10, 9, 9, 9, False),
            (9, 9, 9, 8, False), (9, 8, 9, 7, False),
            (9, 7, 10, 7, False), (10, 7, 10, 6, False),
            (10, 6, 9, 6, False), (9, 6, 8, 6, False),
            (8, 6, 7, 6, True), (8, 6, 8, 7, False),
        ], sig)
        # Two capture-path segments: the 13-move main thread ending in the
        # half departure, then the single full side departure to (8,7).
        self.assertEqual(2, len(route.capture_paths))
        self.assertEqual(13, len(route.capture_paths[0]))
        self.assertTrue(route.capture_paths[0][-1].move_half)
        self.assertEqual(1, len(route.capture_paths[1]))
        self.assertFalse(route.capture_paths[1][0].move_half)
        # Every consumed tile drains to a1, including both fork terminals.
        self._replay_route(mapData, route, {
            (12, 6): (_p, 1), (11, 6): (_p, 1),
            (11, 7): (_p, 1), (11, 8): (_p, 1), (11, 9): (_p, 1),
            (10, 9): (_p, 1), (9, 9): (_p, 1), (9, 8): (_p, 1),
            (9, 7): (_p, 1), (10, 7): (_p, 1),
            (10, 6): (_p, 1), (9, 6): (_p, 1), (8, 6): (_p, 1),
            (7, 6): (_p, 1), (8, 7): (_p, 1)})

    # ------------------------------------------------------------------
    # Integrated _materialize_plans proofs (real expander + islands)
    # ------------------------------------------------------------------

    def test_materialize_short_detour_reconnect(self):
        # (10,7) sits in a SECOND target island and (11,7) is an owned
        # pass-through island, so the spine crossover is forced to
        # (11,6)-(10,6) and the straight trunk is
        # 12,6->11,6->10,6->9,6. The optimizer then reconnects edge
        # 11,6->10,6 through the pass-through (11,7) and the (10,7) capture:
        # flat 12,6->11,6->11,7->10,7->10,6->9,6 ending (9,6):a5.
        cells = {
            (12, 6): 'a2', (11, 6): 'a10', (11, 7): 'a1',
            (10, 7): 'b1', (10, 6): 'b1', (9, 6): 'b1',
        }
        mapData = self._map_data(14, 9, cells)
        islands = dict(
            friendly_islands=(((12, 6), (11, 6)),),
            target_islands=(((10, 6), (9, 6)), ((10, 7),)),
            pass_through_islands=(((11, 7),),))
        map, plans, _ce = self._materialize_case(
            mapData, turns=5, expected_overkill=0,
            econ_value=3 * ITERATIVE_EXPANSION_EN_CAP_VAL, gathered_army=10,
            **islands)
        self.assertEqual(1, len(plans))
        plan = plans[0]
        self.assertIsInstance(plan, FlowExpansionCapturePlan)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in plan.get_move_list()]
        self.assertEqual([
            (12, 6, 11, 6, False), (11, 6, 11, 7, False),
            (11, 7, 10, 7, False), (10, 7, 10, 6, False),
            (10, 6, 9, 6, False),
        ], sig)
        self.assertEqual(5, plan.length)
        # One reconnect segment: no fork, so a single capture path.
        self.assertEqual(1, len(plan.capture_paths))
        self.assertEqual(5, len(plan.capture_paths[0]))
        # Econ covers all three real captures at EN_CAP_VAL each.
        self.assertAlmostEqual(
            3 * ITERATIVE_EXPANSION_EN_CAP_VAL, plan.econValue, places=5)
        player = map.generals[0].player
        replay_flow_moves(self, map, player, plan.get_move_list(), {
            (12, 6): (player, 1), (11, 6): (player, 1), (11, 7): (player, 1),
            (10, 7): (player, 1), (10, 6): (player, 1), (9, 6): (player, 5)})

        # Turn-budget control: the detour needs 5 moves, so turns=3 keeps
        # the plain 3-move baseline trunk and (10,7) stays enemy.
        _map2, plans2, _ce2 = self._materialize_case(
            mapData, turns=3, expected_overkill=0,
            econ_value=3 * ITERATIVE_EXPANSION_EN_CAP_VAL, gathered_army=10,
            **islands)
        self.assertEqual(1, len(plans2))
        plan2 = plans2[0]
        # The gather router now emits an explicit FlowExpansionCapturePlan even
        # when the capture optimizer finds no improvement; the un-optimized
        # baseline route is proven by the exact move signature below (no
        # detour through (11,7)).
        self.assertIsInstance(plan2, FlowExpansionCapturePlan)
        sig2 = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                for m in plan2.get_move_list()]
        self.assertEqual([
            (12, 6, 11, 6, False), (11, 6, 10, 6, False),
            (10, 6, 9, 6, False),
        ], sig2)
        _truth2, general2, _e2 = self._load(mapData)
        replay_flow_moves(self, _truth2, general2.player, plan2.get_move_list(), {
            (12, 6): (general2.player, 1), (11, 6): (general2.player, 1),
            (10, 6): (general2.player, 1), (9, 6): (general2.player, 7),
            (11, 7): (general2.player, 1), (10, 7): (1, 1)})

    def test_materialize_prior_border_quota_sharing(self):
        # Disjoint (8,7)->(8,8) border split spends waste 1 of the shared
        # overkill budget; the on-spine (5,5)->(5,4) fork needs one more.
        # expected_overkill=1 leaves quota 0 for the main fork (baseline
        # (4,5):a5); expected_overkill=2 leaves quota 1 and the half/full
        # fork lands (4,5):a2 and (5,4):a2 while the independent split still
        # lands (8,8):a2.
        cells = {
            (6, 5): 'a9', (8, 7): 'a4',
            (5, 5): 'b1', (4, 5): 'b1', (5, 4): 'b1', (8, 8): 'b1',
        }
        mapData = self._map_data(10, 10, cells)
        islands = dict(
            friendly_islands=(((6, 5), (8, 7)),),
            target_islands=(((5, 5), (4, 5), (5, 4), (8, 8)),),
            pass_through_islands=())

        map, plans, _ce = self._materialize_case(
            mapData, turns=6, expected_overkill=1,
            econ_value=4 * ITERATIVE_EXPANSION_EN_CAP_VAL, gathered_army=11,
            **islands)
        self.assertEqual(2, len(plans))
        main, split_plan = plans
        # Explicit gather-routed baseline is emitted even with zero capture
        # quota; the un-forked route is proven by the exact signature below.
        self.assertIsInstance(main, FlowExpansionCapturePlan)
        sig_main = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                    for m in main.get_move_list()]
        self.assertEqual([
            (6, 5, 5, 5, False), (5, 5, 4, 5, False),
        ], sig_main)
        sig_split = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                     for m in split_plan.get_move_list()]
        self.assertEqual([(8, 7, 8, 8, False)], sig_split)
        self.assertAlmostEqual(
            2 * ITERATIVE_EXPANSION_EN_CAP_VAL, main.econValue, places=5)
        player = map.generals[0].player
        replay_flow_moves(
            self, map, player,
            main.get_move_list() + split_plan.get_move_list(), {
                (6, 5): (player, 1), (5, 5): (player, 1), (4, 5): (player, 5),
                (8, 7): (player, 1), (8, 8): (player, 2), (5, 4): (1, 1)})

        map2, plans2, _ce2 = self._materialize_case(
            mapData, turns=6, expected_overkill=2,
            econ_value=4 * ITERATIVE_EXPANSION_EN_CAP_VAL, gathered_army=11,
            **islands)
        self.assertEqual(2, len(plans2))
        main2, split2 = plans2
        self.assertIsInstance(main2, FlowExpansionCapturePlan)
        sig_main2 = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                     for m in main2.get_move_list()]
        self.assertEqual([
            (6, 5, 5, 5, False), (5, 5, 4, 5, True),
            (5, 5, 5, 4, False),
        ], sig_main2)
        # Fork segments: head+half main, then the full side departure.
        self.assertEqual(2, len(main2.capture_paths))
        self.assertEqual(2, len(main2.capture_paths[0]))
        self.assertTrue(main2.capture_paths[0][1].move_half)
        self.assertEqual(1, len(main2.capture_paths[1]))
        self.assertFalse(main2.capture_paths[1][0].move_half)
        self.assertAlmostEqual(
            3 * ITERATIVE_EXPANSION_EN_CAP_VAL, main2.econValue, places=5)
        player2 = map2.generals[0].player
        replay_flow_moves(
            self, map2, player2,
            main2.get_move_list() + split2.get_move_list(), {
                (6, 5): (player2, 1), (5, 5): (player2, 1),
                (4, 5): (player2, 2), (5, 4): (player2, 2),
                (8, 7): (player2, 1), (8, 8): (player2, 2)})

    def test_materialize_unreachable_target_prunes_dead_donor(self):
        # The (9,4) spur is a selected capping tile the straightest spine
        # never routes through, so it stays uncovered -> missing_army>0 opens
        # a prune allowance.  The two a2 donors feeding (6,5) each contribute
        # 1 army; strict contribution<allowance removes exactly one bottom-up
        # ((6,6)->(6,5)) and the second fails 1<1, so (6,4)->(6,5) is kept.
        # The uncovered (9,4) is never scored: econValue counts only the 3
        # covered captures, and replay leaves (9,4) enemy and (6,6) unmoved.
        cells = {
            (7, 5): 'a20', (6, 5): 'a15', (5, 5): 'a10',
            (6, 4): 'a2', (6, 6): 'a2',
            (8, 5): 'b1', (9, 5): 'b1', (10, 5): 'b1', (9, 4): 'b1',
        }
        mapData = self._map_data(13, 9, cells)
        friendly_islands = (((7, 5), (6, 5), (5, 5), (6, 4), (6, 6)),)

        map, plans, _ce = self._materialize_case(
            mapData, friendly_islands, (((8, 5), (9, 5), (10, 5), (9, 4)),),
            turns=14, expected_overkill=0, gathered_army=40,
            econ_value=4 * ITERATIVE_EXPANSION_EN_CAP_VAL)
        self.assertEqual(1, len(plans))
        plan = plans[0]
        self.assertIsInstance(plan, FlowExpansionCapturePlan)
        sig = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
               for m in plan.get_move_list()]
        # (6,6)->(6,5) is absent: the dead donor was pruned, not routed.
        self.assertEqual([
            (6, 4, 6, 5, False), (5, 5, 6, 5, False), (6, 5, 7, 5, False),
            (7, 5, 8, 5, False), (8, 5, 9, 5, False), (9, 5, 10, 5, False),
        ], sig)
        self.assertEqual(6, plan.length)
        # flow_paths flatten exactly to the executable order; the pruned
        # donor segment is gone while the kept donor and route remain.
        self.assertEqual(sig, [
            (m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
            for path in plan.flow_paths for m in path])
        self.assertEqual(4, len(plan.flow_paths))
        # Only the 3 covered captures are scored; uncovered (9,4) is not.
        self.assertAlmostEqual(
            3 * ITERATIVE_EXPANSION_EN_CAP_VAL, plan.econValue, places=5)
        player = map.generals[0].player
        replay_flow_moves(self, map, player, plan.get_move_list(), {
            (6, 4): (player, 1), (6, 6): (player, 2), (5, 5): (player, 1),
            (6, 5): (player, 1), (7, 5): (player, 1), (8, 5): (player, 1),
            (9, 5): (player, 1), (10, 5): (player, 38), (9, 4): (1, 1)})

        # Control: drop the unreachable spur so every capping tile is
        # covered (missing_army=0) and the same donors are NOT pruned -
        # both gather, proving the (6,6) removal above was the prune.
        _map2, plans2, _ce2 = self._materialize_case(
            mapData, friendly_islands, (((8, 5), (9, 5), (10, 5)),),
            turns=14, expected_overkill=0, gathered_army=40,
            econ_value=3 * ITERATIVE_EXPANSION_EN_CAP_VAL)
        self.assertEqual(1, len(plans2))
        sig2 = [(m.source.x, m.source.y, m.dest.x, m.dest.y, m.move_half)
                for m in plans2[0].get_move_list()]
        self.assertEqual([
            (6, 4, 6, 5, False), (6, 6, 6, 5, False), (5, 5, 6, 5, False),
            (6, 5, 7, 5, False), (7, 5, 8, 5, False),
            (8, 5, 9, 5, False), (9, 5, 10, 5, False),
        ], sig2)

    # ------------------------------------------------------------------
    # Half-move persistence round-trip
    # ------------------------------------------------------------------

    def test_half_split_survives_txtmap_round_trip(self):
        cells = {(8, 6): 'a5', (7, 6): 'b1', (8, 7): 'b1'}
        mapData = self._map_data(10, 9, cells)
        # Real optimizer route on the odd-army fork fixture, wrapped in a
        # FlowExpansionCapturePlan over a base plan built from the same
        # trunk chain - the persisted record is then extracted from the
        # actual plan, not hand-constructed.
        _map, _p, route, _md = self._optimize(
            mapData, [(8, 6), (7, 6)], 0, set(), {(8, 7)})
        self.assertIsNotNone(route)
        map, general, _enemy = self._load(mapData)
        player = general.player
        t86, t76 = map.GetTile(8, 6), map.GetTile(7, 6)
        nodes = {t: GatherTreeNode(t, None) for t in (t86, t76)}
        nodes[t86].toTile = t76
        nodes[t76].children.append(nodes[t86])
        base = GatherCapturePlan.build_from_root_nodes(
            map, [nodes[t76]], None, player, onlyCalculateFriendlyArmy=True)
        plan = FlowExpansionCapturePlan(base, route)
        # pop_first_move drops the emptied first segment and keeps
        # capture_paths/turns consistent with the remaining schedule.
        clone = plan.clone()
        popped = clone.pop_first_move()
        self.assertIsNotNone(popped)
        self.assertTrue(popped.move_half)
        self.assertEqual(1, clone._turns)
        self.assertEqual(1, len(clone.capture_paths))
        self.assertEqual(1, len(clone.capture_paths[0]))

        opt = extract_persisted_option(plan, 100)
        self.assertIsNotNone(opt)
        # Optional fourth section carries the sorted half index.
        self.assertEqual(frozenset({0}), opt.half_move_indices)
        self.assertEqual([(8, 6, 7, 6), (8, 6, 8, 7)], opt.ordered_moves)
        raw = serialize_persisted_options([opt])
        # Segmented plan: the halves section (index 3) still carries the sorted
        # half index and the fifth section carries the segment starts, so the
        # fork's two legs round-trip as independent executable segments.
        sections = raw.split('|')[1].split(':')
        self.assertEqual('0', sections[3])
        self.assertEqual('0,1', sections[4])
        self.assertEqual((0, 1), opt.segment_starts)
        back = deserialize_persisted_options(raw)
        self.assertEqual(1, len(back))
        self.assertEqual(frozenset({0}), back[0].half_move_indices)
        self.assertEqual([(8, 6, 7, 6), (8, 6, 8, 7)], back[0].ordered_moves)
        self.assertEqual((0, 1), back[0].segment_starts)

        # Legacy three-section records (no halves) stay byte-identical.
        plain = PersistedExpansionPlanOption(
            ordered_moves=[(1, 2, 3, 4)], rough_tiles=[(5, 6)],
            expected_value=1.5, length=1, selected_turn=99)
        raw_plain = serialize_persisted_options([plain])
        self.assertEqual(3, len(raw_plain.split('|')[1].split(':')))
        back_plain = deserialize_persisted_options(raw_plain)
        self.assertEqual(frozenset(), back_plain[0].half_move_indices)

        # Reinject without advancement: both moves survive revaluation on
        # the t100 board. NB replay_flow_moves mutates its map argument, so
        # every advance_and_revalue_options call below runs BEFORE the
        # pristine-board replay at the end of this test.
        reinjected_all = advance_and_revalue_options(
            map, back, None, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(1, len(reinjected_all))
        all_moves = reinjected_all[0].get_move_list()
        self.assertEqual(2, len(all_moves))
        self.assertTrue(all_moves[0].move_half)
        self.assertFalse(all_moves[1].move_half)

        # Advance with the matching half-flagged last move on the ORIGINAL
        # t100 board: quad 0 drops and the surviving full move keeps
        # half=False with projected army_moved.
        last = Move(map.At(8, 6), map.At(7, 6), True)
        out = advance_and_revalue_options(
            map, back, last, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(1, len(out))
        moves = out[0].get_move_list()
        self.assertEqual(1, len(moves))
        self.assertFalse(moves[0].move_half)
        self.assertEqual(4, moves[0].army_moved)  # 5 - 1 full send

        # Truthful post-half board at t101: the half departure really left
        # a3@(8,6), a1@(7,6), b1@(8,7). Revaluing there projects army_moved=2
        # for the surviving side capture, which the sim confirms leaves a1.
        post_cells = {(8, 6): 'a3', (7, 6): 'a1', (8, 7): 'b1'}
        postData = self._map_data(10, 9, post_cells)
        post_map, post_general, _pe = self.load_map_and_generals_from_string(
            postData, turn=101, fill_out_tiles=False)
        post_player = post_general.player
        post_last = Move(post_map.At(8, 6), post_map.At(7, 6), True)
        out_post = advance_and_revalue_options(
            post_map, back, post_last, post_player,
            MapMatrix(post_map, 0.0), 5.0)
        self.assertEqual(1, len(out_post))
        post_moves = out_post[0].get_move_list()
        self.assertEqual(1, len(post_moves))
        self.assertFalse(post_moves[0].move_half)
        self.assertEqual(2, post_moves[0].army_moved)  # 3 - 1 full send
        replay_flow_moves(self, post_map, post_player, post_moves, {
            (8, 6): (post_player, 1), (7, 6): (post_player, 1),
            (8, 7): (post_player, 1)})

        # A same-coords move with the WRONG half flag spends army from the
        # segment head with different half-ness, so the shared classifier
        # invalidates the whole plan (the fork's army accounting is broken)
        # rather than merely declining to advance it.
        wrong = Move(map.At(8, 6), map.At(7, 6), False)
        out_wrong = advance_and_revalue_options(
            map, back, wrong, player, MapMatrix(map, 0.0), 5.0)
        self.assertEqual(0, len(out_wrong))

        # __iter__ emits one PathMove pair per move for half schedules so the
        # half flag survives on the head node.
        reinjected = ReinjectedPlanOption(
            [Move(map.At(8, 6), map.At(7, 6), True),
             Move(map.At(8, 6), map.At(8, 7))], [], 5.0, 2)
        path_moves = list(reinjected)
        self.assertEqual(2, len(path_moves))
        self.assertTrue(path_moves[0].move_half)

        # Replayed last: the pristine t100 board still carries a5@(8,6), so
        # the reinjected two-move line replays to the exact same outcomes.
        replay_flow_moves(self, map, player, all_moves, {
            (8, 6): (player, 1), (7, 6): (player, 1), (8, 7): (player, 1)})


if __name__ == '__main__':
    unittest.main()


# FlowExpansionCaptureOptimizer baseline history
# 0f 18p 0ig 26-12-08 post flow expand route optimization
