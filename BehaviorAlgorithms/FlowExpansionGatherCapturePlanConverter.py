from __future__ import annotations

import typing
from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass

from base.client.tile import Tile
from Strategy.CityContestationSafety import is_undiscovered_predicted_city


@dataclass(frozen=True, slots=True)
class FlowExpansionSpines:
    """Both paths are ordered outward from the selected crossover."""
    friendly: tuple[Tile, ...]
    target: tuple[Tile, ...]


@dataclass(frozen=True, slots=True)
class FlowExpansionBorderSplit:
    """Off-spine gather tree edges (source, parent), capture path, root donor, and stranded extra army."""
    gather_edges: tuple[tuple[Tile, Tile], ...]
    friendly_tiles: frozenset[Tile]
    target: tuple[Tile, ...]
    overkill: int
    root: Tile

    @property
    def moves(self) -> int:
        """Total moves this split contributes: gather edges plus capture hops."""
        return len(self.gather_edges) + len(self.target)


_DIRECTION_ORDER: tuple[tuple[int, int], ...] = ((0, -1), (1, 0), (0, 1), (-1, 0))

_SUBSET_CAP: int = 1024
_TAIL_CAP: int = 1024
_STATE_CAP: int = 8192


def _direction_between(a: Tile, b: Tile) -> tuple[int, int]:
    """Unit grid direction from tile a to adjacent tile b (one of _DIRECTION_ORDER)."""
    dx = (b.x > a.x) - (b.x < a.x)
    dy = (b.y > a.y) - (b.y < a.y)
    return (dx, dy)


def _coord_sig(tile: Tile) -> tuple[int, int]:
    """Deterministic coordinate signature for tie-breaking."""
    return (tile.x, tile.y)


def _bend_count(path: tuple[Tile, ...], initial_dir: tuple[int, int]) -> int:
    """Count direction changes along path; the first step already counts a bend
    when it differs from initial_dir (the border-crossing direction)."""
    bends = 0
    prev_dir = initial_dir
    for a, b in zip(path, path[1:]):
        d = _direction_between(a, b)
        if d != prev_dir:
            bends += 1
        prev_dir = d
    return bends


def _path_city_count(path: tuple[Tile, ...]) -> int:
    """Count city/general tiles on a spine path for tie-break ranking."""
    return sum(1 for t in path if t.isCity or t.isGeneral)


def _bfs_layers(
        side_tiles: set[Tile],
        border_tile: Tile,
        can_enter: typing.Callable[[Tile, Tile], bool],
) -> dict[Tile, int]:
    """Shortest legal distances from border_tile over side_tiles only."""
    dist: dict[Tile, int] = {border_tile: 0}
    queue: deque[Tile] = deque([border_tile])
    while queue:
        cur = queue.popleft()
        for nxt in cur.movable:
            if nxt not in side_tiles or nxt in dist:
                continue
            if not can_enter(cur, nxt):
                continue
            dist[nxt] = dist[cur] + 1
            queue.append(nxt)
    return dist


def _straightest_layer_table(
        dist: dict[Tile, int],
        border_tile: Tile,
        side_tiles: set[Tile],
        initial_dir: tuple[int, int],
        can_enter: typing.Callable[[Tile, Tile], bool],
        city_weight: bool,
) -> dict[tuple[Tile, tuple[int, int]], tuple[tuple, tuple[Tile, tuple[int, int]]]]:
    """Build the straightest-path predecessor table once for every layer.

    Returns the same ``best`` map ``_recover_straightest_path`` used to build
    per endpoint - ``(tile, incoming_dir) -> (score_key, predecessor_state)`` -
    but computed to the deepest distance in ``dist`` so every legal endpoint
    can recover its path without rebuilding the table.  Ranking inside the
    table is unchanged: maximize city/general count (friendly side only),
    minimize bends, then deterministic coordinates.
    """
    best: dict[tuple[Tile, tuple[int, int]], tuple[tuple, tuple[Tile, tuple[int, int]]]] = {}
    for nxt in border_tile.movable:
        if nxt not in side_tiles or dist.get(nxt) != 1 or not can_enter(border_tile, nxt):
            continue
        d = _direction_between(border_tile, nxt)
        bends = 0 if d == initial_dir else 1
        cities = 1 if (city_weight and (nxt.isCity or nxt.isGeneral)) else 0
        best[(nxt, d)] = ((-cities, bends, _coord_sig(nxt)), (border_tile, initial_dir))

    # expand along increasing distance; predecessors sit one layer closer
    for d in range(2, max(dist.values()) + 1):
        for tile in sorted((t for t in side_tiles if dist.get(t) == d), key=_coord_sig):
            for prev in tile.movable:
                if prev not in side_tiles or dist.get(prev) != d - 1:
                    continue
                if not can_enter(prev, tile):
                    continue
                move_dir = _direction_between(prev, tile)
                for pdir in _DIRECTION_ORDER:
                    prev_entry = best.get((prev, pdir))
                    if prev_entry is None:
                        continue
                    pkey, _pstate = prev_entry
                    bends = pkey[1] + (0 if move_dir == pdir else 1)
                    cities = -pkey[0] + (1 if (city_weight and (tile.isCity or tile.isGeneral)) else 0)
                    key = (-cities, bends, _coord_sig(tile))
                    state = (tile, move_dir)
                    cur = best.get(state)
                    if cur is None or key < cur[0]:
                        best[state] = (key, (prev, pdir))
    return best


