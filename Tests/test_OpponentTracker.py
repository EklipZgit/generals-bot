import logbook

from Sim.GameSimulator import GameSimulatorHost
from Strategy.OpponentTracker import OpponentTracker
from Strategy import TeamAttackData
from StrategyModels import CycleStatsData, UnresolvedEmergenceData
from TestBase import TestBase
from BotModules.BotTimings import BotTimings
from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotSerialization import BotSerialization


class OpponentTrackerTests(TestBase):
    def test_should_subtract_neutral_city_capture_gather_turns_from_gather_differential(self):
        opponentTracker = object.__new__(OpponentTracker)
        opponentTracker._team_lookup_by_player = [0, 1]
        playerStats = CycleStatsData(0, [0])
        otherPlayerStats = CycleStatsData(1, [1])
        opponentTracker.current_team_cycle_stats = [playerStats, otherPlayerStats]

        playerStats.moves_spent_gathering_visible_tiles = 5
        otherPlayerStats.moves_spent_gathering_visible_tiles = 2
        self.assertEqual(3, opponentTracker.check_gather_move_differential(0, 1))

        opponentTracker.record_neutral_city_capture_gather_turn(0)
        opponentTracker.record_neutral_city_capture_gather_turn(0)
        opponentTracker.record_neutral_city_capture_army_spent(0, 50)
        self.assertEqual(1, opponentTracker.check_gather_move_differential(0, 1))
        self.assertEqual(50, playerStats.neutral_city_army_spent)

        otherPlayerStats.moves_spent_gathering_visible_tiles = 10
        otherPlayerStats.approximate_army_gathered_this_cycle = 50
        otherPlayerStats.neutral_city_army_spent = 20
        self.assertEqual(-3, opponentTracker.check_gather_move_differential(0, 1))

    def test_should_serialize_largest_unresolved_emergence_data(self):
        mapFile = 'GameContinuationEntries/should_load_map_data___P0YO4V4u8---0--111.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 111, fill_out_tiles=True)
        opponentTracker = OpponentTracker(map)
        smallerTile = map.GetTile(1, 1)
        largerTile = map.GetTile(2, 1)
        historicalTile = map.GetTile(3, 1)

        opponentTracker.notify_unresolved_emerged_army(smallerTile, enemyGeneral.player, 7)
        opponentTracker.notify_unresolved_emerged_army(largerTile, enemyGeneral.player, 11)
        for turn in range(50, 650, 50):
            opponentTracker.largest_unresolved_emergence_history_by_player[enemyGeneral.player][turn] = UnresolvedEmergenceData(turn // 10, smallerTile)
        opponentTracker.largest_unresolved_emergence_history_by_player[enemyGeneral.player][100] = UnresolvedEmergenceData(13, historicalTile)

        self.assertEqual((11, largerTile), opponentTracker.get_last_attacked_from_location(enemyGeneral.player))
        self.assertEqual([(11, largerTile), (13, historicalTile), (5, smallerTile), None], opponentTracker.get_last_attacked_from_locations(enemyGeneral.player, 4))

        data = {}
        for line in opponentTracker.dump_to_string_data().split('\n'):
            key, value = line.split('=', 1)
            data[key] = value

        loadedOpponentTracker = OpponentTracker(map)
        loadedOpponentTracker.load_from_map_data(data)

        currentEmergence = loadedOpponentTracker.current_largest_unresolved_emergence_by_player[enemyGeneral.player]
        loadedHistory = loadedOpponentTracker.largest_unresolved_emergence_history_by_player[enemyGeneral.player]
        historicalEmergence = loadedHistory[600]
        self.assertIsNotNone(currentEmergence)
        self.assertEqual(11, currentEmergence.amount)
        self.assertEqual(largerTile, currentEmergence.tile)
        self.assertEqual(60, historicalEmergence.amount)
        self.assertEqual(smallerTile, historicalEmergence.tile)
        self.assertEqual([150, 200, 250, 300, 350, 400, 450, 500, 550, 600], sorted(loadedHistory.keys()))
        self.assertNotIn(100, loadedHistory)

    def test_should_round_trip_defensive_spanning_tree_tile_sets(self):
        mapFile = 'GameContinuationEntries/should_load_map_data___P0YO4V4u8---0--111.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 111, fill_out_tiles=True)
        bot = type('SerializationTestBot', (), {})()
        bot._map = map

        defensiveSpanningTree = {map.GetTile(1, 1), map.GetTile(2, 1)}
        friendlyCitySpanningTree = {map.GetTile(3, 1), map.GetTile(4, 1)}

        serializedDefense = BotSerialization.convert_tile_set_to_string(bot, defensiveSpanningTree)
        serializedFriendlyCity = BotSerialization.convert_tile_set_to_string(bot, friendlyCitySpanningTree)

        self.assertEqual(defensiveSpanningTree, BotSerialization.convert_string_to_tile_set(bot, serializedDefense))
        self.assertEqual(friendlyCitySpanningTree, BotSerialization.convert_string_to_tile_set(bot, serializedFriendlyCity))

    def test_should_convert_city_capture_into_lost_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_convert_city_capture_into_lost_army___4r4HqWsPJ---0--388.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 388, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=388)
        rawMap.GetTile(0, 11).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(0, 10).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '0,10->0,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.assertEqual(190, bot.opponent_tracker.current_team_cycle_stats[1].approximate_fog_army_available_total)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        self.assertLess(bot.opponent_tracker.current_team_cycle_stats[1].approximate_fog_army_available_total, 144)

    def test_should_load_map_data(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_load_map_data___P0YO4V4u8---0--111.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 111, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=111)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.assertEqual(50, bot.opponent_tracker.team_score_data_history[0][50].score)
        self.assertEqual(50, bot.opponent_tracker.team_score_data_history[1][50].score)

        self.assertEqual(80, bot.opponent_tracker.team_score_data_history[0][100].score)
        self.assertEqual(82, bot.opponent_tracker.team_score_data_history[1][100].score)

        self.assertEqual(24, bot.opponent_tracker.team_score_data_history[0][50].tileCount)
        self.assertEqual(24, bot.opponent_tracker.team_score_data_history[1][50].tileCount)

        self.assertEqual(37, bot.opponent_tracker.team_score_data_history[0][100].tileCount)
        self.assertEqual(39, bot.opponent_tracker.team_score_data_history[1][100].tileCount)

        self.assertEqual(1, bot.opponent_tracker.team_score_data_history[0][50].cityCount)
        self.assertEqual(1, bot.opponent_tracker.team_score_data_history[1][50].cityCount)

        self.assertEqual(1, bot.opponent_tracker.team_score_data_history[0][100].cityCount)
        self.assertEqual(2, bot.opponent_tracker.team_score_data_history[1][100].cityCount)

        # self.assertEqual(38, len(bot.opponent_tracker._gather_queues_by_player[1]))
        counts = bot.opponent_tracker.get_all_player_fog_tile_count_dict()
        self.assertEqual(27, counts[1][2])
        self.assertEqual(11, counts[1][1])

    def test_should_preserve_loaded_current_cycle_stats_when_loading_army_bonus_turn(self):
        def assert_loaded_current_cycle_stats(opponentTracker: OpponentTracker, resumeData: dict[str, str], team: int):
            stats = opponentTracker.current_team_cycle_stats[team]
            self.assertIsNotNone(stats)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_moves_spent_capturing_fog_tiles']), stats.moves_spent_capturing_fog_tiles)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_moves_spent_capturing_visible_tiles']), stats.moves_spent_capturing_visible_tiles)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_moves_spent_gathering_fog_tiles']), stats.moves_spent_gathering_fog_tiles)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_moves_spent_gathering_visible_tiles']), stats.moves_spent_gathering_visible_tiles)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_moves_spent_gathering_neutral_city_capture']), stats.moves_spent_gathering_neutral_city_capture)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_neutral_city_army_spent']), stats.neutral_city_army_spent)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_approximate_army_gathered_this_cycle']), stats.approximate_army_gathered_this_cycle)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_army_annihilated_visible']), stats.army_annihilated_visible)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_army_annihilated_fog']), stats.army_annihilated_fog)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_army_annihilated_total']), stats.army_annihilated_total)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_approximate_fog_army_available_total']), stats.approximate_fog_army_available_total)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_approximate_fog_army_available_total_true']), stats.approximate_fog_army_available_total_true)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_number_assumed_two_expansions_that_may_be_fog_distance']), stats.number_assumed_two_expansions_that_may_be_fog_distance)
            self.assertEqual(int(resumeData[f'ot_{team}_stats_approximate_fog_city_army']), stats.approximate_fog_city_army)

        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_value_city_catch_up_more_than_meeting_opponent_at_choke___0wUUFHabft---1--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(general.player, '15,9->16,9')
        bot = self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        for team in map.unique_teams:
            assert_loaded_current_cycle_stats(bot.opponent_tracker, rawMap.resume_data, team)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        playerTeam = map.team_ids_by_player_index[general.player]
        enemyTeam = map.team_ids_by_player_index[enemyGeneral.player]
        playerStats = bot.opponent_tracker.current_team_cycle_stats[playerTeam]
        enemyStats = bot.opponent_tracker.current_team_cycle_stats[enemyTeam]
        self.assertIsNotNone(playerStats)
        self.assertIsNotNone(enemyStats)
        self.assertEqual(int(rawMap.resume_data[f'ot_{playerTeam}_stats_moves_spent_capturing_visible_tiles']) + 1, playerStats.moves_spent_capturing_visible_tiles)
        self.assertEqual(int(rawMap.resume_data[f'ot_{playerTeam}_stats_moves_spent_gathering_neutral_city_capture']) + 2, playerStats.moves_spent_gathering_neutral_city_capture)
        self.assertEqual(int(rawMap.resume_data[f'ot_{enemyTeam}_stats_moves_spent_gathering_fog_tiles']) + 1, enemyStats.moves_spent_gathering_fog_tiles)
        self.assertEqual(int(rawMap.resume_data[f'ot_{enemyTeam}_stats_approximate_army_gathered_this_cycle']) + 1, enemyStats.approximate_army_gathered_this_cycle)
        self.assertEqual(int(rawMap.resume_data[f'ot_{enemyTeam}_stats_approximate_fog_army_available_total']) + 1, enemyStats.approximate_fog_army_available_total)
        self.assertEqual(int(rawMap.resume_data[f'ot_{enemyTeam}_stats_approximate_fog_army_available_total_true']) + 1, enemyStats.approximate_fog_army_available_total_true)

    def test_should_not_count_discovered_tile_towards_fog_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_count_discovered_tile_towards_fog_army___jXow3ven_---1--80.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)
        rawMap.GetTile(5, 5).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(6, 5).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(5, 6).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(6, 6).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '8,6->7,6->6,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertEqual(6, bot.get_opponent_cycle_stats().approximate_fog_army_available_total)

    def test_should_count_collision_from_fog_against_army_fog_total(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_count_collision_from_fog_against_army_fog_total___xvLQPd3SW---1--72.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 72, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=72)
        rawMap.GetTile(3, 10).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,10->4,10')
        simHost.queue_player_moves_str(general.player, '5,10->4,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertEqual(18, bot.get_opponent_cycle_stats().approximate_fog_army_available_total)

    def test_should_full_reset_fog_army_based_on_close_emergence(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_full_reset_fog_army_based_on_close_emergence___xvLQPd3SW---1--80.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)
        rawMap.GetTile(4, 13).army = 1

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,13->4,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertLess(bot.get_opponent_cycle_stats().approximate_fog_army_available_total, 5)
        self.assertLess(bot.get_opponent_cycle_stats().approximate_fog_city_army, 5)

    def test_should_gracefully_handle_larger_emergences_than_available_est_fog_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gracefully_handle_larger_emergences_than_available_est_fog_army___8OjOsTNaW---0--180.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 180, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=180)
        rawMap.GetTile(7, 8).army = 1

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '7,6->7,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)

        self.assertEqual(0, bot.get_opponent_cycle_stats().approximate_fog_army_available_total)
        self.assertLess(bot.get_opponent_cycle_stats().approximate_fog_city_army, 5)
        self.assertGreater(bot.get_opponent_cycle_stats().approximate_fog_city_army, 0)

    def test_should_recognize_gather_differential_and_defend_large_push(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_differential_and_defend_large_push___eECnJGq78---1--77.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 77, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=77)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ogTileDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        endTileDiff = self.get_tile_differential(simHost)
        self.assertLess(endTileDiff, ogTileDiff + 8)

    def test_should_continue_defending_based_on_cycle_army_incoming(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_defending_based_on_cycle_army_incoming___eMaQzjAw6---0--222.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 222, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=222)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ogDiff = self.get_tile_differential(simHost)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertIsNone(winner)

        self.assertLess(self.get_tile_differential(simHost), ogDiff + 5)

    def test_should_keep_gathering_defensively_when_opp_obviously_all_inning(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_gathering_defensively_when_opp_obviously_all_inning___T60rbPlAO---0--168.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 168, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=168)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.locked_launch_point = bot.general
        bot.target_player_gather_path = None

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertIsNone(winner)

        self.assertLess(playerMap.players[general.player].tileCount, 53)

    def test_should_not_go_defensive_too_early(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_go_defensive_too_early___9gaR3CZwL---1--132.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 132, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=132)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

    def test_should_not_over_reduce_fog_army_on_move_half_chase(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_over_reduce_fog_army_on_move_half_chase___reD-mBF46---1--181.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 181, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=181)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,4->8,5z  8,4->8,5->8,6')
        simHost.queue_player_moves_str(general.player, '8,5->8,6->8,7->7,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        enStats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        sumFogStuff = enStats.approximate_fog_army_available_total + enStats.approximate_fog_city_army

        self.assertGreater(sumFogStuff, 12)

        self.assertLess(sumFogStuff, 16)

    def test_should_gather_maximally_from_edges_while_defending_econ(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_maximally_from_edges_while_defending_econ___dD6E59lT7---1--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        matrix = BotGatherOps.get_gather_tiebreak_matrix(bot)
        # these should all be 'out of play' gather tiles, and should ALWAYS be rewarded for gathering.
        self.assertGreater(matrix[playerMap.GetTile(5, 7)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(4, 7)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(3, 7)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(3, 8)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(3, 6)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(3, 5)], 0.1)
        self.assertGreater(matrix[playerMap.GetTile(4, 6)], 0.1)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=39)
        self.assertIsNone(winner)

        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, bot.target_player_gather_path.tileList, distance=3), 130)

    def test_should_acknowledge_serious_enemy_attack_path_threat_and_defense_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_acknowledge_serious_enemy_attack_path-threat_and_defense_gather___Sl1-YUT46---1--267.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 267, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=267)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=33)
        self.assertIsNone(winner)

    def test_should_not_reduce_enemy_army_while_capturing_visible_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_reduce_enemy_army_while_capturing_visible_tiles___futhAqN24---1--339.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 339, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=339)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,14->13,14')
        simHost.queue_player_leafmoves(enemyGeneral.player, num_moves=7)
        simHost.queue_player_moves_str(general.player, '14,14->10,14->10,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        enStats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertEqual(9, enStats.approximate_fog_city_army)
        self.assertEqual(0, enStats.approximate_fog_army_available_total)
        counts = bot.opponent_tracker.get_all_player_fog_tile_count_dict()
        self.assertEqual(9, counts[enemyGeneral.player][2], "should have used 2's under the fog when expanding")

    def test_should_not_launch_instead_of_leaf_moves_when_opponent_hasnt_shown_intentions(self):
        # TODO not sure if I really do want do have it move the top left tiles first. Definitely shouldn't launch, though.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_instead_of_leaf_moves_when_opponent_hasnt_shown_intentions___atTOZgR22---1--125.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 125, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=125)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.launchTiming = 25
        bot.timings.splitTurns = 25
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.assertEqual(0, BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [playerMap.GetTile(2, 11)], distance=6, player=general.player), "should have used all the tiles in the top left")

    def test_should_be_greedy_when_recognizing_greedy_buffer_against_gathering_opponent(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_greedy_when_recognizing_greedy_buffer___ZsyD7bgAv---0--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertIsNone(winner)

        self.assertGreater(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [general], distance=2), 60)
        self.assertPlayerTileCountGreater(simHost, general.player, 52)
        self.assertPlayerTileCountLess(simHost, general.player, 57)

    def test_should_be_extremely_greedy_when_recognizing_greedy_buffer_against_expanding_opponent(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_greedy_when_recognizing_greedy_buffer___ZsyD7bgAv---0--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=35)
        self.assertIsNone(winner)

        self.assertLess(BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [general], distance=2), 45)
        self.assertPlayerTileCountGreater(simHost, general.player, 60)
        self.assertPlayerTileCountLess(simHost, general.player, 70)

    def test_should_correctly_reduce_en_fog_army_even_when_visible_tile_captured(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_correctly_reduce_en_fog_army_even_when_visible_tile_captured__real_map___glKjUk9Yo---1--129.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 129, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_correctly_reduce_en_fog_army_even_when_visible_tile_captured___glKjUk9Yo---1--129.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,10->4,9  4,8->4,9')
        simHost.queue_player_moves_str(general.player, '13,4->13,3  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)

        with self.subTest(mainAsserts=True):
            self.assertGreater(stats.approximate_fog_army_available_total + stats.approximate_fog_city_army, 11)
            self.assertLess(stats.approximate_fog_army_available_total + stats.approximate_fog_city_army, 14)
        with self.subTest(mainAsserts=False):
            # 2 on main city, 9 on new city, one 2 left on board see https://generals.io/replays/glKjUk9Yo turn 65.5
            self.assertEqual(12, stats.approximate_fog_army_available_total + stats.approximate_fog_city_army)

    def test_should_not_load_map_and_double_increment_the_fog_tile_values(self):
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
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=0)
        self.assertIsNone(winner)

        lookup = bot.opponent_tracker.get_player_fog_tile_count_dict(enemyGeneral.player)
        self.assertNotIn(3, lookup)
        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertEqual(7, stats.approximate_fog_city_army)
        self.assertEqual(5, stats.approximate_fog_army_available_total)

    def test_should_play_defensively_immediately_and_gather_far_first(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_play_defensively_immediately_and_gather_far_first__actual___ccd80U77c---0--150.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 150, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_play_defensively_immediately_and_gather_far_first___ccd80U77c---0--150.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=150)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  None  None  None  5,0->5,1  6,0->6,1  1,1->6,1->6,2->8,2->8,9->9,9->9,13->12,13->12,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=36)
        self.assertIsNone(winner)

    def test_should_infer_inbound_kill_attempt_and_defend_aggressively_after_taking_unmatched_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_infer_inbound_kill_attempt_and_defend_aggressively_after_taking_unmatched_city__attack_prepped___fMT8JMYpR---0--500.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 500, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_infer_inbound_kill_attempt_and_defend_aggressively_after_taking_unmatched_city___fMT8JMYpR---0--500.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=500)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        for i in range(35):
            simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(enemyGeneral.player, '3,9->3,13->4,13->4,14->5,14->5,16->6,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=45)
        self.assertIsNone(winner)

    def test_should_prevent_city_capture_when_expecting_inbound_kill_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prevent_city_capture_when_expecting_inbound_kill_threat___fMT8JMYpR---0--484.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 484, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=484)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.locked_launch_point = playerMap.GetTile(9, 14)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        city = playerMap.GetTile(6, 13)
        self.assertOwned(-1, city, "should not be taking cities with this sketchy inbound attack line.")

    def test_should_not_trigger_all_in_in_unsafe_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_trigger_all_in_in_unsafe_position___o-nxZ1Aue---0--400.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 400, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=400)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertIsNone(winner)

        self.assertMinArmyNear(playerMap, general, general.player, minArmyAmount=70, distance=4)

    def test_should_get_notified_of_all_army_emergences_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_get_notified_of_all_army_emergences_wtf___RGYuHtVjh---0--241.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 241, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=241)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '14,7->15,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(48, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(49, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_should_not_incorrectly_decrement_fog_army_when_discovering_smaller_tile_than_expected(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_get_notified_of_all_army_emergences_wtf___RGYuHtVjh---0--225.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 225, fill_out_tiles=True)
        self.update_tile_player_preserving_player_army(map, map.GetTile(12, 12), enemyGeneral.player, newArmy=1)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=225)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '10,12->11,12')
        # simHost.queue_player_leafmoves(enemyGeneral.player, num_moves=100)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(48, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(49, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_should_not_decrement_fog_army_when_discovering_where_an_army_is_NOT_at(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_decrement_fog_army_when_discovering_where_an_army_is_NOT_at___RGYuHtVjh---0--240.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 240, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=240)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,7->14,7')
        simHost.queue_player_moves_str(general.player, '17,7->16,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(83, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(81, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_shouldnt_leave_fog_army_behind_on_entangled_emergence(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_leave_fog_army_behind_on_entangled_emergence___LDURvzxqo---0--233.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 233, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=233)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,15->6,15->6,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(1, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(1, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_TeamAttackData_serializes_and_deserializes(self):
        data = TeamAttackData(2, 14, 420.333, 69.70)
        data.actual_efficiency = 5.553
        data.actual_attack_cycle_turn = 23
        data.actual_true_efficiency = 3.213

        dataStr = str(data)

        other = TeamAttackData.parse(dataStr)

        self.assertEqual(data.team, other.team)
        self.assertEqual(data.actual_efficiency, other.actual_efficiency)
        self.assertEqual(data.actual_attack_cycle_turn, other.actual_attack_cycle_turn)
        self.assertEqual(data.actual_true_efficiency, other.actual_true_efficiency)
        self.assertEqual(data.expected_efficiency, other.expected_efficiency)
        self.assertEqual(data.expected_attack_cycle_turn, other.expected_attack_cycle_turn)
        self.assertEqual(data.expected_true_efficiency, other.expected_true_efficiency)

    def test_should_not_increment_incorrect_value(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_increment_incorrect_value___nrgpFuPgB---0--41.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 41, fill_out_tiles=False)
        enemyGeneral.army = 9

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=41)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '9,16->10,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.assertEqual(0, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(0, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(0, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(0, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_should_not_allow_self_to_die_by_not_playing_defensive_with_obvious_incoming_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_self_to_die_by_not_playing_defensive_with_obvious_incoming_attack___FPi5sj6EJ---0--256.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 256, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=256)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNear(playerMap, playerMap.GetTile(10, 15), general.player, minArmyAmount=90, distance=4)

    def test_should_not_allow_self_to_die_by_not_playing_defensive_with_obvious_incoming_attack__timing_turn(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_allow_self_to_die_by_not_playing_defensive_with_obvious_incoming_attack__timing_turn___FPi5sj6EJ---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=23)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNear(playerMap, playerMap.GetTile(10, 15), general.player, minArmyAmount=90, distance=4)

    def test_should_check_if_opp_already_attacked_this_cycle_before_playing_defensively(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_check_if_opp_already_attacked_this_cycle_before_playing_defensively___EmYfKOs2g---1--190.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 190, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=190)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_expansion_matrix_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        with self.subTest(careLess=False):
            self.assertTileDifferentialGreaterThan(8, simHost, 'shouldnt fuck off and start defense gathering before end of cycle when opp already attacked and there is no sketchy inbound threat')
        with self.subTest(careLess=True):
            self.assertTileDifferentialGreaterThan(10, simHost, 'shouldnt waste expansion time by going left and not capping the 2 0-army-en-tiles-in-mid')

    def test_should_drop_fog_army_total_on_re_emergence_of_emerged_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_drop_fog_army_total_on_re-emergence_of_emerged_army___xvyKCK5io---1--209.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 209, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=209)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,7->13,7->13,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        startingFog = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total
        startingFogTrue = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(startingFog, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total)
        self.assertEqual(startingFogTrue, bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total_true)

    def test_should_fully_recognize_finding_all_of_the_fog_army_in_the_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fully_recognize_finding_all_of_the_fog_army_in_the_fog___ESW_l8ssb---1--425_actual.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 425, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_fully_recognize_finding_all_of_the_fog_army_in_the_fog___ESW_l8ssb---1--425.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=425)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,6->14,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_fully_recognize_finding_all_of_the_fog_army_in_the_fog")

    def test_should_track_fog_tiles_from_fog_island_captures(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for hasVisionOfSource in [True, False]:
            with self.subTest(hasVisionOfSource=hasVisionOfSource):
                mapFile = 'GameContinuationEntries/should_track_fog_tiles_from_fog_island_captures___RyhgMQip8---1--191.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 191, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=191)

                if not hasVisionOfSource:
                    self.swap_tiles(map, 11, 6, 11, 7)
                    self.swap_tiles(rawMap, 11, 6, 11, 7)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '11,5->11,4')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                startingCountDict = bot.opponent_tracker.get_player_fog_tile_count_dict(enemyGeneral.player)
                self.assertEqual(35, startingCountDict[1])

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
                self.assertNoFriendliesKilled(map, general)

                endingCountDict = bot.opponent_tracker.get_player_fog_tile_count_dict(enemyGeneral.player)
                if hasVisionOfSource:
                    self.assertEqual(36, endingCountDict[1])
                else:
                    self.assertEqual(37, endingCountDict[1])

    def swap_tiles(self, map, x1, y1, x2, y2):
        old1 = map.GetTile(x1, y1)
        old2 = map.GetTile(x2, y2)

        swapArmy = old1.army
        swapPlayer = old1.player

    def test_shouldnt_imagine_more_army_on_visible_annihilation(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_imagine_more_army_on_visible_annihilation___toBfrn5Br---1--380.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 380, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=380)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,3->15,2')
        simHost.queue_player_moves_str(general.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total, 102)

    def test_should_not_subtract_army_for_2_tiles_after_round_end_wtf__no_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_subtract_army_for_2_tiles_after_round_end_wtf___Oj7tD77mu---1--52__real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 52, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_subtract_army_for_2_tiles_after_round_end_wtf___Oj7tD77mu---1--52.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=52)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '7,6->6,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # should expect the standard game state, no moves played
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total)
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total_true)
        self.assertEqual(7, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_city_army)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # should expect gathered a 2
        self.assertEqual(3, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total)
        self.assertEqual(3, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total_true)
        # zero reason to touch city army...
        self.assertEqual(7, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_city_army)

    def test_should_not_subtract_army_for_2_tiles_after_round_end_wtf__with_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_subtract_army_for_2_tiles_after_round_end_wtf___Oj7tD77mu---1--52__real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 52, fill_out_tiles=True)

        mapFile = 'GameContinuationEntries/should_not_subtract_army_for_2_tiles_after_round_end_wtf___Oj7tD77mu---1--52.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=52)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '7,6->6,6')
        simHost.queue_player_moves_str(enemyGeneral.player, '2,8->2,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # should expect the standard game state, no moves played
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total)
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total_true)
        self.assertEqual(7, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_city_army)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # should expect captured fog neut with a 2
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total)
        self.assertEqual(2, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_army_available_total_true)
        # zero reason to touch city army...
        self.assertEqual(7, bot.opponent_tracker.current_team_cycle_stats[enemyGeneral.player].approximate_fog_city_army)


    def test_should_transfer_gather_queue_and_fog_pools_on_enemy_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_transfer_gather_queue_and_fog_pools_on_enemy_capture___p9lH7ucI----1--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        # player e (4) gets a stack next to green's (c, player 2) known general at 11,8 and kills them.
        killerStack = map.GetTile(11, 7)
        killerStack.player = 4
        killerStack.army = 50

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(4, '11,7->11,8')
        simHost.queue_player_moves_str(general.player, 'None  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        victimQueueBefore = bot.opponent_tracker.get_player_gather_queue(2).get_amount_dict()
        killerQueueBefore = bot.opponent_tracker.get_player_gather_queue(4).get_amount_dict()
        victimFogArmyBefore = bot.opponent_tracker.current_team_cycle_stats[2].approximate_fog_army_available_total
        victimFogCityBefore = bot.opponent_tracker.current_team_cycle_stats[2].approximate_fog_city_army
        killerFogArmyBefore = bot.opponent_tracker.current_team_cycle_stats[4].approximate_fog_army_available_total

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)

        victimQueue = bot.opponent_tracker.get_player_gather_queue(2)
        killerQueue = bot.opponent_tracker.get_player_gather_queue(4)

        # the victim's fog gather queue is fully consumed by the transfer
        self.assertEqual(0, victimQueue.length)
        self.assertEqual(0, victimQueue.total_sum)

        # every victim queue entry transferred to the killer halved (1s stay 1)
        expectedHalvedCounts: dict[int, int] = {}
        for tileSize, count in victimQueueBefore.items():
            halvedSize = tileSize - tileSize // 2
            expectedHalvedCounts[halvedSize] = expectedHalvedCounts.get(halvedSize, 0) + count
        for halvedSize, count in expectedHalvedCounts.items():
            self.assertGreaterEqual(
                killerQueue.get_count(halvedSize),
                killerQueueBefore.get(halvedSize, 0) + count,
                f'killer queue should have gained {count} tiles of size {halvedSize}')

        # the victim's shared fog pools halve onto the killer and zero out on the dead team
        self.assertEqual(0, bot.opponent_tracker.current_team_cycle_stats[2].approximate_fog_army_available_total)
        self.assertEqual(0, bot.opponent_tracker.current_team_cycle_stats[2].approximate_fog_army_available_total_true)
        self.assertEqual(0, bot.opponent_tracker.current_team_cycle_stats[2].approximate_fog_city_army)
        # the killer also spends a little pool on normal per-turn accounting
        # (assumed AFK gathers etc) over the simulated turns, so allow slack.
        self.assertGreaterEqual(
            bot.opponent_tracker.current_team_cycle_stats[4].approximate_fog_army_available_total,
            killerFogArmyBefore + victimFogArmyBefore - victimFogArmyBefore // 2 - 2)
        self.assertGreaterEqual(
            bot.opponent_tracker.current_team_cycle_stats[4].approximate_fog_city_army,
            victimFogCityBefore - victimFogCityBefore // 2 - 2)

    def test_should_not_transfer_gather_queue_when_we_capture_enemy(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_transfer_gather_queue_and_fog_pools_on_enemy_capture___p9lH7ucI----1--243.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 243, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=243)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '10,8->11,8  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ourQueueBefore = bot.opponent_tracker.get_player_gather_queue(general.player).get_amount_dict()

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)

        ourQueue = bot.opponent_tracker.get_player_gather_queue(general.player)

        # us capturing must not pull the victim's queue into our own (we have perfect info of our land)
        self.assertEqual(ourQueueBefore, ourQueue.get_amount_dict())

    def test_should_preserve_fog_army_across_ffa_round_bonus(self) -> None:
        """Diagnostic repro for the live t149->t150 FFA army-bonus/cycle boundary.

        Resumes the imported t149 bot state with the replay-true map as sim ground
        truth and every player queued to a no-op so only round-boundary accounting
        runs. Logs player 2's (hhbhyhb) fog-army pools, gather queue, derived fog
        risk, and scoreboard before/after the single simulated turn.

        The serialized island_ids cache is dropped before resume because
        rebuild_islands_from_ids crashes on the true-map sim base for this fixture;
        islands recompute fresh via the supported legacy-resume path.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_preserve_fog_army_across_ffa_round_bonus___1qEuiySOGo---3--149.txtmap'
        trueMapFile = 'GameContinuationEntries/should_preserve_fog_army_across_ffa_round_bonus___1qEuiySOGo---3--149.truemap.txtmap'

        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 149, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=149)
        rawMap.resume_data.pop('island_ids', None)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        for playerIndex in range(len(map.players)):
            simHost.queue_player_moves_str(playerIndex, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        player2Team = map.team_ids_by_player_index[2]
        opponentTracker = bot.opponent_tracker

        def _log_p2_fog_state(tag: str) -> None:
            """Logs player 2's fog-army accounting snapshot for the round-bonus repro."""
            stats = opponentTracker.current_team_cycle_stats[player2Team]
            queue = opponentTracker.get_player_gather_queue(2)
            history = opponentTracker.team_score_data_history[player2Team]
            latestTurn = max(history.keys()) if len(history) > 0 else -1
            latest = history[latestTurn] if latestTurn >= 0 else None
            teamScore = playerMap.get_team_stats_by_team_id(player2Team)
            fogAvail = stats.approximate_fog_army_available_total if stats is not None else -1
            fogTrue = stats.approximate_fog_army_available_total_true if stats is not None else -1
            fogCityArmy = stats.approximate_fog_city_army if stats is not None else -1
            fogCityCount = stats.fog_city_count if stats is not None else -1
            gatherMoves = stats.moves_spent_gathering_fog_tiles if stats is not None else -1
            cityLimit = opponentTracker.estimate_fog_city_usage_count_by_cycle_behavior(2) if stats is not None else -1
            cityRisk = opponentTracker.get_fog_city_risk_in_turns_by_cycle_behavior(2) if stats is not None else -1
            logbook.info(
                f'OT_FFA_ROUND_BONUS_REPRO {tag} mapTurn={map.turn} p2Team={player2Team} '
                f'p2 fogAvail={fogAvail} fogTrue={fogTrue} fogCityArmy={fogCityArmy} fogCityCount={fogCityCount} '
                f'p2 gatherMoves={gatherMoves} cityLimit={cityLimit} cityRisk={cityRisk} '
                f'p2 queueAmounts={queue.get_amount_dict()} queueSum={queue.total_sum} queueLen={queue.length} '
                f'p2 scoreboardTurn={latestTurn} scoreboard={latest} curTeamStats={teamScore}')

        self.begin_capturing_logging()
        _log_p2_fog_state('before')
        riskBefore = opponentTracker.get_approximate_fog_army_risk(2, logContext='round_bonus_before')
        self.assertEqual(riskBefore, 96, 'fixture must reproduce the live t149 derived fog-army risk')
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        _log_p2_fog_state('after')
        riskAfter = opponentTracker.get_approximate_fog_army_risk(2, logContext='round_bonus_after')

        afterStats = opponentTracker.current_team_cycle_stats[player2Team]
        afterQueue = opponentTracker.get_player_gather_queue(2)
        afterTeamScore = playerMap.get_team_stats_by_team_id(player2Team)
        afterCityRisk = opponentTracker.get_fog_city_risk_in_turns_by_cycle_behavior(2)
        logbook.info(
            f'OT_FFA_ROUND_BONUS_REPRO afterValues fogAvail={afterStats.approximate_fog_army_available_total} '
            f'fogTrue={afterStats.approximate_fog_army_available_total_true} fogCityArmy={afterStats.approximate_fog_city_army} '
            f'gatherMoves={afterStats.moves_spent_gathering_fog_tiles} cityRisk={afterCityRisk} '
            f'queueSum={afterQueue.total_sum} scoreboardScore={afterTeamScore.score}')

        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)
        self.assertGreaterEqual(riskAfter, riskBefore, 'No combat or emergence occurred: round rollover must not forget previously gatherable fog city army')
        with self.subTest('gather counter resets while gathered city army carries'):
            self.assertEqual(0, afterStats.moves_spent_gathering_fog_tiles, 'the new cycle stats must reset the gather-move counter')
        with self.subTest('derived risk equals available fog army plus actual city contribution'):
            self.assertEqual(
                afterStats.approximate_fog_army_available_total + afterCityRisk,
                riskAfter,
                'fog-army risk must equal the available fog army plus the actual fog-city contribution')
        with self.subTest('fog pools conserve the scoreboard with no duplication'):
            visibleArmy = sum(tile.army for tile in playerMap.players[2].tiles if tile.visible)
            accountedArmy = (
                afterStats.approximate_fog_army_available_total
                + afterStats.approximate_fog_city_army
                + afterQueue.total_sum
                + visibleArmy)
            self.assertEqual(
                afterTeamScore.score,
                accountedArmy,
                'visible army + gather queue + fog city pool + fog army pool must equal the playerMap scoreboard')

    def test_should_ignore_collision_residual_emergence_accounting(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_ignore_collision_residual_emergence_accounting___hXSsFBphG---0--140.txtmap'
        trueMapFile = 'GameContinuationEntries/should_ignore_collision_residual_emergence_accounting___hXSsFBphG---0--140.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 5 turns after turn 140
        # simHost.queue_player_moves_str(general.player, '0,15->0,18->2,18')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '6,10->3,10->3,12')  # replay moves: EklipZ
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertEqual(0, stats.approximate_fog_army_available_total)
        self.assertEqual(9, stats.approximate_fog_city_army)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertEqual(0, stats.approximate_fog_army_available_total,
                         'the visible stack moving 6,10->5,10 is collision bookkeeping, not a new hidden emergence')
        self.assertEqual(9, stats.approximate_fog_city_army,
                         'collision bookkeeping must not drain the hidden general/city pool')

    def test_should_conserve_full_fog_army_through_general_reveal(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_ignore_collision_residual_emergence_accounting___hXSsFBphG---0--140.txtmap'
        trueMapFile = 'GameContinuationEntries/should_ignore_collision_residual_emergence_accounting___hXSsFBphG---0--140.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 8 turns after turn 140: the visible capture chain ends, then
        # small enemy stacks reposition until the bG14 general becomes visible on turn 148.
        simHost.queue_player_moves_str(enemyGeneral.player, '6,10->5,10->4,10->3,10->3,11->3,12  3,17->3,18->2,18  4,19->3,19->3,20')  # replay moves: EklipZ
        bot = self.get_debug_render_bot(simHost, general.player)

        poolByTurn: dict[int, tuple[int, int, int]] = {}

        def capture_opponent_pool() -> None:
            if simHost.sim.turn not in (147, 148):
                return
            stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
            fog = stats.approximate_fog_army_available_total
            city = stats.approximate_fog_city_army
            poolByTurn[simHost.sim.turn] = (fog, city, fog + city)

        simHost.run_between_turns(capture_opponent_pool)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)
        self.assertIn(147, poolByTurn)
        self.assertIn(148, poolByTurn)

        fog147, city147, pool147 = poolByTurn[147]
        with self.subTest(turn=147):
            self.assertGreaterEqual(pool147, 12,
                                    f't147 should know the hidden general/city-attributed pool is about 13-14; got fog {fog147}, city {city147}')
        fog148, city148, pool148 = poolByTurn[148]
        with self.subTest(turn=148):
            self.assertGreaterEqual(pool148, 0,
                                    f't148 reveal of bG14 must not manufacture negative fog army; got fog {fog148}, city {city148}')

    def test_should_discount_inferred_city_gathering_across_round_bonus(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_discount_inferred_city_gathering_across_round_bonus___Aaoh4NvjX---0--849.txtmap'
        trueMapFile = 'GameContinuationEntries/should_discount_inferred_city_gathering_across_round_bonus___Aaoh4NvjX---0--849.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 849, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=849)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, botInitOnly=True)
        # replay moves for the 1 turns after turn 849
        simHost.queue_player_moves_str(general.player, 'None')  # this accounting repro does not depend on the bot's move selection
        # simHost.queue_player_moves_str(general.player, '8,6->8,5')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '4,4->3,4')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        statsBefore = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        fogArmyBefore = statsBefore.approximate_fog_army_available_total

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player)
        self.assertLess(stats.approximate_fog_army_available_total - fogArmyBefore, 100,
                        'round rollover must not treat every inferred fog move as fully efficient city gathering')
        self.assertLess(stats.approximate_fog_army_available_total, 250,
                        'the discounted city carry must not re-inflate the legacy overcredited pre-rollover fog pool back toward its old maximum')
        self.assertGreater(stats.approximate_fog_city_army, 80,
                           'ungathered or still-traversing city army must remain in the city pool instead of being carried wholesale into mobile fog army')
