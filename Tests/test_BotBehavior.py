import logbook
import random
import typing
from unittest.mock import patch

import SearchUtils
from BotModules.BotStateQueries import BotStateQueries
from Directives import Timings
from Gather.GatherCapturePlan import GatherCapturePlan
from MapMatrix import MapMatrix
from Path import Path
from Sim.GameSimulator import GameSimulatorHost
from Strategy.WinConditionAnalyzer import WinCondition
from TestBase import TestBase
from bot_ek0x45 import EklipZBot
from base.client.map import MapBase
from base.client.tile import Tile, TILE_FOG
from BotModules.BotCombatOps import BotCombatOps
from BotModules.BotTimings import BotTimings

class BotBehaviorTests(TestBase):

    def test_should_continue_gathering_due_to_out_of_play_area_tiles(self):
        debugMode = TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_gathering_due_to_out_of_play_area_tiles_Bgb_HS_h2---b--264.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 264, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # simHost = GameSimulatorHost(map)
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, allAfkExceptMapPlayer=True)
        # alert both players of each others general
        simHost.sim.players[enemyGeneral.player].map.update_visible_tile(general.x, general.y, general.player, general.army, is_city=False, is_general=True)
        simHost.sim.players[general.player].map.update_visible_tile(enemyGeneral.x, enemyGeneral.y, enemyGeneral.player, enemyGeneral.army, is_city=False, is_general=True)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=30)

        # TODO TEST, bot died because it executed a short gather timing cycle and left all its army on the left of the map expanding

    def test_army_tracker_should_not_keep_seeing_city_as_moving_back_into_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/army_tracker_should_not_keep_seeing_city_as_moving_back_into_fog___SxnQ2Hun2---b--413.txtmap'
        for afk in [True, False]:
            with self.subTest(afk=afk):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 413, fill_out_tiles=True)

                self.enable_search_time_limits_and_disable_debug_asserts()

                # simHost = GameSimulatorHost(map)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=242)
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=afk)
                # alert both players of each others general
                simHost.sim.players[enemyGeneral.player].map.update_visible_tile(general.x, general.y, general.player, general.army, is_city=False, is_general=True)
                simHost.sim.players[general.player].map.update_visible_tile(enemyGeneral.x, enemyGeneral.y, enemyGeneral.player, enemyGeneral.army, is_city=False, is_general=True)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=50)
                self.assertIsNone(winner)
                self.assertNoRepetition(simHost, minForRepetition=4)

    def test_should_not_sit_there_and_die_when_enemy_army_around_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_sit_there_and_die_when_enemy_army_around_general___Sx5e6iFnh---b--406.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 406, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=406)
        # simHost = GameSimulatorHost(map)
        simHost = GameSimulatorHost(map, playerMapVision=rawMap, player_with_viewer=general.player)
        # alert both players of each others general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        simHost.reveal_player_general(playerToReveal=enemyGeneral.player, playerToRevealTo=general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=150)

    def test_should_intercept_army_and_kill_incoming_before_it_does_damage(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_intercept_army_and_kill_incoming_before_it_does_damage___rliiLZ7ph---b--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.bot_hosts[general.player].eklipz_bot.next_scrimming_army_tile = self.get_player_tile(10, 13, simHost.sim, general.player)
        simHost.sim.ignore_illegal_moves = True
        # some of these will be illegal if the bot does its thing and properly kills the inbound army
        simHost.queue_player_moves_str(enemyGeneral.player, '12,12 -> 11,12 -> 10,12 -> 9,12 -> 8,12 -> 7,12')

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=5.0, turns=3)
        self.assertIsNone(winner)
        self.assertPlayerTileCount(simHost, enemyGeneral.player, 66)

    def test_should_never_still_think_enemy_general_is_away_from_visible_enemy_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_still_think_enemy_general_is_away_from_visible_enemy_tile___Hg5aAap2n---a--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        self.begin_capturing_logging()
        bot = simHost.bot_hosts[general.player].eklipz_bot
        # should ABSOLUTELY think the enemy general is right around 12,6 in this situation
        self.assertLess(bot.distance_from_opp(map.GetTile(12, 16)), 3)

    def test_should_not_think_defending_economy_against_fog_player(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_think_defending_economy_against_fog_player___HltY61xph---b--143.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 143, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=143)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=30)

        self.assertIsNone(winner)
        # should have captured tiles.
        self.assertGreater(simHost.sim.players[general.player].map.players[general.player].tileCount, 75)

    def test_kill_path__should_intercept_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_scrim_against_incoming_army__turn_241.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 241, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=241)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

    def test_should_intercept_and_kill_threats_before_exploring_or_expanding(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_and_kill_threats_before_exploring_or_expanding___SebV_WNpn---b--288.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 288, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=288)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_intercept_and_kill_threats_before_exploring_or_expanding")

    def test_should_intercept_army_and_not_loop_on_threatpath(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_army_and_not_loop_on_threatpath___SxxfQENp2---b--426.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 426, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

    def test_should_not_panic_gather_and_complete_the_general_search_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_panic_gather_and_complete_the_general_search_kill___SgBVnDtph---b--893.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 893, fill_out_tiles=True)
        genPlayer = general.player

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=893)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,7->3,8->3,9->3,10->3,11->4,11->5,11->5,12')
        simHost.bot_hosts[enemyGeneral.player].eklipz_bot.is_all_in_losing = True
        simHost.bot_hosts[enemyGeneral.player].eklipz_bot.all_in_losing_counter = 200
        simHost.bot_hosts[general.player].eklipz_bot.armyTracker.emergenceLocationMap[enemyGeneral.player][rawMap.GetTile(0, 3)] = 150
        simHost.bot_hosts[general.player].eklipz_bot.armyTracker.emergenceLocationMap[enemyGeneral.player][rawMap.GetTile(0, 8)] = 100
        # simHost.bot_hosts[general.player].eklipz_bot.all_in_counter = 200

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        # simHost.reveal_player_general(playerToReveal=enemyGeneral.player, playerToRevealTo=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=150)
        self.assertEqual(winner, genPlayer)

    def test_should_begin_killing_enemy_territory_nearby_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        cases = [
            ('GameContinuationEntries/should_begin_killing_enemy_territory_nearby_general__v2___HeTmhYF6h---b--450.txtmap', 450, 7),
            ('GameContinuationEntries/should_begin_killing_enemy_territory_nearby_general__v3___HeTmhYF6h---b--600.txtmap', 600, 9),
            ('GameContinuationEntries/should_begin_killing_enemy_territory_nearby_general___HeTmhYF6h---b--300.txtmap', 300, 5),
        ]
        for mapName, turn, requireCapturedTilesNearGen in cases:
            with self.subTest(mapName=mapName.split('/')[1], turn=turn):
                map, general, enemyGeneral = self.load_map_and_generals(mapName, turn, fill_out_tiles=True)
                enTiles = [
                    (8,15),
                    (8,16),
                    (8,14),
                    (9,16),
                    (10,15),
                    (10,16),
                    (10,17),
                ]

                for x, y in enTiles:
                    tile = map.GetTile(x, y)
                    tile.player = enemyGeneral.player
                    tile.army = 2

                self.enable_search_time_limits_and_disable_debug_asserts()

                # Grant the general the same fog vision they had at the turn the map was exported
                rawMap, _ = self.load_map_and_general(mapName, respect_undiscovered=True, turn=turn)

                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

                for x, y in enTiles:
                    simHost.sim.set_tile_vision(playerToRevealTo=general.player, x=x, y=y, hidden=True, undiscovered=True)

                # simHost.make_player_afk(enemyGeneral.player)

                # alert enemy of the player general
                simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.3, turns=50)
                self.assertIsNone(winner)
                # there will be 1 army bonus so the avg army will be at least 2.
                self.assertGatheredNear(simHost, general.player, x=15, y=12, radius=4, requiredAvgTileValue=3.3)
                self.assertCleanedUpTilesNear(simHost, general.player, x=9, y=14, radius=4, capturedWithinLastTurns=39, requireCountCapturedInWindow=requireCapturedTilesNearGen)
                self.assertNoRepetition(simHost, minForRepetition=1)

    def test_should_not_go_fog_diving_at_8_12__should_intercept_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_go_fog_diving_at_8_12__should_intercept_army___BlfAnK5ah---a--78.txtmap'
        map, general = self.load_map_and_general(mapFile, 78)
        enemyGeneral = map.GetTile(15, 3)
        enemyGeneral.isGeneral = True
        enemyGeneral.player = (general.player + 1) & 1
        self.ensure_player_tiles_and_scores(map, general, 25, 59, enemyGeneral=enemyGeneral, enemyGeneralTileCount=31, enemyGeneralTargetScore=59)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=78)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)
        simHost.queue_player_moves_str(enemyGeneral.player, '4,11->4,10->3,10->2,10->1,10->1,11->1,12->1,13')

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=6)
        self.assertIsNone(winner)

    def test_should_recapture_city_instantly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_recapture_city_instantly___SxnWy0963---b--516.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 516, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=516)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=2)
        self.assertIsNone(winner)
        city = self.get_player_tile(16, 4, simHost.sim, map.player_index)
        self.assertEqual(map.player_index, city.player)

    def test_should_not_find_no_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_find_no_moves___SlmKICqa3---a--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.targetPlayerExpectedGeneralLocation = self.get_player_tile(16, 20, simHost.sim, general.player)
        bot.armyTracker.emergenceLocationMap[enemyGeneral.player][rawMap.GetTile(16, 20)] = 200

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=50)
        self.assertIsNone(winner)

    def test_should_not_incorrectly_dive_enemy_king_in_repetition_with_not_enough_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_incorrectly_dive_enemy_king___Bxpq_9pa2---b--437.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 437, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=437)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=15)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost, minForRepetition=1)

    def test_should_not_keep_moving_back_to_general_and_take_the_fucking_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_the_fucking_city___SxwaZRG0h---b--330.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 330, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=330)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost)

    def test_should_plan_through_neutral_city_quick_kill_flank(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_plan_through_neutral_city_quick_kill_flank___BxU_GGgA3---a--583.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 583, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        # Grant the general the same fog vision they had at the turn the map was exported
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=583)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap)

        # alert enemy of the player general
        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_plan_through_neutral_city_quick_kill_flank")

    def test_should_not_make_silly_threat_killer_move__when_already_safe_4_8__5_8(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_duplicate_army_back_into_fog_on_small_player_intersection___HeEzmHU03---0--350.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 350, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=350)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap,
                                    allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,9->5,8')
        move = self.get_debug_render_bot(simHost, general.player).find_move()
        self.assertNotEqual(self.get_player_tile(5, 8, simHost.sim, general.player), move.dest)

    def test_should_complete_danger_tile_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_danger_tile_kill___Bgk8TIUR2---0--108.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 108, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=108)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=4)
        self.assertIsNone(winner)

        tile = self.get_player_tile(2, 12, simHost.sim, general.player)
        self.assertEqual(general.player, tile.player)
        self.assertNoRepetition(simHost)

    def test_should_not_failed_defense_king_kill_against_undisc_king_when_can_still_save(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_failed_defense_king_kill_against_undisc_king_when_can_still_save___HxJcBYIC3---1--456.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 456, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=456)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,9->13,9->14,9->14,8->15,8->15,7->16,7->16,6->16,5->15,5')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

    def test_should_immediately_stop_capturing_city_path_when_enemy_kill_threat_on_board(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_immediately_stop_capturing_city_path_when_enemy_kill_threat_on_board___7QbjJj-_e---1--284.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 284, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=284)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.curPath = Path()
        bot.curPath.add_next(self.get_player_tile(14, 5, simHost.sim, general.player))
        bot.curPath.add_next(self.get_player_tile(13, 5, simHost.sim, general.player))
        bot.curPath.add_next(self.get_player_tile(13, 4, simHost.sim, general.player))
        bot.curPath.add_next(self.get_player_tile(12, 4, simHost.sim, general.player))
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->8,5->9,5->10,5->10,6->10,7->11,7->12,7->13,7->14,7->15,7->15,6->15,5->16,5')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

    def test_should_kill_enemy_with_long_path_because_enemy_doesnt_know_gen_location(self):
        """
        We expect because the enemy doesn't know the players general,
        and the player has the 21,19 tile that can add to the kill, we
        would expect the bot to dive the enemy general with the 21,19 tile.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_enemy_with_long_path_because_enemy_doesnt_know_gen_location___EKs6kvfAx---4--278.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 278, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=278)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        shouldKillEnemyGen = self.get_player_tile(24, 13, simHost.sim, general.player)
        simHost.queue_player_moves_str(shouldKillEnemyGen.player, '24,19->24,20->24,21->24,22->25,22->25,23->25,24->24,24->23,24->22,24->22,23->21,23')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)
        self.assertEqual(general.player, shouldKillEnemyGen.player)

    def test_should_kill_enemy_general_when_visible_and_clear_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_enemy_general_when_visible_and_clear_kill___gt42fVaoA---1--204.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 204, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=204)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=2)
        self.assertEqual(map.player_index, winner)

    def test_should_defend_attack_and_then_gather_faraway_army_to_defend_king_instead_of_explore(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_attack_and_then_gather_faraway_army_to_defend_king_instead_of_explore___rEHnyqePg---5--326.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 326, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=326)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '21,16->21,15->21,14->21,13->21,12->21,11->22,11->22,10->23,10->23,9->23,8->23,7->23,6->23,5->23,4->23,3->23,2')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        simHost.reveal_player_general(playerToReveal=enemyGeneral.player, playerToRevealTo=general.player, hidden=True)
        simHost.sim.set_tile_vision(general.player, 21, 16, undiscovered=True, hidden=True)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=1.525, turns=120)
        self.assertNotEqual(enemyGeneral.player, winner)
        expectGathered = [
            self.get_player_tile(2, 18, simHost.sim, general.player),
            self.get_player_tile(9, 25, simHost.sim, general.player),
            self.get_player_tile(11, 20, simHost.sim, general.player),
            self.get_player_tile(6, 16, simHost.sim, general.player),
            self.get_player_tile(6, 8, simHost.sim, general.player),
            self.get_player_tile(13, 3, simHost.sim, general.player),
        ]

        for tile in expectGathered:
            self.assertLess(tile.army, 50, f'should have gathered {str(tile)}, instead found {tile.army} army')

        bot = self.get_debug_render_bot(simHost, general.player)
        armyNear = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot,bot.target_player_gather_path.tileList, distance=4)
        self.assertGreater(armyNear, 350)

    def test_should_not_vacate_general_with_army_scrim(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_vacate_general_with_army_scrim___tsOrHo4fQ---3--326.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 326, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=326)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,9->14,9->14,10')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=3)
        self.assertIsNone(winner)

    def test_should_not_dodge_off_general_into_death_with_depth_2_kill_on_danger_tile(self):
        for moveCombo in ['16,7->16,6->17,6', '16,7->17,7->17,6']:
            with self.subTest(moveCombo=moveCombo):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_not_dodge_off_general_into_death_with_depth_2_kill_on_danger_tile___qA8EaWOHA---0--204.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 204, fill_out_tiles=True)

                self.enable_search_time_limits_and_disable_debug_asserts()

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=204)

                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, moveCombo)

                simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=3)
                self.assertIsNone(winner)

    def test_shouldnt_loop_killing_gen_adjacent_vision_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_loop_killing_gen_adjacent_vision_army___JLO-6iSbd---1--290.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 290, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=290)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '3,4->3,5->3,4->3,5->3,4->3,5->3,4->3,5->3,4->3,5')
        simHost.sim.ignore_illegal_moves = True

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=20)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost, repetitionPlayer=general.player, minForRepetition=2)

    def test_should_not_repetition_killing_danger_tile_part2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_repetition_killing_danger_tile_part2___JLO-6iSbd---1--301.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 301, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=301)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost, repetitionPlayer=general.player)

    def test_should_gather_in_this_position__not_expand_or_take_neut_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_in_this_position__not_expand_or_take_neut_city___W1-GU94LD---0--423.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 423, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=423)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,1->11,1->10,1->9,1->8,1->7,1->6,1->5,1->5,2->4,2->4,3->3,3->3,4->2,4->2,5->2,6->2,7->2,8->3,8')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=21)
        self.assertIsNone(winner)

    def test_should_not_loop_trying_to_take_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_loop_trying_to_take_city___og1Mc5U9k---1--282.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 282, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=282)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost)

    def test_should_spend_nearly_full_cycle_gathering_out_of_play_armies(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_spend_nearly_full_cycle_gathering_out_of_play_armies___Nw5bXrfqz---0--102.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 102, fill_out_tiles=True, respect_player_vision=True)
        for x in range(5, 15):
            y = 6
            tile = map.GetTile(x, y)
            tile.army = 0
            tile.player = -1
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 2, 2)

        def update_player(t: Tile):
            t.player = enemyGeneral.player
            t.army = 2

        SearchUtils.breadth_first_foreach(map, [enemyGeneral], 3, update_player)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=102)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.targetPlayerExpectedGeneralLocation = self.get_player_tile(14, 5, simHost.sim, general.player)
        bot.armyTracker.emergenceLocationMap = [MapMatrix(rawMap, 0) for p in map.players]
        bot.timings = Timings(50, 5, 20, 31, 0, 0, disallowEnemyGather=False)
        bot.behavior_out_of_play_defense_threshold = 0.3

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.7, turns=75)
        self.assertIsNone(winner)

        sumArmyNear = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot,bot.shortest_path_to_target_player.tileList, distance=3)
        self.assertGreater(sumArmyNear, 60)

    def test_should_not_leave_large_tile_in_middle_of_territory__should_continue_attack__dies_to_completely_inefficient_flank_all_the_way_around_right_side_due_to_sitting_on_71_in_middle(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_leave_large_tile_in_middle___tcponLahM---1--284.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 284, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=284)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_leave_large_tile_in_middle_of_territory__should_continue_attack__dies_to_completely_inefficient_flank_all_the_way_around_right_side_due_to_sitting_on_71_in_middle")

    def test_should_treat_edge_flanks_as_danger_potential_and_tendril_outwards(self):
        # See test above this one,
        #  test_should_not_leave_large_tile_in_middle_of_territory__should_continue_attack__dies_to_completely_inefficient_flank_all_the_way_around_right_side_due_to_sitting_on_71_in_middle
        #  same map file.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_treat_edge_flanks_as_danger_potential_and_tendril_outwards___tcponLahM---1--284.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 284, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=284)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_treat_edge_flanks_as_danger_potential_and_tendril_outwards")

    def test_should_not_go_hunting_in_stupid_scenarios_while_quick_kill_gathering(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_go_hunting_in_stupid_scenarios_while_quick_kill_gathering___Jaq8EdMtO---0--180.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 180, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=180)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.is_all_in_army_advantage = True
        bot.all_in_army_advantage_counter = 33
        bot.all_in_army_advantage_cycle = 75

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertEqual(map.player_index, winner)

    def test_should_not_dodge_off_general_and_die(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_dodge_off_general_and_die___LpxIND79i---1--215.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 215, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=215)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,13->9,13->9,14')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

    def test_should_gather_from_out_of_play_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_from_out_of_play_tiles___sN_jR1oaU---0--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_gather_from_out_of_play_tiles")

    def test_should_not_expand_past_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expand_past_threat___D4vFUocUu---1--130.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 130, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=130)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,11->9,11->10,11->11,11->12,11')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)
        shouldNotBeEnemy = self.get_player_tile(12, 11, simHost.sim, general.player)
        self.assertEqual(general.player, shouldNotBeEnemy.player)

    def test_should_enter_rapid_city_expansion_massive_map_mode(self):
        # Bot should see that it has lots of army advantage and lots of available cities and enemy general has not
        # explored its space, and it should convert the army into all neutral cities available to it immediately.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_enter_rapid_city_expansion_massive_map_mode___-zS5mB7xt---3--444.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 444, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=444)

        simHost = GameSimulatorHost(map, player_with_viewer=-2, playerMapVision=rawMap, allAfkExceptMapPlayer=False)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=100)
        self.assertIsNone(winner)
        player_map = simHost.get_player_map(general.player)
        self.assertGreater(player_map.players[general.player].cityCount, 12)

    def test_should_leave_200_army_near_general_as_anti_fog_abuse_in_winning_game(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_leave_200_army_near_general_as_anti_fog_abuse_in_winning_game___7V34R1hBO---0--500.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 500, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=500)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=100)
        self.assertIsNone(winner)

        playerArmyNearAmt = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot,[general], distance=6, player=general.player)
        self.assertGreater(playerArmyNearAmt, 190)

    def test_should_not_failed_defense_altKingKillPath_unnecessarily(self):
        # TODO gather defense isn't gathering towards the skinniest part of the shortest pathway tileset, and
        #  the result is inconsistent defensive gather predictions when the attack doesn't take the anticipated path.
        #  gathering to the closest tiles to the threat, or to the skinniest tiles in the threat pathway would result
        #  in much more consistent gathers.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_failed_defense_altKingKillPath_unnecessarily___tFjnTXPts---0--377.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 377, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=377)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,11->11,12->10,12->9,12->8,12->7,12->7,13->6,13->6,14->5,14->5,15->5,16->4,16->3,16->2,16')

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=2.5, turns=20)
        self.assertIsNone(winner)

    def test_should_rapid_city_expand_in_unexplored_ffa_situation(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_rapid_city_expand_in_unexplored_ffa_situation___pt9T7lYGI---1--370.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 370, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 4, 20)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=370)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        genMap = simHost.get_player_map(general.player)
        genPlayer = genMap.players[general.player]
        targPlayer = genMap.players[enemyGeneral.player]
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=150)
        self.assertIsNone(winner)

        cityDiff = genPlayer.cityCount - targPlayer.cityCount

        self.assertGreater(cityDiff, 7, 'should switch to rapid city expand mode because no player aggression')

    def test_should_stop_rapid_expanding_when_attacked_in_unexplored_ffa_situation(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_rapid_city_expand_in_unexplored_ffa_situation___pt9T7lYGI---1--370.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 370, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 4, 20)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=370)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        bBot = simHost.get_bot(enemyGeneral.player)
        bBot.all_in_losing_counter = 200
        bBot.is_all_in_losing = True
        # 50 turns to rapid expand before other player starts attacking. Other bot will gather for ~50 turns

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        # make it so A doesn't know B knows its gen location. Just telling b its gen location to trigger aggression from B, not actually relevant to the test.
        bot._map.players[enemyGeneral.player].knowsKingLocation = False

        self.begin_capturing_logging()
        genMap = simHost.get_player_map(general.player)
        genPlayer = genMap.players[general.player]
        targPlayer = genMap.players[enemyGeneral.player]

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=150)
        if winner is not None:
            self.assertEqual(genPlayer.index, winner)

        cityDiff = genPlayer.cityCount - targPlayer.cityCount

        self.assertGreater(cityDiff, 4, 'should have taken at least some cities before switching gears to defense')
        self.assertLess(cityDiff, 9, 'should not have kept up the rapid city taking once dominating econ and under attack')

    def test_should_expand_effectively(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_19_years_to_make_move___HN1IDtUZ4---1--54.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 54, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=54)

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=46)
        self.assertIsNone(winner)
        genMap = simHost.get_player_map(general.player)
        self.assertGreater(genMap.players[general.player].tileCount, 50)  # actually can probably capture more than 50...?

    def test_should_not_try_to_trade_when_not_sure_of_general_location(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_try_to_trade_when_not_sure_of_general_location___2WlVf4R5G---0--182.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 182, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=182)

        self.enable_search_time_limits_and_disable_debug_asserts()

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        self.set_general_emergence_around(4, 4, simHost, general.player, enemyGeneral.player)

        simHost.queue_player_moves_str(enemyGeneral.player, '2,8->2,9->2,10->2,11->3,11->4,11->4,12->5,12->6,12->7,12->7,13->8,13->8,14->8,15->9,15->10,15')
        simHost.queue_player_moves_str(general.player, '6,9->5,9')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=5.0, turns=15)
        self.assertIsNone(winner)

    def test_should_not_fail_defense(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_fail_defense___B3wF_LC3Y---4--599.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 599, fill_out_tiles=True)

        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 23, 6)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=599)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)

        self.set_general_emergence_around(17, 1, simHost, general.player, enemyGeneral.player)

        simHost.queue_player_moves_str(enemyGeneral.player, '12,8->12,9->12,10->12,11->12,12->12,13->11,13->11,14->11,15->11,16->11,17->11,18->11,19->12,19->12,20->12,21->12,22->12,23->12,24->11,24')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=25)
        self.assertIsNone(winner)

    def test_should_prioritize_attack_paths_through_indirect_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prioritize_attack_paths_through_indirect_fog___qEDoraK55---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 17, 18)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        self.set_general_emergence_around(14, 18, simHost, general.player, enemyGeneral.player, emergenceAmt=40)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = None
        bot.recalculate_player_paths(force=True)

        simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=30)
        self.assertIsNone(winner)
        self.assertIn(bot._map.GetTile(17, 11), bot.target_player_gather_path.tileSet)
        self.assertIn(bot._map.GetTile(17, 12), bot.target_player_gather_path.tileSet)
        self.assertIn(bot._map.GetTile(17, 13), bot.target_player_gather_path.tileSet)
        self.assertGreater(simHost.get_player_map(general.player).players[general.player].tileCount, 50)

    def test_should_prepare_for_flanks_the_way_humans_would_plan_them(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prepare_for_flanks_the_way_humans_would_plan_them___tXhUT4E-o---0--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        self.set_general_emergence_around(14, 11, simHost, general.player, enemyGeneral.player, 10)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = None
        # simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=30)
        self.assertIsNone(winner)

        tiles = [
            self.get_player_tile(5, 19, simHost.sim, general.player),
            self.get_player_tile(6, 19, simHost.sim, general.player),
            self.get_player_tile(7, 19, simHost.sim, general.player),
            self.get_player_tile(8, 19, simHost.sim, general.player),
        ]

        for tile in tiles:
            self.assertEqual(general.player, tile.player, "should have gathered to the most obvious human flank path with the most visionless tiles.")

    def test_should_continue_attack_over_switching_to_econ_defense_over_large_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_attack_over_switching_to_econ_defense_over_large_tile___SgzO3laga---0--137.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 137, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        # self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        # self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=1.5, turns=15)
        self.assertIsNone(winner)

        pMap = simHost.get_player_map(general.player)
        self.assertGreater(pMap.players[general.player].tileCount, 84, "should have captured tiles instead of getting weird and defensive.")

    def test_should_not_run_army_away_from_threat_slash_city_gather_stupidly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_run_army_away_from_threat_slash_city_gather_stupidly___FUmJfZrMo---1--440.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 440, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 19, 0)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=440)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertIsNone(winner)

        cityA = self.get_player_tile(10, 17, simHost.sim, general.player)
        cityB = self.get_player_tile(11, 16, simHost.sim, general.player)

        self.assertEqual(general.player, cityA.player)
        self.assertEqual(general.player, cityB.player)

    def test_should_not_intercept_army_when_better_to_keep_expanding(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_intercept_army_when_better_to_keep_expanding___C0hgOAomT---0--145.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 145, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 10, 20)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=145)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,3->5,2->4,2->4,1->3,1->2,1')
        simHost.queue_player_moves_str(general.player, '12,14->12,15')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        pMap = simHost.get_player_map(general.player)
        self.assertEqual(56, pMap.players[general.player].tileCount)
        self.assertEqual(57, pMap.players[enemyGeneral.player].tileCount)

    def test_should_swap_timings_off_of_long_econ_defense(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_swap_timings_off_of_long_econ_defense___C0hgOAomT---0--192.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 192, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=192)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_swap_timings_off_of_long_econ_defense")

    def test_should_not_waste_rest_of_cycle_after_city_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_rest_of_cycle_after_city_capture___C0hgOAomT---0--186.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 186, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=186)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(general.player, '1,3->2,3')

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=14)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 60)

    def test_should_drop_defensive_timings_when_opp_takes_a_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_drop_defensive_timings_when_opp_takes_a_city___7GsHdUn99---0--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot._lastTargetPlayerCityCount = 1
        bot.timings = BotTimings.get_timings(bot)
        bot.timings.splitTurns = 42
        bot.timings.launchTiming = 42

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=12)
        self.assertIsNone(winner)

        self.assertPlayerTileCountGreater(simHost, general.player, 76)

    def test_should_intercept_army_instead_of_allowing_city_capture(self):
        # ref D:/KeptGeneralsLogs/almostBeatSpraget_Human.exe-1v1-2023-10-09_01-49-26---6ZAGySdUX
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_army_instead_of_allowing_city_capture___6ZAGySdUX---1--201.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 201, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 14, 6)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=201)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,5->7,4->6,4->5,4->5,3->5,2->4,2->4,1->3,1->2,1')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=9)
        self.assertIsNone(winner)

        city = self.get_player_tile(4, 1, simHost.sim, general.player)
        self.assertEqual(general.player, city.player, "should not have let Spraget capture the city")

    def test_should_play_defensive_when_just_recaptured_city(self):
        # ref D:/KeptGeneralsLogs/almostBeatSpraget_Human.exe-1v1-2023-10-09_01-49-26---6ZAGySdUX
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_play_defensive_when_just_recaptured_city___6ZAGySdUX---1--214.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 214, fill_out_tiles=True)
        self.move_enemy_general(map, enemyGeneral, 14, 6)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=214)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.assertGatheredNear(simHost, general.player, 4, 8, 4, requiredAvgTileValue=1.5)

    def test_should_over_gather_when_most_army_out_of_play(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_over_gather_when_most_army_out_of_play___wSZd30ZzN---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=32)
        self.assertIsNone(winner)

        self.assertPlayerTileCountLess(simHost, general.player, 60, "should have spent the whole time gathering defensively")

    def test_should_kill_enemy_general_lmao(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_kill_enemy_general_lmao___b3c0c2OqP---2--232.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 232, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=232)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=2)
        self.assertIsNotNone(winner)

    def test_should_attack_with_army_not_hold_on_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_with_army_not_hold_on_general___xL_qj5JaU---0--231.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 231, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=231)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=19)
        self.begin_capturing_logging()
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost)
        self.assertPlayerTileCountGreater(simHost, general.player, 73)

    def test_should_attack_with_army_not_hold_on_general_v2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_with_army_not_hold_on_general_v2___xL_qj5JaU---0--272.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 272, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=272)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.1, turns=20)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost, minForRepetition=3)
        self.assertPlayerTileCountGreater(simHost, general.player, 80)

    def test_should_not_loop_in_front_of_unmoving_smallish_armies(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_in_front_of_unmoving_smallish_armies___wIG-a2l63---0--344.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 344, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=344)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)
        self.assertNoRepetition(simHost)

        self.skipTest("TODO add asserts for should_not_loop_in_front_of_unmoving_smallish_armies")

    def test_should_not_actively_attack_52_army_but_lock_the_68_for_dealing_with_it_instead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_actively_attack_52_army_but_lock_the_68_for_dealing_with_it_instead___wIG-a2l63---0--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_actively_attack_52_army_but_lock_the_68_for_dealing_with_it_instead")

    def test_should_not_expand_up_into_main_attack_paths_with_tiles_along_them_main_attack_paths(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        """
        though I'll have to rework some stuff, I do know thats a mistake but haven't really been thinking of it as one of the major mistakes the bot is making