def _recover_from_table(
        best: dict[tuple[Tile, tuple[int, int]], tuple[tuple, tuple[Tile, tuple[int, int]]]],
        border_tile: Tile,
        endpoint: Tile,
        initial_dir: tuple[int, int],
) -> tuple[Tile, ...]:
    """Recover the straightest shortest path border_tile -> endpoint from a
    prebuilt ``_straightest_layer_table``."""
    if endpoint is border_tile:
        return (border_tile,)

    end = min(
        ((state, val) for state, val in best.items() if state[0] is endpoint),
        key=lambda kv: kv[1][0],
        default=None)
    if end is None:
        raise AssertionError(
            f'no shortest-path predecessor state for spine endpoint '
            f'({endpoint.x},{endpoint.y})')
    path = [endpoint]
    state = end[0]
    while state[0] is not border_tile:
        _key, pstate = best[state]
        path.append(pstate[0])
        state = pstate
    path.reverse()
    return tuple(path)


def _recover_straightest_path(
        dist: dict[Tile, int],
        border_tile: Tile,
        endpoint: Tile,
        side_tiles: set[Tile],
        initial_dir: tuple[int, int],
        can_enter: typing.Callable[[Tile, Tile], bool],
        city_weight: bool,
) -> tuple[Tile, ...]:
    """Recover the straightest shortest path border_tile -> endpoint.

    Thin wrapper kept for callers that only need one endpoint: builds the
    layer table to that endpoint's distance and recovers from it.
    """
    table = _straightest_layer_table(dist, border_tile, side_tiles,
                                     initial_dir, can_enter, city_weight)
    return _recover_from_table(table, border_tile, endpoint, initial_dir)


def _straightest_spine_path(
        side_tiles: set[Tile],
        border_tile: Tile,
        initial_dir: tuple[int, int],
        can_enter: typing.Callable[[Tile, Tile], bool],
        city_weight: bool,
        prefer_capture: bool,
        as_player: int,
) -> tuple[Tile, ...]:
    """Find the outward spine for one side of a crossover.

    Endpoint pool prefers actual capture terminals (tiles not owned by
    as_player) on the target side; distance is shortest-legal BFS distance, not
    longest walk. Among equal-distance candidates the straightest/city-weighted
    path wins, then coordinates.
    """
    dist = _bfs_layers(side_tiles, border_tile, can_enter)
    if len(dist) <= 1:
        return (border_tile,)
    if prefer_capture:
        capture_pool = [t for t in dist if t.player != as_player]
        pool = capture_pool or list(dist)
    else:
        pool = list(dist)

    # Build the predecessor table once for every distance layer so each legal
    # endpoint recovers its straightest path cheaply (no per-endpoint rebuild,
    # no exponential search).
    table = _straightest_layer_table(
        dist, border_tile, side_tiles, initial_dir, can_enter, city_weight)

    path_cache: dict[Tile, tuple[Tile, ...]] = {}

    def path_for(t: Tile) -> tuple[Tile, ...]:
        if t not in path_cache:
            path_cache[t] = _recover_from_table(table, border_tile, t, initial_dir)
        return path_cache[t]

    if city_weight:
        # City-first endpoint choice on the friendly spine: every legal
        # endpoint (not just the farthest) is a candidate, ranked by collected
        # city/general count, then distance, then straightness.  A shorter
        # city-rich spine therefore beats a longer empty one; when no path
        # collects a city the distance term reproduces the old farthest-endpoint
        # winner exactly.  The border tile itself is excluded so a degenerate
        # length-1 "spine" can never win on a border city alone.
        endpoints = [t for t in pool if t is not border_tile]

        def endpoint_rank(t: Tile) -> tuple:
            path = path_for(t)
            return (
                -_path_city_count(path),
                -dist[t],
                _bend_count(path, initial_dir),
                _coord_sig(t),
            )
    else:
        max_dist = max(dist[t] for t in pool)
        endpoints = [t for t in pool if dist[t] == max_dist]

        def endpoint_rank(t: Tile) -> tuple:
            path = path_for(t)
            return (
                _bend_count(path, initial_dir),
                _coord_sig(t),
            )

    best_endpoint = min(endpoints, key=endpoint_rank)
    return path_for(best_endpoint)


