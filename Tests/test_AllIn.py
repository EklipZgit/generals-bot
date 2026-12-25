import io
import random
import re
import sys
import time
import typing
from dataclasses import dataclass
from pathlib import Path as OutputPath
from unittest.mock import Mock, patch

import DebugHelper
import Gather
import SearchUtils
import logbook
from BoardAnalyzer import BoardAnalyzer
from Gather.GatherCapturePlan import GatherCapturePlan
from BotModules.BotCombatOps import BotCombatOps
from BotModules.BotRendering import BotRendering
from BotModules.BotStealthAllIn import BotStealthAllIn, StealthAllInState, StealthWrpJob
from BotModules.BotStateQueries import BotStateQueries
from CityAnalyzer import CityAnalyzer
from Directives import Timings
from MapMatrix import MapMatrix
from Models import Move
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from Strategy.OpponentTracker import OpponentTracker
from Strategy.WinConditionAnalyzer import WinCondition, WinConditionAnalyzer
from StrategyModels import ExpansionPotential
from Territory import TerritoryClassifier
from TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import TILE_EMPTY, Tile
from bot_ek0x45 import EklipZBot


# Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
# restore map-order state after pinning the imported continuation's randomized adjacency order.
def _restore_map_randomization(value: bool) -> None:
    """Restore the process-wide map randomization setting."""
    MapBase.DO_NOT_RANDOMIZE = value


@dataclass(slots=True, frozen=True)
class SurrenderScoreSnapshot:
    turn: int
    friendly_tiles: int
    friendly_score: int
    friendly_cities: int
    enemy_tiles: int
    enemy_score: int
    enemy_cities: int


class AllInSurrenderTests(TestBase):
    __slots__ = ()

    def _create_bot(self, snapshot: SurrenderScoreSnapshot, projected_loss_active: bool = True) -> tuple[EklipZBot, Mock]:
        """Build real bot analyzers with scoreboard inputs isolated from the reported _VgTOLX7A game."""
        map_data = (
            '|   |   |\n'
            'aG18bG6 \n'
            '|   |   |\n'
            f'turn={snapshot.turn}\n'
            'player_index=0\n'
            f'aTiles={snapshot.friendly_tiles}\n'
            f'aScore={snapshot.friendly_score}\n'
            f'aStandingArmy={snapshot.friendly_score - snapshot.friendly_tiles}\n'
            f'aCityCount={snapshot.friendly_cities}\n'
            f'bTiles={snapshot.enemy_tiles}\n'
            f'bScore={snapshot.enemy_score}\n'
            f'bStandingArmy={snapshot.enemy_score - snapshot.enemy_tiles}\n'
            f'bCityCount={snapshot.enemy_cities}\n')
        game_map, general = self.load_map_and_general_from_string(map_data, turn=snapshot.turn, player_index=0)
        bot = EklipZBot()
        bot._map = game_map
        bot.general = general
        bot.targetPlayer = 1
        bot.is_all_in_losing = True
        bot.all_in_losing_counter = 51
        bot.timings = Timings(50, 0, 24, 32, 0, snapshot.turn, False)
        bot.cityAnalyzer = CityAnalyzer(game_map, general)
        bot.opponent_tracker = OpponentTracker(game_map)
        bot.territories = TerritoryClassifier(game_map)
        bot.board_analysis = BoardAnalyzer(game_map, general, None)
        bot.win_condition_analyzer = WinConditionAnalyzer(
            game_map,
            bot.opponent_tracker,
            bot.cityAnalyzer,
            bot.territories,
            bot.board_analysis)
        bot.win_condition_analyzer.projected_loss_all_in_active = projected_loss_active
        bot._afk_players = []
        surrender = Mock(name='surrender')
        bot.surrender_func = surrender
        return bot, surrender

    def _assert_surrenders(self, snapshot: SurrenderScoreSnapshot, projected_loss_active: bool = True) -> None:
        """Assert hopeless endgames submit surrender without sleeping or contacting a game server."""
        bot, surrender = self._create_bot(snapshot, projected_loss_active)
        friendly = bot._map.get_team_stats(0)
        enemy = bot._map.get_team_stats(1)
        self.assertGreater(enemy.tileCount + 35 * enemy.cityCount, friendly.tileCount * 1.5 + 5 + 35 * friendly.cityCount)
        self.assertGreater(enemy.score, friendly.score * 1.6 + 5)
        with patch('BotModules.BotCombatOps.time.sleep'), patch('BotModules.BotCombatOps.BotComms.send_all_chat_communication') as chat:
            self.assertTrue(BotCombatOps.check_should_be_all_in_losing(bot))
        surrender.assert_called_once_with()
        chat.assert_called_once_with(bot, 'gg')
        self.assertEqual(1, bot.giving_up_counter)
        self.assertTrue(bot._map.complete)
        self.assertFalse(bot._map.result)

    def test_should_surrender_when_projected_loss_active_at_turn_448(self) -> None:
        """Surrender at the first reported-game turn meeting both existing surrender thresholds."""
        self._assert_surrenders(SurrenderScoreSnapshot(448, 66, 121, 2, 106, 227, 2))

    def test_should_surrender_when_projected_loss_active_at_turn_500(self) -> None:
        """Surrender at the turn called out in the reported game."""
        self._assert_surrenders(SurrenderScoreSnapshot(500, 57, 160, 2, 118, 371, 2))

    def test_should_surrender_when_projected_loss_active_at_turn_818(self) -> None:
        """Surrender when the bot has first been confined to its general tile."""
        self._assert_surrenders(SurrenderScoreSnapshot(818, 1, 2, 1, 188, 927, 3))

    def test_should_surrender_when_projected_loss_active_at_turn_1100(self) -> None:
        """Surrender even after projected-loss mode has persisted for hundreds of turns."""
        self._assert_surrenders(SurrenderScoreSnapshot(1100, 1, 144, 1, 193, 2522, 4))

    def test_should_surrender_without_projected_loss_mode(self) -> None:
        """Keep the existing non-projected-loss surrender behavior unchanged."""
        self._assert_surrenders(SurrenderScoreSnapshot(500, 57, 160, 2, 118, 371, 2), projected_loss_active=False)

    def test_should_preserve_projected_loss_all_in_when_not_losing_enough_to_surrender(self) -> None:
        """Do not clear projected-loss all-in state, counters, or plans through legacy score checks."""
        bot, surrender = self._create_bot(SurrenderScoreSnapshot(300, 69, 302, 2, 84, 342, 2))
        bot.is_all_in_losing = False
        bot.all_in_losing_counter = 0
        bot.giving_up_counter = 3
        plan = ExpansionPotential(1, 0, 1, None, [], 1.0, bot._map.turn)
        bot.expansion_plan = plan
        bot.enemy_expansion_plan = plan
        with patch('BotModules.BotCombatOps.time.sleep') as sleep, patch('BotModules.BotCombatOps.BotComms.send_all_chat_communication') as chat:
            self.assertTrue(BotCombatOps.check_should_be_all_in_losing(bot))
        self.assertTrue(bot.is_all_in_losing)
        self.assertTrue(bot.win_condition_analyzer.projected_loss_all_in_active)
        self.assertEqual(51, bot.all_in_losing_counter)
        self.assertEqual(0, bot.giving_up_counter)
        self.assertIs(plan, bot.expansion_plan)
        self.assertIs(plan, bot.enemy_expansion_plan)
        surrender.assert_not_called()
        chat.assert_not_called()
        sleep.assert_not_called()
        self.assertFalse(bot._map.complete)

    def test_should_not_complete_simulated_map_without_surrender_callback(self) -> None:
        """A hopeless simulated game must not be completed when no real surrender callback exists."""
        bot, surrender = self._create_bot(SurrenderScoreSnapshot(1100, 1, 144, 1, 193, 2522, 4))
        bot.surrender_func = None
        with patch('BotModules.BotCombatOps.time.sleep'), patch('BotModules.BotCombatOps.BotComms.send_all_chat_communication'):
            self.assertTrue(BotCombatOps.check_should_be_all_in_losing(bot))
        self.assertEqual(1, bot.giving_up_counter)
        self.assertFalse(bot._map.complete)

    def test_should_not_surrender_in_non_endgame_ffa(self) -> None:
        """Preserve the existing endgame gate even while projected-loss all-in is active."""
        bot, surrender = self._create_bot(SurrenderScoreSnapshot(500, 57, 160, 2, 118, 371, 2))
        bot._map.remainingPlayers = 4
        with patch('BotModules.BotCombatOps.time.sleep') as sleep, patch('BotModules.BotCombatOps.BotComms.send_all_chat_communication') as chat:
            self.assertTrue(BotCombatOps.check_should_be_all_in_losing(bot))
        surrender.assert_not_called()
        chat.assert_not_called()
        sleep.assert_not_called()
        self.assertFalse(bot._map.complete)


class AllInTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_gather_values = True
        # bot.gather_use_pcst = True
        # bot.info_render_centrality_distances = True

        return bot

    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
    # verify the imported-turn gather, route commitment, and enemy-general reveal end-to-end.
    def test_should_stealth_flank_all_in_when_enemy_general_unknown(self) -> None:
        """Execute the unknown-general losing all-in through its stealth WRP route."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = (
            "GameContinuationEntries/"
            "should_stealth_flank_all_in_when_enemy_general_unknown___"
            "0ES5f2iai---1--427.txtmap")
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile,
            427,
            fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(
            mapFile,
            respect_undiscovered=True,
            turn=427)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map,
            player_with_viewer=general.player,
            playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, "None")
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.enable_stealth_all_in = True
        playerMap = simHost.get_player_map(general.player)
        self.assertTrue(bot.is_all_in_losing)
        self.assertFalse(bot.targetPlayerExpectedGeneralLocation.isGeneral)

        self.begin_capturing_logging()
        logOutput = io.StringIO()
        logHandler = logbook.StreamHandler(logOutput, level=logbook.INFO)
        logHandler.push_application()
        stealthLogPath = OutputPath(
            r"C:\cascade-debug-output\generals-bot\stealth_allin_test_logs.txt")
        # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
        # this test drives simHost.execute_turn directly, which never passes through
        # GameSimulatorHost.run_sim - the only place that used to create the viewer.
        # Without this, debugMode=True still renders nothing because botHost._viewer
        # stays None and every send_update_to_viewer site silently no-ops.
        if debugMode and not self.GLOBAL_BYPASS_RENDERING:
            simHost.start_viewers()
        committedRoute: Path | None = None
        committedRouteTiles: list[Tile] = []
        committedRouteTargetIndexes: list[int] = []
        routeWasCommitted = False
        visibleGatherMoves: list[str] = []
        routeMoveKinds: list[str] = []
        resumeRouteGeneration: int | None = None
        try:
            for turn_index in range(60):
                decisionTurn = bot._map.turn
                stateBefore = bot.stealth_all_in
                previousFallbackCount = (
                    stateBefore.used_normal_gather_fallback_turns
                    if stateBefore is not None
                    else 0)
                expectedMove: Move | None = None
                if stateBefore is not None and stateBefore.committed_route is not None:
                    if committedRoute is None:
                        committedRoute = stateBefore.committed_route
                        # the committed Path consumes itself via remove_start() during
                        # execution, so snapshot its tiles + WRP targets at commit for the
                        # post-loop reveal-order assertions.
                        committedRouteTiles = list(committedRoute.tileList)
                        committedRouteTargetIndexes = (
                            list(stateBefore.wrp_job.target_tile_indexes)
                            if stateBefore.wrp_job is not None
                            else [])
                        routeWasCommitted = True
                    else:
                        self.assertIs(committedRoute, stateBefore.committed_route)
                    if resumeRouteGeneration is not None:
                        self.assertEqual(
                            resumeRouteGeneration,
                            stateBefore.generation)
                        resumeRouteGeneration = None
                    expectedMove = stateBefore.committed_route.get_first_move()

                playerMoves = simHost.sim.players[general.player].move_history
                previousMoveCount = len(playerMoves)
                simHost.execute_turn(
                    run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING,
                    turn_time=0.25)
                actualMove = (
                    playerMoves[-1]
                    if len(playerMoves) > previousMoveCount
                    else None)
                stateAfter = bot.stealth_all_in

                if turn_index == 0:
                    if stateAfter is None:
                        self.fail(
                            f"STEALTH_ALLIN state was not created on turn 427; "
                            f"losing={bot.is_all_in_losing} "
                            f"generalKnown={bot.targetPlayerExpectedGeneralLocation.isGeneral}; "
                            f"logs={logOutput.getvalue()}")
                    enemyVision = BotStealthAllIn.build_enemy_vision_matrix(bot)
                    for tile in stateAfter.flank_path.tileList:
                        self.assertFalse(enemyVision.raw[tile.tile_index])
                if stateAfter is not None and stateAfter.committed_route is None:
                    if actualMove is not None:
                        sourceOnTrueMap = simHost.sim.sim_map.tiles_by_index[
                            actualMove.source.tile_index]
                        if any(
                            adjacent.player == enemyGeneral.player
                            for adjacent in sourceOnTrueMap.adjacents
                        ):
                            sourceOnBotMap = bot._map.tiles_by_index[
                                actualMove.source.tile_index]
                            botVisible = (
                                bot._map.is_tile_enemy(sourceOnBotMap)
                                or any(
                                    bot._map.is_tile_enemy(adjacent)
                                    for adjacent in sourceOnBotMap.adjacents))
                            usedFallback = (
                                stateAfter.used_normal_gather_fallback_turns
                                > previousFallbackCount)
                            visibleGatherMoves.append(
                                f"t{simHost.sim.turn} {actualMove} "
                                f"botVisible={botVisible} usedFallback={usedFallback}")

                interrupt = bot.last_stealth_route_defense_interrupt
                if (stateBefore is not None
                        and stateBefore.committed_route is not None):
                    route_active, resume_route = self._verify_committed_route_step(
                        bot,
                        stateBefore,
                        stateAfter,
                        stateBefore.committed_route,
                        expectedMove,
                        actualMove,
                        decisionTurn,
                        routeMoveKinds)
                    if resume_route:
                        resumeRouteGeneration = stateBefore.generation
                    if not route_active:
                        committedRoute = None
                elif (stateAfter is not None
                        and stateAfter.committed_route is not None):
                    routeWasCommitted = True
                    committedRoute = stateAfter.committed_route
                    committedRouteTiles = list(committedRoute.tileList)
                    committedRouteTargetIndexes = (
                        list(stateAfter.wrp_job.target_tile_indexes)
                        if stateAfter.wrp_job is not None
                        else [])
                    interruptThisTurn = (
                        interrupt is not None
                        and interrupt.turn == decisionTurn)
                    if interruptThisTurn:
                        if interrupt is None:
                            raise AssertionError("Missing route defense interrupt")
                        self.assertIsNotNone(actualMove)
                        if actualMove is not None:
                            self.assertEqual(
                                self._move_signature(interrupt.move),
                                self._move_signature(actualMove))
                        routeMoveKinds.append("defense_interrupt")
                        if not interrupt.aborted_route:
                            resumeRouteGeneration = stateAfter.generation
                    else:
                        expectedMove = stateAfter.last_route_move
                        if expectedMove is not None:
                            self.assertIsNotNone(actualMove)
                            self.assertEqual(
                                self._move_signature(expectedMove),
                                self._move_signature(actualMove))
                            routeMoveKinds.append("route")
                elif (interrupt is not None
                        and interrupt.turn == decisionTurn):
                    routeWasCommitted = True
                    self.assertIsNotNone(actualMove)
                    if actualMove is not None:
                        self.assertEqual(
                            self._move_signature(interrupt.move),
                            self._move_signature(actualMove))
                    routeMoveKinds.append("defense_interrupt")
                    if turn_index == 0:
                        self.assertEqual(
                            startArmyTile.tile_index,
                            interrupt.launch_tile_index)

                if (bot.targetPlayerExpectedGeneralLocation.isGeneral
                        or playerMap.generals[enemyGeneral.player] is not None):
                    break
        finally:
            logHandler.pop_application()
            # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
            # retain structured stealth decisions outside the repo for diagnosis and handoff evidence.
            stealthLogPath.write_text(
                "\n".join(
                    line for line in logOutput.getvalue().splitlines()
                    if "STEALTH_ALLIN_" in line),
                encoding="utf-8")

        abortReasons = re.findall(
            r"STEALTH_ALLIN_ABORT .*?reason=([a-z_]+)",
            logOutput.getvalue())
        gatherLogLines = [
            line for line in logOutput.getvalue().splitlines()
            if "STEALTH_ALLIN_GATHER" in line]
        for reason in abortReasons:
            self.assertTrue(
                reason == "general_known"
                or reason.startswith("broken_")
                or reason == "route_complete"
                or reason == "cannot_kill",
                f"unexpected stealth route abort reason: {reason}")
        self.assertTrue(routeWasCommitted, "the stealth WRP route was never committed")
        self.assertIn("route", routeMoveKinds)
        # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
        # the committed route must dive the likely-general candidates before sweeping cheap
        # dead-ED tiles. Split the WRP targets into emergence tiers and require the first
        # top-tier reveal to precede the first low-tier reveal - under the old unweighted WRP
        # ordering the route marched the top edge and only reached the 25-ED cluster at step 44.
        if committedRouteTargetIndexes and committedRouteTiles:
            target_indexes = set(committedRouteTargetIndexes)
            reveal_steps: dict[int, int] = {}
            for step_index, route_tile in enumerate(committedRouteTiles):
                for adjacent in route_tile.adjacents:
                    if (adjacent.tile_index in target_indexes
                            and adjacent.tile_index not in reveal_steps):
                        reveal_steps[adjacent.tile_index] = step_index
                if (route_tile.tile_index in target_indexes
                        and route_tile.tile_index not in reveal_steps):
                    reveal_steps[route_tile.tile_index] = step_index
            emergence = {
                tile_index: bot.armyTracker.get_tile_emergence_for_player(
                    bot._map.tiles_by_index[tile_index],
                    enemyGeneral.player)
                for tile_index in committedRouteTargetIndexes}
            max_emergence = max(emergence.values())
            top_tier_steps = [
                reveal_steps[tile_index]
                for tile_index in committedRouteTargetIndexes
                if tile_index in reveal_steps
                and emergence[tile_index] >= max_emergence * 0.75]
            self.assertGreaterEqual(
                len(top_tier_steps),
                3,
                f"committed route only reached {len(top_tier_steps)} "
                f"high-ED general candidates")
            # the first high-ED tile must be revealed before the route has revealed half of
            # everything it will reveal; brushing a low-ED tile en route to the cluster is
            # fine, but sweeping most of the dead-ED board first (the old bug: first top-tier
            # reveal at step 44 of 48, ~94% of reveals in) is not.
            first_top_tier_step = min(top_tier_steps)
            revealed_before_first_top = sum(
                1 for step in reveal_steps.values()
                if step < first_top_tier_step)
            self.assertLessEqual(
                revealed_before_first_top,
                len(reveal_steps) // 2,
                f"route revealed {revealed_before_first_top} of {len(reveal_steps)} "
                f"candidates before touching the high-ED cluster "
                f"(first top-tier reveal at step {first_top_tier_step})")
        self.assertLessEqual(
            len(visibleGatherMoves),
            2,
            f"true-enemy-visible gather moves: {visibleGatherMoves}; "
            f"gather logs: {gatherLogLines}")
        self.assertTrue(
            bot.targetPlayerExpectedGeneralLocation.isGeneral
            or playerMap.generals[enemyGeneral.player] is not None,
            "the enemy general was not revealed by the end of the stealth route")
        self.assertNoFriendliesKilled(map, general)

    def _move_signature(self, move: Move) -> tuple[int, int, int, int, bool]:
        """Return stable coordinates and half-move state for route comparisons."""
        return (
            move.source.x,
            move.source.y,
            move.dest.x,
            move.dest.y,
            move.move_half)

    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown
    # and test_should_commit_wrp_hunt_when_enemy_cannot_defend: classify route versus defense steps.
    def _verify_committed_route_step(
        self,
        bot: EklipZBot,
        state_before: StealthAllInState,
        state_after: StealthAllInState | None,
        route: Path,
        expected_move: Move | None,
        actual_move: Move | None,
        decision_turn: int,
        move_kinds: list[str],
    ) -> tuple[bool, bool]:
        """Check a route step or a recorded BotDefense interruption."""
        if (expected_move is not None
                and actual_move is not None
                and self._move_signature(expected_move)
                == self._move_signature(actual_move)):
            move_kinds.append("route")
            if (state_after is not None
                    and state_after.committed_route is not None):
                self.assertIs(route, state_after.committed_route)
                self.assertIsNotNone(state_after.last_route_move)
                if state_after.last_route_move is not None:
                    self.assertEqual(
                        self._move_signature(expected_move),
                        self._move_signature(state_after.last_route_move))
                return True, False
            return False, False

        interrupt = bot.last_stealth_route_defense_interrupt
        if (interrupt is not None
                and interrupt.turn == decision_turn
                and interrupt.generation == state_before.generation):
            self.assertIsNotNone(actual_move)
            if actual_move is not None:
                self.assertEqual(
                    self._move_signature(interrupt.move),
                    self._move_signature(actual_move))
            move_kinds.append("defense_interrupt")
            if interrupt.aborted_route:
                self.assertTrue(
                    state_after is None
                    or state_after.committed_route is None)
                return False, False

            self.assertIsNotNone(state_after)
            self.assertIs(route, state_after.committed_route)
            self.assertEqual(
                state_before.last_route_move,
                state_after.last_route_move)
            return True, True

        if (expected_move is None
                or state_after is None
                or state_after.committed_route is None):
            move_kinds.append("route_abort_or_handoff")
            return False, False
        self.fail(
            f"committed route moved unexpectedly at turn {decision_turn}: "
            f"expected={expected_move}, actual={actual_move}")
        return False, False

    # Tests/test_AllIn.py::AllInTests.test_process_wrp_job_converts_tile_indexes:
    # run WRP in a spawned process and map its returned indexes to live-map tiles.
    def test_process_wrp_job_converts_tile_indexes(self) -> None:
        """Run a real process-backed WRP job and convert its result to live tiles."""
        # Tests/test_AllIn.py::AllInTests.test_process_wrp_job_converts_tile_indexes:
        # isolate map randomization so the process smoke test cannot perturb later simulator tests.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        map_data = (
            "|   |   |   |\n"
            "aG18a1  bG6 \n"
            "            \n"
            "|   |   |   |\n"
            "turn=427\n"
            "player_index=0\n"
            "aTiles=2\n"
            "aScore=19\n"
            "bTiles=1\n"
            "bScore=6\n")
        game_map, general = self.load_map_and_general_from_string(
            map_data,
            turn=427,
            player_index=0)
        bot = EklipZBot()
        bot._map = game_map
        bot.general = general
        bot.enable_stealth_all_in = True
        start_tile = game_map.GetTile(0, 0)
        destination_tile = game_map.GetTile(2, 0)
        blocked_tile = game_map.GetTile(1, 0)
        wrp_log_handler = logbook.StreamHandler(sys.stderr, level=logbook.INFO)
        wrp_log_handler.push_application()
        try:
            job = BotStealthAllIn.start_wrp_job(
                bot,
                start_tile,
                [destination_tile],
                17,
                1,
                blocked_tile_indexes=frozenset({blocked_tile.tile_index}))
            bot.stealth_hunt_job = job
            worker = bot.wrp_worker_process
            self.assertIsNotNone(worker)
            if worker is None:
                self.fail("live-mode WRP job did not create a worker process")
            self.addCleanup(worker.close)
            deadline = time.perf_counter() + 30.0
            while not job.done and time.perf_counter() < deadline:
                BotStealthAllIn.poll_wrp_worker_results(bot)
                if not job.done:
                    time.sleep(0.01)
            self.assertTrue(job.done, "process-backed WRP did not finish within 30 seconds")
            converted_path = BotStealthAllIn.convert_wrp_job_result(game_map, job)

            self.assertIsNotNone(job.duration_sec)
            logbook.info(
                f"STEALTH_ALLIN_TEST_WRP_PROCESS generation={job.generation} "
                f"durationSec={job.duration_sec:.6f} payloadBytes={job.payload_bytes}")
        finally:
            wrp_log_handler.pop_application()

        self.assertIsNotNone(converted_path)
        if converted_path is None:
            self.fail("process WRP result was not converted")
        self.assertGreater(converted_path.length, 0)
        self.assertNotIn(blocked_tile, converted_path.tileSet)
        self.assertIs(game_map.tiles_by_index[start_tile.tile_index],
                      converted_path.start.tile)
        for tile in converted_path.tileList:
            self.assertIs(game_map.tiles_by_index[tile.tile_index], tile)

    # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
    # exercise the non-losing unknown-general hunt from a reproducible live turn.
    def test_should_commit_wrp_hunt_when_enemy_cannot_defend(self) -> None:
        """Commit an undefendable WRP hunt and capture the unknown enemy general."""
        # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
        # restore shared RNG and map-randomization state before subsequent baseline tests run.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        random.seed(0)
        MapBase.DO_NOT_RANDOMIZE = False
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = (
            "GameContinuationEntries/"
            "should_commit_wrp_hunt_when_enemy_cannot_defend___"
            "lC_ghoQhY---0--534.txtmap")
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile,
            534,
            fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(
            mapFile,
            respect_undiscovered=True,
            turn=534)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map,
            player_with_viewer=general.player,
            playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, "None")
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.enable_stealth_all_in = True
        playerMap = simHost.get_player_map(general.player)
        armyTiles = [
            tile for tile in map.get_all_tiles()
            if tile.player == general.player
            and not tile.isGeneral
            and tile.army > 1]
        self.assertTrue(armyTiles, "the imported map has no movable army tile")
        startArmyTile = max(
            armyTiles,
            key=lambda tile: (tile.army, -tile.tile_index))
        self.assertFalse(bot.is_all_in_losing)
        self.assertFalse(bot.targetPlayerExpectedGeneralLocation.isGeneral)

        self.begin_capturing_logging()
        logOutput = io.StringIO()
        logHandler = logbook.StreamHandler(logOutput, level=logbook.INFO)
        logHandler.push_application()
        # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
        # this test drives simHost.execute_turn directly, which never passes through
        # GameSimulatorHost.run_sim - the only place that used to create the viewer.
        # Without this, debugMode=True still renders nothing because botHost._viewer
        # stays None and every send_update_to_viewer site silently no-ops.
        if debugMode and not self.GLOBAL_BYPASS_RENDERING:
            simHost.start_viewers()
        committedRoute: Path | None = None
        routeWasCommitted = False
        routeMoveKinds: list[str] = []
        resumeRouteGeneration: int | None = None
        commitTurnIndex: int | None = None
        winner: int | None = None
        try:
            for turnIndex in range(40):
                decisionTurn = bot._map.turn
                stateBefore = bot.stealth_all_in
                expectedMove: Move | None = None
                if stateBefore is not None and stateBefore.committed_route is not None:
                    self.assertIs(committedRoute, stateBefore.committed_route)
                    if resumeRouteGeneration is not None:
                        self.assertEqual(
                            resumeRouteGeneration,
                            stateBefore.generation)
                        resumeRouteGeneration = None
                    expectedMove = stateBefore.committed_route.get_first_move()

                moveHistory = simHost.sim.players[general.player].move_history
                previousMoveCount = len(moveHistory)
                winner = simHost.execute_turn(
                    run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING,
                    turn_time=0.25)
                actualMove = (
                    moveHistory[-1]
                    if len(moveHistory) > previousMoveCount
                    else None)
                stateAfter = bot.stealth_all_in
                interrupt = bot.last_stealth_route_defense_interrupt
                if (stateBefore is not None
                        and stateBefore.committed_route is not None):
                    routeActive, resumeRoute = self._verify_committed_route_step(
                        bot,
                        stateBefore,
                        stateAfter,
                        stateBefore.committed_route,
                        expectedMove,
                        actualMove,
                        decisionTurn,
                        routeMoveKinds)
                    if resumeRoute:
                        resumeRouteGeneration = stateBefore.generation
                    if not routeActive:
                        committedRoute = None
                elif (stateAfter is not None
                        and stateAfter.committed_route is not None):
                    routeWasCommitted = True
                    committedRoute = stateAfter.committed_route
                    if commitTurnIndex is None:
                        commitTurnIndex = turnIndex
                        self.assertEqual(
                            startArmyTile.tile_index,
                            stateAfter.launch_tile.tile_index)
                    interruptThisTurn = (
                        interrupt is not None
                        and interrupt.turn == decisionTurn)
                    if interruptThisTurn:
                        if interrupt is None:
                            raise AssertionError("Missing route defense interrupt")
                        self.assertIsNotNone(actualMove)
                        if actualMove is not None:
                            self.assertEqual(
                                self._move_signature(interrupt.move),
                                self._move_signature(actualMove))
                        routeMoveKinds.append("defense_interrupt")
                        if not interrupt.aborted_route:
                            resumeRouteGeneration = stateAfter.generation
                    else:
                        expectedMove = stateAfter.last_route_move
                        if expectedMove is not None:
                            self.assertIsNotNone(actualMove)
                            self.assertEqual(
                                self._move_signature(expectedMove),
                                self._move_signature(actualMove))
                            routeMoveKinds.append("route")
                elif (interrupt is not None
                        and interrupt.turn == decisionTurn):
                    routeWasCommitted = True
                    if commitTurnIndex is None:
                        commitTurnIndex = turnIndex
                        self.assertEqual(
                            startArmyTile.tile_index,
                            interrupt.launch_tile_index)
                    self.assertIsNotNone(actualMove)
                    if actualMove is not None:
                        self.assertEqual(
                            self._move_signature(interrupt.move),
                            self._move_signature(actualMove))
                    routeMoveKinds.append("defense_interrupt")

                if winner is not None:
                    break
                if turnIndex == 2 and not routeWasCommitted:
                    self.fail(
                        "undefendable WRP hunt was not committed within three turns")
        finally:
            logHandler.pop_application()
            OutputPath(
                r"C:\cascade-debug-output\generals-bot\stealth_hunt_test_logs.txt"
            ).write_text(
                "\n".join(
                    line for line in logOutput.getvalue().splitlines()
                    if "STEALTH_ALLIN_" in line),
                encoding="utf-8")

        abortReasons = re.findall(
            r"STEALTH_ALLIN_ABORT .*?reason=([a-z_]+)",
            logOutput.getvalue())
        for reason in abortReasons:
            self.assertTrue(
                reason == "general_known"
                or reason.startswith("broken_")
                or reason == "route_complete"
                or reason == "cannot_kill",
                f"unexpected stealth route abort reason: {reason}")
        self.assertTrue(routeWasCommitted, "the WRP hunt route was never committed")
        self.assertIn("route", routeMoveKinds)
        self.assertIsNotNone(commitTurnIndex)
        if commitTurnIndex is not None:
            self.assertLessEqual(commitTurnIndex, 2)
        self.assertIsNotNone(playerMap.generals[enemyGeneral.player])
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(general.player, winner)

    def test_should_execute_the_full_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_execute_the_full_all_in___ESW_l8ssb---1--358.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 358, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=358)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=75)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(general.player, winner)

    def test_should_not_make_unsafe_winning_all_in_plans(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # TODO should just keep some army near general? As much as 30 turn attack risk?
        #  Or, should make sure to launch attacks down the straight line path?
        mapFile = 'GameContinuationEntries/should_not_make_unsafe_winning_all_in_plans___f1tVhCbAr---1--458.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 458, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=458)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=55)
        self.assertNoFriendliesKilled(map, general)

    def test_should_stop_allinning_and_city_after_failed_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_stop_allinning_and_city_after_failed_attack___AANZekIm8---1--426.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 426, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,13->16,13')
        simHost.queue_player_moves_str(general.player, '16,14->16,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.is_all_in_army_advantage = True
        bot.is_all_in_losing = True
        bot.all_in_losing_counter = 136
        bot.all_in_army_advantage_counter = 23
        bot.all_in_army_advantage_cycle = 35
        bot.timings.launchTiming = 5
        bot.timings.splitTurns = 2
        bot.targetingArmy = bot.get_army_at(simHost.get_player_map(general.player).GetTile(9, 3))
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)
        self.assertFalse(bot.is_all_in_losing)
        self.assertEqual(0, bot.all_in_losing_counter)
        self.assertFalse(bot.is_all_in_army_advantage)
        self.assertFalse(bot.all_in_city_behind)

    def test_should_stop_allinning_and_city_after_failed_attack__long(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_stop_allinning_and_city_after_failed_attack___AANZekIm8---1--426.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 426, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,13->16,13')
        simHost.queue_player_moves_str(general.player, '16,14->16,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.is_all_in_army_advantage = True
        bot.is_all_in_losing = True
        bot.all_in_losing_counter = 136
        bot.all_in_army_advantage_counter = 23
        bot.all_in_army_advantage_cycle = 35
        bot.timings.launchTiming = 5
        bot.timings.splitTurns = 2
        bot.targetingArmy = bot.get_army_at(simHost.get_player_map(general.player).GetTile(9, 3))
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertNoFriendliesKilled(map, general)
        self.assertFalse(bot.is_all_in_losing)
        self.assertEqual(0, bot.all_in_losing_counter)
        self.assertFalse(bot.is_all_in_army_advantage)
        self.assertFalse(bot.all_in_city_behind)

        self.assertOwnedXY(2, 17)

    def test_should_stop_allinning_and_city_after_failed_attack__no_flags_450_repro(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_stop_allinning_and_city_after_failed_attack___AANZekIm8---1--426.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 426, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        self.begin_capturing_logging()
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,13->16,13')
        simHost.queue_player_moves_str(general.player, '16,14->16,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.is_all_in_army_advantage = True
        bot.targetingArmy = bot.get_army_at(simHost.get_player_map(general.player).GetTile(9, 3))
        playerMap = simHost.get_player_map(general.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=45)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(2, 17)

    def test_shouldnt_fucking_lose_the_game_when_ahead_on_econ_but_behind_on_cities_and_way_ahead_on_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_fucking_lose_the_game_when_ahead_on_econ_but_behind_on_cities_and_way_ahead_on_army___0fCOKyQJ3---0--850.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 850, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=850)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_gather_values = False
        bot.info_render_general_undiscovered_prediction_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_idle_during_projected_loss_all_in_with_uncertain_enemy_general(self) -> None:
        """
        Regression for Human.exe-1v1-2026-11-09_10-20-09---TtVz86M3i: at t133 the WCA
        projected-round-loss check activated KillAllIn and the bot idled t134-149.
        projected_loss_all_in_active is never persisted into txtmaps, so it is
        restored manually to reproduce the live path. Note the replay recalculates
        3 candidate enemy general positions vs 8 in the live game, so this exercises
        the same idle outcome but not the >6-alt-positions skip branch.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_idle_during_projected_loss_all_in_with_uncertain_enemy_general___TtVz86M3i---1--134.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.assertTrue(bot.is_all_in_losing)
        bot.win_condition_analyzer.projected_loss_all_in_active = True
        bot.win_condition_analyzer.projected_loss_all_in_target = playerMap.GetTile(15, 11)
        self.assertTrue(bot.win_condition_analyzer.projected_loss_all_in_active)

        def assert_bot_made_a_move_this_turn() -> None:
            """Between-turns hook: assert the bot returned a move for the turn just decided."""
            turn: int = simHost.sim.turn
            altGenCount: int = -1
            if 0 <= bot.targetPlayer < len(bot.alt_en_gen_positions):
                altGenCount = len(bot.alt_en_gen_positions[bot.targetPlayer])
            decidedMoves: typing.List[Move] = bot.history.move_history.get(turn, [])
            decidedMove: Move | None = decidedMoves[-1] if len(decidedMoves) > 0 else None
            logbook.info(
                f'idle-repro check t{turn}: '
                f'projected_loss_all_in_active={bot.win_condition_analyzer.projected_loss_all_in_active} '
                f'altEnGenPositions={altGenCount} decidedMove={decidedMove}')
            self.assertIsNotNone(decidedMove, f'bot returned no move on turn {turn} during projected-loss all-in')

        simHost.run_between_turns(assert_bot_made_a_move_this_turn)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)

    def test_should_finish_losing_all_in_attack_instead_of_replanning_forever(self) -> None:
        """
        Regression for Human.exe-1v1-2026-11-13_04-03-10---IvN03GcjH: from t243 onward the
        losing all-in stealth planner aborted with reason=cannot_kill nearly every turn
        (projected army below the fog-defense requirement), wiping stealth state and curPath
        each time. The bot hovered a 200+ stack next to enemy land for ~220 turns while the
        enemy ran away with the game, instead of committing the stack to an attack.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = (
            "GameContinuationEntries/"
            "should_finish_losing_all_in_attack_instead_of_replan_gather_forever___"
            "IvN03GcjH---1--410.txtmap")
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile,
            410,
            fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(
            mapFile,
            respect_undiscovered=True,
            turn=410)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map,
            player_with_viewer=general.player,
            playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, "None")
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.enable_stealth_all_in = True
        playerMap = simHost.get_player_map(general.player)
        self.assertTrue(bot.is_all_in_losing)

        startingEnemyTiles = map.players[enemyGeneral.player].tileCount
        startingFriendlyTiles = map.players[general.player].tileCount

        self.begin_capturing_logging()
        logOutput = io.StringIO()
        logHandler = logbook.StreamHandler(logOutput, level=logbook.INFO)
        logHandler.push_application()
        try:
            winner = simHost.run_sim(
                run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING,
                turn_time=0.25,
                turns=45)
        finally:
            logHandler.pop_application()
            OutputPath(
                r"C:\cascade-debug-output\generals-bot\stealth_stall_repro_410_logs.txt").write_text(
                "\n".join(
                    line for line in logOutput.getvalue().splitlines()
                    if "STEALTH_ALLIN_" in line),
                encoding="utf-8")

        abortReasons = re.findall(
            r"STEALTH_ALLIN_ABORT .*?reason=([a-z_]+)",
            logOutput.getvalue())
        cannotKillAborts = sum(
            1 for reason in abortReasons if reason == "cannot_kill")
        committedRouteMoves = len(
            re.findall(r"STEALTH_ALLIN_ROUTE_MOVE", logOutput.getvalue()))
        enemyTilesEnd = map.players[enemyGeneral.player].tileCount
        friendlyTilesEnd = map.players[general.player].tileCount
        # targetPlayerExpectedGeneralLocation falls back to bot.general when no prediction
        # exists, which makes .isGeneral trivially true and useless here; playerMap.generals
        # only lists the enemy general once the bot has actually discovered it.
        enemyGeneralRevealed = playerMap.generals[enemyGeneral.player] is not None
        logbook.info(
            f"stall repro results: winner={winner} "
            f"enemyTiles {startingEnemyTiles}->{enemyTilesEnd} "
            f"friendlyTiles {startingFriendlyTiles}->{friendlyTilesEnd} "
            f"cannotKillAborts={cannotKillAborts} "
            f"committedRouteMoves={committedRouteMoves} "
            f"enemyGeneralRevealed={enemyGeneralRevealed}")
        self.assertNoFriendliesKilled(map, general)
        # A losing all-in that actually executes must take the fight to the enemy: the stack
        # either reveals the general or takes enough enemy land that the abort loop cannot
        # have owned every turn like it did in the live game.
        self.assertLessEqual(
            cannotKillAborts,
            8,
            f"stealth all-in aborted cannot_kill {cannotKillAborts} times in 45 turns; "
            f"the planner is thrashing instead of attacking")
        self.assertTrue(
            enemyGeneralRevealed
            or committedRouteMoves >= 10
            or enemyTilesEnd < startingEnemyTiles - 12
            or friendlyTilesEnd > startingFriendlyTiles + 25,
            f"no attack progress in 45 turns: enemyTiles "
            f"{startingEnemyTiles}->{enemyTilesEnd}, friendlyTiles "
            f"{startingFriendlyTiles}->{friendlyTilesEnd}, "
            f"committedRouteMoves={committedRouteMoves}, "
            f"enemyGeneralRevealed={enemyGeneralRevealed}")

    def test_should_not_suppress_expansion_and_never_attack_when_losing(self) -> None:
        """
        Regression for Human.exe-1v1-2026-11-13_04-03-10---IvN03GcjH: after the losing all-in
        latched around t243 the bot gained ~2 tiles over the next 50 turns while the enemy
        gained ~22. Expansion was suppressed by is_all_in_losing but the stealth all-in never
        produced an attack either, so the bot did nothing for the whole midgame.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = (
            "GameContinuationEntries/"
            "should_not_suppress_expansion_and_never_attack_when_losing___"
            "IvN03GcjH---1--250.txtmap")
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile,
            250,
            fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(
            mapFile,
            respect_undiscovered=True,
            turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map,
            player_with_viewer=general.player,
            playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, "None")
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.enable_stealth_all_in = True
        playerMap = simHost.get_player_map(general.player)
        self.assertTrue(bot.is_all_in_losing)

        startingFriendlyTiles = map.players[general.player].tileCount
        startingEnemyTiles = map.players[enemyGeneral.player].tileCount

        self.begin_capturing_logging()
        logOutput = io.StringIO()
        logHandler = logbook.StreamHandler(logOutput, level=logbook.INFO)
        logHandler.push_application()
        try:
            winner = simHost.run_sim(
                run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING,
                turn_time=0.25,
                turns=50)
        finally:
            logHandler.pop_application()
            OutputPath(
                r"C:\cascade-debug-output\generals-bot\stealth_stall_repro_250_logs.txt").write_text(
                "\n".join(
                    line for line in logOutput.getvalue().splitlines()
                    if "STEALTH_ALLIN_" in line or "ALLIN" in line),
                encoding="utf-8")
        friendlyTilesEnd = map.players[general.player].tileCount
        enemyTilesEnd = map.players[enemyGeneral.player].tileCount
        abortReasons = re.findall(
            r"STEALTH_ALLIN_ABORT .*?reason=([a-z_]+)",
            logOutput.getvalue())
        cannotKillAborts = sum(
            1 for reason in abortReasons if reason == "cannot_kill")
        committedRouteMoves = len(
            re.findall(r"STEALTH_ALLIN_ROUTE_MOVE", logOutput.getvalue()))
        enemyGeneralRevealed = playerMap.generals[enemyGeneral.player] is not None
        logbook.info(
            f"expansion suppress repro results: winner={winner} "
            f"friendlyTiles {startingFriendlyTiles}->{friendlyTilesEnd} "
            f"cannotKillAborts={cannotKillAborts} "
            f"committedRouteMoves={committedRouteMoves} "
            f"enemyGeneralRevealed={enemyGeneralRevealed} "
            f"is_all_in_losing={bot.is_all_in_losing}")
        self.assertNoFriendliesKilled(map, general)
        # In the live game the losing all-in sat in a cannot_kill abort loop for ~170 turns:
        # expansion is gated off while all-in, so the bot gained ~2 tiles in 50 turns while the
        # enemy gained ~22. The fix is not to un-gate expansion (one move per turn means an
        # all-in and expansion are mutually exclusive anyway) but to make the all-in actually
        # attack: a committed stack marching the route every turn is the productive action the
        # abort loop prevented.
        self.assertLessEqual(
            cannotKillAborts,
            8,
            f"stealth all-in aborted cannot_kill {cannotKillAborts} times in 50 turns; "
            f"the planner is thrashing instead of attacking or expanding")
        self.assertTrue(
            committedRouteMoves >= 10
            or enemyGeneralRevealed
            or friendlyTilesEnd > startingFriendlyTiles + 12
            or enemyTilesEnd < startingEnemyTiles - 12,
            f"bot stagnated for 50 turns: friendlyTiles "
            f"{startingFriendlyTiles}->{friendlyTilesEnd}, "
            f"enemyTiles {startingEnemyTiles}->{enemyTilesEnd}, "
            f"committedRouteMoves={committedRouteMoves}, "
            f"enemyGeneralRevealed={enemyGeneralRevealed}")

    def test_should_continue_committed_kill_attack_instead_of_slow_gather(self) -> None:
        """
        Regression for Human.exe-1v1-2026-11-13_04-35-50---BkuI_3_3L: at t526 the quick-kill
        eval committed a 158-army attack on the known enemy general at 15,7 (kill in ~10t).
        One turn later the pessimistic cutoffKillArmy estimate drifted 109->149, the eval
        flipped, and the attack was abandoned for a 28-turn all-in gather that delivered
        only ~70 more army. The stack parked at 9,5 for 22 turns, resumed too late, and the
        bot lost. A committed kill attack must keep executing through marginal re-eval noise.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = (
            "GameContinuationEntries/"
            "should_continue_committed_kill_attack_instead_of_slow_gather___"
            "BkuI_3_3L---0--527.txtmap")
        map, general, enemyGeneral = self.load_map_and_generals(
            mapFile,
            527,
            fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(
            mapFile,
            respect_undiscovered=True,
            turn=527)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map,
            player_with_viewer=general.player,
            playerMapVision=rawMap,
            allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, "None")
        bot = self.get_debug_render_bot(simHost, general.player)
        self.assertIsNotNone(bot.committed_quick_kill)
        self.assertEqual(109, bot.committed_quick_kill_cutoff)
        dumped = BotRendering.dump_turn_data_to_string(bot)
        self.assertIn(f'bot_committed_quick_kill={bot.committed_quick_kill}', dumped.splitlines())
        self.assertIn('bot_committed_quick_kill_cutoff=109', dumped.splitlines())

        self.begin_capturing_logging()
        logOutput = io.StringIO()
        logHandler = logbook.StreamHandler(logOutput, level=logbook.INFO)
        logHandler.push_application()
        try:
            winner = simHost.run_sim(
                run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING,
                turn_time=0.25,
                turns=14)
        finally:
            logHandler.pop_application()
            OutputPath(
                r"C:\cascade-debug-output\generals-bot\qk_abandon_repro_logs.txt").write_text(
                "\n".join(
                    line for line in logOutput.getvalue().splitlines()
                    if "quick-kill" in line or "QK " in line or "cutoffKillArmy" in line),
                encoding="utf-8")

        # The committed kill path is 8,5->9,5->10,5->11,5->12,5->12,6->13,6->14,6->15,6->15,7.
        # With the bug the attack is dropped after a single move and the 154 stack parks at
        # 9,5 while the bot runs gather moves on the far side of the map.
        killCorridor = {
            (8, 5), (9, 5), (10, 5), (11, 5), (12, 5),
            (12, 6), (13, 6), (14, 6), (15, 6), (15, 7)}
        playerMoves = simHost.sim.players[general.player].move_history
        corridorMoves = [
            m for m in playerMoves
            if m is not None and (m.source.x, m.source.y) in killCorridor]
        enemyGeneralCaptured = (
            simHost.sim.sim_map.GetTile(15, 7).player == general.player)
        logbook.info(
            f"qk abandon repro results: winner={winner} "
            f"corridorMoves={len(corridorMoves)} "
            f"moves={[str(m) for m in playerMoves if m is not None]} "
            f"enemyGeneralCaptured={enemyGeneralCaptured}")
        self.assertNoFriendliesKilled(map, general)
        self.assertTrue(
            enemyGeneralCaptured
            or winner == general.player
            or len(corridorMoves) >= 5,
            f"committed kill attack was abandoned: only {len(corridorMoves)} "
            f"corridor moves in 14 turns, moves="
            f"{[str(m) for m in playerMoves if m is not None]}")

    def test_should_all_in_along_short_top_path_instead_of_long_bottom_flank(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_all_in_along_short_top_path_instead_of_long_bottom_flank___BkuI_3_3L---0--450.txtmap'
        trueMapFile = 'GameContinuationEntries/should_all_in_along_short_top_path_instead_of_long_bottom_flank___BkuI_3_3L---0--450.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 450, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=450)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # The enemy general is known to sit on one of ~5 adjacent tiles, a ~12-move top
        # path away. Gathering a few extra 5's/6's onto the attack line justifies ~7 more
        # turns; anything slower means the bot took the long bottom flank again.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=32)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(general.player, winner, 'bot should kill the enemy general within 32 turns via the short top all-in')

    def test_going_all_in_on_army_advantage_should_gather_at_the_opp_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/going_all_in_on_army_advantage_should_gather_at_the_opp_general___HgFB_1ohh---b--242.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 242, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=242)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)
        bot = self.get_debug_render_bot(simHost)

        bot.is_all_in_army_advantage = True

        # alert enemy of the player general
        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        startTurn = simHost.sim.turn
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=80)
        logbook.info(f'game over after {simHost.sim.turn - startTurn} turns')
        self.assertIsNotNone(winner)
        self.assertEqual(map.player_index, winner)

    def test_when_all_in_with_large_tile_should_keep_attacking_effectively(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/when_all_in_with_large_tile_should_keep_attacking_effectively___rgKAG2M6n---b--299.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 299, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=299)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=30)
        self.assertEqual(map.player_index, winner)

    def test_set_all_in_to_hit_with_timings(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_spend_nearly_full_cycle_gathering_out_of_play_armies___Nw5bXrfqz---0--102.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 102, fill_out_tiles=True, respect_player_vision=True)
        for x in range(5, 15):
            y = 6
            tile = map.GetTile(x, y)
            tile.army = 0
            tile.player = -1
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 2, 2)

        def update_player(t: Tile):
            t.player = enemyGeneral.player
            t.army = 2

        SearchUtils.breadth_first_foreach(map, [enemyGeneral], 3, update_player)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=102)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.targetPlayerExpectedGeneralLocation = self.get_player_tile(14, 5, simHost.sim, general.player)
        bot.armyTracker.emergenceLocationMap = [MapMatrix(rawMap, 0) for p in map.players]
        bot.timings = Timings(50, 5, 20, 31, 0, 0, disallowEnemyGather=False)
        bot.behavior_out_of_play_defense_threshold = 0.3

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=75)
        self.assertIsNone(winner)

        sumArmyNear = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot,bot.shortest_path_to_target_player.tileList, distance=3)
        self.assertGreater(sumArmyNear, 60)

    def test_should_all_in_enemy_general_since_no_meaningful_defense(self):
        # exploration is a bit random, run the test a bunch to make sure its consistent.
        for i in range(10):
            with self.subTest(i=i):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
                mapFile = 'GameContinuationEntries/should_all_in_enemy_general_since_no_meaningful_defense___SRrkSRhku---0--187.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 187, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, 15, 0)
                enemyGeneral.army = 4

                self.enable_search_time_limits_and_disable_debug_asserts()

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=187)

                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '14,13->13,13->12,13  None  12,13->11,13->10,13->9,13  None  9,13->8,13->8,12->8,11->8,10->8,11->9,11')
                bot = self.get_debug_render_bot(simHost, general.player)
                bot.armyTracker.new_army_emerged(bot._map.GetTile(14, 4), 40)
                # SPECIFICALLY NOT REVEALED, BOT SHOULD KNOW IT HAS AN EXPLORATION RACE
                # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                genPlayer = general.player
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=14)
                self.assertEqual(genPlayer, winner)

    def test_should_contest_cities_when_all_in_gathering_at_opp(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_cities_when_all_in_gathering_at_opp___n35SxPk5n---0--235.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 235, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 5, 10)
        enemyGeneral.army = 35

        # self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=235)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.finishing_exploration = True
        bot.is_all_in_army_advantage = True
        bot.all_in_army_advantage_counter = 15
        bot.all_in_army_advantage_cycle = 50
        bot.armyTracker.new_army_emerged(bot._map.GetTile(8, 12), 50)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=3)
        self.assertIsNone(winner)
        city = self.get_player_tile(7, 10, simHost.sim, general.player)
        self.assertGreater(city.army, 30, 'should not abandon contested city when contesting it guarantees an army+economy win condition.')

    def test_should_all_in_general_when_contested_cities_out_of_position_and_knows_no_army_on_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_all_in_general_when_contested_cities_out_of_position_and_knows_no_army_on_general___z1yhdwnBO---0--327.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 327, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=327)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_all_in_general_when_contested_cities_out_of_position_and_knows_no_army_on_general")

    def test_should_not_switch_to_all_in_and_time_with_cycle_appropriately(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for turn, expectCityTaken in [(199, True), (179, False)]:
            with self.subTest(turn=turn):
                mapFile = 'GameContinuationEntries/should_switch_to_all_in_and_time_with_cycle_appropriately___zXtNQLyfR---1--179.txtmap'
                # has enough army to take city in this variation in both cases
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, turn, fill_out_tiles=True)
                self.move_enemy_general(map, enemyGeneral, 16, 1)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                self.set_general_emergence_around(13, 5, simHost, general.player, enemyGeneral.player, 8)
                bot = self.get_debug_render_bot(simHost, general.player)

                # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=21)
                self.assertIsNone(winner)

                self.assertNoRepetition(simHost, minForRepetition=2)
                city = self.get_player_tile(15, 12, simHost.sim, general.player)
                if expectCityTaken:
                    self.assertEqual(general.player, city.player)
                else:
                    self.assertGreater(bot._map.players[general.player].tileCount, 65)
                    self.assertEqual(-1, city.player)

                self.assertFalse(BotStateQueries.is_all_in(bot))

    def test_should_switch_to_all_in_and_time_with_cycle_appropriately(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for turn, shouldAllIn, moveEnemyCity, runForTurns in [(200, True, True, 25), (200, True, False, 15), (200, False, True, 10), (225, True, True, 25), (225, True, False, 15), (179, False, True, 15)]:
            with self.subTest(turn=turn, moveEnemyCity=moveEnemyCity):
                mapFile = 'GameContinuationEntries/should_switch_to_all_in_and_time_with_cycle_appropriately___zXtNQLyfR---1--179.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, turn, fill_out_tiles=True)
                cityToRemove = map.GetTile(15, 12)
                map.convert_tile_to_mountain(cityToRemove)
                enCity = map.GetTile(14, 5)

                if moveEnemyCity:
                    map.convert_tile_to_mountain(enCity)
                    map.players[enemyGeneral.player].cities.remove(enCity)
                    newEnCity = map.GetTile(8, 0)
                    newEnCity.tile = enemyGeneral.player
                    newEnCity.isMountain = False
                    newEnCity.isCity = True
                    newEnCity.army = 2
                    newEnCity.player = enemyGeneral.player
                    enCity = newEnCity
                    map.players[enemyGeneral.player].cities.append(enCity)

                self.move_enemy_general(map, enemyGeneral, 18, 0)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)
                rawMap.convert_tile_to_mountain(rawMap.GetTile(15, 12))

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                self.set_general_emergence_around(13, 5, simHost, general.player, enemyGeneral.player, 12)
                bot = self.get_debug_render_bot(simHost, general.player)

                # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=runForTurns)
                self.assertIsNone(winner)

                city = self.get_player_tile(enCity.x, enCity.y, simHost.sim, general.player)
                if shouldAllIn:
                    if not moveEnemyCity and turn > 210:
                        self.assertEqual(general.player, city.player)
                        self.assertFalse(BotStateQueries.is_all_in(bot), "should have immediately found and sat on the enemy city, and stopped all-inning to hold the city instead.")
                        self.assertNoRepetition(simHost, minForRepetition=2)
                    else:
                        self.assertTrue(bot.all_in_city_behind, "should still be all-inning for cities")
                        self.assertTrue(BotStateQueries.is_all_in(bot), "should not have immediately found and sat on the enemy city, and still be all-inning")
                else:
                    if runForTurns > 15 or turn > 215:
                        self.assertGreater(bot._map.players[general.player].tileCount, 63)
                        self.assertEqual(-1, city.player)
                    self.assertNoRepetition(simHost, minForRepetition=2)

    def test_should_detect_incoming_all_in_attack_and_maintain_defense_when_up_on_econ_and_opp_keeps_gathering(self):
        # ref D:/KeptGeneralsLogs/almostBeatSpraget_Human.exe-1v1-2023-10-09_01-49-26---6ZAGySdUX
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_play_defensive_when_just_recaptured_city___6ZAGySdUX---1--214.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 214, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 14, 6)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=214)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=36)
        self.assertIsNone(winner)

        self.assertGatheredNear(simHost, general.player, 3, 9, 4, requiredAvgTileValue=1.5)

        botTiles = playerMap.players[general.player].tileCount
        enTiles = playerMap.players[enemyGeneral.player].tileCount

        self.assertGreater(botTiles, enTiles - 6, "Bot should kind of catch up on tiles a little while playing super defensive gatherwise.")
        self.assertCleanedUpTilesNear(simHost, general.player, 6, 3, 4, capturedWithinLastTurns=30, requireCountCapturedInWindow=7)

    def test_should_go_all_in_along_existing_path_with_army_on_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_go_all_in_along_existing_path_with_army_on_it___Teammate.exe-7wShG5xG7---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_go_all_in_along_existing_path_with_army_on_it")

    def test_should_all_in_gen_trade_when_almost_certain_of_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_all_in_gen_trade_when_almost_certain_of_general_location___Qn0ivuj37---1--433.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 433, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=433)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,15->8,14->8,13->9,13->9,12->10,12->11,12->11,11->11,10->12,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        self.set_general_emergence_around(0, 16, simHost, general.player, enemyGeneral.player, 50)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertEqual(map.player_index, winner)

    def test_should_immediately_all_in_hold_wall_break_by_opp__should_pull_out_of_position_army_to_hold(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # https://generals.io/replays/089dxyou6
        mapFile = 'GameContinuationEntries/should_immediately_all_in_out_of_position_army_to_hold_wall_break_choke_city_captured_by_opp___089dxyou6---0--524.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 524, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 19, 17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=524)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=75)
        self.assertIsNone(winner)

        wallBreakCity = self.get_player_tile(12, 11, simHost.sim, general.player)
        self.assertEqual(general.player, wallBreakCity.player)
        self.assertGreater(wallBreakCity.army, 300, "should all-in hold city as long as economically ahead.")

    def test_should_all_in_en_gen_when_opp_doesnt_know_our_gen_and_cannot_hold_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_all_in_en_gen_when_opp_doesnt_know_our_gen_and_cannot_hold_city___Hx1ru6UDJ---0--284.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 284, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=284)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_all_in_en_gen_when_opp_doesnt_know_our_gen_and_cannot_hold_city")

    def test_should_all_in_gather_own_defensive_line_to_en_until_safe(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_all_in_gather_own_defensive_line_to_en_until_safe___JZtyCrKWK---4--330.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 330, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=330)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=75)
        self.assertIsNone(winner)

        gatheredNear = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot,[playerMap.players[general.player].general], distance=10, player=general.player)
        self.assertGreater(gatheredNear, 400)

    def test_should_not_go_all_in_so_early(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_go_all_in_so_early____5kMDUymF---0--176.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 176, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=176)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        self.assertEqual(0, bot.all_in_losing_counter)

    def test_should_not_let_opp_catch_up_when_going_temp_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_let_opp_catch_up_when_going_temp_all_in___pPZuQD1Iq---1--541.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 541, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=541)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertEqual(general.player, winner)

    def test_should_not_early_all_in_when_not_necessary(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_early_all_in_when_not_necessary___CaVJAhDen---1--115.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 115, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=115)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(0, bot.all_in_losing_counter)

    def test_should_finish_all_in_attacks(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_finish_all_in_attacks___QoMfyZD0B---1--824.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 824, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=824)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_finish_all_in_attacks")

    def test_should_detect_lost_round_and_detect_all_in_opportunity_and_set_up_all_in_instead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_detect_lost_round_and_detect_all_in_opportunity_and_set_up_all_in_instead___5vkV_-LbW---1--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 19, 9)
        enemyGeneral.army = 11

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        # the all-in setup here is attack from gen on the exact turn that would reach the enemy general on round end, so IMMEDIATELY here.
        # then pull our 3 and all in immediately.

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,16->12,13->12,12z  12,13->11,13  15,9->15,10  13,10->13,9  15,12->14,12->14,11  19,9->19,10->16,10')
        # next round
        simHost.queue_player_moves_str(enemyGeneral.player, '12,16->11,16  12,17->11,17  12,15->11,15  14,12->15,12->14,12  19,14->19,12->20,12  20,7->19,7->19,9  20,14->20,9->19,9  17,8->19,8->19,9')

        # proof
        # simHost.queue_player_moves_str(general.player, '14,19->14,18->16,18->16,10->18,10  17,19->16,19->16,18  17,12->16,12  14,20->14,18->16,18->16,10->19,10->19,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        self.assertIn(WinCondition.KillAllIn, bot.win_condition_analyzer.viable_win_conditions)
        self.assertTrue(bot.is_all_in_losing)
        self.assertGreater(bot.all_in_losing_counter, 0)
        self.assertTrue(BotStateQueries.is_all_in(bot))
        self.assertIsNotNone(bot.win_condition_analyzer.all_in_plan)
        self.assertTrue(bot.win_condition_analyzer.projected_loss_all_in_active)
        # self.assertEqual(enemyGeneral, bot.win_condition_analyzer.projected_loss_all_in_target)
        # self.assertEqual(enemyGeneral, bot.win_condition_analyzer.all_in_plan.tail.tile)
        self.assertIn(map.GetTile(14, 18), bot.win_condition_analyzer.all_in_plan.tileSet)
        self.assertNoFriendliesKilled(map, general)
        self.assertLess(general.army, 3, 'should have moved the general or tbh just attacked with the 36, not sure which is better.')

    def test_should_detect_lost_round_and_detect_all_in_opportunity_and_set_up_all_in_instead__long(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_detect_lost_round_and_detect_all_in_opportunity_and_set_up_all_in_instead___5vkV_-LbW---1--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 19, 9)
        enemyGeneral.army = 11

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        # the all-in setup here is attack from gen on the exact turn that would reach the enemy general on round end, so IMMEDIATELY here.
        # then pull our 3 and all in immediately.

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,16->12,13->12,12z  12,13->11,13  15,9->15,10  13,10->13,9  15,12->14,12->14,11  19,9->19,10->16,10')
        # next round
        simHost.queue_player_moves_str(enemyGeneral.player, '12,16->11,16  12,17->11,17  12,15->11,15  14,12->16,12  19,14->19,12->20,12  20,7->19,7->19,9  20,14->20,9->19,9  17,8->19,8->19,9')

        # proof
        # simHost.queue_player_moves_str(general.player, '14,19->14,18->16,18->16,10->18,10  17,19->16,19->16,18  17,12->16,12  14,20->14,18->16,18->16,10->19,10->19,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=32)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, enemyGeneral)

    def test_should_keep_diving_general_candidates_after_revealing_empty_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_diving_general_candidates_after_revealing_empty_tile___QvmmDx_Q2---0--291.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_diving_general_candidates_after_revealing_empty_tile___QvmmDx_Q2---0--291.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 291, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=291)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # The 115-army stack already sits at ~15,6 next to the candidate region; sweeping the
        # remaining high-probability general positions (top line or bottom-right) is the only
        # reasonable play. The live game instead dragged it 5+ tiles back to the stealth launch
        # tile and recommitted a 43-tile route, wasting ~10 turns while down on econ. A 57-army
        # stack guards the real general at 21,13 behind fog: the committed route reveals it one
        # step out, must abort rather than pay it, and the replanned route dodges through
        # 21,11->21,12 to reach the general with enough army to kill (~85 vs ~47).
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, enemyGeneral)

    def test_should_keep_timed_all_in_over_far_gathers(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_timed_all_in_over_far_gathers___50ZwYtndy---0--255.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_timed_all_in_over_far_gathers___50ZwYtndy---0--255.truemap.txtmap'

        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 255, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=255)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # proof: the VERIFIED winning route (executed by the gather+dive plans) —
        # the hook walks row 25 absorbing 18,25's 54a / 20,25 / 20,23, marches
        # onto our general 22,19 collecting the garrison, rides the east avenue
        # 24,16 -> 23,13 -> 22,12 into the fog pocket, then dives straight west
        # 22,10 -> 23,8 -> col 19 -> 19,3 -> 20,2 to kill dG37 at ~t304 (49t).
        # 22,5 is a real mountain — the route never tries to transit it.
        # simHost.queue_player_moves_str(general.player, '12,19->13,19->14,19->14,20->14,21->14,22->14,23->14,24->14,25->15,25->16,25->17,25->18,25->19,25->20,25->20,24->20,23->20,22->20,21->20,20->21,20->22,20->22,19->22,18->22,17->22,16->23,16->24,16->24,15->24,14->23,14->23,13->23,12->22,12->22,11->22,10->23,10->23,9->23,8->22,8->21,8->20,8->19,8->19,7->19,6->19,5->19,4->19,3->20,3->20,2')

        self.begin_capturing_logging()

        # After ~30 turns the timed all-in must have massed real army into the
        # right-flank approach (the 22,13->22,10 fog corridor, the pocket, and
        # Meemo's near flank). In the live game the FORCE_FAR_GATHERS hijack at
        # t258 left only ~15-30 army there while small stacks wandered home.
        # (Captured via run_between_turns: a second run_sim call would crash on
        # the stale queued move left by the first call's final make_move.)
        flankArmyAt285: list[int] = []
        usedCorridorMouth = [False]
        usedGeneral = [False]
        stripEntries: list[str] = []
        initialFriendly: set[int] = {
            t.tile_index for t in playerMap.tiles_by_index if t.player == general.player}
        # curPath tripwire: the live-game plan gathered these friendly stacks
        # (the 54a spearhead at 18,25, the row-25 tiles, and the general's own
        # ~35a) before committing the attack. If a committed plan's tileSet does
        # not cover a tile that is still pending, the launch cut the gather
        # short — fail immediately so the log ends at the offending commit
        # instead of 40 turns later. A tile leaves 'pending' once its army has
        # been absorbed (moving stacks leave ~1 behind); once all four are in,
        # curPath may be anything.
        pendingGatherTiles: set[Tile] = {
            playerMap.GetTile(18, 25), playerMap.GetTile(20, 25),
            playerMap.GetTile(20, 23), playerMap.GetTile(22, 19)}
        seenCurPathPlans: list[typing.Any] = []
        def record_flank_at_285():
            if simHost.sim.turn == 285:
                pm = simHost.get_player_map(general.player)
                flankArmyAt285.append(sum(
                    t.army - 1 for t in pm.tiles_by_index
                    if t.player == general.player and 17 <= t.x <= 25 and t.y <= 15))
            # gather stacks leave ~1 army behind once absorbed; also drop tiles
            # we no longer own (assertNoFriendliesKilled covers that disaster).
            for pending in list(pendingGatherTiles):
                if pending.player != general.player or pending.army <= 4:
                    pendingGatherTiles.discard(pending)
            cur = bot.curPath
            if (cur is not None and pendingGatherTiles
                    and map.generals[enemyGeneral.player].player != general.player
                    and isinstance(cur, (GatherCapturePlan, Path))
                    and not any(cur is seen for seen in seenCurPathPlans)):
                seenCurPathPlans.append(cur)
                missing = [str(t) for t in pendingGatherTiles if t not in cur.tileSet]
                self.assertEqual(
                    [], missing,
                    f't{simHost.sim.turn}: committed plan cut the gather short, '
                    f'missing pending gather tiles in its tileSet: {cur}')
            if len(simHost.sim.moves_history) == 0:
                return
            mv = simHost.sim.moves_history[-1][general.player]
            if mv is None:
                return
            # The attack must mass at/through our general (22,19) then push the
            # east avenue: 24,14 -> 22,12 area into the fog pocket. Going up the
            # left strip (cols <=20 border crossings) abandons the flank guard
            # and exposes us to a counter-all-in out of the pocket.
            # mass consolidates at/around our general (22,19) before riding the
            # avenue — the general tile itself keeps its garrison, so check the
            # stack passed through the general's immediate neighborhood.
            if abs(mv.source.x - 22) <= 3 and abs(mv.source.y - 19) <= 3:
                usedGeneral[0] = True
            if (mv.source.x, mv.source.y) in {(24, 14), (23, 14), (24, 13), (23, 13), (22, 13)}:
                usedCorridorMouth[0] = True
            # strip entry = a move carrying real mass from a tile we owned at
            # import time onto an enemy tile on the west border — driving west
            # through just-captured fog does not count (that IS the safe dive
            # route), and neither do small frontier scout pokes.
            destWasEnemy = mv.dest.delta.oldOwner >= 0 and mv.dest.delta.oldOwner != general.player
            if mv.army_moved >= 15 and mv.source.tile_index in initialFriendly and destWasEnemy and mv.dest.x <= 20:
                stripEntries.append(f'{mv.source} -> {mv.dest} ({mv.army_moved}a)')
            # 22,5 is an undiscovered predicted enemy city (a mountain in truth):
            # attack paths must treat it as impassable, never route through it.
            if (mv.dest.x, mv.dest.y) == (22, 5):
                stripEntries.append(f'{mv.source} -> {mv.dest} (routed THROUGH undiscovered city)')
        simHost.run_between_turns(record_flank_at_285)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertNoFriendliesKilled(map, general)
        self.assertTrue(len(flankArmyAt285) > 0, 'sim ended before t285, cannot measure flank mass')
        self.assertGreater(flankArmyAt285[0], 100)

        # The attack must ride the safe avenue: mass through our general, up via
        # 24,14 -> 23,13 into enemy land at 22,12/22,13 — never entering enemy
        # land off the left strip where a fog counter-army could hit our general.
        self.assertTrue(usedGeneral[0], 'attack mass should gather through our general area (22,19)')
        self.assertTrue(usedCorridorMouth[0], 'attack should transit the east avenue (24,14/23,13/22,13)')
        self.assertEqual([], stripEntries, 'no entries into enemy land off the left strip')

        # Meemo (target player 3, general at 20,2) dies at ~t304 — the kill move
        # 20,3 -> 20,2 is sent at t303, just inside the 50-turn window: mass
        # through our general area, up 24,14 -> 22,13 into enemy land, corridor
        # 22,12 -> 22,10 -> 23,8, then the straight dive 22,8 -> 19,8 -> down
        # col 19 -> 20,3 -> 20,2 — NOT the long 18,8 detour.
        self.assertOwned(general.player, enemyGeneral)

    def test_should_keep_attacking_with_forward_stacks_when_winning_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_attacking_with_forward_stacks_when_winning_all_in___Y9S75moK8---7--431.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_attacking_with_forward_stacks_when_winning_all_in___Y9S75moK8---7--431.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 431, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=431)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 431
        simHost.queue_player_moves_str(1, '21,14->20,14->19,14->18,14->17,14->16,14->15,14->15,13->15,12->15,11->15,10->15,9->15,8->15,7->15,6->16,6->17,6->17,5->18,5->19,5->19,4  24,0->25,0->25,1->24,1->24,2->24,3->24,4->24,5->23,5->22,5  22,3->22,4')  # replay moves: gotcha:)
        # simHost.queue_player_moves_str(general.player, '16,3->17,3  23,9->23,8->22,8->21,8->20,8->20,9->19,9->18,9->17,9->17,10->17,11->16,11->15,11->14,11->14,12->14,13->13,13->12,13->11,13->10,13->9,13->8,13->8,14  7,17->8,17->8,16->8,15->8,14->7,14->6,14->6,13')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Same live Y9S75moK8 state as the t432 test, one turn earlier: the
        # forward stacks (81 at 23,9, 50 at 16,3) must keep attacking into the
        # enemy land they already occupy — the live game's all-in gather pulled
        # them back starting at t432. Track the 81-stack's own move chain off
        # 23,9: the live retreat walked it to 8,13, so any step that lands the
        # stack inside x <= 15 (our home side of the corridor) is the blunder.
        deepRetreats: list[str] = []
        frontStack: list = [rawMap.GetTile(23, 9)]
        enemyTilesAtStart = {t for t in map.tiles_by_index if t.player == 1}

        def record_moves():
            if len(simHost.sim.moves_history) == 0:
                return
            mv = simHost.sim.moves_history[-1][general.player]
            if mv is None or frontStack[0] is None:
                return
            if mv.source.x == frontStack[0].x and mv.source.y == frontStack[0].y and mv.army_moved >= 30:
                frontStack[0] = rawMap.GetTile(mv.dest.x, mv.dest.y)
                if mv.dest.x <= 15:
                    deepRetreats.append(f't{simHost.sim.turn} {mv.source} -> {mv.dest} ({mv.army_moved}a)')

        simHost.run_between_turns(record_moves)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertNoFriendliesKilled(map, general)

        # The forward stack must never drag real mass back into our own land:
        # that is the exact live blunder this test exists to prevent.
        self.assertEqual([], deepRetreats)

        # And the all-in must convert the attack into real enemy land: a kill,
        # an enemy city, or a meaningful sweep of enemy tiles (the replayed
        # enemy counter-push makes a full kill racy in this window — the live
        # retreat captured zero enemy tiles while marching home).
        capturedEnemyTiles = [t for t in enemyTilesAtStart if map.GetTile(t.x, t.y).player == general.player]
        capturedEnemyCities = [t for t in capturedEnemyTiles if t.isCity]
        self.assertTrue(
            map.generals[1].player == general.player
            or len(capturedEnemyCities) > 0
            or len(capturedEnemyTiles) >= 8,
            f'all-in should convert the forward attack into a kill/city/enemy land, '
            f'captured {len(capturedEnemyTiles)} tiles, {len(capturedEnemyCities)} cities')

    def test_should_not_pull_forward_army_back_for_all_in_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_pull_forward_army_back_for_all_in_gather___Y9S75moK8---7--432.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_pull_forward_army_back_for_all_in_gather___Y9S75moK8---7--432.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 432, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=432)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 432
        simHost.queue_player_moves_str(1, '20,14->19,14->18,14->17,14->16,14->15,14->15,13->15,12->15,11->15,10->15,9->15,8->15,7->15,6->16,6->17,6->17,5->18,5->19,5->19,4  24,0->25,0->25,1->24,1->24,2->24,3->24,4->24,5->23,5->22,5  22,3->22,4->22,5')  # replay moves: gotcha:)
        # simHost.queue_player_moves_str(general.player, '23,9->23,8->22,8->21,8->20,8->20,9->19,9->18,9->17,9->17,10->17,11->16,11->15,11->14,11->14,12->14,13->13,13->12,13->11,13->10,13->9,13->8,13->8,14  7,17->8,17->8,16->8,15->8,14->7,14->6,14->6,13->6,12')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Track the 81-stack's own move chain off 23,9. The live Y9S75moK8
        # failure pulled it back through 22,8 -> 21,8 -> ... -> 8,13 over 21
        # turns for a 66t PCST gather while it sat ~3 moves from the predicted
        # general cluster. Any step landing the stack inside x <= 15 (our home
        # side of the corridor) is that same blunder; the correct path itself
        # starts 23,9 -> 23,8 -> 24,8 -> 25,8, still in enemy land.
        deepRetreats: list[str] = []
        frontStack: list = [rawMap.GetTile(23, 9)]
        enemyTilesAtStart = {t for t in map.tiles_by_index if t.player == 1}

        def record_moves():
            if len(simHost.sim.moves_history) == 0:
                return
            mv = simHost.sim.moves_history[-1][general.player]
            if mv is None or frontStack[0] is None:
                return
            if mv.source.x == frontStack[0].x and mv.source.y == frontStack[0].y and mv.army_moved >= 30:
                frontStack[0] = rawMap.GetTile(mv.dest.x, mv.dest.y)
                if mv.dest.x <= 15:
                    deepRetreats.append(f't{simHost.sim.turn} {mv.source} -> {mv.dest} ({mv.army_moved}a)')

        simHost.run_between_turns(record_moves)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertNoFriendliesKilled(map, general)

        # The forward stack must never drag real mass back into our own land:
        # that is the exact live blunder this test exists to prevent.
        self.assertEqual([], deepRetreats)

        # And the all-in must convert the attack into real enemy land: a kill,
        # an enemy city, or a meaningful sweep of enemy tiles (the replayed
        # enemy counter-push makes a full kill racy in this window — the live
        # retreat captured zero enemy tiles while marching home).
        capturedEnemyTiles = [t for t in enemyTilesAtStart if map.GetTile(t.x, t.y).player == general.player]
        capturedEnemyCities = [t for t in capturedEnemyTiles if t.isCity]
        self.assertTrue(
            map.generals[1].player == general.player
            or len(capturedEnemyCities) > 0
            or len(capturedEnemyTiles) >= 8,
            f'all-in should convert the forward attack into a kill/city/enemy land, '
            f'captured {len(capturedEnemyTiles)} tiles, {len(capturedEnemyCities)} cities')

    # Live game Human.exe-1v1-2026-11-19_02-59-32---3Hu7ipFrW turn 143: the
    # undefendable-hunt eval committed the 50-army general stack to a 28-move WRP
    # sweep of 7 general candidates across the map (~16,15) while the actual enemy
    # general sat at 3,19. The commit was wrong on every axis:
    #   A) even if the general WERE at the dive spot, minArmyAtReveal=27 vs the
    #      enemy's real defense could not guarantee the kill;
    #   B) a failed hunt throws the economic lead (aScore 127 vs bScore 74) away;
    #   C) 7 candidates + the rest of the fog = a low-probability kill plan even
    #      if an immediate kill were guaranteed on contact;
    #   D) the neutral 4,1 city was 2 moves from the general - taking it plus
    #      expanding into the adjacent enemy tiles is strictly better.
    def test_should_take_city_and_enemy_tiles_instead_of_far_hunt(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_and_enemy_tiles_instead_of_far_hunt___3Hu7ipFrW---0--143.txtmap'
        trueMapFile = 'GameContinuationEntries/should_take_city_and_enemy_tiles_instead_of_far_hunt___3Hu7ipFrW---0--143.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 143, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=143)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 12 turns after turn 143
        # simHost.queue_player_moves_str(general.player, '3,2->3,3->4,3->4,4->5,4->5,5->6,5->7,5->8,5->9,5->10,5->11,5->12,5')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '6,15->7,15->8,15->8,14->9,14->9,13->9,12->8,12  9,14->8,14->8,15->7,15->6,15->5,15')  # replay moves: zzd_bot release
        # proof: the a6 stack at 5,6 sweeps the four enemy tiles 5,10/4,10/4,11/5,11
        # through the end of the round while the general holds 3,2, then the 50 takes
        # the neutral C46 city at 4,1 in two moves at the start of the next round.

        # if take land and THEN city, we hit turn 152 with 149a (to 134a), 67t (to 54t).
        # So a 15a and 13t advantage.
        # simHost.queue_player_moves_str(general.player, '5,6->5,10->4,10->4,11->5,11  3,2->4,2->4,1')  # proof late city cap  154a (to 138a), 67t (to 57t)

        # early city with land attack, hits turn 152 with 151a (to 136a), 67t (to 55t).
        # So a 15a 12t advantage.
        # simHost.queue_player_moves_str(general.player, '3,2->4,2->4,1  5,6->5,11->4,11  1,0->0,0')  # proof early city cap

        # bot play currently:
        # if take city immediately and then take 3 neutrals and 2-move 1cap, followed by 2 neut exps, we hit turn 152 with 156a (to 140a), 69t (to 57t).
        # So a 16a and 12t advantage.
        # simHost.queue_player_moves_str(general.player, '3,2->4,2->4,1  5,1->6,1  5,8->5,10  4,1->4,0->5,0  3,9->3,8  1,0->0,0')  # nets
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # the serialized committed route can never survive this import: the txtmap
        # stores the route AFTER its first step was popped while the map snapshot is
        # BEFORE that step resolved, so the restored head (3,3, 1 army) aborts
        # broken_head on turn one and the hunt eval re-runs on shifted inputs (t144,
        # army at 4,2, enemyDefense 15) where it already declines. Clear the stale
        # committed state so the eval recomputes the live commit decision from the
        # real t143 inputs (50 army at 3,2) - that is the decision under test.
        bot.stealth_all_in = None

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(11, simHost, 'fuckin, can do better')
        self.assertTrue(playerMap.players[general.player].score - 14 > playerMap.players[enemyGeneral.player].score)

        # the 4,1 neutral city is two moves off the general and should be ours.
        self.assertOwnedByXY(general.player, 4, 1)
        # at minimum we should take this tile for vision and shit
        self.assertOwnedByXY(general.player, 5, 10)

    def test_should_rally_idle_large_army_forward_when_winning_all_in(self):
        # Repro of Human.exe-ffa-2026-12-02_12-52-34---kJ8A40DYd turn 350
        # (FFA replay, but the position is a 1v1 vs agds - every lesson here is
        # 1v1-applicable). Army adv 1252 vs 575, tiles 242 vs 112: a commanding
        # TILE lead (not city lead) with the winning army-advantage all-in
        # active.
        #
        # TRUE position: enemy general is at (2,24) bottom-left with cities
        # (0,19),(1,19),(4,15),(6,18),(6,20),(6,25) - but the bot guesses 2,8
        # up-left (wrong: enemy land up there is just their incursion, incl. a
        # visible 49-stack at (5,4) with a 6-turn threat path to our general).
        #
        # EXPECTED (per ECONOMY_README.md "Playing safely when winning" incl.
        # the probing-army rule):
        # 1. The 96 at (11,19) is THE probe: a huge out-of-play army near enemy
        #    fog. Once picked, it must be FULLY utilized exploring enemy fog /
        #    hunting the general along the WRP route before any further all-in
        #    gathering across the map happens. One tile per turn: while the
        #    probe can reach enemy fog, the probe IS the move - every turn.
        # 2. Meanwhile the general-neighborhood army (gen 105 + (10,5) 150 +
        #    (13,5)c 78 + (13,6) 71) does NOTHING but sit near the general as
        #    defense vs the visible 49-stack incursion. No strip-mining the
        #    general for fresh cross-map dives while the probe is in play.
        # 3. Rallying west/southwest gains vision and would reveal the true
        #    enemy spawn below; the probe sweeps enemy fog along committed
        #    fog waypoints and never captures cities at all - not even on the
        #    way through (city quick-kill, contestation, and split recapture
        #    own city captures; an executable WCA contest plan may take
        #    individual turns ahead of the probe while winning).
        # 4. The probe direction must not flip-flop with shifting general
        #    guesses - only eliminated candidate positions justify turning.
        # (Backwards 5s fueling / defense-tree floor tuning are follow-up
        # slices, deliberately out of scope for this first test.)
        #
        # ACTUAL (live + sim): the attack path 9,6->8,6->...->2,8 starts AT our
        # own general toward the wrong corner; the bot shuffles 9,6->9,7->8,7->
        # 8,6 in loops, and retreats the 96 north via 11,19->11,18 - the exact
        # passive-army misuse the axioms forbid.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order (see
        # test_should_stealth_flank_all_in_when_enemy_general_unknown): probe
        # BFS tie-breaks follow tile.adjacents order, which is randomized at
        # map load unless seeded - unseeded, the probe's equidistant fog-target
        # picks diverge run to run.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = 'GameContinuationEntries/should_rally_idle_large_army_forward_when_winning_all_in___kJ8A40DYd---5--350.txtmap'
        trueMapFile = 'GameContinuationEntries/should_rally_idle_large_army_forward_when_winning_all_in___kJ8A40DYd---5--350.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 350, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=350)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 350
        simHost.queue_player_moves_str(3, '5,4->4,4  none  4,4->3,4->4,4->4,3->4,2->4,1->4,2->4,1->3,1  none  none  none  none  none  none  none  none  none  0,19->1,19->1,18->0,18->0,17->1,17->2,17')  # replay moves: agds
        # simHost.queue_player_moves_str(general.player, '10,5->9,5->9,4  13,5->13,4->12,4->11,4->10,4->9,4->8,4->7,4->6,4->5,4->4,4->3,4->4,4->5,4->5,3->6,3->7,3->8,3->8,4->8,5->8,6->7,6->6,6->6,7')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        # the imported bot_cur_path is the wrong attack line built on the
        # incorrect 2,8 general guess - start empty so the bot replans from
        # scratch exactly like a fresh evaluation.
        bot.curPath = None

        self.begin_capturing_logging()
        # The probe IS the move whenever it can route (ECONOMY_README.md
        # probing-army rule): the 96 sweeps west along the row-17/18 fog
        # corridor into enemy land on its committed fog waypoints. Since the
        # no-probe-cities rule the sweep interleaves with other systems - a
        # winning all-in yields individual turns to an executable WCA contest
        # plan, and the contest gather can advance the SAME stack between
        # probe turns (observed t359: contest step 9,17->8,17 inside the
        # sweep). So per-system move chaining is not the contract; the
        # contract is that the STACK keeps sweeping: reconstruct its path
        # through every submitted move and require sustained westward
        # progress, plus the no-probe-cities rule on actual probe moves.
        turnMoves: list[Move | None] = []
        probeMoves: list[Move] = []

        def watch_turn() -> None:
            move = simHost.sim.moves[general.player]
            turnMoves.append(move)
            probeLine = next((line for line in bot.viewInfo.infoLines if line.startswith('PROBE-HUNT move ')), None)
            if probeLine is not None and move is not None:
                probeMoves.append(move)
                dest = move.dest
                self.assertFalse(
                    dest.isCity and not dest.isGeneral and not map.is_tile_on_team_with(dest, general.player),
                    f't{simHost.sim.turn}: probe move {move} lands on non-team city {dest} - probes never capture cities')

        simHost.run_between_turns(watch_turn)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)
        # exact first-move evidence: the idle 96 at (11,19) is picked as the
        # probe and takes its first two fog-sweep steps - the rally this test
        # exists to pin.
        self.assertIsNotNone(turnMoves[0], 't350: the probe must submit its first sweep step')
        self.assertEqual(map.At(11, 19).tile_index, turnMoves[0].source.tile_index, f't350 move {turnMoves[0]}')
        self.assertEqual(map.At(11, 18).tile_index, turnMoves[0].dest.tile_index, f't350 move {turnMoves[0]}')
        self.assertIsNotNone(turnMoves[1], 't351: the probe must keep sweeping')
        self.assertEqual(map.At(11, 18).tile_index, turnMoves[1].source.tile_index, f't351 move {turnMoves[1]}')
        self.assertEqual(map.At(10, 18).tile_index, turnMoves[1].dest.tile_index, f't351 move {turnMoves[1]}')
        # Reconstruct the probe stack's path through ALL submitted moves: each
        # link departs the tile the previous link landed on, regardless of
        # which system (probe vs contest gather) submitted that turn's step.
        # Observed fixed-bot sweep t350-t361: 11,19->11,18->10,18->10,17->9,17
        # ->8,17->8,16->7,16 - eight straight westward/southwest steps.
        sweep: list[Move] = []
        cursor = turnMoves[0]
        sweep.append(cursor)
        for move in turnMoves[1:]:
            if move is not None and move.source.tile_index == cursor.dest.tile_index:
                sweep.append(move)
                cursor = move
        self.assertGreaterEqual(len(sweep), 7,
                                f'the rallied probe stack must keep sweeping deep into enemy fog, got {[str(m) for m in sweep]}')
        lastTile = sweep[-1].dest
        self.assertLessEqual(lastTile.x, 9,
                             f'probe sweep must reach deep enemy fog (west of the start), ended at {lastTile.x},{lastTile.y}')
        self.assertGreaterEqual(len(probeMoves), 4,
                                f'expected the probe system itself to keep submitting sweep steps, got {[str(m) for m in probeMoves]}')

    def test_should_dive_promptly_when_winning_all_in_without_idle_probe_army(self):
        # Same repro as test_should_rally_idle_large_army_forward_when_winning_all_in
        # (kJ8A40DYd t350) but with the 96 at (11,19) wiped out of both map
        # copies, isolating the second failure the user flagged live: with no
        # out-of-play probe army available, the winning all-in must BEGIN
        # attacking / diving with the army it already has (~100ish) instead of
        # repeatedly recalculating all-in gathers and consolidating ever more
        # army while never attacking - the churn hands the enemy time to plan
        # a flank all-in and builds one exploitable mega-blob.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = 'GameContinuationEntries/should_rally_idle_large_army_forward_when_winning_all_in___kJ8A40DYd---5--350.txtmap'
        trueMapFile = 'GameContinuationEntries/should_rally_idle_large_army_forward_when_winning_all_in___kJ8A40DYd---5--350.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 350, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=350)

        # wipe the 96 out of BOTH copies so no probe candidate exists
        map.At(11, 19).army = 1
        rawMap.GetTile(11, 19).army = 1

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(3, '5,4->4,4  none  4,4->3,4->4,4->4,3->4,2->4,1->4,2->4,1->3,1  none  none  none  none  none  none  none  none  none  0,19->1,19->1,18->0,18->0,17->1,17->2,17')  # replay moves: agds
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.curPath = None

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_dive_promptly_when_winning_all_in_without_idle_probe_army")

    def test_should_not_probe_hunt_or_dance_when_general_known(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # random.shuffle(tile.adjacents) at map load makes BFS/distmap tie-breaks nondeterministic;
        # pin the seed per the stealth-test precedent so assertions are stable.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_not_probe_hunt_or_dance_when_general_known___ti85TZJTh---7--928.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_probe_hunt_or_dance_when_general_known___ti85TZJTh---7--928.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 928, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=928)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 928
        simHost.queue_player_moves_str(1, '7,7->7,6->8,6  none  none  none  none  3,31->3,30->4,30  5,30->4,30  11,30->10,30->9,30->8,30->7,30->6,30->5,30->4,30  none  18,19->17,19->16,19->15,19->14,19->14,20->13,20->12,20->12,19')  # replay moves: removethisname
        # simHost.queue_player_moves_str(general.player, '7,11->7,10  3,13->3,14->3,15->2,15->2,16->3,16->4,16->3,16  7,10->8,10  9,24->10,24  3,3->4,3  3,16->4,16->5,16->5,17->5,18->5,19->6,19->7,19  8,23->7,23->7,24  5,24->6,24->6,25  4,5->3,5  8,10->7,10->7,11')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        # User directive for this repro (live game ti85TZJTh t928): "run 20 moves, assert
        # no repetitions. We should be slamming that 200 towards his general the whole time."
        # The live dance was three systems fighting: probe-hunt yanked the 228 into random
        # neutral fog (backwards, flickering on/off turn to turn as fog-dist eligibility
        # flapped), the PCST 45-turn gather yanked it back home, and the hunt launch gate
        # refused to engage below the full fog-defense estimate. With the probe correctly
        # suppressed (the general position is a single collapsed candidate - there is nothing
        # left to triangulate), every move must be forward progress: no exact move may repeat
        # and no move may immediately reverse the previous one.
        appliedMoves = []
        for appliedMove in simHost.sim.players[general.player].move_history:
            if appliedMove is None:
                appliedMoves.append(None)
                continue
            appliedMoves.append(((appliedMove.source.x, appliedMove.source.y), (appliedMove.dest.x, appliedMove.dest.y)))

        seenMovePairs = set()
        previousPair = None
        for turnIdx, pair in enumerate(appliedMoves):
            if pair is None:
                previousPair = None
                continue
            self.assertNotIn(
                pair,
                seenMovePairs,
                f'move {pair[0]}->{pair[1]} repeated at index {turnIdx} - oscillation dance is back')
            seenMovePairs.add(pair)
            if previousPair is not None:
                self.assertFalse(
                    pair[0] == previousPair[1] and pair[1] == previousPair[0],
                    f'move at index {turnIdx} immediately reverses the previous move: '
                    f'{previousPair[0]}->{previousPair[1]} then {pair[0]}->{pair[1]}')
            previousPair = pair

        # the 228 mega-stack is the entire offensive future of this position: the very first
        # move must start it toward the enemy general, not shuffle home tiles.
        self.assertIsNotNone(appliedMoves[0], 'turn 928 must produce a move')
        self.assertEqual(
            (7, 11),
            appliedMoves[0][0],
            'the first move must launch the 228 mega-stack at (7,11) toward the enemy general, '
            'not dance interior tiles while the enemy fortress grows')

    def test_should_not_reverse_committed_stealth_route_for_city_gather_defense(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # Pin adjacency ordering so the threat/gather tie-breaks that select the bad
        # defense leaf are stable regardless of which tests ran before this continuation.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        mapFile = 'GameContinuationEntries/should_not_reverse_committed_stealth_route_for_city_gather_defense___D48mSlH5o---0--432.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_reverse_committed_stealth_route_for_city_gather_defense___D48mSlH5o---0--432.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 432, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=432)
        # serialized island_ids orphan fog tiles and crash island rebuild; the standard
        # fresh island build from map init reproduces them fine (see sibling continuation tests).
        rawMap.resume_data.pop('island_ids', None)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
        # replay moves for the 25 turns after turn 432
        simHost.queue_player_moves_str(1, '12,10->13,10->14,10->14,11  2,1->2,2  1,2->2,2->3,2->4,2->4,3  14,11->14,12->15,12->15,13->16,13->16,14->16,15->17,15->18,15->18,14->19,14->19,13')  # replay moves: CMO2026
        # The t432 txtmap is pre-resolution but its serialized committed route is already
        # post-move. Apply the in-flight t432 bot order with botInitOnly so route execution
        # does not advance a second step before the first controlled t433 decision.
        simHost.queue_player_moves_str(general.player, '7,11->6,11')
        # proof
        # simHost.queue_player_moves_str(general.player, '6,11->6,10->5,10->4,10->3,10->2,10')
        # simHost.queue_player_moves_str(general.player, '7,11->6,11->7,11  15,11->15,10  7,11->8,11->9,11->10,11  19,15->19,14->19,13->18,13->18,12->18,11->18,10->17,10')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        simHost.execute_turn(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25)
        simHost.init_only = False
        # The first controlled decision is live turn 433. The committed WRP route must
        # keep stepping west; live instead let a city-defense gather reverse the 55-stack
        # 6,11 -> 7,11, abort the route, and then walk the attack mass back east.
        simHost.set_move_assertions([
            (map.At(6, 11), map.At(6, 10)),
            (map.At(6, 10), map.At(5, 10)),
            (map.At(5, 10), map.At(4, 10)),
            (map.At(4, 10), map.At(3, 10)),
            (map.At(3, 10), map.At(2, 10)),
        ])
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_should_dive_with_wrp_instead_of_cyclic_pcst(self):
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_dive_with_wrp_instead_of_cyclic_pcst___7yZ8kJv8e---0--796.txtmap'
        trueMapFile = 'GameContinuationEntries/should_dive_with_wrp_instead_of_cyclic_pcst___7yZ8kJv8e---0--796.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 796, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=796)
        # Reinforce our general without triggering the separate army-advantage all-in.
        general.army = 70
        rawMap.GetTile(general.x, general.y).army = general.army

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 796
        # simHost.queue_player_moves_str(general.player, '2,15->2,14->2,13->2,12->2,11')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, 'none  none  none  22,10->22,9')  # replay moves: dimmax
        # proof: the 342-stack can turn east into the row-12 corridor rather than
        # continuing north to (2,11), as the cyclic PCST did on live turn 799.
        # simHost.queue_player_moves_str(general.player, '2,15->2,14->2,13->2,12->3,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.run_background_work_synchronously = True

        self.begin_capturing_logging()
        simHost.set_move_assertions([
            (map.At(2, 15), map.At(2, 14)),
            map.At(2, 13),
            map.At(2, 12),
            map.At(3, 12),
        ])
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        # The sim runs an init no-move pass (receive_update_no_move) and then the real
        # move pass (make_move) for turn 796; both land in move_history and only the
        # move pass owns move-selection events like the sync WRP scopes.
        move_timer = next(move for move in reversed(bot.perf_timer.move_history) if move is not None and move.turn == 796)
        timings = move_timer.get_events_organized_longest_to_shortest(limit=30, indentSize=2)
        self.assertTrue(any(line.endswith('WRP hunt route (sync)') for line in timings), timings)
        self.assertTrue(any(line.endswith('Stealth WRP (sync)') for line in timings), timings)
        self.assertNoFriendliesKilled(map, general)

    def test_should_probe_inbound_flank_with_out_of_position_army(self) -> None:
        """Replay the longer window where the hunt can pull the flank defender out of position."""
        self.addCleanup(_restore_map_randomization, MapBase.DO_NOT_RANDOMIZE)
        MapBase.DO_NOT_RANDOMIZE = True
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_probe_inbound_flank_with_out_of_position_army___7yZ8kJv8e---0--796.txtmap'
        trueMapFile = 'GameContinuationEntries/should_probe_inbound_flank_with_out_of_position_army___7yZ8kJv8e---0--796.truemap.txtmap'
        map, general, _ = self.load_map_and_generals(trueMapFile, 796, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=796)
        # Match the short repro without triggering the separate army-advantage all-in.
        general.army = 70
        rawMap.GetTile(general.x, general.y).army = general.army

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # Replay ends at turn 824; opponents are AFK for the rest of this continuation.
        # simHost.queue_player_moves_str(general.player, '2,15->2,14->2,13->2,12->2,11  18,13->19,13->20,13->20,12  none  20,12->20,11->19,11  2,11->2,12->2,13->2,14->3,14->2,14->2,13  15,14->16,14  2,13->2,12->2,11  19,11->20,11  19,18->19,19  15,18->16,18  19,19->18,19->17,19  2,11->2,10->2,9  none  22,24->22,23')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, 'none  none  none  22,10->22,9->22,8->21,8->20,8->20,9->19,9->18,9->17,9->17,10->17,11->17,12->17,13->16,13->16,14->16,15->17,15->17,16->17,17->17,18->17,19->17,20->17,21->18,21->19,21->19,22')  # replay moves: dimmax
        # proof: keep the intercept, then take the western stack east along row 10
        # instead of reversing west and later spending the surviving defender on the hunt.
        # simHost.queue_player_moves_str(
        #     general.player,
        #     '2,15->2,14->2,13->2,12->3,12  15,18->16,18  14,15->15,15->15,14->16,14  '
        #     '3,12->3,13->4,13->4,14->5,14->6,14->6,13  18,13->17,13  '
        #     '6,13->6,12->7,12->8,12->9,12->9,13->10,13->11,13->12,13->12,12->12,11->12,10  '
        #     '19,21->18,21  12,10->13,10->14,10->15,10->15,11->15,12->16,12->17,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.run_background_work_synchronously = True

        # Desired behavior: the ~241 western stack replaces the pulled flank
        # defender by moving east along rows 10-12 instead of probe-hunting west,
        # and no defender stack is spent off (18,13)/(17,13) before it arrives.
        approachTiles = [map.At(15, 10), map.At(15, 11), map.At(15, 12), map.At(16, 12), map.At(17, 12),
                         map.At(18, 12), map.At(17, 11), map.At(17, 10), map.At(18, 10), map.At(18, 9),
                         map.At(19, 9), map.At(19, 13), map.At(20, 13), map.At(20, 12)]
        defenderTiles = {map.At(18, 13), map.At(17, 13)}
        replacementArrivalTurn: int | None = None

        def observe_flank_window() -> None:
            nonlocal replacementArrivalTurn
            if simHost.sim.turn > 835:
                # run_between_turns gets one extra post-game invocation at t836.
                return
            if replacementArrivalTurn is None and any(
                    tile.player == general.player and not tile.isGeneral and tile.army >= 120
                    for tile in approachTiles):
                replacementArrivalTurn = simHost.sim.turn
            if replacementArrivalTurn is not None:
                return
            move = simHost.sim.moves[general.player]
            if move is None or bot.defense_override_move:
                return
            if move.source not in defenderTiles or move.dest in defenderTiles or move.army_moved < 40:
                return
            threat = bot.threat
            threatInterception = (
                threat is not None
                and threat.path.tail is not None
                and threat.path.tail.tile == general
                and threat.path.start is not None
                and threat.path.start.tile.visible
                and threat.path.tileSet.intersection({move.source, move.dest}))
            if not threatInterception:
                self.fail(
                    f't{simHost.sim.turn}: defender {move.source} -> {move.dest} spent {move.army_moved} army '
                    'while the replacement had not reached the flank approach')

        simHost.run_between_turns(observe_flank_window)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=40)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNotNone(
            replacementArrivalTurn,
            'no friendly army >=120 reached the flank approach tiles during the window - '
            'the pulled defender was never replaced')
        self.assertLessEqual(
            replacementArrivalTurn, 828,
            f'replacement reached the approach at t{replacementArrivalTurn}, expected by t828')

    # Live game Human.exe-ffa-2026-12-08_16-26-23---6m_FEwuEN turn 811: the
    # PROBE-HUNT picked the idle 120-stack at (9,12) and pathed it into the
    # (10,14) enemy city (9,12 -> 9,13 -> 9,14 -> 10,14), then one turn later
    # re-scanned and abandoned that stack mid-route to start a NEW probe from
    # (14,5) at city (12,13) - the ~112-stack sitting on (9,13) was never
    # expended. This fixture resumes the live losing all-in itself
    # (bot_is_all_in_losing=True, counter=132 in the txtmap), so no artificial
    # mode latch is needed: the committed 120-probe must keep walking its
    # stack every turn instead of re-ranking and pulling a fresh army, which
    # is the live t811->t812 abandonment (9,12 stack parked at ~112 while a
    # new probe launched from the larger rear stack at (14,5)).
    def test_should_keep_active_probe_when_rear_army_becomes_larger(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(_restore_map_randomization, previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_fully_expend_probe_army_before_pulling_new___6m_FEwuEN---1--811.txtmap'
        trueMapFile = 'GameContinuationEntries/should_fully_expend_probe_army_before_pulling_new___6m_FEwuEN---1--811.truemap.txtmap'
        map, general, _ = self.load_map_and_generals(trueMapFile, 811, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=811)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 811
        # proof: the committed 120-probe keeps walking off (9,12) toward fog
        # every turn while the larger rear stack at (14,5) is never pulled -
        # the live bug switched to 14,5->14,6->13,6 at t812 and stranded the
        # ~112-stack on (9,13). Route verified deterministic under the pinned
        # seed; the t812->t813 step back is combat-forced rerouting on the
        # SAME committed head, not a re-pick.
        # simHost.queue_player_moves_str(general.player, '9,12->8,12  8,12->8,11  8,11->8,12  8,12->7,12  7,12->6,12  6,12->5,12')
        # simHost.queue_player_moves_str(general.player, '9,12->9,13  14,5->14,6->13,6->13,9')  # replay line for Human.exe
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'hmmmk'), '6,13->6,11->5,11->5,8->8,8->8,7->9,7->9,8->8,8  none  none  none')  # replay moves: hmmmk
        bot = self.get_debug_render_bot(simHost, general.player)
        # The fixture itself resumes is_all_in_losing=True with counter=132,
        # and losing all-ins keep WCA frozen (no ContestEnemyCity can appear),
        # so PROBE-HUNT owns the move every turn of the window.

        # Collect each turn's submitted move alongside the PROBE-HUNT lines so
        # the assertions can require the SAME stack to keep moving - every
        # turn's source must equal the previous turn's destination - without
        # pinning any particular route (the t813 combat step back may differ;
        # what must not differ is WHICH army is walking). viewInfo.infoLines is
        # reset by clear_for_next_turn, so each callback sees only that turn's
        # lines.
        turnMoves: list[Move] = []
        probeMoveLines: list[str] = []
        def watch_turn() -> None:
            move = simHost.sim.moves[general.player]
            if move is not None:
                turnMoves.append(move)
            for line in bot.viewInfo.infoLines:
                if 'PROBE-HUNT move' in line:
                    probeMoveLines.append(line)
        simHost.run_between_turns(watch_turn)

        self.begin_capturing_logging()
        # turns=5 advances game turns 811-816 (the loaded turn plus five more)
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # t811-t816 must keep executing moves off the SAME committed probe
        # head: (9,12) is picked once, then every turn's source is the
        # previous turn's destination - no fresh-stack re-rank may abandon it.
        # Exact evidence under the fixed code: t811 9,12->8,12, t812 8,12->8,11,
        # t813 8,11->8,12 (combat-forced step back on the same head),
        # t814 8,12->7,12, t815 7,12->6,12, t816 6,12->5,12.
        # Verified discriminating via diag_811_noreuse.py (out-of-repo patched
        # copy of get_probe_move with only the committed-source reuse block
        # removed): the same fixture submits 9,7->9,8 at t812 - breaking the
        # chain at the second move - and pulls the rear 14,5 stack at t816.
        self.assertEqual(6, len(turnMoves),
                         f'expected a submitted move every asserted turn, got {[str(m) for m in turnMoves]}')
        for i, move in enumerate(turnMoves):
            self.assertFalse(move.move_half,
                             f't{811 + i} probe step must be a full move to keep the same army, got {move}')
        # exact first-move evidence: the probe picks the forward 120-stack at
        # (9,12) - not the larger rear stack at (14,5)
        self.assertEqual(map.At(9, 12).tile_index, turnMoves[0].source.tile_index,
                         f't811 must start the probe on the forward stack at (9,12), got {turnMoves[0]}')
        # chained same-army source every turn: each move departs from where the
        # previous move landed (t812 exact evidence: source (8,12) == t811 dest)
        for i in range(1, len(turnMoves)):
            self.assertEqual(turnMoves[i - 1].dest.tile_index, turnMoves[i].source.tile_index,
                             f't{811 + i} broke the committed probe chain: previous move ended at {turnMoves[i - 1].dest} '
                             f'but this move departs {turnMoves[i].source} (full move: {turnMoves[i]})')
        self.assertGreaterEqual(
            len(probeMoveLines), 6,
            f'expected a PROBE-HUNT move line every asserted turn, got {probeMoveLines}')
        # the rear army was never pulled into the probe - it keeps its stack
        rearStack = map.At(14, 5)
        self.assertGreaterEqual(
            rearStack.army, 100,
            f'rear stack at 14,5 was stripped to {rearStack.army} - a fresh probe was pulled mid-route')


    def test_should_not_commit_wrp_hunt_while_enemy_invasion_active(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_commit_wrp_hunt_while_enemy_invasion_active___dYgHdSAzhf---0--75.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_commit_wrp_hunt_while_enemy_invasion_active___dYgHdSAzhf---0--75.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 8 turns after turn 75
        # simHost.queue_player_moves_str(general.player, '6,3->4,3->4,8->3,8')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '7,8->7,7->6,7->6,3->4,3')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        # The live txtmap was written after the bad commit. Rewind only that post-decision
        # state and restore the completed worker result that the txtmap format does not yet
        # serialize, so the first simulated decision is the same t75 hunt evaluation.
        bot.stealth_all_in = None
        bot.stealth_hunt_last_evaluation_turn = 70
        bot.stealth_hunt_last_evaluated_army = 14
        bot.stealth_hunt_last_evaluated_enemy_defense = 0
        route_coords = [
            (6, 3), (5, 3), (4, 3), (4, 4), (4, 5), (4, 6), (4, 7),
            (4, 8), (3, 8), (3, 9), (3, 10), (3, 11), (3, 12), (3, 13)]
        candidate_coords = [(2, 12), (3, 13), (2, 13), (4, 14)]
        bot.stealth_hunt_job = StealthWrpJob(
            generation=1,
            start_tile_index=bot._map.GetTile(6, 3).tile_index,
            done=True,
            result_tile_indexes=[bot._map.GetTile(x, y).tile_index for x, y in route_coords],
            target_tile_indexes=[bot._map.GetTile(x, y).tile_index for x, y in candidate_coords],
            initial_army=15,
            time_limit=1.0,
            submit_turn=70,
            duration_sec=0.0038,
            background_process=True)
        bot.stealth_hunt_target_player = enemyGeneral.player
        playerMap = simHost.get_player_map(general.player)

        committed_turns: list[int] = []

        def record_hunt_commitment():
            state = bot.stealth_all_in
            if state is not None and state.committed_route is not None:
                committed_turns.append(simHost.sim.turn)

        simHost.run_between_turns(record_hunt_commitment)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual([], committed_turns)


    def test_should_all_in_and_hold_enemy_city_when_up_big_on_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_all_in_and_hold_enemy_city_when_up_big_on_army___tSfer4S5L---1--658.txtmap'
        trueMapFile = 'GameContinuationEntries/should_all_in_and_hold_enemy_city_when_up_big_on_army___tSfer4S5L---1--658.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 658, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=658)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 35 turns after turn 658
        simHost.queue_player_moves_str(enemyGeneral.player, '5,12->4,12  0,9->0,12  6,13->5,13  5,14->5,13->4,13->4,12  2,13->2,12  4,7->4,9  5,7->5,8->4,8->4,9  0,15->1,15->1,12  0,12->0,11->1,11->1,10->9,10->9,11->10,11  6,10->6,9->8,9  10,11->11,11')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '15,11->15,9->13,9->13,10->12,10->12,11->9,11->9,10  12,13->10,13->10,11->9,11->9,10->8,10->8,9  16,6->16,7  18,9->18,10->16,10  16,7->16,8  15,10->16,10->16,8->14,8  8,9->8,10  15,7->15,8->13,8  8,10->7,10  13,8->13,9')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        initialEnemyCities = {c.coords for c in map.players[enemyGeneral.player].cities}
        allInTurns = []

        def record_all_in():
            if BotStateQueries.is_all_in(bot) or WinCondition.ContestEnemyCity in bot.win_condition_analyzer.viable_win_conditions:
                allInTurns.append(simHost.sim.turn)

        simHost.run_between_turns(record_all_in)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(len(allInTurns), 0, 'expected bot to go all-in / contest enemy cities when +95 army ahead and enemy just took 5th city')
        heldEnemyCities = [coords for coords in initialEnemyCities if map.At(coords[0], coords[1]).player == general.player]
        self.assertTrue(
            winner == general.player or len(heldEnemyCities) > 0,
            f'expected bot to kill enemy or capture and hold at least one enemy city from {sorted(initialEnemyCities)}, '
            f'got winner={winner}, heldEnemyCities={heldEnemyCities}, ourCities={[str(c) for c in map.players[general.player].cities]}')


# AllIn baseline history
# 15f 27p 4ig 26-11-17 after all-in incident fixes
