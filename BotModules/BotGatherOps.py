from __future__ import annotations

import time
import typing
from collections import deque

import BotModules as BM
import logbook

import DebugHelper
import Gather
import SearchUtils
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotRepetition import BotRepetition

from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRendering import BotRendering
from DangerAnalyzer import ThreatObj, ThreatType
from Gather import GatherTreeNode
from Path import Path, MoveListPath
from ViewInfo import TargetStyle
from Interfaces import MapMatrixInterface
from MapMatrix import MapMatrix, TileSet
from base.client.map import MapBase, Tile
from Models.Move import Move
import typing


if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

GATHER_SWITCH_POINT = 150

TreeMoveValueFunc = typing.Callable[[Tile, typing.Tuple | None], typing.Tuple | None]
TreeMoveValueFuncFactory = typing.Callable[[typing.List[GatherTreeNode] | None], TreeMoveValueFunc]


class BotGatherOps:
    @staticmethod
    def get_number_of_captures_in_gather_tree(bot: EklipZBot, gatherNodes: typing.List[GatherTreeNode], asPlayer: int = -2) -> int:
        if asPlayer == -2:
            asPlayer = bot._map.player_index

        if gatherNodes is None or len(gatherNodes) == 0:
            return 0

        sumCaps = SearchUtils.Counter(0)

        def c(n: GatherTreeNode):
            if not bot._map.is_tile_on_team_with(n.tile, asPlayer) and len(n.children) > 0:
                sumCaps.value += 1

        GatherTreeNode.foreach_tree_node(gatherNodes, forEachFunc=c)

        return sumCaps.value

    @staticmethod
    def convert_gather_to_move_list_path(bot: EklipZBot, gatherNodes, turnsUsed, value, moveOrderPriorityMinFunc) -> MoveListPath:
        gcp = Gather.GatherCapturePlan.build_from_root_nodes(bot._map, gatherNodes, negativeTiles=set(), searchingPlayer=bot._map.player_index, onlyCalculateFriendlyArmy=False, priorityMatrix=None, viewInfo=bot.viewInfo)
        moveListThing = []
        move = gcp.pop_first_move()
        while move:
            moveListThing.append(move)
            move = gcp.pop_first_move()

        bot.info(f'gath {len(gatherNodes)} root, moves {" - ".join([str(m) for m in moveListThing])}')
        return MoveListPath(moveListThing)

    @staticmethod
    def try_find_gather_move(
            bot: EklipZBot,
            threat: ThreatObj | None,
            defenseCriticalTileSet: typing.Set[Tile],
            leafMoves: typing.List[Move],
            needToKillTiles: typing.List[Tile],
    ) -> Move | None:
        tryGather = True
        player = bot._map.players[bot.general.player]
        enemyGather = False
        if (
                BM.BotDefense.BotDefense.get_approximate_fog_risk_deficit(bot) < 10
                and not bot._map.remainingPlayers > 2
                # and not bot.opponent_tracker.winning_on_economy(byRatio=1.1, cityValue=0)
        ):
            logbook.info("Forced enemyGather to true due to NOT winning_on_economy(by tiles only) and winning_on_army")
            enemyGather = True

        if BotStateQueries.is_all_in(bot):
            move = BM.BotCombatOps.BotCombatOps.try_find_flank_all_in(bot, bot.timings.get_turns_left_in_cycle(bot._map.turn))
            if move is not None:
                bot.info(f'flank all in {move}')
                return move

            return None

        neutralGather = False
        player = bot._map.players[bot.general.player]

        tileDeficitThreshold = bot._map.players[bot.targetPlayer].tileCount * 1.05
        if bot.makingUpTileDeficit:
            tileDeficitThreshold = bot._map.players[bot.targetPlayer].tileCount * 1.15 + 8

        if (
                not bot.defend_economy
                and bot.distance_from_general(bot.targetPlayerExpectedGeneralLocation) > 2
                and player.tileCount < tileDeficitThreshold
                and not (BotStateQueries.is_all_in(bot) or bot.all_in_losing_counter > 50)
        ):
            logbook.info("ayyyyyyyyyyyyyyyyyyyyyyyyy set enemyGather to True because we're behind on tiles")
            enemyGather = True
            bot.makingUpTileDeficit = True
        else:
            bot.makingUpTileDeficit = False

        if bot.defend_economy:
            logbook.info("we're playing defensively, neutralGather and enemyGather set to false...")
            neutralGather = False
            enemyGather = False

        if not tryGather:
            return None

        return BotGatherOps.get_main_gather_move(bot, defenseCriticalTileSet, leafMoves, enemyGather, neutralGather, needToKillTiles)

    @staticmethod
    def get_main_gather_move(
            bot: EklipZBot,
            defenseCriticalTileSet: typing.Set[Tile],
            leafMoves: typing.List[Move] | None,
            enemyGather: bool = False,
            neutralGather: bool = False,
            needToKillTiles: typing.List[Tile] | None = None,
    ) -> Move | None:
        if not needToKillTiles:
            needToKillTiles = []
        if not leafMoves:
            leafMoves = []

        if bot.quick_kill_city_plan_option is not None:
            city = bot.quick_kill_city_plan_option.tail.tile
            cutoff = 25 - bot.quick_kill_city_plan_option.length
            if city in bot.win_condition_analyzer.contestable_cities and bot.win_condition_analyzer.was_city_recently_contested(city, capture_cutoff_ago_turns=cutoff):
                bot.viewInfo.add_info_line(f'Bypassing econ defense due to recently contested city')
                return bot.quick_kill_city_plan_option.get_first_move()
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
            # the short city quick kill may not bypass econ defense while a positive fog-risk
            # deficit says the enemy deathball outmasses us; the city is not worth the cities.
            if bot.quick_kill_city_plan_option.length < 6 and (not bot.defend_economy or BM.BotDefense.BotDefense.get_approximate_fog_risk_deficit(bot) <= 0):
                bot.viewInfo.add_info_line(f'Bypassing econ defense due to short city quick kill')
                return bot.quick_kill_city_plan_option.get_first_move()

        gathString = ""
        gathStartTime = time.perf_counter()
        gatherTargets = bot.target_player_gather_targets.copy()
        gatherTargets = bot.defensive_spanning_tree.copy()
        path = BotPathingUtils.get_path_to_targets(bot, gatherTargets, fromTile=bot.win_condition_analyzer.best_target_player_attack_target, preferEnemy=not bot.all_in_city_behind and not bot.is_all_in_losing, avoidEnemyVision=True, avoidUsingExpandables=True)
        # get_path_to_targets returns None when no route reaches the gather targets (seen crashing
        # live + in Tests/test_BotBehavior.py baselines); None means nothing to add, not an error.
        if path is not None:
            gatherTargets.update(path.tileList)
        fogCoverage = (BM.BotExpansionOps.BotExpansionOps.get_fog_launch_coverage(bot, defenseCriticalTileSet)
                       if bot.likely_kill_push else None)
        if bot.likely_kill_push and bot.enemy_attack_path is not None:
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
            # enemy_attack_path runs enemy fog -> our general (tail = our general); the full
            # tileSet made 'defensive' gathers value captures past the midpoint into enemy land.
            # Only the home-side half (tail segment near our general) is reachable before the
            # incoming head arrives, so only it is a valid defense target.
            gatherTargets = ({fogCoverage.rally} if fogCoverage is not None else set(bot.enemy_attack_path.tileList[bot.enemy_attack_path.length // 2:]))
            if fogCoverage is not None:
                bot.info(f'LIKELY_KILL_PUSH_GATHER_TARGETS using fog rally {fogCoverage.rally} targets count={len(gatherTargets)} path={bot.enemy_attack_path}')
            else:
                bot.info(f'LIKELY_KILL_PUSH_GATHER_TARGETS using enemy_attack_path home-half targets count={len(gatherTargets)} path={bot.enemy_attack_path}')
        if len(gatherTargets) == 2:
            gatherTargets = set()
            gatherTargets.add(bot.general)
            gatherTargets.update(bot.launchPoints)
        gatherNegatives = defenseCriticalTileSet.copy()
        if bot.curPath:
            nextMove = bot.curPath.get_first_move()
            if nextMove:
                gatherNegatives.add(nextMove.source)

        genPlayer = bot._map.players[bot.general.player]

        inEnTerrSet = set()
        sumEnTerrArmy = 0
        if bot.targetPlayer >= 0:
            for tile in genPlayer.tiles:
                if bot._map.is_player_on_team_with(bot.territories.territoryMap[tile], bot.targetPlayer):
                    inEnTerrSet.add(tile)
                    sumEnTerrArmy += tile.army - 1
        isNonDominantFfa = BotStateQueries.is_still_ffa_and_non_dominant(bot)
        if (len(inEnTerrSet) < bot.player.tileCount // 6
                or (bot.targetPlayer != -1
                    and bot.opponent_tracker.get_current_team_scores_by_player(bot.player.index).standingArmy - sumEnTerrArmy < bot.opponent_tracker.get_current_team_scores_by_player(bot.targetPlayer).standingArmy * 0.9)):
            if not bot.currently_forcing_out_of_play_gathers and not bot.defend_economy and not isNonDominantFfa:
                gatherNegatives.update(inEnTerrSet)

        if bot.teammate_general is not None:
            allyPlayer = bot._map.players[bot.teammate_general.player]
            for tile in allyPlayer.tiles:
                if bot._map.is_player_on_team_with(bot.territories.territoryMap[tile], bot.targetPlayer):
                    gatherNegatives.add(tile)

        if bot.targetPlayer == -1:
            enemyGather = False

        if bot.timings.disallowEnemyGather:
            logbook.info("Enemy gather was disallowed in timings, skipping enemy and neutral gathering.")
            enemyGather = False
            neutralGather = False

        if (enemyGather or neutralGather) and not BotStateQueries.is_all_in(bot) and bot._map.turn >= 150:
            gathString += f" +leaf(enemy {enemyGather})"
            leafPruneStartTime = time.perf_counter()

            shortestLength = bot.shortest_path_to_target_player.length
            if not BotStateQueries.is_all_in(bot) and not bot.defend_economy and enemyGather and bot._map.turn >= 150 and leafMoves and not isNonDominantFfa:
                goodLeaves = bot.board_analysis.find_flank_leaves(
                    leafMoves,
                    minAltPathCount=2,
                    maxAltLength=shortestLength + shortestLength // 3)
                for goodLeaf in goodLeaves:
                    BotRendering.mark_tile(bot, goodLeaf.dest, 255)
                    gatherNegatives.add(goodLeaf.dest)

            if not isNonDominantFfa:
                for leaf in filter(lambda move: move.dest.player == bot.targetPlayer or (neutralGather and move.dest.player == -1), leafMoves):
                    if (
                            not (leaf.dest.isCity and leaf.dest.player == -1)
                            and leaf.dest not in bot.target_player_gather_targets
                    ):
                        if leaf.dest.player != bot.targetPlayer and leaf.dest.player >= 0:
                            continue
                        useTile = leaf.source
                        if leaf.dest.player == bot.targetPlayer:
                            useTile = leaf.dest

                        if (
                                bot.targetPlayer != -1
                                and not neutralGather
                                and (leaf.dest.player == -1 or leaf.source.player == -1)
                        ):
                            continue

                        if (
                            bot.territories.territoryMap.raw[useTile.tile_index] != bot.general.player
                            and bot.territories.territoryMap.raw[useTile.tile_index] not in bot._map.teammates
                            and (
                                BotPathingUtils.distance_from_target_path(bot, leaf.source) <= BotPathingUtils.distance_from_target_path(bot, leaf.dest)
                                or BotPathingUtils.distance_from_target_path(bot, leaf.source) > bot.shortest_path_to_target_player.length / 3
                            )
                        ):
                            continue

                        gatherNegatives.add(useTile)

            logbook.info(f"pruning leaves and stuff took {time.perf_counter() - leafPruneStartTime:.4f}")

        forceGatherToEnemy = BM.BotDefense.BotDefense.should_force_gather_to_enemy_tiles(bot)

        gatherPriorities = BotGatherOps.get_gather_tiebreak_matrix(bot)

        usingNeedToKill = len(needToKillTiles) > 0 and not bot.flanking and not bot.defend_economy

        if usingNeedToKill:
            gathString += " +needToKill"
            for tile in needToKillTiles:
                if tile in gatherTargets and bot.distance_from_general(tile) > 3:
                    continue

                if not forceGatherToEnemy:
                    BotRendering.mark_tile(bot, tile, 100)

                if forceGatherToEnemy:
                    def tile_remover(curTile: Tile):
                        if curTile not in needToKillTiles and curTile in gatherTargets:
                            gatherTargets.remove(curTile)

                    SearchUtils.breadth_first_foreach_fast_no_neut_cities(bot._map, [tile], 2, tile_remover)

                    gatherTargets.add(tile)

            if bot.timings.in_quick_expand_split(bot._map.turn) and forceGatherToEnemy:
                negCopy = gatherNegatives.copy()
                for pathTile in bot.target_player_gather_path.tileList:
                    negCopy.add(pathTile)

                targetTurns = 4
                with bot.perf_timer.begin_move_event(f'Timing Gather QE to enemy needToKill tiles depth {targetTurns}'):
                    move = BotGatherOps.timing_gather(
                        bot,
                        needToKillTiles,
                        negCopy,
                        skipTiles=set(genPlayer.cities),
                        force=True,
                        priorityTiles=None,
                        targetTurns=targetTurns,
                        includeGatherTreeNodesThatGatherNegative=False,
                        priorityMatrix=gatherPriorities)
                if move is not None:
                    if not isinstance(bot.curPath, MoveListPath):
                        bot.curPath = None
                    bot.info(
                        f"GATHER QE needToKill{gathString}! Gather move: {move} Duration {time.perf_counter() - gathStartTime:.4f}")
                    if not bot._map.is_player_on_team_with(move.dest.player, bot.general.player) and move.dest.player != -1:
                        bot.curPath = None
                    return BotRepetition.move_half_on_repetition(bot, move, 6, 4)
                else:
                    logbook.info("No QE needToKill gather move found")
        else:
            needToKillTiles = None

        with bot.perf_timer.begin_move_event(f'Timing Gather (normal / defensive)'):
            gatherNegatives = BotGatherOps.get_timing_gather_negatives_unioned(
                bot,
                gatherNegatives,
                is_need_to_kill_gather=usingNeedToKill)

            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
            # eligible quick-capture source tiles are gather negatives when safe, so the core
            # pre-gather (now running before quickCap) does not spend the army the quick cap needs.
            if not bot.defend_economy and not BotStateQueries.is_all_in(bot) and not bot.likely_kill_push:
                quickCapProtected = BM.BotExpansionOps.BotExpansionOps.get_quick_capture_protected_source_tiles(bot, defenseCriticalTileSet)
                if len(quickCapProtected) > 0:
                    gatherNegatives = gatherNegatives.union(quickCapProtected)

            if bot.currently_forcing_out_of_play_gathers or bot.defend_economy:
                if bot.currently_forcing_out_of_play_gathers:
                    gathString += " +out of play"
                if bot.defend_economy:
                    gathString += " +ecDef"
                    if bot.board_analysis.central_defense_point is not None:
                        gatherTargets = {bot.board_analysis.central_defense_point}
                        bot.viewInfo.add_targeted_tile(bot.board_analysis.central_defense_point, TargetStyle.TEAL)

                genPlayer = bot._map.players[bot.general.player]
                for tile in genPlayer.tiles:
                    if tile in bot.board_analysis.core_play_area_matrix and tile not in bot.tiles_gathered_to_this_cycle and tile.army > 1:
                        gatherPriorities.raw[tile.tile_index] -= 0.2
                    if tile not in bot.board_analysis.extended_play_area_matrix and tile not in bot.tiles_gathered_to_this_cycle and tile.army > 1:
                        gatherPriorities.raw[tile.tile_index] += 0.2

            useTrueValueGathered = False
            tgTurns = -1
            includeGatherTreeNodesThatGatherNegative = bot.defend_economy
            pruneToValuePerTurn = False
            distancePriorities = bot.board_analysis.intergeneral_analysis.bMap
            deficit = BM.BotDefense.BotDefense.get_approximate_fog_risk_deficit(bot)
            remainingCycleTurns = bot._map.remainingCycleTurns
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
            # the deficit capped at cityLimit=3 minus the path length drops below cycleTurn
            # long before the fog push arrives; an active likely_kill_push must keep the
            # full-round defensive gather block (and its own kill-push target logic) engaged.
            if bot.defend_economy and (bot.likely_kill_push or deficit - bot.shortest_path_to_target_player.length > bot._map.cycleTurn):
                turnInCycle = bot.timings.get_turn_in_cycle(bot._map.turn)
                centralDefensePoint = bot.board_analysis.central_defense_point
                centralDefenseDistance = bot.distance_from_general(centralDefensePoint)
                splitTurns = bot.timings.splitTurns
                launchTiming = bot.timings.launchTiming
                tgTurns = remainingCycleTurns - 5

                useTrueValueGathered = True

                gatherTargets = bot.defensive_spanning_tree.copy()
                path = BotPathingUtils.get_path_to_targets(bot, gatherTargets, fromTile=bot.win_condition_analyzer.best_target_player_attack_target, preferEnemy=not bot.all_in_city_behind and not bot.is_all_in_losing, avoidUsingExpandables=False)
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
                # get_path_to_targets returns None when no route reaches the targets (same crash
                # class as the guard above); None means nothing to add, not an error.
                if path is not None:
                    gatherTargets.update(path.tileList)
                if bot.likely_kill_push and bot.enemy_attack_path is not None:
                    # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
                    # enemy_attack_path runs enemy fog -> our general (tail = our general); the
                    # full tileSet made 'defensive' gathers value captures past the midpoint into
                    # enemy land. Only the home-side half (tail segment near our general) is
                    # reachable before the incoming head arrives, so only it is a valid defense
                    # target.
                    gatherTargets = ({fogCoverage.rally} if fogCoverage is not None else set(bot.enemy_attack_path.tileList[bot.enemy_attack_path.length // 2:]))
                    if fogCoverage is not None:
                        bot.info(f'LIKELY_KILL_PUSH_DEF_ECON_GATHER_TARGETS using fog rally {fogCoverage.rally} targets count={len(gatherTargets)} path={bot.enemy_attack_path}')
                    else:
                        bot.info(f'LIKELY_KILL_PUSH_DEF_ECON_GATHER_TARGETS using enemy_attack_path home-half targets count={len(gatherTargets)} path={bot.enemy_attack_path}')

                # gatherTargets = {centralDefensePoint}
                bot.info(
                    f'DEF_ECON_GATHER_TURNS turn={bot._map.turn} turnInCycle={turnInCycle} remainingCycleTurns={remainingCycleTurns} '
                    f'splitTurns={splitTurns} launchTiming={launchTiming} centralDefensePoint={centralDefensePoint} '
                    f'centralDefenseDistance={centralDefenseDistance} enemyAttackPath={str(bot.enemy_attack_path is not None)[0]} tgTurns={tgTurns}')
                # gatherTargets = gatherTargets.copy()
                if bot.enemy_attack_path is not None:
                    # gatherTargets = bot.enemy_attack_path.tileSet
                    if bot.opponent_tracker.winning_on_economy(byRatio=1.1, offset=-25):
                        gatherPriorities = None
                        tgTurns = bot._map.remainingCycleTurns - 5
                        useTrueValueGathered = False
                        includeGatherTreeNodesThatGatherNegative = True
                        distancePriorities = bot.board_analysis.intergeneral_analysis.aMap
                        gatherNegatives.update(bot.win_condition_analyzer.defend_cities)
                        gathString = f" +NO_MAT_RISKPATH {tgTurns}t" + gathString
                    else:
                        gathString = " +RISKPATH" + gathString
                if tgTurns < 10:
                    tgTurns = 10
                    # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
                    # under an active likely_kill_push we are short of the incoming push; pruning the
                    # defensive gather down to 80% (4*value//5) discards far gathered branches like 10,5(24a).
                    if not bot.likely_kill_push:
                        pruneToValuePerTurn = True

                tgTurns += bot.distance_from_general(centralDefensePoint)

                for t in gatherTargets:
                    bot.viewInfo.add_targeted_tile(t, TargetStyle.WHITE, radiusReduction=11)

            elif bot.defend_economy and len(gatherTargets) == 1 and bot.locked_launch_point in gatherTargets:
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_interrupt_larger_gather_with_worse_gather:
                # Keep the reserved gather feasible beyond the ordinary split;
                # prune spare turns instead of spending them on tiny feeders.
                deadline = bot.fog_launch_deadline
                if deadline is not None and deadline.player == bot.targetPlayer:
                    reservedTurns = min(remainingCycleTurns, deadline.cutoff - bot._map.turn)
                    splitTurnsLeft = bot.timings.splitTurns - bot.timings.get_turn_in_cycle(bot._map.turn)
                    if reservedTurns > max(0, splitTurnsLeft):
                        tgTurns = reservedTurns
                        pruneToValuePerTurn = True

            move = BotGatherOps.timing_gather(
                bot,
                [t for t in gatherTargets],
                gatherNegatives,
                skipTiles=None,
                force=True,
                priorityTiles=None,
                priorityMatrix=gatherPriorities,
                includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
                distancePriorities=distancePriorities,
                useTrueValueGathered=useTrueValueGathered,
                targetTurns=tgTurns,
                pruneToValuePerTurn=pruneToValuePerTurn)

        if move is not None:
            if move.dest.player != bot.player.index and move.dest not in bot.target_player_gather_targets and not bot.flanking and needToKillTiles is not None and move.dest in needToKillTiles:
                bot.timings.splitTurns += 1
                bot.timings.launchTiming += 1
                bot.info(f'INCREASED GATHER TIMES BECAUSE ATTACKING NEED TO KILL TILES. HOPEFULLY WE ARE DEFENSIVE ?')

            if move.source.isCity or move.source.isGeneral:
                bot.cities_gathered_this_cycle.add(move.source)

            if move.dest.isCity and move.dest.player == bot.player.index and move.dest in bot.cities_gathered_this_cycle:
                bot.cities_gathered_this_cycle.remove(move.dest)

            if not isinstance(bot.curPath, MoveListPath):
                bot.curPath = None
            bot.info(
                f"GATHER {gathString}! Gather move: {move} Duration {time.perf_counter() - gathStartTime:.3f}, {tgTurns}t")
            return BotRepetition.move_half_on_repetition(bot, move, 6, 4)
        else:
            logbook.info("No gather move found")

        return None

    @staticmethod
    def get_capture_first_tree_move_prio_func(bot: EklipZBot) -> typing.Callable[[Tile, typing.Any], typing.Any]:
        """Return an ordering-only leaf priority func for an already-built gather forest."""
        def capture_first_value_func(curTile: Tile, currentPriorityObject):
            lastTile = None
            if currentPriorityObject:
                (_, _, lastTile) = currentPriorityObject
            return (
                lastTile is None or not bot._map.is_tile_friendly(lastTile),
                curTile.isSwamp,
                curTile
            )

        return capture_first_value_func

    @staticmethod
    def get_gather_to_target_tile(
            bot: EklipZBot,
            target: Tile,
            maxTime: float,
            gatherTurns: int,
            negativeSet: typing.Set[Tile] | None = None,
            targetArmy: int = -1,
            useTrueValueGathered=False,
            includeGatherTreeNodesThatGatherNegative=False,
            maximizeArmyGatheredPerTurn: bool = False
    ) -> typing.Tuple[Move | None, int, int, typing.Union[None, typing.List[GatherTreeNode]]]:
        targets = [target]
        gatherTuple = BotGatherOps.get_gather_to_target_tiles(
            bot,
            targets,
            maxTime,
            gatherTurns,
            negativeSet,
            targetArmy,
            useTrueValueGathered=useTrueValueGathered,
            includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
            maximizeArmyGatheredPerTurn=maximizeArmyGatheredPerTurn)
        return gatherTuple

    @staticmethod
    def timing_gather(
            bot: EklipZBot,
            startTiles: typing.List[Tile],
            negativeTiles: typing.Set[Tile] | None = None,
            skipTiles: typing.Set[Tile] | None = None,
            force=False,
            priorityTiles: typing.Set[Tile] | None = None,
            targetTurns=-1,
            includeGatherTreeNodesThatGatherNegative=False,
            useTrueValueGathered: bool = False,
            pruneToValuePerTurn: bool = False,
            priorityMatrix: MapMatrixInterface[float] | None = None,
            distancePriorities: MapMatrixInterface[int] | None = None,
            logStuff: bool = False
    ) -> Move | None:
        """

        :param bot:
        :param startTiles:
        :param negativeTiles:
        :param skipTiles:
        :param force:
        :param priorityTiles:
        :param targetTurns: If -1 means
        :param includeGatherTreeNodesThatGatherNegative:
        :param useTrueValueGathered:
        :param pruneToValuePerTurn:
        :param priorityMatrix:
        :param distancePriorities:
        :param logStuff:
        :return:
        """
        turnOffset = bot._map.turn + bot.timings.offsetTurns
        turnCycleOffset = turnOffset % bot.timings.cycleTurns

        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: gathers that
        # are not themselves attacks (no enemy tile among the start tiles) may not route through
        # unattackable enemy land - skipTiles are treated as impassable by the gather searches.
        # Gathers aimed at enemy tiles keep full traversal because crossing third-party land to
        # reach the locked target is legal.
        attackGather = False
        if startTiles is not None:
            for startTile in startTiles:
                if startTile is not None and startTile.player >= 0 and BotStateQueries.is_tile_enemy(bot, startTile):
                    attackGather = True
                    break
        ffaBannedGatherTiles: typing.Set[Tile] = set()
        if not attackGather:
            ffaBannedGatherTiles = BotStateQueries.get_ffa_unattackable_tiles(bot)
            if len(ffaBannedGatherTiles) > 0:
                if skipTiles is None:
                    skipTiles = set(ffaBannedGatherTiles)
                else:
                    skipTiles = set(skipTiles).union(ffaBannedGatherTiles)

        # When not defending economy and not likely kill push, order cities/generals late in the already-built gather forest.
        # When defending economy or likely kill push, do NOT deprioritize them in leaf ordering.
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # early defensive pre-gathers inside the split with no visible threat must still
        # delay city tiles in leaf ordering so the core armies feed the gather first.
        inEarlyPreGather = turnCycleOffset < bot.timings.splitTurns and bot.dangerAnalyzer.fastestThreat is None
        delayCities = (not bot.defend_economy or inEarlyPreGather) and not (
            bot.likely_kill_push and len(bot._map.players[bot._map.player_index].cities) > 1 and not inEarlyPreGather
        )
        # Tests/test_Gather.py::test_should_continue_gather_branch_after_initial_leaf_move_4_turns:
        # every use of this selector inside gather evaluation must be built against the forest
        # whose leaves are being ordered, so pass a factory rather than a forestless closure.
        def build_gather_node_move_selector_func(gatherNodes: typing.List[GatherTreeNode] | None) -> TreeMoveValueFunc:
            return BotGatherOps.get_tree_move_most_army_value_distance_factored_func(
                bot,
                delayCities=delayCities,
                gatherNodes=gatherNodes)
        # if bot.likely_kill_push:
        #     potThreat = bot.dangerAnalyzer.fastestPotentialThreat
        #     if potThreat is None and bot.enemy_attack_path is not None:
        #         aa = ArmyAnalyzer(bot._map, bot.enemy_attack_path.start.tile, bot.enemy_attack_path.tail.tile)
        #         potThreat = ThreatObj(bot.enemy_attack_path.length, bot.enemy_attack_path.value, bot.enemy_attack_path, ThreatType.Vision, armyAnalysis=aa)
        #     if potThreat is not None:
        #         gatherNodeMoveSelectorFunc = BM.BotDefense.BotDefense.get_defense_tree_move_prio_func(bot, potThreat)

        if force or (bot._map.turn >= 50 and turnCycleOffset < bot.timings.splitTurns and startTiles is not None and len(startTiles) > 0):
            bot.finishing_exploration = False
            if targetTurns != -1:
                depth = targetTurns
            else:
                depth = bot.timings.splitTurns - turnCycleOffset

                if depth < 0:
                    depth += bot.timings.cycleTurns // 2
                    pruneToValuePerTurn = True

                if pruneToValuePerTurn and depth < 10:
                    depth = 10

            if depth > GATHER_SWITCH_POINT:
                with bot.perf_timer.begin_move_event(f"USING OLD MST GATH depth {depth}"):
                    gatherNodes = BotGatherOps.build_mst(bot, startTiles, 1.0, depth - 1, negativeTiles)
                    gatherNodes = Gather.prune_mst_to_turns(
                        gatherNodes,
                        depth - 1,
                        bot.general.player,
                        preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
                        noLog=not logStuff)
                gatherMove = BotGatherOps.get_tree_move_default(bot, gatherNodes)
                if gatherMove is not None:
                    bot.viewInfo.add_info_line(
                        f"OLD LEAF MST GATHER MOVE! {gatherMove.source.x},{gatherMove.source.y} -> {gatherMove.dest.x},{gatherMove.dest.y}  leafGatherDepth: {depth}")
                    bot.gatherNodes = gatherNodes
                    return BotRepetition.move_half_on_repetition(bot, gatherMove, 6)
            else:
                skipFunc = None
                if BotStateQueries.is_still_ffa_and_non_dominant(bot):
                    skipFunc = lambda tile, tilePriorityObject: not tile.discovered or tile in ffaBannedGatherTiles

                startTileStr = 'no start tiles'
                if startTiles and len(startTiles) > 0:
                    startTiles = [t for t in startTiles if t is not None]
                    startTileStr = f'@{" | ".join([str(t) for t in sorted(startTiles, key=lambda st: bot.board_analysis.intergeneral_analysis.bMap.raw[st.tile_index])])}'
                bot.info(f'GathParams: depth {depth}, mat {str(priorityMatrix is not None)[0]}, useTrue {str(useTrueValueGathered)[0]}, incNeg {str(includeGatherTreeNodesThatGatherNegative)[0]}, {startTileStr}')

                if distancePriorities is None:
                    distancePriorities = bot.board_analysis.intergeneral_analysis.bMap
                # priorityMatrix = priorityMatrix.copy()
                # priorityMatrix.negate_in_place()

                move, value, turnsUsed, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
                    bot,
                    startTiles,
                    0.05,
                    depth,
                    negativeTiles,
                    useTrueValueGathered=useTrueValueGathered,
                    includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
                    skipTiles=skipTiles,
                    distPriorityMap=distancePriorities,
                    leafMoveSelectionValueFuncFactory=build_gather_node_move_selector_func,
                    priorityMatrix=priorityMatrix,
                    shouldLog=logStuff,
                    # maximizeArmyGatheredPerTurn=pruneToValuePerTurn,
                )

                if gatherNodes is None:
                    bot.info(f'ERR timing_gather failed {depth}t with get_gather_to_target_tiles...? @{startTiles}')
                    for t in startTiles:
                        bot.viewInfo.add_targeted_tile(t, TargetStyle.TEAL)
                    value, turnsUsed, gatherNodes = Gather.knapsack_depth_gather_with_values(
                        bot._map,
                        startTiles,
                        depth,
                        negativeTiles=negativeTiles,
                        searchingPlayer=bot.general.player,
                        skipFunc=skipFunc,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
                        skipTiles=skipTiles,
                        distPriorityMap=distancePriorities,
                        priorityTiles=priorityTiles,
                        useTrueValueGathered=useTrueValueGathered,
                        includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
                        incrementBackward=False,
                        priorityMatrix=priorityMatrix,
                        shouldLog=logStuff)

                if pruneToValuePerTurn:
                    minGather = value // 3
                    reason = ''
                    if bot.defend_economy:
                        minGather = 4 * value // 5
                        reason = 'ECON DEF '
                    prefer = set()
                    for t in bot.player.tiles:
                        if t.army <= 1:
                            prefer.add(t)
                    prunedCount, prunedValue, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                        gatherNodes,
                        minArmy=minGather,
                        searchingPlayer=bot.general.player,
                        teams=MapBase.get_teams_array(bot._map),
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
                        allowNegative=includeGatherTreeNodesThatGatherNegative,
                        noLog=not logStuff,
                        allowBranchPrune=True
                    )
                    turnsUsed = prunedCount
                    value = prunedValue
                    bot.viewInfo.add_info_line(f"{reason}pruned to max G/T {prunedValue:.1f}/{prunedCount}t  {prunedValue/max(1, prunedCount):.2f}vt (min {minGather:.0f})  (from {value:.1f}/{turnsUsed}t  {value/max(1, turnsUsed):.2f}vt)")
                    turnInCycle = bot.timings.get_turn_in_cycle(bot._map.turn)
                    # if prunedCount + turnInCycle > bot.timings.splitTurns:
                    #     newSplit = prunedCount + turnInCycle
                    #     bot.viewInfo.add_info_line(f'updating timings to gatherSplit {newSplit} due to defensive gather')
                    #     bot.timings.splitTurns = newSplit
                    #     bot.timings.launchTiming = max(bot.timings.splitTurns, bot.timings.launchTiming)

                bot.gatherNodes = gatherNodes

                # Tests/test_Gather.py::test_should_continue_gather_branch_after_initial_leaf_move_4_turns:
                # rebuild the selector against the final post-prune forest so its continuation-leaf
                # leading tiebreak is computed from the same tree that is about to move.
                gatherNodeMoveSelectorFunc = build_gather_node_move_selector_func(bot.gatherNodes)

                if bot.info_render_gather_values and priorityMatrix:
                    for t in bot._map.reachable_tiles:
                        val = priorityMatrix.raw[t.tile_index]
                        if val:
                            bot.viewInfo.topRightGridText.raw[t.tile_index] = f'g{str(round(val, 3)).lstrip("0").replace("-0", "-")}'
                move = BotGatherOps.get_tree_move_default(bot, bot.gatherNodes, gatherNodeMoveSelectorFunc)
                if move is not None:
                    bot.curPath = None
                    # bot.curPath = BotGatherOps.convert_gather_to_move_list_path(bot, gatherNodes, turnsUsed, value, gatherNodeMoveSelectorFunc)
                    return BotRepetition.move_half_on_repetition(bot, move, 6, 4)
                else:
                    logbook.info("NO MOVE WAS RETURNED FOR timing_gather?????????????????????")

        else:
            bot.finishing_exploration = True
            bot.viewInfo.add_info_line("finishExp=True in timing_gather because outside cycle...?")
            logbook.info(f"No timing move because outside gather timing window. Timings: {str(bot.timings)}")
        return None

    @staticmethod
    def get_defensive_gather_to_target_tiles(
            bot: EklipZBot,
            targets,
            maxTime,
            gatherTurns,
            negativeSet=None,
            targetArmy=-1,
            useTrueValueGathered=False,
            leafMoveSelectionValueFunc=None,
            includeGatherTreeNodesThatGatherNegative=False,
            maximizeArmyGatheredPerTurn: bool = False,
            additionalIncrement: int = 0,
            distPriorityMap: MapMatrix[int] | None = None,
            depthPriorityMap: MapMatrix[int] | None = None,
            priorityMatrix: MapMatrixInterface[float] | None = None,
            skipTiles: TileSet | None = None,
            shouldLog: bool = False,
            fastMode: bool = False
    ) -> typing.Tuple[Move | None, int, int, typing.Union[None, typing.List[GatherTreeNode]]]:
        """
        Build/prune the defensive gather forest and choose its first leaf move.
        leafMoveSelectionValueFunc is used only in that final leaf-ordering step,
        after forest construction/pruning; it does not affect forest membership.
        """
        if useTrueValueGathered and targetArmy > -1:
            targetArmy += 1

        if additionalIncrement != 0 and targetArmy > 0:
            targetArmy = targetArmy + additionalIncrement * gatherTurns // 2

        gatherNodes = Gather.knapsack_depth_gather(
            bot._map,
            targets,
            gatherTurns,
            targetArmy,
            distPriorityMap=distPriorityMap,
            depthPriorityMap=depthPriorityMap,
            negativeTiles=negativeSet,
            searchingPlayer=bot.general.player,
            viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
            useTrueValueGathered=useTrueValueGathered,
            incrementBackward=False,
            includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
            priorityMatrix=priorityMatrix,
            cutoffTime=time.perf_counter() + maxTime,
            shouldLog=shouldLog,
            fastMode=fastMode)

        if maximizeArmyGatheredPerTurn:
            turns, value, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                gatherNodes,
                targetArmy,
                searchingPlayer=bot.general.player,
                teams=MapBase.get_teams_array(bot._map),
                additionalIncrement=additionalIncrement,
                preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                    minTurns=minTurnsForMaxArmyGatheredPerTurn,
                    viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

        totalValue = 0
        turns = 0
        for gather in gatherNodes:
            logbook.info(f"gatherNode {gather.tile.toString()} value {gather.value}")
            totalValue += gather.value
            turns += gather.gatherTurns

        logbook.info(
            f"gather_to_target_tiles totalValue was {totalValue}. Setting gatherNodes for visual debugging regardless of using them")
        if totalValue > targetArmy - gatherTurns // 2:
            move = BotGatherOps.get_tree_move_default(bot, gatherNodes, valueFunc=leafMoveSelectionValueFunc)
            if move is not None:
                bot.gatherNodes = gatherNodes
                return BotRepetition.move_half_on_repetition(bot, move, 4), totalValue, turns, gatherNodes
            else:
                logbook.info("Gather returned no moves :(")
        else:
            logbook.info(f"Value {totalValue} was too small to return... (needed {targetArmy}) :(")
        return None, -1, -1, None

    @staticmethod
    def get_important_gather_tile_army_size(bot: EklipZBot) -> float:
        """
        Army size at which a friendly noncity/nongeneral tile counts as an important
        consolidated stack for gather decisions: average of the team's largest 25 such
        tiles after skipping the top 3 outliers (which are usually actively marching
        armies, not idle consolidation). Tracked attacking armies are excluded entirely.
        Defaults to 3 (the economic gather breakpoint) on sparse boards.
        """
        armies: typing.List[int] = []
        for p in bot._map.get_teammates(bot._map.player_index):
            for tile in bot._map.players[p].tiles:
                if tile.isCity or tile.isGeneral or tile in bot.armyTracker.armies:
                    continue
                armies.append(tile.army)
        armies.sort(reverse=True)
        sample = armies[:25][3:]
        if not sample:
            return 3.0
        return sum(sample) / len(sample)

    @staticmethod
    def get_gather_tiebreak_matrix(bot: EklipZBot, includeExpansionPlan: bool = True) -> MapMatrixInterface[float]:
        """Return normal gather weights, optionally excluding speculative expansion bids."""
        matrix = MapMatrix(bot._map, 0.0)

        matRaw = matrix.raw
        desertPenalty = 0.25
        for tile in bot.board_analysis.backwards_tiles:
            if tile.army > 2:
                matRaw[tile.tile_index] += 0.45
            elif tile.army > 1:
                matRaw[tile.tile_index] += 0.25

        for tile in bot._map.swamps:
            matRaw[tile.tile_index] -= 2.0

        for tile in bot._map.deserts:
            matRaw[tile.tile_index] -= desertPenalty

        # Tests/test_Gather.py::GatherTests.test_should_not_late_gather_through_drained_1s:
        # disabling these penalties produced a byte-identical flip-flop failure - they churn
        # but are not causal for that repro, so they stay enabled.
        if includeExpansionPlan and bot.expansion_plan is not None:
            if bot.expansion_plan.selected_option is not None:
                for tile in bot.expansion_plan.selected_option.tileSet:
                    matRaw[tile.tile_index] -= 0.2
            for path in bot.expansion_plan.all_paths:
                for tile in path.tileSet:
                    matRaw[tile.tile_index] -= 0.05

        shortestPathSet = bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles
        targetPlayerTerrRaw = bot.territories.territoryDistances[bot.targetPlayer].raw
        extendedPlayMatRaw = bot.board_analysis.extended_play_area_matrix.raw
        shortestPathDistsRaw = bot.board_analysis.shortest_path_distances.raw
        topRightGridRaw = bot.viewInfo.topRightGridText.raw

        isNonDomFfa = BotStateQueries.is_still_ffa_and_non_dominant(bot)
        for p in bot._map.get_teammates(bot._map.player_index):
            for tile in bot._map.players[p].tiles:
                if not isNonDomFfa and bot._map.turn > 200:
                    if tile in shortestPathSet:
                        matRaw[tile.tile_index] -= 0.25

                    if tile.army <= 1:
                        matRaw[tile.tile_index] -= 0.5

                if tile.isDesert:
                    matRaw[tile.tile_index] += desertPenalty

                isAllFriendly = True
                for adj in tile.movable:
                    if not adj.isObstacle and not bot._map.is_tile_friendly(adj):
                        isAllFriendly = False
                        break

                # Tests/test_Gather.py::GatherTests.test_should_gather_15_0_instead_of_expandable_18_1:
                # the deep-territory gather preference must be a tiebreak hint, not half an army
                # of phantom value, and must never apply to tiles with army <= 1: those transport
                # zero army when traversed, so bonusing them makes paths through drained 1s
                # outscore paths through gatherable 2s.
                if isAllFriendly and tile.army > 1 and targetPlayerTerrRaw[tile.tile_index] > 3:
                    matRaw[tile.tile_index] += min(0.15, 0.01 * targetPlayerTerrRaw[tile.tile_index])

                if not isAllFriendly and not isNonDomFfa:
                    matRaw[tile.tile_index] -= 0.25

                if not extendedPlayMatRaw[tile.tile_index] and tile.army > 1:
                    distToShortest = shortestPathDistsRaw[tile.tile_index]
                    if distToShortest < 1000:
                        matRaw[tile.tile_index] += min(0.49, 0.03 * distToShortest)

                if bot.info_render_gather_matrix_values:
                    matrixVal = matRaw[tile.tile_index]
                    if matrixVal:
                        topRightGridRaw[tile.tile_index] = f'g{str(round(matrixVal, 3)).lstrip("0").replace("-0", "-")}'

        for city in bot.cities_gathered_this_cycle:
            matRaw[city.tile_index] = -1.0

        # Tests/test_Gather.py::GatherTests.test_should_not_late_gather_through_drained_1s:
        # penalize only the leaf moves frozen at round start, not the live re-ranked
        # list - the live list's ranking/cutoff noise flickered these penalties turn to
        # turn and re-priced gather items mid-execution.
        leafMovesForPenalty = bot.round_capture_leaf_moves if bot.round_capture_leaf_moves is not None else bot.captureLeafMoves
        importantGatherTileArmySize = BotGatherOps.get_important_gather_tile_army_size(bot)
        backwardsTiles = bot.board_analysis.backwards_tiles
        for leafMove in leafMovesForPenalty[0:20]:
            if leafMove.source.army <= 1:
                continue

            # Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
            # important backwards stacks and out-of-play 2s are gather fuel, not expansion
            # assets-in-waiting: penalizing them for also being capture leaves inverts the
            # gather-vs-expand priority the econ axioms require and makes gather forests
            # reach for forward attack-line tiles instead.
            if leafMove.source.army >= importantGatherTileArmySize and leafMove.source in backwardsTiles:
                continue
            if leafMove.source.army == 2 and not extendedPlayMatRaw[leafMove.source.tile_index]:
                continue

            # Tests/test_Gather.py::GatherTests.test_should_gather_15_0_instead_of_expandable_18_1:
            # the expansion-leaf gather penalty is a small hint per leaf edge, scaled by army so
            # big stacks (which should gather anyway per the econ axioms) barely notice it while
            # border 2s still feel it. Tiles with more capture edges get penalized per edge on
            # purpose: they keep expansion options open on future rounds even if one edge is
            # used, so they are more valuable to expand first.
            matRaw[leafMove.source.tile_index] -= 0.5 / leafMove.source.army

        return matrix

    @staticmethod
    def build_mst(bot: EklipZBot, startTiles, maxTime=0.1, maxDepth=150, negativeTiles: typing.Set[Tile] = None, avoidTiles=None, priorityFunc=None):
        LOG_TIME = False
        searchingPlayer = bot._map.player_index
        frontier = SearchUtils.HeapQueue()
        visitedBack = MapMatrix(bot._map)

        if isinstance(startTiles, dict):
            for tile in startTiles.keys():
                if isinstance(startTiles[tile], int):
                    distance = startTiles[tile]
                    frontier.put((distance, (0, 0, distance, tile.x, tile.y), tile, tile))
                else:
                    (startPriorityObject, distance) = startTiles[tile]
                    startVal = startPriorityObject
                    frontier.put((distance, startVal, tile, tile))
        else:
            startTiles = set(startTiles)
            if priorityFunc is not None:
                raise AssertionError("You MUST use a dict of startTiles if not using the emptyVal priorityFunc")
            for tile in startTiles:
                negEnemyCount = 0
                if tile.player == bot.targetPlayer:
                    negEnemyCount = -1
                frontier.put((0, (0, 0, 0, tile.x, tile.y), tile, tile))

        if not priorityFunc:
            def default_priority_func(nextTile, currentPriorityObject):
                (prio, negArmy, dist, xSum, ySum) = currentPriorityObject
                nextArmy = 0 - negArmy - 1
                if negativeTiles is None or nextTile not in negativeTiles:
                    if searchingPlayer == nextTile.player:
                        nextArmy += nextTile.army
                    else:
                        nextArmy -= nextTile.army
                dist += 1
                return 0 - nextArmy / dist, 0 - nextArmy, dist, xSum + nextTile.x, ySum + nextTile.y

            priorityFunc = default_priority_func

        start = time.perf_counter()
        while frontier.queue:
            (dist, curPriorityVal, current, cameFrom) = frontier.get()
            if visitedBack.raw[current.tile_index] is not None:
                continue
            if avoidTiles is not None and current in avoidTiles:
                continue
            if current.isMountain or (not current.discovered and current.isNotPathable):
                continue
            if current.isCity and current.player != searchingPlayer and current not in startTiles:
                dist += 7
            visitedBack.raw[current.tile_index] = cameFrom
            if dist <= maxDepth:
                dist += 1
                for next in current.movable:
                    nextPriorityVal = priorityFunc(next, curPriorityVal)
                    frontier.put((dist, nextPriorityVal, next, current))
        if LOG_TIME:
            logbook.info(f"BUILD-MST DURATION: {time.perf_counter() - start:.3f}")

        result = BotGatherOps.build_mst_rebuild(bot, startTiles, visitedBack, bot._map.player_index)

        return result

    @staticmethod
    def build_mst_rebuild(bot: EklipZBot, startTiles, fromMap, searchingPlayer):
        results = []
        for tile in startTiles:
            gather = BotGatherOps.get_gather_mst(bot, tile, None, fromMap, 0, searchingPlayer)
            if gather.tile.player == searchingPlayer:
                gather.value -= gather.tile.army
            else:
                gather.value += gather.tile.army

            results.append(gather)
        return results

    @staticmethod
    def get_gather_mst(bot: EklipZBot, tile, fromTile, fromMap, turn, searchingPlayer):
        gatherTotal = tile.army
        turnTotal = 1
        if tile.player != searchingPlayer:
            gatherTotal = 0 - tile.army
        gatherTotal -= 1
        thisNode = GatherTreeNode(tile, fromTile, turn)
        if tile.player == -1:
            thisNode.neutrals = 1
        for move in tile.movable:
            if move == fromTile:
                continue
            if fromMap.raw[move.tile_index] != tile:
                continue
            gather = BotGatherOps.get_gather_mst(bot, move, tile, fromMap, turn + 1, searchingPlayer)
            if gather.value > 0:
                gatherTotal += gather.value
                turnTotal += gather.gatherTurns
                thisNode.children.append(gather)

        thisNode.value = gatherTotal
        thisNode.gatherTurns = turnTotal
        return thisNode

    @staticmethod
    def get_tree_move_non_city_leaf_count(bot: EklipZBot, gathers):
        count = 0
        for gather in gathers:
            foundCity, countNonCityLeaves = BotGatherOps._get_tree_move_non_city_leaf_count_recurse(bot, gather)
            count += countNonCityLeaves
        return count

    @staticmethod
    def _get_tree_move_non_city_leaf_count_recurse(bot: EklipZBot, gather):
        count = 0
        thisNodeFoundCity = False
        for child in gather.children:
            foundCity, countNonCityLeaves = BotGatherOps._get_tree_move_non_city_leaf_count_recurse(bot, child)
            logbook.info(f"child {child.tile.toString()} foundCity {foundCity} countNonCityLeaves {countNonCityLeaves}")
            count += countNonCityLeaves
            if foundCity:
                thisNodeFoundCity = True
        if bot._map.is_tile_friendly(gather.tile) and (gather.tile.isCity or gather.tile.isGeneral):
            thisNodeFoundCity = True
        if not thisNodeFoundCity:
            count += 1
        return thisNodeFoundCity, count

    # NOTE on all the get_tree_move_* value funcs below: they are LEAF ORDERING
    # functions. They score which leaf of an already-built/pruned gather forest
    # should move next (see Gather.get_tree_moves). They do NOT decide gather-plan
    # membership: construction (build_mst / PCST / knapsack / max-set) and the
    # prune_mst_* passes fix which tiles are in the forest before these funcs run.
    # A low-priority leaf remains in that forest, so the ordering func cannot by
    # itself remove or protect it. It still chooses the move played this turn and
    # can therefore affect future board state/replanning indirectly.

    @staticmethod
    def get_tree_move_default_value_func(bot: EklipZBot) -> typing.Callable[[Tile, typing.Tuple], typing.Tuple | None]:
        frPlayers = bot._map.get_teammates(bot.player.index)
        def default_value_func(currentTile, currentPriorityObject):
            negCityCount = army = unfriendlyTileCount = 0
            isNotEnemyCity = True
            if currentPriorityObject is not None:
                (_, nextIsNotEnemyCity, negCityCount, unfriendlyTileCount, negDistFromPlayArea, army, isNotEnemyCity) = currentPriorityObject
                army -= 1
            elif currentTile.player in frPlayers:
                army -= currentTile.army  # don't count the root/destination tile's own army in the leaf-ordering score; the score tracks army moving through the branch, not army already at the destination.
            else:
                army += currentTile.army
            nextIsNotEnemyCity = isNotEnemyCity
            isNotEnemyCity = True
            if currentTile.player in frPlayers:
                if currentTile.isGeneral or currentTile.isCity:
                    negCityCount -= 1
            else:
                if currentTile.isGeneral or currentTile.isCity and army + 2 <= currentTile.army:
                    isNotEnemyCity = False
                unfriendlyTileCount += 1

            negDistFromPlayArea = 0 - bot.board_analysis.intergeneral_analysis.aMap.raw[currentTile.tile_index]

            if currentTile.player in frPlayers:
                army += currentTile.army
            else:
                army -= currentTile.army
            return currentTile.isSwamp, nextIsNotEnemyCity, negCityCount, unfriendlyTileCount, negDistFromPlayArea, army, isNotEnemyCity

        return default_value_func

    @staticmethod
    def get_tree_move_most_army_value_func(bot: EklipZBot) -> typing.Callable[[Tile, typing.Tuple], typing.Tuple | None]:
        frPlayers = bot._map.get_teammates(bot.player.index)
        def default_value_func(currentTile, currentPriorityObject):
            negCityCount = army = 0
            isNotEnemyCity = True
            if currentPriorityObject is not None:
                (army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity) = currentPriorityObject
                army -= 1
            elif currentTile.player in frPlayers:
                army -= currentTile.army  # don't count the root/destination tile's own army in the leaf-ordering score; the score tracks army moving through the branch, not army already at the destination.
            else:
                army += currentTile.army
            nextIsNotEnemyCity = isNotEnemyCity
            isNotEnemyCity = True
            if currentTile.player in frPlayers:
                if currentTile.isGeneral or currentTile.isCity:
                    negCityCount -= 1
            else:
                if currentTile.isGeneral or currentTile.isCity and army + 2 <= currentTile.army:
                    isNotEnemyCity = False

            negDistFromPlayArea = 0 - bot.board_analysis.intergeneral_analysis.aMap.raw[currentTile.tile_index]

            if currentTile.player in frPlayers:
                if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(f'army at {currentTile} = {army} (+ curTile = {army + currentTile.army}')
                army += currentTile.army
            else:
                army -= currentTile.army
            return army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity

        return default_value_func

    @staticmethod
    def _resolve_leaf_move_selection_value_func(
            gatherNodes: typing.List[GatherTreeNode] | None,
            leafMoveSelectionValueFunc: TreeMoveValueFunc | None,
            leafMoveSelectionValueFuncFactory: TreeMoveValueFuncFactory | None
    ) -> TreeMoveValueFunc | None:
        """Resolve a leaf ordering func after forest construction, preferring a forest-aware factory."""
        if leafMoveSelectionValueFuncFactory is not None:
            return leafMoveSelectionValueFuncFactory(gatherNodes)
        return leafMoveSelectionValueFunc

    @staticmethod
    def _get_last_leaf_continuation_tile_indices(bot: EklipZBot, gatherNodes: typing.List[GatherTreeNode] | None) -> typing.Set[int]:
        """Find initial leaf sources in the subtree continuing from last_leaf_gather_move.dest.

        Tests/test_Gather.py::test_should_continue_gather_branch_after_initial_leaf_move_4_turns:
        once a gather leaf move has played, the next leaf ordering must stay on that branch instead
        of jumping to an unrelated far leaf. This is a read-only forest walk; ordering still cannot
        change gather membership.
        """
        if bot.last_leaf_gather_move is None or gatherNodes is None or len(gatherNodes) == 0:
            return set()

        continuationTileIndex = bot.last_leaf_gather_move.dest.tile_index
        for rootNode in gatherNodes:
            if rootNode.tile.tile_index == continuationTileIndex:
                # Tests/test_GatherLeafMoveTracking.py::test_continuation_leaf_set_empty_when_last_leaf_dest_is_root:
                # reaching a root completes the continuation branch. Prioritizing the root's other
                # descendant branches would keep hijacking unrelated leaf ordering after the branch is done.
                return set()

        nodeQueue = deque((False, gatherNode) for gatherNode in gatherNodes)
        foundContinuationTile = False
        continuationLeafTileIndices: typing.Set[int] = set()

        while nodeQueue:
            encounteredContinuation, curGatherNode = nodeQueue.popleft()
            encounteredContinuation = encounteredContinuation or curGatherNode.tile.tile_index == continuationTileIndex
            if encounteredContinuation:
                foundContinuationTile = True
                if not curGatherNode.children:
                    continuationLeafTileIndices.add(curGatherNode.tile.tile_index)

            for child in curGatherNode.children:
                nodeQueue.append((encounteredContinuation, child))

        if not foundContinuationTile:
            return set()
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # re-emptying the tile just moved last turn (eg a city that regenerated to 2 army) is not
        # continuing the branch; the continuation is the downstream leaves beyond it.
        continuationLeafTileIndices.discard(bot.last_leaf_gather_move.source.tile_index)
        return continuationLeafTileIndices

    @staticmethod
    def get_tree_move_most_army_value_distance_factored_func(
            bot: EklipZBot,
            delayCities: bool = False,
            gatherNodes: typing.List[GatherTreeNode] | None = None
    ) -> typing.Callable[[Tile, typing.Tuple], typing.Tuple | None]:
        """Build the army/distance leaf-ordering func for an already-built gather forest.

        gatherNodes is required whenever the caller already has the final forest; it lets the
        leading continuation-branch tiebreak use the same tree membership that is about to be
        ordered. Passing None preserves the original far-leaf behavior.
        """
        frPlayers = bot._map.get_teammates(bot.player.index)
        continuationLeafTileIndices = BotGatherOps._get_last_leaf_continuation_tile_indices(bot, gatherNodes)

        def default_value_func(currentTile, currentPriorityObject):
            negCityCount = army = 0
            isNotEnemyCity = True
            if currentPriorityObject is not None:
                if delayCities:
                    (_, lastIsntDelayableCity, prioVal, army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity) = currentPriorityObject
                else:
                    (_, prioVal, army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity) = currentPriorityObject
                army -= 1
            elif currentTile.player in frPlayers:
                army -= currentTile.army  # don't count the root/destination tile's own army in the leaf-ordering score; the score tracks army moving through the branch, not army already at the destination.
            else:
                army += currentTile.army
            nextIsNotEnemyCity = isNotEnemyCity
            isNotEnemyCity = True
            if currentTile.player in frPlayers:
                if currentTile.isGeneral or currentTile.isCity:
                    negCityCount -= 1
            else:
                if currentTile.isGeneral or currentTile.isCity and army + 2 <= currentTile.army:
                    isNotEnemyCity = False

            negDistFromPlayArea = 0 - bot.board_analysis.shortest_path_distances.raw[currentTile.tile_index]

            prioVal = 0
            if currentTile.player in frPlayers:
                army += currentTile.army
            else:
                army -= currentTile.army
            # Ordering only (see note above): prioVal decides which leaf moves next
            # within the current forest. It cannot remove a tile from forest membership;
            # any later-gather effect is indirect through which move is played now.
            prioVal = army - 5 * negDistFromPlayArea
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE and currentTile.coords in [(9,12), (2,15), (2, 14), (9,11), (2,8)]:
                logbook.info(f'prio at {currentTile} = {prioVal} (dist={-negDistFromPlayArea}, army={army}), {currentPriorityObject}')

            # Tests/test_Gather.py::test_should_continue_gather_branch_after_initial_leaf_move_4_turns:
            # this leading tuple element only reorders leaves inside the already-built forest. When
            # there is no continuation leaf set it is uniformly False and the original ordering is unchanged.
            isContinuationLeaf = currentTile.tile_index in continuationLeafTileIndices
            if delayCities:
                # When delayCities is True, set isntDelayableCity to False for cities/generals (making them lower priority)
                # in leaf execution order only. They remain in the gather forest; this neither prunes them nor changes plan membership.
                isntDelayableCity = not (currentTile.isGeneral or currentTile.isCity)
                return isContinuationLeaf, isntDelayableCity, prioVal, army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity
            else:
                return isContinuationLeaf, prioVal, army, nextIsNotEnemyCity, negDistFromPlayArea, isNotEnemyCity

        return default_value_func

    @staticmethod
    def get_tree_move_biggest_tile_value_func(bot: EklipZBot) -> typing.Callable[[Tile, typing.Tuple], typing.Tuple | None]:
        def default_value_func(currentTile, currentPriorityObject):
            if currentPriorityObject is not None:
                (army, negDistFromPlayArea) = currentPriorityObject

            negDistFromPlayArea = 0 - bot.board_analysis.intergeneral_analysis.aMap.raw[currentTile.tile_index]
            army = currentTile.army
            return army, negDistFromPlayArea

        return default_value_func

    @staticmethod
    def _is_same_move_ignore_half(first: Move, second: Move) -> bool:
        return (first.source.x == second.source.x
                and first.source.y == second.source.y
                and first.dest.x == second.dest.x
                and first.dest.y == second.dest.y)

    @staticmethod
    def update_last_leaf_gather_move(bot: EklipZBot) -> None:
        """Update the cross-turn gather-branch continuation move from the last actually submitted move.

        UnitTests/test_GatherLeafMoveTracking.py: this deliberately reads history.move_history,
        not bot.last_move. History is overwritten by explicit sim move queueing and is absent on
        dropped/no-move turns, while bot.last_move can be a stale selected-but-not-submitted move.
        """
        if bot.is_pre_resume_init_turn:
            return

        if bot.skip_leaf_gather_move_update_for_resume:
            # UnitTests/test_GatherLeafMoveTracking.py::test_last_leaf_gather_move_survives_txtmap_round_trip:
            # the transient candidate list cannot round-trip through the txtmap, so the first
            # post-resume init must not reinterpret that missing list as proof that a non-gather
            # move displaced the serialized continuation.
            bot.skip_leaf_gather_move_update_for_resume = False
            bot.last_leaf_moves.clear()
            return

        lastMove: Move | None = None
        if bot._map.turn - 1 in bot.history.move_history:
            lastMove = bot.history.move_history[bot._map.turn - 1][0]

        if bot._map.cycleTurn == 0:
            # UnitTests/test_GatherLeafMoveTracking.py::test_new_round_resets_last_leaf_gather_move:
            # a new round starts a fresh gather plan; never carry last round's branch continuation forward.
            bot.last_leaf_gather_move = None
            bot.last_leaf_moves.clear()
            return

        foundLeafMove = False
        if lastMove is not None:
            for possibleGatherMove in bot.last_leaf_moves:
                if BotGatherOps._is_same_move_ignore_half(possibleGatherMove, lastMove):
                    bot.viewInfo.add_info_line(f'Latest last_leaf_gather_move now {possibleGatherMove} (was {bot.last_leaf_gather_move})')
                    bot.last_leaf_gather_move = possibleGatherMove
                    foundLeafMove = True
                    break

        if (not foundLeafMove
                and bot.last_leaf_gather_move is not None
                and lastMove is not None
                and lastMove.source.x == bot.last_leaf_gather_move.dest.x
                and lastMove.source.y == bot.last_leaf_gather_move.dest.y):
            bot.viewInfo.add_info_line(f'Dropping last_leaf_gather_move {bot.last_leaf_gather_move} because it got moved somewhere by a non-gather.')
            bot.last_leaf_gather_move = None

        bot.last_leaf_moves.clear()

    @staticmethod
    def get_tree_move_default(
            bot: EklipZBot,
            gathers: typing.List[GatherTreeNode],
            valueFunc: typing.Callable[[Tile, typing.Tuple], typing.Tuple | None] | None = None,
            pop: bool = False
    ) -> Move | None:
        # valueFunc is a leaf ORDERING function only (see Gather.get_tree_moves
        # docstring): it selects which leaf of the already-built/pruned forest moves
        # this turn. It does not change gather-plan membership - tree membership
        # was decided by construction and the prune_mst_* passes before this call.
        if valueFunc is None:
            valueFunc = BotGatherOps.get_tree_move_default_value_func(bot)

        move = Gather.get_tree_move(gathers, valueFunc, pop=pop)
        if move is not None and move.source.player != bot.general.player:
            logbook.error(f'returned a move {move} that wasnt from our tile. Replacing with another move further in the list...')
            bot.viewInfo.add_info_line(f'returned a move {move} that wasnt from our tile. Replacing with another move further in the list...')
            moves = Gather.get_tree_moves(gathers, valueFunc, pop=False)
            newMove = None
            for newMove in moves:
                if newMove.source.player == bot.general.player and newMove.source.army > 1:
                    break
            if newMove is not None and newMove.source.player == bot.general.player:
                bot.viewInfo.add_info_line(f'GTMD RET BAD {move} - Replacing with {newMove}')
                move = newMove
            else:
                bot.viewInfo.add_info_line(f'GTMD RET BAD {move} NO GOOD MOVE FOUND')
                move = None

        # UnitTests/test_GatherLeafMoveTracking.py: speculative pop=True materialization walks are
        # not current-turn leaf selections. Every non-pop candidate is tracked even if the plan that
        # produced it loses the knapsack; the next init reconciles this list against the actual move.
        if move is not None and not pop:
            bot.last_leaf_moves.append(move)
        return move

    @staticmethod
    def get_gather_to_target_tiles(
            bot: EklipZBot,
            targets,
            maxTime,
            gatherTurns,
            negativeSet=None,
            targetArmy=-1,
            useTrueValueGathered=False,
            leafMoveSelectionValueFunc=None,
            includeGatherTreeNodesThatGatherNegative=False,
            maximizeArmyGatheredPerTurn: bool = False,
            additionalIncrement: int = 0,
            distPriorityMap: MapMatrixInterface[int] | None = None,
            priorityMatrix: MapMatrixInterface[float] | None = None,
            skipTiles: TileSet | None = None,
            shouldLog: bool = False,
            fastMode: bool = False,
            minTurnsForMaxArmyGatheredPerTurn: int = 0,
            leafMoveSelectionValueFuncFactory: TreeMoveValueFuncFactory | None = None,
            planOnly: bool = False
    ) -> typing.Tuple[Move | None, int, int, typing.Union[None, typing.List[GatherTreeNode]]]:
        """
        Build/prune the gather forest and choose its first leaf move.
        leafMoveSelectionValueFunc and leafMoveSelectionValueFuncFactory are used only in
        that final leaf-ordering step, after forest construction/pruning; they do not affect
        forest membership. The factory form receives the final forest before building the func.
        With planOnly, return the built forest without selecting or recording a leaf move.
        """
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # A speculative round bid must not prune its own supply to favor the last solve.
        preferPrune = (bot.expansion_plan.preferred_tiles
                       if not planOnly and bot.expansion_plan is not None else None)
        if useTrueValueGathered and targetArmy > -1:
            targetArmy += 1

        if bot.gather_use_pcst and gatherTurns > 0 and targetArmy < 0 and not isinstance(targets, dict):
            convertedTargets: typing.List[Tile] = targets

            gathCapPlan = Gather.gather_approximate_turns_to_tiles(
                bot._map,
                rootTiles=convertedTargets,
                approximateTargetTurns=gatherTurns,
                asPlayer=bot.general.player,
                gatherMatrix=priorityMatrix,
                captureMatrix=priorityMatrix,
                negativeTiles=negativeSet,
                skipTiles=skipTiles,
                prioritizeCaptureHighArmyTiles=False,
                useTrueValueGathered=useTrueValueGathered,
                includeGatherPriorityAsEconValues=True,
                includeCapturePriorityAsEconValues=True,
                logDebug=shouldLog,
                viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

            if gathCapPlan is not None:

                gatherNodes = gathCapPlan.root_nodes

                if maximizeArmyGatheredPerTurn:
                    bot.info(
                        f"pcst gath (pre-prune) achieved {gathCapPlan.gathered_army} turns {gathCapPlan.gather_turns} (target turns {gatherTurns})")
                    turns, value, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                        gatherNodes,
                        targetArmy,
                        searchingPlayer=bot.general.player,
                        teams=MapBase.get_teams_array(bot._map),
                        additionalIncrement=additionalIncrement,
                        preferPrune=preferPrune,
                        minTurns=minTurnsForMaxArmyGatheredPerTurn,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

                totalValue = 0
                turns = 0
                for gather in gatherNodes:
                    logbook.info(f"gatherNode {gather.tile.toString()} value {gather.value}")
                    totalValue += gather.value
                    turns += gather.gatherTurns
                bot.info(
                    f"pcst gath achieved {totalValue} turns {gathCapPlan.gather_turns} (target turns {gatherTurns})")
                if totalValue > targetArmy - gatherTurns // 2:
                    # Tests/test_Expansion.py::ExpansionTests.test_should_expand_left_twos_before_launch:
                    # fog launch evaluation needs the ordinary forest without consuming leaf selection.
                    if planOnly:
                        return ((None, totalValue, turns, gatherNodes) if turns > 0
                                else (None, -1, -1, None))
                    move = BotGatherOps.get_tree_move_default(
                        bot,
                        gatherNodes,
                        valueFunc=BotGatherOps._resolve_leaf_move_selection_value_func(
                            gatherNodes,
                            leafMoveSelectionValueFunc,
                            leafMoveSelectionValueFuncFactory))
                    if move is not None:
                        bot.gatherNodes = gatherNodes
                        return BotRepetition.move_half_on_repetition(bot, move, 4), totalValue, turns, gatherNodes
                    else:
                        logbook.info("Gather returned no moves :(")
                else:
                    logbook.info(f"Value {totalValue} was too small to return... (needed {targetArmy}) :(")
        elif gatherTurns > GATHER_SWITCH_POINT:
            logbook.info(f"    gather_to_target_tiles  USING OLD GATHER DUE TO gatherTurns {gatherTurns}")
            gatherNodes = BotGatherOps.build_mst(bot, targets, maxTime, gatherTurns - 1, negativeSet)
            gatherNodes = Gather.prune_mst_to_turns(
                gatherNodes,
                gatherTurns - 1,
                bot.general.player,
                viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
                preferPrune=preferPrune)

            if maximizeArmyGatheredPerTurn:
                turns, value, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                    gatherNodes,
                    targetArmy,
                    searchingPlayer=bot.general.player,
                    teams=MapBase.get_teams_array(bot._map),
                    additionalIncrement=additionalIncrement,
                    preferPrune=preferPrune,
                    minTurns=minTurnsForMaxArmyGatheredPerTurn,
                    viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

            value = 0
            turns = 0
            for node in gatherNodes:
                value += node.value
                turns += node.gatherTurns
            if planOnly:
                return ((None, value, turns, gatherNodes) if turns > 0
                        else (None, -1, -1, None))
            gatherMove = BotGatherOps.get_tree_move_default(
                bot,
                gatherNodes,
                valueFunc=BotGatherOps._resolve_leaf_move_selection_value_func(
                    gatherNodes,
                    leafMoveSelectionValueFunc,
                    leafMoveSelectionValueFuncFactory))
            if gatherMove is not None:
                bot.info(
                    f"gather_to_target_tiles OLD GATHER {gatherMove.source.toString()} -> {gatherMove.dest.toString()}  gatherTurns: {gatherTurns}")
                bot.gatherNodes = gatherNodes
                return BotRepetition.move_half_on_repetition(bot, gatherMove, 6), value, turns, gatherNodes
        else:
            if additionalIncrement != 0 and targetArmy > 0:
                targetArmy = targetArmy + additionalIncrement * gatherTurns // 2
            if bot.gather_use_max_set and not isinstance(targets, dict):
                with bot.perf_timer.begin_move_event(f'gath_max_set {gatherTurns}t'):
                    # Tests/test_CityGather.py::CityGatherTests.test_should_take_neutral_city_immediately_when_behind_on_cities:
                    # max-set gather must honor the same caller-supplied priority matrix as the older gather
                    # paths; neutral-city capture uses it to deprioritize forward attack/expansion tiles.
                    gatherMatrix = (BotGatherOps.get_gather_tiebreak_matrix(bot, includeExpansionPlan=not planOnly) if priorityMatrix is None else priorityMatrix)
                    captureMatrix = BM.BotExpansionOps.BotExpansionOps.get_expansion_weight_matrix(bot)
                    valueMatrix = Gather.build_gather_capture_pure_value_matrix(
                        bot._map,
                        bot.general.player,
                        negativeTiles=negativeSet,
                        gatherMatrix=gatherMatrix,
                        captureMatrix=captureMatrix,
                        useTrueValueGathered=useTrueValueGathered,
                        prioritizeCaptureHighArmyTiles=False)
                    # UnitTests/test_GatherArmyAccounting.py::GatherArmyAccountingTests.test_weighted_gather_scores_rank_but_do_not_supply_army:
                    # Use strategic weights to rank gathers, never to satisfy an army requirement.
                    armyCostMatrix = Gather.build_gather_capture_pure_value_matrix(
                        bot._map,
                        bot.general.player,
                        negativeTiles=negativeSet,
                        useTrueValueGathered=True)
                    if bot.info_render_gather_values:
                        for t in bot._map.reachable_tiles:
                            val = valueMatrix.raw[t.tile_index]
                            if val:
                                bot.viewInfo.midRightGridText.raw[t.tile_index] = f'v{str(round(val, 3)).lstrip("0").replace("-0", "-")}'
                            val = armyCostMatrix.raw[t.tile_index]
                            if val:
                                bot.viewInfo.bottomMidRightGridText.raw[t.tile_index] = f'a{str(round(val, 3)).lstrip("0").replace("-0", "-")}'
                    plan = Gather.gather_max_set_iterative_plan(
                        bot._map,
                        targets,
                        gatherTurns,
                        valueMatrix,
                        armyCostMatrix,
                        renderLive=False,
                        viewInfo=None,
                        searchingPlayer=bot.general.player,
                        fastMode=True,
                        maximizeValuePerTurn=maximizeArmyGatheredPerTurn,
                        useTrueValueGathered=useTrueValueGathered,
                        cutoffTime=time.perf_counter() + maxTime,
                        skipTiles=skipTiles,
                    )
                    gatherNodes = []
                    if plan and plan.root_nodes:
                        gatherNodes = plan.root_nodes
            else:
                with bot.perf_timer.begin_move_event(f'knapsack_max_gather {gatherTurns}t, {targetArmy}a'):
                    gatherNodes = Gather.knapsack_max_gather(
                        bot._map,
                        targets,
                        gatherTurns,
                        targetArmy,
                        distPriorityMap=distPriorityMap,
                        negativeTiles=negativeSet,
                        searchingPlayer=bot.general.player,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None,
                        useTrueValueGathered=useTrueValueGathered,
                        incrementBackward=False,
                        includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
                        priorityMatrix=priorityMatrix,
                        cutoffTime=time.perf_counter() + maxTime,
                        shouldLog=shouldLog,
                        fastMode=fastMode,
                        skipTiles=skipTiles)

            if maximizeArmyGatheredPerTurn:
                turns, value, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                    gatherNodes,
                    targetArmy,
                    searchingPlayer=bot.general.player,
                    teams=MapBase.get_teams_array(bot._map),
                    additionalIncrement=additionalIncrement,
                    preferPrune=preferPrune,
                    minTurns=minTurnsForMaxArmyGatheredPerTurn,
                    viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

            totalValue = 0
            turns = 0
            for gather in gatherNodes:
                logbook.info(f"gatherNode {gather.tile.toString()} value {gather.value}")
                totalValue += gather.value
                turns += gather.gatherTurns

            logbook.info(
                f"gather_to_target_tiles totalValue was {totalValue}. Setting gatherNodes for visual debugging regardless of using them")
            if totalValue > targetArmy - gatherTurns // 2:
                if planOnly:
                    return ((None, totalValue, turns, gatherNodes) if turns > 0
                            else (None, -1, -1, None))
                move = BotGatherOps.get_tree_move_default(
                    bot,
                    gatherNodes,
                    valueFunc=BotGatherOps._resolve_leaf_move_selection_value_func(
                        gatherNodes,
                        leafMoveSelectionValueFunc,
                        leafMoveSelectionValueFuncFactory))
                if move is not None:
                    bot.gatherNodes = gatherNodes
                    return BotRepetition.move_half_on_repetition(bot, move, 4), totalValue, turns, gatherNodes
                else:
                    logbook.info("Gather returned no moves :(")
            else:
                logbook.info(f"Value {totalValue} was too small to return... (needed {targetArmy}) :(")
        return None, -1, -1, None

    @staticmethod
    def get_gather_to_target_tiles_greedy(
            bot: EklipZBot,
            targets,
            maxTime,
            gatherTurns,
            negativeSet=None,
            targetArmy=-1,
            useTrueValueGathered=False,
            priorityFunc=None,
            valueFunc=None,
            includeGatherTreeNodesThatGatherNegative=False,
            maximizeArmyGatheredPerTurn: bool = False,
            shouldLog: bool = False
    ) -> typing.Tuple[Move | None, int, int, typing.Union[None, typing.List[GatherTreeNode]]]:
        """
        Build a greedy gather forest and choose its first leaf move. In this
        wrapper valueFunc is only the post-construction leaf-ordering func passed
        to get_tree_move_default; it is not forwarded into greedy_backpack_gather
        and therefore cannot affect forest membership. priorityFunc is currently
        unused by this wrapper.
        """
        gatherNodes = Gather.greedy_backpack_gather(
            bot._map,
            targets,
            gatherTurns,
            targetArmy,
            negativeTiles=negativeSet,
            searchingPlayer=bot.general.player,
            viewInfo=bot.viewInfo,
            useTrueValueGathered=useTrueValueGathered,
            includeGatherTreeNodesThatGatherNegative=includeGatherTreeNodesThatGatherNegative,
            shouldLog=shouldLog)

        if maximizeArmyGatheredPerTurn:
            turns, value, gatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                gatherNodes,
                targetArmy,
                searchingPlayer=bot.general.player,
                teams=MapBase.get_teams_array(bot._map),
                preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                viewInfo=bot.viewInfo)

        totalValue = 0
        turns = 0
        for gather in gatherNodes:
            logbook.info(f"gatherNode {gather.tile.toString()} value {gather.value}")
            totalValue += gather.value
            turns += gather.gatherTurns

        logbook.info(
            f"gather_to_target_tiles totalValue was {totalValue}. Setting gatherNodes for visual debugging regardless of using them")
        if totalValue > targetArmy:
            move = BotGatherOps.get_tree_move_default(bot, gatherNodes, valueFunc=valueFunc)
            if move is not None:
                bot.gatherNodes = gatherNodes
                return BotRepetition.move_half_on_repetition(bot, move, 4), totalValue, turns, gatherNodes
            else:
                logbook.info("Gather returned no moves :(")
        else:
            logbook.info(f"Value {totalValue} was too small to return... (needed {targetArmy}) :(")
        return None, -1, -1, None

    @staticmethod
    def get_timing_gather_negatives_unioned(
            bot: EklipZBot,
            gatherNegatives: typing.Set[Tile],
            additional_offset: int = 0,
            forceAllowCities: bool = False,
            is_need_to_kill_gather: bool = False,
    ) -> typing.Set[Tile]:
        if not forceAllowCities:
            gatherNegatives = gatherNegatives.union(bot.cities_gathered_this_cycle)

        if BotStateQueries.is_all_in(bot):
            return gatherNegatives

        if BM.BotTargeting.BotTargeting.is_ffa_situation(bot) and bot.player.tileCount < 65:
            return gatherNegatives

        gatherNegatives.update(bot.win_condition_analyzer.defend_cities)

        if bot.currently_forcing_out_of_play_gathers or bot.defend_economy:
            return gatherNegatives

        if bot.gather_include_shortest_pathway_as_negatives:
            gatherNegatives = gatherNegatives.union(bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles)

        armyCutoff = int(bot._map.players[bot.general.player].standingArmy ** 0.5)

        def foreach_func(tile: Tile):
            if tile in bot.tiles_gathered_to_this_cycle:
                return

            if not bot._map.is_tile_friendly(tile):
                return

            if tile.army > armyCutoff:
                return

            gatherNegatives.add(tile)

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_waffle_about_need_to_kill_tiles:
        # enemy-proximity negatives are an economy-gather heuristic that keeps small frontier
        # tiles from being dragged backward. An attack gather is specifically trying to consolidate
        # that frontier army toward enemy targets, so zeroing those tiles removes the exact supply
        # the gather is supposed to use (11,12 -> 11,11 -> 11,10 in the regression).
        if not is_need_to_kill_gather and bot.gather_include_distance_from_enemy_general_as_negatives > 0:
            ratio = bot.gather_include_distance_from_enemy_general_large_map_as_negatives
            if bot.targetPlayerObj.tileCount < 150:
                ratio = bot.gather_include_distance_from_enemy_general_as_negatives
            excludeDist = int(bot.shortest_path_to_target_player.length * ratio)

            excludeDist += additional_offset

            SearchUtils.breadth_first_foreach(
                bot._map,
                [bot.targetPlayerExpectedGeneralLocation],
                maxDepth=excludeDist,
                foreachFunc=foreach_func,
            )

        if not is_need_to_kill_gather and bot.gather_include_distance_from_enemy_TERRITORY_as_negatives > 0 and bot.targetPlayer != -1:
            excludeDist = bot.gather_include_distance_from_enemy_TERRITORY_as_negatives + additional_offset

            startTiles = [t for t in bot._map.get_all_tiles() if bot.territories.territoryMap[t] == bot.targetPlayer]

            SearchUtils.breadth_first_foreach(
                bot._map,
                startTiles,
                maxDepth=excludeDist,
                foreachFunc=foreach_func,
            )

        if not is_need_to_kill_gather and bot.gather_include_distance_from_enemy_TILES_as_negatives > 0 and bot.targetPlayer != -1:
            excludeDist = bot.gather_include_distance_from_enemy_TILES_as_negatives

            startTiles = [t for t in bot._map.get_all_tiles() if t.player == bot.targetPlayer and not bot._map.is_player_on_team_with(bot.territories.territoryMap[t], bot.general.player)]

            if len(startTiles) > 0:
                SearchUtils.breadth_first_foreach(
                    bot._map,
                    startTiles,
                    maxDepth=excludeDist,
                    foreachFunc=foreach_func,
                )

        return gatherNegatives
