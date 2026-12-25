import random
import unittest
from Algorithms.TileIslandBuilder import TileIsland
from BehaviorAlgorithms.Flow.FlowGraphModels import IslandFlowNode
from BehaviorAlgorithms.LaunchPlanOption import FogInterceptLaunchOption
from BehaviorAlgorithms.FlowExpansion import (
    ArmyFlowExpanderV2,
    EnrichedFlowTurnsEntry,
    FlowBorderPairKey,
    FlowTurnsEntry,
    get_tile_army_mapmatrix,
)
from FlowExpansionProof import coord_pairs, plan_edges, replay_flow_proof
from Sim.GameSimulator import GameSimulatorHost
from TestBase import TestBase
from base.client.map import MapBase


# EklipZ opponent replay for the sZ5wm1Em3 turn-129 continuation, shared by the
# live-bot deployment test and the scripted general-army proof below.
SZ5WM1EM3_T129_OPPONENT_MOVES = '10,14->10,12->9,12->9,9->7,9->7,7->8,7->8,6->7,6->7,5->8,5  7,18->6,18  5,18->5,19  4,18->3,18  none  8,19->8,20  8,21->7,21'


class FlowExpansionTests(TestBase):
    """Continuation tests for flow expansion plans."""

    @staticmethod
    def _materialize_pinned_live_option(
            expander: ArmyFlowExpanderV2,
            playerMap: MapBase,
            friendlyCoords: tuple[tuple[int, int], ...],
            targetCoords: tuple[tuple[int, int], ...],
    ) -> list:
        """Materialize the live t52 flow-expansion option (15.29v/13t) in isolation.

        Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_into_choke_without_friendly_detour
        pins the option the live bot actually evaluated (PersistedExpOpts=52|15.292,13:...)
        rather than whichever smaller option the knapsack selects on the resumed board.
        Two deterministic fixture TileIslands are sliced from the vision tiles.
        """
        friendlyTiles = {playerMap.GetTile(x, y) for x, y in friendlyCoords}
        targetTiles = {playerMap.GetTile(x, y) for x, y in targetCoords}

        # Deterministic two-island pins: the selected sets are these neutrals
        # (team -1), sliced from the resumed vision board.
        friendlyIsland = TileIsland(friendlyTiles, expander.team)
        targetIsland = TileIsland(targetTiles, -1)
        gatherEntry = FlowTurnsEntry(
            turns=8,
            required_army=0,
            econ_value=0.0,
            army_remaining=0,
            gathered_army=11,
            included_friendly_flow_nodes=(IslandFlowNode(friendlyIsland, 0),),
            included_target_flow_nodes=(),
            incomplete_friendly_island_id=None,
            incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None,
            incomplete_target_tile_count=0)
        captureEntry = FlowTurnsEntry(
            turns=5,
            required_army=5,
            econ_value=15.29,
            army_remaining=0,
            gathered_army=11,
            included_friendly_flow_nodes=(),
            included_target_flow_nodes=(IslandFlowNode(targetIsland, 0),),
            incomplete_friendly_island_id=None,
            incomplete_friendly_tile_count=0,
            incomplete_target_island_id=None,
            incomplete_target_tile_count=0)
        pinnedEnriched = EnrichedFlowTurnsEntry(
            capture_entry=captureEntry,
            gather_entry=gatherEntry,
            gather_index=0,
            turns=13,
            combined_value_density=15.29 / 13)

        key = FlowBorderPairKey(friendlyIsland.unique_id, targetIsland.unique_id)
        # The live expander's residual army_override_matrix carries run-varying
        # fog-attack-path army predictions from the last get_expansion_options
        # call (enemy path/fog estimates shift with solver time limits), which
        # makes the routed affordability check flip on unrelated upstream
        # noise. This test pins route geometry, so snapshot the deterministic
        # resumed-board armies for the materialization call only.
        saved_override = expander.army_override_matrix
        expander.army_override_matrix = get_tile_army_mapmatrix(playerMap)
        try:
            return expander._materialize_plans({key: pinnedEnriched})
        finally:
            expander.army_override_matrix = saved_override

    def test_should_gather_into_choke_without_friendly_detour(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_into_choke_without_friendly_detour___UZh4q13-p---1--52.txtmap'
        trueMapFile = 'GameContinuationEntries/should_gather_into_choke_without_friendly_detour___UZh4q13-p---1--52.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 52, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=52)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 1 turns after turn 52
        simHost.queue_player_moves_str(0, '4,6->4,7')  # replay moves: zzd_bot release
        # simHost.queue_player_moves_str(general.player, '15,15->14,15')  # replay line for Human.exe
        # proof - legal gather of the stacks below the general into the choke
        # corridor (validated by transient proof harness during development; the
        # line stays commented because the bot's real t52 move was the
        # higher-priority 15,15->14,15 and the assert checks the generated
        # plan's move order instead of the submitted move).
        # simHost.queue_player_moves_str(general.player, '14,21->14,20  13,21->13,20  14,20->13,20  13,20->12,20')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # run_sim's end-of-run refresh calls make_move once more for the next
        # turn, overwriting bot.last_flow_expander state; capture and materialize
        # the pinned live option inside the between-turns hook at turn 52 while
        # the expander is still configured on the resumed board.
        pinnedLiveOptionPlans = None

        def capture_turn52_pinned_option() -> None:
            nonlocal pinnedLiveOptionPlans
            if simHost.sim.turn == 52 and pinnedLiveOptionPlans is None:
                expander = bot.last_flow_expander
                if expander is not None:
                    pinnedLiveOptionPlans = self._materialize_pinned_live_option(
                        expander,
                        playerMap,
                        ((14, 20), (13, 20), (14, 21), (12, 20), (13, 21), (11, 20), (11, 19), (11, 18), (11, 17)),
                        ((11, 16), (10, 16), (9, 16), (8, 16), (8, 15)))

        simHost.run_between_turns(capture_turn52_pinned_option)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=1)
        self.assertNoFriendliesKilled(map, general)

        self.assertIsNotNone(pinnedLiveOptionPlans)
        choke = playerMap.GetTile(12, 20)
        plans = [plan for plan in pinnedLiveOptionPlans if choke in plan.tileSet and playerMap.GetTile(13, 20) in plan.tileSet]
        self.assertEqual(1, len(plans))
        moves = [((move.source.x, move.source.y), (move.dest.x, move.dest.y)) for move in plans[0].get_move_list()]
        gather_right = ((14, 21), (14, 20))
        gather_left = ((13, 21), (14, 21))
        merge = ((14, 20), (13, 20))
        launch = ((13, 20), (12, 20))
        for edge in (gather_right, gather_left, merge, launch):
            self.assertIn(edge, moves)
        self.assertLess(moves.index(gather_left), moves.index(gather_right))
        self.assertLess(moves.index(gather_right), moves.index(merge))
        self.assertLess(moves.index(merge), moves.index(launch))

        # Proof playback: replay the actual pinned plan verbatim on a fresh
        # authoritative t52 truemap under an all-AFK host, so only the scripted
        # edges execute - never bot-selected moves. The opponent replays its
        # recorded first move (4,6->4,7) then idles. The deepest neutral
        # (8,15) lands a8 when the general merge was the third submitted move
        # or later (post-t54 army bonus), otherwise a7.
        truthMap, truthGeneral, _truthEnemy = self.load_map_and_generals(
            trueMapFile, 52, fill_out_tiles=True)
        player = general.player
        merge_index = moves.index(merge)
        deepest_army = 8 if merge_index >= 2 else 7
        replay_flow_proof(
            self, truthMap, player, plan_edges(plans[0]),
            {
                (11, 16): (player, 1), (10, 16): (player, 1),
                (9, 16): (player, 1), (8, 16): (player, 1),
                (8, 15): (player, deepest_army),
                (12, 20): (player, 1), (13, 20): (player, 1),
            },
            opponent_moves='4,6->4,7')
        # Gather-prefix proof: through the launch edge the choke tile (12,20)
        # holds a9 when the merge was third-or-later, else a8.
        launch_index = moves.index(launch)
        gather_prefix = plan_edges(plans[0])[:launch_index + 1]
        replay_flow_proof(
            self, self.load_map_and_generals(trueMapFile, 52, fill_out_tiles=True)[0],
            player, gather_prefix,
            {(12, 20): (player, 9 if merge_index >= 2 else 8)})

    def test_should_capture_four_enemy_tiles_before_round_end(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_capture_four_enemy_tiles_before_round_end___zjFpixdyu---0--296.txtmap'
        trueMapFile = 'GameContinuationEntries/should_capture_four_enemy_tiles_before_round_end___zjFpixdyu---0--296.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 296, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=296)
        # Live-fidelity: the importer stored the bot's post-selection t296 dump
        # (the 8.014 south gather that only nets 3 captures). The faithful
        # pre-decision state the uninterrupted game actually carried into t296
        # is the t295 persisted option - the north route selected one turn
        # earlier. Hydrate that settled live record so the continuation
        # exercises the real reinjection/revaluation of the prior-turn plan.
        # Map file stays byte-for-byte; only the in-memory resume_data is set.
        rawMap.resume_data['PersistedExpOpts'] = '295|11.636,5:7,13,8,13,8,13,8,12,8,12,8,11,8,11,9,11,9,11,9,10:'

        self.enable_search_time_limits_and_disable_debug_asserts()
        # Snapshot every enemy-owned tile on the authoritative truth map up
        # front; after the four turns we count how many flipped to our
        # ownership on the live sim map.
        enemy_player = enemyGeneral.player
        enemy_tiles = {(t.x, t.y) for t in map.get_all_tiles()
                       if t.player == enemy_player}

        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 4 turns after turn 296
        # simHost.queue_player_moves_str(general.player, '10,14->9,14->8,14  8,13->8,12  8,14->8,15')  # replay line for Human.exe
        # proof target (diagnostic only - never queued on the live bot host):
        # the north route should feed (8,13) a14 through four consecutive
        # enemy captures ending on the a2 at (9,10).
        # simHost.queue_player_moves_str(general.player, '8,13->8,12->8,11->9,11->9,10')  # proof target
        simHost.queue_player_moves_str(1, '14,6->13,6  10,9->9,9  17,4->17,3  16,12->15,12')  # replay moves: B1R2
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Standalone north-route proof on fresh ground truth: the four-hop
        # chain is legal and captures all four enemy tiles, with the sim
        # resolving the exact post-move armies (round bonus + full sends).
        # Independent of whatever the live bot chooses below.
        truthMap, truthGeneral, _truthEnemy = self.load_map_and_generals(
            trueMapFile, 296, fill_out_tiles=True)
        replay_flow_proof(
            self, truthMap, truthGeneral.player,
            coord_pairs([(8, 13), (8, 12), (8, 11), (9, 11), (9, 10)]),
            {
                (8, 13): (truthGeneral.player, 2),
                (8, 12): (truthGeneral.player, 2),
                (8, 11): (truthGeneral.player, 2),
                (9, 11): (truthGeneral.player, 2),
                (9, 10): (truthGeneral.player, 6),
            },
            opponent_moves='14,6->13,6  10,9->9,9  17,4->17,3  16,12->15,12',
            opponent_player=1)

        # Standalone south-route proof on fresh ground truth: the alternate
        # four-hop chain down the x=8 column is also legal and captures all
        # four enemy tiles (pre armies 3,3,1,1 -> t300 2,2,2,3). A second map
        # load is required because replay_flow_proof advances truthMap in
        # place (GameSimulator.sim_map aliases the passed map).
        truthMapSouth, truthGeneralSouth, _truthEnemySouth = self.load_map_and_generals(
            trueMapFile, 296, fill_out_tiles=True)
        replay_flow_proof(
            self, truthMapSouth, truthGeneralSouth.player,
            coord_pairs([(8, 13), (8, 14), (8, 15), (8, 16), (8, 17)]),
            {
                (8, 13): (truthGeneralSouth.player, 2),
                (8, 14): (truthGeneralSouth.player, 2),
                (8, 15): (truthGeneralSouth.player, 2),
                (8, 16): (truthGeneralSouth.player, 2),
                (8, 17): (truthGeneralSouth.player, 3),
            },
            opponent_moves='14,6->13,6  10,9->9,9  17,4->17,3  16,12->15,12',
            opponent_player=1)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

        postMap = simHost.sim.sim_map
        captures = sorted(
            coord for coord in enemy_tiles
            if postMap.At(*coord).player == general.player)
        submitted = []
        for turn_moves in simHost.sim.moves_history:
            mv = turn_moves[general.player] if general.player < len(turn_moves) else None
            if mv is not None:
                submitted.append(f'{mv.source.x},{mv.source.y}->{mv.dest.x},{mv.dest.y}')
        self.assertGreaterEqual(
            len(captures), 4,
            f't296..t299 should capture >=4 enemy tiles before round end; '
            f'got {len(captures)} {captures}; submitted={submitted}')

    def test_should_flow_across_neutrals_where_possible(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_flow_across_neutrals_where_possible___geg-Mo-2J---1--74.txtmap'
        trueMapFile = 'GameContinuationEntries/should_flow_across_neutrals_where_possible___geg-Mo-2J---1--74.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 74, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=74)

        self.enable_search_time_limits_and_disable_debug_asserts()
        opponent_moves = '9,10->10,10->10,15->8,15'
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the enemy (imp25) across the continuation turns
        simHost.queue_player_moves_str(enemyGeneral.player, opponent_moves)  # replay moves: imp25
        # proof target (diagnostic only - never queued on the live bot host):
        # the correct route flows across the neutral corridor (4,9)->(5,9) and
        # reaches (8,8); the live bot now takes this route after (5,8) became
        # target-crossable.
        # simHost.queue_player_moves_str(general.player, '3,10->3,9->5,9->5,8->8,8')  # proof target
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # t74 snapshot: the neutral-crossing route needs (5,8)'s friendly island
        # marked target-crossable by the flow expander so Phase2 can route
        # through it toward the enemy corridor. Captured inside the
        # between-turns hook while the expander is still configured on the t74
        # board (same pattern as the t52 choke test above).
        crossableSnapshotChecked = False

        def capture_turn74_crossable() -> None:
            nonlocal crossableSnapshotChecked
            if simHost.sim.turn == 74 and not crossableSnapshotChecked:
                expander = bot.last_flow_expander
                if expander is not None and expander.island_builder is not None and expander.last_lookup_tables is not None:
                    bridge = playerMap.At(5, 8)
                    bridge_island = expander.island_builder.tile_island_lookup.raw[bridge.tile_index]
                    self.assertIsNotNone(bridge_island,
                                         '(5,8) must belong to a tile island in the t74 island builder')
                    self.assertIn(bridge_island.unique_id, expander._target_crossable_cache,
                                  '(5,8) island must be marked target-crossable at t74 so flow can cross it')
                    corridor = {playerMap.At(5, 8), playerMap.At(5, 9), playerMap.At(6, 8)}
                    qualifying_entry_tiles = []
                    for table in expander.last_lookup_tables:
                        for entry in table.capture_entries_by_turn:
                            if entry is None:
                                continue
                            entry_tiles = set()
                            for node in entry.included_target_flow_nodes:
                                entry_tiles.update(node.island.tile_set)
                            if bridge in entry_tiles:
                                qualifying_entry_tiles.append(entry_tiles)
                    self.assertTrue(qualifying_entry_tiles,
                                    '(5,8) must appear in a capture entry\'s included target flow nodes')
                    self.assertTrue(
                        any(corridor <= entry_tiles for entry_tiles in qualifying_entry_tiles),
                        'a qualifying capture entry should span the (5,8)/(5,9)/(6,8) crossing corridor')
                    crossableSnapshotChecked = True

        simHost.run_between_turns(capture_turn74_crossable)

        # The fix lets Phase2 route through the now-crossable (5,8) island, so the
        # live bot crosses the neutral corridor (4,9)->(5,9) instead of detouring
        # through owned land. Pin that exact t74..t77 trajectory.
        simHost.set_move_assertions([
            (map.At(3, 10), map.At(3, 9)),
            (map.At(3, 9), map.At(4, 9)),
            (map.At(4, 9), map.At(5, 9)),
            (map.At(5, 9), map.At(5, 8)),
        ], player=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertTrue(crossableSnapshotChecked,
                        't74 crossable-snapshot callback never fired with a populated expander')
        self.assertNoFriendliesKilled(map, general)

        postMap = simHost.sim.sim_map
        # The neutral corridor tiles are captured by the crossing stack: (4,9)
        # and (5,9) become friendly a1 pass-throughs and the b20 stack arrives
        # on (5,8) at 19; the enemy-side corridor (6,8)/(7,8)/(8,8) is still
        # neutral because the stack needs three more turns to reach (8,8).
        self.assertEqual(postMap.At(4, 9).player, general.player,
                         f'(4,9) should be captured friendly; got {(postMap.At(4, 9).player, postMap.At(4, 9).army)}')
        self.assertEqual(postMap.At(5, 9).player, general.player,
                         f'(5,9) should be captured friendly; got {(postMap.At(5, 9).player, postMap.At(5, 9).army)}')
        self.assertEqual(postMap.At(5, 8).player, general.player,
                         f'(5,8) should hold the crossing stack; got {(postMap.At(5, 8).player, postMap.At(5, 8).army)}')
        self.assertEqual(postMap.At(5, 8).army, 19,
                         f'(5,8) stack should be 19 after crossing; got {postMap.At(5, 8).army}')
        self.assertEqual(postMap.At(8, 8).player, -1,
                         f'(8,8) should remain neutral (stack still short of it); got {(postMap.At(8, 8).player, postMap.At(8, 8).army)}')
        # Proof on fresh ground truth: replay the same neutral-crossing route the
        # live bot now takes to confirm it is legal and reaches (8,8) with 16
        # army. Independent of whatever moves the live bot submitted above.
        proofMap, proofGeneral, proofEnemy = self.load_map_and_generals(
            trueMapFile, 74, fill_out_tiles=True)
        replay_flow_proof(
            self, proofMap, proofGeneral.player,
            coord_pairs([(3, 10), (3, 9), (4, 9), (5, 9), (5, 8), (6, 8), (7, 8), (8, 8)]),
            {
                (3, 10): (proofGeneral.player, 1),
                (3, 9): (proofGeneral.player, 1),
                (4, 9): (proofGeneral.player, 1),
                (5, 9): (proofGeneral.player, 1),
                (5, 8): (proofGeneral.player, 1),
                (6, 8): (proofGeneral.player, 1),
                (7, 8): (proofGeneral.player, 1),
                (8, 8): (proofGeneral.player, 16),
            },
            opponent_moves=opponent_moves,
            opponent_player=proofEnemy.player)


    # The t129 ~30-army general at (4,3) must depart within t129-t131 so its
    # round-end push can still reach the enemy (5,15)..(7,17) front; FlowExpansion
    # currently defers it until ~t138. Direction and route are unconstrained - only
    # the departure turn is asserted. The reachable route is validated by the
    # companion proof test below.
    def test_should_spend_general_army_on_round_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_spend_general_army_on_round_expansion___sZ5wm1Em3---1--129.txtmap'
        trueMapFile = 'GameContinuationEntries/should_spend_general_army_on_round_expansion___sZ5wm1Em3---1--129.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 129, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the turns after turn 129
        simHost.queue_player_moves_str(enemyGeneral.player, SZ5WM1EM3_T129_OPPONENT_MOVES)  # replay moves: EklipZ
        # recorded live replay for Human.exe (kept for reference; the bot under test
        # chooses its own moves, so this friendly line stays commented out):
        # simHost.queue_player_moves_str(general.player, '2,3->2,15->5,15->5,16->6,16->6,18->5,18  5,5->5,6')
        # proof target route the general's stack should travel:
        # simHost.queue_player_moves_str(general.player, '4,3->2,3->2,15->5,15->5,17->7,17')
        self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=3)
        self.assertNoFriendliesKilled(map, general)
        # Timely-deployment contract: the general must depart (4,3) within the first
        # three sim turns (t129-t131) so the 21-hop southern push still lands before
        # round end. Any direction/route is allowed; only the departure turn matters.
        self.assertTrue(any((move := moves[general.player]) is not None and move.source == general for moves in simHost.sim.moves_history[:3]), 'the 30-army general at (4,3) must deploy by t131 while a round-end push still fits')


    # The t129 ~30-army general at (4,3) must depart within t129-t131 so its
    # round-end push can still reach the enemy (5,15)..(7,17) front; FlowExpansion
    # currently defers it until ~t138. Direction and route are unconstrained - only
    # the departure turn is asserted. The reachable route is validated by the
    # companion proof test below.
    def test_should_spend_general_army_on_round_expansion__full(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_spend_general_army_on_round_expansion___sZ5wm1Em3---1--129.txtmap'
        trueMapFile = 'GameContinuationEntries/should_spend_general_army_on_round_expansion___sZ5wm1Em3---1--129.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 129, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=129)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the turns after turn 129
        simHost.queue_player_moves_str(enemyGeneral.player, SZ5WM1EM3_T129_OPPONENT_MOVES)  # replay moves: EklipZ

        # proof options
        # simHost.queue_player_moves_str(general.player, '4,3->5,3->5,4->10,4->10,9->9,9->9,12->10,12->10,17->8,17')  # go right.                   Yields 65-79
        # simHost.queue_player_moves_str(general.player, '4,3->2,3->2,15->5,15->5,17->7,17')  # go left and straight in.                            Yields 58-83
        # simHost.queue_player_moves_str(general.player, '4,3->2,3->2,5->1,5->1,11->2,11->2,15->5,15->5,17->7,17')  # go left and cap neuts.        Yields 63-85
        simHost.queue_player_moves_str(general.player, '4,5->2,5->2,4  4,3->2,3->2,4->1,4')  # City.                                     Yields 60-86 but up a city, and up probably 14 army from the city too.
        self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=21)
        self.assertNoFriendliesKilled(map, general)
        # Timely-deployment contract: the general must depart (4,3) within the first
        # three sim turns (t129-t131) so the 21-hop southern push still lands before
        # round end. Any direction/route is allowed; only the departure turn matters.
        self.assertTrue(any((move := moves[general.player]) is not None and move.source == general for moves in simHost.sim.moves_history[:3]), 'the 30-army general at (4,3) must deploy by t131 while a round-end push still fits')

    def test_proof_general_army_reaches_enemy_territory_before_round_end(self):
        # Permanent counterfactual proof, independent of the bot under test: on fresh
        # ground truth, replay the verified west-corridor route against the real
        # EklipZ replay and confirm the general's stack legally captures the enemy
        # (5,15)..(7,17) front. Ends with (4,3) residual 13 and the (7,17) stack at
        # 37. Runs its own all-AFK scripted sim so it cannot be swallowed by the
        # behavioral deployment test above.
        trueMapFile = 'GameContinuationEntries/should_spend_general_army_on_round_expansion___sZ5wm1Em3---1--129.truemap.txtmap'
        proofMap, proofGeneral, proofEnemy = self.load_map_and_generals(
            trueMapFile, 129, fill_out_tiles=True)
        replay_flow_proof(
            self, proofMap, proofGeneral.player,
            coord_pairs([(4, 3), (3, 3), *((2, y) for y in range(3, 16)), (3, 15), (4, 15),
                         (5, 15), (5, 16), (5, 17), (6, 17), (7, 17)]),
            {
                (4, 3): (proofGeneral.player, 13),
                (5, 15): (proofGeneral.player, 2),
                (5, 16): (proofGeneral.player, 2),
                (5, 17): (proofGeneral.player, 2),
                (6, 17): (proofGeneral.player, 2),
                (7, 17): (proofGeneral.player, 37),
            },
            opponent_moves=SZ5WM1EM3_T129_OPPONENT_MOVES,
            opponent_player=proofEnemy.player)
        self.assertNoFriendliesKilled(proofMap, proofGeneral)


    def test_should_expand_sanely_till_end_of_round(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        # pin the shuffled adjacency order: WRP/distmap tie-breaks follow
        # tile.adjacents order, randomized at map load unless seeded.
        previousRandomState = random.getstate()
        self.addCleanup(random.setstate, previousRandomState)
        random.seed(0)
        mapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.txtmap'
        trueMapFile = 'GameContinuationEntries/should_quick_kill_wrp_hunt_after_enemy_takes_city___dXSTI1De9---1--184.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 184, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=184)

        # Swap the 61-army launch stack at (15,10) down to 30 army on both true and vision maps:
        # with only 30 army, WRP cannot safely clear most of the 7 candidates, so the bot must NOT
        # commit a WCA/WRP dive and should instead play normal gather/expansion into 14,11->12,11->12,13.
        armyDelta = map.GetTile(15, 10).army - 30
        map.GetTile(15, 10).army = 30
        rawMap.GetTile(15, 10).army = 30
        map.players[general.player].standingArmy -= armyDelta
        map.players[general.player].score -= armyDelta
        rawMap.players[general.player].standingArmy -= armyDelta
        rawMap.players[general.player].score -= armyDelta

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        simHost.queue_player_moves_str(enemyGeneral.player, '16,16->14,16->14,17  12,11->12,9')
        bot = self.get_debug_render_bot(simHost, general.player)

        self.begin_capturing_logging()
        simHost.set_move_assertions([
            ((15, 10), (14, 10)),
            (14, 11),
            (13, 11),
            (12, 11),
        ])
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=4)
        self.assertNoFriendliesKilled(map, general)

    def test_should_make_full_use_of_army(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_make_full_use_of_army___Nlre3Gi9F---0--132.txtmap'
        trueMapFile = 'GameContinuationEntries/should_make_full_use_of_army___Nlre3Gi9F---0--132.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 132, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=132)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 18 turns after turn 132
        # simHost.queue_player_moves_str(general.player, '11,11->11,12->11,13z  11,12->9,12  14,12->13,12  9,13->9,11->7,11  11,13->11,9->10,9z  11,9->11,7  10,9->10,8  14,12->13,12')  # replay line for Human.exe
        simHost.queue_player_moves_str(enemyGeneral.player, '11,13->12,13  3,6->4,6->4,8->5,8->5,12->6,12  7,4->8,4  5,3->6,3  5,4->5,5  11,8->11,7->10,7->10,8  6,11->4,11')  # replay moves: zzd_bot EK
        # proof
        # simHost.queue_player_moves_str(general.player, '11,11->11,9->7,9->7,7->6,7')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # The 32-army stack must spend its useful capture window pushing deep
        # through enemy territory instead of wasting its mass recapturing the
        # shallow line. Once that column reaches the end of its high-value
        # contiguous enemy line, the general uses the remaining round-end moves
        # to clean up the shallow salient. Pin every hop of both assignments.
        simHost.set_move_assertions([
            ((11, 11), (11, 10)),
            (11, 9),
            (10, 9),
            (9, 9),
            (8, 9),
            (7, 9),
            (7, 8),
            (7, 7),
            (6, 7),
            (5, 7),
            (5, 8),
            (4, 8),
            (4, 7),
            ((14, 12), (13, 12)),
            (13, 13),
            (12, 13),
            (11, 13),
            (11, 12),
        ], player=general.player)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=18)
        self.assertNoFriendliesKilled(map, general)


    def test_should_not_throw_ortools_infeasible_on_flow_expansion(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_not_throw_ortools_infeasible_on_flow_expansion___q8pwCTn96---1--309.txtmap'
        trueMapFile = 'GameContinuationEntries/should_not_throw_ortools_infeasible_on_flow_expansion___q8pwCTn96---1--309.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 309, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=309)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 5 turns after turn 309
        simHost.queue_player_moves_str(enemyGeneral.player, '15,3->12,3  9,0->9,2')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, 'none  none  8,14->8,12  11,12->10,12')  # replay line for Human.exe
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        # Turn 309 is the turn the live game crashed with the OR-Tools SimpleMinCostFlow
        # INFEASIBLE status and submitted None. Capture the bot's submitted move and the
        # viewInfo lines while the t309 decision state is still live on the bot.
        turn309_move = 'unset'
        turn309_info_lines = []

        def capture_turn309_state() -> None:
            nonlocal turn309_move, turn309_info_lines
            if simHost.sim.turn == 309 and turn309_move == 'unset':
                turn309_move = simHost.sim.moves[general.player]
                turn309_info_lines = list(bot.viewInfo.infoLines)

        simHost.run_between_turns(capture_turn309_state)

        self.begin_capturing_logging()
        winner = simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=5)
        self.assertNoFriendliesKilled(map, general)

        self.assertNotEqual('unset', turn309_move, 'the turn-309 capture callback never fired')
        self.assertIsNotNone(
            turn309_move,
            'the bot must submit a real move on turn 309 (in the live game the INFEASIBLE crash submitted None)')
        self.assertTrue(
            any(line.startswith('FE flow repair:') for line in turn309_info_lines),
            f'expected an FE flow repair viewInfo line on turn 309, got: {turn309_info_lines}')


    def test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans(self):
        """Pull the west city stack into the launch instead of stranding it mid-gather."""
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans___9rCt3OpS_---1--752.txtmap'
        trueMapFile = 'GameContinuationEntries/should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans___9rCt3OpS_---1--752.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 752, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=752)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves after turn 752
        simHost.queue_player_moves_str(enemyGeneral.player, '0,5->3,5->3,6->6,6->6,5->7,5->7,3->10,3->10,1->15,1->15,3->14,3->14,6->11,6->11,10->0,10')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '11,13->10,13->10,9->11,9->11,8->13,8->13,6->14,6  15,6->14,6->14,4->15,4->15,1->14,1  11,16->11,17  1,14->1,13->3,13->3,10  4,17->5,17  3,10->4,10->4,11')  # replay line for Human.exe
        # proof: bring the city through the general to the friendly choke.
        # simHost.queue_player_moves_str(general.player, '1,14->1,17->4,17->4,16->6,16->6,14->9,14->9,13')
        self.get_debug_render_bot(simHost, general.player)

        city = map.At(1, 14)
        cityArmy = city.army
        stack = city
        sentFromCity = 0
        cityMoveTurns: list[int] = []
        reachedChoke: int | None = None
        early_enemy_pokes: list[str] = []
        max_army_committed = 0

        def observe_launch() -> None:
            """Track the city branch and check the attacks the bot actually submits."""
            nonlocal stack, sentFromCity, reachedChoke, max_army_committed
            turn = simHost.sim.turn
            move = simHost.sim.moves[general.player]
            if turn >= 800 or move is None:
                return
            dest = map.At(*move.dest.coords)
            max_army_committed = max(max_army_committed, move.army_moved)
            if turn < 778 and dest.player == enemyGeneral.player and move.army_moved < 40:
                early_enemy_pokes.append(f't{turn} {move} ({move.army_moved}a)')
            if reachedChoke is not None or move.source.coords != stack.coords or move.move_half or dest.player != general.player:
                return
            if not cityMoveTurns:
                sentFromCity = move.army_moved
            cityMoveTurns.append(turn)
            stack = dest
            if abs(stack.x - 9) + abs(stack.y - 13) <= 1 and turn + 1 < 800:
                reachedChoke = turn + 1

        simHost.run_between_turns(observe_launch)
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=48)
        self.assertNoFriendliesKilled(map, general)

        self.assertTrue(cityMoveTurns, 'The city never sent its stack toward the choke')
        firstPull = cityMoveTurns[0]
        self.assertLessEqual(firstPull, 760, f'The city did not reinforce early: {cityMoveTurns}')
        self.assertGreaterEqual(sentFromCity, cityArmy - 1, 'The plan spent city production, not its original stack')
        self.assertEqual(list(range(firstPull, firstPull + 3)), cityMoveTurns[:3],
                         f'The city stack stalled before its first merge: {cityMoveTurns}')
        self.assertIsNotNone(reachedChoke, f'The city stack stopped short of the choke: {cityMoveTurns}')
        self.assertLessEqual(reachedChoke, 780, f'The city stack reached the choke too late: {cityMoveTurns}')
        self.assertEqual([], early_enemy_pokes, 'Small attacks before the enemy round launch')
        self.assertGreaterEqual(max_army_committed, 100, 'The bot must use a consolidated stack')
        self.assertTileDifferentialGreaterThan(20, simHost, 'this isnt fucking rocket science, bot is playing like dogshit after intercepting if it even intercepts')

    def test_should_gather_before_choke_launch_at_round_start(self):
        debugMode = not TestBase.GLOBAL_BYPASS_REAL_TIME_TEST and True
        mapFile = 'GameContinuationEntries/should_gather_before_choke_launch_at_round_start___9rCt3OpS_---1--750.txtmap'
        trueMapFile = 'GameContinuationEntries/should_gather_before_choke_launch_at_round_start___9rCt3OpS_---1--750.truemap.txtmap'
        map, general, enemyGeneral = self.load_map_and_generals(trueMapFile, 750, fill_out_tiles=True)

        rawMap, _ = self.load_map_and_general(mapFile, respect_undiscovered=True, turn=750)

        self.enable_search_time_limits_and_disable_debug_asserts()
        simHost = GameSimulatorHost(map, player_with_viewer=general.player, playerMapVision=rawMap, allAfkExceptMapPlayer=True)
        # replay moves for the 28 turns after turn 750
        simHost.queue_player_moves_str(enemyGeneral.player, '13,2->13,1  13,0->13,1  0,5->3,5->3,6->6,6->6,5->7,5->7,3->10,3->10,1->15,1->15,3->14,3->14,5')  # replay moves: zzd_bot EK
        # simHost.queue_player_moves_str(general.player, '6,10->6,9  6,8->6,9  11,13->10,13->10,9->11,9->11,8->13,8->13,6->14,6  15,6->14,6->14,4->15,4->15,1->14,1  11,16->11,17  1,14->1,13->3,13->3,11')  # replay line for Human.exe
        # proof: stage the west, center, and east stacks before taking the choke city.
        # simHost.queue_player_moves_str(general.player, '2,10->3,10  1,14->1,13->3,13->3,10  4,14->4,15->6,15  4,17->4,16->6,16->6,15  6,15->6,12  15,13->11,13  3,10->3,9->4,9')
        bot = self.get_debug_render_bot(simHost, general.player)
        playerMap = simHost.get_player_map(general.player)

        gatherMoves = 0
        gatherEndTurn: int | None = None
        expansionTurn: int | None = None
        unusedLargeArmies: list[tuple[int, int, int]] = []
        forecastPlanned = False
        turns = 46

        def observe_gather_and_expansion() -> None:
            """Record actual gathers, then inspect the first fresh expansion plan."""
            nonlocal gatherMoves, gatherEndTurn, expansionTurn, unusedLargeArmies, forecastPlanned
            turn = simHost.sim.turn
            if turn >= 750 + turns or expansionTurn is not None:
                return
            if turn == 750:
                forecastPlanned = isinstance(bot.expansion_plan.selected_option, FogInterceptLaunchOption)
            if gatherEndTurn is None:
                move = simHost.sim.moves[general.player]
                if move is None:
                    return
                if move.dest.player == general.player and move.army_moved > 0:
                    gatherMoves += 1
                    return
                gatherEndTurn = turn

            plan = bot.expansion_plan
            if plan is None or plan.calculated_turn != turn or not plan.all_paths:
                return
            plannedSources = {
                step.source.tile_index
                for path in plan.all_paths
                for step in path.get_move_list()
                if step is not None
            }
            if not plannedSources:
                return
            expansionTurn = turn
            unusedLargeArmies = sorted(
                (tile.x, tile.y, tile.army)
                for tile in playerMap.pathable_tiles
                if tile.player == general.player and tile.army >= 7 and tile.tile_index not in plannedSources
            )

        simHost.run_between_turns(observe_gather_and_expansion)
        self.begin_capturing_logging()
        simHost.run_sim(run_real_time=debugMode and not self.GLOBAL_BYPASS_RENDERING, turn_time=0.25, turns=turns)
        self.assertNoFriendliesKilled(map, general)

        with self.subTest('opening bundle reserves a fog launch or choke gather'):
            self.assertTrue(forecastPlanned)
        with self.subTest('gather before expansion'):
            self.assertGreaterEqual(gatherMoves, 10, f'Gather ended at t{gatherEndTurn} after {gatherMoves} gather moves')
        with self.subTest('post-gather expansion uses large armies'):
            self.assertIsNotNone(expansionTurn, 'No expansion plan after the gather split ended')
            self.assertFalse(unusedLargeArmies, f'Expansion at t{expansionTurn} omitted large armies: {unusedLargeArmies}')

# FlowExpansion baseline history
# 0f 3p 0ig 26-12-08 post flow expand route optimization
# 2f 6p 0ig 26-12-21 after capacity-bounding round-end capture valuations
# 7f 6p 1ig 26-12-24 pre-change baseline before core play area hard sink
# 7f 6p 0ig 26-12-25 after core sink perf + fog intercept value competition + flank corridor fixes (identical nodes to core-sink after-baseline)
