import typing
from collections import deque
from dataclasses import dataclass

from Behavior.ArmyInterceptionModels import InterceptionOptionInfo
from Interfaces.TilePlanInterface import TilePlanInterface
from Path import Path
from StrategyModels.ExpansionPotential import ExpansionPotential
from base.client.map import MapBase, TeamStats
from base.client.tile import Tile


@dataclass(slots=True)
class _InterceptEffect:
    intercept_turn: int
    damage_dealt: int
    is_lethal: bool


@dataclass(slots=True)
class RoundPlanProjection:
    """
    A physically projected end-of-round state for one side. Unlike the
    heuristic econValue utilities, these are material quantities: tile and city
    counts, a standing-army estimate for the end of the cycle, and recurring
    income for the next cycle. Used by WinConditionAnalyzer's projected-round-loss
    check and the neutral-city opportunity-cost check in build_expansion_plan
    (see Tests/test_CityRoundDecisions.py).
    """
    tile_count: int
    city_count: int
    army: float
    next_cycle_income: float


@dataclass(slots=True)
class RoundOutcomeProjection:
    """Projected end-of-round states for us and the target enemy team."""
    friendly: RoundPlanProjection
    enemy: RoundPlanProjection


def _count_city_ticks(startTurn: int, endTurn: int) -> int:
    """Cities produce +1 army every other turn; count production ticks in (startTurn, endTurn]."""
    return endTurn // 2 - startTurn // 2


def _ordered_completable_options(
        potential: ExpansionPotential,
        remainingCycleTurns: int) -> typing.List[typing.Tuple[TilePlanInterface, int]]:
    """
    Deduplicated options from an ExpansionPotential: selected_option first, then every
    all_paths entry that isn't the same option. Each option's completion time is the
    cumulative max(previousCompletion, requiredDelay) + length; options that cannot
    finish inside the cycle are excluded (they buy nothing this round).
    """
    options: typing.List[TilePlanInterface] = []
    if potential.selected_option is not None:
        options.append(potential.selected_option)
    for option in potential.all_paths:
        if not any(option is o for o in options):
            options.append(option)

    completable: typing.List[typing.Tuple[TilePlanInterface, int]] = []
    previousCompletion = 0
    for option in options:
        completion = max(previousCompletion, option.requiredDelay) + option.length
        previousCompletion = completion
        if completion <= remainingCycleTurns:
            completable.append((option, completion))
    return completable


# Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_threat_with_bigger_end_of_round_option,
# Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_always_intercept_at_the_point_adjacent_to_all_good_enemy_moves,
# UnitTests/test_city_round_projection.py::RoundProjectionTests.test_round_projection_excludes_captures_from_intercepted_enemy_stack, and
# UnitTests/test_city_round_projection.py::RoundProjectionTests.test_round_projection_applies_non_lethal_intercept_damage_to_enemy_path -
# a lethal interception removes the enemy source stack at the collision turn; a non-lethal one still damages the moving stack.
def _get_intercepted_threat_sources(
        potential: ExpansionPotential,
        remainingCycleTurns: int) -> typing.Dict[Tile, _InterceptEffect]:
    """Return threat-source interception effects keyed by source tile."""
    intercepted: typing.Dict[Tile, _InterceptEffect] = {}
    for option, completion in _ordered_completable_options(potential, remainingCycleTurns):
        if not isinstance(option, InterceptionOptionInfo):
            continue
        if option.intercept is None or option.intercept.target_tile is None:
            continue
        isLethal = option.intercepting_army_remaining <= 0
        damageDealt = max(0, option.friendly_army_reaching_intercept)
        if not isLethal and damageDealt <= 0:
            continue
        interceptTurn = max(1, option.requiredDelay + option.worst_case_intercept_moves)
        effect = _InterceptEffect(intercept_turn=interceptTurn, damage_dealt=damageDealt, is_lethal=isLethal)
        targetTile = option.intercept.target_tile
        existing = intercepted.get(targetTile)
        isBetter = (
            existing is None
            or (effect.is_lethal and not existing.is_lethal)
            or (
                effect.is_lethal == existing.is_lethal
                and (
                    effect.intercept_turn < existing.intercept_turn
                    or (effect.intercept_turn == existing.intercept_turn and effect.damage_dealt > existing.damage_dealt))))
        if isBetter:
            intercepted[targetTile] = effect
    return intercepted


