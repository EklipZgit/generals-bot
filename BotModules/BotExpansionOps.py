from __future__ import annotations

import EarlyExpandUtils
import ExpandUtils
import DebugHelper
import random
import time
import typing
from collections import deque
from dataclasses import dataclass

import BotModules as BM
import SearchUtils
import logbook

from ArmyAnalyzer import ArmyAnalyzer
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2, get_tile_army_mapmatrix
from BehaviorAlgorithms.ExpansionPlanPersistence import (
    advance_and_revalue_options,
    extract_persisted_option,
    is_leaf_split_schedule,
    LeafSplitPlan,
    PersistedExpansionPlanOption,
    ReinjectedPlanOption,
)
from BehaviorAlgorithms.FlowExpansionCaptureOptimizer import calculate_schedule_arrival_army, calculate_schedule_terminal_unused_army, project_flow_expansion_moves_strict
from BotModules.BotDefenseQueries import BotDefenseQueries
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotTimings import BotTimings
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRendering import BotRendering
from BotModules.BotDefense import BotDefense
from BotModules.BotComms import BotComms
from BotModules.BotCombatOps import BotCombatOps
from BotModules import BotFfaKillGather
from BotModules import BotProbeHunt
from BotModules.BotGeneralSafety import get_reserved_tiles

from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotRepetition import BotRepetition
from BotModules.BotTargeting import BotTargeting
from DangerAnalyzer import ThreatType
from Behavior.ArmyInterceptor import InterceptionOptionInfo, ThreatBlockInfo
from Behavior.ArmyInterceptionModels import GENERAL_CAP_VALUE, NEUTRAL_CAP_VALUE, OWNED_CITY_CAP_VALUE_BONUS, TARGET_CAP_VALUE
from Behavior.OffenseAnalyzer import OffenseAnalyzer, OffensiveThreatOptionInfo
from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpander, ITERATIVE_EXPANSION_EN_CAP_VAL
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from BehaviorAlgorithms.LaunchPlanOption import CommittedFogLaunch, CommittedGatherBranch, FogInterceptLaunchOption, FogLaunchContact, FogLaunchDeadline, LaunchPlanOption
from BehaviorAlgorithms.WrpHuntOption import WrpHuntOption
from Gather import GatherCapturePlan, GatherTreeNode, get_tree_moves
from Gather.GatherCaptureGroupKnapsacker import CORE_SINK_END_OF_ROUND_SPRINT_CYCLE_TURN, CORE_SINK_MEETING_CYCLE_TURNS, EnemyCoreSinkConfig, PlanSolver
from Interfaces import TilePlanInterface
from MapMatrix import MapMatrix, MapMatrixInterface
from Path import Path, MoveListPath
from StrategyModels import ExpansionPotential
from Strategy.RoundProjection import project_round_outcome
from Strategy.WinConditionAnalyzer import WinCondition
from Algorithms import WatchmanRouteUtils
from ViewInfo import TargetStyle, PathColorer
from Models.Move import Move
from base import Colors
from base.client.map import Tile, MapBase

if typing.TYPE_CHECKING:
    from Army import Army
    from bot_ek0x45 import EklipZBot

# Round budget / fog-recency window for offensive-micro discovery: a large friendly
# stack in enemy territory next to a recently-seen enemy stack that could contest it.
OFFENSIVE_MICRO_TURNS: int = 6
# Recapture lines are ordinary enemy captures plus a bounded low-contest-risk premium;
# see ECONOMY_README.md "Recapture lines are cleanup, not a large-army magnet".
RECAPTURE_LINE_CERTAINTY_BONUS_PER_TILE: float = 0.5



@dataclass(slots=True)
class OpportunisticExpansionCandidate:
    """A non-launch expansion plan legal for opportunistic mid-gather execution."""
    option: TilePlanInterface
    move: Move
    requires_commit: bool


@dataclass(frozen=True, slots=True)
class FogAttackForecast:
    lane: tuple[Tile, ...]
    front: int
    origin: int
    departure: int
    army_at: tuple[int, ...]  # Incoming army before fighting the defender at each tile.
    already_moving: bool = False

    def turn_at(self, index: int) -> int:
        return self.departure + index - self.origin


@dataclass(frozen=True, slots=True)
class FogLaunchCoverage:
    rally: Tile
    army: int
    risk: int
    turn: int
    reserved: bool



