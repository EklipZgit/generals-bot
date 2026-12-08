import random
import time
import typing
from unittest.mock import patch

from Algorithms import MapSpanningUtils
from BotModules.BotRendering import BotRendering
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.tile import Tile
from bot_ek0x45 import EklipZBot


class _ChoiceForbiddenRandom(random.Random):
    """random.Random whose choice() always raises AssertionError: proves the
    post-resume placement refresh retained every still-legal prior without a
    single random pick."""

    __slots__ = ()

    def choice(self, seq: typing.Sequence[Tile]) -> Tile:
        """Fail loudly if any code path still needs a random pick."""
        raise AssertionError('rng.choice must not run when restored priors all survive')


class FogLandBuilderTests(TestBase):
    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_tile_deltas = True
        bot.info_render_army_emergence_values = True
        bot.armyTracker.log_debug = True
        # bot.info_render_
        # bot.info_render_general_undiscovered_prediction_values = True

        return bot

    def test_should_drop_bad_fog_predictions_after_discovering_army_came_from_different_direction(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_drop_bad_fog_predictions_after_discovering_army_came_from_different_direction___lUHbWMb9w---2--211.txtmap'
        map, general, allyGen, enemyGeneral, enemyAllyGen = self.load_map_and_generals_2v2(mapFile, 211, fill_out_tiles=True)

        goodTiles = [
            map.GetTile(10, 15),
            map.GetTile(11, 15),
            map.GetTile(12, 15),
            map.GetTile(13, 15),
            map.GetTile(14, 15),
            map.GetTile(13, 16),
            map.GetTile(13, 17),
        ]
        badTiles = [
            map.GetTile(8, 15),
            map.GetTile(8, 16),
            map.GetTile(7, 16),
            map.GetTile(6, 16),
            map.GetTile(5, 16),
            map.GetTile(4, 16),
            map.GetTile(3, 16),
            map.GetTile(3, 15),
            map.GetTile(3, 14),
            map.GetTile(3, 13),
            map.GetTile(4, 13),
            map.GetTile(6, 13),
            map.GetTile(6, 12),
        ]
        for tile in goodTiles:
            tile.player = enemyGeneral.player
            tile.army = 2
        for tile in badTiles:
            tile.army = 0
            tile.player = -1

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=211)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, teammateNotAfk=True)
        simHost.queue_player_moves_str(general.player, '9,13->9,14->9,15')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        for tile in goodTiles:
            playerTile = playerMap.GetTile(tile.x, tile.y)
            self.assertEqual(-1, playerTile.player)

        for tile in badTiles:
            playerTile = playerMap.GetTile(tile.x, tile.y)
            self.assertEqual(enemyGeneral.player, playerTile.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general, allyGen)

        for tile in badTiles:
            playerTile = playerMap.GetTile(tile.x, tile.y)
            self.assertEqual(-1, playerTile.player)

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
        self.assertOwned(enemyGeneral.player, playerMap.GetTile(10, 8))
        self.assertTileIn(playerMap.GetTile(11, 11), bot.armyTracker.player_connected_tiles[enemyGeneral.player])
        self.assertTileXYIn(playerMap, 10, 7, bot.armyTracker.player_connected_tiles[enemyGeneral.player])
        self.assertTileXYIn(playerMap, 8, 6, bot.armyTracker.player_connected_tiles[enemyGeneral.player])
        self.assertTileXYIn(playerMap, 10, 11, bot.armyTracker.player_connected_tiles[enemyGeneral.player])

        connectedTiles = bot.armyTracker.player_connected_tiles[enemyGeneral.player]
        predictedGeneral = bot.targetPlayerExpectedGeneralLocation
        self.assertTrue(
            bot.armyTracker.valid_general_positions_by_player[enemyGeneral.player][predictedGeneral],
            f'predicted general {predictedGeneral} should still be a valid spawn after both emergences are known')
        self.assertIn(
            predictedGeneral, connectedTiles,
            'the predicted general position should be part of the emergence-connected fog land tree')
        for x, y in [(9, 3), (13, 11)]:
            self.assertIn(
                playerMap.GetTile(x, y), connectedTiles,
                f'known emergence ({x},{y}) should be part of the same connected fog land tree')

        reachableFogTiles = {tile for tile in connectedTiles if tile.player == enemyGeneral.player}
        fogQueue = list(reachableFogTiles)
        while len(fogQueue) > 0:
            currentTile = fogQueue.pop(0)
            for adjacent in currentTile.movable:
                if (adjacent.player == enemyGeneral.player
                        and adjacent not in reachableFogTiles
                        and (adjacent in connectedTiles or adjacent.isTempFogPrediction)):
                    reachableFogTiles.add(adjacent)
                    fogQueue.append(adjacent)
        disconnectedFogTiles = [
            tile for tile in playerMap.players[enemyGeneral.player].tiles
            if tile.isTempFogPrediction and not tile.discovered and tile not in reachableFogTiles]
        self.assertEqual(
            [], disconnectedFogTiles,
            'old prediction remnants and quota fill must remain reachable from the rebuilt emergence/general connector')

    def test_should_build_land_between_known_emergences__single_emergence(self):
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
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.5, turns=3)
        self.assertIsNone(winner)

        self.assertGreater(len(playerMap.players[enemyGeneral.player].tiles), 10)

    def test_should_set_emergence_around_uncovered_initial_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_set_emergence_around_uncovered_initial_tiles___gUX8yTL0J---1--194.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 194, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=194)
        rawMap.GetTile(17, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(18, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(19, 17).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(19, 16).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(20, 16).reset_wrong_undiscovered_fog_guess()
        rawMap.GetTile(20, 15).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.assertEqual(playerMap.players[enemyGeneral.player].tileCount, len(playerMap.players[enemyGeneral.player].tiles))
        self.assertGreaterEqual(bot.targetPlayerExpectedGeneralLocation.x, 13)
        self.assertLessEqual(bot.targetPlayerExpectedGeneralLocation.y, 10)

    def test_should_not_overcreate_fog_land_when_army_moves_into_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_track_army_into_the_fog___J2DCEX-R3---1--570.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 570, fill_out_tiles=True)
        map.GetTile(9, 11).army = 3

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=570)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,9->7,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertIsNone(winner)

        self.skipTest('need to add new assertions for the fog land builder specifically')

    def test_fog_land_builder_should_not_take_ages_to_build__when_just_one_big_massive_emergence_set_from_ffa_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/fog_land_builder_should_not_take_ages_to_build___Sx5Tl3mwJ---2--880.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 880, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=880)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        start = time.perf_counter()
        MapSpanningUtils.LOG_VERBOSE = True
        bot.armyTracker.update_fog_prediction(enemyGeneral.player, bot.opponent_tracker.get_player_fog_tile_count_dict(enemyGeneral.player), bot.targetPlayerExpectedGeneralLocation, force=True)
        duration = time.perf_counter() - start
        self.assertLess(duration, 0.003, 'should not take ages to build fog land')

    def test_shouldnt_over_build_fog_land_on_vision_loss__when_enemy_out_of_cave_tiles_but_has_wallbreak_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_over_build_fog_land_on_vision_loss_and_fog_adjacent_captures___oNee0ECyL---0--206.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 206, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=206)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,16->15,16->15,17->7,17')
        simHost.queue_player_moves_str(general.player, 'None  None  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(-1, playerMap.GetTile(18, 17), 'this OBVIOUSLY was not captured, at no point could it have been')
        self.assertOwned(-1, playerMap.GetTile(17, 16), 'this OBVIOUSLY was not captured, at no point could it have been')
        self.assertOwned(-1, playerMap.GetTile(16, 17), 'this OBVIOUSLY was not captured, at no point could it have been')
        self.assertOwned(-1, playerMap.GetTile(15, 18), 'this OBVIOUSLY was not captured, at no point could it have been')

    def test_fog_fill_prefers_land_near_valid_general_positions__fills_19_0_over_17_16(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # Imported t207 continuation of the wallbreak vision-loss scenario: (17,16) was
        # sighted neutral during the t206->t207 turn, so the file records it as
        # discovered-neutral memory ('D') — but lastSeen is not serialized, so the
        # imported state does NOT know the sighting was fresh. The ONLY reason (19,0)
        # can win over (17,16) here is general-position proximity: enemy land is
        # contiguous with some remaining valid spawn, so gen-proximal fog (19,0 at
        # genDist ~4) is a strictly better prediction than a vision-edge tile far from
        # every spawn (17,16, genDist 14).
        mapFile = 'GameContinuationEntries/fog_fill_prefers_gen_proximity___oNee0ECyL---0--207.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 207, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=207)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        bot.armyTracker.should_recalc_fog_land_by_player[enemyGeneral.player] = True
        bot.armyTracker.update_fog_prediction(enemyGeneral.player, bot.opponent_tracker.get_player_fog_tile_count_dict(enemyGeneral.player), bot.targetPlayerExpectedGeneralLocation, force=True)

        self.assertOwned(enemyGeneral.player, playerMap.GetTile(19, 0), 'fog land should be filled near the remaining valid general positions')
        self.assertOwned(-1, playerMap.GetTile(17, 16), 'without fresh-sighting info, (17,16) is a stale everOwned fog tile far from every valid general position — it must lose to gen-proximal (19,0)')

    def test_shouldnt_over_build_fog_land_on_vision_loss_and_fog_adjacent_captures(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_over_build_fog_land_on_vision_loss_and_fog_adjacent_captures___oNee0ECyL---0--206.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 206, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=206)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,15->16,16->15,16->15,17->7,17')
        simHost.queue_player_moves_str(general.player, 'None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(-1, playerMap.GetTile(9, 17), 'this cannot have been captured yet. Fog land builder should expand armies in the fog before rebuilding and redistributing.')

    def test_shouldnt_pick_wonky_far_city_just_because_wall_breach(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_pick_wonky_far_city_just_because_wall_breach___C2LBGDHPN---0--179.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 179, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=179)
        rawMap.GetTile(19, 11).reset_wrong_undiscovered_fog_guess()

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(-1, playerMap.GetTile(19, 11))

    def test_should_prune_dead_fog_land_prediction_on_empty_discovery(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prune_dead_fog_land_prediction_on_empty_discovery___N92iSpgIx---1--140.txtmap'
        trueMapFile = 'GameContinuationEntries/should_prune_dead_fog_land_prediction_on_empty_discovery___N92iSpgIx---1--140.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 140, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=140)

        # the imported fog state had all of these predicted as enemy 1s when they are
        # really empty; the reveal must drop the whole disconnected prediction, not
        # just the two tiles that get sighted.
        newlyDiscoveredNeutralTiles = [(4, 13), (5, 13)]
        deadFogPredictionTiles = [
            (3, 14), (4, 14), (5, 14), (6, 14),
            (2, 15), (3, 15), (5, 15), (6, 15),
            (2, 16), (3, 16), (4, 16), (6, 16),
            (3, 17),
        ]
        for x, y in newlyDiscoveredNeutralTiles + deadFogPredictionTiles:
            self.assertEqual(enemyGeneral.player, rawMap.GetTile(x, y).player,
                             f'import sanity: ({x},{y}) should have been fog-predicted enemy land')

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_moves_str(general.player, '6,11->6,12->5,12  None  None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        # exactly two moves land us at turn 142: the turn (4,13) is sighted after
        # (5,13) was sighted at 141. Any still-standing dead prediction here means
        # the disproof flood did not trigger the rebuild at the discovery turn.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        for x, y in newlyDiscoveredNeutralTiles:
            tile = playerMap.GetTile(x, y)
            self.assertEqual(-1, tile.player, f'discovered tile ({x},{y}) should be empty, not enemy-owned')
            self.assertEqual(0, tile.army, f'discovered tile ({x},{y}) should be empty, not an enemy 1')
            self.assertTrue(tile.discovered, f'discovered tile ({x},{y}) should be marked discovered')

        for x, y in deadFogPredictionTiles:
            tile = playerMap.GetTile(x, y)
            self.assertEqual(-1, tile.player,
                             f'dead fog prediction ({x},{y}) should be pruned to neutral once (4,13)/(5,13) proved empty')
            self.assertFalse(tile.isTempFogPrediction,
                             f'dead fog prediction ({x},{y}) should not still be temp-predicted enemy land')

        # (3,11) stays on the still-connected side of the 'a' flood claim; the prune
        # must only kill the fog cut off behind the disproved neutrals, not the
        # prediction blob that remains anchored to real enemy land.
        self.assertEqual(enemyGeneral.player, playerMap.GetTile(3, 11).player)
        self.assertFogOwnedByXY(-1, 6, 17, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 9, 17, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 7, 16, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 9, 16, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 10, 16, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 0, 16, 'not connected to any general spawns.')
        self.assertFogOwnedByXY(-1, 0, 17, 'not connected to any general spawns.')

    def test_should_separate_ffa_fog_land_from_predicted_generals(self) -> None:
        """
        Regression: at turn 31 of the Human.exe FFA replay the pre-joint code
        passed the TARGET player's (treasurecritter8, player 4) predicted
        general seed to EVERY player's FogLandBuilder.update_fog_prediction, so
        speculative fog land near player 4's four-tile candidate region
        {(16,7),(17,7),(18,8),(18,9)} - including the observed 'e' strip at
        x=17,y=4..8 - could be anchored to the wrong player's prediction. The
        joint FFA placement (ArmyTracker.ffa_general_placement) now gives each
        player their own seed; this test asserts every living player's seed is
        hard-valid, mutually >= min_spawn_distance, owned by that player in
        their own fog build, and that no foreign temp land touches player 4's
        seed or candidate region.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_separate_ffa_fog_land_from_predicted_generals___CHZf7CtWk---2--31.txtmap'
        trueMapFile = 'GameContinuationEntries/should_separate_ffa_fog_land_from_predicted_generals___CHZf7CtWk---2--31.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 31, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=31)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 3 turns after turn 31
        simHost.queue_player_moves_str(0, '22,20->21,20->21,21->20,21->20,22')  # replay moves: 12314
        simHost.queue_player_moves_str(1, '10,5->11,5->11,6->11,7->10,7')  # replay moves: gababool
        # proof (reference trajectory only - prediction is not a move goal):
        # simHost.queue_player_moves_str(general.player, 'none  none  23,4->23,3->22,3')  # replay line for Human.exe
        simHost.queue_player_moves_str(3, 'none  1,19->2,19  none  1,19->2,19')  # replay moves: ghjddfghjhgf
        simHost.queue_player_moves_str(4, '18,4->18,3->18,2->18,1')  # replay moves: treasurecritter8
        simHost.queue_player_moves_str(6, '16,23->16,22->16,23->17,23->18,23')  # replay moves: shoopshoopadoop
        simHost.queue_player_moves_str(7, '3,6->3,7->4,7->5,7->6,7')  # replay moves: Hckfjxjdn
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # treasurecritter8's settled candidate region at turn 31 (bot view):
        # the fixture must carry EXACTLY these four tiles.
        targetPlayer = 4
        tracker = bot.armyTracker
        originalRegion = {
            tile for tile in tracker.valid_general_positions_by_player[targetPlayer]}
        self.assertEqual(
            {(t.x, t.y) for t in originalRegion},
            {(16, 7), (17, 7), (18, 8), (18, 9)},
            'fixture must carry exactly treasurecritter8\'s settled 4-tile candidate region')

        def assert_joint_ffa_placement() -> None:
            """Per-turn joint-placement + fog-seed invariants, run after each sim turn."""
            placement = tracker.ffa_general_placement
            living = [p for p in playerMap.players if not p.dead and p.capturedBy is None]
            enemyLiving = [p for p in living if p.index != general.player]

            # every living player has a predicted position
            for p in living:
                self.assertIsNotNone(
                    placement.positions[p.index],
                    f'p{p.index} has no predicted general position')

            seeds = {}
            for p in living:
                seed = placement.positions[p.index]
                seeds[p.index] = seed
                if p.index == general.player:
                    continue
                # each unknown prediction is hard-valid and not neutral-discovered
                self.assertTrue(
                    tracker.valid_general_positions_by_player[p.index][seed],
                    f'p{p.index} seed {seed} is not a hard-valid general position')
                self.assertFalse(
                    seed.discoveredAsNeutral,
                    f'p{p.index} seed {seed} was discovered as neutral')

            # pairwise seeds >= min_spawn_distance, including vs our known general
            minDist = tracker.min_spawn_distance
            livingIndices = [p.index for p in living]
            for i, idxA in enumerate(livingIndices):
                for idxB in livingIndices[i + 1:]:
                    dist = playerMap.manhattan_dist(seeds[idxA], seeds[idxB])
                    self.assertGreaterEqual(
                        dist, minDist,
                        f'p{idxA} seed {seeds[idxA]} and p{idxB} seed {seeds[idxB]} are {dist} < {minDist} apart')

            # seeds must also stay >= min_spawn_distance from retained former
            # (dead/captured) general anchors.
            for p in enemyLiving:
                for blocker in placement.ex_general_blockers:
                    dist = playerMap.manhattan_dist(seeds[p.index], blocker)
                    self.assertGreaterEqual(
                        dist, minDist,
                        f'p{p.index} seed {seeds[p.index]} is {dist} < {minDist} '
                        f'from ex-general blocker {blocker}')

            # treasurecritter8 stays inside its original candidate region until new
            # evidence rules candidates out.
            targetSeed = seeds[targetPlayer]
            stillValid = {
                t for t in originalRegion
                if tracker.valid_general_positions_by_player[targetPlayer][t]}
            if len(stillValid) > 0:
                self.assertIn(
                    targetSeed, stillValid,
                    f'treasurecritter8 seed {targetSeed} left still-valid region {stillValid}')
            else:
                self.assertTrue(
                    tracker.valid_general_positions_by_player[targetPlayer][targetSeed],
                    f'treasurecritter8 seed {targetSeed} not hard-valid after region disproven')

            # no OTHER player's temporary land may sit on treasurecritter8's seed
            # or anywhere inside its original four-tile candidate region.
            self.assertFalse(
                targetSeed.isTempFogPrediction
                and targetSeed.player >= 0
                and targetSeed.player != targetPlayer,
                f'treasurecritter8 seed {targetSeed} is temp-owned by p{targetSeed.player}')
            for regionTile in originalRegion:
                self.assertFalse(
                    regionTile.isTempFogPrediction
                    and regionTile.player >= 0
                    and regionTile.player != targetPlayer,
                    f'region tile {regionTile} is temp-owned by p{regionTile.player}')

            # every living enemy with tiles actually has fog-predicted land:
            # its OWN seed must appear in that player's connected set, be owned
            # by that player as a temp prediction (the real fog seed), and the
            # player must hold temp-predicted tiles.
            for p in enemyLiving:
                if playerMap.players[p.index].tileCount <= 0:
                    continue
                seed = seeds[p.index]
                self.assertIsNotNone(seed, f'p{p.index} has tiles but no seed')
                connected = tracker.connectedByPlayer[p.index]
                self.assertTrue(
                    connected,
                    f'p{p.index} tileCount>0 but connectedByPlayer is empty')
                self.assertIn(
                    seed, connected,
                    f'p{p.index} fog connected set does not contain its own seed {seed}')
                self.assertEqual(
                    seed.player, p.index,
                    f'p{p.index} seed {seed} is owned by p{seed.player}, not its own fog build')
                self.assertTrue(
                    seed.isTempFogPrediction,
                    f'p{p.index} seed {seed} is not a temp fog prediction')
                self.assertTrue(
                    any(t.isTempFogPrediction and t.player == p.index
                        for t in playerMap.players[p.index].tiles),
                    f'p{p.index} tileCount>0 but has no temp-predicted fog land')

            # no-information players' speculative temp fill must respect the
            # nearest-seed Voronoi policy except on hard-evidence tiles.
            for p in enemyLiving:
                hasEmergence = bool(
                    tracker.uneliminated_emergence_events[p.index]
                    or tracker.unrecaptured_emergence_events[p.index])
                hasLandEvidence = len(tracker.ffa_general_land_evidence[p.index]) > 0
                if hasEmergence or hasLandEvidence:
                    continue
                ownSeed = seeds[p.index]
                if ownSeed is None:
                    continue
                hardEvidence = (
                    set(tracker.uneliminated_emergence_events[p.index].keys())
                    | set(tracker.unrecaptured_emergence_events[p.index])
                    | set(tracker.tiles_ever_owned_by_player[p.index])
                    | set(tracker.discovered_enemy_land_connector_tiles[p.index]))
                rivalSeeds = [
                    seeds[idx] for idx in livingIndices
                    if idx != p.index and seeds[idx] is not None]
                for tile in playerMap.players[p.index].tiles:
                    if not tile.isTempFogPrediction or tile in hardEvidence:
                        continue
                    ownDist = playerMap.manhattan_dist(tile, ownSeed)
                    for rivalSeed in rivalSeeds:
                        self.assertGreaterEqual(
                            playerMap.manhattan_dist(tile, rivalSeed), ownDist,
                            f'p{p.index} temp tile {tile} is closer to rival seed {rivalSeed} '
                            f'than its own {ownSeed} without hard evidence')

        simHost.run_between_turns(assert_joint_ffa_placement)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

    def test_should_roundtrip_ffa_predicted_general_positions(self) -> None:
        """
        Stage6: the FFAPredictedGeneralPositions footer persists the joint
        placement vector (one row-major tile_index per player, -1 for empty
        slots). A resumed bot must restore those tiles on its OWN map, keep
        every still-legal no-info prior through the first refresh WITHOUT any
        rng.choice, and dump the identical vector again.
        """
        mapFile = 'GameContinuationEntries/should_separate_ffa_fog_land_from_predicted_generals___CHZf7CtWk---2--31.txtmap'
        trueMapFile = 'GameContinuationEntries/should_separate_ffa_fog_land_from_predicted_generals___CHZf7CtWk---2--31.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 31, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=31)
        # the fixture predates the footer key: the first host exercises the
        # legacy no-key load path, which must keep working unchanged.
        self.assertNotIn('FFAPredictedGeneralPositions', rawMap.resume_data)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)

        # NOTE: no player is artificially marked dead here - the reload host
        # builds its own map copy, so a post-load .dead mutation would not
        # round-trip and the revived player would legitimately need a random
        # pick. '-1'/None slot coverage lives in the codec unit tests
        # (UnitTests.test_FfaGeneralPlacement serialization tests); this
        # integration test exercises the real dump -> resume -> refresh ->
        # redump path with every player alive.
        placement = bot.armyTracker.ffa_general_placement
        placement.refresh(bot.armyTracker, bot.targetPlayer)
        self.assertTrue(placement.complete)
        savedPositions = list(placement.positions)
        savedIndices = [
            tile.tile_index if tile is not None else -1 for tile in savedPositions]
        expectedVector = ','.join(str(index) for index in savedIndices)

        dumped = BotRendering.dump_turn_data_to_string(bot)
        resumeData = {}
        for line in dumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            resumeData[key] = value
        self.assertEqual(expectedVector, resumeData['FFAPredictedGeneralPositions'])

        rawMap.resume_data.update(resumeData)
        reloadHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        reloadBot = self.get_debug_render_bot(reloadHost, general.player)
        reloadPlacement = reloadBot.armyTracker.ffa_general_placement

        # restored slots resolve to Tile objects on the RELOAD bot's own map
        self.assertEqual(len(savedIndices), len(reloadPlacement.positions))
        for playerIndex, tileIndex in enumerate(savedIndices):
            restored = reloadPlacement.positions[playerIndex]
            if tileIndex == -1:
                self.assertIsNone(restored, f'p{playerIndex} must stay unplaced')
                continue
            self.assertIsNotNone(restored, f'p{playerIndex} lost its saved position')
            self.assertEqual(tileIndex, restored.tile_index)
            self.assertIs(
                reloadBot._map.GetTile(restored.x, restored.y), restored,
                f'p{playerIndex} position must be a tile of the reload map')

        # first refresh after resume: every still-legal prior is reserved, so
        # not a single rng.choice may run.
        with patch('random.Random', _ChoiceForbiddenRandom):
            reloadPlacement.invalidate()
            reloadPlacement.refresh(reloadBot.armyTracker, reloadBot.targetPlayer)

        for playerIndex, tileIndex in enumerate(savedIndices):
            restored = reloadPlacement.positions[playerIndex]
            if tileIndex == -1:
                self.assertIsNone(restored, f'p{playerIndex} must stay unplaced')
                continue
            self.assertIsNotNone(restored)
            self.assertEqual(
                tileIndex, restored.tile_index,
                f'p{playerIndex} still-legal prior must survive refresh un-re-rolled')

        # a second dump emits the identical vector
        redumped = BotRendering.dump_turn_data_to_string(reloadBot)
        redumpedData = {}
        for line in redumped.split('\n'):
            if '=' not in line:
                continue
            key, value = line.split('=', 1)
            redumpedData[key] = value
        self.assertEqual(
            resumeData['FFAPredictedGeneralPositions'],
            redumpedData['FFAPredictedGeneralPositions'])


    def test_should_not_drag_informed_general_prediction_to_enemy_emergence(self):
        """
        Regression: replay pbqrasXyY turn 94->95. Our move 25,8->24,8->24,9
        reveals GREEN (Undefeatable, p2) land at (23,15). The flipped-tile
        emergence spread in ArmyTracker._post_army_track_handle_flipped_tiles
        wrote emergence//2 into EVERY player's matrix on the discovery, smearing
        pink's (carrotopx, p5) own emergence field into the fog tiles beside
        green's reveal ((22,15) hit 19+20/2=29). Pink's informed pick then jumped
        from ~(17,7) to (22,15) - next to GREEN's land, 20+ tiles from pink's
        true general at (10,7) - and green got leftovers at (23,24). Assert the
        informed predictions stay near each player's own evidence: pink within 6
        of (18,9), green within 6 of its only observed land/emergence (23,15).
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_drag_informed_general_prediction_to_enemy_emergence___pbqrasXyY---4--94.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_drag_informed_general_prediction_to_enemy_emergence___pbqrasXyY---4--94.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 94, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=94)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 94
        simHost.queue_player_moves_str(0, '4,23->5,23->5,22->6,22')  # replay moves: andrzejo
        simHost.queue_player_moves_str(1, '1,5->1,6->1,7->2,7->3,7')  # replay moves: KillaK
        simHost.queue_player_moves_str(2, '19,16->18,16->18,15->17,15->17,16')  # replay moves: Undefeatable
        simHost.queue_player_moves_str(3, '15,14->16,14->17,14')  # replay moves: Creesch
        # replaying our real moves is required - 25,8->24,8->24,9 reveals the
        # green tile at (23,15) that triggered the bad turn-95 recompute.
        simHost.queue_player_moves_str(general.player, '24,13->24,14->25,14  25,8->24,8->24,9')  # replay line for Human.exe
        simHost.queue_player_moves_str(5, '17,0->16,0->15,0->15,1->15,2')  # replay moves: carrotopx
        simHost.queue_player_moves_str(6, '3,17->2,17  none  2,17->1,17')  # replay moves: Fear
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        pinkPlayer = 5    # carrotopx - true general (10,7), evidence around x16-22,y4-8
        greenPlayer = 2   # Undefeatable - true general (21,20), only evidence at (23,15)
        placementByTurn = {}

        def capture_ffa_placements() -> None:
            placement = bot.armyTracker.ffa_general_placement
            placementByTurn[playerMap.turn] = dict(
                (p, placement.positions[p]) for p in (pinkPlayer, greenPlayer))

        simHost.run_between_turns(capture_ffa_placements)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertIn(95, placementByTurn, 'expected a turn-95 placement snapshot after the reveal')
        turn95 = placementByTurn[95]
        pinkSeed = turn95[pinkPlayer]
        greenSeed = turn95[greenPlayer]
        self.assertIsNotNone(pinkSeed, 'pink has no predicted general position at turn 95')
        self.assertIsNotNone(greenSeed, 'green has no predicted general position at turn 95')
        self.assertLessEqual(
            playerMap.manhattan_dist(pinkSeed, playerMap.At(18, 9)), 6,
            f'pink seed {pinkSeed} was dragged away from its own land/emergence evidence (18,9 area)')
        self.assertLessEqual(
            playerMap.manhattan_dist(greenSeed, playerMap.At(23, 15)), 6,
            f'green seed {greenSeed} left the region of its only observed evidence (23,15)')

    def test_should_not_swap_ffa_predictions_to_enemy_land(self):
        """
        Regression: replay pbqrasXyY turn 114->115. Fear captures andrzejo and
        green's (Undefeatable, p2) emergence at (23,15) is resolved, but the
        joint prediction landed green at (18,10) - directly under pink's
        (carrotopx, p5) observed land - while pink stayed at (22,15) next to
        GREEN's land: the two predictions were effectively swapped onto each
        other's evidence. Diffuse emergence-matrix deposits (fog-frontier
        incAmount spread, pruning bonuses) in green's matrix out-scored the
        tiles beside its real (23,15) emergence under the old 10*emergenceMap
        scoring. Assert pink stays within 6 of its own evidence (18,9 area) and
        green within 6 of its own emergence (23,15).
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_swap_ffa_predictions_to_enemy_land___pbqrasXyY---4--114.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_swap_ffa_predictions_to_enemy_land___pbqrasXyY---4--114.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 114, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=114)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 114
        simHost.queue_player_moves_str(0, '1,23->2,23')  # replay moves: andrzejo
        simHost.queue_player_moves_str(1, '0,5->0,6->0,7->0,8  5,7->4,7')  # replay moves: KillaK
        simHost.queue_player_moves_str(2, '23,16->23,15  none  24,16->23,16  24,17->23,17')  # replay moves: Undefeatable
        simHost.queue_player_moves_str(3, '22,15->22,16->23,16->23,17')  # replay moves: Creesch
        simHost.queue_player_moves_str(general.player, '25,11->25,10  23,6->23,7->24,7  24,11->24,10')  # replay line for Human.exe
        simHost.queue_player_moves_str(5, '19,5->20,5  none  14,0->15,0->16,0')  # replay moves: carrotopx
        simHost.queue_player_moves_str(6, '2,17->2,18  none  2,23->2,22  2,21->2,22')  # replay moves: Fear
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        pinkPlayer = 5    # carrotopx - true general (10,7), evidence around x16-22,y4-8
        greenPlayer = 2   # Undefeatable - true general (21,20), emergence at (23,15)
        placementByTurn = {}

        def capture_ffa_placements() -> None:
            placement = bot.armyTracker.ffa_general_placement
            placementByTurn[playerMap.turn] = dict(
                (p, placement.positions[p]) for p in (pinkPlayer, greenPlayer))

        simHost.run_between_turns(capture_ffa_placements)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertIn(115, placementByTurn, 'expected a turn-115 placement snapshot after the emergence')
        turn115 = placementByTurn[115]
        pinkSeed = turn115[pinkPlayer]
        greenSeed = turn115[greenPlayer]
        self.assertIsNotNone(pinkSeed, 'pink has no predicted general position at turn 115')
        self.assertIsNotNone(greenSeed, 'green has no predicted general position at turn 115')
        self.assertLessEqual(
            playerMap.manhattan_dist(pinkSeed, playerMap.At(18, 9)), 6,
            f'pink seed {pinkSeed} was dragged away from its own land/emergence evidence (18,9 area)')
        self.assertLessEqual(
            playerMap.manhattan_dist(greenSeed, playerMap.At(23, 15)), 6,
            f'green seed {greenSeed} left the region of its own emergence evidence (23,15)')

    def test_should_flow_fog_land_out_from_predicted_general_location(self):
        """
        Regression: replay 1v_B408Lz turn 72-74. A discovery flood rebuilt the
        enemy fog land while 42 general candidates remained and the enemy only
        had 39 tiles. get_fog_connected_based_on_emergences flooded the genDist
        map from EVERY remaining valid spawn, so maxGenReach - the distance at
        which the flood covers tileCount tiles - collapsed to 0 (42 dist-0
        sources outnumber the 39-tile land) and the only convertible fog tiles
        were the candidates themselves: 39 scattered single-tile 'a1' marks on
        nearly every valid general position across three disconnected clusters.
        The bot's pick is (13,10) - speculative fog land must flow OUT from that
        prediction, not smear a tile onto every still-legal spawn. Assert the
        fill grows the blob around (13,10) (non-candidate undiscovered neighbors
        get converted) and that the distant bottom-left / bottom-right candidate
        clusters stay neutral.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_fog_land_out_from_predicted_general_location___1v_B408Lz---1--74.txtmap'
        trueMapFile = 'GameContinuationEntries/should_flow_fog_land_out_from_predicted_general_location___1v_B408Lz---1--74.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 74 (the enemy really did own the
        # bottom-left cluster and walked (4,18)->(16,12) into view - kept for
        # reference; left AFK here so the fog state stays purely prediction-driven)
        # simHost.queue_player_moves_str(0, '5,17->6,17  4,18->4,19->5,19->6,19->6,18->6,17->7,17->8,17->9,17->9,16->10,16->10,15->10,14->10,13->11,13->11,12->12,12->13,12->13,11->13,10->14,10->15,10->16,10->16,11->16,12')  # replay moves: imp25
        # simHost.queue_player_moves_str(general.player, '0,1->1,1  3,1->4,1->4,2->4,3->5,3->6,3->7,3->8,3->8,2  1,0->1,1->1,2->1,3->1,4->2,4->2,5->2,6->2,7->2,8->2,9->2,10->2,11->2,12->2,13->3,13->3,14')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.assertEqual((13, 10), (bot.targetPlayerExpectedGeneralLocation.x, bot.targetPlayerExpectedGeneralLocation.y))

        self.begin_capturing_logging()
        # the first sim turn triggers the full fog-land rebuild (len(tiles)==0 on
        # the imported enemy) - the same path that produced the t72 scatter live.
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        # undiscovered NON-candidate tiles beside the predicted general (13,10):
        # the outward flow must convert these, not just the candidates.
        for x, y in [(13, 12), (12, 12), (11, 12), (14, 13), (13, 14), (16, 11), (17, 10), (10, 13)]:
            self.assertOwned(
                enemyGeneral.player, playerMap.GetTile(x, y),
                f'({x},{y}) is undiscovered land beside predicted gen (13,10) - the fog blob must flow through it')

        # valid-spawn candidates in the distant clusters: they cannot ALL be the
        # enemy spawn, so smearing land over each of them is incoherent. None may
        # be painted when the fill flows out from (13,10). ((3,16)/(4,18) and the
        # (3,13)/(6,12)/(7,13)/(7,14) candidates survive separately: they are
        # army-tracked emergence tiles exempt from the temp reset, not flow-fill.)
        farClusterCandidates = [
            (0, 17), (1, 17), (2, 17), (0, 18), (1, 18), (0, 19),
            (1, 21), (2, 22),
            (15, 21), (16, 20), (17, 21), (18, 20), (18, 21),
            (15, 22), (16, 22), (17, 22),
            (18, 15), (18, 17), (1, 16),
        ]
        for x, y in farClusterCandidates:
            self.assertOwned(
                -1, playerMap.GetTile(x, y),
                f'valid-spawn candidate ({x},{y}) far from predicted gen (13,10) must not be painted enemy land')

    def test_should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left___kJ8A40DYd---5--345.txtmap'
        trueMapFile = 'GameContinuationEntries/should_flood_wallbroken_agds_land_bottom_left_not_paint_top_left___kJ8A40DYd---5--345.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 345, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=345)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 345
        simHost.queue_player_moves_str(3, '3,7->4,7->4,6->5,6->5,5')  # replay moves: agds
        # simHost.queue_player_moves_str(general.player, '11,20->11,19  10,2->10,3  8,5->8,6  10,3->10,4')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # This fixture predates serialization of the tracker's initial-expansion
        # observations. In the live game teal (agds, p3) first reached cityCount=2
        # (one real city plus the general) on turn 133 while owning 43 tiles.
        bot.armyTracker.initial_expansion_tile_counts[3] = 43
        bot.armyTracker.initial_expansion_tile_count_turns[3] = 133

        tealFogTileCounts: list[tuple[int, int, int]] = []
        tealConnectivityStates: list[tuple[int, set[tuple[int, int]], list[tuple[int, int]]]] = []

        def record_teal_fog_tile_count() -> None:
            turn = simHost.sim.turn
            if len(tealFogTileCounts) > 0 and tealFogTileCounts[-1][0] == turn:
                return
            tealFogTileCounts.append((
                turn,
                len(playerMap.players[enemyGeneral.player].tiles),
                playerMap.players[enemyGeneral.player].tileCount))

            connectedTiles = bot.armyTracker.connectedByPlayer[enemyGeneral.player]
            connectedFogCities = {
                (tile.x, tile.y)
                for tile in connectedTiles
                if tile.player == enemyGeneral.player and tile.isTempFogPrediction and tile.isCity}
            unownedConnectedTiles = sorted(
                (tile.x, tile.y)
                for tile in connectedTiles
                if not tile.visible and tile.player != enemyGeneral.player)
            tealConnectivityStates.append((turn, connectedFogCities, unownedConnectedTiles))

        simHost.run_between_turns(record_teal_fog_tile_count)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreaterEqual(len(tealFogTileCounts), 2, 'should have recorded the predicted teal tile count after both replayed turns')
        for turn, predictedCount, scoreboardCount in tealFogTileCounts[-2:]:
            self.assertEqual(
                scoreboardCount,
                predictedCount,
                f'turn {turn}: teal fog prediction vanished or drifted; predicted tiles must be repopulated to match the visible scoreboard tile count')

        # The wall-break city hypothesis is part of the connected evidence tree. Once the turn-346
        # emergence has established that crossing, turn 347 must not move it elsewhere or leave the
        # connector painted only halfway: every hidden connector tile has to be materialized as teal.
        self.assertGreaterEqual(len(tealConnectivityStates), 2, 'should have recorded connected fog state after both replayed turns')
        connectivityAfterFirstMove = tealConnectivityStates[-2]
        connectivityAfterSecondMove = tealConnectivityStates[-1]
        self.assertEqual(346, connectivityAfterFirstMove[0])
        self.assertEqual(347, connectivityAfterSecondMove[0])
        self.assertGreater(
            len(connectivityAfterFirstMove[1]), 0,
            'turn 346 should infer at least one connected wall-break fog city')
        firstMoveWallbreakCity = min(
            connectivityAfterFirstMove[1],
            key=lambda xy: (abs(xy[0] - 3) + abs(xy[1] - 7), xy[0], xy[1]))
        self.assertIn(
            firstMoveWallbreakCity, connectivityAfterSecondMove[1],
            'turn 347 must retain the emergence-adjacent wall-break city calculated on turn 346')
        self.assertEqual(
            [], connectivityAfterFirstMove[2],
            'turn 346 connected fog evidence must be fully materialized as teal land through the wall break')
        self.assertEqual(
            [], connectivityAfterSecondMove[2],
            'turn 347 connected fog evidence must remain fully materialized as teal land through the wall break')

        # The upper-left fog tiles are cut off from agds's observed emergence by
        # known mountains/visible neutral territory; they cannot explain a
        # 107-tile player and must stay neutral instead of being painted as a
        # convenient local smear.
        for x, y in [(4, 1), (3, 4)]:
            self.assertOwned(
                -1, playerMap.GetTile(x, y),
                f'({x},{y}) cannot be agds land from the visible upper-left emergence')

        # agds has 107 tiles but only roughly 25 tiles fit in the visible
        # upper-left pocket. The wall break is therefore certain, and the fog
        # fill must flood the large bottom-left land mass rather than stopping
        # at the pocket boundary.
        for x, y in [(4, 15), (4, 17), (6, 16)]:
            self.assertOwned(
                enemyGeneral.player, playerMap.GetTile(x, y),
                f'({x},{y}) should be predicted agds land beyond the wall break')

    def test_should_unconvert_excess_fog_city_when_visible_city_accounts_for_city_count(self):
        # Same green (reetrre, p2) position as
        # Tests/test_CityContestation.py::CityContestationTests.test_should_capture_and_contest_city_3_17_when_winning.
        # Green's scoreboard cityCount is 2: their general plus ONE real city.
        # The real city at (3,17) is visible, so the hidden converted city at
        # (8,19) is an impossible second real city and must be un-converted.
        mapFile = 'GameContinuationEntries/should_capture_and_contest_city_3_17_when_winning___X3Xn0OPgU---6--88.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_and_contest_city_3_17_when_winning___X3Xn0OPgU---6--88.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 88, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        greenPlayer = 2
        greenPlayerObj = playerMap.players[greenPlayer]
        visibleCity = playerMap.GetTile(3, 17)
        excessFogCity = playerMap.GetTile(8, 19)

        self.assertEqual(2, greenPlayerObj.cityCount)
        self.assertEqual(greenPlayer, visibleCity.player)
        self.assertTrue(visibleCity.visible)
        self.assertTrue(visibleCity.discovered)
        self.assertTrue(visibleCity.isCity)
        # The continuation file serializes this exact stale conversion, but the simulator
        # vision importer does not rebuild player.cities for hidden tiles. Re-apply the
        # same conversion deterministically after import so this exercises the live
        # production bookkeeping state (one visible real city plus one hidden conversion).
        if excessFogCity in greenPlayerObj.cities:
            greenPlayerObj.cities.remove(excessFogCity)
        bot.armyTracker.convert_fog_city_to_player_owned(excessFogCity, greenPlayer)

        self.assertEqual(greenPlayer, excessFogCity.player)
        self.assertTrue(excessFogCity.isCity)
        self.assertFalse(excessFogCity.discovered)
        self.assertEqual(2, len(greenPlayerObj.cities))

        bot.armyTracker.rescan_city_information()

        self.assertEqual(-1, excessFogCity.player, 'the impossible extra fog city must be un-converted back to unknown terrain')
        self.assertFalse(excessFogCity.isCity, 'the impossible extra fog city must not remain marked as a city')
        self.assertFalse(excessFogCity.isTempFogPrediction, 'the impossible extra fog city must not remain a temp fog prediction')
        self.assertNotIn(excessFogCity, greenPlayerObj.cities)
        self.assertEqual(greenPlayer, visibleCity.player, 'the visible real city must remain owned by green')
        self.assertTrue(visibleCity.isCity, 'the visible real city must remain a city')

    def test_should_not_bleed_fog_land_through_mountains_or_churn(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_bleed_fog_land_through_mountains_or_churn___6MUtL8Xax---5--250.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_bleed_fog_land_through_mountains_or_churn___6MUtL8Xax---5--250.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 250, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=250)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 6 turns after turn 250
        simHost.queue_player_moves_str(0, '17,9->18,9->19,9->20,9->20,10->20,11->21,11')  # replay moves: even ledges
        simHost.queue_player_moves_str(1, 'none  none  8,28->9,28->9,29->9,30->10,30')  # replay moves: Moonlase
        simHost.queue_player_moves_str(2, 'none  11,28->11,29->11,30->12,30->12,29->13,29')  # replay moves: Concubinary
        simHost.queue_player_moves_str(3, '16,3->15,3->14,3->14,2  none  14,2->13,2->12,2')  # replay moves: cmdtu
        simHost.queue_player_moves_str(4, '4,27->4,26->5,26->6,26->7,26->8,26->9,26')  # replay moves: Aleph2033
        # simHost.queue_player_moves_str(general.player, '10,2->11,2  16,6->17,6->18,6->18,7->18,8  16,2->17,2')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # the simulator vision importer copies hidden tile ownership onto the grid but does not
        # rebuild player.tiles/player.cities the way live MapBase.update does every turn, which
        # leaves grid-owned temp fog predictions orphaned outside the collections that fog-land
        # maintenance iterates (making them immune to rebuild keep-filters and branching the
        # prediction update into full-rebuild instead of the live incremental path). Rebuild the
        # collections here so this test exercises the exact live bookkeeping state.
        for rebuildPlayer in playerMap.players:
            if rebuildPlayer is not None:
                rebuildPlayer.cities = []
                rebuildPlayer.tiles = []
        for rebuildTile in playerMap.get_all_tiles():
            if rebuildTile.player == -1:
                continue
            rebuildOwner = playerMap.players[rebuildTile.player]
            rebuildOwner.tiles.append(rebuildTile)
            if rebuildTile.isCity:
                rebuildOwner.cities.append(rebuildTile)

        tealPlayer = 1
        pocketA = playerMap.GetTile(12, 6)
        pocketB = playerMap.GetTile(13, 6)

        # the fixture reproduces the bleed: both tiles sit inside a mountain pocket sealed off
        # from every possible teal anchor by undiscovered obstacles and visible neutral land,
        # yet they start the continuation as teal temp fog predictions.
        self.assertEqual(tealPlayer, pocketA.player, 'fixture should reproduce the bled prediction at 12,6')
        self.assertEqual(tealPlayer, pocketB.player, 'fixture should reproduce the bled prediction at 13,6')
        self.assertTrue(pocketA.isTempFogPrediction)
        self.assertTrue(pocketB.isTempFogPrediction)

        fogTilesByTurn: typing.List[typing.Set[typing.Tuple[int, int]]] = []

        def capture_turn_state():
            tiles = set()
            for t in playerMap.get_all_tiles():
                if t.player == tealPlayer and not t.visible and t.isTempFogPrediction:
                    tiles.add((t.x, t.y))
            fogTilesByTurn.append(tiles)

        simHost.run_between_turns(capture_turn_state)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreaterEqual(len(fogTilesByTurn), 2, 'per-turn capture should have run')

        # the pocket tiles must be un-predicted on the first maintenance pass and must never
        # come back: no wall-break emergence evidence exists for teal anywhere near this pocket.
        for turnIdx, fogTiles in enumerate(fogTilesByTurn):
            self.assertNotIn((12, 6), fogTiles, f'12,6 re-bled into the mountain pocket on capture index {turnIdx}')
            self.assertNotIn((13, 6), fogTiles, f'13,6 re-bled into the mountain pocket on capture index {turnIdx}')

        self.assertEqual(-1, pocketA.player, 'the walled-off pocket tile must be un-predicted back to unknown terrain')
        self.assertEqual(-1, pocketB.player, 'the walled-off pocket tile must be un-predicted back to unknown terrain')
        self.assertFalse(pocketA.isTempFogPrediction)
        self.assertFalse(pocketB.isTempFogPrediction)

        # stability: once the stale predictions are pruned and the fill tops up at reachable
        # borders, teal's fog land must stop relocating wholesale. Nothing about teal is ever
        # discovered in these turns, so no more than a couple border tiles may change per turn.
        for turnIdx in range(1, len(fogTilesByTurn)):
            removed = fogTilesByTurn[turnIdx - 1] - fogTilesByTurn[turnIdx]
            added = fogTilesByTurn[turnIdx] - fogTilesByTurn[turnIdx - 1]
            self.assertLessEqual(len(removed), 2, f'teal fog land churned off {sorted(removed)} between capture {turnIdx - 1} and {turnIdx} with no new information')
            self.assertLessEqual(len(added), 3, f'teal fog land teleported in {sorted(added)} between capture {turnIdx - 1} and {turnIdx} with no new information')


    def test_should_connect_large_emergence_back_into_fog_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_connect_large_emergence_back_into_fog_land___GnlW13wvp---0--194.txtmap'
        trueMapFile = 'GameContinuationEntries/should_connect_large_emergence_back_into_fog_land___GnlW13wvp---0--194.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 194, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=194)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 1 turns after turn 194
        # simHost.queue_player_moves_str(general.player, '3,20->4,20')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '5,7->5,8')  # replay moves: CMO2026
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertIsNone(winner)
        self.assertNoFriendliesKilled(map, general)

        # The visible emergence tile itself is hard ownership/connectivity evidence even when
        # existing fog armies fully explain the emerged value. The speculative source-path tiles
        # are only one possible route out of the fog, though: they must remain ordinary movable
        # fog-fill predictions rather than becoming permanent connector evidence.
        emergenceTile = playerMap.GetTile(5, 8)
        connectedTiles = bot.armyTracker.connectedByPlayer[enemyGeneral.player]
        self.assertIn(emergenceTile, connectedTiles, 'the visible emergence tile should anchor enemy fog connectivity')
        self.assertTrue(
            any(adj in connectedTiles for adj in emergenceTile.movable),
            'the visible emergence tile should be connected into the enemy fog land set through at least one adjacent tile')

        speculativeSourcePathTiles = [(6, 8), (7, 8), (8, 8), (9, 8)]
        connectorEvidence = bot.armyTracker.discovered_enemy_land_connector_tiles[enemyGeneral.player]
        for x, y in speculativeSourcePathTiles:
            self.assertNotIn(
                playerMap.GetTile(x, y),
                connectorEvidence,
                f'({x},{y}) is only a speculative source-path tile and must not become connector evidence')

        emergedArmy = bot.armyTracker.armies.get(emergenceTile)
        self.assertIsNotNone(emergedArmy, 'the resolved emergence should still track the army that emerged at 5,8')
        self.assertIsNotNone(emergedArmy.path, 'the resolved emergence should retain the fog source path it used')
        sourcePathCoords = {(tile.x, tile.y) for tile in emergedArmy.path.tileList}
        for x, y in speculativeSourcePathTiles:
            self.assertIn((x, y), sourcePathCoords, f'({x},{y}) should be on the resolved fog source path')

        for tile in emergedArmy.path.tileList:
            if tile.visible:
                continue
            self.assertEqual(enemyGeneral.player, tile.player, f'{tile} should remain enemy fog land as a trailing tile behind the emergence')
            self.assertEqual(1, tile.army, f'{tile} should remain a trailing 1 behind the emergence, not be reassigned filler value {tile.army}')
            self.assertTrue(tile.isTempFogPrediction, f'{tile} should remain a movable temp prediction rather than permanent evidence')

        reusedSourcePathTiles = [
            tile
            for tile in emergedArmy.path.tileList
            if not tile.visible and tile in connectedTiles]
        self.assertGreaterEqual(
            len(reusedSourcePathTiles),
            3,
            'the reconnection should reuse the existing trailing-1 emergence path instead of inventing an unrelated corridor')

        self.assertEqual(
            playerMap.players[enemyGeneral.player].tileCount,
            len(playerMap.players[enemyGeneral.player].tiles),
            'the fog rebuild should move edge tiles onto the connector line, not lose or gain predicted tiles')

    def test_should_not_create_multiple_ones_on_bonus_turn_after_fog_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_create_multiple_ones_on_bonus_turn_after_fog_move___g4QnKIMjf---0--199.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_create_multiple_ones_on_bonus_turn_after_fog_move___g4QnKIMjf---0--199.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 199, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=199)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 1 turns after turn 199
        simHost.queue_player_moves_str(general.player, '13,5->12,5')  # replay line for Human.exe
        simHost.queue_player_moves_str(1, '6,12->5,12')  # replay moves: zzd_bot release
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(playerMap.is_army_bonus_turn)
        possibleDestinations = [playerMap.GetTile(5, 12), playerMap.GetTile(6, 13)]
        claimedDestinations = [tile for tile in possibleDestinations if tile.player == enemyGeneral.player]
        self.assertLessEqual(
            len(claimedDestinations),
            1,
            f'6,12 could only move to one hidden destination, not both: {claimedDestinations}')
        self.assertEqual(
            1,
            len(claimedDestinations),
            'the tracked fog move should still materialize exactly one destination hypothesis')
        self.assertEqual(
            2,
            claimedDestinations[0].army,
            f'the destination hypothesis should include the army-bonus increment, not remain a 1: {claimedDestinations[0]}')

        trackedDestinations = [
            bot.armyTracker.armies.get(tile)
            for tile in possibleDestinations]
        self.assertNotIn(None, trackedDestinations, 'both mutually-exclusive destinations should remain internal tracker hypotheses')
        for trackedDestination in trackedDestinations:
            self.assertIn(trackedDestinations[0], trackedDestination.entangledArmies + [trackedDestination])
        self.assertEqual(
            1,
            len([army for army in trackedDestinations if army.claimsFogTile]),
            'exactly one entangled destination hypothesis should materialize as enemy fog land')

        hiddenOnes = [
            tile for tile in playerMap.players[enemyGeneral.player].tiles
            if not tile.visible and tile.army == 1]
        self.assertEqual(
            [],
            hiddenOnes,
            'enemy fog land cannot contain 1-value tiles immediately after the army-bonus increment')

        self.assertEqual(
            playerMap.players[enemyGeneral.player].tileCount,
            len(playerMap.players[enemyGeneral.player].tiles),
            'the fog rebuild should keep the predicted enemy tile count matched to the scoreboard')
