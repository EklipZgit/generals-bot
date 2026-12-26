import typing
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from Algorithms import TileIslandBuilder
from Army import Army
from ArmyTracker import ArmyTracker
from BoardAnalyzer import BoardAnalyzer
from Behavior.ArmyInterceptionModels import MIN_BLOCK_RESERVE_ARMY, ThreatBlockInfo
from Behavior.OffenseAnalyzer import OffensiveThreatOptionInfo
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.ExpansionPlanPersistence import (
    PersistedExpansionPlanOption,
    advance_and_prune_cached_flow_options,
    deserialize_persisted_options,
    serialize_persisted_options)
from EarlyExpandUtils import (
    CityExpansionPlan,
    deserialize_city_expansion_plan,
    serialize_city_expansion_plan)
from Models import Move
from Path import Path, MoveListPath
from PerformanceTimer import PerformanceTimer
from Sim.GameSimulator import GameSimulatorHost
from BotModules.BotRendering import BotRendering
from Tests.TestBase import TestBase
from base.client.map import MapBase, Tile

import BotModules.BotExpansionOps as BotExpansionOpsModule


class _PerfEvent:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class _PerfTimer:
    def begin_move_event(self, name: str):
        return _PerfEvent()


class _PlanTile:
    def __init__(
            self,
            visible: bool = True,
            player: int = 0,
            discovered: bool = True,
            isCity: bool = False,
            isGeneral: bool = False,
            army: int = 1,
            isNeutral: bool = False,
            isTempFogPrediction: bool = False):
        self.coords = (0, 0)
        self.visible = visible
        self.player = player
        self.discovered = discovered
        self.isCity = isCity
        self.isGeneral = isGeneral
        self.army = army
        self.isNeutral = isNeutral
        self.isTempFogPrediction = isTempFogPrediction
        self.adjacents = []


class _PlanOption:
    def __init__(self, name: str, value: float, length: int = 1, tile_list: list | None = None, required_delay: int = 0):
        self.name = name
        self._econValue = value
        self._length = length
        self._tileList = tile_list if tile_list is not None else []
        self._requiredDelay = required_delay
        self.path = self
        if len(self._tileList) > 0:
            self.start = SimpleNamespace(tile=self._tileList[0])
            self.tail = SimpleNamespace(tile=self._tileList[-1])
        else:
            self.start = SimpleNamespace(tile=None)
            self.tail = SimpleNamespace(tile=None)

    @property
    def length(self) -> int:
        return self._length

    @property
    def requiredDelay(self) -> int:
        return self._requiredDelay

    @property
    def turns(self) -> int:
        # build_expansion_plan filters intercept options on option.turns +
        # requiredDelay vs remainingCycleTurns; the fake's path length is its
        # turn cost.
        return self._length

    @property
    def econValue(self) -> float:
        return self._econValue

    @property
    def tileSet(self) -> set:
        return set(self._tileList)

    @property
    def tileList(self) -> list:
        return self._tileList

    @property
    def tiles(self):
        return iter(())

    def __iter__(self):
        return iter(())

    def get_first_move(self):
        return None

    def pop_first_move(self):
        return None

    def clone(self):
        return _PlanOption(self.name, self._econValue, self._length, self._tileList, self._requiredDelay)

    def get_move_list(self):
        return []

    def str_no_vals(self) -> str:
        return str(self)

    def __str__(self) -> str:
        return self.name


class _InterceptPlan(_PlanOption):
    pass


class _CachedMovePlan:
    """Minimal mutable TilePlanInterface test double for cache advancement tests."""
    __slots__ = ('moves', '_length', '_econ_value')

    def __init__(self, moves: list[Move], econ_value: float = 4.0):
        self.moves: list[Move] = list(moves)
        self._length: int = len(self.moves)
        self._econ_value: float = econ_value

    @property
    def length(self) -> int:
        return self._length

    @property
    def econValue(self) -> float:
        return self._econ_value

    @property
    def tileSet(self) -> set[Tile]:
        tiles: set[Tile] = set()
        for move in self.moves:
            tiles.add(move.source)
            tiles.add(move.dest)
        return tiles

    def get_first_move(self) -> Move | None:
        return self.moves[0] if len(self.moves) > 0 else None

    def pop_first_move(self) -> Move | None:
        if len(self.moves) == 0:
            return None
        self._length -= 1
        return self.moves.pop(0)


class _FakeFlowExpander:
    instances = []

    def __init__(self, map, perf_timer):
        self.received_additional_options = None
        self.received_constrained_flow_paths = None
        self.received_negative_tiles = None
        self.received_offensive_micro_sources = None
        self.log_debug = False
        # build_expansion_plan reads plan_solver to decide between the fog-intercept
        # and legacy launch option generators; Mkcp keeps these SimpleNamespace bots
        # on the get_launch_plan_options path they already stub (curPath/target paths).
        self.plan_solver = BotExpansionOpsModule.PlanSolver.MkcpPlusGreedyConflictResolution
        _FakeFlowExpander.instances.append(self)

    def get_expansion_options(self, **kwargs):
        self.received_additional_options = kwargs["additional_options"]
        self.received_constrained_flow_paths = kwargs["constrainedFlowPaths"]
        self.received_negative_tiles = kwargs["negativeTiles"]
        self.received_offensive_micro_sources = kwargs.get("offensive_micro_sources")
        return SimpleNamespace(
            flow_plans=[BotExpansionOpsUnitTests.flow_plan],
            expansion_options=[BotExpansionOpsUnitTests.flow_plan])


