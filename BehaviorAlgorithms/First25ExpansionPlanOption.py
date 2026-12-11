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
        'first_segment_length',
        'first_segment_remaining_army',
        'remaining_cycle_turns',
        'inefficiency_penalty',
    )

    def __init__(
            self,
            moves: typing.List[Move | None],
            first_segment_length: int,
            first_segment_remaining_army: int,
            remaining_cycle_turns: int,
            inefficiency_penalty: float):
        super().__init__(moves)
        self.first_segment_length: int = first_segment_length
        self.first_segment_remaining_army: int = first_segment_remaining_army
        self.remaining_cycle_turns: int = remaining_cycle_turns
        self.inefficiency_penalty: float = inefficiency_penalty

    @property
    def is_inefficient_reuse(self) -> bool:
        return (self.first_segment_remaining_army >= 4
                and self.first_segment_length < self.remaining_cycle_turns)

    def clone(self) -> First25ExpansionPlanOption:
        clone = First25ExpansionPlanOption(
            self.get_move_list(),
            self.first_segment_length,
            self.first_segment_remaining_army,
            self.remaining_cycle_turns,
            self.inefficiency_penalty)
        clone._requiredDelay = self._requiredDelay
        clone._econ_value = self._econ_value
        clone.value = self.value
        return clone
