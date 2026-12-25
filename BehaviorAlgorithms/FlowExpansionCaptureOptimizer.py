"""Capture-side route optimizer for routed FlowExpansion border plans.

Tests/test_FlowExpansionCaptureOptimizer.py::FlowExpansionCaptureOptimizerTests

Given the materialized main trunk (reversed friendly spine + target spine)
this module searches each capture edge for two strictly-better local
restructures - a reconnect through unused selected tiles, or a fork that
splits the departure into a half main move plus a full side branch -
validates the COMPLETE resulting move schedule (sent/defender/ownership/
turn-bonus arithmetic, shared overkill + orphan budget), and returns a fixed
ordered schedule the caller wraps in FlowExpansionCapturePlan. It never
mutates the baseline plan: None means "keep the original".
"""

import typing
from collections import deque
from dataclasses import dataclass

from base.client.map import MapBase
from base.client.tile import Tile
from Models import Move
from Gather.GatherCapturePlan import GatherCapturePlan
from BehaviorAlgorithms.FlowExpansionGatherOptimizer import FlowExpansionGatherSchedule
from Strategy.CityContestationSafety import (
    get_predicted_city_army_reserve,
    is_undiscovered_predicted_city,
)

MAX_RECONNECT_HOPS = 9
MAX_BFS_EXPANSIONS_PER_EDGE = 256

GatherScheduleFor = typing.Callable[
    [tuple[tuple[Move, ...], ...]], FlowExpansionGatherSchedule]


@dataclass(frozen=True, slots=True)
class FlowExpansionCaptureRoute:
    """Validated capture-side schedule produced by optimize_flow_expansion_capture.

    capture_paths holds one move tuple per schedule segment (the
    non-optimizable prefix segment is excluded) in submission order;
    ordered_moves is the flat executable schedule including the prefix and
    any anchored gather inserts. overkill is the side-terminal excess plus
    orphan charge actually spent against the shared budget. paths is the
    complete segmented gather+capture schedule (empty when no gather router
    was supplied); it flattens exactly to ordered_moves.
    """
    capture_paths: tuple[tuple[Move, ...], ...]
    ordered_moves: tuple[Move, ...]
    overkill: int
    paths: tuple[tuple[Move, ...], ...] = ()
    # Indices into ``paths`` that are pure gather donor chains (vs route
    # geometry), forwarded from the gather schedule so the pruner only removes
    # real gathers.  None when no gather router supplied the schedule.
    gather_indices: frozenset[int] | None = None


@dataclass(slots=True)
class _TileState:
    """Projected (owner, army, last growth boundary) for one tile."""
    owner: int
    army: int
    last_turn: int


def _is_friendly_owner(owner: int, player: int, team_ids: typing.Sequence[int]) -> bool:
    """True when `owner` is the player or a teammate."""
    return owner == player or (
        owner >= 0 and team_ids[owner] == team_ids[player])


def _is_hostile_tile(tile: Tile, player: int,
                     team_ids: typing.Sequence[int]) -> bool:
    """True when capturing `tile` is a real hostile/neutral capture."""
    return not _is_friendly_owner(tile.player, player, team_ids)


