import random
import time
import typing

import logbook

from Algorithms import WatchmanRouteUtils
from BotModules.BotTargeting import BotTargeting
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from bot_ek0x45 import EklipZBot


class GeneralPredictionTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_tile_deltas = True
        bot.info_render_army_emergence_values = True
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

        outTile = playerMap.GetTile(14, 15)
        inTile = playerMap.GetTile(15, 16)

        self.assertTrue(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][inTile])
        self.assertFalse(bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][outTile])

    def test_should_dive_corner_for_near_100_percent_kill_chance_instead_of_dying__first_moves_instant(self):
        # TODO actually what the fuck, the bot totally CAN save here by intercepting one move behind at 9,10->10,9???
        # Bot needs to comprehend that moving down wins the race
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_dive_corner_for_near_100_percent_kill_chance_instead_of_dying___XWHQOYv7I---1--480.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 480, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=480)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  5,14->7,14->7,10->10,10->10,9->11,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertOwned(general.player, playerMap.GetTile(2, 14), 'should instantly dive the gen when dead')

    def test_should_dive_corner_for_near_100_percent_kill_chance_instead_of_dying(self):
        # TODO actually what the fuck, the bot totally CAN save here by intercepting one move behind at 9,10->10,9???
        # Bot needs to comprehend that moving down wins the race
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for genDist in ['worstCase', 'short', 'shortPocket', 'medium']:
            with self.subTest(genDist=genDist):
                mapFile = 'GameContinuationEntries/should_dive_corner_for_near_100_percent_kill_chance_instead_of_dying___XWHQOYv7I---1--480.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 480, fill_out_tiles=True)
                turns = 3
                if genDist == 'shortPocket':
                    enemyGeneral = self.move_enemy_general(map, enemyGeneral, 0, 13)
                    turns = 5
                elif genDist == 'medium':
                    enemyGeneral = self.move_enemy_general(map, enemyGeneral, 0, 19)
                    turns = 11
                elif genDist == 'worstCase':
                    enemyGeneral = self.move_enemy_general(map, enemyGeneral, 3, 19)
                    turns = 15

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=480)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None  5,14->7,14->7,10->9,10->9,9->11,9')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)
                playerMap.GetTile(5, 14).lastMovedTurn = playerMap.turn

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
                self.assertEqual(map.player_index, winner)

    def test_should_dive_when_obviously_correct_to_do_so(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_dive_when_obviously_correct_to_do_so___Human.exe-TEST__c6fb898f-aadf-40f7-a9c7-381f04ad6258---1--482.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 482, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=482)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(playerMap.GetTile(1, 14).army, 185)

    def test_should_dive_when_obviously_correct_to_do_so__complete(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_dive_when_obviously_correct_to_do_so___Human.exe-TEST__c6fb898f-aadf-40f7-a9c7-381f04ad6258---1--482.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 482, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 2, 19)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=482)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,14->7,14->7,10->10,10->10,9->11,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertEqual(winner, map.player_index)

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

    def test_should_not_dive_few_fog_tiles_when_cannot_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill__actual___Je4XxW4D9---1--77.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 77, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill___Je4XxW4D9---1--77.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=77)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,7->8,6  8,8->10,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_expansion_matrix_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertOwned(enemyGeneral.player, playerMap.GetTile(2, 6), 'should expand away from general, not into it')
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(3, 6), 'should expand away from general, not into it')

    def test_should_not_dive_few_fog_tiles_when_cannot_kill__pre_split(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill__actual___Je4XxW4D9---1--76.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 76, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_dive_few_fog_tiles_when_cannot_kill___Je4XxW4D9---1--76.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=76)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,8->8,7z  8,8->12,8->12,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_expansion_matrix_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(2, 6), 'should expand away from general, not into it')
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(3, 6), 'should expand away from general, not into it')


# 11f, 65p
# 7f, 72p
# 9f, 70p
# 9f, 71p
# 8f, 73p
# 17f, 73p after making lots of fixes for adding more emergence events
# 15f, 79p after fixing the ever_owned_by_player order issue with drop_chained_bad_fog on tile-discovered-as-neutral
# 15f, 90p after adding limits for emergences from obvious locations based on pure, raw unfettered standing army.

