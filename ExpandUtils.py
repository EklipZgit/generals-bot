import logbook
import time
import typing
from dataclasses import dataclass

import DebugHelper
import KnapsackUtils
import SearchUtils
from Algorithms import TileIslandBuilder, TileIsland
from Behavior.ArmyInterceptor import NEUTRAL_CAP_VALUE, TARGET_CAP_VALUE, InterceptionOptionInfo, ThreatBlockInfo, ArmyInterception
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from BehaviorAlgorithms.LaunchPlanOption import FogInterceptLaunchOption, LaunchPlanOption
from BehaviorAlgorithms.WrpHuntOption import WrpHuntOption
from BoardAnalyzer import BoardAnalyzer
from Gather import GatherCapturePlan
from Interfaces.MapMatrixInterface import EmptyTileSet, TileSet
from MapMatrix import MapMatrix
from Models import Move
from Interfaces import TilePlanInterface, MapMatrixInterface
from Path import Path, MoveListPath
from PerformanceTimer import PerformanceTimer
from SearchUtils import breadth_first_foreach, count, where
from ViewInfo import PathColorer, ViewInfo
from base.client.map import Tile, MapBase


USE_DEBUG_LOGGING = False
# Single source of truth lives in BehaviorAlgorithms.IterativeExpansion
# (ITERATIVE_EXPANSION_EN_CAP_VAL). IterativeExpansion cannot import ExpandUtils back -
# ExpandUtils -> ArmyInterceptor -> Strategy -> WinConditionAnalyzer -> IterativeExpansion
# is already a dependency chain - so the alias must live on this side.
ENEMY_TILE_CAP_VALUE = ITERATIVE_EXPANSION_EN_CAP_VAL


def _format_plan_first_move_for_log(plan: TilePlanInterface | None) -> str:
    if plan is None:
        return 'None'
    move = plan.get_first_move()
    if move is None:
        return 'None'
    return f'{move.source}->{move.dest} srcArmy={move.source.army} destPlayer={move.dest.player} destArmy={move.dest.army}'


def _format_plan_tile_sequence_for_log(
        plan: TilePlanInterface | None,
        friendlyPlayers: typing.List[int],
        targetPlayers: typing.List[int]
) -> str:
    if plan is None:
        return 'None'
    return '[' + ', '.join(
        _format_plan_tile_for_log(tile, friendlyPlayers, targetPlayers)
        for tile in plan.tileList
    ) + ']'


def _format_plan_tile_set_for_log(
        plan: TilePlanInterface | None,
        friendlyPlayers: typing.List[int],
        targetPlayers: typing.List[int]
) -> str:
    if plan is None:
        return 'None'
    return '[' + ', '.join(
        _format_plan_tile_for_log(tile, friendlyPlayers, targetPlayers)
        for tile in sorted(plan.tileSet, key=lambda t: (t.y, t.x))
    ) + ']'


def _format_plan_tile_for_log(
        tile: Tile,
        friendlyPlayers: typing.List[int],
        targetPlayers: typing.List[int]
) -> str:
    if tile.player in friendlyPlayers:
        kind = 'friendly'
    elif tile.player in targetPlayers:
        kind = 'enemy'
    elif tile.player < 0:
        kind = 'neutral'
    else:
        kind = 'other'
    ownership = 'vis' if tile.visible else 'hid'
    return f'{tile.x},{tile.y}:p{tile.player}:a{tile.army}:{ownership}'


def _format_tile_coords_for_log(tile: Tile | None) -> str:
    if tile is None:
        return 'None'
    x = getattr(tile, 'x', '?')
    y = getattr(tile, 'y', '?')
    player = getattr(tile, 'player', '?')
    army = getattr(tile, 'army', '?')
    return f'{x},{y}:p{player}:a{army}'


def _format_tile_collection_for_log(tiles: typing.Iterable[Tile] | None) -> str:
    if tiles is None:
        return 'None'
    tile_list = list(tiles)
    if len(tile_list) == 0:
        return '[]'
    ordered = sorted(
        tile_list,
        key=lambda t: (
            getattr(t, 'y', -1),
            getattr(t, 'x', -1),
            getattr(t, 'player', -1),
            getattr(t, 'army', -1)))
    return '[' + ', '.join(_format_tile_coords_for_log(tile) for tile in ordered) + ']'


def _format_no_first_move_plan_details(planOption: TilePlanInterface) -> str:
    details = [
        f'type={type(planOption).__name__}',
        f'len={planOption.length}',
        f'delay={planOption.requiredDelay}',
        f'econ={planOption.econValue}',
        f'tileList={_format_tile_collection_for_log(planOption.tileList)}',
        f'tileSet={_format_tile_collection_for_log(planOption.tileSet)}',
    ]

    if isinstance(planOption, InterceptionOptionInfo):
        details.extend([
            f'path={planOption.path}',
            f'pathFirst={planOption.path.get_first_move()}',
            f'pathTiles={_format_tile_collection_for_log(planOption.path.tileList)}',
            f'damageBlocked={planOption.damage_blocked}',
            f'interceptRemaining={planOption.intercepting_army_remaining}',
            f'recaptureTurns={planOption.recapture_turns}',
            f'bestCaseInterceptMoves={planOption.best_case_intercept_moves}',
            f'worstCaseInterceptMoves={planOption.worst_case_intercept_moves}',
            f'friendlyArmyReachingIntercept={planOption.friendly_army_reaching_intercept}',
        ])
        if planOption.intercept is not None:
            details.extend([
                f'interceptTarget={_format_tile_coords_for_log(planOption.intercept.target_tile)}',
                f'interceptThreatCount={len(planOption.intercept.threats)}',
            ])

    if hasattr(planOption, 'gather_target'):
        details.append(f'gatherTarget={_format_tile_coords_for_log(getattr(planOption, "gather_target", None))}')
    if hasattr(planOption, 'approximate_capture_tiles'):
        details.append(
            f'approxCaptureTiles={_format_tile_collection_for_log(getattr(planOption, "approximate_capture_tiles", None))}')
    if hasattr(planOption, 'root_nodes'):
        rootNodes = getattr(planOption, 'root_nodes', None)
        details.append(f'rootNodeCount={len(rootNodes) if rootNodes is not None else 0}')
        if rootNodes:
            details.append(
                'rootTiles=' + _format_tile_collection_for_log(node.tile for node in rootNodes))
    if hasattr(planOption, 'gathered_army'):
        details.append(f'gatheredArmy={getattr(planOption, "gathered_army")}')
    if hasattr(planOption, 'gather_turns'):
        details.append(f'gatherTurns={getattr(planOption, "gather_turns")}')
    if hasattr(planOption, 'gather_capture_points'):
        details.append(f'gatherCapturePoints={getattr(planOption, "gather_capture_points")}')
    if hasattr(planOption, 'has_more_moves'):
        details.append(f'hasMoreMoves={getattr(planOption, "has_more_moves")}')

    return ' '.join(details)


def _plan_captures_city(plan: TilePlanInterface, friendlyPlayers: typing.List[int]) -> bool:
    for tile in plan.tileSet:
        if tile.isCity and tile.player not in friendlyPlayers:
            return True
    return False


@dataclass(slots=True)
class CaptureCounts:
    """Capture accounting for a round plan; city counts are included in the physical enemy/neutral totals."""
    turns_used: int
    enemy_captured: int
    neutral_captured: int
    enemy_cities_captured: int
    neutral_cities_captured: int
    enemy_capture_value_equivalents: int
    visited: typing.Set[Tile]


class RoundPlan(object):
    def __init__(
            self,
            enTilesCaptured: int,
            neutTilesCaptured: int,
            selectedOption: TilePlanInterface | None,
            allOptions: typing.List[TilePlanInterface],
            turn: int,
            enCityTilesCaptured: int = 0,
            neutCityTilesCaptured: int = 0,
            enemyCaptureValueEquivalents: int | None = None,
    ):
        self.turns_used: int = 0
        self.en_tiles_captured: int = enTilesCaptured
        self.neut_tiles_captured: int = neutTilesCaptured
        self.en_city_tiles_captured: int = enCityTilesCaptured
        self.neut_city_tiles_captured: int = neutCityTilesCaptured
        self.enemy_capture_value_equivalents: int = enTilesCaptured if enemyCaptureValueEquivalents is None else enemyCaptureValueEquivalents
        self.selected_option: TilePlanInterface = selectedOption
        self.all_paths: typing.List[TilePlanInterface] = allOptions
        self.plan_tiles: typing.Set[Tile] = set()
        self.calculated_turn: int = turn
        # self.preferred_tiles: typing.Set[Tile] = set()
        # self.blocking_tiles: typing.Set[Tile] = set()
        # self.intercept_waiting: typing.List[InterceptionOptionInfo] = []
        # """Tiles who are part of the required plan, but which have a required delay on them."""

        self.includes_intercept: bool = False
        cumulativeValue = 0.0
        for selectedOption in allOptions:
            cumulativeValue += selectedOption.econValue
            self.turns_used += selectedOption.length
            self.plan_tiles.update(selectedOption.tileSet)

        self.cumulative_econ_value: float = cumulativeValue


# Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_threat_adjacent_to_vacated_tile:
# A plan that leaves one of its tiles (a vacated source or a thinly-held new
# capture) sitting next to an enemy stack that can recapture it in a single
# efficient move is worth less than its raw econ: the opponent gains ~2 econ
# for 1 move, a tempo loss we spent 2+ moves to create. These helpers price
# that exposure at -1 per efficiently-recapturable plan tile, with the plan's
# final tile compared against its end-of-plan army instead of the flat
# threshold so a big finishing stack is not falsely flagged vulnerable.
def get_enemy_recapture_penalty(
        map: MapBase,
        planTiles: typing.AbstractSet[Tile],
        finalTile: Tile | None,
        finalArmyRemaining: int,
        searchingPlayer: int,
        enemyNeighborsByTile: dict[Tile, tuple[Tile, ...]] | None = None) -> float:
    """
    Counts the enemy-recapture exposure of a round-plan option's tile set.

    For each plan tile bordered by an enemy tile that is NOT itself in the
    plan, an enemy stack of army >= 3 can recapture it in one efficient move.
    Each affected plan tile is penalized at most once no matter how many
    qualifying enemies border it, and each enemy stack can penalize at most
    (army - 1) // 2 distinct plan tiles: every recapture costs the enemy ~2
    army (one left behind on the recaptured tile plus the defender killed),
    so a stack stops being an efficient recapturer once it would drop below 3.

    finalTile/finalArmyRemaining implement the end-of-plan relaxation: the
    plan's last tile holds the leftover army instead of ~1, so it is only
    vulnerable when enemyArmy > finalArmyRemaining + 1. A stack that can pay
    that defenders' price keeps chaining through the rest of the vacated
    plan: taking the final tile leaves enemyArmy - remaining - 1 on it, which
    supports (enemyArmy - remaining - 2) // 2 further captures, so the final
    branch's total exposure is 1 + (enemyArmy - remaining - 2) // 2 plan
    tiles, capped at the plan size. Each enemy stack commits to whichever
    branch loses us more tiles - it cannot recapture the same tiles twice.
    Pass finalTile=None to apply the uniform rule to every tile.
    """
    enemyThreats: typing.Dict[Tile, typing.List[Tile]] = {}
    if enemyNeighborsByTile is None:
        for planTile in planTiles:
            for adj in planTile.movable:
                # army < 3 stacks could never fund a recapture anyway
                # (recaptureBudget <= 0 below), so excluding them here is exact.
                if adj.player < 0 or adj.army < 3 or adj in planTiles or map.is_tile_on_team_with(adj, searchingPlayer):
                    continue
                enemyThreats.setdefault(adj, []).append(planTile)
    else:
        # Precomputed per-tile enemy 3+ neighbors (already team/army filtered).
        for planTile in planTiles:
            for adj in enemyNeighborsByTile.get(planTile, ()):
                if adj not in planTiles:
                    enemyThreats.setdefault(adj, []).append(planTile)
    if not enemyThreats:
        return 0.0

    penalty = 0.0
    penalizedTiles: typing.Set[Tile] = set()
    finalTileConsumed = False
    for enemy in sorted(enemyThreats.keys(), key=lambda t: t.tile_index):
        recaptureBudget = (enemy.army - 1) // 2
        if recaptureBudget <= 0:
            continue
        adjacentPlanTiles = enemyThreats[enemy]
        nonFinalTiles = [
            planTile
            for planTile in sorted(adjacentPlanTiles, key=lambda t: t.tile_index)
            if planTile is not finalTile and planTile not in penalizedTiles]
        # Branch 1: the stack ignores the plan-final tile and recaptures
        # adjacent ~1-army plan tiles directly, one per ~2 army spent.
        unitsWithoutFinal = min(recaptureBudget, len(nonFinalTiles))
        # Branch 2: the stack first pays the final tile's real defenders
        # (remaining + 1), then its leftover chain-recaptures through the rest
        # of the vacated plan. The final tile can only be lost once, so only
        # the first threatening stack may take this branch.
        unitsWithFinal = 0
        if (finalTile is not None and finalTile in adjacentPlanTiles
                and not finalTileConsumed
                and enemy.army > finalArmyRemaining + 1):
            chainTotal = 1 + (enemy.army - finalArmyRemaining - 2) // 2
            unitsWithFinal = min(chainTotal, len(planTiles))
        if unitsWithFinal > unitsWithoutFinal:
            units = unitsWithFinal
            finalTileConsumed = True
            # One of the chain's units is the final tile itself.
            consumedNonFinal = units - 1
        else:
            units = unitsWithoutFinal
            consumedNonFinal = units
        if units <= 0:
            continue
        penalty += units
        for planTile in nonFinalTiles[:consumedNonFinal]:
            penalizedTiles.add(planTile)
    return penalty


def get_tile_plan_recapture_penalty(
        map: MapBase,
        plan: TilePlanInterface,
        searchingPlayer: int) -> float:
    """
    Convenience wrapper of get_enemy_recapture_penalty for TilePlanInterface
    plans. Path exposes its exact end-of-plan army via Path.value.
    GatherCapturePlan's final tile is its last move's destination and its
    remaining army is estimated as gathered minus capture costs (the +1
    refunds the final capture's win-by-1 margin, which stays on the tile
    rather than being spent). Other plan types only get the uniform
    per-tile rule.
    """
    finalTile: Tile | None = None
    finalArmyRemaining = 0
    if isinstance(plan, LaunchPlanOption):
        # A launch option's projected follow-up captures are not concrete tiles; price
        # recapture exposure on the real route exactly like its underlying Path (the
        # end-of-plan army relaxation uses the route's own remaining army).
        plan = plan.path
    if isinstance(plan, Path):
        tileList = plan.tileList
        # value <= 0 means armyRemaining was never computed (eg MoveListPath
        # leaves it unset) - a real path cannot end with 0 army, so treat it
        # as unknown and apply the uniform per-tile rule rather than flagging
        # the final tile vulnerable to any enemy 2+.
        if len(tileList) > 0 and plan.value > 0:
            finalTile = tileList[-1]
            finalArmyRemaining = int(plan.value)
    elif isinstance(plan, GatherCapturePlan):
        if plan.value_func is not None:
            for move in reversed(plan.get_move_list()):
                if move is not None:
                    finalTile = move.dest
                    break
        if plan.approximate_capture_tiles:
            captureCost = sum(t.army + 1 for t in plan.approximate_capture_tiles)
            finalArmyRemaining = max(0, plan.gathered_army - captureCost + 1)
        else:
            finalArmyRemaining = max(0, plan.gathered_army)
    return get_enemy_recapture_penalty(map, plan.tileSet, finalTile, finalArmyRemaining, searchingPlayer)