class BotExpansionOps:
    @staticmethod
    def _add_super_careful_flank_gath_capture_bonuses(bot: EklipZBot, matrix: MapMatrixInterface[float]) -> None:
        pathToCheck = bot.sketchiest_potential_inbound_flank_path
        if pathToCheck is None or bot.targetPlayerObj is None or len(bot.targetPlayerObj.tiles) == 0:
            return
        if bot.enemy_attack_path is not None and bot.likely_kill_push:
            return
        if BotTargeting.is_ffa_situation(bot):
            return
        # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_super_careful_flank_bonuses_skip_when_shortest_path_missing:
        # shortest_path_to_target_player is legitimately None in the window between a mid-turn
        # target-player reset (eg when an FFA target is eliminated and
        # _reset_all_in_state_after_target_player_change clears it) and the next
        # recalculate_player_paths call in perform_move_prep. Without it there is no
        # target-distance baseline to measure flank proximity against, so the super-careful
        # bonus cannot be evaluated and must be skipped.
        if bot.shortest_path_to_target_player is None:
            return

        pathToCheck = pathToCheck.get_subsegment_excluding_trailing_visible()
        if pathToCheck is None or pathToCheck.tail is None:
            return

        winningMassivelyOnArmy = bot.opponent_tracker.winning_on_army(byRatio=1.4) and bot.opponent_tracker.winning_on_economy(byRatio=1.15)
        winningMassivelyOnEcon = bot.opponent_tracker.winning_on_army(byRatio=1.1) and bot.opponent_tracker.winning_on_economy(byRatio=1.4)
        winningInTheMiddle = bot.opponent_tracker.winning_on_army(byRatio=1.25) and bot.opponent_tracker.winning_on_economy(byRatio=1.05, offset=-25)
        winningByEnoughToBeSuperCareful = winningMassivelyOnArmy or winningMassivelyOnEcon or winningInTheMiddle
        flankIsCloserThanThreeFifths = bot.distance_from_general(pathToCheck.tail.tile) < 3 * bot.shortest_path_to_target_player.length // 5
        if not winningByEnoughToBeSuperCareful or not flankIsCloserThanThreeFifths:
            return

        candidateTiles = []
        for tile in pathToCheck.tileList:
            if tile.visible:
                continue
            if tile.isSwamp or SearchUtils.any_where(tile.movable, lambda m: m.isSwamp):
                continue
            candidateTiles.append(tile)

        candidateTiles.sort(key=lambda t: bot.distance_from_general(t))
        for tile in candidateTiles[:4]:
            matrix.raw[tile.tile_index] += 0.08
            if bot.info_render_expansion_matrix_values:
                bot.viewInfo.add_targeted_tile(tile, targetStyle=TargetStyle.TEAL, radiusReduction=14)

    @staticmethod
    def _get_intercept_option_path_key(option: InterceptionOptionInfo) -> tuple:
        return option.path.start.tile.coords, option.path.tail.tile.coords

    @staticmethod
    def _get_condensed_intercept_options_for_info(options: typing.Iterable[InterceptionOptionInfo]) -> typing.List[InterceptionOptionInfo]:
        optionByPathKey: dict[tuple, tuple[InterceptionOptionInfo, InterceptionOptionInfo]] = {}
        for option in options:
            pathKey = BotExpansionOps._get_intercept_option_path_key(option)
            shortestOption, longestOption = optionByPathKey.get(pathKey, (option, option))
            if option.length < shortestOption.length:
                shortestOption = option
            if option.length > longestOption.length:
                longestOption = option
            optionByPathKey[pathKey] = shortestOption, longestOption

        condensedOptions: typing.List[InterceptionOptionInfo] = []
        seenOptions: typing.Set[InterceptionOptionInfo] = set()
        for shortestOption, longestOption in optionByPathKey.values():
            if shortestOption not in seenOptions:
                condensedOptions.append(shortestOption)
                seenOptions.add(shortestOption)
            if longestOption not in seenOptions:
                condensedOptions.append(longestOption)
                seenOptions.add(longestOption)

        # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_condensed_intercept_options_sort_handles_zero_length:
        # length-0 options are legitimate plan members (a Path with a single tile has
        # length == tiles - 1 == 0), so use the same max(length, 1) econ-per-turn
        # denominator as _log_intercept_option_info to keep the info sort from crashing.
        return sorted(condensedOptions, key=lambda option: option.econValue / max(option.length, 1), reverse=True)

    @staticmethod
    def _log_intercept_option_info(bot: EklipZBot, option: InterceptionOptionInfo, useBotInfo: bool) -> None:
        optionInfo = f'opt int {option.econValue / max(option.length, 1):.2f} ({option.econValue:.1f}e/{option.length}t) {option.str_no_vals()}'
        logbook.info(optionInfo)
        if useBotInfo:
            bot.info(optionInfo)

    @staticmethod
    def get_optimal_city_or_general_plan_move(bot: EklipZBot, timeLimit: float = 4.0) -> Move | None:
        calcedThisTurn = False
        if bot._map.turn < 50 and bot._map.is_2v2:
            BotComms.send_2v2_tip_to_ally(bot)

        source = bot.general
        if len(bot.player.cities) > 0:
            sources = [bot.general]
            sources.extend(bot.player.cities)
            source = random.choice(sources)

        if bot._map.turn > 50:
            distMap = BotExpansionOps.get_expansion_weight_matrix(bot, mult=10)
            skipTiles = set()
        else:
            distMap, skipTiles = BotExpansionOps.get_first_25_expansion_distance_priority_map(bot)
        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: the f25 plan
        # BFS treats skipTiles as impassable, which keeps city-expand plans from routing through
        # (and thereby capturing) unattackable revealed enemy land.
        ffaUnattackableTiles = BotStateQueries.get_ffa_unattackable_tiles(bot)
        if len(ffaUnattackableTiles) > 0:
            skipTiles.update(ffaUnattackableTiles)
        displayDistMap = distMap[0] if isinstance(distMap, list) else distMap

        if bot.city_expand_plan is None or len(bot.city_expand_plan.plan_paths) == 0:
            with bot.perf_timer.begin_move_event('optimize_first_25'):
                calcedThisTurn = True
                cutoff = time.perf_counter() + timeLimit
                for tile in bot._map.get_all_tiles():
                    bot.viewInfo.bottomMidLeftGridText.raw[tile.tile_index] = f'dm{displayDistMap.raw[tile.tile_index]:.2f}'
                bot.city_expand_plan = EarlyExpandUtils.optimize_first_25(bot._map, source, distMap, skipTiles=skipTiles, cutoff_time=cutoff, cramped=bot._spawn_cramped)

                totalTiles = bot.city_expand_plan.tile_captures + len(bot.player.tiles)
                if len(skipTiles) > 0 and totalTiles < 17 and bot._map.turn < 50:
                    bot.city_expand_plan = EarlyExpandUtils.optimize_first_25(bot._map, source, distMap, skipTiles=None, cutoff_time=cutoff, cramped=bot._spawn_cramped)

                while bot.city_expand_plan.plan_paths and bot.city_expand_plan.plan_paths[0] is None:
                    bot.city_expand_plan.plan_paths.pop(0)
                if bot._map.turn < 50:
                    BotComms.send_teammate_communication(bot, "I'm planning my start expand here, try to avoid these pinged tiles.", cooldown=50)

        if (
                (
                        bot.city_expand_plan.launch_turn > bot._map.turn
                        or (
                                bot.city_expand_plan.launch_turn < bot._map.turn
                                and not SearchUtils.any_where(
                                    bot.player.tiles,
                                    lambda tile: not tile.isGeneral and SearchUtils.any_where(tile.movable, lambda mv: not mv.isObstacle and tile.army - 1 > mv.army and not bot._map.is_tile_friendly(mv))
                                )
                        )
                )
                and not calcedThisTurn
        ):
            bot.city_expand_plan.tile_captures = EarlyExpandUtils.get_start_expand_captures(
                bot._map,
                bot.city_expand_plan.core_tile,
                bot.city_expand_plan.core_tile.army,
                bot._map.turn,
                bot.city_expand_plan.plan_paths,
                launchTurn=bot.city_expand_plan.launch_turn,
                noLog=False)

            distToGenMap = SearchUtils.build_distance_map_matrix(bot._map, BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=7)[0:3])

            with bot.perf_timer.begin_move_event(f're-check f25 (limit {timeLimit:.3f}'):
                cutoff = time.perf_counter() + timeLimit
                optionalNewExpandPlan = EarlyExpandUtils.optimize_first_25(bot._map, source, distMap, skipTiles=skipTiles, cutoff_time=cutoff, prune_cutoff=bot.city_expand_plan.tile_captures, shuffle_launches=True)
            if optionalNewExpandPlan is not None:
                visited = set(bot._map.players[bot.general.player].tiles)
                for teammate in bot._map.teammates:
                    visited.update(bot._map.players[teammate].tiles)
                visited.update(skipTiles)

                preRecalcCaps = bot.city_expand_plan.tile_captures
                maxPlan = EarlyExpandUtils.recalculate_max_plan(bot.city_expand_plan, optionalNewExpandPlan, bot._map, distToGenMap, displayDistMap, visited, no_log=False)
                bot.viewInfo.add_info_line(f'Recalced a new f25, val {optionalNewExpandPlan.tile_captures} (vs post {bot.city_expand_plan.tile_captures} / pre {preRecalcCaps})')

                if maxPlan == optionalNewExpandPlan:
                    calcedThisTurn = True
                    bot.viewInfo.add_info_line(f'YOOOOO REPLACING OG F25 WITH NEW ONE, {optionalNewExpandPlan.tile_captures} >= {bot.city_expand_plan.tile_captures}')
                    bot.viewInfo.paths.clear()
                    bot.city_expand_plan = optionalNewExpandPlan

        r = 255
        g = 50
        a = 255
        for plan in bot.city_expand_plan.plan_paths:
            r -= 17
            r = max(0, r)
            a -= 10
            a = max(0, a)
            g += 10
            g = min(255, g)

            if plan is None:
                continue

            bot.viewInfo.color_path(
                PathColorer(plan.clone(), r, g, 50, alpha=a, alphaDecreaseRate=5, alphaMinimum=100))

        pingCooldown = 3
        if not bot.teamed_with_bot:
            pingCooldown = 8
        if BotComms.cooldown_allows(bot, "F25 PING COOLDOWN", pingCooldown):
            for plan in bot.city_expand_plan.plan_paths:
                if plan is None:
                    continue
                BotComms.send_teammate_path_ping(bot, plan)

        if bot.city_expand_plan.launch_turn > bot._map.turn:
            bot.info(
                f"Expand plan ({bot.city_expand_plan.tile_captures}) isn't ready to launch yet, launch turn {bot.city_expand_plan.launch_turn}")
            return None

        if len(bot.city_expand_plan.plan_paths) > 0:
            countNone = 0
            for p in bot.city_expand_plan.plan_paths:
                if p is not None:
                    break
                countNone += 1

            if bot._map.turn == bot.city_expand_plan.launch_turn:
                while bot.city_expand_plan.plan_paths[0] is None:
                    bot.viewInfo.add_info_line(f'POPPING BAD EARLY DELAY OFF OF THE PLAN...?')
                    bot.city_expand_plan.plan_paths.pop(0)
            curPath = bot.city_expand_plan.plan_paths[0]
            if curPath is None:
                bot.info(
                    f'Expand plan {bot.city_expand_plan.tile_captures} no-opped until turn {countNone + bot._map.turn} :)')
                bot.city_expand_plan.plan_paths.pop(0)
                return None

            move = BotPathingUtils.get_first_path_move(bot, curPath)
            bot.info(f'Expand plan {bot.city_expand_plan.tile_captures} path move {move}')

            # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: plans built
            # before the reveal (or before a lock change) can contain unattackable enemy tiles;
            # drop the whole path rather than execute a capture we are not allowed to make.
            if move is not None and move.dest.player >= 0 and BotStateQueries.is_tile_ffa_unattackable(bot, move.dest):
                logbook.info(f'FFA_EXCL dropping f25 plan path {curPath} because {move.dest} (p{move.dest.player}) is unattackable')
                bot.city_expand_plan.plan_paths.pop(0)
                return None

            collidedWithEnemyAndWastingArmy = move.source.player != move.dest.player and (move.dest.player != -1 or move.dest.isCity) and move.source.army - 1 <= move.dest.army or move.dest.player in bot._map.teammates
            if move.dest.isMountain:
                collidedWithEnemyAndWastingArmy = True
            if move.dest.isDesert and move.dest not in bot.city_expand_plan.intended_deserts:
                collidedWithEnemyAndWastingArmy = True

            if collidedWithEnemyAndWastingArmy and move.source.player == bot.general.player:
                collisionCapsOrPreventsEnemy = move.source.army == move.dest.army and move.source.army > 2 and move.dest.player not in bot._map.teammates
                if not collisionCapsOrPreventsEnemy:
                    newPath = BotExpansionOps.attempt_first_25_collision_reroute(bot, curPath, move, displayDistMap)
                    if newPath is None:
                        bMap = bot.board_analysis.intergeneral_analysis.bMap
                        bot.board_analysis.intergeneral_analysis.bMap = displayDistMap
                        expansionNegatives = set()
                        if bot.teammate_general is not None:
                            expansionNegatives.update(bot._map.players[bot.teammate_general.player].tiles)
                        expansionNegatives.add(bot.general)
                        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa:
                        # this fallback plan is also non-attack expansion and must respect the ban.
                        ffaUnattackableTiles = BotStateQueries.get_ffa_unattackable_tiles(bot)
                        if len(ffaUnattackableTiles) > 0:
                            expansionNegatives.update(ffaUnattackableTiles)
                        expUtilPlan = ExpandUtils.get_round_plan_with_expansion(
                            bot._map,
                            bot.general.player,
                            bot.targetPlayer,
                            50 - (bot._map.turn % 50),
                            bot.board_analysis,
                            bot.territories.territoryMap,
                            bot.tileIslandBuilder,
                            includeExpansionSearch=True,
                            negativeTiles=expansionNegatives,
                            viewInfo=bot.viewInfo,
                        )

                        path = expUtilPlan.selected_option
                        otherPaths = expUtilPlan.all_paths

                        bot.board_analysis.intergeneral_analysis.bMap = bMap

                        if path is not None:
                            bot.info(f'F25 Exp collided at {str(move.dest)}, falling back to EXP {str(path)}')

                            curPath.pop_first_move()
                            if curPath.length == 0:
                                bot.city_expand_plan.plan_paths.pop(0)

                            return BotPathingUtils.get_first_path_move(bot, path)

                        bot.info(f'F25 Exp collided at {str(move.dest)}, no alternative found. No-opping')

                        curPath.pop_first_move()
                        if curPath.length == 0:
                            bot.city_expand_plan.plan_paths.pop(0)

                        return None

                    bot.viewInfo.add_info_line(
                        f'F25 Exp collided at {str(move.dest)}, capping {str(newPath)} instead.')
                    move = BotPathingUtils.get_first_path_move(bot, newPath)
                    curPath = newPath
                else:
                    bot.info(
                        f'F25 Exp collided at {str(move.dest)}, continuing because collisionCapsOrPreventsEnemy.')

            curPath.pop_first_move()
            if curPath.length == 0:
                bot.city_expand_plan.plan_paths.pop(0)

            return move
        return None


    @staticmethod
    def build_first25_expansion_knapsack_options(
            bot: EklipZBot,
            remainingCycleTurns: int,
            negativeTiles: typing.Set[Tile],
            timeLimit: float,
            isEndOfRoundFallbackPlan: bool = False
    ) -> typing.List[First25ExpansionPlanOption]:
        """
        Flattens the current first-25/city expansion plan into one indivisible
        rest-of-round knapsack candidate, valued with the same capture econ as
        other expansion plans. Unlike get_optimal_city_or_general_plan_move this
        deliberately does not re-optimize an existing plan first: the candidate
        must represent the piggyback plan that reuse would actually lock in,
        while iterative flow supplies the current optimized alternative it has
        to beat. When a continuation resume has no serialized city plan (the
        normal uninterrupted game already has one here), build the same baseline
        plan so the competition still occurs.
        """
        if bot._map.turn < 50 or remainingCycleTurns <= 0:
            return []
        if BotStateQueries.is_still_ffa_and_non_dominant(bot):
            return []

        if bot.city_expand_plan is None or len(bot.city_expand_plan.plan_paths) == 0 or bot.city_capture_plan_last_updated != bot._map.turn:
            if timeLimit < 0.005:
                return []
            source = bot.general
            if len(bot.player.cities) > 0:
                sources = [bot.general]
                sources.extend(bot.player.cities)
                source = random.choice(sources)
            # if bot._map.turn > 50:
            #     distMap = BotExpansionOps.get_expansion_weight_matrix(bot, mult=10)
            #     skipTiles = set()
            # else:
            distMap, skipTiles = BotExpansionOps.get_first_25_expansion_distance_priority_map(bot)
            armyCutoff = max(2, min(20, bot.player.standingArmy ** 0.5 - 2))
            if isEndOfRoundFallbackPlan:
                for tile in bot.player.tiles:
                    if tile != source and tile.army > armyCutoff:
                        skipTiles.add(tile)
                for tile in bot.shortest_path_to_target_player.tileList[5:]:
                    skipTiles.add(tile)
            # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa:
            # the same unattackable-enemy exclusions used by normal F25 construction.
            ffaUnattackableTiles = BotStateQueries.get_ffa_unattackable_tiles(bot)
            if len(ffaUnattackableTiles) > 0:
                skipTiles.update(ffaUnattackableTiles)
            with bot.perf_timer.begin_move_event(f'f25 knapsack cand {timeLimit}'):
                cutoff = time.perf_counter() + timeLimit
                startTurnOverride = bot._map.turn + remainingCycleTurns - min(remainingCycleTurns // 2, 15)
                bot.city_expand_plan = EarlyExpandUtils.optimize_first_25(
                    bot._map, source, distMap, skipTiles=skipTiles, cutoff_time=cutoff, cramped=bot._spawn_cramped, use_global_visited_set=True, override_start_turn=startTurnOverride)
                while bot.city_expand_plan.plan_paths and bot.city_expand_plan.plan_paths[0] is None:
                    bot.city_expand_plan.plan_paths.pop(0)
                bot.city_capture_plan_last_updated = bot._map.turn

        cityPlan = bot.city_expand_plan
        if cityPlan is None or len(cityPlan.plan_paths) == 0:
            return []

        moveOptions = []
        for planPathStartIdx in range(0, len(cityPlan.plan_paths)):
            moves: typing.List[Move | None] = []
            econValue = 0.0
            turnsUsed = 0
            visited = set()
            source = cityPlan.core_tile

            for planPath in cityPlan.plan_paths[planPathStartIdx:]:
                if turnsUsed >= remainingCycleTurns:
                    continue
                if planPath is None:
                    moves.append(None)
                    turnsUsed += 1
                    continue

                lastTile = source
                for tile in planPath.tileList[1:]:
                    moves.append(Move(lastTile, tile))

                    lastTile = tile
                    turnsUsed += 1
                    if tile.tile_index in visited:
                        continue
                    visited.add(tile.tile_index)

                    capped = False
                    if bot._map.is_tile_friendly(tile):
                        if tile == source:
                            continue
                    elif tile.isNeutral:
                        econValue += 1.0
                        capped = True
                    else:
                        # enemy
                        econValue += ITERATIVE_EXPANSION_EN_CAP_VAL
                        capped = True

                    if capped:
                        option = First25ExpansionPlanOption(
                            moves.copy(),
                            remainingCycleTurns,
                        )
                        option.econValue = econValue

                        moveOptions.append(option)
                        # The user-facing knapsack-input row mirrors the FE/OM/intercept rows: value density,
                        # total value/turns, and the first-segment army-use evidence that priced the reuse.
                        bot.viewInfo.add_info_line(
                            f'opt @{planPathStartIdx} f25 {econValue / max(option.length, 1):.2f} ({econValue:.1f}e/{option.length}t) + {tile}')

        for planPath in cityPlan.plan_paths:
            if planPath is None or planPath.length == 0:
                continue
            bot.viewInfo.color_path(
                PathColorer(planPath.clone(), *Colors.ORANGE, alpha=190, alphaDecreaseRate=5, alphaMinimum=110),
                renderOnBottom=True)

        return moveOptions

    @staticmethod
    def commit_first25_expansion_plan(bot: EklipZBot, path: First25ExpansionPlanOption, move: Move) -> Move:
        """
        Commits a knapsack-selected whole F25 plan exactly like the legacy reuse
        branch did: play the first move now, store the remaining move list in
        curPath, and clear city_expand_plan so later turns continue the selected
        route instead of re-proposing the same plan as a parallel candidate.
        """
        remainder = path.clone()
        if remainder.get_first_move() is not None:
            remainder.pop_first_move()
        bot.curPath = remainder if remainder.length > 0 else None
        bot.city_expand_plan = None
        bot.info(f'Optimal Expansion F25 piggyback {move}')
        bot.info(f'F25PLAN {remainder}')
        return move

    @staticmethod
    def try_find_main_timing_expansion_move_if_applicable(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        if bot.is_all_in_losing:
            return None

        turnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        value = bot.expansion_plan.cumulative_econ_value
        cutoffVt = 1.5
        haveFullExpPlanAlready = False
        # Tests/test_Expansion.py::ExpansionTests.test_should_not_expand_then_launch_with_same_army:
        # EXP AVAIL displays physical capture counts, but these legacy capacity heuristics are
        # calibrated in enemy-capture value-equivalent units for value-bearing intercept/city segments.
        if (
                bot.expansion_plan.turns_used >= turnsLeft - bot.player.cityCount * 2
                and bot.expansion_plan.enemy_capture_value_equivalents > bot.expansion_plan.neut_tiles_captured // 3
                and bot.expansion_plan.enemy_capture_value_equivalents * 2 + bot.expansion_plan.neut_tiles_captured > turnsLeft - 2
                and value / turnsLeft > cutoffVt
                and BotTimings.calculate_greedy_turns_available(bot) > 0
                and bot.last_leaf_gather_move is not None
                and bot.last_leaf_gather_move.dest in bot.target_player_gather_targets
        ):
            haveFullExpPlanAlready = True

        # haveFullExpPlanAlready = False

        havePotentialIntercept = bot.expansion_plan.includes_intercept
        fogLaunch = any(isinstance(option, FogInterceptLaunchOption) for option in bot.expansion_plan.all_paths)

        if haveFullExpPlanAlready or havePotentialIntercept or fogLaunch or ((bot.curPath is None or bot.curPath.start is None or bot.curPath.start.next is None) and not bot.defend_economy or bot._map.turn < 100):
            expNegs = set(defenseCriticalTileSet)
            logbook.info(f'DEFENSE_NEG_COPY context=main_timing_expansion source=defenseCriticalTileSet copiedTiles={[str(t) for t in expNegs]}')
            # BotCombatOps.check_for_attack_launch_move is a no-op (its launch branch is
            # commented out); launches are now FlowExpansion LaunchPlanOption candidates
            # valued and timed inside try_find_expansion_move instead.

            with bot.perf_timer.begin_move_event("try_find_expansion_move main timing"):
                timeLimit = min(BotTimings.get_remaining_move_time(bot), bot.expansion_full_time_limit)
                move = BotExpansionOps.try_find_expansion_move(bot, expNegs, timeLimit, forceBypassLaunch=haveFullExpPlanAlready or havePotentialIntercept)

            if move is not None:
                if not bot.timings.in_expand_split(bot._map.turn) and haveFullExpPlanAlready and not fogLaunch:
                    cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
                    bot.viewInfo.add_info_line(f'MOVED SPLIT BECAUSE EXP {value}v/{bot.expansion_plan.turns_used}t {value/bot.expansion_plan.turns_used:.1f} > {cutoffVt}')
                    bot.timings.launchTiming = max(20, cycleTurn)
                    bot.timings.splitTurns = cycleTurn
                return move

        return None

    @staticmethod
    def try_find_expansion_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile], timeLimit: float, forceBypassLaunch: bool = False, overrideTurns: int = -1) -> Move | None:
        skipForAllIn = bot.is_all_in_losing or bot.all_in_city_behind

        ordinaryExpansionAllowed = forceBypassLaunch or bot.timings.in_expand_split(bot._map.turn) or overrideTurns >= 0
        fogLaunch = (bot.expansion_plan is not None
                     and bot.expansion_plan.calculated_turn == bot._map.turn
                     and any(isinstance(option, FogInterceptLaunchOption) for option in bot.expansion_plan.all_paths))
        if not ordinaryExpansionAllowed and not fogLaunch:
            return None

        if bot.targetPlayer != -1 and BotStateQueries.is_still_ffa_and_non_dominant(bot):
            if bot.opponent_tracker.winning_on_army(byRatio=1.1) and bot.opponent_tracker.winning_on_economy(byRatio=1.1) and bot.targetPlayerObj.aggression_factor > 30:
                bot.info("beating FFA player exp bypass")
                return None

            if bot.opponent_tracker.winning_on_army(byRatio=1.3, offset=-30):
                bot.info("crushing FFA player exp bypass")
                return None

        if bot.defend_economy and (not fogLaunch or not isinstance(bot.expansion_plan.selected_option, FogInterceptLaunchOption)):
            bot.viewInfo.add_info_line(
                f"skip exp bc self.defendEconomy ({bot.defend_economy})")
            return None

        if skipForAllIn:
            bot.viewInfo.add_info_line(
                f"skip exp bc self.all_in_counter ({bot.all_in_losing_counter}) / skipForAllIn {skipForAllIn} / is_all_in_army_advantage {bot.is_all_in_army_advantage}")
            return None

        expansionNegatives = defenseCriticalTileSet.copy()
        logbook.info(f'DEFENSE_NEG_COPY context=try_find_expansion_move source=defenseCriticalTileSet copiedTiles={[str(t) for t in expansionNegatives]}')
        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: expansion is a
        # non-attack producer, so it must neither capture nor path through tiles owned by
        # unattackable revealed enemies (crossing their land is only allowed on attack paths
        # toward the locked target, which do not come from the expansion planner).
        ffaUnattackableTiles = BotStateQueries.get_ffa_unattackable_tiles(bot)
        if len(ffaUnattackableTiles) > 0:
            logbook.info(f'FFA_EXCL expansion banning {len(ffaUnattackableTiles)} tiles of unattackable players')
            expansionNegatives.update(ffaUnattackableTiles)
        splitTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
        if (
            # (
            #     not forceBypassLaunch
            #     and splitTurn < bot.timings.launchTiming
            #     and bot._map.turn > 50
            # )
            # or
            (
                bot.target_player_gather_path is not None
                and bot.target_player_gather_path.start.tile in expansionNegatives
            )
        ):
            bot.viewInfo.add_info_line(
                f"splitTurn {splitTurn} < launchTiming {bot.timings.launchTiming}...?")
            for tile in bot.target_player_gather_targets:
                if bot._map.is_tile_friendly(tile) and tile not in expansionNegatives:
                    logbook.info(f'DEFENSE_NEG_ADD context=try_find_expansion_move source=target_player_gather_targets tile={tile}')
                    expansionNegatives.add(tile)

        tilesWithArmy = SearchUtils.where(
            bot._map.players[bot.general.player].tiles,
            filter_func=lambda t: (
                    (t.army > 2 or SearchUtils.any_where(t.movable, lambda mv: not bot._map.is_tile_friendly(mv) and t.army - 1 > mv.army))
                    and not t.isCity
                    and not t.isGeneral
            )
        )

        if (
                (
                        bot.city_expand_plan is not None
                        or (
                                len(tilesWithArmy) == 0
                        )
                )
                and (bot.expansion_plan.turns_used < bot.timings.get_turns_left_in_cycle(bot._map.turn)
                    # Tests/test_Expansion.py::ExpansionTests.test_should_not_expand_then_launch_with_same_army:
                    # preserve the legacy capacity units without presenting them as physical tile captures.
                    or (2 * bot.expansion_plan.enemy_capture_value_equivalents) + bot.expansion_plan.neut_tiles_captured < bot.timings.get_turns_left_in_cycle(bot._map.turn) - 4
                        # or bot.expansion_plan is None
                    )
                and not BotStateQueries.is_still_ffa_and_non_dominant(bot)
                # Tests/test_Expansion.py::ExpansionTests.test_should_use_flow_expansion_over_inefficient_f25_reuse:
                # with iterative flow the whole F25 reuse plan must compete as a valued knapsack
                # candidate instead of pre-empting the already-solved expansion plan by call order.
                # The legacy direct-reuse branch remains only for non-flow expansion configurations.
                and not bot.expansion_use_iterative_flow
        ):
            remainingTime = BotTimings.get_remaining_move_time(bot)
            with bot.perf_timer.begin_move_event(f'EXP - first25 reuse - {remainingTime:.4f}'):
                move = BotExpansionOps.get_optimal_city_or_general_plan_move(bot, timeLimit=remainingTime)
                if move is not None and (move.source.army == 1 or move.source.player != bot.general.player):
                    bot.city_expand_plan = None
                    bot.info(f'Aborting bad city_expand_plan reuse move {move}')
                else:
                    if bot._map.turn < bot.city_expand_plan.launch_turn:
                        bot.info(f'Optimal Expansion F25 piggyback wait {move}')
                        return None

                    bot.info(f'Optimal Expansion F25 piggyback {move}')

                    moveListPath = MoveListPath([])

                    for planPath in bot.city_expand_plan.plan_paths:
                        if planPath is None:
                            moveListPath.add_next_move(None)
                            continue
                        for m in planPath.get_move_list():
                            moveListPath.add_next_move(m)

                    bot.curPath = moveListPath if moveListPath.get_first_move() is not None else None
                    bot.city_expand_plan = None

                    bot.info(f'F25PLAN {moveListPath}')
                    return move

        BotExpansionOps._add_expansion_threat_negs(bot, expansionNegatives)
        # The quick-expansion check in bot_ek0x45 rebuilds timings AFTER building
        # the plan, so a plan built earlier THIS turn can carry a stale scheduled
        # launch turn. ExpansionPotential.launch_start_turn captures the schedule
        # at build time (same-turn ephemeral metadata, never serialized); a
        # mismatch against the live schedule means timings moved and the plan
        # must rebuild once so launch candidates re-rank against current timing.
        planBefore = bot.expansion_plan
        launchTimingStale = (
            planBefore is not None
            and planBefore.calculated_turn == bot._map.turn
            and planBefore.launch_start_turn is not None
            and planBefore.launch_start_turn != BotExpansionOps.get_scheduled_launch_turn(bot))
        if (timeLimit > 0.05 or bot.expansion_plan is None or bot.expansion_plan.calculated_turn != bot._map.turn or launchTimingStale
                or (fogLaunch and not planBefore.plan_tiles.isdisjoint(expansionNegatives))):
            bot.expansion_plan = BotExpansionOps.build_expansion_plan(bot, timeLimit, expansionNegatives, pathColor=(50, 30, 255), overrideTurns=overrideTurns)
        else:
            bot.info(f"Skipping expansion plan build because timeLimit is {timeLimit}, reusing quick expand plan")

        path = bot.expansion_plan.selected_option
        allPaths = bot.expansion_plan.all_paths
        fogLaunch = any(isinstance(option, FogInterceptLaunchOption) for option in allPaths)
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
        # Continuing a certified contact bid is not ordinary expansion despite defense-economy timing.
        if (not ordinaryExpansionAllowed and not fogLaunch) or (bot.defend_economy and not isinstance(path, FogInterceptLaunchOption)):
            return None

        expansionNegStr = " | ".join([str(t) for t in expansionNegatives])

        # Check if we have delayed intercepts waiting - if so, don't execute the plan's selected_option
        # because it needs to be delayed. The intercept is queued in intercept_waiting and will be
        # handled separately by the defense/threat handling code.
        if bot.expansion_plan.intercept_waiting:
            bot.info(f"Skipping expansion move because intercept_waiting has {len(bot.expansion_plan.intercept_waiting)} delayed intercepts")
            return None

        if path:
            pathMove = path.get_first_move()
            if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                logbook.warning(
                    f'BOT_EXP_EXEC_CANDIDATE selected_first={pathMove} '
                    f'srcArmy={pathMove.source.army if pathMove is not None else None} '
                    f'destPlayer={pathMove.dest.player if pathMove is not None else None} '
                    f'destArmy={pathMove.dest.army if pathMove is not None else None} '
                    f'path={path} allPaths={len(allPaths)} includesIntercept={bot.expansion_plan.includes_intercept}'
                )
            inLaunchSplit = bot.timings.in_launch_split(bot._map.turn)
            # A selected LaunchPlanOption is never swapped away: its launch_turn gate was
            # already enforced by the ranker, and swapping would strand the committed
            # general-origin route. For non-launch general-source picks, the legacy swap
            # now chooses the first NON-launch alternative with a first move so a launch
            # sitting in all_paths cannot bypass timing via this shortcut.
            if (not isinstance(path, LaunchPlanOption)
                    and pathMove.source.isGeneral and not inLaunchSplit and not fogLaunch
                    and len(allPaths) > 1 and not bot.expansion_plan.includes_intercept):
                swapPath = None
                for altPath in allPaths:
                    if altPath is path or isinstance(altPath, (LaunchPlanOption, WrpHuntOption)):
                        continue
                    if altPath.get_first_move() is not None:
                        swapPath = altPath
                        break
                if swapPath is not None:
                    if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                        logbook.warning(
                            f'BOT_EXP_EXEC_SWAP_GENERAL_SOURCE old_first={pathMove} '
                            f'new_first={swapPath.get_first_move()} old_path={path} new_path={swapPath}'
                        )
                    path = swapPath

            move = path.get_first_move()
            if BotStateQueries.is_all_in(bot) and move.move_half:
                bot.viewInfo.add_info_line(f'because we\'re all in, will NOT move-half...')
                move.move_half = False
            if BotPathingUtils.is_move_safe_valid(bot, move):
                if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                    logbook.warning(
                        f'BOT_EXP_EXEC_RETURN move={move} srcArmy={move.source.army} '
                        f'destPlayer={move.dest.player} destArmy={move.dest.army} path={path}'
                    )
                bot.info(
                    f"EXP {path.econValue:.2f}/{path.length}t {move} neg ({expansionNegStr})")
                if isinstance(path, First25ExpansionPlanOption):
                    # A knapsack-selected F25 plan is an indivisible multi-turn commitment;
                    # serialize the remainder into curPath exactly as legacy reuse did.
                    return BotExpansionOps.commit_first25_expansion_plan(bot, path, move)
                if isinstance(path, LaunchPlanOption):
                    # Launch options execute by committing the serialized curPath so the
                    # route progresses normally on later turns instead of restarting
                    # from the general each turn.
                    return BotExpansionOps.commit_launch(bot, path, move)
                return move
            else:
                if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                    logbook.warning(
                        f'BOT_EXP_EXEC_UNSAFE move={move} srcArmy={move.source.army} '
                        f'destPlayer={move.dest.player} destArmy={move.dest.army} path={path}'
                    )
                bot.info(
                    f"NOT SAFE EXP {path.econValue:.2f}/{path.length}t {move} neg ({expansionNegStr})")

        elif len(allPaths) > 0:
            bot.info(
                f"Exp had no paths, wait? neg {expansionNegStr}")
            return None
        else:
            bot.info(
                f"Exp move not found...? neg {expansionNegStr}")
        return None

    @staticmethod
    def get_defensive_flow_path(bot: EklipZBot) -> Path | None:
        """
        Returns a stable forward path along the threatened home corridor for iterative
        flow expansion, or None when no corridor-compatible state exists.

        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_attack_early_without_gather_repetition
        (QaFHRLrxn t213 import) plus UnitTests/test_BotExpansionOps.py::
        BotExpansionOpsDefensiveFlowPathTests: BotDefense.likely_kill_push flickers as our
        own gathered army grows, which made the main-expansion gate alternate between
        skipping and entering flow expansion and let gather/flow pull the stack back off
        the defensive corridor (repeated 5,17 source tile, first qualifying enemy-land
        attack only at t237 vs the t222 proof line). This corridor is gated on the same
        enemy path-density evidence that sets likely_kill_push but deliberately does NOT
        gate on our own army amount, so it stays stable through that flicker. It is only
        consumed as constrainedFlowPaths, which constrains OUTGOING island arcs from
        corridor source islands (OrToolsFlowDirectionFinder._build_flow_path_island_constraints)
        while inbound reinforcements and forward captures remain allowed.
        """
        if not bot.expansion_use_iterative_flow:
            return None
        enemyAttackPath = bot.enemy_attack_path
        if enemyAttackPath is None:
            return None
        if bot.targetPlayer is None or bot.targetPlayer < 0:
            return None
        shortestPath = bot.shortest_path_to_target_player
        if shortestPath is None:
            return None
        if BotStateQueries.is_all_in(bot):
            return None
        if BotTargeting.is_ffa_situation(bot):
            return None

        if not bot.likely_kill_push:
            if bot.opponent_tracker.did_player_already_attack_this_round(bot.targetPlayer):
                return None
            # Mirror the exact path-density evidence used by
            # BotModules/BotDefense.py::check_should_defend_economy_based_on_cycle_behavior
            # so the corridor activates on the same threat signal that sets
            # likely_kill_push, without gating on our own army amount.
            halfDist = shortestPath.length - shortestPath.length // 2
            enPath = enemyAttackPath.get_subsegment(halfDist + 2, end=True)
            enemyAttackPathEnOrFogTiles = sum([1.25 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army > 2])
            enemyAttackPathEnOrFogTiles += sum([0.95 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army == 2])
            enemyAttackPathEnOrFogTiles += sum([0.55 for t in enPath.tileList if (bot._map.is_tile_on_team_with(t, bot.targetPlayer) or not t.visible) and t.army <= 1])
            if enemyAttackPathEnOrFogTiles <= halfDist // 2:
                return None

        # enemy_attack_path runs enemy-general -> our-general, so reversed order is the
        # forward defensive flow direction (our side -> enemy). Keep the contiguous
        # friendly-team prefix plus the first nonfriendly endpoint, then stop: this
        # constrains only friendly outgoing sources, never enemy-owned outgoing arcs.
        reversedTiles = list(reversed(enemyAttackPath.tileList))
        if len(reversedTiles) == 0 or not bot._map.is_tile_friendly(reversedTiles[0]):
            return None
        defensivePath = Path()
        defensivePath.add_next(reversedTiles[0])
        for tile in reversedTiles[1:]:
            defensivePath.add_next(tile)
            if not bot._map.is_tile_friendly(tile):
                break
        if defensivePath.length < 1:
            return None
        return defensivePath

    @staticmethod
    def _build_flow_leaf_capture_options(
            map: MapBase,
            captureLeafMoves: typing.Iterable[Move],
            turns: int,
            negativeTiles: typing.AbstractSet[Tile],
            offensiveMicroSources: typing.AbstractSet[Tile],
            bonusMatrix: MapMatrixInterface[float],
            armyMatrix: MapMatrixInterface[int],
            allowHalf: bool,
    ) -> list[Path]:
        """Build one-hop leaf bids and affordable ordered splits for the Flow knapsack."""
        plans: list[Path] = []
        leavesBySource: dict[Tile, dict[Tile, Path]] = {}
        armyRaw = armyMatrix.raw
        bonusRaw = bonusMatrix.raw
        canSplit = allowHalf and turns >= 2

        def army_at(tile: Tile) -> int:
            """Read the same defender belief the Flow graph uses."""
            return armyRaw[tile.tile_index]

        for leafMove in captureLeafMoves:
            source, dest = leafMove.source, leafMove.dest
            if (source in negativeTiles or dest in negativeTiles
                    or source in offensiveMicroSources or dest in offensiveMicroSources
                    or dest not in source.movable):
                continue
            sourceArmy = armyRaw[source.tile_index]
            defender = armyRaw[dest.tile_index]
            fullSend = sourceArmy - 1
            if fullSend <= defender:
                continue
            halfSend = Tile.get_move_half_amount(sourceArmy)
            moveHalf = allowHalf and leafMove.move_half and halfSend > defender
            leafPath = Path((halfSend if moveHalf else fullSend) - defender)
            leafPath.add_next(source)
            leafPath.add_next(dest, move_half=moveHalf)
            leafPath.econValue = (ITERATIVE_EXPANSION_EN_CAP_VAL if dest.player != -1 else 1.0) + bonusRaw[dest.tile_index]
            plans.append(leafPath)
            if canSplit and not dest.isGeneral:
                leavesBySource.setdefault(source, {})[dest] = leafPath

        # Tests/test_Expansion.py::ExpansionTests.test_should_split_to_make_proper_use_of_leafmoves:
        # group once by source. Four distinct grid neighbors bound each local
        # sort and each of the six pairs, so this stays O(N) in leaf moves.
        for source, leaves in leavesBySource.items():
            if len(leaves) < 2:
                continue
            destinations = sorted(leaves, key=lambda tile: (-leaves[tile].econValue, tile.tile_index))
            for i, first in enumerate(destinations):
                for second in destinations[i + 1:]:
                    for head, followup in ((first, second), (second, first)):
                        if not leaves[head].start.move_half:
                            continue
                        splitPath = LeafSplitPlan([Move(source, head, True), Move(source, followup)])
                        if project_flow_expansion_moves_strict(
                                splitPath.get_move_list(), map.player_index, map, army_at, turns, set()) is None:
                            continue
                        splitPath.econValue = leaves[head].econValue + leaves[followup].econValue
                        plans.append(splitPath)
                        break
        return plans

    @staticmethod
    def build_expansion_plan(
            bot: EklipZBot,
            timeLimit: float,
            expansionNegatives: typing.Set[Tile],
            pathColor: typing.Tuple[int, int, int],
            overrideTurns: int = -1,
            includeExtraGenAndCityArmy: bool = False,
            skip_remaining_time_check: bool = False,
            includeNeutralCityCapture: bool = True,
            logDeferredLaunchDecision: bool = True,
            huntOption: WrpHuntOption | None = None,
    ) -> ExpansionPotential:
        """
        @param includeNeutralCityCapture: when False, omit only the neutral-city
        capture option (bot.city_capture_plan_option, or quick-kill whose target is
        neutral); used by the CITY_ROUND_OPPORTUNITY_COST affordability rebuild in
        Tests/test_CityRoundDecisions.py::test_should_expand_instead_of_committing_to_slow_neutral_city_t115
        @param logDeferredLaunchDecision: when False, suppress the EXP LAUNCH DEFER
        decision line; used by the CITY_ROUND_OPPORTUNITY_COST affordability probe
        whose plan may be discarded - the outermost build emits the line exactly
        once on whichever plan is finally returned.
        """
        territoryMap = bot.territories.territoryMap

        numDanger = 0
        for tile in bot.general.movable:
            if (bot._map.is_tile_enemy(tile)
                    and tile.army > 5):
                numDanger += 1
                if tile.army > bot.general.army - 1:
                    numDanger += 1
        if numDanger > 1:
            if bot.general not in expansionNegatives:
                logbook.info(f'DEFENSE_NEG_ADD context=build_expansion_plan source=general_adjacent_danger tile={bot.general} numDanger={numDanger}')
                expansionNegatives.add(bot.general)

        for tile in bot.blocking_tile_info.keys():
            if tile not in expansionNegatives:
                logbook.info(f'DEFENSE_NEG_ADD context=build_expansion_plan source=blocking_tile_info tile={tile}')
                expansionNegatives.add(tile)

        remainingCycleTurns = bot.timings.cycleTurns - bot.timings.get_turn_in_cycle(bot._map.turn)
        if overrideTurns > -1:
            remainingCycleTurns = overrideTurns

        if bot.city_expand_plan is not None and len(bot.city_expand_plan.plan_paths) == 0:
            bot.city_expand_plan = None

        with bot.perf_timer.begin_move_event(f'optimal_expansion'):
            bonusCapturePointMatrix = BotExpansionOps.get_expansion_weight_matrix(bot)

            remainingMoveTime = BotTimings.get_remaining_move_time(bot)
            timeLimitBeforeMinimum = timeLimit
            if remainingMoveTime < timeLimit and not DebugHelper.IS_DEBUGGING and not skip_remaining_time_check:
                timeLimitBeforeMinimum = remainingMoveTime
                timeLimit = remainingMoveTime
                if remainingMoveTime < 0.05:
                    timeLimit = 0.05

            if bot.teammate_general is not None:
                if bot.teammate_general not in expansionNegatives:
                    logbook.info(f'DEFENSE_NEG_ADD context=build_expansion_plan source=teammate_general tile={bot.teammate_general}')
                    expansionNegatives.add(bot.teammate_general)

                for army in bot.armyTracker.armies.values():
                    if army.player in bot._map.teammates and army.last_moved_turn > bot._map.turn - 3:
                        if army.tile not in expansionNegatives:
                            logbook.info(f'DEFENSE_NEG_ADD context=build_expansion_plan source=teammate_recent_army tile={army.tile} army={army} lastMovedTurn={army.last_moved_turn}')
                            expansionNegatives.add(army.tile)

                if bot.threat is not None and bot.threat.turns < 2 and bot.threat.path.tail.tile == bot.general:
                    if bot.general not in expansionNegatives:
                        logbook.info(f'DEFENSE_NEG_ADD context=build_expansion_plan source=immediate_general_threat tile={bot.general} threatTurns={bot.threat.turns}')
                        expansionNegatives.add(bot.general)

            interceptOptionsSet: typing.Set[TilePlanInterface] = set()
            addlOptions: typing.List[TilePlanInterface] = []
            interceptOptionsToLog: typing.List[InterceptionOptionInfo] = []
            for threatTile, interceptPlan in bot.intercept_plans.items():
                for turns, option in interceptPlan.intercept_options.items():
                    if option.turns + option.requiredDelay > remainingCycleTurns:
                        continue
                    option = option.clone()
                    # TODO this is a hack lol. See if we can split instead? or something?
                    if option.path.start.tile in bot.cityAnalyzer.owned_contested_cities:
                        option.econValue -= 20
                    addlOptions.append(option)
                    interceptOptionsSet.add(option)
                    interceptOptionsToLog.append(option)

            # Only the QK screen itself can offer kill routes; a cached safe-dive
            # analysis is not permission to add its unpublished alternatives.
            omOptionsBySource: dict[Tile, list[OffensiveThreatOptionInfo]] = {}
            for option in bot.offense_evasion_options:
                if option.length + option.requiredDelay <= remainingCycleTurns:
                    omOptionsBySource.setdefault(option.path.start.tile, []).append(option)

            BotExpansionOps._discover_offensive_micro(bot, expansionNegatives)
            # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_expandable_tiles:
            # an OM source may only be reserved out of FlowExpansion when the micro plan is the
            # stack's best use - a kill-threat screen, or a blocker at least as large as the
            # stack. A stack strictly larger than every blocker keeps its FE eligibility so its
            # OM options and flow options compete directly in the knapsack instead of the OM
            # reservation silently spending the tile. omAllSources still feeds scout-option
            # negatives so already-analyzed OM sources are not scouted twice.
            omAllSources = set(bot.offense_micro_results)
            omExcludedFromFeSources: set[Tile] = set()
            for source in sorted(bot.offense_micro_results, key=lambda tile: tile.tile_index):
                result = bot.offense_micro_results[source]
                isKillThreatSource = (
                    result.safe_kill_paths is not None
                    or any(option.is_kill_threat for option in result.options)
                    or any(option.path.start.tile == source and option.is_kill_threat
                           for option in bot.offense_evasion_options))
                if isKillThreatSource:
                    omExcludedFromFeSources.add(source)
                    bot.viewInfo.add_info_line(f'OM blocking {source} as OM-Only: kill threat (FE cannot flow this tile)')
                elif result.max_blocker_army >= source.army:
                    omExcludedFromFeSources.add(source)
                    bot.viewInfo.add_info_line(f'OM blocking {source} as OM-Only: blk {result.max_blocker_army}>={source.army} (FE cannot flow this tile)')
                else:
                    bot.viewInfo.add_info_line(f'OM allowing {source} to also FE: {source.army}>{result.max_blocker_army}')
            for source, result in bot.offense_micro_results.items():
                for option in result.options:
                    if (not option.is_kill_threat
                            and option.length + option.requiredDelay <= remainingCycleTurns
                            and option.tileSet.isdisjoint(expansionNegatives)):
                        omOptionsBySource.setdefault(source, []).append(option)

            for source in sorted(omOptionsBySource, key=lambda tile: tile.tile_index):
                candidates = omOptionsBySource[source]
                addlOptions.extend(candidates)
                densest = max(candidates, key=lambda option: (option.econValue / max(1, option.length), option.econValue))
                for option in candidates:
                    optionInfo = f'opt OM {option.econValue / max(option.length, 1):.2f} ({option.econValue:.1f}e/{option.length}t) {option.str_no_vals()}'
                    if option is densest:
                        bot.viewInfo.add_info_line(optionInfo)
                    else:
                        logbook.info(optionInfo)
            addlOptions.extend(BotExpansionOps._get_offensive_scout_options(bot, expansionNegatives | omAllSources, remainingCycleTurns))
            botInfoInterceptOptions = set(BotExpansionOps._get_condensed_intercept_options_for_info(interceptOptionsToLog))
            i = 0
            for option in interceptOptionsToLog:
                i += 1
                BotExpansionOps._log_intercept_option_info(bot, option, option in botInfoInterceptOptions and i < 9)
            # only omit the city capture option when its actual target is neutral;
            # an enemy-city capture option must still be offered either way.
            if bot.city_capture_plan_option is not None and (
                    includeNeutralCityCapture
                    or not BotExpansionOps._option_targets_neutral_tile(bot.city_capture_plan_option)):
                addlOptions.append(bot.city_capture_plan_option)
                bot.info(f'opt ntCity {bot.city_capture_plan_option.econValue / max(bot.city_capture_plan_option.length, 1):.2f} ({bot.city_capture_plan_option.econValue:.1f}e/{bot.city_capture_plan_option.length}t) {str(bot.city_capture_plan_option)}')
            contestCityPlanOption = bot.contest_city_plan_option
            if contestCityPlanOption is not None:
                addlOptions.append(contestCityPlanOption)
                bot.info(f'opt enCity {contestCityPlanOption.econValue / max(contestCityPlanOption.length, 1):.2f} ({contestCityPlanOption.econValue:.1f}e/{contestCityPlanOption.length}t) {str(contestCityPlanOption)}')
            # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
            # doomed/recapture city gathers compete by the same econ-per-turn knapsack
            # evaluation as every other city capture instead of winning through defense call order.
            for recapturePlanOption in bot.contested_city_recapture_plan_options:
                addlOptions.append(recapturePlanOption)
                bot.info(f'opt recapCity {recapturePlanOption.econValue / max(recapturePlanOption.length, 1):.2f} ({recapturePlanOption.econValue:.1f}e/{recapturePlanOption.length}t) {str(recapturePlanOption)}')
            # only omit the quick-kill option when its actual target is also neutral
            if bot.quick_kill_city_plan_option is not None and (
                    includeNeutralCityCapture
                    or not BotExpansionOps._option_targets_neutral_tile(bot.quick_kill_city_plan_option)):
                opt = bot.quick_kill_city_plan_option
                if bot.quick_kill_city_plan_option.length > bot._map.remainingCycleTurns:
                    shortOpt = BotPathingUtils.get_truncated_expansion_option(bot.quick_kill_city_plan_option, bot._map.remainingCycleTurns)
                    addlOptions.append(shortOpt)
                    bot.info(f'opt quickKillCityShort {bot.quick_kill_city_plan_option.econValue / max(bot.quick_kill_city_plan_option.length, 1):.2f} ({bot.quick_kill_city_plan_option.econValue:.1f}e/{bot.quick_kill_city_plan_option.length}t) -> {shortOpt.econValue / max(shortOpt.length, 1):.2f} ({shortOpt.econValue:.1f}e/{shortOpt.length}t)')
                else:
                    addlOptions.append(opt)
                    bot.info(f'opt quickKillCity {bot.quick_kill_city_plan_option.econValue / max(bot.quick_kill_city_plan_option.length, 1):.2f} ({bot.quick_kill_city_plan_option.econValue:.1f}e/{bot.quick_kill_city_plan_option.length}t) {str(bot.quick_kill_city_plan_option)}')

            # FFA (>2 living teams) certified kill-gather option. Offered into the SAME
            # external-option/knapsack path as city/interception options so normal flow
            # selection chooses it; process_selected_plan commits it only if selected.
            # Tests/test_FFA.py::FFATests.test_should_all_in_nearby_players_as_fast_as_possible
            for ffaOption in BotFfaKillGather.prepare_options(bot, expansionNegatives):
                addlOptions.append(ffaOption)
                bot.info(f'opt ffaKillGather {ffaOption.econValue / max(ffaOption.length, 1):.2f} ({ffaOption.econValue:.1f}e/{ffaOption.length}t) enemy=p{ffaOption.enemy_index} margin={ffaOption.projection.margin}')

            if huntOption is not None and huntOption.route.tileSet.isdisjoint(expansionNegatives | omExcludedFromFeSources):
                addlOptions.append(huntOption)

            # Clone blocking_tile_info and add general movement blocking
            threatBlockingTiles = dict(bot.blocking_tile_info)
            if bot.general.lastMovedTurn >= bot._map.turn - 3 and bot.general.delta.toTile is not None:
                toTile = bot.general.delta.toTile
                blockInfo: ThreatBlockInfo = threatBlockingTiles.get(bot.general, None)
                shouldSkip = False
                if blockInfo is None:
                    blockInfo = ThreatBlockInfo(bot.general, amount_needed_to_block=bot.general.army)
                    threatBlockingTiles[bot.general] = blockInfo
                else:
                    if toTile in blockInfo.blocked_destinations:
                        # already blocked, ignore
                        shouldSkip = True
                    else:
                        # clone the blockInfo...
                        dests = list(blockInfo.blocked_destinations)
                        blockInfo = ThreatBlockInfo(bot.general, amount_needed_to_block=blockInfo.amount_needed_to_block)
                        blockInfo.blocked_destinations = dests
                        threatBlockingTiles[bot.general] = blockInfo
                if not shouldSkip:
                    blockInfo.add_blocked_destination(toTile)
                    # The custom blocks passed into flow expansion (main defense + general-movement tweak) render dark purple
                    # on the key tile's side of each blocked border, distinguishing the final flow-expansion block set.
                    bot.viewInfo.add_border_gradient(blockInfo.tile, toTile, (90, 0, 90), None)
                    bot.info(f'FE GEN_MV_BLK toTile={toTile} lastMovedTurn={bot.general.lastMovedTurn}')


            defensiveFlowPath: Path | None = None
            if bot.expansion_use_iterative_flow:
                with bot.perf_timer.begin_move_event('FLOW EXPAND!'):
                    ogStart = time.perf_counter()
                    if bot.flow_expander is None:
                        bot.flow_expander = ArmyFlowExpanderV2(bot._map, bot.perf_timer)
                    else:
                        bot.flow_expander.reset_for_turn(bot._map, bot.perf_timer)
                    flowExpander = bot.flow_expander

                    cutoffTime = time.perf_counter()
                    if bot.expansion_use_legacy:
                        cutoffTime += 1 * timeLimit / 2
                    else:
                        cutoffTime += timeLimit

                    flowExpander.friendlyGeneral = bot.general
                    flowExpander.enemyGeneral = bot.targetPlayerExpectedGeneralLocation
                    flowExpander.debug_render_capture_count_threshold = 10000
                    flowExpander.use_debug_asserts = False

                    try:
                        # Price the round's fog-army forecast in the expansion knapsack.
                        # The army override matrix stays clean.
                        armyOverrideMatrix = get_tile_army_mapmatrix(bot._map)
                        bonusCapturePointMatrixForFlow = bonusCapturePointMatrix
                        enemyCorePlayArea = None
                        enemyCoreSink = None
                        validTargetPlayer = bot.targetPlayer is not None and 0 <= bot.targetPlayer < len(bot._map.team_ids_by_player_index)
                        if (validTargetPlayer
                                and not bot.opponent_tracker.did_player_already_attack_this_round(bot.targetPlayer)
                                # end-of-round sprint cutoff: past the last fixed meeting time the
                                # sink must not hold frontline stacks back from breaching and capping
                                # enemy tiles before the turn-50 army bonus.
                                and bot._map.cycleTurn < CORE_SINK_END_OF_ROUND_SPRINT_CYCLE_TURN
                                and bot.board_analysis is not None
                                and bot.board_analysis.core_play_area_matrix is not None
                                and bot.board_analysis.intergeneral_analysis is not None
                                and bot.board_analysis.intergeneral_analysis.aMap is not None
                                and bot.board_analysis.intergeneral_analysis.bMap is not None):
                            coreMatrix = bot.board_analysis.core_play_area_matrix.raw
                            aMap = bot.board_analysis.intergeneral_analysis.aMap.raw
                            bMap = bot.board_analysis.intergeneral_analysis.bMap.raw
                            # Fog tiles only: the core sink models hidden fog army;
                            # visible tiles already expose their exact standing army.
                            enemyCorePlayAreaSet = frozenset(
                                tile for tile in bot._map.pathable_tiles
                                if not tile.visible and coreMatrix[tile.tile_index] and bMap[tile.tile_index] < aMap[tile.tile_index]
                            )
                            cycleTurn = bot._map.cycleTurn
                            activeGrid = [m for m in CORE_SINK_MEETING_CYCLE_TURNS if m >= cycleTurn] or [cycleTurn]
                            sinkByMeetingTurn = {
                                m: max(0, bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, None, inTurns=max(0, m - cycleTurn)))
                                for m in activeGrid
                            }
                            if len(enemyCorePlayAreaSet) > 0 and any(s > 0 for s in sinkByMeetingTurn.values()):
                                enemyCorePlayArea = enemyCorePlayAreaSet
                                enemyCoreSink = EnemyCoreSinkConfig(sink_by_meeting_turn=sinkByMeetingTurn)
                                firstM, lastM = min(sinkByMeetingTurn), max(sinkByMeetingTurn)
                                if firstM == lastM:
                                    bot.viewInfo.add_info_line(f'FE core sink @{firstM}: a{sinkByMeetingTurn[firstM]}')
                                else:
                                    bot.viewInfo.add_info_line(f'FE core sink @{firstM}-{lastM}: a{sinkByMeetingTurn[firstM]}-{sinkByMeetingTurn[lastM]}')
                                logbook.info(
                                    f'FE core sink detail: cycleTurn={cycleTurn} grid={sinkByMeetingTurn} '
                                    f'coreTiles={len(enemyCorePlayAreaSet)}')


                        # Tests/test_Expansion.py::ExpansionTests.test_should_flow_toward_enemy_chain_not_gather_off_attack_line:
                        # recapture lines are round-pinned by WinConditionAnalyzer on army bonus turns: enemy tiles
                        # closer to us than to the enemy general that the enemy will not attack down this round
                        # (lines of small tiles off their main rally corridor). The zero-sum round-end swing is
                        # already priced by the normal enemy-capture value; these tiles only receive a small
                        # certainty premium because they are uncontested by construction.
                        if len(bot.win_condition_analyzer.recapture_lines) > 0:
                            if bonusCapturePointMatrixForFlow is bonusCapturePointMatrix:
                                bonusCapturePointMatrixForFlow = bonusCapturePointMatrix.copy()
                            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_make_full_use_of_army
                            # (live Nlre3Gi9F t132): letting the premium scale with the whole remaining
                            # round valued each tiny dead-end salient tile like an extreme-value
                            # intercept and hijacked the forward 32-army column that should have spent
                            # every move sinking into enemy land.
                            recaptureBonusPerTile = RECAPTURE_LINE_CERTAINTY_BONUS_PER_TILE
                            for recaptureLine in bot.win_condition_analyzer.recapture_lines:
                                for recapTile in recaptureLine.tiles:
                                    bonusCapturePointMatrixForFlow.raw[recapTile.tile_index] += recaptureBonusPerTile
                            logbook.info(
                                f'FE recapture line bonus: {sum(len(l.tiles) for l in bot.win_condition_analyzer.recapture_lines)} tiles '
                                f'in {len(bot.win_condition_analyzer.recapture_lines)} lines, +{recaptureBonusPerTile:.2f}e/tile'
                            )

                        # Pass external plan options into FlowExpansion for integrated knapsacking
                        additionalOptionsToInclude = list(addlOptions)
                        # Every normal launch competes as a FlowExpansion knapsack candidate:
                        # the full general-origin route valued as path-capture econ plus
                        # extrapolated enemy captures for each feasible follow-up count.
                        # A deferred launch only consumes post-launch-turn capacity in the
                        # converter (FlowExpansion._convert_additional_options_to_external),
                        # so pre-launch slack stays available to compatible plans in the
                        # same solve while the route footprint still reserves the corridor.
                        fogLaunchOptions = (BotExpansionOps.get_fog_intercept_launch_options(
                            bot, expansionNegatives | omExcludedFromFeSources, remainingCycleTurns)
                            if overrideTurns < 0 and flowExpander.plan_solver is not PlanSolver.MkcpPlusGreedyConflictResolution else [])
                        additionalOptionsToInclude.extend(fogLaunchOptions)
                        launchOptions = BotExpansionOps.get_launch_plan_options(
                            bot, expansionNegatives | omExcludedFromFeSources, remainingCycleTurns)
                        additionalOptionsToInclude.extend(launchOptions)
                        # Print the knapsack launch candidates in the same econ-per-turn
                        # comparison format as the opt int / opt OM input lines above, so
                        # the viewInfo output shows exactly what the launch is bidding
                        # against the interception options in this solve. The N follow-up
                        # variants of one route share a footprint and differ only in
                        # projected length/value, so only the densest variant per route is
                        # banner-logged; the rest stay in logbook.
                        launchOptionsByRoute: typing.Dict[tuple, typing.List[LaunchPlanOption]] = {}
                        for launchOption in launchOptions:
                            routeKey = (launchOption.path.start.tile.coords, launchOption.path.tail.tile.coords)
                            launchOptionsByRoute.setdefault(routeKey, []).append(launchOption)
                        for routeOptions in launchOptionsByRoute.values():
                            densestLaunch = max(routeOptions, key=lambda o: (o.econValue / max(o.length, 1), o.econValue))
                            for launchOption in sorted(routeOptions, key=lambda o: o.econValue / max(o.length, 1), reverse=True):
                                launchFirstMove = launchOption.path.get_first_move()
                                launchRouteText = (
                                    f'{launchOption.path.start.tile}>{launchFirstMove.dest if launchFirstMove is not None else "?"}'
                                    f'..{launchOption.path.tail.tile}@t{launchOption.launch_turn}+{launchOption.followup_captures}proj')
                                launchInfo = (
                                    f'opt launch {launchOption.econValue / max(launchOption.length, 1):.2f} '
                                    f'({launchOption.econValue:.1f}e/{launchOption.length}t) {launchRouteText}')
                                if launchOption is densestLaunch:
                                    bot.info(launchInfo)
                                else:
                                    logbook.info(launchInfo)
                        # Tests/test_Expansion.py::ExpansionTests.test_should_use_flow_expansion_over_inefficient_f25_reuse:
                        # the whole first-25 reuse plan is one indivisible external candidate in the
                        # same knapsack as flow expansion, rather than a call-order override of it.
                        # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
                        # the 0.05s floor keeps core flow expansion usable at the deadline, but must not inflate
                        # this optional candidate; otherwise the 0.01s quick check spends 50ms here every time.
                        first25Options = BotExpansionOps.build_first25_expansion_knapsack_options(
                            bot, remainingCycleTurns, expansionNegatives | omExcludedFromFeSources, 0.07, isEndOfRoundFallbackPlan=True)
                        additionalOptionsToInclude.extend(first25Options)
                        # Tests/test_Expansion.py::ExpansionTests.test_should_not_expand_then_launch_with_same_army:
                        # re-inject last turn's selected flow-expansion knapsack plans with values
                        # recalculated on the current board, as raw additional options. A committed
                        # cohesive plan can then only be dropped on recalculated merit instead of
                        # vanishing from the candidate pool when the re-solve's flow lines shift.
                        # Valid only contiguously and never across the army-bonus boundary, where
                        # regen invalidates the army accounting. A txtmap continuation can carry a
                        # plan selected on this same board turn but not yet executed (the live bot
                        # may have serialized after solving but before submitting); that record is
                        # still decision-relevant state and must re-enter the candidate pool intact.
                        if (len(bot.persisted_expansion_options) > 0
                                and not bot._map.is_army_bonus_turn
                                and bot.persisted_expansion_options[0].selected_turn in (bot._map.turn - 1, bot._map.turn)):
                            selectedOnCurrentTurn = bot.persisted_expansion_options[0].selected_turn == bot._map.turn
                            # Advancement must key off the move that actually EXECUTED
                            # (inferred by the client map's delta analysis), not the
                            # submission: a dropped/cancelled move leaves the persisted
                            # chain fully intact on the board, and popping its first
                            # quad would discard a still-valid plan. A same-turn record has not
                            # executed any of its moves yet, so prior-turn movement must not pop it.
                            lastExecutedMove = None if selectedOnCurrentTurn else bot.get_last_executed_move()
                            reinjectedOptions = advance_and_revalue_options(
                                bot._map,
                                bot.persisted_expansion_options,
                                lastExecutedMove,
                                bot.player.index,
                                bonusCapturePointMatrixForFlow,
                                ITERATIVE_EXPANSION_EN_CAP_VAL,
                                army_override_matrix=armyOverrideMatrix)
                            for reinjected in reinjectedOptions:
                                # A persisted plan whose footprint still covers an
                                # offensive-micro source would spend the reserved stack.
                                if not reinjected.tileSet.isdisjoint(omExcludedFromFeSources):
                                    continue
                                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_fallback_to_expansion_plan_that_moves_delayed_intercept_tile
                                # (live Jaa3J8BMM t185): reinjected plans bypass the negative-aware
                                # flow graph as externals. A plan cached before defense marked a tile
                                # negative (the delayed 19,10 interception reserve) is stale whenever
                                # its footprint still intersects the current expansion negatives; it
                                # must lose the candidate pool slot rather than be reselected and then
                                # consume the reserve through the fallback.
                                if not reinjected.tileSet.isdisjoint(expansionNegatives):
                                    continue
                                if is_leaf_split_schedule(reinjected):
                                    splitMoves = reinjected.flow_paths[0]
                                    if (not bot.expansion_allow_leaf_moves or BotStateQueries.is_all_in(bot)
                                            or any(bot._map.is_tile_friendly(move.dest) or move.dest.isGeneral for move in splitMoves)
                                            or project_flow_expansion_moves_strict(
                                                list(splitMoves), bot.player.index, bot._map,
                                                lambda tile: armyOverrideMatrix.raw[tile.tile_index],
                                                remainingCycleTurns, set()) is None):
                                        continue
                                additionalOptionsToInclude.append(reinjected)
                                bot.info(f'opt persisted {reinjected.econValue / max(reinjected.length, 1):.2f} ({reinjected.econValue:.1f}e/{reinjected.length}t) {reinjected}')
                        if bot.expansion_allow_leaf_moves:
                            additionalOptionsToInclude.extend(BotExpansionOps._build_flow_leaf_capture_options(
                                bot._map, bot.captureLeafMoves, remainingCycleTurns, expansionNegatives,
                                omExcludedFromFeSources, bonusCapturePointMatrix, armyOverrideMatrix,
                                allowHalf=not BotStateQueries.is_all_in(bot)))
                        enemyAttackPathTiles = None
                        if bot.enemy_attack_path is not None:
                            enemyAttackPathTiles = bot.enemy_attack_path.tileSet

                        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_attack_early_without_gather_repetition
                        # + UnitTests/test_BotExpansionOps.py::BotExpansionOpsDefensiveFlowPathTests /
                        # ::test_iterative_flow_passes_defensive_corridor_as_constrained_flow_paths:
                        # hand iterative flow the stable defensive corridor on every build so
                        # likely_kill_push flicker (cleared by our own gathered army) cannot make
                        # the planner alternate and pull expansion back off the threatened home
                        # corridor. threatBlockingTiles/enemyAttackPathTiles handling is unchanged.
                        defensiveFlowPath = BotExpansionOps.get_defensive_flow_path(bot)
                        constrainedFlowPaths = [defensiveFlowPath] if defensiveFlowPath is not None else None
                        if defensiveFlowPath is not None:
                            logbook.info(f'FE_DEFENSIVE_CORRIDOR turn={bot._map.turn} path={defensiveFlowPath}')

                        optCollection = flowExpander.get_expansion_options(
                            islands=bot.tileIslandBuilder,
                            asPlayer=bot.player.index,
                            targetPlayer=bot.targetPlayer,
                            turns=remainingCycleTurns,
                            boardAnalysis=bot.board_analysis,
                            territoryMap=bot.territories.territoryMap,
                            negativeTiles=expansionNegatives,
                            bonusCapturePointMatrix=bonusCapturePointMatrixForFlow,
                            cutoffTime=cutoffTime,
                            additional_options=additionalOptionsToInclude,
                            army_override_matrix=armyOverrideMatrix,
                            threatBlockingTiles=threatBlockingTiles,
                            enemyAttackPathTiles=enemyAttackPathTiles,
                            constrainedFlowPaths=constrainedFlowPaths,
                            leafMoves=bot.leafMoves,  # frontier edge moves used as gather-plan-extension inputs (not gather-tree leaf ordering)
                            offensive_micro_sources=frozenset(omExcludedFromFeSources),
                            viewInfo=bot.viewInfo,
                            enemy_core_play_area=enemyCorePlayArea,
                            enemy_core_sink=enemyCoreSink,
                        )
                        cumulative = 0.0
                        cumulativeTurns = 0
                        largestGath = 0
                        enCapped = 0
                        neutCapped = 0
                        for opt in optCollection.expansion_options:
                            cumulative += opt.econValue
                            cumulativeTurns += opt.length
                            if isinstance(opt, GatherCapturePlan):
                                largestGath = max(opt.gathered_army, largestGath)
                            enCapped += sum(1 if t.player == bot.targetPlayer else 0 for t in opt.tileList)
                            neutCapped += sum(1 if t.player == -1 else 0 for t in opt.tileList)

                        bot.info(f'FE turns: {cumulativeTurns}/{remainingCycleTurns}, econ {cumulative:.3f}, enCaps: {enCapped}, neutCaps: {neutCapped}, optCount: {len(optCollection.expansion_options)}, largestGath: {largestGath}')

                        for opt in optCollection.expansion_options:
                            sorted_tiles_text = '|'.join(
                                f'{t.x},{t.y}'
                                for t in sorted(
                                    opt.tiles,
                                    key=lambda t2: bot.board_analysis.intergeneral_analysis.aMap.raw[t2.tile_index]
                                )
                            )
                            # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_build_expansion_plan_logs_zero_length_option:
                            # length-0 options are legitimate plan members (a Path with a single
                            # tile has length == tiles - 1 == 0, eg an in-place/stay option), so
                            # use the max(length, 1) econ-per-turn denominator convention used by
                            # the other option log lines in this file to keep logging from crashing.
                            bot.info(f'FE: {opt.econValue / max(opt.length, 1):.2f} ({opt.econValue:.1f}e/{opt.length}t) {opt}  {sorted_tiles_text}')

                        addlOptions = list(optCollection.expansion_options)
                        # Persist this turn's selection for next turn's re-injection (see above).
                        # Only materialized fresh Flow plans (GatherCapturePlan), re-injected
                        # continuations, and ordered leaf splits count; other externals
                        # (intercepts, city plans, ordinary leaf paths, edge-cap combos) pass
                        # through or are re-derived fresh every turn and are deliberately excluded.
                        # Identity comparison works because materialization returns external input
                        # objects unchanged.
                        inputExternalIds = {
                            id(o) for o in additionalOptionsToInclude
                            if not isinstance(o, (ReinjectedPlanOption, LeafSplitPlan))
                        }
                        newPersisted: typing.List[PersistedExpansionPlanOption] = []
                        for opt in optCollection.expansion_options:
                            if id(opt) in inputExternalIds:
                                continue
                            if not isinstance(opt, (GatherCapturePlan, ReinjectedPlanOption, LeafSplitPlan)):
                                continue
                            extracted = extract_persisted_option(opt, bot._map.turn)
                            if extracted is not None:
                                newPersisted.append(extracted)
                        bot.persisted_expansion_options = newPersisted
                        bot.last_flow_expander = flowExpander
                        # Tests/test_GeneralHunting.py::GeneralPredictionTests.test_should_quick_kill_wrp_hunt_after_enemy_takes_city:
                        # The same-turn pack may choose a hunt, but only committed stealth state may replay it.
                        if huntOption is not None:
                            optCollection.expansion_options = [
                                option for option in optCollection.expansion_options
                                if not isinstance(option, WrpHuntOption)]
                        bot.last_flow_opt_collection = optCollection
                    except Exception as flowEx:
                        isl = bot.tileIslandBuilder
                        logbook.error(
                            f'FLOW_EXPAND_INFEASIBLE turn={bot._map.turn} '
                            f'player={bot.player.index} targetPlayer={bot.targetPlayer} '
                            f'remainingCycleTurns={remainingCycleTurns} '
                            f'ex={type(flowEx).__name__}: {flowEx}'
                        )
                        logbook.error(
                            f'FLOW_EXPAND_INFEASIBLE islands summary: '
                            f'all_islands={len(isl.all_tile_islands)} '
                            f'friendly_player_islands={len(isl.tile_islands_by_player[bot.player.index])} '
                            f'target_team_islands={len(isl.tile_islands_by_team_id[bot._map.team_ids_by_player_index[bot.targetPlayer]])}'
                        )
                        for island in isl.all_tile_islands:
                            tiles_repr = ', '.join(f'({t.x},{t.y})a{t.army}' for t in sorted(island.tile_set, key=lambda t: t.tile_index))
                            # Check tile→island lookup consistency for each tile in this island
                            lookup_mismatches = []
                            for t in island.tile_set:
                                mapped = isl.tile_island_lookup.raw[t.tile_index]
                                if mapped is not island:
                                    lookup_mismatches.append(f'({t.x},{t.y})->uid={mapped.unique_id if mapped else None}')
                            # Check border reciprocity: each border island should list this island as a border too
                            non_reciprocal = []
                            for b in island.border_islands:
                                if island not in b.border_islands:
                                    non_reciprocal.append(f'uid={b.unique_id}(name={b.name},team={b.team})')
                            # Check adjacency: verify each border island actually has a tile adjacent to this island
                            not_adjacent = []
                            for b in island.border_islands:
                                found_adj = False
                                for t in island.tile_set:
                                    for adj in t.movable:
                                        if adj in b.tile_set:
                                            found_adj = True
                                            break
                                    if found_adj:
                                        break
                                if not found_adj:
                                    not_adjacent.append(f'uid={b.unique_id}(name={b.name})')
                            logbook.error(
                                f'FLOW_EXPAND_INFEASIBLE island uid={island.unique_id} name={island.name} '
                                f'team={island.team} tiles={island.tile_count} sum_army={island.sum_army} '
                                f'borders=[{", ".join(str(b.unique_id) for b in island.border_islands)}] '
                                f'tile_set=[{tiles_repr}]'
                                + (f' LOOKUP_MISMATCH=[{", ".join(lookup_mismatches)}]' if lookup_mismatches else '')
                                + (f' NON_RECIPROCAL_BORDERS=[{", ".join(non_reciprocal)}]' if non_reciprocal else '')
                                + (f' PHANTOM_BORDERS=[{", ".join(not_adjacent)}]' if not_adjacent else '')
                            )
                        raise

                    timeLimit = timeLimit - (time.perf_counter() - ogStart)

            islands = bot.tileIslandBuilder
            # Skip knapsacking in ExpandUtils if FlowExpansion already handled it
            flow_expansion_did_knapsacking = bot.expansion_use_iterative_flow and len(addlOptions) > 0
            expUtilPlan = ExpandUtils.get_round_plan_with_expansion(
                bot._map,
                searchingPlayer=bot.player.index,
                targetPlayer=bot.targetPlayer,
                turns=remainingCycleTurns,
                boardAnalysis=bot.board_analysis,
                territoryMap=territoryMap,
                tileIslands=islands,
                negativeTiles=expansionNegatives | omExcludedFromFeSources,
                leafMoves=bot.captureLeafMoves,
                useLeafMovesFirst=bot.expansion_use_leaf_moves_first,
                viewInfo=bot.viewInfo,
                includeExpansionSearch=bot.expansion_use_legacy,
                singleIterationPathTimeCap=min(bot.expansion_single_iteration_time_cap, timeLimit / 3),
                forceNoGlobalVisited=bot.expansion_force_no_global_visited,
                forceGlobalVisitedStage1=bot.expansion_force_global_visited_stage_1,
                useIterativeNegTiles=BotExpansionOps._should_use_iterative_negative_expand(bot),
                allowLeafMoves=bot.expansion_allow_leaf_moves and not bot.expansion_use_iterative_flow,
                allowGatherPlanExtension=bot.expansion_allow_gather_plan_extension,
                alwaysIncludeNonTerminatingLeavesInIteration=bot.expansion_always_include_non_terminating_leafmoves_in_iteration,
                time_limit=timeLimit,
                lengthWeightOffset=bot.expansion_length_weight_offset,
                useCutoff=bot.expansion_use_cutoff,
                threatBlockingTiles=threatBlockingTiles,
                colors=pathColor,
                smallTileExpansionTimeRatio=bot.expansion_small_tile_time_ratio,
                bonusCapturePointMatrix=bonusCapturePointMatrix,
                additionalOptionValues=addlOptions,
                includeExtraGenAndCityArmy=includeExtraGenAndCityArmy,
                perfTimer=bot.perf_timer,
                skipKnapsacking=flow_expansion_did_knapsacking)

            path = expUtilPlan.selected_option
            otherPaths = expUtilPlan.all_paths
            firstMoveText = 'None'
            if path is not None:
                firstMove = path.get_first_move()
                if firstMove is not None:
                    firstMoveText = f'{firstMove.source}->{firstMove.dest} srcArmy={firstMove.source.army} destPlayer={firstMove.dest.player} destArmy={firstMove.dest.army}'
            if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                logbook.warning(
                    f'BOT_EXP_SELECTED first={firstMoveText} '
                    f'path={path} options={len(otherPaths)} '
                    f'enCaps={expUtilPlan.en_tiles_captured} neutCaps={expUtilPlan.neut_tiles_captured} '
                    f'enCityCaps={expUtilPlan.en_city_tiles_captured} neutCityCaps={expUtilPlan.neut_city_tiles_captured}'
                )

            enTerrainCaps = expUtilPlan.en_tiles_captured - expUtilPlan.en_city_tiles_captured
            neutTerrainCaps = expUtilPlan.neut_tiles_captured - expUtilPlan.neut_city_tiles_captured
            captureSummary = f'en{enTerrainCaps} neut{neutTerrainCaps}'
            if expUtilPlan.en_city_tiles_captured > 0:
                captureSummary += f' enCity{expUtilPlan.en_city_tiles_captured}'
            if expUtilPlan.neut_city_tiles_captured > 0:
                captureSummary += f' neutCity{expUtilPlan.neut_city_tiles_captured}'
            bot.viewInfo.add_stats_line(f'EXP AVAIL  {expUtilPlan.cumulative_econ_value:.1f}v/{expUtilPlan.turns_used}t ({expUtilPlan.cumulative_econ_value / bot._map.remainingCycleTurns:.2f}vt for {bot._map.remainingCycleTurns}t)  {expUtilPlan.turns_used}t - ({captureSummary})  =  ')

            # Emit the FFA kill-gather diagnostic line right under EXP AVAIL.
            # Tests/test_FFA.py::FFATests.test_should_all_in_nearby_players_as_fast_as_possible
            # NOTE: process_selected_plan is deliberately NOT called here - it must run on
            # the FINAL ExpansionPotential after intercept promotion and plan filtering,
            # just before `return plan` below, so a flow/chosen selection commits correctly.
            BotFfaKillGather.add_stats(bot)

        plan = ExpansionPotential(
            expUtilPlan.turns_used,
            expUtilPlan.en_tiles_captured,
            expUtilPlan.neut_tiles_captured,
            path,
            otherPaths,
            expUtilPlan.cumulative_econ_value,
            turn=bot._map.turn,
            enCityTilesCaptured=expUtilPlan.en_city_tiles_captured,
            neutCityTilesCaptured=expUtilPlan.neut_city_tiles_captured,
            enemyCaptureValueEquivalents=expUtilPlan.enemy_capture_value_equivalents,
        )
        if bot.expansion_use_iterative_flow:
            # Only iterative-flow plans can contain LaunchPlanOption candidates;
            # stamp the schedule they were built under for the same-turn stale
            # timing check in try_find_expansion_move.
            plan.launch_start_turn = BotExpansionOps.get_scheduled_launch_turn(bot)

        anyIntercept = isinstance(plan.selected_option, InterceptionOptionInfo)
        # Track whether we found a non-delayed intercept that can be executed immediately.
        # This is separate from anyIntercept which just tracks if flow expansion selected an intercept.
        foundNonDelayedIntercept = False
        interceptVtCutoff = 1.99
        if remainingCycleTurns > 35:
            interceptVtCutoff = 2.6
        elif remainingCycleTurns > 28:
            interceptVtCutoff = 2.3
        elif remainingCycleTurns > 22:
            interceptVtCutoff = 2.04

        if len(addlOptions) > 0:
            for otherPath in plan.all_paths:
                # LaunchPlanOption routes are never rewritten into fake indirect
                # intercepts; they keep their concrete general-origin footprint.
                if isinstance(otherPath, (LaunchPlanOption, WrpHuntOption)):
                    continue
                if otherPath in interceptOptionsSet:
                    for planOpt in bot.intercept_plans.values():
                        interceptOption = planOpt.get_intercept_option_by_path(otherPath)
                        if interceptOption is not None:
                            isOneMoveLargeIntercept = interceptOption.length < 2 or otherPath.length == 1
                            isGeneralDefenseIntercept = SearchUtils.any_where(
                                planOpt.threats,
                                lambda threatObj: threatObj.path.tail.tile.isGeneral,
                            )
                            if isOneMoveLargeIntercept or isGeneralDefenseIntercept or interceptOption.econValue / interceptOption.length > interceptVtCutoff:
                                # Tests/test_CityContestation.py::test_should_not_route_around_enemy_army_when_recapturing_cities:
                                # promote the queued intercept to selected_option only when it beats the current
                                # selection on value-per-turn - a marginal intercept option sitting in all_paths
                                # must not steal the now-execution slot from a better pending plan (e.g. a city
                                # recapture that kills the threat source on the way through).
                                incVt = 0.0
                                if plan.selected_option is not None and plan.selected_option is not otherPath:
                                    incVt = plan.selected_option.econValue / max(plan.selected_option.length, 1)
                                if interceptOption.econValue / max(interceptOption.length, 1) <= incVt:
                                    continue
                                bot.viewInfo.add_info_line(f'EXP USED INT {interceptOption} ({interceptOption.path})')
                                if interceptOption.requiredDelay > 0:
                                    logbook.info(f'    HAD DELAY {interceptOption}')
                                    plan.blocking_tiles.update(interceptOption.tileSet)
                                    plan.intercept_waiting.append(interceptOption)
                                else:
                                    plan.includes_intercept = True
                                    anyIntercept = True
                                    foundNonDelayedIntercept = True
                                    plan.selected_option = otherPath
                                    break

                i = 0
                for t in otherPath.tileSet:
                    planOpt = bot.intercept_plans.get(t, None)
                    if planOpt is not None:
                        bestReplacementOption = None
                        bestReplacementVt = 0.0
                        for turns, option in planOpt.intercept_options.items():
                            if option == planOpt:
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                bot.info(f'THIS SHOULD NOT HAPPEN, option == planOpt {planOpt}')
                                continue
                            econValue = option.econValue
                            p = option.path
                            isOneMoveLargeIntercept = p.length == 1 or turns < 2
                            isGeneralDefenseIntercept = SearchUtils.any_where(
                                planOpt.threats,
                                lambda threatObj: threatObj.path.tail.tile.isGeneral,
                            )
                            if p.start.tile == otherPath.get_first_move().source and (isOneMoveLargeIntercept or isGeneralDefenseIntercept or econValue / turns > interceptVtCutoff):
                                optionVt = option.econValue / max(option.length, 1)
                                # Tests/test_CityContestation.py::test_should_be_able_to_recapture_painfully_fine_city:
                                # mirrors the DEF-int 'intercept steals tiles from pending plan option' defer in
                                # BotDefense.get_defense_moves. A qualifying-but-weaker intercept (e.g. a 1-move
                                # staging hop auto-qualified by isOneMoveLargeIntercept) must not replace a
                                # higher-vt plan option that sources the same army - the plan beats the intercept
                                # in the normal option comparison anyway, so the swap just cannibalizes it.
                                if optionVt <= otherPath.econValue / max(otherPath.length, 1):
                                    continue
                                if bestReplacementOption is None or optionVt > bestReplacementVt or (optionVt == bestReplacementVt and option.worst_case_intercept_moves < bestReplacementOption.worst_case_intercept_moves):
                                    bestReplacementOption = option
                                    bestReplacementVt = optionVt

                        if bestReplacementOption is not None:
                            bot.viewInfo.add_info_line(f'EXP INDIR INT ON {str(t)} W {str(otherPath)}')
                            if bestReplacementOption.requiredDelay > 0:
                                bot.viewInfo.add_info_line(f'   HAD DELAY {bestReplacementOption}')
                                plan.blocking_tiles.update(bestReplacementOption.tileSet)
                                plan.intercept_waiting.append(bestReplacementOption)
                            else:
                                bot.viewInfo.add_info_line(f'   REPLACING WITH {bestReplacementOption} ({bestReplacementOption.path})')
                                # Tests/test_CityContestation.py::test_should_not_route_around_enemy_army_when_recapturing_cities:
                                # only let the swap take over the selection when the path being replaced IS the
                                # selected option - upgrading an unselected all_paths alternative must not
                                # clobber a higher-value selected path (e.g. a pending city recapture).
                                if otherPath is plan.selected_option:
                                    plan.includes_intercept = True
                                    anyIntercept = True
                                    foundNonDelayedIntercept = True
                                    plan.selected_option = bestReplacementOption
                                plan.all_paths[plan.all_paths.index(otherPath)] = bestReplacementOption

                        # Only set includes_intercept = True and break here if we actually found a non-delayed
                        # intercept in the processing above (foundNonDelayedIntercept is True).
                        # If we only found delayed intercepts, they were queued in intercept_waiting instead
                        # and we should NOT set includes_intercept = True here.
                        if foundNonDelayedIntercept:
                            break

                        i += 1

                if anyIntercept:
                    break

            if not anyIntercept:
                bot.viewInfo.add_info_line(f'no exp intercept.. despite {len(addlOptions)} addl opts?')

        for path in plan.all_paths:
            plan.preferred_tiles.update(path.tileSet)

        if includeNeutralCityCapture:
            # Tests/test_CityRoundDecisions.py::test_should_expand_instead_of_committing_to_slow_neutral_city_t115
            # If this plan commits the round to buying a neutral city, verify the
            # purchase is affordable in material terms and rebuild once without the
            # city when it dominates on both projected tiles and army.
            plan = BotExpansionOps._reject_unaffordable_neutral_city_capture_plan(
                bot, plan, expansionNegatives, pathColor,
                overrideTurns, includeExtraGenAndCityArmy, skip_remaining_time_check,
                huntOption=huntOption)

        # Commit a selected FFA kill-gather option on the FINAL plan, after
        # intercept promotion (selected_option/all_paths) and every legitimate
        # filter above has run. A chosen option is promoted to selected_option and
        # committed THIS turn so same-turn execution follows; an offered-but-
        # unchosen option never commits.
        # Tests/test_FFA.py::FFATests.test_should_all_in_nearby_players_as_fast_as_possible
        BotFfaKillGather.process_selected_plan(bot, plan)
        if bot.offense_evasion_options and not BotFfaKillGather.is_committed(bot):
            # Tests/test_OffenseAnalyzer.py::test_should_open_evasion_instead_of_diving_through_blocker
            # Only promote packed routes; if both offensive evasion and intercept fit, move the forcing stack first.
            packedEvasion = max(
                (option for option in plan.all_paths
                 if isinstance(option, OffensiveThreatOptionInfo) and option.is_kill_threat and not option.scout_reveals),
                key=lambda option: (option.econValue / option.length, option.econValue),
                default=None,
            )
            if packedEvasion is not None:
                plan.selected_option = packedEvasion
                plan.includes_intercept = True

        # A deferred launch that survived the solve into the final bundle gets a
        # decision line: it was offered to the knapsack but is correctly held
        # for its launch_turn - never executed early through any branch.
        # Tests/test_Expansion.py::test_should_offer_full_launch_route_to_expansion_before_launch_timing
        if logDeferredLaunchDecision:
            for deferredLaunch in plan.all_paths:
                if isinstance(deferredLaunch, LaunchPlanOption) and deferredLaunch.launch_turn > bot._map.turn:
                    bot.viewInfo.add_info_line(
                        f'EXP LAUNCH DEFER {deferredLaunch.econValue:.2f}v/{deferredLaunch.length}t until t{deferredLaunch.launch_turn}')

        return plan

    @staticmethod
    def _filter_home_side_om_blockers(
            bot: EklipZBot,
            source: Tile,
            target: int,
            blockers: tuple[Army, ...],
    ) -> tuple[Army, ...]:
        """Drop blockers that make a home-side stack a defense problem, not a raid.

        Offensive micro exists to keep a deep raiding stack alive while it captures
        enemy land. A stack on OUR side of the map (closer to our general than to
        the target's) that is not surrounded by enemy land is just an army near home:
        a blocker that sits closer to our general than the stack sits to theirs is a
        defensive concern FlowExpansion/defense already own, so analyzing it as
        offensive micro would reserve the source and suppress the ordinary expansion
        that should spend it. Surrounding the stack with enemy land is the exception -
        a fully-engaged stack is a raid regardless of which side of the midpoint it
        sits on.
        """
        if not blockers:
            return blockers
        # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_expandable_tiles:
        # the blocker filter below is what lets that replay's home-side stack keep its
        # FlowExpansion eligibility instead of being reserved by a spurious OM analysis.
        pathable_neighbors = [
            adj for adj in source.movable
            if not adj.isObstacle and not adj.isNotPathable
        ]
        surrounded_by_enemy = bool(pathable_neighbors) and all(
            adj.player >= 0 and not bot._map.is_tile_on_team_with(adj, source.player)
            for adj in pathable_neighbors
        )
        if surrounded_by_enemy:
            return blockers
        our_dist_blocker_fn: typing.Callable[[Tile], int]
        intergeneral = bot.board_analysis.intergeneral_analysis
        if intergeneral is not None and target == bot.targetPlayer:
            our_dist_source = intergeneral.aMap.raw[source.tile_index]
            en_dist_source = intergeneral.bMap.raw[source.tile_index]
            our_dist_blocker_fn = lambda tile: intergeneral.aMap.raw[tile.tile_index]
        else:
            our_gen = bot._map.generals[bot._map.player_index]
            en_gen = bot._map.generals[target]
            if en_gen is None and target == bot.targetPlayer:
                en_gen = bot.targetPlayerExpectedGeneralLocation
            if our_gen is None or en_gen is None:
                # Cannot evaluate home-side geometry without both general anchors.
                return blockers
            our_dist_source = bot._map.get_distance_between(our_gen, source)
            en_dist_source = bot._map.get_distance_between(en_gen, source)
            our_dist_blocker_fn = lambda tile: bot._map.get_distance_between(our_gen, tile)
        if our_dist_source >= en_dist_source:
            return blockers
        return tuple(
            army for army in blockers
            if not (en_dist_source > our_dist_blocker_fn(army.tile))
        )

    @staticmethod
    def _discover_offensive_micro(bot: EklipZBot, expansion_negatives: set[Tile]) -> None:
        """Cache same-turn evasion analyses for large stacks sitting in enemy territory.

        A big friendly army deep in hostile land next to an enemy stack big enough to
        contest it is an offensive-micro opportunity even without a quick-kill race:
        the stack can spend the round capturing while the blocker answers. Reuses
        OffenseAnalyzer.analyze_evasion with no kill target so results feed the normal
        expansion knapsack as non-kill options, and their sources get reserved from
        ordinary flow expansion. Sources already present in bot.offense_micro_results
        (including zero-option QK screens, which own their source for the whole turn)
        are skipped.
        """
        sources = BotStateQueries.forward_tactical_sources(bot)
        if not sources:
            return
        cache = bot.offense_micro_results
        unattackable = BotStateQueries.get_ffa_unattackable_players(bot) or set()
        blocked = expansion_negatives | get_reserved_tiles(bot)
        if unattackable:
            blocked.update(tile for tile in bot._map.pathable_tiles if tile.player in unattackable)
        analyzer: OffenseAnalyzer | None = None
        for source in sources:
            if (source in cache or source in blocked or source.isGeneral
                    or source.player != bot._map.player_index or source.army <= 1):
                continue
            # Tests/test_OffensiveMicro.py::OffensiveMicroTests.test_should_not_prefer_intercept_when_can_just_tile_trade_while_ahead:
            # A large stack at the mouth of enemy land can be chased before the territory map flips.
            territory = bot.territories.get_tile_territory(source)
            if territory >= 0 and not bot._map.is_player_on_team_with(territory, source.player):
                targets = [territory]
            else:
                targets = sorted({
                    tile.player for step in source.movable
                    if not step.isObstacle and not step.isNotPathable
                    for tile in (step, *step.movable)
                    if tile.visible and not tile.isObstacle and not tile.isNotPathable
                    and tile.player >= 0 and not bot._map.is_tile_on_team_with(tile, source.player)
                }, key=lambda player: (player != bot.targetPlayer, player))
            for target in targets:
                if target in unattackable or bot._map.players[target].dead:
                    continue
                # UnitTests/test_BotExpansionOps.py::OffensiveMicroDiscoveryTests.test_discover_offensive_micro_keeps_moved_capture_capable_stack:
                blockers = BotStateQueries.forward_tactical_blockers(bot, source, target, unattackable)
                blockers = BotExpansionOps._filter_home_side_om_blockers(bot, source, target, blockers)
                if blockers:
                    break
            else:
                continue
            if analyzer is None:
                analyzer = OffenseAnalyzer(bot._map, bot.board_analysis, bot.armyTracker, bot.opponent_tracker, bot.perf_timer)
            with bot.perf_timer.begin_move_event('Offensive micro'):
                result = analyzer.analyze_evasion((source,), blockers, target, (), False, 0, OFFENSIVE_MICRO_TURNS,
                                                   skip_tiles=blocked, allow_trailing_contact=True)
                cache[source] = result
                bot.viewInfo.offense_analysis = result.overlay

    @staticmethod
    def _get_offensive_scout_options(bot: EklipZBot, expansion_negatives: set[Tile], turns: int) -> list[OffensiveThreatOptionInfo]:
        """Offer hidden-general scouting routes from large armies already in enemy territory.

        A stack sitting deep in enemy land can spend a move (or two) stepping through
        friendly-owned tiles to bring hidden general-position hypotheses into 3x3 vision.
        Revealing a candidate either locates the general or rules out that tile. This can
        be worth a move even without a capture. These options compete in the normal
        expansion knapsack by econValue;
        they are deliberately excluded from the packed-evasion promotion so scouting
        never overrides a forcing evasion or intercept selection.
        """
        options: list[OffensiveThreatOptionInfo] = []
        if turns <= 0 or not bot.largePlayerTiles:
            return options

        # Snapshot the FFA pacifism policy once so route negatives and the per-player
        # attackability skip agree on the same unattackable set this turn. Reserved
        # defense tiles block traversal too, not just source selection.
        ffaUnattackablePlayers = BotStateQueries.get_ffa_unattackable_players(bot)
        routeNegatives = expansion_negatives | get_reserved_tiles(bot)
        if ffaUnattackablePlayers:
            routeNegatives.update(tile for tile in bot._map.pathable_tiles if tile.player in ffaUnattackablePlayers)

        sourcesByTerritoryPlayer: dict[int, list[Tile]] = {}
        for tile in bot.largePlayerTiles:
            if (tile.isGeneral or tile.army < BotProbeHunt.PROBE_MIN_ARMY or tile in routeNegatives
                    or tile.player != bot._map.player_index):
                continue
            territoryPlayer = bot.territories.get_tile_territory(tile)
            if territoryPlayer < 0 or bot._map.is_player_on_team_with(territoryPlayer, bot.player.index):
                continue
            sourcesByTerritoryPlayer.setdefault(territoryPlayer, []).append(tile)
        if not sourcesByTerritoryPlayer:
            return options

        analyzer: OffenseAnalyzer | None = None
        for player in sorted(sourcesByTerritoryPlayer):
            playerObj = bot._map.players[player]
            if playerObj.dead or playerObj.general is not None:
                # Dead players have no general to hunt; a known general location needs no scouting.
                continue
            if ffaUnattackablePlayers is not None and player in ffaUnattackablePlayers:
                continue
            candidates = tuple(sorted(
                (t for t in bot.armyTracker.valid_general_positions_by_player[player]
                 if not t.discovered and not t.visible and not t.isObstacle),
                key=lambda t: t.tile_index))
            if len(candidates) < 2:
                # Fewer than two hidden hypotheses left means the general is effectively determined.
                continue

            sources = sourcesByTerritoryPlayer[player]
            minSourceArmy = min(tile.army for tile in sources)
            targetTeam = bot._map.team_ids_by_player_index[player]
            blockers = tuple(sorted(
                (army for army in bot.armyTracker.armies.values()
                 if not army.scrapped and army.player >= 0
                 and bot._map.is_player_on_team(army.player, targetTeam)
                 and army.value >= max(8, minSourceArmy // 3)),
                key=lambda army: army.tile.tile_index))

            if analyzer is None:
                analyzer = OffenseAnalyzer(bot._map, bot.board_analysis, bot.armyTracker, bot.opponent_tracker, bot.perf_timer)
            with bot.perf_timer.begin_move_event('Offensive scout'):
                result = analyzer.analyze_evasion(
                    tuple(sources), blockers, player, candidates, False, 0,
                    min(turns, 6), scout_general_positions=True, skip_tiles=routeNegatives)
            bot.viewInfo.offense_analysis = result.overlay
            options.extend(result.options)
        return options

    @staticmethod
    def _reject_unaffordable_neutral_city_capture_plan(
            bot: EklipZBot,
            plan: ExpansionPotential,
            expansionNegatives: typing.Set[Tile],
            pathColor: typing.Tuple[int, int, int],
            overrideTurns: int,
            includeExtraGenAndCityArmy: bool,
            skip_remaining_time_check: bool,
            huntOption: WrpHuntOption | None = None,
    ) -> ExpansionPotential:
        """
        Opportunity-cost affordability check for a selected neutral-city capture.
        When buying the city projects to leave our end-round army below the
        enemy's (Tests/test_CityRoundDecisions.py t115 repro), rebuild the plan once
        without the neutral-city option; keep the rebuild only when it dominates
        on BOTH projected tiles and army. This is not a panic all-in and does not
        run on FFA (>2-team) boards where the enemy projection is ambiguous.
        """
        selectedOption = plan.selected_option
        if selectedOption is None or isinstance(selectedOption, WrpHuntOption) or bot.enemy_expansion_plan is None:
            return plan
        if not (bot._map.remainingPlayers == 2 or bot._map.is_2v2):
            return plan
        if bot.targetPlayer == -1:
            return plan

        targetTile = BotExpansionOps._get_option_target_tile(selectedOption)
        logbook.info(
            f'CITY_ROUND_OPPORTUNITY_COST check turn={bot._map.turn} '
            f'selectedType={type(selectedOption).__name__} selected={selectedOption} '
            f'target={targetTile} targetIsCity={None if targetTile is None else targetTile.isCity} '
            f'targetPlayer={None if targetTile is None else targetTile.player} '
            f'enemyPlan={len(bot.enemy_expansion_plan.all_paths)} remainingPlayers={bot._map.remainingPlayers}')
        if targetTile is None or not targetTile.isCity or targetTile.player != -1:
            return plan

        ourStats = bot._map.get_team_stats(bot._map.player_index)
        enemyStats = bot._map.get_team_stats(bot.targetPlayer)
        candidate = project_round_outcome(
            bot._map, ourStats, enemyStats, plan, bot.enemy_expansion_plan, bot.timings.cycleTurns)

        # Tests/test_BotBehavior.py::test_should_take_enemy_land_instead_of_end_of_round_city:
        # even when the purchase is affordable, a neutral-city option that
        # consumes (all but one of) the remaining cycle turns strands the
        # committed stack until the round rolls over, so it must also survive
        # the city-free comparison below.
        remainingCycleTurns = bot.timings.cycleTurns - bot.timings.get_turn_in_cycle(bot._map.turn)
        if overrideTurns > -1:
            remainingCycleTurns = overrideTurns
        cityEatsRound = selectedOption.length + 1 >= remainingCycleTurns
        if candidate.friendly.army >= candidate.enemy.army * 0.90 and not cityEatsRound:
            return plan

        # the rebuild mutates caller-owned and published state: expansionNegatives
        # gains danger/blocking entries, and flow-expansion assigns
        # bot.city_expand_plan (581), bot.flow_expander (683), bot.last_flow_expander
        # and bot.last_flow_opt_collection (817-818). Snapshot them all and force a
        # FRESH flow expander for the alternative so a kept candidate doesn't
        # inherit the rejected build's contents.
        savedNegatives = set(expansionNegatives)
        savedFlowExpander = bot.flow_expander
        savedLastFlowExpander = bot.last_flow_expander
        savedLastFlowOptCollection = bot.last_flow_opt_collection
        savedCityExpandPlan = bot.city_expand_plan
        bot.flow_expander = None
        alternative = BotExpansionOps.build_expansion_plan(
            bot, 0.01, expansionNegatives, pathColor, overrideTurns,
            includeExtraGenAndCityArmy, skip_remaining_time_check,
            includeNeutralCityCapture=False, logDeferredLaunchDecision=False,
            huntOption=huntOption)
        alternativeOutcome = project_round_outcome(
            bot._map, ourStats, enemyStats, alternative, bot.enemy_expansion_plan, bot.timings.cycleTurns)

        # Tests/test_CityGather.py::test_should_respond_to_enemy_city_capture_by_taking_neutral_city:
        # the veto must not fire when skipping the city concedes the economy to the
        # enemy, either on projected income or on city count. Dominance on round-end
        # tiles+army alone is a tautology against any ~40-army purchase (not spending
        # always yields more army and usually more tiles), so it cannot tell "slow
        # city while winning the econ race" (TtVz86M3i t115, altIncome 104 >= enemy 87,
        # cities 1v1) from "must buy to keep pace" (RzXQbv4_U t170, enemy just took a
        # 2-city lead: altIncome ~111 <= enemy ~114, cities 1v2). Income uses the
        # CANDIDATE-side enemy projection: alternativeOutcome.enemy is suppressed by
        # the alternative's contested enemy-tile captures, which are neither durable
        # nor guaranteed, so it makes skipping look income-safe when it isn't.
        incomeRaceConceded = (alternativeOutcome.friendly.next_cycle_income
                              <= candidate.enemy.next_cycle_income)
        cityRaceConceded = (alternativeOutcome.friendly.city_count
                            < candidate.enemy.city_count)
        # Panic backstop: even while conceding the economy, the veto stays available
        # when the purchase leaves us catastrophically out-armied.
        armyCatastrophic = candidate.friendly.army < candidate.enemy.army * 0.7
        concededEconomy = (incomeRaceConceded or cityRaceConceded) and not armyCatastrophic
        rejected = (alternativeOutcome.friendly.tile_count > candidate.friendly.tile_count
                    and alternativeOutcome.friendly.army > candidate.friendly.army
                    and not concededEconomy)
        if not rejected and cityEatsRound:
            # Tests/test_BotBehavior.py::test_should_take_enemy_land_instead_of_end_of_round_city:
            # when the buy eats the rest of the round, a projected TIE on tiles
            # and army is already a loss: the alternative's captures suppress
            # the enemy's projection (enemy land taken from them) while the
            # city's production only starts next cycle and the purchase spends
            # the stack's standing army on the crack.
            rejected = (alternativeOutcome.friendly.tile_count >= candidate.friendly.tile_count
                        and alternativeOutcome.friendly.army >= candidate.friendly.army
                        and alternativeOutcome.enemy.tile_count < candidate.enemy.tile_count
                        and not concededEconomy)
        logbook.info(
            f'CITY_ROUND_OPPORTUNITY_COST turn={bot._map.turn} city={str(targetTile)} rejected={rejected} '
            f'eatsRound={cityEatsRound} '
            f'incomeRaceConceded={incomeRaceConceded} cityRaceConceded={cityRaceConceded} armyCatastrophic={armyCatastrophic} '
            f'candTiles={candidate.friendly.tile_count} candCities={candidate.friendly.city_count} '
            f'candArmy={candidate.friendly.army:.1f} candIncome={candidate.friendly.next_cycle_income:.1f} '
            f'altTiles={alternativeOutcome.friendly.tile_count} altCities={alternativeOutcome.friendly.city_count} '
            f'altArmy={alternativeOutcome.friendly.army:.1f} altIncome={alternativeOutcome.friendly.next_cycle_income:.1f} '
            f'altEnemyTiles={alternativeOutcome.enemy.tile_count} '
            f'enemyTiles={candidate.enemy.tile_count} enemyCities={candidate.enemy.city_count} '
            f'enemyArmy={candidate.enemy.army:.1f} enemyIncome={candidate.enemy.next_cycle_income:.1f}')
        if not rejected:
            # candidate kept: restore everything the exploratory rebuild mutated so
            # all published fields correspond to the returned plan.
            expansionNegatives.clear()
            expansionNegatives.update(savedNegatives)
            bot.flow_expander = savedFlowExpander
            bot.last_flow_expander = savedLastFlowExpander
            bot.last_flow_opt_collection = savedLastFlowOptCollection
            bot.city_expand_plan = savedCityExpandPlan
            return plan

        # the selected neutral-city capture is rejected: clear the city-plan state
        # so downstream logic doesn't keep honoring it, and drop curPath only when
        # its tail is the rejected city.
        bot.viewInfo.add_info_line(
            f'   REJECTING city option {selectedOption} for {alternative.selected_option} (eatsRound={cityEatsRound})')
        bot.city_capture_plan_option = None
        bot.city_capture_plan_tiles = set()
        if bot.curPath is not None and bot.curPath.tail is not None and bot.curPath.tail.tile == targetTile:
            bot.curPath = None
            bot.curPathPrio = -1
        return alternative

    @staticmethod
    def _get_option_target_tile(option: TilePlanInterface) -> Tile | None:
        """Resolved end-target tile of a plan option (gather_target for gather plans, path tail otherwise)."""
        if isinstance(option, GatherCapturePlan):
            return option.gather_target
        if option.tail is not None:
            return option.tail.tile
        return None

    @staticmethod
    def _option_targets_neutral_tile(option: TilePlanInterface) -> bool:
        """True when the option's actual end target is a neutral-owned tile (player == -1)."""
        target = BotExpansionOps._get_option_target_tile(option)
        return target is not None and target.player == -1

    @staticmethod
    def _min_non_capture_moves_to_tile(gameMap: MapBase, fromTile: Tile, targetTile: Tile, forPlayer: int) -> int:
        """
        Fewest moves that must land on forPlayer-team tiles to reach targetTile.
        Entering a neutral or enemy tile costs 0 (the move itself is a capture);
        entering a teammate-owned tile costs 1 (repositioning with no capture).
        """
        if fromTile is targetTile or (fromTile.x == targetTile.x and fromTile.y == targetTile.y):
            return 0
        dist: typing.Dict[Tile, int] = {fromTile: 0}
        queue: typing.Deque[typing.Tuple[int, Tile]] = deque([(0, fromTile)])
        while queue:
            cost, tile = queue.popleft()
            if cost != dist[tile]:
                continue
            for nextTile in tile.movable:
                if nextTile.isNotPathable:
                    continue
                newCost = cost + (1 if gameMap.is_tile_on_team_with(nextTile, forPlayer) else 0)
                if nextTile in dist and dist[nextTile] <= newCost:
                    continue
                dist[nextTile] = newCost
                if nextTile is targetTile or (nextTile.x == targetTile.x and nextTile.y == targetTile.y):
                    return newCost
                if newCost == cost:
                    queue.appendleft((newCost, nextTile))
                else:
                    queue.append((newCost, nextTile))
        return 999

    @staticmethod
    def _get_pruned_enemy_expansion_path_reason(gameMap: MapBase, army: Army, expectedPath: Path) -> str | None:
        """
        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_spend_blocking_stack_expanding_toward_ambiguous_enemy_army:
        Returns a reason when the enemy army's most recent move made this expected
        expansion path strictly more expensive to begin, meaning the army revealed
        it is no longer pursuing that capture line (it would have to double back
        over its own land to start it, which is strictly worse than the alternative
        it just chose). Only applies to non-lethal econ paths; threats ending on
        our general or a city must always keep every dodge around.
        """
        # Fog-hypothesis armies have no reliable previous position to compare against.
        if not army.tile.visible:
            return None
        tailTile = expectedPath.tail.tile if expectedPath.tail is not None else None
        if tailTile is None or tailTile.isGeneral or tailTile.isCity:
            return None
        # The capture chain begins at the first tile the army's team does not own.
        captureEntry: Tile | None = None
        for tile in expectedPath.tileList[1:]:
            if not gameMap.is_tile_on_team_with(tile, army.player):
                captureEntry = tile
                break
        if captureEntry is None:
            return None
        # The army's previous tile: prefer the player-visible last move that landed
        # here; fall back to tracker path history when the army moved last turn.
        prevTile: Tile | None = None
        if 0 <= army.player < len(gameMap.players):
            playerObj = gameMap.players[army.player]
            lastMove = playerObj.last_move if playerObj is not None else None
            if lastMove is not None and lastMove[0] is not None and lastMove[1] is not None \
                    and lastMove[1].x == army.tile.x and lastMove[1].y == army.tile.y:
                prevTile = lastMove[0]
        if prevTile is None and army.last_moved_turn == gameMap.turn - 1 \
                and army.path is not None and army.path.tail is not None and army.path.tail.prev is not None:
            prevTile = army.path.tail.prev.tile
        if prevTile is None or (prevTile.x == army.tile.x and prevTile.y == army.tile.y):
            return None
        costNow = BotExpansionOps._min_non_capture_moves_to_tile(gameMap, army.tile, captureEntry, army.player)
        costBefore = BotExpansionOps._min_non_capture_moves_to_tile(gameMap, prevTile, captureEntry, army.player)
        # 999 = unreachable through discovered/pathable tiles (e.g. the entry sits in
        # never-seen fog); without a real comparison there is no evidence of a increase.
        if costNow >= 999 or costBefore >= 999:
            return None
        if costNow > costBefore:
            return f'non-capture moves to {captureEntry} rose {costBefore}->{costNow}'
        return None

    @staticmethod
    def build_enemy_expansion_plan(
            bot: EklipZBot,
            timeLimit: float,
            pathColor: typing.Tuple[int, int, int]
    ) -> ExpansionPotential:
        if bot.targetPlayer == -1 or not bot.armyTracker.seen_player_lookup[bot.targetPlayer]:
            return ExpansionPotential(0, 0, 0, None, [], 0.0, bot._map.turn)

        territoryMap = bot.territories.territoryMap

        remainingCycleTurns = bot.timings.cycleTurns - bot.timings.get_turn_in_cycle(bot._map.turn)

        with bot.perf_timer.begin_move_event(f'enemy optimal_expansion'):
            remainingMoveTime = BotTimings.get_remaining_move_time(bot)
            if remainingMoveTime < timeLimit and not DebugHelper.IS_DEBUGGING:
                timeLimit = remainingMoveTime
                if remainingMoveTime < 0.02:
                    timeLimit = 0.02

            enFrTiles = bot._map.get_teammates(bot.targetPlayer)
            negativeTiles = set()
            for tile in bot._map.reachable_tiles:
                if not tile.discovered and tile.player in enFrTiles and tile not in bot.armyTracker.armies:
                    negativeTiles.add(tile)

            oldA = bot.board_analysis.intergeneral_analysis.aMap
            oldB = bot.board_analysis.intergeneral_analysis.bMap

            bot.board_analysis.intergeneral_analysis.aMap = oldB
            bot.board_analysis.intergeneral_analysis.bMap = oldA
            if DebugHelper.IS_DEBUGGING:
                timeLimit *= 4
            # Tests/test_Expansion.py::ExpansionTests.test_should_not_waste_expansion_move_into_enemy_imminent_capture:
            # enemy expansion must compete on the same predicted army routes the tracker already uses for
            # threat analysis. Without these options, multi-capture leaf branches are skipped and EN EXP AVAIL
            # collapses to terminal one-tile captures.
            enemyExpectedPaths: typing.List[Path] = []
            for army in bot.armyTracker.armies.values():
                if army.player not in enFrTiles or army.scrapped:
                    continue
                for expectedPath in army.expectedPaths:
                    if expectedPath is not None and expectedPath.start.tile == army.tile:
                        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_spend_blocking_stack_expanding_toward_ambiguous_enemy_army:
                        # an enemy move that increases the non-capture moves needed to begin a
                        # predicted capture line means the army abandoned that intention; keep it
                        # out of the enemy expansion plan (army.expectedPaths itself is untouched).
                        pruneReason = BotExpansionOps._get_pruned_enemy_expansion_path_reason(bot._map, army, expectedPath)
                        if pruneReason is not None:
                            pathHops = expectedPath.to_move_string().split('->')
                            shortPath = '->'.join(pathHops[:3]) + ('->...' if len(pathHops) > 3 else '')
                            bot.viewInfo.add_info_line(f'PRUNED ENEMY INTENTION {shortPath}')
                            logbook.info(f'   {pruneReason} for army {army} (expected path kept on army for threat analysis)')
                            continue
                        # Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_threat_with_bigger_end_of_round_option:
                        # a predicted enemy path whose tail crashes into a stronger garrison cannot capture it;
                        # truncate to the positive-army prefix before pricing so impossible city captures never enter enemy_expansion_plan.
                        positivePath = expectedPath.get_positive_subsegment(
                            bot.targetPlayer,
                            MapBase.get_teams_array(bot._map),
                            negativeTiles=negativeTiles)
                        if positivePath is None or positivePath.length <= 0 or positivePath.start is None:
                            continue
                        # Predicted army paths use Path.value for remaining army, not expansion
                        # economics. Price only these plain paths before adding them; composite
                        # additional options such as interceptions must keep their own valuation.
                        positivePath.econValue = ExpandUtils.evaluate_simple_expansion_path_value(
                            bot._map,
                            positivePath,
                            bot.targetPlayer,
                            bot.player.index,
                            remainingCycleTurns,
                            bot.board_analysis,
                            territoryMap,
                            negativeTiles)
                        enemyExpectedPaths.append(positivePath)
            try:
                expUtilPlan = ExpandUtils.get_round_plan_with_expansion(
                    bot._map,
                    searchingPlayer=bot.targetPlayer,
                    targetPlayer=bot.player.index,
                    turns=remainingCycleTurns,
                    boardAnalysis=bot.board_analysis,
                    territoryMap=territoryMap,
                    tileIslands=bot.tileIslandBuilder,
                    negativeTiles=negativeTiles,
                    leafMoves=bot.targetPlayerLeafMoves,
                    useLeafMovesFirst=bot.expansion_use_leaf_moves_first,
                    viewInfo=bot.viewInfo,
                    includeExpansionSearch=bot.expansion_use_legacy,
                    singleIterationPathTimeCap=min(bot.expansion_single_iteration_time_cap, timeLimit / 3),
                    forceNoGlobalVisited=bot.expansion_force_no_global_visited,
                    forceGlobalVisitedStage1=bot.expansion_force_global_visited_stage_1,
                    useIterativeNegTiles=BotExpansionOps._should_use_iterative_negative_expand(bot),
                    allowLeafMoves=bot.expansion_allow_leaf_moves,
                    allowGatherPlanExtension=bot.expansion_allow_gather_plan_extension,
                    alwaysIncludeNonTerminatingLeavesInIteration=bot.expansion_always_include_non_terminating_leafmoves_in_iteration,
                    time_limit=timeLimit,
                    lengthWeightOffset=bot.expansion_length_weight_offset,
                    useCutoff=bot.expansion_use_cutoff,
                    smallTileExpansionTimeRatio=bot.expansion_small_tile_time_ratio,
                    threatBlockingTiles=None,
                    colors=pathColor,
                    additionalOptionValues=enemyExpectedPaths,
                    bonusCapturePointMatrix=None)
            finally:
                bot.board_analysis.intergeneral_analysis.aMap = oldA
                bot.board_analysis.intergeneral_analysis.bMap = oldB

            path = expUtilPlan.selected_option
            otherPaths = expUtilPlan.all_paths

            bot.enemy_expansion_plan_tile_path_cap_values = {}

            if path is not None:
                otherPaths.insert(0, path)

            for otherPath in otherPaths:
                army = bot.armyTracker.armies.get(otherPath.get_first_move().source, None)
                if isinstance(otherPath, Path):
                    if army is not None:
                        army.include_path(otherPath)

            frTerrainCaps = expUtilPlan.en_tiles_captured - expUtilPlan.en_city_tiles_captured
            enemyNeutTerrainCaps = expUtilPlan.neut_tiles_captured - expUtilPlan.neut_city_tiles_captured
            enemyCaptureSummary = f'fr{frTerrainCaps} neut{enemyNeutTerrainCaps}'
            if expUtilPlan.en_city_tiles_captured > 0:
                enemyCaptureSummary += f' frCity{expUtilPlan.en_city_tiles_captured}'
            if expUtilPlan.neut_city_tiles_captured > 0:
                enemyCaptureSummary += f' neutCity{expUtilPlan.neut_city_tiles_captured}'
            enemyExpansionSummary = f'EN EXP AVAIL {expUtilPlan.turns_used} {expUtilPlan.cumulative_econ_value:.2f} - ({enemyCaptureSummary})'
            bot.viewInfo.add_stats_line(enemyExpansionSummary)
            bot.info(enemyExpansionSummary)

        plan = ExpansionPotential(
            expUtilPlan.turns_used,
            expUtilPlan.en_tiles_captured,
            expUtilPlan.neut_tiles_captured,
            path,
            otherPaths,
            expUtilPlan.cumulative_econ_value,
            turn=bot._map.turn,
            enCityTilesCaptured=expUtilPlan.en_city_tiles_captured,
            neutCityTilesCaptured=expUtilPlan.neut_city_tiles_captured,
            enemyCaptureValueEquivalents=expUtilPlan.enemy_capture_value_equivalents,
        )

        return plan

    @staticmethod
    def attempt_first_25_collision_reroute(
            bot: EklipZBot,
            curPath: Path,
            move: Move,
            distMap: MapMatrixInterface[int]
    ) -> Path | None:
        countExtraUseableMoves = 0
        for path in bot.city_expand_plan.plan_paths:
            if path is None:
                countExtraUseableMoves += 1

        negExpandTiles = set()
        negExpandTiles.add(bot.general)
        if bot.teammate_general is not None:
            negExpandTiles.update(bot._map.players[bot.teammate_general.player].tiles)

        lengthToReplaceCurrentPlan = curPath.length
        rePlanLength = lengthToReplaceCurrentPlan + countExtraUseableMoves
        with bot.perf_timer.begin_move_event(f'Re-calc F25 Expansion for {str(move.source)} (length {rePlanLength})'):
            expUtilPlan = ExpandUtils.get_round_plan_with_expansion(
                bot._map,
                bot.general.player,
                bot.targetPlayer,
                rePlanLength,
                bot.board_analysis,
                bot.territories.territoryMap,
                bonusCapturePointMatrix=BotExpansionOps.get_expansion_weight_matrix(bot),
                includeExpansionSearch=True,
                tileIslands=bot.tileIslandBuilder,
                negativeTiles=negExpandTiles,
                viewInfo=bot.viewInfo,
            )
        newPath = expUtilPlan.selected_option
        otherPaths = expUtilPlan.all_paths

        _, _, _, pathTurns, econVal, remainingArmy, _ = BotExpansionOps.calculate_path_capture_econ_values(bot, curPath, 50)

        if newPath is not None and isinstance(newPath, Path):
            _, _, _, newTurns, newEconVal, newRemainingArmy, _ = BotExpansionOps.calculate_path_capture_econ_values(bot, newPath, 50)
            if newEconVal <= econVal:
                bot.info(f'recalc attempt found {newPath} with econ {newEconVal:.2f} (vs collisions {econVal:.2f}), will not reroute...')
                return None
            segments = newPath.break_overflow_into_one_move_path_subsegments(
                lengthToKeepInOnePath=lengthToReplaceCurrentPlan)
            bot.city_expand_plan.plan_paths[0] = None
            if segments[0] is not None:
                for i in range(segments[0].length, lengthToReplaceCurrentPlan):
                    logbook.info(f'plan segment 0 {str(segments[0])} was shorter than lengthToReplaceCurrentPlan {lengthToReplaceCurrentPlan}, inserting a None')
                    bot.city_expand_plan.plan_paths.insert(0, None)

            curSegIndex = 0
            for i in range(len(bot.city_expand_plan.plan_paths)):
                if bot.city_expand_plan.plan_paths[i] is None and curSegIndex < len(segments):
                    if i > 0:
                        logbook.info(f'Awesome, managed to replace expansion no-ops with expansion in F25 collision!')
                    bot.city_expand_plan.plan_paths[i] = segments[curSegIndex]
                    curSegIndex += 1

            return segments[0]
        else:
            return None

    @staticmethod
    def find_leaf_move(bot: EklipZBot, allLeaves):
        leafMoves = BotExpansionOps.prioritize_expansion_leaves(bot, allLeaves)
        if bot.target_player_gather_path is not None:
            leafMoves = list(SearchUtils.where(leafMoves, lambda move: move.source not in bot.target_player_gather_path.tileSet))
        # Reserve the concrete launch route footprint: a raw leaf-move fallback must
        # not spend source/dest army on launch tiles before the launch is eligible.
        launchReservedTiles: typing.Set[Tile] = set()
        if bot.expansion_plan is not None:
            for opt in bot.expansion_plan.all_paths:
                if isinstance(opt, LaunchPlanOption):
                    launchReservedTiles.update(opt.tileSet)
        if len(launchReservedTiles) > 0:
            leafMoves = [m for m in leafMoves if m.source not in launchReservedTiles and m.dest not in launchReservedTiles]
        if len(leafMoves) > 0:
            move = leafMoves[0]
            i = 0
            valid = True
            while move.source.isGeneral and not BotDefense.general_move_safe(bot, move.dest):
                if BotDefense.general_move_safe(bot, move.dest, True):
                    move.move_half = True
                    break
                else:
                    move = random.choice(leafMoves)
                    i += 1
                    if i > 10:
                        valid = False
                        break

            if valid:
                bot.curPath = None
                bot.curPathPrio = -1
                return move
        return None

    @staticmethod
    def prioritize_expansion_leaves(
            bot: EklipZBot,
            allLeaves=None,
            allowNonKill=False,
            distPriorityMap: MapMatrixInterface[int] | None = None,
    ) -> typing.List[Move]:
        queue = SearchUtils.HeapQueue()
        analysis = bot.board_analysis.intergeneral_analysis

        expansionMap = BotExpansionOps.get_expansion_weight_matrix(bot)

        if distPriorityMap is None:
            distPriorityMap = analysis.bMap

        for leafMove in allLeaves:
            if not allowNonKill and leafMove.source.army - leafMove.dest.army <= 1:
                continue
            if not allowNonKill and (leafMove.dest.isDesert or leafMove.dest.isSwamp):
                continue
            if leafMove.source.army < 2:
                continue
            if bot._map.is_tile_friendly(leafMove.dest):
                continue
            if leafMove.dest.isCity and leafMove.dest.player == -1 and leafMove.dest.army > 25:
                continue

            dest = leafMove.dest
            source = leafMove.source
            if (
                    bot.territories.territoryMap.raw[dest.tile_index] != -1
                    and not bot._map.is_player_on_team_with(bot.territories.territoryMap.raw[dest.tile_index], bot.general.player)
                    and not bot._map.is_player_on_team_with(bot.territories.territoryMap.raw[dest.tile_index], bot.targetPlayer)
                    and dest.player != -1
            ):
                continue

            points = 0

            if bot.board_analysis.innerChokes.raw[dest.tile_index]:
                points += 0.1
            if not bot.board_analysis.outerChokes.raw[dest.tile_index]:
                points += 0.05

            if bot.board_analysis.intergeneral_analysis.is_choke(dest):
                points += 0.15

            towardsEnemy = distPriorityMap.raw[dest.tile_index] < distPriorityMap.raw[source.tile_index]
            if towardsEnemy:
                points += 0.2

            awayFromUs = analysis.aMap.raw[dest.tile_index] > analysis.aMap.raw[source.tile_index]
            if awayFromUs:
                points += 0.1

            if dest.player == bot.targetPlayer:
                points += 1.5

            points += expansionMap.raw[dest.tile_index] * 5

            distEnemyPoints = (analysis.aMap.raw[dest.tile_index] + 1) / (distPriorityMap.raw[dest.tile_index] + 1)

            points += distEnemyPoints / 3

            # Log noise: this was ~3.4% of a live game log (every leaf move every turn). Uncomment when debugging leaf move prioritization.
            # logbook.info(f"leafMove {leafMove}, points {points:.2f} (distEnemyPoints {distEnemyPoints:.2f})")
            queue.put((0 - points, leafMove))
        vals = []
        while queue.queue:
            prio, move = queue.get()
            vals.append(move)
        return vals

    @staticmethod
    def timing_expand(bot: EklipZBot):
        turnOffset = bot._map.turn + bot.timings.offsetTurns
        turnCycleOffset = turnOffset % bot.timings.cycleTurns
        if turnCycleOffset >= bot.timings.splitTurns:
            return None
        return None

    @staticmethod
    def make_first_25_move(bot) -> Move | None:
        timeLimit = BotTimings.get_remaining_move_time(bot)

        for city in bot.cityAnalyzer.city_scores.keys():
            if city.army < 30:
                return BotExpansionOps.try_find_expansion_move(bot, set(), 0.15)

        if bot.city_expand_plan is not None and timeLimit > 0:
            used = bot.perf_timer.get_elapsed_since_update(bot._map.turn)
            moveCycleTime = 0.5
            latencyBuffer = 0.22
            allowedLatest = moveCycleTime - latencyBuffer
            timeLimit = allowedLatest - used
            i = 0
            while bot._map.turn + i < 12:
                i += 1
                timeLimit += moveCycleTime - 0.1
            if DebugHelper.IS_DEBUGGING:
                timeLimit = max(timeLimit, 0.1)
            bot.viewInfo.add_info_line(f'Allowing f25 time limit {timeLimit:.3f}')
            timeLimit = min(2.0, timeLimit)
        elif bot._map.turn < 7:
            timeLimit = 3.75
            if bot._map.is_2v2:
                if bot.city_expand_plan is None:
                    if bot.teamed_with_bot:
                        timeLimit = 0.75
                    else:
                        timeLimit = 2.75
                else:
                    timeLimit = 1.75

            if bot._map.cols * bot._map.rows > 1000 or len(bot._map.players) > 8:
                timeLimit = 0.75
        move = BotExpansionOps.get_optimal_city_or_general_plan_move(bot, timeLimit=timeLimit)
        if move is not None:
            if move.source.player == bot.general.player:
                return move
        return None

    @staticmethod
    def get_optimal_exploration(
            bot: EklipZBot,
            turns,
            negativeTiles: typing.Set[Tile] = None,
            valueFunc=None,
            priorityFunc=None,
            initFunc=None,
            skipFunc=None,
            minArmy=0,
            maxTime: float | None = None,
            emergenceRatio: float = 0.15,
            includeCities: bool | None = None,
    ) -> Path | None:
        if includeCities is None:
            includeCities = not bot.armyTracker.has_perfect_information_of_player_cities(bot.targetPlayer) and WinCondition.ContestEnemyCity in bot.win_condition_analyzer.viable_win_conditions

        toReveal = BM.BotTargeting.BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=0, player=bot.targetPlayer, cutoffEmergenceRatio=emergenceRatio, includeCities=includeCities, requirePredictedFogTeamTile=True)
        targetArmyLevel = BotDefenseQueries.determine_fog_defense_amount_available_for_tiles(bot, toReveal, bot.targetPlayer)

        for t in toReveal:
            BotRendering.mark_tile(bot, t, alpha=50)

        if len(toReveal) == 0:
            return None

        startArmies = sorted(BotCombatOps.get_largest_tiles_as_armies(bot, bot.general.player, limit=3), key=lambda t: bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, t.tile))

        bestArmy = None
        bestThresh = None
        for startArmy in startArmies:
            if negativeTiles and startArmy.tile in negativeTiles:
                continue
            armyDiff = startArmy.value - targetArmyLevel
            dist = bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, startArmy.tile)
            if dist <= 0:
                dist = 1
            if armyDiff <= 0:
                thisThresh = -dist + armyDiff
            else:
                thisThresh = armyDiff / dist

            if bestArmy is None or bestThresh < thisThresh:
                bestThresh = thisThresh
                bestArmy = startArmy

        if bestArmy is None:
            return None

        startTile = bestArmy.tile

        with bot.perf_timer.begin_move_event(f'Watch {startTile} c{str(includeCities)[0]} tgA {targetArmyLevel}'):
            if maxTime is None:
                maxTime = BotTimings.get_remaining_move_time(bot) / 2

            path = WatchmanRouteUtils.get_watchman_path(
                bot._map,
                startTile,
                toReveal,
                timeLimit=maxTime,
            )

        if path is None or path.length == 0:
            return None

        revealedCount, maxKillTurns, minKillTurns, avgKillTurns, rawKillDistByTileMatrix, bestRevealedPath = WatchmanRouteUtils.get_revealed_count_and_max_kill_turns_and_positive_path(bot._map, path, toReveal, targetArmyLevel)
        if bestRevealedPath is not None:
            bot.info(f'WRPHunt (c{str(includeCities)[0]} ta{targetArmyLevel}) {startTile} {bestRevealedPath.length}t ({path.length}t) rev {revealedCount}/{len(toReveal)}, kill min{minKillTurns} max{maxKillTurns} avg{avgKillTurns:.1f}')
        else:
            bot.info(f'WRPHunt (c{str(includeCities)[0]} ta{targetArmyLevel}) {startTile} -NONE- ({path.length}t) rev {revealedCount}/{len(toReveal)}, kill min{minKillTurns} max{maxKillTurns} avg{avgKillTurns:.1f}')
            bestRevealedPath = None

        return bestRevealedPath

    @staticmethod
    def get_scheduled_launch_turn(bot: EklipZBot) -> int:
        """
        The earliest absolute map turn a launch may execute under the CURRENT
        timings: the next in-cycle turn at or after launchTiming (or the current
        turn once the launch split has begun). Single source of truth shared by
        launch candidate generation and the plan's ephemeral staleness check.
        @param bot:
        @return: absolute map turn the launch becomes eligible.
        """
        return bot._map.turn + max(0, bot.timings.launchTiming - bot.timings.get_turn_in_cycle(bot._map.turn))

    @staticmethod
    def get_fog_launch_invalid_reason(bot: EklipZBot, path: CommittedFogLaunch,
                                      negatives: set[Tile]) -> str | None:
        """Discard a stale forecast before choosing a move; allow ordinary replanning."""
        if path.contact.player != bot.targetPlayer:
            return 'target changed'
        if bot._map.turn + path.length >= path.contact.turn:
            return 'missed deadline'
        move = path.get_first_move()
        if move is None:
            return 'route complete'
        if not path.tileSet.isdisjoint(negatives) or not BotPathingUtils.is_move_safe_valid(bot, move, allowNonKill=False):
            return 'route blocked'
        moves = [step for step in path.get_move_list() if step is not None]
        delivered = calculate_schedule_arrival_army(moves, bot.general.player, bot._map, moves[-1].dest)
        if delivered is None:
            return 'route blocked'
        if path.contact.march_moves and delivered <= path.contact.enemy_army:
            return 'army short'
        return None


    @staticmethod
    def _fog_lane_defender(gameMap: MapBase, tile: Tile, turn: int) -> int:
        """Return the defender before this move's production tick."""
        if tile.player < 0:
            return tile.army
        cityGrowth = max(0, (turn - 1) // 2 - gameMap.turn // 2) if tile.isCity or tile.isGeneral else 0
        landGrowth = max(0, (turn - 1) // 50 - gameMap.turn // 50) if not tile.isDesert else 0
        return tile.army + cityGrowth + landGrowth

    # Tests/test_Expansion.py::ExpansionTests.test_should_merge_general_army_into_frontline_before_launch:
    # A mobile fog stack can already be partway down the approach. Price that push
    # separately from army they could gather before leaving fog later in the round.

    @staticmethod
    def get_fog_attack_forecasts(bot: EklipZBot) -> tuple[FogAttackForecast, ...]:
        """Return the early mobile and later gathered attacks that can reach our front."""
        gameMap = bot._map
        now = gameMap.turn
        player = bot.general.player
        target = bot.targetPlayer
        attackPath = bot.enemy_attack_path
        if (now < 50 or gameMap.remainingPlayers != 2 or target < 0 or bot.flanking
                or attackPath is None or bot.opponent_tracker.did_player_already_attack_this_round(target)):
            return ()
        lane = tuple(attackPath.tileList)
        if len(lane) < 4 or lane[0].visible or lane[-1].player != player:
            return ()
        front = next((index + 1 for index in range(len(lane) - 2, -1, -1)
                      if lane[index].player != player), 0)
        if not 0 < front < len(lane) - 1:
            return ()
        fogEdge = next((index - 1 for index in range(1, front + 1) if lane[index].visible), front - 1)
        stats = bot.opponent_tracker.get_current_cycle_stats_by_player(target)
        lateDelay = max(0, bot.opponent_tracker.get_predicted_attack_turn_by_dist_to_fog(target, attackPath.length))

        def project(origin: int, departure: int, army: int, already_moving: bool) -> FogAttackForecast:
            incoming = [0] * len(lane)
            incoming[origin] = army
            if not already_moving:
                # Conservative later fog-risk budget is already expressed at the front.
                army -= BotExpansionOps._fog_lane_defender(gameMap, lane[origin], departure)
            for index in range(origin + 1, len(lane)):
                tile = lane[index]
                if army <= 1 or tile.isObstacle:
                    break
                army -= 1 + int(tile.isSwamp)
                if army <= 0:
                    break
                incoming[index] = army
                if gameMap.is_tile_on_team_with(tile, target):
                    # Hidden excess is already included in the forecast pool.
                    army += tile.army if tile.visible else 1
                else:
                    army -= BotExpansionOps._fog_lane_defender(gameMap, tile, departure + index - origin)
            return FogAttackForecast(lane, front, origin, departure, tuple(incoming), already_moving)

        frontEta = now + lateDelay + front
        lateRisk = bot.opponent_tracker.get_approximate_fog_army_risk(target, inTurns=frontEta - now)
        late = project(front, frontEta, lateRisk, False)
        early = None
        if stats is not None and stats.moves_spent_gathering_fog_tiles >= front:
            early = project(fogEdge, now, max(0, bot.opponent_tracker.get_approximate_fog_army_risk(target, inTurns=0)), True)
        if (early is not None and late.turn_at(front) - early.turn_at(front) <= 2
                and late.army_at[front] >= early.army_at[front]):
            early = None
        return tuple(forecast for forecast in (early, late)
                     if forecast is not None and forecast.army_at[front] > lane[front].army)

    @staticmethod
    def _fog_rally_index(forecast: FogAttackForecast, now: int) -> int:
        """Use the forward choke unless the fast attack demands a home-side merge."""
        lane, front = forecast.lane, forecast.front
        rally = min(front + 2, len(lane) - 1)
        if forecast.turn_at(front) - now < len(lane) - 1 - front:
            return next((index for index in range(rally, len(lane) - 1)
                         if lane[index].army >= 4 and not lane[index].isSwamp), rally)
        return rally

    # UnitTests/test_LaunchPlanOption.py::LaunchPlanOptionUnitTests.test_fog_contact_prices_blocked_damage_and_survivors_separately:
    # Deny only the captures the unopposed push could pay for, and only spend
    # survivors (not the pre-fight column) on projected follow-up captures.
    @staticmethod
    def _price_fog_contact(gameMap: MapBase, forecast: FogAttackForecast, index: int,
                           delivered: int, arrival: int, player: int, target: int,
                           budget: int, negatives: set[Tile],
                           concrete_captures: frozenset[Tile] = frozenset()) -> tuple[float, tuple[Tile, ...], float]:
        """Return prevented econ, projected follow-up tiles, and follow-up capture econ."""
        lane = forecast.lane
        risk = forecast.army_at[index]
        contact = forecast.turn_at(index) if risk > 0 else arrival
        roundEnd = gameMap.turn + budget
        blocked = 0.0
        if risk > 0:
            for step in range(index, len(lane)):
                tile = lane[step]
                turn = forecast.turn_at(step)
                incoming = forecast.army_at[step]
                if turn > roundEnd or incoming <= 0:
                    break
                if gameMap.is_tile_on_team_with(tile, target):
                    continue
                defender = BotExpansionOps._fog_lane_defender(gameMap, tile, turn)
                if incoming <= defender:
                    break
                if tile.isDesert or tile in concrete_captures:
                    continue
                if gameMap.is_tile_on_team_with(tile, player):
                    blocked += TARGET_CAP_VALUE
                    if tile.isGeneral:
                        blocked += GENERAL_CAP_VALUE
                        break
                    if tile.isCity:
                        blocked += OWNED_CITY_CAP_VALUE_BONUS + roundEnd - turn
                elif tile.player == -1:
                    blocked += NEUTRAL_CAP_VALUE

        survivors = delivered - risk
        captured: list[Tile] = []
        followupValue = 0.0
        for step in range(index - 1, -1, -1):
            if contact + len(captured) >= roundEnd:
                break
            tile = lane[step]
            if tile in concrete_captures:
                break
            if tile in negatives or tile.isObstacle or tile.isGeneral or tile.isSwamp:
                break
            if gameMap.is_tile_on_team_with(tile, target):
                defender = BotExpansionOps._fog_lane_defender(gameMap, tile, contact + len(captured) + 1)
            elif risk > 0 and forecast.army_at[step] > tile.army and step > forecast.origin:
                defender = 1  # An earlier capture on this same inbound line.
            else:
                break
            if survivors - 1 <= defender:
                break
            survivors -= defender + 1
            captured.append(tile)
            if not tile.isDesert:
                followupValue += ITERATIVE_EXPANSION_EN_CAP_VAL
        return blocked, tuple(captured), followupValue

    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
    # Use the same contact deadlines for LKP as the expansion bid, so an army
    # already covering the lane isn't retargeted by a raw path or global stack sum.
    @staticmethod
    def get_fog_launch_coverage(bot: EklipZBot, negatives: set[Tile]) -> FogLaunchCoverage | None:
        """Count positioned army and concrete reinforcements without a second gather search."""
        forecasts = BotExpansionOps.get_fog_attack_forecasts(bot)
        if not forecasts:
            return None
        now = bot._map.turn
        player = bot.general.player
        plan = bot.expansion_plan
        planned = next((option for option in plan.all_paths if isinstance(option, FogInterceptLaunchOption)), None) if (
            plan is not None and plan.calculated_turn == now) else None
        path = bot.curPath if isinstance(bot.curPath, (CommittedGatherBranch, CommittedFogLaunch)) else planned
        moves = [move for move in path.get_move_list() if move is not None] if path is not None else []
        if any(move.source in negatives or (move.dest in negatives and move.dest is not moves[-1].dest) for move in moves):
            moves = []
        dest = moves[-1].dest if moves else None
        delivered = calculate_schedule_arrival_army(moves, player, bot._map, dest) if dest is not None else None
        if delivered is None:
            moves = []
        spent = {move.source for move in moves}
        reserved = bool(moves)  # The stage or first merge may be in flight, not yet at contact.
        lanes: list[FogLaunchCoverage] = []
        for forecast in forecasts:
            rallyIndex = BotExpansionOps._fog_rally_index(forecast, now)
            rally = forecast.lane[rallyIndex]
            checks: list[FogLaunchCoverage] = []
            # A forward contact bid can block one tile outside the friendly border.
            firstIndex = forecast.front - 1 if dest is forecast.lane[forecast.front - 1] else forecast.front
            for index in range(firstIndex, rallyIndex + 1):
                tile = forecast.lane[index]
                eta = forecast.turn_at(index)
                risk = forecast.army_at[index]
                if risk <= 0:
                    continue  # A contact the enemy never reaches isn't proof of a timely block.
                existing = tile.army if tile not in spent and tile.player == player else 0
                available = max(existing, delivered or 0) if tile is dest and now + len(moves) < eta else existing
                checks.append(FogLaunchCoverage(rally, available, risk, eta, reserved))
            if checks:
                lanes.append(max(checks, key=lambda check: check.army - check.risk))
        return min(lanes, key=lambda check: check.army - check.risk, default=None)

    # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_before_choke_launch_at_round_start:
    # fog attacks need concrete gather-plus-march schedules reserved before ordinary captures
    # consume the same turns and stacks.

    @staticmethod
    def get_fog_intercept_launch_options(bot: EklipZBot, negatives: set[Tile],
                                         turnBudget: int) -> list[FogInterceptLaunchOption]:
        """Use the existing gather forest to offer funded contacts on the predicted attack path."""
        gameMap = bot._map
        now = gameMap.turn
        player = bot.general.player
        budget = min(turnBudget, gameMap.remainingCycleTurns)
        if budget <= 0:
            return []
        if isinstance(bot.curPath, CommittedFogLaunch):
            committed = bot.curPath
            if committed.length <= budget and BotExpansionOps.get_fog_launch_invalid_reason(bot, committed, negatives) is None:
                moves = [step for step in committed.get_move_list() if step is not None]
                delivered = calculate_schedule_arrival_army(moves, player, gameMap, moves[-1].dest)
                if delivered is not None:
                    return [FogInterceptLaunchOption(moves, now, committed.econValue, committed.contact, delivered)]
        elif bot.curPath is not None or bot.lastTargetAttackTurn >= now - gameMap.cycleTurn:
            return []

        forecasts = BotExpansionOps.get_fog_attack_forecasts(bot)
        if not forecasts:
            return []
        deadline = bot.fog_launch_deadline
        captureCutoff = deadline.cutoff if deadline is not None and deadline.player == bot.targetPlayer else None
        lane = forecasts[0].lane
        front = forecasts[0].front
        gatherNegatives = BotGatherOps.get_timing_gather_negatives_unioned(bot, set(negatives))
        priorities = BotGatherOps.get_gather_tiebreak_matrix(bot, includeExpansionPlan=False)
        delayCities = not (bot.likely_kill_push and len(gameMap.players[player].cities) > 1)
        gathers: dict[tuple[int, int, bool, bool], list[Move]] = {}

        def gather_for(rallyIndex: int, turns: int, efficient: bool = False, urgent: bool = False) -> list[Move]:
            """Reuse ordinary gather forests; reserve one of four searches for staging."""
            if turns <= 0:
                return []
            key = rallyIndex, turns, efficient, urgent
            if key not in gathers:
                if len(gathers) >= (4 if efficient else 3):
                    return []
                rally = lane[rallyIndex]
                blocked = (negatives - {rally}) | set(lane[front:rallyIndex]) | set(gameMap.swamps)
                _, _, _, nodes = BotGatherOps.get_gather_to_target_tiles(
                    bot, [rally], 0.01, turns, gatherNegatives, skipTiles=blocked,
                    useTrueValueGathered=True, priorityMatrix=priorities,
                    maximizeArmyGatheredPerTurn=efficient, planOnly=True)
                # Tests/test_Expansion.py::ExpansionTests.test_should_expand_left_twos_before_launch:
                # Don't spend a capture-ready 2 as a donor. A 2 on the path of
                # a different donor remains in the ordinary gather tree.
                def keep_gather_child(child: GatherTreeNode) -> bool:
                    tile = child.tile
                    return (bool(child.children) or tile.player != player or tile.army != 2
                            or tile.isCity or tile.isGeneral
                            or not any(dest.visible and dest.player == -1 and dest.army == 0
                                       and not (dest.isObstacle or dest.isCity or dest.isSwamp)
                                       and dest not in negatives for dest in tile.movable))

                pending = list(nodes or ())
                while pending:
                    node = pending.pop()
                    node.children[:] = [child for child in node.children if keep_gather_child(child)]
                    pending.extend(node.children)
                gathers[key] = (get_tree_moves(nodes, BotGatherOps.get_tree_move_most_army_value_distance_factored_func(
                    bot, delayCities=delayCities and not urgent, gatherNodes=nodes)) if nodes else [])
            return gathers[key]

        def arrival_army(moves: list[Move]) -> int | None:
            if not moves or not BotPathingUtils.is_move_safe_valid(bot, moves[0], allowNonKill=False):
                return None
            return calculate_schedule_arrival_army(moves, player, gameMap, moves[-1].dest)

        def capture_value(moves: list[Move]) -> float:
            """Price each captured tile once across the concrete schedule."""
            return sum(1.0 if tile.player == -1 else ITERATIVE_EXPANSION_EN_CAP_VAL
                       for tile in {move.dest for move in moves}
                       if tile.player != player and not tile.isDesert)

        options: list[FogInterceptLaunchOption] = []
        for forecast in forecasts:
            rallyIndex = BotExpansionOps._fog_rally_index(forecast, now)
            if lane[rallyIndex].isSwamp or lane[rallyIndex] in bot.offense_micro_results:
                continue
            setup = min(2, len(lane) - 1 - rallyIndex)
            homeContact = next((index for index in range(front, rallyIndex)
                                if now + setup + rallyIndex - index < forecast.turn_at(index)), None)
            if homeContact is None:
                continue
            contacts = [homeContact]
            forward = lane[front - 1]
            if (forecast is forecasts[-1] and not forecast.already_moving and homeContact == front and forward.visible
                    and not forward.isGeneral and not forward.isObstacle
                    and bot.territories.territoryMap[forward] == player):
                contacts.append(front - 1)
            for index in contacts:
                eta = forecast.turn_at(index)
                risk = forecast.army_at[index]
                contactForecast = forecast
                if index == front - 1 and not forecast.already_moving:
                    risk = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, inTurns=eta - now)
                    contactForecast = FogAttackForecast(
                        lane, front, forecast.origin, forecast.departure,
                        forecast.army_at[:index] + (risk,) + forecast.army_at[index + 1:],
                        forecast.already_moving)
                marchTiles = lane[index:rallyIndex + 1]
                if any(tile in negatives or tile.isSwamp for tile in marchTiles):
                    continue
                march = [Move(source, dest) for source, dest in zip(reversed(marchTiles[1:]), reversed(marchTiles[:-1]))]
                latestGather = min(budget, eta - now - 1) - len(march)
                if latestGather < 0:
                    continue
                seen: set[tuple[Move, ...]] = set()
                for turns in dict.fromkeys((0, latestGather, latestGather // 2)):
                    gatherMoves = gather_for(rallyIndex, turns, urgent=forecast.already_moving)
                    signature = tuple(gatherMoves)
                    if signature in seen or len(gatherMoves) > latestGather:
                        continue
                    seen.add(signature)
                    moves = gatherMoves + march
                    ourArmy = arrival_army(moves)
                    if ourArmy is None:
                        continue
                    x, y = lane[index].coords
                    verdict = 'ok' if ourArmy > risk else 'short'
                    depart = now + len(gatherMoves)
                    bot.viewInfo.add_info_line(f'FOG g{len(gatherMoves)} t{depart}: {ourArmy}v{risk} {x},{y}@{eta} {verdict}')
                    if ourArmy <= risk:
                        continue
                    concreteCaptures = frozenset(move.dest for move in moves if move.dest.player != player)
                    blockedValue, followups, followupValue = BotExpansionOps._price_fog_contact(
                        gameMap, contactForecast, index, ourArmy, now + len(moves), player, bot.targetPlayer,
                        budget, negatives, concreteCaptures)
                    options.append(FogInterceptLaunchOption(
                        moves, now, capture_value(moves) + blockedValue + followupValue,
                        FogLaunchContact(eta, risk, bot.targetPlayer, len(march)), ourArmy, followups, captureCutoff))
        if options:
            return options

        # No winning march: only bid staging if there is time to use the
        # gathered stack and it can meaningfully reinforce the choke.
        if budget < 25:
            return []
        forecast = forecasts[0]
        rallyIndex = BotExpansionOps._fog_rally_index(forecast, now)
        rally = lane[rallyIndex]
        if rally.isSwamp or rally in bot.offense_micro_results:
            return []
        stagingIndex = rallyIndex if forecast.already_moving else front
        eta = forecast.turn_at(stagingIndex)
        stageRisk = forecast.army_at[stagingIndex]
        stageBudget = min(budget, eta - now - 1)
        stage = gather_for(rallyIndex, stageBudget, efficient=True, urgent=forecast.already_moving)
        ourArmy = arrival_army(stage)
        if ourArmy is None or len(stage) > stageBudget or ourArmy * 2 < stageRisk:
            return []
        net_army_per_turn = (ourArmy - rally.army) / max(len(stage), 1)
        if net_army_per_turn < 4.0:
            return []
        stageEcon = (min(1.5, 0.12 * net_army_per_turn) * len(stage)
                     * min(1.0, ourArmy / max(stageRisk, 1)))
        return [FogInterceptLaunchOption(
            stage, now, capture_value(stage) + stageEcon,
            FogLaunchContact(eta, stageRisk, bot.targetPlayer, 0), ourArmy)]

    @staticmethod
    def get_launch_plan_options(bot: EklipZBot, expansionNegatives: typing.Set[Tile], turnBudget: int) -> typing.List[LaunchPlanOption]:
        """
        Builds the FlowExpansion knapsack candidates for a normal launch: the full
        general-origin route to the gather target, valued as ordinary path-capture
        econ plus extrapolated enemy captures for each feasible follow-up count
        N = 0..(remainingCycleTurns - concrete path length) once the route reaches
        the predicted enemy general's main island or an enemy-city goal, with an
        enemy-city goal bonus scaled by loop exploitability against the enemy
        general only.

        The route always starts at the BEGINNING of the launch path (the general) -
        per user direction it is never advanced/trimmed from the last pre-launch
        move; once committed, the serialized curPath progresses normally. Each
        returned LaunchPlanOption shares the same concrete route footprint (the
        FlowExpansion tile mutex makes the N variants mutually exclusive) and its
        launch_turn is the earliest cycle turn the launch may execute, enforced by
        ExpandUtils.find_optimal_expansion_path_to_move_first - never before timing.
        """
        # Once a launch is executing, bot.curPath already carries the committed
        # route and lastTargetAttackTurn is fresh for this cycle; do not
        # manufacture a parallel general-origin option from the army's mid-route
        # position while that commitment is still running.
        if (bot.curPath is not None and bot.lastTargetAttackTurn > 0
                and bot.lastTargetAttackTurn >= bot._map.turn - bot._map.cycleTurn):
            return []

        gatherPath = bot.target_player_gather_path
        generalPath = bot.shortest_path_to_target_player
        if gatherPath is None or generalPath is None or bot.targetPlayer < 0 or bot._map.turn < 50:
            return []
        if gatherPath.start is None or gatherPath.tail is None or generalPath.tail is None:
            return []

        # Match the unattackable-enemy negatives try_find_expansion_move adds for
        # ordinary expansion inputs: the quick-plan caller does not pass them, so
        # the generator excludes unattackable third-party land itself. Tiles on
        # the locked target's team are never rejected - this route exists to
        # reach them (the same exemption attack paths get).
        routeNegatives = set(expansionNegatives)
        for unattackableTile in BotStateQueries.get_ffa_unattackable_tiles(bot):
            if not bot._map.is_tile_on_team_with(unattackableTile, bot.targetPlayer):
                routeNegatives.add(unattackableTile)

        if gatherPath.start.tile is bot.general:
            route = gatherPath
        elif gatherPath.tail.tile is generalPath.tail.tile:
            route = generalPath
        else:
            route = BotPathingUtils.get_path_to_targets(
                bot, {gatherPath.tail.tile}, fromTile=bot.general, preferEnemy=True, negativeTiles=routeNegatives)
        if route is None or route.start is None or route.start.tile is not bot.general:
            return []

        # An actual enemy-city goal keeps the whole affordable approach so its
        # bonus only applies when the city is genuinely reached; every other
        # route ends its concrete path at the first affordable capture inside
        # the predicted enemy general's full island - detached enemy pockets
        # and fog along the way are marched through as real captures, and only
        # land past that island entry is projected +N follow-up captures, not
        # committed hops.
        enemyCityGoal = (route.tail.tile.isCity
                         and bot._map.is_tile_on_team_with(route.tail.tile, bot.targetPlayer))

        # Tests/test_Expansion.py::ExpansionTests.test_should_offer_full_launch_route_to_expansion_before_launch_timing:
        # Traverse detached enemy pockets before projecting captures off their main island.
        mainEnemyTiles = frozenset() if enemyCityGoal else BotTimings.get_launch_enemy_main_tiles(bot)

        # Walk the route simulating a full-send from the general: friendly tiles are
        # gathered through, enemy/neutral tiles are captured when the arriving army
        # can pay defenders + 1 and still keep > 1 behind. Capture econ uses the
        # expansion weight matrix plus 2.05 per target-enemy tile / 1.0 per
        # neutral-or-other tile (same accounting as the normal expansion model);
        # deserts give no land income and swamps cost -1 econ / -1 army.
        remainingTurns = bot._map.remainingCycleTurns
        econMatrix = BotExpansionOps.get_expansion_weight_matrix(bot)
        path = Path()
        path.add_next(bot.general)
        army = bot.general.army
        econValue = 0.0
        reachedMainIsland = False

        # Threat-aware launch pricing: a visible invading enemy army whose
        # threat paths cross the launch corridor is a meeting engagement the
        # column must fight through, not a free walk. Subtract each such
        # army once at the first corridor step its paths reach. Armies still
        # sitting on corridor tiles are already priced as defenders by the
        # walk itself, and fog threats are excluded - speculation cannot
        # honestly nerf a concrete route. Without this the launch priced
        # projected captures on tiles the invasion was about to own, and a
        # deferred launch could outbid the interception that actually stops
        # it (Nlre3Gi9F t71: launch 1.6vt of corridor fantasy vs intercept
        # 1.47vt, bot watched the 23-stack eat the corridor).
        corridorThreatSubtractions: typing.Dict[int, int] = {}
        if bot.threats_we_care_about_by_tile is not None:
            routeTileList = route.tileList
            routeTileSet = set(routeTileList)
            for threatTile, threatList in bot.threats_we_care_about_by_tile.items():
                if not threatTile.visible or threatTile.army <= 1:
                    continue
                if threatTile in routeTileSet:
                    # an army sitting on the corridor is already charged as
                    # defenders when the walk steps onto its tile.
                    continue
                earliestStep = None
                for threat in threatList:
                    if threat.path is None:
                        continue
                    for stepIndex in range(1, len(routeTileList)):
                        if routeTileList[stepIndex] in threat.path.tileSet:
                            if earliestStep is None or stepIndex < earliestStep:
                                earliestStep = stepIndex
                            break
                if earliestStep is not None:
                    corridorThreatSubtractions[earliestStep] = (
                        corridorThreatSubtractions.get(earliestStep, 0)
                        + threatTile.army)

        threatSubtractionApplied = 0
        threatSubtractionKilledWalk = False
        for step, tile in enumerate(route.tileList[1:min(remainingTurns, turnBudget) + 1], 1):
            if (tile in routeNegatives or tile.isMountain
                    or (tile.isObstacle and not tile.isCity)
                    or (tile.isGeneral and not bot._map.is_tile_friendly(tile))):
                break
            corridorSubtraction = corridorThreatSubtractions.get(step)
            if corridorSubtraction is not None:
                army -= corridorSubtraction
                threatSubtractionApplied += corridorSubtraction
                if army <= 1:
                    threatSubtractionKilledWalk = True
                    break
            if bot._map.is_tile_friendly(tile):
                # Tests/test_Expansion.py::ExpansionTests.test_should_not_defer_usable_launch_into_round_end:
                # plain friendly land tiles never contribute launch army: a big stack sitting on
                # ordinary land along the route is the attack already in progress (its column
                # drains the corridor behind it to 1s, so any big land-tile stack IS the moving
                # force), not reinforcements waiting to join. In the fQ6kJJI6Q t78 repro a phantom
                # 2-army general re-launch priced itself at 29.5v by counting the 15+ army of its
                # own advancing chain and trickled the general down the corridor behind the launch.
                # Cities still resupply normally - a city is infrastructure, not corridor.
                if not tile.isCity:
                    pass
                else:
                    if army <= 1:
                        break
                    army += tile.army - 1
            else:
                defenders = max(tile.army, 0)
                if tile.isCity and tile.player >= 0:
                    defenders += (step - 1) // 2
                if army - 1 <= defenders:
                    break
                army -= defenders + 1
                econValue += econMatrix.raw[tile.tile_index]
                if tile.isSwamp:
                    army -= 1
                    econValue -= 1.0
                elif not tile.isDesert:
                    if bot._map.is_player_on_team_with(bot.targetPlayer, tile.player):
                        econValue += ITERATIVE_EXPANSION_EN_CAP_VAL
                    else:
                        econValue += 1.0
            path.add_next(tile)
            if tile in mainEnemyTiles and bot._map.is_tile_on_team_with(tile, bot.targetPlayer):
                reachedMainIsland = True
                break
        reachedCity = enemyCityGoal and path.tail.tile is route.tail.tile
        firstMove = path.get_first_move()
        if (bot.general in routeNegatives or firstMove is None
                or not BotPathingUtils.is_move_safe_valid(bot, firstMove, allowNonKill=False)):
            # When the corridor-threat subtraction itself zeroed the column before the
            # route even produced a first move, the launch verdict must still be visible:
            # otherwise a turn where no launch is offered shows neither an eval line nor
            # any reason, and the threat-aware pricing looks like it never ran (Nlre3Gi9F
            # t71: the visible inbound 24 subtracted the whole 24-army column at step 1).
            if threatSubtractionKilledWalk and firstMove is None:
                bot.viewInfo.add_info_line(
                    f'EXP LAUNCH DEAD en{threatSubtractionApplied} meets corridor')
            return []
        path.value = army

        # Projections only exist once the concrete route actually reaches the
        # enemy general's main island (or an enemy-city goal); a route
        # truncated in our own territory or inside detached pockets gets N=0
        # only - no made-up captures. maxLength keeps the eval denominators
        # truthful for that N=0-only case (it equals remainingTurns whenever
        # projections run).
        turnLimitedMaxCaptures = remainingTurns - path.length if reachedMainIsland or reachedCity else 0
        if turnLimitedMaxCaptures < 0:
            return []
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_make_full_use_of_army:
        # projected follow-ups are lead-army captures, not free map-wide income. Each
        # projected enemy capture must move the lead off its tile (leaving 1 behind)
        # and beat at least a 1-army defender, so it costs at least 2 of the exact
        # post-route army. This uses the same army//2 projection cost model the
        # interception recapture extension already uses; exact movement depends on
        # the defenders and branch geometry the projection cannot know. Without
        # this cap a general launch that concretely arrives with 1 army still
        # priced every remaining round turn as an enemy capture.
        # Tests/test_ArmyTracker.py::ArmyTrackerTests.test_should_not_mark_fog_city_as_neutral_wtf:
        # a launch route whose projected surviving army goes negative cannot project negative
        # follow-up captures; negative maxCaptures can cancel path.length and crash the launch
        # evaluation itself with a zero-length denominator.
        armyLimitedMaxCaptures = max(0, army // 2)
        maxCaptures = min(turnLimitedMaxCaptures, armyLimitedMaxCaptures)
        maxLength = path.length + maxCaptures

        # Enemy-city goal bonus: reaching an enemy city at the concrete route tail
        # earns (remaining turns after the route) // 4 extra projected captures,
        # scaled by the city's loop exploitability against the predicted enemy
        # general only (CityAnalyzer limits that analysis to the 3 closest enemy
        # cities; get_enemy_city_loop_factor returns 1.0 on anchor mismatch).
        cityBonus = 0.0
        if reachedCity:
            cityBonus = float(maxCaptures // 4)
            city = path.tail.tile
            cityScore = bot.cityAnalyzer.enemy_city_scores.get(city)
            expectedEnemyGeneralPosition = bot.targetPlayerExpectedGeneralLocation
            if (cityBonus > 0 and cityScore is not None
                    and expectedEnemyGeneralPosition is not None
                    and cityScore.loop_exploitability > 0):
                loopExploitabilityValue = bot.cityAnalyzer.get_enemy_city_loop_factor(city, expectedEnemyGeneralPosition)
                if loopExploitabilityValue > 1.0:
                    cityBonus *= loopExploitabilityValue
                    bot.viewInfo.add_info_line(f'LOOP EXPLOITABLE CITY {city} VS GEN {expectedEnemyGeneralPosition}: {loopExploitabilityValue}')

        launchTurn = BotExpansionOps.get_scheduled_launch_turn(bot)
        baseValue = econValue + cityBonus
        maxValue = baseValue + maxCaptures * ITERATIVE_EXPANSION_EN_CAP_VAL
        threatSubText = f' sub{threatSubtractionApplied}' if threatSubtractionApplied > 0 else ''
        bot.viewInfo.add_info_line(
            f'EXP LAUNCH EVAL {path.start.tile}->{path.tail.tile} t{launchTurn} '
            f'N=0 {baseValue:.2f}v/{path.length}t ({baseValue / path.length:.2f}v/t) '
            f'N={maxCaptures} {maxValue:.2f}v/{maxLength}t ({maxValue / maxLength:.2f}v/t) '
            f'cityBonus={cityBonus:.2f}{threatSubText}')
        return [LaunchPlanOption(path, n, launchTurn, baseValue + n * ITERATIVE_EXPANSION_EN_CAP_VAL)
                for n in range(maxCaptures + 1)]

    @staticmethod
    def get_opportunistic_expansion_candidate(
            bot: EklipZBot,
            option: TilePlanInterface,
            offenseNegativeTileSet: typing.Set[Tile],
    ) -> OpportunisticExpansionCandidate | None:
        """Return an expansion option only when it is legal for opportunistic mid-gather execution.

        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_waffle_about_need_to_kill_tiles:
        uncommitted expansion may only be an immediate frontier capture. A multi-move plan is
        legal only as a short high-value committed route that does not consume the target-player
        gather path or offense-negative tiles and does not strand more than
        standingArmy / 60 + 1 surplus army on terminal tiles. All rejection happens here, before
        the consumer picks a candidate, so another legal plan in the same expansion bundle can win.
        """
        if isinstance(option, WrpHuntOption) or option.length <= 0 or option.requiredDelay > 0:
            return None
        move = option.get_first_move()
        if move is None:
            return None
        if move.source.player != bot._map.player_index or move.source.army <= 1:
            return None
        if not BotPathingUtils.is_move_safe_valid(bot, move):
            return None
        if not option.tileSet.isdisjoint(offenseNegativeTileSet):
            return None
        if bot.target_player_gather_path is not None and not bot.timings.in_launch_timing(bot._map.turn):
            if not option.tileSet.isdisjoint(bot.target_player_gather_path.tileSet):
                return None

        if option.length == 1:
            isCaptureLeaf = SearchUtils.any_where(
                bot.captureLeafMoves,
                lambda leafMove: (
                    leafMove.source.tile_index == move.source.tile_index
                    and leafMove.dest.tile_index == move.dest.tile_index
                )
            )
            if not isCaptureLeaf:
                return None
            return OpportunisticExpansionCandidate(option, move, False)

        if option.length >= 5:
            return None
        if option.econValue / option.length < 1.0:
            return None

        moveList = option.get_move_list()
        if len(moveList) != option.length or any(moveInPlan is None for moveInPlan in moveList):
            return None
        unusedArmy = calculate_schedule_terminal_unused_army(
            typing.cast(typing.Sequence[Move], moveList),
            bot._map.player_index,
            bot._map,
            lambda tile: tile.army,
        )
        maxUnusedArmy = bot.player.standingArmy / 60 + 1
        if unusedArmy is None or unusedArmy > maxUnusedArmy:
            return None
        # A split leaf schedule continues by re-bidding its validated remainder,
        # not by giving this expansion option a curPath priority override.
        return OpportunisticExpansionCandidate(option, move, not is_leaf_split_schedule(option))

    @staticmethod
    def commit_opportunistic_expansion_plan(
            bot: EklipZBot,
            candidate: OpportunisticExpansionCandidate,
    ) -> Move:
        """Commit a legal opportunistic multi-turn expansion route and return its first move.

        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_waffle_about_need_to_kill_tiles:
        segmented flow plans keep their first move in curPath because init_turn advances them from
        the delta-validated executed move; unsegmented plans use the legacy curPath contract and
        therefore store the post-first-move remainder. Mixing those two contracts either double-
        consumes the first hop or invalidates the route as soon as it starts.
        """
        committedPath = candidate.option.clone()
        if committedPath.flow_paths:
            bot.curPath = committedPath
        else:
            if committedPath.get_first_move() is not None:
                committedPath.pop_first_move()
            if committedPath.length <= 0 or committedPath.get_first_move() is None:
                bot.curPath = None
            else:
                bot.curPath = committedPath
        return candidate.move

    @staticmethod
    def mark_fog_launch_departure(bot: EklipZBot, path: CommittedFogLaunch) -> None:
        """Mark the concrete fog march as an attack once its gather turns finish."""
        bot.lastTargetAttackTurn = bot._map.turn
        bot.fog_launch_deadline = None
        bot.viewInfo.add_info_line(f'FOG march: meet by t{path.contact.turn}')

    @staticmethod
    def commit_launch(bot: EklipZBot, path: LaunchPlanOption, move: Move) -> Move:
        """
        Commits an executed LaunchPlanOption: serializes the concrete route into
        bot.curPath (already round-tripped through bot_cur_path) so later turns
        continue the launch instead of restarting from the general, marks the
        target-attack turn, and logs the fundamental launch decision.
        """
        if isinstance(path, FogInterceptLaunchOption):
            x, y = path.get_move_list()[-1].dest.coords
            if path.contact.march_moves == 0:
                bot.viewInfo.add_info_line(f'FOG stage {x},{y}: {int(path.path.value)}v{path.contact.enemy_army}')
            elif path.gather_turns > 0:
                bot.fog_launch_deadline = FogLaunchDeadline(path.contact.player, min(path.capture_cutoff, bot._map.turn + bot._map.remainingCycleTurns))
                bot.viewInfo.add_info_line(f'FOG reserve t{path.launch_turn + path.gather_turns} -> {x},{y}@{path.contact.turn}')
            else:
                committed = CommittedFogLaunch(path.get_move_list(), path.econValue, path.contact)
                bot.curPath = committed
                bot.flow_cur_path_advanced_turn = bot._map.turn
                BotExpansionOps.mark_fog_launch_departure(bot, committed)
                return move
            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_always_make_sure_we_launch_a_big_attack_even_for_early_moved_up_round_plans:
            # Don't strand a pulled stack between the leaf and its first merge.
            branch = path.initial_gather_branch(bot.general.player)
            if len(branch) > 1:
                bot.curPath = CommittedGatherBranch(branch)
                bot.curPathPrio = -1
                bot.flow_cur_path_advanced_turn = bot._map.turn
                bot.viewInfo.add_info_line(f'FOG branch {move.source}>{branch[-1].dest} {len(branch)}t')
            bot.last_leaf_moves.append(move)
            if move.source.isCity or move.source.isGeneral:
                bot.cities_gathered_this_cycle.add(move.source)
            if move.dest.isCity and move.dest.player == bot.general.player:
                bot.cities_gathered_this_cycle.discard(move.dest)
            return move
        # Tests/test_Expansion.py::ExpansionTests.test_should_not_defer_usable_launch_into_round_end:
        # never curpath the whole launch: the committed route only needs to carry the launch head
        # far enough that the attack is visibly rolling. A full-length curpath keeps pulling the
        # general's regen trickle into the corridor behind the launch instead of letting the bot
        # re-evaluate toward real enemy land as information emerges. Cap at the first third of the
        # route (never more than half).
        curpathLen = max(1, min(path.path.length // 3, path.path.length // 2))
        bot.curPath = path.path.get_subsegment(curpathLen)
        bot.lastTargetAttackTurn = bot._map.turn
        bot.viewInfo.add_info_line(f'EXP LAUNCH PLAY {path.econValue:.2f}v/{path.length}t {move}')
        return move

    @staticmethod
    def calculate_path_capture_econ_values(bot: EklipZBot, launchPath, turnsLeftInCycle, negativeTiles: typing.Set[Tile] | None = None) -> typing.Tuple[int, int, int, int, int, int, int]:
        econMatrix = BotExpansionOps.get_expansion_weight_matrix(bot)

        army = 0
        turns = -1
        enCaps = 0
        neutCaps = 0
        distToFirstCap = -1
        distToFirstFogTile = -1
        friendlyArmy = 0
        econVal = 0
        for tile in launchPath.tileList:
            turns += 1
            isFriendly = bot._map.is_tile_friendly(tile)
            if isFriendly:
                army += tile.army - 1
                friendlyArmy += tile.army - 1
            else:
                army -= tile.army + 1

                if distToFirstFogTile == -1 and not tile.visible:
                    distToFirstFogTile = turns

                if army < 0:
                    break

                if distToFirstCap == -1:
                    distToFirstCap = turns

                econVal += econMatrix.raw[tile.tile_index]

                if tile.isSwamp:
                    army -= 1
                    econVal -= 1
                elif not tile.isDesert:
                    if bot._map.is_player_on_team_with(bot.targetPlayer, tile.player):
                        enCaps += 1
                    else:
                        neutCaps += 1

            if army <= 0:
                break
            if turns >= turnsLeftInCycle:
                break

        if distToFirstCap == -1:
            distToFirstCap = launchPath.length
        if distToFirstFogTile == -1:
            distToFirstFogTile = launchPath.length

        econVal += 2 * enCaps + neutCaps

        return distToFirstFogTile, enCaps, neutCaps, turns, econVal, army, friendlyArmy

    @staticmethod
    def make_second_25_move(bot: EklipZBot, offenseNegativeTileSet: typing.Set[Tile]) -> Move | None:
        if bot._map.turn >= 100 or BM.BotTargeting.BotTargeting.is_ffa_situation(bot) or bot.completed_first_100 or bot._map.is_2v2 or bot.targetPlayer == -1:
            return None

        foundEnemy = SearchUtils.any_where(bot.targetPlayerObj.tiles, lambda t: t.visible)

        cutoff = 67
        if foundEnemy:
            cutoff = 67

        if bot._map.turn > cutoff:
            return None

        if bot.curPath is not None:
            if bot.general in bot.curPath.tileSet:
                bot.info(f'f50 clearing general-containing curPath before flow expansion reuse {bot.curPath}')
                bot.curPath = None
            elif bot.curPath.start is not None and bot.curPath.start.next is not None and bot.curPath.start.tile.army - 1 > bot.curPath.start.next.tile.army:
                (foundMove, move) = BotPathingUtils.continue_cur_path(bot, threat=None, defenseCriticalTileSet=set())
                if foundMove:
                    return move

        expansionMap = BotExpansionOps.get_expansion_weight_matrix(bot)
        nearbyGeneralCapturePaths = [
            move.dest
            for move in bot.captureLeafMoves
            if move.source == bot.general
               and move.source.army - 1 > move.dest.army
               and not move.dest.isObstacle
               and not bot._map.is_tile_friendly(move.dest)
        ]
        reservedGeneralCapture = None
        if len(nearbyGeneralCapturePaths) > 0:
            reservedGeneralCapture = max(nearbyGeneralCapturePaths, key=lambda tile: expansionMap.raw[tile.tile_index])
            bot.viewInfo.add_targeted_tile(reservedGeneralCapture, TargetStyle.GREEN, radiusReduction=8)

        if bot.expansion_plan is None or bot.expansion_plan.calculated_turn != bot._map.turn:
            return None

        selectedPath = bot.expansion_plan.selected_option
        # LaunchPlanOption routes are excluded here: this shortcut returns a bare first
        # move with no commit_launch/curPath and no launch-turn check, so it must never
        # bypass launch timing or strand the route.
        allPaths = [
            path
            for path in bot.expansion_plan.all_paths
            if not isinstance(path, LaunchPlanOption)
            and (reservedGeneralCapture is None or reservedGeneralCapture not in path.tileSet)
        ]
        if isinstance(selectedPath, LaunchPlanOption):
            selectedPath = None
        if selectedPath is not None and reservedGeneralCapture is not None and reservedGeneralCapture in selectedPath.tileSet:
            selectedPath = allPaths[0] if len(allPaths) > 0 else None
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_waffle_about_need_to_kill_tiles:
        # f50 is an opportunistic mid-gather consumer, not permission to start arbitrary
        # gather-prefixed flow schedules. Evaluate the legality of every candidate before
        # choosing one; ineligible bundle members are skipped so another leaf/committed plan
        # can still be used instead of the turn being vetoed after selection.
        selectedCandidate: OpportunisticExpansionCandidate | None = None
        for path in allPaths:
            candidate = BotExpansionOps.get_opportunistic_expansion_candidate(bot, path, offenseNegativeTileSet)
            if candidate is not None and not candidate.move.source.isGeneral:
                if selectedPath is not path:
                    bot.info(f'f50 delaying general launch for flow path {path}')
                selectedPath = path
                selectedCandidate = candidate
                break

        if selectedCandidate is None and selectedPath is not None:
            selectedCandidate = BotExpansionOps.get_opportunistic_expansion_candidate(bot, selectedPath, offenseNegativeTileSet)

        if selectedCandidate is not None:
            selectedMove = selectedCandidate.move
            bot.info(f'f50 FlowExpansion {selectedPath.econValue:.2f}/{selectedPath.length}t {selectedMove}')
            if selectedCandidate.requires_commit:
                return BotExpansionOps.commit_opportunistic_expansion_plan(bot, selectedCandidate)
            return selectedMove

        if selectedPath is not None:
            bot.info(f'f50 unsafe FlowExpansion {selectedPath.get_first_move()}')
            return None

        bot.completed_first_100 = True

        return None

    @staticmethod
    def check_army_out_of_play_ratio(bot: EklipZBot) -> bool:
        """
        0.0 means all army is in the core play area
        1.0 means all army is outside the core play area.
        0.5 means hella sketchy, half our army is outside the play area.
        @return:
        """
        bot.out_of_play_tiles = set()
        # UnitTests/test_BotExpansionOps.py::BotExpansionOpsUnitTests.test_out_of_play_scan_preserves_active_far_gather_budget:
        # Expire the remaining budget, not a freshly reset one; the turn loop owns the countdown.
        if bot.force_far_gathers and bot.force_far_gathers_turns <= 0:
            bot.force_far_gathers_turns = 0
            bot.force_far_gathers_sleep_turns = 50
            bot.force_far_gathers = False

        if bot._map.is_2v2 and bot.teammate_general is not None:
            return False

        if bot._map.turn < 100 and not bot.is_weird_custom:
            return False

        if bot.targetPlayer == -1 or bot.shortest_path_to_target_player is None:
            return False

        inPlaySum = 0
        medPlaySum = 0
        outOfPlaySum = 0
        outOfPlayCount = 0
        nearOppSum = 0
        genPlayer = bot._map.players[bot.general.player]
        pathLen = bot.board_analysis.intergeneral_analysis.shortestPathWay.distance
        inPlayCutoff = pathLen + pathLen * (bot.behavior_out_of_play_distance_over_shortest_ratio / 2)
        mediumRangeCutoff = pathLen + pathLen * bot.behavior_out_of_play_distance_over_shortest_ratio

        outOfPlayTiles = bot.out_of_play_tiles
        for tile in genPlayer.tiles:
            genDist = bot.board_analysis.intergeneral_analysis.aMap.raw[tile.tile_index]
            enDist = bot.board_analysis.intergeneral_analysis.bMap.raw[tile.tile_index]
            if genDist > enDist * 2:
                nearOppSum += tile.army - 1
                continue
            if tile.isGeneral:
                continue

            pathWay = bot.board_analysis.intergeneral_analysis.pathWayLookupMatrix.raw[tile.tile_index]
            if pathWay is None:
                bot.viewInfo.add_info_line(f'tile {str(tile)} had no pathway...? genDist{genDist} enDist{enDist}')

            if pathWay is not None and pathWay.distance <= inPlayCutoff:
                inPlaySum += tile.army - 1
            elif pathWay is not None and pathWay.distance < mediumRangeCutoff:
                medPlaySum += tile.army - 1
            else:
                outOfPlaySum += tile.army - 1
                outOfPlayCount += 1
                outOfPlayTiles.add(tile)

        total = medPlaySum + inPlaySum + outOfPlaySum + nearOppSum
        if total == 0:
            return False

        hugeGameOffset = 0
        realTotal = total
        incMedium = medPlaySum // 2
        if total > 90:
            hugeGameOffset = int((total - 90) ** 0.8)
            total = 90 + hugeGameOffset
            incMedium = 0

        inPlayRat = inPlaySum / total
        medPlayRat = medPlaySum / total
        outOfPlaySumFactored = outOfPlaySum - nearOppSum // 3 + incMedium
        outOfPlayRat = outOfPlaySumFactored / total

        aboveOutOfPlay = outOfPlayRat > bot.behavior_out_of_play_defense_threshold

        tilesMinusDeserts = bot.player.tileCount - len(bot.player.deserts)
        if outOfPlayRat > 1.4 and (tilesMinusDeserts > 150 or bot.player.cityCount > 5 or len(bot.defensive_spanning_tree) > 50):
            # Tests/test_AllIn.py::test_should_keep_timed_all_in_over_far_gathers
            # An attacking army positioned far from the shortest inter-general path
            # reads as "out of play", so a live timed all-in / cyclic winning gather
            # must not be hijacked by force_far_gathers pulling that army back.
            if bot.force_far_gathers_sleep_turns <= 0 and not bot.force_far_gathers \
                    and not BotStateQueries.is_timed_all_in_or_cyclic_active(bot):
                bot.force_far_gathers = True
                bot.force_far_gathers_turns = bot._map.remainingCycleTurns
                minTurns = max(tilesMinusDeserts // 2, len(bot.defensive_spanning_tree) + outOfPlayCount // 2, outOfPlayCount) + bot.board_analysis.inter_general_distance * outOfPlayRat
                while bot.force_far_gathers_turns <= minTurns:
                    bot.force_far_gathers_turns += 50
                cap = outOfPlayCount
                if bot.target_player_gather_path:
                    cap += int(bot.target_player_gather_path.length / 2)
                if bot.force_far_gathers_turns > cap:
                    bot.force_far_gathers_turns = cap

        bot.viewInfo.add_stats_line(
            f'out-of-play {outOfPlayRat:.2f} {aboveOutOfPlay} {total:.0f}@dist{mediumRangeCutoff:.1f}: OUT{outOfPlaySum}-OPP{nearOppSum}+MF{incMedium}'
            f' ({outOfPlayRat:.2f}>{bot.behavior_out_of_play_defense_threshold:.2f}), IN{inPlaySum}({inPlayRat:.2f}), MED{medPlaySum}({medPlayRat:.2f}),'
            f' Tot{total} ogTot{realTotal} (huge {hugeGameOffset}, inCut {inPlayCutoff:.1f}, medCut {mediumRangeCutoff:.1f}), botShortestRat {bot.behavior_out_of_play_distance_over_shortest_ratio:.2f}, pathLen {pathLen}')

        return aboveOutOfPlay

    @staticmethod
    def get_far_gather_priority_matrix(bot: EklipZBot, negativeTiles: set[Tile]) -> MapMatrixInterface[float]:
        """Add a PCST prize for rallying large out-of-play stacks toward the enemy general."""
        matrix = BotGatherOps.get_gather_tiebreak_matrix(bot)
        if not bot.out_of_play_tiles or bot.targetPlayer < 0:
            return matrix
        enemyGeneral = bot._map.generals[bot.targetPlayer]
        if enemyGeneral is not None and enemyGeneral.discovered:
            candidates = [enemyGeneral]
        elif bot.targetPlayer < len(bot.alt_en_gen_positions):
            candidates = [tile for tile in bot.alt_en_gen_positions[bot.targetPlayer]
                          if not tile.discovered and not tile.isObstacle and tile not in negativeTiles]
        else:
            return matrix
        if not candidates:
            return matrix

        # Tests/test_AllIn.py::AllInTests.test_should_probe_inbound_flank_with_out_of_position_army:
        # Weight the stranded stack before PCST builds the forest; leaf ordering
        # cannot bring in a stack that is absent from the forest.
        dists = SearchUtils.build_distance_map_matrix_with_skip(bot._map, candidates, skipTiles=negativeTiles)
        intergeneral = bot.board_analysis.intergeneral_analysis
        directDistance = max(1, intergeneral.shortestPathWay.distance)
        scores: dict[Tile, float] = {}
        largestMovableArmy = 0
        for tile in bot.out_of_play_tiles:
            if tile in negativeTiles or tile.player != bot.general.player or tile.army <= 1 or dists[tile] >= 1000:
                continue
            path = intergeneral.pathWayLookupMatrix.raw[tile.tile_index]
            if path is None or path.distance <= directDistance:
                continue
            movableArmy = tile.army - 1
            outOfPlayFactor = (path.distance - directDistance) / directDistance
            scores[tile] = movableArmy ** 2 * outOfPlayFactor / max(1, dists[tile])
            largestMovableArmy = max(largestMovableArmy, movableArmy)
        if scores:
            # Keep the bonus in army units so squared scores cannot swamp the forest search.
            scale = largestMovableArmy / max(scores.values())
            for tile, score in scores.items():
                matrix.raw[tile.tile_index] += score * scale
        return matrix

    @staticmethod
    def _should_use_iterative_negative_expand(bot: EklipZBot) -> bool:
        if bot._map.turn < 150:
            return False
        return bot.expansion_use_iterative_negative_tiles

    @staticmethod
    def _add_expansion_threat_negs(bot: EklipZBot, negs: typing.Set[Tile]):
        logbook.info(f'starting expansion threat negs: {[t for t in negs]}')
        if bot.threat is None:
            return

        if bot.threat.threatType == ThreatType.Kill:
            pinningSource = (getattr(bot, 'offense_pinned_blockers', None) or {}).get(bot.threat.path.start.tile)
            if pinningSource is not None:
                logbook.info(f'  Skipping threat negs for {bot.threat.path.start.tile} (pinned by {pinningSource})')
                bot.army_interceptor.ensure_threat_army_analysis(bot.threat)
                return

            turn = bot._map.turn
            for tile in bot.threat.path.tileList:
                if turn % 50 == 0 and turn != bot._map.turn:
                    break
                turn += 1
                if bot._map.team_ids_by_player_index[tile.player] != bot._map.team_ids_by_player_index[bot.general.player] or bot.threat.threatValue > 0:
                    if tile not in negs:
                        logbook.info(f"  Added neg {tile}, turn {turn}")
                        negs.add(tile)

        bot.army_interceptor.ensure_threat_army_analysis(bot.threat)

    @staticmethod
    def get_first_25_expansion_distance_priority_map(bot) -> typing.Tuple[MapMatrixInterface[int] | typing.List[MapMatrixInterface[int]], typing.Set[Tile]]:
        """
        Returns a matrix of big-number=bad expansion priorities, and skip tiles (if teams).
        Safe to be modified.

        @return:
        """
        if BM.BotTargeting.BotTargeting.is_ffa_situation(bot):
            return BotExpansionOps._get_avoid_other_players_expansion_matrix(bot), set()

        numberStartTargets = 2

        if bot.targetPlayer != -1:
            tgs, enDistMap = BM.BotTargeting.BotTargeting._get_furthest_apart_3_enemy_general_locations(bot, bot.targetPlayer)
            validGeneralPositions = bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer].raw
            targetCounts: typing.Dict[Tile, int] = {}
            for tg in tgs:
                tgDistMap = SearchUtils.build_distance_map_matrix(bot._map, [tg])
                targetCounts[tg] = sum(1 for tile in bot._map.tiles_by_index if validGeneralPositions[tile.tile_index] and tgDistMap.raw[tile.tile_index] <= 7)
            tgs.sort(key=lambda target: targetCounts[target], reverse=True)
        else:
            tgs = BM.BotTargeting.BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=12)[0:numberStartTargets]

            if len(tgs) < numberStartTargets:
                tgs = BM.BotTargeting.BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=8)[0:numberStartTargets]

            for tg in tgs:
                bot.viewInfo.add_targeted_tile(tg, TargetStyle.TEAL)

            enDistMap = SearchUtils.build_distance_map_matrix(bot._map, tgs)

        distMaps = [SearchUtils.build_distance_map_matrix(bot._map, [tg]) for tg in tgs]
        if len(distMaps) == 0:
            distMaps = [enDistMap]
        skipTiles = set()

        if bot._map.is_2v2 and bot.teammate_general is not None:
            if bot._map.turn < 46:
                expandPlanSizeIndicated = len(bot.tiles_pinged_by_teammate_this_turn) + len(bot._map.players[bot.teammate_general.player].tiles)
                if len(bot.tiles_pinged_by_teammate_this_turn) > 3 and expandPlanSizeIndicated > 18:
                    bot.viewInfo.add_info_line(f'reset team f25, received teammate tile pings indicative of full expansion plan')
                    bot._tiles_pinged_by_teammate_first_25 = set()

                for t in bot.tiles_pinged_by_teammate_this_turn:
                    bot._tiles_pinged_by_teammate_first_25.add(t)

            if bot._map.turn > 12 or not bot.teammate_communicator.is_team_lead or not bot.teammate_communicator.is_teammate_coordinated_bot:
                skipTiles = bot._tiles_pinged_by_teammate_first_25.copy()

            usDist = bot._map.distance_mapper.get_tile_dist_matrix(bot.general)

            for distMap in distMaps:
                for tile in bot._map.get_all_tiles():
                    distMap[tile] -= usDist[tile] // 2
                    distMap[tile] += BotPathingUtils.get_distance_from_board_center(bot, tile, center_ratio=0.75)

            teammateDistanceDropoffPoint = 9
            for teammate in bot._map.teammates:
                teammateDistances = SearchUtils.build_distance_map_matrix(bot._map, [bot._map.generals[teammate]])
                for distMap in distMaps:
                    for otherTile in bot._map.get_all_tiles():
                        if teammateDistances[otherTile] < usDist[otherTile]:
                            distMap[otherTile] += 3 * teammateDistanceDropoffPoint - 3 * teammateDistances[otherTile]

            if len(skipTiles) == 0:
                if not bot._spawn_cramped:
                    teammateAnalysis = ArmyAnalyzer(bot._map, bot.general, bot.teammate_general)
                    for tile in teammateAnalysis.shortestPathWay.tiles:
                        if tile == bot.general:
                            continue
                        if teammateAnalysis.aMap[tile] > teammateAnalysis.bMap[tile] or (teammateAnalysis.aMap[tile] == teammateAnalysis.bMap[tile] and not bot.teammate_communicator.is_team_lead):
                            logbook.info(f' adding f25 skiptile {tile} due to proximity to ally gen')
                            skipTiles.add(tile)
                else:
                    skipTiles.update(bot.teammate_general.movable)

        elif bot._map.remainingPlayers == 2:
            usDist = bot._map.distance_mapper.get_tile_dist_matrix(bot.general)
            aggregateDistMap = SearchUtils.build_distance_map_matrix(bot._map, [bot.general])
            for tile in bot._map.get_all_tiles():
                aggregateDistMap[tile] = 0 - aggregateDistMap[tile]
                aggregateDistMap[tile] += enDistMap[tile]
                aggregateDistMap[tile] += BotPathingUtils.get_distance_from_board_center(bot, tile, center_ratio=0.85)
            for distMap in distMaps:
                for tile in bot._map.get_all_tiles():
                    distMap[tile] -= usDist[tile]
                    distMap[tile] += BotPathingUtils.get_distance_from_board_center(bot, tile, center_ratio=0.85)
            distMaps.insert(0, aggregateDistMap)
        elif bot._map.remainingPlayers > 2:
            for distMap in distMaps:
                for tile in bot._map.get_all_tiles():
                    distMap[tile] -= BotPathingUtils.get_distance_from_board_center(bot, tile, center_ratio=0.15)
        else:
            raise AssertionError("The fuck?")

        distMap = distMaps[0]
        for tile in bot._map.get_all_tiles():
            if isinstance(distMap[tile], float):
                bot.viewInfo.midLeftGridText[tile] = f'f{distMap[tile]:.1f}'
            else:
                bot.viewInfo.midLeftGridText[tile] = f'f{str(distMap[tile])}'
            if tile in skipTiles:
                bot.viewInfo.add_targeted_tile(tile, TargetStyle.RED, radiusReduction=6)

        return distMaps, skipTiles

    @staticmethod
    def get_expansion_weight_matrix(bot: EklipZBot, copy: bool = False, mult: int = 1) -> MapMatrixInterface[float]:
        if bot._expansion_value_matrix is None:
            logbook.info(f'rebuilding expansion weight matrix for turn {bot._map.turn}')
            if BotStateQueries.is_still_ffa_and_non_dominant(bot):
                bot._expansion_value_matrix = BotExpansionOps._get_avoid_other_players_expansion_matrix(bot)
            else:
                bot._expansion_value_matrix = BotExpansionOps._get_standard_expansion_capture_weight_matrix(bot)

        if mult != 1:
            copyMat = bot._expansion_value_matrix.copy()
            for t in bot._map.get_all_tiles():
                copyMat.raw[t.tile_index] *= mult

            return copyMat

        if copy:
            return bot._expansion_value_matrix.copy()

        return bot._expansion_value_matrix

    @staticmethod
    def look_for_ffa_turtle_move(bot: EklipZBot) -> Move | None:
        """

        @return:
        """
        haveSeenOtherPlayer: bool = False
        neutCity: Tile | None = None
        nearEdgeOfMap: bool = BotPathingUtils.get_distance_from_board_center(bot, bot.general, center_ratio=0.25) > 5

        if not neutCity or haveSeenOtherPlayer:
            return None

        remainingCycleTurns = 50 - bot._map.turn % 50
        potentialGenBonus = remainingCycleTurns // 2
        sumArmy = BotCombatOps.sum_player_army_near_tile(bot, neutCity, distance=100, player=bot.general.player)
        if sumArmy + potentialGenBonus - 3 > neutCity.army:
            path, move = BM.BotCityOps.BotCityOps.capture_cities(bot, negativeTiles=set(), forceNeutralCapture=True)
            if move is not None:
                bot.info(f'AM I NOT TURTLEY ENOUGH FOR THE TURTLE CLUB? {move}')
                return move
            if path is not None:
                bot.info(f'AM I NOT TURTLEY ENOUGH FOR THE TURTLE CLUB? {str(path)}')
                return BotPathingUtils.get_first_path_move(bot, path)

        return None

    @staticmethod
    def try_gather_tendrils_towards_enemy(bot: EklipZBot, turns: int | None = None) -> Move | None:
        return None

    @staticmethod
    def _get_expansion_plan_exploration_move(bot: EklipZBot, armyCutoff: int, negativeTiles: typing.Set[Tile]) -> Move | None:
        move = None
        maxPath: TilePlanInterface | None = None
        maxEffectiveArmy = 0
        if bot.expansion_plan is None:
            return None
        for path in bot.expansion_plan.all_paths:
            # Launch routes execute only through the timed commit path, never as a
            # bare exploration first-move.
            if isinstance(path, LaunchPlanOption):
                continue
            firstMove = path.get_first_move()
            if firstMove is None:
                continue
            effectiveArmy = Tile.get_move_half_amount(firstMove.source.army) if firstMove.move_half else firstMove.source.army
            if effectiveArmy < armyCutoff:
                continue
            if bot._map.is_tile_friendly(firstMove.dest):
                continue
            if any(m is not None and bot._map.is_tile_friendly(m.dest) for m in path.get_move_list()):
                continue

            undiscoveredAdjTiles: set[Tile] = set()
            skip = False
            for tile in path.tileSet:
                if tile != firstMove.source and bot._map.is_tile_friendly(tile):
                    skip = True
                    break
                if tile in negativeTiles:
                    skip = True
                    break
                distanceFromGen = bot.distance_from_general(tile)
                if distanceFromGen < 7 or (bot.territories.territoryDistances[bot.targetPlayer][tile] > 2 and not bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer][tile]):
                    skip = True
                    break
                if tile != firstMove.source:
                    for adj in tile.adjacents:
                        if not adj.discovered:
                            undiscoveredAdjTiles.add(adj)

            if skip or len(undiscoveredAdjTiles) < path.length:
                continue

            if maxPath is None or maxEffectiveArmy < effectiveArmy:
                maxPath = path
                maxEffectiveArmy = effectiveArmy

        if maxPath is not None:
            move = maxPath.get_first_move()

        return move

    @staticmethod
    def _get_eligible_quick_capture_paths(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> typing.List[typing.Tuple[float, TilePlanInterface]]:
        """Collect every expansion quick-capture path passing the quick-capture eligibility
        checks as (scoreVt, path) pairs with scoreVt > 1.1, sorted descending deterministically.

        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        extracted from _get_expansion_plan_quick_capture_move so
        get_quick_capture_protected_source_tiles can reserve the same eligible quick-cap
        sources as gather negatives instead of the gather spending them first.
        """
        if not bot.behavior_allow_pre_gather_greedy_leaves:
            return []

        if bot.currently_forcing_out_of_play_gathers:
            return []

        if (
                (bot._map.remainingPlayers != 2 and not bot._map.is_2v2)
                or bot.approximate_greedy_turns_avail <= 0
        ):
            return []

        if bot.expansion_plan is None:
            return []

        if (bot.opponent_tracker.winning_on_economy(byRatio=1.35, cityValue=5, offset=bot.behavior_pre_gather_greedy_leaves_offset)):
            bot.viewInfo.add_info_line(f'Skipping expansion quick capture due to massively winning on tiles')
            return []

        negativeTiles = defenseCriticalTileSet.copy()
        # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_quick_capture_move_handles_missing_gather_path:
        # target_player_gather_path is legitimately None in the window between a mid-turn
        # target-player reset (eg an eliminated FFA target) and recalculate_player_paths;
        # when there is no gather path there are no gather tiles to exclude from quick captures.
        if bot.target_player_gather_path is not None and not bot.timings.in_launch_timing(bot._map.turn):
            negativeTiles.update(bot.target_player_gather_path.tileList)

        highValueSet = set()

        def does_tile_capture_expand_our_vision(tile: Tile) -> bool:
            if bot.board_analysis.flankable_fog_area_matrix[tile]:
                return True

            for movable in tile.movable:
                if bot.board_analysis.flankable_fog_area_matrix[movable]:
                    return True

            return False

        for tile in bot._map.reachable_tiles:
            if bot._map.is_tile_on_team_with(tile, bot.targetPlayer):
                highValueSet.add(tile)
                continue

            if does_tile_capture_expand_our_vision(tile):
                highValueSet.add(tile)
                continue

        eligible: typing.List[typing.Tuple[float, TilePlanInterface]] = []
        for path in bot.expansion_plan.all_paths:
            # Launch routes execute only through the timed commit path, never as a
            # bare quick-capture first-move. First25 expansion plans likewise commit
            # through the timed expansion path.
            if isinstance(path, (LaunchPlanOption, First25ExpansionPlanOption)):
                continue
            # A pre-gather greedy quick-capture must never move army off our general
            # before expansion/launch is ready (jHDEUAhRQ t109 stranded the general
            # army on 18,17 for a 3-turn walk back).
            quick_first_move = path.get_first_move()
            if quick_first_move is None or quick_first_move.source.isGeneral:
                continue
            if highValueSet.isdisjoint(path.tileSet):
                continue

            if not negativeTiles.isdisjoint(path.tileSet):
                continue

            if path.length > bot.approximate_greedy_turns_avail:
                continue

            if SearchUtils.any_where(path.tileList, lambda t: t.army == 1 and bot._map.is_tile_friendly(t)):
                continue

            # quick captures are greedy pre-expansion filler, not round-long army walks:
            # reject paths that spend most of their length re-walking our own land.
            if sum(1 for t in path.tileSet if bot._map.is_tile_friendly(t)) > 3:
                continue
            if sum(1 for m in path.get_move_list() if m is not None and bot._map.is_tile_friendly(m.dest)) > 2:
                continue

            # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_build_expansion_plan_logs_zero_length_option:
            # same length-0-options root cause as the FE log line: a single-tile path has
            # length 0, so divide by max(length, 1) instead of crashing the quick-capture scan.
            scoreVt = path.econValue / max(path.length, 1)
            if scoreVt > 1.1:
                eligible.append((scoreVt, path))

        eligible.sort(key=lambda pair: (-pair[0], -pair[1].econValue, pair[1].length, pair[1].get_first_move().source.tile_index, pair[1].get_first_move().dest.tile_index))
        return eligible

    @staticmethod
    def get_quick_capture_protected_source_tiles(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> typing.Set[Tile]:
        """Source tiles of eligible quick-capture paths that fit inside the remaining greedy
        turn budget, in descending value-density order, so the main gather can protect them
        as negatives instead of spending their army before the quick capture fires.

        Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        automatically empty whenever quick captures are impossible (defend_economy zeroes
        approximate_greedy_turns_avail, currently_forcing_out_of_play_gathers, no expansion
        plan, etc.), so protection never fires when the quick capture could not.
        """
        protected: typing.Set[Tile] = set()
        reservedTurns = 0
        for scoreVt, path in BotExpansionOps._get_eligible_quick_capture_paths(bot, defenseCriticalTileSet):
            firstMove = path.get_first_move()
            if firstMove is None or firstMove.source in protected:
                continue
            if reservedTurns + path.length <= bot.approximate_greedy_turns_avail:
                protected.add(firstMove.source)
                reservedTurns += path.length
        return protected

    @staticmethod
    def _get_expansion_plan_quick_capture_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # the picker is a thin wrapper over the shared eligibility scan; gather-negative
        # protection uses the same ordering so the protected source is the move that would fire.
        eligible = BotExpansionOps._get_eligible_quick_capture_paths(bot, defenseCriticalTileSet)
        if len(eligible) > 0:
            return eligible[0][1].get_first_move()
        return None


    @staticmethod
    def _get_avoid_other_players_expansion_matrix(bot: EklipZBot) -> MapMatrixInterface[float]:
        matrix = MapMatrix(bot._map, 0.0)
        for tile in bot._map.get_all_tiles():
            if bot.targetPlayer != -1 and (tile.player == bot.targetPlayer or bot.territories.territoryMap[tile] == bot.targetPlayer):
                if tile in bot.board_analysis.intergeneral_analysis.shortestPathWay.tiles:
                    continue

            if tile.player != -1:
                matrix[tile] -= 0.6

            for adj in tile.adjacents:
                if not adj.discovered and not adj.isObstacle:
                    matrix[tile] -= 0.1
                if bot.targetPlayer != -1 and (adj.player == bot.targetPlayer or bot.territories.territoryMap[adj] == bot.targetPlayer):
                    matrix[tile] = 0.0
                    break
            if bot.info_render_expansion_matrix_values:
                val = matrix[tile]
                if val:
                    bot.viewInfo.bottomLeftGridText[tile] = f'hx{val:0.2f}'

        return matrix

    @staticmethod
    def get_unexpandable_ratio(bot: EklipZBot) -> float:
        fromTiles = bot._map.players[bot.general.player].tiles
        distance = 8

        nearby = []

        def tile_finder(tile: Tile, dist: int) -> bool:
            isFriendly = bot._map.is_tile_friendly(tile)
            if tile.isCity and not isFriendly and tile.army > 0:
                return True
            if not isFriendly:
                nearby.append(tile)
            return False

        SearchUtils.breadth_first_foreach_dist_fast_incl_neut_cities(bot._map, fromTiles, distance, foreachFunc=tile_finder)

        if not nearby:
            bot.info(f'No tiles nearby...?')
            return 1.0

        if len(nearby) < bot._map.remainingCycleTurns:
            expResRaw = (bot._map.remainingCycleTurns - len(nearby)) / bot._map.remainingCycleTurns
            weightedExpRes = 0.4 + expResRaw
            bot.info(f'No expandability? expResRaw {expResRaw:.3f}, weightedExpRes {weightedExpRes:.3f}')
            return weightedExpRes

        numSwamp = SearchUtils.count(nearby, lambda t: t.isSwamp)
        numDesert = SearchUtils.count(nearby, lambda t: t.isDesert)
        numVisible = SearchUtils.count(nearby, lambda t: t.visible)
        ratioBad = numSwamp / len(nearby)
        ratioBad += numDesert / max(1, numVisible)

        if ratioBad > 0.6:
            bot.info(f'surrounded by unexpandables. ratioBad {ratioBad:.3f}, total nearby {len(nearby)}, numSwamp {numSwamp}, totalVisible {numVisible}, numDesert {numDesert}')
            return ratioBad
        bot.info(f'Not fully surrounded by unexpandables. ratioBad {ratioBad:.3f}, total nearby {len(nearby)}, numSwamp {numSwamp}, totalVisible {numVisible}, numDesert {numDesert}')

        return ratioBad

    @staticmethod
    def _get_standard_expansion_capture_weight_matrix(bot: EklipZBot) -> MapMatrixInterface[float]:
        matrix = MapMatrix(bot._map, 0.0)

        innerChokes = bot.board_analysis.innerChokes

        dontRevealCities = bot.targetPlayer != -1 and bot.opponent_tracker.winning_on_economy(byRatio=1.05) and not bot.opponent_tracker.winning_on_army(byRatio=1.10)

        numEnGenPos = len(bot.alt_en_gen_positions[bot.targetPlayer])
        enPotentialGenDistances = bot._alt_en_gen_position_distances[bot.targetPlayer]
        genPosesToConsider = bot.alt_en_gen_positions[bot.targetPlayer]

        searchingForFirstContact = False
        if bot.targetPlayer != -1 and not bot.armyTracker.seen_player_lookup[bot.targetPlayer]:
            searchingForFirstContact = True

        emergenceCount = 0
        if bot.targetPlayerObj is not None:
            emergenceCount = len(bot.armyTracker.uneliminated_emergence_events[bot.targetPlayer])
        searchingForEnemyLand = bot.targetPlayer != -1 and emergenceCount < 2

        if numEnGenPos > 5:
            bot.info(f'filtering down valid general set')
            avgDist = sum(bot.board_analysis.intergeneral_analysis.aMap.raw[t.tile_index] for t in genPosesToConsider) / len(genPosesToConsider)
            genPosesToConsider = [t for t in genPosesToConsider if bot.board_analysis.intergeneral_analysis.aMap.raw[t.tile_index] >= avgDist]
            for pos in genPosesToConsider:
                bot.viewInfo.add_targeted_tile(pos, targetStyle=TargetStyle.GREEN, radiusReduction=10)
                bot.viewInfo.add_targeted_tile(pos, targetStyle=TargetStyle.ORANGE, radiusReduction=8)
            numEnGenPos = len(genPosesToConsider)
            enPotentialGenDistances = None

        if enPotentialGenDistances is None:
            enPotentialGenDistances = SearchUtils.build_distance_map_matrix(bot._map, genPosesToConsider)
            bot._alt_en_gen_position_distances[bot.targetPlayer] = enPotentialGenDistances
        tgPlayerTerritoryDists = bot.territories.territoryDistances[bot.targetPlayer]

        # UnitTests.test_fix_botexpansion_crashes.BotExpansionOpsCrashRegressionTests.test_standard_weight_matrix_unreachable_gen_candidate_dist_does_not_nuke_frontier:
        # enDist == 1000 is build_distance_map_matrix's "unreachable" sentinel, not a real distance:
        # gen candidates are undiscovered fog tiles, so when they are sealed inside fog/obstacle
        # pockets (or the candidate list is empty) the BFS dead-ends and nearly the whole map reads
        # 1000. Feeding the sentinel through the excessDist penalty below stamped ~-50 per tile across
        # the entire frontier, making every expansion plan negative (live game N92iSpgIx: EXP AVAIL 0
        # for 40+ turns while the opponent expanded). Unreachable tiles are treated as 'as far as the
        # farthest reachable tile' so they rank no better than real distances without being nuked.
        # Computed lazily inside the tile loop below (first excessDist > 0 hit) so stubbed matrices
        # without tiles never touch inter_general_distance, same as the old inline expression.
        maxExcessEnGenDist = None

        if dontRevealCities:
            bot.viewInfo.add_info_line(f'!@! expansion avoiding revealing cities')
            for city in bot.win_condition_analyzer.defend_cities:
                cityDist = bot.territories.territoryDistances[bot.targetPlayer][city]
                for tile in city.movable:
                    if tile.isNeutral and tgPlayerTerritoryDists.raw[tile.tile_index] < cityDist:
                        bot.viewInfo.add_targeted_tile(tile, targetStyle=TargetStyle.PURPLE, radiusReduction=12)
                        matrix.raw[tile.tile_index] -= 100

        if bot.enemy_attack_path is not None:
            for tile in bot.enemy_attack_path.tileList:
                # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_standard_weight_matrix_handles_missing_gather_path_after_target_reset:
                # target_player_gather_path is legitimately None in the window between a mid-turn
                # target-player reset (eg an eliminated FFA target clears it in
                # _reset_all_in_state_after_target_player_change while enemy_attack_path stays
                # stale) and the recalculate_player_paths call later in perform_move_prep.
                # With no gather path there are no gather-path tiles to exclude, so every
                # non-visible enemy-attack-path tile gets the +0.2 capture bonus.
                if not tile.visible and (bot.target_player_gather_path is None or tile not in bot.target_player_gather_path.tileSet):
                    matrix.raw[tile.tile_index] += 0.2

        if bot.sketchiest_potential_inbound_flank_path is not None and bot.targetPlayerObj and len(bot.targetPlayerObj.tiles) > 0:
            cutoff = 2 * bot.board_analysis.inter_general_distance // 5

            for tile in bot.sketchiest_potential_inbound_flank_path.adjacentSet:
                if bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, tile) < cutoff:
                    continue

                if not tile.visible:
                    matrix.raw[tile.tile_index] += 0.03
                else:
                    matrix.raw[tile.tile_index] += 0.015

            for tile in bot.sketchiest_potential_inbound_flank_path.tileSet:
                if bot._map.get_distance_between(bot.targetPlayerExpectedGeneralLocation, tile) < cutoff:
                    continue
                matrix.raw[tile.tile_index] += 0.05

        BotExpansionOps._add_super_careful_flank_gath_capture_bonuses(bot, matrix)

        endOfCyclePenaltyRatio = 35 / (bot._map.cycleTurn + 5)
        if searchingForFirstContact:
            endOfCyclePenaltyRatio = 0
        bot.info(f'enemy expansion endOfCyclePenaltyRatio {endOfCyclePenaltyRatio:.3f}')

        for tile, scoreData in bot.cityAnalyzer.get_sorted_neutral_scores()[0:2]:
            if scoreData.general_distances_ratio < 1.1:
                for adj in tile.adjacents:
                    if bot._map.is_tile_enemy(adj):
                        matrix.raw[adj.tile_index] += 0.5

                    if adj.isNeutral and not adj.isUndiscoveredObstacle and scoreData.general_distances_ratio > 0.6:
                        matrix.raw[adj.tile_index] += max(0.0, 0.05 * (scoreData.general_distances_ratio - 0.1))
                        if not adj.discovered:
                            matrix.raw[adj.tile_index] += max(0.0, 0.05 * (scoreData.general_distances_ratio - 0.1))

        numOpts = len(bot.threats_we_care_about_by_tile) if bot.threats_we_care_about_by_tile is not None else 0
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_capture_en_tiles_and_or_all_in_enemy_gen_position:
        # a prior turn's enemy expansion plan can point at tiles the enemy has already vacated;
        # only the current turn's plan may stamp capture bonuses into this matrix.
        if bot.enemy_expansion_plan is not None and bot.enemy_expansion_plan.calculated_turn == bot._map.turn:
            numOpts += len(bot.enemy_expansion_plan.all_paths)
            for enPath in bot.enemy_expansion_plan.all_paths:
                matrix.raw[enPath.start.tile.tile_index] += enPath.econValue / numOpts
                # I don't think this shit does anything since we don't use the capture matrix for the gather moves, do we...?
                for tile in enPath.tileList[1:]:
                    if bot._map.is_tile_friendly(tile):
                        matrix.raw[tile.tile_index] -= bot.expansion_enemy_expansion_plan_inbound_penalty * endOfCyclePenaltyRatio

        for lookout in bot._map.lookouts:
            for tile in lookout.movableNoObstacles:
                if (bot.targetPlayer == -1 and not bot._map.is_tile_friendly(tile)) or (bot.targetPlayer >= 0 and bot._map.is_tile_on_team_with(tile, bot.targetPlayer)):
                    matrix.raw[tile.tile_index] += 0.5
                elif tile.player == -1:
                    matrix.raw[tile.tile_index] += 0.25

        for observatory in bot._map.observatories:
            for tile in observatory.movableNoObstacles:
                if (bot.targetPlayer == -1 and not bot._map.is_tile_friendly(tile)) or (bot.targetPlayer >= 0 and bot._map.is_tile_on_team_with(tile, bot.targetPlayer)):
                    matrix.raw[tile.tile_index] += 0.5
                elif tile.player == -1:
                    matrix.raw[tile.tile_index] += 0.25

        for tile in bot._map.get_all_tiles():
            bonus = matrix.raw[tile.tile_index]
            if innerChokes.raw[tile.tile_index]:
                bonus += 0.002

            enDist = enPotentialGenDistances.raw[tile.tile_index]
            genDist = bot._map.get_distance_between(bot.general, tile)

            isCloserToEn = enDist < genDist * 0.8
            enDistRatio = (genDist + 5) / max(1, (enDist + numEnGenPos // 3)) * 0.8

            enExpVal = bot.enemy_expansion_plan_tile_path_cap_values.get(tile, None)
            if enExpVal is not None:
                bonus += enExpVal / 2

            if bot.board_analysis.intergeneral_analysis.is_choke(tile):
                bonus += 0.01

            isNeutral = tile.isNeutral
            isFriendly = not isNeutral and bot._map.is_tile_friendly(tile)
            isTarget = not isNeutral and bot._map.is_player_on_team_with(tile.player, bot.targetPlayer)

            if isFriendly and tile.army < 2:
                bonus -= 0.02

            if tile.isSwamp:
                if isTarget:
                    bonus -= 4.0
                elif isNeutral:
                    bonus -= 2.0

            if tile.isDesert:
                if isTarget:
                    bonus -= 2.0
                elif isNeutral:
                    bonus -= 1.0

            anyFlankVis = False
            for vis in tile.adjacents:
                if vis in bot.board_analysis.flankable_fog_area_matrix:
                    anyFlankVis = True
                    break

            if anyFlankVis:
                bonus += 0.02

            if tile.player == -1 and tgPlayerTerritoryDists.raw[tile.tile_index] < 2:
                bonus += 0.02

            if searchingForEnemyLand and (isNeutral or isTarget):
                fogContactBonus = 0.0
                if not tile.discovered:
                    fogContactBonus += 0.05
                if bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer].raw[tile.tile_index]:
                    fogContactBonus += 0.18

                if enDist < genDist:
                    # UnitTests.test_BotExpansionOps.BotExpansionOpsUnitTests.test_standard_expansion_matrix_handles_zero_intergeneral_distance: when the target expected general resolves to our general tile, inter_general_distance is zero and this proximity bonus must not crash expansion.
                    fogContactEnDistBonus = 0.2 * (genDist - enDist) / max(1, bot.board_analysis.inter_general_distance)
                    # bot.viewInfo.midLeftGridText.raw[tile.tile_index] = f'{fogContactEnDistBonus:.2f}'.lstrip('0')
                    fogContactBonus += min(0.25, fogContactEnDistBonus)
                if anyFlankVis:
                    fogContactBonus += 0.05
                bonus += fogContactBonus

            if tile.isCity:
                cityScore = bot.cityAnalyzer.city_scores.get(tile, None)
                isCityGapping = (cityScore is None or cityScore.intergeneral_distance_differential > 0) and not bot._map.is_tile_friendly(tile)
                for vis in tile.adjacents:
                    if vis.isNotPathable or bot._map.is_tile_friendly(vis):
                        continue
                    if isCloserToEn or not isCityGapping or enPotentialGenDistances.raw[tile.tile_index] <= enPotentialGenDistances.raw[vis.tile_index]:
                        matrix.raw[vis.tile_index] += 0.05

            if isTarget:
                if tile.army > 1:
                    bonus += 0.02 + min(50, tile.army) * 0.02

            # if not tile.discovered and bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer].raw[tile.tile_index] and numEnGenPos < 10:
            #     bonus -= 0.01

            if isTarget and bot.territories.is_tile_in_friendly_territory(tile):
                bonus += 0.05

            if isNeutral or isTarget:
                libertyCount = 0
                for mv in tile.movable:
                    if not mv.isObstacle and not (mv.isNeutral and mv.army > 1):
                        libertyCount += 1
                if libertyCount == 1:
                    bonus += 0.1
                    if isTarget:
                        bonus += 0.3

            pathway = bot.board_analysis.intergeneral_analysis.pathWayLookupMatrix.raw[tile.tile_index]
            if pathway is not None:
                extendedDist = pathway.distance - bot.board_analysis.within_extended_play_area_threshold
                outsideExtendedPlay = extendedDist > 0
                if outsideExtendedPlay and not (tile in bot.board_analysis.flank_danger_play_area_matrix and SearchUtils.any_where(pathway.tiles, lambda t: not t.visible and t in bot.board_analysis.flankable_fog_area_matrix)):
                    isEnTile = bot._map.is_player_on_team_with(bot.targetPlayer, tile.player)
                    if isEnTile:
                        factor = 0.25
                        if not tile.discovered:
                            factor = 0.15
                        bonus -= factor / max(4, 15 - extendedDist)
                    else:
                        factor = 0.4
                        bonus -= factor / max(4, 15 - extendedDist)
            else:
                bonus -= 10

            if bot._map.remainingCycleTurns > 8 and not searchingForFirstContact and bot._map.turn > 150:
                cappedRat = max(1.1, enDistRatio)
                if tile.player == -1:
                    bonus += 0.1 - 0.05 * cappedRat
                else:
                    bonus += 0.06 - 0.03 * cappedRat

            excessDist = enPotentialGenDistances.raw[tile.tile_index] - bot.board_analysis.inter_general_distance - numEnGenPos
            if excessDist > 0:
                if maxExcessEnGenDist is None:
                    maxReachableEnGenDist = 0
                    for scanTile in bot._map.get_all_tiles():
                        scanEnDist = enPotentialGenDistances.raw[scanTile.tile_index]
                        if scanEnDist < 1000 and scanEnDist > maxReachableEnGenDist:
                            maxReachableEnGenDist = scanEnDist
                    maxExcessEnGenDist = max(0, maxReachableEnGenDist - bot.board_analysis.inter_general_distance - numEnGenPos)
                bonus -= 0.10 * min(excessDist, maxExcessEnGenDist) / max(2, len(genPosesToConsider))

            if bot._map.is_tile_friendly(tile):
                if tile.army < 2:
                    bonus -= 0.05
                matrix.raw[tile.tile_index] = min(bonus, 0.0)
            else:
                matrix.raw[tile.tile_index] = bonus

            if bot.info_render_expansion_matrix_values:
                bot.viewInfo.bottomLeftGridText[tile] = f'{"x" if matrix.raw[tile.tile_index] >= 0.0 else ""}{matrix.raw[tile.tile_index]:0.2f}'

        return matrix