def find_flow_expansion_spines(
    friendly_tiles: set[Tile], target_tiles: set[Tile],
    friendly_border: set[Tile], target_border: set[Tile],
    as_player: int,
    can_enter: typing.Callable[[Tile, Tile], bool],
) -> FlowExpansionSpines | None:
    """Find outward paths rooted at a selected physical island crossover.

    Searches each valid (friendly border tile, target border tile) adjacent pair
    inside the selected sets, builds the straightest outward spine on each side,
    and ranks pairs by target length, target bends, friendly depth/city count,
    friendly bends, then stable tile_index ties.
    """
    candidates: list[tuple[tuple, FlowExpansionSpines]] = []
    for f_tile in sorted(friendly_border & friendly_tiles, key=lambda t: t.tile_index):
        for t_tile in sorted(target_border & target_tiles, key=lambda t: t.tile_index):
            if t_tile not in f_tile.movable or f_tile not in t_tile.movable:
                continue
            if not can_enter(f_tile, t_tile):
                continue
            # friendly outward traversal runs opposite the gather flow, so the
            # real can_enter direction is applied with src/dst swapped.
            friendly_can_enter = lambda cur, nxt: can_enter(nxt, cur)
            friendly_dir = _direction_between(t_tile, f_tile)
            target_dir = _direction_between(f_tile, t_tile)
            friendly_path = _straightest_spine_path(
                friendly_tiles, f_tile, friendly_dir,
                friendly_can_enter, city_weight=True, prefer_capture=False, as_player=as_player)
            target_path = _straightest_spine_path(
                target_tiles, t_tile, target_dir,
                can_enter, city_weight=False, prefer_capture=True, as_player=as_player)
            rank = (
                -len(target_path),
                _bend_count(target_path, target_dir),
                # City/general richness outranks friendly depth so a
                # city-collecting crossover beats a longer empty spine.
                -_path_city_count(friendly_path),
                -len(friendly_path),
                _bend_count(friendly_path, friendly_dir),
                tuple(_coord_sig(t) for t in target_path),
                tuple(_coord_sig(t) for t in friendly_path),
            )
            candidates.append((rank, FlowExpansionSpines(
                friendly=tuple(friendly_path), target=tuple(target_path))))
    if not candidates:
        return None
    candidates.sort(key=lambda kv: kv[0])
    return candidates[0][1]


def flow_expansion_fog_allowance(target_path: tuple[Tile, ...]) -> int:
    """Approved speculative-capture budget for the invisible suffix of a spine.

    Returns 2 when the last five target-spine tiles are all invisible, 1 when
    the last two are, else 0. Shared by the split solver's overkill budget and
    the main plan's affordability check so both agree on the same suffix.
    """
    if len(target_path) >= 5 and all(not t.visible for t in target_path[-5:]):
        return 2
    if len(target_path) >= 2 and all(not t.visible for t in target_path[-2:]):
        return 1
    return 0


def _window_island_ids(spine: tuple[Tile, ...], island_by_tile: typing.Mapping[Tile, int], count: int = 2) -> set[int]:
    """First `count` distinct island ids encountered in order along a spine."""
    ids: list[int] = []
    for tile in spine:
        island_id = island_by_tile.get(tile)
        if island_id is None:
            continue
        if island_id not in ids:
            ids.append(island_id)
            if len(ids) >= count:
                break
    return set(ids)


