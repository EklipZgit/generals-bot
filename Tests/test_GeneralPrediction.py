import os
import pathlib
import random
import time
import traceback
import typing

import logbook

import SearchUtils
from BotModules.BotTargeting import BotTargeting
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from ViewInfo import TargetStyle
from bot_ek0x45 import EklipZBot


class GeneralPredictionTests(TestBase):
    def __init__(self, testName):
        super().__init__(testName)

        # TestBase.GLOBAL_BYPASS_REAL_TIME_TEST = True

    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_tile_deltas = True
        bot.info_render_general_undiscovered_prediction_values = True
        bot.info_render_army_emergence_values = True
        bot.info_render_flow_expand = False
        bot.armyTracker.log_debug = True
        # bot.info_render_
        # bot.info_render_general_undiscovered_prediction_values = True

        return bot

    def template(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_duplicate_gather_army_exit_from_fog___BeXQydQAn---b--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        outTile = playerMap.At(14, 15)
        inTile = playerMap.At(15, 16)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][inTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][outTile])

    # failing
    def test_should_limit_ffa_general_location_based_on_player_only_having_15_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_limit_ffa_general_location_based_on_15_tiles___Qlpc07mHW---5--39.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 39, fill_out_tiles=True)
        enemyGeneral = map.generals[3]
        enTile = map.At(10, 25)
        enTile.player = enemyGeneral.player
        enTile.army = 1

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=39)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '9,23->9,24')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 26
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        outTile = playerMap.At(14, 15)
        inTile = playerMap.At(15, 16)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][inTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][outTile])

    # failing
    def test_should_not_allow_pathing_through_enemy_generals_when_limiting_general_positions(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_pathing_through_enemy_generals_when_limiting_general_positions___UGJKyIutV---1--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)
        gen1 = self.move_enemy_general(map, map.generals[0], 9, 1)
        gen2 = self.move_enemy_general(map, map.generals[3], 0, 5)
        redTile = map.At(0, 4)

        redTile.player = 0
        redTile.army = 11

        for tile in [
            map.At(1, 1),
            map.At(2, 1),
            map.At(3, 1),
        ]:
            tile.player = 0
            tile.army = 1

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '2,5->1,5')
        simHost.reveal_player_general(2, general.player, hidden=True)
        simHost.reveal_player_general(0, general.player, hidden=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[gen1.player][playerMap.At(gen1.x, gen1.y)])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[gen1.player][playerMap.At(0, 9)])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[gen1.player][playerMap.At(4, 1)])

    def test_should_correctly_predict_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_correctly_predict_general_location___1KRpoWTgQ---1--2.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 2, fill_out_tiles=True)
        oldGen = enemyGeneral
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 6, 5)
        oldGen.army = 0
        oldGen.player = -1
        enemyGeneral.army = 2

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=2)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  6,5->5,5->5,6->5,7->5,8->6,8z->7,8->8,8->8,9')
        simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  3,17->3,16->3,15->4,15->4,14->4,13->4,12->4,11->4,10->5,10->5,9->6,9->7,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(6, 5),
            playerMap.At(7, 6),
            playerMap.At(10, 9),
        ]

        shouldNotBe = [
            playerMap.At(4, 3),
            playerMap.At(4, 5),
            playerMap.At(5, 5),
            playerMap.At(2, 5),
            playerMap.At(10, 8),
        ]

        for tile in shouldBe:
            self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
        for tile in shouldNotBe:
            self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

    def test_should_properly_predict_enemy_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_properly_predict_enemy_general_location___19aFPxtMy---1--62.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 62, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=62)
        rawMap.At(15, 12).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.sim.set_tile_vision(general.player, 15, 12, hidden=True, undiscovered=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,12->15,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(14, 18),
            playerMap.At(19, 21),
            playerMap.At(6, 14),
        ]

        shouldNotBe = [
            playerMap.At(3, 6),
            playerMap.At(6, 7),
            playerMap.At(0, 21),
        ]

        for tile in shouldBe:
            self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
        for tile in shouldNotBe:
            self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

    def test_should_not_under_constrain_enemy_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_under_constrain_enemy_general_location___Kj2jWIDxL---1--75.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)
        rawMap.At(6, 8).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,8->5,8')
        simHost.queue_player_moves_str(general.player, '3,8->4,8->5,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 26
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(15, 12),
        ]

        shouldNotBe = [
            playerMap.At(20, 19),
        ]

        for tile in shouldBe:
            self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
        for tile in shouldNotBe:
            self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

    def test_should_immediately_re_evaluate_target_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49_actual_spawn.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 49, fill_out_tiles=True)

        ogFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49.txtmap'
        rawMap, _ = self.load_map_and_general(ogFile, respect_undiscovered=True, turn=49)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,3->9,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 34
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(5, 11),
        ]

        shouldNotBe = [
            playerMap.At(5, 12),
            playerMap.At(0, 11),
        ]

        for tile in shouldBe:
            self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
        for tile in shouldNotBe:
            self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

        targPath = bot.shortest_path_to_target_player
        endTile = targPath.tail.tile
        emergenceVal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][endTile]

        self.assertGreater(emergenceVal, 10, f'target player path ending in {str(endTile)} did not end at the high emergence new prediction.')

    # failing
    def test_should_re_evaluate_spawn_as_attacks_opp(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49_actual_spawn.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 49, fill_out_tiles=True)

        ogFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49.txtmap'
        rawMap, _ = self.load_map_and_general(ogFile, respect_undiscovered=True, turn=49)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,3->9,3  5,11->6,11->7,11->8,11->9,11->10,11->11,11->12,11->13,11  5,11->5,10->5,9->4,9->4,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 34
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(5, 11),
        ]

        shouldNotBe = [
            playerMap.At(5, 12),
            playerMap.At(0, 11),
            playerMap.At(6, 0),
            playerMap.At(0, 1),
        ]

        shouldNotBeCareLess = [
            playerMap.At(3, 10),  # TECHNICALLY we can tell from the fact that the 9 had to move across friendly tiles that the general is on the right half of the prediction zone, but not that fancy yet.
        ]

        with self.subTest(careLess=False):

            for tile in shouldBe:
                self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
            for tile in shouldNotBe:
                self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

            targPath = bot.shortest_path_to_target_player
            endTile = targPath.tail.tile
            emergenceVal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][endTile]

            self.assertGreater(emergenceVal, 10, f'target player path ending in {str(endTile)} did not end at the high emergence new prediction.')

        with self.subTest(careLess=True):
            for tile in shouldNotBeCareLess:
                self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile],
                                 f'{str(tile)} should not be allowed')

    def test_should_build_land_between_known_emergences(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49_actual_spawn.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 49, fill_out_tiles=True)

        ogFile = 'GameContinuationEntries/should_immediately_re_evaluate_target_path___Pmzuw7IAX---0--49.txtmap'
        rawMap, _ = self.load_map_and_general(ogFile, respect_undiscovered=True, turn=49)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,3->9,3  5,11->6,11->7,11->8,11->9,11->10,11->11,11->12,11->13,11  5,11->5,10->5,9->4,9->4,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 34
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=15)
        self.assertIsNone(winner)

        self.assertGreater(len(playerMap.players[enemyGeneral.player].tiles), 16)

    # failing
    def test_should_limit_general_to_launch_timing(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_limit_general_to_launch_timing___Hx1ru6UDJ---0--47.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 47, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=47)
        rawMap.At(10, 0).reset_wrong_undiscovered_fog_guess()
        rawMap.At(6, 13).reset_wrong_undiscovered_fog_guess()
        rawMap.At(7, 13).reset_wrong_undiscovered_fog_guess()
        # rawMap.At(10, 0).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '6,15->6,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        shouldBe = [
            playerMap.At(11, 10),
            playerMap.At(12, 6),
            playerMap.At(1, 6),
            playerMap.At(9, 7),  # actual spawn
            playerMap.At(13, 7),
        ]

        shouldNotBe = [
            playerMap.At(1, 5),
            playerMap.At(15, 18),
            playerMap.At(15, 16),
        ]

        for tile in shouldBe:
            self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should be allowed')
        for tile in shouldNotBe:
            self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][tile], f'{str(tile)} should not be allowed')

    # failing
    def test_should_set_emergence_around_uncovered_initial_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_set_emergence_around_uncovered_initial_tiles___gUX8yTL0J---1--194.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 194, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=194)
        rawMap.At(17, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.At(18, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.At(19, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.At(19, 16).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertTrue(bot._map.euclidDist(17, 7, bot.targetPlayerExpectedGeneralLocation.x, bot.targetPlayerExpectedGeneralLocation.y) < 5, 'should pick somewhere pretty central to the players tile-mass')

    def test_should_not_over_emerge_initial_trail(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_predict_general_too_deep_in_fog_when_not_initial_trail___tg5Cb-aZW---1--37.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 37, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=37)

        for tile in rawMap.players[enemyGeneral.player].tiles:
            tile.reset_wrong_undiscovered_fog_guess()
            tile.isGeneral = False
        rawMap.generals[enemyGeneral.player] = None

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '11,9->10,9->9,9->8,9->8,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        farTile = playerMap.At(1, 4)
        realEnGenSpawn = playerMap.At(1, 7)
        closerTile = playerMap.At(0, 8)
        impossibleTile = playerMap.At(3, 0)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][farTile])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][realEnGenSpawn])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][closerTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][impossibleTile])

        emergenceValFar = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][farTile]
        emergenceValReal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][realEnGenSpawn]
        emergenceValClose = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][closerTile]

        self.assertLess(emergenceValReal, 70)
        self.assertLess(emergenceValFar, 70)
        self.assertLess(emergenceValClose, 70)

    def test_should_limit_top_path__when_exploring_branch_in_other_direction(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_predict_general_too_deep_in_fog_when_not_initial_trail___tg5Cb-aZW---1--37.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 37, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=37)

        for tile in rawMap.players[enemyGeneral.player].tiles:
            tile.reset_wrong_undiscovered_fog_guess()
            tile.isGeneral = False
        rawMap.generals[enemyGeneral.player] = None

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '11,9->10,9->9,9->7,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        farTile = playerMap.At(1, 4)
        realEnGenSpawn = playerMap.At(1, 7)
        closerTile = playerMap.At(0, 8)

        # this is now impossible because we see 4 tiles along the bottom
        impossibleTile = playerMap.At(4, 0)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][farTile])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][realEnGenSpawn])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][closerTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][impossibleTile])

        emergenceValFar = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][farTile]
        emergenceValReal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][realEnGenSpawn]
        emergenceValClose = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][closerTile]

        self.assertLess(emergenceValReal, 70)
        self.assertLess(emergenceValFar, 70)
        self.assertLess(emergenceValClose, 70)

    def test_should_limit_top_path__when_exploring_branch_in_other_direction__find_more_on_trail_limit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_predict_general_too_deep_in_fog_when_not_initial_trail__alt___tg5Cb-aZW---1--37.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 37, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=37)

        for tile in rawMap.players[enemyGeneral.player].tiles:
            tile.reset_wrong_undiscovered_fog_guess()
            tile.isGeneral = False
        rawMap.generals[enemyGeneral.player] = None

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '11,9->10,9->9,9->7,9  15,8->14,8->14,9->10,9->10,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertIsNone(winner)

        farTile = playerMap.At(1, 4)
        realEnGenSpawn = playerMap.At(1, 7)
        closerTile = playerMap.At(0, 8)

        # this is now impossible because we see 4 tiles along the bottom
        impossibleTile = playerMap.At(8, 0)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][farTile])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][realEnGenSpawn])
        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][closerTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][impossibleTile])

        emergenceValFar = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][farTile]
        emergenceValReal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][realEnGenSpawn]
        emergenceValClose = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][closerTile]

        self.assertLess(emergenceValReal, 70)
        self.assertLess(emergenceValFar, 70)
        self.assertLess(emergenceValClose, 70)

    def test_should_choose_max_locality_from_valid_general_positions(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_choose_max_locality_from_valid_general_positions___t4J6NOKOM---0--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.emergenceLocationMap[enemyGeneral.player][enemyGeneral] = 0
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertLess(bot._map.euclidDist(7, 4, bot.targetPlayerExpectedGeneralLocation.x, bot.targetPlayerExpectedGeneralLocation.y), 4)

    def test_should_not_prune_top_map_just_because_fog_discovered_neutral_previously(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_prune_top_map_just_because_fog_discovered_neutral_previously___n86AEbErE---0--151.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 151, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=151)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,11->2,11->2,13->3,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(6, 1)], "should not mis-eliminate the general")

    # failing
    def test_should_not_mis_predict_general_location_for_weird_start(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for finalPath in [
            '18,12->16,12->16,13->13,13->13,14->8,14->8,12',
            '18,12->16,12->16,13->13,13->13,14->11,14->11,13->8,13'
        ]:
            with self.subTest(finalPath=finalPath):
                mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start__actual___n5lR2mrz----1--44.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1, fill_out_tiles=True)

                mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start___n5lR2mrz----1--44.txtmap'
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
                gMoves = ('None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                        + '0,13->1,13->1,11->8,11->8,12')

                enMoves = ('None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                        + '18,12->16,12->16,13->14,13->14,14->9,14  '
                        + finalPath)
                simHost.queue_player_moves_str(general.player, gMoves)
                simHost.queue_player_moves_str(enemyGeneral.player, enMoves)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=46)
                self.assertIsNone(winner)

                self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(18, 12)])
                self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(12, 3)])
                self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(20, 11)])

    def test_should_not_mis_predict_general_location_for_abusive_start(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        for enStart in [
            'None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  ',
        ]:
            for finalPath, longDist in [
                 ('18,12->16,12->16,13->13,13->13,14->8,14->8,12', False),
                 ('18,12->16,12->16,13->13,13->13,14->11,14->11,13->8,13', True),
            ]:
                with self.subTest(finalPath=finalPath, enStart=enStart):
                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start__actual___n5lR2mrz----1--44.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1, fill_out_tiles=True)

                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start___n5lR2mrz----1--44.txtmap'
                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
                    gMoves = ('None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                            + '0,13->1,13->1,11->8,11->8,12')

                    enMoves = (enStart
                            + '18,12->16,12->16,13->14,13->14,14->9,14  '
                            + finalPath)
                    simHost.queue_player_moves_str(general.player, gMoves)
                    simHost.queue_player_moves_str(enemyGeneral.player, enMoves)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=46)
                    self.assertIsNone(winner)

                    self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(18, 12)])
                    self.assertEqual(longDist, bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(20, 11)])
                    self.assertEqual(longDist, bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(12, 3)])
                    self.assertEqual(longDist, bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(13, 2)])
                    self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(13, 1)])

    def test_should_not_mis_predict_general_location_for_abusive_start__first_tendril(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        for enStart in [
            'None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  ',
        ]:
            for finalPath in [
                '18,12->16,12->16,13->13,13->13,14->8,14->8,12',
                '18,12->16,12->16,13->13,13->13,14->11,14->11,13->8,13',
            ]:
                with self.subTest(finalPath=finalPath, enStart=enStart):
                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start__actual___n5lR2mrz----1--44.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1, fill_out_tiles=True)

                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start___n5lR2mrz----1--44.txtmap'
                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
                    gMoves = ('None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                            + '0,13->1,13->1,11->8,11->8,13->9,13->9,14')

                    enMoves = (enStart
                            + '18,12->16,12->16,13->14,13->14,14->9,14  '
                            + finalPath)
                    simHost.queue_player_moves_str(general.player, gMoves)
                    simHost.queue_player_moves_str(enemyGeneral.player, enMoves)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=38)
                    self.assertIsNone(winner)

                    self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(18, 12)])
                    self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(12, 3)])
                    self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(20, 11)])

    def test_should_not_mis_predict_general_location_for_abusive_start__first_tendril__later_launch(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        for enStart in [
            'None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  None  ',
            'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  18,12->16,12  None  None  ',
        ]:
            for finalPath in [
                '18,12->16,12->16,13->13,13->13,14->8,14->8,12',
                '18,12->16,12->16,13->13,13->13,14->11,14->11,13->8,13',
            ]:
                with self.subTest(finalPath=finalPath, enStart=enStart):
                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start__actual___n5lR2mrz----1--44.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1, fill_out_tiles=True)

                    mapFile = 'GameContinuationEntries/should_not_mis_predict_general_location_for_weird_start___n5lR2mrz----1--44.txtmap'
                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
                    gMoves = ('None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                            + '0,13->1,13->1,11->8,11->8,13->9,13->9,14')

                    enMoves = (enStart
                            + '18,12->16,12->16,13->14,13->14,14->10,14  '
                            + finalPath)
                    simHost.queue_player_moves_str(general.player, gMoves)
                    simHost.queue_player_moves_str(enemyGeneral.player, enMoves)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=38)
                    self.assertIsNone(winner)

                    self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(18, 12)])
                    self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(12, 3)])
                    self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(20, 11)])

    def test_should_convert_final_valid_tile_into_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_convert_final_valid_tile_into_general___ajPs0-Z_w---1--342.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 342, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 2, 12)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=342)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '6,13->6,14->5,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        expectedToBeGeneral = playerMap.At(2, 12)
        self.assertTrue(expectedToBeGeneral.isGeneral)
        self.assertEqual(enemyGeneral.player, expectedToBeGeneral.player)

    # failing
    def test_should_prioritize_things_inside_the_bounds_of_minimum_connected_mst_range(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_eliminate_anything_outside_the_bounds_of_minimum_connected_mst_range__actual__hFVc9L3b2---1--99.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 99, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_eliminate_anything_outside_the_bounds_of_minimum_connected_mst_range___hFVc9L3b2---1--99.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=99)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,11->12,12')
        simHost.queue_player_moves_str(general.player, 'None  13,13->13,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        # should keep the emergence we added in the back area.
        self.assertGreater(bot.armyTracker.emergenceLocationMap[enemyGeneral.player][playerMap.At(16, 2)], 9)
        # should have dropped the emergence that was added to the spurious right side after we realized it is unlikely to be valid.
        self.assertLess(bot.armyTracker.emergenceLocationMap[enemyGeneral.player][playerMap.At(17, 9)], 2)

    def test_should_not_mis_predict_general_from_odd_start(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_mis_predict_general_from_odd_start___yEYQfURCl---0--2.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 2, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=2)
        self.reset_general(rawMap, enemyGeneral)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                                                       '8,16->8,21->14,21  8,16->8,19->7,19->7,20->4,20  8,16->8,18->12,18  8,16->7,16->7,15')
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  '
                                                            '4,3->3,3->3,7->2,7->2,15->4,15  4,3->3,3->3,7->2,7->2,15->7,15->7,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.05, turns=68)
        self.assertIsNone(winner)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(4, 3)])
        # self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(12, 3)])
        # self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(20, 11)])

    def test_should_not_keep_bad_general_as_general_after_discovers_not_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_keep_bad_general_as_general_after_discovers_not_general___yEYQfURCl---0--94.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 94, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 4, 3)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=94)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '2,8->2,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        notGen = playerMap.At(2, 6)
        self.assertFalse(notGen.isGeneral)
        self.assertIsNone(playerMap.generals[enemyGeneral.player])
        self.assertNotEqual(notGen, bot.targetPlayerExpectedGeneralLocation)

    # failing
    def test_should_make_reasonable_general_predictions_based_on_late_far_encounter(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_use_blocking_army_to_expand__actual___o0Re_00zz---1--88.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 88, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_use_blocking_army_to_expand___o0Re_00zz---1--88.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,4->13,4  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 24

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        almostCertainlyNotGeneralEmVal = bot.armyTracker.get_prediction_value_x_y(enemyGeneral.player, 12, 4)
        moreLikelyGeneral = bot.armyTracker.get_prediction_value_x_y(enemyGeneral.player, 4, 9)
        self.assertGreater(moreLikelyGeneral, almostCertainlyNotGeneralEmVal, 'should have lower prediction for tile highly unlikely to be general')
        self.assertGreater(moreLikelyGeneral, 10, 'should have good prediction for tile reasonably into the fog')
        self.assertLess(almostCertainlyNotGeneralEmVal, 5, 'should have lower prediction for tile highly unlikely to be general')

    def test_should_keep_diving_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_diving_wtf___77gwInmiz---0--375.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 375, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 16, 7)
        enemyGeneral.army = 4

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=375)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,9->10,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertEqual(map.player_index, winner)

    def test_should_pick_central_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_pick_central_general_location___PH1_vGrSj---0--71.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 71, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=71)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_pick_central_general_location")

    def test_should_not_spend_literal_ages_on_FFA_general_prediction_from_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_spend_literal_ages_on_FFA_general_prediction_from_fog___QVy9h9CfV---5--86.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 86, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=86)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        self.queue_all_other_players_leafmoves(simHost)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()

        start = time.perf_counter()
        bot.last_init_turn = 0
        bot.recalculate_player_paths(force=True)
        duration = time.perf_counter() - start

        self.assertLess(duration, 0.020)

    def test_should_not_spend_literal_ages_on_FFA_general_prediction_from_fog__earlier(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_spend_literal_ages_on_FFA_general_prediction_from_fog__earlier___QVy9h9CfV---5--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        self.queue_all_other_players_leafmoves(simHost)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()

        start = time.perf_counter()
        bot.last_init_turn = 0
        bot.recalculate_player_paths(force=True)
        duration = time.perf_counter() - start

        self.assertLess(duration, 0.020)

    def test_shouldnt_mess_up_the_emergence_values_for_no_apparent_reason_after_discovering_expected_1(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/shouldnt_mess_up_the_emergence_values_for_no_apparent_reason_after_discovering_expected_1___B-OhXQP69---1--87.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 87, fill_out_tiles=True)
        map.At(4, 9).army = 1
        map.At(0, 14).army = 2

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,5->7,5')
        simHost.queue_player_moves_str(general.player, '6,9->5,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        goodTile = playerMap.At(0, 8)
        goodTileVal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][goodTile]
        badTiles = [
            playerMap.At(7, 16),
            playerMap.At(6, 17),
            playerMap.At(3, 0),
        ]
        for badTile in badTiles:
            badTileVal = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][badTile]
            self.assertGreater(goodTileVal, badTileVal * 1.5, f'{goodTile} should have had a much better prediction val than {badTile}')

    def test_should_eliminate_impossible_spawn_locations_by_bifurcating_map_after_turn_50(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_eliminate_impossible_spawn_locations_by_bifurcating_map_after_turn_50___3t__cnSLF---1--81.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 81, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=81)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '14,7->14,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.armyTracker.uneliminated_emergence_events[enemyGeneral.player][playerMap.At(7, 7)] = 25
        bot.armyTracker.uneliminated_emergence_event_city_perfect_info[enemyGeneral.player].add(playerMap.At(7, 7))

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(18, 0)], 'should consider this not possible spawn since left side emergence guarantees no path through mountains')

    def test_should_not_drop_general_predictions_on_collision(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        for misjudgedEnemyFog in [True, False]:
            for enemyCollides in [False, True]:
                with self.subTest(misjudgedEnemyFog=misjudgedEnemyFog, enemyCollides=enemyCollides):
                    mapFile = 'GameContinuationEntries/should_not_drop_general_predictions_on_collision___eoG3JrdLe---1--92.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)
                    if misjudgedEnemyFog:
                        map.At(4, 6).reset_wrong_undiscovered_fog_guess()
                        map.At(5, 6).reset_wrong_undiscovered_fog_guess()
                        map.At(11, 2).player = enemyGeneral.player
                        map.At(12, 2).player = enemyGeneral.player
                        map.At(11, 2).army = 1
                        map.At(12, 2).army = 1

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    if enemyCollides:
                        simHost.queue_player_moves_str(enemyGeneral.player, '3,8->4,8')
                    simHost.queue_player_moves_str(general.player, '4,8->4,7')
                    bot = self.get_debug_render_bot(simHost, general.player)

                    ogEmergence = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][map.At(7, 2)]
                    self.assertGreater(ogEmergence, 9)

                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                    self.assertNoFriendliesKilled(map, general)

                    emergence = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][map.At(7, 2)]
                    self.assertGreater(emergence, 9)

    def test_should_not_overestimate_emergence_and_underestimate_general_dist(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78__actual.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 78, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,7->6,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertEmergenceLessThanXY(bot, 7, 7, 50)
        self.assertEmergenceLessThanXY(bot, 8, 7, 50)
        self.assertEmergenceGreaterThanXY(bot, enemyGeneral.x, enemyGeneral.y, self.get_emergence_xy(bot, 8, 7))

    def test_should_limit_based_on_no_standing_army_in_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for generalArmy in [4, 3, 2]:  # 1 would trigger no possible gen spawns and then the spawn validity would reset.
            with self.subTest(generalArmy=generalArmy):
                mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78__actual.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 78, fill_out_tiles=True)
                # remove all 2's so there is just 4 army on general, which means
                map.At(10, 7).army = 1
                map.At(11, 7).army = 1
                enemyGeneral.army = generalArmy

                mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78.txtmap'
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '7,7->6,7')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                self.assertNoFriendliesKilled(map, general)

                self.assertInvalidGeneralPositionXY(bot, 19, 17)

                tilesAllowedIndexedByGenArmy = [
                    None,  # 1 army general does not result in a valid spawn on this map.
                    playerMap.At(9, 7),  # valid for 2 army and more
                    playerMap.At(9, 9),  # valid for 3 army and more
                    playerMap.At(10, 10),  # valid for 4 army and more
                    playerMap.At(11, 11),  # valid for 5 army and more
                ]

                badEmergence = self.get_emergence_xy(bot, 14, 13)

                for tile in tilesAllowedIndexedByGenArmy[:generalArmy]:
                    if tile is None:
                        continue

                    self.assertValidGeneralPosition(bot, tile)
                    if not tile.isGeneral:
                        self.assertEmergenceGreaterThan(bot, tile, badEmergence)

                for tile in tilesAllowedIndexedByGenArmy[generalArmy:]:
                    self.assertInvalidGeneralPosition(bot, tile)

    def test_should_limit_based_on_little_standing_army_in_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for generalArmy in [4, 3, 2, 1, 0]:
            with self.subTest(generalArmy=generalArmy):
                mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78__actual.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 78, fill_out_tiles=True)

                enemyGeneral.army = generalArmy

                mapFile = 'GameContinuationEntries/should_not_overestimate_emergence_and_underestimate_general_dist___QuBFbVDAe---1--78.txtmap'
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '7,7->6,7')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                self.assertNoFriendliesKilled(map, general)

                self.assertInvalidGeneralPositionXY(bot, 19, 17)

                tilesAllowedIndexedByGenArmy = [
                    playerMap.At(9, 9),  # valid for 1 army and more
                    playerMap.At(10, 10),  # valid for 2 army and more
                    playerMap.At(11, 11),  # valid for 3 army and more
                    playerMap.At(12, 12),  # valid for 4 army and more
                    playerMap.At(13, 13),  # valid for 5 army and more
                ]

                badEmergence = self.get_emergence_xy(bot, 14, 13)

                for tile in tilesAllowedIndexedByGenArmy[generalArmy:]:
                    self.assertInvalidGeneralPosition(bot, tile)

                for tile in tilesAllowedIndexedByGenArmy[:generalArmy]:
                    if tile is None:
                        continue

                    self.assertValidGeneralPosition(bot, tile)
                    if not tile.isGeneral:
                        self.assertEmergenceGreaterThan(bot, tile, badEmergence)

    def test_doesnt_over_limit_optimal_starts(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        projRoot = pathlib.Path(__file__).parent
        folderWithHistoricals = projRoot / f'../Tests/EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat'
        files = os.listdir(folderWithHistoricals)
        joined = '\n'.join(files)
        self.begin_capturing_logging()
        logbook.info(f'files:\n{joined}')
        for file in files:
            map, general = self.load_map_and_general(f'EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat/{file}', turn=51)
            enPlayer = (general.player + 1) & 1
            if len(map.players[enPlayer].tiles) > 0:
                continue
            tileCount = map.players[general.player].tileCount
            if tileCount != 24:
                continue

            with self.subTest(file=file.replace('.', '_')):
                bot = self.verify_not_overlimiting_known_starts(debugMode, enPlayer, file)
                if not bot:
                    self.stop_capturing_logging()
                    self.skipTest(f'error {traceback.format_exc()}')
                else:
                    if not bot.armyTracker.valid_general_positions_by_player[general.player][general]:
                        logbook.info(f'FAILED {file}')
                        self.stop_capturing_logging()
                        self.fail(f'should not have eliminated {general}')

    def test_doesnt_over_limit_optimal_starts__specific_map(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        file = '3TL2aLE6X.txtmap'
        # file = 'BeaCFkX3h.txtmap'
        # file = 'BxJGRqcph.txtmap'
        # file = 'BxrRuXrhh.txtmap'
        file = '3TL2aLE6X.txtmap'
        # file = 'YExTF0h34.txtmap'
        # file = '4Tg7CtauM.txtmap'
        # file = 'BeaCFkX3h.txtmap'
        # file = 'BxfoIQB3h.txtmap'
        # file = 'Fw-1fOqRO.txtmap'
        # file = 'BxJGRqcph.txtmap'
        # file = 'BxrRuXrhh.txtmap'
        # file = 'BzwzhsmEK.txtmap'
        # file = 'd7X-0yshI.txtmap'
        # file = 'egzNc_XMZ.txtmap'
        # file = 'He6CKDrhn.txtmap'
        # file = 'gm-pbPvml.txtmap'
        # file = 'HedEBsqph.txtmap'
        # file = '3MyM5SBG8.txtmap'
        # file = 'ethryn_hack_6_15__rx07Ek732.txtmap'
        # file = 'ethryn_hack_4_10__rx07Ek732.txtmap'
        # BxJGRqcph.txtmap
        # BzwzhsmEK.txtmap
        # egzNc_XMZ.txtmap
        # EIOm0pyej.txtmap
        # He6CKDrhn.txtmap
        # l2EWInn_Q.txtmap
        # RBgYv_Sef.txtmap
        # S-KEVulKr.txtmap
        # SGxaoc-Lp.txtmap
        # tcNStuInw.txtmap
        # TwVCPfKGk.txtmap
        # uG1xBBXcL.txtmap
        # uZ8hgO5YQ.txtmap
        file = '7x8to-3LP.txtmap'

        map, general = self.load_map_and_general(f'EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat/{file}', turn=51)
        enPlayer = (general.player + 1) & 1

        # self.render_map(map, infoString=f'{map.players[general.player].tileCount} tiles')

        self.begin_capturing_logging()
        bot = self.verify_not_overlimiting_known_starts(debugMode, enPlayer, file, replaceWithMountains=True)
        if not bot:
            self.stop_capturing_logging()
            self.skipTest(f'error {traceback.format_exc()}')
        else:
            if not bot.armyTracker.valid_general_positions_by_player[general.player][general]:
                logbook.info(f'FAILED {file}')
                self.stop_capturing_logging()
                self.fail(f'should not have eliminated {general}')

    def test_doesnt_over_limit_optimal_starts__mountain_replace_test(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        projRoot = pathlib.Path(__file__).parent
        folderWithHistoricals = projRoot / f'../Tests/EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat'
        files = os.listdir(folderWithHistoricals)
        joined = '\n'.join(files)
        self.begin_capturing_logging()
        logbook.info(f'files:\n{joined}')
        for file in files:
            map, general = self.load_map_and_general(f'EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat/{file}', turn=51)
            enPlayer = (general.player + 1) & 1
            if len(map.players[enPlayer].tiles) > 0:
                continue
            tileCount = map.players[general.player].tileCount
            # if tileCount != 24:
            #     continue

            with self.subTest(file=file.replace('.', '_')):
                bot = self.verify_not_overlimiting_known_starts(debugMode, enPlayer, file, replaceWithMountains=True)
                if not bot:
                    self.stop_capturing_logging()
                    self.skipTest(f'error')
                else:
                    if not bot.armyTracker.valid_general_positions_by_player[general.player][general]:
                        logbook.info(f'FAILED {file}')
                        self.stop_capturing_logging()
                        self.fail(f'should not have eliminated {general}')

    def verify_not_overlimiting_known_starts(self, debugMode, enPlayer, file, replaceWithMountains: bool = False):
        self.stop_capturing_logging()
        map, general = self.load_map_and_general(f'EarlyExpandUtilsTestMaps/SampleTurn25MapsToTryToBeat/{file}', turn=51)
        enemyGeneral = self.get_furthest_tile_from_general(map, general, manhattan=True)
        enemyGeneral.player = enPlayer
        enemyGeneral.isGeneral = True
        enemyGeneral.army = 10
        enemyGeneral.isMountain = False
        map.generals[enPlayer] = enemyGeneral

        if replaceWithMountains:
            keep = {general, enemyGeneral}
            for tile in map.players[general.player].tiles:
                keep.add(tile)

            def findFunc(tile, _, __) -> bool:
                return tile == enemyGeneral

            path = SearchUtils.breadth_first_find_queue(map, map.players[general.player].tiles, findFunc, noNeutralCities=True)
            for t in path.tileList:
                keep.add(t)

            for t in map.get_all_tiles():
                if t not in keep:
                    map.convert_tile_to_mountain(t)

        msg = f'TOTAL COUNT {len(map.players[general.player].tiles)} ({map.players[general.player].tileCount})'
        # playerTilesToMatchOrExceed = self.get_tiles_capped_on_50_count_and_reset_map(map, general, toTurn=1)
        self.enable_search_time_limits_and_disable_debug_asserts()
        try:
            map.players[enemyGeneral.player].dead = False
            map.players[enemyGeneral.player].leftGame = False
            map.player_index = enemyGeneral.player
            simHost = GameSimulatorHost(map, player_with_viewer=enemyGeneral.player, playerMapVision=None, allAfkExceptMapPlayer=True, botInitOnly=True)
            bot = self.get_debug_render_bot(simHost, enemyGeneral.player)
            self.begin_capturing_logging()
            start = time.perf_counter()
            bot.armyTracker.limit_player_spawn_by_good_start(bot._map.players[general.player], general)
            logbook.info(f'took {time.perf_counter() - start:.4}s to limit...')
            for t in map.players[general.player].tiles:
                bot.viewInfo.add_targeted_tile(t, TargetStyle.GREEN)
            bot.viewInfo.add_targeted_tile(general, TargetStyle.PURPLE)
            bot.viewInfo.add_info_line(msg)
            if debugMode:
                simHost.run_sim(debugMode, 0.25, 0)
            return bot
        except:
            self.begin_capturing_logging()
            logbook.info(traceback.format_exc())
            return None

    def test_should_not_misEliminate_gen_position_for_weird_start(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_misEliminate_gen_position_for_weird_start___ElZH_kmpU---0--15.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 15, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=15)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.reveal_player_general(enemyGeneral.player, general.player, hidden=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,2->9,3->7,3->7,7  None  9,2->10,2->10,1->12,1  None  9,2->9,1->7,1  None  None  9,2->11,2->11,3  None  9,2->9,0->7,0')
        # simHost.queue_player_moves_str(enemyGeneral.player, '9,2->9,3->7,3->7,7  None  9,2->10,2->10,1->12,1  None  9,2->9,1->7,1  None  None  9,2->9,0->7,0  None  9,2->11,2->11,3')
        simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  15,11->9,11->9,7  15,11->8,11->8,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertValidGeneralPosition(bot, enemyGeneral)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_mis_eliminate_on_custom_map_with_walled_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_mis-eliminate_on_custom_map_with_walled_cities___adYlTe7JG---1--415.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 415, fill_out_tiles=True)
        realTile = map.At(35, 14)
        realTile.army = 2

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=415)
        rawMap.At(30, 32).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '35,12->35,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertFalse(playerMap.At(39,36).isGeneral)

    def test_should_not_overlimit_on_army_that_enters_and_leaves_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overlimit_on_army_that_enters_and_leaves_fog___Gm0k2qU_c---1--92.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,7->6,7')
        simHost.queue_player_moves_str(general.player, '5,9->7,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 27
        bot.get_army_at_x_y(9, 7)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        self.assertValidGeneralPositionXY(bot, 10, 17)

# 11f, 65p
# 7f, 72p
# 9f, 70p
# 9f, 71p
# 8f, 73p
# 17f, 73p after making lots of fixes for adding more emergence events
# 15f, 79p after fixing the ever_owned_by_player order issue with drop_chained_bad_fog on tile-discovered-as-neutral
# 15f, 90p after adding limits for emergences from obvious locations based on pure, raw unfettered standing army.
# -------
# 10f, 87p, 1s  AFTER MOVED DIVE RELATED TESTS TO OTHER TEST FILE
# 22f, 868p after adding the million blah blah blah
# 8f, 880p (49s) after fixing stuff up and moving the gen position limiting to after the emergence pathing.

    def test_should_not_predict_en_gen_in_random_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_predict_en_gen_in_random_location___SuogENMBi---1--138.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 138, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=138)
        rawMap.reset_wrong_undiscovered_fog_guess(rawMap.At(0, 10))
        rawMap.reset_wrong_undiscovered_fog_guess(rawMap.At(8, 13))
        rawMap.reset_wrong_undiscovered_fog_guess(rawMap.At(10, 10))

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_general_undiscovered_prediction_values = True
        playerMap = simHost.get_player_map(general.player)

        simHost.queue_player_moves_str(enemyGeneral.player, '8,13->8,10')
        simHost.queue_player_moves_str(general.player, '10,8->10,9  1,8->1,9')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileNearOtherTile(map, map.At(10, 13), bot.targetPlayerExpectedGeneralLocation, 15)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)

        self.assertTileNearOtherTile(map, map.At(8, 14), bot.targetPlayerExpectedGeneralLocation, 8)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)

        self.assertEmergenceGreaterThanXY(bot, 8, 14, 5)

    def test_should_immediately_change_target_path_and_predicted_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_change_target_path_and_predicted_general_location___jAymL4BlP---1--129.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 128, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general('GameContinuationEntries/should_immediately_change_target_path_and_predicted_general_location___jAymL4BlP---1--128.txtmap', respect_undiscovered=True, turn=128)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,4->15,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # should find the point between the two emergences / the "center" of the emergence spanning tree graph and use that. Which should clearly be pretty much the exact general location here.
        self.assertTileNearOtherTile(map, map.At(2, 2), bot.targetPlayerExpectedGeneralLocation, 5)

        self.assertTileNearOtherTile(map, map.At(2, 2), bot.target_player_gather_path.tail.tile, 5)

    def test_because_of_opponent_tracker_registering_max_possible_emergence_pulling_ALL_army_off_of_general_should_limit_gen_spawn(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/because_of_opponent_tracker_registering_max_possible__actual___AXNDhHg4Q---1--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)

        simMapFile = 'GameContinuationEntries/because_of_opponent_tracker_registering_max_possible___AXNDhHg4Q---1--137.txtmap'
        rawMap, _ = self.load_map_and_general(simMapFile, respect_undiscovered=True, turn=137)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,16->9,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        armyInFog = playerMap.players[enemyGeneral.player].standingArmy - playerMap.players[enemyGeneral.player].visibleStandingArmy
        rawStandingArmyLimit = bot.armyTracker.get_emergence_max_depth_to_general_or_none(
            enemyGeneral.player,
            playerMap.At(9, 16),
            useOpponentKnownFogTileArmy=False)
        adjustedStandingArmyLimitDistance = bot.armyTracker.get_emergence_max_depth_to_general_or_none(enemyGeneral.player, playerMap.At(9, 16))
        self.assertEqual(5, armyInFog)
        self.assertEqual(4, bot.armyTracker._get_known_non_general_fog_tile_extra_army(enemyGeneral.player))
        self.assertEqual(3, adjustedStandingArmyLimitDistance)

        emergence = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][playerMap.At(8, 17)]
        self.assertGreater(emergence, 70, 'should have VERY high confidence here that the enemy general is right behind this because we had to reduce city army to 1')

        emergence = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][playerMap.At(8, 16)]
        self.assertGreater(emergence, 70, 'should have VERY high confidence here that the enemy general is right behind this because we had to reduce city army to 1')

        badEmergence = bot.armyTracker.emergenceLocationMap[enemyGeneral.player][playerMap.At(6, 10)]
        self.assertLess(badEmergence, 2, 'should have dropped all other emergences for the most part')

    def test_shouldnt_over_limit_general_by_static_land_revealed_in_f25(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_over_limit_general_by_static_land_revealed_in_f25___CLLAq1128---0--33_real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 33, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/shouldnt_over_limit_general_by_static_land_revealed_in_f25___CLLAq1128---0--33.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=33)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(general.player, '8,4->8,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 16
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertValidGeneralPositionXY(bot, 1, 4)
        self.assertInvalidGeneralPositionXY(bot, 1, 1)  # for sure he cant be here.

        self.assertInvalidGeneralPositionXY(bot, 1, 3)  # since he only did 1 trail starting with 9 army and hasn't capped any more tiles after that, he can literally only be 9 away.

        self.assertInvalidGeneralPositionXY(bot, 1, 5)  # ditto above.

    def test_shouldnt_over_limit_general_by_static_land_revealed_in_f25_part_2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_over_limit_general_by_static_land_revealed_in_f25_part_2___AL7K1a25i---1--37_real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 37, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/shouldnt_over_limit_general_by_static_land_revealed_in_f25_part_2___AL7K1a25i---1--37.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=37)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player, 1)
        simHost.queue_player_moves_str(general.player, '9,5->8,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.armyTracker.player_launch_timings[enemyGeneral.player] = 19
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertValidGeneralPositionXY(bot, 4, 14) # real general spawn in the game
        self.assertValidGeneralPositionXY(bot, 0, 9)
        self.assertInvalidGeneralPositionXY(bot, 3, 14) #

    def test_should_not_predict_general_1_closer_than_real_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_predict_general_1_closer_than_real_position___78zP1_zFe---1--326.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 326, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=326)
        rawMap.At(11, 15).army = 2

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,15->11,14')
        simHost.queue_player_moves_str(general.player, '5,9->5,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player].raw[playerMap.At(12, 17).tile_index] = True
        bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player].raw[playerMap.At(13, 17).tile_index] = True
        bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player].raw[playerMap.At(16, 16).tile_index] = True

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertValidGeneralPositionXY(bot, 13, 17, enemyGeneral.player)
        self.assertValidGeneralPositionXY(bot, 12, 17, enemyGeneral.player)
        self.assertInvalidGeneralPositionXY(bot, 16, 16, enemyGeneral.player)

    def test_should_not_move_our_own_general_around_the_board_randomly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_move_our_own_general_around_the_board_randomly___UVN7hAajg---3--208.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 208, fill_out_tiles=True)
        self.move_enemy_city(map, 4,13, 0,17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=208)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '5,11->5,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # Runtime would throw if bug weren't fixed

    # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - emergences that lie off a candidate's shortest route to our general should reduce its predicted-general weight.
    def test_should_infer_bottom_right_spawn_from_emergence_direction(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_infer_bottom_right_spawn_from_emergence_direction___QvmmDx_Q2---a--291.txtmap'
        trueMapFile = 'GameContinuationEntries/should_infer_bottom_right_spawn_from_emergence_direction___QvmmDx_Q2---a--291.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 291, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=291)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The 115-stack sits at 15,7 next to the 15,5 candidate; after 15,5 is sighted empty the
        # only options are sweeping UP through the 9,3->13,3 hallway to the top row, or sweeping
        # right/down through the bottom-right candidates. Track the stack's tile each turn so the
        # sweep order can be asserted (bottom-right must come first).
        #
        # Note run_sim must only be called ONCE: after its turn loop it makes a trailing extra
        # make_move call that leaves a stale move queued in sim.moves, which crashes the next
        # run_sim's first set_next_move. Everything we assert is therefore captured here in the
        # between-turns callback (which fires after the bots moves are queued each turn).
        diveTiles: typing.List[Tile] = []
        predictedTurn291: typing.List[Tile] = []
        trueSpawnValidTurn291: typing.List[bool] = []
        diveWentDown: typing.List[bool] = [False]

        def trackDiveAndCapturePrediction():
            ourTiles = [t for t in map.get_all_tiles() if t.player == general.player]
            stack = max(ourTiles, key=lambda t: t.army, default=None)
            if stack is not None and stack.army > 50:
                if len(diveTiles) > 0:
                    prev = diveTiles[-1]
                    dist = abs(stack.x - prev.x) + abs(stack.y - prev.y)
                    if dist <= 1:
                        if stack.y > prev.y:
                            diveWentDown[0] = True
                        # after the stack moves DOWN toward 21,13 it may only keep going
                        # right/down - an upward step means a plan flip-flopped (the QK
                        # kingKillPath fallback once dragged it 15,7->15,8 down, then the
                        # committed stealth route walked it back up 15,8->15,7->15,6).
                        self.assertFalse(
                            diveWentDown[0] and stack.y < prev.y,
                            f'the {stack.army}-stack moved UP to {stack} after already diving down '
                            f'(prev {prev}); path: {[str(t) for t in diveTiles]} -> {stack}')
                diveTiles.append(stack)
            if len(predictedTurn291) == 0:
                # re-evaluate the same prediction the bot just used for this turns move.
                predictedTurn291.append(BotTargeting.get_predicted_target_player_general_location(bot))
                trueSpawnValidTurn291.append(
                    bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][playerMap.At(21, 13)])

        simHost.run_between_turns(trackDiveAndCapturePrediction)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertEqual(winner, general.player,
            'the bot must legitimately kill the fabricated general at the end of the sweep')

        # The true enemy spawn was 21,13: every observed emergence lies near the bottom-right
        # cluster's shortest route to our general, while top-row candidates would have had to
        # emerge through the 9,3->13,3 hallway (or 12,6) and never did.
        self.assertTrue(
            len(trueSpawnValidTurn291) == 1 and trueSpawnValidTurn291[0],
            'the true spawn 21,13 should still be a valid candidate at turn 291')

        predicted = predictedTurn291[0]
        bottomRightCluster = {
            (19, 12),
            (21, 8), (21, 9), (21, 10), (21, 11), (21, 12), (21, 13),
        }
        self.assertIn(
            (predicted.x, predicted.y),
            bottomRightCluster,
            f'predicted {predicted} should be in the bottom-right cluster, not top row or mid-map')
        self.assertNotEqual((14, 9), (predicted.x, predicted.y))
        self.assertNotEqual((20, 0), (predicted.x, predicted.y))

        tile155 = playerMap.At(15, 5)
        self.assertTrue(
            tile155.discovered and not tile155.isGeneral,
            'the dive should have sighted 15,5 empty during the sweep')
        firstBottomRight = next(
            (i for i, t in enumerate(diveTiles) if t.x >= 19 and t.y >= 8),
            None)
        firstTopRow = next(
            (i for i, t in enumerate(diveTiles) if t.y <= 4),
            None)
        self.assertIsNotNone(
            firstBottomRight,
            f'the 115-stack never swept the bottom-right candidate region; path: {[str(t) for t in diveTiles]}')
        self.assertLess(
            firstBottomRight,
            firstTopRow if firstTopRow is not None else len(diveTiles) + 1,
            f'the 115-stack reached the top row before the bottom-right cluster; path: {[str(t) for t in diveTiles]}')

    # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_not_over_limit_enemy_general_on_capture_reveal
    # Regression: in ffa replay p9lH7ucI- our t243 capture of green (player 2) revealed a huge swath of
    # red (player 0) land. The tracker then concluded red's general MUST be 15,3 (the only surviving fog
    # 'a' guess adjacent to the revealed block) even though the real general was at 15,0.
    def test_should_not_over_limit_enemy_general_on_capture_reveal(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_general_on_capture_reveal___p9lH7ucI----1--243__real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        rawFile = 'GameContinuationEntries/should_not_over_limit_general_on_capture_reveal___p9lH7ucI----1--243.txtmap'
        rawMap, _ = self.load_map_and_general(rawFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '10,8->11,8  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)

        validPositions = bot.armyTracker.valid_general_positions_by_player[0]
        validTiles = [str(t) for t in map.get_all_tiles() if validPositions[t]]
        logbook.info(f'valid general positions for p0 after capture: {len(validTiles)} -> {validTiles}')

        # We must not be certain where red's general is: no force-pin of a
        # 'known' general on our map and more than one surviving candidate.
        self.assertIsNone(
            playerMap.generals[0],
            'red general should not be known/pinned after the capture reveal')
        self.assertGreater(
            len(validTiles),
            1,
            f'red should have multiple valid general candidates, not a single pinned tile: {validTiles}')

        # 15,3 was the phantom pin (it is also guessed as a mountain, so it
        # cannot host a general at all in our view).
        self.assertInvalidGeneralPositionXY(bot, 15, 3, 0)

        # red's real general was at 15,0 - it must remain a candidate, along
        # with the rest of the fog block connected to its revealed land.
        self.assertValidGeneralPositionXY(bot, 15, 0, 0)
        self.assertValidGeneralPositionXY(bot, 15, 1, 0)
        self.assertValidGeneralPositionXY(bot, 15, 2, 0)
        self.assertValidGeneralPositionXY(bot, 16, 0, 0)
        self.assertValidGeneralPositionXY(bot, 16, 2, 0)
        self.assertValidGeneralPositionXY(bot, 16, 3, 0)
        self.assertValidGeneralPositionXY(bot, 17, 0, 0)

        # but the candidate set must stay meaningfully bounded: positions deep
        # in unrelated fog (all of which were valid before the fix) are now
        # eliminated because the general cannot be farther than red's unseen
        # tile count from its revealed land.
        self.assertInvalidGeneralPositionXY(bot, 2, 12, 0)
        self.assertInvalidGeneralPositionXY(bot, 0, 13, 0)
        self.assertInvalidGeneralPositionXY(bot, 0, 15, 0)
        self.assertInvalidGeneralPositionXY(bot, 2, 16, 0)
        self.assertInvalidGeneralPositionXY(bot, 2, 19, 0)
        self.assertInvalidGeneralPositionXY(bot, 3, 22, 0)
        self.assertLess(
            len(validTiles),
            60,
            f'red general candidates should be tightly bounded after the reveal, got {len(validTiles)}: {validTiles}')

    def test_should_sweep_nearby_candidates_while_hunting_predicted_general(self):
        """
        Live FFA turn 435 (replay LlIE91n-v, bot p0 Human.exe): the a252 spear at
        (2,4) is hunting p7's PREDICTED general @1,8 while the real general sits at
        (0,3) - an unchecked fog candidate two moves from the spear. The
        prediction-first hunt walked the spear right past that edge pocket live
        (and then back up to @1,16) without spending the one extra move it would
        take to flip (1,3)/(0,3). With only ~14 valid candidates and no death
        clock running, the hunt must sweep nearby unchecked candidates first -
        the spear should step 2,4->2,3->1,3 and capture the real general at (0,3).
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_sweep_nearby_candidates_while_hunting_predicted_general___LlIE91n-v---0--435.txtmap'
        # Replay ground truth aligned to bot-view coordinates (28x33 main-diagonal
        # transpose view); verified against all bot-visible cells in the fog snapshot.
        trueMapFile = 'GameContinuationEntries/should_sweep_nearby_candidates_while_hunting_predicted_general___LlIE91n-v---0--435.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 435, fill_out_tiles=True)
        # entzug is player 7 (h); her real general hG202 sits at fog tile (0,3).
        hGeneral = map.generals[7]
        self.assertIsNotNone(hGeneral)
        self.assertTrue(hGeneral.isGeneral)
        self.assertEqual(7, enemyGeneral.player)
        self.assertEqual((0, 3), (hGeneral.x, hGeneral.y))

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=435)
        # serialized island_ids orphan fog tiles and crash island rebuild; the standard
        # fresh island build from map init reproduces them fine (see sibling tests).
        rawMap.resume_data.pop('island_ids', None)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 435
        # simHost.queue_player_moves_str(general.player, '2,4->2,3->2,4->2,5->2,6->2,7->1,7->1,8->1,7->2,7->2,6->2,5->2,4->3,4->4,4->5,4->6,4->7,4->8,4->9,4->9,5->9,6->9,7->8,7->8,8->7,8')  # replay line for Human.exe
        simHost.queue_player_moves_str(6, '26,21->27,21->28,21  30,27->29,27->29,26->29,25->29,24->29,23->29,22->29,21->28,21->28,20->28,19->28,18  none  28,18->28,17->27,17->27,16->26,16->26,15->26,14->27,14->28,14->28,15->28,14->28,13')  # replay moves: al.Ghazali
        simHost.queue_player_moves_str(7, '4,5->4,6->3,6z  none  none  3,6->2,6  none  none  none  4,6->3,6->2,6  none  none  none  0,8->0,7->0,6->0,5->0,4->0,3  none  5,1->5,2->5,3->5,4  6,0->6,1->6,2->5,2')  # replay moves: entzug
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        placedMoves: list[typing.Tuple[int, int, int, int]] = []
        botHost = simHost.bot_hosts[general.player]
        originalPlaceMoveFunc = botHost.place_move_func

        def recordPlacedMove(source, dest, move_half=False):
            placedMoves.append((source.x, source.y, dest.x, dest.y))
            originalPlaceMoveFunc(source, dest, move_half)

        botHost.place_move_func = recordPlacedMove

        # proof: the spear checks the left-edge pocket before chasing @1,8 -
        # 2,4->1,4->1,3 reveals hG at (0,3) and the capture lands ~t437, while
        # live play ran 2,4->2,5->2,6->...->1,8 and found nothing for 7+ turns.
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)

        self.assertGreater(len(placedMoves), 2, 'bot must keep producing hunt moves')
        first = placedMoves[0]
        # the first move of the resumed turn must push INTO the left-edge pocket,
        # not retreat toward (2,5)+ the way the prediction-only hunt did live
        self.assertIn(
            (first[2], first[3]), {(2, 3), (1, 4), (1, 3)},
            f'first hunt move {first} must probe the adjacent unchecked edge candidates, not chase distant @1,8')
        # the real general must be found and taken - the whole point of the sweep
        self.assertOwned(general.player, hGeneral)
        self.assertNoFriendliesKilled(map, general)

    # Regression: live t189 (replay Xudkn_p1k) our 15,7->16,7 capture created the
    # newly-visible neighbor (17,6); the (17,7) fog emergence then doubled 61->122
    # via ATTK DELTA SCAN(FOG) and the tracker over-limited, pinning wrong general
    # (17,5) and eliminating the true enemy general at (22,3).
    def test_should_not_over_limit_enemy_general_from_doubled_fog_emergence(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_doubled_fog_emergence___Xudkn_p1k---0--188.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_doubled_fog_emergence___Xudkn_p1k---0--188.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 188, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=188)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 188
        # Repro trigger, not a proof: queueing our real t189 move performs the
        # 15,7->16,7 capture whose reveal of (17,6) drives the doubled emergence.
        simHost.queue_player_moves_str(general.player, '15,7->16,7  16,14->17,14')
        simHost.queue_player_moves_str(enemyGeneral.player, '18,7->16,7')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        validPositions = bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player]
        validTiles = [str(t) for t in map.get_all_tiles() if validPositions[t]]
        logbook.info(f'valid general positions for enemy p{enemyGeneral.player} after t189 event: {len(validTiles)} -> {validTiles}')

        # The tracker must not pin a wrong general nor eliminate the true one.
        self.assertIsNone(
            playerMap.generals[enemyGeneral.player],
            'enemy general should not be known/pinned after the doubled fog emergence')
        self.assertValidGeneralPositionXY(bot, enemyGeneral.x, enemyGeneral.y, enemyGeneral.player)
        self.assertGreater(
            len(validTiles),
            1,
            f'enemy should have multiple valid general candidates, not a single pinned tile: {validTiles}')

    # Regression: live t898 (replay Kvi7-qqBQ) our 18,7->18,6 step revealed the
    # 1-army emergence at (18,5); _get_known_non_general_fog_tile_extra_army
    # slashed armyInFog 187->2 and WHOO LIMITING GENERAL BY 1 pinned wrong
    # general (18,4), eliminating the true enemy general at (17,3).
    def test_should_not_over_limit_enemy_general_from_inflated_fog_tile_queue_on_small_emergence(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_inflated_fog_tile_queue_on_small_emergence___Kvi7-qqBQ---1--897.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_inflated_fog_tile_queue_on_small_emergence___Kvi7-qqBQ---1--897.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 897, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=897)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 897
        simHost.queue_player_moves_str(enemyGeneral.player, '13,10->14,10  17,1->17,2')  # replay moves: zzd_bot EK
        # Repro trigger, not a proof: our real t898 move 18,7->18,6 reveals (18,5),
        # the emergence tile whose inflated fog-queue accounting caused the pin.
        simHost.queue_player_moves_str(general.player, '18,7->18,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        validPositions = bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player]
        validTiles = [str(t) for t in map.get_all_tiles() if validPositions[t]]
        logbook.info(f'valid general positions for enemy p{enemyGeneral.player} after t898 event: {len(validTiles)} -> {validTiles}')

        # The tracker must not pin a wrong general nor eliminate the true one.
        self.assertIsNone(
            playerMap.generals[enemyGeneral.player],
            'enemy general should not be known/pinned after the small-emergence over-limit')
        self.assertValidGeneralPositionXY(bot, enemyGeneral.x, enemyGeneral.y, enemyGeneral.player)
        self.assertGreater(
            len(validTiles),
            1,
            f'enemy should have multiple valid general candidates, not a single pinned tile: {validTiles}')

    # Regression: live t378 (replay 3_MetJfqc) the enemy's 7,17->8,17 emergence
    # hit BOTH armyInFog 51->0 (WHOO LIMITING BY 1 at 8,17) and
    # BC emgnce 99 VS 90 (UNDEREST BY 9, CONF WITHIN 2), pinning wrong general
    # (7,18) and eliminating the true enemy general at (4,20).
    def test_should_not_over_limit_enemy_general_when_emergence_exceeds_expected_fog_estimate(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_when_emergence_exceeds_expected_fog_estimate___3_MetJfqc---1--377.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_when_emergence_exceeds_expected_fog_estimate___3_MetJfqc---1--377.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 377, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=377)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 377
        simHost.queue_player_moves_str(enemyGeneral.player, '7,17->8,17->8,16')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '4,9->5,9  6,3->7,3')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        validPositions = bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player]
        validTiles = [str(t) for t in map.get_all_tiles() if validPositions[t]]
        logbook.info(f'valid general positions for enemy p{enemyGeneral.player} after t378 event: {len(validTiles)} -> {validTiles}')

        # The tracker must not pin a wrong general nor eliminate the true one.
        self.assertIsNone(
            playerMap.generals[enemyGeneral.player],
            'enemy general should not be known/pinned after the emergence estimate over-limit')
        self.assertValidGeneralPositionXY(bot, enemyGeneral.x, enemyGeneral.y, enemyGeneral.player)
        self.assertGreater(
            len(validTiles),
            1,
            f'enemy should have multiple valid general candidates, not a single pinned tile: {validTiles}')

    # Regression: live t383 (replay QKotbvgI4) our 13,14->13,15 capture revealed
    # (14,16) where the enemy's 14,15->14,16 move landed; the tracker's expected
    # fog pool lagged the true pool (av=13 vs tr=200) and BC emgnce 92 VS
    # 44+cityWaste3 (UNDEREST BY 48, CONF WITHIN 2) eliminated the true enemy
    # general at (18,15).
    def test_should_not_over_limit_enemy_general_when_expected_fog_pool_lags_true_pool(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_when_expected_fog_pool_lags_true_pool___QKotbvgI4---1--382.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_when_expected_fog_pool_lags_true_pool___QKotbvgI4---1--382.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 382, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=382)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 382
        simHost.queue_player_moves_str(enemyGeneral.player, '14,15->14,16->14,15')  # replay moves: zzd_bot EK
        # Repro trigger, not a proof: our real t383 move 13,14->13,15 captures the
        # tile whose reveal exposes (14,16), the enemy emergence that fired BC emgnce.
        simHost.queue_player_moves_str(general.player, '13,14->13,15  13,11->12,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # The tracker must not pin a wrong general nor eliminate the true one.
        self.assertIsNone(
            playerMap.generals[enemyGeneral.player],
            'enemy general should not be known/pinned after the fog-pool-lag over-limit')
        self.assertValidGeneralPositionXY(bot, enemyGeneral.x, enemyGeneral.y, enemyGeneral.player)

    # Regression: live t137 (replay PjtWcXUZg) after a 57-stack walked back into
    # fog at t134 the tracker had av=60, tr=61, ct=4 and fired
    # BC emgnce 62 VS 64+cityWaste0 (CONF WITHIN 8) at (10,14) with zero
    # UNDEREST, still eliminating the true enemy general at (6,19).
    def test_should_not_over_limit_enemy_general_from_expected_est_after_fog_reemergence(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_expected_est_after_fog_reemergence___PjtWcXUZg---1--136.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_over_limit_enemy_general_from_expected_est_after_fog_reemergence___PjtWcXUZg---1--136.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 136, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 136
        simHost.queue_player_moves_str(enemyGeneral.player, '10,14->10,12')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '21,8->22,8  7,15->7,16')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # The tracker must not pin a wrong general nor eliminate the true one.
        self.assertIsNone(
            playerMap.generals[enemyGeneral.player],
            'enemy general should not be known/pinned after the fog re-emergence over-limit')
        self.assertValidGeneralPositionXY(bot, enemyGeneral.x, enemyGeneral.y, enemyGeneral.player)