class BotExpansionOpsUnitTests(unittest.TestCase):
    flow_plan = _PlanOption("flow_plan", 8.8)

    def test_out_of_play_scan_preserves_active_far_gather_budget(self) -> None:
        """Repeated out-of-play scans expire FFG only when its budget runs out."""
        bot = SimpleNamespace(
            force_far_gathers=True,
            force_far_gathers_turns=89,
            force_far_gathers_sleep_turns=0,
            _map=SimpleNamespace(is_2v2=False, turn=801),
            targetPlayer=-1,
        )

        BotExpansionOpsModule.BotExpansionOps.check_army_out_of_play_ratio(bot)
        self.assertTrue(bot.force_far_gathers)
        self.assertEqual(89, bot.force_far_gathers_turns)
        self.assertEqual(0, bot.force_far_gathers_sleep_turns)

        bot.force_far_gathers_turns = 0
        BotExpansionOpsModule.BotExpansionOps.check_army_out_of_play_ratio(bot)
        self.assertFalse(bot.force_far_gathers)
        self.assertEqual(0, bot.force_far_gathers_turns)
        self.assertEqual(50, bot.force_far_gathers_sleep_turns)

    def test_selector_prefers_highest_value_per_turn_over_uncertainty(self):
        uncertain_low_vt = _PlanOption(
            "uncertain_low_vt",
            1.0,
            length=1,
            tile_list=[
                _PlanTile(),
                _PlanTile(visible=False, player=-1, discovered=False, isNeutral=True)])
        higher_vt = _PlanOption(
            "higher_vt",
            3.0,
            length=2,
            tile_list=[
                _PlanTile(),
                _PlanTile()])

        selected = BotExpansionOpsModule.ExpandUtils.find_optimal_expansion_path_to_move_first(
            None,
            [uncertain_low_vt, higher_vt],
            set(),
            set(),
            lambda p, originalNegativeTiles: p.econValue,
            remainingTurns=5,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=None)

        self.assertIs(higher_vt, selected)

    def test_uncertainty_treats_observed_fog_enemy_like_visible_enemy(self):
        source = _PlanTile()
        visible_enemy = _PlanTile(visible=True, player=1, discovered=True)
        observed_fog_enemy = _PlanTile(visible=False, player=1, discovered=True)
        undiscovered_prediction = _PlanTile(
            visible=False,
            player=1,
            discovered=False,
            isTempFogPrediction=True)
        discovered_prediction = _PlanTile(
            visible=False,
            player=1,
            discovered=True,
            isTempFogPrediction=True)

        def rate(tile: _PlanTile) -> float:
            return BotExpansionOpsModule.ExpandUtils._get_uncertainty_capture_rating(
                [0],
                _PlanOption("rating_probe", 1.0, length=1, tile_list=[source, tile]))

        visible_rating = rate(visible_enemy)
        observed_fog_rating = rate(observed_fog_enemy)
        undiscovered_prediction_rating = rate(undiscovered_prediction)
        discovered_prediction_rating = rate(discovered_prediction)

        self.assertEqual(visible_rating, observed_fog_rating)
        self.assertGreater(observed_fog_rating, undiscovered_prediction_rating)
        self.assertEqual(undiscovered_prediction_rating, discovered_prediction_rating)

    def test_selector_prioritizes_observed_enemy_over_temp_fog_prediction(self):
        source = _PlanTile()
        observed_plan = _PlanOption(
            "observed_enemy",
            2.0,
            length=2,
            tile_list=[
                source,
                _PlanTile(visible=False, player=1, discovered=True)])
        predicted_plan = _PlanOption(
            "predicted_enemy",
            2.0,
            length=2,
            tile_list=[
                source,
                _PlanTile(visible=False, player=1, discovered=False, isTempFogPrediction=True)])

        selected = BotExpansionOpsModule.ExpandUtils.find_optimal_expansion_path_to_move_first(
            None,
            [observed_plan, predicted_plan],
            set(),
            set(),
            lambda p, originalNegativeTiles: p.econValue,
            remainingTurns=5,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=None)

        self.assertIs(observed_plan, selected)

    def test_iterative_flow_only_passes_flow_outputs_to_expandutils_selector(self):
        _FakeFlowExpander.instances.clear()
        raw_intercept = _InterceptPlan("raw_intercept", -0.4, tile_list=[_PlanTile(), _PlanTile()])
        captured_additional_options = []

        def get_round_plan_with_expansion(map, **kwargs):
            captured_additional_options.extend(kwargs["additionalOptionValues"])
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0,
                0,
                self.flow_plan,
                [self.flow_plan],
                map.turn)

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=SimpleNamespace(turn=195, is_tile_enemy=lambda tile: False, team_ids_by_player_index=[0, 1], remainingCycleTurns=5),
            timings=SimpleNamespace(cycleTurns=5, launchTiming=30, get_turn_in_cycle=lambda turn: 0),
            city_expand_plan=None,
            perf_timer=_PerfTimer(),
            teammate_general=None,
            intercept_plans={object(): SimpleNamespace(intercept_options={4: raw_intercept})},
            offense_evasion_options=[],
            offense_micro_results={},
            largePlayerTiles=[],
            enemy_attack_path=None,
            enemy_expansion_plan=None,
            cityAnalyzer=SimpleNamespace(owned_contested_cities=set()),
            city_capture_plan_option=None,
            contest_city_plan_option=None,
            quick_kill_city_plan_option=None,
            expansion_use_iterative_flow=True,
            # get_launch_plan_options reads curPath before its early returns and
            # build_expansion_plan stamps plan.launch_start_turn from timings.
            curPath=None,
            lastTargetAttackTurn=0,
            flow_expander=None,
            expansion_use_legacy=False,
            targetPlayerExpectedGeneralLocation=None,
            expansion_allow_leaf_moves=False,
            captureLeafMoves=[],
            leafMoves=[],
            tileIslandBuilder=SimpleNamespace(all_tile_islands=[], tile_islands_by_player={0: []}, tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=1,
            target_player_gather_path=None,
            shortest_path_to_target_player=None,
            opponent_tracker=SimpleNamespace(did_player_already_attack_this_round=lambda player: False),
            board_analysis=None,
            expansion_use_leaf_moves_first=False,
            viewInfo=SimpleNamespace(add_stats_line=lambda value: None, add_info_line=lambda value: None),
            expansion_single_iteration_time_cap=0.03,
            expansion_force_no_global_visited=True,
            expansion_force_global_visited_stage_1=False,
            expansion_allow_gather_plan_extension=False,
            expansion_always_include_non_terminating_leafmoves_in_iteration=False,
            expansion_length_weight_offset=-0.3,
            expansion_use_cutoff=True,
            blocking_tile_info={},
            expansion_small_tile_time_ratio=1.0,
            last_flow_expander=None,
            last_flow_opt_collection=None,
            contested_city_recapture_plan_options=[],
            persisted_expansion_options=[],
            win_condition_analyzer=SimpleNamespace(recapture_lines=[]),
            info=lambda value: None)

        with patch.object(BotExpansionOpsModule, "InterceptionOptionInfo", _InterceptPlan), \
                patch.object(BotExpansionOpsModule, "ArmyFlowExpanderV2", _FakeFlowExpander), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "get_expansion_weight_matrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule, "get_tile_army_mapmatrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule.BotTimings, "get_remaining_move_time", return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, "get_round_plan_with_expansion", side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "build_first25_expansion_knapsack_options", return_value=None), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "_should_use_iterative_negative_expand", return_value=False):
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        # build_expansion_plan clones each intercept option before offering it
        # (BotExpansionOps.py option.clone()), so assert on the preserved name
        # rather than object identity.
        self.assertEqual(
            ['raw_intercept'],
            [option.name for option in _FakeFlowExpander.instances[0].received_additional_options])
        self.assertEqual([self.flow_plan], captured_additional_options)
        self.assertIs(self.flow_plan, plan.selected_option)

    def test_iterative_flow_passes_defensive_corridor_as_constrained_flow_paths(self) -> None:
        """build_expansion_plan must hand the corridor to the flow expander as constrainedFlowPaths
        without any corridor-specific round-plan selection preference."""
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_attack_early_without_gather_repetition
        # and UnitTests/test_BotExpansionOps.py::BotExpansionOpsDefensiveFlowPathTests: while a
        # likely-kill-push corridor is active, build_expansion_plan must hand the directional
        # defensive path to ArmyFlowExpanderV2 as constrainedFlowPaths so flow cannot pull back
        # off the threatened home corridor. This asserts the wiring end-to-end through the real
        # build_expansion_plan call, not just that the helper exists.
        _FakeFlowExpander.instances.clear()
        capturedRoundPlanKwargs: list[dict] = []

        def get_round_plan_with_expansion(map: MapBase, **kwargs) -> BotExpansionOpsModule.ExpandUtils.RoundPlan:
            capturedRoundPlanKwargs.append(kwargs)
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0,
                0,
                self.flow_plan,
                [self.flow_plan],
                map.turn)

        farEnemyTile = _PlanTile(player=1, army=6)
        hostileEndpointTile = _PlanTile(player=1, army=4)
        friendlyCorridorTile = _PlanTile(player=0, army=3)
        friendlyGeneralTile = _PlanTile(player=0, army=5)
        farEnemyTile.coords = (1, 1)
        farEnemyTile.x = 1
        farEnemyTile.y = 1
        hostileEndpointTile.coords = (2, 1)
        hostileEndpointTile.x = 2
        hostileEndpointTile.y = 1
        friendlyCorridorTile.coords = (2, 0)
        friendlyCorridorTile.x = 2
        friendlyCorridorTile.y = 0
        friendlyGeneralTile.coords = (3, 0)
        friendlyGeneralTile.x = 3
        friendlyGeneralTile.y = 0
        # enemy_attack_path runs enemy general -> our general; reversed it yields our
        # general -> corridor -> first hostile tile, which is the defensive flow direction.
        enemyAttackPath = Path()
        enemyAttackPath.add_next(farEnemyTile)
        enemyAttackPath.add_next(hostileEndpointTile)
        enemyAttackPath.add_next(friendlyCorridorTile)
        enemyAttackPath.add_next(friendlyGeneralTile)

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=SimpleNamespace(
                turn=195,
                is_tile_enemy=lambda tile: False,
                is_tile_friendly=lambda tile: tile.player == 0,
                team_ids_by_player_index=[0, 1],
                remainingCycleTurns=50),
            timings=SimpleNamespace(cycleTurns=50, launchTiming=30, get_turn_in_cycle=lambda turn: 0),
            city_expand_plan=None,
            perf_timer=_PerfTimer(),
            teammate_general=None,
            intercept_plans={},
            offense_evasion_options=[],
            offense_micro_results={},
            largePlayerTiles=[],
            cityAnalyzer=SimpleNamespace(owned_contested_cities=set()),
            city_capture_plan_option=None,
            contest_city_plan_option=None,
            quick_kill_city_plan_option=None,
            blocking_tile_info={},
            expansion_use_iterative_flow=True,
            # get_launch_plan_options reads curPath before its early returns and
            # build_expansion_plan stamps plan.launch_start_turn from timings.
            curPath=None,
            lastTargetAttackTurn=0,
            flow_expander=None,
            expansion_use_legacy=False,
            targetPlayerExpectedGeneralLocation=None,
            expansion_allow_leaf_moves=False,
            captureLeafMoves=[],
            leafMoves=[],
            enemy_attack_path=enemyAttackPath,
            likely_kill_push=True,
            is_all_in_losing=False,
            is_all_in_army_advantage=False,
            all_in_city_behind=False,
            _is_ffa_situation=False,
            tileIslandBuilder=SimpleNamespace(
                all_tile_islands=[],
                tile_islands_by_player={0: []},
                tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=1,
            target_player_gather_path=None,
            shortest_path_to_target_player=SimpleNamespace(length=5),
            opponent_tracker=SimpleNamespace(did_player_already_attack_this_round=lambda player: False),
            board_analysis=SimpleNamespace(
                intergeneral_analysis=SimpleNamespace(aMap=SimpleNamespace(raw=[0] * 64))),
            enemy_expansion_plan=None,
            expansion_use_leaf_moves_first=False,
            viewInfo=SimpleNamespace(
                add_stats_line=lambda value: None,
                add_info_line=lambda value: None,
                add_targeted_tile=lambda *args, **kwargs: None),
            expansion_single_iteration_time_cap=0.03,
            expansion_force_no_global_visited=True,
            expansion_force_global_visited_stage_1=False,
            expansion_allow_gather_plan_extension=False,
            expansion_always_include_non_terminating_leafmoves_in_iteration=False,
            expansion_length_weight_offset=-0.3,
            expansion_use_cutoff=True,
            expansion_small_tile_time_ratio=1.0,
            last_flow_expander=None,
            last_flow_opt_collection=None,
            contested_city_recapture_plan_options=[],
            persisted_expansion_options=[],
            win_condition_analyzer=SimpleNamespace(recapture_lines=[]),
            info=lambda value: None)

        with patch.object(BotExpansionOpsModule, "ArmyFlowExpanderV2", _FakeFlowExpander), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "get_expansion_weight_matrix", return_value=SimpleNamespace(raw=[0.0] * 64)), \
                patch.object(BotExpansionOpsModule, "get_tile_army_mapmatrix", return_value=SimpleNamespace(raw=[0] * 64)), \
                patch.object(BotExpansionOpsModule.BotTimings, "get_remaining_move_time", return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, "get_round_plan_with_expansion", side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "build_first25_expansion_knapsack_options", return_value=None), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "_should_use_iterative_negative_expand", return_value=False):
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        self.assertIs(self.flow_plan, plan.selected_option)
        self.assertEqual(1, len(_FakeFlowExpander.instances))
        constrained = _FakeFlowExpander.instances[0].received_constrained_flow_paths
        self.assertIsNotNone(constrained)
        self.assertEqual(1, len(constrained))
        corridorPath = constrained[0]
        self.assertIsInstance(corridorPath, Path)
        # reversed enemy path: our general (3,0) -> (2,0) -> first hostile (2,1); (1,1)-side
        # enemy tiles beyond the first hostile endpoint must be excluded.
        self.assertEqual(
            [(3, 0), (2, 0), (2, 1)],
            [(t.coords[0], t.coords[1]) for t in corridorPath.tileList])
        self.assertEqual(1, len(capturedRoundPlanKwargs))
        self.assertNotIn('preferredCaptureTarget', capturedRoundPlanKwargs[0])

    def test_expandutils_skips_flow_option_with_no_first_move(self):
        no_move_flow_plan = _PlanOption(
            "no_move_flow_plan",
            8.8,
            length=1,
            tile_list=[_PlanTile(), _PlanTile()])

        plan = BotExpansionOpsModule.ExpandUtils.get_round_plan_with_expansion(
            map=SimpleNamespace(
                turn=195,
                players=[],
                team_ids_by_player_index=[0, 1],
                is_player_on_team_with=lambda tile_player, searching_player: tile_player == searching_player),
            searchingPlayer=0,
            targetPlayer=1,
            turns=5,
            boardAnalysis=SimpleNamespace(
                intergeneral_analysis=SimpleNamespace(aMap=None, bMap=None),
                inter_general_distance=10,
                within_extended_play_area_threshold=0,
                within_core_play_area_threshold=0),
            territoryMap=None,
            tileIslands=None,
            negativeTiles=set(),
            leafMoves=[],
            viewInfo=None,
            includeExpansionSearch=False,
            additionalOptionValues=[no_move_flow_plan],
            perfTimer=_PerfTimer(),
            skipKnapsacking=False)

        self.assertIsNone(plan.selected_option)
        self.assertEqual([], plan.all_paths)

    def test_build_expansion_plan_should_not_check_target_attack_state_without_valid_target_player(self):
        _FakeFlowExpander.instances.clear()

        def get_round_plan_with_expansion(map, **kwargs):
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0,
                0,
                self.flow_plan,
                [self.flow_plan],
                map.turn)

        opponent_tracker = SimpleNamespace(
            did_player_already_attack_this_round=lambda player: (_ for _ in ()).throw(AssertionError("should not be called for invalid target player")))

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=SimpleNamespace(turn=195, is_tile_enemy=lambda tile: False, team_ids_by_player_index=[0, 1, 2], remainingCycleTurns=5),
            timings=SimpleNamespace(cycleTurns=5, launchTiming=30, get_turn_in_cycle=lambda turn: 0),
            city_expand_plan=None,
            perf_timer=_PerfTimer(),
            teammate_general=None,
            intercept_plans={},
            offense_evasion_options=[],
            offense_micro_results={},
            largePlayerTiles=[],
            cityAnalyzer=SimpleNamespace(owned_contested_cities=set()),
            city_capture_plan_option=None,
            contest_city_plan_option=None,
            quick_kill_city_plan_option=None,
            expansion_use_iterative_flow=True,
            # get_launch_plan_options reads curPath before its early returns and
            # build_expansion_plan stamps plan.launch_start_turn from timings.
            curPath=None,
            lastTargetAttackTurn=0,
            flow_expander=None,
            expansion_use_legacy=False,
            targetPlayerExpectedGeneralLocation=None,
            expansion_allow_leaf_moves=False,
            captureLeafMoves=[],
            leafMoves=[],
            tileIslandBuilder=SimpleNamespace(all_tile_islands=[], tile_islands_by_player={0: []}, tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=-1,
            target_player_gather_path=SimpleNamespace(),
            shortest_path_to_target_player=SimpleNamespace(tileList=[]),
            opponent_tracker=opponent_tracker,
            enemy_expansion_plan=None,
            enemy_attack_path=None,
            board_analysis=None,
            expansion_use_leaf_moves_first=False,
            viewInfo=SimpleNamespace(
                add_stats_line=lambda value: None,
                add_info_line=lambda value: None,
                add_targeted_tile=lambda tile, style: None,
                bottomLeftGridText=SimpleNamespace(raw=[]),
                bottomMidLeftGridText=SimpleNamespace(raw=[])),
            expansion_single_iteration_time_cap=0.03,
            expansion_force_no_global_visited=True,
            expansion_force_global_visited_stage_1=False,
            expansion_allow_gather_plan_extension=False,
            expansion_always_include_non_terminating_leafmoves_in_iteration=False,
            expansion_length_weight_offset=-0.3,
            expansion_use_cutoff=True,
            blocking_tile_info={},
            expansion_small_tile_time_ratio=1.0,
            last_flow_expander=None,
            last_flow_opt_collection=None,
            contested_city_recapture_plan_options=[],
            persisted_expansion_options=[],
            win_condition_analyzer=SimpleNamespace(recapture_lines=[]),
            info=lambda value: None)

        with patch.object(BotExpansionOpsModule, "ArmyFlowExpanderV2", _FakeFlowExpander), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "get_expansion_weight_matrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule, "get_tile_army_mapmatrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule.BotTimings, "get_remaining_move_time", return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, "get_round_plan_with_expansion", side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "build_first25_expansion_knapsack_options", return_value=None), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "_should_use_iterative_negative_expand", return_value=False):
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        self.assertIs(self.flow_plan, plan.selected_option)

    def test_build_expansion_plan_does_not_leave_delayed_intercept_as_selected_option(self):
        _FakeFlowExpander.instances.clear()
        source_tile = _PlanTile(player=0, army=39)
        dest_tile = _PlanTile(player=0, army=1)
        delayed_intercept = _InterceptPlan(
            "delayed_intercept",
            20.21,
            length=5,
            tile_list=[source_tile, dest_tile],
            required_delay=1)

        def get_round_plan_with_expansion(map, **kwargs):
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0,
                0,
                delayed_intercept,
                [delayed_intercept],
                map.turn)

        intercept_plan = SimpleNamespace(
            intercept_options={5: delayed_intercept},
            get_intercept_option_by_path=lambda path: delayed_intercept if path is delayed_intercept else None,
            threats=[])

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=SimpleNamespace(turn=238, is_tile_enemy=lambda tile: False, team_ids_by_player_index=[0, 1], remainingCycleTurns=12),
            timings=SimpleNamespace(cycleTurns=50, get_turn_in_cycle=lambda turn: 38),
            cityAnalyzer=SimpleNamespace(owned_contested_cities=set()),
            city_expand_plan=None,
            perf_timer=_PerfTimer(),
            teammate_general=None,
            intercept_plans={object(): intercept_plan},
            enemy_expansion_plan=None,
            city_capture_plan_option=None,
            contest_city_plan_option=None,
            quick_kill_city_plan_option=None,
            expansion_use_iterative_flow=False,
            expansion_use_legacy=False,
            targetPlayerExpectedGeneralLocation=None,
            expansion_allow_leaf_moves=False,
            captureLeafMoves=[],
            leafMoves=[],
            tileIslandBuilder=SimpleNamespace(all_tile_islands=[], tile_islands_by_player={0: []}, tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=1,
            target_player_gather_path=None,
            shortest_path_to_target_player=None,
            opponent_tracker=SimpleNamespace(did_player_already_attack_this_round=lambda player: False),
            board_analysis=None,
            expansion_use_leaf_moves_first=False,
            viewInfo=SimpleNamespace(add_stats_line=lambda value: None, add_info_line=lambda value: None),
            expansion_single_iteration_time_cap=0.03,
            expansion_force_no_global_visited=True,
            expansion_force_global_visited_stage_1=False,
            expansion_allow_gather_plan_extension=False,
            expansion_always_include_non_terminating_leafmoves_in_iteration=False,
            expansion_length_weight_offset=-0.3,
            expansion_use_cutoff=True,
            blocking_tile_info={},
            expansion_small_tile_time_ratio=1.0,
            last_flow_expander=None,
            last_flow_opt_collection=None,
            contested_city_recapture_plan_options=[],
            persisted_expansion_options=[],
            win_condition_analyzer=SimpleNamespace(recapture_lines=[]),
            info=lambda value: None)

        with patch.object(BotExpansionOpsModule, "InterceptionOptionInfo", _InterceptPlan), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "get_expansion_weight_matrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule, "get_tile_army_mapmatrix", return_value=SimpleNamespace(raw=[])), \
                patch.object(BotExpansionOpsModule.BotTimings, "get_remaining_move_time", return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, "get_round_plan_with_expansion", side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, "_should_use_iterative_negative_expand", return_value=False):
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        self.assertIsNone(plan.selected_option)
        self.assertFalse(plan.includes_intercept)
        self.assertEqual([delayed_intercept], plan.intercept_waiting)


