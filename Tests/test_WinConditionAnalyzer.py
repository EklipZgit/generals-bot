import base.viewer
from ArmyAnalyzer import ArmyAnalyzer
from BoardAnalyzer import BoardAnalyzer
from BotModules.BotEventHandlers import BotEventHandlers
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from Strategy.WinConditionAnalyzer import WinCondition
from TestBase import TestBase
from ViewInfo import ViewInfo


class WinConditionAnalyzerTests(TestBase):
    def test_should_see_city_as_forward_from_central_point(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_see_city_as_forward_from_central_point___HgAyaVTVa---1--307.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 307, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=307)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertNotIn(playerMap.GetTile(6, 14), bot.win_condition_analyzer.defend_cities)

    def test_should_record_city_flip_via_capture_hook(self):
        mapFile = 'GameContinuationEntries/should_not_play_city_defense_when_city_right_by_general_wtf___tlcZQJVRh---1--161.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        city = bot._map.GetTile(2, 13)

        city.delta.oldOwner = city.player
        city.delta.newOwner = enemyGeneral.player
        city.delta.gainedSight = False
        city.player = enemyGeneral.player
        city.army = 4

        BotEventHandlers.handle_tile_captures(bot, city)

        history = bot.win_condition_analyzer.city_contestation_history[city]
        self.assertEqual(1, len(history))
        self.assertEqual(enemyGeneral.player, history[0].player)
        self.assertEqual(bot._map.turn, history[0].turn)
        self.assertEqual(4, history[0].army)

    def test_should_consider_econ_win_condition(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_consider_econ_win_condition___futhAqN24---1--101.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 101, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=101)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertIn(WinCondition.WinOnEconomy, bot.win_condition_analyzer.viable_win_conditions)

    def test_should_consider_this_defending_a_friendly_contested_city_i_think(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_consider_this_defending_a_friendly_contested_city_i_think___rETyBtOqf---0--281.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 281, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=281)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions)
        self.assertIn(WinCondition.WinOnEconomy, bot.win_condition_analyzer.viable_win_conditions)
        self.assertIn(WinCondition.DefendContestedFriendlyCity, bot.win_condition_analyzer.viable_win_conditions)

    def test_should_not_be_all_inning_without_econ_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_be_all_inning_without_econ_capture___6uPEgrHKz---0--192.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 192, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=192)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_not_be_all_inning_cities_when_not_necessary(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_be_all_inning_cities_when_not_necessary___2JFC3tJRJ---1--217.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 217, fill_out_tiles=True)
        # enemyGeneral = self.move_enemy_general(map, enemyGeneral, 2, 14)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=217)
        self.reset_general(rawMap, enemyGeneral)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

    def test_should_not_blow_up_on_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_blow_up_on_gather___2JFC3tJRJ---1--286.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 286, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=286)
        # rawMap.pathableTiles.discard(rawMap.GetTile(0, 15))

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_not_switch_into_defending_economy_when_not_really_necessary_yet(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_switch_into_defending_economy_and_should_take_city_with_army_on_gen___lJYWPyU3u---0--127.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 127, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=127)
        self.reset_general(rawMap, enemyGeneral)
        rawMap.GetTile(9, 14).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(10, 14).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  9,14->10,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertEqual(False, bot.defend_economy)

    def test_should_not_tick_all_in_counter_when_opp_just_took_city_and_can_retake(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_switch_into_defending_economy_and_should_take_city_with_army_on_gen___lJYWPyU3u---0--127.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 127, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=127)
        self.reset_general(rawMap, enemyGeneral)
        rawMap.GetTile(9, 14).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(10, 14).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  9,14->10,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        self.assertEqual(0, bot.all_in_losing_counter)

    def test_should_not_switch_into_defending_economy_and_should_take_city_with_army_on_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_switch_into_defending_economy_and_should_take_city_with_army_on_gen___lJYWPyU3u---0--127.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 127, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=127)
        self.reset_general(rawMap, enemyGeneral)
        rawMap.GetTile(9, 14).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(10, 14).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  9,14->10,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=23)
        self.assertIsNone(winner)

        self.assertEqual(2, len(bot.player.cities), "this is a position where it economically makes sense to try to take the neut city at end of round, because its expansion plan is so poop with so much army on general")

    def test_should_not_defend_contested_city_when_city_not_contested_and_also_not_winning_lmao(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_defend_contested_city_when_city_not_contested_and_also_not_winning_lmao___S9_cf7cME---1--207.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 207, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=207)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertNotIn(WinCondition.DefendContestedFriendlyCity, bot.win_condition_analyzer.viable_win_conditions)

    def test_should_not_randomly_start_saying_contest_enemy_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_randomly_start_saying_contest_enemy_cities___9Qt4IOU3s---1--242.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 242, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=242)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        # if it was this before, it should be this after
        self.assertNotIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        self.assertIn(WinCondition.WinOnEconomy, bot.win_condition_analyzer.viable_win_conditions)
        # self.assertNotIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions)

        self.assertEqual(90, playerMap.players[general.player].tileCount)

    def test_should_not_take_new_neutral_city_when_defending_economic_lead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # same fixture as test_CityAnalyzer.test_should_not_take_contested_neutral_city_on_enemy_frontline:
        # resume at t614 with bot_defend_economy=True (up 2 cities / winning), when the bot chose to march
        # on the 11,10 neutral city anyway. Fix the CityAnalyzer safety veto first; this test covers the
        # broader rule that DefendEconomicLead should suppress NEW neutral city captures entirely.
        mapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=614)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 614
        simHost.queue_player_moves_str(1, '7,2->8,2->9,2  7,5->8,5->9,5->9,4->9,3->9,2  8,0->8,1->8,2->9,2->10,2->11,2->12,2->13,2->13,3->13,4->13,5->13,6->13,7->12,7->12,8->12,9->11,9->11,10->11,11')  # replay moves: zzd_bot release
        # proof: correct behavior is to consolidate on the economic lead and never take a new neutral
        # city while DefendEconomicLead is active.
        # simHost.queue_player_moves_str(general.player, 'none  none  none  none  none  none  none  none  none  none')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(bot.defend_economy, 'fixture must reproduce the live-game DefendEconomicLead state (bot_defend_economy=True at t614)')
        self.assertIn(WinCondition.DefendEconomicLead, bot.win_condition_analyzer.viable_win_conditions)
        contestedCity = self.get_player_tile(11, 10, simHost.sim, general.player)
        self.assertTrue(contestedCity.isNeutral, 'bot must not take new neutral cities while defending an economic lead - consolidate instead')

# 3f, 8p, 0s
