"""
Probe hunting (ECONOMY_README.md "The probing-army rule"): when the enemy
general's location is unknown and we are committed to an all-in, large armies
sitting near enemy fog must be fully utilized exploring that fog - hunting the
general along the WRP route - BEFORE any further all-in gathering across the
map continues. One tile moves per turn: while a probe can still reach enemy
fog, the probe IS the move.

During a winning all-in with a city lead, prefer the cached WRP approach if
there is no capturable city target. Otherwise use the existing committed fog
sweep. Probe detection is deterministic from the board; committed probe
targets are in memory.
"""
import collections
import typing

import logbook

import BotModules as BM
from base.client.tile import Tile
from Models import Move

if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

# Tweakable constants (logged in viewInfo so live behavior can be tuned).
PROBE_MIN_ARMY: int = 30
"""Absolute minimum army for a tile to be considered a probe."""

PROBE_ARMY_PER_FOG_DIST: int = 15
"""Scale: a probe may be this many tiles away from enemy fog per PROBE_MIN... the
larger the army, the further from enemy fog it may sit and still be pulled in.
maxFogDist = max(2, army // PROBE_ARMY_PER_FOG_DIST)."""

PROBE_GENERAL_DEFENSE_RADIUS: int = 6
"""Tiles within this distance of our general are part of the general-defense
neighborhood and may never be stripped as probes (the probe rule is for
out-of-position armies, not the defense floor)."""

PROBE_DEEP_FOG_NEIGHBORS: int = 2
"""An undiscovered tile must have at least this many undiscovered non-obstacle
adjacent tiles to count as 'deep fog' worth committing to. Edge tiles have
fewer adjacents, hence 2 rather than 3."""


class ProbeHuntState(object):
    """In-memory committed probe state. The commitment exists to prevent
    oscillation: once a fog target is picked, the probe keeps walking to it
    until the target is discovered or unreachable, even if a marginally closer
    fog tile appears mid-route."""
    __slots__ = (
        'probe_tile_index',
        'target_tile_index',
    )

    def __init__(self):
        self.probe_tile_index: int = -1
        self.target_tile_index: int = -1


def _is_passable_for_probe(tile: Tile) -> bool:
    """Obstacle-only passability: probe pathing walks through fog, neutral, and
    enemy tiles (combat is the point) - mountains and predicted-obstacle fog
    block movement. Combat affordability is layered on separately in
    _is_combat_passable."""
    if tile.isMountain:
        return False
    if tile.isUndiscoveredObstacle:
        return False
    return True


def _is_combat_passable(bot: 'EklipZBot', tile: Tile, probe_army: int) -> bool:
    """Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    obstacle passability PLUS combat affordability - a hostile tile whose
    defense the probe cannot capture past (army >= probe army) is a wall, not
    a route. Without this the cost-blind BFS walked the 96 at (11,19) straight
    onto a fog neutral city whose defense exceeded it, and the probe was
    fully absorbed for nothing at t354 of the repro."""
    if not _is_passable_for_probe(tile):
        return False
    if bot._map.is_tile_on_team_with(tile, bot.general.player):
        return True
    if tile.player == -1 and tile.army == 0 and tile.discovered:
        return True
    # Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    # an expensive NEUTRAL city is a wall, not a target - the probe is for
    # exploring fog and hitting the ENEMY, and bleeding 43 of 93 army capturing
    # the neutral (11,17) city at t352 of the repro crippled the sweep for no
    # intelligence gain. Once discovered, route around it; enemy cities stay
    # capturable because they are the all-in's whole point.
    # Tests/test_Expansion.py::ExpansionTests.test_shouldnt_capture_neutral_city_then_give_up:
    # in a must-kill all-in (is_all_in_losing) neutral OBSTACLES are worthless
    # at any price - the 641 mega-stack at (24,6) bled 41 onto neutral city
    # (24,8) en route to enemy city (23,11) at t491 of that repro, pure tempo
    # loss when the enemy already outnumbered us. Neutral non-obstacle tiles
    # stay passable, obviously - they are how the probe paths through fog.
    if tile.isNeutral and tile.isObstacle and bot.is_all_in_losing:
        return False
    if tile.isCity and tile.player == -1 and tile.army * 4 > probe_army:
        return False
    # hostile (enemy or neutral) - must be able to capture it and keep going.
    # Undiscovered tiles are priced at their predicted/known army (usually 0),
    # accepting fog-of-war uncertainty.
    return tile.army < probe_army


