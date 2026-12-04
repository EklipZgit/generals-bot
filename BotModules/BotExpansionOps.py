from __future__ import annotations

import EarlyExpandUtils
import ExpandUtils
import DebugHelper
import random
import time
import typing

import BotModules as BM
import SearchUtils
import logbook

from ArmyAnalyzer import ArmyAnalyzer
from BehaviorAlgorithms.FlowExpansion import ArmyFlowExpanderV2, get_tile_army_mapmatrix
from BotModules.BotDefenseQueries import BotDefenseQueries
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotTimings import BotTimings
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRendering import BotRendering
from BotModules.BotDefense import BotDefense
from BotModules.BotComms import BotComms
from BotModules.BotCombatOps import BotCombatOps
from BotModules import BotFfaKillGather

from BotModules.BotGatherOps import BotGatherOps
from BotModules.BotRepetition import BotRepetition
from BotModules.BotTargeting import BotTargeting
from DangerAnalyzer import ThreatType
from Behavior.ArmyInterceptor import InterceptionOptionInfo, ThreatBlockInfo
from BehaviorAlgorithms.IterativeExpansion import ArmyFlowExpander, ITERATIVE_EXPANSION_EN_CAP_VAL
from Gather import GatherCapturePlan
from Interfaces import TilePlanInterface
from MapMatrix import MapMatrix, MapMatrixInterface
from Path import Path, MoveListPath
from StrategyModels import ExpansionPotential
from Strategy.RoundProjection import project_round_outcome
from Strategy.WinConditionAnalyzer import WinCondition
from Algorithms import WatchmanRouteUtils
from ViewInfo import TargetStyle, PathColorer
from Models.Move import Move
from base.client.map import Tile

