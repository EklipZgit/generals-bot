"""Gather-side routing for flow-expansion capture schedules.

After the capture optimizer fixes the capture geometry (``route_paths``), the
planned route still needs army delivered from owned but unused friendly tiles
onto the tiles that depart along that geometry.  This module turns that
geometry into a complete executable schedule: gather paths (owned-X donor
chains) woven around the capture moves, ordered so dependencies resolve before
the recipients that need them.

The public entry points are:

* :func:`order_flow_expansion_gathers` - multi-source BFS from every departing
  geometry tile through the remaining owned X, building donor chains,
  classifying them ordinary (early) vs crossing (just before the anchor's
  departure), and emitting a fully segmented :class:`FlowExpansionGatherSchedule`.
* :func:`prune_flow_expansion_gathers` - bottom-up removal of gather segments
  that only exist to feed targets the route can no longer reach, debiting the
  freed army against a leftover-overkill allowance.

Everything here is a pure function over ``Tile``/``Move`` and the two
caller-supplied callables; it performs no game-state mutation and no I/O.
"""

from __future__ import annotations

import heapq
import typing
from collections import deque
from dataclasses import dataclass

from base.client.tile import Tile
from Models import Move


@dataclass(frozen=True, slots=True)
class FlowExpansionGatherSchedule:
    """A complete gather+capture schedule.

    ``paths`` is the segmented executable order: each tuple is one contiguous
    run of moves (a gather chain or a capture segment) and concatenating them
    in order yields ``moves``.  ``paths`` flattens exactly to ``moves``.

    ``gather_indices`` marks which ``paths`` entries are pure gather donor
    chains (vs route/capture geometry) so the pruner only ever removes real
    gathers, never trunk or capture-thread segments.  ``None`` means the
    schedule was built by hand and carries no marking, so every own->own
    segment stays eligible (the historical prune behavior).
    """
    paths: tuple[tuple[Move, ...], ...]
    moves: tuple[Move, ...]
    gather_indices: frozenset[int] | None = None


@dataclass(slots=True)
class _GatherPath:
    """One donor chain before topological ordering.

    ``moves`` run leaf/junction-source toward the anchor (or feeding junction).
    ``anchor`` is the geometry tile this chain ultimately feeds; ``crossing``
    marks chains that must be delayed until just before that anchor departs.
    """
    moves: list[Move]
    anchor: Tile
    crossing: bool
    city_count: int
    army_contribution: int
    head_index: int


def _first_departures(flat: list[Move]) -> dict[Tile, int]:
    """Map each move-source tile to its first flat departure index."""
    first: dict[Tile, int] = {}
    for i, m in enumerate(flat):
        first.setdefault(m.source, i)
    return first


def _inbound_before(flat: list[Move]) -> dict[Tile, int]:
    """Map each move-dest tile to its earliest inbound flat index."""
    first: dict[Tile, int] = {}
    for i, m in enumerate(flat):
        first.setdefault(m.dest, i)
    return first


def _path_city_count(moves: list[Move]) -> int:
    """Count city/general SOURCE tiles in a gather chain (endpoint excluded)."""
    return sum(1 for m in moves if m.source.isCity or m.source.isGeneral)


def _path_army_contribution(
        moves: list[Move],
        army_at: typing.Callable[[Tile], int],
) -> int:
    """Surplus army the chain's unique source tiles contribute."""
    seen: set[Tile] = set()
    total = 0
    for m in moves:
        if m.source in seen:
            continue
        seen.add(m.source)
        total += max(0, army_at(m.source) - 1)
    return total


