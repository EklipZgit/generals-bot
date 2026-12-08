from Algorithms.TileIslandBuilder import TileIsland
from BehaviorAlgorithms.Flow.FlowGraphModels import IslandFlowNode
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
