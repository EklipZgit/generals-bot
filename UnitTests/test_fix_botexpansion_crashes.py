import unittest
from unittest.mock import Mock
from types import SimpleNamespace
from unittest.mock import patch

import BotModules.BotExpansionOps as BotExpansionOpsModule
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from Gather.GatherCaptureGroupKnapsacker import PlanSolver


class _PerfEvent:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class _PerfTimer:
    def begin_move_event(self, name: str):
        return _PerfEvent()


class _StubTile:
    """Minimal tile stub for BotExpansionOps crash-regression tests."""

    def __init__(
            self,
            tile_index: int = 0,
            x: int = 0,
            y: int = 0,
            visible: bool = False,
            player: int = -1,
            army: int = 0,
            isCity: bool = False,
            isGeneral: bool = False,
            isNeutral: bool = True,
            discovered: bool = False):
        self.tile_index = tile_index
        self.x = x
        self.y = y
        self.coords = (x, y)
        self.visible = visible
        self.player = player
        self.army = army
        self.isCity = isCity
        self.isGeneral = isGeneral
        self.isNeutral = isNeutral
        self.discovered = discovered
        self.isSwamp = False
        self.isDesert = False
        self.isObstacle = False
        self.isNotPathable = False
        self.isUndiscoveredObstacle = False
        self.adjacents = []
        self.movable = []
        self.movableNoObstacles = []

    def __str__(self):
        return f'{self.x},{self.y}'

    def __repr__(self):
        return str(self)


class _StubPath:
    """Minimal path stub exposing the attributes BotExpansionOps touches."""

    def __init__(self, tile_list: list, length: int | None = None, econ_value: float = 0.0):
        self._tileList = tile_list
        self._length = length if length is not None else max(0, len(tile_list) - 1)
        self._econValue = econ_value
        self.path = self
        if len(tile_list) > 0:
            self.start = SimpleNamespace(tile=tile_list[0])
            self.tail = SimpleNamespace(tile=tile_list[-1])
        else:
            self.start = SimpleNamespace(tile=None)
            self.tail = SimpleNamespace(tile=None)

    @property
    def length(self) -> int:
        return self._length

    @property
    def econValue(self) -> float:
        return self._econValue

    @property
    def requiredDelay(self) -> int:
        return 0

    @property
    def tileList(self) -> list:
        return self._tileList

    @property
    def tileSet(self) -> set:
        return set(self._tileList)

    @property
    def tiles(self):
        return iter(self._tileList)

    def __iter__(self):
        return iter(())

    def get_first_move(self):
        return None

    def pop_first_move(self):
        return None

    def get_move_list(self):
        return []

    def clone(self):
        return _StubPath(list(self._tileList), self._length, self._econValue)

    def get_subsegment_excluding_trailing_visible(self):
        return self

    def __str__(self):
        return f'stubPath len={self._length}'

    def __repr__(self):
        return str(self)


class _FakeFlowExpander:
    """Stands in for ArmyFlowExpanderV2; returns a canned option collection."""

    def __init__(self, map, perf_timer):
        self.log_debug = False
        self.use_debug_asserts = False
        self.debug_render_capture_count_threshold = 0
        self.friendlyGeneral = None
        self.enemyGeneral = None
        self.options_to_return = []
        # build_expansion_plan reads plan_solver when assembling fog intercept launch
        # options; the legacy solver value keeps that probe inert in these crash tests.
        self.plan_solver = PlanSolver.MkcpPlusGreedyConflictResolution

    def reset_for_turn(self, map, perf_timer):
        pass

    def get_expansion_options(self, **kwargs):
        return SimpleNamespace(expansion_options=list(self.options_to_return))


