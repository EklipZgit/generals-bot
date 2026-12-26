from __future__ import annotations

import time
import typing

import BotModules as BM
import logbook
from Behavior.OffenseAnalyzer import OffensiveThreatOptionInfo

import Gather
import SearchUtils
from Algorithms import MapSpanningUtils
from BotModules.BotCityCaptureControl import BotCityCaptureControl
from BotModules.BotCentralDefense import BotCentralDefense
from BotModules.BotCombatQueries import BotCombatQueries
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotComms import BotComms
from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRepetition import BotRepetition
from BotModules.BotTimings import BotTimings
from ArmyAnalyzer import ArmyAnalyzer
from Behavior.ArmyInterceptor import InterceptionOptionInfo
from Behavior.ArmyInterceptionModels import MIN_BLOCK_RESERVE_ARMY
from DangerAnalyzer import ThreatType, is_stale_fog_threat_source
from Gather import GatherTreeNode
from DangerAnalyzer import ThreatObj
from Interfaces import TilePlanInterface, MapMatrixInterface
from MapMatrix import MapMatrix, MapMatrixSet, TileSet
from Behavior.ArmyInterceptor import ThreatBlockInfo
from BotModules.BotTargeting import BotTargeting
import DebugHelper
from Path import Path
from base import Colors
from ViewInfo import TargetStyle, PathColorer
from Models.Move import Move
from base.client.map import Tile, MapBase

if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot


class BotDefense:
    @staticmethod
    def _get_required_time_critical_defense_leaves(
            bot: EklipZBot,
            threat: ThreatObj,
            gatherNodes: typing.List[GatherTreeNode],
            prunedGatherNodes: typing.List[GatherTreeNode],
            survivalThreshold: int,
            sumPruned: float) -> typing.List[GatherTreeNode]:
        """Returns the deadline-critical leaves that are actually required for this defense.

        Tests/test_AllIn.py::AllInTests.test_should_not_reverse_committed_stealth_route_for_city_gather_defense:
        the raw leafDist check was circular: the prune reduced the gather to one huge, exactly-on-time
        leaf because that leaf was the most efficient gather, and then leafDist treated that leaf as
        irreplaceable because the pruned remainder no longer met the threat. In the live repro a
        committed 55-army attack stack was reversed for city defense even though the nearby 29-army
        blocking stack was already sufficient with slack. Before forcing immediate movement, re-prune
        the ORIGINAL unpruned gather with the deadline-critical leaves forbidden. If that alternative
        still meets the threat inside the deadline, the original leaves are redundant efficiency
        choices, not required defense, and must not force a move now.
        """
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
        # use the same cumulative per-root deadline as the wait conflict instead of the aMap proxy:
        # intermediate roots can collide on their arrival turn (14,7 at arrival 2 has slack when
        # one move is needed), tail/general roots still enforce threat.turns, and upstream roots
        # consume shared cumulative moves.
        arrivalByTile = {tile: idx for idx, tile in enumerate(threat.path.tileList)}

        def _collect_time_critical_leaves(
                nodes: typing.List[GatherTreeNode]) -> typing.Tuple[typing.List[GatherTreeNode], bool]:
            """Collect the deadline-critical leaves of nodes, plus whether every collected leaf
            came from a forward intermediate root on the threat path (arrival < threat.turns).
            Leaves from the tail/general root (arrival >= threat.turns) or the non-path aMap
            fallback mark the result as not-all-forward."""
            rootsByTarget = {root.tile: root for root in nodes if root.gatherTurns > 0}
            cumMoves = 0
            leaves: typing.List[GatherTreeNode] = []
            seenTiles: typing.Set[Tile] = set()
            allForward = True
            for arrival, tile in enumerate(threat.path.tileList):
                root = rootsByTarget.get(tile)
                if root is None:
                    continue
                cumMoves += root.gatherTurns
                deadline = min(threat.turns, arrival)
                if cumMoves >= deadline:
                    for leaf in GatherTreeNode.get_tree_leaves([root]):
                        if leaf.tile not in seenTiles:
                            seenTiles.add(leaf.tile)
                            leaves.append(leaf)
                            if arrival >= threat.turns:
                                allForward = False
            for root in nodes:
                if root.gatherTurns > 0 and root.tile not in arrivalByTile:
                    for leaf in GatherTreeNode.get_tree_leaves_further_than_distance(
                        [root],
                        threat.armyAnalysis.aMap,
                        threat.turns,
                        survivalThreshold,
                        sumPruned):
                        if leaf.tile not in seenTiles:
                            seenTiles.add(leaf.tile)
                            leaves.append(leaf)
                            allForward = False
            return leaves, allForward

        def _strip_forbidden_subtrees(
                nodes: typing.List[GatherTreeNode],
                forbidden: typing.Set[Tile]) -> None:
            """Detach every child subtree rooted at a forbidden tile. prune_mst_to_army_with_values
            only applies invalidMoveFunc to leaves, so a forbidden tile with children would still
            have its subtree army counted toward minArmy until it became the last leaf."""
            for node in nodes:
                node.children = [c for c in node.children if c.tile not in forbidden]
                _strip_forbidden_subtrees(node.children, forbidden)

        criticalLeaves, allForward = _collect_time_critical_leaves(prunedGatherNodes)

        # Tests/test_CityGather.py::CityGatherTests.test_should_capture_nearby_neutral_city_instead_of_oscillating_on_distant_threat:
        # lethal general defense must keep any critical leaf rooted at/past the threat deadline
        # or off the threat path, but when EVERY time-critical leaf sits on a forward intermediate
        # root (arrival < threat.turns) the tail may still have slack: iteratively forbid those
        # leaf tiles and re-prune the original gather. A backup gather that meets the threshold
        # with >= 2 turns of slack and zero time-critical leaves means no leaf is actually
        # required, so defense does not have to move this turn.
        if threat.path.tail.tile.isGeneral:
            if len(criticalLeaves) == 0 or not allForward:
                return criticalLeaves

            forbiddenTiles: typing.Set[Tile] = {leaf.tile for leaf in criticalLeaves}

            def invalidForbiddenMoveFunc(node: GatherTreeNode) -> bool:
                if node.tile in forbiddenTiles:
                    return True
                if node.tile.army <= 1:
                    return True
                if node.tile.player != bot.general.player:
                    return True
                return False

            for _ in range(4):
                alternativeNodes = GatherTreeNode.clone_nodes(gatherNodes)
                _strip_forbidden_subtrees(alternativeNodes, forbiddenTiles)
                teams = MapBase.get_teams_array(bot._map)
                _, strippedValue = Gather.recalculate_tree_values([], alternativeNodes, None, bot.general.player, teams)
                if strippedValue < survivalThreshold:
                    break
                alternativeTurns, alternativeValue, alternativePruned = Gather.prune_mst_to_army_with_values(
                    alternativeNodes,
                    survivalThreshold + 1,
                    bot.general.player,
                    teams,
                    bot._map.turn,
                    invalidMoveFunc=invalidForbiddenMoveFunc,
                    preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                    noLog=True)

                alternativeStillUsesForbidden = SearchUtils.any_where(
                    GatherTreeNode.iterate_tree_nodes(alternativePruned),
                    lambda node: node.tile in forbiddenTiles)
                if (alternativeStillUsesForbidden
                        or alternativeValue < survivalThreshold
                        or alternativeTurns > threat.turns - 2):
                    break

                altCriticalLeaves, altAllForward = _collect_time_critical_leaves(alternativePruned)
                if len(altCriticalLeaves) == 0:
                    return []
                if not altAllForward:
                    break
                forbiddenTiles.update(leaf.tile for leaf in altCriticalLeaves)

            return criticalLeaves

        # Tests/test_Defense.py::DefenseTests.test_finds_perfect_gather_defense_in_previously_failed_scenario:
        # lethal general defense has no economic substitute: delaying or weakening its forward
        # intercept positions can be immediately fatal even when a nominally sufficient backup
        # gather exists. The redundancy re-prune is strictly for non-lethal city/econ threats,
        # where the delayed-defense ownership verdict is the behavior being fixed.
        if len(criticalLeaves) == 0:
            return criticalLeaves

        criticalTiles = {leaf.tile for leaf in criticalLeaves}

        def invalidCriticalMoveFunc(node: GatherTreeNode) -> bool:
            if node.tile in criticalTiles:
                return True
            if node.tile.army <= 1:
                return True
            if node.tile.player != bot.general.player:
                return True
            return False

        alternativeNodes = GatherTreeNode.clone_nodes(gatherNodes)
        alternativeTurns, alternativeValue, alternativePruned = Gather.prune_mst_to_army_with_values(
            alternativeNodes,
            survivalThreshold + 1,
            bot.general.player,
            MapBase.get_teams_array(bot._map),
            bot._map.turn,
            invalidMoveFunc=invalidCriticalMoveFunc,
            preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
            noLog=True)

        alternativeStillUsesCriticalLeaf = SearchUtils.any_where(
            GatherTreeNode.iterate_tree_nodes(alternativePruned),
            lambda node: node.tile in criticalTiles)
        if alternativeStillUsesCriticalLeaf or alternativeValue < survivalThreshold or alternativeTurns >= threat.turns:
            return criticalLeaves

        return []

    # Tests/test_Defense.py::DefenseTests.test_should_survive_dimmax_general_dive:
    # a general gather can fit its tail deadline overall while a forward blocker on the
    # threat path still needs its own subtree finished before the enemy marches past.
    @staticmethod
    def _get_pruned_defense_wait_conflict(
            threat: ThreatObj,
            pruned: typing.List[GatherTreeNode]) -> tuple[GatherTreeNode, Tile, int, int] | None:
        """Return the first root to gather, the conflicting target, its move count and deadline."""
        rootsByTarget = {root.tile: root for root in pruned if root.gatherTurns > 0}
        movesNeeded = 0
        firstRoot: GatherTreeNode | None = None
        for arrival, tile in enumerate(threat.path.tileList):
            root = rootsByTarget.get(tile)
            if root is None:
                continue
            if firstRoot is None:
                firstRoot = root
            movesNeeded += root.gatherTurns
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
            # intermediate threat tiles may be contested on the enemy arrival turn; threat.turns
            # still makes the threatened tail one turn earlier.
            deadline = min(threat.turns, arrival)
            if movesNeeded + 1 > deadline:
                return firstRoot, tile, movesNeeded, deadline
        return None

    @staticmethod
    def determine_fog_defense_amount_available_for_tiles(bot: EklipZBot, targetTiles, enPlayer, fogDefenseTurns: int = 0, fogReachTurns: int = 8) -> int:
        """Does NOT include the army that is on the targetTiles."""
        targetArmy = bot.opponent_tracker.get_approximate_fog_army_risk(enPlayer, cityLimit=None, inTurns=fogDefenseTurns)

        genReachable = SearchUtils.build_distance_map_matrix_with_skip(bot._map, targetTiles, skipTiles=bot._map.visible_tiles)

        used = set()
        for army in bot.armyTracker.armies.values():
            if army.player != enPlayer:
                continue

            if army.name in used:
                continue

            if army.tile.visible:
                continue

            anyReachable = False
            if genReachable.raw[army.tile.tile_index] is None or genReachable.raw[army.tile.tile_index] >= fogReachTurns:
                for entangled in army.entangledArmies:
                    if genReachable.raw[entangled.tile.tile_index] is not None and genReachable.raw[entangled.tile.tile_index] < fogReachTurns:
                        anyReachable = True
            else:
                anyReachable = True

            if not anyReachable:
                targetArmy -= army.value

                used.add(army.name)

        return targetArmy

    @staticmethod
    def _should_bank_deferred_intercept(
            isSortieOffThreatenedTail: bool,
            isCommittedGarrisonSource: bool,
            bestCaseInterceptMoves: int | None,
            threatTurns: int,
            conflictingPlanVt: float,
            interceptVt: float,
    ) -> bool:
        """Whether a deferred intercept may fill an empty defense move slot.

        bestCaseInterceptMoves is the intercept option's earliest arrival
        (None when there is no intercept option at all). A catch that cannot
        land before the threat does (bct > threat.turns) is dead on arrival -
        banking it steals the slot from the doomed-tail recapture it was meant
        to enable (zcwaremGI t309).
        """
        return (
            not isSortieOffThreatenedTail
            and not isCommittedGarrisonSource
            and (bestCaseInterceptMoves is None
                or (bestCaseInterceptMoves <= threatTurns
                    and conflictingPlanVt <= interceptVt
                    and interceptVt > 1.0)))

    @staticmethod
    def get_defense_moves(
            bot: EklipZBot,
            defenseCriticalTileSet: typing.Set[Tile],
            raceEnemyKingKillPath: Path | None,
            raceChance: float
    ) -> typing.Tuple[Move | None, Path | None]:
        # this is not called often enough for this to matter and the circular reference here is hell
        from BotModules.BotExplorationOps import BotExplorationOps
        move: Move | None = None

        outputDefenseCriticalTileSet = defenseCriticalTileSet
        bot.best_defense_leaves: typing.List[GatherTreeNode] = []

        threats = []
        if bot.dangerAnalyzer.fastestThreat is not None and bot.dangerAnalyzer.fastestThreat.turns > -1:
            threats.append(bot.dangerAnalyzer.fastestThreat)
        if bot.dangerAnalyzer.fastestAllyThreat is not None and bot.dangerAnalyzer.fastestAllyThreat.turns > -1:
            if len(threats) > 0 and threats[0].path.start.tile == bot.dangerAnalyzer.fastestAllyThreat.path.start.tile and threats[0].turns - 1 > bot.dangerAnalyzer.fastestAllyThreat.turns:
                bot.info(f'IGNORING SELF THREAT DUE TO ALLY BEING CLOSER TO DEATH ({threats[0].turns} vs {bot.dangerAnalyzer.fastestAllyThreat.turns})')
                threats = []
            threats.append(bot.dangerAnalyzer.fastestAllyThreat)
        if bot.dangerAnalyzer.fastestCityThreat is not None and bot.dangerAnalyzer.fastestCityThreat.turns > -1:
            threats.append(bot.dangerAnalyzer.fastestCityThreat)

        # Tests/test_OffenseAnalyzer.py::test_should_abuse_loop_against_wait_dive_and_defend
        # The packed evasion is our answer to its blocker. QK already won the
        # conservative race; do not queue a gather to defend against the same
        # stack as if it could dive unanswered. Other threats still get defense.
        selected = bot.expansion_plan.selected_option if bot.expansion_plan is not None else None
        if isinstance(selected, OffensiveThreatOptionInfo):
            source = selected.path.start.tile
            threats = [
                threat for threat in threats
                if threat.path.tail.tile != bot.general
                or source not in bot.offense_evasion_sources_by_blocker.get(threat.path.start.tile, ())
            ]
        pinnedBlockers = getattr(bot, 'offense_pinned_blockers', None)
        if pinnedBlockers:
            threats = [
                threat for threat in threats
                if threat.path.tail.tile != bot.general
                or threat.path.start.tile not in pinnedBlockers
            ]
        logbook.info(f'DEFENSE THREATS: threats count={len(threats)}')

        # If a city threat's target is on the general threat's shortest path, prioritize it
        # Defending the city first blocks the threat earlier and saves the city
        generalThreat = bot.dangerAnalyzer.fastestThreat
        if generalThreat is not None and len(threats) > 1:
            pathTiles = set(generalThreat.armyAnalysis.shortestPathWay.tiles)
            for i, threat in enumerate(threats):
                if threat.path.tail.tile.isCity and threat.path.tail.tile in pathTiles:
                    # Move city threat to front so it gets defended first
                    if i > 0:
                        threats.pop(i)
                        threats.insert(0, threat)
                        bot.viewInfo.add_info_line(f'Prioritizing city defense at {threat.path.tail.tile} - city is on general threat path')
                    break

        # Tests/test_Defense.py::DefenseTests.test_should_intercept_threat_stack_before_it_reaches_city:
        # when the same enemy stack threatens both a city and the general along diverging paths,
        # the earlier-arriving tail's defense must drive - but ONLY while their paths still share
        # a common march: a blockade on the shared prefix stops the stack before either tail,
        # so defending the earlier city hit covers the general too. Once the paths diverge
        # (the speculative city branch leaves the general's march), defending the city threat
        # does nothing for the general and must not steal its move slot.
        # Tests/test_Defense.py::DefenseTests.test_should_split_certified_intercept_to_hold_other_enemy_branch:
        # the city tail must also still be defensible - a city hit arriving <=2t out is already
        # doomed (no converging gather can muster in time), so prioritizing it only stalls the
        # general tail's real defense while changing nothing about the city.
        if generalThreat is not None and len(threats) > 1:
            for i, threat in enumerate(threats):
                if (i > 0
                        and threat.path.tail.tile.isCity
                        and threat.path.start.tile == generalThreat.path.start.tile
                        and threat.turns < generalThreat.turns):
                    if threat.turns <= 2:
                        break
                    sharedPrefixTurns = 0
                    for cityTile, genTile in zip(threat.path.tileList, generalThreat.path.tileList):
                        if cityTile != genTile:
                            break
                        sharedPrefixTurns += 1
                    if sharedPrefixTurns < 3:
                        bot.info(
                            f'not prioritizing city defense at {threat.path.tail.tile} - paths diverge '
                            f'immediately (shared march {sharedPrefixTurns}t), defending it would not cover the general')
                        break
                    threats.pop(i)
                    threats.insert(0, threat)
                    bot.viewInfo.add_info_line(
                        f'Prioritizing city defense at {threat.path.tail.tile} - earlier-arriving tail of the same stack '
                        f'({threat.turns}t vs general {generalThreat.turns}t, shared march {sharedPrefixTurns}t)')
                    break

        negativeTilesIncludingThreat = outputDefenseCriticalTileSet.copy()

        for threat in threats:
            if threat is not None and threat.threatType == ThreatType.Kill:
                for tile in threat.path.tileSet:
                    negativeTilesIncludingThreat.add(tile)

        # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
        # Evaluate every threat's intercept candidate BEFORE the per-threat gather loop: when
        # several threats own certified options, the best option wins the slot instead of
        # whichever happened to sit first in threat order (a 1-army projected general threat's
        # wct5-vs-nothing intercept preempted the adjacent 117-army stack's certified
        # counterattack because a general tail outranks a city tail in threat order).
        interceptChecks = [BotDefense.check_defense_intercept_move(bot, threat) for threat in threats]

        bestEarlyIdx = -1
        bestEarlyVt = 1.0
        for i, (interceptMove, interceptPath, intOption, interceptDelayed) in enumerate(interceptChecks):
            if interceptDelayed or interceptMove is None or intOption is None:
                continue
            threat = threats[i]
            vt = intOption.econValue / intOption.length
            if vt <= bestEarlyVt:
                continue
            # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
            # the candidate must certify it can engage THIS threat before it lands - a stored
            # worst-case past the threat's deadline means the 'intercept' is really a chase.
            # It must also be time-critical: when the catch lands far ahead of the threat's
            # deadline (eg a 3a phantom 15 turns out), the same intercept remains available
            # later, so it has no business preempting the gather analysis - which is where
            # competing needs like holding a garrisoned city are weighed.
            if intOption.worst_case_intercept_moves > threat.turns or intOption.worst_case_intercept_moves + 4 < threat.turns:
                continue
            # Tests/test_BotBehavior.py::test_should_take_neutral_city_instead_of_intercepting_distant_threat:
            # A barely-threshold intercept that cannibalizes the army of a pending higher-value
            # plan option (e.g. a nearly-complete neutral city capture) should not blindly
            # override it: the plan beats the intercept in the normal option comparison anyway.
            # Defer to the gather-defense analysis below -- it still returns this same intercept
            # (or another defense move) when the threat is genuinely urgent, but delays when
            # defense is trivially achievable, letting the better plan win.
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
            # this non-urgent deferral still runs the gather-defense loop below, so same-turn
            # expansion options must compete here instead of being overridden by the intercept.
            conflictingPlanVt = BotDefense._get_conflicting_plan_option_value_per_turn(bot, interceptPath.tileSet, includeExpansionPlan=True)
            if conflictingPlanVt > vt:
                bot.info(
                    f'def int move against {threat.path.start.tile} vt {vt:.2f} DEFERRED: intercept steals '
                    f'tiles from pending plan option vt {conflictingPlanVt:.2f} '
                    f'({intOption.econValue:.2f}e/{intOption.length}t), running gather-defense analysis instead')
                continue
            bestEarlyVt = vt
            bestEarlyIdx = i

        if bestEarlyIdx >= 0:
            interceptMove, interceptPath, intOption, _ = interceptChecks[bestEarlyIdx]
            threat = threats[bestEarlyIdx]
            bot.info(f'def int move against {threat.path.start.tile} vt {bestEarlyVt:.2f} ({intOption.econValue:.2f}/{intOption.length}), blk {intOption.damage_blocked:.1f}, wci {intOption.worst_case_intercept_moves}, bci {intOption.best_case_intercept_moves}, rt {intOption.recapture_turns}')
            return interceptMove, interceptPath

        movesToMakeAnyway = []
        lastBankedIntercept: tuple[Move, ThreatObj, InterceptionOptionInfo | None] | None = None

        realThreats = []
        anyRealThreat = False
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # killing a threat stack at a closer city also neutralizes that same stack's threat to the
        # general behind it, so tiles critical to one threat's defense must only be gather negatives
        # for threats from a different source tile, not for the same stack's other threats.
        baseDefenseCriticalTileSet: typing.Set[Tile] = outputDefenseCriticalTileSet.copy()
        defenseCriticalByThreatSource: typing.Dict[Tile, typing.Set[Tile]] = {}
        for threatIdx, threat in enumerate(threats):
            interceptMove, interceptPath, intOption, interceptDelayed = interceptChecks[threatIdx]
            if interceptDelayed:
                bot.viewInfo.add_info_line(f'DEFENSE INTERCEPT SAID DELAYED AGAINST THREAT, NO OPPING DEFENSE')
                negativeTilesIncludingThreat.update(interceptPath.tileList)
                outputDefenseCriticalTileSet.update(interceptPath.tileList)
                continue

            isRealThreat = True
            isEconThreat = not threat.path.tail.tile.isGeneral

            army = bot.armyTracker.armies.get(threat.path.start.tile, None)
            if army and army.visible and army.last_moved_turn > bot._map.turn - 2:
                logbook.info(f'get_defense_moves setting targetingArmy to real threat army {str(army)}')
                bot.targetingArmy = army

            threatMovingWrongWay = False
            threatTile = threat.path.start.tile
            if threatTile.delta.fromTile:
                threatDist = threat.armyAnalysis.aMap[threatTile]
                threatFromDist = threat.armyAnalysis.aMap[threatTile.delta.fromTile]
                if threatDist >= threatFromDist:
                    threatMovingWrongWay = True

            savePath: Path | None = None
            searchTurns = threat.turns

            armyAmount = threat.threatValue + 1
            logbook.info(
                f"\n!-!-!-!-!-! danger in {threat.turns}, gather {armyAmount} in {searchTurns} turns  !-!-!-!-!-!")

            bot.viewInfo.add_targeted_tile(threat.path.tail.tile)
            flags = ''
            isDoomedTail = False
            if threat is not None and threat.threatType == ThreatType.Kill:
                survivalThreshold = threat.threatValue
                saveTurns = threat.turns

                shouldBypass = BotDefense.should_bypass_army_danger_due_to_last_move_turn(bot, threat.path.start.tile)
                if shouldBypass:
                    bot.viewInfo.add_info_line(f'skip def dngr from{str(army.tile)} last_seen {army.last_seen_turn}, last_moved {army.last_moved_turn}')

                with bot.perf_timer.begin_move_event(f'Def Gath {saveTurns}t @ {str(threat.path.start.tile)}->{str(threat.path.tail.tile)}'):
                    additionalNegatives = set()
                    if bot.teammate_communicator is not None:
                        survivalThreshold, additionalNegatives = bot.teammate_communicator.get_additional_defense_negatives_and_contribution_requirement(threat)
                    bot.viewInfo.add_stats_line('WHITE O: teammate defense negativess')
                    for tile in additionalNegatives:
                        bot.viewInfo.add_targeted_tile(tile, TargetStyle.WHITE, radiusReduction=9)
                    outputDefenseCriticalTileSet.update(additionalNegatives)
                    baseDefenseCriticalTileSet.update(additionalNegatives)
                    timeLimit = 0.05
                    if not threat.path.tail.tile.isGeneral:
                        timeLimit = 0.015
                    otherThreatCriticalTiles: typing.Set[Tile] = {
                        t
                        for src, tiles in defenseCriticalByThreatSource.items()
                        if src != threat.path.start.tile
                        for t in tiles
                    }
                    move, valueGathered, turnsUsed, gatherNodes = BotDefense.get_gather_to_threat_path(
                        bot,
                        threat,
                        requiredContribution=survivalThreshold,
                        additionalNegatives=additionalNegatives | baseDefenseCriticalTileSet | otherThreatCriticalTiles,
                        addlTurns=0,
                        timeLimit=timeLimit)

                    if gatherNodes is not None:
                        leavesGreaterThanDistance = GatherTreeNode.get_tree_leaves_further_than_distance(gatherNodes, threat.armyAnalysis.aMap, threat.turns, survivalThreshold)
                        anyLeafIsSameDistAsThreat = len(leavesGreaterThanDistance) > 0
                        if anyLeafIsSameDistAsThreat:
                            bot.info(f'defense anyLeafIsSameDistAsThreat {anyLeafIsSameDistAsThreat}')
                            for leaf in leavesGreaterThanDistance:
                                if leaf.toTile == threat.path.start.tile and len(leaf.children) == 0:
                                    threatTileArmy = threat.path.start.tile.army
                                    leafSpareArmy = leaf.tile.army - 1
                                    # test_BotBehavior: only directly target the threat tile if the leaf
                                    # contributes at least 20% of the threat's army, otherwise the
                                    # defense gather from behind is more important and this wastes a move.
                                    # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
                                    # when a certified intercept already exists for this threat the
                                    # speedbump must not preempt it: sending the doomed garrison in costs
                                    # the turn's only move slot while the interceptor stalls a tile short
                                    # of its catch. The intercept-vs-gather arbitration below still
                                    # decides - the direct target leaf can win there as the gather move.
                                    if threatTileArmy > 0 and leafSpareArmy / threatTileArmy >= 0.20:
                                        # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
                                        # when the leaf itself is the doomed tail of another threat (eg the
                                        # garrison of city 8,7 which 7,7->8,7 captures next turn) its army
                                        # already trades at capture for free - charging the threat tile
                                        # early only burns the turn's move slot and drops the city to 1a.
                                        leafIsDoomedTail = SearchUtils.any_where(
                                            threats,
                                            lambda t: t is not threat and t.path.tail.tile == leaf.tile)
                                        if leafIsDoomedTail:
                                            bot.info(f'Defense skipping direct target {leaf.tile}->{leaf.toTile} - {leaf.tile} is a doomed tail of another threat, its garrison trades at capture anyway')
                                        elif interceptMove is None:
                                            bot.info(f'Defense directly targeting threat tile {leaf.tile}->{leaf.toTile} (leafArmy {leafSpareArmy} vs threatArmy {threatTileArmy}, ratio {leafSpareArmy / threatTileArmy:.2f})')
                                            return Move(leaf.tile, leaf.toTile, False), None
                                        else:
                                            bot.info(f'Defense skipping direct target {leaf.tile}->{leaf.toTile} - certified intercept {interceptMove} takes the move slot')
                                    else:
                                        bot.info(f'Defense SKIPPING direct target {leaf.tile}->{leaf.toTile}, leafArmy {leafSpareArmy} too small vs threatArmy {threatTileArmy} (ratio {leafSpareArmy / threatTileArmy:.2f} < 0.20)')

                        move_closest_value_func = BotDefense.get_defense_tree_move_prio_func(bot, threat, anyLeafIsSameDistAsThreat, printDebug=DebugHelper.IS_DEBUGGING)
                        move = BotGatherOps.get_tree_move_default(bot, gatherNodes, move_closest_value_func)
                if move:
                    with bot.perf_timer.begin_move_event(f'Def prun @ {str(threat.path.start.tile)}->{str(threat.path.tail.tile)}'):
                        if valueGathered > survivalThreshold:
                            pruned = GatherTreeNode.clone_nodes(gatherNodes)
                            sumPrunedTurns, sumPruned, pruned = Gather.prune_mst_to_army_with_values(
                                pruned,
                                survivalThreshold + 1,
                                bot.general.player,
                                MapBase.get_teams_array(bot._map),
                                bot._map.turn,
                                viewInfo=bot.viewInfo,
                                preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                                noLog=False)

                            if (bot.is_blocking_neutral_city_captures or valueGathered - sumPruned < 45) and not isEconThreat:
                                BotCityCaptureControl.block_neutral_captures(bot, 'due to pruned defense being less than safe if we take the city.')

                            citiesInPruned = SearchUtils.Counter(0)
                            GatherTreeNode.foreach_tree_node(pruned, lambda n: citiesInPruned.add(1 * ((n.tile.isGeneral or n.tile.isCity) and bot._map.is_tile_friendly(n.tile))))
                            turnGap = threat.turns - sumPrunedTurns
                            # TODO this was uncommented but seems highly suspicious
                            # sumPruned += (turnGap * citiesInPruned.value // 2)
                            if sumPruned < survivalThreshold:
                                if SearchUtils.BYPASS_TIMEOUTS_FOR_DEBUGGING:
                                    raise AssertionError(
                                        f'We should absolutely never get here with army pruned {sumPruned} being less than threat {survivalThreshold} but inside the original gather {valueGathered} greater than threat.')

                            flipThingy = 0
                            leavesGreaterThanDistance = BotDefense._get_required_time_critical_defense_leaves(
                                bot,
                                threat,
                                gatherNodes,
                                pruned,
                                survivalThreshold,
                                sumPruned)
                            anyLeafIsSameDistAsThreat = len(leavesGreaterThanDistance) > 0
                            if anyLeafIsSameDistAsThreat:
                                flags = f'leafDist {flags}'
                            else:
                                leavesGreaterThanBlockDistance = GatherTreeNode.get_tree_leaves_further_than_distance(pruned, threat.armyAnalysis.aMap, saveTurns - flipThingy - 1)
                                if len(leavesGreaterThanBlockDistance) > 0:
                                    blockDistanceTiles = [n.tile for n in leavesGreaterThanBlockDistance]
                                    outputDefenseCriticalTileSet.update(blockDistanceTiles)
                                    defenseCriticalByThreatSource.setdefault(threat.path.start.tile, set()).update(blockDistanceTiles)

                            if sumPrunedTurns >= threat.turns or anyLeafIsSameDistAsThreat:
                                # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
                                # (t494): when the gather cannot hold the tail in time the 'must def'
                                # fallback commits the best intercept - but a chase-intercept that a
                                # pending plan option beats over the same tiles is not a defense, it
                                # is a speculative hunt. The 13,18->14,18 chase (vt 2.2) preempted the
                                # ntCity 13,18->13,17 recapture (vt 36) and left the abandoned city in
                                # enemy hands while the enemy still took 15,20 uncontested anyway.
                                # Yield the turn to the plan option; this threat's analysis re-runs
                                # next turn and still commits when nothing better competes.
                                if interceptMove is not None and intOption is not None:
                                    intVt = intOption.econValue / max(intOption.length, 1)
                                    deferredPlanVt = (BotDefense._get_conflicting_plan_option_value_per_turn(bot, interceptPath.tileSet)
                                                      if interceptPath is not None else 0.0)
                                    # the plan must actually EXIST and beat the intercept - a 0-vt
                                    # 'no plan' result cannot defer even a weak intercept, else the
                                    # turn falls to unrelated expansion and the threat is ignored.
                                    if deferredPlanVt > intVt and deferredPlanVt > 0.0:
                                        bot.info(
                                            f'must-def int move {interceptMove} DEFERRED to pending plan option '
                                            f'vt {deferredPlanVt:.2f} > intercept vt {intVt:.2f} - plan gets the turn')
                                        continue
                                if interceptMove is not None:
                                    # Tests/test_Defense.py::DefenseTests.test_should_reinforce_city_instead_of_intercepting_when_threat_lands_now:
                                    # an intercept whose worst-case engagement is later than the threat's
                                    # arrival on the tail concedes the threatened tile by definition - it
                                    # is a plan to fight the remnant, not a defense. When the gather move
                                    # itself lands on the threatened tile it resolves the hit this turn
                                    # (reinforces so the attack fails, or immediately recaptures the
                                    # remnant), which is strictly better than letting the tile fall. Only
                                    # keep the intercept preference when it can engage before/at the hit
                                    # (same worst_case<=threat.turns certificate as the MISS OVERRIDE gate)
                                    # or when the gather move does not hold the tail.
                                    gatherMoveHoldsTail = move.dest == threat.path.tail.tile
                                    interceptEngagesBeforeHit = (
                                        intOption is not None
                                        and intOption.worst_case_intercept_moves <= threat.turns)
                                    if gatherMoveHoldsTail and not interceptEngagesBeforeHit:
                                        bot.info(
                                            f'Must def, gather move {move} holds {str(threat.path.tail.tile)} - int {interceptMove} cannot engage before hit '
                                            f'(wct {intOption.worst_case_intercept_moves if intOption is not None else "n/a"} > threat {threat.turns}, anyLeafIsSameDistAsThreat {anyLeafIsSameDistAsThreat})')
                                        return move, savePath
                                    bot.info(f'Must def, int move {interceptMove} (prunedT {sumPrunedTurns}, threat {threat.turns}, anyLeafIsSameDistAsThreat {anyLeafIsSameDistAsThreat})')
                                    return interceptMove, interceptPath

                                minimalDefenseTurns = sumPrunedTurns
                                minimalDefenseValue = sumPruned
                                pruned = [node.deep_clone() for node in gatherNodes]
                                sumPrunedTurns, sumPruned, pruned = Gather.prune_mst_to_max_army_per_turn_with_values(
                                    pruned,
                                    survivalThreshold,
                                    bot.general.player,
                                    MapBase.get_teams_array(bot._map),
                                    preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                                    viewInfo=bot.viewInfo)

                                move_closest_value_func = BotDefense.get_defense_tree_move_prio_func(bot, threat, anyLeafIsSameDistAsThreat, printDebug=DebugHelper.IS_DEBUGGING)
                                bot.redGatherTreeNodes = gatherNodes

                                bot.gatherNodes = pruned
                                leafMove = BotGatherOps.get_tree_move_default(bot, pruned, move_closest_value_func)
                                leafMove = BotDefense.replace_bad_gather_defense_move_with_direct_threat_move(bot, threat, leafMove)
                                # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
                                # the leafDist immediate-return picked 13,17->12,17,
                                # sortieing the doomed city garrison off its own tail into
                                # the enemy for the general threat's fallback - the city
                                # fell a turn early for free and the stack got dragged
                                # into a doomed recapture chase. The same threatened-tail
                                # reservation as the banking guards below applies: when
                                # the pruned leaf is another live threat's tail garrison,
                                # prefer the gather's own first-pass move (the westward
                                # 12,21->11,21 corridor continuation) instead.
                                if (leafMove is not None
                                        and leafMove != move
                                        and SearchUtils.any_where(
                                            threats,
                                            lambda t: t is not threat and t.path.tail.tile == leafMove.source)):
                                    bot.info(
                                        f'Defense retaining first-pass gather move {move}; '
                                        f'leaf move {leafMove} strips another threatened tail')
                                    leafMove = move
                                move = leafMove
                                if minimalDefenseTurns == threat.turns and not anyLeafIsSameDistAsThreat and not BotPathingUtils.is_move_towards_enemy(bot, move):
                                    BotComms.communicate_threat_to_ally(bot, threat, sumPruned, pruned)
                                    isRealThreat = False
                                    if not bot.best_defense_leaves:
                                        bot.best_defense_leaves = GatherTreeNode.get_tree_leaves(pruned)
                                        BotDefense.set_defensive_blocks_against(bot, threat)
                                    bot.info(f'Delaying exact-turn maxVT defense gather because move {move} is not towards enemy general (minDef {minimalDefenseValue:.1f} in {minimalDefenseTurns}t)')
                                    continue
                                BotComms.communicate_threat_to_ally(bot, threat, sumPruned, pruned)
                                bot.info(
                                    f'{flags}GathDefRaw-{str(threat.path.start.tile)}@{str(threat.path.tail.tile)}:  {move} val {valueGathered:.1f}/p{sumPruned:.1f}/{survivalThreshold} turns {turnsUsed}/p{sumPrunedTurns}/{threat.turns}')
                                return move, savePath
                            else:
                                BotComms.communicate_threat_to_ally(bot, threat, sumPruned, pruned)
                                isRealThreat = False
                                if not bot.best_defense_leaves:
                                    bot.best_defense_leaves = GatherTreeNode.get_tree_leaves(pruned)
                                    BotDefense.set_defensive_blocks_against(bot, threat)

                                if sumPrunedTurns >= threat.turns - 2:
                                    if interceptMove is not None:
                                        bot.info(f'Soon def, int move?? {interceptMove} (prunedT {sumPrunedTurns}, threat {threat.turns}, anyLeafIsSameDistAsThreat {anyLeafIsSameDistAsThreat})')

                                    def addPrunedDefenseToDefenseNegatives(tn: GatherTreeNode):
                                        if bot.board_analysis.intergeneral_analysis.is_choke(tn.tile) or threat.armyAnalysis.is_choke(tn.tile):
                                            logbook.info(f'    outputDefenseCriticalTileSet SKIPPING CHOKE {str(tn.tile)}')
                                        else:
                                            logbook.info(f'    outputDefenseCriticalTileSet adding {str(tn.tile)}')
                                            outputDefenseCriticalTileSet.add(tn.tile)
                                            defenseCriticalByThreatSource.setdefault(threat.path.start.tile, set()).add(tn.tile)

                                    GatherTreeNode.foreach_tree_node(pruned, addPrunedDefenseToDefenseNegatives)

                                    if bot.territories.is_tile_in_friendly_territory(threat.path.start.tile):
                                        logbook.info(f'get_defense_moves setting targetingArmy to threat in friendly territory {str(threat.path.start.tile)}')
                                        bot.targetingArmy = bot.get_army_at(threat.path.start.tile)

                                    bot.viewInfo.add_info_line(f'  DEF NEG ADD - prune t{sumPrunedTurns} < threat.turns - 3 {threat.turns - 3} (threatVal {survivalThreshold} v pruneVal {sumPruned:.1f})')

                                # Tests/test_Defense.py::DefenseTests.test_should_intercept_threat_stack_before_it_reaches_city:
                                # a kill threat still marching toward us shrinks every gather target's deadline
                                # ~1 turn per enemy advance, so 'wait' on a just-in-time gather degrades into
                                # DEAD/infeasible before the urgent branch ever fires (the gather value drops as
                                # the window closes). With <=2 turns of slack the gather is already at the wire -
                                # bank its leaf move as a fallback so the converging stack keeps advancing,
                                # while still letting a later threat's better intercept/defense move win the
                                # slot (unlike an immediate commit, which can displace a certified direct hit).
                                # Tests/test_CityContestation.py::test_should_not_route_around_enemy_army_when_recapturing_cities:
                                # EXCEPT when the currently selected plan option's path already passes through
                                # the threat source - the plan itself attacks and eats the threat stack en route
                                # (defense through offense), so committing a gather would only steal its turn.
                                # Tests/test_Defense.py::DefenseTests.test_should_be_able_to_complete_city_capture_against_non_moving_threat:
                                # a stack parked on its own city only looks like a marching threat in the
                                # speculation model - its deadline is not actually shrinking, so there is no
                                # 'wire' to commit against. delta.fromTile is the actual-moved-last-turn
                                # signal (last_moved_turn stays fresh on parked city stacks because city
                                # growth produces an unexplained army delta every turn).
                                # Tests/test_Defense.py::DefenseTests.test_should_gather_adj_to_threat_first__i_thought_i_already_fixed_thisssss__slightly_longer:
                                # and only when the whole gather comfortably beats the threat - a marginal
                                # barely-enough gather is not worth preempting the plan, because other moves
                                # (sweep marches, intercepts) are the real defense in that case.
                                planEatsThreatSource = (bot.expansion_plan is not None
                                    and bot.expansion_plan.selected_option is not None
                                    and threat.path.start.tile in bot.expansion_plan.selected_option.tileSet)
                                if (threat.threatType == ThreatType.Kill and not threatMovingWrongWay
                                        and sumPrunedTurns >= threat.turns - 2 and not planEatsThreatSource
                                        and move is not None
                                        and threat.path.start.tile.delta.fromTile is not None):
                                    # Tests/test_Defense.py::DefenseTests.test_should_survive_dimmax_general_dive:
                                    # the general gather fits overall, but a forward blocker must finish sooner.
                                    # Reserve a move when skipping it would miss that deadline, not when the raw
                                    # gather happens to contain an arbitrary surplus.
                                    waitConflict = None
                                    if not isEconThreat and sumPruned > survivalThreshold:
                                        waitConflict = BotDefense._get_pruned_defense_wait_conflict(threat, pruned)
                                    bankedMove = move
                                    if waitConflict is not None:
                                        firstRoot, _, _, _ = waitConflict
                                        bankedMove = BotGatherOps.get_tree_move_default(bot, [firstRoot], move_closest_value_func)
                                    if bankedMove is not None and (waitConflict is not None or (isEconThreat and valueGathered >= survivalThreshold * 1.3)):
                                        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
                                        # never bank a sortie that strips ANOTHER threatened
                                        # asset's garrison (13,17 -> 12,17 pulled the city
                                        # garrison off its own threatened tail for the
                                        # general threat's fallback and the city fell for
                                        # free) - same reservation rule as the deferred
                                        # intercept banking below.
                                        moveSortiesThreatenedTail = SearchUtils.any_where(
                                            threats,
                                            lambda t: t is not threat and t.path.tail.tile == bankedMove.source)
                                        if not moveSortiesThreatenedTail:
                                            if len(movesToMakeAnyway) == 0:
                                                movesToMakeAnyway.append(bankedMove)
                                                if waitConflict is not None:
                                                    _, target, needed, deadline = waitConflict
                                                    bot.viewInfo.add_info_line(
                                                        f'General defense cannot wait vs {threat.path.start.tile}->{threat.path.tail.tile}: '
                                                        f'gather to {target} needs {needed} moves by {deadline}, '
                                                        f'waiting leaves {deadline - 1}; banking {bankedMove}')
                                            if waitConflict is None:
                                                bot.viewInfo.add_info_line(
                                                    f'banking early gather move {bankedMove} vs marching kill threat {str(threat.path.start.tile)}->{str(threat.path.tail.tile)} '
                                                    f'(thin gather slack: pruned {sumPrunedTurns}t vs threat {threat.turns}t)')

                abandonDefenseThreshold = survivalThreshold * 0.8 - 3 - threat.turns
                if len(bot._map.players) == 2 and bot._map.turn > 250 and not threatMovingWrongWay:
                    abandonDefenseThreshold = survivalThreshold * 0.92 - threat.turns // 2
                if bot._map.players[threat.threatPlayer].knowsKingLocation:
                    abandonDefenseThreshold = survivalThreshold * 0.96 - threat.turns // 4 - 1

                if threat.path.tail.tile.isCity:
                    abandonDefenseThreshold = survivalThreshold

                if valueGathered < survivalThreshold - 1:
                    BotComms.communicate_threat_to_ally(bot, threat, valueGathered, gatherNodes)
                    extraTurns = 0
                    pruneToValuePerTurn = False
                    extendedDoomedGather = True
                    if threat.path.tail.tile.isGeneral:
                        flags = f'DEAD {flags}'
                        if raceChance > 0.1 and raceEnemyKingKillPath is not None:
                            bot.info(f'DEAD: RACING BECAUSE WE ARE DEAD WITH A NON-ZERO RACE KILL CHANCE')
                            return raceEnemyKingKillPath.get_first_move(), raceEnemyKingKillPath
                    else:
                        flags = f'DEAD CITY {threat.path.tail.tile} {flags}'
                        isDoomedTail = True
                        if threat.path.tail.tile.isCity:
                            # Tests/test_AllIn.py::AllInTests.test_should_not_reverse_committed_stealth_route_for_city_gather_defense:
                            # this DEAD CITY verdict is the only valid source of preemptive recapture
                            # planning. A city whose ordinary defense gather is sufficient but delayed
                            # must not be reconsidered later as speculative preemptive defense.
                            bot.cities_for_preemptive_recapture[threat.path.tail.tile] = threat
                            # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
                            # normal defense may still try the direct save above, but once the city is
                            # doomed the extended recapture gather is evaluated as a city plan option in
                            # the expansion knapsack. Running it here too gives the same maneuver a
                            # different pre-capture priority than it has after the capture.
                            extendedDoomedGather = False
                        else:
                            pruneToValuePerTurn = True
                            extraTurns = 6
                            survivalThreshold += extraTurns // 2

                    if extendedDoomedGather:
                        with bot.perf_timer.begin_move_event(f'+{extraTurns} Def Threat Gather {threat.path.start.tile}@{threat.path.tail.tile}'):
                            altMove, altValueGathered, altTurnsUsed, altGatherNodes = BotDefense.get_gather_to_threat_path(
                                bot,
                                threat,
                                requiredContribution=survivalThreshold,
                                additionalNegatives=additionalNegatives | outputDefenseCriticalTileSet,
                                addlTurns=extraTurns)

                            if pruneToValuePerTurn and altGatherNodes is not None:
                                sumPrunedTurns, sumPruned, altGatherNodes = Gather.prune_mst_to_army_with_values(
                                    altGatherNodes,
                                    survivalThreshold + 1,
                                    bot.general.player,
                                    MapBase.get_teams_array(bot._map),
                                    bot._map.turn,
                                    additionalIncrement=1,
                                    additionalIncrementDelayTurns=threat.turns,
                                    skipCityIncrementTiles={threat.path.tail.tile},
                                    viewInfo=bot.viewInfo,
                                    preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                                    noLog=not DebugHelper.IS_DEBUGGING)
                                altValueGathered = sumPruned
                                altTurnsUsed = sumPrunedTurns
                                valFunc = BotDefense.get_defense_tree_move_prio_func(bot, threat, anyLeafIsSameDistAsThreat=True, printDebug=DebugHelper.IS_DEBUGGING)
                                altMove = BotGatherOps.get_tree_move_default(bot, altGatherNodes, valFunc)
                        if altMove is not None:
                            directlyAttacksDest = altMove.dest == threat.path.start.tile
                            if directlyAttacksDest or gatherNodes is None or not BotComms.is_2v2_teammate_still_alive(bot):
                                if altValueGathered >= survivalThreshold:
                                    bot.redGatherTreeNodes = gatherNodes
                                    move = altMove
                                    valueGathered = altValueGathered
                                    turnsUsed = altTurnsUsed
                                    gatherNodes = altGatherNodes

                isGatherMoveFromBackwards = BotPathingUtils.is_move_towards_enemy(bot, move)
                isGatherMoveFromBackwards = False
                if not isRealThreat and (not isGatherMoveFromBackwards or move is None or BotRepetition.detect_repetition_tile(bot, move.source)):
                    if move is None:
                        flags = f'waitNONE {flags}'
                    elif move is not None and BotRepetition.detect_repetition_tile(bot, move.source):
                        flags = f'rep {flags}'
                    else:
                        flags = f'wait {flags}'
                    bot.redGatherTreeNodes = gatherNodes
                    bot.gatherNodes = None

                move = BotDefense.replace_bad_gather_defense_move_with_direct_threat_move(bot, threat, move)
                bot.info(
                    f'{flags}GathDef-{str(threat.path.start.tile)}@{str(threat.path.tail.tile)}:  {move} val {valueGathered:.1f}/{survivalThreshold} turns {turnsUsed}/{threat.turns} (abandThresh {abandonDefenseThreshold:.0f})')
                if isRealThreat or BotRepetition.detect_repetition_tile(bot, move.source, turns=8, numReps=3):
                    realThreats.append(threat)
                    if threat.turns < 7:
                        BotTargeting.increment_attack_counts(bot, threat.path.tail.tile)

                if valueGathered > abandonDefenseThreshold or (BotComms.is_2v2_teammate_still_alive(bot) and len(additionalNegatives) == 0):
                    if isRealThreat:
                        # Tests/test_Defense.py::DefenseTests.test_why_not_defending_general_here_immediately:
                        # a doomed tail's 'defense' move is a retake/remnant chase by construction - the tail
                        # cannot be saved, so the move exists to fight what is left afterwards. When the same
                        # enemy stack also has a later-arriving tail still awaiting its own defense (eg the
                        # general threat that made this city threat get prioritized first), that live defense
                        # can still block the shared march and save both tails - bank the doomed move as a
                        # fallback instead of returning it and stealing the turn outright.
                        if isDoomedTail and SearchUtils.any_where(
                                threats,
                                lambda t: t is not threat
                                and t.path.start.tile == threat.path.start.tile
                                and t.turns > threat.turns):
                            if move is not None:
                                if len(movesToMakeAnyway) == 0:
                                    movesToMakeAnyway.append(move)
                                bot.viewInfo.add_info_line(
                                    f'banking doomed-tail defense move {move} vs {str(threat.path.start.tile)}->{str(threat.path.tail.tile)} '
                                    f'- same stack still threatens a later tail, its live defense gets the turn')
                            continue
                        bot.curPath = None
                        bot.gatherNodes = gatherNodes
                        return move, savePath

                    if isGatherMoveFromBackwards and not BotRepetition.detect_repetition_tile(bot, move.source):
                        movesToMakeAnyway.append(move)
                else:
                    bot.info(f'aband def bcuz ? valueGathered {valueGathered:.1f} <= abandonDefenseThreshold {abandonDefenseThreshold:.1f}')

            # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
            # a certified intercept deferred by the vt>1.0 gate is still this threat's best answer when
            # the gather branch produces no returnable move (abandoned threshold, doomed tail, or the
            # econ-threat skip below) - bank it as a fallback instead of dropping it and letting the
            # turn's move slot fall to expansion. The same slack gate as the early return applies:
            # when the catch lands far ahead of the threat's deadline (a 3a phantom's 15-turn
            # threat), waiting is correct and the move should not be force-returned over the
            # gather's own 'wait' verdict.
            # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
            # EXCEPT that an early-skipped intercept must still be banked when no pending
            # plan option beats it: deferring is only free when something better fills the
            # slot. Otherwise the slot rotated between an EXP sortie (13,17->12,17 garrison
            # drain), a banked intercept, and econ gathers pulling the stack back - a
            # different planner every turn. The conflict check is the same one the
            # early-return gate uses (city capture beats distant intercept).
            # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
            # but never bank a sortie that strips ANOTHER threatened asset's garrison:
            # '13,17->12,17' pulled the city garrison off its own threatened tail for the
            # general threat's fallback and the city fell for free - the same reservation
            # rule the gather sources obey applies to the intercept fallback too.
            bankIntercept = False
            if interceptMove is not None:
                isSortieOffThreatenedTail = SearchUtils.any_where(
                    threats,
                    lambda t: t is not threat and t.path.tail.tile == interceptMove.source)
                # Tests/test_BotBehavior.py::test_should_take_neutral_city_instead_of_intercepting_distant_threat:
                # a banked intercept sourced on a committed blocking garrison is dead on
                # arrival - the BLOCK-SPLIT suppression vetoes it post-selection and the
                # scrounge fallback then wastes the turn on an unrelated move while the
                # pending plan option (vt 47 city capture) never competes. Leave the slot
                # empty so the plan/normal arbitration wins instead.
                # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
                # but only suppress when the block is REAL: the dual test's needed corridor
                # banks (13,20->13,19, 13,19->13,18) are sourced on blocking keys whose covered
                # destinations sit off every live threat path - a positional reserve must not
                # veto them. A real block (9,6@8,6|10,6 covering 10,6 on the 8,16->10,4 route)
                # is doing work and its garrison cannot be spent on an intercept fallback.
                isCommittedGarrisonSource = False
                blockInfo = bot.blocking_tile_info.get(interceptMove.source, None)
                if blockInfo is not None:
                    isCommittedGarrisonSource = SearchUtils.any_where(
                        blockInfo.threats,
                        lambda bt: SearchUtils.any_where(
                            blockInfo.blocked_destinations,
                            lambda d: d in bt.path.tileSet))
                interceptVt = intOption.econValue / max(intOption.length, 1) if intOption is not None else 0.0
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
                # the deferred fallback must not override a higher-value expansion option that
                # already beat this intercept in the same-turn knapsack.
                conflictingPlanVt = (BotDefense._get_conflicting_plan_option_value_per_turn(bot, interceptPath.tileSet, includeExpansionPlan=True)
                                     if interceptPath is not None else 0.0)
                # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
                # the deferred-intercept fallback must meet the same vt>1.0 density bar as the
                # early-commit gate: the banked 13,20->13,21 intercept (vt 0.29) stole the turn's
                # queue slot from the doomed-tail busywork (which only banks into an empty
                # queue) and dragged the committed stack into a RECAP/threat-gather ping-pong
                # instead of recapturing. The plan-conflict check is likewise MANDATORY, not an
                # eligibility alternative: when a pending plan option out-values the intercept
                # over the same tiles, leave the slot empty so the plan wins instead (phantom
                # 9,6->10,6 vt 1.41 vs the vt47 city capture).
                # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
                # the corridor banks (13,20->13,19 vt 1.13, 13,19->13,18 vt 2.21) clear both
                # bars - no overlapping pending plan and real value density - so this gate
                # does not suppress them.
                bankIntercept = BotDefense._should_bank_deferred_intercept(
                    isSortieOffThreatenedTail,
                    isCommittedGarrisonSource,
                    intOption.best_case_intercept_moves if intOption is not None else None,
                    threat.turns,
                    conflictingPlanVt,
                    interceptVt)
            if bankIntercept:
                logbook.info(
                    f'banking deferred def intercept {interceptMove} vs {str(threat.path.start.tile)}->{str(threat.path.tail.tile)} '
                    f'- gather produced no returnable move, intercept is the fallback')
                movesToMakeAnyway.append(interceptMove)
                lastBankedIntercept = (interceptMove, threat, intOption)
            if not isRealThreat or isEconThreat:
                continue

            altKillOffset = 0
            if not bot.targetPlayerExpectedGeneralLocation.isGeneral:
                altKillOffset = 5 + int(len(bot.targetPlayerObj.tiles) ** 0.5)
                logbook.info(f'altKillOffset {altKillOffset} because dont know enemy gen position for sure')
            with bot.perf_timer.begin_move_event(
                    f"ATTEMPTING TO FIND KILL ON ENEMY KING UNDISCOVERED SINCE WE CANNOT SAVE OURSELVES, TURNS {threat.turns - 1}:"):
                altKingKillPath = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    [bot.targetPlayerExpectedGeneralLocation],
                    12,
                    0.1,
                    threat.turns + 1,
                    outputDefenseCriticalTileSet,
                    searchingPlayer=bot.general.player,
                    dontEvacCities=False)

                if altKingKillPath is not None:
                    logbook.info(
                        f"   Did find a killpath on enemy gen / undiscovered {str(altKingKillPath)}")
                    wrpPath = None
                    if not altKingKillPath.tail.tile.isGeneral:
                        wrpPath = BotExplorationOps.get_optimal_exploration(bot, threat.turns, outputDefenseCriticalTileSet, maxTime=0.020, includeCities=False)
                        if wrpPath is not None:
                            for t in wrpPath.tileList:
                                if t in bot.targetPlayerExpectedGeneralLocation.adjacents:
                                    altKingKillPath = wrpPath
                                    bot.info(f'WRP KING KILL {wrpPath}')
                                    r, g, b = Colors.GOLD
                                    bot.viewInfo.color_path(PathColorer(
                                        wrpPath,
                                        r, g, b,
                                        255, 0
                                    ))
                                    break
                            if altKingKillPath != wrpPath:
                                logbook.info(f'wrpPath was {wrpPath}')

                    if (raceEnemyKingKillPath is None or (raceEnemyKingKillPath.length >= threat.turns and wrpPath is None)) and altKingKillPath.length + altKillOffset < threat.turns:
                        bot.info(f"{flags} altKingKillPath {str(altKingKillPath)} altKillOffset {altKillOffset}")
                        bot.viewInfo.color_path(PathColorer(altKingKillPath, 122, 97, 97, 255, 10, 200))
                        return BotPathingUtils.get_first_path_move(bot, altKingKillPath), savePath
                    elif wrpPath is not None:
                        logbook.info("   wrpPath already existing, will not use the above.")
                        bot.info(f"{flags} wrpPath {str(wrpPath)} altKillOffset {altKillOffset}")
                        bot.viewInfo.color_path(PathColorer(wrpPath, 152, 97, 97, 255, 10, 200))
                        return BotPathingUtils.get_first_path_move(bot, wrpPath), savePath
                    elif raceEnemyKingKillPath is not None:
                        logbook.info("   raceEnemyKingKillPath already existing, will not use the above.")
                        bot.info(f"{flags} raceEnemyKingKillPath {str(raceEnemyKingKillPath)} altKillOffset {altKillOffset}")
                        bot.viewInfo.color_path(PathColorer(raceEnemyKingKillPath, 152, 97, 97, 255, 10, 200))
                        return BotPathingUtils.get_first_path_move(bot, raceEnemyKingKillPath), savePath

            if altKingKillPath is not None:
                if raceEnemyKingKillPath is None or raceEnemyKingKillPath.length > threat.turns:
                    bot.info(
                        f"{flags} altKingKillPath (long {altKingKillPath.length} vs threat {threat.turns}) {str(altKingKillPath)}")
                    bot.viewInfo.color_path(PathColorer(altKingKillPath, 122, 97, 97, 255, 10, 200))
                    return BotPathingUtils.get_first_path_move(bot, altKingKillPath), savePath
                elif raceEnemyKingKillPath is not None:
                    logbook.info("   raceEnemyKingKillPath already existing, will not use the above.")
                    bot.info(
                        f"{flags} raceEnemyKingKillPath (long {altKingKillPath.length} vs threat {threat.turns}) {str(raceEnemyKingKillPath)}")
                    bot.viewInfo.color_path(PathColorer(raceEnemyKingKillPath, 152, 97, 97, 255, 10, 200))
                    return BotPathingUtils.get_first_path_move(bot, raceEnemyKingKillPath), savePath

        if len(movesToMakeAnyway) > 0:
            move = movesToMakeAnyway[-1]
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_intercept_visible_general_threat_before_stealth_hunt:
            # surface the fallback reason once, when the banked intercept is the actual defense move.
            if lastBankedIntercept is not None and move is lastBankedIntercept[0]:
                source_threat = lastBankedIntercept[1]
                bot.viewInfo.add_info_line(
                    f'DEF INT {source_threat.path.start.tile} {source_threat.path.start.tile.army}a/{source_threat.turns}t; no gather')
                intercept_option = lastBankedIntercept[2]
                if intercept_option is not None:
                    intensity = intercept_option.econValue / max(1, intercept_option.length)
                    bot.viewInfo.add_info_line(
                        f'DEF INT {intercept_option.econValue:.2f}e/{intercept_option.length}t ({intensity:.2f}e/t)')
            return move, None

        if len(realThreats) == 0:
            return None, None

        for threat in realThreats:
            if threat.path.tail.tile.isGeneral:
                if not bot.targetPlayerExpectedGeneralLocation.isGeneral:
                    explorePath = BotExplorationOps.get_optimal_exploration(bot, max(5, threat.turns))
                    if explorePath is not None:
                        bot.info(f'DEAD EXPLORE {str(explorePath)}')
                        return BotPathingUtils.get_first_path_move(bot, explorePath), explorePath
                else:
                    BotGatherOps.get_gather_to_target_tile(bot, bot.targetPlayerExpectedGeneralLocation, 1.0, threat.turns)

        return None, None

    @staticmethod
    def apply_threat_blocking_split_hint_to_move(bot: EklipZBot, move: Move | None) -> Move | None:
        """
        Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        Applies the ArmyInterceptor split-interception rule (see
        get_intercept_blocking_tiles_for_split_hinting / _get_intercept_plan_options) to any
        chosen move: when the move would drag a threat-blocking tile through one of its
        blocked_destinations, it abandons the garrison required against an inbound threat
        and the defense gather has to pull the whole stack back next turn - the oscillation
        that prevented recapturing the city. If the tile can keep >= amount_needed_to_block
        behind by sending only half (the same 'army // 2' test the interceptor uses), halve
        the move instead. If not, the move is suppressed when the source is the committed
        garrison of a previous split (draining it would repeat the oscillation) and left
        alone otherwise so the defense gather can pull it back as before.

        @param bot:
        @param move:
        @return:
        """
        # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
        # a committed WRP/stealth route step must move its head whole - halving it strands
        # half the stack on the old tile while the route marches on with a halved head, and
        # suppressing/redirecting it breaks the committed path outright.
        if (move is not None
                and bot.stealth_all_in is not None
                and bot.stealth_all_in.last_route_move is move):
            return move
        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # beeline: the army that split off a garrison has a job (the recapture/intercept
        # it was donated for) - if a pending city/contest option wants to continue it but
        # the decided move ignores it, the option's continuation takes priority over the
        # unrelated pick. When no option continues it (e.g. the city is still ours so no
        # recapture plan exists), the beeline computes the next hop straight toward the
        # recorded mission target. Otherwise the march stalls whenever expansion
        # economics pick something else (the live-game failure mode). It never overrides
        # committed-garrison moves though - repositioning a garrison along its block
        # corridor is defense business, not an unrelated pick.
        # prune committed-outbound tiles the army no longer holds (a hop onto an
        # enemy tile that lost the fight)
        for trackedTile in list(bot.block_split_outbound_tiles):
            if trackedTile.player != bot.general.player:
                bot.block_split_outbound_tiles.discard(trackedTile)
        # Tests/test_FFA.py (xWQU8BpAX): same pruning for committed garrison tiles -
        # once a held tile falls, leaving it in the set suppresses re-picks of a
        # tile we no longer own.
        for garrisonTile in list(bot.block_split_garrison_sources):
            if garrisonTile.player != bot.general.player:
                bot.block_split_garrison_sources.discard(garrisonTile)
        if bot.block_split_outbound_target is not None and (
                bot.block_split_outbound_target in bot.block_split_outbound_tiles
                or len(bot.block_split_outbound_tiles) == 0):
            # mission over - the committed army is either standing on the target or
            # gone entirely; release every tracked tile so leftover halves stop
            # shadowing unrelated picks (xWQU8BpAX t428-431: the army that arrived
            # at 26,21 stayed tracked and kept stealing picks for the beeline, then
            # got pulled back out by the cyclic gather while still 'committed')
            bot.block_split_outbound_target = None
            bot.block_split_outbound_tiles.clear()
            bot.block_split_outbound_trail.clear()

        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # a committed garrison marching into the split-off army's trail abandons the
        # block no matter what the checker says THIS turn - the trail is the direction
        # the block was split against. The checker flickers (it dropped every key for a
        # turn mid-defense), so the trail check stays live a couple turns past the
        # garrison's last blocking sighting rather than relying on blockInfo alone.
        # Rather than burning the turn outright the suppressed move is redirected to
        # the outbound's next hop when it has one.
        if (move is not None and not move.move_half
                and move.source in bot.block_split_garrison_sources
                and bot._map.turn - bot.block_split_garrison_last_turn.get(move.source, -99) <= 2
                and move.dest in bot.block_split_outbound_trail):
            blockInfo = bot.blocking_tile_info.get(move.source, None)
            if blockInfo is None or blockInfo.amount_needed_to_block > move.source.army // 2:
                redirectMove = BotDefense._get_block_split_beeline_or_option_move(bot)
                if redirectMove is not None:
                    logbook.info(
                        f'BLOCK-SPLIT holding committed garrison {str(move.source)}, redirecting suppressed '
                        f'trail move {str(move)} to {str(redirectMove)}')
                    move = redirectMove
                else:
                    # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
                    return BotDefense._suppressed_block_split_pick_fallback(
                        bot, move, f'holding committed garrison {str(move.source)}, trail move')

        if bot.block_split_outbound_tiles:
            if move is None or (move.source not in bot.block_split_outbound_tiles
                    and move.source not in bot.block_split_garrison_sources):
                beelineMove = BotDefense._get_block_split_beeline_or_option_move(bot)
                if beelineMove is not None:
                    logbook.info(
                        f'BLOCK-SPLIT beeline {str(beelineMove)} continuing committed outbound '
                        f'army, overriding unrelated pick {str(move)}')
                    move = beelineMove
            # advance committed-outbound tracking for whatever move is finally sent -
            # track the destination optimistically (a committed stack usually wins its
            # hop); if the enemy holds it next turn the prune above drops it
            if move is not None and move.source in bot.block_split_outbound_tiles:
                if move.dest in bot.block_split_garrison_sources or move.dest in bot.block_split_outbound_trail:
                    # Tests/test_FFA.py (xWQU8BpAX t421/t424): the outbound stepping
                    # back onto its committed garrison or its own trail un-does the
                    # split - redirect it at the mission when there is a clean next
                    # hop, otherwise hold it in place.
                    redirectMove = BotDefense._get_block_split_beeline_or_option_move(bot)
                    if (redirectMove is not None
                            and redirectMove.source not in bot.block_split_garrison_sources
                            and redirectMove.dest not in bot.block_split_garrison_sources
                            and redirectMove.dest not in bot.block_split_outbound_trail):
                        bot.viewInfo.add_info_line(
                            f'BLOCK-SPLIT redirect {str(move)} -> {str(redirectMove)}: outbound cannot step back onto garrison/trail')
                        bot.block_split_outbound_tiles.discard(redirectMove.source)
                        bot.block_split_outbound_tiles.add(redirectMove.dest)
                        bot.block_split_outbound_trail.add(redirectMove.dest)
                        move = redirectMove
                    else:
                        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
                        # (qIK4nU3c1 t492-537): when no clean continuation exists the
                        # committed split has become a CAGE - the live game suppressed
                        # 'Must def' 12,21 -> 13,21 every turn for 46 turns because
                        # 12,21's only non-mountain exits were the garrison (13,21)
                        # and a blocked destination (11,21). The re-merge/retreat
                        # rejoins the reserved force - releasing it is strictly better
                        # than a bare pass while the threat walks in.
                        bot.block_split_outbound_tiles.discard(move.source)
                        if move.dest in bot.block_split_garrison_sources:
                            # outbound is consumed by the merge; with no remaining
                            # outbound army the split is over - release the mission
                            if not bot.block_split_outbound_tiles:
                                bot.block_split_outbound_target = None
                                bot.block_split_outbound_trail.clear()
                        else:
                            # retreat along the trail: the stack is still the
                            # committed outbound, now standing one hop back
                            bot.block_split_outbound_tiles.add(move.dest)
                        bot.viewInfo.add_info_line(
                            f'BLOCK-SPLIT releasing {str(move)}: outbound has no clean continuation - '
                            f're-merging/retreating instead of passing')
                elif bot.block_split_outbound_target is not None and not move.move_half:
                    # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
                    # a pick that spends the committed outbound on a lateral/backward hop
                    # hijacks the split's mission - the EXP-intercept options pulled the
                    # recapture half west (8,8->7,8->6,8->6,9->5,9->5,8->4,8) chasing
                    # parked sentry threats while the mission target 12,10 fell. The
                    # mission's own continuation is definitionally on-mission (option
                    # moves deliberately detour); any OTHER pick is allowed only while
                    # it does not increase the stack's distance to the target.
                    missionMove = BotDefense._get_block_split_beeline_or_option_move(bot)
                    pickIsMission = (missionMove is not None
                            and missionMove.source == move.source and missionMove.dest == move.dest)
                    missionDistMatrix = bot._map.distance_mapper.get_tile_dist_matrix(bot.block_split_outbound_target)
                    offMission = (not pickIsMission
                            and missionDistMatrix.raw[move.dest.tile_index] > missionDistMatrix.raw[move.source.tile_index])
                    if offMission and (missionMove is not None
                            and missionMove.source not in bot.block_split_garrison_sources
                            and missionMove.dest not in bot.block_split_garrison_sources
                            and missionMove.dest not in bot.block_split_outbound_trail):
                        bot.viewInfo.add_info_line(
                            f'BLOCK-SPLIT redirect {str(move)} -> {str(missionMove)}: '
                            f'pick retreats committed outbound from mission {str(bot.block_split_outbound_target)}')
                        bot.block_split_outbound_tiles.discard(missionMove.source)
                        bot.block_split_outbound_tiles.add(missionMove.dest)
                        bot.block_split_outbound_trail.add(missionMove.dest)
                        move = missionMove
                    elif offMission:
                        # no clean mission hop - the pick still walks the
                        # committed stack backwards, which serves nobody
                        # (the 46-pass live-game cage, mirrored) - release it
                        # via the same fallback chain instead of passing.
                        move = BotDefense._suppressed_block_split_pick_fallback(
                            bot, move,
                            f'pick retreats committed outbound from mission {str(bot.block_split_outbound_target)}')
                    else:
                        bot.block_split_outbound_tiles.discard(move.source)
                        bot.block_split_outbound_tiles.add(move.dest)
                        bot.block_split_outbound_trail.add(move.dest)
                else:
                    bot.block_split_outbound_tiles.discard(move.source)
                    bot.block_split_outbound_tiles.add(move.dest)
                    bot.block_split_outbound_trail.add(move.dest)

        if move is None or move.move_half:
            return move
        # Tests/test_FFA.py (xWQU8BpAX t420): a move onto a city or a general is a
        # capture/reinforce whose required strength was already calculated by the
        # planner that chose it - halving it dooms the capture or strands the
        # merge. The synth turned 26,25->27,25 (a merge onto our OWN general for
        # the p0 kill threat) into 26,25 -z> 25,25 on a need-1 block.
        if move.dest.isCity or move.dest.isGeneral:
            return move

        # Tests/test_FFA.py::test_should_not_split_unsplit_rejoin_thrash_on_
        # defense_reserve (xWQU8BpAX t421-423) and
        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_
        # of_idling (qIK4nU3c1 t485-489): the shuttle signature does NOT depend
        # on whether danger analysis produced a threat block THIS turn - t423's
        # blocking_tile_info was empty (fastestThreat fell out of the window)
        # and the cyclic gather immediately re-issued the exact 27,25->27,24
        # move the funnel had just repositioned away from; the retake shuttle
        # danced 13,21<->13,20 between a blocking tile and a free tile. A pick
        # completing a reversal/repeat pair is dead work regardless: park the
        # stack via the fallback chain instead of ping-ponging.
        if BotRepetition.detect_repetition(bot, move):
            return BotDefense._suppressed_block_split_pick_fallback(
                bot, move, f'oscillation ({str(move)})', allowReposition=False)

        if not bot.blocking_tile_info:
            return move
        blockInfo = bot.blocking_tile_info.get(move.source, None)
        # Tests/test_FFA.py (xWQU8BpAX t420/t423/t426): a sub-threshold reservation
        # cannot justify splitting or holding a marching stack - the need-1/need-2
        # leaf blocks on 26,25/26,24/26,23 each manufactured real splits that then
        # had to be rejoined. Treat it as no block: planner's pick goes whole.
        if blockInfo is not None and blockInfo.amount_needed_to_block < MIN_BLOCK_RESERVE_ARMY:
            blockInfo = None

        # Tests/test_Defense.py::test_should_just_intercept_threat_instead_of_manufacturing_block_split
        # (_93HRcuf3 t237-242): a move off a blocking tile through a NON-blocked
        # destination is already safe under the reservation - the old synth branch
        # replaced such picks with a manufactured half-split through a BLOCKED
        # destination toward a mission the planner never chose (10,2 -z> 9,2 replaced
        # the selected 10,2->10,3->11,3 interception; 10,3 -z> 10,2 did it again two
        # turns later). Post-selection code must not invent a split the selecting
        # planner did not calculate: safe moves pass through here untouched, and
        # only genuinely unsafe picks (dest IN blocked_destinations, below) get
        # halved or suppressed.
        if blockInfo is None or move.dest not in blockInfo.blocked_destinations:
            return move
        # Tests/test_CityContestation.py::test_should_be_able_to_recapture_painfully_fine_city:
        # a zero/negative requirement (realThreatVal + tile.army <= 0) means the threat is
        # not lethal through this tile even with nothing held back - nothing needs to
        # remain, so halving the move would only stall the recapture army for no reason.
        if blockInfo.amount_needed_to_block <= 0:
            return move
        # Tests/test_FFA.py (xWQU8BpAX t373): a committed garrison's
        # blocked-destination moves are drains on the reservation it exists to
        # hold - never re-split them (the second 24,22 -> 24,21 half bled the
        # garrison further while the outbound halves just sat), suppress them.
        # Planner-calculated splits arrive with move_half already set and return
        # long before this point, so only oblivious whole-move picks land here.
        if move.source in bot.block_split_garrison_sources:
            # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
            # Tests/test_FFA.py (xWQU8BpAX t421-434): allowReposition=False - a
            # 'hold this garrison' veto that then moves the ENTIRE stack off the
            # tile is self-contradictory: the reservation dies and the cyclic
            # gather just refills and re-sends it (27,24->26,24 at t422/t427).
            # Park the held source and let the fallback scrounge a DIFFERENT army.
            return BotDefense._suppressed_block_split_pick_fallback(
                bot, move,
                f'holding committed garrison {str(move.source)} (needs {blockInfo.amount_needed_to_block}, {blockInfo})',
                allowReposition=False)
        if blockInfo.amount_needed_to_block > move.source.army // 2:
            logbook.info(
                f'BLOCK-SPLIT denied, cannot hold {blockInfo.amount_needed_to_block} by halving '
                f'{move.source.army} on {str(move.source)} for {str(move)} ({blockInfo})')
            return move
        # Tests/test_FFA.py (xWQU8BpAX t368/t373): the split only exists to serve a
        # pending mission (the contested/capture city, the threat's target, or the
        # interception's own target tile). With NO mission the half it sends off
        # has nothing to do - it is an orphan that wanders and rejoins (24,22's
        # 'outbound target None' halves). Holding the tile is strictly better:
        # suppress the oblivious pick and commit the source as a garrison so every
        # subsequent planner skips it via defenseCriticalTileSet.
        missionTarget = BotDefense._detect_block_split_mission_target(bot, move)
        if missionTarget is None:
            # a committed interception is itself a mission - the intercepted enemy
            # army tile is what the stack is marching on
            selectedOption = bot.expansion_plan.selected_option if bot.expansion_plan is not None else None
            if isinstance(selectedOption, InterceptionOptionInfo):
                optionMove = selectedOption.get_first_move()
                if (optionMove is not None and optionMove.source == move.source and optionMove.dest == move.dest
                        and selectedOption.intercept is not None):
                    missionTarget = selectedOption.intercept.target_tile
        if missionTarget is None:
            # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
            # commit the source as a garrison only when the fallback keeps the
            # stack home (a scrounge from another tile); a reposition already
            # moved the stack and a release drains it - committing either way
            # would leave a zombie claim on a tile the army no longer holds.
            substituteMove = BotDefense._suppressed_block_split_pick_fallback(
                bot, move,
                f'holding {str(move.source)} (needs {blockInfo.amount_needed_to_block}, {blockInfo}) - no mission justifies a split',
                allowReposition=False)
            if substituteMove is not move and substituteMove is not None and substituteMove.source != move.source:
                bot.block_split_garrison_sources.add(move.source)
                bot.block_split_garrison_last_turn[move.source] = bot._map.turn
            return substituteMove
        # Tests/test_CityGather.py::test_should_not_split_city_gather_army_to_block_nonlethal_threat:
        # the reserve should only constrain the decided move when there is no other save
        # path if the threat turns out real - when the threatened tile(s) still survive
        # without this stack the reserve is advisory, so send the move whole instead of
        # stranding an over-strength garrison while the outbound half fails its mission.
        otherSavePath = BotDefense._block_split_has_other_save_path(bot, move, blockInfo)
        if otherSavePath is not None:
            logbook.info(
                f'BLOCK-SPLIT skipped, other save path exists ({otherSavePath}): {str(move)} whole instead of halving for {blockInfo}')
            return move
        # ...and when the reserve IS load-bearing, don't split into a capture the
        # outbound half can't finish - the city simply cannot be taken this turn and
        # the stack has to hold instead of sending a doomed under-strength attack.
        if BotDefense._block_split_dooms_city_capture(bot, move):
            # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
            return BotDefense._suppressed_block_split_pick_fallback(
                bot, move,
                f'split of {move.source.army} cannot complete the pending city capture and no other save path exists ({blockInfo})')
        move.move_half = True
        move.army_moved = (move.source.army - 1) // 2
        # record the committed garrison so future planning cannot source it again and future
        # denied moves from it are suppressed rather than allowed to drain the block; and
        # record where the split-off army landed so its continuation gets beeline priority.
        bot.block_split_garrison_sources.add(move.source)
        bot.block_split_garrison_last_turn[move.source] = bot._map.turn
        bot.block_split_outbound_tiles.add(move.dest)
        bot.block_split_outbound_trail.add(move.dest)
        if bot.block_split_outbound_target is None:
            bot.block_split_outbound_target = missionTarget
        logbook.info(
            f'BLOCK-SPLIT {str(move)}: leaving >= {blockInfo.amount_needed_to_block} '
            f'behind on {str(move.source)} to hold block ({blockInfo}), outbound target {str(bot.block_split_outbound_target)}')
        return move

    @staticmethod
    def _block_split_has_other_save_path(bot: EklipZBot, move: Move, blockInfo: ThreatBlockInfo) -> str | None:
        """
        Tests/test_CityGather.py::test_should_not_split_city_gather_army_to_block_nonlethal_threat:
        Whether every live threat's target can still survive the threat WITHOUT
        move.source's stack - i.e. another save path exists if the threat turned out
        real. Counts the target's own army plus its production growth by the threat's
        arrival turn and every other friendly tile's movable army that can reach the
        target through friendly territory in time; the moving stack itself is excluded
        (pretend it is gone - conservative).

        @param bot: The bot
        @param move: The decided move that wants to leave a threat-blocked tile
        @param blockInfo: The block the move's source is under; its recorded `threats`
            are evaluated in addition to the live threat sets, because a reserve is only
            load-bearing w.r.t. the threats that created it (the filtered 'we care
            about' set can miss the exact threat this block answers).
        @return: A short reason string when no live threat needs this tile's reserve to
            survive it (release the block, send the move whole); None when the reserve
            is load-bearing for at least one threat (apply the split rules).
        """
        threats: typing.Set[ThreatObj] = set()
        if bot.threats_we_care_about_by_tile is not None:
            for threatList in bot.threats_we_care_about_by_tile.values():
                threats.update(threatList)
        if bot.dangerAnalyzer.fastestThreat is not None:
            threats.add(bot.dangerAnalyzer.fastestThreat)
        if bot.dangerAnalyzer.fastestCityThreat is not None:
            threats.add(bot.dangerAnalyzer.fastestCityThreat)
        threats.update(blockInfo.threats)
        if not threats:
            return None
        # Tests/test_CityContestation.py::test_should_be_able_to_recapture_painfully_fine_city:
        # an interception option's first move IS the defense - the stack is marching to
        # fight the threat, so halving it just sends an under-strength interception while
        # the 'reserve' sits a tile behind contributing nothing (8,12 -> 9,12 toward the
        # 9,9 fight got halved, dooming the intercept). The intercept only counts as a
        # save path for threats whose SOURCE it attacks though - matching an option's
        # first move against a DIFFERENT threat's block still needs the reserve
        # (7,4 -> 8,4 intercepted 8,8 while its own block served the threat through 7,4).
        interceptTarget: Tile | None = None
        interceptedThreats: typing.Set[ThreatObj] = set()
        selectedOption = bot.expansion_plan.selected_option
        if isinstance(selectedOption, InterceptionOptionInfo):
            optionMove = selectedOption.get_first_move()
            if (optionMove is not None and optionMove.source == move.source and optionMove.dest == move.dest
                    and selectedOption.intercept is not None):
                interceptTarget = selectedOption.intercept.target_tile
                # the interception was modeled as the answer to exactly these threats
                # (ArmyInterception.threats) - for them the move IS the defense, so
                # halving it just weakens the intercept (8,12 -> 9,12 into the 9,9/8,10
                # fight). A threat NOT in this set (the on-path 7,4 block's threat)
                # still needs its reserve evaluated below.
                interceptedThreats.update(selectedOption.intercept.threats)
        missionTarget = BotDefense._detect_block_split_mission_target(bot, move)
        if missionTarget is None:
            # a committed interception is itself a mission - the intercepted enemy army
            # tile is what the stack is marching on.
            missionTarget = interceptTarget
        if missionTarget is None or (not missionTarget.isCity and missionTarget.army <= 1):
            # Tests/test_Defense.py::test_should_not_loop_defense_gather_just_capture_city:
            # only release the block for moves with a committed capture/fight mission.
            # Releasing a directionless positioning move (e.g. a proactive flank-vision
            # shuffle) re-opens the forward-plan <-> defense-gather ping-pong the block
            # exists to stop - the garrison/split machinery is exactly what prevents it.
            return None
        survivableTails: list[str] = []
        for threat in threats:
            if threat.path is None or threat.path.tail is None:
                continue
            tailTile = threat.path.tail.tile
            if not bot._map.is_tile_on_team_with(tailTile, bot.general.player):
                continue
            # Tests/test_CityContestation.py::test_should_be_able_to_recapture_painfully_fine_city:
            # the move's mission is to capture the threat's own SOURCE tile (e.g.
            # recapturing enemy-held city 9,9 which IS where this threat's army sits) -
            # taking it kills the attacker outright, so the whole stack going there IS
            # the save path. Tail/mid-path targets do NOT count: standing on the
            # threatened tile is exactly what the reserve is for, and surplus-only splits
            # still accomplish tail defense plus the mission (7,4 -z> 8,4 toward 12,10 in
            # test_should_split_army_to_recapture_city_and_still_block_threat).
            if threat in interceptedThreats:
                survivableTails.append(f'{str(tailTile)} via interception {str(interceptTarget)}')
                continue
            if (missionTarget is not None and missionTarget == threat.path.start.tile) \
                    or (interceptTarget is not None and interceptTarget == threat.path.start.tile):
                survivableTails.append(f'{str(tailTile)} via source-kill {str(missionTarget)}')
                continue
            turns = max(0, threat.turns)
            if tailTile.isGeneral or tailTile.isCity:
                growth = turns // 2
            else:
                growth = turns // 50
            defensePool = SearchUtils.Counter(0)
            defensePool.add(tailTile.army + growth)

            def countDefender(tile: Tile) -> bool:
                if tile.player != tailTile.player:
                    return True  # defenders must reach through friendly territory
                if tile != move.source and tile != tailTile and tile not in threat.path.tileSet:
                    defensePool.add(tile.army - 1)
                return False

            SearchUtils.breadth_first_foreach(bot._map, [tailTile], turns, countDefender, noLog=True)
            if defensePool.value < threat.threatValue:
                logbook.info(
                    f'BLOCK-SPLIT no other save path: {str(tailTile)} cannot survive {threat} '
                    f'without {str(move.source)} (pool {defensePool.value} < needed {threat.threatValue}), '
                    f'threatSrc {str(threat.path.start.tile)}, mission {str(missionTarget)}, intercept {str(interceptTarget)}')
                return None
            survivableTails.append(str(tailTile))
        if not survivableTails:
            return None
        return f'tails survivable without stack: {"|".join(survivableTails)}'

    @staticmethod
    def _block_split_dooms_city_capture(bot: EklipZBot, move: Move) -> bool:
        """
        Tests/test_CityGather.py::test_should_not_split_city_gather_army_to_block_nonlethal_threat:
        Whether halving move.source's stack leaves the pending plan that produced this
        move unable to complete - e.g. a city capture gather whose delivered army drops
        at/below the target's army. Only fires for moves that ARE a pending city
        option's first move; other moves are assumed still viable at half strength.

        @param bot: The bot
        @param move: The decided move about to be halved
        @return: True when the halved force can no longer take the pending city target
        """
        for option in (bot.contest_city_plan_option, bot.city_capture_plan_option, bot.quick_kill_city_plan_option):
            if option is None:
                continue
            optionMove = option.get_first_move()
            if optionMove is None or optionMove.source != move.source or optionMove.dest != move.dest:
                continue
            if isinstance(option, Gather.GatherCapturePlan):
                target = option.gather_target
                if target is None or not target.isCity:
                    return False
                # halving retains (army-1) - (army-1)//2 of this source's delivery
                retained = (move.source.army - 1) - (move.source.army - 1) // 2
                deliveredAfterSplit = option.gathered_army - retained
                return deliveredAfterSplit <= target.army
            if option.tail is not None and option.tail.tile is not None and option.tail.tile.isCity:
                # non-gather path options deliver only this move's halved stack at the target
                return (move.source.army - 1) // 2 <= option.tail.tile.army
            return False
        return False

    @staticmethod
    def _detect_block_split_mission_target(bot: EklipZBot, splitMove: Move, defensiveOnly: bool = False) -> Tile | None:
        """
        Which target the committed outbound army is marching on: whichever pending
        city/contest/quick-kill option produced the just-split move supplies it;
        otherwise fall back to the fastest incoming city threat's target (the city the
        inbound column is taking) - that is the city the split exists to save.
        defensiveOnly restricts the result to inbound threats against our own cities -
        used by the synth path, which must never manufacture an offensive mission out
        of a defensive block (a capture option on an enemy city is not a reason to
        split a garrison that a threat pins).
        """
        if not defensiveOnly:
            for option in (bot.contest_city_plan_option, bot.city_capture_plan_option, bot.quick_kill_city_plan_option):
                if option is None:
                    continue
                optionMove = option.get_first_move()
                if optionMove is not None and optionMove.source == splitMove.source and optionMove.dest == splitMove.dest:
                    if isinstance(option, Gather.GatherCapturePlan):
                        return option.gather_target
                    if option.tail is not None:
                        return option.tail.tile
        if bot.dangerAnalyzer.fastestCityThreat is not None and bot.dangerAnalyzer.fastestCityThreat.path.tail is not None:
            threatTarget = bot.dangerAnalyzer.fastestCityThreat.path.tail.tile
            if threatTarget.isCity and threatTarget.player == bot.general.player:
                # Tests/test_Defense.py::test_should_intercept_51_plus_42_at_the_target_city_not_defend_2_11:
                # when the blocking tile sits on this threat's own path, the block IS
                # the defense for that mission - splitting surplus toward the
                # threatened city is redundant (the feint at 2,11 pulling half the
                # 3,5-intercept stack away) - there is no separate mission to march on.
                if not defensiveOnly or splitMove.source not in bot.dangerAnalyzer.fastestCityThreat.path.tileSet:
                    return threatTarget
        return None

    @staticmethod
    def _get_block_split_beeline_or_option_move(bot: EklipZBot) -> Move | None:
        """
        The committed split-off army's next move: prefer a pending city/contest/quick-kill
        option whose first move already sources the outbound army; otherwise compute the
        next distance-field hop straight at the recorded mission target.
        """
        for beelineOption in (bot.contest_city_plan_option, bot.city_capture_plan_option, bot.quick_kill_city_plan_option):
            if beelineOption is None:
                continue
            optionMove = beelineOption.get_first_move()
            # Tests/test_FFA.py (xWQU8BpAX t424): a pending plan option can drag the
            # outbound straight back onto its garrison (27,24 -> 26,24 walked back
            # onto the split's held tile), bypassing the distance-walk's
            # garrison/trail penalty - exclude those hops here too.
            if (optionMove is not None
                    and optionMove.source in bot.block_split_outbound_tiles
                    and optionMove.dest not in bot.block_split_garrison_sources
                    and optionMove.dest not in bot.block_split_outbound_trail
                    and not BotRepetition.detect_repetition(bot, optionMove)):
                return optionMove
        return BotDefense._get_block_split_beeline_move(bot)

    @staticmethod
    def _get_block_split_beeline_move(bot: EklipZBot) -> Move | None:
        """
        Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        Next hop for the committed split-off army when no pending plan option wants to
        continue it: distance-mapper field walk toward the recorded mission target from
        the strongest committed outbound tile - one step strictly decreasing distance.
        Keeps the recapture march moving every turn instead of stalling whenever
        expansion economics pick an unrelated move.
        """
        target = bot.block_split_outbound_target
        if target is None:
            return None
        distMatrix = bot._map.distance_mapper.get_tile_dist_matrix(target)
        bestOutbound: Tile | None = None
        for outboundTile in bot.block_split_outbound_tiles:
            if (outboundTile.player == bot.general.player
                    and outboundTile.army > 1
                    and (bestOutbound is None or outboundTile.army > bestOutbound.army)):
                bestOutbound = outboundTile
        if bestOutbound is None:
            return None
        outboundDist = distMatrix.raw[bestOutbound.tile_index]
        bestDest: Tile | None = None
        bestDestScore = 0
        for dest in bestOutbound.movable:
            if dest.isObstacle:
                continue
            destDist = distMatrix.raw[dest.tile_index]
            if destDist >= outboundDist:
                continue
            # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
            # the committed stack must arrive HEAVY enough to win - marching the
            # geometrically-shortest line through enemy tiles bleeds ~2 army per hop
            # (one left behind + the capture cost) and the recapture arrives a couple
            # army short. Prefer our own tiles (the move merges their army in) and
            # cheap neutrals over enemy captures, accepting up to about one extra hop
            # of detour; dist-0 is always taken so the final attack is never delayed.
            # Tiles already in the march's trail or holding a committed garrison are
            # effectively off-limits: stepping back into them un-does the split and
            # recreates the oscillation (test_shouldnt_try_to_defend_city_and_then_
            # die_lmao beelined the outbound straight back onto its garrison).
            if destDist == 0:
                score = -1
            else:
                score = destDist * 3 + (0 if dest.player == bot.general.player else 2 + min(dest.army, 4))
                if dest in bot.block_split_outbound_trail or dest in bot.block_split_garrison_sources:
                    score += 1000
            if bestDest is None or score < bestDestScore:
                bestDest = dest
                bestDestScore = score
        if bestDest is None:
            return None
        return Move(bestOutbound, bestDest)

    @staticmethod
    def _suppressed_block_split_pick_fallback(
            bot: EklipZBot, move: Move, reason: str, allowReposition: bool = True) -> Move | None:
        """
        Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
        (qIK4nU3c1 t492-537): a post-selection veto must never hand back a bare None -
        the caller writes the result straight to last_move, so returning None burns the
        whole turn (the live game passed 46 consecutive turns while an 80a stack walked
        to the general). Every suppression lands here instead, and resolves in order:

        1. the committed outbound army's next clean hop (the split's mission still
           advances instead of whatever unrelated pick triggered the veto);
        2. a whole-move reposition of the SAME stack through a destination the block
           checker does not list as block-abandoning (keeps the threat corridor
           covered while letting the stack act) - skipped for oscillation
           suppressions, where the point is to PARK the shuttling stack;
        3. for non-defense picks only, a scrounged legal move from an unreserved tile
           (the reservation holds AND the bot still does something useful);
        4. release: the picked move goes through whole and the commitments it
           violates are dropped, because a reservation no planner can route around
           is a cage, not a defense.
        """
        redirectMove = BotDefense._get_block_split_beeline_or_option_move(bot)
        if (redirectMove is not None
                and redirectMove.source not in bot.block_split_garrison_sources
                and redirectMove.dest not in bot.block_split_garrison_sources
                and redirectMove.dest not in bot.block_split_outbound_trail):
            bot.viewInfo.add_info_line(
                f'BLOCK-SPLIT suppressed {str(move)} ({reason}) -> redirecting to committed outbound {str(redirectMove)}')
            return redirectMove
        sourceBlockInfo = bot.blocking_tile_info.get(move.source, None)
        distToPick = bot._map.distance_mapper.get_tile_dist_matrix(move.dest)
        bestReposition: Tile | None = None
        bestRepositionDist = 0
        if allowReposition:
            for dest in move.source.movable:
                if dest.isObstacle or dest.isMountain or dest == move.dest:
                    continue
                if dest in bot.block_split_garrison_sources or dest in bot.block_split_outbound_trail:
                    continue
                if sourceBlockInfo is not None and dest in sourceBlockInfo.blocked_destinations:
                    continue
                destDist = distToPick.raw[dest.tile_index]
                if bestReposition is None or destDist < bestRepositionDist:
                    bestReposition = dest
                    bestRepositionDist = destDist
            if bestReposition is not None:
                repositionMove = Move(move.source, bestReposition)
                bot.viewInfo.add_info_line(
                    f'BLOCK-SPLIT suppressed {str(move)} ({reason}) -> repositioning {str(repositionMove)} (block-preserving exit)')
                return repositionMove
        # a scrounge keeps the reservation intact AND keeps the bot acting on a turn
        # the suppressed pick would otherwise have wasted entirely
        reservedTiles: typing.Set[Tile] = set()
        reservedTiles.update(bot.block_split_garrison_sources)
        reservedTiles.update(bot.block_split_outbound_tiles)
        reservedTiles.update(bot.block_split_outbound_trail)
        reservedTiles.update(bot.blocking_tile_info.keys())
        enemyTarget = bot.targetPlayerExpectedGeneralLocation
        enemyDistMatrix = None
        if enemyTarget is not None:
            enemyDistMatrix = bot._map.distance_mapper.get_tile_dist_matrix(enemyTarget)
        rejectedBackwardScrounges: typing.List[str] = []
        for tile in sorted(bot.player.tiles, key=lambda t: -t.army):
            # city/general garrisons are strategic anchors, not turn-filler - the
            # city-safety machinery owns hold/evacuate decisions (it was mid-evaluation
            # of "MUST CONTEST ENEMY CITY 13,17" when the scrounge marched that garrison
            # off the city at t488-490). Spending a holdable garrison to fill a turn
            # silently overrules that judgment.
            if tile.army <= 1 or tile in reservedTiles or tile.isCity or tile.isGeneral:
                continue
            # Tests/test_Defense.py::DefenseTests.test_should_not_scrounge_horrible_block_split_move
            # Friendly-to-friendly filler is not inherently useful. HmZ2Z-2sx t573 moved the
            # 15-army frontier tile 9,2 sideways/back into the 1 at 10,2 purely because it was
            # the first friendly movable tile, abandoning three neutral capture outlets and
            # stripping the attack corridor. A scrounge may consolidate only when that friendly
            # destination is geometric forward progress toward the target enemy; otherwise the
            # reservation-release fallback is less harmful than manufacturing move-negative work.
            sourceEnemyDist = 1000000
            if enemyDistMatrix is not None:
                sourceEnemyDist = enemyDistMatrix.raw[tile.tile_index]
            friendlyDest: Tile | None = None
            friendlyDestDist = 1000000
            rejectedFriendlyDest: Tile | None = None
            for dest in tile.movable:
                if dest.isObstacle or dest.isMountain or dest in reservedTiles:
                    continue
                if dest.player == bot.general.player:
                    if enemyDistMatrix is not None:
                        destEnemyDist = enemyDistMatrix.raw[dest.tile_index]
                        if destEnemyDist < sourceEnemyDist and destEnemyDist < friendlyDestDist:
                            friendlyDest = dest
                            friendlyDestDist = destEnemyDist
                        elif rejectedFriendlyDest is None:
                            rejectedFriendlyDest = dest
                    elif rejectedFriendlyDest is None:
                        rejectedFriendlyDest = dest
                    continue
                if dest.army < tile.army - 1:
                    scroungeMove = Move(tile, dest)
                    # Tests/test_FFA.py::test_should_not_split_unsplit_rejoin_thrash_on_
                    # defense_reserve (xWQU8BpAX t425+): the cyclic gather re-picks the
                    # same held garrison every turn, so turn-filler scrounges walked a
                    # deterministic 6-tile ring (29,22->28,22->...->29,21 every 6 turns).
                    # A filler hop sent even ONCE before is waste - reject with a
                    # window wide enough to catch the ring, not the default (4,2).
                    if not BotRepetition.detect_repetition(bot, scroungeMove, 8, 1):
                        bot.viewInfo.add_info_line(
                            f'BLOCK-SPLIT suppressed {str(move)} ({reason}) -> scrounging {str(scroungeMove)} '
                            f'so the turn is not wasted holding the reservation')
                        return scroungeMove
            if friendlyDest is not None:
                scroungeMove = Move(tile, friendlyDest)
                if not BotRepetition.detect_repetition(bot, scroungeMove, 8, 1):
                    bot.viewInfo.add_info_line(
                        f'BLOCK-SPLIT suppressed {str(move)} ({reason}) -> scrounging {str(scroungeMove)} '
                        f'so the turn is not wasted holding the reservation')
                    return scroungeMove
            elif rejectedFriendlyDest is not None:
                rejectedBackwardScrounges.append(str(Move(tile, rejectedFriendlyDest)))
        if len(rejectedBackwardScrounges) > 0:
            examples = ', '.join(rejectedBackwardScrounges[:3])
            bot.viewInfo.add_info_line(
                f'BLOCK-SPLIT scrounge rejected {len(rejectedBackwardScrounges)} backward friendly filler hop(s) '
                f'({examples}) - no forward progress toward enemy target')
        bot.block_split_garrison_sources.discard(move.source)
        bot.block_split_garrison_last_turn.pop(move.source, None)
        bot.block_split_outbound_tiles.discard(move.source)
        bot.block_split_outbound_trail.discard(move.source)
        if not bot.block_split_outbound_tiles:
            bot.block_split_outbound_target = None
            bot.block_split_outbound_trail.clear()
        bot.viewInfo.add_info_line(
            f'BLOCK-SPLIT suppressed {str(move)} ({reason}) -> releasing pick: reservation is a cage, no legal substitute')
        return move

    @staticmethod
    def _get_conflicting_plan_option_value_per_turn(bot: EklipZBot, interceptPathTiles: typing.Set[Tile], includeExpansionPlan: bool = False) -> float:
        """
        Best econValue/length among pending plan options that share tiles with the given
        intercept path -- i.e. plans the intercept would cannibalize by moving that army. These
        are the options that compete with the intercept in the normal option comparison (see
        BotExpansionOps.addlOptions: opt ntCity / enCity / quickKillCity vs opt int). The
        intercept early-return in get_defense_moves uses this to avoid preempting a better
        pending plan with a barely-threshold intercept.
        """
        bestVt = 0.0
        for planOption in (bot.city_capture_plan_option, bot.contest_city_plan_option, bot.quick_kill_city_plan_option):
            if planOption is not None and len(planOption.tileSet.intersection(interceptPathTiles)) > 0:
                bestVt = max(bestVt, planOption.econValue / max(planOption.length, 1))

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
        # only same-turn expansion options are valid competitors; intercept options inside the
        # expansion plan are excluded because they are the defense option being compared, not
        # ordinary expansion value that should defer it.
        if includeExpansionPlan and bot.expansion_plan is not None and bot.expansion_plan.calculated_turn == bot._map.turn:
            for opt in bot.expansion_plan.all_paths:
                if (opt is not None
                        and not isinstance(opt, InterceptionOptionInfo)
                        and opt.length > 0
                        and len(opt.tileSet.intersection(interceptPathTiles)) > 0):
                    bestVt = max(bestVt, opt.econValue / opt.length)
        return bestVt

    @staticmethod
    def build_intercept_plans(bot: EklipZBot, negTiles: typing.Set[Tile] | None = None) -> typing.Dict[Tile, typing.Any]:
        interceptions: typing.Dict[Tile, typing.Any] = {}

        bot.blocking_tile_info: typing.Dict[Tile, ThreatBlockInfo] = {}

        with bot.perf_timer.begin_move_event('INTERCEPTIONS (will be overridden below)') as interceptionsEvent:
            with bot.perf_timer.begin_move_event('dangerAnalyzer.get_threats_grouped_by_tile'):
                threatsByTile = bot.dangerAnalyzer.get_threats_grouped_by_tile(
                    bot.armyTracker.armies,
                    includePotentialThreat=True,
                    includeVisionThreat=False,
                    alwaysIncludeArmy=bot.targetingArmy,
                    includeArmiesWithThreats=True,
                    alwaysIncludeRecentlyMoved=True)

            threatsSorted = sorted(threatsByTile.items(), key=lambda tuple: (
                SearchUtils.any_where(tuple[1], lambda t: t.threatType == ThreatType.Kill),
                bot.get_army_at(tuple[0]).last_seen_turn if not tuple[0].visible else 100000,
                bot.get_army_at(tuple[0]).last_moved_turn,
                tuple[0].army
            ), reverse=True)

            threatsWeCareAbout = []
            threatsWeCareAboutByTile = {}
            bot.threats_we_care_about_by_tile = threatsWeCareAboutByTile

            limit = 4
            timeCut = 0.035
            if bot.is_lag_massive_map:
                timeCut = 0.02
                limit = 2

            skippedIntercepts = []
            start = time.perf_counter()
            isFfa = BotTargeting.is_ffa_situation(bot)

            with bot.perf_timer.begin_move_event(f'INT Ensure analysis\''):
                for tile, threats in threatsSorted:
                    if len(threats) == 0:
                        continue

                    threatArmy = bot.get_army_at(tile)

                    threatPlayer = threats[0].threatPlayer
                    if isFfa and bot._map.players[threatPlayer].aggression_factor < 200 and threatPlayer != bot.targetPlayer and not tile.visible:
                        skippedIntercepts.append(tile)
                        continue

                    if isFfa and bot._map.players[threatPlayer].aggression_factor < 50 and not tile.visible:
                        skippedIntercepts.append(tile)
                        continue

                    # UnitTests/test_ArmyInterceptionUnit.py::test_should_not_take_literal_lifetimes_to_load_intercepts
                    # (and _do_infinite_intercepts_costing_tons_of_time): shortest_path_to_target_player is
                    # None when the target player is unreachable this turn; treat every threat as
                    # relatively close (infinite target distance) so the staleness prunes below just
                    # don't apply - inclusion stays bounded by limit/timeCut instead of crashing.
                    targetPathLen = bot.shortest_path_to_target_player.length if bot.shortest_path_to_target_player is not None else 1000000
                    isCloseThreat = threats[0].turns <= targetPathLen / 4 and bot.board_analysis.intergeneral_analysis.aMap.raw[tile.tile_index] < targetPathLen / 2

                    if isFfa and threatArmy.last_seen_turn < bot._map.turn - 4 and not isCloseThreat:
                        skippedIntercepts.append(tile)
                        continue

                    if bot._map.turn - threatArmy.last_seen_turn > max(1.0, targetPathLen / 5) and not isCloseThreat:
                        skippedIntercepts.append(tile)
                        continue

                    if not bot._map.is_player_on_team_with(threats[0].threatPlayer, bot.targetPlayer) and bot.targetPlayer != -1 and not bot.territories.is_tile_in_friendly_territory(tile):
                        skippedIntercepts.append(tile)
                        continue

                    if len(threatsWeCareAbout) >= limit:
                        skippedIntercepts.append(tile)
                        continue
                    if time.perf_counter() - start > timeCut:
                        bot.info(f'  INTERCEPT BREAKING EARLY AFTER {time.perf_counter() - start:.4f}s BUILDING ANALYSIS\'')
                        break

                    threatsIncluded = []

                    with bot.perf_timer.begin_move_event(f'INT @{str(tile)} Ensure threat army analysis (will get overridden') as moveEvent:
                        num = 0
                        for threat in threats:
                            if threat.turns > 14 and time.perf_counter() - start > 0.02:
                                bot.info(f'  time constraints skipping threat {threat}')
                                continue

                            if threat.turns > 40:
                                bot.info(f'  massive length skipping threat {threat}')
                                continue

                            threatsIncluded.append(threat)
                            # Tests/test_Defense.py::DefenseTests.test_should_immediately_set_up_interception_instead_of_gathering_backwards
                            # (turn 421) and Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_predict_fog_army_before_visible_path_endpoint
                            # (turn 424 collapse): ensure_threat_army_analysis returns True only when it BUILT a new
                            # analysis; threats that already carry armyAnalysis (e.g. DangerAnalyzer's preset Kill
                            # threats) return False, so counting only new builds logged "Analysis (0 threats)" and
                            # dropped tiles whose threats were all cached-but-valid. The call is still required for
                            # its side effect (building missing analyses); num now counts included threats.
                            # The new ArmyInterceptor engine does not need the legacy ArmyAnalyzer for pure
                            # Econ threats (it burned ~15ms of the INT budget on t708); general/city tails and
                            # every non-Econ threat still get theirs eagerly. Consumers that do read
                            # threat.armyAnalysis lazily ensure it themselves.
                            if (threat.threatType != ThreatType.Econ
                                    or threat.path.tail.tile.isGeneral
                                    or threat.path.tail.tile.isCity):
                                bot.army_interceptor.ensure_threat_army_analysis(threat)
                            num += 1
                        moveEvent.event_name = f'INT @{str(tile)} Analysis ({num} threats)'
                    if num > 0:
                        threatsWeCareAbout.append((tile, threatsIncluded))
                        threatsWeCareAboutByTile[tile] = threatsIncluded

            for tile, threats in threatsWeCareAbout:
                if len(threats) == 0:
                    continue

                pinnedBlockers = getattr(bot, 'offense_pinned_blockers', None)
                if pinnedBlockers and tile in pinnedBlockers:
                    threats = [t for t in threats if t.path.tail.tile != bot.general]
                    if len(threats) == 0:
                        continue
                    threatsWeCareAboutByTile[tile] = threats

                if not bot._map.is_player_on_team_with(threats[0].threatPlayer, bot.targetPlayer) and bot.targetPlayer != -1 and not bot.territories.is_tile_in_friendly_territory(tile):
                    continue
                isDeathThreat = False

                with bot.perf_timer.begin_move_event(f'INT @{str(tile)} Tile Block'):
                    blockingTiles = bot.army_interceptor.get_intercept_blocking_tiles_for_split_hinting(tile, threatsWeCareAboutByTile, negTiles)
                    # Tests/test_OffenseAnalyzer.py::test_should_abuse_loop_against_wait_dive_and_defend
                    # Do not pin the forcing stack against a blocker it already
                    # outraces. Retain reservations for other stacks and threats.
                    evasionSources = bot.offense_evasion_sources_by_blocker.get(tile, ())
                    for source in evasionSources:
                        block = blockingTiles.get(source)
                        if block is not None and all(covered.path.start.tile == tile for covered in block.threats):
                            del blockingTiles[source]

                    if len(blockingTiles) > 0:
                        bot.viewInfo.add_info_line(f'for threat {str(tile)}..{"|".join(str(t.path.tail.tile) for t in threats)}, blocking tiles were {"  ".join(str(v) for v in sorted(blockingTiles.values(), key=lambda v: v.tile.army))}')
                        # Intercept split-hint blocking tiles render yellow on the key tile's side of each blocked border.
                        for splitHintBlock in blockingTiles.values():
                            for blockedDest in splitHintBlock.blocked_destinations:
                                bot.viewInfo.add_border_gradient(splitHintBlock.tile, blockedDest,  (90, 120, 40), None)

                    if SearchUtils.any_where(threats, lambda t: t.threatType == ThreatType.Kill and t.path.tail.tile.isGeneral and t.threatValue > 0):
                        isDeathThreat = True
                        bot.blocking_tile_info = blockingTiles

                    blocks = blockingTiles
                    if blocks is None:
                        blocks = bot.blocking_tile_info
                    elif blocks != bot.blocking_tile_info:
                        for t, values in bot.blocking_tile_info.items():
                            existing = blocks.get(t, None)
                            if not existing:
                                blocks[t] = values
                            else:
                                for blockedDest in values.blocked_destinations:
                                    existing.add_blocked_destination(blockedDest)
                    if not isDeathThreat:
                        if blocks is None:
                            blocks = {}
                        for t in bot.cityAnalyzer.owned_contested_cities:
                            if t in blocks:
                                continue
                            # TODO allow splitting and leaving half if we think we can still hold with half maybe...?
                            contestedCityBlock = ThreatBlockInfo(t, amount_needed_to_block=t.army)
                            for m in t.movable:
                                # Contested-city intercept blocks render dark orange on the key tile's side of each blocked border.
                                contestedCityBlock.add_blocked_destination(m)
                                bot.viewInfo.add_border_gradient(contestedCityBlock.tile, m, (120, 60, 10), None)
                            blocks[t] = contestedCityBlock

                with bot.perf_timer.begin_move_event(f'INT @{str(tile)} Calc'):
                    shouldBypass = BotDefense.should_bypass_army_danger_due_to_last_move_turn(bot, tile)
                    if shouldBypass:
                        army = bot.armyTracker.get_or_create_army_at(tile)
                        # Tests/test_Defense.py::DefenseTests.test_should_immediately_set_up_interception_instead_of_gathering_backwards
                        # (live repro Human.exe-1v1-2026-11-15_02-20-32---8lCA7C85i turn 421): a VISIBLE
                        # enemy stack carrying a real net-kill threat is an inbound column that simply has not
                        # started marching yet (or whose last_moved_turn was lost to resume serialization). It must
                        # still get an interception plan so setup moves like 4,4 -> 3,4 can play immediately rather
                        # than one turn after the stack first moves. Stale fog armies keep the old skip.
                        # Tests/test_CityContestation.py::CityContestationTests.test_should_retake_lost_city_instead_of_idling
                        # (live repro Human.exe-1v1-2026-11-17_05-23-54---qIK4nU3c1 turn 494): the exclusion used
                        # to skip city tiles too, but an enemy stack SITTING on a city it just captured is the
                        # same inbound column - the 148a garrison at 13,17 carried a [100a 7t] kill threat on
                        # our general, and skipping plan generation here dropped the 13,19->13,18->13,17 retake
                        # intercept. threatValue > 0 already filters benign parked garrisons that can't net-kill.
                        isVisibleStationaryKillThreat = (
                            army.tile.visible
                            and SearchUtils.any_where(threats, lambda t: t.threatType == ThreatType.Kill and t.threatValue > 0))
                        if isVisibleStationaryKillThreat:
                            bot.viewInfo.add_info_line(f'int dngr stationary kill threat still intercepting from{str(tile)} last_seen {army.last_seen_turn}, last_moved {army.last_moved_turn}')
                        else:
                            bot.viewInfo.add_info_line(f'skip int dngr from{str(tile)} last_seen {army.last_seen_turn}, last_moved {army.last_moved_turn}')
                            continue
                    plan = bot.army_interceptor.get_interception_plan(
                        threats,
                        turnsLeftInCycle=bot.timings.get_turns_left_in_cycle(bot._map.turn),
                        otherThreatsBlockingTiles=blocks,
                        opponentTracker=bot.opponent_tracker,
                        contestableEnemyCities=bot.win_condition_analyzer.contestable_cities,
                        # A distant general threat can still lose the QK race. Preserve
                        # its defensive pins above; only exclude the paired attack stack.
                        # Tests/test_OffenseAnalyzer.py::test_should_abuse_loop_against_wait_dive_and_defend
                        excludedSourceTiles=frozenset(bot.offense_evasion_sources_by_blocker.get(tile, ())),
                    )
                    if plan is not None:
                        interceptions[tile] = plan

            interceptionsEvent.event_name = f'INTERCEPTIONS ({len(threatsWeCareAboutByTile)}, skipped {len(skippedIntercepts)} tiles)'

        if len(skippedIntercepts) > 0:
            bot.viewInfo.add_info_line(f'SKIPPED {len(skippedIntercepts)} INTERCEPTS, OVER LIMIT {limit}! Skipped: {" - ".join([str(t) for t in skippedIntercepts])}')

        return interceptions

    @staticmethod
    def get_gather_to_threat_paths(
            bot: EklipZBot,
            threats: typing.List[ThreatObj],
            force_turns_up_threat_path=0,
            gatherMax: bool = True,
            shouldLog: bool = False,
            addlTurns: int = 0,
            requiredContribution: int | None = None,
            additionalNegatives: typing.Set[Tile] | None = None,
            interceptArmy: bool = False,
            timeLimit: float | None = None
    ) -> typing.Tuple[None | Move, int, int, None | typing.List[GatherTreeNode]]:
        """
        returns move, value, turnsUsed, gatherNodes

        @param threats:
        @param force_turns_up_threat_path:
        @param gatherMax: Sets targetArmy to -1 in the gather, allowing the gather to return less than the threat value.
        @param shouldLog:
        @param addlTurns: if you want to gather longer than the threat, for final save.
        @param requiredContribution: replaces the threat.threatValue as the required army contribution if passed. Does nothing if gatherMax is True.
        @param additionalNegatives:
        @return: move, value, turnsUsed, gatherNodes
        """

        if requiredContribution is None:
            requiredContribution = threats[0].threatValue

        gatherDepth = threats[0].path.length + addlTurns
        distDict = threats[0].convert_to_dist_dict(allowNonChoke=force_turns_up_threat_path != 0, offset=-1 - addlTurns)
        if bot.has_defenseless_modifier:
            for t in [h for h in distDict.keys()]:
                if t.isGeneral:
                    del distDict[t]

        move, value, turnsUsed, gatherNodes = BotDefense.try_threat_gather(
            bot=bot,
            threats=threats,
            distDict=distDict,
            gatherDepth=gatherDepth,
            force_turns_up_threat_path=force_turns_up_threat_path,
            requiredContribution=requiredContribution,
            gatherMax=gatherMax,
            additionalNegatives=additionalNegatives,
            timeLimit=timeLimit,
            shouldLog=shouldLog)

        return move, value, turnsUsed, gatherNodes

    @staticmethod
    def get_gather_to_threat_path(
            bot: EklipZBot,
            threat: ThreatObj,
            force_turns_up_threat_path=0,
            gatherMax: bool = True,
            shouldLog: bool = False,
            addlTurns: int = 0,
            requiredContribution: int | None = None,
            additionalNegatives: typing.Set[Tile] | None = None,
            interceptArmy: bool = False,
            timeLimit: float | None = None
    ) -> typing.Tuple[None | Move, int, int, None | typing.List[GatherTreeNode]]:
        return BotDefense.get_gather_to_threat_paths(
            bot,
            [threat],
            force_turns_up_threat_path,
            gatherMax,
            shouldLog,
            addlTurns,
            requiredContribution,
            additionalNegatives,
            interceptArmy=interceptArmy,
            timeLimit=timeLimit
        )

    @staticmethod
    def try_threat_gather(
            bot: EklipZBot,
            threats: typing.List[ThreatObj],
            distDict,
            gatherDepth,
            force_turns_up_threat_path,
            requiredContribution,
            gatherMax,
            additionalNegatives,
            timeLimit,
            pruneDepth: int | None = None,
            shouldLog: bool = False,
            fastMode: bool = False
    ) -> typing.Tuple[None | Move, int, int, None | typing.List[GatherTreeNode]]:

        # for tile in list(distDict.keys()):
        #     if tile not in commonInterceptPoints:
        #         del distDict[tile]

        if bot._map.is_player_on_team_with(threats[0].path.start.tile.player, bot.general.player):
            raise AssertionError(f'threat paths should start with enemy tile, not friendly tile. Path {str(threats[0].path)}')

        threatDistMap = None
        for threat in threats:
            if threat.armyAnalysis is None:
                bot.army_interceptor.ensure_threat_army_analysis(threat)
            tail = threat.path.tail
            for i in range(force_turns_up_threat_path):
                if tail is not None:
                    # self.viewInfo.add_targeted_tile(tail.tile, TargetStyle.GREEN)
                    distDict.pop(tail.tile, None)
                    tail = tail.prev
            threatDistMap = threat.armyAnalysis.aMap

        # for tile in distDict.keys():
        #     logbook.info(f'common intercept {str(tile)} at dist {distDict[tile]}')
        #     self.viewInfo.add_targeted_tile(tile, TargetStyle.GOLD, radiusReduction=9)

        move_closest_value_func = None
        if force_turns_up_threat_path == 0:
            move_closest_value_func = BotDefense.get_defense_tree_move_prio_func(bot, threats[0])

        survivalThreshold = requiredContribution

        if survivalThreshold is None:
            survivalThreshold = threats[0].threatValue

        targetArmy = survivalThreshold
        if gatherMax:
            targetArmy = -1

        negatives = set()
        # if force_turns_up_threat_path == 0:
        for threat in threats:
            negatives.update(threat.path.tileSet)
            if bot.has_defenseless_modifier and bot.general in negatives and threat.path.tail.tile == bot.general:
                negatives.discard(bot.general)
                targetArmy += 1
            elif threat.path.tail.tile != bot.general:
                if len(BotDefense.get_danger_tiles(bot)) > 0:
                    negatives.add(bot.general)

        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # when a threat-blocking tile on this threat's path already holds its
        # amount_needed_to_block, the army sitting on its blocked_destinations is the
        # committed outbound half of a block-split (see
        # apply_threat_blocking_split_hint_to_move). Gathering it straight back onto the
        # path is the pull-back half of the split-then-retreat oscillation, so withhold
        # those tiles from this gather. When the block is NOT satisfied they stay
        # gatherable so the stack can still be pulled back to restore the garrison.
        for threat in threats:
            for threatPathTile in threat.path.tileList:
                blockInfo = bot.blocking_tile_info.get(threatPathTile, None)
                if (blockInfo is not None
                        and blockInfo.amount_needed_to_block > 0
                        and threatPathTile.army >= blockInfo.amount_needed_to_block):
                    for blockedDest in blockInfo.blocked_destinations:
                        if blockedDest not in negatives:
                            negatives.add(blockedDest)
                            logbook.info(
                                f'DEFENSE_NEG_ADD context=satisfied-block-outbound threat={str(threat.path.start.tile)}@{str(threat.path.tail.tile)} '
                                f'blockingTile={str(threatPathTile)} dest={str(blockedDest)} ({blockInfo})')

        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # committed split garrisons must keep their army against the threats that pin
        # them - pulling them into THIS gather is the drain that starts the oscillation
        # (the gather then wants e.g. 7,4 -> 8,4 which abandons the 6,6 block). With
        # them withheld the gather picks the committed outbound's continuation instead,
        # which is the same intercept the gather wanted anyway. The pin survives a
        # couple turns past the tile's last blocking sighting - the checker flickers.
        for garrisonTile in bot.block_split_garrison_sources:
            if bot._map.turn - bot.block_split_garrison_last_turn.get(garrisonTile, -99) <= 2 and garrisonTile not in negatives:
                negatives.add(garrisonTile)
                logbook.info(f'DEFENSE_NEG_ADD context=block-split-garrison tile={str(garrisonTile)}')

        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # the committed outbound half has a job (the recapture/intercept it split off
        # for) - once it marches past the garrison's adjacent blocked_destinations this
        # gather can drag it all the way back, recreating the cycle. While every live
        # committed garrison still holds its block the outbound is untouchable; if a
        # block degrades everything becomes pullable again so the stack can be rebuilt.
        anyLiveCommittedBlock = False
        allCommittedBlocksHolding = True
        for garrisonTile in bot.block_split_garrison_sources:
            garrisonInfo = bot.blocking_tile_info.get(garrisonTile, None)
            if garrisonInfo is None:
                continue
            anyLiveCommittedBlock = True
            if garrisonTile.army < garrisonInfo.amount_needed_to_block:
                allCommittedBlocksHolding = False
        if anyLiveCommittedBlock and allCommittedBlocksHolding:
            for outboundTile in bot.block_split_outbound_tiles:
                if outboundTile not in negatives:
                    negatives.add(outboundTile)
                    logbook.info(f'DEFENSE_NEG_ADD context=committed-outbound tile={str(outboundTile)}')

        if not threat.path.tail.tile.isGeneral:
            # test_Defense: test_should_not_abandon_late_city_defense_when_gather_exceeds_threat
            # blocking_tile_info reserves friendly tiles that we want to keep in place to block an enemy general
            # kill-threat. We only need to withhold those tiles from a (non-general) city defense gather when
            # there is an ACTUAL lethal general threat to preserve them for (dangerAnalyzer.fastestThreat / ally).
            # When the block only exists because a tile sits on a tentative / non-lethal general threat path
            # (fastestThreat is None, i.e. "no fastest threat found"), fully excluding that tile starves the city
            # defense - e.g. an army that is +50 more than the city threat value gets dropped from the gather and
            # the city is wrongly abandoned. Such a tile is free to move toward the (city) threat instead.
            # Directional blocking is now honored below: a blocked tile is only excluded when it cannot move toward
            # the defensive gather target in any unblocked direction (see loop over blocking_tile_info).
            hasLethalGeneralThreat = (
                (bot.dangerAnalyzer.fastestThreat is not None and bot.dangerAnalyzer.fastestThreat.turns > -1)
                or (bot.dangerAnalyzer.fastestAllyThreat is not None and bot.dangerAnalyzer.fastestAllyThreat.turns > -1)
            )
            if hasLethalGeneralThreat:
                # The blocking_tile_info blocks are DIRECTIONAL (ThreatBlockInfo.blocked_destinations only lists the
                # neighbor tiles the held tile must not move TOWARD to preserve a general-kill block). Previously we
                # added every blocking key straight into negatives, which fully excluded e.g. the general's own army
                # from a (non-general) city defense gather even though it could gather toward the city in an unblocked
                # direction. Only keep the exclusion when the block prevents ALL movement toward the defensive gather
                # point - i.e. every movable that is closer to the gather target than the key tile is blocked. If any
                # closer-to-target movable is NOT blocked, the tile is free to gather toward the city, so leave it in.
                gatherTargetTile = threat.path.tail.tile
                distMapper = bot._map.distance_mapper
                for blockedTile, blockInfo in bot.blocking_tile_info.items():
                    keyDistToTarget = distMapper.get_distance_between(gatherTargetTile, blockedTile)
                    hasUnblockedTargetwardMove = False
                    # DBG (user request): prove per-blocking-tile why the general/blocking tile is or is not excluded.
                    movableDbg: typing.List[str] = []
                    for movable in blockedTile.movable:
                        mvDist = distMapper.get_distance_between(gatherTargetTile, movable)
                        isBlocked = movable in blockInfo.blocked_destinations
                        movableDbg.append(f'{movable}(d{mvDist},obst={movable.isObstacle},blk={isBlocked})')
                        if movable.isObstacle:
                            continue
                        if mvDist >= keyDistToTarget:
                            # not closer to the gather target, this direction doesn't help defend the city
                            continue
                        if not isBlocked:
                            hasUnblockedTargetwardMove = True
                    # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities
                    # (turn 423, replay 8lCA7C85i): a defensive-leaf block reserves the tile for the threats
                    # recorded in blockInfo.threats. When this gather's own threat springs from the SAME enemy
                    # stack as one of those threats (e.g. a block created for the 7,11->4,4 general-kill threat
                    # while the gather defends the same stack's 7,11->8,7 city threat), pulling the tile toward
                    # the threat still serves the block's mission - the stack is marching to meet the same
                    # enemy army. Excluding it here starves the city gather (3,4's 93 dropped -> 25 gathered vs
                    # 116 needed -> DEAD CITY abandon) and strands the interception stack in place.
                    blockServesGatherThreat = any(
                        blockedThreat.path.start.tile == threat.path.start.tile
                        for blockedThreat in blockInfo.threats)
                    keepExcluded = not hasUnblockedTargetwardMove and not blockServesGatherThreat
                    logbook.info(
                        f'DEFENSE_BLOCK_DECISION target={gatherTargetTile} blockedTile={blockedTile} keyDist={keyDistToTarget} '
                        f'blockedDests=[{"|".join([str(t) for t in blockInfo.blocked_destinations])}] '
                        f'movables=[{", ".join(movableDbg)}] hasUnblockedTargetwardMove={hasUnblockedTargetwardMove} '
                        f'sameThreatSource={blockServesGatherThreat} '
                        f'-> {"EXCLUDED" if keepExcluded else "kept"}')
                    if keepExcluded:
                        negatives.add(blockedTile)

        gatherTails: typing.Set[Tile] = set(t.path.tail.tile for t in threats)
        withheldReserved: typing.List[Tile] = []
        withheldOtherTails: typing.List[Tile] = []
        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling +
        # Tests/test_Defense.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
        # a blocking_tile_info tile is a POSITIONAL reserve - its army's job is to stand
        # on the choke. The branch above only withholds them from non-general gathers,
        # so a general-tail gather drained the 13,17 city garrison 13,17->12,17 off a
        # 149-reserve straight into the enemy stack. For general tails every blocking
        # key is withheld unconditionally - pulling the tile in ANY direction abandons
        # the hold, and 'serving the same threat' means standing on it.
        if threats[0].path.tail.tile.isGeneral:
            for blockedTile, blockInfo in bot.blocking_tile_info.items():
                # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
                # a block created for the SAME enemy stack this gather is fighting is
                # pullable - marching the reserved army to meet that stack early IS the
                # block's mission (it is the interception). Only withhold reserves made
                # for a different stack. 'Same stack' tolerates the one-tile drift where
                # two projections disagree on the enemy's current position: equal start
                # tiles, or either start tile lying on the other's path.
                servesGatherThreat = any(
                    blockedThreat.path.start.tile == threats[0].path.start.tile
                    or blockedThreat.path.start.tile in threats[0].path.tileSet
                    or threats[0].path.start.tile in blockedThreat.path.tileSet
                    for blockedThreat in blockInfo.threats)
                if servesGatherThreat:
                    continue
                if blockedTile not in negatives:
                    negatives.add(blockedTile)
                    withheldReserved.append(blockedTile)
                    logbook.info(f'DEFENSE_NEG_ADD context=general-tail-block-reserve tile={str(blockedTile)}')

        # the threatened asset's own garrison IS the defense for its own threat - letting
        # another threat's gather pull it strips the asset right before the enemy lands
        # (the 11,16@10,21 general gather drained city 13,17's garrison while the 13,17
        # city threat was still live). Other live threats' tails are never sources.
        for otherThreat in (bot.dangerAnalyzer.fastestThreat,
                            bot.dangerAnalyzer.fastestCityThreat,
                            bot.dangerAnalyzer.fastestAllyThreat,
                            bot.dangerAnalyzer.highestThreat):
            if otherThreat is None or otherThreat.path is None:
                continue
            otherTail = otherThreat.path.tail.tile
            if otherTail in gatherTails or otherTail in negatives:
                continue
            # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
            # when the other threat springs from the SAME enemy stack as this gather's
            # threat, that garrison is available for the shared fight - marching it to
            # meet the stack upstream defends both assets at once. Only withhold a tail
            # threatened by a different stack. Same one-tile start-drift tolerance as the
            # block-reserve check above.
            sameThreatSource = (
                otherThreat.path.start.tile == threats[0].path.start.tile
                or otherThreat.path.start.tile in threats[0].path.tileSet
                or threats[0].path.start.tile in otherThreat.path.tileSet)
            if sameThreatSource:
                continue
            negatives.add(otherTail)
            withheldOtherTails.append(otherTail)
            logbook.info(
                f'DEFENSE_NEG_ADD context=other-threat-tail-garrison tile={str(otherTail)} '
                f'otherThreat={str(otherThreat.path.start.tile)}@{str(otherTail)} '
                f'gatherFor={str(threats[0].path.start.tile)}@{str(threats[0].path.tail.tile)}')

        if len(withheldReserved) > 0 or len(withheldOtherTails) > 0:
            bot.viewInfo.add_info_line(
                f'GATHDEF withheld sources vs {str(threats[0].path.start.tile)}@{str(threats[0].path.tail.tile)}: '
                f'heldBlocks=[{"|".join(str(t) for t in withheldReserved)}] '
                f'otherTails=[{"|".join(str(t) for t in withheldOtherTails)}]')

        if additionalNegatives is not None:
            negatives.update(additionalNegatives)

        prioMatrix = MapMatrix(bot._map, 0.0)
        for tile in bot._map.pathable_tiles:
            prioMatrix.raw[tile.tile_index] = 0.0001 * threats[0].armyAnalysis.aMap.raw[tile.tile_index]  # reward distances further from the threats target, pushing us to intercept further up the path. In theory?

        if timeLimit is None:
            if DebugHelper.IS_DEBUGGING:
                timeLimit = 1000
            else:
                timeLimit = 0.05

        # DBG (user request): confirm whether the general is already in negatives before the (city) defense gather runs.
        logbook.info(
            f'DEFENSE_NEG_PRE_GATHER threatTail={threat.path.tail.tile} generalInNegatives={bot.general in negatives} '
            f'blockingKeys=[{"|".join([str(t) for t in bot.blocking_tile_info.keys()])}] '
            f'negativesCount={len(negatives)} negs=[{"|".join(str(t) for t in negatives)}]')

        move, value, turnsUsed, gatherNodes = BotGatherOps.get_defensive_gather_to_target_tiles(
            bot,
            distDict,
            maxTime=timeLimit,
            gatherTurns=gatherDepth,
            targetArmy=targetArmy,
            useTrueValueGathered=False,
            negativeSet=negatives,
            leafMoveSelectionValueFunc=move_closest_value_func,
            includeGatherTreeNodesThatGatherNegative=True,
            priorityMatrix=prioMatrix,
            distPriorityMap=threatDistMap,
            depthPriorityMap=threats[0].armyAnalysis.bMap,
            # maximizeArmyGatheredPerTurn=gatherMax,  # this just immediately breaks the whole gather, prunes everything but the largest tile basically.
            shouldLog=shouldLog,
            fastMode=fastMode)

        if pruneDepth is not None and gatherNodes is not None:
            turnsUsed, value, gatherNodes = Gather.prune_mst_to_turns_with_values(
                gatherNodes,
                pruneDepth,
                searchingPlayer=bot.general.player,
                viewInfo=bot.viewInfo if bot.info_render_gather_values else None
            )

            move = BotGatherOps.get_tree_move_default(bot, gatherNodes)

        logbook.info(f'get_gather_to_threat_path for depth {gatherDepth} force_turns_up_threat_path {force_turns_up_threat_path} returned {move}, val {value} turns {turnsUsed}')
        return move, value, turnsUsed, gatherNodes

    @staticmethod
    def get_gather_to_threat_path_greedy(
            bot: EklipZBot,
            threat: ThreatObj,
            force_turns_up_threat_path=0,
            gatherMax: bool = True,
            shouldLog: bool = False
    ) -> typing.Tuple[None | Move, int, int, None | typing.List[GatherTreeNode]]:
        """
        Greedy is faster than the main knapsack version.
        returns move, valueGathered, turnsUsed

        @return:
        """
        if threat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(threat)
        gatherDepth = threat.path.length - 1
        distDict = threat.convert_to_dist_dict()
        tail = threat.path.tail
        for i in range(force_turns_up_threat_path):
            if tail is not None:
                # self.viewInfo.add_targeted_tile(tail.tile, TargetStyle.GREEN)
                del distDict[tail.tile]
                tail = tail.prev

        distMap = SearchUtils.build_distance_map_matrix(bot._map, [threat.path.start.tile])

        def move_closest_priority_func(nextTile, currentPriorityObject):
            return nextTile in threat.armyAnalysis.shortestPathWay.tiles, distMap[nextTile]

        def move_closest_value_func(curTile, currentPriorityObject):
            return curTile not in threat.armyAnalysis.shortestPathWay.tiles, 0 - distMap[curTile]

        targetArmy = threat.threatValue
        if gatherMax:
            targetArmy = -1

        # In the greedy wrapper priorityFunc is currently unused and valueFunc only orders
        # leaves after the gather forest is built; neither argument changes forest membership here.
        move, value, turnsUsed, gatherNodes = BotGatherOps.get_gather_to_target_tiles_greedy(
            bot,
            distDict,
            maxTime=0.05,
            gatherTurns=gatherDepth,
            targetArmy=targetArmy,
            useTrueValueGathered=True,
            priorityFunc=move_closest_priority_func,
            valueFunc=move_closest_value_func,
            includeGatherTreeNodesThatGatherNegative=True,
            shouldLog=shouldLog)
        logbook.info(f'get_gather_to_threat_path for depth {gatherDepth} force_turns_up_threat_path {force_turns_up_threat_path} returned {move}, val {value} turns {turnsUsed}')

        return move, value, turnsUsed, gatherNodes

    @staticmethod
    def is_move_safe_against_threats(bot: EklipZBot, move: Move):
        threat = bot.threat
        if not threat:
            threat = bot.dangerAnalyzer.fastestPotentialThreat

        if not threat:
            return True

        if threat.threatType != ThreatType.Kill:
            return True

        if threat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(threat)

        if move.dest == threat.path.start.tile or (move.dest == threat.path.start.next.tile and len(threat.armyAnalysis.tileDistancesLookup[1]) == 1):
            return True

        if threat.armyAnalysis.bMap.raw[move.source.tile_index] < 6 and threat.armyAnalysis.aMap.raw[move.source.tile_index] != 0:
            if threat.armyAnalysis.is_choke(move.source) and not threat.armyAnalysis.is_choke(move.dest):
                bot.viewInfo.add_info_line(f'not allowing army move out of threat choke {str(move.source)}')
                return False

            if move.source in threat.path.tileSet and move.dest not in threat.path.tileSet:
                bot.viewInfo.add_info_line(f'not allowing army move out of threat path {str(move.source)}')
                return False

        return True

    @staticmethod
    def _is_invalid_defense_intercept_for_threat(bot: EklipZBot, interceptPath: TilePlanInterface | Path | None, threat: ThreatObj, interceptArmyReaching: int | None = None) -> bool:
        if interceptPath is None:
            return False

        pathStart = interceptPath.start
        if pathStart is None or pathStart.next is None:
            return False

        potentialThreat = bot.dangerAnalyzer.fastestPotentialThreat
        if potentialThreat is not None and potentialThreat is not threat:
            if pathStart.tile in potentialThreat.path.tileSet and pathStart.next.tile not in potentialThreat.path.tileSet:
                return True

        if not threat.path.tail.tile.isGeneral:
            return False

        if pathStart.tile not in threat.path.tileSet:
            return False

        # Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_threat_with_bigger_end_of_round_option:
        # a start tile sitting on the threat's route is only a problem when the intercept cannot
        # bring enough army to counter the threatValue. Our own stack parked on that route (the
        # 82-stack at 13,5, or the general's army at 14,5 on the previous turn) is exactly the
        # army that should intercept, not a reason to skip every intercept option.
        if interceptArmyReaching is None:
            interceptArmyReaching = pathStart.tile.army - 1
        return interceptArmyReaching < threat.threatValue

    @staticmethod
    def _defense_intercept_leaves_defensible_remnant(
            threat: ThreatObj,
            reachingArmy: int,
            interceptMovesUsed: int) -> bool:
        """Whether a slightly-undersized intercept that still arrives in time may be taken.

        Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
        the strict reachingArmy > threatValue check rejected a 101-vs-104 intercept on a 3-army
        margin and the fallback gather donated the turn to a doomed garrison (8,7->7,7) instead of
        marching the real stack down the intercept corridor. A remnant of at most ~5% of the threat
        is re-defensible when at least one defense move remains between the intercept completing
        and the tail falling; only a remnant that reaches the general with no turns left to answer
        it must keep the strict overkill requirement.
        """
        remainingThreatArmy = threat.threatValue - reachingArmy
        if remainingThreatArmy <= 0:
            return True
        if remainingThreatArmy > max(1, threat.threatValue // 20):
            return False
        return threat.turns - interceptMovesUsed >= 1 or not threat.path.tail.tile.isGeneral

    @staticmethod
    def get_defense_path_option_from_options_if_available(bot: EklipZBot, threatInterceptionPlan, threat: ThreatObj) -> typing.Tuple[InterceptionOptionInfo | None, TilePlanInterface | None]:
        # if not self.expansion_plan.includes_intercept:  # or self.expansion_plan.intercept_waiting
        #     return None, None

        interceptPath = bot.expansion_plan.selected_option
        interceptingOption = None
        if interceptPath is not None and isinstance(interceptPath, InterceptionOptionInfo):
            if interceptPath == threatInterceptionPlan.intercept_options.get(interceptPath.length, None):
                interceptingOption = interceptPath
                interceptPath = interceptPath.path
                if interceptingOption not in threatInterceptionPlan.intercept_options.values():
                    return None, None

        if BotDefense._is_invalid_defense_intercept_for_threat(bot, interceptPath, threat, interceptingOption.friendly_army_reaching_intercept if interceptingOption is not None else None):
            bot.viewInfo.add_info_line(f'bypassing selected defense intercept from threatened tile {interceptPath}')
            interceptPath = None
            interceptingOption = None

        if interceptingOption is None:
            interceptPath = None

        includesIntercept = False
        for delayedInterceptOption in bot.expansion_plan.intercept_waiting:
            if threat in threatInterceptionPlan.threats and delayedInterceptOption in threatInterceptionPlan.intercept_options.values():
                if BotDefense._is_invalid_defense_intercept_for_threat(bot, delayedInterceptOption.path, threat, delayedInterceptOption.friendly_army_reaching_intercept):
                    bot.viewInfo.add_info_line(f'bypassing delayed defense intercept from threatened tile {delayedInterceptOption.path}')
                    continue
                interceptPath = delayedInterceptOption.path
                includesIntercept = True
                interceptingOption = delayedInterceptOption
                isDelayed = True
                break

        if interceptingOption is None:
            vt = 0
            at = 0
            fallbackOption: InterceptionOptionInfo | None = None
            bestSufficientVt = 0
            bestSufficientAt = 0
            sufficientOption: InterceptionOptionInfo | None = None
            for turns, intercept in threatInterceptionPlan.intercept_options.items():
                if BotDefense._is_invalid_defense_intercept_for_threat(bot, intercept.path, threat, intercept.friendly_army_reaching_intercept):
                    logbook.info(f'{turns}t: bypassing defense intercept from threatened tile {intercept}')
                    continue
                # Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_threat_with_bigger_end_of_round_option:
                # an option that cannot actually beat the attacking stack (intercepting_army_remaining
                # > 0) only contests it - its econValue is fictional because the threat keeps marching
                # and we never survive to collect its recapture turns. Prefer an option that kills the
                # stack when one exists: the 16,8 merge (or 13,5) is the true highest end-of-round value
                # intercept, while the 14,8->14,9 tap's higher per-turn value never materializes
                # (ear +12, the stack survives and keeps going).
                # Rank kill-capable options by econValue / path.length - total end-of-round value per
                # actual move the intercept commits. The 'turns' duration budget inflates with
                # post-intercept recapture and delay, so econValue/turns over-penalizes exactly the
                # big-merge options whose leftover army keeps eating after the kill (the user's
                # 'highest end-of-round value' complaint), while raw econValue always prefers the
                # longest-duration variant of every route - and the defer check then compares its
                # tiny per-turn value against pending plans, so the intercept defers forever and the
                # gather loops (Tests/test_Defense.py::DefenseTests.test_should_not_defense_loop).
                optVt = intercept.econValue / turns
                optAt = intercept.friendly_army_reaching_intercept / turns
                optKillVt = intercept.econValue / max(intercept.path.length, 1)

                if optVt > vt:
                    bot.info(f'{turns}t: val/turn {optVt:.2f} > {vt:.2f}, replacing {fallbackOption} with {intercept}')
                    vt = optVt
                    at = optAt
                    fallbackOption = intercept
                elif vt < 1 and optAt > at:
                    bot.info(f'{turns}t: army/turn {optAt:.2f} > {at:.2f} (vt {optVt:.2f} vs {vt:.2f}), replacing {fallbackOption} with {intercept}')
                    vt = optVt
                    at = optAt
                    fallbackOption = intercept

                if intercept.intercepting_army_remaining <= 0 and (
                        optKillVt > bestSufficientVt or (bestSufficientVt < 1 and optAt > bestSufficientAt)):
                    bot.info(f'{turns}t: kill-capable val/move {optKillVt:.2f} > {bestSufficientVt:.2f}, replacing {sufficientOption} with {intercept}')
                    bestSufficientVt = optKillVt
                    bestSufficientAt = optAt
                    sufficientOption = intercept

            interceptingOption = sufficientOption if sufficientOption is not None else fallbackOption
            if interceptingOption is not None:
                interceptPath = interceptingOption.path

        if not includesIntercept and interceptingOption in threatInterceptionPlan.intercept_options.values():
            reachingArmy = interceptingOption.friendly_army_reaching_intercept
            reachesInTime = True
            interceptMovesUsed = interceptingOption.worst_case_intercept_moves
            # Tests/test_Defense.py::DefenseTests.test_should_intercept_threat_stack_before_it_reaches_city:
            # InterceptionOptionInfo.friendly_army_reaching_intercept / worst_case_intercept_moves are
            # certified against the plan's best_enemy_threat. When the threat being defended is a
            # different threat from the same enemy stack (eg its city tail while the option was
            # certified vs the general tail), those fields describe a collision on the wrong path -
            # a catch-up sweep can look 'safe' yet never meet this threat before the tail falls.
            # Recompute the actual collision against THIS threat before trusting the option.
            # The recompute is a VETO, not a replacement: the option must be strong enough under
            # BOTH models (min of certified vs recomputed reaching army).
            # Tests/test_Defense.py::DefenseTests.test_should_not_loop_defense_by_bypassing_a_safe_intercept_nor_playing_gath_move_early:
            # a low certified value correctly rejected an option that parked the stack behind the
            # threat's march; the collision recompute over-counts nearby armies that never actually
            # converge, so letting it rescue such an option picks a losing chase over a good cutoff.
            if (interceptPath is not None
                    and isinstance(interceptPath, Path)
                    and threatInterceptionPlan.best_enemy_threat is not None
                    and threatInterceptionPlan.best_enemy_threat.threat is not threat):
                collisionResult = bot.army_interceptor._get_result_of_executing_paths_to_intercept_point(
                    threatInterceptionPlan, threat, interceptPath, bot.timings.get_turns_left_in_cycle(bot._map.turn))
                reachingArmy = min(reachingArmy, collisionResult.friendly_army_at_intercept)
                reachesInTime = collisionResult.worst_case_intercept_turn <= threat.turns
                interceptMovesUsed = collisionResult.worst_case_intercept_turn
                bot.info(f'recomputed intercept option {interceptingOption} vs actual threat {threat.path.start.tile}->{threat.path.tail.tile}: '
                         f'wct {collisionResult.worst_case_intercept_turn} (deadline {threat.turns}), army {collisionResult.friendly_army_at_intercept}')
            if reachesInTime and (threat.threatValue - reachingArmy < 0
                    or BotDefense._defense_intercept_leaves_defensible_remnant(threat, reachingArmy, interceptMovesUsed)):
                includesIntercept = True
                interceptingOption = threatInterceptionPlan.get_intercept_option_by_path(interceptPath)
                if interceptingOption is not None:
                    isDelayed = interceptingOption.requiredDelay > 0
            else:
                bot.viewInfo.add_info_line(f'not safe to intercept {threat.threatValue} capture threat w remaining {reachingArmy} (in time {reachesInTime})')
                return None, None

        return interceptPath, interceptingOption

    @staticmethod
    def check_kill_threat_only_defense_interception(bot: EklipZBot, threat: ThreatObj) -> typing.Tuple[Move | None, Path | None, InterceptionOptionInfo | None, bool]:
        if not threat.path.tail.tile.isGeneral:
            return None, None, None, False

        if bot.get_elapsed() > 0.06:
            bot.viewInfo.add_info_line(f'BYPASSING DEF SOLO int of {threat.path.start.tile}->{threat.path.tail.tile} due to elapsed {bot.get_elapsed():.3f}')
            return None, None, None, False

        threatInterceptionPlan = bot.army_interceptor.get_interception_plan([threat], bot._map.remainingCycleTurns)
        bestIsDelayed = False
        if threatInterceptionPlan is None or len(threatInterceptionPlan.intercept_options) == 0:
            return None, None, None, bestIsDelayed

        bestInterceptingOption: InterceptionOptionInfo | None = None
        bestInterceptPath: TilePlanInterface | Path | None = None
        bestMove: Move | None = None
        for i in range(threat.turns // 2 + 1):
            isDelayed = False
            interceptingOption = threatInterceptionPlan.intercept_options.get(i, None)
            if interceptingOption is None:
                continue

            interceptPath = interceptingOption.path
            intOptInfo = ''
            if interceptingOption:
                intOptInfo = f' {interceptingOption}'

            if BotRepetition.detect_repetition(bot, interceptingOption.path.get_first_move()):
                bot.info(f'DEF SOLO int BYP REP {i} incl{intOptInfo}')
                continue

            # Tests/test_Defense.py::DefenseTests.test_should_not_defense_loop:
            # rank by value-per-turn, not raw econValue: options exist at many duration budgets and
            # econValue only grows with turns, so raw econValue always prefers the longest variant.
            # For general tails the BYP check below already restricts this loop to options that reach
            # with enough army to counter the threat, so per-turn value picks the fastest viable one.
            if bestInterceptingOption is not None and bestInterceptingOption.econValue / bestInterceptingOption.length >= interceptingOption.econValue / interceptingOption.length:
                continue

            if interceptPath is None:
                continue
            # removed, breaks test_should_not_try_to_expand_with_potential_threat_blocking_tile
            # if interceptPath.tail.tile not in threat.armyAnalysis.shortestPathWay.tiles and not includesIntercept:
            #     return None, None, isDelayed

            # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
            # same marginal-remnant allowance as the plan path above - a general-tail intercept that
            # leaves a <=5% remnant with defense turns left after it is still worth sending.
            insufficientArmy = (interceptingOption.friendly_army_reaching_intercept < threat.threatValue
                                and not BotDefense._defense_intercept_leaves_defensible_remnant(
                                    threat,
                                    interceptingOption.friendly_army_reaching_intercept,
                                    interceptingOption.worst_case_intercept_moves))
            tookTooLong = insufficientArmy
            notEnoughDamageBlocked = insufficientArmy
            if interceptingOption is None:
                continue

            isDelayed = interceptingOption.requiredDelay > 0
            # notEnoughDamageBlocked = interceptingOption.damage_blocked < threat.threatValue
            # notEnoughDamageBlocked = False
            armyLeftOver = interceptingOption.intercepting_army_remaining > 0
            if threat.path.tail.tile.isGeneral:
                if tookTooLong or notEnoughDamageBlocked:
                    bot.viewInfo.add_info_line(
                        f'DEF SOLO int BYP {i}: rem ar {interceptingOption.intercepting_army_remaining}, long {"T" if tookTooLong else "F"}, notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, {interceptPath}')
                    continue

            bot.viewInfo.color_path(PathColorer(
                interceptPath, 1, 1, 1,
            ))
            bestMove = BotPathingUtils.get_first_path_move(bot, interceptPath)
            bestInterceptingOption = interceptingOption
            bestInterceptPath = interceptPath
            bestIsDelayed = isDelayed

        if bestMove and bestInterceptingOption:
            bot.viewInfo.add_info_line(
                f'DEF SOLO int found {bestInterceptingOption.length}: rem ar {bestInterceptingOption.intercepting_army_remaining}, {bestInterceptPath}')
        else:
            bot.viewInfo.add_info_line(f'DEF SOLO int NO BEST')

        return bestMove, bestInterceptPath, bestInterceptingOption, bestIsDelayed

    @staticmethod
    def should_bypass_army_danger_due_to_last_move_turn(bot: EklipZBot, tile: Tile) -> bool:
        army = bot.get_army_at(tile)
        shouldBypass = is_stale_fog_threat_source(bot._map, army)
        shouldBypass = shouldBypass or (army.tile.isCity and army.last_moved_turn < bot._map.turn - 3)
        # NEW: Prevent interception against tiles that haven't moved in 2 turns
        shouldBypass = shouldBypass or (not army.tile.visible and army.last_moved_turn < bot._map.turn - 2)

        return shouldBypass

    @staticmethod
    def should_force_gather_to_enemy_tiles(bot: EklipZBot) -> bool:
        """
        Determine whether we've let too much enemy tiles accumulate near our general,
         and it is getting out of hand and we should spend a cycle just gathering to kill them.
        """
        forceGatherToEnemy = False
        scaryDistance = 3
        if bot.shortest_path_to_target_player is not None:
            scaryDistance = bot.shortest_path_to_target_player.length // 3 + 2

        thresh = 1.3
        numEnemyTerritoryNearGen = BotCombatQueries.count_enemy_territory_near_tile(bot, bot.general, distance=scaryDistance)
        enemyTileNearGenRatio = numEnemyTerritoryNearGen / max(1.0, scaryDistance)
        if enemyTileNearGenRatio > thresh:
            forceGatherToEnemy = True

        bot.viewInfo.add_info_line(
            f'forceEn={forceGatherToEnemy} (near {numEnemyTerritoryNearGen}, dist {scaryDistance}, rat {enemyTileNearGenRatio:.2f} vs thresh {thresh:.2f})')
        return forceGatherToEnemy

    @staticmethod
    def check_for_danger_tile_moves(bot: EklipZBot) -> Move | None:
        dangerTiles = BotDefense.get_danger_tiles(bot)
        if len(dangerTiles) == 0 or bot.all_in_losing_counter > 15:
            return None

        for tile in dangerTiles:
            bot.viewInfo.add_targeted_tile(tile, TargetStyle.RED)
            negTiles = []
            if bot.curPath is not None:
                negTiles = [t for t in bot.curPath.tileSet]
            armyToSearch = BotStateQueries.get_target_army_inc_adjacent_enemy(bot, tile) - 2
            if tile.army < 5:
                armyToSearch = max(armyToSearch, 1)
            killPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                [tile],
                armyToSearch,
                0.1,
                3,
                negTiles,
                searchingPlayer=bot.general.player,
                dontEvacCities=False)

            if killPath is None:
                continue

            move = BotPathingUtils.get_first_path_move(bot, killPath)
            if BotPathingUtils.is_move_safe_valid(bot, move):
                if BotRepetition.detect_repetition(bot, move, 4, 2):
                    bot.info(
                        f"Danger tile kill resulted in repetitions, fuck it. {str(tile)} {str(killPath)}")
                    return None

                bot.info(
                    f"Depth {killPath.length} dest bfs kill on danger tile {str(tile)} {str(killPath)}")
                logbook.info(f'Setting targetingArmy to {str(tile)} in check_for_danger_tiles_move')
                bot.targetingArmy = bot.get_army_at(tile)
                return move

    @staticmethod
    def find_sketchy_fog_flank_from_enemy_in_play_area(bot: EklipZBot) -> Path | None:
        """
        Hunts for a sketchy flank attack point the enemy might be inclined to abuse from a city/general,
        and returns it as a fog-only path to the enemy attack source.
        """

        launchPoints = [bot.targetPlayerExpectedGeneralLocation]
        for c in bot.targetPlayerObj.cities:
            if not c.discovered:
                continue
            if not bot.territories.is_tile_in_enemy_territory(c):
                continue
            launchPoints.append(c)

        distCap = bot.board_analysis.inter_general_distance + 7
        depth = min(30, distCap)

        distMatrix = SearchUtils.build_distance_map_matrix(bot._map, [bot.general])

        sketchyPath = bot.find_flank_opportunity(
            targetPlayer=bot.general.player,
            flankingPlayer=bot.targetPlayer,
            flankPlayerLaunchPoints=launchPoints,
            depth=depth,
            targetDistMap=distMatrix,
            validEmergencePointMatrix=bot.board_analysis.flank_danger_play_area_matrix)

        return sketchyPath

    @staticmethod
    def find_sketchiest_fog_flank_from_enemy(bot: EklipZBot) -> Path | None:
        """
        Hunts for a sketchy flank attack point the enemy might be inclined to abuse from a city/general,
        and returns it as a fog-only path to the enemy attack source.
        """
        territoryDistsRaw = bot.territories.territoryDistances[bot.general.player].raw

        enemyLaunchPoints = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=5, cutoffEmergenceRatio=0.25)
        for c in bot.targetPlayerObj.cities:
            if c.visible:
                continue
            enemyLaunchPoints.append(c)

        distCap = bot.board_analysis.inter_general_distance + 15
        depth = min(35, distCap)

        missingCities = bot.opponent_tracker.get_team_unknown_city_count_by_player(bot.targetPlayer)
        aMapRaw = bot.board_analysis.intergeneral_analysis.aMap.raw
        flankableFogRaw = bot.board_analysis.flankable_fog_area_matrix.raw

        def valueFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            if not flankableFogRaw[tile.tile_index]:
                return None

            if prioVals:
                dist, negSumTerritoryDists, _, usedUnkCities = prioVals

                return 0 - aMapRaw[tile.tile_index], 0 - negSumTerritoryDists, dist
            return None

        def prioFunc(tile: Tile, prioVals) -> typing.Tuple | None:
            dist, negSumTerritoryDists, _, usedUnkCities = prioVals

            if tile.isObstacle:
                if tile.visible:
                    return None
                if tile.isMountain:
                    return None
                wallBreachScore = bot.board_analysis.get_wall_breach_expandability(tile, bot.targetPlayer)
                if not wallBreachScore or wallBreachScore < 3:
                    return None
                usedUnkCities += 1

                if usedUnkCities > missingCities:
                    return None

            if not flankableFogRaw[tile.tile_index]:
                return None

            return dist + 1, negSumTerritoryDists - territoryDistsRaw[tile.tile_index], aMapRaw[tile.tile_index], usedUnkCities

        skip = set()

        for tile in bot._map.get_all_tiles():
            if not flankableFogRaw[tile.tile_index]:
                skip.add(tile)

        startTiles = {}
        for tile in enemyLaunchPoints:
            startTiles[tile] = ((0, 0, 0, 0), 0)

        path = SearchUtils.breadth_first_dynamic_max(
            bot._map,
            startTiles,
            valueFunc=valueFunc,
            priorityFunc=prioFunc,
            skipTiles=skip,
            maxTime=0.1,
            maxDepth=depth,
            noNeutralCities=False,
            useGlobalVisitedSet=True,
            searchingPlayer=bot.targetPlayer,
            noNeutralUndiscoveredObstacles=False,
            skipFunc=lambda t, _: False,
            noLog=True)

        if not path or path.length < 3:
            return None

        return path

    @staticmethod
    def find_flank_opportunity(
            bot: EklipZBot,
            targetPlayer: int,
            flankingPlayer: int,
            flankPlayerLaunchPoints: typing.List[Tile],
            depth: int,
            targetDistMap: MapMatrixInterface[int],
            validEmergencePointMatrix,
            maxFogRange: int = -1
    ) -> Path | None:
        if maxFogRange == -1:
            maxFogRange = bot.board_analysis.inter_general_distance + 2
        tMapRaw = bot.territories.territoryMap.raw

        def prioFunc(curTile: Tile, prioObj):
            dist, negMaxPerTurn, zoningPenalty, fogTileCount, sequentialNonFog, totalNonFog, minDistFogEmergence, hadPossibleVision, hadDefiniteVision, fromTile = prioObj

            hasPossibleVision = SearchUtils.any_where(curTile.adjacents, lambda t: t.player == targetPlayer or (not curTile.visible and tMapRaw[t.tile_index] == targetPlayer))
            hasDefiniteVision = SearchUtils.any_where(curTile.adjacents, lambda t: t.player == targetPlayer)

            if fromTile is not None:
                hasPossibleFromVision = SearchUtils.any_where(fromTile.adjacents, lambda t: t.player == targetPlayer or (not fromTile.visible and tMapRaw[t.tile_index] == targetPlayer))
                hasDefiniteFromVision = SearchUtils.any_where(fromTile.adjacents, lambda t: t.player == targetPlayer)

                if not hasPossibleFromVision and not hasDefiniteFromVision and hasDefiniteVision:
                    return None

            if not hasPossibleVision:
                fogTileCount += 1
                sequentialNonFog = 0
            elif not hasDefiniteVision:
                fogTileCount += 0.5
                sequentialNonFog += 0.5
                minDistFogEmergence = min(dist + 1, minDistFogEmergence)
            else:
                sequentialNonFog += 1
                totalNonFog += 1
                minDistFogEmergence = min(dist, minDistFogEmergence)

            zoningPenalty = 1 / (1 + BotPathingUtils.get_distance_from_board_center(bot, curTile, center_ratio=0.0))

            dist += 1

            return dist, 0 - fogTileCount / dist, zoningPenalty, fogTileCount, sequentialNonFog, totalNonFog, minDistFogEmergence, hasPossibleVision, hasDefiniteVision, curTile

        def valueFunc(curTile: Tile, prioObj):
            dist, negMaxPerTurn, zoningPenalty, fogTileCount, sequentialNonFog, totalNonFog, minDistFogEmergence, hasPossibleVision, hasDefiniteVision, fromTile = prioObj

            if fromTile is not None and targetDistMap.raw[fromTile.tile_index] < targetDistMap.raw[curTile.tile_index]:
                return None
            if sequentialNonFog > 0:
                return None
            if totalNonFog > maxFogRange:
                return None
            if validEmergencePointMatrix is not None and not validEmergencePointMatrix.raw[curTile.tile_index]:
                return None

            return minDistFogEmergence - zoningPenalty

        startTiles = {}
        for tile in flankPlayerLaunchPoints:
            startTiles[tile] = ((0, 0, 0, 0, 0, 0, 1000, 0, 0, None), 0)
        flankPath = SearchUtils.breadth_first_dynamic_max(
            bot._map,
            startTiles,
            priorityFunc=prioFunc,
            valueFunc=valueFunc,
            noNeutralCities=False,
            skipFunc=lambda t, prio: t.isUndiscoveredObstacle or t.visible,
            maxDepth=depth,
            searchingPlayer=flankingPlayer,
        )

        if flankPath is not None:
            flankPath = flankPath.get_reversed()

        return flankPath

    @staticmethod
    def get_defense_tree_move_prio_func_old(
            bot: EklipZBot,
            threat: ThreatObj,
            anyLeafIsSameDistAsThreat: bool = False,
            printDebug: bool = False
    ) -> typing.Callable[[Tile, typing.Any], typing.Any]:
        """Return an ordering-only leaf priority func for an already-built defensive gather forest."""
        if threat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(threat)
        threatenedTileDistMap = threat.armyAnalysis.aMap
        threatDistMap = threat.armyAnalysis.bMap
        threatDist = threatenedTileDistMap.raw[threat.path.start.tile.tile_index]

        shortestTiles = threat.armyAnalysis.shortestPathWay.tiles

        def move_closest_negative_value_func(curTile: Tile, currentPriorityObject):
            toTile = None
            lastIsntDelayable = False
            lastIsInterceptingIn1 = False
            lastNotInShortest = False
            lastRootHeur = 0
            lastNegClosenessToThreat = -1000
            lastArmy = 0
            rootDistToThreat = threatDistMap.raw[curTile.tile_index]
            depth = 0
            if currentPriorityObject is not None:
                lastIsntDelayable, lastIsInterceptingIn1, lastNotInShortest, lastRootHeur, lastNegClosenessToThreat, lastArmy, depth, rootDistToThreat, toTile = currentPriorityObject

            isMovable = curTile in threat.path.start.tile.movable
            isMovableToThreatButNotIntercepting = toTile != threat.path.start.tile and isMovable and threatenedTileDistMap.raw[curTile.tile_index] < threatDist

            closenessToThreat = threatenedTileDistMap.raw[curTile.tile_index]
            inShortest = curTile in shortestTiles
            if threatDist > closenessToThreat and inShortest:
                closenessToThreat = 0 - closenessToThreat

            isInterceptingIn1 = threatDistMap.raw[curTile.tile_index] == 2 and toTile is not None and threatDistMap.raw[toTile.tile_index] == 1

            if isMovableToThreatButNotIntercepting:
                closenessToThreat += 20
            elif isMovable:
                closenessToThreat = 0

            isntDelayableCity = anyLeafIsSameDistAsThreat or not curTile.isCity

            obj = (
                isntDelayableCity,
                isInterceptingIn1 or lastIsInterceptingIn1,
                not inShortest,
                0 - rootDistToThreat + depth,
                0 - closenessToThreat,
                curTile.army,
                depth + 1,
                rootDistToThreat,
                curTile,
            )
            if printDebug and curTile.player == bot.general.player:
                logbook.info(f'{curTile}: {obj}  (isMov {str(isMovable)[0]}, int1 {str(isInterceptingIn1)[0]}, short {str(inShortest)[0]}, mvNotInt {str(isMovableToThreatButNotIntercepting)[0]})')

            return obj

        return move_closest_negative_value_func

    @staticmethod
    def get_defense_tree_move_prio_func(
            bot: EklipZBot,
            threat: ThreatObj,
            anyLeafIsSameDistAsThreat: bool = False,
            printDebug: bool = False
    ) -> typing.Callable[[Tile, typing.Any], typing.Any]:
        """Return an ordering-only leaf priority func for an already-built defensive gather forest."""
        if threat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(threat)
        threatenedTileDistMap = threat.armyAnalysis.aMap
        threatDistMap = threat.armyAnalysis.bMap
        threatDist = threatenedTileDistMap.raw[threat.path.start.tile.tile_index]

        shortestTiles = threat.armyAnalysis.shortestPathWay.tiles
        threatDistMapRaw = threatDistMap.raw
        threatenedTileDistMapRaw = threatenedTileDistMap.raw
        startTile = threat.path.start.tile

        # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
        # at t425 the leaf ordering burned the turn feeding doomed city 8,7->7,7 while the main
        # stack's march 2,5->2,6 - the next step of the threat's own intercept-option route - lost
        # the tuple to every off-shortest-path leaf by construction. When a leaf move is both
        # gather progress and a step along a real intercept option's route it should outrank
        # off-route feeds: it converges the same army at the same threat while advancing a
        # collision route the interceptor already computed. Applies even to rejected options'
        # routes - this is ordering only, not a commitment to a fight the safety gate vetoed.
        interceptPathEdges: typing.Set[typing.Tuple[Tile, Tile]] = set()
        interceptPlan = bot.intercept_plans.get(threat.path.start.tile, None)
        if False and interceptPlan is not None:
            for interceptOption in interceptPlan.intercept_options.values():
                optionTiles = interceptOption.path.tileList
                for i in range(len(optionTiles) - 1):
                    interceptPathEdges.add((optionTiles[i], optionTiles[i + 1]))

        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling:
        # a gather hop that increases a close stack's distance from a live threatened
        # asset is a pull-BACK, not a gather - 'GathDefRaw-12,17@10,21: 13,19 -> 13,20'
        # walked the 104a recapture stack off a 2-turn merge onto city 13,17 while the
        # enemy sat adjacent to it on the threat path. A leaf within 3 of such an asset
        # whose hop lands further away is demoted below every non-pullback chain (a
        # demotion, not a veto - when every chain must pull back the best still wins).
        pullBackAssets: typing.Set[Tile] = set()
        for assetThreat in (bot.dangerAnalyzer.fastestThreat,
                            bot.dangerAnalyzer.fastestCityThreat,
                            bot.dangerAnalyzer.fastestAllyThreat,
                            bot.dangerAnalyzer.highestThreat):
            if (assetThreat is not None and assetThreat.path is not None
                    and assetThreat.path.tail.tile != threat.path.tail.tile):
                pullBackAssets.add(assetThreat.path.tail.tile)
        # friendly cities/generals adjacent to this threat's own path are still
        # contested even after the analyzer's tail choice moves on (13,17 dropped out
        # of the threat list once its garrison left, but the enemy still stood next to it).
        for threatPathTile in threat.path.tileSet:
            for pathAdj in threatPathTile.movable:
                if pathAdj.isObstacle or not bot._map.is_tile_friendly(pathAdj):
                    continue
                if (pathAdj.isCity or pathAdj.isGeneral) and pathAdj != threat.path.tail.tile:
                    pullBackAssets.add(pathAdj)
        assetDistRaws: typing.List[typing.Tuple[Tile, typing.Any]] = []
        for pullBackAsset in pullBackAssets:
            assetDistRaws.append((pullBackAsset, bot._map.distance_mapper.get_tile_dist_matrix(pullBackAsset).raw))

        def move_closest_negative_value_func(curTile: Tile, currentPriorityObject):
            toTile = None
            lastIsntDelayable = False
            lastIsInterceptingIn1 = False
            lastOnInterceptPath = False
            lastNotInShortest = False
            lastRootHeur = 0
            lastNegClosenessToThreat = -1000
            lastArmy = 0
            rootDistToThreat = threatDistMapRaw[curTile.tile_index]
            depth = 0
            if currentPriorityObject is not None:
                _lastPullsBack, lastIsntDelayable, lastIsInterceptingIn1, lastOnInterceptPath, lastNotInShortest, lastRootHeur, lastNegClosenessToThreat, lastArmy, depth, rootDistToThreat, toTile = currentPriorityObject

            isMovable = curTile in startTile.movable
            isMovableToThreatButNotIntercepting = toTile != startTile and isMovable and threatenedTileDistMapRaw[curTile.tile_index] < threatDist

            closenessToThreat = threatenedTileDistMapRaw[curTile.tile_index]
            inShortest = curTile in shortestTiles
            if threatDist > closenessToThreat and inShortest:
                closenessToThreat = 0 - closenessToThreat

            isInterceptingIn1 = threatDistMapRaw[curTile.tile_index] == 2 and toTile is not None and threatDistMapRaw[toTile.tile_index] == 1
            onInterceptPath = toTile is not None and (curTile, toTile) in interceptPathEdges

            pullsBackFromAsset = False
            if toTile is not None:
                for pullBackAsset, assetDistRaw in assetDistRaws:
                    # Tests/test_CityContestation.py::test_should_intercept_dual_city_and_general_threat_with_defensive_moves_and_good_intercept:
                    # a hop whose SOURCE is the asset itself is a sortie (13,17 -> 12,17
                    # marching the garrison out to meet the stack upstream), not a
                    # pull-back - demoting it removed the only winning intercept from the
                    # leaf order. Only hops from a nearby NON-asset tile that increase
                    # distance count (13,19 -> 13,20 walking off a 2-turn merge).
                    if curTile is pullBackAsset:
                        continue
                    curAssetDist = assetDistRaw[curTile.tile_index]
                    if curAssetDist <= 3 and assetDistRaw[toTile.tile_index] > curAssetDist:
                        pullsBackFromAsset = True
                        break

            if isMovableToThreatButNotIntercepting:
                closenessToThreat += 20
            elif isMovable:
                closenessToThreat = 0

            isntDelayableCity = anyLeafIsSameDistAsThreat or not curTile.isCity

            obj = (
                not pullsBackFromAsset,
                isntDelayableCity,
                isInterceptingIn1 or lastIsInterceptingIn1,
                onInterceptPath or lastOnInterceptPath,
                not inShortest,
                0 - rootDistToThreat + depth,
                0 - closenessToThreat,
                curTile.army,
                depth + 1,
                rootDistToThreat,
                curTile,
            )
            if printDebug and curTile.player == bot.general.player:
                logbook.info(f'{curTile}: {obj}  (isMov {str(isMovable)[0]}, int1 {str(isInterceptingIn1)[0]}, intP {str(onInterceptPath)[0]}, short {str(inShortest)[0]}, mvNotInt {str(isMovableToThreatButNotIntercepting)[0]}, pb {str(pullsBackFromAsset)[0]})')

            return obj

        return move_closest_negative_value_func

    @staticmethod
    def get_potential_threat_movement_negatives(bot: EklipZBot, targetTile: Tile | None = None) -> typing.Set[Tile]:
        """
        Based on an available potential threat path, determine if any tiles are not allowed to move because they would increase risk.

        @param targetTile: Optionally include the target tile that you are calculating moves AGAINST which will allow tile use that would otherwise be blocked if the target is part of the threat.

        @return:
        """
        potThreat = bot.dangerAnalyzer.fastestPotentialThreat
        potNegs = set()

        if potThreat is None:
            return potNegs

        if potThreat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(potThreat)

        if targetTile is not None and targetTile in potThreat.armyAnalysis.shortestPathWay.tiles:
            return potNegs

        threatArmy = bot.armyTracker.armies.get(potThreat.path.start.tile, None)

        if threatArmy is not None and not threatArmy.tile.visible:
            if potThreat.turns < 7 and bot.targetingArmy is None:
                logbook.info(f'get_potential_threat_movement_negatives setting targetingArmy to {str(threatArmy)} due to potential threat less than 7')
                bot.targetingArmy = threatArmy
            elif threatArmy.last_seen_turn < bot._map.turn - 4 and threatArmy.last_moved_turn < bot._map.turn - 1:
                return potNegs

        shortestSet = set()
        if targetTile is not None:
            targetAnalysis = ArmyAnalyzer(bot._map, bot.general, targetTile)
            shortestSet = targetAnalysis.shortestPathWay.tiles

        for tile in potThreat.path.tileList:
            if bot._map.is_tile_friendly(tile) and potThreat.threatValue + tile.army > potThreat.turns and tile not in shortestSet:
                if tile == bot.general or (bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles):
                    logbook.info(
                        f"POTENTIAL_THREAT_NEG_ADD target={targetTile} tile={tile} "
                        f"isGeneral={tile == bot.general} isExpansionPreferred={bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles} "
                        f"threatValue={potThreat.threatValue} tileArmy={tile.army} threatTurns={potThreat.turns} "
                        f"inShortestToTarget={tile in shortestSet}"
                    )
                potNegs.add(tile)

        return potNegs

    @staticmethod
    def check_defense_intercept_move(bot: EklipZBot, threat: ThreatObj) -> typing.Tuple[Move | None, Path | None, InterceptionOptionInfo | None, bool]:
        threatInterceptionPlan = bot.intercept_plans.get(threat.path.start.tile, None)
        isDelayed = False
        threatTile = threat.path.start.tile
        threatArmy = bot.get_army_at(threatTile)

        isNonAggressor = (bot._map.players[threat.threatPlayer].aggression_factor < 50 and not threatTile.visible)
        tileNotAttacking = (threatArmy.last_moved_turn < bot._map.turn - 2 or threatArmy.last_seen_turn < bot._map.turn - 2)
        if threat.threatPlayer != bot.targetPlayer and not bot._map.is_2v2 and (isNonAggressor or tileNotAttacking or threatArmy.last_seen_turn < bot._map.turn - 6):
            return None, None, None, False

        if threatInterceptionPlan is None or len(threatInterceptionPlan.intercept_options) == 0:
            with bot.perf_timer.begin_move_event(f'def solo interception @ {threat.path.start.tile}'):
                return BotDefense.check_kill_threat_only_defense_interception(bot, threat)

        interceptingOption: InterceptionOptionInfo | None = None
        interceptPath: TilePlanInterface | Path | None = None
        interceptPath, interceptingOption = BotDefense.get_defense_path_option_from_options_if_available(bot, threatInterceptionPlan, threat)
        if interceptPath is None:
            with bot.perf_timer.begin_move_event(f'def solo interception @ {threat.path.start.tile}'):
                return BotDefense.check_kill_threat_only_defense_interception(bot, threat)

        tookTooLong = interceptPath.length > threat.turns
        notEnoughDamageBlocked = False
        armyLeftOver = False
        abandoningContestedCity = False
        if interceptingOption is not None:
            abandoningContestedCity = interceptPath.start.tile in bot.win_condition_analyzer.city_analyzer.owned_contested_cities
            isDelayed = interceptingOption.requiredDelay > 0
            notEnoughDamageBlocked = False
            # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities:
            # same marginal-remnant allowance as the plan-path safety gate - a general-tail intercept
            # that leaves a <=5% remnant with defense turns left after it should not be bypassed.
            armyLeftOver = (threat.threatValue - interceptingOption.friendly_army_reaching_intercept > 0
                            and not BotDefense._defense_intercept_leaves_defensible_remnant(
                                threat,
                                interceptingOption.friendly_army_reaching_intercept,
                                interceptingOption.worst_case_intercept_moves))
            if threat.path.tail.tile.isGeneral:
                # TODO why was this here?
                # armyLeftOver = interceptingOption.intercepting_army_remaining > 0
                if tookTooLong or notEnoughDamageBlocked or armyLeftOver:
                    bot.viewInfo.add_info_line(
                        f'DEF int BYP: rem ar {interceptingOption.intercepting_army_remaining}, long {"T" if tookTooLong else "F"}, notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, {interceptPath}')
                    if SearchUtils.any_where(threatInterceptionPlan.threats, lambda t: not t.path.tail.tile.isGeneral):
                        with bot.perf_timer.begin_move_event(f'def solo interception @ {threat.path.start.tile}'):
                            return BotDefense.check_kill_threat_only_defense_interception(bot, threat)
                    return None, None, None, False
            elif abandoningContestedCity:
                bot.info(f'DEF int aband skip... long {"T" if tookTooLong else "F"}: incl{interceptingOption}')
                bot.info(f'    notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, abandContest {"T" if abandoningContestedCity else "F"}, {interceptPath}')
                return None, None, None, False

        bot.viewInfo.color_path(PathColorer(
            interceptPath, 1, 1, 1,
        ))
        intOptInfo = ''
        if interceptingOption:
            intOptInfo = f' {interceptingOption}'
        mv = BotPathingUtils.get_first_path_move(bot, interceptPath)
        if BotRepetition.detect_repetition(bot, mv, 6, 3):
            bot.info(f'DEF int REP SKIP... long {"T" if tookTooLong else "F"}: incl{intOptInfo}')
            bot.info(f'    notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, abandContest {"T" if abandoningContestedCity else "F"}, {interceptPath}')
            mv = None
        elif BotRepetition.detect_repetition(bot, mv, 4, 2):
            bot.curPath = interceptPath.get_subsegment(3)
            bot.info(f'DEF int REP long {"T" if tookTooLong else "F"}: incl{intOptInfo}')
            bot.info(f'    notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, abandContest {"T" if abandoningContestedCity else "F"}, {interceptPath}')
        else:
            bot.info(f'DEF int long {"T" if tookTooLong else "F"}: incl{intOptInfo}')
            bot.info(f'    notBlock {"T" if notEnoughDamageBlocked else "F"}, armyLeft {"T" if armyLeftOver else "F"}, abandContest {"T" if abandoningContestedCity else "F"}, {interceptPath}')

        if mv is None:
            return None, None, None, False

        mvNext = mv.dest
        threatNext = threat.path.start.next.tile
        isMissing = bot.board_analysis.intergeneral_analysis.aMap.raw[mvNext.tile_index] > bot.board_analysis.intergeneral_analysis.aMap.raw[threatNext.tile_index]
        if isMissing:
            isMissing = mvNext not in threatNext.movable
        if threat.threatType == ThreatType.Kill and isMissing:
            # Tests/test_Defense.py::DefenseTests.test_should_take_certified_intercept_despite_missing_threat_next:
            # a certified interception option already proves the threat can be caught within its
            # deadline with enough friendly army arriving, even when this turn's move does not step
            # onto the threat's immediate next square (a multi-turn catch-up). Do not reject it
            # merely for the geometric miss; uncertified, delayed, or late options still bypass.
            #
            # InterceptionOptionInfo.worst_case_intercept_moves / friendly_army_reaching_intercept are
            # computed against the plan's best_enemy_threat, which in a mixed-threat plan can be a
            # higher-value CITY threat rather than this general-kill threat - a city catch does NOT
            # certify a general catch. Recompute the collision against THIS actual threat at this rare
            # gate so only a real catch of this threat certifies the move.
            hasCatchCertificate = False
            actualWorstCaseInterceptTurn = -1
            actualFriendlyArmyAtIntercept = -1
            if interceptingOption is not None and interceptingOption.requiredDelay == 0 and isinstance(interceptPath, Path):
                collisionResult = bot.army_interceptor._get_result_of_executing_paths_to_intercept_point(
                    threatInterceptionPlan,
                    threat,
                    interceptPath,
                    bot.timings.get_turns_left_in_cycle(bot._map.turn))
                actualWorstCaseInterceptTurn = collisionResult.worst_case_intercept_turn
                actualFriendlyArmyAtIntercept = collisionResult.friendly_army_at_intercept
                hasCatchCertificate = (
                    actualWorstCaseInterceptTurn <= threat.turns
                    and actualFriendlyArmyAtIntercept >= threat.threatValue)
            if hasCatchCertificate:
                bot.info(
                    f'DEF int MISS OVERRIDE: {mv} misses threatNext {threatNext} but intercept is certified vs ACTUAL threat: '
                    f'wct={actualWorstCaseInterceptTurn} <= threat.turns={threat.turns} deadline, '
                    f'army={actualFriendlyArmyAtIntercept} >= threatValue={threat.threatValue}, '
                    f'requiredDelay={interceptingOption.requiredDelay}')
            else:
                bot.viewInfo.add_info_line(
                    f'DEF int BYP: {mv} would miss threatNext {threatNext}')
                return None, None, None, False

        return mv, interceptPath, interceptingOption, isDelayed

    @staticmethod
    def replace_bad_gather_defense_move_with_direct_threat_move(bot: EklipZBot, threat: ThreatObj, move: Move | None) -> Move | None:
        if move is None:
            return None

        threatTile = threat.path.start.tile
        # Tests/test_FFA.py::FFATests.test_should_defend_general_during_ffa_all_in
        # (HSio7TqPf t344): a direct attack on the threat source is only a
        # replacement when it actually KILLS - 13a city-stack 6,3 attacking the
        # 28a stack at 6,4 loses the stack AND drops the city to 1a (the doomed
        # 6,4->6,3 city tail then falls for free), while the gather's original
        # 6,3->5,3 block sits on the kill path and forces the enemy to fight
        # through it. When we cannot take the tile, keep the gather's move.
        attackArmy = move.source.army // 2 if move.move_half else move.source.army - 1
        if (move.source in threatTile.movable and move.dest != threatTile
                and attackArmy > threatTile.army):
            badMove = move
            goodMove = Move(move.source, threatTile, move.move_half)
            bot.info(f'GathDef replacing bad {badMove} with {goodMove} direct')
            return goodMove

        return move

    @staticmethod
    def check_defense_hybrid_intercept_moves(bot: EklipZBot, threat: ThreatObj, defensePlan: typing.List[GatherTreeNode], missingDefense: int, defenseNegatives: typing.Set[Tile]) -> typing.Tuple[Move | None, Path | None, bool, typing.List[GatherTreeNode]]:
        """
        Returns [replacementMove, replacementPath, isDelayed, updatedDefenseNodes]

        @param threat:
        @param defensePlan:
        @param missingDefense:
        @param defenseNegatives:
        @return:
        """
        threatInterceptionPlan = bot.intercept_plans.get(threat.path.start.tile, None)

        curDefensePlan = defensePlan
        achievedDefense = sum(int(n.value) for n in defensePlan)
        defenseTurns = sum(n.gatherTurns for n in defensePlan)
        totalToSurvive = achievedDefense + missingDefense

        isDelayed = False
        if threatInterceptionPlan is None or len(threatInterceptionPlan.intercept_options) == 0:
            return None, None, isDelayed, defensePlan

        bestOpt = None
        bestEcon = 0.0
        bestAchievedDefense = achievedDefense
        bot.info(f'  def HYBR int base defense {achievedDefense} in {defenseTurns}t (to survive {totalToSurvive} missing def {missingDefense})')
        bestTurns = defenseTurns
        bestSurvives = missingDefense <= 0
        isGeneralThreat = threat.path.tail.tile.isGeneral
        bestRemainingDefense = defensePlan

        for distance, opt in sorted(threatInterceptionPlan.intercept_options.items()):
            if opt.path.start.tile in threat.path.tileSet:
                continue
            if distance != opt.path.length:
                bot.info(f' - HYBR recap int {distance}t {opt.length}o {opt.recapture_turns}r {opt.path.length}l  {opt.best_case_intercept_moves}bc  {opt}')
                continue
            else:
                bot.info(f' + HYBR recap int {distance}t {opt.length}o {opt.recapture_turns}r {opt.path.length}l  {opt.best_case_intercept_moves}bc  {opt}')

            gatherTreenNodesClone = GatherTreeNode.clone_nodes(defensePlan)
            currentAchievedDefense = achievedDefense
            currentGatherTurns = defenseTurns
            currentTotalToSurvive = totalToSurvive

            tookTooLong = opt.length > threat.turns
            if isGeneralThreat:
                if tookTooLong:
                    continue

            forcePrune = opt.tileSet.copy()
            forcePrune.difference_update(n.tile for n in defensePlan)
            turns, val, pruned = Gather.prune_mst_to_turns_with_values(gatherTreenNodesClone, threat.turns - opt.worst_case_intercept_moves, bot.general.player, allowNegative=True, preferPrune=forcePrune, forcePrunePreferPrune=True)
            currentAchievedDefense = val + opt.friendly_army_reaching_intercept
            currentGatherTurns = turns + opt.worst_case_intercept_moves
            betterVt = (currentAchievedDefense > totalToSurvive and currentAchievedDefense / currentGatherTurns > bestAchievedDefense / bestTurns)
            if currentAchievedDefense >= bestAchievedDefense or betterVt:
                bot.info(f'  HYBR int {opt}:')
                bot.info(f'     {currentAchievedDefense:.1f} > {bestAchievedDefense:.1f} ({currentGatherTurns}t vs {bestTurns}t) or {currentAchievedDefense / currentGatherTurns:.2f}vt > {bestAchievedDefense / bestTurns:.2f}vt (w pruned def {val:.1f}/{turns}t {0 if turns == 0.0 else val / turns:.2f}vt)')

                bestTurns = currentGatherTurns
                bestAchievedDefense = currentAchievedDefense
                bestSurvives = bestAchievedDefense >= totalToSurvive
                bestRemainingDefense = pruned
                bestOpt = opt
            elif DebugHelper.IS_DEBUGGING:
                bot.info(f' -HYBR int incl{opt}:')
                bot.info(f'     {currentAchievedDefense:.1f} < {bestAchievedDefense:.1f} ({currentGatherTurns}t vs {bestTurns}t)  and {currentAchievedDefense / currentGatherTurns:.2f}vt < {bestAchievedDefense / bestTurns:.2f}vt (w pruned def {val:.1f}/{turns}t {0 if turns == 0.0 else val / turns:.2f}vt)')

        if bestOpt is not None:
            bot.viewInfo.color_path(PathColorer(
                bestOpt.path, 1, 1, 1,
            ))
            intOptInfo = f' {bestOpt}'
            bot.info(f'DEF HYBR int incl{intOptInfo}: {bestAchievedDefense:.1f}a in {bestTurns}t')

            return BotPathingUtils.get_first_path_move(bot, bestOpt.path), bestOpt.path, isDelayed, bestRemainingDefense

        return None, None, False, bestRemainingDefense

    @staticmethod
    def get_enemy_probable_attack_path(bot: EklipZBot, enemyPlayer: int) -> Path | None:
        teams = bot._map.team_ids_by_player_index
        enTeam = teams[enemyPlayer]
        frTeam = teams[bot.general.player]
        flankMatRaw = bot.board_analysis.flankable_fog_area_matrix.raw
        def valFunc(curTile: Tile, prioObj):
            (dist, negArmySum, sumX, sumY, goalIncrement) = prioObj
            if not flankMatRaw[curTile.tile_index]:
                return None
            if teams[curTile.player] != enTeam:
                return None
            if curTile.visible:
                return None

            return (0 - negArmySum, -dist, sumX, sumY)

        def priorityFunc(nextTile, currentPriorityObject):
            (dist, negArmySum, sumX, sumY, goalIncrement) = currentPriorityObject
            dist += 1

            if teams[nextTile.player] == enTeam:
                negArmySum -= nextTile.army
            negArmySum += 1
            negArmySum -= goalIncrement
            return dist, negArmySum, sumX + nextTile.x, sumY + nextTile.y, goalIncrement

        genSet = set()
        genSet.update(bot.player.tiles)

        genTargs = []
        if bot.general is None:
            raise AssertionError("bot general was None somehow?")
        genTargs.append(bot.general)

        for teammate in bot._map.teammates:
            # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_magician_army_into_nothing_when_it_clearly_moved_up_into_fog -
            # player.dead lags one turn behind a general capture (score-diff leftGame protocol), while players[].general
            # is cleared immediately. A just-captured teammate still reports dead=False with general=None for one turn,
            # so the general itself must be checked before use as a search target.
            if not bot._map.players[teammate].dead and bot._map.players[teammate].general is not None:
                genSet.update(bot._map.players[teammate].tiles)
                genTargs.append(bot._map.players[teammate].general)

        searchLen = 15
        if bot.shortest_path_to_target_player is not None:
            searchLen = bot.shortest_path_to_target_player.length + 1

        startTiles = {}
        for tile in genTargs:
            dist = 0
            negArmySum = goalIncrement = 0

            startTiles[tile] = ((dist, negArmySum, tile.x, tile.y, goalIncrement), 0)

        enPath = SearchUtils.breadth_first_dynamic_max(
            bot._map,
            startTiles,
            valFunc,
            0.1,
            searchLen,
            priorityFunc=priorityFunc,
            noNeutralCities=True,
            noNeutralUndiscoveredObstacles=True,
            negativeTiles=genSet,
            searchingPlayer=enemyPlayer,
            ignoreNonPlayerArmy=True,
            noLog=True)
        if enPath is None or enPath.length < 3:
            return None

        enPath = enPath.get_reversed()
        enPath.calculate_value(enemyPlayer, bot._map.team_ids_by_player_index, genSet, ignoreNonPlayerArmy=True)
        bot.viewInfo.color_path(
            PathColorer(
                enPath,
                255, 190, 120,
                alpha=255,
                alphaDecreaseRate=1
            )
        )

        return enPath

    @staticmethod
    def _get_defensive_spanning_tree(
            bot: EklipZBot,
            negativeTiles: TileSet,
            gatherPrioMatrix: MapMatrixInterface[float] | None = None,
            use_cities_in_play_only: bool = True,
            require_min_distance: bool = False
    ) -> typing.Set[Tile]:
        includes = [bot.general]
        if BotComms.is_2v2_teammate_still_alive(bot):
            includes.append(bot.teammate_general)

        distLimit = 50
        if bot.sketchiest_potential_inbound_flank_path:
            distLimit = bot.distance_from_general(bot.sketchiest_potential_inbound_flank_path.tail.tile) - 2
        else:
            dists = [bot.distance_from_general(t) for t in bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles if not t.visible]
            if len(dists) > 0:
                distLimit = min(dists)

        if use_cities_in_play_only:
            # Use cities_in_play from cityAnalyzer if available, which filters out cities
            # that are further from the enemy general than our general is from the enemy general
            # The shared central defense filter decides which friendly cities are worth defending here.
            citiesInPlay = BotCentralDefense._get_central_defense_cities_in_play(bot)
            if citiesInPlay:
                for c in citiesInPlay:
                    # gDist = bot.distance_from_general(c)
                    # spDist = bot.board_analysis.shortest_path_distances.raw[c.tile_index]
                    # bot.info(f'  DEBUC c{c}  g{gDist}  sp{spDist}  sum{gDist+spDist}  limit{distLimit}  include=True  from {bot.sketchiest_potential_inbound_flank_path.tail.tile if bot.sketchiest_potential_inbound_flank_path is not None else "None"}')
                    includes.append(c)
            else:
                # Fall back to all cities if cityAnalyzer not available
                if BotComms.is_2v2_teammate_still_alive(bot):
                    includes.extend(bot._map.players[bot.teammate].cities)
                includes.extend(bot._map.players[bot.general.player].cities)
        else:
            # Use ALL friendly cities (except contested enemy cities)
            if BotComms.is_2v2_teammate_still_alive(bot):
                includes.extend(bot._map.players[bot.teammate].cities)
            includes.extend(bot._map.players[bot.general.player].cities)

        limit = 12 if not use_cities_in_play_only else 3
        if len(includes) > limit:
            includes = sorted(includes, key=lambda c: bot.territories.territoryDistances[bot.targetPlayer].raw[c.tile_index])[:limit]
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_complete_defensive_economy_gather_around_general:
            # Keep the selected endpoints, but seed the connected span at our general if the cap omitted it.
            if bot.general not in includes:
                includes.insert(0, bot.general)

        distLimit = max(distLimit, int(max(bot.distance_from_general(t) for t in includes) * 1.5))

        if distLimit > 50:
            bot.info(f'defensive spanning tree using higher distLimit {distLimit}')

        banned = MapMatrixSet(bot._map)
        for t in bot._map.get_all_tiles():
            if not t.visible:
                banned.raw[t.tile_index] = True

        spanningTreeTiles, unconnectableTiles = MapSpanningUtils.get_max_gather_spanning_tree_set_from_tile_lists(
            bot._map,
            includes,
            banned,
            negativeTiles,
            maxTurns=distLimit,
            gatherPrioMatrix=gatherPrioMatrix,
            searchingPlayer=bot.general.player,
            require_min_distance=require_min_distance,
        )

        if unconnectableTiles:
            bot.viewInfo.add_targeted_tiles_with_legend(unconnectableTiles, 'Unconnectable to defense span', TargetStyle.PURPLE, radiusReduction=1)

        return spanningTreeTiles

    @staticmethod
    def general_move_safe(bot: EklipZBot, target, move_half=False):
        dangerTiles = BotDefense.get_general_move_blocking_tiles(bot, target, move_half)
        return len(dangerTiles) == 0

    @staticmethod
    def check_fog_risk(bot: EklipZBot):
        bot.high_fog_risk = False
        if bot.targetPlayer == -1:
            return

        cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
        cycleTurnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)

        defenseWorth = BotStateQueries.get_player_army_amount_on_tiles(bot, bot.defensive_spanning_tree, bot.general.player)
        pushRiskTurns = max(1, cycleTurnsLeft - len(bot.defensive_spanning_tree))
        bot.fog_risk_amount = 0

        oppStats = bot.opponent_tracker.get_current_cycle_stats_by_player(bot.targetPlayer)
        enGathAmt = 0
        if oppStats is not None:
            fogRisk = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, inTurns=pushRiskTurns)
            enGathAmt = oppStats.approximate_army_gathered_this_cycle
            bot.fog_risk_amount = fogRisk

        numFog = BotPathingUtils.get_undiscovered_count_on_path(bot, bot.shortest_path_to_target_player)
        if numFog > len(bot.defensive_spanning_tree) // 2:
            # TODO why was this even fucking added? I am trying to understand why we'd choose not to defend just because we didn't explore where the enemy general is? the fuck?
            bot.viewInfo.add_info_line(f'WOULD HAVE bypassed fog risk due to unknown path {numFog} vs {len(bot.defensive_spanning_tree) // 2}')
            # return

        if bot.fog_risk_amount > 0:
            if cycleTurnsLeft > bot.shortest_path_to_target_player.length + 5 and bot.fog_risk_amount > defenseWorth and bot._map.turn > 80:
                bot.viewInfo.add_info_line(f'high fog risk, fog_risk_amount {bot.fog_risk_amount} in {pushRiskTurns} (gath {enGathAmt}) vs {defenseWorth} - {cycleTurnsLeft} vs len {bot.target_player_gather_path.length}')
                bot.high_fog_risk = True
                if bot.win_condition_analyzer.is_winning_and_defending_economic_lead_wont_lose_economy():
                    bot.viewInfo.add_info_line(
                        f'ECON_DEF is_winning_and_defending_economic_lead_wont_lose_economy')
                    bot.defend_economy = True
                return

            bot.viewInfo.add_info_line(f'NOT fog risk, fog_risk_amount {bot.fog_risk_amount} in {pushRiskTurns} (gath {enGathAmt}) vs {defenseWorth} - {cycleTurnsLeft} vs len {bot.target_player_gather_path.length}')

    @staticmethod
    def get_general_move_blocking_tiles(bot: EklipZBot, target: Tile, move_half=False):
        blockingTiles = []

        dangerPaths = BotDefense.get_danger_paths(bot, move_half)

        for dangerPath in dangerPaths:
            dangerTile = dangerPath.start.tile
            genDist = bot._map.euclidDist(dangerTile.x, dangerTile.y, bot.general.x, bot.general.y)
            dangerTileIsTarget = target.x == dangerTile.x and target.y == dangerTile.y
            if dangerTileIsTarget:
                logbook.info(
                    f"ALLOW Enemy tile {dangerTile.x},{dangerTile.y} allowed due to dangerTileIsTarget {dangerTileIsTarget}.")
                continue

            dangerTileForwardMoves = SearchUtils.where(
                dangerTile.movable,
                lambda t: bot.distance_from_general(dangerTile) > bot.distance_from_general(t))

            dangerTileCanOnlyMoveToIntercept = (len(dangerTileForwardMoves) == 1 and genDist > bot._map.euclidDist(dangerTile.x, dangerTile.y, target.x, target.y))

            targetBlocksDangerTile = (
                    (bot.general.x == target.x and bot.general.x == dangerTile.x)
                    or (bot.general.y == target.y and bot.general.y == dangerTile.y)
                    or dangerTileCanOnlyMoveToIntercept
            )

            if targetBlocksDangerTile:
                logbook.info(
                    f"ALLOW Enemy tile {dangerTile.x},{dangerTile.y} allowed due to targetBlocksDangerTile {targetBlocksDangerTile}.")
                continue

            blockingTiles.append(dangerTile)
            logbook.info(
                f"BLOCK Enemy tile {dangerTile.x},{dangerTile.y} is preventing king moves. NOT dangerTileIsTarget {dangerTileIsTarget} or targetBlocksDangerTile {targetBlocksDangerTile}")

        return blockingTiles

    @staticmethod
    def get_danger_tiles(bot: EklipZBot, move_half=False) -> typing.Set[Tile]:
        dangerPaths = BotDefense.get_danger_paths(bot, move_half)

        dangerTiles = set()
        for dangerPath in dangerPaths:
            if dangerPath is not None:
                dangerTiles.update(SearchUtils.where(dangerPath.tileList, lambda t: bot._map.is_tile_enemy(t) and t.army > 2))

        logbook.info(f'get_danger_tiles: returning {len(dangerTiles)} dangerTiles: {[str(t) for t in dangerTiles]}')
        return dangerTiles

    @staticmethod
    def get_danger_paths(bot: EklipZBot, move_half=False) -> typing.List[Path]:
        thresh = 3
        if move_half:
            thresh = bot.general.army - bot.general.army // 2 + 2

        logbook.info(f'get_danger_paths: general={bot.general} general.army={bot.general.army} thresh={thresh} move_half={move_half} fastestThreat={bot.dangerAnalyzer.fastestThreat} fastestThreat.turns={bot.dangerAnalyzer.fastestThreat.turns if bot.dangerAnalyzer.fastestThreat else None}')

        dangerPaths = []
        if bot.targetPlayer != -1:
            dangerPath = SearchUtils.dest_breadth_first_target(bot._map, bot.general.movable, targetArmy=thresh, maxTime=0.1, maxDepth=1, searchingPlayer=bot.targetPlayer, ignoreGoalArmy=False)
            if dangerPath is not None:
                logbook.info(f'get_danger_paths: found dangerPath={dangerPath}')
                dangerPaths.append(dangerPath)
                altSet = dangerPath.tileSet.copy()

                altPath = SearchUtils.dest_breadth_first_target(bot._map, bot.general.movable, negativeTiles=altSet, targetArmy=thresh, maxTime=0.1, maxDepth=1, searchingPlayer=bot.targetPlayer, ignoreGoalArmy=False)
                if altPath is not None:
                    logbook.info(f'get_danger_paths: found altPath1={altPath}')
                    dangerPaths.append(altPath)
                    altSet.discard(altPath.start.tile)

                altSet.discard(dangerPath.start.tile)

                altPath = SearchUtils.dest_breadth_first_target(bot._map, bot.general.movable, negativeTiles=altSet, targetArmy=thresh, maxTime=0.1, maxDepth=1, searchingPlayer=bot.targetPlayer, ignoreGoalArmy=False)
                if altPath is not None and str(altPath) != str(dangerPath):
                    logbook.info(f'get_danger_paths: found altPath2={altPath}')
                    dangerPaths.append(altPath)

        for mv in bot.general.movable:
            if bot._map.is_tile_enemy(mv) and mv.army >= thresh:
                path = Path()
                path.add_next(mv)
                path.add_next(bot.general)
                logbook.info(f'get_danger_paths: found movable enemy threat {mv} army={mv.army}')
                dangerPaths.append(path)

        for dangerPath in dangerPaths:
            bot.info(f'DBG: DangerPath {dangerPath}')

        return dangerPaths

    @staticmethod
    def determine_should_defend_ally(bot: EklipZBot) -> bool:
        threat = bot.dangerAnalyzer.fastestAllyThreat

        if bot.teammate_communicator is not None:
            if bot.teammate_communicator.is_defense_lead:
                return True

        allowComms = threat.path.start.tile.visible

        teammateSelfSavePathShort = BotDefense.get_best_defense(bot,
            threat.path.tail.tile,
            threat.turns - 3,
            threat.path.tileList)
        if teammateSelfSavePathShort is not None:
            logbook.info(
                f"  threatVal {threat.threatValue}, teammateSelfSavePathShort {str(teammateSelfSavePathShort)}")
            if threat.threatValue < teammateSelfSavePathShort.value:
                if allowComms:
                    BotComms.send_teammate_communication(bot,
                        f"|  Need {threat.threatValue} @ you in {threat.turns} moves. Expecting you to block by yourself with pinged tile.",
                        threat.path.start.tile,
                        detectionKey='allyDefense',
                        cooldown=10)
                    BotComms.send_teammate_tile_ping(bot, threat.path.tail.tile, cooldown=10)
                    BotComms.send_teammate_tile_ping(bot, teammateSelfSavePathShort.start.next.tile, cooldown=10)
                return False

        teammateSelfSavePath = BotDefense.get_best_defense(bot,
            threat.path.tail.tile,
            threat.turns - 1,
            threat.path.tileList)
        if teammateSelfSavePath is not None:
            logbook.info(
                f"  threatVal {threat.threatValue}, teammateSelfSavePath {str(teammateSelfSavePath)}")
            if threat.threatValue < teammateSelfSavePath.value:
                if allowComms:
                    BotComms.send_teammate_communication(bot,
                        f"-- Need {threat.threatValue} @ you in {threat.turns} moves. You may barely manage. Protecting you just in case.",
                        detectionKey='allyDefenseBarely',
                        cooldown=10)
                    BotComms.send_teammate_tile_ping(bot, threat.path.tail.tile, cooldown=10)
                    BotComms.send_teammate_tile_ping(bot, teammateSelfSavePath.start.next.tile, cooldown=10)
                return True
            else:
                if allowComms:
                    BotComms.send_teammate_communication(bot,
                        f"---Need {threat.threatValue} @ you in {threat.turns} moves. You may be unable to save yourself by {threat.threatValue - teammateSelfSavePath.value} army, trying to help.",
                        threat.path.start.tile,
                        detectionKey='allyDefense',
                        cooldown=10)
                    if teammateSelfSavePath.start.tile.lastMovedTurn < bot._map.turn - 1:
                        BotComms.send_teammate_tile_ping(bot, teammateSelfSavePath.start.tile, cooldown=10, cooldownKey='allyDefensePing')
                return True

        if allowComms:
            BotComms.send_teammate_communication(bot,
                f"---Need {threat.threatValue} @ you in {threat.turns} moves. You have no defense, trying to defend you.",
                threat.path.start.next.tile,
                detectionKey='allyDefense',
                cooldown=10)
            BotComms.send_teammate_tile_ping(bot, threat.path.tail.tile, cooldown=10, cooldownKey='allyDefensePing')
        return True

    @staticmethod
    def get_approximate_fog_risk_deficit(bot: EklipZBot) -> int:
        cycleTurnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)

        pathWorth = BotStateQueries.get_player_army_amount_on_path(bot, bot.shortest_path_to_target_player, bot.general.player)
        teams = bot._map.team_ids_by_player_index
        team = teams[bot.player.index]
        altWorth = sum(t.army for t in bot.defensive_spanning_tree if teams[t.player] == team)
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # the fog push needs cycleTurnsLeft - path length turns to arrive; zeroing this
        # hid the t710 deathball risk entirely and let city quick-caps bypass the defense.
        pushRiskTurns = max(0, cycleTurnsLeft - bot.shortest_path_to_target_player.length)

        if bot.targetPlayer != -1:
            fogRisk = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, inTurns=pushRiskTurns, cityLimit=3)
            deficit = fogRisk - max(pathWorth, altWorth) - pushRiskTurns // 2
            bot.viewInfo.add_stats_line(f'fog risk deficit {deficit} based on fogRisk {fogRisk} (our path {pathWorth}, tree {altWorth}) in turns {pushRiskTurns}')
            return deficit

        return 0

    @staticmethod
    def should_abandon_king_defense(bot: EklipZBot) -> bool:
        return bot._map.remainingPlayers == 2 and not bot.opponent_tracker.winning_on_economy(byRatio=bot.behavior_losing_on_economy_skip_defense_threshold)

    @staticmethod
    def should_defend_economy(bot: EklipZBot, defenseTiles: typing.Set[Tile]):
        if bot._map.remainingPlayers > 2:
            return False
        if bot.targetPlayer == -1:
            return False

        alreadyDefEconomy = bot.defend_economy

        if bot.targetPlayerObj.last_seen_move_turn < bot._map.turn - 100:
            bot.viewInfo.add_info_line(f'ignoring econ defense against afk player')
            return False

        genPlayer = bot._map.players[bot.general.player]

        if BotDefense.check_should_defend_economy_based_on_large_tiles(bot):
            bot.defend_economy = True
            return True

        if BotDefense.check_should_defend_economy_based_on_cycle_behavior(bot, defenseCriticalTileSet=defenseTiles):
            bot.viewInfo.add_info_line(f'DEF ECON BASED ON CYCLE BEHAVIOR')
            bot.defend_economy = True
            if not bot.was_defending_economy:
                # bot.currently_forcing_out_of_play_gathers = True
                bot.timings = BotTimings.get_timings(bot)
            return True

        if bot.timings.get_turn_in_cycle(bot._map.turn) < bot.timings.launchTiming:
            if (
                    bot.army_out_of_play
                    and not bot.opponent_tracker.winning_on_army(byRatio=1.5)
                    and bot.opponent_tracker.winning_on_economy(byRatio=1.2, offset=-10, cityValue=25)
                    and genPlayer.tileCount < 120
                    and not bot.flanking
            ):
                requirementRatio = 0.8
                if bot.was_defending_economy:
                    requirementRatio = 0.9

                required = bot.fog_risk_amount * requirementRatio

                totalDefensive = 0
                totalDefensiveHeld = 0
                defenseTreeBackToFront = sorted(bot.defensive_spanning_tree, key=lambda t: bot.territories.territoryTeamDistances[bot.targetPlayerObj.team].raw[t.tile_index], reverse=True)
                for tile in defenseTreeBackToFront:
                    if totalDefensive < required:
                        defenseTiles.add(tile)
                        bot.viewInfo.add_targeted_tile(tile, TargetStyle.WHITE)
                        totalDefensiveHeld += tile.army

                    totalDefensive += tile.army

                if totalDefensive > required:
                    bot.viewInfo.add_info_line(f'BYP DEF W HELD TILES {totalDefensiveHeld} ({totalDefensive} total) vs {required:.0f}')
                    return False

                bot.defend_economy = True

                if not bot.currently_forcing_out_of_play_gathers:
                    bot.currently_forcing_out_of_play_gathers = True
                    bot.timings = BotTimings.get_timings(bot)

                return True
            else:
                bot.currently_forcing_out_of_play_gathers = False

        winningText = "first 100 still, no winning calc"
        if bot._map.turn >= 100:
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
            # ramp the defend-economy winning-on-econ gate from 1.0 at cycle start up to 1.1 by
            # mid-cycle: early-cycle fog pushes are the most likely to be committed all-ins, so a
            # bare econ lead should trigger defense then; late-cycle we keep the old 1.1 margin.
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
            # ramp the defend-economy winning-on-econ gate from 1.0 at cycle start up to 1.1 by
            # mid-cycle: early-cycle fog pushes are the most likely to be committed all-ins, so a
            # bare econ lead should trigger defense then; late-cycle we keep the old 1.1 margin.
            econRatio = 1.0 + 0.1 * min(1.0, bot.timings.get_turn_in_cycle(bot._map.turn) / max(1, bot.timings.cycleTurns // 2))
            skipDefAfterArmyRatio = 1.42
            # 20 turns left in cycle should be -5
            enemyCatchUpOffset = -(min(20, abs(bot._map.remainingCycleTurns - 20))) - 5

            winningEcon = bot.opponent_tracker.winning_on_economy(econRatio, cityValue=25, againstPlayer=bot.targetPlayer, offset=enemyCatchUpOffset)
            winningArmy = bot.opponent_tracker.winning_on_army(skipDefAfterArmyRatio)

            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
            # distance was pathLen//4+1 (~5): a radius-5 blob around the whole inter-general path
            # counted scattered leaf armies as far away as 9,15 as 'army near the general'. Only
            # army on or one step off the corridor can reach it within a turn, so restrict to 1.
            playerArmyNearGeneral = BotCombatQueries.sum_friendly_army_near_or_on_tiles(bot, bot.shortest_path_to_target_player.tileList, distance=1)
            armyThresh = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, 5, inTurns=1)
            hasEnoughArmyNearGeneral = playerArmyNearGeneral > armyThresh

            bot.defend_economy = winningEcon and (not winningArmy or not hasEnoughArmyNearGeneral)
            info = f'woe{econRatio:.2f} (eCat {enemyCatchUpOffset}) {str(winningEcon)[0]}, woa{skipDefAfterArmyRatio} {str(winningArmy)[0]}, enough_near_gen{playerArmyNearGeneral}/{armyThresh} {str(hasEnoughArmyNearGeneral)[0]}'
            if bot.defend_economy:
                if not hasEnoughArmyNearGeneral and winningArmy:
                    bot.viewInfo.add_info_line("FORCING MAX GATHER TIMINGS BECAUSE NOT ENOUGH ARMY NEAR GEN AND DEFENDING ECONOMY")
                    bot.timings.split = bot.timings.cycleTurns
                logbook.info(
                    f"\n\nDEF ECONOMY! winning_on_econ({econRatio:.2f}) {str(winningEcon)[0]}, on_army({skipDefAfterArmyRatio}) {str(winningArmy)[0]}, enough_near_gen({playerArmyNearGeneral}/{armyThresh}) {str(hasEnoughArmyNearGeneral)[0]}")
                winningText = f"! {info}"
            elif alreadyDefEconomy:
                logbook.info(
                    f"\n\nDEFENDING ECONOMY due to SOMEONE ELSE? w_econ(rat {econRatio:.2f} eCat {enemyCatchUpOffset}) {str(winningEcon)[0]}, on_army({skipDefAfterArmyRatio}) {str(winningArmy)[0]}, enough_near_gen({playerArmyNearGeneral}/{armyThresh}) {str(hasEnoughArmyNearGeneral)[0]}")
                winningText = f"? {info}"
                bot.defend_economy = True
            else:
                logbook.info(
                    f"\n\nNOT DEFENDING ECONOMY? w_econ(rat {econRatio:.2f} eCat {enemyCatchUpOffset}) {str(winningEcon)[0]}, on_army({skipDefAfterArmyRatio}) {str(winningArmy)[0]}, enough_near_gen({playerArmyNearGeneral}/{armyThresh}) {str(hasEnoughArmyNearGeneral)[0]}")
                winningText = f"  {info}"

        bot.viewInfo.add_stats_line(winningText)
        bot.viewInfo.addlTimingsLineText = winningText

        return bot.defend_economy

    @staticmethod
    def check_should_defend_economy_based_on_cycle_behavior(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> bool:
        bot.likely_kill_push = False

        if BotTargeting.is_ffa_situation(bot):
            return False

        halfDist = bot.shortest_path_to_target_player.length - bot.shortest_path_to_target_player.length // 2

        oppArmy = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, logContext='check_should_def_eco_on_cycle_behav')

        threatPath = bot.target_player_gather_path

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # the visible enemy attack path army must inflate oppArmy before the enGathered early-out;
        # once the deathball emerged from fog the raw fog risk collapsed (155 -> 30) and the
        # 'fogRisk < en gathered' early return disengaged all defensive play on t739-747 while the
        # visible 190-army stack walked the city row.
        enPath = None
        enemyAttackPathVal = 0
        enemyAttackPathEnOrFogTiles = 0.0
        if bot.enemy_attack_path is not None:
            enPath = bot.enemy_attack_path.get_subsegment(halfDist + 2, end=True)

            threatPath = bot.enemy_attack_path
            enemyAttackPathVal = sum([t.army - 1 for t in enPath.tileList if bot._map.is_tile_on_team_with(t, bot.targetPlayer) and (t.visible)])

            # TODO wtf is this shit supposed to be doing? Just looking for if they left a high value path straight at us meaning they intend to use it?
            enemyAttackPathEnOrFogTiles = sum([1.25 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army > 2])
            enemyAttackPathEnOrFogTiles += sum([0.95 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army == 2])
            enemyAttackPathEnOrFogTiles += sum([0.55 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army <= 1])

            if enemyAttackPathVal > 5:
                bot.viewInfo.add_info_line(f'dangerPath with army {enemyAttackPathVal}, increasing oppArmy risk by that.')
                oppArmy += enemyAttackPathVal

        enGathered = 0
        enData = bot.opponent_tracker.get_current_cycle_stats_by_player(bot.targetPlayer)
        if enData:
            enGathered = enData.approximate_army_gathered_this_cycle
        if oppArmy < enGathered:
            bot.viewInfo.add_info_line(f'Skipping defense play because fogRisk {oppArmy} < en gathered {enGathered}.')
            return False

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # this stays below the enGathered early return so an early return never leaves likely_kill_push = True.
        if bot.enemy_attack_path is not None and enemyAttackPathEnOrFogTiles > halfDist // 2:
            bot.viewInfo.add_info_line(f'likely_kill_push: danger enTileCount weighted {enemyAttackPathEnOrFogTiles:.1f}>halfDist/2 {halfDist//2}, triggering defensive play.')
            bot.info(f'LKP=T pathTileEvidence={enemyAttackPathEnOrFogTiles:.1f}>{halfDist//2}(halfDist//2) opp={oppArmy} pathArmy={enemyAttackPathVal} path={bot.enemy_attack_path}')
            bot.likely_kill_push = True

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # within_flank_danger_play_area_threshold is a two-general ellipse sum (33 on this map);
        # with no inbound flank path it made turnsLeft <= max(halfDist, sketchDist) bypass
        # likely_kill_push defense for almost the entire cycle (t711-738).
        sketchDist = 0
        if bot.sketchiest_potential_inbound_flank_path is not None:
            sketchDist = bot._map.get_distance_between(bot.general, bot.sketchiest_potential_inbound_flank_path.tail.tile)

        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # Coverage uses the same concrete contact forecast as the expansion bid.
        coverage = (BM.BotExpansionOps.BotExpansionOps.get_fog_launch_coverage(bot, defenseCriticalTileSet)
                    if bot.likely_kill_push else None)
        if coverage is not None:
            covered = coverage.army > coverage.risk
            verdict = 'covered' if covered else 'reserved' if coverage.reserved else 'short'
            bot.viewInfo.add_info_line(f'LKP {coverage.rally} {coverage.army}v{coverage.risk}@{coverage.turn} {verdict}')
            if covered or coverage.reserved:
                # The forecast remains active in FlowExpansion. This flag only
                # requests the separate LKP gather when the round plan can't help.
                bot.likely_kill_push = False
                return False
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # an active likely_kill_push means the enemy is already coming; applying the
        # -path-length econ offset demanded a +24 tile lead before defending, so a +16
        # tile / +25 army lead still bypassed defense into the t739 deathball.
        econOffset = 0 if bot.likely_kill_push else (0 - bot.shortest_path_to_target_player.length)
        if not bot.opponent_tracker.winning_on_economy(byRatio=1.01, offset=econOffset):
            # Tests/test_Expansion.py::ExpansionTests.test_should_flow_toward_enemy_chain_not_gather_off_attack_line:
            # defending economy while behind on economy is self-defeating: the economic turtle mode exists to
            # protect a lead, and engaging it from a deficit cedes the round-end tile swing we need to equalize
            # while blocking the recapture of uncontested enemy lines. A likely kill push while behind must be
            # answered by blocking/interception/defensive positioning, never by econ-turtle, so the
            # allowDefendKillPushWhileBehind fall-through was removed entirely.
            if bot.likely_kill_push:
                bot.info(f'LKP bypass def behind turnsLeft={bot.timings.get_turns_left_in_cycle(bot._map.turn)} min={max(halfDist, sketchDist)}')
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army:
                # If kill-push defense is bypassed while behind, downstream gather targeting should not still treat the non-defended path as an active kill push.
                bot.likely_kill_push = False
            return False

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # halfDist measures the inter-general distance, but a visible attack stack already most of
        # the way down its path is much closer to our cities/general than halfDist; using halfDist
        # here made the end-of-round bypass treat an imminent visible push as too late to defend.
        endRoundMinDist = halfDist
        if bot.enemy_attack_path is not None and enemyAttackPathVal > 5:
            visAttackTiles = [t for t in enPath.tileList if bot._map.is_tile_on_team_with(t, bot.targetPlayer) and t.visible and t.army > 1]
            if visAttackTiles:
                defendedAssets = [bot.general] + list(bot._map.players[bot.general.player].cities)
                endRoundMinDist = min(halfDist, min(bot._map.get_distance_between(vt, a) for vt in visAttackTiles for a in defendedAssets))

        if bot.timings.get_turns_left_in_cycle(bot._map.turn) <= max(endRoundMinDist, sketchDist):
            if bot.likely_kill_push:
                bot.viewInfo.add_info_line(f'bypassing likely_kill_push defense due to near end-of-round')
                bot.info(f'LKP bypass endRound turnsLeft={bot.timings.get_turns_left_in_cycle(bot._map.turn)} min={max(endRoundMinDist, sketchDist)}')
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army:
                # If the cycle is too close to ending to defend the predicted path, this is not an actionable kill-push state for downstream gather targeting.
                bot.likely_kill_push = False
            return False

        cycleDifferential = bot.opponent_tracker.check_gather_move_differential(bot.general.player, bot.targetPlayer)

        playerArmy = 8
        for tile in bot.armyTracker.armies:
            if tile.player == bot.general.player and tile.army > playerArmy:
                playerArmy = tile.army - 1

        gathPathSum = 0
        for tile in threatPath.tileList:
            if bot._map.is_tile_friendly(tile):
                gathPathSum += tile.army - 1

        playerArmy = max(playerArmy, gathPathSum) if coverage is None else coverage.army
        if coverage is not None:
            oppArmy = coverage.risk

        if coverage is None and oppArmy - gathPathSum > 0 and not bot.timings.in_expand_split(bot._map.turn) and threatPath == bot.enemy_attack_path and not bot.defend_economy and not bot.win_condition_analyzer.is_contesting_cities:
            for tile in threatPath.tileList:
                if bot._map.is_tile_friendly(tile):
                    if tile not in defenseCriticalTileSet:
                        logbook.info(f'DEFENSE_NEG_ADD context=calculate_basic_defense_against_threat_path source=enemy_attack_path_gather_block tile={tile} oppArmy={oppArmy} gathPathSum={gathPathSum}')
                        defenseCriticalTileSet.add(tile)
                    bot.viewInfo.add_targeted_tile(tile, TargetStyle.YELLOW)

            bot.viewInfo.add_info_line(f'added gpath to defCrit bc oppArmy {oppArmy} - gathPathSum {gathPathSum} > 0: {str(defenseCriticalTileSet)}')

        oppArmyHackOffset = 0  # was 10 ????
        if (coverage is None and oppArmy + oppArmyHackOffset - halfDist <= playerArmy) or (coverage is not None and playerArmy > oppArmy):
            if bot.likely_kill_push:
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_gather_against_likely_kill_threat_when_must_attack_especially_when_up_on_gathered_army:
                # A likely enemy attack path is not a kill push when the already-positioned friendly army can cover the OpponentTracker fog army risk.
                bot.viewInfo.add_info_line(f'clearing likely_kill_push because oppArmy {oppArmy} + {oppArmyHackOffset} - halfDist {halfDist} <= playerArmy {playerArmy}')
                bot.info(f'LKP=F +defense opp={oppArmy}+10-{halfDist} <= our={playerArmy} gpath={gathPathSum}')
                bot.likely_kill_push = False
            if cycleDifferential < -halfDist:
                bot.viewInfo.add_info_line(f'OT opp{oppArmy}a vs {playerArmy}a - cycDif {cycleDifferential}, but gathered enough that we dont care?')
            return False
        else:
            bot.info(f'LKP=? -defense opp={oppArmy}+10-halfDist{halfDist} > our={playerArmy} (gpath={gathPathSum})')

        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
        # an uncleared likely_kill_push means the projected push outweighs the army we estimate
        # can cover it - that IS the state defend_economy exists for. Previously nothing engaged
        # until the fog model's oppArmy grew to (playerArmy+10)*1.1, which happened ~14 turns in
        # (t414) after the critical early expansion window was already spent marching into enemy
        # territory. Engage defense on the LKP verdict itself; the behind-on-econ and end-of-round
        # bypasses above still veto when defense is pointless.
        if bot.likely_kill_push:
            bot.viewInfo.add_info_line(f'DEF! LKP kill push: oppArmy {oppArmy} - halfDist {halfDist} > our positioned {playerArmy}')
            return True

        if cycleDifferential < -halfDist and oppArmy >= playerArmy:
            bot.viewInfo.add_info_line(f'DEF! OT gathCyc opp{oppArmy}a vs {playerArmy}a - cycDif {cycleDifferential} < -halfDist {halfDist}')
            bot.defend_economy = True
            return True

        turnsRemaining = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        minimallyWinningOnEcon = bot.opponent_tracker.winning_on_economy(byRatio=1.02, offset=0 - bot.shortest_path_to_target_player.length // 2)
        if not minimallyWinningOnEcon and oppArmy - threatPath.length < playerArmy * 1.25 and turnsRemaining < 13:
            return bot.defend_economy

        if oppArmy >= (playerArmy + 10) * 1.1 and cycleDifferential < 5 and minimallyWinningOnEcon:
            bot.viewInfo.add_info_line(f'DEF! OT army opp{oppArmy}a vs {playerArmy}a - cycDif {cycleDifferential}')
            return True

        return bot.defend_economy

    @staticmethod
    def get_threat_killer_move(bot: EklipZBot, threat, searchTurns, negativeTiles):
        killTiles = [threat.path.start.tile]
        if threat.path.start.next:
            killTiles.insert(0, threat.path.start.next.tile)

        threatTile = threat.path.start.tile

        if threat.turns > bot.shortest_path_to_target_player.length // 2 and bot.board_analysis.intergeneral_analysis.bMap[threatTile] < threat.turns > bot.shortest_path_to_target_player.length // 2:
            return None

        armyAmount = threat.threatValue + 1
        saveTile = None
        largestTile = None
        source = None
        for threatSource in killTiles:
            for tile in threatSource.movable:
                if tile.player == bot._map.player_index and tile not in threat.path.tileSet and tile not in bot.expansion_plan.blocking_tiles:
                    if tile.army > 1 and (largestTile is None or tile.army > largestTile.army):
                        largestTile = tile
                        source = threatSource
        threatModifier = 3
        if (bot._map.turn - 1) in bot.history.attempted_threat_kills:
            logbook.info("We attempted a threatKill last turn, using 1 instead of 3 as threatKill modifier.")
            threatModifier = 1

        if largestTile is not None:
            if threat.threatValue - largestTile.army + threatModifier < 0:
                logbook.info(f"reeeeeeeeeeeeeeeee\nFUCK YES KILLING THREAT TILE {largestTile.x},{largestTile.y}")
                saveTile = largestTile
            else:
                negativeTilesIncludingThreat = set()
                negativeTilesIncludingThreat.add(largestTile)
                dict = {}
                dict[bot.general] = (0, threat.threatValue, 0)
                for tile in negativeTiles:
                    negativeTilesIncludingThreat.add(tile)
                for tile in threat.path.tileSet:
                    negativeTilesIncludingThreat.add(tile)
                if threat.saveTile is not None:
                    dict[threat.saveTile] = (0, threat.threatValue, -0.5)
                    logbook.info(f"(killthreat) dict[threat.saveTile] = (0, {threat.saveTile.army})  -- threat.saveTile {threat.saveTile.x},{threat.saveTile.y}")
                savePathSearchModifier = 2
                if largestTile in threat.path.start.tile.movable:
                    logbook.info("largestTile was adjacent to the real threat tile, so savepath needs to be 1 turn shorter for this to be safe")
                    savePathSearchModifier = 3

        if saveTile is not None:
            bot.history.attempted_threat_kills.add(bot._map.turn)
            return Move(saveTile, source)
        return None

    @staticmethod
    def calculate_general_danger(bot: EklipZBot):
        depth = bot.distance_from_general(bot.targetPlayerExpectedGeneralLocation)
        if depth < 9:
            depth = 9
        if BotComms.is_2v2_teammate_still_alive(bot):
            depth += 5

        bot.oldThreat = bot.dangerAnalyzer.fastestThreat
        bot.oldAllyThreat = bot.dangerAnalyzer.fastestAllyThreat

        cities = []
        for player in bot._map.players:
            if player.team == bot._map.team_ids_by_player_index[bot.general.player] and not player.dead:
                cities.extend(player.cities)

        bot.dangerAnalyzer.analyze(cities, depth, bot.armyTracker.armies)

        # Tests/test_Defense.py::DefenseTests.test_should_not_create_phantom_threats_from_small_enemy_tiles:
        # surface the small-stationary-source suppressions alongside the Threat@/PotThreat@ lines
        # so the turn log shows why no threat was produced from those tiles this turn.
        for suppressedTile, largestExpectedFogGather in bot.dangerAnalyzer.suppressed_small_tile_sources:
            bot.viewInfo.add_info_line(
                f'ignoring kill threat from small stationary enemy tile {suppressedTile} '
                f'({suppressedTile.army - 1}a movable <= largest expected fog gather {largestExpectedFogGather})')

        if bot.dangerAnalyzer.fastestThreat:
            bot.viewInfo.add_stats_line(f'Threat@{str(bot.dangerAnalyzer.fastestThreat.path.tail.tile)}: {str(bot.dangerAnalyzer.fastestThreat.path)}')
            if bot.dangerAnalyzer.fastestThreat.saveTile is not None:
                bot.viewInfo.add_stats_line(f'SaveTile@{str(bot.dangerAnalyzer.fastestThreat.saveTile)}')

        if bot.dangerAnalyzer.fastestCityThreat:
            bot.viewInfo.add_stats_line(f'CThreat@{str(bot.dangerAnalyzer.fastestCityThreat.path.tail.tile)}: {str(bot.dangerAnalyzer.fastestCityThreat.path)}')
        if bot.dangerAnalyzer.fastestVisionThreat:
            bot.viewInfo.add_stats_line(f'VThreat@{str(bot.dangerAnalyzer.fastestVisionThreat.path.tail.tile)}: {str(bot.dangerAnalyzer.fastestVisionThreat.path)}')
        if bot.dangerAnalyzer.fastestAllyThreat:
            bot.viewInfo.add_stats_line(f'AThreat@{str(bot.dangerAnalyzer.fastestAllyThreat.path.tail.tile)}: {str(bot.dangerAnalyzer.fastestAllyThreat.path)}')
        if bot.dangerAnalyzer.fastestPotentialThreat:
            bot.viewInfo.add_stats_line(f'PotThreat@{str(bot.dangerAnalyzer.fastestPotentialThreat.path.tail.tile)}: {str(bot.dangerAnalyzer.fastestPotentialThreat.path)}')

        if BotDefense.should_abandon_king_defense(bot):
            bot.viewInfo.add_stats_line(f'skipping defense because losing on econ')

    @staticmethod
    def _get_flank_defense_leafmove(bot: EklipZBot, flankPath: Path, coreNegs: typing.Set[Tile]) -> Move | None:
        bestWeighted = 3
        bestMove = None
        for leafMove in bot.captureLeafMoves:
            if leafMove.dest.isSwamp:
                continue
            if leafMove.source in coreNegs:
                continue
            # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_defend_against_obvious_incoming_all_in:
            # under a likely kill push the leaf-scout must not consume a real defender stack:
            # scoring by dist+revealed marched the ~20a interceptor at 12,6 up the corridor's
            # vacated rear (12,6->12,5->13,5->14,5->14,4) and left the crown thin. Small stacks
            # can still scout ahead; anything large enough to intercept stays parked.
            movingArmy = leafMove.source.army - 1
            if leafMove.move_half:
                movingArmy = leafMove.source.army // 2
            if bot.player.standingArmy / (bot.player.standingArmy - movingArmy) > 1.05:
                continue
            if bot.likely_kill_push and leafMove.source.army > 8:
                continue

            dist = bot._map.get_distance_between(flankPath.tail.tile, leafMove.dest)
            revealed = 0
            for t in leafMove.dest.adjacents:
                if t in bot.board_analysis.flankable_fog_area_matrix:
                    revealed += 1

            weighted = dist + revealed
            if dist < 2 or weighted < bestWeighted:
                continue

            if leafMove.dest in flankPath.adjacentSet:
                bestMove = leafMove
                bestWeighted = weighted

        return bestMove

    @staticmethod
    def _get_flank_vision_defense_move_internal(bot: EklipZBot, flankThreatPath: Path, negativeTiles: typing.Set[Tile], atDist: int) -> Move | None:
        included = set()
        for tile in flankThreatPath.tileList[:(flankThreatPath.length * 5) // 6]:
            if tile in bot.board_analysis.flank_danger_play_area_matrix and not tile.visible and not tile.isSwamp:
                included.add(tile)

        for t in included:
            bot.viewInfo.add_targeted_tile(t, targetStyle=TargetStyle.GOLD, radiusReduction=11)

        flankThreatTiles = set(flankThreatPath.tileList[flankThreatPath.length // 2:])

        SearchUtils.breadth_first_foreach(bot._map, bot.target_player_gather_path.adjacentSet, maxDepth=2, foreachFunc=lambda t: flankThreatTiles.discard(t), noLog=True)
        if len(flankThreatTiles) < flankThreatPath.length // 5 + 1:
            return None

        capture_first_value_func = BotGatherOps.get_capture_first_tree_move_prio_func(bot)

        move = None
        offset = 0
        maxOffs = bot.target_player_gather_path.length // 4

        while move is None and offset < maxOffs:
            gathTurns = offset + (50 - bot._map.turn) % 4
            move, valGathered, gatherTurns, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
                bot,
                [t for t in included],
                maxTime=0.002,
                gatherTurns=gathTurns,
                maximizeArmyGatheredPerTurn=True,
                targetArmy=0,
                leafMoveSelectionValueFunc=capture_first_value_func,
                useTrueValueGathered=True,
                includeGatherTreeNodesThatGatherNegative=False,
                negativeSet=negativeTiles)

            caps = SearchUtils.Counter(0)

            if gatherNodes is not None and len(gatherNodes) > 0:
                def foreachFunc(n: GatherTreeNode):
                    if len(n.children) > 0:
                        caps.value += (0 if bot._map.is_tile_friendly(n.tile) else 1)

                GatherTreeNode.foreach_tree_node(gatherNodes, foreachFunc)

                playerArmyBaseline = int(bot.player.standingArmy / bot.player.tileCount)
                wasteWeight = gatherTurns - caps.value

                if wasteWeight <= 0:
                    sumPrunedTurns, sumPruned, gatherNodes = Gather.prune_mst_to_army_with_values(
                        gatherNodes,
                        1,
                        bot.general.player,
                        MapBase.get_teams_array(bot._map),
                        bot._map.turn,
                        viewInfo=bot.viewInfo,
                        noLog=True)
                    bot.viewInfo.add_info_line(f'Flank Gath valGathered {sumPruned}({valGathered}) / (gatherTurns {sumPrunedTurns}({gatherTurns}) - caps {caps.value}) vs {playerArmyBaseline}')
                    # UnitTests/test_fix_botdefense_gather_nodes.py
                    # test_flank_vision_defense_does_not_crash_when_prune_strips_all_gather_turns
                    # prune_mst_to_army_with_values can legitimately prune EVERY non-root
                    # node out of the gather tree (invalid leaves such as 1-army or enemy
                    # tiles are pruned regardless of the army=1 untilFunc), leaving only
                    # bare roots whose gatherTurns all decremented to 0. A gather tree
                    # with no gatherTurns > 0 root has no gather path to render, so skip
                    # the curPath assignment and let the loop try the next offset rather
                    # than indexing [0] on an empty filtered list.
                    gatherRootsWithTurns = SearchUtils.where(gatherNodes, lambda n: n.gatherTurns > 0)
                    if len(gatherRootsWithTurns) > 0:
                        path = Path()
                        n = gatherRootsWithTurns[0]
                        while True:
                            path.add_start(n.tile)
                            if len(n.children) == 0:
                                break
                            n = n.children[0]

                        if path.length > 0:
                            bot.curPath = path

                elif 3 * valGathered / wasteWeight < playerArmyBaseline:
                    bot.viewInfo.add_info_line(f'increasing flank def due to valGathered {valGathered} / (gatherTurns {gatherTurns} - caps {caps.value}) vs {playerArmyBaseline}')
                    move = None

            offset += 2

        if move is not None:
            return move

        return None

    @staticmethod
    def check_should_defend_economy_based_on_large_tiles(bot: EklipZBot) -> bool:
        largeEnemyTiles = BotCombatQueries.find_large_tiles_near(
            bot,
            [t for t in bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles],
            distance=4,
            forPlayer=bot.targetPlayer,
            limit=1,
            minArmy=30,
            allowGeneral=False
        )

        largeFriendlyTiles = BotCombatQueries.find_large_tiles_near(
            bot,
            [t for t in bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles],
            distance=5,
            forPlayer=bot.general.player,
            limit=1,
            minArmy=1,
            allowGeneral=False
        )

        largeFriendlyArmy = 0
        if len(largeFriendlyTiles) > 0:
            largeFriendlyArmy = largeFriendlyTiles[0].army

        # Tests/test_CityGather.py::CityGatherTests.test_should_not_take_city_with_incoming_threat:
        # do NOT clear is_blocking_neutral_city_captures here. The turn-start reset in
        # EklipZBot.get_move already clears it each turn, so any True value at this point
        # was set THIS turn by should_allow_neutral_city_capture's risk verdict - wiping it
        # afterwards makes was_allowing_neutral_cities_last_turn read True the next turn even
        # when last turn blocked, which permanently enables the hackToEnsureCity=30 cushion
        # against large enemies and lets a known-dangerous city take through (live: t307
        # blocked, t308 'ALLOW DESPITE danger 49 > 22' captured 16,4, general died ~t348).

        if len(largeEnemyTiles) > 0:
            largeEnTile = largeEnemyTiles[0]
            me = bot._map.players[bot.general.player]
            dist = bot.distance_from_general(largeEnTile)
            thresh = 2 * me.standingArmy // 3 + dist
            if largeEnTile.army > largeFriendlyArmy and largeEnTile.army > thresh and dist < 2 * bot.board_analysis.inter_general_distance // 3 and not largeEnTile.isGeneral:
                bot.defend_economy = True
                bot.viewInfo.add_info_line(f'marking defending economy due to large enemy tile {str(largeEnTile)} (thresh {thresh})')
                bot.force_city_take = False
                if largeEnTile.army > largeFriendlyArmy + 35 and largeEnTile.army > me.standingArmy // 2 - 35 and not bot._map.is_2v2:
                    bot.is_blocking_neutral_city_captures = True

            if bot.curPath and bot.curPath.tail is not None and bot.curPath.tail.tile.isCity and bot.curPath.tail.tile.isNeutral and bot.is_blocking_neutral_city_captures:
                targetNeutCity = bot.curPath.tail.tile
                if bot.is_blocking_neutral_city_captures:
                    bot.info(
                        f'forcibly stopped taking neutral city {str(targetNeutCity)} due to unsafe tile {str(largeEnTile)}')
                    bot.curPath = None
                    bot.force_city_take = False

            return False

            if bot.timings.get_turns_left_in_cycle(bot._map.turn) < 5:
                return False

            if bot.defend_economy:
                return True

        return False

    @staticmethod
    def get_best_defense(bot: EklipZBot, defendingTile: Tile, turns: int, negativeTileList: typing.List[Tile]) -> Path | None:
        searchingPlayer = defendingTile.player
        logbook.info(f"Trying to get_best_defense. Turns {turns}. Searching player {searchingPlayer}")
        negativeTiles = set()

        for negTile in negativeTileList:
            negativeTiles.add(negTile)

        startTiles = [defendingTile]

        def default_value_func_max_army(currentTile, priorityObject):
            (dist, negArmySum, xSum, ySum) = priorityObject
            return 0 - negArmySum, 0 - dist

        valueFunc = default_value_func_max_army

        def default_priority_func(nextTile, currentPriorityObject):
            (dist, negArmySum, xSum, ySum) = currentPriorityObject
            negArmySum += 1
            if searchingPlayer == nextTile.player:
                negArmySum -= nextTile.army
            else:
                negArmySum += nextTile.army

            return dist + 1, negArmySum, xSum + nextTile.x, ySum + nextTile.y

        priorityFunc = default_priority_func

        def default_base_case_func(t, startingDist):
            return 0, 0, t.x, t.y

        baseCaseFunc = default_base_case_func

        startTilesDict = {}
        for tile in startTiles:
            startTilesDict[tile] = (baseCaseFunc(tile, 0), 0)

        for tile in startTilesDict.keys():
            (startPriorityObject, distance) = startTilesDict[tile]
            logbook.info(f"   Including tile {tile} in startTiles at distance {distance}")

        valuePerTurnPath = SearchUtils.breadth_first_dynamic_max(
            bot._map,
            startTilesDict,
            valueFunc,
            0.1,
            turns,
            turns,
            noNeutralCities=True,
            negativeTiles=negativeTiles,
            searchingPlayer=searchingPlayer,
            priorityFunc=priorityFunc,
            ignoreStartTile=True,
            preferNeutral=False,
            noLog=True)

        if valuePerTurnPath is not None:
            if DebugHelper.IS_DEBUGGING:
                logbook.info(f"Best defense: {valuePerTurnPath.toString()}")
            savePath = valuePerTurnPath.get_reversed()
            negs = set(negativeTileList)
            negs.add(defendingTile)
            savePath.calculate_value(forPlayer=defendingTile.player, teams=bot._map.team_ids_by_player_index, negativeTiles=negs)

            if DebugHelper.IS_DEBUGGING:
                bot.viewInfo.color_path(PathColorer(savePath, 255, 255, 255, 255, 10, 150))
            return savePath

        if DebugHelper.IS_DEBUGGING:
            logbook.info("Best defense: NONE")
        return None

    @staticmethod
    def set_defensive_blocks_against(bot: EklipZBot, threat: ThreatObj):
        if threat.armyAnalysis is None:
            bot.army_interceptor.ensure_threat_army_analysis(threat)
        for threatPathTile in threat.path.tileList:
            if threatPathTile.player != bot.player.index or threatPathTile.army < 3:
                continue
            if threatPathTile == threat.path.tail.tile:
                continue

            block = bot.blocking_tile_info.get(threatPathTile, None)
            amountNecessary = max(0, threat.threatValue - threatPathTile.army)
            if not block:
                block = ThreatBlockInfo(
                    threatPathTile,
                    amount_needed_to_block=min(threatPathTile.army, amountNecessary),
                )
                bot.blocking_tile_info[threatPathTile] = block

            block.add_threat(threat)
            block.amount_needed_to_block = min(threatPathTile.army, max(block.amount_needed_to_block, amountNecessary))
            defDist = threat.armyAnalysis.interceptDistances.raw[threatPathTile.tile_index]
            if defDist is None:
                if threat.armyAnalysis.pathWayLookupMatrix.raw[threatPathTile.tile_index] is not None:
                    defDist = threat.armyAnalysis.pathWayLookupMatrix.raw[threatPathTile.tile_index].distance
                else:
                    defDist = 100
            for t in threatPathTile.movable:
                tDist = threat.armyAnalysis.interceptDistances.raw[t.tile_index]
                if tDist is None:
                    if threat.armyAnalysis.pathWayLookupMatrix.raw[t.tile_index] is not None:
                        tDist = threat.armyAnalysis.pathWayLookupMatrix.raw[t.tile_index].distance
                    else:
                        tDist = 100
                if defDist < tDist:
                    block.add_blocked_destination(t)
                    # Main defense blocking tiles render dark gray on the key tile's side of each blocked border. Blueish for threat path
                    bot.viewInfo.add_border_gradient(block.tile, t, (30, 40, 70), None)
            bot.info(f'blocking threatPath {threatPathTile} from moving to {"|".join([str(t) for t in block.blocked_destinations])}')

        for gatherTreeNode in bot.best_defense_leaves:
            defensiveTile = gatherTreeNode.tile
            if defensiveTile.army <= 2 and gatherTreeNode.toTile.army > defensiveTile.army:
                defensiveTile = gatherTreeNode.toTile
            block = bot.blocking_tile_info.get(defensiveTile, None)
            if defensiveTile in threat.path.tileSet:
                amountNecessary = max(0, threat.threatValue - defensiveTile.army)
            else:
                # Tests/test_Defense.py::DefenseTests.test_should_not_split_intercept_army_and_should_retake_cities
                # (turn 423, replay 8lCA7C85i): a best_defense_leaf OFF the threat path is an independent
                # defender contributing toward the threat, not a tile the threat walks through, so its
                # needed contribution is the threat's full positive value (still capped by its own army via
                # the min() below), not the residual deficit after subtracting its army. The old
                # max(0, threatValue - army) produced 104-93=11 for the 3,4 interception stack, which let the
                # post-selection funnel split off most of that army; reserving the full 104 -> min(93,104)=93
                # keeps the interception army whole. On-path leaves keep the deficit formula because
                # threatValue has different provenance there; the threatPathTile loop above is unchanged.
                amountNecessary = max(0, threat.threatValue)
            if not block:
                block = ThreatBlockInfo(
                    defensiveTile,
                    amount_needed_to_block=min(defensiveTile.army, amountNecessary),
                )
                bot.blocking_tile_info[defensiveTile] = block

            block.add_threat(threat)
            block.amount_needed_to_block = min(defensiveTile.army, max(block.amount_needed_to_block, amountNecessary))
            defDist = threat.armyAnalysis.interceptDistances.raw[defensiveTile.tile_index]
            if defDist is None:
                if threat.armyAnalysis.pathWayLookupMatrix.raw[defensiveTile.tile_index] is not None:
                    defDist = threat.armyAnalysis.pathWayLookupMatrix.raw[defensiveTile.tile_index].distance
                else:
                    defDist = 100
            for t in defensiveTile.movable:
                tDist = threat.armyAnalysis.interceptDistances.raw[t.tile_index]
                if tDist is None:
                    if threat.armyAnalysis.pathWayLookupMatrix.raw[t.tile_index] is not None:
                        tDist = threat.armyAnalysis.pathWayLookupMatrix.raw[t.tile_index].distance
                    else:
                        tDist = 100
                if defDist < tDist:
                    block.add_blocked_destination(t)
                    # Main defense blocking tiles render dark gray on the key tile's side of each blocked border.  # reddish for gather planned stuff
                    bot.viewInfo.add_border_gradient(block.tile, t, (70, 10, 30), None)
            bot.info(f'blocking defensive {defensiveTile} from moving to {"|".join([str(t) for t in block.blocked_destinations])}')


BM.BotDefense = BotDefense
