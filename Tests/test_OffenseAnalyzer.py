from BotModules.BotExpansionOps import BotExpansionOps
from Behavior.OffenseAnalyzer import OffensiveThreatOptionInfo
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase


class OffenseAnalyzerTests(TestBase):
    """Continuation scenarios for offensive army evasion."""

    def test_should_abuse_loop_for_offense_evasion(self) -> None:
        """Resume the recorded position for manual evasion experiments."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.txtmap'
        trueMapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.truemap.txtmap'

        #TODO if this test starts failing when we eventually add slightly randomized adversarial movement to prevent players from blind countering us, we'll need to force the RNG for this test.
        #  presumably here some like 10-20% of the time we actually move left if we notice the enemy doesn't wait in these positions, or something.

        for (expectKill, expectDamage, turns, enPath, frProof, assertOwnedTileXy) in [
            # (False, True, 11,  # what if we split high and dodge, can we kill?  No.
            #     '4,12->4,11->4,15->8,15->8,10',
            #     '5,11->6,11->6,12z->6,15  6,11->2,11->2,15->3,15->3,16'),
            # (False, True, 11,  # what if we split low and dodge, can we kill?  No.
            #     '4,12->4,11->4,15->8,15->8,10',
            #     '5,11->6,11->6,14->6,15z->7,15  6,14->4,14->4,15->3,15->3,16  7,15->8,15->8,10'),
            (False, False, 7,  # if he goes right, we have to run around and that's all we can do (SHORT FOR GOOD ASSERT)
                '4,12->6,12->6,11z  6,12->6,14  6,11->8,11->8,15',
                '5,11->8,11->8,15', (8, 15)),
            (False, False, 12,  # if he goes right, we have to run around and that's all we can do
                '4,12->6,12->6,11z  6,12->6,14  6,11->8,11->8,15',
                '5,11->8,11->8,15->7,15z  8,15->8,16z  8,15->9,15  8,16->8,17', None),
            (False, True, 12,  # if he lets us run around we can barely kill here, but if he plays the exact moves necessary to defend, we can still keep the pressure up and force delay his attack on us to where we don't die and end up WAY ahead. It turns out this still gets us WAY THE FUCK ahead so actually jk it is correct play to do this I guess. You can crank up the turn number to see the whole thing play out but the actual test just runs for the 12 turns to round end to assert we ended up ahead.
                'none  4,12->5,12->5,11->5,10->6,10  0,14->2,14->2,15->3,15->3,16  6,10->6,8  3,17->3,16  2,14->2,15->3,15  6,8->6,5  2,18->3,18  4,18->3,18->3,16  6,5->6,0->7,0',
                '5,11->8,11->8,14->5,14->5,15->3,15->3,16', None),
            (True, False, 10,  # if he goes up, suddenly we are in a position to go beeline straight down and now he DEFINITELY has to defend or die.
                '4,12->4,11->5,11->5,10->6,10->6,0->7,0',
                '5,11->6,11->6,14->4,14->4,15->3,15->3,16', None),  # this is correct play if he doesn't defend
            (False, True, 12,  # if he goes up, he should defend, and we should then run away capturing tiles for damage.
                '4,12->4,11->4,15->8,15->8,10',
                '5,11->6,11->6,15->8,15->8,10', None),  # fucking wreck him
        ]:
            with self.subTest(turns=turns, expectKill=expectKill, enPath=enPath):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 188, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=188)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                # replay moves for the 20 turns after turn 188
                # simHost.queue_player_moves_str(general.player, '5,11->5,12  none  2,6->3,6  2,0->1,0  5,4->5,5->4,5->4,6  3,6->3,7  4,6->4,7->4,8  none  11,0->12,0  12,1->12,0->11,0  10,2->11,2  11,4->11,5  11,2->11,1->11,0  11,3->12,3  11,0->10,0')  # replay line for Human.exe

                # proof
                # simHost.queue_player_moves_str(general.player, '5,11->8,11->8,15->3,15->3,16')
                # simHost.queue_player_moves_str(general.player, '5,11->8,11->8,14->5,14->5,15->3,15->3,16')
                # simHost.queue_player_moves_str(1, 'none  4,12->5,12->5,11->5,10->6,10  5,13->6,13->6,12  6,10->6,9->6,8->5,8->4,8->4,7  none  0,14->1,14->2,14  1,12->2,12  4,11->3,11->2,11  4,10->3,10->2,10')  # replay moves: =xljf=
                simHost.queue_player_moves_str(1, enPath)
                # proof, but these are the moves we should be asserting get played roughly.
                # simHost.queue_player_moves_str(general.player, frProof)

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
                self.assertNoFriendliesKilled(map, general)

                if expectKill:
                    self.assertEqual(bot.player.index, winner)

                self.assertTileDifferentialGreaterThan(8, simHost, 'should be able to abuse here.')
                if expectDamage:
                    self.assertTileDifferentialGreaterThan(12, simHost, 'should be able to abuse heavily here.')

                if assertOwnedTileXy is not None:
                    x, y = assertOwnedTileXy
                    self.assertOwnedXY(x, y)

    def test_should_open_evasion_instead_of_diving_through_blocker(self) -> None:
        """The live bot should play the safe loop opening without queued proof moves."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.txtmap'
        trueMapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 188, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=188)
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'none')
        bot = self.get_debug_render_bot(simHost, general.player)
        simHost.set_move_assertions([(map.GetTile(5, 11), map.GetTile(6, 11))])
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)

        # turns=1 still sims the t188 and t189 bot moves; the overlay ends up being the
        # exact analysis that generated t189's selected offense option (source stack now
        # sits on 6,11 after the t188 hop), which is the intended provenance behavior.
        overlay = bot.viewInfo.offense_analysis
        self.assertIsNotNone(overlay)
        self.assertEqual(overlay.friendly_sources, (bot._map.At(6, 11),))
        self.assertEqual(overlay.enemy_sources, (bot._map.At(4, 12),))
        self.assertIn(bot._map.At(5, 12), overlay.contested_tiles)
        self.assertEqual(overlay.team_by_tile[bot._map.At(8, 11)], bot._map.friendly_team)

    def test_should_abuse_loop_against_wait_dive_and_defend(self) -> None:
        """Run the required proof scenarios without scripting friendly moves."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.txtmap'
        trueMapFile = 'GameContinuationEntries/offense_evasion_turn_188___kdtPWfeUM---0--188.truemap.txtmap'
        for case, turns, expectKill, minimumTiles, enPath in (
            (1, 12, False, 12, 'none  4,12->5,12->5,11->5,10->6,10  0,14->2,14->2,15->3,15->3,16  6,10->6,8  3,17->3,16  2,14->2,15->3,15  6,8->6,5  2,18->3,18  4,18->3,18->3,16  6,5->6,0->7,0'),
            (3, 10, True, 5, '4,12->4,11->5,11->5,10->6,10->6,0->7,0'),
            (4, 12, False, 12, '4,12->4,11->4,15->8,15->8,10'),
        ):
            with self.subTest(case=case):
                map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 188, fill_out_tiles=True)
                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=188)
                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                simHost.queue_player_moves_str(enemyGeneral.player, enPath)
                self.get_debug_render_bot(simHost, general.player)
                simHost.set_move_assertions([(map.GetTile(5, 11), map.GetTile(6, 11))])
                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
                self.assertNoFriendliesKilled(map, general)
                if expectKill:
                    self.assertEqual(general.player, winner)
                self.assertTileDifferentialGreaterThan(minimumTiles, simHost)

    def test_should_offer_general_scout_options_from_large_enemy_salient(self) -> None:
        """A real board: a ~183 army inside enemy territory offers hidden-general scout routes.

        GameContinuationEntries/should_dive_with_wrp_instead_of_cyclic_pcst___7yZ8kJv8e---0--796
        at t796: the bot holds a 183-stack at (18,13) in enemy-classified territory while the
        enemy general is still an unknown hypothesis among the valid general positions.
        The scout options must come from the real _get_offensive_scout_options path and only
        ever reveal still-hidden, non-obstacle candidates - never known or eliminated tiles.
        """
        mapFile = 'GameContinuationEntries/should_dive_with_wrp_instead_of_cyclic_pcst___7yZ8kJv8e---0--796.txtmap'
        trueMapFile = 'GameContinuationEntries/should_dive_with_wrp_instead_of_cyclic_pcst___7yZ8kJv8e---0--796.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 796, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=796)
        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'none')
        bot = self.get_debug_render_bot(simHost, general.player)
        # Natural per-turn prep (same calls select_move makes before checking moves);
        # perform_move_prep is what populates largePlayerTiles via the board scan.
        bot.init_turn()
        bot.perform_move_prep()

        self.assertTrue(bot.largePlayerTiles)
        # The primary enemy's general is still an unconfirmed hypothesis in the bot's view.
        self.assertIsNone(bot._map.players[bot.targetPlayer].general)

        remainingCycleTurns = bot.timings.cycleTurns - bot.timings.get_turn_in_cycle(bot._map.turn)
        options = BotExpansionOps._get_offensive_scout_options(bot, set(), remainingCycleTurns)
        self.assertGreater(len(options), 0)
        self.assertIs(options[0].analysis_overlay, bot.viewInfo.offense_analysis)
        # Scout options may target any enemy territory owner; every revealed tile must be
        # a still-hidden, non-obstacle general hypothesis for whichever player it belongs to.
        hiddenCandidates = set()
        for playerIndex in range(len(map.players)):
            if playerIndex == general.player:
                continue
            hiddenCandidates.update(
                tile for tile in bot.armyTracker.valid_general_positions_by_player[playerIndex]
                if not tile.discovered and not tile.visible and not tile.isObstacle)
        self.assertGreaterEqual(len(hiddenCandidates), 2)
        largeTileSet = set(bot.largePlayerTiles)
        for option in options:
            self.assertIsInstance(option, OffensiveThreatOptionInfo)
            self.assertTrue(option.scout_reveals)
            self.assertTrue(option.scout_reveals <= hiddenCandidates)
            # Information is priced once per distinct candidate on top of whatever
            # the route actually captures (has_kill_threat=False => no damage term).
            self.assertAlmostEqual(
                option.econValue,
                option.raw_capture_econ_value + len(option.scout_reveals),
                places=5)
            firstMove = option.get_first_move()
            self.assertIn(firstMove.source, largeTileSet)

        # Real-solver smoke: negate every tile outside the scout pocket so the flow
        # expander has nothing better to offer, then let the genuine knapsack pick.
        # The scout options are regenerated inside build_expansion_plan from the same
        # negatives, and their own corridor tiles stay un-negated so the routes survive.
        bestOption = max(options, key=lambda option: (option.econValue / option.length, option.econValue))
        scoutPocket = set()
        for option in options:
            scoutPocket.update(option.path.tileSet)
            scoutPocket.add(option.path.start.tile)
        scoutNegatives = set(bot._map.tiles_by_index) - scoutPocket
        plan = BotExpansionOps.build_expansion_plan(
            bot,
            timeLimit=2.0,
            expansionNegatives=scoutNegatives,
            pathColor=(50, 30, 255),
            overrideTurns=bestOption.length)
        self.assertIsInstance(plan.selected_option, OffensiveThreatOptionInfo)
        self.assertTrue(plan.selected_option.scout_reveals)
        self.assertEqual(plan.selected_option.scout_reveals, bestOption.scout_reveals)
        # Scouts compete by value only - they must never take the intercept promotion.
        self.assertFalse(plan.includes_intercept)
        self.assertIs(plan.selected_option.get_first_move().analysis_overlay, bot.viewInfo.offense_analysis)

        # Control: negating the scout source as well must leave no scout route from it.
        sourceBlockedNegatives = scoutNegatives | {bestOption.path.start.tile}
        blockedPlan = BotExpansionOps.build_expansion_plan(
            bot,
            timeLimit=2.0,
            expansionNegatives=sourceBlockedNegatives,
            pathColor=(50, 30, 255),
            overrideTurns=bestOption.length)
        self.assertFalse(any(
            isinstance(option, OffensiveThreatOptionInfo)
            and option.scout_reveals
            and option.path.start.tile == bestOption.path.start.tile
            for option in blockedPlan.all_paths))
