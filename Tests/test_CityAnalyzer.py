from unittest.mock import patch

from BoardAnalyzer import BoardAnalyzer
from CityAnalyzer import CityAnalyzer
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase
from bot_ek0x45 import EklipZBot


class CityAnalyzerTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_centrality_distances = True
        bot.info_render_city_priority_debug_info = True
        bot.info_render_neutral_city_scores = True
        # bot.info_render_general_undiscovered_prediction_values = True

        return bot

    def test_analyzes_cities__produces_expandability(self):
        map, general = self.load_map_and_general(f'WonFullMapVisionSampleMaps/Be72k28nn---b--552.txtmap', turn=5)

        enemyGen = self.generate_opposite_general_and_give_tiles(map, general, tileAmount=45, armyOnTiles=3)

        analyzer = CityAnalyzer(map, general)

        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGen)

        analyzer.re_scan(boardAnalysis)

        # self.render_city_analysis_main_scores(map, boardAnalysis, analyzer)

        cityList = analyzer.get_sorted_neutral_scores()
        self.assertEqual(map.GetTile(14,6), cityList[0][0])
        self.assertEqual(map.GetTile(16,11), cityList[1][0])
        self.assertEqual(map.GetTile(12,3), cityList[2][0])
        self.assertEqual(map.GetTile(11,4), cityList[3][0])
        self.assertEqual(map.GetTile(13,11), cityList[4][0])
        self.assertEqual(map.GetTile(15,17), cityList[5][0])
        self.assertEqual(map.GetTile(5,0), cityList[6][0])
        self.assertEqual(map.GetTile(11,13), cityList[7][0])
        self.assertEqual(map.GetTile(7,7), cityList[8][0])

    def test_analyzes_cities__takes_city_behind_general_in_pocket(self):
        map, general = self.load_map_and_general(f'WonFullMapVisionSampleMaps/BeeYqbhU23---c--350.txtmap', turn=5)

        enemyGen = self.generate_opposite_general_and_give_tiles(map, general, tileAmount=75, armyOnTiles=3)

        analyzer = CityAnalyzer(map, general)

        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGen)

        analyzer.re_scan(boardAnalysis)

        # self.render_city_analysis_main_scores(map, boardAnalysis, analyzer)

        cityList = analyzer.get_sorted_neutral_scores()
        self.assertEqual(map.GetTile(0,13), cityList[0][0])
        self.assertEqual(map.GetTile(6,18), cityList[1][0])
        self.assertEqual(map.GetTile(7,17), cityList[2][0])
        self.assertEqual(map.GetTile(0,9), cityList[3][0])
        self.assertEqual(map.GetTile(5,9), cityList[4][0])

    def test_analyzes_cities__takes_cities_in_line_with_agressive_pathing(self):
        map, general = self.load_map_and_general(f'WonFullMapVisionSampleMaps/BemI6cUn2---a--80.txtmap', turn=5)

        enemyGen = self.generate_opposite_general_and_give_tiles(map, general, tileAmount=100, armyOnTiles=3)

        analyzer = CityAnalyzer(map, general)

        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGen)

        analyzer.re_scan(boardAnalysis)

        # self.render_city_analysis_main_scores(map, boardAnalysis, analyzer)

        cityList = analyzer.get_sorted_neutral_scores()
        self.assertEqual(map.GetTile(8,21), cityList[0][0])
        self.assertEqual(map.GetTile(10,18), cityList[1][0])
        self.assertEqual(map.GetTile(7,15), cityList[2][0])
        self.assertEqual(map.GetTile(2,18), cityList[3][0])
        self.assertEqual(map.GetTile(9,13), cityList[4][0])

    def test_analyzes_cities__enemy_city_analysis_makes_sense(self):
        map, general = self.load_map_and_general(f'WonFullMapVisionSampleMaps/Be72k28nn---b--552.txtmap', turn=5)

        enemyGen = self.generate_opposite_general_and_give_tiles(map, general, tileAmount=45, armyOnTiles=3)
        tilesToMakeEnemyCities = [
            map.GetTile(0, 10),
            map.GetTile(0, 4),
            map.GetTile(7, 7),
            map.GetTile(16, 11)
        ]

        for tile in tilesToMakeEnemyCities:
            map.update_visible_tile(tile.x, tile.y, tile_type=enemyGen.player, tile_army=tile.army, is_city=True, is_general=False)

        analyzer = CityAnalyzer(map, general)

        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGen)

        analyzer.re_scan(boardAnalysis)

        # self.render_city_analysis_main_scores(map, boardAnalysis, analyzer)

        cityList = analyzer.get_sorted_enemy_scores()
        self.assertEqual(map.GetTile(16,11), cityList[0][0])
        self.assertEqual(map.GetTile(7,7), cityList[1][0])
        # could go either way
        self.assertEqual(map.GetTile(0,4), cityList[2][0])
        self.assertEqual(map.GetTile(0,10), cityList[3][0])

    # def test_produces_plans_as_good_or_better_than_historical(self):
    #     projRoot = pathlib.Path(__file__).parent
    #     folderWithHistoricals = projRoot / f'../Tests/WonFullMapVisionSampleMaps'
    #     files = os.listdir(folderWithHistoricals)
    #     for file in files:
    #         map, general = self.load_map_and_general(f'WonFullMapVisionSampleMaps/{file}', turn=50)
    #
    #         with self.subTest(file=file.split('.')[0]):
    #             enemyGen = self.generate_opposite_general_and_give_tiles(map, general, tileAmount=100, armyOnTiles=3)
    #
    #             analyzer = CityAnalyzer(map, general)
    #
    #             boardAnalysis = BoardAnalyzer(map, general)
    #             boardAnalysis.rebuild_intergeneral_analysis(enemyGen)
    #
    #             analyzer.re_scan(boardAnalysis)
    #
    #             self.render_city_analysis_main_scores(map, boardAnalysis, analyzer)

    def render_city_analysis_main_scores(self, map: MapBase, boardAnalysis: BoardAnalyzer, cityAnalysis: CityAnalyzer):
        viewInfo = self.get_renderable_view_info(map)
        tileScores = cityAnalysis.get_sorted_neutral_scores()
        enemyTileScores = cityAnalysis.get_sorted_enemy_scores()

        for i, ts in enumerate(tileScores):
            tile, cityScore = ts
            viewInfo.midLeftGridText[tile] = f'c{i}'
            EklipZBot.add_city_score_to_view_info(cityScore, viewInfo)

        for i, ts in enumerate(enemyTileScores):
            tile, cityScore = ts
            viewInfo.midLeftGridText[tile] = f'm{i}'
            EklipZBot.add_city_score_to_view_info(cityScore, viewInfo)

        self.render_view_info(map, viewInfo, 'whatever')

    def test_should_take_city_as_quick_as_possible(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_city_as_quick_as_possible___HltY61xph---b--100.txtmap'
        map, general, enemyGen = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGen.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=20)

    def test_should_not_take_city_in_middle_of_map_right_in_front_of_enemy_army_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_city_in_middle_of_map_right_in_front_of_enemy_army_lol___Se6KaySp2---a--186.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 186)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=186)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)
        city = self.get_player_tile(11, 12, simHost.sim, general.player)
        self.assertTrue(city.isNeutral)

    def test_should_never_take_city_so_far_from_play_area__should_contest_red_city_instead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_take_city_so_far_from_play_area__should_contest_red_city_instead___BlFGDfup2---b--510.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 510, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=510)

        simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap)

        # simHost.make_player_afk(enemyGeneral.player)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=45)
        self.assertIsNone(winner)
        badCity = self.get_player_tile(13,5, simHost.sim, general.player)
        self.assertEqual(-1, badCity.player)

        enemyCityToContest = self.get_player_tile(12, 11, simHost.sim, general.player)
        self.assertGreater(enemyCityToContest.turn_captured, 520, 'should have tried to contest the city, if not own it outright')

    def test_should_choose_the_city_between_players(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_choose_the_city_between_players___0Z_4Pw4rv---1--151.txtmap'
        map, general, allyGen, enemyGeneral, enAllyGen = self.load_map_and_generals_2v2(mapFile, 151, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=151)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        bot = self.get_debug_render_bot(simHost, general.player)
        scores = bot.cityAnalyzer.get_sorted_neutral_scores()
        topCity, topScore = scores[0]

        if debugMode:
            simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=30)

        self.assertEqual(topCity, simHost.get_player_map(general.player).GetTile(21, 9))

    def test_should_prefer_low_cost_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prefer_low_cost_cities___Sl4jmdHEp---1--168.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 168, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=168)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()

        scores = bot.cityAnalyzer.get_sorted_neutral_scores()
        topCity, topScore = scores[0]

        self.assertEqual(topCity, simHost.get_player_map(general.player).GetTile(5, 1))

        if debugMode:
            simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=30)

    def test_should_never_take_indefensible_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_take_indefensible_city___Na1UAThJE---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,9->9,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

        self.assertOwned(-1, playerMap.GetTile(10, 5), 'should not capture indefensible city, just all-in instead, realistically')

    def test_should_not_take_contested_neutral_city_on_enemy_frontline(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=614)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 614
        simHost.queue_player_moves_str(1, '7,2->8,2->9,2  7,5->8,5->9,5->9,4->9,3->9,2  8,0->8,1->8,2->9,2->10,2->11,2->12,2->13,2->13,3->13,4->13,5->13,6->13,7->12,7->12,8->12,9->11,9->11,10->11,11')  # replay moves: zzd_bot release
        # proof: correct behavior is to never send army into the contested 11,10 neutral city. The enemy
        # is as close to it as we are (enemy tiles within 2 of the city, ~84 army stack arrives t631-638)
        # so even a successful capture is unholdable; in the live game the enemy took it at t638 with 85
        # army. The enemy replay stack cannot reach the city inside the 10 turn window, so the assert
        # below only measures whether WE commit troops to it.
        # simHost.queue_player_moves_str(general.player, 'none  none  none  none  none  none  none  none  none  none')
        # simHost.queue_player_moves_str(general.player, '11,12->11,11->11,10  3,17->3,16->3,15->3,14->3,13->4,13->5,13  17,16->17,15->17,14  5,13->6,13  17,14->17,13  6,13->6,12  17,13->16,13  6,12->7,12  16,13->16,12  7,12->8,12  18,12->17,12->16,12->15,12->14,12->14,11->14,10->14,9->13,9')  # replay line for Human.exe (the bug: marches down col 11 and captures 11,10 at t616)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        contestedCity = self.get_player_tile(11, 10, simHost.sim, general.player)
        self.assertTrue(contestedCity.isNeutral, 'bot must not capture the contested 11,10 neutral city on the enemy frontline - it is as close to the enemy as to us and cannot be held')

    def test_loop_exploitability__factor_applies_to_city_distance_scoring(self):
        # the 11,10 city on this fixture is a textbook abusable loop: a mountain wall separates it
        # from our defensive posture, so the enemy captures it and then loops the wall at our general.
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)

        analyzer = CityAnalyzer(map, general)
        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGeneral)

        analyzer.re_scan(boardAnalysis)

        contested = map.GetTile(11, 10)
        score = analyzer.city_scores[contested]
        self.assertGreater(score.loop_exploitability, 100, 'the 11,10 loop is horrific (gen pair alone: 4*16 - 9 = 55, x3 weighted)')
        self.assertGreater(score.loop_exploitability_factor, 3.0, 'exploitability 165 -> factor 229/64 ~= 3.58')
        self.assertEqual(9, score.distance_from_player_general, 'distance scoring keeps the true general distance')
        self.assertLess(score.raw_general_distances_ratio, 1.0, 'the raw ratio uses only true distances')
        self.assertGreater(score.general_distances_ratio, 2.0, 'loop-inflated ratio must read as much closer to enemy than to us')

    def test_loop_exploitability__cache_reuse_and_invalidation(self):
        # loop analysis is expensive-ish (~1ms/city); it must only recompute when map pathability
        # changes (city captures / discovered ownership flips -> reset_reachability), not every scan.
        trueMapFile = 'GameContinuationEntries/should_not_take_contested_neutral_city_on_enemy_frontline___1DYwJ6vgp---0--614.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 614, fill_out_tiles=True)

        analyzer = CityAnalyzer(map, general)
        boardAnalysis = BoardAnalyzer(map, general)
        boardAnalysis.rebuild_intergeneral_analysis(enemyGeneral)

        analyzer.re_scan(boardAnalysis)
        contested = map.GetTile(11, 10)
        self.assertIn(contested, analyzer._loop_analysis_cache)
        firstResult = analyzer._loop_analysis_cache[contested]
        self.assertGreater(len(analyzer.new_loop_analyses), 0, 'fresh analysis turn must queue render data')

        analyzer.re_scan(boardAnalysis)
        self.assertIs(analyzer._loop_analysis_cache[contested], firstResult, 'unchanged pathability must reuse cached loop analysis')
        self.assertEqual(0, len(analyzer.new_loop_analyses), 'cache-hit scans produce no fresh render data')

        analyzer.reset_reachability()
        self.assertEqual(0, len(analyzer._loop_analysis_cache), 'pathability change must invalidate the loop cache')

        analyzer.re_scan(boardAnalysis)
        self.assertIsNot(analyzer._loop_analysis_cache[contested], firstResult, 'invalidated cache must recompute')
        self.assertGreater(len(analyzer.new_loop_analyses), 0, 'recomputed analysis re-queues render data')

    def test_loop_detector_should_not_throw_on_disconnected_fog(self):
        # Live ffa 6MUtL8Xax t409-t420: LoopDetector._walk_downhill crashed every turn
        # ('no downhill neighbor at 17,15 (dist 4) toward 14,14') because fog-converted
        # TILE_OBSTACLE predictions flipped passability outside the generals' reachable
        # flood, where update_reachable's pathable-count proxy could not see the change
        # and the cached distance matrices went stale. The unit-level contract test is
        # UnitTests/test_LoopDetector.py::test_passability_flip_outside_reachable_flood__invalidates_distance_matrices;
        # this sim smoke exercises re_scan/loop analysis/fog-conversion lifecycles on the
        # real dense endgame fog state - any analyzer crash propagates out of run_sim.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/loop_detector_should_not_throw_on_disconnected_fog___6MUtL8Xax---5--420.txtmap'
        trueMapFile = 'GameContinuationEntries/loop_detector_should_not_throw_on_disconnected_fog___6MUtL8Xax---5--420.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 420, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=420)

        self.enable_search_time_limits_and_disable_debug_asserts()
        # Tests/test_BotBehavior.py::test_should_commit_to_recapture_or_forward_rally (same game):
        # on this >1000-tile FFA map the live bot carries intergeneral_analysis across
        # throttled turns, but a resumed game cannot serialize it. Force one initial
        # rebuild, then restore the live throttle for the actual replayed turns.
        originalInitialize = EklipZBot.initialize_from_map_for_first_time

        def initializeWithIntergeneralRebuild(bot: EklipZBot, initMap: MapBase) -> None:
            originalInitialize(bot, initMap)
            bot.is_lag_massive_map = False

        with patch.object(EklipZBot, 'initialize_from_map_for_first_time', initializeWithIntergeneralRebuild):
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.get_bot(general.player).is_lag_massive_map = map.rows * map.cols > 1000
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)
