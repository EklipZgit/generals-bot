from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase


class LoopDetectorTests(TestBase):
    """Continuation regressions for loop analysis during move selection."""

    def test_should_not_throw_when_fog_obstacle_returns(self) -> None:
        """City loop analysis must survive the fog update after the general reveal."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_throw_when_fog_obstacle_returns___h6ZmmF-nn---1--426.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_throw_when_fog_obstacle_returns___h6ZmmF-nn---1--426.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 426, fill_out_tiles=True)
        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=426)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 2 turns after turn 426
        simHost.queue_player_moves_str(enemyGeneral.player, '9,1->9,0  16,9->17,9')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '11,0->10,0  3,10->3,9')  # replay line for Human.exe
        self.get_debug_render_bot(simHost, general.player)

        # Fog cleanup need not open 7,2 in every replay. The fixed sequence is covered by
        # UnitTests.test_LoopDetector.LoopDetectorUnitTests.test_should_not_throw_when_fog_obstacle_returns.
        # The simulator rethrows analyzer errors, including on its final turn refresh.
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertEqual(428, simHost.sim.turn)
        self.assertNoFriendliesKilled(map, general)