def _iter_move_neighbors(tile: Tile) -> typing.Iterable[Tile]:
    """Orthogonal movement neighbors only. tile.adjacents includes diagonals
    (they matter for 3x3 vision) but generals movement is strictly orthogonal -
    BFS over raw adjacents produces illegal diagonal moves."""
    for adj in tile.adjacents:
        if abs(adj.x - tile.x) + abs(adj.y - tile.y) == 1:
            yield adj


def _bfs_path(bot: 'EklipZBot', source: Tile, is_target: typing.Callable[[Tile], bool], max_len: int = 60, passable: typing.Callable[[Tile], bool] | None = None) -> typing.List[Tile] | None:
    """Plain BFS shortest path from source to the nearest tile satisfying
    is_target, through probe-passable tiles. Returns the tile list including
    source as element 0, or None if unreachable."""
    if passable is None:
        passable = _is_passable_for_probe
    if is_target(source):
        return [source]
    visited = {source.tile_index}
    parent: typing.Dict[int, int] = {}
    tiles_by_index = bot._map.tiles_by_index
    queue: collections.deque = collections.deque()
    queue.append((source, 0))
    while queue:
        cur, depth = queue.popleft()
        if depth >= max_len:
            continue
        for adj in _iter_move_neighbors(cur):
            if adj.tile_index in visited:
                continue
            if not passable(adj):
                continue
            visited.add(adj.tile_index)
            parent[adj.tile_index] = cur.tile_index
            if is_target(adj):
                path = [adj]
                cur_idx = adj.tile_index
                while cur_idx in parent:
                    cur_idx = parent[cur_idx]
                    path.append(tiles_by_index[cur_idx])
                path.reverse()
                return path
            queue.append((adj, depth + 1))
    return None


def _count_undiscovered_neighbors(tile: Tile) -> int:
    count = 0
    for adj in tile.adjacents:
        if not adj.discovered and not adj.isUndiscoveredObstacle and not adj.isMountain:
            count += 1
    return count


def _is_deep_fog(tile: Tile) -> bool:
    if tile.discovered or tile.isMountain or tile.isUndiscoveredObstacle:
        return False
    return _count_undiscovered_neighbors(tile) >= PROBE_DEEP_FOG_NEIGHBORS


def _bfs_distance_limited(bot: 'EklipZBot', source: Tile, max_dist: int, predicate: typing.Callable[[Tile], bool]) -> bool:
    """True if any tile within max_dist of source satisfies predicate."""
    visited = {source.tile_index}
    queue: collections.deque = collections.deque()
    queue.append((source, 0))
    while queue:
        cur, depth = queue.popleft()
        if cur is not source and predicate(cur):
            return True
        if depth >= max_dist:
            continue
        for adj in _iter_move_neighbors(cur):
            if adj.tile_index in visited:
                continue
            if not _is_passable_for_probe(adj):
                continue
            visited.add(adj.tile_index)
            queue.append((adj, depth + 1))
    return False


def is_enemy_general_unknown(bot: 'EklipZBot') -> bool:
    """The probe rule only applies while we do not know where the enemy
    general is - once known, direct attack logic owns the all-in.

    Tests/test_AllIn.py::AllInTests.test_should_not_probe_hunt_or_dance_when_general_known:
    'unknown' means genuinely uncertain WHERE the general is - the elimination-
    driven valid_general_positions set still has multiple candidates in it.
    At t928 of that repro the enemy's valid positions had collapsed to a single
    bit (the only place the general could still be), yet the old not-visible
    check read fog covering the position as 'unknown' - generals never move,
    so a collapsed candidate set is permanent knowledge and there is nothing
    left to triangulate: probe-hunt marched the 228 mega-stack AWAY from the
    attack axis into irrelevant neutral fog for nothing. One or zero remaining
    candidates means the position is determined and idle armies belong to the
    attack, not to fog sweeping."""
    if bot.targetPlayerObj is None or bot.targetPlayer < 0:
        return False
    validPositions = bot.armyTracker.valid_general_positions_by_player[bot.targetPlayer]
    return sum(validPositions.raw) > 1


