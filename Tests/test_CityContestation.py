import random
from unittest.mock import patch

from BoardAnalyzer import BoardAnalyzer
from BotModules.BotCombatOps import BotCombatOps
from BotModules.BotProbeHunt import is_enemy_general_unknown
from BotModules.BotRendering import BotRendering
from BotModules.BotSerialization import BotSerialization
from CityAnalyzer import CityAnalyzer
from Models import Move
from Sim.GameSimulator import GameSimulatorHost
from Strategy.WinConditionAnalyzer import WinCondition
from TestBase import TestBase
from base.client.map import MapBase
from bot_ek0x45 import EklipZBot


def _build_move_assertions(simMap: MapBase, specs: list) -> list:
    """
    Converts compact per-turn move specs into the tile list expected by
    GameSimulatorHost.set_move_assertions, so a core proof line can be written
    as coordinates instead of Tile lookups. Each spec entry is one of:

    - None: skip asserting that turn entirely.
    - (x, y): bare destination tile - the source is asserted to be the previous
      entry's concrete destination when there is one (hop chains).
    - ((x, y), (x, y)): assert both source and destination.
    - (srcSpec, destSpec) where a side is a coord or a list/tuple of coords:
      a multi-coord side accepts any of the listed tiles (for moves where more
      than one source/dest is equally correct, or where two different stacks'
      moves may fire in either order).
    """
    def _side(spec):
        if spec is None:
            return None
        if isinstance(spec, tuple) and isinstance(spec[0], int):
            return simMap.At(*spec)
        return [simMap.At(*coord) for coord in spec]

    out = []
    for spec in specs:
        if spec is None:
            out.append(None)
        elif isinstance(spec, tuple) and len(spec) == 2 and not isinstance(spec[0], int):
            out.append((_side(spec[0]), _side(spec[1])))
        else:
            out.append(_side(spec))
    return out


class CityContestationTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_centrality_distances = True
        bot.info_render_city_priority_debug_info = True
        bot.info_render_neutral_city_scores = True
        # bot.info_render_general_undiscovered_prediction_values = True

        return bot

    def test_should_serialize_and_deserialize_city_contestation_history(self):
        mapFile = 'GameContinuationEntries/should_not_play_city_defense_when_city_right_by_general_wtf___tlcZQJVRh---1--161.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)

        city = bot._map.GetTile(2, 13)
        bot.win_condition_analyzer.record_city_capture(city, enemyGeneral.player, turn=149, army=7)
        bot.win_condition_analyzer.record_city_capture(city, general.player, turn=156, army=3)
        bot.win_condition_analyzer.record_city_capture(city, enemyGeneral.player, turn=160, army=2)

        dumped = BotRendering.dump_turn_data_to_string(bot)
        resumeData = {}
        for line in dumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            resumeData[key] = value

        self.assertEqual(
            f'{enemyGeneral.player}:149:7|{general.player}:156:3|{enemyGeneral.player}:160:2',
            resumeData['ot_city_2_13'])

        rawMap.resume_data.update(resumeData)
        reloadHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        reloadBot = self.get_debug_render_bot(reloadHost, general.player)
        reloadCity = reloadBot._map.GetTile(2, 13)

        history = reloadBot.win_condition_analyzer.city_contestation_history[reloadCity]
        self.assertEqual(3, len(history))
        self.assertEqual(enemyGeneral.player, history[-1].player)
        self.assertEqual(160, history[-1].turn)
        self.assertEqual(2, history[-1].army)
        self.assertTrue(reloadBot.cityAnalyzer.is_contested(reloadCity, captureCutoffAgoTurns=20))
        self.assertEqual(3, reloadBot.win_condition_analyzer.get_city_contestation_count(reloadCity))
        self.assertEqual(2, reloadBot.win_condition_analyzer.get_city_contestation_count(reloadCity, within_last_turns=10))

    def test_should_serialize_and_deserialize_city_capture_plan_tiles(self):
        mapFile = 'GameContinuationEntries/should_not_play_city_defense_when_city_right_by_general_wtf___tlcZQJVRh---1--161.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        plannedTiles = {bot._map.GetTile(2, 13), bot._map.GetTile(3, 13), bot._map.GetTile(4, 13)}
        bot.city_capture_plan_tiles = plannedTiles
        bot.city_capture_plan_last_updated = bot._map.turn

        dumped = BotRendering.dump_turn_data_to_string(bot)
        resumeData = {}
        for line in dumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            resumeData[key] = value

        self.assertEqual(BotSerialization.convert_tile_set_to_string(bot, plannedTiles), resumeData['bot_city_capture_plan_tiles'])
        self.assertEqual(str(bot._map.turn), resumeData['bot_city_capture_plan_last_updated'])

        rawMap.resume_data.update(resumeData)
        reloadHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        reloadBot = self.get_debug_render_bot(reloadHost, general.player)
        reloadPlannedTiles = {reloadBot._map.GetTile(2, 13), reloadBot._map.GetTile(3, 13), reloadBot._map.GetTile(4, 13)}

        self.assertEqual(reloadPlannedTiles, reloadBot.city_capture_plan_tiles)
        self.assertEqual(161, reloadBot.city_capture_plan_last_updated)

    def test_should_gather_at_enemy_city_in_sane_way(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_at_enemy_city_in_sane_way___SAsqVqIT3---1--537.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 537, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=537)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,14')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        simHost.reveal_player_general(enemyGeneral.player, general.player, hidden=True)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=40)
        self.assertEqual(map.player_index, winner)
        self.assertNoRepetition(simHost)
        city1 = self.get_player_tile(16, 14, simHost.sim, general.player)
        city2 = self.get_player_tile(16, 15, simHost.sim, general.player)

        self.assertEqual(general.player, city1.player)
        self.assertEqual(general.player, city2.player)

    def test_should_gather_at_enemy_city__should_use_large_tiles__all_armies_off_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_at_enemy_city_in_sane_way__all_armies_off_cities___SAsqVqIT3---1--537.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 537, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=537)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,14')
        simHost.reveal_player_general(enemyGeneral.player, general.player, hidden=True)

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

    def test_should_immediately_recapture_capturable_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_recapture_capturable_cities___Human.exe-TEST__90ca68f5-d013-41a2-b2b6-eb17e96c814a---1--490.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 490, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=490)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        c1 = playerMap.GetTile(10, 9)
        c2 = playerMap.GetTile(11, 10)

        self.assertEqual(general.player, c1.player)
        self.assertEqual(general.player, c2.player)

    def test_should_choose_city_recapture_over_defense_of_further_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_choose_city_recapture_over_defense_of_further_city___Human.exe-TEST__e31e12e0-6703-47b7-80e9-a7b5ad623338---1--491.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 491, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=491)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,7->9,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        c1 = playerMap.GetTile(10, 9)
        c2 = playerMap.GetTile(11, 10)
        c3 = playerMap.GetTile(9, 4)

        self.assertEqual(general.player, c1.player)
        self.assertEqual(general.player, c2.player)
        self.assertEqual(general.player, c3.player)

    def test_should_contest_city_with_no_looping(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_city_with_no_looping___8GfB5bKu6---1--1424.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1424, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1424)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_just_immediately_attack_city_or_expand(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_just_immediately_attack_city_or_expand___ov_IgHZBM---0--189.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 189, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=189)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_immediately_gather_and_hold_this_city_before_exploring_probably(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_consider_this_defending_a_friendly_contested_city_i_think___rETyBtOqf---0--281.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 281, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 9, 1)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=281)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        city = playerMap.GetTile(3, 5)
        city.turn_captured = map.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=26)
        self.assertIsNone(winner)

        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(3, 8)], distance=3, player=general.player), 120, "should pre-gather at least to the closest point in the fog to bait a recapture and keep gather-prepping")

    def test_should_immediately_all_in_gather_hold_one_of_the_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_immediately_all_in_gather_hold_one_of_the_cities___rETyBtOqf---0--295.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 295, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 9, 1)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=295)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,3->7,5->8,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        c1 = playerMap.GetTile(3, 5)
        c2 = playerMap.GetTile(8, 5)
        c1.turn_captured = map.turn
        c2.turn_captured = map.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(3, 6)], distance=3, player=general.player), 80, "should pre-gather at least to the closest point in the fog to bait a recapture and keep gather-prepping")

    def test_should_intercept_51_plus_42_at_the_target_city_not_defend_2_11(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_51_plus_42_at_the_target_city_not_defend_2_11___rETyBtOqf---0--316.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 316, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=316)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->7,4->3,4->3,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        city = playerMap.GetTile(3, 5)

        self.assertEqual(general.player, city.player)

    def test_should_intercept_51_plus_42_at_the_target_city_not_defend_2_11__longer_capture_other(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_51_plus_42_at_the_target_city_not_defend_2_11___rETyBtOqf---0--316.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 316, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=316)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->7,4->3,4->3,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertIsNone(winner)

        city = playerMap.GetTile(3, 5)
        c2 = playerMap.GetTile(1, 4)

        self.assertEqual(general.player, city.player)
        self.assertEqual(general.player, c2.player)

    def test_should_intercept_51_plus_42_at_the_target_city_not_defend_2_11__longer_capture_all_3_longest(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_51_plus_42_at_the_target_city_not_defend_2_11___rETyBtOqf---0--316.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 316, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=316)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->7,4->3,4->3,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        city = playerMap.GetTile(3, 5)
        c2 = playerMap.GetTile(1, 4)
        c3 = playerMap.GetTile(8, 5)

        self.assertEqual(general.player, city.player)
        self.assertEqual(general.player, c2.player)
        self.assertEqual(general.player, c3.player)

    def test_should_reveal_fog_risks_while_loading_up_contested_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for enemyIndicatesTheyAreAttemptingFlank in [False, True]:
            with self.subTest(enemyIndicatesTheyAreAttemptingFlank=enemyIndicatesTheyAreAttemptingFlank):
                mapFile = 'GameContinuationEntries/should_reveal_fog_risks_while_loading_up_contested_cities___2zboMAEbs---1--311.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 311, fill_out_tiles=True)
                map.GetTile(8, 11).reset_wrong_undiscovered_fog_guess()

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=311)

                if not enemyIndicatesTheyAreAttemptingFlank:
                    map.GetTile(11, 9).player = enemyGeneral.player
                    map.GetTile(11, 8).player = enemyGeneral.player
                    rawMap.GetTile(11, 9).player = enemyGeneral.player
                    rawMap.GetTile(11, 8).player = enemyGeneral.player

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '3,8->3,7->4,7->5,7->5,6')
                if enemyIndicatesTheyAreAttemptingFlank:
                    simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  10,9->11,9->11,8->11,7')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
                self.assertIsNone(winner)

                self.assertEqual(general.player, playerMap.GetTile(8, 11).player, 'should probe the fog while contesting the cities')

    def test_should_not_keep_trying_to_take_more_cities__just_defend_the_ones_you_have(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_keep_trying_to_take_more_cities__just_defend_the_ones_you_have___XDtLwOsSk---0--1062.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 1062, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1062)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_keep_trying_to_take_more_cities__just_defend_the_ones_you_have")

    def test_should_not_loop_on_flank_defense_against_far_flank(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_flank_defense_against_far_flank____H2EL3yXK---1--566.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 566, fill_out_tiles=True)
        for i in range(14):
            t = map.GetTile(i, 17)
            if not t.isMountain:
                t.player = enemyGeneral.player
                t.army = 3

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=566)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        playerMap.GetTile(15, 14).turn_captured = map.turn
        playerMap.GetTile(9, 12).turn_captured = map.turn
        bot.cityAnalyzer.owned_contested_cities.add(playerMap.GetTile(15, 14))
        bot.cityAnalyzer.owned_contested_cities.add(playerMap.GetTile(9, 12))

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)

        self.assertNoRepetition(simHost)

    def test_should_recapture_city_when_enemy_runs_from_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recapture_city_when_enemy_runs_from_it___yXvXtstCP---0--249.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 249, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=249)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '18,11->18,10->15,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        city = playerMap.GetTile(19, 12)
        self.assertEqual(general.player, city.player)

    def test_should_defend_forward_contested_en_city_while_capping_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_forward_contested_en_city_while_capping_tiles___yXvXtstCP---0--408.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 408, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=408)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=42)
        self.assertIsNone(winner)

        city = playerMap.GetTile(14, 10)
        city2 = playerMap.GetTile(19, 12)
        city3 = playerMap.GetTile(21, 10)
        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [city, city2, city3], distance=4, player=general.player), 135)
        self.assertPlayerTileCountGreater(simHost, general.player, 100)

    def test_should_instantly_all_in_for_city_contestation(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_instantly_all_in_for_city_contestation___OGhsl6UbO---0--176.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 176, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=176)
        rawMap.GetTile(12, 12).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(15, 14).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(15, 16).reset_wrong_undiscovered_fog_guess()
        rawMap.generals[enemyGeneral.player] = None

        self.begin_capturing_logging()
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertIsNone(winner)

    def test_should_all_in_gather_to_hold_the_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for timespan, expectedArmy in ((35, 45), (20, 20), (30, 33)):
            with self.subTest(timespan=timespan):
                mapFile = 'GameContinuationEntries/should_all_in_gather_to_hold_the_city___ZrBVa2ccE---1--149.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 149, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, 3, 16)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=149)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, 'None')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=timespan)
                self.assertIsNone(winner)

                city = playerMap.GetTile(10, 14)

                self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [city], distance=7, player=general.player), expectedArmy)

    def test_should_not_play_city_defense_when_city_right_by_general_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_play_city_defense_when_city_right_by_general_wtf___tlcZQJVRh---1--161.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        city = playerMap.GetTile(2, 13)
        city.turn_captured = map.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertNotIn(city, bot.win_condition_analyzer.defend_cities)

    def test_should_not_all_in_when_superior_to_just_capture_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_all_in_when_superior_to_just_capture_neutral___Bc8hJdbOH---1--128.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 128, fill_out_tiles=True)
        enemyGeneral.army = 0

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=128)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=13)
        self.assertIsNone(winner)

        city = playerMap.GetTile(0, 11)

        self.assertEqual(general.player, city.player)

    def test_should_defend_city_after_recapture(self):
        for opponentExpands in [True, False]:
            with self.subTest(opponentExpands=opponentExpands):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_defend_city_after_recapture___glKjUk9Yo---1--149.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 149, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=149)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '7,4->7,3')
                if opponentExpands:
                    simHost.queue_player_leafmoves(enemyGeneral.player)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
                self.assertIsNone(winner)

                if not opponentExpands:
                    self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(7, 3)], distance=6, player=general.player), 45, "should have built up a 30 army defense of this city by this point.")
                else:
                    self.assertGreater(playerMap.players[general.player].tileCount, 55, "should have expanded to match")

    def test_should_not_loop_defense_wait_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_defense_wait_move___EzGh3A9qs---0--530.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 530, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=530)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        city = playerMap.GetTile(11, 9)
        self.assertEqual(general.player, city.player)

        # self.assertNoRepetition(simHost)

    def test_should_contest_far_city_on_nearly_even_econ(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_contest_this_city_through_fog_en_tiles___SaRQmDLde---0--384.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 384, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=384)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 19)
        self.assertIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions)
        self.assertIn(city, bot.win_condition_analyzer.contestable_cities)

    def test_should_continue_to_contest_this_city_through_fog_en_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_contest_this_city_through_fog_en_tiles___SaRQmDLde---0--384.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 384, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=384)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertIsNone(winner)

        city = playerMap.GetTile(10, 19)
        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [city], distance=4), 250)
        self.assertIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions)
        self.assertIn(city, bot.win_condition_analyzer.contestable_cities)
        self.assertPlayerTileCountGreater(simHost, general.player, 116)

    def test_should_hold_enough_on_cities_to_not_lose_group(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_hold_enough_on_cities_to_not_lose_group___SIA0U-TNH---1--259.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 259, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=259)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,5->5,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        # turn 276 100 army exactly emerges from fog to take cities
        self.assertGreater(bot.sum_friendly_army_near_or_on_tiles([playerMap.GetTile(4, 5), playerMap.GetTile(5, 4)], distance=3), 100)