if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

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
            BotComms.send_2v2_tip_to_ally(bot, )

        source = bot.general
        if len(bot.player.cities) > 0:
            sources = [bot.general]
            sources.extend(bot.player.cities)
            source = random.choice(sources)

        if bot._map.turn > 50:
            distMap = BotExpansionOps.get_expansion_weight_matrix(bot, mult=10)
            skipTiles = set()
        else:
            distMap, skipTiles = BotExpansionOps.get_first_25_expansion_distance_priority_map(bot, )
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
    def try_find_main_timing_expansion_move_if_applicable(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        if bot.is_all_in_losing:
            return None

        turnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        utilizationCutoff = turnsLeft - turnsLeft // 7
        value = bot.expansion_plan.en_tiles_captured * 2 + bot.expansion_plan.neut_tiles_captured
        haveFullExpPlanAlready = False
        if (
                bot.expansion_plan.turns_used >= turnsLeft - bot.player.cityCount * 2
                and bot.expansion_plan.en_tiles_captured > bot.expansion_plan.neut_tiles_captured // 3
                and bot.expansion_plan.en_tiles_captured * 2 + bot.expansion_plan.neut_tiles_captured > turnsLeft - 2
                and value > utilizationCutoff
                and BotTimings.calculate_greedy_turns_available(bot, ) > 0
        ):
            haveFullExpPlanAlready = True

        # haveFullExpPlanAlready = False

        havePotentialIntercept = bot.expansion_plan.includes_intercept

        if haveFullExpPlanAlready or havePotentialIntercept or ((bot.curPath is None or bot.curPath.start is None or bot.curPath.start.next is None) and not bot.defend_economy or bot._map.turn < 100):
            expNegs = set(defenseCriticalTileSet)
            logbook.info(f'DEFENSE_NEG_COPY context=main_timing_expansion source=defenseCriticalTileSet copiedTiles={[str(t) for t in expNegs]}')
            if not haveFullExpPlanAlready or BotStateQueries.is_all_in(bot, ):
                with bot.perf_timer.begin_move_event('checking launch move'):
                    attackLaunchMove = BotCombatOps.check_for_attack_launch_move(bot, expNegs)
                if attackLaunchMove is not None and not haveFullExpPlanAlready:
                    return attackLaunchMove

            with bot.perf_timer.begin_move_event("try_find_expansion_move main timing"):
                timeLimit = min(BotTimings.get_remaining_move_time(bot), bot.expansion_full_time_limit)
                move = BotExpansionOps.try_find_expansion_move(bot, expNegs, timeLimit, forceBypassLaunch=haveFullExpPlanAlready or havePotentialIntercept)

            if move is not None:
                if not bot.timings.in_expand_split(bot._map.turn) and haveFullExpPlanAlready:
                    cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
                    bot.viewInfo.add_info_line('Due to full expansion plan, moving down launch/gather split.')
                    bot.timings.launchTiming = max(20, cycleTurn)
                    bot.timings.splitTurns = cycleTurn
                return move

        return None

    @staticmethod
    def try_find_expansion_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile], timeLimit: float, forceBypassLaunch: bool = False, overrideTurns: int = -1) -> Move | None:
        skipForAllIn = bot.is_all_in_losing or bot.all_in_city_behind

        if not forceBypassLaunch and not bot.timings.in_expand_split(bot._map.turn) and overrideTurns < 0:
            return None

        if bot.targetPlayer != -1 and BotStateQueries.is_still_ffa_and_non_dominant(bot):
            if bot.opponent_tracker.winning_on_army(byRatio=1.1) and bot.opponent_tracker.winning_on_economy(byRatio=1.1) and bot.targetPlayerObj.aggression_factor > 30:
                bot.info("beating FFA player exp bypass")
                return None

            if bot.opponent_tracker.winning_on_army(byRatio=1.3, offset=-30):
                bot.info("crushing FFA player exp bypass")
                return None

        if bot.defend_economy:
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
                    or (2 * bot.expansion_plan.en_tiles_captured) + bot.expansion_plan.neut_tiles_captured < bot.timings.get_turns_left_in_cycle(bot._map.turn) - 4
                        # or bot.expansion_plan is None
                    )
                and not BotStateQueries.is_still_ffa_and_non_dominant(bot)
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
        if timeLimit > 0.05 or bot.expansion_plan is None or bot.expansion_plan.calculated_turn != bot._map.turn:
            bot.expansion_plan = BotExpansionOps.build_expansion_plan(bot, timeLimit, expansionNegatives, pathColor=(50, 30, 255), overrideTurns=overrideTurns)
        else:
            bot.info(f"Skipping expansion plan build because timeLimit is {timeLimit}, reusing quick expand plan")

        path = bot.expansion_plan.selected_option
        allPaths = bot.expansion_plan.all_paths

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
            if pathMove.source.isGeneral and not inLaunchSplit and len(allPaths) > 1 and not bot.expansion_plan.includes_intercept:
                if bot.last_flow_expander is not None and bot.last_flow_expander.log_debug:
                    logbook.warning(
                        f'BOT_EXP_EXEC_SWAP_GENERAL_SOURCE old_first={pathMove} '
                        f'new_first={allPaths[1].get_first_move()} old_path={path} new_path={allPaths[1]}'
                    )
                path = allPaths[1]

            move = path.get_first_move()
            if BotStateQueries.is_all_in(bot, ) and move.move_half:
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
    def build_expansion_plan(
            bot: EklipZBot,
            timeLimit: float,
            expansionNegatives: typing.Set[Tile],
            pathColor: typing.Tuple[int, int, int],
            overrideTurns: int = -1,
            includeExtraGenAndCityArmy: bool = False,
            skip_remaining_time_check: bool = False,
            includeNeutralCityCapture: bool = True,
    ) -> ExpansionPotential:
        """
        @param includeNeutralCityCapture: when False, omit only the neutral-city
        capture option (bot.city_capture_plan_option, or quick-kill whose target is
        neutral); used by the CITY_ROUND_OPPORTUNITY_COST affordability rebuild in
        Tests/test_CityRoundDecisions.py::test_should_expand_instead_of_committing_to_slow_neutral_city_t115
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
            if remainingMoveTime < timeLimit and not DebugHelper.IS_DEBUGGING and not skip_remaining_time_check:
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
                        # Build army override matrix; override the last connected fog tile on the
                        # intergeneral path with the predicted fog army amount and reward econ value.
                        armyOverrideMatrix = get_tile_army_mapmatrix(bot._map)
                        bonusCapturePointMatrixForFlow = bonusCapturePointMatrix
                        validTargetPlayer = bot.targetPlayer is not None and 0 <= bot.targetPlayer < len(bot._map.team_ids_by_player_index)
                        if validTargetPlayer and bot.target_player_gather_path is not None and not bot.opponent_tracker.did_player_already_attack_this_round(bot.targetPlayer):
                            # Walk from the enemy-general end (tail) toward our general (start).
                            # Find the last non-visible tile before the first visible tile —
                            # i.e., the fog-boundary tile closest to our side.
                            enemyFogAttackFromTiles = []
                            distToEnFog = 0
                            foundFog = False
                            for pathTile in bot.shortest_path_to_target_player.tileList:
                                if not pathTile.visible:
                                    enemyFogAttackFromTiles.append(pathTile)
                                    foundFog = True
                                if len(enemyFogAttackFromTiles) >= 5:
                                    break

                                if not foundFog:
                                    distToEnFog += 1
                            if bot.enemy_attack_path is not None:
                                for pathTile in reversed(bot.enemy_attack_path.tileList):
                                    if not pathTile.visible:
                                        enemyFogAttackFromTiles.append(pathTile)
                                    if len(enemyFogAttackFromTiles) >= 10:
                                        break

                                    if not foundFog:
                                        distToEnFog += 1

                            if len(enemyFogAttackFromTiles) > 0:
                                maxTurns = max(1, bot.opponent_tracker.get_predicted_attack_turn_by_dist_to_fog(bot.targetPlayer, distToEnFog))
                                inTurns = min(20, maxTurns)
                                predictedArmy = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, None, inTurns=inTurns)
                                perTileArmy = predictedArmy // len(enemyFogAttackFromTiles)

                                # Clone the bonus matrix so we don't mutate the shared one
                                bonusCapturePointMatrixForFlow = bonusCapturePointMatrix.copy()
                                econBonus = float(remainingCycleTurns) // 2  # + 5   ## wtf was the +5 here for???
                                econBonusPerTile = econBonus / len(enemyFogAttackFromTiles)
                                for tile in enemyFogAttackFromTiles:
                                    # Tests/test_Expansion.py::ExpansionTests.test_should_expand_up_enemy_column_to_round_end:
                                    # only fog-NEUTRAL tiles get the predicted-army override. Enemy tiles already carry a
                                    # believed army value (eg 9,8 known a4) and splitting predictedArmy across the fog list
                                    # REPLACED that belief with a smaller number (14//5=2), making the boundary tile look
                                    # cheaper to capture than our own intel says and feeding phantom edge-combo paths.
                                    if tile.player == -1:
                                        armyOverrideMatrix.raw[tile.tile_index] = perTileArmy
                                        bot.viewInfo.midLeftGridText.raw[tile.tile_index] = f'a{perTileArmy}'
                                    bonusCapturePointMatrixForFlow.raw[tile.tile_index] += econBonusPerTile
                                    bot.viewInfo.bottomMidLeftGridText.raw[tile.tile_index] = f'e{econBonusPerTile:.2f}'

                                logbook.info(
                                    f'FE fog override: tile ({enemyFogAttackFromTiles[0].x},{enemyFogAttackFromTiles[0].y}) '
                                    f'army={predictedArmy} econ={econBonus:.3f}'
                                )
                                bot.viewInfo.add_targeted_tiles_with_legend(enemyFogAttackFromTiles, f'FE enemy fog @{enemyFogAttackFromTiles[0]} e{econBonus:.2f} a{predictedArmy} fogDist {distToEnFog} inTurns {inTurns}', TargetStyle.PURPLE)


                        # Pass external plan options into FlowExpansion for integrated knapsacking
                        additionalOptionsToInclude = list(addlOptions)
                        if bot.expansion_allow_leaf_moves:
                            for leafMove in bot.captureLeafMoves:
                                if leafMove.source.army - 1 <= leafMove.dest.army:
                                    continue
                                leafPath = Path(leafMove.source.army - leafMove.dest.army - 1)
                                leafPath.add_next(leafMove.source)
                                leafPath.add_next(leafMove.dest)
                                leafPath.econValue = ITERATIVE_EXPANSION_EN_CAP_VAL if leafMove.dest.player != -1 else 1.0
                                leafPath.econValue += bonusCapturePointMatrix.raw[leafMove.dest.tile_index]
                                additionalOptionsToInclude.append(leafPath)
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
                        bot.last_flow_expander = flowExpander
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
                negativeTiles=expansionNegatives,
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
                skipKnapsacking=flow_expansion_did_knapsacking,
                # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_attack_early_without_gather_repetition:
                # execute the compatible frontier attack before unrelated flank expansion,
                # rather than deferring its city-source army until the attack is too late.
                preferredCaptureTarget=defensiveFlowPath.tail.tile if defensiveFlowPath is not None else None)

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
                    f'enCaps={expUtilPlan.en_tiles_captured} neutCaps={expUtilPlan.neut_tiles_captured}'
                )

            bot.viewInfo.add_stats_line(f'EXP AVAIL {expUtilPlan.turns_used} {expUtilPlan.cumulative_econ_value:.2f} - (en{expUtilPlan.en_tiles_captured} neut{expUtilPlan.neut_tiles_captured})')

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
        )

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
                bot.viewInfo.add_info_line(f'no exp intercept.. despite {len(addlOptions)} opts?')

        if not anyIntercept:
            plan = BotExpansionOps.check_launch_against_expansion_plan(bot, plan, expansionNegatives)

        for path in plan.all_paths:
            plan.preferred_tiles.update(path.tileSet)

        if includeNeutralCityCapture:
            # Tests/test_CityRoundDecisions.py::test_should_expand_instead_of_committing_to_slow_neutral_city_t115
            # If this plan commits the round to buying a neutral city, verify the
            # purchase is affordable in material terms and rebuild once without the
            # city when it dominates on both projected tiles and army.
            plan = BotExpansionOps._reject_unaffordable_neutral_city_capture_plan(
                bot, plan, expansionNegatives, pathColor,
                overrideTurns, includeExtraGenAndCityArmy, skip_remaining_time_check)

        # Commit a selected FFA kill-gather option on the FINAL plan, after
        # intercept promotion (selected_option/all_paths) and every legitimate
        # filter above has run. A chosen option is promoted to selected_option and
        # committed THIS turn so same-turn execution follows; an offered-but-
        # unchosen option never commits.
        # Tests/test_FFA.py::FFATests.test_should_all_in_nearby_players_as_fast_as_possible
        BotFfaKillGather.process_selected_plan(bot, plan)

        return plan

    @staticmethod
    def _reject_unaffordable_neutral_city_capture_plan(
            bot: EklipZBot,
            plan: ExpansionPotential,
            expansionNegatives: typing.Set[Tile],
            pathColor: typing.Tuple[int, int, int],
            overrideTurns: int,
            includeExtraGenAndCityArmy: bool,
            skip_remaining_time_check: bool,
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
        if selectedOption is None or bot.enemy_expansion_plan is None:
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
            includeNeutralCityCapture=False)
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

            enemyExpansionSummary = f'EN EXP AVAIL {expUtilPlan.turns_used} {expUtilPlan.cumulative_econ_value:.2f} - (fr{expUtilPlan.en_tiles_captured} neut{expUtilPlan.neut_tiles_captured})'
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
                bonusCapturePointMatrix=BotExpansionOps.get_expansion_weight_matrix(bot, ),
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

        expansionMap = BotExpansionOps.get_expansion_weight_matrix(bot, )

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
    def check_launch_against_expansion_plan(bot: EklipZBot, existingPlan: ExpansionPotential, expansionNegatives: typing.Set[Tile]) -> ExpansionPotential:
        return existingPlan
        if bot.target_player_gather_path is None:
            return existingPlan

        launchPath = BotPathingUtils.get_path_subsegment_starting_from_last_move(bot, bot.target_player_gather_path)

        if launchPath is None or launchPath.start is None:
            return existingPlan

        if launchPath.start.tile in expansionNegatives:
            bot.viewInfo.add_info_line(f'---EXP Launch (negs)')
            return existingPlan

        turnsLeftInCycle = bot.timings.get_turns_left_in_cycle(bot._map.turn)

        if launchPath.length > turnsLeftInCycle:
            launchPath = launchPath.get_subsegment(turnsLeftInCycle)

        distToFirstFogTile, enCaps, neutCaps, turns, econVal, remainingArmy, fullFriendlyArmy = BotExpansionOps.calculate_path_capture_econ_values(bot, launchPath, turnsLeftInCycle)

        if turns == 0:
            bot.viewInfo.add_info_line(f'---EXP Launch (t0 {str(launchPath.start.tile)}) (en{enCaps} neut{neutCaps}) vs existing (en{existingPlan.en_tiles_captured} neut{existingPlan.neut_tiles_captured})')
            return existingPlan

        if bot.targetPlayer != -1 and bot.armyTracker.seen_player_lookup[bot.targetPlayer] and ((enCaps <= 0 and neutCaps <= 0) or econVal <= 0):
            bot.viewInfo.add_info_line(f'---EXP Launch (useless) (en{enCaps} neut{neutCaps}) vs existing (en{existingPlan.en_tiles_captured} neut{existingPlan.neut_tiles_captured})')
            return existingPlan

        if launchPath.start.tile.player != bot.general.player:
            bot.viewInfo.add_info_line(f'---EXP Launch not our player')
            return existingPlan

        if launchPath.start.tile.army < 7 or launchPath.start.tile.army < fullFriendlyArmy / 5 + 1:
            bot.viewInfo.add_info_line(f'---EXP Launch (lowval {str(launchPath.start.tile)}) (en{enCaps} neut{neutCaps}) vs existing (en{existingPlan.en_tiles_captured} neut{existingPlan.neut_tiles_captured})')
            return existingPlan

        existingExpandPlanVal = 0
        if existingPlan is not None:
            existingExpandPlanVal = existingPlan.cumulative_econ_value

        playerTiles = bot.opponent_tracker.get_player_fog_tile_count_dict(bot.targetPlayer)
        worstCappable = 0
        if len(playerTiles) > 0:
            worstCappable = max(playerTiles.keys())
        probableRemainingCaps = min(turnsLeftInCycle - launchPath.length, remainingArmy // (worstCappable + 1))
        launchTurnsTotal = turns + probableRemainingCaps

        if launchTurnsTotal == 0:
            return existingPlan

        factor = 2
        if bot.targetPlayer == -1 or len(bot.targetPlayerObj.tiles) == 0:
            factor = 1

        launchVal = econVal + probableRemainingCaps * factor

        launchValPerTurn = launchVal / launchTurnsTotal

        existingValPerTurn = existingExpandPlanVal / turnsLeftInCycle
        if existingPlan.turns_used > turnsLeftInCycle - 10:
            existingValPerTurn = existingExpandPlanVal / max(1, existingPlan.turns_used)

        existingPlanForTile = next(iter(p for p in existingPlan.all_paths if p.tileList[0] == launchPath.start.tile), None)
        if existingPlanForTile is not None:
            tilePlanVt = existingPlanForTile.econValue / existingPlanForTile.length
            bot.info(f'EXP Launch replacing full {existingValPerTurn:.3f} to ts {tilePlanVt:.3f}')
            existingValPerTurn = tilePlanVt

        if launchValPerTurn > existingValPerTurn and (launchTurnsTotal > turnsLeftInCycle - 5 or distToFirstFogTile < bot.target_player_gather_path.length // 2 - 1):
            launchSubsegment = launchPath.get_subsegment(max(1, distToFirstFogTile - 2))

            launchSubsegmentToEn = BotPathingUtils.get_path_subsegment_to_closest_enemy_team_territory(bot, launchSubsegment)
            if launchSubsegmentToEn is None:
                launchSubsegmentToEn = launchSubsegment
            else:
                launchSubsegmentToEn = launchSubsegmentToEn.get_subsegment(max(1, launchSubsegmentToEn.length - 2))

            paths = existingPlan.all_paths.copy()
            interceptFake = InterceptionOptionInfo(
                launchSubsegmentToEn,
                econVal,
                launchSubsegment.length + probableRemainingCaps,
                damageBlocked=0,
                interceptingArmyRemaining=0,
                bestCaseInterceptMoves=0,
                worstCaseInterceptMoves=0,
                recaptureTurns=probableRemainingCaps,
                requiredDelay=0,
                friendlyArmyReachingIntercept=0)
            paths.insert(0, interceptFake)
            bot.viewInfo.add_info_line(f'EXP Launch vt{launchValPerTurn:.2f} (en{enCaps} neut{neutCaps}) vs existing {existingValPerTurn:.2f} (en{existingPlan.en_tiles_captured} neut{existingPlan.neut_tiles_captured})')
            newPlan = ExpansionPotential(
                turnsUsed=existingPlan.turns_used + launchTurnsTotal,
                enTilesCaptured=enCaps,
                neutTilesCaptured=neutCaps,
                selectedOption=interceptFake,
                allOptions=paths,
                cumulativeEconVal=existingPlan.cumulative_econ_value + launchVal,
                turn=bot._map.turn,
            )

            return newPlan

        bot.viewInfo.add_info_line(f'---EXP Launch vt{launchValPerTurn:.2f} (en{enCaps} neut{neutCaps}) vs existing {existingValPerTurn:.2f} (en{existingPlan.en_tiles_captured} neut{existingPlan.neut_tiles_captured})')

        return existingPlan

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
    def make_second_25_move(bot) -> Move | None:
        if bot._map.turn >= 100 or BM.BotTargeting.BotTargeting.is_ffa_situation(bot, ) or bot.completed_first_100 or bot._map.is_2v2 or bot.targetPlayer == -1:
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

        expansionMap = BotExpansionOps.get_expansion_weight_matrix(bot, )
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
        allPaths = [
            path
            for path in bot.expansion_plan.all_paths
            if reservedGeneralCapture is None or reservedGeneralCapture not in path.tileSet
        ]
        if selectedPath is not None and reservedGeneralCapture is not None and reservedGeneralCapture in selectedPath.tileSet:
            selectedPath = allPaths[0] if len(allPaths) > 0 else None
        for path in allPaths:
            move = path.get_first_move()
            if move is not None and not move.source.isGeneral and BotPathingUtils.is_move_safe_valid(bot, move):
                if selectedPath is not path:
                    bot.info(f'f50 delaying general launch for flow path {path}')
                selectedPath = path
                break
        if selectedPath is not None:
            selectedMove = selectedPath.get_first_move()
            if selectedMove is not None and selectedMove.source.isGeneral:
                for path in allPaths:
                    move = path.get_first_move()
                    if move is not None and not move.source.isGeneral and BotPathingUtils.is_move_safe_valid(bot, move):
                        bot.info(f'f50 delaying general launch for flow path {path}')
                        selectedPath = path
                        selectedMove = move
                        break

            if selectedMove is not None and BotPathingUtils.is_move_safe_valid(bot, selectedMove):
                bot.info(f'f50 FlowExpansion {selectedPath.econValue:.2f}/{selectedPath.length}t {selectedMove}')
                return selectedMove

            bot.info(f'f50 unsafe FlowExpansion {selectedMove}')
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
        bot.force_far_gathers_turns = 0
        bot.out_of_play_tiles = set()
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
        if BM.BotTargeting.BotTargeting.is_ffa_situation(bot, ):
            return BotExpansionOps._get_avoid_other_players_expansion_matrix(bot, ), set()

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
                bot._expansion_value_matrix = BotExpansionOps._get_avoid_other_players_expansion_matrix(bot, )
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
        if bot.expansion_plan is None:
            return None
        for path in bot.expansion_plan.all_paths:
            firstMove = path.get_first_move()
            if firstMove is None:
                continue
            if firstMove.source.army < armyCutoff:
                continue

            containsFogCount = 0
            skip = False
            for tile in path.tileSet:
                if tile in negativeTiles:
                    skip = True
                    break
                distanceFromGen = bot.distance_from_general(tile)
                if distanceFromGen < 7 or (bot.territories.territoryDistances[bot.targetPlayer][tile] > 2 and not bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer][tile]):
                    skip = True
                    break
                for adj in tile.adjacents:
                    if not adj.discovered:
                        containsFogCount += 1

            if skip or containsFogCount < path.length:
                continue

            maxPathMove = None
            if maxPath is not None:
                maxPathMove = maxPath.get_first_move()
            if maxPath is None or maxPathMove is None or maxPathMove.source.army < firstMove.source.army:
                maxPath = path

        if maxPath is not None:
            move = maxPath.get_first_move()

        return move

    @staticmethod
    def _get_expansion_plan_quick_capture_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        if not bot.behavior_allow_pre_gather_greedy_leaves:
            return None

        if bot.currently_forcing_out_of_play_gathers:
            return None

        if (
                (bot._map.remainingPlayers != 2 and not bot._map.is_2v2)
                or bot.approximate_greedy_turns_avail <= 0
        ):
            return None

        if (bot.opponent_tracker.winning_on_economy(byRatio=1.35, cityValue=5, offset=bot.behavior_pre_gather_greedy_leaves_offset)):
            bot.viewInfo.add_info_line(f'Skipping expansion quick capture due to massively winning on tiles')
            return None

        negativeTiles = defenseCriticalTileSet.copy()
        # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_quick_capture_move_handles_missing_gather_path:
        # target_player_gather_path is legitimately None in the window between a mid-turn
        # target-player reset (eg an eliminated FFA target) and recalculate_player_paths;
        # when there is no gather path there are no gather tiles to exclude from quick captures.
        if bot.target_player_gather_path is not None and not bot.timings.in_launch_timing(bot._map.turn):
            negativeTiles.update(bot.target_player_gather_path.tileList)

        move = None
        maxPath: TilePlanInterface | None = None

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

        maxScoreVt = -1
        for path in bot.expansion_plan.all_paths:
            if highValueSet.isdisjoint(path.tileSet):
                continue

            if not negativeTiles.isdisjoint(path.tileSet):
                continue

            if path.length > bot.approximate_greedy_turns_avail:
                continue

            if SearchUtils.any_where(path.tileList, lambda t: t.army == 1 and bot._map.is_tile_friendly(t)):
                continue

            # UnitTests/test_fix_botexpansion_crashes.py::BotExpansionOpsCrashRegressionTests.test_build_expansion_plan_logs_zero_length_option:
            # same length-0-options root cause as the FE log line: a single-tile path has
            # length 0, so divide by max(length, 1) instead of crashing the quick-capture scan.
            scoreVt = path.econValue / max(path.length, 1)
            if maxPath is None or maxScoreVt < scoreVt:
                maxPath = path
                maxScoreVt = scoreVt

        if maxPath is not None and maxScoreVt > 0.99:
            move = maxPath.get_first_move()
        #     if bot.timings.in_gather_split(bot._map.turn) and bot.timings.splitTurns < bot.timings.launchTiming:
        #         bot.timings.splitTurns += 1
        #         bot.info(f'greedy exp move {move} (vt {maxScoreVt:.2f}), inc gather {bot.timings.splitTurns - 1}->{bot.timings.splitTurns}')
        #     else:
        #         bot.info(f'greedy exp move {move} (vt {maxScoreVt:.2f})')

        return move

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
        if bot.enemy_expansion_plan is not None:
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
