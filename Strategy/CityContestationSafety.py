"""Safety helpers for contests against undiscovered fog-predicted cities.

Regression: Tests/test_CityGather.py
CityGatherTests.test_should_take_nearby_city_instead_of_attacking_predicted_city_through_cave
(continuation of live replay turn 163, 3VENGPUNO). At t168 the bot abandoned
the nearby neutral city (13,5) and committed a large FlowExpansion gather
through the cave corridor toward the undiscovered isTempFogPrediction city
predicted at (5,6). Every contest against such a speculative city must carry
an army reserve, and may only be entered through a "safe" approach tile that
still has alternate capture targets nearby — a lone speculative wall with no
easy alternatives must not soak a giant army.
"""

import typing
from collections import deque

from base.client.map import MapBase
from base.client.tile import Tile

PREDICTED_CITY_ARMY_RESERVE: int = 15
"""Additional army required to contest an undiscovered isTempFogPrediction city."""

_PREDICTED_CITY_SAFE_APPROACH_MAX_DEPTH: int = 3
"""BFS depth (approach tile counts as depth 0) used to find alternate targets."""

_PREDICTED_CITY_SAFE_APPROACH_MIN_TARGETS: int = 3
"""Alternate same-team nonfriendly target tiles required for an approach to be safe."""

_PREDICTED_CITY_SAFE_APPROACH_NODE_CAP: int = 25
"""Hard cap on BFS nodes visited per approach evaluation."""

_PREDICTED_CITY_PROOF_MAX_DEPTH: int = 6
"""BFS depth for finding observed same-team land proving a real wall break.

Deeper than the alternate-target search because the observed breach tile can
sit several hops into the fog corridor (the enemy tile seen emerging at 14,6
is ~5 hops from the 12,9 approach of the 12,10 predicted city)."""

_PREDICTED_CITY_PROOF_NODE_CAP: int = 50
"""Hard cap on BFS nodes visited while searching for observed-land proof."""


def is_speculative_predicted_city(city: Tile) -> bool:
    """Return True when city is an owned city reconstructed from fog prediction.

    Speculative cities are enemy/neutral-owned tiles marked
    isTempFogPrediction that the bot has never actually seen
    (discovered=False). Known fog cities (discovered=True) and generals are
    not speculative.

    @param city: Tile to classify.
    @return: True for undiscovered isTempFogPrediction cities owned by a player.
    """
    return (city.isCity
            and city.player >= 0
            and not city.discovered
            and city.isTempFogPrediction
            and not city.isGeneral)


def is_undiscovered_predicted_city(city: Tile) -> bool:
    """Return True when city is a player-owned city the bot has never seen.

    Broader than is_speculative_predicted_city: ownership of an undiscovered
    city is always inferred, so this also covers cities whose enemy ownership
    was stamped by fog-land building / emergence resolution after
    isTempFogPrediction was cleared (e.g. a "confirmed" fog path ending on a
    wall-break-predicted city that we still cannot prove is reachable from
    our side). Known cities (discovered=True), generals, and unowned city
    tiles are not covered.

    UnitTests/test_FlowExpansion.py::FlowExpansionUnitTests.test_shouldnt_flow_through_unconfirmed_wall_break_into_predicted_enemy_city

    @param city: Tile to classify.
    @return: True for undiscovered player-owned non-general cities.
    """
    return (city.isCity
            and city.player >= 0
            and not city.discovered
            and not city.isGeneral)


def get_predicted_city_army_reserve(city: Tile) -> int:
    """Return the extra army reserve required to contest city.

    @param city: Tile to evaluate.
    @return: PREDICTED_CITY_ARMY_RESERVE for speculative predicted cities, else 0.
    """
    return PREDICTED_CITY_ARMY_RESERVE if is_speculative_predicted_city(city) else 0


def _is_approachable(tile: Tile) -> bool:
    """True for tiles usable as a city approach (pathable, not obstacle/costly)."""
    return not tile.isObstacle and not tile.isNotPathable


def _is_bfs_traversable(tile: Tile) -> bool:
    """True for tiles BFS may expand through when counting alternate targets.

    Never traverses any city (the speculative city itself, known cities, or
    other undiscovered predicted cities) nor obstacles/not-pathable tiles.
    """
    return not tile.isCity and not tile.isObstacle and not tile.isNotPathable


def _counts_as_alternate_target(map: MapBase, tile: Tile, city_team: int) -> bool:
    """True when tile is a same-team nonfriendly capture target for the city contest.

    Counts ordinary enemy land even when it is undiscovered fog (normal fog
    land is still a valid alternate target), but never counts speculative
    predicted cities themselves.
    """
    if tile.player < 0:
        return False
    tile_team = map.team_ids_by_player_index[tile.player]
    if tile_team != city_team:
        return False
    if tile_team == map.team_ids_by_player_index[map.player_index]:
        return False
    return not is_speculative_predicted_city(tile)


