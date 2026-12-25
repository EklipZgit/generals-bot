from __future__ import annotations

import typing

from Models import Move
from Path import MoveListPath


class First25ExpansionPlanOption(MoveListPath):
    """
    A whole first-25/city-expansion reuse plan packaged as one indivisible
    flow-expansion knapsack candidate. The metadata describes the first real
    path segment so the expansion planner can price the classic stale-reuse
    failure: the segment stops with a meaningful amount of launched army still
    unused even though unused cycle moves remain.
    """

    __slots__ = (
        'remaining_cycle_turns',
    )

    def __init__(
            self,
            moves: typing.List[Move | None],
            remaining_cycle_turns: int):
        super().__init__(moves)
        self.remaining_cycle_turns: int = remaining_cycle_turns

    def clone(self) -> First25ExpansionPlanOption:
        clone = First25ExpansionPlanOption(
            self.get_move_list(),
            self.remaining_cycle_turns)
        clone._requiredDelay = self._requiredDelay
        clone._econ_value = self._econ_value
        clone.value = self.value
        return clone
