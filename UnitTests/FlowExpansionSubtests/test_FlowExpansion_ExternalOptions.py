"""
Tests for external options (interceptions, etc.) integration into FlowExpansion knapsacking.

This module tests:
1. External options being converted to ExternalPlanOption format
2. External options being included in the MKCP solver
3. Conflict detection between external options and flow-based options
4. External options appearing in the final output plans
"""

import typing
import unittest

from Algorithms import TileIslandBuilder
from Behavior.ArmyInterceptor import ThreatBlockInfo
from BehaviorAlgorithms.FlowExpansion import (
    ArmyFlowExpanderV2,
    EnrichedFlowTurnsEntry,
    ExternalPlanOption,
    FlowBorderPairKey,
    FlowArmyTurnsLookupTable,
    FlowTurnsEntry,
)
from BehaviorAlgorithms.First25ExpansionPlanOption import First25ExpansionPlanOption
from BehaviorAlgorithms.Flow.FlowGraphModels import IslandFlowNode
from BehaviorAlgorithms.LaunchPlanOption import LaunchPlanOption
from BoardAnalyzer import BoardAnalyzer
from Gather import GatherDebug
from Interfaces.TilePlanInterface import TilePlanInterface
from Models import Move
from Path import Path
from Tests.TestBase import TestBase
from base.client.map import MapBase, Tile


from UnitTests.FlowExpansionSubtests.NeutralBorderCrossingFixture import (build_neutral_border_crossing_scenario, assert_has_enemy_capture_option, assert_captures_enemy_corridor, find_crossing_border_pair, tile_coords, target_entry_coords, gather_entry_coords, get_neutral_border_crossing_map_data, CROSSING_SOURCE_TILE, CROSSING_SIDE_GATHER_TILES, CROSSING_ENEMY_TILES, CROSSING_CORRIDOR_TILES)
class MockTilePlanOption(TilePlanInterface):
    """Mock external option for testing without requiring full InterceptionOptionInfo setup."""

    def __init__(
        self,
        tiles: typing.Set[Tile],
        length: int,
        required_delay: int,
        econ_value: float,
        name: str = "mock"
    ):
        self._tiles = tiles
        self._length = length
        self._required_delay = required_delay
        self._econ_value = econ_value
        self._name = name
        self._moves: typing.List[Move] = []

    @property
    def length(self) -> int:
        return self._length

    @property
    def requiredDelay(self) -> int:
        return self._required_delay

    @property
    def econValue(self) -> float:
        return self._econ_value

    @property
    def tileSet(self) -> typing.Set[Tile]:
        return self._tiles

    @property
    def tileList(self) -> typing.List[Tile]:
        return list(self._tiles)

    @property
    def tiles(self) -> typing.Iterable[Tile]:
        return iter(self._tiles)

    def __iter__(self):
        return iter([])

    def get_first_move(self):
        if len(self._moves) == 0:
            return None
        return self._moves[0]

    def pop_first_move(self):
        return None

    def clone(self):
        clone = MockTilePlanOption(set(self._tiles), self._length, self._required_delay, self._econ_value, self._name)
        clone._moves = list(self._moves)
        return clone

    def get_move_list(self):
        return list(self._moves)

    def set_move_list(self, moves: typing.List[Move]):
        self._moves = moves

    def __str__(self) -> str:
        return f"MockOption({self._name}, v={self._econ_value:.2f}, t={self._length})"


