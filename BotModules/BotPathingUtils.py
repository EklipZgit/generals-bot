from __future__ import annotations

import logbook
import typing

import BotModules as BM
import SearchUtils
from Behavior.ArmyInterceptor import InterceptionOptionInfo
from BehaviorAlgorithms.LaunchPlanOption import CommittedFogLaunch, CommittedGatherBranch
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotRepetition import BotRepetition
from DangerAnalyzer import ThreatObj
from Interfaces import MapMatrixInterface, TilePlanInterface
from Path import Path, MoveListPath
from Gather import GatherCapturePlan
from ViewInfo import PathColorer
from Models.Move import Move
from base.client.map import Tile
import typing


if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

class BotPathingUtils:
    @staticmethod
    def get_undiscovered_count_on_path(bot: EklipZBot, path: Path) -> int:
        numFog = 0
        for t in path.tileList:
            if not t.discovered:
                numFog += 1
        return numFog

    @staticmethod
    def get_first_path_move(bot: EklipZBot, path: TilePlanInterface):
        return path.get_first_move()

    @staticmethod
    def is_move_safe_valid(bot: EklipZBot, move, allowNonKill=True):
        if move is None:
            return False
        # Tests/test_Expansion.py::ExpansionTests.test_should_continue_flow_expansion_plan_after_first_move
        # A cached GatherCapturePlan leaf is re-evaluated against live tile objects after the
        # board changes. The plan may still contain the tile, but once that tile was drained
        # to 1 (or recaptured by an enemy) the leaf is no longer an executable move: generals.io
        # always leaves 1 behind, so a 1-army source transports zero army and wastes the turn.
        if move.source.player != bot.general.player or move.source.army <= 1:
            return False
        if move.source == bot.general:
            return BM.BotDefense.BotDefense.general_move_safe(bot, move.dest)
        if move.source.player != move.dest.player and move.source.army - 2 < move.dest.army and not allowNonKill:
            logbook.info(
                f"{move.source.x},{move.source.y} -> {move.dest.x},{move.dest.y} was not a move that killed the dest tile")
            return False
        return True

    @staticmethod
    def continue_cur_path(bot: EklipZBot, threat: ThreatObj | None, defenseCriticalTileSet: typing.Set[Tile]) -> typing.Tuple[bool, Move | None]:
        '''
        returns shouldUseMove, move. if move is None and shouldUseMove is true, that means the curPath actually wants you to play None as the move.

        Stored-path recovery contract: a small number of stale head moves (source tile
        drained to 0/1 army or recaptured by an enemy) are popped so the surviving tail of
        the path can still be executed. If more than 20 consecutive moves are stale the
        stored plan is dead -- its planned army-flow never happened -- so curPath is
        abandoned (curPath = None, curPathPrio = -1) and (False, None) is returned so the
        caller falls through to fresh planning.
        :param bot:
        :param threat:
        :param defenseCriticalTileSet:
        :return:
        '''
        if bot.expansion_plan.includes_intercept:
            bot.curPath = None
            bot.viewInfo.add_info_line(f'clearing curPath because expansion includes intercept')
            return (False, None)

        if bot.curPath is None:
            return (False, None)

        if isinstance(bot.curPath, CommittedGatherBranch):
            branch = bot.curPath
            move = branch.get_first_move()
            if (move is not None and branch.length <= bot._map.remainingCycleTurns
                    and branch.tileSet.isdisjoint(defenseCriticalTileSet)
                    and all(tile.player == bot.general.player for tile in branch.tileSet)
                    and BotPathingUtils.is_move_safe_valid(bot, move, allowNonKill=False)):
                move = Move(move.source, move.dest, move.move_half)
                bot.last_leaf_moves.append(move)
                return (True, move)
            bot.viewInfo.add_info_line('FOG branch replan: route blocked')
            bot.curPath = None
            bot.curPathPrio = -1
            return (False, None)

        if isinstance(bot.curPath, CommittedFogLaunch):
            path = bot.curPath
            reason = BM.BotExpansionOps.BotExpansionOps.get_fog_launch_invalid_reason(bot, path, defenseCriticalTileSet)
            if reason is not None:
                bot.viewInfo.add_info_line(f'FOG replan: {reason}')
                bot.curPath = None
                bot.curPathPrio = -1
                return (False, None)
            move = path.get_first_move()
            if move is not None:
                if path.length == path.contact.march_moves:
                    BM.BotExpansionOps.BotExpansionOps.mark_fog_launch_departure(bot, path)
                return (True, move)

        nextMove = bot.curPath.get_first_move()

        if nextMove is None:
            if isinstance(bot.curPath, MoveListPath):
                return True, None
            bot.info(f'curPath None move. curPath: {bot.curPath}')
            try:
                bot.curPath.pop_first_move()
            except:
                bot.curPath = None
            return (False, None)

        if nextMove.source not in nextMove.dest.movable:
            bot.info(f'!!!!!! curPath returned invalid move {nextMove}, nuking curPath and continuing...')
            bot.curPath = None
            return (False, None)

        # Segmented flow plans keep independent executable segment heads, so the
        # legacy stale-head recovery below - which pops via pop_first_move (always
        # flat index 0) - can silently realign concrete segment state when the
        # drained/enemy-owned source actually belongs to a different segment.  For a
        # segmented curPath a non-owned or zero-army head source means that segment's
        # feed broke, so abandon the stored plan and fall through to fresh planning
        # rather than skipping the move silently.  Unsegmented paths keep the legacy
        # pop-and-continue recovery unchanged.
        if (bot.curPath.flow_paths
                and (nextMove.source.army <= 1
                     or nextMove.source.player != bot._map.player_index)):
            logbook.info(
                f"Abandoning segmented curPath: head {nextMove.source.x},{nextMove.source.y} "
                f"army={nextMove.source.army} player={nextMove.source.player} is stale")
            bot.curPath = None
            bot.curPathPrio = -1
            return (False, None)

        inc = 0
        while (
                nextMove
                and (
                   nextMove.source.army <= 1
                   or nextMove.source.player != bot._map.player_index
                )
        ):
            inc += 1
            if nextMove.source.army <= 1:
                logbook.info(
                    f"!!!!\nMove was from square with 1 or 0 army\n!!!!! {nextMove.source.x},{nextMove.source.y} -> {nextMove.dest.x},{nextMove.dest.y}")
            elif nextMove.source.player != bot._map.player_index:
                logbook.info(
                    f"!!!!\nMove was from square OWNED BY THE ENEMY\n!!!!! [{nextMove.source.player}] {nextMove.source.x},{nextMove.source.y} -> {nextMove.dest.x},{nextMove.dest.y}")
            logbook.info(f"{inc}: doing made move thing? Path: {bot.curPath}")
            bot.curPath.pop_first_move()
            if inc > 20:
                # UnitTests.test_fix_continue_cur_path.ContinueCurPathStalePathTests
                # (test_long_fully_stale_path_is_abandoned_instead_of_asserting and friends):
                # When a stored path's plan never actually executed -- eg the head move's
                # army was spent on a higher-priority move, or tiles along the path were
                # recaptured -- EVERY remaining move sources from a 0/1-army or enemy tile.
                # Long paths then legitimately need >20 stale pops in one call (observed
                # crashing 4 live FFA games at turns ~75-77), so this assertion's invariant
                # was wrong. Past the stale-pop limit the plan is unrecoverable, so abandon
                # curPath the same way the other invalid-path branches below do
                # (curPath = None, curPathPrio = -1) and let the caller replan.
                logbook.warning(
                    f"Abandoning curPath after popping {inc} stale moves whose sources were empty or enemy-owned. Path was {bot.curPath}")
                bot.curPath = None
                bot.curPathPrio = -1
                return (False, None)
            try:
                nextMove = bot.curPath.get_first_move()
            except:
                bot.curPath = None
                return (False, None)

        if nextMove is None:
            return (False, None)

        if nextMove.dest is not None:
            dest = nextMove.dest
            source = nextMove.source
            if source.isGeneral and not BM.BotDefense.BotDefense.general_move_safe(bot, dest):
                logbook.info(
                    f"Attempting to execute path move from self.curPath?")
                if BM.BotDefense.BotDefense.general_move_safe(bot, dest, move_half=True):
                    logbook.info("General move in path would have violated general min army allowable. Moving half.")
                    move = Move(source, dest, True)
                    return (True, move)
                else:
                    bot.curPath = None
                    bot.curPathPrio = -1
                    logbook.info("General move in path would have violated general min army allowable. Repathing.")

            else:
                while bot.curPath is not None:
                    if nextMove.source in defenseCriticalTileSet and nextMove.source.army > 5 and not (isinstance(bot.curPath, MoveListPath) and nextMove.dest.isCity and nextMove.dest.isNeutral):
                        tile = nextMove.source
                        logbook.info(
                            f"\n\n\n~~~~~~~~~~~\nSKIPPED: Move was from a negative tile {tile.x},{tile.y}\n~~~~~~~~~~~~~\n\n~~~\n")
                        bot.curPath = None
                        bot.curPathPrio = -1
                        if threat is not None:
                            isNonDominantFfa = BotStateQueries.is_still_ffa_and_non_dominant(bot)
                            killThreatPath = BM.BotCombatOps.BotCombatOps.kill_threat(bot, threat)
                            if killThreatPath is not None:
                                bot.info(f"REPLACED CURPATH WITH Final path to kill threat! {killThreatPath.toString()}")
                                bot.viewInfo.color_path(PathColorer(killThreatPath, 0, 255, 204, 255, 10, 200))
                                logbook.info(f'setting targetingArmy to {str(threat.path.start.tile)} in continue_cur_path when move wasnt safe for general')
                                bot.targetingArmy = bot.armyTracker.armies[threat.path.start.tile]
                                return (True, BotPathingUtils.get_first_path_move(bot, killThreatPath))
                        else:
                            logbook.warning("Negative tiles prevented a move but there was no threat???")

                    elif nextMove.source.player != bot._map.player_index or nextMove.source.army < 2:
                        logbook.info("\n\n\n~~~~~~~~~~~\nCleaned useless move from path\n~~~~~~~~~~~~~\n\n~~~\n")
                        bot.curPath.pop_first_move()
                        try:
                            nextMove = bot.curPath.get_first_move()
                        except:
                            bot.curPath = None
                            return (False, None)
                    else:
                        break
                if bot.curPath is not None and nextMove.dest is not None:
                    if nextMove.source == bot.general and not BM.BotDefense.BotDefense.general_move_safe(bot, nextMove.dest, nextMove.move_half):
                        bot.curPath = None
                        bot.curPathPrio = -1
                    else:
                        move = bot.curPath.get_first_move()
                        if move is not None:
                            lastFrom = None
                            lastTo = None
                            if bot._map.last_player_index_submitted_move:
                                lastFrom, lastTo, _ = bot._map.last_player_index_submitted_move

                            if move.source == lastFrom and move.dest == lastTo:
                                bot.curPath.pop_first_move()
                                move = bot.curPath.get_first_move()
                                if move is None:
                                    bot.curPath = None
                                    bot.curPathPrio = -1

                            if move is not None:
                                bot.info(f"CurPath cont {move}")
                                return (True, BotRepetition.move_half_on_repetition(bot, move, 6, 3))

        bot.info("path move failed...? setting curPath to none...")
        bot.info(f'path move WAS {bot.curPath}')
        bot.curPath = None
        return (False, None)

    @staticmethod
    def get_enemy_count_on_path(bot: EklipZBot, path: Path) -> int:
        numEn = 0
        for t in path.tileList:
            if bot._map.is_tile_enemy(t):
                numEn += 1
        return numEn

    @staticmethod
    def distance_from_general(bot: EklipZBot, sourceTile):
        if sourceTile == bot.general:
            return 0
        val = 0

        if bot._gen_distances:
            val = bot._gen_distances[sourceTile]
        return val

    @staticmethod
    def distance_from_teammate(bot: EklipZBot, sourceTile):
        if sourceTile == bot.teammate_general:
            return 0
        val = 0

        if BotStateQueries.is_all_in(bot):
            val = bot._ally_distances[sourceTile]
        return val

    @staticmethod
    def is_path_moving_mostly_away(bot: EklipZBot, path: Path, bMap: MapMatrixInterface[int]):
        distSum = 0
        for tile in path.tileList:
            distSum += bMap[tile]

        distAvg = distSum / path.length

        distStart = bMap[path.start.tile]
        distEnd = bMap[path.tail.tile]

        doesntAverageCloserToEnemySlightly = distEnd > distStart - path.length // 4
        notHuntingNearby = distEnd > bot.shortest_path_to_target_player.length // 6

        if notHuntingNearby and doesntAverageCloserToEnemySlightly and distAvg > distStart - path.length // 4:
            return True

        return False

    @staticmethod
    def get_path_subsegment_starting_from_last_move(bot: EklipZBot, launchPath: Path) -> Path:
        lastMoved = -1
        if bot.armyTracker.lastMove is not None:
            i = 1
            for t in launchPath.tileList:
                if bot.armyTracker.lastMove.source == t:
                    lastMoved = i
                    break
                if bot.armyTracker.lastMove.dest == t:
                    lastMoved = i - 1
                    break
                i += 1

        cut = False
        if 0 <= lastMoved < launchPath.length:
            if lastMoved > 0:
                tilePre = launchPath.tileList[lastMoved - 1]
                if tilePre.army <= 3 and launchPath.tileList[lastMoved].player == bot.general.player:
                    cut = True
            else:
                cut = True
        if cut:
            launchPath = launchPath.get_subsegment(launchPath.length - lastMoved, end=True)

        return launchPath

    @staticmethod
    def check_cur_path(bot: EklipZBot):
        if bot.curPath is None:
            return
        if bot.curPath.length == 0:
            bot.curPath = None
            return
        move = None
        try:
            move = bot.curPath.get_first_move()
        except:
            pass

        if move is None:
            if isinstance(bot.curPath, MoveListPath):
                # we intentionally return None regularly in MoveListPaths
                return

            logbook.info(f'curpath had no first move, dropping. {bot.curPath}')
            bot.curPath = None
            return

        if move.source is None or move.dest is None:
            logbook.info(f'curpath had bad move {move}, dropping. {bot.curPath}')
            bot.curPath = None
            return

        if isinstance(bot.curPath, Path) and not isinstance(bot.curPath, MoveListPath):
            if bot.curPath.start is None:
                bot.curPath = None
                return
            if bot.curPath.tail is None:
                bot.curPath = None
                return
            if bot.curPath.start.tile is None:
                bot.curPath = None
                return
            if bot.curPath.start.next is None:
                bot.curPath = None
                return
            if bot.curPath.start.next.tile is None:
                bot.curPath = None
                return
            if bot.curPath.tail.tile is None:
                bot.curPath = None
                return
            if bot.curPath.start.tile.player != bot.general.player:
                bot.curPath = None
                return
            if bot.curPath.length == 0:
                bot.curPath = None
                return

    @staticmethod
    def clean_up_path_before_evaluating(bot: EklipZBot):
        if not bot.curPath:
            return

        if bot.curPath.length == 0:
            bot.curPath = None
            return

        # Segmented flow plans (explicit gather+capture schedules committed to
        # curPath) already encode their executable segment structure.  The
        # GatherCapturePlan threshold-pop and the legacy Path head-guessing below
        # both assume one contiguous run and would silently realign concrete
        # segment state, so skip them entirely; the plan's own advance/invalidate
        # logic owns its segment heads.  Unsegmented plans (flow_paths == ()) keep
        # the legacy cleanup unchanged.
        if bot.curPath.flow_paths:
            return

        if isinstance(bot.curPath, GatherCapturePlan):
            firstMove = bot.curPath.get_first_move()
            thresh = bot.curPath.gathered_army / bot.curPath.length / 2 + 0.5
            while firstMove is not None and (firstMove.source.army < thresh or firstMove.source.player != bot.player.index):
                bot.curPath.pop_first_move()
                firstMove = bot.curPath.get_first_move()

        if not isinstance(bot.curPath, Path):
            return

        nextMove = bot.curPath.get_first_move()
        if (bot.last_move is None and nextMove is None) or (bot.curPath.start is not None and bot.curPath.start.next is not None and not BotRepetition.dropped_move(bot, bot.curPath.start.tile, bot.curPath.start.next.tile)):
            popped = bot.curPath.pop_first_move()
            if bot.curPath.length <= 0:
                logbook.info("TERMINATING CURPATH BECAUSE <= 0 ???? Path better be over")
                bot.curPath = None
            if bot.curPath is not None:
                if bot.curPath.start is not None and bot.curPath.start.next is not None and bot.curPath.start.next.next is not None and bot.curPath.start.next.next.next is not None and bot.curPath.start.tile == bot.curPath.start.next.next.tile and bot.curPath.start.next.tile == bot.curPath.start.next.next.next.tile:
                    logbook.info("\n\n\n~~~~~~~~~~~\nDe-duped path\n~~~~~~~~~~~~~\n\n~~~\n")
                    bot.curPath.pop_first_move()
                    bot.curPath.pop_first_move()
                    bot.curPath.pop_first_move()
                    bot.curPath.pop_first_move()
                elif bot.curPath.start is not None and bot.curPath.start.next is not None and bot.curPath.start.tile.x == bot.curPath.start.next.tile.x and bot.curPath.start.tile.y == bot.curPath.start.next.tile.y:
                    logbook.warning("           wtf, doubled up tiles in path?????")
                    bot.curPath.pop_first_move()
                    bot.curPath.pop_first_move()
        else:
            logbook.info("         --         missed move?")

    @staticmethod
    def get_value_per_turn_subsegment(
            bot: EklipZBot,
            path: Path,
            minFactor=0.7,
            minLengthFactor=0.1,
            negativeTiles=None
    ) -> Path:
        if not isinstance(path, Path):
            return path

        return path

        tileArrayRev = [t for t in reversed(path.tileList)]

        tileCount = len(tileArrayRev)
        vtArray = [0.0] * tileCount
        valArray = [0] * tileCount

        rollingSum = 0
        for i, tile in enumerate(tileArrayRev):
            if negativeTiles and tile in negativeTiles:
                continue

            if bot._map.is_tile_friendly(tile):
                rollingSum += tile.army - 1

            if i > 0:
                vtArray[tileCount - i - 1] = rollingSum / i
            valArray[tileCount - i - 1] = rollingSum

        trueVt = rollingSum / path.length
        cutoffVal = rollingSum * minFactor

        maxVtStart = 0
        maxVt = 0.0

        for i, tile in enumerate(path.tileList):
            if tile.player != bot.general.player:
                continue
            if i == path.length:
                continue
            if tile.army <= 1:
                continue

            lengthFactor = (path.length - i) / path.length
            if lengthFactor <= minLengthFactor:
                break

            vt = vtArray[i]
            if vt > maxVt and valArray[i] >= cutoffVal:
                maxVtStart = i
                maxVt = vt

        if maxVtStart == 0:
            return path

        newPath = path.get_subsegment(path.length - maxVtStart, end=True)

        if newPath.start.tile.army <= 1:
            bot.info(f'VT SUBSEGMENT HAD BAD ARMY {newPath.start.tile.army} on start tile {newPath.start.tile}')
            logbook.error(f'value_per_turn_subsegment turned {str(path)} into {str(newPath)}...? Start tile is 1. Returning original path...')
        if newPath.start.tile.player != bot.general.player:
            bot.info(f'VT SUBSEGMENT HAD BAD PLAYER {newPath.start.tile.player} on start tile {newPath.start.tile}')
            logbook.error(f'value_per_turn_subsegment turned {str(path)} into {str(newPath)}...? Start tile is not even owned by us. Returning the original path...')
        newPath.calculate_value(bot.general.player, teams=bot._map.team_ids_by_player_index)

        while newPath.start is not None and (newPath.start.tile.army < 2 or newPath.start.tile.player != bot.general.player):
            bot.viewInfo.add_info_line(f'Popping bad move {str(newPath.start.tile)} off of value-per-turn-subsegment-path')
            newPath.pop_first_move()
            if newPath.length == 0:
                break

        if newPath.length == 0:
            newPath = path.clone()
            bot.viewInfo.add_info_line(f'VT subsegment repair ALSO bad.')

            while newPath.get_first_move() is not None and (newPath.start.tile.army < 2 or newPath.start.tile.player != bot.general.player):
                bot.viewInfo.add_info_line(f'Popping bad move {str(newPath.start.tile)} off of value-per-turn-subsegment-path')
                newPath.pop_first_move()

        return newPath

    @staticmethod
    def get_path_to_target(
            bot: EklipZBot,
            target,
            maxTime=0.1,
            maxDepth=400,
            skipNeutralCities=True,
            skipEnemyCities=False,
            preferNeutral=True,
            fromTile=None,
            preferEnemy=False,
            maxObstacleCost: int | None = None,
            avoidEnemyVision: bool = False,
            avoidUsingExpandables: bool = True,
    ) -> Path | None:
        targets = set()
        targets.add(target)
        return BotPathingUtils.get_path_to_targets(
            bot,
            targets,
            maxTime,
            maxDepth,
            skipNeutralCities,
            skipEnemyCities,
            preferNeutral,
            fromTile,
            preferEnemy=preferEnemy,
            maxObstacleCost=maxObstacleCost,
            avoidEnemyVision=avoidEnemyVision,
            avoidUsingExpandables=avoidUsingExpandables,
        )

    @staticmethod
    def is_move_towards_enemy(bot: EklipZBot, move) -> bool:
        if move is None:
            return False

        if bot.targetPlayer is None:
            return False

        if bot.territories.territoryDistances[bot.targetPlayer][move.source] > bot.territories.territoryDistances[bot.targetPlayer][move.dest]:
            return True

        return False

    @staticmethod
    def is_tile_in_range_from(bot: EklipZBot, source: Tile, target: Tile, maxDist: int, minDist: int = 0) -> bool:
        dist = 1000
        if target == bot.general:
            dist = bot.distance_from_general(source)
        elif target == bot.targetPlayerExpectedGeneralLocation:
            dist = BotPathingUtils.distance_from_opp(bot, source)
        else:
            captDist = [dist]

            def distFinder(tile: Tile, d: int) -> bool:
                if tile.x == target.x and tile.y == target.y:
                    captDist[0] = d

                return tile.isObstacle

            SearchUtils.breadth_first_foreach_dist(bot._map, [source], maxDepth=maxDist + 1, foreachFunc=distFinder)

            dist = captDist[0]

        return minDist <= dist <= maxDist

    @staticmethod
    def get_euclid_shortest_from_tile_towards_target(bot: EklipZBot, sourceTile: Tile, towardsTile: Tile) -> Move:
        shortest = 100
        shortestTile = None
        for adj in sourceTile.movable:
            if adj.isObstacle:
                continue
            dist = bot._map.euclidDist(towardsTile.x, towardsTile.y, adj.x, adj.y)
            if dist < shortest:
                shortest = dist
                shortestTile = adj

        return Move(sourceTile, shortestTile)

    @staticmethod
    def get_path_to_targets(
            bot: EklipZBot,
            targets,
            maxTime=0.1,
            maxDepth=400,
            skipNeutralCities=True,
            skipEnemyCities=False,
            preferNeutral=True,
            fromTile=None,
            preferEnemy=True,
            maxObstacleCost: int | None = None,
            negativeTiles: typing.Set[Tile] | None = None,
            avoidEnemyVision: bool = False,
            avoidUsingExpandables: bool = True,
    ) -> Path | None:
        if fromTile is None:
            fromTile = bot.general
        if negativeTiles is not None:
            negativeTiles = negativeTiles.copy()
        if skipEnemyCities:
            if negativeTiles is None:
                negativeTiles = set()
            for enemyCity in bot.enemyCities:
                negativeTiles.add(enemyCity)

        if maxObstacleCost is None and bot.is_weird_custom:
            maxObstacleCost = bot._map.walled_city_base_value

        # prefer routing through tiles that cannot be expanded to neutral or enemy tiles already
        avoidExpandables = {}

        teams = bot._map.team_ids_by_player_index
        frTeam = bot.player.team
        enTeam = teams[bot.targetPlayer]

        if avoidUsingExpandables:
            for mv in bot.captureLeafMoves:
                refs = avoidExpandables.get(mv.source.tile_index, 0)
                avoidExpandables[mv.source.tile_index] = refs + 1
                refs = avoidExpandables.get(mv.dest.tile_index, 0)
                avoidExpandables[mv.dest.tile_index] = refs + 1

        if avoidEnemyVision and bot.targetPlayer != -1:
            for t in bot.armyTracker.visible_tiles_by_player[bot.targetPlayer]:
                avoidExpandables[t.tile_index] = 1

        isFfaSit = BM.BotTargeting.BotTargeting.is_ffa_situation(bot)

        def path_to_targets_priority_func(
                nextTile: Tile,
                currentPriorityObject):
            (dist, negEnemyTiles, negCityCount, negArmySum, goalIncrement) = currentPriorityObject
            dist += 1

            if nextTile.isCity:
                if skipEnemyCities and bot._map.is_tile_enemy(nextTile):
                    return None

                if nextTile.player == -1 and maxObstacleCost is not None and nextTile.army >= maxObstacleCost:
                    return None

            if nextTile.army <= 1 and teams[nextTile.player] == frTeam:
                negEnemyTiles += 2
                negArmySum += 2

            if preferEnemy and not BotStateQueries.is_all_in(bot):
                if bot._map.is_tile_on_team_with(nextTile, bot.targetPlayer):
                    negEnemyTiles -= 1
                    if nextTile.isCity:
                        negCityCount -= 1

                if not isFfaSit:
                    if not nextTile.visible:
                        negEnemyTiles -= 0.2
                    if not nextTile.discovered:
                        negEnemyTiles -= 0.2

                # negEnemyTiles -= int(bot.armyTracker.emergenceLocationMap[bot.targetPlayer][nextTile] ** 0.25)

            if negativeTiles is None or nextTile not in negativeTiles:
                if nextTile.isNeutral:
                    if nextTile.army <= 0 or (nextTile.isCity and nextTile.army < bot.player.standingArmy):
                        if preferNeutral:
                            negEnemyTiles -= 0.5
                            if nextTile.isCity:
                                negCityCount -= 1
                    else:
                        negEnemyTiles += 2
                        dist += min(nextTile.army + 1, 8)
                if bot._map.is_tile_friendly(nextTile):
                    negArmySum -= nextTile.army
                else:
                    negArmySum += nextTile.army

            refs = avoidExpandables.get(nextTile.tile_index, 0)
            if refs > 0:
                # this makes us much more likely to leave behind 2's that have multiple expansion options (so while we might then consume one with the next tile, the 2 we didn't consume still has extra space).
                negArmySum += 0.5 * refs
                negEnemyTiles += 1.0 * refs

            negArmySum += 1 - goalIncrement
            # negArmySum -= goalIncrement
            return dist, negEnemyTiles, negCityCount, negArmySum, goalIncrement

        startPriorityObject = (0, 0, 0, 0, 0.5)
        startTiles = {fromTile: (startPriorityObject, 0)}

        path = SearchUtils.breadth_first_dynamic(
            bot._map,
            startTiles,
            lambda tile, prioObj: tile in targets,
            maxDepth,
            skipNeutralCities,
            negativeTiles=negativeTiles,
            priorityFunc=path_to_targets_priority_func)

        return path

    @staticmethod
    def get_path_subsegment_to_closest_enemy_team_territory(bot: EklipZBot, path: Path) -> Path | None:
        idx = 0
        team = bot.targetPlayerObj.team
        minDist = bot.territories.territoryTeamDistances[team][path.start.tile]
        minIdx = 100
        for tile in path.tileList:
            thisDist = bot.territories.territoryTeamDistances[team][tile]
            if thisDist < minDist:
                minDist = thisDist
                minIdx = idx

            idx += 1

        if minIdx == 100:
            logbook.info(f'No closer path to enemy territory found than the start of the path, prefer not using this path at all.')
            return None

        subsegment = path.get_subsegment(minIdx)
        logbook.info(f'closest to enemy team territory was {str(subsegment.tail.tile)} at dist {minIdx}/{path.length}')
        return subsegment

    @staticmethod
    def distance_from_opp(bot: EklipZBot, sourceTile):
        if sourceTile == bot.targetPlayerExpectedGeneralLocation:
            return 0
        val = 0
        if bot.board_analysis and bot.board_analysis.intergeneral_analysis:
            val = bot.board_analysis.intergeneral_analysis.bMap[sourceTile]
        return val

    @staticmethod
    def distance_from_target_path(bot: EklipZBot, sourceTile):
        if sourceTile in bot.shortest_path_to_target_player.tileSet:
            return 0

        val = 0
        if bot.board_analysis and bot.board_analysis.shortest_path_distances:
            val = bot.board_analysis.shortest_path_distances[sourceTile]
        return val

    @staticmethod
    def get_distance_from_board_center(bot: EklipZBot, tile, center_ratio=0.25) -> float:
        distFromCenterX = abs((bot._map.cols / 2) - tile.x)
        distFromCenterY = abs((bot._map.rows / 2) - tile.y)

        distFromCenterX -= bot._map.cols * center_ratio
        distFromCenterY -= bot._map.rows * center_ratio

        if distFromCenterX < 0:
            distFromCenterX = 0
        if distFromCenterY < 0:
            distFromCenterY = 0
        return distFromCenterX + distFromCenterY

    @staticmethod
    def get_truncated_expansion_option(opt: TilePlanInterface, toTurns: int) -> TilePlanInterface:
        """
        Use this to make sure the bot can select important moves that take longer than the end of the round appropriately, like a 4 move city contestation when only 3 moves left in round etc.
        Does not guarantee that the .tileList .tileSet .tail etc are actually shorter, just reduces length and scales econValue according to its original value per turn.
        :param opt:
        :param toTurns:
        :return:
        """
        shortOpt = opt
        if isinstance(opt, Path):
            optPath: Path = opt
            shortOpt = optPath.get_subsegment(toTurns)
        elif isinstance(opt, InterceptionOptionInfo):
            optPath: Path = opt.path
            shortOpt = optPath.get_subsegment(toTurns)
        elif isinstance(opt, GatherCapturePlan):
            shortOpt = opt.clone()
            shortOpt._turns = toTurns
        else:
            logbook.error(f'UNEXPECTED TYPE {type(opt)} IN get_truncated_expansion_option')
            shortOpt = opt.clone()
            # shortOpt.length = toTurns
            shortOpt.turns = toTurns

        # it becomes worth whatever fraction of the full amount assigned was that this opt length is
        shortOpt.econValue = toTurns * opt.econValue / opt.length
        return shortOpt