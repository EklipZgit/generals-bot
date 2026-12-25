"""
Probe hunting (ECONOMY_README.md "The probing-army rule"): when the enemy
general's location is unknown and we are committed to an all-in, large armies
sitting near enemy fog must be fully utilized exploring that fog - hunting the
general along the WRP route - BEFORE any further all-in gathering across the
map continues. One tile moves per turn: while a probe can still reach enemy
fog, the probe IS the move.

During a winning all-in with a city lead, prefer the cached WRP approach.
Otherwise use the existing committed fog sweep. The probe hunts the general
through fog only - it NEVER captures cities, including on the way through
(city quick-kill, contestation, and split recapture own city captures and
garrisons; losing all-ins do not reopen city planning at all). Probe
detection is deterministic from the board; committed probe heads are
serialized in txtmap resume data.
"""
import collections
import typing

import logbook

import BotModules as BM
from Behavior.OffenseAnalyzer import OffenseAnalyzer
from BotModules.BotStateQueries import BotStateQueries
from base.client.tile import Tile
from Models import Move

if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot

# Tweakable constants (logged in viewInfo so live behavior can be tuned).
PROBE_MIN_ARMY: int = 30
"""Minimum for speculative expansion scout options, not Probe Hunt admission."""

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
    """Committed probe state. The commitment exists to prevent oscillation:
    once a probe head and fog waypoint are picked, the probe keeps walking to
    the waypoint until it is reached/spent or unreachable, even if a
    marginally closer fog tile appears mid-route. Serialized as
    bot_probe_hunt={target_player},{probe_tile_index},{target_tile_index}."""
    __slots__ = (
        'probe_tile_index',
        'target_tile_index',
        'target_player',
    )

    def __init__(self) -> None:
        self.probe_tile_index: int = -1
        self.target_tile_index: int = -1
        self.target_player: int = -1


def _is_passable_for_probe(bot: 'EklipZBot', tile: Tile) -> bool:
    """Obstacle-only passability: probe pathing walks through fog, neutral, and
    enemy NON-city tiles (combat is the point) - mountains, predicted-obstacle
    fog, and cities block movement. Combat affordability is layered on
    separately in _is_combat_passable.

    Tests/test_CityContestation.py::CityContestationTests.test_should_not_capture_cities_while_probe_hunting_in_losing_all_in:
    a probe NEVER captures cities, including transit - at t824 of the live
    6m_FEwuEN loss the losing-all-in probe pathed straight through and took
    enemy city (10,14) as a route step while city planning was frozen. Every
    city that is not ours and not carrying a general is a wall: enemy cities,
    neutral cities, and other teams' cities alike. A city tile carrying the
    enemy general stays passable because it IS the hunt's goal, and our own
    team cities stay passable under the existing garrison rules. In a
    must-kill all-in (is_all_in_losing) neutral OBSTACLES are worthless at any
    price (the 641 in ix2m9mPc9 t490 bled 41 onto neutral city (24,8) en route
    to an enemy city) - neutral non-obstacle tiles stay passable, obviously -
    they are how the probe paths through fog."""
    if tile.isMountain or tile.isUndiscoveredObstacle:
        return False
    if tile.isCity and not tile.isGeneral and not bot._map.is_tile_on_team_with(tile, bot.general.player):
        return False
    return not (bot.is_all_in_losing and tile.isNeutral and tile.isObstacle)