def _topological_order(
        paths: list[_GatherPath],
) -> list[_GatherPath]:
    """Order gather paths so feeders precede the junction paths they feed.

    A path that ends on tile X must run before the path that departs X (X is a
    junction head).  Among ready paths the heap pops lowest
    (city_count, army_contribution, head_index, sequence) so ordering stays
    deterministic.
    """
    n = len(paths)
    # by_dest[X] = indices of paths whose last move lands on X.
    by_dest: dict[Tile, list[int]] = {}
    for i, p in enumerate(paths):
        if p.moves:
            by_dest.setdefault(p.moves[-1].dest, []).append(i)
    # deps[i] = set of path indices that must precede i.
    deps: list[set[int]] = [set() for _ in range(n)]
    for i, p in enumerate(paths):
        if not p.moves:
            continue
        head_src = p.moves[0].source
        for feeder in by_dest.get(head_src, ()):
            if feeder != i:
                deps[i].add(feeder)
    # Reverse dependency count for Kahn's algorithm.
    remaining = [len(d) for d in deps]
    dependents: list[list[int]] = [[] for _ in range(n)]
    for i, dset in enumerate(deps):
        for d in dset:
            dependents[d].append(i)
    # Kahn's algorithm over a ready heap keyed (city_count, army_contribution,
    # head_index, path_index); path_index is unique so no separate sequence
    # counter is needed and ordering stays deterministic.
    heap: list[tuple[int, int, int, int]] = []
    for i, p in enumerate(paths):
        if remaining[i] == 0:
            heapq.heappush(heap, (p.city_count, p.army_contribution,
                                  p.head_index, i))
    ordered: list[_GatherPath] = []
    done = [False] * n
    while heap:
        _c, _a, _h, i = heapq.heappop(heap)
        if done[i]:
            continue
        done[i] = True
        ordered.append(paths[i])
        for dep in dependents[i]:
            remaining[dep] -= 1
            if remaining[dep] == 0:
                p = paths[dep]
                heapq.heappush(heap, (p.city_count, p.army_contribution,
                                      p.head_index, dep))
    if len(ordered) != n:
        # A donor forest cannot cycle; reaching here means the input was
        # malformed, so fail loudly rather than emit a partially ordered prefix.
        raise AssertionError('gather path dependency cycle detected')
    return ordered


