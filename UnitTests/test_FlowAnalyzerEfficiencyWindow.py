import typing

from Algorithms.TileIslandBuilder import TileIslandBuilder
from Behavior.FlowAnalyzer import FlowAnalyzer
from BotModules.BotRendering import BotRendering
from Models.Move import Move
from PerformanceTimer import PerformanceTimer
from Sim.GameSimulator import GameSimulatorHost
from Sim.TextMapLoader import TextMapLoader
from TestBase import TestBase
from base.client.map import MapBase


class FlowAnalyzerEfficiencyWindowTests(TestBase):
    """Pure serialization/aggregation coverage for the rolling gather-efficiency window."""

    @staticmethod
    def _build_map_text() -> str:
        rows = (
            'A......',
            '.......',
            '.......',
            '.......',
            '.......',
            '.......',
            '......B')
        tileTextByCell = {
            '.': '   ',
            'A': 'aG1',
            'B': 'bG1',
        }
        border = '|  ' * len(rows[0])
        mapRows = [''.join(tileTextByCell[cell] for cell in row) for row in rows]
        return '\n'.join((border, *mapRows, border, 'aTiles=1', 'bTiles=1'))

    def _load_bot_on_open_map(self, turn: int) -> typing.Tuple[MapBase, object]:
        gameMap, _ = self.load_map_and_general_from_string(
            self._build_map_text(),
            turn=turn,
            player_index=0,
            respect_undiscovered=True)
        simHost = GameSimulatorHost(
            gameMap,
            player_with_viewer=gameMap.player_index,
            playerMapVision=gameMap,
            botInitOnly=True)
        bot = self.get_debug_render_bot(simHost, gameMap.player_index)
        return gameMap, bot

    def _build_analyzer(self, gameMap: MapBase) -> FlowAnalyzer:
        tile_island_builder = TileIslandBuilder(gameMap, None)
        tile_island_builder.log_debug = False
        tile_island_builder.use_debug_asserts = False
        return FlowAnalyzer(gameMap, tile_island_builder, PerformanceTimer())

    @staticmethod
    def _friendly_move(gameMap: MapBase, source_xy: tuple[int, int], dest_xy: tuple[int, int], source_army: int) -> Move:
        source = gameMap.GetTile(*source_xy)
        dest = gameMap.GetTile(*dest_xy)
        source.player = gameMap.player_index
        dest.player = gameMap.player_index
        source.army = source_army
        return Move(source, dest)

    def test_update_stores_per_turn_sum_and_count(self):
        gameMap, _ = self._load_bot_on_open_map(turn=1)
        analyzer = self._build_analyzer(gameMap)
        move5 = self._friendly_move(gameMap, (1, 0), (2, 0), 5)
        move3 = self._friendly_move(gameMap, (2, 0), (3, 0), 3)

        analyzer.update_efficiency_cutoff({295: [move5, move3]}, 300)

        self.assertEqual({295: (8, 2)}, analyzer.gather_efficiency_samples_by_turn)
        self.assertAlmostEqual(4.0, analyzer.efficiency_cutoff)

    def test_window_state_round_trips_exactly(self):
        gameMap, _ = self._load_bot_on_open_map(turn=1)
        analyzer = self._build_analyzer(gameMap)
        analyzer.gather_efficiency_samples_by_turn = {20: (5, 1), 21: (3, 1)}
        analyzer.gather_efficiency_history_start_turn = 0

        serialized = dict(
            line.split('=', 1)
            for line in analyzer.dump_efficiency_window_state())
        self.assertEqual('0', serialized[FlowAnalyzer.GATHER_EFFICIENCY_HISTORY_START_KEY])
        self.assertEqual('20:5:1;21:3:1', serialized[FlowAnalyzer.GATHER_EFFICIENCY_WINDOW_KEY])

        reloaded = self._build_analyzer(gameMap)
        reloaded.load_efficiency_window_state(serialized, resume_turn=59)

        self.assertEqual({20: (5, 1), 21: (3, 1)}, reloaded.gather_efficiency_samples_by_turn)
        self.assertEqual(0, reloaded.gather_efficiency_history_start_turn)

    def test_legacy_scalar_only_resume_freezes_cutoff_until_replacement_window(self):
        gameMap, _ = self._load_bot_on_open_map(turn=59)
        analyzer = self._build_analyzer(gameMap)
        analyzer.efficiency_cutoff = 4.0
        analyzer.load_efficiency_window_state({}, resume_turn=59)
        move2 = self._friendly_move(gameMap, (1, 0), (2, 0), 2)

        analyzer.update_efficiency_cutoff({58: [move2]}, 59)
        self.assertAlmostEqual(4.0, analyzer.efficiency_cutoff)
        self.assertEqual({}, analyzer.gather_efficiency_samples_by_turn)

        analyzer.update_efficiency_cutoff({59: [move2]}, 60)
        self.assertAlmostEqual(4.0, analyzer.efficiency_cutoff)
        self.assertEqual({59: (2, 1)}, analyzer.gather_efficiency_samples_by_turn)

        analyzer.update_efficiency_cutoff({59: [move2]}, 109)
        self.assertAlmostEqual(2.0, analyzer.efficiency_cutoff)

    def test_bot_serialization_loads_legacy_scalar_as_frozen_cutoff(self):
        _, bot = self._load_bot_on_open_map(turn=59)

        bot.load_resume_data({'bot_flow_gather_efficiency_cutoff': '4.0'})

        self.assertAlmostEqual(4.0, bot.flow_analyzer.efficiency_cutoff)
        self.assertEqual(59, bot.flow_analyzer.gather_efficiency_history_start_turn)
        self.assertEqual({}, bot.flow_analyzer.gather_efficiency_samples_by_turn)

    def test_bot_rendering_and_resume_round_trip_window_state(self):
        _, bot = self._load_bot_on_open_map(turn=59)
        bot.flow_analyzer.gather_efficiency_samples_by_turn = {20: (5, 1), 21: (3, 1)}
        bot.flow_analyzer.gather_efficiency_history_start_turn = 0
        bot.flow_analyzer.efficiency_cutoff = 4.0

        resumeData = TextMapLoader.load_data_from_string(
            BotRendering.dump_turn_data_to_string(bot))
        self.assertIn(FlowAnalyzer.GATHER_EFFICIENCY_WINDOW_KEY, resumeData)
        self.assertIn(FlowAnalyzer.GATHER_EFFICIENCY_HISTORY_START_KEY, resumeData)

        bot.flow_analyzer.gather_efficiency_samples_by_turn = {}
        bot.flow_analyzer.gather_efficiency_history_start_turn = 59
        bot.flow_analyzer.efficiency_cutoff = 2.0
        bot.load_resume_data(resumeData)

        self.assertEqual({20: (5, 1), 21: (3, 1)}, bot.flow_analyzer.gather_efficiency_samples_by_turn)
        self.assertEqual(0, bot.flow_analyzer.gather_efficiency_history_start_turn)
        self.assertAlmostEqual(4.0, bot.flow_analyzer.efficiency_cutoff)
