from __future__ import annotations

import dataclasses
import math
import typing
import time

import BotModules as BM
import logbook
import DebugHelper


from Algorithms import MapSpanningUtils
import SearchUtils
from Algorithms import WatchmanRouteUtils
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotTargeting import BotTargeting
from BotModules.BotDefense import BotDefense
from BotModules.BotGeneralSafety import get_reserved_tiles

from BotModules.BotComms import BotComms
from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRendering import BotRendering
from Behavior.OffenseAnalyzer import OffenseAnalysisMove, OffenseAnalyzer, OffenseEvasionResult
from BotModules.BotRepetition import BotRepetition
from BotModules.BotTimings import BotTimings
from BotModules import BotProbeHunt
from Army import Army
# from ArmyEngine import ArmyEngine
# from ArmyEngine import ArmySimResult
from ArmyAnalyzer import ArmyAnalyzer
from ArmyTracker import ArmyTracker
from Gather import Gather, GatherCapturePlan
from Path import Path
from Interfaces.TilePlanInterface import PathMove
from Strategy.GeneralTradeEvaluator import GeneralTradeSide, GeneralTradeEvaluation, evaluate_general_trade as _eval_general_trade_pure
from StrategyModels import ExpansionPotential
from ViewInfo import PathColorer, TargetStyle
from Models.GatherTreeNode import GatherTreeNode
from Models.Move import Move
from base import Colors
from base.client.map import Tile, Player
from DangerAnalyzer import ThreatType, ThreatObj
from DistanceMapperImpl import UNREACHABLE
import typing


if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

def scale(inValue, inBottom, inTop, outBottom, outTop):
    if inBottom > inTop:
        raise RuntimeError("inBottom > inTop")
    inValue = max(inBottom, inValue)
    inValue = min(inTop, inValue)
    numerator = (inValue - inBottom)
    divisor = (inTop - inBottom)
    if divisor == 0:
        return outTop
    valRatio = numerator / divisor
    outVal = valRatio * (outTop - outBottom) + outBottom
    return outVal


@dataclasses.dataclass(slots=True)
class _TradeSideProjection:
    """Projected inputs for one side of a mutual general capture, built by
    BotCombatOps._project_trade_side and handed to the pure
    GeneralTradeEvaluator."""
    sent_army: int
    general_defense: int
    total_army: int
    non_general_tile_count: int
    known_non_general_armies: typing.Tuple[int, ...]
    economy_value: float