def order_flow_expansion_gathers(
        player: int,
        route_paths: tuple[tuple[Move, ...], ...],
        unused_friendly: set[Tile],
        crossing_friendly: set[Tile],
        army_at: typing.Callable[[Tile], int],
        can_enter: typing.Callable[[Tile, Tile], bool],
) -> FlowExpansionGatherSchedule:
    """Route unused owned army onto the capture geometry's departing tiles.

    ``route_paths`` is the executable capture geometry (each tuple a segment of
    moves, friendly->friendly trunk edges included); it starts at the spine's
    deepest end.  ``unused_friendly`` are owned X tiles off the geometry;
    ``crossing_friendly`` are owned target-side crossing tiles (anchors and
    unused pass-throughs).  Donor chains are built by multi-source BFS from
    every departing geometry tile through the remaining owned X, then woven
    into the schedule: ordinary chains run before launch, crossing chains are
    inserted immediately before their anchor's first departure.
    """
    # Flatten the geometry once; keep per-segment move lists for re-cutting.
    seg_moves: list[list[Move]] = [list(seg) for seg in route_paths]
    flat: list[Move] = [m for seg in seg_moves for m in seg]
    if not flat:
        return FlowExpansionGatherSchedule(paths=(), moves=())

    geometry: set[Tile] = set()
    for m in flat:
        geometry.add(m.source)
        geometry.add(m.dest)
    first_dep = _first_departures(flat)
    inbound = _inbound_before(flat)

    donor_pool = (set(unused_friendly) | set(crossing_friendly)) - geometry

    # Classify each departing geometry tile as an anchor.  Owned tiles are
    # ordinary anchors; tiles in the crossing set or hostile tiles captured
    # before they depart are crossing anchors scheduled just before departure.
    # Crossing is decided purely by the route anchor's role (crossing set
    # membership or captured-before-departure), never by an inherited
    # isGeneral flag on a donor.
    def is_crossing_anchor(t: Tile) -> bool:
        if t in crossing_friendly:
            return True
        if t.player == player:
            return False
        # Hostile tile that is captured (has an inbound move) before it first
        # departs can accept donors only after that capture lands.
        return inbound.get(t, len(flat)) < first_dep.get(t, len(flat))

    anchors: list[Tile] = []
    anchor_crossing: dict[Tile, bool] = {}
    for t, dep_idx in first_dep.items():
        if t.isGeneral and t.player != player:
            # An enemy general can never be captured, so it can never legally
            # depart; it is not a usable anchor.
            continue
        crossing = is_crossing_anchor(t)
        if t.player != player and not crossing:
            # Hostile departing tile never captured en route cannot legally
            # source a move; skip it as an anchor entirely.
            continue
        anchors.append(t)
        anchor_crossing[t] = crossing

    # Multi-source BFS from anchors through donor_pool only.  The heap key is
    # (depth, crossing_flag, leg_order, donor tile_index): shortest distance
    # first, then ordinary (owned, non-crossing) anchors before crossing ones,
    # then the earliest route departure leg, then stable tile_index - identical
    # for the depth-1 seed expansion and every deeper layer.
    parent: dict[Tile, Tile] = {}
    anchor_of: dict[Tile, Tile] = {}
    depth: dict[Tile, int] = {}
    anchor_key: dict[Tile, tuple[int, int]] = {
        a: (1 if anchor_crossing[a] else 0, first_dep[a]) for a in anchors}
    # heap entries: (depth, cross_flag, leg_order, donor tile_index, tile, anchor)
    heap: list[tuple[int, int, int, int, Tile, Tile]] = []
    for a in anchors:
        cross_flag, leg_order = anchor_key[a]
        for nb in a.movable:
            if nb not in donor_pool or nb in parent:
                continue
            # Gather flows donor -> anchor, so legality is checked in the
            # direction of travel: can_enter(donor, anchor-side neighbor).
            if not can_enter(nb, a):
                continue
            parent[nb] = a
            anchor_of[nb] = a
            depth[nb] = 1
            heapq.heappush(heap, (1, cross_flag, leg_order, nb.tile_index, nb, a))
    while heap:
        _d, _cf, _lo, _ti, cur, anc = heapq.heappop(heap)
        # Stale-entry guard: a donor is settled once; parents never change.
        for nb in cur.movable:
            if nb not in donor_pool or nb in parent:
                continue
            # can_enter(src=nb donor, dst=cur toward-anchor neighbor): the move
            # travels nb -> cur, so legality is can_enter(nb, cur).
            if not can_enter(nb, cur):
                continue
            parent[nb] = cur
            anchor_of[nb] = anc
            depth[nb] = depth[cur] + 1
            cross_flag, leg_order = anchor_key[anc]
            heapq.heappush(heap, (depth[nb], cross_flag, leg_order,
                                  nb.tile_index, nb, anc))

    # children map for junction/conduit detection.
    children: dict[Tile, list[Tile]] = {}
    for d, p in parent.items():
        children.setdefault(p, []).append(d)

    # Determine which donors actually emit a move: surplus army, city/general
    # growth, or conduit for an emitting descendant.  Process deepest-first so
    # children resolve before parents.  With no reachable donors `emitting`
    # stays empty and the schedule is just the (re-segmented) route geometry.
    donors_by_depth = sorted(parent.keys(), key=lambda t: -depth[t])
    emitting: set[Tile] = set()
    for d in donors_by_depth:
        base = army_at(d) > 1 or d.isCity or d.isGeneral
        if base or any(c in emitting for c in children.get(d, ())):
            emitting.add(d)

    # emitting_children count for junction detection.
    emit_children: dict[Tile, int] = {
        d: sum(1 for c in children.get(d, ()) if c in emitting)
        for d in emitting}

    # Build gather paths.  Heads are emitting donors that are leaves (no
    # emitting children) or junctions (>=2 emitting children); a non-junction
    # conduit's move continues its child's chain instead of starting a new one.
    paths: list[_GatherPath] = []
    for head in sorted(emitting, key=lambda t: t.tile_index):
        ec = emit_children.get(head, 0)
        if ec == 1:
            # Exactly one emitting child claims this node's onward move.
            continue
        root_anchor = anchor_of.get(head)
        if root_anchor is None:
            continue
        # head is a leaf (ec==0) or junction (ec>=2): start a chain here.  The
        # chain runs toward the anchor but stops at a junction (whose onward
        # move is a separate dependent path) or at the geometry anchor.
        chain: list[Move] = []
        cur = head
        while True:
            p = parent.get(cur)
            if p is None:
                break
            chain.append(Move(cur, p))
            if p in geometry:
                break
            if emit_children.get(p, 0) >= 2 or p not in emitting:
                break
            cur = p
        if not chain:
            continue
        is_crossing = anchor_crossing.get(root_anchor, False)
        paths.append(_GatherPath(
            moves=chain,
            anchor=root_anchor,
            crossing=is_crossing,
            city_count=_path_city_count(chain),
            army_contribution=_path_army_contribution(chain, army_at),
            head_index=head.tile_index))

    # Topologically order within each class so feeders precede recipients.
    ordinary = _topological_order([p for p in paths if not p.crossing])
    crossing = _topological_order([p for p in paths if p.crossing])

    # ---- friendly full prefix -------------------------------------------
    # The leading run of own->own full moves (the trunk feed before the first
    # capture) is re-segmented like ordinary gather segments: cut before a
    # city/general departure when the current run is still noncity (consecutive
    # city sources stay chained to preserve the city count) and at each feeder
    # junction - a departure tile that a gather path delivers army into - so a
    # gather always completes before the tile carrying it departs.  Off-spine
    # ordinary gathers are emitted before this prefix so base donors flow
    # before the general without imposing legacy trunk-first ordering.
    def is_own_full(m: Move) -> bool:
        return (m.source.player == player and m.dest.player == player
                and not m.move_half)

    prefix_len = 0
    for m in flat:
        if is_own_full(m):
            prefix_len += 1
        else:
            break
    prefix_moves = flat[:prefix_len]
    fed_tiles = {p.moves[-1].dest for p in paths if p.moves}

    prefix_segs: list[list[Move]] = []
    cur_seg_moves: list[Move] = []
    cur_has_city = False
    for m in prefix_moves:
        src_city = m.source.isCity or m.source.isGeneral
        if cur_seg_moves and ((src_city and not cur_has_city)
                              or m.source in fed_tiles):
            prefix_segs.append(cur_seg_moves)
            cur_seg_moves = []
            cur_has_city = False
        cur_seg_moves.append(m)
        if src_city:
            cur_has_city = True
    if cur_seg_moves:
        prefix_segs.append(cur_seg_moves)

    # Compose the final segmented schedule, tracking which emitted paths are
    # pure gather donor chains (prunable) vs route/capture geometry (kept).
    #  - ordinary gather paths run before launch (before the prefix).
    #  - the re-segmented friendly prefix follows (route geometry).
    #  - crossing gather paths are grouped per anchor (topological order
    #    preserved - never re-sorted) and inserted immediately before that
    #    anchor's first departure in the remaining route geometry.
    out_paths: list[tuple[Move, ...]] = []
    gather_flags: list[bool] = []

    def emit(seg_moves_tuple: list[Move] | tuple[Move, ...], is_gather: bool) -> None:
        if seg_moves_tuple:
            out_paths.append(tuple(seg_moves_tuple))
            gather_flags.append(is_gather)

    for p in ordinary:
        emit(p.moves, True)

    # Group crossing donors by their route anchor (topological order already
    # preserved inside each group - never re-sorted).  Anchors departing inside
    # the friendly own->own prefix get their donors emitted just before that
    # anchor's departure prefix segment; anchors departing later insert at
    # their flat index in the route walk.  Every anchor came from first_dep so
    # a missing departure index is an invariant violation, not a tail case.
    crossing_by_anchor: dict[Tile, list[_GatherPath]] = {}
    for p in crossing:
        crossing_by_anchor.setdefault(p.anchor, []).append(p)

    prefix_crossing: dict[Tile, list[_GatherPath]] = {}
    anchor_insert_at: dict[int, list[_GatherPath]] = {}
    for anchor, aps in crossing_by_anchor.items():
        idx = first_dep.get(anchor)
        if idx is None:
            raise AssertionError(
                f'crossing anchor ({anchor.x},{anchor.y}) has no route departure')
        if idx < prefix_len:
            prefix_crossing[anchor] = aps
        else:
            anchor_insert_at.setdefault(idx, []).extend(aps)

    # The prefix is already cut before every fed tile, so a crossing-fed
    # anchor's first departure opens a fresh prefix segment; emit that
    # anchor's donors immediately before it (never after it already left).
    for seg in prefix_segs:
        if seg and seg[0].source in prefix_crossing:
            for cp in prefix_crossing.pop(seg[0].source):
                emit(cp.moves, True)
        emit(seg, False)
    if prefix_crossing:
        # Every prefix-departing crossing anchor is a fed tile, so its first
        # departure must open a prefix segment; leftovers mean the fed-tile
        # cut did not fire and donors would be silently dropped.
        raise AssertionError(
            'crossing anchor departure missing from prefix segments: '
            + ','.join(f'({a.x},{a.y})' for a in prefix_crossing))

    global_idx = 0
    cur_route: list[Move] = []

    def flush_route() -> None:
        nonlocal cur_route
        emit(cur_route, False)
        cur_route = []

    for seg in seg_moves:
        for m in seg:
            if global_idx >= prefix_len:
                if global_idx in anchor_insert_at:
                    flush_route()
                    for p in anchor_insert_at[global_idx]:
                        emit(p.moves, True)
                cur_route.append(m)
            global_idx += 1
        # Each original geometry segment is its own executable path: flushing
        # at the segment boundary keeps split/continuation heads distinct
        # instead of merging disconnected tails into one run.
        flush_route()
    flush_route()

    all_paths = tuple(out_paths)
    all_moves = tuple(m for p in all_paths for m in p)
    gather_indices = frozenset(i for i, g in enumerate(gather_flags) if g)
    return FlowExpansionGatherSchedule(
        paths=all_paths, moves=all_moves, gather_indices=gather_indices)