def get_round_plan_with_expansion(
        map: MapBase,
        searchingPlayer: int,
        targetPlayer: int,
        turns: int,
        boardAnalysis: BoardAnalyzer,
        territoryMap: MapMatrixInterface[int],
        tileIslands: TileIslandBuilder,
        negativeTiles: typing.Set[Tile] = None,
        leafMoves: typing.Union[None, typing.List[Move]] = None,
        viewInfo: ViewInfo = None,
        valueFunc=None,
        priorityFunc=None,
        initFunc=None,
        skipFunc=None,
        boundFunc=None,
        allowLeafMoves=True,
        useLeafMovesFirst: bool = False,
        calculateTrimmable=True,
        singleIterationPathTimeCap=0.03,
        forceNoGlobalVisited: bool = True,
        forceGlobalVisitedStage1: bool = False,
        useIterativeNegTiles: bool = False,
        allowGatherPlanExtension=False,
        includeExpansionSearch: bool = True,
        alwaysIncludeNonTerminatingLeavesInIteration=False,
        smallTileExpansionTimeRatio: float = 1.0,
        lengthWeightOffset: float = -0.3,
        time_limit=0.2,
        useCutoff: bool = True,
        bonusCapturePointMatrix: MapMatrixInterface[float] | None = None,
        colors: typing.Tuple[int, int, int] = (235, 240, 50),
        additionalOptionValues: typing.List[TilePlanInterface] | None = None,
        includeExtraGenAndCityArmy: bool = False,
        threatBlockingTiles: typing.Dict[Tile, ThreatBlockInfo] | None = None,
        perfTimer: PerformanceTimer | None = None,
        skipKnapsacking: bool = False,
) -> RoundPlan:
    """
    Does 3 phases of knapsacking expansion paths:
    First, large tile plans.
    Second, small tile expansion plans.
    Third, adds all unused leafmove tiles into the path list and knapsacks.

    @param additionalOptionValues: list(approxEconValue, approxTurns, path)
    @param includeExpansionSearch: use the (legacy, soon...?) expansion planner?
    @param skipKnapsacking: if True, bypass cross/non-cross knapsacking (FlowExpansion already handled it)
    """
    if additionalOptionValues:
        additionalOptionValues = [v for v in additionalOptionValues if v.requiredDelay + v.length <= turns]

    if perfTimer is None:
        perfTimer = PerformanceTimer()
        perfTimer.begin_move(map.turn)

    if leafMoves:
        leafMoves = [m for m in leafMoves if m.source.player == searchingPlayer and m.source.army > 1]

    logEntries = []
    try:

        with perfTimer.begin_move_event('pre-exp-search'):
            startTime = time.perf_counter()

            if turns <= 0:
                raise AssertionError(f"turns {turns} <= 0 in optimal_expansion...")

            # if turns > 30:
            #     logEntries.append(f"turns {turns} < 30 in optimal_expansion... Setting to 30")
            #     turns = 30

            paths = []

            # if turns < 8:
            #     valPerTurnCutoff = 0.0
            #     valPerTurnCutoffScaledown = 0.3

            originalNegativeTiles = negativeTiles
            negativeTiles = negativeTiles.copy()
            realCapMat = bonusCapturePointMatrix
            realNegs = negativeTiles
            teams = MapBase.get_teams_array(map)
            targetPlayers = [p for p, t in enumerate(teams) if teams[targetPlayer] == t]
            friendlyPlayers = [p for p, t in enumerate(teams) if teams[searchingPlayer] == t]
            remainingTurns = turns

            enemyDistMap = boardAnalysis.intergeneral_analysis.bMap
            generalDistMap = boardAnalysis.intergeneral_analysis.aMap

            enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 3
            if turns < 12:
                enemyDistPenaltyPoint -= 1
            if turns < 8:
                enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 4
            if turns < 5:
                enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 6
            if turns < 3:
                enemyDistPenaltyPoint = 0

            # if len(sortedTiles) < 5:
            #    logEntries.append("Only had {} tiles to play with, switching cutoffFactor to full...".format(len(sortedTiles)))
            #    cutoffFactor = fullCutoff
            # logStuff = True
            # if player.tileCount > 70 or turns > 25:
            #     logEntries.append("Not doing algorithm logging for expansion due to player tilecount > 70 or turn count > 25")
            #     logStuff = False
            logStuff = DebugHelper.IS_DEBUGGING
            # logStuff = True

            # Switch this up to use more tiles at the start, just removing the first tile in each path at a time. Maybe this will let us find more 'maximal' paths?
            def postPathEvalFunction(path: TilePlanInterface, negativeTiles: typing.Set[Tile]) -> float:
                if isinstance(path, Path) and path.econValue == 0.0:
                    value = 0.0
                    last = path.start.tile
                    # if bonusCapturePointMatrix:
                    #     value += bonusCapturePointMatrix[path.start.tile]
                    nextNode = path.start.next
                    while nextNode is not None:
                        tile = nextNode.tile
                        val = _get_tile_path_value(map, tile, last, negativeTiles, targetPlayers, searchingPlayer, enemyDistMap, generalDistMap, territoryMap, enemyDistPenaltyPoint, realCapMat)
                        value += val

                        last = tile
                        nextNode = nextNode.next

                    path.econValue = value
                # Tests/test_Expansion.py::ExpansionTests.test_should_capture_enemy_threat_adjacent_to_vacated_tile:
                # Every round-plan option's selection value pays the
                # enemy-recapture exposure penalty so a plan that hands the
                # opponent an efficient 1-move recapture loses to an
                # equally-priced safe option. path.econValue itself stays raw
                # (options are shared/reused) - the penalty is computed fresh
                # here on every evaluation.
                return path.econValue - get_tile_plan_recapture_penalty(map, path, searchingPlayer)

            pathsCrossingTiles: typing.Dict[Tile, typing.List[Path]] = {}

            tryAvoidSet: typing.Set[Tile] = negativeTiles.copy()

            defaultNoPathValue = (0, None)

            multiPathDict: typing.Dict[Tile, typing.Dict[int, typing.Tuple[float, Path]]] = {}
            """Contains the current max value path per distance per start tile"""

            alwaysIncludes = []
            includeForGath: typing.List[Move] = []

            if additionalOptionValues is not None:
                logEntries.append(f"Beginning additional option inclusion.... elapsed {time.perf_counter() - startTime:.4f}")
                addlPaths = additionalOptionValues

                # counts = {}
                # UnitTests/test_fix_expandutils_zerodiv.py::ExpandUtilsZeroDivRegressionTests:
                # additionalOptionValues entries can legitimately have length == 0 (a Path with a
                # single tile has length == tiles - 1 == 0, eg an in-place/stay option), so divide
                # by max(length, 1) per the econ-per-turn convention used throughout
                # BotModules/BotExpansionOps.py instead of crashing with ZeroDivisionError.
                for option in sorted(addlPaths, key=lambda p: p.econValue / max(p.length, 1), reverse=True):
                    # for tile in path.tileList:
                    #     count = counts.get(tile, 0)
                    #     counts[tile] = count + 1
                    optType = 'unk'
                    if isinstance(option, ArmyInterception):
                        optType = 'int'
                    elif isinstance(option, Path):
                        optType = 'path'
                    elif isinstance(option, GatherCapturePlan):
                        optType = 'gcp'
                    logEntries.append(f'including {optType} opt: {option}')

                    _try_include_alt_sourced_path(
                        map,
                        searchingPlayer,
                        defaultNoPathValue,
                        multiPathDict,
                        negativeTiles,
                        option,
                        paths,
                        pathsCrossingTiles,
                        postPathEvalFunction,
                        tryAvoidSet,
                        useIterativeNegTiles=False,
                        baseValueOverride=option.econValue,
                        turnOverride=option.length,
                        logEntries=logEntries,
                        viewInfo=viewInfo)
                logEntries.append(f"Completed additional option inclusion.... elapsed {time.perf_counter() - startTime:.4f}")

            # expansionGather = greedy_backpack_gather(map, tilesLargerThanAverage, turns, None, valueFunc, baseCaseFunc, skipTiles, None, searchingPlayer, priorityFunc, skipFunc = None)
            if allowLeafMoves and leafMoves is not None:
                if useLeafMovesFirst:
                    logEntries.append(f"Allowing leafMoves FIRST as part of optimal expansion.... elapsed {time.perf_counter() - startTime:.4f}")
                    _include_leaf_moves_in_exp_plan(
                        allowGatherPlanExtension=allowGatherPlanExtension,
                        alwaysIncludes=alwaysIncludes,
                        defaultNoPathValue=defaultNoPathValue,
                        includeForGath=includeForGath,
                        leafMoves=leafMoves,
                        map=map,
                        multiPathDict=multiPathDict,
                        negativeTiles=negativeTiles,
                        paths=paths,
                        pathsCrossingTiles=pathsCrossingTiles,
                        postPathEvalFunction=postPathEvalFunction,
                        searchingPlayer=searchingPlayer,
                        targetPlayers=targetPlayers,
                        tryAvoidSet=tryAvoidSet,
                        useIterativeNegTiles=useIterativeNegTiles,
                        skipNeutrals=True,
                        logEntries=logEntries)
                elif bonusCapturePointMatrix is not None:
                    bonusCapturePointMatrix = bonusCapturePointMatrix.copy()
                    negativeTiles = realNegs.copy()
                    for lm in leafMoves:
                        cost = 0.1
                        if lm.dest.player != -1:
                            cost = 0.2
                        bonusCapturePointMatrix.raw[lm.source.tile_index] -= cost
                        bonusCapturePointMatrix.raw[lm.dest.tile_index] -= cost
                        # negativeTiles.add(lm.source)
                        # negativeTiles.add(lm.dest)

            if allowGatherPlanExtension:
                with perfTimer.begin_move_event(f"gather extension to borders"):
                    addlPaths = _execute_expansion_gather_to_borders(
                        map,
                        [t.dest for t in includeForGath if t.source not in negativeTiles and t.dest not in negativeTiles],
                        3,
                        preferNeutral=True,
                        negativeTiles=negativeTiles,
                        searchingPlayer=searchingPlayer,
                    )

                counts = {}
                for path in addlPaths:
                    for tile in path.tileList:
                        counts[tile.tile_index] = counts.get(tile.tile_index, 0) + 1

                addlPaths = [p for p in sorted(addlPaths, key=lambda p: sum([counts[t.tile_index] for t in p.tileList]))]

                for path in addlPaths:
                    if SearchUtils.any_where(path.tileList, lambda t: t in negativeTiles):
                        continue

                    _try_include_alt_sourced_path(
                        map,
                        searchingPlayer,
                        defaultNoPathValue,
                        multiPathDict,
                        negativeTiles,
                        path,
                        paths,
                        pathsCrossingTiles,
                        postPathEvalFunction,
                        tryAvoidSet,
                        useIterativeNegTiles,
                        logEntries=logEntries,
                        viewInfo=viewInfo)
                logEntries.append(f"Completed gather extension.... elapsed {time.perf_counter() - startTime:.4f}")
            if allowLeafMoves and leafMoves is not None and useLeafMovesFirst:
                logEntries.append(f"Second pass initial leaf-moves.... elapsed {time.perf_counter() - startTime:.4f}")
                _include_leaf_moves_in_exp_plan(
                    allowGatherPlanExtension=allowGatherPlanExtension,
                    alwaysIncludes=None,
                    defaultNoPathValue=defaultNoPathValue,
                    includeForGath=None,
                    leafMoves=leafMoves,
                    map=map,
                    multiPathDict=multiPathDict,
                    negativeTiles=negativeTiles,
                    paths=paths,
                    pathsCrossingTiles=pathsCrossingTiles,
                    postPathEvalFunction=postPathEvalFunction,
                    searchingPlayer=searchingPlayer,
                    targetPlayers=targetPlayers,
                    tryAvoidSet=tryAvoidSet,
                    useIterativeNegTiles=useIterativeNegTiles,
                    skipNeutrals=False,
                    logEntries=logEntries)
        negativeTiles = realNegs
        if includeExpansionSearch:
            with perfTimer.begin_move_event(f'legacy path exp {turns}t {time_limit:.3f}ms targ'):
                blocks = MapMatrix(map, None)
                if threatBlockingTiles:
                    for tile, threatBlockInf in threatBlockingTiles.items():
                        blocks.raw[tile.tile_index] = threatBlockInf
                _include_optimal_expansion_options(
                    map,
                    multiPathDict,
                    generalDistMap,
                    enemyDistMap,
                    territoryMap,
                    targetPlayer,
                    targetPlayers,
                    friendlyPlayers,
                    searchingPlayer,
                    negativeTiles,
                    bonusCapturePointMatrix,
                    tileIslands,
                    enemyDistPenaltyPoint,
                    alwaysIncludes,
                    tryAvoidSet,
                    pathsCrossingTiles,
                    useCutoff,
                    logStuff,
                    logEntries,
                    alwaysIncludeNonTerminatingLeavesInIteration,
                    smallTileExpansionTimeRatio,
                    singleIterationPathTimeCap,
                    time_limit,
                    useIterativeNegTiles,
                    forceNoGlobalVisited,
                    forceGlobalVisitedStage1,
                    postPathEvalFunction,
                    defaultNoPathValue,
                    blocks,
                    turns,
                    lengthWeightOffset,
                    includeExtraGenAndCityArmy,
                    viewInfo
                )

        bonusCapturePointMatrix = realCapMat

        with perfTimer.begin_move_event('post-exp-search'):
            # expansionGather = greedy_backpack_gather(map, tilesLargerThanAverage, turns, None, valueFunc, baseCaseFunc, skipTiles, None, searchingPlayer, priorityFunc, skipFunc = None)
            if allowLeafMoves and leafMoves is not None:
                logEntries.append("Allowing leafMoves as part of optimal expansion....")

                _include_leaf_moves_in_exp_plan(
                    allowGatherPlanExtension=allowGatherPlanExtension,
                    alwaysIncludes=None,
                    defaultNoPathValue=defaultNoPathValue,
                    includeForGath=None,
                    leafMoves=leafMoves,
                    map=map,
                    multiPathDict=multiPathDict,
                    negativeTiles=negativeTiles,
                    paths=paths,
                    pathsCrossingTiles=pathsCrossingTiles,
                    postPathEvalFunction=postPathEvalFunction,
                    searchingPlayer=searchingPlayer,
                    targetPlayers=targetPlayers,
                    tryAvoidSet=tryAvoidSet,  # .union(negativeTiles)
                    useIterativeNegTiles=useIterativeNegTiles,
                    skipNeutrals=False,
                    bypassLeafValueSkip=True,
                    logEntries=logEntries)

                # for leafMove in leafMoves:
                #     if (leafMove.source not in negativeTiles
                #             and leafMove.dest not in negativeTiles
                #             and (leafMove.dest.player == -1 or leafMove.dest.player in targetPlayers)):
                #         if leafMove.source.army >= 30:
                #             logEntries.append(
                #                 f"Did NOT add leafMove {str(leafMove)} to knapsack input because its value was high. Why wasn't it already input if it is a good move?")
                #             continue
                #         if leafMove.source.army - 1 <= leafMove.dest.army:
                #             continue
                #
                #         if not move_can_cap_more(leafMove) and useLeafMovesFirst:
                #             continue  # already added first
                #
                #         if leafMove.dest.isCity and leafMove.dest.isNeutral:
                #             continue
                #
                #         logEntries.append(f"adding leafMove {str(leafMove)} to knapsack input")
                #         path = Path(leafMove.source.army - leafMove.dest.army - 1)
                #         path.add_next(leafMove.source)
                #         path.add_next(leafMove.dest)
                #         value = postPathEvalFunction(path, negativeTiles)
                #         cityCount = 0
                #         if leafMove.source.isGeneral or leafMove.source.isCity:
                #             cityCount += 1
                #         paths.append((cityCount, value, path))
                #         add_path_to_try_avoid_paths_crossing_tiles(path, negativeTiles, tryAvoidSet, pathsCrossingTiles, addToNegativeTiles=useIterativeNegTiles)
                #
                #         curTileDict = multiPathDict.get(leafMove.source, {})
                #         existingMax, existingPath = curTileDict.get(path.length, defaultNoPathValue)
                #         if value > existingMax:
                #             logEntries.append(
                #                 f'leafMove for {str(leafMove.source)} BETTER than existing:\r\n      new {value:.2f} {str(path)}\r\n   exist {existingMax:.2f} {str(existingPath)}')
                #             curTileDict[path.length] = (value, path)
                #         else:
                #             logEntries.append(
                #                 f'leafMove for {str(leafMove.source)} worse than existing:\r\n      bad {value:.2f} {str(path)}\r\n   exist {existingMax:.2f} {str(existingPath)}')
                #         multiPathDict[leafMove.source] = curTileDict

            if logStuff:
                logEntries.append(f'THE FOLLOWING WILL BE INPUT INTO KNAPSACK:')
                for t, pathsByDist in multiPathDict.items():
                    for dist, (val, p) in pathsByDist.items():
                        logEntries.append(f'input tile {str(t)} val {val:.3f} @ dist {dist}: {str(p)}')

            valueOverrides = {}
            if additionalOptionValues is not None:
                for opt in additionalOptionValues:
                    # LaunchPlanOption already carries its full projected value/turns and
                    # explicit follow-up capture count, so it does not need valueOverrides.
                    if isinstance(opt, LaunchPlanOption):
                        continue
                    if opt.length + opt.requiredDelay >= remainingTurns:
                        continue
                    valueOverrides[opt] = (opt.econValue, opt.length)

        # Bypass knapsacking if FlowExpansion already handled it
        if skipKnapsacking and additionalOptionValues:
            with perfTimer.begin_move_event(f'skipKnapsacking - using {len(additionalOptionValues)} pre-knapsacked options'):
                maxPaths = list(additionalOptionValues)
                if logStuff:
                    for opt in maxPaths:
                        logbook.warning(
                            f'EXP_SELECT_CANDIDATE first={_format_plan_first_move_for_log(opt)} '
                            f'len={opt.length} delay={opt.requiredDelay} value={opt.econValue:.2f} '
                            f'pathTiles={_format_plan_tile_sequence_for_log(opt, friendlyPlayers, targetPlayers)} '
                            f'tileSet={_format_plan_tile_set_for_log(opt, friendlyPlayers, targetPlayers)} '
                            f'plan={opt}'
                        )
                # Calculate total value from the options
                totalValue = sum(int(opt.econValue * 10000) for opt in maxPaths)

                with perfTimer.begin_move_event(f'find opt exp first move (skipKnapsacking)'):
                    path = find_optimal_expansion_path_to_move_first(
                        map,
                        maxPaths,
                        tryAvoidSet,
                        originalNegativeTiles,
                        postPathEvalFunction,
                        remainingTurns,
                        searchingPlayer,
                        friendlyPlayers,
                        territoryMap,
                        valueOverrides)
                    if logStuff:
                        logbook.warning(
                            f'EXP_SELECT_CHOSEN first={_format_plan_first_move_for_log(path)} '
                            f'pathTiles={_format_plan_tile_sequence_for_log(path, friendlyPlayers, targetPlayers)} '
                            f'tileSet={_format_plan_tile_set_for_log(path, friendlyPlayers, targetPlayers)} '
                            f'plan={path}'
                        )

                    otherPaths = [p for p in maxPaths if p != path]
                    # UnitTests/test_fix_expandutils_zerodiv.py::ExpandUtilsZeroDivRegressionTests.test_additional_options_zero_length_sort_skip_knapsack:
                    # same zero-length option root cause as the :341 sort -- a length-0
                    # additionalOptionValues entry that wasn't selected as the first-move path
                    # lands in otherPaths, so divide by max(length, 1) here too.
                    otherPaths = [p for p in sorted(otherPaths, key=lambda pa: postPathEvalFunction(pa, originalNegativeTiles) / max(pa.length, 1), reverse=True)]

                with perfTimer.begin_move_event(f'_get_capture_counts (skipKnapsacking)'):
                    captureCounts = _get_capture_counts(
                        searchingPlayer,
                        friendlyPlayers,
                        targetPlayers,
                        path,
                        otherPaths,
                        originalNegativeTiles,
                        valueOverrides,
                        leafMoves)

                with perfTimer.begin_move_event(f'cleanup pre-return, render-prep (skipKnapsacking)'):
                    if viewInfo is not None:
                        _add_expansion_to_view_info(path, otherPaths, viewInfo, colors)

                    tilesInKnapsackOtherThanCurrent = set()

                    if path is not None:
                        otherPaths.insert(0, path)
                    plan = RoundPlan(
                        captureCounts.enemy_captured,
                        captureCounts.neutral_captured,
                        path,
                        otherPaths,
                        map.turn,
                        captureCounts.enemy_cities_captured,
                        captureCounts.neutral_cities_captured,
                        captureCounts.enemy_capture_value_equivalents)
                    if logStuff:
                        logbook.warning(
                            f'EXP_ROUNDPLAN_RETURN first={_format_plan_first_move_for_log(plan.selected_option)} '
                            f'enCaps={captureCounts.enemy_captured} neutCaps={captureCounts.neutral_captured} '
                            f'enCityCaps={captureCounts.enemy_cities_captured} neutCityCaps={captureCounts.neutral_cities_captured} '
                            f'totalTurns={captureCounts.turns_used} options={len(otherPaths)}'
                        )
                    return plan

        with perfTimer.begin_move_event(f'knapsack_multi_paths {len(valueOverrides)} ext, {len(multiPathDict)} multiPath, {len(pathsCrossingTiles)} crossed'):
            maxPaths, totalValue = knapsack_multi_paths(
                map,
                searchingPlayer,
                friendlyPlayers,
                targetPlayers,
                remainingTurns,
                pathsCrossingTiles,
                multiPathDict,
                territoryMap,
                postPathEvalFunction,
                originalNegativeTiles.copy(),
                tryAvoidSet,
                perfTimer,
                viewInfo,
                valueOverrides,
                leafMoves)

        with perfTimer.begin_move_event(f'knapsack_no_cross {len(valueOverrides)} ext, {len(multiPathDict)} multiPath, {len(pathsCrossingTiles)} crossed'):
            altMaxPaths, altTotalValue = knapsack_multi_paths_no_crossover(
                map,
                searchingPlayer,
                friendlyPlayers,
                targetPlayers,
                remainingTurns,
                pathsCrossingTiles,
                multiPathDict,
                territoryMap,
                postPathEvalFunction,
                originalNegativeTiles.copy(),
                tryAvoidSet,
                perfTimer,
                viewInfo,
                valueOverrides,
                leafMoves)

        if altTotalValue > totalValue:
            msg = f'EXP CROSS-KNAP WORSE THAN NON, {altTotalValue}v vs {totalValue}v'
            if viewInfo is not None:
                viewInfo.add_info_line(msg)
            else:
                logbook.warning(msg)

            maxPaths, totalValue = altMaxPaths, altTotalValue

        with perfTimer.begin_move_event(f'find opt exp first move'):
            path = find_optimal_expansion_path_to_move_first(
                map,
                maxPaths,
                tryAvoidSet,
                originalNegativeTiles,
                postPathEvalFunction,
                remainingTurns,
                searchingPlayer,
                friendlyPlayers,
                territoryMap,
                valueOverrides)

            otherPaths = [p for p in maxPaths if p != path]
            # UnitTests/test_fix_expandutils_zerodiv.py::ExpandUtilsZeroDivRegressionTests.test_additional_options_zero_length_sort_knapsack:
            # same zero-length option root cause as the :341 sort -- knapsacked paths can
            # include length-0 additionalOptionValues entries, so divide by max(length, 1).
            otherPaths = [p for p in sorted(otherPaths, key=lambda pa: postPathEvalFunction(pa, originalNegativeTiles) / max(pa.length, 1), reverse=True)]

        with perfTimer.begin_move_event(f'_get_capture_counts'):
            captureCounts = _get_capture_counts(
                searchingPlayer,
                friendlyPlayers,
                targetPlayers,
                path,
                otherPaths,
                originalNegativeTiles,
                valueOverrides,
                leafMoves)

        with perfTimer.begin_move_event(f'cleanup pre-return, render-prep'):
            if viewInfo is not None:
                _add_expansion_to_view_info(path, otherPaths, viewInfo, colors)

            tilesInKnapsackOtherThanCurrent = set()

            if path is not None:
                otherPaths.insert(0, path)
            plan = RoundPlan(
                captureCounts.enemy_captured,
                captureCounts.neutral_captured,
                path,
                otherPaths,
                map.turn,
                captureCounts.enemy_cities_captured,
                captureCounts.neutral_cities_captured,
                captureCounts.enemy_capture_value_equivalents)

            if path is None:
                logEntries.append(
                    f"No expansion plan.... :( Duration {time.perf_counter() - startTime:.3f}")
                return plan

            logEntries.append(
                f"EXPANSION PLANNED HOLY SHIT? Duration {time.perf_counter() - startTime:.3f}, \r\n    MAIN path {path}")

            for otherPath in otherPaths:
                logEntries.append(f'    otherPath {otherPath}')

            shouldConsiderMoveHalf = should_consider_path_move_half(
                map,
                path,
                negativeTiles=tilesInKnapsackOtherThanCurrent,
                player=searchingPlayer,
                enemyDistMap=enemyDistMap,
                playerDistMap=generalDistMap,
                withinGenPathThreshold=boardAnalysis.within_extended_play_area_threshold,
                tilesOnMainPathDist=boardAnalysis.within_core_play_area_threshold)

            if not shouldConsiderMoveHalf:
                return plan

            if isinstance(path, Path):
                path.start.move_half = True
                value = path.calculate_value(searchingPlayer, map.team_ids_by_player_index, originalNegativeTiles)
                if viewInfo:
                    viewInfo.add_info_line(f'path move_half value was {value} (path {str(path)})')
                if value <= 0:
                    path.start.move_half = False
                    value = path.calculate_value(searchingPlayer, map.team_ids_by_player_index, originalNegativeTiles)

            return plan

    finally:
        logbook.info('\n'.join(logEntries))


