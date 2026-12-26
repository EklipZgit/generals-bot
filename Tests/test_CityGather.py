import logbook
import time
import typing
from unittest.mock import patch

import Gather
from Gather.GatherCapturePlan import GatherCapturePlan
from BotModules.BotCityOps import BotCityOps
from BotModules.BotStateQueries import BotStateQueries
from BehaviorAlgorithms import FlowExpansion
from Path import Path
from Models.Move import Move
from Sim.GameSimulator import GameSimulatorHost
from Strategy.OpponentTracker import OpponentTracker
from TestBase import TestBase
from bot_ek0x45 import EklipZBot


class CityGatherTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        # bot.info_render_centrality_distances = True
        bot.info_render_city_priority_debug_info = True
        bot.info_render_neutral_city_scores = True
        # bot.info_render_general_undiscovered_prediction_values = True
        bot.info_render_gather_values = True
        FlowExpansion.SHOULD_LOG_DEBUG_BY_DEFAULT = False
        FlowExpansion.OUTPUT_KNAPSACK_TEST_REPRO_LOGS = False

        return bot

    def test_should_build_opponent_seen_neutral_city_pathing_negatives_when_enemy_does_not_own_visible_source(self):
        mapFile = 'GameContinuationEntries/should_find_neutral_city_path___sPHQbQG0c---1--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)
        bot = type('CityPathingNegativeTestBot', (), {})()
        bot._map = map
        bot.targetPlayer = enemyGeneral.player
        bot.opponent_tracker = OpponentTracker(map)
        neutralCity = map.GetTile(6, 15)
        nearbySeenTile = map.GetTile(6, 12)
        farSeenTile = map.GetTile(0, 0)
        bot.opponent_tracker.seen_tiles_by_player[enemyGeneral.player][nearbySeenTile] = True
        bot.opponent_tracker.seen_tiles_by_player[enemyGeneral.player][farSeenTile] = True

        negatives = BotCityOps._get_opponent_seen_neutral_city_pathing_negatives(bot, neutralCity)

        self.assertIn(nearbySeenTile, negatives)
        self.assertNotIn(farSeenTile, negatives)
        self.assertNotIn(neutralCity, negatives)
        for cityApproachTile in neutralCity.movable:
            self.assertNotIn(cityApproachTile, negatives)

    def test_should_not_build_opponent_seen_neutral_city_pathing_negatives_when_enemy_owns_real_visible_source(self):
        mapFile = 'GameContinuationEntries/should_find_neutral_city_path___sPHQbQG0c---1--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)
        bot = type('CityPathingNegativeTestBot', (), {})()
        bot._map = map
        bot.targetPlayer = enemyGeneral.player
        bot.opponent_tracker = OpponentTracker(map)
        neutralCity = map.GetTile(6, 15)
        visibleSource = neutralCity.visibleTo[0]
        visibleSource.player = enemyGeneral.player
        visibleSource.isTempFogPrediction = False
        nearbySeenTile = map.GetTile(6, 12)
        bot.opponent_tracker.seen_tiles_by_player[enemyGeneral.player][nearbySeenTile] = True

        negatives = BotCityOps._get_opponent_seen_neutral_city_pathing_negatives(bot, neutralCity)

        self.assertEqual(set(), negatives)

    def test_should_capture_nearby_neutral_city_quickly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        # it can cap in 14 turns with 2 extra army, so try  reducing the army in the final tile by 1
        # repeatedly twice to see if it will cap with perfect army.

        for armyReduction in [2, 1, 0]:
            with self.subTest(armyReduction=armyReduction):
                mapFile = 'GameContinuationEntries/should_capture_neutral_city___EklipZ_ai-BxOfVysTh---a--201.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 201, fill_out_tiles=True)
                tile = map.GetTile(18, 5)
                tile.army -= armyReduction

                self.enable_search_time_limits_and_disable_debug_asserts()

                # Grant the general the same fog vision they had at the turn the map was exported
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=201)

                self.begin_capturing_logging()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

                # alert enemy of the player general
                simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                # beyond 14 turns its clearly screwing up
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=14)
                self.assertIsNone(winner)
                city = self.get_player_tile(12, 6, simHost.sim, map.player_index)
                self.assertEqual(general.player, city.player)
                self.assertNoRepetition(simHost)

    def test_should_capture_neutral_city_quickly__messed_up_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_capture_neutral_city_quickly__messed_up_gather___a-TEST__f338583c-59cb-494c-9808-04b5b8a264d9---0--207.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 207, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=207)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        # beyond 14 turns its clearly screwing up
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=1.5, turns=8)
        self.assertIsNone(winner)
        city = self.get_player_tile(12, 6, simHost.sim, map.player_index)
        self.assertEqual(general.player, city.player)
        self.assertNoRepetition(simHost)

    def test_should_capture_neutral_city_quickly__messed_up_gather__gen_1_further(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_neutral_city_quickly__messed_up_gather__longer_gen___a-TEST__f338583c-59cb-494c-9808-04b5b8a264d9---0--207.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 207, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=207)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        # beyond 14 turns its clearly screwing up
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=8)
        self.assertIsNone(winner)
        city = self.get_player_tile(12, 6, simHost.sim, map.player_index)
        self.assertEqual(general.player, city.player)
        self.assertNoRepetition(simHost)

    def test_should_gather_at_enemy_city__should_use_large_tiles(self):
        # TODO this test should pass, we need to take into account that we're waaaay ahead on army and that we can contest near-enemy-gen cities.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_at_enemy_city_in_sane_way___SAsqVqIT3---1--537.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 537, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=537)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,14')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=40)
        self.assertEqual(map.player_index, winner)
        self.assertNoRepetition(simHost)
        city1 = self.get_player_tile(16, 14, simHost.sim, general.player)
        city2 = self.get_player_tile(16, 15, simHost.sim, general.player)

        self.assertEqual(general.player, city1.player)
        self.assertEqual(general.player, city2.player)
        largest = self.get_player_largest_tile(simHost.sim, general.player)
        self.assertGreater(largest.army, 150, "should have gathered big boy army to hold the cities")

    def test_should_not_capture_enemy_cities_through_neutral_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_capture_enemy_cities_through_neutral_cities___1sjqfLDV7---0--426.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 426, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToRevealTo=general.player, playerToReveal=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=16)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost, minForRepetition=2)
        targCity = self.get_player_tile(8, 6, simHost.sim, general.player)
        neutCity = self.get_player_tile(9, 6, simHost.sim, general.player)

        self.assertEqual(general.player, targCity.player)
        self.assertEqual(-1, neutCity.player, 'should not have attacked target city through neutral city wtf')

    def test_should_not_take_city_literally_2_inches_from_enemy_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_take_city_literally_2_inches_from_enemy_army___XZvpx_iVk---1--196.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 196, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=196)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=4)
        self.assertIsNone(winner)
        city = self.get_player_tile(6, 7, simHost.sim, general.player)
        self.assertTrue(city.isNeutral)

    def test_should_capture_neut_city_quickly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_neut_city_quickly___PHkfTkNU7---0--249.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 249, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=249)

        map.GetTile(19, 6).player = -1
        map.GetTile(19, 6).isCity = False
        map.GetTile(19, 6).isMountain = True
        map.GetTile(19, 6).army = 0

        rawMap.GetTile(19, 6).player = -1
        rawMap.GetTile(19, 6).isCity = False
        rawMap.GetTile(19, 6).isMountain = True
        rawMap.GetTile(19, 6).army = 0

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=11)
        self.assertIsNone(winner)
        city = self.get_player_tile(17, 10, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)
        self.assertLess(city.turn_captured, 259)

    def test_should_not_move_tiny_tiles_at_enemy_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_move_tiny_tiles_at_enemy_city___A95VaqHXU---0--410.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 410, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=410)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=9)
        self.assertIsNone(winner)

        city = self.get_player_tile(14, 19, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)

    def test_should_retake_city_rapidly_and_not_throw_small_armies_at_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_retake_city_rapidly_and_not_throw_small_armies_at_it___t0hg-eIwL---1--329.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 329, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=329)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=35)
        self.assertIsNone(winner)

        city = self.get_player_tile(10, 11, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)

    def test_should_not_fucking_sit_and_watch_itself_die_while_opponent_sits_on_distant_but_defensable_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fucking_sit_and_watch_itself_die_while_opponent_sits_on_distant_but_defensable_city___gxNegaHi4---0--502.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 502, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=502)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        city = self.get_player_tile(19, 13, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)

    def test_should_capture_city_instead_of_wobbling_around_it_with_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_city_instead_of_wobbling_around_it_with_army___xrYw4Oioy---0--372.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 372, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=372)

        self.enable_search_time_limits_and_disable_debug_asserts()

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=10)
        self.assertIsNone(winner)

        city = self.get_player_tile(12, 6, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)

    def test_should_not_gather_loop(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_loop___uHdn3ev7Q---0--532.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 532, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=532)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost, 3)

    def test_should_capture_city_without_leaving_it_at_0(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_capture_city_without_leaving_it_at_0___VMdrjWFo2---0--172.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 172, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=172)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=4)
        self.assertIsNone(winner)

        misAttackedCity = self.get_player_tile(3, 12, simHost.sim, general.player)
        self.assertEqual(general.player, misAttackedCity.player)

    def test_should_capture_city_without_leaving_it_at_0__longer(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_city_without_leaving_it_at_0__longer___VMdrjWFo2---0--167.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 157, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=157)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=9)
        self.assertIsNone(winner)

        misAttackedCity = self.get_player_tile(3, 12, simHost.sim, general.player)
        self.assertEqual(general.player, misAttackedCity.player)

    def test_should_contest_cities_over_looping_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_contest_cities_over_looping_neutral___EklipZ_ai-Bl_nov1Wp---0--523.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 523, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=523)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        self.set_general_emergence_around(3, 15, simHost, general.player, enemyGeneral.player, 42)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=20)
        self.assertIsNone(winner)

        problemCity = self.get_player_tile(8, 4, simHost.sim, general.player)
        shouldCap1 = self.get_player_tile(14, 6, simHost.sim, general.player)
        shouldCap2 = self.get_player_tile(13, 9, simHost.sim, general.player)

        self.assertEqual(-1, problemCity.player)
        self.assertEqual(general.player, shouldCap1.player)
        self.assertEqual(general.player, shouldCap2.player)

    def test_should_defend_general_when_taking_pretty_safe_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_general_when_taking_pretty_safe_city___relAW4M-T---1--309.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 309, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=309)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = Path()
        playerMap = simHost.get_player_map(general.player)
        bot.curPath.add_next(playerMap.GetTile(14, 3))
        bot.curPath.add_next(playerMap.GetTile(15, 3))

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=2)
        self.assertIsNone(winner)

        self.assertIn(bot.locked_launch_point, [playerMap.GetTile(general.x, general.y), playerMap.GetTile(9, 1)])

    def test_should_not_take_city_when_infinitely_ahead_and_also_opp_all_in_and_also_80_army_barreling_towards_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_when_infinitely_ahead_and_also_opp_all_in_and_also_80_army_barreling_towards_gen___9r7SwJVlM---unk--309.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 309, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=309)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_take_city_when_infinitely_ahead_and_also_opp_all_in_and_also_80_army_barreling_towards_gen")

    def test_should_not_take_neutral_cities_when_ally_is_in_short_spawns_and_under_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_neutral_cities_when_ally_is_in_short_spawns_and_under_attack___HdGXbeKzC---2--150.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_take_neutral_cities_when_ally_is_in_short_spawns_and_under_attack")

    def test_should_not_take_city_with_incoming_threat_and_not_enough_defense(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_with_incoming_threat_and_not_enough_defense___V8kD0SKcI---1--178.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 178, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=178)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertNoFriendliesKilled(map, general, allyGen)

        self.skipTest("TODO add asserts for should_not_take_city_with_incoming_threat_and_not_enough_defense")

    def test_should_take_city_rapidly_when_behind_on_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_rapidly_when_behind_on_cities___3fZGacFN2---1--350.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 350, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=350)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=6)
        self.assertIsNone(winner)

        neutCity = self.get_player_tile(21, 14, simHost.sim, general.player)
        self.assertEqual(general.player, neutCity.player, "should capture the city in just 5 moves, the threat is not real.")

    def test_should_build_consistent_plan_when_other_en_cities_near_target_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_build_consistent_plan_when_other_en_cities_near_target_city___WaeMrE9dh---7--190.txtmap'

        for turn in [199, 190]:
            with self.subTest(turn=turn):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, turn, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=20)
                self.assertIsNone(winner)
                neutCity = self.get_player_tile(25, 6, simHost.sim, general.player)
                neutCity2 = self.get_player_tile(25, 7, simHost.sim, general.player)
                self.assertEqual(general.player, neutCity.player, "should capture the city with a reasonable plan.")
                self.assertEqual(general.player, neutCity2.player, "should capture the city with a reasonable plan.")

    def test_should_capture_neutrals_as_part_of_neutral_city_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_capture_neutrals_as_part_of_neutral_city_capture___089dxyou6---0--128.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 128, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=128)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=8)
        self.assertIsNone(winner)

        city = self.get_player_tile(7, 14, simHost.sim, general.player)
        self.assertEqual(general.player, city.player)
        self.assertPlayerTileCountGreater(simHost, general.player, 52)

    def test_should_find_neutral_city_plan_in_2v2(self):
        for includeThreat in [True, False]:
            with self.subTest(includeThreat=includeThreat):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_find_neutral_city_plan_in_2v2___vNT0pIjQh---1--152.txtmap'
                map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 152, fill_out_tiles=True)
                if not includeThreat:
                    map.GetTile(7, 9).army = 3

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=152)
                if not includeThreat:
                    rawMap.GetTile(7, 9).army = 3

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, teammateNotAfk=False)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=16)
                self.assertNoFriendliesKilled(map, general, allyGen)

                city = self.get_player_tile(0, 17, simHost.sim, general.player)
                self.assertEqual(general.player, city.player)

    def test_should_take_city_immediately_when_army_already_available(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_immediately_when_army_already_available___MlbMS86zL---0--221.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 221, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=221)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_take_city_immediately_when_army_already_available")

    def test_should_lock_contest_city_hold(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_lock_contest_city_hold___fPr-_oVde---0--365.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 365, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=365)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_lock_contest_city_hold")

    def test_should_perform_longer_gather_to_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_perform_longer_gather_to_cities___brrUpq8hx---4--677.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 677, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=677)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=40)
        self.assertIsNone(winner)

        cities = [
            playerMap.GetTile(16, 22),
            playerMap.GetTile(17, 22),
            playerMap.GetTile(18, 22),
            playerMap.GetTile(16, 23),
        ]

        sumArmy = 0
        for city in cities:
            self.assertEqual(general.player, city.player)
            sumArmy += city.army

        self.assertGreater(sumArmy, 300)

    def test_should_capture_low_cost_neut_cities_always_when_in_territory(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_capture_low_cost_neut_cities_always_when_in_territory___nkMvOkJbO---1--164.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 164, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=164)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        city = playerMap.GetTile(17, 20)
        self.assertEqual(general.player, city.player)

    def test_should_fully_capture_neutral_city_when_half_gather_capped(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fully_capture_neutral_city_when_half_gather_capped___wFQ2UmoQ6---0--165.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 165, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=165)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(general.player, '5,14->5,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)

        city = playerMap.GetTile(5, 13)
        self.assertEqual(general.player, city.player)

    def test_should_prefer_cities_with_lower_army_nearby(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_cities_with_lower_army_nearby___wFQ2UmoQ6---0--166.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 166, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=166)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)

        city = playerMap.GetTile(5, 13)
        self.assertEqual(general.player, city.player)

    def test_should_prioritize_city_next_to_ally_in_2v2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prioritize_city_next_to_ally_in_2v2___V0Wzs1v8F---3--167.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 167, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=167)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, teammateNotAfk=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general, allyGen)

        city = playerMap.GetTile(2, 14)
        self.assertEqual(general.player, city.player)

    def test_should_complete_city_capture_on_two_part_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_city_capture_on_two_part_capture___tE-bn_163---1--169.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 169, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=169)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        city = playerMap.GetTile(15, 1)
        self.assertEqual(general.player, city.player)

    def test_should_not_take_city_when_already_clearly_winning_and_dangerous_path_leading_to_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_when_already_clearly_winning_and_dangerous_path_leading_to_general___xzuEAS2wv---0--257.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 257, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=257)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertIsNone(winner)

        city = playerMap.GetTile(9, 2)
        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(9, 3)], distance=5, player=general.player), 50)
        self.assertEqual(-1, city.player)

    def test_should_not_explode(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_explode___Kj2jWIDxL---1--301.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 301, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=301)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        city = playerMap.GetTile(6, 15)
        self.assertEqual(general.player, city.player)

    def test_should_immediately_take_neut_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_take_neut_city___dq3qt0vH7---0--364.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 364, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=364)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        cities = playerMap.players[general.player].cityCount
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertEqual(cities + 1, playerMap.players[general.player].cityCount)


    def test_should_kill_city_through_pot_threat_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_city_through_pot_threat_army___cRk3OleD_---1--447.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 447, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=447)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        city = playerMap.GetTile(11, 12)
        self.assertEqual(general.player, city.player)

    def test_should_still_hunt_for_neut_cities_on_wall(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_still_hunt_for_neut_cities_on_wall___x3dzbS3PR---1--255.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 255, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=255)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        self.set_general_emergence_around(3, 5, simHost, general.player, enemyGeneral.player, 20)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        for tile in [
            playerMap.GetTile(18, 5),
            playerMap.GetTile(16, 3),
            playerMap.GetTile(13, 6),
            playerMap.GetTile(9, 8),
        ]:
            self.assertTrue(tile.visible, f"should have made sure {str(tile)} was not a neutral city before all-inning")

    def test_should_include_general_increment_in_city_gather_plan(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_include_general_increment_in_city_gather_plan___tS4MlQCW----1--151.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 151, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=151)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertIsNone(winner)

        city = playerMap.GetTile(17,15)
        self.assertEqual(general.player, city.player)

    def test_should_not_take_city_when_it_will_immediately_get_captured_by_inbound_army__intercept_instead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_when_it_will_immediately_get_captured_by_inbound_army__intercept_instead___zH6C8UTDp---0--301.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 301, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=301)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_take_city_when_it_will_immediately_get_captured_by_inbound_army__intercept_instead")

    def test_should_take_into_account_ALL_nearby_increments_when_recapturing(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_into_account_ALL_nearby_increments_when_recapturing___zH6C8UTDp---0--312.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 312, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=312)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_take_into_account_ALL_nearby_increments_when_recapturing")

    def test_should_take_cities___why_didnt_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_cities___why_didnt_it___z3syA4nz7---0--356.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 356, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=356)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        self.assertEqual(2, playerMap.players[general.player].cityCount)

    def test_should_contest_en_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_en_city___Be7wPfd4p---1--343.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 343, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=343)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 9)
        self.assertEqual(general.player, city.player)

    def test_should_contest_en_city_large_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_en_city_large_army___Be7wPfd4p---1--294.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 294, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=294)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 9)
        self.assertEqual(general.player, city.player)

    def test_should_not_take_city_way_out_of_play_when_winning(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_way_out_of_play_when_winning___PdWWtSIji---1--182.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 182, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=182)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        city1 = playerMap.GetTile(15, 7)
        city2 = playerMap.GetTile(9, 9)

        self.assertTrue(city1.isNeutral)
        self.assertTrue(city2.isNeutral)

    def test_should_find_neutral_city_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_find_neutral_city_path___sPHQbQG0c---1--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        city = playerMap.GetTile(6, 15)
        self.assertEqual(general.player, city.player)

    def test_should_not_prune_useful_forward_moving_gather_tiles_when_taking_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_prune_useful_forward_moving_gather_tiles_when_taking_city___mEG6AMNX----1--176.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 176, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=176)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 15)
        self.assertEqual(general.player, city.player, "should have still taken the city")

        self.assertMinArmyNear(playerMap, playerMap.GetTile(12, 15), general.player, minArmyAmount=15)

    def test_should_take_full_army_to_en_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_full_army_to_en_city___HeMrKllS6---1--449.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 449, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=449)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertIsNone(winner)

        c1 = playerMap.GetTile(16, 11)
        c2 = playerMap.GetTile(16, 14)

        self.assertEqual(general.player, c1.player)
        self.assertEqual(general.player, c2.player)

    def test_should_kill_threat_city_before_other_one(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_threat_city_before_other_one___EklipZ_ai-TEST__f1240198-940f-454c-abe4-e440057de3ad---1--463.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 463, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=463)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        c1 = playerMap.GetTile(16, 11)
        c2 = playerMap.GetTile(16, 14)

        self.assertEqual(general.player, c1.player)
        self.assertEqual(general.player, c2.player)

    def test_should_take_city_that_gets_found_during_city_search(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_that_gets_found_during_city_search___a5JCyZHf4---0--202.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 202, fill_out_tiles=True)
        map.GetTile(10, 17).reset_wrong_undiscovered_fog_guess()
        map.GetTile(10, 17).isCity = True
        map.GetTile(10, 17).isMountain = False
        map.GetTile(10, 17).army = 45

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=202)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '8,18->9,18')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 17)
        self.assertEqual(general.player, city.player)

    def test_should_not_miscount_gather_prune_at_neut_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_miscount_gather_prune_at_neut_city___a5JCyZHf4---0--306.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 306, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=306)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 17)
        self.assertEqual(general.player, city.player)

    def test_should_keep_expanding_until_cycle_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_expanding_until_cycle_end___OGhsl6UbO---0--147.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 147, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=147)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 57)

    def test_should_immediately_take_city_after_cycle_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_expanding_until_cycle_end___OGhsl6UbO---0--147.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 147, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=147)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 4)
        self.assertEqual(general.player, city.player)

    def test_should_correctly_calculate_city_recapture_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_correctly_calculate_city_recapture_gather___Iqjw4Uqb9---0--268.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 268, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=268)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        city = playerMap.GetTile(14, 19)
        self.assertEqual(general.player, city.player)

    def test_should_immediately_choose_to_take_low_army_city_near_gen_because_plenty_to_defend(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_choose_to_take_low_army_city_near_gen_because_plenty_to_defend___50vyo-z9H---1--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        self.assertEqual(4, playerMap.players[general.player].cityCount, "should immediately take a city and see what opp does, because it is safe to take city.")

    def test_should_be_able_to_recapture_large_city_cluster(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for keepsMoving in [True, False]:
            with self.subTest(keepsMoving=keepsMoving):
                mapFile = 'GameContinuationEntries/should_be_able_to_recapture_large_city_cluster___SIA0U-TNH---1--280.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 280, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=280)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '3,5->4,5->5,5->5,4')
                if keepsMoving:
                    simHost.queue_player_moves_str(enemyGeneral.player, '5,4->5,5->4,5->4,4->5,4->5,5->4,5->4,4->5,4->5,5->4,5->4,4->5,4->5,5->4,5->4,4')

                # #proof
                # simHost.queue_player_moves_str(general.player, '8,3->7,3->7,2->4,2->4,4->5,4->5,5')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
                self.assertIsNone(winner)

                cities = [
                    playerMap.GetTile(4, 5),
                    playerMap.GetTile(5, 5),
                    playerMap.GetTile(5, 4),
                ]

                for city in cities:
                    self.assertEqual(general.player, city.player)

    def test_should_take_a_city_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_a_city_wtf___GdMxKwwYg---1--222.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 222, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=222)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        city = playerMap.GetTile(2, 6)
        self.assertEqual(general.player, city.player)

    def test_should_not_go_all_in_so_early(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_go_all_in_so_early____5kMDUymF---0--207.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 207, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=207)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 19)
        self.assertEqual(general.player, city.player)

    def test_should_keep_up_on_city_quickly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_up_on_city_quickly____5kMDUymF---0--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,7->10,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=19)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 19)
        self.assertEqual(general.player, city.player)

    def test_should_take_city_successfully(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_successfully___LhI9vx7IM---0--205.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 205, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=205)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        city = playerMap.GetTile(18, 8)
        self.assertEqual(general.player, city.player)

    def test_should_prioritize_city_capture_over_continuing_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prioritize_city_capture_over_continuing_expansion___7WHOMEi14---0--221.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 221, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=221)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        city = playerMap.GetTile(5, 15)
        self.assertEqual(general.player, city.player)

    def test_should_not_take_city_right_in_front_of_enemy_army__obviously(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_right_in_front_of_enemy_army__obviously___NTIkjrCqy---0--282.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 282, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=282)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_take_city_right_in_front_of_enemy_army__obviously")

    def test_should_immediately_take_city_because_recognize_long_spawn_and_two_useful_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_take_city_because_recognize_long_spawn_and_two_useful_cities___LjdcE2CJ9---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        city = playerMap.GetTile(14, 11)
        self.assertEqual(general.player, city.player)

    def test_should_complete_city_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_city_capture___AXNDhHg4Q---1--171.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 171, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=171)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        city = playerMap.GetTile(19, 5)
        self.assertOwned(general.player, city)

    def test_should_not_hit_city_with_army_earlier_than_few_moves_away(self):
        for turns, shouldCap in [(2, False), (10, True)]:
            with self.subTest(turns=turns):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_not_hit_city_with_army_earlier_than_few_moves_away___zQ7JGZWHJ---0--261.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 261, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=261)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                # simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                simHost.queue_player_leafmoves(enemyGeneral.player)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
                self.assertIsNone(winner)

                city = playerMap.GetTile(2, 1)
                if shouldCap:
                    self.assertOwned(general.player, city)
                else:
                    self.assertEqual(44, city.army)

    def test_should_complete_city_gather_and_not_switch_to_offensive_city_contest_of_city_next_to_en_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_city_gather_and_not_switch_to_offensive_city_contest_of_city_next_to_en_gen___M85sCgnTR---0--417.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 417, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=417)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        city = playerMap.GetTile(16,6)
        self.assertOwned(general.player, city)

    def test_should_capture_city_mas_rapido(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_city_mas_rapido___zOkF05VZZ---0--213.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 213, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=213)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        city = playerMap.GetTile(3, 6)
        self.assertOwned(general.player, city)

    def test_should_capture_city_mas_rapido__earlier(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_city_mas_rapido__earlier___zOkF05VZZ---0--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=24)
        self.assertIsNone(winner)

        city = playerMap.GetTile(3, 6)
        self.assertOwned(general.player, city)

    def test_should_take_cities_deep_in_our_territory_even_though_far(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_cities_deep_in_our_territory_even_though_far___QiScniOcp---1--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        cityA = playerMap.GetTile(4, 5)
        cityB = playerMap.GetTile(4, 4)
        if cityB.player != general.player and cityA.player != general.player:
            self.assertOwned(general.player, cityA)
            self.assertOwned(general.player, cityB)

    def test_should_take_far_away_neutral_when_no_other_options(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_far_away_neutral_when_no_other_options___ajPs0-Z_w---1--350.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 350, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=350)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 1)

        self.assertOwned(general.player, city)

    def test_should_not_overkill_city_and_leave_general_defenseless(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overkill_city_and_leave_general_defenseless___XWHQOYv7I---1--468.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 468, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=468)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_overkill_city_and_leave_general_defenseless")

    def test_should_not_hunt_for_fog_cities_too_far_to_take(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_hunt_for_fog_cities_too_far_to_take___PdLBngfgx---0--503.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 503, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=503)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_overkill_city_and_leave_general_defenseless")

    def test_should_not_take_city_when_will_obviously_die(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_take_city_when_will_obviously_die___PwdRiSAYh---1--135.txtmap'

        for i in range(5):
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 135, fill_out_tiles=True)
            map.GetTile(6, 7).reset_wrong_undiscovered_fog_guess()
            map.GetTile(7, 7).reset_wrong_undiscovered_fog_guess()

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=135)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(general.player, '6,5->6,6')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
            self.assertIsNone(winner)

            city = playerMap.GetTile(5, 6)
            self.assertOwned(-1, city, 'taking this city is literally suicide')

    def test_should_not_loop_on_choke_army_nor_randomly_waste_flank_moves__should_not_take_city_not_safe(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_choke_army_nor_randomly_waste_flank_moves__should_not_take_city_not_safe___P7zASxjRE---1--98.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 98, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=98)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,3->12,3->12,2->11,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertIsNone(winner)

        city = playerMap.GetTile(11, 0)
        self.assertEqual(-1, city.player)

    def test_should_not_fail_to_cap_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fail_to_cap_city___lG9TRizZL---0--215.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 215, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=215)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        # todo this isn't a great city to take tbh so if this test starts failing because it wants a different one, remove it.
        city = playerMap.GetTile(12, 13)
        self.assertOwned(general.player, city)

    def test_should_not_gather_at_undiscovered_fog_cities_instead_of_capping_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_at_undiscovered_fog_cities_instead_of_capping_neutral___mHlw25A5V---1--361.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 361, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=361)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(12, 4)
        self.assertOwned(general.player, city)

    def test_should_immediately_take_a_city_in_this_obviously_extreme_long_spawn_scenario(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_take_a_city_in_this_obviously_extreme_long_spawn_scenario___v7k5TON3e---1--150.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.At(19, 18)
        self.assertOwned(general.player, city)

    def test_shouldnt_randomly_launch_attack_in_the_middle_of_city_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_randomly_launch_attack_in_the_middle_of_city_gather___SYAfoUuMn---0--119.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 119, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=119)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(1, 12)
        self.assertOwned(general.player, city)

    def test_should_complete_capture_of_city_instead_of_stopping_for_no_reason(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # TODO general prediction should never pick a spot so obviously far from where the general really ought to be based on all the emergences...
        mapFile = 'GameContinuationEntries/should_complete_capture_of_city_instead_of_stopping_for_no_reason___nWAqZP0Om---1--181.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 181, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=181)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '0,15->1,15')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(10, 15)
        self.assertOwned(general.player, city)

    def test_should_definitely_contest_middle_city_what_the_hell_why_would_it_not(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_definitely_contest_middle_city_what_the_hell_why_would_it_not___OdLI35cWj---0--597.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 597, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=597)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        self.enable_search_time_limits_and_disable_debug_asserts()
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(13, 10)
        self.assertOwned(general.player, city)

    def test_should_capture_general_adjacent_city_quick_from_3_angles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_general_adjacent_city_quick_from_3_angles___9fI5z--ww---0--167.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 167, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=167)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        # make sure as the city capturing safety threshold adjusts, that this test continues to choose to take the city
        bot.opponent_tracker.current_team_cycle_stats[map.players[enemyGeneral.player].team].approximate_fog_army_available_total -= 15
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(15, 16)
        self.assertOwned(general.player, city)

    def test_should_take_neutral_city_very_near_general_even_if_enemy_can_see(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_neutral_city_very_near_general_even_if_enemy_can_see___eoG3JrdLe---1--168.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 168, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=168)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(0, 8)
        self.assertOwned(general.player, city)

    def test_shouldnt_take_neutral_city_when_absolutely_not_safe(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_take_neutral_city_when_absolutely_not_safe___9Szjn7h0e---0--374.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 374, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 6, 16)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=374)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(15, 8)
        self.assertOwned(-1, city, 'should NOT have taken this city, SUPER unsafe when opps been gathering 60+ army this whole time')

    def test_can_take_city_near_end_of_round_when_not_attacked(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_take_neutral_city_when_absolutely_not_safe___9Szjn7h0e---0--374.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 374, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 6, 16)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=374)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=24)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(15, 8)
        if city.player != general.player:
            self.assertTileDifferentialGreaterThan(24, simHost, 'if didnt take the city by end of round, then shoulda capped hella tiles instead')

    def test_should_not_attack_unattackable_city_even_if_seen__unit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attack_unattackable_city_even_if_seen___2nPVyCF3q---1--254.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 254, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=254)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        bot.select_move()
        city = playerMap.GetTile(13, 15)
        plan = bot.win_condition_analyzer.contestable_city_offense_plans.get(city, None)
        if plan is not None and debugMode:
            vi = self.get_renderable_view_info(playerMap)
            vi.gatherNodes = plan.root_nodes
            self.render_view_info(playerMap, vi)
        self.assertIsNone(plan, f'the city {city} should absolutely not be contestable, lmao')

    def test_should_not_attack_unattackable_city_even_if_seen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attack_unattackable_city_even_if_seen___2nPVyCF3q---1--254.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 254, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=254)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        expectedCity = playerMap.GetTile(14, 8)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, expectedCity)

    def test_should_be_able_to_capture_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_capture_city___x6Be5D1mh---0--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(12, 15)

    def test_should_take_city_when_close_to_general_and_allowed_and_clearly_up_and_contesting_enemy(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_when_close_to_general_and_allowed_and_clearly_up_and_contesting_enemy___cedkd3EoR---0--492.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 492, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=492)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.GetTile(13, 11))

    def test_should_not_miss_move_after_completing_city_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_miss_move_after_completing_city_gather___CsETk4WLJ---0--219.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 219, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=219)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '6,4->6,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        simHost.assert_last_move_not_none(general.player)

    def test_should_not_miss_move_after_completing_city_gather__longer(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_miss_move_after_completing_city_gather___CsETk4WLJ---0--218.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 218, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=218)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        simHost.assert_last_move_not_none(general.player)

    def test_should_not_take_city_when_definitely_going_to_die_after_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_when_definitely_going_to_die_after_lol___3ixo2Karh---0--251.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 251, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=251)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(2, playerMap.players[general.player].cityCount)
        self.assertOwned(-1, playerMap.At(3, 1))


    def test_shouldnt_take_150_army_out_of_the_way_to_capture_a_city_lmao(self):
        self.skipTest('Fucking, bot wont take the city in test like it did in game. Bunch of bugs fixed kind of but didn\'t fix the actual target of this test')
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_take_150_army_out_of_the_way_to_capture_a_city_lmao___b64vQgK19---1--771.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 771, fill_out_tiles=True)
        # general.army += 100 #force city taking

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=771)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.is_blocking_neutral_city_captures = False
        playerMap = simHost.get_player_map(general.player)
        bot.city_capture_plan_tiles = {playerMap.At(13, 8), playerMap.At(16, 1)}
        bot.city_capture_plan_last_updated = playerMap.turn
        bot.force_city_take = True

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(playerMap.At(13, 8).army, 70) # should split to cap the city
        self.assertGreater(playerMap.At(13, 7).army, 30) # should split again since theres >25 on the way to the city

    def test_should_complete_3_part_city_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_3_part_city_capture___ZezPXdCs5---1--263.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 263, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=263)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.city_capture_plan_tiles = {playerMap.At(15, 2), playerMap.At(16, 2), playerMap.At(17, 2), playerMap.At(18, 3), playerMap.At(16, 3)}
        bot.city_capture_plan_last_updated = playerMap.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(17, 3)
        self.assertGreater(bot.opponent_tracker.current_team_cycle_stats[bot._map.friendly_team].moves_spent_gathering_neutral_city_capture, 15, 'should acknowledge we spent everything we gathered this round to take the city')

    def test_should_not_decide_it_is_safe_to_take_a_city_here_overvaluing_cityDefVal(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_decide_it_is_safe_to_take_a_city_here_overvaluing_cityDefVal___h0Y9AGnQF---1--213.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 213, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=213)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(-1, playerMap.At(17, 6))

    def test_should_not_take_neutral_city_when_clearly_not_fucking_safe_lmao(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_neutral_city_when_clearly_not_fucking_safe_lmao___8viJG9_oR---0--519.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 519, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=519)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(-1, playerMap.At(2, 6), 'shouldnt take city when clearly will immediately die')

    def test_should_fucking_equalize_on_cities_instead_of_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fucking_equalize_on_cities_instead_of_all_in___HdSd0lgbA---0--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=133)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(4, 15)

    def test_should_take_neutral_city_when_actively_hunting_for_one__the_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_neutral_city_when_actively_hunting_for_one__the_fuck___yoAbVOiKB---0--307.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 307, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=307)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(1, 19)

    def test_should_immediately_take_city_to_equalize(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_take_city_to_equalize___gBye2e4TL---1--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_enemy_vision_data = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(7, 6)

    def test_should_respond_to_enemy_city_capture_by_taking_neutral_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_respond_to_enemy_city_capture_by_taking_neutral_city___RzXQbv4_U---0--170.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 170, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=170)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # Live game Human.exe-1v1-2026-11-12_01-26-13---RzXQbv4_U: enemy b gained its 2nd
        # city exactly at t170 (bCityGainedTurn=170, bCityCount=2 vs our 1). The bot
        # selected a GatherCapturePlan on neutral city 8,6 at t170 but the
        # CITY_ROUND_OPPORTUNITY_COST affordability check rejected it every turn from
        # t172 onward because the alternative plan dominated on projected round-end
        # tiles+army (income/city-parity ignored), so the city was only reached at
        # t216 (and then diverted by a threat-defense bug). The city needs 43 army;
        # ~8 moves is the theoretical floor here (a7@7,10 is 7 moves away, general
        # merges cap ~41 assembled by t174), the gather achieves t179. Bound at 12
        # for search-timing margin â€” the buggy behavior never captures within it.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(8, 6)

    def test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave(self):
        """Regression: at t168 the unfixed bot abandoned nearby neutral city
        (13,5) for a FlowExpansion gather through the cave toward the
        undiscovered fog-predicted city (5,6). The bot must keep taking (13,5)
        and must never park a stack larger than a 2-army scout on cave tiles
        (6,6)/(7,6).
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_nearby_city_instead_of_attacking_predicted_city_through_cave___3VENGPUNO---0--163.txtmap'
        trueMapFile = 'GameContinuationEntries/should_take_nearby_city_instead_of_attacking_predicted_city_through_cave___3VENGPUNO---0--163.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 163, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=163)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 163
        # simHost.queue_player_moves_str(general.player, '14,0->14,1  12,4->13,4  14,1->14,2  13,2->14,2->14,3  14,6->13,6  12,1->12,0  14,3->14,4->13,4->12,4  12,3->12,4  12,5->12,4  14,3->14,4->13,4->12,4->11,4  11,3->11,4->10,4  10,3->10,4->9,4->8,4  8,3->8,4  7,4->8,4->8,5->8,6')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '3,6->3,7  8,9->8,8  9,9->10,9->10,8->10,7  11,9->11,8  7,12->7,13  7,11->7,10  8,10->7,10->6,10->6,9->5,9  3,11->2,11  4,11->5,11->5,10  none  2,10->1,10->1,11->1,12  3,10->4,10->5,10->5,9->5,8->4,8->4,7')  # replay moves: imp25
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # proof: scripted correct play captures neutral city (13,5) on game
        # turn 171 (8th scripted turn): the (12,3)/(12,4)/(13,4) gather builds
        # 8 at (13,4), the 14,0 stack feeds column 14 and merges to 46 at
        # (13,4), then 13,4->13,5 takes the 44-city (proof_163_caveguard.py).
        # simHost.queue_player_moves_str(general.player, '12,3->12,4->13,4  14,0->14,1->14,2->14,3->14,4->13,4->13,5')

        cave_violations: list[str] = []

        def assert_no_friendly_cave_stack() -> None:
            """Between-turns guard: no friendly stack >2 (scout size) on cave
            tiles (6,6)/(7,6); violations recorded for the post-run assert."""
            sim = simHost.sim
            for x, y in ((6, 6), (7, 6)):
                tile = sim.sim_map.At(x, y)
                if tile.player == general.player and tile.army > 2:
                    violation = f't{sim.turn + 1} friendly stack a{tile.army} on cave tile {x},{y}'
                    cave_violations.append(violation)
                    logbook.error(f'CITY_GATHER_CAVE_GUARD {violation}')

        simHost.run_between_turns(assert_no_friendly_cave_stack)

        self.begin_capturing_logging()
        # The fixed bot re-targets (13,5) the turn after the predicted-city
        # plan is rejected (t169) and its 3-step attack path
        # 14,3->14,4->13,4->13,5 (merging the 45-stack at 13,4) captures on
        # game turn 176/177, so the budget is 14 turns; the scripted proof
        # line above remains the tighter lower bound.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(13, 5)
        self.assertEqual(0, len(cave_violations), f'friendly stack >2 entered cave tiles (6,6)/(7,6): {cave_violations}')

    def test_should_not_split_city_gather_army_to_block_nonlethal_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_split_city_gather_army_to_block_nonlethal_threat___9MQtR9bI----0--177.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_split_city_gather_army_to_block_nonlethal_threat___9MQtR9bI----0--177.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 177, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=177)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 177
        # simHost.queue_player_moves_str(general.player, '10,1->11,1z->12,1  17,5->17,6  10,1->11,1z  11,2->11,1->12,1->12,0  9,6->9,7  16,1->16,0  6,6->5,6  9,1->10,1->9,1->9,2->9,3  8,4->9,4  9,3->10,3->11,3->12,3->12,2->13,2  14,2->14,1  17,1->16,1  13,2->12,2->13,2  8,1->9,1')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '16,14->15,14->15,13->16,13->16,12  15,12->16,12->16,11->16,10->15,10->15,9->15,8->14,8->14,7->14,6->14,5->15,5->16,5->16,4->16,3->17,3->17,2->16,2->16,1->17,1z  16,1->16,0z')  # replay moves: EklipZ
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Tests/test_CityGather.py::CityGatherTests.test_should_not_split_city_gather_army_to_block_nonlethal_threat:
        # the stealth all-in subsystem races a WRP worker process and can nondeterministically
        # commit the 53-stack to a general-hunt route instead of finishing the neutral city
        # capture (observed STEALTH_ALLIN_ROUTE_MOVE 11,1 -> 11,2 in some runs, 12,1 -> 12,2
        # in others). This test exists to verify the BLOCK-SPLIT decision on 10,1, not the
        # all-in hunt policy, so disable it for determinism.
        bot.enable_stealth_all_in = False

        # proof
        # simHost.queue_player_moves_str(general.player, '10,1->11,1->12,1->12,0')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # Repro from Human.exe-1v1-2026-11-16_09-03-11---9MQtR9bI- turn 177: a fog-
        # estimated ~3-army threat ~13 turns out at 10,10 made the defense gather mark
        # our 53 stack on 10,1 as needing a 3-army block, so the city capture move
        # 10,1 -> 11,1 got halved (BLOCK-SPLIT). The 26 sent forward could not take the
        # 42 neutral city at 12,0 and the move was split AGAIN at t180; the city only
        # fell at t184 with 2 army left instead of ~t180 with ~12. The whole stack
        # moving was safe: the 'threat' tile is empty in the true map and the general
        # alone grows past the estimated threat value before it could ever arrive.
        splitMoves = [
            m for m in simHost.sim.players[general.player].move_history
            if m is not None and m.move_half and m.source == playerMap.GetTile(10, 1)]
        self.assertEqual(
            0, len(splitMoves),
            f'expected NO move_half split out of 10,1 - holding a 3-army block against a '
            f'non-lethal fog threat should not halve the 53-army city gather: {splitMoves}')

        self.assertOwnedXY(12, 0, 'bot should have captured neutral city 12,0 within 5 turns by marching the full 53 stack straight in (3 moves)')
        self.assertGreater(
            map.GetTile(12, 0).army, 5,
            'the city capture should arrive heavy (full stack leaves ~12), not dribble in halves and land with 2')

    def test_should_not_take_city_with_incoming_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_with_incoming_threat___u3LANpceP---1--308.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_take_city_with_incoming_threat___u3LANpceP---1--308.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 308, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=308)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 308
        simHost.queue_player_moves_str(0, '2,3->2,4->2,5->3,5  3,4->3,5->4,5  4,4->4,5->5,5->5,6->6,6  0,14->0,13->0,12->1,12  9,8->9,9->8,9->8,10->7,10->6,10->5,10->4,10->3,10->3,9->2,9  1,12->2,12->2,11->3,11')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '14,1->14,2  11,2->12,2  12,3->12,2->13,2->14,2->14,3->15,3->16,3->16,4  15,12->14,12->13,12->13,11->13,10->14,10  15,10->14,10->14,9  17,10->17,9->16,9->15,9->14,9->14,8  13,8->14,8  13,5->14,5->14,6  15,5->15,6')  # replay line for Human.exe
        # proof
        # simHost.queue_player_moves_str(general.player, 'none none none none none none none none none none none none')  # any line that ignores 16,4 passes; assert only pins the non-capture
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Repro from Human.exe-1v1-2026-11-19_12-20-38---u3LANpceP turn 308: the bot
        # committed to neutral city 16,4 (45 army, ~46 spent) while DangerAnalyzer
        # estimated a ~49-army enemy attack on general 12,3 landing in ~22 turns
        # ('ALLOW neut cities DESPITE danger 49 in 22 > 22'). It captured 16,4 at
        # t317, the enemy then rolled 7,6(a73) -> 8,6(a70) -> 9,6(a67) -> 9,5(a64)
        # into the general and the game was lost ~t348. Two stacked causes: (1) the
        # gate only compared bare risk vs post-city defense and never charged the ~46
        # army spent on the city (requiredDefenseArmy 93 vs gatherable 56 was computed
        # but ignored), and (2) BotDefense wiped is_blocking_neutral_city_captures
        # after the city check each turn, so was_allowing_neutral_cities_last_turn
        # could never see a blocked turn and permanently granted hackToEnsureCity=30
        # vs large enemies - the t305-t307 'bypassing' blocks were erased from memory
        # before t308 re-evaluated.
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(-1, map.At(16, 4), 'should not take neutral city 16,4 while a ~49-army threat is inbound on the general - the capture cost ~46 army and the bot died to the attack it could not defend')

    def test_should_play_useful_move_when_ffa_city_capture_gather_fails(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_play_useful_move_when_ffa_city_capture_gather_fails___kJ8A40DYd---5--217.txtmap'
        trueMapFile = 'GameContinuationEntries/should_play_useful_move_when_ffa_city_capture_gather_fails___kJ8A40DYd---5--217.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 217, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=217)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 217
        simHost.queue_player_moves_str(0, '18,11->17,11->16,11->16,12->16,13->16,14->17,14->18,14->19,14->20,14->20,15->20,16->19,16  none  none  none  25,14->26,14->26,15  none  24,22->23,22->22,22->21,22->21,21->22,21->22,20->22,19->22,18->22,19->23,19->24,19->25,19')  # replay moves: Mr.Cosby
        simHost.queue_player_moves_str(3, '4,21->4,20  3,20->2,20->1,20  none  none  4,15->3,15->3,16->4,16->4,17->4,18->4,19->3,19->3,18->2,18->1,18->1,19->0,19  none  none  none  none  none  none  none  none  2,24->2,25->3,25->4,25->5,25->6,25')  # replay moves: agds
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        def assert_bot_made_a_move_this_turn() -> None:
            """Between-turns hook: the FFA city branch must never consume the whole turn."""
            turn: int = simHost.sim.turn
            decidedMoves: typing.List[Move] = bot.history.move_history.get(turn, [])
            decidedMove: Move | None = decidedMoves[-1] if len(decidedMoves) > 0 else None
            self.assertIsNotNone(
                decidedMove,
                f'bot returned no move on turn {turn} while FFA ECONOMY city priority was active')

        simHost.run_between_turns(assert_bot_made_a_move_this_turn)

        self.begin_capturing_logging()
        # txtmaps do not serialize the transient FFA city-priority decision, and the
        # current board evaluates it as inactive before the bot picker runs. Force the
        # live turn-217 policy state so this test exercises the same branch that idled
        # the live game; the behavioral assertion remains about the bot move pipeline,
        # not about whether neutral-city priority should have activated here.
        with patch('BotModules.BotFfaEndgame._neutral_city_priority_active', return_value=True):
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        # Repro from Human.exe-ffa-2026-12-02_12-52-34---kJ8A40DYd turn 217: FFA
        # ECONOMY neutral-city priority ran after expansion had already selected the
        # city capture 17,3 -> 18,3. Its fresh capture_cities call could not build the
        # preferred gather to city 18,0, so bot_ek0x45 deliberately returned None
        # instead of falling through to the already-selected useful city/expansion move.
        # The hook above is the behavioral assertion: this mode-specific failure must
        # not consume the entire turn while any useful move exists.
        self.assertGreater(
            len([m for m in simHost.sim.players[general.player].move_history if m is not None]), 0,
            'bot should submit at least one useful move while FFA ECONOMY city priority cannot complete its preferred capture')

# 14f 38p 6s
# 21f 36p 6s
# 28f 32p
# 30f 44p 9s
# 32f 41p 9s (after removing prioFunc from get_tree_move and switching to MaxHeap and friends)
# 40f, 39p 8s after redoing neutral city gather safety calculations
# 43f, 43p, 9s
# 47f 52p pre max-set generation fixes
# 45f 54p after max-set generation dominance/prio fixes
# 49f 45p 9ig 26-12-04 after max-set generation dominance/prio fixes

    def test_should_take_neutral_city_immediately_when_behind_on_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_neutral_cities_when_unsafe____fhXTQKYs---1--150.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_allow_neutral_cities_when_unsafe____fhXTQKYs---1--150.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 150
        simHost.queue_player_moves_str(0, '9,0->10,0->9,0->8,0  11,0->10,0->9,0->8,0  9,1->8,1  none  none  3,4->4,4->5,4->6,4->6,3->6,2  5,2->6,2  6,0->6,1->6,2->7,2->8,2  8,0->8,1->8,2->8,3->8,4->8,5->8,6')  # replay moves: xlzl

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        captureTurns = 20
        endTurn = simHost.sim.turn + captureTurns
        cityCandidates = (map.At(2, 15), map.At(5, 16))
        cityCoords = {city.coords for city in cityCandidates}
        forwardGatherCoords = {(7, 12), (8, 12), (9, 12), (9, 11)}

        def assert_city_capture_plan_move() -> None:
            # run_sim calls this once more to render the final state, without executing a move.
            if simHost.sim.turn >= endTurn or any(city.player == general.player for city in cityCandidates):
                return
            move = simHost.sim.moves[general.player]
            if (move is not None
                    and ((move.source.x, move.source.y) in forwardGatherCoords
                         or (move.dest.x, move.dest.y) in forwardGatherCoords)):
                self.fail(f'turn {simHost.sim.turn}: city gather used forward enemy-side tile in {move}')
            plan = bot.city_capture_plan_option
            if plan is None:
                raise AssertionError(f'turn {simHost.sim.turn}: no city capture plan for 2,15 or 5,16; submitted {move}')
            if isinstance(plan, GatherCapturePlan):
                targetCity = plan.gather_target
            else:
                targetCity = plan.tail.tile
            if targetCity is None or targetCity.coords not in cityCoords:
                raise AssertionError(f'turn {simHost.sim.turn}: city capture plan targets {targetCity} instead of 2,15 or 5,16; submitted {move}')
            if isinstance(plan, GatherCapturePlan):
                for node in Gather.GatherTreeNode.iterate_tree_nodes(plan.root_nodes):
                    if (node.tile.x, node.tile.y) in forwardGatherCoords:
                        self.fail(f'turn {simHost.sim.turn}: city gather plan includes forward enemy-side tile {node.tile}')
            expectedMove = plan.get_first_move()
            if (move is None or expectedMove is None
                    or move.source.x != expectedMove.source.x or move.source.y != expectedMove.source.y
                    or move.dest.x != expectedMove.dest.x or move.dest.y != expectedMove.dest.y
                    or move.move_half != expectedMove.move_half):
                raise AssertionError(f'turn {simHost.sim.turn}: submitted {move} instead of city capture plan move {expectedMove} for 2,15 or 5,16')
            if isinstance(plan, GatherCapturePlan) and move.source.isGeneral:
                for node in Gather.GatherTreeNode.iterate_tree_nodes(plan.root_nodes):
                    tile = node.tile
                    if (node.toTile is not None and not node.children and not tile.isGeneral
                            and tile.player == general.player and tile.army > 1):
                        self.fail(f'turn {simHost.sim.turn}: moved general via {move} with city gather leaf {tile} still ready')

        simHost.run_between_turns(assert_city_capture_plan_move)

        # proof: start the same city-gather tree the live bot eventually used, but start it
        # immediately instead of after the four enemy-territory/expansion moves.
        # ALSO IMPORTANT, THESE ARE THE ACTUAL OPTIMAL MOVES TO CAPTURE THIS CITY FOR THE FOLLOWING REASONS:
        # 1. it leaves a gather path next round (or even this round) for avoiding 1 retraversal via 7,19->6,19->6,18  7,17->7,18->5,18->5,17->4,17->4,13
        # 2. It leaves the general + city attack launch lines open with 2's this round and next, avoiding 1 retraversal: 0,15->0,14->2,14  2,15->2,13->6,13...
        # 3. It optimizes gathering the largest 3's along with the "furthest backward 2's" (the out of play shit in the 0,12 area "top" (relative to our land, still bottom of the map) corner and the 2,18 area bottom left corner)
        # 4. It is pretty much the fastest the city could be taken. Maybe you could gain a turn or two by pulling all the 3's from 8,12 area and completely fucking up the end of the round / next round and losing your positional center, but that would be horrible long term play just to net 1 extra army from 2 turns earlier or whatever.
        # simHost.queue_player_moves_str(general.player, '4,18->2,18  3,15->3,16->2,16  3,17->2,17  1,19->1,18->2,18->2,17->2,16  1,13->0,13  0,11->0,12  1,12->0,12->0,13->0,14->0,15->0,16->1,16->2,16->2,15')
        # proof (for taking 5,16 instead of 2,15):
        # This is the optimal for this line and achieves it in 18 moves (instead of 19 for the 2,15 above, so technically this is better and opens up more expansion space too so arguably we'd rather find this city as the target instead.
        # TODO ^
        # simHost.queue_player_moves_str(general.player, '3,15->3,16  1,19->1,18->2,18->2,17->2,16  1,13->0,13  0,11->0,12  1,12->0,12->0,13->0,14->0,15  5,17->5,16  0,15->0,16->1,16->2,16->5,16')
        self.begin_capturing_logging()
        # Repro from Human.exe-1v1-2026-12-07_20-33-20---_fhXTQKYs turn 150: at the
        # start of the round the bot targeted neutral city 2,15 even though its own
        # safety math estimated danger 40 in 30 vs defense 17. It kept targeting the
        # city while the estimated danger rose to 126 in 22, but did not start the
        # gather until after four non-city moves and then captured at t180. Being down
        # a city at the round start makes the neutral city the urgent economic priority:
        # the correct behavior is to begin the gather immediately and capture within 20 moves.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=captureTurns)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(
            any(city.player == general.player for city in cityCandidates),
            'should take neutral city 2,15 or 5,16 within 20 moves when behind on cities at the round start')

    def test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_neutral_city_immediately_when_important_and_use_correct_tiles___dXSTI1De9---1--200.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_neutral_city_immediately_when_important_and_use_correct_tiles___dXSTI1De9---1--200.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 200
        simHost.queue_player_moves_str(enemyGeneral.player, '12,16->12,14  none  11,13->12,13  10,14->12,14->12,13  13,16->14,16  15,16->14,16  16,16->17,16  none  17,12->17,13  19,13->17,13->17,14->14,14->14,15z  14,14->13,14  none  none  13,14->14,14->14,16')  # replay moves: EklipZ
        # proof
        # simHost.queue_player_moves_str(general.player, '11,3->11,2->14,2->14,3->16,3  16,2->16,4->18,4  18,2->19,2->19,3  18,3->18,4->19,4->19,3')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(19,3, 'pulling backwards 3s still caps this city in 16 so should cap it at least this fast')

        # should not pull our forward attacking 3 line just to get the city a few turns earlier.
        self.assertGreaterEqual(map.At(11,6).army, 3)
        self.assertGreaterEqual(map.At(11,7).army, 3)
        self.assertGreaterEqual(map.At(11,8).army, 3)
        self.assertGreaterEqual(map.At(11,9).army, 3)
        self.assertGreaterEqual(map.At(11,10).army, 3)
        self.assertGreaterEqual(map.At(11,11).army, 3)
        self.assertGreaterEqual(map.At(12,6).army, 3)
        self.assertGreaterEqual(map.At(13,6).army, 3)
        self.assertGreaterEqual(map.At(14,6).army, 3)

    def test_should_pick_safe_neutral_city_or_all_in_instead_of_risky_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_pick_safe_neutral_city_or_all_in_instead_of_risky_city___e_zJWyXGz---1--150.txtmap'
        trueMapFile = 'GameContinuationEntries/should_pick_safe_neutral_city_or_all_in_instead_of_risky_city___e_zJWyXGz---1--150.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 15 turns after turn 150
        simHost.queue_player_moves_str(enemyGeneral.player, '8,14->8,12  none  4,17->4,18->9,18  8,17->9,17  8,12->8,10  9,18->9,17->11,17')  # replay moves: Mbelek
        # simHost.queue_player_moves_str(general.player, '12,4->12,5->11,5  11,2->10,2  9,6->10,6  9,2->9,3  6,13->6,11->5,11  4,8->3,8  5,3->5,2->7,2  8,9->8,10  15,7->16,7  7,2->8,2')  # replay line for Human.exe
        # proof (note: fastest safe neutral capture on 9,5 a42 takes 17 turns; 15 turns leaves 9,5 at 3a, 16 at 1a, 17 captures with 2a)
        # simHost.queue_player_moves_str(general.player, '12,7->11,7->11,6->10,6->9,6->9,5  8,0->9,0->9,1  10,1->9,1  8,1->9,1->9,2->8,2->7,2->7,5->8,5->9,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        allInOnTurn150 = False

        def record_turn_150_all_in():
            nonlocal allInOnTurn150
            if simHost.sim.turn == 150:
                allInOnTurn150 = BotStateQueries.is_all_in(bot)

        simHost.run_between_turns(record_turn_150_all_in)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(
            allInOnTurn150 or len(playerMap.players[general.player].cities) > 0,
            f'Expected immediate all-in on turn 150 or a captured city within 18 turns, '
            f'got allInOnTurn150={allInOnTurn150}, ownedCities={[str(c) for c in playerMap.players[general.player].cities]}'
        )

    def test_should_capture_nearby_neutral_city_instead_of_oscillating_on_distant_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_nearby_neutral_city_instead_of_oscillating_on_distant_threat___tSfer4S5L---1--564.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_nearby_neutral_city_instead_of_oscillating_on_distant_threat___tSfer4S5L---1--564.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 564, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=564)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 3 turns after turn 564
        simHost.queue_player_moves_str(enemyGeneral.player, '4,13->4,12  2,9->2,10->3,10')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '13,9->13,10->13,9->14,9')  # replay line for Human.exe
        # proof (takes 12,11 in 3 moves; 13,9->13,10->14,10->15,10 also takes 15,10 in 3 moves)
        # simHost.queue_player_moves_str(general.player, '13,9->13,10->12,10->12,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        cityCandidates = [map.At(15, 10), map.At(12, 11)]
        self.assertTrue(
            any(city.player == general.player for city in cityCandidates),
            f'should capture neutral city 15,10 or 12,11 within 3 moves instead of oscillating on distant threat; '
            f'15,10 owner={map.At(15, 10).player} army={map.At(15, 10).army}, 12,11 owner={map.At(12, 11).player} army={map.At(12, 11).army}')

    def test_should_not_take_neutral_city_in_middle_of_enemy_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_neutral_city_in_middle_of_enemy_land___tSfer4S5L---1--658.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_take_neutral_city_in_middle_of_enemy_land___tSfer4S5L---1--658.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 658, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=658)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 658
        simHost.queue_player_moves_str(enemyGeneral.player, '5,12->4,12  0,9->0,12  6,13->5,13  5,14->5,13->4,13->4,12  2,13->2,12  4,7->4,9  5,7->5,8->4,8->4,9  0,15->1,15->1,12  0,12->0,11->1,11->1,10->5,10')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '15,11->15,9->13,9->13,10->12,10->12,11->9,11->9,10  12,13->10,13->10,11->9,11->9,10->8,10->8,9  16,6->16,7  18,9->18,10->16,10  16,7->16,8  15,10->16,10')  # replay line for Human.exe
        # proof (any non-suicidal line that ignores 8,9 passes)
        # simHost.queue_player_moves_str(general.player, 'none')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        targeted_8_9_turns = []
        captured_8_9_turns = []
        badCity = map.At(8, 9)

        def record_bad_city_state():
            if badCity.player == general.player:
                captured_8_9_turns.append(simHost.sim.turn)
            plan = bot.city_capture_plan_option
            if plan is not None:
                target = plan.gather_target if isinstance(plan, GatherCapturePlan) else plan.tail.tile
                if target is not None and target.coords == (8, 9):
                    targeted_8_9_turns.append(simHost.sim.turn)

        simHost.run_between_turns(record_bad_city_state)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual([], targeted_8_9_turns, f'city analyzer / planner should never target suicidal neutral city 8,9 in enemy land; targeted on turns {targeted_8_9_turns}')
        self.assertEqual([], captured_8_9_turns, f'bot should never capture neutral city 8,9 in enemy land; captured on turns {captured_8_9_turns}')
        self.assertNotEqual(general.player, badCity.player)

    def test_should_take_neutral_city_instead_of_unfunded_fog_staging(self) -> None:
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_neutral_city_instead_of_unfunded_fog_staging___zcwaremGI---0--150.txtmap'
        trueMapFile = 'GameContinuationEntries/should_take_neutral_city_instead_of_unfunded_fog_staging___zcwaremGI---0--150.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 150, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 17 turns after turn 150
        # simHost.queue_player_moves_str(general.player, '5,10->6,10  8,12->8,13  11,12->11,13  10,4->9,4  13,10->13,11  10,12->10,13  10,10->10,9  9,9->9,8  14,1->13,1  13,0->12,0  17,7->17,8  14,4->16,4  17,0->17,1  17,8->16,8  17,1->17,2  16,8->16,7')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '4,2->4,5  5,2->5,4  7,8->8,8  none  7,6->8,6  none  5,4->5,5  none  4,5->7,5->7,3->8,3')  # replay moves: abibasi
        # proof: start the city gather immediately and take (16,5) on the t165 move.
        # simHost.queue_player_moves_str(
        #     general.player,
        #     '14,4->15,4->16,4  17,0->17,2->16,2->16,3  14,3->16,3->16,4->16,5  '
        #     '14,6->15,6->15,5->16,5  17,7->17,6->16,6->16,5  none')
        self.get_debug_render_bot(simHost, general.player)
        simHost.set_move_assertions([((14, 4), (15, 4))], player=general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, map.At(16, 5), 'Expected neutral city (16,5) captured by t167')