def prune_flow_expansion_gathers(
        schedule: FlowExpansionGatherSchedule,
        player: int,
        missing_army: int,
        allowance: int,
        army_at: typing.Callable[[Tile], int],
        is_affordable: typing.Callable[[tuple[Move, ...]], bool],
) -> FlowExpansionGatherSchedule:
    """Remove gather segments that only feed unreachable planned targets.

    Runs only when at least one originally planned hostile target went
    uncaptured (``missing_army > 0`` gates the caller).  Scans ``paths`` in
    reverse; a segment is eligible when every move is an own->own FULL move
    (no capture, no half) whose source is not reused by a retained earlier
    segment.  Removing a segment pulls its prerequisite feeder closure via a
    by-destination lookup, rejects shared-path references, and debits the
    segment's contributed army against ``allowance`` only when the strict
    ``contribution < remaining_allowance`` holds and a positive projection
    re-check (``is_affordable``) still passes.  Indices are stable: already
    deleted segments are skipped, never renumbered.
    """
    if missing_army <= 0 or allowance <= 0 or not schedule.paths:
        return schedule

    paths = [list(p) for p in schedule.paths]
    n = len(paths)
    deleted = [False] * n

    # Index maps for constant-ish dependency lookups: which segments source
    # or land on each tile, so feeder/reuse checks never rescan all paths.
    src_paths: dict[Tile, set[int]] = {}
    dst_paths: dict[Tile, set[int]] = {}
    for i, p in enumerate(paths):
        for m in p:
            src_paths.setdefault(m.source, set()).add(i)
            dst_paths.setdefault(m.dest, set()).add(i)

    def is_own_full(m: Move) -> bool:
        return (m.source.player == player and m.dest.player == player
                and not m.move_half)

    def segment_sources(idx: int) -> set[Tile]:
        return {m.source for m in paths[idx]}

    def segment_working(idx: int) -> set[Tile]:
        # Every tile the segment touches except its final landing tile:
        # all sources plus every dest except the last move's dest.
        working = {m.source for m in paths[idx]}
        for m in paths[idx][:-1]:
            working.add(m.dest)
        return working

    def closure_contribution(closure: set[int]) -> int:
        # Sum over UNIQUE source tiles across the whole closure.
        srcs: set[Tile] = set()
        for c in closure:
            srcs |= segment_sources(c)
        return sum(max(0, army_at(t) - 1) for t in srcs)

    remaining_allowance = allowance
    # Scan in reverse so bottom (latest) segments are pruned first; skip any
    # index already deleted by a prerequisite closure.
    for i in range(n - 1, -1, -1):
        if deleted[i] or not paths[i]:
            continue
        # Only pure gather donor chains are prunable.  When the schedule
        # carries gather_indices marking (order_flow_expansion_gathers always
        # sets it), route/capture geometry - trunk prefix, capture thread, and
        # detour pass-throughs - is never eligible no matter how cheap its
        # army contribution looks; a hand-built schedule (None) keeps the
        # legacy all-own->own eligibility.
        if schedule.gather_indices is not None and i not in schedule.gather_indices:
            continue
        seg = paths[i]
        if not all(is_own_full(m) for m in seg):
            continue

        # Prerequisite closure: any earlier own->own segment feeding one of
        # this segment's sources must be removed together, recursively.  A
        # feeder is rejected (shared) when a retained path outside the closure
        # still sources one of the feeder's landing tiles.
        closure: set[int] = {i}
        stack = [i]
        reject = False
        while stack and not reject:
            cur = stack.pop()
            for m in paths[cur]:
                for feeder_idx in dst_paths.get(m.source, ()):
                    if feeder_idx >= cur or feeder_idx in closure \
                            or deleted[feeder_idx]:
                        continue
                    feeder_seg = paths[feeder_idx]
                    if not all(is_own_full(mm) for mm in feeder_seg):
                        reject = True
                        break
                    # A prerequisite feeder that is not itself a pure gather
                    # (route/capture geometry) cannot be removed together with
                    # the gather, so the whole candidate stays protected - the
                    # closure must never sweep protected main geometry just
                    # because it happens to be an own->own move.
                    if schedule.gather_indices is not None \
                            and feeder_idx not in schedule.gather_indices:
                        reject = True
                        break
                    fdests = {mm.dest for mm in feeder_seg}
                    for d in fdests:
                        for other in src_paths.get(d, ()):
                            if other == feeder_idx or other in closure \
                                    or deleted[other]:
                                continue
                            reject = True
                            break
                        if reject:
                            break
                    if reject:
                        break
                    closure.add(feeder_idx)
                    stack.append(feeder_idx)
                if reject:
                    break
            if reject:
                break
        if reject:
            continue

        # Working-tile reuse: sources + intermediate dests (everything except
        # the final landing) of every closure member must not be touched by a
        # retained earlier path (scheduled before i) outside the closure.
        for c in closure:
            for t in segment_working(c):
                touchers = src_paths.get(t, set()) | dst_paths.get(t, set())
                for j in touchers:
                    if j == c or j in closure or deleted[j] or j >= i:
                        continue
                    reject = True
                    break
                if reject:
                    break
            if reject:
                break
        if reject:
            continue

        # Strict "less than" contribution vs remaining allowance.
        contrib = closure_contribution(closure)
        if contrib <= 0 or contrib >= remaining_allowance:
            continue
        # Positive projection re-check: the reduced schedule must still be
        # affordable end-to-end before committing the atomic removal.
        cand_segments: list[tuple[Move, ...]] = []
        for j, p in enumerate(paths):
            if deleted[j] or j in closure or not p:
                continue
            cand_segments.append(tuple(p))
        candidate_moves = tuple(m for seg in cand_segments for m in seg)
        if not is_affordable(candidate_moves):
            continue
        # Commit: delete closure atomically and debit the budget.
        for c in closure:
            deleted[c] = True
        remaining_allowance -= contrib

    final_segments = [tuple(p) for j, p in enumerate(paths)
                      if not deleted[j] and p]
    return FlowExpansionGatherSchedule(
        paths=tuple(final_segments),
        moves=tuple(m for seg in final_segments for m in seg))
