"""Committed split-recapture planner for contested friendly cities.

Tests/test_CityContestation.py::CityContestationTests.test_should_split_recapture_both_contested_cities_off_common_tile
Tests/test_CityContestation.py::CityContestationTests.test_should_split_off_threatened_city_to_recapture_city
Tests/test_CityContestation.py::CityContestationTests.test_should_double_split_off_threatened_city_to_recapture_city

When the enemy contests our cities the bot frequently has one big stack that can
recapture several of them. The shortest paths to those cities usually share a
common tile (the "junction") close to the cities. The correct maneuver is to
march the stack to the junction, then split it there - move_half sends one leg
to the first city while the remainder takes the next - so every city is
recaptured in the fewest turns and the enemy gets no window to re-contest them.

The same primitive solves a second failure mode: when the big stack is sitting
ON a threatened friendly city, sending the whole stack off the city leaves a 1
behind and the city falls to a trivial enemy walk-in. The planner instead emits
repeated move_half sends off the city (a second half merges with the first on
the leg's first hop when one half cannot fund the capture) while leaving a
garrison large enough to hold the inbound threat.

A plan built here is COMMITTED: while it remains valid, bot_ek0x45 emits its
next move ahead of all non-lethal defense consumers, which is what keeps the
march from being overridden by unrelated threat-defense/econ shuffling (the
seven-turn 8,6->8,7 distraction in the live game behind the tests above).
"""
import typing
from dataclasses import dataclass

import logbook

from DistanceMapperImpl import UNREACHABLE
from Models.Move import Move
from base.client.map import MapBase
from base.client.tile import Tile

if typing.TYPE_CHECKING:
    from bot_ek0x45 import EklipZBot


RECAPTURE_SEND_MARGIN = 2
"""Extra army required on top of the exact simulated capture requirement, to
cover city garrison growth over the plan horizon and integer-rounding drift."""

MAX_LEG_HALVES = 4
"""Max junction move_half sends a single leg may be funded with before giving up."""

HOLD_SCAN_DEPTH = 4
"""BFS depth around a friendly city when estimating enemy army that could walk
in before the recapture plan completes."""

HOLD_ARRIVAL_BUFFER = 3
"""Army added on top of the best estimated enemy arrival when sizing the
garrison a threatened junction city must keep. Enemy merges onto their own
tiles en route are not counted by the estimate, so the buffer absorbs them."""

MIN_SOURCE_ARMY = 25
"""Smallest stack considered for recapture commitments - keeps small stacks on
their ordinary econ/defense duties."""

MAX_PLAN_DIST = 14
"""Farthest a target city may be from the source stack."""

MAX_TARGETS_EVALUATED = 6
MAX_SOURCES_EVALUATED = 5


@dataclass(slots=True)
class RecaptureLeg:
    """One contested city served by a send off the junction tile."""
    target: Tile
    path: typing.List[Tile]
    """Hops from the junction to the target, junction exclusive, target
    inclusive. Empty when the junction IS the target (the march itself takes
    the city en route)."""
    needed_send: int
    """Army that must depart the junction down this leg for the capture to end
    with >= 1 on the target (margin included). <= 0 when the army already
    pooled on the leg's first hop suffices by itself."""
    funded_send: int
    """Army the funding simulation allocated to this leg."""
    halves_used: int
    """Junction move_half sends used to fund the leg (0 when the remainder march
    or an existing pool covers it)."""


@dataclass(slots=True)
class CityRecapturePlan:
    """A validated, committed recapture maneuver for one big friendly stack."""
    source: Tile
    """The stack the maneuver starts from (it may already sit on the junction)."""
    junction: Tile
    """The deepest tile shared by shortest paths to every target - the split point."""
    march_tiles: typing.List[Tile]
    """Hops the stack walks from source to junction (junction inclusive). Empty
    when source == junction."""
    source_move_half: bool
    """Whether the first hop off the source is a move_half. Only true when the
    source is a threatened friendly city that must keep a garrison."""
    legs: typing.List[RecaptureLeg]
    """The funded target legs, sorted by (path length, needed_send) ascending.
    The nearest city is served by the first junction halves - it is recaptured
    soonest - while the farthest leg is served by the full remainder march when
    the junction can afford to leave just 1 behind."""
    junction_hold: int
    """Garrison the junction must retain (a threatened friendly city); 0 otherwise."""
    army_at_junction: int
    """Simulated army standing on the junction once the march lands."""
    last_capture_turn: int
    """Approximate turns until the slowest leg captures, from plan start."""
    next_move: Move
    """The move to submit this turn."""

    def covers(self, tile: Tile) -> bool:
        """Whether the plan engages `tile` - the source stack, the junction
        itself, a leg's target city, or a leg path hop. Used to decide whether
        a lethal threat sourced at `tile` is being answered by the plan rather
        than ignored by it."""
        if tile is self.source or tile is self.junction:
            return True
        for leg in self.legs:
            if tile is leg.target or tile in leg.path:
                return True
        return False


