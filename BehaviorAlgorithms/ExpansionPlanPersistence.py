from __future__ import annotations

import typing

import logbook

from Interfaces.TilePlanInterface import TilePlanInterface, PathMove
from Models import Move
from Path import MoveListPath
from base.client.tile import Tile
from BehaviorAlgorithms.FlowExpansionCaptureOptimizer import FlowExpansionCapturePlan
from BehaviorAlgorithms.IterativeExpansion import ITERATIVE_EXPANSION_EN_CAP_VAL

if typing.TYPE_CHECKING:
    from base.client.map import MapBase


# Tests/test_Expansion.py::ExpansionTests.test_should_not_expand_then_launch_with_same_army
# Persistence of last-turn grouped-knapsack flow-expansion selections across turns.
#
# The V2 flow expander re-solves the grouped knapsack from scratch every turn, and the
# freshly generated candidate pool often does not even contain last turn's chosen plan
# (flow lines shift with the board), so the bot can abandon a cohesive multi-turn plan
# it already spent moves on — not because the plan got worse, but because it vanished
# from the candidate set. This module serializes the SELECTED solver-materialized flow
# plans (move order, rough-estimate tiles, expected value, length) into the txtmap and
# re-injects them next turn as raw additional knapsack options with values recalculated
# on the current board, so a committed plan can only be dropped on recalculated merit.
#
# Selected split leaf schedules also persist so their dependent follow-up can
# resume as one execution segment. Deliberately NOT persisted (all re-derived
# fresh every turn anyway): ordinary one-move leaf Paths, two-move edge-cap
# combinations, intercepts, city contestation, recapture, quick-kill, FFA options.
#
# Chain-breaking rules (per design):
# - any turn the expansion knapsack does not run clears the store
# - army bonus turns (round boundary) treat the previous turn as None — regen
#   invalidates the army accounting the plan was priced on.


class LeafSplitPlan(MoveListPath):
    """An ordered same-source split: the full follow-up spends the half-send's remainder."""

    __slots__ = ()

    @property
    def flow_paths(self) -> tuple[tuple[Move, ...], ...]:
        """Expose both moves as one dependent segment, with only its first move ready."""
        moves = tuple(self.get_move_list())
        return (moves,) if moves else ()

    def pop_flow_segment_head(self, move_index: int) -> Move | None:
        """Consume the head of the single dependent segment."""
        return self.pop_first_move() if move_index == 0 and self.length > 0 else None

    def clone(self) -> LeafSplitPlan:
        """Clone the ordered schedule and its projected sends."""
        moves = self.get_move_list()
        clone = LeafSplitPlan([Move(m.source, m.dest, m.move_half) for m in moves])
        for copied, original in zip(clone.get_move_list(), moves):
            copied.army_moved = original.army_moved
        clone.value = self.value
        clone.econValue = self.econValue
        clone.requiredDelay = self.requiredDelay
        return clone


class PersistedExpansionPlanOption:
    """Serializable record of one selected flow-expansion plan from a previous turn."""
    __slots__ = ('ordered_moves', 'rough_tiles', 'expected_value', 'length', 'selected_turn',
                 'half_move_indices', 'segment_starts')

    def __init__(
            self,
            ordered_moves: typing.List[typing.Tuple[int, int, int, int]],
            rough_tiles: typing.List[typing.Tuple[int, int]],
            expected_value: float,
            length: int,
            selected_turn: int,
            half_move_indices: frozenset[int] = frozenset(),
            segment_starts: tuple[int, ...] = (),
    ):
        # (sx, sy, dx, dy) quads in execution order — the explicitly pathed moves.
        self.ordered_moves: typing.List[typing.Tuple[int, int, int, int]] = ordered_moves
        # Indices into ordered_moves whose Move was a half-send. Persisted as an
        # optional fourth serialize section so legacy three-section records are
        # unchanged; the capture optimizer emits half fork departures.
        # Tests/test_FlowExpansionCaptureOptimizer.py::
        # FlowExpansionCaptureOptimizerTests.test_half_split_survives_txtmap_round_trip
        self.half_move_indices: frozenset[int] = half_move_indices
        # Flat indices into ordered_moves where each executable segment begins,
        # derived from the plan's flow_paths cumulative lengths.  Empty for
        # legacy/unsegmented plans; when present it is the fifth serialize
        # section (the fourth stays the half-move indices, empty when the plan
        # has segments but no halves) so three/four-section records parse
        # unchanged.  segment_starts[0] is always 0 and the values are sorted,
        # unique, and all < len(ordered_moves).
        self.segment_starts: tuple[int, ...] = segment_starts
        # (x, y) tiles the plan's value includes but which were not explicitly pathed
        # (flow-estimated downstream captures).
        self.rough_tiles: typing.List[typing.Tuple[int, int]] = rough_tiles
        self.expected_value: float = expected_value
        self.length: int = length
        self.selected_turn: int = selected_turn

    def __str__(self) -> str:
        return (f'PersistedPlan({self.expected_value:.1f}e/{self.length}t sel@{self.selected_turn} '
                f'moves={len(self.ordered_moves)} rough={len(self.rough_tiles)})')

    def __repr__(self) -> str:
        return str(self)


