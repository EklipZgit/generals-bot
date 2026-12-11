import unittest

from Algorithms.TileIslandBuilder import TileIsland, TileIslandBuilder
from BehaviorAlgorithms.Flow.FlowGraphModels import IslandFlowNode
from BehaviorAlgorithms.FlowExpansion import (
    ArmyFlowExpanderV2,
    EnrichedFlowTurnsEntry,
    FlowBorderPairKey,
    FlowTurnsEntry,
)
from BehaviorAlgorithms.FlowExpansionGatherCapturePlanConverter import (
    FlowExpansionSpines,
    _path_city_count,
    _straightest_spine_path,
    find_flow_expansion_border_splits,
    find_flow_expansion_spines,
)
from BoardAnalyzer import BoardAnalyzer
from BehaviorAlgorithms.IterativeExpansion import FlowGraphMethod
from FlowExpansionProof import (
    ProofCoord,
    ProofEdge,
    coord_pairs,
    plan_edges,
    replay_flow_proof,
    split_edges,
    tile_coord,
)
from Gather.GatherCapturePlan import GatherCapturePlan
from Models.GatherTreeNode import GatherTreeNode
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


class FlowExpansionGatherCapturePlanConverterTests(TestBase):
    """Tests for the border-optimization/routing converter.

    Covers the cases pinned by
    Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
    and the border-split solver fixtures (single/double target borders,
    overkill budgets, orphan accounting). Each planner case is followed by an
    all-AFK GameSimulatorHost proof replay asserting exact (owner, army)
    outcomes, including counterfactual replays of rejected candidates.
    """

    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
    # + Tests/test_FlowExpansionGatherCapturePlanConverter.py:
    # cell tokens: a# player0 army, b# player1 army, aG# player0 general,
    # bG# player1 general, aC#/bC# owned city, C# neutral city, N# neutral army.
    @staticmethod
    def _map_data(width: int, height: int, cells: dict[tuple[int, int], str]) -> str:
        """Build map text from typed (x, y) -> token cells on a 5-char pitch.

        Injects aG1/bG1 generals into the first free cells so the loader always
        has both generals; gameplay coords are expected to occupy `cells`.
        """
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

    @staticmethod
    def _tiles(map, coords) -> set[Tile]:
        return {map.GetTile(x, y) for x, y in coords}

    @staticmethod
    def _coords(tiles) -> set[tuple[int, int]]:
        return {(t.x, t.y) for t in tiles}

    @staticmethod
    def _can_enter_all(_src: Tile, _dst: Tile) -> bool:
        return True

    def _load(self, mapData: str):
        # No fill_out_tiles: converter fixtures assert exact file armies and
        # skip the score/fog reconciliation entirely.
        return self.load_map_and_generals_from_string(mapData, turn=100, fill_out_tiles=False)

    def _replay(
            self, mapData: str, edges: list[ProofEdge],
            expected: dict[ProofCoord, tuple[int, int]],
            opponent_moves: str | None = None) -> None:
        """Reload a fresh authoritative map and replay edges on an all-AFK host."""
        truth, general, _enemy = self._load(mapData)
        replay_flow_proof(self, truth, general.player, edges, expected,
                          opponent_moves=opponent_moves)

    def _spines_and_splits(
            self, cells: dict, width: int, height: int,
            friendly_coords, target_coords,
            expected_overkill: int = 0,
            friendly_island: int = 1, target_island: int = 2,
            invisible_coords=(),
            can_enter=None):
        """Load a fixture map and run spine search + border-split search on it."""
        mapData = self._map_data(width, height, cells)
        map, general, _enemy = self._load(mapData)
        friendly = self._tiles(map, friendly_coords)
        target = self._tiles(map, target_coords)
        for t in friendly | target:
            t.visible = True
        for x, y in invisible_coords:
            map.GetTile(x, y).visible = False
        island_by_tile: dict[Tile, int] = {t: friendly_island for t in friendly}
        island_by_tile.update({t: target_island for t in target})
        f_border = {t for t in friendly if any(a in target for a in t.movable)}
        t_border = {t for t in target if any(a in friendly for a in t.movable)}
        enter = can_enter or self._can_enter_all
        spines = find_flow_expansion_spines(
            friendly, target, f_border, t_border, general.player, enter)
        self.assertIsNotNone(spines)
        splits = find_flow_expansion_border_splits(
            spines, friendly, target, island_by_tile,
            lambda t: t.army, expected_overkill, enter)
        return map, general, spines, splits, mapData

    # ------------------------------------------------------------------
    # Spine routing
    # ------------------------------------------------------------------

    def test_target_spine_is_restricted_to_selected_set(self):
        # The pinned live-option target corridor; (1,1) is pathable but outside
        # the selected set, and the general/city/isolated extras sit off-path.
        pinned = ((10, 6), (9, 6), (8, 6), (7, 6), (6, 6), (5, 6), (5, 5), (5, 4),
                  (5, 3), (5, 2), (5, 1), (5, 0), (4, 0), (3, 0), (2, 0), (1, 0),
                  (0, 0), (0, 1))
        cells = {(1, 1): 'N2'}
        for x, y in pinned:
            cells[(x, y)] = 'b1'
        cells[(11, 0)] = 'bG9'    # off-path general
        cells[(11, 5)] = 'bC4'    # off-path target-side city
        cells[(11, 7)] = 'b7'     # isolated target tile
        friendly_coords = [(11, 6), (12, 6), (12, 5)]
        cells[(11, 6)] = 'a3'
        cells[(12, 6)] = 'a4'
        # a34 so the actual routed gather genuinely funds all 18 b1 captures
        # (net gatherable 38 vs cost 36) in the proof playback below.
        cells[(12, 5)] = 'a34'
        # width 13: the (12,x) friendly spine tiles are real map columns, not
        # out-of-bounds drops (a 12-wide map silently discarded them).
        map, _g, spines, _splits, mapData = self._spines_and_splits(
            cells, 13, 8, friendly_coords, list(pinned) + [(11, 0), (11, 5), (11, 7)])
        self.assertEqual(pinned, tuple((t.x, t.y) for t in spines.target))
        self.assertEqual((11, 6), (spines.friendly[0].x, spines.friendly[0].y))
        target_coords = self._coords(spines.target)
        for off_path in ((1, 1), (11, 0), (11, 5), (11, 7)):
            self.assertNotIn(off_path, target_coords)

        # Proof playback: the actual selected spine route on a fresh truth map.
        # 38 gatherable - 36 capture cost lands a3 on the deepest tile; every
        # gather source drains to a1 and the skipped tiles stay untouched.
        route = [tile_coord(t) for t in reversed(spines.friendly)]
        route += [tile_coord(t) for t in spines.target]
        self._replay(mapData, coord_pairs(route), {
            (0, 1): (0, 3),    # deepest capture terminal
            (0, 0): (0, 1),    # prior capture tile drained to its a1 remainder
            (12, 5): (0, 1), (12, 6): (0, 1), (11, 6): (0, 1),
            (11, 7): (1, 7),   # isolated off-spine target untouched
            (1, 1): (-1, 2),   # pathable-but-unselected tile unchanged
        })

    def test_friendly_spine_tie_prefers_cities_and_general(self):
        # Two equal-distance outward routes from the crossover; the one through
        # the city + general must win the friendly-side tie-break.
        cells = {
            (5, 5): 'b2', (4, 5): 'b1',
            (6, 5): 'a9',
            (6, 4): 'a2', (5, 4): 'a2', (4, 4): 'a2',
            (6, 6): 'a2', (5, 6): 'aC3', (4, 6): 'aG7',
        }
        friendly_coords = [(6, 5), (6, 4), (5, 4), (4, 4), (6, 6), (5, 6), (4, 6)]
        target_coords = [(5, 5), (4, 5)]
        _map, _g, spines, _s, mapData = self._spines_and_splits(
            cells, 8, 8, friendly_coords, target_coords)
        self.assertEqual((4, 6), (spines.friendly[-1].x, spines.friendly[-1].y))
        self.assertIn((5, 6), self._coords(spines.friendly))
        self.assertIn((4, 6), self._coords(spines.friendly))

        # Proof playback of the actual spine: aG7->aC3->a2->a9 gather then the
        # b2,b1 captures. The owned city/general sources drain to a1 and pick
        # up +1 on each even turn (102, 104) -> a3; the equal-depth a2 branch
        # (6,4),(5,4),(4,4) is never touched.
        route = [tile_coord(t) for t in reversed(spines.friendly)]
        route += [tile_coord(t) for t in spines.target]
        self._replay(mapData, coord_pairs(route), {
            (4, 5): (0, 13),   # final capture terminal
            (5, 5): (0, 1), (6, 5): (0, 1), (6, 6): (0, 1),
            (5, 6): (0, 3),    # drained city source + two even-turn bonuses
            (4, 6): (0, 3),    # drained general source + two even-turn bonuses
            (6, 4): (0, 2), (5, 4): (0, 2), (4, 4): (0, 2),
        })

    def test_owned_target_side_tile_is_not_omitted_from_spine(self):
        # An owned pass-through tile inside the target spine must stay on it.
        cells = {
            (5, 5): 'b2', (4, 5): 'a6', (3, 5): 'b1', (2, 5): 'b1',
            (6, 5): 'a9',
        }
        _map, _g, spines, _s, mapData = self._spines_and_splits(
            cells, 8, 8, [(6, 5)], [(5, 5), (4, 5), (3, 5), (2, 5)])
        self.assertEqual(
            {(5, 5), (4, 5), (3, 5), (2, 5)}, self._coords(spines.target))

        # Proof playback: owned pass-through (4,5) merges the b2-capture stack
        # and still funds the b1 corridor; it drains to a1 like any source.
        route = [tile_coord(t) for t in reversed(spines.friendly)]
        route += [tile_coord(t) for t in spines.target]
        self._replay(mapData, coord_pairs(route), {
            (2, 5): (0, 7),
            (4, 5): (0, 1),
            (5, 5): (0, 1), (3, 5): (0, 1), (6, 5): (0, 1),
        })

    def test_singleton_spines_for_direct_crossover(self):
        cells = {(6, 5): 'a9', (5, 5): 'b3'}
        _map, _g, spines, splits, mapData = self._spines_and_splits(
            cells, 8, 8, [(6, 5)], [(5, 5)])
        self.assertEqual([(6, 5)], [(t.x, t.y) for t in spines.friendly])
        self.assertEqual([(5, 5)], [(t.x, t.y) for t in spines.target])
        self.assertEqual([], splits)

        # Proof playback: singleton crossover, a9 sends 8 vs b3 -> a5.
        route = [tile_coord(t) for t in reversed(spines.friendly)]
        route += [tile_coord(t) for t in spines.target]
        self._replay(mapData, coord_pairs(route), {
            (5, 5): (0, 5),
            (6, 5): (0, 1),
        })

    # ------------------------------------------------------------------
    # Border splits: pinned main spine + JX=(11,7)/HX=(10,7) split pair
    # ------------------------------------------------------------------

    # Pinned spine: friendly (12,5)->(15,5), crossover into target corridor
    # (11,5)->(11,0). Split region lives off-spine at x=10-12, y=6-8.
    _SPLIT_SPINE_FRIENDLY = ((12, 5), (13, 5), (14, 5), (15, 5))
    _SPLIT_SPINE_TARGET = ((11, 5), (11, 4), (11, 3), (11, 2), (11, 1), (11, 0))
    _SPLIT_MAIN_CELLS = {
        (12, 5): 'a4', (13, 5): 'a3', (14, 5): 'a2', (15, 5): 'a2',
        (11, 5): 'b1', (11, 4): 'b1', (11, 3): 'b1', (11, 2): 'b1', (11, 1): 'b1', (11, 0): 'b1',
        (10, 7): 'b1',  # HX split target (single) / first of double tail
    }
    _SPLIT_MAIN_FRIENDLY = [(12, 5), (13, 5), (14, 5), (15, 5)]
    _SPLIT_MAIN_TARGET = [(11, 5), (11, 4), (11, 3), (11, 2), (11, 1), (11, 0), (10, 7)]

    def _pinned_spines(self, map, friendly_coords=None, target_coords=None) -> FlowExpansionSpines:
        """Resolve the standard split-fixture spine coords to this map's tiles."""
        fcoords = friendly_coords or self._SPLIT_SPINE_FRIENDLY
        tcoords = target_coords or self._SPLIT_SPINE_TARGET
        return FlowExpansionSpines(
            friendly=tuple(map.GetTile(x, y) for x, y in fcoords),
            target=tuple(map.GetTile(x, y) for x, y in tcoords))

    def _split_case(self, excess: int, double: bool, expected_overkill: int, fog_len: int):
        cells = dict(self._SPLIT_MAIN_CELLS)
        if double:
            cells[(10, 8)] = 'b1'
            cells[(11, 7)] = 'a2'
            cells[(12, 7)] = f'a{4 + excess}'
            cells[(12, 6)] = 'a1'
            friendly = self._SPLIT_MAIN_FRIENDLY + [(11, 7), (12, 7), (12, 6)]
            target = self._SPLIT_MAIN_TARGET + [(10, 8)]
        else:
            cells[(11, 7)] = f'a{3 + excess}'
            friendly = self._SPLIT_MAIN_FRIENDLY + [(11, 7)]
            target = self._SPLIT_MAIN_TARGET
        invisible = ([(11, 1), (11, 0)] if fog_len == 2 else
                     [(11, 4), (11, 3), (11, 2), (11, 1), (11, 0)] if fog_len == 5 else [])
        mapData = self._map_data(16, 9, cells)
        map, general, _enemy = self._load(mapData)
        friendly_set = self._tiles(map, friendly)
        target_set = self._tiles(map, target)
        for t in friendly_set | target_set:
            t.visible = True
        for x, y in invisible:
            map.GetTile(x, y).visible = False
        island_by_tile: dict[Tile, int] = {t: 1 for t in friendly_set}
        island_by_tile.update({t: 2 for t in target_set})
        spines = self._pinned_spines(map)
        splits = find_flow_expansion_border_splits(
            spines, friendly_set, target_set, island_by_tile,
            lambda t: t.army, expected_overkill, self._can_enter_all)
        return map, general, splits, mapData

    _SPLIT_CASES = [
        (0, 0, 0, True),
        (1, 0, 0, False),
        (1, 2, 0, True),
        (2, 2, 0, False),
        (2, 5, 0, True),
        (3, 5, 0, False),
        (3, 5, 1, True),
        (1, 0, 1, True),
    ]

    @staticmethod
    def _fog_allowance_for(fog_len: int) -> int:
        """flow_expansion_fog_allowance equivalent for the fixture suffix."""
        return 2 if fog_len == 5 else 1 if fog_len == 2 else 0

    def test_border_split_single_target_budget_matrix(self):
        for excess, fog_len, expected_overkill, chosen in self._SPLIT_CASES:
            with self.subTest(excess=excess, fog_len=fog_len, expected_overkill=expected_overkill):
                _map, _g, splits, mapData = self._split_case(
                    excess, double=False, expected_overkill=expected_overkill, fog_len=fog_len)
                # Whether the solver accepts or rejects, the candidate route
                # itself is affordable on the truth map: JX a{3+excess} sends
                # {2+excess} past b1 -> the capture lands with {1+excess} army.
                if chosen:
                    self.assertEqual(1, len(splits))
                    split = splits[0]
                    self.assertEqual({(10, 7)}, self._coords(split.target))
                    self.assertEqual((), split.gather_edges)
                    self.assertEqual(excess, split.overkill)
                    self.assertEqual((11, 7), (split.root.x, split.root.y))
                    edges = split_edges(split)
                else:
                    self.assertEqual([], splits)
                    # Counterfactual: replay the rejected candidate anyway to
                    # prove it was excluded for budget, not legality - the
                    # observed excess exceeds overkill budget + fog allowance.
                    edges = [((11, 7), (10, 7))]
                    self.assertGreater(
                        excess, expected_overkill + self._fog_allowance_for(fog_len),
                        'rejected candidate should waste more than the budget allows')
                self._replay(mapData, edges, {
                    (10, 7): (0, 1 + excess),
                    (11, 7): (0, 1),
                })

    def test_border_split_double_target_flows_donor_via_root(self):
        for excess, fog_len, expected_overkill, chosen in self._SPLIT_CASES:
            with self.subTest(excess=excess, fog_len=fog_len, expected_overkill=expected_overkill):
                _map, _g, splits, mapData = self._split_case(
                    excess, double=True, expected_overkill=expected_overkill, fog_len=fog_len)
                if chosen:
                    self.assertEqual(1, len(splits))
                    split = splits[0]
                    # donor KX=(12,7) must gather through JX=(11,7) into the
                    # two-tile enemy tail (10,7)->(10,8)
                    self.assertEqual({(10, 7), (10, 8)}, self._coords(split.target))
                    self.assertEqual({((12, 7), (11, 7))},
                                     {((s.x, s.y), (p.x, p.y)) for s, p in split.gather_edges})
                    self.assertEqual(excess, split.overkill)
                    self.assertEqual((11, 7), (split.root.x, split.root.y))
                    edges = split_edges(split)
                else:
                    self.assertEqual([], splits)
                    # Counterfactual replay of the same donor route the solver
                    # declined: affordable, but its excess exceeds budget.
                    edges = [((12, 7), (11, 7)), ((11, 7), (10, 7)), ((10, 7), (10, 8))]
                    self.assertGreater(
                        excess, expected_overkill + self._fog_allowance_for(fog_len),
                        'rejected candidate should waste more than the budget allows')
                self._replay(mapData, edges, {
                    (10, 8): (0, 1 + excess),   # deepest capture terminal
                    (10, 7): (0, 1), (11, 7): (0, 1), (12, 7): (0, 1),
                    (12, 6): (0, 1),            # a1 bridge untouched
                })

    # ------------------------------------------------------------------
    # Shared overkill: two direct paths each waste one -> choose one
    # ------------------------------------------------------------------

    def test_shared_overkill_budget_picks_single_split(self):
        # Two independent donor->enemy pairs, each producing overkill 1.
        # expected_overkill 1 affords exactly one; 2 affords both.
        for expected_overkill, expected_count in ((1, 1), (2, 2)):
            with self.subTest(expected_overkill=expected_overkill):
                cells = dict(self._SPLIT_MAIN_CELLS)
                cells[(11, 7)] = 'a4'
                cells[(10, 7)] = 'b1'
                cells[(11, 8)] = 'a4'
                cells[(10, 8)] = 'b1'
                friendly = self._SPLIT_MAIN_FRIENDLY + [(11, 7), (11, 8)]
                target = self._SPLIT_MAIN_TARGET + [(10, 8)]
                mapData = self._map_data(16, 10, cells)
                map, _g, _e = self._load(mapData)
                friendly_set = self._tiles(map, friendly)
                target_set = self._tiles(map, target)
                for t in friendly_set | target_set:
                    t.visible = True
                island_by_tile: dict[Tile, int] = {t: 1 for t in friendly_set}
                island_by_tile.update({t: 2 for t in target_set})
                splits = find_flow_expansion_border_splits(
                    self._pinned_spines(map), friendly_set, target_set, island_by_tile,
                    lambda t: t.army, expected_overkill, self._can_enter_all)
                self.assertEqual(expected_count, len(splits))
                for split in splits:
                    self.assertEqual(1, len(split.target))
                    self.assertEqual(1, split.overkill)

                # Proof playback of the actually chosen splits: each a4 donor
                # sends 3 past b1 -> captured target lands a2, sources a1.
                edges: list[ProofEdge] = []
                captured: set[ProofCoord] = set()
                for split in splits:
                    edges += split_edges(split)
                    captured.add(tile_coord(split.target[0]))
                expected: dict[ProofCoord, tuple[int, int]] = {
                    (10, 7): (0, 2) if (10, 7) in captured else (1, 1),
                    (10, 8): (0, 2) if (10, 8) in captured else (1, 1),
                    (11, 7): (0, 1) if (11, 7) in {tile_coord(s.root) for s in splits} else (0, 4),
                    (11, 8): (0, 1) if (11, 8) in {tile_coord(s.root) for s in splits} else (0, 4),
                }
                self._replay(mapData, edges, expected)

                if expected_overkill == 1:
                    # Counterfactual on an independent board: playing BOTH
                    # direct edges captures both targets a2 - total observed
                    # excess 2 exceeds the shared budget of 1, proving the
                    # solver's single-split choice was a budget decision.
                    self._replay(mapData, [((11, 7), (10, 7)), ((11, 8), (10, 8))], {
                        (10, 7): (0, 2),
                        (10, 8): (0, 2),
                        (11, 7): (0, 1),
                        (11, 8): (0, 1),
                    })

    # ------------------------------------------------------------------
    # Strict orphan right-shift (spine pinned: (6,1)->(5,1) crossover)
    # ------------------------------------------------------------------

    _ORPHAN_SPINE_FRIENDLY = ((6, 1), (7, 1), (8, 1), (9, 1))
    _ORPHAN_SPINE_TARGET = ((5, 1), (4, 1), (3, 1), (2, 1), (1, 1), (0, 1))
    _ORPHAN_CELLS = {
        (9, 1): 'a3', (8, 1): 'a3', (7, 1): 'a3', (6, 1): 'a5',
        (5, 1): 'b1', (4, 1): 'b1', (3, 1): 'b1', (2, 1): 'b1', (1, 1): 'b1', (0, 1): 'b1',
        (7, 2): 'a3', (8, 3): 'a3', (9, 3): 'a3',
        (6, 2): 'b1', (7, 3): 'b1',   # upper border enemies (army 1)
        (5, 2): 'b2', (6, 3): 'b2',   # back enemies (army 2)
    }
    _ORPHAN_FRIENDLY = [(9, 1), (8, 1), (7, 1), (6, 1), (7, 2), (8, 3), (9, 3)]
    _ORPHAN_TARGET = [(5, 1), (4, 1), (3, 1), (2, 1), (1, 1), (0, 1),
                      (6, 2), (7, 3), (5, 2), (6, 3)]

    def _orphan_case(self, army8x2: int):
        cells = dict(self._ORPHAN_CELLS)
        cells[(8, 2)] = f'a{army8x2}'
        friendly = self._ORPHAN_FRIENDLY + [(8, 2)]
        mapData = self._map_data(10, 5, cells)
        map, _g, _e = self._load(mapData)
        friendly_set = self._tiles(map, friendly)
        target_set = self._tiles(map, self._ORPHAN_TARGET)
        island_by_tile: dict[Tile, int] = {t: 1 for t in friendly_set}
        island_by_tile.update({t: 2 for t in target_set})
        spines = FlowExpansionSpines(
            friendly=tuple(map.GetTile(x, y) for x, y in self._ORPHAN_SPINE_FRIENDLY),
            target=tuple(map.GetTile(x, y) for x, y in self._ORPHAN_SPINE_TARGET))
        splits = find_flow_expansion_border_splits(
            spines, friendly_set, target_set, island_by_tile,
            lambda t: t.army, 0, self._can_enter_all)
        return map, splits, mapData

    @staticmethod
    def _edge_coords(edges) -> set[tuple[tuple[int, int], tuple[int, int]]]:
        return {((s.x, s.y), (p.x, p.y)) for s, p in edges}

    @staticmethod
    def _target_coords(split) -> list[tuple[int, int]]:
        return [(t.x, t.y) for t in split.target]

    def test_strict_orphan_right_shift_army1(self):
        # (8,2) army 1: only the upper direct split on (6,2) is affordable;
        # committing lower donors would strand (9,3).
        _map, splits, mapData = self._orphan_case(army8x2=1)
        self.assertEqual(1, len(splits))
        split = splits[0]
        self.assertEqual((7, 2), (split.root.x, split.root.y))
        self.assertEqual([(6, 2)], self._target_coords(split))
        self.assertEqual(set(), self._edge_coords(split.gather_edges))
        self.assertEqual(0, split.overkill)

        # Proof playback: the selected upper split captures (6,2) down to a1,
        # and the kept lower donors still retrieve up the spine to a7 on (8,1)
        # while the lower enemy targets stay untouched.
        edges = split_edges(split) + [
            ((9, 3), (8, 3)), ((8, 3), (8, 2)), ((8, 2), (8, 1))]
        self._replay(mapData, edges, {
            (6, 2): (0, 1), (7, 2): (0, 1),
            (8, 1): (0, 7),
            (9, 3): (0, 1), (8, 3): (0, 1), (8, 2): (0, 1),
            (7, 3): (1, 1), (6, 3): (1, 2), (5, 2): (1, 2),
        })
        # Counterfactual on an independent board: forcing the lower direct
        # also takes (7,3) down to a1, but (9,3) stays a3 stranded behind the
        # depleted (8,3) a1 - no legal traverse from a 1 exists, which is why
        # the solver refused the lower split.
        self._replay(mapData, [((7, 2), (6, 2)), ((8, 3), (7, 3))], {
            (6, 2): (0, 1), (7, 2): (0, 1),
            (7, 3): (0, 1), (8, 3): (0, 1), (9, 3): (0, 3), (8, 2): (0, 1),
            (6, 3): (1, 2), (5, 2): (1, 2),
        })

    def test_strict_orphan_right_shift_army2(self):
        # (8,2) army 2: upper direct plus both lower targets with two donors
        # merging into (8,3).
        _map, splits, mapData = self._orphan_case(army8x2=2)
        self.assertEqual(2, len(splits))
        by_root = {(s.root.x, s.root.y): s for s in splits}
        upper = by_root[(7, 2)]
        self.assertEqual([(6, 2)], self._target_coords(upper))
        self.assertEqual(set(), self._edge_coords(upper.gather_edges))
        self.assertEqual(0, upper.overkill)
        lower = by_root[(8, 3)]
        self.assertEqual([(7, 3), (6, 3)], self._target_coords(lower))
        self.assertEqual({((9, 3), (8, 3)), ((8, 2), (8, 3))},
                         self._edge_coords(lower.gather_edges))
        self.assertEqual(0, lower.overkill)

        # Proof playback of both actual splits: every consumed donor drains
        # to a1, both border captures land a1, and the a2 back enemy (5,2)
        # stays untouched.
        edges: list[ProofEdge] = []
        for split in splits:
            edges += split_edges(split)
        self._replay(mapData, edges, {
            (6, 2): (0, 1), (7, 2): (0, 1),
            (7, 3): (0, 1), (6, 3): (0, 1),
            (9, 3): (0, 1), (8, 3): (0, 1), (8, 2): (0, 1),
            (5, 2): (1, 2),
        })

    # ------------------------------------------------------------------
    # Orphan-cost regressions
    # ------------------------------------------------------------------

    def test_orphan_cost_zero_when_all_unused_consumed(self):
        # A split that consumes every unused friendly tile at exact capture
        # must not charge the consumed tiles as orphans.
        cells = dict(self._SPLIT_MAIN_CELLS)
        cells[(11, 7)] = 'a3'
        friendly = self._SPLIT_MAIN_FRIENDLY + [(11, 7)]
        target = self._SPLIT_MAIN_TARGET
        mapData = self._map_data(16, 9, cells)
        map, _g, _e = self._load(mapData)
        friendly_set = self._tiles(map, friendly)
        target_set = self._tiles(map, target)
        island_by_tile: dict[Tile, int] = {t: 1 for t in friendly_set}
        island_by_tile.update({t: 2 for t in target_set})
        splits = find_flow_expansion_border_splits(
            self._pinned_spines(map), friendly_set, target_set, island_by_tile,
            lambda t: t.army, 0, self._can_enter_all)
        # JX army 3 -> supply 2, cost 2, extra 0; it is the ONLY unused friendly,
        # so consuming it must yield orphan cost 0 and the split is accepted.
        self.assertEqual(1, len(splits))
        self.assertEqual({(10, 7)}, self._coords(splits[0].target))
        self.assertEqual(0, splits[0].overkill)

        # Proof playback: exact capture leaves a1 on both ends.
        self._replay(mapData, split_edges(splits[0]), {
            (10, 7): (0, 1),
            (11, 7): (0, 1),
        })

    def test_orphan_cost_charges_window_excluded_donor(self):
        # A donor outside the first-two-island window cannot be allocated; an
        # inside-window split that disconnects it must pay orphan cost.
        cells = dict(self._SPLIT_MAIN_CELLS)
        cells[(11, 7)] = 'a3'
        cells[(11, 8)] = 'a5'
        cells[(11, 9)] = 'a5'
        # island-3 bridges keep the donor chain spine-connected before the
        # split so its disconnection is a real orphan cost, not a vacuous one.
        cells[(12, 6)] = 'a1'
        cells[(12, 7)] = 'a1'
        friendly = self._SPLIT_MAIN_FRIENDLY + [(11, 7), (11, 8), (11, 9), (12, 6), (12, 7)]
        target = self._SPLIT_MAIN_TARGET
        mapData = self._map_data(16, 11, cells)
        map, _g, _e = self._load(mapData)
        spine_f = self._tiles(map, self._SPLIT_MAIN_FRIENDLY)
        spine_t = self._tiles(map, self._SPLIT_SPINE_TARGET)
        window_f = self._tiles(map, self._SPLIT_MAIN_FRIENDLY + [(11, 7)])
        window_t = self._tiles(map, self._SPLIT_MAIN_TARGET)
        island3 = self._tiles(map, [(11, 8), (11, 9), (12, 6), (12, 7)])
        island_by_tile: dict[Tile, int] = {}
        for t in spine_f | window_f:
            island_by_tile[t] = 1
        for t in spine_t | window_t:
            island_by_tile[t] = 2
        for t in island3:
            island_by_tile[t] = 3
        friendly_set = self._tiles(map, friendly)
        target_set = self._tiles(map, target)
        spines = FlowExpansionSpines(
            friendly=tuple(map.GetTile(x, y) for x, y in self._SPLIT_SPINE_FRIENDLY),
            target=tuple(map.GetTile(x, y) for x, y in self._SPLIT_SPINE_TARGET))
        splits = find_flow_expansion_border_splits(
            spines, friendly_set, target_set, island_by_tile,
            lambda t: t.army, 0, self._can_enter_all)
        # (11,8)/(11,9) sit on island 3, outside the window, and lose their only
        # friendly neighbor (11,7) to the split: their army is orphaned, so the
        # split must be rejected outright at budget 0.
        self.assertEqual([], splits)

        # Counterfactual A on an independent board: the rejected single-edge
        # candidate IS affordable - it takes (10,7) to a1 and strands the loaded
        # (11,8)/(11,9) a5 donors behind the depleted (11,7) a1.
        self._replay(mapData, [((11, 7), (10, 7))], {
            (10, 7): (0, 1),
            (11, 7): (0, 1),
            (11, 8): (0, 5), (11, 9): (0, 5),
        })
        # Counterfactual B: the donor-preserving route the solver could not
        # express inside the window - donors flow 11,9->11,8->11,7->12,7->12,6
        # and land a14 on the spine tile (12,5), proving the tiles were only
        # rejected for window/orphan accounting, not affordability.
        self._replay(mapData, [
            ((11, 9), (11, 8)), ((11, 8), (11, 7)), ((11, 7), (12, 7)),
            ((12, 7), (12, 6)), ((12, 6), (12, 5)),
        ], {
            (12, 5): (0, 14),
            (11, 9): (0, 1), (11, 8): (0, 1), (11, 7): (0, 1),
            (12, 7): (0, 1), (12, 6): (0, 1),
        })

    # ------------------------------------------------------------------
    # Target matching across aligned rows (offsets -1, 0, +1)
    # ------------------------------------------------------------------

    def _matching_case(self, offset: int, donor_army: int):
        """Two-row fixture: b1 targets (6,2) and (6+offset,3) with a{2|3}
        friendlies (7,2),(8,2) / (7+offset,3),(8+offset,3) - one row's pair
        must not steal the other row's donor. Outside-window a1 bridges keep
        unspent back-row tiles spine-connected for orphan accounting."""
        cells = {}
        # main spine corridor y=1 so rows stay off-spine
        for x in (6, 7, 8, 9):
            cells[(x, 1)] = 'a3'
        for x in range(6):
            cells[(x, 1)] = 'b1'
        cells[(6, 2)] = 'b1'           # top target army 1 -> cost 2
        cells[(6 + offset, 3)] = 'b1'  # bottom target army 1 -> cost 2
        for coord in ((7, 2), (8, 2), (7 + offset, 3), (8 + offset, 3)):
            cells[coord] = f'a{donor_army}'
        friendly = [(6, 1), (7, 1), (8, 1), (9, 1), (7, 2), (8, 2),
                    (7 + offset, 3), (8 + offset, 3)]
        target = [(5, 1), (4, 1), (3, 1), (2, 1), (1, 1), (0, 1), (6, 2), (6 + offset, 3)]
        bridge = None
        if offset == -1:
            # (8,3) a1 touches top-row (8,2); island 3 keeps it out of the
            # split window and out of the consumed set.
            bridge = (8, 3)
        elif offset == 1:
            # (9,2) a1 touches spine tile (9,1) directly.
            bridge = (9, 2)
        if bridge is not None:
            cells[bridge] = 'a1'
            friendly.append(bridge)
        mapData = self._map_data(12, 5, cells)
        map, _g, _e = self._load(mapData)
        friendly_set = self._tiles(map, friendly)
        target_set = self._tiles(map, target)
        for t in friendly_set | target_set:
            t.visible = True
        island_by_tile: dict[Tile, int] = {t: 1 for t in friendly_set}
        island_by_tile.update({t: 2 for t in target_set})
        if bridge is not None:
            island_by_tile[map.GetTile(*bridge)] = 3
        spines = FlowExpansionSpines(
            friendly=tuple(map.GetTile(x, y) for x, y in ((6, 1), (7, 1), (8, 1), (9, 1))),
            target=tuple(map.GetTile(x, y) for x, y in ((5, 1), (4, 1), (3, 1), (2, 1), (1, 1), (0, 1))))
        splits = find_flow_expansion_border_splits(
            spines, friendly_set, target_set, island_by_tile,
            lambda t: t.army, 0, self._can_enter_all)
        return map, splits, bridge, mapData

    def test_matching_rows_choose_constrained_pairs(self):
        for offset in (-1, 0, 1):
            for donor_army in (2, 3):
                with self.subTest(offset=offset, donor_army=donor_army):
                    _map, splits, bridge, mapData = self._matching_case(offset, donor_army)
                    self.assertEqual(2, len(splits))
                    by_target: dict[tuple[int, int], object] = {}
                    for split in splits:
                        self.assertEqual(1, len(split.target))
                        by_target[(split.target[0].x, split.target[0].y)] = split
                    top = by_target[(6, 2)]
                    bottom = by_target[(6 + offset, 3)]
                    self.assertEqual((7, 2), (top.root.x, top.root.y))
                    self.assertEqual((7 + offset, 3), (bottom.root.x, bottom.root.y))
                    top_edges = {((s.x, s.y), (p.x, p.y)) for s, p in top.gather_edges}
                    bottom_edges = {((s.x, s.y), (p.x, p.y)) for s, p in bottom.gather_edges}
                    if donor_army == 2:
                        # 2s need their row's second tile to fund the b1 capture
                        self.assertEqual({((8, 2), (7, 2))}, top_edges)
                        self.assertEqual({((8 + offset, 3), (7 + offset, 3))}, bottom_edges)
                    else:
                        # 3s fund themselves: no gather edges at all
                        self.assertEqual(set(), top_edges)
                        self.assertEqual(set(), bottom_edges)
                    if bridge is not None:
                        bridge_tile = _map.GetTile(*bridge)
                        for split in splits:
                            self.assertNotIn(bridge_tile, split.friendly_tiles)

                    # Proof playback of both actual split lines: each b1 border
                    # target lands a1; a2 back donors are consumed to a1 while
                    # a3 donors stay untouched at a3.
                    edges: list[ProofEdge] = []
                    for split in splits:
                        edges += split_edges(split)
                    bottom_root = (7 + offset, 3)
                    bottom_donor = (8 + offset, 3)
                    donor_state = (0, 1) if donor_army == 2 else (0, 3)
                    self._replay(mapData, edges, {
                        (6, 2): (0, 1), (6 + offset, 3): (0, 1),
                        (7, 2): (0, 1), bottom_root: (0, 1),
                        (8, 2): donor_state, bottom_donor: donor_state,
                    })

    # ------------------------------------------------------------------
    # Phase-5 integration: three distinct GatherCapturePlans
    # ------------------------------------------------------------------

    def test_materialize_produces_three_disjoint_plans(self):
        # Main spine plus two affordable border splits must materialize as
        # three distinct GatherCapturePlans with disjoint tile sets.
        cells = dict(self._SPLIT_MAIN_CELLS)
        # Spine armies must actually fund the six-tile enemy corridor or the
        # materialized main plan is legitimately unaffordable and the routed
        # path correctly declines to the (disconnected-capture-incapable) legacy.
        cells[(12, 5)] = 'a8'
        cells[(13, 5)] = 'a8'
        cells[(14, 5)] = 'a8'
        cells[(15, 5)] = 'a8'
        cells[(11, 7)] = 'a4'
        cells[(10, 7)] = 'b1'
        cells[(11, 8)] = 'a4'
        cells[(10, 8)] = 'b1'
        mapData = self._map_data(16, 10, cells)
        map, general, enemy_general = self._load(mapData)

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemy_general, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis, averageTileIslandSize=5)
        builder.recalculate_tile_islands(enemy_general)

        expander = ArmyFlowExpanderV2(map)
        expander.method = FlowGraphMethod.OrToolsSimpleMinCost
        expander.friendlyGeneral = general
        expander.target_team = map.team_ids_by_player_index[enemy_general.player]
        expander.enemyGeneral = enemy_general
        expander.island_builder = builder

        friendlyIsland = TileIsland(self._tiles(map, [(12, 5), (13, 5), (14, 5), (15, 5), (11, 7), (11, 8)]), expander.team)
        targetIsland = TileIsland(self._tiles(map, [(11, 5), (11, 4), (11, 3), (11, 2), (11, 1), (11, 0), (10, 7), (10, 8)]), -1)
        gatherEntry = FlowTurnsEntry(
            turns=4, required_army=0, econ_value=0.0, army_remaining=0, gathered_army=20,
            included_friendly_flow_nodes=(IslandFlowNode(friendlyIsland, 0),),
            included_target_flow_nodes=(),
            incomplete_friendly_island_id=None, incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None, incomplete_target_tile_count=0)
        captureEntry = FlowTurnsEntry(
            turns=8, required_army=2, econ_value=12.0, army_remaining=0, gathered_army=20,
            included_friendly_flow_nodes=(),
            included_target_flow_nodes=(IslandFlowNode(targetIsland, 0),),
            incomplete_friendly_island_id=None, incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None, incomplete_target_tile_count=0)
        enriched = EnrichedFlowTurnsEntry(
            capture_entry=captureEntry, gather_entry=gatherEntry,
            gather_index=0, turns=12, combined_value_density=12.0 / 12)
        key = FlowBorderPairKey(friendlyIsland.unique_id, targetIsland.unique_id)
        plans = expander._materialize_plans({key: enriched})

        self.assertIsInstance(plans, list)
        self.assertEqual(3, len(plans))
        for plan in plans:
            self.assertIsInstance(plan, GatherCapturePlan)
        move_lists = [plan.get_move_list() for plan in plans]
        self.assertTrue(all(moves for moves in move_lists))
        # Each plan's declared length equals its actual move count.
        for plan, moves in zip(plans, move_lists):
            self.assertEqual(len(moves), plan.length)
            self.assertEqual(len(moves), plan._turns)
        # The two border splits are exact single-edge direct routes.
        direct = sorted(
            [((m.source.x, m.source.y), (m.dest.x, m.dest.y)) for m in moves]
            for moves in move_lists if len(moves) == 1)
        self.assertEqual([
            [((11, 7), (10, 7))],
            [((11, 8), (10, 8))],
        ], direct)
        # The main plan is the ordered choke trunk: gather spine reversed,
        # then the target corridor crossover-outward.
        trunk_moves = [((m.source.x, m.source.y), (m.dest.x, m.dest.y))
                       for m in max(move_lists, key=len)]
        self.assertEqual([
            ((15, 5), (14, 5)), ((14, 5), (13, 5)), ((13, 5), (12, 5)),
            ((12, 5), (11, 5)), ((11, 5), (11, 4)), ((11, 4), (11, 3)),
            ((11, 3), (11, 2)), ((11, 2), (11, 1)), ((11, 1), (11, 0)),
        ], trunk_moves)
        # Full target coverage: summed plan econ reproduces the entry econ.
        self.assertAlmostEqual(
            captureEntry.econ_value, sum(p.econValue for p in plans), places=5)
        seen: set = set()
        for plan in plans:
            self.assertFalse(seen & set(plan.tileSet), 'plans must not share tiles')
            seen |= set(plan.tileSet)
            self.assertGreater(plan.econValue, 0.0)
        total_turns = sum(p._turns for p in plans)
        self.assertLessEqual(total_turns, enriched.turns)

        # Proof playback: concatenate the actual move lists of all three plans
        # (disjoint resources, so ordering across plans is irrelevant) on a
        # fresh truth board. Four a8 spine tiles net 28 army against six b1
        # corridor captures costing 12 -> the trunk terminates at a17.
        edges: list[ProofEdge] = []
        for moves in sorted(move_lists, key=len, reverse=True):
            edges += [((m.source.x, m.source.y), (m.dest.x, m.dest.y))
                      for m in moves]
        self._replay(mapData, edges, {
            (11, 0): (0, 17), (11, 1): (0, 1),
            (10, 7): (0, 2), (11, 7): (0, 1),
            (10, 8): (0, 2), (11, 8): (0, 1),
        })

    # ------------------------------------------------------------------
    # Fog-allowance affordability (_routed_plan_is_affordable)
    # ------------------------------------------------------------------

    def _affordability_case(
            self, cells: dict, width: int, height: int,
            friendly_coords, target_coords,
            invisible_coords=(), discovered_off_coords=()):
        """Build a straight gather->capture chain plan and check affordability.

        friendly_coords are gathered left-to-right into target_coords; the
        target_path handed to _routed_plan_is_affordable is the capture order
        (crossover-adjacent first, deepest last) so its invisible suffix lines
        up with the plan's terminal moves.
        """
        map, general, _e = self._load(self._map_data(width, height, cells))
        for x, y in invisible_coords:
            map.GetTile(x, y).visible = False
        for x, y in discovered_off_coords:
            t = map.GetTile(x, y)
            t.visible = False
            t.discovered = False

        # Chain: last friendly -> first target -> ... -> deepest target (root).
        chain = list(friendly_coords) + list(target_coords)
        tiles = [map.GetTile(x, y) for x, y in chain]
        nodes = {t: GatherTreeNode(t, None) for t in tiles}
        for child, parent in zip(tiles, tiles[1:]):
            nodes[child].toTile = parent
            nodes[parent].children.append(nodes[child])
        plan = GatherCapturePlan.build_from_root_nodes(
            map, [nodes[tiles[-1]]], None, general.player,
            onlyCalculateFriendlyArmy=True)
        target_path = tuple(map.GetTile(x, y) for x, y in target_coords)
        expander = ArmyFlowExpanderV2(map)
        expander.friendlyGeneral = general
        affordable = expander._routed_plan_is_affordable(plan, general.player, target_path)
        # Expose the truth-board replay inputs: the raw map data plus the
        # ordered chain coords (friendly gather order then capture order),
        # from which consecutive pairs form the exact submitted edges.
        chain = list(friendly_coords) + list(target_coords)
        return affordable, self._map_data(width, height, cells), chain

    @staticmethod
    def _chain_edges(chain) -> list[ProofEdge]:
        """Consecutive coord pairs of an affordability chain = submitted edges."""
        return [(chain[i], chain[i + 1]) for i in range(len(chain) - 1)]

    def test_fog_allowance_two_tiles_borrows_deficit_one_not_two(self):
        # 2 invisible spine targets -> allowance 1: a single borrowed deficit
        # of 1 is affordable, a deficit of 2 is not.
        base = {(9, 5): 'a8', (8, 5): 'b1', (7, 5): 'b1'}
        friendly = [(9, 5)]
        targets = [(8, 5), (7, 5)]
        invisible = [(8, 5), (7, 5)]
        # Forecast sees defender 5 vs sent 5 -> deficit 1 (allowed).
        ok_cells = dict(base)
        ok_cells[(7, 5)] = 'b5'
        affordable, _forecast_data, chain = self._affordability_case(
            ok_cells, 11, 7, friendly, targets, invisible_coords=invisible)
        self.assertTrue(affordable)
        # Proof on the authoritative truth board (last defender really b4):
        # the same two edges execute and the deepest target lands a1.
        truth_cells = dict(ok_cells)
        truth_cells[(7, 5)] = 'b4'
        self._replay(self._map_data(11, 7, truth_cells), self._chain_edges(chain), {
            (9, 5): (0, 1), (8, 5): (0, 1), (7, 5): (0, 1),
        })
        # Defender 6 -> deficit 2 exceeds the allowance: rejected, and the
        # counterfactual replay shows the real capture fails leaving b1.
        bad_cells = dict(base)
        bad_cells[(7, 5)] = 'b6'
        affordable, mapData, chain = self._affordability_case(
            bad_cells, 11, 7, friendly, targets, invisible_coords=invisible)
        self.assertFalse(affordable)
        self._replay(mapData, self._chain_edges(chain), {
            (9, 5): (0, 1), (8, 5): (0, 1), (7, 5): (1, 1),
        })

    def test_fog_allowance_five_tiles_borrows_deficit_two_not_three(self):
        # 5 invisible spine targets -> allowance 2.
        cells = {(10, 5): 'a20', (9, 5): 'b1', (8, 5): 'b1', (7, 5): 'b1',
                 (6, 5): 'b1', (5, 5): 'b1'}
        friendly = [(10, 5)]
        targets = [(9, 5), (8, 5), (7, 5), (6, 5), (5, 5)]
        invisible = list(targets)
        # sent into (5,5) is 11; forecast defender 12 -> deficit 2 (allowed).
        ok_cells = dict(cells)
        ok_cells[(5, 5)] = 'b12'
        affordable, _forecast_data, chain = self._affordability_case(
            ok_cells, 12, 7, friendly, targets, invisible_coords=invisible)
        self.assertTrue(affordable)
        # Proof on truth (last defender really b10): the full five-edge chain
        # executes and every tile - sources and the terminal capture - is a1.
        truth_cells = dict(ok_cells)
        truth_cells[(5, 5)] = 'b10'
        self._replay(self._map_data(12, 7, truth_cells), self._chain_edges(chain), {
            (10, 5): (0, 1), (9, 5): (0, 1), (8, 5): (0, 1),
            (7, 5): (0, 1), (6, 5): (0, 1), (5, 5): (0, 1),
        })
        # Defender 13 -> deficit 3 exceeds allowance 2: rejected; the real
        # replay fails the last capture and leaves b2 behind.
        bad_cells = dict(cells)
        bad_cells[(5, 5)] = 'b13'
        affordable, mapData, chain = self._affordability_case(
            bad_cells, 12, 7, friendly, targets, invisible_coords=invisible)
        self.assertFalse(affordable)
        self._replay(mapData, self._chain_edges(chain), {
            (10, 5): (0, 1), (9, 5): (0, 1), (8, 5): (0, 1),
            (7, 5): (0, 1), (6, 5): (0, 1), (5, 5): (1, 2),
        })

    def test_fog_allowance_never_borrows_at_visible_or_predicted_city(self):
        # A visible deepest target removes the invisible suffix entirely, so
        # the same deficit is rejected; an undiscovered predicted city inside
        # the suffix retains its reserve and is never borrowed.
        cells = {(9, 5): 'a8', (8, 5): 'b1', (7, 5): 'b5'}
        friendly = [(9, 5)]
        targets = [(8, 5), (7, 5)]
        # (8,5) invisible but (7,5) visible -> no allowance at all.
        affordable, mapData, chain = self._affordability_case(
            cells, 11, 7, friendly, targets, invisible_coords=[(8, 5)])
        self.assertFalse(affordable)
        # Counterfactual truth replay: the b5 tie really does fail on the
        # visible tile, draining the defender to b0 while sources end a1.
        self._replay(mapData, self._chain_edges(chain), {
            (9, 5): (0, 1), (8, 5): (0, 1), (7, 5): (1, 0),
        })
        # Both invisible (allowance 1) but (7,5) is an undiscovered city:
        # predicted-city reserve applies and borrowing is forbidden.
        city_cells = dict(cells)
        city_cells[(7, 5)] = 'bC4'
        affordable, _forecast_data, chain = self._affordability_case(
            city_cells, 11, 7, friendly, targets,
            invisible_coords=[(8, 5), (7, 5)], discovered_off_coords=[(7, 5)])
        self.assertFalse(affordable)
        # Proof on the authoritative truth board where the city really is
        # bC5: the even-turn city growth makes the real capture fail too,
        # leaving b1 - the refusal was conservative but never wrong here.
        truth_cells = dict(city_cells)
        truth_cells[(7, 5)] = 'bC5'
        self._replay(self._map_data(11, 7, truth_cells), self._chain_edges(chain), {
            (9, 5): (0, 1), (8, 5): (0, 1), (7, 5): (1, 1),
        })

    def test_fog_allowance_never_borrows_mid_path_visible_tile(self):
        # With a 2-deep invisible suffix the allowance exists, but an
        # unaffordable VISIBLE capture earlier in the path is still rejected.
        cells = {(10, 5): 'a20', (9, 5): 'b1', (8, 5): 'b1', (7, 5): 'b99',
                 (6, 5): 'b1', (5, 5): 'b1'}
        friendly = [(10, 5)]
        targets = [(9, 5), (8, 5), (7, 5), (6, 5), (5, 5)]
        invisible = [(6, 5), (5, 5)]
        affordable, mapData, chain = self._affordability_case(
            cells, 12, 7, friendly, targets, invisible_coords=invisible)
        self.assertFalse(affordable)
        # Proof replay stops at the visible block: the b99 defender absorbs
        # the 15 sent and remains b84, and both later fog targets stay b1.
        self._replay(mapData, self._chain_edges(chain)[:3], {
            (10, 5): (0, 1), (9, 5): (0, 1), (8, 5): (0, 1),
            (7, 5): (1, 84), (6, 5): (1, 1), (5, 5): (1, 1),
        })

    def test_city_rich_spine_beats_longer_empty(self):
        # Friendly-side spine endpoint ranking puts collected city/general
        # count ahead of distance: a short path that ends on an owned city
        # must beat a longer straight run of empty tiles.  With no city on
        # any path the same fixture falls back to the farthest endpoint.
        east = [(6, 4), (7, 4), (8, 4), (9, 4)]
        north = [(5, 3), (5, 2)]
        side = {(5, 4)} | set(east) | set(north)

        def spine_for(city_token: str):
            cells = {(5, 4): 'a1'}
            for x, y in east:
                cells[(x, y)] = 'a1'
            for x, y in north[:-1]:
                cells[(x, y)] = 'a1'
            cells[north[-1]] = city_token
            map, general, _enemy = self._load(self._map_data(12, 7, cells))
            side_tiles = self._tiles(map, side)
            for t in side_tiles:
                t.visible = True
            border = map.GetTile(5, 4)
            return _straightest_spine_path(
                side_tiles, border, (1, 0), self._can_enter_all,
                city_weight=True, prefer_capture=False,
                as_player=general.player)

        city_path = spine_for('aC2')
        # (5,2) is only distance 2 from the border while the empty east run
        # reaches distance 4 at (9,4); the city still wins the endpoint rank.
        self.assertEqual((5, 4), (city_path[0].x, city_path[0].y))
        self.assertEqual((5, 2), (city_path[-1].x, city_path[-1].y))
        self.assertGreaterEqual(_path_city_count(city_path), 1)

        empty_path = spine_for('a1')
        self.assertEqual((9, 4), (empty_path[-1].x, empty_path[-1].y))
        self.assertEqual(0, _path_city_count(empty_path))

    def test_city_rich_spine_replay_reinforces_city(self):
        # GameSimulatorHost proof for test_city_rich_spine_beats_longer_empty:
        # the city-preferring spine is not just geometrically chosen - when its
        # border->endpoint chain is actually executed on a fresh authoritative
        # map the army arrives on the owned city and reinforces it, while the
        # longer empty east run is left untouched.  Border carries a real stack
        # (a8) so each hop is a legal full send; exact (owner, army) outcomes
        # are resolved by the sim, including the city growth bonus.
        cells = {
            (5, 4): 'a8', (5, 3): 'a1', (5, 2): 'aC4',
            (6, 4): 'a1', (7, 4): 'a1', (8, 4): 'a1', (9, 4): 'a1',
        }
        east = [(6, 4), (7, 4), (8, 4), (9, 4)]
        north = [(5, 3), (5, 2)]
        side = {(5, 4)} | set(east) | set(north)
        mapData = self._map_data(12, 7, cells)
        map, general, _enemy = self._load(mapData)
        side_tiles = self._tiles(map, side)
        for t in side_tiles:
            t.visible = True
        border = map.GetTile(5, 4)
        spine = _straightest_spine_path(
            side_tiles, border, (1, 0), self._can_enter_all,
            city_weight=True, prefer_capture=False,
            as_player=general.player)
        # The winning spine still ends on the owned city at (5,2), not the
        # farther empty (9,4); replay proves the choice is executable.
        self.assertEqual((5, 2), (spine[-1].x, spine[-1].y))
        edges = coord_pairs([(t.x, t.y) for t in spine])
        expected = {
            (5, 4): (general.player, 1),   # sent its stack down the spine
            (5, 3): (general.player, 1),   # passed the army through
            (5, 2): (general.player, 12),  # city received the stack + growth
            (9, 4): (general.player, 1),   # empty east run never entered
        }
        self._replay(mapData, edges, expected)


if __name__ == '__main__':
    unittest.main()


# FlowExpansionGatherCapturePlanConverter baseline history
# 0f 19p 0ig 26-12-08 post flow expand route optimization