# 18f 13p skip1

    def test_should_not_attack_neutral_city_on_discover(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attack_neutral_city_on_discover___a1fytF7_J---0--294.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 294, fill_out_tiles=True)

        map.GetTile(13, 3).army = 0
        map.GetTile(13, 3).player = -1
        map.GetTile(13, 3).army = 45
        map.GetTile(11, 3).reset_wrong_undiscovered_fog_guess()
        map.GetTile(12, 3).reset_wrong_undiscovered_fog_guess()
        map.GetTile(11, 1).reset_wrong_undiscovered_fog_guess()
        map.GetTile(10, 2).reset_wrong_undiscovered_fog_guess()
        map.GetTile(11, 2).reset_wrong_undiscovered_fog_guess()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=294)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertEqual(45, map.GetTile(13, 3).army)

    def test_should_not_loop_on_city_contest_offensive(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_city_contest_offensive___a1fytF7_J---0--465.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 465, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=465)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_not_loop_on_city_contest_offensive__v2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_on_city_contest_offensive__v2___a1fytF7_J---0--474.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 474, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=474)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost)

    def test_should_not_loop_on_not_recently_captured_mid_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_hold_large_contestation___reoSs8lSW---0--501.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 501, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=501)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        cities = [
            playerMap.GetTile(13, 9),
            playerMap.GetTile(17, 9),
            playerMap.GetTile(19, 9),
            playerMap.GetTile(21, 6),
        ]
        # for city in cities:
        #     city.turn_captured = map.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertIsNone(winner)
        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, cities), 300)

        self.assertNoRepetition(simHost)

    def test_should_gather_to_hold_large_contestation(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_hold_large_contestation___reoSs8lSW---0--501.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 501, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=501)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        cities = [
            playerMap.GetTile(13, 9),
            playerMap.GetTile(17, 9),
            playerMap.GetTile(19, 9),
            playerMap.GetTile(21, 6),
        ]
        for city in cities:
            city.turn_captured = map.turn

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertIsNone(winner)
        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, cities), 300)

    def test_should_not_defend_preemptive_when_would_be_behind_on_econ(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_defend_preemptive_when_would_be_behind_on_econ___F-bhF7SYZ---1--185.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 185, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=185)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        self.assertTileDifferentialGreaterThan(-6, simHost)

    def test_should_not_pull_forward_armies_back_to_cities__esp_when_not_winning_on_economy(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_pull_forward_armies_back_to_cities__esp_when_not_winning_on_economy___b4ucQw2N6---1--453.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 453, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 1, 14)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=453)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertIsNone(winner)

        point = playerMap.GetTile(17, 7)
        # self.assertEqual(bot.locked_launch_point, point, "17,7 should become the launch point despite the backwards cities and general that are all fully safe behind the choke.")

        self.assertEqual(107, playerMap.players[general.player].tileCount, "should have capped tiles the whole time...")

    def test_should_not_gather_small_attacks_to_unknown_offensive_targets(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_small_attacks_to_unknown_offensive_targets___Hn8ec1Na9---0--280.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 280, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=280)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost), 24, 'should have expanded mainly')

    def test_should_just_kill_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_just_kill_city___HoN_D3CTW---0--326.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 326, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=326)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        cityA = playerMap.GetTile(12, 17)
        cityB = playerMap.GetTile(14, 17)

        self.assertOwned(general.player, cityA)
        self.assertOwned(general.player, cityB)

    def test_should_contest_city_not_intercept_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_city_not_intercept_it___sOP9TRWO6---0--467.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 467, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=467)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertIsNone(winner)

        city = playerMap.GetTile(4, 9)
        self.assertOwned(general.player, city)

    def test_should_instantly_all_in_cities_in_this_position_out_of_necessity(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_instantly_all_in_cities_in_this_position_out_of_necessity___oN-qqacaD---0--214.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 214, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 16, 14)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=214)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertIsNone(winner)

        self.assertGreater(playerMap.players[general.player].cityCount, 4)
        self.assertLess(playerMap.players[enemyGeneral.player].cityCount, 4)

    def test_should_make_one_move_city_capture_when_no_instant_recap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_make_one_move_city_capture_when_no_instant_recap___1_HRYfRkx---1--204.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 204, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=204)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        city = playerMap.GetTile(5, 8)
        army = bot.get_army_at(city)
        army.last_moved_turn = 198
        army.expectedPaths = []

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertOwned(general.player, city)

    def test_should_sit_on_economic_lead_city_contest(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_sit_on_economic_lead_city_contest___sw1XyL-vy---0--307.txtmap'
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
        city = playerMap.GetTile(13, 6)

        self.assertGreater(city.army, 100)

    def test_should_gather_to_potentially_holdable_contested_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_potentially_holdable_contested_city___fgExr3xbL---0--536.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 536, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=536)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_gather_to_potentially_holdable_contested_city")

    def test_shouldnt_gather_at_unholdable_city_in_even_game(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_gather_at_unholdable_city_in_even_game___wCipq_zxN---0--978.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 978, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=978)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertNotIn('GC 12,2', bot.viewInfo.infoText)

    def test_should_continue_to_contest_all_the_way_to_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_contest_all_the_way_to_capture___3wy8nY6CJ---0--293.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 293, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=293)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,16->6,17  4,11->4,10->6,10->6,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(4, 11)
        self.assertOwned(general.player, city)

    def test_should_contest_en_city_but_then_immediately_recapture_own_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_en_city_but_then_immediately_recapture_own_city___pRJvM4wa2---1--228.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 228, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=228)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,6->10,3->12,3->12,2->15,2->15,3')
        simHost.queue_player_moves_str(general.player, '13,13->12,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        cityA = playerMap.GetTile(12, 13)

        def betweenTurnCheck():
            if playerMap.turn > 229:
                self.assertOwned(general.player, cityA)

        simHost.run_between_turns(betweenTurnCheck)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        cityB = playerMap.GetTile(15, 3)
        self.assertOwned(general.player, cityB)

    def test_should_continue_to_contest_top_city_as_it_is_far_from_enemy_general_and_should_retake_the_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_contest_top_city_as_it_is_far_from_enemy_general_and_should_retake_the_land___g8BCWKV3x---0--640.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 640, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=640)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_continue_to_contest_top_city_as_it_is_far_from_enemy_general_and_should_retake_the_land")

    def test_should_continue_to_contest_cities_or_kill_rapidly_in_massive_army_lead_but_econ_deficit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_to_contest_cities_or_kill_rapidly_in_massive_army_lead_but_econ_deficit___B9nnAUGi_---0--339.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 339, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=339)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '2,11->3,11')
        simHost.queue_player_moves_str(general.player, '9,8->8,8')
        simHost.queue_player_moves_str(enemyGeneral.player, '0,12->1,12->1,11->2,11->2,10->3,10->3,11  4,14->4,14->3,14->3,11')
        # proof
        # simHost.queue_player_moves_str(general.player, '8,8->7,8->7,11->3,11')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_defend_city_in_advance_despite_general_threat_overriding(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_city_in_advance_despite_general_threat_overriding___ukTs1b7Ls---0--386.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 386, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=386)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_defend_city_in_advance_despite_general_threat_overriding")

    def test_should_be_able_to_recapture_painfully_fine_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_recapture_painfully_fine_city___A9vJhurgf---0--209.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 209, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=209)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,8->9,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        city = playerMap.GetTile(9, 9)
        self.assertOwned(general.player, city, 'should immediately recapture this not loop')

    def test_should_contest_over_taking_super_unsafe_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_over_taking_super_unsafe_city___rNZUzIzDB---1--240.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 240, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=240)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_contest_over_taking_super_unsafe_city")

    def test_should_prep_for_the_inevitable_attack_on_at_risk_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prep_for_the_inevitable_attack_on_at_risk_city___rNZUzIzDB---1--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_prep_for_the_inevitable_attack_on_at_risk_city")

    # this is just a bad test, the bot already lost this game and no amount of tweaking the data at this point will convince it its a good idea to retake that city. Because at this point, it's not.
    # def test_should_contest_city_that_got_captured(self):
    #     debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
    #     mapFile = 'GameContinuationEntries/should_contest_city_that_got_captured___toBfrn5Br---1--381.txtmap'
    #     map, general, enemyGeneral = self.load_map_and_generals(mapFile, 381, fill_out_tiles=True)
    #
    #     rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=381)
    #
    #     self.enable_search_time_limits_and_disable_debug_asserts()
    #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
    #     simHost.queue_player_moves_str(enemyGeneral.player, 'None')
    #     bot = self.get_debug_render_bot(simHost, general.player)
    #     playerMap = simHost.get_player_map(general.player)
    #
    #     self.begin_capturing_logging()
    #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
    #     self.assertNoFriendliesKilled(map, general)
    #     city = playerMap.GetTile(10, 10)
    #     self.assertOwned(general.player, city, 'shouldnt just stand there watching this city tick up...')
    def test_should_split_large_army_between_two_enemy_cities_rather_than_repeat_abandoning(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for (name, pathAdd, numTurns) in [('defense split', '', 3), ('contest split', 'None  None  ', 5)]:
            with self.subTest(name):
                mapFile = 'GameContinuationEntries/should_split_large_army_between_two_enemy_cities_rather_than_repeat_abandoning___tvKEijxAX---1--997.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 987, fill_out_tiles=True)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=987)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '5,15->8,15  10,13->8,13')
                simHost.queue_player_moves_str(general.player, pathAdd + '8,14->8,13')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=numTurns)
                self.assertGreater(map.GetTile(8, 13).army, 48)
                self.assertGreater(map.GetTile(8, 15).army, 48)
                self.assertOwned(general.player, map.GetTile(8, 13), 'shoulda capped')
                self.assertOwned(general.player, map.GetTile(8, 15), 'shoulda capped')

    def test_should_not_try_to_contest_city_infinity_far_away_throwing_away_econ(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_try_to_contest_city_infinity_far_away_throwing_away_econ___KJgYi9mKg---0--297.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 297, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=297)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(10, simHost)



    def test_should_finish_recapturing_own_cities_what_the_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_finish_recapturing_own_cities_what_the_fuck___RpwloecEO---1--487.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 487, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=487)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,15->12,15->13,15z  12,15->12,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(12, 14)
        self.assertOwned(13, 15)

    def test_should_value_city_contesting_same_as_city_defense_and_prio_double_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_value_city_contesting_same_as_city_defense_and_prio_double_cities___UUX-527mu---0--736.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 736, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=736)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_value_city_contesting_same_as_city_defense_and_prio_double_cities")

    def test_should_not_route_around_enemy_army_when_recapturing_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_route_around_enemy_army_when_recapturing_cities___FS-LDOoCI---0--503.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 503, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=503)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(16, 14)