class OffensiveMicroDiscoveryTests(TestBase):
    """Real-board smoke for BotExpansionOps._discover_offensive_micro.

    A large friendly stack in enemy territory next to a recently-seen enemy stack
    that could contest it produces cached OffenseEvasionResult entries even without
    a quick-kill race; build_expansion_plan then offers the non-kill options to the
    solver while reserving the source tiles from ordinary flow expansion.
    """

    # 9x5 board (5-char cells): our general (0,0), enemy general (8,0), a35 OM
    # source (5,2), enemy stacks at (6,3) near / (5,3) adjacent / (8,4) unused,
    # and a20 at (0,4) which is neither large nor recently moved.
    _OM_CELLS = {
        (0, 0): 'aG1', (8, 0): 'bG1',
        (5, 2): 'a35',
        (6, 3): 'b12', (5, 3): 'b12',
        (0, 4): 'a20', (8, 4): 'b20',
    }

    # Home-side OM-filter fixtures: our general (0,0), enemy general (8,4), our a20
    # stack at (2,1) and an enemy b12 blocker at (3,1). (2,1) is closer to our
    # general (3) than to theirs (9), and the blocker (4 from our gen) sits closer
    # to us than the stack sits to them (9) - the home-side geometry the filter owns.
    _HOME_SIDE_CELLS = {
        (0, 0): 'aG1', (8, 4): 'bG1',
        (2, 1): 'a20', (3, 1): 'b12',
    }
    # Same geometry, but every pathable neighbor of (2,1) is enemy-owned, so the
    # stack counts as surrounded by enemy land and stays eligible for OM analysis.
    _HOME_SIDE_SURROUNDED_CELLS = {
        (0, 0): 'aG1', (8, 4): 'bG1',
        (1, 1): 'b1', (2, 0): 'b1', (2, 2): 'b1', (3, 1): 'b12',
        (2, 1): 'a20',
    }

    def _load_cells_map(
            self,
            cells: typing.Dict[typing.Tuple[int, int], str],
            turn: int = 10,
    ) -> typing.Tuple[MapBase, Tile, Tile]:
        rows = [
            ''.join(cells.get((x, y), '').ljust(5) for x in range(9))
            for y in range(5)
        ]
        raw = (
            '|' + '    |' * 8 + '\n'
            + '\n'.join(rows) + '\n'
            + '|' + '    |' * 8 + '\n'
            + f'turn={turn}\nplayer_index=0\nbot_target_player=1\n'
        )
        return self.load_map_and_generals_from_string(raw, turn=turn, player_index=0, fill_out_tiles=False)

    def _load_om_map(self, turn: int = 10) -> typing.Tuple[MapBase, Tile, Tile]:
        return self._load_cells_map(self._OM_CELLS, turn=turn)

    def _om_bot(
            self,
            map: MapBase,
            blocker_values: dict[Tile, int],
            large_tiles: list[Tile],
            last_seen_turn: int = 0,
            fog_max: int = 0,
    ) -> tuple[SimpleNamespace, list[str]]:
        general = map.generals[map.player_index]
        board = BoardAnalyzer(map, general, None)
        timer = PerformanceTimer()
        timer.begin_move(map.turn)
        tracker = ArmyTracker(map, timer, None)
        for tile, value in blocker_values.items():
            army = Army(tile)
            army.value = value
            army.last_seen_turn = last_seen_turn
            tracker.armies[tile] = army
        info_lines: list[str] = []
        bot = SimpleNamespace(
            _map=map,
            armyTracker=tracker,
            board_analysis=board,
            opponent_tracker=SimpleNamespace(get_player_gather_queue=lambda player: SimpleNamespace(cur_max_tile_size=fog_max)),
            perf_timer=timer,
            territories=SimpleNamespace(get_tile_territory=lambda tile: 1, territoryMap=None),
            largePlayerTiles=large_tiles,
            offense_micro_results={},
            player=SimpleNamespace(index=map.player_index),
            targetPlayer=1,
            targetPlayerExpectedGeneralLocation=map.generals[1],
            viewInfo=SimpleNamespace(
                offense_analysis=None,
                add_info_line=info_lines.append,
                add_stats_line=lambda value: None))
        return bot, info_lines

    def test_discover_offensive_micro_generates_and_reuses_cached_result(self) -> None:
        map, _, _ = self._load_om_map()
        src = map.At(5, 2)
        too_small = map.At(0, 4)
        bot, _ = self._om_bot(map, {map.At(6, 3): 18}, [src])

        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
            result = bot.offense_micro_results.get(src)
            self.assertIsNotNone(result)
            self.assertGreater(len(result.options), 0)
            self.assertTrue(all(not option.is_kill_threat for option in result.options))
            # a20 is neither large nor the stack we just moved, so it is not analyzed.
            self.assertNotIn(too_small, bot.offense_micro_results)

            # Same-turn rebuild reuses the cached result object.
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
            self.assertIs(result, bot.offense_micro_results[src])

    def test_discover_offensive_micro_caches_zero_option_result(self) -> None:
        map, _, _ = self._load_om_map()
        src = map.At(5, 2)
        blocker = map.At(5, 3)
        # Every departure except the occupied tile is reserved: there is no escape.
        blocked = set(src.movable) - {blocker}
        bot, _ = self._om_bot(map, {blocker: 60}, [src])

        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, blocked)
            result = bot.offense_micro_results.get(src)
            self.assertIsNotNone(result)
            self.assertEqual(0, len(result.options))

            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, blocked)
            self.assertIs(result, bot.offense_micro_results[src])

    def test_discover_offensive_micro_rejects_weak_and_stale_blockers(self) -> None:
        # Weak: blocker value below the one-third / minimum-8 eligibility floor.
        map, _, _ = self._load_om_map()
        bot, _ = self._om_bot(map, {map.At(6, 3): 5}, [map.At(5, 2)])
        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
        self.assertNotIn(map.At(5, 2), bot.offense_micro_results)

        # Stale: invisible blocker last seen 6 turns ago (> OFFENSIVE_MICRO_FOG_AGE).
        map, _, _ = self._load_om_map()
        stale_tile = map.At(6, 3)
        stale_tile.visible = False
        bot, _ = self._om_bot(map, {stale_tile: 18}, [map.At(5, 2)], last_seen_turn=4)
        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
        self.assertNotIn(map.At(5, 2), bot.offense_micro_results)

        # Fresh fog: same invisibility but seen 5 turns ago still counts.
        map, _, _ = self._load_om_map()
        fresh_tile = map.At(6, 3)
        fresh_tile.visible = False
        bot, _ = self._om_bot(map, {fresh_tile: 18}, [map.At(5, 2)], last_seen_turn=5)
        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
        result = bot.offense_micro_results.get(map.At(5, 2))
        self.assertIsNotNone(result)
        self.assertGreater(len(result.options), 0)

    def test_discover_offensive_micro_keeps_moved_capture_capable_stack(self) -> None:
        """A recently moved capture-capable stack is a tactical source even below the large-tile list."""
        cases = [
            ('moved blocker above fog max analyzes', 7, 4, 4, True, False, True),
            ('fog-max-sized blocker does not analyze', 7, 4, 5, True, False, False),
            ('blocker below half source does not analyze', 7, 2, 0, True, False, False),
            ('not moved and not large does not analyze', 7, 4, 4, False, False, False),
            ('below-thirty large source analyzes at equal half', 20, 9, 9, False, True, True),
        ]
        for name, source_army, blocker_value, fog_max, moved, large, expect_analysis in cases:
            with self.subTest(case=name):
                map, _, _ = self._load_om_map()
                src = map.At(5, 2)
                src.army = source_army
                blocker_tile = map.At(6, 3)
                if moved:
                    map.players[map.player_index].last_move = (map.At(4, 2), src, True)
                bot, _ = self._om_bot(
                    map,
                    {blocker_tile: blocker_value},
                    [src] if large else [],
                    fog_max=fog_max,
                )
                with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
                    BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
                result = bot.offense_micro_results.get(src)
                if expect_analysis:
                    self.assertIsNotNone(result)
                    if hasattr(result.overlay, 'enemy_sources'):
                        self.assertIn(blocker_tile, result.overlay.enemy_sources)
                else:
                    self.assertIsNone(result)

    def _run_om_build_expansion_plan(
            self,
            blocker_value: int,
            preseed_kill_threat_screen: bool = False,
    ) -> SimpleNamespace:
        """Run build_expansion_plan on the OM fixture with a sized enemy blocker.

        Returns the plan plus the bot/expander/capture doubles so callers can
        assert on the OM FlowExpansion reservation, negative-tile leakage, and
        the opt OM offers. preseed_kill_threat_screen first caches the source via
        real discovery, then stamps safe_kill_paths = {} to mimic a low-chance
        QK screen result (screened, no safe kill) before planning runs.
        """
        _FakeFlowExpander.instances.clear()
        map, _, _ = self._load_om_map()
        src = map.At(5, 2)
        general = map.generals[map.player_index]
        board = BoardAnalyzer(map, general, None)
        timer = PerformanceTimer()
        timer.begin_move(map.turn)
        tracker = ArmyTracker(map, timer, None)
        blocker = Army(map.At(6, 3))
        blocker.value = blocker_value
        tracker.armies[map.At(6, 3)] = blocker
        info_lines: list[str] = []
        flow_plan = _PlanOption('om_flow', 8.8)
        captured_negative_tiles: list[set] = []

        def get_round_plan_with_expansion(mapArg: MapBase, **kwargs) -> BotExpansionOpsModule.ExpandUtils.RoundPlan:
            captured_negative_tiles.append(kwargs['negativeTiles'])
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0, 0, flow_plan, [flow_plan], mapArg.turn)

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None, get_tile_territory=lambda tile: 1),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=map,
            armyTracker=tracker,
            board_analysis=board,
            opponent_tracker=SimpleNamespace(
                did_player_already_attack_this_round=lambda player: False,
                get_player_gather_queue=lambda player: SimpleNamespace(cur_max_tile_size=0)),
            timings=SimpleNamespace(cycleTurns=50, launchTiming=30, get_turn_in_cycle=lambda turn: turn % 50),
            city_expand_plan=None,
            perf_timer=timer,
            teammate_general=None,
            intercept_plans={},
            offense_evasion_options=[],
            offense_micro_results={},
            largePlayerTiles=[src],
            enemy_attack_path=None,
            likely_kill_push=False,
            is_all_in_losing=False,
            is_all_in_army_advantage=False,
            all_in_city_behind=False,
            _is_ffa_situation=False,
            cityAnalyzer=SimpleNamespace(owned_contested_cities=set()),
            city_capture_plan_option=None,
            contest_city_plan_option=None,
            quick_kill_city_plan_option=None,
            blocking_tile_info={},
            expansion_use_iterative_flow=True,
            curPath=None,
            lastTargetAttackTurn=0,
            flow_expander=None,
            expansion_use_legacy=False,
            targetPlayerExpectedGeneralLocation=map.generals[1],
            expansion_allow_leaf_moves=False,
            captureLeafMoves=[],
            leafMoves=[],
            tileIslandBuilder=SimpleNamespace(all_tile_islands=[], tile_islands_by_player={0: []}, tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=1,
            target_player_gather_path=None,
            shortest_path_to_target_player=None,
            enemy_expansion_plan=None,
            expansion_use_leaf_moves_first=False,
            viewInfo=SimpleNamespace(
                add_stats_line=lambda value: None,
                add_info_line=info_lines.append,
                add_targeted_tile=lambda *args, **kwargs: None,
                add_targeted_tiles_with_legend=lambda *args, **kwargs: None),
            expansion_single_iteration_time_cap=0.03,
            expansion_force_no_global_visited=True,
            expansion_force_global_visited_stage_1=False,
            expansion_allow_gather_plan_extension=False,
            expansion_always_include_non_terminating_leafmoves_in_iteration=False,
            expansion_length_weight_offset=-0.3,
            expansion_use_cutoff=True,
            expansion_small_tile_time_ratio=1.0,
            last_flow_expander=None,
            last_flow_opt_collection=None,
            contested_city_recapture_plan_options=[],
            persisted_expansion_options=[],
            win_condition_analyzer=SimpleNamespace(recapture_lines=[]),
            info=lambda value: None)

        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None), \
                patch.object(BotExpansionOpsModule, 'ArmyFlowExpanderV2', _FakeFlowExpander), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, 'get_expansion_weight_matrix', return_value=SimpleNamespace(raw=[0.0] * 64)), \
                patch.object(BotExpansionOpsModule, 'get_tile_army_mapmatrix', return_value=SimpleNamespace(raw=[0] * 64)), \
                patch.object(BotExpansionOpsModule.BotTimings, 'get_remaining_move_time', return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, 'get_round_plan_with_expansion', side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, '_should_use_iterative_negative_expand', return_value=False):
            if preseed_kill_threat_screen:
                BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
                seeded = bot.offense_micro_results.get(src)
                self.assertIsNotNone(seeded)
                seeded.safe_kill_paths = {}
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        return SimpleNamespace(
            plan=plan,
            bot=bot,
            src=src,
            flow_plan=flow_plan,
            info_lines=info_lines,
            captured_negative_tiles=captured_negative_tiles)

    def test_build_expansion_plan_reserves_om_source_and_offers_options(self) -> None:
        # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_expandable_tiles:
        # an OM source is reserved out of FlowExpansion only for kill-threat screens or
        # stacks facing an equal-or-larger blocker; a strictly larger stack keeps FE
        # eligibility so its OM options compete with flow options in the knapsack.
        cases = [
            ('equal_or_larger_blocker reserves source', 35, False,
             'OM excl FE 5,2: blk 36>=35', True),
            ('smaller blocker keeps source in flow', 18, False,
             'OM keep FE 5,2: 35>19', False),
            ('kill-threat screen reserves source', 18, True,
             'OM excl FE 5,2: kill threat', True),
        ]
        for name, blocker_value, preseed_kill_threat, expected_line, expect_reserved in cases:
            with self.subTest(case=name):
                run = self._run_om_build_expansion_plan(blocker_value, preseed_kill_threat)
                src = run.src
                # Discovery cached the source with live non-kill options.
                result = run.bot.offense_micro_results.get(src)
                self.assertIsNotNone(result)
                self.assertGreater(len(result.options), 0)
                # The densest variant per source emits the opt OM viewer line.
                self.assertTrue(any(line.startswith('opt OM ') for line in run.info_lines), run.info_lines)
                self.assertIn(expected_line, run.info_lines)
                # Flow expansion received the source as a hard reservation only when excluded.
                expander = _FakeFlowExpander.instances[0]
                if expect_reserved:
                    self.assertEqual(frozenset({src}), expander.received_offensive_micro_sources)
                else:
                    self.assertNotIn(src, expander.received_offensive_micro_sources)
                self.assertNotIn(src, expander.received_negative_tiles)
                # The legacy round-plan negatives carry the OM source only when excluded.
                self.assertEqual(1, len(run.captured_negative_tiles))
                if expect_reserved:
                    self.assertIn(src, run.captured_negative_tiles[0])
                else:
                    self.assertNotIn(src, run.captured_negative_tiles[0])
                # OM options reached the solver pool as non-kill externals either way.
                om_in_pool = [
                    option for option in expander.received_additional_options
                    if isinstance(option, OffensiveThreatOptionInfo) and not option.is_kill_threat]
                self.assertTrue(om_in_pool)
                self.assertTrue(all(src in option.tileSet for option in om_in_pool))
                # Generic OM options never trigger the packed-evasion promotion.
                self.assertIs(run.flow_plan, run.plan.selected_option)

    def test_flow_expander_treats_om_source_as_hard_negative(self) -> None:
        map, _, _ = self._load_om_map()
        src = map.At(5, 2)
        expander = ArmyFlowExpanderV2(map, PerformanceTimer())
        expander.negative_tiles = {src}
        expander.offensive_micro_sources = frozenset({src})
        # A sub-threshold ThreatBlockInfo would normally free the tile for FE;
        # the OM reservation must override it.
        expander.threat_blocking_tiles = {
            src: ThreatBlockInfo(src, amount_needed_to_block=MIN_BLOCK_RESERVE_ARMY - 1)}
        self.assertTrue(expander._is_hard_negative_tile(src))
        expander.offensive_micro_sources = frozenset()
        # get_expansion_options clears _hard_negative_tile_memo when it assigns
        # offensive_micro_sources (FlowExpansion.py); mirror that here so the
        # second probe is not answered from the first probe's memoized verdict.
        expander._hard_negative_tile_memo.clear()
        self.assertFalse(expander._is_hard_negative_tile(src))
        expander.reset_for_turn(map, PerformanceTimer())
        self.assertEqual(frozenset(), expander.offensive_micro_sources)
        self.assertIsNone(expander.negative_tiles)

    def test_discover_offensive_micro_skips_home_side_uncontested_stack(self) -> None:
        """Home-side stack with a neutral/friendly neighbor is not an OM raid.

        (2,1) is closer to our general (0,0) than to theirs (8,4), the blocker at
        (3,1) sits closer to our general than the stack sits to theirs, and the
        stack is not surrounded by enemy land - so the blocker is filtered out and
        the source is never analyzed.
        """
        map, _, _ = self._load_cells_map(self._HOME_SIDE_CELLS)
        src = map.At(2, 1)
        bot, _ = self._om_bot(map, {map.At(3, 1): 18}, [src])

        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
        self.assertNotIn(src, bot.offense_micro_results)

    def test_discover_offensive_micro_analyzes_surrounded_home_side_stack(self) -> None:
        """Same home-side geometry, but enemy-surrounded, still analyzes.

        Every pathable neighbor of (2,1) is enemy-owned, so the stack counts as
        engaged enemy land rather than a home-side army and keeps its OM analysis.
        """
        map, _, _ = self._load_cells_map(self._HOME_SIDE_SURROUNDED_CELLS)
        src = map.At(2, 1)
        bot, _ = self._om_bot(map, {map.At(3, 1): 18}, [src])

        with patch.object(BotExpansionOpsModule.BotStateQueries, 'get_ffa_unattackable_players', return_value=None):
            BotExpansionOpsModule.BotExpansionOps._discover_offensive_micro(bot, set())
        self.assertIn(src, bot.offense_micro_results)


