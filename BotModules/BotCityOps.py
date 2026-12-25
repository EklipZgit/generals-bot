from __future__ import annotations

import contextlib
import typing

import BotModules as BM
import DebugHelper
import Gather
import logbook

from Interfaces import TilePlanInterface
import SearchUtils
from BotModules.BotCityCaptureControl import BotCityCaptureControl
from BotModules.BotCombatQueries import BotCombatQueries
from BotModules.BotCombatOps import BotCombatOps
from BotModules.BotDefense import BotDefense
from BotModules.BotPathingUtils import BotPathingUtils
from BotModules.BotRendering import BotRendering
from BotModules.BotStateQueries import BotStateQueries
from BotModules.BotTargeting import BotTargeting

from BotModules.BotComms import BotComms
from BotModules.BotGatherOps import BotGatherOps, TreeMoveValueFunc
from BotModules.BotTimings import BotTimings
from DangerAnalyzer import ThreatType, ThreatObj
from Gather import GatherTreeNode, GatherCapturePlan
from Interfaces.TilePlanInterface import PathMove
from MapMatrix import MapMatrixInterface
from Path import Path, MoveListPath
from Strategy.CityContestationSafety import get_predicted_city_army_reserve, get_safe_predicted_city_approaches, is_undiscovered_predicted_city
from Strategy.WinConditionAnalyzer import WinCondition
from StrategyModels import ExpansionPotential
from ViewInfo import TargetStyle, PathColorer
from Models.Move import Move
from base.client.map import Player, Tile, MapBase, MODIFIER_CRYSTAL_CLEAR
import typing


if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