def _is_combat_passable(bot: 'EklipZBot', tile: Tile, probe_army: int) -> bool:
    """Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    obstacle passability PLUS combat affordability - a hostile tile whose
    defense the probe cannot capture past (army >= probe army) is a wall, not
    a route. Without this the cost-blind BFS walked the 96 at (11,19) straight
    onto a fog neutral city whose defense exceeded it, and the probe was
    fully absorbed for nothing at t354 of the repro."""
    if not _is_passable_for_probe(bot, tile):
        return False
    if bot._map.is_tile_on_team_with(tile, bot.general.player):
        return True
    if tile.player == -1 and tile.army == 0 and tile.discovered:
        return True
    # hostile (enemy or neutral) - must be able to capture it and keep going:
    # strictly more than defense + 1 so at least one army survives the capture
    # (a probe that spends its last army reaching a tile cannot continue the
    # hunt). Undiscovered tiles are priced at their predicted/known army
    # (usually 0), accepting fog-of-war uncertainty.
    return tile.army < probe_army - 1


def _iter_move_neighbors(tile: Tile) -> typing.Iterable[Tile]:
    """Orthogonal movement neighbors only. tile.adjacents includes diagonals
    (they matter for 3x3 vision) but generals movement is strictly orthogonal -
    BFS over raw adjacents produces illegal diagonal moves."""
    for adj in tile.adjacents:
        if abs(adj.x - tile.x) + abs(adj.y - tile.y) == 1:
            yield adj


def _bfs_path(
        bot: 'EklipZBot', source: Tile, is_target: typing.Callable[[Tile], bool], max_len: int = 60,
        passable: typing.Callable[[Tile], bool] | None = None, *, project_army: bool = False,
) -> typing.List[Tile] | None:
    """Plain BFS shortest path from source to the nearest tile satisfying
    is_target, through probe-passable tiles. Returns the tile list including
    source as element 0, or None if unreachable."""
    if passable is None:
        passable = lambda t: _is_passable_for_probe(bot, t)
    if is_target(source):
        return [source]
    visited = {source.tile_index}
    parent: typing.Dict[int, int] = {}
    tiles_by_index = bot._map.tiles_by_index
    queue: collections.deque = collections.deque()
    queue.append((source, 0, source.army))
    while queue:
        cur, depth, army = queue.popleft()
        if depth >= max_len:
            continue
        for adj in _iter_move_neighbors(cur):
            if adj.tile_index in visited:
                continue
            if not passable(adj):
                continue
            # UnitTests/test_BotProbeHunt.py::ProbeHuntTests.test_committed_probe_needs_enough_army_to_reach_fog:
            # the route must keep a moving army after every projected capture.
            remaining = army
            if project_army:
                remaining -= 1
                if adj.player == source.player:
                    remaining += adj.army
                elif not bot._map.is_tile_on_team_with(adj, source.player):
                    remaining -= adj.army
                if remaining <= 1:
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
            queue.append((adj, depth + 1, remaining))
    return None


def _count_undiscovered_neighbors(bot: 'EklipZBot', tile: Tile) -> int:
    count = 0
    for adj in tile.adjacents:
        if not adj.discovered and _is_passable_for_probe(bot, adj):
            count += 1
    return count


def _is_deep_fog(bot: 'EklipZBot', tile: Tile) -> bool:
    if tile.discovered or tile.isMountain or tile.isUndiscoveredObstacle:
        return False
    return _count_undiscovered_neighbors(bot, tile) >= PROBE_DEEP_FOG_NEIGHBORS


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
            if not _is_passable_for_probe(bot, adj):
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


def _is_eligible_probe_source(bot: 'EklipZBot', tile: Tile, defense_critical_tiles: typing.Set[Tile], sources: typing.AbstractSet[Tile]) -> bool:
    """Shared probe-source eligibility for both fresh candidates and committed
    probe heads, using BotStateQueries.forward_tactical_sources for admission:
    - own-player tile only (team tiles include allies, and the probe cannot
      send a teammate's army),
    - not the general tile, not a contested-city garrison,
    - not defense-critical and outside the general-defense neighborhood.
    """
    if tile.army <= 1 or tile not in sources:
        return False
    if tile.player != bot.general.player:
        return False
    if tile.isGeneral:
        return False
    if _is_contested_city_garrison(bot, tile):
        logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected contested-city-garrison')
        return False
    # never strip the general-defense neighborhood
    gen = bot.general
    dist_to_gen = abs(tile.x - gen.x) + abs(tile.y - gen.y)
    if dist_to_gen <= PROBE_GENERAL_DEFENSE_RADIUS:
        if tile.army >= 50:
            logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected general-radius dist {dist_to_gen}')
        return False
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
        return False
    return True