class BotExpansionOpsDefensiveFlowPathTests(TestBase):
    """Focused coverage for BotExpansionOps.get_defensive_flow_path.

    Regression context: Tests/test_BotBehavior.py::BotBehaviorTests
    .test_should_attack_early_without_gather_repetition (QaFHRLrxn t213 import)
    showed the bot gathering/repeating instead of holding the threatened home
    corridor when likely_kill_push flickered with own-army changes. The helper
    returns a stable forward defensive corridor path (used as constrainedFlowPaths
    by iterative flow expansion) that is independent of that flicker.
    """

    __slots__ = (
        'scenarioMap',
        'scenarioGeneral',
        'scenarioEnemyGeneral',
        'enemyAttackPath',
        '_alreadyAttacked',
        'scenarioBot',
        '_priorDoNotRandomize',
    )

    # 4x3 map: 'b' (player 1) is our side via player_index=1, 'a' (player 0) is the
    # enemy. Our general (3,0) is threatened from enemy general (0,2); the hand-built
    # enemy_attack_path below walks (0,2)->(0,1)->(1,1)->(2,1)->(2,0)->(3,0). Cell (3,1)
    # is a friendly side tile (b7) adjacent to the general island but off the corridor.
    _MAP_DATA = """
|    |    |    |
b3   M    b2   bG8
a4   a6   a3   b7
aG30 a1   a1   a1
|
player_index=1
"""

    def setUp(self) -> None:
        super().setUp()
        self._priorDoNotRandomize = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(self._restore_do_not_randomize)
        MapBase.DO_NOT_RANDOMIZE = True
        self.scenarioMap, self.scenarioGeneral, self.scenarioEnemyGeneral = (
            self.load_map_and_generals_from_string(self._MAP_DATA, 250, fill_out_tiles=True))
        self.enemyAttackPath = Path()
        for coord in [(0, 2), (0, 1), (1, 1), (2, 1), (2, 0), (3, 0)]:
            self.enemyAttackPath.add_next(self.scenarioMap.At(*coord))
        self._alreadyAttacked = False
        self.scenarioBot = SimpleNamespace(
            expansion_use_iterative_flow=True,
            # get_launch_plan_options reads curPath before its early returns and
            # build_expansion_plan stamps plan.launch_start_turn from timings.
            curPath=None,
            lastTargetAttackTurn=0,
            enemy_attack_path=self.enemyAttackPath,
            targetPlayer=0,
            shortest_path_to_target_player=SimpleNamespace(length=5),
            likely_kill_push=True,
            opponent_tracker=SimpleNamespace(
                did_player_already_attack_this_round=lambda player: self._alreadyAttacked),
            is_all_in_losing=False,
            is_all_in_army_advantage=False,
            all_in_city_behind=False,
            _is_ffa_situation=False,
            _map=self.scenarioMap,
            general=SimpleNamespace(army=30),
            player=SimpleNamespace(index=1))

    def _restore_do_not_randomize(self) -> None:
        """Restores MapBase.DO_NOT_RANDOMIZE to its pre-test value (addCleanup from setUp)."""
        MapBase.DO_NOT_RANDOMIZE = self._priorDoNotRandomize

    def _coords(self, path: Path) -> list[tuple[int, int]]:
        """Returns (x, y) coordinate tuples for each tile in the path, in path order."""
        return [(t.x, t.y) for t in path.tileList]

    def test_get_defensive_flow_path_returns_forward_friendly_prefix_with_hostile_endpoint(self) -> None:
        """Corridor path keeps the friendly prefix plus first hostile endpoint only."""
        result = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot)

        self.assertIsNotNone(result)
        # enemy path is enemy-general -> our-general; reversed it is our-general ->
        # corridor -> first hostile tile. Friendly prefix (3,0),(2,0) plus the first
        # nonfriendly endpoint (2,1); the remaining enemy suffix is excluded.
        self.assertEqual([(3, 0), (2, 0), (2, 1)], self._coords(result))
        self.assertEqual(2, result.length)

    def test_get_defensive_flow_path_does_not_mutate_enemy_attack_path(self) -> None:
        """Building the corridor must not reorder or edit the source enemy path."""
        before = self._coords(self.enemyAttackPath)

        BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot)

        self.assertEqual(before, self._coords(self.enemyAttackPath))
        self.assertEqual((0, 2), (self.enemyAttackPath.tileList[0].x, self.enemyAttackPath.tileList[0].y))

    def test_get_defensive_flow_path_stays_active_when_likely_kill_push_clears_with_sufficient_army(self) -> None:
        """Flicker regression: corridor stays active with LKP false on density evidence alone.

        The helper must not gate on our own army amount, so collecting enough defense
        army does not immediately release sideways flow (the QaFHRLrxn alternation bug).
        """
        self.scenarioBot.likely_kill_push = False
        self._alreadyAttacked = False
        self.scenarioBot.shortest_path_to_target_player = SimpleNamespace(length=5)

        for army in (1, 500):
            with self.subTest(ownArmy=army):
                self.scenarioBot.general = SimpleNamespace(army=army)
                result = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot)
                self.assertIsNotNone(result)
                self.assertEqual([(3, 0), (2, 0), (2, 1)], self._coords(result))

    def test_get_defensive_flow_path_returns_none_when_density_evidence_insufficient(self) -> None:
        """LKP false + sparse enemy path-density evidence yields no corridor."""
        self.scenarioBot.likely_kill_push = False
        self._alreadyAttacked = False
        # halfDist=15 pushes the evidence window past the enemy-heavy segment and the
        # weighted density (5.0) no longer exceeds halfDist//2 (7).
        self.scenarioBot.shortest_path_to_target_player = SimpleNamespace(length=30)

        self.assertIsNone(BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot))

    def test_get_defensive_flow_path_returns_none_when_opponent_already_attacked_unless_likely_kill_push(self) -> None:
        """Opponent already attacking suppresses the corridor unless LKP explicitly set."""
        self.scenarioBot.likely_kill_push = False
        self._alreadyAttacked = True
        self.scenarioBot.shortest_path_to_target_player = SimpleNamespace(length=5)

        self.assertIsNone(BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot))

        # An explicit likely_kill_push accepts immediately, bypassing both the
        # already-attacked and density-evidence gates.
        self.scenarioBot.likely_kill_push = True
        self.scenarioBot.shortest_path_to_target_player = SimpleNamespace(length=30)
        result = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot)
        self.assertIsNotNone(result)
        self.assertEqual([(3, 0), (2, 0), (2, 1)], self._coords(result))

    def test_get_defensive_flow_path_returns_none_for_unsupported_states(self) -> None:
        """Non-iterative/all-in/FFA/missing-path/invalid-target states yield no corridor."""
        get_path = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path

        with self.subTest(case='non-iterative'):
            self.scenarioBot.expansion_use_iterative_flow = False
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.expansion_use_iterative_flow = True

        with self.subTest(case='all-in'):
            self.scenarioBot.is_all_in_losing = True
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.is_all_in_losing = False

        with self.subTest(case='ffa'):
            self.scenarioBot._is_ffa_situation = True
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot._is_ffa_situation = False

        with self.subTest(case='missing-enemy-attack-path'):
            self.scenarioBot.enemy_attack_path = None
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.enemy_attack_path = self.enemyAttackPath

        with self.subTest(case='invalid-target'):
            self.scenarioBot.targetPlayer = -1
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.targetPlayer = 0

        with self.subTest(case='missing-shortest-path'):
            self.scenarioBot.shortest_path_to_target_player = None
            self.assertIsNone(get_path(self.scenarioBot))

    def test_get_defensive_flow_path_returns_none_for_degenerate_paths(self) -> None:
        """Empty, single-tile, and nonfriendly-start paths yield no corridor.

        All cases run under explicit likely_kill_push so the evidence gate is bypassed
        and only the path-shape guards are exercised.
        """
        get_path = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path
        self.scenarioBot.likely_kill_push = True

        with self.subTest(case='empty-path'):
            self.scenarioBot.enemy_attack_path = Path()
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.enemy_attack_path = self.enemyAttackPath

        with self.subTest(case='single-friendly-tile-no-transition'):
            singleTilePath = Path()
            singleTilePath.add_next(self.scenarioMap.At(3, 0))
            self.scenarioBot.enemy_attack_path = singleTilePath
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.enemy_attack_path = self.enemyAttackPath

        with self.subTest(case='reversed-start-nonfriendly'):
            nonfriendlyStartPath = Path()
            nonfriendlyStartPath.add_next(self.scenarioMap.At(2, 0))
            nonfriendlyStartPath.add_next(self.scenarioMap.At(2, 1))
            self.scenarioBot.enemy_attack_path = nonfriendlyStartPath
            self.assertIsNone(get_path(self.scenarioBot))
            self.scenarioBot.enemy_attack_path = self.enemyAttackPath

    def test_defensive_flow_path_constrains_only_corridor_outgoing_arcs(self) -> None:
        """Corridor constraint removes off-path outgoing arcs but keeps inbound flow.

        Transition-geometry coverage mirroring
        UnitTests/FlowExpansionSubtests/test_FlowExpansion_ExternalOptions.py
        ::ExternalOptionsTests.test_constrained_flow_paths_limit_only_outgoing_edges_from_path_islands:
        outgoing arcs from corridor source islands may only follow the corridor
        (forward progress into the hostile endpoint stays allowed), off-corridor
        outgoing arcs and pullback arcs are removed, and arcs INTO corridor islands
        from unconstrained sources (friendly side reinforcements, enemy outgoing)
        remain.
        """
        defensivePath = BotExpansionOpsModule.BotExpansionOps.get_defensive_flow_path(self.scenarioBot)
        self.assertIsNotNone(defensivePath)
        self.assertEqual([(3, 0), (2, 0), (2, 1)], self._coords(defensivePath))

        analysis = BoardAnalyzer(self.scenarioMap, self.scenarioGeneral)
        analysis.rebuild_intergeneral_analysis(self.scenarioEnemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(self.scenarioMap, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(self.scenarioEnemyGeneral)

        expander = ArmyFlowExpanderV2(self.scenarioMap)
        expander.friendlyGeneral = self.scenarioGeneral
        expander.enemyGeneral = self.scenarioEnemyGeneral
        expander.target_team = self.scenarioMap.team_ids_by_player_index[self.scenarioEnemyGeneral.player]
        expander.island_builder = builder
        expander.constrained_flow_paths = [defensivePath]
        expander.log_debug = False

        expander._ensure_flow_graph_exists(builder, turns=50)
        graph_data = expander._ortools_finder.ortools_graph_data_no_neut
        arcs = {
            (
                graph_data.idx_to_node[int(graph_data.start_nodes[arc_idx])],
                graph_data.idx_to_node[int(graph_data.end_nodes[arc_idx])],
            )
            for arc_idx in range(len(graph_data.start_nodes))
        }

        def island_id(x: int, y: int) -> int:
            island = builder.tile_island_lookup.raw[self.scenarioMap.At(x, y).tile_index]
            self.assertIsNotNone(island)
            return island.unique_id

        gen_island = island_id(3, 0)
        corridor_island = island_id(2, 0)
        hostile_island = island_id(2, 1)
        side_island = island_id(3, 1)
        off_corridor_friendly_island = island_id(0, 0)
        enemy_near_island = island_id(0, 1)

        # The (3,1) side tile must be friendly and in its own island distinct from both
        # corridor source islands, or the edge claims below are meaningless.
        self.assertTrue(self.scenarioMap.is_tile_friendly(self.scenarioMap.At(3, 1)))
        self.assertNotEqual(side_island, gen_island)
        self.assertNotEqual(side_island, corridor_island)

        # corridor hop: our general island -> corridor island (forward along path)
        self.assertIn((-gen_island, corridor_island), arcs)
        # off-corridor outgoing from the general island is forbidden, even toward the
        # friendly side tile
        self.assertNotIn((-gen_island, side_island), arcs)
        # forward progress: corridor island -> first hostile endpoint island
        self.assertIn((-corridor_island, hostile_island), arcs)
        # pullback: corridor island -> our general island is forbidden (no gather-pullback)
        self.assertNotIn((-corridor_island, gen_island), arcs)
        # friendly side reinforcement into the general/corridor island stays allowed
        self.assertIn((-side_island, gen_island), arcs)
        # enemy outgoing from the unconstrained hostile island into the corridor stays allowed
        self.assertIn((-hostile_island, corridor_island), arcs)
        # unrelated islands are unconstrained in both directions
        self.assertIn((-off_corridor_friendly_island, enemy_near_island), arcs)
        self.assertIn((-enemy_near_island, off_corridor_friendly_island), arcs)


class CityExpansionPlanSerializationUnitTests(TestBase):
    def test_city_expand_plan_round_trips_through_rendered_txtmap(self):
        """BotRendering must emit the plan and BotSerialization must restore it without advancing turns."""
        mapFile = 'GameContinuationEntries/should_value_all_city_capture_plan_segments___YQSmeoOfi---1--79.txtmap'
        trueMapFile = 'GameContinuationEntries/should_value_all_city_capture_plan_segments___YQSmeoOfi---1--79.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 79, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=79)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        first = Path.from_string(bot._map, '15,11->15,12->16,12')
        second = Path.from_string(bot._map, '15,11->15,10->16,10')
        bot.city_expand_plan = CityExpansionPlan(
            12.4,
            [first, None, second],
            79,
            bot._map.At(15, 11))

        dumped = BotRendering.dump_turn_data_to_string(bot)
        resumeData: dict[str, str] = {}
        for line in dumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            resumeData[key] = value

        self.assertIn('bot_city_expand_plan', resumeData)
        rawMap.resume_data.update(resumeData)
        reloadHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        reloadBot = self.get_debug_render_bot(reloadHost, general.player)
        restored = reloadBot.city_expand_plan

        self.assertIsNotNone(restored)
        self.assertAlmostEqual(12.4, restored.tile_captures)
        self.assertEqual(79, restored.launch_turn)
        self.assertEqual((15, 11), (restored.core_tile.x, restored.core_tile.y))
        self.assertEqual(3, len(restored.plan_paths))
        self.assertEqual('15,11->15,12->16,12', restored.plan_paths[0].to_move_string())
        self.assertIsNone(restored.plan_paths[1])
        self.assertEqual('15,11->15,10->16,10', restored.plan_paths[2].to_move_string())


class ExpansionPlanPersistenceUnitTests(unittest.TestCase):
    def _build_city_plan_codec_map(self) -> MapBase:
        width = 4
        height = 3
        rows: list[list[Tile]] = []
        for y in range(height):
            row: list[Tile] = []
            for x in range(width):
                row.append(Tile(x, y, tileIndex=y * width + x))
            rows.append(row)
        return MapBase(0, None, ['a', 'b'], 0, rows, '')

    def test_city_expand_plan_codec_round_trips_waits_paths_halves_and_metadata(self):
        """city_expand_plan is cross-turn state; the txtmap codec must preserve exact segment structure."""
        codec_map = self._build_city_plan_codec_map()
        first = Path()
        first.add_next(codec_map.GetTile(1, 1))
        first.add_next(codec_map.GetTile(2, 1), move_half=True)
        first.add_next(codec_map.GetTile(2, 2))
        second = Path()
        second.add_next(codec_map.GetTile(0, 1))
        second.add_next(codec_map.GetTile(0, 2))
        plan = CityExpansionPlan(12.4, [None, first, None, second], 79, codec_map.GetTile(1, 1))

        raw = serialize_city_expansion_plan(plan)
        restored = deserialize_city_expansion_plan(codec_map, raw)

        self.assertIsNotNone(restored)
        self.assertAlmostEqual(12.4, restored.tile_captures)
        self.assertEqual(79, restored.launch_turn)
        self.assertIs(codec_map.GetTile(1, 1), restored.core_tile)
        self.assertEqual(4, len(restored.plan_paths))
        self.assertIsNone(restored.plan_paths[0])
        self.assertIsNone(restored.plan_paths[2])
        self.assertEqual(first.to_move_string(), restored.plan_paths[1].to_move_string())
        self.assertEqual(second.to_move_string(), restored.plan_paths[3].to_move_string())
        self.assertEqual(
            [node.move_half for node in first],
            [node.move_half for node in restored.plan_paths[1]])

    def test_city_expand_plan_codec_empty_and_malformed_input(self):
        """Missing state stays absent, while malformed serialized state fails loudly."""
        codec_map = self._build_city_plan_codec_map()
        self.assertEqual('', serialize_city_expansion_plan(None))
        self.assertIsNone(deserialize_city_expansion_plan(codec_map, ''))
        with self.assertRaises(ValueError):
            deserialize_city_expansion_plan(codec_map, 'not,a,valid,header')

    def test_persisted_option_codec_round_trips_all_fields(self):
        """serialize -> deserialize preserves moves, rough tiles, value, length, turn, halves, segments."""
        opt = PersistedExpansionPlanOption(
            [(7, 12, 8, 12), (8, 12, 9, 12), (9, 12, 10, 12), (10, 12, 11, 12)],
            [(12, 9), (13, 9)],
            35.284, 19, 177,
            frozenset({2}), (0, 3))
        raw = serialize_persisted_options([opt])
        back = deserialize_persisted_options(raw)

        self.assertEqual(1, len(back))
        restored = back[0]
        self.assertEqual([(7, 12, 8, 12), (8, 12, 9, 12), (9, 12, 10, 12), (10, 12, 11, 12)], restored.ordered_moves)
        self.assertEqual([(12, 9), (13, 9)], restored.rough_tiles)
        self.assertAlmostEqual(35.284, restored.expected_value, places=3)
        self.assertEqual(19, restored.length)
        self.assertEqual(177, restored.selected_turn)
        self.assertEqual(frozenset({2}), restored.half_move_indices)
        self.assertEqual((0, 3), restored.segment_starts)

    def test_persisted_option_codec_round_trips_multiple_records_one_selected_turn(self):
        """Multiple plans share the leading selected_turn of the serialization."""
        first = PersistedExpansionPlanOption([(1, 1, 2, 1)], [], 10.5, 5, 99)
        second = PersistedExpansionPlanOption([(3, 3, 4, 3), (4, 3, 4, 4)], [(5, 5)], 20.25, 8, 99)
        raw = serialize_persisted_options([first, second])

        back = deserialize_persisted_options(raw)
        self.assertEqual(2, len(back))
        self.assertEqual(99, back[0].selected_turn)
        self.assertEqual(99, back[1].selected_turn)
        self.assertEqual([(3, 3, 4, 3), (4, 3, 4, 4)], back[1].ordered_moves)
        self.assertEqual([(5, 5)], back[1].rough_tiles)

    def test_persisted_option_codec_empty_round_trip(self):
        """Empty store serializes empty and empty input deserializes empty."""
        self.assertEqual('', serialize_persisted_options([]))
        self.assertEqual([], deserialize_persisted_options(''))

    def test_persisted_option_codec_parses_legacy_three_section_record(self):
        """Pre-half-move records (value,length:moves:rough) still parse."""
        back = deserialize_persisted_options('150|12.500,7:1,2,2,2,2,2,3,2:4,4')
        self.assertEqual(1, len(back))
        restored = back[0]
        self.assertEqual(150, restored.selected_turn)
        self.assertEqual([(1, 2, 2, 2), (2, 2, 3, 2)], restored.ordered_moves)
        self.assertEqual([(4, 4)], restored.rough_tiles)
        self.assertEqual(frozenset(), restored.half_move_indices)
        self.assertEqual((), restored.segment_starts)

    def test_persisted_option_codec_drops_malformed_records_but_keeps_valid(self):
        """Corrupt records are skipped; valid siblings survive."""
        raw = ('177|'
               'notanumber,19:7,12,8,12:|'
               '35.284,19:7,12,8,12,8,12,9,12:|'
               '1.0,2:1,1,2:|'
               '5.0,3:1,1,2:')
        back = deserialize_persisted_options(raw)
        self.assertEqual(1, len(back))
        self.assertAlmostEqual(35.284, back[0].expected_value, places=3)
        self.assertEqual([(7, 12, 8, 12), (8, 12, 9, 12)], back[0].ordered_moves)

    def test_persisted_option_codec_round_trips_live_fixture_record(self):
        """The exact record serialized in the pN2DJQgkH turn-177 fixture round-trips.

        Tests/test_Expansion.py::ExpansionTests.test_should_rally_general_army_for_main_launches:
        the live game serialized this zombie and the resume must reproduce it faithfully.
        """
        raw = '177|35.284,19:7,12,8,12,8,12,9,12,9,12,10,12,10,12,11,12,11,12,11,11,11,11,11,10,11,10,11,9,11,9,11,8,11,8,11,7,11,7,11,6,11,6,10,6,10,6,10,5,10,5,11,5,11,5,12,5,12,5,12,4,12,4,12,3,12,4,11,4,11,4,11,3,12,3,12,2::15:0,10,16,18'
        back = deserialize_persisted_options(raw)
        # whatever parses must reserialize losslessly
        for opt in back:
            self.assertEqual(177, opt.selected_turn)
            for quad in opt.ordered_moves:
                self.assertEqual(4, len(quad))
        reserialized = serialize_persisted_options(back)
        reback = deserialize_persisted_options(reserialized)
        self.assertEqual(len(back), len(reback))
        for original, again in zip(back, reback):
            self.assertEqual(original.ordered_moves, again.ordered_moves)
            self.assertEqual(original.rough_tiles, again.rough_tiles)
            self.assertEqual(original.length, again.length)
            self.assertEqual(original.half_move_indices, again.half_move_indices)
            self.assertEqual(original.segment_starts, again.segment_starts)

    def test_cached_flow_options_pop_matching_first_move_and_prune_updated_overlaps(self):
        """The executed option advances one hop; other options touching those updated tiles die."""
        source = Tile(0, 0, tileIndex=0)
        middle = Tile(1, 0, tileIndex=1)
        end = Tile(2, 0, tileIndex=2)
        otherSource = Tile(3, 0, tileIndex=3)
        otherDest = Tile(4, 0, tileIndex=4)
        unrelatedSource = Tile(5, 0, tileIndex=5)
        unrelatedDest = Tile(6, 0, tileIndex=6)

        executedMove = Move(source, middle)
        continuing = _CachedMovePlan([executedMove, Move(middle, end)])
        overlapping = _CachedMovePlan([Move(otherSource, middle), Move(middle, otherDest)])
        unrelated = _CachedMovePlan([Move(unrelatedSource, unrelatedDest)])
        options = [continuing, overlapping, unrelated]

        advance_and_prune_cached_flow_options(options, {source, middle}, executedMove)

        self.assertEqual([continuing, unrelated], options)
        self.assertEqual(1, continuing.length)
        nextMove = continuing.get_first_move()
        self.assertIsNotNone(nextMove)
        self.assertEqual((middle, end), (nextMove.source, nextMove.dest))

    def test_cached_flow_options_prune_updated_tile_when_first_move_was_not_executed(self):
        """A tile update invalidates a non-executed option even when another plan caused the update."""
        source = Tile(0, 1, tileIndex=10)
        middle = Tile(1, 1, tileIndex=11)
        otherSource = Tile(2, 1, tileIndex=12)
        otherDest = Tile(3, 1, tileIndex=13)

        staleMove = Move(source, middle)
        stale = _CachedMovePlan([staleMove, Move(middle, otherDest)])
        executedElsewhere = Move(Tile(4, 1, tileIndex=14), Tile(5, 1, tileIndex=15))
        options = [stale]

        advance_and_prune_cached_flow_options(options, {middle}, executedElsewhere)

        self.assertEqual([], options)

    def test_cached_flow_options_do_not_advance_on_same_coords_with_wrong_half_flag(self):
        """A same-coordinate move with opposite half-ness is a different move and cannot consume the plan hop."""
        source = Tile(0, 2, tileIndex=20)
        dest = Tile(1, 2, tileIndex=21)
        planned = _CachedMovePlan([Move(source, dest, move_half=True), Move(dest, Tile(2, 2, tileIndex=22))])
        wrongExecution = Move(source, dest, move_half=False)
        options = [planned]

        advance_and_prune_cached_flow_options(options, {source, dest}, wrongExecution)

        self.assertEqual([], options)

    def test_cached_flow_options_do_not_pop_when_submitted_move_was_dropped(self):
        """A dropped move leaves no board delta; the plan must survive unpopped rather than skip its first hop."""
        source = Tile(0, 3, tileIndex=30)
        middle = Tile(1, 3, tileIndex=31)
        end = Tile(2, 3, tileIndex=32)
        firstMove = Move(source, middle)
        planned = _CachedMovePlan([firstMove, Move(middle, end)])
        options = [planned]

        advance_and_prune_cached_flow_options(options, set(), firstMove)

        self.assertEqual([planned], options)
        self.assertEqual(2, planned.length)
        self.assertIs(firstMove, planned.get_first_move())


class EnemyTerritoryExplorationContinuationUnitTests(unittest.TestCase):
    """Direct tests for BotExpansionOps._get_expansion_plan_exploration_move.

    Enemy-territory exploration continuations must not retrace friendly/team
    land, must clear the army cutoff on the army actually moved (half splits
    move half), and must border enough UNIQUE undiscovered tiles to justify the
    walk (an undiscovered tile adjacent to two path tiles counts once).
    """

    def setUp(self) -> None:
        self._tileIndex = 0
        self._map = MapBase(0, None, ['a', 'b'], 0, [[Tile(0, 0, tileIndex=0)]], '')

    def _tile(self, x: int, y: int, player: int = -1, army: int = 0, discovered: bool = True, adjacents: list | None = None) -> Tile:
        self._tileIndex += 1
        tile = Tile(x, y, army=army, player=player, tileIndex=self._tileIndex)
        tile.discovered = discovered
        if adjacents:
            tile.adjacents = list(adjacents)
        return tile

    def _fog(self, x: int, y: int) -> Tile:
        return self._tile(x, y, player=-1, army=0, discovered=False)

    @staticmethod
    def _const_lookup(value: int):
        class _Lookup(dict):
            def __missing__(self, key):
                return value
        return _Lookup()

    def _make_bot(self, paths: list) -> SimpleNamespace:
        lookup = self._const_lookup(1)
        return SimpleNamespace(
            expansion_plan=SimpleNamespace(all_paths=paths),
            _map=self._map,
            targetPlayer=1,
            distance_from_general=lambda tile: 10,
            territories=SimpleNamespace(territoryDistances={1: lookup}),
            armyTracker=SimpleNamespace(valid_general_positions_by_player={1: lookup}),
        )

    def _run(self, bot: SimpleNamespace, armyCutoff: int = 12):
        return BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_exploration_move(bot, armyCutoff, set())

    def test_rejects_path_with_friendly_first_move_dest(self):
        """A->B(friendly)->C(enemy)->D(enemy) steps onto friendly land immediately and must be rejected."""
        f1, f2, f3 = self._fog(20, 20), self._fog(21, 20), self._fog(22, 20)
        a = self._tile(6, 11, player=0, army=13)
        b = self._tile(6, 12, player=0, army=2, adjacents=[f1])
        c = self._tile(7, 12, player=1, army=2, adjacents=[f2])
        d = self._tile(7, 11, player=1, army=3, adjacents=[f3])
        path = Path()
        for tile in (a, b, c, d):
            path.add_next(tile)

        move = self._run(self._make_bot([path]))

        self.assertIsNone(move)

    def test_rejects_path_crossing_friendly_tile_later_or_looping_back(self):
        """Friendly tiles anywhere past the source - mid-path, loop-back, or a second MoveListPath source - reject the path."""
        # A(friendly)->B(enemy)->C(friendly)->D(enemy): a friendly tile mid-path.
        f1, f2, f3 = self._fog(20, 21), self._fog(21, 21), self._fog(22, 21)
        a = self._tile(1, 1, player=0, army=13)
        b = self._tile(2, 1, player=1, army=2, adjacents=[f1])
        c = self._tile(1, 2, player=0, army=2, adjacents=[f2])
        d = self._tile(2, 2, player=1, army=2, adjacents=[f3])
        midPath = Path()
        for tile in (a, b, c, d):
            midPath.add_next(tile)
        self.assertIsNone(self._run(self._make_bot([midPath])))

        # A(friendly)->B(enemy)->A(friendly): loops back onto the friendly source tile.
        f4, f5 = self._fog(23, 21), self._fog(24, 21)
        loopB = self._tile(5, 5, player=1, army=2, adjacents=[f4, f5])
        loopPath = Path()
        for tile in (a, loopB, a):
            loopPath.add_next(tile)
        self.assertIsNone(self._run(self._make_bot([loopPath])))

        # MoveListPath whose second move departs from another friendly tile.
        f6, f7, f8 = self._fog(25, 21), self._fog(26, 21), self._fog(27, 21)
        mlA = self._tile(8, 8, player=0, army=13)
        mlB = self._tile(9, 8, player=1, army=2, adjacents=[f6])
        mlC = self._tile(10, 8, player=0, army=2, adjacents=[f7])
        mlD = self._tile(11, 8, player=1, army=2, adjacents=[f8])
        moveListPath = MoveListPath([Move(mlA, mlB), Move(mlC, mlD)])
        self.assertIsNone(self._run(self._make_bot([moveListPath])))

    def test_rejects_path_only_passing_fog_count_via_duplicate_undiscovered_tile(self):
        """Two unique undiscovered neighbors shared across three path tiles give raw adjacency count 4 but only 2 unique tiles < length 3."""
        f1, f2 = self._fog(30, 30), self._fog(31, 30)
        a = self._tile(3, 3, player=0, army=13)
        b = self._tile(4, 3, player=1, army=2, adjacents=[f1])
        c = self._tile(5, 3, player=1, army=2, adjacents=[f1, f2])
        d = self._tile(6, 3, player=1, army=2, adjacents=[f2])
        path = Path()
        for tile in (a, b, c, d):
            path.add_next(tile)

        move = self._run(self._make_bot([path]))

        self.assertIsNone(move)

    def test_rejects_half_move_when_effective_army_below_cutoff(self):
        """A half split moves army//2: 13 -> 6 < 12 rejects, 24 -> 12 >= 12 accepts."""
        f1 = self._fog(40, 40)
        weakSource = self._tile(1, 9, player=0, army=13)
        weakDest = self._tile(2, 9, player=1, army=2, adjacents=[f1])
        weakPath = Path()
        weakPath.add_next(weakSource)
        weakPath.add_next(weakDest, move_half=True)
        self.assertIsNone(self._run(self._make_bot([weakPath])))

        f2 = self._fog(41, 40)
        strongSource = self._tile(3, 9, player=0, army=24)
        strongDest = self._tile(4, 9, player=1, army=2, adjacents=[f2])
        strongPath = Path()
        strongPath.add_next(strongSource)
        strongPath.add_next(strongDest, move_half=True)
        move = self._run(self._make_bot([strongPath]))

        self.assertIsNotNone(move)
        self.assertIs(strongSource, move.source)
        self.assertIs(strongDest, move.dest)
        self.assertTrue(move.move_half)

    def test_selects_valid_forward_path_when_larger_friendly_crossing_path_also_present(self):
        """A friendly-crossing path with source.army 25 must not shadow a valid forward path with source.army 13."""
        f1, f2, f3 = self._fog(50, 50), self._fog(51, 50), self._fog(52, 50)
        badA = self._tile(1, 20, player=0, army=25)
        badB = self._tile(1, 21, player=0, army=2)
        badC = self._tile(2, 21, player=1, army=2, adjacents=[f1])
        badD = self._tile(2, 20, player=1, army=2, adjacents=[f2, f3])
        badPath = Path()
        for tile in (badA, badB, badC, badD):
            badPath.add_next(tile)

        f4, f5, f6 = self._fog(53, 50), self._fog(54, 50), self._fog(55, 50)
        goodA = self._tile(5, 20, player=0, army=13)
        goodB = self._tile(6, 20, player=1, army=2, adjacents=[f4])
        goodC = self._tile(7, 20, player=1, army=2, adjacents=[f5])
        goodD = self._tile(8, 20, player=1, army=2, adjacents=[f6])
        goodPath = Path()
        for tile in (goodA, goodB, goodC, goodD):
            goodPath.add_next(tile)

        move = self._run(self._make_bot([badPath, goodPath]))

        self.assertIsNotNone(move)
        self.assertIs(goodA, move.source)
        self.assertIs(goodB, move.dest)


if __name__ == '__main__':
    unittest.main()


# BotExpansionOps baseline history
# 1f 14p 0ig 26-12-04 after FFG countdown fix
