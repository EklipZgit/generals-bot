from __future__ import annotations

import enum
import itertools
import typing
from contextlib import nullcontext
from dataclasses import dataclass

from ortools.linear_solver import pywraplp
from ortools.sat.python.cp_model import CpModel

import KnapsackUtils
import logbook
from Algorithms.FastDisjointSet import FastDisjointSet
from PerformanceTimer import PerformanceTimer
from base.client.tile import Tile
from ortools.sat.python import cp_model

from Gather.CpSatParameterConfigs import CpSatConfig


@dataclass(slots=True)
class GroupedKnapsackIterationSummary:
    iteration: int
    max_value: int
    chosen_indices: list[int]
    chosen_weight: int
    conflicts: list[tuple[int, int]]


@dataclass(slots=True)
class GroupedKnapsackInput:
    turn_budget: int
    groups: list[int]
    weights: list[int]
    values: list[int]
    econ_values: list[float]
    friendly_island_sets: list[list[int]]
    target_island_sets: list[list[int]]
    item_tile_sets: list[list[int]]
    is_external_item: dict[int, bool]
    max_iterations: int = 32


@dataclass(slots=True)
class GroupedKnapsackPreGroupItem:
    border_pair: tuple[int, int] | None
    external_group_id: int | None
    is_external: bool
    weight: int
    value: int
    econ_value: float
    friendly_island_set: list[int]
    target_island_set: list[int]
    item_tile_set: list[int]


@dataclass(slots=True)
class GroupedKnapsackPreGroupInput:
    turn_budget: int
    items: list[GroupedKnapsackPreGroupItem]
    max_iterations: int = 32


@dataclass(slots=True)
class GroupedKnapsackResult:
    max_value: int
    chosen_indices: list[int]
    chosen_weight: int
    blacklist: list[int]
    iteration_summaries: list[GroupedKnapsackIterationSummary]
    groups: list[int] | None = None


@dataclass(slots=True)
class GroupedKnapsackPrunedGrouping:
    active_indices: list[int]
    groups_by_index: dict[int, int]
    maybe_options: list[GroupedKnapsackMaybeOption]


@dataclass(slots=True)
class GroupedKnapsackMaybeOption:
    option_index: int
    would_merge_groups: tuple[int, ...]


@dataclass(slots=True)
class GroupedKnapsackGroupState:
    root_id: int
    option_indices: list[int]
    tile_ids: set[int]
    frontier: list[tuple[int, float, int]]
    frontier_by_input_group: dict[int, list[tuple[int, float, int]]]
    max_econ_value: float
    max_turns: int


CORE_SINK_MEETING_CYCLE_TURNS: tuple[int, ...] = (20, 24, 28, 32, 36)

CORE_SINK_END_OF_ROUND_SPRINT_CYCLE_TURN: int = 42
"""Last 8 turns of a 50-turn cycle: the end-of-round sprint, exempt from the mid-round fog sink."""


def snap_to_core_meeting_turn(current_cycle_turn: int, arrival_turns_from_now: int) -> int | None:
    """Snap an option's arrival cycle turn onto the fixed (20, 24, 28, 32, 36) grid.
    Returns None when the departure or arrival lands in the end-of-round sprint
    (cycle turn >= 42): those pushes must breach and cap enemy tiles before the
    turn-50 army bonus rather than be held back by the mid-round fog sink.
    Otherwise returns the earliest grid point >= max(current_cycle_turn, current_cycle_turn + arrival_turns_from_now),
    clamped to 36. Pinned to absolute cycle turns so a plan keeps the same meeting bucket across turns."""
    arrival_cycle_turn = current_cycle_turn + max(0, arrival_turns_from_now)
    if current_cycle_turn >= CORE_SINK_END_OF_ROUND_SPRINT_CYCLE_TURN or arrival_cycle_turn >= CORE_SINK_END_OF_ROUND_SPRINT_CYCLE_TURN:
        return None
    if current_cycle_turn >= CORE_SINK_MEETING_CYCLE_TURNS[-1]:
        return current_cycle_turn
    for meeting_turn in CORE_SINK_MEETING_CYCLE_TURNS:
        if meeting_turn >= arrival_cycle_turn and meeting_turn >= current_cycle_turn:
            return meeting_turn
    return CORE_SINK_MEETING_CYCLE_TURNS[-1]


@dataclass(slots=True, frozen=True)
class EnemyCoreSinkConfig:
    """Expected fog army by meeting bucket for the collective core econ adjustment."""
    sink_by_meeting_turn: dict[int, int]


class TilePlanOptionProtocol(typing.Protocol):
    length: int
    """The weight of this item in the knapsack."""

    tileSet: typing.AbstractSet[Tile]
    """Set of all used tiles that are used by this option."""

    econValue: float
    """Converted to integer at value_multiple and used as the value to maximize."""

    army_source_key: int | None
    """Identity of the friendly army pool this option primarily draws from (for
    example the dominant contributed gather island id). Options sharing a key are
    alternatives for the same army and can serve as each other's shortest-plan
    baseline for freed-turn pricing. None means the option has no comparable
    source and pays no price."""

    army_spent: float
    """How much of the keyed army pool this option deploys. A shorter alternative
    only qualifies as the baseline if it spends nearly as much (within
    FREED_TURN_LEFT_OVER_ARMY_TOLERANCE), so a cheap option that leaves the bulk
    of the pool unused cannot excuse a long plan that actually deploys the army."""

    enemy_captures: int
    """How many of this option's turns capture enemy tiles. Enemy-capture turns
    are never excess/wasted turns for freed-turn pricing, so they are subtracted
    from plan length before comparing against the shortest same-source baseline."""


@dataclass(slots=True)
class GenericTilePlanOption:
    item: typing.Any
    """The original item that the solver result returns."""

    length: int
    """The weight of this item in the knapsack."""

    tileSet: typing.AbstractSet[Tile]
    """Set of all used tiles that are used by this option."""

    econValue: float
    """Converted to integer at value_multiple and used as the value to maximize."""

    army_source_key: int | None = None
    """See TilePlanOptionProtocol.army_source_key."""

    army_spent: float = 0.0
    """See TilePlanOptionProtocol.army_spent."""

    enemy_captures: int = 0
    """See TilePlanOptionProtocol.enemy_captures. Enemy-capture turns are never
    excess/wasted turns for freed-turn pricing."""

    attacks_enemy_core: bool = False
    """Whether this option attacks enemy-side core play area (core sink candidate)."""

    core_surplus_army: int = 0
    """Surplus army this option contributes toward the collective core sink."""

    core_meeting_turn: int = 0
    """Fixed meeting cycle-turn bucket this option's core arrival snaps to."""

    mutex_group: int | None = None
    """Optional mutually exclusive variant group for the exact pre-knapsack."""

    core_followup_tiles: frozenset[Tile] = frozenset()
    """Cheap, reachable captures beyond this option's priced core route."""

    core_unlocated_captures: int = 0
    """Already-priced follow-ups without a concrete capture footprint."""


@dataclass(slots=True)
class TilePlanOptionConflictConstraints:
    tile_to_option_indices: dict[int, list[int]]
    mutually_exclusive_option_indices_by_tile: list[list[int]]


@dataclass(slots=True)
class TilePlanOptionKnapsackResult:
    max_value: int
    chosen_indices: list[int]
    chosen_weight: int
    chosen_items: list[typing.Any]
    solver_status: int


class PlanSolver(enum.Enum):
    MkcpPlusGreedyConflictResolution = enum.auto()
    CpSat = enum.auto()
    MpCbc = enum.auto()
    MpScip = enum.auto()


def build_tile_plan_option_conflict_constraints(
        options: list[TilePlanOptionProtocol]
) -> TilePlanOptionConflictConstraints:
    """
    Build the tile ownership constraints for exact tile-plan option knapsack solving.

    Each returned mutually-exclusive group represents all option indices that use one tile;
    a solver should constrain the sum of that group's selected booleans to be at most one.
    """
    tile_to_option_indices: dict[int, list[int]] = {}
    option_indices_by_group: dict[int, list[int]] = {}
    for option_index, option in enumerate(options):
        if isinstance(option, GenericTilePlanOption) and option.mutex_group is not None:
            option_indices_by_group.setdefault(option.mutex_group, []).append(option_index)
        for tile in option.tileSet:
            optionIndexes = tile_to_option_indices.get(tile.tile_index, None)
            if not optionIndexes:
                optionIndexes = []
                tile_to_option_indices[tile.tile_index] = optionIndexes
            optionIndexes.append(option_index)

    mutually_exclusive_option_indices_by_tile = [
        option_indices
        for option_indices in tile_to_option_indices.values()
        if len(option_indices) > 1
    ]
    mutually_exclusive_option_indices_by_tile.extend(
        indices for indices in option_indices_by_group.values() if len(indices) > 1)
    return TilePlanOptionConflictConstraints(
        tile_to_option_indices=tile_to_option_indices,
        mutually_exclusive_option_indices_by_tile=mutually_exclusive_option_indices_by_tile)