so in particular the thing that makes it a mistake is that that is the path that the pushes rally down eventually, and thus these moves are wasted when you come rallying down it and the bot has no response pushing up there
trying to think of how to codify that logically
like, if it were capturing those tiles out near the fringes, it would be fine, right?
in particular out near the fringes where you have less high value tiles nearby
so the data points here are:
On or near the likely attack path
The army it is using are tiles that are central to the board (where, if the 15 was up above and attacking downwards, that would also be fine, its really just because its pushing the 15 up out of its territory that is going to be on the attack path rather than down from territory that is uncontested / out of play that makes it bad)

and in particular, it is attacking parallel to the generals on that path (in this case towards you, but would also be bad if towards own gen)
rather than perpendicular, which is a weirdly specific thing to note but I think is actually super relevant. The 15 moving up is fine until the exact moment it starts pushing down towards your gen

Ethryn:
no, it's the fact that pushing the 15 up means that later on, when you're moving troops in that area, you're walking over land that you've already been on*
*i know you go a different route, but imo you'd prefer a bigger attack than taking two routes of land through that area

"""
        mapFile = 'GameContinuationEntries/should_not_expand_up_into_main_attack_paths_with_tiles_along_them_main_attack_paths___wIG-a2l63---0--304.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 304, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=304)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_expand_up_into_main_attack_paths_with_tiles_along_them_main_attack_paths")

    def test_should_launch_attack_before_spreading_leaf_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_attack_before_spreading_leaf_moves___wIG-a2l63---0--61.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 61, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=61)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_launch_attack_before_spreading_leaf_moves")

    def test_should_prep_attack_through_longest_enemy_tile_path_so_long_as_safe_on_shortest__move_gen_prediction_to_top(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        """