@dataclass(slots=True)
class RecapturePlanSearchResult:
    plan: CityRecapturePlan | None
    reason: str


def _simulate_march_army(
        map: MapBase,
        player_index: int,
        send: int,
        hops: typing.List[Tile],
) -> int:
    """Simulates a march of `send` army over `hops` (the send already paid its
    source leave-behind). Each subsequent hop costs 1 left behind; hostile
    garrisons are paid; friendly tile armies merge in. Returns the body left on
    the final hop, <= 0 when the stack dies en route."""
    army = send
    for i, hop in enumerate(hops):
        if i > 0:
            army -= 1
        if map.is_tile_on_team_with(hop, player_index):
            army += hop.army
        else:
            army -= hop.army
        if army <= 0:
            return army
    return army


def _compute_leg_needed_send(
        map: MapBase,
        player_index: int,
        path: typing.List[Tile],
) -> int:
    """Army that must depart the junction down this leg for the capture to end
    with >= 1 on the target: one army left behind per hop, hostile garrisons
    paid, friendly tile armies on the path merge in and count for free."""
    needed = RECAPTURE_SEND_MARGIN
    for hop in path:
        needed += 1
        if map.is_tile_on_team_with(hop, player_index):
            needed -= hop.army
        else:
            needed += hop.army
    return needed


def _march_hop_preference(map: MapBase, player_index: int, tile: Tile) -> int:
    """Sort key for equal-distance march hops. The advancing stack prefers to
    clear ENEMY-occupied tiles on the approach corridor - the leftover enemy
    fingers are exactly what re-contests our cities - over neutral or friendly
    tiles."""
    if tile.player >= 0 and not map.is_tile_on_team_with(tile, player_index):
        return 0
    if not map.is_tile_on_team_with(tile, player_index):
        return 1
    return 2


def _leg_hop_preference(map: MapBase, player_index: int, tile: Tile) -> int:
    """Sort key for equal-distance leg hops. A committed send prefers the
    cheapest route: friendly tile armies merge into the leg (negative cost),
    empty land is free, enemy garrisons are paid."""
    if map.is_tile_on_team_with(tile, player_index):
        return 1 - tile.army
    return 1 + tile.army


def _reconstruct_path(
        map: MapBase,
        player_index: int,
        start: Tile,
        dist_matrix,
        hop_preference: typing.Callable[[MapBase, int, Tile], int],
) -> typing.List[Tile] | None:
    """Greedy shortest-path walk from `start` toward dist 0 of `dist_matrix`
    (a BFS matrix rooted at the destination). Among equal-distance hops the
    `hop_preference` key picks the winner, movable order breaking remaining
    ties. Returns the hop list excluding `start` - empty when start is already
    at the destination - or None when no descending non-obstacle chain exists."""
    path: typing.List[Tile] = []
    cur = start
    curDist = dist_matrix.raw[cur.tile_index]
    if curDist >= UNREACHABLE:
        return None
    while curDist > 0:
        nxt: Tile | None = None
        nxtPref = 0
        for n in cur.movable:
            if n.isObstacle:
                continue
            if dist_matrix.raw[n.tile_index] != curDist - 1:
                continue
            pref = hop_preference(map, player_index, n)
            if nxt is None or pref < nxtPref:
                nxt = n
                nxtPref = pref
        if nxt is None:
            return None
        path.append(nxt)
        cur = nxt
        curDist -= 1
    return path