def _count_alternate_targets_within_depth(map: MapBase, start: Tile, city_team: int) -> int:
    """BFS from start up to _PREDICTED_CITY_SAFE_APPROACH_MAX_DEPTH, counting targets.

    The start tile itself counts at depth 0. Traversal never crosses cities,
    undiscovered predicted cities, obstacles, or not-pathable tiles, and the
    search is capped at _PREDICTED_CITY_SAFE_APPROACH_NODE_CAP visited tiles.

    @param map: The (fogged) map the city contest is being evaluated on.
    @param start: Approach tile to start BFS from (counts as depth 0).
    @param city_team: Team id of the speculative city's owner.
    @return: Number of qualifying alternate target tiles found.
    """
    count = 0
    visited: typing.Set[Tile] = {start}
    queue: deque[typing.Tuple[Tile, int]] = deque([(start, 0)])
    while queue and len(visited) <= _PREDICTED_CITY_SAFE_APPROACH_NODE_CAP:
        tile, depth = queue.popleft()
        if _counts_as_alternate_target(map, tile, city_team):
            count += 1
        if depth >= _PREDICTED_CITY_SAFE_APPROACH_MAX_DEPTH:
            continue
        for nxt in tile.movable:
            if nxt in visited or not _is_bfs_traversable(nxt):
                continue
            visited.add(nxt)
            queue.append((nxt, depth + 1))
    return count


def _is_observed_city_team_tile(map: MapBase, tile: Tile, city_team: int) -> bool:
    """True when tile is observed land of the city owner's team.

    A discovered same-team tile reachable from an approach without crossing
    the predicted city or any obstacle is observed proof the owner actually
    holds land on this side of the wall: either a real wall break (e.g. an
    enemy tile seen emerging at 14,6 past the 12,10 wall) or a real land
    connection around it. Undiscovered same-team fog is only attributed
    belief - fabricated emergence corridors paint the route owned without
    any observed breach - so it cannot prove the approach.
    """
    return (tile.discovered
            and tile.player >= 0
            and map.team_ids_by_player_index[tile.player] == city_team)


def _is_proof_traversable(map: MapBase, tile: Tile) -> bool:
    """True for tiles the proof BFS may expand through.

    Never expands through our own team's land: enemy land reachable only via
    our territory is ordinary border adjacency, not evidence the enemy can
    reach the predicted city through the wall. Neutral fog and enemy/other-
    team tiles are traversable since an observed enemy tile connected
    through them is what proves the breach.
    """
    if not _is_bfs_traversable(tile):
        return False
    if tile.player < 0:
        return True
    return map.team_ids_by_player_index[tile.player] != map.team_ids_by_player_index[map.player_index]


def _approach_reaches_observed_city_team_land(map: MapBase, start: Tile, city_team: int) -> bool:
    """BFS from start; True when it reaches observed land of the city owner.

    Used as a proof-of-wall-break fallback when an approach fails the
    alternate-target count: a thin real breach may not expose 3 enemy tiles
    near the approach, but if the enemy was actually observed holding land in
    the approach's connected region the predicted city is legitimately
    reachable through it. Runs deeper than the alternate-target search since
    the observed breach tile can sit several hops into the fog corridor.
    Traversal never crosses our own team's land - enemy land only reachable
    through our territory is border adjacency, not breach proof.
    """
    visited: typing.Set[Tile] = {start}
    queue: deque[typing.Tuple[Tile, int]] = deque([(start, 0)])
    while queue and len(visited) <= _PREDICTED_CITY_PROOF_NODE_CAP:
        tile, depth = queue.popleft()
        if _is_observed_city_team_tile(map, tile, city_team):
            return True
        if depth >= _PREDICTED_CITY_PROOF_MAX_DEPTH:
            continue
        for nxt in tile.movable:
            if nxt in visited or not _is_proof_traversable(map, nxt):
                continue
            visited.add(nxt)
            queue.append((nxt, depth + 1))
    return False


def get_safe_predicted_city_approaches(map: MapBase, city: Tile) -> set[Tile]:
    """Return the approach neighbors of city that are safe to contest through.

    For a speculative predicted city, each pathable neighbor of the city is
    evaluated as an approach: BFS to depth 3 counts same-team nonfriendly
    alternate capture targets (speculative cities excluded, never traversed).
    An approach is safe only when it still offers at least
    _PREDICTED_CITY_SAFE_APPROACH_MIN_TARGETS alternate targets, so a lone
    speculative wall cannot soak a committed army. The same evaluation is
    applied to any undiscovered player-owned predicted city
    (is_undiscovered_predicted_city): until a wall break is actually observed,
    only approaches embedded in the city owner's land count as proven ways to
    reach it, so routes approaching through neutral/fog land are unsafe.

    An approach that fails the alternate-target count is still safe when its
    connected region contains a discovered same-team tile: observed enemy
    land on this side of the wall is real proof of a breach (or a real land
    connection), so flowing to a KNOWN wall-break city is allowed. Purely
    undiscovered fog regions provide no such proof and stay blocked.

    For discovered (known) cities every pathable approach neighbor is returned
    so known-city behavior is unchanged.

    @param map: The (fogged) map the city contest is being evaluated on.
    @param city: City tile whose approaches are evaluated.
    @return: Set of safe approach tiles adjacent to city.
    """
    pathable_approaches = {t for t in city.movable if _is_approachable(t)}
    if not is_undiscovered_predicted_city(city):
        return pathable_approaches

    city_team = map.team_ids_by_player_index[city.player]
    safe: set[Tile] = set()
    for approach in pathable_approaches:
        if (_count_alternate_targets_within_depth(map, approach, city_team) >= _PREDICTED_CITY_SAFE_APPROACH_MIN_TARGETS
                or _approach_reaches_observed_city_team_land(map, approach, city_team)):
            safe.add(approach)
    return safe