def solve_tile_plan_options(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        solver: PlanSolver,
        value_multiple: int = 10000,
        perf_timer: PerformanceTimer | None = None,
        cp_sat_config: CpSatConfig | None = None,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
) -> TilePlanOptionKnapsackResult:
    """
    Dispatch protocol-based tile-plan option solving to a selected backend.

    Args:
        cp_sat_config: Optional CpSatConfig for CP-SAT solver parameters.
        freed_turn_price: econ units charged per turn of plan length (0 = pure econ objective).
        pricing_baselines: metadata-only rejected options that still count as
            freed-turn pricing baselines (never solver candidates themselves).
        required_option_indices: optional tactical alternatives; exactly one must be selected.
    """
    if solver == PlanSolver.CpSat:
        return solve_tile_plan_options_with_cp_sat(options, turn_budget, value_multiple, perf_timer, cp_sat_config, freed_turn_price, pricing_baselines, required_option_indices=required_option_indices, enemy_core_sink=enemy_core_sink)
    if solver == PlanSolver.MpCbc:
        return solve_tile_plan_options_with_mp_cbc(options, turn_budget, value_multiple, perf_timer, freed_turn_price, pricing_baselines, required_option_indices=required_option_indices, enemy_core_sink=enemy_core_sink)
    if solver == PlanSolver.MpScip:
        return solve_tile_plan_options_with_mp_scip(options, turn_budget, value_multiple, perf_timer, freed_turn_price, pricing_baselines, required_option_indices=required_option_indices, enemy_core_sink=enemy_core_sink)
    if solver == PlanSolver.MkcpPlusGreedyConflictResolution:
        raise NotImplementedError('PlanSolver.MkcpPlusGreedyConflictResolution will be wired after grouped MKCP input is abstracted.')
    raise ValueError(f'Unsupported plan solver {solver!r}')


def solve_tile_plan_options_with_cp_sat(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        value_multiple: int = 10000,
        perf_timer: PerformanceTimer | None = None,
        cp_sat_config: CpSatConfig | None = None,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
) -> TilePlanOptionKnapsackResult:
    """
    Solve an exact 0/1 knapsack with tile-conflict constraints using OR-Tools CP-SAT.

    Args:
        cp_sat_config: Optional CpSatConfig with solver parameters. If None, uses default settings.

    Returns the original option items when options are GenericTilePlanOption instances;
    otherwise returns the option objects themselves.
    """
    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event('build_tile_plan_option_conflict_constraints')
        constraints = build_tile_plan_option_conflict_constraints(options)
    finally:
        if evt is not None:
            evt.__exit__()

    values = _get_tile_plan_option_integer_values(options, value_multiple)
    objective_values = _get_tile_plan_option_objective_values(options, value_multiple, freed_turn_price, pricing_baselines)

    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event('_solve_tile_plan_option_arrays_with_cp_sat')
        core_options = _get_core_sink_options(options, enemy_core_sink)
        chosen_indices, objective_value, solver_status = _solve_tile_plan_option_arrays_with_cp_sat(
            turn_budget=turn_budget,
            weights=[option.length for option in options],
            values=objective_values,
            mutually_exclusive_option_indices_by_tile=constraints.mutually_exclusive_option_indices_by_tile,
            cp_sat_config=cp_sat_config,
            perf_timer=perf_timer,
            required_option_indices=required_option_indices,
            enemy_core_sink=enemy_core_sink,
            core_options=core_options,
            tile_to_option_indices=constraints.tile_to_option_indices,
            value_multiple=value_multiple,
        )
    finally:
        if evt is not None:
            evt.__exit__()

    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event('_build_tile_plan_option_result')
        # max_value reports the rounded-econ sum of the chosen plan, not the
        # length-tiebroken objective coefficients the solver optimized over.
        max_value = objective_value + sum(values[i] - objective_values[i] for i in chosen_indices)
        return _build_tile_plan_option_result(options, values, chosen_indices, max_value, solver_status)
    finally:
        if evt is not None:
            evt.__exit__()


def solve_tile_plan_options_with_existing_knapsack_solver(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        value_multiple: int = 10000,
        freed_turn_price: float = 0.0,
) -> TilePlanOptionKnapsackResult:
    """
    Solve the protocol-based tile-plan option knapsack through the current KnapsackUtils solver.

    This wrapper exposes the same input and result shape as solve_tile_plan_options_with_cp_sat so callers can swap solver
    function names easily. It does not enforce tile-conflict constraints because the current KnapsackUtils 0/1 solver only
    supports capacity and value arrays.
    """
    values = _get_tile_plan_option_integer_values(options, value_multiple)
    objective_values = _get_tile_plan_option_objective_values(options, value_multiple, freed_turn_price)
    _, chosen_indices = KnapsackUtils.solve_knapsack(
        items=list(range(len(options))),
        capacity=turn_budget,
        weights=[option.length for option in options],
        values=objective_values)
    # max_value reports the rounded-econ sum of the chosen plan, not the
    # length-tiebroken objective coefficients the solver optimized over.
    max_value = sum(values[option_index] for option_index in chosen_indices)
    return _build_tile_plan_option_result(options, values, chosen_indices, max_value, cp_model.OPTIMAL)


def solve_tile_plan_options_with_mp_cbc(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        value_multiple: int = 10000,
        perf_timer: PerformanceTimer | None = None,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
) -> TilePlanOptionKnapsackResult:
    """
    Solve an exact 0/1 tile-plan knapsack with OR-Tools MPSolver using CBC.
    """
    return _solve_tile_plan_options_with_mp_solver_backend(
        options=options,
        turn_budget=turn_budget,
        value_multiple=value_multiple,
        backend_name='CBC',
        perf_timer=perf_timer,
        freed_turn_price=freed_turn_price,
        pricing_baselines=pricing_baselines,
        required_option_indices=required_option_indices,
        enemy_core_sink=enemy_core_sink)


def solve_tile_plan_options_with_mp_scip(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        value_multiple: int = 10000,
        perf_timer: PerformanceTimer | None = None,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
) -> TilePlanOptionKnapsackResult:
    """
    Solve an exact 0/1 tile-plan knapsack with OR-Tools MPSolver using SCIP.
    """
    return _solve_tile_plan_options_with_mp_solver_backend(
        options=options,
        turn_budget=turn_budget,
        value_multiple=value_multiple,
        backend_name='SCIP',
        perf_timer=perf_timer,
        freed_turn_price=freed_turn_price,
        pricing_baselines=pricing_baselines,
        required_option_indices=required_option_indices,
        enemy_core_sink=enemy_core_sink)

def _solve_tile_plan_options_with_mp_solver_backend(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        value_multiple: int,
        backend_name: str,
        perf_timer: PerformanceTimer | None = None,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
) -> TilePlanOptionKnapsackResult:
    """
    Convert protocol options to integer arrays and solve with the requested MPSolver backend.
    """
    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event('build_tile_plan_option_conflict_constraints')
        constraints = build_tile_plan_option_conflict_constraints(options)
    finally:
        if evt is not None:
            evt.__exit__()

    values = _get_tile_plan_option_integer_values(options, value_multiple)
    objective_values = _get_tile_plan_option_objective_values(options, value_multiple, freed_turn_price, pricing_baselines)

    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event(f'_solve_tile_plan_option_arrays_with_mp_solver {backend_name}')
        core_options = _get_core_sink_options(options, enemy_core_sink)
        chosen_indices, objective_value, solver_status = _solve_tile_plan_option_arrays_with_mp_solver(
            turn_budget=turn_budget,
            weights=[option.length for option in options],
            values=objective_values,
            mutually_exclusive_option_indices_by_tile=constraints.mutually_exclusive_option_indices_by_tile,
            backend_name=backend_name,
            required_option_indices=required_option_indices,
            enemy_core_sink=enemy_core_sink,
            core_options=core_options,
            tile_to_option_indices=constraints.tile_to_option_indices,
            value_multiple=value_multiple)
    finally:
        if evt is not None:
            evt.__exit__()

    evt = None
    try:
        if perf_timer is not None:
            evt = perf_timer.begin_move_event('_build_tile_plan_option_result')
        # max_value reports the rounded-econ sum of the chosen plan, not the
        # length-tiebroken objective coefficients the solver optimized over.
        max_value = objective_value + sum(values[i] - objective_values[i] for i in chosen_indices)
        return _build_tile_plan_option_result(options, values, chosen_indices, max_value, solver_status)
    finally:
        if evt is not None:
            evt.__exit__()


