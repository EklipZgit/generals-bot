"""
Unit tests for ArmyFlowExpanderV2._preselect_knapsack_options - the extreme
pre-knapsack exact pass and density-ranked greedy fill that shrink the exact
solver feed on huge candidate sets.

Tests call the helper directly on synthetic GenericTilePlanOption sets built
from a real loaded map (no simulation).
"""

import unittest
from unittest.mock import patch

import BehaviorAlgorithms.FlowExpansion as FlowExpansion
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpander
from Gather import GatherDebug
from Gather.GatherCaptureGroupKnapsacker import GenericTilePlanOption
from Models import Move
from Tests.TestBase import TestBase
from ViewInfo import ViewInfo
from base.client.map import MapBase


class _RecordingViewInfo:
    """Minimal viewInfo stand-in capturing add_info_line calls."""

    __slots__ = ('lines',)

    def __init__(self):
        self.lines: list[str] = []

    def add_info_line(self, line: str) -> None:
        self.lines.append(line)


class FlowExpansionGreedyKnapsackTests(TestBase):
    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        GatherDebug.USE_DEBUG_ASSERTS = True
        super().__init__(methodName)

    # 8x2 map: player-a general/army tiles on the left, player-b on the right,
    # neutrals between. a5 is a hard friendly tile (army>1, not city/general);
    # a1/aC2/aG1 are reusable (army<=1 or city/general); bC3 is an enemy city.
    _MAP_DATA = """
|    |    |    |    |    |    |    |    |
aG1  a5   a1   aC2  N4   bC3  b4   bG1
a1   a1   N2   b2   b2   N1   a1   a1
|    |    |    |    |    |    |    |    |
"""

    def _build_expander(self) -> tuple[ArmyFlowExpanderV2, MapBase]:
        # fill_out_tiles=False: the helper only reads tile ownership/army/city
        # flags, and fog reconciliation cannot settle the synthetic enemy city.
        map, general, enemyGeneral = self.load_map_and_generals_from_string(
            self._MAP_DATA, 250, fill_out_tiles=False)
        expander = ArmyFlowExpanderV2(map)
        expander.friendlyGeneral = general
        expander.enemyGeneral = enemyGeneral
        expander.target_team = map.team_ids_by_player_index[enemyGeneral.player]
        expander.log_debug = False
        return expander, map

    def _build_greedy_options(self, map: MapBase) -> tuple[list[GenericTilePlanOption], list[int]]:
        """Seven options exercising every greedy-fill guard; densities 2.4..0.04."""
        options = [
            # 0: top density 2.4 - hard friendly a5 + enemy city bC3 + soft a1 + general
            GenericTilePlanOption(item='top-fill', length=4,
                                  tileSet={map.At(0, 0), map.At(1, 0), map.At(5, 0), map.At(2, 0)},
                                  econValue=9.6, army_source_key=100, army_spent=4.0),
            # 1: density 2.3 - shares enemy city bC3 -> hard conflict, skipped
            GenericTilePlanOption(item='hard-conflict', length=3,
                                  tileSet={map.At(5, 0), map.At(4, 0)},
                                  econValue=6.9, army_source_key=200, army_spent=3.0),
            # 2: density 2.2 - overlaps only reusable a1(2,0) + fresh neutral, new pool -> picked
            GenericTilePlanOption(item='soft-overlap', length=2,
                                  tileSet={map.At(2, 0), map.At(2, 1)},
                                  econValue=4.4, army_source_key=300, army_spent=2.0),
            # 3: density ~0.04 - 28 turns can never fit the 24 left -> removed
            GenericTilePlanOption(item='too-long', length=28,
                                  tileSet={map.At(6, 1), map.At(7, 1)},
                                  econValue=1.0, army_source_key=400, army_spent=1.0),
            # 4: density 2.0 - disjoint, stays for exact
            GenericTilePlanOption(item='mid', length=5,
                                  tileSet={map.At(6, 0), map.At(3, 1), map.At(0, 1)},
                                  econValue=10.0, army_source_key=500, army_spent=5.0),
            # 5: density 1.0 - disjoint, stays for exact
            GenericTilePlanOption(item='low', length=1,
                                  tileSet={map.At(7, 1)},
                                  econValue=1.0, army_source_key=600, army_spent=1.0),
            # 6: density 2.0 - same army pool as option 0 and overlaps its tiles -> excluded
            GenericTilePlanOption(item='same-pool', length=2,
                                  tileSet={map.At(0, 0), map.At(4, 1)},
                                  econValue=4.0, army_source_key=100, army_spent=4.0),
        ]
        return options, [0, 1, 2, 3, 4, 5, 6]

    def test_preselect__extreme_knapsack_solves_group_variants_and_returns_remainder(self):
        """Budget 21 with a >3.0 v/t candidate: the exact pass picks the best variant
        of each extreme group (mutex), fixed plans leave the remainder for the
        exact solver, and unused turns come back."""
        expander, map = self._build_expander()
        view_info = _RecordingViewInfo()
        options = [
            # Same variant group 5 with disjoint footprints: only mutex_group can
            # separate them, so a broken mutex would let the solver take both.
            GenericTilePlanOption(item='short-extreme', length=4,
                                  tileSet={map.At(0, 0), map.At(1, 0)},
                                  econValue=16.0, army_source_key=1, army_spent=4.0),
            GenericTilePlanOption(item='long-sibling', length=9,
                                  tileSet={map.At(3, 0), map.At(4, 0)},
                                  econValue=20.7, army_source_key=2, army_spent=9.0),
            # Unrelated low-density option is not shortlisted and stays for exact.
            GenericTilePlanOption(item='neutral-picker', length=3,
                                  tileSet={map.At(6, 0), map.At(2, 1)},
                                  econValue=4.5, army_source_key=3, army_spent=3.0),
        ]

        fixed, remainder, turns_left = expander._preselect_knapsack_options(
            options, [5, 5, 9], turn_budget=21, freed_turn_price=0.0,
            pricing_baselines=[], view_info=view_info)

        # The 20.7-econ sibling beats the 16.0 short variant; the mutex group
        # allows exactly one of them into the fixed set.
        self.assertEqual([1], fixed)
        self.assertEqual([2], remainder)
        self.assertEqual(12, turns_left)  # 21 - 9
        self.assertIn('FE extreme: 1 plans, 9t', view_info.lines)

    def test_preselect__turn_budget_20_is_strict_lower_bound(self):
        """turn_budget == EXTREME_KNAPSACK_MIN_TURNS bypasses preselection entirely."""
        expander, map = self._build_expander()
        options = [
            GenericTilePlanOption(item='extreme', length=4,
                                  tileSet={map.At(0, 0)}, econValue=16.0),
        ]

        fixed, remainder, turns_left = expander._preselect_knapsack_options(
            options, [0], turn_budget=20, freed_turn_price=0.0, pricing_baselines=[])

        self.assertEqual([], fixed)
        self.assertEqual([0], remainder)
        self.assertEqual(20, turns_left)

    def test_preselect__density_exactly_3_does_not_activate_extremes(self):
        """SUPER_EXTREME_VALUE_PER_TURN is strict: a 3.0 v/t top option is not extreme."""
        expander, map = self._build_expander()
        options = [
            GenericTilePlanOption(item='three', length=4,
                                  tileSet={map.At(0, 0)}, econValue=12.0),
            GenericTilePlanOption(item='two', length=4,
                                  tileSet={map.At(1, 0)}, econValue=8.0),
        ]

        fixed, remainder, turns_left = expander._preselect_knapsack_options(
            options, [0, 1], turn_budget=21, freed_turn_price=0.0, pricing_baselines=[])

        self.assertEqual([], fixed)
        self.assertEqual([0, 1], remainder)
        self.assertEqual(21, turns_left)

    @patch.object(FlowExpansion, 'GREEDY_OPTION_COUNT_THRESHOLD', 4)
    def test_preselect__greedy_fill_commits_compatible_until_cutoff(self):
        """Budget 30 with >4 candidates and no extremes: density-ranked greedy
        commits compatible plans until <=25 turns remain, then the exact solver
        sees only still-compatible candidates."""
        expander, map = self._build_expander()
        view_info = _RecordingViewInfo()
        options, groups = self._build_greedy_options(map)

        fixed, remainder, turns_left = expander._preselect_knapsack_options(
            options, groups, turn_budget=30, freed_turn_price=0.0,
            pricing_baselines=[], view_info=view_info)

        # Greedy picks top-fill (4t) then soft-overlap (2t): 30 -> 26 -> 24 <= 25 stop.
        self.assertEqual([0, 2], fixed)
        self.assertEqual(24, turns_left)
        # hard-conflict (enemy city), too-long (28 > 24), same-pool (shared army
        # pool + overlapping tiles) are all gone; mid/low remain for exact.
        self.assertEqual([4, 5], remainder)
        self.assertIn('FE greedy: 2 plans, 6t', view_info.lines)

    @patch.object(FlowExpansion, 'GREEDY_OPTION_COUNT_THRESHOLD', 10)
    def test_preselect__under_option_count_threshold_returns_unfiltered(self):
        """Fewer candidates than GREEDY_OPTION_COUNT_THRESHOLD and no super-extreme
        option keeps the original feed and order."""
        expander, map = self._build_expander()
        options, groups = self._build_greedy_options(map)

        fixed, remainder, turns_left = expander._preselect_knapsack_options(
            options, groups, turn_budget=30, freed_turn_price=0.0, pricing_baselines=[])

        self.assertEqual([], fixed)
        self.assertEqual([0, 1, 2, 3, 4, 5, 6], remainder)
        self.assertEqual(30, turns_left)

    def test_render_flow_plan_draws_moves_around_wait_slot(self) -> None:
        expander, map = self._build_expander()
        first = Move(map.At(0, 0), map.At(1, 0))
        second = Move(map.At(1, 0), map.At(2, 0))
        plan = First25ExpansionPlanOption([first, None, second], 1, 5, 30, 0.0)
        view_info = ViewInfo(1, map)
        ArmyFlowExpander.add_flow_expansion_option_to_view_info(
            map, plan, expander.friendlyGeneral.player, expander.enemyGeneral.player, view_info)
        self.assertEqual([[first.source, first.dest], [second.source, second.dest]],
                         [entry.path.tileList for entry in view_info.paths])
        self.assertEqual([first, None, second], plan.get_move_list())
