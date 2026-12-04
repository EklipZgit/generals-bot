import typing

from Algorithms.TileIslandBuilder import TileIslandBuilder
from base.client.map import MapBase, Tile
from Behavior.FlowAnalyzer import FlowAnalyzer, FlowAnalysisContext
from BotModules.BotRendering import BotRendering
from Models.Move import Move
from PerformanceTimer import PerformanceTimer
from Sim.GameSimulator import GameSimulatorHost
from Tests.TestBase import TestBase
from bot_ek0x45 import EklipZBot


class FlowAnalyzerTests(TestBase):
    """
    Tests for Behavior/FlowAnalyzer.py - the land-efficiency flow graph that
    determines which tiles MUST be gathered in the same batch to avoid
    orphaning large tiles. See ECONOMY_README.md for the economic axioms.

    The continuation fixture should_force_dead_end_gather_before_only_exit___8rl7QQlMn---0--321
    is the turn-321 board the feature was designed around: the 5 on (14,3)
    dead-ends through (14,4), and the (3,3) 4 has the attack line
    3,3 -> 3,4 -> 3,5 -> 4,5 -> 5,5 into the main enemy body.
    """

    def get_debug_render_bot(self, simHost: GameSimulatorHost, player: int = -2) -> EklipZBot:
        bot = super().get_debug_render_bot(simHost, player)
        # Enable the FlowAnalyzer min/max overlay and silence tile-text overlays
        # that compete for the same grid spots in render tests.
        bot.info_render_flow_analysis = True
        bot.info_render_army_emergence_values = False
        bot.info_render_enemy_vision_data = False
        bot.info_render_general_prediction_spawn_fairness_weights = False
        bot.info_render_general_prediction_emergence_locality_weights = False
        bot.info_render_board_analysis_zones = False
        bot.info_render_defense_spanning_tree = False
        bot.info_render_flow_expand = False
        return bot

    def build_analyzer(
            self,
            map: MapBase,
            targetPlayer: int,
            expectedGeneral: Tile | None = None,
            is_all_in: bool = False,
            contestable_cities: typing.List[Tile] | None = None,
            cutoff: float = FlowAnalyzer.DEFAULT_EFFICIENCY_CUTOFF
    ) -> FlowAnalyzer:
        """Constructs TileIslandBuilder + FlowAnalyzer on `map` and runs the full three-pass rebuild."""
        tileIslandBuilder = TileIslandBuilder(map, None)
        # Some synthetic maps intentionally isolate tiles (e.g. a tucked-away
        # aG); the island coverage verify is not under test here.
        tileIslandBuilder.log_debug = False
        tileIslandBuilder.use_debug_asserts = False
        tileIslandBuilder.recalculate_tile_islands(enemyGeneralExpectedLocation=expectedGeneral)
        analyzer = FlowAnalyzer(map, tileIslandBuilder, PerformanceTimer())
        analyzer.efficiency_cutoff = cutoff
        analyzer.recalculate(FlowAnalysisContext(
            target_player=targetPlayer,
            target_player_expected_general_location=expectedGeneral,
            is_all_in=is_all_in,
            contestable_enemy_cities=list(contestable_cities) if contestable_cities is not None else [],
            overkill_leeway=FlowAnalyzer.get_overkill_leeway(map.turn)))
        return analyzer

    def test_should_force_dead_end_gather_before_only_exit(self):
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_force_dead_end_gather_before_only_exit___8rl7QQlMn---0--321.txtmap'
        map, general = self.load_map_and_general(mapFile, turn=321, respect_undiscovered=True)

        # proof of the fixture state the analysis depends on
        t143 = map.GetTile(14, 3)
        t144 = map.GetTile(14, 4)
        t145 = map.GetTile(14, 5)
        t33 = map.GetTile(3, 3)
        t34 = map.GetTile(3, 4)
        t35 = map.GetTile(3, 5)
        t36 = map.GetTile(3, 6)
        t45 = map.GetTile(4, 5)
        t46 = map.GetTile(4, 6)
        t47 = map.GetTile(4, 7)
        t57 = map.GetTile(5, 7)
        self.assertEqual(5, t143.army)
        self.assertEqual(general.player, t143.player)
        # (14,3) is walled in by mountains on every side except (14,4)
        self.assertEqual([t144], [t for t in t143.movable if t.isPathable])
        self.assertEqual(58, t144.army)
        self.assertEqual(4, t33.army)
        self.assertEqual(general.player, t33.player)
        expectedGen = map.GetTile(5, 14)
        self.assertEqual(1, expectedGen.player)

        analyzer = self.build_analyzer(map, targetPlayer=1, expectedGeneral=expectedGen)

        # THE case from the live game: (14,3)'s only line out is (14,4), so
        # gathering (14,4) requires gathering (14,3) into it first.
        e143 = analyzer.get_tile_data(t143)
        self.assertIsNotNone(e143)
        self.assertEqual([t144], [f.tile for f in e143.flow_to])
        e144 = analyzer.get_tile_data(t144)
        self.assertEqual([t143], [f.tile for f in e144.required_flow_from])
        self.assertEqual([t143], [f.tile for f in analyzer.get_required_gather_chain(t144)])
        self.assertEqual(2, e144.min_extra_gather_moves_needed)
        # ...and transitively gathering (14,5) requires the whole 14,3 -> 14,4 chain.
        e145 = analyzer.get_tile_data(t145)
        self.assertIn(t144, [f.tile for f in e145.required_flow_from])
        self.assertEqual({t144, t143}, {f.tile for f in analyzer.get_required_gather_chain(t145)})
        self.assertEqual(3, e145.min_extra_gather_moves_needed)

        # The (3,3) attack line: 3,3 can ONLY reach the enemy via 3,3 -> 3,4,
        # and 3,4 ONLY via 3,5, so gathering 3,5 forces the entire column.
        e33 = analyzer.get_tile_data(t33)
        e34 = analyzer.get_tile_data(t34)
        e35 = analyzer.get_tile_data(t35)
        self.assertEqual([t34], [f.tile for f in e33.flow_to])
        self.assertEqual([t35], [f.tile for f in e34.flow_to])
        self.assertEqual({t45, t36}, {f.tile for f in e35.flow_to})
        chain35 = {f.tile for f in analyzer.get_required_gather_chain(t35)}
        self.assertIn(t34, chain35)
        self.assertIn(t33, chain35)
        self.assertEqual(7, e35.min_extra_gather_moves_needed)

        # 3,5 has a second efficient route (3,5 -> 3,6), so 3,6 does NOT
        # force 3,5 to come with it; 4,7 also has two sink routes (4,6, 5,7).
        e36 = analyzer.get_tile_data(t36)
        self.assertEqual([], [f.tile for f in analyzer.get_required_gather_chain(t36)])
        e47 = analyzer.get_tile_data(t47)
        self.assertEqual({t46, t57}, {f.tile for f in e47.flow_to})
        self.assertEqual([], [f.tile for f in analyzer.get_required_gather_chain(t47)])

    def test_flow_analyzer_recalculates_and_renders_each_turn_in_live_sim(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        MapBase.DO_NOT_RANDOMIZE = True
        mapFile = 'GameContinuationEntries/should_force_dead_end_gather_before_only_exit___8rl7QQlMn---0--321.txtmap'
        trueMapFile = 'GameContinuationEntries/should_force_dead_end_gather_before_only_exit___8rl7QQlMn---0--321.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 321, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=321)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        bot = self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertIsNone(winner)

        playerMap = simHost.get_player_map(general.player)
        analyzer = bot.flow_analyzer
        self.assertIsNotNone(analyzer)
        e144 = analyzer.get_tile_data(playerMap.GetTile(14, 4))
        self.assertIsNotNone(e144)
        # The dead-end relationship is recomputed inside the live bot every turn.
        self.assertIn(playerMap.GetTile(14, 3), [f.tile for f in e144.required_flow_from])

        # The 'FlowAnalyzer' perf event must appear in the move timings.
        eventNames = {e.event_name for e in bot.perf_timer.current_move.event_list}
        for moveTimer in bot.perf_timer.move_history:
            if moveTimer is None:
                continue
            for e in moveTimer.event_list:
                eventNames.add(e.event_name)
        self.assertIn('FlowAnalyzer', eventNames)

        # Overlay text is populated on reached tiles when the flag is on.
        BotRendering.prep_view_info_for_render(bot)
        self.assertTrue(str(bot.viewInfo.topRightGridText.raw[e144.tile.tile_index]).startswith('m'))
        self.assertTrue(str(bot.viewInfo.midRightGridText.raw[e144.tile.tile_index]).startswith('a'))
        self.assertTrue(str(bot.viewInfo.bottomMidLeftGridText.raw[e144.tile.tile_index]).startswith('d'))

    def test_should_force_dead_end_gather_before_only_exit__synthetic(self):
        # Mirrors the turn-321 shape: a5 dead-ends through a58, which must pull
        # the 5 before it can itself be gathered toward the enemy.
        rawMapData = """
|    |    |    |    |    |
bG1  b1   M    M    M
b1   a1   a58  a5   M
b1   a1   M    M    M
M    M    M    M    aG1
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        t_dead5 = map.GetTile(3, 1)
        t_exit58 = map.GetTile(2, 1)
        t_conduit = map.GetTile(1, 1)
        e5 = analyzer.get_tile_data(t_dead5)
        self.assertIsNotNone(e5)
        self.assertEqual([t_exit58], [f.tile for f in e5.flow_to])
        e58 = analyzer.get_tile_data(t_exit58)
        self.assertEqual([t_dead5], [f.tile for f in e58.required_flow_from])
        self.assertEqual([t_dead5], [f.tile for f in analyzer.get_required_gather_chain(t_exit58)])
        self.assertEqual(2, e58.min_extra_gather_moves_needed)
        # transitively the conduit requires the whole chain
        chain = {f.tile for f in analyzer.get_required_gather_chain(t_conduit)}
        self.assertIn(t_exit58, chain)
        self.assertIn(t_dead5, chain)

    def test_should_force_gather_when_alternate_route_only_reaches_sink_through_small_tiles(self):
        # The TODO in _is_only_valid_efficient_flow_target: source S(0,1) has
        # two friendly 5 flow_to options - A(0,2) reaches enemy land through a
        # big conduit (0,3), but B(1,1)'s ONLY onward path is the 1 at (1,2).
        # Under a shallow "army+1 >= cutoff" check B would look like a valid
        # alternate; the recursive conduit check must reject it, so S is forced
        # into A. Verdict: YES the recursive reachability check is required.
        rawMapData = """
|    |    |    |    |    |
aG1  a1   a1   M    M
a5   a5   a1   M    M
a5   a1   a1   M    M
a5   b1   a1   M    M
b1   b1   b1   bG1  M
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        tS = map.GetTile(0, 1)
        tA = map.GetTile(0, 2)
        tB = map.GetTile(1, 1)
        eS = analyzer.get_tile_data(tS)
        self.assertEqual({tA, tB}, {f.tile for f in eS.flow_to})
        eA = analyzer.get_tile_data(tA)
        eB = analyzer.get_tile_data(tB)
        # B's only onward conduit is a 1 - not an efficient next-round route,
        # so S must go through A when A gets gathered.
        self.assertIn(tS, [f.tile for f in eA.required_flow_from])
        self.assertNotIn(tS, [f.tile for f in eB.required_flow_from])

    def test_should_not_force_gather_when_alternate_route_is_efficient(self):
        # Control for the recursive check: same board but B's conduit (1,2) is
        # a 5, so B does reach an attack line efficiently and S is not forced.
        rawMapData = """
|    |    |    |    |    |
aG1  a1   a1   M    M
a5   a5   a1   M    M
a5   a5   a1   M    M
a5   b1   a1   M    M
b1   b1   b1   bG1  M
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        tS = map.GetTile(0, 1)
        tA = map.GetTile(0, 2)
        tB = map.GetTile(1, 1)
        eA = analyzer.get_tile_data(tA)
        eB = analyzer.get_tile_data(tB)
        self.assertNotIn(tS, [f.tile for f in eA.required_flow_from])
        self.assertNotIn(tS, [f.tile for f in eB.required_flow_from])

    def test_should_require_branching_source_in_both_cones_when_all_routes_pass_1s(self):
        # The second TODO case from _is_only_valid_efficient_flow_target:
        # flowSource B(2,3)a5 flows to BOTH A(1,3)a5 and C(2,2)a5; C's two
        # flow_to entries are both 1s (1,2) and (3,2), each with a unique
        # path of 1s back to the contiguous enemy block (via (1,1) and
        # (3,1)). A's only onward route is also a 1 ((1,2)).
        #
        # Verdict: no special handling is needed. The recursive conduit check
        # in _alt_route_reaches_sink rejects each alternative independently
        # (A's and C's onward conduits are all sub-cutoff 1s), so B lands in
        # the required cone of BOTH branches. That is the correct economic
        # answer: B has no efficient next-round route left no matter which
        # branch is gathered, so whichever of A or C we pull must pull B
        # first - gather B->A then gather A, or gather B->C then gather C.
        # If neither is gathered, B keeps both routes and is not orphaned.
        rawMapData = """
|    |    |    |    |    |
b1   b1   bG1  b1   b1
M    a1   M    a1   M
M    a1   a5   a1   M
M    a5   a5   M    M
aG1  M    M    M    M
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        tB = map.GetTile(2, 3)
        tA = map.GetTile(1, 3)
        tC = map.GetTile(2, 2)
        tQ1 = map.GetTile(1, 2)
        tQ2 = map.GetTile(3, 2)

        eB = analyzer.get_tile_data(tB)
        self.assertEqual({tA, tC}, {f.tile for f in eB.flow_to})
        eC = analyzer.get_tile_data(tC)
        self.assertEqual({tQ1, tQ2}, {f.tile for f in eC.flow_to})

        eA = analyzer.get_tile_data(tA)
        # B is required into BOTH branches: whichever is gathered, B goes first.
        self.assertEqual([tB], [f.tile for f in eA.required_flow_from])
        self.assertEqual([tB], [f.tile for f in eC.required_flow_from])
        self.assertEqual([tB], [f.tile for f in analyzer.get_required_gather_chain(tA)])
        self.assertEqual([tB], [f.tile for f in analyzer.get_required_gather_chain(tC)])
        # each branch's min cone is: pull B (4 army, 1 move) then the 5 itself.
        self.assertEqual(8, eA.min_extra_gather_army)
        self.assertEqual(2, eA.min_extra_gather_moves_needed)
        self.assertEqual(8, eC.min_extra_gather_army)
        self.assertEqual(2, eC.min_extra_gather_moves_needed)

    def test_should_wire_neutral_expansion_option_for_border_2s(self):
        # ECONOMY_README.md: a 2 should expand onto neutrals rather than gather,
        # so the border pass must add deeper neutrals as flow_to options. That
        # alternative keeps the 2 from being forced through its gather route.
        rawMapData = """
|    |    |    |    |    |
M    M    N0   M    M
bG1  a1   a2   M    M
b1   a1   M    M    M
M    aG5  M    M    M
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        t2 = map.GetTile(2, 1)
        tN = map.GetTile(2, 0)
        t11 = map.GetTile(1, 1)
        e2 = analyzer.get_tile_data(t2)
        self.assertIn(tN, [f.tile for f in e2.flow_to])
        self.assertIn(t11, [f.tile for f in e2.flow_to])
        # The neutral is a dead-end whose only capture route is through the 2.
        self.assertIn(tN, [f.tile for f in e2.required_flow_from])
        # The expansion alternative means the 2 is not forced up the conduit.
        e11 = analyzer.get_tile_data(t11)
        self.assertNotIn(t2, [f.tile for f in e11.required_flow_from])
        # The expansion route contributes its capture point to the source.
        self.assertGreaterEqual(e2.min_extra_capture_points, 1)

    def test_should_wire_two_deep_neutral_chain_for_border_3s(self):
        # A 3 can fund a two-deep expansion (3 -> neutral -> neutral = 2 econ),
        # so the border pass wires the first neutral's flow_to to the second.
        rawMapData = """
|    |    |    |    |    |
M    M    N0   N0   M
M    a1   a3   M    M
b1   b1   M    M    aG1
bG1  M    M    M    M
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        t3 = map.GetTile(2, 1)
        tN1 = map.GetTile(2, 0)
        tN2 = map.GetTile(3, 0)
        e3 = analyzer.get_tile_data(t3)
        eN1 = analyzer.get_tile_data(tN1)
        self.assertIn(tN1, [f.tile for f in e3.flow_to])
        self.assertIn(tN2, [f.tile for f in eN1.flow_to])
        self.assertNotIn(tN2, [f.tile for f in eN1.flow_from])
        # generic point for the first neutral plus the second capture point.
        self.assertGreaterEqual(e3.max_extra_capture_points, 2)

    def test_should_skip_neutral_expansion_option_when_forced_gather_load_is_heavy(self):
        # ECONOMY_README.md: "if we have to gather stuff to this tile and that
        # stuff is 3 or greater (>=2 army per move avg) we don't want to be
        # expanding it to neutrals". The a7 dead-ends through the a3, giving
        # the a3 a 7-army / 3-move forced load, so it gets no expansion option.
        rawMapData = """
|    |    |    |    |    |    |
M    M    N0   M    a1   M
M    a7   a3   a1   a1   M
M    M    M    M    b1   b1
aG1  M    M    M    b1   bG1
|    |    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        t3 = map.GetTile(2, 1)
        t7 = map.GetTile(1, 1)
        tN = map.GetTile(2, 0)
        e3 = analyzer.get_tile_data(t3)
        self.assertIn(t7, [f.tile for f in e3.required_flow_from])
        self.assertNotIn(tN, [f.tile for f in e3.flow_to])

    def test_should_wire_neutral_expansion_option_when_forced_load_is_light(self):
        # Control for the heavy-load skip: same board with a5 instead of a7,
        # so the forced load ratio is below the 2-army-per-move bar.
        rawMapData = """
|    |    |    |    |    |    |
M    M    N0   M    a1   M
M    a5   a3   a1   a1   M
M    M    M    M    b1   b1
aG1  M    M    M    b1   bG1
|    |    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player)

        t3 = map.GetTile(2, 1)
        tN = map.GetTile(2, 0)
        t31 = map.GetTile(3, 1)
        e3 = analyzer.get_tile_data(t3)
        self.assertIn(tN, [f.tile for f in e3.flow_to])
        # and the expansion outlet un-forces the 3 from the conduit
        e31 = analyzer.get_tile_data(t31)
        self.assertNotIn(t3, [f.tile for f in e31.required_flow_from])

    def test_should_give_disconnected_enemy_island_capture_option(self):
        # Non-contiguous target-enemy islands are capture sinks of their own:
        # our tiles bordering the isolated b5 get a +2-point capture option.
        rawMapData = """
|    |    |    |    |    |
a1   a1   a1   M    M
a1   b5   M    M    M
a1   a1   a1   M    M
bG1  b1   b1   M    aG1
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player, expectedGeneral=map.GetTile(0, 3), is_all_in=True)

        t01 = map.GetTile(0, 1)
        tB5 = map.GetTile(1, 1)
        e01 = analyzer.get_tile_data(t01)
        self.assertIn(tB5, [f.tile for f in e01.flow_to])
        self.assertGreaterEqual(e01.min_extra_capture_points, 2)

    def test_should_seed_only_target_general_when_all_in(self):
        rawMapData = """