def _build_weight_matrix_bot(enemy_attack_path, gather_path) -> SimpleNamespace:
    """
    Builds the minimum bot surface _get_standard_expansion_capture_weight_matrix needs
    to reach (and pass) the enemy_attack_path bonus block, with an empty tile loop.
    """
    map_stub = SimpleNamespace(
        cols=8,
        rows=8,
        turn=200,
        cycleTurn=10,
        lookouts=[],
        observatories=[],
        get_all_tiles=lambda: [],
        remainingCycleTurns=30,
    )
    return SimpleNamespace(
        _map=map_stub,
        board_analysis=SimpleNamespace(innerChokes=SimpleNamespace(raw=[0] * 64)),
        targetPlayer=1,
        opponent_tracker=SimpleNamespace(
            winning_on_economy=lambda **kwargs: False,
            winning_on_army=lambda **kwargs: False),
        alt_en_gen_positions={1: [_StubTile(tile_index=5, x=5, y=0)]},
        _alt_en_gen_position_distances={1: SimpleNamespace(raw=[3] * 64)},
        armyTracker=SimpleNamespace(
            seen_player_lookup={1: True},
            uneliminated_emergence_events={1: [object(), object()]}),
        targetPlayerObj=SimpleNamespace(tiles=[object()]),
        territories=SimpleNamespace(territoryDistances={1: SimpleNamespace(raw=[0] * 64)}),
        enemy_attack_path=enemy_attack_path,
        target_player_gather_path=gather_path,
        sketchiest_potential_inbound_flank_path=None,
        cityAnalyzer=SimpleNamespace(get_sorted_neutral_scores=lambda: []),
        threats_we_care_about_by_tile=None,
        enemy_expansion_plan=None,
        info_render_expansion_matrix_values=False,
        viewInfo=SimpleNamespace(
            add_info_line=lambda value: None,
            add_targeted_tile=lambda *args, **kwargs: None),
        info=lambda value: None,
    )