def _connected_subsets_containing(
        root: Tile, candidates: set[Tile], cap: int = _SUBSET_CAP,
) -> list[frozenset[Tile]]:
    """Enumerate connected subsets of candidates containing root.

    Grows each subset by adjacent unused tiles in tile-index order; unseen
    frozensets are marked on insertion so duplicate states are never requeued.
    """
    result: list[frozenset[Tile]] = []
    seen: set[frozenset[Tile]] = {frozenset([root])}
    queue: deque[tuple[frozenset[Tile], set[Tile]]] = deque([(frozenset([root]), {root})])
    while queue and len(result) < cap:
        subset, members = queue.popleft()
        result.append(subset)
        frontier: set[Tile] = set()
        for t in members:
            for adj in t.movable:
                if adj in candidates and adj not in members:
                    frontier.add(adj)
        for adj in sorted(frontier, key=lambda t: t.tile_index):
            new_subset = frozenset(members | {adj})
            if new_subset in seen:
                continue
            seen.add(new_subset)
            queue.append((new_subset, set(new_subset)))
    return result


def _target_tails(
        first_target: Tile, candidates: set[Tile],
        can_enter: typing.Callable[[Tile, Tile], bool], cap: int = _TAIL_CAP,
) -> list[tuple[Tile, ...]]:
    """Simple non-repeating contiguous target tails starting at first_target.

    Every prefix (including length-1) is a candidate capture path; enumeration
    continues past prefixes that would overkill since farther captures can use
    the same army. Predicted-city tiles are never traversed or captured.
    """
    if is_undiscovered_predicted_city(first_target):
        return []
    tails: list[tuple[Tile, ...]] = []
    stack: list[tuple[Tile, ...]] = [(first_target,)]
    seen_states = 0
    while stack and seen_states < cap:
        path = stack.pop()
        seen_states += 1
        tails.append(path)
        last = path[-1]
        for nxt in sorted(last.movable, key=lambda t: t.tile_index):
            if nxt not in candidates or nxt in path:
                continue
            if not can_enter(last, nxt):
                continue
            if is_undiscovered_predicted_city(nxt):
                continue
            stack.append(path + (nxt,))
    return tails


def _tail_cost(
        tail: tuple[Tile, ...],
        gather_moves: int,
        army_at: typing.Callable[[Tile], int],
) -> int:
    """Army cost to capture tail after gather_moves gather hops.

    Owned (player >= 0) city defenders grow by one every two elapsed turns, so
    the projected cost of the i-th (1-based) capture is
    army_at + 1 + (gather_moves + i) // 2. Neutral cities do not grow.
    """
    cost = 0
    for i, t in enumerate(tail, start=1):
        growth = (gather_moves + i) // 2 if (t.isCity and t.player >= 0) else 0
        cost += army_at(t) + 1 + growth
    return cost


def _build_gather_edges(root: Tile, subset: frozenset[Tile],
                        army_at: typing.Callable[[Tile], int],
                        can_enter: typing.Callable[[Tile, Tile], bool]) -> tuple[tuple[Tile, Tile], ...] | None:
    """Rooted tree oriented INTO root over subset; drop army_at<=1 leaves (1s conduit)."""
    members = set(subset)
    parent: dict[Tile, Tile] = {}
    dist: dict[Tile, int] = {root: 0}
    queue: deque[Tile] = deque([root])
    while queue:
        cur = queue.popleft()
        for nxt in sorted(cur.movable, key=lambda t: t.tile_index):
            if nxt not in members or nxt in dist:
                continue
            if not can_enter(nxt, cur):
                continue
            dist[nxt] = dist[cur] + 1
            parent[nxt] = cur
            queue.append(nxt)
    if len(dist) != len(members):
        return None
    children_count: dict[Tile, int] = {t: 0 for t in members}
    for t, p in parent.items():
        children_count[p] = children_count.get(p, 0) + 1
    removed: set[Tile] = set()
    changed = True
    while changed:
        changed = False
        for t in sorted(members, key=lambda t: t.tile_index):
            if t is root or t in removed:
                continue
            if children_count.get(t, 0) == 0 and army_at(t) <= 1:
                removed.add(t)
                p = parent.get(t)
                if p is not None:
                    children_count[p] = children_count.get(p, 0) - 1
                changed = True
    kept = members - removed
    edges: list[tuple[Tile, Tile]] = []
    for t in sorted(kept, key=lambda t: t.tile_index):
        if t is root:
            continue
        p = parent.get(t)
        if p is not None and p in kept:
            edges.append((t, p))
    return tuple(edges)