def _fund_leg_by_halves(
        needed_send: int,
        remaining: int,
        hold: int,
        first_hop_hostile_army: int,
) -> typing.Tuple[int, int, int] | None:
    """Funds one leg with consecutive junction move_half sends.

    Halves accumulate on the leg's first hop, so each successive (smaller) half
    adds to the same pool. A hostile first hop must be captured by the FIRST
    half alone - a half that cannot take it dies outright and leaves nothing to
    accumulate onto.

    Returns (halves_used, funded_send, remaining_after) or None when the leg is
    unfundable without the junction dropping below `hold`."""
    if needed_send <= 0:
        return 0, 0, remaining
    pool = 0
    halves = 0
    rem = remaining
    while pool < needed_send and halves < MAX_LEG_HALVES:
        sent = rem // 2
        if sent <= 0 or rem - sent < hold:
            return None
        if pool == 0 and first_hop_hostile_army > 0:
            if sent <= first_hop_hostile_army:
                return None
            pool = sent - first_hop_hostile_army
        else:
            pool += sent
        rem -= sent
        halves += 1
    if pool < needed_send:
        return None
    return halves, pool, rem


def _leg_remaining_turns(map: MapBase, player_index: int, leg: RecaptureLeg) -> int:
    """Turns until this leg captures: the full leg length while no send has
    pooled, or the hops left from the deepest pooled stack that can still
    finish the rest of the leg on its own.

    An in-flight leg is most of the way there - counting its whole path made
    last_capture_turn ~3x too long for
    Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat,
    where the lethal-defense override then deferred the plan every turn and
    the marching stack idled while unrelated moves ate the budget. Mirrors
    the pool scan in _choose_next_move."""
    for i in range(len(leg.path) - 2, -1, -1):
        hop = leg.path[i]
        if not map.is_tile_on_team_with(hop, player_index) or hop.army <= 1:
            continue
        # Tests/test_CityContestation.py::test_should_retake_lost_city_instead_of_idling
        # (t491): a pool only shortens the leg when its own send can finish the
        # remaining suffix alone - otherwise it is a static crumb the junction
        # send merges en route and the send still walks every hop. Crediting
        # any friendly tile as in-flight reported a 4-turn capture for a
        # 9-hop junction march whose pools were a2s, so the lethal-defense
        # override deferred a real 6t threat and walked the 69a junction
        # stack while the 104a already parked next to the target idled.
        if hop.army - 1 >= _compute_leg_needed_send(map, player_index, leg.path[i + 1:]):
            return len(leg.path) - 1 - i
    return len(leg.path)