class BotCombatOps:

    # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_avoid_contested_tiles_on_low_chance_quick_kill:
    # low-chance quick kills use the same evasion fill as high-confidence screens, but keep
    # only exact candidate-ending paths that can pay the estimated kill defense.
    @staticmethod
    def analyze_low_chance_quick_kill(
            bot: EklipZBot,
            source: Tile,
            target_player: int,
            targets: tuple[Tile, ...],
            attack_negatives: set[Tile],
            max_depth: int,
            min_kill_army: int,
            additional_increment: float,
    ) -> OffenseEvasionResult | None:
        """Compare a low-chance attacker with recently observed blocking armies."""
        if not targets or source.isGeneral or source.army <= 1 or max_depth <= 0:
            return None
        cached = bot.offense_micro_results.get(source)
        if (cached is not None and cached.safe_kill_paths is not None
                and cached.overlay.target_player == target_player):
            return cached
        min_blocker = max(8, (source.army - 1) // 3)
        blockers = tuple(sorted((
            army for army in bot.armyTracker.armies.values()
            if not army.scrapped and army.player >= 0 and army.value >= min_blocker
            and bot._map.is_player_on_team_with(army.player, target_player)
            and (army.tile.visible or (army.last_seen_turn > 0
                 and 0 < bot._map.turn - army.last_seen_turn <= 5))
            and abs(army.tile.x - source.x) + abs(army.tile.y - source.y) <= max_depth + 1
        ), key=lambda army: army.tile.tile_index))
        if not blockers:
            return None

        def move_blocked(src: Tile, dst: Tile) -> bool:
            """Respect per-source movement constraints before valuing a route."""
            blocked = bot.blocking_tile_info.get(src)
            return blocked is not None and dst in blocked.blocked_destinations

        with bot.perf_timer.begin_move_event('Offensive evasion'):
            analyzer = OffenseAnalyzer(bot._map, bot.board_analysis, bot.armyTracker, bot.opponent_tracker, bot.perf_timer)
            result = analyzer.analyze_evasion(
                (source,), blockers, target_player, targets, False,
                bot.board_analysis.inter_general_distance, max_depth,
                move_blocked=move_blocked, skip_tiles=attack_negatives | get_reserved_tiles(bot),
            )
        safe_kill_paths: dict[Tile, Path] = {}
        target_set = set(targets)
        for option in result.options:
            path = option.path
            target = path.tail.tile
            if target not in target_set or path.value <= min_kill_army + additional_increment * path.length:
                continue
            previous = safe_kill_paths.get(target)
            if previous is None or (path.length, -path.value) < (previous.length, -previous.value):
                safe_kill_paths[target] = path
        result.safe_kill_paths = safe_kill_paths
        bot.offense_micro_results[source] = result
        bot.viewInfo.offense_analysis = result.overlay
        return result

    @staticmethod
    def best_safe_quick_kill(paths: dict[Tile, Path]) -> Path | None:
        """Prefer the closest affordable candidate, breaking ties deterministically."""
        return min(paths.values(), key=lambda path: (path.length, -path.value, path.tail.tile.tile_index), default=None)

    @staticmethod
    def _get_safe_quick_kill_race_chance(
            bot: EklipZBot,
            target_player: int,
            targets: tuple[Tile, ...],
            safe_paths: dict[Tile, Path],
            turns_to_death: int | None,
    ) -> float:
        """Score only sized direct paths on safe space as reachable kill probability.

        Contested fog positions and mere vision of a candidate contribute nothing: a
        candidate counts only when its exact target tile has an affordable safe path that
        arrives before the projected death deadline.
        """
        if not targets or not safe_paths:
            return 0.0
        total = reached = 0.0
        for candidate in targets:
            weight = 1 + bot.armyTracker.get_tile_emergence_for_player(candidate, target_player)
            total += weight
            path = safe_paths.get(candidate)
            if path is not None and (turns_to_death is None or path.length + path.requiredDelay < turns_to_death):
                reached += weight
        return reached / total if total > 0.0 else 0.0

    @staticmethod
    def _screen_quick_kill_for_evasion(
            bot: EklipZBot,
            attack: Path,
            targets: tuple[Tile, ...],
            target_player: int,
            target_army: int,
            effective_cutoff: int,
            attack_negatives: set[Tile],
            max_depth: int,
            additional_increment: float,
            threat: ThreatObj | None,
            turns_to_death: int | None,
            race_cutoff: float,
            emergence_cutoff: float,
            fog_army_cutoff: int,
    ) -> tuple[OffenseEvasionResult | None, Path | None, float]:
        """Screen a concrete QK before committing it or offering forcing routes."""
        source = attack.start.tile
        if not targets or source == bot.general or attack.value <= 0:
            return None, None, 0.0
        blockers = OffenseAnalyzer.find_evasion_blockers(
            bot._map, target_player, source, targets, attack, attack.value, bot.armyTracker.armies.values(),
        )
        if not blockers:
            return None, None, 0.0

        with bot.perf_timer.begin_move_event('Offensive evasion'):
            analyzer = OffenseAnalyzer(bot._map, bot.board_analysis, bot.armyTracker, bot.opponent_tracker, bot.perf_timer)
            result = analyzer.analyze_evasion(
                (source,), blockers, target_player, targets, True,
                bot.board_analysis.inter_general_distance, bot._map.remainingCycleTurns,
            )
            # Cache by source even with zero options: same-turn offensive-micro
            # discovery must treat this source as already analyzed (cache ownership),
            # and QK later stamps forcing_intercept_paths on these same option objects.
            bot.offense_micro_results[source] = result
            bot.viewInfo.offense_analysis = result.overlay
            # The WRP sweep reveals positions but its score is not the capture margin.
            dive = attack if result.allows_dive(attack) else None
            if dive is None and (safe_targets := tuple(tile for tile in targets if tile in result.friendly_abusable)):
                skip_tiles = {
                    tile for tile in bot._map.tiles_by_index
                    if tile not in result.friendly_abusable and tile != source
                }
                dive = SearchUtils.dest_breadth_first_target(
                    bot._map, safe_targets, max(target_army, 1), 0.005, max_depth,
                    attack_negatives, bot.general.player, skipTiles=skip_tiles,
                    ignoreGoalArmy=bot.has_defenseless_modifier, additionalIncrement=additional_increment,
                    sourceTiles={source},
                )
            if (dive is not None and dive.length > 0 and dive.start.tile == source
                    and (dive.value > effective_cutoff or turns_to_death is not None) and result.allows_dive(dive)):
                chance = BotCombatOps.get_kill_race_chance(
                    bot, dive, enGenProbabilityCutoff=emergence_cutoff, turnsToDeath=turns_to_death,
                    cutoffKillArmy=fog_army_cutoff, againstPlayer=target_player, threat=threat,
                )
                if turns_to_death is None or chance >= race_cutoff:
                    return result, dive, chance

        blocker_tiles = '|'.join(f'{army.tile.x},{army.tile.y}' for army in blockers)
        demoted_options = 0
        if result.options:
            # Tests/test_BotBehavior.py::test_should_not_expand_backwards_when_army_is_kill_threat_to_inbound_enemy:
            # Evasion options inherit is_kill_threat from the screened QK wholesale, and
            # damage_prevented then doubles their econValue under the premise that the enemy
            # must spend moves answering the threat. A route that cannot even reach the enemy
            # general before our own projected death is neither: the enemy can ignore it and
            # keep attacking, so demote it to its raw capture econ instead of letting it
            # masquerade as a lethal alternative to the rejected dive.
            if turns_to_death is not None:
                for option in result.options:
                    if not option.is_kill_threat:
                        continue
                    remaining = bot._map.get_distance_between(option.path.tileList[-1], option.target_pivot_tile)
                    optimistic_kill_turns = option.turns + option.requiredDelay + remaining
                    if optimistic_kill_turns >= turns_to_death:
                        logbook.info(
                            f'demoting evasion kill threat {option.str_no_vals()}: '
                            f'optimistic kill {optimistic_kill_turns}t >= death {turns_to_death}t'
                        )
                        option.is_kill_threat = False
                        option.damage_prevented = 0.0
                        option.recalculate_values()
                        demoted_options += 1

        has_viable_evasion = any(option.is_kill_threat for option in result.options)
        if (not has_viable_evasion
                and threat is not None
                and threat.threatType == ThreatType.Kill
                and threat.path.tail.tile == bot.general
                and turns_to_death is not None
                and len(blockers) == 1
                and blockers[0].tile == threat.path.start.tile
                and attack.length + attack.requiredDelay < turns_to_death
                and source not in threat.path.tileSet
                and source.army >= threat.threatValue):
            blocker = blockers[0]
            bot.offense_pinned_blockers[blocker.tile] = source
            bot.viewInfo.add_info_line(f'PINNED {blocker.tile} BY {source} (Orange / Green boxes)')
            bot.viewInfo.add_tile_box(source, Colors.P_GREEN)
            bot.viewInfo.add_tile_box(blocker.tile, Colors.ORANGE)
            logbook.info(
                f'OFFENSE_PIN blocker={blocker.tile} source={source} '
                f'raceTurns={attack.length + attack.requiredDelay} turnsToDeath={turns_to_death} '
                f'sourceArmy={source.army} threatValue={threat.threatValue} blockerValue={blocker.value} '
                f'demotedOptions={demoted_options}'
            )
            return result, None, 0.0

        if result.options:
            # Tests/test_OffenseAnalyzer.py::test_should_keep_forcing_after_enemy_blocker_enters_fog
            # Carry the concrete capture corridor (attack = ogQuickKill) on each option so a
            # selected kill threat can keep its fog blockers' interception forecasts alive.
            # The WRP reveal sweep is only a fog-race scorer - it can introduce extra corridor
            # tiles (e.g. via scout routes) that are not the path we actually capture along.
            forcing_paths = analyzer.get_forced_fog_intercept_paths(blockers, attack)
            for option in result.options:
                option.forcing_intercept_paths = forcing_paths
            best = max(result.options, key=lambda option: (option.econValue / option.turns, option.econValue))
            bot.offense_evasion_options.extend(result.options)
            if has_viable_evasion:
                for army in blockers:
                    bot.offense_evasion_sources_by_blocker.setdefault(army.tile, set()).add(source)
            bot.viewInfo.add_info_line(
                f'skipping QK because {blocker_tiles} can int. Found {best.econValue:.1f}v/{best.turns}t ({best.econValue / best.turns:.2f}vt) OA'
            )
        else:
            bot.viewInfo.add_info_line(f'skipping QK because {blocker_tiles} can int. Found no legal OA option')
        return result, None, 0.0

    # Tests/test_AllIn.py::AllInTests.test_should_commit_wrp_hunt_when_enemy_cannot_defend:
    # share the exact fog-defense estimate used by QK with the safe WRP-hunt threshold.
    @staticmethod
    def get_fog_defense_amount_available_for_tiles(
        bot: EklipZBot,
        target_tiles: typing.Iterable[Tile],
        enemy_player: int,
        fog_defense_turns: int = 0,
        fog_reach_turns: int = 5,
    ) -> int:
        """Return the opponent's fog-defense estimate for the requested target tiles."""
        return BotDefense.determine_fog_defense_amount_available_for_tiles(
            bot,
            target_tiles,
            enemy_player,
            fogDefenseTurns=fog_defense_turns,
            fogReachTurns=fog_reach_turns)

    @staticmethod
    def _select_two_candidate_kill_target(
        bot: EklipZBot,
        candidates: typing.Sequence[Tile],
        referenceTile: Tile,
    ) -> typing.Tuple[Tile, int]:
        """Choose the two-candidate hunt target minimizing worst-case search delay."""
        if len(candidates) != 2:
            raise ValueError('two-candidate kill target selection requires exactly two candidates')
        c1, c2 = candidates[0], candidates[1]
        d1 = bot._map.get_distance_between(referenceTile, c1)
        d2 = bot._map.get_distance_between(referenceTile, c2)
        near, far = (c1, c2) if d1 <= d2 else (c2, c1)
        dNear, dFar = (d1, d2) if d1 <= d2 else (d2, d1)
        pairDist = bot._map.get_distance_between(near, far)

        # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_select_two_candidate_kill_target -
        # when the farther candidate lies exactly through the nearer one, the attack reveals both for zero extra turns.
        if pairDist < UNREACHABLE and dFar == dNear + pairDist:
            return far, 0
        return near, pairDist if pairDist < UNREACHABLE else 2

    # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_launch_max_army_kill_when_enemy_city_capture_leaves_general_weak -
    # a gather-kill leaf is only worth moving when its army-per-turn beats the defender's marginal tile plus net city income.
    @staticmethod
    def _get_gather_kill_min_leaf_army_per_turn(
            bot: EklipZBot,
            enPlayer: int,
            gatherNodes: typing.Sequence[GatherTreeNode]) -> float:
        """Return the defender marginal army-per-turn threshold for gather-kill leaf pruning."""
        enTileGatherPerTurn = 0
        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(enPlayer)
        players = stats.players if stats is not None else [enPlayer]
        for pIdx in players:
            queue = bot.opponent_tracker.get_player_gather_queue(pIdx)
            if queue.gatherable_length > 0:
                enTileGatherPerTurn = max(enTileGatherPerTurn, max(0, queue.cur_max_tile_size - 1))

        enScores = bot.opponent_tracker.get_current_team_scores_by_player(enPlayer)
        enCities = enScores.cityCount if enScores is not None else 1
        ourCitiesInTree = sum(
            1
            for node in GatherTreeNode.iterate_tree_nodes(gatherNodes)
            if (node.tile.isCity or node.tile.isGeneral)
            and bot._map.is_player_on_team_with(node.tile.player, bot.general.player))
        netEnCityPerTurn = 0.5 * (enCities - ourCitiesInTree)
        return max(0.0, enTileGatherPerTurn + netEnCityPerTurn)

    # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_gather_kill_counts_the_visible_target_garrison -
    # The gather values exclude the root tile. Price its garrison separately from movable defense.
    @staticmethod
    def _estimate_gather_attack_defense(
            bot: EklipZBot,
            enPlayer: int,
            target: Tile,
            attackTurns: int,
            timeLimit: float) -> int:
        """Estimate defense at arrival using the forecast and a reachable visible gather."""
        tracker = bot.opponent_tracker
        fogDef = max(0, tracker.get_approximate_fog_army_risk(enPlayer, inTurns=attackTurns))
        visDefTurns, visDef = bot.win_condition_analyzer.get_dynamic_turns_visible_defense_against(
            [target], attackTurns, asPlayer=enPlayer, timeLimit=timeLimit)
        if visDefTurns > 0:
            remainingFog = max(0, tracker.get_approximate_fog_army_risk(
                enPlayer, inTurns=max(0, attackTurns - visDefTurns)))
            fogDef = max(fogDef, visDef + remainingFog)

        if target.visible and target.player == enPlayer:
            turn = bot._map.turn
            lastDefTurn = turn + attackTurns - 1
            garrison = target.army
            if target.isGeneral or target.isCity:
                garrison += lastDefTurn // 2 - turn // 2
            if not target.isDesert:
                garrison += lastDefTurn // 50 - turn // 50
            return garrison + fogDef

        return fogDef

    # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_launch_max_army_kill_when_enemy_city_capture_leaves_general_weak and
    # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_guaranteed_gather_kill_launches_when_safe -
    # single-stack quick-kill searches cannot represent a whole-board max-army launch. Once the enemy general is narrow enough,
    # evaluate the concrete gather forest against worst-case fog+visible defense and commit only when the kill is certain.
    @staticmethod
    def _check_for_guaranteed_gather_kill(
            bot: EklipZBot,
            enPlayer: int,
            enemyGeneral: Tile,
            altEnGenPositions: typing.Sequence[Tile],
            threat: ThreatObj | None,
            threatIsGeneralKill: bool,
            curExtraTurn: int) -> typing.Tuple[Move | None, Path | None, float]:
        """Return the first move of a committed max-army gather-kill when it is guaranteed and safe."""
        if enemyGeneral.isGeneral and enemyGeneral.player == enPlayer:
            killTarget, extraSearchTurns = enemyGeneral, 0
        elif len(altEnGenPositions) == 1:
            killTarget, extraSearchTurns = altEnGenPositions[0], 0
        elif len(altEnGenPositions) == 2:
            killTarget, extraSearchTurns = BotCombatOps._select_two_candidate_kill_target(bot, altEnGenPositions, bot.general)
        else:
            return None, None, 0.0

        isCommitted = (
            bot.committed_gather_kill_player == enPlayer
            and bot.committed_gather_kill_target is not None
            and bot.committed_gather_kill_arrival_turn > bot._map.turn)
        if isCommitted:
            if enemyGeneral.isGeneral and enemyGeneral.player == enPlayer:
                killTarget = enemyGeneral
            elif bot.committed_gather_kill_target in altEnGenPositions:
                killTarget = bot.committed_gather_kill_target
            maxKillTurns = bot.committed_gather_kill_arrival_turn - bot._map.turn
        else:
            interGenDistForFilter = bot._map.get_distance_between(bot.general, killTarget)
            if interGenDistForFilter <= 0 or interGenDistForFilter >= UNREACHABLE:
                return None, None, 0.0
            if bot._map.turn < 50 or interGenDistForFilter > 22:
                return None, None, 0.0
            # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_gather_kill_ignores_enemy_army_out_of_reach -
            # Reachable offense and defense, not the scoreboard, decide whether this gather can kill.
            maxKillTurns = min(22, max(16, interGenDistForFilter + 4))

        interGenDist = bot._map.get_distance_between(bot.general, killTarget)
        if interGenDist <= 0 or interGenDist >= UNREACHABLE:
            return None, None, 0.0

        skipTiles = None
        if not bot._map.is_walled_city_game and not bot._map.is_low_cost_city_game:
            skipTiles = {
                tile for tile in bot._map.get_all_tiles()
                if tile.isCity and not tile.discovered and tile != killTarget
            }

        bMap = bot.board_analysis.intergeneral_analysis.bMap

        def build_plan(negTiles: typing.Set[Tile] | None):
            val, usedTurns, gatherNodes = Gather.knapsack_max_gather_with_values(
                bot._map,
                [killTarget],
                maxKillTurns,
                negativeTiles=negTiles,
                skipTiles=skipTiles,
                searchingPlayer=bot.general.player,
                distPriorityMap=bMap,
                includeGatherTreeNodesThatGatherNegative=False,
                incrementBackward=False,
                useTrueValueGathered=True,
                cutoffTime=time.perf_counter() + 0.03,
                shouldLog=False,
                fastMode=False)
            if val <= 0 or usedTurns <= 0 or not gatherNodes:
                return None

            minLeafArmyPerTurn = BotCombatOps._get_gather_kill_min_leaf_army_per_turn(bot, enPlayer, gatherNodes)

            def invalidMoveFunc(node: GatherTreeNode) -> bool:
                return node.tile.army <= 1 or node.tile.player != bot.general.player

            def untilFunc(node: GatherTreeNode, prioObj: typing.Tuple, turnsLeft: int, curValue: int) -> bool:
                if node.gatherTurns <= 0 or turnsLeft - node.gatherTurns <= 0:
                    return True
                return (node.value / node.gatherTurns) > minLeafArmyPerTurn

            def pruneOrderFunc(node: GatherTreeNode, curObj: typing.Tuple | None) -> typing.Tuple:
                if node.gatherTurns <= 0 or node.trunkDistance <= 0:
                    return -1, -1, -1
                return node.value / node.gatherTurns, node.trunkValue / node.trunkDistance, node.trunkDistance

            prunedTurns, prunedVal, gatherNodes = Gather.prune_mst_until(
                gatherNodes,
                untilFunc=untilFunc,
                pruneOrderFunc=pruneOrderFunc,
                invalidMoveFunc=invalidMoveFunc,
                pruneBranches=True,
                noLog=True)
            if prunedTurns <= 0 or prunedVal <= 0 or not gatherNodes:
                return None
            plan = GatherCapturePlan.build_from_root_nodes(
                bot._map,
                gatherNodes,
                negativeTiles=negTiles,
                searchingPlayer=bot.general.player,
                onlyCalculateFriendlyArmy=False,
                priorityMatrix=None,
                includeGatherPriorityAsEconValues=False,
                includeCapturePriorityAsEconValues=False,
                cloneNodes=False)
            return gatherNodes, plan

        def evaluate_plan(negTiles: typing.Set[Tile] | None):
            built = build_plan(negTiles)
            if built is None:
                return None, 'no plan'
            gatherNodes, plan = built
            attackTurns = plan.length + extraSearchTurns
            enDef = BotCombatOps._estimate_gather_attack_defense(bot, enPlayer, killTarget, attackTurns, 0.015)
            requiredOffense = enDef + 2 if isCommitted else enDef + max(6, int(enDef * 0.25))
            if plan.gathered_army < requiredOffense:
                return None, f'{plan.gathered_army}v<{requiredOffense}d'
            return (gatherNodes, plan, attackTurns, enDef), None

        def abort_if_committed(reason: str) -> None:
            if isCommitted:
                bot.committed_gather_kill_target = None
                bot.committed_gather_kill_player = -1
                bot.committed_gather_kill_arrival_turn = -1
                bot.viewInfo.add_info_line(f'QK GATHER ABORT p{enPlayer} {reason}')

        evaluated, failureReason = evaluate_plan(set())
        if evaluated is None:
            abort_if_committed(failureReason)
            return None, None, 0.0

        gatherNodes, plan, attackTurns, enDef = evaluated
        if threatIsGeneralKill and threat is not None and attackTurns >= threat.turns + 1 + curExtraTurn:
            return None, None, 0.0

        def is_general_safe(usesOurGeneral: bool, attackTurns: int) -> bool:
            remainingGenArmy = 1 if usesOurGeneral else bot.general.army
            for tile in bot._map.get_all_tiles():
                if not tile.visible or tile.army < 4:
                    continue
                otherP = tile.player
                if (otherP < 0 or otherP == bot.general.player
                        or bot._map.is_player_on_team_with(bot.general.player, otherP)):
                    continue
                otherPlayer = bot._map.players[otherP]
                if otherPlayer.dead:
                    continue
                distToGeneral = bot._map.get_distance_between(tile, bot.general)
                if (distToGeneral < attackTurns
                        and tile.army - distToGeneral > remainingGenArmy + distToGeneral // 2):
                    return False

            if not usesOurGeneral:
                return True

            for otherPlayer in bot._map.players:
                otherP = otherPlayer.index
                if (otherP == bot.general.player or otherPlayer.dead
                        or bot._map.is_player_on_team_with(bot.general.player, otherP)):
                    continue
                safetyPadding = 0
                if otherP == enPlayer:
                    minDist = interGenDist
                    safetyPadding = 4
                else:
                    counterSources: typing.List[Tile] = []
                    if (otherPlayer.general is not None and otherPlayer.general.visible
                            and otherPlayer.general.isGeneral and otherPlayer.general.player == otherP):
                        counterSources.append(otherPlayer.general)
                    counterSources.extend(bot.alt_en_gen_positions[otherP])
                    counterSources.extend(otherPlayer.tiles)
                    if not counterSources:
                        continue
                    minDist = min(bot._map.get_distance_between(tile, bot.general) for tile in counterSources)
                if minDist < attackTurns:
                    counterFog = max(0, bot.opponent_tracker.get_approximate_fog_army_risk(
                        otherP,
                        cityLimit=None,
                        inTurns=max(0, attackTurns - minDist)))
                    if counterFog > remainingGenArmy + minDist // 2 + safetyPadding:
                        return False
            return True

        if not is_general_safe(bot.general in plan.tileSet, attackTurns):
            retryAccepted = False
            if bot.general in plan.tileSet:
                retryEvaluated, _ = evaluate_plan({bot.general})
                if retryEvaluated is not None:
                    retryGatherNodes, retryPlan, retryAttackTurns, retryEnDef = retryEvaluated
                    if is_general_safe(bot.general in retryPlan.tileSet, retryAttackTurns):
                        gatherNodes, plan, attackTurns, enDef = retryGatherNodes, retryPlan, retryAttackTurns, retryEnDef
                        retryAccepted = True
            if not retryAccepted:
                abort_if_committed('gen unsafe')
                return None, None, 0.0

        # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_launch_max_army_kill_when_enemy_city_capture_leaves_general_weak -
        # symmetric corridor branches often tie exactly; tile_index keeps the committed execution order deterministic
        # without changing gather-plan membership or economic priority.
        baseLeafValueFunc = BotGatherOps.get_tree_move_default_value_func(bot)

        def gatherKillLeafValueFunc(currentTile: Tile, currentPriorityObject: typing.Tuple | None):
            basePriorityObject = currentPriorityObject[:-1] if currentPriorityObject is not None else None
            basePriority = baseLeafValueFunc(currentTile, basePriorityObject)
            if basePriority is None:
                return None
            return (*basePriority, -currentTile.tile_index)

        move = BotGatherOps.get_tree_move_default(bot, gatherNodes, valueFunc=gatherKillLeafValueFunc)
        if move is None or not BotPathingUtils.is_move_safe_valid(bot, move):
            return None, None, 0.0

        bot.committed_gather_kill_target = killTarget
        bot.committed_gather_kill_player = enPlayer
        newArrival = bot._map.turn + plan.length
        bot.committed_gather_kill_arrival_turn = (
            min(bot.committed_gather_kill_arrival_turn, newArrival) if isCommitted else newArrival)
        bot.viewInfo.add_targeted_tile(killTarget, TargetStyle.RED, radiusReduction=0)
        bot.viewInfo.add_info_line(f'QK GATHER KILL p{enPlayer} {plan.gathered_army}v>{enDef}d {plan.length}t')
        logbook.info(
            f'QK GATHER KILL p{enPlayer} target={killTarget} gathered={plan.gathered_army} '
            f'enDef={enDef} attackTurns={attackTurns} planTurns={plan.length} extraSearchTurns={extraSearchTurns} move={move}')
        bot.gatherNodes = gatherNodes
        return move, None, 1.0

    @staticmethod
    def check_for_king_kills_and_races(bot: EklipZBot, threat: ThreatObj | None, force: bool = False) -> typing.Tuple[Move | None, Path | None, float]:
        kingKillPath = None
        kingKillChance = 0.0
        alwaysCheckKingKillWithinRange = 5
        if bot.is_all_in_losing and not bot.all_in_city_behind:
            alwaysCheckKingKillWithinRange = 7

        if BotTargeting.is_ffa_situation(bot):
            alwaysCheckKingKillWithinRange += 3

        extraTurnOnPriority = 0
        if threat is not None and bot._map.player_has_priority_over_other(bot.player.index, threat.threatPlayer, bot._map.turn + threat.turns):
            extraTurnOnPriority = 1

        threatIsGeneralKill = threat is not None and threat.threatType == ThreatType.Kill and threat.path.tail.tile.isGeneral

        ffaUnattackablePlayers = BotStateQueries.get_ffa_unattackable_players(bot)

        # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_launch_max_army_kill_when_enemy_city_capture_leaves_general_weak -
        # commitment is only valid while the target lives and the promised arrival is still in the future.
        committedPlayer = bot.committed_gather_kill_player
        if committedPlayer >= 0:
            clearCommittedGatherKill = bot.committed_gather_kill_arrival_turn <= bot._map.turn
            if committedPlayer < len(bot._map.players):
                committedPlayerObj = bot._map.players[committedPlayer]
                clearCommittedGatherKill = (
                    clearCommittedGatherKill
                    or committedPlayerObj.dead
                    or bot._map.is_player_on_team_with(bot.general.player, committedPlayer))
            else:
                clearCommittedGatherKill = True
            if clearCommittedGatherKill:
                bot.committed_gather_kill_target = None
                bot.committed_gather_kill_player = -1
                bot.committed_gather_kill_arrival_turn = -1

        enemyGeneral: Tile
        for enemyGeneral in bot.largeTilesNearEnemyKings.keys():
            if enemyGeneral is None or enemyGeneral.player == bot.general.player or enemyGeneral.player in bot._map.teammates:
                continue

            if enemyGeneral.player == -1 and BotStateQueries.is_still_ffa_and_non_dominant(bot):
                continue

            enPlayer = enemyGeneral.player
            if enPlayer == -1:
                enPlayer = bot.targetPlayer
            if enPlayer == -1:
                continue

            # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: a king-kill
            # is an attack and may only target players we are allowed to attack.
            if ffaUnattackablePlayers is not None and enPlayer in ffaUnattackablePlayers:
                continue

            altEnGenPositions = bot.alt_en_gen_positions[enPlayer]

            curExtraTurn = extraTurnOnPriority

            turnsToDeath = None
            killRaceCutoff = 0.3
            if threatIsGeneralKill:
                turnsToDeath = threat.turns + 1 + curExtraTurn
                econRatio = bot.opponent_tracker.get_current_econ_ratio()
                killRaceCutoff = min(0.99, 0.95 * econRatio * econRatio)

            thisPlayerDepth = alwaysCheckKingKillWithinRange

            if bot.shortest_path_to_target_player is not None and bot.targetPlayer == enPlayer:
                thisPlayerDepth = min(thisPlayerDepth, bot.shortest_path_to_target_player.length // 3)

            attackNegTiles = set()
            targetArmy = 1

            if not enemyGeneral.visible:
                if not enemyGeneral.isGeneral:
                    pass

            threatDistCutoff = 1000
            if threat is not None:
                threatDistCutoff = threat.turns + curExtraTurn
                if not bot._map.players[threat.threatPlayer].knowsKingLocation:
                    tilesOppHasntSeen = set([
                        t for t in bot.player.tiles
                        if bot._map.get_distance_between(enemyGeneral, t) <= bot.shortest_path_to_target_player.length
                           and bot._map.get_distance_between(bot.general, t) < bot.shortest_path_to_target_player.length // 3
                    ])
                    closeTilesOppHasSeen = set()
                    for tile in bot.armyTracker.tiles_ever_owned_by_player[threat.threatPlayer]:
                        if tile in tilesOppHasntSeen:
                            tilesOppHasntSeen.discard(tile)
                            closeTilesOppHasSeen.add(tile)
                        for adj in tile.adjacents:
                            if adj.player == bot.general.player:
                                if adj in tilesOppHasntSeen:
                                    tilesOppHasntSeen.discard(adj)
                                    closeTilesOppHasSeen.add(adj)

                    unknownsToHunt = len(tilesOppHasntSeen) - len(closeTilesOppHasSeen) - threat.turns
                    if unknownsToHunt > 0:
                        cutoffIncrease = int(unknownsToHunt ** 0.5) - 1
                        if cutoffIncrease > 0:
                            threatDistCutoff += cutoffIncrease

            nonGenArmy = 0
            addlIncrement = 0.0
            trackedFogArmy = bot.armyTracker.get_recently_tracked_fog_army_amount(enPlayer)

            if not enemyGeneral.visible:
                defTurns = 0
                # Tests/test_OffenseAnalyzer.py::test_should_keep_forcing_after_enemy_blocker_enters_fog
                # Known fog stacks participate as concrete blockers, not as a second
                # copy of the same army guarding the general.
                optTargetArmy = max(0, bot.opponent_tracker.get_approximate_fog_army_risk(
                    enPlayer, cityLimit=None, inTurns=defTurns) - trackedFogArmy)
                newTargetArmyOption = optTargetArmy

                if enemyGeneral.isGeneral:
                    newTargetArmyOption -= enemyGeneral.army

                if newTargetArmyOption > targetArmy:
                    targetArmy = newTargetArmyOption
                    nonGenArmy = optTargetArmy

                if threat is None and bot.opponent_tracker.get_player_gather_queue(enPlayer).cur_max_tile_size > 2:
                    addlIncrement += 0.5

                logbook.info(f'will attmpt QK en{enPlayer} fog defense in {defTurns}t was {targetArmy}')

            if not enemyGeneral.isGeneral:
                addlIncrement += 0.5
                if not BotTargeting.is_ffa_situation(bot):
                    thisPlayerDepth = max(3, thisPlayerDepth - 5)

            if len(altEnGenPositions) < 20:
                # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_limit_quick_kill_to_half_the_current_intergeneral_distance
                # Forward positioning alone can include long off-axis detours.
                # Bound fresh QKs by the current distance between these generals.
                enemyDistances = bot._map.get_distance_matrix_including_obstacles(enemyGeneral).raw
                interGeneralDistance = enemyDistances[bot.general.tile_index]
                qkDist = interGeneralDistance // 2 if interGeneralDistance < UNREACHABLE else 0
                homeDistances = bot._map.get_distance_matrix_including_obstacles(bot.general).raw
                targetDistances = [bot._map.get_distance_matrix_including_obstacles(tile).raw for tile in altEnGenPositions]
                committed = bot.committed_quick_kill
                committedSources: set[Tile] = set()
                if committed is not None and committed.tail.tile in altEnGenPositions:
                    # The already-committed column can shrink below the fresh launch threshold.
                    committedSources = {
                        tile for tile in committed.tileSet
                        if tile.player == bot.general.player and tile.army > 1
                    }
                # Committed sources may already be mid-route past the cap; fresh
                # sources must sit inside it and still be closer to a target
                # than to our general.
                qkSources: set[Tile] = set(committedSources)
                for source in bot.largePlayerTiles:
                    if source.army <= 5:
                        continue
                    index = source.tile_index
                    closestTarget = min((distances[index] for distances in targetDistances), default=UNREACHABLE)
                    if closestTarget < homeDistances[index] and closestTarget <= qkDist:
                        qkSources.add(source)
                quickKill = None
                if qkSources and qkDist > 0:
                    quickKill = SearchUtils.dest_breadth_first_target(
                        bot._map,
                        altEnGenPositions,
                        max(targetArmy, 1),
                        0.05,
                        qkDist,
                        attackNegTiles,
                        bot.general.player,
                        ignoreGoalArmy=bot.has_defenseless_modifier,
                        additionalIncrement=addlIncrement,
                        noLog=True,
                        sourceTiles=qkSources)
                    logbook.info(f'QK @{enPlayer} turns {qkDist} for targetArmy {max(1, targetArmy)} addlInc {addlIncrement} returned {quickKill}   --  @ {" | ".join([str(t) for t in altEnGenPositions])},  attackNegs {" | ".join([str(t) for t in attackNegTiles])}')

                # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather:
                # targetArmy is the same pessimistic fog-defense estimate used for the cutoff;
                # once it climbs past the committed stack's size the search returns no path at
                # all and the in-flight attack dies before the continuation gate can see it.
                # Retry with the committed sources and without the fog-defense
                # reserve; only the committed path may look past the cap.
                if ((quickKill is None or quickKill.length == 0)
                        and committed is not None and committedSources):
                    committedDistances = bot._map.get_distance_matrix_including_obstacles(committed.tail.tile).raw
                    committedDepth = max((committedDistances[tile.tile_index] for tile in committedSources
                                          if committedDistances[tile.tile_index] < UNREACHABLE), default=0)
                    relaxedQuickKill = SearchUtils.dest_breadth_first_target(
                        bot._map,
                        (committed.tail.tile,),
                        1,
                        0.05,
                        max(qkDist, committedDepth),
                        attackNegTiles,
                        bot.general.player,
                        ignoreGoalArmy=bot.has_defenseless_modifier,
                        additionalIncrement=addlIncrement,
                        noLog=True,
                        sourceTiles=committedSources)
                    if (relaxedQuickKill is not None and relaxedQuickKill.length > 0
                            and relaxedQuickKill.tail.tile == bot.committed_quick_kill.tail.tile
                            and relaxedQuickKill.start.tile in bot.committed_quick_kill.tileSet):
                        logbook.info(f'    QK relaxed retry for committed attack returned {relaxedQuickKill}')
                        quickKill = relaxedQuickKill

                if quickKill is not None and quickKill.length > 0:
                    connectedTiles, missingRequired = MapSpanningUtils.get_spanning_tree_from_tile_lists(bot._map, altEnGenPositions, set())
                    additionalKillDist = len(connectedTiles)
                    enemyNegTiles = []
                    if threat is not None:
                        enemyNegTiles.append(threat.path.start.tile)
                        enemyNegTiles.extend(quickKill.tileList)
                    maxEnDefTurns = quickKill.length + additionalKillDist
                    cityLimit = 1
                    if not enemyGeneral.isGeneral:
                        cityLimit += 1

                    cutoffKillArmy = 0
                    cutoffEmergence = 0.4
                    if threatIsGeneralKill:
                        cutoffKillArmy = bot.opponent_tracker.get_approximate_fog_army_risk(enPlayer, cityLimit=None, inTurns=0)
                        if enemyGeneral.isGeneral:
                            cutoffKillArmy -= enemyGeneral.army + quickKill.length // 2
                        cutoffEmergence = 0.15
                    else:
                        bestDef = bot.opponent_tracker.get_approximate_fog_army_risk(enPlayer, cityLimit=None, inTurns=maxEnDefTurns - 3)

                        cutoffKillArmy = bestDef + 2 * additionalKillDist - 5

                    cutoffKillArmy = max(0, cutoffKillArmy - trackedFogArmy)

                    # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather:
                    # cutoffKillArmy is a worst-case fog-defense estimate that drifts +-30+
                    # army turn to turn as the enemy gather-queue reorders and inflates with
                    # fresh sightings. When the fresh quickKill continues a kill attack we
                    # already committed to (same target, path starts on the committed route),
                    # the risk was priced in at commit time: keep marching while the path
                    # exists and only bail on HARD new information - the target's visible army
                    # outgrowing the accepted cutoff. Otherwise the stack parks mid-attack
                    # while a ~3x slower gather replans from scratch.
                    isCommittedContinuation = (
                        bot.committed_quick_kill is not None
                        and quickKill.tail.tile == bot.committed_quick_kill.tail.tile
                        and quickKill.start.tile in bot.committed_quick_kill.tileSet)
                    effectiveKillCutoff = cutoffKillArmy
                    if isCommittedContinuation:
                        enemyGeneralFloor = 0
                        if enemyGeneral.isGeneral:
                            enemyGeneralFloor = enemyGeneral.army + quickKill.length // 2
                        effectiveKillCutoff = max(
                            bot.committed_quick_kill_cutoff,
                            enemyGeneralFloor)

                    if quickKill.value > effectiveKillCutoff or threatIsGeneralKill:
                        logbook.info(f"    quick-kill path val {quickKill.value} > ({cutoffKillArmy} in {maxEnDefTurns}t) found to kill enemy king w/ additionalKillDist {additionalKillDist}? {str(quickKill)}")
                        ogQuickKill = quickKill
                        ogAdditionalKillDist = additionalKillDist
                        # Reset per enemyGeneral iteration - wrpPath only gets assigned when the
                        # isGeneral guard below runs the QK WRP eval, and without a reset a previous
                        # enemy's route would leak into this enemy's render decision.
                        wrpPath: Path | None = None
                        if not quickKill.tileList[-1].isGeneral:
                            turns = 30
                            if threat is not None:
                                turns = threat.turns

                            startTile = quickKill.tileList[0]

                            with bot.perf_timer.begin_move_event(f'QK WRP {startTile} tgA {cutoffKillArmy}'):
                                maxTime = 0.020

                                # Tests/test_FFA.py::test_should_snap_kill_nearby_ffa_general_after_enemy_army_loss:
                                # reveal candidates for the enemy actually being evaluated (enPlayer),
                                # not bot.targetPlayer which can be -1 or a different FFA enemy.
                                toReveal = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=0, player=enPlayer, cutoffEmergenceRatio=cutoffEmergence, includeCities=False, requirePredictedFogTeamTile=True)

                                wrpPath = WatchmanRouteUtils.get_watchman_path(
                                    bot._map,
                                    startTile,
                                    toReveal,
                                    timeLimit=maxTime,
                                )

                            if wrpPath is not None:
                                closest = None
                                closestDist = 100
                                found = False
                                for t in wrpPath.tileList:
                                    dist = bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, t)
                                    if dist < closestDist:
                                        closest = t
                                        closestDist = dist

                                    if not found:
                                        found = True
                                        quickKill = wrpPath

                                if found:
                                    bot.info(f'QK WRP {wrpPath}')
                                    additionalKillDist = closestDist

                                if quickKill != wrpPath:
                                    bot.viewInfo.add_info_line(f'skipped QK wrpPath (addl {additionalKillDist}) was {wrpPath}')

                        killRaceChance = BotCombatOps.get_kill_race_chance(bot, quickKill, enGenProbabilityCutoff=cutoffEmergence + 0.1, turnsToDeath=turnsToDeath, cutoffKillArmy=cutoffKillArmy, againstPlayer=enPlayer, threat=threat)
                        # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_quick_kill_through_a_survivable_blocker:
                        # A reveal tour must not replace an affordable direct capture that
                        # covers the same candidates and gets to the general no later.
                        preferDirectCapture = False
                        if (not threatIsGeneralKill and quickKill is not ogQuickKill
                                and ogQuickKill.value > effectiveKillCutoff
                                and ogQuickKill.length + ogQuickKill.requiredDelay
                                <= quickKill.length + quickKill.requiredDelay + additionalKillDist):
                            directChance = BotCombatOps.get_kill_race_chance(
                                bot, ogQuickKill.clone(), enGenProbabilityCutoff=cutoffEmergence + 0.1,
                                turnsToDeath=turnsToDeath, cutoffKillArmy=cutoffKillArmy,
                                againstPlayer=enPlayer, threat=threat,
                            )
                            if directChance == 1.0:
                                quickKill = ogQuickKill
                                killRaceChance = directChance
                                additionalKillDist = ogAdditionalKillDist
                                preferDirectCapture = True
                        # Tests/test_OffenseAnalyzer.py::test_should_abuse_loop_against_wait_dive_and_defend
                        # The reveal sweep trades turns for army. In a race it
                        # must not discard a faster concrete kill route before
                        # the same conservative chance evaluator sees it.
                        if threatIsGeneralKill and killRaceChance < killRaceCutoff and quickKill is not ogQuickKill:
                            directRaceChance = BotCombatOps.get_kill_race_chance(
                                bot, ogQuickKill, enGenProbabilityCutoff=cutoffEmergence + 0.1,
                                turnsToDeath=turnsToDeath, cutoffKillArmy=cutoffKillArmy,
                                againstPlayer=enPlayer, threat=threat,
                            )
                            if directRaceChance >= killRaceCutoff:
                                quickKill = ogQuickKill
                                killRaceChance = directRaceChance
                                additionalKillDist = ogAdditionalKillDist
                        qkRacing = threat is None or not threatIsGeneralKill or killRaceChance >= killRaceCutoff
                        # Draw the evaluated WRP route in light gray underneath the other paths when
                        # we decide not to use it (skipped, or kill race chance too low). When we do
                        # race it, quickKill IS wrpPath and it gets the yellow QK coloring below.
                        if wrpPath is not None and (quickKill is not wrpPath or not qkRacing):
                            bot.viewInfo.color_path(PathColorer(wrpPath, *Colors.LIGHT_GRAY, 215, 8, 140), renderOnBottom=True)
                        if qkRacing:
                            # Tests/test_OffenseAnalyzer.py::test_should_open_evasion_instead_of_diving_through_blocker
                            # A winning race is still only a forcing threat while a nearby stack can block us.
                            offense_result, dive, diveChance = BotCombatOps._screen_quick_kill_for_evasion(
                                bot, ogQuickKill, tuple(altEnGenPositions), enPlayer, targetArmy,
                                effectiveKillCutoff, set(attackNegTiles), max(qkDist, ogQuickKill.length), addlIncrement, threat,
                                turnsToDeath, killRaceCutoff, cutoffEmergence + 0.1, cutoffKillArmy,
                            )
                            if offense_result is not None:
                                if dive is None:
                                    if isCommittedContinuation:
                                        bot.committed_quick_kill = None
                                        bot.committed_quick_kill_cutoff = 0
                                    # Do not reissue this enemy's rejected QK via the fallback kill searches.
                                    continue
                                quickKill = dive
                                killRaceChance = diveChance
                            bot.info(f"QK {quickKill.value} {quickKill.length}t kill race chance {killRaceChance:.3f} > {killRaceCutoff:.2f} with cutoffKillArmy {cutoffKillArmy} in {maxEnDefTurns}t +{additionalKillDist} (turns to death {turnsToDeath}) :^)")
                            bot.viewInfo.color_path(PathColorer(quickKill, 255, 240, 79, 244, 5, 200))
                            move = Move(quickKill.start.tile, quickKill.start.next.tile)
                            if BotPathingUtils.is_move_safe_valid(bot, move):
                                if preferDirectCapture and quickKill is ogQuickKill:
                                    bot.viewInfo.add_info_line(f'QK direct {move.dest}: full coverage')
                                bot.curPath = None
                                if quickKill.start.next.tile.isCity:
                                    bot.curPath = quickKill

                                for t in altEnGenPositions:
                                    bot.viewInfo.add_targeted_tile(t, TargetStyle.RED, radiusReduction=0)

                                if connectedTiles:
                                    for t in connectedTiles:
                                        bot.viewInfo.add_targeted_tile(t, TargetStyle.RED, radiusReduction=8)
                                bot.viewInfo.infoText = f"QK chance {killRaceChance:.2f} {quickKill.value}v > {cutoffKillArmy} in {maxEnDefTurns}t {quickKill.length}t+{additionalKillDist}t :^)"
                                # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather:
                                # remember the committed attack so next turn's fresh eval can
                                # recognize it as a continuation instead of abandoning it on
                                # marginal cutoff drift. The anchor cutoff must only update on
                                # a FRESH commit - a continuation passing under the inflated
                                # estimate would otherwise ratchet the anchor above the stack's
                                # remaining value and kill the attack next turn.
                                bot.committed_quick_kill = quickKill
                                if not isCommittedContinuation:
                                    bot.committed_quick_kill_cutoff = cutoffKillArmy
                                if offense_result is not None:
                                    move = OffenseAnalysisMove(move, offense_result.overlay)
                                return move, quickKill, killRaceChance
                        elif killRaceChance > kingKillChance:
                            bot.info(f"QK (low chance) {quickKill.value} {quickKill.length}t kill race chance {killRaceChance:.3f} < {killRaceCutoff:.2f} but > kkc {kingKillChance:.2f} (with cutoffKillArmy {cutoffKillArmy} in {maxEnDefTurns}t +{additionalKillDist} (death {turnsToDeath}t) :^(")
                            # Tests/test_OffenseAnalyzer.py::OffenseAnalyzerTests.test_should_avoid_contested_tiles_on_low_chance_quick_kill:
                            # A raw-positive but low-assurance QK may not pay a contested shortcut;
                            # replace it only with an exact candidate path certified inside the safe fill.
                            low_chance_analysis = BotCombatOps.analyze_low_chance_quick_kill(
                                bot, ogQuickKill.start.tile, enPlayer, tuple(altEnGenPositions), set(attackNegTiles),
                                max(qkDist, ogQuickKill.length), max(1, targetArmy, effectiveKillCutoff), addlIncrement,
                            )
                            if low_chance_analysis is not None and low_chance_analysis.safe_kill_paths is not None:
                                safe_paths = low_chance_analysis.safe_kill_paths
                                quickKill = BotCombatOps.best_safe_quick_kill(safe_paths)
                                killRaceChance = min(killRaceChance, BotCombatOps._get_safe_quick_kill_race_chance(
                                    bot, enPlayer, tuple(altEnGenPositions), safe_paths, turnsToDeath,
                                ))
                            if quickKill is not None and killRaceChance > kingKillChance:
                                kingKillPath = quickKill
                                kingKillChance = killRaceChance
                        else:
                            bot.info(f"NO QK {quickKill.value} {quickKill.length}t kill race chance {killRaceChance:.3f} vs cutoff {killRaceCutoff:.2f} with cutoffKillArmy {cutoffKillArmy} in {maxEnDefTurns}t +{additionalKillDist} :(")
                            # Tests/test_GeneralTradeStrategy.py: an
                            # UNFAVORABLE same-turn mutual capture is still
                            # the survival fallback - keep it as backup even
                            # at chance 0 so BotDefense can force the trade
                            # when no adequate defense exists.
                            if (kingKillPath is None and threat is not None and threatIsGeneralKill
                                    and quickKill.tail.tile.isGeneral and quickKill.tail.tile.player == enPlayer
                                    and quickKill.length + quickKill.requiredDelay == threat.turns + 1):
                                kingKillPath = quickKill
                    else:
                        # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather:
                        # even the committed-attack tolerance could not justify continuing -
                        # the attack is decisively dead; release the commitment so a fresh
                        # commit elsewhere isn't held to stale state.
                        if bot.committed_quick_kill is not None and effectiveKillCutoff != cutoffKillArmy:
                            bot.committed_quick_kill = None
                            bot.committed_quick_kill_cutoff = 0
                        logbook.info(f" ---quick-kill path val {quickKill.value} < {cutoffKillArmy} (effective {effectiveKillCutoff}) in {maxEnDefTurns}t {quickKill.length}t+{additionalKillDist}t @enemy king. Low val. {str(quickKill)}")
                elif (bot.committed_quick_kill is not None
                        and bot.committed_quick_kill.tail.tile in altEnGenPositions):
                    # Tests/test_AllIn.py::AllInTests.test_should_continue_committed_kill_attack_instead_of_slow_gather:
                    # no path to THIS enemy's committed target at all - the stack died or the
                    # route is gone; release the commitment. Guarded on the committed tail so
                    # another enemy's empty search in FFA can't clear a live commitment.
                    bot.committed_quick_kill = None
                    bot.committed_quick_kill_cutoff = 0

            if not enemyGeneral.isGeneral and not BotTargeting.is_ffa_situation(bot) and len(altEnGenPositions) > 2:
                continue

            logbook.info(
                f"Performing depth increasing BFS kill search on enemy king {enemyGeneral.toString()} depth {thisPlayerDepth}")
            with bot.perf_timer.begin_move_event(f"race depth increasing vs p{enPlayer} {enemyGeneral}"):
                inc = 1
                for depth in range(2, thisPlayerDepth, inc):
                    enemyNegTiles = []
                    if threat is not None:
                        enemyNegTiles.append(threat.path.start.tile)
                    enemySavePath = BotDefense.get_best_defense(bot, enemyGeneral, depth - 1, enemyNegTiles)
                    defTurnsLeft = depth - 1
                    depthTargetArmy = targetArmy
                    if enemySavePath is not None:
                        defTurnsLeft -= enemySavePath.length
                        depthTargetArmy = max(enemySavePath.value + nonGenArmy, depthTargetArmy)
                        if not enemyGeneral.visible:
                            depthTargetArmy = max(depthTargetArmy, enemySavePath.value + nonGenArmy + BotDefense.determine_fog_defense_amount_available_for_tiles(bot, altEnGenPositions, enPlayer, fogDefenseTurns=defTurnsLeft))
                        logbook.info(f"  targetArmy {targetArmy}, enemySavePath {enemySavePath.toString()}")
                        attackNegTiles = enemySavePath.tileSet.copy()
                        attackNegTiles.remove(enemyGeneral)

                    if not enemyGeneral.visible:
                        depthTargetArmy = max(depthTargetArmy, BotDefense.determine_fog_defense_amount_available_for_tiles(bot, altEnGenPositions, enPlayer, fogDefenseTurns=depth - 1))

                    logbook.info(f"  targetArmy to add to enemyGeneral kill = {depthTargetArmy}")
                    shouldPrioritizeTileCaps = (
                            not BotStateQueries.is_all_in(bot)
                            and not BotTargeting.is_ffa_situation(bot)
                            and (threat is None or threat.threatType != ThreatType.Kill)
                    )
                    killPath = SearchUtils.dest_breadth_first_target(
                        bot._map,
                        altEnGenPositions,
                        max(depthTargetArmy, 1),
                        0.05,
                        depth,
                        attackNegTiles,
                        bot.general.player,
                        dupeThreshold=3,
                        preferCapture=shouldPrioritizeTileCaps,
                        ignoreGoalArmy=bot.has_defenseless_modifier,
                        additionalIncrement=addlIncrement,
                        noLog=True)
                    if killPath is not None and killPath.length > 0:
                        killChance = 0.0
                        if killPath and threatIsGeneralKill:
                            killChance = BotCombatOps.get_kill_race_chance(bot, killPath, enGenProbabilityCutoff=0.3, turnsToDeath=turnsToDeath, againstPlayer=enPlayer, threat=threat)
                        logbook.info(f"    depth {depth} path found to kill enemy king? {str(killPath)}")
                        if threat is None or threat.threatType != ThreatType.Kill or ((threatDistCutoff >= killPath.length or BotCombatOps._is_favorable_general_trade(bot, killPath, threat, enPlayer)) and killChance > killRaceCutoff):
                            logbook.info(f"    DEST BFS K found kill path length {killPath.length} :^)")
                            bot.viewInfo.color_path(PathColorer(killPath, 255, 240, 79, 244, 5, 200))
                            move = Move(killPath.start.tile, killPath.start.next.tile)
                            bot.curPath = None
                            if killPath.start.next.tile.isCity:
                                bot.curPath = killPath
                            if BotPathingUtils.is_move_safe_valid(bot, move):
                                bot.viewInfo.infoText = f"Depth increasing Killpath against general length {killPath.length}"
                                return move, killPath, killChance
                        elif killChance > kingKillChance:
                            bot.info(f"    DEST BFS K (low chance) {killPath.value} {killPath.length}t kill race chance {killChance:.3f} < {killRaceCutoff:.2f}  but > kingKillChance {kingKillChance:.2f} :(")
                            kingKillPath = killPath
                            kingKillChance = killChance
                        else:
                            logbook.info(
                                f"    DEST BFS K found kill path {str(killPath)} BUT ITS LONGER THAN OUR THREAT LENGTH :(")
                            if kingKillPath is None:
                                logbook.info("      saving above kingKillPath as backup in case we can't defend threat")
                                kingKillPath = killPath

                rangeBasedOnDistance = int(BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation) // 3 - 1)
                additionalKillArmyRequirement = 0
                if not enemyGeneral.isGeneral:
                    additionalKillArmyRequirement = bot.opponent_tracker.get_approximate_fog_army_risk(enPlayer, cityLimit=None, inTurns=0)
                additionalKillArmyRequirement = max(0, additionalKillArmyRequirement)

                if not force and (not bot.opponent_tracker.winning_on_army(byRatio=1.3)
                                  and not bot.opponent_tracker.winning_on_army(byRatio=1.3, againstPlayer=bot.targetPlayer)
                                  and not BotStateQueries.is_all_in(bot)
                                  and not enemyGeneral.visible):
                    rangeBasedOnDistance = int(BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation) // 4 - 1)

                    additionalKillArmyRequirement = bot.opponent_tracker.get_approximate_fog_army_risk(enPlayer, cityLimit=None, inTurns=3)
                    logbook.info(f'additional kill army requirement is currently {additionalKillArmyRequirement}')

                depth = max(alwaysCheckKingKillWithinRange, rangeBasedOnDistance)

                if bot.is_all_in_losing or BotTargeting.is_ffa_situation(bot):
                    depth += 5

                logbook.info(f"Performing depth {depth} BFS kill search on enemy kings")
                fullKillReq = targetArmy + additionalKillArmyRequirement
                altEnGenGoalPositions = {altEnGenPosition: (0, -fullKillReq, 1.0) for altEnGenPosition in altEnGenPositions}
                killPath = SearchUtils.dest_breadth_first_target(bot._map, altEnGenGoalPositions, fullKillReq, 0.05, depth, attackNegTiles, bot.general.player, False, 3)
                killChance = 0.0
                if killPath:
                    killChance = BotCombatOps.get_kill_race_chance(bot, killPath, enGenProbabilityCutoff=0.3, turnsToDeath=turnsToDeath, againstPlayer=enPlayer, threat=threat)
                if (killPath is not None and killPath.length >= 0) and (threat is None or threat.threatType != ThreatType.Kill or ((threatDistCutoff >= killPath.length or BotCombatOps._is_favorable_general_trade(bot, killPath, threat, enPlayer)) and killChance > killRaceCutoff)):
                    logbook.info(f"DBFT d{depth} for {fullKillReq}a found kill path length {killPath.length} :^)")
                    bot.curPath = None
                    bot.viewInfo.color_path(PathColorer(killPath, 200, 100, 0))
                    move = Move(killPath.start.tile, killPath.start.next.tile)

                    if BotPathingUtils.is_move_safe_valid(bot, move):
                        bot.info(f"DBFT d{depth} K for {fullKillReq}a: {killPath.length}t {killPath.value}v  (a = tg{targetArmy} + addl{additionalKillArmyRequirement}) force {str(force)[0]}")
                        return move, killPath, killChance

                elif killChance > kingKillChance:
                    bot.info(f"DBFT d{depth} for {fullKillReq}a (low chance) {killPath.value} {killPath.length}t kill race chance {killChance:.3f} < {killRaceCutoff:.2f} but > kingKillChance {kingKillChance:.2f} :(")
                    kingKillPath = killPath
                    kingKillChance = killChance
                elif killPath is not None and killPath.length > 0:
                    logbook.info(
                        f"DEST BFS K found kill path {str(killPath)} BUT ITS LONGER THAN OUR THREAT LENGTH :(")
                    if kingKillPath is None:
                        logbook.info("  saving above kingKillPath as backup in case we can't defend threat")

                        kingKillPath = killPath

            if BotTargeting.is_ffa_situation(bot):
                tiles = bot.largeTilesNearEnemyKings[enemyGeneral]
                if len(tiles) > 0:
                    logbook.info(f"Attempting to find A_STAR kill path against general {enemyGeneral.player} ({enemyGeneral})")
                    bestTurn = 1000
                    bestPath = None
                    targets = set(altEnGenPositions)
                    path = SearchUtils.a_star_kill(
                        bot._map,
                        tiles,
                        targets,
                        0.03,
                        BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation) // 4,
                        requireExtraArmy=targetArmy + additionalKillArmyRequirement,
                        negativeTiles=attackNegTiles)

                    killChance = 0.0
                    if path:
                        killChance = BotCombatOps.get_kill_race_chance(bot, path, enGenProbabilityCutoff=0.3, turnsToDeath=turnsToDeath, againstPlayer=enPlayer, threat=threat)

                    if (path is not None and path.length >= 0) and (threat is None or threat.threatType != ThreatType.Kill or ((threatDistCutoff >= path.length or BotStateQueries.is_all_in(bot) or BotCombatOps._is_favorable_general_trade(bot, path, threat, enPlayer)) and threat.threatPlayer == enemyGeneral.player and killChance > killRaceCutoff)):
                        logbook.info(f"  A_STAR found kill path length {path.length} :^)")
                        bot.viewInfo.color_path(PathColorer(path, 174, 4, 214, 255, 10, 200))
                        bot.curPath = path.get_subsegment(2)
                        bot.curPathPrio = 5
                        if path.length < bestTurn:
                            bestPath = path
                            bestTurn = path.length
                    elif path is not None and path.length > 0:
                        logbook.info(f"  A_STAR found kill path {str(path)} BUT ITS LONGER THAN OUR THREAT LENGTH :(")
                        bot.viewInfo.color_path(PathColorer(path, 114, 4, 194, 255, 20, 100))
                        if kingKillPath is None:
                            logbook.info("    saving above kingKillPath as backup in case we can't defend threat")
                            kingKillPath = path
                    if bestPath is not None:
                        bot.info(f"A* Killpath! {enemyGeneral.toString()},  {bestPath.toString()}")
                        move = Move(bestPath.start.tile, bestPath.start.next.tile)
                        return move, path, killChance

            # Tests/test_WinConditionAnalyzer.py::WinConditionAnalyzerTests.test_should_launch_max_army_kill_when_enemy_city_capture_leaves_general_weak -
            # only spend the expensive max-army gather evaluation after every direct single-stack kill search failed.
            gatherKillMove, _, gatherKillChance = BotCombatOps._check_for_guaranteed_gather_kill(
                bot,
                enPlayer,
                enemyGeneral,
                altEnGenPositions,
                threat,
                threatIsGeneralKill,
                curExtraTurn)
            if gatherKillMove is not None:
                return gatherKillMove, None, gatherKillChance

        return None, kingKillPath, kingKillChance

    # @staticmethod
    # def get_army_scrim_move(
    #         bot: EklipZBot,
    #         friendlyArmyTile: Tile,
    #         enemyArmyTile: Tile,
    #         friendlyHasKillThreat: bool | None = None,
    #         forceKeepMove=False
    # ) -> Move | None:
    #     friendlyPath, enemyPath, result = BotCombatOps.get_army_scrim_paths(
    #         bot,
    #         friendlyArmyTile,
    #         enemyArmyTile,
    #         friendlyHasKillThreat=friendlyHasKillThreat)
    #     if friendlyPath is not None and friendlyPath.length > 0:
    #         firstPathMove = BotPathingUtils.get_first_path_move(bot, friendlyPath)
    #         if (
    #                 firstPathMove
    #                 and not result.best_result_state.captured_by_enemy
    #                 and (result.net_economy_differential > bot.engine_mcts_move_estimation_net_differential_cutoff or forceKeepMove)
    #         ):
    #             bot.info(f'ARMY SCRIM MOVE {str(friendlyArmyTile)}@{str(enemyArmyTile)} EVAL {str(result)}: {str(firstPathMove)}')

    #             return firstPathMove

    #     return None

    @staticmethod
    def _is_favorable_general_trade(bot: EklipZBot, path: Path, threat: ThreatObj | None, enPlayer: int) -> bool:
        """True when `path` is a same-turn mutual general capture the trade
        evaluator rates FAVORABLE. Lets the kill-race search gates admit the
        same-turn tie even when the legacy threatDistCutoff (real capture
        turn - 1 with no priority) would reject a path of that length; the
        re-evaluation keeps the relaxation narrow - a mere chance>0 or a late
        path does not get widened. Tests: Tests/test_GeneralTradeStrategy.py"""
        if threat is None or path is None:
            return False
        evaluation = BotCombatOps.evaluate_general_trade(bot, path, threat, enPlayer)
        return evaluation is not None and evaluation.favorable

    @staticmethod
    def evaluate_general_trade(bot: EklipZBot, attack_path: Path, threat: ThreatObj, against_player: int) -> GeneralTradeEvaluation | None:
        """
        Projects whether simultaneously capturing each other's general with
        `attack_path` (ours) while `threat` (theirs) lands the same turn is a
        trade we WANT. Returns a GeneralTradeEvaluation, or None when the
        paths are not a valid mutual general capture or the projection
        cannot be derived safely - never mutates the board or paths.

        Tests: Tests/test_GeneralTradeStrategy.py
        """
        if attack_path is None or threat is None:
            return None
        if threat.threatType != ThreatType.Kill:
            return None
        us = bot._map.player_index
        if (against_player < 0 or against_player == us or against_player in bot._map.teammates
                or bot._map.scores[against_player] is None or bot._map.scores[against_player].dead):
            return None
        # the kill path's tail must be that player's KNOWN general and the
        # threat must land on OUR actual general - no inferred candidates
        targetGen = attack_path.tail.tile
        ourGen = bot._map.generals[us] if us < len(bot._map.generals) else None
        if (not targetGen.isGeneral or targetGen.player != against_player
                or ourGen is None or threat.path.tail.tile is not ourGen
                or threat.threatPlayer != against_player):
            return None
        # same-tick arrival only (atomic trade); earlier kills are handled by
        # the ordinary race logic, not the trade evaluator
        if attack_path.length + attack_path.requiredDelay != threat.turns + 1:
            return None
        # the two paths must not cross anywhere except the two general tiles
        attackTiles = {t for t in attack_path.tileList if not t.isGeneral}
        threatTiles = {t for t in threat.path.tileList if not t.isGeneral}
        if attackTiles & threatTiles:
            return None
        # Tests/test_GeneralTradeStrategy.py
        # test__adapter__required_delay_rejected: waiting is not modeled by
        # the projection - each side's growth window is derived from its own
        # path length, so a delayed path would be projected against the WRONG
        # capture turn. Early arrivals are already handled by the race logic.
        if attack_path.requiredDelay != 0 or threat.path.requiredDelay != 0:
            logbook.info(f'GeneralTradeEval rejected: requiredDelay paths are unsupported ({attack_path.requiredDelay}/{threat.path.requiredDelay})')
            return None

        eval_ = BotCombatOps._build_trade_sides(bot, attack_path, threat, against_player)
        if eval_ is None:
            return None
        logbook.info(
            f'GeneralTradeEval turn {bot._map.turn} paths {attack_path} vs {threat.path}'
            f' survivors {eval_.our_new_general_army}/{eval_.opponent_new_general_army}'
            f' postArmies {eval_.our_post_army}/{eval_.opponent_post_army}'
            f' econGain {eval_.economy_gain} values {eval_.current_position_value:.1f}->{eval_.post_position_value:.1f}'
            f' favorable {eval_.favorable}')
        return eval_

    @staticmethod
    def _sent_army(sourceTile: Tile, halfMove: bool) -> int:
        """Army a move sends off `sourceTile`: floor(army/2) for a half
        move (reserve ceil), army-1 for a full move (reserve 1). Matches
        GameSimulator._execute_move."""
        return sourceTile.army // 2 if halfMove else sourceTile.army - 1

    @staticmethod
    def _tick_counts(firstTurn: int, lastTurn: int) -> typing.Tuple[int, int]:
        """(cityTicks, farmTicks) landing on turns in [firstTurn..lastTurn]:
        producer increments on even turns, farm increments on %50 turns."""
        if lastTurn < firstTurn:
            return 0, 0
        return lastTurn // 2 - (firstTurn - 1) // 2, lastTurn // 50 - (firstTurn - 1) // 50

    @staticmethod
    def _project_trade_side(
            bot: EklipZBot,
            playerIdx: int,
            ownPath: Path,
            enemyPath: Path,
            ownGenTile: Tile,
            targetGenTile: Tile,
            pathValue: float,
            useCeil: bool) -> _TradeSideProjection | None:
        """
        Projects one side of a mutual general capture for the pure evaluator.

        - sent: exact for length-1 paths (source army + full/half move rule).
          For longer paths Path.value is already the NET leftover on the
          endpoint after it models the defender as `army + (length-1)//2`, so
          the arriving stack is recovered as `value + modeledEndpointDefense`
          (floor for ours, ceil for the enemy threat) - never value itself,
          never a max(0, ..) clamp: a non-positive net or derived stack means
          the path cannot capture and the candidate is rejected.
        - general_defense: the reserve when the general itself is the attack
          source (the flag stays on the tile), else its current army, plus
          real parity city ticks in [turn+1 .. turn+deadline-1] (the bonus
          for the capture turn itself lands after the trade).
        - total_army: current score plus per-tile parity growth over each
          tile's actual ownership window, minus defender armies the stack
          consumes (they die for the owner and cost the stack equally) and
          minus our non-gen tiles the enemy path captures.
        - known armies: every concretely-known non-gen tile outside both
          paths (with its parity growth) plus every path reserve: each tile
          the stack departs keeps 1 army plus growth from its departure turn
          until the pre-trade state.

        Returns None whenever the projection cannot be derived consistently -
        half moves on interior nodes, producers on the path (their parity
        growth can diverge from Path.value's (i-1)//2 increment convention),
        teammate or third-party generals on the path, swamps decaying inside
        the window. Tests: Tests/test_GeneralTradeStrategy.py
        test__adapter__two_step_projection__*.
        """
        turn = bot._map.turn
        deadline = ownPath.length
        score = bot._map.scores[playerIdx]
        player: Player = bot._map.players[playerIdx]
        teams = bot._map.teams
        source = ownPath.start.tile
        if source.army <= 1:
            logbook.info(f'GeneralTradeEval rejected: attack source {source} cannot move (army {source.army})')
            return None

        def tile_growth(tile: Tile, firstTurn: int, lastTurn: int) -> int:
            """Parity growth a tile receives while owned over
            [firstTurn..lastTurn]: producers +1 on even turns, non-deserts
            +1 on %50 turns."""
            cityTicks, farmTicks = BotCombatOps._tick_counts(firstTurn, lastTurn)
            growth = 0
            if tile.isCity or tile.isGeneral:
                growth += cityTicks
            if not tile.isDesert:
                growth += farmTicks
            return growth

        # reserves are (tile, departureStep, baseReserve): every tile our
        # stack departs ends owned by us holding its leftover plus
        # post-departure growth. The source keeps army-sent (ceil on a half
        # move); interior nodes always send full and keep 1.
        reserves: typing.List[typing.Tuple[Tile, int, int]] = []
        stackCombatLoss = 0   # defender armies the stack consumes - die for the owner and cost the stack equally
        sourceReserve = source.army - BotCombatOps._sent_army(source, ownPath.start.move_half)
        if ownPath.length == 1:
            sent = BotCombatOps._sent_army(source, ownPath.start.move_half)
            reserves.append((source, 1, sourceReserve))
        else:
            if ownPath.start.move_half:
                # Path.value's half rounding plus source growth cannot be
                # inverted back to the arriving stack exactly; only direct
                # length-1 half moves are supported.
                # Tests/test_GeneralTradeStrategy.py
                # test__adapter__multiturn_source_half_rejected
                logbook.info('GeneralTradeEval rejected: half move off a multi-turn path source cannot be projected')
                return None
            if pathValue <= 0:
                logbook.info('GeneralTradeEval rejected: path net does not take the endpoint')
                return None
            node = ownPath.start
            i = 0
            while node is not None and node is not ownPath.tail:
                tile = node.tile
                if i > 0:
                    if node.move_half:
                        logbook.info('GeneralTradeEval rejected: half move on a multi-turn path cannot be projected')
                        return None
                    if tile.isGeneral or tile.isCity:
                        # an interior general means a third-party kill
                        # mid-path; interior producers' parity growth can
                        # diverge from the (i-1)//2 increment Path.value
                        # modeled, so neither is projectable
                        logbook.info(f'GeneralTradeEval rejected: interior producer/general {tile} on path')
                        return None
                    if tile.player == playerIdx:
                        # a gathered own tile produces until it departs at
                        # turn T+i; Path.value gives non-producers no
                        # increment, so farm production here would diverge
                        if not tile.isDesert and tile_growth(tile, turn + 1, turn + i) > 0:
                            logbook.info(f'GeneralTradeEval rejected: own tile {tile} produces before its departure')
                            return None
                    elif tile.player >= 0 and teams is not None and teams[tile.player] == teams[playerIdx]:
                        logbook.info(f'GeneralTradeEval rejected: teammate tile {tile} on path cannot be projected')
                        return None
                    else:
                        # enemy/neutral defender: consumed at arrival turn
                        # T+i; it produces until then (same divergence guard)
                        if not tile.isDesert and tile_growth(tile, turn + 1, turn + i - 1) > 0:
                            logbook.info(f'GeneralTradeEval rejected: defender {tile} produces before capture')
                            return None
                        stackCombatLoss += tile.army
                reserves.append((tile, i + 1, 1 if i > 0 else sourceReserve))
                node = node.next
                i += 1
            modeledEndpointDefense = targetGenTile.army + (ownPath.length - 1) // 2
            sent = (math.ceil(pathValue) if useCeil else math.floor(pathValue)) + modeledEndpointDefense
            if sent <= 0:
                logbook.info('GeneralTradeEval rejected: derived stack is non-positive')
                return None

        # our non-gen tiles on the ENEMY path are captured and their armies
        # destroyed: they leave our total and our non-gen tile count
        lostTileArmies = 0
        tilesLostCount = 0
        enNode = enemyPath.start
        j = 0
        while enNode is not None and enNode is not enemyPath.tail:
            tile = enNode.tile
            if tile.player == playerIdx:
                if tile.isSwamp and BotCombatOps._tick_counts(turn + 1, turn + j - 1)[0] > 0:
                    logbook.info(f'GeneralTradeEval rejected: our swamp {tile} decays before the enemy captures it')
                    return None
                lostTileArmies += tile.army + tile_growth(tile, turn + 1, turn + j - 1)
                tilesLostCount += 1
            enNode = enNode.next
            j += 1

        genGrowth = tile_growth(ownGenTile, turn + 1, turn + deadline - 1)
        if ownGenTile is source:
            # the flag stays on the tile: only the reserve it leaves behind
            # defends, and the tile keeps producing on its tick turns
            general_defense = ownGenTile.army - BotCombatOps._sent_army(ownGenTile, ownPath.start.move_half) + genGrowth
        else:
            general_defense = ownGenTile.army + genGrowth

        ownPathTiles = {node.tile for node in BotCombatOps._iter_path_nodes(ownPath)}
        enemyPathTiles = {node.tile for node in BotCombatOps._iter_path_nodes(enemyPath)}

        totalGrowth = 0
        knownArmies: typing.List[int] = []
        for tile in bot._map.get_all_tiles():
            if tile.player != playerIdx or tile.isGeneral:
                continue
            if tile in ownPathTiles or tile in enemyPathTiles:
                continue  # reserves and path losses are accounted separately
            growth = tile_growth(tile, turn + 1, turn + deadline - 1)
            if tile.isSwamp and BotCombatOps._tick_counts(turn + 1, turn + deadline - 1)[0] > 0:
                logbook.info(f'GeneralTradeEval rejected: owned swamp {tile} decays inside the window')
                return None
            totalGrowth += growth
            if tile.visible or (tile.discovered and not tile.isTempFogPrediction):
                knownArmies.append(tile.army + growth)

        # the general produces like any owned tile - its growth is part of
        # the projected total even though it is accounted as defense
        totalGrowth += genGrowth

        capturedCount = 0
        for resTile, depStep, baseReserve in reserves:
            if resTile is ownGenTile:
                continue  # its reserve IS the general defense
            growth = tile_growth(resTile, turn + depStep, turn + deadline - 1)
            if resTile.isSwamp and BotCombatOps._tick_counts(turn + depStep, turn + deadline - 1)[0] > 0:
                logbook.info(f'GeneralTradeEval rejected: swamp reserve {resTile} decays inside the window')
                return None
            knownArmies.append(baseReserve + growth)
            totalGrowth += growth
            if resTile.player != playerIdx:
                capturedCount += 1

        total = score.total + totalGrowth - stackCombatLoss - lostTileArmies
        nonGenCount = score.tiles - 1 - tilesLostCount + capturedCount
        if total < 0 or nonGenCount < 0:
            # stale fog-owned predictions or over-estimated defender armies
            # produced an impossible forecast - reject, never clamp into the
            # pure model (it would rightly raise on the negative primitive)
            logbook.info(f'GeneralTradeEval rejected: inconsistent forecast (total {total}, nonGenCount {nonGenCount})')
            return None
        economy = float(player.tileCount - player.desertCount + player.cityCount * 30)
        return _TradeSideProjection(
            sent_army=sent,
            general_defense=general_defense,
            total_army=total,
            non_general_tile_count=nonGenCount,
            known_non_general_armies=tuple(knownArmies),
            economy_value=economy)

    @staticmethod
    def _iter_path_nodes(path: Path) -> typing.Iterator[PathMove]:
        """Yields every node of a Path from start to tail."""
        node = path.start
        while node is not None:
            yield node
            node = node.next

    @staticmethod
    def _build_trade_sides(bot: EklipZBot, attack_path: Path, threat: ThreatObj, against_player: int) -> GeneralTradeEvaluation | None:
        """Builds the two projected GeneralTradeSides and calls the pure
        evaluator. See _project_trade_side for the projection model; a side
        that cannot be projected consistently rejects the whole candidate."""
        us = bot._map.player_index
        ourGenTile = bot._map.generals[us]
        theirGenTile = attack_path.tail.tile

        ourProj = BotCombatOps._project_trade_side(
            bot, us, attack_path, threat.path, ourGenTile, theirGenTile,
            attack_path.value, useCeil=False)
        if ourProj is None:
            return None
        enProj = BotCombatOps._project_trade_side(
            bot, against_player, threat.path, attack_path, theirGenTile, ourGenTile,
            threat.threatValue, useCeil=True)
        if enProj is None:
            return None

        ours = GeneralTradeSide(
            total_army=ourProj.total_army,
            general_defense=ourProj.general_defense,
            sent_army=ourProj.sent_army,
            non_general_tile_count=ourProj.non_general_tile_count,
            known_non_general_armies=ourProj.known_non_general_armies,
            economy_value=ourProj.economy_value)
        opponent = GeneralTradeSide(
            total_army=enProj.total_army,
            general_defense=enProj.general_defense,
            sent_army=enProj.sent_army,
            non_general_tile_count=enProj.non_general_tile_count,
            known_non_general_armies=enProj.known_non_general_armies,
            economy_value=enProj.economy_value)

        result = _eval_general_trade_pure(ours, opponent)
        if result is None:
            logbook.info(
                f'GeneralTradeEval turn {bot._map.turn} rejected: projection'
                f' inconsistent or capture fails (ourTotal {ours.total_army}'
                f' sent {ours.sent_army} genDef {ours.general_defense};'
                f' enTotal {opponent.total_army} sent {opponent.sent_army}'
                f' genDef {opponent.general_defense})')
        return result

    @staticmethod
    def get_kill_race_chance(bot: EklipZBot, generalHuntPath: Path, enGenProbabilityCutoff: float = 0.4, turnsToDeath: int | None = None, cutoffKillArmy: int = 0, againstPlayer: int | None = None, threat: ThreatObj | None = None) -> float:
        if generalHuntPath is None:
            return 0.0

        if againstPlayer is None:
            againstPlayer = bot.targetPlayer

        toReveal = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=0, player=againstPlayer, cutoffEmergenceRatio=enGenProbabilityCutoff, includeCities=False, requirePredictedFogTeamTile=True)
        if not toReveal:
            return 0.0
        for t in toReveal:
            BotRendering.mark_tile(bot, t, alpha=50)

        isOnlyOneSpot = toReveal[0].isGeneral

        # Tests/test_GeneralTradeStrategy.py: a VALID same-turn mutual
        # capture on both known generals is evaluated as a trade, using the
        # REAL capture turn (threat.turns+1, no priority padding) instead of
        # the legacy deadline - we may WANT the trade even when losing.
        bilateralTrade = (
            threat is not None and threat.threatType == ThreatType.Kill
            and generalHuntPath.tail.tile.isGeneral
            and generalHuntPath.tail.tile.player == againstPlayer
            and threat.threatPlayer == againstPlayer
            and bot._map.generals[bot._map.player_index] is not None
            and threat.path.tail.tile is bot._map.generals[bot._map.player_index])

        if turnsToDeath is not None and not bilateralTrade and bot.opponent_tracker.winning_on_economy(againstPlayer=againstPlayer):
            # we don't want a general trade.
            turnsToDeath -= 1

        if isOnlyOneSpot:
            if turnsToDeath is None:
                return 1.0
            if bilateralTrade:
                realCapture = threat.turns + 1
                arrival = generalHuntPath.length + generalHuntPath.requiredDelay
                if arrival < realCapture:
                    logbook.info(f'We win the race outright, {arrival}t vs real capture {realCapture}t')
                    return 1.0
                if arrival == realCapture:
                    tradeEval = BotCombatOps.evaluate_general_trade(bot, generalHuntPath, threat, againstPlayer)
                    if tradeEval is not None and tradeEval.favorable:
                        logbook.info(f'We WIN the general trade {tradeEval.our_post_army}v{tradeEval.opponent_post_army} econGain {tradeEval.economy_gain}')
                        return 1.0
                    logbook.info('Mutual general capture evaluated UNFAVORABLE - not a proactive trade')
                    return 0.0
                logbook.info(f'We lose the race, {arrival}t vs real capture {realCapture}t')
                return 0.0
            if generalHuntPath.length < turnsToDeath:
                logbook.info(f'We win the race, {generalHuntPath.length}t vs turnsToDeath {turnsToDeath}t')
                return 1.0

            logbook.info(f'We lose the race, {generalHuntPath.length}t vs turnsToDeath {turnsToDeath}t')
            return 0.0

        revealedCount, maxKillTurns, minKillTurns, avgKillTurns, rawKillDistByTileMatrix, bestRevealedPath = WatchmanRouteUtils.get_revealed_count_and_max_kill_turns_and_positive_path(bot._map, generalHuntPath, toReveal, cutoffKillArmy=cutoffKillArmy)

        if bestRevealedPath is None:
            killChance = 0.0
            bot.info(f'KillRaceProb {killChance:.2f} - NO rev {revealedCount} {generalHuntPath} -- min{minKillTurns} max{maxKillTurns} avg{avgKillTurns:.1f}')
            return killChance

        killChance = revealedCount / len(toReveal)
        if turnsToDeath is None:
            bot.info(f'KillRaceProb {killChance:.2f} - {bestRevealedPath.length}t ({generalHuntPath.length}t) revealed {revealedCount}/{len(toReveal)}, kill min{minKillTurns} max{maxKillTurns} avg{avgKillTurns:.1f}')
            return killChance

        sumKill = 0.0
        sumTotal = 0.0
        reachedCount = 0
        tooFarToKillTiles = []
        for tile in toReveal:
            emgVal = 1 + bot.armyTracker.get_tile_emergence_for_player(tile, againstPlayer)
            sumTotal += emgVal
            killDist = rawKillDistByTileMatrix.raw[tile.tile_index]
            if killDist < turnsToDeath:
                sumKill += emgVal
                reachedCount += 1
            else:
                tooFarToKillTiles.append(tile)
                logbook.info(f'{tile} too far to kill {killDist}/{turnsToDeath}, wed lose! :(')

        if sumTotal == 0.0:
            bot.info(f'SUM TOTAL WAS ZERO? THIS SHOULD NEVER HAPPEN')
            return 0.0

        killInTurnsChance = sumKill / sumTotal
        bot.info(f'KillRaceProb {killInTurnsChance:.2f} ({killChance:.2f}) - {bestRevealedPath.length}t ({generalHuntPath.length}t) reached {reachedCount} rev {revealedCount}/{len(toReveal)}, kill min{minKillTurns} max{maxKillTurns} avg{avgKillTurns:.1f}. death in {turnsToDeath}t')
        if tooFarToKillTiles:
            bot.info(f' too far tiles {" | ".join([str(t) for t in tooFarToKillTiles])}')

        return killInTurnsChance

    # @staticmethod
    # def get_army_scrim_paths(
    #         bot: EklipZBot,
    #         friendlyArmyTile: Tile,
    #         enemyArmyTile: Tile,
    #         enemyCannotMoveAway: bool = True,
    #         friendlyHasKillThreat: bool | None = None
    # ) -> typing.Tuple[Path | None, Path | None, ArmySimResult]:
    #     """
    #     Returns None for the path WHEN THE FIRST MOVE THE ENGINE WANTS TO MAKE INCLUDES A NO-OP.
    #     NOTE, These paths should not be executed as paths, they may contain removed-no-ops.

    #     @param friendlyArmyTile:
    #     @param enemyArmyTile:
    #     @param enemyCannotMoveAway:
    #     @param friendlyHasKillThreat: whether friendly tile is a kill threat against enemy or not. If not provided, will be calculated via a_star
    #     @return:
    #     """
    #     result = BotCombatOps.get_army_scrim_result(bot, friendlyArmyTile, enemyArmyTile, enemyCannotMoveAway=enemyCannotMoveAway, friendlyHasKillThreat=friendlyHasKillThreat)

    #     if result.best_result_state.captured_by_enemy:
    #         bot.viewInfo.add_info_line(f'scrim thinks enemy kills us :/ {str(result.expected_best_moves)}')
    #         return None, None, result

    #     if result.best_result_state.captures_enemy:
    #         bot.viewInfo.add_info_line(f'scrim thinks we kill!? {str(result.expected_best_moves)} TODO implement race checks')
    #         return None, None, result

    #     if len(result.expected_best_moves) == 0:
    #         bot.viewInfo.add_info_line(f'scrim returned no moves..? {str(result.expected_best_moves)}')
    #         return None, None, result

    #     friendlyPath, enemyPath = BotCombatOps.extract_engine_result_paths_and_render_sim_moves(bot, result)

    #     return friendlyPath, enemyPath, result

    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
    # share the legacy attack-cycle timing formula with hidden-general stealth gathers.
    @staticmethod
    def get_all_in_hit_general_turns(bot: EklipZBot) -> int:
        """Return the existing all-in attack-cycle target timing."""
        hit_general_in_turns = (
            bot.all_in_army_advantage_cycle
            - bot.all_in_army_advantage_counter % bot.all_in_army_advantage_cycle
            - 5)
        if bot.is_all_in_army_advantage:
            hit_general_in_turns = hit_general_in_turns % 25 + 5
        return hit_general_in_turns

    # Tests/test_AllIn.py::AllInTests.test_should_stealth_flank_all_in_when_enemy_general_unknown:
    # preserve a committed stealth route while clearing pending gathers after an all-in reset.
    @staticmethod
    def _clear_uncommitted_stealth_all_in_state(bot: EklipZBot) -> None:
        """Clear only uncommitted stealth gather state."""
        state = bot.stealth_all_in
        if state is not None and state.committed_route is None:
            bot.stealth_all_in = None
            bot.curPath = None
            bot.curPathPrio = -1

    # Tests/test_AllIn.py::test_should_keep_timed_all_in_over_far_gathers
    @staticmethod
    def _get_all_in_attack_route_skips(bot: EklipZBot, targetTiles: typing.Iterable[Tile]) -> typing.Set[Tile]:
        """
        Skip set for all-in / cyclic attack gathers that keeps the committed attack on the
        safe avenue into enemy land and off suicidal shortcuts:

        - Undiscovered predicted cities are probably mountains, and are never worth
          blindly transiting unless the game mode is a known wallbreak variant
          (walled / low-cost cities). Same rule BotStealthAllIn uses for WRP routes.
        - Non-friendly tiles adjacent to our land that are NOT on enemy_attack_path are
          impassable: the attack may only enter enemy land along the avenue the enemy
          themselves threaten through, keeping the attack stack between our general and
          the flank route the whole way up. Without this, the PCST solve happily walks
          the mass up the visible strip, abandoning the fog-flank guard and letting any
          counter-army out of the pocket hit our exposed general.

        Targets are never skipped — a gather may still root on an undiscovered-city or
        border tile (revealing it by adjacency), it just cannot transit through one.
        """
        targetIdx = {t.tile_index for t in targetTiles}
        skips: typing.Set[Tile] = set()
        if not bot._map.is_walled_city_game and not bot._map.is_low_cost_city_game:
            for tile in bot._map.get_all_tiles():
                if tile.isCity and not tile.discovered and tile.tile_index not in targetIdx:
                    skips.add(tile)
        if bot.enemy_attack_path is not None:
            pathSet = bot.enemy_attack_path.tileSet
            for tile in bot._map.get_all_tiles():
                if tile.tile_index in targetIdx or tile in pathSet or tile.isMountain:
                    continue
                if bot._map.is_tile_friendly(tile) or not (bot._map.is_tile_enemy(tile) or not tile.discovered):
                    continue
                for adj in tile.adjacents:
                    if bot._map.is_tile_friendly(adj):
                        skips.add(tile)
                        break
        return skips

    @staticmethod
    def get_all_in_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        if not BotStateQueries.is_all_in(bot):
            return None
        # Tests/test_AllIn.py::test_should_not_idle_during_projected_loss_all_in_with_uncertain_enemy_general
        # The projected-loss flag must NOT suppress the generic all-in gather: the
        # specialized projected-loss gather already runs earlier (bot_ek0x45 ~1540)
        # and this call is the correct FALLBACK when that gather skips or fails —
        # the old unconditional early-return here is what produced the t134-149
        # idle turns in the live TtVz86M3i repro.

        mode = 'GATH' if bot.is_all_in_army_advantage else 'PCST'
        hitGeneralInTurns = BotCombatOps.get_all_in_hit_general_turns(bot)
        flankAllInMove = BotCombatOps.try_find_flank_all_in(bot, hitGeneralInTurns)

        if flankAllInMove:
            bot.all_in_army_advantage_counter += 1
            return flankAllInMove

        teams = bot._map.team_ids_by_player_index
        targets = [t for t in bot.target_player_gather_targets if teams[bot.targetPlayer] == teams[t.player] and not t.visible]

        if not bot.is_all_in_losing and bot.enemy_attack_path:
            targets.extend([t for t in bot.enemy_attack_path.tileSet if teams[bot.targetPlayer] == teams[t.player] and not t.visible])


        andTargs = ''

        if not bot.targetPlayerExpectedGeneralLocation.isGeneral:
            andTargs = f' (and undisc)'
            emergenceTiles = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=5, cutoffEmergenceRatio=0.6)[0:3]
            targets.extend(emergenceTiles[0:5])

        if (bot.is_all_in_army_advantage or bot.all_in_city_behind) and not BotStateQueries.is_still_ffa_and_non_dominant(bot):
            andTargs = ' (and cities)'
            if bot.all_in_city_behind or bot._map.remainingPlayers == 2:
                targets.extend(bot.targetPlayerObj.cities)

        # Tests/test_AllIn.py::test_should_keep_timed_all_in_over_far_gathers
        # While the cyclic winning gather is viable, this solve is a launch
        # DECISION, not an econ gather. Given the full cycle-deadline budget
        # (~26-31t), the PCST solver happily routes the committed trunk ~25 turns
        # through friendly land (retracing the approach corridor and down a far
        # strip) collecting ~40 of crumbs, instead of diving the ~12-turn
        # enemy-land route to the general: every friendly hop adds prize while
        # enemy hops cost only 0.1x army, so a bloodless detour always beats a
        # direct attack. That is exactly how the repro mass retreated home off
        # 22,11 instead of pushing 22,10 -> 23,10 -> ... -> 20,2. Cap the launch
        # budget near the trunk's real dive distance so a committed plan takes
        # the direct route; the cyclic gather keeps its full window for the
        # actual massing work.
        # Tests/test_AllIn.py::test_should_not_pull_forward_army_back_for_all_in_gather
        # Same failure in a winning army-advantage all-in that was NOT cyclic
        # viable (econ-behind): live Y9S75moK8 t432 asked ~17t and committed a
        # 66t gather that pulled the 81-stack at 23,9 twenty turns back out of
        # enemy land while it sat 3-4 moves from the predicted-general cluster.
        # The same dive-distance cap applies to any non-losing all-in launch:
        # a losing all-in still needs maximum gathered mass, but a winning one
        # only needs the shortest direct route.
        effectiveGatherTurns = hitGeneralInTurns
        if (BotStateQueries.is_cyclic_winning_gather_viable(bot)
                or bot.is_all_in_army_advantage
                or bot.all_in_city_behind) and len(targets) > 0:
            launchStackTile = max(bot.player.tiles, key=lambda t: t.army, default=None)
            if launchStackTile is not None:
                diveDists = [
                    dist for dist in (
                        bot._map.get_distance_between_or_none(launchStackTile, t)
                        for t in targets)
                    if dist is not None]
                if len(diveDists) > 0:
                    effectiveGatherTurns = min(hitGeneralInTurns, min(diveDists) + 5)

        msg = f'allin g AT tg gen{andTargs}, in {hitGeneralInTurns}t (gath {effectiveGatherTurns}t), {str([str(t) for t in targets])}'

        with bot.perf_timer.begin_move_event(f'{mode} {msg}. self.all_in_army_advantage_cycle {bot.all_in_army_advantage_cycle}, self.all_in_army_advantage_counter {bot.all_in_army_advantage_counter}'):
            gathNeg = defenseCriticalTileSet.copy()
            citiesToHalf = set()
            if bot.is_all_in_army_advantage:
                for contestedCity in bot.cityAnalyzer.owned_contested_cities:
                    if contestedCity.army > bot.targetPlayerObj.standingArmy:
                        citiesToHalf.add(contestedCity)
                    else:
                        gathNeg.add(contestedCity)

            if bot.is_winning_gather_cyclic or bot.is_all_in_army_advantage:
                gathNeg.update(bot.defensive_spanning_tree)
                gathNeg.update(l.tile for l in bot.best_defense_leaves)

            bot.viewInfo.add_targeted_tiles_with_legend(targets, 'ALLIN TARGS', TargetStyle.GRAY)

            # Tests/test_AllIn.py::test_should_not_pull_forward_army_back_for_all_in_gather
            # In a winning army-advantage all-in the PCST solve may return plans
            # far longer than the attack window (live Y9S75moK8 t432 asked ~17t
            # and committed a 66t tree), and its max-value trunk happily walks
            # the deepest forward stack BACKWARD through friendly land to absorb
            # crumbs — pulling the 81 at 23,9 twenty turns out of enemy land
            # while it sat 3 moves from the target cluster. When a stack can
            # already reach a target inside the attack deadline with enough army
            # to beat the estimated defense, that is a real attack NOW — commit
            # it as curPath and skip the gather. Cyclic-viable games keep their
            # own timed launch mechanism, losing all-ins still need maximum
            # gathered mass, and FFA-nondom keeps its more careful targeting.
            divePath: Path | None = None
            if (bot.is_all_in_army_advantage or bot.all_in_city_behind) \
                    and not bot.is_all_in_losing \
                    and not BotStateQueries.is_cyclic_winning_gather_viable(bot) \
                    and not BotStateQueries.is_still_ffa_and_non_dominant(bot) \
                    and len(targets) > 0:
                # The bar is each goal's own garrison, not the enemy's whole fog
                # army: a short dive arrives before the enemy can move distant
                # army to the target, so beating the army AT the goal is what
                # decides the fight. Including global fogDefense (~137 in
                # Y9S75moK8) blocks every direct attack forever and leaves the
                # 60t+ retreat gather as the only option. Per-goal requirements
                # also keep follow-up dives firing: after the predicted-general
                # tile falls, a shrunken stack can still dive a nearby enemy
                # city instead of stalling deep in enemy land (t431 variant).
                genArmy = bot.targetPlayerExpectedGeneralLocation.army \
                    if bot.targetPlayerExpectedGeneralLocation is not None \
                    and bot.targetPlayerExpectedGeneralLocation.isGeneral \
                    else 70
                # Only real value targets qualify as dive goals: enemy cities
                # need their garrison beaten, predicted/emergent general tiles
                # need the estimated gen army. Plain fog tiles would let any
                # big stack satisfy genArmy on an adjacent tile and thrash
                # between meaningless goals instead of taking the city cluster.
                diveGoals: dict[Tile, tuple[int, int, float]] = {
                    t: (0, t.army + 1, 0.0)
                    for t in targets
                    if t.isCity}
                genDiveTargets = {t for t in targets if t.isGeneral}
                if bot.targetPlayerExpectedGeneralLocation is not None:
                    genDiveTargets.add(bot.targetPlayerExpectedGeneralLocation)
                for t in genDiveTargets:
                    diveGoals[t] = (0, genArmy, 0.0)
                diveRequiredArmy = genArmy
                divePath = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    diveGoals,
                    diveRequiredArmy,
                    0.1,
                    hitGeneralInTurns,
                    negativeTiles=gathNeg,
                    searchingPlayer=bot.general.player,
                    dontEvacCities=False,
                    additionalIncrement=0,
                    preferCapture=True,
                    noLog=True)
                if divePath is not None and (
                        divePath.get_first_move() is None
                        or divePath.start.tile.isGeneral):
                    # never evac our own general to launch a winning-all-in dive
                    # (and guard degenerate single-tile results)
                    bot.info(f'ALLIN DIVE rejected: {divePath}')
                    divePath = None
                else:
                    bot.info(f'ALLIN DIVE eval req {diveRequiredArmy} (gen {genArmy}) in {hitGeneralInTurns}t: {divePath}')

            gathCapPlan: GatherCapturePlan | None = None
            move: Move | None = None
            if divePath is not None:
                bot.curPath = divePath
                move = Move(divePath.start.tile, divePath.start.next.tile)
                bot.info(f'{mode} ALLIN DIVE {divePath} reqArmy {diveRequiredArmy}')
            else:
                # if mode == 'PCST':
                gathCapPlan = Gather.gather_approximate_turns_to_tiles(
                    bot._map,
                    rootTiles=targets,
                    approximateTargetTurns=effectiveGatherTurns,
                    asPlayer=bot.general.player,
                    gatherMatrix=None,
                    captureMatrix=None,
                    negativeTiles=gathNeg,
                    skipTiles=BotCombatOps._get_all_in_attack_route_skips(bot, targets),
                    prioritizeCaptureHighArmyTiles=bot.is_all_in_army_advantage,
                    useTrueValueGathered=not bot.is_all_in_army_advantage,
                    includeGatherPriorityAsEconValues=True,
                    includeCapturePriorityAsEconValues=True,
                    tilesToHalf=citiesToHalf,
                    timeLimit=min(0.05, BotTimings.get_remaining_move_time(bot)),
                    logDebug=False,
                    viewInfo=bot.viewInfo if bot.info_render_gather_values else None)
                # else:
                #     gathCapPlan = Gather.
                if gathCapPlan is None:
                    # Tests/test_FFA.py::FFATests.test_should_nonstop_all_in_weaker_player_when_three_left
                    # a forced FFA endgame all-in must not run the cessation block at all: a failed
                    # gather returns None so the caller falls through to the forward fallback while
                    # every forced policy flag stays latched.
                    if BM.BotFfaEndgame.is_forced_all_in(bot):
                        return None
                    # Tests/test_AllIn.py::AllInTests.test_should_stop_allinning_and_city_after_failed_attack:
                    if (bot.is_all_in_losing or bot.is_all_in_army_advantage or bot.all_in_city_behind):
                        # If the known-general army-advantage all-in cannot produce a gather plan anymore, stop treating
                        # the attack as viable so normal defensive/expansion fallback logic can run instead of looping no-plan gathers.
                        bot.info(
                            f'Ceasing army-advantage all-in after failed PCST gather. '
                            f'is_all_in_losing {bot.is_all_in_losing}, '
                            f'is_all_in_army_advantage {bot.is_all_in_army_advantage}, '
                            f'all_in_city_behind {bot.all_in_city_behind}, targets {str([str(t) for t in targets])}'
                        )
                        bot.is_all_in_losing = False
                        bot.all_in_losing_counter = 0
                        bot.is_all_in_army_advantage = False
                        bot.all_in_army_advantage_counter = 0
                        bot.all_in_city_behind = False
                        # Tests/test_AllIn.py::AllInTests.test_should_stop_allinning_and_city_after_failed_attack__long:
                        # prevent the projected-loss latch from re-enabling a ceased PCST all-in.
                        bot.win_condition_analyzer.projected_loss_all_in_active = False
                        bot.win_condition_analyzer.projected_loss_all_in_target = None
                        BotCombatOps._clear_uncommitted_stealth_all_in_state(bot)
                    return None

                # Tests/test_AllIn.py::test_should_keep_timed_all_in_over_far_gathers
                # This gather doubles as a shortcut attack launch: it fires as soon
                # as ANY solve succeeds, which is how the live FFA repro committed a
                # ~80-army attack over the cyclic winning gather's ~150-200-army
                # timed plan — a plan that ALSO gathered the far friendly stacks the
                # shortcut's short-ETA window could not reach. While that cyclic
                # plan is viable, defer until the launched plan is kill-sufficient
                # AND the mass is actually consolidated: gathered_army measures only
                # what THIS plan delivers inside its ETA window, and it stalls low
                # (~75-80) once the cyclic gather consolidates the stack far from
                # these pocket targets — so a pure-plan bar both fires too early
                # (~100 > genArmy+60) and can deadlock later. The largest friendly
                # stack tracks real massed army: when the timed gather finishes
                # absorbing the far stacks, the trunk clears the same defense bar
                # and the launch fires with ~140+ instead of ~100.
                genArmy = bot.targetPlayerExpectedGeneralLocation.army \
                    if bot.targetPlayerExpectedGeneralLocation is not None \
                    and bot.targetPlayerExpectedGeneralLocation.isGeneral \
                    else 70
                fogDefense = bot.opponent_tracker.get_approximate_fog_army_risk(
                    bot.targetPlayer, cityLimit=None, inTurns=0)
                predictedDefense = fogDefense + genArmy
                deferBelow = min(140, int(predictedDefense * 1.5))
                largestStack = max((t.army for t in bot.player.tiles), default=0)
                if BotStateQueries.is_cyclic_winning_gather_viable(bot) \
                        and (gathCapPlan.gathered_army <= deferBelow
                             or largestStack <= deferBelow):
                    bot.info(
                        f'DEFER all-in attack: cyclic winning gather viable '
                        f'(gath {gathCapPlan.gathered_army}, stack {largestStack} '
                        f'<= {deferBelow} = min(140, (fog {fogDefense} + gen {genArmy}) * 1.5)), keep timed gather')
                    return None

                move = gathCapPlan.get_first_move()
                bot.curPath = gathCapPlan
                bot.info(f'{mode} ALL IN appx {hitGeneralInTurns}t: {gathCapPlan}')

        if move is not None:
            bot.info(msg)
            if hitGeneralInTurns > 15 and not bot.is_winning_gather_cyclic and not bot.is_all_in_army_advantage:
                BotComms.send_teammate_communication(bot, f'All in here, hit in {hitGeneralInTurns} moves', detectionKey='allInAtGenTargets', cooldown=10)

            for target in targets:
                BotComms.send_teammate_tile_ping(bot, target, cooldown=25, cooldownKey=f'allIn{str(target)}')

            bot.all_in_army_advantage_counter += 1
            bot.gatherNodes = gathCapPlan.root_nodes if gathCapPlan is not None else None
            return move

        return None

    # @staticmethod
    # def get_army_scrim_result(
    #         bot: EklipZBot,
    #         friendlyArmyTile: Tile,
    #         enemyArmyTile: Tile,
    #         enemyCannotMoveAway: bool = False,
    #         enemyHasKillThreat: bool | None = None,
    #         friendlyHasKillThreat: bool | None = None,
    #         friendlyPrecomputePaths: typing.List[Move | None] | None = None
    # ) -> ArmySimResult:
    #     frArmies = [BotStateQueries.get_army_at(bot, friendlyArmyTile)]
    #     enArmies = [BotStateQueries.get_army_at(bot, enemyArmyTile)]

    #     if bot.engine_use_mcts and bot.engine_force_multi_tile_mcts:
    #         # frTiles = bot.find_large_tiles_near(
    #         #     fromTiles=[friendlyArmyTile, enemyArmyTile],
    #         #     distance=bot.engine_army_nearby_tiles_range,
    #         #     forPlayer=bot.general.player,
    #         #     allowGeneral=True,
    #         #     limit=bot.engine_mcts_scrim_armies_per_player_limit,
    #         #     minArmy=6,
    #         # )
    #         frTiles = []
    #         # enTiles = bot.find_large_tiles_near(
    #         #     fromTiles=[friendlyArmyTile, enemyArmyTile],
    #         #     distance=bot.engine_army_nearby_tiles_range,
    #         #     forPlayer=enemyArmyTile.player,
    #         #     allowGeneral=True,
    #         #     limit=bot.engine_mcts_scrim_armies_per_player_limit - 1,
    #         #     minArmy=6,
    #         # )
    #         enTiles = []

    #         for frTile in frTiles:
    #             if frTile != friendlyArmyTile:
    #                 frArmies.append(BotStateQueries.get_army_at(bot, frTile))
    #                 bot.viewInfo.add_targeted_tile(frTile, TargetStyle.TEAL)

    #         for enTile in enTiles:
    #             if enTile != enemyArmyTile:
    #                 enArmies.append(BotStateQueries.get_army_at(bot, enTile))
    #                 bot.viewInfo.add_targeted_tile(enTile, TargetStyle.PURPLE)

    #         lastMove: Move | None = bot.armyTracker.lastMove
    #         if bot.engine_always_include_last_move_tile_in_scrims and lastMove is not None:
    #             if lastMove.dest.player == bot.general.player and lastMove.dest.army > 1:
    #                 lastMoveArmy = BotStateQueries.get_army_at(bot, lastMove.dest)
    #                 if lastMoveArmy not in frArmies:
    #                     frArmies.append(lastMoveArmy)

    #     result = BotCombatOps.get_armies_scrim_result(
    #         bot,
    #         friendlyArmies=frArmies,
    #         enemyArmies=enArmies,
    #         enemyCannotMoveAway=enemyCannotMoveAway,
    #         enemyHasKillThreat=enemyHasKillThreat,
    #         friendlyHasKillThreat=friendlyHasKillThreat,
    #         friendlyPrecomputePaths=friendlyPrecomputePaths,
    #     )
    #     return result

    # @staticmethod
    # def get_armies_scrim_result(
    #         bot: EklipZBot,
    #         friendlyArmies: typing.List[Army],
    #         enemyArmies: typing.List[Army],
    #         enemyCannotMoveAway: bool = False,
    #         enemyHasKillThreat: bool | None = None,
    #         friendlyHasKillThreat: bool | None = None,
    #         time_limit: float = 0.05,
    #         friendlyPrecomputePaths: typing.List[Move | None] | None = None
    # ) -> ArmySimResult:
    #     if len(friendlyArmies) == 0 or len(enemyArmies) == 0:
    #         return ArmySimResult()

    #     result = BotCombatOps.get_scrim_cached(bot, friendlyArmies, enemyArmies)
    #     if result is not None:
    #         bot.info(
    #             f'  ScC {"+".join([str(a.tile) for a in friendlyArmies])}@{"+".join([str(a.tile) for a in enemyArmies])}: {str(result)} {repr(result.expected_best_moves)}')
    #         return result

    #     if friendlyHasKillThreat is None:
    #         friendlyHasKillThreat = False
    #         for frArmy in friendlyArmies:
    #             friendlyArmyTile = frArmy.tile
    #             targets = set()
    #             targets.add(bot.targetPlayerExpectedGeneralLocation)
    #             path = SearchUtils.a_star_kill(
    #                 bot._map,
    #                 [friendlyArmyTile],
    #                 targets,
    #                 0.03,
    #                 BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation) // 3,
    #                 # self.general_safe_func_set,
    #                 requireExtraArmy=5 if bot.targetPlayerExpectedGeneralLocation.isGeneral else 20,
    #                 negativeTiles=set([a.tile for a in enemyArmies]))
    #             if path is not None:
    #                 friendlyHasKillThreat = True

    #     if enemyHasKillThreat is None:
    #         enemyHasKillThreat = False
    #         for enArmy in enemyArmies:
    #             for path in enArmy.expectedPaths:
    #                 if path is not None and path.tail.tile.isGeneral and bot._map.is_tile_friendly(path.tail.tile):
    #                     if path.calculate_value(enArmy.player, teams=bot._map.team_ids_by_player_index, negativeTiles=set([a.tile for a in friendlyArmies])) > 0:
    #                         enemyHasKillThreat = True

    #     if len(enemyArmies) == 0:
    #         enemyArmies = [bot.get_army_at(bot._map.players[bot.targetPlayer].tiles[0])]

    #     engine: ArmyEngine = ArmyEngine(bot._map, friendlyArmies, enemyArmies, bot.board_analysis, timeCap=0.05, mctsRunner=bot.mcts_engine)
    #     engine.eval_params = bot.mcts_engine.eval_params
    #     engine.allow_enemy_no_op = bot.engine_allow_enemy_no_op
    #     engine.honor_mcts_expected_score = bot.engine_honor_mcts_expected_score
    #     engine.honor_mcts_expanded_expected_score = bot.engine_honor_mcts_expanded_expected_score
    #     if bot.engine_include_path_pre_expansion:
    #         engine.forced_pre_expansions = []
    #         for enArmy in enemyArmies:
    #             altPaths = ArmyTracker.get_army_expected_path(bot._map, enArmy, bot.general, bot.armyTracker.player_targets)
    #             for enPath in enArmy.expectedPaths:
    #                 if enPath is not None:
    #                     engine.forced_pre_expansions.append(enPath.get_subsegment(bot.engine_path_pre_expansion_cutoff_length).convert_to_move_list())
    #                 matchAlt = None
    #                 for altPath in list(altPaths):
    #                     if altPath is None or altPath.tail.tile == enPath.tail.tile:
    #                         altPaths.remove(altPath)
    #             for altPath in altPaths:
    #                 engine.forced_pre_expansions.append(altPath.get_subsegment(bot.engine_path_pre_expansion_cutoff_length).convert_to_move_list())
    #         for frArmy in friendlyArmies:
    #             for frPath in frArmy.expectedPaths:
    #                 if frPath is not None:
    #                     engine.forced_pre_expansions.append(frPath.get_subsegment(bot.engine_path_pre_expansion_cutoff_length).convert_to_move_list())
    #         if friendlyPrecomputePaths is not None:
    #             engine.forced_pre_expansions.extend([p[0:bot.engine_path_pre_expansion_cutoff_length] for p in friendlyPrecomputePaths])

    #     depth = 4
    #     enemyArmy = enemyArmies[0]
    #     if enemyCannotMoveAway and bot.engine_allow_force_incoming_armies_towards:
    #         depth = 6
    #         if len(enemyArmy.expectedPaths) > 0:
    #             engine.force_enemy_towards = SearchUtils.build_distance_map_matrix(bot._map, [enemyArmy.expectedPaths[0].tail.tile])
    #             logbook.info(f'forcing enemy scrim moves towards {str(enemyArmy.expectedPaths[0].tail.tile)}')
    #         else:
    #             engine.force_enemy_towards_or_parallel_to = SearchUtils.build_distance_map_matrix(bot._map, [bot.general])
    #             logbook.info(f'forcing enemy scrim moves towards our general')

    #         engine.allow_enemy_no_op = False

    #     if DebugHelper.IS_DEBUGGING:
    #         engine.time_limit = 1000
    #         engine.iteration_limit = 1000
    #     else:
    #         engine.time_limit = time_limit
    #         depthInMove = bot.perf_timer.get_elapsed_since_update(bot._map.turn)
    #         if depthInMove > 0.15:
    #             engine.time_limit = 0.06
    #         if depthInMove > 0.25:
    #             engine.time_limit = 0.04
    #         if depthInMove > 0.3:
    #             engine.time_limit = 0.02

    #     engine.friendly_has_kill_threat = friendlyHasKillThreat
    #     engine.enemy_has_kill_threat = enemyHasKillThreat and not BotDefense.should_abandon_king_defense(bot)
    #     if bot.disable_engine:
    #         depth = 0
    #         engine.time_limit = 0.00001

    #     result = engine.scan(depth, noThrow=True, mcts=bot.engine_use_mcts)
    #     bot.info(f' Scr {"+".join([str(a.tile) for a in friendlyArmies])}@{"+".join([str(a.tile) for a in enemyArmies])}: {str(result)} {repr(result.expected_best_moves)}')
    #     scrimCacheKey = BotCombatOps.get_scrim_cache_key(bot, friendlyArmies, enemyArmies)
    #     bot.cached_scrims[scrimCacheKey] = result
    #     if bot.disable_engine:
    #         result.net_economy_differential = -50.0
    #         result.best_result_state.tile_differential = -50
    #     return result

    @staticmethod
    def extend_interspersed_path_moves(bot: EklipZBot, paths: typing.List[Path], move: Move | None):
        if move is not None:
            if move.dest is None:
                raise AssertionError()

            curPath: Path | None = None
            for p in paths:
                if p.tail is not None and p.tail.tile == move.source:
                    curPath = p
                    break

            if curPath is None:
                curPath = Path()
                curPath.add_next(move.source)
                paths.append(curPath)
            curPath.add_next(move.dest, move.move_half)

    @staticmethod
    def extract_engine_result_paths_and_render_sim_moves(bot: EklipZBot, result: ArmySimResult) -> typing.Tuple[Path | None, Path | None]:
        friendlyPaths: typing.List[Path] = []
        enemyPaths: typing.List[Path] = []

        for friendlyMove, enemyMove in result.expected_best_moves:
            BotCombatOps.extend_interspersed_path_moves(bot, friendlyPaths, friendlyMove)
            BotCombatOps.extend_interspersed_path_moves(bot, enemyPaths, enemyMove)

        friendlyPath: Path | None = None
        enemyPath: Path | None = None
        i = 0
        for path in friendlyPaths:
            if result.expected_best_moves[0][0] is not None and path.start.tile == result.expected_best_moves[0][0].source:
                friendlyPath = path
            else:
                bot.viewInfo.color_path(PathColorer(path, 15, max(0, 255 - 40 * i), 105, max(50, 160 - 20 * i)))
            i += 1
        i = 0
        for path in enemyPaths:
            if result.expected_best_moves[0][1] is not None and path.start.tile == result.expected_best_moves[0][1].source:
                enemyPath = path
            else:
                bot.viewInfo.color_path(PathColorer(path, 105, 0, max(0, 255 - 40 * i), max(50, 160 - 20 * i)))
            i += 1

        if friendlyPath is None or friendlyPath.length == 0:
            friendlyPath = None
        else:
            bot.viewInfo.color_path(PathColorer(friendlyPath, 40, 255, 165, 255))

        if enemyPath is None or enemyPath.length == 0:
            enemyPath = None
        else:
            bot.viewInfo.color_path(PathColorer(enemyPath, 175, 0, 255, 255))

        if len(result.expected_best_moves) > 0:
            if result.expected_best_moves[0][0] is None:
                friendlyPath = None
            if result.expected_best_moves[0][1] is None:
                enemyPath = None

        return friendlyPath, enemyPath

    # @staticmethod
    # def try_find_counter_army_scrim_path_killpath(
    #         bot: EklipZBot,
    #         threatPath: Path,
    #         allowGeneral: bool,
    #         forceEnemyTowardsGeneral: bool = False
    # ) -> Path | None:
    #     path, simResult = BotCombatOps.try_find_counter_army_scrim_path_kill(bot, threatPath, allowGeneral=allowGeneral, forceEnemyTowardsGeneral=forceEnemyTowardsGeneral)
    #     return path

    # @staticmethod
    # def try_find_counter_army_scrim_path_kill(
    #         bot: EklipZBot,
    #         threatPath: Path,
    #         allowGeneral: bool,
    #         forceEnemyTowardsGeneral: bool = False
    # ) -> typing.Tuple[Path | None, ArmySimResult | None]:
    #     if threatPath.start.tile.army < 4:
    #         logbook.info('fuck off, dont try to scrim against tiny tiles idiot')
    #         return None, None
    #     friendlyPath, simResult = BotCombatOps.try_find_counter_army_scrim_path(bot, threatPath, allowGeneral, forceEnemyTowardsGeneral=forceEnemyTowardsGeneral)
    #     if simResult is not None and friendlyPath is not None:
    #         armiesIntercept = simResult.best_result_state.kills_all_enemy_armies
    #         if not armiesIntercept:
    #             sourceThreatDist = bot._map.euclidDist(friendlyPath.start.tile.x, friendlyPath.start.tile.y, threatPath.start.tile.x, threatPath.start.tile.y)
    #             destThreatDist = bot._map.euclidDist(friendlyPath.start.next.tile.x, friendlyPath.start.next.tile.y, threatPath.start.tile.x, threatPath.start.tile.y)
    #             if destThreatDist < sourceThreatDist:
    #                 armiesIntercept = True

    #         if friendlyPath is not None and armiesIntercept and not simResult.best_result_state.captured_by_enemy:
    #             bot.info(f'CnASPaK EVAL {str(simResult)}: {str(friendlyPath)}')
    #             bot.targetingArmy = bot.get_army_at(threatPath.start.tile)
    #             return friendlyPath, simResult

    #     return None, None

    # @staticmethod
    # def try_find_counter_army_scrim_path(
    #         bot: EklipZBot,
    #         threatPath: Path,
    #         allowGeneral: bool,
    #         forceEnemyTowardsGeneral: bool = False
    # ) -> typing.Tuple[Path | None, ArmySimResult | None]:
    #     """
    #     Sometimes the best sim output involves no-opping one of the tiles. In that case,
    #     this will return a None path as the best ArmySimResult output. It should be honored, and this tile
    #     tracked as a scrimming tile, even though the tile should not be moved this turn.

    #     @param threatPath:
    #     @param allowGeneral:
    #     @return:
    #     """
    #     threatTile = threatPath.start.tile
    #     threatDist = BotPathingUtils.distance_from_general(bot, threatTile)
    #     threatArmy = BotStateQueries.get_army_at(bot, threatTile)
    #     threatArmy.include_path(threatPath)

    #     # largeTilesNearTarget = SearchUtils.where(BotCombatOps.find_large_tiles_near(
    #     #     bot,
    #     #     fromTiles=threatPath.tileList[0:3],
    #     #     distance=bot.engine_army_nearby_tiles_range,
    #     #     limit=bot.engine_mcts_scrim_armies_per_player_limit,
    #     #     forPlayer=bot.general.player,
    #     #     allowGeneral=allowGeneral,
    #     #     addlFilterFunc=lambda t, dist: BotPathingUtils.distance_from_general(bot, t) <= threatDist + 1,
    #     #     minArmy=max(3, min(15, threatPath.value // 2))
    #     # ), lambda t: bot.territories.is_tile_in_enemy_territory(t))
    #     largeTilesNearTarget = []

    #     bestPath: Path | None = None
    #     bestSimRes: ArmySimResult | None = None
    #     if not bot.engine_use_mcts:
    #         for largeTile in largeTilesNearTarget:
    #             if largeTile in threatPath.tileSet and largeTile.army < threatPath.value:
    #                 continue
    #             with bot.perf_timer.begin_move_event(f'BfScr {str(largeTile)}@{str(threatTile)}'):
    #                 friendlyPath, enemyPath, simResult = BotCombatOps.get_army_scrim_paths(bot, largeTile, enemyArmyTile=threatTile, enemyCannotMoveAway=True)
    #             if bestSimRes is None or bestSimRes.best_result_state.calculate_value_int() < simResult.best_result_state.calculate_value_int():
    #                 bestPath = friendlyPath
    #                 bestSimRes = simResult
    #     elif len(largeTilesNearTarget) > 0:
    #         enTiles = BotCombatOps.find_large_tiles_near(
    #             bot,
    #             fromTiles=threatPath.tileList,
    #             distance=bot.engine_army_nearby_tiles_range,
    #             forPlayer=threatArmy.player,
    #             allowGeneral=True,
    #             limit=bot.engine_mcts_scrim_armies_per_player_limit,
    #             minArmy=3,
    #         )

    #         frArmies: typing.List[Army] = []
    #         enArmies: typing.List[Army] = []
    #         for frTile in largeTilesNearTarget:
    #             frArmies.append(bot.get_army_at(frTile))
    #             bot.viewInfo.add_targeted_tile(frTile, TargetStyle.GOLD)

    #         for enTile in enTiles:
    #             enArmies.append(bot.get_army_at(enTile))
    #             bot.viewInfo.add_targeted_tile(enTile, TargetStyle.PURPLE)

    #         with bot.perf_timer.begin_move_event(f'Scr {"+".join([str(largeTile) for largeTile in largeTilesNearTarget])}@{"+".join([str(enTile) for enTile in enTiles])}'):
    #             simResult = BotCombatOps.get_armies_scrim_result(
    #                 bot,
    #                 frArmies,
    #                 enArmies,
    #                 enemyCannotMoveAway=forceEnemyTowardsGeneral,
    #                 # enemyHasKillThreat=True,
    #                 time_limit=0.07)

    #             friendlyPath, enemyPath = BotCombatOps.extract_engine_result_paths_and_render_sim_moves(bot, simResult)

    #         if bestSimRes is None:
    #             bestPath = friendlyPath
    #             bestSimRes = simResult

    #     if len(largeTilesNearTarget) == 0:
    #         logbook.info(f'No large tiles in range of {str(threatTile)} :/')

    #     return bestPath, bestSimRes

    @staticmethod
    def find_large_tiles_near(
            bot: EklipZBot,
            fromTiles: typing.List[Tile],
            distance: int,
            forPlayer=-2,
            allowGeneral: bool = True,
            limit: int = 5,
            minArmy: int = 10,
            addlFilterFunc: typing.Callable[[Tile, int], bool] | None = None,
            allowTeam: bool = False
    ) -> typing.List[Tile]:
        """
        Returns [limit] largest fromTiles for [forPlayer] within [distance] of [fromTiles]. Excludes generals unless allowGeneral is true.
        Returns them in order from largest army to smallest army.

        @param fromTiles:
        @param distance:
        @param forPlayer:
        @param allowGeneral:
        @param limit:
        @param minArmy:
        @param addlFilterFunc: None or func(tile, dist) should return False to exclude a tile, True to include it. Tile must STILL meet all the other restrictions.
        @return:
        """
        largeTilesNearTargets = []
        if forPlayer == -2:
            forPlayer = bot.general.player

        forPlayers = [forPlayer]
        if allowTeam:
            forPlayers = bot.opponent_tracker.get_team_players_by_player(forPlayer)

        def tile_finder(tile: Tile, dist: int):
            if (tile.player in forPlayers
                    and tile.army > minArmy
                    and (addlFilterFunc is None or addlFilterFunc(tile, dist))
                    and (not tile.isGeneral or allowGeneral)
            ):
                largeTilesNearTargets.append(tile)

        SearchUtils.breadth_first_foreach_dist_fast_incl_neut_cities(bot._map, fromTiles, distance, foreachFunc=tile_finder)

        largeTilesNearTargets = [t for t in sorted(largeTilesNearTargets, key=lambda t: t.army, reverse=True)]

        return largeTilesNearTargets[0:limit]

    @staticmethod
    def continue_killing_target_army(bot: EklipZBot) -> Move | None:
        if bot.targetingArmy.tile in bot.armyTracker.armies:
            army = bot.armyTracker.armies[bot.targetingArmy.tile]

            inExpPlan = True
            expPath = None
            if bot.expansion_plan is not None:
                inExpPlan = False
                for path in bot.expansion_plan.all_paths:
                    if bot.targetingArmy.tile in path.tileSet:
                        inExpPlan = True
                        expPath = path
                        bot.viewInfo.add_info_line(f'TargetingArmy was in exp plan as {str(path)}')
                        break

            if not inExpPlan:
                gatherDepth = 10
                threats = [ThreatObj(p.length - 1, p.value, p, ThreatType.Kill) for p in bot.targetingArmy.expectedPaths]
                if len(threats) > 0:
                    with bot.perf_timer.begin_move_event(f'NEW INTERCEPT CONT @{str(bot.targetingArmy)}'):
                        plan = bot.army_interceptor.get_interception_plan(threats, turnsLeftInCycle=bot.timings.get_turns_left_in_cycle(bot._map.turn), )
                        if plan is not None:
                            bestOpt = None
                            bestOptAmt = 0
                            bestTurn = 0
                            bestOptAmtPerTurn = 0
                            for turn, option in plan.intercept_options.items():
                                val = option.econValue
                                path = option.path
                                valPerTurn = val / max(1, turn)
                                if path.length < gatherDepth and valPerTurn > bestOptAmtPerTurn:
                                    logbook.info(f'NEW BEST INTERCEPT OPT {str(option)}')
                                    bestOpt = path
                                    bestOptAmt = val
                                    bestTurn = turn
                                    bestOptAmtPerTurn = valPerTurn

                            if bestOpt is not None:
                                move = BotPathingUtils.get_first_path_move(bot, bestOpt)
                                bot.info(f'INTERCEPT {bestOptAmt}v/{bestTurn}t @ {str(bot.targetingArmy)}: {move} -- {str(bestOpt)}')
                                if bot.info_render_intercept_data:
                                    BotRendering.render_intercept_plan(bot, plan)
                                    bot.viewInfo.color_path(PathColorer(bestOpt, 80, 200, 0, alpha=150))
                                return move

                bot.viewInfo.add_info_line(f'stopped targeting army {str(bot.targetingArmy)} because not in expansion plan')
                bot.targetingArmy = None
                return None
            else:
                move = BotPathingUtils.get_euclid_shortest_from_tile_towards_target(bot, expPath.get_first_move().source, bot.targetingArmy.tile)
                bot.info(f'continue killing target in exp plan, move {move}, plan was {str(expPath)}')
                return move
        else:
            bot.targetingArmy = None
            logbook.info(
                f"Stopped targetingArmy {str(bot.targetingArmy)} because it no longer exists in armyTracker.armies")

        if not bot.targetingArmy:
            return None

        enArmyDist = bot.distance_from_general(bot.targetingArmy.tile)
        armyStillInRange = enArmyDist < BotPathingUtils.distance_from_opp(bot, bot.targetingArmy.tile) + 2 or bot.territories.is_tile_in_friendly_territory(bot.targetingArmy.tile)
        if armyStillInRange and BotCombatOps.should_kill(bot, bot.targetingArmy.tile):
            forceKill = enArmyDist <= 4
            path = BotCombatOps.kill_army(bot, bot.targetingArmy, allowGeneral=True, allowWorthPathKillCheck=not forceKill)
            if path:
                move = BotPathingUtils.get_first_path_move(bot, path)
                if bot.targetingArmy is not None and bot.targetingArmy.tile.army / path.length < 1:
                    bot.info(f"Attacking army and ceasing to target army {str(bot.targetingArmy)}")
                    return move

                if not BotRepetition.detect_repetition(bot, move, 6, 3) and BotDefense.general_move_safe(bot, move.dest):
                    bot.info(
                        f"Cont kill army {str(bot.targetingArmy)} {'z' if move.move_half else ''}: {str(path)}")
                    bot.viewInfo.color_path(PathColorer(path, 0, 112, 133, 255, 10, 200))
                    return move
                else:
                    logbook.info(
                        f"Stopped targetingArmy {str(bot.targetingArmy)} because it was causing repetitions.")
                    bot.targetingArmy = None
        else:
            bot.viewInfo.add_info_line(
                f"Stopped targetingArmy {str(bot.targetingArmy)} due to armyStillInRange {armyStillInRange} or should_kill() returned false.")
            bot.targetingArmy = None

        return None

    @staticmethod
    def should_kill(bot: EklipZBot, tile):
        if tile.isCity and abs(tile.delta.armyDelta) < 3:
            return False
        return True

    @staticmethod
    def just_moved(bot: EklipZBot, tile):
        if abs(tile.delta.armyDelta) > 2:
            return True
        else:
            return False

    @staticmethod
    def should_kill_path_move_half(bot: EklipZBot, threatKill, additionalArmy=0):
        start = threatKill.start.tile
        next = threatKill.start.next.tile
        threatKill.calculate_value(bot.general.player, teams=bot._map.team_ids_by_player_index)
        movingAwayFromEnemy = bot.board_analysis.intergeneral_analysis.bMap[start] < bot.board_analysis.intergeneral_analysis.bMap[next]
        move_half = movingAwayFromEnemy and threatKill.tail.tile.army + additionalArmy < (threatKill.value + threatKill.tail.tile.army) // 2

        if threatKill.tail.tile.isCity and threatKill.tail.tile.player >= 0:
            return False

        logbook.info(
            f"should_kill_path_move_half: movingAwayFromEnemy {movingAwayFromEnemy}\n                 threatKill.value = {threatKill.value}\n                 threatKill.tail.tile.army = {threatKill.tail.tile.army}\n                 (threatKill.value + threatKill.tail.tile.army) // 2 = {(threatKill.econValue + threatKill.tail.tile.army) // 2}\n                 : {move_half}")
        return move_half

    @staticmethod
    def find_key_enemy_vision_tiles(bot: EklipZBot):
        keyTiles = set()
        genPlayer = bot._map.players[bot.general.player]
        distFactor = 2
        priorityDist = bot.distance_from_general(bot.targetPlayerExpectedGeneralLocation) // distFactor
        if bot.targetPlayerExpectedGeneralLocation.isGeneral:
            distFactor = 3
            priorityDist = bot.distance_from_general(bot.targetPlayerExpectedGeneralLocation) // distFactor + 1

        for tile in bot.general.adjacents:
            if bot._map.is_tile_enemy(tile):
                keyTiles.add(tile)
        for city in genPlayer.cities:
            if bot._map.turn - city.turn_captured > 20:
                for tile in city.adjacents:
                    if bot._map.is_tile_enemy(tile):
                        keyTiles.add(tile)

        for tile in bot._map.pathable_tiles:
            if bot._map.is_tile_enemy(tile):
                if bot.distance_from_general(tile) < priorityDist:
                    keyTiles.add(tile)

        cityAdjCount = 0
        for city, score in bot.cityAnalyzer.get_sorted_neutral_scores():
            if score.general_distances_ratio < 0.9:
                for adj in city.adjacents:
                    if bot._map.is_tile_enemy(adj):
                        cityAdjCount += 1
                        keyTiles.add(adj)

            if cityAdjCount > 5:
                break

        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: these tiles
        # feed needToKill gather targets, which are attacks; drop tiles owned by enemies we may
        # not attack.
        ffaUnattackablePlayers = BotStateQueries.get_ffa_unattackable_players(bot)
        if ffaUnattackablePlayers is not None:
            keyTiles = set(t for t in keyTiles if t.player not in ffaUnattackablePlayers)

        return keyTiles

    @staticmethod
    def worth_path_kill(bot: EklipZBot, pathKill: Path, threatPath: Path, analysis=None, cutoffDistance=5):
        if pathKill.start is None or pathKill.tail is None:
            return False

        lenTillInThreatPath = 0
        node = pathKill.start
        while node is not None and node.tile not in threatPath.tileSet:
            lenTillInThreatPath += 1
            node = node.next

        shortEnoughPath = lenTillInThreatPath < max(3, threatPath.length - 1)
        logbook.info(
            f"worth_path_kill: shortEnoughPath = lenTillInThreatPath {lenTillInThreatPath} < max(3, threatPath.length - 1 ({threatPath.length - 1})): {shortEnoughPath}")
        if not shortEnoughPath:
            bot.viewInfo.paths.append(PathColorer(pathKill.clone(), 163, 129, 50, 255, 0, 100))
            logbook.info(f"  path kill eliminated due to shortEnoughPath {shortEnoughPath}")
            return False

        minSourceArmy = 8
        threatArmy = threatPath.start.tile.army
        if threatPath.start.tile in bot.armyTracker.armies:
            army = bot.armyTracker.armies[threatPath.start.tile]
            threatArmy = army.value
        threatMoved = abs(threatPath.start.tile.delta.armyDelta) >= 2
        if threatArmy < minSourceArmy and not threatMoved:
            logbook.info(
                f"  path kill eliminated due to not threatMoved and threatArmy {threatArmy} < minSourceArmy {minSourceArmy}")
            return False

        if not analysis:
            analysis = ArmyAnalyzer.build_from_path(bot._map, threatPath)
        lastTile = pathKill.tail.tile
        if pathKill.start.next.next is not None:
            lastTile = pathKill.start.next.next.tile
        startDist = bot.board_analysis.intergeneral_analysis.bMap[pathKill.start.tile]
        tailDist = bot.board_analysis.intergeneral_analysis.bMap[lastTile]
        movingTowardsOppo = startDist > tailDist
        canGoOtherDirection = True
        for node in bot.best_defense_leaves:
            if node.tile == pathKill.start.tile:
                canGoOtherDirection = False
        logbook.info(
            f"worth_path_kill: movingTowardsOppo {movingTowardsOppo}  ({pathKill.start.tile.toString()} [{startDist}]  ->  {lastTile.toString()} [{tailDist}])")
        onShortestPathwayAlready = (pathKill.start.tile in analysis.pathWayLookupMatrix[threatPath.start.tile].tiles
                                    or (pathKill.start.tile in analysis.pathWayLookupMatrix
                                        and analysis.pathWayLookupMatrix[pathKill.start.tile].distance < analysis.pathWayLookupMatrix[threatPath.start.tile].distance))

        logbook.info(
            f"worth_path_kill: onPath = pathKill.start.tile {pathKill.start.tile.toString()} in analysis.pathways[threatPath.start.tile {threatPath.start.tile.toString()}].tiles: {onShortestPathwayAlready}")

        enTilesInPath = SearchUtils.where(pathKill.tileList, lambda t: bot._map.is_tile_enemy(t))

        threatNegs = pathKill.tileSet.copy()
        threatNegs.add(threatPath.tail.tile)
        threatNegs.discard(threatPath.start.tile)
        killOverlap = pathKill.calculate_value(bot.general.player, teams=bot._map.team_ids_by_player_index, negativeTiles=threatPath.tileSet) - threatPath.calculate_value(threatPath.start.tile.player, teams=bot._map.team_ids_by_player_index, negativeTiles=threatNegs)

        turnsLeftInCycle = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        turnsLeftInCycleCutoffThresh = turnsLeftInCycle // 2 - 1
        if pathKill.length - len(enTilesInPath) > turnsLeftInCycleCutoffThresh and canGoOtherDirection and not movingTowardsOppo:
            bot.viewInfo.add_info_line(f'Eliminated path kill due to len {pathKill.length} - enTilesInPath {len(enTilesInPath)} > cycleCutoffThresh {turnsLeftInCycleCutoffThresh}')
            return False

        logbook.info(f"  path kill worth it because not eliminated ({pathKill.toString()})")
        return True

    @staticmethod
    def kill_army(bot: EklipZBot, army: Army, allowGeneral=False, allowWorthPathKillCheck=True):
        if len(army.expectedPaths) == 0:
            army.expectedPaths = ArmyTracker.get_army_expected_path(bot._map, army, bot.general, bot.armyTracker.player_targets)

        for path in army.expectedPaths:
            if path.start.tile != army.tile:
                continue
            if not path:
                logbook.info(f"In Kill_army: No bfs dynamic path found from army tile {str(army)} ???????")
                if bot.targetingArmy == army:
                    bot.targetingArmy = None
                return None

            killPath = BotCombatOps.kill_enemy_path(bot, path, allowGeneral)

            if killPath is not None:
                if not allowWorthPathKillCheck:
                    return killPath
                with bot.perf_timer.begin_move_event(f'build army analyzer for army kill of {repr(army)}'):
                    analyzer = ArmyAnalyzer(bot._map, bot.general, army.tile)
                worthPathKill = BotCombatOps.worth_path_kill(bot, killPath, path, analyzer)
                if worthPathKill:
                    return killPath

                bot.viewInfo.add_info_line(
                    f"NO army cont kill on {str(army)} because not worth with path {str(killPath)}")
                if bot.targetingArmy == army:
                    bot.targetingArmy = None
            else:
                bot.viewInfo.add_info_line(f"NO army cont kill on {str(army)}, no pathKill was found.")
                if bot.targetingArmy == army:
                    bot.targetingArmy = None

        return None

    @staticmethod
    def kill_enemy_path(bot: EklipZBot, threatPath: Path, allowGeneral=False) -> Path | None:
        return BotCombatOps.kill_enemy_paths(bot, [threatPath], allowGeneral)

    @staticmethod
    def kill_enemy_paths(bot: EklipZBot, threatPaths: typing.List[Path], allowGeneral=False) -> Path | None:
        threats = []

        allThreatsLow = True
        negativeTiles = set()

        with bot.perf_timer.begin_move_event('Kill Enemy Path ArmyAnalyzer'):
            for threatPath in threatPaths:
                armyAnalysis = ArmyAnalyzer.build_from_path(bot._map, threatPath)
                threat = ThreatObj(threatPath.length, threatPath.value, threatPath, ThreatType.Vision, armyAnalysis=armyAnalysis)
                threats.append(threat)
                threatPath.value = threatPath.calculate_value(bot.get_army_at(threatPath.start.tile).player, bot._map.team_ids_by_player_index, negativeTiles)

                if threatPath.value > 0:
                    allThreatsLow = False

        logbook.info(f"Starting kill_enemy_path for path {str(threatPath)}")

        if allThreatsLow:
            killPath = SearchUtils.dest_breadth_first_target(bot._map, [threatPath.start.tile], maxDepth=6, negativeTiles=negativeTiles, targetArmy=-1, additionalIncrement=-2)
            if killPath is not None:
                bot.info(f'kill_path dest low val @ {str(threatPath.start.tile)} KILL PATH {str(killPath)}')
                return killPath

        if not allowGeneral:
            negativeTiles.add(bot.general)

        for threat in threats:
            threatPath = threat.path
            shorterThreatPath = threatPath.get_subsegment(threatPath.length - 2)
            threatPathSet = shorterThreatPath.tileSet.copy()
            threatPathSet.discard(threatPath.start.tile)

            threatTile = threatPath.start.tile
            threatPlayer = threatPath.start.tile.player
            if threatTile in bot.armyTracker.armies:
                threatPlayer = bot.armyTracker.armies[threatTile].player
            threatPath.calculate_value(threatPlayer, teams=bot._map.team_ids_by_player_index)
            threatValue = max(threatPath.start.tile.army, threatPath.value)
            if threatTile.player != threatPlayer:
                threatValue = bot.armyTracker.armies[threatTile].value
            if threatValue <= 0:
                threatValue = threatTile.army
                if threatTile.player != threatPlayer:
                    threatValue = bot.armyTracker.armies[threatTile].value
                logbook.info(
                    f"threatValue was originally {threatPath.value}, removed player negatives and is now {threatValue}")
            else:
                logbook.info(f"threatValue is {threatValue}")

            if threat.turns > 0:
                directKillThresh = max(4, 2 * threatValue // threat.turns if threat.turns > 0 else 0)
                directKillThresh = min(threatValue, directKillThresh)
                for adj in threatPath.start.next.tile.movable:
                    if adj.player == bot.general.player and adj.army >= directKillThresh:
                        if adj.isGeneral and threat.armyAnalysis.chokeWidths[threatPath.start.next.tile] > 1:
                            bot.info(f"bypassed direct-kill gen move because choke width")
                            continue

                        path = Path()
                        path.add_next(adj)
                        path.add_next(threatPath.start.next.tile)
                        path.add_next(threatTile)
                        bot.info(f"returning nextTile direct-kill move {str(path)}")
                        return path

            directKillThresh = max(4, 3 * threatValue // threat.turns if threat.turns > 0 else 0)
            directKillThresh = min(threatValue, directKillThresh)

            for adj in threatTile.movable:
                if adj.player == bot.general.player and adj.army >= directKillThresh:
                    path = Path()
                    path.add_next(adj)
                    path.add_next(threatTile)
                    bot.info(f"returning direct-kill move {str(path)}")
                    return path

        threatCutoff = max(1, max(threats, key=lambda t: t.threatValue).threatValue - 10)

        killMove, gatherVal, gathTurns, gatherNodes = BotDefense.get_gather_to_threat_paths(bot, threats, gatherMax=True, addlTurns=-1, force_turns_up_threat_path=1, requiredContribution=threatCutoff, interceptArmy=True)

        if killMove is not None and gatherVal > threatCutoff:
            bot.info(f'kill_path gath @ {str(threatPath.start.tile)} {str(killMove)}')
            path = Path()
            path.add_next(killMove.source)
            path.add_next(killMove.dest)
            return path

    @staticmethod
    def kill_threat(bot: EklipZBot, threat: ThreatObj, allowGeneral=False):
        return BotCombatOps.kill_enemy_path(bot, threat.path.get_subsegment(threat.path.length // 2), allowGeneral)

    @staticmethod
    def sum_enemy_army_near_tile(bot: EklipZBot, startTile: Tile, distance: int = 2) -> int:
        enemyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile) -> bool:
            if not (tile.isNeutral or bot._map.is_tile_friendly(tile)):
                enemyNear.add(tile.army - 1)
            return tile.isCity and tile.isNeutral and tile != startTile

        SearchUtils.breadth_first_foreach(bot._map, [startTile], distance, counterFunc, noLog=True, bypassDefaultSkip=True)
        value = enemyNear.value
        if bot._map.is_tile_enemy(startTile):
            value = value - (startTile.army - 1)
        return value

    @staticmethod
    def sum_player_army_near_tile(bot: EklipZBot, tile: Tile, distance: int = 2, player: int | None = None) -> int:
        armyNear = BotCombatOps.sum_player_standing_army_near_or_on_tiles(bot, [tile], distance, player)
        logbook.info(f"player_army_near for tile {tile.x},{tile.y} player {player} returned {armyNear}")
        if tile.player == player:
            armyNear = armyNear - (tile.army - 1)
        return armyNear

    @staticmethod
    def sum_friendly_army_near_or_on_tiles(bot: EklipZBot, tiles: typing.List[Tile], distance: int = 2, player: int | None = None) -> int:
        if player is None:
            player = bot._map.player_index
        armyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile):
            if bot._map.is_tile_on_team_with(tile, player):
                armyNear.add(tile.army - 1)

        SearchUtils.breadth_first_foreach(bot._map, tiles, distance, counterFunc)
        value = armyNear.value
        return value

    # @staticmethod
    # def find_end_of_turn_sim_result(bot: EklipZBot, threat, kingKillPath: Path | None, time_limit: float | None = None) -> ArmySimResult | None:
    #     frArmies = BotCombatOps.get_largest_tiles_as_armies(bot, player=bot.general.player, limit=bot.behavior_end_of_turn_scrim_army_count)
    #     enArmies = BotCombatOps.get_largest_tiles_as_armies(bot, player=bot.targetPlayer, limit=bot.behavior_end_of_turn_scrim_army_count)

    #     if len(enArmies) == 0:
    #         bot.targetPlayerExpectedGeneralLocation.player = bot.targetPlayer
    #         enArmies = [bot.get_army_at(bot.targetPlayerExpectedGeneralLocation, no_expected_path=True)]

    #     enemyHasKillThreat = threat is not None and threat.threatType == ThreatType.Kill
    #     friendlyHasKillThreat = kingKillPath is not None

    #     if time_limit is None:
    #         time_limit = BotTimings.get_remaining_move_time(bot)

    #     if time_limit < 0.06:
    #         logbook.info(f'not enough time left ({time_limit:.3f}) for end of turn scrim. Returning none.')
    #         return None

    #     old_allow_random_no_ops = bot.mcts_engine.allow_random_no_ops
    #     old_friendly_move_no_op_scale_10_fraction = bot.mcts_engine.eval_params.friendly_move_no_op_scale_10_fraction
    #     old_enemy_move_no_op_scale_10_fraction = bot.mcts_engine.eval_params.enemy_move_no_op_scale_10_fraction

    #     bot.mcts_engine.allow_random_no_ops = False
    #     bot.mcts_engine.eval_params.friendly_move_no_op_scale_10_fraction = 0
    #     bot.mcts_engine.eval_params.enemy_move_no_op_scale_10_fraction = 0

    #     simResult = BotCombatOps.get_armies_scrim_result(
    #         bot,
    #         frArmies,
    #         enArmies,
    #         enemyHasKillThreat=enemyHasKillThreat,
    #         friendlyHasKillThreat=friendlyHasKillThreat,
    #         time_limit=time_limit - 0.01)

    #     bot.mcts_engine.allow_random_no_ops = old_allow_random_no_ops
    #     bot.mcts_engine.eval_params.friendly_move_no_op_scale_10_fraction = old_friendly_move_no_op_scale_10_fraction
    #     bot.mcts_engine.eval_params.enemy_move_no_op_scale_10_fraction = old_enemy_move_no_op_scale_10_fraction

    #     bot.info(f'finScr {str(simResult)} {str(simResult.expected_best_moves)}')

    #     return simResult

    # @staticmethod
    # def find_end_of_turn_scrim_move(bot: EklipZBot, threat, kingKillPath: Path | None, time_limit: float | None = None):
    #     simResult = BotCombatOps.find_end_of_turn_sim_result(bot, threat, kingKillPath, time_limit)

    #     if simResult is not None:
    #         friendlyPath, enemyPath = BotCombatOps.extract_engine_result_paths_and_render_sim_moves(bot, simResult)
    #         if friendlyPath is not None:
    #             return BotPathingUtils.get_first_path_move(bot, friendlyPath)

    #     return None

    @staticmethod
    def get_largest_tiles_as_armies(bot: EklipZBot, player: int, limit: int) -> typing.List[Army]:
        player = bot._map.players[player]

        def sortFunc(t: Tile) -> float:
            pw = bot.board_analysis.intergeneral_analysis.pathWayLookupMatrix[t]
            dist = 100
            if pw is not None:
                dist = pw.distance
            else:
                logbook.error(f'pathway none again for {str(t)}')
            return (t.army - 1) / (dist + 5)

        tiles = sorted(
            player.tiles,
            key=sortFunc,
            reverse=True)

        armies = [bot.get_army_at(t, no_expected_path=True) for t in tiles[0:limit] if t.army > 1]

        return armies

    @staticmethod
    def count_enemy_territory_near_tile(bot: EklipZBot, startTile: Tile, distance: int = 2) -> int:
        enemyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile) -> bool:
            tileIsNeutAndNotEnemyTerritory = tile.isNeutral and (tile.visible or bot.territories.territoryMap[tile] != bot.targetPlayer)
            if not tileIsNeutAndNotEnemyTerritory and bot._map.is_tile_enemy(tile):
                enemyNear.add(1)
            return tile.isObstacle and tile != startTile

        SearchUtils.breadth_first_foreach(bot._map, [startTile], distance, counterFunc, noLog=True, bypassDefaultSkip=True)
        value = enemyNear.value
        return value

    @staticmethod
    def count_enemy_tiles_near_tile(bot: EklipZBot, startTile: Tile, distance: int = 2) -> int:
        enemyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile) -> bool:
            if not tile.isNeutral and not bot._map.is_tile_friendly(tile):
                enemyNear.add(1)

            return tile.isObstacle and tile != startTile

        SearchUtils.breadth_first_foreach(bot._map, [startTile], distance, counterFunc, noLog=True)
        value = enemyNear.value
        return value

    @staticmethod
    def sum_player_standing_army_near_or_on_tiles(bot: EklipZBot, tiles: typing.List[Tile], distance: int = 2, player: int | None = None) -> int:
        if player is None:
            player = bot._map.player_index
        armyNear = SearchUtils.Counter(0)

        def counterFunc(tile: Tile):
            if tile.player != player:
                armyNear.add(tile.army - 1)

        SearchUtils.breadth_first_foreach_fast_no_neut_cities(bot._map, tiles, distance, counterFunc)
        value = armyNear.value
        return value

    @staticmethod
    def sum_friendly_army_near_tile(bot: EklipZBot, tile: Tile, distance: int = 2, player: int | None = None) -> int:
        armyNear = BotCombatOps.sum_friendly_army_near_or_on_tiles(bot, [tile], distance, player)
        logbook.info(f"friendly_army_near for tile {tile.x},{tile.y} player {player} returned {armyNear}")
        if bot._map.is_tile_on_team_with(tile, player):
            armyNear = armyNear - (tile.army - 1)
        return armyNear

    @staticmethod
    def get_approximate_attack_defense_sweet_spot(
            bot: EklipZBot,
            tile: Tile,
            negativeTiles,
            cycleBase: int = 10,
            cycleInterval: int = 5,
            minTurns: int = 0,
            maxTurns: int = 35,
            attackingPlayer: int = -1,
            defendingPlayer: int = -1,
            returnDiffThresh: int = 1000,
            noLog: bool = False
    ) -> typing.Tuple[int, int, int]:
        if attackingPlayer == -1:
            attackingPlayer = bot.general.player
        if defendingPlayer == -1:
            defendingPlayer = tile.player

        currentCycle = bot._map.turn % cycleBase
        left = cycleBase - currentCycle
        curLeft = left
        if curLeft < minTurns:
            curLeft += cycleInterval

        bestDiff = -1000
        curDiff = -1000
        theirDef = 0

        bestAttack = 0
        bestDef = 0
        bestTurns = curLeft

        while curLeft <= maxTurns and curDiff < returnDiffThresh:
            ourAttack = bot.win_condition_analyzer.get_approximate_attack_against(
                [tile],
                curLeft,
                attackingPlayer,
                0.005,
                forceFogRisk=False,
                negativeTiles=negativeTiles,
                noLog=True,
            )

            if ourAttack > 0:
                theirDef = bot.win_condition_analyzer.get_approximate_attack_against(
                    [tile],
                    curLeft,
                    defendingPlayer,
                    0.005,
                    forceFogRisk=False,
                    negativeTiles=None,
                    noLog=True,
                )

                curDiff = ourAttack - theirDef
                if not noLog:
                    logbook.info(f'atk/def @{tile}: diff {curDiff} (attack {ourAttack}, def {theirDef}')

            if curDiff <= bestDiff - 15 and ourAttack > 0 and bestAttack > 0:
                break

            if curDiff > bestDiff:
                bestAttack = ourAttack
                bestDef = theirDef
                bestTurns = curLeft
                bestDiff = curDiff

            curLeft += cycleInterval

        return bestTurns, bestAttack, bestDef

    @staticmethod
    def check_should_be_all_in_losing(bot: EklipZBot) -> bool:
        """Check endgame surrender thresholds before preserving or updating losing all-in state."""
        # Tests/test_FFA.py::FFATests.test_should_nonstop_all_in_weaker_player_when_three_left
        # the 3-player FFA endgame policy overrides the target-only/force-far-gathers/counter
        # gates: forced all-in re-asserts the flag (the weaker target can never clear it),
        # TURTLE and neutral-city ECONOMY suppress it.
        ffaEndgameMode = BM.BotFfaEndgame.get_mode(bot)
        if ffaEndgameMode in (BM.BotFfaEndgame.FfaEndgameMode.ALL_IN, BM.BotFfaEndgame.FfaEndgameMode.RETALIATE):
            bot.is_all_in_losing = True
            return True
        if ffaEndgameMode == BM.BotFfaEndgame.FfaEndgameMode.TURTLE or BM.BotFfaEndgame.is_prioritizing_neutral_city(bot):
            bot.is_all_in_losing = False
            return False

        general = bot.general
        if general is None:
            bot.is_all_in_losing = False
            BotCombatOps._clear_uncommitted_stealth_all_in_state(bot)
            return False

        if bot.targetPlayer == -1:
            bot.is_all_in_losing = False
            BotCombatOps._clear_uncommitted_stealth_all_in_state(bot)
            return False

        if not BotStateQueries.is_all_in(bot) and bot.force_far_gathers:
            BotCombatOps._clear_uncommitted_stealth_all_in_state(bot)
            return False

        customRatioOffset = 0.0
        if bot.is_weird_custom:
            customRatioOffset += 0.03
        if bot._map.is_walled_city_game:
            customRatioOffset += 0.07
        if bot._map.is_low_cost_city_game:
            customRatioOffset += 0.1
        customRatioMult = 1.0 + customRatioOffset

        frStats = bot._map.get_team_stats(bot.general.player)
        enStats = bot._map.get_team_stats(bot.targetPlayer)
        turnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        offset = 10
        if bot.is_weird_custom:
            offset = 25
        if bot._map.is_walled_city_game:
            offset += 30
        if bot._map.is_low_cost_city_game:
            offset += 40

        if bot.is_all_in_losing:
            offset = -6

        losingEnoughForCounter = enStats.tileCount + 35 * enStats.cityCount > frStats.tileCount * 1.05 * customRatioMult + (35 * frStats.cityCount) * customRatioMult + offset
        if bot.all_in_losing_counter == 0 and turnsLeft >= 30:
            offset = min(turnsLeft // 2, 13)
            losingEnoughForCounter = enStats.tileCount + 35 * enStats.cityCount > frStats.tileCount * 1.08 * customRatioMult + 35 * (frStats.cityCount + 1) * customRatioMult + offset

        if bot.is_all_in_losing:
            losingEnoughForCounter = enStats.tileCount + 35 * enStats.cityCount > frStats.tileCount * 1.01 * customRatioMult + (35 * frStats.cityCount) * customRatioMult + offset

        allInLosingCounterThreshold = frStats.tileCount // 5 + 15
        allInLosingCounterThreshold = max(50, allInLosingCounterThreshold)

        # Tests/test_AllIn.py::AllInSurrenderTests.test_should_surrender_when_projected_loss_active_at_turn_500:
        # Evaluate surrender before preserving projected-loss all-in state so its early return cannot bypass hopeless endgames.
        shouldCheckLosing = bot._map.remainingPlayers - len(BotTargeting.get_afk_players(bot)) <= 2 or bot._map.is_2v2
        if shouldCheckLosing:
            if enStats.tileCount + 35 * enStats.cityCount > frStats.tileCount * 1.5 * customRatioMult + 5 + 35 * frStats.cityCount and enStats.score > frStats.score * 1.6 * customRatioMult + 5:
                bot.giving_up_counter += 1
                logbook.info(
                    f"It looks like we're getting wrecked. givingUpCounter {bot.giving_up_counter}")
                BotComms.send_all_chat_communication(bot, "gg")
                time.sleep(1)
                if bot.surrender_func:
                    bot.surrender_func()
                    # Tests/test_ArmyTracker.py::ArmyTrackerTests::test_should_not_duplicate_army_out_of_fog runs under GameSimulatorHost without a real surrender_func; only complete the map when we can actually submit a surrender to the game client.
                    time.sleep(1)
                    bot._map.result = False
                    bot._map.complete = True
            else:
                bot.giving_up_counter = 0

        # Tests/test_BotBehavior.py::test_should_detect_lost_round_and_detect_all_in_opportunity_and_set_up_all_in_instead sets projected-loss all-in state through WinConditionAnalyzer/BotKillTiming; preserve that all-in flag instead of clearing it through the older score-threshold counter path.
        if bot.win_condition_analyzer.projected_loss_all_in_active:
            bot.is_all_in_losing = True
            bot.all_in_losing_counter = max(bot.all_in_losing_counter, allInLosingCounterThreshold + 1)
            return True

        bot.is_all_in_losing = False

        if shouldCheckLosing:
            should2v2PartnerDeadAllIn = (bot._map.is_2v2 and bot.teammate_general is None and bot._map.remainingPlayers > 2)
            enJustContested = len(bot.cityAnalyzer.enemy_contested_cities)
            if should2v2PartnerDeadAllIn:
                bot.is_all_in_losing = True

            if bot._map.turn > 250 and enStats.tileCount + 20 * (enStats.cityCount - 1 - enJustContested) > frStats.tileCount * 1.3 * customRatioMult + 5 + 20 * (frStats.cityCount + 2) * customRatioMult and enStats.standingArmy > frStats.standingArmy * 1.25 * customRatioMult + 5:
                bot.is_all_in_losing = True
                bot.all_in_losing_counter = 200
            elif bot._map.turn > 150 and enStats.tileCount + 15 * enStats.cityCount > frStats.tileCount * 1.4 * customRatioMult + 5 + 15 * (frStats.cityCount + 2) * customRatioMult and enStats.standingArmy > frStats.standingArmy * 1.25 * customRatioMult + 5:
                bot.all_in_losing_counter += 3
            elif should2v2PartnerDeadAllIn or (not bot.is_all_in_army_advantage and bot._map.turn > 50 and losingEnoughForCounter):
                bot.all_in_losing_counter += 1
            else:
                bot.all_in_losing_counter = 0
            if bot.all_in_losing_counter > allInLosingCounterThreshold:
                bot.is_all_in_losing = True

        if bot.is_all_in_losing:
            bot.expansion_plan = ExpansionPotential(0, 0, 0, None, [], 0.0, bot._map.turn)
            bot.city_expand_plan = None
            bot.enemy_expansion_plan = None

        bot._minAllowableArmy = 1
        if not bot.is_all_in_losing:
            BotCombatOps._clear_uncommitted_stealth_all_in_state(bot)
        return bot.is_all_in_losing

    @staticmethod
    def determine_should_winning_all_in(bot: EklipZBot) -> bool:
        """Choose temporary winning all-in from the current attack and its estimated defense."""
        # Tests/test_FFA.py::FFATests.test_should_attack_aggressor_without_overgathering_or_abandoning_general
        # and ::test_should_nonstop_all_in_weaker_player_when_three_left: while the FFA endgame
        # policy owns ANY forced mode (ALL_IN/RETALIATE/TURTLE/ECONOMY), the generic winning all-in
        # must not re-assert itself every turn and toggle/reset the forced attack state.
        if BM.BotFfaEndgame.get_mode(bot) != BM.BotFfaEndgame.FfaEndgameMode.INACTIVE:
            return False

        # Tests/test_FFA.py::FFATests.test_should_nonstop_all_in_weaker_player_when_three_left
        # while the FFA endgame policy prioritizes a reachable neutral city, target-relative
        # all-in flags stay disabled so city capture is not leapfrogged by opportunistic attacks.
        if BM.BotFfaEndgame.is_prioritizing_neutral_city(bot):
            return False

        if bot.targetPlayer < 0:
            return False

        targetPlayer = bot._map.players[bot.targetPlayer]
        if len(targetPlayer.tiles) == 0:
            return False
        # UnitTests/test_GatherKillAndTwoCandidateHunt.py::GatherKillAndTwoCandidateHuntTests.test_winning_all_in_uses_attack_and_defense_at_arrival -
        # On lag-throttled turns, only retain the current mode; do not launch using an old plan.
        analyzer = bot.win_condition_analyzer
        if analyzer.our_best_attack_plan_turn != bot._map.turn:
            return bot.is_all_in_army_advantage and not bot.is_all_in_losing

        attackArmy = 0
        requiredArmy = 100
        target = bot.targetPlayerExpectedGeneralLocation
        plan = analyzer.our_best_attack_plan
        if (plan is not None and plan.length > 0 and target is not None
                and analyzer.target_player == bot.targetPlayer and analyzer.target_player_location == target):
            attackArmy = plan.gathered_army
            if attackArmy >= requiredArmy:
                defense = BotCombatOps._estimate_gather_attack_defense(bot, bot.targetPlayer, target, plan.length, 0.005)
                margin = max(3, (defense + 9) // 10) if bot.is_all_in_army_advantage else max(6, (defense + 3) // 4)
                requiredArmy = max(100, defense + margin)
                if attackArmy >= requiredArmy:
                    bot.viewInfo.add_info_line(f'TEMP ALL IN ON: {attackArmy}a vs {defense}d/{plan.length}t')
                    return True

        if bot.is_all_in_army_advantage and not bot.all_in_city_behind:
            # Tests/test_AllIn.py::AllInTests.test_should_not_pull_forward_army_back_for_all_in_gather -
            # Don't drop an incumbent's forward probe just because the rough general kill fails.
            # This cannot start an all-in and does not preempt the normal defense/probe checks.
            if (not bot.is_all_in_losing and not get_reserved_tiles(bot)
                    and BotProbeHunt.can_keep_forward_probe(bot, set(bot.defensive_spanning_tree or ()))):
                bot.viewInfo.add_info_line('TEMP ALL IN HOLD: forward fog probe')
                return True
            bot.viewInfo.add_info_line(f'TEMP ALL IN OFF: {attackArmy}a < {requiredArmy} needed')
        return False

    # @staticmethod
    # def check_for_army_movement_scrims(bot: EklipZBot, econCutoff=2.0) -> Move | None:
    #     curScrim = 0
    #     cutoff = 3

    #     bestScrimPath: Path | None = None
    #     bestScrim: ArmySimResult | None = None

    #     cutoffDist = bot.board_analysis.inter_general_distance // 2

    #     for tile in sorted(bot.armies_moved_this_turn, key=lambda t: t.army, reverse=True):
    #         if tile.player == bot.targetPlayer:
    #             if tile.army <= 4:
    #                 continue

    #             if bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, tile) > cutoffDist:
    #                 continue

    #             if (
    #                     bot.next_scrimming_army_tile is not None
    #                     and bot.next_scrimming_army_tile.army > 2
    #                     and bot.next_scrimming_army_tile.player == bot.general.player
    #                     and bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, bot.next_scrimming_army_tile) <= cutoffDist
    #             ):
    #                 with bot.perf_timer.begin_move_event(
    #                         f'Scrim prev {str(bot.next_scrimming_army_tile)} @ {str(tile)}'):
    #                     friendlyPath, enemyPath, simResult = BotCombatOps.get_army_scrim_paths(
    #                         bot,
    #                         bot.next_scrimming_army_tile,
    #                         enemyArmyTile=tile,
    #                         enemyCannotMoveAway=True)
    #                 if simResult is not None \
    #                         and (bestScrimPath is None or bestScrim.best_result_state.calculate_value_int() < simResult.best_result_state.calculate_value_int()):
    #                     bot.info(f'new best scrim @ {str(tile)} {simResult.net_economy_differential:+0.1f} ({str(simResult)}) {str(friendlyPath)}')
    #                     bestScrimPath = friendlyPath
    #                     bestScrim = simResult
    #             else:
    #                 bot.next_scrimming_army_tile = None

    #             curScrim += 1
    #             army = BotStateQueries.get_army_at(bot, tile)
    #             with bot.perf_timer.begin_move_event(f'try scrim @{army.name} {str(tile)}'):
    #                 if len(army.expectedPaths) == 0:
    #                     targets = bot._map.players[bot.general.player].cities.copy()
    #                     targets.append(bot.general)
    #                     if bot.teammate_general is not None:
    #                         targets.append(bot.teammate_general)
    #                         targets.extend(bot._map.players[bot.teammate].cities)
    #                     targetPath = BotPathingUtils.get_path_to_targets(
    #                         bot,
    #                         targets,
    #                         0.1,
    #                         preferNeutral=False,
    #                         fromTile=tile)
    #                     if targetPath:
    #                         army.include_path(targetPath)
    #                     bot.viewInfo.add_info_line(f'predict army {army.name} path {str(army.expectedPaths)}')

    #                 path, scrimResult = BotCombatOps.try_find_counter_army_scrim_path(bot, army.expectedPaths[0], allowGeneral=True)
    #                 if path is not None and scrimResult is not None:
    #                     if scrimResult.best_result_state.captured_by_enemy:
    #                         bot.viewInfo.add_info_line(f'scrim says cap by enemy in {str(scrimResult.best_result_state)} @{army.name} {str(tile)} lol')
    #                     elif (bestScrimPath is None
    #                           or bestScrim.best_result_state.calculate_value_int() < scrimResult.best_result_state.calculate_value_int()):
    #                         if scrimResult.net_economy_differential < 0:
    #                             bot.viewInfo.add_info_line(f'scrim @ {str(tile)} bad result, {str(scrimResult)} including anyway as new best scrim')
    #                         else:
    #                             bot.info(
    #                                 f'new best scrim @ {str(tile)} {scrimResult.net_economy_differential:+.1f} ({str(scrimResult)}) {str(path)}')
    #                         bestScrimPath = path
    #                         bestScrim = scrimResult

    #             if curScrim > cutoff:
    #                 break

    #     if bestScrimPath is not None and bestScrim is not None and bestScrim.net_economy_differential > econCutoff:
    #         bot.info(f'Scrim cont ({str(bestScrim)}) {str(bestScrimPath)}')

    #         bot.next_scrimming_army_tile = bestScrimPath.start.next.tile
    #         return BotPathingUtils.get_first_path_move(bot, bestScrimPath)

    #     return None

    # @staticmethod
    # def get_scrim_cached(bot: EklipZBot, friendlyArmies: typing.List[Army], enemyArmies: typing.List[Army]) -> ArmySimResult | None:
    #     key = BotCombatOps.get_scrim_cache_key(bot, friendlyArmies, enemyArmies)
    #     cachedSimResult: ArmySimResult | None = bot.cached_scrims.get(key, None)
    #     return cachedSimResult

    # @staticmethod
    # def get_scrim_cache_key(bot: EklipZBot, friendlyArmies: typing.List[Army], enemyArmies: typing.List[Army]) -> str:
    #     sortedArmies = list(sorted(friendlyArmies, key=lambda a: a.tile))
    #     sortedArmies.extend(list(sorted(enemyArmies, key=lambda a: a.tile)))
    #     key = ''.join([str(a.tile) for a in sortedArmies])
    #     return key

    @staticmethod
    def check_for_attack_launch_move(bot: EklipZBot, outLaunchPlanNegatives: typing.Set[Tile]) -> Move | None:
        if bot.target_player_gather_path is None and not bot.flanking:
            return None
        #
        # cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
        # cycleTurnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)

        if not bot._map.is_low_cost_city_game and not BotTargeting.is_ffa_situation(bot) and bot.player.tileCount < 45:
            if len([t for t in bot.player.tiles if t.army > 1 and t not in bot.target_player_gather_targets]) > 0:
                bot.info(f'Skipping launch because unused tiles')
                return None

        path = BotPathingUtils.get_value_per_turn_subsegment(bot, bot.target_player_gather_path, 1.0, 0.25)
        origPathLength = path.length

        targetPathLength = path.length * 3 // 9 + 1

        if bot.flanking:
            targetPathLength = targetPathLength // 2 + 1

        maxLength = 17
        if bot.timings.cycleTurns > 50:
            maxLength = 34

        targetPathLength = min(maxLength, targetPathLength)
        path = path.get_subsegment(targetPathLength)
        if path.length == 0:
            return None

        val = path.calculate_value(bot.general.player, teams=bot._map.team_ids_by_player_index, ignoreNonPlayerArmy=True)
        logbook.info(f"  value subsegment = {str(path)}")
        timingTurn = (bot._map.turn + bot.timings.offsetTurns) % bot.timings.cycleTurns
        player = bot._map.players[bot.general.player]

        vt = val / path.length + 1
        skipped = []
        while path.length > 1 and path.start.tile.army < vt:
            skipped.append(path.pop_first_move())

        if skipped:
            bot.info(f"Skip {len(skipped)} bad launchmoves below {vt:.1f} ({'|'.join([str(t.source) for t in skipped])})")

        enemyGenAdj = []
        for generalAdj in bot.general.adjacents:
            if bot._map.is_tile_enemy(generalAdj):
                bot.viewInfo.add_targeted_tile(generalAdj)
                enemyGenAdj.append(generalAdj)

        pathWorth = BotStateQueries.get_player_army_amount_on_path(bot, bot.shortest_path_to_target_player, bot.general.player)

        if bot._map.turn >= 50 and bot.timings.in_launch_timing(bot._map.turn) and (
                bot.targetPlayer != -1 or bot._map.remainingPlayers <= 2):
            inAttackWindow = timingTurn < bot.timings.launchTiming + 4
            minArmy = min(player.standingArmy ** 0.9, (player.standingArmy ** 0.72) * 1.7)
            if bot.flanking and pathWorth > 0:
                minArmy = 0

            bot.info(
                f"  T Launch window {inAttackWindow} - minArmy {minArmy}, pathVal {path.value}, timingTurn {timingTurn} < launchTiming + origPathLength {origPathLength} / 3 {bot.timings.launchTiming + origPathLength / 2:.1f}")

            if path is not None and path.length > 0 and pathWorth > minArmy and inAttackWindow and path.start.tile.player == bot.general.player:
                # move = BotPathingUtils.get_first_path_move(bot, path)
                # if BotDefense.is_move_safe_against_threats(bot, move):
                #     logbook.info(
                #         f"  attacking because NEW worth_attacking_target(), pathWorth {pathWorth}, minArmy {minArmy}: {str(path)}")
                #     bot.lastTargetAttackTurn = bot._map.turn
                #     if bot.timings.is_early_flank_launch:
                #         path.start.move_half = True
                #     bot.curPath = path
                #     return move
                bot.info(f'NO LAUNCH, let flow expand cook')

            elif path is not None:
                logbook.info(
                    "  Did NOT attack because NOT pathWorth > minArmy or not inAttackWindow??? pathWorth {}, minArmy {}, inAttackWindow {}: {}".format(
                        pathWorth, minArmy, path.toString(), inAttackWindow))
            else:
                logbook.info("  Did not attack because path was None.")
        else:
            logbook.info("skipped launch because outside launch window")

        return None

    # @staticmethod
    # def try_find_army_out_of_position_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
    #     thresh = bot.targetPlayerObj.standingArmy ** 0.6
    #     logbook.info(f'Checking for out of position tiles with army greater than threshold {thresh:.0f}')
    #     outOfPositionArmies = []
    #     for tile in bot.largePlayerTiles:
    #         distFr = bot.board_analysis.intergeneral_analysis.aMap[tile]
    #         distEn = bot.board_analysis.intergeneral_analysis.bMap[tile]

    #         if tile in bot.board_analysis.extended_play_area_matrix and distEn > distFr:
    #             continue

    #         if tile in bot.board_analysis.core_play_area_matrix and distEn * 2 > distFr:
    #             continue

    #         if tile.army < thresh:
    #             continue

    #         if bot.territories.is_tile_in_friendly_territory(tile):
    #             continue

    #         outOfPositionArmies.append(bot.get_army_at(tile))

    #         if len(outOfPositionArmies) > 5:
    #             break

    #     if len(outOfPositionArmies) == 0:
    #         return None

    #     result = BotCombatOps.get_armies_scrim_result(bot, friendlyArmies=outOfPositionArmies, enemyArmies=BotCombatOps.get_largest_tiles_as_armies(bot, bot.targetPlayer, 7), enemyCannotMoveAway=False)

    #     if result is not None:
    #         friendlyPath, enemyPath = BotCombatOps.extract_engine_result_paths_and_render_sim_moves(bot, result)
    #         if friendlyPath is not None:
    #             move = BotPathingUtils.get_first_path_move(bot, friendlyPath)
    #             bot.info(f'Army out of position scrim {move}')
    #             return move

    #     return None

    @staticmethod
    def try_find_flank_all_in(bot: EklipZBot, hitGeneralAtTurn: int) -> Move | None:
        launchPoint: Move | None = None
        return None

    @staticmethod
    def try_get_cyclic_all_in_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        """Use the cached general hunt instead of an uncommitted cyclic PCST gather."""
        if not (bot.is_all_in_losing or BotStateQueries.is_cyclic_winning_gather_viable(bot)):
            return None
        if not BotProbeHunt.is_enemy_general_unknown(bot):
            return None

        # Tests/test_AllIn.py::AllInTests.test_should_dive_with_wrp_instead_of_cyclic_pcst:
        # Send an existing out-of-position spear into the cached sweep instead of
        # pulling it toward a newly solved gather root. Keep the general and reserves out of the route.
        if not bot.is_all_in_losing and bot.timings.get_turns_left_in_cycle(bot._map.turn) > 30:
            bot.is_winning_gather_cyclic = True
        probe = BotProbeHunt.find_probe(bot, defenseCriticalTileSet)
        if probe is None:
            return None
        skip = BotProbeHunt.get_cached_hunt_skips(bot, defenseCriticalTileSet, probe=probe)
        return BM.BotFfaEndgame.get_cached_hunt_move(bot, bot.targetPlayer, skip, source=probe)

BM.BotCombatOps = BotCombatOps