def _reachable_within(pool: set[Tile], seeds: set[Tile]) -> set[Tile]:
    """Tiles of pool reachable from seeds staying inside pool."""
    seen = set(seeds) & pool
    queue = deque(seen)
    while queue:
        cur = queue.popleft()
        for nxt in cur.movable:
            if nxt in pool and nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _orphan_baseline(
        unused_friendly: set[Tile],
        spine_tiles: set[Tile],
) -> tuple[set[Tile], set[Tile]]:
    """Spine-adjacent seeds and their reachability over the full unused pool.

    Returns (seeds, before_reachable); both empty when no unused friendly tile
    touches either spine (no fake seeds are invented).
    """
    seeds = {t for t in unused_friendly
             if any(adj in spine_tiles for adj in t.movable)}
    if not seeds:
        return set(), set()
    return seeds, _reachable_within(unused_friendly, seeds)


def _orphan_cost(
        unused_friendly: set[Tile],
        allocated: set[Tile],
        seeds: set[Tile],
        before_reachable: set[Tile],
        army_at: typing.Callable[[Tile], int],
) -> int:
    """Army stranded when allocated tiles disconnect part of unused_friendly.

    Compares spine-seeded reachability before and after removing the allocated
    tiles across the FULL unused friendly pool (not just the split window).
    """
    remaining = unused_friendly - allocated
    if not remaining:
        return 0
    after = _reachable_within(remaining, seeds & remaining)
    orphaned = before_reachable - allocated - after
    return sum(max(0, army_at(t) - 1) for t in orphaned)


def _split_rank_key(
        splits: list[FlowExpansionBorderSplit],
        orphan: int,
        overkill_sum: int,
) -> tuple:
    """Global selection rank: coverage, moves, waste, deterministic signature."""
    new_targets: set[Tile] = set()
    for s in splits:
        new_targets.update(s.target)
    total_moves = sum(s.moves for s in splits)
    total_waste = overkill_sum + orphan
    sig = tuple(sorted(_coord_sig(t) for s in splits for t in s.target))
    return (-len(new_targets), total_moves, total_waste, sig)


