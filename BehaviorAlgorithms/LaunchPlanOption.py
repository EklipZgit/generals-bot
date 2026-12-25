from __future__ import annotations

import typing
from collections import Counter
from dataclasses import dataclass

from BehaviorAlgorithms.ExpansionPlanPersistence import ReinjectedPlanOption
from Interfaces.TilePlanInterface import PathMove, TilePlanInterface
from Models import Move
from Path import MoveListPath, Path
from base.client.tile import Tile


class LaunchPlanOption(TilePlanInterface):
    """A concrete general-origin launch route plus budgeted follow-up captures and an
    earliest start turn.

    The wrapped `path` is always the real launch route (general -> ... -> target); the
    projected `followup_captures` only inflate `length`/`econValue` so FlowExpansion's
    external-option machinery values "launch now, then keep eating enemy tiles" as one
    knapsack candidate. They are never materialized as concrete hops - `get_move_list`
    and `__iter__` expose only the real path, and `pop_first_move` decays the estimate
    proportionally without inventing follow-up moves.

    `launch_turn` is a scheduling gate (earliest cycle turn the launch may execute), not
    a turn cost: `requiredDelay` stays 0 so pre-launch turns remain available to
    compatible plans. All N variants of one route share the identical concrete
    tileSet, so FlowExpansion's external tile mutex already makes them mutually
    exclusive.
    """
    __slots__ = ('path', 'followup_captures', 'launch_turn', '_econ_value')

    def __init__(self, path: Path, followup_captures: int, launch_turn: int, econ_value: float) -> None:
        """
        @param path: the concrete launch route; start must be the general tile.
        @param followup_captures: number of extrapolated enemy captures after the route ends.
        @param launch_turn: earliest absolute map turn this option may execute.
        @param econ_value: total projected econ value (route capture econ + follow-ups + city bonus).
        """
        self.path: Path = path
        self.followup_captures: int = followup_captures
        self.launch_turn: int = launch_turn
        self._econ_value: float = econ_value

    @property
    def length(self) -> int:
        """Concrete route length plus projected follow-up capture count."""
        return self.path.length + self.followup_captures

    @property
    def econValue(self) -> float:
        """Projected econ value of the full launch (route + follow-ups + city bonus)."""
        return self._econ_value

    @econValue.setter
    def econValue(self, val: float) -> None:
        self._econ_value = val

    @property
    def requiredDelay(self) -> int:
        """Timing is a scheduling gate, not a turn cost - always 0."""
        return 0

    @property
    def tileSet(self) -> typing.Set[Tile]:
        return self.path.tileSet

    @property
    def tileList(self) -> typing.List[Tile]:
        return self.path.tileList

    @property
    def tiles(self) -> typing.Iterable[Tile]:
        return self.path.tiles

    def __iter__(self) -> typing.Iterable[PathMove]:
        return iter(self.path)

    def get_first_move(self) -> Move | None:
        return self.path.get_first_move()

    def get_move_list(self) -> typing.List[Move]:
        return self.path.get_move_list()

    def pop_first_move(self) -> Move | None:
        """Pops the first concrete hop of the launch route and decays the projected
        econ estimate proportionally. Follow-up capture projections are never converted
        into invented path hops."""
        if self.path.get_first_move() is None:
            return None
        self._econ_value -= self._econ_value / max(1, self.length)
        return self.path.pop_first_move()

    def clone(self) -> LaunchPlanOption:
        return LaunchPlanOption(self.path.clone(), self.followup_captures, self.launch_turn, self.econValue)

    def __str__(self) -> str:
        return f'Launch({self.econValue:.2f}v/{self.length}t, +{self.followup_captures} projected, start@{self.launch_turn}: {self.path})'


@dataclass(slots=True, frozen=True)
class FogLaunchContact:
    """One forecast enemy arrival and the march needed to meet it."""
    turn: int
    enemy_army: int
    player: int
    march_moves: int  # Zero for staging without a march.


@dataclass(frozen=True, slots=True)
class FogLaunchDeadline:
    """End of the pre-contact capture budget once a launch gather starts."""
    player: int
    cutoff: int


class FogInterceptLaunchOption(LaunchPlanOption):
    """A ready-to-start gather and march with budgeted post-contact captures."""
    __slots__ = ('contact', 'projected_captures', 'capture_cutoff')

    # UnitTests/test_LaunchPlanOption.py::LaunchPlanOptionUnitTests.test_fog_contact_prices_blocked_damage_and_survivors_separately:
    # Post-contact captures are a knapsack deadline cost, never concrete moves.
    def __init__(self, moves: list[Move], turn: int, econ_value: float,
                 contact: FogLaunchContact, friendly_army: int, projected_captures: tuple[Tile, ...] = (),
                 capture_cutoff: int | None = None) -> None:
        path = MoveListPath(moves)
        path.value = friendly_army
        super().__init__(path, len(projected_captures), turn, econ_value)
        self.contact: FogLaunchContact = contact
        self.projected_captures: tuple[Tile, ...] = projected_captures
        self.capture_cutoff = min(contact.turn - 1, capture_cutoff) if capture_cutoff is not None else contact.turn - 1

    @property
    def is_staging(self) -> bool:
        """Whether this is the fallback gather rather than a funded march."""
        return self.contact.march_moves == 0

    @property
    def gather_turns(self) -> int:
        """Moves before the column departs, including all staging moves if unfunded."""
        return max(0, self.path.length - self.contact.march_moves)

    def initial_gather_branch(self, player: int) -> tuple[Move, ...]:
        """Follow the first friendly gather leaf to its next junction or supply hub."""
        gather_moves = self.get_move_list()[:self.gather_turns]
        if not gather_moves:
            return ()
        incoming = Counter(move.dest for move in gather_moves)
        source = gather_moves[0].source
        branch: list[Move] = []
        for move in gather_moves:
            if move.source != source:
                continue
            if move.move_half or move.source.player != player or move.dest.player != player:
                break
            branch.append(move)
            source = move.dest
            if incoming[source] > 1 or source.isCity or source.isGeneral:
                break
        return tuple(branch)

    @property
    def tileSet(self) -> set[Tile]:
        """Concrete tiles plus projected captures, so competitors cannot reprice either."""
        return self.path.tileSet.union(self.projected_captures)

    def clone(self) -> FogInterceptLaunchOption:
        """Copy the concrete schedule without dropping the fog contact forecast."""
        return FogInterceptLaunchOption(self.get_move_list(), self.launch_turn, self.econValue,
                                        self.contact, int(self.path.value), self.projected_captures, self.capture_cutoff)


class CommittedGatherBranch(ReinjectedPlanOption):
    """A single dependent branch, ending before the rest of the gather or launch."""
    __slots__ = ()

    def __init__(self, moves: tuple[Move, ...]) -> None:
        super().__init__(list(moves), [], 0.0, len(moves), paths=(moves,))

    def clone(self) -> CommittedGatherBranch:
        return CommittedGatherBranch(self.flow_paths[0] if self.flow_paths else ())


class CommittedFogLaunch(ReinjectedPlanOption):
    """One dependent segment so only acknowledged moves advance the launch."""
    __slots__ = ('contact',)

    def __init__(self, moves: list[Move], econ_value: float, contact: FogLaunchContact) -> None:
        super().__init__(moves, [], econ_value, len(moves), paths=(tuple(moves),))
        self.contact: FogLaunchContact = contact

    def clone(self) -> CommittedFogLaunch:
        """Preserve the forecast when cloning the ordered remainder."""
        return CommittedFogLaunch([move for move in self.get_move_list() if move is not None],
                                  self.econValue, self.contact)