class BotCityOps:
    @staticmethod
    def _format_city_safety_tiles(tiles: typing.Iterable[Tile]) -> str:
        return ' | '.join(sorted([f'{t.x},{t.y}:p{t.player}:a{t.army}:vis{t.visible}:disc{t.discovered}' for t in tiles]))

    @staticmethod
    def _log_city_capture_negative_tile_state(
            bot: EklipZBot,
            context: str,
            targetCity: Tile | None,
            negativeTiles: typing.Set[Tile],
    ) -> None:
        logbook.info(
            f"CITY_CAPTURE_NEG_STATE context={context} "
            f"generalInNeg={bot.general in negativeTiles} negCount={len(negativeTiles)} "
            f"negatives={'|'.join(str(t) for t in sorted(negativeTiles, key=lambda t: bot.board_analysis.intergeneral_analysis.aMap.raw[t.tile_index]))}"
        )

    @staticmethod
    def build_neutral_city_capture_gather_priority_matrix(
            bot: EklipZBot,
            committedCityCapturePlanTiles: typing.Set[Tile] | None = None,
    ) -> MapMatrixInterface[float]:
        """
        Build the gather-priority matrix for a neutral-city capture, penalizing friendly tiles
        increasingly as they approach the enemy general.

        @param bot: Bot whose intergeneral distance maps and default gather tiebreaks are used.
        @param committedCityCapturePlanTiles: Previous-turn city commitment to bias for consistency.
            Defaults to the live commitment set for callers that have not reset it for rebuilding.
        @return: Default gather tiebreak matrix plus city-capture-specific forwardness penalties.
        """
        matrix = BotGatherOps.get_gather_tiebreak_matrix(bot)
        intergeneral = bot.board_analysis.intergeneral_analysis
        intergeneralDistance = bot.board_analysis.inter_general_distance
        if intergeneral is None or intergeneralDistance <= 0:
            return matrix

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_neutral_city_immediately_when_behind_on_cities:
        # forward tiles such as 7,12/8,12/9,12/9,11 are attack/expansion assets, not safe fuel for a
        # backwards neutral-city gather. The penalty starts at zero outside the contested band and
        # scales linearly toward enemy territory, proportionally to the movable army being redirected.
        enemyDistances = intergeneral.bMap.raw
        # Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
        # penalize gather fuel by proximity to enemy TERRITORY, not by enemy-general distance:
        # enemy-general distance cannot separate flank-creep tiles from backwards fuel (both sit
        # at similar bMap distances), while territory distance separates them cleanly (flank tiles
        # at 2-8, backwards fuel at 12+). Tiles close to enemy land are expansion/defense assets
        # that should keep creeping toward the enemy, not fuel to pull backwards. Distance to
        # enemy general is still used as the scale so larger maps scale the contested band.
        territoryRaw = None
        if bot.targetPlayer != -1:
            territoryRaw = bot.territories.territoryDistances[bot.targetPlayer].raw
        for tile in bot._map.reachable_tiles:
            if not bot._map.is_tile_on_team_with(tile, bot.general.player):
                continue
            if tile.isCity or tile.isGeneral:
                continue
            if tile.army <= 1:
                continue
            movable = tile.army - 1
            positionalPenalty = 0.0
            if territoryRaw is not None:
                terrDist = territoryRaw[tile.tile_index]
                contestedBand = max(4.0, intergeneralDistance / 2)
                if terrDist < contestedBand:
                    # Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
                    # forward tiles are attack/expansion assets, not safe fuel for a backwards
                    # neutral-city gather. Scale the opportunity cost by movable army, but keep it
                    # below one movable army so every non-swamp gatherable tile remains connected.
                    positionalPenalty = 0.85 * ((contestedBand - terrDist) / contestedBand) * movable
                elif terrDist > contestedBand:
                    backwardsBonus = 0.5 * (terrDist - contestedBand)
                    # The same scaling magnifies the bonus of backwards 3s, which are the correct
                    # high-yield gather fuel, but caps large non-city stacks so positional preference
                    # cannot outscale the real army value of cities and generals.
                    if tile.army > 2:
                        backwardsBonus *= min(4, 2 * movable)
                    positionalPenalty = -backwardsBonus
            else:
                enemyDist = enemyDistances[tile.tile_index]
                if enemyDist < intergeneralDistance:
                    positionalPenalty = 0.85 * ((intergeneralDistance - enemyDist) / intergeneralDistance) * movable
            if positionalPenalty != 0.0:
                matrix.raw[tile.tile_index] -= positionalPenalty
            if not tile.isSwamp:
                minMatrixVal = 0.1 - movable
                if matrix.raw[tile.tile_index] < minMatrixVal:
                    matrix.raw[tile.tile_index] = minMatrixVal

        # Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
        # consistency hysteresis: tiles committed to the city capture plan on previous turns
        # get a small gather-value bonus so one-turn value jitter cannot reshuffle the forest
        # corridors without genuinely new information. city_capture_plan_tiles round-trips
        # through txtmap serialization, so resumed games rebuild the same bias.
        if committedCityCapturePlanTiles is None:
            committedCityCapturePlanTiles = bot.city_capture_plan_tiles
        for tile in committedCityCapturePlanTiles:
            matrix.raw[tile.tile_index] += 2.0

        return matrix

    @staticmethod
    def _get_previous_turn_city_capture_plan_tiles(bot: EklipZBot) -> typing.Set[Tile]:
        """Return the serialized city commitment only while it still represents a previous turn."""
        if bot.city_capture_plan_last_updated < bot._map.turn:
            return set(bot.city_capture_plan_tiles)
        return set()

    @staticmethod
    def _get_city_defense_tile_contribution(
            bot: EklipZBot,
            tile: Tile,
            targetCity: Tile,
            defTile: Tile,
            defTurns: int,
    ) -> int:
        spareArmy = max(0, tile.army - 1)
        if spareArmy <= 0:
            return 0

        cityDist = bot._map.distance_mapper.get_distance_between(targetCity, tile)
        defDist = bot._map.distance_mapper.get_distance_between(defTile, tile)
        generalDist = bot.distance_from_general(tile)
        cityToDefDist = bot._map.distance_mapper.get_distance_between(targetCity, defTile)
        reclaimWindow = defTurns - max(cityDist, defDist)
        reclaimPenalty = max(cityDist, defDist) + max(0, generalDist - cityToDefDist)
        contribution = max(0, spareArmy - reclaimPenalty)

        if reclaimWindow <= 0:
            contribution = 0
        elif reclaimWindow < 4:
            contribution = min(contribution, max(0, spareArmy // 3))
        elif reclaimWindow < 7:
            contribution = min(contribution, max(0, spareArmy // 2))

        return contribution

    @staticmethod
    def _log_city_defense_tile_contribution(
            bot: EklipZBot,
            tile: Tile,
            targetCity: Tile,
            defTile: Tile,
            defTurns: int,
            contribution: int,
    ) -> None:
        if not DebugHelper.is_debug_or_unit_test_mode():
            return

        spareArmy = max(0, tile.army - 1)
        cityDist = bot._map.distance_mapper.get_distance_between(targetCity, tile)
        defDist = bot._map.distance_mapper.get_distance_between(defTile, tile)
        generalDist = bot.distance_from_general(tile)
        cityToDefDist = bot._map.distance_mapper.get_distance_between(targetCity, defTile)
        reclaimWindow = defTurns - max(cityDist, defDist)
        logbook.info(
            f'CITY_SAFETY_TILE_CONTRIBUTION turn={bot._map.turn} '
            f'tile={tile.x},{tile.y}:p{tile.player}:a{tile.army}:vis{tile.visible}:disc{tile.discovered} '
            f'targetCity={targetCity.x},{targetCity.y} defTile={defTile.x},{defTile.y} '
            f'spareArmy={spareArmy} cityDist={cityDist} defDist={defDist} generalDist={generalDist} '
            f'cityToDefDist={cityToDefDist} reclaimWindow={reclaimWindow} contribution={contribution}'
        )

    @staticmethod
    def capture_cities(
            bot: EklipZBot,
            negativeTiles: typing.Set[Tile],
            forceNeutralCapture: bool = False,
    ) -> typing.Tuple[Path | None, Move | None]:
        capturePath, move, _ = BotCityOps.capture_cities_with_plan_option(
            bot,
            negativeTiles,
            forceNeutralCapture=forceNeutralCapture,
        )
        return capturePath, move

    @staticmethod
    def capture_cities_with_plan_option(
            bot: EklipZBot,
            negativeTiles: typing.Set[Tile],
            forceNeutralCapture: bool = False,
            includeContestOption: bool = True,
            ignoreContestSuppressionForNeutral: bool = False,
            preferNeutralCapture: bool = False,
            neutralCityFilter: typing.Callable[[Tile], bool] | None = None,
            neutralOnly: bool = False,
    ) -> typing.Tuple[Path | None, Move | None, TilePlanInterface | None]:
        """Builds the valued city-capture plan, applying neutral legality filters before selection.

        `neutralCityFilter` rejects neutral candidates during candidate generation. `neutralOnly`
        additionally makes enemy cities and enemy-city contest fallbacks illegal rather than
        letting a failed neutral search turn into an attack.
        """
        negativeTiles = negativeTiles.copy()

        if BotStateQueries.is_all_in(bot) and not bot.all_in_city_behind:
            return None, None, None
        logbook.info(f"------------\n     CAPTURE_CITIES (force_city_take {bot.force_city_take}), negative_tiles {str(negativeTiles)}\n--------------")
        killSearchDist = 3
        genDist = min(30, BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation))
        if not BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation) > 20:
            killSearchDist = max(4, int(genDist * 0.2))
        isNeutCity = False

        wasCityAllIn = bot.all_in_city_behind

        with bot.perf_timer.begin_move_event('Build City Analyzer'):
            tileScores = bot.cityAnalyzer.get_sorted_neutral_scores()
            enemyTileScores = bot.cityAnalyzer.get_sorted_enemy_scores()

            if bot.info_render_city_priority_debug_info:
                for i, ts in enumerate(tileScores):
                    tile, cityScore = ts
                    bot.viewInfo.midLeftGridText[tile] = f'c{i}'
                    BotRendering.add_city_score_to_view_info(cityScore, bot.viewInfo)

                for i, ts in enumerate(enemyTileScores):
                    tile, cityScore = ts
                    bot.viewInfo.midLeftGridText[tile] = f'm{i}'
                    BotRendering.add_city_score_to_view_info(cityScore, bot.viewInfo)

        rapidCityPath = BotCityOps.find_rapid_city_path(bot, neutralCityFilter=neutralCityFilter, neutralOnly=neutralOnly)
        if rapidCityPath is not None:
            BotCityOps._apply_city_capture_plan_value(bot, rapidCityPath, rapidCityPath.tail.tile)
            return rapidCityPath, None, rapidCityPath

        with bot.perf_timer.begin_move_event('finding neutral city path'):
            neutPath = BotCityOps.find_neutral_city_path(bot, ignoreContestSuppression=ignoreContestSuppressionForNeutral, neutralCityFilter=neutralCityFilter)

        desiredGatherTurns = -1
        with bot.perf_timer.begin_move_event('Find Enemy City Path'):
            if neutralOnly:
                path = None
            else:
                desiredGatherTurns, path = BotTargeting.find_enemy_city_path(bot, negativeTiles=set(bot.win_condition_analyzer.defend_cities), force=neutPath is None)

        if path:
            logbook.info(f"   find_enemy_city_path returned {str(path)}")
        else:
            logbook.info("   find_enemy_city_path returned None.")
        player = bot._map.players[bot.general.player]
        largestTile = bot.general
        for tile in player.tiles:
            if tile.army > largestTile.army:
                largestTile = tile

        mustContestEnemy = False
        if path is not None:
            enCity = path.tail.tile
            if not bot.territories.is_tile_in_enemy_territory(enCity) and enCity.discovered:
                logbook.info(f'MUST CONTEST ENEMY CITY {str(enCity)}')
                mustContestEnemy = True

        ourCityCounts = bot._map.players[bot.general.player].cityCount
        if bot.teammate_general is not None:
            ourCityCounts += bot._map.players[bot.teammate_general.player].cityCount

        if bot._map.is_2v2 and bot._map.remainingPlayers == 3 and bot.targetPlayerObj.cityCount <= ourCityCounts:
            mustContestEnemy = True

        shouldAllowNeutralCapture = BotCityOps.should_allow_neutral_city_capture(
            bot,
            genPlayer=player,
            forceNeutralCapture=forceNeutralCapture,
            targetCity=neutPath.tail.tile if neutPath is not None else None
        )

        contestMove = None
        contestGatherVal = 0
        contestGatherTurns = 100
        contestGatherNodes = None
        if not neutralOnly and includeContestOption and WinCondition.ContestEnemyCity in bot.win_condition_analyzer.viable_win_conditions and shouldAllowNeutralCapture:
            with bot.perf_timer.begin_move_event(f'Contest Offensive all-in move'):
                contestMove, contestGatherVal, contestGatherTurns, contestGatherNodes = BotCityOps.get_city_contestation_all_in_move(bot, defenseCriticalTileSet=negativeTiles)
            if contestMove is not None:
                return None, contestMove, None

        # Tests/test_FFA.py::FFATests.test_should_take_safe_cities_and_expand_twos_while_turtling:
        # neutral-only callers (TURTLE) must never fall through into an enemy-city attack when
        # their filtered neutral candidate set is empty or unsafe; absence of a legal neutral
        # plan is simply no city option, not permission to attack.
        if neutralOnly and (neutPath is None or not shouldAllowNeutralCapture):
            return None, None, None

        if neutralOnly:
            logbook.info(f"Targeting neutral city {str(neutPath.tail.tile)}")
            path = neutPath
            isNeutCity = True
        elif not mustContestEnemy and shouldAllowNeutralCapture:
            if neutPath and (preferNeutralCapture or bot.targetPlayer == -1 or path is None or neutPath.length < path.length / 4):
                logbook.info(f"Targeting neutral city {str(neutPath.tail.tile)}")
                path = neutPath
                isNeutCity = True

        if path is None:
            if bot.quick_kill_city_plan_option is not None:
                bot.info(f'NO ENEMY CITY FOUND but we already had a quick kill')
                return None, None, None
            logbook.info(f"xxxxxxxxx\n  xxxxx\n    NO ENEMY CITY FOUND or Neutral city prioritized??? mustContestEnemy {mustContestEnemy} shouldAllowNeutralCapture {shouldAllowNeutralCapture} forceNeutralCapture {forceNeutralCapture}\n  xxxxx\nxxxxxxxx")

            downOnCities = not bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer)
            if downOnCities:
                cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)

                cityHuntTurns = 10
                if cycleTurn < cityHuntTurns and not BotTargeting.are_more_teams_alive_than(bot, 2) and shouldAllowNeutralCapture:
                    with bot.perf_timer.begin_move_event('fog neut city hunt'):
                        revealPath, move = bot.hunt_for_fog_neutral_city(negativeTiles, maxTurns=cycleTurn % cityHuntTurns)
                    if move is not None or revealPath is not None:
                        bot.info('hunting fog neutral city')
                        return revealPath, move, revealPath

                if not bot.all_in_city_behind:
                    if cycleTurn < 5:
                        BotComms.send_teammate_communication(bot, "Going all in due to lack of cities, attacking end of cycle", bot.targetPlayerExpectedGeneralLocation)
                        bot.info(f'Going all in, down on cities and no city path found.')
                        bot.is_all_in_army_advantage = True
                        bot.is_all_in_losing = True
                        bot.all_in_city_behind = True
                        bot.expansion_plan = ExpansionPotential(0, 0, 0, None, [], 0.0, bot._map.turn)
                        bot.city_expand_plan = None
                        bot.enemy_expansion_plan = None

                        BotTimings.set_all_in_cycle_to_hit_with_current_timings(bot, 50, bufferTurnsEndOfCycle=5)
                        return None, None, None

            bot.all_in_city_behind = False

            return None, None, None

        if bot.all_in_city_behind and (WinCondition.WinOnEconomy in bot.win_condition_analyzer.viable_win_conditions or WinCondition.DefendEconomicLead in bot.win_condition_analyzer.viable_win_conditions or WinCondition.DefendContestedFriendlyCity in bot.win_condition_analyzer.viable_win_conditions):
            BotComms.send_teammate_communication(bot, "Ceasing all-in, hold", bot.locked_launch_point)
            bot.info("Ceasing all-in, hold")
            bot.all_in_city_behind = False
            bot.is_all_in_army_advantage = False
            bot.is_all_in_losing = False
            bot.all_in_army_advantage_counter = 0

        target = path.tail.tile
        if player.standingArmy + 5 <= target.army:
            return None, None, None

        enemyArmyNearDist = 3
        enemyArmyNear = BotCombatOps.sum_enemy_army_near_tile(bot, target, enemyArmyNearDist)
        captureNegs = negativeTiles
        BotCityOps._log_city_capture_negative_tile_state(bot, "capture_cities_before_enemy_near", target, captureNegs)
        if enemyArmyNear > 0:
            captureNegs = captureNegs.copy()
            tgPlayer = target.player
            if tgPlayer == -1:
                tgPlayer = bot.targetPlayer
            killNegs = BotCombatQueries.find_large_tiles_near(bot, [target], enemyArmyNearDist, forPlayer=tgPlayer, limit=30, minArmy=1)
            for t in killNegs:
                if t != target:
                    if t == bot.general or (bot.expansion_plan is not None and t in bot.expansion_plan.preferred_tiles):
                        logbook.info(
                            f"CITY_CAPTURE_NEG_ADD context=enemy_near target={target} tile={t} "
                            f"isGeneral={t == bot.general} isExpansionPreferred={bot.expansion_plan is not None and t in bot.expansion_plan.preferred_tiles}"
                        )
                    captureNegs.add(t)
        BotCityOps._log_city_capture_negative_tile_state(bot, "capture_cities_after_enemy_near", target, captureNegs)

        targetArmy = enemyArmyNear

        if not isNeutCity and not bot._map.is_player_on_team_with(bot.territories.territoryMap[target], bot.general.player):
            targetArmy = max(2, int(BotCombatOps.sum_enemy_army_near_tile(bot, target, 2) * 1.1))
        else:
            killSearchDist = 3
            if wasCityAllIn:
                targetArmy += 5

        targetArmyGather = target.army + targetArmy

        logbook.info(
            f"xxxxxxxxx\n    SEARCHED AND FOUND NEAREST NEUTRAL / ENEMY CITY {target.x},{target.y} dist {path.length}. Searching {targetArmy} army searchDist {killSearchDist}\nxxxxxxxx")
        if path.length > 1 and path.tail.tile.player == -1:
            path = path.get_subsegment(path.length - 1)
        if path.length > 2:
            path = path.get_subsegment(2, end=True)

        if target.player >= 0:
            path = None

        allowGather = False
        gatherDuration = desiredGatherTurns
        if desiredGatherTurns == -1:
            gatherDuration = 20
            if not target.isNeutral:
                gatherDuration = 20
            elif player.tileCount > 125:
                gatherDuration = 10

            if bot._map.is_walled_city_game:
                gatherDuration += 5
            if len(bot._map.tiles_by_index) > 400:
                gatherDuration += 5
            if len(bot._map.tiles_by_index) > 800:
                gatherDuration += 5
            if len(bot._map.tiles_by_index) > 1200:
                gatherDuration += 5
            if len(bot._map.tiles_by_index) > 1600:
                gatherDuration += 5
            if target.army > 50:
                gatherDuration += 5

        winningOnArmy = bot.opponent_tracker.winning_on_army()
        inGathSplit = bot.timings.in_gather_split(bot._map.turn) or bot.timings.in_quick_expand_split(bot._map.turn)
        evenOrUpOnCities = bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer)
        longSpawns = genDist > 22
        targetCityIsEn = target.player >= 0
        if (winningOnArmy
                or inGathSplit
                or not evenOrUpOnCities
                or longSpawns
                or targetCityIsEn):
            allowGather = True

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_far_away_neutral_when_no_other_options:
        # The reset below is for building a fresh current-turn candidate, but the previous turn's
        # commitment must survive as an input to that rebuild. Otherwise the consistency hysteresis
        # and committed-tile threat-negative handling are invisible exactly when the plan needs them.
        previousCityCapturePlanTiles = BotCityOps._get_previous_turn_city_capture_plan_tiles(bot)
        bot.city_capture_plan_tiles = set()
        capturePath, move, planOption = BotCityOps.plan_city_capture_with_plan_option(
            bot,
            target,
            path,
            allowGather=allowGather,
            targetKillArmy=targetArmy,
            targetGatherArmy=targetArmyGather,
            killSearchDist=killSearchDist,
            gatherMaxDuration=gatherDuration,
            gatherMinDuration=max(0, desiredGatherTurns - 5),
            negativeTiles=captureNegs,
            previousCityCapturePlanTiles=previousCityCapturePlanTiles)

        if capturePath is None and move is None:
            logbook.info(
                f"xxxxxxxxx\n  xxxxx\n    GATHERING TO CITY FAILED :( {target.x},{target.y} \n  xxxxx\nxxxxxxxx")
        elif target.player >= 0:
            BotComms.send_teammate_communication(bot, "Lets hold this city", target, cooldown=10)
        else:
            BotComms.send_teammate_communication(bot, "Planning to take a city.", target, cooldown=15)

        return capturePath, move, planOption

    @staticmethod
    def capture_cities_plan_option(
            bot: EklipZBot,
            negativeTiles: typing.Set[Tile],
            forceNeutralCapture: bool = False,
            includeContestOption: bool = True,
            ignoreContestSuppressionForNeutral: bool = False,
            preferNeutralCapture: bool = False,
            neutralCityFilter: typing.Callable[[Tile], bool] | None = None,
            neutralOnly: bool = False,
    ) -> TilePlanInterface | None:
        """Returns only the valued city-capture plan option from the city planner."""
        _, _, planOption = BotCityOps.capture_cities_with_plan_option(
            bot,
            negativeTiles,
            forceNeutralCapture=forceNeutralCapture,
            includeContestOption=includeContestOption,
            ignoreContestSuppressionForNeutral=ignoreContestSuppressionForNeutral,
            preferNeutralCapture=preferNeutralCapture,
            neutralCityFilter=neutralCityFilter,
            neutralOnly=neutralOnly,
        )
        if planOption is not None:
            bot.info(f'city capture option {planOption.econValue / max(planOption.length, 1):.2f} ({planOption.econValue:.1f}e/{planOption.length}t) {planOption}')
        return planOption

    @staticmethod
    def get_doomed_city_recapture_plan_option(
            bot: EklipZBot,
            threat: ThreatObj,
            negativeTiles: typing.Set[Tile],
    ) -> TilePlanInterface | None:
        """Builds the value-competing recapture plan for a city the incoming threat cannot
        be stopped from capturing. This deliberately uses the doomed-city gather shape, but
        returns a GatherCapturePlan for the expansion knapsack instead of letting defense
        seize the move by call-order priority."""
        targetCity = threat.path.tail.tile
        extraTurns = 6
        if threat.turns == 0:
            # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
            # the shrinking threat path otherwise shortens the gather horizon exactly when the
            # capture happens, excluding the trailing convoy that was started while the threat
            # was farther out. Keep enough horizon on the capture turn for that already-moving
            # convoy to remain in the same recapture evaluation.
            extraTurns = 8
        survivalThreshold = threat.threatValue + extraTurns // 2
        _, _, _, gatherNodes = BotDefense.get_gather_to_threat_path(
            bot,
            threat,
            requiredContribution=survivalThreshold,
            additionalNegatives=negativeTiles,
            addlTurns=extraTurns)
        if gatherNodes is None:
            return None

        unprunedGatherNodes = GatherTreeNode.clone_nodes(gatherNodes)
        hasConvoyInvestment = False
        for node in GatherTreeNode.iterate_tree_nodes(unprunedGatherNodes):
            if node.tile.player == bot.general.player and node.tile.army > 2 and node.tile.delta.fromTile is not None:
                hasConvoyInvestment = True
                break
        prunedTurns, prunedValue, prunedGatherNodes = Gather.prune_mst_to_army_with_values(
            gatherNodes,
            survivalThreshold + 1,
            bot.general.player,
            teams=MapBase.get_teams_array(bot._map),
            turn=bot._map.turn,
            additionalIncrement=1,
            additionalIncrementDelayTurns=0,
            skipCityIncrementTiles={targetCity},
            preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
            viewInfo=bot.viewInfo if bot.info_render_gather_values else None)
        if prunedValue < survivalThreshold:
            if threat.turns > 1 or not hasConvoyInvestment:
                logbook.info(
                    f'RECAPTURE_OPTION_REJECT city={targetCity} reason=insufficient_increment_adjusted_gather '
                    f'prunedValue={prunedValue} required={survivalThreshold} turns={prunedTurns}')
                return None
            # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
            # on the capture turn the increment-adjusted static prune can amputate the trailing
            # convoy that is already in motion even though that convoy is exactly what makes the
            # post-capture capture planner viable next turn. Keep the bounded unpruned gather for
            # this one-turn ownership-transition evaluation so the same army remains visible to
            # move selection instead of being orphaned by a model artifact.
            prunedGatherNodes = unprunedGatherNodes

        nodeLookup = {node.tile: node for node in GatherTreeNode.iterate_tree_nodes(prunedGatherNodes)}

        def recapture_convoy_value_func(curTile: Tile, currentPriorityObject):
            node = nodeLookup[curTile]
            # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
            # recapture gathers are a convoy, not independent leaf feeds. Once the deep tiles
            # have been pulled into the moving chain, the large trailing stack must move before
            # small forward crumbs or the chain orphans the army that made the plan viable.
            # Army first preserves the convoy; trunk distance then starts the deepest untaken
            # feeder when no convoy mass exists yet. This only orders leaves within the
            # already-pruned gather forest; it cannot change forest membership.
            return curTile.army, node.trunkDistance, 0 - curTile.x, 0 - curTile.y

        move = BotGatherOps.get_tree_move_default(bot, prunedGatherNodes, recapture_convoy_value_func)
        if move is None:
            return None

        gatherNegativeTiles = set(negativeTiles)
        gatherNegativeTiles.update(threat.path.tileSet)
        planOption = Gather.GatherCapturePlan.build_from_root_nodes(
            bot._map,
            prunedGatherNodes,
            gatherNegativeTiles,
            bot.general.player,
            onlyCalculateFriendlyArmy=False,
            captures={targetCity},
            cloneNodes=True)
        # Tests/test_Defense.py::DefenseTests.test_should_commit_to_dead_city_recapture_gather_with_city_increment:
        # doomed-city recaptures must be valued by the exact same city-capture evaluator as
        # ordinary city gathers so pre-capture recapture preparation competes in the expansion
        # knapsack instead of receiving a special defense-only priority.
        # Legacy GatherCapturePlan.value_func is leaf-move ordering only; economic valuation
        # is applied independently below by _apply_city_capture_plan_value.
        planOption.value_func = recapture_convoy_value_func
        BotCityOps._apply_city_capture_plan_value(bot, planOption, targetCity)
        bot.viewInfo.add_info_line(
            f'CITY_RECAP_PREEMPTIVE_OPTION city={targetCity} move={move} '
            f'value={prunedValue}/{survivalThreshold} turns={prunedTurns} econ={planOption.econValue:.1f}')
        return planOption

    @staticmethod
    def get_contested_city_recapture_plan_option(
            bot: EklipZBot,
            targetCity: Tile,
            negativeTiles: typing.Set[Tile],
    ) -> TilePlanInterface | None:
        """Builds the post-capture half of the same recapture evaluation through the ordinary
        enemy-city capture planner, whose result is already a value-competing city plan."""
        enemyArmyNear = BotCombatOps.sum_enemy_army_near_tile(bot, targetCity, 2)
        targetArmy = max(2, int(enemyArmyNear * 1.1))
        targetGatherArmy = targetCity.army + targetArmy
        _, move, planOption = BotCityOps.plan_city_capture_with_plan_option(
            bot,
            targetCity,
            None,
            allowGather=True,
            targetKillArmy=targetArmy,
            targetGatherArmy=targetGatherArmy,
            killSearchDist=5,
            gatherMaxDuration=9,
            gatherMinDuration=0,
            negativeTiles=negativeTiles)
        if planOption is not None:
            bot.viewInfo.add_info_line(
                f'CITY_RECAP_CONTESTED_OPTION city={targetCity} move={move} '
                f'econ={planOption.econValue:.1f} len={planOption.length}')
        return planOption

    @staticmethod
    def get_preemptive_city_recapture_plan_options(
            bot: EklipZBot,
            negativeTiles: typing.Set[Tile],
    ) -> typing.List[TilePlanInterface]:
        """Builds pre-capture recapture options only for cities main defense already judged DEAD.

        Tests/test_AllIn.py::AllInTests.test_should_not_reverse_committed_stealth_route_for_city_gather_defense:
        incoming city threats must not seed speculative preemptive defense merely because they exist.
        The main defense gather is the ownership verdict: only its DEAD CITY case is eligible here.
        """
        options: typing.List[TilePlanInterface] = []
        playerIndex = bot.general.player
        for targetCity, threat in bot.cities_for_preemptive_recapture.items():
            if threat.armyAnalysis is None:
                continue
            if not targetCity.isCity or targetCity.isGeneral:
                continue
            if not bot._map.is_tile_on_team_with(targetCity, playerIndex):
                continue
            option = BotCityOps.get_doomed_city_recapture_plan_option(bot, threat, negativeTiles)
            if option is not None:
                options.append(option)
        return options

    @staticmethod
    def get_recently_contested_city_recapture_plan_options(
            bot: EklipZBot,
            negativeTiles: typing.Set[Tile],
    ) -> typing.List[TilePlanInterface]:
        """Builds post-capture recapture options for cities the enemy recently took from us."""
        options: typing.List[TilePlanInterface] = []
        playerIndex = bot.general.player
        for city, history in bot.win_condition_analyzer.city_contestation_history.items():
            if len(history) == 0:
                continue
            if city.player < 0 or bot._map.is_tile_on_team_with(city, playerIndex):
                continue
            if not bot.win_condition_analyzer.was_city_recently_contested(city, capture_cutoff_ago_turns=25):
                continue
            if history[-1].player == playerIndex:
                continue
            everOurs = False
            for entry in history[:-1]:
                if entry.player == playerIndex:
                    everOurs = True
                    break
            if not everOurs:
                continue
            option = BotCityOps.get_contested_city_recapture_plan_option(bot, city, negativeTiles)
            if option is not None:
                options.append(option)

        return options

    @staticmethod
    def _is_executable_city_contest_plan(bot: EklipZBot, plan: TilePlanInterface) -> bool:
        """True when the plan's first move is still executable on the live board.

        WCA plans are generated once per analyze() and can go stale between
        analyzes on massive maps (the analyze itself is lag-throttled), so the
        recorded first step must be re-validated against current tile state
        before the plan may preempt the probe - a stale plan must lose to the
        next executable candidate or to normal probing rather than submit a
        dead move (6MUtL8Xax t421 continuation: the lag-throttled plan resubmitted
        12,8->13,8 after the stack had already moved and the sim rejected it).
        Tests/test_CityContestation.py::CityContestationTests.test_should_yield_probe_to_winning_all_in_city_contest
        """
        move = plan.get_first_move()
        return (move is not None
                and move.source.player == bot.general.player
                and move.source.army > 1
                and move.dest in move.source.movable
                and not move.dest.isNotPathable)

    @staticmethod
    def get_city_contestation_plan_option(bot: EklipZBot, *, city_only: bool = False, negative_tiles: set[Tile] | None = None) -> TilePlanInterface | None:
        """Best WCA-valued enemy-city contest plan, or None.

        Tests/test_CityContestation.py::CityContestationTests.test_should_not_capture_cities_while_probe_hunting_in_losing_all_in:
        city_only=True restricts candidates to real enemy cities (never the
        general tile, never neutrals) with no required delay and skips the
        legacy general all-in alternative - the winning-all-in probe priority
        only yields to a city contest plan that can start now. negative_tiles
        additionally rejects plans whose tileSet crosses those reserve tiles;
        the target city itself may be flagged without disqualifying the plan.
        city_only candidates must also pass _is_executable_city_contest_plan
        so a stale WCA plan cannot win ranking and submit a dead first move
        (test_should_yield_probe_to_winning_all_in_city_contest).
        """
        if WinCondition.ContestEnemyCity not in bot.win_condition_analyzer.viable_win_conditions:
            return None

        contestOptions = [
            plan
            for tile, plan in bot.win_condition_analyzer.contestable_city_offense_plans.items()
            if tile in bot.win_condition_analyzer.contestable_cities and plan is not None
            and (negative_tiles is None or plan.tileSet.isdisjoint(negative_tiles - {tile}))
            and (not city_only
                 or (tile.isCity and not tile.isGeneral and bot._map.is_tile_enemy(tile)
                     and plan.requiredDelay == 0
                     and BotCityOps._is_executable_city_contest_plan(bot, plan)))
        ]
        targetPlayerLocation = bot.win_condition_analyzer.target_player_location
        if not city_only and targetPlayerLocation is not None and targetPlayerLocation.isGeneral and targetPlayerLocation in bot.win_condition_analyzer.contestable_cities:
            allInPlan = bot.win_condition_analyzer.our_best_attack_plan
            if allInPlan is not None:
                allInPlan.gather_target = targetPlayerLocation
                if allInPlan.econValue <= 0.0:
                    allInPlan.econValue = bot.opponent_tracker.estimate_city_contest_econ_value(bot._map.player_index, bot.targetPlayer, allInPlan.gathered_army)
                contestOptions.append(allInPlan)

        bestPlan = max(contestOptions, key=lambda plan: plan.econValue / max(plan.length, 1), default=None)
        if bestPlan is not None:
            bot.info(f'contest city option {bestPlan.econValue / max(bestPlan.length, 1):.2f} ({bestPlan.econValue:.1f}e/{bestPlan.length}t) {bestPlan}')
        return bestPlan

    @staticmethod
    def _apply_city_capture_plan_value(
            bot: EklipZBot,
            planOption: TilePlanInterface,
            targetCity: Tile,
    ):
        remainingTurnsInCycle = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        # where the fuck was I getting these numbers?
        # cityValue = int(((remainingTurnsInCycle - (planOption.length * 1.5)) // 2) * 1.5) + 6

        # the actual, raw value the city will provide us this round.
        cityArmyEconThisRound = max(0, remainingTurnsInCycle - planOption.length) // 2

        # if we dont take the city this round, we will lose more for the extra turns next round, and we can safely assume it will take no less turns to capture next round than this round:
        probUnusedStandingArmy = bot.player.standingArmy - sum(t.army - 1 for t in bot.largePlayerTiles[0:2])
        probStandingArmyNextRound = probUnusedStandingArmy + bot.player.tileCount + (bot.player.cityCount * remainingTurnsInCycle) // 2
        timeToCity = 45 * bot.player.tileCount / probStandingArmyNextRound
        cityArmyEconLossByDelayingAfterStartOfNextRound = max(6, timeToCity) // 2

        cityValue = cityArmyEconThisRound + cityArmyEconLossByDelayingAfterStartOfNextRound

        baseCityBonus = 6
        # having cities gives us more moves, lets say its worth around 6 tiles at least in extra econ value.
        cityCatchupBonus = 0
        if not bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer):
            cityCatchupBonus = max(0, remainingTurnsInCycle - planOption.length) // 2

        # problem here is that taking enemy land looks too good, without taking into account that the enemy will recapture a lot of the land grab we make.
        # If we don't see that we can fill the rest of the round after taking the city
        # (EG because the army we were gathering to the city blocks a choke that other attacks would have moved through)
        # then we just see the city as preventing us from like 45 econ capping enemy tiles the rest of the round. How do we account for that without over-boosting end of round value?

        cityValue += baseCityBonus
        cityValue += cityCatchupBonus

        bot.info(f'ntE {cityValue:.1f}e (round {cityArmyEconThisRound}e + next {cityArmyEconLossByDelayingAfterStartOfNextRound}e (unused {probUnusedStandingArmy}a > next {probStandingArmyNextRound}a > ttCity {timeToCity}) + catchup {cityCatchupBonus} + base {baseCityBonus}')

        if targetCity.player != -1:
            cityValue += 2
            cityValue *= 2

        bonusCapturePointMatrix = BM.BotExpansionOps.BotExpansionOps.get_expansion_weight_matrix(bot)
        pathCaptureValue = 0.0
        friendlyPlayers = bot._map.get_teammates(bot.general.player)
        for tile in planOption.tileList:
            if tile == targetCity:
                continue
            if tile.player not in friendlyPlayers:
                pathCaptureValue += bonusCapturePointMatrix.raw[tile.tile_index]

        planOption.econValue = max(0.0, float(cityValue) + pathCaptureValue)
        planOption.gather_target = targetCity

    @staticmethod
    def _neutral_city_gather_leaf_order(searchingPlayer: int, valueFunc: TreeMoveValueFunc) -> TreeMoveValueFunc:
        """Keep our general producing while other leaves of the city gather can move.

        Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
        Deepest leaves move first. The long convoy chain is the capture's critical path, and the
        plan is rebuilt from scratch every turn: if shallow city-adjacent chip branches fire before
        the convoy drains, the chip damage lowers the remaining army requirement and the next turn's
        prune cuts the convoy's outer (backwards) tiles as phantom excess - so chips-first ordering
        actively destroys the convoy's membership. Neutral cities do not regrow, so chip timing has
        no army value of its own; ordering the deep chain first is strictly safer. Depth-first also
        keeps the same branch winning turn after turn as it drains inward, which makes execution
        order stable instead of bouncing between branches."""
        def value(tile: Tile, parent: tuple[bool, int, int, tuple | None] | None) -> tuple[bool, int, int, tuple | None]:
            depth = 0
            innerParent = None
            if parent is not None:
                (_, _, depth, innerParent) = parent
            isOurGeneral = tile.isGeneral and tile.player == searchingPlayer
            return not isOurGeneral, tile.army, depth + 1, valueFunc(tile, innerParent)

        return value

    @staticmethod
    def should_proactively_take_cities(bot: EklipZBot):
        dist = BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation)
        if bot.targetPlayer != -1:
            if len(bot.targetPlayerObj.tiles) == 0 and bot._map.is_walled_city_game and dist > 20:
                return True

        if bot.defend_economy:
            bot.info("No proactive cities because defending economy :)")
            return False

        cityLeadWeight = 0
        dist = BotPathingUtils.distance_from_general(bot, bot.targetPlayerExpectedGeneralLocation)
        if bot.targetPlayer != -1:
            opp = bot._map.players[bot.targetPlayer]
            me = bot._map.players[bot.general.player]
            cityLeadWeight = (me.cityCount - opp.cityCount) * 50

        knowsWhereEnemyGenIs = bot.targetPlayer != -1 and bot._map.generals[bot.targetPlayer] is not None
        if knowsWhereEnemyGenIs and dist < 18:
            bot.info("Not proactively taking neutral cities because we know enemy general location and map distance isn't incredibly short")
            return False

        player = bot._map.players[bot.general.player]
        targetPlayer = None
        if bot.targetPlayer != -1:
            targetPlayer = bot._map.players[bot.targetPlayer]
        safeOnStandingArmy = targetPlayer is None or player.standingArmy > targetPlayer.standingArmy * 0.9
        if (safeOnStandingArmy and ((player.standingArmy > cityLeadWeight and (bot.target_player_gather_path is None or dist > 24))
                                    or (player.standingArmy > 30 + cityLeadWeight and (bot.target_player_gather_path is None or dist > 22))
                                    or (player.standingArmy > 40 + cityLeadWeight and (bot.target_player_gather_path is None or dist > 20))
                                    or (player.standingArmy > 60 + cityLeadWeight and (bot.target_player_gather_path is None or dist > 18))
                                    or (player.standingArmy > 70 + cityLeadWeight and (bot.target_player_gather_path is None or dist > 16))
                                    or (player.standingArmy > 85 + cityLeadWeight))):
            bot.info(f"Proactively taking cities! dist {dist}, safe {safeOnStandingArmy}, player.standingArmy {player.standingArmy}, cityLeadWeight {cityLeadWeight}")
            return True
        bot.info(f"No proactive cities :(     dist {dist}, safe {safeOnStandingArmy}, player.standingArmy {player.standingArmy}, cityLeadWeight {cityLeadWeight}")
        return False

    @staticmethod
    def find_neutral_city_path(
            bot: EklipZBot,
            ignoreContestSuppression: bool = False,
            neutralCityFilter: typing.Callable[[Tile], bool] | None = None) -> Path | None:
        """Finds the best neutral city approach, rejecting filtered candidates before scoring/pathing."""
        is1v1 = bot._map.remainingPlayers == 2 or bot._map.is_2v2
        wayAheadOnEcon = bot.opponent_tracker.winning_on_economy(byRatio=1.15, cityValue=40, offset=-5)
        isNotLateGame = bot._map.turn < 500 and bot.player.standingArmy < 220

        isWalledNoAggression = bot._map.is_walled_city_game and (bot.targetPlayer == -1 or bot._map.players[bot.targetPlayer].aggression_factor == 0.0)

        if not isWalledNoAggression:
            if isNotLateGame and is1v1 and (wayAheadOnEcon or not ignoreContestSuppression and SearchUtils.any_where(bot.win_condition_analyzer.contestable_cities, lambda t: t.player != bot.player.index)):
                return None

            if BotStateQueries.is_still_ffa_and_non_dominant(bot) and bot.targetPlayer != -1 and bot.targetPlayerObj.aggression_factor > 30:
                return None

            if bot.defend_economy and (bot.targetPlayer == -1 or bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer)):
                return None

        relevanceCutoff = 0.15 * (16 / max(1, bot.board_analysis.inter_general_distance))
        distRatioThreshNormal = 0.95
        distRatioThreshEnVisionFewCities = 0.35
        distRatioThreshEnVisionLotsOfCities = 0.6
        if bot.opponent_tracker.winning_on_army(offset=-40):
            distRatioThreshEnVisionFewCities = 0.55
            distRatioThreshEnVisionLotsOfCities = 0.8
            relevanceCutoff = 0.10 * (15 / max(1, bot.board_analysis.inter_general_distance))

        logbook.info(
            f'looking for neut city with thresholds relevanceCutoff {relevanceCutoff:.2f}, distRatioThreshNormal {distRatioThreshNormal:.2f}, distRatioThreshEnVisionFewCities {distRatioThreshEnVisionFewCities:.2f}, distRatioThreshEnVisionLotsOfCities {distRatioThreshEnVisionLotsOfCities:.2f}')
        citiesByDist = [c for c in sorted(bot.cityAnalyzer.city_scores.keys(), key=lambda c2: (10 + bot.board_analysis.intergeneral_analysis.aMap.raw[c2.tile_index]) * max(1, c2.army + bot.cityAnalyzer.reachability_costs_matrix.raw[c2.tile_index]))]

        baseLimit = 8
        territoryDistCutoff = max(2, bot.shortest_path_to_target_player.length // 6)

        path: Path | None = None
        targetCity = None
        maxScore = None
        maxScoreNeutVal = -100000.0
        obstacleDict = {}
        toCheck = citiesByDist[:baseLimit]
        i = 0
        toCheckIncluded = set(toCheck)
        while i < len(toCheck):
            city = toCheck[i]
            # Tests/test_FFA.py::FFATests.test_should_take_safe_cities_and_expand_twos_while_turtling:
            # mode-specific legality constraints (TURTLE enemy-vision safety) are applied before
            # pathing/scoring so the same picker can choose the next legal neutral city in one pass.
            if neutralCityFilter is not None and not neutralCityFilter(city):
                i += 1
                continue
            score = bot.cityAnalyzer.city_scores.get(city, None)
            scoreVal = 0.0
            tryPath = False
            if score is None:
                bot.info(f'WHOAH, obstacle {city} had no city score...')
                tryPath = True
                scoreVal = max(10, city.army) / obstacleDict.get(city, 1)
                BotRendering.mark_tile(bot, city, alpha=150)
            else:
                enemyVision = [tile for tile in filter(lambda t: bot._map.is_tile_enemy(t), city.adjacents)]
                cityDistanceRatioThresh = distRatioThreshNormal
                if len(enemyVision) > 0:
                    if bot.player.cityCount < 4:
                        cityDistanceRatioThresh = distRatioThreshEnVisionFewCities
                    else:
                        cityDistanceRatioThresh = distRatioThreshEnVisionLotsOfCities

                # Tests/test_CityGather.py::CityGatherTests.test_should_not_take_neutral_city_in_middle_of_enemy_land:
                # the winning_on_army relaxation above can lift the enemy-vision distance-ratio
                # threshold to 0.8, which would accept a neutral city deep in enemy territory
                # that the enemy can simply retake. When the enemy's territory reaches the city
                # at least as closely as ours and they hold the local mobility/vision edge,
                # cap the threshold so unholdable enemy-land cities stay rejected.
                enTerrDist = bot.territories.territoryDistances[bot.targetPlayer][city]
                frTerrDist = bot.territories.territoryDistances[bot.general.player][city]
                friendlyVisionCount = sum(1 for t in city.adjacents if bot._map.is_tile_friendly(t))
                enemyMovableCount = sum(1 for t in city.movable if bot._map.is_tile_enemy(t))
                friendlyMovableCount = sum(1 for t in city.movable if bot._map.is_tile_friendly(t))
                if len(enemyVision) > 0 and (
                        enTerrDist < frTerrDist
                        or (enTerrDist <= frTerrDist and (enemyMovableCount > friendlyMovableCount or len(enemyVision) > friendlyVisionCount))):
                    cityDistanceRatioThresh = min(cityDistanceRatioThresh, 0.55)

                inSafePocket = bot.territories.territoryDistances[bot.targetPlayer][city] > territoryDistCutoff
                inSafePocket = inSafePocket and not SearchUtils.any_where(city.adjacents, lambda a: a in bot.armyTracker.tiles_ever_owned_by_player[bot.targetPlayer])
                inSafePocket = inSafePocket or bot.territories.territoryDistances[bot.targetPlayer][city] > bot.shortest_path_to_target_player.length // 4
                if len(enemyVision) > 0:
                    # Tests/test_CityAnalyzer.py::test_should_not_take_contested_neutral_city_on_enemy_frontline -
                    # 'safe pocket' reasoning assumes the enemy needs nearby territory to contest the
                    # city. Adjacent enemy vision refutes that directly; loop exploitability alone
                    # must not veto genuinely unobserved backfield cities.
                    inSafePocket = False

                bonus = 4 + obstacleDict.get(city, 0)
                baseScore = score.get_weighted_neutral_value()
                scoreVal = baseScore * bonus

                tryPath = (
                        (maxScoreNeutVal < scoreVal)
                        and (score.general_distances_ratio < cityDistanceRatioThresh or inSafePocket)
                        and (score.city_relevance_score > relevanceCutoff)
                        or city in obstacleDict
                )
                if tryPath:
                    BotRendering.mark_tile(bot, city, alpha=50)
                    bot.info(f'Trying city {city}, bonus {bonus}, score {baseScore:.1f} (*bonus {scoreVal:.1f})')
                else:
                    # Live game 0ES5f2iai t280-427 logged 'No neutral city found...' ~150 turns in a row with visible neutral cities nearby and no way to tell which gate rejected them.
                    logbook.info(
                        f'NEUT_CITY_REJECT {city} scoreVal {scoreVal:.2f} vs best {maxScoreNeutVal:.2f}, '
                        f'distRatio {score.general_distances_ratio:.2f} vs thresh {cityDistanceRatioThresh:.2f}, inSafePocket {inSafePocket}, '
                        f'relevance {score.city_relevance_score:.3f} vs cutoff {relevanceCutoff:.3f}')
            if tryPath:
                path = BotPathingUtils.get_path_to_targets(
                    bot,
                    [t for t in city.movable if not t.isObstacle],
                    maxDepth=BotPathingUtils.distance_from_general(bot, city) + 5,
                    skipNeutralCities=False,
                    preferNeutral=False,
                    preferEnemy=False,
                    avoidEnemyVision=True,
                    avoidUsingExpandables=False,
                )
                if path is not None:
                    maxScore = score
                    targetCity = city
                    maxScoreNeutVal = scoreVal
                else:
                    for tile, hits in obstacleDict.items():
                        if hits > 0 and len(toCheck) < baseLimit + 4 and tile not in toCheckIncluded:
                            toCheck.append(tile)
                            toCheckIncluded.add(tile)
            i += 1

        if targetCity is not None:
            logbook.info(
                f"Found a neutral city, closest to me and furthest from enemy. Chose city {str(targetCity)} with rating {maxScoreNeutVal}")

            if path is not None:
                path.add_next(targetCity)
            logbook.info(f"    path {str(path)}")
        else:
            logbook.info(f"{bot.get_elapsed()} No neutral city found...")

        return path

    @staticmethod
    def _check_should_wait_city_capture(bot: EklipZBot) -> typing.Tuple[Path | None, bool]:
        generalArmy = bot.general.army
        for city, score in sorted(bot.cityAnalyzer.city_scores.items(), key=lambda tup: BotPathingUtils.distance_from_general(bot, tup[0]))[:10]:
            qk = SearchUtils.dest_breadth_first_target(bot._map, [city], preferCapture=True, noNeutralCities=False)
            if qk:
                return qk, False
            if city.army + BotPathingUtils.distance_from_general(bot, city) < generalArmy + 30 - bot._map.turn:
                return None, True

        return None, False

    @staticmethod
    def did_player_just_take_fog_city(bot: EklipZBot, player: int) -> bool:
        playerObj = bot._map.players[player]
        if playerObj.unexplainedTileDelta == 0:
            return False
        unexplainedScoreDelta = bot.opponent_tracker.get_team_annihilated_fog_by_player(player)
        if unexplainedScoreDelta < 3:
            return False
        if playerObj.cityGainedTurn == bot._map.turn:
            return True

        return False

    @staticmethod
    def get_enemy_cities_by_priority(bot: EklipZBot, cutoffDistanceRatio=100.0) -> typing.List:
        prioTiles = []
        if bot.dangerAnalyzer.fastestThreat is not None:
            if bot.dangerAnalyzer.fastestThreat.path.start.tile.isCity:
                prioTiles.append(bot.dangerAnalyzer.fastestThreat.path.start.tile)

        if bot.dangerAnalyzer.fastestPotentialThreat is not None and bot.dangerAnalyzer.fastestPotentialThreat.path.start.tile not in prioTiles:
            if bot.dangerAnalyzer.fastestPotentialThreat.path.start.tile.isCity:
                prioTiles.append(bot.dangerAnalyzer.fastestPotentialThreat.path.start.tile)

        if bot.dangerAnalyzer.fastestAllyThreat is not None and bot.dangerAnalyzer.fastestAllyThreat.path.start.tile not in prioTiles:
            if bot.dangerAnalyzer.fastestAllyThreat.path.start.tile.isCity:
                prioTiles.append(bot.dangerAnalyzer.fastestAllyThreat.path.start.tile)

        if bot.dangerAnalyzer.fastestCityThreat is not None and bot.dangerAnalyzer.fastestCityThreat.path.start.tile not in prioTiles:
            if bot.dangerAnalyzer.fastestCityThreat.path.start.tile.isCity:
                prioTiles.append(bot.dangerAnalyzer.fastestCityThreat.path.start.tile)

        tiles = [s for s, score in bot.cityAnalyzer.get_sorted_enemy_scores() if s not in prioTiles and score.general_distances_ratio < cutoffDistanceRatio]

        prioTiles.extend(tiles)

        # Tests/test_FFA.py::test_should_not_attack_unprovoked_enemies_in_early_ffa: enemy-city
        # kill/contest plans are attacks and may only target cities of players we may attack.
        ffaUnattackablePlayers = BotStateQueries.get_ffa_unattackable_players(bot)
        if ffaUnattackablePlayers is not None:
            # Tests/test_CityContestation.py::CityContestationTests.test_should_capture_and_contest_city_3_17_when_winning:
            # pacifism governs pre-emptive aggression, not dominance of a neighbor. A city we can
            # quick-kill - adjacent friendly army already exceeds city army + 1 + predicted reserve -
            # is a necessary economic capture we can hold, not aggression, so it is exempt from the
            # unattackable-player filter. Non-quick-killable cities of unattackable players remain
            # filtered exactly as before.
            prioTiles = [
                t for t in prioTiles
                if t.player not in ffaUnattackablePlayers
                or BotCityOps._is_quick_kill_capturable_city(bot, t)]

        return prioTiles

    @staticmethod
    def _is_quick_kill_capturable_city(bot: EklipZBot, enemyCity: Tile) -> bool:
        """True when a friendly tile adjacent to the enemy city can capture it in one move.

        Mirrors the arithmetic capture check in get_quick_kill_on_enemy_cities_plan_option
        (army strictly greater than city army + 1 + predicted reserve), without the
        safe-approach/defense-critical constraints the actual firing decision applies.
        """
        predictedReserve = get_predicted_city_army_reserve(enemyCity)
        for movable in enemyCity.movableNoObstacles:
            if movable.player == bot.general.player and movable.army > enemyCity.army + 1 + predictedReserve:
                return True
        return False

    @staticmethod
    def _get_friendly_one_tiles(bot: EklipZBot) -> set[Tile]:
        """All team tiles holding at most 1 army.

        Used as skipTiles for undiscovered predicted-city kill searches so
        the search can never route backwards over worthless friendly 1s.

        @param bot: The bot.
        @return: Set of team tiles with army <= 1.
        """
        return {t for p in bot._map.get_teammates(bot.general.player) for t in bot._map.players[p].tiles if t.army <= 1}

    @staticmethod
    def _path_crosses_weak_friendly_tiles(bot: EklipZBot, path: Path) -> bool:
        """True when the path interior crosses any team tile holding less than 3 army.

        @param bot: The bot.
        @param path: Path to inspect (start and target tiles excluded).
        @return: True if any intermediate tile is a weak friendly tile.
        """
        for t in path.tileList[1:-1]:
            if bot._map.is_tile_on_team_with(t, bot.general.player) and t.army < 3:
                return True
        return False

    @staticmethod
    def _is_massive_city_hold(bot: EklipZBot, enemyCity: Tile, killPath: Path, bestDef: Path | None) -> bool:
        """True when the kill path army massively exceeds the worst-case defense.

        Worst-case defense is the max of the enemy's best defense path value
        and the opponent tracker's approximate fog army risk over the kill
        duration. A massive hold keeps its original route unconditionally.

        @param bot: The bot.
        @param enemyCity: The city being killed.
        @param killPath: The kill path.
        @param bestDef: The enemy's best defense path, or None.
        @return: True when the kill is a guaranteed massive hold.
        """
        bestDefVal = bestDef.value if bestDef is not None else 0
        fogRisk = bot.opponent_tracker.get_approximate_fog_army_risk(enemyCity.player, cityLimit=None, inTurns=killPath.length) if enemyCity.player >= 0 else 0
        worstCaseDefense = max(bestDefVal, fogRisk)
        return killPath.value >= worstCaseDefense + 15 and killPath.value >= worstCaseDefense * 1.5

    @staticmethod
    def _try_reroute_city_kill_for_captures(bot: EklipZBot, enemyCity: Tile, killPath: Path, bestDef: Path | None, negativeTiles: typing.Set[Tile] | None, additionalIncrement: float) -> Path:
        """Reroute a city kill path over enemy captures instead of weak friendly tiles.

        Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
        When the kill path walks backwards over friendly 1/2 tiles, re-search
        from the same source tile with preferCapture=True. The reroute is
        only accepted when it is no longer than the original, still beats the
        enemy's best defense, and strictly improves the capture profile
        (fewer weak friendly tiles crossed or more non-friendly tiles
        captured). Massive holds and paths that do not cross weak friendly
        tiles are returned unchanged.

        @param bot: The bot.
        @param enemyCity: The city being killed.
        @param killPath: The original kill path.
        @param bestDef: The enemy's best defense path against the kill, or None.
        @param negativeTiles: Negative tiles for the re-search.
        @param additionalIncrement: Increment matching the original search.
        @return: The rerouted path, or the original kill path.
        """
        if not BotCityOps._path_crosses_weak_friendly_tiles(bot, killPath):
            return killPath
        if BotCityOps._is_massive_city_hold(bot, enemyCity, killPath, bestDef):
            return killPath
        minRequiredArmy = max(1.5, float(bestDef.value + 1)) if bestDef is not None else 1.5
        rerouted = SearchUtils.dest_breadth_first_target(
            bot._map,
            [enemyCity],
            targetArmy=minRequiredArmy,
            maxTime=0.05,
            maxDepth=killPath.length,
            negativeTiles=negativeTiles,
            preferCapture=True,
            searchingPlayer=bot.general.player,
            dontEvacCities=False,
            additionalIncrement=additionalIncrement,
            noLog=True,
            sourceTiles={killPath.start.tile})
        if rerouted is None or rerouted.length > killPath.length:
            return killPath
        reroutedBestDef = BotDefense.get_best_defense(bot, enemyCity, rerouted.length - 1, rerouted.tileList)
        if reroutedBestDef is not None and reroutedBestDef.value > rerouted.value:
            return killPath

        def count_weak_friendly(p: Path) -> int:
            return sum(1 for t in p.tileList[1:-1] if bot._map.is_tile_on_team_with(t, bot.general.player) and t.army < 3)

        def count_non_friendly(p: Path) -> int:
            return sum(1 for t in p.tileList[1:-1] if not bot._map.is_tile_on_team_with(t, bot.general.player))

        reroutedWeak = count_weak_friendly(rerouted)
        origWeak = count_weak_friendly(killPath)
        reroutedCaps = count_non_friendly(rerouted)
        origCaps = count_non_friendly(killPath)
        if reroutedWeak < origWeak or (reroutedWeak == origWeak and reroutedCaps > origCaps):
            return rerouted
        return killPath

    @staticmethod
    def get_quick_kill_on_enemy_cities(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Path | None:
        planOption = BotCityOps.get_quick_kill_on_enemy_cities_plan_option(bot, defenseCriticalTileSet)
        if isinstance(planOption, Path):
            return planOption
        return None

    @staticmethod
    def get_quick_kill_on_enemy_cities_plan_option(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> TilePlanInterface | None:
        # Force recompile
        foundCap: TilePlanInterface | None = None
        enemyCitiesOrderedByPriority = BotCityOps.get_enemy_cities_by_priority(bot)
        for enemyCity in enemyCitiesOrderedByPriority:
            enMovedNear = False
            cap = None
            # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
            # A one-move kill on a speculative fog-predicted city requires the
            # source tile to be a safe approach and the stack to exceed
            # city army + 1 + reserve.
            predictedReserve = get_predicted_city_army_reserve(enemyCity)
            safeApproaches = get_safe_predicted_city_approaches(bot._map, enemyCity) if predictedReserve > 0 else set()
            for movable in enemyCity.movableNoObstacles:
                # Tests/test_CityContestation.py::CityContestationTests.test_should_capture_and_contest_city_3_17_when_winning:
                # the enemy-moved-near veto exists to abort quick kills the enemy is actively
                # reinforcing, but a tile holding at most 1 army cannot reinforce the city or
                # retake it after capture; on a live front the owner shuffles 1-army stubs
                # adjacent to their city every single turn, which otherwise permanently vetoes
                # a trivially holdable capture.
                if movable.player == enemyCity.player and movable.army > 1 and movable.lastMovedTurn > bot._map.turn - 2 and movable.delta.toTile != enemyCity:
                    enMovedNear = True
                    break
                if movable.player == bot.general.player and movable.army > enemyCity.army + 1 + predictedReserve and movable not in defenseCriticalTileSet and (cap is None or cap.start.tile.army > movable.army):
                    if predictedReserve > 0 and movable not in safeApproaches:
                        continue
                    cap = Path()
                    cap.add_next(movable)
                    cap.add_next(enemyCity)

            if not enMovedNear and cap and (foundCap is None or foundCap.start.tile.army > cap.start.tile.army):
                foundCap = cap

        if foundCap:
            bot.info(f'returning 1-move-city-kill {foundCap}')
            BotCityOps._apply_city_capture_plan_value(bot, foundCap, foundCap.tail.tile)
            return foundCap

        if bot.opponent_tracker.winning_on_economy(byRatio=1.5, cityValue=50):
            return None

        negCutoff = 0 - bot.player.standingArmy // 40
        highValueNegs = [t for t in bot.cityAnalyzer.large_neutral_negatives if t.army < negCutoff]
        if len(highValueNegs) > 0:
            killPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                highValueNegs,
                1,
                0.1,
                25,
                negativeTiles=None,
                preferCapture=True,
                searchingPlayer=bot.general.player,
                dontEvacCities=False,
                additionalIncrement=0,
                noLog=True
            )
            if killPath is not None:
                bot.info(f'returning bulk free-army {killPath}')
                BotCityOps._apply_city_capture_plan_value(bot, killPath, killPath.tail.tile)
                return killPath
        possibleNeutralCities = []
        possibleNeutralCities.extend(
            c for c in bot.cityAnalyzer.city_scores.keys()
            if not c.visible
                and not bot.territories.is_tile_in_enemy_territory(c)
                and (
                        (c.army < 4 and bot.territories.territoryDistances[bot.targetPlayer].raw[c.tile_index] > 3)
                        or (c.army < 20 and bot.territories.territoryDistances[bot.targetPlayer].raw[c.tile_index] > 9)
                        or (bot._map.is_walled_city_game and not bot.armyTracker.seen_player_lookup[bot.targetPlayer])
                ))

        if len(possibleNeutralCities) > 0:
            killPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                possibleNeutralCities,
                1,
                0.1,
                8,
                negativeTiles=None,
                preferCapture=True,
                searchingPlayer=bot.general.player,
                dontEvacCities=False,
                additionalIncrement=0,
                noLog=True
            )
            if killPath is not None:
                bot.info(f'returning bulk neut low cost city kill {killPath}')
                BotCityOps._apply_city_capture_plan_value(bot, killPath, killPath.tail.tile)
                return killPath

        tileCountRatio = bot._map.players[bot.general.player].tileCount ** 0.30
        cityDepthCutoffEnTerritory = max(5, int(tileCountRatio))

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
        # Bulk single-quick searches share one low army target across all
        # cities; speculative fog-predicted cities need their own reserve and
        # safe-approach handling, so they are handled only by the per-city
        # branch below.
        # Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
        # Undiscovered predicted cities are excluded from the bulk search
        # entirely so they always get the per-city Requirement A handling
        # (friendly-1 skip tiles, no preferCapture=False fallback).
        bulkQuickKillTargets = [c for c in enemyCitiesOrderedByPriority if not is_undiscovered_predicted_city(c)]

        singleQuickAddlInc = 0.0
        singleQuick = SearchUtils.dest_breadth_first_target(
                bot._map,
                bulkQuickKillTargets,
                1.0,
                0.1,
                4,
                negativeTiles=None,
                preferCapture=True,
                searchingPlayer=bot.general.player,
                dontEvacCities=False,
                additionalIncrement=0,
                noLog=True
            )
        if not singleQuick:
            singleQuick = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    bulkQuickKillTargets,
                    1.0,
                    0.1,
                    4,
                    negativeTiles=None,
                    preferCapture=False,
                    searchingPlayer=bot.general.player,
                    dontEvacCities=False,
                    additionalIncrement=0,
                    noLog=True
                )
        if not singleQuick:
            singleQuickAddlInc = 0.5
            singleQuick = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    bulkQuickKillTargets,
                    1.5,
                    0.1,
                    7,
                    negativeTiles=None,
                    preferCapture=True,
                    searchingPlayer=bot.general.player,
                    dontEvacCities=False,
                    additionalIncrement=0.5,
                    noLog=True
                )

        if singleQuick:
            bestDef = BotDefense.get_best_defense(bot, singleQuick.tail.tile, singleQuick.length - 1, list())
            if bestDef is not None and bestDef.value > singleQuick.value:
                bot.viewInfo.color_path(PathColorer(
                    bestDef,
                    175, 30, 0, alpha=150, alphaDecreaseRate=3
                ))
                bot.viewInfo.color_path(PathColorer(
                    singleQuick,
                    0, 175, 0, alpha=150, alphaDecreaseRate=3
                ))
                logbook.info(f'bypassed singleQuick because best defense was easier for opp. {singleQuick.value} vs {bestDef.value}')
            else:
                singleQuick = BotCityOps._try_reroute_city_kill_for_captures(bot, singleQuick.tail.tile, singleQuick, bestDef, negativeTiles=None, additionalIncrement=singleQuickAddlInc)
                bot.info(f'Quick kill, single quick EN {singleQuick}')
                BotCityOps._apply_city_capture_plan_value(bot, singleQuick, singleQuick.tail.tile)
                return singleQuick

        shortestKill = None

        for enemyCity in enemyCitiesOrderedByPriority[:8]:
            negTilesToUse = defenseCriticalTileSet.copy()

            if enemyCity in defenseCriticalTileSet:
                negTilesToUse = set()

            cityDepthSearch = cityDepthCutoffEnTerritory
            if bot.territories.is_tile_in_friendly_territory(enemyCity):
                cityDepthSearch = cityDepthCutoffEnTerritory + 5
            elif not bot.territories.is_tile_in_enemy_territory(enemyCity):
                cityDepthSearch = cityDepthCutoffEnTerritory + 2

            if not bot._map.is_player_on_team_with(enemyCity.player, bot.targetPlayer):
                cityDepthSearch -= 1

            if bot.dangerAnalyzer.fastestThreat is not None and enemyCity in bot.dangerAnalyzer.fastestThreat.path.tileSet:
                logbook.info(
                    f'bypassing base negativeTiles for city quick kill on {str(enemyCity)} due to it being part of threat path; '
                    f'clearedBaseNegTiles={[str(t) for t in negTilesToUse]} adjacentEnemyNegTilesWillStillApply=True'
                )
                negTilesToUse = set()
                cityDepthSearch -= 1

            if bot.dangerAnalyzer.fastestPotentialThreat is not None and enemyCity in bot.dangerAnalyzer.fastestPotentialThreat.path.tileSet:
                logbook.info(
                    f'bypassing base negativeTiles for city quick kill on {str(enemyCity)} due to it being part of POTENTIAL threat path; '
                    f'clearedBaseNegTiles={[str(t) for t in negTilesToUse]} adjacentEnemyNegTilesWillStillApply=True'
                )
                negTilesToUse = set()

            # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
            # Speculative fog-predicted cities require the reserve-adjusted
            # target army and may only be approached through safe approaches;
            # unsafe approach neighbors are unioned into the negatives AFTER
            # the defense overrides above so those overrides cannot erase the
            # safety exclusion.
            predictedReserve = get_predicted_city_army_reserve(enemyCity)
            if predictedReserve > 0:
                safeApproaches = get_safe_predicted_city_approaches(bot._map, enemyCity)
                if len(safeApproaches) == 0:
                    logbook.info(
                        f'QUICK_KILL_CITY_REJECT city={enemyCity} reason=no_safe_approaches '
                        f'reserve={predictedReserve} turn={bot._map.turn}')
                    continue
                unsafeApproachNegs = {
                    t for t in enemyCity.movable
                    if not t.isObstacle and not t.isNotPathable
                } - safeApproaches
                negTilesToUse.update(unsafeApproachNegs)

            logbook.info(
                f"{bot.get_elapsed()} searching for depth {cityDepthSearch} dest bfs kill on city {enemyCity.x},{enemyCity.y}")
            bot.viewInfo.add_targeted_tile(enemyCity, TargetStyle.RED)
            (armyToSearch, enNegs) = BotStateQueries.get_target_army_inc_adjacent_enemy_and_tiles(bot, enemyCity)
            armyToSearch += 1.0
            effectiveArmyToSearch = armyToSearch + predictedReserve
            # Each search keeps its original army requirement plus the
            # speculative-city reserve (known cities: predictedReserve == 0,
            # so their thresholds are unchanged).
            shallowKillArmy = 1.5 + predictedReserve
            deepKillArmy = max(1.5, armyToSearch) + predictedReserve

            armyToSearchNegs = negTilesToUse.copy() if negTilesToUse is not None else set()
            armyToSearchNegs.update(enNegs)
            logbook.info(
                f'QUICK_KILL_CITY_SEARCH city={enemyCity} cityArmy={enemyCity.army} '
                f'armyToSearch={armyToSearch:.1f} effectiveArmyToSearch={effectiveArmyToSearch:.1f} '
                f'predictedReserve={predictedReserve} depth={cityDepthSearch} '
                f'baseNegTiles={[str(t) for t in negTilesToUse] if negTilesToUse is not None else None} '
                f'adjacentEnemyNegTiles={[str(t) for t in enNegs]} '
                f'combinedNegTiles={[str(t) for t in armyToSearchNegs]}'
            )

            addlIncrementing = SearchUtils.Counter(0)

            def counterNearbyIncr(t: Tile):
                if t.isCity and bot._map.is_tile_enemy(t) and t != enemyCity:
                    addlIncrementing.add(1)

            SearchUtils.breadth_first_foreach(bot._map, enemyCity.adjacents, cityDepthSearch, foreachFunc=counterNearbyIncr)

            # Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
            # Requirement A: undiscovered predicted cities may never be
            # approached over friendly 1 tiles, so the preferCapture searches
            # skip every friendly <=1 tile outright and the preferCapture=False
            # fallback (which is what walked backwards over friendly 1s in the
            # live turn-195 loss) is disabled for them entirely.
            isUndiscoveredCity = is_undiscovered_predicted_city(enemyCity)
            skipTilesForCity: set[Tile] | None = BotCityOps._get_friendly_one_tiles(bot) if isUndiscoveredCity else None

            killPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                [enemyCity],
                shallowKillArmy,
                0.1,
                2,
                negTilesToUse,
                preferCapture=True,
                searchingPlayer=bot.general.player,
                dontEvacCities=False,
                additionalIncrement=addlIncrementing.value / 2,
                skipTiles=skipTilesForCity,
            )
            if killPath is None:
                killPath = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    [enemyCity],
                    deepKillArmy,
                    0.1,
                    cityDepthSearch,
                    armyToSearchNegs,
                    preferCapture=True,
                    searchingPlayer=bot.general.player,
                    additionalIncrement=addlIncrementing.value / 2,
                    skipTiles=skipTilesForCity,
                )
            if killPath is None and not isUndiscoveredCity:
                killPath = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    [enemyCity],
                    deepKillArmy,
                    0.1,
                    cityDepthSearch,
                    armyToSearchNegs,
                    preferCapture=False,
                    searchingPlayer=bot.general.player,
                    additionalIncrement=addlIncrementing.value / 2,
                )
            if killPath is not None:
                # Tests/test_CityContestation.py::test_should_not_route_around_enemy_army_when_recapturing_cities
                # Exclude the tiles on our killpath from the enemy's defense search. Any enemy army we
                # capture en route (e.g. an army sitting between us and the city) cannot also defend the
                # city, so it must not be double-counted as a defender.
                # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                # For speculative predicted cities the reserve must survive the
                # defense comparison: the kill only proceeds when it beats the
                # enemy's best defense by more than the reserve.
                bestDef = BotDefense.get_best_defense(bot, killPath.tail.tile, killPath.length - 1, killPath.tileList)
                if bestDef is not None and bestDef.value > killPath.value - predictedReserve:
                    bot.viewInfo.color_path(PathColorer(
                        bestDef,
                        75, 30, 0, alpha=150, alphaDecreaseRate=3
                    ))
                    bot.viewInfo.color_path(PathColorer(
                        killPath,
                        0, 75, 0, alpha=150, alphaDecreaseRate=3
                    ))
                    logbook.info(f'bypassed city killpath because best defense was easier for opp. {killPath.value} vs {bestDef.value}')
                    continue

                # Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
                # Requirement B: known enemy cities that survive the defense
                # check still reroute over enemy captures when the original
                # path walked backwards over weak friendly tiles.
                if not isUndiscoveredCity:
                    killPath = BotCityOps._try_reroute_city_kill_for_captures(bot, enemyCity, killPath, bestDef, negativeTiles=armyToSearchNegs, additionalIncrement=addlIncrementing.value / 2)

                # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
                # Pass the reserve-adjusted army so the half-move check cannot
                # strip the speculative-city buffer.
                if killPath.start.tile.isCity and BotCombatOps.should_kill_path_move_half(bot, killPath, int(effectiveArmyToSearch - enemyCity.army)):
                    killPath.start.move_half = True
                if shortestKill is None or shortestKill.length > killPath.length:
                    bot.info(
                        f"En city kill len {killPath.length} on {str(enemyCity)}: {str(killPath)}")
                    shortestKill = killPath
            if killPath is None:
                precomputedPlan = bot.win_condition_analyzer.contestable_city_offense_plans.get(enemyCity, None)
                if precomputedPlan is not None and (shortestKill is None or shortestKill.length > precomputedPlan.length):
                    bot.info(f'En city kill WinCondAn passthru {enemyCity}: {precomputedPlan}')
                    shortestKill = precomputedPlan

        if shortestKill is not None:
            tgCity = shortestKill.tail.tile
            negTilesToUse = defenseCriticalTileSet
            if tgCity in defenseCriticalTileSet:
                negTilesToUse = set()

            if bot.dangerAnalyzer.fastestThreat is not None and tgCity in bot.dangerAnalyzer.fastestThreat.path.tileSet:
                logbook.info(
                    f'bypassing base negativeTiles for city quick kill on {str(tgCity)} due to it being part of threat path; '
                    f'clearedBaseNegTiles={[str(t) for t in negTilesToUse]} adjacentEnemyNegTilesWillStillApply=True'
                )
                negTilesToUse = set()

            (armyToSearch, armyToSearchNegs) = BotStateQueries.get_target_army_inc_adjacent_enemy_and_tiles(bot, tgCity)
            armyToSearch += 1.0
            if negTilesToUse is not None:
                armyToSearchNegs.update(negTilesToUse)
            logbook.info(
                f'QUICK_KILL_CITY_PLAN city={tgCity} cityArmy={tgCity.army} '
                f'armyToSearch={armyToSearch:.1f} targetKillArmy={armyToSearch - 1:.1f} '
                f'targetGatherArmy={tgCity.army + armyToSearch - 1:.1f} '
                f'baseNegTiles={[str(t) for t in negTilesToUse] if negTilesToUse is not None else None} '
                f'combinedNegTiles={[str(t) for t in armyToSearchNegs]}'
            )

            if isinstance(shortestKill, GatherCapturePlan):
                return shortestKill

            # Tests/test_CityContestation.py::test_should_not_route_around_enemy_army_when_recapturing_cities
            # If the killpath already captures the city on its own (positive delivered army from existing
            # tiles), execute it directly instead of re-planning it into a gather. Re-planning would add the
            # enemy army guarding the city to negative tiles and route around it, wasting turns / failing the
            # capture. Only fall through to the gather re-plan when the direct path can't capture unaided.
            if shortestKill.value > 0:
                bot.info(f'quick kill direct killpath @{tgCity}: {str(shortestKill)}')
                BotCityOps._apply_city_capture_plan_value(bot, shortestKill, tgCity)
                return shortestKill

            cityPath = shortestKill.get_subsegment(3, end=True)
            maxDur = int(bot.player.tileCount ** 0.32) + 1
            path, move, planOption = BotCityOps.plan_city_capture_with_plan_option(
                bot,
                tgCity,
                cityPath,
                allowGather=True,
                targetKillArmy=armyToSearch - 1,
                targetGatherArmy=tgCity.army + armyToSearch - 1,
                killSearchDist=5,
                gatherMaxDuration=maxDur,
                negativeTiles=armyToSearchNegs)
            if planOption is not None:
                bot.info(f'plan_city_capture quick kill plan option @{tgCity}')
                BotCityOps._apply_city_capture_plan_value(bot, planOption, tgCity)
                return planOption
            if move is not None:
                bot.info(f'plan_city_capture quick kill @{tgCity}')
                fakePath = Path()
                fakePath.add_next(move.source)
                fakePath.add_next(move.dest)
                BotCityOps._apply_city_capture_plan_value(bot, fakePath, tgCity)
                return fakePath
            if path is not None:
                planPath = path.get_subsegment(1)
                BotCityOps._apply_city_capture_plan_value(bot, planPath, tgCity)
                return planPath
            if shortestKill is not None:
                bot.viewInfo.add_info_line(f'plan_city_capture didnt find plan for {str(tgCity)}, using og kp instead')
                planPath = shortestKill.get_subsegment(1)
                BotCityOps._apply_city_capture_plan_value(bot, planPath, tgCity)
                return planPath
        return None

    @staticmethod
    def plan_city_capture(
            bot: EklipZBot,
            targetCity: Tile,
            cityGatherPath: Path | None,
            allowGather: bool,
            targetKillArmy: int,
            targetGatherArmy: int,
            killSearchDist: int,
            gatherMaxDuration: int,
            negativeTiles: typing.Set[Tile],
            gatherMinDuration: int = 0,
    ) -> typing.Tuple[Path | None, Move | None]:
        capturePath, move, _ = BotCityOps.plan_city_capture_with_plan_option(
            bot,
            targetCity,
            cityGatherPath,
            allowGather,
            targetKillArmy,
            targetGatherArmy,
            killSearchDist,
            gatherMaxDuration,
            negativeTiles,
            gatherMinDuration=gatherMinDuration,
        )
        return capturePath, move

    @staticmethod
    def plan_city_capture_with_plan_option(
            bot: EklipZBot,
            targetCity: Tile,
            cityGatherPath: Path | None,
            allowGather: bool,
            targetKillArmy: int,
            targetGatherArmy: int,
            killSearchDist: int,
            gatherMaxDuration: int,
            negativeTiles: typing.Set[Tile],
            gatherMinDuration: int = 0,
            previousCityCapturePlanTiles: typing.Set[Tile] | None = None,
    ) -> typing.Tuple[Path | None, Move | None, TilePlanInterface | None]:
        logbook.info(
            f"CITY_CAPTURE_ARMY_ACCOUNT context=entry target={targetCity} "
            f"targetKillArmy={targetKillArmy} targetGatherArmy={targetGatherArmy} targetCityArmy={targetCity.army} "
            f"allowGather={allowGather} killSearchDist={killSearchDist} gatherMaxDuration={gatherMaxDuration} gatherMinDuration={gatherMinDuration} "
            f"cityGatherPath={cityGatherPath}"
        )

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
        # This is the final search seam for city capture planning: a
        # speculative fog-predicted city requires PREDICTED_CITY_ARMY_RESERVE
        # extra army on both the kill and gather requirements, may only be
        # attacked through safe approaches, and rejects the plan entirely
        # when no safe approach remains. The reserve is added exactly once
        # here; callers pass unadjusted target armies.
        if previousCityCapturePlanTiles is None:
            previousCityCapturePlanTiles = BotCityOps._get_previous_turn_city_capture_plan_tiles(bot)

        predictedReserve = get_predicted_city_army_reserve(targetCity)
        unsafeApproachNegs: typing.Set[Tile] = set()
        if predictedReserve > 0:
            safeApproaches = get_safe_predicted_city_approaches(bot._map, targetCity)
            if len(safeApproaches) == 0:
                logbook.info(
                    f'CITY_CAPTURE_PREDICTED_CITY_REJECT target={targetCity} reason=no_safe_approaches '
                    f'reserve={predictedReserve} turn={bot._map.turn}')
                return None, None, None
            unsafeApproachNegs = {
                t for t in targetCity.movable
                if not t.isObstacle and not t.isNotPathable
            } - safeApproaches

        if targetGatherArmy < targetKillArmy + targetCity.army:
            raise AssertionError(f'You cant gather less army {targetGatherArmy} to a city than the kill requirement {targetKillArmy} or the kill requirement will never fire and you will gather-loop.')

        targetKillArmy += predictedReserve
        targetGatherArmy += predictedReserve
        targetKillArmy += 1
        targetGatherArmy += 1
        logbook.info(
            f"CITY_CAPTURE_ARMY_ACCOUNT context=after_required_increment target={targetCity} "
            f"targetKillArmy={targetKillArmy} targetGatherArmy={targetGatherArmy}"
        )

        if cityGatherPath and cityGatherPath.length > killSearchDist:
            killSearchDist = cityGatherPath.length

        if targetCity in negativeTiles or (bot.threat is not None and targetCity in bot.threat.armyAnalysis.shortestPathWay.tiles):
            BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_reset_before", targetCity, negativeTiles)
            negativeTiles = set()
            BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_reset_after", targetCity, negativeTiles)
        else:
            negativeTiles = negativeTiles.copy()
            BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_copied_input", targetCity, negativeTiles)
        #
        # if targetCity.isNeutral and bot.targetPlayer != -1 and len(bot.targetPlayerObj.tiles) > 0:
        #     maxDist = bot.territories.territoryDistances[bot.targetPlayer].raw[targetCity.tile_index] - 3
        #     maxDist = min(3, maxDist)
        #     enemyTerritoryAddedNegs: typing.Set[Tile] = set()
        #
        #     def foreachFunc(tile) -> bool:
        #         if bot.territories.territoryDistances[bot.targetPlayer].raw[tile.tile_index] < maxDist and tile not in bot.tiles_gathered_to_this_cycle:
        #             if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
        #                 logbook.info(f"Adding negative tile {tile} to gather negative list for city gather @{targetCity}")
        #             if tile == bot.general or (bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles):
        #                 logbook.info(
        #                     f"CITY_CAPTURE_NEG_ADD context=enemy_territory_sweep target={targetCity} tile={tile} "
        #                     f"enemyTerritoryDist={bot.territories.territoryDistances[bot.targetPlayer].raw[tile.tile_index]} "
        #                     f"maxDist={maxDist} isGeneral={tile == bot.general} "
        #                     f"isExpansionPreferred={bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles}"
        #                 )
        #             enemyTerritoryAddedNegs.add(tile)
        #             negativeTiles.add(tile)
        #     SearchUtils.breadth_first_foreach(bot._map, bot.targetPlayerObj.tiles, maxDist + 5, foreachFunc)
        #     logbook.info(
        #         f"CITY_CAPTURE_NEG_ENEMY_TERRITORY_SUMMARY target={targetCity} maxDist={maxDist} "
        #         f"addedCount={len(enemyTerritoryAddedNegs)} generalAdded={bot.general in enemyTerritoryAddedNegs} "
        #         f"watchedAdded={BotCityOps._format_city_safety_tiles([tile for tile in enemyTerritoryAddedNegs if tile == bot.general or (bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles)])}"
        #     )
        #     BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_after_enemy_territory_sweep", targetCity, negativeTiles)

        potentialThreatNegs = BotDefense.get_potential_threat_movement_negatives(bot, targetCity)
        # Tests/test_CityGather.py::CityGatherTests.test_should_take_far_away_neutral_when_no_other_options:
        # potential-threat negatives mean "do not strip static defense for a new use". Tiles already
        # committed to this same city capture are not a new use; excluding them here makes the next
        # gather rebuild orphan the active capture stack and route around it with slower backwards
        # fuel even though city safety has already accepted the threat tradeoff. Keep the negative
        # protection for uncommitted tiles, and let the normal two-turn plan staleness window below
        # reapply it when the city plan is actually abandoned.
        if targetCity in previousCityCapturePlanTiles:
            potentialThreatNegs.difference_update(previousCityCapturePlanTiles)
        for tile in potentialThreatNegs:
            if tile == bot.general or (bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles):
                logbook.info(
                    f"CITY_CAPTURE_NEG_ADD context=potential_threat target={targetCity} tile={tile} "
                    f"isGeneral={tile == bot.general} isExpansionPreferred={bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles}"
                )
        negativeTiles.update(potentialThreatNegs)
        BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_after_potential_threat", targetCity, negativeTiles)

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
        # Unsafe approach neighbors for a speculative predicted city are
        # unioned in only after every negativeTiles reset/override above so
        # defense or threat handling cannot erase the safety exclusion.
        if len(unsafeApproachNegs) > 0:
            negativeTiles.update(unsafeApproachNegs)
            BotCityOps._log_city_capture_negative_tile_state(bot, "plan_city_capture_after_predicted_city_safety", targetCity, negativeTiles)

        addlIncrementing = SearchUtils.count(targetCity.adjacents, lambda tile: tile.isCity and bot._map.is_tile_enemy(tile))

        # Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
        # Requirement A: undiscovered predicted cities may never be
        # approached over friendly 1 tiles, so the preferCapture searches skip
        # every friendly <=1 tile outright and the preferCapture=False
        # fallback is disabled for them entirely.
        isUndiscoveredCity = is_undiscovered_predicted_city(targetCity)
        skipTilesForCity: set[Tile] | None = BotCityOps._get_friendly_one_tiles(bot) if isUndiscoveredCity else None

        logbook.info(
            f"Searching for city kill on {str(targetCity)} in {killSearchDist} turns with targetArmy {targetKillArmy}...")
        killPath = SearchUtils.dest_breadth_first_target(
            bot._map,
            [targetCity],
            targetArmy=targetKillArmy,
            maxTime=0.03,
            maxDepth=killSearchDist,
            noNeutralCities=True,
            preferCapture=True,
            negativeTiles=negativeTiles,
            searchingPlayer=bot.general.player,
            skipTiles=skipTilesForCity,
            additionalIncrement=addlIncrementing / 2)

        if killPath is None and not isUndiscoveredCity:
            killPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                [targetCity],
                targetArmy=targetKillArmy,
                maxTime=0.03,
                maxDepth=killSearchDist,
                noNeutralCities=True,
                preferCapture=False,
                negativeTiles=negativeTiles,
                searchingPlayer=bot.general.player,
                additionalIncrement=addlIncrementing / 2)

        if targetCity.player >= 0:
            # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
            # The short alt-kill search must carry the same speculative-city
            # reserve as the main kill search.
            altKillArmy = 1 + predictedReserve + BotCombatOps.sum_enemy_army_near_tile(bot, targetCity, distance=1)
            altKillPath = SearchUtils.dest_breadth_first_target(
                bot._map,
                [targetCity],
                targetArmy=altKillArmy,
                maxTime=0.03,
                maxDepth=3,
                noNeutralCities=True,
                preferCapture=True,
                negativeTiles=negativeTiles,
                searchingPlayer=bot.general.player,
                skipTiles=skipTilesForCity,
                additionalIncrement=addlIncrementing / 2)
            if altKillPath is not None and (killPath is None or altKillPath.length <= killPath.length // 2):
                if killPath is not None:
                    bot.info(f'Using short enCity cap len {altKillPath.length} {altKillPath.value} over larger len {killPath.length}')
                else:
                    bot.info(f'Using short enCity cap len {altKillPath.length} {altKillPath.value}')
                killPath = altKillPath

        if killPath is not None and targetCity.player >= 0 and not isUndiscoveredCity:
            # Tests/test_CityContestation.py::CityContestationTests.test_should_prefer_capturing_enemy_tiles_when_contesting_predicted_city
            # Requirement B: known enemy cities reroute over enemy captures
            # when the kill path walked backwards over weak friendly tiles.
            bestDef = BotDefense.get_best_defense(bot, targetCity, killPath.length - 1, killPath.tileList)
            killPath = BotCityOps._try_reroute_city_kill_for_captures(bot, targetCity, killPath, bestDef, negativeTiles=negativeTiles, additionalIncrement=addlIncrementing / 2)

        if killPath is not None:
            logbook.info(
                f"found depth {killPath.length} dest bfs kill on Neutral or Enemy city {targetCity.x},{targetCity.y} \n{str(killPath)}")
            bot.info(f"City killpath {killPath}, setting GTN to None")
            bot.viewInfo.evaluatedGrid[targetCity.x][targetCity.y] = 300
            bot.gatherNodes = None
            addlArmy = 0
            if targetCity.player != -1:
                addlArmy += killPath.length
            if addlIncrementing > 0:
                addlArmy += killPath.length
            killPath.start.move_half = BotCombatOps.should_kill_path_move_half(bot, killPath, targetKillArmy + addlArmy)
            bot.city_capture_plan_tiles.update(killPath.tileList)
            bot.city_capture_plan_last_updated = bot._map.turn
            BotCityOps._apply_city_capture_plan_value(bot, killPath, targetCity)
            return killPath, None, killPath

        if not allowGather:
            return None, None, None

        armyAlreadyPrepped = 0
        logbook.info(
            f"CITY_CAPTURE_ARMY_ACCOUNT context=before_prepped_subtract target={targetCity} "
            f"targetGatherArmy={targetGatherArmy} armyAlreadyPrepped={armyAlreadyPrepped} "
            f"cityGatherPath={cityGatherPath}"
        )
        targetGatherArmy -= armyAlreadyPrepped
        if targetCity.isNeutral:
            targetGatherArmy = targetCity.army + 1
        logbook.info(
            f"CITY_CAPTURE_ARMY_ACCOUNT context=after_prepped_subtract target={targetCity} "
            f"targetGatherArmy={targetGatherArmy} armyAlreadyPrepped={armyAlreadyPrepped}"
        )

        targets = [targetCity]
        with bot.perf_timer.begin_move_event(f'Capture City gath to {str(targets)}'):
            gatherDist = gatherMaxDuration
            negativeTiles = negativeTiles.copy()
            BotCityOps._log_city_capture_negative_tile_state(bot, "city_gather_initial_copy", targetCity, negativeTiles)
            for t in targets:
                bot.viewInfo.add_targeted_tile(t, TargetStyle.PURPLE)

            mePlayer = bot._map.players[bot.general.player]

            cycleTurn = bot.timings.get_turn_in_cycle(bot._map.turn)
            turnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
            notLateGame = mePlayer.tileCount < 150 and (bot._map.remainingPlayers == 2 or bot._map.is_2v2)
            if targetCity.isNeutral and notLateGame:
                genAlreadyInNeg = bot.general in negativeTiles

                offsetByNearEndOfCycle = cycleTurn // 20
                offsetByNearEndOfCycle = 0

                for tile in bot.cityAnalyzer.owned_contested_cities:
                    if tile == bot.general or (bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles):
                        logbook.info(
                            f"CITY_CAPTURE_NEG_ADD context=owned_contested_cities target={targetCity} tile={tile} "
                            f"isGeneral={tile == bot.general} isExpansionPreferred={bot.expansion_plan is not None and tile in bot.expansion_plan.preferred_tiles}"
                        )
                negativeTiles.update(bot.cityAnalyzer.owned_contested_cities)
                BotCityOps._log_city_capture_negative_tile_state(bot, "city_gather_after_owned_contested", targetCity, negativeTiles)

                if not genAlreadyInNeg and bot.general in negativeTiles:
                    logbook.info(f"CITY_CAPTURE_NEG_REMOVE context=general_added_by_owned_contested target={targetCity} tile={bot.general}")
                    negativeTiles.remove(bot.general)
                BotCityOps._log_city_capture_negative_tile_state(bot, "city_gather_after_general_owned_contested_removal", targetCity, negativeTiles)

            bot.viewInfo.add_info_line(
                f"city gath target_tile gatherDist {gatherDist} - targetArmyGather {targetGatherArmy} (prepped {armyAlreadyPrepped}), negatives {'+'.join([str(t) for t in negativeTiles])}")
            logbook.info(
                f"CITY_CAPTURE_ARMY_ACCOUNT context=before_gather_call target={targetCity} "
                f"targets={'|'.join(str(t) for t in targets)} gatherDist={gatherDist} targetGatherArmy={targetGatherArmy} "
                f"armyAlreadyPrepped={armyAlreadyPrepped} addlIncrementing={addlIncrementing} negativeCount={len(negativeTiles)}"
            )

            if targetCity.player >= 0 and (cityGatherPath is not None and targetCity not in cityGatherPath.tileSet):
                addlIncrementing += 1

            # attempt skipping vision first
            toSkip = set()
            if not bot._map.modifiers_by_id[MODIFIER_CRYSTAL_CLEAR] and bot.targetPlayer != -1 and not bot.armyTracker.visible_tiles_by_player[bot.targetPlayer].raw[targets[0].tile_index]:
                visRaw = bot.armyTracker.visible_tiles_by_player[bot.targetPlayer].raw
                def foreach(tile: Tile, dist: int):
                    if visRaw[tile.tile_index] and (tile.player != bot.player.index or bot.opponent_tracker.assumed_player_average_tile_values[bot.player.index] + 4 > tile.army):
                        toSkip.add(tile)
                        if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                            logbook.info(f"CITY SKIP EN VIS {tile}")

                SearchUtils.breadth_first_foreach_dist_fast_no_default_skip(bot._map, targets, maxDepth=8, foreachFunc=foreach)
            move, gatherValue, gatherTurns, gatherNodes = None, None, None, None
            gatherPriorityMatrix = BotCityOps.build_neutral_city_capture_gather_priority_matrix(bot, previousCityCapturePlanTiles)
            while True:
                move, gatherValue, gatherTurns, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
                    bot,
                    targets,
                    0.03,
                    gatherDist,
                    negativeSet=negativeTiles,
                    targetArmy=targetGatherArmy,
                    useTrueValueGathered=True,
                    additionalIncrement=addlIncrementing,
                    skipTiles=toSkip,
                    priorityMatrix=gatherPriorityMatrix,
                )
                logbook.info(
                    f"CITY_CAPTURE_ARMY_ACCOUNT skips={len(toSkip)} context=after_gather_call target={targetCity} "
                    f"move={move} gatherValue={gatherValue} gatherTurns={gatherTurns} targetGatherArmy={targetGatherArmy} "
                    f"armyAlreadyPrepped={armyAlreadyPrepped} gatherNodeCount={len(gatherNodes) if gatherNodes is not None else 0}"
                )

                if move is not None or len(toSkip) == 0:
                    break
                toSkip.clear()

            if move is not None:
                preferPrune = None
                # if bot.expansion_plan is not None and not bot._map.is_army_bonus_turn:
                #     preferPrune = set(bot.expansion_plan.preferred_tiles)
                #     if bot.city_capture_plan_tiles:
                #         preferPrune.difference_update(bot.city_capture_plan_tiles)
                #
                # if preferPrune is not None:
                #     for t in bot.expansion_plan.preferred_tiles:
                #         if t in bot.tiles_gathered_to_this_cycle:
                #             preferPrune.remove(t)
                logbook.info(
                    f"city capture preferPrune "
                    f"source={'none_army_bonus_turn' if bot._map.is_army_bonus_turn else 'last_expansion_plan'} "
                    f"tiles={BotCityOps._format_city_safety_tiles(preferPrune if preferPrune is not None else [])}"
                )

                if targetCity.isNeutral:
                    # Tests/test_CityGather.py::CityGatherTests.test_should_take_neutral_city_immediately_when_behind_on_cities:
                    # Drop an inefficient feeder and its approach together when local army can capture.
                    prunedTurns, prunedValue, prunedGatherNodes = Gather.prune_mst_to_army_with_values(
                        gatherNodes,
                        targetGatherArmy,
                        bot.general.player,
                        teams=MapBase.get_teams_array(bot._map),
                        turn=bot._map.turn,
                        additionalIncrement=addlIncrementing,
                        preferPrune=preferPrune,
                        allowBranchPrune=True,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None)
                else:
                    prunedTurns, prunedValue, prunedGatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                        gatherNodes,
                        targetGatherArmy,
                        bot.general.player,
                        teams=MapBase.get_teams_array(bot._map),
                        additionalIncrement=addlIncrementing,
                        preferPrune=preferPrune,
                        minTurns=gatherMinDuration,
                        viewInfo=bot.viewInfo if bot.info_render_gather_values else None)

                GatherTreeNode.foreach_tree_node(prunedGatherNodes, lambda n: bot.city_capture_plan_tiles.add(n.tile))
                bot.city_capture_plan_tiles.update(targets)
                bot.city_capture_plan_tiles.add(targetCity)
                bot.city_capture_plan_last_updated = bot._map.turn

                if targetCity.isNeutral and turnsLeft - prunedTurns < 10 and notLateGame and not bot._map.is_walled_city_game and targetCity.army > 10:
                    bot.info(
                        f"GC PROBABLY TOO SLOW? {str(targetCity)} {move} t{prunedTurns}/{gatherTurns}/{gatherDist}  prun{prunedValue + armyAlreadyPrepped}/pre{gatherValue + armyAlreadyPrepped}/req{targetGatherArmy + armyAlreadyPrepped} -proact {BotCityOps.should_proactively_take_cities(bot)}")
                    bot.viewInfo.evaluatedGrid[targetCity.x][targetCity.y] = 300
                    # return None, None, None

                # Tests/test_CityGather.py::CityGatherTests.test_should_capture_neutral_city_immediately_when_important_and_use_correct_tiles:
                # the same-length killpath search is a pure-army BFS that knows nothing about
                # positional cost, so without this input it happily marches the consolidated
                # forward attacking line backwards into the city gather. Tiles whose scaled
                # positional penalty already makes them strongly negative gather value are not
                # legitimate same-length optimization fuel; the pruned forest fallback can still
                # use them when they are genuinely economically necessary.
                sameLengthSkipTiles = skipTilesForCity
                forwardAttackAssets = {
                    tile for tile in bot._map.reachable_tiles
                    if bot._map.is_tile_on_team_with(tile, bot.general.player)
                    and not tile.isCity and not tile.isGeneral
                    and tile.army >= 3
                    and tile not in bot.board_analysis.backwards_tiles
                    and gatherPriorityMatrix.raw[tile.tile_index] < -0.4
                }
                if forwardAttackAssets:
                    sameLengthSkipTiles = (set(skipTilesForCity) if skipTilesForCity else set()) | forwardAttackAssets

                sameLengthKillPath = SearchUtils.dest_breadth_first_target(
                    bot._map,
                    [targetCity],
                    targetArmy=targetKillArmy,
                    maxTime=0.03,
                    maxDepth=min(16, prunedTurns), # + len(targets) + 1
                    noNeutralCities=True,
                    preferCapture=True,
                    negativeTiles=negativeTiles,
                    searchingPlayer=bot.general.player,
                    skipTiles=sameLengthSkipTiles)

                if sameLengthKillPath is not None:
                    pathVal = sameLengthKillPath.calculate_value(
                        bot.player.index,
                        MapBase.get_teams_array(bot._map),
                        negativeTiles=negativeTiles
                    )
                    if pathVal + 4 > prunedValue * 0.8 or sameLengthKillPath.length < prunedTurns:
                        bot.info(f"GC @{str(targetCity)} killpath found optimizing captures")
                        bot.city_capture_plan_tiles.update(sameLengthKillPath.tileList)
                        bot.city_capture_plan_last_updated = bot._map.turn
                        BotCityOps._apply_city_capture_plan_value(bot, sameLengthKillPath, targetCity)
                        return sameLengthKillPath, None, sameLengthKillPath

                captures = {targetCity}
                for target in targets:
                    if not bot._map.is_player_on_team_with(target.player, bot.general.player):
                        captures.add(target)
                planOption = Gather.GatherCapturePlan.build_from_root_nodes(
                    bot._map,
                    prunedGatherNodes,
                    negativeTiles,
                    bot.general.player,
                    onlyCalculateFriendlyArmy=False,
                    captures=captures,
                    cloneNodes=True,
                )
                # Tests/test_CityGather.py::CityGatherTests.test_should_take_neutral_city_immediately_when_behind_on_cities:
                # Use the same order for the preview and the submitted plan. A ready partial hit
                # can go before the general, which keeps producing until its branch has to move.
                if targetCity.isNeutral:
                    planOption.value_func = BotCityOps._neutral_city_gather_leaf_order(bot.general.player, planOption.value_func)
                    move = BotGatherOps.get_tree_move_default(bot, planOption.root_nodes, valueFunc=planOption.value_func)
                else:
                    move = BotGatherOps.get_tree_move_default(bot, prunedGatherNodes, pop=False)
                path = None
                bot.gatherNodes = prunedGatherNodes
                if move and move.dest == targetCity:
                    if targetCity.isNeutral:
                        moveList = planOption.get_move_list().copy()
                    else:
                        moveList = []
                        prunedNodes = GatherTreeNode.clone_nodes(prunedGatherNodes)

                        _ = BotGatherOps.get_tree_move_default(bot, prunedNodes, pop=True)
                        nextMove = move
                        while nextMove is not None:
                            moveList.append(nextMove)
                            nextMove = BotGatherOps.get_tree_move_default(bot, prunedNodes, pop=True)
                    if len(moveList) > 0:
                        if cityGatherPath is not None:
                            moveList.extend(cityGatherPath.convert_to_move_list())
                        moveListPath = MoveListPath(moveList)
                        path = moveListPath
                        bot.curPath = path

                bot.info(
                    f"GC {str(targetCity)} {move} t{prunedTurns}/{gatherTurns}/{gatherDist}  prun{prunedValue + armyAlreadyPrepped}/pre{gatherValue + armyAlreadyPrepped}/req{targetGatherArmy + armyAlreadyPrepped} -proact {BotCityOps.should_proactively_take_cities(bot)}")
                bot.viewInfo.evaluatedGrid[targetCity.x][targetCity.y] = 300
                BotCityOps._apply_city_capture_plan_value(bot, planOption, targetCity)
                return path, move, planOption

        return None, None, None

    @staticmethod
    def block_neutral_captures(bot: EklipZBot, reason: str = ''):
        BotCityCaptureControl.block_neutral_captures(bot, reason)

    @staticmethod
    def ensure_reachability_matrix_built(bot: EklipZBot):
        with bot.perf_timer.begin_move_event(f'rebuild_reachability_costs_matrix'):
            bot.cityAnalyzer.ensure_reachability_matrix_built(force=False)

    @staticmethod
    def should_rapid_capture_neutral_cities(bot: EklipZBot) -> bool:
        if bot.targetPlayer == -1:
            return True

        if bot._map.is_2v2 and bot.teammate_general is not None:
            seenOtherPlayer = False
            for player in bot._map.players:
                if not bot._map.is_player_on_team_with(player.index, bot.general.player):
                    if len(player.tiles) > 0:
                        seenOtherPlayer = True

            if not seenOtherPlayer:
                return True
            return False

        if (bot._map.is_walled_city_game or bot._map.is_low_cost_city_game) and (bot.target_player_gather_path.length < 5 or not bot.armyTracker.seen_player_lookup[bot.targetPlayer]):
            return True

        mePlayer = bot._map.players[bot.general.player]
        targPlayer = bot._map.players[bot.targetPlayer]
        unseenTargetPlayerAndMapMassive = len(bot.targetPlayerObj.tiles) == 0 and bot._map.is_walled_city_game

        haveLotsOfExcessArmy = mePlayer.standingArmy > mePlayer.tileCount * 2
        aheadOfOppArmyByHundreds = mePlayer.standingArmy > targPlayer.standingArmy + 100
        notWinningEcon = not bot.opponent_tracker.winning_on_economy(byRatio=0.8, cityValue=40)
        hasDoubleEcon = targPlayer.cityCount + 2 < mePlayer.cityCount // 2 and not bot._map.remainingPlayers > 3
        hasTripleEcon = targPlayer.cityCount + 1 < mePlayer.cityCount // 3
        if bot._map.is_2v2:
            hasDoubleEcon = bot.opponent_tracker.winning_on_economy(2.0, cityValue=100)
            hasTripleEcon = bot.opponent_tracker.winning_on_economy(3.0, cityValue=100)

        numberOfTilesEnemyNeedsToExploreToFindUsAvg = mePlayer.tileCount // 2 - 50
        if targPlayer.aggression_factor < 20:
            numberOfTilesEnemyNeedsToExploreToFindUsAvg = mePlayer.tileCount // 2

        if (
                not bot.is_all_in_army_advantage
                and (
                        (mePlayer.tileCount > 200 and mePlayer.standingArmy > mePlayer.tileCount * 3)
                        or (mePlayer.tileCount > 150 and mePlayer.standingArmy > mePlayer.tileCount * 4)
                        or (mePlayer.tileCount > 110 and mePlayer.standingArmy > mePlayer.tileCount * 5)
                )
                and mePlayer.standingArmy > targPlayer.standingArmy - numberOfTilesEnemyNeedsToExploreToFindUsAvg
                and not targPlayer.knowsKingLocation
                and (not hasDoubleEcon or targPlayer.aggression_factor < 30 and not hasTripleEcon)
        ):
            bot.viewInfo.add_info_line(f'RAPID CITY EXPAND due to sheer volume of tiles/army')
            bot.is_rapid_capturing_neut_cities = True
            return True

        haveMinimumArmyAdv = mePlayer.standingArmy > targPlayer.standingArmy * 0.8 or targPlayer.aggression_factor < 150
        haveAchievedEconomicDominance = bot.opponent_tracker.winning_on_economy(byRatio=1.45, cityValue=1000)

        if (
                1 == 1
                and (
                (aheadOfOppArmyByHundreds and notWinningEcon and targPlayer.aggression_factor < 200)
                or (haveLotsOfExcessArmy and bot.is_rapid_capturing_neut_cities)
        )
                and not targPlayer.knowsKingLocation
                and not hasDoubleEcon
        ):
            if not haveMinimumArmyAdv:
                bot.viewInfo.add_info_line(f'Ceasing rapid city expand due to sketchy army amount territory')
            elif haveAchievedEconomicDominance:
                bot.viewInfo.add_info_line(f'Ceasing rapid city expand due to economic dominance achieved')
            else:
                bot.is_rapid_capturing_neut_cities = True
                return True

        bot.is_rapid_capturing_neut_cities = False
        return False

    @staticmethod
    def find_rapid_city_path(
            bot: EklipZBot,
            neutralCityFilter: typing.Callable[[Tile], bool] | None = None,
            neutralOnly: bool = False) -> Path | None:
        """Finds an immediate rapid city capture while honoring neutral-only candidate constraints."""
        if not BotCityOps.should_rapid_capture_neutral_cities(bot):
            return None

        longDistSearchCities = []
        for neutCity in bot.cityAnalyzer.city_scores:
            if not neutCity.discovered:
                continue
            # Tests/test_FFA.py::FFATests.test_should_take_safe_cities_and_expand_twos_while_turtling:
            # rapid neutral candidates obey the same upstream legality filter as the scored
            # neutral-city search, so an unsafe closest city cannot mask a legal alternate.
            if neutralCityFilter is not None and not neutralCityFilter(neutCity):
                continue
            if BotCombatOps.sum_enemy_army_near_tile(bot, neutCity, 2) == 0 and BotCombatQueries.count_enemy_territory_near_tile(bot, neutCity, 3) == 0:
                longDistSearchCities.append(neutCity)

        shortDistSearchCities = []
        if not neutralOnly and bot.targetPlayerObj is not None and bot.targetPlayerObj.aggression_factor > 200:
            for enCity in bot.cityAnalyzer.enemy_city_scores:
                if not enCity.discovered:
                    continue
                shortDistSearchCities.append(enCity)
                if not bot.territories.is_tile_in_enemy_territory(enCity):
                    longDistSearchCities.append(enCity)

        if len(shortDistSearchCities) > 0:
            quickestKillPath = SearchUtils.dest_breadth_first_target(bot._map, shortDistSearchCities, maxDepth=4)
            if quickestKillPath is not None:
                bot.info(f'RAPID CITY EN EXPAND DUE TO should_rapid_capture_neutral_cities')
                return quickestKillPath

        if len(longDistSearchCities) > 0:
            quickestKillPath = SearchUtils.dest_breadth_first_target(bot._map, longDistSearchCities, maxDepth=9)
            if quickestKillPath is not None:
                bot.info(f'RAPID CITY EXPAND DUE TO should_rapid_capture_neutral_cities')
                return quickestKillPath

        return None

    @staticmethod
    def should_allow_neutral_city_capture(
            bot: EklipZBot,
            genPlayer: Player,
            forceNeutralCapture: bool,
            targetCity: Tile | None = None
    ) -> bool:
        cityCost = 50
        if bot._map.walled_city_base_value is not None:
            cityCost = bot._map.walled_city_base_value
        if targetCity is not None:
            cityCost = targetCity.army + 1

        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_spend_general_army_on_round_expansion:
        # the reserve scales with intergeneral distance - a distant enemy cannot punish the
        # post-capture army dip before regen covers it, so a flat 15 vetoed correct captures
        # (t129: 62 - 15 = 47 < 49 cityCost blocked the 1,4 capture with the enemy 21 hops out).
        # Never drops below 5: even a remote enemy walk-in must meet some garrison.
        # Late-cycle captures need less reserve: the enemy has fewer turns to punish the
        # army dip before the round-end reset (turnInCycle / 10 term).
        armyReserve = max(5, 27 - bot.board_analysis.inter_general_distance - bot._map.cycleTurn / 10)
        if bot.player.standingArmy - armyReserve < cityCost and not bot._map.is_walled_city_game:
            bot.viewInfo.add_stats_line(
                f'BYPASS neut city {targetCity.x},{targetCity.y} unaffordable: standingArmy {bot.player.standingArmy} - reserve {armyReserve} < cityCost {cityCost}' if targetCity is not None
                else f'BYPASS neut cities unaffordable: standingArmy {bot.player.standingArmy} - reserve {armyReserve} < cityCost {cityCost}')
            return False

        if bot.targetPlayer != -1:
            cycleLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
            threatTurns = cycleLeft - 20
            minFogDist = bot.shortest_path_to_target_player.length // 2 + 3
            initialThreatTurns = threatTurns
            initialMinFogDist = minFogDist
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                targetCityText = 'None' if targetCity is None else f'{targetCity.x},{targetCity.y}:p{targetCity.player}:a{targetCity.army}:vis{targetCity.visible}:disc{targetCity.discovered}'
                shortestPath: Path = bot.shortest_path_to_target_player
                shortestPathHeadText = 'None' if shortestPath.start is None else f'{shortestPath.start.tile.x},{shortestPath.start.tile.y}:p{shortestPath.start.tile.player}:a{shortestPath.start.tile.army}:vis{shortestPath.start.tile.visible}:disc{shortestPath.start.tile.discovered}'
                shortestPathTailText = 'None' if shortestPath.tail is None else f'{shortestPath.tail.tile.x},{shortestPath.tail.tile.y}:p{shortestPath.tail.tile.player}:a{shortestPath.tail.tile.army}:vis{shortestPath.tail.tile.visible}:disc{shortestPath.tail.tile.discovered}'
                targetCityFriendlyDist = 'None' if targetCity is None else bot.board_analysis.intergeneral_analysis.aMap.raw[targetCity.tile_index]
                targetCityEnemyDist = 'None' if targetCity is None else bot.board_analysis.intergeneral_analysis.bMap.raw[targetCity.tile_index]
                logbook.info(
                    f'CITY_SAFETY_THREAT_TURNS_RAW turn={bot._map.turn} turnMod50={bot._map.turn % 50} '
                    f'targetCity={targetCityText} cycleLeft={cycleLeft} cycleLeftMinus20={cycleLeft - 20} '
                    f'shortestPathLen={bot.shortest_path_to_target_player.length} shortestPathMinFogDist={initialMinFogDist} '
                    f'hasEnemyAttackPath={bot.enemy_attack_path is not None} enemyAttackPath={bot.enemy_attack_path}'
                )
                logbook.info(
                    f'CITY_SAFETY_SHORTEST_PATH turn={bot._map.turn} shortestPathId={id(shortestPath)} '
                    f'shortestPathLength={shortestPath.length} shortestPathValue={shortestPath.value} '
                    f'shortestPathHead={shortestPathHeadText} shortestPathTail={shortestPathTailText} '
                    f'targetCityFriendlyDist={targetCityFriendlyDist} targetCityEnemyDist={targetCityEnemyDist} '
                    f'shortestPath={shortestPath}'
                )
            if bot.enemy_attack_path:
                enFogged = bot.enemy_attack_path.get_subsegment_excluding_trailing_visible()
                minFogDist = bot.distance_from_general(enFogged.tail.tile) + 1
                if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(
                        f'CITY_SAFETY_THREAT_TURNS_ENEMY_PATH turn={bot._map.turn} '
                        f'enFogged={enFogged} enFoggedTail={enFogged.tail.tile.x},{enFogged.tail.tile.y}:p{enFogged.tail.tile.player}:a{enFogged.tail.tile.army}:vis{enFogged.tail.tile.visible}:disc{enFogged.tail.tile.discovered} '
                        f'enFoggedTailDistFromGeneral={bot.distance_from_general(enFogged.tail.tile)} enemyPathMinFogDist={minFogDist}'
                    )
            if threatTurns < minFogDist:
                threatTurns = minFogDist
            if threatTurns < 6:
                threatTurns = 6
            if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                targetCityText = 'None' if targetCity is None else f'{targetCity.x},{targetCity.y}:p{targetCity.player}:a{targetCity.army}:vis{targetCity.visible}:disc{targetCity.discovered}'
                enemyAttackPathText = 'None' if bot.enemy_attack_path is None else str(bot.enemy_attack_path)
                logbook.info(
                    f'CITY_SAFETY_SETUP turn={bot._map.turn} targetCity={targetCityText} cityCost={cityCost} '
                    f'cycleLeft={cycleLeft} initialThreatTurns={initialThreatTurns} initialMinFogDist={initialMinFogDist} '
                    f'finalMinFogDist={minFogDist} finalThreatTurns={threatTurns} shortestPathLen={bot.shortest_path_to_target_player.length} '
                    f'enemyAttackPath={enemyAttackPathText} forceNeutralCapture={forceNeutralCapture} '
                    f'wasAllowingLastTurn={bot.was_allowing_neutral_cities_last_turn} blockingNow={bot.is_blocking_neutral_city_captures} '
                    f'cityPlanLastUpdated={bot.city_capture_plan_last_updated} cityPlanCount={len(bot.city_capture_plan_tiles)} '
                    f'cityPlanTiles={BotCityOps._format_city_safety_tiles(bot.city_capture_plan_tiles)}'
                )

            with bot.perf_timer.begin_move_event(f'c{targetCity} approx attack / def ({threatTurns}t, minFogDist {minFogDist})'):
                defTurns = threatTurns
                distPenalty = bot.distance_from_general(targetCity) if targetCity is not None else 4
                enDistPenalty = bot.shortest_path_to_target_player.length - bot.board_analysis.intergeneral_analysis.bMap.raw[targetCity.tile_index] if targetCity is not None else 0
                enDistPenalty = max(0, enDistPenalty)
                generalContribution = max(0, defTurns // 2 - 2 - distPenalty - enDistPenalty)
                cityContribution = max(0, (defTurns - len(bot.city_capture_plan_tiles)) // 2 - 3)

                cityDefVal = generalContribution + cityContribution
                if not bot.was_allowing_neutral_cities_last_turn:
                    cityDefVal -= 10
                searchNegs = set()
                if bot.city_capture_plan_last_updated > bot._map.turn - 2 and targetCity in bot.city_capture_plan_tiles:
                    oldCityDefVal = cityDefVal
                    for t in bot.city_capture_plan_tiles:
                        if bot._map.team_ids_by_player_index[t.player] != bot._map.friendly_team:
                            continue
                        searchNegs.add(t)
                        cityDefVal += t.army - 1
                    cityDefVal -= targetCity.army
                    bot.viewInfo.add_stats_line(f'updating existing city capture plan tiles. cityDefVal {oldCityDefVal} -> {cityDefVal}')
                    logbook.info(
                        f'CITY_SAFETY_NEGS existing-plan turn={bot._map.turn}, searchNegCount={len(searchNegs)}, '
                        f'searchNegs={BotCityOps._format_city_safety_tiles(searchNegs)}, cityDefVal={cityDefVal}'
                    )
                else:
                    tgCities = [targetCity] if targetCity is not None else list(bot.cityAnalyzer.city_scores.keys())
                    if len(tgCities) > 0:
                        cityDefVal -= tgCities[0].army
                        playerTilesNearCity = SearchUtils.get_player_tiles_near_up_to_army_amount(map=bot._map, fromTiles=tgCities, armyAmount=tgCities[0].army, asPlayer=bot.general.player, tileAmountCutoff=1)
                        searchNegs.update(playerTilesNearCity)
                        defTile = bot.general
                        if targetCity and bot.board_analysis.intergeneral_analysis.bMap.raw[defTile.tile_index] > bot.board_analysis.intergeneral_analysis.bMap.raw[targetCity.tile_index]:
                            defTile = targetCity
                        cityDefContributions = []
                        for t in playerTilesNearCity:
                            contribution = BotCityOps._get_city_defense_tile_contribution(bot, t, tgCities[0], defTile, defTurns)
                            cityDefVal += contribution
                            cityDefContributions.append(f'{t.x},{t.y}:+{contribution}/{max(0, t.army - 1)}')
                            BotCityOps._log_city_defense_tile_contribution(bot, t, tgCities[0], defTile, defTurns, contribution)
                        bot.viewInfo.add_stats_line(f'new city capture plan tiles? cityDefVal {cityDefVal}')
                        logbook.info(
                            f'CITY_SAFETY_NEGS new-plan turn={bot._map.turn} cityDefVal={cityDefVal} targetCandidates={BotCityOps._format_city_safety_tiles(tgCities)} '
                            f'nearCityCount={len(playerTilesNearCity)} searchNegCount={len(searchNegs)} '
                            f'nearCityTiles={BotCityOps._format_city_safety_tiles(playerTilesNearCity)} '
                            f'searchNegs={BotCityOps._format_city_safety_tiles(searchNegs)} '
                            f'cityDefContributions={" | ".join(cityDefContributions)}'
                        )
                    else:
                        bot.viewInfo.add_stats_line(f'bypassing neut cities, 0 neut cities available :( cityDefVal {cityDefVal}')
                        return False

                defTile = bot.general
                if targetCity and bot.board_analysis.intergeneral_analysis.bMap.raw[defTile.tile_index] > bot.board_analysis.intergeneral_analysis.bMap.raw[targetCity.tile_index]:
                    defTile = targetCity
                attackNegs = set(searchNegs)
                attackNegs.update(bot.largePlayerTiles)
                logbook.info(
                    f'CITY_SAFETY_ATTACK_INPUT turn={bot._map.turn} defTile={defTile.x},{defTile.y}:p{defTile.player}:a{defTile.army}:vis{defTile.visible}:disc{defTile.discovered} '
                    f'threatTurns={threatTurns} defTurns={defTurns} distPenalty={distPenalty} enDistPenalty={enDistPenalty} '
                    f'generalContribution={generalContribution} cityContribution={cityContribution} cityDefVal={cityDefVal} '
                    f'largePlayerTileCount={len(bot.largePlayerTiles)} searchNegCount={len(searchNegs)} attackNegCount={len(attackNegs)} '
                    f'largePlayerTiles={BotCityOps._format_city_safety_tiles(bot.largePlayerTiles)} '
                    f'attackNegs={BotCityOps._format_city_safety_tiles(attackNegs)}'
                )
                risk = bot.win_condition_analyzer.get_approximate_attack_against(
                    [defTile],
                    inTurns=threatTurns,
                    asPlayer=bot.targetPlayer,
                    forceFogRisk=True,
                    negativeTiles=attackNegs)

                # We do this to try to prevent us from changing our mind about taking the city mid-round. We have to be pretty convinced we want to take it early in the round
                roundTimingOffset = threatTurns // 2
                risk += roundTimingOffset

                requiredDefenseArmy = risk + cityCost - cityDefVal
                turns, defValue = bot.win_condition_analyzer.get_dynamic_turns_visible_defense_against([defTile], defTurns, asPlayer=bot.general.player, minArmy=requiredDefenseArmy, negativeTiles=searchNegs)
                if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
                    logbook.info(
                        f'CITY_SAFETY_RESULT turn={bot._map.turn} riskAfterOffset={risk} roundTimingOffset={roundTimingOffset} '
                        f'requiredDefenseArmy={requiredDefenseArmy} defenseTurnsReturned={turns} defValue={defValue} '
                        f'searchNegCount={len(searchNegs)} searchNegs={BotCityOps._format_city_safety_tiles(searchNegs)}'
                    )

            armyBonusDefense = 1 * max(0, defTurns - cycleLeft)
            hackToEnsureCity = 30 if bot.was_allowing_neutral_cities_last_turn and bot.targetPlayerObj.tileCount > 60 else 0
            defAfterCity = defValue + cityDefVal + armyBonusDefense
            evenOrUpOnCities = bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer)
            if evenOrUpOnCities:
                # Tests/test_CityGather.py::CityGatherTests.test_should_not_take_city_with_incoming_threat:
                # when defending the GENERAL, gate on requiredDefenseArmy (the army we would
                # need to cover the incoming attack AND still pay cityCost for the city), not
                # bare risk. The old gate only asked 'can the attack beat the defense we can
                # gather' and never charged the ~46 army being spent on the neutral city, so it
                # declared a 46-cost city take 'safe' while a known 28a/21t enemy attack path
                # marched on the general and the defense gather was already short of the
                # requirement (56 vs 93). When defTile is the target city itself the check is
                # 'can we hold the city post-capture' - the spend converts into its garrison
                # (already credited via cityDefVal), so the bare-risk gate stays correct there.
                chargedGateApplies = defTile is bot.general or (targetCity is not None and defTile is not targetCity)
                cityBypassPrefix = f'BYPASS neut city {targetCity.x},{targetCity.y}' if targetCity is not None else 'BYPASS neut cities'
                if chargedGateApplies and requiredDefenseArmy > defValue + armyBonusDefense + hackToEnsureCity and risk > 5:
                    bot.is_blocking_neutral_city_captures = True
                    bot.viewInfo.add_stats_line(f'{cityBypassPrefix} danger {risk} in {threatTurns}t + cityCost {cityCost} -> required {requiredDefenseArmy} > {defValue + armyBonusDefense} ({defValue} + armyBonus {armyBonusDefense}, cityDefVal {cityDefVal}) and risk > 5 (defTurns {defTurns}, cycleLeft {cycleLeft}, distPenalty {distPenalty}, enDistPenalty {enDistPenalty}, rtOffs {roundTimingOffset})')
                    return False

                if risk > defAfterCity + hackToEnsureCity and risk > 5:
                    bot.is_blocking_neutral_city_captures = True
                    bot.viewInfo.add_stats_line(f'{cityBypassPrefix} danger {risk} in {threatTurns}t > {defAfterCity} ({defValue} + cityDefVal {cityDefVal}) and risk > 5, armyBonusDef {armyBonusDefense} (defTurns {defTurns}, cycleLeft {cycleLeft}, distPenalty {distPenalty}, enDistPenalty {enDistPenalty}, rtOffs {roundTimingOffset})')
                    return False

                if bot.is_blocking_neutral_city_captures:
                    bot.viewInfo.add_stats_line(f'bypassing neut cities due to is_blocking_neut_city_capt {bot.is_blocking_neutral_city_captures}')
                    return False

            if bot.defend_economy and (bot.targetPlayer == -1 or bot.opponent_tracker.even_or_up_on_cities(bot.targetPlayer)):
                bot.viewInfo.add_stats_line(f'bypassing neut cities due to defend_economy {bot.defend_economy}')
                return False

            if risk <= defAfterCity:
                bot.viewInfo.add_stats_line(f'ALLOW neut cities, danger {risk} in {threatTurns} <= {defAfterCity} ({defValue} + cityDefVal {cityDefVal}) (defTurns {defTurns}, cycleLeft {cycleLeft}, distPenalty {distPenalty}, enDistPenalty {enDistPenalty}, rtOffs {roundTimingOffset})')
            else:
                # Tests/test_CityGather.py::CityGatherTests.test_should_take_neutral_city_immediately_when_behind_on_cities:
                # DESPITE previously read as though an explicit commitment override had fired, but the
                # dominant reason can be that being behind on cities skipped the hard safety gates entirely.
                despiteReason = 'unknown'
                if not evenOrUpOnCities:
                    despiteReason = 'behind'
                elif hackToEnsureCity > 0 and risk <= defAfterCity + hackToEnsureCity:
                    despiteReason = 'sticky'
                elif risk <= 5:
                    despiteReason = 'lowrisk'
                bot.viewInfo.add_stats_line(f'ALLOW neut cities DESPITE ({despiteReason}) danger {risk} in {threatTurns} > {defAfterCity} ({defValue} + cityDefVal {cityDefVal}) (defTurns {defTurns}, cycleLeft {cycleLeft}, distPenalty {distPenalty}, enDistPenalty {enDistPenalty}, rtOffs {roundTimingOffset})')

        proactivelyTakeCity = BotCityOps.should_proactively_take_cities(bot) or forceNeutralCapture
        safeFromThreat = (
                bot.threat is None
                or bot.threat.threatType != ThreatType.Kill
                or bot.threat.threatValue <= bot.threat.turns
                or (bot.threat.turns > 6 and not bot.threat.path.start.tile.visible)
                or not bot.threat.path.tail.tile.isGeneral
                or BotCityOps._city_take_completes_before_kill_threat_lands(bot, targetCity, cityCost)
        )
        if not safeFromThreat:
            bot.viewInfo.add_info_line("Will not proactively take cities due to the existing threat....")
            proactivelyTakeCity = False
            if bot.threat.threatValue > cityCost // 2:
                forceNeutralCapture = False
                bot.force_city_take = False

        forceCityOffset = 0
        if bot.force_city_take or BotTargeting.is_player_spawn_cramped(bot, bot.shortest_path_to_target_player.length):
            forceCityOffset = 1

        targCities = 1

        targetPlayer = None
        if bot.targetPlayer != -1:
            targetPlayer = bot._map.players[bot.targetPlayer]

        if targetPlayer is not None:
            targCities = targetPlayer.cityCount

        cityTakeThreshold = targCities + forceCityOffset

        logbook.info(f'force_city_take {bot.force_city_take}, cityTakeThreshold {cityTakeThreshold}, targCities {targCities}')
        if bot.targetPlayer == -1 or bot._map.remainingPlayers <= 3 or bot.force_city_take:
            if (
                    targetPlayer is None
                    or (
                    (genPlayer.cityCount < cityTakeThreshold or proactivelyTakeCity)
                    and safeFromThreat
            )
            ):
                logbook.info("Didn't skip neut cities.")
                if forceNeutralCapture or targetPlayer is None or genPlayer.cityCount < cityTakeThreshold or bot.force_city_take or proactivelyTakeCity:
                    return True
                else:
                    logbook.info(
                        f"We shouldn't be taking more neutral cities, we're too defenseless right now.")
            else:
                logbook.info(
                        f"Skipped neut cities. in_gather_split(bot._map.turn) {bot.timings.in_gather_split(bot._map.turn)} and (player.cityCount < targetPlayer.cityCount {genPlayer.cityCount < targetPlayer.cityCount} or proactivelyTakeCity {proactivelyTakeCity}) and safeFromThreat {safeFromThreat}")
        return False

    @staticmethod
    def _city_take_completes_before_kill_threat_lands(
            bot: EklipZBot,
            targetCity: Tile | None,
            cityCost: int
    ) -> bool:
        """
        Tests/test_BotBehavior.py::test_should_take_neutral_city_instead_of_intercepting_distant_threat:
        A kill threat on the general that is still many turns out should not cause us to abandon a
        nearly-complete committed neutral city capture: the take finishes long before the threat can
        reach the general, leaving a reaction window to organize defense afterward. Without this, a
        barely-threshold Kill threat (threatValue > turns) suppresses the neutral city option even
        when the risk/defense analysis above explicitly allowed the capture DESPITE the danger, and
        a mediocre intercept then wins by default.

        Returns True only when the target city is part of the recently-updated committed capture
        plan, a friendly tile already holds enough army to finish the capture, and the threat lands
        strictly after the capture completes plus a defense reaction slack.
        """
        if (
                bot.threat is None
                or targetCity is None
                or targetCity not in bot.city_capture_plan_tiles
                or bot.city_capture_plan_last_updated < bot._map.turn - 2
        ):
            return False
        turnsToTake: int | None = None
        for tile in bot._map.players[bot.general.player].tiles:
            if tile.army >= cityCost:
                dist = bot._map.get_distance_between(tile, targetCity)
                if turnsToTake is None or dist < turnsToTake:
                    turnsToTake = dist
        if turnsToTake is None:
            return False
        completesBefore = bot.threat.turns > turnsToTake + 6
        if completesBefore:
            logbook.info(
                f'CITY_SAFETY_THREAT_TAKE_OK turn={bot._map.turn} targetCity={targetCity.x},{targetCity.y} '
                f'turnsToTake={turnsToTake} threatTurns={bot.threat.turns} threatValue={bot.threat.threatValue} '
                f'threatStart={bot.threat.path.start.tile}'
            )
        return completesBefore

    @staticmethod
    def get_city_contestation_all_in_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> typing.Tuple[Move | None, int, int, typing.List[GatherTreeNode]]:
        targets = list(bot.win_condition_analyzer.contestable_cities)

        negatives = defenseCriticalTileSet.copy()
        negatives.update(bot.win_condition_analyzer.defend_cities)

        if len(targets) == 0:
            targets = BotTargeting.get_target_player_possible_general_location_tiles_sorted(bot, elimNearbyRange=7, cutoffEmergenceRatio=0.5)[0:3]

        turns = bot.win_condition_analyzer.recommended_offense_plan_turns
        targetPlayerLocation = bot.win_condition_analyzer.target_player_location
        if targetPlayerLocation is not None and targetPlayerLocation.isGeneral and targetPlayerLocation in bot.win_condition_analyzer.contestable_cities:
            allInPlan = bot.win_condition_analyzer.our_best_attack_plan
            if allInPlan is not None:
                move = allInPlan.get_first_move()
                if move is not None:
                    bot.viewInfo.add_targeted_tile(targetPlayerLocation, TargetStyle.ORANGE, radiusReduction=-1)
                    bot.info(f'City Contest General Off {move} (val {allInPlan.gathered_army} turns {allInPlan.length})')
                    return move, allInPlan.gathered_army, allInPlan.length, allInPlan.root_nodes

        # Tests/test_CityGather.py::CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
        # Speculative fog-predicted cities in the contest set require the
        # army reserve above defense+fog risk at the prune check, and their
        # unsafe approach neighbors are excluded from the gather search so
        # the committed stack cannot route through a cave/wall approach.
        # A speculative target with no safe approach is dropped entirely.
        speculativeReserve = 0
        contestSafetyNegs: typing.Set[Tile] = set()
        safeTargets: typing.List[Tile] = []
        for t in targets:
            reserve = get_predicted_city_army_reserve(t)
            if reserve > 0:
                safeApproaches = get_safe_predicted_city_approaches(bot._map, t)
                if len(safeApproaches) == 0:
                    logbook.info(
                        f'CITY_CONTEST_ALLIN_REJECT target={t} reason=no_safe_approaches '
                        f'reserve={reserve} turn={bot._map.turn}')
                    continue
                speculativeReserve = max(speculativeReserve, reserve)
                contestSafetyNegs.update(
                    {n for n in t.movable if not n.isObstacle and not n.isNotPathable} - safeApproaches)
            safeTargets.append(t)
        targets = safeTargets
        if len(targets) == 0:
            return None, 0, 0, []

        gatherSearchNegatives = defenseCriticalTileSet.copy()
        gatherSearchNegatives.update(contestSafetyNegs)

        move, valGathered, gatherTurns, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
            bot,
            targets,
            maxTime=0.05,
            gatherTurns=turns,
            maximizeArmyGatheredPerTurn=True,
            useTrueValueGathered=True,
            negativeSet=gatherSearchNegatives)

        if gatherNodes:
            prunedGatherTurns, sumPruned, prunedGatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                gatherNodes,
                minArmy=1,
                searchingPlayer=bot.general.player,
                teams=bot.teams,
                additionalIncrement=0,
                preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                viewInfo=bot.viewInfo)

            rootGatheredTiles = [n.tile for n in prunedGatherNodes]
            predictedTurns, predictedDefenseVal = bot.win_condition_analyzer.get_dynamic_turns_visible_defense_against(rootGatheredTiles, prunedGatherTurns, prunedGatherNodes[0].tile.player)
            fogRisk = bot.opponent_tracker.get_approximate_fog_army_risk(bot.targetPlayer, inTurns=0)
            if sumPruned < predictedDefenseVal + fogRisk + speculativeReserve:
                return None, 0, 0, []

            numCaptures = BotGatherOps.get_number_of_captures_in_gather_tree(bot, prunedGatherNodes)

            if sumPruned / max(1, prunedGatherTurns - numCaptures) > 3 * bot.player.standingArmy / bot.player.tileCount - 1:
                if len(prunedGatherNodes) > 0:
                    move = BotGatherOps.get_tree_move_default(bot, gatherNodes)

                for tile in targets:
                    bot.viewInfo.add_targeted_tile(tile, TargetStyle.ORANGE, radiusReduction=-1)

                if move is not None:
                    bot.info(f'City Contest Off {move} (val {valGathered}/p{sumPruned} turns {gatherTurns}/p{prunedGatherTurns})')

                return move, sumPruned, prunedGatherTurns, prunedGatherNodes

        return None, 0, 0, []

    @staticmethod
    def get_city_preemptive_defense_move(bot: EklipZBot, defenseCriticalTileSet: typing.Set[Tile]) -> Move | None:
        if BotStateQueries.is_still_ffa_and_non_dominant(bot):
            return None

        sketchyOutOfPlayThresh = bot.player.standingArmy // 6
        sketchyCities = [c for c in bot.win_condition_analyzer.defend_cities]
        targets = list(bot.win_condition_analyzer.defend_cities)

        if len(sketchyCities) > 0:
            sketchyLargeArmyCities = [c for c in sketchyCities if c.army > sketchyOutOfPlayThresh // 4]
            if len(sketchyLargeArmyCities) > 0:
                sketchyLargeArmyCities = sketchyCities
            sketchyArmy = 0
            for t in sketchyCities:
                sketchyArmy += t.army - 1

            if sketchyArmy > sketchyOutOfPlayThresh and bot.sketchiest_potential_inbound_flank_path is not None:
                furthestCity = max(sketchyLargeArmyCities, key=lambda c: bot.board_analysis.intergeneral_analysis.aMap.raw[c.tile_index])
                furthestDist = bot.board_analysis.intergeneral_analysis.aMap.raw[furthestCity.tile_index]
                fogDist = bot.board_analysis.intergeneral_analysis.aMap.raw[bot.sketchiest_potential_inbound_flank_path.tail.tile.tile_index]

                if fogDist <= furthestDist:
                    negs = defenseCriticalTileSet.copy()
                    negs.update(sketchyCities)
                    with bot.perf_timer.begin_move_event('city preemptive flank defense get_flank_vision_defense_move'):
                        flankDefenseMove = BotDefense._get_flank_vision_defense_move_internal(bot, bot.sketchiest_potential_inbound_flank_path, negs, atDist=furthestDist)
                    if flankDefenseMove is not None:
                        bot.info(f'Flank defense {str(flankDefenseMove)}')
                        return flankDefenseMove
                    else:
                        bot.viewInfo.add_info_line(f'There was a flank risk, but we didnt find a flank defense move...?')

        wouldStillBeAheadIfOppTakesCity = bot.opponent_tracker.winning_on_economy(byRatio=1.02, offset=-33)

        turnsLeft = bot.timings.get_turns_left_in_cycle(bot._map.turn)
        turnCutoffLowEcon = int(bot.shortest_path_to_target_player.length * 1.0)
        turnCutoffHighEcon = int(bot.shortest_path_to_target_player.length * 0.4)
        if turnsLeft <= turnCutoffHighEcon:
            bot.viewInfo.add_info_line(f'bypassing preemptive city defense t{turnsLeft}/{turnCutoffHighEcon} (high econ)')
            return None

        if turnsLeft <= turnCutoffLowEcon and not wouldStillBeAheadIfOppTakesCity:
            bot.viewInfo.add_info_line(f'bypassing preemptive city defense t{turnsLeft}/{turnCutoffLowEcon} due to not winning by that much')
            return None

        negs = defenseCriticalTileSet.copy()

        negs.update(targets)
        negs.update(bot.cityAnalyzer.owned_contested_cities)

        # tilesFarFromUs = [t for t in bot.player.tiles if t not in bot.tiles_gathered_to_this_cycle and bot.territories.territoryTeamDistances[bot.targetPlayerObj.team].raw[t.tile_index] < 2 and t.army < 5]
        # for t in tilesFarFromUs:
        #     bot.viewInfo.evaluatedGrid[t.x][t.y] = 100
        #     negs.add(t)

        newTargets = set()
        # for t in targets:
        #     negs.add(t)
        #     tiles = BotStateQueries.get_n_closest_team_tiles_near(bot, [t], bot.targetPlayer, distance=max(1, bot.board_analysis.inter_general_distance // 7), limit=5, includeNeutral=False)
        #     if len(tiles) < 1:
        #         tiles = BotStateQueries.get_n_closest_team_tiles_near(bot, [t], bot.targetPlayer, distance=max(2, bot.board_analysis.inter_general_distance // 5), limit=5, includeNeutral=True)
        #     if len(tiles) < 1:
        #         tiles = [t]
        #
        #     negs.update(BotStateQueries.get_n_closest_team_tiles_near(bot, [t], bot.general.player, distance=max(2, bot.board_analysis.inter_general_distance // 5), limit=5, includeNeutral=False))
        #
        #     newTargets.update(tiles)

        if bot.board_analysis.central_defense_point is not None:
            newTargets.add(bot.board_analysis.central_defense_point)
        else:
            newTargets.update(bot.defensive_spanning_tree)

        bot.viewInfo.add_targeted_tiles_with_legend(newTargets, 'city pre-def gath targets', TargetStyle.BLUE, radiusReduction=-3)

        bonusTurns = 5 if bot.defend_economy else 0
        gathTurns = min(turnsLeft, bot.win_condition_analyzer.recommended_city_defense_plan_turns + bonusTurns) if bot.win_condition_analyzer.recommended_city_defense_plan_turns > 0 else turnsLeft

        move, valGathered, gatherTurns, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
            bot,
            [t for t in newTargets],
            maxTime=0.05,
            gatherTurns=gathTurns,
            useTrueValueGathered=True,
            priorityMatrix=BotGatherOps.get_gather_tiebreak_matrix(bot, includeExpansionPlan=False),
            negativeSet=negs)

        numCaptures = BotGatherOps.get_number_of_captures_in_gather_tree(bot, gatherNodes)

        if valGathered / max(1, gatherTurns - numCaptures) < bot.player.standingArmy / bot.player.tileCount:
            cycleTurns = min(turnsLeft, 10)
            # cycleTurns = max(bot.win_condition_analyzer.recommended_city_defense_plan_turns + 1, cycleTurns)
            bot.info(f'searching longer city preemptive def {cycleTurns}t, {gathTurns}t had {valGathered:.0f} in {gatherTurns}t')
            move, valGathered, gatherTurns, gatherNodes = BotGatherOps.get_gather_to_target_tiles(
                bot,
                [t for t in newTargets],
                maxTime=0.05,
                gatherTurns=cycleTurns,
                useTrueValueGathered=True,
                priorityMatrix=BotGatherOps.get_gather_tiebreak_matrix(bot, includeExpansionPlan=False),
                negativeSet=negs)

            if gatherNodes is not None:
                prunedGatherTurns, sumPruned, prunedGatherNodes = Gather.prune_mst_to_max_army_per_turn_with_values(
                    gatherNodes,
                    minArmy=1,
                    searchingPlayer=bot.general.player,
                    teams=bot.teams,
                    additionalIncrement=0,
                    preferPrune=bot.expansion_plan.preferred_tiles if bot.expansion_plan is not None else None,
                    viewInfo=bot.viewInfo)

                if prunedGatherNodes is not None and len(prunedGatherNodes) > 0:
                    move = BotGatherOps.get_tree_move_default(bot, gatherNodes)
                    valGathered = sumPruned
                    gatherTurns = prunedGatherTurns
                    gatherNodes = prunedGatherNodes

        for tile in bot.win_condition_analyzer.defend_cities:
            bot.viewInfo.add_targeted_tile(tile, TargetStyle.WHITE, radiusReduction=3)

        if move is not None:
            if gatherNodes is not None:
                def valFunc(tile, tuple):
                    return 0 - tile.army

                bot.curPath = MoveListPath(Gather.get_tree_moves(
                    gatherNodes,
                    valFunc,
                    ))
            bot.info(f'C preDef {move} - {valGathered} in turns {gatherTurns}/{bot.win_condition_analyzer.recommended_city_defense_plan_turns}')

        return move


BM.BotCityOps = BotCityOps
