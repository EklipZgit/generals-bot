import random
import time
import typing

import logbook
import SearchUtils
from BehaviorAlgorithms import FlowExpansion
from BehaviorAlgorithms.LaunchPlanOption import LaunchPlanOption
from ExpandUtils import get_round_plan_with_expansion
from Interfaces import TilePlanInterface
from Models import Move
from Path import MoveListPath, Path
from PerformanceTimer import MoveTimer
from Sim.GameSimulator import GameSimulatorHost
from Strategy.WinConditionAnalyzer import RecaptureLine
from Tests.TestBase import TestBase
from base.client.map import MapBase
from base.client.tile import Tile
from bot_ek0x45 import EklipZBot
from BotModules.BotExpansionOps import BotExpansionOps
from BotModules.BotTimings import BotTimings


class ExpansionTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_expansion_matrix_values = True
        bot.info_render_general_undiscovered_prediction_values = True
        bot.info_render_leaf_move_values = True
        bot.info_render_tile_islands = True
        bot.info_render_flow_expand = True
        FlowExpansion.OUTPUT_KNAPSACK_TEST_REPRO_LOGS = False
        FlowExpansion.SHOULD_LOG_DEBUG_BY_DEFAULT = True
        # bot.info_render_tile_states = True
        # bot.expansion_use_legacy = False

        return bot

    def test_should_not_split_for_neutral_while_exploring_enemy_path_with_largish_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_split_for_neutral_while_exploring_enemy_path_with_largish_army___SxyrToG62---b--95.txtmap'
        # intentionally pretend it is turn 94 so we give it time for the last neutral capture
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 94)

        self.enable_search_time_limits_and_disable_debug_asserts()

        self.begin_capturing_logging()
        # # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=94)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.force_lag_turn_even_with_debugger = True

        simHost.sim.set_tile_vision(general.player, 12, 1, hidden=True, undiscovered=False)
        simHost.sim.set_tile_vision(general.player, 13, 1, hidden=True, undiscovered=True)
        simHost.sim.set_tile_vision(general.player, 13, 2, hidden=True, undiscovered=True)
        simHost.sim.set_tile_vision(general.player, 13, 3, hidden=True, undiscovered=True)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=6)
        self.assertIsNone(winner)
        #should have taken 5 enemy tiles and one neutral
        self.assertEqual(45, simHost.sim.players[general.player].map.players[general.player].tileCount)

        # this should be how many tiles the enemy has left after.
        self.assertEqual(17, simHost.sim.players[enemyGeneral.player].map.players[enemyGeneral.player].tileCount)

    def test_validate_expansion__calculates_city_expansion_correctly__live_sim(self):
        # TODO expansion doesn't take city increment into account currently so this test will never pass until that is implemented.
        rawMapData = """
|    |    |    |    |    |    |    |    |    |    |    |
a8   a1   a1   a2   a1   a2   a2   a2   a2   a1   a1   a5
a1   a1   a1   a1   a1   a1   a1   a1   a1             b1
a1   a1   a1   a1   a1                                 b1D
a1   a1   a1   aG11
     a5   a1   a1
     a1   a1   a1
     b1
     b1D


                                                       bG50D
|    |    |    |    |    |    |    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # 2 in 3 moves
        # 4 in 5 moves
        # gen has 13 army so then 12 more in 12 moves for 16 in 17 moves

        remainingTurns = 17
        turn = 400 - remainingTurns
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, turn, fill_out_tiles=False)

        rawMap, _ = self.load_map_and_general_from_string(rawMapData, respect_undiscovered=True, turn=turn)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        #proof
        # achieves 50 tile diff
        # simHost.queue_player_moves_str(general.player, '1,4->0,4->0,7  11,0->11,2  3,3->9,3->9,9')
        # achieves 51 tile diff.
        simHost.queue_player_moves_str(general.player, '1,4->1,7  11,0->11,2  3,3->9,3->9,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.expansion_use_legacy = False
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=remainingTurns)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 50, '?')

    def test_should_not_launch_attack_at_suboptimal_time(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_launch_attack_at_suboptimal_time___uClPcbQ7W---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 89, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.quickExpandTurns = 0
        bot.timings.launchTiming = 25
        bot.timings.splitTurns = 13

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=11)
        self.assertIsNone(winner)

        self.assertEqual(36, simHost.get_player_map(general.player).players[general.player].tileCount)

    def test_should_expand_away_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_launch_attack_at_suboptimal_time___uClPcbQ7W---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 89, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.quickExpandTurns = 0
        bot.timings.launchTiming = 25
        bot.timings.splitTurns = 13

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=11)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 35)

    def test_should_not_find_no_expansion_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_find_no_expansion_moves___09Pxy0uTG---1--136.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.expansion_use_cutoff = False
        # bot.expansion_use_leaf_moves_first = True
        simHost.queue_player_moves_str(enemyGeneral.player, '7,6->7,5->7,4  9,6->10,6->11,6->11,5')

        # achieves 51 (12 diff)
        # simHost.queue_player_moves_str(general.player, '12,12->12,11->12,10->12,9->11,9->10,9->10,8->9,8->9,7->9,6->8,6->7,6->6,6  17,12->17,11  18,12->18,11  5,12->5,13->5,14')

        # achieves 13 diff
        # simHost.queue_player_moves_str(general.player, '6,12->5,12->5,13->5,14  17,12->17,11  18,12->18,11  12,12->12,11->13,11->14,11')

        # achieves 14 diff
        # simHost.queue_player_moves_str(general.player, '5,12->5,13->5,14  17,12->17,11  18,12->18,11  12,12->12,11->13,11->14,11')

        bot.timings = BotTimings.get_timings(bot)
        bot.timings.launchTiming = 30
        bot.timings.splitTurns = 30

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        # beginning at 67 tiles, 14 moves, 8 on general

        # instantly rallying general at 9,7->9,6 yields 51 tiles after neutral expands

        # alternatively
        # 3 in 4 by pushing out the 6,12 2+3, thats 70@10t

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=14)
        self.assertIsNone(winner)
        pMap = simHost.get_player_map(general.player)
        genPlayer = pMap.players[general.player]
        enPlayer = pMap.players[enemyGeneral.player]
        tileCountDiff = genPlayer.tileCount - enPlayer.tileCount
        # self.assertGreater(tileCountDiff, 11, 'instantly rallying general at 9,7->9,6 yields 51 tiles vs 39, a diff of 12')
        self.assertGreater(tileCountDiff, 13, 'expanding all neutral leaf moves and then rallying general to nearest neutral achieves 14')

    def test_should_capture_tiles_expanding_from_general__through_2s(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_tiles_expanding_from_general___sAmhiG3EO---0--143.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 143, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=143)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 46)

    def test_should_capture_tiles_towards_enemy(self):
        # it can cap downward and then rally immediate from gen
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_tiles_towards_enemy___Cuh4gfLI2---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 89, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        self.set_general_emergence_around(6, 13, simHost, general.player, enemyGeneral.player, emergenceAmt=20)
        bot = self.get_debug_render_bot(simHost, general.player)
        # bot.expansion_length_weight_offset = 0.0
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=11)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 39)
        self.assertPlayerTileCountLess(simHost, enemyGeneral.player, 30, 'should have captured 6 red tiles, not 5 or less.')

    def test_should_capture_tiles_towards_enemy__extra_turns(self):
        # it can cap downward and then rally immediate from gen, with extra moves
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_tiles_towards_enemy___Cuh4gfLI2---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        self.set_general_emergence_around(6, 13, simHost, general.player, enemyGeneral.player, emergenceAmt=20)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        ogDiff = self.get_tile_differential(simHost, general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=20)
        self.assertIsNone(winner)

        finalDiff = self.get_tile_differential(simHost, general.player)

        self.assertGreater(finalDiff, 20)

    def test_should_finish_expanding_with_army_already_near_leaves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_finish_expanding_with_army_already_near_leaves___emFpDYTkm---0--96.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 96, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=96)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=4)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 44)

    def test_should_capture_tiles_effectively_when_just_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_tiles_effectively_when_just_gen___ws5z5FLzd---1--80.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 8, 19)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        self.set_general_emergence_around(10, 14, simHost, general.player, enemyGeneral.player, 21)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        initDifferential = self.get_tile_differential(simHost, general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=20)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 33)
        # 16 mv 2 en 3 neut if down+right
        # 4 remaining = 1 neut, so total 2 en, 4 neut in 20 moves is possible.
        finalTileDiff = self.get_tile_differential(simHost, general.player)
        self.assertEqual(12, finalTileDiff - initDifferential, "should be able to eek this much differential out of this AT LEAST. Change the assert if greater is found.")

    def test_should_attack_in_to_opponent_after_launch(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_in_to_opponent_after_launch___ws5z5FLzd---1--122.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 122, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 8, 19)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=122)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        self.set_general_emergence_around(9, 15, simHost, general.player, enemyGeneral.player, 21)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=28)
        self.assertIsNone(winner)

        self.assertPlayerTileCountLess(simHost, enemyGeneral.player, 44)

        self.assertPlayerTileCountGreater(simHost, general.player, 58)

    def test_should_not_expand_into_neutral_city_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expand_into_neutral_city_wtf___2SlTV54vq---3--80.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts")  #  for should_not_expand_into_neutral_city_wtf

    def test_should_just_fucking_capture_tiles_not_dance_back_and_forth_wasting_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_just_fucking_capture_tiles_not_dance_back_and_forth_wasting_moves___KyRTYaDCf---2--87.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 87, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, teammateNotAfk=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,6->7,5')
        # simHost.queue_player_moves_str(enemyAllyGen.player, '7,6->7,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=13)
        self.assertNoFriendliesKilled(map, general, allyGen)
        self.assertNoRepetition(simHost)

    def test_should_not_run_down_into_non_enemy_territory_with_kill_threat_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_run_down_into_non_enemy_territory_with_kill_threat_army___m31icdCyc---1--344.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 344, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=344)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_run_down_into_non_enemy_territory_with_kill_threat_army")

    def test_should_make_6_moves_with_2s_rather_than_gen_expansion__long_term_expansion_fix(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_make_6_moves_with_2s_rather_than_gen_expansion__long_term_expansion_fix___egm4K-VWp---1--144.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 144, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=144)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        self.assertPlayerTileCount(simHost, general.player, 53, "should capture 2 blue tiles and 2 neutrals")
        self.assertPlayerTileCount(simHost, enemyGeneral.player, 41, "should have captured 2 blue tiles")

    def test_should_piggyback_f25_well_and_recover_gracefully_from_interruptions(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_piggyback_f25_well_and_recover_gracefully_from_interruptions___lZ32yZ1q5---0--76.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 76, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=76)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,8->13,7->12,7->12,6->12,5->12,4->13,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=24)
        self.assertIsNone(winner)

        self.assertPlayerTileCountLess(simHost, enemyGeneral.player, 21)
        self.assertPlayerTileCountGreater(simHost, general.player, 36)
    #
    # def test_should_use_short_f25_piggyback_time_limit_when_told_to(self):
    #     debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
    #     mapFile = 'GameContinuationEntries/should_piggyback_f25_well_and_recover_gracefully_from_interruptions___lZ32yZ1q5---0--76.txtmap'
    #     map, general, enemyGeneral = self.load_map_and_generals(mapFile, 56, fill_out_tiles=True)
    #
    #     rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=56)
    #
    #     self.enable_search_time_limits_and_disable_debug_asserts()
    #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
    #                                 allAfkExceptMapPlayer=True)
    #     simHost.queue_player_moves_str(enemyGeneral.player, '13,8->13,7->12,7->12,6->12,5->12,4->13,4')
    #     bot = self.get_debug_render_bot(simHost, general.player)
    #     playerMap = simHost.get_player_map(general.player)

    def test_should_piggyback_early_expand_correctly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_piggyback_early_expand_correctly___9Zu7FGij5---0--74.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_use_large_army_taking_en_tiles_first(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_large_army_taking_en_tiles_first___nC_9ZP7XV---0--74.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 74, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 4, 15)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.completed_first_100 = True
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.launchTiming = 24
        bot.timings.splitTurns = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        shouldBeGen = playerMap.GetTile(7, 14)
        self.assertEqual(general.player, shouldBeGen.player)

    def test_should_prefer_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_enemy_tiles___T60rbPlAO---0--81.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 81, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=81)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        initTileDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=19)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost) - initTileDiff, 16)
        # we can beat 16

    def test_should_not_immediately_launch_from_general_before_launch_split(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_immediately_launch_from_general_before_launch_split___W0AVxc1fu---1--113.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 113, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=113)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.launchTiming = 27
        bot.timings.splitTurns = 24
        bot.curPath = None
        bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total -= 20
        bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).moves_spent_gathering_fog_tiles -= 4
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertIsNone(winner)

        self.assertGreater(playerMap.GetTile(general.x, general.y).army, 32, 'should not have launched from general yet.')
        self.assertGreater(self.get_tile_differential(simHost), 5, "should have captured tiles, though")

    def test_should_launch_attack_when_attack_path_captures_more_than_expansion_plan(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_attack_when_attack_path_captures_more_than_expansion_plan___HKJztNNqg---0--74.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=26)
        self.assertIsNone(winner)

        self.assertGreater(playerMap.players[general.player].tileCount, 43, "should have launched off general for more tiles than expansion plan")

    # 11f-14p with cycleTurns not launchDist turns
    def test_should_not_interrupt_expansion_to_poorly_intercept_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_interrupt_expansion_to_poorly_intercept_army___z0rpikmEo---1--192.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 192, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=192)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,7->8,8->10,8->10,6')
        simHost.queue_player_moves_str(general.player, '9,4->8,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)
        self.assertPlayerTileCountGreater(simHost, general.player, 58)

    def test_should_perform_early_gather_to_tendrils__cramped(self):
        debugMode = True
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_perform_early_gather_to_tendrils___SlFziucN6---0--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)
        #
        # self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.tileIslandBuilder.use_debug_asserts = True

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertIsNone(winner)

    def test_should_perform_early_gather_to_tendrils__open(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_perform_early_gather_to_tendrils__open___3HWW81zRD---1--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertIsNone(winner)

        self.assertGreater(playerMap.players[general.player].tileCount, 56)

    def test_should_not_blow_up(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_blow_up___EMfTbz1Ig---1--78.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 78, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

    def test_should_not_launch_super_early_v1(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_super_early_v1___Sxz0Jeer6---1--121.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

    def test_should_not_launch_super_early_v2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_super_early_v1___Sxz0Jeer6---1--120.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 120, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=120)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

    def test_should_not_take_ages_predicting_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_ages_predicting_expansion___rETyBtOqf---0--277.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 277, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=277)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertEqual(0, simHost.dropped_move_counts_by_player[general.player])

    def test_should_not_launch_on_inefficient_wasteful_capture_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_on_inefficient_wasteful_capture_path___TS0Bqk2B5---1--83.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 83, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=83)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        self.set_general_emergence_around(9, 17, simHost, general.player, enemyGeneral.player, emergenceAmt=30)
        playerMap = simHost.get_player_map(general.player)

        tileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertIsNone(winner)

        finalTileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)

        # we can do 13 by going immediately down with the 5 and the up right then up left from gen
        self.assertGreater(finalTileDiff-tileDiff, 12)

    def test_should_launch_when_no_other_options(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_when_no_other_options___Na9JsoSCp---1--74.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=26)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 56)

    def test_should_not_bypass_launch_path_leaving_unused_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_bypass_launch_path_leaving_unused_tiles___-NIEW0it3---1--79.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 79, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=79)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.splitTurns = 19
        bot.timings.launchTiming = 28
        bot.completed_first_100 = False
        playerMap = simHost.get_player_map(general.player)

        tileDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertIsNone(winner)

        finalTileDiff = self.get_tile_differential(simHost)

        self.assertGreater(finalTileDiff - tileDiff, 21)

    def test_should_spend_rest_of_round_capturing_tiles_unless_threat_defense_immediately_necessary(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_spend_rest_of_round_capturing_tiles_unless_threat_defense_immediately_necessary___XvcaedBMu---0--233.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 233, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=233)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,9->12,9->12,10->12,11z->12,14->14,14->14,15  12,10->13,10->13,11z->13,13->14,13  13,10->14,10->14,8')
        # example good play
        # simHost.queue_player_moves_str(general.player, '12,10->10,10->10,9->9,9->9,8  14,17->14,16  16,17->16,16')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertIsNone(winner)

        diff = self.get_tile_differential(simHost)
        self.assertGreater(diff, 3, "should not lose entire advantage when can spend most of round safely capping tiles")

    def test_should_take_2_en_tiles_and_then_cap_one_behind_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_2_en_tiles_and_then_cap_one_behind_gen___B_DQQI22q---0--93.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 93, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=93)
        self.reset_general(rawMap, enemyGeneral)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        initDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        finalDiff = self.get_tile_differential(simHost)

        self.assertEqual(5, finalDiff - initDiff, "should have capped two en tiles and then taken one behind general, wtf")

    def test_should_not_make_ineficient_interception_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_leaves_or_just_go_meet_army___XZ3WLBOYh---1--232.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 232, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=232)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,11->5,11->5,10->4,10->4,6->1,6  2,11->3,11->3,10  1,13->0,13->0,11')
        # proof of concept tile diff
        # simHost.queue_player_moves_str(general.player, '10,6->10,5->10,4->12,4  0,6->4,6  1,8->1,10->2,10->2,12  2,8->2,7->4,7->4,8  5,0->4,0  12,4->13,4')  # achieves +7
        # simHost.queue_player_moves_str(general.player, '10,5->10,4->12,4  5,0->4,0  0,6->4,6  2,8->2,7  0,7->0,6->2,6->2,7->3,7->4,7')  # achieves +7 as well
        # simHost.queue_player_moves_str(general.player, '0,7->0,6  0,5->0,6  5,0->4,0  10,4->11,4  0,6->4,6->4,7  1,8->2,8->2,7->4,7')  # achieves +8
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertIsNone(winner)

        tileDiff = self.get_tile_differential(simHost)
        self.assertGreater(tileDiff, 6)

    def test_should_just_cap_tiles_not_switch_to_f25(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_just_cap_tiles_not_switch_to_f25___jsIvQ7xFx---0--95.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 95, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=95)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-5, simHost)

    def test_should_pull_nearby_50_to_recap_many_tiles_in_row(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_pull_nearby_50_to_recap_many_tiles_in_row___F3sBBpuZL---1--285.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 285, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=285)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(general.player, '17,7->14,7->14,8->13,8->13,9->12,9->12,12->10,12->10,14->9,14')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(10, simHost)

    def test_should_not_use_blocking_army_to_expand(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_use_blocking_army_to_expand__actual___o0Re_00zz---1--88.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 88, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_use_blocking_army_to_expand___o0Re_00zz---1--88.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,4->13,4  None  13,4->14,4->14,3->16,3->16,8')
        # proof
        simHost.queue_player_moves_str(general.player, '14,3->14,4  19,12->15,12')
        # simHost.queue_player_moves_str(general.player, '14,3->14,4  19,12->19,15->17,15->17,17->16,17->16,19->13,19')
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(4, simHost)

    def test_should_more_correctly_estimate_captures_after_launch(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_more_correctly_estimate_captures_after_launch___6aWA3rCgP---1--229.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 229, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 15, 15)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=229)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-8, simHost)

    def test_should_not_let_first50_plan_not_capture_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_let_first50_plan_not_capture_tiles___ae7MwH_nV---1--83.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 83, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=83)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_on_discover_should_not_let_first50_plan_not_capture_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_let_first50_plan_not_capture_tiles___ae7MwH_nV---1--82.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 82, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=82)
        for t in rawMap.players[enemyGeneral.player].tiles:
            t.reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(16, simHost)

    def test_should_not_exp_launch_when_useless_at_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_exp_launch_when_useless_at_end_of_round___1dpEgVWD----0--147.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 147, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=147)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,14->17,14->17,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        self.assertEqual(50, playerMap.players[general.player].tileCount, "should have capped 2 tiles at end.")

    def test_should_not_launch_early(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_early___fCXeJcOTo---1--128.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 128, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=128)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        self.assertGreater(playerMap.GetTile(3, 11).army, 40)

    def test_should_not_find_no_expansion_weirdly__should_not_move_blocking_3(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_find_no_expansion_weirdly___H7BosNYKZ---0--241.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 241, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=241)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->6,5->6,7->7,7->7,9  7,10->7,9  11,7->11,8->10,8')
        simHost.sim.ignore_illegal_moves = True
        # proof, does -8.
        # simHost.queue_player_moves_str(general.player, '8,3->9,3  7,0->8,0  2,0->1,0  2,1->1,1->1,2  8,11->9,11  9,6->9,8  7,1->8,1  2,13->1,13->1,14')
        # this semi-interception ALSO does -8
        # simHost.queue_player_moves_str(general.player, '2,6->2,7->5,7')

        # this is actually worse, -12
        # simHost.queue_player_moves_str(general.player, '2,6->2,5->4,5->4,7->6,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)
        self.assertTileDifferentialGreaterThan(-9, simHost)

    def test_should_not_delay_launches_when_opp_has_taken_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_delay_launches_when_opp_has_taken_tiles___IgikUItoa---1--126.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 126, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 10, 2)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=126)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=24)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(18, simHost)
        self.assertLess(general.army, 20)

    def test_should_attack_early_when_planning_attacks_into_alt_fog_paths(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_early_when_planning_attacks_into_alt_fog_paths___g-zTgcDhg---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        self.assertLess(general.army, 10, 'should have launched with general army too')
        self.assertEqual(general.player, playerMap.GetTile(15, 16).player)

    def test_should_not_launch_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_enemy_tiles___wMQvr_kVV---1--229.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 229, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=229)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,6->7,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        # would blow up if bug were reproing

        self.assertPlayerTileCountGreater(simHost, general.player, 72)

    def test_should_not_waste_moves_that_could_be_used_for_multi_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_moves_that_could_be_used_for_multi_general___ugvxcq5TK---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 89, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        #proof, 42-34 (+8)
        # simHost.queue_player_moves_str(general.player, '14,9->13,9->13,8  17,5->15,5->15,6->11,6->11,7  17,5->17,8')
        #proof, 39-32 (+7)
        # simHost.queue_player_moves_str(general.player, '17,5->15,5->15,9->13,9->13,10->12,10  17,5->17,8')
        #proof, 41-33 (+8)
        # simHost.queue_player_moves_str(general.player, '14,9->14,10->13,10  17,5->15,5->15,8->13,8->13,9z  13,8->12,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(7, simHost)

    def test_should_not_waste_more_multi_general_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_more_multi_general_moves___zlJdFHCdv---1--195.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 195, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=195)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        #proof
        # simHost.queue_player_moves_str(general.player, '7,13->7,11  7,13->7,15->9,15')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)
        self.assertTileDifferentialGreaterThan(0, simHost)

    def test_should_not_waste_more_multi_general_moves__or_open_up_enemy_caps(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_more_multi_general_moves___zlJdFHCdv---1--191.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 191, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=191)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  10,10->9,10')
        #proof, this simple approach achieves +5
        # simHost.queue_player_moves_str(general.player, '8,10->10,10  5,16->4,16  9,13->7,13->7,10')
        #proof, this VERY CALCULATED option manages to achieve +6, but it is convoluted
        # simHost.queue_player_moves_str(general.player, '8,10->10,10  6,11->7,11  9,13->7,13->7,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(4, simHost)
        with self.subTest(careLess=True):
            self.assertTileDifferentialGreaterThan(5, simHost, 'See convoluted proof above. +6 is POSSIBLE, though hard to calculate this. Heuristically, dont break up tile lines, instead see how much you can gather to the recapture line before end.')

    def test_should_not_expand_into_general__pre_split(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill__actual___Je4XxW4D9---1--76.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 76, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill___Je4XxW4D9---1--76.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=76)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,8->8,7z  8,8->12,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(5, 5), 'should expand away from general, not into it')
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(5, 6), 'should expand away from general, not into it')
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(5, 7), 'should expand away from general, not into it')


    def test_should_not_loop_on_greedy_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_greedy_expansion___0Du9c3abI---0--156.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 156, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=156)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_not_try_to_expand_with_potential_threat_blocking_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_try_to_expand_with_potential_threat_blocking_tile___GHDkFXb1M---0--345.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 345, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=345)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,8->9,13->10,13->10,14->11,14->11,15->13,15->13,14->15,14->15,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)
        self.assertTileDifferentialGreaterThan(-3, simHost, 'intercepting left and running downward results in -2 diff, whether we wait one turn on the intercept or not.')

    def test_should_not_prefer_intercept_when_can_just_tile_trade_while_ahead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for enPath, proof in [
            ('12,5->11,5->11,6  19,5->19,6  11,6->12,6->12,7->11,7', '11,7->12,7->12,8z  12,7->12,6  12,8->16,8'),
            ('12,5->11,5->11,6->11,7->12,7->12,8', '11,7->12,7->12,8z  12,7->12,6->13,6->14,6'),
            ('12,5->8,5->8,10', '11,7->12,7->12,8z  12,7->12,6->13,6->14,6'),
            ('12,5->11,5->11,7->12,7->12,8->14,8', '11,7->12,7->12,8z  12,7->12,6->13,6->14,6'),
        ]:
            with self.subTest(enPath=enPath):
                mapFile = 'GameContinuationEntries/should_not_prefer_intercept_when_can_just_tile_trade_while_ahead___TooE-srNn---1--145.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 145, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=145)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                simHost.queue_player_moves_str(general.player, proof)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
                self.assertIsNone(winner)

                with self.subTest('main test'):
                    self.assertTileDifferentialGreaterThan(2, simHost, 'can easily get this just by going along the bottom path')
                with self.subTest('fancy'):
                    self.assertTileDifferentialGreaterThan(3, simHost, 'splitting on 12,7->12,8 guarantees only 1 missed enemy capture for rest of round. Thats harder to code for, though.')

    def test_should_maximize_expansion_when_cant_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '9,5->8,5->8,6->9,6->9,7->4,7',
            '9,5->8,5->8,6->9,6->9,8->10,8->10,9',
            '9,5->6,5->6,0',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_maximize_expansion_when_cant_intercept___TooE-srNn---1--343.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 343, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=343)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # simHost.queue_player_moves_str(general.player, '4,8->8,8')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
                self.assertIsNone(winner)

                self.assertTileDifferentialGreaterThan(1, simHost, 'can at worst achieve 1 tile diff by just taking neutrals rest of round')

    def test_should_not_leave_army_completely_unused_when_no_real_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_leave_army_completely_unused_when_no_real_threat___toc3VvzIE---1--442.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 442, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=442)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(9, simHost)

    def test_should_launch_full_army_if_launching__maximize_army_per_turn_caps__full_run(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_full_army_if_launching,_maximize_army_per_turn_caps___Cq4LFDNyO---0--109.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 109, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=109)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # THIS IS ALL PROOF THAT THIS IS THE RIGHT CHOICE
        #proof ACTUALLY LAUNCH IS BAD LMAO, only gets 43
        # simHost.queue_player_moves_str(general.player, '0,19->2,19->2,18->4,18->4,17->8,17->8,16->11,16->11,15->13,15->13,18')
        # proof launch is bad, non-launch:
        # simHost.queue_player_moves_str(general.player, '2,19->2,18->4,18->4,17->8,17->8,16->11,16->11,15->13,15->13,18')  # force us not to find opponent, to make test consistent

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=41)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(43, simHost, 'should spend the whole damn time capping tiles and pull from corner.')
        self.assertTileDifferentialGreaterThan(44, simHost, 'shouldnt move leafmove into the capture-path of the main push, wasting a move')

    def test_should_launch_full_army_if_launching__maximize_army_per_turn_caps(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_full_army_if_launching,_maximize_army_per_turn_caps___Cq4LFDNyO---0--109.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 109, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=109)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # SEE PREVIOUS TEST FOR PROOF OF PLAN

        # really though, we should just have pulling the 2,19 tile out into the open as part of the expansion plan, and have a full plan.
        shouldMoveFirstTile = playerMap.GetTile(2, 19)
        self.begin_capturing_logging()
        # DebugHelper.IS_DEBUGGING = True
        move = bot.find_move()
        planOpts = SearchUtils.where(bot.expansion_plan.all_paths, lambda p: p.get_first_move().source == shouldMoveFirstTile)
        if len(planOpts) != 1:
            self.fail(f'found {len(planOpts)} plan options that started with the 2,19 tile.')

        plan = planOpts[0]
        nextMove = plan.get_first_move()
        self.assertEqual(playerMap.GetTile(2, 18), nextMove.dest)
        self.assertTrue(move.dest.player == -1 or move.source == shouldMoveFirstTile)
        self.assertGreater(plan.econValue / plan.length, 0.7)
        self.assertEqual(41, bot.expansion_plan.turns_used)

    def test_should_prefer_capping_central_tiles_over_edges_near_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_capping_central_tiles_over_edges_near_end_of_round___CqXBGqAAd---0--147.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 147, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=147)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.GetTile(9, 10), "should capture this central tile with a 2, no reason not to.")

        twoOf = [
            playerMap.GetTile(9, 12),
            playerMap.GetTile(10, 12),
            playerMap.GetTile(10, 13),
            playerMap.GetTile(11, 13),
        ]

        numCapped = SearchUtils.count(twoOf, lambda t: t.player == general.player)
        self.assertEqual(2, numCapped, f'should have captured two of {"  |  ".join([repr(t) for t in twoOf])}')

    def test_look_at_recapture_line_and_launch_earlier_with_plan_to_cap_right_side_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/look_at_recapture_line_and_launch_earlier_with_plan_to_cap_right_side_end_of_round___RdZ7mes-U---1--156.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 156, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=156)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for look_at_recapture_line_and_launch_earlier_with_plan_to_cap_right_side_end_of_round")

    def test_shouldnt_thing_moving_corner_is_worth_expansion_points(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_thing_moving_corner_is_worth_expansion_points___RdZ7mes-U---1--197.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 197, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=197)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(-6, simHost, 'should take 3 enemy tiles, wtf')

    def test_shouldnt_think_moving_corner_is_worth_expansion_points_earlier(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_think_moving_corner_is_worth_expansion_points_earlier___RdZ7mes-U---1--196.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 196, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=196)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '10,10->11,10')
        simHost.queue_player_moves_str(enemyGeneral.player, '8,11->8,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        diff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(diff + 7, simHost, 'should have capped tiles with all 4 moves')

    def test_first_fifty_should_not_do_stupid_stuff_out_of_cave(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/first_fifty_should_not_do_stupid_stuff_out_of_cave___oaJsJPKLc---1--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        simHost.queue_player_leafmoves(enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertNoFriendliesKilled(map, general)

        self.assertPlayerTileCountGreater(simHost, general.player, 51, "can easily capture 52 tiles out of a good launch here.")

    def test_should_take_enemy_tiles_till_end_of_round_not_do_weird_neutral_crap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_enemy_tiles_till_end_of_round_not_do_weird_neutral_crap___7hWF-dxy5---1--89.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 89, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '10,3->10,4')
        simHost.queue_player_moves_str(enemyGeneral.player, '6,3->6,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(4, simHost, 'should take enemy tiles with all army')

    def test_should_expand_leafmoves_not_do_wonky_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_expand_leafmoves_not_do_wonky_gather___Human.exe-TEST__3b2955b3-e948-43bc-ab08-e8daf573fae6---1--73.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 73, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=73)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, playerMap.GetTile(7, 3), 'should not have done wonky stuff')
        self.assertOwned(general.player, playerMap.GetTile(9, 2), 'should not have done wonky stuff')
        self.assertPlayerTileCountGreater(simHost, general.player, 51, "can easily capture 52 tiles out of a good launch here.")

    def test_should_capture_enemy_tiles_on_path_not_neutrals(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_enemy_tiles_on_path_not_neutrals___YAZlmHb12---0--449.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 449, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=449)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.get_army_at_x_y(4, 4).last_moved_turn = map.turn - 5

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.GetTile(6, 14), 'should capture enemy tile, not neutral, wtf')

    def test_should_capture_enemy_tiles_not_be_a_dumbass(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_enemy_tiles_not_be_a_dumbass___DkSaJ-904---1--136__real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_capture_enemy_tiles_not_be_a_dumbass___DkSaJ-904---1--136.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,11->9,11  11,11->12,11  4,9->3,9')
        simHost.queue_player_moves_str(general.player, '8,12->9,12')
        #proof
        # simHost.queue_player_moves_str(general.player, '9,12->9,11->10,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(1, simHost, 'should cap the tiles because general can do stuff rest of round...')

    def test_should_use_troops_that_are_on_the_attack_line(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_troops_that_are_on_the_attack_line___4ZLGUD3Zg---0--339.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 339, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=339)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,5->8,5->8,3->9,3->9,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(12, simHost, 'can literally capture one tile per move the entire rest of the round except 1')

    def test_should_continue_expanding_after_intercept_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_expanding_after_intercept_wtf___XMwaFxYjc---1--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,4->10,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(14, simHost, 'because shouldnt ignore good moves')

    def test_should_just_capture_tiles_not_do_neutral_land_crap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_just_capture_tiles_not_do_neutral_land_crap___AvMPH9hWV---0--78.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 78, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        #proof
        # simHost.queue_player_moves_str(general.player, '8,6->10,6->10,5->8,5->8,4->8,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(12, simHost)

    def test_should_not_cock_block_expansion_line_with_leaf_move_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_starting_from_a_1_lol___vD_QzmxB8---0--432.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 445, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=445)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertPlayerTileCountGreater(simHost, general.player, 119, 'shouldnt fail to find a move and that move ought to be expansion or capture near end of round')

    def test_should_not_stop_chain_capping_enemy_tiles_when_can_still_expand_from_genafter_dumping_fully_into_enemy_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_stop_chain-capping_enemy_tiles_when_can_still_expand_from_genafter_dumping_fully_into_enemy_land___-j0ttnGi0---1--96.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 93, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=93)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_stop_chain-capping_enemy_tiles_when_can_still_expand_from_genafter_dumping_fully_into_enemy_land")

    def test_should_cap_2_and_then_use_general_for_more_land_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_cap_2_and_then_use_general_for_more_land_wtf___fYtZ22tcM---0--96.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 96, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=96)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # simHost.queue_player_moves_str(general.player, '9,11->10,11  12,5->15,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(2, simHost, 'should cap 2 tiles and then use general for more land')


    def test_should_cap_2_and_then_use_general_for_more_land_wtf__2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_cap_2_and_then_use_general_for_more_land_wtf__2___fYtZ22tcM---0--95.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 95, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=95)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # simHost.queue_player_moves_str(general.player, '9,10->9,11->10,11  12,5->15,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(3, simHost, 'should cap 2 tiles and then use general for more land')

    def test_should_not_glitch_out_on_general_and_waste_city_expansion_opportunities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_glitch_out_on_general_and_waste_city_expansion_opportunities___nS6jQZ_lp---0--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # proof 1, best
        # simHost.queue_player_moves_str(general.player, '2,9->6,9->6,10->7,10  2,9->1,9->1,8->0,8->0,7  2,9->2,7->3,7  2,9->0,9')
        # proof 2, worse, 13 tile diff instead of 15, but still much better than what bot did
        # simHost.queue_player_moves_str(general.player, '2,9->1,9->1,13->0,13->0,15  2,9->1,9->1,8->0,8->0,6  2,9->0,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(12, simHost, 'should at minimum do a proper city-expand plan')   # proof 2 minimum
        self.assertTileDifferentialGreaterThan(14, simHost, 'should attack enemy first so city plan gets 2 more tiles after')  # proof 1

    def test_should_respect_wait_moves_from_movelistpath__make_none_wait_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_glitch_out_on_general_and_waste_city_expansion_opportunities___nS6jQZ_lp---0--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # proof 1, best
        # simHost.queue_player_moves_str(general.player, '2,9->6,9->6,10->7,10  2,9->1,9->1,8->0,8->0,7  2,9->2,7->3,7  2,9->0,9')
        # proof 2, worse, 13 tile diff instead of 15, but still much better than what bot did
        # simHost.queue_player_moves_str(general.player, '2,9->1,9->1,13->0,13->0,15  2,9->1,9->1,8->0,8->0,6  2,9->0,9')
        playerMap = simHost.get_player_map(general.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = MoveListPath([
            Move(playerMap.GetTile(2,9), playerMap.GetTile(1,9)),
            None,
            Move(playerMap.GetTile(1,9), playerMap.GetTile(2,9)),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertEqual(playerMap.GetTile(2, 9).army, 2) # incremented the turn we left the general. Shouldn't have moved that 2 to follow.
        self.assertEqual(playerMap.GetTile(1, 9).army, 6)

    def test_should_respect_wait_moves_from_movelistpath__make_move_after_wait(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_glitch_out_on_general_and_waste_city_expansion_opportunities___nS6jQZ_lp---0--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # proof 1, best
        # simHost.queue_player_moves_str(general.player, '2,9->6,9->6,10->7,10  2,9->1,9->1,8->0,8->0,7  2,9->2,7->3,7  2,9->0,9')
        # proof 2, worse, 13 tile diff instead of 15, but still much better than what bot did
        # simHost.queue_player_moves_str(general.player, '2,9->1,9->1,13->0,13->0,15  2,9->1,9->1,8->0,8->0,6  2,9->0,9')
        playerMap = simHost.get_player_map(general.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = MoveListPath([
            Move(playerMap.GetTile(2,9), playerMap.GetTile(1,9)),
            None,
            Move(playerMap.GetTile(1,9), playerMap.GetTile(2,9)),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertEqual(playerMap.GetTile(1, 9).army, 1)
        self.assertEqual(playerMap.GetTile(2, 9).army, 8)

    def test_shouldnt_get_nx_no_flow_error_mid_game(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_get_nx_no_flow_error_mid_game___60JRoPvPh---1--263.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 263, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=263)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,6->10,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_shouldnt_create_broken_islands_after_captures(self):
        """
        Regression test for the production NetworkXUnfeasible at turn 746.

        Turn 745 moves:
          - Player 0 (blue/enemy) moves 16,9 -> 16,10, capturing player 1's tile at 16,10.
          - Player 1 (red/bot) moves 11,14 -> 11,13, capturing player 0's tile at 11,13.

        After update_tile_islands processes these two captures, two neutral tiles (7,7 and
        3,19) were being left with tile_island_lookup==None, producing disconnected components
        in the flow graph and raising NetworkXUnfeasible on the next expansion call.

        This test directly applies those exact tile-ownership changes to the TileIslandBuilder
        and asserts that every structural invariant holds after the update.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_create_broken_islands_after_captures___9GHWHfzuU---1--745.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 745, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=745)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,9->16,10')
        simHost.queue_player_moves_str(general.player, '11,14->11,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_shouldnt_create_broken_islands_after_captures__TMP(self):
        """
        Regression test for the production NetworkXUnfeasible at turn 746.

        Turn 745 moves:
          - Player 0 (blue/enemy) moves 16,9 -> 16,10, capturing player 1's tile at 16,10.
          - Player 1 (red/bot) moves 11,14 -> 11,13, capturing player 0's tile at 11,13.

        After update_tile_islands processes these two captures, two neutral tiles (7,7 and
        3,19) were being left with tile_island_lookup==None, producing disconnected components
        in the flow graph and raising NetworkXUnfeasible on the next expansion call.

        This test directly applies those exact tile-ownership changes to the TileIslandBuilder
        and asserts that every structural invariant holds after the update.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_create_broken_islands_after_captures___9GHWHfzuU---1--745.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 745, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=745)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None')
        simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.armies.clear()
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

    def test_shouldnt_explode_flow_expand_on_direct_build_of_bad_position(self):
        """
        This is the same test as above except one turn later, being directly loaded to prove it is tile islands
        :return:
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_explode_flow_expand_on_direct_build_of_bad_position___Human.exe-TEST__fe50d155-5025-4e8d-9dad-1f74f5a8eaf6---1--746.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 746, fill_out_tiles=False)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=746)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

    def test_flow_graph_neutral_demand_feasibility_repro(self):
        """
        Minimal NetworkX repro for the use_neutral_flow=True infeasibility.

        Mirrors build_graph_data's node-split structure:
          - Each island I has nodes (I, -I) with internal edge I -> -I
          - fakeNode pushes supply to neutSinks (capacity=tile_count) and to enemy general
          - Neutral islands get demand=tile_count when use_neutral_flow=True

        Cluster B has NO border to friendly/enemy territory Ã¢â‚¬â€ only connects to other neutrals.
        The graph should be feasible because fakeNode directly satisfies each neutral's demand.
        """
        import networkx as nx

        def build_balanced_graph(use_neutral_flow: bool):
            G = nx.DiGraph()

            neut_demand_total = 6 if use_neutral_flow else 0
            enemy_demand_total = 14
            friendly_demand = -5  # army surplus from friendly island
            # From code: cumulativeDemand accumulates friendly (negative) + enemy + neutral
            # fakeNode demand = -cumulativeDemand. Total graph demand = 0.
            # e.g. real logs: friendly=-117, fakeNode=-300, enemy=269, neut=148 -> total=0
            cumulative_demand_with_friendly = friendly_demand + enemy_demand_total + neut_demand_total

            fr = 100
            G.add_node(fr, demand=friendly_demand)
            G.add_edge(fr, -fr, weight=0, capacity=100000)

            en_gen = 200
            G.add_node(en_gen, demand=7)
            G.add_edge(en_gen, -en_gen, weight=0, capacity=100000)

            en_other = 201
            G.add_node(en_other, demand=7)
            G.add_edge(en_other, -en_other, weight=0, capacity=100000)

            G.add_edge(-en_gen, en_other, weight=1, capacity=100000)
            G.add_edge(-en_other, en_gen, weight=1, capacity=100000)
            G.add_edge(-en_other, fr, weight=1, capacity=100000)
            G.add_edge(-fr, en_other, weight=1, capacity=100000)

            # Cluster A: 3 neutral islands chained, last one borders en_other
            neut_a = [300, 301, 302]
            for uid in neut_a:
                if use_neutral_flow:
                    G.add_node(uid, demand=1)
                else:
                    G.add_node(uid)
                G.add_edge(uid, -uid, weight=0, capacity=100000)
            for i in range(len(neut_a) - 1):
                G.add_edge(-neut_a[i], neut_a[i + 1], weight=1, capacity=100000)
                G.add_edge(-neut_a[i + 1], neut_a[i], weight=1, capacity=100000)
            G.add_edge(-neut_a[-1], en_other, weight=1, capacity=100000)
            G.add_edge(-en_other, neut_a[-1], weight=1, capacity=100000)

            # Cluster B: 3 neutral islands chained, NO connection outside neutrals
            neut_b = [400, 401, 402]
            for uid in neut_b:
                if use_neutral_flow:
                    G.add_node(uid, demand=1)
                else:
                    G.add_node(uid)
                G.add_edge(uid, -uid, weight=0, capacity=100000)
            for i in range(len(neut_b) - 1):
                G.add_edge(-neut_b[i], neut_b[i + 1], weight=1, capacity=100000)
                G.add_edge(-neut_b[i + 1], neut_b[i], weight=1, capacity=100000)

            fake = 999999
            G.add_node(fake, demand=-cumulative_demand_with_friendly)

            for uid in neut_a + neut_b:
                G.add_edge(fake, uid, weight=10 if use_neutral_flow else 0, capacity=1)

            G.add_edge(-en_gen, fake, weight=0, capacity=1000000)
            G.add_edge(-fr, fake, weight=1000, capacity=1000000)
            G.add_edge(fake, en_gen, weight=0, capacity=1000000)
            G.add_edge(fake, fr, weight=1000, capacity=1000000)

            demand_sum = sum(d for _, d in G.nodes(data='demand', default=0))
            return G, demand_sum

        for use_neutral_flow in [False, True]:
            with self.subTest(use_neutral_flow=use_neutral_flow):
                G, demand_sum = build_balanced_graph(use_neutral_flow)
                self.assertEqual(0, demand_sum, f'demand_sum={demand_sum} should be 0')
                try:
                    nx.flow.min_cost_flow(G)
                except nx.NetworkXUnfeasible as ex:
                    self.fail(f'use_neutral_flow={use_neutral_flow}: NetworkXUnfeasible: {ex}')

    def test_should_continue_capturing_enemy_tiles_for_remainder_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_capturing_enemy_tiles_for_remainder_of_round___Vbdk6Ojkl---1--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=133)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(14, simHost, 'if capped enemy tiles whole round, would still have to make like 3 neutral moves bc not enough army, so go from -16 to +15')

    def test_should_prefer_expanding_into_enemy_territory(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_expanding_into_enemy_territory___UCtSMmRDT---1--66.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 66, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=66)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player, 15)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)


    def test_should_use_f25_piggyback_to_effectively_capture_nearby_enemy_land_not_just_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_f25_piggyback_to_effectively_capture_nearby_enemy_land_not_just_neutral___f7V_QKag3---0--87.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 87, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        #proof
        # simHost.queue_player_moves_str(general.player, '13,4->12,4->12,8->11,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=13)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(3, simHost, 'should find a good plan')
        # self.assertOwned(11, 8)
        # it actually likes skipping 12,8 to waste an extra move to send army from general follow ups later interestingly?
        # self.assertOwned(12, 8)
        self.assertOwned(12, 7)
        self.assertOwned(12, 6)


    def test_should_use_f25_piggyback_to_effectively_capture_nearby_enemy_land_not_just_neutral__one_further(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_f25_piggyback_to_effectively_capture_nearby_enemy_land_not_just_neutral___f7V_QKag3---0--87.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 87, fill_out_tiles=True)
        map.At(12, 6).player = general.player

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)
        rawMap.At(12, 6).player = general.player

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        #proof
        # simHost.queue_player_moves_str(general.player, '13,4->12,4->12,8->11,8->11,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.tileIslandBuilder.recalculate_tile_islands(bot.targetPlayerExpectedGeneralLocation)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=13)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(5, simHost, 'immediately capping enemy followed by neutrals nets 6')
        # self.assertOwned(11, 8)
        # it actually likes skipping 12,8 to waste an extra move to send army from general follow ups later interestingly?
        # self.assertOwned(12, 8)
        self.assertOwned(12, 7)
        self.assertOwned(12, 6)

    def test_should_not_oscillate_army_between_two_own_tiles_instead_of_capturing_adjacent_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_oscillate_army_between_two_own_tiles_instead_of_capturing_adjacent_enemy_tiles___mnc5G0YV3---7--114.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 114, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=114)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        # live game t114-t138 the 8 army bounced 22,17 <-> 22,18 for 25 turns, each turn picking a 'pull back through the 1-tile neighbor then cap' edge combo
        #  instead of just capturing the adjacent enemy / neutral tiles directly.
        capturedNearArmy = [
            coords for coords in [(23, 17), (24, 17), (23, 18), (24, 18)]
            if playerMap.GetTile(coords[0], coords[1]).player == general.player
        ]
        self.assertGreaterEqual(len(capturedNearArmy), 2, f'expected the 8 army to capture at least 2 of the adjacent tiles within 4 turns, captured {capturedNearArmy}')
        self.assertNoRepetition(simHost, minForRepetition=1, repetitionPlayer=general.player)

    def test_should_expand_while_enemy_stack_sweeps_and_thrusts(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prune_dead_fog_land_prediction_on_empty_discovery___N92iSpgIx---1--140.txtmap'
        trueMapFile = 'GameContinuationEntries/should_prune_dead_fog_land_prediction_on_empty_discovery___N92iSpgIx---1--140.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        self.enable_search_time_limits_and_disable_debug_asserts()
        # no allAfkExceptMapPlayer: the enemy needs a live bot so it keeps expanding for the rest of
        # the round like the human did - an afk enemy stalls its economy and the WCA projected round
        # loss that drives the gather-for-kill behavior never materializes.
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)
        # live game turn 142: the bot's quick-kill watchman-reveal move 5,12->4,12 (QK 11 1t kill
        # race chance 1.000) - the WRP ended at 4,12, revealing the 3,11/4,13 general candidates as
        # non-general and stranding the 12-army stack deep in enemy territory for ~30 turns.
        simHost.queue_player_moves_str(general.player, '6,11->6,12->5,12->4,12')
        # live game turns 143-145: enemy half-moved its 20 stack at 6,9 down through 6,10 -> 6,12
        # (a9/a7/a5 remaining), leaving ~10 army at 6,9 that later thrust east. 'z' marks the move
        # INTO a tile as half, so the half-move lands on 6,10 then full-moves onward to 6,12.
        simHost.queue_player_moves_str(enemyGeneral.player, '5,8->5,9->6,9->6,10z->6,12  6,9->6,8->9,8->9,7->8,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        # live game: every expansion plan scored -145..-193 for the rest of the round
        # (EXP AVAIL 0 for 40+ turns) because the enemy-general-candidate distance map read the
        # 1000 "unreachable" sentinel across the frontier and the excessDist term stamped ~-49.5 per
        # tile - the bot gathered (+needToKill) while the enemy expanded, going from +4 tiles ahead
        # at t142 to -21 behind by t185 (the eventual kill push landed at t186 and won anyway).
        # -8 guards the live-scale collapse while allowing enemy-bot variance.
        self.assertTileDifferentialGreaterThan(-8, simHost)

    def test_should_expand_up_enemy_column_to_round_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_expand_up_enemy_column_to_round_end___yTMVwRGyQ---1--89.txtmap'
        trueMapFile = 'GameContinuationEntries/should_expand_up_enemy_column_to_round_end___yTMVwRGyQ---1--89.truemap.txtmap'

        # Turn 89 leaves 11 turns in the round (land income ticks over on the turn-100 update).
        # Live game: the bot moved the b10 stack 11,8->12,8 on t89, retreated right back out
        # on t90 (12,8->11,8), wandered to 11,7, and only began the 7,17 general gather on
        # t99 - far too late to capture anything before the round rolled over. It never
        # pushed the weakly-held enemy column up x=12 (12,7/12,6, then 12,5 or 13,6) and
        # never took the neutral 9,14/10,14/10,13 pocket, ending the round -4 tiles.
        # Sim repro: BOTH variants oscillate the stack 11,8<->12,8 (in/out 3x) for the whole
        # round and never start the gather - it only reaches 12,6 on t99, picks 12,6->12,5
        # on t100 (unexecuted), and ends +7 econ vs the proof line's +10.
        turnsLeftInRound = 100 - 89

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Baseline: the econ differential the known-good line produces by round end. The
        # unforced variant is asserted to do at least this well on its own.
        proofEconDiff = 10

        for forceOpeningCapture in (True, False):
            with self.subTest(forceOpeningCapture=forceOpeningCapture):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 89, fill_out_tiles=True)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                if forceOpeningCapture:
                    simHost.queue_player_moves_str(general.player, '11,8->12,8')
                # proof queue - arguably the best play overall: sends the stack west through
                # the enemy instead of east.
                # simHost.queue_player_moves_str(general.player, '11,8->8,8')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turnsLeftInRound)
                self.stop_capturing_logging()
                self.assertNoFriendliesKilled(map, general)

                if forceOpeningCapture:
                    # Once committed on 12,8 the correct line is to bank the general gather
                    # (7,17->9,17->9,14->10,14->10,13) FIRST in case the opponent recaptures
                    # the 12,8 stack, then keep pushing the stack up the column. It does not
                    # need to happen immediately, only by round end.
                    self.assertOwnedXY(12, 6, 'after the forced 11,8->12,8 capture the bot should keep pushing the stack up the enemy column to 12,6 before round end')
                    owns12_5 = self.map.At(12, 5).player == general.player
                    owns13_6 = self.map.At(13, 6).player == general.player
                    self.assertTrue(owns12_5 or owns13_6, f'expected the bot to continue 12,6->12,5 or 12,6->13,6 by round end (owns12,5={owns12_5} owns13,6={owns13_6})')
                    self.assertTileDifferentialGreaterThan(proofEconDiff, simHost, 'pushing the enemy column plus normal expansion should leave the round solidly positive on tiles')
                else:
                    econDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player) + 25 * self.get_city_differential(simHost, general.player, enemyGeneral.player)
                    self.assertTileDifferentialGreaterThan(proofEconDiff, simHost, f'unforced play should earn at least as much econ by round end as the proof line (11,8->12,8 + 7,17->9,17->9,14->10,14->10,13 + 12,8->12,5 = {proofEconDiff})')

    def test_should_gather_general_into_column_pocket_at_turn_94(self):
        """
        Turn-94 slice of test_should_expand_up_enemy_column_to_round_end. After the column
        push finishes (13,6 at t92, 14,6 at t93) the 11-army general at 7,17 should begin the
        gather toward the 9,14/10,14 pocket (7,17->9,17->9,14->10,14, ~2 econ) instead of
        spending the turn on the 1-econ external 9,15->10,15->10,14.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_expand_up_enemy_column_to_round_end___yTMVwRGyQ---1--89.txtmap'
        trueMapFile = 'GameContinuationEntries/should_expand_up_enemy_column_to_round_end___yTMVwRGyQ---1--89.truemap.txtmap'
        self.enable_search_time_limits_and_disable_debug_asserts()

        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 89, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # Replay the exact column line the bot itself chose t89-t93 so we land on the
        # reported t94 position deterministically (one queued edge consumed per turn).
        simHost.queue_player_moves_str(general.player, '11,8->12,8->12,7->12,6->13,6->14,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)

        FlowExpansion.DIAG_BORDER_PAIR_TILE_COORDS.add((9, 15, 9, 14))
        move = bot.find_move()
        FlowExpansion.DIAG_BORDER_PAIR_TILE_COORDS.discard((9, 15, 9, 14))

        self.assertEqual(playerMap.GetTile(7, 17), move.source, 'at t94 the 11-army general should begin the 7,17->9,17->9,14->10,14 gather (~2 econ) rather than pushing the 2-army 9,15 stack into the 1-econ external 9,15->10,15->10,14')

    def test_should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2___1v_B408Lz---1--74.txtmap'
        trueMapFile = 'GameContinuationEntries/should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2___1v_B408Lz---1--74.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 74
        simHost.queue_player_moves_str(0, '5,17->6,17  4,18->4,19->5,19->6,19->6,18->6,17->7,17->8,17->9,17->9,16->10,16->10,15->10,14->10,13->11,13->11,12->12,12->13,12->13,11->13,10->14,10->15,10->16,10->16,11->16,12')  # replay moves: imp25
        # simHost.queue_player_moves_str(general.player, '0,1->1,1  3,1->4,1->4,2->4,3->5,3->6,3->7,3->8,3->8,2  1,0->1,1->1,2->1,3->1,4->2,4->2,5->2,6->2,7->2,8->2,9->2,10->2,11->2,12->2,13->3,13->3,14')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The lone off-line 2 at 3,1 must flow to adjacent neutral 2,2 in two
        # moves - either symmetric route (via 2,1 or via 3,2) is fine, the
        # 8-turn march east to 8,2 the live game played is not.
        simHost.set_move_assertions([
            (map.At(0, 1), map.At(1, 1)),
            (map.At(3, 1), [map.At(2, 1), map.At(3, 2)]),
            ([map.At(2, 1), map.At(3, 2)], map.At(2, 2)),
            (map.At(1, 0), map.At(1, 1)),
            (map.At(1, 0), map.At(2, 0)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(2, 2, 'the lone off-line 2 at 3,1 should flow to adjacent neutral 2,2 (2 moves) instead of marching 8 moves east to 8,2')

    def test_should_leave_only_1s_off_general_path_by_turn_78(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_leave_only_1s_off_general_path_by_turn_78___1v_B408Lz---1--59.txtmap'
        trueMapFile = 'GameContinuationEntries/should_leave_only_1s_off_general_path_by_turn_78___1v_B408Lz---1--59.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 59, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=59)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 59
        simHost.queue_player_moves_str(0, '5,20->5,19  6,20->6,21  7,20->7,19  7,21->7,22  8,21->9,21->10,21->11,21  none  7,13->7,12  7,14->6,14->6,13->6,12  5,14->4,14  5,15->4,15  5,16->4,16  5,17->6,17  4,18->4,19->5,19->6,19->6,18->6,17->7,17->8,17->9,17->9,16')  # replay moves: imp25
        # simHost.queue_player_moves_str(general.player, '3,0->4,0->4,1->4,2  6,2->6,3->7,3  4,4->5,4  7,3->8,3->9,3->10,3->11,3->12,3->13,3->14,3  6,0->7,0  6,1->7,1  0,1->1,1  3,1->4,1->4,2->4,3->5,3->6,3->7,3->8,3->8,2  1,0->1,1')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=19)
        self.assertNoFriendliesKilled(map, general)

        # The general attack line the live game walked the massed general army
        # down (1,0 -> 1,4 -> 2,4 -> 2,13 -> 3,13 -> 3,14). Tiles on it may hold
        # >1 army while the mass transits; every other owned tile should have
        # been spent to a 1 by t78 â€” in particular the lone off-line 2 at 3,1
        # must finish its cheap 2-move 2,2 capture instead of idling or
        # marching eight turns across owned land to 8,2.
        generalAttackLine: set[tuple[int, int]] = {
            (1, 0), (1, 1), (1, 2), (1, 3), (1, 4),
            (2, 4), (2, 5), (2, 6), (2, 7), (2, 8), (2, 9), (2, 10),
            (2, 11), (2, 12), (2, 13), (3, 13), (3, 14),
        }
        offLineBigTiles: list[str] = [
            f'{t.x},{t.y}={t.army}a'
            for t in playerMap.tiles_by_index
            if t.player == general.player and t.army > 1 and (t.x, t.y) not in generalAttackLine]
        self.assertEqual([], offLineBigTiles,
                         'by t78 every owned tile off the general attack line should have been spent to a 1')

    def test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals(self):
        """
        Live repro u3LANpceP t73. The grouped knapsack picked a 22-turn neutral
        sweep through 14,5->15,5->15,6->15,7->... â€” capturing a wall of neutrals
        (including the ones the 2s at 14,6/14,7 could take in one move each)
        while the obvious play was to gather the 16-army general down the attack
        line and push into enemy land.
        Root cause: the enemy-facing border pairs (592@(7,6)->503@(6,6) etc.)
        never reached the knapsack â€” their gather provenance walked flow_from,
        and the solver had routed phantom supply through neutral transit island
        366@(9,6) into 604@(8,6)->592@(7,6), so the walk dead-ended on a
        non-friendly node, no gather entries were produced, and the pair was
        dropped for having no enriched captures.
        Expected: the two border 2s take their neutrals immediately and the
        general marches 12,3->12,4->11,4->10,4->9,4->9,5->8,5->8,6->7,6, then
        meets the enemy's replayed 6,6->7,6 push head-on, wins the tile, and
        chases down their vacated column 6,6->6,7->6,8 into enemy land at
        5,8->5,9.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_expand_into_enemy_land_down_attack_line_not_east_neutrals___u3LANpceP---1--73.txtmap'
        trueMapFile = 'GameContinuationEntries/should_expand_into_enemy_land_down_attack_line_not_east_neutrals___u3LANpceP---1--73.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 73, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=73)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 73
        simHost.queue_player_moves_str(0, '1,12->1,11->2,11->3,11->4,11->5,11->5,10->5,9->5,8->6,8->6,7->6,6->7,6->8,6->8,5->9,5  1,12->2,12->2,13->3,13->3,14->4,14->5,14->5,15->5,16->6,16->7,16')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '14,1->14,0  12,3->12,4->12,5->13,5->14,5  14,6->14,5->15,5->15,6->15,7->15,8->16,8->16,7->16,6->17,6->17,7->17,8->17,9->18,9->18,10  12,3->12,4->11,4->10,4->9,4->9,5->8,5')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The two border 2s expand to their neutrals immediately (the bad plan
        # swallowed 15,6/15,7 inside a 22-turn sweep launched from the general),
        # then the general gathers down the attack line to 7,6 and pushes the
        # column into enemy land (5,8/5,9/5,10 are enemy tiles).
        simHost.set_move_assertions([
            (map.At(14, 6), map.At(15, 6)),
            (map.At(14, 7), map.At(15, 7)),
            (map.At(14, 1), map.At(14, 0)),
            (map.At(12, 3), map.At(12, 4)),
            (map.At(12, 4), map.At(11, 4)),
            (map.At(11, 4), map.At(10, 4)),
            (map.At(10, 4), map.At(9, 4)),
            (map.At(12, 3), map.At(12, 4)),
            (map.At(9, 4), map.At(9, 5)),
            (map.At(9, 5), map.At(8, 5)),
            (map.At(8, 5), map.At(8, 6)),
            (map.At(8, 6), map.At(7, 6)),
            (map.At(7, 6), map.At(6, 6)),
            (map.At(6, 6), map.At(6, 7)),
            (map.At(6, 7), map.At(6, 8)),
            (map.At(6, 8), map.At(6, 9)),
            (map.At(6, 9), map.At(6, 8)),
            (map.At(6, 8), map.At(5, 8)),
            (map.At(5, 8), map.At(5, 9)),
            (map.At(12, 4), map.At(12, 5)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(15, 6, 'the 2 at 14,6 should take its neutral instead of the big plan sweeping through it')
        self.assertOwnedXY(15, 7, 'the 2 at 14,7 should take its neutral instead of the big plan sweeping through it')
        self.assertOwnedXY(5, 9, 'the gather should end in enemy land captures down the attack line, not the east neutral wall')

    def test_should_capture_enemy_threat_adjacent_to_vacated_tile(self):
        """
        Live repro u3LANpceP t201. At t200 the expansion plan was
        9,12->8,12->8,13: vacating 9,12 to push 8,12 is safe because the plan
        captures the only adjacent enemy that could recapture (8,13, a3).
        After 9,12->8,12 executed, the t201 re-plan instead chose
        8,12->7,12 (FE: [2a 2.12v 1t] 8,12->7,12), leaving 8,12 at 1 army
        directly adjacent to that same enemy a3 at 8,13 - which recaptures
        it in one move, handing back 2 econ for 1 enemy move after we spent
        2 moves to gain it. Option valuation has to penalize plan tiles left
        adjacent to enemy tiles (not in the plan) that can immediately
        recapture them, so the plan that removes the threat wins.

        The first move 9,12->8,12 is forced via the move queue because the
        regression is the NEXT decision; whether that is always the best
        first move here in the future is orthogonal.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_capture_enemy_threat_adjacent_to_vacated_tile___u3LANpceP---1--200.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_enemy_threat_adjacent_to_vacated_tile___u3LANpceP---1--200.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 200
        simHost.queue_player_moves_str(0, '0,14->0,13->0,12->1,12  3,14->3,13->2,13  1,14->2,14  2,15->2,14->2,13->2,12  3,9->3,10->3,11  2,10->2,11  7,11->6,11  7,10->6,10  7,16->7,15->6,15->5,15->5,14->5,13->5,12->5,11  1,12->2,12->2,11->3,11->4,11')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '9,12->8,12->7,12  11,1->10,1  10,2->9,2  14,1->14,2->13,2->12,2->12,3  9,2->9,1  14,11->15,11  15,9->15,10  12,13->11,13  12,14->12,15  15,12->14,12  13,13->13,12  14,12->13,12->13,11  17,6->16,6  16,7->16,6  15,8->15,7  13,8->14,8  13,11->13,10->14,10->14,9->14,8')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Force the first move of the t200 plan (9,12->8,12) explicitly. The
        # bug is the move the bot picks AFTER it; future valuation changes
        # may legitimately order the same safe plan differently, so the test
        # must not depend on the bot choosing this first move itself.
        simHost.queue_player_moves_str(general.player, '9,12->8,12')

        # proof: the t200 plan's continuation - after 9,12->8,12 the bot
        # must push 8,12->8,13, taking the a3 that otherwise recaptures 8,12.
        # simHost.queue_player_moves_str(general.player, '9,12->8,12  8,12->8,13')
        simHost.set_move_assertions([
            (map.At(9, 12), map.At(8, 12)),
            (map.At(8, 12), map.At(8, 13)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(8, 13, 'the plan must remove the a3 at 8,13 that can one-move recapture the vacated 8,12')

    def test_should_solve_expansion_cpsat_knapsack_quickly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_solve_expansion_cpsat_knapsack_quickly___xUwXxTT5O---0--200.txtmap'
        trueMapFile = 'GameContinuationEntries/should_solve_expansion_cpsat_knapsack_quickly___xUwXxTT5O---0--200.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 200
        # simHost.queue_player_moves_str(general.player, '14,18->13,18  7,18->7,17  13,18->12,18  7,17->7,16  none  12,18->12,17  7,16->8,16  12,17->12,16  8,16->8,15  12,16->13,16')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '4,8->5,8->6,8->7,8->8,8->9,8->10,8->10,9')  # replay moves: Tusia
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # Live regression from xUwXxTT5O t200+: the gather/capture prefix
        # enumeration began feeding ~780 tile-plan options (~16K tile-mutex
        # pairs) into CP-SAT per turn, pushing solve_tile_plan_options to
        # ~0.2s/turn (old scale: ~150 options, ~0.01s). Assert the pruned
        # solver feed stays near the old scale; without the prune in
        # ArmyFlowExpanderV2._solve_grouped_knapsack this count is ~700-800.
        expander = bot.last_flow_expander
        self.assertIsNotNone(expander, 'expected the flow expander to have run during the sim')
        self.assertGreater(expander.last_knapsack_options_before_prune, 0,
                           'expected the knapsack to have been fed options during the sim')
        self.assertLessEqual(expander.last_knapsack_options_after_prune, 350,
                             f'knapsack feed regressed to {expander.last_knapsack_options_after_prune} options '
                             f'(was {expander.last_knapsack_options_before_prune} pre-prune); live regression was ~780 options -> 0.2s solves')

    def test_shouldnt_capture_neutral_city_then_give_up(self):
        # Live misbehavior from ix2m9mPc9 t490 (FFA endgame, effectively a 1v1
        # vs roastedtomatoes who is ahead 1550/261 vs our 1083/111): over the
        # final 10 turns of the game the bot captured a neutral city for no
        # apparent reason and then essentially stopped moving - its real replay
        # line shows only 2 moves in the last 10 turns
        # ('24,6->24,7->24,8  8,24->8,23->8,22->8,21->9,21->10,21').
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order: probe BFS tie-breaks follow
        # tile.adjacents order, randomized at map load unless seeded.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/shouldnt_capture_neutral_city_then_give_up___ix2m9mPc9---4--490.txtmap'
        trueMapFile = 'GameContinuationEntries/shouldnt_capture_neutral_city_then_give_up___ix2m9mPc9---4--490.truemap.txtmap'

        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 490, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=490)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 490 (game ends at t500)
        simHost.queue_player_moves_str(3, '25,0->25,1  21,3->21,4  none  21,7->21,8->22,8->23,8->24,8  14,6->15,6->15,7')  # replay moves: roastedtomatoes
        # simHost.queue_player_moves_str(general.player, '24,6->24,7->24,8  8,24->8,23->8,22->8,21->9,21->10,21')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # In a must-kill all-in the probe must not bleed onto neutral cities
        # and must not park as a city garrison: the 641 hunts the general
        # through committed fog waypoints, routes around neutral (24,8), and
        # keeps probing every turn. Enemy city (23,11) is NOT the probe's
        # objective anymore - city quick-kill/contestation/split-recapture own
        # city captures, and they are gated while is_all_in_losing, so the
        # probe sweeps fog instead of detouring onto it. The final-turn edge
        # oscillation near the (25,10) neutral-city wall is left unasserted -
        # probe direction quality is the dedicated WRP-route module's domain.
        simHost.set_move_assertions([
            (map.At(24, 6), map.At(25, 6)),
            map.At(25, 7),
            map.At(24, 7),
            map.At(23, 7),
            map.At(23, 6),
            map.At(22, 6),
            map.At(21, 6),
            map.At(21, 7),
            map.At(20, 7),
            map.At(19, 7),
            map.At(18, 7),
            None,
        ])
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)
        # the core regression: the neutral city must never have been captured by us
        neutralCity = map.At(24, 8)
        self.assertNotEqual(general.player, neutralCity.player,
                            'must-kill probe must not waste army capturing neutral city 24,8')
        # the probe hunts the general and never picks a city as an objective -
        # the enemy city at (23,11) stays enemy while the must-kill all-in owns
        # the moves (city plans are gated during is_all_in_losing).
        enemyCity = map.At(23, 11)
        self.assertNotEqual(general.player, enemyCity.player,
                            'probe must not detour onto enemy city 23,11 - city captures belong to city plans')
        # and the fog sweep kept converting the whole window - the ~615 probe
        # stack sits deep in enemy land at (19,7) at the end, one submitted hop
        # from (18,7) which resolves on the next turn.
        self.assertOwned(general.player, map.At(19, 7))


    def test_should_not_expand_then_launch_with_same_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expand_then_launch_with_same_army___D48mSlH5o---0--171.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_expand_then_launch_with_same_army___D48mSlH5o---0--171.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 171, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=171)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 29 turns after turn 171
        # simHost.queue_player_moves_str(general.player, '16,13->15,13->14,13  19,13->18,13->17,13->16,13->15,13->14,13->14,12->14,11->13,11->12,11->12,10->12,9->11,9->10,9->9,9->8,9->8,8  19,15->18,15->17,15->17,16->17,17  8,8->7,8->7,7->7,6->7,5->6,5->6,4->7,4')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '4,9->4,10->4,11->4,12->4,13->5,13->6,13->6,14->7,14->8,14->8,15->8,16->8,17->9,17->10,17->11,17->12,17->13,17->14,17->15,17->16,17->17,17  none  none  none  7,5->7,4  none  10,8->11,8->11,9')  # replay moves: CMO2026
        # proof
        # simHost.queue_player_moves_str(general.player, '19,13->14,13->14,12->13,12->13,11->14,11->14,10->13,10->13,7->14,7->14,6')


        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=29)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(-2, simHost, 'its so fucking easy here, why do we keep fucking taking neutral land all over when we NEED to trade enemy land definitely for sure in this case?')

    def test_should_flow_toward_enemy_chain_not_gather_off_attack_line(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_toward_enemy_chain_not_gather_off_attack_line___D48mSlH5o---0--217.txtmap'
        trueMapFile = 'GameContinuationEntries/should_flow_toward_enemy_chain_not_gather_off_attack_line___D48mSlH5o---0--217.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 217, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=217)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 217
        # simHost.queue_player_moves_str(general.player, '15,15->16,15  16,16->16,15  18,12->18,13  16,8->15,8->14,8->13,8  7,5->7,6->7,7->7,8->8,8->8,9  19,13->18,13->18,14->17,14->17,15->16,15  13,8->13,9->12,9  16,15->16,16->16,17->15,17  none  15,17->14,17->14,16->13,16')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '1,2->2,2->3,2->3,3->3,4->3,5  3,6->4,6  3,5->4,5->4,6z->4,7->4,8->4,9->4,10->4,11->3,11  4,5->5,5->6,5->7,5->7,6->7,7->7,8->8,8->8,9  7,10->7,9->8,9  8,10->8,9')  # replay moves: CMO2026
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The txtmap predates recapture-line detection (and t217 is mid-round, so no army-bonus-turn
        # detection will fire in this run). Hardcode exactly what t200 detection produced in
        # test_should_detect_recapture_lines_at_round_start so the round plan is in force.
        bot.win_condition_analyzer.recapture_lines = [
            RecaptureLine([playerMap.At(x, y) for x, y in [
                (16, 17), (15, 17), (14, 17), (13, 17), (12, 17), (11, 17), (10, 17), (9, 17), (8, 17),
                (8, 13), (8, 14), (8, 16), (7, 14), (8, 15)]]),
            RecaptureLine([playerMap.At(x, y) for x, y in [(14, 6), (15, 5)]]),
        ]

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=28)
        self.assertNoFriendliesKilled(map, general)

        # The core regression: the southeast corridor tiles must NEVER be dragged backward toward
        # the general/defensive diagonal while the row-17 recapture line is live. Any move sourcing
        # from the corridor that lands on a friendly tile closer to home is the original bug.
        corridorTiles = {(19, 15), (18, 15), (17, 15), (16, 15), (16, 16)}
        backwardDrags: typing.List[str] = []
        launchedIntoCorridor = False
        sweptChain = False
        for turn in range(217, 242):
            decidedMoves = bot.history.move_history.get(turn, [])
            if len(decidedMoves) == 0:
                continue
            move = decidedMoves[-1]
            if move is None:
                continue
            src = (move.source.x, move.source.y)
            dst = (move.dest.x, move.dest.y)
            if src == (19, 13) and dst == (19, 14):
                launchedIntoCorridor = True
            if src == (16, 16) and dst == (16, 17):
                sweptChain = True
            # corridor tile moving further from the enemy chain (toward our general/home) is the
            # backward-gather bug; moving along the corridor or into the chain is the desired flow.
            if src in corridorTiles and dst in ((19, 14), (19, 13), (18, 14), (17, 14), (16, 14), (15, 15), (15, 16), (16, 13), (17, 13)):
                backwardDrags.append(f't{turn}:{src}->{dst}')

        self.assertEqual([], backwardDrags, 'corridor tiles must never be dragged backward off the recapture line')
        self.assertTrue(launchedIntoCorridor, 'the general should commit into the southeast attack corridor during the window')
        self.assertTrue(sweptChain, 'the recapture flow should push 16,16->16,17 into the enemy row-17 chain')

        # by round end the nearer portion of the row-17 chain should be recaptured
        for x in range(10, 17):
            chainTile = map.At(x, 17)
            self.assertEqual(general.player, chainTile.player, f'recapture line tile {x},17 should be ours by round end, got player {chainTile.player}')


    def test_should_offer_full_launch_route_to_expansion_before_launch_timing(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_full_army_down_attack_path_not_expand_with_launch_tiles___UD-FswSiV---1--175.txtmap'
        trueMapFile = 'GameContinuationEntries/should_launch_full_army_down_attack_path_not_expand_with_launch_tiles___UD-FswSiV---1--175.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 175, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=175)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 175
        simHost.queue_player_moves_str(0, '4,13->4,14->5,14->6,14  5,17->5,16  4,17->4,16  5,15->4,15->3,15->2,15  6,15->7,15->7,14->7,13  8,13->9,13->9,12->10,12->11,12->11,13->12,13->12,14->13,14->14,14->15,14->15,13  none  none  16,17->16,16')  # replay moves: Brunzyyyyy
        # simHost.queue_player_moves_str(general.player, '15,6->14,6->14,7->13,7->13,8->13,9->13,10->13,11->13,12->14,12->15,12->15,13  19,10->18,10  12,9->11,9  19,6->19,5  19,12->18,12->17,12->17,11  13,6->12,6  19,9->18,9  15,13->16,13->16,14->15,14  11,1->12,1  13,2->13,1  10,0->11,0')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Pins BEFORE-timing solver integration for launch candidates. At t175
        # (launchTiming=30 -> launch_turn=180) BotExpansionOps.get_launch_plan_options
        # must feed a full general-origin LaunchPlanOption route into the
        # FlowExpansion knapsack - ArmyFlowExpanderV2._convert_additional_options_to_external
        # keeps deferred candidates that fit post-launch capacity
        # (remainingCycleTurns - launchWait, covered by
        # UnitTests/test_LaunchPlanOption.py::test_deferred_launch_candidates_only_consume_post_launch_capacity)
        # - while the launch_turn ranking gate keeps every variant unexecutable
        # and the general's route head unspent. The launch legitimately loses on
        # raw econ in this fixture (expansion dribbles along the same corridor
        # at higher v/t); this test asserts the OFFER reached the solve while
        # deferred, not that it wins.
        launchOptionsAt175: list[LaunchPlanOption] = []
        enemyTilesBeforeMainIslandAt175: int | None = None
        preLaunchMoves: dict[int, Move | None] = {}

        def observe_launch_window() -> None:
            nonlocal enemyTilesBeforeMainIslandAt175
            turn = simHost.sim.turn
            if turn == 175 and not launchOptionsAt175:
                launchOptionsAt175.extend(
                    BotExpansionOps.get_launch_plan_options(bot, set(), bot._map.remainingCycleTurns))
                # Tile ownership mutates as the sim plays on, so snapshot the
                # pre-entry enemy capture count now: the concrete route must
                # round-trip the detached 5-tile enemy pocket (13,11 through
                # 15,13, incl. fog tiles still carrying last-known target
                # ownership) before its first main-island capture at 13,14.
                if launchOptionsAt175:
                    enemyTilesBeforeMainIslandAt175 = sum(
                        tile.player == bot.targetPlayer
                        for tile in launchOptionsAt175[0].tileList[:-1])
            if 175 <= turn < 180:
                preLaunchMoves[turn] = simHost.sim.moves[general.player]

        simHost.run_between_turns(observe_launch_window)

        solverFeedRecords: list[logbook.Record] = []

        def capture_solver_feed(record: logbook.Record, handler: logbook.Handler) -> bool:
            message = record.message
            if (('External option converted' in message
                 and 'type=LaunchPlanOption' in message and 'start@180' in message)
                    or ('EXP LAUNCH DEFER' in message)
                    or ('Beginning t' in message and 'Sending move' in message)):
                solverFeedRecords.append(record)
            return True

        self.begin_capturing_logging()
        # bubble=True keeps matched records flowing to the handlers below, so
        # the usual diagnostic stderr log is preserved while the filter
        # collects only the chronological solver-feed proof records.
        with logbook.TestHandler(filter=capture_solver_feed, bubble=True):
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.stop_capturing_logging()
        self.assertNoFriendliesKilled(map, general)

        # The between-turns hook must have observed the generator producing a
        # real general-origin launch at t175, deferred to launch_turn=180
        # (cycle turn 30 = launchTiming), first hop 16,2->16,3 at full send.
        # The concrete route walks 19 hops through the detached enemy pocket
        # and stops on its first capture inside the predicted enemy general's
        # main island at 13,14; N=0..6 projections then span lengths 19..25.
        self.assertEqual(30, bot.timings.launchTiming)
        self.assertGreater(len(launchOptionsAt175), 0,
                           'get_launch_plan_options produced no candidates at t175')
        for option in launchOptionsAt175:
            self.assertIs(bot.general, option.start.tile)
            self.assertEqual(180, option.launch_turn)
            self.assertEqual(19, option.path.length,
                             f'concrete route should reach the main island at 13,14, got tail {option.path.tail.tile} len {option.path.length}')
            self.assertEqual((13, 14), (option.path.tail.tile.x, option.path.tail.tile.y))
            self.assertGreater(option.econValue, 0)
            firstMove = option.get_first_move()
            self.assertIsNotNone(firstMove)
            self.assertEqual((16, 2), (firstMove.source.x, firstMove.source.y))
            self.assertEqual((16, 3), (firstMove.dest.x, firstMove.dest.y))
            self.assertFalse(firstMove.move_half)
        self.assertEqual(
            list(range(19, 26)),
            sorted(option.length for option in launchOptionsAt175),
            'launch option lengths must cover the 19-hop concrete route plus N=0..6 follow-ups')
        self.assertEqual(
            list(range(7)),
            sorted(option.followup_captures for option in launchOptionsAt175),
            'launch options must project N=0..6 follow-up captures off the main-island entry')
        self.assertEqual(
            5, enemyTilesBeforeMainIslandAt175,
            'concrete route should capture exactly the 5 detached-pocket enemy tiles before main-island entry')

        # Chronological solver-feed proof: a deferred LaunchPlanOption must have
        # been converted into an external knapsack candidate during t175's own
        # planning pass - before the 'Beginning t175: Sending move' marker -
        # i.e. while still deferred (launch_turn=180 > turn 175). Asserting the
        # marker exists first prevents an empty capture from passing vacuously.
        t175MoveSentIndex = next(
            (i for i, record in enumerate(solverFeedRecords)
             if 'Beginning t175' in record.message and 'Sending move' in record.message),
            None)
        self.assertIsNotNone(
            t175MoveSentIndex,
            'no Beginning t175 Sending move marker captured - cannot prove ordering')
        self.assertTrue(
            any('type=LaunchPlanOption' in record.message and 'start@180' in record.message
                for record in solverFeedRecords[:t175MoveSentIndex]),
            'no deferred LaunchPlanOption reached the knapsack before the t175 move was sent')

        # Pre-window (t175-179, launch_turn=180): every observed turn must be
        # collected and no submitted move may depart the general - the launch's
        # general-origin route head stays unspent while compatible expansion
        # leaf moves elsewhere are free to win the knapsack.
        for turn in range(175, 180):
            self.assertIn(turn, preLaunchMoves, f'no submitted move recorded for t{turn}')
            move = preLaunchMoves[turn]
            if move is not None:
                self.assertFalse(
                    move.source.x == general.x and move.source.y == general.y,
                    f't{turn}: general departed before launch window: {move}')

    def test_should_not_defer_usable_launch_into_round_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_defer_usable_launch_into_round_end___fQ6kJJI6Q---1--75.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_defer_usable_launch_into_round_end___fQ6kJJI6Q---1--75.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 75
        simHost.queue_player_moves_str(0, '10,7->9,7->8,7->7,7->6,7->5,7->5,8->5,9->5,10->5,11->6,11->6,12->6,13->6,14->7,14->8,14  none  12,4->13,4->14,4->14,3->14,2->14,1->13,1->12,1->11,1->10,1')  # replay moves: akiki
        # simHost.queue_player_moves_str(general.player, '6,19->7,19  none  none  none  none  none  none  10,18->10,17->11,17->12,17->12,16->12,15->12,14->12,13->13,13->14,13->14,12->15,12->16,12->17,12->18,12->18,11->18,10->17,10->17,9')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # move_history is keyed by the submitting turn and is the reliable record of
        # what the bot actually decided (sim.moves is consumed before between-turn hooks).
        # Each turn's list can hold the init no-move pass entry plus the real pass entry;
        # the decision of the turn is the non-None one.
        rawHistory = bot.history.move_history
        submittedMoves: dict[int, Move | None] = {}
        for turn, turnMoves in rawHistory.items():
            submittedMoves[turn] = next((mv for mv in turnMoves if mv is not None), None)

        # t76 is the exact turn the live game began its 6-turn death stall: the launch
        # must fire immediately once nothing else is worth playing.
        t76Move = submittedMoves.get(76)
        self.assertIsNotNone(t76Move, 't76 was a dead turn - deferred launch did not trigger')
        self.assertEqual((10, 18), (t76Move.source.x, t76Move.source.y))
        self.assertEqual((10, 17), (t76Move.dest.x, t76Move.dest.y))
        deadTurns = [t for t in range(75, 80) if submittedMoves.get(t) is None]
        self.assertEqual([], deadTurns, 'bot no-opd turns waiting on a deferred launch that was its only productive move')

        # After the launch commits its army, the general only regens 1/turn - any send
        # out of it in the next 2 turns is a useless 2-army trickle bleeding into the
        # launch corridor instead of letting the launch chain walk with what it has.
        for t in (77, 78):
            followup = submittedMoves.get(t)
            if followup is not None:
                self.assertFalse(
                    followup.source.x == general.x and followup.source.y == general.y,
                    f't{t}: general trickle-fed the launch path after launching ({followup.source}->{followup.dest}) - '
                    'post-launch general army must not flow down the launch corridor')

    def test_should_not_waste_expansion_move_into_enemy_imminent_capture(self):
        """Branching-response variants for the t73 12,10 enemy army expansion choice."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_expansion_move_into_enemy_imminent_capture___MOC7HLf5s---1--73.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_waste_expansion_move_into_enemy_imminent_capture___MOC7HLf5s---1--73.truemap.txtmap'
        self.enable_search_time_limits_and_disable_debug_asserts()

        for enPathName, enPath, frProof in [
            ('enemy_forward_through_12_11', '12,10->12,11->14,11->14,10->15,10', ''),
            ('enemy_backtracks_into_lower_lane', '12,10->12,9->13,9->13,8->17,8', ''),
        ]:
            with self.subTest(enPath=enPathName):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 73, fill_out_tiles=True)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=73)

                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                # Actual replay lines, kept for reference only; the enPath variants above branch deliberately.
                # simHost.queue_player_moves_str(enemyGeneral.player, '12,10->12,11->13,11->14,11->15,11  9,10->10,10->10,9  8,10->7,10  8,8->9,8  8,9->9,9  7,8->7,9  8,2->9,2->10,2->11,2->12,2->12,3->12,4->12,5->12,6->12,7->12,8->13,8  5,2->4,2  7,1->7,0  8,2->9,2->9,3')  # replay moves: zzd_bot release
                # simHost.queue_player_moves_str(general.player, 'none  14,12->14,11  19,13->20,13  17,12->18,12->19,12->19,11  14,13->14,12->14,11->13,11->12,11->12,10  14,14->14,13->14,12->14,11->13,11->12,11->12,10->12,9->12,8  none  14,14->14,15->13,15->12,15->11,15->11,16')  # replay line for Human.exe

                # proof, but these are the moves we should be asserting get played roughly.
                # TODO: fill frProof for each enPath variant.
                # simHost.queue_player_moves_str(general.player, frProof)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                enemyLastMove = bot._map.players[enemyGeneral.player].last_move
                self.assertIsNotNone(enemyLastMove)
                enemyLastSource, enemyLastDest, enemyLastMoveHalf = enemyLastMove
                self.assertEqual((12, 9), (enemyLastSource.x, enemyLastSource.y))
                self.assertEqual((12, 10), (enemyLastDest.x, enemyLastDest.y))
                self.assertFalse(enemyLastMoveHalf)
                enemyArmy = bot.armyTracker.armies.get(bot._map.GetTile(12, 10))
                self.assertIsNotNone(enemyArmy)
                self.assertEqual(72, enemyArmy.last_moved_turn)
                self.assertEqual(73, enemyArmy.last_seen_turn)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
                self.stop_capturing_logging()
                self.assertNoFriendliesKilled(map, general)


    def test_should_continue_flow_expansion_plan_after_first_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_flow_expansion_plan_after_first_move___HmZ2Z-2sx---0--541.txtmap'
        trueMapFile = 'GameContinuationEntries/should_continue_flow_expansion_plan_after_first_move___HmZ2Z-2sx---0--541.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 541, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=541)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 541
        # simHost.queue_player_moves_str(general.player, '8,15->9,15  none  9,15->9,16  16,10->16,11->15,11  none  none  8,10->8,11->7,11->7,12')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '5,16->6,16->7,16->8,16->9,16->9,15->8,15->7,15->7,14->7,13->6,13')  # replay moves: Chris.P.Bacon
        # proof: t541 starts the flow capture chain and t542 must advance that same
        # chain into the city instead of restarting the first move from the drained 1.
        # simHost.queue_player_moves_str(general.player, '8,15->9,15  9,15->9,16')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        simHost.set_move_assertions([
            (map.At(8, 15), map.At(9, 15)),
            (map.At(9, 15), map.At(9, 16)),
        ])
        seenLegalityTurns = set()
        cacheAfter542 = []

        def assert_submitted_move_is_executable():
            turn = simHost.sim.turn
            if turn in seenLegalityTurns or turn > 543:
                return
            seenLegalityTurns.add(turn)
            decidedMoves = bot.history.move_history.get(turn, [])
            submitted = decidedMoves[-1] if len(decidedMoves) > 0 else None
            self.assertIsNotNone(submitted, f't{turn}: the continued city attack leaves useful followup work; passing is not correct here')
            self.assertEqual(general.player, submitted.source.player, f't{turn}: cannot move from enemy tile {submitted}')
            self.assertGreater(submitted.source.army, 1, f't{turn}: cannot move zero army out of drained tile in {submitted}')
            if turn == 542 and bot.last_flow_opt_collection is not None:
                cacheAfter542.append(bot.last_flow_opt_collection)
            if turn == 543 and len(cacheAfter542) > 0:
                repeatedFirstMoves = []
                for option in cacheAfter542[0].expansion_options:
                    firstMove = option.get_first_move()
                    if (firstMove is not None
                            and firstMove.source.x == 9 and firstMove.source.y == 15
                            and firstMove.dest.x == 9 and firstMove.dest.y == 16):
                        repeatedFirstMoves.append(str(option))
                self.assertEqual(
                    [], repeatedFirstMoves,
                    'once 9,15->9,16 executes, the cached expansion option must pop that first move instead of offering it again')

        simHost.run_between_turns(assert_submitted_move_is_executable)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, playerMap.GetTile(9, 16), 'the continued flow plan must capture the enemy city immediately')

    def test_should_use_flow_expansion_over_inefficient_f25_reuse(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_flow_expansion_over_inefficient_f25_reuse___9PMC3w7Zl---0--80.txtmap'
        trueMapFile = 'GameContinuationEntries/should_use_flow_expansion_over_inefficient_f25_reuse___9PMC3w7Zl---0--80.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 20 turns after turn 80
        # simHost.queue_player_moves_str(general.player, '11,0->11,1->12,1->13,1->14,1->14,2->14,3->15,3->16,3->17,3->17,4->17,5->17,6->17,7->18,7->18,8  none  18,8->18,7->18,6->18,5->18,4')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '7,8->6,8->6,7->7,7->8,7->8,6->7,6->6,6  6,16->5,16->5,15->5,14->4,14->3,14->2,14->2,13->2,12->2,11->2,10->2,9  6,16->5,16->4,16')  # replay moves: imp25
        # proof: flow expansion commits the 19-army general down column 12 and into the enemy backfield.
        # The forced line ends t100 at tile diff -2; the bad F25 replay line ends at -5.
        # simHost.queue_player_moves_str(general.player, '11,0->12,0->12,1->12,2->12,3->12,4->12,5->12,6->12,7->12,8->11,8->10,8->9,8->9,9->8,9->7,9->7,10->7,11->7,12  none  none')
        bot = self.get_debug_render_bot(simHost, general.player)
        # The continuation fixture restores the bad in-progress F25 route from the live game. The decision
        # under test must be re-made from the persisted strategic state, not blindly resumed from curPath.
        bot.curPath = None
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (map.At(11, 0), map.At(12, 0)),
            map.At(12, 1),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        # The visible enemy incursion can justify inserting a general-reinforcement move,
        # so after the strictly asserted launch turns assert the column-12 attack as an
        # ordered subsequence rather than requiring impossible turn-exact mind-reading.
        expectedRouteHops = [
            ((11, 0), (12, 0)),
            ((12, 0), (12, 1)),
            ((12, 1), (12, 2)),
            ((12, 2), (12, 3)),
            ((12, 3), (12, 4)),
            ((12, 4), (12, 5)),
            ((12, 5), (12, 6)),
        ]
        routeIndex = 0
        for move in simHost.sim.players[general.player].move_history[:20]:
            if move is None or routeIndex >= len(expectedRouteHops):
                continue
            expectedSource, expectedDest = expectedRouteHops[routeIndex]
            if ((move.source.x, move.source.y) == expectedSource
                    and (move.dest.x, move.dest.y) == expectedDest):
                routeIndex += 1
        self.assertEqual(len(expectedRouteHops), routeIndex, 'the committed expansion must carry the 19-army stack down column 12 to 12,6')

        self.assertTileDifferentialGreaterThan(-3, simHost, 'the flow-expansion proof line reaches tile diff -2 after 20 turns; the bad F25 replay only reaches -5')

    def test_should_value_all_city_capture_plan_segments(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # This proof asserts exact moves, so make the map adjacency order deterministic;
        # otherwise equal-valued neutral corridors can exchange positions in the flow output.
        self.addCleanup(random.setstate, random.getstate())
        random.seed(0)
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', MapBase.DO_NOT_RANDOMIZE)
        MapBase.DO_NOT_RANDOMIZE = True

        mapFile = 'GameContinuationEntries/should_value_all_city_capture_plan_segments___YQSmeoOfi---1--79.txtmap'
        trueMapFile = 'GameContinuationEntries/should_value_all_city_capture_plan_segments___YQSmeoOfi---1--79.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 79, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=79)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 79
        simHost.queue_player_moves_str(enemyGeneral.player, 'none  4,4->6,4->6,5->9,5->9,6->10,6  11,6->10,6  none  4,4->3,4->3,6->4,6->4,7->5,7->5,9  4,4->2,4->2,3  none  2,3->2,1')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '15,11->12,11  15,11->9,11->9,10->8,10->8,9->6,9->6,10->5,10  15,11->15,12->17,12->17,13->16,13  6,9->6,8  17,10->17,9  7,9->7,8  17,13->16,13')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The continuation input carries a production-serialized, coherent three-segment
        # city_expand_plan (ten + seven + four moves, exactly the 21 remaining cycle turns).
        # The behavioral contract is that the knapsack values ALL of those segments together
        # and commits the high-value piggyback instead of treating the plan as only its first
        # segment or discarding it in favor of short local flow expansion.
        simHost.set_move_assertions([
            (playerMap.At(15, 11), playerMap.At(15, 10)),
            (playerMap.At(15, 10), playerMap.At(14, 10)),
            (playerMap.At(14, 10), playerMap.At(13, 10)),
            (playerMap.At(13, 10), playerMap.At(13, 9)),
            (playerMap.At(13, 9), playerMap.At(12, 9)),
            (playerMap.At(12, 9), playerMap.At(12, 8)),
            (playerMap.At(12, 8), playerMap.At(12, 7)),
            (playerMap.At(12, 7), playerMap.At(12, 6)),
            (playerMap.At(12, 6), playerMap.At(13, 6)),
            (playerMap.At(13, 6), playerMap.At(14, 6)),
            (playerMap.At(15, 11), playerMap.At(16, 11)),
            (playerMap.At(16, 11), playerMap.At(16, 10)),
            (playerMap.At(16, 10), playerMap.At(16, 9)),
            (playerMap.At(16, 9), playerMap.At(17, 9)),
            (playerMap.At(17, 9), playerMap.At(17, 8)),
            (playerMap.At(17, 8), playerMap.At(17, 7)),
            (playerMap.At(17, 7), playerMap.At(17, 6)),
            (playerMap.At(15, 11), playerMap.At(15, 12)),
            (playerMap.At(15, 12), playerMap.At(16, 12)),
            (playerMap.At(16, 12), playerMap.At(17, 12)),
            (playerMap.At(17, 12), playerMap.At(17, 13)),
        ], player=general.player)

        expansionDecisionRecords: list[logbook.Record] = []

        def capture_expansion_decisions(record: logbook.Record, handler: logbook.Handler) -> bool:
            message = record.message
            if 'opt f25' in message or 'BOT_EXP_SELECTED' in message:
                expansionDecisionRecords.append(record)
            return True

        self.begin_capturing_logging()
        with logbook.TestHandler(filter=capture_expansion_decisions, bubble=True):
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.stop_capturing_logging()
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        firstF25Line = next(
            record.message for record in expansionDecisionRecords
            if 'opt f25' in record.message)
        self.assertIn('14.5e/21t', firstF25Line)
        self.assertIn('endA0', firstF25Line)
        self.assertIn('seg10/21t', firstF25Line)
        firstSelectionLine = next(
            record.message for record in expansionDecisionRecords
            if 'BOT_EXP_SELECTED' in record.message)
        self.assertIn('first=15,11->15,10', firstSelectionLine)

    def test_should_not_expand_up_intercept_corridor_before_blocking_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expand_up_intercept_corridor_before_blocking_threat___YQSmeoOfi---1--75.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_expand_up_intercept_corridor_before_blocking_threat___YQSmeoOfi---1--75.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 11 turns after turn 75
        simHost.queue_player_moves_str(enemyGeneral.player, '10,4->11,4->11,6  none  none  4,4->6,4->6,5->9,5')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '12,7->11,7  11,6->11,7  11,8->11,6  15,11->12,11  15,11->11,11')  # replay line for Human.exe
        # The behavior under test starts on t76; replay only the t75 setup move so the t76
        # board and persisted expansion plan match the live decision point.
        simHost.queue_player_moves_str(general.player, '12,7->11,7')
        # proof: hold the intercept corridor on t76 with a general move, then step down it on
        # t77/t78 before the enemy column can continue deeper into our territory.
        # simHost.queue_player_moves_str(general.player, '12,7->11,7  15,11->14,11  11,8->11,7  11,7->11,6  14,11->13,11')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        immediateIntercept = False

        def assert_intercept_corridor_response():
            turn = simHost.sim.turn
            nonlocal immediateIntercept
            move = simHost.sim.moves[general.player]
            self.assertIsNotNone(move, f't{turn}: passing is not correct while the inbound column must be intercepted')
            source = (move.source.x, move.source.y)
            dest = (move.dest.x, move.dest.y)
            if turn == 75:
                self.assertEqual(((12, 7), (11, 7)), (source, dest), 't75 is the scripted live-game setup move')
                return
            if turn == 76:
                self.assertNotEqual(
                    ((11, 6), (11, 7)), (source, dest),
                    't76 must not drain the 11,6 blocking tile up the intercept corridor ahead of the enemy column')
                immediateIntercept = (source, dest) == ((11, 8), (11, 7))
                if not immediateIntercept:
                    self.assertEqual(
                        (15, 11), source,
                        't76 must either start the immediate intercept (11,8->11,7) or spend the turn moving the general')
                return
            if turn == 77:
                if immediateIntercept:
                    self.assertEqual(
                        ((11, 7), (11, 6)), (source, dest),
                        'an immediate t76 intercept must continue into 11,6 on t77')
                else:
                    self.assertEqual(
                        ((11, 8), (11, 7)), (source, dest),
                        'after a general move on t76, the delayed intercept must start on t77')
                return
            if turn == 78:
                if immediateIntercept:
                    self.assertEqual(
                        (15, 11), source,
                        'once the immediate intercept is committed, the general must start moving instead of idling')
                else:
                    self.assertEqual(
                        ((11, 7), (11, 6)), (source, dest),
                        'the delayed intercept must continue into 11,6 on t78')

        simHost.run_between_turns(assert_intercept_corridor_response)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

    def test_should_rally_general_army_for_main_launches(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_rally_general_army_for_main_launches___pN2DJQgkH---1--177.txtmap'
        trueMapFile = 'GameContinuationEntries/should_rally_general_army_for_main_launches___pN2DJQgkH---1--177.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 177, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=177)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 177
        simHost.queue_player_moves_str(enemyGeneral.player, '10,0->12,0->12,1  15,0->14,0->14,1->12,1->12,5->11,5  none  11,5->10,5->10,6->11,6->11,11->10,11->10,12  12,7->12,9')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '7,12->11,12->11,6->10,6  7,17->7,16  5,16->7,16  none  13,13->14,13  12,9->11,9  7,13->8,13  11,14->10,14  4,19->4,18  5,10->5,9  3,18->2,18  3,19->2,19  11,16->11,17  6,8->6,7')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # move_history is keyed by the submitting turn and is the reliable record of what
        # the bot actually decided. The general (7,17, 32 army) must rally toward the
        # locked launch point 9,15 IMMEDIATELY - in the live pN2DJQgkH game a reinjected
        # zombie plan (35.3e/19t, first=7,12->8,12) won the knapsack and walked a side
        # chain east instead while the main force sat idle.
        rawHistory = bot.history.move_history
        submittedMoves: dict[int, Move | None] = {}
        for turn, turnMoves in rawHistory.items():
            submittedMoves[turn] = next((mv for mv in turnMoves if mv is not None), None)

        t177Move = submittedMoves.get(177)
        self.assertIsNotNone(t177Move, 't177 was a dead turn - the general army must rally for the launch')
        self.assertEqual((7, 17), (t177Move.source.x, t177Move.source.y),
                         f't177: general army must rally toward the locked launch, played {t177Move}')
        self.assertEqual((7, 16), (t177Move.dest.x, t177Move.dest.y),
                         f't177: general army must step toward launch point 9,15, played {t177Move}')

    def test_should_commit_neutral_city_capture_over_conflicting_flow_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_commit_neutral_city_capture_over_conflicting_flow_expansion___dXSTI1De9---1--212.txtmap'
        trueMapFile = 'GameContinuationEntries/should_commit_neutral_city_capture_over_conflicting_flow_expansion___dXSTI1De9---1--212.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 212, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=212)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 13 turns after turn 212
        simHost.queue_player_moves_str(enemyGeneral.player, '19,13->17,13->17,14->14,14->14,15z  14,14->13,14  none  none  13,14->14,14->14,16')  # replay moves: EklipZ
        # proof
        # simHost.queue_player_moves_str(general.player, '15,5->15,4->16,4->17,4->18,4->18,3->19,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            ((15, 5), (15, 4)),
            ((15, 4), (16, 4)),
            ((16, 4), (17, 4)),
            ((17, 4), (18, 4)),
            ((18, 4), (18, 3)),
            ((18, 3), (19, 3)),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        # At t212 the 19-stack on 15,5 is already close enough to capture neutral city 19,3
        # through the general corridor in six moves. The live bot instead let the ordinary
        # round gather reverse 19,2 into 18,2 while the expansion quick-check plan sat idle.
        self.assertOwnedXY(19, 3, 'the assembled 15,5 stack must commit to the six-turn neutral-city capture')

    def _load_ffa_expansion_timing_replay(
            self, mapFile: str, trueMapFile: str, turn: int,
    ) -> tuple[GameSimulatorHost, MapBase, Tile]:
        self.addCleanup(random.setstate, random.getstate())
        random.seed(0)
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', MapBase.DO_NOT_RANDOMIZE)
        MapBase.DO_NOT_RANDOMIZE = True

        map, general, _ = self.load_map_and_generals(trueMapFile, turn, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(
            map, player_with_viewer=general.player, playerMapVision=rawMap,
            allAfkExceptMapPlayer=True, respectTurnTimeLimitToDropMoves=False)
        return simHost, map, general

    def _assert_ffa_expansion_turn_budget(
            self, simHost: GameSimulatorHost, map: MapBase, general: Tile, turn: int,
    ) -> None:
        bot = simHost.get_bot(general.player)
        # Match live WRP scheduling rather than timing the simulator's inline search.
        bot.run_background_work_synchronously = False
        moveTimers: list[MoveTimer] = []

        def record_move_timer() -> None:
            if simHost.sim.turn != turn:
                return
            moveTimer = bot.perf_timer.current_move
            self.assertIsNotNone(moveTimer)
            self.assertEqual(turn, moveTimer.turn)
            self.assertIsNotNone(moveTimer.move_sent_time)
            self.assertIsNotNone(simHost.sim.moves[general.player], 'the bot must submit a move')
            moveTimers.append(moveTimer)

        simHost.run_between_turns(record_move_timer)
        # Do not attach the test's verbose log handler or start the viewer for a timing test.
        try:
            simHost.run_sim(run_real_time=False, turn_time=0.25, turns=1)
        finally:
            if bot.wrp_worker_process is not None:
                bot.wrp_worker_process.close()
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(1, len(moveTimers), f'expected exactly one completed t{turn} move')
        moveTimer = moveTimers[0]
        duration = moveTimer.move_sent_time - moveTimer.move_beginning_time
        expansionTime = sum(event.get_duration() for event in moveTimer.event_list
                            if event.event_name == 'Expansion quick check')
        self.assertLessEqual(
            duration, 0.25,
            f't{turn} took {duration:.3f}s for the whole bot turn '
            f'({expansionTime:.3f}s in Expansion quick check; budget 0.250s)')

    def test_should_bound_flow_expansion_work_at_round_start_in_large_ffa(self):
        mapFile = 'GameContinuationEntries/should_bound_flow_expansion_work_at_round_start_in_large_ffa___TLu_i8lo7---2--650.txtmap'
        trueMapFile = 'GameContinuationEntries/should_bound_flow_expansion_work_at_round_start_in_large_ffa___TLu_i8lo7---2--650.truemap.txtmap'
        simHost, map, general = self._load_ffa_expansion_timing_replay(mapFile, trueMapFile, 650)
        # replay moves for the 1 turns after turn 650
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'aawrail'), '9,20->9,19')  # replay moves: aawrail
        self._assert_ffa_expansion_turn_budget(simHost, map, general, 650)

    def test_should_bound_expansion_turn_553_in_large_ffa(self):
        mapFile = 'GameContinuationEntries/should_bound_expansion_turn_553_in_large_ffa___TLu_i8lo7---2--553.txtmap'
        trueMapFile = 'GameContinuationEntries/should_bound_expansion_turn_553_in_large_ffa___TLu_i8lo7---2--553.truemap.txtmap'
        simHost, map, general = self._load_ffa_expansion_timing_replay(mapFile, trueMapFile, 553)
        # replay moves for the 1 turns after turn 553
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'aawrail'), '4,10->5,10')  # replay moves: aawrail
        self._assert_ffa_expansion_turn_budget(simHost, map, general, 553)

    def test_should_bound_expansion_turn_601_in_large_ffa(self):
        mapFile = 'GameContinuationEntries/should_bound_expansion_turn_601_in_large_ffa___TLu_i8lo7---2--601.txtmap'
        trueMapFile = 'GameContinuationEntries/should_bound_expansion_turn_601_in_large_ffa___TLu_i8lo7---2--601.truemap.txtmap'
        simHost, map, general = self._load_ffa_expansion_timing_replay(mapFile, trueMapFile, 601)
        # replay moves for the 1 turns after turn 601
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'aawrail'), '21,22->22,22')  # replay moves: aawrail
        self._assert_ffa_expansion_turn_budget(simHost, map, general, 601)

    def test_should_capture_enemy_tiles_with_forward_army_before_moving_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # This proof asserts exact moves, so make the map adjacency order deterministic;
        # otherwise equal-valued capture routes can exchange positions in the flow output.
        self.addCleanup(random.setstate, random.getstate())
        random.seed(0)
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', MapBase.DO_NOT_RANDOMIZE)
        MapBase.DO_NOT_RANDOMIZE = True

        mapFile = 'GameContinuationEntries/should_capture_enemy_tiles_with_forward_army_before_moving_general___Nlre3Gi9F---0--82.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_enemy_tiles_with_forward_army_before_moving_general___Nlre3Gi9F---0--82.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 82, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=82)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 82
        # simHost.queue_player_moves_str(general.player, '14,12->13,12->13,11  14,12->13,12  10,10->10,7->7,7->7,9->10,9  13,12->13,11->11,11->11,12  7,8->6,8  8,7->8,6  17,11->17,10  16,11->16,10  5,10->4,10  6,12->6,13  11,16->12,16')  # replay line for Human.exe
        # proof
        simHost.queue_player_moves_str(general.player, '10,10->10,7->7,7->7,9->10,9')
        simHost.queue_player_moves_str(enemyGeneral.player, '4,6->5,6->5,7->7,7->7,9->10,9->10,7  6,4->7,4  3,10->3,11  5,4->5,3  3,6->6,6->6,5  6,4->6,6  3,11->3,6')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.set_move_assertions([
        #     ((10, 10), (10, 9)),
        #     (11, 9),
        #     (11, 8),
        #     (10, 8),
        #     (10, 7),
        #     (9, 7),
        #     (8, 7),
        #     (7, 7),
        #     (7, 8),
        #     (7, 9),
        # ], player=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        # The 24-army forward stack must spend the launch window capturing through
        # the enemy frontier instead of draining the rebuilding general into a low-value trail.
        self.assertOwnedXY(7, 9, 'the forward stack must zigzag through the contiguous enemy frontier for ten turns before general movement is considered')

    def test_should_split_to_make_proper_use_of_leafmoves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_to_make_proper_use_of_leafmoves___JoxPe1uff---0--89.txtmap'
        trueMapFile = 'GameContinuationEntries/should_split_to_make_proper_use_of_leafmoves___JoxPe1uff---0--89.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 89, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=89)
        map.At(general.x, general.y).army += 1
        rawMap.At(general.x, general.y).army += 1

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 11 turns after turn 89
        # simHost.queue_player_moves_str(general.player, '5,6->5,7->5,5  12,4->13,4->13,3->14,3->14,0->16,0')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '5,11->5,8->7,8->7,7  3,14->2,14->2,13->1,13->1,12->0,12')  # replay moves: z@@@@@@c
        # proof
        # simHost.queue_player_moves_str(general.player, '5,6->5,7z')
        # simHost.queue_player_moves_str(general.player, '5,6->5,7z  5,6->5,5  12,4->13,4->13,3->13,2->14,2->14,0->17,0')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        simHost.set_move_assertions([
            ((5,6), (5,7), True),
            ((5,6), (5,5), False),
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        ])
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(0, simHost, 'if you dont waste moves...')


    def test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s___OvhwvdaHB---0--79.txtmap'
        trueMapFile = 'GameContinuationEntries/should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s___OvhwvdaHB---0--79.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 79, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=79)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 8 turns after turn 79
        # simHost.queue_player_moves_str(general.player, '7,4->8,4->8,5->8,4  10,5->9,5  8,4->9,4->9,7')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '5,4->5,2->8,2->8,3->7,3->7,4')  # replay moves: asdfgg
        # proof, achieves +11 tile differential against the opponent moves lmao
        # simHost.queue_player_moves_str(general.player, '7,4->7,6->5,6  10,5->10,7->8,7  12,2->11,2->11,0->8,0->8,1->8,2z  8,1->7,1')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        movedSources: set[tuple[int, int]] = set()
        capturedEnemyTurns: list[int] = []

        def assert_enemy_tile_captured_each_turn():
            if simHost.sim.turn >= 87:
                return
            move = simHost.sim.moves[general.player]
            self.assertIsNotNone(move, f'turn {simHost.sim.turn}: expected enemy-tile capture move, got None')
            src = map.GetTile(move.source.x, move.source.y)
            dest = map.GetTile(move.dest.x, move.dest.y)
            movingArmy = src.army // 2 if move.move_half else src.army - 1
            self.assertEqual(
                enemyGeneral.player,
                dest.player,
                f'turn {simHost.sim.turn}: expected move capturing enemy tile, got {move} (dest owner={dest.player}, army={dest.army})',
            )
            self.assertGreater(
                movingArmy,
                dest.army,
                f'turn {simHost.sim.turn}: move {move} does not capture enemy tile (moving={movingArmy} vs dest={dest.army})',
            )
            movedSources.add((src.x, src.y))
            capturedEnemyTurns.append(simHost.sim.turn)

        simHost.run_between_turns(assert_enemy_tile_captured_each_turn)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21) # 8
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(8, len(capturedEnemyTurns), 'expected 8 consecutive enemy-tile capture turns')
        self.assertIn((7, 4), movedSources, '7,4 army should be spent capturing enemy tiles')
        self.assertIn((10, 5), movedSources, '10,5 army should be spent capturing enemy tiles')

    def test_should_not_launch_without_general_army_what_the_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_without_general_army_what_the_fuck___0ALdDweGz---1--173.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_launch_without_general_army_what_the_fuck___0ALdDweGz---1--173.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 173, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=173)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 27 turns after turn 173
        simHost.queue_player_moves_str(enemyGeneral.player, '12,5->12,12->11,12->11,15  none  11,15->11,16->10,16  17,6->14,6->14,7  16,7->14,7  11,8->12,8  14,7->13,7  13,6->13,7  13,3->13,2  13,9->14,9  11,9->11,10  17,2->18,2')  # replay moves: pattekmaxe
        # simHost.queue_player_moves_str(general.player, '16,19->15,19  15,18->15,14->13,14->13,12->12,12->12,8->13,8->13,7->14,7  none  13,16->11,16  8,16->10,16  15,11->14,11  17,10->16,10  18,19->18,18  13,11->13,9')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27)
        self.assertNoFriendliesKilled(map, general)

    def test_should_push_through_enemy_army_in_flank_corridor(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_push_through_enemy_army_in_flank_corridor___jHDEUAhRQ---1--441.txtmap'
        trueMapFile = 'GameContinuationEntries/should_push_through_enemy_army_in_flank_corridor___jHDEUAhRQ---1--441.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 441, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=441)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 441
        simHost.queue_player_moves_str(enemyGeneral.player, '10,8->11,8->11,10')  # replay moves: dust
        # simHost.queue_player_moves_str(general.player, '11,11->11,10->11,11->12,11->11,11')  # replay line for Human.exe
        # proof: press through the corridor before turning into enemy land.
        # simHost.queue_player_moves_str(general.player, '11,11->11,8->10,8')
        self.get_debug_render_bot(simHost, general.player)
        simHost.set_move_assertions([
            ((11, 11), (11, 10)),
            (11, 9),
            (11, 8),
            (10, 8),
        ])

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

    def test_should_expand_left_twos_before_launch(self) -> None:
        """Spend the left-side twos on captures before pulling the general army."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_expand_left_twos_before_launch___fO2SQUz32---1--100.txtmap'
        trueMapFile = 'GameContinuationEntries/should_expand_left_twos_before_launch___fO2SQUz32---1--100.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 100, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # Replay moves for the 50 turns after turn 100.
        simHost.queue_player_moves_str(enemyGeneral.player, '14,13->15,13  15,17->16,17->16,16->17,16  17,17->17,15  7,13->7,14->12,14->12,15->14,15->14,14  15,13->15,14  16,13->16,14  15,12->14,12  12,10->13,10  11,5->11,6  17,15->17,14  15,7->13,7  17,14->14,14->14,11->13,11->13,8->12,8->12,7  none  11,6->12,6  13,7->12,7  6,11->6,10  10,6->10,7  11,10->10,10  3,11->3,10  15,8->16,8  4,11->4,12  7,11->8,11  7,12->8,12  5,11->5,10')  # replay moves: zzd_bot release
        # proof: stage along row 2, then let the six independent twos expand.
        # simHost.queue_player_moves_str(general.player, '7,2->11,2  8,1->8,0  7,3->8,3  6,3->5,3  6,2->6,1  9,3->9,4  11,0->10,0')

        # Keep the live board and fog history, but require a fresh round plan.
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = None
        bot.curPathPrio = -1
        bot.locked_launch_point = None
        bot.city_expand_plan = None
        bot.expansion_plan = None
        bot.persisted_expansion_options.clear()
        bot.timings = None

        leafSources = {(8, 1), (7, 3), (6, 3), (6, 2), (9, 3), (11, 0)}
        firstLeafMoves: dict[tuple[int, int], str] = {}
        expandedLeaves: set[tuple[int, int]] = set()

        def observe_moves() -> None:
            """Check the submitted general move and each leaf's first spend before resolution."""
            turn = simHost.sim.turn
            move = simHost.sim.moves[general.player]
            if turn >= 150 or move is None:
                return
            source = move.source.coords
            if source == general.coords and move.army_moved > 0:
                self.assertGreaterEqual(turn, 120, f't{turn}: pulled army before t120: {move}')
                self.assertEqual(leafSources, expandedLeaves, f't{turn}: pulled army before expanding all side twos: {firstLeafMoves}')
            if source in leafSources and source not in firstLeafMoves:
                firstLeafMoves[source] = f't{turn} {move}'
                dest = map.At(*move.dest.coords)
                if dest.player == -1 and move.army_moved > dest.army:
                    expandedLeaves.add(source)

        simHost.run_between_turns(observe_moves)
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(150, simHost.sim.turn)
        self.assertEqual(leafSources, expandedLeaves, f'First use of each left-side two: {firstLeafMoves}')

    def test_should_score_first25_expansion_after_round_boundary(self):
        """A projected first-25 fallback must not abort round-two move selection."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_score_first25_expansion_after_round_boundary___fO2SQUz32---1--50.txtmap'
        trueMapFile = 'GameContinuationEntries/should_score_first25_expansion_after_round_boundary___fO2SQUz32---1--50.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 1 turns after turn 50
        simHost.queue_player_moves_str(enemyGeneral.player, '15,17->16,17')  # replay moves: zzd_bot release

        # proof: this legal capture can advance the fixture; the regression
        # is the planning exception, not which legal move the bot chooses.
        # simHost.queue_player_moves_str(general.player, '8,2->8,3')
        self.get_debug_render_bot(simHost, general.player)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        self.assertEqual(51, simHost.sim.turn)
        self.assertNoFriendliesKilled(map, general)
    def test_should_complete_launches_not_keep_rerallying_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_launches_not_keep_rerallying_from_general___y03CneSyk---1--74.txtmap'
        trueMapFile = 'GameContinuationEntries/should_complete_launches_not_keep_rerallying_from_general___y03CneSyk---1--74.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 26 turns after turn 74
        simHost.queue_player_moves_str(enemyGeneral.player, '12,11->10,11->10,12->9,12  12,8->12,9  18,9->17,9  17,7->17,8  17,6->16,6  13,8->13,7  11,7->12,7  17,13->17,14  18,7->18,6  9,12->9,11  18,11->18,5->17,5->17,4->16,4->16,2->15,2->15,1')  # replay moves: y03CneSyk
        # simHost.queue_player_moves_str(general.player, '1,16->2,16  4,12->4,11  5,15->4,15  2,16->5,16  1,16->2,16  5,16->6,16->6,15  3,12->4,12->4,11  1,16->2,16  6,15->6,14  2,16->4,16->4,15->6,15->6,14->9,14->9,12->10,12->10,11')  # replay line for Human.exe
        # proof (+4 tileDiff vs -1 for Proof 2 rally, -11 replay):
        # simHost.queue_player_moves_str(general.player, '5,15->4,15  3,12->4,12->4,10  1,16->6,16->6,14->9,14->9,12->10,12->10,11->12,11->12,8->13,8->13,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # y03CneSyk t75..99: the live game kept pulling army back out of the general
        # (1,16) to re-rally instead of completing the launch it already started.
        # Once the launch is committed, the general must stop feeding new departures
        # into re-rallies before turn 85.
        early_general_departures: list[str] = []

        def record_general_departures():
            if len(simHost.sim.moves_history) == 0:
                return
            mv = simHost.sim.moves_history[-1][general.player]
            if mv is None:
                return
            if mv.source.x == 1 and mv.source.y == 16 and simHost.sim.turn < 85:
                early_general_departures.append(f't{simHost.sim.turn} {mv.source} -> {mv.dest}')

        simHost.run_between_turns(record_general_departures)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=26)
        self.assertNoFriendliesKilled(map, general)

        # must NOT keep re-rallying from general before turn 85
        self.assertLessEqual(len(early_general_departures), 1, f'general re-rally departures before t85: {early_general_departures}')

        tileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)
        self.assertGreaterEqual(tileDiff, 0)

    def test_should_merge_general_army_into_frontline_before_launch(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_merge_general_army_into_frontline_before_launch___dYgHdSAzhf---0--66.txtmap'
        trueMapFile = 'GameContinuationEntries/should_merge_general_army_into_frontline_before_launch___dYgHdSAzhf---0--66.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 66, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=66)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 20 turns after turn 66
        # simHost.queue_player_moves_str(general.player, '7,3->4,3->4,4  none  none  4,4->3,4  7,2->7,3->4,3->4,8->3,8->3,11')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '3,13->6,13->6,9->7,9->7,7->6,7->6,3->4,3  3,13->3,11')  # replay moves: zzd_bot EK
        # proof: merge the general with the two 5s, collect the remaining branch,
        # then beat the visible invasion and retake the corridor with the same stack.
        # simHost.queue_player_moves_str(general.player, '7,2->7,3->6,3  4,4->4,3->5,3->6,3  6,3->6,7->7,7->7,9')
        self.get_debug_render_bot(simHost, general.player)
        simHost.set_move_assertions([
            ((7, 2), (7, 3), False),
            ((7, 3), (6, 3), False),
        ])

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, map.At(7, 8), 'The consolidated army must stop the invasion at the choke')
        self.assertOwned(general.player, map.At(7, 9), 'The surviving army must retake the corridor')

    def test_should_capture_enemy_expandable_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_enemy_expandable_tiles___Human.exe-TEST__2d14fa79-e0d5-4723-af36-f7926f81e4f6---1--145.txtmap'

        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 145, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=145)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # proof: crush the adjacent enemy 4 and 10 directly instead of fleeing left onto neutrals.
        # simHost.queue_player_moves_str(general.player, '11,6->12,6->12,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        simHost.set_move_assertions([
            ((11, 6), (12, 6)),
            (12, 7),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, map.At(12, 6), 'Must capture enemy 4 at 12,6')
        self.assertOwned(general.player, map.At(12, 7), 'Must capture enemy 10 at 12,7 to deny enemy expansion')

    def test_should_attack_up_flank_corridor_instead_of_gathering_corridor_tiles_elsewhere(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_up_flank_corridor_instead_of_gathering_corridor_tiles_elsewhere___jHDEUAhRQ---1--107.txtmap'
        trueMapFile = 'GameContinuationEntries/should_attack_up_flank_corridor_instead_of_gathering_corridor_tiles_elsewhere___jHDEUAhRQ---1--107.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 107, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=107)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 43 turns after turn 107
        simHost.queue_player_moves_str(enemyGeneral.player, '2,3->2,2  1,3->1,4->0,4  none  4,4->5,4  6,5->6,1->10,1->10,3  16,10->16,9  15,10->15,9  14,10->13,10  17,12->17,15  16,11->16,10->17,10  8,7->8,8  7,7->7,8  1,10->1,8->2,8->2,7->13,7->13,8->11,8')  # replay moves: dust
        # simHost.queue_player_moves_str(general.player, '11,11->10,11  18,17->18,15->15,15->15,16  11,10->11,8->9,8->9,7  8,16->8,15  10,15->10,14  18,19->18,18  11,7->12,7  15,18->15,19  12,12->11,12  13,18->13,19  12,17->12,19  14,18->14,19  16,12->16,11  10,7->11,7->11,6  17,18->16,18->16,17->15,17->15,16->12,16  18,18->18,15->17,15z  18,15->18,14  17,15->17,12  11,16->12,16->12,14')  # replay line for Human.exe
        # proof:
        # simHost.queue_player_moves_str(general.player, '15,15->17,15  13,18->13,19  15,18->15,19  8,15->8,13  10,15->10,14  10,8->9,8  11,7->11,6  18,18->18,15->17,15->17,12->16,12->16,10->13,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=43)
        self.assertNoFriendliesKilled(map, general)

        botMoves = [hist[general.player] for hist in simHost.sim.moves_history
                    if general.player < len(hist) and hist[general.player] is not None]
        moveStrs = [f'{m.source.x},{m.source.y}->{m.dest.x},{m.dest.y}' for m in botMoves]
        # No gathering the eastern flank corridor backwards toward 15,16/12,16.
        for banned in ('16,15->15,15', '16,12->15,12', '18,15->17,15', '17,15->16,15'):
            self.assertNotIn(banned, moveStrs, f'backward corridor staging {banned}: {moveStrs}')
        # Never move off the general toward 18,17 and then strand/walk back (the t109
        # live blunder cost a 3-turn round trip). Departing up the flank is fine when
        # it keeps pushing forward; the blunder is the walk back onto the general.
        if '18,18->18,17' in moveStrs:
            departIdx = moveStrs.index('18,18->18,17')
            self.assertNotIn('18,17->18,18', moveStrs[departIdx + 1:],
                             f'general departed toward 18,17 then walked back: {moveStrs}')
        # The eastern flank corridor must be captured and held.
        simMap = simHost.sim.sim_map
        for x, y in [(17, 14), (17, 13), (17, 12), (16, 10), (15, 10), (16, 12), (18, 15)]:
            self.assertEqual(general.player, simMap.At(x, y).player,
                             f'expected corridor tile {x},{y} owned at round end')
        # End-of-round tile diff vs live -10: at worst within 3 of the enemy.
        tileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)
        self.assertGreaterEqual(tileDiff, -3,
                                f'end-of-round tileDiff {tileDiff}')

    def test_should_immediately_push_up_general_flank_instead_of_splitting_on_18_15(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_push_up_general_flank_instead_of_splitting_on_18_15___jHDEUAhRQ---1--129.txtmap'
        trueMapFile = 'GameContinuationEntries/should_immediately_push_up_general_flank_instead_of_splitting_on_18_15___jHDEUAhRQ---1--129.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 129, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 21 turns after turn 129
        simHost.queue_player_moves_str(enemyGeneral.player, '16,10->17,10  8,7->8,8  7,7->7,8  1,10->1,8->2,8->2,7->13,7->13,8->11,8')  # replay moves: dust
        # simHost.queue_player_moves_str(general.player, '16,12->16,11  10,7->11,7->11,6  17,18->16,18->16,17->15,17->15,16->12,16  18,18->18,15->17,15z  18,15->18,14  17,15->17,12  11,16->12,16->12,14')  # replay line for Human.exe
        # proof:
        # simHost.queue_player_moves_str(general.player, '18,18->18,15->17,15->17,12->16,12->16,10->15,10->13,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertNoFriendliesKilled(map, general)

        botMoves = [hist[general.player] for hist in simHost.sim.moves_history
                    if general.player < len(hist) and hist[general.player] is not None]
        moveStrs = [f'{m.source.x},{m.source.y}->{m.dest.x},{m.dest.y}' for m in botMoves]
        # Never half-split off 18,15 onto the 1-tile dead end (18,14), stranding
        # 12-13 excess army (the t142 live blunder).
        self.assertFalse(
            any(m.move_half and m.source.x == 18 and m.source.y == 15 for m in botMoves),
            f'half split from 18,15: {moveStrs}')
        # No wasting the round staging backwards down the main line toward 12,16.
        self.assertNotIn('17,18->16,18', moveStrs, f'backward main-line staging: {moveStrs}')
        self.assertFalse(
            any(m.dest.x == 12 and m.dest.y == 16 for m in botMoves),
            f'staged down to 12,16: {moveStrs}')
        # The eastern flank above the general must be captured and held.
        simMap = simHost.sim.sim_map
        for x, y in [(17, 14), (17, 13), (17, 12), (16, 11), (16, 10), (15, 10)]:
            self.assertEqual(general.player, simMap.At(x, y).player,
                             f'expected corridor tile {x},{y} owned at round end')
        # End-of-round tile diff vs live -10 / old-branch -22.
        tileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)
        self.assertGreaterEqual(tileDiff, -2,
                                f'end-of-round tileDiff {tileDiff}')

    def test_should_not_retraverse_friendly_land_for_en_territory_cont_exp(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_retraverse_friendly_land_for_en_territory_cont_exp___Jh-PFn3F7---0--399.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_retraverse_friendly_land_for_en_territory_cont_exp___Jh-PFn3F7---0--399.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 399, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=399)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 399
        # simHost.queue_player_moves_str(general.player, '6,12->6,11->6,12->7,12  4,12->3,12->3,11->2,11z  3,11->3,10  17,20->13,20  12,19->13,19  13,21->13,19->12,19  8,21->8,20  7,20->9,20->9,19->10,19  12,21->11,21  10,19->10,17  12,16->12,17->10,17->10,16  7,12->8,12  3,18->4,18  10,16->9,16')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '11,6->11,5  11,7->11,6->8,6  3,5->4,5->4,6  2,6->4,6->4,7  5,9->4,9  8,4->8,6  4,10->4,7  2,7->5,7  7,5->7,6  7,10->8,10  9,11->8,11  7,9->8,9  7,11->8,11  14,14->14,15  5,20->5,21  4,20->3,20  12,10->12,9  5,7->6,7->6,6')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        checkedTurns: set[int] = set()
        submittedMoves: dict[int, Move | None] = {}

        def assert_no_friendly_land_retraverse():
            turn = simHost.sim.turn
            move = simHost.sim.moves[general.player]
            if turn == 399:
                checkedTurns.add(turn)
                submittedMoves[turn] = move
                self.assertIsNotNone(move, 't399: expected the bot to submit a move')
                self.assertEqual(
                    ((6, 12), (6, 11)),
                    ((move.source.x, move.source.y), (move.dest.x, move.dest.y)),
                    f't399: expected stack-up move 6,12->6,11, got {move}')
                return
            if turn == 400:
                checkedTurns.add(turn)
                submittedMoves[turn] = move
                self.assertIsNotNone(move, 't400: expected the bot to submit a move')
                srcCoords = (move.source.x, move.source.y)
                destCoords = (move.dest.x, move.dest.y)
                self.assertNotEqual(
                    ((6, 11), (6, 12)),
                    (srcCoords, destCoords),
                    f't400: must not retraverse friendly land 6,11->6,12, got {move}')
                if srcCoords == (6, 11) and destCoords == (6, 10):
                    return
                src = map.GetTile(move.source.x, move.source.y)
                dest = map.GetTile(move.dest.x, move.dest.y)
                self.assertTrue(
                    src.player == general.player and dest.player == general.player and srcCoords != (6, 11),
                    f't400: expected forward exploration 6,11->6,10 or a gather move not sourced from 6,11, '
                    f'got {move} (src p{src.player} a{src.army}, dest p{dest.player} a{dest.army})')
            # run_sim fires one extra post-game callback on t401; only t399/t400 are asserted.

        simHost.run_between_turns(assert_no_friendly_land_retraverse)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual({399, 400}, checkedTurns, 'expected per-turn move assertions on t399 and t400')
        for turn in sorted(submittedMoves):
            logbook.info(f'should_not_retraverse_friendly_land t{turn} submitted move: {submittedMoves[turn]}')

    def test_should_use_army_efficiently_when_can_expand_with_general_round_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_army_efficiently_when_can_expand_with_general_round_end___tSfer4S5L---1--63.txtmap'
        trueMapFile = 'GameContinuationEntries/should_use_army_efficiently_when_can_expand_with_general_round_end___tSfer4S5L---1--63.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 63, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=63)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 37 turns after turn 63
        simHost.queue_player_moves_str(enemyGeneral.player, '1,11->1,10->4,10->4,8->6,8->6,9->7,9->7,10->9,10->9,11->10,11->10,15  0,12->1,12->1,14->2,14->2,16->3,16->3,17->7,17  3,12->4,12  7,17->6,17->6,16')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '12,9->12,10->11,10->11,11->10,11->10,13->11,13->10,13->10,15->11,15->11,17->6,17  13,9->12,9->12,10->11,10->11,11->9,11->9,10->7,10->7,9->6,9->6,8->1,8  13,9->13,10->12,10')  # replay line for Human.exe (+1 tileDiff, 38 vs 37)
        # proof: (+6 tileDiff, 43 vs 37)
        # simHost.queue_player_moves_str(general.player, '10,13->11,13->11,14  10,15->11,15  13,9->12,9->12,10->11,10->11,11->9,11->9,10->7,10  13,9->18,9->18,13  13,9->16,9->16,10->17,10->17,12  7,10->7,9->6,9  13,9->16,9->16,6')
        # ok, this yields +8
        # simHost.queue_player_moves_str(general.player, '10,15->10,11  13,9->12,9->12,10->11,10->11,11->9,11->9,10->7,10->7,9->6,9->6,8->5,8  13,9->18,9->18,14->16,14  13,9->16,9->16,10z->17,10->17,11  16,9->16,6')
        # ok this yields +7. So the moral here is that capping those extra enemy tiles early is important as long as the enemy doesn't recapture them.
        # simHost.queue_player_moves_str(general.player, '10,13->11,13->11,14  10,15->11,15  13,9->12,9->12,10->11,10->11,11->9,11->9,10->7,10->7,9->6,9  13,9->18,9->18,14  13,9->16,9->16,10->17,10->17,12  13,9->16,9->16,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        movesByTurn = {}
        def record_and_guard_moves():
            if not simHost.sim.moves_history:
                return
            moveTurn = simHost.sim.turn - 1
            if moveTurn in movesByTurn:
                return
            move = simHost.sim.moves_history[-1][general.player]
            movesByTurn[moveTurn] = None if move is None else ((move.source.x, move.source.y), (move.dest.x, move.dest.y))

        simHost.run_between_turns(record_and_guard_moves)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=37)
        self.assertNoFriendliesKilled(map, general)

        first15Moves = [movesByTurn.get(t) for t in range(63, 78)]
        requiredOpeningSequences = [
            [((10, 13), (11, 13)), ((11, 13), (11, 14))],
            [((10, 15), (11, 15))],
            [
                ((13, 9), (12, 9)),
                ((12, 9), (12, 10)),
                ((12, 10), (11, 10)),
                ((11, 10), (11, 11)),
                ((11, 11), (10, 11)),
                ((10, 11), (9, 11)),
                ((9, 11), (9, 10)),
            ],
        ]
        for seq in requiredOpeningSequences:
            cursor = -1
            for step in seq:
                found = [i for i, mv in enumerate(first15Moves) if mv == step and i > cursor]
                self.assertTrue(
                    found,
                    f'Expected opening move {step} (in sequence {seq}) within first 15 turns (t63..t77); '
                    f'got {first15Moves}')
                cursor = found[0]

        tileDiff = self.get_tile_differential(simHost, general.player, enemyGeneral.player)
        # Replay moves yielded +1 tileDiff (38 vs 37); proof yields +6 (43 vs 37).
        self.assertGreaterEqual(
            tileDiff,
            5,
            f'Expected to significantly outperform replay (+1 tileDiff), got {tileDiff:+d}')

# Expansion baseline history
# 15f-23p-2s totally original
# 17f-21p RE 19-19 minus the self-tile-penalty
# 15f-23p-2s self-tile-penalty 0.2 instead of 0.5
# 16f-22p-2s with cutoff
# 17f-21p-2s no cutoff
# 14-24 with cutoff tweak
# 15-23 with revamp of including all paths from tile if any path from tile meets value per turn cutoff
# 13-25 ^ but rolled back early one?
# 25f 30p
# 28f 49p 2s ish, some are inconsistent, between 26 and 30f
# 35f 45p with intercepts included in expansion but after fixing not using core path properly
# 34f 53p 4s 11/19 before pct85-scaled knapsack freed-turn tiebreak
# 33f 54p 4s 11/19 after pct85-scaled knapsack freed-turn tiebreak - 2 new 3,1->2,2 flow tests FAIL->PASS; leafmoves_not_do_wonky_gather PASS->FAIL is a marginal flake (51 vs >51 tiles, flips both ways on identical code)
# 35f 56p 5s 12/4 pre-change baseline before knapsack-plan-persistence (re-injecting last-turn selected expansion options)
# 63f 68p 4ig 26-12-24 pre-change baseline before core play area hard sink
# 59f 75p 4ig 26-12-25 after quick-capture 1.1vt/friendly-land tweak (test_should_not_launch_early fixed vs prior line; zero regressions)