# UnitTests/test_city_round_projection.py::RoundProjectionTests.test_round_projection_counts_reinforceable_city_defense -
# city defense is not just the army physically on the city at projection start; connected friendly
# stacks that can move into the city before the attacker arrives are part of the same material defense.
def _get_reinforcing_city_defense(
        city: Tile,
        defendingPlayers: typing.Set[int],
        captureStep: int,
        consumedDefenders: typing.Set[Tile]) -> int:
    """Estimate friendly army that can reinforce a city before an attacker reaches it."""
    if captureStep <= 1:
        return 0

    visited = {city, *consumedDefenders}
    frontier = deque([(city, 0)])
    reinforcement = 0
    while frontier:
        current, distance = frontier.popleft()
        next_distance = distance + 1
        if next_distance >= captureStep:
            continue
        for adjacent in current.movable:
            if adjacent in visited or adjacent.isNotPathable or adjacent.player not in defendingPlayers:
                continue
            visited.add(adjacent)
            if not adjacent.isGeneral and adjacent.army - 1 >= 2:
                reinforcement += adjacent.army - 1
            frontier.append((adjacent, next_distance))
    return reinforcement


# Tests/test_ArmyInterception.py::ArmyInterceptionTests.test_should_intercept_threat_with_bigger_end_of_round_option and
# UnitTests/test_city_round_projection.py::RoundProjectionTests.test_round_projection_ignores_suicidal_negative_army_city_path -
# physical captures stop where the moving stack dies or is intercepted; tileSet alone advertises impossible downstream captures.
def _iter_capturable_tiles(
        option: TilePlanInterface,
        sidePlayers: typing.Set[int],
        interceptedSources: typing.Mapping[Tile, _InterceptEffect] | None = None,
        defendingPlayers: typing.Set[int] | None = None) -> typing.Iterable[Tile]:
    """Yield the physically reachable tiles of an option in path order, truncated at death/interception."""
    startTile = option.start.tile if option.start is not None else None
    effect = interceptedSources.get(startTile) if interceptedSources is not None and startTile is not None else None

    if isinstance(option, Path):
        node = option.start
        step = 0
        army = 1
        consumedDefenders: typing.Set[Tile] = set()
        while node is not None:
            if effect is not None:
                if effect.is_lethal and step >= effect.intercept_turn:
                    break
                if not effect.is_lethal and step == effect.intercept_turn:
                    army -= effect.damage_dealt
            tile = node.tile
            if tile.player in sidePlayers:
                army += tile.army
                if tile.isCity or tile.isGeneral:
                    army += (step - 1) // 2
            else:
                army -= tile.army
                if defendingPlayers is not None and tile.player in defendingPlayers:
                    consumedDefenders.add(tile)
                if (tile.isCity or tile.isGeneral) and tile.player != -1:
                    army -= (step - 1) // 2
                    if defendingPlayers is not None and tile.player in defendingPlayers:
                        army -= _get_reinforcing_city_defense(tile, defendingPlayers, step, consumedDefenders)

            if not node.move_half:
                army -= 1
            else:
                army = (army + 1) // 2

            if army <= 0:
                break
            yield tile
            node = node.next
            step += 1
        return

    if effect is not None and effect.is_lethal:
        return
    yield from option.tileSet