BRANCH_AND_BOUND_KNAPSACK_NODE_LIMIT_NUMERATOR: int = 150000
"""Scales the exact branch-and-bound node budget down as option count grows. The
budget is only a fallback guard for degenerate inputs; normal tile-plan conflict
instances close in tens of nodes because many high-density one-turn plans make the
fractional knapsack bound tight."""


def _solve_tile_plan_option_arrays_with_branch_and_bound(
        turn_budget: int,
        weights: list[int],
        values: list[int],
        mutually_exclusive_option_indices_by_tile: list[list[int]],
        perf_timer: PerformanceTimer | None = None,
) -> tuple[list[int], int, int] | None:
    """
    Solve the tile-conflict knapsack exactly with density-ordered branch and bound.

    Returns None when the input shape is outside the fast path's assumptions or the
    degenerate-case node guard trips, allowing the caller to fall back to CP-SAT.
    The search itself is exact: the fractional knapsack relaxation ignoring conflicts
    is a valid upper bound, so pruning cannot discard a better feasible selection.
    """
    option_count = len(weights)
    if option_count == 0:
        return [], 0, cp_model.OPTIMAL
    if option_count >= 700 or turn_budget < 0:
        return None
    for option_index in range(option_count):
        if weights[option_index] <= 0:
            return None

    conflict_masks: list[int] = [0] * option_count
    for mutually_exclusive_option_indices in mutually_exclusive_option_indices_by_tile:
        constraint_mask = 0
        for option_index in mutually_exclusive_option_indices:
            constraint_mask |= 1 << option_index
        for option_index in mutually_exclusive_option_indices:
            conflict_masks[option_index] |= constraint_mask & ~(1 << option_index)

    # Tests/test_Performance.py::PerformanceTests.test_should_pick_turn_150_move_within_budget:
    # CP-SAT spent 10-15ms proving this small, conflicted integer knapsack optimal on
    # the turn-150 FFA board. Density ordering plus the tight fractional relaxation
    # normally closes it in tens of nodes while preserving exact optimality.
    sorted_option_indices = sorted(
        range(option_count),
        key=lambda option_index: (
            -values[option_index] / weights[option_index],
            -values[option_index],
            weights[option_index],
            option_index,
        ))
    sorted_weights = [weights[option_index] for option_index in sorted_option_indices]
    sorted_values = [values[option_index] for option_index in sorted_option_indices]
    sorted_conflict_masks = [conflict_masks[option_index] for option_index in sorted_option_indices]

    def get_fractional_upper_bound(start_position: int, remaining_budget: int) -> float:
        """Return the exact fractional-knapsack relaxation value over the sorted suffix."""
        bound_value = 0.0
        for position in range(start_position, option_count):
            weight = sorted_weights[position]
            value = sorted_values[position]
            if weight <= remaining_budget:
                bound_value += value
                remaining_budget -= weight
            else:
                bound_value += value * remaining_budget / weight
                break
        return bound_value

    max_nodes = max(500, min(3000, BRANCH_AND_BOUND_KNAPSACK_NODE_LIMIT_NUMERATOR // max(1, option_count)))
    node_count = 0
    aborted = False
    best_value = 0
    best_selection_mask = 0

    def search(position: int, used_weight: int, current_value: int, selected_mask: int, chosen_mask: int) -> None:
        nonlocal node_count, aborted, best_value, best_selection_mask
        if aborted:
            return
        node_count += 1
        if node_count > max_nodes:
            aborted = True
            return

        if current_value > best_value:
            best_value = current_value
            best_selection_mask = chosen_mask

        if position >= option_count:
            return
        remaining_budget = turn_budget - used_weight
        if remaining_budget <= 0:
            return
        upper_bound = current_value + get_fractional_upper_bound(position, remaining_budget)
        # All coefficients are integral. The tiny epsilon only protects the exact-integer
        # boundary case from binary floating-point rounding in the fractional relaxation.
        if upper_bound <= best_value + 1e-9:
            return

        original_option_index = sorted_option_indices[position]
        weight = sorted_weights[position]
        value = sorted_values[position]
        if used_weight + weight <= turn_budget and selected_mask & sorted_conflict_masks[position] == 0:
            option_bit = 1 << original_option_index
            search(
                position + 1,
                used_weight + weight,
                current_value + value,
                selected_mask | option_bit,
                chosen_mask | option_bit)
        search(position + 1, used_weight, current_value, selected_mask, chosen_mask)

    search_timing = perf_timer.begin_move_event('branch-and-bound solve tile plan options') if perf_timer is not None else nullcontext()
    with search_timing:
        search(0, 0, 0, 0, 0)

    if aborted:
        return None

    chosen_indices = [
        option_index
        for option_index in range(option_count)
        if best_selection_mask & (1 << option_index) != 0
    ]
    return chosen_indices, best_value, cp_model.OPTIMAL


def _get_core_sink_options(
        options: list[TilePlanOptionProtocol],
        enemy_core_sink: EnemyCoreSinkConfig | None,
) -> dict[int, GenericTilePlanOption]:
    """Get the candidates that meet a forecast in this solve."""
    if enemy_core_sink is None or not any(enemy_core_sink.sink_by_meeting_turn.values()):
        return {}
    return {
        i: option for i, option in enumerate(options)
        if isinstance(option, GenericTilePlanOption)
        and option.attacks_enemy_core and option.core_meeting_turn in enemy_core_sink.sink_by_meeting_turn
    }


def _add_core_sink_adjustment(
        weights: list[int],
        turn_budget: int,
        enemy_core_sink: EnemyCoreSinkConfig,
        core_options: dict[int, GenericTilePlanOption],
        tile_to_option_indices: dict[int, list[int]],
        new_var: typing.Callable[[int, int, str], int],
        add_at_most: typing.Callable[[list[tuple[int, int]], int], None],
) -> tuple[int, int]:
    """Build the same soft core score for both solvers; return loss and bonus-capture variable indices."""
    buckets: dict[int, list[int]] = {}
    for i, option in core_options.items():
        buckets.setdefault(option.core_meeting_turn, []).append(i)
    risk_by_turn = enemy_core_sink.sink_by_meeting_turn
    loss_caps = {turn: min(risk_by_turn[turn], 2 * (50 - turn)) for turn in buckets}
    lost_econ = new_var(0, max(loss_caps.values()), 'core_lost_econ')

    # These are opportunities, not a second plan search. Keep at most as many
    # distinct one-hop targets as could be captured after the earliest meeting.
    sources_by_tile: dict[Tile, list[int]] = {}
    for i, option in core_options.items():
        if option.length < turn_budget:
            for tile in option.core_followup_tiles:
                sources_by_tile.setdefault(tile, []).append(i)
    bonus_limit = min(turn_budget, 50 - min(buckets), len(sources_by_tile))
    extra_captures = new_var(0, bonus_limit, 'core_extra_captures')
    claiming_extra = None
    if bonus_limit > 0:
        claiming_extra = new_var(0, 1, 'core_claiming_extra')
        add_at_most([(extra_captures, 1), (claiming_extra, -bonus_limit)], 0)
        add_at_most([(claiming_extra, 1), (extra_captures, -1)], 0)
        add_at_most([*enumerate(weights), (extra_captures, 1)], turn_budget)
        reachable_slots = []
        tiles = sorted(sources_by_tile, key=lambda tile: (tile.army, -len(sources_by_tile[tile]), tile.tile_index))
        for tile in tiles[:bonus_limit]:
            slot = new_var(0, 1, f'core_followup_{tile.tile_index}')
            add_at_most([(slot, 1), *((i, -1) for i in sources_by_tile[tile])], 0)
            occupied_by = tile_to_option_indices.get(tile.tile_index)
            if occupied_by:
                add_at_most([(slot, 1), *((i, 1) for i in occupied_by)], 1)
            reachable_slots.append((slot, -1))
        unlocated = [
            (i, option.core_unlocated_captures)
            for i, option in core_options.items() if option.core_unlocated_captures
        ]
        add_at_most([(extra_captures, 1), *reachable_slots, *unlocated, (claiming_extra, turn_budget)], turn_budget)

    # UnitTests/test_GatherCaptureGroupKnapsacker__LinearConstraintSolvers.py::
    # GatherCaptureGroupKnapsackerLinearConstraintSolverTests.test_enemy_core_sink_prices_shortfall_without_banning_the_push:
    # Pay for the worst shortfall once, capped by one 2-econ recapture per enemy move.
    # Later reinforcements cannot fund an earlier meeting with that same fog army.
    arriving_army: list[tuple[int, int]] = []
    all_army = [(i, -option.core_surplus_army) for i, option in core_options.items() if option.core_surplus_army]
    for turn, indices in sorted(buckets.items()):
        active = new_var(0, 1, f'core_bucket_{turn}')
        add_at_most([*((i, 1) for i in indices), (active, -len(indices))], 0)
        add_at_most([(active, 1), *((i, -1) for i in indices)], 0)
        arriving_army.extend((i, -core_options[i].core_surplus_army) for i in indices if core_options[i].core_surplus_army)
        risk = risk_by_turn[turn]
        deficit_terms = [(active, risk), *arriving_army]
        loss_terms = [*deficit_terms, (lost_econ, -1)]
        if risk > loss_caps[turn]:
            capped = new_var(0, 1, f'core_loss_capped_{turn}')
            loss_terms.append((capped, -risk))
            add_at_most([(capped, loss_caps[turn]), (lost_econ, -1)], 0)
        add_at_most(loss_terms, 0)
        if claiming_extra is not None:
            # Award one extra capture per 3 spare army, only after all meetings
            # are funded, and only with moves left after the last contact.
            add_at_most([*deficit_terms, (claiming_extra, risk)], risk)
            add_at_most([(active, risk), *all_army, (extra_captures, 3), (claiming_extra, risk)], risk)
            add_at_most([(extra_captures, 1), (active, bonus_limit)], 50 - turn + bonus_limit)
    return lost_econ, extra_captures


def _solve_tile_plan_option_arrays_with_cp_sat(
        turn_budget: int,
        weights: list[int],
        values: list[int],
        mutually_exclusive_option_indices_by_tile: list[list[int]],
        cp_sat_config: CpSatConfig | None = None,
        perf_timer: PerformanceTimer | None = None,
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
        core_options: dict[int, GenericTilePlanOption] | None = None,
        tile_to_option_indices: dict[int, list[int]] | None = None,
        value_multiple: int = 10000,
) -> tuple[list[int], int, int]:
    """
    Solve an exact 0/1 integer-array knapsack with optional tile-conflict constraints using OR-Tools CP-SAT.

    Args:
        cp_sat_config: Optional CpSatConfig with solver parameters. If None, uses default settings.
        perf_timer: Optional PerformanceTimer; when provided, model-build and solve are timed as child events.
    """
    has_core_sink = enemy_core_sink is not None and bool(core_options)
    if not required_option_indices and not has_core_sink:
        branch_and_bound_result = _solve_tile_plan_option_arrays_with_branch_and_bound(
            turn_budget=turn_budget,
            weights=weights,
            values=values,
            mutually_exclusive_option_indices_by_tile=mutually_exclusive_option_indices_by_tile,
            perf_timer=perf_timer)
        if branch_and_bound_result is not None:
            return branch_and_bound_result

    model_timing = perf_timer.begin_move_event(f'CP-SAT build model ({len(weights)} options, {len(mutually_exclusive_option_indices_by_tile)} conflict constraints)') if perf_timer is not None else nullcontext()
    with model_timing:
        model: CpModel = cp_model.CpModel()
        selected_vars = [
            model.new_bool_var(f'tile_plan_option_{option_index}')
            for option_index in range(len(weights))
        ]
        model.add(sum(weights[option_index] * selected_vars[option_index] for option_index in range(len(weights))) <= turn_budget)
        for mutually_exclusive_option_indices in mutually_exclusive_option_indices_by_tile:
            model.add(sum(selected_vars[option_index] for option_index in mutually_exclusive_option_indices) <= 1)

        # UnitTests/test_GatherCaptureGroupKnapsacker__LinearConstraintSolvers.py::
        # GatherCaptureGroupKnapsackerLinearConstraintSolverTests.test_required_launch_group_picks_one_variant_and_packs_remaining_turns:
        # A required round commitment is one tactical alternative, not a value bonus.
        if required_option_indices:
            model.add_exactly_one(selected_vars[index] for index in required_option_indices)

        objective_terms = [values[option_index] * selected_vars[option_index] for option_index in range(len(weights))]
        core_adjustment = None
        if enemy_core_sink is not None and core_options:
            core_vars = selected_vars.copy()

            def new_var(lower: int, upper: int, name: str) -> int:
                """Append a CP-SAT variable for the shared core model."""
                core_vars.append(model.new_int_var(lower, upper, name))
                return len(core_vars) - 1

            def add_at_most(terms: list[tuple[int, int]], bound: int) -> None:
                """Add an upper bound on a sparse sum in the shared core model."""
                model.add(sum(coef * core_vars[i] for i, coef in terms) <= bound)

            loss, extra = _add_core_sink_adjustment(
                weights, turn_budget, enemy_core_sink, core_options, tile_to_option_indices or {}, new_var, add_at_most)
            core_adjustment = round(2 * value_multiple) * core_vars[extra] - round(value_multiple) * core_vars[loss]
            objective_terms.append(core_adjustment)

        model.maximize(sum(objective_terms))

    solver = cp_model.CpSolver()
    if cp_sat_config is not None:
        for param_name, param_value in cp_sat_config.params.items():
            solver.parameters.__setattr__(param_name, param_value)
        if cp_sat_config.may_produce_suboptimal:
            logbook.info(
                f'CP-SAT using config {cp_sat_config.name} (may produce suboptimal solutions): {cp_sat_config.description}'
            )
        else:
            logbook.info(f'CP-SAT using config {cp_sat_config.name}: {cp_sat_config.description}')

    solve_timing = perf_timer.begin_move_event('CP-SAT solve model') if perf_timer is not None else nullcontext()
    with solve_timing:
        status = solver.solve(model)
    if status == cp_model.UNKNOWN and required_option_indices and not has_core_sink:
        feasible = [index for index in required_option_indices if weights[index] <= turn_budget]
        if feasible:
            best_index = max(feasible, key=lambda index: (values[index], -weights[index], -index))
            return [best_index], values[best_index], cp_model.FEASIBLE
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return [], 0, status

    chosen_indices = [
        option_index
        for option_index, selected_var in enumerate(selected_vars)
        if solver.value(selected_var) == 1
    ]
    total_value = sum(values[option_index] for option_index in chosen_indices)
    if core_adjustment is not None:
        total_value += solver.value(core_adjustment)
    return chosen_indices, total_value, status


def _solve_tile_plan_option_arrays_with_mp_solver(
        turn_budget: int,
        weights: list[int],
        values: list[int],
        mutually_exclusive_option_indices_by_tile: list[list[int]],
        backend_name: str,
        required_option_indices: tuple[int, ...] = (),
        enemy_core_sink: EnemyCoreSinkConfig | None = None,
        core_options: dict[int, GenericTilePlanOption] | None = None,
        tile_to_option_indices: dict[int, list[int]] | None = None,
        value_multiple: int = 10000,
) -> tuple[list[int], int, int]:
    """
    Solve an exact 0/1 integer-array knapsack with optional tile-conflict constraints using OR-Tools MPSolver.
    """
    solver = pywraplp.Solver.CreateSolver(backend_name)
    if solver is None:
        raise RuntimeError(f'OR-Tools MPSolver backend {backend_name!r} is not available in this environment.')

    selected_vars = [
        solver.BoolVar(f'tile_plan_option_{option_index}')
        for option_index in range(len(weights))
    ]
    solver.Add(sum(weights[option_index] * selected_vars[option_index] for option_index in range(len(weights))) <= turn_budget)
    for mutually_exclusive_option_indices in mutually_exclusive_option_indices_by_tile:
        solver.Add(sum(selected_vars[option_index] for option_index in mutually_exclusive_option_indices) <= 1)

    if required_option_indices:
        solver.Add(sum(selected_vars[index] for index in required_option_indices) == 1)

    objective = solver.Objective()
    for option_index, selected_var in enumerate(selected_vars):
        objective.SetCoefficient(selected_var, values[option_index])
    if enemy_core_sink is not None and core_options:
        core_vars = selected_vars.copy()

        def new_var(lower: int, upper: int, name: str) -> int:
            """Append an MPSolver variable for the shared core model."""
            core_vars.append(solver.IntVar(lower, upper, name))
            return len(core_vars) - 1

        def add_at_most(terms: list[tuple[int, int]], bound: int) -> None:
            """Add an upper bound on a sparse sum in the shared core model."""
            solver.Add(sum(coef * core_vars[i] for i, coef in terms) <= bound)

        loss, extra = _add_core_sink_adjustment(
            weights, turn_budget, enemy_core_sink, core_options, tile_to_option_indices or {}, new_var, add_at_most)
        objective.SetCoefficient(core_vars[loss], -round(value_multiple))
        objective.SetCoefficient(core_vars[extra], round(2 * value_multiple))
    objective.SetMaximization()

    status = solver.Solve()
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        return [], 0, status

    chosen_indices = [
        option_index
        for option_index, selected_var in enumerate(selected_vars)
        if selected_var.solution_value() > 0.5
    ]
    return chosen_indices, round(objective.Value()), status


def _get_tile_plan_option_integer_values(
        options: list[TilePlanOptionProtocol],
        value_multiple: int
) -> list[int]:
    """
    Convert protocol econ values to integer value coefficients for integer-only solvers.
    """
    return [
        int(round(option.econValue * value_multiple))
        for option in options
    ]


FREED_TURN_LEFT_OVER_ARMY_TOLERANCE: float = 2.0
"""Tests/test_Expansion.py::ExpansionTests.test_should_flow_edge_2_to_close_neutral_not_march_8_tiles_to_8_2:
same-army-source tolerance for the freed-turn shortest-alternative baseline: a
shorter option only counts as the baseline for a longer one when it deploys at
least `longer.army_spent - tolerance` of the shared army pool, i.e. it ends its
plan with at most ~2 extra army left over. A cheap short option that leaves most
of the pool unused must not excuse a long plan that actually deploys the army."""


def _get_tile_plan_option_objective_values(
        options: list[TilePlanOptionProtocol],
        value_multiple: int,
        freed_turn_price: float = 0.0,
        pricing_baselines: typing.Sequence[TilePlanOptionProtocol] = (),
) -> list[int]:
    """
    Convert protocol econ values to integer objective coefficients for integer-only solvers.
    """
    return [int(round(opt.econValue * value_multiple)) for opt in options]


def _build_tile_plan_option_result(
        options: list[TilePlanOptionProtocol],
        values: list[int],
        chosen_indices: list[int],
        max_value: int,
        solver_status: int
) -> TilePlanOptionKnapsackResult:
    """
    Convert chosen option indices into the shared protocol-based tile-plan knapsack result shape.
    """
    chosen_items = [
        _get_tile_plan_option_return_item(options[option_index])
        for option_index in chosen_indices
    ]
    return TilePlanOptionKnapsackResult(
        max_value=max_value,
        chosen_indices=chosen_indices,
        chosen_weight=sum(options[option_index].length for option_index in chosen_indices),
        chosen_items=chosen_items,
        solver_status=solver_status)


def _get_tile_plan_option_return_item(option: TilePlanOptionProtocol) -> typing.Any:
    """
    Return the wrapped source item for GenericTilePlanOption objects, or the option itself.
    """
    if isinstance(option, GenericTilePlanOption):
        return option.item
    return option


def adapt_grouped_knapsack_input_to_tile_plan_options(
        input_data: GroupedKnapsackInput
) -> list[GenericTilePlanOption]:
    """
    Convert legacy grouped-knapsack arrays into the shared tile-plan option protocol shape.
    """
    return [
        GenericTilePlanOption(
            item=option_index,
            length=input_data.weights[option_index],
            tileSet={
                Tile(tile_id, 0, tileIndex=tile_id)
                for tile_id in input_data.item_tile_sets[option_index]
            },
            econValue=input_data.econ_values[option_index])
        for option_index in range(len(input_data.weights))
    ]


def _build_grouped_knapsack_input_from_tile_plan_options(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        groups: list[int],
        values: list[int],
        is_external_item: dict[int, bool],
        max_iterations: int,
) -> GroupedKnapsackInput:
    """
    Rebuild the legacy grouped-knapsack structure from shared tile-plan options and grouped metadata.
    """
    return GroupedKnapsackInput(
        turn_budget=turn_budget,
        groups=groups,
        weights=[option.length for option in options],
        values=values,
        econ_values=[option.econValue for option in options],
        friendly_island_sets=[[] for _ in options],
        target_island_sets=[[] for _ in options],
        item_tile_sets=[
            sorted(tile.tile_index for tile in option.tileSet)
            for option in options
        ],
        is_external_item=is_external_item,
        max_iterations=max_iterations)


def _get_option_value_per_turn(input_data: GroupedKnapsackInput, index: int) -> float:
    return input_data.econ_values[index] / max(input_data.weights[index], 1)


def _is_dominated_by_frontier(input_data: GroupedKnapsackInput, frontier: list[tuple[int, float, int]], index: int) -> bool:
    turns = input_data.weights[index]
    econ_value = input_data.econ_values[index]
    for existing_turns, existing_value, _ in reversed(frontier):
        if existing_turns <= turns:
            return existing_value >= econ_value
    return False


def _add_to_frontier(input_data: GroupedKnapsackInput, frontier: list[tuple[int, float, int]], index: int):
    turns = input_data.weights[index]
    econ_value = input_data.econ_values[index]
    insert_at = 0
    while insert_at < len(frontier) and frontier[insert_at][0] < turns:
        insert_at += 1
    while insert_at < len(frontier) and frontier[insert_at][0] == turns:
        if frontier[insert_at][1] <= econ_value:
            frontier.pop(insert_at)
        else:
            insert_at += 1
    frontier.insert(insert_at, (turns, econ_value, index))

    prune_at = insert_at + 1
    while prune_at < len(frontier):
        if frontier[prune_at][1] <= econ_value:
            frontier.pop(prune_at)
        else:
            prune_at += 1


def _describe_grouped_knapsack_option(input_data: GroupedKnapsackInput, index: int) -> str:
    return (
        f'idx={index} weight={input_data.weights[index]} value={input_data.values[index]} '
        f'econ={input_data.econ_values[index]:.2f} vpt={_get_option_value_per_turn(input_data, index):.3f} '
        f'tiles={sorted(input_data.item_tile_sets[index])}')


def _describe_grouped_knapsack_external_flag(input_data: GroupedKnapsackInput, index: int) -> str:
    if input_data.is_external_item.get(index, False):
        return 'external'
    return 'flow'


def prune_and_get_groups_for_knapsack(input_data: GroupedKnapsackInput, noLog: bool = True, noLogVerbose: bool = True) -> GroupedKnapsackPrunedGrouping:
    sorted_indices = sorted(
        range(len(input_data.weights)),
        key=lambda idx: (
            -_get_option_value_per_turn(input_data, idx),
            -input_data.econ_values[idx],
            input_data.weights[idx],
            idx))

    disjoint_set = FastDisjointSet()
    group_state_by_root: dict[int, GroupedKnapsackGroupState] = {}
    active_indices: list[int] = []
    groups_by_index: dict[int, int] = {}
    maybe_options: list[GroupedKnapsackMaybeOption] = []

    for index in sorted_indices:
        tile_set = set(input_data.item_tile_sets[index])
        overlapping_roots: set[int] = set()
        for tile_id in tile_set:
            if tile_id in disjoint_set:
                overlapping_roots.add(disjoint_set[tile_id])

        if not noLog and input_data.is_external_item.get(index, False):
            overlap_options = [
                option_idx
                for root in sorted(overlapping_roots)
                if root in group_state_by_root
                for option_idx in group_state_by_root[root].option_indices
                if bool(tile_set & set(input_data.item_tile_sets[option_idx]))
            ]
            logbook.info(
                f'Grouped knapsack external inspect: {_describe_grouped_knapsack_option(input_data, index)} '
                f'overlapping_roots={sorted(overlapping_roots)} '
                f'overlap_options={overlap_options} '
                f'overlap_descriptions={[ _describe_grouped_knapsack_option(input_data, option_idx) for option_idx in overlap_options ]}')

        if len(overlapping_roots) > 1:
            maybe_options.append(GroupedKnapsackMaybeOption(
                option_index=index,
                would_merge_groups=tuple(sorted(overlapping_roots))))
            if not noLog:
                conflicted_options = [
                    group_state_by_root[root].option_indices
                    for root in sorted(overlapping_roots)
                    if root in group_state_by_root
                ]
                logbook.info(
                    f'Grouped knapsack prune: deferring maybe type={_describe_grouped_knapsack_external_flag(input_data, index)} '
                    f'{_describe_grouped_knapsack_option(input_data, index)} '
                    f'would_merge_roots={sorted(overlapping_roots)} conflicted_options={conflicted_options}')
            continue

        if len(overlapping_roots) == 1:
            root = next(iter(overlapping_roots))
        else:
            root = next(iter(tile_set))

        disjoint_set.add(root)
        for tile_id in tile_set:
            disjoint_set.add(tile_id)
            disjoint_set.merge(root, tile_id)

        root = disjoint_set[root]
        if root not in group_state_by_root:
            group = GroupedKnapsackGroupState(
                root_id=root,
                option_indices=[],
                tile_ids=set(),
                frontier=[],
                frontier_by_input_group={},
                max_econ_value=0.0,
                max_turns=0)
            group_state_by_root[root] = group
            if not noLog:
                logbook.info(
                    f'Grouped knapsack prune: new group root={root} '
                    f'type={_describe_grouped_knapsack_external_flag(input_data, index)} '
                    f'option={_describe_grouped_knapsack_option(input_data, index)}')
        else:
            group = group_state_by_root[root]
            input_group = input_data.groups[index]
            input_group_frontier = group.frontier_by_input_group.get(input_group, [])
            if _is_dominated_by_frontier(input_data, input_group_frontier, index):
                if not noLog:
                    logbook.info(
                        f'Grouped knapsack prune: dominated option skipped root={root} '
                        f'type={_describe_grouped_knapsack_external_flag(input_data, index)} '
                        f'input_group={input_group} frontier={input_group_frontier} '
                        f'option={_describe_grouped_knapsack_option(input_data, index)}')
                continue
            if not noLogVerbose:
                logbook.info(
                    f'Grouped knapsack prune: adding to group root={root} '
                    f'type={_describe_grouped_knapsack_external_flag(input_data, index)} '
                    f'option={_describe_grouped_knapsack_option(input_data, index)}')

        group.option_indices.append(index)
        group.tile_ids.update(tile_set)
        group.max_econ_value = max(group.max_econ_value, input_data.econ_values[index])
        group.max_turns = max(group.max_turns, input_data.weights[index])
        _add_to_frontier(input_data, group.frontier, index)
        input_group = input_data.groups[index]
        if input_group not in group.frontier_by_input_group:
            group.frontier_by_input_group[input_group] = []
        _add_to_frontier(input_data, group.frontier_by_input_group[input_group], index)
        active_indices.append(index)

    compact_group_by_root = {
        root: group_id
        for group_id, root in enumerate(sorted(group_state_by_root.keys()))
    }
    for root, group in group_state_by_root.items():
        group_id = compact_group_by_root[root]
        for index in group.option_indices:
            groups_by_index[index] = group_id

    maybe_options = [
        GroupedKnapsackMaybeOption(
            option_index=maybe.option_index,
            would_merge_groups=tuple(sorted(
                compact_group_by_root[root]
                for root in maybe.would_merge_groups
                if root in compact_group_by_root)))
        for maybe in maybe_options
    ]
    maybe_options.sort(key=lambda maybe: (-input_data.econ_values[maybe.option_index], input_data.weights[maybe.option_index], maybe.option_index))

    if not noLog:
        logbook.info(
            f'Grouped knapsack prune complete: active={len(active_indices)} groups={len(compact_group_by_root)} '
            f'maybes={len(maybe_options)} pruned={len(input_data.weights) - len(active_indices) - len(maybe_options)}')
        external_active = [
            index
            for index in active_indices
            if input_data.is_external_item.get(index, False)
        ]
        external_maybes = [
            maybe.option_index
            for maybe in maybe_options
            if input_data.is_external_item.get(maybe.option_index, False)
        ]
        logbook.info(
            f'Grouped knapsack external prune summary: active={external_active} maybes={external_maybes} '
            f'active_descriptions={[ _describe_grouped_knapsack_option(input_data, index) for index in external_active ]} '
            f'maybe_descriptions={[ _describe_grouped_knapsack_option(input_data, index) for index in external_maybes ]}')

    return GroupedKnapsackPrunedGrouping(
        active_indices=active_indices,
        groups_by_index=groups_by_index,
        maybe_options=maybe_options)


def solve_grouped_knapsack_input(
        input_data: GroupedKnapsackInput,
        noLog: bool = True,
        noLogVerbose: bool = True,
        perfTimer: PerformanceTimer | None = None,
        cp_sat_config: CpSatConfig | None = None,
) -> GroupedKnapsackResult:
    """
    Solve legacy grouped-knapsack input after adapting its option arrays to the shared tile-plan option interface.

    Args:
        cp_sat_config: Optional CpSatConfig for CP-SAT solver parameters.
    """
    options = adapt_grouped_knapsack_input_to_tile_plan_options(input_data)

    # with perfTimer.begin_move_event('solve_grouped individual groups'):
    #     groups = [i for i in range(len(input_data.groups))]
    #     solutionNoGroups = _solve_grouped_tile_plan_options_with_mkcp_plus_greedy_conflict_resolution(
    #         options=options,
    #         turn_budget=input_data.turn_budget,
    #         groups=groups,
    #         values=input_data.values,
    #         is_external_item=input_data.is_external_item,
    #         max_iterations=input_data.max_iterations,
    #         noLog=noLog,
    #         noLogVerbose=noLogVerbose,
    #         perfTimer=perfTimer)

    with perfTimer.begin_move_event('solve_grouped original groups'):
        solutionPreGrouped = _solve_grouped_tile_plan_options_with_mkcp_plus_greedy_conflict_resolution(
            options=options,
            turn_budget=input_data.turn_budget,
            groups=input_data.groups,
            values=input_data.values,
            is_external_item=input_data.is_external_item,
            max_iterations=input_data.max_iterations,
            noLog=noLog,
            noLogVerbose=noLogVerbose,
            perfTimer=perfTimer,
            cp_sat_config=cp_sat_config,
        )
        return solutionPreGrouped

    # if solutionNoGroups.max_value > solutionPreGrouped.max_value:
    #     logbook.warn(f'YOOOOOOOOOOOO breaking groups apart produced a better result...?')
    #     logbook.warn(f'{solutionNoGroups.max_value}e vs {solutionPreGrouped.max_value}e, {solutionNoGroups.chosen_weight}t vs {solutionPreGrouped.chosen_weight}t, {solutionNoGroups.chosen_indices} vs {solutionPreGrouped.chosen_indices}')
    #     return solutionNoGroups

    # logbook.info(f'NoGroup vs PreGroup: {solutionNoGroups.max_value}e vs {solutionPreGrouped.max_value}e, {solutionNoGroups.chosen_weight}t vs {solutionPreGrouped.chosen_weight}t, {solutionNoGroups.chosen_indices} vs {solutionPreGrouped.chosen_indices}')

    # return solutionPreGrouped

def _solve_grouped_tile_plan_options_with_mkcp_plus_greedy_conflict_resolution(
        options: list[TilePlanOptionProtocol],
        turn_budget: int,
        groups: list[int],
        values: list[int],
        is_external_item: dict[int, bool],
        max_iterations: int,
        noLog: bool = True,
        noLogVerbose: bool = True,
        perfTimer: PerformanceTimer | None = None,
        cp_sat_config: CpSatConfig | None = None,
) -> GroupedKnapsackResult:
    """
    Solve shared tile-plan options with the legacy MKCP grouping plus greedy tile-conflict repair flow.
    """
    input_data = _build_grouped_knapsack_input_from_tile_plan_options(
        options=options,
        turn_budget=turn_budget,
        groups=groups,
        values=values,
        is_external_item=is_external_item,
        max_iterations=max_iterations)
    weights = input_data.weights
    grouping = prune_and_get_groups_for_knapsack(input_data, noLog=noLog, noLogVerbose=noLogVerbose)

    active_idx = sorted(grouping.active_indices, key=lambda i: (grouping.groups_by_index[i], i))
    a_groups = [grouping.groups_by_index[i] for i in active_idx]
    a_weights = [weights[i] for i in active_idx]
    a_values = [values[i] for i in active_idx]

    max_value, chosen_orig_idx = KnapsackUtils.solve_multiple_choice_knapsack(
        active_idx, turn_budget, a_weights, a_values, a_groups, noLog=noLog, longRuntimeThreshold=10.0)

    chosen_by_group = {
        grouping.groups_by_index[index]: index
        for index in chosen_orig_idx
    }
    chosen_set: set[int] = set(chosen_orig_idx)
    chosen_weight: int = sum(weights[i] for i in chosen_set)
    chosen_value: int = sum(values[i] for i in chosen_set)

    if chosen_weight < turn_budget - 3:
        for maybe in grouping.maybe_options:
            maybe_idx = maybe.option_index
            replaced_indices = sorted({
                chosen_by_group[group_id]
                for group_id in maybe.would_merge_groups
                if group_id in chosen_by_group
            })
            replaced_weight = sum(weights[i] for i in replaced_indices)
            replaced_value = sum(values[i] for i in replaced_indices)
            candidate_weight = chosen_weight - replaced_weight + weights[maybe_idx]
            candidate_value = chosen_value - replaced_value + values[maybe_idx]

            if candidate_weight > turn_budget:
                continue
            if candidate_value <= chosen_value:
                continue

            for replaced_idx in replaced_indices:
                chosen_set.remove(replaced_idx)
                replaced_group = grouping.groups_by_index.get(replaced_idx, None)
                if replaced_group is not None and replaced_group in chosen_by_group:
                    del chosen_by_group[replaced_group]
            chosen_set.add(maybe_idx)
            for group_id in maybe.would_merge_groups:
                chosen_by_group[group_id] = maybe_idx
            chosen_weight = candidate_weight
            chosen_value = candidate_value
            if not noLog:
                logbook.info(
                    f'Grouped knapsack maybe substitution: maybe={_describe_grouped_knapsack_option(input_data, maybe_idx)} '
                    f'would_merge_groups={maybe.would_merge_groups} replaced={replaced_indices} '
                    f'chosen_weight={chosen_weight}, chosen_value={chosen_value}')

    repair_timing_context = perfTimer.begin_move_event('Grouped knapsack post-solve repair scan') if perfTimer is not None else nullcontext()
    with repair_timing_context:
        chosen_tile_owner_by_tile_id: dict[int, int] = {}
        chosen_by_input_group: dict[int, int] = {}
        for chosen_idx in chosen_set:
            chosen_by_input_group[input_data.groups[chosen_idx]] = chosen_idx
            for tile_id in input_data.item_tile_sets[chosen_idx]:
                chosen_tile_owner_by_tile_id[tile_id] = chosen_idx

        conflict_free_indices: list[int] = []
        for option_idx in range(len(weights)):
            if option_idx in chosen_set:
                continue

            conflicting_chosen_indices = {
                chosen_tile_owner_by_tile_id[tile_id]
                for tile_id in input_data.item_tile_sets[option_idx]
                if tile_id in chosen_tile_owner_by_tile_id
            }
            option_input_group = input_data.groups[option_idx]
            same_group_chosen_idx = chosen_by_input_group.get(option_input_group, None)
            if len(conflicting_chosen_indices) == 0:
                conflict_free_indices.append(option_idx)
                continue
            if len(conflicting_chosen_indices) > 1:
                continue
            replaced_idx = next(iter(conflicting_chosen_indices))
            if same_group_chosen_idx is not None and same_group_chosen_idx != replaced_idx:
                continue

            candidate_weight = chosen_weight - weights[replaced_idx] + weights[option_idx]
            candidate_value = chosen_value - values[replaced_idx] + values[option_idx]
            if candidate_weight > turn_budget or candidate_value <= chosen_value:
                continue

            chosen_set.remove(replaced_idx)
            chosen_set.add(option_idx)
            chosen_weight = candidate_weight
            chosen_value = candidate_value
            if input_data.groups[replaced_idx] in chosen_by_input_group:
                del chosen_by_input_group[input_data.groups[replaced_idx]]
            chosen_by_input_group[option_input_group] = option_idx
            for tile_id in input_data.item_tile_sets[replaced_idx]:
                if chosen_tile_owner_by_tile_id.get(tile_id, None) == replaced_idx:
                    del chosen_tile_owner_by_tile_id[tile_id]
            for tile_id in input_data.item_tile_sets[option_idx]:
                chosen_tile_owner_by_tile_id[tile_id] = option_idx
            if not noLog:
                logbook.info(
                    f'Grouped knapsack post-solve single-conflict substitution: '
                    f'option={_describe_grouped_knapsack_option(input_data, option_idx)} '
                    f'replaced={_describe_grouped_knapsack_option(input_data, replaced_idx)} '
                    f'chosen_weight={chosen_weight}, chosen_value={chosen_value}')

        considered_chosen_indices: list[int] = sorted(
            chosen_set,
            key=lambda idx: (_get_option_value_per_turn(input_data, idx), values[idx], -weights[idx], idx))[:max(1, min(len(chosen_set), 8))]
        repair_capacity = sum(weights[idx] for idx in considered_chosen_indices)
        repair_existing_value = sum(values[idx] for idx in considered_chosen_indices)
        considered_chosen_set = set(considered_chosen_indices)
        considered_chosen_tile_set = {
            tile_id
            for chosen_idx in considered_chosen_indices
            for tile_id in input_data.item_tile_sets[chosen_idx]
        }
        kept_chosen_indices = chosen_set - considered_chosen_set
        kept_chosen_tile_set = {
            tile_id
            for chosen_idx in kept_chosen_indices
            for tile_id in input_data.item_tile_sets[chosen_idx]
        }
        direct_replacement_indices = [
            option_idx
            for option_idx in range(len(weights))
            if option_idx not in chosen_set
            and weights[option_idx] <= repair_capacity
            and not any(tile_id in kept_chosen_tile_set for tile_id in input_data.item_tile_sets[option_idx])
            and any(tile_id in considered_chosen_tile_set for tile_id in input_data.item_tile_sets[option_idx])
        ]
        direct_replacement_indices.sort(
            key=lambda idx: (-_get_option_value_per_turn(input_data, idx), -values[idx], weights[idx], idx))
        conflict_free_indices.sort(
            key=lambda idx: (-_get_option_value_per_turn(input_data, idx), -values[idx], weights[idx], idx))
        repair_candidate_indices = (
            considered_chosen_indices +
            direct_replacement_indices[:max(8, len(considered_chosen_indices) * 4)] +
            [
                option_idx
                for option_idx in conflict_free_indices[:max(8, len(considered_chosen_indices) * 4)]
                if weights[option_idx] <= repair_capacity
                and not any(tile_id in kept_chosen_tile_set for tile_id in input_data.item_tile_sets[option_idx])
            ])
        repair_candidate_indices = list(dict.fromkeys(repair_candidate_indices))

    if len(repair_candidate_indices) > len(considered_chosen_indices):
        repair_solve_timing_context = perfTimer.begin_move_event(f'Grouped knapsack post-solve repair solve candidates={len(repair_candidate_indices)}') if perfTimer is not None else nullcontext()
        with repair_solve_timing_context:
            repair_input = GroupedKnapsackInput(
                turn_budget=repair_capacity,
                groups=[input_data.groups[idx] for idx in repair_candidate_indices],
                weights=[weights[idx] for idx in repair_candidate_indices],
                values=[values[idx] for idx in repair_candidate_indices],
                econ_values=[input_data.econ_values[idx] for idx in repair_candidate_indices],
                friendly_island_sets=[input_data.friendly_island_sets[idx] for idx in repair_candidate_indices],
                target_island_sets=[input_data.target_island_sets[idx] for idx in repair_candidate_indices],
                item_tile_sets=[input_data.item_tile_sets[idx] for idx in repair_candidate_indices],
                is_external_item={
                    local_idx: input_data.is_external_item[original_idx]
                    for local_idx, original_idx in enumerate(repair_candidate_indices)
                    if input_data.is_external_item.get(original_idx, False)
                },
                max_iterations=input_data.max_iterations)
            repair_grouping = prune_and_get_groups_for_knapsack(repair_input, noLog=noLog, noLogVerbose=noLogVerbose)
            repair_active_idx = sorted(repair_grouping.active_indices, key=lambda i: (repair_grouping.groups_by_index[i], i))
            repair_groups = [repair_grouping.groups_by_index[i] for i in repair_active_idx]
            repair_weights = [repair_input.weights[i] for i in repair_active_idx]
            repair_values = [repair_input.values[i] for i in repair_active_idx]

            repair_chosen_local_indices: list[int]
            repair_max_value, repair_chosen_local_indices = KnapsackUtils.solve_multiple_choice_knapsack(
                repair_active_idx, repair_capacity, repair_weights, repair_values, repair_groups, noLog=noLog, longRuntimeThreshold=10.0)
        repair_chosen_original_indices = {
            repair_candidate_indices[local_idx]
            for local_idx in repair_chosen_local_indices
        }
        repair_chosen_tile_set: set[int] = set()
        repair_has_duplicate_tiles = False
        for repair_idx in repair_chosen_original_indices:
            for tile_id in input_data.item_tile_sets[repair_idx]:
                if tile_id in repair_chosen_tile_set:
                    repair_has_duplicate_tiles = True
                repair_chosen_tile_set.add(tile_id)
        repair_chosen_input_groups = [input_data.groups[idx] for idx in repair_chosen_original_indices]
        repair_has_duplicate_groups = len(repair_chosen_input_groups) != len(set(repair_chosen_input_groups))
        remaining_chosen_indices = chosen_set - considered_chosen_set
        remaining_chosen_tile_set = {
            tile_id
            for chosen_idx in remaining_chosen_indices
            for tile_id in input_data.item_tile_sets[chosen_idx]
        }
        remaining_chosen_input_groups = {
            input_data.groups[chosen_idx]
            for chosen_idx in remaining_chosen_indices
        }
        if (
                not repair_has_duplicate_tiles
                and not repair_has_duplicate_groups
                and not bool(repair_chosen_tile_set & remaining_chosen_tile_set)
                and not bool(set(repair_chosen_input_groups) & remaining_chosen_input_groups)
                and repair_max_value > repair_existing_value):
            chosen_set.difference_update(considered_chosen_set)
            chosen_set.update(repair_chosen_original_indices)
            chosen_weight = chosen_weight - repair_capacity + sum(weights[idx] for idx in repair_chosen_original_indices)
            chosen_value = chosen_value - repair_existing_value + repair_max_value
            if not noLog:
                logbook.info(
                    f'Grouped knapsack post-solve repair knapsack substitution: '
                    f'removed={[ _describe_grouped_knapsack_option(input_data, removed_idx) for removed_idx in considered_chosen_indices ]} '
                    f'added={[ _describe_grouped_knapsack_option(input_data, added_idx) for added_idx in sorted(repair_chosen_original_indices, reverse=True) ]} '
                    f'chosen_weight={chosen_weight}, chosen_value={chosen_value}')

    chosen_orig_idx = sorted(chosen_set, reverse=True)
    max_value = chosen_value
    iteration_summaries = [
        GroupedKnapsackIterationSummary(
            iteration=0,
            max_value=max_value,
            chosen_indices=chosen_orig_idx,
            chosen_weight=chosen_weight,
            conflicts=[])]

    if not noLog:
        logbook.info(
            f'Grouped knapsack pruned solve: active={len(active_idx)}, maybes={len(grouping.maybe_options)}, '
            f'chosen_weight={chosen_weight}, chosen_value={chosen_value}, chosen_indices={chosen_orig_idx}')
        external_chosen = [
            index
            for index in chosen_orig_idx
            if input_data.is_external_item.get(index, False)
        ]
        external_not_chosen = [
            index
            for index in range(len(weights))
            if input_data.is_external_item.get(index, False) and index not in chosen_set
        ]
        logbook.info(
            f'Grouped knapsack external final: chosen={external_chosen} not_chosen={external_not_chosen} '
            f'chosen_descriptions={[ _describe_grouped_knapsack_option(input_data, index) for index in external_chosen ]} '
            f'not_chosen_descriptions={[ _describe_grouped_knapsack_option(input_data, index) for index in external_not_chosen ]}')
        final_indices_by_pruned_group: dict[int, list[int]] = {}
        for option_idx, pruned_group_id in grouping.groups_by_index.items():
            if pruned_group_id not in final_indices_by_pruned_group:
                final_indices_by_pruned_group[pruned_group_id] = []
            final_indices_by_pruned_group[pruned_group_id].append(option_idx)
        for pruned_group_id in sorted(final_indices_by_pruned_group):
            group_indices = sorted(
                final_indices_by_pruned_group[pruned_group_id],
                key=lambda idx: (-_get_option_value_per_turn(input_data, idx), -values[idx], weights[idx], idx))
            group_chosen_indices = [
                option_idx
                for option_idx in group_indices
                if option_idx in chosen_set
            ]
            logbook.info(
                f'Grouped knapsack final group dump: pruned_group={pruned_group_id} '
                f'chosen={group_chosen_indices} '
                f'members={[ ("CHOSEN " if option_idx in chosen_set else "unchosen ") + _describe_grouped_knapsack_external_flag(input_data, option_idx) + " " + _describe_grouped_knapsack_option(input_data, option_idx) for option_idx in group_indices ]}')
        maybe_group_ids_by_option_index = {
            maybe.option_index: maybe.would_merge_groups
            for maybe in grouping.maybe_options
        }
        final_chosen_tile_owner_by_tile_id: dict[int, int] = {}
        final_chosen_by_input_group: dict[int, int] = {}
        final_chosen_by_pruned_group: dict[int, list[int]] = {}
        for chosen_idx in chosen_set:
            final_chosen_by_input_group[input_data.groups[chosen_idx]] = chosen_idx
            pruned_group = grouping.groups_by_index.get(chosen_idx, -1)
            if pruned_group not in final_chosen_by_pruned_group:
                final_chosen_by_pruned_group[pruned_group] = []
            final_chosen_by_pruned_group[pruned_group].append(chosen_idx)
            for tile_id in input_data.item_tile_sets[chosen_idx]:
                final_chosen_tile_owner_by_tile_id[tile_id] = chosen_idx
        for external_idx in external_not_chosen:
            overlapping_chosen_indices = sorted({
                final_chosen_tile_owner_by_tile_id[tile_id]
                for tile_id in input_data.item_tile_sets[external_idx]
                if tile_id in final_chosen_tile_owner_by_tile_id
            })
            same_input_group_chosen_idx = final_chosen_by_input_group.get(input_data.groups[external_idx], None)
            pruned_group_id = grouping.groups_by_index.get(external_idx, -1)
            same_pruned_group_chosen_indices = sorted(final_chosen_by_pruned_group.get(pruned_group_id, []))
            maybe_group_ids = maybe_group_ids_by_option_index.get(external_idx, tuple())
            maybe_chosen_indices = sorted({
                chosen_idx
                for maybe_group_id in maybe_group_ids
                for chosen_idx in final_chosen_by_pruned_group.get(maybe_group_id, [])
            })
            if len(overlapping_chosen_indices) > 0:
                exclusion_reason = 'direct_tile_overlap'
            elif same_input_group_chosen_idx is not None:
                exclusion_reason = 'same_input_group'
            elif len(same_pruned_group_chosen_indices) > 0:
                exclusion_reason = 'same_pruned_conflict_component'
            elif len(maybe_chosen_indices) > 0:
                exclusion_reason = 'maybe_merge_conflict_component'
            elif chosen_weight + weights[external_idx] > turn_budget:
                exclusion_reason = 'over_budget'
            else:
                exclusion_reason = 'not_chosen_despite_no_final_direct_conflict'
            logbook.info(
                f'Grouped knapsack external not chosen detail: reason={exclusion_reason} '
                f'option={_describe_grouped_knapsack_option(input_data, external_idx)} '
                f'input_group={input_data.groups[external_idx]} pruned_group={pruned_group_id} maybe_groups={maybe_group_ids} '
                f'chosen_weight={chosen_weight} remaining_capacity={turn_budget - chosen_weight} '
                f'direct_overlap_chosen={overlapping_chosen_indices} '
                f'direct_overlap_descriptions={[ _describe_grouped_knapsack_option(input_data, chosen_idx) for chosen_idx in overlapping_chosen_indices ]} '
                f'same_input_group_chosen={same_input_group_chosen_idx} '
                f'same_pruned_group_chosen={same_pruned_group_chosen_indices} '
                f'maybe_group_chosen={maybe_chosen_indices}')

    return GroupedKnapsackResult(
        max_value=max_value,
        chosen_indices=chosen_orig_idx,
        chosen_weight=chosen_weight,
        blacklist=[],
        iteration_summaries=iteration_summaries,
        groups=[grouping.groups_by_index.get(i, -1) for i in range(len(weights))]
    )


# Old repair-loop implementation reference:
# def solve_grouped_knapsack_input(
#         input_data: GroupedKnapsackInput,
#         noLog: bool = True
# ) -> GroupedKnapsackResult:
#     Repeatedly solved MKCP, detected chosen-item concrete tile conflicts, blacklisted
#     one loser, and solved again until no conflicts remained or max_iterations was hit.


def solve_grouped_knapsack_pre_group_input(
        input_data: GroupedKnapsackPreGroupInput,
        noLog: bool = True
) -> GroupedKnapsackResult:
    group_lookup: dict[tuple[int, int], int] = {}
    groups: list[int] = []
    next_group = 0

    for item in input_data.items:
        border_pair = item.border_pair
        if border_pair is None:
            group_id = item.external_group_id
        else:
            key = tuple(border_pair)
            if key not in group_lookup:
                group_lookup[key] = next_group
                next_group += 1
            group_id = group_lookup[key]
        groups.append(group_id)

    grouped_input = GroupedKnapsackInput(
        turn_budget=input_data.turn_budget,
        groups=groups,
        weights=[item.weight for item in input_data.items],
        values=[item.value for item in input_data.items],
        econ_values=[item.econ_value for item in input_data.items],
        friendly_island_sets=[item.friendly_island_set for item in input_data.items],
        target_island_sets=[item.target_island_set for item in input_data.items],
        item_tile_sets=[item.item_tile_set for item in input_data.items],
        is_external_item={
            idx: True
            for idx, item in enumerate(input_data.items)
            if item.is_external
        },
        max_iterations=input_data.max_iterations,
    )
    result = solve_grouped_knapsack_input(grouped_input, noLog=noLog)
    result.groups = groups
    return result


def format_pre_group_input_for_test(input_data: GroupedKnapsackPreGroupInput) -> str:
    lines = [
        'GroupedKnapsackPreGroupInput(',
        f'    turn_budget={input_data.turn_budget},',
        '    items=[',
    ]
    for item in input_data.items:
        lines.extend(_format_pre_group_item_for_test(item, 8))
    lines.extend([
        '    ],',
        f'    max_iterations={input_data.max_iterations})',
    ])
    return '\n'.join(lines)


def _format_pre_group_item_for_test(item: GroupedKnapsackPreGroupItem, indent: int) -> list[str]:
    prefix = ' ' * indent
    return [
        f'{prefix}GroupedKnapsackPreGroupItem(',
        f'{prefix}    border_pair={item.border_pair!r},',
        f'{prefix}    external_group_id={item.external_group_id!r},',
        f'{prefix}    is_external={item.is_external!r},',
        f'{prefix}    weight={item.weight!r},',
        f'{prefix}    value={item.value!r},',
        f'{prefix}    econ_value={item.econ_value!r},',
        f'{prefix}    friendly_island_set={item.friendly_island_set!r},',
        f'{prefix}    target_island_set={item.target_island_set!r},',
        f'{prefix}    item_tile_set={item.item_tile_set!r}),',
    ]