class BotExpansionOpsCrashRegressionTests(unittest.TestCase):
    """
    Regression tests for three live-FFA crash bugs in BotModules/BotExpansionOps.py.

    The FFA-only trigger for the two None-attribute crashes: when the current target
    player is eliminated, scan_map_for_large_tiles_and_leaf_moves retargets and calls
    _reset_all_in_state_after_target_player_change, which sets
    target_player_gather_path / shortest_path_to_target_player to None while leaving
    enemy_attack_path and sketchiest_potential_inbound_flank_path stale. The expansion
    weight matrix is rebuilt before recalculate_player_paths runs, so the matrix code
    must tolerate the paths being legitimately None.

    The ZeroDivisionError: plan options can legitimately have length 0 (a Path with a
    single tile has length == len(tiles) - 1 == 0), so econ-per-turn computations must
    use the max(length, 1) convention already used elsewhere in this file.
    """

    def test_standard_weight_matrix_handles_missing_gather_path_after_target_reset(self):
        """
        Reproduces AttributeError: 'NoneType' object has no attribute 'tileSet' at
        _get_standard_expansion_capture_weight_matrix when enemy_attack_path exists
        but target_player_gather_path is None post-retarget.
        """
        hiddenA = _StubTile(tile_index=1, x=1, y=0)
        hiddenB = _StubTile(tile_index=2, x=2, y=0)
        visibleC = _StubTile(tile_index=3, x=3, y=0, visible=True)
        enemyAttackPath = _StubPath([hiddenA, hiddenB, visibleC])
        bot = _build_weight_matrix_bot(enemyAttackPath, gather_path=None)

        matrix = BotExpansionOpsModule.BotExpansionOps._get_standard_expansion_capture_weight_matrix(bot)

        # With no gather path, no enemy-attack-path tiles are excluded from the +0.2 bonus.
        self.assertEqual(0.2, matrix.raw[hiddenA.tile_index])
        self.assertEqual(0.2, matrix.raw[hiddenB.tile_index])
        self.assertEqual(0.0, matrix.raw[visibleC.tile_index])

    def test_standard_weight_matrix_still_excludes_gather_path_tiles(self):
        """
        Guard test for the fixed branch: when target_player_gather_path DOES exist,
        tiles on it must remain excluded from the enemy-attack-path bonus.
        """
        hiddenA = _StubTile(tile_index=1, x=1, y=0)
        hiddenB = _StubTile(tile_index=2, x=2, y=0)
        enemyAttackPath = _StubPath([hiddenA, hiddenB])
        gatherPath = _StubPath([hiddenB])
        bot = _build_weight_matrix_bot(enemyAttackPath, gather_path=gatherPath)

        matrix = BotExpansionOpsModule.BotExpansionOps._get_standard_expansion_capture_weight_matrix(bot)

        self.assertEqual(0.2, matrix.raw[hiddenA.tile_index])
        self.assertEqual(0.0, matrix.raw[hiddenB.tile_index])

    def test_super_careful_flank_bonuses_skip_when_shortest_path_missing(self):
        """
        Reproduces AttributeError: 'NoneType' object has no attribute 'length' at
        _add_super_careful_flank_gath_capture_bonuses when a stale flank path exists
        but shortest_path_to_target_player is None post-retarget (2-player endgame,
        so is_ffa_situation is False).
        """
        flankTail = _StubTile(tile_index=7, x=7, y=0)
        flankPath = _StubPath([_StubTile(tile_index=6, x=6, y=0), flankTail])
        bot = SimpleNamespace(
            sketchiest_potential_inbound_flank_path=flankPath,
            targetPlayerObj=SimpleNamespace(tiles=[object()]),
            enemy_attack_path=None,
            likely_kill_push=False,
            _is_ffa_situation=False,
            opponent_tracker=SimpleNamespace(
                winning_on_army=lambda **kwargs: True,
                winning_on_economy=lambda **kwargs: True),
            distance_from_general=lambda tile: 5,
            shortest_path_to_target_player=None,
            viewInfo=SimpleNamespace(add_targeted_tile=lambda *args, **kwargs: None),
            info_render_expansion_matrix_values=False,
        )
        matrix = SimpleNamespace(raw=[0.0] * 64)

        BotExpansionOpsModule.BotExpansionOps._add_super_careful_flank_gath_capture_bonuses(bot, matrix)

        # With no target-distance baseline the super-careful bonus cannot be evaluated;
        # the matrix must be untouched.
        self.assertEqual([0.0] * 64, matrix.raw)

    def test_super_careful_flank_bonuses_still_apply_when_path_present(self):
        """
        Guard test for the fixed branch: with a real shortest path far from the
        general, invisible non-swamp flank tiles near our general still get +0.08.
        """
        flankTail = _StubTile(tile_index=7, x=7, y=0)
        flankPath = _StubPath([_StubTile(tile_index=6, x=6, y=0), flankTail])
        shortestPath = _StubPath([_StubTile(tile_index=10), _StubTile(tile_index=11)], length=20)
        bot = SimpleNamespace(
            sketchiest_potential_inbound_flank_path=flankPath,
            targetPlayerObj=SimpleNamespace(tiles=[object()]),
            enemy_attack_path=None,
            likely_kill_push=False,
            _is_ffa_situation=False,
            opponent_tracker=SimpleNamespace(
                winning_on_army=lambda **kwargs: True,
                winning_on_economy=lambda **kwargs: True),
            distance_from_general=lambda tile: 1,
            shortest_path_to_target_player=shortestPath,
            viewInfo=SimpleNamespace(add_targeted_tile=lambda *args, **kwargs: None),
            info_render_expansion_matrix_values=False,
        )
        matrix = SimpleNamespace(raw=[0.0] * 64)

        BotExpansionOpsModule.BotExpansionOps._add_super_careful_flank_gath_capture_bonuses(bot, matrix)

        self.assertEqual(0.08, matrix.raw[flankTail.tile_index])

    def test_standard_weight_matrix_unreachable_gen_candidate_dist_does_not_nuke_frontier(self):
        """
        Reproduces the live-game expansion collapse from game N92iSpgIx (t145-185):
        _get_standard_expansion_capture_weight_matrix applies an excessDist penalty
        of -0.10 * (enDist - inter_general_distance - numEnGenPos) per tile, where
        enDist comes from build_distance_map_matrix seeded at the enemy general
        candidate positions. Those candidates are undiscovered fog tiles, so when
        they are sealed inside fog/obstacle pockets (or the candidate list is
        empty), the BFS dead-ends and the map reads the 1000 'unreachable'
        sentinel nearly everywhere. The sentinel then produced ~-49.5 per tile,
        every expansion path scored -145..-193, EXP AVAIL stayed 0 for the rest
        of the round, and the bot gathered for ~40 turns instead of taking land.
        """
        frontierTile = _StubTile(tile_index=10, x=2, y=1, visible=True, player=-1, army=0, discovered=True)
        bot = _build_weight_matrix_bot(enemy_attack_path=None, gather_path=None)
        bot._map.get_all_tiles = lambda: [frontierTile]
        bot._map.get_distance_between = lambda a, b: 8
        bot._map.is_tile_friendly = lambda tile: False
        bot._map.is_player_on_team_with = lambda a, b: False
        bot.general = _StubTile(tile_index=0, x=0, y=0, player=0, isNeutral=False)
        bot.board_analysis.inter_general_distance = 12
        bot.board_analysis.intergeneral_analysis = SimpleNamespace(
            is_choke=lambda tile: False,
            pathWayLookupMatrix=SimpleNamespace(raw=[None] * 64))
        bot.board_analysis.flankable_fog_area_matrix = set()
        bot.enemy_expansion_plan_tile_path_cap_values = {}
        bot._alt_en_gen_position_distances = {1: SimpleNamespace(raw=[1000] * 64)}
        bot.territories.is_tile_in_friendly_territory = lambda tile: False

        matrix = BotExpansionOpsModule.BotExpansionOps._get_standard_expansion_capture_weight_matrix(bot)

        # The 1000 unreachable sentinel must not be treated as a literal distance.
        # Bounded penalties (pathway -10, small terrain terms) are fine; -59 is not.
        self.assertGreater(matrix.raw[frontierTile.tile_index], -20)

    def test_build_expansion_plan_logs_zero_length_option(self):
        """
        Reproduces ZeroDivisionError at the 'FE: econValue/length' bot.info log line
        in build_expansion_plan when the flow expander returns a length-0 option.
        """
        optTile = _StubTile(tile_index=1, x=1, y=0, player=-1, army=0)
        zeroLenOpt = _StubPath([optTile], length=0, econ_value=5.0)
        normalTileA = _StubTile(tile_index=2, x=2, y=0, player=0, army=5)
        normalTileB = _StubTile(tile_index=3, x=3, y=0, player=-1, army=0)
        normalOpt = _StubPath([normalTileA, normalTileB], length=1, econ_value=4.0)

        expander = _FakeFlowExpander(None, None)
        expander.options_to_return = [zeroLenOpt, normalOpt]

        def fake_expander_ctor(map, perf_timer):
            return expander

        def get_round_plan_with_expansion(map, **kwargs):
            return BotExpansionOpsModule.ExpandUtils.RoundPlan(
                0,
                0,
                normalOpt,
                [normalOpt],
                map.turn)

        bot = SimpleNamespace(
            territories=SimpleNamespace(territoryMap=None),
            general=SimpleNamespace(movable=[], army=1, lastMovedTurn=0, delta=SimpleNamespace(toTile=None)),
            _map=SimpleNamespace(turn=195, cycleTurn=45, is_tile_enemy=lambda tile: False, team_ids_by_player_index=[0, 1], remainingCycleTurns=50),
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
            enemy_attack_path=None,
            enemy_expansion_plan=None,
            tileIslandBuilder=SimpleNamespace(
                all_tile_islands=[],
                tile_islands_by_player={0: []},
                tile_islands_by_team_id={1: []}),
            player=SimpleNamespace(index=0),
            targetPlayer=1,
            target_player_gather_path=None,
            shortest_path_to_target_player=None,
            opponent_tracker=SimpleNamespace(did_player_already_attack_this_round=lambda player: False),
            board_analysis=SimpleNamespace(
                intergeneral_analysis=SimpleNamespace(aMap=SimpleNamespace(raw=[0] * 64))),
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

        with patch.object(BotExpansionOpsModule, 'ArmyFlowExpanderV2', side_effect=fake_expander_ctor), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, 'get_expansion_weight_matrix', return_value=SimpleNamespace(raw=[0.0] * 64)), \
                patch.object(BotExpansionOpsModule, 'get_tile_army_mapmatrix', return_value=SimpleNamespace(raw=[0] * 64)), \
                patch.object(BotExpansionOpsModule.BotTimings, 'get_remaining_move_time', return_value=1.0), \
                patch.object(BotExpansionOpsModule.ExpandUtils, 'get_round_plan_with_expansion', side_effect=get_round_plan_with_expansion), \
                patch.object(BotExpansionOpsModule.BotExpansionOps, '_should_use_iterative_negative_expand', return_value=False):
            plan = BotExpansionOpsModule.BotExpansionOps.build_expansion_plan(
                bot,
                timeLimit=0.1,
                expansionNegatives=set(),
                pathColor=(50, 30, 255))

        self.assertIs(normalOpt, plan.selected_option)
        self.assertIs(expander, bot.last_flow_expander)

    def test_condensed_intercept_options_sort_handles_zero_length(self):
        """
        Same root cause as the FE log crash: intercept options with length 0 crash
        the econValue/length sort key in _get_condensed_intercept_options_for_info.
        """
        tileA = _StubTile(tile_index=1, x=1, y=0)
        zeroLen = _StubPath([tileA], length=0, econ_value=3.0)
        normalLen = _StubPath([_StubTile(tile_index=2, x=2, y=0), _StubTile(tile_index=3, x=3, y=0)], length=1, econ_value=4.0)

        result = BotExpansionOpsModule.BotExpansionOps._get_condensed_intercept_options_for_info([zeroLen, normalLen])

        self.assertEqual(2, len(result))

    def test_quick_capture_move_handles_missing_gather_path(self):
        """
        Same root cause as the gather-path crashes: _get_expansion_plan_quick_capture_move
        dereferences target_player_gather_path.tileList without a None check while the
        retarget window is open.
        """
        bot = SimpleNamespace(
            behavior_allow_pre_gather_greedy_leaves=True,
            currently_forcing_out_of_play_gathers=False,
            _map=SimpleNamespace(
                remainingPlayers=2,
                is_2v2=False,
                turn=300,
                reachable_tiles=[],
                is_tile_on_team_with=lambda tile, player: False),
            approximate_greedy_turns_avail=10,
            opponent_tracker=SimpleNamespace(winning_on_economy=lambda **kwargs: False),
            behavior_pre_gather_greedy_leaves_offset=0,
            timings=SimpleNamespace(in_launch_timing=lambda turn: False),
            target_player_gather_path=None,
            expansion_plan=SimpleNamespace(all_paths=[]),
            targetPlayer=1,
            board_analysis=SimpleNamespace(flankable_fog_area_matrix=SimpleNamespace()),
            viewInfo=SimpleNamespace(add_info_line=lambda value: None),
        )

        move = BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set())

        self.assertIsNone(move)


    def test_quick_capture_move_skips_general_origin_and_first25_paths(self):
        """jHDEUAhRQ t109: the quick-capture scan must neither pick a path whose first
        move departs our general (stranding its army pre-expansion) nor execute a
        First25ExpansionPlanOption outside the timed expansion commit path."""
        generalTile = _StubTile(tile_index=10, x=18, y=18, player=0, army=30, isGeneral=True, isNeutral=False)
        enemyA = _StubTile(tile_index=11, x=18, y=17, player=1, army=1, isNeutral=False)
        enemyB = _StubTile(tile_index=12, x=17, y=17, player=1, army=1, isNeutral=False)
        sourceTile = _StubTile(tile_index=13, x=16, y=17, player=0, army=5, isNeutral=False)

        class _QuickPath(_StubPath):
            def __init__(self, tile_list, first_move, **kwargs):
                super().__init__(tile_list, **kwargs)
                self._first_move = first_move

            def get_first_move(self):
                return self._first_move

        general_path = _QuickPath(
            [generalTile, enemyA],
            SimpleNamespace(source=generalTile, dest=enemyA),
            length=1, econ_value=100.0)
        f25_path = Mock(spec=First25ExpansionPlanOption)
        normal_path = _QuickPath(
            [sourceTile, enemyB],
            SimpleNamespace(source=sourceTile, dest=enemyB),
            length=1, econ_value=4.0)

        bot = SimpleNamespace(
            behavior_allow_pre_gather_greedy_leaves=True,
            currently_forcing_out_of_play_gathers=False,
            _map=SimpleNamespace(
                remainingPlayers=2,
                is_2v2=False,
                turn=300,
                reachable_tiles=[enemyA, enemyB],
                is_tile_on_team_with=lambda tile, player: tile.player == player,
                is_tile_friendly=lambda tile: tile.player == 0),
            approximate_greedy_turns_avail=10,
            opponent_tracker=SimpleNamespace(winning_on_economy=lambda **kwargs: False),
            behavior_pre_gather_greedy_leaves_offset=0,
            timings=SimpleNamespace(in_launch_timing=lambda turn: False),
            target_player_gather_path=None,
            expansion_plan=SimpleNamespace(all_paths=[general_path, f25_path, normal_path]),
            targetPlayer=1,
            board_analysis=SimpleNamespace(flankable_fog_area_matrix=SimpleNamespace()),
            viewInfo=SimpleNamespace(add_info_line=lambda value: None),
        )

        move = BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set())

        self.assertIsNotNone(move)
        self.assertIs(sourceTile, move.source)
        self.assertIs(enemyB, move.dest)


    def _make_quick_capture_bot(self, paths, reachable):
        return SimpleNamespace(
            behavior_allow_pre_gather_greedy_leaves=True,
            currently_forcing_out_of_play_gathers=False,
            _map=SimpleNamespace(
                remainingPlayers=2,
                is_2v2=False,
                turn=300,
                reachable_tiles=reachable,
                is_tile_on_team_with=lambda tile, player: tile.player == player,
                is_tile_friendly=lambda tile: tile.player == 0),
            approximate_greedy_turns_avail=30,
            opponent_tracker=SimpleNamespace(winning_on_economy=lambda **kwargs: False),
            behavior_pre_gather_greedy_leaves_offset=0,
            timings=SimpleNamespace(in_launch_timing=lambda turn: False),
            target_player_gather_path=None,
            expansion_plan=SimpleNamespace(all_paths=paths),
            targetPlayer=1,
            board_analysis=SimpleNamespace(flankable_fog_area_matrix=SimpleNamespace()),
            viewInfo=SimpleNamespace(add_info_line=lambda value: None),
        )

    def test_quick_capture_move_value_threshold_and_friendly_land_limits(self):
        """User tweak: quick captures must beat 1.1 v/t and may not re-walk more than
        3 friendly tiles / 2 friendly-land moves; cheap long walks over our own land
        are expansion's job, not greedy pre-gather filler."""
        enemyA = _StubTile(tile_index=20, x=10, y=5, player=1, army=1, isNeutral=False)

        class _QuickCapPath(_StubPath):
            def __init__(self, tile_list, first_move, moves=None, **kwargs):
                super().__init__(tile_list, **kwargs)
                self._first_move = first_move
                self._moves = moves if moves is not None else [first_move]

            def get_first_move(self):
                return self._first_move

            def get_move_list(self):
                return self._moves

        def make_path(friendly_count, econ, length, friendly_move_count=0, idx_base=100):
            friendlies = [
                _StubTile(tile_index=idx_base + i, x=i, y=0, player=0, army=5, isNeutral=False)
                for i in range(friendly_count)]
            tiles = friendlies + [enemyA]
            src_tile = friendlies[-1] if friendlies else enemyA
            first = SimpleNamespace(source=src_tile, dest=enemyA)
            moves = [first]
            for i in range(friendly_move_count):
                moves.append(SimpleNamespace(source=friendlies[i], dest=friendlies[min(i + 1, len(friendlies) - 1)]))
            return _QuickCapPath(tiles, first, moves=moves, length=length, econ_value=econ)

        # value threshold: 1.05 and 1.10 v/t rejected, 1.15 v/t accepted
        for econ, length, expect in ((10.5, 10, False), (11.0, 10, False), (11.5, 10, True)):
            path = make_path(1, econ, length)
            bot = self._make_quick_capture_bot([path], [enemyA])
            move = BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set())
            self.assertEqual(expect, move is not None, f'econ {econ}/{length}t = {econ/length:.2f} v/t')

        # friendly tiles: 3 accepted, 4 rejected (at high v/t so only the cap gates)
        accepted_path = make_path(3, 30.0, 10, idx_base=200)
        bot = self._make_quick_capture_bot([accepted_path], [enemyA])
        self.assertIsNotNone(BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set()))

        rejected_path = make_path(4, 30.0, 10, idx_base=300)
        bot = self._make_quick_capture_bot([rejected_path], [enemyA])
        self.assertIsNone(BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set()))

        # friendly-land moves: 3 friendly tiles but 3 moves onto friendly dests rejected
        walky_path = make_path(3, 30.0, 10, friendly_move_count=3, idx_base=400)
        bot = self._make_quick_capture_bot([walky_path], [enemyA])
        self.assertIsNone(BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set()))

        # 2 friendly-land moves accepted
        ok_path = make_path(3, 30.0, 10, friendly_move_count=2, idx_base=500)
        bot = self._make_quick_capture_bot([ok_path], [enemyA])
        self.assertIsNotNone(BotExpansionOpsModule.BotExpansionOps._get_expansion_plan_quick_capture_move(bot, set()))

    def _make_protected_tiles_quick_cap_paths(self):
        """Two eligible quick-cap paths with distinct friendly sources plus a general-sourced one."""
        enemy = _StubTile(tile_index=50, x=10, y=5, player=1, army=1, isNeutral=False)
        srcBest = _StubTile(tile_index=51, x=8, y=5, player=0, army=9, isNeutral=False)
        srcSecond = _StubTile(tile_index=52, x=7, y=5, player=0, army=8, isNeutral=False)
        generalTile = _StubTile(tile_index=53, x=6, y=5, player=0, army=30, isGeneral=True, isNeutral=False)

        class _ProtectedCapPath(_StubPath):
            def __init__(self, tile_list, first_move, **kwargs):
                super().__init__(tile_list, **kwargs)
                self._first_move = first_move

            def get_first_move(self):
                return self._first_move

            def get_move_list(self):
                return [self._first_move]

        best = _ProtectedCapPath(
            [srcBest, enemy], SimpleNamespace(source=srcBest, dest=enemy), length=10, econ_value=24.0)
        second = _ProtectedCapPath(
            [srcSecond, enemy], SimpleNamespace(source=srcSecond, dest=enemy), length=10, econ_value=12.0)
        general_path = _ProtectedCapPath(
            [generalTile, enemy], SimpleNamespace(source=generalTile, dest=enemy), length=1, econ_value=100.0)
        return enemy, srcBest, srcSecond, best, second, general_path

    def test_quick_capture_protected_source_tiles_respects_budget_and_exclusions(self):
        """Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        eligible >1.1 v/t quick-cap sources are protected in descending value density up to
        approximate_greedy_turns_avail; never general-sourced, never when greedy turns or the
        expansion plan are missing, never paths crossing defenseCriticalTileSet."""
        enemy, srcBest, srcSecond, best, second, general_path = self._make_protected_tiles_quick_cap_paths()

        bot = self._make_quick_capture_bot([general_path, second, best], [enemy])
        protected = BotExpansionOpsModule.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, set())
        # both fit the greedy-30 budget (10 + 10 <= 30); general-sourced path never protected.
        self.assertEqual({srcBest, srcSecond}, protected)

        # tighter budget: best (2.4 v/t) reserves first, second no longer fits (10 + 10 > 15).
        bot = self._make_quick_capture_bot([second, best], [enemy])
        bot.approximate_greedy_turns_avail = 15
        protected = BotExpansionOpsModule.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, set())
        self.assertEqual({srcBest}, protected)

        # no greedy turns -> empty
        bot = self._make_quick_capture_bot([best], [enemy])
        bot.approximate_greedy_turns_avail = 0
        self.assertEqual(set(), BotExpansionOpsModule.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, set()))

        # no expansion plan -> empty
        bot = self._make_quick_capture_bot([best], [enemy])
        bot.expansion_plan = None
        self.assertEqual(set(), BotExpansionOpsModule.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, set()))

        # path intersecting defenseCriticalTileSet is ineligible, so its source is not protected
        bot = self._make_quick_capture_bot([best], [enemy])
        self.assertEqual(set(), BotExpansionOpsModule.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, {enemy}))

if __name__ == '__main__':
    unittest.main()
