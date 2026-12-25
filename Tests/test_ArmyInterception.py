import random
import time

import logbook

import SearchUtils
from ArmyAnalyzer import ArmyAnalyzer
from Behavior.ArmyInterceptor import ArmyInterceptor, TARGET_CAP_VALUE
from BotModules.BotDefense import BotDefense
from BotModules.BotTimings import BotTimings
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from Tests.TestBase import TestBase
from base.client.map import MapBase
from bot_ek0x45 import EklipZBot


class ArmyInterceptionTests(TestBase):
    USE_V2_INTERCEPTION: bool = True

    def __init__(self, methodName: str = ...):
        super().__init__(methodName)
        self.use_v2_interception = ArmyInterceptionTests.USE_V2_INTERCEPTION

    # test_should_recognize_to_either_split_or_delay
    # test_should_recognize_multi_threat_and_intercept_at_choke__prevent_right_and_up
    # test_should_not_wastefully_intercept_early_in_the_round
    # test_should_split_to_deal_with_incoming_army_dance
    # test_should_split_or_delay_when_appropriate
    # test_should_split_when_necessary_to_defend_multiple_targets
    # test_should_wait_a_move_to_guarantee_no_bypass
    # test_should_complete_intercept_one_tile_away
    # test_should_intercept__not_defend_when_at_right_angles_to_inbound_threat
    # test_should_intercept_army_that_is_one_tile_kill_and_city_threat_lol__unit_test

    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2, clearCurPath: bool = True) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_intercept_data = True
        bot.info_render_board_analysis_choke_widths = True
        bot.info_render_intergeneral_analysis_chokes = True
        bot.info_render_army_emergence_values = False
        bot.army_interceptor.log_debug = True
        bot.army_interceptor.log_eval_debug = True
        bot.army_interceptor.use_v2_interception = self.use_v2_interception
        if clearCurPath:
            bot.curPath = None

        return bot

    def test_should_intercept_army_that_is_one_tile_kill_and_city_threat_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        for i in range(6):
            mapFile = 'GameContinuationEntries/should_see_city_as_forward_from_central_point___HgAyaVTVa---1--307.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 307, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=307)
            rawMap.GetTile(7, 14).lastMovedTurn = map.turn - 1

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, 'None')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)
            playerMap.GetTile(7, 14).lastMovedTurn = map.turn - 1
            army = bot.get_army_at_x_y(7, 14)
            army.last_moved_turn = map.turn - 1

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
            self.assertIsNone(winner)

            self.assertEqual(general.player, playerMap.GetTile(7, 14).player)

    def test_should_intercept_army_that_is_one_tile_kill_and_city_threat_lol__unit_test(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_see_city_as_forward_from_central_point___HgAyaVTVa---1--307.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 307, fill_out_tiles=True)
        enTile = map.GetTile(7, 14)

        plan = self.get_interception_plan(map, general, enemyGeneral, enTile=enTile)
        self.assertIsNotNone(plan)
        self.assertIsNotNone(plan.common_intercept_chokes)

        if debugMode:
            self.render_intercept_plan(map, plan)

        value, turns, bestOpt = self.get_best_intercept_option_path_values(plan)
        self.assertEqual(1, bestOpt.length)
        self.assertEqual(enTile, bestOpt.tail.tile)

    def test_should_continue_to_intercept_army__unit_test_should_not_value_pointless_intercepts(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_value_pointless_intercepts___Human.exe-TEST__bee0a7ef-ea4e-4234-aba2-4d8c5384d938---0--141.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 141, fill_out_tiles=True)

        plan = self.get_interception_plan(map, general, enemyGeneral)
        opt = self.get_best_intercept_option_path_values(plan)

        if debugMode:
            self.render_intercept_plan(map, plan)

    def test_should_continue_to_intercept_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_intercept_army___HO8rgeNt7---0--140.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,8->7,8->7,12->8,12->8,10')
        bot = self.get_debug_render_bot(simHost, general.player, clearCurPath=False)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)
        # sometimes we're winning, sometimes we're equal because depending how the threat risk is calculated the best move may be to delay to prevent enemy army crossing back up
        self.assertTileDifferentialGreaterThan(-1, simHost)

    def test_should_just_cap_tiles_when_inbound_army_isnt_kill_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        """
        at the start of that round I'm up 4 lands, at the end of the round I'm up 24 and it's because of these wasted moves

        proper response is probably take 50-100 troops and try to spend every move capturing my land

        so going bottom left is probably best

        or even take this 17 and 28 and take all the 2s here (turn 336)
        """
        mapFile = 'GameContinuationEntries/should_just_cap_tiles_when_inbound_army_isnt_kill_threat___50vyo-z9H---1--671.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 671, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=671)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,7->7,7->7,9->9,9->9,12->16,12->16,11->12,11->12,10->14,10  5,17->6,17  1,15->2,15  7,6->6,6  11,7->10,7  9,6->9,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        tileDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=29)
        self.assertIsNone(winner)

        finalTileDiff = self.get_tile_differential(simHost)
        self.assertGreater(finalTileDiff - tileDiff, -8)

    def test_should_prevent_run_around_general__stop_multi_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for enPath, genPathFollowUp in [
            ('8,8->7,8->7,10->6,10->6,12->3,12->3,13->4,13->4,16', None),
            ('8,8->5,8->5,9->3,9->3,10->1,10->1,7->2,7->2,5', '5,7->5,9'),
            ('8,8->6,8->6,4->2,4->2,7', '5,7->6,7->6,6'),
            ('8,8->5,8->5,12->3,12->3,13->4,13->4,16', '5,7->5,9'),
        ]:
            with self.subTest(enPath=enPath):
                mapFile = 'GameContinuationEntries/should_prevent_run_around_general___qiPZUGWpC---1--135.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 135, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=135)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                # TODO what the bot SHOULD do, uncomment to see
                # if genPathFollowUp:
                #     simHost.queue_player_moves_str(general.player, '3,7->5,7  5,9->5,8')
                #     simHost.queue_player_moves_str(general.player, genPathFollowUp)

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=15)
                self.assertIsNone(winner)

                self.assertTileDifferentialGreaterThan(-1, simHost, 'should not have allowed opp free reign :(')

    def test_should_prevent_run_around_general__correctly_analyze_intercept_value_addons(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_correctly_analyze_intercept_values___Human.exe-TEST__3c8fbffc-3762-4a68-a059-27bf06366d28---1--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)

        # rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        plan = self.get_interception_plan(map, general, enemyGeneral) #, additionalPath='7,9->7,10->6,10->6,11->5,11->5,9')

        # if debugMode:
        #     self.render_intercept_plan(map, plan)

        val, turns, bestOpt = self.get_best_intercept_option_path_values(plan)

        self.assertEqual(general, bestOpt.start.tile)

    def test_should_intercept_with_large_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_with_large_tile___qWwqozFbe---1--138.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 138, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=138)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,9->9,9z->7,9  10,9->10,11  12,9->14,9->14,12  7,9->7,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(1, simHost)

    def test_should_intercept_with_large_tile__unit_test(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_with_large_tile___qWwqozFbe---1--138.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 138, fill_out_tiles=True)

        # enTile = map.GetTile(12, 9)
        enTile = map.GetTile(10, 9)

        self.begin_capturing_logging()
        analysis = ArmyAnalyzer(map, map.GetTile(10, 14), enTile)
        # if debugMode:
        #     self.render_army_analyzer(map, analysis)

        plan = self.get_interception_plan(map, general, enemyGeneral, enTile=enTile)
        # plan = self.get_interception_plan(map, general, enemyGeneral, enTile=enTile)

        if debugMode:
            self.render_intercept_plan(map, plan)

        path, value, turnsUsed = self.get_interceptor_path_by_coords(plan, 10, 13, 10, 15)
        if path is not None:
            self.assertLess(value, 2, "should not have found a path just heading back to general")
        path, value, turnsUsed = self.get_interceptor_path_by_coords(plan, 10, 11, 10, 14)
        if path is not None:
            self.assertLess(value, 2, "should not have found a path just heading back to general")
        path, value, turnsUsed = self.get_interceptor_path_by_coords(plan, 10, 10, 10, 14)
        if path is not None:
            self.assertLess(value, 2, "should not have found a path just heading back to general")

        val, turns, bestPath = self.get_best_intercept_option_path_values(plan)
        self.assertLess(bestPath.tail.tile.y, 12)

    def test_should_intercept_at_inbound_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_opp_to_walk_all_over_territory___Hn8ec1Na9---0--283.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 283, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=283)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,11->1,11->1,8->2,8->2,7->4,7->4,6->5,6->5,3->6,3->6,2->5,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_board_analysis_choke_widths = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        chokeTile = playerMap.GetTile(2, 7)
        self.assertEqual(general.player, chokeTile.player)
        self.assertGreater(chokeTile.army, 19, "should have met the army at the choke")

    def test_should_not_allow_opp_to_walk_all_over_territory(self):
        for enPath in [
            '4,11->1,11->1,8->2,8->2,7->4,7->4,6->5,6->5,3->6,3->6,2->5,2',
            '4,11->1,11->1,8->6,8->6,7->5,7z->4,7->4,6->5,6->5,3->6,3->6,2->5,2',
        ]:
            with self.subTest(enPath=enPath):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_not_allow_opp_to_walk_all_over_territory___Hn8ec1Na9---0--283.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 283, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=283)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                bot = self.get_debug_render_bot(simHost, general.player)
                bot.info_render_board_analysis_choke_widths = True
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
                self.assertIsNone(winner)

                self.assertGreater(self.get_tile_differential(simHost), 0, "should have intercepted and then caught up on tiles")

    def test_should_only_intercept_threats_that_are_moving_the_correct_direction(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_only_intercept_threats_that_are_moving_the_correct_direction___ej-YIq-8I---1--223.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 223, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=223)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_intercept_not_loop(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_not_loop___s7T8wCUyU---1--404.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 404, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=404)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        city = playerMap.GetTile(7, 11)
        self.assertEqual(general.player, city.player)

    def test_should_intercept_inbound_army_on_edge_when_would_have_10_recapture_turns(self):
        for enPath in [
            '8,5->8,4->9,4->9,3->14,3->14,2',
            '8,5->8,6->14,6',
            '8,5->8,6->9,6->9,3->11,3->11,4'
        ]:
            with self.subTest(enPath=enPath):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_intercept_inbound_army_on_edge_when_would_have_10_recapture_turns___l7Y-HnzES---0--181.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 181, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, 6, 16)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=181)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '4,8->4,6->6,6->6,5->8,5')
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=19)
                self.assertIsNone(winner)

                self.assertGreater(self.get_tile_differential(simHost), 10)

    def test_should_recognize_multi_threat_and_intercept_at_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_multi_threat_and_intercept_at_choke___Human.exe-TEST__efebcb16-d770-4d80-ac54-b9c37c8e7bea---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)
        map.GetTile(1, 8).army = 1
        map.GetTile(1, 8).player = 0
        map.GetTile(1, 9).army = 75
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=289)
        rawMap.GetTile(1, 8).army = 1
        rawMap.GetTile(1, 8).player = 0
        rawMap.GetTile(1, 9).army = 75

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '1,9->1,8->2,8->2,7')
        # simHost.queue_player_moves_str(general.player, '2,5->2,8') # proof

        bot = self.get_debug_render_bot(simHost, general.player)
        bot.targetingArmy = bot.get_army_at_x_y(1, 9)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        self.assertEqual(playerMap.GetTile(2, 7).player, general.player)

    def test_should_recognize_multi_threat_and_intercept_at_choke__correctly_values_intercept_from_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_multi_threat_and_intercept_at_choke___Human.exe-TEST__efebcb16-d770-4d80-ac54-b9c37c8e7bea---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)
        map.GetTile(1, 8).army = 1
        map.GetTile(1, 8).player = 0
        map.GetTile(1, 9).army = 75

        interception = self.get_interception_plan(map, general, enemyGeneral, additionalPath='1,9->1,8->6,8')

        if debugMode:
            self.render_intercept_plan(map, interception)

        path, val, turns = self.get_interceptor_path_by_coords(interception, 2, 5, 2, 8)

        self.assertEqual(1, interception.common_intercept_chokes[map.GetTile(2, 7)].max_extra_moves_to_capture, 'all routes can be intercepted in one extra move from this point')
        self.assertIsNotNone(path)
        self.assertEqual(11, turns, 'max value per turn should be the full turns')
        # the raw econ differential from this play is +14 econ (-9 -> +5) however it prevents a huge amount of enemy damage as well, so should be calculated as blocking 20 additional econ damage from opponent
        # 14 + 20 should be a value of 36
        self.assertEqual(34, val, 'prevents 20 enemy damage and also recaptures 14 econ worth of tiles')
        # TODO CONTINUE

    def test_should_recognize_multi_threat_and_intercept_at_choke__prevent_right_and_up(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_multi_threat_and_intercept_at_choke___Human.exe-TEST__efebcb16-d770-4d80-ac54-b9c37c8e7bea---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=289)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '1,8->6,8->6,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertEqual(playerMap.GetTile(6, 7).player, general.player)
        self.assertEqual(playerMap.GetTile(6, 6).player, general.player)

    def test_should_recognize_multi_threat_and_intercept_at_choke__unit_test_does_not_value_incoming_collisions_that_dont_prevent_caps_to_round_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_multi_threat_and_intercept_at_choke___Human.exe-TEST__efebcb16-d770-4d80-ac54-b9c37c8e7bea---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)

        interception = self.get_interception_plan(map, general, enemyGeneral)

        if debugMode:
            self.render_intercept_plan(map, interception)

        path, val, turns = self.get_interceptor_path_by_coords(interception, 0, 8, 1, 8)

        if path is not None:  # not even finding this as an intercept is also valid, so only fail if it is found AND its value isn't 0
            self.assertEqual(0, val, 'does not prevent enemy from recapturing till end of cycle so slamming a 3 into the tile does nothing this cycle.')

        path, val, turns = self.get_interceptor_path_by_coords(interception, 2, 5, 2, 7)
        self.assertIsNotNone(path)
        self.assertEqual(11, turns, 'max value per turn should be the full turns')
        self.assertEqual(18, val, 'prevents enemy damage and also recaptures')

    def test_should_recognize_multi_threat_and_cannot_fully_intercept_at_choke__unit_recognizes_can_only_block_along_bottom_if_goes_right(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_multi_threat_and_intercept_at_choke___Human.exe-TEST__efebcb16-d770-4d80-ac54-b9c37c8e7bea---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)

        interception = self.get_interception_plan(map, general, enemyGeneral)

        if debugMode:
            self.render_intercept_plan(map, interception)

        path, val, turns = self.get_interceptor_path_by_coords(interception, 0, 8, 1, 8)

        if path is not None:  # not even finding this as an intercept is also valid, so only fail if it is found AND its value isn't 0
            self.assertEqual(0, val, 'does not prevent enemy from recapturing till end of cycle so slamming a 3 into the tile does nothing this cycle.')

        path, val, turns = self.get_interceptor_path_by_coords(interception, 2, 5, 2, 7)
        self.assertIsNotNone(path)
        self.assertEqual(11, turns, 'max value per turn should be the full turns')
        self.assertEqual(18, val, 'prevents enemy damage and also recaptures')

    def test_should_defend_forward_city_against_incoming_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        mapFile = 'GameContinuationEntries/should_defend_forward_city_against_incoming_threat___SejdBT5Vp---1--370.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 370, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=370)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,4->11,6->6,6->6,8->4,8->4,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        city = playerMap.GetTile(4, 9)

        self.begin_capturing_logging()
        simHost.run_between_turns(lambda: self.assertEqual(general.player, city.player, 'should never lose control of the city.'))
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

    def test_should_kill_point_blank_army_lul(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_point_blank_army_lul___ffrBNaR9l---0--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=133)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,6->7,7->7,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertEqual(general.player, playerMap.GetTile(7, 7).player)

    def test_should_recognize_diverging_path_around_mountain_as_non_intercept_chokes(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_point_blank_army_lul___ffrBNaR9l---0--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=False)

        # map.GetTile(6, 7).isMountain = False
        # map.update_reachable()

        analysis = ArmyAnalyzer(map, map.GetTile(5, 17), map.GetTile(7, 6))
        analysis.scan()
        if debugMode:
            self.render_army_analyzer(map, analysis)
        interceptWidth = analysis.interceptChokes.get(map.GetTile(6, 6), None)
        # self.assertEqual(4, interceptWidth)

        interception = self.get_interception_plan(map, general, enemyGeneral)

        # if debugMode:
        #     self.render_intercept_plan(map, interception)

        value, turns, bestPath = self.get_best_intercept_option_path_values(interception)
        self.assertEqual(6, bestPath.start.tile.x)
        self.assertEqual(6, bestPath.start.tile.y)

        path, val, turns = self.get_interceptor_path_by_coords(interception, 6, 6, 7, 6)
        self.assertIsNotNone(path)

        self.assert_no_intercept_option_by_coords(interception, 5, 6, 7, 6)

        self.assertNotInterceptChoke(interception, map, 6, 6)
        self.assertNotInterceptChoke(interception, map, 7, 7)

    def test_should_not_blow_up(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_blow_up___U7l4Nbv2D---1--124.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 124, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=124)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_return_to_save_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_return_to_save_general___DiPqVAsND---0--282.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 283, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=283)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,7->1,7->1,8')
        # simHost.queue_player_moves_str(general.player, '4,9->1,9->1,8')  # saves
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

    def test_should_not_chase_when_gets_self_killed(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_chase_when_gets_self_killed___DiPqVAsND---0--281.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 281, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=281)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,8->4,7->1,7->1,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_one_move_intercept_to_prevent_expansion_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_one_move_intercept_to_prevent_expansion_threat___DiPqVAsND---0--280.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 280, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=280)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,9->4,7->1,7->1,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertEqual(general.player, playerMap.GetTile(4, 7).player)

    def test_should_intercept_large_incoming_at_choke_even_with_not_quite_enough__unit_test(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_intercept_large_incoming_at_choke_even_with_not_quite_enough___DiPqVAsND---0--273.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 273, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=False, turn=273)

        plan = self.get_interception_plan(rawMap, general, enemyGeneral)
        self.assertEqual(2, len(plan.threats))

        self.assertNotEqual(0, len(plan.intercept_options))
        if debugMode:
            self.render_intercept_plan(rawMap, plan)

        paths = SearchUtils.where(plan.intercept_options.values(), lambda p: p.path.start.tile.x == 3 and p.path.start.tile.y == 9 and p.path.tail.tile.x == 7 and p.path.tail.tile.y == 9)
        self.assertEqual(1, len(paths))

    def test_should_intercept_large_incoming_at_choke_even_with_not_quite_enough(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_large_incoming_at_choke_even_with_not_quite_enough___DiPqVAsND---0--273.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 273, fill_out_tiles=True)
        enemyGeneral.army = 20

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=273)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,10->7,10->7,9->5,9->5,3->2,3->2,8->1,8  12,7->12,8  8,12->7,12  8,4->8,2->6,2')
        # simHost.queue_player_moves_str(general.player, '4,4->5,4  3,9->6,9')  # proof this is doable

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost), 20, "should not have lost a ton of econ by letting enemy walk around")

    def test_should_block_to_the_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_block_to_the_left__ideally_with_move_half___xv-dhECnq---0--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,8->13,8->13,14->12,14->12,16')
        # simHost.queue_player_moves_str(general.player, '15,9->14,9z->13,9')  # proof this works
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        tile = playerMap.GetTile(13, 12)
        self.assertEqual(general.player, tile.player)

        self.assertEqual(6, self.get_tile_differential(simHost), "should have spent 2 turns blocking with a move-half, then spent the rest of the time capturing")

    def test_should_not_intercept_when_more_economic_to_just_keep_expanding__unit_test(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_gracefully_handle_deviating_en_expansion_path___YuXhnQtCE---1--142.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 142, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=False, turn=142)
        self.reset_general(rawMap, enemyGeneral)

        plan = self.get_interception_plan(rawMap, general, enemyGeneral)

        if debugMode:
            self.render_intercept_plan(rawMap, plan)

        # self.assertEqual(3, len(plan.threats), "only econ threat")

        bestVal, bestTurns, bestPath = self.get_best_intercept_option_path_values(plan)
        self.assertLess(bestVal, 7, "should not overvalue any of these intercepts")
        self.assertLess(bestVal/bestTurns, 0.5, 'should not think any of these have great value per turn.')

        self.assertEqual(map.GetTile(9, 8), bestPath.tail.tile)

    def test_should_not_intercept_when_more_economic_to_just_keep_expanding(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gracefully_handle_deviating_en_expansion_path___YuXhnQtCE---1--142.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 142, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=142)
        self.reset_general(rawMap, enemyGeneral)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,8->13,8->13,9->12,9->12,8->11,8')
        # proof
        # simHost.queue_player_moves_str(general.player, '6,6->6,5->15,5')  # THIS gets 20
        # BAD simHost.queue_player_moves_str(general.player, '6,6->6,8->13,8')  # THIS only gets 15
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(19, simHost)

    def test_should_not_override_defense_with_intercept_for_wrong_army_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_override_defense_with_intercept_for_wrong_army_lol___ObO-Yfd3_---0--629.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 629, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=629)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,6->8,6->8,3->7,3->7,2->4,2->4,3')
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        army = bot.get_army_at_x_y(19, 12)
        army.expectedPaths.append(Path.from_string(rawMap, '19,12->17,12->17,10->15,10->15,11->12,11->12,10->11,10->11,8->8,8->8,5->7,5->7,4->6,4->6,2->4,2->4,3'))
        army.expectedPaths.append(Path.from_string(rawMap, '19,12->17,12->17,7->16,7->16,6->14,6->14,4->13,4->13,2->12,2->12,1->6,1'))
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

    def test_should_not_override_defense_with_intercept_for_wrong_army_lol__longer(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_override_defense_with_intercept_for_wrong_army_lol___ObO-Yfd3_---0--624.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 624, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=624)

        self.enable_search_time_limits_and_disable_debug_asserts()
        ArmyInterceptor.DEBUG_BYPASS_BAD_INTERCEPTIONS = True
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,10->11,6->10,6->8,6->8,3->7,3->7,2->4,2->4,3')
        simHost.queue_player_moves_str(general.player, '6,1->9,1')
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        army = bot.get_army_at_x_y(19, 12)
        army.expectedPaths.append(Path.from_string(bot._map, '19,12->17,12->17,10->15,10->15,11->12,11->12,10->11,10->11,8->8,8->8,5->7,5->7,4->6,4->6,2->4,2->4,3'))
        army.expectedPaths.append(Path.from_string(bot._map, '19,12->17,12->17,10->15,10->15,11->12,11->12,10->11,10->11,8->8,8->8,5->7,5->7,4->6,4->6,2->5,2->5,1->3,1->3,0->2,0'))
        army.expectedPaths.append(Path.from_string(bot._map, '19,12->17,12->17,7->16,7->16,6->14,6->14,4->13,4->13,2->12,2->12,1->6,1'))

        army2 = bot.get_army_at_x_y(11, 10)
        army2.expectedPaths.append(Path.from_string(bot._map, '11,10->11,6->10,6->8,6->8,3->7,3->7,2->6,2->6,1'))
        army2.expectedPaths.append(Path.from_string(bot._map, '11,10->11,6->10,6->8,6->8,3->7,3->7,2->4,2->4,3'))
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

    def test_should_not_use_defensive_intercept_tile_for_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_use_defensive_intercept_tile_for_expansion___cnRTRKwkJ---1--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,1->6,1->6,2->5,2->5,5->9,5->9,6->7,6->7,7->9,7->9,8->7,8->8,8->8,9->7,9->7,10->10,10->10,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=32)
        self.assertIsNone(winner)

    def test_should_not_take_longer_intercept_than_necessary_defense_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for shortenDist in [True, False]:
            with self.subTest(shortenDist=shortenDist):
                mapFile = 'GameContinuationEntries/should_not_take_longer_intercept_than_necessary_defense_moves___zBpkynBBC---1--301.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 301, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=301)

                if shortenDist:
                    map.GetTile(15, 7).army = 14
                    map.GetTile(14, 7).army = 1
                    rawMap.GetTile(15, 7).army = 14
                    rawMap.GetTile(14, 7).army = 1

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '15,6->17,6->17,7')
                simHost.queue_player_moves_str(general.player, '17,7->16,7')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
                self.assertIsNone(winner)

    def test_should_not_allow_runaround_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_runaround_kill___63AYBBRj4---1--241.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 241, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=241)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,12->13,10->15,10->15,14->16,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertIsNone(winner)

    def test_should_intercept_with_smaller_army_to_prevent_damage_by_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path in [
            '13,11->13,6',
            '13,11->14,11->14,7->13,7->13,6',
            '13,11->13,8->12,8z->11,8  13,8->14,8->14,6  11,8->11,6->9,6'
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_intercept_with_smaller_army_to_prevent_damage_by_end_of_round___vTeLLEJJk---1--80.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                simHost.sim.ignore_illegal_moves = True
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
                self.assertIsNone(winner)

                self.assertTileDifferentialGreaterThan(15, simHost)

    def test_should_not_dance_and_should_just_intercept_efficiently(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dance_and_should_just_intercept_efficiently___DJ8rbpd5----0--132.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 132, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=132)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,9->7,9->7,12->3,12->3,18')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-3, simHost)

    def test_should_not_intercept_armies_that_have_no_movement_choices_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_armies_that_have_no_movement_choices_left___zkv9Q0x9h---1--236.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 236, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=236)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,11->12,10  13,11->13,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertTileDifferentialGreaterThan(1, simHost)

    def test_should_not_intercept_armies_that_will_not_reach_the_intercept_point_due_to_low_value(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/temp___Human.exe-TEST__43e0c2b7-846d-438f-97f5-54c3edcef9b2---1--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # The first movement is NOT worth intercepting, the second one is.
        simHost.queue_player_moves_str(enemyGeneral.player, '14,12->14,10  9,11->8,11->8,12->7,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertTileDifferentialGreaterThan(7, simHost)

    def test_should_wait_a_move_to_guarantee_no_bypass(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_wait_a_move_to_guarantee_no_bypass___n5BQkg7y8---1--292.txtmap'

        for enPath in [
            '13,4->13,0->11,0->11,1->9,1',
            '13,4->13,3->15,3->15,4->18,4->18,1',
            '13,4->13,3->12,3->12,5->10,5->10,4',
        ]:
            with self.subTest(enPath=enPath):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 292, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=292)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
                self.assertIsNone(winner)
                self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_intercept_with_more_army_from_the_back_when_economic_to_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_from_the_back_when_economic_to_intercept___U9EewHKBf---1--135.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 135, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=135)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,15->7,15->7,14->3,14->3,16')
        #proof
        # simHost.queue_player_moves_str(general.player, '1,16->7,16->7,15')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)
        self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_split_when_necessary_to_defend_multiple_targets(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_when_necessary_to_defend_multiple_targets___qDek7SLak---0--588.txtmap'

        for includeEstimatedUpwardExpansion in [False, True]:
            for enPath in [
                '9,10->9,11z  9,10->6,10->6,11->3,11->3,14->4,14->4,13  9,11->9,13->11,13->11,14->13,14',
                '9,10->9,11z  9,10->6,10->6,11->3,11->3,14->4,14->4,13  9,11->9,12->7,12->7,14->8,14->8,15',
                '9,10->9,11z  9,11->9,12->7,12  9,10->6,10->6,9->5,9',  # So ideally here, we should split from 7,12->8,12 so we can immediately run up and intercept the other 70 with the 7,12 after capping the 8,12
                '9,10->9,11z  9,11->9,12->7,12  9,10->6,10->6,11->3,11->3,14->4,14->4,13  7,12->7,14->8,14->8,15',
            ]:
                with self.subTest(enPath=enPath, includeEstimatedUpwardExpansion=includeEstimatedUpwardExpansion):
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 588, fill_out_tiles=True)

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=588)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    playerMap.players[enemyGeneral.player].last_move = (playerMap.GetTile(10, 10), playerMap.GetTile(9, 10), False)

                    if includeEstimatedUpwardExpansion:
                        army = bot.armyTracker.armies[playerMap.GetTile(9, 10)]
                        path = Path.from_string(playerMap, '9,10->6,10->6,9->5,9->5,3')
                        path.calculate_value(forPlayer=enemyGeneral.player, teams=MapBase.get_teams_array(playerMap))
                        army.expectedPaths.append(path)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=15)
                    self.assertIsNone(winner)

                    city1 = playerMap.GetTile(4, 13)
                    city2 = playerMap.GetTile(3, 14)

                    self.assertOwned(general.player, city1)
                    self.assertOwned(general.player, city2)
                    self.assertTileDifferentialGreaterThan(0, simHost)

    def test_should_split_when_chasing_threat_around_obstacle(self):
        for i in range(4):
            debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
            mapFile = 'GameContinuationEntries/should_split_when_chasing_threat_around_obstacle___67Nv7tPW1---0--205.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 205, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=205)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, 'None')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
            self.assertIsNone(winner)

            self.assertNoRepetition(simHost)

            enTile = playerMap.GetTile(8, 18)

            if enTile.player != general.player:
                self.assertLess(enTile.army, 5)

    def test_should_split_and_cap_1s(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_and_cap_1s___qiPZUGWpC---1--141.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 141, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=141)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,9->3,10->1,10->1,7->2,7->2,5')
        # simHost.queue_player_moves_str(general.player, '4,7->5,7z->5,8->8,8  4,7->3,7->2,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-3, simHost, 'should split and cap up the line of 1s while defending at home with the split, uncomment general moves above for proof')

    def test_should_block_to_the_left__with_move_half(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_block_to_the_left__ideally_with_move_half___xv-dhECnq---0--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,8->13,8->13,14->12,14->12,16')
        #proof
        # simHost.queue_player_moves_str(general.player, '15,9->14,9z->13,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        tile = playerMap.GetTile(13, 9)
        self.assertLess(tile.army, 4)
        self.assertGreater(playerMap.GetTile(15, 9).army, 35, "should have move-halfed")

    def test_should_not_pull_back_away_from_the_threat_as_good_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_pull_back_away_from_the_threat_as_good_intercept___ldLYpAkcK---1--282.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 282, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=282)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.enable_intercept_bypass_bad_plans()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,12->0,12->0,15->2,15->2,16')
        simHost.sim.ignore_illegal_moves = True
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        playerMap.players[enemyGeneral.player].last_move = (playerMap.GetTile(6, 12), playerMap.GetTile(5, 12), False)
        bot.targetingArmy = bot.get_army_at_x_y(5, 12)

        # TODO we have already zoned out the incoming army, we don't even need to move our 2,12 tile. We can go capture tiles up top or pull 2's forward, he's 5 captures behind and we can capture a bunch of his if he runs backwards

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(13, simHost)

    def test_should_conserve_split_army_to_deal_with_second_army_on_future_intercept_turns(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_conserve_split_army_to_deal_with_second_army_on_future_intercept_turns___v4bLm-KNg---1--413.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 413, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=413)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_conserve_split_army_to_deal_with_second_army_on_future_intercept_turns")

    def test_should_not_loop_on_intercepting_army_and_then_blocking_threat_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_intercepting_army_and_then_blocking_threat_choke___Q28x67dVy---1--307.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 307, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=307)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.enable_intercept_bypass_bad_plans()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertOwned(general.player, playerMap.GetTile(20, 14))

    def test_should_not_replace_good_expansion_with_mediocre_threat_interception_over_friendly_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_replace_good_expansion_with_mediocre_threat_interception_over_friendly_tiles___00lfFVqib---0--518.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 518, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=518)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,13->11,13')
        simHost.queue_player_moves_str(general.player, '8,10->9,10')
        # simHost.queue_player_moves_str(general.player, '9,10->9,11->11,11->11,13')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.enable_intercept_bypass_bad_plans()
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(0, simHost)

    def test_should_complete_city_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_city_capture___00lfFVqib---0--518.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 518, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=518)

        # TODO the value of a city recapture costs the opponent tile capture time, so we should be including these city captures in our expansion planning with an econ value that incorporates the wasted time the opponent will use retaking the city.

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,13->11,13->11,12')
        simHost.queue_player_moves_str(general.player, '8,10->9,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        self.enable_intercept_bypass_bad_plans()

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertOwned(general.player, playerMap.GetTile(9,9))

    def test_should_assume_army_can_cap_tiles_away_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_assume_army_can_cap_tiles_away_from_general___O1krwTOki---1--134.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,9->9,10->6,10->6,9->5,9->5,10->4,10->3,10->3,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

        self.skipTest('no asserts yet, bot does dumb shit wobbling back and forth')

    def test_should_not_move_half_and_should_intercept_immediately_with_28(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_move_half_and_should_intercept_immediately_with_28___WZVDyXad_---0--140.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,15->11,16->16,16->16,10')
        simHost.queue_player_moves_str(general.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(6, simHost)

    def test_should_fucking_kill_army_not_dick_around_around_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fucking_kill_army_not_dick_around_around_it___LydKWJfxA---0--136.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,8->15,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        self.assertLess(playerMap.GetTile(15, 5).army, 5)

    def test_should_intercept_obvious_fog_movement(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '6,5->7,5->7,3->8,3->8,2->10,2->10,3->15,3->15,4->12,4->12,5->13,5->13,6->12,6',
            '6,5->7,5->7,3->8,3->8,2->10,2->10,3->15,3->15,7',
            '6,5->7,5->7,3->8,3->8,2->10,2->10,3->15,3->15,4->16,4->16,6',
            '6,5->7,5->7,3->8,3->8,2->10,2->10,3->12,3->12,11'
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_intercept_obvious_fog_movement___9x448BP0N---1--130.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 129, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)
                rawMap.GetTile(6, 5).army = 1

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
                self.assertIsNone(winner)
                self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_defend_effectively_when_not_safe_to_dive(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path, minTileDiff in [
            ('7,10->7,11->9,11->9,12->15,12->15,7', -4),
            ('7,10->7,11->10,11->10,10->15,10->15,7', -1),
        ]:
            with self.subTest(minTileDiff = minTileDiff, path=path):
                mapFile = 'GameContinuationEntries/should_dive_when_enemy_takes_long_path___9x448BP0N---1--242.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 242, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, 0, 2)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=242)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                simHost.sim.ignore_illegal_moves = True
                simHost.queue_player_moves_str(general.player, '9,7->9,8')  # bypass the king kill dive that messes up the test
                #proof
                # simHost.queue_player_moves_str(general.player, '9,8->9,9->10,9->10,10')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
                self.assertIsNone(winner)

                self.assertTileDifferentialGreaterThan(minTileDiff, simHost)

    def test_should_intercept_with_more_army_when_far_intercept_and_lots_of_round_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_just_let_en_army_run_rampant___H7BosNYKZ---0--232.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 232, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=232)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,12->9,8->8,8->8,7->7,7->7,5->6,5->6,7->7,7->7,9  7,10->7,9  11,7->11,8->10,8')
        #proof
        # simHost.queue_player_moves_str(general.player, '2,6->2,5->4,5->4,7->6,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.sim.ignore_illegal_moves = True
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertIsNone(winner)
        self.assertTileDifferentialGreaterThan(2, simHost)

    def test_should_split_to_deal_with_incoming_army_dance(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_to_deal_with_incoming_army_dance___JFUcRsunT---0--130.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 130, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=130)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,10->11,11->13,11->13,12->14,12->14,15->13,15->13,17->13,15->12,15->12,14->8,14->8,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

    def test_should_not_threat_killer_move_on_diagonals(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '9,10->9,15',
            '9,10->10,10->10,11->11,11->11,12',
            '9,10->9,11->6,11',
            '9,10->9,11->11,11->11,12',
            '9,10->10,10->10,9->11,9->11,8',
            '9,11->8,11->8,13->7,13',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_not_threat_killer_move_on_diagonals___wMQvr_kVV---1--386.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 386, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=386)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertIsNone(winner)
                self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_intercept_all_path_combinations_when_possible(self):
        # TODO this is bad
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        mapFile = 'GameContinuationEntries/should_not_threat_killer_move_on_diagonals___wMQvr_kVV---1--386.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 386, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=386)

        # moving up immediately is the ONLY move that prevents all damage

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(enemyGeneral.player, path)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.armyTracker.armies[playerMap.GetTile(9, 10)].expectedPaths.insert(0, Path.from_string(playerMap, '9,10->10,10->10,9->11,9->11,8'))

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        self.assertGreater(playerMap.GetTile(10, 11).army, 80)

    def test_should_full_intercept_all_options(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # TODO this ones pretty fucked
        for path in [
            '9,10->10,10->10,11->11,11->11,12',
            '9,10->9,15',
            '9,10->9,11->6,11',
            '9,10->9,11->11,11->11,12',
            '9,10->10,10->10,9->11,9->11,8',
            '9,11->8,11->8,13->7,13',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_not_threat_killer_move_on_diagonals___wMQvr_kVV---1--386.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 386, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=386)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)
                bot.armyTracker.armies[playerMap.GetTile(9, 10)].expectedPaths.insert(0, Path.from_string(playerMap, '9,10->10,10->10,9->11,9->11,8'))

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertIsNone(winner)
                self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_not_threat_killer_move_on_diagonal(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_threat_killer_move_on_diagonal___wMQvr_kVV---1--387.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 387, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=387)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,11->9,15')
        #proof
        # simHost.queue_player_moves_str(general.player, '6,9->6,8  10,12->9,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)
        self.assertTileDifferentialGreaterThan(8, simHost)

    def test_should_not_override_defense_with_unsafe_intercept_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path in [
            '17,22->19,22->19,23',
            '17,22->18,22->18,23->19,23'
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_not_override_defense_with_unsafe_intercept_move___C4qYKAsOi---1--233.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 233, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=233)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertFalse(playerMap.players[playerMap.player_index].dead)

    def test_should_not_do_infinite_intercepts_costing_tons_of_time(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_do_infinite_intercepts_costing_tons_of_time___qg3nAW1cN---1--708.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 708, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=708)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()

        # if debugMode:
        #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        #     self.assertIsNone(winner)

        start = time.perf_counter()
        ArmyAnalyzer.reset_times()
        with bot.perf_timer.begin_move(map.turn):
            BotDefense.build_intercept_plans(bot)
            done = time.perf_counter() - start
        timings = '\r\n'.join(bot.perf_timer.current_move.get_events_organized_longest_to_shortest(25))
        ArmyAnalyzer.dump_times()
        self.assertLess(done, 0.04, f'should spent no more than 40ms on intercepts, \r\n{timings}')

    def test_should_intercept_one_late_at_midpoint_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_one_late_at_midpoint_choke___Human.exe-TEST__7548ab1f-0519-41ce-a83c-785a43ba5915---0--289.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 289, fill_out_tiles=True)

        enTile = map.GetTile(1, 9)

        plan = self.get_interception_plan(map, general, enemyGeneral, enTile=enTile)

        # if debugMode:
        #     self.render_intercept_plan(map, plan)

        value, turns, bestOpt = self.get_best_intercept_option_path_values(plan)
        self.assertEqual(1, bestOpt.length)
        self.assertEqual(map.GetTile(2, 6), bestOpt.start.next.tile)

    def test_should_not_take_literal_lifetimes_to_load_intercepts(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_literal_lifetimes_to_load_intercepts___nyeEPub4n---7--1165.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1165, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1165)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.army_interceptor.log_debug = False
        bot.flow_expander.log_debug = False
        bot.army_interceptor.log_eval_debug = False
        bot.tileIslandBuilder.desired_tile_island_size = 12
        bot.tileIslandBuilder.recalculate_tile_islands(bot.targetPlayerExpectedGeneralLocation)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_split_or_delay_when_appropriate(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for split in [True, False]:
            for enMove in ['9,7->7,7', '9,7->9,9']:
                with self.subTest(split=split, enMove=enMove):
                    mapFile = 'GameContinuationEntries/should_split_upwards_to_guarantee_damage_control___Human.exe-TEST__a0054186-be26-4c65-90be-ab546e3cc541---1--347.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 342, fill_out_tiles=True)

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=342)
                    if not split:
                        map.GetTile(8, 8).army -= 15
                        map.GetTile(7, 5).army += 15
                        rawMap.GetTile(8, 8).army -= 15
                        rawMap.GetTile(7, 5).army += 15

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    simHost.queue_player_moves_str(enemyGeneral.player, enMove)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
                    self.assertIsNone(winner)
                    firstMove = simHost.sim.moves_history[-2][general.player]
                    self.assertEqual(not split, firstMove is None or firstMove.source.coords != (8,8))

                    self.assertOwned(general.player, playerMap.GetTile(9, 9))
                    self.assertOwned(general.player, playerMap.GetTile(7, 7))
                    # if split:

    def test_should_split_to_defend_opponent_expansion_split(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_to_defend_opponent_expansion_split___ZusMFqFXI---1--184.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 184, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 7, 16)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=184)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,6->11,6->11,7->12,7  11,9->12,9->12,10->18,10->18,12')
        # proof
        # simHost.queue_player_moves_str(general.player, '14,7->14,8z->13,8->13,9->11,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-2, simHost)

    def test_should_not_expect_backwards_army_movement__should_intercept_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expect_backwards_army_movement__should_intercept_left___GHDkFXb1M---0--341.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 341, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=341)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,5->8,7->9,7->9,13->10,13->10,14->11,14->11,15->13,15->13,14->15,14->15,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)
        self.assertTileDifferentialGreaterThan(2, simHost)

    def test_should_not_wiggle_around_intercepting_army_when_should_just_cap_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_wiggle_around_intercepting_army_when_should_just_cap_tiles___LLuhlaLoz---1--354.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 354, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=354)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)
        self.assertEqual(41, playerMap.GetTile(12, 19).army, 'shouldnt realistically move this army around, it is preventing recapture by the enemy 41. We give him free tiles for 4 turns if we try to run 4 tiles away to capture other things, so that move would be net-8 econ or net -6 econ depending how you look at it.')

    def test_cannot_defend_general_with_general_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/cannot_defend_general_with_general_lol___MQaoriPuK---1--297.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 297, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=297)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '2,8->1,8->1,10')
        # simHost.queue_player_moves_str(enemyGeneral.player, '2,8->2,9->1,9->1,10')
        # simHost.queue_player_moves_str(general.player, '3,10->3,9->1,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_recognize_cannot_intercept_defense_on_final_choke_no_priority(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/cannot_defend_general_with_general_lol___MQaoriPuK---1--297.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 298, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=298)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '2,8->1,8->1,10')
        # simHost.queue_player_moves_str(enemyGeneral.player, '2,8->2,9->1,9->1,10')
        # simHost.queue_player_moves_str(general.player, '3,10->3,9->1,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        self.skipTest('no asserts yet since bot doesnt think it can even try a race here (even though it probably should)')

    def test_should_cap_tiles_not_draw_7_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path, minEcon in [
            ('14,7->13,7->13,4', 4),  # only 4 econ because we do have to waste a move to guarantee the intercept
            ('14,7->17,7->17,6->18,6', -2),
            ('None', 7),
            ('14,7->14,2', 7)
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_cap_tiles_not_draw_7_from_general___toc3VvzIE---1--390.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 395, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=395)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
                self.assertIsNone(winner)
                self.assertNoRepetition(simHost)

                self.assertTileDifferentialGreaterThan(minEcon, simHost)

    def test_should_not_fail_to_intercept_in_pretty_standard_border_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '12,10->14,10->14,9->17,9->17,10',
            '12,10->12,8->14,8->14,9->17,9',
            '12,10->12,8->14,8->14,3->15,3',
            '12,10->12,8->11,8->11,7->10,7->10,6->3,6',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_not_fail_to_intercept_in_pretty_standard_border_position___Mdzmdcjkq---0--290.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 290, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=290)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # simHost.queue_player_moves_str(general.player, '12,5->12,7')  # proof
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
                self.assertIsNone(winner)

                self.assertTileDifferentialGreaterThan(15, simHost)

    def test_should_not_wastefully_intercept_early_in_the_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_wastefully_intercept_early_in_the_round___sTDj-LVHp---1--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '0,4->0,6->3,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        playerMap = simHost.get_player_map(general.player)

        initCityCount = playerMap.players[playerMap.player_index].cityCount
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=28)
        self.assertIsNone(winner)

        if playerMap.players[playerMap.player_index].cityCount > initCityCount:
            # success, we took a city instead of intercepting or recapping, which is also fine
            return

        self.assertGreater(playerMap.GetTile(2, 10).army, 20)
        self.assertGreater(playerMap.GetTile(2, 9).army, 1)
        self.assertGreater(playerMap.GetTile(2, 8).army, 1)
        self.assertGreater(playerMap.GetTile(2, 7).army, 1)

    def test_should_close_distance_and_corner_army__not_leafdist_defense_gather(self):
        # TODO maybe after we get our good friend everything-knapsack working this should pass?
        #  basically we shouldn't chase this once it runs down but should recapture the cities instead
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_close_distance_and_corner_army,_not_leafdist_defense_gather___frt1n-JKy---1--491.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 491, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=491)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,5->12,5->12,7->17,7->17,6->19,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertOwned(general.player, playerMap.GetTile(18, 6))

    def test_should_not_override_defense_when_gets_self_killed(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_override_defense_when_gets_self_killed___4blcspk3P---1--612.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 612, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=612)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_override_defense_when_gets_self_killed")

    def test_should_definitely_intercept_when_nothing_good_to_do_with_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_definitely_intercept_when_nothing_good_to_do_with_army___ZQno-p1Xg---1--139.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 139, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=139)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,5->14,5->14,11->11,11->11,12->10,12')
        #proof
        # simHost.queue_player_moves_str(general.player, '12,14->12,11->14,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        rawMap.GetTile(13, 5).delta.fromTile = rawMap.GetTile(12, 5)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(-5, simHost, 'immediately moving to intercept yields -4 with recapture')

    def test_should_not_allow_runaround_to_kill_general(self):
        # TODO in theory we split backwards here, I think
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_runaround_to_kill_general___4bhqHLlOh---1--335.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 335, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=335)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,7->9,7->9,1->7,1')
        #proof
        # simHost.queue_player_moves_str(general.player, '6,6->7,6->7,5z->9,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(7, simHost, 'blocking quickly guarantees minimum of 7 econ, as well. Shouldnt let the army get to the damaging-defense point.')

    def test_should_intercept_before_split_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path, expectedEcon in [
            ('13,4->12,4->12,6->11,6->11,9->14,9', 15),
            ('12,4->12,6->11,6->9,6->9,7->9,8->6,8->6,7->5,7', 19),
            ('12,4->12,6->11,6->11,9->14,9', 19),
            ('12,4->12,6->11,6->11,7->9,7->9,8->6,8->6,7->5,7', 16),
            ('13,4->12,4->12,6->11,6->9,6->9,7->9,8->6,8->6,7->5,7', 11),
            ('13,4->12,4->12,6->11,6->11,7->9,7->9,8->6,8->6,7->5,7', 13),
        ]:
            with self.subTest(pathOpt=path):
                mapFile = 'GameContinuationEntries/should_intercept_before_split_choke___wCipq_zxN---0--339.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 339, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=339)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # proof
                # simHost.queue_player_moves_str(general.player, '11,11->11,7')
                # simHost.queue_player_moves_str(general.player, '11,11->11,10')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(expectedEcon, simHost)

    def test_should_intercept_before_split_choke__first_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for path, expectedEcon in [
            # ('13,4->12,4->12,6->11,6->11,9->14,9', 15),
            ('12,4->12,6->11,6->9,6->9,7->9,8->6,8->6,7->5,7', 19),
            # ('12,4->12,6->11,6->11,9->14,9', 19),
            # ('12,4->12,6->11,6->11,7->9,7->9,8->6,8->6,7->5,7', 16),
            # ('13,4->12,4->12,6->11,6->9,6->9,7->9,8->6,8->6,7->5,7', 11),
            # ('13,4->12,4->12,6->11,6->11,7->9,7->9,8->6,8->6,7->5,7', 13),
        ]:
            with self.subTest(pathOpt=path):
                mapFile = 'GameContinuationEntries/should_intercept_before_split_choke___wCipq_zxN---0--339.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 339, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=339)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # proof
                # simHost.queue_player_moves_str(general.player, '11,11->11,7')
                # simHost.queue_player_moves_str(general.player, '11,11->11,10')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                self.assertNoFriendliesKilled(map, general)
                self.assertLess(playerMap.At(11, 11).army, 2, 'should have used 11,11 to begin the intercept')

    def test_should_intercept_obvious_intercept_use_case(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '10,10->12,10->12,9->19,9',
            '10,10->12,10->12,8->19,8',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_intercept_obvious_intercept_use_case___wQ-7lZL7d---0--130.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 139, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=139)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=11)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(5, simHost)

    def test_should_split_to_avoid_repetition_behind_on_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_to_avoid_repetition_behind_on_tiles___w7yEMyu4x---1--189.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 189, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=189)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,10->7,10->7,9->7,10->7,9->7,10->7,9->7,10->7,9->7,10->7,9->7,10->7,9->7,10')
        # bot should NEVER have played these moves but, if it DOES play them, then it should play a split to stop the repetition
        simHost.queue_player_moves_str(general.player, '5,9->5,10->6,10')
        # proof
        # simHost.queue_player_moves_str(general.player, '6,10->6,9->7,9z')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.GetTile(8, 10), 'should have split and prevented repetition, and recaptured line')
        self.assertOwned(general.player, playerMap.GetTile(9, 10), 'should have split and prevented repetition, and recaptured line')

    def test_should_intercept_instead_of_eating_damage_on_late_attacks_after_defensive_gather_timing_increment(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_instead_of_eating_damage_on_late_attacks_after_defensive_gather_timing_increment___xBu7OEmps---1--185.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 185, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=185)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,6->9,5->12,5->12,4->15,4->15,3->17,3->17,2')
        #proof
        # simHost.queue_player_moves_str(general.player, '18,7->14,7->14,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(2, simHost, 'should have launched off general immediately to intercept to prevent damage')

    def test_shouldnt_intercept_wrong_army_or_whatever_the_fuck_its_doing_here(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_intercept_wrong_army_or_whatever_the_fuck_its_doing_here___G3AsU8h9C---0--286.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 286, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=286)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,4->8,2->3,2->3,3')
        simHost.queue_player_moves_str(general.player, '4,3->5,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

    def test_should_intercept__not_defend_when_at_right_angles_to_inbound_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '2,10->1,10->1,9->2,9->2,8->1,8->1,7->2,7->2,6->1,6->0,6->0,7',
            '2,10->1,10->1,9->4,9->4,7->2,7->2,8->1,8->1,7->0,7->0,3',
            '2,10->1,10->1,4',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_intercept__not_defend_when_at_right_angles_to_inbound_threat___NnpRYI6Jp---0--233.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 233, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=233)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(0, simHost)

    def test_should_delay_any_intercept_from_general_that_could_die__live(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '12,4->12,3->11,3',
            '12,4->11,4->11,3',
            '12,4->9,4',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_delay_any_intercept_from_general_that_could_die___INbO_bt38---0--342.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 342, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=342)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # proof
                # simHost.queue_player_moves_str(general.player, '11,3->11,4z')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertNoFriendliesKilled(map, general)

                self.assertOwned(general.player, playerMap.GetTile(9, 4))
                self.assertOwned(general.player, playerMap.GetTile(10, 4))

    def test_should_delay_any_intercept_from_general_that_could_die__live__end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '12,4->12,3->11,3',
            '12,4->11,4->11,3',
            '12,4->9,4',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_delay_any_intercept_from_general_that_could_die___INbO_bt38---0--342.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 342, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=342)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # proof split is better than delay (delay gets 19 in one scenario, but thats probably just misplay off general anyway so maybe doesn't matter in this case.
                # simHost.queue_player_moves_str(general.player, '11,3->11,4z')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(18, simHost)

    def test_should_not_intercept_when_does_not_block_any_damage_this_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_when_does_not_block_any_damage_this_round___lkkXgBKgj---0--195.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 195, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=195)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,13->5,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(71, playerMap.players[general.player].tileCount, 'should have capped a neutral tile every single move, since interception does nothing.')

    def test_should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(5):
            mapFile = 'GameContinuationEntries/should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps___CPBZGsHkn---1--284.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 284, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=284)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '11,5->12,5->12,8->17,8->17,6')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
            self.assertNoFriendliesKilled(map, general)

            self.assertTileDifferentialGreaterThan(20, simHost)
            debugMode = False

    def test_should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps__other(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(5):
            mapFile = 'GameContinuationEntries/should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps__other___CPBZGsHkn---1--134.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '16,5->16,7->14,7')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
            self.assertNoFriendliesKilled(map, general)

            self.assertTileDifferentialGreaterThan(10, simHost)
            debugMode = False

    def test_should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps__gen_adjacent(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(5):
            mapFile = 'GameContinuationEntries/should_intercept_threat_when_defense_moves_are_objectively_worse_and_int_caps__gen_adjacent___CPBZGsHkn---1--240.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 240, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=240)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '16,6->16,7->18,7->18,6->17,6')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
            self.assertNoFriendliesKilled(map, general)

            self.assertTileDifferentialGreaterThan(5, simHost)
            debugMode = False

    def test_should_complete_intercept_one_tile_away(self):
        for path in [
            '8,18->9,18->9,19',
            '8,18->8,19->9,19',
        ]:
            debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
            with self.subTest(path=path):
                for i in range(5):
                    mapFile = 'GameContinuationEntries/should_complete_intercept_one_tile_away___feiTt7n7t---5--765.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 765, fill_out_tiles=True)

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=765)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                    self.assertNoFriendliesKilled(map, general)
                    debugMode = False

                    tile = playerMap.GetTile(8, 18)
                    self.assertOwned(general.player, tile)

    def test_should_intercept_preventing_massive_damage(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for armyOffs in [0, -1, 1, -2, 2]:
            for turn in [136, 137]:
                doDebug = debugMode
                with self.subTest(armyOffs=armyOffs, turn=turn):
                    for i in range(5):
                        mapFile = 'GameContinuationEntries/should_intercept_preventing_massive_damage___TbmnknZ-M---1--136.txtmap'
                        map, general, enemyGeneral = self.load_map_and_generals(mapFile, turn, fill_out_tiles=True)

                        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=turn)
                        rawMap.GetTile(8, 16).army += armyOffs

                        self.enable_search_time_limits_and_disable_debug_asserts()
                        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                        simHost.queue_player_moves_str(enemyGeneral.player, '8,15->4,15->4,14->2,14->2,17')
                        bot = self.get_debug_render_bot(simHost, general.player)
                        playerMap = simHost.get_player_map(general.player)
                        self.begin_capturing_logging()
                        winner = simHost.run_sim(run_real_time=doDebug, turn_time=0.25, turns=2)
                        self.assertNoFriendliesKilled(map, general)
                        self.assertLess(playerMap.players[enemyGeneral.player].score, 45, 'shouldnt have let this army run rampant...')

                        doDebug = False

    def test_should_not_chase_around_obstacles_that_lead_to_death(self):
        for i in range(5):
            debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
            mapFile = 'GameContinuationEntries/should_intercept_preventing_massive_damage___TbmnknZ-M---1--136.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136, fill_out_tiles=True)

            rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

            self.enable_search_time_limits_and_disable_debug_asserts()
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
            simHost.queue_player_moves_str(enemyGeneral.player, '8,15->4,15->4,14->2,14->2,17')
            # make bot wait a turn to simulate the bad-chase scenario.
            simHost.queue_player_moves_str(general.player, 'None')
            bot = self.get_debug_render_bot(simHost, general.player)
            playerMap = simHost.get_player_map(general.player)

            self.begin_capturing_logging()
            winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
            self.assertNoFriendliesKilled(map, general)

    def test_should_always_defend_general__can_split_from_this_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_always_defend_general__can_split_from_this_position___Human.exe-TEST__2d81a8a8-1900-45b0-a579-614a6d2893eb---0--229.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 229, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=229)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '0,10->0,14')
        simHost.queue_player_moves_str(general.player, '0,12->1,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

    def test_should_recognize_to_either_split_or_delay(self):
        # TODO
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path, proof in [
            ('3,11->4,11->4,9', '2,10->3,10z  2,10->4,10'),
            ('3,11->0,11', '2,10->3,10z  2,10->2,11'),
            ('3,11->3,9->2,9', '2,10->3,10z  2,10->3,10'),
            ('3,11->3,12->1,12', '2,10->3,10z  2,10->2,12'),
            ('3,11->2,11->2,12->1,12', '2,10->3,10z  2,10->2,11'),
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_recognize_to_either_split_or_delay____vJ88k0wu---0--233.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 233, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=233)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                #proof
                # simHost.queue_player_moves_str(general.player, proof)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertNoFriendliesKilled(map, general)
                tiles = [
                    playerMap.GetTile(4, 9),
                    playerMap.GetTile(0, 11),
                    playerMap.GetTile(2, 9),
                    playerMap.GetTile(1, 12),
                    playerMap.GetTile(1, 12),
                ]
                for tile in tiles:
                    if tile.player == enemyGeneral.player:
                        self.assertLess(tile.army, 20)

    def test_should_intercept_attack_lmao(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # TODO this is bad. So the problem here is that we think pulling one extra army helps, dont know why though?
        for path in [
            '14,15->14,17->15,17',
            '14,15->14,17->12,17',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_intercept_attack_lmao___Hq7BF7XYj---1--76.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 76, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=76)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
                self.assertNoFriendliesKilled(map, general)

                self.assertOwnedXY(14, 17)
                self.assertOwnedXY(13, 17)


    def test_should_not_continually_dance_away_from_sitting_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_continually_dance_away_from_sitting_army___MZHNOW6MN---1--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        """
        @ 7,7

Checking tile 7,7 with depth 3  -  threatDistFromCommon 4 / min(maxDepth=10, turnsToIntercept=3)
skipping 7,8 to 7,7 because toEuclidDist 1.581 > euclidIntDist 0.707 (approxX 7.50, approxY 8.50)
ALLOWING 8,7 to 7,7 because toEuclidDist 1.581 < euclidIntDist 1.581 (approxX 7.50, approxY 8.50)
ALLOWING 8,8 to 8,7 because toEuclidDist 1.061 < euclidIntDist 0.791 (approxX 7.25, approxY 7.75)
ALLOWING 6,8 to 6,7 because toEuclidDist 1.458 < euclidIntDist 1.275 (approxX 7.25, approxY 7.75)
+Tile 8,8 from 8,7 at dist 2 is new max value: (30, 0, 30)
ALLOWING 8,9 to 8,8 because toEuclidDist 1.414 < euclidIntDist 2.236 (approxX 7.00, approxY 7.00)
ALLOWING 6,9 to 6,8 because toEuclidDist 1.414 < euclidIntDist 2.236 (approxX 7.00, approxY 7.00)
ALLOWING 7,8 to 6,8 because toEuclidDist 1.414 < euclidIntDist 1.000 (approxX 7.00, approxY 7.00)
@7,7 depth3 returned 1 paths.
  path len 2 -- [30a 2t] 8,8 -> 8,7 -> 7,7
We expect to intercept int7,7 29a -> enIntP7,8 16a after 3 turns with 12 left in cycle.
     bestCaseInterceptTurn 2, worstCaseInterceptTurn 2
_get_result_of_executing_paths_to_intercept_point [30a 2t] 8,8 -> 8,7 -> 7,7:
turnsLeft: 12
armyAccumulatedByInterceptPath: 29
bestCaseInterceptTurn: 2
------- wrong, worst case is 4. If 8,9 goes left, left, then we've wasted 2 turns and still need 2 more to cap.
worstCaseInterceptTurn: 2
------- wrong, you aren't actually intercepting here.
enInterceptPointPathNode: (prev:[7,9] me:[7,8] next:[7,7])
enPhysicalArmyAtTile: 16
    node 10,4  turnsLeft 15  enArmy -25  econValueBlocked 2.21  enLen 9
    node 9,4  turnsLeft 14  enArmy -23  econValueBlocked 4.42  enLen 8
    node 9,5  turnsLeft 13  enArmy -21  econValueBlocked 6.63  enLen 7
    node 9,6  turnsLeft 12  enArmy -19  econValueBlocked 8.84  enLen 6
    node 8,6  turnsLeft 11  enArmy -17  econValueBlocked 11.05  enLen 5
    node 8,7  turnsLeft 10  enArmy -15  econValueBlocked 13.260000000000002  enLen 4
------- clue
wtf broke somewhere other than the expected intercept spot? node.tile 7,7 vs enInterceptPointTile 7,8. enemyArmyLeftAtInterceptPointBeforeRemainingCapture -14
blocked 13.260000000000002 econ dmg, (29 army), at interceptDist 3, enemy army left at intercept -14. bestCaseInterceptTurn 2, worstCaseInterceptTurn 2: path [30a 2t] 8,8 -> 8,7 -> 7,7
interceptPointDist:3, addlTurns:1, effectiveDist:4, turnsUsed:11, blockedAmount:13.260000000000002, maxExtraMoves:1
setting bestInterceptTable[dist 2]:
  new  int 8,8@8,9->7,7: 11.05v/2t (5.53vt), re 8, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 3]:
  new  int 8,8@8,9->7,7: 13.26v/3t (4.42vt), re 7, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 4]:
  new  int 8,8@8,9->7,7: 15.47v/4t (3.87vt), re 6, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 5]:
  new  int 8,8@8,9->7,7: 17.68v/5t (3.54vt), re 5, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 6]:
  new  int 8,8@8,9->7,7: 19.89v/6t (3.31vt), re 4, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 7]:
  new  int 8,8@8,9->7,7: 22.10v/7t (3.16vt), re 3, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 8]:
  new  int 8,8@8,9->7,7: 24.31v/8t (3.04vt), re 2, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 9]:
  new  int 8,8@8,9->7,7: 26.52v/9t (2.95vt), re 1, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 10]:
  new  int 8,8@8,9->7,7: 28.73v/10t (2.87vt), re 0, dBlk 13.26, eRem -14, bct 2, wct 2, del0
setting bestInterceptTable[dist 11]:
  new  int 8,8@8,9->7,7: 30.94v/11t (2.81vt), re -1, dBlk 13.26, eRem -14, bct 2, wct 2, del0


        @ 8,9

Checking tile 8,9 with depth 1  -  threatDistFromCommon 4 / min(maxDepth=10, turnsToIntercept=1)
+Tile 8,8 from 8,9 at dist 1 is new max value: (29, 0, 29)
@8,9 depth1 returned 1 paths.
  path len 1 -- [10a 1t] 8,8 -> 8,9
We expect to intercept int8,9 29a -> enIntP8,9 18a after 1 turns with 14 left in cycle.
     bestCaseInterceptTurn 1, worstCaseInterceptTurn 0
_get_result_of_executing_paths_to_intercept_point [10a 1t] 8,8 -> 8,9:
turnsLeft: 14
armyAccumulatedByInterceptPath: 29
bestCaseInterceptTurn: 1
worstCaseInterceptTurn: 0
enInterceptPointPathNode: (prev:[] me:[8,9] next:[7,9])
enPhysicalArmyAtTile: 18
    node 10,4  turnsLeft 15  enArmy -25  econValueBlocked 2.21  enLen 9
    node 9,4  turnsLeft 14  enArmy -23  econValueBlocked 4.42  enLen 8
    node 9,5  turnsLeft 13  enArmy -21  econValueBlocked 6.63  enLen 7
    node 9,6  turnsLeft 12  enArmy -19  econValueBlocked 8.84  enLen 6
    node 8,6  turnsLeft 11  enArmy -17  econValueBlocked 11.05  enLen 5
    node 8,7  turnsLeft 10  enArmy -15  econValueBlocked 13.260000000000002  enLen 4
    node 7,7  turnsLeft 9  enArmy -13  econValueBlocked 15.470000000000002  enLen 3
    node 7,8  turnsLeft 8  enArmy -12  econValueBlocked 15.970000000000002  enLen 2
    node 7,9  turnsLeft 7  enArmy -11  econValueBlocked 16.470000000000002  enLen 1
broke at tile being the one the army was at when our intercept path ended...? 8,9
blocked 16.470000000000002 econ dmg, (29 army), at interceptDist 0, enemy army left at intercept -10. bestCaseInterceptTurn 1, worstCaseInterceptTurn 0: path [10a 1t] 8,8 -> 8,9
interceptPointDist:0, addlTurns:0, effectiveDist:1, turnsUsed:1, blockedAmount:16.470000000000002, maxExtraMoves:0
setting bestInterceptTable[dist 1]:
  new  int 8,8@8,9->8,9: 18.68v/1t (18.68vt), re 0, dBlk 16.47, eRem -10, bct 1, wct 0, del0

        """
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertNoRepetition(simHost)

        self.skipTest("TODO add asserts for should_not_continually_dance_away_from_sitting_army")

    def test_should_intercept_one_move_away_always(self):
        for (path, enPath) in [('3,11->4,11', '5,10->5,12'), ('3,11->4,11', '5,10->5,11->5,10'), ('3,11->3,10', '5,10->4,10->5,10'), ('3,11->3,10', '5,10->4,10->4,9')]:
            with self.subTest(path=path, enPath=enPath):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_intercept_one_move_away_always___MuoPTXDJf---0--85.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(general.player, path)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
                self.assertNoFriendliesKilled(map, general)

                self.assertLess(playerMap.players[enemyGeneral.player].score, 55, 'should have killed the army no matter where it went')

    def test_should_not_intercept_away_from_general_kill_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_away_from_general_kill_path___Vpha1d5nD---0--535.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 535, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=535)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,8->16,8->16,9->18,9->18,10->19,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)


    def test_should_never_intercept_away_from_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_intercept_away_from_threat___La5ntvo2P---0--128.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 128, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=128)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_never_intercept_away_from_threat")

    def test_should_never_intercept_away_from_threat_2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_intercept_away_from_threat_2___ujwhelx13---0--133.txtmap'
        for path in ['12,7->9,7->9,3->11,3', '12,7->12,5->11,5->11,2->11,4->7,4']:
            with self.subTest(path=path):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=133)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
                self.assertNoFriendliesKilled(map, general)

    def test_should_not_intercept_inbound_threats_as_defense_intercepts_with_the_tile_being_threatened(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_inbound_threats_as_defense_intercepts_with_the_tile_being_threatened___x8KSpOZGG---0--353.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 353, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=353)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,14->3,14->3,10->2,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertNoFriendliesKilled(map, general)
        self.assertFalse(playerMap.players[playerMap.player_index].dead)


    def test_should_never_consider_intercepting_parallel_to_be_better_than_literally_hitting_the_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_consider_intercepting_parallel_to_be_better_than_literally_hitting_the_tile___52vlrZ4Bz---1--136.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=136)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,9->3,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(playerMap.players[enemyGeneral.player].score, 81, 'should have killed the army no matter where it went')

    def test_should_not_overvalue_intercept_that_fails_to_capture_incoming_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overvalue_intercept_that_fails_to_capture_incoming_attack___337AmCVkC---0--478.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 478, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=478)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,10->8,10->8,11->9,11->9,17')

        #proof
        # simHost.queue_player_moves_str(general.player, '9,17->9,11->8,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # turns=11 for full
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertLess(general.army, 3)


    def test_should_still_intercept_from_general_to_prevent_captures_adjacent(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for hasExtraArmy in [False, True]:
            with self.subTest(hasExtraArmy=hasExtraArmy):
                mapFile = 'GameContinuationEntries/should_still_intercept_from_general_to_prevent_captures_adjacent___Nx27dfJoJ---1--194.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 194, fill_out_tiles=True)
                if hasExtraArmy:
                    map.At(16, 15).army += 1

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=194)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,16->14,16')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
                self.assertNoFriendliesKilled(map, general)

                self.assertOwned(general.player, playerMap.At(15, 16))

    def test_should_intercept_when_better_than_taking_neutrals_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_when_better_than_taking_neutrals_wtf___ouF0W0tnh---1--92.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,7->3,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertOwned(3, 9)

    def test_should_intercept_when_better_than_taking_neutrals_wtf__longer(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_when_better_than_taking_neutrals_wtf___ouF0W0tnh---1--92.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,7->3,11')

        #proof:
        # simHost.queue_player_moves_str(general.player, '3,13->3,8')
        # simHost.queue_player_moves_str(general.player, '6,4->7,4->7,5  3,13->3,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertOwned(3, 9)
        self.assertTileDifferentialGreaterThan(4, simHost, 'just launching gen is already this good. Delaying gen by 2 moves is better by 1 even.')
        #self.assertTileDifferentialGreaterThan(5, simHost, 'Delaying gen by 2 neutral cap moves is better by 1, but that requires acking that delaying an intercept improves captures which is dangerous as it leads to letting enemies turn around and keep capping.')

    def test_should_not_play_weird_intercept_moves_over_just_capturing_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_play_weird_intercept_moves_over_just_capturing_threat___ouF0W0tnh---1--322.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 322, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=322)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,12->5,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertOwned(5, 12)

    def test_should_recognize_blocking_a_capture_is_better_than_taking_a_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_blocking_a_capture_is_better_than_taking_a_neutral___KJJW_lqPL---0--298.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 298, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=298)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,14->11,14->11,13')
        simHost.queue_player_moves_str(general.player, '13,18->12,18')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(11, 13)

    def test_should_not_believe_that_intercept_saves_general_when_does_not(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_believe_that_intercept_saves_general_when_does_not___JhWFWKK4k---1--393.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 393, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=393)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,9->16,9->16,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)


    def test_should_correctly_value_intercept_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_correctly_value_intercept_from_general___jzXGxMXQl---1--323.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 323, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=323)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,4->6,5->5,5->5,11->6,11->6,15->5,15z->4,15->4,16->5,16  6,15->10,15')
        # ^ literally does 38 econ damage in 21 turns, so that's the best we could hope to block. (goes from +8 to -30 tile differential if we do nothing).
        #   A single path at best can get 30 econ damage in 17 turns though.

        # proof ignore, proves that ^ literally does 38 econ damage, so that's the best we could hope to block.
        # simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None')

        # proof shortest. This goes from +8 to -16 tile differential, or 24 damage, blocking 14 (or 6 if evaling against single path).
        #  Terminates at 5 turns with enemy army remaining = 21, enemy captures 9 more turns
        # simHost.queue_player_moves_str(general.player, '4,11->4,9->5,9->5,7  None  None  None  None  None  None  None  None  None  None  None  None  None')

        # proof short. This goes from +8 to -2 tile differential, or 10 damage, blocking 28 (or 20 if evaling against single path).
        #  Terminates at 6 turns with enemy army remaining = 4, enemy makes a single additional capture after.
        # simHost.queue_player_moves_str(general.player, '2,11->4,11->4,9->5,9->5,8')

        # proof long. This goes from +8 to +20 tile differential, REVERSING 12 damage, blocking all 38 (or 30 if evaling against single path) AND doing 12 damage.
        #  Intercepts at turn 6 with -19 enemy army remaining, recapture complete at 15 turns.
        # simHost.queue_player_moves_str(general.player, '2,10->2,11->4,11->4,9->5,9->5,5->6,5->6,4')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27)
        self.assertNoFriendliesKilled(map, general)


    def test_should_intercept_army_in_the_open_without_splitting_general_LOL(self):
        # SIGNIFICANT

        """
        This is a significant test case. We have 15 turns left in cycle, and we have an intercept we can do to mitigate incoming damage.
        Our 7 can spend 2 turns capturing 2 2's. or it can spend 7 turns capturing 6 neutrals.
        Our general can intercept immediately, coalescing army along the gather path. Or we can pull an extra 4 (that is otherwise unused) into our gather path, utilizing our army better.
        We also have some unused 2's not on the gather path that can be used to capture 1s or hit the incoming attack in the meantime.
        :return:
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_army_in_the_open_without_splitting_general_LOL___ERyMALJ2o---0--134.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,14->11,14->11,10->13,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(playerMap.At(13, 10).army <= 2 or playerMap.At(13, 10).army == 22, 'either should move the whole army or should be grabbing a 4 to help intercept better. Not split off gen')

    def test_should_intercept_without_thinking_intercept_value_negative(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_without_thinking_intercept_value_negative___LPQCu9KIH---1--485.txtmap'
        for path in [
            '15,10->16,10->16,9->15,9->16,9->15,9->16,9',
            '15,10->16,10->16,9->14,9->14,4',
            '15,10->15,9->14,9->14,4',
        ]:
            with self.subTest(path=path):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 485, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=485)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
                self.assertNoFriendliesKilled(map, general)
                self.assertNoRepetition(simHost, 2)

    def test_should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves___CsETk4WLJ---0--240.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 240, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=240)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,7->4,7->4,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(playerMap.At(6, 6).army, 20)

    def test_should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves__long(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves___CsETk4WLJ---0--240.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 240, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=240)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,7->4,7->4,3')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(playerMap.At(4, 7).army, 5)

    def test_should_recognize_army_intercept_with_extra_100_massively_helps_city_contestation_on_the_recapture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_do_something_with_400_army_this_round_holy_shit___fHjzkD6XM---0--521.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 521, fill_out_tiles=True)
        enemyGeneral.army, map.At(19, 8).army = map.At(19, 8).army, enemyGeneral.army

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=521)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,6->12,7->10,7->10,5->4,5->4,4->2,4  14,10->12,10->12,9->10,9->10,8->3,8  8,12->9,12->10,12z  9,12->9,13  9,0->9,1')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        #proof
        # simHost.queue_player_moves_str(general.player, '0,7->2,7->2,6->3,6->3,5->5,5->10,5->10,8->13,8->13,10->14,10')
        # simHost.queue_player_moves_str(general.player, '0,7->2,7->2,6->3,6->3,5->5,5->10,5->10,8->17,8->17,10->16,10')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(playerMap.At(2, 6).army, 399, 'should have pulled the extra 97 with')

    def test_should_take_short_intercept_not_janky_long_one(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_short_intercept_not_janky_long_one___q5jf9smTj---1--87.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 87, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,7->13,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(playerMap.At(13,5).army, 5)

    def test_should_fucking_intercept_and_finish_out_the_round_normally(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fucking_intercept_and_finish_out_the_round_normally___DXpYdlvhe---1--83.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 83, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=83)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,6->14,6->14,7->17,7->17,6->16,6->16,5')
        simHost.queue_player_leafmoves(enemyGeneral.player)

        #proof
        # simHost.queue_player_moves_str(general.player, '14,11->13,11->13,8->14,8  15,9->15,7')  # ACHIEVES 3 TILE DIFF
        # simHost.queue_player_moves_str(general.player, '14,11->15,11->15,8')  # ACHIEVES 2 TILE DIFF
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_expansion_matrix_values = True
        bot.info_render_flow_expand = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(1, simHost, 'fucking, do the thing')

    def test_should_not_allow_enemy_to_dodge_back_away_from_general_without_countercapping(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_enemy_to_dodge_back_away_from_general_without_countercapping___xow-pf3Af---0--290.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 290, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=290)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,8->12,7->11,7->11,8->10,8->10,7')
        simHost.queue_player_moves_str(general.player, '14,5->13,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(4, simHost, 'because obviously')

    def test_should_not_allow_enemy_to_dodge_back_away_from_general_without_countercapping__short(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_enemy_to_dodge_back_away_from_general_without_countercapping__short___xow-pf3Af---0--294.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 294, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=294)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,8->10,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertLess(35, playerMap.At(11,7).army)

    def test_should_intercept_early_game_near_collision_when_have_too_much_to_spend_rest_of_round_capping(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_early_game_near_collision_when_have_too_much_to_spend_rest_of_round_capping___--zc8yX9U---0--90.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 90, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=90)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,12->10,12->10,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_expansion_matrix_values = True
        bot.info_render_flow_expand = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(9, 12, 'should obviously stop enemy from capping our tiles the fuck')

    def test_should_split_to_leave_behind_defensive_intercept_when_direct_intercept_infeasable(self):
        # TODO IMPORTANT
        #  Quite probable that the Offensive analyzer can be used to revamp interception,
        #  we could predict this behavior with that and understand that if we move this army away from 6,13 we fail to intercept near our general and allow catastrophic damage.

        for enPath, proof in [
            ('7,11->7,9->4,9->4,11->3,11->3,12->0,12->0,14', '5,13->6,13->7,13z->7,9'), # worst case econ damage
            ('7,11->7,9->4,9->4,11->3,11->3,12->2,12->2,14', '5,13->6,13->7,13z->7,9'),  # the actual risk against our general that we have to pull back for instead of trade capping
        ]:
            with self.subTest(enPath=enPath):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_split_to_leave_behind_defensive_intercept_when_direct_intercept_infeasable___xvzD8or7J---0--135.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 135, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=135)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)

                # #proof
                # simHost.queue_player_moves_str(general.player, proof)

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(-5, simHost, 'cuz we shouldnt get completely fucked here if we just split')

    def test_should_intercept_threat_with_bigger_end_of_round_option(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_threat_with_bigger_end_of_round_option___8rl7QQlMn---0--368.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_threat_with_bigger_end_of_round_option___8rl7QQlMn---0--368.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 368, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=368)

        # Weaken the 13,5 garrison (as though it already moved off the path) and grow the
        # marching stack: with the fixture's 81-garrison the enemy's general path costs more
        # than the 25-stack carries, so it never surfaces as a positive-value fastestThreat and
        # no interception is ever offered. These writes MUST come before simHost construction:
        # sim_map IS this map object, and the player's map seeds its visible tiles from it at
        # construction - mutating afterwards leaves the bot's view stale (81 vs true 15, i.e.
        # army 'vanishing' on the first vision update). 13,5 and 10,15 are both visible to the
        # bot (own tile / discovered city), so the view matches truth either way; rawMap is
        # written too so the same holds if fixture visibility ever changes (set_map_vision
        # copies non-visible tiles into the player's map). The fog-map 'Nd|Mu' delta-ledger
        # lines in the log reconcile the fixture's serialized expectation vs the mutated
        # reality - they are accounting noise, not state corruption.
        map.GetTile(13, 5).army = 15
        rawMap.GetTile(13, 5).army = 15
        map.GetTile(10, 15).army = 35
        rawMap.GetTile(10, 15).army = 35

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 368
        # simHost.queue_player_moves_str(general.player, '13,5->12,5->11,5  14,8->14,9  11,5->11,6  16,9->15,9  11,6->11,7->10,7  15,9->14,9->14,10->13,10')  # replay line for Human.exe
        # The enemy's real power is the ~25-stack parked on their 10,15 city (the live-game
        # 'threat' was a phantom minted off stationary b3/b1 fog tiles - that class of source is
        # now suppressed in DangerAnalyzer). March the real stack down the attack path the
        # city-safety analyzer modeled so there is a genuine moving kill threat to intercept,
        # then keep the live-game gather replay queued behind it.
        simHost.queue_player_moves_str(1, '10,15->10,14->11,14->11,13->11,12->11,11->11,10->12,10->13,10->13,9->13,8->13,7->13,6->13,5->14,5  9,20->9,19->9,18->10,18  6,16->6,15->7,15->8,15->9,15->10,15  10,18->10,17->10,16')  # replay moves: zzd_bot release + real stack attack
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Assert the premise the asserts below depend on: the weakened garrison and the grown
        # stack actually made it into the sim AND match what the bot sees, so a fixture or
        # vision-rule change can't silently turn this into a no-threat / divergent-state sim.
        self.assertEqual(15, simHost.sim.sim_map.GetTile(13, 5).army,
                         'the weakened 13,5 garrison must be in the sim - with 81 the enemy '
                         'general path stays negative and no interception is ever offered')
        self.assertEqual(35, simHost.sim.sim_map.GetTile(10, 15).army,
                         'the grown 10,15 attack stack must be in the sim')
        self.assertEqual(simHost.sim.sim_map.GetTile(13, 5).army, playerMap.GetTile(13, 5).army,
                         '13,5 is visible to the bot - its view must match the true map')
        self.assertEqual(simHost.sim.sim_map.GetTile(10, 15).army, playerMap.GetTile(10, 15).army,
                         '10,15 is visible to the bot - its view must match the true map')

        # Both a direct intercept and a banked fallback can submit the opening move.
        # Assert the submitted source even when defense uses the banked fallback.
        simHost.set_move_assertions([
            ([(16, 8), (13, 5)], None),
        ], general.player)
        # Also directly exercise the defense-intercept fallback selection: when the expansion
        # plan's selected_option is not an intercept, get_defense_path_option_from_options_if_available
        # walks intercept_options itself. The live bug lived there - it ranked options by
        # econValue/turns and picked the short tap. Force that path and assert its choice.
        fallbackChoices = []

        def record_fallback_choice():
            threat = bot.dangerAnalyzer.fastestThreat
            if threat is None or bot.expansion_plan is None:
                return
            plan = bot.intercept_plans.get(threat.path.start.tile, None)
            if plan is None or len(plan.intercept_options) < 2:
                return
            if len(fallbackChoices) > 0:
                return
            sources = {opt.path.start.tile for opt in plan.intercept_options.values() if opt.path is not None and opt.path.start is not None}
            if map.At(14, 8) not in sources or map.At(16, 8) not in sources:
                return
            saved = bot.expansion_plan.selected_option
            bot.expansion_plan.selected_option = None
            try:
                interceptPath, interceptingOption = BotDefense.get_defense_path_option_from_options_if_available(bot, plan, threat)
            finally:
                bot.expansion_plan.selected_option = saved
            if interceptPath is not None:
                fallbackChoices.append((simHost.sim.turn, interceptPath.start.tile.x, interceptPath.start.tile.y))

        simHost.run_between_turns(record_fallback_choice)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=13)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(len(fallbackChoices), 0, 'expected the fallback intercept-option selection to run against the marching stack threat')
        turn, fbX, fbY = fallbackChoices[0]
        self.assertIn(
            (fbX, fbY),
            [(16, 8), (13, 5)],
            f't{turn} fallback intercept selection picked {fbX},{fbY} - should be the 16,8 merge route or '
            f'the 13,5 stack (highest end-of-round value), not the short per-turn-value tap out of 14,8')

    def test_should_delay_a_move_to_guarantee_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_delay_a_move_to_guarantee_intercept___1DYwJ6vgp---0--337.txtmap'
        trueMapFile = 'GameContinuationEntries/should_delay_a_move_to_guarantee_intercept___1DYwJ6vgp---0--337.truemap.txtmap'

        # Live game (1DYwJ6vgp t337): b30 sat on our 14,10 with a [14a 4t] kill path
        # 14,10->14,11->14,12->15,12->16,12 against our aG7. Our a57 at 15,11 is 2 tiles
        # (diagonal) from the threat, so it can cover BOTH enemy commit tiles next turn
        # (15,10 and 14,11) but cannot reach them both this turn. The correct play is to
        # DELAY one move (do something else useful, e.g. 6,13->6,12), see where the enemy
        # commits, and then slam it - or chase it if it retreats through 14,9. Instead the
        # bot moved 15,11->15,10 immediately (an EXP path punching through 14,10), the
        # enemy slipped past via 14,11, and the stack chased one step behind the whole way
        # while the enemy torched the territory. The last assert pair (own 15,10 AND 14,11
        # at the end) is what catches the 'didn't delay' 2-move misbehavior.
        for enPath, numMovesToAssertCaughtTheEnemyArmyAfter, maxEconDifferentialByThisManyMoves, proofMoves in [
            ('14,10->14,9->10,9->10,13->12,13->12,14->15,14->15,12->16,12', 13, 5,
             '6,13->6,12  15,11->15,10->14,10->14,9->10,9->10,13->12,13->12,14->15,14->15,12->16,12'),
            ('14,10->14,7->17,7->17,8->18,8->18,14->17,14', 15, 7,
             '6,13->6,12  15,11->15,10->14,10->14,7->17,7->17,8->18,8->18,14->17,14'),
            # there's no actual threat against our general here
            ('14,10->14,7->17,7->17,8->18,8->18,12->16,12', 15, 5,
             '6,13->6,12  15,11->15,10->14,10->14,7->17,7->17,8->18,8->18,12->16,12'),
            # should wait then immediately catch it
            ('14,10->15,10->15,12->16,12', 2, -1, '6,13->6,12  15,11->15,10'),
            # should wait then immediately catch it
            ('14,10->14,14->11,14->11,11', 2, -1, '6,13->6,12  15,11->14,11'),
            # should wait then immediately split to catch the split
            ('14,10->15,10z->15,12->16,12', 2, -1, '6,13->6,12  15,11->15,10'),
            # should wait then immediately split to catch the split
            ('14,10->14,14->11,14->11,11', 2, -1, '6,13->6,12  15,11->14,11'),
            # should chase it once it turns around for a move, capturing tiles the whole
            # time which should catch up on econ differential as it retraverses its own tiles
        ]:
            with self.subTest(enPath=enPath):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 337, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=337)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                # proof
                # simHost.queue_player_moves_str(general.player, proofMoves)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                # Per-turn econ check: once the delayed intercept has played out
                # (delay move + commit move), every remaining turn must capture a
                # tile we did not own. A turn that captures nothing is only
                # acceptable when it blocks enemy captures with an intercept worth
                # more than the cap - and the final econ differential assert below
                # then verifies that trade actually paid off. Each offending turn
                # is recorded with its move so failures name the exact turns.
                ownedBefore = {t for t in map.tiles_by_index if t.player == general.player}
                nonCapTurns: list[str] = []

                def track_capture_turns():
                    if len(simHost.sim.moves_history) == 0:
                        return
                    turn = simHost.sim.turn
                    mv = simHost.sim.moves_history[-1][general.player]
                    ownedNow = {t for t in map.tiles_by_index if t.player == general.player}
                    gained = [t for t in ownedNow if t not in ownedBefore]
                    ownedBefore.clear()
                    ownedBefore.update(ownedNow)
                    if len(simHost.sim.moves_history) <= 2:
                        return
                    if mv is None:
                        nonCapTurns.append(f't{turn} no move submitted')
                    elif len(gained) == 0:
                        nonCapTurns.append(f't{turn} {mv.source.x},{mv.source.y} -> {mv.dest.x},{mv.dest.y} captured nothing')

                simHost.run_between_turns(track_capture_turns)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=numMovesToAssertCaughtTheEnemyArmyAfter)
                self.assertIsNone(winner)
                self.assertNoFriendliesKilled(map, general)

                # catches the 'didn't delay' 2-move misbehavior: if we move the 57 stack
                # immediately instead of waiting for the enemy to commit, it slips through
                # 14,11 or keeps 15,10 and we don't own both tiles at the end.
                self.assertOwned(general.player, playerMap.GetTile(15, 10))
                self.assertOwned(general.player, playerMap.GetTile(14, 11))

                self.assertEqual(
                    [], nonCapTurns,
                    'turns after the opening that captured nothing (each should have '
                    'captured a tile, or been an intercept blocking enemy captures worth '
                    'more than the cap): ' + '; '.join(nonCapTurns))

                tileDiff = self.get_tile_differential(simHost)
                self.assertGreaterEqual(tileDiff, maxEconDifferentialByThisManyMoves,
                                        f'expected tile differential >= {maxEconDifferentialByThisManyMoves} after {numMovesToAssertCaughtTheEnemyArmyAfter} moves, found {tileDiff}')

    def test_should_intercept_directly_from_3_6_to_4_6(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_directly_from_3_6_to_4_6___IxeqXBMTc---1--334.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_directly_from_3_6_to_4_6___IxeqXBMTc---1--334.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 334, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=334)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 334
        simHost.queue_player_moves_str(0, '8,6->7,6->6,6->5,6->4,6  none  14,8->14,7  16,10->16,11  12,0->11,0  14,10->14,11  8,5->7,5')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '3,6->2,6->2,5->3,5->3,6->4,6->5,6  5,5->5,6->6,6->7,6->8,6')  # replay line for Human.exe
        # proof: the enemy stack is already walking down row 6, so step directly into its lane.
        # simHost.queue_player_moves_str(general.player, '3,6->4,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (map.At(3, 6), map.At(4, 6)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

    def test_should_gather_2_5_before_intercepting_3_6(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_2_5_before_intercepting_3_6___IxeqXBMTc---1--328.txtmap'
        trueMapFile = 'GameContinuationEntries/should_gather_2_5_before_intercepting_3_6___IxeqXBMTc---1--328.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 328, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=328)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 328
        simHost.queue_player_moves_str(0, '14,6->13,6->12,6->11,6->10,6->9,6->8,6->7,6->6,6->5,6->4,6')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '2,4->2,5  2,6->3,6  1,1->1,2->1,3  2,5->3,5->3,6->2,6->2,5->3,5->3,6')  # replay line for Human.exe
        # proof: the slow correct gather line consolidates the column behind 2,4 before reinforcing 2,6.
        # simHost.queue_player_moves_str(general.player, '4,3->3,3->3,4->2,4->2,5->2,6->3,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertNoFriendliesKilled(map, general)

        playedMoves: list[tuple[int, int, int, int]] = [
            (move.source.x, move.source.y, move.dest.x, move.dest.y)
            for move in simHost.sim.players[general.player].move_history
            if move is not None
        ]
        gatherFirstMove = (2, 4, 2, 5)
        gatherSecondMove = (2, 5, 2, 6)
        interceptMove = (2, 6, 3, 6)
        requiredMoves = [gatherFirstMove, gatherSecondMove, interceptMove]
        missingMoves = [move for move in requiredMoves if move not in playedMoves]
        self.assertEqual([], missingMoves, f'expected reinforcement and intercept moves within 7 turns; played {playedMoves}')
        moveIndexes = [playedMoves.index(move) for move in requiredMoves]
        self.assertEqual(sorted(moveIndexes), moveIndexes,
                         f'2,4->2,5->2,6 must consolidate onto 2,6 before 2,6->3,6 intercepts; played {playedMoves}')


    def test_should_expand_instead_of_intercepting_for_no_damage_reduction(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_expand_instead_of_intercepting_for_no_damage_reduction___pN2DJQgkH---1--144.txtmap'
        trueMapFile = 'GameContinuationEntries/should_expand_instead_of_intercepting_for_no_damage_reduction___pN2DJQgkH---1--144.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 144, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=144)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 15 turns after turn 144
        simHost.queue_player_moves_str(enemyGeneral.player, '12,5->11,5z  12,6->12,7  12,5->12,8->16,8->16,10  17,8->17,9  18,8->18,9  18,7->19,7  19,3->19,4')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, 'none  13,8->16,8  11,13->11,14  3,16->2,16  10,15->10,16  11,15->11,16  4,10->3,10  4,13->3,13  6,8->5,8  7,9->6,9->6,12')  # replay line for Human.exe
        # proof: spend the turn capturing enemy tiles with the forward stacks instead of
        # suiciding the 15 into the 43 for zero damage reduction before round end.
        # simHost.queue_player_moves_str(general.player, '13,8->16,8  12,7->13,7->12,7')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        turn144Move = []
        turn144DestWasEnemyOrNeutral = []

        def record_turn_144_move() -> None:
            if simHost.sim.turn == 144:
                move = simHost.sim.moves[general.player]
                turn144Move.append(move)
                if move is not None:
                    turn144DestWasEnemyOrNeutral.append(move.dest.player != general.player)

        simHost.run_between_turns(record_turn_144_move)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(1, len(turn144Move), 'should have recorded exactly the turn 144 move')
        move = turn144Move[0]
        self.assertIsNotNone(move, 'turn 144 should be spent expanding, not passed')
        self.assertFalse(
            move.source.x == 11 and move.source.y == 5 and move.dest.x == 12 and move.dest.y == 5,
            'turn 144 must not waste the move on the 11,5->12,5 intercept: with 6 turns left in '
            'the round the enemy keeps enough army after the collision to complete every capture '
            'it was going to make anyway, so the damage blocked is 0 and the move is a no-op')
        self.assertEqual([True], turn144DestWasEnemyOrNeutral,
            f'turn 144 should be spent capturing enemy/neutral tiles (e.g. with 12,7 or 13,8), got {move}')

    def test_should_intercept_enemy_24_instead_of_routing_general_backwards(self):
        # NOTE: the fixture's serialized enemy army R at 10,9 was corrected from last_moved_turn 0
        # to 70. The live tracker minted it with the constructor default 0 because
        # ArmyTracker.resolve_fog_emergence's brand-new-army branch never stamped movement for a
        # positive emergence on an already-visible tile (fixed there now); the continuation
        # deserializes army clocks verbatim instead of reprocessing the emergence, so the corrupted
        # input would otherwise pin the broken stationary-gate behavior forever. lm=70 is exactly
        # what the fixed tracker writes scanning this same board at turn 71 (map.turn - 1).
        # The same counterfactual tracker state also includes the expected paths observed from the
        # fixed uninterrupted turn-70 -> 71 transition (seed-0 adjacency ordering), and the
        # persistence/last-move keys are the pre-decision turn-70 values rather than the future
        # post-submission turn-71 values that live txtmap dumps physically contain.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_enemy_24_instead_of_routing_general_backwards___Nlre3Gi9F---0--71.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_enemy_24_instead_of_routing_general_backwards___Nlre3Gi9F---0--71.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 71, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=71)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 71
        # simHost.queue_player_moves_str(general.player, '12,11->12,10  14,12->14,13->14,12  9,11->7,11  14,12->13,12->13,11->12,11->12,10->10,10  14,12->13,12->13,11  14,12->13,12  10,10->10,7->7,7->7,9->10,9')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '10,9->10,10->11,10->11,12->9,12->9,11->6,11  3,6->5,6->5,7->7,7->7,9->10,9->10,7  6,4->7,4  3,10->3,11  5,4->5,3')  # replay moves: zzd_bot EK
        # proof: the general stack gathers the friendly 2s down the direct lane and
        # collides with the visible 24 at 11,11 before it can run through our territory.
        # simHost.queue_player_moves_str(general.player, '14,12->13,12->13,11->12,11->11,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (playerMap.At(14, 12), playerMap.At(13, 12)),
            (playerMap.At(13, 12), playerMap.At(13, 11)),
            (playerMap.At(13, 11), playerMap.At(12, 11)),
            (playerMap.At(12, 11), playerMap.At(11, 11)),
        ], player=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)
        self.assertOwnedXY(11, 11, 'the direct interception should destroy the visible enemy 24 instead of letting it run through our land')

    def test_should_intercept_enemy_24_instead_of_moving_down_away(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_enemy_24_instead_of_moving_down_away___Nlre3Gi9F---0--72.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_enemy_24_instead_of_moving_down_away___Nlre3Gi9F---0--72.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 72, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=72)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 72
        # simHost.queue_player_moves_str(general.player, '14,12->14,13->14,12  9,11->7,11  14,12->13,12->13,11->12,11->12,10->10,10  14,12->13,12->13,11  14,12->13,12  10,10->10,7->7,7->7,9->10,9  13,12->13,11')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '10,10->11,10->11,12->9,12->9,11->6,11  3,6->5,6->5,7->7,7->7,9->10,9->10,7  6,4->7,4  3,10->3,11  5,4->5,3  3,6->4,6')  # replay moves: zzd_bot EK
        # proof: step backwards up the visible threat path and meet the 24 at 12,11.
        # simHost.queue_player_moves_str(general.player, '14,12->13,12->13,11->12,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            ((14, 12), (13, 12)),
            ((13, 12), (13, 11)),
            ((13, 11), (12, 11)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

    def test_should_properly_value_interceptions_in_complex_situations(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overvalue_interception_when_safe_and_ahead_on_land_and_can_cap_en_tiles_rest_of_round___q8pwCTn96---1--229.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_overvalue_interception_when_safe_and_ahead_on_land_and_can_cap_en_tiles_rest_of_round___q8pwCTn96---1--229.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 229, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=229)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 21 turns after turn 229
        # simHost.queue_player_moves_str(general.player, '9,11->10,11  7,15->8,15  10,11->12,11  8,15->8,16  15,13->16,13  8,16->9,16  12,11->12,12  9,16->8,16  11,13->11,14  12,12->12,9  8,16->8,13->7,13->7,12->6,12  5,13->5,12  12,9->13,9')  # replay line for Human.exe
        # proof (NOT CORRECT, CORRECT IS TO INTERCEPT)
        # simHost.queue_player_moves_str(enemyGeneral.player, '12,9->12,14->8,14->8,13->7,13->7,12->4,12->4,10  9,10->9,11  3,3->2,3  16,6->16,7  7,2->7,1')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '9,11->9,9->12,9->12,14->8,14->8,13  7,15->7,12->6,12  5,13->5,12  4,13->4,12')  # best line for Human.exe? nets +9 econ round end

        # proof if human intercepts - ok yeah this is better still in both cases
        # simHost.queue_player_moves_str(enemyGeneral.player, '12,9->12,13  11,4->10,4  12,0->10,0->10,4->9,4->9,9->8,9->7,9->7,10->1,10->1,12')  # alt response moves, nets +15 econ round end naively
        # simHost.queue_player_moves_str(enemyGeneral.player, '12,9->12,13  11,4->10,4  12,0->10,0->10,4->9,4->9,7->10,7->10,9->8,9  8,8->8,9')  # alt alt response if intercepts, ends +10 econ (assumes human goes 7,15->7,10
        # simHost.queue_player_moves_str(general.player, '9,11->12,11  11,12->12,12  7,15->7,10->9,10->9,9->10,9->10,7  6,9->6,8')  # best line for Human.exe? Ends +11, assumes human assumes enemy intercepts and doesn't waste a move trying to run
        # alt intercept if human spends 2 extra moves to grab more army
        # simHost.queue_player_moves_str(enemyGeneral.player, '12,9->12,13  11,4->10,4  12,0->10,0->10,4->9,4->9,8->10,8  3,3->3,2  5,3->5,2  6,3->6,2  7,2->7,1->6,1')  # alt alt response if intercepts
        # simHost.queue_player_moves_str(general.player, '9,11->12,11  11,12->12,12  8,15->7,15  7,16->7,10->9,10->9,9->10,9->10,7')  # best line for Human.exe, +14 lol. So leaving behind those 10 army is actually catestrophic here, its insanely important that we assume that the enemy will be attacking with more army here and that we need to intercept.

        # BAD alt intercept with offensive micro dodge option if human does ^ but lets offensive micro take control. +9, so offensive micro is incorrect here (because intercepting yields more blocked damage and opp doesn't have more offensive options in their toolkit
        simHost.queue_player_moves_str(enemyGeneral.player, '12,9->12,13  11,4->10,4  12,0->10,0->10,4->9,4->9,12->8,12->8,14')  # alt alt response if no second intercept
        simHost.queue_player_moves_str(general.player, '9,11->12,11  11,12->12,12  8,15->7,15  7,16->7,10->9,10->9,9->10,9->13,9->13,5->12,5->12,0')  # worse than just intercepting 2nd army

        # this is a very interesting move sequence because proper play involves lots of working parts, making it a great test to vet fully working bot:
        # * must properly intercept
        # * must properly expect enemy 2nd push and meet with appropriate army
        # * must evaluate dodging the 2nd army vs intercepting it appropriately since dodging is objectively just worse since the opp doesn't have any other equal value options vs continuing to capture, and we aren't creating a kill threat

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(8, simHost, 'just chasing with 1 wasted move yields this but tbh'
                                                           ' we should be able to force +14 here if we properly recognize that our subsequent 7,15 push will be met with a counter army '
                                                           'and estimate that counter army appropriately to determine that 2 extra moves for 10 more army in the push is super worth it. '
                                                           'The crux there is that we need flow expansion to expect to have to sink extra army down mid so that it cant assume it can cap rest of round with the 35 on 7,15')

    def test_should_not_intercept_when_capping_is_better(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/dont_split_leafmoves_that_dont_make_sense_to_split___OvhwvdaHB---0--75.txtmap'
        trueMapFile = 'GameContinuationEntries/dont_split_leafmoves_that_dont_make_sense_to_split___OvhwvdaHB---0--75.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 75
        # simHost.queue_player_moves_str(general.player, '10,4->10,5z  10,4->7,4->8,4->8,5->8,4  10,5->9,5  8,4->9,4->9,7->7,7->7,8->7,9z  7,8->6,8  12,2->11,2->11,0->8,0->8,2  7,8->6,8  8,1->7,1  9,3->8,3  8,2->7,2z  8,2->8,3')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '4,7->4,6->5,6->5,2->8,2->8,3->7,3->7,4  2,7->4,7  none  4,7->4,5->3,5->3,4->4,4  2,7->4,7->4,8->6,8  none  7,10->8,10  6,10->6,11  4,10->4,11')  # replay moves: asdfgg
        # Proof: keep the first split at home, then send the whole forward stack down the capture line.
        # simHost.queue_player_moves_str(general.player, '10,4->10,5z  10,5->10,6->9,6->9,7->8,7')
        enemyLine = [(9, 6), (10, 7), (9, 7), (10, 8), (8, 7), (9, 8)]
        # simHost.set_move_assertions([
        #     ((10, 4), (10, 5)),
        #     (10, 6),
        #     (None, enemyLine),
        #     (None, enemyLine),
        #     (None, enemyLine),
        # ], general.player)
        self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(2, simHost, 'capture the enemy line instead of chasing the invading stack')

    def test_should_gather_enough_to_intercept_and_recapture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_enough_to_intercept_and_recapture___9rCt3OpS_---1--875.txtmap'
        trueMapFile = 'GameContinuationEntries/should_gather_enough_to_intercept_and_recapture___9rCt3OpS_---1--875.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 875, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=875)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 16 turns after turn 875
        simHost.queue_player_moves_str(enemyGeneral.player, '15,4->14,4->14,6->11,6->11,7->10,7->10,8->9,8->9,10->5,10')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '6,15->10,15->10,8->10,10  11,14->11,13  10,10->10,12')  # replay line for Human.exe
        # Proof: gather toward the cut-off, then retake the enemy's trail with the surviving stack.
        # simHost.queue_player_moves_str(general.player, '4,17->4,15->8,15->8,14->9,14->9,13->10,13->10,12->9,12->9,10')
        simHost.set_move_assertions([
            ((4, 17), (4, 16)), (4, 15),
            (5, 15), (6, 15), (7, 15), (8, 15),
            (8, 14), (9, 14), (9, 13), (10, 13),
        ], player=general.player)
        self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertNoFriendliesKilled(map, general)
        recaptured = map.GetTile(9, 10)
        self.assertEqual(general.player, recaptured.player, 'retake the southern attack trail by turn 889')
        self.assertGreater(recaptured.army, 100, 'leave enough army to continue recapturing')

    def test_should_delay_intercept_instead_of_chasing_upward(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_delay_intercept_instead_of_chasing_upward___9rCt3OpS_---1--885.txtmap'
        trueMapFile = 'GameContinuationEntries/should_delay_intercept_instead_of_chasing_upward___9rCt3OpS_---1--885.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 885, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=885)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 12 turns after turn 885
        simHost.queue_player_moves_str(enemyGeneral.player, '9,8->9,10->3,10->3,12->5,12')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '10,9->10,8->10,10  11,14->11,13  10,10->10,12->9,12->9,11z  9,12->9,14  2,17->1,17  4,17->4,16')  # replay line for Human.exe
        # Proof: hold the 103 until the attack direction is visible, then trade into the moving column.
        # simHost.queue_player_moves_str(general.player, 'none  10,9->9,9')
        simHost.set_move_assertions([None, ((10, 9), (9, 9))], player=general.player)
        stack = map.GetTile(10, 9)

        def assert_stack_waits_for_enemy() -> None:
            if simHost.sim.turn == 885:
                move = simHost.sim.moves[general.player]
                self.assertTrue(
                    move is None or move.source != stack,
                    f'turn 885: hold the 10,9 stack until the enemy commits, got {move}',
                )

        simHost.run_between_turns(assert_stack_waits_for_enemy)
        self.get_debug_render_bot(simHost, general.player)
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)
        self.assertLessEqual(map.GetTile(9, 10).army, 35, 'the delayed attack should strip most of the invading army')

# ArmyInterception baseline history
# 22-12 with everything bad
# 11f 19p - hacked defense intercept
# 10-20 with defense -1 instead of -2
# 17f 18p - initial intercept/expand impl
# 43f 38p
# 56f 63p 1s, lots are only failing by 1-2 econ dropped, too, instead of 10-20
# 70f 59p 4s after "new" expansion revamp (RoundPlan)
# 86f 55p 4s after reworking a bunch of stuff and better unit testing. Prior to fixing other tests that may be asserting incorrectly. Broke splitting and started disregarding tile-blocking, for now.
        # DO NOT COMMIT UNTIL SPLITTING FIXED, SEE
            # test_should_split_when_necessary_to_defend_multiple_targets
            # test_should_split_or_delay_when_appropriate
            # test_should_split_to_avoid_repetition_behind_on_tiles
# 87f 69p 4s, after adding a bunch of new tests and NOT fixing splitting above (lol).
# 83f 75p 4s, after VERY FIRST attempt at pruning intercept points based on distance to average tile position...? No way that stuff is even right
# 100f 77p 3s, after hacking some stuff? In 3min 4sec. With limit 3 dist common tile search
# 101f 76p 3s, 3 min 7s, in 3 min 7 s (with greater limit common tile search space (11-24-2024)
# 88f 131p 6s, 5 min 24s - with the claude fable 5 tweak to the something cone of allowedSearchRegion or whatever
# 107f 133p 5ig 26-12-21 pre-change baseline before intercept wave/valuation rework (methods: 63f 63p 5ig, subtests: 44f 70p 0ig)
# 116f 124p 5ig 26-12-21 after intercept wave/valuation rework (methods: 66f 60p 5ig, subtests: 50f 64p 0ig; 2a deadline split, 2b euclid-gate removal, max-blocked valuation, launch corridor subtraction; fixed 5, broke 8)
# 100f 140p 6ig 26-12-24 before interception wave follow-up (master 558bf48)
# 100f 140p 6ig 26-12-24 after wave caching, diagnostic cleanup, and t368 assertion correction
# 103f 139p 5ig 26-12-24 before V2 intercept branch coverage trial
# 110f 131p 6ig 26-12-24 with V2 50% intercept branch coverage trial
# 108f 135p 6ig 26-12-24 after concrete contact, gather sources, and immediate hits
# 109f 134p 6ig 26-12-24 with late speculative-contact gate trial
# 108f 135p 6ig 26-12-24 with backward wave and late speculative-contact gate trial
# 113f 130p 6ig 26-12-24 with expansion-only intercept valuation and queue-turn pricing trial