def extract_persisted_option(plan: TilePlanInterface, turn: int) -> PersistedExpansionPlanOption | None:
    """
    Extract the serializable record from a freshly selected solver-materialized flow plan.
    Works at the TilePlanInterface level: explicit moves come from get_move_list(), and
    rough-estimate tiles are tileSet members no explicit move touches.
    """
    ordered_moves: typing.List[typing.Tuple[int, int, int, int]] = []
    touched_indexes: typing.Set[int] = set()
    half_indices: typing.Set[int] = set()
    for move in plan.get_move_list():
        if move is None:
            # wait/delay turns inside the plan are not moves; the revaluation re-walks
            # the board next turn and re-times everything anyway.
            continue
        if move.move_half:
            half_indices.add(len(ordered_moves))
        ordered_moves.append((move.source.x, move.source.y, move.dest.x, move.dest.y))
        touched_indexes.add(move.source.tile_index)
        touched_indexes.add(move.dest.tile_index)
    if len(ordered_moves) == 0:
        return None
    # Derive executable-segment boundaries from the plan's flow_paths cumulative
    # lengths so a segmented gather+capture schedule survives the txtmap round
    # trip.  Emit whenever flow_paths is a true exact segmentation - even a
    # single explicit run - because a lone segment still carries the non-head
    # invalidation semantics and the curPath reload needs the real boundaries;
    # only a plan with no flow_paths at all stays unsegmented.  total==len
    # guarantees the segments contiguously and exactly partition the flat move
    # list (no gaps or overlaps).
    segment_starts: tuple[int, ...] = ()
    flow_paths = plan.flow_paths
    if flow_paths:
        starts: list[int] = []
        cursor = 0
        total = 0
        for seg in flow_paths:
            if not seg:
                continue
            starts.append(cursor)
            cursor += len(seg)
            total += len(seg)
        if len(starts) >= 1 and total == len(ordered_moves):
            segment_starts = tuple(starts)
    rough_tiles: typing.List[typing.Tuple[int, int]] = []
    for tile in plan.tileSet:
        if tile.tile_index not in touched_indexes:
            rough_tiles.append((tile.x, tile.y))
    return PersistedExpansionPlanOption(
        ordered_moves, rough_tiles, plan.econValue, plan.length, turn,
        frozenset(half_indices), segment_starts)


# --- txtmap serialization ---
# Format: PersistedExpOpts=<selectedTurn>|<record>|<record>...
# record = <expectedValue>,<length>:<sx,sy,dx,dy comma-flattened quads>:<x,y comma-flattened rough tiles>[:<sorted half-move indices>]
# The optional fourth section appears only when the plan contains half sends;
# three-section records written before half-move persistence parse unchanged.

def serialize_persisted_options(options: typing.List[PersistedExpansionPlanOption]) -> str:
    if len(options) == 0:
        return ''
    records: typing.List[str] = []
    for opt in options:
        moves_flat = ','.join(str(v) for quad in opt.ordered_moves for v in quad)
        rough_flat = ','.join(str(v) for xy in opt.rough_tiles for v in xy)
        record = f'{opt.expected_value:.3f},{opt.length}:{moves_flat}:{rough_flat}'
        if opt.segment_starts:
            # Segmented plans always emit the half section (empty when the plan
            # has segments but no halves) so segment_starts is unambiguously the
            # fifth field and legacy three/four-section records stay exact.
            halves = ','.join(str(i) for i in sorted(opt.half_move_indices))
            starts = ','.join(str(i) for i in opt.segment_starts)
            record += f':{halves}:{starts}'
        elif opt.half_move_indices:
            record += ':' + ','.join(str(i) for i in sorted(opt.half_move_indices))
        records.append(record)
    return f'{options[0].selected_turn}|' + '|'.join(records)


def deserialize_persisted_options(raw: str) -> typing.List[PersistedExpansionPlanOption]:
    if len(raw) == 0:
        return []
    parts = raw.split('|')
    if len(parts) < 2:
        return []
    try:
        selected_turn = int(parts[0])
    except ValueError:
        return []
    options: typing.List[PersistedExpansionPlanOption] = []
    for record in parts[1:]:
        sections = record.split(':')
        if len(sections) not in (3, 4, 5):
            continue
        header = sections[0].split(',')
        if len(header) != 2:
            continue
        try:
            expected_value = float(header[0])
            length = int(header[1])
            move_vals = [int(v) for v in sections[1].split(',')] if len(sections[1]) > 0 else []
            rough_vals = [int(v) for v in sections[2].split(',')] if len(sections[2]) > 0 else []
        except ValueError:
            continue
        if len(move_vals) % 4 != 0 or len(rough_vals) % 2 != 0:
            continue
        ordered_moves = [(move_vals[i], move_vals[i + 1], move_vals[i + 2], move_vals[i + 3])
                         for i in range(0, len(move_vals), 4)]
        rough_tiles = [(rough_vals[i], rough_vals[i + 1]) for i in range(0, len(rough_vals), 2)]
        half_indices: frozenset[int] = frozenset()
        segment_starts: tuple[int, ...] = ()
        if len(sections) >= 4:
            # The fourth section is always half-move indices.  A four-section
            # record (legacy halves-only) must carry a nonempty list; a
            # five-section record may leave it empty when the plan is segmented
            # but has no halves.
            if len(sections) == 4 and len(sections[3]) == 0:
                continue
            if len(sections[3]) > 0:
                try:
                    half_list = [int(v) for v in sections[3].split(',')]
                except ValueError:
                    continue
                if any(i < 0 or i >= len(ordered_moves) for i in half_list):
                    continue
                half_indices = frozenset(half_list)
            if len(sections) == 5:
                # Fifth section: executable-segment start indices into
                # ordered_moves.  Must be nonempty, sorted, unique, begin at 0,
                # and every index must address a real move quad.
                if len(sections[4]) == 0:
                    continue
                try:
                    start_list = [int(v) for v in sections[4].split(',')]
                except ValueError:
                    continue
                if (not start_list or start_list[0] != 0
                        or start_list != sorted(start_list)
                        or len(set(start_list)) != len(start_list)
                        or any(s < 0 or s >= len(ordered_moves) for s in start_list)):
                    continue
                segment_starts = tuple(start_list)
        options.append(PersistedExpansionPlanOption(
            ordered_moves, rough_tiles, expected_value, length, selected_turn,
            half_indices, segment_starts))
    return options