# 22f 18p
# 21f 20p
# 18f 23p
# 21f 21p
# 21f 22p
# 28f 16p (interception breaking things probably)
# 31f 26p - 26-07-07 after "fixing" our city contest recaptures not going through an army between the recapturing army and the target city (when that army is a threat kinda?)
    def test_should_split_army_to_recapture_city_and_still_block_threat(self):
        # Repro from Human.exe-1v1-2026-11-14_05-28-17---0NnTBdYkn turn 688:
        # enemy walks 7,8->11,8->11,10->12,10 and takes our city while an a77
        # threat sits inbound at 6,6 threatening the general at 5,4. The bot
        # oscillated between going for the recapture and pulling the whole 118
        # stack back for threat defense, so the city was never retaken. Correct
        # play is to split: enough army recaptures 12,10 while the rest stays
        # on the threat blocking tiles. Correct play takes 13 turns end to end
        # (split at ~t690, straight march down the corridor, city retaken at
        # t700); 14 turns leaves no room for a split-then-cycle detour.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_army_to_recapture_city_and_still_block_threat___0NnTBdYkn---1--688.txtmap'
        trueMapFile = 'GameContinuationEntries/should_split_army_to_recapture_city_and_still_block_threat___0NnTBdYkn---1--688.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 688, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=688)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,8->11,8->11,10->12,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertNoFriendliesKilled(map, general)

        #proof: the recapture must come from actually splitting the 118 on a
        # threat-blocking tile (7,4 or 7,5 hold ~56-59 vs the 6,6 threat) - a
        # move_half out of that corridor is the mechanical proof, not just
        # 'city eventually owned'.
        blockCorridorSources = {playerMap.GetTile(7, 4), playerMap.GetTile(7, 5)}
        splitMoves = [
            m for m in simHost.sim.players[general.player].move_history
            if m is not None and m.move_half and m.source in blockCorridorSources]
        self.assertGreater(
            len(splitMoves), 0,
            'expected a move_half split out of the 7,4/7,5 threat-blocking corridor - '
            'no split means the bot either cycled the whole stack back for defense or abandoned the block')

        self.assertOwnedXY(12, 10, 'bot should have recaptured city 12,10 within 14 turns by splitting the 118 and marching straight down the corridor - splitting then cycling back and forth is not a pass')

        # the live game oscillated 7,5->8,5 / 8,5->7,5 for 25+ turns; incidental re-gathers can move a tile a few times, but not a sustained shuttle
        self.assertNoRepetition(simHost, minForRepetition=3)

        defenseArmy = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(7, 4), playerMap.GetTile(8, 5)], distance=3, player=general.player)
        self.assertGreater(defenseArmy, 30, 'bot should have left enough army on the blocking tiles to defend against the inbound 6,6 threat')

    def test_should_retake_lost_city_instead_of_idling(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_retake_lost_city_instead_of_idling___qIK4nU3c1---1--484.txtmap'
        trueMapFile = 'GameContinuationEntries/should_retake_lost_city_instead_of_idling___qIK4nU3c1---1--484.truemap.txtmap'

        for enPath, expectedTail in [
            (
                # most city-aggressive form: the enemy takes 13,17 (~t491),
                # sweeps east through our city 15,20, then dives at the general.
                # Core proof: the ~100a corridor stack marches back down 13,x,
                # retakes 13,17 en passant once the enemy abandons it, then keeps
                # chasing east to retake 15,20 behind the stack.
                '11,12->11,13->11,14->11,15->11,16->11,17->12,17->13,17->16,17->16,20->15,20->15,21->10,21',
                [
                    None,                                    # t490 filler is fine while the enemy is still on the city
                    ((13, 21), (13, 20)),                   # t491 march back out
                    ((13, 20), (13, 19)),                   # t492
                    ((13, 19), (13, 18)),                   # t493
                    ((13, 18), (13, 17)),                   # t494 retake the abandoned city
                    # t495-t499: the chase converges east and retakes 15,20 behind the enemy. A
                    # doomed-tail reinforcement (8,21->9,21->10,21) may interleave once - it is a
                    # real defense move on the enemy's actual approach path, not a poke - but the
                    # chase must still land the retake before the window closes.
                    ([(13, 17), (8, 21)], [(14, 17), (13, 18), (9, 21)]),   # t495 chase east or reinforce
                    ([(13, 17), (14, 17), (13, 18), (8, 21), (9, 21)], [(14, 17), (13, 18), (14, 18), (9, 21), (10, 21)]),  # t496
                    ([(14, 17), (13, 18), (14, 18), (9, 21), (10, 21)], [(14, 18), (14, 19), (10, 21), (10, 20)]),  # t497 chase resumes
                    ([(14, 18), (14, 19), (10, 21)], [(14, 19), (14, 20), (10, 20)]),   # t498 chase down the corridor
                    ([(14, 19), (14, 20), (10, 20)], [(14, 20), (15, 20), (10, 19)]),   # t499 retake 15,20 behind it
                ],
            ),
            (
                # most general-aggressive: the corridor stack has to fall back
                # and reinforce the general corridor before the enemy arrives.
                '11,12->11,18->10,18->10,21',
                [
                    ((13, 21), (12, 21)),                   # t490 retreat toward the general
                    ((12, 21), (11, 21)),                   # t491
                    ((11, 21), (10, 21)),                   # t492
                    ((10, 21), (10, 20)),                   # t493
                ],
            ),
            (
                # double-back form: reinforce the general, march back down while
                # the garrison sidesteps the doubled-back stack, then finish.
                '11,12->11,17->13,17->11,17->11,18->10,18->10,21',
                [
                    None,                                    # t490 filler is fine
                    # t491-t496: the corridor march and the general reinforcement interleave in
                    # either order - reinforce-first (8,21->9,21->10,21 then march) and march-first
                    # (13,21->13,20->13,19... then sidestep) both complete the same proof. The enemy
                    # reaches the general's corridor ~4 turns later either way, so the order is free.
                    ([(8, 21), (13, 21)], [(9, 21), (13, 20)]),          # t491 reinforce OR start the march
                    ([(8, 21), (9, 21), (13, 21), (13, 20)], [(9, 21), (10, 21), (13, 20), (13, 19)]),   # t492 the other half or march continues
                    ([(9, 21), (13, 21), (13, 20), (13, 19), (10, 21)], [(10, 21), (13, 20), (13, 19), (13, 18), (10, 20)]),  # t493 march progress or garrison sidestep
                    ([(13, 20), (13, 19), (10, 21), (13, 18), (9, 21)], [(13, 19), (13, 18), (10, 20), (13, 17), (10, 21)]),  # t494 march continues, sidestep, or reinforce continues
                    ([(13, 19), (13, 18), (10, 21), (10, 20), (10, 22)], [(13, 18), (13, 17), (10, 20), (10, 19), (10, 21)]),  # t495 retake, sidestep, or another tile merges into the general
                    ([(13, 18), (10, 20), (13, 19), (10, 21)], [(13, 17), (10, 19), (13, 18), (10, 20)]),  # t496 retake or sidestep finish
                    ([(13, 18), (10, 20), (13, 19)], [(13, 17), (10, 19), (13, 18)]),  # t497 retake, sidestep finish, or march resumes
                    # t498 left unasserted - in the march-first order the retake already landed and
                    # the stack chases the doubled-back enemy instead; the end-state asserts still
                    # require owning 13,17, so either order must complete the proof's outcome.
                ],
            ),
        ]:
            with self.subTest(enPath=enPath):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 484, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=484)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(0, enPath)  # most aggressive form of this
                # simHost.queue_player_moves_str(general.player, '8,12->8,11  12,21->13,21->13,20->13,21->13,20->13,21  none  13,21->12,21z')  # replay line for Human.exe
                # proof: the ~100a stack on the 13,20/13,21 corridor marches straight up the
                # 13,x column and retakes 13,17 four turns after the enemy abandons it east
                # simHost.queue_player_moves_str(general.player, '13,20->13,19->13,18->13,17')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                # core proof moves for this enemy route - the first deviation fails
                # immediately instead of surfacing as an end-state ownership assert.
                # Shared trunk through t489 (all three routes produce the same line):
                # consolidate the corridor stack, gather up the general corridor,
                # then pull the stack back up while the threat is still marching.
                simHost.set_move_assertions(
                    _build_move_assertions(
                        map,
                        [
                            None,                            # t484 econ pick
                            ((12, 21), (13, 21)),           # t485 consolidate the corridor stack
                            ((13, 21), (13, 20)),           # t486
                            ((6, 21), (7, 21)),             # t487 gather up the general corridor
                            ((7, 21), (8, 21)),             # t488
                            ((13, 20), (13, 21)),           # t489 pull up while the threat is live
                        ]
                        + expectedTail))

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
                self.assertNoFriendliesKilled(map, general)

                # Repro of Human.exe-1v1-2026-11-17_05-23-54---qIK4nU3c1 turns 484-500.
                # Live play oscillated 13,21<->13,20 while the enemy marched on city
                # 13,17, the repetition-breaker suicided the city garrison into the 149a
                # stack at t490, a BLOCK-SPLIT committed 13,21 as a garrison at t491 and
                # then the post-selection funnel suppressed every subsequent pick with a
                # bare `return None` - the bot PASSED 46 consecutive turns (t492-537)
                # while the enemy walked an 80a stack up to the general at 10,21.
                self.assertNoRepetition(simHost, minForRepetition=3, repetitionPlayer=general.player)

                # not a single duplicate (source,dest) move inside the 4-turn repetition
                # window the in-game BotRepetition detector uses - a repeat means a stack
                # was sent somewhere, dragged back or split, and re-sent. Corridor pairs
                # CAN legitimately re-fire once the context changes (13,21->13,20 at t491
                # is the retake march, 5 turns after the t486 gather shuffle, and the only
                # route south runs through 13,20).
                seenMoves: dict[tuple[int, int, int, int], int] = {}
                duplicates: list[str] = []
                noneTurns: list[int] = []
                for turnIdx, appliedMove in enumerate(simHost.sim.players[general.player].move_history):
                    if appliedMove is None:
                        noneTurns.append(484 + turnIdx)
                        continue
                    moveKey = (appliedMove.source.x, appliedMove.source.y, appliedMove.dest.x, appliedMove.dest.y)
                    if moveKey in seenMoves and turnIdx - seenMoves[moveKey] <= 4:
                        duplicates.append(
                            f'{appliedMove.source}->{appliedMove.dest} played again on turn {484 + turnIdx} '
                            f'({turnIdx - seenMoves[moveKey]} turns after turn {484 + seenMoves[moveKey]})')
                    seenMoves[moveKey] = turnIdx
                self.assertEqual(
                    [],
                    duplicates,
                    'duplicate (source,dest) moves inside the 4-turn window indicate split/unsplit/rejoin thrash')
                self.assertEqual(
                    [],
                    noneTurns,
                    'bot passed turns in this window - the funnel must never suppress a pick into a bare None (live: 46 dead turns t492-537)')

                # the enemy abandons 13,17 east around t491-494 leaving ~4a; a moving bot
                # retakes it well inside the window instead of watching for 46 turns
                self.assertOwnedXY(13, 17, 'bot should have retaken city 13,17 quickly once the enemy moved on')
                self.assertOwnedXY(15, 20, 'bot should have intercepted')

    def test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_retake_lost_city_instead_of_idling___qIK4nU3c1---1--484.txtmap'
        trueMapFile = 'GameContinuationEntries/should_retake_lost_city_instead_of_idling___qIK4nU3c1---1--484.truemap.txtmap'

        for enPath, expectedTail in [
            # replay moves
            (
                # loop first: the enemy sweeps west through 7,x, grabs 7,16 and
                # loops back east through 11,16 toward our city+general. Core
                # proof tail: the corridor stack chases 12,17->12,16->11,16 and
                # meets it at 11,16 three turns before it returns to our city.
                '13,10->13,11->11,11->11,14->7,14->7,16->11,16->11,17->12,17->13,17->13,21->10,21',
                [
                    ((12, 17), (12, 16)),                   # t492 keep chasing west
                    ((12, 16), (11, 16)),                   # t493 intercept its return at 11,16
                ],
            ),
            (
                # attack general looping left around mountains: the enemy comes
                # down the 8,x corridor. Core proof tail: the west stack must
                # step onto the corridor at once (either stack's move may go
                # first) and be advancing down it by t493.
                '13,10->13,11->11,11->11,14->11,15->11,16->8,16->8,21->10,21',
                [
                    ([(12, 17), (7, 17)], [(11, 17), (8, 17)]),  # t492 chase west OR start the west-stack intercept
                    (None, [(8, 17), (8, 16)]),                  # t493 the west intercept must be advancing either way
                ],
            ),
            (
                '13,10->13,11->11,11->11,14->11,15->11,18->8,18->8,21->10,21',  # attack general looping left around mountains AFTER down
                [((12, 17), (11, 17))],
            ),
            (
                '13,10->13,11->11,11->11,14->11,15->11,16->11,17->12,17->13,17->13,21->10,21',  # attack general looping around city
                [((12, 17), (11, 17))],
            ),
            (
                '13,10->13,11->11,11->11,14->11,15->11,16->11,17->12,17->13,17  10,15->10,14  8,7->9,7  4,12->4,13  8,6->9,6  11,6->10,6  13,17->14,17->15,17->15,18->14,18',  # replay moves: zzd_bot release
                [((12, 17), (11, 17))],
            ),
            (
                '13,10->13,11->11,11->11,21->10,21',  # attack general immediately
                [((12, 17), (11, 17))],
            ),
            (
                '13,10->13,11->11,11->11,14->11,15->11,16->11,17->12,17->16,17->16,20->15,20->15,21->10,21',  # attack other city and then general after looping around city
                [((12, 17), (11, 17))],
            ),
            (
                '13,10->13,11->11,11->11,14->11,15->11,16->11,17->12,17->13,17->11,17->11,21->10,21',  # attack general to left after city
                [((12, 17), (11, 17))],
            ),
        ]:
            with self.subTest(enPath=enPath):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 484, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=484)

                # give us 5 more moves to properly assert an intercept/defense.
                map.At(11, 12).army = 2
                map.At(13, 10).army = 152
                rawMap.At(11, 12).army = 2
                rawMap.At(13, 10).army = 152

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                # replay moves for the 16 turns after turn 484
                simHost.queue_player_moves_str(0, enPath)
                # simHost.queue_player_moves_str(general.player, '8,12->8,11  12,21->13,21->13,20->13,21->13,20->13,21  none  13,21->12,21z')  # replay line for Human.exe
                # proof: the ~100a stack on the 13,20/13,21 corridor marches straight up the
                # 13,x column and retakes 13,17 four turns after the enemy abandons it east
                # simHost.queue_player_moves_str(general.player, '12,21->13,21->13,20->13,17->12,17->12,16->11,16')
                # if enPath == '13,10->13,11->11,11->11,14->7,14->7,16->11,16->11,17->12,17->13,17->13,21->10,21':
                #     simHost.queue_player_moves_str(general.player, '11,16->8,16')  # EXTRA proof because the bot STILL misbehaves after proof line in the loop left case and plays retarded defensive moves instead of intercepting...

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                # core proof moves for this enemy route - the first deviation fails
                # immediately instead of surfacing as an end-state ownership assert.
                # Shared trunk through t491 (all eight routes produce the same line):
                # march the corridor stack down, retake the city, gather the
                # general corridor, then chase west off the city.
                simHost.set_move_assertions(
                    _build_move_assertions(
                        map,
                        [
                            ((13, 20), (13, 19)),           # t484 march the corridor stack down
                            ((13, 19), (13, 18)),           # t485
                            ((8, 21), (9, 21)),             # t486 gather the general corridor
                            ((9, 21), (10, 21)),            # t487
                            ((13, 18), (13, 17)),           # t488 retake the city
                            ((10, 21), (11, 21)),           # t489 garrison shuffles east
                            ((11, 21), (11, 20)),           # t490
                            ((13, 17), (12, 17)),           # t491 chase west off the city
                        ]
                        + expectedTail))

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
                self.assertNoFriendliesKilled(map, general)

                # Repro of Human.exe-1v1-2026-11-17_05-23-54---qIK4nU3c1 turns 484-500.
                # Live play oscillated 13,21<->13,20 while the enemy marched on city
                # 13,17, the repetition-breaker suicided the city garrison into the 149a
                # stack at t490, a BLOCK-SPLIT committed 13,21 as a garrison at t491 and
                # then the post-selection funnel suppressed every subsequent pick with a
                # bare `return None` - the bot PASSED 46 consecutive turns (t492-537)
                # while the enemy walked an 80a stack up to the general at 10,21.
                self.assertNoRepetition(simHost, minForRepetition=3, repetitionPlayer=general.player)

                # not a single duplicate (source,dest) move inside the 4-turn repetition
                # window the in-game BotRepetition detector uses - a repeat means a stack
                # was sent somewhere, dragged back or split, and re-sent. Corridor pairs
                # CAN legitimately re-fire once the context changes (13,21->13,20 at t491
                # is the retake march, 5 turns after the t486 gather shuffle, and the only
                # route south runs through 13,20).
                seenMoves: dict[tuple[int, int, int, int], int] = {}
                duplicates: list[str] = []
                noneTurns: list[int] = []
                for turnIdx, appliedMove in enumerate(simHost.sim.players[general.player].move_history):
                    if appliedMove is None:
                        noneTurns.append(484 + turnIdx)
                        continue
                    moveKey = (appliedMove.source.x, appliedMove.source.y, appliedMove.dest.x, appliedMove.dest.y)
                    if moveKey in seenMoves and turnIdx - seenMoves[moveKey] <= 4:
                        duplicates.append(
                            f'{appliedMove.source}->{appliedMove.dest} played again on turn {484 + turnIdx} '
                            f'({turnIdx - seenMoves[moveKey]} turns after turn {484 + seenMoves[moveKey]})')
                    seenMoves[moveKey] = turnIdx
                self.assertEqual(
                    [],
                    noneTurns,
                    'bot passed turns in this window - the funnel must never suppress a pick into a bare None (live: 46 dead turns t492-537)')

                # the enemy abandons 13,17 east around t491-494 leaving ~4a; a moving bot
                # retakes it well inside the window instead of watching for 46 turns
                self.assertOwnedXY(13, 17, 'bot should have retaken city 13,17 quickly once the enemy moved on')
                self.assertOwnedXY(15, 20, 'bot should have intercepted and recaptured')
                self.assertOwnedXY(7,17, 'bot should have intercepted early not let opp run around')
                self.assertOwnedXY(7, 16, 'bot should have intercepted and recaptured')
                self.assertOwnedXY(8, 19, 'bot should have intercepted and recaptured')

    def test_should_split_recapture_both_contested_cities_off_common_tile(self):
        # Repro of Human.exe-1v1-2026-11-18_07-33-56---1DYwJ6vgp turn 656.
        # The enemy just contested our two cities 11,16 and 13,17 and parked a
        # b19 stack on 13,16 - the tile on the shortest path to BOTH cities.
        # Live, the bot moved the 137 stack one step (15,15->15,16) then dropped
        # the recapture for 7 turns of "THREAT DEFENSE" shuffling
        # (8,6->8,7->9,7->9,8->9,9 and 17,x intercepts) while the enemy stack
        # walked 13,16->12,16->11,16->11,15->...->11,10 and even retook our
        # freshly-recaptured city 11,10 on t663. Correct play: march the 137
        # through 13,16 (killing the 19 en route so it cannot hang around to
        # re-take the cities later), then split on that common tile - half to
        # city 13,17, the rest through 12,16 to city 11,16. Six turns end to end.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_recapture_both_contested_cities_off_common_tile___1DYwJ6vgp---0--656.txtmap'
        trueMapFile = 'GameContinuationEntries/should_split_recapture_both_contested_cities_off_common_tile___1DYwJ6vgp---0--656.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 656, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=656)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 656
        # simHost.queue_player_moves_str(general.player, '15,15->15,16  8,6->8,7->9,7->9,8->9,9  18,11->17,11  17,10->17,11->17,12  15,16->14,16->13,16')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '13,16->12,16->11,16->11,15->11,14->11,13->11,12->11,11->11,10  10,1->11,1  13,0->12,0')  # replay moves: zzd_bot release
        # proof: the 137 marches 15,15->15,16->13,16 (the b19 has already walked
        # to 12,16 by then), splits half onto city 13,17, and the rest goes
        # 13,16->12,16->11,16 to retake the second city. 6 turns total.
        # simHost.queue_player_moves_str(general.player, '15,15->15,16->13,16->13,17z  13,16->11,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (map.At(15, 15), map.At(15, 16)),
            map.At(14, 16),
            map.At(13, 16),
            map.At(13, 17),
            (map.At(13, 16), map.At(12, 16)),
            map.At(11, 16),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(13, 17, 'bot should recapture contested city 13,17 with the split half')
        self.assertOwnedXY(11, 16, 'bot should recapture contested city 11,16 with the remaining half')
        self.assertOwnedXY(13, 16, 'bot should hold the common tile 13,16 - leaving it to the enemy lets the stack re-contest both cities')

    def test_should_split_off_threatened_city_to_recapture_city(self):
        # Repro of Human.exe-1v1-2026-11-18_07-33-56---1DYwJ6vgp turn 671.
        # We just took enemy city 11,16 with a 115 stack while the enemy took
        # our city 13,17 the same turn. The bot marched the WHOLE 115 off
        # 11,16 to retake 13,17, leaving aC1 - the enemy b4 at 12,15 walked
        # 12,15->11,15->11,16 and recaptured it (live replay shows exactly
        # this). Correct play is a move_half off the city: ~57 still crushes
        # bC4 three hops later while ~58 holds the city against the ~4-army
        # enemy stacks adjacent to it.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.txtmap'
        trueMapFile = 'GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 671, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=671)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # proof
        # simHost.queue_player_moves_str(general.player, '11,16->12,16z->13,16->13,17')
        # simHost.queue_player_moves_str(general.player, '11,16->12,16->13,16->12,16->11,16->11,17->12,17')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '8,0->8,1  12,15->11,15->11,16  10,1->11,1->11,2  13,17->12,17')  # replay moves: zzd_bot release
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (map.At(11, 16), map.At(12, 16)),  # half split off the threatened city, garrison holds
            map.At(13, 16),
            map.At(13, 17),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        self.assertOwnedXY(11, 16, 'bot must keep city 11,16 - vacating it lets the enemy recapture it with 12,15->11,15->11,16')
        self.assertOwnedXY(13, 17, 'bot should recapture city 13,17 with the half that split off 11,16')

    def test_should_double_split_off_threatened_city_to_recapture_city(self):
        # Variant of the t671 repro where the enemy garrison on 13,17 is too
        # big for a single move_half (~57 sent) to take it. Correct play is to
        # split a SECOND half off 11,16 on turn 2 (the two halves merge at
        # 12,16, sending ~3/4 of the army = ~86) and capture on turn 4, still
        # leaving ~29 on the city - more than enough vs the ~4-army enemy
        # stacks threatening it.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.txtmap'
        trueMapFile = 'GameContinuationEntries/should_split_off_threatened_city_to_recapture_city___1DYwJ6vgp---0--671.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 671, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=671)

        # 13,17 is visible from our a1 at 13,16 so bot vision reads the real
        # garrison; 70 defeats the ~55 a single half delivers but falls to the
        # ~84 a double split sends on turn 4.
        map.GetTile(13, 17).army = 70

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # proof
        # simHost.queue_player_moves_str(general.player, '11,16->12,16z  11,16->12,16z  12,16->13,16->13,17')
        # simHost.queue_player_moves_str(general.player, '11,16->12,16->13,16->12,16->11,16->11,17->12,17')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '8,0->8,1  12,15->11,15->11,16  10,1->11,1->11,2  13,17->12,17')  # replay moves: zzd_bot release
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            (map.At(11, 16), map.At(12, 16)),  # first half - 13,17's 70 garrison is too big for one split
            (map.At(11, 16), map.At(12, 16)),  # second half merges on 12,16 -> ~3/4 of the army goes
            map.At(13, 16),
            map.At(13, 17),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        self.assertOwnedXY(11, 16, 'bot must keep city 11,16 - vacating it lets the enemy recapture it with 12,15->11,15->11,16')
        self.assertOwnedXY(13, 17, 'bot should recapture city 13,17 by double-splitting 3/4 of the army off 11,16')

    def test_should_capture_and_contest_city_3_17_when_winning(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_and_contest_city_3_17_when_winning___X3Xn0OPgU---6--88.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_and_contest_city_3_17_when_winning___X3Xn0OPgU---6--88.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 88, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 88
        simHost.queue_player_moves_str(1, '4,6->5,6->6,6->6,5->6,4->7,4->7,3->8,3->8,4->8,5->8,6->9,6->9,5->10,5->11,5->12,5->13,5  none  8,6->9,6->9,7->10,7  none  6,5->7,5  6,6->7,6  none  6,7->6,8')  # replay moves: gumba da
        simHost.queue_player_moves_str(2, 'none  8,24->7,24->7,23->7,22->7,21->7,20->6,20->6,19->6,18  none  none  3,17->4,17->5,17->6,17->7,17  12,24->12,23->11,23->11,22->10,22->9,22->9,23->9,24->8,24->8,23->7,23')  # replay moves: reetrre
        simHost.queue_player_moves_str(4, '24,17->23,17->22,17  none  none  none  none  27,23->28,23->28,22->28,21->27,21->26,21->26,20->25,20->26,20->26,19->26,18->26,17->25,17->24,17->23,17->22,17->22,16->21,16->21,17->21,18')  # replay moves: vitusc
        simHost.queue_player_moves_str(5, '20,1->19,1->18,1->17,1->16,1->15,1->14,1->13,1->12,1->11,1->10,1->9,1->8,1->8,2->8,3  none  19,1->19,2  17,1->17,2  16,1->16,2  15,1->15,2  14,1->14,2  13,1->13,2  12,1->12,2  11,1->11,2  10,1->10,2  9,1->9,0')  # replay moves: qvdb84
        # simHost.queue_player_moves_str(general.player, '4,17->5,17->6,17->6,18->6,19  9,12->8,12->8,13  6,19->7,19->6,19  8,13->7,13->7,14->7,15->6,15  3,15->4,15->5,15  6,15->5,15->4,15->3,15->3,16->3,17  5,12->6,12  11,16->10,16  6,12->7,12  9,10->9,11  10,16->10,15->9,15')  # replay line for Human.exe
        simHost.queue_player_moves_str(7, '18,8->19,8->20,8->21,8->22,8->23,8->24,8->25,8->25,7->25,6  none  none  none  none  none  none  none  none  none  none  13,7->13,8->13,9->14,9->15,9->16,9->17,9')  # replay moves: tinspin54321
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # proof: 4,17->3,17 captures the 6-army green city with the adjacent 11-army tile in ONE turn.
        # simHost.queue_player_moves_str(general.player, '4,17->3,17')
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(3, 17, 'bot must capture green city 3,17 (6 army) with the adjacent 11-army tile at 4,17 in a single turn - it is trivially capturable and contesting green cities is the 1v1-winning play')

    def test_should_hold_both_cities_with_rear_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_hold_both_cities_with_rear_army___Ptog4aZpD---1--777.txtmap'
        trueMapFile = 'GameContinuationEntries/should_hold_both_cities_with_rear_army___Ptog4aZpD---1--777.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 777, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=777)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 14 turns after turn 777
        simHost.queue_player_moves_str(0, '9,11->9,12->8,12->7,12->6,12->5,12->5,13->5,14->4,14->3,14->2,14->2,13->1,13->1,12')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '8,3->9,3->8,3->7,3->7,4->8,4->8,5->9,5  3,7->3,8->3,9->2,9->2,10->2,11->1,11->1,12')  # replay line for Human.exe
        # proof: keep the first replay move, then gather from the rear to meet the dive and retake both cities.
        # simHost.queue_player_moves_str(general.player, '8,3->9,3  2,6->2,7->3,7->3,8->3,9->2,9->2,10->2,11->1,11->1,12->1,13->2,13  3,15->3,14  none')
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=14)
        self.assertNoFriendliesKilled(map, general)
        for city in (map.At(2, 13), map.At(3, 14)):
            with self.subTest(city=city):
                self.assertOwned(general.player, city)

    # Live game Human.exe-ffa-2026-12-08_16-26-23---6m_FEwuEN turn 824: with
    # the enemy general still unknown and the losing all-in latched, the old
    # probe explicitly targeted discovered enemy city (10,14) - the probe's
    # city-target preference made it the committed objective, not incidental
    # transit - and sent the 127-stack at (11,14) straight onto it. The
    # corrected rule makes every non-general non-team city impassable to the
    # probe: never a target and never a transit tile. WCA diagnostics on the
    # real board produce KillAllIn (not ContestEnemyCity), so losing all-ins
    # do not reopen city planning at all. City captures in a winning all-in
    # belong to an executable WCA contest plan only.
    def test_should_not_capture_cities_while_probe_hunting_in_losing_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # Pin adjacency ordering / island ids and the RNG seed so probe path
        # tie-breaks are stable regardless of which tests ran before this
        # continuation (same convention as the imported AllIn repros).
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_leave_enemy_city_capture_to_city_planning___6m_FEwuEN---1--824.txtmap'
        trueMapFile = 'GameContinuationEntries/should_leave_enemy_city_capture_to_city_planning___6m_FEwuEN---1--824.truemap.txtmap'
        map, general, _ = self.load_map_and_generals(trueMapFile, 824, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=824)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 824
        # proof: the losing-all-in probe keeps hunting non-city fog every turn
        # while enemy city (10,14) stays theirs - no probe route may touch it.
        # simHost.queue_player_moves_str(general.player, '11,14->11,13  11,13->11,12->10,12->9,12')
        # simHost.queue_player_moves_str(general.player, '11,14->10,14  9,13->9,12->7,12')  # replay line for Human.exe
        enemyPlayer = self.get_player_index_by_name(map, 'hmmmk')
        simHost.queue_player_moves_str(enemyPlayer, 'none  none  none  11,11->11,12')  # replay moves: hmmmk
        bot = self.get_debug_render_bot(simHost, general.player)

        # Per-turn behavioral contract while losing: the losing all-in stays
        # latched, WCA stays frozen without ContestEnemyCity (city planning
        # does not reopen), the enemy keeps city (10,14), and the probe keeps
        # producing real non-city moves whose destinations skip every
        # non-general enemy/neutral city.
        probeTurns: list[tuple[int, Move]] = []
        nonCityProbeMoves = 0

        def watch_losing_hunt() -> None:
            nonlocal nonCityProbeMoves
            self.assertTrue(bot.is_all_in_losing,
                            f't{simHost.sim.turn}: losing all-in must stay latched while the probe hunts')
            self.assertNotIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions,
                             f't{simHost.sim.turn}: losing all-in must not reopen city contestation')
            self.assertOwned(enemyPlayer, map.At(10, 14),
                             f't{simHost.sim.turn}: enemy city (10,14) must not be captured while losing')
            probeLine = next((line for line in bot.viewInfo.infoLines if line.startswith('PROBE-HUNT move ')), None)
            if probeLine is None:
                return
            move = simHost.sim.moves[general.player]
            if move is not None:
                probeTurns.append((simHost.sim.turn, move))
                dest = move.dest
                self.assertFalse(
                    dest.isCity and not dest.isGeneral and not map.is_tile_on_team_with(dest, general.player),
                    f't{simHost.sim.turn}: probe move {move} lands on non-team city {dest} - probes never capture cities')
                if not dest.isCity:
                    nonCityProbeMoves += 1

        simHost.run_between_turns(watch_losing_hunt)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(nonCityProbeMoves, 0,
                           f'expected at least one real non-city probe move, got probe turns {probeTurns}')

    # Live game Human.exe-ffa-2026-12-08_16-26-23---6m_FEwuEN turn 905: the
    # bot had just captured enemy city (24,18) with a 633-stack while losing
    # the all-in. Under the no-probe-cities rule the must-kill probe may take
    # that stack and keep hunting - there is NO garrison guarantee in a
    # must-kill all-in (the earlier city-recovery design is gone), but the
    # probe must still never path through or capture hostile cities, and city
    # planning stays frozen (no ContestEnemyCity while losing).
    def test_should_keep_hunting_instead_of_garrisoning_city_in_losing_all_in(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # Pin adjacency ordering / island ids and the RNG seed so probe path
        # tie-breaks are stable regardless of which tests ran before this
        # continuation (same convention as the imported AllIn repros).
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_keep_newly_captured_city_while_contesting___6m_FEwuEN---1--905.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_newly_captured_city_while_contesting___6m_FEwuEN---1--905.truemap.txtmap'
        map, general, _ = self.load_map_and_generals(trueMapFile, 905, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=905)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 12 turns after turn 905
        # proof: the must-kill probe keeps hunting non-city fog every turn -
        # it may leave the just-taken (24,18) stack probing (no garrison is
        # owed in a must-kill) but no route may touch a hostile city.
        # simHost.queue_player_moves_str(general.player, '24,18->23,18  23,18->23,19->23,20->24,20->24,21')
        # simHost.queue_player_moves_str(general.player, '24,18->23,18->23,20->23,18->20,18->20,21->20,20')  # replay line for Human.exe
        enemyPlayer = self.get_player_index_by_name(map, 'hmmmk')
        simHost.queue_player_moves_str(enemyPlayer, '15,21->17,21->17,20->18,20->18,21->20,21  25,17->24,17->24,18  23,21->24,21->24,20->23,20')  # replay moves: hmmmk
        bot = self.get_debug_render_bot(simHost, general.player)

        # Same losing-hunt contract as the t824 repro on a much larger scale:
        # losing stays latched, WCA stays frozen without ContestEnemyCity, and
        # every probe move destination skips non-general non-team cities. The
        # probe is expected to KEEP MOVING every turn (no parking as a
        # garrison) - that is the must-kill behavior, not a bug.
        probeTurns: list[tuple[int, Move]] = []
        nonCityProbeMoves = 0

        def watch_losing_hunt() -> None:
            nonlocal nonCityProbeMoves
            self.assertTrue(bot.is_all_in_losing,
                            f't{simHost.sim.turn}: losing all-in must stay latched while the probe hunts')
            self.assertNotIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions,
                             f't{simHost.sim.turn}: losing all-in must not reopen city contestation')
            probeLine = next((line for line in bot.viewInfo.infoLines if line.startswith('PROBE-HUNT move ')), None)
            if probeLine is None:
                return
            move = simHost.sim.moves[general.player]
            if move is not None:
                probeTurns.append((simHost.sim.turn, move))
                dest = move.dest
                self.assertFalse(
                    dest.isCity and not dest.isGeneral and not map.is_tile_on_team_with(dest, general.player),
                    f't{simHost.sim.turn}: probe move {move} lands on non-team city {dest} - probes never capture cities')
                if not dest.isCity:
                    nonCityProbeMoves += 1

        simHost.run_between_turns(watch_losing_hunt)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(nonCityProbeMoves, 0,
                           f'expected the must-kill probe to keep hunting non-city fog, got probe turns {probeTurns}')

    # Live ffa 6MUtL8Xax t420 (same fixture as
    # test_CityAnalyzer.py::test_loop_detector_should_not_throw_on_disconnected_fog):
    # winning all-in - army advantage, not losing, enemy general still unknown so
    # the general-hunt probe IS eligible - and WCA lists ContestEnemyCity with an
    # executable plan against enemy city (13,7): econ 63.1, len 2,
    # requiredDelay 0, gathered army 59. The contest plan must preempt the probe
    # on the turn its first step is still executable. WCA is lag-throttled on
    # this massive map, so the recorded plan can go stale the very next turn -
    # the live t421 bug resubmitted 12,8->13,8 after the stack had already moved
    # and the sim rejected it ("bad move from enemy / 1 tile"). Stale candidates
    # are filtered by _is_executable_city_contest_plan before ranking, so the
    # following turn falls through to whatever is actually executable - another
    # contest plan or the probe - instead of submitting a dead move.
    def test_should_yield_probe_to_winning_all_in_city_contest(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # Pin adjacency ordering / island ids and the RNG seed so plan and probe
        # tie-breaks are stable regardless of which tests ran before this
        # continuation (same convention as the imported AllIn repros).
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/loop_detector_should_not_throw_on_disconnected_fog___6MUtL8Xax---5--420.txtmap'
        trueMapFile = 'GameContinuationEntries/loop_detector_should_not_throw_on_disconnected_fog___6MUtL8Xax---5--420.truemap.txtmap'
        map, general, _ = self.load_map_and_generals(trueMapFile, 420, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=420)

        self.enable_search_time_limits_and_disable_debug_asserts()
        # Same >1000-tile FFA lag-map handling as the test_CityAnalyzer smoke on
        # this fixture: a resumed game cannot serialize intergeneral_analysis, so
        # force one initial rebuild, then restore the live throttle. WCA still
        # analyzes on schedule ((turn + 5) % 5 == 0 covers t420 onward every 5).
        originalInitialize = EklipZBot.initialize_from_map_for_first_time

        def initializeWithIntergeneralRebuild(bot: EklipZBot, initMap: MapBase) -> None:
            originalInitialize(bot, initMap)
            bot.is_lag_massive_map = False

        with patch.object(EklipZBot, 'initialize_from_map_for_first_time', initializeWithIntergeneralRebuild):
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.get_bot(general.player).is_lag_massive_map = map.rows * map.cols > 1000
        bot = self.get_debug_render_bot(simHost, general.player)

        # Enemies stay AFK (static board): this test pins OUR contest-vs-probe
        # priority and stale-plan rejection, not enemy play. turns=1 yields two
        # submissions (t420, t421): the executable contest gather step, then
        # whatever legitimately wins once that plan's first move is stale -
        # the probe is a valid fallback and may well fire.
        turnMoves: list[Move | None] = []
        probeTurns: list[tuple[int, Move]] = []

        def watch_contest_priority() -> None:
            self.assertTrue(bot.is_all_in_army_advantage,
                            f't{simHost.sim.turn}: expected winning all-in army advantage')
            self.assertFalse(bot.is_all_in_losing,
                             f't{simHost.sim.turn}: winning all-in must not be losing')
            self.assertIn(WinCondition.ContestEnemyCity, bot.win_condition_analyzer.viable_win_conditions,
                          f't{simHost.sim.turn}: WCA must keep ContestEnemyCity viable for the contest plan to preempt')
            self.assertTrue(is_enemy_general_unknown(bot),
                            f't{simHost.sim.turn}: enemy general must stay unknown so the probe is actually eligible')
            probeLine = next((line for line in bot.viewInfo.infoLines if line.startswith('PROBE-HUNT move ')), None)
            move = simHost.sim.moves[general.player]
            turnMoves.append(move)
            if probeLine is not None and move is not None:
                probeTurns.append((simHost.sim.turn, move))
                dest = move.dest
                self.assertFalse(
                    dest.isCity and not dest.isGeneral and not map.is_tile_on_team_with(dest, general.player),
                    f't{simHost.sim.turn}: probe move {move} lands on non-team city {dest} - probes never capture cities')

        simHost.run_between_turns(watch_contest_priority)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(len(turnMoves), 2, f'expected 2 submitted turns t420-t421, got {turnMoves}')
        # t420: the executable contest plan's first gather step wins over the probe.
        self.assertIsNotNone(turnMoves[0], 't420: contest plan must submit its gather step, not pass')
        self.assertEqual(map.At(12, 8).tile_index, turnMoves[0].source.tile_index, f't420 source {turnMoves[0]}')
        self.assertEqual(map.At(13, 8).tile_index, turnMoves[0].dest.tile_index, f't420 dest {turnMoves[0]}')
        # t421: the lag-throttled WCA plan is stale (its recorded first move
        # 12,8->13,8 is no longer executable - the stack already moved). The bot
        # must NOT resubmit that dead step; whatever legitimately wins next -
        # another executable contest plan or the probe - must be a real move.
        self.assertIsNotNone(turnMoves[1],
                             f't421: stale contest plan must not deadlock the turn, got {turnMoves}')
        self.assertFalse(
            turnMoves[1].source.tile_index == map.At(12, 8).tile_index
            and turnMoves[1].dest.tile_index == map.At(13, 8).tile_index,
            f't421: the stale plan first move must not be resubmitted, got {turnMoves[1]}')

    def test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_capturing_enemy_tiles_when_contesting_predicted_city___dXSTI1De9---1--195.txtmap'
        trueMapFile = 'GameContinuationEntries/should_prefer_capturing_enemy_tiles_when_contesting_predicted_city___dXSTI1De9---1--195.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 195, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=195)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 195
        simHost.queue_player_moves_str(enemyGeneral.player, '9,18->12,18->12,14  none  11,13->12,13  10,14->12,14->12,13  13,16->14,16  15,16->14,16  16,16->17,16  none  17,12->17,13  19,13->17,13->17,14->14,14->14,15z  14,14->13,14')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '14,16->14,15  7,6->8,6  14,15->14,14->12,14  11,10->11,9  10,10->10,9  11,9->11,8  12,9->12,8  11,8->11,6->14,6->14,5->15,5  7,9->7,10  11,3->10,3  7,5->7,4  16,2->16,4  19,2->18,2->18,3  13,14->14,14  18,3->18,4')  # replay line for Human.exe
        # proof: 14,16->14,17->14,18->13,18->12,18
        # simHost.queue_player_moves_str(general.player, '14,16->14,17->14,18->13,18->12,18')  # proof line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # In live turn 195, (10,13) had just flipped from fog mountain on t194
        # to predicted enemy city aC4 without a territory rescan, so
        # territoryMap[10,13] was still -1 (neutral), which triggers the
        # depth=7 quick_kill_city search. Reproduce that exact state here.
        bot.territories.territoryMap[playerMap.At(10, 13)] = -1

        enemyPlayer = enemyGeneral.player
        turn195Move: list[Move | None] = [None]
        turn195DestOwnerBeforeMove: list[int | None] = [None]
        enemyTilesCaptured = [0]

        def track_contest_moves() -> None:
            if simHost.sim.turn >= 200:
                return
            move = simHost.sim.moves[general.player]
            if move is None:
                return
            destTile = map.At(move.dest.x, move.dest.y)
            if simHost.sim.turn == 195:
                turn195Move[0] = move
                turn195DestOwnerBeforeMove[0] = destTile.player
            if destTile.player == enemyPlayer:
                enemyTilesCaptured[0] += 1

        simHost.run_between_turns(track_contest_moves)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertIsNotNone(turn195Move[0], 't195: bot must submit a move contesting the predicted city')
        move195 = turn195Move[0]
        # t195 must not retreat backwards onto the friendly 1 tile (14,15);
        # it must capture an enemy tile instead.
        self.assertFalse(
            move195.dest.x == 14 and move195.dest.y == 15,
            f't195: move {move195.source.x},{move195.source.y}->{move195.dest.x},{move195.dest.y} '
            f'retreats onto friendly 1 tile (14,15) instead of capturing enemy tiles')
        self.assertEqual(enemyPlayer, turn195DestOwnerBeforeMove[0],
                         f't195: move {move195.source.x},{move195.source.y}->{move195.dest.x},{move195.dest.y} '
                         f'must capture an enemy tile (pre-move owner={turn195DestOwnerBeforeMove[0]})')
        self.assertTrue(
            winner == general.player or enemyTilesCaptured[0] >= 5,
            f'expected win or >=5 enemy tiles captured in 5 moves, '
            f'got winner={winner} enemyTilesCaptured={enemyTilesCaptured[0]}')
