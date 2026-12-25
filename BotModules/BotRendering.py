from __future__ import annotations
from BehaviorAlgorithms.ExpansionPlanPersistence import extract_persisted_option, serialize_persisted_options
from BehaviorAlgorithms.LaunchPlanOption import CommittedFogLaunch, CommittedGatherBranch

import typing

import logbook

import DebugHelper
import Utils
from Algorithms.LoopDetector import LoopDetector, LoopScoreResult
from ArmyTracker import (
    EMERGENCE_PATH_CONSISTENCY_FLOOR,
    GENERAL_PREDICTION_FAIR_ED_FLOOR_FRACTION,
    GENERAL_PREDICTION_GATE_FLOOR_FRACTION,
    spawn_fairness_prediction_value)
from MapMatrix import MapMatrixSet, MapMatrixInterface
from Models import Move
from Path import Path
from Sim.TextMapLoader import TextMapLoader
from FfaGeneralPlacement import FfaGeneralPlacement
from ViewInfo import TargetStyle, PathColorer, ViewInfo, PlayerGeneralPredictionTarget
from base import Colors
from base.client.map import MapBase, PLAYER_CHAR_BY_INDEX
from ViewInfo import ViewInfo

from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpander
from EarlyExpandUtils import serialize_city_expansion_plan
from BotModules.BotSerialization import BotSerialization
from BotModules import BotFfaKillGather
from BotModules import BotFfaEndgame
from BotModules import BotGeneralSafety
from base.client.tile import Tile

if typing.TYPE_CHECKING:
    import EklipZBot

