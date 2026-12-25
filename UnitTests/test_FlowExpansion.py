import time
import typing
from collections import deque

import logbook

import Gather
import SearchUtils
from Algorithms import TileIslandBuilder
from Algorithms.TileIslandBuilder import IslandBuildMode, IslandNamer
from Behavior.ArmyInterceptor import InterceptionOptionInfo, ThreatBlockInfo
from BehaviorAlgorithms import IterativeExpansion, FlowExpansion
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2
from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpander, IslandFlowNode, FlowGraphMethod
from BoardAnalyzer import BoardAnalyzer
from Gather import GatherDebug, GatherCapturePlan
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from ViewInfo import ViewInfo
from base.client.map import MapBase
from base.client.tile import Tile
from base.viewer import PLAYER_COLORS
from bot_ek0x45 import EklipZBot

# method = FlowGraphMethod.PyMaxflowBoykovKolmogorov
# method = FlowGraphMethod.OrToolsSimpleMinCost
method = FlowGraphMethod.OrToolsSimpleMinCost

class FlowExpansionUnitTests(TestBase):
    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        GatherDebug.USE_DEBUG_ASSERTS = True
        # FlowExpansion.OUTPUT_KNAPSACK_TEST_REPRO_LOGS = True
        FlowExpansion.SHOULD_LOG_DEBUG_BY_DEFAULT = True
        IslandNamer.reset()
        super().__init__(methodName)

    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)

        bot.info_render_tile_deltas = False
        bot.info_render_army_emergence_values = False
        bot.info_render_general_undiscovered_prediction_values = False
        bot.info_render_flow_expand = True
        bot.info_render_expansion_matrix_values = True
        bot.info_render_tile_islands = False
        bot.flow_expander.log_debug = True

        return bot

    def assertAllNonOnePlayerTilesUsedInRoundPlan(self, bot: EklipZBot, general: Tile, playerMap: MapBase):
        unused = []
        for tileMustBeUsed in playerMap.players[general.player].tiles:
            # skip the assertion if we used it as our 1 move in the sim game
            if tileMustBeUsed.army > 1:
                if not SearchUtils.any_where(bot.last_flow_opt_collection.expansion_options, lambda o: tileMustBeUsed in o.tileSet):
                    unused.append(tileMustBeUsed)
        if len(unused) > 0:
            self.fail(f'The following tiles were not used in the expansion options: {unused}')

    def test_a_more_open_normal_map(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/a_more_open_normal_map___VY49QNB72---1--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

        turns = 50
        self.begin_capturing_logging()
        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=debugMode, method=method)

        # if debugMode:
        #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
        #     simHost.queue_player_moves_str(general.player, expectedPath)
        #
        #     self.begin_capturing_logging()
        #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

        self.assertNotEqual(0, len(opts))

        longestOpt = max(opts, key=lambda opt: opt.length)
        time.sleep(0.1)

    def test_should_be_able_to_flow_expand_towards_neutrals_and_predicted_general_in_1v1__no_duplicate_tile_use(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_flow_expand_towards_neutrals_and_predicted_general_in_1v1___Human.exe-TEST__d151ce15-cc2d-4bfc-8540-0b2b63dce963---1--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        expander, opts = self.run_army_flow_expansion_and_get_expander(rawMap, rawMap.At(general.x, general.y), rawMap.At(enemyGeneral.x, enemyGeneral.y), turns=50, debugMode=debugMode, renderThresh=700, tileIslandSize=1, shouldRender=True, method=method)

        self.assertNoDuplicateTileUse(opts)
        self.assertEqual(-1, expander.target_team)
        # self.assertEqual(0, expander._ortools_finder.ortools_graph_data_no_neut.enemy_army_demand)

        # if debugMode:
        #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
        #     simHost.queue_player_moves_str(general.player, expectedPath)
        #
        #     self.begin_capturing_logging()
        #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

        self.assertNotEqual(0, len(opts))

        # The isolated 2-army tile at (0,0) borders one neutral. A 2-army tile CAN capture a
        # 0-army neutral in one move (sends 1, arrives with 1 > 0 defender). The solution must
        # include a plan that captures the neutral adjacent to (0,0) — i.e., has it in its captures.
        neutral_adj_to_0_0 = rawMap.At(1, 0)
        plans_capturing_0_0_neighbor = [
            opt for opt in opts
            if neutral_adj_to_0_0 in opt.tileSet
        ]
        self.assertGreater(
            len(plans_capturing_0_0_neighbor), 0,
            f'Expected at least one plan capturing the neutral adjacent to the isolated 2-army tile at (0,0). '
            f'Neutral candidates: {str(neutral_adj_to_0_0)}. '
            f'All plan captures: {[[str(t) for t in opt.approximate_capture_tiles] for opt in opts]}'
        )

        # The isolated 2-army tile at (8,3) borders one neutral at (8,4). Same reasoning applies.
        plans_capturing_8_3_neighbor = [
            opt for opt in opts
            if rawMap.At(9, 3) in opt.tileSet or rawMap.At(8, 4) in opt.tileSet
        ]
        self.assertGreater(
            len(plans_capturing_8_3_neighbor), 0,
            f'Expected at least one plan capturing the neutral adjacent to the isolated 2-army tile at (8,3).'
        )

        total_neutral_tiles = sum(1 for tile in rawMap.tiles_by_index if tile.player == -1)
        self.assertLessEqual(sum(opt.length for opt in opts), total_neutral_tiles)

    def test_should_not_recursion_error_building_flow_graph_on_large_neutral_ffa_board(self):
        # BehaviorAlgorithms/Flow/OrToolsFlowDirectionFinder.py DirectOrToolsGraphBuilder.build phase3.6
        # SCC repair used a recursive Tarjan (_strongconnect) that exceeded Python's default recursion
        # limit (RecursionError: maximum recursion depth exceeded) on large, highly-connected boards.
        # Reproduces the live FFA turn ~5 crash: a ~767 single-tile-neutral-island board produced a
        # ~1000-deep DFS chain. A large all-neutral board with two generals recreates that topology.
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        width = 32
        height = 30
        headerFooter = '|' + '    |' * (width - 1)  # count('|') == map width for TextMapLoader
        mapRows = [headerFooter]
        for y in range(height):
            cells = []
            for x in range(width):
                if x == 0 and y == 0:
                    cells.append('aG1'.ljust(5))
                elif x == width - 1 and y == height - 1:
                    cells.append('bG1'.ljust(5))
                else:
                    cells.append('     ')
            mapRows.append(''.join(cells).rstrip())
        mapRows.append(headerFooter)
        mapData = '\n'.join(mapRows)

        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 5, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)

        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        # Must not raise RecursionError while building the flow graph.
        flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)

    def test_build_flow_expand_plan__should_produce_valid_only__most_basic_move(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |
aG1  a3   b1   bG1
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'Only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(1, longestOpt.length, 'only one move')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(2, longestOpt.gathered_army, 'gathered a 3')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_friendly(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG1  a3   a1   b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(2, longestOpt.length, 'should be 5 turns to pull 3x 3s and capture 3x 1s')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(2, longestOpt.gathered_army, 'gathered a 3')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG1  a4        b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'taking the neut, and taking the neut + enemy 1')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(2, longestOpt.length, 'must make 2 moves')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL + 1, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(3, longestOpt.gathered_army, 'gathered a 4')


    def test_build_flow_expand_plan__should_produce_valid_only__most_basic_move__excess_source(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |
aG1  a4   b1   bG1
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'Only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(1, longestOpt.length, 'only one move')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(3, longestOpt.gathered_army, 'gathered a 4')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_friendly__excess_source(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG1  a4   a1   b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(2, longestOpt.length, 'only valid should be pulling the 4 through the friendly 1')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(3, longestOpt.gathered_army, 'gathered a 4')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_neutral__excess_source(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG1  a5        b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'taking the neut, and taking the neut + enemy 1')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(2, longestOpt.length, 'must make 2 moves')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL + 1, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(4, longestOpt.gathered_army, 'gathered a 5')


    def test_build_flow_expand_plan__should_produce_valid_only__most_basic_move__need_cumulative_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |
aG2  a2   b1   bG1
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'Only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(2, longestOpt.length, 'two 2s needed')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(2, longestOpt.gathered_army, 'gathered two 2s')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_friendly__need_cumulative_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG2  a2   a1   b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(1, len(opts), 'only one option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(3, longestOpt.length, 'only valid should be pulling the two 2s through the friendly 1')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(2, longestOpt.gathered_army, 'gathered two 2s')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_neutral__need_cumulative_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG2  a3        b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'taking the neut, and taking the neut + enemy 1')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(3, longestOpt.length, 'must make 3 moves to pull the ')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL + 1, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(3, longestOpt.gathered_army, 'gathered a 2 and a 3')


    def test_build_flow_expand_plan__should_produce_valid_only__most_basic_move__multi_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |
aG3  a3   b1   bG1
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'Shorter and longer options')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(3, longestOpt.length, 'two 3s needed, two caps')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL * 2, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(4, longestOpt.gathered_army, 'gathered two 3s')


    def test_build_flow_expand_plan__should_produce_valid_only__most_basic_move__multi_enemy_tiles__differing_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |
aG3  a5   b1   bG3
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'Shorter and longer options')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(3, longestOpt.length, 'two 3s needed, two caps')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL * 2, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(6, longestOpt.gathered_army, 'gathered 3 and 5')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_friendly__multi_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |
aG3  a3   a1   b1   bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        self.assertEqual(2, len(opts), 'shorter and longer option')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(4, longestOpt.length, 'only valid should be pulling the two 2s through the friendly 1')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL * 2, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(4, longestOpt.gathered_army, 'gathered two 2s')


    def test_build_flow_expand_plan__should_produce_valid_only__pull_through_neutral__multi_enemy_tiles(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |
aG2  a5   b1        bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        # if debugMode:
        #     self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=False)

        self.assertEqual(3, len(opts), 'taking the neut, and taking the neut + enemy 1, and + enemy 2')
        longestOpt = self.get_longest_flow_expansion_option(opts)
        # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
        # opt = opts[0]
        self.assertEqual(4, longestOpt.length, 'must make 4 moves to pull the ')
        self.assertEqual(IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL * 2 + 1, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(5, longestOpt.gathered_army, 'gathered a 2 and a 5')


    def test_build_flow_expand_plan__should_produce_valid_only(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |
a3   a2   a1   a1
aG1  M    a1   b1
M    M         b1
          M    bG1
|    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

        start = time.perf_counter()
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options

        duration = time.perf_counter() - start

    def test_build_flow_expand_plan__should_be_fast(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        for mapSize, maxDuration in [
            ('large', 0.050),
            ('small', 0.010),
        ]:
            with self.subTest(mapSize=mapSize):
                if mapSize == 'large':
                    mapFile = 'GameContinuationEntries/fog_land_builder_should_not_take_ages_to_build___Sx5Tl3mwJ---2--880.txtmap'
                else:
                    mapFile = 'GameContinuationEntries/should_recognize_army_collision_from_fog___BlpaDuBT2---b--136.txtmap'

                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 136)

                if debugMode:
                    self.render_map(map)

                self.begin_capturing_logging()

                analysis = BoardAnalyzer(map, general)
                analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
                builder = TileIslandBuilder(map, analysis.intergeneral_analysis)

                start = time.perf_counter()
                builder.recalculate_tile_islands(enemyGeneral)
                flowExpander = ArmyFlowExpanderV2(map)
                flowExpander.method = method
                flowExpander.use_debug_asserts = False
                flowExpander.log_debug = False
                flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
                opts = flowResult.expansion_options

                duration = time.perf_counter() - start
                self.assertLess(duration, maxDuration, 'should not take ages to build flow plan')

    def test_builds_flow_plan_from_single_segment__exact_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a3   a3
a20                 b1
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """

        #optimal is taking the 3x 3's above and using them to capture the 3x 1's, which is 5 moves for 3 caps.


        for turns in [5, 50]:
            with self.subTest(limitTurns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

                self.begin_capturing_logging()

                analysis = BoardAnalyzer(map, general)
                analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
                builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
                # builder.break_apart_neutral_islands = True
                builder.recalculate_tile_islands(enemyGeneral)
                flowExpander = ArmyFlowExpanderV2(map)
                flowExpander.method = method
                flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=turns, boardAnalysis=None, territoryMap=None, negativeTiles=None)
                opts = flowResult.expansion_options
                # self.assertEqual(3, len(opts), 'should have an option for each length gather/cap, 1, 3, 5 lengths.')
                longestOpt = self.get_longest_flow_expansion_option(opts)
                # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
                # opt = opts[0]
                self.assertEqual(5, longestOpt.length, 'should be 5 turns to pull 3x 3s and capture 3x 1s')
                self.assertEqual(round(3 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, 2), round(longestOpt.econValue, 2), 'should be 6 econ roughly to capture 3 enemy tiles.')
                self.assertEqual(6, longestOpt.gathered_army, 'should have NO army remaining')

    def test_builds_flow_plan_from_single_segment__exact_cap__only_option(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1            M    M    M    M
               N40  a3   a3   a3
a1             M    b1   M    M
               M    b1   M
               M    b1   M
a1                  N40
                              bG1
|    |    |    |    |
        """

        #optimal is taking the 3x 3's above and using them to capture the 3x 1's, which is 5 moves for 3 caps.

        for turns in [5, 50]:
            with self.subTest(limitTurns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

                self.begin_capturing_logging()

                analysis = BoardAnalyzer(map, general)
                analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
                builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
                # builder.break_apart_neutral_islands = True
                builder.recalculate_tile_islands(enemyGeneral)
                flowExpander = ArmyFlowExpanderV2(map)
                flowExpander.method = method
                flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=turns, boardAnalysis=None, territoryMap=None, negativeTiles=None)
                opts = flowResult.expansion_options
                self.assertEqual(3, len(opts), 'should have an option for each length gather/cap, 1, 3, 5 lengths.')
                longestOpt = self.get_longest_flow_expansion_option(opts)
                # self.assertEqual(1, len(opts), 'should only have one option in this case (assuming we continue not allowing neutral expansion)')
                # opt = opts[0]
                self.assertEqual(5, longestOpt.length, 'should be 5 turns to pull 3x 3s and capture 3x 1s')
                self.assertEqual(3 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, longestOpt.econValue, 'should be 6 econ roughly to capture 3 enemy tiles.')
                self.assertEqual(6, longestOpt.gathered_army, 'should have NO army remaining')

    def test_builds_flow_plan_from_single_segment__extra_army(self):
        # TODO recognize the 1/econ/t expansion into neutral as part of this? or nah?
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a3   a5
a20                 b1
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertEqual(3, len(opts), 'one for each length plan opt, 1 3 and 5')
        shortOpt = SearchUtils.where(opts, lambda o: o.length == 3)[0]
        self.assertEqual(3, shortOpt.length)
        self.assertEqual(4, round(shortOpt.econValue))
        self.assertEqual(0, round(shortOpt.armyRemaining))
        longOpt = SearchUtils.where(opts, lambda o: o.length == 5)[0]
        self.assertEqual(5, longOpt.length, 'should be 5 turns to pull 2x 3s and a 5 and capture 3x 1s')
        self.assertEqual(6, round(longOpt.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(2, round(longOpt.armyRemaining), 'should have 2 army remaining now, due to the 5')

    def test_builds_flow_plan_from_single_segment__not_enough_army_to_fully_cap(self):
        # TODO this system should optimize which tiles to leave behind.
        #  The 2 can capture another adjacent, so it should NOT be gathered as part of this and should capture a neutral instead.
        #  Maybe the plan includes that?
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a3   a2
a20                 b1
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertEqual(2, len(opts), 'pulling the extra 2 should not result in an option since it does not result in another capture')
        opt = self.get_longest_flow_expansion_option(opts)
        self.assertEqual(4, round(opt.econValue), 'should be 4 econ roughly to capture 2 enemy tiles.')
        self.assertEqual(3, opt.length, 'should be 3 turns to pull 2x 3s. Should not use the 2.')
        self.assertEqual(0, opt.gathered_army)

    def test_builds_flow_plan_from_single_segment__not_enough_army_to_fully_cap__pull_second_friendly_island(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a2   a2
a20                 b1
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertEqual(2, len(opts), 'should have 3 cap, and 3 + 2x2s cap options')
        longest = sorted(opts, key=lambda o: 0-o.length)[0]
        self.assertEqual(4, round(longest.econValue), 'should be 4 econ roughly to capture 2 enemy tiles.')
        self.assertEqual(4, longest.length, 'should be 5 turns to pull 2x 2s and 1x 3.')
        self.assertEqual(0, longest.gathered_army)

    def test_builds_flow_plan_from_single_segment__not_enough_army_to_fully_cap__pull_third_friendly_island__leftover(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a2   a3
a20                 b1
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertEqual(2, len(opts), 'should have just 3 opt, and 3 + 2 + 3opts.')
        longest = self.get_longest_flow_expansion_option(opts)
        self.assertEqual(4, round(longest.econValue), 'should be 4 econ roughly to capture 2 enemy tiles.')
        self.assertEqual(4, longest.length, 'should be 4 turns to pull 2x 3s and 1x 2. (should assume pull of ally tiles in worst case order)')
        self.assertEqual(1, longest.gathered_army)

    def test_builds_flow_plan_from_single_segment__not_enough_army_to_fully_cap__pull_fourth_friendly_island(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a2   a3
a20                 b1        a2
                    b1
                    b1
a2
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertEqual(3, len(opts), 'should have just 3 opt, and 3 + 2 + 3opts.')
        longest = self.get_longest_flow_expansion_option(opts)
        self.assertEqual(6, round(longest.econValue), 'should be 4 econ roughly to capture 2 enemy tiles.')
        self.assertEqual(6, longest.length, 'should be 5 turns to pull 2x 3s and 2x 2. (should assume pull of ally tiles in worst case order)')
        self.assertEqual(0, longest.gathered_army)

    def test_builds_flow_plan_from_single_segment__hit_multiple_target_islands(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        testData = """
|    |    |    |    |    |    |
aG1
                    a3   a2   a3
a20                 b1
                    b1
                    b0
a2                  b1
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.desired_tile_island_size = 0.3
        builder.recalculate_tile_islands(enemyGeneral)
        self.assertEqual(len(builder.tile_islands_by_player[enemyGeneral.player]), 5)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=5, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        longest = self.get_longest_flow_expansion_option(opts)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=True, turnsLimit=5)
        self.assertEqual(5, longest.length, 'should be 5 turns to pull everything. Turns out capturing the 0 is actually bad lol')
        self.assertEqual(7, round(longest.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(1, len(opts), '1 option because we already knapsack and this is the best')
        self.assertEqual(19, longest.gathered_army)

    def test_builds_flow_plan_from_single_segment__hit_multiple_target_islands__no_20(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False

        testData = """
|    |    |    |    |    |    |
aG1                      M    M
                    a3   a2   a3
a1                  b1   M    M
                    b1
                    b0
a2                  b1
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.desired_tile_island_size = 0.3
        builder.recalculate_tile_islands(enemyGeneral)
        self.assertEqual(len(builder.tile_islands_by_player[enemyGeneral.player]), 5)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=5, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        longest = self.get_longest_flow_expansion_option(opts)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=True, turnsLimit=5)
        self.assertEqual(5, longest.length, 'should be 5 turns to pull everything. Turns out capturing the 0 is actually bad lol')
        self.assertEqual(6, round(longest.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')
        self.assertEqual(1, len(opts), '1 option because we already knapsack and this is the best')
        self.assertEqual(5, longest.gathered_army)

    def test_builds_flow_plan__strange_wrap_around_scenario(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |    |    |    |    |    |    |    |    |    |
a12  a4   a2   a3   aG2  a16  b2   b2   b2   b2   b3   b3   b3   bG1
|    |    |    |    |    |    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.desired_tile_island_size = 1
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=False)
        opts = flowResult.expansion_options
        self.assertGreater(len(opts), 0)
        sortedOpts = sorted(opts, key=lambda o: o.econValue / o.length, reverse=True)
        maxOpt = sortedOpts[0]
        maxVt = maxOpt.econValue / maxOpt.length
        self.assertGreater(maxVt, 1.6, 'at least SOME plan should have had a higher value-per-turn than 1.6...?')
        self.assertLess(maxVt, 2.3, 'this method of capture calculation should not be possible to acquire much more than 2 econ value per turn even with priomatrix bonuses')
        # self.assertEqual(5, maxOpt.length, 'should be 5 turns to pull 3x 2s and capture 3x 1s')
        # self.assertEqual(6, round(maxOpt.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')

    def test_builds_flow_plan__wrap_through_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
a3   aG4  a2   a2   a2             b2   N5        bG1
|    |    |    |    |    |    |    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.desired_tile_island_size = 1
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=False)
        opts = flowResult.expansion_options
        self.assertGreater(len(opts), 0)
        sortedOpts = sorted(opts, key=lambda o: o.econValue / o.length, reverse=True)
        maxOpt = sortedOpts[0]
        maxVt = maxOpt.econValue / maxOpt.length
        self.assertGreater(maxVt, 1.6, 'at least SOME plan should have had a higher value-per-turn than 1.6...?')
        self.assertLess(maxVt, 2.3, 'this method of capture calculation should not be possible to acquire much more than 2 econ value per turn even with priomatrix bonuses')
        # self.assertEqual(5, maxOpt.length, 'should be 5 turns to pull 3x 2s and capture 3x 1s')
        # self.assertEqual(6, round(maxOpt.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')

    def test_builds_flow_plan_gathering_through_neutral_border_crossings(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        testData = """
|    |    |    |    |    |    |
aG1       a3   a3   M    M    M
     M         a2   M    M    M
     M         a2   M    M    M
     M    b2   M    b2   b2   
     M    b2   M    b2   M     
     M    b2   b2   b2   M   
     M    M    M    M    M
                              bG1
|    |    |    |    |
        """
        map, general, enemyGeneral = self.load_map_and_generals_from_string(testData, 102)

        self.begin_capturing_logging()

        FlowExpansion.set_all_debug_logging_on()
        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=5, debugMode=debugMode, renderThresh=700, tileIslandSize=5, method=method)
        self.assertNotEqual(0, len(opts))

        # so we can pull everything onto the 2's besides our bottom 2 and then cap, as one GCP. Or we can use a 3 to cap a neut and then use the otehrs to cap the other neut + 4, also 5 moves. larger turns finds former
        optWithCaps = SearchUtils.where(opts, lambda o: SearchUtils.any_where(o.tileSet, lambda t: t.player == enemyGeneral.player))
        self.assertEqual(1, len(optWithCaps))
        self.assertEqual(5, optWithCaps[0].length)
        self.assertGreater(optWithCaps[0].econValue, 0.8)

    def test_builds_flow_plan__should_recognize_gather_into_top_path_is_best(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=50, boardAnalysis=None, territoryMap=None, negativeTiles=None)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=False)
        opts = flowResult.expansion_options
        self.assertGreater(len(opts), 0)
        sortedOpts = sorted(opts, key=lambda o: o.econValue / o.length, reverse=True)
        maxOpt = sortedOpts[0]
        maxVt = maxOpt.econValue / maxOpt.length
        self.assertGreater(maxVt, 1.6, 'at least SOME plan should have had a higher value-per-turn than 1.6...?')
        self.assertLess(maxVt, 2.3, 'this method of capture calculation should not be possible to acquire much more than 2 econ value per turn even with priomatrix bonuses')
        # self.assertEqual(5, maxOpt.length, 'should be 5 turns to pull 3x 2s and capture 3x 1s')
        # self.assertEqual(6, round(maxOpt.econValue), 'should be 6 econ roughly to capture 3 enemy tiles.')

    def test_should_recognize_gather_into_top_path_is_best(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=40, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=debugMode, method=method)
        self.assertNotEqual(0, len(opts))
        self.assertGreater(opts[0].econValue / opts[0].length, 1.5, 'should find a plan with pretty high value per turn')

    def test_should_recognize_gather_into_top_path_is_best__with_time_cutoff(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        for i in range(10):
            mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
            map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

            self.change_tile_to_mountain_xy(map, 7, 12)
            self.change_tile_to_mountain_xy(map, 7, 10)
            map.update_reachable()
            # if debugMode:
            #     self.render_map(map)

            self.enable_search_time_limits_and_disable_debug_asserts()
            self.begin_capturing_logging()

            timeLimit = 10

            opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=50, debugMode=debugMode, renderThresh=700, tileIslandSize=4, timeLimit=timeLimit, shouldRender=False, method=method)

            maxVt = sorted(opts, key=lambda o: o.econValue / o.length, reverse=True)[0]

            self.assertNotEqual(0, len(opts))
            try:
                self.assertGreater(maxVt.econValue / maxVt.length, 1.5, f'best vt low: {maxVt}')
            except:
                if debugMode:
                    self.render_gather_capture_plan(map, maxVt, general.player, enemyGeneral.player, f'best vt low: {maxVt}')
                raise

            longestOpt = next(opt for opt in sorted(opts, key=lambda o: o.length, reverse=True))
            try:
                self.assertGreater(longestOpt.length, 34, f'longest plan too short. {longestOpt}')
            except:
                if debugMode:
                    self.render_gather_capture_plan(map, longestOpt, general.player, enemyGeneral.player, f'longest plan too short. {longestOpt}')
                raise

            bestLongerOpt = next(opt for opt in sorted(opts, key=lambda o: (o.length > 15, o.econValue / o.length), reverse=True))
            try:
                self.assertGreater(bestLongerOpt.econValue / bestLongerOpt.length, 0.9, f'longerOpt vt low: {bestLongerOpt}')
            except:
                if debugMode:
                    self.render_gather_capture_plan(map, bestLongerOpt, general.player, enemyGeneral.player, f'longerOpt vt low: {bestLongerOpt}')
                raise

    def test_should_not_produce_invalid_plan__enemy_cluster_crossing_neutral_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        self.change_tile_to_mountain_xy(map, 12, 8)
        self.change_tile_to_mountain_xy(map, 12, 9)
        self.change_tile_to_mountain_xy(map, 12, 10)
        self.change_tile_to_mountain_xy(map, 12, 11)
        self.change_tile_to_mountain_xy(map, 10, 11)
        self.change_tile_to_mountain_xy(map, 10, 12)
        self.change_tile_to_mountain_xy(map, 10, 13)
        self.change_tile_to_mountain_xy(map, 5, 1)
        self.change_tile_to_mountain_xy(map, 8, 10)
        self.change_tile_to_mountain_xy(map, 8, 11)
        self.change_tile_to_mountain_xy(map, 8, 12)
        self.change_tile_to_mountain_xy(map, 3, 3)
        self.change_tile_to_mountain_xy(map, 2, 1)
        self.change_tile_to_mountain_xy(map, 2, 2)
        self.change_tile_to_mountain_xy(map, 5, 0)
        self.change_tile_to_mountain_xy(map, 14, 1)
        self.change_tile_to_mountain_xy(map, 13, 0)
        self.change_tile_to_mountain_xy(map, 14, 4)
        self.change_tile_to_mountain_xy(map, 14, 8)
        self.change_tile_to_mountain_xy(map, 15, 10)
        self.change_tile_to_mountain_xy(map, 15, 11)
        self.change_tile_to_mountain_xy(map, 14, 12)
        self.change_tile_to_mountain_xy(map, 11, 8)
        for i in range(12, 16):
            self.change_tile_to_mountain_xy(map, 7, i)
        for i in range(6, 11):
            self.change_tile_to_mountain_xy(map, 10, i)
        for i in range(7, 10):
            self.change_tile_to_mountain_xy(map, i, 15)

        map.update_reachable()

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=5, debugMode=debugMode, renderThresh=700, tileIslandSize=5, method=method)
        self.assertNotEqual(0, len(opts))

        # so we can pull everything onto the 2's besides our bottom 2 and then cap, as one GCP. Or we can use a 3 to cap a neut and then use the otehrs to cap the other neut + 4, also 5 moves. larger turns finds former
        optWithCaps = SearchUtils.where(opts, lambda o: SearchUtils.any_where(o.tileSet, lambda t: t.player == enemyGeneral.player))
        self.assertEqual(1, len(optWithCaps))
        self.assertEqual(5, optWithCaps[0].length)
        self.assertGreater(optWithCaps[0].econValue, 0.8)

    def test_should_not_produce_invalid_plan__enemy_cluster_crossing_neutral_tile__not_enough_time(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        self.change_tile_to_mountain_xy(map, 12, 8)
        self.change_tile_to_mountain_xy(map, 12, 9)
        self.change_tile_to_mountain_xy(map, 12, 10)
        self.change_tile_to_mountain_xy(map, 12, 11)
        self.change_tile_to_mountain_xy(map, 10, 11)
        self.change_tile_to_mountain_xy(map, 10, 12)
        self.change_tile_to_mountain_xy(map, 10, 13)
        self.change_tile_to_mountain_xy(map, 5, 1)
        self.change_tile_to_mountain_xy(map, 8, 10)
        self.change_tile_to_mountain_xy(map, 8, 11)
        self.change_tile_to_mountain_xy(map, 8, 12)
        self.change_tile_to_mountain_xy(map, 3, 3)
        self.change_tile_to_mountain_xy(map, 2, 1)
        self.change_tile_to_mountain_xy(map, 2, 2)
        self.change_tile_to_mountain_xy(map, 5, 0)
        self.change_tile_to_mountain_xy(map, 14, 1)
        self.change_tile_to_mountain_xy(map, 13, 0)
        self.change_tile_to_mountain_xy(map, 14, 4)
        self.change_tile_to_mountain_xy(map, 14, 8)
        self.change_tile_to_mountain_xy(map, 15, 10)
        self.change_tile_to_mountain_xy(map, 15, 11)
        self.change_tile_to_mountain_xy(map, 14, 12)
        self.change_tile_to_mountain_xy(map, 11, 8)
        for i in range(12, 16):
            self.change_tile_to_mountain_xy(map, 7, i)
        for i in range(6, 11):
            self.change_tile_to_mountain_xy(map, 10, i)
        for i in range(7, 10):
            self.change_tile_to_mountain_xy(map, i, 15)

        map.update_reachable()

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=2, debugMode=debugMode, renderThresh=700, tileIslandSize=5, method=method)
        self.assertNotEqual(0, len(opts))

        # Tests/test_Expansion.py::test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals
        # Physical-adjacency gather sources let one border pair fund both leaf
        # captures as a single 2-turn chain (82@(13,9)->30@(13,10), gather=0
        # capture=2) instead of two separate leaf plans; same tiles, same turns.
        self.assertEqual(1, len(opts))  # one chained plan covering both leaf captures
        self.assertGreater(opts[0].econValue, 1.99)

    def test_should_not_produce_invalid_plan__neutral_cap(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        self.change_tile_to_mountain_xy(map, 12, 8)
        self.change_tile_to_mountain_xy(map, 12, 9)
        self.change_tile_to_mountain_xy(map, 12, 10)
        self.change_tile_to_mountain_xy(map, 12, 11)
        self.change_tile_to_mountain_xy(map, 10, 11)
        self.change_tile_to_mountain_xy(map, 10, 12)
        self.change_tile_to_mountain_xy(map, 10, 13)
        self.change_tile_to_mountain_xy(map, 5, 1)
        self.change_tile_to_mountain_xy(map, 8, 10)
        self.change_tile_to_mountain_xy(map, 8, 11)
        self.change_tile_to_mountain_xy(map, 8, 12)
        self.change_tile_to_mountain_xy(map, 3, 3)
        self.change_tile_to_mountain_xy(map, 2, 1)
        self.change_tile_to_mountain_xy(map, 2, 2)
        self.change_tile_to_mountain_xy(map, 5, 0)
        # self.change_tile_to_mountain_xy(map, 14, 1)
        # self.change_tile_to_mountain_xy(map, 13, 0)
        # self.change_tile_to_mountain_xy(map, 14, 4)
        self.change_tile_to_mountain_xy(map, 14, 8)
        self.change_tile_to_mountain_xy(map, 15, 10)
        self.change_tile_to_mountain_xy(map, 15, 11)
        self.change_tile_to_mountain_xy(map, 14, 12)
        self.change_tile_to_mountain_xy(map, 11, 8)
        self.change_tile_to_mountain_xy(map, 13, 10)
        self.change_tile_to_mountain_xy(map, 13, 11)
        self.change_tile_to_mountain_xy(map, 13, 1)
        self.change_tile_to_mountain_xy(map, 15, 14)
        self.change_tile_to_mountain_xy(map, 13, 16)
        self.change_tile_to_mountain_xy(map, 11, 16)
        self.change_tile_to_mountain_xy(map, 10, 16)
        self.change_tile_to_mountain_xy(map, 8, 17)
        for i in range(12, 16):
            self.change_tile_to_mountain_xy(map, 7, i)
        for i in range(6, 11):
            self.change_tile_to_mountain_xy(map, 10, i)
        for i in range(7, 10):
            self.change_tile_to_mountain_xy(map, i, 15)

        map.update_reachable()

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=40, debugMode=debugMode, renderThresh=700, tileIslandSize=5, method=method)
        self.assertNotEqual(0, len(opts))
        self.assertGreater(opts[0].econValue / opts[0].length, 0.74, 'should find a plan with pretty high value per turn, capturing as many neuts as possible in 40 moves')

    def test_should_have_enemy_general_backpressure(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for (extraArmy, expectEnFlow) in [
            (0, 100),
            (50, 50),
            (200, -50), # we overflow the enemy general and need excess sink. I think this isn't -100 because after overflowing enemy land we start filling neutral tiles we were ignoring...? or something? idk. This was the no-neut though
        ]:
            with self.subTest(extraArmy=extraArmy, expectEnFlow=expectEnFlow):
                mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

                self.change_tile_to_mountain_xy(map, 12, 8)
                self.change_tile_to_mountain_xy(map, 12, 9)
                self.change_tile_to_mountain_xy(map, 12, 10)
                self.change_tile_to_mountain_xy(map, 12, 11)
                self.change_tile_to_mountain_xy(map, 10, 11)
                self.change_tile_to_mountain_xy(map, 10, 12)
                self.change_tile_to_mountain_xy(map, 10, 13)
                # self.change_tile_to_mountain_xy(map, 5, 1) # leave this wall open
                self.change_tile_to_mountain_xy(map, 8, 10)
                self.change_tile_to_mountain_xy(map, 8, 11)
                self.change_tile_to_mountain_xy(map, 8, 12)
                self.change_tile_to_mountain_xy(map, 3, 3)
                self.change_tile_to_mountain_xy(map, 2, 1)
                self.change_tile_to_mountain_xy(map, 2, 2)
                self.change_tile_to_mountain_xy(map, 5, 0)
                # self.change_tile_to_mountain_xy(map, 14, 1)
                # self.change_tile_to_mountain_xy(map, 13, 0)
                # self.change_tile_to_mountain_xy(map, 14, 4)
                self.change_tile_to_mountain_xy(map, 14, 8)
                self.change_tile_to_mountain_xy(map, 15, 10)
                self.change_tile_to_mountain_xy(map, 15, 11)
                self.change_tile_to_mountain_xy(map, 14, 12)
                self.change_tile_to_mountain_xy(map, 11, 8)
                self.change_tile_to_mountain_xy(map, 13, 10)
                self.change_tile_to_mountain_xy(map, 13, 11)
                self.change_tile_to_mountain_xy(map, 13, 1)
                self.change_tile_to_mountain_xy(map, 15, 14)
                self.change_tile_to_mountain_xy(map, 13, 16)
                self.change_tile_to_mountain_xy(map, 11, 16)
                self.change_tile_to_mountain_xy(map, 10, 16)
                self.change_tile_to_mountain_xy(map, 8, 17)
                for i in range(12, 16):
                    self.change_tile_to_mountain_xy(map, 7, i)
                for i in range(6, 11):
                    self.change_tile_to_mountain_xy(map, 10, i)
                for i in range(7, 10):
                    self.change_tile_to_mountain_xy(map, i, 15)
                general.army += extraArmy

                map.update_reachable()

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                expander, opts = self.run_army_flow_expansion_and_get_expander(map, general, enemyGeneral, turns=400, debugMode=debugMode, renderThresh=700, tileIslandSize=5, method=method)
                flowGraph = expander.flow_graph
                tgGenFlowNode = flowGraph.flow_node_lookup_by_tile_no_neut.raw[enemyGeneral.tile_index]
                flowedFromEnGen = sum(i.edge_army for i in tgGenFlowNode.flow_to if i.target_flow_node is not None)
                actualFlowSum = flowedFromEnGen - tgGenFlowNode.army_flow_received
                self.assertGreater(actualFlowSum, expectEnFlow, f'flowedFromEnGen {flowedFromEnGen}, tgGenFlowNode.army_flow_received {tgGenFlowNode.army_flow_received}, not enough to capture all en land so there should be backpressure from enemy general to its own land.')
                self.assertLess(actualFlowSum, expectEnFlow + 50, f'flowedFromEnGen {flowedFromEnGen}, tgGenFlowNode.army_flow_received {tgGenFlowNode.army_flow_received}, not enough to capture all en land so there should be backpressure from enemy general to its own land.')
                self.assertNotEqual(0, len(opts))
                self.assertGreater(opts[0].econValue / opts[0].length, 0.99, 'should find a plan with pretty high value per turn')

    def test_should_not_produce_invalid_enemy_captures(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True

        for (turns, expectedMin) in [
            # (2, 2.0),
            # (3, 2.0),
            # (5, 0.85),
            # (40, 1.0),
            (60, 1.1),
        ]:
            with self.subTest(turns=turns, expectedMin=expectedMin):
                mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=True)

                general.army += 50

                self.change_tile_to_mountain_xy(map, 12, 8)
                self.change_tile_to_mountain_xy(map, 12, 9)
                self.change_tile_to_mountain_xy(map, 12, 10)
                self.change_tile_to_mountain_xy(map, 12, 11)
                # self.change_tile_to_mountain_xy(map, 10, 11)
                self.change_tile_to_mountain_xy(map, 10, 12)
                self.change_tile_to_mountain_xy(map, 10, 13)
                self.change_tile_to_mountain_xy(map, 5, 1)
                # self.change_tile_to_mountain_xy(map, 8, 10)
                # self.change_tile_to_mountain_xy(map, 8, 11)
                # self.change_tile_to_mountain_xy(map, 8, 12)
                self.change_tile_to_mountain_xy(map, 3, 3)
                self.change_tile_to_mountain_xy(map, 2, 1)
                self.change_tile_to_mountain_xy(map, 2, 2)
                self.change_tile_to_mountain_xy(map, 5, 0)
                # self.change_tile_to_mountain_xy(map, 14, 1)
                # self.change_tile_to_mountain_xy(map, 13, 0)
                self.change_tile_to_mountain_xy(map, 14, 4)
                self.change_tile_to_mountain_xy(map, 14, 8)
                self.change_tile_to_mountain_xy(map, 15, 10)
                self.change_tile_to_mountain_xy(map, 15, 11)
                self.change_tile_to_mountain_xy(map, 14, 12)
                self.change_tile_to_mountain_xy(map, 11, 8)
                self.change_tile_to_mountain_xy(map, 13, 10)
                self.change_tile_to_mountain_xy(map, 13, 11)
                self.change_tile_to_mountain_xy(map, 13, 1)
                self.change_tile_to_mountain_xy(map, 15, 14)
                self.change_tile_to_mountain_xy(map, 13, 16)
                self.change_tile_to_mountain_xy(map, 11, 16)
                self.change_tile_to_mountain_xy(map, 10, 16)
                self.change_tile_to_mountain_xy(map, 10, 12)
                self.change_tile_to_mountain_xy(map, 8, 17)
                # self.change_tile_to_mountain_xy(map, 7, 14)
                # self.change_tile_to_mountain_xy(map, 9, 10)
                self.change_tile_to_mountain_xy(map, 10, 10)
                self.change_tile_to_mountain_xy(map, 6, 12)
                self.change_tile_to_mountain_xy(map, 5, 16)
                self.change_tile_to_mountain_xy(map, 5, 13)
                # self.change_tile_to_mountain_xy(map, 3, 15)
                # self.change_tile_to_mountain_xy(map, 2, 14)
                # self.change_tile_to_mountain_xy(map, 3, 13)
                self.change_tile_to_mountain_xy(map, 7, 10)
                # for i in range(12, 16):
                #     self.change_tile_to_mountain_xy(map, 7, i)
                for i in range(6, 11):
                    self.change_tile_to_mountain_xy(map, 10, i)
                # for i in range(6, 10):
                #     self.change_tile_to_mountain_xy(map, i, 15)

                map.update_reachable()

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=1, method=method, shouldRender=True)
                self.assertNotEqual(0, len(opts))
                self.assertGreater(opts[0].econValue / opts[0].length, expectedMin, 'should find a plan with pretty high value per turn')


    def test_should_gather_through_friendly_or_enemy_island_flows(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_recognize_gather_into_top_path_is_best___wQWfDjiGX---0--250.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 250, fill_out_tiles=False)

        self.change_tile_to_mountain_xy(map, 12, 11)
        self.change_tile_to_mountain_xy(map, 10, 12)
        self.change_tile_to_mountain_xy(map, 10, 13)
        self.change_tile_to_mountain_xy(map, 7, 13)
        self.change_tile_to_mountain_xy(map, 7, 14)
        self.change_tile_to_mountain_xy(map, 5, 0)
        self.change_tile_to_mountain_xy(map, 14, 4)
        self.change_tile_to_mountain_xy(map, 14, 8)
        self.change_tile_to_mountain_xy(map, 15, 10)
        self.change_tile_to_mountain_xy(map, 15, 11)
        self.change_tile_to_mountain_xy(map, 14, 12)
        self.change_tile_to_mountain_xy(map, 11, 8)
        self.change_tile_to_mountain_xy(map, 13, 10)
        self.change_tile_to_mountain_xy(map, 13, 11)
        self.change_tile_to_mountain_xy(map, 13, 1)
        self.change_tile_to_mountain_xy(map, 15, 14)
        self.change_tile_to_mountain_xy(map, 13, 16)
        self.change_tile_to_mountain_xy(map, 11, 16)
        self.change_tile_to_mountain_xy(map, 10, 16)
        self.change_tile_to_mountain_xy(map, 10, 12)
        self.change_tile_to_mountain_xy(map, 8, 17)
        self.change_tile_to_mountain_xy(map, 10, 10)
        self.change_tile_to_mountain_xy(map, 6, 12)
        self.change_tile_to_mountain_xy(map, 5, 16)
        self.change_tile_to_mountain_xy(map, 5, 13)
        self.change_tile_to_mountain_xy(map, 7, 10)
        # for i in range(12, 16):
        #     self.change_tile_to_mountain_xy(map, 7, i)
        for i in range(6, 11):
            self.change_tile_to_mountain_xy(map, 10, i)
        for i in range(7, 10):
            self.change_tile_to_mountain_xy(map, i, 15)
        # for i in range(6, 10):
        #     self.change_tile_to_mountain_xy(map, i, 15)

        map.update_reachable()

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=40, debugMode=False, renderThresh=700, tileIslandSize=5, method=method)
        self.assertNotEqual(0, len(opts))
        self.assertGreater(opts[0].econValue / opts[0].length, 1.5, 'should find a plan with pretty high value per turn')

    def test_should_gather_through_friendly_or_enemy_island_flows__simple_base_case(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |
aG12 bG1
|    |
player_index=0
"""

        for turns, bestTurns, bestEcon in [
            (40, 1, IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL),
            (2, 1, IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL),  # should not use the extra 7th turn when not necessary, to grab extra army...?
            (1, 1, IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL),
            (0, 0, 0.0),
        ]:
            with self.subTest(turns=turns):
                self.begin_capturing_logging()
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                if bestEcon == 0.0:
                    self.assertEqual(0, len(opts))
                    # we shouldn't have any 0-turn options or worse, more than 0 turn options
                    continue

                self.assertNotEqual(0, len(opts))

                self.assertEqual(round(bestEcon, 5), round(opts[0].econValue, 5))
                self.assertEqual(bestTurns, opts[0].length)

    def test_should_gather_through_friendly_or_enemy_island_flows__basic(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
aG12 a8   a2   b1   a2   b2   b1   b1   b1   b1   bG1
|    |    |    |    |    |    |    |    |    |    |
player_index=0
"""

        for turns, bestTurns, bestEcon, expectedPath in [
            (40, 10, 7 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->10,0'),
            (2, 2, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->3,0'),
            (3, 2, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->3,0'),
            (7, 6, 4 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->7,0'),  # should not use the extra 7th turn when not necessary, to grab extra army...?
            (6, 6, 4 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->7,0'),
            (9, 9, 6 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->9,0'),
            (8, 8, 5 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->8,0'),
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=debugMode, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertNotEqual(0, len(opts))

                longestOpt = max(opts, key=lambda opt: opt.length)

                # 7 en caps, 10 moves, should be our best case scenario.
                self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                self.assertEqual(bestTurns, longestOpt.length)


    def test_should_gather_through_friendly_or_enemy_island_flows__double(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
aG12 a8   a2   b1   a2   b2   b1   a0   b1   b1   bG1
|    |    |    |    |    |    |    |    |    |    |
player_index=0
"""

        for turns, bestTurns, bestEcon, expectedPath in [
            (40, 10, 6 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->10,0'),
            # (7, 6, 4 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->7,0'),  # should not use the extra 7th turn when not necessary, to grab extra army...?
            # (6, 6, 4 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,0->7,0'),
            # (9, 9, 6 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->9,0'),
            # (8, 8, 5 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->8,0'),
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=True, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertNotEqual(0, len(opts))

                longestOpt = max(opts, key=lambda opt: opt.length)

                # 7 en caps, 10 moves, should be our best case scenario.
                self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                self.assertEqual(bestTurns, longestOpt.length)


    def test_build_flow_expand_plan__incomplete_target_island__should_not_overcap_tiles_beyond_algo_army(self):
        """
        Regression test: when the incompleteTarget island is fully exhausted by incompleteUsedTurns,
        the GCP plan must not include an extra tile the algo didn't have army for.
        The +1 offset in incompleteUsedTurns caused incompleteUsedTurns > incompleteTarget.tile_count
        when the island was exactly exhausted, giving the plan an extra free capture with negative army.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        # 6 friendly tiles (incomplete source) + 6 neutral tiles (incomplete target) + enemy general.
        # With turns=12 the algo captures 5 neutrals and stops; the +1 bug causes the GCP
        # builder to select 6 tiles, producing a root node with value < 0.
        # 13 columns: 6 friendly (aG1, a3x5) + 6 neutral + 1 enemy general
        # Each cell is exactly 5 chars; blank cells become neutral tiles via fill_out_tiles
        sep = '|    ' * 12 + '|'
        friendly = 'aG1  ' + 'a3   ' * 5  # cols 0-5
        neutral6 = '     ' * 6            # cols 6-11
        mapData = f'\n{sep}\n{friendly}{neutral6}bG1\n{sep}\nplayer_index=0\n'
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        self.begin_capturing_logging()

        expander, opts = self.run_army_flow_expansion_and_get_expander(
            map,
            general,
            enemyGeneral,
            turns=12,
            debugMode=debugMode,
            renderThresh=700,
            tileIslandSize=5,
            shouldRender=False,
            method=method,
        )

        self.assertNotEqual(0, len(opts), 'should produce at least one valid plan')
        for opt in opts:
            for rootNode in opt.root_nodes:
                self.assertGreaterEqual(
                    rootNode.value,
                    0,
                    f'Plan root node had negative army ({rootNode.value}) - invalid plan produced: {opt}',
                )

    def test_should_find_merging_streams_when_optimal(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |
aG13 b1   b1   b7   b7   M    bG1
a17                 b7   b1   b1
|    |    |    |    |    |    |
player_index=0
"""
        for turns, bestTurns, bestEcon, expectedPath in [
            (7, 7, 6 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->3,0  0,1->4,1'),
            (7, 6, 5 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->3,0  0,1->4,1'),
            (6, 6, 5 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->3,0  0,1->4,1'),
            (3, 3, 3 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->3,0'),
            (5, 5, 4 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,1->0,0->4,0'),
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                if bestTurns == 7:
                    map.At(0, 1).army = 19

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                expander, optCollection = self.run_army_flow_expansion_and_get_expander_and_collection(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=debugMode, method=method)
                opts = optCollection.expansion_options
                if turns >= 6:
                    try:
                        self.assertEqual(len(opts), 1)
                        # we expect it to RETURN the len 3 and len 4 best options at least
                        optChosen = opts[0]
                        self.assertEqual((0, 1), optChosen.get_first_move().source.coords)
                        self.assertEqual(bestTurns, optChosen.length)
                        self.assertEqual(round(bestEcon, 5), round(optChosen.econValue, 5))
                        self.assertEqual(map.At(0, 1), optChosen.tileList[0])
                        self.assertEqual(map.At(0, 0), optChosen.tileList[1])
                        self.assertEqual(map.At(1, 0), optChosen.tileList[2])
                        self.assertEqual(map.At(2, 0), optChosen.tileList[3])
                        self.assertEqual(map.At(3, 0), optChosen.tileList[4])
                        self.assertEqual(map.At(4, 0), optChosen.tileList[5])
                        self.assertEqual(map.At(4, 1), optChosen.tileList[6])
                        if bestTurns == 7:
                            self.assertEqual(map.At(5, 1), optChosen.tileList[7])

                    except Exception as ex:
                        if debugMode:
                            self.render_flow_expansion_debug(expander, optCollection, renderAll=True)
                        raise
                    continue


                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                # otherwise just the one option
                self.assertNotEqual(0, len(opts))

                longestOpt = max(opts, key=lambda opt: opt.length)

                # 7 en caps, 10 moves, should be our best case scenario.
                self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                self.assertEqual(bestTurns, longestOpt.length)



    def test_should_not_include_separate_streams_in_same_plan(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |    |    |
aG13 b1                  M    bG1

a12  b1             b7   b1   b1
|    |    |    |    |    |    |
player_index=0
"""
        for turns, bestTurns, bestEcon, expectedPath in [
            (2, 2, 1 + 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->2,0'), # should not find using both a12s in the same plan (?)
            (1, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '0,0->1,0'),
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertNotEqual(0, len(opts))

                longestOpt = max(opts, key=lambda opt: opt.length)

                # 7 en caps, 10 moves, should be our best case scenario.
                self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                self.assertEqual(bestTurns, longestOpt.length)

    def test_should_find_most_basic_neutral_capture(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |    |    |
aG1  a2        a1   bG1
|    |    |    |    |
player_index=0
"""
        for turns in [1, 2, 3]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertEqual(1, len(opts), 'should not find invalid options')
                longestOpt = opts[0]

                # 7 en caps, 10 moves, should be our best case scenario.
                self.assertEqual(1, round(longestOpt.econValue, 5))
                self.assertEqual(1, longestOpt.length)

    def test_should_not_use_same_tiles_multiple_times_in_solution_sets(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |
     bG2
C41  a2
b2   a3
a2   aG2
|    |
player_index=0
"""
        for turns, bestTurns, planCount, bestEcon, expectedPath in [
            (1, 0, 0, 0, None), # should not find using both a12s in the same plan (?)
            (2, 2, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,2->1,0'), # OR 1,3->1,2->0,2
            (4, 2, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,2->1,0'), # OR 1,3->1,2->0,2
            (6, 2, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,2->1,0'), # OR 1,3->1,2->0,2
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertEqual(planCount, len(opts), 'should not find invalid options')
                if planCount > 0:
                    longestOpt = max(opts, key=lambda opt: opt.length)

                    # 7 en caps, 10 moves, should be our best case scenario.
                    self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                    self.assertEqual(bestTurns, longestOpt.length)

    def test_should_not_use_same_tiles_multiple_times_in_solution_sets__wider_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |
a1   bG1  b2
a1   C41  a2
a1   b2   a3
a2   a2   aG2
|    |    |
player_index=0
"""
        for turns, bestTurns, planCount, bestEcon, expectedPath in [
            (1, 0, 0, 0, None), # should not find using both a12s in the same plan (?)
            (2, 2, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,2->1,0'), # OR 1,3->1,2->0,2
            (4, 2, 1, 1 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,2->1,0'), # OR 1,3->1,2->0,2
            # Tests/test_Expansion.py::test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals
            # With physical-adjacency gather sources for starved upstream nodes the
            # 6-turn budget now funds the 5-turn chain (1,3)a2->(2,3)aG2->(2,2)a3->
            # (2,1)a2->(2,0)b2->(1,0)bG1: two captures including the enemy general,
            # strictly better than the single-capture leaf the starved stream produced.
            (6, 5, 1, 2 * IterativeExpansion.ITERATIVE_EXPANSION_EN_CAP_VAL, '1,3->2,3->2,2->2,1->2,0->1,0'),
        ]:
            with self.subTest(turns=turns):
                map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

                # if debugMode:
                #     self.render_map(map)

                self.enable_search_time_limits_and_disable_debug_asserts()
                self.begin_capturing_logging()

                opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=turns, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

                # if debugMode:
                #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
                #     simHost.queue_player_moves_str(general.player, expectedPath)
                #
                #     self.begin_capturing_logging()
                #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

                self.assertEqual(planCount, len(opts), 'should not find invalid options')
                if planCount > 0:
                    longestOpt = max(opts, key=lambda opt: opt.length)

                    # 7 en caps, 10 moves, should be our best case scenario.
                    self.assertEqual(round(bestEcon, 5), round(longestOpt.econValue, 5))
                    self.assertEqual(bestTurns, longestOpt.length)

    def test_should_flowexpand_properly_into_enemy_fog(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flowexpand_properly_into_enemy_fog___Vbdk6Ojkl---1--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=False)
        MapBase.DO_NOT_RANDOMIZE = True

        self.begin_capturing_logging()
        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=17, debugMode=debugMode, renderThresh=700, tileIslandSize=3, shouldRender=False, method=method)

        self.assertEqual(1, len(opts))
        self.assertNoDuplicateTileUse(opts)
        self.assertEqual(17, sum(1 for t in opts[0].tileSet if t.player == enemyGeneral.player))
        
        # if debugMode:
        #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
        #     simHost.queue_player_moves_str(general.player, expectedPath)
        #
        #     self.begin_capturing_logging()
        #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

    def test_should_flowexpand_properly_into_enemy_fog__long_dupes_check(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flowexpand_properly_into_enemy_fog___Vbdk6Ojkl---1--133.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 133, fill_out_tiles=False)
        MapBase.DO_NOT_RANDOMIZE = True

        self.begin_capturing_logging()
        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=37, debugMode=debugMode, renderThresh=700, tileIslandSize=3, shouldRender=True, method=method)

        self.assertGreater(len(opts), 2)
        self.assertNoDuplicateTileUse(opts)
        self.assertEqual(37, sum(opt.length for opt in opts))

    def test_should_create_a_plan_which_does_not_have_a_strange_22t_no_cap_thing_in_it(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_create_a_plan_which_does_not_have_a_strange_22t_no_cap_thing_in_it___wam3usG3Y---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        expander, optCol = self.run_army_flow_expansion_and_get_expander_and_collection(map, general, enemyGeneral, turns=50, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)
        if debugMode:
            self.render_flow_expansion_debug(expander, optCol, renderAll=True)


    def test_shouldnt_take_300ms_to_build_flow_expand(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_take_300ms_to_build_flow_expand___6vYE_GTas---1--139.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 139, fill_out_tiles=False)

        self.begin_capturing_logging()

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)

        startT = time.perf_counter()
        flowExpander = ArmyFlowExpanderV2(map)
        flowExpander.method = method
        flowExpander.use_debug_asserts = False
        flowExpander.log_debug = False
        flowResult = flowExpander.get_expansion_options(builder, general.player, enemyGeneral.player, turns=11, boardAnalysis=builder.intergeneral_analysis, territoryMap=None, negativeTiles=None)
        opts = flowResult.expansion_options
        self.assertLess(time.perf_counter() - startT, 0.06)
        if debugMode:
            self.render_flow_expansion_debug(flowExpander, flowResult, renderAll=True)


    def test_should_not_explode_on_gathercaptureplan_build_inability_to_find_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_explode_on_gathercaptureplan_build_inability_to_find_moves___hUrDIi-yl---1--117.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 117, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=117)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)


    def test_should_not_try_to_expand_1(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapData = """
|    |    |
aG1  a1
a1   b1   b1
b1   b1   bG1
|    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        # if debugMode:
        #     self.render_map(map)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=2, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        # if debugMode:
        #     simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=map, allAfkExceptMapPlayer=True)
        #     simHost.queue_player_moves_str(general.player, expectedPath)
        #
        #     self.begin_capturing_logging()
        #     winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=min(10, turns))

        self.assertEqual(0, len(opts), 'should not find any valid options')
    def test_should_not_fail_to_produce_a_GCP(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fail_to_produce_a_GCP___6NZ3PpIvT---1--141.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 141, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=141)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_attempt_to_expand_a_1_to_a_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attempt_to_expand_a_1_to_a_neutral___6NZ3PpIvT---1--64.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 64, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=64)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_produce_disconnected_tile_set_again(self):
        """
        REGRESSION TEST: FlowExpansion must not produce disconnected tile sets.

        This is a duplicate of the TileIslandBuilder test scenario that was failing
        with disconnected tile errors. The flow expansion should never produce
        a gather tile set that includes tiles from islands that aren't physically
        connected to each other.

        Previously failing scenario:
        - Border pair 296->232
        - Disconnected tiles: 4,14 (tile from one island not connected to the rest)

        The fix ensures _select_partial_gather_tiles considers adjacency to
        BOTH capture islands AND other friendly islands in the gather chain.
        """
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_rebuild_neutral_islands_in_between_normal_turns___qzA-rHHcb---1--52.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 52, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=52)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(general.player, '10,5->10,4')
        simHost.queue_player_leafmoves(enemyGeneral.player, 1)
        bot = self.get_debug_render_bot(simHost, general.player)

        # This should NOT raise an AssertionError about disconnected tiles
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_fail_to_find_flow_into_enemy_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fail_to_find_flow_into_enemy_land___MNTTgVtiIG---1--87.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 87, fill_out_tiles=True)
        enemyGeneral = self.move_enemy_general(map, enemyGeneral, 14, 0)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=87)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '10,8->10,9->14,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        # Weirdly it IS optimal to take the neutral tile first because it lets you cap one extra tile up near the enemy
        # land rather than having a 2 left in the middle of enemy land and capping an extra neutral near general instead.
        # TODO should be capturing backwards away from the general, though?
        self.assertTileDifferentialGreaterThan(-4, simHost, )


    def test_should_greedily_spend_general_army_efficiently_towards_enemy_land(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_greedily_spend_general_army_efficiently_towards_enemy_land___r-atHOGjY---1--88.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 88, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player, 4)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None  None  None  5,13->5,14->6,14')

        #proof
        # simHost.queue_player_moves_str(general.player, '7,7->7,6->8,6  1,13->5,13->5,12->6,12  8,6->8,5->9,5')
        #proof #2 but allows enemy more time to use the 6
        # simHost.queue_player_moves_str(general.player, '7,7->7,6->8,6->8,5->9,5  1,13->5,13->5,12->6,12')
        #proof #3 but worse by 1 enemy cap (so 1 less tile differential).
        # simHost.queue_player_moves_str(general.player, '1,13->5,13->5,12  7,7->7,6->8,6->8,5->9,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=12)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(6, simHost, 'Capping enemy is better?')

    def test_should_flow_expand_into_enemy_land_in_one_way_or_another_what_the_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_expand_into_enemy_land_in_one_way_or_another_what_the_fuck___NhWcLS2LN---0--82.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 82, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=82)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.tileIslandBuilder.recalculate_tile_islands(enemyGeneral)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(8, simHost, 'capping for 5 moves yields 10 though it is reasonable to take a neutral for 1 move to optimize to odd caps for 1\'s')

    def test_should_not_do_retarded_shit_instead_of_just_flowing_at_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_do_retarded_shit_instead_of_just_flowing_at_end_of_round___BFSnEeOZE---0--141.txtmap'
        MapBase.DO_NOT_RANDOMIZE = False
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 141, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=141)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        simHost.queue_player_leafmoves(enemyGeneral.player, 5)

        #proof, gets +9 econ...
        # simHost.queue_player_moves_str(general.player, '16,9->12,9  16,12->16,14->14,14')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=9)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(3, simHost, 'fucking, it is not hard to find this plan')

    def test_should_flow_where_enemy_is_likely_to_be__not_backwards(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_where_enemy_is_likely_to_be,_not_backwards___nrgqL_LnC---0--71.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 71, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=71)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwned(7, 9)


    def test_should_be_able_to_expand_through_enemy_land_surrounded_by_friendly_1s(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_expand_through_enemy_land_surrounded_by_friendly_1s___KJJW_lqPL---0--122.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 122, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=122)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=28)
        self.assertNoFriendliesKilled(map, general)


    def test_should_not_keep_rallying_general_army_behind_border_tile_when_general_can_expand_elsewhere(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_keep_rallying_general_army_behind_border_tile_when_general_can_expand_elsewhere___fNpOohe_E---1--75.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 75, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=75)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player, 8)
        #proof
        # simHost.queue_player_moves_str(general.player, '13,10->13,9->10,9->10,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=25)
        self.assertNoFriendliesKilled(map, general)
        self.assertTileDifferentialGreaterThan(24, simHost)


    def test_should_not_waste_a_bunch_of_moves_moving_from_general(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_waste_a_bunch_of_moves_moving_from_general___7aAGqaVxf---0--92.txtmap'
        MapBase.DO_NOT_RANDOMIZE = False
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')

        #proof
        # simHost.queue_player_moves_str(general.player, '9,6->10,6->10,7  12,14->12,13->13,13')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(7, simHost, 'because duh, this is a trivially easy find')

    def test_should_find_a_way_to_flow_the_11_down_and_left(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_find_a_way_to_flow_the_11_down_and_left___UOzQeTP3I---1--81.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 81, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=81)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        #proof
        # simHost.queue_player_moves_str(general.player, '7,10->7,11->2,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(7, 11)
        self.assertOwnedXY(6, 11)

    def test_should_find_a_way_to_flow_the_11_down_and_left__definitely(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_find_a_way_to_flow_the_11_down_and_left___UOzQeTP3I---1--81.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 94, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=94)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        #proof
        # simHost.queue_player_moves_str(general.player, '7,10->7,11->2,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(22, simHost, 'should flow and cap effectively. So, theres this interesting thing going on where because opp hasnt attacked yet, we think army is about to come out of the fog. So we cap down into the cubby instead of into the purple. Not really sure how to combat that effectively.')

    def test_should_find_a_way_to_flow_the_11_down_and_left__definitely_unittest(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_find_a_way_to_flow_the_11_down_and_left___UOzQeTP3I---1--81.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 94, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=94)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        #proof
        # simHost.queue_player_moves_str(general.player, '7,10->7,11->2,11')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertEqual(6, bot.expansion_plan.selected_option.length, 'should immediately know to go down and left and cap enemy land.')

    def test_should_not_bypass_enemy_land_flow_with_fake_general_flow(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_bypass_enemy_land_flow_with_fake_general_flow___YSU0D94dO---1--88.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 88, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=88)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_bypass_enemy_land_flow_with_fake_general_flow")

    def test_should_flow_32_into_enemy_land_obviously(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_32_into_enemy_land_obviously___aMujH8JM2---0--134.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 134, fill_out_tiles=True)
        # self.render_map(map)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=134)
        # self.render_map(rawMap)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwned(10, 10)
        self.assertGreater(playerMap.At(10, 10).army, 10)

    def test_should_be_able_to_use_general_for_better_cap_than_neuts_when_gen_has_3_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_be_able_to_use_general_for_better_cap_than_neuts_when_gen_has_3_army___ERyMALJ2o---0--148.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 148, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=148)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(13, 12)

    def test_should_prioritize_expanding_towards_enemy_not_neutrals(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prioritize_expanding_towards_enemy_not_neutrals___l5wrLeFK7---0--69.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 69, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=69)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True, respectTurnTimeLimitToDropMoves=False)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        # simHost.f
        #proof
        simHost.queue_player_moves_str(general.player, '1,14->4,14->4,5')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=15)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(4,9)
        self.assertOwnedXY(4,8)
        self.assertOwnedXY(4,7)

    def test_should_prioritize_expanding_towards_enemy_not_neutrals__earlier(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_prioritize_expanding_towards_enemy_not_neutrals__earlier___l5wrLeFK7---0--56.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 56, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=56)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_prioritize_expanding_towards_enemy_not_neutrals__earlier")

    def test_should_flow_general_army_when_appropriate_when_board_all_1s_except_large_tile(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_general_army_when_appropriate_when_board_all_1s_except_large_tile____VYjwj6mQ---0--85.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 85, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=85)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertLess(playerMap.At(7, 4).army, 5)

    def test_should_not_fail_to_find_flow_expansion_routes__what_the_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fail_to_find_flow_expansion_routes__what_the_fuck___fHjzkD6XM---0--484.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 484, fill_out_tiles=True)
        # general.army += 100

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=484)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(sum(1 for p in bot.last_flow_opt_collection.expansion_options if not isinstance(p, InterceptionOptionInfo) and p.length > 1), 0)

    def test_should_choose_to_hold_enemy_city_with_200_army_in_20_moves(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_fail_to_find_flow_expansion_routes__what_the_fuck___fHjzkD6XM---0--484.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 480, fill_out_tiles=True)
        # general.army += 100

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=480)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.flow_expander.log_debug = False
        playerMap = simHost.get_player_map(general.player)
        bot.armyTracker.reset_temp_tile_marked(playerMap.At(13, 2))

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=20)
        self.assertNoFriendliesKilled(map, general)

        self.assertGreater(sum(1 for p in bot.last_flow_opt_collection.expansion_options if not isinstance(p, InterceptionOptionInfo) and p.length > 1), 0)

    def test_should_not_find_delayed_enemy_city_capture_when_city_growth_outpaces_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |
aG1  a3   a1   a1   a1   a4   bC3  bG1
|    |    |    |    |    |    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=5, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        self.assertEqual(0, len(opts), 'The a3 delayed-support fixture should not produce a city capture plan because the bC3 grows too much before the gather arrives.')

    def test_should_find_delayed_enemy_city_capture_when_support_is_exactly_enough_after_city_growth(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |
aG1  a4   a1   a1   a1   a4   bC3  bG1
|    |    |    |    |    |    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=5, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        self.assertEqual(1, len(opts), 'The a4 delayed-support fixture should produce exactly one feasible city capture plan.')
        opt = opts[0]
        self.assertEqual(5, opt.length, 'The feasible delayed city capture should take five total moves.')
        self.assertEqual(8.05, round(opt.econValue, 5), 'The delayed city capture should include the base enemy capture value, the +6 city bonus, and the scaled post-capture city-army bonus.')
    def test_should_capture_bC3_and_b1_but_not_bC1_with_delayed_multi_city_support(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
aG5  a4   a1   a1   a1   a4   bC3  b1   bC1  b1   bG1
|    |    |    |    |    |    |    |    |    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=7, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        self.assertEqual(1, len(opts), 'The aG5 delayed multi-city fixture should produce exactly one feasible plan.')
        opt = opts[0]
        self.assertEqual(7, opt.length, 'The feasible aG5 delayed plan should stop after capturing bC3 and the following b1.')
        self.assertEqual(14.1, round(opt.econValue, 5), 'The aG5 delayed plan should include the base capture value, the +6 city bonus, and the scaled post-capture city-army bonus.')

        simMap, simGeneral, simEnemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)
        simHost = GameSimulatorHost(simMap, player_with_viewer=simGeneral.player, playerMapVision=simMap, allAfkExceptMapPlayer=True, respectTurnTimeLimitToDropMoves=False)
        simHost.queue_player_moves_str(simGeneral.player, '0,0->1,0->2,0->3,0->4,0->5,0->6,0->7,0')
        simHost.queue_player_moves_str(simEnemyGeneral.player, 'None')
        simHost.run_sim(run_real_time=False, turn_time=0.01, turns=8)

        self.assertEqual(simGeneral.player, simMap.At(6, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(7, 0).player)
        self.assertNotEqual(simGeneral.player, simMap.At(8, 0).player)

    def test_should_capture_bC1_as_well_when_delayed_multi_city_support_is_high_enough(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
aG8  a4   a1   a1   a1   a4   bC3  b1   bC1  b1   bG1
|    |    |    |    |    |    |    |    |    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=8, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        self.assertEqual(1, len(opts), 'The aG8 delayed multi-city fixture should produce exactly one feasible plan.')
        opt = opts[0]
        self.assertEqual(8, opt.length, 'The feasible aG8 delayed plan should reach the second enemy city.')
        self.assertEqual(23.15, round(opt.econValue, 5), 'The aG8 delayed plan should include both +6 city bonuses and the scaled post-capture city-army bonus.')

        simMap, simGeneral, simEnemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)
        simHost = GameSimulatorHost(simMap, player_with_viewer=simGeneral.player, playerMapVision=simMap, allAfkExceptMapPlayer=True, respectTurnTimeLimitToDropMoves=False)
        simHost.queue_player_moves_str(simGeneral.player, '0,0->1,0->2,0->3,0->4,0->5,0->6,0->7,0->8,0')
        simHost.queue_player_moves_str(simEnemyGeneral.player, 'None')
        simHost.run_sim(run_real_time=False, turn_time=0.01, turns=9)

        self.assertEqual(simGeneral.player, simMap.At(6, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(7, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(8, 0).player)




    def test_should_capture_b1_after_bC1_when_delayed_multi_city_support_is_extremely_high(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapData = """
|    |    |    |    |    |    |    |    |    |    |
aG10 a4   a1   a1   a1   a4   bC3  b1   bC1  b1   bG1
|    |    |    |    |    |    |    |    |    |    |
player_index=0
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)

        self.enable_search_time_limits_and_disable_debug_asserts()
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(map, general, enemyGeneral, turns=9, debugMode=debugMode, renderThresh=700, tileIslandSize=5, shouldRender=False, method=method)

        self.assertEqual(1, len(opts), 'The aG10 delayed multi-city fixture should produce exactly one feasible plan.')
        opt = opts[0]
        self.assertEqual(9, opt.length, 'The feasible aG10 delayed plan should reach the b1 after the second enemy city.')
        self.assertEqual(24.2, round(opt.econValue, 5), 'The aG10 delayed plan should include both +6 city bonuses and the scaled post-capture city-army bonus through the tile after bC1.')

        simMap, simGeneral, simEnemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)
        simHost = GameSimulatorHost(simMap, player_with_viewer=simGeneral.player, playerMapVision=simMap, allAfkExceptMapPlayer=True, respectTurnTimeLimitToDropMoves=False)
        simHost.queue_player_moves_str(simGeneral.player, '0,0->1,0->2,0->3,0->4,0->5,0->6,0->7,0->8,0->9,0')
        simHost.queue_player_moves_str(simEnemyGeneral.player, 'None')
        simHost.run_sim(run_real_time=False, turn_time=0.01, turns=10)

        self.assertEqual(simGeneral.player, simMap.At(6, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(7, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(8, 0).player)
        self.assertEqual(simGeneral.player, simMap.At(9, 0).player)

    def test_should_not_explode_infeasable(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_explode_infeasable___To0kSs1QW---1--203.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 203, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=203)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        bot.flow_expander.log_debug = False
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_should_not_pull_2_backwards_against_the_flow_node_arrows__wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_pull_2_backwards_against_the_flow_node_arrows__wtf___dG6GRZJrU---1--61.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 61, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=61)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=2)
        self.assertNoFriendliesKilled(map, general)
        self.assertOwnedXY(0, 11)

    def test_should_not_attack_with_general_first_when_could_easily_spend_everything_in_one_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_attack_with_general_first_when_could_easily_spend_everything_in_one_round___1I-QDnpNi---1--71.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 71, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=71)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Tests/test_Expansion.py::test_should_expand_into_enemy_land_down_attack_line_not_east_neutrals
        # The upstream gather stream now walks physical friendly adjacency when a
        # border node's routed inflow dead-ends on a non-friendly transit island
        # (here 674@(10,7) is fed only by neutral 396@(10,6)). That recovers the
        # corridor + general gather chain into the (10,7)->(10,8) attack line, so
        # the knapsack funds a ~17-turn, ~29-econ drive at the enemy general
        # instead of starving to leaf moves. The general still moves only AFTER
        # peripheral expansion (t74, not first): gather 16,5->16,4, two leaf
        # captures, then the stack marches.
        simHost.set_move_assertions([
            (map.At(16, 5), map.At(16, 4)),
            (map.At(14, 8), map.At(13, 8)),
            (map.At(13, 8), map.At(13, 9)),
            (map.At(16, 4), map.At(15, 4)),
            (map.At(15, 4), map.At(14, 4)),
        ], general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_should_flow_general_to_meet_enemy_army_who_hasnt_attacked_yet(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_general_to_meet_enemy_army_who_hasnt_attacked_yet___Nfzt7BNGF---0--130.txtmap'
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

    def test_should_flow_to_enemy_land_not_change_mind_and_flow_neutral(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_to_enemy_land_not_change_mind_and_flow_neutral___IBT1OnySb---1--92.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 92, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=92)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=8)
        self.assertNoFriendliesKilled(map, general)

    def test_should_flow_all_army_together_into_core_choke_area(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_all_army_together_into_core_choke_area___ves6WmvLS---0--228.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 228, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=228)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        #proof
        # simHost.queue_player_moves_str(general.player, '17,5->17,6->15,6')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(playerMap.At(15,6).army, 110)

    def test_should_use_all_of_your_fucking_army_what_the_actual_fucking_fuck(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_all_of_your_fucking_army_what_the_actual_fucking_fuck___fjsd8Ttie---1--126.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 126, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=126)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        self.assertGreater(playerMap.At(13, 3).army, 40)

    def test_should_use_all_of_your_fucking_army_round_2_electric_boogaloo(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_all_of_your_fucking_army_round_2_electric_boogaloo___AKbuZXaBX---1--63.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 63, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=63)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=False)
        simHost.queue_player_leafmoves(enemyGeneral.player)
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(14, 16)
        self.assertOwnedXY(13, 17)
        self.assertOwnedXY(13, 18)


    def test_should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2_electric_boogaloo(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2_electric_boogaloo___AKbuZXaBX---1--76.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 76, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=76)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2_electric_boogaloo")

    def test_should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2___LGQTx5g61---1--72.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 72, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=72)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_use_all_of_your_fucking_army_round_2_electric_boogaloo_2")

    def test_should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap__shorter_should_leafmove(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap___J09nXVIEh---1--121.txtmap'

        for enQueuesExpansions in [False, True]:
            with self.subTest(enQueuesExpansions=enQueuesExpansions):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
                if enQueuesExpansions:
                    simHost.queue_player_leafmoves(enemyGeneral.player)

                # theory crafting, the opponent should either be taking neutrals behind the choke, or be attacking through the choke near end of round.
                #  So we'd want to meet at the choke no more than 8 moves before end of round probably?
                #  In this short scenario FOR SURE we just expand and move to the choke super late, so shouldn't move off general within 10 moves at all
                #proof
                # simHost.queue_player_moves_str(general.player, '10,15->11,15  10,16->11,16  11,18->12,18  12,17->12,16  10,20->11,20  11,19->12,19  13,16->13,17->15,17  8,17->5,17  11,17->9,17  8,19->9,19->9,14->11,14')

                # from a safety calculation perspective,
                # OPPONENT MADE TWO WASTED MOVES THIS ROUND THAT THE BOT ASSUMES WERE USEFUL MOVES
                #   (gathering a 2 just to expand to neutral, could have directly expanded, and missing first move of round).
                # So opponent COULD have gathered 2 more 2s here based on what we saw.
                # SO:
                # ON TURN 131, OPPONENT COULD HAVE 39 ARMY ON 10,14, THEORETICALLY 41 WITHOUT MOVE WASTE
                # ON TURN 136, OPPONENT COULD HAVE 47 ARMY ON 10,14, THEORETICALLY 49 WITHOUT MOVE WASTE
                # ON TURN 129, OPPONENT COULD HAVE THEORETICALLY 38 ARMY ON 10,14 (if they were just 2 moves ahead they'd launch with 1 less general army).

                # So we should expect a threat of 20 army next to our general turn 135, 23 on 137, 31 on 142 (if went down instead of to 10,14).
                # We defend this by just sitting on general by a whopping 14 army already, so we are very safe right now.

                bot = self.get_debug_render_bot(simHost, general.player)
                bot.info_render_gather_values = True
                bot.info_render_enemy_vision_data = False
                bot.info_render_flow_expand = True
                bot.info_render_tile_islands = False
                playerMap = simHost.get_player_map(general.player)

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=10)
                self.assertNoFriendliesKilled(map, general)

                self.assertTileDifferentialGreaterThan(-1, simHost, 'should try to catch up to enemy leaf expansion')

                if not enQueuesExpansions:
                    self.assertTileDifferentialGreaterThan(6, simHost, 'should make a bunch of leaf moves to catch up and get ahead on land before considering launching down the main launch')

                self.assertGreater(general.army, 28, 'should not move off the general yet, probably not on a normal map and DEFINITELY not through a forced choke')

                self.assertOwned(enemyGeneral.player, playerMap.At(11, 12), 'Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')
                self.assertOwned(enemyGeneral.player, playerMap.At(11, 13), 'Lesser - Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')

    def test_should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap__mid_length_should_not_cap_en_tiles_yet(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap___J09nXVIEh---1--121.txtmap'

        for enQueuesExpansions in [True, False]:
            with self.subTest(enQueuesExpansions=enQueuesExpansions):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=not enQueuesExpansions)
                if enQueuesExpansions:
                    simHost.queue_player_leafmoves(enemyGeneral.player)

                # proof
                # simHost.queue_player_moves_str(general.player, '10,15->11,15  10,16->11,16  11,18->12,18  12,17->12,16  10,20->11,20  11,19->12,19  13,16->13,17->15,17  8,17->5,17  11,17->9,17  8,19->9,19->9,14->11,14')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)
                # theory crafting, the opponent should either be taking neutrals behind the choke, or be attacking through the choke near end of round.
                #  So we'd want to meet at the choke no more than 8 moves before end of round probably?

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
                self.assertNoFriendliesKilled(map, general)

                self.assertOwned(enemyGeneral.player, playerMap.At(11, 12), 'Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')
                self.assertOwned(enemyGeneral.player, playerMap.At(11, 13), 'Lesser - Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')

    def test_should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap__longer_should_reach_enemy_tiles_but_not_breach_choke(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap___J09nXVIEh---1--121.txtmap'

        for enQueuesExpansions in [True, False]:
            with self.subTest(enQueuesExpansions=enQueuesExpansions):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=not enQueuesExpansions)
                if enQueuesExpansions:
                    simHost.queue_player_leafmoves(enemyGeneral.player)

                # proof
                # simHost.queue_player_moves_str(general.player, '10,15->11,15  10,16->11,16  11,18->12,18  12,17->12,16  10,20->11,20  11,19->12,19  13,16->13,17->15,17  8,17->5,17  11,17->9,17  8,19->9,19->9,14->11,14')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)
                # theory crafting, the opponent should either be taking neutrals behind the choke, or be attacking through the choke near end of round.
                #  So we'd want to meet at the choke no more than 8 moves before end of round probably?

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=23)
                self.assertNoFriendliesKilled(map, general)

                self.assertOwned(general.player, playerMap.At(9, 14), 'Should have captured these by this point, though')
                self.assertOwned(general.player, playerMap.At(10, 14), 'Should have captured these by this point, though')

                self.assertOwned(enemyGeneral.player, playerMap.At(11, 12), 'Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')
                self.assertOwned(enemyGeneral.player, playerMap.At(11, 13), 'Lesser - Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')

    def test_should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap__full_round_should_breach_choke_at_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_handle_expanding_behind_choke_effectively_rather_than_crossing_choke_boundary_into_obvious_recap___J09nXVIEh---1--121.txtmap'

        for enQueuesExpansions in [True, False]:
            with self.subTest(enQueuesExpansions=enQueuesExpansions):
                map, general, enemyGeneral = self.load_map_and_generals(mapFile, 121, fill_out_tiles=True)

                rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=121)

                self.enable_search_time_limits_and_disable_debug_asserts()
                simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=not enQueuesExpansions)
                if enQueuesExpansions:
                    simHost.queue_player_leafmoves(enemyGeneral.player)

                # proof
                # simHost.queue_player_moves_str(general.player, '10,15->11,15  10,16->11,16  11,18->12,18  12,17->12,16  10,20->11,20  11,19->12,19  13,16->13,17->15,17  8,17->5,17  11,17->9,17  8,19->9,19->9,14->11,14')

                bot = self.get_debug_render_bot(simHost, general.player)
                playerMap = simHost.get_player_map(general.player)
                # theory crafting, the opponent should either be taking neutrals behind the choke, or be attacking through the choke near end of round.
                #  So we'd want to meet at the choke no more than 8 moves before end of round probably?

                self.begin_capturing_logging()
                winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=27) # 2 moves before end of round, should move through choke by then
                self.assertNoFriendliesKilled(map, general)

                self.assertOwned(general.player, playerMap.At(11, 12), 'Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')
                self.assertOwned(general.player, playerMap.At(11, 13), 'Lesser - Attacking past this (before last few moves of round) is super pointless especially if we know the opponent has been saving army.')

    def test_should_flow_expand_and_not_sit_there_failing_timing_gather(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and False
        mapFile = 'GameContinuationEntries/should_flow_expand_and_not_sit_there_failing_timing_gather___iHG82keVa---1--125.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 125, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=125)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

    def test_should_flow_expand_and_not_sit_there_failing_timing_gather__2(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_expand_and_not_sit_there_failing_timing_gather___iHG82keVa---1--100.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 100, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=100)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '5,13->5,12')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_flow_expand_and_not_sit_there_failing_timing_gather")

    def test_should_do_sane_things_to_finish_out_the_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_do_sane_things_to_finish_out_the_round___5EMSUmCyV---0--294.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 294, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=294)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '6,4->9,4->9,2')

        #proof
        # simHost.queue_player_moves_str(general.player, '1,12->1,11->2,11->2,9')

        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        self.assertTileDifferentialGreaterThan(21, simHost, 'because fucking duh?')

    def test_should_not_loop_gathering_the_same_city_instead_of_pulling_left_side_to_right_line(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_loop_gathering_the_same_city_instead_of_pulling_left_side_to_right_line___5EMSUmCyV---0--261.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 261, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=261)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.skipTest("TODO add asserts for should_not_loop_gathering_the_same_city_instead_of_pulling_left_side_to_right_line")

    def test_should_produce_round_plan_from_pure_flow_expansion_that_utilizes_all_tiles_when_all_tiles_utilizeable(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_produce_round_plan_from_pure_flow_expansion_that_utilizes_all_tiles_when_all_tiles_utilizeable___mnFX5JutF---0--50.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 50, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=50)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # simHost.queue_player_moves_str(general.player, '17,16->17,15')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertAllNonOnePlayerTilesUsedInRoundPlan(bot, general, playerMap)
        self.assertGreater(bot.last_flow_opt_collection.total_econ, 22)

    def test_should_not_keep_requeueing_from_general_when_have_other_options_later(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_keep_requeueing_from_general_when_have_other_options_later___XVjMU7Et9---0--73.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 73, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=73)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, 'None')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(10, 13)
        self.assertLess(10, playerMap.At(10, 13).army)

    def test_should_not_keep_requeueing_from_general_when_have_other_options_later__wtf(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_keep_requeueing_from_general_when_have_other_options_later__wtf___XVjMU7Et9---0--72.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(mapFile, 72, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=72)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(general.player, '4,17->4,18')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=6)
        self.assertNoFriendliesKilled(map, general)

        self.assertOwnedXY(10, 13)
        self.assertLess(10, playerMap.At(10, 13).army)

    def test_shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city___1v_B408Lz---1--177.txtmap'
        trueMapFile = 'GameContinuationEntries/shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city___1v_B408Lz---1--177.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 177, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=177)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 25 turns after turn 177
        simHost.queue_player_moves_str(0, '16,13->17,13  5,21->5,20->5,19  4,18->4,19->5,19->6,19->6,18->6,17->5,17->5,16->4,16->4,15->4,14->3,14->3,13->2,13->2,12->2,11->2,10->2,9->2,8->2,7->2,6->2,5  5,14->5,15')  # replay moves: imp25
        # simHost.queue_player_moves_str(general.player, '4,4->4,3  4,0->4,1->4,2->4,3->5,3->6,3->7,3->8,3->9,3->10,3->11,3->12,3->13,3->14,3->14,4->14,5->14,6  3,9->3,10  1,11->2,11  1,12->0,12  3,10->2,10  7,7->8,7  7,6->8,6  1,0->1,1')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The undiscovered "enemy city" the bot predicts at (12,10) is actually a
        # mountain on the true map, and enemy land only verifiably reaches it from
        # the enemy side (12,11). The bot must not stream its top-row 2s across 20
        # turns of neutral fog to "capture" it through the unconfirmed (12,9)
        # approach; it should flow the (5,17) 17-stack into the confirmed enemy
        # tiles instead, then gather left against imp25's incoming stack.
        # proof
        # simHost.queue_player_moves_str(general.player, '5,17->6,17->6,18->6,19  none  none  0,3->1,3  1,0->1,1')
        simHost.set_move_assertions([
            (map.At(5, 17), map.At(6, 17)),
            map.At(6, 18),
            # Timing wobble: the bot either captures 6,19 first or makes a
            # one-tile excursion to 7,18 (threat check toward imp25's incoming
            # stack); both stay on the real enemy-land route, not the phantom
            # city.
            (map.At(6, 18), [map.At(6, 19), map.At(7, 18)]),
            # Timing wobble: observed follow-ups are the excursion return
            # (7,18->6,18), the capture retreat (6,19->6,18), or the left-side
            # defensive gather (0,3->1,3) against the incoming stack.
            (None, [map.At(6, 18), map.At(1, 3)]),
            # And then it either resumes the capture flow (6,19), keeps
            # retreating toward 7,18, or continues the gather (1,0->1,1).
            (None, [map.At(6, 19), map.At(7, 18), map.At(1, 1)]),
        ])

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertNotEqual(general.player, playerMap.At(12, 10).player)


    # ------------------------------------------------------------------
    # Directed-repair / INFEASIBLE-feasibility unit tests.
    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_not_throw_ortools_infeasible_on_flow_expansion
    # is the continuation-level repro; these are the fast direct-builder versions.
    # ------------------------------------------------------------------

    @staticmethod
    def _build_map_string(rows: list[list[str]]) -> str:
        width = len(rows[0])
        headerFooter = '|' + '    |' * (width - 1)
        lines = [headerFooter]
        for row in rows:
            lines.append(''.join(cell.ljust(5) for cell in row).rstrip())
        lines.append(headerFooter)
        return '\n'.join(lines)

    def _build_expander_for_rows(self, rows: list[list[str]]):
        """Build map/builder/expander directly for a small ascii map; no game simulation."""
        mapData = self._build_map_string(rows)
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=False)
        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)
        expander = ArmyFlowExpanderV2(map)
        expander.method = method
        expander.target_team = map.team_ids_by_player_index[enemyGeneral.player]
        expander.enemy_general = enemyGeneral
        return map, general, enemyGeneral, builder, expander

    def test_directed_repair_initial_scc_demand_deficit_and_view_info(self):
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_not_throw_ortools_infeasible_on_flow_expansion:
        # the (2,1)/(1,2)/(1,3)/(2,3) neutral pocket plus the friendly a3 at (2,2) is entirely
        # surrounded by friendly main land; blocking every entrance arc directionally INTO the
        # pocket makes it an initial SCC with net -2 demand, which used to solve INFEASIBLE.
        rows = [
            ['aG1', 'a5', 'a1', 'b1', 'bG1'],
            ['a1',  'a1', '',   'M',  'b1'],
            ['M',   '',   'a3', 'M',  'b1'],
            ['M',   '',   '',   'M',  'b1'],
        ]
        self.begin_capturing_logging()

        # Healthy control: no threat blocks, no repair, no viewInfo line.
        map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
        healthy_view_info = ViewInfo(None, map)
        expander._ensure_flow_graph_exists(builder, turns=50, view_info=healthy_view_info)
        self.assertFalse(expander.flow_graph.infeasible_repair_triggered)
        self.assertFalse(any(line.startswith('FE flow repair:') for line in healthy_view_info.infoLines))

        # Blocked: every entrance into the pocket is one-way threat-blocked.
        map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
        tile11 = map.At(1, 1)
        tile20 = map.At(2, 0)
        block11 = ThreatBlockInfo(tile11, amount_needed_to_block=1)
        block11.add_blocked_destination(map.At(2, 1))
        block11.add_blocked_destination(map.At(1, 2))
        block20 = ThreatBlockInfo(tile20, amount_needed_to_block=1)
        block20.add_blocked_destination(map.At(2, 1))
        expander.threat_blocking_tiles = {tile11: block11, tile20: block20}
        view_info = ViewInfo(None, map)
        # Must not raise OrToolsSolveError: the condensation-DAG min-cut repair injects the
        # starved pocket from the fake node.
        expander._ensure_flow_graph_exists(builder, turns=50, view_info=view_info)

        flow_graph = expander.flow_graph
        self.assertTrue(flow_graph.infeasible_repair_triggered)
        # The inject anchor must be the friendly a3 island inside the pocket (the
        # friendly-facing anchor), not one of the neutral pocket islands.
        a3_island = builder.tile_island_lookup.raw[map.At(2, 2).tile_index]
        self.assertEqual({a3_island.unique_id}, flow_graph.infeasible_repair_sink_islands)
        self.assertEqual(set(), flow_graph.infeasible_repair_source_islands)
        self.assertTrue(
            any(line.startswith('FE flow repair:') for line in view_info.infoLines),
            f'expected an FE flow repair viewInfo line, got: {view_info.infoLines}')

    def test_directed_repair_terminal_scc_surplus_points_toward_enemy(self):
        # The friendly a15/N1/a10 pocket in the middle of the corridor can receive flow but
        # cannot send any out (both exits one-way threat-blocked), trapping +23 net supply in
        # a terminal SCC. The repair must drain ONLY at the a10 island bordering enemy land,
        # so interior islands flow towards enemy land along the real border instead of every
        # source draining in place.
        rows = [
            ['aG1', 'a1', 'N1', 'a15', 'N1', 'a10', 'b1', 'bG1'],
        ]
        self.begin_capturing_logging()
        map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
        tile30 = map.At(3, 0)
        tile50 = map.At(5, 0)
        block30 = ThreatBlockInfo(tile30, amount_needed_to_block=15)
        block30.add_blocked_destination(map.At(2, 0))
        block50 = ThreatBlockInfo(tile50, amount_needed_to_block=10)
        block50.add_blocked_destination(map.At(6, 0))
        expander.threat_blocking_tiles = {tile30: block30, tile50: block50}
        view_info = ViewInfo(None, map)
        expander._ensure_flow_graph_exists(builder, turns=50, view_info=view_info)

        flow_graph = expander.flow_graph
        self.assertTrue(flow_graph.infeasible_repair_triggered)
        a10_island = builder.tile_island_lookup.raw[tile50.tile_index]
        a15_island = builder.tile_island_lookup.raw[tile30.tile_index]
        self.assertEqual(
            {a10_island.unique_id}, flow_graph.infeasible_repair_source_islands,
            'only the enemy-closest pocket island may drain; interior islands must flow towards enemy land')
        self.assertNotIn(a15_island.unique_id, flow_graph.infeasible_repair_source_islands)
        self.assertEqual(set(), flow_graph.infeasible_repair_sink_islands)

    def test_directed_repair_multi_scc_chain_cut(self):
        # Chain topology: SCC_A(a3, +2) -> SCC_B(five neutral blanks, -5) -> main. Two one-way
        # threat barriers (x1 -> x0 and x6 -> x5) remove every backward arc, so B can only be
        # fed the 2 army A exports while its remaining 3 demand is unreachable from main --
        # a cut the old single-terminal-SCC repair could not see. The condensation-DAG min-cut
        # repair must solve it cleanly.
        rows = [
            ['a3', '', '', '', '', '', 'b1', 'bG1', 'a1', 'aG1'],
        ]
        self.begin_capturing_logging()
        map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
        tile10 = map.At(1, 0)
        tile60 = map.At(6, 0)
        block10 = ThreatBlockInfo(tile10, amount_needed_to_block=1)
        block10.add_blocked_destination(map.At(0, 0))
        block60 = ThreatBlockInfo(tile60, amount_needed_to_block=1)
        block60.add_blocked_destination(map.At(5, 0))
        expander.threat_blocking_tiles = {tile10: block10, tile60: block60}
        view_info = ViewInfo(None, map)
        # Must not raise OrToolsSolveError.
        expander._ensure_flow_graph_exists(builder, turns=50, view_info=view_info)

        flow_graph = expander.flow_graph
        self.assertTrue(flow_graph.infeasible_repair_triggered)
        self.assertGreater(len(flow_graph.infeasible_repair_sink_islands), 0)
        self.assertTrue(
            any(line.startswith('FE flow repair:') for line in view_info.infoLines),
            f'expected an FE flow repair viewInfo line, got: {view_info.infoLines}')

    def test_prune_obstacle_walled_pocket_from_flow_graph(self):
        # The neutral pocket at (3,1)/(3,2) is walled off behind mountains and the costly
        # neutral N40 at (2,1): the pathable flood crosses the costly neutral so the pocket
        # IS in pathable_tiles, but the costly tile forms no island, so the pocket's island
        # component contains zero friendly islands and must be pruned from the flow graph
        # entirely rather than fed impossible demand or routed through obstacles.
        rows = [
            ['aG1', 'a5', 'a1',  'M', 'b1', 'bG1'],
            ['a1',  'a1', 'N40', '',  'M',  'b1'],
            ['a1',  'a1', 'M',   '',  'M',  'b1'],
            ['a1',  'a1', 'M',   'M', 'M',  'b1'],
        ]
        self.begin_capturing_logging()
        map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
        expander._ensure_flow_graph_exists(builder, turns=50)

        pocket_tile_one = map.At(3, 1)
        pocket_tile_two = map.At(3, 2)
        # The scenario only tests the component prune if the pocket survived the pathable check.
        self.assertIn(pocket_tile_one, map.pathable_tiles)
        self.assertIn(pocket_tile_two, map.pathable_tiles)
        pocket_island_one = builder.tile_island_lookup.raw[pocket_tile_one.tile_index]
        pocket_island_two = builder.tile_island_lookup.raw[pocket_tile_two.tile_index]
        self.assertIsNotNone(pocket_island_one)
        self.assertIsNotNone(pocket_island_two)

        graph_data = expander._ortools_finder.graph_data_no_neut
        self.assertNotIn(pocket_island_one.unique_id, graph_data.demand_lookup)
        self.assertNotIn(pocket_island_two.unique_id, graph_data.demand_lookup)
        graph_node_ids = set(graph_data.idx_to_node.values())
        self.assertNotIn(pocket_island_one.unique_id, graph_node_ids)
        self.assertNotIn(-pocket_island_one.unique_id, graph_node_ids)
        self.assertNotIn(pocket_island_two.unique_id, graph_node_ids)
        self.assertNotIn(-pocket_island_two.unique_id, graph_node_ids)
        arc_node_ids = set()
        for start, end in zip(graph_data.start_nodes, graph_data.end_nodes):
            arc_node_ids.add(graph_data.idx_to_node[int(start)])
            arc_node_ids.add(graph_data.idx_to_node[int(end)])
        self.assertNotIn(pocket_island_one.unique_id, arc_node_ids)
        self.assertNotIn(-pocket_island_one.unique_id, arc_node_ids)
        self.assertNotIn(pocket_island_two.unique_id, arc_node_ids)
        self.assertNotIn(-pocket_island_two.unique_id, arc_node_ids)

    def test_core_sink__preserves_high_army_gather_tiers_and_credits_regen(self):
        # The enemy-core hard sink must keep high-army core-attacking gather tiers alive
        # through Phase 3 instead of pruning them in favor of the tiny-army denser poke,
        # and friendly city/general regen over gather turns must be credited into surplus.
        from Gather.GatherCaptureGroupKnapsacker import EnemyCoreSinkConfig
        rows = [
            ['aG1', 'a30', 'a5', 'a5', 'a5', 'a5', 'aC5', 'a2', 'b1', 'b1', 'bG1'],
        ]
        self.begin_capturing_logging()

        def build_lookup_tables():
            map, general, enemyGeneral, builder, expander = self._build_expander_for_rows(rows)
            expander._ensure_flow_graph_exists(builder, turns=50)
            target_crossable = expander._detect_target_crossable_friendly_islands(
                builder, expander.flow_graph, expander.team, expander.target_team)
            border_pairs = expander._enumerate_border_pairs(
                expander.flow_graph, builder, expander.team, expander.target_team, target_crossable)
            lookup_tables = expander._process_flow_into_flow_army_turns(
                border_pairs, expander.flow_graph, target_crossable, 50)
            return map, enemyGeneral, expander, lookup_tables

        def gather_tiers_by_capture(lookup_tables):
            tiers = {}
            for lookup_table in lookup_tables:
                for enriched in lookup_table.enriched_capture_entries:
                    key = id(enriched.capture_entry.included_target_flow_nodes) if enriched.capture_entry.included_target_flow_nodes else enriched.capture_entry.turns
                    tiers.setdefault(enriched.capture_entry.turns, set()).add(enriched.gather_entry.turns)
            return tiers

        # Baseline without the sink: core-attacking captures only keep their minimum gather support.
        map, enemyGeneral, expander, lookup_tables = build_lookup_tables()
        expander._postprocess_flow_stream_gather_capture_lookup_pairs(lookup_tables)
        baseline_max_gather_turns = 0
        baseline_max_gathered = 0
        for lookup_table in lookup_tables:
            for enriched in lookup_table.enriched_capture_entries:
                baseline_max_gather_turns = max(baseline_max_gather_turns, enriched.gather_entry.turns)
                baseline_max_gathered = max(baseline_max_gathered, enriched.gather_entry.gathered_army)

        # With the sink active on the enemy tiles: high-army tiers must survive.
        map, enemyGeneral, expander, lookup_tables = build_lookup_tables()
        enemy_tiles = frozenset(t for t in map.players[enemyGeneral.player].tiles)
        expander.enemy_core_play_area = enemy_tiles
        expander.enemy_core_sink = EnemyCoreSinkConfig(
            sink_by_meeting_turn={20: 25, 24: 25, 28: 25, 32: 25, 36: 25},
            econ_bonus=10.0)
        expander._postprocess_flow_stream_gather_capture_lookup_pairs(lookup_tables)
        sink_max_gathered = 0
        sink_gather_entries = []
        for lookup_table in lookup_tables:
            for enriched in lookup_table.enriched_capture_entries:
                sink_max_gathered = max(sink_max_gathered, enriched.gather_entry.gathered_army)
                sink_gather_entries.append(enriched.gather_entry)

        self.assertGreater(
            sink_max_gathered, baseline_max_gathered,
            f'core sink should preserve higher-army gather tiers than the no-sink baseline '
            f'(sink={sink_max_gathered} vs baseline={baseline_max_gathered})')

        # Friendly city/general regen over gather turns is credited: the deepest gather
        # tier walks back through aC5 and aG1, so its credit must be positive.
        deepest = max(sink_gather_entries, key=lambda g: g.turns)
        regen = expander._calculate_friendly_gather_regen_credit(deepest)
        self.assertGreater(regen, 0, 'friendly city/general regen over gather turns must be credited')


# 51f, 72p, 5ig as of cleaning up all the hyperverbose logs. Still in the middle of figuring out why flow expand routes like dogshit
# 65f, 79p, 6ig - 26-07-08 v rolled back, baseline.
# 63f, 81p, 6ig - 26-07-08 after tweaks for the test_builds_flow_plan_gathering_through_neutral_border_crossings stuff by claude
# 63f, 81p, 6ig - 26-07-08 after including cpsat config shit (but leaving it supposedly on the existing defaults but explicit)
# 53f, 2e, 42p, 6ig - 11/19 before pct85-scaled knapsack freed-turn tiebreak
# 53f, 2e, 42p, 6ig - 11/19 after pct85-scaled knapsack freed-turn tiebreak - identical failure set incl. subtest params, zero new failures
# 50f, 2e, 45p, 6ig - 12/4 pre-change baseline before knapsack-plan-persistence (re-injecting last-turn selected expansion options)