def find_probe(bot: 'EklipZBot', defense_critical_tiles: typing.Set[Tile], exclude: Tile | None = None) -> Tile | None:
    """Locate the best probe candidate: the largest of our armies that is
    - not the general tile, not a contested-city garrison,
    - not defense-critical and outside the general-defense neighborhood,
    - large enough that enemy fog is within its size-scaled pull radius.

    exclude skips one tile (the exhausted committed head) so a probe that
    just failed to route does not win the fresh ranking again and starve
    every fallback candidate.

    Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in
    """
    sources = set(BotStateQueries.forward_tactical_sources(bot))
    for tile in sorted(sources, key=lambda candidate: (-candidate.army, candidate.tile_index)):
        if exclude is not None and tile.tile_index == exclude.tile_index:
            continue
        if not _is_eligible_probe_source(bot, tile, defense_critical_tiles, sources):
            continue
        # the larger the army, the further from fog it may sit and still probe
        max_fog_dist = max(2, tile.army // PROBE_ARMY_PER_FOG_DIST)
        if not _bfs_distance_limited(bot, tile, max_fog_dist, lambda t: not t.discovered and _is_passable_for_probe(bot, t)):
            logbook.info(f'PROBE-HUNT scan: {tile} army {tile.army} rejected fog-dist (max {max_fog_dist})')
            continue
        return tile
    return None


def _pick_probe_target(bot: 'EklipZBot', probe: Tile, *, contact_skips: set[Tile]) -> Tile | None:
    """Find a fog waypoint for the general hunt, not a city objective."""
    passable = lambda t: t not in contact_skips and _is_combat_passable(bot, t, probe.army)
    # Tests/test_AllIn.py::AllInTests.test_should_rally_idle_large_army_forward_when_winning_all_in:
    # prefer deep-fog tiles the opponent tracker has painted as predicted enemy
    # land: that is the bot's own best model of where the enemy is, and probing
    # it either finds enemy land or ELIMINATES the guess (the tracker resets
    # contradicted fog paints), which is exactly the candidate-elimination
    # behavior the probing-army rule describes. Unpainted fog is the fallback.
    target_player = bot.targetPlayer
    path = _bfs_path(bot, probe, lambda t: _is_deep_fog(bot, t) and t.player == target_player, passable=passable, project_army=True)
    if path is not None and len(path) > 1:
        return path[-1]
    # next: fog tiles ADJACENT to painted enemy land - the frontier of the
    # predicted mass, so the sweep expands into the prediction rather than
    # wandering random interior pockets
    def _near_painted(t: Tile) -> bool:
        if not _is_deep_fog(bot, t):
            return False
        for adj in _iter_move_neighbors(t):
            if not adj.discovered and adj.player == target_player:
                return True
        return False

    path = _bfs_path(bot, probe, _near_painted, passable=passable, project_army=True)
    if path is not None and len(path) > 1:
        return path[-1]

    path = _bfs_path(bot, probe, lambda t: _is_deep_fog(bot, t), passable=passable, project_army=True)
    if path is not None and len(path) > 1:
        return path[-1]
    # no deep fog in reach - fall back to any undiscovered tile so the probe
    # still sweeps edges rather than stalling
    path = _bfs_path(bot, probe, lambda t: not t.discovered and _is_passable_for_probe(bot, t) and t is not probe, passable=passable, project_army=True)
    if path is not None and len(path) > 1:
        return path[-1]
    return None


def _waypoint_has_reveal_potential(bot: 'EklipZBot', waypoint: Tile) -> bool:
    """A committed fog waypoint stays valid after being passively discovered
    (3x3 vision reveals tiles before the probe arrives) as long as reaching
    it would still reveal new fog - i.e. it or an adjacent tile remains
    undiscovered and passable. A discovered waypoint with no undiscovered
    passable adjacent is spent and must be replaced, or the sweep stalls
    re-aiming at already-cleared fog."""
    if not waypoint.discovered:
        return True
    for adj in waypoint.adjacents:
        if not adj.discovered and _is_passable_for_probe(bot, adj):
            return True
    return False


def _probe_contact_skips(bot: 'EklipZBot', probe: Tile) -> set[Tile]:
    """Exclude contested departures before the cached hunt or waypoint search selects a move."""
    blockers = BotStateQueries.forward_tactical_blockers(bot, probe, bot.targetPlayer)
    if not blockers:
        return set()
    analyzer = OffenseAnalyzer(bot._map, bot.board_analysis, bot.armyTracker, bot.opponent_tracker, bot.perf_timer)
    result = analyzer.analyze_evasion((probe,), blockers, bot.targetPlayer, (), False, 0, 0)
    return {tile for tile in probe.movable if result.enemy_contact_turns[tile] <= 1}


def get_cached_hunt_skips(bot: 'EklipZBot', defense_critical_tiles: set[Tile], *, probe: Tile, contact_skips: set[Tile] | None = None) -> set[Tile]:
    """Block reserves, uncertain cities and bystanders before routing the probe.

    Tests/test_CityContestation.py::CityContestationTests.test_should_not_capture_cities_while_probe_hunting_in_losing_all_in:
    the skip set uses the same _is_passable_for_probe predicate as the probe
    BFS itself, so every non-team non-general city (discovered or still fog),
    mountain, and obstacle is walled out of the WRP/cyclic hunt route too -
    not just out of the fog-sweep BFS. Covers both the cyclic BotCombatOps
    consumer and the probe consumer; FFA forced non-probe hunting keeps its
    own route policy."""
    skip = defense_critical_tiles | {bot.general}
    skip.update(_probe_contact_skips(bot, probe) if contact_skips is None else contact_skips)
    skip.update(t for t in bot._map.get_all_tiles()
                if not _is_passable_for_probe(bot, t)
                or (bot._map.is_tile_enemy(t) and t.player != bot.targetPlayer))
    return skip


def _get_probe_move_from(bot: 'EklipZBot', probe: Tile, state: ProbeHuntState, defense_critical_tiles: typing.Set[Tile]) -> Move | None:
    """Route the committed probe head one step toward its fog waypoint (or
    pick a fresh waypoint when none is committed). Returns the probe Move,
    or None when no useful probe move exists - the caller owns probe_hunt
    state cleanup so a retired probe cannot win the fresh ranking and then
    starve every fallback candidate."""
    contact_skips = _probe_contact_skips(bot, probe)
    # Tests/test_AllIn.py::AllInTests.test_should_probe_inbound_flank_with_out_of_position_army:
    # Switching from cyclic to a winning army-advantage all-in must not turn a
    # WRP spear around to chase unrelated nearby fog. Keep the existing source ranking.
    if (not bot.is_all_in_losing
            and (bot.is_all_in_army_advantage
                 or BM.BotStateQueries.BotStateQueries.is_cyclic_winning_gather_viable(bot))
            and bot.opponent_tracker.up_on_cities(againstPlayer=bot.targetPlayer)):
        skip = get_cached_hunt_skips(bot, defense_critical_tiles, probe=probe, contact_skips=contact_skips)
        move = BM.BotFfaEndgame.get_cached_hunt_move(bot, bot.targetPlayer, skip, source=probe)
        if move is not None:
            return move

    target: Tile | None = None
    if state.target_tile_index >= 0:
        committed = bot._map.tiles_by_index[state.target_tile_index]
        # the committed target is a WAYPOINT, not the fog itself - it must
        # survive being discovered as we approach. Invalidating on discovery
        # re-picked a fresh nearest-fog target every step, which oscillated
        # (8,13->8,14 retreating onto just-captured tiles): fog behind the
        # probe is already cleared, so re-picks made only when the waypoint is
        # REACHED (or exposed as an impassable obstacle, or revealed as spent
        # with no undiscovered passable adjacent left to reveal) naturally
        # continue forward into the remaining mass.
        if committed is probe:
            state.target_tile_index = -1
        elif not _is_passable_for_probe(bot, committed):
            state.target_tile_index = -1
        elif not _waypoint_has_reveal_potential(bot, committed):
            state.target_tile_index = -1
        else:
            target = committed

    if target is None:
        target = _pick_probe_target(bot, probe, contact_skips=contact_skips)
        if target is None:
            # literally cannot reach any more enemy fog - the probe is done,
            # release to the ordinary all-in pipeline for re-evaluation.
            logbook.info(f'PROBE-HUNT none: no reachable fog target from {probe} army {probe.army}')
            return None
        state.target_tile_index = target.tile_index
        bot.viewInfo.add_info_line(
            f'PROBE-HUNT target {target} from {probe} (army {probe.army})')

    passable = lambda t: t not in contact_skips and _is_combat_passable(bot, t, probe.army)
    path = _bfs_path(bot, probe, lambda t: t is target, passable=passable, project_army=True)
    if path is None or len(path) < 2:
        # committed target unreachable (mountain prediction update etc) - re-pick once
        state.target_tile_index = -1
        target = _pick_probe_target(bot, probe, contact_skips=contact_skips)
        if target is None:
            return None
        state.target_tile_index = target.tile_index
        path = _bfs_path(bot, probe, lambda t: t is target, passable=passable, project_army=True)
        if path is None or len(path) < 2:
            logbook.info(f'PROBE-HUNT none: target {target} unreachable from {probe}')
            return None

    next_tile = path[1]
    if next_tile.army >= probe.army and bot._map.is_tile_enemy(next_tile):
        # cannot even step into the next enemy tile - probe is too weak to be
        # useful here; release rather than suicide.
        logbook.info(f'PROBE-HUNT none: next tile {next_tile} enemy army {next_tile.army} >= probe {probe.army}')
        return None

    bot.viewInfo.add_info_line(
        f'PROBE-HUNT move {probe}->{next_tile} (army {probe.army}, target {target})')
    logbook.info(f'PROBE-HUNT path {probe} -> {target}: {[str(t) for t in path]}')
    return Move(probe, next_tile)


def _current_probe_head(bot: 'EklipZBot', state: ProbeHuntState) -> Tile:
    """Resolve the committed head using the last executed full move, without advancing state."""
    executed = bot.get_last_executed_move()
    if (executed is not None and executed.source.tile_index == state.probe_tile_index
            and not executed.move_half):
        return executed.dest
    return bot._map.tiles_by_index[state.probe_tile_index]


# Tests/test_AllIn.py::AllInTests.test_should_not_pull_forward_army_back_for_all_in_gather -
# A defendable guessed general does not invalidate a short, affordable probe into enemy fog.
def can_keep_forward_probe(bot: 'EklipZBot', defense_critical_tiles: set[Tile]) -> bool:
    """Check local probe viability without selecting a move or modifying its commitment."""
    if not is_enemy_general_unknown(bot) or bot._map.generals[bot.targetPlayer] is not None:
        return False

    probe: Tile | None = None
    state = bot.probe_hunt
    if state is not None and state.target_player == bot.targetPlayer:
        head = _current_probe_head(bot, state)
        if _is_eligible_probe_source(bot, head, defense_critical_tiles, set(BotStateQueries.forward_tactical_sources(bot))):
            probe = head
    if probe is None:
        probe = find_probe(bot, defense_critical_tiles)
    if probe is None:
        return False

    def is_enemy_fog(tile: Tile) -> bool:
        return not tile.discovered and (
            tile.player == bot.targetPlayer
            or bot.territories.get_tile_territory(tile) == bot.targetPlayer)

    contact_skips = _probe_contact_skips(bot, probe)
    max_fog_dist = max(2, probe.army // PROBE_ARMY_PER_FOG_DIST)
    path = _bfs_path(bot, probe, is_enemy_fog, max_len=max_fog_dist,
                     passable=lambda tile: tile not in defense_critical_tiles
                     and tile not in contact_skips
                     and _is_combat_passable(bot, tile, probe.army),
                     project_army=True)
    return path is not None and len(path) > 1


def get_probe_move(bot: 'EklipZBot', defense_critical_tiles: typing.Set[Tile]) -> Move | None:
    """The probe move for this turn, or None. While this returns non-None the
    probe IS the move (ECONOMY_README.md probing-army rule): the funnel treats
    this as higher priority than expansion and the all-in gather calculation,
    and lower than lethal defense / confirmed king-kills / a live-executable
    winning-all-in WCA city-contest plan
    (Tests/test_CityContestation.py::test_should_yield_probe_to_winning_all_in_city_contest).

    TODO future: this could instead emit a valued plan knapsacked against
    expansion with a fog-discovery bonus (~1 econ per eliminated general
    position) if flat override proves too aggressive - see user discussion.
    """
    if not is_enemy_general_unknown(bot):
        bot.probe_hunt = None
        return None

    # Tests/test_AllIn.py::AllInTests.test_should_keep_active_probe_when_rear_army_becomes_larger:
    # continue the committed probe head across turns instead of re-running
    # find_probe's fresh largest-army ranking every turn - the live t811/t812
    # bug re-scanned, picked a different stack, and stranded the ~112-stack
    # mid-route on (9,13). The head advances only when our last EXECUTED move
    # actually departed it as a full move (a half-split keeps the head on the
    # remainder), and state.target_player guards against stale commitments
    # across opponent changes.
    exhaustedProbe: Tile | None = None
    state = bot.probe_hunt
    if state is not None and state.target_player == bot.targetPlayer:
        probe = _current_probe_head(bot, state)
        state.probe_tile_index = probe.tile_index
        if _is_eligible_probe_source(bot, probe, defense_critical_tiles, set(BotStateQueries.forward_tactical_sources(bot))):
            move = _get_probe_move_from(bot, probe, state, defense_critical_tiles)
            if move is not None:
                return move
            exhaustedProbe = probe
    bot.probe_hunt = None

    probe = find_probe(bot, defense_critical_tiles, exclude=exhaustedProbe)
    if probe is None:
        if exhaustedProbe is not None:
            logbook.info(f'PROBE-HUNT none: committed probe {exhaustedProbe} exhausted and no fallback probe found')
        return None

    state = ProbeHuntState()
    state.probe_tile_index = probe.tile_index
    state.target_tile_index = -1
    state.target_player = bot.targetPlayer
    bot.probe_hunt = state
    return _get_probe_move_from(bot, probe, state, defense_critical_tiles)


def load_probe_hunt_from_resume_data(bot: 'EklipZBot', resume_data: dict[str, str]) -> None:
    """Restore the committed probe-head state from a txtmap resume
    (bot_probe_hunt={target_player},{probe_tile_index},{target_tile_index},
    written by BotRendering next to bot_last_move). Absent on legacy fixtures:
    probe_hunt stays None and the next all-in turn re-derives a fresh probe."""
    if 'bot_probe_hunt' not in resume_data:
        return
    parts = resume_data['bot_probe_hunt'].split(',')
    state = ProbeHuntState()
    state.target_player = int(parts[0])
    state.probe_tile_index = int(parts[1])
    state.target_tile_index = int(parts[2])
    bot.probe_hunt = state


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
