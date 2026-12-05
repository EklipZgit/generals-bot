import unittest

import logbook

import SearchUtils
from BotModules.BotExpansionOps import BotExpansionOps
from BotModules.BotExplorationOps import BotExplorationOps
from Directives import Timings
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.tile import Tile, TILE_FOG
from base.client.map import MapBase
from bot_ek0x45 import EklipZBot


class FlankTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_expansion_matrix_values = True
        bot.info_render_general_undiscovered_prediction_values = False
        bot.info_render_leaf_move_values = True
        bot.info_render_army_emergence_values = False

        return bot

    def test_should_not_over_gather_to_flank(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_gather_to_flank___wMQvr_kVV---1--101.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 101, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=101)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        self.assertOwned(-1, playerMap.GetTile(5, 14))
        self.assertOwned(-1, playerMap.GetTile(5, 12))

    def test_should_launch_with_less_army_on_questionable_flank(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_with_less_army_on_questionable_flank___rNJJy-29s---1--150.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,2->13,2->13,4->12,4->12,6->10,6->10,9->11,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

    def test_should_never_all_in_with_questionable_flanks_incoming(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_all_in_with_questionable_flanks_incoming___7vu5tSibJ---0--272.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 272, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=272)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertPlayerTileVisibleAndCorrect(19, 6, simHost.sim, general.player)
        # TODO do we actually care about this? Yeah, probably....
        # self.assertPlayerTileVisibleAndCorrect(4, 2, simHost.sim, general.player)

    def test_should_not_loop_on_proactive_flank_vision_defense(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_proactive_flank_vision_defense___91JLhPno7---0--296.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 296, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=296)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertNoRepetition(simHost)

    def test_should_not_make_flank_vision_moves_against_visible_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_make_flank_vision_moves_against_visible_tiles___9fI5z--ww---0--152.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 152, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=152)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        def moveChecker():
            move = BotExplorationOps.find_flank_defense_move(bot, set())
            if move is not None:
                allVis = True
                for t in move.dest.adjacents:
                    if not t.visible:
                        allVis = False
                self.assertFalse(allVis, f'{move} returned which didnt reveal fog....')

                simHost.queue_player_move(general.player, move)

        simHost.run_between_turns(moveChecker)
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=5)

        self.assertOwned(-1, playerMap.GetTile(17, 11), 'shouldnt have captured 17,11')

# 0f, 2p
# 0f, 4p
# 0f, 5p after fixing flank calculation back to only including fog matrix areas...

    # RED repro: the bot must leave the general by t152, direct the same stack
    # west by t155, and hold a western staging capture by t169 while the main
    # launch route is still low-value - currently no west-flank launch
    # candidate/priority exists, so the early-launch assert fails. Remove
    # @unittest.expectedFailure once west-flank launches compete in
    # expansion/knapsack selection.
    @unittest.expectedFailure
    def test_should_start_west_flank_launch_early_when_main_route_is_low_value(self):
        # Bot vision/state reconstructed from the turn-115 snapshot by replaying both sides to t150.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_start_west_flank_launch_early_when_main_route_is_low_value___UD-FswSiV---1--150.txtmap'
        trueMapFile = 'GameContinuationEntries/should_start_west_flank_launch_early_when_main_route_is_low_value___UD-FswSiV---1--150.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 19 turns after turn 150
        simHost.queue_player_moves_str(0, 'none  12,15->12,14->12,15  none  none  3,2->4,2  3,3->4,3  3,4->2,4  3,5->3,6->2,6->1,6  3,7->4,7->5,7->6,7->6,8  5,8->6,8->7,8->7,9  4,9->5,9')  # replay moves: Brunzyyyyy
        # simHost.queue_player_moves_str(general.player, '15,14->15,15  12,10->11,10  19,0->18,0->18,1->17,1->17,2  18,2->17,2->16,2  18,6->17,6->16,6  16,8->16,7->16,6->15,6  15,1->16,1->16,2  17,5->16,5->15,5  13,4->14,4->15,4')  # replay line for Human.exe
        # proof: the VERIFIED executable west-flank line on this fixture. The
        # proof goes south first because the two tiles immediately west of the
        # general (15,2 and 14,2) are mountains, and mountain 8,2 blocks the
        # row-2 line further west. The intended test asserts route DIRECTION
        # (leave early, same stack heads west, take staging) - not the initial
        # hop, which the main route may share - and the path may widen onto
        # x4/x5 tiles the opponent later claims:
        #   16,2->16,3->15,3->14,3->13,3->13,2->12,2->11,2->10,2->9,2->9,3->8,3->7,3->6,3->5,3->4,3->3,3
        # simHost.queue_player_moves_str(general.player, '16,2->16,3->15,3->14,3->13,3->13,2->12,2->11,2->10,2->9,2->9,3->8,3->7,3->6,3->5,3->4,3->3,3')  # proof west flank launch

        # The asserted contract is directional, not a magic route: the SAME
        # stack must leave the general by t152 (before the t180 main launch
        # window), be heading west (decreasing x into the y<=4 staging band)
        # by t155, and a western staging tile must be ours at t169.
        westStagingTargets = ((3, 2), (3, 3), (3, 4), (3, 5), (3, 6), (4, 2), (4, 3), (2, 4))
        departureTurn: int | None = None
        westboundTurn: int | None = None
        spearAt: Tile | None = None
        capturedWestStaging: tuple[tuple[int, int], ...] = ()

        def observe_launch() -> None:
            nonlocal departureTurn, westboundTurn, spearAt, capturedWestStaging
            turn = simHost.sim.turn
            if turn == 169:
                capturedWestStaging = tuple(
                    (x, y) for x, y in westStagingTargets
                    if map.At(x, y).player == general.player)
            if not 150 <= turn <= 155:
                return
            move = simHost.sim.moves[general.player]
            if move is None:
                return
            if departureTurn is None and move.source == general and not move.move_half:
                departureTurn = turn
                spearAt = move.dest
            elif spearAt is not None and move.source == spearAt and not move.move_half:
                spearAt = move.dest
                if (move.dest.x < move.source.x and move.dest.x <= 14
                        and move.dest.y <= 4 and move.army_moved >= 12):
                    westboundTurn = turn

        simHost.run_between_turns(observe_launch)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertIsNotNone(
            departureTurn,
            'expected a move sourced at the general by t152, before the t180 main window')
        self.assertLessEqual(
            departureTurn, 152,
            f'general departed too late for an early west launch: t{departureTurn}')
        self.assertIsNotNone(
            westboundTurn,
            'expected the launched stack heading west (decreasing x, dest.x <= 14, dest.y <= 4, army >= 12) by t155')
        self.assertTrue(
            bool(capturedWestStaging),
            f'expected a captured western staging tile by t169 from {westStagingTargets}; captured: {capturedWestStaging}')