class ReinjectedPlanOption(TilePlanInterface):
    """
    TilePlanInterface wrapper around a revalued persisted plan, fed back into the
    grouped knapsack as a raw additional option. Moves reference live map tiles of the
    current turn. This is a simple linear path plan — the original tree structure is
    collapsed to its execution order, which is what the consistency guarantee needs.

    ``paths`` carries the executable segmentation (gather chains, capture
    segments, split/continuation legs) so a persisted segmented schedule keeps
    its independent segment heads across the txtmap round trip; it must flatten
    exactly to ``moves``.  When omitted the whole move list is one segment.
    """
    __slots__ = ('_moves', '_rough_tiles', '_econ_value', '_length', '_tile_list', '_tile_set',
                 '_paths', '_segmented', '_required_delay')

    def __init__(
            self,
            moves: typing.List[Move],
            rough_tiles: typing.List[Tile],
            econ_value: float,
            length: int,
            paths: tuple[tuple[Move, ...], ...] | None = None,
            required_delay: int = 0,
    ):
        self._moves: typing.List[Move] = moves
        self._rough_tiles: typing.List[Tile] = rough_tiles
        self._econ_value: float = econ_value
        self._length: int = length
        self._required_delay: int = required_delay
        # _paths always mirrors _moves as executable segments so head pops stay
        # consistent; _segmented records whether the plan carried an explicit
        # multi-run schedule.  flow_paths reports () for unsegmented plans so
        # consumers keep the legacy single-run code path unchanged.
        self._segmented: bool = paths is not None
        if paths is None:
            self._paths: tuple[tuple[Move, ...], ...] = (
                (tuple(moves),) if moves else ())
        else:
            self._paths = tuple(tuple(seg) for seg in paths if seg)
        tile_list: typing.List[Tile] = []
        seen: typing.Set[int] = set()
        for move in moves:
            if move.source.tile_index not in seen:
                seen.add(move.source.tile_index)
                tile_list.append(move.source)
            if move.dest.tile_index not in seen:
                seen.add(move.dest.tile_index)
                tile_list.append(move.dest)
        tile_set = set(tile_list)
        for tile in rough_tiles:
            if tile.tile_index not in seen:
                tile_set.add(tile)
                tile_list.append(tile)
        self._tile_list: typing.List[Tile] = tile_list
        self._tile_set: typing.Set[Tile] = tile_set

    def _sync_flat_moves(self) -> None:
        """Rebuild the flat move list and tile footprint from _paths.

        Keeps the flatten(_paths) == _moves invariant and the cached
        tileList/tileSet footprint consistent after a segment-head pop, matching
        the footprint contract pop_first_move documents.
        """
        self._moves = [m for seg in self._paths for m in seg]
        tile_list: typing.List[Tile] = []
        seen: typing.Set[int] = set()
        for move in self._moves:
            if move.source.tile_index not in seen:
                seen.add(move.source.tile_index)
                tile_list.append(move.source)
            if move.dest.tile_index not in seen:
                seen.add(move.dest.tile_index)
                tile_list.append(move.dest)
        tile_set = set(tile_list)
        for tile in self._rough_tiles:
            if tile.tile_index not in seen:
                tile_set.add(tile)
                tile_list.append(tile)
        self._tile_list = tile_list
        self._tile_set = tile_set

    @property
    def flow_paths(self) -> tuple[tuple[Move, ...], ...]:
        """Executable segmentation in submission order (see TilePlanInterface).

        Returns () for plans persisted without an explicit multi-run schedule
        so callers keep treating them as one contiguous run.
        """
        return self._paths if self._segmented else ()

    @property
    def length(self) -> int:
        return self._length

    @property
    def econValue(self) -> float:
        return self._econ_value

    @property
    def tileSet(self) -> typing.Set[Tile]:
        return set(self._tile_set)

    def __iter__(self) -> typing.Iterable[PathMove]:
        # Half sends and non-contiguous (multi-branch) schedules cannot be
        # represented as one linked chain without losing move_half flags or
        # inventing adjacency, so emit one PathMove pair per move exactly like
        # GatherCapturePlan does. Connected all-full plans keep the compact
        # chained form.
        # Tests/test_FlowExpansionCaptureOptimizer.py::
        # FlowExpansionCaptureOptimizerTests.test_half_split_survives_txtmap_round_trip
        needs_pairs = any(m.move_half for m in self._moves) or any(
            self._moves[i].dest.tile_index != self._moves[i + 1].source.tile_index
            for i in range(len(self._moves) - 1))
        if needs_pairs:
            return iter(PathMove(m.source, PathMove(m.dest, None, None, False), None, m.move_half)
                        for m in self._moves)
        prev: PathMove | None = None
        chain: typing.List[PathMove] = []
        for move in self._moves:
            node = PathMove(move.dest, None, prev)
            if prev is not None:
                prev.next = node
            chain.append(node)
            prev = node
        if len(self._moves) > 0:
            head = PathMove(self._moves[0].source, chain[0] if chain else None, None)
            if chain:
                chain[0].prev = head
            return iter([head] + chain)
        return iter([])

    @property
    def tiles(self) -> typing.Iterable[Tile]:
        return list(self._tile_list)

    @property
    def tileList(self) -> typing.List[Tile]:
        return list(self._tile_list)

    @property
    def requiredDelay(self) -> int:
        return self._required_delay

    def get_first_move(self) -> Move | None:
        if len(self._moves) == 0:
            return None
        return self._moves[0]

    def pop_flow_segment_head(self, move_index: int) -> Move | None:
        """Pop the head of the segment whose head sits at flat ``move_index``.

        ``move_index`` is the flat index into the executable move order that
        ``classify_last_move`` returns for a matched segment head.  Only that
        segment's head is consumed; every other segment and its order is
        preserved.  Returns the popped Move, or None when no segment head sits
        at ``move_index``.
        """
        offset = 0
        for si, seg in enumerate(self._paths):
            if not seg:
                continue
            if offset == move_index:
                head = seg[0]
                remaining = seg[1:]
                new_paths = list(self._paths)
                if remaining:
                    new_paths[si] = tuple(remaining)
                else:
                    new_paths.pop(si)
                self._paths = tuple(new_paths)
                self._length = max(0, self._length - 1)
                self._sync_flat_moves()
                return head
            offset += len(seg)
        return None

    def pop_first_move(self) -> Move | None:
        """Should update the length, value, and tileset."""
        if len(self._moves) == 0:
            return None
        # The first executable move is always the first non-empty segment's
        # head, so delegate to the segment-head pop to keep _paths in sync.
        return self.pop_flow_segment_head(0)

    def clone(self) -> ReinjectedPlanOption:
        return ReinjectedPlanOption(
            list(self._moves), list(self._rough_tiles), self._econ_value,
            self._length, self._paths, self._required_delay)

    def get_move_list(self) -> typing.List[Move | None]:
        return list(self._moves)

    def __str__(self) -> str:
        return (f'ReinjectedPlan({self._econ_value:.1f}e/{self._length}t '
                f'moves={len(self._moves)} rough={len(self._rough_tiles)} '
                f'first={self._moves[0].source.x},{self._moves[0].source.y}->{self._moves[0].dest.x},{self._moves[0].dest.y}' if len(self._moves) > 0
                else f'ReinjectedPlan(empty {self._econ_value:.1f}e/{self._length}t)')

    def __repr__(self) -> str:
        return str(self)