def _evaluate_junction_plan(
        map: MapBase,
        player_index: int,
        source: Tile,
        junction: Tile,
        targets: typing.List[Tile],
        target_dist_matrices: typing.Dict[Tile, typing.Any],
        hold_by_tile: typing.Dict[Tile, int],
) -> CityRecapturePlan | None:
    """Builds and validates a plan for `source` splitting at `junction`.

    Reconstructs the march, simulates junction army, computes per-leg send
    requirements, funds legs (halves for every non-final leg - and for all legs
    when `junction_hold` forbids leaving just 1 behind), and picks the move."""
    junction_hold = hold_by_tile.get(junction, 0) if map.is_tile_on_team_with(junction, player_index) and junction.isCity else 0

    # Tests/test_CityContestation.py::test_should_split_off_threatened_city_to_recapture_city:
    # when the source itself is a threatened friendly city the first hop off it
    # may only be a move_half so the garrison survives; the marching body is
    # then the half that left, not the whole stack.
    source_hold = hold_by_tile.get(source, 0) if source.isCity else 0
    source_move_half = source != junction and source_hold > 1
    march_send = source.army // 2 if source_move_half else source.army - 1
    # when source == junction nothing departs yet - the junction hold is
    # enforced per-send by the leg funding loop instead
    if march_send <= 0 or (source != junction and source.army - march_send < source_hold):
        return None

    march_tiles = _reconstruct_path(
        map, player_index, source, map.distance_mapper.get_tile_dist_matrix(junction),
        _march_hop_preference)
    if march_tiles is None:
        return None
    if len(march_tiles) == 0:
        army_at_junction = source.army
    else:
        army_at_junction = _simulate_march_army(map, player_index, march_send, march_tiles)
    if army_at_junction <= 0:
        return None

    legs: typing.List[RecaptureLeg] = []
    for target in targets:
        if target == junction:
            # Junction IS a target: the march landing captures it outright.
            leg_path: typing.List[Tile] = []
        else:
            leg_path = _reconstruct_path(
                map, player_index, junction, target_dist_matrices[target],
                _leg_hop_preference)
            if leg_path is None:
                continue
        needed = _compute_leg_needed_send(map, player_index, leg_path) if len(leg_path) > 0 else 0
        legs.append(RecaptureLeg(target=target, path=leg_path, needed_send=needed, funded_send=0, halves_used=0))
    if len(legs) == 0:
        return None
    # Nearest city first: the junction halves go to the shortest leg in order -
    # the closest city is recaptured soonest - while the farthest leg collects
    # the full remainder march (the biggest single send) last.
    legs.sort(key=lambda leg: (len(leg.path), leg.needed_send))

    remaining = army_at_junction
    funded: typing.List[RecaptureLeg] = []
    send_turns = 0
    for i, leg in enumerate(legs):
        is_last = i == len(legs) - 1
        hostile_first = 0 if len(leg.path) == 0 or map.is_tile_on_team_with(leg.path[0], player_index) else leg.path[0].army
        full_send_possible = len(leg.path) > 0 and junction_hold <= 1 and remaining - 1 >= leg.needed_send
        if is_last and full_send_possible:
            leg.funded_send = remaining - 1
            remaining = 1
            send_turns += 1
            funded.append(leg)
            continue
        result = _fund_leg_by_halves(leg.needed_send, remaining, junction_hold, hostile_first)
        if full_send_possible and (result is None or result[0] >= 2):
            # Tests/test_CityContestation.py::test_should_double_split_off_threatened_city_to_recapture_city:
            # a lone full send funds the leg in ONE turn; when the leg would
            # take two or more accumulating halves to reach the same send the
            # full march is strictly faster (halves still accumulate the
            # leave-behind each turn). Later legs simply re-plan off what
            # remains on their own sources next turn.
            leg.funded_send = remaining - 1
            leg.halves_used = 0
            remaining = 1
            send_turns += 1
            funded.append(leg)
            continue
        if result is None:
            continue
        halves, pool, remaining = result
        leg.halves_used = halves
        leg.funded_send = pool
        send_turns += halves
        funded.append(leg)

    if len(funded) == 0:
        return None

    last_capture_turn = (
        len(march_tiles) + send_turns
        + max((_leg_remaining_turns(map, player_index, l) for l in funded), default=0))
    next_move = _choose_next_move(
        map, player_index, source, junction, march_tiles,
        source_move_half, funded, junction_hold, hold_by_tile)
    if next_move is None:
        return None

    return CityRecapturePlan(
        source=source,
        junction=junction,
        march_tiles=march_tiles,
        source_move_half=source_move_half,
        legs=funded,
        junction_hold=junction_hold,
        army_at_junction=army_at_junction,
        last_capture_turn=last_capture_turn,
        next_move=next_move)


def _choose_next_move(
        map: MapBase,
        player_index: int,
        source: Tile,
        junction: Tile,
        march_tiles: typing.List[Tile],
        source_move_half: bool,
        funded_legs: typing.List[RecaptureLeg],
        junction_hold: int,
        hold_by_tile: typing.Dict[Tile, int],
) -> Move | None:
    """The immediate move of the plan.

    Still marching to the junction: next march hop. On the junction the turn's
    single move goes first to a leg whose send already pooled on its first hop
    and covers the remaining cost - that army is in flight and must keep
    marching (the move budget cannot walk it AND issue a new send, and starting
    a new split while it idles is exactly the mid-plan abandonment being fixed).
    Only when no leg is in flight does the junction issue a move_half toward the
    cheapest unfunded leg - preserving stack for the remaining legs and the hold
    - or the full march send when one leg remains and the junction can hold 1."""
    if len(march_tiles) > 0:
        return Move(source, march_tiles[0], source_move_half)

    # In-flight legs first: needed_send <= 0 means pooled friendly army on the
    # leg covers the rest of the route - advance it now. The pool marches one
    # hop per turn so it is the deepest friendly stack on the leg path, not
    # necessarily path[0]: test_should_split_off_threatened_city_to_recapture_city
    # idled the 57 on 13,16 one hop from the target at t673 when only path[0]
    # was checked, and the junction spent the turn on a fresh send instead.
    for leg in funded_legs:
        if len(leg.path) < 2 or leg.needed_send > 0:
            continue
        for hopIndex in range(len(leg.path) - 2, -1, -1):
            pool_tile = leg.path[hopIndex]
            if not map.is_tile_on_team_with(pool_tile, player_index) or pool_tile.army <= 1:
                continue
            pool_hold = hold_by_tile.get(pool_tile, 0) if pool_tile.isCity else 0
            return Move(pool_tile, leg.path[hopIndex + 1], pool_hold > 1)

    unfunded = [leg for leg in funded_legs if len(leg.path) > 0 and leg.needed_send > 0]
    if len(unfunded) == 0:
        # Every leg is covered by army already pooled en route; the junction
        # remainder still marches the deepest leg so nothing idles.
        pending = [leg for leg in funded_legs if len(leg.path) > 0]
        if len(pending) > 0 and junction_hold <= 1:
            return Move(junction, pending[-1].path[0], False)
        return None
    if len(unfunded) == 1 and junction_hold <= 1:
        return Move(junction, unfunded[0].path[0], False)
    return Move(junction, unfunded[0].path[0], True)