Peacemaker II — Today at 12:27 PM
I go all in @ closest location usually

EklipZ — Today at 12:28 PM
closest as in closest enemy tiles, or closest as in what you assume to be shortest path to enemy gen?
like here, top is technically closest, but bottom is by far closest enemy set of tiles
and bot should probably know top is closest here, too
if I improve the prediction algo

Peacemaker II — Today at 12:30 PM
closest enemy tiles
you don't want to attack close to enemy general ideally, because they have a shorter route to "get rid" of the armies in your general

getting ahead in armies 100% correlates to the amount of extra troops lying on your land/general

whoever has less extra troops will always get ahead
(this is @ the end of a round btw)
"""
        mapFile = 'GameContinuationEntries/should_prep_attack_through_longest_enemy_tile_path_so_long_as_safe_on_shortest__move_gen_prediction_to_top___wIG-a2l63---0--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_prep_attack_through_longest_enemy_tile_path_so_long_as_safe_on_shortest__move_gen_prediction_to_top")

    def test_should_not_loop(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop___y8deg9yKB---0--122.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 122, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=122)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_loop")

    def test_should_not_loop_intercepting_entangled_armies(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_intercepting_entangled_armies___HlMEz2Wzp---1--223.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 223, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=223)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        armyA = bot.get_army_at_x_y(4, 9)
        armyB = bot.get_army_at_x_y(3, 8)
        armyA.entangledArmies.append(armyB)
        armyB.entangledArmies.append(armyA)
        armyB.entangledValue = 25
        armyA.entangledValue = 25
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost, minForRepetition=2)

    def test_should_not_run_past_enemy_threat_with_small_army_when_cant_defend(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_run_past_enemy_threat_with_small_army_when_cant_defend___mWHfpzgKj---1--129.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 129, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)
        enVisionGen = rawMap.GetTile(enemyGeneral.x, enemyGeneral.y)
        enVisionGen.tile = TILE_FOG
        enVisionGen.army = 0
        enVisionGen.isGeneral = False
        enVisionGen.player = -1

        rawMap.generals[enemyGeneral.player] = None
        rawMap.players[enemyGeneral.player].general = None

        enVisionTile = rawMap.GetTile(16, 7)
        enVisionTile.tile = TILE_FOG
        enVisionTile.army = 0
        enVisionTile.isGeneral = False
        enVisionTile.player = -1

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,7->16,6->15,6->14,6->13,6->13,5->13,4->12,4->11,4->11,3->10,3->9,3->8,3->7,3->7,2->7,1->6,1')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.next_scrimming_army_tile = bot._map.GetTile(15, 5)
        self.set_general_emergence_around(20, 7, simHost, general.player, enemyGeneral.player, 5)
        # self.set_general_emergence_around(17, 9, simHost, general.player, enemyGeneral.player, 4)
        # self.set_general_emergence_around(16, 7, simHost, general.player, enemyGeneral.player, 8)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=15)
        self.assertIsNone(winner)

    def test_should_quickly_recapture_wall_break_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # https://generals.io/replays/089dxyou6
        mapFile = 'GameContinuationEntries/should_immediately_all_in_out_of_position_army_to_hold_wall_break_choke_city_captured_by_opp___089dxyou6---0--524.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 524, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 19, 17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=524)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertIsNone(winner)

        wallBreakCity = self.get_player_tile(12, 11, simHost.sim, general.player)
        self.assertEqual(general.player, wallBreakCity.player)

    def test_should_determine_cannot_safely_hold_out_of_position_top_left_cities_when_middle_wall_break_available_and_hold_wall(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # https://generals.io/replays/089dxyou6
        mapFile = 'GameContinuationEntries/should_determine_cannot_safely_hold_out_of_position_top_left_cities_when_middle_wall_break_available_and_hold_wall___089dxyou6---0--402.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 402, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 19, 17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=402)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=50)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_determine_cannot_safely_hold_out_of_position_top_left_cities_when_middle_wall_break_available_and_hold_wall")

    def test_should_go_upward_to_keep_capturing_tiles_without_allowing_blue_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_go_upward_to_keep_capturing_tiles_without_allowing_blue_intercept___089dxyou6---0--190.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 190, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=190)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # simHost.reveal_player_general(playerToReveal=general.player, playerToRevealTo=enemyGeneral.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.2, turns=10)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_go_upward_to_keep_capturing_tiles_without_allowing_blue_intercept")

    def test_should_not_run_around_weirdly_as_army_approaches(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_run_around_weirdly_as_army_approaches___ecYjjTXEx---0--178.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 178, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=178)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,11->10,10->11,10->12,10->12,9->13,9->13,8->14,8->15,8->15,7->16,7->16,6->17,6->18,6->18,5->18,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        bot.curPath = Path()
        bot.curPath.add_next(playerMap.GetTile(18, 6))
        bot.curPath.add_next(playerMap.GetTile(17, 6))
        bot.curPath.add_next(playerMap.GetTile(16, 6))
        bot.curPath.add_next(playerMap.GetTile(16, 7))
        bot.curPath.add_next(playerMap.GetTile(16, 8))

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=22)
        self.assertIsNone(winner)

        self.assertPlayerTileCount(simHost.sim, general.player, 81, 'should wait for the incoming army and make leafmoves and stuff.')

    def test_should_gather_at_opp_when_winning(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_at_opp_when_winning___zMGHLu9NU---1--480.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 480, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=480)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=55)
        self.assertIsNone(winner)

    def test_should_not_find_no_moves_scrim_when_ought_to_be_gathering(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_find_no_moves_scrim_when_ought_to_be_gathering___hkmuAe_9b---7--54.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 54, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=54)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_find_no_moves_scrim_when_ought_to_be_gathering")

    def test_should_not_loop_defending_from_recapturable_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_defending_from_recapturable_cities___JhrO21FsX---7--581.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 581, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=581)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost, 2)

    def test_should_leave_kitty_corner_to_en_gen_army_alone_and_not_defend_fake_general_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_leave_kitty_corner_to_en_gen_army_alone_and_not_defend_fake_general_threat___kbTUBKzrZ---3--130.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 130, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=130)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        tile = playerMap.GetTile(16, 13)
        self.assertEqual(16, tile.army)

    def test_should_plan_flank_runby_when_knows_gen_location_and_just_expand_with_half_their_standing_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_plan_flank_runby_when_knows_gen_location_and_just_expand_with_half_their_standing_army___zOMqFxODY---0--68.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 68, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=68)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  None  None  None  17,20->18,20->19,20->20,20->21,20->21,21->21,22->22,22->22,23->23,23->23,24')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

        self.assertEqual(general.player, enemyGeneral.player)

    def test_should_not_miscount_en_cities_when_en_caps_ours(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_miscount_en_cities_when_en_caps_ours___P1eLiNeYh---1--301.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  8,14->8,13')
        simHost.queue_player_moves_str(general.player, 'None  3,4->4,4')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        enPlayer = playerMap.players[enemyGeneral.player]
        self.assertEqual(3, enPlayer.cityCount)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        self.assertFalse(bot.is_all_in_losing)
        self.assertFalse(BotStateQueries.is_all_in(bot))
        self.assertEqual(4, enPlayer.cityCount)

    def test_should_not_let_en_army_run_around_friendly_territory_due_to_threat_killer_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for itr in range(10):
            for path in [
                '10,16->10,15->9,15->8,15->8,14->7,14->6,14->6,15->5,15->5,14->4,14->3,14->2,14->1,14->1,13',
                '10,16->10,15->9,15->8,15->7,15->6,15->5,15->5,14->4,14->3,14->2,14->1,14->1,13',
                '10,16->10,17->10,18->9,18->8,18->7,18->6,18->5,18->4,18->3,18->2,18->1,18->0,18->0,17',
            ]:
                with self.subTest(itr=itr,path=path):
                    mapFile = 'GameContinuationEntries/should_not_let_en_army_run_around_friendly_territory_due_to_threat_killer_move___Kj2jWIDxL---1--436.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 436, fill_out_tiles=True)

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=436)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    simHost.queue_player_moves_str(enemyGeneral.player, path)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
                    self.assertIsNone(winner)

                    self.assertPlayerTileCountLess(simHost, enemyGeneral.player, 124)

    def test_should_not_kill_threat_path_backwards_lmao(self):
        for armyAmt, expectedCaps in [(57, 48), (50, 44), (67, 52)]:
            with self.subTest(armyAmt=armyAmt):
                debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
                mapFile = 'GameContinuationEntries/should_not_kill_threat_path_backwards_lmao___W-GNJ-jH4---0--186.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 186, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=186)
                rawMap.GetTile(3, 9).army = armyAmt
                map.GetTile(3, 9).army = armyAmt

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '3,9->3,8->3,7->3,6->4,6->4,7->4,8->5,8->6,8->7,8->7,9')
                bot = self.get_debug_render_bot(simHost, general.player)
                simHost.sim.ignore_illegal_moves = True
                bot.targetingArmy = bot.get_army_at_x_y(3, 9)

                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
                self.assertIsNone(winner)

                self.assertPlayerTileCountLess(simHost, enemyGeneral.player, expectedCaps)

    def test_should_not_infinite_gather_at_continue_army_kill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_infinite_gather_at_continue_army_kill___tg5Cb-aZW---1--144.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 144, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=144)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        enArmy = playerMap.GetTile(12, 13)
        self.assertEqual(general.player, enArmy.player)

        self.assertNoRepetition(simHost)

    def test_should_not_take_forever_on_danger_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_take_forever_on_danger_tiles___l4G1hfMnK---0--91.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 91, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=91)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_take_forever_on_danger_tiles")

    def test_should_be_able_to_expand_through_en_tiles_near_gen(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_expand_through_en_tiles_near_gen___FZns0waRm---0--83.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 83, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=83)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ogTileDiff = self.get_tile_differential(simHost)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost), ogTileDiff + 11*2 + 6 - 1)

    def test_should_not_launch_attack_without_intercepting_incoming(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_attack_without_intercepting_incoming___FZns0waRm---0--71.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 71, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=71)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,15->20,15->20,11->21,11->21,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ogTileDiff = self.get_tile_differential(simHost)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=29)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost), ogTileDiff - 2 + 11*2 + 6 - 1)

    def test_should_not_dodge_off_general_and_die(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for i in range(3):
            for path in ['16,7->16,6->15,6', '16,7->15,7->15,6']:
                with self.subTest(path=path, i=i):
                    mapFile = 'GameContinuationEntries/should_not_dodge_off_general_and_die___BhG2-SmSG---4--618.txtmap'
                    map, general, enemyGeneral = self.load_map_and_generals(mapFile, 618, fill_out_tiles=True)
                    enemyGeneral.army = 500

                    rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=618)

                    self.enable_search_time_limits_and_disable_debug_asserts()
                    simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                    simHost.queue_player_moves_str(enemyGeneral.player, path)
                    bot = self.get_debug_render_bot(simHost, general.player)
                    playerMap = simHost.get_player_map(general.player)

                    self.begin_capturing_logging()
                    winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
                    self.assertIsNone(winner)

    def test_should_complete_kill_of_en_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_track_moved_army_when_chase_on_priority_loss___POUT9AJJb---1--190.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 190, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=190)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '9,16->10,16->11,16->12,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        army = bot.get_army_at_x_y(9, 16)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        shouldBe1 = playerMap.GetTile(11, 16)
        self.assertEqual(1, shouldBe1.army)

        shouldBeBots = playerMap.GetTile(12, 16)
        self.assertEqual(general.player, shouldBeBots.player)

    def test_should_kill_enemy_danger_tiles_before_city_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_kill_enemy_danger_tiles_before_city_cap___hLMTJomIL---1--344.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 344, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=344)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_kill_enemy_danger_tiles_before_city_cap")

    def test_should_not_dodge_off_general_and_die__2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for i in range(5):
            with self.subTest(i=i):
                mapFile = 'GameContinuationEntries/should_not_dodge_off_general_and_die___oJrpCSQrt---1--466.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 466, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=466)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '2,13->1,13->0,13->0,12')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
                self.assertIsNone(winner)

    def test_should_find_one_move_kill_on_enemy_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_find_one_move_kill_on_enemy_general___X1KecH2XL---1--91.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 91, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=91)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertEqual(general.player, winner)

    def test_should_intercept_incoming_army_and_handle_weird_path_splits(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_incoming_army_and_handle_weird_path_splits___gSL0OCHeW---0--138.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 138, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=138)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '11,8->11,7->10,7->10,6->9,6z->9,7->8,7->8,8->7,8  10,6->9,6->8,6->7,6->7,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        simHost.sim.ignore_illegal_moves = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertIsNone(winner)

        self.assertGreater(self.get_tile_differential(simHost), 0, "should be winning this encounter")

    def test_should_clear_enemy_vision_around_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_clear_enemy_vision_around_city___4naQiW6K7---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.opponent_tracker.get_current_cycle_stats_by_player(enemyGeneral.player).approximate_fog_army_available_total = -20
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=30)
        self.assertIsNone(winner)

        for tile in [
            playerMap.GetTile(12,3),
            playerMap.GetTile(13,3),
            playerMap.GetTile(14,3),
            playerMap.GetTile(12,4),
        ]:
            self.assertEqual(general.player, tile.player)

    def test_should_continue_army_intercept(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_continue_army_intercept___gp2JRs-34---0--607.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 607, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=607)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,1->6,0')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertEqual(general.player, playerMap.GetTile(6, 0).player)
        self.assertNoRepetition(simHost)

    def test_should_not_spend_whole_cycle_gathering_for_out_of_play(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_spend_whole_cycle_gathering_for_out_of_play___Sl1-YUT46---1--103.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 103, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=103)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.defend_economy = True
        bot.is_winning_gather_cyclic = False
        bot.armyTracker.emergenceLocationMap[enemyGeneral.player][enemyGeneral] = 0
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertLess(bot.timings.splitTurns, 39)

    def test_should_not_error_on_weird_0_length_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_error_on_weird_0_length_threat___rlYFKD6V6---1--263.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 263, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=263)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest("TODO add asserts for should_not_error_on_weird_0_length_threat")

    def test_should_not_expose_city_capture_instantly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expose_city_capture_instantly___PaqeSXMnr---0--192.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 192, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=192)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertIsNone(winner)

        city = playerMap.GetTile(12, 3)
        otherSide = playerMap.GetTile(11, 3)
        self.assertEqual(general.player, city.player)
        self.assertEqual(-1, otherSide.player, "should not reveal it has a city when ahead on econ and knows enemy tiles nearby the city and enemy has more army")

    def test_should_not_blow_up_on_interception_expansion_path(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_blow_up_on_interception_expansion_path___Human.exe-ucs4g_wiy---1--361.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 361, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=361)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

    def test_should_not_blow_up_on_other_intercept_plan_stuff(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_blow_up_on_other_intercept_plan_stuff___Human.exe-DCAwIU70t---1--541.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 541, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=541)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

    def test_should_defend_inevitably_incoming_kill_threat_with_3s_from_right(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_inevitably_incoming_kill_threat_with_3s_from_right___Ajj9uEj1c---0--325.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 325, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=325)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
        self.assertIsNone(winner)

        numGathed = 0
        for x in range(17, 19):
            for y in range(10, 14):
                tile = playerMap.GetTile(x, y)
                if tile.army == 1:
                    numGathed += 1

        self.assertGreater(numGathed, 3)

        self.assertEqual(1, playerMap.GetTile(13, 12).army)
        self.assertEqual(1, playerMap.GetTile(14, 12).army)
        self.assertEqual(1, playerMap.GetTile(15, 12).army)

    def test_should_not_loop_on_threat_killer_move_and_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_not_loop_on_threat_killer_move_and_expansion___zkv9Q0x9h---1--252.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 252, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 17, 17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=252)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '15,16->14,16->15,16->15,15->15,16')
        simHost.queue_player_moves_str(general.player, '14,15->14,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=7)
        self.assertIsNone(winner)

        self.assertNoRepetition(simHost, repetitionPlayer=general.player)

    def test_should_only_dive_when_knows_can_kill_in_time(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for inTime in [True, False]:
            with self.subTest(inTime=inTime):
                mapFile = 'GameContinuationEntries/should_only_dive_when_knows_can_kill_in_time____LU9dFErm---0--143.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 143, fill_out_tiles=True)
                enemyGeneral = self.move_enemy_general(map, enemyGeneral, 15, 14)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=143)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, '11,10->10,10->10,6->8,6->8,2->7,2')
                if not inTime:
                    simHost.queue_player_moves_str(general.player, 'None  None')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
                if not inTime:
                    self.assertIsNone(winner)
                else:
                    self.assertEqual(map.player_index, winner)

    def test_should_always_take_multi_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_always_take_multi_city___gGf9os0D9---1--402.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 402, fill_out_tiles=True)
        self.update_tile_army_in_place(map, map.GetTile(13, 14), 1)
        self.update_tile_army_in_place(map, map.GetTile(14, 13), 1)
        self.update_tile_army_in_place(map, map.GetTile(14, 14), 1)
        t = map.GetTile(12, 14)
        t.player = enemyGeneral.player
        self.update_tile_army_in_place(map, t, 3)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=402)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,13->12,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)

        c1 = playerMap.GetTile(12, 13)
        c2 = playerMap.GetTile(13, 13)

        self.assertOwned(general.player, c1)
        self.assertOwned(general.player, c2)

    def test_should_not_greedy_when_need_to_out_of_play_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_greedy_when_need_to_out_of_play_gather___Q_W0EM1f5---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertIsNone(winner)

        self.assertMinArmyNear(playerMap, playerMap.GetTile(6, 14), general.player, 30)
        self.assertGatheredNear(simHost, general.player, 10, 18, 6, requiredAvgTileValue=1.15)
        self.assertOwned(general.player, playerMap.GetTile(9, 10), 'should have taken this tile for flank defense by now.')

    def test_should_not_misplace_army_and_end_up_looping(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for path in [
            '8,9->9,9->9,5->10,5->10,4z->10,2->12,2->12,1->16,1',
            '8,9->9,9->9,5->10,5',
            '8,9->9,9->9,5->10,5->10,4->10,2->12,2->12,1->16,1',
        ]:
            with self.subTest(path=path):
                mapFile = 'GameContinuationEntries/should_not_misplace_army_and_end_up_looping___Na1UAThJE---0--274.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 274, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=274)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
                self.assertIsNone(winner)

    def test_should_not_attack_wastefully_early_on_long_spawns(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attack_wastefully_early_on_long_spawns___sTDj-LVHp---1--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        bot.timings = BotTimings.get_timings(bot)
        self.assertGreater(bot.timings.launchTiming, 24)
        self.assertGreater(bot.timings.splitTurns, 22)

    def test_should_not_gather_out_of_play_when_totally_safe_and_needs_to_end_round_with_econ(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_out_of_play_when_totally_safe_and_needs_to_end_round_with_econ___3HU1qrXVL---0--388.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 388, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=388)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertFalse(bot.army_out_of_play)

    def test_should_not_defend_inbound_kill_push_that_cant_come(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_defend_inbound_kill_push_that_cant_come___wVjVyLUkl---0--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(-2, simHost, 'shouldnt sit there while losing and do nothing lmao')

    def test_should_defend_obvious_kill_threat_from_fog_in_early_game(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_obvious_kill_threat_from_fog_in_early_game___B-OhXQP69---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        self.set_general_emergence_around(7, 16, simHost, general.player, enemyGeneral.player, emergenceAmt=0, distance=10)
        self.set_general_emergence_around(1, 0, simHost, general.player, enemyGeneral.player, emergenceAmt=0, distance=4)

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNear(playerMap, general, general.player, 30, distance=3)

    def test_should_not_choose_late_launch_timings_on_long_spawns_and_take_cities_instead(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_choose_late_launch_timings_on_long_spawns_and_take_cities_instead___QfQnaAtQA---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        timings: Timings | None = bot.timings
        self.assertIsNotNone(timings)

        self.assertLess(timings.launchTiming, 32)

    def test_should_no_moves_gather_sensibly_not_waste_a_bunch_of_turns_doing_nothing(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_no_moves_gather_sensibly_not_waste_a_bunch_of_turns_doing_nothing___oLu38ULY3---1--125.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 125, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=125)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_have_a_normal_ish_launch_and_gather_split_timing(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_have_a_normal_ish_launch_and_gather_split_timing...___b8UEs3SHe---1--400.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 400, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=400)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,14->19,14')
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.timings = BotTimings.get_timings(bot)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(bot.timings.launchTiming, 33)
        self.assertLess(bot.timings.splitTurns, 33)

    def test_should_not_OVERgather_defensively_near_end_of_round__must_weight_tile_differential_appropriately(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_OVERgather_defensively_near_end_of_round__must_weight_tile_differential_appropriately___xBu7OEmps---1--181.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 181, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=181)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_OVERgather_defensively_near_end_of_round__must_weight_tile_differential_appropriately")

    def test_should_not_do_weird_gather_shit_when_pre_defending_a_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_do_weird_gather_shit_when_pre_defending_a_city___am36fHtj9---0--121.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)
        self.update_tile_army_in_place(map, map.GetTile(12, 8), 37)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  12,8->12,9->14,9->14,16->18,16')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(3, playerMap.GetTile(9, 9).army)
        self.assertEqual(2, playerMap.GetTile(10, 9).army)
        self.assertEqual(2, playerMap.GetTile(10, 10).army)
        self.assertEqual(2, playerMap.GetTile(11, 10).army)
        self.assertEqual(2, playerMap.GetTile(12, 11).army)

    def test_should_not_defensive_gather_into_oblivion_when_just_need_to_keep_up_on_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_defensive_gather_into_oblivion_when_just_need_to_keep_up_on_tiles___uUkVbuD0T---0--473.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 473, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=473)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '13,9->13,8->15,8->15,7')
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(9, simHost)

    def test_shouldnt_do_janky_riskpath_gather_backwards_to_general(self):
        # TODO real problem here is that we have no target general location because we mis-eliminated their real gen location 17,5...
        #  Need to fix that. In theory we should have elimed the bottom left corner on city/neut discovery elims, so we should un-elim the whole map.
        # TODO also need to fix where they launch in a straight line only from like, 17, and then launch in a straight line again for round 2 and wrap the whole map emerging somewhere totally unexpected.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_do_janky_riskpath_gather_backwards_to_general___Uay7ww5nZ---0--331.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 331, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 17, 5)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=331)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for shouldnt_do_janky_riskpath_gather_backwards_to_general")

    def test_should_play_defensive_once_ahead_on_tiles_and_opponent_has_terrifying_army_threat(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_play_defensive_once_ahead_on_tiles_and_opponent_has_terrifying_army_threat___Xe2_d-aZ6---1--575.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 575, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=575)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_play_defensive_once_ahead_on_tiles_and_opponent_has_terrifying_army_threat")

    def test_should_not_overDefend_when_already_safe_from_inbound_threats(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_overDefend_when_already_safe_from_inbound_threats___b0XBB7_4S---0--575.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 575, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=575)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_be_able_to_go_kill_army_behind_in_corner(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_go_kill_army_behind_in_corner___4YAVyHxU8---0--202.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 202, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=202)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '17,0->18,0')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.GetTile(18, 0))

    def test_should_not_make_unsafe_expansion_plans_that_lead_to_death(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_make_unsafe_expansion_plans_that_lead_to_death___f1tVhCbAr---1--477.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 477, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=477)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '2,12->2,9->6,9->6,2->7,2')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_pull_backwards_3s_after_taking_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_pull_backwards_3s_after_taking_city____vJ88k0wu---0--268__real.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 268, fill_out_tiles=False)

        mapFile = 'GameContinuationEntries/should_pull_backwards_3s_after_taking_city____vJ88k0wu---0--268.txtmap'
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=268)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  3,22->3,9->2,9->2,2->0,2->0,3')
        simHost.queue_player_moves_str(general.player, '2,5->2,6')
        # proof
        # simHost.queue_player_moves_str(general.player, '0,15->1,15->1,16->3,16  1,10->1,11->2,11  1,13->1,12->2,12  2,11->2,12->3,12  4,13->3,13  8,5->7,5->7,6  7,7->7,6->5,6->5,5->2,5->2,6  1,6->2,6')

        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_gather_matrix_values = True
        bot.info_render_gather_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=31)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(2, 6)

    def test_force_far_gathers_shouldnt_trigger_a_massive_gather_resulting_in_loss(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/force_far_gathers_shouldnt_trigger_a_massive_gather_resulting_in_loss___wVkZWg5RH---1--662.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 662, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=662)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_pathway_distances = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(bot.curPath.length, 20)

    def test_should_not_block_interception_via_launch_for_silly_reasons(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_block_interception_via_launch_for_silly_reasons___8F0l9Ns10---0--776.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 776, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=776)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,3->8,8->3,8->3,10->1,10->1,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)
        self.assertLess(general.army, 3)

    def test_should_launch_attack_not_repeat_send_general_then_leave_army_behind(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_launch_attack_not_repeat_send_general_then_leave_army_behind___f75jrrOSq---1--170.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 170, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=170)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(playerMap.GetTile(16, 12).army, 45)

    def test_should_recognize_170_fog_risk_and_prep_defense_in_winning_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_170_fog_risk_and_prep_defense_in_winning_position___riwBGNTXu---0--365.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 365, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=365)
        rawMap.GetTile(16,13).army = 2

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  None  None  None  16,13->14,13  14,12->14,13->11,13->11,12->6,12->6,10->4,10->4,9')
        #proof
        # simHost.queue_player_moves_str(general.player, '11,12->11,13  17,5->13,5->13,6->11,6->11,12  6,6->4,6->4,7->3,7->3,9->4,9')
        # simHost.queue_player_moves_str(general.player, '11,12->11,13  0,14->0,13->3,13  4,13->3,13->3,11  2,10->2,11->6,11  6,6->4,6->4,7->3,7->3,9->4,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)

        # we end up with 132 inbound enemy army on the city in 11 turns.
        self.assertOwned(general.player, playerMap.GetTile(6, 10))
        self.assertOwned(general.player, playerMap.GetTile(7, 12))

    def test_should_not_swap_to_king_kill_path_when_need_to_recapture_city_wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_swap_to_king_kill_path_when_need_to_recapture_city_wtf___FmaSzcEXX---1--502.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 502, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=502)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(general.player, playerMap.At(13, 17))

    def test_should_block_incoming_armies_path_as_blocked_tile_lmao(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_block_incoming_armies_path_as_blocked_tile_lmao___ctsoU1gJI---0--237.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 237, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=237)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '8,10->8,11->4,11->4,13->3,13')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)

    def test_shouldnt_gather_randomly_at_end_of_round_and_do_dumb_danger_tile_kill_move_when_should_obviously_recapture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFileTrue = 'GameContinuationEntries/shouldnt_gather_randomly_at_end_of_round_and_do_dumb_danger_tile_kill_move_when_should_obviously_recapture___UohocnexH---0--242_true.txtmap'
        mapFile = 'GameContinuationEntries/shouldnt_gather_randomly_at_end_of_round_and_do_dumb_danger_tile_kill_move_when_should_obviously_recapture___UohocnexH---0--242.txtmap'

        for path, expectedBetter in [
            ('4,10->4,9->3,9->3,8', 12),  # '14,7->14,8  0,12->1,12  3,7->3,9->4,9->4,10->5,10' achieves 14 tho
            ('4,10->4,14->5,14', 9),
        ]:
            with self.subTest(en_path=path):
                map, general, enemyGeneral = self.load_map_and_generals(mapFileTrue, 242, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=242)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                simHost.queue_player_leafmoves(enemyGeneral.player)
                simHost.queue_player_moves_str(general.player, '14,7->14,8')
                # proof
                # simHost.queue_player_moves_str(general.player, '3,7->3,9  4,8->4,9  3,9->4,9->4,10->5,10')
                # better proof but hard to calc
                # simHost.queue_player_moves_str(general.player, '0,12->1,12  3,7->3,9->4,9->4,10->5,10')
                # best for the runaway case
                # simHost.queue_player_moves_str(general.player, '3,7->4,7->4,10->5,10')
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(expectedBetter, simHost)

    def test_should_actually_fucking_defend_when_recognize_inbound_kill_threat_LOL(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_actually_fucking_defend_when_recognize_inbound_kill_threat_LOL___UohocnexH---0--300.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 300, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=300)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '7,9->6,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        tiles = [
            playerMap.At(3,7),
            playerMap.At(3,8),
            playerMap.At(3,9),
            playerMap.At(4,9),
            playerMap.At(4,10),
        ]

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNearTiles(playerMap, tiles, general.player, 60, 2, 'Fucking, we know hes gonna try to all in down this path')

    def test_should_gather_to_hold_central_point_of_defense_nearest_to_contestable_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_hold_central_point_of_defense_nearest_to_contestable_cities___wSBATsHT8---0--579.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 575, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=575)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        tiles = [
            playerMap.At(9,6),
        ]
        self.assertMinArmyNearTiles(playerMap, tiles, general.player, 140, 2, 'We need to defend the choke AND contest the cities.')
    def test_should_gather_100_army_from_corner_fucking_obviously_when_threat_known(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_100_army_from_corner_fucking_obviously_when_threat_known___b64vQgK19---1--922.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 922, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=922)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_gather_values = True
        bot.info_render_gather_locality_values = True
        bot.info_render_gather_matrix_values = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(2, playerMap.At(15, 0).army, 'should have gathered all this army asap')
        self.assertGreater(2, playerMap.At(14, 0).army, 'should have gathered all this army asap')
        self.assertGreater(2, playerMap.At(14, 1).army, 'should have gathered all this army asap')
        self.assertGreater(2, playerMap.At(13, 1).army, 'should have gathered all this army asap')
        self.assertGreater(2, playerMap.At(12, 1).army, 'should have gathered all this army asap')

    def test_should_not_gather_backwards_into_a_cave_after_taking_a_city_LOL(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_backwards_into_a_cave_after_taking_a_city_LOL___GZzT5rnso---0--169.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 169, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=169)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '19,20->20,20')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.last_central_defense_signature = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_launch_skipping_use_of_core_city_army_in_the_cave(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_launch_skipping_use_of_core_city_army_in_the_cave___GZzT5rnso---0--217.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 217, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=217)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(10, playerMap.At(17, 20).army)
        self.assertGreater(10, playerMap.At(20,20).army)

    def test_should_play_defensively_when_equalizing_on_cities_and_up_massively_on_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        self.begin_capturing_logging()
        mapFile = 'GameContinuationEntries/should_play_defensively_when_equalizing_on_cities_and_up_massively_on_tiles___aRLuObTKX---1--214.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 214, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=214)
        rawMap.resume_data[f'ot_{map.team_ids_by_player_index[general.player]}_stats_moves_spent_gathering_neutral_city_capture'] = '14'

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(general.player, '4,8->5,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNear(playerMap, playerMap.At(4, 6), general.player, 80, 5, 'should gather a bunch to protect the new city and choke')

    def test_should_value_city_catch_up_more_than_meeting_opponent_at_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_value_city_catch_up_more_than_meeting_opponent_at_choke___0wUUFHabft---1--200.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 200, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=200)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.info_render_city_priority_debug_info = True
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        c1 = playerMap.At(10, 2)
        c2 = playerMap.At(16, 1)

        self.assertTrue(c1.player == general.player or c2.player == general.player, 'should immediately equalize on cities')

    def test_should_defend_in_advance_against_obvious_attack_incoming(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_in_advance_against_obvious_attack_incoming___6uLJ74GkC---1--372.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 372, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=372)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.defensive_spanning_tree = None
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNear(playerMap, bot.board_analysis.central_defense_point, general.player, 200, 4, 'Fucking, he\'s obviously about to slam through with a 200+ attack')

    def test_should_gather_furthest_large_tiles_first_when_recognize_sketchy_kill_push_shit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_furthest_large_tiles_first_when_recognize_sketchy_kill_push_shit___druHLt6SY---1--265.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 265, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=265)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # 65 (100) army appeared on 11,7 on turn 274 then killed us lol
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        # simHost.queue_player_moves_str(general.player, '6,19->7,19->7,18->8,18->8,17->9,17->9,15->13,15->13,14->14,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        self.assertMinArmyNearXY(16, 14, 50, distance=4, reason='should recognize threat and then prioritize far, high value out of play tiles.')
        self.assertMinArmyNearXY(19, 18, 40, distance=2, reason='should not have gathered general yet')

    def test_should_fucking_defend_when_just_took_a_city_and_knew_it_was_barely_safe(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_fucking_defend_when_just_took_a_city_and_knew_it_was_barely_safe___GaDNDXVxx---1--176.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 176, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=176)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        # proof
        # simHost.queue_player_moves_str(general.player, '4,8->4,5  3,5->5,5  3,1->7,1  8,0->8,1  9,1->7,1->7,3->8,3->8,4')

        bot = self.get_debug_render_bot(simHost, general.player)
        bot.opponent_tracker.current_team_cycle_stats[bot._map.friendly_team].moves_spent_gathering_neutral_city_capture = 25
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        # 11,6 sees 49 army on turn 191
        self.assertMinArmyNearXY(7, 4, minArmyAmount=32, distance=3)

    def test_should_gather_to_hold_enemy_contested_city__primarily_the_5_cluster_and_cornered_cities(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_hold_enemy_contested_city__primarily_the_5_cluster_and_cornered_cities___fHjzkD6XM---0--390.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 390, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=390)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_gather_to_hold_enemy_contested_city__primarily_the_5_cluster_and_cornered_cities")

    def test_should_do_something_with_400_army_this_round_holy_shit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_do_something_with_400_army_this_round_holy_shit___fHjzkD6XM---0--521.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 521, fill_out_tiles=True)
        enemyGeneral.army, map.At(19, 8).army = map.At(19, 8).army, enemyGeneral.army

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=521)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,6->12,7->10,7->10,5->4,5->4,4->2,4  14,10->12,10->12,9->10,9->10,8->3,8  8,12->9,12->10,12z  9,12->9,13  9,0->9,1')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.flow_expander.log_debug = True
        playerMap = simHost.get_player_map(general.player)

        #proof
        # simHost.queue_player_moves_str(general.player, '0,7->2,7->2,6->3,6->3,5->5,5->10,5->10,8->13,8->13,10->14,10')
        # simHost.queue_player_moves_str(general.player, '0,7->2,7->2,6->3,6->3,5->5,5->10,5->10,8->17,8->17,10->16,10')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=29)
        self.assertNoFriendliesKilled(map, general)

        if playerMap.At(16, 10).player == general.player:
            self.assertMinArmyNearXY(16, 10, 310, 3, 'should have pulled the extra 50 with, if capping enemy general')
        else:
            # if we didn't kill opp then we should be contesting his city instead.
            self.assertOwnedXY(14, 10)
            self.assertTileDifferentialGreaterThan(-22, simHost, 'shouldnt face tank too much damage')
            self.assertGreater(playerMap.At(14, 10).army, 310, 'should have pulled the extra 50 with, wasteful not to when contesting city')

    def test_should_just_cap_city_and_hold_it_instead_of_weird_shit(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_shuffle__lose__or_duplicate_fog_armies_when_pushing_them_back_into_the_fog___fHjzkD6XM---0--371.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 371, fill_out_tiles=True)
        self.swap_tile_army_x_y(map, 11,8, 19,10)
        self.swap_tile_army_x_y(map, 12,8, 15,9)
        self.swap_tile_army_x_y(map, 11,9, 15,11)
        self.swap_tile_army_x_y(map, 13,9, 19,6)

        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 16, 10)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=371)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.respect_turn_time_limit = False
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(14, 10, 'should not lose its mind around fog armies and should just cap the fucking city lol')

    def test_shouldnt_defend_economy_when_only_10_land_ahead_and_safe_lol(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_defend_economy_when_only_10_land_ahead_and_safe_lol____ihkAHUri---0--238.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 238, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=238)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_gather_general_ahead_of_when_about_to_actually_fucking_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_general_ahead_of_when_about_to_actually_fucking_attack___VDASrHraD---1--161.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 161, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=161)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(general.army, 34, 'should not have fucking sent general army yet jesus christ')

    def test_should_finish_recapturing_city_that_was_already_being_defense_gathered(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_finish_recapturing_city_that_was_already_being_defense_gathered___SqBnYf43x---1--398.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 398, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=398)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '12,8->12,9->13,9->13,7->14,7->14,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(12,9)

    def test_should_contest_both_enemy_city_and_retake_contested_friendly_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_contest_both_enemy_city_and_retake_contested_friendly_city___RHP4FgKyM---1--502.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 502, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 2, 16)
        self.move_enemy_city(map, 0,10, 7,17)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=502)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(1, 10)
        self.assertOwnedXY(14, 12)

    def test_should_not_gather_AWAY_from_enemy_land_when_needToKill(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_AWAY_from_enemy_land_when_needToKill___5vkV_-LbW---1--80.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 80, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=80)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_gather_AWAY_from_enemy_land_when_needToKill")

    def test_should_detect_runaround_threat_and_split_attack_up_towards_1s_to_avoid_being_stunlocked_the_rest_of_the_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_detect_runaround_threat_and_split_attack_up_towards_1s_to_avoid_being_stunlocked_the_rest_of_the_round___5vkV_-LbW---1--130.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 130, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=130)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_detect_runaround_threat_and_split_attack_up_towards_1s_to_avoid_being_stunlocked_the_rest_of_the_round")

    def test_should_recognize_likely_inbound_kill_threat_and_defend_against_path_through_13_9_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_likely_inbound_kill_threat_and_defend_against_path_through_13_9_tile___w1c3_ivrK---0--276.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 276, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=276)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(bot.likely_kill_push)

    def test_should_recognize_likely_inbound_kill_threat_and_defend_against_path_through_13_9_tile__long(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_likely_inbound_kill_threat_and_defend_against_path_through_13_9_tile__long___w1c3_ivrK---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)
        self.assertMinArmyNearTiles(playerMap, bot.enemy_attack_path.tileList, general.player, 70, 2, 'should have recognized the threat and be prepared for inbound death')

    def test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army(self):
        self.begin_capturing_logging()
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army___DbXfAlcFV---0--271.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 271, fill_out_tiles=True)
        self.assertEqual(80, len(map.players[enemyGeneral.player].tiles))

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=271)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=29)
        self.assertNoFriendliesKilled(map, general)

        self.assertEconDifferentialGreaterThan(20, simHost, 'should just fucking attack and cap bro')

    def test_should_never_wastefully_gather_inbound_enemy_lines_that_could_expand_or_tank_inbound_attacks__should_not_gather_wastefully_when_should_expand_safely(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_never_wastefully_gather_inbound_enemy_lines_that_could_expand_or_tank_inbound_attacks___tFqrbzJf9---1--115.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 115, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=115)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_play_requiredDelay_interception_move_without_the_delay_part(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_play_requiredDelay_interception_move_without_the_delay_part___ZrVy6PZ1e---1--237.txtmap'

        for path in [
            '3,5->3,3->5,3->5,2',
            '3,5->3,0',
            '3,5->3,4->2,4->2,3->0,3',
            '3,5->3,2->6,2',
        ]:
            with self.subTest(path=path):
                # 245 forces us not to grab army from general at end etc
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 245, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=245)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, path)
                # simHost.queue_player_moves_str(general.player, '2,2->2,3')
                bot = self.get_debug_render_bot(simHost, general.player)
                bot.army_interceptor.log_eval_debug = True
                bot.army_interceptor.log_debug = True
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(6, simHost, 'fuckin, no reason to lose anything here')

    def test_should_not_gather_2_across_sea_of_1s_just_because_likely_kill_push(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_gather_2_across_sea_of_1s_just_because_likely_kill_push___YgHeqJR46---1--216.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 216, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=216)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        def all1sRemain1s():
            self.assertEqual(1, playerMap.At(17, 10).army)
        simHost.run_between_turns(lambda: all1sRemain1s())
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_should_gather_highest_vt_branches_first_in_general_instead_of_shuffling_around_leaves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_highest_vt_branches_first_in_general_instead_of_shuffling_around_leaves___GSS77GswR---0--176.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 176, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=176)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(1, playerMap.At(9, 12).army)
        self.assertEqual(1, playerMap.At(9, 11).army)
        self.assertEqual(1, playerMap.At(10, 11).army)
        self.assertEqual(1, playerMap.At(10, 10).army)

    def test_should_analyze_complex_post_optimization_options_and_use_time_effectively(self):
        # SIGNIFICANT

        """
        This is a significant test case. We have 16 turns left in cycle, and we have an intercept we can do to mitigate incoming damage.
        Our 7 can spend 2 turns capturing 2 2's. or it can spend 7 turns capturing 6 neutrals.
        Our general can intercept immediately, coalescing army along the gather path. Or we can pull an extra 4 (that is otherwise unused) into our gather path, utilizing our army better.
        We also have some unused 2's not on the gather path that can be used to capture 1s or hit the incoming attack in the meantime.
        Our general also has the ability to spend 3 turns retraversing followed by dumping any remaining army into neutrals.

        Mental framework:
        Because we can dump general army after general launch (TODO FLOW EXPAND TO CALCULATE), we should be optimizing for move-effectiveness, not army-econ efficiency.
            (if we were not move constrained, EG early collision in round 2 so we only have like 4 army on general and 16 moves left or something, then we would want to optimize for army efficiency).
            (given we have many cost effective options and cannot use them all this round, we should be optimizing for move efficiency as a heuristic).
        Given we need to optimize for move efficiency and not army efficiency, we should definitely be sinking the 7 into enemy land.
            However that is near the enemy general, and thus should be delayed for later in the round to avoid giving enemy general recapture avenues.
        Given that the opponents threats are all moving towards a choke (we have no land they can access aside from through that choke), we only need to intercept at the choke and can delay the move out / coalesce a little bit.
        Given that we have a substantial amount of our standing army on the gather path, our intercept needs to coalesce that army before intercept so we must move from general along that path at some point.
            Note that the left 4 (which has a lefter 4 next to it) is left of the rightmost intercept choke point,
            so an argument may be made that both 4's should be gathered to the right to ensure the entire coalesce-line is lined up with the intercept box so we dont have to backtrack.
            This is probably not correct since it involves a forced 1-retraversal during intercept however, just noting it here.
        Given that we have 4 turns till enemy is at choke and 3 turns to reach that point (4 turns to the further choke cornering the 4), we have time to consider coalescing to the intercept.
        A super quick coalesce-check gather augmenting the intercepts would yield that

        :return:
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for enPath, minTileDiff, proof in [
            ('10,14->14,14->14,11->16,11->16,5->12,5', 14, '10,10->11,10  6,11->6,12  11,10->13,10  9,13->10,13  12,13->11,13'),  # realistic dodge approach a good human would do, less econ efficient but more likely to avoid interception while maintaining threat and doing damage
            ('10,14->11,14->12,14->12,13->10,13->10,12->11,12->11,9->9,9->9,11', 10, '10,10->11,10  6,11->6,12  11,10->12,10  13,10->12,10  6,12->6,13  9,13->10,13  13,12->12,12  12,10->12,11->11,11  13,10->11,10  12,12->12,13'),  # maximize land captures and general distance (but left)    #  13,10->11,10  12,12->12,13     |     6,13->6,14  13,10->13,12->10,12   (both work as ends to this, both can only achieve 51 vs 37. Its crazy how if zzdbot just dives at the general it loses 2 economy even if human uses every single tile on the board in the other case. Both achieve 11 tile diff, but 10 is more reasonable.
            ('10,14->11,14->12,14->12,13->10,13->10,12->14,12->14,11->16,11->16,9', 10, '10,10->11,10  6,11->6,12  13,10->12,10'), # maximize land captures and general distance (right)
            ('10,14->11,14->11,10->13,10', 14, '10,10->11,10  6,11->6,12  13,10->12,10'),  # straight dive general
            ('10,14->11,14->11,11->13,11->13,10', 11, '10,10->11,10  6,11->6,12  13,10->12,10'),  # straight dive general, diff route
        ]:
            with self.subTest(enPath=enPath):
                mapFile = 'GameContinuationEntries/should_intercept_army_in_the_open_without_splitting_general_LOL___ERyMALJ2o---0--134.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)

                # # proof
                # simHost.queue_player_moves_str(general.player, proof)

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=16)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(minTileDiff, simHost, 'see proof. Coalescing army and prepping caps before the enemy army reaches you is best play.')

    def test_should_take_neutral_city_instead_of_intercepting_distant_threat(self):
        # Live game Human.exe-1v1-2026-11-12_01-26-13---RzXQbv4_U turn 216: bot spent ~8 turns
        # walking a46 to neutral city 8,6 (one move from capture). Enemy b47 emerged at 8,16,
        # a kill threat 14t away on our general, and threatDefense pulled the 46 to intercept
        # (9,6->9,7) instead of finishing the city take. The city safety analyzer said the take
        # was ALLOWED but the option was never even offered for comparison.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_neutral_city_instead_of_intercepting_distant_threat___RzXQbv4_U---0--216.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 216, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=216)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        # Should finish capturing neutral city 8,6 (46 vs 42 def) rather than intercepting the
        # 47 at 8,16 which cannot reach anything important for 10+ turns
        simHost.assert_last_move(general.player, '9,6 -> 8,6')

    def test_should_take_neutral_city_despite_threat_emerging_from_fog(self):
        # Same scenario as test_should_take_neutral_city_instead_of_intercepting_distant_threat
        # but one turn earlier: the enemy 47 stack sits under fog at 7,16 (bot sees b2D). When it
        # emerges at 8,16 mid-sim, the bot should still finish taking neutral city 8,6 rather than
        # pulling the 46 off the capture to intercept a threat that is 10+ turns away.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_take_neutral_city_despite_threat_emerging_from_fog___RzXQbv4_U---0--215.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 215, fill_out_tiles=True)

        # Hide the enemy's real stack under the fog at 7,16 (bot view only shows b2D); it will
        # move out to 8,16 and merge onto the visible b2 to become the ~47 seen in the real game.
        map.GetTile(7, 16).army = 46

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=215)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        simHost.sim.ignore_illegal_moves = True
        # Replay the live trajectory: enemy emerges 7,16 -> 8,16 while our 45 at 10,6 moves to 9,6,
        # so the turn-2 decision sees the exact live t216 state (46 adjacent to the 42-army city,
        # enemy 47 at 8,16).
        simHost.queue_player_moves_str(enemyGeneral.player, '7,16 -> 8,16')
        simHost.queue_player_moves_str(general.player, '10,6 -> 9,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        simHost.assert_last_move(general.player, '9,6 -> 8,6')

    def test_should_attack_early_without_gather_repetition(self) -> None:
        """Imported from QaFHRLrxn turn 213: the bot must take enemy land with a real stack
        (>=10 army on an initially enemy-owned tile) within 12 turns and must not repeat moves."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_attack_early_without_gather_repetition___QaFHRLrxn---1--213.txtmap'
        trueMapFile = 'GameContinuationEntries/should_attack_early_without_gather_repetition___QaFHRLrxn---1--213.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 213, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=213)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Snapshot the tiles the enemy owns at import time so the early-attack
        # check below can tell a real attack (capturing enemy land) apart from
        # neutral expansion or token 1-army grabs.
        enemyTiles: list[Tile] = list(map.players[enemyGeneral.player].tiles)
        earlyAttackTurns: list[int] = []

        def record_early_attack() -> None:
            """Records the first turn we hold an initially enemy-owned tile with at least 10 army."""
            if not earlyAttackTurns and any(tile.player == general.player and tile.army >= 10 for tile in enemyTiles):
                earlyAttackTurns.append(map.turn)

        simHost.run_between_turns(record_early_attack)

        # proof
        # simHost.queue_player_moves_str(general.player, '3,22->3,21->3,20->2,20->2,19->2,18->2,17->2,16->3,16->3,15->3,14  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none')

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)

        with self.subTest('no friendlies killed'):
            self.assertNoFriendliesKilled(map, general)
        with self.subTest('no move repetition'):
            self.assertNoRepetition(simHost, repetitionPlayer=general.player)
        with self.subTest('early attack on enemy land'):
            self.assertTrue(earlyAttackTurns, 'Should attack enemy land with at least 10 army within 12 turns')
            if earlyAttackTurns:
                self.assertLessEqual(earlyAttackTurns[0], 225, 'expected to attack enemy land by turn 225 (12 turns after turn 213 import)')

    def test_should_intercept_large_army_instead_of_abandoning_general(self) -> None:
        """Bot must not abandon its general to a large incoming army (live game Y9S75moK8, turn 694)."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_intercept_large_army_instead_of_abandoning_general___Y9S75moK8---7--694.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_large_army_instead_of_abandoning_general___Y9S75moK8---7--694.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 694, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=694)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 694
        simHost.queue_player_moves_str(1, '7,4->7,5->6,5->6,6->7,6->7,7->6,7->5,7->4,7->3,7->2,7->2,8->2,9->2,10->2,11->2,12->1,12->0,12->0,13')  # replay moves: gotcha:)
        # simHost.queue_player_moves_str(general.player, '11,6->11,5->11,4  9,13->10,13->10,12->11,12->11,11->11,10->11,9->11,8->11,7->10,7->9,7->9,6->8,6->8,5->8,6->7,6->6,6')  # replay line for Human.exe
        # proof: big stack 9,13 -> 0,12 collects city armies, holds vs incoming column
        # simHost.queue_player_moves_str(general.player, '9,13->8,13->7,13->6,13->6,12->5,12->4,12->3,12->2,12->1,12->0,12  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

    def test_should_keep_defending_general_against_large_army_for_fifty_turns(self) -> None:
        """Bot must keep defending its general against a large army for 50 turns (live game Y9S75moK8, turn 678)."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_keep_defending_general_against_large_army_for_fifty_turns___Y9S75moK8---7--678.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_defending_general_against_large_army_for_fifty_turns___Y9S75moK8---7--678.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 678, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=678)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 50 turns after turn 678
        simHost.queue_player_moves_str(1, 'none  none  5,3->5,2->4,2  none  none  none  4,2->4,1->3,1->4,1->4,2->5,2->5,3->6,3->7,3->7,4->7,5->6,5->6,6->7,6->7,7->6,7->5,7->4,7->3,7->2,7->2,8->2,9->2,10->2,11->2,12->1,12->0,12->0,13')  # replay moves: gotcha:)
        # simHost.queue_player_moves_str(general.player, '1,11->2,11->3,11->4,11->4,12->5,12->6,12->6,13->6,14->7,14  7,13->7,14  9,14->9,13  7,14->8,14->8,13->9,13  11,8->11,7->11,6->11,5->11,4  9,13->10,13->10,12->11,12->11,11->11,10->11,9->11,8->11,7->10,7->9,7->9,6->8,6->8,5->8,6->7,6->6,6')  # replay line for Human.exe
        # proof: merge 5,12 and 1,11 stacks into the 3,12 column, push to 0,12, hold
        # simHost.queue_player_moves_str(general.player, '5,12->4,12->3,12  1,11->2,11->2,12->3,12  3,12->4,12->5,12->6,12->6,13->7,13->8,13->8,14->9,14->9,13->8,13->7,13->6,13->6,12->5,12->4,12->3,12->2,12->1,12->0,12  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none  none')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=50)
        self.assertNoFriendliesKilled(map, general)

    def test_should_defend_against_obvious_incoming_all_in(self):
        """Bot must defend its general at 6,11 against the enemy's obvious consolidated all-in
        marching down through 13,5 -> 9,9 -> 6,9 (live game aPkc59Y4X, turns 400-441)."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_defend_against_obvious_incoming_all_in___aPkc59Y4X---0--400.txtmap'
        trueMapFile = 'GameContinuationEntries/should_defend_against_obvious_incoming_all_in___aPkc59Y4X---0--400.truemap.txtmap'
        # pin the RNG so the shuffled tile adjacency order is stable between runs
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = False
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 400, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=400)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 41 turns after turn 400
        # simHost.queue_player_moves_str(general.player, '4,8->4,9->5,9  5,10->5,9->6,9->7,9->7,8  6,7->7,7  7,8->8,8->9,8  9,9->9,8->10,8->10,7->11,7->11,6->12,6  11,17->11,16->11,15  6,16->7,16->7,15->8,15  8,16->8,15  12,6->12,5->12,6  8,15->9,15  11,9->11,8->11,7->11,6  12,6->13,6  11,15->10,15  12,12->12,13->12,14  12,9->12,8  12,14->11,14->10,14  10,15->10,14->9,14  6,11->6,10->6,9  none  9,14->10,14->11,14')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '20,2->20,3->19,3->18,3->18,4  19,5->18,5->18,4->17,4  17,3->17,4->16,4  16,2->16,3->16,4->16,5  12,2->12,3->13,3  13,1->13,2->13,3->13,4  9,1->10,1->11,1->11,2->11,3->12,3->13,3->13,4->13,5  16,5->15,5->14,5->13,5->13,6->13,7->12,7->12,8->12,9->11,9->10,9->9,9->8,9->7,9->6,9->6,10->6,11')  # replay moves: zzd_bot release
        # proof: feed the a6/a4 stacks into the general via the 6,10 north and 6,12 south
        # entries and park blockers on the scripted corridor (7,9 / 9,9). General survives.
        # simHost.queue_player_moves_str(general.player, '4,8->4,9->5,9->6,9->6,10->6,11  5,6->6,6->6,7->6,8->6,9->6,10->6,11  4,11->4,12->5,12->6,12->6,11  3,12->4,12->5,12->6,12->6,11  7,7->7,8->7,9  8,12->8,11->7,11->6,11  5,14->5,13->5,12->6,12->6,11  12,10->12,9->11,9->10,9->9,9  10,7->10,8->10,9->9,9  9,6->10,6  none  none  none  none  none  none  none')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=41)
        self.assertNoFriendliesKilled(map, general)

    def test_should_take_enemy_land_instead_of_end_of_round_city(self):
        """
        At t345 (5 moves left in the round) the live bot committed its 54-stack
        to a gather-capture of the neutral C48 at 9,8 — 11,10->10,10 then parked
        on the gather for the rest of the cycle — while a 5-enemy-tile push
        south (11,10->11,11->...) was available. Enemy land beats an end-of-round
        neutral city: it denies enemy income, keeps the stack advancing into
        contested territory, and the city's production only starts next cycle.

        Fixture note: (12,10) is a mountain in these maps (a1 in the raw live
        dump) so the pruned gather tree is the same ~4-turn a54 march the live
        bot committed to. With the original a1 the sim's gather kept an eastern
        tail the live gather did not (live-only gather state like the previous
        turn's expansion_plan is not serialized), producing a 9-turn city plan
        that never entered the 5-turn knapsack and could not reproduce the bug.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousMapRandomization = MapBase.DO_NOT_RANDOMIZE
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', previousMapRandomization)
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_take_enemy_land_instead_of_end_of_round_city___8rl7QQlMn---0--345.txtmap'
        trueMapFile = 'GameContinuationEntries/should_take_enemy_land_instead_of_end_of_round_city___8rl7QQlMn---0--345.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 345, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=345)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 345
        # simHost.queue_player_moves_str(general.player, '11,10->10,10  none  10,10->10,11  6,8->6,9  3,6->4,6  10,11->10,12->10,13->9,13->9,14->10,14->10,15  3,3->3,4  18,3->17,3  3,4->3,5  17,3->16,3->16,4->15,4->15,5  18,5->17,5->16,5->15,5->14,5->13,5->12,5->11,5')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '5,8->5,9->6,9->7,9  13,20->14,20  5,15->4,15  11,20->11,19->10,19->10,18  4,20->5,20->6,20->7,20  10,18->10,17->10,16->10,15  7,20->7,19->7,18  5,17->6,17->7,17->7,18->8,18  8,17->8,18->9,18  8,20->9,20->9,19->9,18')  # replay moves: zzd_bot release
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)
        checkedTurns: typing.List[int] = []

        def assert_expansion_decision() -> None:
            """Check the selected plan and move together, before the next decision."""
            turn = simHost.sim.turn
            decidedMoves = bot.history.move_history.get(turn, [])
            decidedMove = decidedMoves[-1] if decidedMoves else None
            self.assertIsNotNone(decidedMove, f'bot returned no move on turn {turn}')
            selectedOption = bot.expansion_plan.selected_option
            targetTile: Tile | None = None
            if isinstance(selectedOption, GatherCapturePlan):
                targetTile = selectedOption.gather_target
            elif selectedOption is not None and selectedOption.tail is not None:
                targetTile = selectedOption.tail.tile
            logbook.info(
                f'end-of-round replay t{turn}: option={selectedOption} target={targetTile} move={decidedMove}')
            self.assertFalse(
                targetTile is not None and targetTile.isCity and targetTile.player == -1,
                f't{turn} committed to an end-of-round neutral city: {selectedOption}')
            if turn == 345:
                pushedSouth = any(
                    m.source.x == 11 and m.source.y == 10 and m.dest.x == 11 and m.dest.y == 11
                    for m in decidedMoves)
                self.assertTrue(
                    pushedSouth,
                    f't{turn} main stack did not push into enemy land: {decidedMoves}')
            checkedTurns.append(turn)

        simHost.run_between_turns(assert_expansion_decision)
        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertTrue(set(range(345, 350)).issubset(checkedTurns))
        self.assertNoFriendliesKilled(map, general)

    def test_should_commit_to_recapture_or_forward_rally(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_commit_to_recapture_or_forward_rally___6MUtL8Xax---5--344.txtmap'
        trueMapFile = 'GameContinuationEntries/should_commit_to_recapture_or_forward_rally___6MUtL8Xax---5--344.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 344, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=344)

        self.enable_search_time_limits_and_disable_debug_asserts()
        # On this >1000-tile FFA map the live bot carries intergeneral_analysis across
        # throttled turns, but a resumed game cannot serialize it. Force one initial
        # rebuild, then restore the live throttle for the actual replayed turns.
        originalInitialize = EklipZBot.initialize_from_map_for_first_time

        def initializeWithIntergeneralRebuild(bot: EklipZBot, initMap: MapBase) -> None:
            originalInitialize(bot, initMap)
            bot.is_lag_massive_map = False

        with patch.object(EklipZBot, 'initialize_from_map_for_first_time', initializeWithIntergeneralRebuild):
            simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.get_bot(general.player).is_lag_massive_map = map.rows * map.cols > 1000
        # replay moves for the 30 turns after turn 344
        simHost.queue_player_moves_str(0, '24,21->24,20->23,20  none  none  none  25,7->25,8->25,9->26,9->26,10->26,11  27,10->27,11  28,10->28,11  29,10->29,11->28,11->27,11->26,11->25,11->24,11->24,12->24,13->25,13->25,12  23,13->22,13->22,12->21,12  20,13->20,14->20,15  21,13->21,14->21,15  21,12->21,11')  # replay moves: even ledges
        simHost.queue_player_moves_str(2, '25,23->25,22->24,22->24,21->24,20->23,20->23,21->23,22->24,22->25,22->25,21->26,21  26,25->26,24->26,23->26,22->26,21  26,20->26,21  27,25->27,24->28,24  29,24->28,24->28,23->28,22  29,22->28,22->28,21->27,21->27,20->27,19->27,18  6,15->6,14->6,13->6,12')  # replay moves: Concubinary
        simHost.queue_player_moves_str(3, '14,8->15,8  none  none  none  none  none  none  none  15,8->14,8->13,8->13,7  none  none  none  none  none  none  none  8,14->9,14->10,14->10,13->10,12->10,11->10,10->10,9->11,9->12,9->13,9->14,9')  # replay moves: cmdtu
        simHost.queue_player_moves_str(4, 'none  none  5,31->5,30->4,30->3,30->3,31  none  none  3,31->3,30  5,31->5,30->4,30->3,30->2,30->2,29->2,28->3,28->3,27->3,26  4,27->4,26  9,26->8,26->7,26->6,26->5,26->4,26->3,26->3,25->2,25->2,24->2,23->2,22')  # replay moves: Aleph2033
        # simHost.queue_player_moves_str(general.player, '9,9->10,9  14,9->15,9->15,8  16,6->17,6  21,6->20,6  14,12->13,12  10,9->10,10  17,6->18,6  none  18,6->18,7->18,8->17,8  none  6,5->5,5  17,8->17,9->17,10->17,9->17,8->16,8->15,8  5,5->6,5->6,6  5,8->5,9z  7,6->8,6  15,8->14,8->14,7->13,7  6,6->6,7  none  14,10->14,9')  # replay line for Human.exe
        # proof: once the enemy commits to the city, marching the 16,6 city stack straight down
        # the 18,x corridor recaptures 15,8 shortly after the enemy abandons it.
        # simHost.queue_player_moves_str(general.player, 'none  none  none  16,6->17,6->18,6->18,7->18,8->17,8->16,8->15,8')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

        city158 = map.At(15, 8)
        forwardStacks: typing.List[Tile] = [
            tile for tile in map.get_all_tiles()
            if tile.player == general.player
            and not tile.isGeneral
            and tile.army >= 20
            and abs(tile.x - 11) + abs(tile.y - 11) <= 1
        ]
        recaptureRallyStacks: typing.List[Tile] = [
            tile for tile in map.get_all_tiles()
            if tile.player == general.player
            and not tile.isGeneral
            and not tile.isCity
            and tile.army >= 20
            and abs(tile.x - 13) + abs(tile.y - 9) <= 1
        ]
        moveLines: typing.List[str] = []
        for turn in range(344, 359):
            decidedMoves = bot.history.move_history.get(turn, [])
            decidedMove = decidedMoves[-1] if decidedMoves else None
            moveLines.append(f't{turn}:{decidedMove}')

        self.assertTrue(
            city158.player == general.player or len(forwardStacks) > 0 or len(recaptureRallyStacks) > 0,
            'within 15 moves the bot must either recapture 15,8, commit a large stack to the '
            'enemy-general/city attack near 11,11, or rally a large recapture stack near 13,9. '
            f'city15,8={city158} forwardStacks={[str(t) for t in forwardStacks]} '
            f'recaptureRallyStacks={[str(t) for t in recaptureRallyStacks]} moves={" | ".join(moveLines)}')

    def test_should_not_swap_to_exp_while_leaving_gathered_shit_hanging(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_swap_to_exp_while_leaving_gathered_shit_hanging___kfCTHTr3f---1--160.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_swap_to_exp_while_leaving_gathered_shit_hanging___kfCTHTr3f---1--160.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 160, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=160)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 160
        simHost.queue_player_moves_str(0, '5,14->6,14  8,10->7,10->6,10  6,15->6,14  7,15->7,14  13,9->13,10->12,10->11,10->10,10->9,10->8,10->7,10->6,10  12,11->11,11  6,16->5,16  11,11->10,11->9,11  6,10->5,10->4,10->3,10  8,14->7,14->6,14->5,14  13,12->12,12->11,12')  # replay moves: wsedxbvtioun
        # simHost.queue_player_moves_str(general.player, '4,4->4,5  5,3->6,3  3,1->3,2  2,0->3,0  0,10->0,9  2,10->2,11->3,11->3,12  0,9->1,9  1,8->1,9->2,9  0,6->0,5->1,5  1,2->1,3->1,4  1,5->2,5->2,6->2,7->3,7  4,11->4,10  3,7->3,8->4,8->5,8->6,8->6,9')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_keep_targeting_bigger_player_when_smaller_player_aggressive(self):
        """Prefer the smaller aggressive FFA opponent to the larger bystander."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_survive_punpun_while_all_in_against_teal___5zTeOtJaA---2--278.txtmap'
        trueMapFile = 'GameContinuationEntries/should_survive_punpun_while_all_in_against_teal___5zTeOtJaA---2--278.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 278, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=278)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 10 turns after turn 278
        simHost.queue_player_moves_str(1, '22,15->23,15->24,15->24,14->24,13->24,12->24,11->24,10->24,9')  # replay moves: punpun enthusiast
        # simHost.queue_player_moves_str(general.player, '18,11->19,11->19,10->19,9  22,5->22,6  20,7->20,8  19,9->19,10->19,11->19,12')  # replay line for Human.exe
        simHost.queue_player_moves_str(3, 'none  none  13,9->13,10->13,11->13,12->13,13->13,14->13,15->13,16->13,17')  # replay moves: 23456789
        simHost.queue_player_moves_str(5, '19,24->19,23  none  19,23->19,22  none  19,22->19,21  none  19,21->19,20  none  19,20->19,19')  # replay moves: HX_1204
        # survival proof: bring the stack across row 11 to cut off punpun before he hits the general.
        # simHost.queue_player_moves_str(general.player, '18,11->24,11  none  none  none  none')
        bot = self.get_debug_render_bot(simHost, general.player)
        openingTargets: list[int] = []

        def record_opening_target() -> None:
            """Capture the first live targeting decision before later moves change the board."""
            if not openingTargets:
                openingTargets.append(bot.targetPlayer)

        simHost.run_between_turns(record_opening_target)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
        self.assertEqual([1], openingTargets, 'target punpun before his dive reaches our general')
        self.assertNoFriendliesKilled(map, general)

    def test_should_complete_defensive_economy_gather_around_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_complete_defensive_economy_gather_around_general___hSY1CwNim---0--457.txtmap'
        trueMapFile = 'GameContinuationEntries/should_complete_defensive_economy_gather_around_general___hSY1CwNim---0--457.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 457, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=457)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 8 turns after turn 457
        # simHost.queue_player_moves_str(general.player, '16,1->16,0->15,0->14,0->13,0->12,0->11,0->11,1->11,2')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '11,14->10,14->9,14->9,13->9,12->9,11  10,11->9,11->9,10->8,10')  # replay moves: w3stwardanthem
        bot = self.get_debug_render_bot(simHost, general.player)
        # proof: merge both branches into the existing defensive choke without draining the general.
        # simHost.queue_player_moves_str(general.player, '12,8->12,7->13,7->13,6  11,6->12,6->13,6->14,6->14,5->15,5')
        startingGeneralArmy = general.army

        def assert_general_garrison() -> None:
            """Check the garrison at every turn, even if a later move refills it."""
            self.assertGreaterEqual(general.army, startingGeneralArmy,
                                    f't{simHost.sim.turn}: defensive gathering must not empty the general')

        simHost.run_between_turns(assert_general_garrison)
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        defenseChoke = map.At(15, 5)
        self.assertOwned(general.player, defenseChoke)
        self.assertGreaterEqual(defenseChoke.army, 90, 'finish reinforcing the defensive choke within eight turns')

        # The reinforced tile must be connected through the defensive span to our general.
        connectedSpan: set[Tile] = set()

        def visit_span(tile: Tile) -> bool:
            """Traverse only the friendly component of the defensive span."""
            if tile.player != general.player or tile not in bot.defensive_spanning_tree:
                return True
            connectedSpan.add(tile)
            return False

        SearchUtils.breadth_first_foreach(map, [general], len(bot.defensive_spanning_tree), visit_span, noLog=True)
        self.assertIn(defenseChoke, connectedSpan, 'the defensive choke and general must share a connected span')


    def test_should_schedule_long_launch_early_enough_to_capture_enemy_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_schedule_long_launch_early_enough_to_capture_enemy_land___sZ5wm1Em3---1--100.txtmap'
        trueMapFile = 'GameContinuationEntries/should_schedule_long_launch_early_enough_to_capture_enemy_land___sZ5wm1Em3---1--100.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 50 turns after turn 100
        simHost.queue_player_moves_str(enemyGeneral.player, '11,15->11,13  12,15->13,15  12,16->13,16  11,16->11,17  12,17->13,17  15,15->14,15  15,14->14,14  15,13->15,12->16,12->16,11  14,12->13,12  14,11->13,11  14,10->14,9  10,19->9,19->9,18  13,18->13,21  11,19->11,20  14,18->14,17  15,18->16,18  15,17->16,17  15,16->16,16  9,18->9,17->10,17->10,12->9,12->9,9->7,9->7,7->8,7->8,6->7,6->7,5->8,5  7,18->6,18  5,18->5,19  4,18->3,18  none  8,19->8,20  8,21->7,21')  # replay moves: EklipZ
        # simHost.queue_player_moves_str(general.player, '8,7->9,7  7,2->8,2  8,5->9,5  7,7->7,6->11,6  1,13->1,14  7,5->7,4  7,3->7,4->5,4->5,3  5,1->5,3->4,3  0,4->0,3  0,1->0,3->1,3  1,1->1,3->2,3  3,0->3,1  4,1->3,1->3,3  4,4->4,3  2,3->2,15->5,15->5,16->6,16->6,18->5,18  5,5->5,6')  # replay line for Human.exe
        # proof: Follow the recorded opening through t123, then launch 26 moves before the round ends.
        # simHost.queue_player_moves_str(general.player, '8,7->9,7  7,2->8,2  8,5->9,5  7,7->7,6->11,6  1,13->1,14  7,5->7,4  7,3->7,4->5,4->5,3  5,1->5,3->4,3  0,4->0,3  0,1->0,3->1,3  1,1->1,3->2,3  4,3->2,3->2,15->5,15->5,17->12,17')
        bot = self.get_debug_render_bot(simHost, general.player)
        # The snapshot already stores t100's schedule; recompute it at the round boundary.
        bot.timings.nextRecalcTurn = 100
        launchTimings: list[int] = []

        def record_launch_timing() -> None:
            """Capture the round-boundary schedule before the simulator's final refresh."""
            if simHost.sim.turn == 100:
                launchTimings.append(bot.timings.launchTiming)

        simHost.run_between_turns(record_launch_timing)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual(1, len(launchTimings))
        self.assertLessEqual(
            launchTimings[0], 50 - 26, 'round launch must leave 26 moves for the proven route into enemy land')


    def test_should_not_fallback_to_expansion_plan_that_moves_delayed_intercept_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fallback_to_expansion_plan_that_moves_delayed_intercept_tile___Jaa3J8BMM---2--185.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_fallback_to_expansion_plan_that_moves_delayed_intercept_tile___Jaa3J8BMM---2--185.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 185, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=185)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 185
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'Slow Thinker'), '21,18->21,19->19,19->19,22->15,22->15,23->13,23->13,29->14,29->14,30->14,28->12,28')  # replay moves: Slow Thinker
        # simHost.queue_player_moves_str(general.player, '19,10->21,10->21,11')  # replay line for Human.exe
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'Thanatos333'), '0,29->7,29->7,28->9,28->9,27->8,27  none  8,27->8,21  none  none  none  none  8,26->8,27->9,27')  # replay moves: Thanatos333
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'Foobar'), '20,11->17,11  none  17,11->21,11->21,12->19,12->19,13->20,13->20,14->19,14->19,15->18,15  none  18,15->18,14->20,14->20,11  17,11->18,11')  # replay moves: Foobar
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'dsadasfdfsdfsdfsdf'), '2,12->2,15->1,15->1,16->2,16->2,18->1,18  none  1,18->0,18  none  0,18->1,18  none  1,18->0,18  0,21->3,21->3,22->7,22')  # replay moves: dsadasfdfsdfsdfsdf
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # proof: hold the interception tile in place for one turn, then step onto the incoming army.
        # simHost.queue_player_moves_str(general.player, 'none  19,10->19,11')

        def assert_opening_move_holds_intercept_tile() -> None:
            """Fail on the exact turn the reserved interception stack is spent early."""
            if simHost.sim.turn != 185:
                return
            openingMove = simHost.sim.moves[general.player]
            if openingMove is not None:
                self.assertNotEqual(map.At(19, 10), openingMove.source,
                                    'the delayed intercept tile must stay in place on the first turn')

        simHost.run_between_turns(assert_opening_move_holds_intercept_tile)
        simHost.set_move_assertions([
            None,
            (map.At(19, 10), map.At(19, 11)),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(general.player, general)
        self.assertOwned(general.player, map.At(19, 11))


    def test_should_not_waffle_about_need_to_kill_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waffle_about_need_to_kill_tiles___Nlre3Gi9F---0--67.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_waffle_about_need_to_kill_tiles___Nlre3Gi9F---0--67.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 67, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=67)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 67
        # simHost.queue_player_moves_str(general.player, '11,11->11,12->11,10  5,11->5,10  12,11->12,10  14,12->14,13->14,12  9,11->7,11  14,12->13,12->13,11->12,11->12,10->10,10  14,12->13,12->13,11  14,12->13,12  10,10->10,7->7,7->7,8')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '8,7->10,7->10,10->11,10->11,12->9,12->9,11->6,11  3,6->5,6->5,7->7,7->7,9->10,9->10,8')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # proof: commit to the southern expansion path instead of reversing it.
        # simHost.queue_player_moves_str(general.player, '11,11->11,13->12,13->12,14')
        # proof: consolidate first, then attack the visible needToKill tile.
        # simHost.queue_player_moves_str(general.player, '11,12->11,11  11,11->11,10')

        expansionRoute: list[tuple[tuple[int, int], tuple[int, int]]] = [
            ((11, 11), (11, 12)),
            ((11, 12), (11, 13)),
            ((11, 13), (12, 13)),
            ((12, 13), (12, 14)),
        ]
        consolidateAttackRoute: list[tuple[tuple[int, int], tuple[int, int]]] = [
            ((11, 12), (11, 11)),
            ((11, 11), (11, 10)),
        ]
        acceptedRoutes = {
            'expansion': expansionRoute,
            'consolidate_attack': consolidateAttackRoute,
        }
        submittedMoves: list[tuple[tuple[int, int], tuple[int, int]]] = []
        completedRouteNames: set[str] = set()
        eliminatedRouteNames: set[str] = set()
        lastAssertedTurn = -1

        def assert_committed_route() -> None:
            """Require the opening moves to commit to either correct line on the exact diverging turn."""
            nonlocal lastAssertedTurn
            if len(completedRouteNames) > 0 or simHost.sim.turn == lastAssertedTurn:
                return
            lastAssertedTurn = simHost.sim.turn
            move = simHost.sim.moves[general.player]
            if move is None:
                raise AssertionError(
                    f'turn {simHost.sim.turn}: expected a committed needToKill or expansion move, got none')
            actualMove = ((move.source.x, move.source.y), (move.dest.x, move.dest.y))
            submittedMoves.append(actualMove)
            moveIndex = len(submittedMoves) - 1
            for routeName, route in acceptedRoutes.items():
                if routeName in completedRouteNames or routeName in eliminatedRouteNames:
                    continue
                if moveIndex >= len(route) or route[moveIndex] != actualMove:
                    eliminatedRouteNames.add(routeName)
                elif moveIndex == len(route) - 1:
                    completedRouteNames.add(routeName)

            hasViableRoute = len(completedRouteNames) > 0 or any(
                routeName not in eliminatedRouteNames for routeName in acceptedRoutes)
            if not hasViableRoute:
                actualStr = f'{actualMove[0][0]},{actualMove[0][1]}->{actualMove[1][0]},{actualMove[1][1]}'
                raise AssertionError(
                    f'turn {simHost.sim.turn}: {actualStr} waffles; expected either '
                    '11,11->11,13->12,13->12,14 or 11,12->11,11 then 11,11->11,10')

        simHost.run_between_turns(assert_committed_route)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)
        self.assertTrue(completedRouteNames, 'the bot must complete one of the two correct opening lines')
        if 'expansion' in completedRouteNames:
            self.assertOwnedXY(12, 14, 'the committed expansion line should capture through 12,14')
        if 'consolidate_attack' in completedRouteNames:
            self.assertOwnedXY(11, 10, 'the consolidate-first line should capture the visible enemy tile')