|    |    |    |    |    |
a1   a1   a1   M    M
a1   b5   M    M    M
a1   a1   a1   M    M
bG1  b1   b1   M    aG1
|    |    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 40, fill_out_tiles=False)
        analyzer = self.build_analyzer(map, targetPlayer=enemyGeneral.player, expectedGeneral=map.GetTile(0, 3), is_all_in=True)

        seeds = [e.tile for e in analyzer._visit_stack if e.is_sink_seed]
        self.assertEqual([map.GetTile(0, 3)], seeds)

    def test_should_track_efficiency_cutoff_from_last_round_gather_average(self):
        rawMapData = """
|    |    |    |    |
aG1  a1   a5   a1
bG1  b1   M    M
|    |    |    |    |
player_index=0
bot_target_player=1
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(rawMapData, 300, fill_out_tiles=False)
        tileIslandBuilder = TileIslandBuilder(map, None)
        analyzer = FlowAnalyzer(map, tileIslandBuilder, PerformanceTimer())

        s5 = map.GetTile(2, 0)
        d1 = map.GetTile(3, 0)
        d2 = map.GetTile(1, 0)
        # gathers: a 5 (size 5) onto friendly, and a 3 (size 3) onto friendly
        m5 = Move(s5, d1)
        s5.army = 1
        src3 = map.GetTile(3, 0)
        src3.army = 3
        m3 = Move(src3, d2)
        # an expansion move (non-friendly dest) must be ignored entirely
        neutralTile = map.GetTile(2, 1)
        mExpand = Move(map.GetTile(0, 0), neutralTile)

        analyzer.update_efficiency_cutoff({295: [m5, m3, mExpand]}, 300)
        self.assertAlmostEqual(4.0, analyzer.efficiency_cutoff)

        # gathers outside the 50-turn window are ignored
        analyzer.update_efficiency_cutoff({100: [m5, m3]}, 300)
        self.assertAlmostEqual(4.0, analyzer.efficiency_cutoff)

        analyzer.efficiency_cutoff = 3.0
        analyzer.update_efficiency_cutoff({295: []}, 300)
        self.assertAlmostEqual(3.0, analyzer.efficiency_cutoff)