def _include_optimal_expansion_options(
    map,
    multiPathDict,
    generalDistMap,
    enemyDistMap,
    territoryMap,
    targetPlayer,
    targetPlayers,
    friendlyPlayers,
    searchingPlayer,
    negativeTiles,
    bonusCapturePointMatrix,
    tileIslands,
    enemyDistPenaltyPoint,
    alwaysIncludes,
    tryAvoidSet,
    pathsCrossingTiles,
    useCutoff,
    logStuff,
    logEntries,
    alwaysIncludeNonTerminatingLeavesInIteration,
    smallTileExpansionTimeRatio,
    singleIterationPathTimeCap,
    time_limit,
    useIterativeNegTiles,
    forceNoGlobalVisited,
    forceGlobalVisitedStage1,
    postPathEvalFunction,
    defaultNoPathValue,
    threatBlockingTiles: MapMatrixInterface[ThreatBlockInfo | None],
    turns,
    lengthWeightOffset,
    includeExtraGenAndCityArmy: bool = False,
    viewInfo: ViewInfo | None = None,
):
    remainingTurns = turns
    startTime = time.perf_counter()
    targetTeam = -1
    if targetPlayer >= 0:
        targetTeam = map.players[targetPlayer].team

    largeIslandSet = tileIslands.large_tile_islands_by_team_id[targetTeam]
    distanceToLargeIslandsMap = tileIslands.large_tile_island_distances_by_team_id[targetTeam]
    bonusCityAndGenArmy = 0
    if includeExtraGenAndCityArmy:
        # then we'll include the max bonus that they could receive in the entire turns duration:
        bonusCityAndGenArmy = turns // 2

    if distanceToLargeIslandsMap is None:
        distanceToLargeIslandsMap = tileIslands.large_tile_island_distances_by_team_id[-1]
    if distanceToLargeIslandsMap is None:
        distanceToLargeIslandsMap = enemyDistMap

    logEntries.append(f"\n\nAttempting Optimal Expansion (tm) for turns {turns} (lengthWeightOffset {lengthWeightOffset}), negatives {str([str(t) for t in negativeTiles])}:\n")

    generalPlayer = map.players[searchingPlayer]
    if negativeTiles is None:
        negativeTiles = set()

    cityUsages = {}

    # TODO be better about this
    expectedUnseenEnemyTileArmy = 1
    if turns > 25:
        expectedUnseenEnemyTileArmy = 2
    if map.turn > 300:
        expectedUnseenEnemyTileArmy += 1

    # for tile in skipTiles:
    #     logEntries.append(f"expansion starting negativeTile: {tile.toString()}")

    # wastedMoveCap = 4
    wastedMoveCap = min(7, max(3, turns // 4)) + 1

    iter = [0]

    def skip_after_out_of_army(nextTile, nextVal):
        (
            distSoFar,
            prioWeighted,
            fakeDistSoFar,
            wastedMoves,
            tileCapturePoints,
            negArmyRemaining,
            enemyTiles,
            neutralTiles,
            pathPriority,
            tileSetSoFar,
            fromTile,
            # adjacentSetSoFar,
            # enemyExpansionValue,
            # enemyExpansionTileSet
            hitIsland,
        ) = nextVal
        # skip if out of army, or if we've wasted a bunch of moves already and have nothing to show
        if negArmyRemaining >= 0 or (wastedMoves > wastedMoveCap and tileCapturePoints > -5):
            return True

        if nextTile.isCity and nextTile.isNeutral:
            return True

        return False

    skipFunc = skip_after_out_of_army

    def value_priority_army_dist_basic(currentTile: Tile, priorityObject):
        (
            distSoFar,
            prioWeighted,
            fakeDistSoFar,
            wastedMoves,
            tileCapturePoints,
            negArmyRemaining,
            enemyTiles,
            neutralTiles,
            pathPriority,
            tileSetSoFar,
            fromTile,
            # adjacentSetSoFar,
            # enemyExpansionValue,
            # enemyExpansionTileSet
            hitIsland,
        ) = priorityObject
        # negative these back to positive
        value = -1000
        dist = 1
        if currentTile in negativeTiles or negArmyRemaining >= 0 or distSoFar == 0:
            return None
        if map.is_tile_on_team_with(currentTile, searchingPlayer):
            return None

        if currentTile.isCity and currentTile.isNeutral:
            return None
        if currentTile.isDesert and currentTile.player == -1:
            return None
        if currentTile.isSwamp:
            return None

        if distSoFar > 0 > tileCapturePoints:
            dist = distSoFar + lengthWeightOffset
            # negative points for wasted moves until the end of expansion
            value = 0 - tileCapturePoints  # - 2 * wastedMoves * lengthWeightOffset

        if value <= 0:
            return None

        valuePerTurn = value / dist
        # if valuePerTurn < valPerTurnCutoff:
        #     return None

        # return ((value / (dist + wastedMoves)) - wastedMoves,
        # return ((value / (dist + wastedMoves)) - wastedMoves / 10,
        # return ((value / (dist + wastedMoves)),  # ACTUAL ORIG
        return (
            value,  # this value is important, if we JUST use valuePerTurn then we wont take neutral tiles after strings of enemy tiles.
            valuePerTurn,
            # prioWeighted,
            # value,
            0 - negArmyRemaining,
            # 0 - enemyTiles / dist,
            # 0,
            0 - distSoFar
        )

    valueFunc = value_priority_army_dist_basic

    # def a_starey_value_priority_army_dist(currentTile, priorityObject):
    #    pathPriorityDivided, wastedMoves, armyRemaining, enemyTiles, neutralTiles, pathPriority, distSoFar, tileSetSoFar, adjacentSetSoFar = priorityObject
    #    # negative these back to positive
    #    posPathPrio = 0-pathPriorityDivided
    #    #return (posPathPrio, 0-armyRemaining, distSoFar)
    #    return (0-(enemyTiles*2 + neutralTiles) / (max(1, distSoFar)), 0-enemyTiles / (max(1, distSoFar)), posPathPrio, distSoFar)

    # making this too high leads to repetitions, for some reason...?
    ENEMY_EXPANSION_TILE_PENALTY = 0.85
    """The penalty for vacating a 3+ tile next to an enemy tile"""

    def default_priority_func_basic(nextTile: Tile, currentPriorityObject):
        (
            distSoFar,
            prioWeighted,
            fakeDistSoFar,
            wastedMoves,
            negTileCapturePoints,
            negArmyRemaining,
            negEnemyTiles,
            negNeutralTiles,
            pathPriority,
            tileSetSoFar,
            fromTile,
            # adjacentSetSoFar,
            # enemyExpansionValue,
            # enemyExpansionTileSet
            hitIsland,
        ) = currentPriorityObject
        if hitIsland:
            return None
        if fromTile:
            blocks = threatBlockingTiles.raw[fromTile.tile_index]
            if blocks:
                if nextTile in blocks.blocked_destinations:
                    # this isn't true. The prio func isn't where the visited happens. Someone else can still try to visit this next tile.
                    # logEntries.append(f'PREVENTING {fromTile} -> {nextTile} BY RETURNING None FOR {nextTile} WHICH IS NOT IDEAL SINCE THIS NOW BLOCKS {nextTile} UNNECESSARILY FROM THE REST OF THE SEARCH')
                    return None

        nextTerritory = territoryMap.raw[nextTile.tile_index]
        armyRemaining = 0 - negArmyRemaining
        distSoFar += 1
        fakeDistSoFar += 1
        if nextTile.player == -1 and nextTerritory not in targetPlayers:
            fakeDistSoFar += 1
        # weight tiles closer to the target player higher

        armyRemaining -= 1

        if nextTile.tile_index in tileSetSoFar:
            return None

        nextTileSet = tileSetSoFar.copy()
        nextTileSet.add(nextTile.tile_index)

        # only reward closeness to enemy up to a point then penalize it
        cutoffEnemyDist = abs(enemyDistMap.raw[nextTile.tile_index] - enemyDistPenaltyPoint)
        addedPriority = 3 * (0 - cutoffEnemyDist ** 0.5 + 1)

        # reward away from our general but not THAT far away
        cutoffGenDist = abs(generalDistMap.raw[nextTile.tile_index])
        addedPriority += 3 * (cutoffGenDist ** 0.5 - 1)

        # negTileCapturePoints += cutoffEnemyDist / 100
        # negTileCapturePoints -= cutoffGenDist / 100

        # releventAdjacents = where(nextTile.adjacents, lambda adjTile: adjTile not in adjacentSetSoFar and adjTile not in tileSetSoFar)
        if negativeTiles is None or (nextTile not in negativeTiles):
            if nextTile.player in friendlyPlayers:
                armyRemaining += nextTile.army
            else:
                if nextTile.player == -1 and nextTile.army < 0:
                    negTileCapturePoints += nextTile.army
                armyRemaining -= nextTile.army
        if armyRemaining <= 0:
            return None
        # Tiles penalized that are further than 7 tiles from enemy general
        # tileModifierPreScale = max(8, enemyDistMap[nextTile.x][nextTile.y]) - 8
        # tileModScaled = tileModifierPreScale / 200
        # negTileCapturePoints += tileModScaled
        usefulMove = nextTile not in negativeTiles
        # enemytiles or enemyterritory undiscovered tiles
        # isProbablyEnemyTile = (nextTile.isNeutral
        #                        and not nextTile.visible
        #                        and nextTerritory in targetPlayers)
        # if isProbablyEnemyTile:
        #     armyRemaining -= expectedUnseenEnemyTileArmy

        if (
                nextTile in tryAvoidSet
                or nextTile in negativeTiles
                or nextTile in tileSetSoFar
                or nextTile.isSwamp
        ):
            # our tiles and non-target enemy tiles get negatively weighted
            addedPriority -= 1
            # 0.7
            usefulMove = False
            wastedMoves += 0.5
        elif (
                targetPlayer != -1
                and nextTile.player in targetPlayers
        ):
            if not nextTile.isDesert:
                # if nextTile.player == -1:
                #     # these are usually 1 or more army since usually after army bonus
                #     armyRemaining -= 1
                addedPriority += 8
                negTileCapturePoints -= 2.0
                distSoFar -= 0.99
            negEnemyTiles -= 1

            ## points for locking all nearby enemy tiles down
            # numEnemyNear = count(nextTile.adjacents, lambda adjTile: adjTile.player in targetPlayers)
            # numEnemyLocked = count(releventAdjacents, lambda adjTile: adjTile.player in targetPlayers)
            ##    for every other nearby enemy tile on the path that we've already included in the path, add some priority
            # addedPriority += (numEnemyNear - numEnemyLocked) * 12
        elif nextTile.player == -1:
            # if nextTile.isCity: #TODO and is reasonably placed?
            #    neutralTiles -= 12
            # we'd prefer to be killing enemy tiles, yeah?
            # wastedMoves += 0.2
            negNeutralTiles -= 1
            negTileCapturePoints -= 1
            # points for capping tiles in general
            addedPriority += 2
            # points for taking neutrals next to enemy tiles
            # numEnemyNear = count(nextTile.movable, lambda adjTile: adjTile not in adjacentSetSoFar and adjTile.player in targetPlayers)
            # if numEnemyNear > 0:
            #    addedPriority += 2
        else:  # our tiles and non-target enemy tiles get negatively weighted
            addedPriority -= 1
            # 0.7
            usefulMove = False
            wastedMoves += 0.5

        if nextTile in tryAvoidSet:
            addedPriority -= 5
            negTileCapturePoints += 0.2
        if nextTile.isSwamp:
            negTileCapturePoints += 1.1
            distSoFar += 2.1

        if bonusCapturePointMatrix is not None:
            bonusPoints = bonusCapturePointMatrix.raw[nextTile.tile_index]
            if bonusPoints < 0.0 or usefulMove:  # for penalized tiles, always apply the penalty. For rewarded tiles, only reward when it is a move that does something.
                negTileCapturePoints -= bonusPoints
            if bonusPoints < -10:
                return None

        iter[0] += 1
        nextAdjacentSet = None
        # nextAdjacentSet = adjacentSetSoFar.copy()
        # for adj in nextTile.adjacents:
        #    nextAdjacentSet.add(adj)
        # nextEnemyExpansionSet = enemyExpansionTileSet.copy()
        nextEnemyExpansionSet = None
        # deprioritize paths that allow counterplay
        # for adj in nextTile.movable:
        #    if adj.army >= 3 and adj.player != searchingPlayer and adj.player != -1 and adj not in skipTiles and adj not in tileSetSoFar and adj not in nextEnemyExpansionSet:
        #        nextEnemyExpansionSet.add(adj)
        #        enemyExpansionValue += (adj.army - 1) // 2
        #        tileCapturePoints += ENEMY_EXPANSION_TILE_PENALTY
        newPathPriority = pathPriority - addedPriority
        # newPathPriority = addedPriority
        # prioPerTurn = newPathPriority/distSoFar
        prioPerTurn = negTileCapturePoints / (distSoFar + wastedMoves)  # - addedPriority / 4
        # if iter[0] < 50 and fullLog:
        #     logEntries.append(
        #         f" - nextTile {str(nextTile)}, waste [{wastedMoves:.2f}], prioPerTurn [{prioPerTurn:.2f}], dsf {distSoFar}, capPts [{negTileCapturePoints:.2f}], negArmRem [{0 - armyRemaining}]\n    eTiles {enemyTiles}, nTiles {neutralTiles}, npPrio {newPathPriority:.2f}, nextTileSet {len(nextTileSet)}\n    nextAdjSet {None}, enemyExpVal {enemyExpansionValue}, nextEnExpSet {None}")

        hitIsland = False
        if negEnemyTiles + negNeutralTiles > 3:
            island = tileIslands.tile_island_lookup.raw[nextTile.tile_index]
            if island in largeIslandSet and armyRemaining > 10:
                logEntries.append(f'HIT ISLAND {island.name} AT TILE {nextTile} WITH {armyRemaining} ARMY, TERMING')
                hitIsland = True

        return (
            distSoFar,
            prioPerTurn,
            fakeDistSoFar,
            wastedMoves,
            negTileCapturePoints,
            0 - armyRemaining,
            negEnemyTiles,
            negNeutralTiles,
            newPathPriority,
            nextTileSet,
            nextTile,
            # nextAdjacentSet,
            # enemyExpansionValue,
            # nextEnemyExpansionSet,
            hitIsland,
        )

    priorityFunc = default_priority_func_basic

    # def default_bound_func(currentTile, currentPriorityObject, maxPriorityObject):
    #     if maxPriorityObject is None:
    #         return False
    #     distSoFar, prioWeighted, fakeDistSoFar, wastedMoves, tileCapturePoints, negArmyRemaining, enemyTiles, neutralTiles, pathPriority, tileSetSoFar, adjacentSetSoFar, enemyExpansionValue, enemyExpansionTileSet = currentPriorityObject
    #     distSoFarMax, prioWeightedMax, fakeDistSoFarMax, wastedMovesMax, tileCapturePointsMax, negArmyRemainingMax, enemyTilesMax, neutralTilesMax, pathPriorityMax, tileSetSoFarMax, adjacentSetSoFarMax, enemyExpansionValueMax, enemyExpansionTileSetMax = maxPriorityObject
    #     if distSoFarMax <= 3 or distSoFar <= 3:
    #         return False
    #     # if wastedMoves > wastedMovesMax * 1.3 + 0.5:
    #     #     # logEntries.append(
    #     #     #     f"Pruned {currentTile} via wastedMoves {wastedMoves:.2f}  >  wastedMovesMax {wastedMovesMax:.2f} * 1.2 + 0.4 {wastedMovesMax * 1.2 + 0.4:.3f}")
    #     #     return True
    #     thisCapPoints = tileCapturePoints / distSoFar
    #     maxCapPoints = tileCapturePointsMax / distSoFarMax
    #     weightedMax = 0.7 * maxCapPoints + 0.01
    #     if enemyTilesMax + neutralTilesMax > 0 and thisCapPoints > weightedMax:
    #         logEntries.append(
    #             f"Pruned {currentTile} via tileCap thisCapPoints {thisCapPoints:.3f}  >  weightedMax {weightedMax:.3f} (maxCapPoints {maxCapPoints:.3f})")
    #         return True
    #
    #     return False
    #
    # boundFunc = default_bound_func

    def initial_value_func_default(tile):
        # There has GOT to be a better way here
        startingSet = {tile.tile_index}
        # startingAdjSet = {adj.tile_index for adj in tile.adjacents}
        # startingEnemyExpansionTiles = set()
        enemyExpansionValue = 0
        negTileCapturePoints = 0

        tileArmy = tile.army

        cityUsage = cityUsages.get(tile, None)
        if cityUsage is not None:
            tileArmy = 5
        elif (tile.isCity or tile.isGeneral) and tile.player == searchingPlayer:
            tileArmy += bonusCityAndGenArmy

        for adj in tile.movable:
            if not map.is_tile_on_team_with(adj, searchingPlayer) and adj.player != -1 and 2 < adj.army < 10 and adj not in negativeTiles:
                # startingEnemyExpansionTiles.add(adj)
                enemyExpansionValue += (adj.army - 1) // 2
                negTileCapturePoints += ENEMY_EXPANSION_TILE_PENALTY
        return (
            0,
            -10000,
            0,
            0,
            negTileCapturePoints,
            0 - tileArmy,
            0,
            0,
            0,
            startingSet,
            tile,  # fromTile
            # startingAdjSet,
            # enemyExpansionValue,
            # startingEnemyExpansionTiles,
            False,
        )

    initFunc = initial_value_func_default

    tileMinValueCutoff = 2
    sortedByArmyTiles = sorted(
        list(where(generalPlayer.tiles, lambda tile: tile.army > tileMinValueCutoff and tile not in negativeTiles)),
        key=lambda tile: (0 - tile.army, distanceToLargeIslandsMap[tile]))
    if len(sortedByArmyTiles) <= 4:
        tileMinValueCutoff = 1
        sortedByArmyTiles = sorted(
            list(where(generalPlayer.tiles, lambda tile: tile.army > tileMinValueCutoff and tile not in negativeTiles)),
            key=lambda tile: (0 - tile.army, distanceToLargeIslandsMap[tile]))

    if len(sortedByArmyTiles) == 0:
        return None, []

    largeToBeConcernedWith = min(10, 1 + map.players[searchingPlayer].tileCount // 10)
    zoneTiles = (t for t in sortedByArmyTiles[0:largeToBeConcernedWith] if t.army > 4)

    sortedByDistToZoneTiles = sorted(
        zoneTiles,
        key=lambda tile: 0 - distanceToLargeIslandsMap[tile])

    logEntries.append(f'sortedByDistToZoneTiles tiles: {" | ".join([f"{t}:{t.army}@{distanceToLargeIslandsMap[t]}" for t in sortedByDistToZoneTiles])}')

    # fullCutoff
    fullCutoff = 20
    cutoffFactor = 5
    valPerTurnCutoff = 0.5
    valPerTurnCutoffScaledown = 0.6
    if not useCutoff:
        cutoffFactor = 20
        valPerTurnCutoff = 0.25
        valPerTurnCutoffScaledown = 0.3

    stage1 = time_limit / 4
    stage2 = time_limit / 2
    breakStage = 3 * time_limit / 4

    overrideGlobalVisitedOneCycle = False
    standingArmyGlobalVisitedOverrideThresh = map.players[searchingPlayer].standingArmy
    linearOffset = 15
    if standingArmyGlobalVisitedOverrideThresh > linearOffset:
        standingArmyGlobalVisitedOverrideThresh = linearOffset + (standingArmyGlobalVisitedOverrideThresh - linearOffset) ** 0.75

    if len(sortedByArmyTiles) > 0 and sortedByArmyTiles[0].army >= standingArmyGlobalVisitedOverrideThresh:
        logEntries.append(f'overriding global visited to False for the first cycle due to large tile {str(sortedByArmyTiles[0])}')
        overrideGlobalVisitedOneCycle = True

    inStage2 = False
    firstIteration = True
    iteration = 0

    delayedAdds = []

    if logStuff:
        for t, pathsByDist in multiPathDict.items():
            for dist, (val, p) in pathsByDist.items():
                logEntries.append(f'pre tile {str(t)} val {val:.3f} @ dist {dist}: {str(p)}')

    breakNextFullCutoff = False

    while True:
        iteration += 1
        logEntries.append(f"Main cycle {iteration} iter {iter[0]} start - elapsed {time.perf_counter() - startTime:.4f}")
        if remainingTurns <= 0:
            logEntries.append("breaking due to remainingTurns <= 0")
            break

        if cutoffFactor > fullCutoff:
            if breakNextFullCutoff or not overrideGlobalVisitedOneCycle:
                logEntries.append("breaking due to cutoffFactor > fullCutoff")
                break
            breakNextFullCutoff = True

        if len(sortedByArmyTiles) == 0:
            logEntries.append("breaking due to no tiles left in sortedTiles")
            break
        timeUsed = time.perf_counter() - startTime
        logEntries.append(f'EXP iter {iter[0]} time used {timeUsed:.4f}')
        # Stages:
        # first 0.1s, use large tiles and shift smaller. (do nothing)
        # second 0.1s, use all tiles (to make sure our small tiles are included)
        # third 0.1s - knapsack optimal stuff outside this loop i guess?
        if stage1 < timeUsed < stage2 and not inStage2:
            logEntries.append(f"timeUsed > stage1 {stage1} ({timeUsed:.4f})... Moving to stage 2...")
        if timeUsed > breakStage and inStage2:
            logEntries.append(f"timeUsed > breakStage {breakStage} ({timeUsed:.4f})... breaking and knapsacking...")
            break
        if timeUsed > stage2:
            logEntries.append(
                f"timeUsed > {stage2} ({timeUsed:.4f})... Switching to using all tiles, cutoffFactor = fullCutoff...")
            inStage2 = True
            cutoffFactor = fullCutoff

        # startIdx = max(0, ((cutoffFactor - 1) * len(sortedTiles))//fullCutoff)
        startIdx = 0
        endIdx = min(len(sortedByArmyTiles), (cutoffFactor * len(sortedByArmyTiles)) // fullCutoff + 1)
        if endIdx < 3:
            oldEndIdx = endIdx
            endIdx = min(len(sortedByArmyTiles), 3)
            logEntries.append(f'forcing endIdx up from {oldEndIdx} to {endIdx}')
        logEntries.append(
            f"startIdx {startIdx} endIdx {endIdx}, where endIdx = min(len(sortedTiles) {len(sortedByArmyTiles)}, (cutoffFactor {cutoffFactor} * len(sortedTiles) {len(sortedByArmyTiles)}) // fullCutoff {fullCutoff} + 1)")
        tilePercentile = [t for t in sortedByArmyTiles if t not in negativeTiles][startIdx:endIdx]
        if len(tilePercentile) == 0:
            cutoffFactor += 3
            continue

        # # TODO
        # ogTilePercentile = tilePercentile
        # tilePercentile = []
        # for tile in ogTilePercentile:
        #     tileDist = distanceToLargeIslandsMap[tile]
        #     skip = False
        #     for otherTile in sortedByDistToZoneTiles:
        #         if tile is otherTile:
        #             continue
        #
        #         otherDist = distanceToLargeIslandsMap[otherTile]
        #         manhatDist = map.manhattan_dist(tile, otherTile)
        #         if tileDist <= otherDist and manhatDist < 4:
        #             logEntries.append(f'due to distanceToLargeIslands, eliming {tile} dist {tileDist} due to {otherTile} dist {otherDist} at manhattan {manhatDist}')
        #             skip = True
        #             break
        #
        #     if skip:
        #         continue
        #
        #     tilePercentile.append(tile)
        #
        # if len(tilePercentile) == 0:
        #     cutoffFactor += 3
        #     continue

        # filter out the bottom value of tiles (will filter out 1's in the early game, or the remaining 2's, etc)
        smallTiles = where(
            tilePercentile,
            lambda tile: tile.army < 15)

        if len(smallTiles) > len(tilePercentile) - 2:
            if firstIteration:
                tilePercentile = where(tilePercentile, lambda t: t.army > tilePercentile[0].army // 2)
            else:
                overrideGlobalVisitedOneCycle = True

        tilesLargerThanAverage = tilePercentile

        # if alwaysIncludeNonTerminatingLeavesInIteration and inStage2:
        if alwaysIncludeNonTerminatingLeavesInIteration and not firstIteration:
            for tile in alwaysIncludes:
                if tile not in negativeTiles and tile not in tryAvoidSet:
                    tilesLargerThanAverage.append(tile)

        timeCap = singleIterationPathTimeCap
        if inStage2 and smallTileExpansionTimeRatio != 1.0:
            timeCap = singleIterationPathTimeCap * smallTileExpansionTimeRatio

        searchTime = min(time_limit - timeUsed, singleIterationPathTimeCap)

        logEntries.append(
            f'cutoffFactor {cutoffFactor}/{fullCutoff}, numTiles {len(tilesLargerThanAverage)}, largestTile {tilePercentile[0].toString()}: {tilePercentile[0].army} army, smallestTile {tilePercentile[-1].toString()}: {tilePercentile[-1].army} army')
        logEntries.append(f'about to run an optimal expansion for {timeCap:.4f}s max for remainingTurns {remainingTurns}')
        if DebugHelper.IS_DEBUGGING:
            logEntries.append(f'Including negative tiles: {str([str(t) for t in negativeTiles])}')
            logEntries.append('TILES INCLUDED FROM CURRENT PERCENTILE: ')
            logEntries.append('\n' + f'\n    '.join([str(t) for t in tilesLargerThanAverage]))

        # hack,  see what happens TODO
        # tilesLargerThanAverage = where(generalPlayer.tiles, lambda tile: tile.army > 1)
        # logEntries.append("Filtered for tilesLargerThanAverage with army > {}, found {} of them".format(tilePercentile[-1].army, len(tilesLargerThanAverage)))
        startDict = {}
        for i, tile in enumerate(tilesLargerThanAverage):
            # skip tiles we've already used or intentionally ignored
            if tile in negativeTiles:
                continue
            # self.mark_tile(tile, 10)

            initVal = initFunc(tile)
            # pathPriorityDivided, wastedMoves, armyRemaining, pathPriority, distSoFar, tileSetSoFar
            # 10 because it puts the tile above any other first move tile, so it gets explored at least 1 deep...
            startDict[tile] = (initVal, 0)

        useGlobalVisited = not forceNoGlobalVisited
        if forceGlobalVisitedStage1 and not inStage2:
            useGlobalVisited = True
        # if remainingTurns < 6:
        #     useGlobalVisited = False
        if overrideGlobalVisitedOneCycle:
            useGlobalVisited = False
            overrideGlobalVisitedOneCycle = False
        startCopy = startDict.copy()
        for tile in negativeTiles:
            startCopy.pop(tile, None)

        maxDepth = 25

        newPathDict = SearchUtils.breadth_first_dynamic_max_per_tile_per_distance(
            map,
            startCopy,
            valueFunc,
            searchTime,  # TODO not timeCap because we should find lots at once...?
            remainingTurns,
            maxDepth=min(remainingTurns, maxDepth),
            # maxDepth=remainingTurns,
            noNeutralCities=True,
            negativeTiles=negativeTiles,
            searchingPlayer=searchingPlayer,
            priorityFunc=priorityFunc,
            useGlobalVisitedSet=useGlobalVisited,
            skipFunc=skipFunc,
            logResultValues=logStuff,
            fullOnly=False,
            # fullOnlyArmyDistFunc=fullOnly_func,
            # boundFunc=boundFunc,
            noLog=not DebugHelper.IS_DEBUGGING)
            # noLog=False)
        if logStuff:
            logEntries.append(f'RAW PATH OUTPUTS:')
            for t, paths in newPathDict.items():
                for path in paths:
                    logEntries.append(f'   {t} : {path.econValue:.2f}/{path.length}t ({path.econValue/path.length:.2f}vt) : {path}')

        newPaths = _process_new_expansion_paths(
            cityUsages,
            defaultNoPathValue,
            enemyDistMap,
            friendlyPlayers,
            largeIslandSet,
            logEntries,
            logStuff,
            multiPathDict,
            negativeTiles,
            newPathDict,
            postPathEvalFunction,
            searchingPlayer,
            tileIslands,
            turns,
            valPerTurnCutoff,
            map)

        logEntries.append(f'iter complete @ {time.perf_counter() - startTime:.3f} iter {iter[0]} paths {len(newPaths)}')

        oldCutoffFactor = cutoffFactor
        oldValPerTurnCutoff = valPerTurnCutoff
        cutoffFactor += 3
        valPerTurnCutoff = valPerTurnCutoff * valPerTurnCutoffScaledown
        logEntries.append(
            f"Cycle complete with {len(newPaths)} paths, remainingTurns {remainingTurns}, incrementing cutoffFactor {oldCutoffFactor}->{cutoffFactor}, valuePerTurnCutoff {oldValPerTurnCutoff:.3f}->{valPerTurnCutoff:.3f}.")

        if len(newPaths) == 0:
            logEntries.append(
                f"No multi path found for remainingTurns {remainingTurns}. Allowing global visited disable for one cycle.")
            overrideGlobalVisitedOneCycle = True
        else:
            for value, path in newPaths:
                if logStuff:
                    logEntries.append(f'  new path {value:.2f}v  {value / path.length:.2f}vt  {str(path)}')
                shouldDelay = _check_should_delay(map, path, distanceToLargeIslandsMap, sortedByDistToZoneTiles, negativeTiles, tryAvoidSet, logEntries, logStuff)

                if shouldDelay:
                    delayedAdds.append(path)
                else:
                    add_path_to_try_avoid_paths_crossing_tiles(path, negativeTiles, tryAvoidSet, pathsCrossingTiles, addToNegativeTiles=useIterativeNegTiles)
                # for tile in path.tileList:
                #     cityUsage = cityUsages.get(tile, 0)
                #     if (tile.isCity or tile.isGeneral) and cityUsage < 2 and tile not in originalNegativeTiles:
                #         logEntries.append('re-including city for additional usage.')
                #         negativeTiles.remove(tile)
                #         tryAvoidSet.remove(tile)
            if not logStuff:
                logEntries.append(f'  {len(newPaths)} new paths added (not logged)')

        firstIteration = False

    logEntries.append(f'TOTAL DELAYED ADDS: {len(delayedAdds)}')
    for delayedAdd in delayedAdds:
        if DebugHelper.IS_DEBUGGING or logStuff:
            logEntries.append(f'  delayed add: {delayedAdd}')
        add_path_to_try_avoid_paths_crossing_tiles(delayedAdd, negativeTiles, tryAvoidSet, pathsCrossingTiles, addToNegativeTiles=useIterativeNegTiles)


def _process_new_expansion_paths(
        cityUsages,
        defaultNoPathValue,
        enemyDistMap,
        friendlyPlayers,
        largeIslandSet,
        logEntries,
        logStuff,
        multiPathDict,
        negativeTiles,
        newPathDict: typing.Dict[Tile, typing.List[Path]],
        postPathEvalFunction,
        searchingPlayer,
        tileIslands,
        turns,
        valPerTurnCutoff,
        map
) -> typing.List[typing.Tuple[float, Path]]:
    newPaths = []
    for tile, tilePaths in newPathDict.items():
        try:
            curTileDict = multiPathDict[tile]
        except KeyError:
            curTileDict = {}
            multiPathDict[tile] = curTileDict

        anyPathInc = False
        values = {}
        for path in tilePaths:
            value = postPathEvalFunction(path, negativeTiles)
            values[path] = value
            vpt = value / path.length
            if value >= 0.2 and vpt >= valPerTurnCutoff:
                anyPathInc = True

        # TODO EXTEND CITY DELAY CAPTURE OPTIONS HERE TO PASS test_Expansion should_capture_enemy_tiles_not_be_a_dumbass

        if anyPathInc:
            for path in tilePaths:
                visited = set()
                value = values[path]
                friendlyCityCount = 0
                node = path.start
                reachedIsland: TileIsland | None = tileIslands.tile_island_lookup.raw[path.tail.tile.tile_index]
                if reachedIsland not in largeIslandSet:
                    reachedIsland = None
                # reachedIsland = None
                # else:
                #     while reachedIsland.full_island:
                #         reachedIsland = reachedIsland.full_island

                while node is not None:
                    # nodeIsland = tileIslands.tile_island_lookup.raw[node.tile.tile_index]
                    # TODO
                    # islandInSet = nodeIsland in largeIslandSet
                    islandInSet = False
                    if node.tile not in negativeTiles and (islandInSet or node.tile not in visited):
                        # TODO?
                        # if not islandInSet:
                        visited.add(node.tile)

                        if node.tile.player in friendlyPlayers and (
                                node.tile.isCity or node.tile.isGeneral):
                            friendlyCityCount += 1
                    node = node.next

                remainingArmy = path.value
                curDist = path.length
                fullIsland: TileIsland | None = None
                tilesInIsland = []
                if reachedIsland:
                    tilesInIsland = reachedIsland.tiles_by_army
                    fullIsland = reachedIsland
                    seenIslandIds = set()
                    while fullIsland.full_island:
                        if fullIsland.unique_id in seenIslandIds or fullIsland.full_island is fullIsland:
                            logEntries.append(f'breaking full_island cycle while processing reachedIsland {fullIsland}')
                            break
                        seenIslandIds.add(fullIsland.unique_id)
                        fullIsland = fullIsland.full_island
                # skip the 2 largest tiles, idk
                tilesInIslandIdx = 2
                curValue = value

                islandCapValue = ENEMY_TILE_CAP_VALUE
                if reachedIsland and reachedIsland.team == -1:
                    islandCapValue = 1.0

                while True:
                    try:
                        existingMax, existingPath = curTileDict[curDist]
                    except KeyError:
                        existingMax, existingPath = defaultNoPathValue
                    if curValue > existingMax:
                        path.econValue = curValue
                        node = path.start
                        while node is not None:
                            if (node.tile.isGeneral and node.tile.player == searchingPlayer) or (node.tile.isCity and map.is_tile_on_team_with(node.tile, searchingPlayer)):
                                cityUsages[node.tile] = cityUsages.get(node.tile, 0) + 1
                            node = node.next
                        if existingPath is not None and logStuff and USE_DEBUG_LOGGING:
                            logEntries.append(f'path for {str(tile)} dist {curDist} BETTER than existing:\r\n      new {curValue:.3f} {str(path)}\r\n   exist {existingMax:.3f} {str(existingPath)}')
                        curTileDict[curDist] = (curValue, path)

                        # todo dont need this...?
                        # sortedTiles.remove(path.start.tile)
                        newPaths.append((curValue, path))
                    elif logStuff and USE_DEBUG_LOGGING:
                        logEntries.append(f'path for {str(tile)} dist {curDist} worse than existing:\r\n      bad {curValue:.3f} {str(path)}\r\n   exist {existingMax:.3f} {str(existingPath)}')
                    if tilesInIslandIdx >= len(tilesInIsland):
                        tilesInIslandIdx = 0
                        if reachedIsland and reachedIsland.full_island:
                            if reachedIsland.full_island is reachedIsland:
                                logEntries.append(f'breaking self-referential full_island chain on {reachedIsland}')
                                reachedIsland = None
                            else:
                                reachedIsland = reachedIsland.full_island
                            # skip the 4 largest tiles, idk
                            if reachedIsland is not None:
                                tilesInIsland = reachedIsland.tiles_by_army[4:]
                                if len(tilesInIsland) == 0:
                                    break
                            else:
                                break
                        else:
                            break

                    nextTile = tilesInIsland[tilesInIslandIdx]
                    curValue = curValue + islandCapValue
                    remainingArmy -= nextTile.army + 1
                    if remainingArmy < 1:
                        break
                    if curDist > turns:
                        break

                    if reachedIsland:
                        path = path.clone()
                        closest = None
                        for t in path.tail.tile.movable:
                            if t not in path.tileSet and t in fullIsland.tile_set and (closest is None or enemyDistMap.raw[closest.tile_index] > enemyDistMap.raw[t.tile_index]):
                                closest = t

                        if not closest:
                            closest = path.tail.prev.tile

                        path.add_next(closest)
                        path.value = remainingArmy

                    tilesInIslandIdx += 1
                    curDist += 1

        multiPathDict[tile] = curTileDict

    return newPaths


def _check_should_delay(
        map: MapBase,
        path: Path,
        distanceToLargeIslandsMap: MapMatrixInterface[int],
        sortedByDistToZoneTiles: typing.List[Tile],
        negativeTiles: typing.Set[Tile],
        tryAvoidSet: typing.Set[Tile],
        logEntries: typing.List[str],
        logStuff: bool
) -> bool:
    tile = path.start.tile
    tileDist = distanceToLargeIslandsMap[tile]
    skip = False
    for otherTile in sortedByDistToZoneTiles:
        if tile is otherTile:
            continue

        otherDist = distanceToLargeIslandsMap[otherTile]
        manhatDist = map.manhattan_dist(tile, otherTile)
        if tileDist > otherDist:
            break

        if manhatDist < 3:
            if logStuff:
                logEntries.append(f'    due to distanceToLargeIslands, bypass {tile} dist {tileDist} due to {otherTile} dist {otherDist} at manhattan {manhatDist}')
            skip = True
            break

    return skip


def _include_leaf_moves_in_exp_plan(
        allowGatherPlanExtension,
        alwaysIncludes: typing.List[Tile] | None,
        defaultNoPathValue,
        includeForGath: typing.List[Move] | None,
        leafMoves,
        map,
        multiPathDict,
        negativeTiles,
        paths,
        pathsCrossingTiles,
        postPathEvalFunction,
        searchingPlayer,
        targetPlayers,
        tryAvoidSet,
        useIterativeNegTiles,
        skipNeutrals: bool = False,
        bypassLeafValueSkip: bool = False,
        logEntries: typing.List[str] | None = None
):
    # These are frontier expansion leaf moves. includeForGath inputs can affect expansion/gather
    # plan construction; this is separate from gather-tree leaf-ordering value funcs, which cannot.
    for leafMove in leafMoves:
        if (leafMove.source not in negativeTiles
                and leafMove.dest not in negativeTiles
                and (leafMove.dest.player == -1 or leafMove.dest.player in targetPlayers)):

            if leafMove.dest.isCity and leafMove.dest.isNeutral:
                continue

            if leafMove.source.army - 1 <= leafMove.dest.army:
                if leafMove.dest.player in targetPlayers and allowGatherPlanExtension and includeForGath is not None and leafMove.source.army > 1:
                    includeForGath.append(leafMove)
                continue

            if move_can_cap_more(leafMove):
                if alwaysIncludes is not None:
                    alwaysIncludes.append(leafMove.source)
                continue

            if not bypassLeafValueSkip and leafMove.source.army - leafMove.dest.army >= 3:
                if logEntries is not None:
                    logEntries.append(
                        f"Did NOT add leafMove {str(leafMove)} to knapsack input because its value was high. Why wasn't it already input if it is a good move?")
                continue

            if skipNeutrals and leafMove.dest.isNeutral:
                continue

            # logbook.info(f"adding leafMove {str(leafMove)} to knapsack input")
            path = Path(leafMove.source.army - leafMove.dest.army - 1)
            path.add_next(leafMove.source)
            path.add_next(leafMove.dest)
            _try_include_alt_sourced_path(
                map,
                searchingPlayer,
                defaultNoPathValue,
                multiPathDict,
                negativeTiles,
                path,
                paths,
                pathsCrossingTiles,
                postPathEvalFunction,
                tryAvoidSet,
                useIterativeNegTiles,
                logEntries=logEntries)


def _execute_expansion_gather_to_borders(
        map: MapBase,
        startTiles,
        depth: int,
        valueFunc=None,
        baseCaseFunc=None,
        negativeTiles=None,
        skipTiles=None,
        searchingPlayer=-2,
        priorityFunc=None,
        skipFunc=None,
        priorityTiles=None,
        ignoreStartTile=False,
        incrementBackward=True,
        preferNeutral=False,
        distPriorityMap=None,
        shouldLog=False,
        priorityMatrix: MapMatrixInterface[float] | None = None
) -> typing.List[Path]:
    """
    Does black magic and shits out a spiderweb with numbers in it, sometimes the numbers are even right

    @param map:
    @param startTiles:
    startTiles is list of tiles that will be weighted with baseCaseFunc, OR dict (startPriorityObject, distance) = startTiles[tile]
    @param depth:
    @param valueFunc:
    valueFunc is (currentTile, priorityObject) -> POSITIVELY weighted value object
    @param baseCaseFunc:
    @param negativeTiles:
    @param skipTiles:
    @param searchingPlayer:
    @param priorityFunc:
    priorityFunc is (nextTile, currentPriorityobject) -> nextPriorityObject NEGATIVELY weighted
    @param skipFunc:
    @param priorityTiles:
    @param ignoreStartTile:
    @param incrementBackward:
    @param preferNeutral:
    @param distPriorityMap:
    @return:
    """
    useTrueValueGathered = True
    includeGatherTreeNodesThatGatherNegative = False
    shouldLog = False
    startTime = time.perf_counter()
    if negativeTiles is not None:
        negativeTiles = negativeTiles.copy()
    else:
        negativeTiles = set()

    teams = MapBase.get_teams_array(map)

    # TODO break ties by maximum distance from threat (ideally, gathers from behind our gen are better
    #           than gathering stuff that may open up a better attack path in front of our gen)

    # TODO factor in cities, right now they're not even incrementing. need to factor them into the timing and calculate when they'll be moved.
    if searchingPlayer == -2:
        if isinstance(startTiles, dict):
            searchingPlayer = next(iter(startTiles.keys())).player
        else:
            searchingPlayer = startTiles[0].player

    if shouldLog:
        logbook.info(f"Trying exp extension gather. Depth {depth}. Searching player {searchingPlayer}")
    if valueFunc is None:

        if shouldLog:
            logbook.info("Using emptyVal valueFunc")

        def default_value_func_max_gathered_per_turn(
                currentTile,
                priorityObject
        ):
            (
                threatDist,
                depthDist,
                realDist,
                negPrioTilesPerTurn,
                negGatheredSum,
                negArmySum,
                # xSum,
                # ySum,
                numPrioTiles
            ) = priorityObject

            if negArmySum >= 0 and not includeGatherTreeNodesThatGatherNegative:
                return None
            if currentTile.army < 2 or currentTile.player != searchingPlayer:
                return None

            value = 0 - negGatheredSum

            vt = 0
            if realDist > 0:
                vt = value / realDist

            prioObj = (vt,  # most army per turn
                       0 - threatDist,
                       # then by the furthest 'distance' (which when gathering to a path, weights short paths to the top of the path higher which is important)
                       0 - negGatheredSum,  # then by maximum amount gathered...?
                       0 - depthDist,  # furthest distance traveled
                       realDist,  # then by the real distance
                       # 0 - xSum,
                       # 0 - ySum
            )
            if shouldLog:
                logbook.info(f'VALUE {str(currentTile)} : {str(prioObj)}')
            return prioObj

        valueFunc = default_value_func_max_gathered_per_turn

    if priorityFunc is None:
        if shouldLog:
            logbook.info("Using emptyVal priorityFunc")

        def default_priority_func(nextTile, currentPriorityObject):
            (
                threatDist,
                depthDist,
                realDist,
                negPrioTilesPerTurn,
                negGatheredSum,
                negArmySum,
                #xSum,
                #ySum,
                numPrioTiles
            ) = currentPriorityObject
            negArmySum += 1
            negGatheredSum += 1
            if nextTile not in negativeTiles:
                if teams[searchingPlayer] == teams[nextTile.player]:
                    negArmySum -= nextTile.army
                    negGatheredSum -= nextTile.army
                # # this broke gather approximation, couldn't predict actual gather values based on this
                # if nextTile.isCity:
                #    negArmySum -= turns // 3
                else:
                    negArmySum += nextTile.army
                    if useTrueValueGathered:
                        negGatheredSum += nextTile.army

            if priorityMatrix:
                negGatheredSum += priorityMatrix[nextTile]
            if nextTile.isSwamp:
                negGatheredSum += 1
                negArmySum += 1

            # if nextTile.player != searchingPlayer and not (nextTile.player == -1 and nextTile.isCity):
            #    negDistanceSum -= 1
            # hacks us prioritizing further away tiles
            # if distPriorityMap is not None:
            #     negDistanceSum -= distPriorityMap[nextTile.x][nextTile.y]
            if priorityTiles is not None and nextTile in priorityTiles:
                numPrioTiles += 1
            realDist += 1
            depthDist += 1
            prioObj = (
                threatDist + 1,
                depthDist,
                realDist,
                numPrioTiles / max(1, depthDist),
                negGatheredSum,
                negArmySum,
                #xSum + nextTile.x,
                #ySum + nextTile.y,
                numPrioTiles
            )
            if shouldLog:
                logbook.info(f'PRIO {str(nextTile)} : {str(prioObj)}')
            # logbook.info("prio: nextTile {} got realDist {}, negNextArmy {}, negDistanceSum {}, newDist {}, xSum {}, ySum {}".format(nextTile.toString(), realDist + 1, 0-nextArmy, negDistanceSum, dist + 1, xSum + nextTile.x, ySum + nextTile.y))
            return prioObj

        priorityFunc = default_priority_func

    if baseCaseFunc is None:
        if shouldLog:
            logbook.info("Using emptyVal baseCaseFunc")

        def default_base_case_func(tile, startingDist):
            startArmy = tile.army
            # we would like to not gather to an enemy tile without killing it, so must factor it into the path. army value is negative for priority, so use positive for enemy army.
            # if useTrueValueGathered and tile.player != searchingPlayer:
            #     if shouldLog:
            #         logbook.info(
            #             f"tile {tile.toString()} was not owned by searchingPlayer {searchingPlayer}, adding its army {tile.army}")
            #     startArmy = tile.army

            initialDistance = 0
            if distPriorityMap is not None:
                initialDistance = distPriorityMap[tile]
            prioObj = (
                0 - initialDistance,
                startingDist,
                0,
                0,
                0,
                startArmy,
                # tile.x,
                # tile.y,
                0
            )
            if shouldLog:
                logbook.info(f"BASE CASE: {str(tile)} -> {str(prioObj)}")
            return prioObj

        baseCaseFunc = default_base_case_func

    startTilesDict: typing.Dict[Tile, typing.Tuple[typing.Any, int]] = {}
    if isinstance(startTiles, dict):
        for tile in startTiles.keys():
            if isinstance(startTiles[tile], int):
                distance = startTiles[tile]
                startTilesDict[tile] = (baseCaseFunc(tile, distance), distance)
            else:
                startTilesDict = startTiles

            negativeTiles.add(tile)
    else:
        for tile in startTiles:
            # then use baseCaseFunc to initialize their priorities, and set initial distance to 0
            startTilesDict[tile] = (baseCaseFunc(tile, 0), 0)
            negativeTiles.add(tile)

    for tile in startTilesDict.keys():
        (startPriorityObject, distance) = startTilesDict[tile]

        if shouldLog:
            logbook.info(f"Including tile {tile.x},{tile.y} in startTiles at distance {distance}")

    valuePerTurnPathPerTilePerDistance = SearchUtils.breadth_first_dynamic_max_per_tile_per_distance(
        map,
        startTilesDict,
        valueFunc,
        0.003,
        maxTurns=len(startTilesDict) * 2,
        maxDepth=depth,
        noNeutralCities=True,
        negativeTiles=negativeTiles,
        skipTiles=skipTiles,
        searchingPlayer=searchingPlayer,
        priorityFunc=priorityFunc,
        skipFunc=skipFunc,
        ignoreStartTile=ignoreStartTile,
        incrementBackward=incrementBackward,
        preferNeutral=preferNeutral,
        logResultValues=shouldLog,
        ignoreNonPlayerArmy=not useTrueValueGathered,
        ignoreIncrement=True,
        useGlobalVisitedSet=False,
        )

    paths: typing.List[Path] = []

    for tile, pathList in valuePerTurnPathPerTilePerDistance.items():
        for path in pathList:
            path = path.get_reversed()

            if path.value > 3:
                # these will get calculated by the real iterations
                continue

            paths.append(path)

    return paths


def _append_direct_capture_prefix_paths(
        move: Move,
        teams: typing.List[int],
        targetTeam: int,
        skipTiles: TileSet | EmptyTileSet,
        army_of: typing.Callable[[Tile], int],
        paths: list[Path],
        max_capture_turns: int,
) -> None:
    """
    Emit affordable multi-hop direct-capture prefixes (path length >= 2) that continue a one-move-cappable
    leaf move through additional enemy-team tiles, bounded by max_capture_turns hops.

    Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_capture_four_enemy_tiles_before_round_end:
    phase-3.5 edge extensions only built 1-2 tile combos, so a strong stack on the border of a multi-tile
    enemy column produced no candidate capturing more than the single leaf move. The gathered
    opposite-direction score then outbid the border entry even though the stack could afford every enemy
    tile in the column before round end. This bounded simple-path traversal surfaces those
    straight/turning prefixes so the knapsack can price the full capture chain; threat/exposure pricing is
    unchanged because each emitted path still flows through the same value/econ pipeline.

    @param move: the one-move-cappable leaf move whose source army seeds the traversal.
    @param teams: per-player team ids (MapBase.get_teams_array).
    @param targetTeam: the team whose tiles count as enemy captures.
    @param skipTiles: tiles that may not be used in any produced path.
    @param army_of: per-tile army reader (honors the army override matrix when present).
    @param paths: output list the produced Path objects are appended to.
    @param max_capture_turns: maximum number of capture hops (path length) to emit, >= 2.
    """
    frontier: list[tuple[tuple[Tile, ...], int]] = [
        ((move.source, move.dest), army_of(move.source) - 1 - army_of(move.dest))
    ]
    while frontier:
        tiles, remaining = frontier.pop()
        if len(tiles) - 1 >= max_capture_turns:
            continue
        for dest in sorted(tiles[-1].movableNoObstacles, key=lambda t: t.tile_index, reverse=True):
            if (dest in tiles or dest in skipTiles or dest.player < 0
                    or teams[dest.player] != targetTeam or dest.isSwamp
                    or dest.isCity or dest.isGeneral):
                continue
            next_remaining = remaining - 1 - army_of(dest)
            if next_remaining <= 0:
                continue
            next_tiles = (*tiles, dest)
            path = Path(next_remaining)
            for tile in next_tiles:
                path.add_next(tile)
            path.econValue = ENEMY_TILE_CAP_VALUE * (len(next_tiles) - 1)
            paths.append(path)
            frontier.append((next_tiles, next_remaining))


def find_all_two_move_edge_cap_combinations(
        map: MapBase,
        leafMoves: list[Move],
        skipTiles: TileSet | None = None,
        searchingPlayer: int = -2,
        targetTeam: int = -2,
        bonusMatrix: MapMatrixInterface[float] | None = None,
        shouldLog=True,
        armyOverrideMatrix: MapMatrixInterface[int] | None = None,
        direct_capture_turns: int = 0,
) -> typing.List[Path]:
    """
    For every not-one-move-cappable enemy leaf tile that has a non-1 us-tile next to it:
        Check for another us-tile next to it that added to the leafMove one would capture it in a 1-2 combo.
        Check for another us-tile adjacent to our source tile which added would cap, as a path-combo.

    @param map: the map.
    @param leafMoves: the leaf moves to build edge capture combos off of.
    @param skipTiles: tiles that may not be used in any produced path.
    @param searchingPlayer: the player we are expanding as.
    @param targetTeam: the team whose tiles count as enemy captures.
    @param bonusMatrix: per-tile econ bonus added to the econValue of every tile in each produced path.
    @param shouldLog: whether to log the produced paths.
    @param armyOverrideMatrix: if provided, per-tile army amounts read instead of tile.army (the same matrix flow expansion
        uses for predicted fog armies), so these combos don't claim captures of tiles the flow considers far more defended.
    @param direct_capture_turns: when >= 2, also emit affordable multi-hop direct-capture prefixes (up to this many
        capture hops, capped at 4) continuing one-move-cappable leaf moves into enemy-team tiles; 0 disables them.
    @return: the produced edge capture combo paths.
    """

    # Tests/test_Expansion.py::ExpansionTests.test_should_not_oscillate_army_between_two_own_tiles_instead_of_capturing_adjacent_enemy_tiles:
    # flow expansion overrides fogged enemy-attack-path tiles with a large predicted army AND gives them a big econ bonus. Using raw tile.army
    # here produced a fake cheap capture of the bonus tile (22,17->22,18->23,18->24,18 with 24,18 really predicted at ~40 army) that only
    # existed when the army sat on 22,17, so the bot stepped to 22,18, lost that option, stepped back, and bounced for 25 turns.
    armyRaw = armyOverrideMatrix.raw if armyOverrideMatrix is not None else None

    def _army(tile: Tile) -> int:
        if armyRaw is not None:
            return armyRaw[tile.tile_index]
        return tile.army

    teams = MapBase.get_teams_array(map)

    if searchingPlayer == -2:
        searchingPlayer = leafMoves[0].source.player
    if targetTeam == -2:
        targetPlayer = teams[leafMoves[0].dest.player]

    paths = []
    if skipTiles is None:
        skipTiles = EmptyTileSet()

    # For every not-one-move-cappable enemy leaf tile that has a non-1 us-tile next to it:
    #     Check for another us-tile next to it that added to the leafMove one would capture it in a 1-2 combo.
    #     Check for another us-tile adjacent to our source tile which added would cap, as a path-combo.
    for move in leafMoves:
        if (move.dest.player != -1 and teams[move.dest.player] != targetTeam) or move.source in skipTiles or move.dest in skipTiles:
            continue

        deficit = _army(move.dest) - _army(move.source) + 2
        if deficit <= 0:
            # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_capture_four_enemy_tiles_before_round_end:
            # a one-move-cappable leaf move is normally covered by leafMoves alone, but when the stack can keep
            # affording additional enemy tiles past the first capture, the single-capture candidate hides the
            # full multi-tile capture chain from the knapsack. Emit those bounded direct-capture prefixes here;
            # they still compete by the same Path.value/econ pipeline so threat pricing is preserved.
            if (direct_capture_turns >= 2
                    and move.dest.player >= 0
                    and teams[move.dest.player] == targetTeam
                    and not move.source.isSwamp and not move.dest.isSwamp
                    and not move.dest.isCity and not move.dest.isGeneral):
                _append_direct_capture_prefix_paths(
                    move, teams, targetTeam, skipTiles, _army, paths, min(4, direct_capture_turns))
            continue  # these are covered under leafmoves.

        for adjacentTile in move.source.movableNoObstacles:
            if adjacentTile.player != searchingPlayer or adjacentTile in skipTiles:
                continue

            nextTileDeficit = deficit - _army(adjacentTile) + 1
            if nextTileDeficit > 0:
                continue

            path = Path(0 - nextTileDeficit)
            path.add_next(adjacentTile)
            path.add_next(move.source)
            path.add_next(move.dest)
            path.econValue = ENEMY_TILE_CAP_VALUE if move.dest.player != -1 else 1.0
            paths.append(path)

            if nextTileDeficit <= -2:
                # check if we can cap TWO tiles with the extra tile we pulled
                for otherEn in move.dest.movableNoObstacles:
                    if otherEn in skipTiles:
                        continue
                    # Tests/test_Expansion.py::ExpansionTests.test_should_not_oscillate_army_between_two_own_tiles_instead_of_capturing_adjacent_enemy_tiles:
                    # capturing the second enemy tile INCREASES the deficit by its army (+1 for the tile left behind). This used to subtract the
                    # army, so bigger enemy tiles looked easier to double-cap and any adjacent enemy tile always passed.
                    nextNextDeficit = nextTileDeficit + _army(otherEn) + 1
                    if teams[otherEn.player] == targetTeam and nextNextDeficit <= 0:
                        # UnitTests/test_ExpandUtilsTwoMoveCombos.py::FindAllTwoMoveEdgeCapCombinationsTests.*:
                        # on a 4-connected grid (adjacentTile, move.source, move.dest, otherEn) is a 2x2
                        # square; when adjacentTile alone can afford otherEn -> move.dest it never needs
                        # move.source's army, so the friendly retraverse through move.source is dominated.
                        if (otherEn in adjacentTile.movableNoObstacles
                                and _army(adjacentTile) - (1 if otherEn.isSwamp else 0) >= _army(otherEn) + _army(move.dest) + 3):
                            continue
                        path = Path(0 - nextNextDeficit)
                        path.add_next(adjacentTile)
                        path.add_next(move.source)
                        path.add_next(move.dest)
                        path.add_next(otherEn)
                        # Tests/test_Expansion.py::ExpansionTests.test_should_expand_up_enemy_column_to_round_end:
                        # move.dest can be NEUTRAL (only otherEn is guaranteed enemy-team). Crediting ENEMY_TILE_CAP_VALUE * 2
                        # unconditionally paid 2.05 for a neutral capture, inflating pull-back paths like 12,8->11,8->10,8->9,8
                        # enough to outbid the committed column push and re-trigger the oscillation every turn.
                        path.econValue = ENEMY_TILE_CAP_VALUE + (ENEMY_TILE_CAP_VALUE if move.dest.player != -1 else 1.0)
                        paths.append(path)

        if _army(move.source) <= 1:
            continue

        for targetAdjacentFriendlyTile in move.dest.movableNoObstacles:
            if targetAdjacentFriendlyTile.player != searchingPlayer or targetAdjacentFriendlyTile in skipTiles or targetAdjacentFriendlyTile == move.source:
                continue

            nextTileDeficit = deficit - _army(targetAdjacentFriendlyTile) + 1
            if targetAdjacentFriendlyTile.player != searchingPlayer or nextTileDeficit > 0 or targetAdjacentFriendlyTile in skipTiles:
                continue

            doubleCapOnly = False
            if _army(targetAdjacentFriendlyTile) - 1 > _army(move.dest):
                # this tile is already in leaf moves capturing this tile directly, we don't need to double team it EXCEPT that we can potentially double cap?
                # for testing double cap, we wouldn't have evaled in the other direction so we can't create duplicate.
                # continue
                doubleCapOnly = True
            elif targetAdjacentFriendlyTile < move.source:
                # if this is a pair, don't double count it. Only check one of the two permutations of gather pairs.
                continue

            if not doubleCapOnly:
                path = MoveListPath([move, Move(targetAdjacentFriendlyTile, move.dest)])
                path.econValue = ENEMY_TILE_CAP_VALUE if move.dest.player != -1 else 1.0
                paths.append(path)

            if nextTileDeficit <= -2:
                # check if we can cap TWO tiles with the extra tile we pulled
                for otherEn in move.dest.movableNoObstacles:
                    if otherEn in skipTiles:
                        continue
                    # Tests/test_Expansion.py::ExpansionTests.test_should_not_oscillate_army_between_two_own_tiles_instead_of_capturing_adjacent_enemy_tiles:
                    # same sign fix as above, the second enemy tile's army adds to the deficit rather than reducing it.
                    nextNextDeficit = nextTileDeficit + _army(otherEn) + 1
                    if teams[otherEn.player] == targetTeam and nextNextDeficit <= 0:
                        path = MoveListPath([move, Move(targetAdjacentFriendlyTile, move.dest), Move(move.dest, otherEn)])
                        # Tests/test_Expansion.py::ExpansionTests.test_should_expand_up_enemy_column_to_round_end:
                        # same neutral-dest fix as the Path variant above: move.dest may be neutral, only otherEn is confirmed enemy.
                        path.econValue = ENEMY_TILE_CAP_VALUE + (ENEMY_TILE_CAP_VALUE if move.dest.player != -1 else 1.0)
                        paths.append(path)

    if bonusMatrix:
        bonusRaw = bonusMatrix.raw
        # Tests/test_Expansion.py::ExpansionTests.test_should_expand_up_enemy_column_to_round_end:
        # the bonus matrix is a CAPTURE bonus — friendly transit tiles in the path (e.g. the army-1 tile the stack
        # walks back through in pull-back paths like 12,8->11,8->10,8->9,8) must not earn it, otherwise re-entering
        # our own land inflates the econ value of oscillation-triggering retreat paths.
        searchingTeam = teams[searchingPlayer]
        for path in paths:
            for tile in path.tileList:
                if tile.player == -1 or teams[tile.player] != searchingTeam:
                    path.econValue += bonusRaw[tile.tile_index]

    logbook.info(f'find_all_two_move_edge_cap_combinations produced {len(paths)} paths. Exciting!')

    if shouldLog and len(paths) > 0:
        strs = []
        for path in paths:
            strs.append(f'  path: {path}')
        logbook.info(f'find_all_two_move_edge_cap_combinations produced paths:\n  {"\n  ".join(strs)}')

    return paths


def path_has_cities_and_should_wait(
        path: TilePlanInterface | None,
        friendlyPlayers,
        negativeTiles: typing.Set[Tile],
        territoryMap: MapMatrixInterface[int],
        remainingTurns: int
) -> bool:
    cityCount = 0
    for t in path.tileList:
        if (t.isCity or t.isGeneral) and t.player in friendlyPlayers:
            cityCount += 1

    if cityCount == 0:
        return False

    # if path.length >= remainingTurns:
    #     return False

    # TODO get better about this later
    assumeTerritoryTileValue = 1
    if remainingTurns > 20:
        # assume 2's, otherwise assume 1s
        assumeTerritoryTileValue = 2

    pathWorstCaseTurns = 0
    curArmy = 0
    turn = 0
    worstCaseArmy = 0
    for tile in path.tileList:
        tileRealArmyCost = tile.army
        tileArmyCost = tileRealArmyCost
        if tile.player in friendlyPlayers:
            tileRealArmyCost = 0 - tile.army
        elif tile.isNeutral:
            tileArmyCost = tileRealArmyCost
            tileProbPlayer = territoryMap[tile]
            if tileProbPlayer == -1:
                for m in tile.adjacents:
                    if not m.isNeutral:
                        tileProbPlayer = m.player

            if not tile.discovered and tileProbPlayer != -1:
                tileArmyCost += assumeTerritoryTileValue

        nextWorstCaseArmy = worstCaseArmy - tileRealArmyCost + 1
        nextArmy = curArmy - tileArmyCost + 1

        if curArmy > 0 and nextArmy <= 0 and pathWorstCaseTurns == 0:
            pathWorstCaseTurns = turn

        curArmy = nextArmy
        worstCaseArmy = nextWorstCaseArmy
        turn += 1
    #
    # if worstCaseArmy > 2:
    #     cappable = []
    #     for movable in path.tail.tile.movable:
    #         if movable.isObstacle or movable.army > worstCaseArmy - 2 or movable in negativeTiles:
    #             continue
    #         if movable.player not in friendlyPlayers:
    #             cappable.append(movable)
    #     if len(cappable) > 0:
    #         if DebugHelper.IS_DEBUGGING:
    #             logbook.info(f'  WORST CASE END ARMY {worstCaseArmy} (realArmy {curArmy}) CAN CAP MORE TILES, RETURNING FALSE ({str(path)})')
    #         return False

    if pathWorstCaseTurns != path.length and DebugHelper.IS_DEBUGGING:
        logbook.info(f'  WORST CASE TURNS {pathWorstCaseTurns} < path len {path.length} ({str(path)})')

    return True


def _group_expand_paths_by_crossovers(
    pathsCrossingTiles: typing.Dict[Tile, typing.List[TilePlanInterface]],
    multiTilePlanInterfaceDict: typing.Dict[Tile, typing.Dict[int, typing.Tuple[float, TilePlanInterface]]],
    groupPruneThreshold: int
) -> typing.Dict[int, typing.List[TilePlanInterface]]:
    pathGroupLookup = {}
    #
    # allPaths = []
    # combinedTurnLengths = 0
    # for tile in multiPathDict.keys():
    #     for val, p in multiPathDict[tile].values():
    #         allPaths.append((val, p))
    #         combinedTurnLengths += p.length
    # logbook.info(
    #     f'EXP MULT KNAP {len(multiPathDict)} grps, {len(allPaths)} paths, {remainingTurns} turns, combinedPathLengths {combinedTurnLengths}:')
    # for val, p in allPaths:
    #     logbook.info(f'    INPUT {val:.2f} len {p.length}: {str(p)}')
    #
    allPaths = []
    # initially group by starting tile
    # i = 0
    # for pathList in pathsCrossingTiles.values():
    #     for path in pathList:
    #         pathGroupLookup[path] = i
    #     allPaths.extend(pathList)
    #     i += 1

    i = 0
    for tile, distDict in multiTilePlanInterfaceDict.items():
        for dist, (value, path) in distDict.items():
            allPaths.append(path)
            pathGroupLookup[path] = i
            i += 1

    logbook.info(f'LEN ALLPATHS {len(allPaths)}')

    for path in allPaths:
        groupNumber = pathGroupLookup[path]
        _merge_path_groups_recurse(groupNumber, path, pathGroupLookup, pathsCrossingTiles)

    pathsGrouped: typing.Dict[int, typing.Set[TilePlanInterface]] = {}
    for path in allPaths:
        groupNumber = pathGroupLookup[path]
        try:
            groupList = pathsGrouped[groupNumber]
        except KeyError:
            groupList = set()
            pathsGrouped[groupNumber] = groupList
        groupList.add(path)

    final = {}
    for g, pathSet in pathsGrouped.items():
        if len(pathSet) > groupPruneThreshold:
            # If the group is pretty big, we would never pick a low value dist 4 over a high value dist 4, so prune those immediately.
            lookupByDist = {}
            for path in pathSet:
                try:
                    existing = lookupByDist[path.length]
                except KeyError:
                    existing = None
                if not existing or existing.econValue < path.econValue:
                    lookupByDist[path.length] = path

            final[g] = list(lookupByDist.values())
        else:
            final[g] = list(pathSet)

    return final


def _merge_path_groups_recurse(
        groupNumber: int,
        path: TilePlanInterface,
        pathGroupLookup: typing.Dict[TilePlanInterface, int],
        pathsCrossingTiles: typing.Dict[Tile, typing.List[TilePlanInterface]]):
    crossedGroups = set()
    for tile in path.tileList[0:10]:
        for crossedPath in pathsCrossingTiles[tile]:
            if crossedPath == path:
                continue
            # if crossedPath.tileList[-1] in path.tileSet or path.tileList[-1] in crossedPath.tileSet:
            #     continue

            crossedPathGroup = pathGroupLookup.get(crossedPath, None)
            if crossedPathGroup is None:
                # logbook.info(f'skipping missing pathGroup for {crossedPath}')
                continue

            if groupNumber == crossedPathGroup:
                continue

            if crossedPathGroup in crossedGroups:
                continue

            if DebugHelper.IS_DEBUGGING:
                logbook.info(f'path g{groupNumber} {str(path)}  @tile {tile}\r\n  crosses path g{crossedPathGroup} {str(crossedPath)}, converting')
            pathGroupLookup[crossedPath] = groupNumber
            crossedGroups.add(crossedPathGroup)
            _merge_path_groups_recurse(groupNumber, crossedPath, pathGroupLookup, pathsCrossingTiles)


def _get_tile_path_value(
        map: MapBase,
        tile,
        lastTile,
        negativeTiles,
        targetPlayers,
        searchingPlayer,
        enemyDistMap,
        generalDistMap,
        territoryMap,
        enemyDistPenaltyPoint,
        bonusCapturePointMatrix: MapMatrixInterface[float] | None) -> float:
    value = 0.0
    if tile in negativeTiles:
        value -= 0.1
        # or do nothing?
    else:

        if tile.player in targetPlayers:
            value += ENEMY_TILE_CAP_VALUE
            if tile.isCity and tile.army < 10:
                value += 15 - tile.army
        elif not tile.discovered and territoryMap.raw[tile.tile_index] in targetPlayers:
            value += 0.025
        elif not tile.visible and territoryMap.raw[tile.tile_index] in targetPlayers:
            value += 0.01
        if tile.player == -1:
            value += 1.0 - tile.army
            if tile.isCity and tile.army < 10:
                value += 25 - tile.army

        if tile.isSwamp:
            value -= 2.0

        # if tile.visible:
        #     value += 0.02
        # el
        if not tile.discovered:
            value += 0.01
        if bonusCapturePointMatrix is not None:
            value += bonusCapturePointMatrix.raw[tile.tile_index]

        # elif lastTile is not None and tile.player == searchingPlayer:
        #     value -= 0.05

        sourceEnDist = enemyDistMap.raw[lastTile.tile_index]
        destEnDist = enemyDistMap.raw[tile.tile_index]
        sourceGenDist = generalDistMap.raw[lastTile.tile_index]
        destGenDist = generalDistMap.raw[tile.tile_index]

        sourceDistSum = sourceEnDist + sourceGenDist
        destDistSum = destEnDist + destGenDist

        if destDistSum >= enemyDistPenaltyPoint:
            if destDistSum < sourceDistSum:
                # logbook.info(f"move {str(last)}->{str(tile)} was TOWARDS shortest path")
                value += 0.005

        if destDistSum == sourceDistSum:
            # logbook.info(f"move {str(last)}->{str(tile)} was flanking parallel to shortest path")
            value += 0.01

        if abs(destEnDist - destGenDist) <= abs(sourceEnDist - sourceGenDist):
            valueAdd = abs(destEnDist - destGenDist) / 400
            # logbook.info(
            #     f"move {last.toString()}->{tile.toString()} was moving towards the center, valuing it {valueAdd} higher")
            value += valueAdd

    return value


# Tests/test_Expansion.py::ExpansionTests.test_should_not_waste_expansion_move_into_enemy_imminent_capture:
# plain predicted-army paths need expansion pricing before they enter additional-option knapsacking.
def evaluate_simple_expansion_path_value(
        map: MapBase,
        path: Path,
        searchingPlayer: int,
        targetPlayer: int,
        turns: int,
        boardAnalysis: BoardAnalyzer,
        territoryMap: MapMatrixInterface[int],
        negativeTiles: typing.Set[Tile],
        bonusCapturePointMatrix: MapMatrixInterface[float] | None = None) -> float:
    """Value a simple tile path with the normal expansion tile and recapture-penalty model.

    This is for externally generated plain Paths (for example predicted enemy army routes) whose
    Path.value is remaining army rather than expansion economics. Composite plans such as
    interceptions must keep their own valuation and must not be routed through this evaluator.
    """
    teams = MapBase.get_teams_array(map)
    targetPlayers = [p for p, t in enumerate(teams) if teams[targetPlayer] == t]
    enemyDistMap = boardAnalysis.intergeneral_analysis.bMap
    generalDistMap = boardAnalysis.intergeneral_analysis.aMap

    enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 3
    if turns < 12:
        enemyDistPenaltyPoint -= 1
    if turns < 8:
        enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 4
    if turns < 5:
        enemyDistPenaltyPoint = boardAnalysis.inter_general_distance // 6
    if turns < 3:
        enemyDistPenaltyPoint = 0

    value = 0.0
    last = path.start.tile
    nextNode = path.start.next
    while nextNode is not None:
        tile = nextNode.tile
        value += _get_tile_path_value(
            map,
            tile,
            last,
            negativeTiles,
            targetPlayers,
            searchingPlayer,
            enemyDistMap,
            generalDistMap,
            territoryMap,
            enemyDistPenaltyPoint,
            bonusCapturePointMatrix)
        last = tile
        nextNode = nextNode.next

    return value - get_tile_plan_recapture_penalty(map, path, searchingPlayer)


def add_path_to_try_avoid_paths_crossing_tiles(
        path: TilePlanInterface,
        negativeTiles: typing.Set[Tile],
        tryAvoidSet: typing.Set[Tile],
        pathsCrossingTiles: typing.Dict[Tile, typing.List[TilePlanInterface]],
        addToNegativeTiles = False,
):
    for t in path.tileSet:
        tryAvoidSet.add(t)
        if addToNegativeTiles:
            negativeTiles.add(t)
        tileCrossList = pathsCrossingTiles.get(t, [])
        tileCrossList.append(path)
        if len(tileCrossList) == 1:
            pathsCrossingTiles[t] = tileCrossList


def move_can_cap_more(leafMove: Move) -> bool:
    """Returns whether a leafmove could continue capping tiles, or is a final cap."""
    capAmt = leafMove.source.army - leafMove.dest.army - 1
    canCapMoreOnPathWithNoSplit = False
    for nextCap in leafMove.dest.movable:
        if nextCap == leafMove.source:
            continue
        if nextCap.player != leafMove.source.player and capAmt - 1 > nextCap.army:
            canCapMoreOnPathWithNoSplit = True
            break

    return canCapMoreOnPathWithNoSplit


def knapsack_multi_paths(
        map: MapBase,
        searchingPlayer: int,
        friendlyPlayers,
        targetPlayers,
        remainingTurns: int,
        pathsCrossingTiles,
        multiPathDict: typing.Dict[Tile, typing.Dict[int, typing.Tuple[float, TilePlanInterface]]],
        territoryMap: MapMatrixInterface[int],
        postPathEvalFunction: typing.Callable[[Path, typing.Set[Tile]], float],
        negativeTiles: typing.Set[Tile],
        tryAvoidSet: typing.Set[Tile],
        perfTimer: PerformanceTimer,
        viewInfo: ViewInfo | None,
        valueOverrides: typing.Dict[TilePlanInterface, typing.Tuple[float, int]] | None = None,
        leafMoves: typing.List[Move] | None = None,
) -> typing.Tuple[TilePlanInterface | None, typing.List[TilePlanInterface], int, int, int, int]:
    """
    Returns firstPath, allPaths, totalTurns, tileValues, totalValue

    @param map:
    @param searchingPlayer:
    @param friendlyPlayers:
    @param targetPlayers
    @param remainingTurns:
    @param pathsCrossingTiles:
    @param multiPathDict:
    @param territoryMap:
    @param postPathEvalFunction:
    @param negativeTiles:
    @param tryAvoidSet:
    @param perfTimer:
    @param viewInfo:
    @param valueOverrides: path->(value, dist)
    @param leafMoves: optionally include leafMoves. Will be used to backfill any gaps in the knapsack
    @return:
    """
    startTime = time.perf_counter()
    with perfTimer.begin_move_event(f'_group_expand_paths_by_crossovers multiPathStartTiles {len(multiPathDict)}, crossedTiles {len(pathsCrossingTiles)}'):
        tilePathGroupsRebuilt: typing.Dict[int, typing.List[TilePlanInterface]] = _group_expand_paths_by_crossovers(
            pathsCrossingTiles,
            multiPathDict,
            groupPruneThreshold=min(remainingTurns, 20))

    with perfTimer.begin_move_event(f'input prep after _group_expand_paths_by_crossovers'):
        allPaths = []
        combinedTurnLengths = 0
        groupsWithPaths = 0
        for grp, paths in tilePathGroupsRebuilt.items():
            if len(paths) > 0:
                groupsWithPaths += 1

        for tile in multiPathDict.keys():
            pathValues = multiPathDict[tile].values()
            for val, p in pathValues:
                allPaths.append((val, p))
                combinedTurnLengths += p.length
        logbook.info(
            f'EXP MULT KNAP {groupsWithPaths} grps, {len(allPaths)} paths, {remainingTurns} turns, combinedPathLengths {combinedTurnLengths} (used {time.perf_counter() - startTime:.4f}s):')
        startTime = time.perf_counter()
        if DebugHelper.IS_DEBUGGING:
            for val, p in allPaths:
                dist = p.length
                if valueOverrides is not None:
                    tpl = valueOverrides.get(p, None)
                    if tpl is not None:
                        floatVal, dist = tpl
                logbook.info(f'    INPUT {val:.2f} dist {dist}: {str(p)}')

    with perfTimer.begin_move_event(f'extract knap multi-path run'):
        maxPaths, totalValue = extract_paths_from_knapsack_groups(
            map,
            searchingPlayer,
            friendlyPlayers,
            targetPlayers,
            remainingTurns,
            tilePathGroupsRebuilt,
            negativeTiles,
            postPathEvalFunction,
            territoryMap,
            tryAvoidSet,
            valueOverrides,
            perfTimer,
            leafMoves)

    with perfTimer.begin_move_event(f'post path conversion / postPathEvalFunction'):
        logbook.info(
            f'MEXPX {totalValue}v num paths {len(maxPaths)} (used {time.perf_counter() - startTime:.4f}s)')

    return maxPaths, totalValue


def knapsack_multi_paths_no_crossover(
        map: MapBase,
        searchingPlayer: int,
        friendlyPlayers: typing.List[int],
        targetPlayers: typing.List[int],
        remainingTurns: int,
        pathsCrossingTiles,
        multiPathDict: typing.Dict[Tile, typing.Dict[int, typing.Tuple[float, TilePlanInterface]]],
        territoryMap: MapMatrixInterface[int],
        postPathEvalFunction: typing.Callable[[Path, typing.Set[Tile]], float],
        negativeTiles: typing.Set[Tile],
        tryAvoidSet: typing.Set[Tile],
        perfTimer: PerformanceTimer,
        viewInfo: ViewInfo | None,
        valueOverrides: typing.Dict[TilePlanInterface, typing.Tuple[float, int]] | None = None,
        leafMoves: typing.List[Move] | None = None
) -> typing.Tuple[TilePlanInterface | None, typing.List[TilePlanInterface], int, int, int, int]:
    """
    Returns firstPath, allPaths, totalTurns, tileValues, totalValue

    @param map:
    @param searchingPlayer:
    @param friendlyPlayers:
    @param targetPlayers
    @param remainingTurns:
    @param pathsCrossingTiles:
    @param multiPathDict:
    @param territoryMap:
    @param postPathEvalFunction:
    @param negativeTiles:
    @param tryAvoidSet:
    @param viewInfo:
    @param valueOverrides: path->(value, dist)
    @param leafMoves: optionally include leafMoves. Will be used to backfill any gaps in the knapsack
    @return:
    """
    startTime = time.perf_counter()

    allPaths = []
    groupsWithPaths = 0
    groups = {}

    # group cityPaths by first tile captured, instead
    cityPaths = {}

    with perfTimer.begin_move_event(f'no crossover group builder multiPathStartTiles {len(multiPathDict)}, crossedTiles {len(pathsCrossingTiles)} (unused)'):
        for tile, pathsByDist in multiPathDict.items():
            if len(pathsByDist) == 0:
                continue

            groupsWithPaths += 1
            groupPaths = []

            for dist, pathTuple in pathsByDist.items():
                val, p = pathTuple

                # if (tile.isCity or tile.isGeneral) and p.length < 5:
                if (tile.isCity or tile.isGeneral) and dist < remainingTurns // 2:
                    # if coming from a city, group by the first tile captured instead of by the city itself...?
                    groupTile = tile
                    for t in p.tileSet:
                        if not map.is_player_on_team_with(tile.player, t.player):
                            groupTile = t
                            break

                    existingGroup = groups.get(groupTile, [])
                    existingGroup.append(p)

                    groups[groupTile] = existingGroup

                    continue

                groupPaths.append(p)

            groups[tile] = groupPaths

        combinedTurnLengths = 0
        for tile in multiPathDict.keys():
            pathValues = multiPathDict[tile].values()
            for val, p in pathValues:
                allPaths.append((val, p))
                combinedTurnLengths += p.length
        logbook.info(
            f'EXP MULT NO CROSS KNAP {groupsWithPaths} grps, {len(allPaths)} paths, {remainingTurns} turns, combinedPathLengths {combinedTurnLengths} (used {time.perf_counter() - startTime:.4f}s):')
        startTime = time.perf_counter()
        if DebugHelper.IS_DEBUGGING:
            for val, p in allPaths:
                logbook.info(f'    INPUT {val:.2f} len {p.length}: {str(p)}')

    with perfTimer.begin_move_event(f'extract knap no cross'):
        maxPaths, totalValue = extract_paths_from_knapsack_groups(
            map,
            searchingPlayer,
            friendlyPlayers,
            targetPlayers,
            remainingTurns,
            groups,
            negativeTiles,
            postPathEvalFunction,
            territoryMap,
            tryAvoidSet,
            valueOverrides,
            perfTimer,
            leafMoves)

    with perfTimer.begin_move_event(f'postPathEvalFunction'):
        logbook.info(
            f'MEXPNX {totalValue}v num paths {len(maxPaths)} (used {time.perf_counter() - startTime:.4f}s)')

    return maxPaths, totalValue


def get_multiple_choice_expansion_knapsack_val_converter(valueOverrides, postPathEvalFunction, negativeTiles):
    def multiple_choice_knapsack_expansion_path_value_converter(p: TilePlanInterface) -> typing.Tuple[int, int]:
        floatVal = -10000
        dist = p.length
        if valueOverrides is not None:
            tpl = valueOverrides.get(p, None)
            if tpl is not None:
                floatVal, dist = tpl

        if floatVal == -10000:
            floatVal = postPathEvalFunction(p, negativeTiles)

        intVal = int(floatVal * 10000.0)
        return intVal, dist

    valFunc = multiple_choice_knapsack_expansion_path_value_converter
    return valFunc


def extract_paths_from_knapsack_groups(
        map,
        searchingPlayer,
        friendlyPlayers,
        targetPlayers,
        remainingTurns,
        groups,
        negativeTiles,
        postPathEvalFunction,
        territoryMap,
        tryAvoidSet,
        valueOverrides,
        perfTimer: PerformanceTimer,
        leafMoves: typing.List[Move],
):
    with perfTimer.begin_move_event('get_multiple_choice_expansion_knapsack_val_converter'):
        valFunc = get_multiple_choice_expansion_knapsack_val_converter(valueOverrides, postPathEvalFunction, negativeTiles)

    totalValue, maxPaths = expansion_knapsack_gather_iteration(
        remainingTurns,
        groups,
        perfTimer,
        shouldLog=DebugHelper.IS_DEBUGGING,
        valueFunc=valFunc
    )

    effectiveTotalValue = 0
    effectiveNegativeTiles = negativeTiles.copy()

    for selectedPath in maxPaths:
        if issubclass(type(selectedPath), Path):
            # force a recalculation... We are caching the postPathEvalFunction output internally per path LOL.
            selectedPath.econValue = 0.0
        pathValue = None
        if valueOverrides is not None:
            overrides = valueOverrides.get(selectedPath, None)
            if overrides is not None:
                pathValue, _ = overrides

        if pathValue is None:
            pathValue = postPathEvalFunction(selectedPath, effectiveNegativeTiles)
            # logbook.info(f'val {pathValue:.2f} for path {selectedPath}')
            effectiveNegativeTiles.update(selectedPath.tileSet)
        else:
            for t in selectedPath.tileList:
                if t not in effectiveNegativeTiles:
                    effectiveNegativeTiles.add(t)
                else:
                    if t.player in targetPlayers:
                        pathValue -= TARGET_CAP_VALUE
                    elif t.player == -1:
                        pathValue -= NEUTRAL_CAP_VALUE
                    else:
                        # friendly tile, don't subtract anything
                        pass

        effectiveTotalValue += int(pathValue * 10000.0)

    if effectiveTotalValue != totalValue:
        logbook.info(f'Decreased totalValue from {totalValue:.2f} to {effectiveTotalValue:.2f} for {len(maxPaths)} paths.')

    return maxPaths, effectiveTotalValue


def _add_expansion_to_view_info(path: TilePlanInterface, otherPaths: typing.List[TilePlanInterface], viewInfo: ViewInfo, colors: typing.Tuple[int, int, int]):
    r, g, b = colors
    for curPath in otherPaths:
        if viewInfo:
            # draw other paths darker
            alpha = 190
            minAlpha = 100
            alphaDec = 5
            viewInfo.paths.appendleft(PathColorer(curPath, max(0, r-40), max(0, g-40), max(0, b-40), alpha, alphaDec, minAlpha))

    # draw maximal path brighter
    alpha = 255
    minAlpha = 200
    alphaDec = 0
    if viewInfo:
        # viewInfo.paths = deque(where(viewInfo.paths, lambda pathCol: pathCol.path != path))
        viewInfo.paths.appendleft(PathColorer(path, r, g, b, alpha, alphaDec, minAlpha))


def _try_include_alt_sourced_path(
        map: MapBase,
        searchingPlayer: int,
        defaultNoPathValue,
        multiPathDict,
        negativeTiles,
        planOption: TilePlanInterface,
        planOptions: typing.List[typing.Tuple[int, float, TilePlanInterface]],  # cityCount, value, plan/path
        pathsCrossingTiles,
        postPathEvalFunction,
        tryAvoidSet,
        useIterativeNegTiles,
        baseValueOverride: float | None = None,
        turnOverride: int = -1,
        logEntries: typing.List[str] | None = None,
        viewInfo: ViewInfo | None = None,
):
    value = baseValueOverride
    if value is None:
        # TODO override here
        value = postPathEvalFunction(planOption, negativeTiles)

    if value <= 0:
        return

    cityCount = 0
    for tile in planOption.tileSet:
        if (tile.isGeneral or tile.isCity) and map.is_player_on_team_with(tile.player, searchingPlayer):
            cityCount += 1

    planOptions.append((cityCount, value, planOption))
    add_path_to_try_avoid_paths_crossing_tiles(
        planOption,
        negativeTiles,
        tryAvoidSet,
        pathsCrossingTiles,
        addToNegativeTiles=useIterativeNegTiles)

    firstMove = planOption.get_first_move()
    if firstMove is None:
        noFirstMoveMsg = (
            f'skipping alt option with no first move: {str(planOption)} '
            f'value={value} {_format_no_first_move_plan_details(planOption)}')
        if logEntries is not None:
            logEntries.append(noFirstMoveMsg)
        if viewInfo is not None:
            viewInfo.add_info_line(noFirstMoveMsg)
        return

    startTile = firstMove.source
    curTileDict = multiPathDict.get(startTile, {})
    if turnOverride == -1:
        turnOverride = planOption.length
    existingMax, existingPath = curTileDict.get(turnOverride, defaultNoPathValue)
    if value > existingMax:
        if logEntries is not None and USE_DEBUG_LOGGING:
            logEntries.append(
                f'altOpt {str(startTile)}@{turnOverride}t BETTER than existing:\r\n'
                f'   new   {value} {str(planOption)}\r\n'
                f'   exist {existingMax} {str(existingPath)}')
        curTileDict[planOption.length] = (value, planOption)
    else:
        if logEntries is not None and USE_DEBUG_LOGGING:
            logEntries.append(
                f'altOpt for {str(startTile)}@{turnOverride}t worse than existing:\r\n      bad {value} {str(planOption)}\r\n   exist {existingMax} {str(existingPath)}')
    multiPathDict[startTile] = curTileDict


def _get_capture_counts(
        searchingPlayer: int,
        friendlyPlayers: typing.List[int],
        targetPlayers: typing.List[int],
        mainPath: TilePlanInterface | None,
        otherPaths: typing.List[TilePlanInterface],
        negativeTiles: typing.Set[Tile],
        valueOverrides: typing.Dict[TilePlanInterface, typing.Tuple[float, int]] | None = None,
        leafMoves: typing.List[Move] | None = None
) -> CaptureCounts:
    """
    Returns physical capture counts plus legacy enemy-capture value equivalents used only by expansion
    capacity heuristics. Enemy/neutral totals include city tiles, with the city portions also broken out
    separately. Negative tiles dont count towards the sums but do count towards turns used.

    @param mainPath:
    @param otherPaths:
    @param negativeTiles:
    @return:
    """

    allPaths = []
    if mainPath is not None:
        allPaths.append(mainPath)

    allPaths.extend(otherPaths)
    allPaths = sorted(allPaths, key=lambda p: p.length, reverse=True)
    visitedByPaths = set()
    visited = negativeTiles.copy()
    enemyCapped = 0
    neutralCapped = 0
    enemyCityCapped = 0
    neutralCityCapped = 0
    enemyCaptureValueEquivalents = 0
    turnsUsed = 0
    removedTurns = 0

    candidateRemoves = []

    for path in allPaths:
        pTurnsUsed = -1  # first tile in a path doesn't count
        pNeutCap = 0
        pEnCap = 0
        pNeutCityCap = 0
        pEnCityCap = 0
        pEnCapValueEquivalent = 0
        validTiles = 0

        for tile in path.tileList:
            pTurnsUsed += 1
            if tile in visitedByPaths:
                continue
            validTiles += 1
            visitedByPaths.add(tile)
            if tile in visited:
                continue
            visited.add(tile)

            if tile.player not in friendlyPlayers:
                if tile.player not in targetPlayers:
                    pNeutCap += 1
                    if tile.isCity:
                        pNeutCityCap += 1
                else:
                    pEnCap += 1
                    pEnCapValueEquivalent += 1
                    if tile.isCity:
                        pEnCityCap += 1

        if validTiles == 0:
            logbook.info(f'COMPLETELY BAD PATH {path} WILL BE PRUNED, pTurnsUsed {pTurnsUsed}, pNeutCap {pNeutCap}, pEnCap {pEnCap}')
            removedTurns += path.length
            try:
                otherPaths.remove(path)
                continue
            except:
                if path != mainPath:
                    logbook.error(f'unable to remove path {path}...????')
                    pass

        if isinstance(path, LaunchPlanOption):
            # UnitTests/test_ExpandUtilsCaptureCounts.py::ExpandUtilsCaptureCountsTests.test_value_override_does_not_invent_enemy_tile_captures:
            # launch follow-up captures are extrapolated capacity units, not tile-backed captures
            # in the plan forest. Keep them out of the displayed physical counts while preserving
            # them for the legacy capacity heuristic, and exempt launches from the generic
            # 'mostly-revisiting' prune threshold (an elif for other plans).
            pTurnsUsed = path.length
            pEnCapValueEquivalent += path.followup_captures
        elif validTiles < 2 * path.length // 3 and (pNeutCap + 2 * pEnCap) / pTurnsUsed < 1.0:
            candidateRemoves.append((pTurnsUsed, pNeutCap, pEnCap, pNeutCityCap, pEnCityCap, pEnCapValueEquivalent, validTiles, path))
            continue
        elif validTiles > 0 and valueOverrides is not None:
            # UnitTests/test_ExpandUtilsCaptureCounts.py::ExpandUtilsCaptureCountsTests.test_value_override_does_not_invent_enemy_tile_captures:
            # override econ can include city/intercept effects that are not physical tile captures. Keep
            # those effects out of the displayed tile counts, but preserve them as explicitly named
            # value-equivalents for legacy expansion-capacity heuristics calibrated in capture units.
            overrides = valueOverrides.get(path, None)
            if overrides is not None:
                overVal, overTurns = overrides
                totalCapSoFar = pEnCap * 2 + pNeutCap
                missing = int(overVal - totalCapSoFar)
                if missing > 0:
                    pEnCapValueEquivalent += missing // 2
                pTurnsUsed = overTurns

        turnsUsed += pTurnsUsed
        neutralCapped += pNeutCap
        enemyCapped += pEnCap
        neutralCityCapped += pNeutCityCap
        enemyCityCapped += pEnCityCap
        enemyCaptureValueEquivalents += pEnCapValueEquivalent

    if leafMoves:
        leafIdx = 0
        while removedTurns > 0 and leafIdx < len(leafMoves):
            move = leafMoves[leafIdx]
            if move.source not in visited and move.dest not in visited:
                logbook.info(f'subbing in leafmove {move} in place of bad move paths')
                newPath = Path()
                newPath.add_next(move.source)
                newPath.add_next(move.dest)
                if move.dest.player == -1:
                    newPath.econValue = 1.0
                    neutralCapped += 1
                    if move.dest.isCity:
                        neutralCityCapped += 1
                else:
                    newPath.econValue = 2.0
                    enemyCapped += 1
                    enemyCaptureValueEquivalents += 1
                    if move.dest.isCity:
                        enemyCityCapped += 1
                turnsUsed += 1
                visited.add(move.source)
                visited.add(move.dest)
                otherPaths.append(newPath)
                removedTurns -= 1
            leafIdx += 1

        for (pTurnsUsed, pNeutCap, pEnCap, pNeutCityCap, pEnCityCap, pEnCapValueEquivalent, validTiles, path) in sorted(candidateRemoves):
            leavesToAdd = []
            while len(leavesToAdd) < pTurnsUsed and leafIdx < len(leafMoves):
                move = leafMoves[leafIdx]
                if move.source not in visited and move.dest not in visited:
                    logbook.info(f'MAYBE subbing in leafmove {move} in place of bad move path len {pTurnsUsed}')
                    leavesToAdd.append(move)
                    visited.add(move.source)
                    visited.add(move.dest)
                leafIdx += 1

            if len(leavesToAdd) == path.length:
                logbook.info(f'WHOO SUBBING OUT BAD PATH WITH LEAFMOVES! Bad path len {pTurnsUsed} {path}')
                try:
                    otherPaths.remove(path)
                except:
                    logbook.error(f'unable to remove path {path}...????')
                    pass

                for move in leavesToAdd:
                    newPath = Path()
                    newPath.add_next(move.source)
                    newPath.add_next(move.dest)
                    if move.dest.player == -1:
                        newPath.econValue = 1.0
                        neutralCapped += 1
                        if move.dest.isCity:
                            neutralCityCapped += 1
                    else:
                        newPath.econValue = 2.0
                        enemyCapped += 1
                        enemyCaptureValueEquivalents += 1
                        if move.dest.isCity:
                            enemyCityCapped += 1

                    turnsUsed += 1
                    visited.add(move.source)
                    visited.add(move.dest)
                    otherPaths.append(newPath)

            if validTiles > 0 and valueOverrides is not None:
                # UnitTests/test_ExpandUtilsCaptureCounts.py::ExpandUtilsCaptureCountsTests.test_value_override_does_not_invent_enemy_tile_captures:
                # candidate-removal accounting uses the same split physical/value-equivalent rule as the
                # main path loop.
                overrides = valueOverrides.get(path, None)
                if overrides is not None:
                    overVal, overTurns = overrides
                    totalCapSoFar = pEnCap * 2 + pNeutCap
                    missing = int(overVal - totalCapSoFar)
                    if missing > 0:
                        pEnCapValueEquivalent += missing // 2
                    pTurnsUsed = overTurns

            turnsUsed += pTurnsUsed
            neutralCapped += pNeutCap
            enemyCapped += pEnCap
            neutralCityCapped += pNeutCityCap
            enemyCityCapped += pEnCityCap
            enemyCaptureValueEquivalents += pEnCapValueEquivalent

    return CaptureCounts(
        turns_used=turnsUsed,
        enemy_captured=enemyCapped,
        neutral_captured=neutralCapped,
        enemy_cities_captured=enemyCityCapped,
        neutral_cities_captured=neutralCityCapped,
        enemy_capture_value_equivalents=enemyCaptureValueEquivalents,
        visited=visited)


def _get_uncertainty_capture_rating(friendlyPlayers: typing.List[int], path: TilePlanInterface, deferCityGen: bool = False) -> float:
    """
    Calculates a rating for a path based on uncertainty and capture potential.

    @param friendlyPlayers: List of player IDs that are considered friendly
    @param path: The path to evaluate
    @param deferCityGen: Whether to defer city generation

    @return: A float rating representing the capture potential
    """
    # rating = max(0, path.value) ** 0.5
    if isinstance(path, InterceptionOptionInfo):
        if path.requiredDelay > 0:
            # intercepts with delay MUST not be played this turn.
            return -200 + path.length
        return 0.0

    if isinstance(path, LaunchPlanOption):
        # A launch route originates on the general, so the generic gen/city-source
        # penalty and fog/enemy uncertainty ratings would double-count travel that
        # econValue/length already price. Return neutral so ranking is pure
        # econ-per-turn for launch options.
        return 0.0

    # ok actually, we want to play in this order:
    #   stuff with lots of army remaining?
    #   observed enemy captures first because their ownership is reliable
    #   fog neutral captures next because they could be better than expected (unless FFA?)
    #   enemy predicted captures last because they are most likely to turn out to be worse than expected
    #   stuff closer to us first?

    rating = 2 - 2
    # # if isinstance(path, Path):
    # if path.value >= 0:
    #     rating = (path.value ** 0.5) / 5
    if path.tileList[0].isCity or path.tileList[0].isGeneral:
        rating -= 1.0 / (path.tileList[0].army + 1) + 0.1 * path.length
        if deferCityGen:
            # Tiebreak city/general moves by moving the one with more captures first, letting us push down lines without splitting a line earlier
            rating -= 30

    for t in path.tileList[1:]:
        enemyTile = t.player != -1 and t.player not in friendlyPlayers
        if enemyTile:
            # UnitTests/test_BotExpansionOps.py::BotExpansionOpsUnitTests.test_uncertainty_treats_observed_fog_enemy_like_visible_enemy:
            # enemy ownership we directly observed is equivalent to current vision for this tiebreak
            # after the tile returns to fog. Undiscovered enemy ownership is only a temp-fog inference, so
            # it receives the small base capture tiebreak rather than the observed-ownership premium.
            rating += 0.05
            if t.visible or (t.discovered and not t.isTempFogPrediction):
                rating += 0.3

        if t.visible:
            if t.player in friendlyPlayers:
                if t.isGeneral or t.isCity:
                    # if not deferring general / city then move these early to have more chance of a second push from them i guess? TODO probably wrong
                    rating += 0.1
                    if deferCityGen:
                        rating -= 2.1
                if t.army == 1:
                    rating -= 0.3
            elif t.player not in friendlyPlayers and t.isCity:
                rating += 50
            continue

        if t.player == -1:
            rating += 0.1
            if not t.discovered:
                rating += 0.1
        elif enemyTile:
            if t.isCity:
                rating += 50

        # if t.player not in friendlyPlayers:
        #     rating += 0.5
        #     if t.player >= 0:
        #         rating += 1.0
        #         if not t.visible:
        #             rating += 1.0
        #         if not t.discovered:
        #             rating += 2.0
        # if not t.visible:
        #     rating += 0.25
        # if not t.discovered:
        #     rating += 0.1
    if DebugHelper.IS_DEBUG_OR_UNIT_TEST_MODE:
        logbook.info(f'uncertainty rating {rating:.3f} for {path.tileList[0]} {path}')

    return rating


def find_optimal_expansion_path_to_move_first(
        map,
        maxPaths: typing.List[TilePlanInterface],
        negativeTiles,
        originalNegativeTiles,
        postPathEvalFunction,
        remainingTurns,
        searchingPlayer,
        friendlyPlayers,
        territoryMap,
        valueOverrides: typing.Dict[TilePlanInterface, typing.Tuple[float, int]] | None = None,
) -> TilePlanInterface | None:
    """Select an executable expansion option using the standard city and uncertainty ordering."""
    fogOption = next((option for option in maxPaths if isinstance(option, FogInterceptLaunchOption)), None)
    if fogOption is not None:
        # Tests/test_FlowExpansion.py::FlowExpansionTests.test_should_gather_before_choke_launch_at_round_start:
        # Leave slack for an admitted choke gather or a funded intercept. While
        # staging, only spend spare turns on independent neutral leaf captures.
        slack = min(fogOption.capture_cutoff - map.turn, remainingTurns) - fogOption.path.length
        maxPaths = [option for option in maxPaths
                    if not isinstance(option, (LaunchPlanOption, First25ExpansionPlanOption))
                    and option.requiredDelay == 0 and 0 < option.length <= slack and option.econValue > 0]
        if fogOption.is_staging:
            maxPaths = [option for option in maxPaths
                        if option.length == 1 and (move := option.get_first_move()) is not None
                        and move.source.army == 2 and move.dest.player == -1
                        and not (move.source.isCity or move.source.isGeneral)]
        if not maxPaths:
            return fogOption
        # UnitTests/test_LaunchPlanOption.py::LaunchPlanOptionUnitTests.test_funded_fog_launch_competes_without_renewing_capture_slack:
        # A funded march competes with work that fits before it, not just with
        # the absence of such work.
        if not fogOption.is_staging:
            maxPaths.append(fogOption)

    # playerCities = list(map.players[searchingPlayer].cities)
    # if map.players[searchingPlayer].general is not None:
    #     playerCities.append(map.players[searchingPlayer].general)

    sumTurns = 0
    for path in maxPaths:
        sumTurns += path.length

    deferringCityGen = True
    # TODO figure out when to re-enable this, because this if statement was VERY wrong, completely fucking us early game.
    # if sumTurns < remainingTurns - 1:
    #     deferringCityGen = True

    waitingPaths = set()
    pathVals: typing.Dict[TilePlanInterface, float] = {}
    pathTurns: typing.Dict[TilePlanInterface, int] = {}
    pathUncertaintyRatings: typing.Dict[TilePlanInterface, float] = {}
    cityCapturePaths: typing.Set[TilePlanInterface] = set()
    primaryPaths: list[TilePlanInterface] = []
    deferredLaunches: list[LaunchPlanOption] = []
    for p in maxPaths:
        if isinstance(p, LaunchPlanOption) and p.launch_turn > map.turn:
            deferredLaunches.append(p)
        else:
            primaryPaths.append(p)

    def evaluate_path(p: TilePlanInterface) -> None:
            thisVal = postPathEvalFunction(p, originalNegativeTiles)
            thisTurns = p.length
            if valueOverrides is not None:
                overrides = valueOverrides.get(p, None)
                if overrides is not None:
                    thisVal, thisTurns = overrides

            # UnitTests/test_fix_expandutils_zerodiv.py::ExpandUtilsZeroDivRegressionTests.test_zero_turn_value_override_does_not_divide_by_zero:
            # zero-length in-place city options are legal additional expansion candidates. Use the
            # established max(length, 1) econ-per-turn convention instead of dividing by zero.
            thisVt = thisVal / max(thisTurns, 1)
            thisUncertainty = _get_uncertainty_capture_rating(friendlyPlayers, p, deferringCityGen)
            thisUncertainty = thisUncertainty / (thisTurns + 1)

            pathVals[p] = thisVal
            pathTurns[p] = thisTurns
            pathUncertaintyRatings[p] = thisUncertainty
            if not isinstance(p, WrpHuntOption) and _plan_captures_city(p, friendlyPlayers):
                cityCapturePaths.add(p)

            if valueOverrides is not None and p in valueOverrides:
                return
            shouldWait = p.requiredDelay > 0 or (
                    not isinstance(p, (LaunchPlanOption, WrpHuntOption))
                    and path_has_cities_and_should_wait(
                        p,
                        friendlyPlayers,
                        negativeTiles,
                        territoryMap,
                        remainingTurns))
            if shouldWait:
                waitingPaths.add(p)

    for p in primaryPaths:
        evaluate_path(p)

    # Tests/test_Expansion.py::ExpansionTests.test_should_not_defer_usable_launch_into_round_end:
    # the launch_turn gate protects pre-launch expansion and timing-synced attacks, but when no
    # non-launch candidate evaluates to positive value, the gate only manufactures dead turns:
    # in the fQ6kJJI6Q t76 repro the bundles other entries were city/gen-deferral-penalized
    # nonstarters (v -10000) while the launch was the only productive use of the army, and the
    # bot no-opd 6 straight turns waiting for t82. A launch chain also self-uses regen as the
    # general feeds the moving column, so round-end capacity is not a reason to wait. Release
    # only when the executable alternatives are actively negative; neutral or absent alternatives
    # do not prove the pre-launch gate is manufacturing dead turns. Never release in FFA, where
    # holding back while others fight is correct.
    if (deferredLaunches and primaryPaths and map.remainingPlayers <= 2
            and all(v < 0 for v in pathVals.values())):
        for p in deferredLaunches:
            evaluate_path(p)

    sumWaiting = 0
    for waitingPath in waitingPaths:
        sumWaiting += waitingPath.length

    if sumWaiting > remainingTurns - 1:  # - 2
        logbook.info(f'bypassing {len(waitingPaths)} waiting city paths with total turns {sumWaiting} due to them covering most of the expansion plan remaining {remainingTurns}')
        waitingPaths = set()

    if len(waitingPaths) == len(maxPaths):
        waitingPaths = set()

    has_hunt = any(isinstance(option, WrpHuntOption) for option in maxPaths)

    def urgency(option: TilePlanInterface | None) -> int:
        """Rank a packed hunt above routine spending, never ahead of a ready intercept."""
        if isinstance(option, WrpHuntOption):
            return 1
        if has_hunt and isinstance(option, InterceptionOptionInfo) and option.requiredDelay == 0:
            return 2
        return 0

    maxVal = -10000
    maxVt = -1000
    maxUncertainty = -10000
    path: TilePlanInterface | None = None
    for p in maxPaths:
        # Un-evaluated paths have no entry in pathVals/pathTurns/pathUncertaintyRatings and
        # must be skipped before those dicts are read. Deferred launches are un-evaluated
        # while their launch_turn gate holds, but DO carry entries once the dead-turn release
        # above evaluates them - evaluation membership, not the gate, decides candidacy here.
        if p not in pathVals:
            continue
        thisVal = pathVals[p]
        thisTurns = pathTurns[p]
        # The same zero-turn override can reach final selection; keep the denominator convention
        # identical to evaluate_path so ordering and logging do not diverge or crash.
        thisVt = thisVal / max(thisTurns, 1)
        thisUncertainty = pathUncertaintyRatings[p]
        thisCityCapturePriority = 1 if p in cityCapturePaths else 0
        maxCityCapturePriority = 1 if path in cityCapturePaths else 0

        if (
                thisCityCapturePriority,
                urgency(p),
                thisUncertainty + thisVt,
        ) > (
                maxCityCapturePriority,
                urgency(path),
                maxUncertainty + maxVt,
        ):
            if p not in waitingPaths:
                logbook.info(f'    path city{thisCityCapturePriority} vt{thisVt:.2f} uncert{thisUncertainty:.2f} v{thisVal:.2f} > city{maxCityCapturePriority} vt{maxVt:.2f} uncert{maxUncertainty:.2f} v{maxVal:.2f} {str(p)} and is new best')
                path = p
                maxVal = thisVal
                maxVt = thisVt
                maxUncertainty = thisUncertainty
            else:
                logbook.info(
                    f'    waiting on city path city{thisCityCapturePriority} vt{thisVt:.2f} uncert{thisUncertainty:.2f} v{thisVal:.2f} > city{maxCityCapturePriority} vt{maxVt:.2f} uncert{maxUncertainty:.2f} v{maxVal:.2f} {str(p)} because path_has_cities_and_should_wait')
        else:
            logbook.info(f'    -path city{thisCityCapturePriority} vt{thisVt:.2f} uncert{thisUncertainty:.2f} v{thisVal:.2f} < city{maxCityCapturePriority} vt{maxVt:.2f} uncert{maxUncertainty:.2f} v{maxVal:.2f} {str(p)}')

    maxCityCapturePriority = 1 if path in cityCapturePaths else 0
    logbook.info(f' FIRST PATH (city{maxCityCapturePriority} vt{maxVt:.2f} uncert{maxUncertainty:.2f} v{maxVal:.2f}, deferring city/gen {deferringCityGen}) {str(path)}')
    return path if path is not None else fogOption


def _prune_worst_paths_greedily(
        valuePerTurnPathPerTile: typing.Dict[typing.Any, typing.List[Path]],
        valueFunc: typing.Callable[[Path], typing.Tuple[int, int]],
        attempt: int,
) -> typing.Dict[typing.Any, typing.List[Path]]:
    sum = 0
    count = 0
    for group in valuePerTurnPathPerTile.keys():
        for path in valuePerTurnPathPerTile[group]:
            value, dist = valueFunc(path)
            sum += value / dist
            count += 1
    avg = sum / count

    cutoff = avg - 0.40 / attempt
    logbook.info(f'dropping everything below {cutoff:.4f}')

    newDict = {}
    newCount = 0
    for group in valuePerTurnPathPerTile.keys():
        pathListByGroup = valuePerTurnPathPerTile[group]
        newListByGroup = []
        for path in pathListByGroup:
            value, dist = valueFunc(path)
            valPerTurn = value / dist
            if valPerTurn > cutoff:
                newCount += 1
                newListByGroup.append(path)
        if len(newListByGroup) > 0:
            newDict[group] = newListByGroup

    logbook.info(f'Pruned from {count} paths down to {newCount} paths')

    return newDict


def _prune_worst_paths_greedily__shorter_bias(
        valuePerTurnPathPerTile: typing.Dict[typing.Any, typing.List[Path]],
        valueFunc: typing.Callable[[Path], typing.Tuple[int, int]],
        attempt: int,
) -> typing.Dict[typing.Any, typing.List[Path]]:
    sum = 0
    count = 0
    for group in valuePerTurnPathPerTile.keys():
        for path in valuePerTurnPathPerTile[group]:
            value, dist = valueFunc(path)
            sum += value / dist
            count += 1

    avg = sum / count

    cutoff = avg - 0.60 / attempt
    logbook.info(f'dropping everything below {cutoff:.4f}')

    newDict = {}
    newCount = 0
    for group in valuePerTurnPathPerTile.keys():
        pathListByGroup = valuePerTurnPathPerTile[group]
        newListByGroup = []
        for path in pathListByGroup:
            value, dist = valueFunc(path)
            # this causes us to bias pruning the longest (but lower value) paths first
            if dist > 7:
                newDist = 7 + ((dist - 7) ** 1.05)
                logbook.info(f'  dist increased from {dist} to {newDist:.2f} when weighting avg')
                dist = newDist
            valPerTurn = value / dist
            if valPerTurn > cutoff:
                newCount += 1
                newListByGroup.append(path)
        if len(newListByGroup) > 0:
            newDict[group] = newListByGroup

    logbook.info(f'Pruned from {count} paths down to {newCount} paths')

    return newDict


def _prune_worst_paths__two_thirds_median(
        valuePerTurnPathPerTile: typing.Dict[typing.Any, typing.List[Path]],
        valueFunc: typing.Callable[[Path], typing.Tuple[int, int]],
        attempt: int,
) -> typing.Dict[typing.Any, typing.List[Path]]:
    count = 0
    all = []
    for group in valuePerTurnPathPerTile.keys():
        for path in valuePerTurnPathPerTile[group]:
            value, dist = valueFunc(path)
            newDist = dist
            vt = value / dist
            weightVt = vt
            if dist > 7:
                newDist = 7 + ((dist - 7) ** 1.05)
                weightVt = value / newDist
                logbook.info(f'  dist increased from {dist} to {newDist:.2f} when weighting value per turn, resulting in {vt:.3f}->{weightVt:.3f}')
            # IF YOU CHANGE ORDER OF TUPLE CHANGE cutoff=allSorted INDEXING BELOW
            all.append((weightVt, vt, 0 - dist, path))
            count += 1

    allSorted = sorted(all, reverse=True)
    cutoff = allSorted[2 * len(allSorted) // 3][0]
    logbook.info(f'dropping everything below {cutoff:.4f}')

    newDict = {}
    newCount = 0
    for group in valuePerTurnPathPerTile.keys():
        pathListByGroup = valuePerTurnPathPerTile[group]
        newListByGroup = []
        for path in pathListByGroup:
            value, dist = valueFunc(path)
            # this causes us to bias pruning the longest (but lower value) paths first
            if dist > 7:
                newDist = 7 + ((dist - 7) ** 1.05)
                dist = newDist
            valPerTurn = value / dist
            if valPerTurn >= cutoff:
                newCount += 1
                newListByGroup.append(path)
        if len(newListByGroup) > 0:
            newDict[group] = newListByGroup

    logbook.info(f'Pruned from {count} paths down to {newCount} paths')

    return newDict


def expansion_knapsack_gather_iteration(
        turns: int,
        valuePerTurnPathPerTile: typing.Dict[typing.Any, typing.List[TilePlanInterface]],
        perfTimer: PerformanceTimer,
        # logEntries: typing.List[str],
        shouldLog: bool = False,
        valueFunc: typing.Callable[[TilePlanInterface], typing.Tuple[int, int]] | None = None,
) -> typing.Tuple[int, typing.List[TilePlanInterface]]:
    totalValue = 0

    maxKnapsackedPaths = []
    pathValLookup = {}

    # build knapsack weights and values
    groupedPaths = [val for item, val in valuePerTurnPathPerTile.items() if len(val) > 0]
    groups = []
    paths = []
    values = []
    weights = []
    groupIdx = 0
    for pathGroup in groupedPaths:
        for path in pathGroup:
            groups.append(groupIdx)
            paths.append(path)
            pathVal, pathDist = valueFunc(path)
            values.append(pathVal)
            weights.append(pathDist)
            pathValLookup[path] = pathVal, pathDist
        groupIdx += 1
    if len(paths) == 0:
        return 0, []

    error = True
    attempts = 0
    while error and attempts < 5:
        attempts += 1
        try:
            if shouldLog:
                for i, path in enumerate(paths):
                    logbook.info(f"{i}:  group[{groups[i]}] value {values[i]} length {weights[i]} path {str(path)}")

            with perfTimer.begin_move_event(f'MCKP {len(paths)} paths, {turns}t, {groupIdx} groups.'):
                totalValue, maxKnapsackedPaths = KnapsackUtils.solve_multiple_choice_knapsack(
                    paths,
                    turns,
                    weights,
                    values,
                    groups,
                    longRuntimeThreshold=0.005)
            logbook.info(f"maxKnapsackedPaths value {totalValue} length {len(maxKnapsackedPaths)},")
            error = False
        except AssertionError as ex:
            with perfTimer.begin_move_event(f'KNAPSACK RUNTIME PRUNE {attempts}'):
                logbook.error(f'OVER-KNAPSACKED, PRUNING ALL PATHS UNDER AVERAGE. v\r\n{str(ex)}\r\nOVER-KNAPSACKED, PRUNING ALL PATHS UNDER AVERAGE. ^ ')
                valuePerTurnPathPerTile = _prune_worst_paths__two_thirds_median(valuePerTurnPathPerTile, valueFunc, attempts)

                # build knapsack weights and values
                groupedPaths = [val for item, val in valuePerTurnPathPerTile.items() if len(val) > 0]
                groups = []
                paths = []
                values = []
                weights = []
                groupIdx = 0
                for pathGroup in groupedPaths:
                    for path in pathGroup:
                        groups.append(groupIdx)
                        paths.append(path)
                        pathVal, pathDist = pathValLookup[path]
                        values.append(pathVal)
                        weights.append(pathDist)
                    groupIdx += 1
                if len(paths) == 0:
                    return 0, []

    return totalValue, sorted(maxKnapsackedPaths, key=lambda p: pathValLookup[p][0] / max(1, p.length), reverse=True)


def should_consider_path_move_half(
        map: MapBase,
        path: TilePlanInterface,
        negativeTiles: typing.Set[Tile],
        player: int,
        playerDistMap: MapMatrixInterface[int],
        enemyDistMap: MapMatrixInterface[int],
        withinGenPathThreshold: int,
        tilesOnMainPathDist: int
) -> bool:
    # if is perfect amount to capture dest but not other dest
    firstMove = path.get_first_move()
    if firstMove.move_half:
        return True

    src = firstMove.source
    dest = firstMove.dest
    if src.player != dest.player:
        capAmt = src.army - 1 - dest.army
        halfCapAmt = Tile.get_move_half_amount(src.army) - dest.army
        halfCapLeftBehind = src.army - halfCapAmt
        canCapWithSplit = halfCapAmt > 0
        moreCapTile = None
        if (
                canCapWithSplit
                # and capAmt < 7
        ):
            canCapMoreOnPathWithNoSplit = False
            for nextCap in dest.movable:
                if nextCap == src:
                    continue
                if nextCap.player != src.player and capAmt - 1 > nextCap.army:
                    canCapMoreOnPathWithNoSplit = True
                    moreCapTile = nextCap
                    break

            canCapMoreAdjToSrcWithSplit = False
            for nextSrcCap in src.movable:
                if nextSrcCap == moreCapTile or nextSrcCap == dest:
                    continue
                if nextSrcCap.player != src.player and halfCapLeftBehind - 1 > nextSrcCap.army:
                    canCapMoreAdjToSrcWithSplit = True

            if (
                    capAmt < 7
                    and canCapMoreAdjToSrcWithSplit
                    and not canCapMoreOnPathWithNoSplit
                    and canCapWithSplit
            ):
                return True

    largeTileThreshold = int(
        max(16, map.players[player].standingArmy) ** 0.5)  # no smaller than sqrt(16) (4) can move half.

    pathTile: Tile = path.get_first_move().source
    pathTileDistSum = enemyDistMap[pathTile] + playerDistMap[pathTile]

    def filter_alternate_movables(tile: Tile):
        if tile.isMountain:
            return False
        if tile.isCity and tile.player != player:
            return False
        if tile in negativeTiles:
            return False
        if tile in path.tileSet:
            return False
        if tile.player == player:
            return False

        tileDistSum = enemyDistMap[tile] + playerDistMap[tile]
        tileNotTooFarToFlank = tileDistSum < withinGenPathThreshold
        tileShouldTakeEverything = tileDistSum < tilesOnMainPathDist

        altMovableMovingAwayFromPath = pathTileDistSum < tileDistSum
        if altMovableMovingAwayFromPath and not tileNotTooFarToFlank:
            return False

        # a 4 move-half leaves 2 behind, a 5 move_half leaves 3 behind. +1 because path.value is already -1
        capArmy = pathTile.army // 2
        pathValueWithoutCapArmy = path.econValue - capArmy

        altCappable = set()

        def filter_alternate_path(altTile: Tile):
            if altTile.isMountain:
                return
            if altTile in negativeTiles:
                return
            if altTile in path.tileSet:
                return
            if altTile.isCity and altTile.player != player:
                return
            if altTile.player == player:
                return
            if altTile.isNeutral and capArmy > 3:
                return
            if altTile == tile:
                return

            altTileDistSum = enemyDistMap[altTile] + playerDistMap[altTile]
            movingTowardPath = altTileDistSum < tileDistSum
            movingParallelToPath = altTileDistSum == tileDistSum
            if movingTowardPath or tileShouldTakeEverything or (tileNotTooFarToFlank and movingParallelToPath):
                altCappable.add(altTile)

        breadth_first_foreach(
            map,
            [tile],
            maxDepth=5,
            foreachFunc=filter_alternate_path)

        canCapTile = capArmy - 1 > tile.army
        isEnemyTileThatCanRecapture = tile.player >= 0 and tile.army > 2
        canProbablyCaptureNearbyTiles = len(altCappable) > capArmy // 2

        altPathSplitThresh = largeTileThreshold * 2

        if ((canCapTile and canProbablyCaptureNearbyTiles and pathTile.army < altPathSplitThresh)
                or (isEnemyTileThatCanRecapture and pathTile.army < largeTileThreshold)):
            return True

        return False

    if count(pathTile.movable, filter_alternate_movables) > 0:
        # TODO take into account whether the alt path would expand away from both generals
        return True

    return False