def build_split_recapture_plan(
        map: MapBase,
        player_index: int,
        source: Tile,
        targets: typing.List[Tile],
        hold_by_tile: typing.Dict[Tile, int],
) -> CityRecapturePlan | None:
    """Attempts to build a committed recapture plan for `source` over `targets`.

    The junction is the deepest tile lying on a shortest path from the source to
    EVERY candidate target - T qualifies iff dist(S,T) + dist(T,C) == dist(S,C) -
    i.e. the furthest point the whole stack can march together before fanning
    out. `hold_by_tile` maps our threatened friendly cities to the garrison they
    must retain (0 for anything else)."""
    if source.army <= 1 or source.isGeneral:
        return None
    if not map.is_tile_on_team_with(source, player_index):
        return None

    src_matrix = map.distance_mapper.get_tile_dist_matrix(source)
    target_dist_matrices: typing.Dict[Tile, typing.Any] = {}
    reachable_targets: typing.List[Tile] = []
    for target in targets:
        if target.isObstacle or target is source:
            continue
        tmat = map.distance_mapper.get_tile_dist_matrix(target)
        dist = src_matrix.raw[target.tile_index]
        if UNREACHABLE > dist <= MAX_PLAN_DIST:
            target_dist_matrices[target] = tmat
            reachable_targets.append(target)
    if len(reachable_targets) == 0:
        return None

    junction: Tile | None = None
    junction_depth = -1
    for t in map.tiles_by_index:
        if t is None or t.isObstacle:
            continue
        if t.isGeneral and map.is_tile_on_team_with(t, player_index):
            continue
        sDist = src_matrix.raw[t.tile_index]
        if sDist >= UNREACHABLE or sDist > MAX_PLAN_DIST:
            continue
        common = True
        for target in reachable_targets:
            tDist = target_dist_matrices[target].raw[t.tile_index]
            if tDist >= UNREACHABLE or sDist + tDist != src_matrix.raw[target.tile_index]:
                common = False
                break
        if common and sDist > junction_depth:
            junction = t
            junction_depth = sDist

    if junction is None:
        return None

    plan = _evaluate_junction_plan(
        map, player_index, source, junction, reachable_targets,
        target_dist_matrices, hold_by_tile)
    if plan is None and junction != source:
        # Tests/test_CityContestation.py::test_should_double_split_off_threatened_city_to_recapture_city:
        # the deep junction can be infeasible when a single marching send cannot
        # fund the target (oversized garrison) or when the source is a
        # threatened city that must not empty out. Splitting immediately at the
        # source - repeated halves accumulating on each leg's first hop - is
        # the fallback maneuver that still recaptures.
        plan = _evaluate_junction_plan(
            map, player_index, source, source, reachable_targets,
            target_dist_matrices, hold_by_tile)
    return plan


def _estimate_junction_hold(map: MapBase, player_index: int, city: Tile, excluded_army_tiles: typing.Set[Tile] | None = None) -> int:
    """Garrison a threatened friendly city must keep: the largest enemy force
    estimated to arrive within HOLD_SCAN_DEPTH hops, plus a buffer. Each enemy
    army is discounted by its hop distance - one army stays behind per move -
    plus one to roughly cover merges onto its own tiles en route.

    `excluded_army_tiles` are the recapture plan's own targets: their garrisons
    are the objective, not a threat to the hold. Counting them would make every
    recapture of a strong contested city infeasible (and if a target stack does
    sally out to attack, it abandons the city for the leg to take)."""
    best = 0
    visited = {city}
    frontier: typing.List[typing.Tuple[Tile, int]] = [(city, 0)]
    while frontier:
        cur, dist = frontier.pop()
        if dist >= HOLD_SCAN_DEPTH:
            continue
        for n in cur.movable:
            if n.isObstacle or n in visited:
                continue
            visited.add(n)
            if (excluded_army_tiles is None or n not in excluded_army_tiles) \
                    and n.player >= 0 and not map.is_tile_on_team_with(n, player_index) and n.army > 0:
                best = max(best, n.army - dist)
            frontier.append((n, dist + 1))
    return best + HOLD_ARRIVAL_BUFFER