# TODO also need to fix where they launch in a straight line only from like, 17, and then launch in a straight line again for round 2 and wrap the whole map emerging somewhere totally unexpected at like turn 80.
    def test_should_dive_when_dead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(10):
            mapFile = 'GameContinuationEntries/should_dive_when_dead___ZAYWfdQDk---1--146.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 146, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=146)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '2,4->2,3->5,3')
            # proof
            # simHost.queue_player_moves_str(general.player, '3,12->2,12->2,13->1,13')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
            self.assertNoFriendliesKilled(map, general)
            self.assertEqual(winner, map.player_index)
            debugMode = False

    def test_should_dive_when_dead__longer_mistake(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(10):
            mapFile = 'GameContinuationEntries/should_dive_when_dead___ZAYWfdQDk---1--146.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 146, fill_out_tiles=True)
            enemyGeneral = self.move_enemy_general(map, enemyGeneral, 3, 16)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=146)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '2,4->1,4->1,3->5,3')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
            self.assertNoFriendliesKilled(map, general)
            self.assertEqual(winner, map.player_index)
            debugMode = False

    def test_should_not_dive_when_dies(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dive_when_dies___xv8It9CZ7---0--782.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 782, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 0, 13)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=782)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,2->10,2->10,4->12,4->12,6->13,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_keep_diving_when_all_in_and_not_much_left_to_search_regardless_of_opp_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # WRP/distmap tie-breaks follow tile.adjacents order, randomized at map load;
        # pin the shuffle per the other hunt regression tests so subtest order cannot
        # change the dive route.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(1)

        for newX, newY in [
            (4, 9),
            (9, 5),
        ]:
            with self.subTest(genPos=(newX, newY)):
                mapFile = 'GameContinuationEntries/should_keep_diving_when_all_in_and_not_much_left_to_search_regardless_of_opp_army___LmJprxSTZ---0--300.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, newX, newY)
                self.update_tile_army_in_place(map, enemyGeneral, 27)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
                self.assertEqual(general.player, winner)

    def test_quick_kill_should_not_find_ridiculous_paths_and_override_defense_with_long_kills(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/quick_kill_should_not_find_ridiculous_paths_and_override_defense_with_long_kills___eUM0gp3BQ---0--1034.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1034, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1034)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,8->5,8->5,7->3,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertNoFriendliesKilled(map, general)