def is_leaf_split_schedule(plan: TilePlanInterface) -> bool:
    """Identify a fresh or re-injected two-capture leaf split with one ready head."""
    if plan.length != 2 or not isinstance(plan, (LeafSplitPlan, ReinjectedPlanOption)):
        return False
    paths = plan.flow_paths
    if len(paths) != 1 or len(paths[0]) != 2:
        return False
    head, followup = paths[0]
    return (head.move_half and not followup.move_half
            and head.source == followup.source and head.dest != followup.dest)


def classify_last_move(
        segments: tuple[tuple[Move, ...], ...],
        last_move: Move | None,
) -> tuple[int | None, bool]:
    """Classify the actually-submitted move against a segmented plan's heads.

    ``segments`` are the plan's remaining executable runs in submission order
    (each inner tuple one contiguous path).  Returns ``(match_index, invalid)``
    where ``match_index`` is the FLAT index (into the concatenated segment
    moves) of the segment head ``last_move`` consumed, or None, and
    ``invalid`` reports the plan can no longer be trusted and must be dropped.

    Semantics, in precedence order:
    - ``last_move`` departing FROM any non-head tile of a segment - an interior
      move source or a segment's terminal destination - invalidates the plan
      even when it also matches another segment's head.  This is what stops an
      out-of-order move from silently skipping the dependency that was supposed
      to feed that tile (e.g. a split root whose onward move is still pending).
      A repeated departure at this same segment's head source is not non-head
      merely because it shares that source, but it must still exactly match the
      head's coords AND half flag to advance; any other spend invalidates below.
    - Otherwise an exact head match (source+dest coords and half flag) consumes
      that head and returns its flat index; all other segments are preserved.
    - A move spending army from a head tile with a DIFFERENT dest or half
      invalidates: the branch can no longer be trusted.
    - A move touching none of the plan's head sources or non-head tiles is
      unrelated and leaves the option alone for normal revaluation.
    """
    if last_move is None:
        return None, False
    last_src = last_move.source.tile_index

    non_head_sources: set[int] = set()
    terminal_dests: set[int] = set()
    for seg in segments:
        if not seg:
            continue
        # Tests/test_Expansion.py::ExpansionTests.test_should_split_to_make_proper_use_of_leafmoves:
        # the second departure shares this segment's head source but is not
        # independently executable. Below, only the exact head move can advance it.
        head_source = seg[0].source.tile_index
        non_head_sources.update(m.source.tile_index for m in seg[1:] if m.source.tile_index != head_source)
        terminal_dests.add(seg[-1].dest.tile_index)
    if last_src in non_head_sources or last_src in terminal_dests:
        return None, True

    flat_index = 0
    for seg in segments:
        if seg:
            head = seg[0]
            if (last_move.source.x == head.source.x
                    and last_move.source.y == head.source.y
                    and last_move.dest.x == head.dest.x
                    and last_move.dest.y == head.dest.y
                    and last_move.move_half == head.move_half):
                return flat_index, False
        flat_index += len(seg)

    for seg in segments:
        if seg and seg[0].source.tile_index == last_src:
            return None, True
    return None, False