def _collect_recapture_targets(bot: EklipZBot) -> typing.List[Tile]:
    """Enemy-held cities that were recently ours: the last contestation-history
    transfer is an enemy capture within the recent window, and an earlier entry
    shows us as the owner."""
    targets: typing.List[Tile] = []
    player_index = bot.general.player
    wca = bot.win_condition_analyzer
    for city, history in wca.city_contestation_history.items():
        if len(history) == 0:
            continue
        if city.player < 0 or bot._map.is_tile_on_team_with(city, player_index):
            continue
        if not wca.was_city_recently_contested(city):
            continue
        if history[-1].player == player_index:
            continue
        ever_ours = False
        for entry in history[:-1]:
            if entry.player == player_index:
                ever_ours = True
                break
        if ever_ours:
            targets.append(city)
    return targets


def get_committed_recapture_plan(bot: EklipZBot) -> RecapturePlanSearchResult:
    """Per-turn entry: collects contested targets and candidate stacks, builds
    plans per source, and returns the best one - most target legs first, then
    earliest last capture."""
    targets = _collect_recapture_targets(bot)
    if len(targets) == 0:
        return RecapturePlanSearchResult(None, 'no contested targets')

    player_index = bot.general.player
    sources = [
        t for t in bot.largePlayerTiles
        if not t.isGeneral and t.army >= MIN_SOURCE_ARMY
    ]
    sources.sort(key=lambda t: t.army, reverse=True)
    sources = sources[:MAX_SOURCES_EVALUATED]
    if len(sources) == 0:
        return RecapturePlanSearchResult(None, 'no large source stacks')

    near_targets = [
        t for t in targets
        if any(bot._map.distance_mapper.get_distance_between(s, t) <= MAX_PLAN_DIST for s in sources)
    ][:MAX_TARGETS_EVALUATED]
    if len(near_targets) == 0:
        return RecapturePlanSearchResult(None, 'no targets in range of a big stack')

    # Garrison requirements for our threatened cities near a source - the
    # junction lookup the pure planner consults for both source and junction.
    # The recapture targets' own garrisons are excluded from the threat scan:
    # they are the objective, not an inbound attacker.
    excluded_army_tiles = set(near_targets)
    hold_by_tile: typing.Dict[Tile, int] = {}
    for city in bot._map.get_all_tiles():
        if not city.isCity or not bot._map.is_tile_on_team_with(city, player_index):
            continue
        if not any(bot._map.distance_mapper.get_distance_between(city, s) <= MAX_PLAN_DIST for s in sources):
            continue
        hold_by_tile[city] = _estimate_junction_hold(bot._map, player_index, city, excluded_army_tiles)

    # Tests/test_CityContestation.py::test_should_split_off_threatened_city_to_recapture_city:
    # a plan whose junction garrison holds a threatened friendly city
    # (junction_hold > 0) outranks every unthreatened plan no matter the
    # completion times - it defends a city we are about to LOSE while a
    # faster competing plan only recaptures cities the enemy already took.
    # The 17,12 march-to-junction plan at t671 finished a turn sooner on
    # paper but left 11,16 to fall. source_move_half does NOT confer
    # urgency: that garrison survives on its half anyway, and ranking it
    # first let a fresh split off just-recaptured 13,17 preempt the
    # remainder march to 11,16 in
    # test_should_split_recapture_both_contested_cities_off_common_tile.
    # After urgency, rank by earliest completion
    # (test_should_double_split...: the t673 2-leg plan funded its near leg
    # with three serialized halves, lastCapture 11, and the lethal-threat
    # gate preempted it, while a one-leg plan advancing the pooled 86
    # captured in 3), then leg count so the common-junction split still
    # prefers covering more contested cities at equal speed.
    best: CityRecapturePlan | None = None
    bestKey: typing.Tuple[int, int, int, int] | None = None
    for source in sources:
        plan = build_split_recapture_plan(bot._map, player_index, source, near_targets, hold_by_tile)
        if plan is None:
            continue
        # Tests/test_CityContestation.py::test_should_split_army_to_recapture_city_and_still_block_threat:
        # a committed plan only earns its override when the maneuver actually
        # splits army - a move_half off a threatened source city, legs funded
        # by accumulating junction halves, or a real pooled stack still
        # marching a leg (a send that already left the junction). A plan with
        # none of those is a plain full-stack march at one city, which the
        # ordinary capture and threat-defense consumers already perform
        # better - hold_by_tile only models cities, so the planner cannot see
        # that marching the 7,4/7,5 blocking stack off its post opens the
        # flank. The pooled-stack clause also demands more than
        # HOLD_ARRIVAL_BUFFER army: a march leaves exactly 1 behind per hop,
        # so the only sub-threshold "pools" are crumbs a dead attack left
        # behind - committing those fed 1-2 army at 12,10 for three turns
        # while the real 12,11 attacker went unused and the city never fell.
        has_split = (
            plan.source_move_half
            or any(leg.halves_used > 0 for leg in plan.legs)
            or any(
                bot._map.is_tile_on_team_with(hop, player_index) and hop.army > HOLD_ARRIVAL_BUFFER
                for leg in plan.legs
                for hop in leg.path[:-1]))
        if not has_split:
            # Tests/test_CityContestation.py::test_should_split_recapture_both_contested_cities_off_common_tile:
            # continuation of a committed split mission is exempt - after the
            # junction split happens the remaining legs are legitimately plain
            # marches (the t660 13,16 remainder marching 12,16->11,16), and
            # without this clause the mission dies the turn after the split.
            # The exemption follows the mission's own stacks, not its target
            # list: a same-target plan from a different source is a fresh
            # maneuver, and exempting it dragged the 7,4/7,5 threat-blocking
            # stack off its post toward 12,10 and back (the cycle
            # test_should_split_army_to_recapture_city_and_still_block_threat
            # was written against). Two sources legitimately continue a
            # mission: any tile the committed front has marched THROUGH
            # (committed_recapture_fronts - covers the t660 13,16 remainder
            # marching 12,16->11,16), and a plan still splitting AT the
            # committed junction (junction-source plans never march their
            # source off a post - their moves are sends or pool advances).
            targetSet = frozenset(leg.target for leg in plan.legs)
            junctionContinues = (
                plan.source is bot.committed_recapture_junction
                and plan.junction is bot.committed_recapture_junction)
            if (len(bot.committed_recapture_targets) == 0
                    or not targetSet <= bot.committed_recapture_targets
                    or (plan.source not in bot.committed_recapture_fronts
                        and not junctionContinues)):
                continue
        # Tests/test_CityContestation.py (all three split-recapture sims): plan
        # selection is anchored first on continuity/time-criticality. Tier 2:
        # the source IS the committed junction or the march front - the
        # committed mission keeps moving (the t660 13,16 remainder outranks the
        # freshly-captured 13,17 city cracking its own garrison for the same
        # leg). Tier 1: a threatened source city whose hold the plan preserves
        # - time-critical, outranks an unrelated stack's faster finish (the
        # t671 17,12 rival that marched off while 11,16 was under attack).
        # Then coverage (legs), speed (-lastCapture; a distant giant like the
        # t656 18,11 stack finishing in 13t must lose to the adjacent stack
        # finishing in 4), then committed force.
        if (plan.source is bot.committed_recapture_junction
                or plan.source is bot.committed_recapture_front):
            anchorTier = 2
        elif plan.junction_hold > 0 or plan.source_move_half:
            anchorTier = 1
        else:
            anchorTier = 0
        key = (
            anchorTier,
            len(plan.legs),
            -plan.last_capture_turn,
            plan.army_at_junction)
        if bestKey is None or key > bestKey:
            best = plan
            bestKey = key

    if best is None:
        return RecapturePlanSearchResult(None, 'no feasible split recapture')
    logbook.info(
        f'RECAPTURE_PLAN src={best.source} junction={best.junction} '
        f'hold={best.junction_hold} armyAtJunc={best.army_at_junction} '
        f'legs={[(str(l.target), l.needed_send, l.halves_used) for l in best.legs]} '
        f'lastCapture={best.last_capture_turn} move={best.next_move}')
    return RecapturePlanSearchResult(
        best,
        f'src {best.source} junc {best.junction} hold {best.junction_hold} '
        f'legs {[f"{l.target}x{l.needed_send}/h{l.halves_used}" for l in best.legs]}')
