from __future__ import annotations

import random

from StrategyModels import CycleStatsData
from Directives import Timings
import DebugHelper
from Path import Path
import SearchUtils
import logbook
from BotModules.BotCombatQueries import BotCombatQueries
from BotModules.BotComms import BotComms
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotTargeting import BotTargeting
from base.client.tile import Tile
import typing


if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

class BotTimings:
    @staticmethod
    def get_aggression_threshold(turn: int) -> int:
        """Tests/test_FFA.py::FFATests.test_should_target_brutongaster_adjacent_to_general_t50
        and test_should_kill_charles_iii_open_general_t80: the 'actively attacking us' bar
        scales with turn - early captures are far more meaningful than identical ones late.
        ~10 points per captured tile: one tile taken inside round 1 (t<25), two inside
        round 2, N inside round N already read as war, ramping to the historical flat 120
        bar by ~t250."""
        return 120 if turn >= 250 else (turn // 25 + 1) * 10 - 1

    @staticmethod
    def is_player_aggressive(bot: EklipZBot, player: int, turnPeriod: int = 50) -> bool:
        if player in bot._map.teammates:
            return False

        pObj = bot._map.players[player]
        if pObj.dead:
            return False
        if pObj.leftGame:
            return False

        if pObj.aggression_factor > BotTimings.get_aggression_threshold(bot._map.turn):
            return True

        return False

    @staticmethod
    def set_all_in_cycle_to_hit_with_current_timings(bot: EklipZBot, cycle: int, bufferTurnsEndOfCycle: int = 5):
        turnsLeftInCurrentCycle = bot.timings.cycleTurns - bot.timings.get_turn_in_cycle(bot._map.turn)
        bot.all_in_army_advantage_counter = cycle - turnsLeftInCurrentCycle + bufferTurnsEndOfCycle
        bot.all_in_army_advantage_cycle = cycle

    @staticmethod
    def get_opponent_cycle_stats(bot: EklipZBot) -> CycleStatsData | None:
        if bot.targetPlayer == -1:
            return None

        return bot.opponent_tracker.get_current_cycle_stats_by_player(bot.targetPlayer)

    @staticmethod
    def calculate_greedy_turns_available(bot: EklipZBot) -> int:
        if bot.targetPlayer == -1 or bot.target_player_gather_path is None:
            bot.viewInfo.add_stats_line(f'Approx greedT: 5 early targetPath? target={bot.targetPlayer} path={bot.target_player_gather_path is not None}')
            return 5

        # if BotTargeting.is_player_spawn_cramped(bot, spawnDist=bot.shortest_path_to_target_player.length):
        #     bot.viewInfo.add_stats_line(f'Approx greedT: 0 cramped spawnDist={bot.shortest_path_to_target_player.length}')
        #     bot.info(f'GREED=0 cramped spawnDist={bot.shortest_path_to_target_player.length}')
        #     return 0

        if bot.defend_economy:
            bot.viewInfo.add_stats_line(f'Approx greedT: 0 defend_economy')
            return 0

        defensiveTiles = set(bot.target_player_gather_path.tileList)

        defensiveTiles.update(bot.defensive_spanning_tree)

        # We also need to include our largest attacking tile if it is close to the enemy general
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_pre_gather_core_armies_and_hold_all_cities_against_fog_push:
        # only count the large tile when it is genuinely in a position to base race (near the
        # enemy general relative to the launch distance); the t710 core 33-stack deep in our
        # own territory is defensive army, not a race threat, and counting it zeroed greedT.
        for largeTile in bot.largePlayerTiles:
            if largeTile not in defensiveTiles:
                if (bot.board_analysis.intergeneral_analysis is not None
                        and bot.board_analysis.intergeneral_analysis.bMap.raw[largeTile.tile_index] <= min(8, bot.shortest_path_to_target_player.length // 2)):
                    defensiveTiles.add(largeTile)
                    break

        frArmy = BotCombatQueries.sum_friendly_army_near_or_on_tiles(bot, defensiveTiles, distance=0, player=bot.general.player)
        enArmyOffset = 0
        if bot.enemy_attack_path:
            # enArmyOffset = BotCombatQueries.sum_friendly_army_near_or_on_tiles(bot, [t for t in bot.enemy_attack_path.tileList if t.visible], distance=0, player=bot.targetPlayer)
            enArmyOffset = sum(t.army - 1 for t in bot.enemy_attack_path.tileList if t.visible and bot._map.is_tile_on_team_with(t, bot.targetPlayer))

        prevGreed = bot.approximate_greedy_turns_avail
        approxGreedyTurnsAvail = bot.opponent_tracker.get_approximate_greedy_turns_available(
            bot.targetPlayer,
            ourArmyNonIncrement=frArmy + bot.shortest_path_to_target_player.length // 2,
            opponentArmyOffset=enArmyOffset
        )

        finalGreedTurnsAvail = approxGreedyTurnsAvail
        if approxGreedyTurnsAvail == prevGreed:
            bot.viewInfo.add_info_line(f'greed stayed same, decrementing by 1 from {approxGreedyTurnsAvail} to {finalGreedTurnsAvail}')
            finalGreedTurnsAvail -= 1
        elif approxGreedyTurnsAvail < prevGreed - 1:
            bot.viewInfo.add_info_line(f'GREED TURNS DROPPED FROM {prevGreed} TO {approxGreedyTurnsAvail}')
        elif approxGreedyTurnsAvail > prevGreed:
            if approxGreedyTurnsAvail > prevGreed + 1:
                bot.viewInfo.add_info_line(f'greed increase from {prevGreed} to {approxGreedyTurnsAvail}')
            else:
                bot.viewInfo.add_info_line(f'greed increase BY 1 from {prevGreed} to {approxGreedyTurnsAvail}')

        bot.viewInfo.add_stats_line(f'Approx greedT: {finalGreedTurnsAvail} (our def {frArmy} opp enArmyOffset {enArmyOffset} -> {approxGreedyTurnsAvail})')

        return finalGreedTurnsAvail

    @staticmethod
    def prune_timing_split_if_necessary(bot: EklipZBot):
        if bot.target_player_gather_path is None:
            return

        if BotTargeting.is_ffa_situation(bot) and bot._map.turn < 150:
            return

        splitTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
        tilesUngathered = SearchUtils.count(
            bot._map.pathable_tiles,
            lambda tile: (
                    tile.player == bot.general.player
                    and tile not in bot.target_player_gather_path.tileSet
                    and tile.army > 1
            )
        )

        player = bot._map.players[bot.general.player]
        if tilesUngathered - player.cityCount - 1 < 1:
            timingAdjusted = splitTurn + tilesUngathered
            if timingAdjusted < bot.timings.launchTiming:
                bot.viewInfo.add_info_line(f"Moving up launch timing from {bot.timings.launchTiming} to splitTurn {splitTurn} + tilesUngathered {tilesUngathered} = ({timingAdjusted})")
                bot.timings.launchTiming = timingAdjusted
                bot.timings.splitTurns = timingAdjusted

    @staticmethod
    def get_remaining_move_time(bot: EklipZBot) -> float:
        used = bot.perf_timer.get_elapsed_since_update(bot._map.turn)
        moveCycleTime = 0.5
        latencyBuffer = 0.3
        allowedLatest = moveCycleTime - latencyBuffer
        remaining = allowedLatest - used
        if DebugHelper.IS_DEBUGGING:
            return max(remaining, 0.1)
        return remaining

    @staticmethod
    def timing_cycle_ended(bot: EklipZBot):
        bot.is_winning_gather_cyclic = False
        bot.viewInfo.add_info_line(f'Timing cycle ended, turn {bot._map.turn}')
        bot.cities_gathered_this_cycle = set()
        bot.tiles_gathered_to_this_cycle = set()
        bot.tiles_captured_this_cycle = set()
        bot.tiles_evacuated_this_cycle = set()
        bot.city_expand_plan = None
        bot.curPath = None
        player = bot._map.players[bot.general.player]
        cityCount = player.cityCount

        citiesAvoided = 0
        if player.cityCount > 4:
            for city in sorted(player.cities, key=lambda c: c.army):
                if citiesAvoided >= cityCount // 2 - 2:
                    break
                citiesAvoided += 1
                bot.viewInfo.add_info_line(f'AVOIDING CITY {repr(city)}')
                bot.cities_gathered_this_cycle.add(city)

        bot.locked_launch_point = None
        bot.fog_launch_deadline = None
        bot.flanking = False

    @staticmethod
    def get_timings_old(bot: EklipZBot) -> Timings:
        with bot.perf_timer.begin_move_event('GatherAnalyzer scan'):
            bot.gatherAnalyzer.scan()

        countOnPath = 0
        if bot.target_player_gather_targets is not None:
            countOnPath = SearchUtils.count(bot.target_player_gather_targets, lambda tile: bot._map.is_tile_friendly(tile))
        cycleDuration = 50
        gatherSplit = 0
        realDist = BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation)
        longSpawns = bot.target_player_gather_path is not None and realDist > 22
        genPlayer = bot._map.players[bot.general.player]
        targPlayer = None
        if bot.targetPlayer != -1:
            targPlayer = bot._map.players[bot.targetPlayer]
            bot.opponent_tracker.get_tile_differential()

        frTileCount = genPlayer.tileCount
        for teammate in bot._map.teammates:
            teamPlayer = bot._map.players[teammate]
            frTileCount += teamPlayer.tileCount

        if False and longSpawns and genPlayer.tileCount > 80:
            if BotStateQueries.is_all_in(bot):
                if genPlayer.tileCount > 80:
                    cycleDuration = 100
                    gatherSplit = 60
                else:
                    gatherSplit = min(40, genPlayer.tileCount - 10)
            elif genPlayer.tileCount > 120:
                cycleDuration = 100
                gatherSplit = 50
            elif genPlayer.tileCount > 100:
                cycleDuration = 100
                gatherSplit = 55
        else:
            if BotStateQueries.is_all_in(bot):
                if genPlayer.tileCount > 95:
                    cycleDuration = 100
                    gatherSplit = 76
                else:
                    cycleDuration = 50
                    gatherSplit = 35
            elif genPlayer.tileCount - countOnPath > 140 or realDist > 35:
                cycleDuration = 100
                gatherSplit = 65
            elif genPlayer.tileCount - countOnPath > 120 or realDist > 29:
                gatherSplit = 24
            elif genPlayer.tileCount - countOnPath > 100:
                gatherSplit = 24
            elif genPlayer.tileCount - countOnPath > 85:
                gatherSplit = 24
            elif genPlayer.tileCount - countOnPath > 65:
                gatherSplit = 23
            elif genPlayer.tileCount - countOnPath > 45:
                gatherSplit = 22
            elif genPlayer.tileCount - countOnPath > 30:
                gatherSplit = 21
            elif genPlayer.tileCount - countOnPath > 21:
                gatherSplit = 20
            else:
                gatherSplit = genPlayer.tileCount - countOnPath
                randomVal = 0

            gatherSplit = min(gatherSplit, genPlayer.tileCount - countOnPath)

        if bot._map.turn < 100:
            cycleDuration = 50
            gatherSplit = 20

        gatherSplit = min(gatherSplit, genPlayer.tileCount - countOnPath)

        # if bot.targetPlayer == -1 and bot._map.remainingPlayers == 2:
        #     gatherSplit += 3

        quickExpandSplit = 0
        if bot._map.turn > 50:
            if bot.targetPlayer != -1:
                maxAllowed = bot.behavior_max_allowed_quick_expand
                winningBasedMin = int(targPlayer.tileCount - genPlayer.tileCount + genPlayer.tileCount / 8)
                quickExpandSplit = min(maxAllowed, max(0, winningBasedMin))
                logbook.info(f"quickExpandSplit: {quickExpandSplit}")

        if bot.defend_economy:
            gatherSplit += 2
            quickExpandSplit = 0

        if bot.currently_forcing_out_of_play_gathers:
            gatherSplit += 2
            quickExpandSplit = 0

        if BotStateQueries.is_still_ffa_and_non_dominant(bot):
            quickExpandSplit = 0
            gatherSplit += 4
            if bot.targetPlayer != -1 and bot.targetPlayerObj.aggression_factor > 150:
                gatherSplit = 50 - bot.shortest_path_to_target_player.length - 4

        disallowEnemyGather = False

        offset = bot._map.turn % cycleDuration
        if offset % 50 != 0:
            bot.viewInfo.add_info_line(f"offset being reset to 0 from {offset}")
            offset = 0

        pathValueWeight = 0
        pathLength = 8
        if bot.target_player_gather_path is not None:
            subsegment = bot.target_player_gather_path.get_subsegment(int(bot.target_player_gather_path.length // 2))
            subsegment.calculate_value(bot.general.player, teams=bot._map.team_ids_by_player_index)
            pathValueWeight = max(pathValueWeight, int(max(1.0, subsegment.value) ** 0.75))
            pathLength = max(pathLength, bot.target_player_gather_path.length)

        launchTiming = cycleDuration - pathValueWeight - pathLength - 4 + bot.behavior_launch_timing_offset

        tileDiff = bot.opponent_tracker.get_tile_differential()
        if tileDiff < 2:
            back = max(-10, tileDiff // 2) - 2
            bot.viewInfo.add_info_line(f'gathSplit back {back} turns due to tileDiff {tileDiff}')
            gatherSplit += back

        if bot.flanking:
            gatherSplit += bot.behavior_flank_launch_timing_offset
            launchTiming = gatherSplit
            quickExpandSplit = 0

        if bot.teammate_path is not None and bot.target_player_gather_path is not None and bot.target_player_gather_path.start.tile == bot.teammate_general:
            gatherSplit -= bot.teammate_path.length // 2 + 2
            launchTiming = gatherSplit

        isOurPathAMostlyFogAltPath = False
        if bot.target_player_gather_path is not None:
            numFog = BotPathingUtils.get_undiscovered_count_on_path(bot, bot.target_player_gather_path)
            numEn = BotPathingUtils.get_enemy_count_on_path(bot, bot.target_player_gather_path)

            overage = 2 * numFog - 1 * bot.target_player_gather_path.length // 2 - numEn
            if overage > 0 and bot._map.turn > 85 and numEn < bot.target_player_gather_path.length // 3:
                isOurPathAMostlyFogAltPath = True
                bot.viewInfo.add_info_line(f'launch reduc {overage} bc fog {numFog} vs pathlen {bot.target_player_gather_path.length}')
                launchTiming -= overage
                gatherSplit -= overage

        if launchTiming < gatherSplit:
            gatherSplit += bot.behavior_launch_timing_offset
            if bot.flanking:
                gatherSplit += bot.behavior_flank_launch_timing_offset
            bot.viewInfo.add_info_line(f'launchTiming was {launchTiming} (pathValueWeight {pathValueWeight}), targetLen {pathLength}, adjusting to be same as gatherSplit {gatherSplit}')
            launchTiming = gatherSplit
        else:
            bot.viewInfo.add_info_line(f'launchTiming {launchTiming} (pathValueWeight {pathValueWeight}), targetLen {pathLength}')

        correction = bot._map.turn % 50
        timings = Timings(cycleDuration, quickExpandSplit, gatherSplit, launchTiming, offset, bot._map.turn + cycleDuration - correction, disallowEnemyGather)
        timings.is_early_flank_launch = isOurPathAMostlyFogAltPath

        if bot.teammate_general is not None and bot.teammate_communicator.is_team_lead and bot.target_player_gather_path is not None and correction < timings.launchTiming and bot._map.turn >= 50:
            BotComms.send_teammate_communication(bot,
                f'Launch turn {(bot._map.turn + timings.launchTiming - correction) // 2} from here:',
                pingTile=bot.target_player_gather_path.start.tile,
                cooldown=5,
                detectionKey='2v2 launch timings')

        logbook.info(f"Recalculated timings. longSpawns {longSpawns}, Timings {str(timings)}")
        return timings

    @staticmethod
    def get_launch_enemy_main_tiles(bot: EklipZBot) -> typing.AbstractSet[Tile]:
        """Return the target general's territory, or the largest target island when unknown."""
        islandBuilder = bot.tileIslandBuilder
        if islandBuilder is None or bot.targetPlayer < 0:
            return frozenset()
        targetTeam = bot._map.team_ids_by_player_index[bot.targetPlayer]
        expectedGeneral = bot.targetPlayerExpectedGeneralLocation
        mainIsland = (islandBuilder.tile_island_lookup.raw[expectedGeneral.tile_index]
                      if expectedGeneral is not None else None)
        if mainIsland is None or mainIsland.team != targetTeam:
            mainIsland = max(
                (leaf.full_island or leaf for leaf in islandBuilder.tile_islands_by_team_id[targetTeam]),
                key=lambda island: (island.tile_count, -island.tiles_by_army[0].tile_index), default=None)
        return (mainIsland.full_island or mainIsland).tile_set if mainIsland is not None else frozenset()

    @staticmethod
    def _get_round_launch_window(bot: EklipZBot, cycle: int) -> tuple[int, int] | None:
        """Estimate the approach and follow-up moves for a normal mainland launch."""
        gatherPath = bot.target_player_gather_path
        generalPath = bot.shortest_path_to_target_player
        if (bot._map.turn < 50 or bot._map.remainingPlayers != 2 or bot.flanking or bot.targetPlayer < 0
                or gatherPath is None or generalPath is None or gatherPath.start is None
                or gatherPath.tail is None or generalPath.tail is None):
            return None
        if gatherPath.start.tile is bot.general:
            route = gatherPath
        elif gatherPath.tail.tile is generalPath.tail.tile:
            route = generalPath
        else:
            return None  # Launch injection would path to a different target.
        if route.tail.tile.isCity and bot._map.is_tile_on_team_with(route.tail.tile, bot.targetPlayer):
            return None  # A dedicated city launch has its own target, not a mainland sweep.
        mainEnemyTiles = BotTimings.get_launch_enemy_main_tiles(bot)
        if not mainEnemyTiles:
            return None
        for step, tile in enumerate(route.tileList[1:], 1):
            if step >= cycle or tile.isMountain or (tile.isObstacle and not tile.isCity):
                return None
            if tile in mainEnemyTiles and bot._map.is_tile_on_team_with(tile, bot.targetPlayer):
                # Leave room for more than the entry capture, including hops between captures.
                followUpTurns = min(9, len(mainEnemyTiles) - 1, cycle - step)
                return step, followUpTurns
        return None

    @staticmethod
    def get_timings(bot: EklipZBot) -> Timings:
        with bot.perf_timer.begin_move_event('GatherAnalyzer scan'):
            bot.gatherAnalyzer.scan()

        if bot.target_player_gather_path is None:
            bot.recalculate_player_paths(force=True)

        countFrOnPath = 0
        countEnOnPath = 0
        countNeutOnPath = 0

        launchTiming = 16
        gatherSplit = 16
        if BotStateQueries.is_still_ffa_and_non_dominant(bot) and bot.targetPlayer != -1:
            gatherSplit = 32

        timeOutsideLaunchAndGath = 0

        cycle = 50
        expValue = 20.0
        bypass = True
        if bot.expansion_plan is not None and bot.target_player_gather_targets is not None:
            bypass = False
            expValue = bot.expansion_plan.cumulative_econ_value
            for opt in bot.expansion_plan.all_paths:
                if opt.length < 1:
                    continue
                if opt.econValue / opt.length > 0.99 and opt.tileSet.isdisjoint(bot.target_player_gather_targets):
                    timeOutsideLaunchAndGath += opt.length

        if bot.target_player_gather_path is not None:
            for t in bot.target_player_gather_path.tileList:
                if bot._map.is_tile_friendly(t):
                    countFrOnPath += 1
                elif bot._map.is_tile_on_team(t, bot.targetPlayer):
                    countEnOnPath += 1
                elif t.player == -1:
                    countNeutOnPath += 1
            cycle = 50
            if bot.timings is not None:
                cycle = bot.timings.cycleTurns
            launchTiming = cycle - bot.shortest_path_to_target_player.length - 1 + bot.behavior_launch_timing_offset
            launchTiming += countEnOnPath // 2
            launchTiming += countNeutOnPath // 2
            launchTiming -= countFrOnPath // 2

            xPweight = int(expValue * 0.5)
            minExpWeighted = 32
            expGatherTiming = max(15, min(minExpWeighted, 50 - timeOutsideLaunchAndGath))
            gatherSplit = min(launchTiming, expGatherTiming)
            if not bypass:
                bot.viewInfo.add_info_line(
                    f'timingsBase: g{gatherSplit} <- min(launch {launchTiming}, max(15, min({minExpWeighted}, 50-timeAv {timeOutsideLaunchAndGath} ({50 - timeOutsideLaunchAndGath}))), en{countEnOnPath}, fr{countFrOnPath}, nt{countNeutOnPath}, expW {xPweight}')

        randomVal = random.randint(-2, 2)
        spawnDist = BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation)
        longSpawns = bot.target_player_gather_path is not None and spawnDist > 22
        genPlayer = bot._map.players[bot.general.player]

        gatherSplit = min(gatherSplit, genPlayer.tileCount - countFrOnPath)

        gatherSplit += randomVal

        quickExpandSplit = 0

        if bot.defend_economy:
            gatherSplit += 2

        if bot.currently_forcing_out_of_play_gathers:
            gatherSplit += 2

        if BotStateQueries.is_still_ffa_and_non_dominant(bot):
            oldGath = gatherSplit
            gatherSplit = 38

            if bot.targetPlayer != -1:
                gatherSplit = 50 - bot.shortest_path_to_target_player.length

            if bot.targetPlayer != -1 and bot.targetPlayerObj.aggression_factor > 150:
                gatherSplit = 50 - bot.shortest_path_to_target_player.length - 4

            bot.info(f'FFA gath split adjust {oldGath} -> {gatherSplit}')

        disallowEnemyGather = False

        # tileDiff = bot.opponent_tracker.get_tile_differential()
        # if tileDiff < 4:
        #     back = max(-10, tileDiff // 2) - 2
        #     if not bypass:
        #         bot.viewInfo.add_info_line(f'gathSplit/launch back {back} turns due to tileDiff {tileDiff}')
        #     gatherSplit += back
        #     launchTiming += back

        if bot.flanking:
            bot.viewInfo.add_info_line(f'gathSplit flanking += {bot.behavior_flank_launch_timing_offset}')
            gatherSplit += bot.behavior_flank_launch_timing_offset
            launchTiming = gatherSplit

        if bot.teammate_path is not None and bot.target_player_gather_path is not None and bot.target_player_gather_path.start.tile == bot.teammate_general:
            gatherSplit -= bot.teammate_path.length // 2 + 2
            launchTiming = gatherSplit

        isOurPathAMostlyFogAltPath = False
        if bot.target_player_gather_path is not None:
            pathCheck = bot.target_player_gather_path
            if pathCheck.length > 25:
                pathCheck = pathCheck.get_subsegment(25)
            numFog = BotPathingUtils.get_undiscovered_count_on_path(bot, pathCheck)
            numEn = BotPathingUtils.get_enemy_count_on_path(bot, pathCheck)
            if numEn > 0 or bot.target_player_gather_path.length < 20:
                overage = 2 * numFog - 1 * pathCheck.length // 2 - numEn
                if overage > 0 and bot._map.turn > 85 and numEn < pathCheck.length // 3:
                    isOurPathAMostlyFogAltPath = True
                    if not bypass:
                        bot.viewInfo.add_info_line(f'launch reduc {overage} bc fog {numFog} vs pathlen {pathCheck.length}')
                    launchTiming -= overage
                    gatherSplit -= overage

        while launchTiming < 0:
            bot.info(f'increasing launch timing {launchTiming} by increasing cycle duration')
            cycle += 50
            launchTiming += 50
            gatherSplit += 50

        if launchTiming > 32:
            launchTiming = 32
        if gatherSplit > 24:
            gatherSplit = 24

        if launchTiming < gatherSplit:
            if not bypass:
                bot.viewInfo.add_info_line(f'adjusting launchTiming (was {launchTiming}) to be same as gatherSplit {gatherSplit}, targetLen {bot.shortest_path_to_target_player.length}')
            launchTiming = gatherSplit
        else:
            if not bypass:
                bot.viewInfo.add_info_line(f'launchTiming {launchTiming}, targetLen {bot.shortest_path_to_target_player.length}')

        correction = bot._map.turn % 50
        if launchTiming % 2 == 1:
            launchTiming += 1
        # Tests/test_BotBehavior.py::BotBehaviorTests.test_should_schedule_long_launch_early_enough_to_capture_enemy_land:
        # Reserve useful time on the front after the march, regardless of launch offsets.
        launchWindow = BotTimings._get_round_launch_window(bot, cycle)
        if launchWindow is not None:
            approachTurns, followUpTurns = launchWindow
            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_before_choke_launch_at_round_start:
            # A long approach must not shorten the gather split below 15 turns.
            latestLaunch = max(15, (cycle - approachTurns - followUpTurns) // 2 * 2)
            if launchTiming > latestLaunch:
                bot.viewInfo.add_info_line(
                    f'Launch {launchTiming}->{latestLaunch}: {cycle}-{approachTurns}-{followUpTurns} (front+push)')
                launchTiming = latestLaunch
                gatherSplit = min(gatherSplit, launchTiming)
        timings = Timings(cycle, quickExpandSplit, gatherSplit, launchTiming, 0, bot._map.turn + cycle - correction, disallowEnemyGather)
        timings.is_early_flank_launch = isOurPathAMostlyFogAltPath

        logbook.info(f"Recalculated timings. longSpawns {longSpawns}, Timings {str(timings)}")
        return timings