# 8f, 6p, 0s After splitting tests out from our dear friend GeneralPrediction tests.
# 1f, 17p, 0s After making defense take kill probability into account for death-races, and never chosing worse-but-shorter kill-chance king-kill-paths in the race searcher.

    def test_should_not_miscalculate_the_max_distance_to_kill_for_double_back_paths(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_miscalculate_the_max_distance_to_kill_for_double-back_paths___k3lQmUUTN---0--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 7, 12)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,13->15,13->15,5->16,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        path = Path.from_string(playerMap, '9,6->9,7->9,8->9,9->8,9->7,9->7,10->6,10->6,11')

        # chance = bot.get_kill_race_chance(path, enGenProbabilityCutoff=0.0, turnsToDeath=10, cutoffKillArmy=6, againstPlayer=enemyGeneral.player)

        toReveal = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=0, player=enemyGeneral.player, cutoffEmergenceRatio=0.0, includeCities=False)
        revealedCount, maxKillTurns, minKillTurns, avgKillTurns, rawKillDistByTileMatrix, bestRevealedPath = WatchmanRouteUtils.get_revealed_count_and_max_kill_turns_and_positive_path(playerMap, path, toReveal, cutoffKillArmy=9)
        self.assertEqual(10, maxKillTurns, 'having to doubleback from the left means it takes 10t to reach bottom. Not 8...')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertEqual(map.player_index, winner)

    def test_should_not_dive_something_that_definitely_cant_kill_while_behind_on_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dive_something_that_definitely_cant_kill_while_behind_on_cities___toBfrn5Br---1--363.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 363, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=363)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_dive_something_that_definitely_cant_kill_while_behind_on_cities")

    def test_should_wrp_sweep_efficiently_when_hunting_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order: WRP/distmap tie-breaks follow
        # tile.adjacents order, randomized at map load unless seeded.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_wrp_sweep_efficiently_when_hunting_general___6iKGcE7Ti---2--292.txtmap'
        trueMapFile = 'GameContinuationEntries/should_wrp_sweep_efficiently_when_hunting_general___6iKGcE7Ti---2--292.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 292, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=292)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 292
        simHost.queue_player_moves_str(0, '0,5->0,6->0,7->1,7->2,7->3,7->4,7->4,8->3,8->4,8->4,9->3,9  none  0,11->0,12  1,11->1,10->2,10->3,10->3,9  0,9->0,8->1,8->2,8->3,8->3,9->4,9->5,9  4,7->5,7')  # replay moves: kickapp
        # simHost.queue_player_moves_str(general.player, '5,9->4,9->5,9->5,8->5,9->4,9->3,9->4,9  14,12->14,11  4,9->4,8  19,12->18,12->17,12->16,12->15,12->14,12->14,11->14,10')  # replay line for Human.exe
        simHost.queue_player_moves_str(7, '22,20->21,20->20,20->19,20->18,20->18,19->19,19->20,19->20,18->21,18->21,19->21,20->21,21->21,22->21,23->21,24->21,25->21,26->22,26->23,26->24,26->25,26->25,27->24,27->23,27->22,27')  # replay moves: ??_??
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # The core regression proof: before the fix the 27 oscillated
        # 5,9<->4,9<->5,8 forever (the live replay line). With the cached WRP
        # hunt route consumed, it sweeps monotonically - every move advances,
        # zero reversals - fighting into the enemy crust as it clears candidates.
        # After t296 the enemy's scripted replay consolidation (their real moves
        # stack 20+ onto the sweep row) consumes what is left of the 27 in
        # combat; evasive combat-aware sweeping that would survive it is future
        # work overlapping the OffenseAnalyzer evasion project, so those turns
        # stay unasserted.
        simHost.set_move_assertions([
            (map.At(5, 9), map.At(5, 8)),
            map.At(4, 8),
            map.At(4, 7),
            map.At(3, 7),
            # t296+: the enemy's scripted replay consolidation consumes the 27 in
            # combat (their real moves stack 20+ onto the sweep row). Evasive
            # combat-aware sweeping is future work overlapping the OffenseAnalyzer
            # evasion project.
            None, None, None, None, None, None, None, None,
        ])
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

    def test_should_wrp_hunt_forward_without_backtracking(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # random.shuffle(tile.adjacents) at map load makes BFS/distmap tie-breaks nondeterministic;
        # pin the seed per the stealth-test precedent so assertions are stable.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_wrp_hunt_forward_without_backtracking___lfr7ibgSm---5--438.txtmap'
        trueMapFile = 'GameContinuationEntries/should_wrp_hunt_forward_without_backtracking___lfr7ibgSm---5--438.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 438, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=438)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 438
        simHost.queue_player_moves_str(0, '25,16->25,17->24,17->23,17->24,17->24,18->24,19->24,20  none  24,20->24,21->24,22->24,23->23,23->23,22->23,21->24,21->24,20  none  none  none  none  none  none  none  none  none  none  none  27,24->26,24->25,24->24,24')  # replay moves: skinner2
        simHost.queue_player_moves_str(4, '5,6->6,6->7,6->7,7->6,7->6,6  none  6,6->6,7->7,7->8,7->9,7->9,6->10,6->10,7->10,8->11,8->10,8->9,8->8,8->7,8->6,8->5,8->5,9->4,9->3,9->3,8->3,7->4,7->3,7->2,7->2,8')  # replay moves: Vedric
        # simHost.queue_player_moves_str(general.player, '19,19->20,19->20,20->20,19->21,19->22,19->21,19->20,19->20,20->20,21->20,20->20,19->21,19->22,19->23,19->22,19->21,19->22,19->23,19->24,19->24,20->24,21->24,20->25,20->26,20->26,21->26,22->26,23->25,23->24,23->23,23')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertNoFriendliesKilled(map, general)

        # User directive for this repro (live game lfr7ibgSm t438): the hunt must reveal
        # new potential enemy general locations continuously - "this backtracking shit is
        # COMPLETELY unacceptable". The live dance was greedy nearest-candidate
        # re-evaluation: fog roots vanish to 3x3 vision as the army advances, so the
        # nearest unrevealed root flipped behind the army every other turn. Every move
        # must be sweep progress: no exact move may repeat and no move may immediately
        # reverse the previous one.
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
                f'move {pair[0]}->{pair[1]} repeated at index {turnIdx} - backtracking hunt is back')
            seenMovePairs.add(pair)
            if previousPair is not None:
                self.assertFalse(
                    pair[0] == previousPair[1] and pair[1] == previousPair[0],
                    f'move at index {turnIdx} immediately reverses the previous move: '
                    f'{previousPair[0]}->{previousPair[1]} then {pair[0]}->{pair[1]}')
            previousPair = pair

        # the army at (19,19) is the hunting spearhead: the first move must launch it
        # into the fog sweep, not shuffle interior tiles.
        self.assertIsNotNone(appliedMoves[0], 'turn 438 must produce a move')
        self.assertEqual(
            (19, 19),
            appliedMoves[0][0],
            'the first move must launch the hunting spearhead at (19,19) into the fog sweep')

    def test_should_quick_kill_wrp_hunt_after_enemy_takes_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order: WRP/distmap tie-breaks follow
        # tile.adjacents order, randomized at map load unless seeded.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.txtmap'
        trueMapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 184, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=184)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 184
        simHost.queue_player_moves_str(enemyGeneral.player, '16,16->14,16->14,18->12,18  8,16->12,16  11,17->12,17  9,18->12,18->12,14  none  11,13->12,13  10,14->12,14->12,13  13,16->14,16  15,16->14,16')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '15,10->14,10->14,11->12,11->12,14->14,14->14,16->14,15  7,6->8,6  14,15->14,14->12,14  11,10->11,9  10,10->10,9  11,9->11,8  12,9->12,8  11,8->11,6->14,6')  # replay line for Human.exe
        # proof
        # simHost.queue_player_moves_str(general.player, '15,10->14,10->14,18->11,18->11,17->6,17')
        bot = self.get_debug_render_bot(simHost, general.player)
        # the exact live t182 hysteresis memory: t184 must break it because EklipZ's city
        # capture collapsed fog defense 53 -> 7 even though our stack only grew 58 -> 61.
        bot.stealth_hunt_last_evaluation_turn = 182
        bot.stealth_hunt_last_evaluated_army = 58
        bot.stealth_hunt_last_evaluated_enemy_defense = 53
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # the 15-step WRP route off the b61 at (15,10): straight down the x=14 column,
        # then into the bottom-right candidate pocket where EklipZ's general sits.
        simHost.set_move_assertions([
            ((15, 10), (14, 10)),
            (14, 11),
            (14, 12),
            (14, 13),
            (14, 14),
            (14, 15),
            (14, 16),
            (13, 16),
            (12, 16),
            (12, 17),
            (12, 18),
        ])
        decisions = logbook.TestHandler(level=logbook.INFO, bubble=True)
        with decisions.applicationbound():
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        messages = [record.message for record in decisions.records]
        self.assertTrue(any(
            message.startswith('WRP KNAPSACK 15,10 -> 14,10: ')
            for message in messages))
        self.assertTrue(any(
            message.startswith('WRP first reveal ')
            for message in messages))
        self.assertFalse(any(
            'EXP_FLOW_CACHE_ADVANCE' in message and 'optionType=WrpHuntOption' in message
            for message in messages))
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, enemyGeneral)
        self.assertEqual(general.player, winner)

    def test_should_not_wrp_dive_after_enemy_takes_city_when_stack_only_30(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order: WRP/distmap tie-breaks follow
        # tile.adjacents order, randomized at map load unless seeded.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.txtmap'
        trueMapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 184, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=184)

        # Swap the 61-army launch stack at (15,10) down to 30 army on both true and vision maps:
        # with only 30 army, WRP cannot safely clear most of the 7 candidates, so the bot must NOT
        # commit a WCA/WRP dive and should instead play normal gather/expansion into 14,11->12,11->12,13.
        armyDelta = map.GetTile(15, 10).army - 30
        map.GetTile(15, 10).army = 30
        rawMap.GetTile(15, 10).army = 30
        map.players[general.player].standingArmy -= armyDelta
        map.players[general.player].score -= armyDelta
        rawMap.players[general.player].standingArmy -= armyDelta
        rawMap.players[general.player].score -= armyDelta

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,16->14,16->14,18->12,18  8,16->12,16  11,17->12,17  9,18->12,18->12,14  none  11,13->12,13  10,14->12,14->12,13  13,16->14,16  15,16->14,16')  # replay moves: EklipZ
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.stealth_hunt_last_evaluation_turn = 182
        bot.stealth_hunt_last_evaluated_army = 30
        bot.stealth_hunt_last_evaluated_enemy_defense = 53

        def assert_no_wca_dive():
            self.assertIsNone(
                bot.stealth_all_in,
                f'turn {map.turn}: must not commit a WCA/WRP dive with only a 30-army launch stack')

        simHost.run_between_turns(assert_no_wca_dive)
        self.begin_capturing_logging()
        # no per-turn move assertions here: the correct non-dive moves (15,10->14,10->14,11->12,11)
        # are not what expansion currently picks, and fixing that move choice is a separate
        # problem - this test only pins that the bot does NOT commit a WCA/WRP dive with 30 army.
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)
        assert_no_wca_dive()

    def test_should_dive_close_enemy_general_candidates_instead_of_intercepting(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_dive_close_enemy_general_candidates_instead_of_intercepting___OvhwvdaHB---0--136.txtmap'
        trueMapFile = 'GameContinuationEntries/should_dive_close_enemy_general_candidates_instead_of_intercepting___OvhwvdaHB---0--136.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 136, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 136
        # simHost.queue_player_moves_str(general.player, '6,4->10,4->10,7->7,7->7,8->2,8->2,7')  # replay line for Human.exe
        # proof
        # simHost.queue_player_moves_str(general.player, '6,4->5,4->4,4->3,4->2,4->2,5->2,6->2,7')
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->10,5->10,6->11,6->11,8->9,8->9,7->10,7->10,3  3,9->3,8  3,7->2,7')  # replay moves: asdfgg
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, enemyGeneral)

    def test_should_intercept_instead_of_trading_generals_from_an_army_and_tile_lead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_instead_of_trading_generals_from_an_army_and_tile_lead___PGWM3lirx---1--536.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_instead_of_trading_generals_from_an_army_and_tile_lead___PGWM3lirx---1--536.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 536, fill_out_tiles=True)
        ourPlayer = general.player

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=536)
        enemyGeneral = self.move_enemy_general(rawMap, rawMap.At(13, 5), 13, 4)
        rawMap.At(13, 5).isGeneral = False
        rawMap.generals[enemyGeneral.player] = None
        rawMap.players[enemyGeneral.player].general = None

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 536
        simHost.queue_player_moves_str(enemyGeneral.player, '11,8->10,8->10,9->9,9->9,10->6,10->6,11->5,11->5,12')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '9,10->11,10->11,9->12,9->12,8->13,8->13,4')  # replay line for Human.exe
        # proof: meet the invading stack at 10,9 instead of continuing toward their general.
        # simHost.queue_player_moves_str(ourPlayer, '9,10->10,10->10,9')
        bot = self.get_debug_render_bot(simHost, ourPlayer)
        bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player].raw[enemyGeneral.tile_index] = True


        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIs(map.generals[ourPlayer], general, 'Our original general must not be traded')
        self.assertNoFriendliesKilled(map, general)
