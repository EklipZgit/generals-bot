import typing
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL
from BehaviorAlgorithms.LaunchPlanOption import CommittedGatherBranch, FogInterceptLaunchOption, FogLaunchContact, LaunchPlanOption
from BotModules.BotExpansionOps import BotExpansionOps, FogAttackForecast
from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotPathingUtils import BotPathingUtils
from CityAnalyzer import CityAnalyzer
from Directives import Timings
from ExpandUtils import find_optimal_expansion_path_to_move_first
from Interfaces import TilePlanInterface
from MapMatrix import MapMatrix
from Models.Move import Move
from Path import Path
from PerformanceTimer import PerformanceTimer
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile


class LaunchPlanOptionUnitTests(TestBase):
    """Contract tests for the launch-as-knapsack-option integration.

    Covers LaunchPlanOption's TilePlanInterface delegation/projection, the
    BotExpansionOps.get_launch_plan_options valuation walk (path capture econ +
    N=0..maxCaptures extrapolated enemy captures + enemy-city loop-scaled goal
    bonus), the launch-timing ranking gate in
    ExpandUtils.find_optimal_expansion_path_to_move_first, and the
    CityAnalyzer.get_enemy_city_loop_factor anchor contract. No game simulation.
    """

    __slots__ = ()

    # 4x3 two-player map. 'a' (player 0, player_index=0) owns the left side and
    # general aG30 at (0,0); 'b' (player 1) owns the right side with city bC5 at
    # (2,1) and general bG20 at (3,1). The launch route below walks
    # (0,0)->(1,0)->(2,0)->(2,1), ending on the enemy city.
    _MAP_DATA = """
|    |    |    |    |
aG30 a6   a4   a2
b2   b3   bC5  bG20
b1   b1   b2   b1
||
player_index=0
"""

    def setUp(self) -> None:
        super().setUp()
        self._priorDoNotRandomize = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(self._restore_do_not_randomize)
        MapBase.DO_NOT_RANDOMIZE = True
        self.map, self.general, self.enemyGeneral = (
            self.load_map_and_generals_from_string(self._MAP_DATA, 80))

    def _restore_do_not_randomize(self) -> None:
        """Restores MapBase.DO_NOT_RANDOMIZE to its pre-test value (addCleanup from setUp)."""
        MapBase.DO_NOT_RANDOMIZE = self._priorDoNotRandomize

    def _launch_route(self) -> Path:
        """Builds the general-origin launch route (0,0)->(1,0)->(2,0)->(2,1)."""
        route = Path()
        for coord in [(0, 0), (1, 0), (2, 0), (2, 1)]:
            route.add_next(self.map.At(*coord))
        return route

    def _fake_bot(
            self,
            turn: int,
            route: Path,
            launch_timing: int = 30,
            enemy_city_scores: dict | None = None,
            loop_factor: float = 1.0) -> SimpleNamespace:
        """Builds the minimal bot surface get_launch_plan_options reads.

        gatherPath.start.tile is the general so the gather path itself is
        selected as the route (no get_path_to_targets fallback needed).
        """
        map = self.map
        map.turn = turn
        lines: list[str] = []
        enemyGenPath = Path()
        enemyGenPath.add_next(self.general)
        enemyGenPath.add_next(self.map.At(1, 0))
        enemyGenPath.add_next(self.map.At(3, 1))
        cityAnalyzer = SimpleNamespace(
            enemy_city_scores=enemy_city_scores if enemy_city_scores is not None else {},
            _enemy_loop_cache_key=self.enemyGeneral.tile_index,
            get_enemy_city_loop_factor=lambda city, expectedGeneral: loop_factor)
        return SimpleNamespace(
            target_player_gather_path=route,
            shortest_path_to_target_player=enemyGenPath,
            targetPlayer=1,
            _map=map,
            general=self.general,
            curPath=None,
            lastTargetAttackTurn=0,
            # get_ffa_unattackable_tiles (merged into route negatives) lazily
            # reads bot.ffa_endgame; None yields the inactive default and, on
            # this 2-player map, no unattackable set.
            ffa_endgame=None,
            threats_we_care_about_by_tile=None,
            timings=Timings(50, 10, 20, launch_timing, 0, 999, False),
            cityAnalyzer=cityAnalyzer,
            targetPlayerExpectedGeneralLocation=self.enemyGeneral,
            viewInfo=SimpleNamespace(lines=lines, add_info_line=lines.append),
            _expansion_value_matrix=MapMatrix(map, 1.0))

    def test_launch_plan_option_delegates_interface_and_projects_followups(self) -> None:
        """LaunchPlanOption exposes the concrete path while length/econValue carry +N projections."""
        route = self._launch_route()
        option = LaunchPlanOption(route, 5, 42, 10.0)

        self.assertEqual(route.length + 5, option.length)
        self.assertEqual(10.0, option.econValue)
        self.assertEqual(0, option.requiredDelay)
        self.assertEqual(42, option.launch_turn)
        self.assertEqual(5, option.followup_captures)
        self.assertEqual(route.tileList, option.tileList)
        self.assertEqual(route.tileSet, option.tileSet)
        self.assertIs(route.tileList[0], option.start.tile)
        self.assertIs(route.tileList[-1], option.tail.tile)

        firstMove = option.get_first_move()
        self.assertIsNotNone(firstMove)
        self.assertEqual((0, 0), (firstMove.source.x, firstMove.source.y))
        self.assertEqual((1, 0), (firstMove.dest.x, firstMove.dest.y))

        clone = option.clone()
        self.assertIsNot(option.path, clone.path)
        self.assertEqual(option.length, clone.length)
        self.assertEqual(option.econValue, clone.econValue)
        self.assertEqual(option.launch_turn, clone.launch_turn)
        clone.pop_first_move()
        self.assertEqual(route.length, option.path.length)

        text = str(option)
        self.assertIn('Launch(', text)
        self.assertIn('+5 projected', text)
        self.assertIn('start@42', text)

    def test_launch_plan_option_pop_first_move_decays_value_without_inventing_moves(self) -> None:
        """Popping a concrete hop shrinks econValue proportionally; followups never materialize."""
        route = self._launch_route()
        option = LaunchPlanOption(route, 4, 42, 12.0)
        moveCountBefore = len(option.get_move_list())
        lengthBefore = route.length

        popped = option.pop_first_move()
        self.assertIsNotNone(popped)
        # econValue decays by econValue/length each pop; recompute exactly.
        expected = 12.0 - 12.0 / (lengthBefore + 4)
        self.assertAlmostEqual(expected, option.econValue, places=6)
        # The move list shrinks by exactly the concrete hop; the +4 projected
        # captures are never emitted as moves.
        self.assertEqual(moveCountBefore - 1, len(option.get_move_list()))

    def test_get_launch_plan_options_values_n_zero_through_max_captures(self) -> None:
        """Every N in 0..min(remaining capacity, post-route army // 2) gets a variant."""
        route = self._launch_route()
        bot = self._fake_bot(80, route)

        with patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True):
            options = BotExpansionOps.get_launch_plan_options(bot, set(), 30)

        self.assertGreater(len(options), 0)
        remainingTurns = self.map.remainingCycleTurns
        concretePath = options[0].path
        turnLimitedMaxCaptures = remainingTurns - concretePath.length
        maxCaptures = min(turnLimitedMaxCaptures, int(concretePath.value) // 2)
        # This fixture's 23-army post-route surplus intentionally engages the
        # army//2 projection cap before the 17-turn round capacity cap.
        self.assertLess(maxCaptures, turnLimitedMaxCaptures)
        self.assertEqual(maxCaptures + 1, len(options))

        cityTile = self.map.At(2, 1)
        baseEcon = options[0].econValue
        for n, option in enumerate(options):
            self.assertIsInstance(option, LaunchPlanOption)
            self.assertEqual(n, option.followup_captures)
            self.assertEqual(concretePath.length + n, option.length)
            self.assertAlmostEqual(baseEcon + n * ITERATIVE_EXPANSION_EN_CAP_VAL, option.econValue, places=6)
            self.assertEqual(options[0].launch_turn, option.launch_turn)
            self.assertEqual(route.tileList, option.tileList)

        # Route ends on the enemy city: flat goal bonus is (maxCaptures // 4).
        expectedCityBonus = float(maxCaptures // 4)
        self.assertAlmostEqual(3.05 + expectedCityBonus, baseEcon, places=6)

        # The eval line must report truthful denominators: N=0 over the concrete
        # path length only, N=max over concrete+followup (== remainingTurns here),
        # with cityBonus formatted exactly like production.
        maxLength = concretePath.length + maxCaptures
        maxValue = baseEcon + maxCaptures * ITERATIVE_EXPANSION_EN_CAP_VAL
        expectedEvalLine = (
            f'EXP LAUNCH EVAL {concretePath.start.tile}->{concretePath.tail.tile} '
            f't{options[0].launch_turn} '
            f'N=0 {baseEcon:.2f}v/{concretePath.length}t ({baseEcon / concretePath.length:.2f}v/t) '
            f'N={maxCaptures} {maxValue:.2f}v/{maxLength}t ({maxValue / maxLength:.2f}v/t) '
            f'cityBonus={expectedCityBonus:.2f}')
        evalLines = [line for line in bot.viewInfo.lines if line.startswith('EXP LAUNCH EVAL')]
        self.assertEqual(1, len(evalLines))
        self.assertEqual(expectedEvalLine, evalLines[0])

    def test_get_launch_plan_options_defers_launch_turn_until_launch_timing(self) -> None:
        """launch_turn lands on the next in-cycle launchTiming turn, not the current turn."""
        route = self._launch_route()
        # turn 70 -> cycle turn 20, launchTiming 30 -> launch_turn 80.
        bot = self._fake_bot(70, route)

        with patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True):
            options = BotExpansionOps.get_launch_plan_options(bot, set(), 30)

        self.assertGreater(len(options), 0)
        for option in options:
            self.assertEqual(80, option.launch_turn)

    def test_get_launch_plan_options_scales_city_bonus_by_loop_exploitability(self) -> None:
        """Enemy-city goal bonus multiplies by the enemy-general-anchored loop factor."""
        route = self._launch_route()
        cityTile = self.map.At(2, 1)
        fakeScore = SimpleNamespace(loop_exploitability=100)
        bot = self._fake_bot(
            80, route,
            enemy_city_scores={cityTile: fakeScore},
            loop_factor=2.0)

        with patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True):
            options = BotExpansionOps.get_launch_plan_options(bot, set(), 30)

        self.assertGreater(len(options), 0)
        remainingTurns = self.map.remainingCycleTurns
        maxCaptures = min(remainingTurns - options[0].path.length, int(options[0].path.value) // 2)
        flatBonus = float(maxCaptures // 4)
        # 3.05 base econ + 2x-scaled city bonus.
        self.assertAlmostEqual(3.05 + flatBonus * 2.0, options[0].econValue, places=6)

    def test_find_optimal_expansion_skips_deferred_launch_but_keeps_it_in_bundle(self) -> None:
        """A launch_turn > map.turn option is not executable but remains in maxPaths."""
        route = self._launch_route()
        deferred = LaunchPlanOption(route.clone(), 3, self.map.turn + 10, 50.0)
        readyPath = Path()
        readyPath.add_next(self.map.At(1, 1))
        readyPath.add_next(self.map.At(2, 1))

        result = find_optimal_expansion_path_to_move_first(
            self.map,
            [deferred, readyPath],
            set(),
            set(),
            postPathEvalFunction=lambda p, neg: p.econValue,
            remainingTurns=20,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=MapMatrix(self.map, -1))

        self.assertIs(readyPath, result)

        # Sole deferred launch: nothing executable -> None, caller keeps bundle.
        result = find_optimal_expansion_path_to_move_first(
            self.map,
            [deferred],
            set(),
            set(),
            postPathEvalFunction=lambda p, neg: p.econValue,
            remainingTurns=20,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=MapMatrix(self.map, -1))
        self.assertIsNone(result)

    def test_deferred_launch_candidates_only_consume_post_launch_capacity(self) -> None:
        """A deferred launch fits only the cycle turns after its launch_turn.

        FlowExpansion._convert_additional_options_to_external must keep deferred
        LaunchPlanOption candidates whose projected work fits in
        remainingCycleTurns - (launch_turn - map.turn), prune ones that cannot,
        and leave pre-launch slack for compatible plans in the same solve.
        """
        # turn 75 -> cycle turn 25 -> 25 cycle turns remain; launch_turn 80
        # leaves only turns 80..99 = 20 post-launch turns of capacity.
        self.map.turn = 75
        expander = ArmyFlowExpanderV2(self.map)
        route = self._launch_route()

        def launch_option(total_length: int, econ: float) -> LaunchPlanOption:
            # route.length == 3; followup_captures pads to the requested total.
            return LaunchPlanOption(
                route.clone(), total_length - route.length, 80, econ)

        options = [
            launch_option(19, 50.0),
            launch_option(20, 60.0),
            launch_option(21, 70.0),
        ]
        for option in options:
            self.assertEqual(option.path.length + option.followup_captures, option.length)

        external_options = expander._convert_additional_options_to_external(
            options, turns=self.map.remainingCycleTurns)

        # 19 and 20 fit the 20 post-launch turns; 21 cannot and is pruned as
        # infeasible rather than merely deferred.
        self.assertEqual([19, 20], sorted(e.turns for e in external_options))
        self.assertEqual([50.0, 60.0], sorted(e.plan.econValue for e in external_options))

        # Neither converted candidate is executable before its launch_turn:
        # the ranking gate still skips both, so the bundle yields no move yet
        # the externals remain available to the solve for post-launch capacity.
        result = find_optimal_expansion_path_to_move_first(
            self.map,
            [e.plan for e in external_options],
            set(),
            set(),
            postPathEvalFunction=lambda p, neg: p.econValue,
            remainingTurns=self.map.remainingCycleTurns,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=MapMatrix(self.map, -1))
        self.assertIsNone(result)

    def test_find_optimal_expansion_executes_ready_launch_when_it_wins(self) -> None:
        """A launch whose launch_turn <= map.turn competes on econ/turns like any option."""
        route = self._launch_route()
        ready = LaunchPlanOption(route.clone(), 2, self.map.turn, 100.0)
        # A genuinely weak alternative: friendly-only tiles, no captures, vt ~ 0.
        weakPath = Path()
        weakPath.add_next(self.map.At(1, 0))
        weakPath.add_next(self.map.At(2, 0))

        result = find_optimal_expansion_path_to_move_first(
            self.map,
            [weakPath, ready],
            set(),
            set(),
            postPathEvalFunction=lambda p, neg: p.econValue,
            remainingTurns=20,
            searchingPlayer=0,
            friendlyPlayers=[0],
            territoryMap=MapMatrix(self.map, -1))

        self.assertIs(ready, result)

    def test_city_analyzer_loop_factor_requires_matching_enemy_general_anchor(self) -> None:
        """get_enemy_city_loop_factor returns the cached factor only for the expected anchor."""
        analyzer = CityAnalyzer(self.map, self.general)
        cityTile = self.map.At(2, 1)
        otherGeneral = self.map.At(0, 2)

        # No key / no score -> neutral 1.0.
        self.assertEqual(1.0, analyzer.get_enemy_city_loop_factor(cityTile, self.enemyGeneral))

        analyzer._enemy_loop_cache_key = self.enemyGeneral.tile_index
        analyzer.enemy_city_scores[cityTile] = SimpleNamespace(loop_exploitability_factor=2.5)
        self.assertEqual(2.5, analyzer.get_enemy_city_loop_factor(cityTile, self.enemyGeneral))

        # Wrong anchor or missing score -> 1.0 (cache is gen-scoped).
        self.assertEqual(1.0, analyzer.get_enemy_city_loop_factor(cityTile, otherGeneral))
        self.assertEqual(1.0, analyzer.get_enemy_city_loop_factor(self.map.At(0, 1), self.enemyGeneral))

    def test_fog_intercept_launch_options_compare_contacts_and_fallback_stages(self) -> None:
        """Size contacts independently and only stage when the gather meaningfully helps."""
        mapText = """|    |    |    |    |    |    |    |    |
a8   a9   a4   a4   aC4  b5   b8   bG50
a8   a4   aG60 a7   a4   b3   b8   b12
||
player_index=0"""
        fogMap, general, _ = self.load_map_and_generals_from_string(mapText, 125)
        attackPath = Path()
        for coord in ((7, 0), (6, 0), (5, 0), (4, 0), (3, 0), (2, 0), (2, 1)):
            attackPath.add_next(fogMap.At(*coord))
        attackPath.tileList[0].visible = False
        territoryMap = MapMatrix(fogMap, -1)
        territoryMap[fogMap.At(5, 0)] = 0
        lines: list[str] = []

        def fake_bot(risk_offset: int) -> SimpleNamespace:
            tracker = SimpleNamespace(
                did_player_already_attack_this_round=lambda p: False,
                get_current_cycle_stats_by_player=lambda p: SimpleNamespace(moves_spent_gathering_fog_tiles=4),
                get_predicted_attack_turn_by_dist_to_fog=lambda p, distance: 8,
                get_approximate_fog_army_risk=lambda p, inTurns: risk_offset + inTurns)
            perf_timer = PerformanceTimer()
            perf_timer.begin_move(fogMap.turn)
            return SimpleNamespace(
                _map=fogMap,
                enemy_attack_path=attackPath,
                targetPlayer=1,
                flanking=False,
                defend_economy=False,
                curPath=None,
                lastTargetAttackTurn=0,
                fog_launch_deadline=None,
                opponent_tracker=tracker,
                general=general,
                territories=SimpleNamespace(territoryMap=territoryMap),
                timings=Timings(50, 0, 15, 15, 0, 150, False),
                gather_use_pcst=False,
                gather_use_max_set=True,
                info_render_gather_values=False,
                likely_kill_push=False,
                expansion_plan=None,
                offense_micro_results={},
                last_leaf_gather_move=None,
                player=fogMap.players[general.player],
                perf_timer=perf_timer,
                board_analysis=SimpleNamespace(shortest_path_distances=MapMatrix(fogMap, 0)),
                _expansion_value_matrix=MapMatrix(fogMap, 0.0),
                last_leaf_moves=[],
                cities_gathered_this_cycle=set(),
                info=lambda *args: None,
                viewInfo=SimpleNamespace(lines=lines, add_info_line=lines.append))

        with (patch.object(BotGatherOps, 'get_timing_gather_negatives_unioned', side_effect=lambda bot, negs: negs),
              patch.object(BotGatherOps, 'get_gather_tiebreak_matrix', return_value=MapMatrix(fogMap, 0.0)),
              patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True)):
            options = BotExpansionOps.get_fog_intercept_launch_options(fake_bot(20), set(), 25)

        self.assertGreater(len(options), 0)
        self.assertTrue(all(isinstance(option, FogInterceptLaunchOption) for option in options))
        self.assertGreater(len({option.contact.turn for option in options}), 1)
        self.assertGreater(len({option.contact.enemy_army for option in options}), 1)
        for option in options:
            self.assertGreater(option.path.value, option.contact.enemy_army)
            self.assertLess(125 + option.path.length, option.contact.turn)
        self.assertTrue(any(any(move.source is general for move in option.get_move_list()) for option in options),
                        'at least one funded route should use the general army')
        self.assertTrue(lines)
        self.assertTrue(all(len(line) < 70 for line in lines), lines)

        lines.clear()
        with (patch.object(BotGatherOps, 'get_timing_gather_negatives_unioned', side_effect=lambda bot, negs: negs),
              patch.object(BotGatherOps, 'get_gather_tiebreak_matrix', return_value=MapMatrix(fogMap, 0.0)),
              patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True)):
            fallbackBot = fake_bot(100)
            fallback = BotExpansionOps.get_fog_intercept_launch_options(fallbackBot, set(), 25)
            tooWeakToStage = BotExpansionOps.get_fog_intercept_launch_options(fake_bot(200), set(), 25)
            rally = fogMap.At(2, 0)
            reserved = {rally, fogMap.At(0, 0)}
            reservedStage = BotExpansionOps.get_fog_intercept_launch_options(fake_bot(20), reserved, 25)

        self.assertEqual([], tooWeakToStage, 'Do not stage when the gather cannot cover half the risk')
        self.assertEqual(1, len(fallback))
        self.assertEqual(0, fallback[0].contact.march_moves)
        self.assertTrue(all(len(line) < 70 for line in lines), lines)

        self.assertEqual(1, len(reservedStage), 'The reserved choke should still accept reinforcements')
        self.assertEqual(0, reservedStage[0].contact.march_moves)
        reservedMoves = reservedStage[0].get_move_list()
        self.assertIs(rally, reservedMoves[-1].dest)
        self.assertTrue(reserved.isdisjoint(move.source for move in reservedMoves))

        move = fallback[0].get_first_move()
        BotExpansionOps.commit_launch(fallbackBot, fallback[0], move)
        self.assertEqual([move], fallbackBot.last_leaf_moves)
        self.assertTrue(all(len(line) < 70 for line in lines), lines)

    def test_fog_contact_prices_blocked_damage_and_survivors_separately(self) -> None:
        """An invasion stopped at the contact can't price a sweep with spent army."""
        lane = (self.map.At(0, 1), self.map.At(1, 1), self.map.At(1, 0), self.map.At(0, 0))
        fight = FogAttackForecast(lane, 2, 0, 80, (10, 9, 7, 0))
        blocked, followups, captureValue = BotExpansionOps._price_fog_contact(
            self.map, fight, 2, 11, 81, self.general.player, self.enemyGeneral.player, 15, set())
        self.assertAlmostEqual(2.1, blocked)
        self.assertEqual((0, 0.0), (len(followups), captureValue))
        unopposed = FogAttackForecast(lane, 2, 0, 80, (0, 0, 0, 0))
        blocked, followups, captureValue = BotExpansionOps._price_fog_contact(
            self.map, unopposed, 2, 11, 81, self.general.player, self.enemyGeneral.player, 15, set())
        self.assertEqual((0.0, 2), (blocked, len(followups)))
        self.assertAlmostEqual(2 * ITERATIVE_EXPANSION_EN_CAP_VAL, captureValue)
        projected = FogInterceptLaunchOption(
            [Move(self.general, self.map.At(1, 0))], 80, captureValue,
            FogLaunchContact(82, 0, self.enemyGeneral.player, 1), 11, followups)
        self.assertTrue(all(tile in projected.tileSet for tile in followups))
        self.assertEqual(1, len(projected.get_move_list()))
        self.assertEqual(3, projected.length)

    def test_funded_fog_launch_competes_without_renewing_capture_slack(self) -> None:
        """A funded launch can go now; a later ETA can't make spent slack free again."""
        now = self.map.turn
        move = Move(self.map.At(0, 0), self.map.At(1, 0))
        contact = FogLaunchContact(now + 9, 10, self.enemyGeneral.player, 1)
        capture = Path()
        capture.add_next(self.map.At(2, 0))
        capture.add_next(self.map.At(3, 0))
        capture.econValue = 1.0

        def first(launch: FogInterceptLaunchOption) -> TilePlanInterface | None:
            return find_optimal_expansion_path_to_move_first(
                self.map, [capture, launch], set(), set(),
                postPathEvalFunction=lambda plan, _negs: plan.econValue,
                remainingTurns=20, searchingPlayer=self.general.player,
                friendlyPlayers=[self.general.player], territoryMap=MapMatrix(self.map, -1))

        valuable = FogInterceptLaunchOption([move], now, 2.1, contact, 20)
        self.assertIs(valuable, first(valuable))
        capture.econValue = 5.0
        self.assertIs(capture, first(valuable))
        noSlack = FogInterceptLaunchOption([move], now, 2.1, contact, 20, capture_cutoff=now + 1)
        self.assertIs(noSlack, first(noSlack))

    def test_fog_launch_commits_only_the_first_gather_branch(self) -> None:
        """An interleaved donor and the march remain open for the next solve."""
        board, general, _ = self.load_map_and_generals_from_string(
            '|    |    |    |    |\naG30 a4   a8   a2\na7   a5   a3   bG20\n||\nplayer_index=0', 125)
        moves = [Move(board.At(*source), board.At(*dest)) for source, dest in (
            ((0, 1), (1, 1)), ((3, 0), (2, 0)), ((1, 1), (2, 1)),
            ((2, 0), (2, 1)), ((2, 1), (3, 1)))]
        path = FogInterceptLaunchOption(moves, 125, 1.0, FogLaunchContact(140, 20, 1, 1), 30)
        lines: list[str] = []
        bot = SimpleNamespace(_map=board, general=general, curPath=None, expansion_plan=SimpleNamespace(includes_intercept=False),
                              last_leaf_moves=[], cities_gathered_this_cycle=set(),
                              viewInfo=SimpleNamespace(add_info_line=lines.append))
        self.assertIs(moves[0], BotExpansionOps.commit_launch(bot, path, moves[0]))
        self.assertIsInstance(bot.curPath, CommittedGatherBranch)
        self.assertEqual(((moves[0], moves[2]),), bot.curPath.flow_paths)
        self.assertEqual((False, None), BotPathingUtils.continue_cur_path(bot, None, {moves[2].dest}))
        self.assertIsNone(bot.curPath)