def advance_and_prune_cached_flow_options(
        expansion_options: typing.List[TilePlanInterface],
        changed_tiles: typing.Set[Tile],
        last_move: Move | None,
        map: MapBase | None = None,
        player_index: int | None = None,
        bonus_matrix=None,
        en_cap_val: float = ITERATIVE_EXPANSION_EN_CAP_VAL,
        army_override_matrix=None,
) -> None:
    """
    Advance/invalidate the previous turn's runtime flow-expansion option cache before
    any current-turn consumer can reuse it.

    A cached option is stale when any tile in its footprint had a gameplay delta since
    the cache was built. The one exception is the option whose first move is exactly the
    move we actually EXECUTED last turn (``last_move`` must come from
    EklipZBot.get_last_executed_move - the client map's delta-validated inference,
    which is None for dropped/cancelled submissions, never the raw submitted-move
    history): the source/destination delta is the expected result of executing that
    move, so the option advances by popping that hop instead of being discarded.
    Options sharing those tiles but not starting with that move are still discarded.
    Passive city/army increments do not appear in changed_tiles; only ownership
    changes and unexplained interaction deltas do.

    Segmented flow plans (FlowExpansionCapturePlan / segmented ReinjectedPlanOption /
    LeafSplitPlan) carry independent executable segment heads, so ``last_move`` is classified against
    every segment head - not just the first move - via ``classify_last_move``.  A match
    consumes only that segment's head (``pop_flow_segment_head``) and exempts just the
    matched source/destination from invalidation; an out-of-order move from a non-head
    tile, or a different-dest/half spend from a head, drops the plan regardless of the
    GameDelta.  When ``map``/``player_index`` are supplied the surviving (possibly
    advanced) plan is re-extracted and revalued on the live board through
    ``advance_and_revalue_options`` and replaced by the resulting ReinjectedPlanOption
    so cached flow plans stay competitively priced; ``last_move`` is not re-applied
    there because the segment head was already consumed, which would double-advance.
    """
    if len(expansion_options) == 0:
        return

    survivors: typing.List[TilePlanInterface] = []
    for option in expansion_options:
        # Segmented flow plans expose their executable segmentation; duck-typed
        # cache mocks that are not real flow plans keep the legacy first-move path.
        flow_paths: tuple[tuple[Move, ...], ...] = ()
        if isinstance(option, (FlowExpansionCapturePlan, ReinjectedPlanOption, LeafSplitPlan)):
            flow_paths = option.flow_paths
        if flow_paths:
            match_index, invalid = classify_last_move(flow_paths, last_move)
            if invalid:
                logbook.info(
                    f'EXP_FLOW_CACHE_PRUNE segmented-invalid last_move={last_move} '
                    f'optionType={type(option).__name__}')
                continue
            matched_move: Move | None = None
            expectedDeltaTiles: typing.Set[Tile] = set()
            if match_index is not None:
                flat_moves = [m for seg in flow_paths for m in seg]
                if 0 <= match_index < len(flat_moves):
                    matched_move = flat_moves[match_index]
                    expectedDeltaTiles.add(matched_move.source)
                    expectedDeltaTiles.add(matched_move.dest)

            invalidatedTiles = [
                tile for tile in option.tileSet
                if tile in changed_tiles and tile not in expectedDeltaTiles]
            if len(invalidatedTiles) > 0:
                invalidStr = ','.join(f'{tile.x},{tile.y}' for tile in invalidatedTiles[:4])
                logbook.info(
                    f'EXP_FLOW_CACHE_PRUNE tile-update: match={match_index} invalidTiles={invalidStr} optionType={type(option).__name__}')
                continue

            # last_move is delta-validated upstream (get_last_executed_move returns
            # None for dropped/cancelled submissions), so an exact segment-head match
            # is itself proof that head executed - no changed_tiles evidence is required
            # to consume it.  changed_tiles still guards unrelated footprint deltas above.
            if match_index is not None:
                popped = option.pop_flow_segment_head(match_index)
                if popped is None or option.length <= 0 or option.get_first_move() is None:
                    logbook.info(
                        f'EXP_FLOW_CACHE_PRUNE exhausted after segmented move {last_move}: optionType={type(option).__name__}')
                    continue
                logbook.info(
                    f'EXP_FLOW_CACHE_ADVANCE segmented popped={popped} next={option.get_first_move()} len={option.length} optionType={type(option).__name__}')

            if map is not None and player_index is not None:
                persisted = extract_persisted_option(option, map.turn)
                if persisted is None:
                    continue
                revalued = advance_and_revalue_options(
                    map, [persisted], None, player_index, bonus_matrix, en_cap_val,
                    army_override_matrix=army_override_matrix)
                if len(revalued) == 0:
                    logbook.info(
                        f'EXP_FLOW_CACHE_PRUNE revalue-dropped optionType={type(option).__name__}')
                    continue
                survivors.append(revalued[0])
            else:
                survivors.append(option)
            continue

        firstMove = option.get_first_move()
        firstMoveMatchesLast = (
            firstMove is not None
            and last_move is not None
            and firstMove.source.x == last_move.source.x
            and firstMove.source.y == last_move.source.y
            and firstMove.dest.x == last_move.dest.x
            and firstMove.dest.y == last_move.dest.y
            and firstMove.move_half == last_move.move_half)
        expectedDeltaTiles: typing.Set[Tile] = set()
        if firstMoveMatchesLast:
            expectedDeltaTiles.add(firstMove.source)
            expectedDeltaTiles.add(firstMove.dest)

        invalidatedTiles = [
            tile for tile in option.tileSet
            if tile in changed_tiles and tile not in expectedDeltaTiles]
        if len(invalidatedTiles) > 0:
            invalidStr = ','.join(f'{tile.x},{tile.y}' for tile in invalidatedTiles[:4])
            logbook.info(
                f'EXP_FLOW_CACHE_PRUNE tile-update: first={firstMove} invalidTiles={invalidStr} optionType={type(option).__name__}')
            continue

        # Tests/test_Expansion.py::ExpansionTests.test_should_continue_flow_expansion_plan_after_first_move
        # Only consume the first hop when the board actually shows the move's effect.
        # Executed moves always produce a source/dest interaction delta (army leaves the
        # source); a dropped move produces none, and the plan must then survive unpopped
        # rather than silently skipping its first hop.
        moveEvidenceOnBoard = (
            firstMoveMatchesLast
            and (firstMove.source in changed_tiles or firstMove.dest in changed_tiles))
        if moveEvidenceOnBoard:
            popped = option.pop_first_move()
            if popped is None or option.length <= 0 or option.get_first_move() is None:
                logbook.info(
                    f'EXP_FLOW_CACHE_PRUNE exhausted after expected first move {last_move}: optionType={type(option).__name__}')
                continue
            nextMove = option.get_first_move()
            logbook.info(
                f'EXP_FLOW_CACHE_ADVANCE popped={popped} next={nextMove} len={option.length} optionType={type(option).__name__}')

        survivors.append(option)

    expansion_options[:] = survivors