class ExternalOptionsTests(TestBase):
    """Test external options integration into FlowExpansion."""

    def __init__(self, methodName: str = ...):
        MapBase.DO_NOT_RANDOMIZE = True
        GatherDebug.USE_DEBUG_ASSERTS = True
        super().__init__(methodName)

    # Simple 1-row map: aG1 a3 b1 bG1
    _SIMPLE_MAP = """
|    |    |    |
aG1  a3   b1   bG1
|    |    |    |
"""

    def _build_expander(self, mapData: str):
        """Helper: load map, construct expander (not yet run)."""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)
        expander = ArmyFlowExpanderV2(map)
        expander.friendlyGeneral = general
        expander.enemyGeneral = enemyGeneral
        expander.target_team = map.team_ids_by_player_index[enemyGeneral.player]
        expander.log_debug = False
        return expander, map, general, enemyGeneral

    def _build_expander_through_phase3(self, mapData: str, turns: int = 50):
        """Helper: load map, run V2 through Phase 3, return (expander, lookup_tables, islands)."""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)

        expander = ArmyFlowExpanderV2(map)
        expander.friendlyGeneral = general
        expander.enemyGeneral = enemyGeneral
        expander.target_team = map.team_ids_by_player_index[enemyGeneral.player]
        expander.island_builder = builder
        expander.log_debug = False

        expander._ensure_flow_graph_exists(builder, turns=50)
        target_crossable = expander._detect_target_crossable_friendly_islands(
            builder, expander.flow_graph, expander.team, expander.target_team
        )
        border_pairs = expander._enumerate_border_pairs(
            expander.flow_graph, builder, expander.team, expander.target_team, target_crossable
        )
        lookup_tables = expander._process_flow_into_flow_army_turns(
            border_pairs, expander.flow_graph, target_crossable, 50
        )
        expander._postprocess_flow_stream_gather_capture_lookup_pairs(lookup_tables)

        return expander, lookup_tables, builder

    # -----------------------------------------------------------------------
    # ExternalPlanOption dataclass
    # -----------------------------------------------------------------------

    def test_external_plan_option_dataclass(self):
        """Test that ExternalPlanOption dataclass can be created and accessed."""
        mock_plan = {"name": "test"}  # Simulated plan object
        tile_set = frozenset()

        ext_opt = ExternalPlanOption(
            plan=mock_plan,
            turns=5,
            econ_value=10.5,
            tile_set=tile_set,
            group_id=1000000
        )

        self.assertEqual(ext_opt.turns, 5)
        self.assertEqual(ext_opt.econ_value, 10.5)
        self.assertEqual(ext_opt.group_id, 1000000)
        self.assertIs(ext_opt.plan, mock_plan)

    # -----------------------------------------------------------------------
    # _convert_additional_options_to_external
    # -----------------------------------------------------------------------

    def test_convert_additional_options_filters_by_turn_budget(self):
        """Options whose length+delay exceeds the turn budget must be filtered out."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        tiles = set(map.get_all_tiles())

        # length=3 delay=0 → total=3 → fits in budget=5
        option_fits = MockTilePlanOption(tiles, length=3, required_delay=0, econ_value=10.0, name="fits")
        # length=8 delay=0 → total=8 → exceeds budget=5
        option_too_long = MockTilePlanOption(tiles, length=8, required_delay=0, econ_value=20.0, name="too_long")

        external_options = expander._convert_additional_options_to_external(
            [option_fits, option_too_long], turns=5
        )

        self.assertEqual(len(external_options), 1, "Only the option within budget should be included")
        self.assertEqual(external_options[0].turns, 3)  # length + requiredDelay
        self.assertEqual(external_options[0].econ_value, 10.0)

    def test_convert_additional_options_filters_zero_econ_value(self):
        """Options with zero or negative econ value must be filtered out."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        tiles = set(map.get_all_tiles())

        option_positive = MockTilePlanOption(tiles, length=2, required_delay=0, econ_value=5.0, name="positive")
        option_zero = MockTilePlanOption(tiles, length=2, required_delay=0, econ_value=0.0, name="zero")
        option_negative = MockTilePlanOption(tiles, length=2, required_delay=0, econ_value=-5.0, name="negative")

        external_options = expander._convert_additional_options_to_external(
            [option_positive, option_zero, option_negative], turns=10
        )

        self.assertEqual(len(external_options), 1, "Only the positive econ-value option should be included")
        self.assertEqual(external_options[0].econ_value, 5.0)

    def test_convert_additional_options_skips_none(self):
        """None entries in additional_options must be skipped gracefully."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        tiles = set(map.get_all_tiles())

        option_valid = MockTilePlanOption(tiles, length=2, required_delay=0, econ_value=5.0, name="valid")

        external_options = expander._convert_additional_options_to_external(
            [None, option_valid, None], turns=10
        )

        self.assertEqual(len(external_options), 1)
        self.assertEqual(external_options[0].econ_value, 5.0)

    def test_convert_additional_options_filters_threat_blocking_tile_destination_violations(self):
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        source = map.At(1, 0)
        blockedDestination = map.At(2, 0)
        allowedDestination = map.At(0, 0)

        blocked_option = MockTilePlanOption({source, blockedDestination}, length=1, required_delay=0, econ_value=10.0, name="blocked")
        blocked_option.set_move_list([Move(source, blockedDestination)])
        allowed_option = MockTilePlanOption({source, allowedDestination}, length=1, required_delay=0, econ_value=9.0, name="allowed")
        allowed_option.set_move_list([Move(source, allowedDestination)])

        blockInfo = ThreatBlockInfo(source, amount_needed_to_block=source.army)
        blockInfo.add_blocked_destination(blockedDestination)
        expander.threat_blocking_tiles = {source: blockInfo}

        external_options = expander._convert_additional_options_to_external(
            [blocked_option, allowed_option], turns=10
        )

        self.assertEqual(1, len(external_options))
        self.assertIs(allowed_option, external_options[0].plan)

    def test_convert_additional_options_allows_blocked_destination_with_excess_army(self):
        """
        Test that when a tile has excess army beyond amount_needed_to_block,
        it should be allowed to move to blocked destinations.
        This fixes the issue where a tile with 45 army blocked from moving
        when it only needed 24 to block.
        """
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        source = map.At(1, 0)
        blockedDestination = map.At(2, 0)
        
        # Set source to have 45 army (like the bug case)
        source.army = 45
        
        blocked_option = MockTilePlanOption({source, blockedDestination}, length=1, required_delay=0, econ_value=10.0, name="blocked")
        blocked_option.set_move_list([Move(source, blockedDestination)])
        
        # Set amount_needed_to_block to 24 (like the bug case)
        blockInfo = ThreatBlockInfo(source, amount_needed_to_block=24)
        blockInfo.add_blocked_destination(blockedDestination)
        expander.threat_blocking_tiles = {source: blockInfo}
        
        external_options = expander._convert_additional_options_to_external(
            [blocked_option], turns=10
        )
        
        # With excess army (45 > 24), the move should be allowed
        self.assertEqual(1, len(external_options))
        self.assertIs(blocked_option, external_options[0].plan)

    def test_constrained_flow_paths_limit_only_outgoing_edges_from_path_islands(self):
        mapData = """
