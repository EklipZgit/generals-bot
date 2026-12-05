import typing
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL
from BehaviorAlgorithms.LaunchPlanOption import LaunchPlanOption
from BotModules.BotExpansionOps import BotExpansionOps
from BotModules.BotPathingUtils import BotPathingUtils
from CityAnalyzer import CityAnalyzer
from Directives import Timings
from ExpandUtils import find_optimal_expansion_path_to_move_first
from MapMatrix import MapMatrix
from Path import Path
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
        """Every N in 0..(remainingCycleTurns-path.length) gets a LaunchPlanOption variant."""
        route = self._launch_route()
        bot = self._fake_bot(80, route)

        with patch.object(BotPathingUtils, 'is_move_safe_valid', return_value=True):
            options = BotExpansionOps.get_launch_plan_options(bot, set(), 30)

        self.assertGreater(len(options), 0)
        remainingTurns = self.map.remainingCycleTurns
        concretePath = options[0].path
        maxCaptures = remainingTurns - concretePath.length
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
        maxCaptures = remainingTurns - options[0].path.length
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
