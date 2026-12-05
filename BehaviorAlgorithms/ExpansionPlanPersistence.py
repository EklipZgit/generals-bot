from __future__ import annotations

import typing

import logbook

from Interfaces.TilePlanInterface import TilePlanInterface, PathMove
from Models import Move
from base.client.tile import Tile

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
# Deliberately NOT persisted (all re-derived fresh every turn anyway):
# leaf-move Paths, two-move edge-cap combinations, intercepts, city contestation,
# recapture, quick-kill, FFA options.
#
# Chain-breaking rules (per design):
# - any turn the expansion knapsack does not run clears the store
# - army bonus turns (round boundary) treat the previous turn as None — regen
#   invalidates the army accounting the plan was priced on.


class PersistedExpansionPlanOption:
    """Serializable record of one selected flow-expansion plan from a previous turn."""
    __slots__ = ('ordered_moves', 'rough_tiles', 'expected_value', 'length', 'selected_turn')

    def __init__(
            self,
            ordered_moves: typing.List[typing.Tuple[int, int, int, int]],
            rough_tiles: typing.List[typing.Tuple[int, int]],
            expected_value: float,
            length: int,
            selected_turn: int,
    ):
        # (sx, sy, dx, dy) quads in execution order — the explicitly pathed moves.
        self.ordered_moves: typing.List[typing.Tuple[int, int, int, int]] = ordered_moves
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
    for move in plan.get_move_list():
        if move is None:
            # wait/delay turns inside the plan are not moves; the revaluation re-walks
            # the board next turn and re-times everything anyway.
            continue
        ordered_moves.append((move.source.x, move.source.y, move.dest.x, move.dest.y))
        touched_indexes.add(move.source.tile_index)
        touched_indexes.add(move.dest.tile_index)
    if len(ordered_moves) == 0:
        return None
    rough_tiles: typing.List[typing.Tuple[int, int]] = []
    for tile in plan.tileSet:
        if tile.tile_index not in touched_indexes:
            rough_tiles.append((tile.x, tile.y))
    return PersistedExpansionPlanOption(ordered_moves, rough_tiles, plan.econValue, plan.length, turn)


# --- txtmap serialization ---
# Format: PersistedExpOpts=<selectedTurn>|<record>|<record>...
# record = <expectedValue>,<length>:<sx,sy,dx,dy comma-flattened quads>:<x,y comma-flattened rough tiles>
# Empty move/rough sections are allowed (empty string).

def serialize_persisted_options(options: typing.List[PersistedExpansionPlanOption]) -> str:
    if len(options) == 0:
        return ''
    records: typing.List[str] = []
    for opt in options:
        moves_flat = ','.join(str(v) for quad in opt.ordered_moves for v in quad)
        rough_flat = ','.join(str(v) for xy in opt.rough_tiles for v in xy)
        records.append(f'{opt.expected_value:.3f},{opt.length}:{moves_flat}:{rough_flat}')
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
        if len(sections) != 3:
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
        options.append(PersistedExpansionPlanOption(ordered_moves, rough_tiles, expected_value, length, selected_turn))
    return options


class ReinjectedPlanOption(TilePlanInterface):
    """
    TilePlanInterface wrapper around a revalued persisted plan, fed back into the
    grouped knapsack as a raw additional option. Moves reference live map tiles of the
    current turn. This is a simple linear path plan — the original tree structure is
    collapsed to its execution order, which is what the consistency guarantee needs.
    """
    __slots__ = ('_moves', '_rough_tiles', '_econ_value', '_length', '_tile_list', '_tile_set')

    def __init__(
            self,
            moves: typing.List[Move],
            rough_tiles: typing.List[Tile],
            econ_value: float,
            length: int,
    ):
        self._moves: typing.List[Move] = moves
        self._rough_tiles: typing.List[Tile] = rough_tiles
        self._econ_value: float = econ_value
        self._length: int = length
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
        return 0

    def get_first_move(self) -> Move | None:
        if len(self._moves) == 0:
            return None
        return self._moves[0]

    def pop_first_move(self) -> Move | None:
        """Should update the length, value, and tileset."""
        if len(self._moves) == 0:
            return None
        move = self._moves.pop(0)
        self._length = max(0, self._length - 1)
        return move

    def clone(self) -> ReinjectedPlanOption:
        return ReinjectedPlanOption(list(self._moves), list(self._rough_tiles), self._econ_value, self._length)

    def get_move_list(self) -> typing.List[Move | None]:
        return list(self._moves)

    def __str__(self) -> str:
        return (f'ReinjectedPlan({self._econ_value:.1f}e/{self._length}t '
                f'moves={len(self._moves)} rough={len(self._rough_tiles)} '
                f'first={self._moves[0].source.x},{self._moves[0].source.y}->{self._moves[0].dest.x},{self._moves[0].dest.y}' if len(self._moves) > 0
                else f'ReinjectedPlan(empty {self._econ_value:.1f}e/{self._length}t)')

    def __repr__(self) -> str:
        return str(self)

def advance_and_revalue_options(
        map: MapBase,
        persisted: typing.List[PersistedExpansionPlanOption],
        last_move: Move | None,
        player_index: int,
        bonus_matrix,
        en_cap_val: float,
        prune_below_value_per_turn: float = 1.0,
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
        quads = list(opt.ordered_moves)
        # advance: subtract last turn's executed move when it was this plan's first move
        if (last_move is not None and len(quads) > 0
                and quads[0][0] == last_move.source.x and quads[0][1] == last_move.source.y
                and quads[0][2] == last_move.dest.x and quads[0][3] == last_move.dest.y):
            quads.pop(0)
        if len(quads) == 0:
            continue

        rough_tail_turns = max(0, opt.length - len(opt.ordered_moves))

        virtual_army: typing.Dict[int, int] = {}
        # Tiles captured so far in this walk count as owned for subsequent links — the live
        # tile objects still show enemy ownership, and without this every chain died at its
        # first capture (WALK-TRACE evidence: 'cap 15,11->14,11' then 'break ownership' on the
        # very next link departing 14,11), collapsing 40e+ plans to the first capture only.
        virtual_owned: typing.Set[int] = set()
        surviving_moves: typing.List[Move] = []
        value = 0.0
        truncated = False
        for (sx, sy, dx, dy) in quads:
            src = map.At(sx, sy)
            dst = map.At(dx, dy)
            if src is None or dst is None:
                truncated = True
                break
            if src.player != player_index and src.tile_index not in virtual_owned:
                truncated = True
                break
            src_army = virtual_army.get(src.tile_index, src.army)
            movable = src_army - 1
            if movable <= 0:
                truncated = True
                break
            dst_army = virtual_army.get(dst.tile_index, dst.army)
            if dst.player == player_index or dst.tile_index in virtual_owned:
                virtual_army[src.tile_index] = 1
                virtual_army[dst.tile_index] = dst_army + movable
                surviving_moves.append(Move(src, dst))
                continue
            if dst.isMountain or dst.isGeneral or movable <= dst_army:
                # cannot capture (or capture-blocked) — the chain and everything
                # downstream of this link is dead on the current board
                truncated = True
                break
            capture_val = en_cap_val if dst.player != -1 else 1.0
            capture_val += bonus_matrix.raw[dst.tile_index]
            value += capture_val
            virtual_army[src.tile_index] = 1
            virtual_army[dst.tile_index] = movable - dst_army
            virtual_owned.add(dst.tile_index)
            surviving_moves.append(Move(src, dst))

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
                rough_val += bonus_matrix.raw[tile.tile_index]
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
        result.append(ReinjectedPlanOption(surviving_moves, rough_tiles_alive, value, length))
    return result