|    |    |
aG20 b1
|    |    |
b1   bG1
|    |    |
"""
        map, general, enemyGeneral = self.load_map_and_generals_from_string(mapData, 250, fill_out_tiles=True)

        analysis = BoardAnalyzer(map, general)
        analysis.rebuild_intergeneral_analysis(enemyGeneral, possibleSpawns=None)
        builder = TileIslandBuilder(map, analysis.intergeneral_analysis)
        builder.recalculate_tile_islands(enemyGeneral)

        constrained_path = Path.from_move(Move(map.At(0, 0), map.At(1, 0)))
        expander = ArmyFlowExpanderV2(map)
        expander.friendlyGeneral = general
        expander.enemyGeneral = enemyGeneral
        expander.target_team = map.team_ids_by_player_index[enemyGeneral.player]
        expander.island_builder = builder
        expander.constrained_flow_paths = [constrained_path]
        expander.log_debug = False

        expander._ensure_flow_graph_exists(builder, turns=50)
        graph_data = expander._ortools_finder.ortools_graph_data_no_neut

        source_island = builder.tile_island_lookup.raw[map.At(0, 0).tile_index]
        allowed_island = builder.tile_island_lookup.raw[map.At(1, 0).tile_index]
        blocked_island = builder.tile_island_lookup.raw[map.At(0, 1).tile_index]

        original_arcs = {
            (
                graph_data.idx_to_node[int(graph_data.start_nodes[arc_idx])],
                graph_data.idx_to_node[int(graph_data.end_nodes[arc_idx])],
            )
            for arc_idx in range(len(graph_data.start_nodes))
        }

        self.assertIn((-source_island.unique_id, allowed_island.unique_id), original_arcs)
        self.assertNotIn((-source_island.unique_id, blocked_island.unique_id), original_arcs)
        self.assertIn((-blocked_island.unique_id, source_island.unique_id), original_arcs)

    def test_external_options_get_unique_group_ids(self):
        """Each external option must receive a unique group ID starting at 1000000."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        tiles = set(map.get_all_tiles())

        option1 = MockTilePlanOption(tiles, length=2, required_delay=0, econ_value=5.0, name="opt1")
        option2 = MockTilePlanOption(tiles, length=3, required_delay=0, econ_value=7.0, name="opt2")
        option3 = MockTilePlanOption(tiles, length=4, required_delay=0, econ_value=9.0, name="opt3")

        external_options = expander._convert_additional_options_to_external(
            [option1, option2, option3], turns=10
        )

        self.assertEqual(len(external_options), 3)
        self.assertEqual(external_options[0].group_id, 1000000)
        self.assertEqual(external_options[1].group_id, 1000001)
        self.assertEqual(external_options[2].group_id, 1000002)

    def test_external_options_tile_set_stored_as_frozenset(self):
        """The tile_set in ExternalPlanOption must be a frozenset of the option's tiles."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)

        tiles_list = list(map.get_all_tiles())[:3]
        tiles_set = set(tiles_list)

        option = MockTilePlanOption(tiles_set, length=2, required_delay=0, econ_value=5.0)

        external_options = expander._convert_additional_options_to_external([option], turns=10)

        self.assertEqual(len(external_options), 1)
        self.assertIsInstance(external_options[0].tile_set, frozenset)
        self.assertEqual(external_options[0].tile_set, frozenset(tiles_set))

    def test_external_options_requiredDelay_counts_toward_budget(self):
        """requiredDelay + length must both count toward the turn budget."""
        expander, map, general, enemyGeneral = self._build_expander(self._SIMPLE_MAP)
        tiles = set(map.get_all_tiles())

        # length=3, delay=3 → total=6, budget=5 → should be filtered
        option_delayed = MockTilePlanOption(tiles, length=3, required_delay=3, econ_value=10.0, name="delayed")
        # length=2, delay=2 → total=4, budget=5 → should be included
        option_ok = MockTilePlanOption(tiles, length=2, required_delay=2, econ_value=8.0, name="ok")

        external_options = expander._convert_additional_options_to_external(
            [option_delayed, option_ok], turns=5
        )

        self.assertEqual(len(external_options), 1, "Only total<=budget should be included")
        self.assertEqual(external_options[0].turns, 4)  # length=2 + delay=2
        self.assertEqual(external_options[0].econ_value, 8.0)

    # -----------------------------------------------------------------------
    # External options in _solve_grouped_knapsack
    # -----------------------------------------------------------------------

    def test_first25_conflicts_only_on_captures(self) -> None:
        """F25 can share the general and a friendly transit tile, but cannot buy a capture twice."""
        map_data = """
