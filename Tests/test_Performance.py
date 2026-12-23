import time

from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase


class PerformanceTests(TestBase):
    __slots__ = ()

    def test_should_pick_turn_150_move_within_budget(self):
        mapFile = 'GameContinuationEntries/should_pick_turn_150_move_within_budget_continuous___DejMZvwMr---2--149.txtmap'
        trueMapFile = 'GameContinuationEntries/should_pick_turn_150_move_within_budget_continuous___DejMZvwMr---2--149.truemap.txtmap'

        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 149, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=149)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # Opponent replay moves keep the continuous turn-150 board identical to the live game.
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'boeg'), '2,26->0,26')  # replay moves: boeg
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'ivodan'), '19,15->19,16->20,16')  # replay moves: ivodan
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'Picasso'), '7,2->5,2')  # replay moves: Picasso
        simHost.queue_player_moves_str(self.get_player_index_by_name(map, 'NorthStarALT'), '30,22->28,22')  # replay moves: NorthStarALT
        bot = self.get_debug_render_bot(simHost, general.player)
        # This is a production-latency test, not an island-invariant test: unittest mode otherwise
        # enables verbose island logging and structural debug verification that production does not run.
        bot.tileIslandBuilder.log_debug = False
        bot.tileIslandBuilder.use_debug_asserts = False

        self.begin_capturing_logging()
        # Resume at turn 149 and let the bot play that turn normally so turn 150 measures a
        # continuous midgame decision path (warm caches and correct incremental tile deltas), not a
        # cache-cold txtmap reconstruction. Exact move expectations intentionally live in behavioral
        # replay tests; this test owns latency only.
        simHost.setup_and_get_moves(run_real_time=False, turn_time=0.25)
        turn149Move = simHost.sim.moves[general.player]
        self.assertIsNotNone(turn149Move)
        simHost.sim.execute_turn(dont_require_all_players_to_move=True)
        self.assertEqual(150, simHost.sim.turn)

        start = time.perf_counter()
        simHost.setup_and_get_moves(run_real_time=False, turn_time=0.25)
        duration = time.perf_counter() - start

        move = simHost.sim.moves[general.player]
        self.assertIsNotNone(move)

        timings = '\r\n'.join(bot.perf_timer.current_move.get_events_organized_longest_to_shortest(40))
        self.assertLess(duration, 0.300, f'turn 150 move selection took {duration:.4f}s; timings:\r\n{timings}')