class BotRendering:
    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown
    # and test_should_commit_wrp_hunt_when_enemy_cannot_defend: render only pending results or route remainder.
    @staticmethod
    def get_stealth_wrp_route_for_render(bot: EklipZBot) -> Path | None:
        """Return the remaining committed route or a completed pending WRP route."""
        state = bot.stealth_all_in
        if state is not None and state.committed_route is not None:
            if state.committed_route.length > 0:
                return state.committed_route
            return None
        if (state is None
                and bot.stealth_hunt_render_path is not None
                and bot.stealth_hunt_render_path.length > 0):
            return bot.stealth_hunt_render_path

        job = (
            state.wrp_job
            if state is not None
            else bot.stealth_hunt_job)
        # StealthWrpJob.done is a plain bool (not a threading.Event) - every
        # other caller reads it as `not job.done`. is_set() threw every turn
        # a hunt job was pending, dropping the move entirely (live t129+).
        if job is None or not job.done or job.result_tile_indexes is None:
            return None

        wrp_path = Path()
        for tile_index in job.result_tile_indexes:
            wrp_path.add_next(bot._map.tiles_by_index[tile_index])
        if wrp_path.length == 0:
            return None
        if state is None:
            return wrp_path

        wrp_tiles = wrp_path.tileList
        if (not wrp_tiles
                or wrp_tiles[0].tile_index != state.entry_tile.tile_index):
            return None
        route = Path()
        for tile in state.flank_path.tileList:
            route.add_next(tile)
        for tile in wrp_tiles[1:]:
            route.add_next(tile)
        return route if route.length > 0 else None

    @staticmethod
    def render_general_prediction_weights_in_view_info(bot: EklipZBot) -> None:
        """
        Render the enemy general prediction evidence on the enemy's remaining
        candidate tiles only (nothing renders for tiles that are not valid
        general positions):

        - bottom left 'sfN.N': spawn fairness weight, gated by
          info_render_general_prediction_spawn_fairness_weights
        - top right 'edBNN': emergence distance bonus (the distance-sum
          component of the emergence locality contribution), gated by
          info_render_general_prediction_emergence_locality_weights
        - above bottom right 'sNN': the score the prediction actually selects
          on - clip(fairEd - 0.85*maxFairEd) * clip(gate - 0.2*maxGate), the
          same product as get_predicted_target_player_general_location's
          gated pick, when its prerequisites hold; otherwise the additive
          composite (fairness contribution + gated emergence locality - the
          pick's connected-spread BFS term is not replicated here).

        @param bot: the bot whose viewInfo receives the text.
        """
        enemyPlayer = bot.targetPlayer
        if enemyPlayer == -1 and len(bot._map.players) == 2:
            enemyPlayer = 1 - bot._map.player_index
        if enemyPlayer == -1:
            return

        validRaw = bot.armyTracker.valid_general_positions_by_player[enemyPlayer].raw
        weightsRaw = bot.armyTracker.spawn_fairness_weights_by_player[enemyPlayer].raw

        # prep_view_info_for_render can run twice per turn (bot make_move and
        # the sim viewer frame) with no clear_for_next_turn between them, and
        # tiles can leave the candidate set (or even pathable_tiles, e.g. a
        # fog tile resolving to a mountain) between populates - strip our own
        # labels anywhere they exist so eliminated candidates never keep
        # showing stale prediction text.
        for tile in bot._map.tiles_by_index:
            tileIndex = tile.tile_index
            staleText = bot.viewInfo.bottomLeftGridText.raw[tileIndex]
            if staleText is not None and staleText.startswith('sf'):
                bot.viewInfo.bottomLeftGridText.raw[tileIndex] = None
            staleText = bot.viewInfo.topRightGridText.raw[tileIndex]
            if staleText is not None and staleText.startswith('ed'):
                bot.viewInfo.topRightGridText.raw[tileIndex] = None
            staleText = bot.viewInfo.bottomMidRightGridText.raw[tileIndex]
            if staleText is not None and staleText.startswith('s'):
                bot.viewInfo.bottomMidRightGridText.raw[tileIndex] = None

        if bot.info_render_general_prediction_spawn_fairness_weights and bot.armyTracker.spawn_fairness_active:
            for tile in bot._map.pathable_tiles:
                if tile.discovered or tile.isCity or not validRaw[tile.tile_index]:
                    continue
                bot.viewInfo.bottomLeftGridText.raw[tile.tile_index] = f'sf{weightsRaw[tile.tile_index]:.1f}'

        bonusMatrix: MapMatrixInterface[float] | None = None
        penaltyMatrix: MapMatrixInterface[float] | None = None
        if (
                bot.info_render_general_prediction_emergence_locality_weights
                and bot.targetPlayer != -1
                and bot.shortest_path_to_target_player is not None
        ):
            expectedGeneralDistance = bot.shortest_path_to_target_player.length
            bonusMatrix = bot.armyTracker.build_emergence_distance_bonus_matrix(
                bot.targetPlayer,
                expectedGeneralDistance)
            # Tests/test_GeneralPrediction.py::GeneralPredictionTests.test_should_infer_bottom_right_spawn_from_emergence_direction - path-consistency source weights gate emergence locality, matching get_predicted_target_player_general_location.
            sourceWeights = bot.armyTracker.build_emergence_path_source_weights(
                bot.targetPlayer,
                bot.win_condition_analyzer.city_contestation_history)
            if len(sourceWeights) > 0:
                distanceToOurGeneral = bot._map.get_distance_matrix_including_obstacles(bot.general)
                penaltyMatrix = bot.armyTracker.build_emergence_path_consistency_penalty_matrix(
                    bot.targetPlayer,
                    sourceWeights,
                    distanceToOurGeneral,
                    expectedGeneralDistance)
            for tile in bot._map.pathable_tiles:
                if tile.discovered or tile.isCity or not validRaw[tile.tile_index]:
                    continue
                bot.viewInfo.topRightGridText.raw[tile.tile_index] = f'edB{bonusMatrix.raw[tile.tile_index]:.0f}'

        # Collect the pick inputs per valid candidate in one pass (turn maxima
        # are unknown until every candidate is scored), then render the score
        # the pick selects on - the fairEd x gate product when the gated
        # formula's prerequisites hold, else the additive composite.
        tileScores: typing.List[typing.Tuple[Tile, float, float, float]] = []
        maxFairEd = 0.0
        maxGate = 0.0
        # Same neutral-1.0 handling as the pick: weights are always 1.0 when
        # inactive, so the contribution would be a uniform +20 per tile -
        # scaled to zero here to match the pick's additive composite.
        sfPredictionFactor = 1.0 if bot.armyTracker.spawn_fairness_active else 0.0
        for tile in bot._map.pathable_tiles:
            if tile.discovered or tile.isCity or not validRaw[tile.tile_index]:
                continue
            tileIndex = tile.tile_index
            bonus = bonusMatrix.raw[tileIndex] if bonusMatrix is not None else 0.0
            penalty = penaltyMatrix.raw[tileIndex] if penaltyMatrix is not None else 0.0
            fairEd = bonus * (weightsRaw[tileIndex] ** 3)
            gateValue = max(EMERGENCE_PATH_CONSISTENCY_FLOOR, 1.0 - penalty)
            netValue = bot.armyTracker.emergenceLocationMap[enemyPlayer][tile] * 10 + bonus
            if netValue != 0 and penaltyMatrix is not None:
                netValue *= gateValue
            composite = (
                spawn_fairness_prediction_value(weightsRaw[tileIndex])
                * sfPredictionFactor
                + netValue)
            tileScores.append((tile, fairEd, gateValue, composite))
            maxFairEd = max(maxFairEd, fairEd)
            maxGate = max(maxGate, gateValue)

        gatedReady = (
            bot.armyTracker.spawn_fairness_active
            and bonusMatrix is not None
            and penaltyMatrix is not None
            and maxFairEd > 0)
        for tile, fairEd, gateValue, composite in tileScores:
            if gatedReady:
                score = (
                    max(0.0, fairEd - GENERAL_PREDICTION_FAIR_ED_FLOOR_FRACTION * maxFairEd)
                    * max(0.0, gateValue - GENERAL_PREDICTION_GATE_FLOOR_FRACTION * maxGate))
            else:
                score = composite
            bot.viewInfo.bottomMidRightGridText.raw[tile.tile_index] = f's{score:.0f}'

    @staticmethod
    def populate_predicted_general_targets(viewInfo: ViewInfo, map: MapBase, placement: FfaGeneralPlacement) -> None:
        """
        Emit one large prediction ring per living player whose general is still
        unknown, seeded from the joint FFA placement. Known generals
        (map.generals[player] set), dead players, and our own general get no
        marker - only genuinely predicted locations are drawn.

        Tests: UnitTests/test_FfaGeneralPlacement.py
        """
        # Rebuild rather than append so repeated populate calls within one frame
        # cannot duplicate markers.
        viewInfo.predicted_general_targets = []
        for player in map.players:
            if player.dead or player.capturedBy is not None or player.index == map.player_index:
                continue
            if map.generals[player.index] is not None:
                continue
            if player.index >= len(placement.positions):
                continue
            seed = placement.positions[player.index]
            if seed is None:
                continue
            viewInfo.predicted_general_targets.append(
                PlayerGeneralPredictionTarget(tile=seed, player=player.index))

    @staticmethod
    def prep_view_info_for_render(bot: EklipZBot, move=None):
        viewInfo = bot.viewInfo
        map: MapBase = bot._map
        viewInfo.board_analysis = bot.board_analysis
        viewInfo.targetingArmy = bot.targetingArmy
        viewInfo.armyTracker = bot.armyTracker
        viewInfo.dangerAnalyzer = bot.dangerAnalyzer
        viewInfo.currentPath = bot.curPath
        viewInfo.gatherNodes = bot.gatherNodes
        viewInfo.redGatherNodes = bot.redGatherTreeNodes
        viewInfo.render_intergeneral_analysis_chokes = bot.info_render_intergeneral_analysis_chokes
        viewInfo.allIn = bot.is_all_in_losing
        viewInfo.timings = bot.timings
        viewInfo.allInCounter = bot.all_in_losing_counter
        viewInfo.givingUpCounter = bot.giving_up_counter
        viewInfo.targetPlayer = bot.targetPlayer
        viewInfo.generalApproximations = bot.generalApproximations
        viewInfo.playerTargetScores = bot.playerTargetScores

        stealthWrpRoute = BotRendering.get_stealth_wrp_route_for_render(bot)
        if stealthWrpRoute is not None:
            viewInfo.color_path(
                PathColorer(
                    stealthWrpRoute,
                    255, 105, 180,
                    alpha=255,
                    alphaDecreaseRate=0,
                    alphaMinimum=255))

        movePath = Path()
        if move is not None:
            movePath.add_next(move.source)
            movePath.add_next(move.dest)
            viewInfo.color_path(
                PathColorer(
                    movePath,
                    254, 254, 254,
                    alpha=255,
                    alphaDecreaseRate=0
                ),
                renderOnBottom=True)

        if bot.armyTracker is not None:
            if bot.info_render_army_emergence_values:
                for tile in map.reachable_tiles:
                    val = bot.armyTracker.emergenceLocationMap[bot.targetPlayer][tile]
                    if val != 0:
                        textVal = f"e{val:.1f}"
                        viewInfo.bottomMidRightGridText[tile] = textVal

            # General prediction only re-runs on turns where the prediction is missing or invalidated, and viewInfo
            # is cleared every turn, so render these stored per-tile contributions here every turn instead.
            BotRendering.render_general_prediction_weights_in_view_info(bot)

            # Per-player FFA predicted-general rings (known generals are skipped inside).
            BotRendering.populate_predicted_general_targets(
                viewInfo, map, bot.armyTracker.ffa_general_placement)

            for tile in bot.armyTracker.dropped_fog_tiles_this_turn:
                viewInfo.add_targeted_tile(tile, TargetStyle.RED)

            for tile in bot.armyTracker.decremented_fog_tiles_this_turn:
                viewInfo.add_targeted_tile(tile, TargetStyle.GREEN)

        if bot.info_render_gather_locality_values and bot.gatherAnalyzer is not None:
            for tile in map.pathable_tiles:
                if tile.player == bot.general.player:
                    viewInfo.bottomMidRightGridText[tile] = f'l{bot.gatherAnalyzer.gather_locality_map[tile]}'

        if bot.info_render_tile_deltas:
            BotRendering.render_tile_deltas_in_view_info(bot.viewInfo, map)
        if bot.info_render_tile_states:
            BotRendering.render_tile_state_in_view_info(bot.viewInfo, map)

        if bot.target_player_gather_path is not None:
            alpha = 140
            minAlpha = 100
            alphaDec = 5
            viewInfo.color_path(PathColorer(bot.target_player_gather_path, 60, 50, 0, alpha, alphaDec, minAlpha))

        if bot.board_analysis.intergeneral_analysis is not None:
            nonZoneMatrix = MapMatrixSet(map)
            for tile in map.get_all_tiles():
                if tile not in bot.board_analysis.core_play_area_matrix:
                    nonZoneMatrix.add(tile)
            viewInfo.add_map_zone(nonZoneMatrix, (100, 100, 50), alpha=35)

            if bot.info_render_board_analysis_zones:
                viewInfo.add_map_division(bot.board_analysis.core_play_area_matrix, (10, 230, 0), alpha=150)
                viewInfo.add_map_division(bot.board_analysis.extended_play_area_matrix, (255, 230, 0), alpha=150)
                viewInfo.add_map_division(bot.board_analysis.flank_danger_play_area_matrix, (205, 80, 40), alpha=255)
                viewInfo.add_map_division(bot.board_analysis.flankable_fog_area_matrix, (0, 0, 0), alpha=255)
                viewInfo.add_map_zone(bot.board_analysis.flankable_fog_area_matrix, (255, 255, 255), alpha=40)
                viewInfo.add_map_zone(bot.board_analysis.backwards_tiles, (50, 100, 50), 75)

        viewInfo.team_cycle_stats = bot.opponent_tracker.current_team_cycle_stats
        viewInfo.team_last_cycle_stats = bot.opponent_tracker.get_last_cycle_stats_per_team()
        viewInfo.player_fog_tile_counts = bot.opponent_tracker.get_all_player_fog_tile_count_dict()
        viewInfo.player_fog_risks = [bot.opponent_tracker.get_approximate_fog_army_risk(p) for p in range(len(map.players))]

        if bot.info_render_centrality_distances:
            for tile in map.get_all_tiles():
                # 1000000 is the MapMatrix sentinel stamped on every tile that was never scored
                # as a central-defense candidate, and 250 is the pre-calc initVal (see
                # BotCentralDefense.calculate_central_defense_point / BoardAnalyzer init) - anything
                # over 200 is noise on a board this size, so don't print it at all.
                centralityScore = bot.board_analysis.defense_centrality_sums[tile]
                if centralityScore <= 200:
                    viewInfo.bottomLeftGridText[tile] = f'cen{centralityScore:.0f}'

        if bot.info_render_pathway_distances:
            for tile in map.get_all_tiles():
                pw = bot.board_analysis.intergeneral_analysis.pathWayLookupMatrix.raw[tile.tile_index]
                if pw is None:
                    viewInfo.bottomLeftGridText[tile] = f'pwN'
                else:
                    viewInfo.bottomLeftGridText[tile] = f'pw{pw.distance}'

        if bot.enemy_attack_path is not None:
            viewInfo.color_path(PathColorer(
                bot.enemy_attack_path,
                255, 185, 75,
                alpha=255,
                alphaDecreaseRate=5
            ))

        if bot.targetPlayer >= 0 and not bot.targetPlayerExpectedGeneralLocation.isGeneral:
            for t in bot.alt_en_gen_positions[bot.targetPlayer]:
                viewInfo.add_targeted_tile(t, TargetStyle.YELLOW, radiusReduction=3)

        if bot.info_render_board_analysis_choke_widths and bot.board_analysis.intergeneral_analysis:
            for tile in map.get_all_tiles():
                w = ''
                if tile in bot.board_analysis.intergeneral_analysis.chokeWidths:
                    w = str(bot.board_analysis.intergeneral_analysis.chokeWidths[tile])
                viewInfo.topRightGridText[tile] = f'cw{w}'

        for p in bot.armyTracker.unconnectable_tiles:
            for t in p:
                viewInfo.add_targeted_tile(t, targetStyle=TargetStyle.RED, radiusReduction=-5)
        for p, matrix in enumerate(bot.armyTracker.player_connected_tiles):
            if not map.is_player_on_team_with(bot.player.index, p) and not map.players[p].dead:
                scaledColor = Utils.rescale_color(0.55, 0, 1.0, Colors.PLAYER_COLORS[p], Colors.GRAY_DARK)
                viewInfo.add_map_division(matrix, scaledColor, alpha=150)
                viewInfo.add_map_zone(matrix, scaledColor, alpha=65)

        if move is not None:
            viewInfo.color_path(PathColorer(
                movePath,
                254, 254, 254,
                alpha=135,
                alphaDecreaseRate=0
            ))

        if bot.info_render_defense_spanning_tree and bot.defensive_spanning_tree:
            viewInfo.add_map_division(bot.defensive_spanning_tree, Colors.WHITE, alpha=200, thickness=4)
            viewInfo.add_map_zone(bot.defensive_spanning_tree, Colors.P_MAROON, alpha=100)

        if bot.win_condition_analyzer.defend_cities:
            viewInfo.add_targeted_tiles_with_legend(bot.win_condition_analyzer.defend_cities, 'DEFEND CITIES', TargetStyle.PURPLE, radiusReduction=3)

        if bot.info_render_friendly_city_spanning_tree and bot.friendly_city_spanning_tree:
            viewInfo.add_map_zone(bot.friendly_city_spanning_tree, Colors.GOLD, alpha=50)

        if bot.info_render_tile_islands:
            for island in sorted(bot.tileIslandBuilder.all_tile_islands, key=lambda i: (i.team, str(i.name))):
                if island.name:
                    for tile in island.tile_set:
                        if viewInfo.topRightGridText[tile]:
                            viewInfo.midRightGridText[tile] = island.name
                        else:
                            viewInfo.topRightGridText[tile] = island.name

        if bot.last_flow_expander is not None and bot.last_flow_opt_collection is not None:
            if bot.info_render_flow_expand:
                BotRendering.render_flow_expand_in_view_info(bot, dontLogOpts=True)
            else:
                if bot.last_flow_expander.log_debug:
                    logbook.warning('FLOW_RENDER_SKIPPED info_render_flow_expand=False')

        if bot.info_render_enemy_vision_data and bot.targetPlayer != -1 and bot.armyTracker is not None:
            visRaw = bot.armyTracker.visible_tiles_by_player[bot.targetPlayer].raw
            for tile in map.tiles_by_index:
                viewInfo.midLeftGridText.raw[tile.tile_index] = f'+' if visRaw[tile.tile_index] else '-'
            seenRaw = bot.armyTracker.seen_tiles_by_player[bot.targetPlayer].raw
            for tile in map.tiles_by_index:
                viewInfo.midRightGridText.raw[tile.tile_index] = f'+' if seenRaw[tile.tile_index] else '-'

        # Tests/test_CityAnalyzer.py: the existing add_city_score_to_view_info render only fires inside the
        # city-capture flow while info_render_city_priority_debug_info is on, so neutral cities normally show
        # nothing. Under the always-on city-stats flag, every scored neutral city gets its main score
        # ('n{weighted value}', bottom left, same position the priority render uses) plus the loop
        # exploitability analysis ('l{score}x{distFactor}', bottom mid left) written per turn.
        if bot.info_render_neutral_city_scores:
            for cityTile, cityScore in bot.cityAnalyzer.city_scores.items():
                neutValue = cityScore.get_weighted_neutral_value(log=False)
                viewInfo.bottomLeftGridText[cityTile] = f'n{neutValue:.2f}'.rstrip('0').rstrip('.') if neutValue < 10 else f'n{neutValue:.0f}'
                viewInfo.bottomMidRightGridText[cityTile] = f'l{cityScore.loop_exploitability}'
                viewInfo.bottomMidLeftGridText[cityTile] = f'x{cityScore.loop_exploitability_factor:.1f}'
            for cityTile, cityScore in bot.cityAnalyzer.enemy_city_scores.items():
                enemyValue = cityScore.get_weighted_enemy_capture_value(log=False)
                viewInfo.bottomLeftGridText[cityTile] = f'e{enemyValue:.2f}'.rstrip('0').rstrip('.') if enemyValue < 10 else f'e{enemyValue:.0f}'
                viewInfo.bottomMidRightGridText[cityTile] = f'l{cityScore.loop_exploitability}'
                viewInfo.bottomMidLeftGridText[cityTile] = f'x{cityScore.loop_exploitability_factor:.1f}'

        # Tests/test_FlowAnalyzer.py: FlowAnalyzer min/max overlay. Rendered
        # last so it wins any slot contention while explicitly enabled.
        if bot.info_render_flow_analysis and bot.flow_analyzer is not None:
            flowMatrix = bot.flow_analyzer.tile_analysis_matrix
            for tile in map.tiles_by_index:
                entry = flowMatrix.raw[tile.tile_index]
                if entry is None:
                    continue
                viewInfo.topRightGridText.raw[tile.tile_index] = f'm{entry.min_extra_gather_moves_needed}-{entry.max_extra_gather_moves}'
                viewInfo.midRightGridText.raw[tile.tile_index] = f'a{entry.min_extra_gather_army}-{entry.max_extra_gather_army}'
                viewInfo.bottomRightGridText.raw[tile.tile_index] = f'c{entry.min_extra_capture_points}-{entry.max_extra_capture_points}'
                viewInfo.bottomMidLeftGridText.raw[tile.tile_index] = f'd{entry.depth_reached}'

    @staticmethod
    def render_flow_expand_in_view_info(bot: EklipZBot, dontLogOpts: bool = False):
        expander = bot.last_flow_expander
        optCollection = bot.last_flow_opt_collection
        vi: ViewInfo = bot.viewInfo
        general = expander.friendlyGeneral
        enemyGeneral = expander.enemyGeneral
        opts = optCollection.expansion_options

        optsSorted = sorted(opts, key=lambda opt: (opt.length, opt.econValue), reverse=True)

        first = set()
        dupes = set()
        first_option_by_tile = {}
        duplicate_option_details = []

        for opt in optsSorted:
            for tile in opt.tileSet:
                if tile in first:
                    dupes.add(tile)
                    duplicate_option_details.append(
                        f'{tile.x},{tile.y}: first={first_option_by_tile[tile]} duplicate={str(opt)}'
                    )
                else:
                    first.add(tile)
                    first_option_by_tile[tile] = str(opt)

        if len(dupes) > 0:
            vi.add_targeted_tiles_with_legend(dupes, 'GRAY = DUPLICATE FLOW OPTION TILES', TargetStyle.GRAY, radiusReduction=-1, )
        if dupes:
            vi.add_info_line('FE DUPE: ' + f'|'.join(f'{t.x},{t.y}' for t in dupes))
            logbook.warning(
                f'FLOW_RENDER_DUPLICATE_OPTION_TILES count={len(dupes)} '
                f'details=[{" || ".join(duplicate_option_details[:64])}]'
            )

        if optsSorted:
            try:
                bestOpt = next(filter(lambda opt: opt.length > 3, optsSorted))
            except StopIteration:
                bestOpt = optsSorted[0]

            vi.add_info_line_no_log(str(bestOpt) + '   ' + '|'.join(f'{t.x},{t.y}' for t in bestOpt.tileList))
            if enemyGeneral is not None:
                ArmyFlowExpander.add_flow_expansion_option_to_view_info(bot._map, bestOpt, general.player, enemyGeneral.player, vi)

        if not dontLogOpts:
            vi.add_info_line('-------- v all options --------')
            for opt in opts:
                vi.add_info_line_no_log(str(opt) + '   ' + '|'.join(f'{t.x},{t.y}' for t in opt.tileList))
                if enemyGeneral is not None:
                    ArmyFlowExpander.add_flow_expansion_option_to_view_info(bot._map, opt, general.player, enemyGeneral.player, vi)

        flowGraph = expander.flow_graph
        if flowGraph is not None:
            arrowsBefore = len(vi.arrows)
            ArmyFlowExpander.add_flow_graph_to_view_info(flowGraph, vi, lastRun=expander.last_run, noLog=True)
            arrowsAfter = len(vi.arrows)
            noNeutRoots = len(flowGraph.root_flow_nodes_no_neut)
            noNeutEdges = sum(len(node.flow_to) for node in flowGraph.root_flow_nodes_no_neut)
            incNeutRoots = len(flowGraph.root_flow_nodes_inc_neut)
            incNeutEdges = sum(len(node.flow_to) for node in flowGraph.root_flow_nodes_inc_neut)
            if expander.log_debug:
                logbook.warning(
                    f'FLOW_RENDER_GRAPH rootsNoNeut={noNeutRoots} rootEdgesNoNeut={noNeutEdges} '
                    f'rootsIncNeut={incNeutRoots} rootEdgesIncNeut={incNeutEdges} '
                    f'arrowsAdded={arrowsAfter - arrowsBefore} arrowsTotal={arrowsAfter}'
                )

            # Render red target circles around islands connected to fake nodes
            graph_data = expander.flow_graph_data
            if graph_data is not None:
                fake_connected_island_ids = set()
                fake_connected_island_ids.update(graph_data.disconnected_component_island_ids)
                fake_connected_island_ids.update(graph_data.directed_repair_source_island_ids)
                fake_connected_island_ids.update(graph_data.directed_repair_sink_island_ids)
                fake_connected_island_ids.update(graph_data.overflow_dump_target_island_ids)

                if fake_connected_island_ids:
                    for island_id in fake_connected_island_ids:
                        island = expander.island_builder.tile_islands_by_unique_id.get(island_id)
                        if island is not None:
                            for tile in island.tile_set:
                                vi.add_targeted_tile(tile, TargetStyle.RED, radiusReduction=-5)
        if not bot.info_render_tile_islands:
            # renderIslandNames=False in main game logs: island ids/names are
            # superseded by the general-prediction overlay. Flow-expand debug
            # viewInfos and tile-island test classes call
            # add_tile_islands_to_view_info directly with names enabled.
            expander.island_builder.add_tile_islands_to_view_info(vi, printIslandInfoLines=False, renderIslandNames=False, renderIslandColors=False)

    @staticmethod
    def mark_tile(bot: EklipZBot, tile, alpha=100):
        bot.viewInfo.evaluatedGrid[tile.x][tile.y] = alpha

    @staticmethod
    def render_tile_deltas_in_view_info(viewInfo: ViewInfo, map: MapBase):
        for tile in map.tiles_by_index:
            renderMore = False
            if (
                    tile.delta.armyMovedHere
                    or tile.delta.lostSight
                    or tile.delta.gainedSight
                    or tile.delta.discovered
                    or tile.delta.armyDelta != 0
                    or tile.delta.unexplainedDelta != 0
                    or tile.delta.fromTile is not None
                    or tile.delta.toTile is not None
            ):
                renderMore = True

            s = []
            if tile.delta.armyMovedHere:
                s.append('M')
            if tile.delta.imperfectArmyDelta:
                s.append('I')
            if tile.delta.lostSight:
                s.append('L')
            if tile.delta.gainedSight:
                s.append('G')
            if tile.delta.discovered:
                s.append('D')
            s.append(' ')
            viewInfo.bottomRightGridText.raw[tile.tile_index] = ''.join(s)

            if tile.delta.armyDelta != 0:
                viewInfo.bottomLeftGridText.raw[tile.tile_index] = f'd{tile.delta.armyDelta:+d}'
            if tile.delta.unexplainedDelta != 0:
                viewInfo.bottomMidLeftGridText.raw[tile.tile_index] = f'u{tile.delta.unexplainedDelta:+d}'
            if renderMore:
                moves = ''
                if tile.delta.toTile and tile.delta.fromTile:
                    moves = f'{str(tile.delta.fromTile)}-{str(tile.delta.toTile)}'
                elif tile.delta.fromTile:
                    moves = f'<-{str(tile.delta.fromTile)}'
                elif tile.delta.toTile:
                    moves = f'->{str(tile.delta.toTile)}'
                viewInfo.topRightGridText.raw[tile.tile_index] = moves
                viewInfo.midRightGridText.raw[tile.tile_index] = f'{tile.delta.oldArmy}'
                if tile.delta.oldOwner != tile.delta.newOwner:
                    viewInfo.bottomMidRightGridText.raw[tile.tile_index] = f'{tile.delta.oldOwner}-{tile.delta.newOwner}'

    @staticmethod
    def render_tile_state_in_view_info(viewInfo: ViewInfo, map: MapBase):
        for tile in map.tiles_by_index:
            s = []
            if tile.isPathable:
                pass
            else:
                s.append('-')
            if tile in map.pathable_tiles:
                pass
            else:
                s.append('-')
            if tile.isCostlyNeutralCity:
                s.append('C')
            if tile not in map.reachable_tiles:
                s.append('X')
            if tile.isObstacle:
                s.append('O')
            if tile.isMountain:
                s.append('M')
            if tile.overridePathable is not None:
                if tile.overridePathable:
                    s.append('p')
                else:
                    s.append('z')
            s.append(' ')
            viewInfo.bottomMidRightGridText.raw[tile.tile_index] = ''.join(s)

    @staticmethod
    def add_city_score_to_view_info(score, viewInfo):
        tile = score.tile
        viewInfo.topRightGridText[tile] = f'r{f"{score.city_relevance_score:.2f}".strip("0")}'
        viewInfo.midRightGridText[tile] = f'e{f"{score.city_expandability_score:.2f}".strip("0")}'
        viewInfo.bottomMidRightGridText[tile] = f'd{f"{score.city_defensability_score:.2f}".strip("0")}'
        viewInfo.bottomRightGridText[tile] = f'g{f"{score.city_general_defense_score:.2f}".strip("0")}'

        if tile.player >= 0:
            scoreVal = score.get_weighted_enemy_capture_value()
            viewInfo.bottomLeftGridText[tile] = f'e{f"{scoreVal:.2f}".strip("0")}'
        else:
            scoreVal = score.get_weighted_neutral_value()
            viewInfo.bottomLeftGridText[tile] = f'n{f"{scoreVal:.2f}".strip("0")}'

    # Crossing loop paths (contiguous crossing tile sets) each get their own target color so
    # the two sides of an abusable loop read as distinct fronts in the debug render.
    LOOP_PATH_TARGET_STYLES: typing.List[TargetStyle] = [
        TargetStyle.GOLD,
        TargetStyle.TEAL,
        TargetStyle.ORANGE,
        TargetStyle.PURPLE,
        TargetStyle.YELLOW,
        TargetStyle.BLUE,
        TargetStyle.WHITE,
        TargetStyle.GREEN,
    ]

    LOOP_BAND_COLOR_SHIFTS: typing.Tuple[typing.Tuple[int, int, int], ...] = (
        (0, 0, 0),
        (30, -30, 30),
        (-30, 30, -30),
        (30, 30, -30),
        (-30, -30, 30),
        (30, -30, -30),
        (-30, 30, 30),
    )
    """Per-analysis pink offsets applied to P_PINK so each city's loop band draws as a
    noticeably different color when several analyses land on the same turn."""

    @staticmethod
    def render_city_loop_analysis(bot: EklipZBot, city: Tile | None = None):
        """
        Drains CityAnalyzer.new_loop_analyses - the positive loop-exploitability analyses that were
        freshly computed this turn (cache misses since the last pathability invalidation).

        Renders, per contributing band:
        - pink-family target circles over every tile in the rubber-band cycle - each successive
          analysis gets a +-30 RGB-shifted variant of P_PINK and a 2px smaller radius so multiple
          cities' bands on the same turn are distinguishable
        - each contiguous crossing tile set targeted in its own TargetStyle color
        - CD## (crossing depth) text on each crossing tile, top-right position

        By default only two analyses get tile marks per turn: the fresh analysis for the neutral
        city closest to our general, and the fresh analysis for the enemy city closest to our
        general (whose exploitability is measured against the predicted enemy general). Every
        fresh analysis still emits its info line (it is the decision record). Pass `city` to
        render that specific city's cached analysis instead (debug use: the bands are pulled
        from the loop caches so an older analysis can be drawn on demand).

        The tile marks are gated on bot.info_render_neutral_city_scores (the always-on city stat
        flag). Enemy-city analyses get their own info line variant.
        Tests: Tests/test_CityAnalyzer.py::test_should_not_take_contested_neutral_city_on_enemy_frontline.
        """
        freshAnalyses = bot.cityAnalyzer.new_loop_analyses
        bot.cityAnalyzer.new_loop_analyses = []

        for analysisCity, result in freshAnalyses:
            factor = LoopDetector.compute_exploitability_factor(result.score)
            if analysisCity in bot.cityAnalyzer.enemy_city_scores:
                bot.viewInfo.add_info_line(
                    f'loop exploitability {result.score} (x{factor:.2f}) on ENEMY {str(analysisCity)} - city is loop-abusable for whoever holds it')
            else:
                bot.viewInfo.add_info_line(
                    f'loop exploitability {result.score} (x{factor:.2f} dist factor) on {str(analysisCity)} - treating city as further from our general')

        renderAnalyses: typing.List[typing.Tuple[Tile, LoopScoreResult]] = []
        if city is not None:
            result = bot.cityAnalyzer._loop_analysis_cache.get(city)
            if result is None:
                result = bot.cityAnalyzer._enemy_loop_analysis_cache.get(city)
            if result is not None:
                renderAnalyses.append((city, result))
                if all(analysisCity is not city for analysisCity, _ in freshAnalyses):
                    factor = LoopDetector.compute_exploitability_factor(result.score)
                    bot.viewInfo.add_info_line(
                        f'loop exploitability {result.score} (x{factor:.2f}) on {str(city)} - explicit debug render')
        elif len(freshAnalyses) > 0:
            # by default only the closest fresh analyses draw marks: the neutral city nearest our
            # general (loop risk to us) AND the enemy city nearest our general (its loop info is
            # computed against the predicted enemy general - how abusable it is for them to hold).
            neutralAnalyses = [
                entry for entry in freshAnalyses
                if entry[0] not in bot.cityAnalyzer.enemy_city_scores]
            if len(neutralAnalyses) > 0:
                renderAnalyses.append(
                    min(neutralAnalyses, key=lambda entry: bot._map.get_distance_between(entry[0], bot.general)))
            enemyAnalyses = [
                entry for entry in freshAnalyses
                if entry[0] in bot.cityAnalyzer.enemy_city_scores]
            if len(enemyAnalyses) > 0:
                renderAnalyses.append(
                    min(enemyAnalyses, key=lambda entry: bot._map.get_distance_between(entry[0], bot.general)))

        if not bot.info_render_neutral_city_scores or len(renderAnalyses) == 0:
            return

        styleIndex = 0
        bandSetIndex = 0
        for analysisCity, result in renderAnalyses:
            shift = BotRendering.LOOP_BAND_COLOR_SHIFTS[bandSetIndex % len(BotRendering.LOOP_BAND_COLOR_SHIFTS)]
            bandColor = (
                min(255, max(0, Colors.P_PINK[0] + shift[0])),
                min(255, max(0, Colors.P_PINK[1] + shift[1])),
                min(255, max(0, Colors.P_PINK[2] + shift[2])))
            bandRadiusReduction = 4 + bandSetIndex * 2
            bandSetIndex += 1

            for bandAnalysis in result.bands:
                for bandTile in bandAnalysis.band.tiles:
                    bot.viewInfo.add_targeted_tile(bandTile, bandColor, radiusReduction=bandRadiusReduction)
                for crossingPath in (bandAnalysis.path_a, bandAnalysis.path_b):
                    targetStyle = BotRendering.LOOP_PATH_TARGET_STYLES[styleIndex % len(BotRendering.LOOP_PATH_TARGET_STYLES)]
                    styleIndex += 1
                    for crossingTile, crossingDepth in crossingPath:
                        bot.viewInfo.add_targeted_tile(crossingTile, targetStyle, radiusReduction=2)
                        bot.viewInfo.topRightGridText[crossingTile] = f'CD{crossingDepth:02d}'

    @staticmethod
    def render_intercept_plan(bot: EklipZBot, plan, colorIndex: int = 0):
        targetStyle = TargetStyle(((colorIndex + 1) % 9) + 1)
        for tile, interceptInfo in plan.common_intercept_chokes.items():
            bot.viewInfo.add_targeted_tile(tile, targetStyle, radiusReduction=11 - colorIndex)

            bot.viewInfo.bottomMidRightGridText[tile] = f'cw{interceptInfo.max_choke_width}'

            bot.viewInfo.bottomMidLeftGridText[tile] = f'ic{interceptInfo.max_intercept_turn_offset}'

            bot.viewInfo.bottomLeftGridText[tile] = f'it{interceptInfo.max_delay_turns}'

            bot.viewInfo.midRightGridText[tile] = f'im{interceptInfo.max_extra_moves_to_capture}'

        if DebugHelper.is_debug_or_unit_test_mode():
            bot.viewInfo.add_info_line(f'  intChokes @{plan.target_tile} = {targetStyle}')

        if DebugHelper.is_debug_or_unit_test_mode():
            for dist, opt in plan.intercept_options.items():
                logbook.info(f'intercept plan opt {plan.target_tile} dist {dist}: {str(opt)}')

    @staticmethod
    def dump_turn_data_to_string(bot: EklipZBot):
        charMap = PLAYER_CHAR_BY_INDEX

        # with bot.perf_timer.begin_move_event('dump_turn_data_after_send_move'):
        data = []

        data.append(f'bot_target_player={bot.targetPlayer}')
        if bot.targetPlayerExpectedGeneralLocation and bot.targetPlayer != -1:
            data.append(f'targetPlayerExpectedGeneralLocation={bot.targetPlayerExpectedGeneralLocation.x},{bot.targetPlayerExpectedGeneralLocation.y}')
        if bot.locked_launch_point is not None:
            data.append(f'bot_locked_launch_point={bot.locked_launch_point.x},{bot.locked_launch_point.y}')
        data.append(f'bot_is_all_in_losing={bot.is_all_in_losing}')
        data.append(f'bot_all_in_losing_counter={bot.all_in_losing_counter}')

        data.append(f'bot_is_winning_gather_cyclic={bot.is_winning_gather_cyclic}')
        data.append(f'bot_is_all_in_army_advantage={bot.is_all_in_army_advantage}')
        data.append(f'bot_all_in_army_advantage_counter={bot.all_in_army_advantage_counter}')
        data.append(f'bot_all_in_army_advantage_cycle={bot.all_in_army_advantage_cycle}')
        # Tests/test_AllIn.py::AllInTests.test_should_stop_allinning_and_city_after_failed_attack:
        # Dump resume-only all-in/city and failed-attack state so continuation tests preserve the live failed attack branch.
        data.append(f'bot_all_in_city_behind={bot.all_in_city_behind}')
        data.append(f'bot_defend_economy={bot.defend_economy}')
        data.append(f'bot_attack_failed_turn={bot.attackFailedTurn}')
        data.append(f'bot_count_failed_quick_attacks={bot.countFailedQuickAttacks}')
        data.append(f'bot_count_failed_high_depth_attacks={bot.countFailedHighDepthAttacks}')
        data.append(f'bot_last_target_attack_turn={bot.lastTargetAttackTurn}')
        if bot.fog_launch_deadline is not None:
            deadline = bot.fog_launch_deadline
            data.append(f'bot_fog_launch_deadline={deadline.player},{deadline.cutoff}')

        data.append(f'bot_force_far_gathers={bot.force_far_gathers}')
        data.append(f'bot_force_far_gathers_turns={bot.force_far_gathers_turns}')
        data.append(f'bot_force_far_gathers_sleep_turns={bot.force_far_gathers_sleep_turns}')
        if bot.timings is not None:
            data.append(f'bot_timings_launch_timing={bot.timings.launchTiming}')
            data.append(f'bot_timings_split_turns={bot.timings.splitTurns}')
            data.append(f'bot_timings_quick_expand_turns={bot.timings.quickExpandTurns}')
            data.append(f'bot_timings_cycle_turns={bot.timings.cycleTurns}')
            data.append(f'bot_timings_disallow_enemy_gather={bot.timings.disallowEnemyGather}')

        data.append(f'bot_is_rapid_capturing_neut_cities={bot.is_rapid_capturing_neut_cities}')
        data.append(f'bot_is_blocking_neutral_city_captures={bot.is_blocking_neutral_city_captures}')
        data.append(f'bot_was_allowing_neutral_cities_last_turn={bot.was_allowing_neutral_cities_last_turn}')
        # Tests/test_Expansion.py::ExpansionTests.test_should_value_all_city_capture_plan_segments:
        # the uncommitted city/F25 plan is cross-turn decision state and must survive resume intact.
        serialized_city_expand_plan = serialize_city_expansion_plan(bot.city_expand_plan)
        if serialized_city_expand_plan != '':
            data.append(f'bot_city_expand_plan={serialized_city_expand_plan}')
        # Tests/test_CityContestation.py CityContestationTests.test_should_serialize_and_deserialize_city_capture_plan_tiles:
        # Resume tests need the existing city plan preserved so CITY_SAFETY_NEGS existing-plan behavior can be exercised.
        data.append(f'bot_city_capture_plan_tiles={BotSerialization.convert_tile_set_to_string(bot, bot.city_capture_plan_tiles)}')
        data.append(f'bot_city_capture_plan_last_updated={bot.city_capture_plan_last_updated}')
        # UnitTests/test_FfaEndgame.py::FfaEndgameTests.test_last_targeted_neutral_city_txtmap_round_trip:
        # the neutral-city relevance bonus is cross-turn commitment state, including when TURTLE
        # consumes the city planner directly before the normal expansion pass-through can mark it.
        if bot.cityAnalyzer is not None and bot.cityAnalyzer.last_targeted_neut_city is not None:
            data.append(f'bot_last_targeted_neut_city={bot.cityAnalyzer.last_targeted_neut_city.x},{bot.cityAnalyzer.last_targeted_neut_city.y}')
        data.append(f'bot_finishing_exploration={bot.finishing_exploration}')
        if bot.targetingArmy:
            data.append(f'bot_targeting_army={bot.targetingArmy.tile.x},{bot.targetingArmy.tile.y}')
        # A segmented flow plan committed to curPath cannot be represented by the
        # legacy Path string (which loses independent segment heads and half flags),
        # so it round-trips as a persisted-option record plus priority/delay/turn
        # metadata that BotSerialization restores via restore_segmented_option.
        # Unsegmented paths keep the legacy bot_cur_path serialization unchanged.
        if bot.curPath is not None and bot.curPath.flow_paths:
            _cur_flow_rec = extract_persisted_option(bot.curPath, bot._map.turn)
            if _cur_flow_rec is not None:
                data.append(f'bot_cur_flow_path={serialize_persisted_options([_cur_flow_rec])}')
                data.append(f'bot_cur_flow_path_prio={bot.curPathPrio}')
                data.append(f'bot_cur_flow_path_delay={bot.curPath.requiredDelay}')
                data.append(f'bot_cur_flow_path_turn={bot._map.turn}')
                if isinstance(bot.curPath, CommittedFogLaunch):
                    contact = bot.curPath.contact
                    data.append(f'bot_cur_fog_launch={contact.turn},{contact.enemy_army},{contact.player},{contact.march_moves}')
                elif isinstance(bot.curPath, CommittedGatherBranch):
                    data.append('bot_cur_gather_branch=True')
        else:
            data.append(f'bot_cur_path={str(bot.curPath)}')
        # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather
        # Resume an accepted QK under its original defense budget, not as a fresh attack.
        if bot.committed_quick_kill is not None:
            data.append(f'bot_committed_quick_kill={bot.committed_quick_kill}')
            data.append(f'bot_committed_quick_kill_cutoff={bot.committed_quick_kill_cutoff}')
        if bot.last_move is not None:
            data.append(f'bot_last_move={BotSerialization.convert_move_to_string(bot.last_move)}')
        # Tests/test_AllIn.py::AllInTests.test_should_keep_active_probe_when_rear_army_becomes_larger:
        # the committed probe head/waypoint is decision-relevant cross-turn
        # state - without it a txtmap resume re-runs find_probe's fresh
        # largest-army ranking and can strand the mid-route probe exactly like
        # the live t811/t812 bug. Restored by
        # BotProbeHunt.load_probe_hunt_from_resume_data.
        if bot.probe_hunt is not None:
            probeState = bot.probe_hunt
            data.append(f'bot_probe_hunt={probeState.target_player},{probeState.probe_tile_index},{probeState.target_tile_index}')
        # UnitTests/test_GatherLeafMoveTracking.py::test_last_leaf_gather_move_survives_txtmap_round_trip:
        # branch continuation is behavior-affecting cross-turn state, so it must round-trip through txtmap.
        if bot.last_leaf_gather_move is not None:
            data.append(f'bot_last_leaf_gather_move={BotSerialization.convert_move_to_string(bot.last_leaf_gather_move)}')
        # Tests/test_Gather.py::GatherTests.test_should_not_late_gather_through_drained_1s:
        # the round-frozen leaf snapshot is decision-relevant cross-turn state (it drives
        # gather penalties), so it must round-trip through txtmap like every other input.
        if bot.round_capture_leaf_moves is not None:
            data.append('bot_round_capture_leaf_moves='
                        + ';'.join(BotSerialization.convert_move_to_string(mv) for mv in bot.round_capture_leaf_moves))
            data.append(f'bot_round_capture_leaf_moves_round={bot.round_capture_leaf_moves_round}')
        # Tests/test_AllIn.py resume support: persist the committed stealth/WRP route so a txtmap
        # dumped mid-all-in reloads into the same committed state (restored by
        # BotStealthAllIn.load_committed_route_from_resume_data). str(Path) only contains the
        # remaining not-yet-walked nodes, which is exactly what must resume.
        if bot.stealth_all_in is not None and bot.stealth_all_in.committed_route is not None:
            stealthState = bot.stealth_all_in
            data.append(f'bot_stealth_committed_route={str(stealthState.committed_route)}')
            data.append(f'bot_stealth_launch_tile={stealthState.launch_tile.x},{stealthState.launch_tile.y}')
            data.append(f'bot_stealth_entry_tile={stealthState.entry_tile.x},{stealthState.entry_tile.y}')
            data.append(f'bot_stealth_flank_path={str(stealthState.flank_path)}')
            data.append(f'bot_stealth_launch_turn={stealthState.launch_turn}')
            data.append(f'bot_stealth_committed_turn={stealthState.committed_turn}')
            data.append(f'bot_stealth_generation={stealthState.generation}')
            data.append(f'bot_stealth_is_undefendable_hunt={stealthState.is_undefendable_hunt}')
            data.append(f'bot_stealth_is_truncated_front={stealthState.is_truncated_front}')
            data.append(f'bot_stealth_is_desperation_dive={stealthState.is_desperation_dive}')
            # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_avoid_contested_tiles_on_low_chance_quick_kill:
            # a mid-route txtmap resume must retain whether execution is constrained by offensive evasion.
            data.append(f'bot_stealth_is_offensive_evasion={stealthState.is_offensive_evasion}')
            data.append(f'bot_stealth_gather_fallback_turns={stealthState.used_normal_gather_fallback_turns}')
            # Tests/test_AllIn.py::AllInTests.test_should_keep_diving_general_candidates_after_revealing_empty_tile:
            # mid-route resumes need the commit-time army baseline so a wall revealed between
            # commit and dump is not re-flagged as new.
            data.append(
                'bot_stealth_route_army_snapshot='
                + ','.join(
                    f'{idx}:{army}'
                    for idx, army in stealthState.committed_route_army_snapshot.items()))
            data.append(f'bot_stealth_all_in_generation={bot.stealth_all_in_generation}')
        data.append(f'bot_stealth_cannot_kill_counter={bot.stealth_all_in_cannot_kill_counter}')
        # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_gather_kill_commitment_txtmap_round_trip -
        # the gather-kill target/player/arrival commitment controls future move selection and must survive txtmap resumes.
        if bot.committed_gather_kill_target is not None:
            data.append(f'bot_gather_kill_target={bot.committed_gather_kill_target.x},{bot.committed_gather_kill_target.y}')
        if bot.committed_gather_kill_player >= 0:
            data.append(f'bot_gather_kill_player={bot.committed_gather_kill_player}')
        if bot.committed_gather_kill_arrival_turn >= 0:
            data.append(f'bot_gather_kill_arrival_turn={bot.committed_gather_kill_arrival_turn}')
        # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_quick_kill_wrp_hunt_after_enemy_takes_city:
        # the undefendable-hunt hysteresis is decision-relevant cross-turn state and must
        # round-trip through txtmap or a mid-hunt resume re-evaluates with a blank memory.
        if bot.stealth_hunt_last_evaluation_turn >= 0:
            data.append(f'bot_stealth_hunt_last_evaluation_turn={bot.stealth_hunt_last_evaluation_turn}')
            data.append(f'bot_stealth_hunt_last_evaluated_army={bot.stealth_hunt_last_evaluated_army}')
            data.append(f'bot_stealth_hunt_last_evaluated_enemy_defense={bot.stealth_hunt_last_evaluated_enemy_defense}')

        # ECONOMY_README.md 'Efficiency cutoff': persist last round's gather-efficiency
        # floor so continuation tests restore the same bar (FlowAnalyzer.efficiency_cutoff).
        if bot.flow_analyzer is not None:
            data.append(f'bot_flow_gather_efficiency_cutoff={bot.flow_analyzer.efficiency_cutoff}')
            # The scalar alone cannot reconstruct a rolling window after resume; carry the
            # exact per-turn evidence so the cutoff does not get recomputed from a partial history.
            data.extend(bot.flow_analyzer.dump_efficiency_window_state())

        # Tests/test_FFA.py::FFATests.test_should_nonstop_all_in_weaker_player_when_three_left
        # persist the latched FFA endgame retaliation target and direct-kill history across
        # mid-fight txtmap resumes (capturedBy is runtime state not preserved on import).
        for key, value in BotFfaEndgame.save_state(bot).items():
            data.append(f'{key}={value}')

        # FFA (>2 living teams) kill-gather committed state, restored by
        # BotFfaKillGather.load_state from load_resume_data. Values never contain '='.
        for key, value in BotFfaKillGather.save_state(bot).items():
            data.append(f'{key}={value}')

        # General-safety reservation episodes/anchor/literal gather, restored by
        # BotGeneralSafety.load_state from load_resume_data. Values never contain '='.
        for key, value in BotGeneralSafety.save_state(bot).items():
            data.append(f'{key}={value}')

        for player in bot._map.players:
            char = charMap[player.index]
            unsafeUserName = bot._map.usernames[player.index].replace('=', '__')

            safeUserName = ''.join([i if ord(i) < 128 else ' ' for i in unsafeUserName])
            data.append(f'{char}Username={safeUserName}')
            data.append(f'{char}Tiles={player.tileCount}')
            data.append(f'{char}Score={player.score}')
            data.append(f'{char}StandingArmy={player.standingArmy}')
            data.append(f'{char}Stars={player.stars}')
            data.append(f'{char}CityCount={player.cityCount}')
            if player.general is not None:
                data.append(f'{char}General={player.general.x},{player.general.y}')
            data.append(f'{char}KnowsKingLocation={player.knowsKingLocation}')
            data.append(f'{char}KnowsKingSinceTurn={player.king_location_revealed_turn}')
            if bot._map.is_2v2:
                data.append(f'{char}KnowsAllyKingLocation={player.knowsAllyKingLocation}')
            data.append(f'{char}Dead={player.dead}')
            # Tests/test_FFA.py credited-kill persistence: write the authoritative has_kill flag
            # only when known so a SilentWar/unknown state round-trips as absent (None), never False.
            if player.has_kill is not None:
                data.append(f'{char}HasKill={player.has_kill}')
            data.append(f'{char}LeftGame={player.leftGame}')
            data.append(f'{char}LeftGameTurn={player.leftGameTurn}')
            data.append(f'{char}AggressionFactor={player.aggression_factor}')
            # Tests/test_FFA.py::FFATests.test_should_take_safe_cities_and_expand_twos_while_turtling:
            # FFA3 TURTLE uses this pairwise fighting inference to decide whether visible enemies
            # still suppress safe neutral-city work, so it must survive txtmap continuation.
            data.append(f'{char}FightingWithPlayer={player.fighting_with_player}')
            data.append(f'{char}Delta25Tiles={player.delta25tiles}')
            data.append(f'{char}Delta25Score={player.delta25score}')
            data.append(f'{char}CityGainedTurn={player.cityGainedTurn}')
            data.append(f'{char}CityLostTurn={player.cityLostTurn}')
            data.append(f'{char}LastSeenMoveTurn={player.last_seen_move_turn}')
            # Tests/test_Expansion.py::ExpansionTests.test_should_not_waste_expansion_move_into_enemy_imminent_capture:
            # enemy movement direction on the resume turn is required to distinguish a nonsense reversal
            # from the enemy's forward expansion after a txtmap continuation.
            if player.last_move is not None:
                data.append(f'{char}LastMove={TextMapLoader.dump_player_last_move(player.last_move)}')
            data.append(f'{char}Emergences={BotSerialization.convert_float_map_matrix_to_string(bot, bot.armyTracker.emergenceLocationMap[player.index])}')
            # UnitTests/test_SpawnFairness.py::SpawnFairnessTests.test_serialization_round_trip_and_missing_matrix_rebuild - persist negative weights so resumed games retain hard eliminations.
            data.append(f'{char}SpawnFairness={BotSerialization.convert_float_map_matrix_to_string(bot, bot.armyTracker.spawn_fairness_weights_by_player[player.index])}')
            data.append(f'{char}ValidGeneralPos={BotSerialization.convert_bool_map_matrix_to_string(bot, bot.armyTracker.valid_general_positions_by_player[player.index])}')
            # Soft-elimination bookkeeping must round-trip: the disabled flag
            # is the termination guarantee across resumes, and the tile set
            # keeps restore/debug state consistent.
            data.append(f'{char}SoftGenElim={BotSerialization.convert_tile_set_to_string(bot, bot.armyTracker.soft_eliminated_general_tiles_by_player[player.index])}')
            data.append(f'{char}SoftGenElimDisabled={1 if player.index in bot.armyTracker.general_soft_elimination_disabled else 0}')
            data.append(f'{char}TilesEverOwned={BotSerialization.convert_tile_set_to_string(bot, bot.armyTracker.tiles_ever_owned_by_player[player.index])}')
            # Initial pre-city expansion evidence must round-trip: it is the hard
            # geometric bound used to eliminate isolated spawn pockets on the first
            # large emergence. Tests: Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center
            data.append(f'{char}InitialExpansionTileCount={bot.armyTracker.initial_expansion_tile_counts[player.index]}')
            data.append(f'{char}InitialExpansionTileCountTurn={bot.armyTracker.initial_expansion_tile_count_turns[player.index]}')
            # UnitTests/test_ArmyTrackerEmergence.py::First25SpawnEliminationTests - first-25 combat
            # losses are accumulated over many turns and must survive a pre-turn-50 resume unchanged.
            data.append(f'{char}First25AnnihilatedArmy={bot.armyTracker.first25_annihilated_army_by_player[player.index]}')
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_weight_large_first_emergence_toward_expansion_center:
            # after a resume the serialized emergence matrix alone is not enough; the
            # tracker must still know the tile-count interior flood already ran so
            # re-limiting the first emergence cannot re-anchor it beside the army.
            data.append(f'{char}LargeFirstEmergenceWeighted={1 if player.index in bot.armyTracker.large_first_emergence_weighted_players else 0}')
            data.append(f'{char}LargeFirstEmergenceWeightedTurn={bot.armyTracker.large_first_emergence_weighted_turns.get(player.index, 0)}')
            data.append(f'{char}UneliminatedEmergences={BotSerialization.convert_tile_int_dict_to_string(bot, bot.armyTracker.uneliminated_emergence_events[player.index])}')
            data.append(f'{char}UneliminatedEmergenceCityPerfectInfo={BotSerialization.convert_tile_set_to_string(bot, bot.armyTracker.uneliminated_emergence_event_city_perfect_info[player.index])}')
            data.append(f'{char}UnrecapturedEmergences={BotSerialization.convert_tile_set_to_string(bot, bot.armyTracker.unrecaptured_emergence_events[player.index])}')
            # Joint FFA general-placement land evidence (frozen inverse-tileCount
            # weights + witnessed-transfer flags) so resumed games keep identical
            # centroids; missing key on legacy fixtures bootstraps from discovered
            # tiles only. Tests: UnitTests/test_FfaGeneralPlacement.py
            data.append(f'{char}GeneralLandEvidence={BotSerialization.convert_general_land_evidence_to_string(bot, bot.armyTracker.ffa_general_land_evidence[player.index])}')
            if len(bot.generalApproximations) > player.index:
                if bot.generalApproximations[player.index][3] is not None:
                    data.append(f'{char}_bot_general_approx={str(bot.generalApproximations[player.index][3])}')

        tempSet = set()
        neutDiscSet = set()
        lastMovedTiles: typing.Dict[Tile, int] = {}
        for tile in bot._map.get_all_tiles():
            if tile.isTempFogPrediction:
                tempSet.add(tile)
            if tile.discoveredAsNeutral:
                neutDiscSet.add(tile)
            # Serialize lastMovedTurn for tiles that moved recently (within last 5 turns)
            if tile.lastMovedTurn >= bot._map.turn - 5 and tile.lastMovedTurn >= 0:
                lastMovedTiles[tile] = tile.lastMovedTurn
        # Retained ex-general exclusion anchors for joint FFA placement (dead
        # players' former generals + discoveredExGeneralCity discoveries).
        data.append(f'FFAExGeneralBlockers={BotSerialization.convert_tile_set_to_string(bot, bot.armyTracker.ffa_general_placement.ex_general_blockers)}')
        # Joint FFA predicted-general positions so a resumed game restores the
        # same seeds as sticky no-info priors; '-1' slots for unplaced players.
        # Tests: UnitTests/test_FfaGeneralPlacement.py,
        # Tests/test_FogLandBuilder.py::FogLandBuilderTests.test_should_roundtrip_ffa_predicted_general_positions
        data.append(f'FFAPredictedGeneralPositions={BotSerialization.convert_general_positions_to_string(bot)}')
        data.append(f'First25AnnihilatedArmyLastTurn={bot.armyTracker.first25_annihilated_army_last_turn}')
        data.append(f'TempFogTiles={BotSerialization.convert_tile_set_to_string(bot, tempSet)}')
        data.append(f'DiscoveredNeutral={BotSerialization.convert_tile_set_to_string(bot, neutDiscSet)}')
        data.append(f'DefensiveSpanningTree={BotSerialization.convert_tile_set_to_string(bot, bot.defensive_spanning_tree)}')
        data.append(f'FriendlyCitySpanningTree={BotSerialization.convert_tile_set_to_string(bot, bot.friendly_city_spanning_tree)}')
        data.append(f'PersistedExpOpts={serialize_persisted_options(bot.persisted_expansion_options)}')
        # Scoped prior-move metadata for segmented persisted flow options.  A fresh
        # History on resume is empty, but next turn's reinjection
        # (advance_and_revalue_options) and the init_turn runtime-cache advance both
        # classify the actually-submitted move via history.move_history[turn-1].  Carry
        # just that one prior board turn's submitted move(s), keyed by turn, and only
        # when a segmented option exists to consume it - the global history is never
        # dumped.  BotSerialization.load_resume_data rehydrates the entry only when its
        # turn equals the loaded board's turn-1, so a mismatched/absent key is ignored.
        prior_turn = bot._map.turn - 1
        # Tests/test_FlowExpansionSegmentPersistence.py::FlowExpansionSegmentPersistenceTests.test_live_bot_curpath_and_prior_move_round_trip:
        # History deliberately records pass turns as None. Those entries are decision markers, not moves that can
        # consume a serialized segment head, so omit them here; a pass-only turn correctly round-trips as no prior move.
        prior_turn_moves: list[Move] = []
        if prior_turn in bot.history.move_history:
            prior_turn_moves = [mv for mv in bot.history.move_history[prior_turn] if mv is not None]
        if (any(opt.segment_starts for opt in bot.persisted_expansion_options)
                and len(prior_turn_moves) > 0):
            data.append(
                f'bot_flow_prior_move={prior_turn}:'
                + ';'.join(BotSerialization.convert_move_to_string(mv)
                           for mv in prior_turn_moves))
        data.extend(bot.win_condition_analyzer.dump_city_contestation_history())
        data.extend(bot.win_condition_analyzer.dump_recapture_lines())
        # UnitTests/test_WinConditionArmyUseExpectation.py::WinConditionArmyUseExpectationTests.test_expectation_survives_txtmap_round_trip:
        # the all-army-use expectation is round-pinned decision state and must resume unchanged.
        data.extend(bot.win_condition_analyzer.dump_expect_to_use_all_army_this_round())
        # Serialize lastMovedTurn as tile_index:turn pairs
        if lastMovedTiles:
            lastMovedStr = ','.join(f'{t.tile_index}:{turn}' for t, turn in lastMovedTiles.items())
            data.append(f'LastMovedTiles={lastMovedStr}')

        data.append(f'Armies={TextMapLoader.dump_armies(bot._map, bot.armyTracker.armies)}')

        data.append(bot.opponent_tracker.dump_to_string_data())
        data.append(BotSerialization.convert_army_tracker_seen_tiles_to_string(bot))

        # Serialize island_ids if tileIslandBuilder exists
        if bot.tileIslandBuilder is not None:
            data.append(BotSerialization.convert_island_builder_to_string(bot, bot.tileIslandBuilder))

        return '\n'.join(data)
