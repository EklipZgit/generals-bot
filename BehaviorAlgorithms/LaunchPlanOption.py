from __future__ import annotations

import typing

from Interfaces.TilePlanInterface import PathMove, TilePlanInterface
from Models import Move
from Path import Path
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
