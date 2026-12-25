import unittest

from Gather.GatherCaptureGroupKnapsacker import (
    GenericTilePlanOption,
    GroupedKnapsackInput,
    PlanSolver,
    TilePlanOptionKnapsackResult,
    _get_tile_plan_option_objective_values,
    _solve_grouped_tile_plan_options_with_mkcp_plus_greedy_conflict_resolution,
    adapt_grouped_knapsack_input_to_tile_plan_options,
    build_tile_plan_option_conflict_constraints,
    solve_grouped_knapsack_input,
    solve_tile_plan_options,
    solve_tile_plan_options_with_cp_sat,
    solve_tile_plan_options_with_existing_knapsack_solver,
    solve_tile_plan_options_with_mp_cbc,
    solve_tile_plan_options_with_mp_scip,
)
from PerformanceTimer import PerformanceTimer
from base.client.tile import Tile


class WrappedSourceItem(object):
    """Typed arbitrary payload used to prove GenericTilePlanOption returns source items."""

    __slots__ = ('item_id',)

    def __init__(self, item_id: str) -> None:
        self.item_id = item_id


class GatherCaptureGroupKnapsackerLinearConstraintSolverTests(unittest.TestCase):
    def _tile(self, tile_id: int) -> Tile:
        """Build a stable fake tile identity for generic solver tests."""
        return Tile(tile_id, 0, tileIndex=tile_id)

    def _build_conflicting_options(self) -> list[GenericTilePlanOption]:
        """Build a reusable conflict-case option set for exact solver parity tests."""
        tile_1 = self._tile(1)
        tile_2 = self._tile(2)
        tile_3 = self._tile(3)
        tile_4 = self._tile(4)
        return [
            GenericTilePlanOption(item='conflicting-high', length=4, tileSet={tile_1, tile_2}, econValue=13.0),
            GenericTilePlanOption(item='left', length=3, tileSet={tile_1}, econValue=6.0),
            GenericTilePlanOption(item='right', length=3, tileSet={tile_2}, econValue=6.0),
            GenericTilePlanOption(item='free', length=2, tileSet={tile_3}, econValue=5.0),
            GenericTilePlanOption(item='too-expensive-with-best-pair', length=5, tileSet={tile_4}, econValue=8.0),
        ]

    def _assert_same_tile_plan_result(
            self,
            expected: TilePlanOptionKnapsackResult,
            actual: TilePlanOptionKnapsackResult
    ) -> None:
        """Assert solver wrappers selected the same output plan."""
        self.assertEqual(expected.max_value, actual.max_value)
        self.assertEqual(expected.chosen_weight, actual.chosen_weight)
        self.assertEqual(sorted(expected.chosen_indices), sorted(actual.chosen_indices))
        self.assertEqual(sorted(expected.chosen_items), sorted(actual.chosen_items))

    def _assert_same_grouped_knapsack_result(
            self,
            expected_max_value: int,
            expected_chosen_weight: int,
            expected_chosen_indices: list[int],
            actual_max_value: int,
            actual_chosen_weight: int,
            actual_chosen_indices: list[int],
    ) -> None:
        """Assert grouped solver result fields match expected scalar values."""
        self.assertEqual(expected_max_value, actual_max_value)
        self.assertEqual(expected_chosen_weight, actual_chosen_weight)
        self.assertEqual(expected_chosen_indices, actual_chosen_indices)

    def _build_grouped_input(self) -> GroupedKnapsackInput:
        """Build a small grouped input that exercises grouping and tile overlap metadata."""
        return GroupedKnapsackInput(
            turn_budget=5,
            groups=[0, 1, 1],
            weights=[2, 3, 2],
            values=[500, 700, 650],
            econ_values=[5.0, 7.0, 6.5],
            friendly_island_sets=[[], [], []],
            target_island_sets=[[], [], []],
            item_tile_sets=[[10, 11], [20, 21], [21, 22]],
            is_external_item={},
            max_iterations=32)

    def test_required_launch_group_picks_one_variant_and_packs_remaining_turns(self) -> None:
        earlyTile, lateTile = self._tile(1), self._tile(2)
        options = [
            GenericTilePlanOption('early', 2, {earlyTile}, 2.0),
            GenericTilePlanOption('late', 3, {lateTile}, 4.0),
            GenericTilePlanOption('capture', 3, {lateTile}, 8.0),
            GenericTilePlanOption('capture-only', 5, {self._tile(3)}, 20.0),
        ]
        for solver in (PlanSolver.CpSat, PlanSolver.MpCbc, PlanSolver.MpScip):
            with self.subTest(solver=solver):
                result = solve_tile_plan_options(options, 5, solver, required_option_indices=(0, 1))
                self.assertEqual({'early', 'capture'}, set(result.chosen_items))
                self.assertEqual(5, result.chosen_weight)

    def test_build_tile_plan_option_conflict_constraints__groups_options_by_used_tile(self) -> None:
        tile_1 = self._tile(1)
        tile_2 = self._tile(2)
        tile_3 = self._tile(3)
        options = [
            GenericTilePlanOption(item='a', length=2, tileSet={tile_1, tile_2}, econValue=5.0),
            GenericTilePlanOption(item='b', length=2, tileSet={tile_2}, econValue=6.0),
            GenericTilePlanOption(item='c', length=2, tileSet={tile_3}, econValue=7.0),
            GenericTilePlanOption(item='d', length=2, tileSet={tile_1, tile_3}, econValue=8.0),
        ]

        constraints = build_tile_plan_option_conflict_constraints(options)

        self.assertEqual([0, 3], constraints.tile_to_option_indices[tile_1.tile_index])
        self.assertEqual([0, 1], constraints.tile_to_option_indices[tile_2.tile_index])
        self.assertEqual([2, 3], constraints.tile_to_option_indices[tile_3.tile_index])
        self.assertEqual(
            [[0, 1], [0, 3], [2, 3]],
            sorted(constraints.mutually_exclusive_option_indices_by_tile))

    def test_adapt_grouped_knapsack_input_to_tile_plan_options__converts_arrays_to_protocol_options(self) -> None:
        grouped_input = self._build_grouped_input()

        options = adapt_grouped_knapsack_input_to_tile_plan_options(grouped_input)

        self.assertEqual(3, len(options))
        self.assertEqual(0, options[0].item)
        self.assertEqual(2, options[0].length)
        self.assertEqual(5.0, options[0].econValue)
        self.assertEqual([10, 11], sorted(tile.tile_index for tile in options[0].tileSet))
        self.assertEqual(2, options[2].item)
        self.assertEqual([21, 22], sorted(tile.tile_index for tile in options[2].tileSet))

    def test_grouped_mkcp_internal_common_format_solver__matches_public_grouped_input_wrapper(self) -> None:
        grouped_input = self._build_grouped_input()
        options = adapt_grouped_knapsack_input_to_tile_plan_options(grouped_input)

        perfTimer = PerformanceTimer()
        perfTimer.begin_move(1)
        public_result = solve_grouped_knapsack_input(grouped_input, perfTimer=perfTimer)
        internal_result = _solve_grouped_tile_plan_options_with_mkcp_plus_greedy_conflict_resolution(
            options=options,
            turn_budget=grouped_input.turn_budget,
            groups=grouped_input.groups,
            values=grouped_input.values,
            is_external_item=grouped_input.is_external_item,
            max_iterations=grouped_input.max_iterations,
            perfTimer=perfTimer)

        self._assert_same_grouped_knapsack_result(
            expected_max_value=public_result.max_value,
            expected_chosen_weight=public_result.chosen_weight,
            expected_chosen_indices=public_result.chosen_indices,
            actual_max_value=internal_result.max_value,
            actual_chosen_weight=internal_result.chosen_weight,
            actual_chosen_indices=internal_result.chosen_indices)
        self.assertEqual(public_result.groups, internal_result.groups)

    def test_freed_turn_objective__charges_excess_length_vs_comparable_short_alternative(self) -> None:
        """t74 model: an 8-turn 1.07-econ march pays (8-2)*price while the 2-turn 1.0-econ capture pays 0."""
        options = [
            GenericTilePlanOption(item='distant-march', length=8, tileSet={self._tile(1)}, econValue=1.07, army_source_key=7, army_spent=1.0),
            GenericTilePlanOption(item='adjacent-capture', length=2, tileSet={self._tile(2)}, econValue=1.0, army_source_key=7, army_spent=1.0),
        ]

        coefficients = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)

        self.assertEqual([int(round((1.07 - 6 * 0.45) * 100)), 100], coefficients)

    def test_freed_turn_objective__no_penalty_without_qualifying_same_source_alternative(self) -> None:
        """A long plan keeps full econ when its only alternatives draw other pools or are unkeyed."""
        options = [
            GenericTilePlanOption(item='long-gather', length=8, tileSet={self._tile(1)}, econValue=2.0, army_source_key=7, army_spent=10.0),
            GenericTilePlanOption(item='other-pool-short', length=1, tileSet={self._tile(2)}, econValue=1.0, army_source_key=9, army_spent=10.0),
            GenericTilePlanOption(item='no-source', length=8, tileSet={self._tile(3)}, econValue=2.0),
        ]

        coefficients = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)

        self.assertEqual([200, 100, 200], coefficients)

    def test_freed_turn_objective__short_alternative_spending_less_army_cannot_baseline(self) -> None:
        """A 1-turn option deploying 1 army does not excuse an 8-turn plan deploying 10."""
        options = [
            GenericTilePlanOption(item='long-full-deploy', length=8, tileSet={self._tile(1)}, econValue=2.0, army_source_key=7, army_spent=10.0),
            GenericTilePlanOption(item='short-partial', length=1, tileSet={self._tile(2)}, econValue=0.5, army_source_key=7, army_spent=1.0),
        ]

        coefficients = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)

        self.assertEqual([200, 50], coefficients)

    def test_freed_turn_objective__left_over_army_tolerance_boundary(self) -> None:
        """Shorter alternatives within 2 army of the longer plan's spend qualify; below it they do not."""
        within_tolerance_options = [
            GenericTilePlanOption(item='long', length=8, tileSet={self._tile(1)}, econValue=2.0, army_source_key=7, army_spent=5.0),
            GenericTilePlanOption(item='short-within-tolerance', length=2, tileSet={self._tile(2)}, econValue=1.0, army_source_key=7, army_spent=3.0),
        ]
        below_tolerance_options = [
            GenericTilePlanOption(item='long', length=8, tileSet={self._tile(1)}, econValue=2.0, army_source_key=7, army_spent=5.0),
            GenericTilePlanOption(item='short-below-tolerance', length=1, tileSet={self._tile(2)}, econValue=1.0, army_source_key=7, army_spent=2.9),
        ]

        within = _get_tile_plan_option_objective_values(within_tolerance_options, value_multiple=100, freed_turn_price=0.45)
        below = _get_tile_plan_option_objective_values(below_tolerance_options, value_multiple=100, freed_turn_price=0.45)

        self.assertEqual([int(round((2.0 - 6 * 0.45) * 100)), 100], within)
        self.assertEqual([200, 100], below)

    def test_freed_turn_objective__price_scales_excess_charge(self) -> None:
        """Excess charge scales with freed_turn_price: full at 0.45, half at 0.225, none at 0."""
        options = [
            GenericTilePlanOption(item='long', length=8, tileSet={self._tile(1)}, econValue=2.0, army_source_key=7, army_spent=1.0),
            GenericTilePlanOption(item='short', length=2, tileSet={self._tile(2)}, econValue=1.0, army_source_key=7, army_spent=1.0),
        ]

        full = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)
        half = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.225)
        zero = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.0)

        self.assertEqual(int(round((2.0 - 6 * 0.45) * 100)), full[0])
        self.assertEqual(int(round((2.0 - 6 * 0.225) * 100)), half[0])
        self.assertEqual(200, zero[0])

    def test_freed_turn_objective__positive_net_value_floors_at_coefficient_one(self) -> None:
        """An option whose net value is still positive keeps coefficient >= 1 so slack turns can fill."""
        options = [
            GenericTilePlanOption(item='marginal', length=3, tileSet={self._tile(1)}, econValue=1.0, army_source_key=7, army_spent=1.0),
            GenericTilePlanOption(item='short', length=1, tileSet={self._tile(2)}, econValue=1.0, army_source_key=7, army_spent=1.0),
        ]

        coefficients = _get_tile_plan_option_objective_values(options, value_multiple=2, freed_turn_price=0.45)

        # marginal nets 1.0 - 2*0.45 = 0.10 -> round(0.2) = 0, floored to 1
        self.assertEqual([1, 2], coefficients)

    def test_freed_turn_objective__pricing_baselines_supply_shortest_alternative(self) -> None:
        """Metadata-only rejected options still baseline survivors' coefficients."""
        options = [
            GenericTilePlanOption(item='long', length=3, tileSet={self._tile(1)}, econValue=3.0, army_source_key=42, army_spent=10.0),
            GenericTilePlanOption(item='other-source', length=2, tileSet={self._tile(2)}, econValue=2.0, army_source_key=43, army_spent=10.0),
        ]
        metadata_only = [
            GenericTilePlanOption(item='rejected-short', length=1, tileSet={self._tile(3)}, econValue=0.09, army_source_key=42, army_spent=10.0),
        ]

        without_baseline = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)
        with_baseline = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45, pricing_baselines=metadata_only)

        # Without the rejected 1-turn same-source baseline 'long' pays no excess
        # charge (300); with it 'long' pays 2 excess turns (3.0 - 0.9 = 2.1 -> 210).
        self.assertEqual([300, 200], without_baseline)
        self.assertEqual([210, 200], with_baseline)

    def test_build_tile_plan_option_conflict_constraints__mutex_group_adds_exclusion(self) -> None:
        """Options sharing a mutex_group are mutually exclusive even with disjoint tiles."""
        options = [
            GenericTilePlanOption(item='variant-a', length=2, tileSet={self._tile(1)}, econValue=5.0, mutex_group=7),
            GenericTilePlanOption(item='variant-b', length=2, tileSet={self._tile(2)}, econValue=6.0, mutex_group=7),
            GenericTilePlanOption(item='free', length=2, tileSet={self._tile(3)}, econValue=4.0),
        ]

        constraints = build_tile_plan_option_conflict_constraints(options)

        self.assertIn([0, 1], constraints.mutually_exclusive_option_indices_by_tile)

        result = solve_tile_plan_options_with_cp_sat(options, turn_budget=4, value_multiple=100)

        # Budget 4 fits any pair, but the mutex forbids choosing both variants;
        # the solver must pick variant-b + free (10.0) over variant-a + free (9.0).
        self.assertEqual([1, 2], sorted(result.chosen_indices))

    def test_solve_tile_plan_options_with_cp_sat__finds_absolute_max_under_capacity_and_tile_conflicts(self) -> None:
        options = self._build_conflicting_options()

        result = solve_tile_plan_options_with_cp_sat(options, turn_budget=8, value_multiple=100)

        self.assertEqual(1800, result.max_value)
        self.assertEqual(6, result.chosen_weight)
        self.assertEqual(['conflicting-high', 'free'], sorted(result.chosen_items))
        self.assertEqual([0, 3], sorted(result.chosen_indices))

    def test_solve_tile_plan_options_with_mp_cbc__matches_cp_sat_on_tile_conflicts(self) -> None:
        options = self._build_conflicting_options()

        cp_sat_result = solve_tile_plan_options_with_cp_sat(options, turn_budget=8, value_multiple=100)
        mp_result = solve_tile_plan_options_with_mp_cbc(options, turn_budget=8, value_multiple=100)

        self._assert_same_tile_plan_result(cp_sat_result, mp_result)

    def test_solve_tile_plan_options_with_mp_scip__matches_cp_sat_on_tile_conflicts(self) -> None:
        options = self._build_conflicting_options()

        cp_sat_result = solve_tile_plan_options_with_cp_sat(options, turn_budget=8, value_multiple=100)
        mp_result = solve_tile_plan_options_with_mp_scip(options, turn_budget=8, value_multiple=100)

        self._assert_same_tile_plan_result(cp_sat_result, mp_result)

    def test_exact_solver_wrappers__all_produce_same_output_on_tile_conflicts(self) -> None:
        options = self._build_conflicting_options()

        expected = solve_tile_plan_options_with_cp_sat(options, turn_budget=8, value_multiple=100)
        direct_results = [
            solve_tile_plan_options_with_mp_cbc(options, turn_budget=8, value_multiple=100),
            solve_tile_plan_options_with_mp_scip(options, turn_budget=8, value_multiple=100),
            solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.CpSat, value_multiple=100),
            solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.MpCbc, value_multiple=100),
            solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.MpScip, value_multiple=100),
        ]

        self.assertEqual(1800, expected.max_value)
        self.assertEqual(6, expected.chosen_weight)
        self.assertEqual(['conflicting-high', 'free'], sorted(expected.chosen_items))
        self.assertEqual([0, 3], sorted(expected.chosen_indices))
        for actual in direct_results:
            self._assert_same_tile_plan_result(expected, actual)

    def test_solve_tile_plan_options__dispatches_to_selected_exact_solver(self) -> None:
        options = self._build_conflicting_options()

        cp_sat_result = solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.CpSat, value_multiple=100)
        cbc_result = solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.MpCbc, value_multiple=100)
        scip_result = solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.MpScip, value_multiple=100)

        self.assertEqual(1800, cp_sat_result.max_value)
        self._assert_same_tile_plan_result(cp_sat_result, cbc_result)
        self._assert_same_tile_plan_result(cp_sat_result, scip_result)

    def test_solve_tile_plan_options__mkcp_solver_is_stubbed_until_grouped_input_is_abstracted(self) -> None:
        options = self._build_conflicting_options()

        with self.assertRaises(NotImplementedError):
            solve_tile_plan_options(options, turn_budget=8, solver=PlanSolver.MkcpPlusGreedyConflictResolution, value_multiple=100)

    def test_solve_tile_plan_options_with_cp_sat__returns_wrapped_items(self) -> None:
        tile_1 = self._tile(1)
        tile_2 = self._tile(2)
        source_item = WrappedSourceItem('source')
        options = [
            GenericTilePlanOption(item=source_item, length=1, tileSet={tile_1}, econValue=1.0),
            GenericTilePlanOption(item='other', length=1, tileSet={tile_2}, econValue=0.5),
        ]

        result = solve_tile_plan_options_with_cp_sat(options, turn_budget=1, value_multiple=100)

        self.assertEqual([source_item], result.chosen_items)

    def test_solver_wrappers__share_same_interface_for_non_conflicting_options(self) -> None:
        tile_1 = self._tile(1)
        tile_2 = self._tile(2)
        tile_3 = self._tile(3)
        options = [
            GenericTilePlanOption(item='best', length=4, tileSet={tile_1}, econValue=10.0),
            GenericTilePlanOption(item='middle', length=3, tileSet={tile_2}, econValue=7.0),
            GenericTilePlanOption(item='small', length=2, tileSet={tile_3}, econValue=4.0),
        ]

        cp_sat_result = solve_tile_plan_options_with_cp_sat(options, turn_budget=5, value_multiple=100)
        existing_solver_result = solve_tile_plan_options_with_existing_knapsack_solver(options, turn_budget=5, value_multiple=100)

        self.assertEqual(cp_sat_result.max_value, existing_solver_result.max_value)
        self.assertEqual(sorted(cp_sat_result.chosen_items), sorted(existing_solver_result.chosen_items))
        self.assertEqual(cp_sat_result.chosen_weight, existing_solver_result.chosen_weight)

    def test_freed_turn_objective__does_not_tax_pure_enemy_capture_turns(self) -> None:
        """Tests/test_Expansion.py::ExpansionTests.test_should_cap_enemy_tiles_with_frontline_armies_instead_of_gathering_over_1s:
        enemy-capture turns are never excess turns, so a pure enemy capture pays zero penalty
        no matter how long it is, while gather/march turns still pay against the pure-capture baseline."""
        options = [
            GenericTilePlanOption(item='pure-enemy-capture-4t', length=4, tileSet={self._tile(1)}, econValue=8.4, army_source_key=7, army_spent=8.0, enemy_captures=4),
            GenericTilePlanOption(item='partial-enemy-capture-3t', length=3, tileSet={self._tile(2)}, econValue=5.0, army_source_key=7, army_spent=6.0, enemy_captures=3),
            GenericTilePlanOption(item='heavy-enemy-capture-1t', length=1, tileSet={self._tile(3)}, econValue=2.0, army_source_key=7, army_spent=8.0, enemy_captures=1),
            GenericTilePlanOption(item='gather-then-capture-12t', length=12, tileSet={self._tile(4)}, econValue=10.0, army_source_key=7, army_spent=8.0, enemy_captures=8),
        ]

        coefficients = _get_tile_plan_option_objective_values(options, value_multiple=100, freed_turn_price=0.45)

        # The pure and partial enemy captures have zero non-enemy-capture turns, so no baseline
        # can ever produce excess turns for them: coefficients are exactly their floored econ.
        self.assertEqual(840, coefficients[0])
        self.assertEqual(500, coefficients[1])
        self.assertEqual(200, coefficients[2])
        # The 12-turn plan has 4 non-enemy-capture (gather) turns against the 0 non-enemy-turn
        # pure-capture baseline: excess 4 turns * 0.45 = 1.8 econ tax.
        self.assertEqual(int(round((10.0 - 4 * 0.45) * 100)), coefficients[3])


if __name__ == '__main__':
    unittest.main()
