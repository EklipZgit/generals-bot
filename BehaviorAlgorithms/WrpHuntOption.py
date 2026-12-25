"""One certified opportunistic WRP route offered to the round knapsack."""

from __future__ import annotations

from Models import Move
from Path import Path


class WrpHuntOption(Path):
    """Reserve this round's concrete hunt moves, retaining the full route for execution."""

    __slots__ = ('route', 'generation', 'truncated_front', 'reveal_army', 'reveal_required', 'reveal_defense',
                 'first_reveal_turns')

    def __init__(self, route: Path, turn_budget: int, generation: int, truncated_front: bool,
                 reveal_army: int, reveal_required: float, reveal_defense: int, econ_value: float,
                 first_reveal_turns: int) -> None:
        super().__init__()
        self.route = route
        self.generation = generation
        self.truncated_front = truncated_front
        self.reveal_army = reveal_army
        self.reveal_required = reveal_required
        self.reveal_defense = reveal_defense
        self.first_reveal_turns = first_reveal_turns
        for tile in route.tileList[:turn_budget + 1]:
            self.add_next(tile)
        # Capture material usually dominates the baseline extreme-plan floor; the floor
        # keeps even a tiny certified hunt competitive with ordinary extreme expansion.
        self.econValue = max(3.0 * self.length, econ_value)

    def clone(self) -> WrpHuntOption:
        """Copy the packed prefix and keep its independent full route."""
        return WrpHuntOption(self.route.clone(), self.length, self.generation, self.truncated_front,
                             self.reveal_army, self.reveal_required, self.reveal_defense, self.econValue,
                             self.first_reveal_turns)


class WrpHuntMove(Move):
    """Carry the winning option to final dispatch without committing its route."""

    __slots__ = ('original_move', 'option')

    def __init__(self, option: WrpHuntOption) -> None:
        move = option.get_first_move()
        assert move is not None
        super().__init__(move.source, move.dest, move.move_half)
        self.original_move = move
        self.option = option