def find_flow_expansion_border_splits(
    spines: FlowExpansionSpines,
    friendly_tiles: set[Tile], target_tiles: set[Tile],
    island_by_tile: typing.Mapping[Tile, int],
    army_at: typing.Callable[[Tile], int],
    expected_overkill: int,
    can_enter: typing.Callable[[Tile, Tile], bool],
    selection_is_viable: typing.Callable[[list[FlowExpansionBorderSplit]], bool] | None = None,
) -> list[FlowExpansionBorderSplit]:
    """Allocate disjoint local captures under one overkill and orphan budget.

    Considers at most the first two island ids on each spine, subtracts all main
    spine tiles from both sides globally, enumerates (root_friendly,
    first_target) adjacencies across the local unused window, and picks a
    globally compatible set of splits ranked by coverage, moves, waste, and
    coordinates. When selection_is_viable is provided it gates any candidate
    that would beat the incumbent so legality (e.g. main-trunk affordability)
    is checked before a split is committed.
    """
    spine_tiles = set(spines.friendly) | set(spines.target)
    friendly_pool = {t for t in friendly_tiles if t not in spine_tiles}
    friendly_window = _window_island_ids(spines.friendly, island_by_tile)
    target_window = _window_island_ids(spines.target, island_by_tile)
    unused_friendly = {t for t in friendly_pool if island_by_tile.get(t) in friendly_window}
    unused_target = {t for t in target_tiles
                     if t not in spine_tiles and island_by_tile.get(t) in target_window}
    if not unused_friendly or not unused_target:
        return []

    fog_allowance = flow_expansion_fog_allowance(spines.target)
    budget = max(0, expected_overkill) + fog_allowance
    orphan_seeds, orphan_before = _orphan_baseline(friendly_pool, spine_tiles)

    # Per-root candidate splits grouped by root_friendly; all first_target
    # adjacencies of one root share its gather supports.
    root_candidates: list[list[tuple[tuple, FlowExpansionBorderSplit, frozenset[Tile], frozenset[Tile]]]] = []
    tails_cache: dict[Tile, list[tuple[Tile, ...]]] = {}
    for root_f in sorted(unused_friendly, key=lambda t: t.tile_index):
        first_targets = [
            t for t in sorted(unused_target, key=lambda t: t.tile_index)
            if t in root_f.movable and can_enter(root_f, t)
            and not is_undiscovered_predicted_city(t)
        ]
        if not first_targets:
            continue
        # gather supports once per root, bucketed by edge count so each bucket
        # has a consistent tail city-growth cost
        supports_by_len: dict[int, list[tuple[int, tuple[tuple[Tile, Tile], ...], frozenset[Tile]]]] = {}
        for subset in _connected_subsets_containing(root_f, unused_friendly):
            edges = _build_gather_edges(root_f, subset, army_at, can_enter)
            if edges is None:
                continue
            friendly_used = frozenset({root_f} | {s for s, _p in edges})
            supply = sum(max(0, army_at(t) - 1) for t in friendly_used)
            supports_by_len.setdefault(len(edges), []).append((supply, edges, friendly_used))
        for sup_list in supports_by_len.values():
            sup_list.sort(key=lambda x: x[0])
        supplies_by_len = {k: [s for s, _, _ in v] for k, v in supports_by_len.items()}

        cands: dict[tuple, tuple[tuple, FlowExpansionBorderSplit, frozenset[Tile], frozenset[Tile]]] = {}
        for first_t in first_targets:
            if first_t not in tails_cache:
                tails_cache[first_t] = _target_tails(first_t, unused_target, can_enter)
            for tail in tails_cache[first_t]:
                for edge_len, sup_list in supports_by_len.items():
                    cost = _tail_cost(tail, edge_len, army_at)
                    supplies = supplies_by_len[edge_len]
                    lo = bisect_left(supplies, cost)
                    hi = bisect_right(supplies, cost + budget)
                    for supply, edges, friendly_used in sup_list[lo:hi]:
                        extra = supply - cost
                        if not (0 <= extra <= budget):
                            continue
                        split = FlowExpansionBorderSplit(
                            gather_edges=edges,
                            friendly_tiles=friendly_used,
                            target=tail,
                            overkill=extra,
                            root=root_f,
                        )
                        rank = (
                            -len(tail), edge_len, extra,
                            tuple(_coord_sig(t) for t in tail),
                            tuple(sorted(_coord_sig(t) for t in friendly_used)),
                        )
                        key = (friendly_used, tail)
                        prev = cands.get(key)
                        if prev is None or rank < prev[0]:
                            cands[key] = (rank, split, friendly_used, frozenset(tail))
        if cands:
            root_candidates.append(sorted(cands.values(), key=lambda kv: kv[0]))

    if not root_candidates:
        return []

    # Backtracking over roots: include one candidate or skip. Only overkill and
    # tile-conflict pruning happen during search; orphan cost is evaluated on
    # every partial selection because a later split can consume a would-be
    # orphan, and every node is a candidate answer so the state cap cannot hide
    # simple solutions.
    state_count = 0
    best_rank: tuple | None = None
    best_splits: list[FlowExpansionBorderSplit] = []

    def consider(chosen: list[tuple[tuple, FlowExpansionBorderSplit, frozenset[Tile], frozenset[Tile]]]) -> None:
        nonlocal best_rank, best_splits
        splits = [c[1] for c in chosen]
        overkill_sum = sum(s.overkill for s in splits)
        allocated_f = set().union(*(c[2] for c in chosen))
        orphan = _orphan_cost(friendly_pool, allocated_f, orphan_seeds, orphan_before, army_at)
        if overkill_sum + orphan > budget:
            return
        rank = _split_rank_key(splits, orphan, overkill_sum)
        if best_rank is not None and rank >= best_rank:
            return
        if selection_is_viable is not None and not selection_is_viable(splits):
            return
        best_rank = rank
        best_splits = splits

    def recurse(idx: int,
                chosen: list[tuple[tuple, FlowExpansionBorderSplit, frozenset[Tile], frozenset[Tile]]],
                used_f: set[Tile], used_t: set[Tile],
                overkill_sum: int) -> None:
        nonlocal state_count
        if state_count >= _STATE_CAP:
            return
        state_count += 1
        if overkill_sum > budget:
            return
        if chosen:
            consider(chosen)
        if idx == len(root_candidates):
            return
        # include-first ordering finds good solutions early
        for cand in root_candidates[idx]:
            _rank, split, f_used, t_used = cand
            if f_used & used_f or t_used & used_t:
                continue
            recurse(idx + 1, chosen + [cand], used_f | set(f_used), used_t | set(t_used),
                    overkill_sum + split.overkill)
            if state_count >= _STATE_CAP:
                return
        recurse(idx + 1, chosen, used_f, used_t, overkill_sum)

    recurse(0, [], set(), set(), 0)
    return best_splits