|    |    |    |    |
M    b1   M    M    M
aG20 a4   a3   b1   bG1
|    |    |    |    |
"""
        expander, _, builder = self._build_expander_through_phase3(map_data)
        game_map = expander.map
        general = game_map.At(0, 1)
        transit = game_map.At(1, 1)
        west = game_map.At(1, 0)
        bridge = game_map.At(2, 1)
        east = game_map.At(3, 1)
        launch_path = Path.from_move(Move(general, transit))
        launch_path.add_next(west)
        launch = LaunchPlanOption(launch_path, 0, game_map.turn, 10.0)
        f25 = First25ExpansionPlanOption([Move(general, transit), Move(transit, bridge), Move(bridge, east)], 5)
        f25.econValue = 8.0
        competing_f25 = First25ExpansionPlanOption(launch.get_move_list(), 5)
        competing_f25.econValue = 9.0
        external = expander._convert_additional_options_to_external([launch, f25, competing_f25], turns=5)
        solution = expander._solve_grouped_knapsack([], 5, external, freed_turn_price=0.0)
        self.assertCountEqual([launch, f25], [option.plan for option in solution.values()])

        # Model an ordinary Flow branch that spends the same friendly army as the launch.
        friendly = builder.tile_island_lookup.raw[general.tile_index]
        transit_island = builder.tile_island_lookup.raw[transit.tile_index]
        target = builder.tile_island_lookup.raw[west.tile_index]
        gather_nodes = (IslandFlowNode(friendly, -19),)
        if transit_island is not friendly:
            gather_nodes += (IslandFlowNode(transit_island, -3),)
        gather = FlowTurnsEntry(1, 0, 0.0, 0, 19, gather_nodes, (), None, 0, None, 0)
        capture = FlowTurnsEntry(1, 3, 11.0, 16, 0, (), (IslandFlowNode(target, 3),), None, 0, None, 0)
        flow = EnrichedFlowTurnsEntry(capture, gather, 1, 2, 5.5)
        border = FlowBorderPairKey(friendly.unique_id, target.unique_id)
        table = FlowArmyTurnsLookupTable(border, [], [], [], [], [flow])
        solution = expander._solve_grouped_knapsack([table], 5, external, freed_turn_price=0.0)
        self.assertIs(flow, solution[border])
        self.assertCountEqual([f25], [option.plan for option in solution.values() if isinstance(option, ExternalPlanOption)])

        # Ordinary launch keeps its friendly source/transit conflict against Flow even
        # though its capture is disjoint from the flow capture target.
        normal_path = Path.from_move(Move(general, transit))
        normal = LaunchPlanOption(normal_path, 0, game_map.turn, 10.0)
        normal.path.add_next(bridge)
        normal.path.add_next(east)
        normal_external = expander._convert_additional_options_to_external([normal], turns=5)
        solution = expander._solve_grouped_knapsack([table], 5, normal_external, freed_turn_price=0.0)
        self.assertEqual({border}, set(solution))

    def test_knapsack_with_external_option_included_in_solution(self):
        """An external option that fits within budget must appear in the solution."""
        expander, lookup_tables, builder = self._build_expander_through_phase3(self._SIMPLE_MAP)
        tiles = set(expander.map.get_all_tiles())

        # Create an external option with high value that fits in budget
        ext_option = MockTilePlanOption(set(), length=2, required_delay=0, econ_value=100.0, name="highval")
        external_options = expander._convert_additional_options_to_external([ext_option], turns=10)

        self.assertEqual(len(external_options), 1)

        solution = expander._solve_grouped_knapsack(lookup_tables, turn_budget=10, external_options=external_options)

        # The external option should appear in the solution
        external_keys = [k for k in solution.keys() if isinstance(k, str) and k.startswith("external_")]
        self.assertGreater(len(external_keys), 0, "External option should appear in knapsack solution")

    def test_knapsack_external_option_excluded_when_budget_too_tight(self):
        """An external option whose turns exceed the budget must not appear in the solution."""
        expander, lookup_tables, builder = self._build_expander_through_phase3(self._SIMPLE_MAP)
        tiles = set(expander.map.get_all_tiles())

        # Create an external option that's too long for the budget
        ext_option = MockTilePlanOption(set(), length=20, required_delay=0, econ_value=100.0, name="toolong")
        # But it already won't be converted (filtered in _convert)
        external_options = expander._convert_additional_options_to_external([ext_option], turns=5)

        self.assertEqual(len(external_options), 0, "Option exceeding budget should be filtered at conversion")

        solution = expander._solve_grouped_knapsack(lookup_tables, turn_budget=5, external_options=[])
        external_keys = [k for k in solution.keys() if isinstance(k, str) and k.startswith("external_")]
        self.assertEqual(len(external_keys), 0, "No external options in empty external_options list")

    def test_knapsack_flow_plans_unaffected_when_no_external_options(self):
        """Passing no external options must produce the same solution as the old path."""
        expander, lookup_tables, builder = self._build_expander_through_phase3(self._SIMPLE_MAP)

        solution_no_ext = expander._solve_grouped_knapsack(lookup_tables, turn_budget=10)
        solution_empty_ext = expander._solve_grouped_knapsack(lookup_tables, turn_budget=10, external_options=[])

        # Both should return the same set of flow border pair keys
        flow_keys_no_ext = {k for k in solution_no_ext.keys() if isinstance(k, FlowBorderPairKey)}
        flow_keys_empty = {k for k in solution_empty_ext.keys() if isinstance(k, FlowBorderPairKey)}
        self.assertEqual(flow_keys_no_ext, flow_keys_empty,
                         "Flow-only solution should be identical whether external_options is None or []")



    def test_builds_flow_plan_gathering_through_neutral_border_crossings__external_options_level(self):
        # Per-layer copy of test_builds_flow_plan_gathering_through_neutral_border_crossings.
        # Layer: full end-to-end run through run_army_flow_expansion. Desired: exactly one option
        # captures the enemy, is 5 turns, econ > 0.8, and pulls army down the x=2 corridor.
        map, general, enemy_general = self.load_map_and_generals_from_string(
            get_neutral_border_crossing_map_data(),
            102,
        )
        self.begin_capturing_logging()

        opts = self.run_army_flow_expansion(
            map,
            general,
            enemy_general,
            turns=5,
            debugMode=False,
            renderThresh=700,
            tileIslandSize=5,
        )
        assert_has_enemy_capture_option(self, opts, enemy_general.player)

if __name__ == '__main__':
    unittest.main()