def _project_side(
        sidePlayers: typing.Set[int],
        enemyPlayers: typing.Set[int],
        potential: ExpansionPotential,
        enemyPotential: ExpansionPotential,
        teamStats: TeamStats,
        turn: int,
        remainingCycleTurns: int,
        cycleTurns: int,
        ownInterceptedSources: typing.Mapping[Tile, _InterceptEffect] | None = None,
        enemyInterceptedSources: typing.Mapping[Tile, _InterceptEffect] | None = None) -> typing.Tuple[RoundPlanProjection, int]:
    """
    Project one side's end-of-round state. Returns the projection plus this side's
    share of the shared enemy-combat cost (armies on tiles taken from the opposing
    team by this side's plan), which the caller applies to BOTH sides symmetrically.
    """
    completable = _ordered_completable_options(potential, remainingCycleTurns)

    capturedTiles: typing.Set[Tile] = set()
    neutralCost = 0
    combatCost = 0
    capturedCityTicks = 0
    capturedCityCount = 0
    capturedDeserts = 0
    for option, completion in completable:
        for tile in _iter_capturable_tiles(option, sidePlayers, ownInterceptedSources, enemyPlayers):
            # isNotPathable (mountain / undiscovered obstacle / override) skips real
            # blockers only; a known costly neutral city IS pathable and must count.
            if tile in capturedTiles or tile.isNotPathable:
                continue
            # only tiles initially owned by someone else count as captures for this side
            if tile.player in sidePlayers:
                continue
            # never project a general kill as a new city
            if tile.isGeneral:
                continue
            capturedTiles.add(tile)
            if tile.player == -1:
                neutralCost += max(0, tile.army)
            elif tile.player in enemyPlayers:
                combatCost += max(0, tile.army)
            if tile.isCity:
                capturedCityCount += 1
                # captured cities tick on the capture update itself when completion
                # is even: (turn+completion-1, turn+remaining] per the live server.
                capturedCityTicks += (turn + remainingCycleTurns) // 2 - (turn + completion - 1) // 2
            if tile.isDesert:
                capturedDeserts += 1

    # enemy captures of OUR tiles reduce our count; their army cost is part of the
    # shared combat pool accounted by the caller, not here.
    lostTileSet: typing.Set[Tile] = set()
    lostCityCount = 0
    lostCityTicks = 0
    lostDeserts = 0
    for option, completion in _ordered_completable_options(enemyPotential, remainingCycleTurns):
        for tile in _iter_capturable_tiles(option, enemyPlayers, enemyInterceptedSources, sidePlayers):
            if tile in lostTileSet or tile.isNotPathable or tile.isGeneral:
                continue
            if tile.player not in sidePlayers:
                continue
            lostTileSet.add(tile)
            if tile.isCity:
                lostCityCount += 1
                lostCityTicks += (turn + remainingCycleTurns) // 2 - (turn + completion - 1) // 2
            if tile.isDesert:
                lostDeserts += 1

    endTurn = turn + remainingCycleTurns
    baseCityTicks = _count_city_ticks(turn, endTurn)

    projectedTileCount = teamStats.tileCount + len(capturedTiles) - len(lostTileSet)
    projectedCityCount = teamStats.cityCount + capturedCityCount - lostCityCount
    projectedDeserts = teamStats.deserts + capturedDeserts - lostDeserts

    # owned-tile bonus income cancels against the standing-army deduction for
    # owned tiles, leaving current score + city growth - purchase costs.
    army = (
        teamStats.score
        + teamStats.cityCount * baseCityTicks
        + capturedCityTicks
        - lostCityTicks
        - neutralCost
        - projectedDeserts)

    nextCycleIncome = projectedTileCount - projectedDeserts + projectedCityCount * (cycleTurns // 2)

    return (
        RoundPlanProjection(
            tile_count=projectedTileCount,
            city_count=projectedCityCount,
            army=army,
            next_cycle_income=nextCycleIncome),
        combatCost)


def project_round_outcome(
        map: MapBase,
        ourTeamStats: TeamStats,
        enemyTeamStats: TeamStats,
        ourExpansionPotential: ExpansionPotential,
        enemyExpansionPotential: ExpansionPotential,
        cycleTurns: int) -> RoundOutcomeProjection:
    """
    Project the end-of-round material state for us and the target enemy team from
    each side's ExpansionPotential. Pure estimate from the plans' real tiles and
    timing; no opponent-momentum extrapolation, no speculative extra captures, and
    no heuristic econValue used as physical income. Diagnostics should treat this
    as projected, not an exact simulation.
    """
    remainingCycleTurns = cycleTurns - (map.turn % cycleTurns)
    ourPlayers = set(ourTeamStats.teamPlayers)
    enemyPlayers = set(enemyTeamStats.teamPlayers)
    friendlyInterceptedEnemySources = _get_intercepted_threat_sources(ourExpansionPotential, remainingCycleTurns)
    enemyInterceptedFriendlySources = _get_intercepted_threat_sources(enemyExpansionPotential, remainingCycleTurns)

    friendly, friendlyCombatCost = _project_side(
        ourPlayers, enemyPlayers, ourExpansionPotential, enemyExpansionPotential,
        ourTeamStats, map.turn, remainingCycleTurns, cycleTurns,
        ownInterceptedSources=enemyInterceptedFriendlySources,
        enemyInterceptedSources=friendlyInterceptedEnemySources)
    enemy, enemyCombatCost = _project_side(
        enemyPlayers, ourPlayers, enemyExpansionPotential, ourExpansionPotential,
        enemyTeamStats, map.turn, remainingCycleTurns, cycleTurns,
        ownInterceptedSources=friendlyInterceptedEnemySources,
        enemyInterceptedSources=enemyInterceptedFriendlySources)

    # tiles taken from the opposing team by either side's plan cost both sides
    # the defender's army; apply the shared cost symmetrically.
    sharedCombatCost = friendlyCombatCost + enemyCombatCost
    friendly.army -= sharedCombatCost
    enemy.army -= sharedCombatCost

    return RoundOutcomeProjection(friendly=friendly, enemy=enemy)