def _reachable_within(pool: set[Tile], seeds: set[Tile]) -> set[Tile]:
    """Tiles of `pool` reachable from `seeds` through pool adjacency only."""
    seen = set(seeds) & pool
    queue = deque(seen)
    while queue:
        cur = queue.popleft()
        for nxt in cur.movable:
            if nxt in pool and nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _validate_schedule(
        moves: typing.Sequence[Move],
        player: int,
        map: MapBase,
        army_at: typing.Callable[[Tile], int],
        turn_budget: int,
        side_ends: set[Tile],
) -> tuple[dict[Tile, int], dict[int, int]] | None:
    """Simulate the flat schedule; return (side-end excess, sent per move).

    Mirrors Sim.execute_turn: the board starts at map.turn, move k resolves
    at absolute turn map.turn + k + 1, and every OWNED tile (any team)
    lazily collects its per-even city/general bonus plus the independent
    50-turn round bonus through range arithmetic before the move reads its
    army. Returns None when any step is illegal: non-positive sent, a failed
    hostile capture, a non-adjacent or mountain dest, a non-self source, a
    swamp tile, or exceeding turn_budget. sent-per-move is recorded so
    callers can stamp Move.army_moved with projected amounts. Side-end
    excess is the spare army (post-entry army - 1) recorded at the last move
    into each endpoint before that turn's own growth boundary; an endpoint
    later used as a move source is not terminal and is not charged.
    """
    if len(moves) > turn_budget:
        return None
    team_ids = map.team_ids_by_player_index
    states: dict[int, _TileState] = {}

    def state_of(tile: Tile) -> _TileState:
        state = states.get(tile.tile_index)
        if state is None:
            state = _TileState(tile.player, army_at(tile), map.turn)
            states[tile.tile_index] = state
        return state

    def grow_to(tile: Tile, turn: int) -> None:
        """Apply owned-tile growth boundaries in (last_turn, turn - 1]."""
        state = state_of(tile)
        if state.owner < 0:
            state.last_turn = turn - 1
            return
        city = max(0, (turn - 1) // 2 - state.last_turn // 2)
        regular = max(0, (turn - 1) // 50 - state.last_turn // 50)
        if city and (tile.isCity or tile.isGeneral):
            state.army += city
        if regular and not tile.isDesert:
            state.army += regular
        state.last_turn = turn - 1

    sent_log: dict[int, int] = {}
    end_records: dict[Tile, tuple[int, int]] = {}
    for k, move in enumerate(moves):
        src, dst, half = move.source, move.dest, move.move_half
        if src.isSwamp or dst.isSwamp:
            return None
        if dst.isMountain or dst not in src.movable:
            return None
        turn = map.turn + k + 1
        grow_to(src, turn)
        grow_to(dst, turn)
        src_state = state_of(src)
        if src_state.owner != player:
            return None
        avail = src_state.army
        sent = avail // 2 if half else avail - 1
        if sent <= 0:
            return None
        sent_log[k] = sent
        dst_state = state_of(dst)
        if _is_friendly_owner(dst_state.owner, player, team_ids):
            dst_state.army += sent
            post_army = dst_state.army
        else:
            defender = dst_state.army
            if is_undiscovered_predicted_city(dst):
                defender += get_predicted_city_army_reserve(dst)
            if sent <= defender:
                return None
            post_army = sent - defender
            dst_state.owner = player
            dst_state.army = post_army
        if dst in side_ends:
            end_records[dst] = (k, max(0, post_army - 1))
        src_state.army = avail - sent
    end_excess: dict[Tile, int] = {}
    for tile, (entry_k, excess) in end_records.items():
        if not any(m.source is tile for m in moves[entry_k + 1:]):
            end_excess[tile] = excess
    return end_excess, sent_log


# Tests/test_Expansion.py::ExpansionTests.test_should_merge_general_army_into_frontline_before_launch:
# Fog launch funding must price the army delivered at the contact destination;
# unrelated terminal branch excess is not available to the collision.
def calculate_schedule_arrival_army(
        moves: typing.Sequence[Move], player: int, map: MapBase, destination: Tile,
) -> int | None:
    """Return the army delivered at the terminal tile, not other terminal stacks."""
    if not moves:
        return destination.army if destination.player == player else None
    checked = _validate_schedule(moves, player, map, lambda tile: tile.army, len(moves), {destination})
    if checked is None:
        return None
    excess, _ = checked
    if destination not in excess:
        return None
    return excess[destination] + 1


def calculate_schedule_terminal_unused_army(
        moves: typing.Sequence[Move],
        player: int,
        map: MapBase,
        army_at: typing.Callable[[Tile], int],
) -> int | None:
    """Project the surplus army left on terminal destinations of an exact move schedule.

    Tests/test_BotBehavior.py::BotBehaviorTests.test_should_not_waffle_about_need_to_kill_tiles:
    opportunistic multi-move expansion may commit only when it actually uses the army it
    spends. This prices the same terminal excess the capture optimizer validates: a
    destination that never departs later in the schedule contributes max(0, army - 1),
    while pass-through tiles and post-departure production behind the route do not count
    as stranded route army. Returns None when the schedule itself is illegal.
    """
    flat_moves = list(moves)
    terminal_dests: set[Tile] = set()
    for index, move in enumerate(flat_moves):
        if not any(later.source is move.dest for later in flat_moves[index + 1:]):
            terminal_dests.add(move.dest)

    checked = _validate_schedule(
        flat_moves,
        player,
        map,
        army_at,
        len(flat_moves),
        terminal_dests,
    )
    if checked is None:
        return None
    end_excess, _sent_log = checked
    return sum(end_excess.values())


def _bfs_candidates(
        src: Tile,
        nxt: Tile,
        pool: set[Tile],
        used: set[Tile],
        trunk_set: set[Tile],
        can_enter: typing.Callable[[Tile, Tile], bool],
        player: int,
        team_ids: typing.Sequence[int],
) -> tuple[list[tuple[Tile, ...]], list[tuple[Tile, ...]]]:
    """Bounded BFS from src over allowed X tiles.

    Returns (split_paths, reconnect_paths): split paths are X-only tuples
    containing at least one hostile tile; reconnect paths are X-only tuples
    that reach nxt through at least one hostile X. Neighbors are visited in
    stable tile_index order; visited is per-path so longer alternatives are
    not hidden by shorter prefixes.
    """
    splits: list[tuple[Tile, ...]] = []
    reconnects: list[tuple[Tile, ...]] = []
    queue: deque[tuple[Tile, tuple[Tile, ...], bool]] = deque()
    expansions = 0
    for t in sorted(src.movable, key=lambda t: t.tile_index):
        if t == nxt or t not in pool or t in used or t in trunk_set:
            continue
        if not can_enter(src, t):
            continue
        queue.append((t, (t,), _is_hostile_tile(t, player, team_ids)))
    while queue and expansions < MAX_BFS_EXPANSIONS_PER_EDGE:
        cur, path, saw_hostile = queue.popleft()
        expansions += 1
        if len(path) > MAX_RECONNECT_HOPS:
            continue
        if saw_hostile:
            splits.append(path)
        # A path at the hop cap is a legal split terminal but must not
        # expand: children would exceed the cap, and the +1 nxt landing hop
        # makes reconnects one hop stricter still (len(path) < MAX below).
        if len(path) >= MAX_RECONNECT_HOPS:
            continue
        for t in sorted(cur.movable, key=lambda t: t.tile_index):
            # nxt is always a trunk tile, so the trunk_set exclusion must not
            # swallow the reconnect-endpoint check or no detour can ever close.
            if t == nxt:
                # path X hops + the nxt hop must stay within the cap, so a
                # MAX-length X path may split but never reconnect.
                if (saw_hostile and len(path) < MAX_RECONNECT_HOPS
                        and can_enter(cur, nxt)):
                    reconnects.append(path)
                continue
            if t in path or t in used or t in trunk_set or t == src:
                continue
            if t not in pool or not can_enter(cur, t):
                continue
            queue.append((t, path + (t,),
                          saw_hostile or _is_hostile_tile(t, player, team_ids)))
    splits.sort(key=lambda p: (len(p), tuple(t.tile_index for t in p)))
    reconnects.sort(key=lambda p: (len(p), tuple(t.tile_index for t in p)))
    return splits, reconnects


def _moves(coords: typing.Sequence[Tile]) -> list[Move]:
    """Full moves along an ordered tile chain."""
    return [Move(a, b) for a, b in zip(coords, coords[1:])]


def _copy_move(move: Move) -> Move:
    """Independent Move object sharing tile references."""
    clone = Move(move.source, move.dest, move.move_half)
    clone.army_moved = move.army_moved
    return clone


def project_flow_expansion_moves_strict(
        moves: list[Move],
        player: int,
        map: MapBase,
        army_at: typing.Callable[[Tile], int],
        turn_budget: int,
        side_ends: set[Tile],
) -> dict[int, int] | None:
    """Strictly project a flat move schedule and stamp sent sizes.

    Runs the same _validate_schedule projection the capture optimizer uses for
    every candidate, with no fog-suffix tolerance: every move must have a
    positive send and every hostile capture must be funded by the projected
    board.  On success each move's army_moved is stamped with the projected
    sent amount and the sent-per-move-index log is returned; on any illegal
    step None is returned and the caller must keep its legal fallback rather
    than emit the reduced schedule.
    """
    checked = _validate_schedule(
        moves, player, map, army_at, turn_budget, side_ends)
    if checked is None:
        return None
    _end_excess, sent_log = checked
    for k, m in enumerate(moves):
        if k in sent_log:
            m.army_moved = sent_log[k]
    return sent_log


def optimize_flow_expansion_capture(
        map: MapBase,
        player: int,
        trunk: tuple[Tile, ...],
        first_eligible: int,
        unused_friendly: set[Tile],
        unused_target: set[Tile],
        gather_moves_for: typing.Callable[[frozenset[Tile]], dict[Tile, tuple[Move, ...]]],
        army_at: typing.Callable[[Tile], int],
        can_enter: typing.Callable[[Tile, Tile], bool],
        turn_budget: int,
        overkill_budget: int,
        orphan_friendly: set[Tile] | None = None,
        schedule_for: GatherScheduleFor | None = None,
) -> FlowExpansionCaptureRoute | None:
    """Search capture edges for validated reconnect/split improvements.

    Returns a FlowExpansionCaptureRoute only when at least one unused
    selected tile was consumed by a strictly-validated improvement;
    otherwise None and the caller keeps the original plan untouched. The
    baseline itself is never emitted - every returned schedule is
    re-projected in full, including anchored gather inserts.

    orphan_friendly optionally widens the orphan-charge donor set beyond
    unused_friendly (e.g. friendly gather tiles outside the selected window
    or owned target pass-throughs): donors join the orphan reachability pool
    so a detour that strands them is charged, but they never become BFS
    candidates themselves. None preserves the unused_friendly-only default.
    """
    if first_eligible < 0 or first_eligible >= len(trunk) - 1:
        return None
    team_ids = map.team_ids_by_player_index
    trunk_set = set(trunk)
    pool = (set(unused_friendly) | set(unused_target)) - trunk_set
    pool = {t for t in pool
            if not t.isGeneral and not is_undiscovered_predicted_city(t)}
    if not pool:
        return None
    donors = unused_friendly if orphan_friendly is None else orphan_friendly
    orphan_pool = pool | (donors - trunk_set)

    # Segments: [0] is the non-optimizable prefix (trunk edges before
    # first_eligible); [1] is the main capture thread. Forks splice new
    # segment lists between a segment's head and tail.
    segments: list[list[Move]] = [
        _moves(trunk[:first_eligible + 1]),
        _moves(trunk[first_eligible:]),
    ]
    fork_roots: set[Tile] = set()
    side_ends: set[Tile] = set()
    used: set[Tile] = set()

    # Orphan accounting: reachability of the orphan pool (BFS pool plus any
    # extra donors) from trunk-adjacent seeds, computed once before
    # optimization; each candidate charges only the donor tiles it newly
    # strands.
    seeds = {t for t in orphan_pool if any(n in trunk_set for n in t.movable)}
    orphan_before = _reachable_within(orphan_pool, seeds)

    def orphan_charge(xs: typing.Iterable[Tile]) -> int:
        consumed = used | set(xs)
        remaining_pool = orphan_pool - consumed
        remaining_seeds = seeds - consumed
        after = _reachable_within(remaining_pool, remaining_seeds)
        stranded = (orphan_before - consumed) - after
        return sum(max(0, army_at(t) - 1) for t in stranded & donors)

    # Anchored gather inserts must be applied to EVERY candidate before
    # validation: consumed friendly X changes which gather forest the plan
    # needs, and the army it brings decides whether the candidate is legal.
    # The callback is cached per unique consumed-friendly set.
    gather_cache: dict[frozenset[Tile], dict[Tile, tuple[Move, ...]]] = {}
    # When a gather router is supplied it owns the whole executable schedule
    # (ordinary gathers early, crossing gathers before each anchor departure),
    # so each tentative geometry is routed once and cached by its immutable
    # segment tuple.
    schedule_cache: dict[tuple[tuple[Move, ...], ...], FlowExpansionGatherSchedule] = {}

    def scheduled(changed_segments: list[list[Move]], removed: set[Tile]) -> list[Move]:
        """Flatten segments and splice each anchor's gather moves before that
        anchor's first departure (after its last inbound edge)."""
        if schedule_for is not None:
            geom = tuple(tuple(seg) for seg in changed_segments)
            sched = schedule_cache.get(geom)
            if sched is None:
                sched = schedule_for(geom)
                schedule_cache[geom] = sched
            return list(sched.moves)
        key = frozenset(t for t in removed if t in unused_friendly)
        if key not in gather_cache:
            gather_cache[key] = gather_moves_for(key)
        inserts = gather_cache[key]
        flat = [m for s in changed_segments for m in s]
        placements: list[tuple[int, int, tuple[Move, ...]]] = []
        present = {m.source.tile_index for m in flat} | {m.dest.tile_index for m in flat}
        for anchor, gather_moves in inserts.items():
            if anchor.tile_index not in present:
                continue
            dep = next((i for i, m in enumerate(flat)
                        if m.source.tile_index == anchor.tile_index), None)
            if dep is None:
                placements.append((len(flat), anchor.tile_index, gather_moves))
                continue
            ins = dep
            for j in range(dep - 1, -1, -1):
                if flat[j].dest.tile_index == anchor.tile_index:
                    ins = j + 1
                    break
            placements.append((ins, anchor.tile_index, gather_moves))
        for pos, _aidx, gather_moves in sorted(placements, key=lambda p: (-p[0], p[1])):
            flat[pos:pos] = [_copy_move(m) for m in gather_moves]
        return flat

    si = 1
    ei = 0
    while si < len(segments):
        seg = segments[si]
        if ei >= len(seg):
            si += 1
            ei = 0
            continue
        move = seg[ei]
        src, nxt = move.source, move.dest
        ei += 1
        if src in fork_roots:
            continue
        # Adjacency gate: no legal X neighbor means no detour or split can
        # start here, so skip the BFS entirely.
        if not any(t in pool and t not in used and can_enter(src, t)
                   for t in src.movable):
            continue
        splits, reconnects = _bfs_candidates(
            src, nxt, pool, used, trunk_set, can_enter, player, team_ids)
        base_len = sum(len(s) for s in segments)
        # Every candidate only grows the schedule (splits add the side
        # branch, reconnects replace one edge with a longer detour) and
        # gather inserts are never removed by the segment count, so once the
        # bare segment length reaches the turn budget nothing left can be
        # scheduled legally.
        if base_len >= turn_budget:
            break
        # Splits first: validate every legal split path and keep the best by
        # (this branch's terminal excess, -hostile count, move count, indices).
        best_split: tuple[tuple, list[list[Move]], tuple[Tile, ...]] | None = None
        for xs in splits:
            # Early skips: orphan over budget or minimum added movement over
            # the turn budget can never become legal with gather inserts.
            charge = orphan_charge(xs)
            if charge > overkill_budget:
                continue
            side = _moves((src,) + xs)
            if base_len + len(side) > turn_budget:
                continue
            tentative_segments = (
                segments[:si]
                + [seg[:ei - 1] + [Move(src, nxt, True)], side, seg[ei:]]
                + segments[si + 1:])
            tentative_side_ends = side_ends | {xs[-1]}
            flat = scheduled(tentative_segments, used | set(xs))
            checked = _validate_schedule(
                flat, player, map, army_at, turn_budget, tentative_side_ends)
            if checked is None:
                continue
            end_excess, _sent = checked
            if sum(end_excess.values()) + charge > overkill_budget:
                continue
            hostile = sum(1 for t in xs if _is_hostile_tile(t, player, team_ids))
            # Dead-end half-split guard: a side branch whose terminal excess dwarfs the
            # hostile captures it performs just strands army on a dead end (jHDEUAhRQ
            # t142: 27 army half-splitting onto a single 1-tile neutral dead end left
            # 12-13 army uselessly parked). The excess must be proportionate to both
            # the number of hostile captures and their actual capture cost.
            side_excess = end_excess.get(xs[-1], 0)
            side_hostile_cost = sum(army_at(t) + 1 for t in xs if _is_hostile_tile(t, player, team_ids))
            if side_excess > max(2, 3 * hostile) and side_excess > side_hostile_cost:
                continue
            rank = (end_excess.get(xs[-1], 0), -hostile, len(side),
                    tuple(t.tile_index for t in xs))
            if best_split is None or rank < best_split[0]:
                best_split = (rank, tentative_segments, xs)
        if best_split is not None:
            _rank, segments, xs = best_split
            used.update(xs)
            side_ends.add(xs[-1])
            fork_roots.add(src)
            # Advance to the inserted side segment: its first edge departs
            # the forked root (skipped), then interior edges may nest-fork.
            si += 1
            ei = 0
        else:
            # Reconnects: first legal (shortest, stable) detour wins.
            for xs in reconnects:
                charge = orphan_charge(xs)
                if charge > overkill_budget:
                    continue
                detour = _moves((src,) + xs + (nxt,))
                if base_len + len(detour) - 1 > turn_budget:
                    continue
                tentative = (segments[:si]
                             + [seg[:ei - 1] + detour + seg[ei:]]
                             + segments[si + 1:])
                flat = scheduled(tentative, used | set(xs))
                checked = _validate_schedule(
                    flat, player, map, army_at, turn_budget, side_ends)
                if checked is None:
                    continue
                end_excess, _sent = checked
                if sum(end_excess.values()) + charge > overkill_budget:
                    continue
                used.update(xs)
                segments = tentative
                # ei already points at the second inserted detour move, so
                # the scanner continues inside the new branch edges.
                break

    if not used:
        return None

    # Final validation of the exact emitted schedule (gather inserts already
    # applied per-candidate; re-apply once for the accepted used set so the
    # emitted flat matches what was validated); stamp projected army_moved.
    flat = scheduled(segments, used)
    checked = _validate_schedule(
        flat, player, map, army_at, turn_budget, side_ends)
    if checked is None:
        return None
    end_excess, sent_log = checked
    for k, m in enumerate(flat):
        if k in sent_log:
            m.army_moved = sent_log[k]

    remaining_pool = orphan_pool - used
    remaining_after = _reachable_within(remaining_pool, seeds - used)
    stranded = (orphan_before - used) - remaining_after
    final_orphan = sum(max(0, army_at(t) - 1) for t in stranded & donors)
    final_paths: tuple[tuple[Move, ...], ...] = ()
    final_gather_indices: frozenset[int] | None = None
    if schedule_for is not None:
        geom = tuple(tuple(seg) for seg in segments)
        sched = schedule_cache.get(geom)
        if sched is None:
            sched = schedule_for(geom)
            schedule_cache[geom] = sched
        final_paths = sched.paths
        final_gather_indices = sched.gather_indices
    return FlowExpansionCaptureRoute(
        capture_paths=tuple(tuple(seg) for seg in segments[1:] if seg),
        ordered_moves=tuple(flat),
        overkill=sum(end_excess.values()) + final_orphan,
        paths=final_paths,
        gather_indices=final_gather_indices,
    )


class FlowExpansionCapturePlan(GatherCapturePlan):
    """GatherCapturePlan with a fixed multi-branch capture schedule.

    Tests/test_FlowExpansionCaptureOptimizer.py exercises the half-flag fork
    schedule (half main departure + full side departure) through the real
    simulator; capture_paths preserves the per-segment branch structure for
    downstream consumers while ordered_moves stays the executable schedule.
    """
    __slots__ = ('_route_moves', '_capture_paths', '_paths')

    def __init__(self, base: GatherCapturePlan,
                 route: FlowExpansionCaptureRoute):
        super().__init__(
            rootNodes=[n.deep_clone() for n in base.root_nodes],
            map=base._map,
            econValue=base._econ_value,
            turnsTotalInclCap=len(route.ordered_moves),
            gatherValue=base.gathered_army,
            gatherCapturePoints=base.gather_capture_points,
            gatherTurns=base.gather_turns,
            requiredDelay=base._requiredDelay,
            friendlyCityCount=base.friendly_city_count,
            enemyCityCount=base.enemy_city_count,
            asPlayer=base.player,
            gatherTarget=base.gather_target,
        )
        self.value_func = base.value_func
        self.approximate_capture_tiles = set(base.approximate_capture_tiles)
        self.has_more_moves = bool(route.ordered_moves)
        self._route_moves = [_copy_move(m) for m in route.ordered_moves]
        # Keep the legacy cache pointed at the explicit schedule so
        # __getstate__ never re-materializes moves from root_nodes.
        self._move_list = self._route_moves
        self._capture_paths = tuple(
            tuple(_copy_move(m) for m in path) for path in route.capture_paths)
        # flow_paths is the complete segmented gather+capture schedule; it
        # must flatten exactly to the executable ordered_moves.  Routes built
        # without a gather router carry no explicit segmentation, so fall back
        # to one contiguous segment over the ordered moves.
        if route.paths:
            self._paths = tuple(
                tuple(_copy_move(m) for m in path) for path in route.paths)
        elif route.ordered_moves:
            # No explicit router segmentation: derive contiguous executable
            # runs so fork legs that share a root but depart differently (and
            # any non-adjacent or post-half continuation) stay distinct
            # segments instead of collapsing into one blob.  A run breaks
            # before a move whose source is not the previous dest, or right
            # after a half send - a half departure and its continuation are
            # separate executable units, matching _contiguous_move_runs.
            runs: list[list[Move]] = []
            cur_run: list[Move] = []
            prev: Move | None = None
            for m in route.ordered_moves:
                if prev is not None and (
                        prev.dest.tile_index != m.source.tile_index
                        or prev.move_half):
                    runs.append(cur_run)
                    cur_run = []
                cur_run.append(_copy_move(m))
                prev = m
            if cur_run:
                runs.append(cur_run)
            self._paths = tuple(tuple(r) for r in runs)
        else:
            self._paths = ()

    @property
    def capture_paths(self) -> tuple[tuple[Move, ...], ...]:
        """Per-segment branch structure of the fixed capture schedule.

        Each tuple is one schedule segment in submission order (the
        non-optimizable prefix is excluded); segments emptied by
        pop_first_move are dropped so the structure always mirrors the
        remaining _route_moves.
        """
        return self._capture_paths

    @property
    def flow_paths(self) -> tuple[tuple[Move, ...], ...]:
        """Complete segmented gather+capture schedule in submission order.

        Flattens exactly to the executable ordered_moves; each tuple is one
        contiguous run (gather chain or capture segment).  Unlike
        capture_paths this includes the gather inserts and the non-optimizable
        prefix, so it is the authoritative submission segmentation.
        """
        return self._paths

    def get_move_list(self) -> list[Move]:
        return list(self._route_moves)

    def get_first_move(self) -> Move | None:
        return self._route_moves[0] if self._route_moves else None

    def pop_first_move(self) -> Move | None:
        if not self._route_moves:
            return None
        move = self._route_moves.pop(0)
        # capture_paths hold independent Move copies, so match by move
        # signature; gather inserts are not in any path and match nothing.
        sig = (move.source.tile_index, move.dest.tile_index, move.move_half)
        self._capture_paths = tuple(
            path for path in (
                tuple(m for m in path
                      if (m.source.tile_index, m.dest.tile_index, m.move_half) != sig)
                for path in self._capture_paths)
            if path)
        # flow_paths flattens to _route_moves, so the popped head is the first
        # move of the first non-empty segment; drop emptied segments.
        if self._paths:
            segs = [list(s) for s in self._paths]
            for s in segs:
                if s:
                    s.pop(0)
                    break
            self._paths = tuple(tuple(s) for s in segs if s)
        self._turns = len(self._route_moves)
        self.has_more_moves = bool(self._route_moves)
        return move

    def pop_flow_segment_head(self, move_index: int) -> Move | None:
        """Pop the head of the flow segment starting at flat ``move_index``.

        ``move_index`` is the flat index into the executable move order that
        ``classify_last_move`` returns for a matched segment head - it may
        address a LATER segment's head when an out-of-order gather executes
        before earlier segments finish.  Only that segment's head is consumed;
        every other segment and its order is preserved.  Returns the popped
        Move, or None when no segment head sits at ``move_index``.
        """
        if move_index < 0 or move_index >= len(self._route_moves):
            return None
        offset = 0
        target_seg = -1
        for si, seg in enumerate(self._paths):
            if not seg:
                continue
            if offset == move_index:
                target_seg = si
                break
            offset += len(seg)
        if target_seg < 0:
            return None
        move = self._route_moves.pop(move_index)
        # capture_paths hold independent Move copies, so match by move
        # signature exactly like pop_first_move.
        sig = (move.source.tile_index, move.dest.tile_index, move.move_half)
        self._capture_paths = tuple(
            path for path in (
                tuple(m for m in path
                      if (m.source.tile_index, m.dest.tile_index, m.move_half) != sig)
                for path in self._capture_paths)
            if path)
        segs = [list(s) for s in self._paths]
        segs[target_seg].pop(0)
        self._paths = tuple(tuple(s) for s in segs if s)
        self._turns = len(self._route_moves)
        self.has_more_moves = bool(self._route_moves)
        return move

    def clone(self) -> 'FlowExpansionCapturePlan':
        clone = FlowExpansionCapturePlan(self, self._as_route())
        clone._econ_value = self._econ_value
        clone.gathered_army = self.gathered_army
        clone.gather_capture_points = self.gather_capture_points
        clone.gather_turns = self.gather_turns
        clone.fog_gather_turns = self.fog_gather_turns
        clone.fog_gather_army = self.fog_gather_army
        clone._requiredDelay = self._requiredDelay
        clone.approximate_capture_tiles = set(self.approximate_capture_tiles)
        return clone

    def _as_route(self) -> FlowExpansionCaptureRoute:
        return FlowExpansionCaptureRoute(
            capture_paths=self._capture_paths,
            ordered_moves=tuple(self._route_moves),
            overkill=0,
            paths=self._paths)

    def __getstate__(self):
        state = super().__getstate__()
        state['_route_moves'] = self._route_moves
        state['_capture_paths'] = self._capture_paths
        state['_paths'] = self._paths
        return state

    def __setstate__(self, state):
        self._route_moves = state.pop('_route_moves')
        self._capture_paths = state.pop('_capture_paths')
        self._paths = state.pop('_paths')
        super().__setstate__(state)

    @property
    def tileList(self) -> list[Tile]:
        tiles: list[Tile] = []
        seen: set[Tile] = set()
        for move in self._route_moves:
            for t in (move.source, move.dest):
                if t not in seen:
                    seen.add(t)
                    tiles.append(t)
        # Flow-estimated downstream captures stay valued even though the
        # explicit schedule never touches them, matching base-plan coverage.
        for t in self.approximate_capture_tiles:
            if t not in seen:
                seen.add(t)
                tiles.append(t)
        return tiles

    @property
    def tileSet(self) -> set[Tile]:
        tiles = {t for move in self._route_moves
                 for t in (move.source, move.dest)}
        tiles.update(self.approximate_capture_tiles)
        return tiles

    @property
    def tiles(self) -> typing.Iterable[Tile]:
        return iter(self.tileList)