def _is_contested_city_garrison(bot: 'EklipZBot', tile: Tile) -> bool:
    """Per the probing-army rule the only city garrisons exempt from probing
    are contested-city holds where the army is genuinely needed: approximated
    here as visible enemy presence within 4 tiles of the city. A large army
    on a city deep in our own land or freshly captured in fog is NOT a hold -
    it must keep probing (the first version of this check excluded all cities
    and the probe died the moment it captured one, which is the desired
    behavior inverting itself)."""
    # Tests/test_Expansion.py::ExpansionTests.test_shouldnt_capture_neutral_city_then_give_up:
    # in a must-kill all-in the probe NEVER holds cities - user directive: "if
    # we're all-in all-in and must kill then keep probing and don't leave on
    # cities". At t492 of that repro the 641 captured neutral city (24,8), was
    # reclassified as a contested-city garrison, and the entire offensive force
    # parked for the rest of the game. Lethal defense is already handled by the
    # defense-critical exclusion above the probe, so nothing is exposed by this.
    if bot.is_all_in_losing:
        return False
    if not tile.isCity:
        return False
    for other in bot._map.tiles_by_index:
        if other.player >= 0 and not bot._map.is_tile_on_team_with(other, bot.general.player) and other.visible:
            if abs(other.x - tile.x) + abs(other.y - tile.y) <= 4:
                return True
    return False