def advance_and_revalue_options(
        map: MapBase,
        persisted: typing.List[PersistedExpansionPlanOption],
        last_move: Move | None,
        player_index: int,
        bonus_matrix,
        en_cap_val: float,
        prune_below_value_per_turn: float = 1.0,
        army_override_matrix=None,
) -> typing.List[ReinjectedPlanOption]:
    """
    Advance each persisted plan by the move actually played last turn (when it was the
    plan's first move), recompute plan value against the current board, hard-prune
    plans whose recalculated value per turn falls below prune_below_value_per_turn or
    whose chain is broken, and return the survivors as knapsack-ready options.

    Revaluation model: walk the ordered moves with virtual army state. A link breaks
    (truncating the plan and everything downstream of it, including rough tiles) when
    the source is no longer ours, the source cannot move army, or a hostile dest can
    no longer be captured by the army arriving. Capture values use the same constants
    as leaf expansion paths plus the expansion bonus matrix; tiles we already own
    contribute nothing.
    """
    if len(persisted) == 0:
        return []
    result: typing.List[ReinjectedPlanOption] = []
    for opt in persisted:
        ordered = list(opt.ordered_moves)
        half_flags = set(opt.half_move_indices)
        n_moves = len(ordered)
        segmented = bool(opt.segment_starts)

        # remaining_idx holds ORIGINAL ordered_moves indices still scheduled,
        # in execution order.  For segmented plans the indices are grouped by
        # executable segment so an out-of-order segment-head move can be popped
        # without disturbing the other segments; for legacy plans it is the
        # plain prefix after the optional first-hop advance.
        seg_ord_of: dict[int, int] = {}
        if segmented:
            bounds = list(opt.segment_starts) + [n_moves]
            segs_idx: list[list[int]] = [
                list(range(bounds[i], bounds[i + 1]))
                for i in range(len(bounds) - 1)
                if bounds[i] < bounds[i + 1]]
            # Classify the actually-submitted move against the segment heads.
            # Building the Move tuples needs live tiles; if any quad cannot be
            # resolved we skip advancement and let revaluation truncate instead.
            seg_moves: list[tuple[Move, ...]] = []
            classify_ok = True
            for seg in segs_idx:
                moves_for_seg: list[Move] = []
                for idx in seg:
                    sx, sy, dx, dy = ordered[idx]
                    src = map.At(sx, sy)
                    dst = map.At(dx, dy)
                    if src is None or dst is None:
                        classify_ok = False
                        break
                    moves_for_seg.append(Move(src, dst, idx in half_flags))
                if not classify_ok:
                    break
                seg_moves.append(tuple(moves_for_seg))
            if classify_ok and seg_moves:
                match_flat, invalid = classify_last_move(tuple(seg_moves), last_move)
                if invalid:
                    logbook.info(
                        f'EXP_PLAN_PERSIST_INVALID segmented last_move={last_move} '
                        f'sel@{opt.selected_turn}')
                    continue
                if match_flat is not None:
                    for seg in segs_idx:
                        if match_flat in seg:
                            seg.remove(match_flat)
                            break
                    segs_idx = [s for s in segs_idx if s]
            for si, seg in enumerate(segs_idx):
                for idx in seg:
                    seg_ord_of[idx] = si
            remaining_idx = [i for seg in segs_idx for i in seg]
        else:
            # Advance only when the executed move matches this plan's first quad
            # AND its half flag - a same-coords move with the opposite half-ness
            # is a different move and must not consume the plan's first step.
            remaining_idx = list(range(n_moves))
            if (last_move is not None and n_moves > 0
                    and ordered[0][0] == last_move.source.x
                    and ordered[0][1] == last_move.source.y
                    and ordered[0][2] == last_move.dest.x
                    and ordered[0][3] == last_move.dest.y
                    and (0 in half_flags) == last_move.move_half):
                remaining_idx = remaining_idx[1:]
            for idx in remaining_idx:
                seg_ord_of[idx] = 0
        if len(remaining_idx) == 0:
            continue

        rough_tail_turns = max(0, opt.length - len(opt.ordered_moves))

        virtual_army: typing.Dict[int, int] = {}
        # Tiles captured so far in this walk count as owned for subsequent links — the live
        # tile objects still show enemy ownership, and without this every chain died at its
        # first capture (WALK-TRACE evidence: 'cap 15,11->14,11' then 'break ownership' on the
        # very next link departing 14,11), collapsing 40e+ plans to the first capture only.
        virtual_owned: typing.Set[int] = set()
        # Segmented plans project per-tile army growth lazily (city/general every
        # even turn, non-desert round bonus every 50) exactly like
        # FlowExpansionCaptureOptimizer._validate_schedule so a delayed departure
        # from an own city/general is priced on its grown army and a defended
        # enemy city is priced on its grown garrison.  growth_last tracks the last
        # applied growth boundary per tile; the unsegmented legacy walk is left
        # byte-for-byte unchanged (no growth/adjacency/swamp projection).
        growth_last: typing.Dict[int, int] = {}
        surviving_moves: typing.List[Move] = []
        surviving_seg_ords: typing.List[int] = []
        value = 0.0
        truncated = False
        for idx in remaining_idx:
            sx, sy, dx, dy = ordered[idx]
            src = map.At(sx, sy)
            dst = map.At(dx, dy)
            if src is None or dst is None:
                truncated = True
                break
            if segmented:
                # Strict parity with _validate_schedule: swamp and non-adjacent
                # dests are illegal, and both endpoints lazily grow through the
                # move's absolute turn (map.turn + step + 1) before armies read.
                if src.isSwamp or dst.isSwamp or dst.isMountain or dst not in src.movable:
                    truncated = True
                    break
                step_turn = map.turn + len(surviving_moves) + 1
                for tile in (src, dst):
                    ti = tile.tile_index
                    last = growth_last.get(ti, map.turn)
                    # Projected owner: a tile captured earlier this walk counts
                    # as ours; otherwise the live owner decides growth eligibility
                    # (neutral -1 never grows, enemy/friendly/teammate do).
                    owner = player_index if ti in virtual_owned else tile.player
                    if owner >= 0:
                        cur = virtual_army.get(ti, tile.army)
                        add = 0
                        city_ticks = max(0, (step_turn - 1) // 2 - last // 2)
                        if city_ticks and (tile.isCity or tile.isGeneral):
                            add += city_ticks
                        round_ticks = max(0, (step_turn - 1) // 50 - last // 50)
                        if round_ticks and not tile.isDesert:
                            add += round_ticks
                        if add:
                            virtual_army[ti] = cur + add
                    growth_last[ti] = step_turn - 1
            if src.player != player_index and src.tile_index not in virtual_owned:
                truncated = True
                break
            half = idx in half_flags
            src_army = virtual_army.get(src.tile_index, src.army)
            # Half sends move army // 2 and leave the ceil remainder; full
            # sends move army - 1 and leave exactly 1.
            movable = src_army // 2 if half else src_army - 1
            if movable <= 0:
                truncated = True
                break
            src_residual = src_army - movable
            dst_army = virtual_army.get(dst.tile_index, dst.army)
            if dst.player == player_index or dst.tile_index in virtual_owned:
                virtual_army[src.tile_index] = src_residual
                virtual_army[dst.tile_index] = dst_army + movable
                revalued = Move(src, dst, half)
                revalued.army_moved = movable
                surviving_moves.append(revalued)
                surviving_seg_ords.append(seg_ord_of[idx])
                continue
            if army_override_matrix is not None:
                # Fog army risk override: never lowers known army, only raises the
                # assumed garrison when the override estimates a larger defense.
                dst_army = max(dst_army, army_override_matrix.raw[dst.tile_index])
            if dst.isMountain or dst.isGeneral or movable <= dst_army:
                # cannot capture (or capture-blocked) — the chain and everything
                # downstream of this link is dead on the current board
                truncated = True
                break
            capture_val = en_cap_val if dst.player != -1 else 1.0
            capture_val += bonus_matrix.raw[dst.tile_index] if bonus_matrix is not None else 0.0
            value += capture_val
            virtual_army[src.tile_index] = src_residual
            virtual_army[dst.tile_index] = movable - dst_army
            virtual_owned.add(dst.tile_index)
            revalued = Move(src, dst, half)
            revalued.army_moved = movable
            surviving_moves.append(revalued)
            surviving_seg_ords.append(seg_ord_of[idx])

        if len(surviving_moves) == 0:
            continue

        rough_tiles_alive: typing.List[Tile] = []
        if not truncated:
            # the explicit chain fully survives — downstream rough-estimate tiles are
            # still reachable; they contribute value only while still hostile.
            for (rx, ry) in opt.rough_tiles:
                tile = map.At(rx, ry)
                if tile is None or tile.isMountain:
                    continue
                if tile.player == player_index or tile.tile_index in virtual_owned:
                    continue
                rough_val = en_cap_val if tile.player != -1 else 1.0
                rough_val += bonus_matrix.raw[tile.tile_index] if bonus_matrix is not None else 0.0
                value += rough_val
                rough_tiles_alive.append(tile)
            length = len(surviving_moves) + rough_tail_turns
        else:
            length = len(surviving_moves)

        if length <= 0:
            continue
        value_per_turn = value / max(length, 1)
        if value_per_turn < prune_below_value_per_turn:
            logbook.info(
                f'EXP_PLAN_PERSIST_PRUNE below-vt: {value:.2f}e/{length}t ({value_per_turn:.2f}vt) '
                f'was {opt.expected_value:.2f}e/{opt.length}t sel@{opt.selected_turn}')
            continue
        out_paths: tuple[tuple[Move, ...], ...] | None = None
        if segmented:
            # Group the surviving prefix back into its executable segments so
            # independent segment heads survive the round trip.  Surviving
            # moves are an in-order prefix, so segment ordinals are
            # non-decreasing and each segment contributes one contiguous run.
            grouped: list[tuple[Move, ...]] = []
            cur: list[Move] = []
            last_ord = -1
            for mv, ord_i in zip(surviving_moves, surviving_seg_ords):
                if ord_i != last_ord:
                    if cur:
                        grouped.append(tuple(cur))
                        cur = []
                    last_ord = ord_i
                cur.append(mv)
            if cur:
                grouped.append(tuple(cur))
            out_paths = tuple(grouped)
        result.append(ReinjectedPlanOption(
            surviving_moves, rough_tiles_alive, value, length, out_paths))
    return result


def restore_segmented_option(
        map: MapBase,
        record: PersistedExpansionPlanOption,
        required_delay: int = 0,
) -> ReinjectedPlanOption | None:
    """
    Rebuild a segmented plan option from its persisted record WITHOUT revaluation.

    Used to resume a committed curPath: the record already carries the exact move
    quads, half flags, segment boundaries, expected value and length decided when the
    plan was selected, so the restored option reproduces those moves verbatim rather
    than re-pricing them against the board (that is advance_and_revalue_options' job
    for the candidate pool).  Returns None when any quad cannot be resolved to live
    tiles or the segment boundaries do not partition the move list, so a malformed
    record degrades to "no restored path" instead of a corrupt plan.  No legacy Path
    nodes or fabricated rough captures are created - only the serialized moves and
    real resolved tiles.
    """
    ordered = list(record.ordered_moves)
    half_flags = set(record.half_move_indices)
    n_moves = len(ordered)
    if n_moves == 0:
        return None

    def _tile_at(x: int, y: int) -> Tile | None:
        # map.At indexes the grid directly and raises on out-of-bounds coords, so
        # guard the serialized quads/rough tiles before resolving them.
        if not (0 <= x < map.cols and 0 <= y < map.rows):
            return None
        return map.At(x, y)

    resolved: list[Move] = []
    for idx, (sx, sy, dx, dy) in enumerate(ordered):
        src = _tile_at(sx, sy)
        dst = _tile_at(dx, dy)
        if src is None or dst is None:
            return None
        resolved.append(Move(src, dst, idx in half_flags))
    starts = record.segment_starts
    paths: tuple[tuple[Move, ...], ...] | None = None
    if starts:
        bounds = list(starts) + [n_moves]
        segs: list[tuple[Move, ...]] = []
        ok = True
        for i in range(len(bounds) - 1):
            lo, hi = bounds[i], bounds[i + 1]
            if not (0 <= lo < hi <= n_moves):
                ok = False
                break
            segs.append(tuple(resolved[lo:hi]))
        if not ok or sum(len(s) for s in segs) != n_moves:
            return None
        paths = tuple(segs)
    rough_tiles: list[Tile] = []
    for (rx, ry) in record.rough_tiles:
        tile = _tile_at(rx, ry)
        if tile is not None and not tile.isMountain:
            rough_tiles.append(tile)
    return ReinjectedPlanOption(
        resolved, rough_tiles, record.expected_value, record.length,
        paths, required_delay)