# BotBehavior baseline history
# 101f, 70p, 16s
# 75f 76p 22ig 26-11-12 scoped gather scoring flag-on rerun

    def test_should_not_expand_backwards_when_army_is_kill_threat_to_inbound_enemy(self):
        """The visible 39 at 6,4 pins the visible inbound enemy 31 at 4,4: attacking into
        it is suicide (39 beats 31 in the mutual collision), and if the enemy instead
        retreats out of position the corridor stack has a live dive on their general.
        Neither branch may ever open with the replayed backwards 6,4->7,4 retreat, and in
        both branches the correct first moves are small development moves (or the also-fine
        6,4->5,4 corridor step) while the enemy burns their moves dealing with the threat."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_expand_backwards_when_army_is_kill_threat_to_inbound_enemy___11FBS2Cq_---0--137.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_expand_backwards_when_army_is_kill_threat_to_inbound_enemy___11FBS2Cq_---0--137.truemap.txtmap'

        # replay moves for the 25 turns after turn 137
        # simHost.queue_player_moves_str(general.player, '6,4->7,4  13,7->14,7  7,4->3,4->4,4->4,5  5,3->4,3  9,10->9,8  9,10->9,9  9,8->8,8  14,7->13,7  8,8->6,8->6,9  8,2->7,2  none  6,9->6,10->4,10  13,10->13,9  4,10->3,10  11,7->10,7')  # replay line for Human.exe
        # replay enemy line, for reference only - the live enemy walked the corridor unopposed because the bot retreated:
        # simHost.queue_player_moves_str(enemyGeneral.player, 'none  4,4->6,4  none  none  none  4,6->4,5  none  4,5->4,4  none  none  1,1->1,3->3,3  none  6,1->7,1  6,0->7,0  5,10->6,10  4,9->5,9  2,11->2,12  0,11->0,12  1,11->1,10  none  2,10->1,10')  # replay moves: sto_qwq_orz

        for enPathName, enPath, frProof, moveAssertions, turns in [
            # The enemy visibly flees down column 4. The correct response is to keep
            # developing for two turns while they commit, then dive their general up the
            # corridor once they are visibly out of position to intercept: the dive column
            # is untouched, and their 31 is turns away from defending 1,1.
            ('enemy_retreats_we_dive_after_two_delays',
             '4,4->4,7',
             '13,7->14,7  none  6,4->5,4->5,3->4,3->3,3->2,3->2,2->1,2->1,1',
             [
                 # turn 137: identical in both branches (no enemy info has diverged yet).
                 # 13,7->14,7 is the best development; 6,4->5,4 is also fine.
                 ([(13, 7), (6, 4)], [(14, 7), (5, 4)]),
                 None,  # turn 138: second delay move, exact development target unpinned
                 # turn 139: the enemy is visibly at 4,6, two moves from the corridor -
                 # the dive starts now (or started one turn early on the aggressive read).
                 ([(6, 4), (5, 4)], [(5, 4), (5, 3)]),
                 (5, 3),
                 (4, 3),
                 (3, 3),
                 (2, 3),
                 (2, 2),
                 (1, 2),
                 (1, 1),
             ],
             10),
            # The enemy walks straight into the corridor wall: 4,4->5,4 merges their 2,
            # then 5,4->6,4 suicides the whole invasion force into the 39. The correct
            # response is to let them burn those moves - develop elsewhere with the small
            # stacks, then capture the now-undefended enemy tiles with the ~8 left over.
            ('enemy_suicides_into_corridor_wall',
             '4,4->6,4',
             '13,7->14,7  none  none  none  6,4->5,4->4,4',
             [
                 ([(13, 7), (6, 4)], [(14, 7), (5, 4)]),
                 None,  # turn 138: the enemy suicide lands this turn; we keep developing
                 # turn 139+: never a backwards move with the corridor remnant. Exact
                 # development line unpinned until the flow-expansion hole is fixed.
                 None,
                 None,
                 None,
             ],
             8),
        ]:
            with self.subTest(enPath=enPathName):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 137, fill_out_tiles=True)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

                self.enable_search_time_limits_and_disable_debug_asserts()
                enemyPlayer = enemyGeneral.player
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyPlayer, enPath)
                # proof, but these are the moves we should be asserting get played roughly.
                # simHost.queue_player_moves_str(general.player, frProof)
                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                simHost.set_move_assertions(moveAssertions)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
                self.assertNoFriendliesKilled(map, general)

                # neither 5,4 nor 6,4 may end up enemy-owned in either branch: the corridor
                # stack is the wall the enemy threat cannot profitably pass.
                self.assertNotEqual(enemyPlayer, playerMap.GetTile(6, 4).player, 'enemy walked through the corridor the 39 abandoned')
                self.assertNotEqual(enemyPlayer, playerMap.GetTile(5, 4).player, 'enemy walked through the corridor the 39 abandoned')

                if enPathName == 'enemy_retreats_we_dive_after_two_delays':
                    self.assertEqual(general.player, winner, 'the dive on the out-of-position enemy general should win the game')
                else:
                    self.assertIsNone(winner)
                    self.assertOwnedXY(5, 4, 'corridor remnant should own 5,4 after crushing the enemy suicide')
                    self.assertOwnedXY(4, 4, 'corridor remnant should push into undefended enemy tiles after crushing the suicide')
                    self.assertTileDifferentialGreaterThan(0, simHost, 'should crush the enemy suicide and expand westward into a tile lead')

    def test_should_keep_capping_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # This proof asserts exact moves, so make the map adjacency order deterministic;
        # otherwise equal-valued capture routes can exchange positions in the flow output.
        self.addCleanup(random.setstate, random.getstate())
        random.seed(0)
        self.addCleanup(setattr, MapBase, 'DO_NOT_RANDOMIZE', MapBase.DO_NOT_RANDOMIZE)
        MapBase.DO_NOT_RANDOMIZE = True

        mapFile = 'GameContinuationEntries/should_keep_capping_enemy_tiles___Nlre3Gi9F---0--87.txtmap'
        trueMapFile = 'GameContinuationEntries/should_keep_capping_enemy_tiles___Nlre3Gi9F---0--87.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 87, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # Counterfactual continuation of the turn-82 Nlre3Gi9F replay: the enemy still follows
        # the replay line, shifted forward to the enemy 10 already being on 7,8 at turn 87.
        simHost.queue_player_moves_str(enemyGeneral.player, '7,8->7,9->10,9->10,7  6,4->7,4  3,10->3,11  5,4->5,3  3,6->6,6->6,5  6,4->6,6  3,11->3,6')  # replay moves: zzd_bot EK
        # proof: keep chaining the forward stack through the enemy tiles trailing their moving 10,
        # then use the general stack to finish the contiguous enemy-tile capture line toward 9,12.
        # simHost.queue_player_moves_str(general.player, '8,7->7,7->7,9->10,9  14,12->13,12->13,11->11,11->11,12->9,12')  # proof
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            ((8, 7), (7, 7)),
            (7, 8),
            (7, 9),
            (8, 9),
            (9, 9),
            (10, 9),
            ((14, 12), (13, 12)),
            (13, 11),
            (12, 11),
            (11, 11),
            (11, 12),
            (10, 12),
            (9, 12),
        ], player=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=13)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)
        self.assertOwnedXY(10, 9, 'the forward stack should keep capturing the contiguous enemy trail instead of expanding backwards')
        self.assertOwnedXY(9, 12, 'the general stack should finish the contiguous enemy-tile capture line at 9,12')

    def test_should_capture_en_tiles_and_or_all_in_enemy_gen_position(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_en_tiles_and_or_all_in_enemy_gen_position___NlFVDBSXi---1--137.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_en_tiles_and_or_all_in_enemy_gen_position___NlFVDBSXi---1--137.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 137, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=137)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 17 turns after turn 137
        # simHost.queue_player_moves_str(enemyGeneral.player, '4,7->8,7->8,8->9,8->9,9->11,9->11,10  6,5->7,5  3,10->3,11  4,3->5,3  5,6->6,6  0,10->0,7')  # replay moves: zzd_bot EK
        simHost.queue_player_moves_str(enemyGeneral.player, '4,7->4,9->14,9->14,7->16,7')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '7,5->8,5->8,7  none  7,9->7,8  12,5->12,4  8,9->9,9  7,8->7,7  12,4->12,2  15,9->16,9  10,11->9,11  15,10->16,10  12,2->12,1  11,14->10,14  6,9->5,9->5,10')  # replay line for Human.exe
        # proof
        # simHost.queue_player_moves_str(general.player, '7,5->3,5->3,4->2,4->2,3')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            ((7, 5), (6, 5)),
        ], player=general.player)

        def assert_pre_turn_150_moves_capture():
            if simHost.sim.turn >= 150:
                return
            move = simHost.sim.moves[general.player]
            self.assertIsNotNone(move, f'turn {simHost.sim.turn}: bot should keep capturing before turn 150')
            destTile = map.GetTile(move.dest.x, move.dest.y)
            sourceTile = map.GetTile(move.source.x, move.source.y)
            self.assertNotEqual(
                general.player,
                destTile.player,
                f'turn {simHost.sim.turn}: {move.source.x},{move.source.y}->{move.dest.x},{move.dest.y} moves onto friendly tile instead of capturing')
            self.assertGreater(
                move.army_moved,
                destTile.army,
                f'turn {simHost.sim.turn}: {sourceTile} sends {move.army_moved} into {destTile}')

        simHost.run_between_turns(assert_pre_turn_150_moves_capture)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=17)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(5, simHost, 'its not fucking rocket science')

    def test_should_not_spend_blocking_stack_expanding_toward_ambiguous_enemy_army(self):
        """
        Turn 386 of live 1v1 q8pwCTn96. The enemy's 85-army stack sits on 8,4 deep in
        enemy land with two reasonable intentions:
          A) capture-threat: 8,4->8,5->13,5->13,9->12,9->12,16->7,16 - sweeps up our
             econ tiles while keeping a kill threat on our general at 7,16.
          B) beeline: 8,4->8,10->7,10->7,16 - straight down our side into the general.
        On t386 the bot had a block on 8,11 ('blocking defensive 8,11 from moving to
        7,11|8,12|9,11|8,10') yet still expanded 8,11->8,10 toward the incoming army.
        While the intention is ambiguous the bot should spend other expansion moves
        and hold the blocking stack; once the enemy reveals its line it should answer
        accordingly (counter-capture toward the enemy general on the capture line,
        consolidate/defend on the beeline).
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_spend_blocking_stack_expanding_toward_ambiguous_enemy_army___q8pwCTn96---1--386.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_spend_blocking_stack_expanding_toward_ambiguous_enemy_army___q8pwCTn96---1--386.truemap.txtmap'

        for enPathName, enPath in [
            ('beeline_to_general', '8,4->8,10->7,10->7,16'),
            ('capture_chain_then_general', '8,4->8,5->13,5->13,9->12,9->12,16->7,16'),
            # replay moves for reference (zzd_bot EK):
            # '8,4->8,11->7,11->7,12->5,12->5,13->4,13->4,12  4,13->4,12->7,12  16,7->15,7->15,5  16,6->16,5->15,5->15,4  16,11->16,12  3,5->3,6  15,4->15,3->12,3'
        ]:
            with self.subTest(enPath=enPathName):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 386, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=386)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                # proof, but these are the moves we should be asserting get played roughly.
                # simHost.queue_player_moves_str(general.player, '8,11->8,8  11,4->10,4  5,12->6,12  10,17->10,16  5,13->4,13  10,16->9,16  4,13->4,12  9,16->7,16  4,12->4,10  13,7->14,7  13,6->12,6  7,16->7,15  12,6->12,7  17,15->14,15  5,15->7,15->7,12  14,15->14,16->12,16  13,17->12,17')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
                self.assertNoFriendliesKilled(map, general)

                moves = [turnMoves[general.player] for turnMoves in simHost.sim.moves_history]

                def is_block_tile(tile) -> bool:
                    return tile is not None and tile.x == 8 and tile.y == 11

                def is_north_push_dest(tile) -> bool:
                    return tile is not None and tile.x == 8 and tile.y == 10

                # On the first decision the enemy has not even moved off 8,4 yet -
                # its intention is completely ambiguous, so there is no good reason
                # to spend the blocking stack; it should play other expansion moves.
                if moves:
                    move = moves[0]
                    if move is not None:
                        self.assertFalse(
                            is_block_tile(move.source),
                            f't386 ({enPathName}): moved blocking stack {move} while enemy intention still ambiguous')

                if enPathName == 'beeline_to_general':
                    # The enemy is coming straight down the 8-column then west onto
                    # column 7 into our general; advancing the blocking stack to
                    # 8,10 or 7,11 walks it into the oncoming army's path where it
                    # gets recaptured/intercepted for nothing.
                    corridorDests = {(8, 10), (7, 11)}
                    for i, move in enumerate(moves):
                        if move is not None and move.dest is not None:
                            self.assertFalse(
                                is_block_tile(move.source) and (move.dest.x, move.dest.y) in corridorDests,
                                f't{386 + i} ({enPathName}): expanded blocking stack {move} into beelining enemy army')
                else:
                    # Once the 8,5->9,5 capture reveals the enemy veered onto the
                    # capture-chain line, column 8 north of the stack is safe to
                    # counter-capture toward the enemy general - the push should come.
                    pushedNorth = any(
                        move is not None and is_block_tile(move.source) and is_north_push_dest(move.dest)
                        for move in moves[1:10])
                    self.assertTrue(
                        pushedNorth,
                        f'{enPathName}: bot never counter-pushed the blocking stack north after the capture line revealed itself')

    def test_should_not_be_flank_gathing_or_defense_moving_end_of_round_when_no_danger(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_be_flank_gathing_or_defense_moving_end_of_round_when_no_danger___btiT01nNu---0--1346.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_be_flank_gathing_or_defense_moving_end_of_round_when_no_danger___btiT01nNu---0--1346.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 1346, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=1346)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 1346
        # simHost.queue_player_moves_str(general.player, '1,14->2,14  5,10->5,9  13,9->13,8  16,11->17,11')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '4,8->4,7  17,13->17,11')  # replay moves: zzd_bot EK

        #proof
        # simHost.queue_player_moves_str(general.player, '1,14->2,14  3,3->3,5->4,5')  # proper line = reveal flank with en cap move and then cap tiles
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(16, simHost, 'should cap rest of round fam')

    def test_dont_split_leafmoves_that_dont_make_sense_to_split(self):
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
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for dont_split_leafmoves_that_dont_make_sense_to_split")

    def test_play_non_launch_exp_moves_first_in_early_game(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/play_non_launch_exp_moves_first_in_early_game___OvhwvdaHB---0--70.txtmap'
        trueMapFile = 'GameContinuationEntries/play_non_launch_exp_moves_first_in_early_game___OvhwvdaHB---0--70.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 70, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=70)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 30 turns after turn 70
        # simHost.queue_player_moves_str(general.player, '10,3->10,4z  12,2->12,3->10,3->10,4->10,5z  10,4->7,4->8,4->8,5->8,4  10,5->9,5  8,4->9,4->9,7->7,7->7,8->7,9z  7,8->6,8  12,2->11,2->11,0->8,0->8,2')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '7,8->6,8  7,6->7,5  6,6->6,7  2,7->4,7->4,6->5,6->5,2->8,2->8,3->7,3->7,4  2,7->4,7  none  4,7->4,5->3,5->3,4->4,4  2,7->4,7->4,8->6,8')  # replay moves: asdfgg

        #proof
        # simHost.queue_player_moves_str(general.player, '5,5->7,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(7, 5)

    def test_should_intercept_visible_general_threat_before_stealth_hunt(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_intercept_visible_general_threat_before_stealth_hunt___PxTjpeGda---0--441.txtmap'
        trueMapFile = 'GameContinuationEntries/should_intercept_visible_general_threat_before_stealth_hunt___PxTjpeGda---0--441.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 441, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=441)
        # The live dump is taken after dispatch: rewind this turn's hunt decision,
        # so the sim re-evaluates the hunt instead of resuming its consumed route.
        rawMap.resume_data.pop('bot_stealth_committed_route')
        rawMap.resume_data.pop('bot_stealth_hunt_last_evaluation_turn')

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 1 turns after turn 441
        # simHost.queue_player_moves_str(general.player, '2,9->2,8')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '2,11->2,10')  # replay moves: zzd_bot EK
        # proof
        # simHost.queue_player_moves_str(general.player, '2,9->2,10')
        bot = self.get_debug_render_bot(simHost, general.player)
        self.begin_capturing_logging()
        simHost.set_move_assertions([((2, 9), (2, 10), False)])
        decisions = logbook.TestHandler(level=logbook.INFO)
        with decisions.applicationbound():
            simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        decision_messages = [record.message for record in decisions.records]
        self.assertIn('THREAT DEF play 2,9 -> 2,10', decision_messages)
        self.assertFalse(any(
            message.startswith('STEALTH_ALLIN_WRP_START turn=441')
            for message in decision_messages))
        self.assertFalse(any(
            message.startswith('STEALTH_ALLIN_COMMIT turn=441')
            for message in decision_messages))
        self.assertIsNone(bot.stealth_all_in)
        self.assertNoFriendliesKilled(map, general)

    def test_should_gather_to_main_launch_line_before_incoming_attack(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_to_main_launch_line_before_incoming_attack___PxTjpeGda---0--469.txtmap'
        trueMapFile = 'GameContinuationEntries/should_gather_to_main_launch_line_before_incoming_attack___PxTjpeGda---0--469.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 469, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=469)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 6 turns after turn 469
        # proof
        # simHost.queue_player_moves_str(general.player, '1,8->1,7  3,11->3,10  8,10->8,8->7,8  7,9->7,8')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '14,12->14,13->15,13->15,16->14,16')  # replay moves: zzd_bot EK
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        simHost.set_move_assertions([
            ((1, 8), (1, 7)),
            ((3, 11), (3, 10)),
            ((8, 10), (8, 9)),
            ((8, 9), (8, 8)),
            ((8, 8), (7, 8)),
            ((7, 9), (7, 8)),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)
        self.assertIsNone(winner)

    def test_should_not_interrupt_larger_gather_with_worse_gather(self) -> None:
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_interrupt_larger_gather_with_worse_gather___PGWM3lirx---1--522.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_interrupt_larger_gather_with_worse_gather___PGWM3lirx---1--522.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 522, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=522)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 3 turns after turn 522
        simHost.queue_player_moves_str(enemyGeneral.player, '12,3->12,4->13,4  12,9->12,8')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '4,12->5,12  5,13->5,12  10,7->11,7')  # replay line for Human.exe
        # proof: finish the active branch, then merge the 43-army stack in two hops.
        # simHost.queue_player_moves_str(general.player, '4,12->5,12  5,14->5,12')
        self.get_debug_render_bot(simHost, general.player)
        simHost.set_move_assertions([
            ((4, 12), (5, 12), False),
            ((5, 14), (5, 13), False),
            ((5, 13), (5, 12), False),
        ], player=general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertEqual(525, simHost.sim.turn)
        self.assertNoFriendliesKilled(map, general)

    def test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_pre_gather_core_armies_and_hold_all_cities_against_fog_push___M-6B1aDlJ---0--710.txtmap'
        trueMapFile = 'GameContinuationEntries/should_pre_gather_core_armies_and_hold_all_cities_against_fog_push___M-6B1aDlJ---0--710.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 710, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=710)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 40 turns after turn 710
        # simHost.queue_player_moves_str(general.player, '20,11->19,11->19,12  18,4->18,6  18,2->18,3  19,6->17,6  18,3->18,4  17,6->15,6->15,7  13,7->14,7  13,7->15,7->15,11->16,11  19,12->19,13  8,10->7,10  8,11->7,11z  19,13->19,16  18,10->18,11  16,11->16,13  15,2->17,2->17,3  19,16->19,17->18,17  17,14->16,14  20,9->20,12  none  none  12,7->13,7')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '15,16->15,14  7,11->7,12  9,13->9,12->7,12->7,14->8,14->8,15->9,15  13,17->14,17  13,18->14,18->14,15  19,17->20,17  11,16->12,16  20,12->20,11  18,11->19,11  9,16->9,15->10,15->10,14->16,14->16,7->13,7->13,8')  # replay moves: zzd_bot EK
        # proof: pre-gather the core 4s/5s/12 behind the general into the 15,7 city cluster, pull the 20,11 stack west, and consolidate the city row; the fog deathball breaks on the massed defense.
        # simHost.queue_player_moves_str(general.player, '18,4->18,6->16,6->16,7->15,7  14,2->15,2  16,1->16,2  17,2->16,2  17,3->16,3  17,1->16,1  16,1->16,2  18,2->17,2  17,2->16,2  15,2->16,2->16,7->15,7  20,11->20,9->19,9->19,8->16,8->16,7->15,7  none  none  none  13,7->14,7  14,7->15,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        ownedCities = list(map.players[general.player].cities)
        self.assertEqual({(13, 7), (14, 7), (15, 7), (20, 9)}, {(c.x, c.y) for c in ownedCities})
        lostCities = []

        def record_lost_cities():
            for city in ownedCities:
                if city.player != general.player:
                    lostCities.append((simHost.sim.turn, city))

        simHost.run_between_turns(record_lost_cities)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=40)
        self.assertNoFriendliesKilled(map, general)
        self.assertEqual([], lostCities, 'Must never lose an initially owned friendly city during the fog push')
        for city in ownedCities:
            self.assertOwned(general.player, city)