def find_probe(bot: 'EklipZBot', defense_critical_tiles: typing.Set[Tile]) -> Tile | None:
    """Locate the best probe candidate: the largest of our armies that is
    - not the general tile, not a contested-city garrison,
    - not defense-critical and outside the general-defense neighborhood,
    - large enough that enemy fog is within its size-scaled pull radius.

    Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in
    """
    best: Tile | None = None
    best_army = 0
    gen = bot.general
    for tile in bot._map.tiles_by_index:
        if tile.army < PROBE_MIN_ARMY:
            continue
        if not bot._map.is_tile_on_team_with(tile, gen.player):
            continue
        if tile.isGeneral:
            continue
        if _is_contested_city_garrison(bot, tile):
            logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected contested-city-garrison')
            continue
        # never strip the general-defense neighborhood
        dist_to_gen = abs(tile.x - gen.x) + abs(tile.y - gen.y)
        if dist_to_gen <= PROBE_GENERAL_DEFENSE_RADIUS:
            if tile.army >= PROBE_MIN_ARMY + 20:
                logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected general-radius dist {dist_to_gen}')
            continue
        # Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
        # defense-critical exclusions only apply NEAR HOME. A forward army
        # flagged defense-critical because it sits next to the enemy city it
        # is about to attack (7,17 vs the 6,18 city threat at t356 of the
        # repro) must still probe - attacking the threat's source IS its
        # answer, and per the probing-army rule probing outranks non-lethal
        # passive defense. Lethal general defense preempts upstream in the
        # funnel regardless of what the probe wants.
        if tile in defense_critical_tiles and dist_to_gen <= PROBE_GENERAL_DEFENSE_RADIUS + 4:
            logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected defense-critical')
            continue
        # the larger the army, the further from fog it may sit and still probe
        max_fog_dist = max(2, tile.army // PROBE_ARMY_PER_FOG_DIST)
        if not _bfs_distance_limited(bot, tile, max_fog_dist, lambda t: not t.discovered and _is_passable_for_probe(t)):
            logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected fog-dist (max {max_fog_dist})')
            continue
        if tile.army > best_army:
            best = tile
            best_army = tile.army
    return best


def _pick_probe_target(bot: 'EklipZBot', probe: Tile) -> Tile | None:
    """Committed fog target: nearest deep-fog tile. When visible capturable
    enemy cities exist and we are not ahead on cities, prefer the nearest such
    city - cities are the all-in's economic target (ECONOMY_README.md)."""
    passable = lambda t: _is_combat_passable(bot, t, probe.army)
    # Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    # prefer deep-fog tiles the opponent tracker has painted as predicted enemy
    # land: that is the bot's own best model of where the enemy is, and probing
    # it either finds enemy land or ELIMINATES the guess (the tracker resets
    # contradicted fog paints), which is exactly the candidate-elimination
    # behavior the probing-army rule describes. Unpainted fog is the fallback.
    target_player = bot.targetPlayer
    path = _bfs_path(bot, probe, lambda t: _is_deep_fog(t) and t.player == target_player, passable=passable)
    if path is not None and len(path) > 1:
        return path[-1]
    # next: fog tiles ADJACENT to painted enemy land - the frontier of the
    # predicted mass, so the sweep expands into the prediction rather than
    # wandering random interior pockets
    def _near_painted(t: Tile) -> bool:
        if not _is_deep_fog(t):
            return False
        for adj in _iter_move_neighbors(t):
            if not adj.discovered and adj.player == target_player:
                return True
        return False

    path = _bfs_path(bot, probe, _near_painted, passable=passable)
    if path is not None and len(path) > 1:
        return path[-1]

    path = _bfs_path(bot, probe, _is_deep_fog, passable=passable)
    if path is not None and len(path) > 1:
        return path[-1]
    # no deep fog in reach - fall back to any undiscovered tile so the probe
    # still sweeps edges rather than stalling
    path = _bfs_path(bot, probe, lambda t: not t.discovered and _is_passable_for_probe(t) and t is not probe, passable=passable)
    if path is not None and len(path) > 1:
        return path[-1]
    return None


def _find_city_target(bot: 'EklipZBot', probe: Tile) -> Tile | None:
    """Capturable enemy city target. ECONOMY_README.md says capture cities
    until ahead on cities, then keep WRPing - but a discovered-count comparison
    is broken in the important direction (most enemy cities are undiscovered
    mid-probe, so the count always overestimates our lead; at t357 of the
    repro it read 'ahead' 5v2 while truly behind). Slice 1 captures any
    capturable enemy city in reach - they are the all-in's economic target -
    and the ahead-on-cities carve-out is left as a documented tune-point."""
    passable = lambda t: _is_combat_passable(bot, t, probe.army)
    enemy_cities: typing.List[Tile] = []
    for tile in bot._map.tiles_by_index:
        if tile.isCity and tile.discovered and bot._map.is_tile_enemy(tile) and tile.army + 2 < probe.army:
            enemy_cities.append(tile)
    if not enemy_cities:
        return None
    path = _bfs_path(bot, probe, lambda t: t in enemy_cities, passable=passable)
    if path is not None and len(path) > 1:
        return path[-1]
    return None


def get_cached_hunt_skips(bot: 'EklipZBot', defense_critical_tiles: set[Tile]) -> set[Tile]:
    """Block reserves, uncertain cities and bystanders before routing the probe."""
    skip = defense_critical_tiles | {bot.general}
    skip.update(t for t in bot._map.get_all_tiles()
                if (t.isCity and (not t.discovered or t.player < 0))
                or (bot._map.is_tile_enemy(t) and t.player != bot.targetPlayer))
    return skip


def get_probe_move(bot: 'EklipZBot', defense_critical_tiles: typing.Set[Tile]) -> Move | None:
    """The probe move for this turn, or None. While this returns non-None the
    probe IS the move (ECONOMY_README.md probing-army rule): the funnel treats
    this as higher priority than expansion and the all-in gather calculation,
    and lower than lethal defense / confirmed king-kills.

    TODO future: this could instead emit a valued plan knapsacked against
    expansion with a fog-discovery bonus (~1 econ per eliminated general
    position) if flat override proves too aggressive - see user discussion.
    """
    if not is_enemy_general_unknown(bot):
        return None
    probe = find_probe(bot, defense_critical_tiles)
    if probe is None:
        if bot.probe_hunt is not None:
            logbook.info(f'PROBE-HUNT none: find_probe found no eligible probe (had {bot.probe_hunt.probe_tile_index})')
            bot.probe_hunt = None
        return None

    # Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    # discovered capturable enemy cities interrupt the fog sweep while we are
    # not ahead on cities - the probe marched past the visible enemy city at
    # (6,18) chasing its committed fog waypoint before this check existed.
    # The fog commitment then resumes once no capturable city remains.
    target: Tile | None = _find_city_target(bot, probe)

    # Tests/test_AllIn.py::AllInTests.test_should_probe_inbound_flank_with_out_of_position_army:
    # Switching from cyclic to a winning army-advantage all-in must not turn a
    # WRP spear around to chase unrelated nearby fog. Keep the existing source ranking.
    if (target is None and not bot.is_all_in_losing
            and (bot.is_all_in_army_advantage
                 or BM.BotStateQueries.BotStateQueries.is_cyclic_winning_gather_viable(bot))
            and bot.opponent_tracker.up_on_cities(againstPlayer=bot.targetPlayer)):
        skip = get_cached_hunt_skips(bot, defense_critical_tiles)
        move = BM.BotFfaEndgame.get_cached_hunt_move(bot, bot.targetPlayer, skip, source=probe)
        if move is not None:
            return move

    state = bot.probe_hunt
    if state is None or state.probe_tile_index != probe.tile_index:
        state = ProbeHuntState()
        state.probe_tile_index = probe.tile_index
        state.target_tile_index = -1
        bot.probe_hunt = state

    if target is not None:
        state.target_tile_index = target.tile_index
    if target is None and state.target_tile_index >= 0:
        committed = bot._map.tiles_by_index[state.target_tile_index]
        # the committed target is a WAYPOINT, not the fog itself - it must
        # survive being discovered as we approach. Invalidating on discovery
        # re-picked a fresh nearest-fog target every step, which oscillated
        # (8,13->8,14 retreating onto just-captured tiles): fog behind the
        # probe is already cleared, so re-picks made only when the waypoint is
        # REACHED (or exposed as an impassable obstacle) naturally continue
        # forward into the remaining mass.
        if committed is probe:
            state.target_tile_index = -1
        elif not _is_passable_for_probe(committed):
            state.target_tile_index = -1
        else:
            target = committed

    if target is None:
        target = _pick_probe_target(bot, probe)
        if target is None:
            # literally cannot reach any more enemy fog - the probe is done,
            # release to the ordinary all-in pipeline for re-evaluation.
            logbook.info(f'PROBE-HUNT none: no reachable fog target from {probe} army {probe.army}')
            bot.probe_hunt = None
            return None
        state.target_tile_index = target.tile_index
        bot.viewInfo.add_info_line(
            f'PROBE-HUNT target {target} from {probe} (army {probe.army})')

    passable = lambda t: _is_combat_passable(bot, t, probe.army)
    path = _bfs_path(bot, probe, lambda t: t is target, passable=passable)
    if path is None or len(path) < 2:
        # committed target unreachable (mountain prediction update etc) - re-pick once
        state.target_tile_index = -1
        target = _pick_probe_target(bot, probe)
        if target is None:
            bot.probe_hunt = None
            return None
        state.target_tile_index = target.tile_index
        path = _bfs_path(bot, probe, lambda t: t is target, passable=passable)
        if path is None or len(path) < 2:
            logbook.info(f'PROBE-HUNT none: target {target} unreachable from {probe}')
            bot.probe_hunt = None
            return None

    next_tile = path[1]
    if next_tile.army >= probe.army and bot._map.is_tile_enemy(next_tile):
        # cannot even step into the next enemy tile - probe is too weak to be
        # useful here; release rather than suicide.
        logbook.info(f'PROBE-HUNT none: next tile {next_tile} enemy army {next_tile.army} >= probe {probe.army}')
        bot.probe_hunt = None
        return None

    bot.viewInfo.add_info_line(
        f'PROBE-HUNT move {probe}->{next_tile} (army {probe.army}, target {target})')
    logbook.info(f'PROBE-HUNT path {probe} -> {target}: {[str(t) for t in path]}')
    return Move(probe, next_tile)


def render_probe_hunt(bot: 'EklipZBot') -> None:
    """Render the committed probe target/path in viewInfo so live games show
    where the probe is headed."""
    state = bot.probe_hunt
    if state is None or state.target_tile_index < 0:
        return
    target = bot._map.tiles_by_index[state.target_tile_index]
    probe = bot._map.tiles_by_index[state.probe_tile_index]
    path = _bfs_path(bot, probe, lambda t: t is target)
    if path is None:
        return
    for tile in path:
        bot.viewInfo.add_targeted_tile(tile, (255, 160, 60), radiusReduction=8)
    bot.viewInfo.add_targeted_tile(target)
